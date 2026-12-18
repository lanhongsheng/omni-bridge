"""Unit tests for ClaudeCodeBackend (mocked Claude CLI subprocess + P1 Event Bridge)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from server.backends.claude_backend import ClaudeCodeBackend


class FakeStdout:
    def __init__(self, lines: list[str]) -> None:
        self._lines = list(lines)

    def __iter__(self):
        return iter(self._lines)


class FakePopen:
    def __init__(self, lines: list[str], returncode: int = 0) -> None:
        self.stdout = FakeStdout(lines)
        self.stderr = FakeStdout([])
        self._returncode = returncode
        self.terminated = False

    def wait(self, timeout=None):
        return self._returncode

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.terminated = True


class TestClaudeCodeBackend(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.events_root = Path(self.tmp.name) / "events"
        self.work_dir = Path(self.tmp.name) / "work"
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.fake_bin = Path(self.tmp.name) / "claude_mock.exe"
        self.fake_bin.write_text("", encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_stream_json_completion_and_result_file(self) -> None:
        backend = ClaudeCodeBackend(
            events_root=self.events_root,
            config={"enabled": True, "binary": str(self.fake_bin)},
            output_limits={"inline_agent_message_chars": 600, "inline_diff_preview_chars": 200},
        )
        long_text = "A" * 1200
        stream_lines = [
            json.dumps({
                "type": "assistant",
                "session_id": "sess-real-001",
                "message": {
                    "model": "zhipu/glm-5.4[1m]",
                    "content": [
                        {"type": "tool_use", "name": "Read"},
                        {"type": "text", "text": "Inspecting..."},
                    ],
                },
            }) + "\n",
            json.dumps({
                "type": "result",
                "session_id": "sess-real-001",
                "subtype": "success",
                "is_error": False,
                "num_turns": 2,
                "total_cost_usd": 0.045,
                "result": long_text,
                "usage": {"input_tokens": 500, "output_tokens": 200},
                "modelUsage": {"zhipu/glm-5.4[1m]": {"canonicalModel": "zhipu/glm-5.4"}},
            }) + "\n",
        ]
        captured_cmd: list[str] = []
        captured_kwargs: dict = {}

        def fake_popen(cmd, **kwargs):
            captured_cmd.extend(cmd)
            captured_kwargs.update(kwargs)
            return FakePopen(stream_lines, returncode=0)

        with mock.patch("server.backends.claude_backend.subprocess.Popen", side_effect=fake_popen):
            res = backend.start_turn({
                "prompt": "Audit module X",
                "role": "review",
                "cwd": str(self.work_dir),
                "effort": "max",
                "wait_seconds": 10,
            })

        self.assertEqual(res["status"], "completed")
        self.assertEqual(res["backend"], "claude")
        self.assertEqual(res["session_id"], "sess-real-001")
        self.assertEqual(res["model"], "zhipu/glm-5.4")
        self.assertEqual(res["tool_calls"], 1)
        self.assertEqual(res["num_turns"], 2)
        self.assertTrue(res["agent_message_truncated"])
        self.assertEqual(len(res["agent_message"]), 600)

        # Verify stdin=DEVNULL (eliminates Windows 3s wait) and strict read-only flags
        import subprocess
        self.assertEqual(captured_kwargs.get("stdin"), subprocess.DEVNULL)
        self.assertIn("--permission-mode", captured_cmd)
        self.assertIn("plan", captured_cmd)
        self.assertIn("--disallowedTools", captured_cmd)
        self.assertIn("Edit", captured_cmd)
        self.assertIn("Write", captured_cmd)

        # Verify full untruncated result.json and terminal event file exist
        result_path = Path(res["full_output_path"])
        self.assertTrue(result_path.exists())
        saved = json.loads(result_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["agent_message"], long_text)

        ev_files = sorted(Path(res["events_dir"]).glob("[0-9]*.json"))
        self.assertEqual(len(ev_files), 1)
        last_ev = json.loads(ev_files[-1].read_text(encoding="utf-8"))
        self.assertEqual(last_ev["schema"], 1)
        self.assertEqual(last_ev["event"], "completed")
        self.assertEqual(last_ev["status"], "completed")

        # Verify watch_turn.py consumes this Claude event with exit code 0
        w = subprocess.run(
            [sys.executable, str(_REPO_ROOT / "scripts" / "watch_turn.py"), "--watch-dir", res["events_dir"], "--timeout", "5"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(w.returncode, 0, msg=w.stdout + w.stderr)
        watched = json.loads(w.stdout.strip())
        self.assertEqual(watched["event"], "completed")

    def test_fork_review_passes_resume_and_fork_session(self) -> None:
        backend = ClaudeCodeBackend(
            events_root=self.events_root,
            config={"enabled": True, "binary": str(self.fake_bin)},
        )
        captured_cmd: list[str] = []

        def fake_popen(cmd, **kwargs):
            captured_cmd.extend(cmd)
            return FakePopen([
                json.dumps({
                    "type": "result",
                    "session_id": "sess-fork-002",
                    "subtype": "success",
                    "is_error": False,
                    "result": "LGTM",
                }) + "\n"
            ])

        with mock.patch("server.backends.claude_backend.subprocess.Popen", side_effect=fake_popen):
            res = backend.fork_review({
                "session_id": "sess-parent-001",
                "cwd": str(self.work_dir),
                "wait_seconds": 10,
            })

        self.assertEqual(res["status"], "completed")
        self.assertIn("--resume", captured_cmd)
        self.assertIn("sess-parent-001", captured_cmd)
        self.assertIn("--fork-session", captured_cmd)
        self.assertIn("plan", captured_cmd)

    def test_max_tool_calls_guard_triggers_paused_by_guard(self) -> None:
        backend = ClaudeCodeBackend(
            events_root=self.events_root,
            config={"enabled": True, "binary": str(self.fake_bin)},
        )
        stream_lines = [
            json.dumps({
                "type": "assistant",
                "session_id": "sess-guard-001",
                "message": {"content": [{"type": "tool_use", "name": "Bash"}, {"type": "tool_use", "name": "Bash"}]},
            }) + "\n",
        ]
        fake_proc = FakePopen(stream_lines, returncode=0)

        with mock.patch("server.backends.claude_backend.subprocess.Popen", return_value=fake_proc):
            res = backend.start_turn({
                "prompt": "Run checks",
                "cwd": str(self.work_dir),
                "max_tool_calls": 2,
                "wait_seconds": 10,
            })

        self.assertEqual(res["status"], "paused_by_guard")
        self.assertTrue(fake_proc.terminated)


if __name__ == "__main__":
    unittest.main()
