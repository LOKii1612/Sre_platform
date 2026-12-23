<#
  Bring the 'sre' cluster back after Docker Desktop (or the PC) was stopped. Nothing is reinstalled:
  a stop only pauses the cluster, so this just starts it and waits until it is actually serving.

  Usage:  powershell -File deploy/restart.ps1

  Use this INSTEAD of typing 'minikube start -p sre' at the prompt. Reason: minikube, helm and k3d sit
  at the very END of a 2650-character machine PATH on this host, and an IDE-spawned terminal can carry
  a PATH whose tail is missing -- so a bare 'minikube' says "not recognized" while the exact same
  command inside this script works. Every deploy/*.ps1 rebuilds PATH from the registry first (below),
  which is why the scripts have always worked when the prompt did not.

  After a plain stop/start there is nothing else to do: addons enabled at cluster start persist in the
  profile, and cluster objects (StorageClasses, namespaces, workloads) survive. up.ps1 is only for a
  fresh or repaired cluster.
#>
$ErrorActionPreference = "Stop"
$PROFILE_NAME = "sre"

# Rebuild PATH from the registry so winget/installer-added tools resolve even in a stale shell.
$env:Path = [Environment]::GetEnvironmentVariable("Path","Machine") + ";" +
            [Environment]::GetEnvironmentVariable("Path","User")
Remove-Item Env:KUBECONFIG -ErrorAction SilentlyContinue

function Step($m) { Write-Host "`n=== $m ===" -ForegroundColor Cyan }
function Check($what) { if ($LASTEXITCODE -ne 0) { throw "$what failed (exit $LASTEXITCODE)" } }

Step "Tools"
# If a tool is STILL unresolvable after the PATH rebuild it is genuinely not installed, not just hidden.
$missing = @()
foreach ($exe in @("docker", "minikube", "kubectl", "helm")) {
  $cmd = Get-Command $exe -ErrorAction SilentlyContinue
  if ($cmd) {
    Write-Host ("  {0,-9} {1}" -f $exe, $cmd.Source)
  } else {
    $missing += $exe
    Write-Host ("  {0,-9} NOT FOUND" -f $exe) -ForegroundColor Red
  }
}
if ($missing -contains "docker" -or $missing -contains "minikube" -or $missing -contains "kubectl") {
  throw "missing required tool(s): $($missing -join ', ') - these are not on the machine or user PATH at all"
}
if ($missing -contains "helm") {
  Write-Host "  helm is missing: restart.ps1 does not need it, but deploy/up.ps1 does." -ForegroundColor Yellow
}

Step "Docker engine"
docker info --format '{{.ServerVersion}}' | Out-Null
if ($LASTEXITCODE -ne 0) {
  throw "Docker engine not reachable. Open Docker Desktop, wait until it reports Running, then re-run."
}
Write-Host "  engine up"

Step "Starting profile '$PROFILE_NAME' (~1 min; restores every workload)"
# Idempotent: starts a stopped profile, no-ops a running one. No --addons flag here on purpose -- the
# addons are already recorded in the profile, and passing them would reconcile a live cluster
# (ADR-0003: enabling the CSI driver on a running profile wedged the apiserver on this host).
minikube start -p $PROFILE_NAME
Check "minikube start"
kubectl config use-context $PROFILE_NAME | Out-Null

Step "Waiting for the cluster to actually serve"
kubectl wait --for=condition=Ready nodes --all --timeout=180s
Check "node Ready"

Step "Cluster state"
kubectl get nodes
Write-Host ""
kubectl get storageclass -o custom-columns="NAME:.metadata.name,EXPANDABLE:.allowVolumeExpansion,PROVISIONER:.provisioner"
Write-Host ""
kubectl -n demo get pvc 2>$null
Write-Host ""
kubectl -n demo get pods 2>$null

Write-Host "`nReady. Pods may need another ~30s to finish starting." -ForegroundColor Green
Write-Host "Next:" -ForegroundColor Green
Write-Host "  powershell -File deploy/status.ps1                      # full health check" -ForegroundColor Green
Write-Host "  powershell -File deploy/test-step5.ps1 -Execute         # close the loop (asks you to approve)" -ForegroundColor Green
