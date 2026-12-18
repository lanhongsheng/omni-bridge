"""Unit tests for OmniBridge, Dual-Brain Deep Council, MagpieQuotaClient, and legacy codex_* aliases."""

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

from server.core.council import build_council_prompt
from server.core.magpie_quota import fetch_magpie_quotas
from server.omni_bridge_mcp import OmniBridge, OmniMCPStdioServer


class FakeCodexBridge:
    def __init__(self, events_dir: Path) -> None:
        self.events_dir = events_dir
        self.last_start_args = None
        self.last_status_called = False

    def tool_status(self):
        self.last_status_called = True
        return {"status": "ok", "reusable_threads": [{"thread_id": "t-rsi-001"}]}

    def tool_start(self, args):
        self.last_start_args = dict(args)
        return {
            "status": "completed",
            "thread_id": args.get("thread_id") or "t-council-001",
            "turn_id": "turn-001",
            "agent_message": "Independent Thesis: Confirmed with one caveat.",
            "full_output_path": str(self.events_dir / "result.json"),
        }

    def tool_wait(self, args):
        return {"status": "completed", "thread_id": args.get("thread_id")}

    def tool_poll(self, args):
        return {"status": "running", "thread_id": args.get("thread_id")}

    def tool_steer(self, args):
        return {"status": "ok"}

    def tool_respond(self, args):
        return {"status": "ok"}

    def tool_fork_review(self, args):
        return {"status": "completed", "thread_id": "t-fork-001"}

    def tool_interrupt(self, args):
        return {"status": "interrupted"}

    def tool_close(self, args):
        return {"status": "ok"}

    def shutdown(self):
        pass


class TestCouncilAndOmniBridge(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.events_root = Path(self.tmp.name) / "events"
        self.events_root.mkdir(parents=True, exist_ok=True)
        self.fake_codex = FakeCodexBridge(self.events_root)
        self.bridge = OmniBridge(
            codex_bridge=self.fake_codex,
            omni_config={
                "enable_legacy_codex_aliases": True,
                "backends": {"claude": {"enabled": True, "binary": "auto"}},
                "council": {"default_backend": "codex", "max_rounds": 2, "strict_read_only": True},
                "magpie": {"enabled": False},
            },
        )
        self.server = OmniMCPStdioServer(self.bridge)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_explicit_backend_required_no_auto_routing(self) -> None:
        res = self.bridge.tool_omni_start({"backend": "auto", "prompt": "Hello"})
        self.assertEqual(res["status"], "error")
        self.assertIn("Auto-routing is disabled", res["error"])

    def test_legacy_codex_aliases_exposed_and_routed(self) -> None:
        list_resp = self.server.handle_request({"id": 1, "method": "tools/list", "params": {}})
        tool_names = {t["name"] for t in list_resp["result"]["tools"]}
        self.assertIn("omni_status", tool_names)
        self.assertIn("omni_council", tool_names)
        self.assertIn("codex_status", tool_names)
        self.assertIn("codex_start", tool_names)

        call_resp = self.server.handle_request({
            "id": 2,
            "method": "tools/call",
            "params": {"name": "codex_status", "arguments": {}},
        })
        self.assertFalse(call_resp["result"]["isError"])
        self.assertTrue(self.fake_codex.last_status_called)

    def test_dual_brain_council_enforces_read_only_max_effort_and_persists_record(self) -> None:
        res = self.bridge.tool_omni_council({
            "topic": "Should we split EngineCore recovery from hot-swap loop?",
            "gemini_position": "Yes, isolate recovery in a supervisor process to avoid 85 GiB zombie HBM.",
            "open_questions": ["Does supervisor isolation add cold-restart latency?"],
            "round": 1,
        })
        self.assertEqual(res["status"], "completed")
        self.assertTrue(res["strict_read_only"])
        self.assertEqual(res["council_round"], 1)
        self.assertEqual(self.fake_codex.last_start_args["role"], "review")
        self.assertEqual(self.fake_codex.last_start_args["sandbox"], "read-only")
        self.assertEqual(self.fake_codex.last_start_args["effort"], "max")
        self.assertTrue(self.fake_codex.last_start_args["allow_xhigh"])
        self.assertIn("STRICT READ-ONLY MODE", self.fake_codex.last_start_args["prompt"])

        rec_path = Path(res["council_record_path"])
        self.assertTrue(rec_path.exists())
        rec = json.loads(rec_path.read_text(encoding="utf-8"))
        self.assertEqual(rec["round"], 1)
        self.assertEqual(rec["backend"], "codex")

    def test_council_blocks_beyond_max_rounds(self) -> None:
        res = self.bridge.tool_omni_council({
            "topic": "Test",
            "gemini_position": "Pos",
            "round": 3,
        })
        self.assertEqual(res["status"], "blocked")
        self.assertIn("max_rounds=2", res["error"])

    def test_build_council_prompt_round2_includes_disagreements(self) -> None:
        p = build_council_prompt(
            topic="Topic",
            gemini_position="Updated pos",
            round_num=2,
            previous_disagreements="Disagreed on timeout threshold",
        )
        self.assertIn("Final Convergence", p)
        self.assertIn("Disagreed on timeout threshold", p)

    def test_magpie_quota_client_parses_payload(self) -> None:
        sample = {
            "data": [
                {
                    "provider": "zhipu",
                    "name": "Zhipu GLM",
                    "kind": "plan",
                    "plan": "max",
                    "windows": [{"name": "7 days", "used": 3, "remaining": 97, "resetsAt": "2026-12-24T11:51:47Z"}],
                },
                {
                    "provider": "deepseek",
                    "name": "DeepSeek",
                    "kind": "balance",
                    "windows": [],
                    "balance": "¥1031.48",
                },
            ]
        }

        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps(sample).encode("utf-8")

        class FakeOpener:
            def open(self, req, timeout=2.0):
                return FakeResp()

        with mock.patch("server.core.magpie_quota.urllib.request.build_opener", return_value=FakeOpener()):
            out = fetch_magpie_quotas("http://127.0.0.1:3425")

        self.assertTrue(out["available"])
        self.assertEqual(len(out["providers"]), 2)
        self.assertEqual(out["providers"][0]["windows"][0]["used_pct"], 3.0)
        self.assertEqual(out["providers"][1]["balance"], "¥1031.48")


if __name__ == "__main__":
    unittest.main()
