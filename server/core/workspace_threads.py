"""Persistent workspace-to-primary-thread mapping for omni-bridge.

Eliminates unnecessary fresh Codex session proliferation across Antigravity
conversations, /compact resets, restarts, and long idle periods (>50 min).
"""

from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

from .event_bridge import atomic_write, json_bytes, utc_iso


def normalize_workspace_key(cwd: str) -> str:
    """Canonicalizes a workspace directory path into a stable lookup key."""
    raw = str(cwd or "").strip()
    if not raw:
        return ""
    try:
        expanded = os.path.expanduser(raw)
        abs_path = os.path.abspath(expanded)
    except Exception:
        abs_path = raw
    norm = abs_path.replace("\\", "/")
    # Strip trailing slashes except root ("/" or "C:/")
    while len(norm) > 1 and norm.endswith("/") and not (len(norm) == 3 and norm[1] == ":"):
        norm = norm[:-1]
    # Normalize case on Windows or Windows-style drive paths
    if sys.platform == "win32" or (len(norm) >= 2 and norm[1] == ":" and norm[0].isalpha()):
        norm = norm.lower()
    return norm


class WorkspaceThreadStore:
    """Thread-safe JSON-backed mapping of workspace `cwd` -> default primary session/thread."""

    def __init__(self, store_path: Path) -> None:
        self.store_path = Path(store_path)
        self._lock = threading.RLock()

    def _read_unlocked(self) -> Dict[str, Any]:
        if not self.store_path.exists():
            return {"version": 1, "workspaces": {}}
        try:
            raw = json.loads(self.store_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("workspaces"), dict):
                return raw
        except Exception:
            pass
        return {"version": 1, "workspaces": {}}

    def _write_unlocked(self, data: Dict[str, Any]) -> None:
        data["version"] = 1
        data["updated_at"] = utc_iso()
        atomic_write(self.store_path, json_bytes(data))

    def get_default(self, cwd: str, backend: str = "codex") -> Optional[Dict[str, Any]]:
        key = normalize_workspace_key(cwd)
        if not key:
            return None
        b = str(backend or "codex").strip().lower()
        with self._lock:
            data = self._read_unlocked()
            ws = data.get("workspaces", {}).get(key)
            if not isinstance(ws, dict):
                return None
            rec = ws.get(b)
            if isinstance(rec, dict) and rec.get("thread_id"):
                out = dict(rec)
                out["workspace_key"] = key
                out["backend"] = b
                return out
            return None

    def set_default(
        self,
        cwd: str,
        backend: str,
        thread_id: str,
        *,
        pinned: Optional[bool] = None,
        note: Optional[str] = None,
        force: bool = False,
    ) -> Dict[str, Any]:
        """Records or updates the default primary thread for a workspace.

        When `pinned` is None and `force` is False, an already-pinned different
        thread will not be silently overwritten by incidental turns.
        """
        key = normalize_workspace_key(cwd)
        tid = str(thread_id or "").strip()
        b = str(backend or "codex").strip().lower()
        if not key or not tid:
            return {"updated": False, "reason": "cwd and thread_id are required"}

        with self._lock:
            data = self._read_unlocked()
            workspaces = data.setdefault("workspaces", {})
            ws = workspaces.setdefault(key, {})
            existing = ws.get(b) if isinstance(ws.get(b), dict) else None

            if (
                existing
                and existing.get("pinned")
                and existing.get("thread_id") != tid
                and pinned is not True
                and not force
            ):
                return {
                    "updated": False,
                    "reason": "existing_default_is_pinned",
                    "workspace_key": key,
                    "backend": b,
                    "thread_id": existing.get("thread_id"),
                    "pinned": True,
                }

            new_pinned = bool(
                pinned
                if pinned is not None
                else (existing.get("pinned", False) if existing and existing.get("thread_id") == tid else False)
            )
            record: Dict[str, Any] = {
                "thread_id": tid,
                "cwd": str(cwd),
                "pinned": new_pinned,
                "updated_at": utc_iso(),
            }
            if note:
                record["note"] = str(note)
            elif existing and existing.get("thread_id") == tid and existing.get("note"):
                record["note"] = existing["note"]

            ws[b] = record
            self._write_unlocked(data)
            out = dict(record)
            out["updated"] = True
            out["workspace_key"] = key
            out["backend"] = b
            return out

    def clear_default(self, cwd: str, backend: str = "codex") -> bool:
        key = normalize_workspace_key(cwd)
        if not key:
            return False
        b = str(backend or "codex").strip().lower()
        with self._lock:
            data = self._read_unlocked()
            workspaces = data.get("workspaces", {})
            ws = workspaces.get(key)
            if not isinstance(ws, dict) or b not in ws:
                return False
            del ws[b]
            if not ws:
                del workspaces[key]
            self._write_unlocked(data)
            return True

    def list_defaults(self, backend: Optional[str] = None) -> List[Dict[str, Any]]:
        b_filter = str(backend).strip().lower() if backend else None
        with self._lock:
            data = self._read_unlocked()
            out: List[Dict[str, Any]] = []
            for key, ws in sorted((data.get("workspaces") or {}).items()):
                if not isinstance(ws, dict):
                    continue
                for b, rec in sorted(ws.items()):
                    if b_filter and b != b_filter:
                        continue
                    if isinstance(rec, dict) and rec.get("thread_id"):
                        item = dict(rec)
                        item["workspace_key"] = key
                        item["backend"] = b
                        out.append(item)
            return out
