<#
  One-glance health of the Phase-1 cluster (Minikube, ADR-0002). Read-only.
  Usage:  powershell -File deploy/status.ps1
#>
$ErrorActionPreference = "Continue"
$env:Path = [Environment]::GetEnvironmentVariable("Path","Machine") + ";" +
            [Environment]::GetEnvironmentVariable("Path","User")
Remove-Item Env:KUBECONFIG -ErrorAction SilentlyContinue
function Head($m) { Write-Host "`n### $m" -ForegroundColor Cyan }

Head "minikube profile";       minikube status -p sre
Head "Cluster / nodes";        kubectl get nodes -o wide
Head "Not-Ready / non-Running pods (all ns)"
kubectl get pods -A --no-headers | Where-Object { $_ -notmatch "Running|Completed" }
Head "Monitoring (Prometheus / KSM / Alertmanager)"; kubectl get pods -n monitoring
Head "Chaos Mesh";             kubectl get pods -n chaos-mesh
Head "Online Boutique";        kubectl get pods -n boutique
Head "PVCs (the slice's subject)"; kubectl get pvc -A
Head "metrics-server (node metrics)"; kubectl top nodes 2>&1
