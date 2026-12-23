#!/usr/bin/env python3
"""omni-bridge MCP Server — Multi-Backend Control Plane for Gemini / Antigravity.

Connects Gemini / Antigravity to:
  1. OpenAI Codex (`codex app-server --stdio`) — warm persistent threads,
     Prompt Cache reuse, lock ownership, hard quota/credit breakers, auto-compact.
  2. Claude Code CLI (`claude -p --output-format stream-json`, including Magpie
     gateway models such as GLM-5.4, DeepSeek V4 Pro, Kimi K3.1 Pro).
  3. Dual-Brain Deep Council (`omni_council`) — structured read-only adversarial
     consensus between Gemini and GPT (`effort=max`) or Claude before execution.

Zero external dependencies (Python 3.10+ stdlib only).
Preserves 100% backward-compatible `codex_*` aliases when enabled in config.
"""

from __future__ import annotations

import concurrent.futures
import json
import sys
import threading
import traceback
from pathlib import Path
from typing import Any, Dict, List, Optional

# Ensure repository root is importable when launched as `python server/omni_bridge_mcp.py`
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from server import codex_bridge_mcp as legacy_codex
from server.backends.claude_backend import ClaudeCodeBackend
from server.backends.dsh_backend import DshBackend
from server.core.config import load_omni_config
from server.core.council import (
    DEFAULT_MAX_COUNCIL_ROUNDS,
    build_council_prompt,
    new_council_id,
    save_council_record,
)
from server.core.magpie_quota import DEFAULT_MAGPIE_GATEWAY_URL, fetch_magpie_quotas

OMNI_SERVER_NAME = "omni-bridge"
OMNI_SERVER_VERSION = "1.1.0"
MCP_PROTOCOL_VERSION = legacy_codex.MCP_PROTOCOL_VERSION


OMNI_MCP_TOOLS: List[Dict[str, Any]] = [
    {
        "name": "omni_status",
        "description": (
            "Return unified status across all omni-bridge backends: Codex warm threads & "
            "quota guardrails, Claude Code sessions & Magpie model, DeepSeek Harness (dsh) "
            "sessions, 0-token Magpie provider quotas (Codex/Zhipu/Kimi/DeepSeek), and optional fleet monitor."
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "omni_start",
        "description": (
            "Start or continue a turn on an explicitly selected backend ('codex', 'claude', or 'dsh'). "
            "No hidden auto-routing. Uses P1 Event Bridge for 0-token async watching."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["backend", "prompt"],
            "properties": {
                "backend": {
                    "type": "string",
                    "enum": ["codex", "claude", "dsh"],
                    "description": "Explicit target backend: 'codex' (OpenAI Codex app-server), 'claude' (Claude Code CLI / Magpie), or 'dsh' (DeepSeek Harness headless CLI).",
                },
                "prompt": {"type": "string", "description": "Task prompt (concise English recommended)."},
                "cwd": {"type": "string", "description": "Workspace directory."},
                "role": {
                    "type": "string",
                    "enum": ["code", "review", "brainstorm", "council"],
                    "default": "code",
                },
                "session_id": {"type": "string", "description": "Existing session_id / thread_id to resume."},
                "thread_id": {"type": "string", "description": "Alias for session_id (Codex compatibility)."},
                "model": {"type": "string", "description": "Optional explicit model override."},
                "effort": {
                    "type": "string",
                    "enum": ["low", "medium", "high", "xhigh", "max", "ultra"],
                },
                "sandbox": {
                    "type": "string",
                    "enum": ["read-only", "workspace-write", "danger-full-access"],
                },
                "permission_mode": {
                    "type": "string",
                    "enum": ["acceptEdits", "auto", "bypassPermissions", "manual", "dontAsk", "plan"],
                },
                "max_budget_usd": {"type": "number", "description": "Claude Code per-turn USD cap."},
                "max_tool_calls": {"type": "integer"},
                "max_model_steps": {"type": "integer"},
                "max_turn_blended_tokens": {"type": "integer"},
                "wait_seconds": {
                    "type": "number",
                    "description": "Set to 5 for long tasks (>1 min) and attach scripts/watch_turn.py.",
                },
                "allow_xhigh": {"type": "boolean"},
                "allow_elevated_tier": {"type": "boolean"},
                "service_tier": {"type": "string", "enum": ["default", "priority", "ultrafast"]},
                "override_24h_quota": {"type": "boolean"},
                "override_quota": {"type": "boolean"},
                "allow_credit_spend": {"type": "boolean"},
                "extra_dirs": {"type": "array", "items": {"type": "string"}},
            },
        },
    },
    {
        "name": "omni_council",
        "description": (
            "Dual-Brain Deep Council: Gemini submits its independent position and invokes a "
            "strictly READ-ONLY peer brain (default Codex effort='max', or Claude) for "
            "anti-sycophancy critique and convergence (max 2 rounds) before execution."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["topic", "gemini_position"],
            "properties": {
                "topic": {"type": "string", "description": "Core problem, architecture decision, or investigation topic."},
                "gemini_position": {
                    "type": "string",
                    "description": "Gemini's own independent analysis, thesis, assumptions, and blind spots.",
                },
                "backend": {
                    "type": "string",
                    "enum": ["codex", "claude", "dsh"],
                    "default": "codex",
                    "description": "Peer brain to deliberate with (default: 'codex').",
                },
                "round": {
                    "type": "integer",
                    "default": 1,
                    "description": "Council round (1 = independent critique, 2 = final convergence).",
                },
                "council_id": {"type": "string", "description": "Council ID returned from Round 1 when running Round 2."},
                "session_id": {"type": "string", "description": "Optional existing thread/session ID to continue."},
                "cwd": {"type": "string", "description": "Workspace directory for read-only evidence inspection."},
                "open_questions": {"type": "array", "items": {"type": "string"}},
                "evidence_paths": {"type": "array", "items": {"type": "string"}},
                "previous_disagreements": {"type": "string"},
                "model": {"type": "string"},
                "effort": {
                    "type": "string",
                    "enum": ["high", "xhigh", "max"],
                    "default": "max",
                },
                "wait_seconds": {"type": "number"},
                "max_budget_usd": {"type": "number"},
                "override_quota": {"type": "boolean"},
            },
        },
    },
    {
        "name": "omni_wait",
        "description": "Wait for a running Codex, Claude, or DSH turn to finish or hit a guardrail.",
        "inputSchema": {
            "type": "object",
            "required": ["backend"],
            "properties": {
                "backend": {"type": "string", "enum": ["codex", "claude", "dsh"]},
                "session_id": {"type": "string"},
                "thread_id": {"type": "string"},
                "turn_id": {"type": "string"},
                "wait_seconds": {"type": "number"},
            },
        },
    },
    {
        "name": "omni_poll",
        "description": "Non-blocking snapshot of a Codex, Claude, or DSH turn.",
        "inputSchema": {
            "type": "object",
            "required": ["backend"],
            "properties": {
                "backend": {"type": "string", "enum": ["codex", "claude", "dsh"]},
                "session_id": {"type": "string"},
                "thread_id": {"type": "string"},
                "turn_id": {"type": "string"},
            },
        },
    },
    {
        "name": "omni_steer",
        "description": "Send mid-turn guidance to an active Codex turn.",
        "inputSchema": {
            "type": "object",
            "required": ["backend", "message"],
            "properties": {
                "backend": {"type": "string", "enum": ["codex", "claude", "dsh"]},
                "session_id": {"type": "string"},
                "thread_id": {"type": "string"},
                "message": {"type": "string"},
            },
        },
    },
    {
        "name": "omni_respond",
        "description": "Respond to a pending Codex approval or user-input prompt.",
        "inputSchema": {
            "type": "object",
            "required": ["backend"],
            "properties": {
                "backend": {"type": "string", "enum": ["codex", "claude", "dsh"]},
                "session_id": {"type": "string"},
                "thread_id": {"type": "string"},
                "request_id": {"type": "string"},
                "decision": {"type": "string"},
                "answers": {"type": "object"},
                "wait_seconds": {"type": "number"},
            },
        },
    },
    {
        "name": "omni_fork_review",
        "description": "Fork an existing Codex thread or Claude session into a strictly read-only review (or launch a read-only DSH review).",
        "inputSchema": {
            "type": "object",
            "required": ["backend"],
            "properties": {
                "backend": {"type": "string", "enum": ["codex", "claude", "dsh"]},
                "session_id": {"type": "string"},
                "thread_id": {"type": "string"},
                "cwd": {"type": "string"},
                "prompt": {"type": "string"},
                "model": {"type": "string"},
                "effort": {"type": "string", "enum": ["low", "medium", "high", "xhigh", "max", "ultra"]},
                "wait_seconds": {"type": "number"},
                "allow_xhigh": {"type": "boolean"},
                "max_budget_usd": {"type": "number"},
            },
        },
    },
    {
        "name": "omni_interrupt",
        "description": "Interrupt an active Codex, Claude, or DSH turn.",
        "inputSchema": {
            "type": "object",
            "required": ["backend"],
            "properties": {
                "backend": {"type": "string", "enum": ["codex", "claude", "dsh"]},
                "session_id": {"type": "string"},
                "thread_id": {"type": "string"},
                "turn_id": {"type": "string"},
                "reason": {"type": "string"},
            },
        },
    },
    {
        "name": "omni_close",
        "description": "Release a Codex thread or remove a Claude/DSH session from active tracking.",
        "inputSchema": {
            "type": "object",
            "required": ["backend"],
            "properties": {
                "backend": {"type": "string", "enum": ["codex", "claude", "dsh"]},
                "session_id": {"type": "string"},
                "thread_id": {"type": "string"},
            },
        },
    },
]


class OmniBridge:
    """Unified multi-backend coordinator hosting CodexBridge + ClaudeCodeBackend + DshBackend."""

    def __init__(
        self,
        codex_bridge: Optional[legacy_codex.CodexBridge] = None,
        claude_backend: Optional[ClaudeCodeBackend] = None,
        dsh_backend: Optional[DshBackend] = None,
        omni_config: Optional[Dict[str, Any]] = None,
    ) -> None:
        if omni_config is None:
            cfg, cfg_path, cfg_loaded = load_omni_config()
            self.omni_config = cfg
            self.omni_config_path = cfg_path
            self.omni_config_loaded = cfg_loaded
        else:
            self.omni_config = omni_config
            self.omni_config_path = Path("<injected>")
            self.omni_config_loaded = True

        self.codex = codex_bridge or legacy_codex.CodexBridge(
            ledger_path=legacy_codex.resolve_default_ledger_path()
        )
        self.events_root = getattr(
            self.codex, "events_dir", legacy_codex.resolve_default_events_dir()
        )
        backends_cfg = self.omni_config.get("backends") or {}
        claude_cfg = backends_cfg.get("claude") or {}
        dsh_cfg = backends_cfg.get("dsh") or {}
        output_limits = self.omni_config.get("output_limits") or {}
        self.claude = claude_backend or ClaudeCodeBackend(
            events_root=self.events_root,
            config=claude_cfg,
            output_limits=output_limits,
        )
        self.dsh = dsh_backend or DshBackend(
            events_root=self.events_root,
            config=dsh_cfg,
            output_limits=output_limits,
        )

    @property
    def legacy_aliases_enabled(self) -> bool:
        return bool(self.omni_config.get("enable_legacy_codex_aliases", True))

    def _normalize_codex_args(self, args: Dict[str, Any]) -> Dict[str, Any]:
        out = dict(args)
        if not out.get("thread_id") and out.get("session_id"):
            out["thread_id"] = out["session_id"]
        out.pop("backend", None)
        out.pop("session_id", None)
        out.pop("permission_mode", None)
        out.pop("max_budget_usd", None)
        out.pop("extra_dirs", None)
        if out.get("role") == "council":
            out["role"] = "review"
            out["sandbox"] = "read-only"
        return out

    def tool_omni_status(self) -> Dict[str, Any]:
        codex_stat = self.codex.tool_status()
        claude_stat = self.claude.status()
        dsh_stat = self.dsh.status()
        magpie_cfg = self.omni_config.get("magpie") or {}
        magpie_stat: Dict[str, Any] = {"enabled": False}
        if magpie_cfg.get("enabled", True):
            gw = str(magpie_cfg.get("gateway_url") or DEFAULT_MAGPIE_GATEWAY_URL)
            magpie_stat = fetch_magpie_quotas(gateway_url=gw)
            magpie_stat["enabled"] = True

        return {
            "status": "ok",
            "server": {"name": OMNI_SERVER_NAME, "version": OMNI_SERVER_VERSION},
            "config_path": str(self.omni_config_path),
            "config_loaded": self.omni_config_loaded,
            "legacy_codex_aliases": self.legacy_aliases_enabled,
            "council": self.omni_config.get("council") or {
                "default_backend": "codex",
                "max_rounds": DEFAULT_MAX_COUNCIL_ROUNDS,
                "strict_read_only": True,
            },
            "backends": {
                "codex": codex_stat,
                "claude": claude_stat,
                "dsh": dsh_stat,
            },
            "magpie_quotas": magpie_stat,
        }

    def tool_omni_start(self, args: Dict[str, Any]) -> Dict[str, Any]:
        backend = str(args.get("backend") or "").strip().lower()
        if backend not in ("codex", "claude", "dsh"):
            return {
                "status": "error",
                "error": "Explicit backend is required ('codex', 'claude', or 'dsh'). Auto-routing is disabled.",
            }
        if backend == "codex":
            res = self.codex.tool_start(self._normalize_codex_args(args))
            res.setdefault("backend", "codex")
            if res.get("thread_id") and not res.get("session_id"):
                res["session_id"] = res["thread_id"]
            return res
        if backend == "dsh":
            return self.dsh.start_turn(args)
        return self.claude.start_turn(args)

    def tool_omni_council(self, args: Dict[str, Any]) -> Dict[str, Any]:
        council_cfg = self.omni_config.get("council") or {}
        max_rounds = int(council_cfg.get("max_rounds", DEFAULT_MAX_COUNCIL_ROUNDS))
        round_num = int(args.get("round") or 1)
        if round_num < 1 or round_num > max_rounds:
            return {
                "status": "blocked",
                "error": f"Council round {round_num} exceeds max_rounds={max_rounds}. Synthesize consensus and proceed to execution.",
            }

        topic = str(args.get("topic") or "").strip()
        gemini_position = str(args.get("gemini_position") or "").strip()
        if not topic or not gemini_position:
            return {
                "status": "error",
                "error": "Both 'topic' and 'gemini_position' are required for Dual-Brain Deep Council.",
            }

        backend = str(args.get("backend") or council_cfg.get("default_backend") or "codex").strip().lower()
        if backend not in ("codex", "claude", "dsh"):
            return {"status": "error", "error": f"Unsupported council backend: {backend}"}

        council_id = str(args.get("council_id") or "").strip() or new_council_id()
        prompt = build_council_prompt(
            topic=topic,
            gemini_position=gemini_position,
            round_num=round_num,
            max_rounds=max_rounds,
            open_questions=args.get("open_questions"),
            evidence_paths=args.get("evidence_paths"),
            previous_disagreements=args.get("previous_disagreements"),
        )

        effort = str(args.get("effort") or "max")
        start_args: Dict[str, Any] = {
            "backend": backend,
            "prompt": prompt,
            "role": "council",
            "sandbox": "read-only",
            "effort": effort,
            "allow_xhigh": True,
        }
        for key in ("cwd", "session_id", "thread_id", "model", "wait_seconds", "max_budget_usd", "override_quota"):
            if args.get(key) is not None:
                start_args[key] = args[key]

        peer_res = self.tool_omni_start(start_args)
        record_path = save_council_record(
            events_root=self.events_root,
            council_id=council_id,
            round_num=round_num,
            backend=backend,
            topic=topic,
            gemini_position=gemini_position,
            peer_response=peer_res,
        )
        out = dict(peer_res)
        out["council_id"] = council_id
        out["council_round"] = round_num
        out["council_max_rounds"] = max_rounds
        out["council_record_path"] = str(record_path)
        out["strict_read_only"] = True
        return out

    def tool_omni_wait(self, args: Dict[str, Any]) -> Dict[str, Any]:
        backend = str(args.get("backend") or "").strip().lower()
        if backend == "codex":
            res = self.codex.tool_wait(self._normalize_codex_args(args))
            res.setdefault("backend", "codex")
            return res
        if backend == "claude":
            return self.claude.wait_turn(args)
        if backend == "dsh":
            return self.dsh.wait_turn(args)
        return {"status": "error", "error": "backend ('codex', 'claude', or 'dsh') is required."}

    def tool_omni_poll(self, args: Dict[str, Any]) -> Dict[str, Any]:
        backend = str(args.get("backend") or "").strip().lower()
        if backend == "codex":
            res = self.codex.tool_poll(self._normalize_codex_args(args))
            res.setdefault("backend", "codex")
            return res
        if backend == "claude":
            return self.claude.poll_turn(args)
        if backend == "dsh":
            return self.dsh.poll_turn(args)
        return {"status": "error", "error": "backend ('codex', 'claude', or 'dsh') is required."}

    def tool_omni_steer(self, args: Dict[str, Any]) -> Dict[str, Any]:
        backend = str(args.get("backend") or "").strip().lower()
        if backend == "codex":
            return self.codex.tool_steer(self._normalize_codex_args(args))
        if backend in ("claude", "dsh"):
            return {
                "backend": backend,
                "status": "error",
                "error": f"{backend} headless turns do not support mid-turn steer; use omni_interrupt or follow up with session_id.",
            }
        return {"status": "error", "error": "backend ('codex', 'claude', or 'dsh') is required."}

    def tool_omni_respond(self, args: Dict[str, Any]) -> Dict[str, Any]:
        backend = str(args.get("backend") or "").strip().lower()
        if backend == "codex":
            return self.codex.tool_respond(self._normalize_codex_args(args))
        if backend in ("claude", "dsh"):
            return {
                "backend": backend,
                "status": "error",
                "error": f"{backend} headless turns use --permission-mode / --approval-policy rather than interactive omni_respond.",
            }
        return {"status": "error", "error": "backend ('codex', 'claude', or 'dsh') is required."}

    def tool_omni_fork_review(self, args: Dict[str, Any]) -> Dict[str, Any]:
        backend = str(args.get("backend") or "").strip().lower()
        if backend == "codex":
            res = self.codex.tool_fork_review(self._normalize_codex_args(args))
            res.setdefault("backend", "codex")
            return res
        if backend == "claude":
            return self.claude.fork_review(args)
        if backend == "dsh":
            rev_args = dict(args)
            rev_args["role"] = "review"
            rev_args["sandbox"] = "read-only"
            rev_args.setdefault("prompt", "Perform a strict read-only review of the workspace and summarize findings.")
            return self.dsh.start_turn(rev_args)
        return {"status": "error", "error": "backend ('codex', 'claude', or 'dsh') is required."}

    def tool_omni_interrupt(self, args: Dict[str, Any]) -> Dict[str, Any]:
        backend = str(args.get("backend") or "").strip().lower()
        if backend == "codex":
            return self.codex.tool_interrupt(self._normalize_codex_args(args))
        if backend == "claude":
            return self.claude.interrupt_turn(args)
        if backend == "dsh":
            return self.dsh.interrupt_turn(args)
        return {"status": "error", "error": "backend ('codex', 'claude', or 'dsh') is required."}

    def tool_omni_close(self, args: Dict[str, Any]) -> Dict[str, Any]:
        backend = str(args.get("backend") or "").strip().lower()
        if backend == "codex":
            return self.codex.tool_close(self._normalize_codex_args(args))
        if backend == "claude":
            return self.claude.close_session(args)
        if backend == "dsh":
            return self.dsh.close_session(args)
        return {"status": "error", "error": "backend ('codex', 'claude', or 'dsh') is required."}

    def shutdown(self) -> None:
        try:
            self.claude.shutdown()
        finally:
            try:
                self.dsh.shutdown()
            finally:
                self.codex.shutdown()


class OmniMCPStdioServer:
    """Concurrent JSON-RPC 2.0 MCP stdio server for omni-bridge."""

    def __init__(self, bridge: OmniBridge) -> None:
        self.bridge = bridge
        self._out_lock = threading.Lock()

    def _tool_list(self) -> List[Dict[str, Any]]:
        tools = list(OMNI_MCP_TOOLS)
        if self.bridge.legacy_aliases_enabled:
            tools.extend(legacy_codex.MCP_TOOLS)
        return tools

    def _write_json(self, obj: Dict[str, Any]) -> None:
        line = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
        with self._out_lock:
            sys.stdout.write(line + "\n")
            sys.stdout.flush()

    def _dispatch_tool(self, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        if name == "omni_status":
            return self.bridge.tool_omni_status()
        if name == "omni_start":
            return self.bridge.tool_omni_start(args)
        if name == "omni_council":
            return self.bridge.tool_omni_council(args)
        if name == "omni_wait":
            return self.bridge.tool_omni_wait(args)
        if name == "omni_poll":
            return self.bridge.tool_omni_poll(args)
        if name == "omni_steer":
            return self.bridge.tool_omni_steer(args)
        if name == "omni_respond":
            return self.bridge.tool_omni_respond(args)
        if name == "omni_fork_review":
            return self.bridge.tool_omni_fork_review(args)
        if name == "omni_interrupt":
            return self.bridge.tool_omni_interrupt(args)
        if name == "omni_close":
            return self.bridge.tool_omni_close(args)

        # 100% backward-compatible legacy codex_* aliases
        if self.bridge.legacy_aliases_enabled:
            if name == "codex_status":
                return self.bridge.codex.tool_status()
            if name == "codex_start":
                return self.bridge.codex.tool_start(args)
            if name == "codex_wait":
                return self.bridge.codex.tool_wait(args)
            if name == "codex_poll":
                return self.bridge.codex.tool_poll(args)
            if name == "codex_steer":
                return self.bridge.codex.tool_steer(args)
            if name == "codex_respond":
                return self.bridge.codex.tool_respond(args)
            if name == "codex_fork_review":
                return self.bridge.codex.tool_fork_review(args)
            if name == "codex_interrupt":
                return self.bridge.codex.tool_interrupt(args)
            if name == "codex_close":
                return self.bridge.codex.tool_close(args)

        raise KeyError(f"Unknown tool: {name}")

    def handle_request(self, msg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        req_id = msg.get("id")
        method = msg.get("method")
        params = msg.get("params") or {}
        if req_id is None:
            return None

        try:
            if method == "initialize":
                client_proto = params.get("protocolVersion") or MCP_PROTOCOL_VERSION
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": client_proto,
                        "capabilities": {"tools": {}},
                        "serverInfo": {
                            "name": OMNI_SERVER_NAME,
                            "version": OMNI_SERVER_VERSION,
                        },
                    },
                }
            if method == "ping":
                return {"jsonrpc": "2.0", "id": req_id, "result": {}}
            if method == "tools/list":
                return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": self._tool_list()}}
            if method == "tools/call":
                tool_name = str(params.get("name") or "")
                tool_args = params.get("arguments") or {}
                if not isinstance(tool_args, dict):
                    tool_args = {}
                result_obj = self._dispatch_tool(tool_name, tool_args)
                is_err = result_obj.get("status") in ("error", "blocked")
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(result_obj, ensure_ascii=False, indent=2),
                            }
                        ],
                        "isError": is_err,
                    },
                }
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            }
        except Exception as exc:
            legacy_codex.log_err(
                f"Error handling MCP method={method}: {exc}\n{traceback.format_exc()}"
            )
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32603, "message": str(exc)},
            }

    def _handle_and_reply(self, msg: Dict[str, Any]) -> None:
        resp = self.handle_request(msg)
        if resp is not None:
            self._write_json(resp)

    def serve_forever(self) -> None:
        if hasattr(sys.stdin, "reconfigure"):
            sys.stdin.reconfigure(encoding="utf-8", errors="replace")
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")

        pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=8, thread_name_prefix="omni-mcp"
        )
        try:
            for line in sys.stdin:
                s = line.strip()
                if not s:
                    continue
                try:
                    msg = json.loads(s)
                except Exception as exc:
                    legacy_codex.log_err(f"Invalid JSON from MCP client: {exc}")
                    continue
                if msg.get("id") is not None and msg.get("method") == "tools/call":
                    pool.submit(self._handle_and_reply, msg)
                else:
                    self._handle_and_reply(msg)
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
            self.bridge.shutdown()


def main() -> None:
    bridge = OmniBridge()
    server = OmniMCPStdioServer(bridge)
    server.serve_forever()


if __name__ == "__main__":
    main()
