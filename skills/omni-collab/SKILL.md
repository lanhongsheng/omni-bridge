---
name: omni-collab
description: Multi-backend collaboration skill for omni-bridge pairing Gemini / Antigravity with OpenAI Codex app-server and Claude Code CLI (including Magpie gateway models), featuring Dual-Brain Deep Council (Gemini <-> GPT max consensus), P1 0-token async watching, and 100% legacy codex_* compatibility.
---

# Omni-Bridge Collaboration Skill

Use `omni-bridge` to coordinate Gemini (Antigravity) with **OpenAI Codex** and **Claude Code (via Magpie)** under strict budget guardrails, 0-token async watching, and context protection.

## Core Tools

- `omni_status`: Inspect Codex warm threads & weekly quota, Claude Code active sessions & Magpie model, and 0-token Magpie provider quotas (Codex / Zhipu GLM / Kimi / DeepSeek) in one call.
- `omni_start(backend="codex"|"claude", ...)`: Explicitly dispatch a task to Codex or Claude Code (no hidden auto-routing). Legacy `codex_*` aliases remain 100% supported for existing Codex workflows.
- `omni_council(topic, gemini_position, backend="codex"|"claude", effort="max", round=1|2)`: Run **Dual-Brain Deep Council** (strictly read-only adversarial deliberation between Gemini and GPT/Claude, capped at 2 rounds) before handing off execution.
- `omni_wait` / `omni_poll` / `omni_steer` / `omni_respond` / `omni_fork_review` / `omni_interrupt` / `omni_close`: Full lifecycle control.

## Standard Operating Procedures

### 1. Routine Execution (Codex or Claude Code)
1. Call `omni_status` if you need to inspect warm `thread_id`/`session_id` or current quotas.
2. Dispatch concise English instructions with explicit `backend="codex"` or `backend="claude"`.
3. For tasks expected to take > 1 minute, pass `wait_seconds=5`, then launch `scripts/watch_turn.py --watch-dir <events_dir> --bridge-pid <bridge_pid>` as a background command and wait reactively (0 polling).
4. Explain key conclusions and next steps to the user in clear Chinese; read `full_output_path` only when specific details are needed.

### 2. Dual-Brain Deep Council (Deepest Thinking & Architecture)
1. **Think independently first**: Form Gemini's own position, assumptions, and open questions.
2. **Round 1**: Call `omni_council(topic=..., gemini_position=..., backend="codex", effort="max", round=1, cwd=...)`.
3. **Round 2 (only if real disagreements exist)**: Call `omni_council(..., council_id=<id>, session_id=<sid>, round=2, previous_disagreements=...)`.
4. **Synthesize & Handoff**: Present the Consensus Brief to the user (or proceed to `omni_start(..., role="code")` once aligned).

### 3. Cross-Model Read-Only Review
- After Codex produces changes, invoke `omni_start(backend="claude", role="review", cwd=..., prompt=...)` (runs Claude Code with `--permission-mode plan` and write tools disallowed via Magpie) for an independent second-model audit.

### 4. Keep Codex Threads Locked
- Never call `omni_close` or `codex_close` unless the user explicitly asks to release a Codex thread for Codex Desktop takeover.
