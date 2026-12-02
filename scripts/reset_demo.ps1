<#
.SYNOPSIS  Roll back all active CLOUDSHIELD mitigations and restore default rule files.
.EXAMPLE   .\scripts\reset_demo.ps1
#>
$ProgressPreference = 'SilentlyContinue'
$uri = 'http://localhost:8000/api/v1/demo/reset'
try {
    $resp = Invoke-WebRequest -Uri $uri -Method POST -UseBasicParsing -TimeoutSec 10 -ErrorAction Stop
    Write-Host "Reset response:" $resp.Content
} catch {
    Write-Host "ERROR calling $uri : $_"
    exit 1
}
