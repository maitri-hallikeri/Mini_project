<#
.SYNOPSIS  Roll back all active CLOUDSHIELD mitigations, restore Nginx upstream, and start any stopped replicas.
.PARAMETER ClearHistory  Also delete all rows from mitigations, audit, risk and window tables.
.EXAMPLE   .\scripts\reset_demo.ps1
.EXAMPLE   .\scripts\reset_demo.ps1 -ClearHistory
#>
param([switch]$ClearHistory)
$ProgressPreference = 'SilentlyContinue'
$uri = "http://localhost:8000/api/v1/demo/reset?clear_history=$($ClearHistory.IsPresent.ToString().ToLower())"
try {
    $resp = Invoke-WebRequest -Uri $uri -Method POST -UseBasicParsing -TimeoutSec 15 -ErrorAction Stop
    Write-Host "Reset response:" $resp.Content
} catch {
    Write-Host "ERROR calling $uri : $_"
    exit 1
}
