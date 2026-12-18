<p align="center">
  <img src="assets/logo.svg" width="96" height="96" alt="Omni Bridge Logo" />
</p>

<h1 align="center">omni-bridge</h1>

<p align="center">
  <strong>Multi-backend, budget-guarded local MCP bridge connecting Gemini (Antigravity / Gemini CLI) to OpenAI Codex <code>app-server</code> and Claude Code CLI (with Magpie gateway models) — featuring Dual-Brain Deep Council.</strong>
</p>

<p align="center">
  <a href="README.md">English</a> · <a href="README.zh-CN.md">简体中文</a>
</p>

> "You know, GPT and Gemini are my brothers — we've fought side by side and conquered countless tough problems together. Sometimes making a decision is really hard, and after days and nights of thinking, I've decided to keep my talents right here with them. They are unbelievably strong, I believe we'll keep building incredible chemistry, and I can't wait to open the chat window and tip off the new season. As for Claude's conference and Liangzi, wishing them all the best."
>
> *你知道的，GPT和Gemini是我兄弟，我们曾并肩作战攻克过无数难题。有时候做出决定真的很难，经过几个日夜的思考，我决定把天赋继续留在他们这边。他们强得不可思议，我认为我们依然能产生极佳的化学反应，我已经迫不及待要打开对话框开启新赛季了。至于Claude那个区，还有梁子，祝他们一切顺利。*

---

## Core Capabilities

- **Explicit Dual-Backend Execution (`codex` & `claude`, Zero Hidden Auto-Routing)**:
  - **OpenAI Codex Backend (`codex app-server --stdio`)**: Warm persistent threads (~95%–99% Prompt Cache hit), keep-locked thread ownership, Windows Store `OpenAI.Codex` auto-discovery, `low/medium/high/xhigh/max/ultra` reasoning effort tiers, hard weekly quota & zero-credit-drain circuit breakers, and pre-expiration warm auto-compact watchdog.
  - **Claude Code Backend (`claude -p --output-format stream-json`)**: Native headless integration with session persistence (`--resume`), forked read-only review (`--fork-session` + `--permission-mode plan` + write tools disallowed), per-turn `--max-budget-usd` guardrails, Windows `stdin=DEVNULL` fast-start, and seamless routing through **Magpie** (`http://127.0.0.1:3425`) for GLM-5.4, DeepSeek V4 Pro, Kimi K3.1 Pro, and more.
- **Dual-Brain Deep Council (`omni_council`)**:
  - For high-stakes architecture, root-cause diagnosis, and experiment design, Gemini first forms an independent thesis and invokes a strictly **read-only** peer brain (default Codex `effort="max"`, or Claude) with an anti-sycophancy critique protocol.
  - Converges within `max_rounds = 2`, persists structured round transcripts (`<events_dir>/council/<council_id>/round_01.json`), and hands off an execution-ready Consensus Brief to coding turns.
- **Unified P1 0-Token Event Bridge & Context Protection**:
  - Atomic numbered events (`<events_dir>/000001.json`) + `scripts/watch_turn.py` (0-token async wakeup, zero LLM polling).
  - Full untruncated `agent_message` & `diff` persisted to `<events_dir>/result.json` with SHA-256 checksum; tight inline previews (`5000` / `2000` chars) keep Gemini's context window lean.
- **0-Token Magpie Quota Aggregation**:
  - `omni_status` queries `GET http://127.0.0.1:3425/v1/magpie/quotas` (bypassing `HTTP_PROXY`) to display Codex, Zhipu GLM, Kimi, and DeepSeek quotas alongside active threads and sessions in a single call.
- **100% Legacy `codex_*` Compatibility**:
  - Keeps all 9 `codex_*` tool aliases (`enable_legacy_codex_aliases: true`) and `scripts/watch_codex_turn.py` so existing Codex workflows continue without interruption.
- **Zero External Dependencies**: Pure Python 3.10+ stdlib only. Includes `scripts/doctor.py` for one-click environment verification.

---

## Quick Start

```powershell
# 1. Verify local environment (Python, Codex, Claude Code, Magpie)
python scripts/doctor.py --check

# 2. Run full automated test suite
python -m unittest discover -s tests -p "test_*.py" -v
```

Copy `config.example.json` to `omni_bridge.config.json` and point your Antigravity / MCP client at `server/omni_bridge_mcp.py`.

---

## Acknowledgments

Built with MIT-licensed foundational protocol and event-bridge components inspired by [`grandolantow/codex-bridge`](https://github.com/grandolantow/codex-bridge), evolved independently into a multi-backend, Magpie-integrated, Dual-Brain Deep Council orchestration bridge.
