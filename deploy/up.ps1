<#
  Phase-1 cluster bring-up (BUILD_PLAN Step 1), on Minikube (ADR-0002). Idempotent: safe to re-run.
  Starts a minikube profile 'sre', then installs kube-prometheus-stack (Prometheus + kube-state-metrics
  + Alertmanager + node-exporter), Chaos Mesh, and Online Boutique.
  Usage:  powershell -File deploy/up.ps1
#>
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path

# Make winget-installed tools resolvable even in a fresh shell.
$env:Path = [Environment]::GetEnvironmentVariable("Path","Machine") + ";" +
            [Environment]::GetEnvironmentVariable("Path","User")
Remove-Item Env:KUBECONFIG -ErrorAction SilentlyContinue

$PROFILE_NAME = "sre"
function Step($m) { Write-Host "`n=== $m ===" -ForegroundColor Cyan }
function Need($exe) { if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { throw "$exe not found on PATH" } }
# $ErrorActionPreference=Stop does NOT catch native-exe (minikube/helm/kubectl) non-zero exits; check
# $LASTEXITCODE explicitly or a failed step is silently skipped (this once let Chaos Mesh fail at exit 0).
function Check($what) { if ($LASTEXITCODE -ne 0) { throw "$what failed (exit $LASTEXITCODE)" } }
Need docker; Need minikube; Need helm; Need kubectl

Step "Docker engine"
docker info --format '{{.ServerVersion}}' | Out-Null
if ($LASTEXITCODE -ne 0) { throw "Docker engine not reachable. Start Docker Desktop and retry." }

Step "minikube profile '$PROFILE_NAME'"
# Step 5's rb-expand-pvc needs a StorageClass with allowVolumeExpansion=true. minikube's default
# 'standard' (minikube-hostpath) does NOT have it, so we add the csi-hostpath-driver addon (which
# brings StorageClass 'csi-hostpath-sc') plus its volumesnapshots dependency.
#
# These go in as --addons flags AT CLUSTER START and never via 'minikube addons enable' on a live
# cluster: enabling the CSI driver on a running profile wedged the apiserver on this Docker Desktop
# host once already (ADR-0003, "Alternatives considered"). 'minikube start' against an ALREADY
# RUNNING profile reconciles addons in place, which is the same disruptive operation -- so if the
# profile is up and the addon is missing, we deliberately leave the flag off and tell the operator to
# stop the profile first. This keeps the script's contract: idempotent, safe to re-run, never
# disruptive to a cluster that is already serving.
$addons = @("metrics-server", "storage-provisioner", "volumesnapshots", "csi-hostpath-driver")
$csiLiveGap = $false
try {
  $statusJson = minikube status -p $PROFILE_NAME -o json
  if ($LASTEXITCODE -eq 0 -and $statusJson) {
    if (($statusJson | ConvertFrom-Json).Host -eq "Running") {
      $addonJson = minikube addons list -p $PROFILE_NAME -o json
      if ($LASTEXITCODE -eq 0 -and $addonJson) {
        $csiStatus = ($addonJson | ConvertFrom-Json).'csi-hostpath-driver'.Status
        if ($csiStatus -ne "enabled") { $csiLiveGap = $true }
      }
    }
  }
} catch {
  # Unknown minikube JSON shape: say nothing and start with the full addon list (fresh-cluster path).
  $csiLiveGap = $false
}
if ($csiLiveGap) {
  $addons = @("metrics-server", "storage-provisioner")
  Write-Host "  NOTE: profile '$PROFILE_NAME' is already running WITHOUT csi-hostpath-driver." -ForegroundColor Yellow
  Write-Host "        Not enabling it on a live cluster (that wedged the apiserver before)." -ForegroundColor Yellow
  Write-Host "        To get an expandable StorageClass for Step 5:" -ForegroundColor Yellow
  Write-Host "            minikube stop -p $PROFILE_NAME ; powershell -File deploy/up.ps1" -ForegroundColor Yellow
  Write-Host "        Until then rb-expand-pvc refuses to run on 'standard' (allowVolumeExpansion=false)," -ForegroundColor Yellow
  Write-Host "        which is the Step-5 refusal demo rather than a failure." -ForegroundColor Yellow
}
# minikube start is idempotent: it starts a stopped profile or no-ops a running one.
minikube start -p $PROFILE_NAME `
  --driver=docker `
  --container-runtime=containerd `
  --kubernetes-version=v1.37.0 `
  --cpus=4 --memory=6144 `
  --addons=$($addons -join ",")
Check "minikube start"
minikube update-context -p $PROFILE_NAME 2>$null | Out-Null   # repair stale API port (start already does this)
kubectl config use-context $PROFILE_NAME | Out-Null
kubectl wait --for=condition=Ready nodes --all --timeout=180s; Check "node ready"

Step "metrics-server (plan 6.1 - minikube addon)"
kubectl -n kube-system rollout status deploy/metrics-server --timeout=180s

Step "StorageClasses (Step 5 needs allowVolumeExpansion=true)"
# The csi-hostpath-driver addon's own class has allowVolumeExpansion unset, and it is labelled
# addonmanager mode=Reconcile so patching it does not stick. We add our own class over the same CSI
# provisioner instead. Additive and idempotent; 'standard' stays the cluster default.
if ($csiLiveGap) {
  Write-Host "  skipping csi-hostpath-expandable: the CSI provisioner is not installed on this profile." -ForegroundColor Yellow
} else {
  kubectl apply -f "$here/apps/storageclass-expandable.yaml"
  Check "apply storageclass-expandable"
}
kubectl get storageclass -o custom-columns="NAME:.metadata.name,EXPANDABLE:.allowVolumeExpansion,PROVISIONER:.provisioner"
$expandable = kubectl get storageclass -o jsonpath="{.items[?(@.allowVolumeExpansion==true)].metadata.name}"
if ([string]::IsNullOrWhiteSpace($expandable)) {
  Write-Host "  no expandable StorageClass: rb-expand-pvc will refuse (see the NOTE above)." -ForegroundColor Yellow
} else {
  Write-Host "  expandable: $expandable  -> rb-expand-pvc can close the loop." -ForegroundColor Green
}

Step "Helm repos"
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts | Out-Null
helm repo add chaos-mesh https://charts.chaos-mesh.org | Out-Null
helm repo update | Out-Null

Step "kube-prometheus-stack -> ns/monitoring"
helm upgrade --install monitoring prometheus-community/kube-prometheus-stack `
  --namespace monitoring --create-namespace `
  --version 93.2.2 `
  -f "$here/helm/kube-prometheus-stack.values.yaml" `
  --wait --timeout 10m
Check "kube-prometheus-stack install"

Step "Chaos Mesh -> ns/chaos-mesh (containerd socket)"
# First-run etcd can time out applying Chaos Mesh CRDs under image-pull contention. Retry, cleaning any
# orphaned CRDs between attempts (safe: no chaos experiments exist yet).
$chaosOk = $false
for ($i = 1; $i -le 3 -and -not $chaosOk; $i++) {
  helm upgrade --install chaos-mesh chaos-mesh/chaos-mesh `
    --namespace chaos-mesh --create-namespace `
    --version 2.8.8 `
    -f "$here/helm/chaos-mesh.values.yaml" `
    --wait --timeout 5m
  if ($LASTEXITCODE -eq 0) { $chaosOk = $true; break }
  Write-Host "Chaos Mesh install attempt $i failed; cleaning orphaned CRDs and retrying..." -ForegroundColor Yellow
  kubectl get crd -o name 2>$null | Select-String "chaos-mesh.org" |
    ForEach-Object { kubectl delete $_.ToString() --wait=false 2>&1 | Out-Null }
  Start-Sleep -Seconds 5
}
if (-not $chaosOk) { throw "Chaos Mesh install failed after retries" }

Step "Online Boutique -> ns/boutique"
kubectl create namespace boutique --dry-run=client -o yaml | kubectl apply -f -
kubectl apply -n boutique -f "$here/apps/online-boutique.yaml"; Check "boutique apply"
Write-Host "waiting for frontend rollout..."
kubectl -n boutique rollout status deploy/frontend --timeout=300s; Check "frontend rollout"

Step "Resolved versions (pin these into versions.env)"
$k8s = (kubectl version -o json | ConvertFrom-Json).serverVersion.gitVersion
$kps = (helm list -n monitoring -o json | ConvertFrom-Json | Where-Object { $_.name -eq "monitoring" }).chart
Write-Host "  kubernetes version : $k8s"
Write-Host "  kube-prom-stack     : $kps"

Step "DONE"
Write-Host "Next: deploy/status.ps1  (Prometheus: kubectl -n monitoring port-forward svc/monitoring-kube-prometheus-prometheus 9090:9090)"
