"""Real PVC-pressure detector (BUILD_PLAN Step 3).

Deterministic. Reads two real signals and emits `contracts.Finding`s when they cross threshold:
  1. container restart rate  -- Prometheus / kube-state-metrics (the symptom)
  2. ENOSPC write failures    -- pod logs via the k8s API (the storage-specific evidence)

No LLM here, ever (architecture boundary). `pvc_used_ratio` (kubelet volume stats) is intentionally a
TODO path: it has no data on hostpath minikube and lights up on a real CSI cluster (ADR-0003).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from contracts import Finding, Severity

from .sources import K8sSource, PromSource


@dataclass(frozen=True)
class DetectorConfig:
    namespace: str = "demo"
    selector: str = "app=pvc-app"
    pvc_ref: str = "demo/pvc-pressure-demo"
    restart_window: str = "10m"
    restart_threshold: float = 1.0           # > this many restarts in the window -> Finding
    enospc_markers: tuple[str, ...] = ("ENOSPC", "No space left on device", "write failed")
    cpu_window: str = "3m"
    cpu_threshold_cores: float = 0.5         # > this many cores sustained -> CPU-pressure Finding


def detect(prom: PromSource, k8s: K8sSource, config: DetectorConfig | None = None,
           now: datetime | None = None) -> list[Finding]:
    cfg = config or DetectorConfig()
    now = now or datetime.now(timezone.utc)
    findings: list[Finding] = []
    seq = 0

    def _next_id() -> str:
        nonlocal seq
        seq += 1
        return f"find-{seq:03d}"

    # Signal 1: restart rate (symptom) from Prometheus / KSM.
    promql = (
        f'increase(kube_pod_container_status_restarts_total'
        f'{{namespace="{cfg.namespace}"}}[{cfg.restart_window}])'
    )
    for sample in prom.query(promql):
        value = float(sample["value"][1])
        if value > cfg.restart_threshold:
            pod = sample.get("metric", {}).get("pod", "unknown")
            findings.append(
                Finding(
                    id=_next_id(),
                    timestamp=now,
                    resource_kind="Pod",
                    resource_ref=f"{cfg.namespace}/{pod}",
                    signal="container_restarts_10m",
                    observed_value=round(value, 2),  # keep precision: increase() extrapolates (e.g. 1.02)
                    threshold=cfg.restart_threshold,
                    severity=Severity.CRITICAL,
                    evidence_refs=(f"promql:{promql}",),
                )
            )

    # Signal 2: ENOSPC write failures (storage-specific evidence) from pod logs.
    for ps in k8s.pod_statuses(cfg.namespace, cfg.selector):
        pod = ps["name"]
        logs = k8s.pod_logs(cfg.namespace, pod, tail=100)
        hits = sum(logs.count(m) for m in cfg.enospc_markers)
        if hits > 0:
            findings.append(
                Finding(
                    id=_next_id(),
                    timestamp=now,
                    resource_kind="PersistentVolumeClaim",
                    resource_ref=cfg.pvc_ref,
                    signal="disk_write_enospc_loglines",
                    observed_value=float(hits),
                    threshold=0.0,
                    severity=Severity.CRITICAL,
                    evidence_refs=(f"k8s:logs/{cfg.namespace}/{pod}",),
                )
            )

    # Signal 3: CPU pressure anywhere in the namespace (Prometheus / cAdvisor). This is deliberately
    # NOT tied to storage -- it may be a real incident OR an unrelated noisy neighbor. The detector just
    # reports it faithfully; separating root cause from red herring is the agent's job.
    cpu_promql = (
        f"sum by (pod) (rate(container_cpu_usage_seconds_total"
        f'{{namespace="{cfg.namespace}", container!=""}}[{cfg.cpu_window}]))'
    )
    for sample in prom.query(cpu_promql):
        cores = float(sample["value"][1])
        if cores > cfg.cpu_threshold_cores:
            pod = sample.get("metric", {}).get("pod", "unknown")
            findings.append(
                Finding(
                    id=_next_id(),
                    timestamp=now,
                    resource_kind="Pod",
                    resource_ref=f"{cfg.namespace}/{pod}",
                    signal="cpu_cores_used",
                    observed_value=round(cores, 2),
                    threshold=cfg.cpu_threshold_cores,
                    severity=Severity.CRITICAL,
                    evidence_refs=(f"promql:{cpu_promql}",),
                )
            )

    return findings
