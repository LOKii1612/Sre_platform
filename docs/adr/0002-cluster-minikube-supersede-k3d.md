# ADR 0002 — Local cluster tool: Minikube (supersedes the k3d choice in ADR-0001)

- **Status:** accepted (supersedes the cluster-tool decision in ADR-0001; ADR-0001's Helm-everything
  and component choices still stand)
- **Date:** 2026-11-13
- **Deciders:** Rohith (+ Claude Code)

## Context
ADR-0001 chose k3d (k3s in Docker). At wiring time (Step 1), k3s would not run on this host:

- The k3s apiserver never served. `https://127.0.0.1:<port>/api` returned `EOF` (the k3d load-balancer
  accepted TCP but the apiserver behind it dropped every connection), and `kubectl` could not reach the
  cluster even with a correct kubeconfig.
- k3s server logs showed the cause: `Failed to load kernel module br_netfilter / iptable_nat with
  modprobe`. Docker Desktop's WSL2 VM does not load the host kernel modules k3s expects, so k3s
  networking / apiserver cannot come up. The "hanging" cluster creates were `k3d` waiting on an
  apiserver that would never become ready.

This is an environment incompatibility, not a config bug — k3s is a poor fit for Docker Desktop on this
Windows host.

## Decision
Switch the local cluster tool to **Minikube** with the **docker driver** and the **containerd runtime**.
Everything else from ADR-0001 is unchanged: Helm-for-everything (kube-prometheus-stack, chaos-mesh),
Grafana off, Alertmanager on, Online Boutique vendored at v0.10.7.

- `minikube start -p sre --driver=docker --container-runtime=containerd --cpus=4 --memory=6g`,
  pinned `--kubernetes-version`, `--addons=metrics-server,storage-provisioner`.
- metrics-server via minikube addon (k3s bundled it; minikube provides it as an addon — same plan §6.1 box).
- Chaos Mesh daemon socket updated to minikube/containerd: `/run/containerd/containerd.sock`.
- storage-provisioner addon backs PVCs with a hostpath dir — keeps the "fill the disk" slice honest.

## Why Minikube over Docker Desktop Kubernetes
Both avoid the k3s kernel-module problem (both use a full kubeadm/kubelet node). Minikube wins on the
properties the Objective depends on:
- **Reproducible + scriptable**: cluster creation is flags in `deploy/up.ps1` with a pinned k8s version;
  Docker Desktop K8s is a GUI toggle, not scriptable or version-pinnable.
- **Isolated + cheap teardown**: `minikube delete -p sre` wipes only this cluster — Step 3 chaos work is
  teardown-heavy; Docker Desktop's "Reset Kubernetes" nukes everything and shares the dev Docker daemon.
- **Multi-node later**: `--nodes N` for blast-radius topology; Docker Desktop K8s is single-node only.

## Boundary check
No effect on the agent/automation/policy boundary (§3). Infrastructure under the slice only.

## Consequences
- Portability of ADR-0001's Helm-everything paid off: only the cluster-creation layer changed; the
  Prometheus/Chaos-Mesh values and the Online Boutique manifest carried over unchanged.
- `deploy/k3d/` removed; cluster params move into `deploy/up.ps1` + `deploy/versions.env`.
- Known limit dropped: minikube (docker driver) supports NetworkPolicy via CNI if ever needed — fewer
  constraints than k3s flannel, though still not required for the PVC slice.

## Alternatives considered
- **k3d** (ADR-0001) — fails on this host (above).
- **Docker Desktop Kubernetes** — robust but not scriptable/isolated/multi-node; kept as a fallback only.
