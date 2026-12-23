#!/usr/bin/env python3
"""omni-bridge MCP Server — Multi-Backend Control Plane for Gemini / Antigravity.

Connects Gemini / Antigravity to:
  1. OpenAI Codex (`codex app-server --stdio`) — persistent workspace-default
     threads, Prompt Cache reuse, lock ownership, hard quota/credit breakers,
     auto-compact.
  2. Claude Code CLI (`claude -p --output-format stream-json`, including Magpie
     gateway models such as GLM-5.4, DeepSeek V4 Pro, Kimi K3.1 Pro).
  3. DeepSeek Harness (`dsh --profile headless --json`).
  4. Dual-Brain Deep Council (`omni_council`) — structured read-only adversarial
     consensus between Gemini and GPT (`effort=max`, forked from the workspace's
     primary Codex thread by default) or Claude/DSH before execution.
  5. Configurable 4-profile Gemini <-> Codex work-split (`omni_config`):
     `codex_heavy`, `balanced`, `gemini_heavy`, `gemini_only`.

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
from server.core.config import (
    COLLABORATION_PROFILES,
    DEFAULT_COLLABORATION_MODE,
    DEFAULT_QUOTA_ADVISORY_THRESHOLD_PCT,
    get_collaboration_profile,
    load_omni_config,
    save_omni_config_patch,
)
from server.core.council import (
    DEFAULT_MAX_COUNCIL_ROUNDS,
    build_council_prompt,
    new_council_id,
    save_council_record,
)
from server.core.magpie_quota import DEFAULT_MAGPIE_GATEWAY_URL, fetch_magpie_quotas
from server.core.workspace_threads import WorkspaceThreadStore

OMNI_SERVER_NAME = "omni-bridge"
OMNI_SERVER_VERSION = "1.2.1"
MCP_PROTOCOL_VERSION = legacy_codex.MCP_PROTOCOL_VERSION


def _strip_thread_uri(raw: Any) -> str:
    """Normalizes `codex://threads/<id>` URIs or bare thread IDs into bare IDs."""
    s = str(raw or "").strip()
    prefix = "codex://threads/"
    if s.lower().startswith(prefix):
        s = s[len(prefix):].strip().strip("/")
    return s


OMNI_MCP_TOOLS: List[Dict[str, Any]] = [
    {
        "name": "omni_status",
        "description": (
            "Return unified status across all omni-bridge backends: active collaboration "
            "work-split mode & policy instructions, persistent workspace-default threads, "
            "Codex threads & quota guardrails, Claude Code sessions & Magpie model, "
            "DeepSeek Harness (dsh) sessions, and 0-token Magpie provider quotas."
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "omni_config",
        "description": (
            "View or update omni-bridge collaboration work-split mode "
            "('codex_heavy', 'balanced', 'gemini_heavy', 'gemini_only'), "
            "Codex quota advisory threshold, or persistent workspace-to-primary-thread bindings. "
            "Changes persist immediately without restarting Antigravity."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["get", "set_mode", "pin_thread", "clear_thread", "list_workspaces", "reload_account", "relock_thread", "lock_all"],
                    "default": "get",
                },
                "mode": {
                    "type": "string",
                    "enum": ["codex_heavy", "balanced", "gemini_heavy", "gemini_only"],
                    "description": "Target work-split profile for action='set_mode'.",
                },
                "quota_advisory_threshold_pct": {
                    "type": "number",
                    "description": "Optional Codex weekly quota % threshold for gentle mode-switch reminder (default 70).",
                },
                "cwd": {
                    "type": "string",
                    "description": "Workspace directory for action='pin_thread' or 'clear_thread'.",
                },
                "thread_id": {
                    "type": "string",
                    "description": "Thread/session ID (or codex://threads/<id> URI) for action='pin_thread'.",
                },
                "backend": {
                    "type": "string",
                    "enum": ["codex", "claude", "dsh"],
                    "default": "codex",
                },
                "note": {
                    "type": "string",
                    "description": "Optional label/note for a pinned workspace primary thread.",
                },
            },
        },
    },
    {
        "name": "omni_start",
        "description": (
            "Start or continue a turn on an explicitly selected backend ('codex', 'claude', or 'dsh'). "
            "No hidden auto-routing. For Codex, automatically reuses the persisted primary thread for `cwd` "
            "across sessions and long idle gaps unless `new_thread=true` is explicitly set. "
            "Uses P1 Event Bridge for 0-token async watching."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["backend", "prompt"],
            "properties": {
                "backend": {
                    "type": "string",
                    "enum": ["codex", "claude", "dsh"],
                    "description": "Explicit target backend: 'codex', 'claude', or 'dsh'.",
                },
                "prompt": {"type": "string", "description": "Task prompt (concise English recommended)."},
                "cwd": {"type": "string", "description": "Workspace directory."},
                "role": {
                    "type": "string",
                    "enum": ["code", "review", "brainstorm", "council"],
                    "default": "code",
                },
                "session_id": {"type": "string", "description": "Existing session_id / thread_id to resume."},
                "thread_id": {"type": "string", "description": "Alias for session_id (accepts codex://threads/<id>)."},
                "new_thread": {
                    "type": "boolean",
                    "default": False,
                    "description": "Force a fresh isolated thread instead of reusing the workspace's default primary thread.",
                },
                "pin_default": {
                    "type": "boolean",
                    "description": "If true, pin the started/resumed thread as the workspace's primary default thread.",
                },
                "override_mode": {
                    "type": "boolean",
                    "default": False,
                    "description": "Explicit one-turn override when collaboration.mode is 'gemini_only'.",
                },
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
            "strictly READ-ONLY peer brain (default Codex effort='max'). On Round 1 with Codex, "
            "natively forks (`thread/fork`) from the workspace's primary Codex thread by default "
            "so it inherits full project context + Prompt Cache without mutating the primary thread."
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
                "session_id": {"type": "string", "description": "Optional existing council thread/session ID to continue."},
                "source_thread_id": {
                    "type": "string",
                    "description": "Optional explicit Codex thread_id to fork from on Round 1 (defaults to workspace primary thread).",
                },
                "fork_from_primary": {
                    "type": "boolean",
                    "description": "On Round 1 with Codex, natively fork from workspace primary thread (default: true). Set false for a completely blank fresh thread.",
                },
                "cwd": {"type": "string", "description": "Workspace directory for read-only evidence inspection and primary thread lookup."},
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
                "override_mode": {"type": "boolean"},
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
        omni_config_path: Optional[Path] = None,
        workspace_store_path: Optional[Path] = None,
    ) -> None:
        if omni_config is None:
            cfg, cfg_path, cfg_loaded = load_omni_config()
            self.omni_config = cfg
            self.omni_config_path = omni_config_path or cfg_path
            self.omni_config_loaded = cfg_loaded
            self._config_is_injected = False
        else:
            self.omni_config = omni_config
            self.omni_config_path = omni_config_path or Path("<injected>")
            self.omni_config_loaded = True
            self._config_is_injected = omni_config_path is None

        self.codex = codex_bridge or legacy_codex.CodexBridge(
            ledger_path=legacy_codex.resolve_default_ledger_path()
        )
        self.events_root = getattr(
            self.codex, "events_dir", legacy_codex.resolve_default_events_dir()
        )
        store_path = workspace_store_path or (Path(self.events_root).parent / ".omni_workspace_threads.json")
        self.workspace_threads = WorkspaceThreadStore(store_path)
        self._council_threads: Dict[str, Dict[str, str]] = {}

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

        # Auto-lock all local Codex sessions in background on startup (only for real CodexBridge)
        if self._auto_lock_enabled() and isinstance(self.codex, legacy_codex.CodexBridge):
            threading.Thread(
                target=self._startup_auto_lock_worker,
                daemon=True,
                name="omni-auto-lock-startup",
            ).start()

    def _startup_auto_lock_worker(self) -> None:
        try:
            import time

            time.sleep(0.8)
            self.codex.tool_lock_all_local_threads()
        except Exception as exc:
            legacy_codex.log_err(f"startup auto-lock warning: {exc}")

    def _auto_lock_enabled(self) -> bool:
        threads_cfg = self.omni_config.get("threads") or {}
        return bool(threads_cfg.get("auto_lock_local_threads", True))

    @property
    def legacy_aliases_enabled(self) -> bool:
        return bool(self.omni_config.get("enable_legacy_codex_aliases", True))

    def _reload_config_if_file_backed(self) -> None:
        """Refreshes in-memory config from disk so edits made in any conversation apply immediately."""
        if self._config_is_injected:
            return
        if self.omni_config_path and self.omni_config_path.exists():
            try:
                raw = json.loads(self.omni_config_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    from server.core.config import DEFAULT_OMNI_CONFIG, _deep_merge

                    self.omni_config = _deep_merge(DEFAULT_OMNI_CONFIG, raw)
                    self.omni_config_loaded = True
            except Exception:
                pass

    def _get_collaboration_mode(self) -> str:
        self._reload_config_if_file_backed()
        collab = self.omni_config.get("collaboration") or {}
        mode = str(collab.get("mode") or DEFAULT_COLLABORATION_MODE).strip().lower()
        return mode if mode in COLLABORATION_PROFILES else DEFAULT_COLLABORATION_MODE

    def _get_quota_advisory_threshold(self) -> float:
        collab = self.omni_config.get("collaboration") or {}
        try:
            return float(collab.get("quota_advisory_threshold_pct", DEFAULT_QUOTA_ADVISORY_THRESHOLD_PCT))
        except Exception:
            return DEFAULT_QUOTA_ADVISORY_THRESHOLD_PCT

    def _auto_reuse_enabled(self) -> bool:
        threads_cfg = self.omni_config.get("threads") or {}
        return bool(threads_cfg.get("auto_reuse_workspace_default", True))

    def _extract_codex_weekly_pct(self, payload: Optional[Dict[str, Any]]) -> Optional[float]:
        if not isinstance(payload, dict):
            return None
        # Check codex_status / turn snapshot / summary_24h / rate_limits shapes
        for container in (
            payload,
            payload.get("quota") if isinstance(payload.get("quota"), dict) else None,
            payload.get("rate_limits") if isinstance(payload.get("rate_limits"), dict) else None,
            payload.get("summary_24h") if isinstance(payload.get("summary_24h"), dict) else None,
            payload.get("latest_quota") if isinstance(payload.get("latest_quota"), dict) else None,
        ):
            if not isinstance(container, dict):
                continue
            for key in ("weekly_used_pct", "current_weekly_pct", "secondary_used_pct"):
                val = container.get(key)
                if isinstance(val, (int, float)):
                    return float(val)
            sec = container.get("secondary")
            if isinstance(sec, dict) and isinstance(sec.get("usedPercent"), (int, float)):
                return float(sec["usedPercent"])
        return None

    def _build_quota_advisory(self, weekly_pct: Optional[float], mode: str) -> Optional[str]:
        if weekly_pct is None:
            return None
        threshold = self._get_quota_advisory_threshold()
        if weekly_pct >= threshold and mode == "codex_heavy":
            return (
                f"Codex weekly quota is at {weekly_pct:.1f}% (>= advisory threshold {threshold:.0f}%). "
                "Consider asking the user whether to switch collaboration mode to 'balanced' or 'gemini_heavy' via omni_config."
            )
        return None

    def _collaboration_snapshot(self, codex_weekly_pct: Optional[float] = None) -> Dict[str, Any]:
        mode = self._get_collaboration_mode()
        profile = get_collaboration_profile(mode)
        threshold = self._get_quota_advisory_threshold()
        advisory = self._build_quota_advisory(codex_weekly_pct, mode)
        out: Dict[str, Any] = {
            **profile,
            "quota_advisory_threshold_pct": threshold,
            "available_modes": list(COLLABORATION_PROFILES.keys()),
        }
        if codex_weekly_pct is not None:
            out["codex_weekly_used_pct"] = codex_weekly_pct
        if advisory:
            out["quota_advisory"] = advisory
        return out

    def _normalize_codex_args(self, args: Dict[str, Any]) -> Dict[str, Any]:
        out = dict(args)
        tid = _strip_thread_uri(out.get("thread_id") or out.get("session_id") or "")
        if tid:
            out["thread_id"] = tid
        else:
            out.pop("thread_id", None)
        out.pop("backend", None)
        out.pop("session_id", None)
        out.pop("permission_mode", None)
        out.pop("max_budget_usd", None)
        out.pop("extra_dirs", None)
        out.pop("new_thread", None)
        out.pop("pin_default", None)
        out.pop("override_mode", None)
        if out.get("role") == "council":
            out["role"] = "review"
            out["sandbox"] = "read-only"
        return out

    def tool_omni_config(self, args: Dict[str, Any]) -> Dict[str, Any]:
        self._reload_config_if_file_backed()
        action = str(args.get("action") or "get").strip().lower()

        if action == "get":
            return {
                "status": "ok",
                "config_path": str(self.omni_config_path),
                "collaboration": self._collaboration_snapshot(),
                "threads": {
                    "auto_reuse_workspace_default": self._auto_reuse_enabled(),
                    "auto_lock_local_threads": self._auto_lock_enabled(),
                    "store_path": str(self.workspace_threads.store_path),
                    "workspace_defaults": self.workspace_threads.list_defaults(),
                },
                "council": self.omni_config.get("council") or {
                    "default_backend": "codex",
                    "max_rounds": DEFAULT_MAX_COUNCIL_ROUNDS,
                    "strict_read_only": True,
                    "fork_from_primary": True,
                },
            }

        if action == "set_mode":
            mode = str(args.get("mode") or "").strip().lower()
            if mode not in COLLABORATION_PROFILES:
                return {
                    "status": "error",
                    "error": f"Invalid mode '{mode}'. Must be one of {list(COLLABORATION_PROFILES.keys())}.",
                }
            collab_patch: Dict[str, Any] = {"mode": mode}
            if args.get("quota_advisory_threshold_pct") is not None:
                try:
                    val = float(args["quota_advisory_threshold_pct"])
                    if not (1.0 <= val <= 100.0):
                        return {"status": "error", "error": "quota_advisory_threshold_pct must be between 1 and 100."}
                    collab_patch["quota_advisory_threshold_pct"] = val
                except Exception:
                    return {"status": "error", "error": "Invalid quota_advisory_threshold_pct value."}

            patch = {"collaboration": collab_patch}
            if not self._config_is_injected and self.omni_config_path:
                self.omni_config = save_omni_config_patch(self.omni_config_path, patch)
                self.omni_config_loaded = True
            else:
                self.omni_config.setdefault("collaboration", {}).update(collab_patch)

            return {
                "status": "ok",
                "updated": True,
                "config_path": str(self.omni_config_path),
                "collaboration": self._collaboration_snapshot(),
            }

        if action == "pin_thread":
            cwd = str(args.get("cwd") or "").strip()
            tid = _strip_thread_uri(args.get("thread_id") or args.get("session_id") or "")
            backend = str(args.get("backend") or "codex").strip().lower()
            if not cwd or not tid:
                return {"status": "error", "error": "Both 'cwd' and 'thread_id' are required for action='pin_thread'."}
            if backend not in ("codex", "claude", "dsh"):
                return {"status": "error", "error": f"Unsupported backend: {backend}"}
            rec = self.workspace_threads.set_default(
                cwd=cwd,
                backend=backend,
                thread_id=tid,
                pinned=True,
                note=args.get("note"),
                force=True,
            )
            return {"status": "ok", "binding": rec}

        if action == "clear_thread":
            cwd = str(args.get("cwd") or "").strip()
            backend = str(args.get("backend") or "codex").strip().lower()
            if not cwd:
                return {"status": "error", "error": "'cwd' is required for action='clear_thread'."}
            cleared = self.workspace_threads.clear_default(cwd=cwd, backend=backend)
            return {"status": "ok", "cleared": cleared, "cwd": cwd, "backend": backend}

        if action == "list_workspaces":
            backend = args.get("backend")
            return {
                "status": "ok",
                "store_path": str(self.workspace_threads.store_path),
                "workspace_defaults": self.workspace_threads.list_defaults(
                    backend=str(backend).strip().lower() if backend else None
                ),
            }

        if action == "reload_account":
            cwd = str(args.get("cwd") or "").strip()
            targets: List[Dict[str, str]] = []
            if cwd:
                saved = self.workspace_threads.get_default(cwd, "codex")
                if saved and saved.get("thread_id"):
                    targets.append({"thread_id": str(saved["thread_id"]), "cwd": str(saved.get("cwd") or cwd)})
            else:
                for item in self.workspace_threads.list_defaults(backend="codex"):
                    if item.get("thread_id"):
                        targets.append({"thread_id": str(item["thread_id"]), "cwd": str(item.get("cwd") or "")})
            if hasattr(self.codex, "tool_reload_account"):
                try:
                    return self.codex.tool_reload_account(
                        relock_targets=targets,
                        lock_all_local=self._auto_lock_enabled(),
                    )
                except TypeError:
                    return self.codex.tool_reload_account(relock_targets=targets)
            return {"status": "error", "error": "Codex backend does not support tool_reload_account."}

        if action == "lock_all":
            if hasattr(self.codex, "tool_lock_all_local_threads"):
                return self.codex.tool_lock_all_local_threads()
            return {"status": "error", "error": "Codex backend does not support tool_lock_all_local_threads."}

        if action == "relock_thread":
            cwd = str(args.get("cwd") or "").strip()
            tid = _strip_thread_uri(args.get("thread_id") or args.get("session_id") or "")
            if not tid and cwd:
                saved = self.workspace_threads.get_default(cwd, "codex")
                if saved and saved.get("thread_id"):
                    tid = str(saved["thread_id"])
            if not tid:
                return {"status": "error", "error": "Provide 'thread_id' or a 'cwd' with a persisted primary thread."}
            if hasattr(self.codex, "tool_relock_thread"):
                return self.codex.tool_relock_thread(tid, cwd=cwd or None)
            return {"status": "error", "error": "Codex backend does not support tool_relock_thread."}

        return {"status": "error", "error": f"Unknown omni_config action: {action}"}

    def tool_omni_status(self) -> Dict[str, Any]:
        self._reload_config_if_file_backed()
        codex_stat = self.codex.tool_status()
        claude_stat = self.claude.status()
        dsh_stat = self.dsh.status()
        magpie_cfg = self.omni_config.get("magpie") or {}
        magpie_stat: Dict[str, Any] = {"enabled": False}
        if magpie_cfg.get("enabled", True):
            gw = str(magpie_cfg.get("gateway_url") or DEFAULT_MAGPIE_GATEWAY_URL)
            magpie_stat = fetch_magpie_quotas(gateway_url=gw)
            magpie_stat["enabled"] = True

        codex_weekly_pct = self._extract_codex_weekly_pct(codex_stat)
        if codex_weekly_pct is None and magpie_stat.get("available"):
            for prov in magpie_stat.get("providers") or []:
                if str(prov.get("provider") or "").lower() == "codex":
                    for w in prov.get("windows") or []:
                        if "7" in str(w.get("name") or "") or "week" in str(w.get("name") or "").lower():
                            if isinstance(w.get("used_pct"), (int, float)):
                                codex_weekly_pct = float(w["used_pct"])
                                break

        return {
            "status": "ok",
            "server": {"name": OMNI_SERVER_NAME, "version": OMNI_SERVER_VERSION},
            "config_path": str(self.omni_config_path),
            "config_loaded": self.omni_config_loaded,
            "legacy_codex_aliases": self.legacy_aliases_enabled,
            "collaboration": self._collaboration_snapshot(codex_weekly_pct=codex_weekly_pct),
            "workspace_defaults": self.workspace_threads.list_defaults(),
            "council": self.omni_config.get("council") or {
                "default_backend": "codex",
                "max_rounds": DEFAULT_MAX_COUNCIL_ROUNDS,
                "strict_read_only": True,
                "fork_from_primary": True,
            },
            "backends": {
                "codex": codex_stat,
                "claude": claude_stat,
                "dsh": dsh_stat,
            },
            "magpie_quotas": magpie_stat,
        }

    def tool_omni_start(self, args: Dict[str, Any]) -> Dict[str, Any]:
        self._reload_config_if_file_backed()
        backend = str(args.get("backend") or "").strip().lower()
        if backend not in ("codex", "claude", "dsh"):
            return {
                "status": "error",
                "error": "Explicit backend is required ('codex', 'claude', or 'dsh'). Auto-routing is disabled.",
            }

        if backend == "codex":
            mode = self._get_collaboration_mode()
            override_mode = bool(args.get("override_mode", False))
            if mode == "gemini_only" and not override_mode:
                return {
                    "status": "blocked",
                    "backend": "codex",
                    "reason": "collaboration_mode_gemini_only",
                    "error": (
                        "Codex dispatch is paused because collaboration.mode='gemini_only'. "
                        "Handle this directly in Gemini, or switch mode via "
                        "omni_config(action='set_mode', mode='codex_heavy'|'balanced'|'gemini_heavy')."
                    ),
                    "collaboration": self._collaboration_snapshot(),
                }

            cwd = str(args.get("cwd") or "").strip()
            new_thread = bool(args.get("new_thread", False))
            pin_default = args.get("pin_default")
            explicit_tid = _strip_thread_uri(args.get("thread_id") or args.get("session_id") or "")

            norm_args = self._normalize_codex_args(args)
            auto_reused_tid: Optional[str] = None
            if not explicit_tid and not new_thread and cwd and self._auto_reuse_enabled():
                saved = self.workspace_threads.get_default(cwd, "codex")
                if saved and saved.get("thread_id"):
                    auto_reused_tid = str(saved["thread_id"])
                    norm_args["thread_id"] = auto_reused_tid

            res = self.codex.tool_start(norm_args)

            # Graceful recovery if the persisted default thread was deleted in Codex Desktop
            stale_replaced: Optional[str] = None
            if (
                auto_reused_tid
                and res.get("status") == "error"
                and "thread/resume failed" in str(res.get("error") or "")
            ):
                stale_replaced = auto_reused_tid
                self.workspace_threads.clear_default(cwd, "codex")
                retry_args = dict(norm_args)
                retry_args.pop("thread_id", None)
                res = self.codex.tool_start(retry_args)
                auto_reused_tid = None

            res.setdefault("backend", "codex")
            final_tid = str(res.get("thread_id") or "").strip()
            if final_tid and not res.get("session_id"):
                res["session_id"] = final_tid

            if auto_reused_tid:
                res["thread_reused_from_workspace_default"] = True
            if stale_replaced:
                res["stale_default_replaced"] = stale_replaced

            # Persist workspace default when appropriate (never overwrite default for isolated new_thread runs unless pin_default=True)
            if cwd and final_tid and res.get("status") not in ("error", "blocked"):
                if pin_default is True:
                    self.workspace_threads.set_default(cwd, "codex", final_tid, pinned=True, force=True)
                    res["workspace_default_pinned"] = True
                elif not new_thread and pin_default is not False:
                    self.workspace_threads.set_default(cwd, "codex", final_tid, pinned=None, force=False)

            weekly_pct = self._extract_codex_weekly_pct(res)
            advisory = self._build_quota_advisory(weekly_pct, mode)
            if advisory:
                res["quota_advisory"] = advisory
            res["collaboration_mode"] = mode
            return res

        if backend == "dsh":
            return self.dsh.start_turn(args)
        return self.claude.start_turn(args)

    def tool_omni_council(self, args: Dict[str, Any]) -> Dict[str, Any]:
        self._reload_config_if_file_backed()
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

        if backend == "codex":
            mode = self._get_collaboration_mode()
            if mode == "gemini_only" and not bool(args.get("override_mode", False)):
                return {
                    "status": "blocked",
                    "backend": "codex",
                    "reason": "collaboration_mode_gemini_only",
                    "error": (
                        "Codex council is paused because collaboration.mode='gemini_only'. "
                        "Switch mode via omni_config(action='set_mode', mode='gemini_heavy'|'balanced'|'codex_heavy') "
                        "or pass override_mode=true."
                    ),
                    "collaboration": self._collaboration_snapshot(),
                }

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
        cwd = str(args.get("cwd") or "").strip()
        explicit_sid = _strip_thread_uri(args.get("session_id") or args.get("thread_id") or "")

        # Resolve workspace primary Codex thread (for Way 1 native fork + execution handoff)
        primary_tid: Optional[str] = None
        if backend == "codex":
            source_tid_arg = _strip_thread_uri(args.get("source_thread_id") or "")
            if source_tid_arg:
                primary_tid = source_tid_arg
            elif cwd:
                saved = self.workspace_threads.get_default(cwd, "codex")
                if saved and saved.get("thread_id"):
                    primary_tid = str(saved["thread_id"])

        council_mode = "fresh_read_only"
        forked_from: Optional[str] = None
        fork_fallback_reason: Optional[str] = None

        if backend == "codex":
            fork_enabled = (
                bool(args["fork_from_primary"])
                if args.get("fork_from_primary") is not None
                else bool(council_cfg.get("fork_from_primary", True))
            )

            # Round 2 automatically continues the Round 1 council thread if caller only passes council_id
            if round_num > 1 and not explicit_sid:
                prior = self._council_threads.get(council_id) or {}
                if prior.get("thread_id"):
                    explicit_sid = prior["thread_id"]
                if not primary_tid and prior.get("primary_thread_id"):
                    primary_tid = prior["primary_thread_id"]

            if round_num == 1 and not explicit_sid and fork_enabled and primary_tid:
                fork_args: Dict[str, Any] = {
                    "thread_id": primary_tid,
                    "prompt": prompt,
                    "effort": effort,
                    "allow_xhigh": True,
                }
                if cwd:
                    fork_args["cwd"] = cwd
                for key in ("model", "wait_seconds", "override_quota"):
                    if args.get(key) is not None:
                        fork_args[key] = args[key]

                peer_res = self.codex.tool_fork_review(fork_args)
                peer_res.setdefault("backend", "codex")
                if peer_res.get("thread_id") and not peer_res.get("session_id"):
                    peer_res["session_id"] = peer_res["thread_id"]

                if peer_res.get("status") == "error" and "thread/fork failed" in str(peer_res.get("error") or ""):
                    fork_fallback_reason = str(peer_res.get("error") or "thread/fork failed")
                    fallback_args: Dict[str, Any] = {
                        "backend": "codex",
                        "prompt": prompt,
                        "role": "council",
                        "sandbox": "read-only",
                        "effort": effort,
                        "allow_xhigh": True,
                        "new_thread": True,
                        "pin_default": False,
                    }
                    for key in ("cwd", "model", "wait_seconds", "override_quota", "override_mode"):
                        if args.get(key) is not None:
                            fallback_args[key] = args[key]
                    peer_res = self.tool_omni_start(fallback_args)
                    council_mode = "fresh_read_only_fallback"
                else:
                    council_mode = "forked_from_primary"
                    forked_from = primary_tid
            else:
                start_args: Dict[str, Any] = {
                    "backend": "codex",
                    "prompt": prompt,
                    "role": "council",
                    "sandbox": "read-only",
                    "effort": effort,
                    "allow_xhigh": True,
                    "new_thread": not bool(explicit_sid),
                    "pin_default": False,
                }
                if explicit_sid:
                    start_args["thread_id"] = explicit_sid
                    council_mode = "continued_council_thread"
                for key in ("cwd", "model", "wait_seconds", "override_quota", "override_mode"):
                    if args.get(key) is not None:
                        start_args[key] = args[key]
                peer_res = self.tool_omni_start(start_args)
        else:
            start_args = {
                "backend": backend,
                "prompt": prompt,
                "role": "council",
                "sandbox": "read-only",
                "effort": effort,
                "allow_xhigh": True,
            }
            if round_num > 1 and not explicit_sid:
                prior = self._council_threads.get(council_id) or {}
                if prior.get("thread_id"):
                    explicit_sid = prior["thread_id"]
            if explicit_sid:
                start_args["session_id"] = explicit_sid
                council_mode = "continued_council_thread"
            for key in ("cwd", "model", "wait_seconds", "max_budget_usd", "override_quota"):
                if args.get(key) is not None:
                    start_args[key] = args[key]
            peer_res = self.tool_omni_start(start_args)

        council_tid = str(peer_res.get("session_id") or peer_res.get("thread_id") or "").strip()
        if council_tid:
            self._council_threads[council_id] = {
                "thread_id": council_tid,
                "primary_thread_id": primary_tid or "",
            }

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
        out["council_mode"] = council_mode
        out["council_record_path"] = str(record_path)
        out["strict_read_only"] = True
        if forked_from:
            out["forked_from_thread_id"] = forked_from
        if primary_tid:
            out["primary_thread_id"] = primary_tid
        if fork_fallback_reason:
            out["fork_fallback_reason"] = fork_fallback_reason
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
        if name == "omni_config":
            return self.bridge.tool_omni_config(args)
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
                return self.bridge.tool_omni_start({**args, "backend": "codex"})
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
