<#
.SYNOPSIS
    Stop and remove all CLOUDSHIELD test-bed containers.

.EXAMPLE
    .\scripts\down.ps1
#>

$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot

Write-Host ""
Write-Host "=== CLOUDSHIELD test-bed: stopping ===" -ForegroundColor Cyan

Push-Location $repoRoot

try {
    docker compose down --remove-orphans

    if ($LASTEXITCODE -ne 0) {
        throw "docker compose down failed (exit $LASTEXITCODE)"
    }

    Write-Host ""
    Write-Host "=== All containers removed. ===" -ForegroundColor Green
} finally {
    Pop-Location
}
