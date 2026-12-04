<#
.SYNOPSIS
    Build images and start the CLOUDSHIELD test-bed.

.DESCRIPTION
    Runs "docker compose up --build -d" from the repo root and tails logs
    briefly so you can see that all containers start cleanly.

.EXAMPLE
    .\scripts\up.ps1
#>

$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot

Write-Host ""
Write-Host "=== CLOUDSHIELD test-bed: starting ===" -ForegroundColor Cyan
Write-Host "Repo root: $repoRoot"
Write-Host ""

Push-Location $repoRoot

try {
    # Truncate the access log so the new session starts clean.
    $accessLog = Join-Path $repoRoot 'infra\nginx\logs\access.log'
    if (Test-Path $accessLog) {
        Clear-Content -Path $accessLog
        Write-Host "Truncated $accessLog"
    }

    # Build images and start all services detached
    docker compose up --build -d

    if ($LASTEXITCODE -ne 0) {
        throw "docker compose up failed (exit $LASTEXITCODE)"
    }

    Write-Host ""
    Write-Host "Waiting 10 s for containers to reach ready state..." -ForegroundColor Yellow
    Start-Sleep -Seconds 10

    # Show current container state
    docker compose ps

    Write-Host ""
    Write-Host "=== All services started. Run scripts\smoke_test.ps1 to verify. ===" -ForegroundColor Green
} finally {
    Pop-Location
}
