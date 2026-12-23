"""DeepSeek Harness (`dsh`) CLI backend adapter for omni-bridge.

Runs `dsh --profile headless --json --permission-mode <mode> --approval-policy <policy> -`
(feeding the task prompt over stdin to avoid Windows command-line length limits),
persists full untruncated outputs to `<events_dir>/result.json`, and emits P1
atomic event files compatible with `scripts/watch_turn.py`.

Persisted sessions live in `$DSH_HOME/sessions`, so humans can inspect and take
over any session at any time in DeepSeek Harness Desktop or via
`dsh tui --resume <session_id>`.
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

READ_ONLY_ROLES = frozenset({"review", "brainstorm", "council"})
VALID_DSH_PERMISSIONS = frozenset(
    {"read-only", "workspace-write", "danger-full-access"}
)
VALID_APPROVAL_POLICIES = frozenset({"ask", "never"})


def resolve_dsh_binary(configured: str = "auto") -> Optional[str]:
    """Locate the DeepSeek Harness (`dsh` / `dsh.cmd`) CLI on Windows, macOS, or Linux."""
    env_bin = os.environ.get("OMNI_DSH_BIN") or os.environ.get("DSH_BIN")
    if env_bin and Path(env_bin).expanduser().exists():
        return str(Path(env_bin).expanduser())

    if configured and configured != "auto":
        p = Path(configured).expanduser()
        if p.exists():
            return str(p)
        found = shutil.which(configured)
        if found:
            return found

    for name in ("dsh", "dsh.cmd", "dsh.exe"):
        found = shutil.which(name)
        if found:
            return found

    home = Path.home()
    candidates = [
        Path(r"D:\DeepSeek Harness\resources\runtime\cli\bin\dsh.cmd"),
        Path(r"C:\Program Files\DeepSeek Harness\resources\runtime\cli\bin\dsh.cmd"),
        home / "AppData" / "Local" / "Programs" / "DeepSeek Harness" / "resources" / "runtime" / "cli" / "bin" / "dsh.cmd",
        home / ".local" / "bin" / "dsh",
        Path("/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh"),
    ]
    for cand in candidates:
        if cand.exists():
            return str(cand)
    return None


class DshTurnState:
    """In-memory state for a single DeepSeek Harness headless turn."""

    def __init__(
        self,
        session_id: str,
        turn_id: str,
        role: str,
        cwd: str,
        permission_mode: str,
        profile: str,
        writer: TurnEventWriter,
    ) -> None:
        self.session_id = session_id
        self.turn_id = turn_id
        self.role = role
        self.cwd = cwd
        self.permission_mode = permission_mode
        self.profile = profile
        self.writer = writer
        self.started_at = time.time()
        self.finished_at: Optional[float] = None
        self.status = "running"
        self.done_event = threading.Event()
        self.proc: Optional[subprocess.Popen[str]] = None
        self.real_session_id: Optional[str] = None
        self.model: Optional[str] = None
        self.tool_calls = 0
        self.model_steps = 0
        self.num_turns = 0
        self.usage: Dict[str, Any] = {}
        self.assistant_chunks: List[str] = []
        self.final_text = ""
        self.stderr_tail: List[str] = []
        self.error_message: Optional[str] = None
        self.error_code: Optional[str] = None
        self.result_meta: Dict[str, Any] = {}
        self.interrupted_reason: Optional[str] = None

    def snapshot(self) -> Dict[str, Any]:
        sid = self.real_session_id or self.session_id
        elapsed = round((self.finished_at or time.time()) - self.started_at, 2)
        out: Dict[str, Any] = {
            "backend": "dsh",
            "status": self.status,
            "session_id": sid,
            "thread_id": sid,
            "turn_id": self.turn_id,
            "role": self.role,
            "cwd": self.cwd,
            "profile": self.profile,
            "permission_mode": self.permission_mode,
            "model": self.model or "dsh-default",
            "elapsed_seconds": elapsed,
            "tool_calls": self.tool_calls,
            "model_steps": self.model_steps,
            "num_turns": self.num_turns,
            "usage": self.usage,
            "resume_command": f"dsh tui --resume {sid}",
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
        if self.error_code:
            out["error_code"] = self.error_code
        if self.interrupted_reason:
            out["interrupted_reason"] = self.interrupted_reason
        return out


class DshBackend:
    """Managed DeepSeek Harness (`dsh`) headless backend with P1 Event Bridge."""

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
        self._turns: Dict[str, DshTurnState] = {}
        self._sessions: Dict[str, Dict[str, Any]] = {}

    def _binary(self) -> Optional[str]:
        return resolve_dsh_binary(str(self.config.get("binary", "auto")))

    def status(self) -> Dict[str, Any]:
        binary = self._binary()
        with self._lock:
            active_turns = [
                {
                    "session_id": t.real_session_id or t.session_id,
                    "turn_id": t.turn_id,
                    "role": t.role,
                    "status": t.status,
                    "elapsed_seconds": round(time.time() - t.started_at, 1),
                    "tool_calls": t.tool_calls,
                    "model_steps": t.model_steps,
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
            "profile": str(self.config.get("profile", "headless")),
            "deepseek_api_key_env_set": bool(os.environ.get("DEEPSEEK_API_KEY")),
            "active_turns": active_turns,
            "known_sessions": sessions[-10:],
        }

    def _build_command(
        self,
        binary: str,
        profile: str,
        role: str,
        session_id: Optional[str],
        sandbox: Optional[str],
        permission_mode: Optional[str],
        approval_policy: Optional[str],
        extra_dirs: Optional[List[str]],
    ) -> tuple[List[str], str]:
        is_read_only = role in READ_ONLY_ROLES or sandbox == "read-only"
        if is_read_only:
            eff_perm = "read-only"
            eff_approval = "never"
        else:
            cand = sandbox or permission_mode or "workspace-write"
            eff_perm = cand if cand in VALID_DSH_PERMISSIONS else "workspace-write"
            pol = approval_policy or str(self.config.get("approval_policy", "never"))
            eff_approval = pol if pol in VALID_APPROVAL_POLICIES else "never"

        cmd: List[str] = [
            binary,
            "--profile",
            profile,
            "--json",
            "--permission-mode",
            eff_perm,
            "--approval-policy",
            eff_approval,
        ]
        if session_id:
            cmd.extend(["--session-id", session_id])
        if eff_perm == "workspace-write":
            for d in extra_dirs or []:
                if str(d).strip():
                    cmd.extend(["--add-dir", str(d)])
        # Read task text from stdin to avoid shell/Windows argv length limits
        cmd.append("-")
        return cmd, eff_perm

    def _run_turn_thread(
        self,
        state: DshTurnState,
        cmd: List[str],
        prompt: str,
        cwd: str,
        max_tool_calls: Optional[int],
        max_model_steps: Optional[int],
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
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=creationflags,
            )
            state.proc = proc
            if proc.stdin is not None:
                try:
                    proc.stdin.write(prompt)
                    proc.stdin.close()
                except Exception:
                    pass

            err_thread = threading.Thread(
                target=_drain_stderr, args=(proc.stderr,), daemon=True
            )
            err_thread.start()

            assert proc.stdout is not None
            for raw_line in proc.stdout:
                line = raw_line.strip()
                if not line or not line.startswith("{"):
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
                if (
                    max_model_steps is not None
                    and state.model_steps >= max_model_steps
                    and state.status == "running"
                ):
                    state.status = "paused_by_guard"
                    state.interrupted_reason = (
                        f"Exceeded max_model_steps={max_model_steps}"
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
                            f"DeepSeek Harness exited with code {rc}: "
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
                "profile": state.profile,
                "permission_mode": state.permission_mode,
                "model": state.model or "dsh-default",
                "tool_calls": state.tool_calls,
                "model_steps": state.model_steps,
                "num_turns": state.num_turns,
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
                "model_steps": state.model_steps,
                "num_turns": state.num_turns,
                **state.result_meta,
            }
            if state.error_message:
                term_payload["error"] = state.error_message
            if state.error_code:
                term_payload["error_code"] = state.error_code
            if state.interrupted_reason:
                term_payload["guard_reason"] = state.interrupted_reason
            state.writer.emit(state.status, state.status, term_payload)

            sid = state.real_session_id or state.session_id
            with self._lock:
                self._sessions[sid] = {
                    "session_id": sid,
                    "cwd": state.cwd,
                    "profile": state.profile,
                    "permission_mode": state.permission_mode,
                    "model": state.model or "dsh-default",
                    "last_role": state.role,
                    "last_status": state.status,
                    "last_turn_id": state.turn_id,
                    "resume_command": f"dsh tui --resume {sid}",
                    "updated_at": utc_iso(),
                }
                if state.real_session_id and state.real_session_id != state.session_id:
                    self._turns[state.real_session_id] = state
            state.done_event.set()

    def _ingest_stream_event(self, state: DshTurnState, ev: Dict[str, Any]) -> None:
        ev_type = str(ev.get("type") or "")
        sid = ev.get("sessionId") or ev.get("session_id")
        if isinstance(sid, str) and sid:
            state.real_session_id = sid

        model = ev.get("model")
        if isinstance(model, str) and model:
            state.model = model

        if isinstance(ev.get("usage"), dict) and ev["usage"]:
            state.usage = ev["usage"]

        if ev_type == "status":
            phase = str(ev.get("phase") or "")
            if phase == "turn_start":
                state.num_turns = max(state.num_turns, int(ev.get("turn") or 1))
            elif phase == "step_start":
                state.model_steps += 1
            elif phase in ("tool_start", "tool_call"):
                state.tool_calls += 1
            elif phase == "turn_end":
                reason = ev.get("reason")
                if isinstance(reason, dict) and reason.get("kind") == "error":
                    err = reason.get("error") or {}
                    if isinstance(err, dict):
                        state.error_message = str(err.get("message") or "DSH turn error")
                        if err.get("code"):
                            state.error_code = str(err["code"])
        elif ev_type in ("tool_call", "tool_use", "tool_start"):
            state.tool_calls += 1
        elif ev_type in ("assistant", "message", "text", "delta"):
            txt = ev.get("text") or ev.get("delta") or ev.get("content")
            if isinstance(txt, str) and txt:
                state.assistant_chunks.append(txt)
        elif ev_type == "final":
            txt = ev.get("text")
            if isinstance(txt, str) and txt:
                state.final_text = txt
            reason = ev.get("reason")
            if isinstance(reason, dict) and reason.get("kind") == "error":
                err = reason.get("error") or {}
                if isinstance(err, dict):
                    state.error_message = str(err.get("message") or "DSH error")
                    if err.get("code"):
                        state.error_code = str(err["code"])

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

    def start_turn(self, args: Dict[str, Any]) -> Dict[str, Any]:
        if not self.config.get("enabled", True):
            return {
                "backend": "dsh",
                "status": "blocked",
                "error": "DeepSeek Harness (dsh) backend is disabled in config.",
            }
        binary = self._binary()
        if not binary:
            return {
                "backend": "dsh",
                "status": "error",
                "error": "DeepSeek Harness CLI (`dsh` / `dsh.cmd`) not found. Install DeepSeek Harness or set OMNI_DSH_BIN.",
            }
        prompt = str(args.get("prompt") or "").strip()
        if not prompt:
            return {"backend": "dsh", "status": "error", "error": "prompt is required."}

        role = str(args.get("role") or "code")
        role_cfg = (self.config.get("roles") or {}).get(role) or {}
        cwd = str(args.get("cwd") or os.getcwd())
        if not Path(cwd).exists():
            return {"backend": "dsh", "status": "error", "error": f"cwd does not exist: {cwd}"}

        req_session_id = args.get("session_id") or args.get("thread_id")
        if req_session_id is not None:
            req_session_id = str(req_session_id).strip() or None

        profile = str(args.get("profile") or self.config.get("profile") or "headless")
        sandbox = args.get("sandbox") or role_cfg.get("sandbox")
        permission_mode = args.get("permission_mode") or role_cfg.get("permission_mode")
        approval_policy = args.get("approval_policy") or role_cfg.get("approval_policy")
        max_tool_calls = args.get("max_tool_calls") or role_cfg.get("max_tool_calls")
        max_model_steps = args.get("max_model_steps") or role_cfg.get("max_model_steps")
        extra_dirs = args.get("extra_dirs") or []
        wait_seconds = float(args.get("wait_seconds") if args.get("wait_seconds") is not None else 90.0)

        turn_id = f"dsh-{uuid.uuid4().hex[:12]}"
        tracking_sid = req_session_id or f"pending-{turn_id}"
        writer = TurnEventWriter(
            events_root=self.events_root,
            backend="dsh",
            session_id=tracking_sid,
            turn_id=turn_id,
            inline_message_chars=self.inline_msg_chars,
            inline_diff_chars=self.inline_diff_chars,
        )
        cmd, eff_perm = self._build_command(
            binary=binary,
            profile=profile,
            role=role,
            session_id=req_session_id,
            sandbox=str(sandbox) if sandbox else None,
            permission_mode=str(permission_mode) if permission_mode else None,
            approval_policy=str(approval_policy) if approval_policy else None,
            extra_dirs=extra_dirs,
        )
        state = DshTurnState(
            session_id=tracking_sid,
            turn_id=turn_id,
            role=role,
            cwd=cwd,
            permission_mode=eff_perm,
            profile=profile,
            writer=writer,
        )
        with self._lock:
            self._turns[turn_id] = state
            self._turns[tracking_sid] = state

        worker = threading.Thread(
            target=self._run_turn_thread,
            args=(
                state,
                cmd,
                prompt,
                cwd,
                int(max_tool_calls) if max_tool_calls is not None else None,
                int(max_model_steps) if max_model_steps is not None else None,
            ),
            daemon=True,
            name=f"dsh-{turn_id}",
        )
        worker.start()

        if wait_seconds > 0:
            state.done_event.wait(timeout=wait_seconds)
        return state.snapshot()

    def _find_turn(self, args: Dict[str, Any]) -> Optional[DshTurnState]:
        key = args.get("turn_id") or args.get("session_id") or args.get("thread_id")
        if not key:
            return None
        with self._lock:
            return self._turns.get(str(key))

    def wait_turn(self, args: Dict[str, Any]) -> Dict[str, Any]:
        state = self._find_turn(args)
        if not state:
            return {"backend": "dsh", "status": "error", "error": "Unknown dsh turn_id / session_id."}
        wait_seconds = float(args.get("wait_seconds") if args.get("wait_seconds") is not None else 90.0)
        if wait_seconds > 0:
            state.done_event.wait(timeout=wait_seconds)
        return state.snapshot()

    def poll_turn(self, args: Dict[str, Any]) -> Dict[str, Any]:
        state = self._find_turn(args)
        if not state:
            return {"backend": "dsh", "status": "error", "error": "Unknown dsh turn_id / session_id."}
        return state.snapshot()

    def interrupt_turn(self, args: Dict[str, Any]) -> Dict[str, Any]:
        state = self._find_turn(args)
        if not state:
            return {"backend": "dsh", "status": "error", "error": "Unknown dsh turn_id / session_id."}
        if state.status == "running" and state.proc is not None:
            state.status = "interrupted"
            state.interrupted_reason = str(args.get("reason") or "Interrupted by caller")
            self._terminate_proc(state.proc)
            state.done_event.wait(timeout=5)
        return state.snapshot()

    def close_session(self, args: Dict[str, Any]) -> Dict[str, Any]:
        sid = str(args.get("session_id") or args.get("thread_id") or "").strip()
        if not sid:
            return {"backend": "dsh", "status": "error", "error": "session_id is required."}
        with self._lock:
            self._sessions.pop(sid, None)
            self._turns.pop(sid, None)
        return {"backend": "dsh", "status": "closed", "session_id": sid}

    def shutdown(self) -> None:
        with self._lock:
            turns = list(self._turns.values())
        for t in turns:
            if t.status == "running" and t.proc is not None:
                self._terminate_proc(t.proc)
