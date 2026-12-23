"""Step 4 meeting Step 5: what the graph is allowed to do to an authority decision.

One property dominates this file. The graph is an input derived from the cluster, and the cluster is
influenced by whatever is running in it, so the graph is allowed to make the system MORE cautious and
never less. Every test here is either "the graph tightened it" or "the graph could not loosen it".
"""

from __future__ import annotations

import json

import pytest
from cluster_fixtures import BrokenTopology, FakeTopology, crowded_cluster
from fakes import FakeKubectl, SpyRunbook

from contracts import AutonomyTier, BlastRadiusClass, Decision, ExecutionOutcome
from policy import Executor, PolicyConfig, PreApprovedGate
from policy import engine
from runbooks import build_registry
from topology import BlastAssessment, Kind, assess, build_graph, ref

PVC_DEMO = ref(Kind.PVC, "pvc-pressure-demo", "demo")
SC_STANDARD = ref(Kind.STORAGECLASS, "standard")


def decision(**over) -> Decision:
    base = dict(
        incident_id="inc-step4",
        root_cause="PVC demo/pvc-pressure-demo is out of space",
        confidence=0.90,
        blast_radius_class=BlastRadiusClass.LOW,
        citations=("find-001",),
        proposed_runbook_id="rb-expand-pvc",
        runbook_params={"pvc": "demo/pvc-pressure-demo", "add_gi": 2},
        autonomy_tier=AutonomyTier.AUTO_EXECUTE,
    )
    base.update(over)
    return Decision(**base)


def low(reason="contained"):
    return BlastAssessment(target=PVC_DEMO, klass=BlastRadiusClass.LOW, reasons=(reason,))


def high(reason="reaches monitoring"):
    return BlastAssessment(target=PVC_DEMO, klass=BlastRadiusClass.HIGH, reasons=(reason,))


# ------------------------------------------------- the graph can take autonomy away


def test_graph_high_removes_auto_execute_from_an_otherwise_eligible_action():
    """A reversible, LOW, confident action with the master switch ON: the only thing left that can
    stop it is the graph. It does."""
    runbook = SpyRunbook(blast_radius_class=BlastRadiusClass.LOW, reversible_after_commit=True)
    config = PolicyConfig(allow_auto_execute=True)

    without = engine.resolve(decision(), runbook, config)
    assert without.tier is AutonomyTier.AUTO_EXECUTE

    with_graph = engine.resolve(decision(), runbook, config, high("3 workloads depend on it"))
    assert with_graph.tier is AutonomyTier.PROPOSE_APPROVE
    assert with_graph.blast_radius_class is BlastRadiusClass.HIGH
    assert with_graph.graph_escalated
    assert "RAISED blast radius low -> high" in " ".join(with_graph.reasons)


def test_graph_escalation_plus_low_confidence_lands_on_diagnose_only():
    runbook = SpyRunbook(blast_radius_class=BlastRadiusClass.LOW, reversible_after_commit=True)
    verdict = engine.resolve(
        decision(confidence=0.40, autonomy_tier=AutonomyTier.PROPOSE_APPROVE),
        runbook,
        PolicyConfig(allow_auto_execute=True),
        high(),
    )
    assert verdict.tier is AutonomyTier.DIAGNOSE_ONLY
    assert verdict.table_tier is AutonomyTier.DIAGNOSE_ONLY


def test_unreadable_cluster_tightens_rather_than_passes_through():
    runbook = SpyRunbook(blast_radius_class=BlastRadiusClass.LOW, reversible_after_commit=True)
    verdict = engine.resolve(
        decision(),
        runbook,
        PolicyConfig(allow_auto_execute=True),
        BlastAssessment.unavailable(PVC_DEMO, "kubectl get nodes failed"),
    )
    assert verdict.tier is AutonomyTier.PROPOSE_APPROVE
    assert "topology unavailable" in " ".join(verdict.reasons)


# ------------------------------------------------- the graph can never grant it


def test_graph_low_cannot_lower_a_runbook_declared_high():
    runbook = SpyRunbook(blast_radius_class=BlastRadiusClass.HIGH, reversible_after_commit=True)
    verdict = engine.resolve(decision(), runbook, PolicyConfig(allow_auto_execute=True), low())
    assert verdict.blast_radius_class is BlastRadiusClass.HIGH
    assert verdict.tier is AutonomyTier.PROPOSE_APPROVE
    assert "may only raise a blast radius" in " ".join(verdict.reasons)
    assert not verdict.graph_escalated


def test_graph_low_cannot_rescue_an_irreversible_action():
    """Override 2 is untouched by Step 4: rb-expand-pvc still cannot auto-execute."""
    runbook = SpyRunbook(blast_radius_class=BlastRadiusClass.LOW, reversible_after_commit=False)
    verdict = engine.resolve(decision(), runbook, PolicyConfig(allow_auto_execute=True), low())
    assert verdict.tier is AutonomyTier.PROPOSE_APPROVE
    assert "not reversible after commit" in " ".join(verdict.reasons)


def test_graph_low_cannot_ground_an_uncited_decision():
    """A graph verdict is not evidence. Grounding is enforced twice, and Step 4 bypasses neither.

    Note which Decision this has to use: `contracts.Decision` will not even construct with a
    root_cause and no citations, so the only reachable ungrounded shape is the empty one. The
    engine's grounding gate is the second line, for exactly that case.
    """
    runbook = SpyRunbook(blast_radius_class=BlastRadiusClass.LOW, reversible_after_commit=True)
    with pytest.raises(ValueError, match="citation|cite"):
        decision(citations=())  # the type refuses it outright

    verdict = engine.resolve(
        decision(root_cause="", citations=()), runbook, PolicyConfig(allow_auto_execute=True), low()
    )
    assert verdict.tier is AutonomyTier.DIAGNOSE_ONLY
    assert "ungrounded" in " ".join(verdict.reasons)


def test_agreement_is_recorded_not_merely_assumed():
    runbook = SpyRunbook(blast_radius_class=BlastRadiusClass.LOW, reversible_after_commit=True)
    verdict = engine.resolve(decision(), runbook, PolicyConfig(allow_auto_execute=True), low())
    assert verdict.tier is AutonomyTier.AUTO_EXECUTE
    assert verdict.computed_blast_class is BlastRadiusClass.LOW
    assert verdict.declared_blast_class is BlastRadiusClass.LOW
    assert "topology graph agrees" in " ".join(verdict.reasons)


def test_omitting_the_assessment_preserves_step_5_behaviour_exactly():
    runbook = SpyRunbook(blast_radius_class=BlastRadiusClass.LOW, reversible_after_commit=True)
    verdict = engine.resolve(decision(), runbook, PolicyConfig(allow_auto_execute=True))
    assert verdict.tier is AutonomyTier.AUTO_EXECUTE
    assert verdict.computed_blast_class is None
    assert not any("topology" in r for r in verdict.reasons)


def test_render_shows_both_classes_when_they_differ():
    runbook = SpyRunbook(blast_radius_class=BlastRadiusClass.LOW, reversible_after_commit=True)
    text = engine.resolve(decision(), runbook, PolicyConfig(), high()).render()
    assert "blast radius high, computed high" in text


# ------------------------------------------------- the executor end to end


def executor_with(topology, tmp_path=None, **kw):
    return Executor(
        registry=build_registry(FakeKubectl()),
        gate=PreApprovedGate("tester"),
        policy=PolicyConfig(),
        topology=topology,
        audit_path=(tmp_path / "audit.jsonl") if tmp_path else None,
        **kw,
    )


def test_executor_records_a_blast_radius_step():
    record = executor_with(FakeTopology()).execute(decision(), plan_only=True)
    steps = {s.name: s for s in record.steps}
    assert "blast-radius" in steps
    assert steps["blast-radius"].ok
    assert "contained" in steps["blast-radius"].detail


def test_executor_without_a_topology_reader_adds_no_step():
    """Step 4 is additive: the Step-5 executor still works unchanged with no reader."""
    record = executor_with(None).execute(decision(), plan_only=True)
    assert "blast-radius" not in {s.name for s in record.steps}


def test_executor_escalates_when_the_graph_finds_more_mounters():
    """The crowded cluster: three Deployments on the claim rb-expand-pvc calls LOW."""
    record = executor_with(FakeTopology(crowded_cluster())).execute(decision(), plan_only=True)
    joined = " ".join(s.detail for s in record.steps)
    assert "blast-radius" in {s.name for s in record.steps}
    assert "high" in joined
    assert "3 workloads depend on it" in joined


def test_unreadable_cluster_marks_the_step_failed_but_still_assesses():
    record = executor_with(BrokenTopology()).execute(decision(), plan_only=True)
    step = next(s for s in record.steps if s.name == "blast-radius")
    assert step.ok is False
    assert "topology unavailable" in step.detail


def test_a_runbook_that_will_not_name_its_target_is_treated_as_high():
    spy = SpyRunbook(blast_radius_class=BlastRadiusClass.LOW, reversible_after_commit=True)
    assert not hasattr(spy, "target_ref")
    executor = Executor(
        registry={"rb-spy": spy},
        gate=PreApprovedGate("tester"),
        policy=PolicyConfig(allow_auto_execute=True),
        topology=FakeTopology(),
    )
    record = executor.execute(
        decision(proposed_runbook_id="rb-spy", runbook_params={}), plan_only=True
    )
    step = next(s for s in record.steps if s.name == "blast-radius")
    assert step.ok is False
    assert "does not declare target_ref" in step.detail
    assert record.effective_tier is AutonomyTier.PROPOSE_APPROVE


def test_rb_noop_targets_nothing_and_stays_low():
    record = executor_with(FakeTopology()).execute(
        decision(proposed_runbook_id="rb-noop", runbook_params={}), plan_only=True
    )
    step = next(s for s in record.steps if s.name == "blast-radius")
    assert step.ok
    assert "acts on no cluster object" in step.detail


def test_the_audit_record_carries_the_graph_verdict(tmp_path):
    executor_with(FakeTopology(crowded_cluster()), tmp_path).execute(decision(), plan_only=True)
    written = json.loads((tmp_path / "audit.jsonl").read_text(encoding="utf-8").strip())
    blob = json.dumps(written)
    assert "blast-radius" in blob
    assert "3 workloads depend on it" in blob


def test_params_are_validated_before_the_graph_is_touched():
    """Order matters: a bad param must be refused without a cluster read."""
    reader = FakeTopology()
    executor = executor_with(reader)
    record = executor.execute(
        decision(runbook_params={"pvc": "kube-system/etcd-data"}), plan_only=True
    )
    assert record.outcome is ExecutionOutcome.REJECTED
    assert reader.calls == []


# ------------------------------------------------- the real runbook's own target


def test_expand_pvc_names_the_claim_it_would_touch():
    runbook = build_registry(FakeKubectl())["rb-expand-pvc"]
    target = runbook.target_ref({"namespace": "demo", "pvc": "pvc-pressure-demo", "add_gi": 2.0})
    assert target == PVC_DEMO
    assert assess(build_graph(FakeTopology()), target).klass is BlastRadiusClass.LOW


@pytest.mark.parametrize("target,expected", [(PVC_DEMO, "low"), (SC_STANDARD, "high")])
def test_the_two_headline_cases(target, expected):
    assert assess(build_graph(FakeTopology()), target).klass.value == expected
