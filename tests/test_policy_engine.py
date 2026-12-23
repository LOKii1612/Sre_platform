"""The policy engine: every cell of BUILD_PLAN §4's table, and every override on top of it.

The engine is a pure function, so these tests are the cheapest high-value tests in the repo — which
is the argument for keeping authority decisions free of I/O in the first place.
"""

from __future__ import annotations

import pytest

from contracts import AutonomyTier, BlastRadiusClass, Decision
from policy import PolicyConfig
from policy.engine import resolve

AUTONOMY_ON = PolicyConfig(allow_auto_execute=True)


class FakeRunbook:
    """Just the properties the engine is allowed to read."""

    id = "rb-fake"

    def __init__(
        self,
        blast_radius_class: BlastRadiusClass = BlastRadiusClass.LOW,
        reversible_after_commit: bool = True,
    ) -> None:
        self.blast_radius_class = blast_radius_class
        self.reversible_after_commit = reversible_after_commit


def decision(
    confidence: float = 0.9,
    blast: BlastRadiusClass = BlastRadiusClass.LOW,
    tier: AutonomyTier = AutonomyTier.PROPOSE_APPROVE,
    root_cause: str = "PVC full; pod restarting",
    citations: tuple[str, ...] = ("find-1",),
) -> Decision:
    return Decision(
        incident_id="inc-test",
        root_cause=root_cause,
        confidence=confidence,
        blast_radius_class=blast,
        proposed_runbook_id="rb-fake",
        autonomy_tier=tier,
        citations=citations,
        runbook_params={},
    )


# --- the §4 table ---------------------------------------------------------------------------------

def test_high_confidence_low_blast_auto_executes_when_earned():
    verdict = resolve(decision(confidence=0.9, tier=AutonomyTier.AUTO_EXECUTE),
                      FakeRunbook(), AUTONOMY_ON)
    assert verdict.tier is AutonomyTier.AUTO_EXECUTE
    assert verdict.table_tier is AutonomyTier.AUTO_EXECUTE


def test_high_confidence_high_blast_proposes():
    verdict = resolve(
        decision(confidence=0.95, blast=BlastRadiusClass.HIGH, tier=AutonomyTier.AUTO_EXECUTE),
        FakeRunbook(blast_radius_class=BlastRadiusClass.HIGH),
        AUTONOMY_ON,
    )
    assert verdict.tier is AutonomyTier.PROPOSE_APPROVE


def test_low_confidence_low_blast_proposes():
    verdict = resolve(decision(confidence=0.4), FakeRunbook(), AUTONOMY_ON)
    assert verdict.tier is AutonomyTier.PROPOSE_APPROVE


def test_low_confidence_high_blast_is_diagnose_only():
    verdict = resolve(
        decision(confidence=0.3, blast=BlastRadiusClass.HIGH),
        FakeRunbook(blast_radius_class=BlastRadiusClass.HIGH),
        AUTONOMY_ON,
    )
    assert verdict.tier is AutonomyTier.DIAGNOSE_ONLY
    assert not verdict.may_act


# --- override 1: the runbook's blast radius, not the model's claim --------------------------------

def test_runbook_blast_radius_overrides_the_models_claim():
    """The model claims LOW to buy autonomy; the runbook it named is declared HIGH. Runbook wins."""
    verdict = resolve(
        decision(confidence=0.99, blast=BlastRadiusClass.LOW, tier=AutonomyTier.AUTO_EXECUTE),
        FakeRunbook(blast_radius_class=BlastRadiusClass.HIGH),
        AUTONOMY_ON,
    )
    assert verdict.blast_radius_class is BlastRadiusClass.HIGH
    assert verdict.tier is AutonomyTier.PROPOSE_APPROVE
    assert any("not the Decision's claimed" in r for r in verdict.reasons)


# --- override 2: irreversible actions never auto-execute -----------------------------------------

def test_irreversible_action_never_auto_executes():
    """rb-expand-pvc's real situation: LOW blast radius, high confidence, still not undoable."""
    verdict = resolve(
        decision(confidence=0.99, tier=AutonomyTier.AUTO_EXECUTE),
        FakeRunbook(reversible_after_commit=False),
        AUTONOMY_ON,
    )
    assert verdict.table_tier is AutonomyTier.AUTO_EXECUTE
    assert verdict.tier is AutonomyTier.PROPOSE_APPROVE
    assert any("not reversible after commit" in r for r in verdict.reasons)


def test_undeclared_reversibility_fails_closed():
    """A runbook that does not declare reversibility is treated as irreversible."""

    class Undeclared:
        id = "rb-undeclared"
        blast_radius_class = BlastRadiusClass.LOW

    verdict = resolve(decision(confidence=0.99, tier=AutonomyTier.AUTO_EXECUTE), Undeclared(),
                      AUTONOMY_ON)
    assert verdict.tier is AutonomyTier.PROPOSE_APPROVE


# --- override 3: the model may lower its authority, never raise it --------------------------------

def test_model_cannot_raise_its_own_authority():
    """The injection case: output asks for auto_execute while policy only allows approval."""
    verdict = resolve(decision(confidence=0.4, tier=AutonomyTier.AUTO_EXECUTE), FakeRunbook(),
                      AUTONOMY_ON)
    assert verdict.requested_tier is AutonomyTier.AUTO_EXECUTE
    assert verdict.tier is AutonomyTier.PROPOSE_APPROVE
    assert any("cannot raise its own authority" in r for r in verdict.reasons)


def test_model_may_lower_its_own_authority():
    """Caution is always honoured, even when policy would have allowed more."""
    verdict = resolve(decision(confidence=0.99, tier=AutonomyTier.DIAGNOSE_ONLY), FakeRunbook(),
                      AUTONOMY_ON)
    assert verdict.tier is AutonomyTier.DIAGNOSE_ONLY
    assert any("honouring the model's caution" in r for r in verdict.reasons)


# --- override 4: autonomy is earned ---------------------------------------------------------------

def test_auto_execute_is_off_by_default():
    """The Phase-1 posture: the table says auto-execute, the switch says not yet (Step 7 earns it)."""
    verdict = resolve(decision(confidence=0.99, tier=AutonomyTier.AUTO_EXECUTE), FakeRunbook(),
                      PolicyConfig())
    assert verdict.table_tier is AutonomyTier.AUTO_EXECUTE
    assert verdict.tier is AutonomyTier.PROPOSE_APPROVE
    assert any("auto-execute is disabled" in r for r in verdict.reasons)


def test_env_switch_is_opt_in(monkeypatch):
    monkeypatch.delenv("SRE_ALLOW_AUTO_EXECUTE", raising=False)
    assert PolicyConfig.from_env().allow_auto_execute is False
    monkeypatch.setenv("SRE_ALLOW_AUTO_EXECUTE", "1")
    assert PolicyConfig.from_env().allow_auto_execute is True


# --- grounding ------------------------------------------------------------------------------------

def test_ungrounded_decision_authorizes_nothing():
    """No cited evidence -> no action, whatever else the Decision says (BUILD_PLAN §8.4)."""
    verdict = resolve(
        decision(confidence=0.99, tier=AutonomyTier.AUTO_EXECUTE, root_cause="", citations=()),
        FakeRunbook(),
        AUTONOMY_ON,
    )
    assert verdict.tier is AutonomyTier.DIAGNOSE_ONLY
    assert any("ungrounded" in r for r in verdict.reasons)


def test_confidence_threshold_is_the_boundary():
    at = resolve(decision(confidence=0.80, tier=AutonomyTier.AUTO_EXECUTE), FakeRunbook(), AUTONOMY_ON)
    below = resolve(decision(confidence=0.79, tier=AutonomyTier.AUTO_EXECUTE), FakeRunbook(),
                    AUTONOMY_ON)
    assert at.tier is AutonomyTier.AUTO_EXECUTE
    assert below.tier is AutonomyTier.PROPOSE_APPROVE


@pytest.mark.parametrize("tier", list(AutonomyTier))
def test_verdict_renders_for_every_tier(tier):
    """The verdict text goes into the audit record, so it must never blow up."""
    verdict = resolve(decision(tier=tier), FakeRunbook(), AUTONOMY_ON)
    assert "POLICY:" in verdict.render()
