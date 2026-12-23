<#
  Tear down the Phase-1 cluster (Minikube, ADR-0002). Default: delete the profile (fast, clean).
  -Stop instead just stops it (keeps state, frees CPU/RAM).
  Usage:  powershell -File deploy/down.ps1 [-Stop]
#>
param([switch]$Stop)
$ErrorActionPreference = "Stop"
$env:Path = [Environment]::GetEnvironmentVariable("Path","Machine") + ";" +
            [Environment]::GetEnvironmentVariable("Path","User")
$PROFILE_NAME = "sre"
if ($Stop) {
  minikube stop -p $PROFILE_NAME
  Write-Host "Stopped '$PROFILE_NAME' (state kept). Restart with deploy/up.ps1."
} else {
  minikube delete -p $PROFILE_NAME
  Write-Host "Deleted '$PROFILE_NAME'. Recreate with deploy/up.ps1."
}
