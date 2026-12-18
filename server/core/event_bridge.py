"""Unified P1 Event Bridge helpers for all omni-bridge backends.

Provides atomic JSON event files (<events_dir>/000001.json), full untruncated
result.json persistence with SHA-256 checksums, and strict inline preview
truncation to protect Gemini's context window.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

TERMINAL_STATUSES = frozenset({
    "completed",
    "failed",
    "interrupted",
    "paused_by_guard",
    "needs_user_input",
    "protocol_error",
    "blocked",
    "error",
})

DEFAULT_INLINE_AGENT_MESSAGE_CHARS = 5000
DEFAULT_INLINE_DIFF_PREVIEW_CHARS = 2000


def utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def json_bytes(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8")


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def sanitize_segment(raw: str) -> str:
    cleaned = "".join(ch if (ch.isalnum() or ch in ("-", "_")) else "_" for ch in str(raw or ""))
    return cleaned[:64] or "unknown"


class TurnEventWriter:
    """Thread-safe P1 event writer shared by Codex and Claude Code backends."""

    def __init__(
        self,
        events_root: Path,
        backend: str,
        session_id: str,
        turn_id: str,
        bridge_pid: Optional[int] = None,
        inline_message_chars: int = DEFAULT_INLINE_AGENT_MESSAGE_CHARS,
        inline_diff_chars: int = DEFAULT_INLINE_DIFF_PREVIEW_CHARS,
    ) -> None:
        self.backend = backend
        self.session_id = session_id
        self.turn_id = turn_id
        self.bridge_pid = bridge_pid if bridge_pid is not None else os.getpid()
        self.inline_message_chars = max(500, int(inline_message_chars))
        self.inline_diff_chars = max(200, int(inline_diff_chars))
        self.events_dir = (
            events_root
            / sanitize_segment(backend)
            / sanitize_segment(session_id)
            / sanitize_segment(turn_id)
        )
        self.events_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._seq = 0

    def write_result(
        self,
        agent_message: str,
        diff: str = "",
        extra: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Persist full untruncated output to result.json BEFORE terminal event."""
        payload: Dict[str, Any] = {
            "backend": self.backend,
            "session_id": self.session_id,
            "thread_id": self.session_id,
            "turn_id": self.turn_id,
            "bridge_pid": self.bridge_pid,
            "written_at": utc_iso(),
            "agent_message": agent_message,
            "diff": diff,
        }
        if extra:
            payload.update(extra)
        raw = json_bytes(payload)
        sha256 = hashlib.sha256(raw).hexdigest()
        result_path = self.events_dir / "result.json"
        atomic_write(result_path, raw)
        return {
            "full_output_path": str(result_path),
            "full_output_sha256": sha256,
            "agent_message_chars": len(agent_message),
            "agent_message_truncated": len(agent_message) > self.inline_message_chars,
            "agent_message": agent_message[: self.inline_message_chars],
            "diff_chars": len(diff),
            "diff_truncated": len(diff) > self.inline_diff_chars,
            "diff_preview": diff[: self.inline_diff_chars],
        }

    def emit(self, event_type: str, status: str, payload: Dict[str, Any]) -> Path:
        """Atomically emit a numbered event JSON file."""
        norm_status = status if status in TERMINAL_STATUSES or status in ("running", "starting") else "protocol_error"
        with self._lock:
            self._seq += 1
            seq = self._seq
            record: Dict[str, Any] = {
                "schema": 1,
                "seq": seq,
                "ts": utc_iso(),
                "backend": self.backend,
                "bridge_pid": self.bridge_pid,
                "session_id": self.session_id,
                "thread_id": self.session_id,
                "turn_id": self.turn_id,
                "event": event_type,
                "status": norm_status,
                **payload,
            }
            ev_path = self.events_dir / f"{seq:06d}.json"
            atomic_write(ev_path, json_bytes(record))
            return ev_path
