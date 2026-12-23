# ADR 0003 — Stage the PVC-pressure fault at the IO layer (ENOSPC), not real disk fill

- **Status:** accepted
- **Date:** 2026-11-13
- **Deciders:** Rohith (+ Claude Code)

## Context
Step 3 needs the PVC-pressure incident to produce **real** signals a detector can read. Investigating on
the minikube cluster:
- `kubelet_volume_stats_*` (used/capacity per PVC) has **zero series** in Prometheus, and the kubelet
  Summary API reports no volume stats for hostpath-backed PVCs. minikube's `standard` *and*
  `csi-hostpath` storage are directory-on-node hostpath — they don't implement per-volume fs metrics.
- Worse, **hostpath PVCs don't enforce their requested size**: a "128Mi" PVC is an unbounded node
  directory, so "fill it to 97% of capacity" is physically impossible on this host. The used-ratio never
  climbs toward a cap because there is no cap.
- `kube_pod_container_status_restarts_total` (kube-state-metrics) and pod logs **are** available.
- Enabling `csi-hostpath-driver` to get CSI volume stats also wedged the apiserver once (disruptive on
  this Docker Desktop host) and still would not enforce a fillable per-PVC quota.

A real, capacity-enforced `pvc_used_ratio` signal requires a CSI volume on a real cluster (the Objective
target), not single-node minikube.

## Decision
Inject the storage exhaustion **at the IO layer** with **Chaos Mesh IOChaos** returning **`ENOSPC`
(errno 28)** on the victim pod's volume writes. This simulates a full volume faithfully (writes fail as
they would at 100% full), is fully controllable, and makes Chaos Mesh the fault injector the plan calls
for. The detector keys on two **genuinely real** signals produced downstream:
1. **Container restart rate** — Prometheus / KSM `kube_pod_container_status_restarts_total` (the symptom).
2. **`ENOSPC` write failures** — scanned from the victim pod's logs via the k8s API (the storage-specific
   evidence that grounds the root cause).

`pvc_used_ratio` remains a first-class signal in the `Finding` contract and the detector; it simply has
no data on this host and lights up unchanged once the slice runs on a real CSI cluster. That is a
substitution-pair boundary (local hostpath -> cloud CSI), not a rewrite.

## Boundary check
No effect on the agent/automation/policy boundary (§3). Detectors stay deterministic; the LLM still only
reasons over emitted Findings.

## Consequences
- The detector reads from Prometheus (restart rate) and the k8s API (pod logs / status) — both via
  `kubectl`, which also proxies Prometheus queries, so no port-forward or extra service is needed.
- The victim workload (`deploy/apps/pvc-pressure-demo.yaml`) uses the default `standard` SC; the
  expandable-SC question (Step 5 `rb-expand-pvc`) is independent and still open (see STATUS).
- Ground truth for the eval (Step 7): "IOChaos ENOSPC active on demo/pvc-app" -> expect a cited
  storage-pressure diagnosis proposing the expand/relieve runbook.

## Alternatives considered
- **Real disk fill** — impossible: hostpath PVCs have no enforced capacity.
- **csi-hostpath-driver for volume stats** — disruptive on this host and still no enforced quota.
- **Loop-mounted sized image as a PV** — would enforce capacity, but heavy/fragile node-level setup;
  deferred to the real-cluster path.
