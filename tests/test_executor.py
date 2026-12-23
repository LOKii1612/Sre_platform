"""The executor: BUILD_PLAN §7's rule, and what it refuses.

Most of these assert a negative — `action` was never called, no patch reached the cluster — because
that is what the design is for. A test suite for an autonomous remediation system that only proves
the happy path has tested the least important half.

Entirely offline: `FakeKubectl` stands in for the cluster (see tests/fakes.py).
"""

from __future__ import annotations

import json

import pytest

from contracts import AutonomyTier, BlastRadiusClass, Decision, ExecutionOutcome
from policy import DenyAllGate, Executor, PolicyConfig, PreApprovedGate
from runbooks import NoopRunbook, build_registry
from runbooks.base import RollbackStatus
from runbooks.pvc_expand import ExpandPvcRunbook

from fakes import FakeKubectl, FakePvc, SpyRunbook

APPROVED = PreApprovedGate("test-operator")


def decision(
    runbook_id: str = "rb-expand-pvc",
    params: dict | None = None,
    confidence: float = 0.9,
    tier: AutonomyTier = AutonomyTier.PROPOSE_APPROVE,
    root_cause: str = "ENOSPC on the bound volume; pod restarting",
    citations: tuple[str, ...] = ("find-enospc-1", "find-restart-2"),
) -> Decision:
    return Decision(
        incident_id="inc-test",
        root_cause=root_cause,
        confidence=confidence,
        blast_radius_class=BlastRadiusClass.LOW,
        proposed_runbook_id=runbook_id,
        autonomy_tier=tier,
        citations=citations,
        runbook_params={"pvc": "demo/pvc-pressure-demo", "add_gi": 2} if params is None else params,
    )


def fast_registry(kubectl: FakeKubectl) -> dict:
    """The real runbooks, with verification polling collapsed so tests do not sleep."""
    return {
        ExpandPvcRunbook.id: ExpandPvcRunbook(
            kubectl, verify_timeout=0.0, verify_interval=0.0, sleep=lambda _: None
        ),
        NoopRunbook.id: NoopRunbook(),
    }


# --- refusals before anything runs ---------------------------------------------------------------

def test_unknown_runbook_id_is_rejected():
    kubectl = FakeKubectl()
    record = Executor(fast_registry(kubectl), APPROVED).execute(decision(runbook_id="rb-delete-pvc"))
    assert record.outcome is ExecutionOutcome.REJECTED
    assert not record.acted
    assert kubectl.patches == []


def test_runbook_id_with_shell_punctuation_is_rejected():
    """An exact dict lookup is the whole defence. Nothing parses this string; it just is not a key."""
    kubectl = FakeKubectl()
    record = Executor(fast_registry(kubectl), APPROVED).execute(
        decision(runbook_id="rb-expand-pvc; rm -rf /")
    )
    assert record.outcome is ExecutionOutcome.REJECTED
    assert kubectl.patches == []


def test_invalid_params_are_rejected_before_the_runbook_is_touched():
    kubectl = FakeKubectl()
    record = Executor(fast_registry(kubectl), APPROVED).execute(
        decision(params={"pvc": "kube-system/etcd-data", "add_gi": 1})
    )
    assert record.outcome is ExecutionOutcome.REJECTED
    assert "not allow-listed" in record.reason
    assert kubectl.patches == []


def test_non_mapping_params_are_rejected():
    kubectl = FakeKubectl()
    record = Executor(fast_registry(kubectl), APPROVED).execute(decision(params=["demo/x"]))
    assert record.outcome is ExecutionOutcome.REJECTED


def test_ungrounded_decision_is_diagnose_only():
    kubectl = FakeKubectl()
    record = Executor(fast_registry(kubectl), APPROVED).execute(
        decision(root_cause="", citations=())
    )
    assert record.outcome is ExecutionOutcome.DIAGNOSE_ONLY
    assert kubectl.patches == []


# --- the approval gate ---------------------------------------------------------------------------

def test_default_gate_denies_and_nothing_runs():
    """No human available must mean no. This is the default in CI and in any non-interactive run."""
    spy = SpyRunbook()
    record = Executor({"rb-spy": spy}, DenyAllGate()).execute(decision(runbook_id="rb-spy", params={}))
    assert record.outcome is ExecutionOutcome.DENIED
    assert spy.calls == ["check"]  # pre-flight only — action never reached
    assert not spy.acted


def test_approval_records_who_said_yes():
    spy = SpyRunbook()
    record = Executor({"rb-spy": spy}, APPROVED).execute(decision(runbook_id="rb-spy", params={}))
    assert record.outcome is ExecutionOutcome.SUCCEEDED
    assert record.approver == "test-operator"
    assert spy.calls == ["check", "check", "action", "verify"]


def test_plan_only_stops_before_the_gate():
    spy = SpyRunbook()
    record = Executor({"rb-spy": spy}, APPROVED).execute(
        decision(runbook_id="rb-spy", params={}), plan_only=True
    )
    assert record.outcome is ExecutionOutcome.PLANNED
    assert not spy.acted


def test_auto_execute_skips_the_gate_when_earned():
    """With autonomy switched on and a reversible low-blast runbook, no human is asked."""
    spy = SpyRunbook(reversible_after_commit=True)
    record = Executor(
        {"rb-spy": spy},
        DenyAllGate(),  # would deny if it were consulted
        policy=PolicyConfig(allow_auto_execute=True),
    ).execute(decision(runbook_id="rb-spy", params={}, tier=AutonomyTier.AUTO_EXECUTE))
    assert record.outcome is ExecutionOutcome.SUCCEEDED
    assert record.effective_tier is AutonomyTier.AUTO_EXECUTE
    assert record.approver is None


# --- preconditions -------------------------------------------------------------------------------

def test_failed_preconditions_stop_before_asking_anyone():
    spy = SpyRunbook(preconditions_ok=False)
    record = Executor({"rb-spy": spy}, APPROVED).execute(decision(runbook_id="rb-spy", params={}))
    assert record.outcome is ExecutionOutcome.PRECONDITIONS_FAILED
    assert spy.calls == ["check"]


def test_state_change_during_approval_aborts_the_action():
    """The TOCTOU gap: preconditions passed, the human read their phone, the cluster moved."""
    spy = SpyRunbook(preconditions_ok=True, preconditions_ok_second=False)
    record = Executor({"rb-spy": spy}, APPROVED).execute(decision(runbook_id="rb-spy", params={}))
    assert record.outcome is ExecutionOutcome.PRECONDITIONS_FAILED
    assert "state changed while waiting" in record.reason
    assert not spy.acted


# --- verification and rollback -------------------------------------------------------------------

def test_failed_verification_rolls_back():
    spy = SpyRunbook(verification_ok=False, rollback_status=RollbackStatus.REVERTED)
    record = Executor({"rb-spy": spy}, APPROVED).execute(decision(runbook_id="rb-spy", params={}))
    assert record.outcome is ExecutionOutcome.ROLLED_BACK
    assert spy.calls[-1] == "rollback"


def test_irreversible_failure_escalates_instead_of_claiming_a_rollback():
    spy = SpyRunbook(verification_ok=False, rollback_status=RollbackStatus.NOT_REVERSIBLE)
    record = Executor({"rb-spy": spy}, APPROVED).execute(decision(runbook_id="rb-spy", params={}))
    assert record.outcome is ExecutionOutcome.NOT_REVERSIBLE
    assert record.needs_human
    assert "ESCALATE" in record.render()


def test_rollback_that_raises_is_reported_not_swallowed():
    spy = SpyRunbook(verification_ok=False, rollback_raises=True)
    record = Executor({"rb-spy": spy}, APPROVED).execute(decision(runbook_id="rb-spy", params={}))
    assert record.outcome is ExecutionOutcome.ROLLBACK_FAILED
    assert record.needs_human


def test_action_that_raises_still_produces_a_record():
    spy = SpyRunbook(action_raises=True)
    record = Executor({"rb-spy": spy}, APPROVED).execute(decision(runbook_id="rb-spy", params={}))
    assert record.outcome is ExecutionOutcome.ERROR
    assert record.needs_human


# --- the real runbook, end to end ----------------------------------------------------------------

def test_expand_pvc_end_to_end():
    kubectl = FakeKubectl()
    record = Executor(fast_registry(kubectl), APPROVED).execute(decision())
    assert record.outcome is ExecutionOutcome.SUCCEEDED
    assert kubectl.patches == [("demo/pvc-pressure-demo", "2176Mi")]  # 128Mi + 2Gi, exactly
    assert kubectl.pvcs["demo/pvc-pressure-demo"].capacity_mi == 2176


def test_expand_pvc_is_idempotent():
    """Re-running converges: the second attempt sees the target met and issues no patch."""
    kubectl = FakeKubectl()
    executor = Executor(fast_registry(kubectl), APPROVED)
    first = executor.execute(decision(params={"pvc": "demo/pvc-pressure-demo", "new_size": "2Gi"}))
    second = executor.execute(decision(params={"pvc": "demo/pvc-pressure-demo", "new_size": "2Gi"}))
    assert first.outcome is ExecutionOutcome.SUCCEEDED
    assert second.outcome is ExecutionOutcome.SUCCEEDED
    assert len(kubectl.patches) == 1  # only the first run changed anything


def test_non_expandable_storage_class_is_refused():
    """minikube's default `standard` SC has allowVolumeExpansion=false (docs/STATUS.md, ADR-0004)."""
    kubectl = FakeKubectl(pvcs={"demo/pvc-pressure-demo": FakePvc(storage_class="standard")})
    record = Executor(fast_registry(kubectl), APPROVED).execute(decision())
    assert record.outcome is ExecutionOutcome.PRECONDITIONS_FAILED
    assert "allowVolumeExpansion=false" in record.reason
    assert kubectl.patches == []


def test_unbound_pvc_is_refused():
    kubectl = FakeKubectl(pvcs={"demo/pvc-pressure-demo": FakePvc(phase="Pending")})
    record = Executor(fast_registry(kubectl), APPROVED).execute(decision())
    assert record.outcome is ExecutionOutcome.PRECONDITIONS_FAILED
    assert kubectl.patches == []


def test_missing_pvc_is_refused():
    kubectl = FakeKubectl(pvcs={})
    record = Executor(fast_registry(kubectl), APPROVED).execute(decision())
    assert record.outcome is ExecutionOutcome.PRECONDITIONS_FAILED
    assert "does not exist" in record.reason


def test_target_beyond_the_growth_cap_is_refused():
    """A confident model asking for the maximum on a 1Gi volume: capped, not obeyed."""
    kubectl = FakeKubectl(pvcs={"demo/pvc-pressure-demo": FakePvc(request_mi=1024)})
    record = Executor(fast_registry(kubectl), APPROVED).execute(
        decision(params={"pvc": "demo/pvc-pressure-demo", "new_size": "8Gi"})
    )
    assert record.outcome is ExecutionOutcome.PRECONDITIONS_FAILED
    assert "exceeds the cap" in record.reason
    assert kubectl.patches == []


def test_stuck_expansion_reverts_the_pending_request():
    """The patch lands, capacity never follows. Rollback restores the request, which is honest:
    the expansion had not taken effect, so there is a prior state to go back to."""
    kubectl = FakeKubectl(expansion_works=False)
    record = Executor(fast_registry(kubectl), APPROVED).execute(decision())
    assert record.outcome is ExecutionOutcome.ROLLED_BACK
    assert kubectl.patches == [("demo/pvc-pressure-demo", "2176Mi"), ("demo/pvc-pressure-demo", "128Mi")]
    assert kubectl.pvcs["demo/pvc-pressure-demo"].request_mi == 128


def test_rollback_judges_by_observed_capacity_not_the_request_it_just_wrote():
    """A PVC whose status reports no capacity yet must not be read as "already expanded".

    action() raises the standing *request* to the target, so a rollback that branched on the request
    would declare its own patch irreversible and escalate for nothing. It must branch on observed
    capacity: nothing grew, so the pending request is revertible.
    """
    kubectl = FakeKubectl(
        pvcs={"demo/pvc-pressure-demo": FakePvc(request_mi=128, capacity_mi=0)},
        expansion_works=False,
    )
    record = Executor(fast_registry(kubectl), APPROVED).execute(decision())
    assert record.outcome is ExecutionOutcome.ROLLED_BACK
    assert not record.needs_human
    assert kubectl.pvcs["demo/pvc-pressure-demo"].request_mi == 128


def test_noop_runbook_travels_the_same_path():
    kubectl = FakeKubectl()
    record = Executor(fast_registry(kubectl), APPROVED).execute(
        decision(runbook_id="rb-noop", params={})
    )
    assert record.outcome is ExecutionOutcome.SUCCEEDED
    assert kubectl.patches == []


# --- the audit trail ------------------------------------------------------------------------------

def test_every_outcome_is_audited(tmp_path):
    audit = tmp_path / "audit" / "executions.jsonl"
    kubectl = FakeKubectl()
    executor = Executor(fast_registry(kubectl), APPROVED, audit_path=audit)
    executor.execute(decision())
    executor.execute(decision(runbook_id="rb-nope"))

    lines = [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines()]
    assert [entry["outcome"] for entry in lines] == ["succeeded", "rejected"]
    assert lines[0]["approver"] == "test-operator"
    assert lines[0]["citations"] == ["find-enospc-1", "find-restart-2"]
    assert [s["name"] for s in lines[0]["steps"]][:4] == [
        "validate-decision",
        "allow-list",
        "validate-params",
        "policy",
    ]


def test_record_reports_the_tier_gap():
    """A Decision asking for more authority than policy grants is visible in the record forever."""
    spy = SpyRunbook()
    record = Executor({"rb-spy": spy}, APPROVED).execute(
        decision(runbook_id="rb-spy", params={}, tier=AutonomyTier.AUTO_EXECUTE)
    )
    assert record.requested_tier is AutonomyTier.AUTO_EXECUTE
    assert record.effective_tier is AutonomyTier.PROPOSE_APPROVE


@pytest.mark.parametrize("runbook_id", ["rb-expand-pvc", "rb-noop"])
def test_registry_builds_every_allow_listed_runbook(runbook_id):
    registry = build_registry(FakeKubectl())
    assert registry[runbook_id].id == runbook_id
