"""Claude Code CLI backend adapter for omni-bridge (supports Magpie local gateway).

Runs `claude -p --output-format stream-json --verbose` in a managed background
thread, persists full untruncated outputs to `<events_dir>/result.json`, and
emits P1 atomic event files compatible with `scripts/watch_turn.py`.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from server.core.event_bridge import (
    DEFAULT_INLINE_AGENT_MESSAGE_CHARS,
    DEFAULT_INLINE_DIFF_PREVIEW_CHARS,
    TurnEventWriter,
    utc_iso,
)
from server.core.magpie_quota import read_claude_magpie_model

READ_ONLY_ROLES = frozenset({"review", "brainstorm", "council"})
VALID_CLAUDE_EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max"})
VALID_PERMISSION_MODES = frozenset(
    {"acceptEdits", "auto", "bypassPermissions", "manual", "dontAsk", "plan"}
)


def resolve_claude_binary(configured: str = "auto") -> Optional[str]:
    """Locate the Claude Code CLI executable on Windows, macOS, or Linux."""
    env_bin = os.environ.get("OMNI_CLAUDE_BIN") or os.environ.get("CLAUDE_CODE_BIN")
    if env_bin and Path(env_bin).expanduser().exists():
        return str(Path(env_bin).expanduser())
    if configured and configured != "auto":
        p = Path(configured).expanduser()
        if p.exists():
            return str(p)
        found = shutil.which(configured)
        if found:
            return found

    found = shutil.which("claude")
    if found:
        return found

    home = Path.home()
    candidates = [
        home / ".local" / "bin" / "claude.exe",
        home / ".local" / "bin" / "claude",
        home / "AppData" / "Roaming" / "npm" / "claude.cmd",
        home / ".npm-global" / "bin" / "claude",
    ]
    for cand in candidates:
        if cand.exists():
            return str(cand)
    return None


class ClaudeTurnState:
    """In-memory state for a single Claude Code turn."""

    def __init__(
        self,
        session_id: str,
        turn_id: str,
        role: str,
        cwd: str,
        model: Optional[str],
        effort: Optional[str],
        writer: TurnEventWriter,
    ) -> None:
        self.session_id = session_id
        self.turn_id = turn_id
        self.role = role
        self.cwd = cwd
        self.model = model
        self.effort = effort
        self.writer = writer
        self.started_at = time.time()
        self.finished_at: Optional[float] = None
        self.status = "running"
        self.done_event = threading.Event()
        self.proc: Optional[subprocess.Popen[str]] = None
        self.real_session_id: Optional[str] = None
        self.canonical_model: Optional[str] = None
        self.tool_calls = 0
        self.num_turns = 0
        self.cost_usd = 0.0
        self.usage: Dict[str, Any] = {}
        self.assistant_chunks: List[str] = []
        self.final_text = ""
        self.stderr_tail: List[str] = []
        self.error_message: Optional[str] = None
        self.result_meta: Dict[str, Any] = {}
        self.interrupted_reason: Optional[str] = None

    def snapshot(self) -> Dict[str, Any]:
        sid = self.real_session_id or self.session_id
        elapsed = round((self.finished_at or time.time()) - self.started_at, 2)
        out: Dict[str, Any] = {
            "backend": "claude",
            "status": self.status,
            "session_id": sid,
            "thread_id": sid,
            "turn_id": self.turn_id,
            "role": self.role,
            "cwd": self.cwd,
            "model": self.canonical_model or self.model or "magpie-default",
            "effort": self.effort,
            "elapsed_seconds": elapsed,
            "tool_calls": self.tool_calls,
            "num_turns": self.num_turns,
            "cost_usd": round(self.cost_usd, 6),
            "usage": self.usage,
            "events_dir": str(self.writer.events_dir),
            "bridge_pid": self.writer.bridge_pid,
        }
        if self.result_meta:
            out.update(self.result_meta)
        elif self.assistant_chunks:
            joined = "\n".join(self.assistant_chunks)
            out["agent_message"] = joined[: self.writer.inline_message_chars]
            out["agent_message_truncated"] = len(joined) > self.writer.inline_message_chars
        if self.error_message:
            out["error"] = self.error_message
        if self.interrupted_reason:
            out["interrupted_reason"] = self.interrupted_reason
        return out


class ClaudeCodeBackend:
    """Managed Claude Code CLI backend with P1 Event Bridge and session tracking."""

    def __init__(
        self,
        events_root: Path,
        config: Optional[Dict[str, Any]] = None,
        output_limits: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.events_root = Path(events_root)
        self.config = config or {}
        limits = output_limits or {}
        self.inline_msg_chars = int(
            limits.get("inline_agent_message_chars", DEFAULT_INLINE_AGENT_MESSAGE_CHARS)
        )
        self.inline_diff_chars = int(
            limits.get("inline_diff_preview_chars", DEFAULT_INLINE_DIFF_PREVIEW_CHARS)
        )
        self._lock = threading.Lock()
        self._turns: Dict[str, ClaudeTurnState] = {}
        self._sessions: Dict[str, Dict[str, Any]] = {}

    def _binary(self) -> Optional[str]:
        return resolve_claude_binary(str(self.config.get("binary", "auto")))

    def status(self) -> Dict[str, Any]:
        binary = self._binary()
        magpie_info = read_claude_magpie_model()
        with self._lock:
            active_turns = [
                {
                    "session_id": t.real_session_id or t.session_id,
                    "turn_id": t.turn_id,
                    "role": t.role,
                    "status": t.status,
                    "elapsed_seconds": round(time.time() - t.started_at, 1),
                    "tool_calls": t.tool_calls,
                    "events_dir": str(t.writer.events_dir),
                }
                for t in self._turns.values()
                if t.status == "running"
            ]
            sessions = list(self._sessions.values())
        return {
            "enabled": bool(self.config.get("enabled", True)),
            "available": bool(binary),
            "binary": binary,
            "claude_settings": magpie_info,
            "active_turns": active_turns,
            "known_sessions": sessions[-10:],
        }

    def _build_command(
        self,
        binary: str,
        prompt: str,
        role: str,
        session_id: Optional[str],
        fork_session: bool,
        model: Optional[str],
        effort: Optional[str],
        permission_mode: Optional[str],
        max_budget_usd: Optional[float],
        extra_dirs: Optional[List[str]],
    ) -> List[str]:
        cmd: List[str] = [
            binary,
            "-p",
            prompt,
            "--output-format",
            "stream-json",
            "--verbose",
        ]
        if session_id:
            cmd.extend(["--resume", session_id])
            if fork_session:
                cmd.append("--fork-session")
        if model and model not in ("magpie", "default", "latest"):
            cmd.extend(["--model", model])
        if effort and effort in VALID_CLAUDE_EFFORTS:
            cmd.extend(["--effort", effort])

        is_read_only = role in READ_ONLY_ROLES
        eff_perm = "plan" if is_read_only else (permission_mode or "acceptEdits")
        if eff_perm in VALID_PERMISSION_MODES:
            cmd.extend(["--permission-mode", eff_perm])
        if is_read_only:
            cmd.extend(["--disallowedTools", "Edit", "Write", "NotebookEdit"])

        if max_budget_usd is not None and float(max_budget_usd) > 0:
            cmd.extend(["--max-budget-usd", str(float(max_budget_usd))])

        for d in extra_dirs or []:
            if str(d).strip():
                cmd.extend(["--add-dir", str(d)])

        return cmd

    def _run_turn_thread(
        self,
        state: ClaudeTurnState,
        cmd: List[str],
        cwd: str,
        max_tool_calls: Optional[int],
    ) -> None:
        stderr_lines: List[str] = []

        def _drain_stderr(pipe: Any) -> None:
            try:
                for line in pipe:
                    s = line.strip()
                    if s:
                        stderr_lines.append(s)
                        if len(stderr_lines) > 40:
                            stderr_lines.pop(0)
            except Exception:
                pass

        try:
            creationflags = 0
            if sys.platform == "win32":
                creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            proc = subprocess.Popen(
                cmd,
                cwd=cwd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=creationflags,
            )
            state.proc = proc
            err_thread = threading.Thread(
                target=_drain_stderr, args=(proc.stderr,), daemon=True
            )
            err_thread.start()

            assert proc.stdout is not None
            for raw_line in proc.stdout:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(ev, dict):
                    continue
                self._ingest_stream_event(state, ev)
                if (
                    max_tool_calls is not None
                    and state.tool_calls >= max_tool_calls
                    and state.status == "running"
                ):
                    state.status = "paused_by_guard"
                    state.interrupted_reason = (
                        f"Exceeded max_tool_calls={max_tool_calls}"
                    )
                    self._terminate_proc(proc)
                    break

            rc = proc.wait(timeout=15)
            err_thread.join(timeout=2)
            state.stderr_tail = stderr_lines[-10:]

            if state.status == "running":
                if rc == 0 and not state.error_message:
                    state.status = "completed"
                else:
                    state.status = "failed"
                    if not state.error_message:
                        state.error_message = (
                            f"Claude Code exited with code {rc}: "
                            + (" | ".join(state.stderr_tail[-3:]) or "no stderr")
                        )
        except Exception as exc:
            state.status = "failed"
            state.error_message = str(exc)
        finally:
            state.finished_at = time.time()
            full_msg = state.final_text or "\n".join(state.assistant_chunks)
            extra = {
                "role": state.role,
                "cwd": state.cwd,
                "model": state.canonical_model or state.model or "magpie-default",
                "effort": state.effort,
                "tool_calls": state.tool_calls,
                "num_turns": state.num_turns,
                "cost_usd": round(state.cost_usd, 6),
                "usage": state.usage,
                "stderr_tail": state.stderr_tail,
            }
            if state.real_session_id:
                state.writer.session_id = state.real_session_id
            state.result_meta = state.writer.write_result(
                agent_message=full_msg,
                diff="",
                extra=extra,
            )
            term_payload = {
                "role": state.role,
                "tool_calls": state.tool_calls,
                "num_turns": state.num_turns,
                "cost_usd": round(state.cost_usd, 6),
                **state.result_meta,
            }
            if state.error_message:
                term_payload["error"] = state.error_message
            if state.interrupted_reason:
                term_payload["guard_reason"] = state.interrupted_reason
            state.writer.emit(state.status, state.status, term_payload)

            sid = state.real_session_id or state.session_id
            with self._lock:
                self._sessions[sid] = {
                    "session_id": sid,
                    "cwd": state.cwd,
                    "model": state.canonical_model or state.model or "magpie-default",
                    "last_role": state.role,
                    "last_status": state.status,
                    "last_turn_id": state.turn_id,
                    "updated_at": utc_iso(),
                }
                if state.real_session_id and state.real_session_id != state.session_id:
                    self._turns[state.real_session_id] = state
            state.done_event.set()

    def _ingest_stream_event(self, state: ClaudeTurnState, ev: Dict[str, Any]) -> None:
        ev_type = ev.get("type")
        sid = ev.get("session_id")
        if isinstance(sid, str) and sid:
            state.real_session_id = sid

        if ev_type == "assistant":
            msg = ev.get("message") or {}
            if isinstance(msg, dict):
                model_name = msg.get("model")
                if isinstance(model_name, str) and model_name:
                    state.canonical_model = model_name
                content = msg.get("content") or []
                if isinstance(content, list):
                    for block in content:
                        if not isinstance(block, dict):
                            continue
                        btype = block.get("type")
                        if btype == "text" and isinstance(block.get("text"), str):
                            state.assistant_chunks.append(block["text"])
                        elif btype == "tool_use":
                            state.tool_calls += 1
        elif ev_type == "result":
            res_text = ev.get("result")
            if isinstance(res_text, str) and res_text:
                state.final_text = res_text
            if ev.get("is_error"):
                state.error_message = str(res_text or ev.get("subtype") or "Claude error")
            if isinstance(ev.get("num_turns"), int):
                state.num_turns = ev["num_turns"]
            if ev.get("total_cost_usd") is not None:
                try:
                    state.cost_usd = float(ev["total_cost_usd"])
                except (TypeError, ValueError):
                    pass
            if isinstance(ev.get("usage"), dict):
                state.usage = ev["usage"]
            model_usage = ev.get("modelUsage")
            if isinstance(model_usage, dict) and model_usage:
                first_k = next(iter(model_usage.keys()))
                first_v = model_usage.get(first_k) or {}
                if isinstance(first_v, dict) and first_v.get("canonicalModel"):
                    state.canonical_model = str(first_v["canonicalModel"])
                elif first_k:
                    state.canonical_model = str(first_k)

    @staticmethod
    def _terminate_proc(proc: subprocess.Popen[str]) -> None:
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def start_turn(self, args: Dict[str, Any], fork_session: bool = False) -> Dict[str, Any]:
        if not self.config.get("enabled", True):
            return {"backend": "claude", "status": "blocked", "error": "Claude backend is disabled in config."}
        binary = self._binary()
        if not binary:
            return {
                "backend": "claude",
                "status": "error",
                "error": "Claude Code CLI not found. Install it or set OMNI_CLAUDE_BIN.",
            }
        prompt = str(args.get("prompt") or "").strip()
        if not prompt:
            return {"backend": "claude", "status": "error", "error": "prompt is required."}

        role = str(args.get("role") or "code")
        role_cfg = (self.config.get("roles") or {}).get(role) or {}
        cwd = str(args.get("cwd") or os.getcwd())
        if not Path(cwd).exists():
            return {"backend": "claude", "status": "error", "error": f"cwd does not exist: {cwd}"}

        req_session_id = args.get("session_id") or args.get("thread_id")
        if req_session_id is not None:
            req_session_id = str(req_session_id).strip() or None
        model = args.get("model") or role_cfg.get("model") or self.config.get("default_model")
        effort = args.get("effort") or role_cfg.get("effort") or "high"
        permission_mode = args.get("permission_mode") or role_cfg.get("permission_mode")
        if str(args.get("sandbox") or "") == "read-only":
            role = "review" if role == "code" else role
        max_budget_usd = args.get("max_budget_usd")
        if max_budget_usd is None:
            max_budget_usd = role_cfg.get("max_budget_usd")
        max_tool_calls = args.get("max_tool_calls")
        if max_tool_calls is not None:
            max_tool_calls = int(max_tool_calls)
        extra_dirs = args.get("extra_dirs") if isinstance(args.get("extra_dirs"), list) else None

        turn_id = f"cturn-{uuid.uuid4().hex[:10]}"
        placeholder_sid = req_session_id or f"csess-{uuid.uuid4().hex[:10]}"
        writer = TurnEventWriter(
            events_root=self.events_root,
            backend="claude",
            session_id=placeholder_sid,
            turn_id=turn_id,
            inline_message_chars=self.inline_msg_chars,
            inline_diff_chars=self.inline_diff_chars,
        )
        state = ClaudeTurnState(
            session_id=placeholder_sid,
            turn_id=turn_id,
            role=role,
            cwd=cwd,
            model=str(model) if model else None,
            effort=str(effort) if effort else None,
            writer=writer,
        )
        cmd = self._build_command(
            binary=binary,
            prompt=prompt,
            role=role,
            session_id=req_session_id,
            fork_session=fork_session,
            model=str(model) if model else None,
            effort=str(effort) if effort else None,
            permission_mode=str(permission_mode) if permission_mode else None,
            max_budget_usd=float(max_budget_usd) if max_budget_usd is not None else None,
            extra_dirs=extra_dirs,
        )

        with self._lock:
            self._turns[turn_id] = state
            self._turns[placeholder_sid] = state

        worker = threading.Thread(
            target=self._run_turn_thread,
            args=(state, cmd, cwd, max_tool_calls),
            daemon=True,
        )
        worker.start()

        wait_seconds = args.get("wait_seconds")
        timeout = 120.0 if wait_seconds is None else max(0.0, float(wait_seconds))
        if timeout > 0:
            state.done_event.wait(timeout=timeout)
        return state.snapshot()

    def _find_turn(self, args: Dict[str, Any]) -> Optional[ClaudeTurnState]:
        key = args.get("turn_id") or args.get("session_id") or args.get("thread_id")
        if not key:
            return None
        with self._lock:
            return self._turns.get(str(key))

    def wait_turn(self, args: Dict[str, Any]) -> Dict[str, Any]:
        state = self._find_turn(args)
        if not state:
            return {"backend": "claude", "status": "error", "error": "Unknown Claude turn_id/session_id."}
        wait_seconds = args.get("wait_seconds")
        timeout = 120.0 if wait_seconds is None else max(0.0, float(wait_seconds))
        state.done_event.wait(timeout=timeout)
        return state.snapshot()

    def poll_turn(self, args: Dict[str, Any]) -> Dict[str, Any]:
        state = self._find_turn(args)
        if not state:
            return {"backend": "claude", "status": "error", "error": "Unknown Claude turn_id/session_id."}
        return state.snapshot()

    def interrupt_turn(self, args: Dict[str, Any]) -> Dict[str, Any]:
        state = self._find_turn(args)
        if not state:
            return {"backend": "claude", "status": "error", "error": "Unknown Claude turn_id/session_id."}
        if state.status == "running" and state.proc is not None:
            state.status = "interrupted"
            state.interrupted_reason = str(args.get("reason") or "Interrupted by user")
            self._terminate_proc(state.proc)
            state.done_event.wait(timeout=5)
        return state.snapshot()

    def fork_review(self, args: Dict[str, Any]) -> Dict[str, Any]:
        review_args = dict(args)
        review_args["role"] = "review"
        review_args["sandbox"] = "read-only"
        if not review_args.get("prompt"):
            review_args["prompt"] = (
                "Perform a strict read-only audit of the recent changes and identify "
                "any bugs, edge cases, regressions, or missing tests."
            )
        return self.start_turn(review_args, fork_session=True)

    def close_session(self, args: Dict[str, Any]) -> Dict[str, Any]:
        sid = str(args.get("session_id") or args.get("thread_id") or "")
        with self._lock:
            removed = self._sessions.pop(sid, None)
        return {
            "backend": "claude",
            "status": "ok",
            "session_id": sid,
            "removed": bool(removed),
        }

    def shutdown(self) -> None:
        with self._lock:
            turns = list(self._turns.values())
        for t in turns:
            if t.status == "running" and t.proc is not None:
                t.status = "interrupted"
                t.interrupted_reason = "Bridge shutting down"
                self._terminate_proc(t.proc)
