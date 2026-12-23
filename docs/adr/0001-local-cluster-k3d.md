# ADR 0001 — Local cluster: k3d, Helm-everything, kube-prometheus-stack

- **Status:** accepted
- **Date:** 2026-11-13
- **Deciders:** Rohith (+ Claude Code)

## Context
BUILD_PLAN Step 1 requires a local cluster running Online Boutique with metrics-server,
kube-state-metrics, Prometheus, and Chaos Mesh. The plan says "Minikube (or k3d)" and leaves the pick
open. Host: Windows 11, 8 logical CPU, 15.7 GB RAM, Docker Desktop installed, kubectl 1.29.2. We also
told Claude to follow the plan, not the (blurry) architecture diagram — so no Cilium/Hubble/eBPF in
Phase 1; those are substitutable plumbing (§8).

## Decision
Use **k3d** (k3s in Docker), and install **all** observability/chaos components via **Helm** rather than
cluster-specific addons:
- **k3d** cluster, Traefik disabled, single server node (agents added later for blast-radius realism).
- **metrics-server**: use the one **bundled in k3s** (no second install).
- **kube-prometheus-stack** Helm chart for Prometheus + **kube-state-metrics** + Alertmanager +
  node-exporter; **Grafana disabled** (Phase-1 dashboard is custom, §6.6).
- **chaos-mesh** Helm chart, `chaosDaemon.socketPath=/run/k3s/containerd/containerd.sock`.
- **Online Boutique** vendored at v0.10.7 (`deploy/apps/online-boutique.yaml`).

All of this is scripted and idempotent in `deploy/` (`up.ps1` / `down.ps1` / `status.ps1`).

## Why k3d over minikube
- **Portability to the Objective.** Helm charts move unchanged to the real cluster; minikube's `addons`
  are a minikube-ism that does not transfer. k3d forces portable manifests from day one.
- **PVC slice honesty.** k3s `local-path-provisioner` backs PVCs with a real node directory — ideal for
  "fill the disk" fault injection and a disk-usage detector that reads real bytes.
- **Iteration + footprint.** k3s has a lighter control plane (more headroom under Online Boutique +
  Prometheus on 16 GB) and k3d create/delete is seconds — Step 3 means many chaos teardown cycles.
- **Multi-node later** is one flag (`--agents N`).

## Boundary check
No effect on the agent/automation/policy boundary (§3). This is infrastructure under the slice; it adds
no path for the model to run commands, bypass approval, or skip citations.

## Consequences
- k3s uses **flannel CNI** → no NetworkPolicy / advanced *network* chaos locally. Irrelevant to the
  PVC/IO/pod-kill chaos the slice needs; if network chaos is ever required, swap CNI or use the heavy
  cluster. Recorded as a known limit.
- Traefik disabled → reach services via `kubectl port-forward` (documented in `deploy/README.md`).
- Alertmanager is installed now and becomes the Phase-1 **alert-ingress** source (substitution pair §5:
  "webhook / polled Alertmanager" → Kafka later) — no extra work when Step 2 wiring begins.

## Alternatives considered
- **Minikube** — friendliest on Windows, one-line addons; rejected because addons don't port to the
  Objective and the control plane is heavier on a 16 GB host.
- **Docker Desktop Kubernetes** — zero extra tooling; rejected: GUI-toggled (not scriptable), less
  isolated, and teardown means resetting the whole thing.
