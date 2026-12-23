"""Configuration loader, saver, and collaboration profiles for omni-bridge."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any, Dict, Tuple

from .event_bridge import atomic_write, json_bytes

COLLABORATION_PROFILES: Dict[str, Dict[str, str]] = {
    "codex_heavy": {
        "mode": "codex_heavy",
        "label": "Codex-Heavy (Default)",
        "ratio": "~15% Gemini / 85% Codex",
        "summary": "Gemini handles interaction, planning, prompt translation, and Chinese explanations; Codex executes nearly all engineering work.",
        "policy_instructions": (
            "Work-split mode is `codex_heavy` (~15% Gemini / 85% Codex). "
            "Gemini handles user interaction, high-level planning, prompt translation, and accessible Chinese synthesis. "
            "Delegate codebase/paper reading, log inspection, SSH checks, experiment monitoring, coding, debugging, testing, "
            "and detailed reports to Codex by default."
        ),
    },
    "balanced": {
        "mode": "balanced",
        "label": "Balanced (50 / 50)",
        "ratio": "~50% Gemini / 50% Codex",
        "summary": "Gemini handles light reads, small edits, and short scripts directly; Codex handles heavy refactors, deep debugging, and long-running tasks.",
        "policy_instructions": (
            "Work-split mode is `balanced` (~50% Gemini / 50% Codex). "
            "Gemini directly handles targeted file reads, small scoped edits (1-2 files), short local scripts, and concise log checks. "
            "Delegate large refactors, multi-file debugging, long-running SSH/experiment monitoring (>2 min), and full build/test loops to Codex."
        ),
    },
    "gemini_heavy": {
        "mode": "gemini_heavy",
        "label": "Gemini-Heavy (Conserve Codex)",
        "ratio": "~85% Gemini / 15% Codex",
        "summary": "Gemini handles day-to-day coding and analysis directly; reserve Codex for high-leverage Dual-Brain Council, stuck bugs, and critical reviews.",
        "policy_instructions": (
            "Work-split mode is `gemini_heavy` (~85% Gemini / 15% Codex). "
            "Gemini handles routine codebase reading, editing, commands, testing, and reporting directly to conserve Codex quota. "
            "Reserve Codex strictly for high-leverage work: Dual-Brain Deep Council (`omni_council`), genuinely stuck/complex debugging, "
            "or critical read-only architecture/code review."
        ),
    },
    "gemini_only": {
        "mode": "gemini_only",
        "label": "Gemini-Only (Pause Codex)",
        "ratio": "100% Gemini / 0% Codex",
        "summary": "Codex dispatch is paused; Gemini handles all tasks directly (never auto-switches to Claude).",
        "policy_instructions": (
            "Work-split mode is `gemini_only` (100% Gemini / 0% Codex). "
            "Do NOT dispatch tasks to Codex; handle all analysis, coding, debugging, and reporting directly in Gemini. "
            "Never auto-fallback to Claude. Switch back via `omni_config` when ready."
        ),
    },
}

DEFAULT_COLLABORATION_MODE = "codex_heavy"
DEFAULT_QUOTA_ADVISORY_THRESHOLD_PCT = 70.0

DEFAULT_OMNI_CONFIG: Dict[str, Any] = {
    "enable_legacy_codex_aliases": True,
    "collaboration": {
        "mode": DEFAULT_COLLABORATION_MODE,
        "quota_advisory_threshold_pct": DEFAULT_QUOTA_ADVISORY_THRESHOLD_PCT,
    },
    "threads": {
        "auto_reuse_workspace_default": True,
        "auto_lock_local_threads": True,
    },
    "backends": {
        "codex": {
            "enabled": True,
            "roles": {
                "code": {"model": "latest", "effort": "medium", "sandbox": "workspace-write"},
                "review": {"model": "latest", "effort": "high", "sandbox": "read-only"},
                "brainstorm": {"model": "latest", "effort": "high", "sandbox": "read-only"},
                "council": {"model": "latest", "effort": "max", "sandbox": "read-only"},
            },
        },
        "claude": {
            "enabled": True,
            "binary": "auto",
            "default_model": "magpie",
            "magpie_gateway_url": "http://127.0.0.1:3425",
            "roles": {
                "code": {"effort": "high", "permission_mode": "acceptEdits", "max_budget_usd": 2.0},
                "review": {"effort": "high", "permission_mode": "plan", "max_budget_usd": 1.0},
                "brainstorm": {"effort": "max", "permission_mode": "plan", "max_budget_usd": 1.0},
                "council": {"effort": "max", "permission_mode": "plan", "max_budget_usd": 1.5},
            },
        },
        "dsh": {
            "enabled": True,
            "binary": "auto",
            "profile": "headless",
            "approval_policy": "never",
            "roles": {
                "code": {"sandbox": "workspace-write", "max_tool_calls": 200, "max_model_steps": 120},
                "review": {"sandbox": "read-only", "max_tool_calls": 100, "max_model_steps": 60},
                "brainstorm": {"sandbox": "read-only", "max_tool_calls": 100, "max_model_steps": 60},
                "council": {"sandbox": "read-only", "max_tool_calls": 100, "max_model_steps": 60},
            },
        },
    },
    "council": {
        "default_backend": "codex",
        "max_rounds": 2,
        "strict_read_only": True,
        "fork_from_primary": True,
    },
    "magpie": {
        "enabled": True,
        "gateway_url": "http://127.0.0.1:3425",
        "cli_path": "auto",
    },
    "output_limits": {
        "inline_agent_message_chars": 5000,
        "inline_diff_preview_chars": 2000,
    },
}


def get_collaboration_profile(mode: str) -> Dict[str, str]:
    key = str(mode or DEFAULT_COLLABORATION_MODE).strip().lower()
    return dict(COLLABORATION_PROFILES.get(key) or COLLABORATION_PROFILES[DEFAULT_COLLABORATION_MODE])


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def resolve_omni_config_path() -> Path:
    env_p = os.environ.get("OMNI_BRIDGE_CONFIG_PATH") or os.environ.get("CODEX_BRIDGE_CONFIG_PATH")
    if env_p:
        return Path(env_p).expanduser()
    plugin_root = Path(__file__).resolve().parent.parent.parent
    for name in ("omni_bridge.config.json", "codex_bridge.config.json"):
        cand = plugin_root / name
        if cand.exists():
            return cand
    return plugin_root / "omni_bridge.config.json"


def load_omni_config() -> Tuple[Dict[str, Any], Path, bool]:
    cfg_path = resolve_omni_config_path()
    cfg = copy.deepcopy(DEFAULT_OMNI_CONFIG)
    loaded = False
    if cfg_path.exists():
        try:
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                cfg = _deep_merge(cfg, raw)
                loaded = True
        except Exception:
            pass
    return cfg, cfg_path, loaded


def save_omni_config_patch(cfg_path: Path, patch: Dict[str, Any]) -> Dict[str, Any]:
    """Deep-merges `patch` into `cfg_path` atomically, preserving all other keys."""
    existing: Dict[str, Any] = {}
    if cfg_path.exists():
        try:
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                existing = raw
        except Exception:
            existing = {}
    merged = _deep_merge(existing, patch)
    atomic_write(cfg_path, json_bytes(merged))
    return _deep_merge(DEFAULT_OMNI_CONFIG, merged)
