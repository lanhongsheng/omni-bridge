#!/usr/bin/env python3
"""One-click environment doctor for omni-bridge (zero external dependencies).

Checks:
  - Python runtime (>= 3.10)
  - OpenAI Codex CLI (PATH or Windows Store auto-discovery)
  - Claude Code CLI (PATH or ~/.local/bin/claude.exe)
  - Magpie local gateway (http://127.0.0.1:3425/v1/magpie/quotas) & ~/.claude/settings.json
  - Git Bash availability on Windows
  - omni-bridge config file status
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any, Dict

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from server import codex_bridge_mcp as legacy_codex
from server.backends.claude_backend import resolve_claude_binary
from server.backends.dsh_backend import resolve_dsh_binary
from server.core.config import load_omni_config
from server.core.magpie_quota import (
    DEFAULT_MAGPIE_GATEWAY_URL,
    fetch_magpie_quotas,
    read_claude_magpie_model,
)


def run_doctor() -> Dict[str, Any]:
    cfg, cfg_path, cfg_loaded = load_omni_config()
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    py_ok = sys.version_info >= (3, 10)

    codex_cmd = None
    codex_err = None
    try:
        codex_cmd = legacy_codex.resolve_codex_base_cmd()
    except Exception as exc:
        codex_err = str(exc)

    claude_bin = resolve_claude_binary(
        str(((cfg.get("backends") or {}).get("claude") or {}).get("binary", "auto"))
    )
    claude_settings = read_claude_magpie_model()

    dsh_bin = resolve_dsh_binary(
        str(((cfg.get("backends") or {}).get("dsh") or {}).get("binary", "auto"))
    )

    magpie_gw = str((cfg.get("magpie") or {}).get("gateway_url") or DEFAULT_MAGPIE_GATEWAY_URL)
    magpie_quotas = fetch_magpie_quotas(gateway_url=magpie_gw)

    git_bash = shutil.which("bash")
    if not git_bash and sys.platform == "win32":
        for cand in (
            Path("D:/Software/Git/bin/bash.exe"),
            Path("C:/Program Files/Git/bin/bash.exe"),
        ):
            if cand.exists():
                git_bash = str(cand)
                break

    return {
        "ok": py_ok and (bool(codex_cmd) or bool(claude_bin) or bool(dsh_bin)),
        "python": {"executable": sys.executable, "version": py_ver, "ok": py_ok},
        "config": {"path": str(cfg_path), "loaded": cfg_loaded},
        "codex": {"ok": bool(codex_cmd), "cmd": codex_cmd, "error": codex_err},
        "claude": {"ok": bool(claude_bin), "binary": claude_bin, "settings": claude_settings},
        "dsh": {
            "ok": bool(dsh_bin),
            "binary": dsh_bin,
            "deepseek_api_key_env_set": bool(os.environ.get("DEEPSEEK_API_KEY")),
        },
        "magpie": magpie_quotas,
        "git_bash": git_bash,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="omni-bridge environment doctor")
    parser.add_argument("--json", action="store_true", help="Print full JSON report")
    parser.add_argument("--check", action="store_true", help="Exit non-zero if core checks fail")
    args = parser.parse_args(argv)

    report = run_doctor()
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print("=== omni-bridge doctor ===")
        print(f"[{'OK' if report['python']['ok'] else 'FAIL'}] Python: {report['python']['version']} ({report['python']['executable']})")
        print(f"[{'OK' if report['codex']['ok'] else 'WARN'}] Codex CLI: {report['codex']['cmd'] or report['codex']['error']}")
        print(f"[{'OK' if report['claude']['ok'] else 'WARN'}] Claude Code CLI: {report['claude']['binary'] or 'not found'}")
        cs = report["claude"]["settings"]
        if cs.get("configured"):
            print(f"       Claude model: {cs.get('model')} (via_magpie={cs.get('via_magpie')})")
        print(f"[{'OK' if report['dsh']['ok'] else 'WARN'}] DeepSeek Harness (dsh): {report['dsh']['binary'] or 'not found'}")
        mq = report["magpie"]
        if mq.get("available"):
            prov_summary = ", ".join(
                f"{p.get('provider')}({p.get('balance') if p.get('balance') is not None else str((p.get('windows') or [{}])[-1].get('used_pct', '?')) + '%'})"
                for p in mq.get("providers") or []
            )
            print(f"[OK] Magpie gateway: {mq.get('gateway_url')} -> {prov_summary}")
        else:
            print(f"[WARN] Magpie gateway: unavailable ({mq.get('error')})")
        print(f"[INFO] Config: {report['config']['path']} (loaded={report['config']['loaded']})")
        if sys.platform == "win32":
            print(f"[{'OK' if report['git_bash'] else 'WARN'}] Git Bash: {report['git_bash'] or 'not found'}")

    if args.check and not report["ok"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
