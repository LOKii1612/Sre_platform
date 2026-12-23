<#
  One-command LIVE test of the Step 3 real detector.
  It: checks the cluster -> deploys the victim app -> injects a fresh ENOSPC fault -> waits for a real
  restart -> runs the real detector loop -> cleans up the fault.
  Usage:  powershell -File deploy/test-step3.ps1
#>
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$repo = Split-Path -Parent $here
$env:Path = [Environment]::GetEnvironmentVariable("Path","Machine") + ";" +
            [Environment]::GetEnvironmentVariable("Path","User")
Remove-Item Env:KUBECONFIG -ErrorAction SilentlyContinue
function Say($m) { Write-Host "`n>>> $m" -ForegroundColor Cyan }

Say "1/6  Checking Docker + the cluster are up"
docker info --format '{{.ServerVersion}}' | Out-Null
if ($LASTEXITCODE -ne 0) { throw "Docker Desktop is not running. Start it, then re-run this script." }
# 'minikube start' is idempotent: starts the cluster if stopped, restores workloads, and repairs the
# kubeconfig port (fixes the 'got X, want Y' stale-endpoint error after a Docker/container restart).
Write-Host "    starting / repairing the cluster (idempotent; ~20-60s)..."
minikube start -p sre | Out-Null
if ($LASTEXITCODE -ne 0) { throw "minikube could not start. Make sure Docker Desktop is fully running, then retry." }
kubectl config use-context sre | Out-Null
Write-Host "    cluster OK"

Say "2/6  Making sure the victim app is deployed"
kubectl apply -f "$here/apps/pvc-pressure-demo.yaml" | Out-Null
kubectl -n demo rollout status deploy/pvc-app --timeout=120s
$base = [int](kubectl -n demo get pod -l app=pvc-app -o jsonpath='{.items[0].status.containerStatuses[0].restartCount}')
Write-Host "    app is up (restartCount = $base)"

Say "3/6  Injecting a FRESH fault (writes to /data fail with 'No space left')"
kubectl delete -f "$here/chaos/pvc-enospc-iochaos.yaml" --ignore-not-found | Out-Null
Start-Sleep -Seconds 2
kubectl apply -f "$here/chaos/pvc-enospc-iochaos.yaml" | Out-Null
Write-Host "    fault injected"

Say "4/6  Waiting for the app to hit the error and restart (up to ~2.5 min)"
$got = $false
for ($i = 0; $i -lt 18 -and -not $got; $i++) {
  Start-Sleep -Seconds 8
  $rc = [int](kubectl -n demo get pod -l app=pvc-app -o jsonpath='{.items[0].status.containerStatuses[0].restartCount}' 2>$null)
  if ($rc -gt $base) { $got = $true; Write-Host "    app restarted ($base -> $rc) - real signals are now present" }
}
if (-not $got) { Write-Host "    (no restart yet; the ENOSPC log clue may still fire - continuing)" }
Start-Sleep -Seconds 20   # let kube-state-metrics scrape the new restart

Say "5/6  Running the REAL detector loop (reads live Prometheus + pod logs; brain = stub)"
Push-Location $repo
$env:PYTHONPATH = "$repo/src"
python -m agent.run_real_loop
Pop-Location

Say "6/6  Cleaning up the fault"
kubectl delete -f "$here/chaos/pvc-enospc-iochaos.yaml" --ignore-not-found | Out-Null

Write-Host "`nPASS looks like: a FINDINGS list (restart and/or ENOSPC), a DIAGNOSIS with a root cause," -ForegroundColor Green
Write-Host "a 'runbook: rb-expand-pvc' line, 'citations [...]', and 'grounding : OK'." -ForegroundColor Green
