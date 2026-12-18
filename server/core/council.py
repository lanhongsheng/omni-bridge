"""Dual-Brain Deep Council protocol (Gemini <-> GPT/Claude adversarial consensus).

For the deepest reasoning, architecture decisions, root-cause investigations,
and experiment designs, Gemini first forms its own independent position and
then invokes `omni_council` so the peer brain (Codex `effort=max` by default,
or Claude Code via Magpie) independently evaluates the problem, challenges
Gemini's assumptions without sycophancy, and converges within `max_rounds`
before any execution begins.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from .event_bridge import atomic_write, json_bytes, sanitize_segment, utc_iso

DEFAULT_MAX_COUNCIL_ROUNDS = 2


def build_council_prompt(
    topic: str,
    gemini_position: str,
    round_num: int = 1,
    max_rounds: int = DEFAULT_MAX_COUNCIL_ROUNDS,
    open_questions: Optional[List[str]] = None,
    evidence_paths: Optional[List[str]] = None,
    previous_disagreements: Optional[str] = None,
) -> str:
    """Build a strict, anti-sycophancy, read-only adversarial council prompt."""
    questions_block = ""
    if open_questions:
        lines = "\n".join(f"- {q}" for q in open_questions if str(q).strip())
        if lines:
            questions_block = f"\n## Specific Open Questions to Resolve\n{lines}\n"

    evidence_block = ""
    if evidence_paths:
        lines = "\n".join(f"- `{p}`" for p in evidence_paths if str(p).strip())
        if lines:
            evidence_block = f"\n## Key Files / Evidence to Inspect (Read-Only)\n{lines}\n"

    disagreement_block = ""
    if round_num > 1 and previous_disagreements:
        disagreement_block = (
            f"\n## Unresolved Disagreements from Prior Round\n{previous_disagreements.strip()}\n"
        )

    if round_num <= 1:
        round_instructions = (
            "This is **Council Round 1 (Independent Analysis + Adversarial Critique)**.\n"
            "1. **Independent Assessment First**: Inspect the cited files/evidence (READ-ONLY — do NOT modify any files or run mutating commands) and form your own independent diagnosis or architectural recommendation BEFORE reacting to Gemini.\n"
            "2. **Challenge Gemini's Position**: Critically audit Gemini's thesis, assumptions, and blind spots. Do NOT be polite or sycophantic; explicitly call out weak assumptions, missing failure modes, hidden trade-offs, or better alternatives.\n"
            "3. **Distinguish Evidence vs. Speculation**: Clearly label verified facts vs. hypotheses needing tests.\n"
            "4. **Output Structure**: Respond in concise, structured English with:\n"
            "   - `Independent Thesis`\n"
            "   - `Points of Agreement with Gemini`\n"
            "   - `Challenges / Blind Spots in Gemini's Position`\n"
            "   - `Concrete Alternative or Refinement`\n"
            "   - `Convergence Verdict` (`CONVERGED` or `NEEDS_ROUND_2` with exact open points)."
        )
    else:
        round_instructions = (
            f"This is **Council Round {round_num} of {max_rounds} (Final Convergence & Execution Brief)**.\n"
            "1. Focus strictly on the remaining disagreements and Gemini's updated position (READ-ONLY — do NOT modify files).\n"
            "2. Either concede with reason or hold ground with concrete evidence; avoid circular debate.\n"
            "3. Produce a crisp, execution-ready **Consensus Brief** in structured English:\n"
            "   - `Final Agreed Decision`\n"
            "   - `Resolved Disagreements & Rationale`\n"
            "   - `Residual Risks / Decisions Requiring User Sign-off`\n"
            "   - `Actionable Execution Spec` (exact files, invariants, and verification checks for the coding turn)."
        )

    return (
        f"# Dual-Brain Deep Council — Round {round_num}/{max_rounds}\n"
        f"**STRICT READ-ONLY MODE**: Do NOT edit files, do NOT run mutating commands, do NOT start training/benchmarks.\n\n"
        f"## Topic / Problem Statement\n{topic.strip()}\n\n"
        f"## Gemini's Independent Position (Round {round_num})\n{gemini_position.strip()}\n"
        f"{questions_block}"
        f"{evidence_block}"
        f"{disagreement_block}\n"
        f"## Protocol Instructions\n{round_instructions}\n"
    )


def save_council_record(
    events_root: Path,
    council_id: str,
    round_num: int,
    backend: str,
    topic: str,
    gemini_position: str,
    peer_response: Dict[str, Any],
) -> Path:
    """Persist each council round atomically under <events_root>/council/<council_id>/."""
    out_dir = events_root / "council" / sanitize_segment(council_id)
    out_path = out_dir / f"round_{int(round_num):02d}.json"
    record = {
        "council_id": council_id,
        "round": int(round_num),
        "backend": backend,
        "recorded_at": utc_iso(),
        "topic": topic,
        "gemini_position": gemini_position,
        "peer_status": peer_response.get("status"),
        "peer_session_id": peer_response.get("session_id") or peer_response.get("thread_id"),
        "peer_turn_id": peer_response.get("turn_id"),
        "peer_full_output_path": peer_response.get("full_output_path"),
        "peer_message_preview": peer_response.get("agent_message"),
    }
    atomic_write(out_path, json_bytes(record))
    return out_path


def new_council_id() -> str:
    return f"council-{uuid.uuid4().hex[:10]}"
