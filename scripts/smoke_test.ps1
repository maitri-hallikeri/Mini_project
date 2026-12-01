<#
.SYNOPSIS
    CLOUDSHIELD test-bed smoke test.

.DESCRIPTION
    Verifies the following, in order:
      1. http://localhost:8080/ returns 200 through Nginx.
      2. Repeated requests are load-balanced across app1 AND app2
         (checked via the X-Served-By header).
      3. A synthetic access-log line matches the project's NginxLogParser
         exactly (field order, time format, types).
      4. Every line in infra/nginx/logs/access.log parses with NginxLogParser.
      5. Adding a "deny" line to blocklist.conf and reloading Nginx
         produces 403; removing it restores 200.
      6. Stopping app1 still lets requests succeed (failover to app2).
      7. The entire access.log (including upstream-failover retry lines)
         still parses after the failover — this requires the
         $upstream_addr_first map in infra/nginx/nginx.conf.

    Safety: this script only ever talks to localhost / 127.0.0.1 / the
    compose Nginx host.  It never generates traffic to any other target.

.EXAMPLE
    .\scripts\smoke_test.ps1
#>

$ErrorActionPreference = 'Stop'

$repoRoot = Split-Path -Parent $PSScriptRoot
$nginxUrl = 'http://localhost:8080'
$venvPython = Join-Path $repoRoot 'backend\.venv\Scripts\python.exe'
$accessLog = Join-Path $repoRoot 'infra\nginx\logs\access.log'
$blocklistPath = Join-Path $repoRoot 'infra\nginx\dynamic\blocklist.conf'

# Header used to fake a source IP for the deny test (LAB ONLY real_ip module)
$fakeClientIp = '203.0.113.99'

$failures = @()

function Write-Pass([string]$message) {
    Write-Host "  [PASS] $message" -ForegroundColor Green
}

function Write-Fail([string]$message) {
    Write-Host "  [FAIL] $message" -ForegroundColor Red
    $script:failures += $message
}

function Assert([bool]$condition, [string]$message) {
    if ($condition) { Write-Pass $message } else { Write-Fail $message; }
}

# Invoke-WebRequest compatible with PowerShell 5.1 (no -SkipHttpErrorCheck):
# returns the status code even for 4xx/5xx instead of throwing.
function Get-HttpStatusCode {
    param(
        [Parameter(Mandatory)][string]$Uri,
        [hashtable]$Headers = @{},
        [int]$TimeoutSec = 10
    )
    try {
        $response = Invoke-WebRequest -Uri $Uri -Headers $Headers -UseBasicParsing -TimeoutSec $TimeoutSec
        return [int]$response.StatusCode
    } catch {
        # 4xx/5xx land here in PS 5.1
        if ($_.Exception.Response) {
            return [int]$_.Exception.Response.StatusCode
        }
        # Connection-level error
        return 0
    }
}

# Case-insensitive header lookup (uvicorn lowercases, PS may normalise).
function Get-ServedByHeader {
    param($Response)
    if ($null -eq $Response) { return $null }
    foreach ($key in $Response.Headers.Keys) {
        if ("$key" -ieq 'x-served-by') {
            return "$($Response.Headers[$key])"
        }
    }
    return $null
}

function Get-ServedByFromUri {
    param([string]$Uri)
    try {
        $response = Invoke-WebRequest -Uri $Uri -UseBasicParsing -TimeoutSec 10
        return (Get-ServedByHeader $Response)
    } catch {
        return $null
    }
}

Push-Location $repoRoot
try {
    # ----------------------------------------------------------------- #
    # 0. Docker must be running
    # ----------------------------------------------------------------- #
    Write-Host ""
    Write-Host "=== CLOUDSHIELD smoke test ===" -ForegroundColor Cyan
    Write-Host ""

    docker info *> $null
    if ($LASTEXITCODE -ne 0) {
        throw "Docker Desktop is not running.  Start it and re-run scripts\up.ps1."
    }

    # The stack must be up
    $runningCount = (docker compose ps --status running --format json | Measure-Object -Line).Lines
    if ($runningCount -lt 4) {
        throw "Expected 4 running containers, found $runningCount.  Run scripts\up.ps1 first."
    }
    Write-Host "Docker is running and 4 containers are up." -ForegroundColor Green

    # ----------------------------------------------------------------- #
    # 1. Root returns 200 through Nginx
    # ----------------------------------------------------------------- #
    Write-Host ""
    Write-Host "1. Nginx serves http://localhost:8080/ ..." -ForegroundColor Yellow

    $rootStatus = Get-HttpStatusCode -Uri "$nginxUrl/"
    Assert ($rootStatus -eq 200) "GET / returned $rootStatus (expected 200)"

    # ----------------------------------------------------------------- #
    # 2. Both replicas serve traffic (X-Served-By header)
    # ----------------------------------------------------------------- #
    Write-Host ""
    Write-Host "2. Load balancing across app1 and app2 ..." -ForegroundColor Yellow

    $seenServers = @{}
    $allOk = $true
    for ($i = 0; $i -lt 20; $i++) {
        $status = Get-HttpStatusCode -Uri "$nginxUrl/api/items"
        if ($status -ne 200) { $allOk = $false; break }
        $servedBy = Get-ServedByFromUri "$nginxUrl/api/items"
        if ($null -eq $servedBy) { $allOk = $false; break }
        $seenServers[$servedBy] = $true
    }
    Assert $allOk "all 20 requests to /api/items returned 200 with an X-Served-By header"
    Assert ($seenServers.ContainsKey('app1')) "app1 served at least one request"
    Assert ($seenServers.ContainsKey('app2')) "app2 served at least one request"
    $servers = ($seenServers.Keys | Sort-Object) -join ', '
    Write-Host "    Seen servers: $servers"

    # ----------------------------------------------------------------- #
    # 3. Synthetic log line parses with the project parser
    # ----------------------------------------------------------------- #
    Write-Host ""
    Write-Host "3. Synthetic log line matches NginxLogParser ..." -ForegroundColor Yellow

    $env:PYTHONPATH = Join-Path $repoRoot 'backend'

    $parserTest = @'
import sys
from app.modules.traffic_analysis.parser import NginxLogParser

# Line must match the exact format produced by nginx.conf log_format
# cloudshield_combined (see infra/nginx/nginx.conf):
#   $remote_addr - $remote_user [$time_local] "$request" $status
#   $body_bytes_sent "$http_referer" "$http_user_agent"
#   $request_time $upstream_addr
sample = (
    '203.0.113.5 - - [23/Jan/2026:10:00:00 +0000] '
    '"GET /api/items HTTP/1.1" 200 512 "-" "smoke-test/1.0" '
    '0.012 10.0.0.2:8000'
)
rec = NginxLogParser().parse_line(sample)
assert rec is not None, "parser returned None for the sample line"
assert rec.remote_addr == "203.0.113.5"
assert rec.method == "GET"
assert rec.path == "/api/items"
assert rec.status == 200
assert rec.bytes_sent == 512
assert rec.request_time_ms == 12.0
assert rec.upstream == "10.0.0.2:8000"
assert rec.timestamp.year == 2026 and rec.timestamp.month == 1 and rec.timestamp.day == 23
assert rec.timestamp.hour == 10
print("sample line parsed: OK")
'@

    $parserOutput = & $venvPython -c $parserTest 2>&1
    Assert ($LASTEXITCODE -eq 0) "synthetic sample line parses (output: $parserOutput)"

    # ----------------------------------------------------------------- #
    # 4. Every line in access.log parses with the project parser
    # ----------------------------------------------------------------- #
    Write-Host ""
    Write-Host "4. access.log lines parse with NginxLogParser ..." -ForegroundColor Yellow

    # Generate some more traffic first (/, /search, /api/items)
    1..10 | ForEach-Object {
        Get-HttpStatusCode -Uri "$nginxUrl/"        | Out-Null
        Get-HttpStatusCode -Uri "$nginxUrl/api/items" | Out-Null
        Get-HttpStatusCode -Uri "$nginxUrl/search?q=item" | Out-Null
    }
    Start-Sleep -Seconds 3   # give nginx a moment to flush the log

    if (-not (Test-Path $accessLog)) {
        Write-Fail "access.log not found at $accessLog"
    } else {
        $logCheck = @'
import sys
from pathlib import Path

log_path = Path(sys.argv[1])
sys.path.insert(0, sys.argv[2])

from app.modules.traffic_analysis.parser import NginxLogParser

lines = [l for l in log_path.read_text(encoding="utf-8", errors="replace").splitlines() if l.strip()]
assert lines, "access.log contains no lines"

parser = NginxLogParser()
bad = [l for l in lines if parser.parse_line(l) is None]

if bad:
    print(f"UNPARSEABLE ({len(bad)} of {len(lines)}):")
    for l in bad[:5]:
        print("  " + l)
    sys.exit(1)

print(f"all {len(lines)} lines parsed: OK")
'@
        $logOutput = & $venvPython -c $logCheck $accessLog (Join-Path $repoRoot 'backend') 2>&1
        Assert ($LASTEXITCODE -eq 0) "every access.log line parses (output: $logOutput)"
    }

    # ----------------------------------------------------------------- #
    # 5. Deny line blocks a (faked) IP; removal restores 200
    # ----------------------------------------------------------------- #
    Write-Host ""
    Write-Host "5. deny -> 403, restore -> 200 ..." -ForegroundColor Yellow

    $backup = "$blocklistPath.bak"
    Copy-Item $blocklistPath $backup -Force

    try {
        # 5a. Add deny line and reload Nginx
        Add-Content -Path $blocklistPath -Value "deny $fakeClientIp;"

        docker compose exec -T nginx nginx -s reload
        if ($LASTEXITCODE -ne 0) { throw "nginx -s reload failed" }
        Start-Sleep -Seconds 2

        $blockedStatus = Get-HttpStatusCode -Uri "$nginxUrl/" -Headers @{ 'X-Forwarded-For' = $fakeClientIp }
        Assert ($blockedStatus -eq 403) "request with X-Forwarded-For $fakeClientIp returned $blockedStatus (expected 403)"

        # 5b. Restore the blocklist and reload again
        Copy-Item $backup $blocklistPath -Force

        docker compose exec -T nginx nginx -s reload
        if ($LASTEXITCODE -ne 0) { throw "nginx -s reload (restore) failed" }
        Start-Sleep -Seconds 2

        $restoredStatus = Get-HttpStatusCode -Uri "$nginxUrl/" -Headers @{ 'X-Forwarded-For' = $fakeClientIp }
        Assert ($restoredStatus -eq 200) "after restore, request returned $restoredStatus (expected 200)"
    } finally {
        # Always restore the original file, even on failure
        if (Test-Path $backup) {
            Copy-Item $backup $blocklistPath -Force
            Remove-Item $backup -Force
        }
    }

    # ----------------------------------------------------------------- #
    # 6. Stopping app1 still lets requests succeed (failover)
    # ----------------------------------------------------------------- #
    Write-Host ""
    Write-Host "6. Failover: stop app1, requests still succeed ..." -ForegroundColor Yellow

    docker compose stop app1
    if ($LASTEXITCODE -ne 0) { throw "docker compose stop app1 failed" }
    Start-Sleep -Seconds 3   # let nginx notice and mark app1 down

    $okCount = 0
    $servedOnly = $true
    for ($i = 0; $i -lt 5; $i++) {
        $status = Get-HttpStatusCode -Uri "$nginxUrl/api/items" -TimeoutSec 15
        if ($status -eq 200) { $okCount++ }
        $servedBy = Get-ServedByFromUri "$nginxUrl/api/items"
        if ($servedBy -ne 'app2') { $servedOnly = $false }
    }
    Assert ($okCount -eq 5) "all 5 requests succeeded with app1 stopped (got $okCount/5)"
    Assert $servedOnly "every surviving request was served by app2"

    # Bring app1 back so the stack is whole at the end of the test
    docker compose start app1
    if ($LASTEXITCODE -ne 0) { throw "docker compose start app1 failed" }
    Start-Sleep -Seconds 5

    # ----------------------------------------------------------------- #
    # 7. Re-parse the ENTIRE access log (including failover lines).
    #    This only passes because nginx.conf maps $upstream_addr to its
    #    first address: retry lines would otherwise hold
    #    "app1:8000, app2:8000" (comma + space) and be dropped by the parser.
    # ----------------------------------------------------------------- #
    Write-Host ""
    Write-Host "7. Re-parse entire access.log (failover lines included) ..." -ForegroundColor Yellow

    # Generate a few more requests so post-restart traffic is logged too
    1..5 | ForEach-Object { Get-HttpStatusCode -Uri "$nginxUrl/api/items" | Out-Null }
    Start-Sleep -Seconds 3

    $logCheck2 = @'
import sys
from pathlib import Path

log_path = Path(sys.argv[1])
sys.path.insert(0, sys.argv[2])

from app.modules.traffic_analysis.parser import NginxLogParser

lines = [l for l in log_path.read_text(encoding="utf-8", errors="replace").splitlines() if l.strip()]
assert lines, "access.log contains no lines"

parser = NginxLogParser()
bad = [l for l in lines if parser.parse_line(l) is None]

if bad:
    print(f"UNPARSEABLE ({len(bad)} of {len(lines)}):")
    for l in bad[:5]:
        print("  " + l)
    sys.exit(1)

failover = [l for l in lines if " 0.000 " not in l and "app1:8000" in l]
print(f"all {len(lines)} lines parsed (incl. {len(failover)} app1-upstream lines): OK")
'@
    $logOutput2 = & $venvPython -c $logCheck2 $accessLog (Join-Path $repoRoot 'backend') 2>&1
    Assert ($LASTEXITCODE -eq 0) "every access.log line still parses after failover (output: $logOutput2)"

    # ----------------------------------------------------------------- #
    # Summary
    # ----------------------------------------------------------------- #
    Write-Host ""
    if ($failures.Count -eq 0) {
        Write-Host "=== SMOKE TEST PASSED ===" -ForegroundColor Green
        Write-Host ""
        exit 0
    } else {
        Write-Host "=== SMOKE TEST FAILED ($($failures.Count) failures) ===" -ForegroundColor Red
        foreach ($f in $failures) { Write-Host "  - $f" -ForegroundColor Red }
        Write-Host ""
        exit 1
    }
} finally {
    Pop-Location
}
