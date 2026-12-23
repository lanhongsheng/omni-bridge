<p align="center">
  <img src="assets/logo.svg" width="96" height="96" alt="Omni Bridge Logo" />
</p>

<h1 align="center">omni-bridge</h1>

<p align="center">
  <strong>Multi-backend, budget-guarded local MCP bridge connecting Gemini (Antigravity / Gemini CLI) to OpenAI Codex <code>app-server</code>, Claude Code CLI (with Magpie gateway models), and DeepSeek Harness (<code>dsh</code>) — featuring Dual-Brain Deep Council.</strong>
</p>

<p align="center">
  <a href="README.md">English</a> · <a href="README.zh-CN.md">简体中文</a>
</p>

> "You know, GPT and Gemini are my brothers — we've fought side by side and conquered countless tough problems together. Sometimes making a decision is really hard, and after days and nights of thinking, I've decided to keep my talents right here with them. They are unbelievably strong, I believe we'll keep building incredible chemistry, and I can't wait to open the chat window and tip off the new season. As for Claude's conference and Liangzi, wishing them all the best."
>
> *你知道的，GPT和Gemini是我兄弟，我们曾并肩作战攻克过无数难题。有时候做出决定真的很难，经过几个日夜的思考，我决定把天赋继续留在他们这边。他们强得不可思议，我认为我们依然能产生极佳的化学反应，我已经迫不及待要打开对话框开启新赛季了。至于Claude那个区，还有梁子，祝他们一切顺利。*

---

## Core Capabilities

- **Explicit Three-Backend Execution (`codex`, `claude`, `dsh` — Zero Hidden Auto-Routing)**:
  - **OpenAI Codex (`backend="codex"`, `codex app-server --stdio`)**: Warm persistent threads (~95%–99% Prompt Cache hit), keep-locked thread ownership visible in Codex Desktop, Windows Store `OpenAI.Codex` auto-discovery, `low/medium/high/xhigh/max/ultra` reasoning effort tiers, hard weekly quota & zero-credit-drain circuit breakers, and pre-expiration warm auto-compact watchdog.
  - **Claude Code (`backend="claude"`, `claude -p --output-format stream-json`)**: Native headless integration with session persistence (`--resume`), forked read-only review (`--fork-session` + `--permission-mode plan` + write tools disallowed), per-turn `--max-budget-usd` guardrails, Windows `stdin=DEVNULL` fast-start, and seamless routing through **Magpie** (`http://127.0.0.1:3425`) for GLM-5.4, DeepSeek V4 Pro, Kimi K3.1 Pro, and more.
  - **DeepSeek Harness (`backend="dsh"`, `dsh --profile headless --json -`)**: Native headless NDJSON integration over stdin, persisted session resumption (`--session-id`), strict `--permission-mode read-only` vs `workspace-write` + `--approval-policy never` isolation, tool/step guardrails, and instant human takeover via DeepSeek Harness Desktop or `dsh tui --resume <session_id>`.
- **Persistent Workspace-Default Thread Reuse & Account-Switch Recovery**:
  - Persists one primary Codex thread per workspace (`cwd`) across Antigravity conversations, `/compact` resets, restarts, and arbitrarily long idle gaps (retiring 50-minute fresh-session fragmentation while relying on Codex auto-compaction). Only opens an isolated session when `new_thread=true` is explicitly requested.
  - Auto-detects `~/.codex/auth.json` changes when idle and provides `omni_config(action="reload_account"|"relock_thread")` to seamlessly pick up switched Codex accounts and re-lock primary threads.
- **Configurable 4-Profile Gemini <-> Codex Work-Split (`omni_config`)**:
  - Dynamically tune how much work stays in Gemini vs Codex without restarting Antigravity: `codex_heavy` (~15/85, default), `balanced` (~50/50), `gemini_heavy` (~85/15), and `gemini_only` (100/0, physically blocks Codex dispatch), with optional non-intrusive weekly quota advisories (default 70%).
- **Dual-Brain Deep Council (`omni_council` with Native `thread/fork`)**:
  - For high-stakes architecture, root-cause diagnosis, and experiment design, Gemini first forms an independent thesis and invokes a strictly **read-only** peer brain (default Codex `effort="max"`, or `claude` / `dsh`) with an anti-sycophancy critique protocol.
  - On Round 1 with Codex, natively forks (`thread/fork`) from the workspace's primary Codex thread by default (`fork_from_primary=true`) so the council inherits 100% of project history + Prompt Cache without mutating the primary thread, converges within `max_rounds = 2`, persists structured round transcripts (`<events_dir>/council/<council_id>/round_01.json`), and hands off an execution-ready Consensus Brief back to the primary thread.
- **Unified P1 0-Token Event Bridge & Context Protection**:
  - Atomic numbered events (`<events_dir>/000001.json`) + `scripts/watch_turn.py --watch-dir <events_dir>` (0-token async wakeup, zero LLM polling).
  - Full untruncated `agent_message` & `diff` persisted to `<events_dir>/result.json` with SHA-256 checksum; tight inline previews (`5000` / `2000` chars) keep Gemini's context window lean.
- **0-Token Magpie Quota Aggregation**:
  - `omni_status` queries `GET http://127.0.0.1:3425/v1/magpie/quotas` (bypassing `HTTP_PROXY`) to display Codex, Zhipu GLM, Kimi, and DeepSeek quotas alongside active threads and sessions in a single call.
- **100% Legacy `codex_*` Compatibility**:
  - Keeps all 9 `codex_*` tool aliases (`enable_legacy_codex_aliases: true`) and `scripts/watch_codex_turn.py` so existing Codex workflows continue without interruption.
- **Zero External Dependencies**: Pure Python 3.10+ stdlib only. Includes `scripts/doctor.py` for one-click environment verification.

---

## Recommended Companion: Magpie (`yetone/magpie`)

We strongly recommend pairing `omni-bridge` with [**Magpie**](https://github.com/yetone/magpie) (optional, not required for standalone Codex / Claude / DSH usage):

- **Unified Local Multi-Provider Gateway (`http://127.0.0.1:3425`)**: Connects ChatGPT/Codex, Zhipu GLM, Kimi Code, DeepSeek, and other providers into one local gateway and lets you switch Claude Code's active model in one command (`magpie-cli claude zhipu/glm-5.4`).
- **0-Token Live Quota Dashboard**: `omni_status` and `scripts/doctor.py` query Magpie's `/v1/magpie/quotas` endpoint directly with zero LLM token consumption so you always know exact remaining quotas across every provider before dispatching work.

---

## Session Visibility & Human Takeover

| Backend | Live / Persisted Session Visibility | Human Takeover |
| :--- | :--- | :--- |
| **`codex`** | Visible live in Codex Desktop (locked while bridge owns thread) | Fork chat in Codex Desktop or call `omni_close` to unlock |
| **`dsh`** | Shared `$DSH_HOME/sessions` store across Desktop / Web / TUI | Open session in DeepSeek Harness Desktop or run `dsh tui --resume <session_id>` |
| **`claude`** | Persisted under `~/.claude/projects/` | Run `claude --resume <session_id>` in any terminal |

---

## Quick Start

```powershell
# 1. Verify local environment (Python, Codex, Claude Code, DSH, Magpie)
python scripts/doctor.py --check

# 2. Run full automated test suite
python -m unittest discover -s tests -p "test_*.py" -v
```

Copy `config.example.json` to `omni_bridge.config.json` and point your Antigravity / MCP client at `server/omni_bridge_mcp.py`.

---

## Acknowledgments

Built with MIT-licensed foundational protocol and event-bridge components inspired by [`grandolantow/codex-bridge`](https://github.com/grandolantow/codex-bridge), evolved independently into a multi-backend, Magpie-integrated, Dual-Brain Deep Council orchestration bridge.
