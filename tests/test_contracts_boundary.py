"""The boundary tests. These guard the injection→RCE design (BUILD_PLAN §3).

If any of these fail, the architecture boundary has been breached — stop and fix
the contract, do not relax the test.
"""

from __future__ import annotations

import dataclasses
import typing
from datetime import datetime, timezone

import pytest

from contracts import (
    AutonomyTier,
    BlastRadiusClass,
    Decision,
    ExecutionRecord,
    Finding,
    Runbook,
    Severity,
)
from contracts.decision import FORBIDDEN_FIELDS


# --- The core invariant: a Decision can never carry a command/actuator ---------

def test_decision_has_no_command_field():
    """No snake_case token of a Decision field may be a forbidden actuator word.

    Token-based (not substring) so legitimate names like `proposed_runbook_id`
    and `runbook_params` pass while a field literally named `command`, `exec`,
    `shell`, `run`, etc. is rejected.
    """
    for f in dataclasses.fields(Decision):
        tokens = set(f.name.lower().split("_"))
        offending = tokens & FORBIDDEN_FIELDS
        assert not offending, (
            f"Decision.{f.name} contains actuator token(s) {offending}; "
            "the agent must select a runbook id, not carry code."
        )


def test_execution_record_has_no_command_field():
    """The audit record describes EFFECTS, not commands (Step 5).

    An audit trail that stored the literal command it ran would put the actuator back inside a data
    type — and hand a future careless change something ready to feed to a shell. Steps carry a name
    and a human-readable detail instead.
    """
    for f in dataclasses.fields(ExecutionRecord):
        tokens = set(f.name.lower().split("_"))
        offending = tokens & FORBIDDEN_FIELDS
        assert not offending, (
            f"ExecutionRecord.{f.name} contains actuator token(s) {offending}; "
            "the audit record describes what changed, not what was run."
        )


def test_decision_fields_are_data_not_callables():
    """No Decision field may be typed as a callable (no smuggled code)."""
    hints = typing.get_type_hints(Decision)
    for name, hint in hints.items():
        assert "Callable" not in str(hint), f"Decision.{name} must be data, not a callable"


# --- Grounding over fluency ----------------------------------------------------

def test_root_cause_requires_citations():
    with pytest.raises(ValueError):
        Decision(
            incident_id="inc-1",
            root_cause="PVC full",
            confidence=0.9,
            blast_radius_class=BlastRadiusClass.LOW,
            proposed_runbook_id="rb-noop",
            autonomy_tier=AutonomyTier.PROPOSE_APPROVE,
            citations=(),  # ungrounded → must raise
        )


def test_confidence_must_be_unit_interval():
    with pytest.raises(ValueError):
        Decision(
            incident_id="inc-1",
            root_cause="",
            confidence=1.5,
            blast_radius_class=BlastRadiusClass.LOW,
            proposed_runbook_id="rb-noop",
            autonomy_tier=AutonomyTier.PROPOSE_APPROVE,
        )


def test_valid_decision_constructs():
    d = Decision(
        incident_id="inc-1",
        root_cause="PVC checkout-data at 97% → pod CrashLoopBackOff",
        confidence=0.82,
        blast_radius_class=BlastRadiusClass.LOW,
        proposed_runbook_id="rb-expand-pvc",
        autonomy_tier=AutonomyTier.PROPOSE_APPROVE,
        citations=("find-pvc-001", "find-restart-004"),
        runbook_params={"pvc": "default/checkout-data", "add_gi": 2},
    )
    assert d.citations == ("find-pvc-001", "find-restart-004")


# --- Finding -------------------------------------------------------------------

def test_finding_constructs_and_is_frozen():
    f = Finding(
        id="find-pvc-001",
        timestamp=datetime.now(timezone.utc),
        resource_kind="PersistentVolumeClaim",
        resource_ref="default/checkout-data",
        signal="pvc_used_ratio",
        observed_value=0.97,
        threshold=0.90,
        severity=Severity.CRITICAL,
        evidence_refs=("prom://query/123",),
    )
    with pytest.raises(dataclasses.FrozenInstanceError):
        f.observed_value = 0.5  # type: ignore[misc]


def test_finding_requires_id():
    with pytest.raises(ValueError):
        Finding(
            id="",
            timestamp=datetime.now(timezone.utc),
            resource_kind="Pod",
            resource_ref="default/x",
            signal="restart_count",
            observed_value=3,
            threshold=0,
            severity=Severity.WARNING,
        )


# --- Runbook interface ---------------------------------------------------------

def test_runbook_is_runtime_checkable_protocol():
    class Incomplete:
        id = "rb-x"

    assert not isinstance(Incomplete(), Runbook)
