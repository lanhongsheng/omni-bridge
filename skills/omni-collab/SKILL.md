---
name: omni-collab
description: Multi-backend collaboration skill for omni-bridge pairing Gemini / Antigravity with OpenAI Codex app-server, Claude Code CLI (Magpie), and DeepSeek Harness (dsh), featuring persistent workspace-default thread reuse, native thread/fork Dual-Brain Deep Council (Gemini <-> GPT max consensus), 4 configurable work-split modes, P1 0-token async watching, and 100% legacy codex_* compatibility.
---

# Omni-Bridge Collaboration Skill

Use `omni-bridge` to coordinate Gemini (Antigravity) with **OpenAI Codex**, **Claude Code (via Magpie)**, and **DeepSeek Harness (`dsh`)** under configurable work-split profiles, persistent workspace-default thread reuse, strict budget guardrails, and 0-token async watching.

## Core Tools

- `omni_status`: Inspect active collaboration mode (`codex_heavy` / `balanced` / `gemini_heavy` / `gemini_only`), workspace primary thread bindings, Codex / Claude / DSH sessions, and 0-token Magpie provider quotas.
- `omni_config`: Switch collaboration work-split mode (`action="set_mode"`), pin/clear a workspace's primary Codex thread (`action="pin_thread"` / `"clear_thread"`), or reload a switched Codex account & re-lock primary threads (`action="reload_account"` / `"relock_thread"`). Persists immediately without restarting Antigravity.
- `omni_start(backend="codex"|"claude"|"dsh", ...)`: Explicitly dispatch a task (no hidden auto-routing). For Codex, automatically resumes the workspace's persisted primary thread across sessions and long idle gaps unless `new_thread=true` is explicitly passed.
- `omni_council(topic, gemini_position, backend="codex"|"claude"|"dsh", effort="max", round=1|2)`: Run **Dual-Brain Deep Council**. On Round 1 with Codex, natively forks (`thread/fork`) a read-only branch from the workspace's primary thread by default (`fork_from_primary=true`) to inherit full project context + Prompt Cache without mutating the primary thread.
- `omni_wait` / `omni_poll` / `omni_steer` / `omni_respond` / `omni_fork_review` / `omni_interrupt` / `omni_close`: Full lifecycle control.

## Standard Operating Procedures

### 1. Routine Execution & Work-Split Control
1. Respect the active `collaboration.mode` (`codex_heavy`, `balanced`, `gemini_heavy`, `gemini_only`). When the user asks to adjust the Gemini/Codex ratio, call `omni_config(action="set_mode", mode=...)`.
2. Pass `cwd` on every `omni_start(backend="codex", ...)` call so `omni-bridge` automatically resumes that workspace's primary thread instead of spawning redundant sessions. Pass `new_thread=true` only when strict isolation is explicitly needed.
3. For tasks expected to take > 1 minute, pass `wait_seconds=5`, then launch `scripts/watch_turn.py --watch-dir <events_dir> --bridge-pid <bridge_pid>` as a background command and wait reactively (0 polling).

### 2. Dual-Brain Deep Council (Deepest Thinking & Architecture)
1. **Think independently first**: Form Gemini's own position, assumptions, and open questions.
2. **Round 1**: Call `omni_council(topic=..., gemini_position=..., backend="codex", effort="max", round=1, cwd=...)` (natively forks read-only from the workspace's primary thread).
3. **Round 2 (only if real disagreements exist)**: Call `omni_council(..., council_id=<id>, round=2, previous_disagreements=...)` (automatically continues Round 1's council thread).
4. **Synthesize & Handoff**: Present the Consensus Brief to the user and hand off execution back to the workspace's primary thread via `omni_start(backend="codex", role="code", cwd=...)`.

### 3. Keep Codex Threads Locked & Handle Account Switches
- Never call `omni_close` or `codex_close` unless the user explicitly asks to release a thread for Codex Desktop takeover.
- After switching Codex accounts in Codex Desktop, `omni-bridge` auto-recycles its `codex app-server` when idle; call `omni_config(action="reload_account")` or `omni_config(action="relock_thread", cwd=...)` to immediately pick up the new account and re-lock the primary thread.
