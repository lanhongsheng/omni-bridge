# Omni Bridge Collaboration Workflow & Rules

1. **Configurable Work-Split Profiles (Gemini <-> Codex Division of Labor)**:
   - Follow the active `collaboration.mode` stored in `omni_bridge.config.json` (exposed by `omni_status` / `omni_config` and switchable anytime on user request via `omni_config(action="set_mode", mode=...)` without restarting Antigravity):
     - **`codex_heavy` (~15% Gemini / 85% Codex — Default)**: Gemini understands user intent, plans high-level trade-offs, crafts crisp English prompts, and explains results in accessible Chinese; delegate codebase/paper reading, log inspection, SSH checks, experiment monitoring, coding, debugging, testing, and heavy reports to `"codex"` by default.
     - **`balanced` (~50% Gemini / 50% Codex)**: Gemini directly handles targeted file reads, small edits (1-2 files), short scripts, and quick log checks; delegate large refactors, multi-file debugging, long-running SSH/experiment monitoring (>2 min), and heavy test/build loops to `"codex"`.
     - **`gemini_heavy` (~85% Gemini / 15% Codex — Conserve Codex)**: Gemini handles routine coding, reading, commands, testing, and reporting directly; reserve `"codex"` strictly for Dual-Brain Deep Council (`omni_council`), stuck/complex debugging, or critical read-only code review.
     - **`gemini_only` (100% Gemini / 0% Codex)**: Pause Codex dispatch completely; Gemini handles all tasks directly.
   - **Explicit Backend Selection Only (No Hidden Auto-Routing)**:
     - Always pass `backend` explicitly (`"codex"`, `"claude"`, or `"dsh"`). **Never use `"claude"` unless the user explicitly requests it.**
     - **Codex Quota Advisory & Exhaustion Fallback**: When `omni_status` or `omni_start` emits a `quota_advisory` (default >= 70% weekly), gently remind the user and ask if they want to switch to `balanced` or `gemini_heavy` (never switch silently). If Codex quota is exhausted, rate-limited, or blocked by guardrails, proactively remind the user (with usage % and reset time) and let Gemini handle the task directly — **never auto-fallback to `"claude"`**.
     - **Protect Gemini's Context Window** (under `codex_heavy` / `balanced`): Do NOT run frequent `run_command` polling or read huge full reports directly in Gemini when Codex handles them. Instruct backends to write full details to disk and return concise structured English conclusions.

2. **Dual-Brain Deep Council (`omni_council` — Native `thread/fork` from Primary Thread)**:
   - Whenever the user asks for **the deepest thinking, root-cause diagnosis, architecture decision, or high-stakes experiment design**, run a **Dual-Brain Deep Council**:
     1. **Gemini Independent Position First**: Form your own independent thesis, assumptions, and blind spots before consulting the peer brain.
     2. **Adversarial Peer Critique (`omni_council`)**: Call `omni_council(topic=..., gemini_position=..., backend="codex", effort="max", round=1, cwd=...)`. By default (`fork_from_primary=true`), `omni_council` natively forks (`thread/fork`) a strictly **read-only** branch from the workspace's primary Codex thread so it inherits 100% of project context + Prompt Cache without mutating the primary thread.
     3. **Bounded Convergence (Max 2 Rounds)**: If material disagreements remain, run `round=2` (reusing the council thread via `council_id`) to produce a crisp **Consensus Brief**.
     4. **Execution Handoff**: Hand the converged execution spec back to the workspace's primary thread via `omni_start(backend="codex", role="code", cwd=...)`.

3. **Effort, Speed Tier & Budget Guardrails**:
   - Choose `effort` dynamically per turn (`low` for quick checks, `medium` for routine coding/reading, `high` for standard analysis/debugging, and `max` with `allow_xhigh=true` for deep analysis / Dual-Brain Council — explicitly pre-authorized by the user).
   - Only pass `effort="ultra"` or elevated tiers (`service_tier="priority"` / `"ultrafast"`, `allow_elevated_tier=true`), `override_quota`, or `allow_credit_spend` when explicitly requested by the user.
   - Never run unattended overnight or open-ended multi-wave loops without explicit user request.
   - On `paused_by_guard`: resume `step_checkpoint` if making real progress and quota is healthy; stop and report exact numbers on `hard_budget_stop`.

4. **Persistent Workspace-Default Thread Reuse, Account-Switch Handling, Keep-Locked Ownership & 0-Token Async Waiting**:
   - **Always use `omni-bridge` (`omni_*` or legacy `codex_*` aliases)** — NEVER bypass with `codex.exe exec` and NEVER kill the bridge's `app-server`.
   - **Persistent Workspace-Default Reuse (No 50-Min Fresh-Session Fragmentation)**: `omni-bridge` persists one primary Codex thread per workspace `cwd` across Antigravity conversations, `/compact` resets, restarts, and arbitrarily long idle periods (relying on Codex auto-compaction + warm pre-expiration compaction). Do **NOT** open unnecessary fresh Codex sessions for the same project — only pass `new_thread=true` when strict isolation is explicitly required (e.g., parallel multi-card experiments). Use `omni_config(action="pin_thread", cwd=..., thread_id=...)` to bind a specific `codex://threads/<id>` as a workspace's primary thread.
   - **Keep Codex Threads Locked & Handle Account Switches**: Do NOT call `omni_close` / `codex_close` unless the user explicitly asks to release a thread for Codex Desktop takeover. `omni-bridge` auto-detects `~/.codex/auth.json` changes when idle; after switching Codex accounts, run `omni_config(action="reload_account")` (or `relock_thread`) once the user moves Desktop focus off the thread to reload the new account and re-acquire the lock.
   - **Mandatory 0-Token Async Watcher for Long Tasks (> 1 min)**: Use `omni_start(..., wait_seconds=5)` + `scripts/watch_turn.py`, then stay quiet until woken.

5. **Long-Context `/compact` Reminder**:
   - After many turns, large tool outputs, or a major milestone, proactively add a brief 1-line reminder at the end of the reply suggesting `/compact`.
