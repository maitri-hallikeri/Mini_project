<#
.SYNOPSIS
    CLOUDSHIELD interactive demo launcher and presenter menu.
.EXAMPLE
    .\scripts\demo.ps1
#>

$ProgressPreference = 'SilentlyContinue'
$ErrorActionPreference = 'Continue'
$repoRoot = Split-Path -Parent $PSScriptRoot
$backendBase = 'http://localhost:8000/api/v1'
$python = Join-Path $repoRoot 'backend\.venv\Scripts\python.exe'
$trafficScript = Join-Path $repoRoot 'scripts\demo_traffic.py'
$resultsDir = Join-Path $repoRoot 'results'

function Api([string]$path, [string]$method = 'GET', [string]$body = $null) {
    $params = @{ Uri = "$backendBase$path"; UseBasicParsing = $true; TimeoutSec = 10 }
    if ($method -ne 'GET') {
        $params.Method = $method
        if ($body) { $params.Body = $body; $params.ContentType = 'application/json' }
    }
    try { (Invoke-WebRequest @params).Content | ConvertFrom-Json }
    catch { $null }
}

function Step([string]$msg) { Write-Host "  >> $msg" -ForegroundColor Cyan }
function Info([string]$msg) { Write-Host "  $msg" -ForegroundColor Gray }

# ---- 1. Ensure stack is running --------------------------------------------------------------------------------------------
Write-Host ""
Write-Host "=== CLOUDSHIELD Demo ===" -ForegroundColor Cyan
$health = Api '/health'
if (-not $health) {
    Write-Host "Stack not running -- starting it now..." -ForegroundColor Yellow
    & "$PSScriptRoot\up.ps1"
    Start-Sleep -Seconds 10
}

# ---- 2. Reset to clean state --------------------------------------------------------------------------------------------------
Step "Resetting to clean state..."
& "$PSScriptRoot\reset_demo.ps1" -ClearHistory
Start-Sleep -Seconds 2

# ---- 3. Enable protection --------------------------------------------------------------------------------------------------------
Step "Enabling protection..."
Api '/demo/protection' 'POST' '{"enabled":true}' | Out-Null

# ---- 4. Start frontend dev server if 5173 is not listening --------------------------------------
$port5173 = $null
try { $port5173 = (Get-NetTCPConnection -LocalPort 5173 -State Listen -ErrorAction SilentlyContinue) } catch {}
if (-not $port5173) {
    Step "Starting frontend dev server (new window)..."
    $frontendDir = Join-Path $repoRoot 'frontend'
    Start-Process powershell -ArgumentList "-NoProfile -Command `"cd '$frontendDir'; npm run dev`""
    Start-Sleep -Seconds 4
}

# ---- 5. Open dashboard --------------------------------------------------------------------------------------------------------------
Step "Opening dashboard in browser..."
Start-Process 'http://localhost:5173/#/dashboard'
Start-Sleep -Seconds 1

# ---- Helpers ------------------------------------------------------------------------------------------------------------------------------------
function Show-Results {
    Write-Host ""
    Write-Host "--- Incidents ---" -ForegroundColor Cyan
    $incs = Api '/incidents'
    if (-not $incs -or $incs.Count -eq 0) { Info "(none)"; return }
    foreach ($i in $incs) {
        Write-Host ("  [{0}] {1} | level {2} | score {3}" -f $i.status, $i.scenario, $i.peak_risk_level, $i.peak_score)
        if ($i.detection_latency_s)  { Info "    Detection latency : $($i.detection_latency_s) s" }
        if ($i.mitigation_latency_s) { Info "    Mitigation latency: $($i.mitigation_latency_s) s" }
        if ($i.recovery_time_s)      { Info "    Recovery time     : $($i.recovery_time_s) s" }
    }
    Write-Host ""
    Write-Host "--- Metrics Summary ---" -ForegroundColor Cyan
    $m = Api '/metrics/summary'
    if ($m) {
        $rows = @(
            @("Incidents",        $m.incident_count),
            @("Detection latency",$m.detection_latency_s),
            @("Mitigation latency",$m.mitigation_latency_s),
            @("Recovery time",    $m.recovery_time_s),
            @("Availability",     $m.availability_pct),
            @("Legit success rate",$m.legit_success_rate_pct)
        )
        foreach ($row in $rows) {
            $val = if ($null -ne $row[1]) { $row[1] } else { '-' }
            Write-Host ("  {0,-24} {1}" -f ($row[0] + ':'), $val)
        }
    }
    Write-Host ""
}

function Download-Report {
    if (-not (Test-Path $resultsDir)) { New-Item -ItemType Directory -Path $resultsDir | Out-Null }
    $url = "$backendBase/incidents/latest/report.pdf"
    $dest = Join-Path $resultsDir ("report-" + (Get-Date -Format 'yyyyMMdd-HHmmss') + ".pdf")
    try {
        Invoke-WebRequest -Uri $url -OutFile $dest -UseBasicParsing -TimeoutSec 15 -ErrorAction Stop
        Write-Host "  PDF saved: $dest" -ForegroundColor Green
        Start-Process $dest
    } catch {
        Write-Host "  Report not available yet (endpoint returned an error or 404)." -ForegroundColor Yellow
    }
}

function Run-AutoStory {
    Write-Host ""
    Write-Host "=== Auto Story Mode ===" -ForegroundColor Cyan
    Write-Host "Phase 1: Normal traffic (30 s warmup)."
    Info "TALKING POINT: The baseline is learning. Risk stays LOW/MEDIUM. Watch the Traffic chart."
    Read-Host "  Press Enter to start normal traffic"
    & $python $trafficScript --warmup 30 --duration 0 --cooldown 0

    Write-Host ""
    Write-Host "Phase 2: Attack traffic."
    Info "TALKING POINT: 3 attacker IPs hammer /search. Watch the Risk Timeline go HIGH."
    Info "                Mitigation fires in ~5?18 s. The Traffic chart shows the blocked/s line."
    Read-Host "  Press Enter to start attack"
    & $python $trafficScript

    Write-Host ""
    Write-Host "Phase 3: Fail app1."
    Info "TALKING POINT: app1 container stops. Recovery Runner detects 3 failures, marks RESTARTING."
    Info "               Nginx passive failover keeps requests succeeding via app2."
    Read-Host "  Press Enter to fail app1"
    docker stop app1 | Out-Null

    Write-Host ""
    Write-Host "Phase 4: Cooldown -- wait for recovery and rollback."
    Info "TALKING POINT: Recovery Runner restarts app1 (Docker SDK). After 2 healthy checks, restored."
    Info "               Calm-window rollback clears mitigation rules after 3 consecutive LOW windows."
    Read-Host "  Press Enter to continue (wait ~30 s before pressing)"

    Show-Results
    Write-Host ""
    Write-Host "Auto story complete." -ForegroundColor Green
}

# ---- Menu loop --------------------------------------------------------------------------------------------------------------------------------
Write-Host ""
Write-Host "Dashboard: http://localhost:5173/#/dashboard" -ForegroundColor Cyan
Write-Host ""

while ($true) {
    Write-Host "--- Menu ---"
    Write-Host " [1] Normal traffic (30 s)         WATCH: Traffic chart, risk stays LOW/MEDIUM"
    Write-Host " [2] Attack (full run)              WATCH: Risk goes HIGH, mitigations table, blocked/s"
    Write-Host " [3] Make app1 unhealthy            WATCH: Replicas panel, then auto-restart"
    Write-Host " [4] Recover app1                   WATCH: Replicas back to HEALTHY"
    Write-Host " [5] Hard-kill app1 (docker stop)   WATCH: Recovery Runner kicks in"
    Write-Host " [6] Show results                   Incident table + metrics summary in terminal"
    Write-Host " [7] Download PDF report            Saves to results\ and opens it"
    Write-Host " [8] Reset                          Rolls back all rules, clears history"
    Write-Host " [A] Auto story                     Full narrative, pause-between-phases"
    Write-Host " [Q] Quit"
    Write-Host ""
    $choice = Read-Host "Choice"

    switch ($choice.Trim().ToUpper()) {
        '1' {
            Step "Running 30 s of normal traffic..."
            Info "WATCH: Traffic chart fills in. Risk should stay LOW or MEDIUM."
            & $python $trafficScript --warmup 30 --duration 0 --cooldown 0
        }
        '2' {
            Step "Running full attack scenario..."
            Info "WATCH: Risk Timeline goes HIGH/CRITICAL. Mitigations table shows ACTIVE rules."
            Info "       Blocked/s line rises in the Traffic chart."
            & $python $trafficScript
        }
        '3' {
            Step "Posting to /demo/replicas/app1/fail..."
            Info "WATCH: Replicas panel -- app1 goes UNHEALTHY within ~6 s, then RESTARTING."
            Api '/demo/replicas/app1/fail' 'POST' | Out-Null
            Write-Host "  Done." -ForegroundColor Green
        }
        '4' {
            Step "Posting to /demo/replicas/app1/recover..."
            Info "WATCH: app1 health returns 200. After 2 probes it shows HEALTHY again."
            Api '/demo/replicas/app1/recover' 'POST' | Out-Null
            Write-Host "  Done." -ForegroundColor Green
        }
        '5' {
            Step "Hard-stopping app1 container..."
            Info "WATCH: Recovery Runner detects 3 consecutive failures, restarts via Docker SDK."
            docker stop app1 | Out-Null
            Write-Host "  Container stopped." -ForegroundColor Yellow
        }
        '6' { Show-Results }
        '7' { Download-Report }
        '8' {
            Step "Resetting..."
            Api '/demo/protection' 'POST' '{"enabled":true}' | Out-Null
            & "$PSScriptRoot\reset_demo.ps1" -ClearHistory
        }
        'A' { Run-AutoStory }
        'Q' { Write-Host "Bye."; break }
        default { Write-Host "  Unknown option." -ForegroundColor Yellow }
    }
    Write-Host ""
}
