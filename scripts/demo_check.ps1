<#
.SYNOPSIS
    CLOUDSHIELD pre-demo preflight check.
    Prints PASS or FAIL per item, then READY or NOT READY.
.EXAMPLE
    .\scripts\demo_check.ps1
#>

$ProgressPreference = 'SilentlyContinue'
$repoRoot = Split-Path -Parent $PSScriptRoot
$failures = 0

function Check([string]$label, [scriptblock]$test, [string]$fix) {
    try {
        $ok = & $test
    } catch {
        $ok = $false
    }
    if ($ok) {
        Write-Host "  PASS  $label" -ForegroundColor Green
    } else {
        Write-Host "  FAIL  $label" -ForegroundColor Red
        Write-Host "        FIX: $fix" -ForegroundColor Yellow
        $script:failures++
    }
}

Write-Host ""
Write-Host "=== CLOUDSHIELD pre-demo preflight ===" -ForegroundColor Cyan
Write-Host ""

# 1. Docker running
Check "Docker daemon running" {
    $null = docker info 2>$null
    $LASTEXITCODE -eq 0
} "Start Docker Desktop and wait for the whale icon in the system tray."

# 2. Four containers up and healthy
Check "All 4 containers up and healthy" {
    $ps = docker compose -f "$repoRoot\docker-compose.yml" ps --format json 2>$null | ConvertFrom-Json
    if (-not $ps) { return $false }
    $expected = @('app1','app2','nginx','backend')
    foreach ($name in $expected) {
        $c = $ps | Where-Object { $_.Name -eq $name }
        if (-not $c -or $c.Health -ne 'healthy') { return $false }
    }
    $true
} "Run: .\scripts\up.ps1   (then wait ~30 s)"

# 3. Backend /health
Check "Backend /api/v1/health returns 200" {
    $r = Invoke-WebRequest -Uri 'http://localhost:8000/api/v1/health' -UseBasicParsing -TimeoutSec 5
    $r.StatusCode -eq 200
} "Run: .\scripts\up.ps1"

# 4. Protection enabled
Check "Protection is ON (GET /demo/protection)" {
    $r = Invoke-WebRequest -Uri 'http://localhost:8000/api/v1/demo/protection' -UseBasicParsing -TimeoutSec 5
    ($r.Content | ConvertFrom-Json).protection_enabled -eq $true
} "Run: Invoke-WebRequest -Uri 'http://localhost:8000/api/v1/demo/protection' -Method POST -Body '{`"enabled`":true}' -ContentType 'application/json' -UseBasicParsing"

# 5. upstream.conf has no "down"
Check "upstream.conf has no 'down' entries" {
    $f = Join-Path $repoRoot 'infra\nginx\dynamic\upstream.conf'
    if (-not (Test-Path $f)) { return $true }
    -not (Select-String -Path $f -Pattern '\bdown\b' -Quiet)
} "Run: .\scripts\reset_demo.ps1 -ClearHistory"

# 6. rate_limits.conf has no location block
Check "rate_limits.conf has no active location blocks" {
    $f = Join-Path $repoRoot 'infra\nginx\dynamic\rate_limits.conf'
    if (-not (Test-Path $f)) { return $true }
    -not (Select-String -Path $f -Pattern '^\s*location\s' -Quiet)
} "Run: .\scripts\reset_demo.ps1 -ClearHistory"

# 7. ip_rate_map.conf has no IP lines
Check "ip_rate_map.conf has no active IP entries" {
    $f = Join-Path $repoRoot 'infra\nginx\dynamic\ip_rate_map.conf'
    if (-not (Test-Path $f)) { return $true }
    -not (Select-String -Path $f -Pattern '^\s*"[\d\.:]+"\s+\$remote_addr' -Quiet)
} "Run: .\scripts\reset_demo.ps1 -ClearHistory"

# 8. Both replicas HEALTHY
Check "Both replicas show HEALTHY" {
    $r = Invoke-WebRequest -Uri 'http://localhost:8000/api/v1/replicas' -UseBasicParsing -TimeoutSec 5
    $reps = $r.Content | ConvertFrom-Json
    if ($reps.Count -lt 2) { return $false }
    ($reps | Where-Object { $_.status -ne 'HEALTHY' }).Count -eq 0
} "Run: .\scripts\reset_demo.ps1 -ClearHistory"

# 9. Incidents empty
Check "No open incidents (clean slate)" {
    $r = Invoke-WebRequest -Uri 'http://localhost:8000/api/v1/incidents' -UseBasicParsing -TimeoutSec 5
    ($r.Content | ConvertFrom-Json).Count -eq 0
} "Run: .\scripts\reset_demo.ps1 -ClearHistory"

# 10. Dashboard on 5173
Check "Dashboard answers on http://localhost:5173" {
    $r = Invoke-WebRequest -Uri 'http://localhost:5173' -UseBasicParsing -TimeoutSec 5
    $r.StatusCode -eq 200
} "In a new terminal run: cd frontend; npm run dev"

# 11. access.log exists
Check "Nginx access.log exists" {
    Test-Path (Join-Path $repoRoot 'infra\nginx\logs\access.log')
} "Start the stack: .\scripts\up.ps1   (nginx creates the log on first request)"

Write-Host ""
if ($failures -eq 0) {
    Write-Host "READY — all checks passed. You can start the demo." -ForegroundColor Green
} else {
    Write-Host "NOT READY — $failures check(s) failed. Fix the items above, then re-run this script." -ForegroundColor Red
}
Write-Host ""
