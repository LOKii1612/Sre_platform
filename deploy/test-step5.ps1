<#
  One-command LIVE test of Step 5 - closing the loop (BUILD_PLAN 6.5).
  It: checks the cluster -> reports whether an expandable StorageClass exists -> deploys the victim app
  -> injects a fresh ENOSPC fault -> waits for a real restart -> runs the real loop with --execute so
  the policy engine, the approval gate and the allow-listed runbook all run for real -> shows the PVC
  before/after and the audit record -> cleans up the fault.

  Usage:
    powershell -File deploy/test-step5.ps1                 # plan only (nothing is changed)
    powershell -File deploy/test-step5.ps1 -Execute        # asks YOU to approve at the prompt
    powershell -File deploy/test-step5.ps1 -Execute -Yes   # pre-approved, for an unattended demo
    powershell -File deploy/test-step5.ps1 -Recreate       # delete+recreate the PVC (StorageClass swap)

  Two passing outcomes, and BOTH are correct:
    * expandable SC present  -> SUCCEEDED, the PVC grows 128Mi -> 2176Mi, verification confirms it.
    * only 'standard' present -> PRECONDITIONS_FAILED on allowVolumeExpansion=false, nothing runs.
      That is the safety property working, not a broken test (ADR-0004).
#>
param(
  [switch]$Execute,
  [switch]$Yes,
  [switch]$Recreate
)
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$repo = Split-Path -Parent $here
$env:Path = [Environment]::GetEnvironmentVariable("Path","Machine") + ";" +
            [Environment]::GetEnvironmentVariable("Path","User")
Remove-Item Env:KUBECONFIG -ErrorAction SilentlyContinue
function Say($m) { Write-Host "`n>>> $m" -ForegroundColor Cyan }
function Pvc() { kubectl -n demo get pvc pvc-pressure-demo -o jsonpath="{.spec.resources.requests.storage} requested / {.status.capacity.storage} actual / {.spec.storageClassName}" }

Say "1/7  Checking Docker + the cluster are up"
docker info --format '{{.ServerVersion}}' | Out-Null
if ($LASTEXITCODE -ne 0) { throw "Docker Desktop is not running. Start it, then re-run this script." }
Write-Host "    starting / repairing the cluster (idempotent; ~20-60s)..."
minikube start -p sre | Out-Null
if ($LASTEXITCODE -ne 0) { throw "minikube could not start. Make sure Docker Desktop is fully running, then retry." }
kubectl config use-context sre | Out-Null
Write-Host "    cluster OK"

Say "2/7  Can this cluster expand a volume at all?"
# Declare the expandable class we need. Additive, idempotent, and NOT the cluster default. The
# csi-hostpath-driver addon's own class has expansion unset and is addon-manager reconciled, so it
# cannot be patched into shape -- see deploy/apps/storageclass-expandable.yaml.
kubectl apply -f "$here/apps/storageclass-expandable.yaml" | Out-Null
kubectl get storageclass -o custom-columns="NAME:.metadata.name,EXPANDABLE:.allowVolumeExpansion,PROVISIONER:.provisioner"
$expandable = kubectl get storageclass -o jsonpath="{.items[?(@.allowVolumeExpansion==true)].metadata.name}"
if ([string]::IsNullOrWhiteSpace($expandable)) {
  Write-Host "    NO expandable StorageClass on this cluster (the CSI provisioner is missing)." -ForegroundColor Yellow
  Write-Host "    Expect PRECONDITIONS_FAILED - the refusal demo. To get the success path:" -ForegroundColor Yellow
  Write-Host "        minikube stop -p sre ; powershell -File deploy/up.ps1 ; powershell -File deploy/test-step5.ps1 -Recreate -Execute -Yes" -ForegroundColor Yellow
} else {
  Write-Host "    expandable StorageClass(es): $expandable" -ForegroundColor Green
}

if ($Recreate) {
  Say "2b/7  Recreating the PVC (storageClassName is immutable, so this needs a delete)"
  Write-Host "    this DELETES demo/pvc-pressure-demo and its data (a heartbeat file - nothing precious)."
  kubectl -n demo delete deploy/pvc-app --ignore-not-found --wait=true | Out-Null
  kubectl -n demo delete pvc pvc-pressure-demo --ignore-not-found --wait=true | Out-Null
  Write-Host "    deleted"
}

Say "3/7  Making sure the victim app is deployed"
kubectl apply -f "$here/apps/pvc-pressure-demo.yaml" | Out-Null
# WAIT for the claim, do not snapshot it. A CSI provisioner is an external controller: it watches the
# claim, creates the volume and only then binds. Measured on this host, csi-hostpath takes ~15s
# (the 'standard' in-tree provisioner is near-instant, which is why this only showed up after the
# StorageClass change). Reading .status.phase straight after apply reports Pending and proves nothing.
$bound = ""
for ($i = 0; $i -lt 30 -and $bound -ne "Bound"; $i++) {
  $bound = kubectl -n demo get pvc pvc-pressure-demo -o jsonpath="{.status.phase}" 2>$null
  if ($bound -ne "Bound") { Start-Sleep -Seconds 3 }
}
if ($bound -ne "Bound") {
  Write-Host "    PVC is '$bound' after 90s, not Bound." -ForegroundColor Yellow
  kubectl -n demo describe pvc pvc-pressure-demo 2>&1 | Select-Object -Last 8
  Write-Host "    If no provisioner event appears above, the csi-hostpath driver is not running, so" -ForegroundColor Yellow
  Write-Host "    nothing can fulfil a claim on csi-hostpath-expandable. Either bring the CSI addon in" -ForegroundColor Yellow
  Write-Host "    at cluster start (minikube stop -p sre; deploy/up.ps1) or set storageClassName back to" -ForegroundColor Yellow
  Write-Host "    'standard' in deploy/apps/pvc-pressure-demo.yaml and re-run with -Recreate (refusal demo)." -ForegroundColor Yellow
  throw "PVC not Bound - cannot run the Step-5 test"
}
Write-Host "    PVC Bound on $(kubectl -n demo get pvc pvc-pressure-demo -o jsonpath='{.spec.storageClassName}')"
kubectl -n demo rollout status deploy/pvc-app --timeout=120s
$base = [int](kubectl -n demo get pod -l app=pvc-app -o jsonpath='{.items[0].status.containerStatuses[0].restartCount}')
Write-Host "    app is up (restartCount = $base)"
Write-Host "    PVC BEFORE: $(Pvc)" -ForegroundColor Gray

Say "4/7  Injecting a FRESH fault (writes to /data fail with 'No space left')"
kubectl delete -f "$here/chaos/pvc-enospc-iochaos.yaml" --ignore-not-found | Out-Null
Start-Sleep -Seconds 2
kubectl apply -f "$here/chaos/pvc-enospc-iochaos.yaml" | Out-Null
Write-Host "    fault injected"

Say "5/7  Waiting for the app to hit the error and restart (up to ~2.5 min)"
$got = $false
for ($i = 0; $i -lt 18 -and -not $got; $i++) {
  Start-Sleep -Seconds 8
  $rc = [int](kubectl -n demo get pod -l app=pvc-app -o jsonpath='{.items[0].status.containerStatuses[0].restartCount}' 2>$null)
  if ($rc -gt $base) { $got = $true; Write-Host "    app restarted ($base -> $rc) - real signals are now present" }
}
if (-not $got) { Write-Host "    (no restart yet; the ENOSPC log clue may still fire - continuing)" }
Start-Sleep -Seconds 20   # let kube-state-metrics scrape the new restart

Say "6/7  Running the REAL loop, through the policy engine and the approval gate"
$flags = @()
if ($Execute) { $flags += "--execute" }
if ($Yes)     { $flags += "--yes" }
if (-not $Execute) { Write-Host "    plan-only mode: the gate is NOT reached and nothing is changed." -ForegroundColor Gray }
Push-Location $repo
$env:PYTHONPATH = "$repo/src"
python -m agent.run_real_loop @flags
$loopExit = $LASTEXITCODE
Pop-Location
Write-Host "`n    PVC AFTER : $(Pvc)" -ForegroundColor Gray
if ($loopExit -eq 2) { Write-Host "    the loop exited 2: the audit record needs a human (see ESCALATE above)." -ForegroundColor Yellow }

Say "7/7  Cleaning up the fault"
kubectl delete -f "$here/chaos/pvc-enospc-iochaos.yaml" --ignore-not-found | Out-Null
Write-Host "    audit trail: $repo\var\audit\executions.jsonl"

Write-Host "`nPASS looks like ONE of these two, depending on the StorageClass:" -ForegroundColor Green
Write-Host "  (a) expandable SC: 'EXECUTION SUCCEEDED', an approval line naming who said yes," -ForegroundColor Green
Write-Host "      and PVC AFTER showing 2176Mi where PVC BEFORE showed 128Mi." -ForegroundColor Green
Write-Host "  (b) 'standard' only: 'EXECUTION PRECONDITIONS_FAILED' citing allowVolumeExpansion=false," -ForegroundColor Green
Write-Host "      with PVC AFTER unchanged - the runbook refused to act. Also a pass." -ForegroundColor Green
Write-Host "In both cases the Decision must still carry citations and no command field." -ForegroundColor Green
