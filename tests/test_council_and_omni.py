"""Unit tests for OmniBridge, workspace-default thread reuse, Dual-Brain Council fork, 4 work-split modes, MagpieQuotaClient, and legacy codex_* aliases."""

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
        self.last_fork_args = None
        self.last_status_called = False
        self.start_counter = 0
        self.fail_resume_for = set()
        self.fail_fork_for = set()
        self.weekly_used_pct = 45.0
        self.reloaded_targets = None
        self.relocked = []

    def tool_status(self):
        self.last_status_called = True
        return {
            "status": "ok",
            "reusable_threads": [{"thread_id": "t-rsi-001"}],
            "quota": {"weekly_used_pct": self.weekly_used_pct},
        }

    def tool_start(self, args):
        self.last_start_args = dict(args)
        tid = args.get("thread_id")
        if tid and tid in self.fail_resume_for:
            return {"status": "error", "error": f"thread/resume failed: thread {tid} not found"}
        if not tid:
            self.start_counter += 1
            tid = f"t-created-{self.start_counter:03d}"
        return {
            "status": "completed",
            "thread_id": tid,
            "turn_id": "turn-001",
            "agent_message": "Independent Thesis: Confirmed with one caveat.",
            "full_output_path": str(self.events_dir / "result.json"),
            "quota": {"weekly_used_pct": self.weekly_used_pct},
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
        self.last_fork_args = dict(args)
        src = args.get("thread_id")
        if src in self.fail_fork_for:
            return {"status": "error", "error": f"thread/fork failed: thread {src} unavailable"}
        return {
            "status": "completed",
            "thread_id": "t-council-fork-001",
            "turn_id": "turn-fork-001",
            "agent_message": "Forked Council Critique: Verified primary context.",
            "full_output_path": str(self.events_dir / "fork_result.json"),
        }

    def tool_reload_account(self, relock_targets=None):
        self.reloaded_targets = list(relock_targets or [])
        return {"status": "ok", "reloaded": True, "relocked_threads": self.reloaded_targets}

    def tool_relock_thread(self, thread_id, cwd=None):
        rec = {"status": "ok", "thread_id": thread_id, "cwd": cwd, "locked": True}
        self.relocked.append(rec)
        return rec

    def tool_lock_all_local_threads(self, skip_ids=None):
        return {"status": "ok", "total_discovered": 2, "locked": ["t-1", "t-2"], "already_locked": [], "skipped_busy": []}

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
        self.cfg_path = Path(self.tmp.name) / "omni_bridge.config.json"
        self.cfg_path.write_text(
            json.dumps(
                {
                    "enable_legacy_codex_aliases": True,
                    "collaboration": {"mode": "codex_heavy", "quota_advisory_threshold_pct": 70.0},
                    "threads": {"auto_reuse_workspace_default": True},
                    "backends": {"claude": {"enabled": True, "binary": "auto"}},
                    "council": {
                        "default_backend": "codex",
                        "max_rounds": 2,
                        "strict_read_only": True,
                        "fork_from_primary": True,
                    },
                    "magpie": {"enabled": False},
                }
            ),
            encoding="utf-8",
        )
        self.fake_codex = FakeCodexBridge(self.events_root)
        self.bridge = OmniBridge(
            codex_bridge=self.fake_codex,
            omni_config=json.loads(self.cfg_path.read_text(encoding="utf-8")),
            omni_config_path=self.cfg_path,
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
        self.assertIn("omni_config", tool_names)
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

    def test_workspace_default_thread_auto_reuse_and_isolation(self) -> None:
        ws = str(Path(self.tmp.name) / "project_rsi")
        Path(ws).mkdir(parents=True, exist_ok=True)

        # First call creates a thread and binds it as workspace default
        r1 = self.bridge.tool_omni_start({"backend": "codex", "cwd": ws, "prompt": "Turn 1"})
        self.assertEqual(r1["thread_id"], "t-created-001")
        self.assertNotIn("thread_reused_from_workspace_default", r1)

        # Second call without thread_id automatically reuses the persisted primary thread
        r2 = self.bridge.tool_omni_start({"backend": "codex", "cwd": ws, "prompt": "Turn 2"})
        self.assertEqual(r2["thread_id"], "t-created-001")
        self.assertTrue(r2["thread_reused_from_workspace_default"])

        # Isolated new_thread=True opens a fresh thread WITHOUT overwriting workspace default
        r3 = self.bridge.tool_omni_start({"backend": "codex", "cwd": ws, "prompt": "Card 6", "new_thread": True})
        self.assertEqual(r3["thread_id"], "t-created-002")

        # Next normal call still returns to the original workspace default
        r4 = self.bridge.tool_omni_start({"backend": "codex", "cwd": ws, "prompt": "Turn 4"})
        self.assertEqual(r4["thread_id"], "t-created-001")

        # Pinning via codex://threads/<id> URI works and persists
        pin_res = self.bridge.tool_omni_config({
            "action": "pin_thread",
            "cwd": ws,
            "thread_id": "codex://threads/01a279a2-59cf-7873-82d2-cd786901a211",
            "note": "RedRSI Primary",
        })
        self.assertEqual(pin_res["status"], "ok")
        self.assertEqual(pin_res["binding"]["thread_id"], "01a279a2-59cf-7873-82d2-cd786901a211")

        r5 = self.bridge.tool_omni_start({"backend": "codex", "cwd": ws, "prompt": "Turn 5"})
        self.assertEqual(r5["thread_id"], "01a279a2-59cf-7873-82d2-cd786901a211")

        # Stale deleted default recovers gracefully by starting a fresh thread
        self.fake_codex.fail_resume_for.add("01a279a2-59cf-7873-82d2-cd786901a211")
        r6 = self.bridge.tool_omni_start({"backend": "codex", "cwd": ws, "prompt": "Turn 6"})
        self.assertEqual(r6["status"], "completed")
        self.assertEqual(r6["stale_default_replaced"], "01a279a2-59cf-7873-82d2-cd786901a211")
        self.assertEqual(r6["thread_id"], "t-created-003")

    def test_dual_brain_council_forks_from_workspace_primary_and_continues_round2(self) -> None:
        ws = str(Path(self.tmp.name) / "project_rsi")
        Path(ws).mkdir(parents=True, exist_ok=True)
        self.bridge.tool_omni_config({
            "action": "pin_thread",
            "cwd": ws,
            "thread_id": "t-primary-rsi",
        })

        # Round 1 forks natively from t-primary-rsi without clobbering primary binding
        res1 = self.bridge.tool_omni_council({
            "topic": "Should we split EngineCore recovery from hot-swap loop?",
            "gemini_position": "Yes, isolate recovery in a supervisor process.",
            "cwd": ws,
            "round": 1,
        })
        self.assertEqual(res1["status"], "completed")
        self.assertEqual(res1["council_mode"], "forked_from_primary")
        self.assertEqual(res1["forked_from_thread_id"], "t-primary-rsi")
        self.assertEqual(res1["primary_thread_id"], "t-primary-rsi")
        self.assertEqual(res1["thread_id"], "t-council-fork-001")
        self.assertEqual(self.fake_codex.last_fork_args["thread_id"], "t-primary-rsi")
        self.assertEqual(self.fake_codex.last_fork_args["effort"], "max")
        self.assertTrue(self.fake_codex.last_fork_args["allow_xhigh"])

        # Workspace primary thread must remain untouched
        saved = self.bridge.workspace_threads.get_default(ws, "codex")
        self.assertEqual(saved["thread_id"], "t-primary-rsi")

        # Round 2 automatically continues t-council-fork-001 using only council_id
        res2 = self.bridge.tool_omni_council({
            "topic": "Should we split EngineCore recovery from hot-swap loop?",
            "gemini_position": "Updated position after Round 1.",
            "council_id": res1["council_id"],
            "cwd": ws,
            "round": 2,
            "previous_disagreements": "Supervisor restart overhead.",
        })
        self.assertEqual(res2["status"], "completed")
        self.assertEqual(res2["council_mode"], "continued_council_thread")
        self.assertEqual(res2["thread_id"], "t-council-fork-001")
        self.assertEqual(res2["primary_thread_id"], "t-primary-rsi")

    def test_dual_brain_council_fallback_when_fork_fails(self) -> None:
        ws = str(Path(self.tmp.name) / "project_fallback")
        Path(ws).mkdir(parents=True, exist_ok=True)
        self.bridge.tool_omni_config({"action": "pin_thread", "cwd": ws, "thread_id": "t-deleted"})
        self.fake_codex.fail_fork_for.add("t-deleted")

        res = self.bridge.tool_omni_council({
            "topic": "Fallback test",
            "gemini_position": "Position",
            "cwd": ws,
            "round": 1,
        })
        self.assertEqual(res["status"], "completed")
        self.assertEqual(res["council_mode"], "fresh_read_only_fallback")
        self.assertIn("thread/fork failed", res["fork_fallback_reason"])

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

    def test_collaboration_work_split_modes_and_quota_advisory(self) -> None:
        # High weekly quota triggers gentle advisory under codex_heavy
        self.fake_codex.weekly_used_pct = 74.0
        st = self.bridge.tool_omni_status()
        self.assertEqual(st["collaboration"]["mode"], "codex_heavy")
        self.assertIn("quota_advisory", st["collaboration"])

        # Switch to balanced -> persists to disk and clears codex_heavy advisory
        upd = self.bridge.tool_omni_config({"action": "set_mode", "mode": "balanced"})
        self.assertEqual(upd["status"], "ok")
        self.assertEqual(upd["collaboration"]["mode"], "balanced")
        disk_cfg = json.loads(self.cfg_path.read_text(encoding="utf-8"))
        self.assertEqual(disk_cfg["collaboration"]["mode"], "balanced")

        # Switch to gemini_only -> physically blocks Codex dispatch unless override_mode=True
        self.bridge.tool_omni_config({"action": "set_mode", "mode": "gemini_only"})
        blocked = self.bridge.tool_omni_start({"backend": "codex", "prompt": "Should block"})
        self.assertEqual(blocked["status"], "blocked")
        self.assertEqual(blocked["reason"], "collaboration_mode_gemini_only")

        allowed = self.bridge.tool_omni_start({"backend": "codex", "prompt": "Explicit override", "override_mode": True})
        self.assertEqual(allowed["status"], "completed")

    def test_reload_account_and_relock_thread(self) -> None:
        ws = str(Path(self.tmp.name) / "project_rsi")
        Path(ws).mkdir(parents=True, exist_ok=True)
        self.bridge.tool_omni_config({"action": "pin_thread", "cwd": ws, "thread_id": "t-main-123"})

        rel = self.bridge.tool_omni_config({"action": "reload_account", "cwd": ws})
        self.assertEqual(rel["status"], "ok")
        self.assertTrue(rel["reloaded"])
        self.assertEqual(self.fake_codex.reloaded_targets[0]["thread_id"], "t-main-123")

        lock = self.bridge.tool_omni_config({"action": "relock_thread", "cwd": ws})
        self.assertEqual(lock["status"], "ok")
        self.assertTrue(lock["locked"])
        self.assertEqual(lock["thread_id"], "t-main-123")

        lock_all = self.bridge.tool_omni_config({"action": "lock_all"})
        self.assertEqual(lock_all["status"], "ok")
        self.assertEqual(lock_all["locked"], ["t-1", "t-2"])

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
