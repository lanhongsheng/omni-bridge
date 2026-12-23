"""Configuration loader for omni-bridge (backward-compatible with codex_bridge.config.json)."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any, Dict, Tuple

DEFAULT_OMNI_CONFIG: Dict[str, Any] = {
    "enable_legacy_codex_aliases": True,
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
