"""0-Token local Magpie gateway quota client (zero external dependencies).

Queries GET <gateway_url>/v1/magpie/quotas bypassing HTTP_PROXY/HTTPS_PROXY
so Gemini and omni-bridge can inspect Codex, Zhipu GLM, Kimi, and DeepSeek
quotas in a single local HTTP call without burning LLM tokens.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional


DEFAULT_MAGPIE_GATEWAY_URL = "http://127.0.0.1:3425"


def read_claude_magpie_model(claude_settings_path: Optional[Path] = None) -> Dict[str, Any]:
    """Read current Claude Code model & gateway info from ~/.claude/settings.json."""
    path = claude_settings_path or (Path.home() / ".claude" / "settings.json")
    if not path.exists():
        return {"configured": False, "settings_path": str(path)}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"configured": False, "settings_path": str(path), "error": str(exc)}
    env = data.get("env") or {}
    base_url = env.get("ANTHROPIC_BASE_URL") or ""
    model = data.get("model") or env.get("ANTHROPIC_MODEL") or ""
    return {
        "configured": True,
        "settings_path": str(path),
        "model": model,
        "base_url": base_url,
        "via_magpie": "127.0.0.1:3425" in base_url or "localhost:3425" in base_url,
    }


def fetch_magpie_quotas(
    gateway_url: str = DEFAULT_MAGPIE_GATEWAY_URL,
    timeout: float = 2.0,
) -> Dict[str, Any]:
    """Fetch unified provider quotas from Magpie local gateway (0 LLM tokens)."""
    url = gateway_url.rstrip("/") + "/v1/magpie/quotas"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            payload = json.loads(raw)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        return {
            "available": False,
            "gateway_url": gateway_url,
            "error": str(exc),
            "providers": [],
        }

    items = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return {
            "available": False,
            "gateway_url": gateway_url,
            "error": "Unexpected quota payload format",
            "providers": [],
        }

    providers: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        windows_out: List[Dict[str, Any]] = []
        for w in item.get("windows") or []:
            if not isinstance(w, dict):
                continue
            windows_out.append({
                "name": w.get("name"),
                "used_pct": round(float(w.get("used", 0.0)), 2) if w.get("used") is not None else None,
                "remaining_pct": round(float(w.get("remaining", 0.0)), 2) if w.get("remaining") is not None else None,
                "resets_at": w.get("resetsAt"),
            })
        entry: Dict[str, Any] = {
            "provider": item.get("provider"),
            "name": item.get("name"),
            "kind": item.get("kind"),
            "plan": item.get("plan"),
            "windows": windows_out,
        }
        if item.get("balance") is not None:
            entry["balance"] = item.get("balance")
        providers.append(entry)

    return {
        "available": True,
        "gateway_url": gateway_url,
        "providers": providers,
    }
