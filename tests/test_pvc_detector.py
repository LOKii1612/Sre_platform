"""Step 3 detector tests: real detector logic, exercised offline with fake signal sources."""

from __future__ import annotations

from agent.graph import build_graph
from agent.narrator import StubNarrator
from detectors.pvc_detector import detect


class FakeProm:
    """Routes by query so the restart query and the CPU query return different data."""

    def __init__(self, restarts=None, cpu=None):
        self._restarts = restarts or []
        self._cpu = cpu or []

    def query(self, promql):
        if "cpu_usage_seconds_total" in promql:
            return self._cpu
        return self._restarts


class FakeK8s:
    def __init__(self, statuses, logs):
        self._statuses = statuses
        self._logs = logs

    def pod_statuses(self, namespace, selector):
        return self._statuses

    def pod_logs(self, namespace, pod, tail=100):
        return self._logs.get(pod, "")


def test_detect_emits_restart_and_enospc_findings():
    prom = FakeProm(restarts=[{"metric": {"pod": "pvc-app-abc", "namespace": "demo"}, "value": [0, "4"]}])
    k8s = FakeK8s([{"name": "pvc-app-abc", "status": {}}], {"pvc-app-abc": "boom write failed (ENOSPC?)"})
    findings = detect(prom, k8s)
    signals = {f.signal for f in findings}
    assert "container_restarts_10m" in signals
    assert "disk_write_enospc_loglines" in signals
    restart = next(f for f in findings if f.signal == "container_restarts_10m")
    assert restart.observed_value == 4.0
    assert restart.resource_ref == "demo/pvc-app-abc"


def test_detect_gates_restart_threshold():
    # Exactly at threshold (1.0) is not > threshold; no CPU; healthy logs -> no Findings at all.
    prom = FakeProm(restarts=[{"metric": {"pod": "p"}, "value": [0, "1"]}])
    assert detect(prom, FakeK8s([{"name": "p", "status": {}}], {"p": "healthy"})) == []


def test_detect_no_signals_is_empty():
    assert detect(FakeProm(), FakeK8s([], {})) == []


def test_detect_emits_cpu_finding():
    prom = FakeProm(cpu=[{"metric": {"pod": "noisy-app-1"}, "value": [0, "0.97"]}])
    findings = detect(prom, FakeK8s([], {}))
    cpu = [f for f in findings if f.signal == "cpu_cores_used"]
    assert len(cpu) == 1
    assert cpu[0].resource_ref == "demo/noisy-app-1"
    assert cpu[0].observed_value == 0.97


def test_real_findings_feed_a_grounded_decision():
    prom = FakeProm(restarts=[{"metric": {"pod": "pvc-app-x"}, "value": [0, "3"]}])
    k8s = FakeK8s([{"name": "pvc-app-x", "status": {}}], {"pvc-app-x": "No space left on device"})
    findings = detect(prom, k8s)
    final = build_graph(StubNarrator()).invoke(
        {"incident_id": "inc-t", "findings": findings, "diagnosis": None, "trace": []}
    )
    decision = final["diagnosis"]
    assert decision.proposed_runbook_id == "rb-expand-pvc"
    assert decision.root_cause
    assert set(decision.citations) <= {f.id for f in findings}
    enospc_id = next(f.id for f in findings if f.signal == "disk_write_enospc_loglines")
    assert enospc_id in decision.citations


def test_messy_incident_does_not_cite_cpu_red_herring():
    # Storage failure on pvc-app + a loud CPU spike on noisy-app. The storage issue is the root cause;
    # the CPU Finding is a red herring the diagnosis must NOT cite.
    prom = FakeProm(
        restarts=[{"metric": {"pod": "pvc-app-1"}, "value": [0, "3"]}],
        cpu=[{"metric": {"pod": "noisy-app-1"}, "value": [0, "0.98"]}],
    )
    k8s = FakeK8s([{"name": "pvc-app-1", "status": {}}], {"pvc-app-1": "No space left on device"})
    findings = detect(prom, k8s)
    assert {f.signal for f in findings} == {
        "container_restarts_10m",
        "disk_write_enospc_loglines",
        "cpu_cores_used",
    }
    final = build_graph(StubNarrator()).invoke(
        {"incident_id": "m", "findings": findings, "diagnosis": None, "trace": []}
    )
    decision = final["diagnosis"]
    assert decision.proposed_runbook_id == "rb-expand-pvc"
    cpu_id = next(f.id for f in findings if f.signal == "cpu_cores_used")
    assert cpu_id not in decision.citations  # the red herring is not evidence for the storage root cause
