"""Step 2 harness tests: fake loop produces a grounded, command-free Decision.

Runs entirely on the StubNarrator -- no API key, no network. This is the shape the eval harness
(Step 7) will assert on.
"""

from __future__ import annotations

from agent.graph import build_graph
from agent.narrator import StubNarrator
from contracts import AutonomyTier, BlastRadiusClass, Decision, Finding
from detectors.fake_detector import detect, load_fault


def _run() -> tuple[list[Finding], Decision]:
    fault = load_fault()
    findings = detect(fault)
    graph = build_graph(StubNarrator())
    final = graph.invoke(
        {"incident_id": fault["incident_id"], "findings": findings, "diagnosis": None, "trace": []}
    )
    return findings, final["diagnosis"]


def test_detector_emits_findings_from_fixture():
    findings = detect(load_fault())
    assert len(findings) == 3
    assert all(f.id.startswith("find-") for f in findings)
    assert any(f.signal == "pvc_used_ratio" for f in findings)


def test_detector_gates_on_threshold():
    fault = {
        "incident_id": "x",
        "signals": [
            {"resource_kind": "PersistentVolumeClaim", "resource_ref": "a/b",
             "signal": "pvc_used_ratio", "observed_value": 0.5, "threshold": 0.9,
             "severity": "info", "evidence_refs": []},
        ],
    }
    assert detect(fault) == []  # below threshold -> no Finding


def test_loop_produces_grounded_pvc_decision():
    findings, decision = _run()
    assert isinstance(decision, Decision)
    assert decision.proposed_runbook_id == "rb-expand-pvc"
    assert decision.autonomy_tier is AutonomyTier.PROPOSE_APPROVE
    assert decision.blast_radius_class is BlastRadiusClass.LOW
    assert 0.0 <= decision.confidence <= 1.0
    assert decision.root_cause  # non-empty
    # Grounding: every citation references a real Finding, and the PVC finding is cited.
    known = {f.id for f in findings}
    assert decision.citations, "diagnosis must cite evidence"
    assert set(decision.citations) <= known
    pvc_id = next(f.id for f in findings if f.signal == "pvc_used_ratio")
    assert pvc_id in decision.citations


def test_decision_carries_no_command():
    # The whole point of the boundary: the brain selects a runbook id, it does not carry code.
    _, decision = _run()
    import dataclasses
    from contracts.decision import FORBIDDEN_FIELDS

    for f in dataclasses.fields(decision):
        assert not (set(f.name.lower().split("_")) & FORBIDDEN_FIELDS)


def test_stub_pages_human_when_no_pvc_evidence():
    # Restarts but no PVC-pressure signal -> no invented root cause.
    findings = detect(
        {
            "incident_id": "inc-x",
            "signals": [
                {"resource_kind": "Pod", "resource_ref": "boutique/p",
                 "signal": "container_restarts_10m", "observed_value": 5, "threshold": 1,
                 "severity": "critical", "evidence_refs": []},
            ],
        }
    )
    decision = StubNarrator().diagnose("inc-x", findings)
    assert decision.root_cause == ""
    assert decision.autonomy_tier is AutonomyTier.DIAGNOSE_ONLY
