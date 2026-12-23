# deploy/ — Phase-1 cluster (BUILD_PLAN Step 1)

Reproducible, scripted bring-up of the local cluster the whole slice runs on. No snowflake commands:
everything here is version-controlled and idempotent.

## Stack
| Piece | How | Namespace | Why |
|---|---|---|---|
| Cluster | **Minikube** (docker driver, containerd runtime) | — | reproducible, isolated, multi-node-capable (ADR-0002; replaced k3d, which won't run on this Docker Desktop host) |
| metrics-server | **minikube addon** | kube-system | node/pod metrics; satisfies plan 6.1 |
| Prometheus + **kube-state-metrics** + Alertmanager + node-exporter | Helm `kube-prometheus-stack` (Grafana off) | monitoring | signals for the detector; Alertmanager is the future alert ingress (section 5) |
| Chaos Mesh | Helm `chaos-mesh` (containerd socket) | chaos-mesh | injects the real PVC fault in Step 3 |
| Online Boutique | vendored manifest `apps/online-boutique.yaml` @ v0.10.7 | boutique | the app that suffers the incident |

## Prerequisites
- Docker Desktop running.
- `minikube`, `helm`, `kubectl` on PATH (installed via winget: `Kubernetes.minikube`, `Helm.Helm`).

## Use
```powershell
pwsh -File deploy/up.ps1        # bring everything up (idempotent)
pwsh -File deploy/restart.ps1   # after Docker/PC restart: start the cluster back up
pwsh -File deploy/status.ps1    # health at a glance
pwsh -File deploy/down.ps1 -Stop   # stop (keep state) ; or: down.ps1 to delete
```

**After stopping Docker Desktop or rebooting, use `restart.ps1`, not `up.ps1`.** A stop only pauses
the cluster: workloads, StorageClasses and addons all persist in the profile, so it just needs
starting. `up.ps1` is for a fresh or repaired cluster (it reinstalls the Helm releases).

## Access
```powershell
# Online Boutique UI
kubectl -n boutique port-forward svc/frontend-external 8080:80      # http://localhost:8080
# Prometheus
kubectl -n monitoring port-forward svc/monitoring-kube-prometheus-prometheus 9090:9090
# Chaos Mesh dashboard (token-gated)
kubectl -n chaos-mesh port-forward svc/chaos-dashboard 2333:2333
```

## Notes / gotchas
- **`minikube` / `helm` "not recognized" at the prompt, while the scripts work.** Not a broken
  install. On this host those two sit at the *end* of a 2650-character machine PATH, and an
  IDE-spawned terminal can inherit a PATH whose tail entries are missing — opening another tab in the
  same IDE inherits the same truncated copy. Every `deploy/*.ps1` rebuilds PATH from the registry
  first, which is why they are unaffected. Fixes: run `deploy/restart.ps1`, or open PowerShell from
  the **Windows Start menu** (not the IDE), or paste
  `$env:Path = [Environment]::GetEnvironmentVariable("Path","Machine") + ";" + [Environment]::GetEnvironmentVariable("Path","User")`
  into the stale window.
- **A CSI claim binds asynchronously (~15s here), unlike in-tree `standard` (near-instant).** Reading
  `.status.phase` straight after `kubectl apply` reports `Pending` and proves nothing — wait for
  `Bound`. This is what `test-step5.ps1` phase 3 does.

- **Why not k3d:** k3s would not start on this Docker Desktop / WSL2 host (missing `br_netfilter` /
  `iptable_nat` kernel modules → apiserver never served). See ADR-0002.
- **containerd socket** (`/run/containerd/containerd.sock`) — Chaos Mesh daemon needs it or pod/IO chaos
  silently fails. Requires `minikube --container-runtime=containerd` (set in `up.ps1`). In
  `helm/chaos-mesh.values.yaml`.
- **storage-provisioner addon** backs PVCs with a hostpath dir on the node — ideal for the "fill the
  disk" fault and an honest disk-usage detector.
- **Expandable StorageClass (Step 5).** `rb-expand-pvc` needs `allowVolumeExpansion: true`, which the
  default `standard` (minikube-hostpath) does **not** have. `up.ps1` therefore starts the profile with
  `--addons=...,volumesnapshots,csi-hostpath-driver` (StorageClass `csi-hostpath-sc`), and the slice's
  PVC targets it.
  - **Only at cluster start.** Enabling the CSI driver on a *running* profile wedged the apiserver on
    this host once (ADR-0003), and `minikube start` against a running profile reconciles addons in
    place — the same operation. So if the profile is already up without the addon, `up.ps1` leaves the
    flag off, says so, and asks you to `minikube stop -p sre` first.
  - **`storageClassName` is immutable** on a PVC: switching it means delete + recreate, which
    `deploy/test-step5.ps1 -Recreate` does.
  - **Fallback if the CSI driver destabilizes the host:** set the PVC back to `standard` in
    `apps/pvc-pressure-demo.yaml`. Step 3 detection is unaffected (the fault is at the IO layer per
    ADR-0003, not real fill), and Step 5 then demonstrates the refusal path — preconditions see
    `allowVolumeExpansion=false` and nothing runs. That is a pass, not a failure.
- **Execution audit trail (Step 5)** lands in `var/audit/executions.jsonl` (gitignored): one JSON record
  per attempt, including refusals and denials. `deploy/test-step5.ps1` prints its path.
- Pins live in `versions.env`. After the first successful `up.ps1`, pin the resolved kubernetes version
  and kube-prometheus-stack chart version it prints.
