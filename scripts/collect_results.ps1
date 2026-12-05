<#
.SYNOPSIS
    Collect demo results from the CLOUDSHIELD backend and write them to results\run-<timestamp>.txt.
.EXAMPLE
    .\scripts\collect_results.ps1
#>

$ProgressPreference = 'SilentlyContinue'
$repoRoot = Split-Path -Parent $PSScriptRoot
$backendBase = 'http://localhost:8000/api/v1'
$resultsDir = Join-Path $repoRoot 'results'
$timestamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$outFile = Join-Path $resultsDir "run-$timestamp.txt"

function Api([string]$path) {
    try { (Invoke-WebRequest -Uri "$backendBase$path" -UseBasicParsing -TimeoutSec 10).Content | ConvertFrom-Json }
    catch { $null }
}

function Fmt([object]$v, [string]$unit = '') {
    if ($null -eq $v) { return '-' }
    if ($unit) { return "$v $unit" }
    return "$v"
}

$lines = [System.Collections.Generic.List[string]]::new()

function Out([string]$s) {
    Write-Host $s
    $lines.Add($s)
}

Out ""
Out "========================================================"
Out "  CLOUDSHIELD Demo Results -- $timestamp"
Out "========================================================"
Out ""

# ---- Metrics summary --------------------------------------------------------------------------------------------------------------------
$m = Api '/metrics/summary'
Out "--- Metrics Summary ---"
if ($m) {
    Out ("  Incident count      : " + (Fmt $m.incident_count))
    Out ("  Detection latency   : " + (Fmt $m.detection_latency_s 's'))
    Out ("  Mitigation latency  : " + (Fmt $m.mitigation_latency_s 's'))
    Out ("  Recovery time       : " + (Fmt $m.recovery_time_s 's'))
    Out ("  Availability        : " + (Fmt $m.availability_pct '%'))
    Out ("  Legit success rate  : " + (Fmt $m.legit_success_rate_pct '%'))
} else {
    Out "  (backend unreachable)"
}
Out ""

# ---- Incidents --------------------------------------------------------------------------------------------------------------------------------
$incs = Api '/incidents'
Out "--- Incidents ---"
if (-not $incs -or $incs.Count -eq 0) {
    Out "  (none)"
} else {
    foreach ($i in $incs) {
        Out ("  ID       : " + $i.id)
        Out ("  Status   : " + $i.status + "  |  Scenario: " + $i.scenario)
        Out ("  Peak     : " + $i.peak_risk_level + "  score " + (Fmt $i.peak_score))
        Out ("  Attack   : " + (Fmt $i.attack_start))
        Out ("  Detected : " + (Fmt $i.detected_at) + "  (+" + (Fmt $i.detection_latency_s 's') + " from attack start)")
        Out ("  Mitigated: " + (Fmt $i.mitigated_at) + "  (+" + (Fmt $i.mitigation_latency_s 's') + " from detect)")
        Out ("  Recovered: " + (Fmt $i.recovered_at) + "  (+" + (Fmt $i.recovery_time_s 's') + " from detect)")
        Out ("  Requests : total=" + (Fmt $i.total_requests) + "  ok=" + (Fmt $i.ok_requests) + "  legit_total=" + (Fmt $i.legit_total) + "  legit_ok=" + (Fmt $i.legit_ok))
        Out ("  Offenders: " + (($i.offending_ips -join ', ') -replace '^$','(none)'))
        Out ""
    }
}

# ---- Replica events ----------------------------------------------------------------------------------------------------------------------
$events = Api '/replicas/events?limit=50'
Out "--- Replica Event Timeline (newest first) ---"
if (-not $events -or $events.Count -eq 0) {
    Out "  (none)"
} else {
    foreach ($e in $events) {
        $evType = if ($e.details -and $e.details.event) { $e.details.event } else { $e.action }
        $ok = if ($e.success) { 'OK' } else { 'FAIL' }
        Out ("  " + $e.timestamp + "  " + $e.replica_id + "  " + $evType + "  " + $ok)
    }
}
Out ""
Out "========================================================"
Out ""

# ---- Write to file --------------------------------------------------------------------------------------------------------------------------
if (-not (Test-Path $resultsDir)) { New-Item -ItemType Directory -Path $resultsDir | Out-Null }
$lines | Set-Content -Path $outFile -Encoding UTF8
Write-Host "Results written to: $outFile" -ForegroundColor Green
