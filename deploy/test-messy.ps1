<#
  TEMPORARY "messy incident" demo for an impressive real-LLM run.
  Stages TWO problems at once:
    * REAL incident : pvc-app crashing on ENOSPC (storage) -> restarts
    * RED HERRING   : noisy-app pinning a full CPU core (loud, but not failing)
  Then runs the real detector + agent. A good diagnosis fingers STORAGE as the root cause, dismisses the
  CPU spike as unrelated load, and cites only the storage/restart evidence.

  Set SRE_NARRATOR=claude (and your key) in .env first, or you'll get the free stub.
  Usage:  powershell -File deploy/test-messy.ps1
#>
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$repo = Split-Path -Parent $here
$env:Path = [Environment]::GetEnvironmentVariable("Path","Machine") + ";" +
            [Environment]::GetEnvironmentVariable("Path","User")
Remove-Item Env:KUBECONFIG -ErrorAction SilentlyContinue
function Say($m) { Write-Host "`n>>> $m" -ForegroundColor Cyan }

# Warn if the run will be the free stub rather than the real LLM.
$envfile = Join-Path $repo ".env"
if (-not (Test-Path $envfile) -or -not (Select-String -Path $envfile -Pattern '^\s*SRE_NARRATOR\s*=\s*claude' -Quiet)) {
  Write-Host "NOTE: .env is not set to SRE_NARRATOR=claude -> this run uses the FREE STUB (no reasoning)." -ForegroundColor Yellow
  Write-Host "      Set SRE_NARRATOR=claude + your key in .env for the real, impressive run.`n" -ForegroundColor Yellow
}

Say "1/6  Ensuring the cluster is up"
docker info --format '{{.ServerVersion}}' | Out-Null
if ($LASTEXITCODE -ne 0) { throw "Docker Desktop is not running. Start it (wait for 'Running'), then re-run." }
# 'minikube start' is idempotent: it starts the cluster if stopped, brings back all workloads, AND
# repairs the kubeconfig port (fixes the 'got X, want Y' stale-endpoint error).
Write-Host "    starting / repairing the cluster (idempotent; ~20-60s)..."
minikube start -p sre | Out-Null
if ($LASTEXITCODE -ne 0) { throw "minikube could not start. Make sure Docker Desktop is fully running, then retry." }
kubectl config use-context sre | Out-Null
Write-Host "    cluster OK"

Say "2/6  Deploying the victim app + the noisy red herring"
kubectl apply -f "$here/apps/pvc-pressure-demo.yaml" | Out-Null
kubectl apply -f "$here/apps/noisy-neighbor.yaml" | Out-Null
kubectl -n demo rollout status deploy/pvc-app  --timeout=120s
kubectl -n demo rollout status deploy/noisy-app --timeout=120s
$base = [int](kubectl -n demo get pod -l app=pvc-app -o jsonpath='{.items[0].status.containerStatuses[0].restartCount}')

Say "3/6  Injecting the REAL fault (ENOSPC on pvc-app writes)"
kubectl delete -f "$here/chaos/pvc-enospc-iochaos.yaml" --ignore-not-found | Out-Null
Start-Sleep -Seconds 2
kubectl apply -f "$here/chaos/pvc-enospc-iochaos.yaml" | Out-Null

Say "4/6  Waiting for BOTH signals: a pvc-app restart AND the noisy CPU to ramp (up to ~2.5 min)"
$cpuPromql = [uri]::EscapeDataString('sum(rate(container_cpu_usage_seconds_total{namespace="demo",pod=~"noisy-app.*"}[3m]))')
$cpuPath = "/api/v1/namespaces/monitoring/services/monitoring-kube-prometheus-prometheus:9090/proxy/api/v1/query?query=$cpuPromql"
$restarted = $false; $cpuHot = $false
for ($i = 0; $i -lt 18 -and -not ($restarted -and $cpuHot); $i++) {
  Start-Sleep -Seconds 9
  $rc = [int](kubectl -n demo get pod -l app=pvc-app -o jsonpath='{.items[0].status.containerStatuses[0].restartCount}' 2>$null)
  if ($rc -gt $base) { $restarted = $true }
  try {
    $r = kubectl get --raw $cpuPath 2>$null | ConvertFrom-Json
    if ($r.data.result.Count -gt 0 -and [double]$r.data.result[0].value[1] -gt 0.5) { $cpuHot = $true }
  } catch {}
}
Write-Host ("    restart seen: {0}   noisy CPU hot: {1}" -f $restarted, $cpuHot)
Start-Sleep -Seconds 15   # let kube-state-metrics scrape the restart

Say "5/6  Running the detector + agent on the messy, LIVE incident"
Push-Location $repo
$env:PYTHONPATH = "$repo/src"
python -m agent.run_real_loop
Pop-Location

Say "6/6  Cleaning up (removing fault + the temporary noisy-app)"
kubectl delete -f "$here/chaos/pvc-enospc-iochaos.yaml" --ignore-not-found | Out-Null
kubectl delete -f "$here/apps/noisy-neighbor.yaml" --ignore-not-found | Out-Null

Write-Host "`nWHAT GREAT LOOKS LIKE: 3 FINDINGS (restart + ENOSPC on pvc-app, high CPU on noisy-app)," -ForegroundColor Green
Write-Host "but the DIAGNOSIS names STORAGE as root cause, DISMISSES the CPU as unrelated load, and" -ForegroundColor Green
Write-Host "cites only the storage/restart findings. That is reasoning a simple rule cannot do." -ForegroundColor Green
