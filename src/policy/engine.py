"""The policy engine — BUILD_PLAN §4's table, as a pure function.

                  | Low blast radius          | High blast radius
  ----------------|---------------------------|---------------------------
  High confidence | auto-execute, notify      | propose -> human approves
  Low confidence  | propose -> human approves | diagnose only, page a human

On top of the table sit four overrides, and they are where the real safety lives. Each one exists
because of a specific way the table alone could be talked out of:

1. **The runbook's blast radius wins, not the model's claim.** `Decision.blast_radius_class` is the
   model's opinion; `Runbook.blast_radius_class` is a reviewed property of the code that will run.
   Trusting the model's field would let a crafted log line claim "low" to buy auto-execute on a
   dangerous action. We read the runbook and record the disagreement.

2. **Irreversible actions never auto-execute.** Reversibility is not blast radius: expanding a PVC is
   contained and lossless, and still cannot be undone (ADR-0004). A missing
   `reversible_after_commit` attribute reads as False — undeclared means irreversible.

3. **The model may lower its own authority, never raise it.** The effective tier is
   `min(policy_allows, model_requested)` on the authority ladder. A Decision asking for
   `auto_execute` gets whatever policy permits; a Decision asking for `diagnose_only` is honoured
   even when policy would have allowed more. Caution is always obeyed; ambition never is.

4. **Auto-execute is off until it is earned.** `allow_auto_execute` defaults False for all of Phase 1.
   The eval harness (Step 7) is what earns it; until that exists, there is no track record to earn it
   with, so the switch stays off and everything routes to a human.

5. **The topology graph may raise a blast radius, never lower one** (Step 4, ADR-0005). A runbook's
   declared class is a statement about the day it was written; the graph recomputes what actually
   depends on the target now. Applied as `max(declared, computed)`, so the worst a stale or
   half-built graph can do is fail to tighten -- it can never talk the engine into acting more
   freely. An unreadable cluster arrives here as HIGH, not as silence.

Pure and side-effect free on purpose: the policy decision is the most testable thing in the system,
and `tests/test_policy_engine.py` walks every cell and every override.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from contracts import AutonomyTier, BlastRadiusClass, Decision

if TYPE_CHECKING:  # typed, but `policy` must stay importable without the graph stack
    from topology import BlastAssessment

# The authority ladder. Higher means the machine may do more on its own.
_RANK: dict[AutonomyTier, int] = {
    AutonomyTier.DIAGNOSE_ONLY: 0,
    AutonomyTier.PROPOSE_APPROVE: 1,
    AutonomyTier.AUTO_EXECUTE: 2,
}


@dataclass(frozen=True, slots=True)
class PolicyConfig:
    """Tunables. Defaults are the Phase-1 posture: nothing acts without a human."""

    high_confidence: float = 0.80
    """At or above this, the model counts as 'high confidence' in the §4 table."""

    allow_auto_execute: bool = False
    """The master switch for tier AUTO_EXECUTE. False for all of Phase 1 (see override 4)."""

    @classmethod
    def from_env(cls) -> PolicyConfig:
        """Read the posture from the environment; both knobs stay conservative unless set.

        `SRE_ALLOW_AUTO_EXECUTE=1` is deliberately the only way to turn autonomy on, and it is not
        set anywhere in the repo — a human has to type it.
        """
        raw = os.getenv("SRE_ALLOW_AUTO_EXECUTE", "").strip().lower()
        return cls(
            high_confidence=float(os.getenv("SRE_HIGH_CONFIDENCE", "0.80")),
            allow_auto_execute=raw in {"1", "true", "yes", "on"},
        )


@dataclass(frozen=True, slots=True)
class PolicyVerdict:
    """What the authority layer decided, and every reason it weighed, for the audit record."""

    tier: AutonomyTier
    """The EFFECTIVE tier. This, not the Decision's field, is what the executor obeys."""

    requested_tier: AutonomyTier
    blast_radius_class: BlastRadiusClass
    """The EFFECTIVE class: the runbook's declaration, raised if the graph found more
    (overrides 1 and 5). This, not the Decision's field, is what the table was evaluated on."""

    table_tier: AutonomyTier
    """What the bare §4 table said, before the overrides. Kept so the gap is visible."""

    reasons: tuple[str, ...] = field(default_factory=tuple)

    declared_blast_class: BlastRadiusClass | None = None
    """What the runbook declared about itself, before the graph was consulted."""

    computed_blast_class: BlastRadiusClass | None = None
    """What the topology graph computed, or None if no assessment was supplied."""

    @property
    def graph_escalated(self) -> bool:
        """True when the graph is the reason this needs more human involvement."""
        return (
            self.declared_blast_class is BlastRadiusClass.LOW
            and self.blast_radius_class is BlastRadiusClass.HIGH
        )

    @property
    def may_act(self) -> bool:
        return self.tier in (AutonomyTier.AUTO_EXECUTE, AutonomyTier.PROPOSE_APPROVE)

    @property
    def needs_approval(self) -> bool:
        return self.tier is AutonomyTier.PROPOSE_APPROVE

    def render(self) -> str:
        lines = [
            f"POLICY: {self.tier.value}  "
            f"(table said {self.table_tier.value}; model asked for {self.requested_tier.value}; "
            f"blast radius {self.blast_radius_class.value}"
            + (
                f", computed {self.computed_blast_class.value}"
                if self.computed_blast_class is not None
                else ""
            )
            + ")"
        ]
        lines += [f"  - {r}" for r in self.reasons]
        return "\n".join(lines)


def resolve(
    decision: Decision,
    runbook: Any,
    config: PolicyConfig | None = None,
    assessment: "BlastAssessment | None" = None,
) -> PolicyVerdict:
    """Resolve the §4 table plus overrides into one effective autonomy tier.

    `runbook` is the resolved, allow-listed runbook — the executor has already confirmed it exists,
    so this function can trust its declared properties (and only its declared properties).

    `assessment` is the optional computed blast radius from `topology` (Step 4). Omitting it
    leaves the engine exactly as it behaved in Step 5; supplying one can only tighten the
    outcome.
    """
    config = config or PolicyConfig()
    reasons: list[str] = []

    # --- override 1: the runbook's blast radius, not the model's claim -------------------------
    blast: BlastRadiusClass = getattr(runbook, "blast_radius_class", BlastRadiusClass.HIGH)
    declared = blast
    if blast is not decision.blast_radius_class:
        reasons.append(
            f"blast radius: using the runbook's declared {blast.value!r}, not the Decision's "
            f"claimed {decision.blast_radius_class.value!r}"
        )

    # --- override 5: the graph may RAISE the blast radius, never lower it (Step 4) -------------
    computed: BlastRadiusClass | None = None
    if assessment is not None:
        computed = assessment.klass
        detail = "; ".join(assessment.reasons) or "no reason given"
        if computed is BlastRadiusClass.HIGH and blast is BlastRadiusClass.LOW:
            blast = BlastRadiusClass.HIGH
            reasons.append(f"topology graph RAISED blast radius low -> high: {detail}")
        elif computed is BlastRadiusClass.LOW and blast is BlastRadiusClass.HIGH:
            reasons.append(
                "topology graph computed 'low' but the runbook declares 'high': keeping "
                "'high' (the graph may only raise a blast radius, never lower one)"
            )
        else:
            reasons.append(f"topology graph agrees blast radius is {computed.value}: {detail}")

    # --- grounding gate: an ungrounded decision authorizes nothing -----------------------------
    if not decision.citations or not decision.root_cause.strip():
        reasons.append(
            "ungrounded: no cited Findings (or no root cause); diagnose only, page a human"
        )
        return PolicyVerdict(
            tier=AutonomyTier.DIAGNOSE_ONLY,
            requested_tier=decision.autonomy_tier,
            blast_radius_class=blast,
            table_tier=AutonomyTier.DIAGNOSE_ONLY,
            reasons=tuple(reasons),
            declared_blast_class=declared,
            computed_blast_class=computed,
        )

    # --- the §4 table ---------------------------------------------------------------------------
    confident = decision.confidence >= config.high_confidence
    low_blast = blast is BlastRadiusClass.LOW
    if confident and low_blast:
        table_tier = AutonomyTier.AUTO_EXECUTE
    elif confident or low_blast:
        table_tier = AutonomyTier.PROPOSE_APPROVE
    else:
        table_tier = AutonomyTier.DIAGNOSE_ONLY
    reasons.append(
        f"policy table (BUILD_PLAN 4): confidence {decision.confidence:.2f} "
        f"({'>=' if confident else '<'} {config.high_confidence:.2f}) x blast {blast.value} "
        f"-> {table_tier.value}"
    )

    allowed = table_tier

    # --- override 2: irreversible actions never auto-execute -----------------------------------
    reversible = bool(getattr(runbook, "reversible_after_commit", False))
    if allowed is AutonomyTier.AUTO_EXECUTE and not reversible:
        allowed = AutonomyTier.PROPOSE_APPROVE
        reasons.append(
            f"runbook {getattr(runbook, 'id', '?')!r} is not reversible after commit: "
            "a human approves it however confident the model is (ADR-0004)"
        )

    # --- override 4: autonomy is earned, not assumed -------------------------------------------
    if allowed is AutonomyTier.AUTO_EXECUTE and not config.allow_auto_execute:
        allowed = AutonomyTier.PROPOSE_APPROVE
        reasons.append(
            "auto-execute is disabled (SRE_ALLOW_AUTO_EXECUTE unset): no eval track record yet "
            "(Step 7); routing to approval"
        )

    # --- override 3: the model may lower its authority, never raise it -------------------------
    requested = decision.autonomy_tier
    tier = allowed
    if _RANK[requested] < _RANK[allowed]:
        tier = requested
        reasons.append(
            f"model asked for the weaker {requested.value!r} than policy's {allowed.value!r}; "
            "honouring the model's caution"
        )
    elif _RANK[requested] > _RANK[allowed]:
        reasons.append(
            f"model asked for {requested.value!r}; policy allows only {allowed.value!r}: "
            "a Decision cannot raise its own authority"
        )

    return PolicyVerdict(
        tier=tier,
        requested_tier=requested,
        blast_radius_class=blast,
        table_tier=table_tier,
        reasons=tuple(reasons),
        declared_blast_class=declared,
        computed_blast_class=computed,
    )
