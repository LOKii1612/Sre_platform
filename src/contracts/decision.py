"""Decision (a.k.a. Diagnosis) — the injection→RCE boundary (agent → executor).

This is the single most important type in the system. The LLM agent reasons over
Findings and emits a Decision. A Decision names *which* allow-listed runbook to
run and with *what* parameters — it NEVER carries a shell/kubectl command, a
script, or any other actuator the executor would run verbatim. The executor
looks the runbook up by id in its own allow-list; the Decision cannot smuggle
code across the boundary.

Two enforcement layers, per CLAUDE.md ("enforce it in the type and in review"):
  1. Structural: no command-like field is defined here, and `FORBIDDEN_FIELDS`
     documents the deny-list that `tests/test_contracts_boundary.py` checks.
  2. Review: the boundary-reviewer agent + the guard hook re-check any change.

Step 0: empty type — fields and light invariants only. The policy/approval
engine (BUILD_PLAN §4) and executor (§7) come in Step 5.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .enums import AutonomyTier, BlastRadiusClass

# Field names that must NEVER appear on a Decision. The whole point of the design
# is that the model selects a runbook id; it does not hand the executor code to
# run. The boundary test asserts none of these (as substrings) are Decision fields.
FORBIDDEN_FIELDS: frozenset[str] = frozenset(
    {"command", "cmd", "shell", "kubectl", "exec", "script", "actuator", "run", "code"}
)


@dataclass(frozen=True, slots=True)
class Decision:
    """The agent's output. Immutable once emitted.

    Fields (BUILD_PLAN §7 — note: no command field):
        incident_id:         groups Decisions/Findings for one incident.
        root_cause:          natural-language root cause (must be grounded).
        confidence:          0.0–1.0.
        blast_radius_class:  BlastRadiusClass of the proposed action.
        citations:           Finding.id values that ground root_cause.
        proposed_runbook_id: id the executor resolves against its allow-list.
        runbook_params:      parameters for that runbook (validated later against
                             the runbook's params_schema, NOT executed as code).
        autonomy_tier:       AutonomyTier the policy engine will honor.
    """

    incident_id: str
    root_cause: str
    confidence: float
    blast_radius_class: BlastRadiusClass
    proposed_runbook_id: str
    autonomy_tier: AutonomyTier
    citations: tuple[str, ...] = field(default_factory=tuple)
    runbook_params: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not 0.0 <= self.confidence <= 1.0:
            raise ValueError(f"confidence must be in [0,1], got {self.confidence}")
        # Grounding over fluency (BUILD_PLAN §8.4): a claimed root cause with no
        # cited Finding is a hallucination. No cited evidence → no root cause.
        if self.root_cause and not self.citations:
            raise ValueError("root_cause asserted without citations[] — not grounded")
