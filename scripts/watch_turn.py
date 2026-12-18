#!/usr/bin/env python3
"""0-Token P1 async watcher for omni-bridge (supports both Codex and Claude Code turns).

Delegates to watch_codex_turn.py's battle-tested atomic event loop so both
`scripts/watch_turn.py` and legacy `scripts/watch_codex_turn.py` share identical
zero-polling semantics, bridge-PID liveness checks, and concise JSON output.
"""

from __future__ import annotations

import sys
from pathlib import Path

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from watch_codex_turn import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
