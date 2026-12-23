"""Unit tests for DeepSeek Harness (dsh) backend and OmniBridge integration."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from server.backends.dsh_backend import DshBackend
from server.omni_bridge_mcp import OmniBridge


def _make_fake_dsh_script(tmp_dir: Path, mode: str = "ok") -> Path:
    script = tmp_dir / f"fake_dsh_{mode}.py"
    if mode == "ok":
        body = textwrap.dedent(
            """
            import json, sys
            prompt = sys.stdin.read().strip()
            sid = "session-dsh-test-001"
            print(json.dumps({"type": "session", "sessionId": sid, "cwd": "."}), flush=True)
            print(json.dumps({"type": "status", "phase": "turn_start", "turn": 1}), flush=True)
            print(json.dumps({"type": "status", "phase": "step_start", "turn": 1, "step": 1}), flush=True)
            print(json.dumps({"type": "tool_call", "name": "read_file"}), flush=True)
            print(json.dumps({"type": "status", "phase": "step_end", "turn": 1, "step": 1}), flush=True)
            print(json.dumps({"type": "status", "phase": "turn_end", "turn": 1, "reason": {"kind": "completed"}}), flush=True)
            print(json.dumps({
                "type": "final",
                "sessionId": sid,
                "reason": {"kind": "completed"},
                "text": "DSH_OK: " + prompt[:40],
                "usage": {"input_tokens": 120, "output_tokens": 30},
            }), flush=True)
            """
        )
    elif mode == "missing_cred":
        body = textwrap.dedent(
            """
            import json, sys
            _ = sys.stdin.read()
            sid = "session-dsh-err-001"
            err = {"kind": "error", "error": {"message": "no API key", "code": "MISSING_CREDENTIAL"}}
            print(json.dumps({"type": "session", "sessionId": sid, "cwd": "."}), flush=True)
            print(json.dumps({"type": "status", "phase": "turn_end", "turn": 1, "reason": err}), flush=True)
            print(json.dumps({"type": "final", "sessionId": sid, "reason": err, "text": ""}), flush=True)
            sys.exit(1)
            """
        )
    else:  # guard
        body = textwrap.dedent(
            """
            import json, sys, time
            _ = sys.stdin.read()
            print(json.dumps({"type": "session", "sessionId": "session-dsh-guard"}), flush=True)
            for i in range(10):
                print(json.dumps({"type": "tool_call", "name": f"tool_{i}"}), flush=True)
                time.sleep(0.05)
            """
        )
    script.write_text(body.strip() + "\n", encoding="utf-8")
    return script


class FakeCodexStub:
    def __init__(self, events_dir: Path) -> None:
        self.events_dir = events_dir

    def tool_status(self) -> dict:
        return {"status": "ok", "stub": True}

    def shutdown(self) -> None:
        pass


class TestDshBackend(unittest.TestCase):
    def test_build_command_read_only_and_workspace_write(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            backend = DshBackend(events_root=Path(td))
            cmd_ro, perm_ro = backend._build_command(
                binary="dsh",
                profile="headless",
                role="council",
                session_id="session-123",
                sandbox="workspace-write",  # must be overridden to read-only for council!
                permission_mode=None,
                approval_policy="ask",
                extra_dirs=["/extra"],
            )
            self.assertEqual(perm_ro, "read-only")
            self.assertIn("--permission-mode", cmd_ro)
            self.assertEqual(cmd_ro[cmd_ro.index("--permission-mode") + 1], "read-only")
            self.assertEqual(cmd_ro[cmd_ro.index("--approval-policy") + 1], "never")
            self.assertIn("--session-id", cmd_ro)
            self.assertNotIn("--add-dir", cmd_ro)
            self.assertEqual(cmd_ro[-1], "-")

            cmd_rw, perm_rw = backend._build_command(
                binary="dsh",
                profile="headless",
                role="code",
                session_id=None,
                sandbox="workspace-write",
                permission_mode=None,
                approval_policy="never",
                extra_dirs=["/extra"],
            )
            self.assertEqual(perm_rw, "workspace-write")
            self.assertIn("--add-dir", cmd_rw)
            self.assertEqual(cmd_rw[-1], "-")

    def test_simulated_dsh_turn_result_and_watcher(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            fake_script = _make_fake_dsh_script(td_path, mode="ok")
            backend = DshBackend(events_root=td_path / "events")
            with mock.patch.object(backend, "_binary", return_value="fake-dsh"), mock.patch.object(
                backend,
                "_build_command",
                return_value=([sys.executable, str(fake_script)], "read-only"),
            ):
                res = backend.start_turn(
                    {"prompt": "Check DSH pipeline", "cwd": str(td_path), "role": "review", "wait_seconds": 10}
                )
            self.assertEqual(res["backend"], "dsh")
            self.assertEqual(res["status"], "completed")
            self.assertEqual(res["session_id"], "session-dsh-test-001")
            self.assertEqual(res["tool_calls"], 1)
            self.assertEqual(res["model_steps"], 1)
            self.assertIn("DSH_OK: Check DSH pipeline", res["agent_message"])
            self.assertEqual(res["resume_command"], "dsh tui --resume session-dsh-test-001")
            self.assertTrue(Path(res["full_output_path"]).exists())

            # Verify watch_turn.py accepts DSH's P1 event file cleanly (exit 0)
            watch_script = REPO_ROOT / "scripts" / "watch_turn.py"
            w = subprocess.run(
                [sys.executable, str(watch_script), "--watch-dir", res["events_dir"], "--after-seq", "0", "--timeout", "5"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(w.returncode, 0, f"watch_turn.py failed: {w.stderr}")
            ev = json.loads(w.stdout.strip())
            self.assertEqual(ev["schema"], 1)
            self.assertEqual(ev["backend"], "dsh")
            self.assertEqual(ev["status"], "completed")

    def test_missing_credential_error_reporting(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            fake_script = _make_fake_dsh_script(td_path, mode="missing_cred")
            backend = DshBackend(events_root=td_path / "events")
            with mock.patch.object(backend, "_binary", return_value="fake-dsh"), mock.patch.object(
                backend,
                "_build_command",
                return_value=([sys.executable, str(fake_script)], "read-only"),
            ):
                res = backend.start_turn(
                    {"prompt": "hi", "cwd": str(td_path), "role": "review", "wait_seconds": 10}
                )
            self.assertEqual(res["status"], "failed")
            self.assertEqual(res["error_code"], "MISSING_CREDENTIAL")
            self.assertIn("no API key", res["error"])

    def test_max_tool_calls_guardrail(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            fake_script = _make_fake_dsh_script(td_path, mode="guard")
            backend = DshBackend(events_root=td_path / "events")
            with mock.patch.object(backend, "_binary", return_value="fake-dsh"), mock.patch.object(
                backend,
                "_build_command",
                return_value=([sys.executable, str(fake_script)], "workspace-write"),
            ):
                res = backend.start_turn(
                    {"prompt": "loop", "cwd": str(td_path), "role": "code", "max_tool_calls": 2, "wait_seconds": 10}
                )
            self.assertEqual(res["status"], "paused_by_guard")
            self.assertIn("max_tool_calls=2", res["interrupted_reason"])

    def test_omni_bridge_dsh_council_and_status(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            fake_script = _make_fake_dsh_script(td_path, mode="ok")
            dsh = DshBackend(events_root=td_path / "events")
            bridge = OmniBridge(
                codex_bridge=FakeCodexStub(td_path / "events"),
                dsh_backend=dsh,
                omni_config={"enable_legacy_codex_aliases": True, "magpie": {"enabled": False}},
            )
            st = bridge.tool_omni_status()
            self.assertIn("dsh", st["backends"])
            self.assertEqual(st["server"]["version"], "1.2.1")

            with mock.patch.object(dsh, "_binary", return_value="fake-dsh"), mock.patch.object(
                dsh,
                "_build_command",
                return_value=([sys.executable, str(fake_script)], "read-only"),
            ):
                cres = bridge.tool_omni_council(
                    {
                        "backend": "dsh",
                        "topic": "Test DSH council",
                        "gemini_position": "Use P1 event bridge.",
                        "cwd": str(td_path),
                        "wait_seconds": 10,
                    }
                )
            self.assertEqual(cres["backend"], "dsh")
            self.assertEqual(cres["status"], "completed")
            self.assertTrue(cres["strict_read_only"])
            self.assertTrue(Path(cres["council_record_path"]).exists())

            closed = bridge.tool_omni_close({"backend": "dsh", "session_id": cres["session_id"]})
            self.assertEqual(closed["status"], "closed")


if __name__ == "__main__":
    unittest.main()
