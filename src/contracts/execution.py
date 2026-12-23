"""ExecutionRecord — the audit trail (executor → human, log, and later OTel).

Every attempt to act produces exactly one of these, whether or not anything ran. It is the answer to
"what did the machine do, on whose authority, and did it work?" — the artifact an on-call engineer or
an auditor reads after the fact.

Boundary note (BUILD_PLAN §3): this record describes *effects*, never commands. Steps carry a name and
a human-readable detail ("expanded demo/pvc-pressure-demo 128Mi -> 2176Mi"), not a command string. A
record that stored the literal command it ran would hand a future careless change something to feed
back into a shell — and would put the actuator back inside a data type, which is the thing the design
exists to prevent. `tests/test_contracts_boundary.py` enforces this on field names.

Step 5: written together with the policy engine + executor (BUILD_PLAN 6.5, §7 executor rule).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from .enums import AutonomyTier


class ExecutionOutcome(str, Enum):
    """Terminal state of one execution attempt.

    Ordered roughly by how far the attempt got through the §7 executor rule.
    """

    # --- never reached a runbook -------------------------------------------------
    REJECTED = "rejected"
    """Decision refused at the boundary: runbook not allow-listed, or params failed the schema."""

    DIAGNOSE_ONLY = "diagnose_only"
    """Policy declined to act at all (low confidence / high blast radius / ungrounded). Page a human."""

    PLANNED = "planned"
    """Plan-only run: validated and policy-resolved, deliberately stopped before the approval gate."""

    DENIED = "denied"
    """A human was asked and said no. The most important success case of the whole design."""

    PRECONDITIONS_FAILED = "preconditions_failed"
    """Authorized, but the runbook judged it unsafe to act right now. Nothing ran."""

    # --- the runbook ran ---------------------------------------------------------
    SUCCEEDED = "succeeded"
    """action() ran and verification() proved it worked."""

    ROLLED_BACK = "rolled_back"
    """verification() failed; rollback() returned the system to its prior state."""

    ROLLBACK_FAILED = "rollback_failed"
    """verification() failed AND rollback() failed. Hard escalation."""

    NOT_REVERSIBLE = "not_reversible"
    """verification() failed and the action cannot be undone (see ADR-0004). Hard escalation."""

    ERROR = "error"
    """The runbook or executor raised. Treated as unresolved; escalate."""


TERMINAL_ESCALATIONS: frozenset[ExecutionOutcome] = frozenset(
    {
        ExecutionOutcome.ROLLBACK_FAILED,
        ExecutionOutcome.NOT_REVERSIBLE,
        ExecutionOutcome.ERROR,
    }
)
"""Outcomes that must wake a human, because the cluster may be in an unintended state."""


@dataclass(frozen=True, slots=True)
class ExecutionStep:
    """One hop of the §7 executor rule, recorded as it happened."""

    name: str
    ok: bool
    detail: str = ""
    at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __str__(self) -> str:
        return f"[{'ok ' if self.ok else 'FAIL'}] {self.name}" + (f" - {self.detail}" if self.detail else "")


@dataclass(frozen=True, slots=True)
class ExecutionRecord:
    """Immutable audit record of one execution attempt.

    Fields:
        incident_id:     ties this back to the Findings and the Decision.
        runbook_id:      what the Decision asked for (recorded even when refused).
        outcome:         ExecutionOutcome.
        effective_tier:  the tier POLICY resolved — not necessarily what the model asked for. The
                         model can lower its own authority, never raise it (ADR-0004).
        requested_tier:  what the Decision asked for, kept so the gap is auditable.
        resolved_params: params after schema validation/normalization (canonical names), or {} if the
                         Decision never got that far.
        citations:       the Finding ids that grounded the Decision (grounding is auditable too).
        approver:        who approved, if a human did. None when no approval was sought or needed.
        steps:           the ordered trail.
        reason:          one line saying why this record ended where it did.
    """

    incident_id: str
    runbook_id: str
    outcome: ExecutionOutcome
    effective_tier: AutonomyTier
    requested_tier: AutonomyTier
    resolved_params: dict[str, Any] = field(default_factory=dict)
    citations: tuple[str, ...] = field(default_factory=tuple)
    approver: str | None = None
    steps: tuple[ExecutionStep, ...] = field(default_factory=tuple)
    reason: str = ""

    @property
    def acted(self) -> bool:
        """True iff the runbook's action() actually touched the cluster."""
        return any(s.name == "action" for s in self.steps)

    @property
    def needs_human(self) -> bool:
        return self.outcome in TERMINAL_ESCALATIONS

    def render(self) -> str:
        """Human-readable audit block (what the CLI prints, what the log stores)."""
        lines = [
            f"EXECUTION {self.outcome.value.upper()}  incident={self.incident_id} runbook={self.runbook_id}",
            f"  tier: requested={self.requested_tier.value} effective={self.effective_tier.value}"
            + (f"  approver={self.approver}" if self.approver else ""),
        ]
        if self.resolved_params:
            lines.append(f"  params: {self.resolved_params}")
        if self.citations:
            lines.append(f"  grounded by: {list(self.citations)}")
        lines += [f"  {s}" for s in self.steps]
        if self.reason:
            lines.append(f"  reason: {self.reason}")
        if self.needs_human:
            lines.append("  *** ESCALATE: cluster may be in an unintended state ***")
        return "\n".join(lines)
