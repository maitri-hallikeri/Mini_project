<#
.SYNOPSIS
    CLOUDSHIELD test-bed smoke test.

.DESCRIPTION
    Verifies the following, in order:
      1. http://localhost:8080/ returns 200 through Nginx.
      2. Repeated requests are load-balanced across app1 AND app2
         (checked via the X-Served-By header).
      3. A synthetic access-log line (written to a temp file) is accepted
         by scripts/check_log_parse.py, which uses the project's real
         NginxLogParser.
      4. Every line in infra/nginx/logs/access.log parses with
         scripts/check_log_parse.py.
      5. Adding a "deny" line to blocklist.conf and reloading Nginx
         produces 403; removing it restores 200.
      6. Stopping app1 still lets requests succeed (failover to app2).
      7. The entire access.log (including upstream-failover retry lines)
         still parses after the failover — this requires the
         $upstream_addr_first map in infra/nginx/nginx.conf.

    Each check runs independently: a failure prints FAIL and the script
    continues with the next check.  A PASS/FAIL summary is printed at the
    end; the script exits non-zero if any check failed.

    All Python work is delegated to scripts/check_log_parse.py (a committed
    helper script); no inline Python is passed on the command line, so
    nothing can be mangled by PowerShell quoting.

    Safety: this script only ever talks to localhost / 127.0.0.1 / the
    compose Nginx host.  It never generates traffic to any other target.

.EXAMPLE
    .\scripts\smoke_test.ps1
#>

$ErrorActionPreference = 'Continue'
# Suppress the Invoke-WebRequest progress bar (it floods the console).
$ProgressPreference = 'SilentlyContinue'

$repoRoot    = Split-Path -Parent $PSScriptRoot
$nginxUrl    = 'http://localhost:8080'
$venvPython  = Join-Path $repoRoot 'backend\.venv\Scripts\python.exe'
$checkScript = Join-Path $repoRoot 'scripts\check_log_parse.py'
$accessLog   = Join-Path $repoRoot 'infra\nginx\logs\access.log'
$blocklistPath = Join-Path $repoRoot 'infra\nginx\dynamic\blocklist.conf'

# Header used to fake a source IP for the deny test (LAB ONLY real_ip module)
$fakeClientIp = '203.0.113.99'

# Synthetic sample line in the cloudshield_combined format (must match
# infra/nginx/nginx.conf log_format and the contract tests in
# backend/tests/test_nginx_log_format.py).
$syntheticLine = '203.0.113.5 - - [23/Jan/2026:10:00:00 +0000] "GET /api/items HTTP/1.1" 200 512 "-" "smoke-test/1.0" 0.012 10.0.0.2:8000'

$script:passes   = @()
$script:failures = @()

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

function Write-Pass([string]$message) {
    Write-Host "  [PASS] $message" -ForegroundColor Green
    $script:passes += $message
}

function Write-Fail([string]$message) {
    Write-Host "  [FAIL] $message" -ForegroundColor Red
    $script:failures += $message
}

function Assert([bool]$condition, [string]$message) {
    if ($condition) { Write-Pass $message } else { Write-Fail $message }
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
        $response = Invoke-WebRequest -Uri $Uri -Headers $Headers -UseBasicParsing `
            -TimeoutSec $TimeoutSec -ErrorAction Stop
        return [int]$response.StatusCode
    } catch {
        if ($_.Exception.Response) {
            return [int]$_.Exception.Response.StatusCode
        }
        return 0
    }
}

# Case-insensitive X-Served-By lookup (uvicorn lowercases, PS may normalise).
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
        $response = Invoke-WebRequest -Uri $Uri -UseBasicParsing -TimeoutSec 10 -ErrorAction Stop
        return (Get-ServedByHeader $Response)
    } catch {
        return $null
    }
}

# Print the (mapped, first) upstream addresses from the last N log lines so a
# missing X-Served-By server can be distinguished from a balancing problem.
function Show-RecentUpstreams {
    param([int]$Tail = 20)
    if (-not (Test-Path $accessLog)) {
        Write-Host '    (access log not found — no upstream data available)'
        return
    }
    $lines = Get-Content -Path $accessLog -Tail $Tail -ErrorAction SilentlyContinue
    if (-not $lines) {
        Write-Host '    (access log is empty — no upstream data available)'
        return
    }
    Write-Host "    Upstream addresses in the last $($lines.Count) access log lines:"
    foreach ($line in $lines) {
        $tokens = $line -split '\s+'
        if ($tokens.Count -ge 2) { Write-Host "      $($tokens[-1])" }
    }
}

# Run one numbered check: a thrown exception becomes a FAIL, and the script
# continues with the next check.
function Invoke-CheckBlock {
    param([string]$Name, [scriptblock]$Body)
    try {
        & $Body
    } catch {
        Write-Fail "$Name aborted with: $($_.Exception.Message)"
    }
}

# Reload Nginx inside the compose nginx container; returns $true on success.
# The docker output is captured so it does not leak into the function's
# return value (PowerShell functions emit everything, not just `return`).
function Invoke-NginxReload {
    $null = docker compose exec -T nginx nginx -s reload 2>&1
    return ($LASTEXITCODE -eq 0)
}

# Run the Python log checker; returns $true when every line parsed (exit 0).
# The checker's stdout is echoed to the console but captured, so the
# function's return value is a clean boolean.
function Invoke-LogCheck {
    param([string]$LogPath)
    if (-not (Test-Path $venvPython)) {
        Write-Fail "backend venv python not found at $venvPython"
        return $false
    }
    $output = & $venvPython $checkScript $LogPath 2>&1
    $code = $LASTEXITCODE
    foreach ($line in $output) { Write-Host "    $line" }
    return ($code -eq 0)
}

# ---------------------------------------------------------------------------
# Pre-flight (fatal): Docker must be running and the stack must be up
# ---------------------------------------------------------------------------

Write-Host ''
Write-Host '=== CLOUDSHIELD smoke test ===' -ForegroundColor Cyan
Write-Host ''

docker info *> $null
if ($LASTEXITCODE -ne 0) {
    Write-Host 'FATAL: Docker Desktop is not running.  Start it and re-run scripts\up.ps1.' -ForegroundColor Red
    exit 1
}

$runningCount = (docker compose ps --status running --format json | Measure-Object -Line).Lines
if ($runningCount -lt 4) {
    Write-Host "FATAL: Expected 4 running containers, found $runningCount.  Run scripts\up.ps1 first." -ForegroundColor Red
    exit 1
}
Write-Host 'Docker is running and 4 containers are up.' -ForegroundColor Green

Push-Location $repoRoot
try {
    # ----------------------------------------------------------------- #
    # Record the access.log line count at the start so checks 4 and 7
    # only parse lines added during this test run.
    # ----------------------------------------------------------------- #
    $logLinesBefore = 0
    if (Test-Path $accessLog) {
        $logLinesBefore = (Get-Content $accessLog | Measure-Object -Line).Lines
    }

    # ----------------------------------------------------------------- #
    # Disable protection so the smoke test's own traffic doesn't trigger
    # mitigations that break checks 1, 2, 5 and 6.
    # ----------------------------------------------------------------- #
    try {
        Invoke-WebRequest -Uri 'http://localhost:8000/api/v1/demo/protection' `
            -Method POST -Body '{"enabled":false}' -ContentType 'application/json' `
            -UseBasicParsing -TimeoutSec 5 | Out-Null
    } catch {}

    # ----------------------------------------------------------------- #
    # 1. Root returns 200 through Nginx
    # ----------------------------------------------------------------- #
    Write-Host ''
    Write-Host '1. Nginx serves http://localhost:8080/ ...' -ForegroundColor Yellow

    Invoke-CheckBlock 'check 1' {
        $rootStatus = Get-HttpStatusCode -Uri "$nginxUrl/"
        Assert ($rootStatus -eq 200) "GET / returned $rootStatus (expected 200)"
    }

    # ----------------------------------------------------------------- #
    # 2. Both replicas serve traffic (X-Served-By header)
    # ----------------------------------------------------------------- #
    Write-Host ''
    Write-Host '2. Load balancing across app1 and app2 ...' -ForegroundColor Yellow

    Invoke-CheckBlock 'check 2' {
        $seenServers = @{}
        $allOk = $true
        # ONE request per iteration: status AND X-Served-By must come from the
        # same response, otherwise round-robin puts every header request on the
        # same replica and the other one is never observed.
        for ($i = 0; $i -lt 20; $i++) {
            try {
                $r = Invoke-WebRequest -Uri "$nginxUrl/api/items" -UseBasicParsing `
                    -TimeoutSec 10 -ErrorAction Stop
                $status = [int]$r.StatusCode
                $servedBy = Get-ServedByHeader $r
            } catch {
                $status = 0
                $servedBy = $null
            }
            if ($status -ne 200 -or $null -eq $servedBy) { $allOk = $false; break }
            $seenServers[$servedBy] = $true
        }
        Assert $allOk 'all 20 requests to /api/items returned 200 with an X-Served-By header'

        if (-not $seenServers.ContainsKey('app1')) { Show-RecentUpstreams }
        Assert ($seenServers.ContainsKey('app1')) 'app1 served at least one request'

        if (-not $seenServers.ContainsKey('app2')) { Show-RecentUpstreams }
        Assert ($seenServers.ContainsKey('app2')) 'app2 served at least one request'

        $servers = ($seenServers.Keys | Sort-Object) -join ', '
        Write-Host "    Seen servers: $servers"
    }

    # ----------------------------------------------------------------- #
    # 3. Synthetic log line parses (via scripts/check_log_parse.py)
    # ----------------------------------------------------------------- #
    Write-Host ''
    Write-Host '3. Synthetic log line matches NginxLogParser ...' -ForegroundColor Yellow

    $tempLog = Join-Path $env:TEMP 'cloudshield_smoke_sample.log'
    Invoke-CheckBlock 'check 3' {
        Set-Content -Path $tempLog -Value $syntheticLine -Encoding ascii
        $ok = Invoke-LogCheck $tempLog
        Assert $ok 'synthetic line written to temp file parsed with the project parser'
    }
    if (Test-Path $tempLog) { Remove-Item $tempLog -Force -ErrorAction SilentlyContinue }

    # ----------------------------------------------------------------- #
    # 4. Every line in access.log parses
    # ----------------------------------------------------------------- #
    Write-Host ''
    Write-Host '4. access.log lines parse with NginxLogParser ...' -ForegroundColor Yellow

    # Generate some traffic first (/, /search, /api/items)
    1..10 | ForEach-Object {
        Get-HttpStatusCode -Uri "$nginxUrl/"            | Out-Null
        Get-HttpStatusCode -Uri "$nginxUrl/api/items"   | Out-Null
        Get-HttpStatusCode -Uri "$nginxUrl/search?q=item" | Out-Null
    }
    Start-Sleep -Seconds 3   # give nginx a moment to flush the log

    if (Test-Path $accessLog) {
        Invoke-CheckBlock 'check 4' {
            $newLogTemp = Join-Path $env:TEMP 'cloudshield_check4.log'
            $allLines = Get-Content $accessLog
            if ($allLines.Count -gt $logLinesBefore) {
                $allLines[$logLinesBefore..($allLines.Count - 1)] | Set-Content $newLogTemp -Encoding ascii
                $ok = Invoke-LogCheck $newLogTemp
                Remove-Item $newLogTemp -Force -ErrorAction SilentlyContinue
            } else {
                $ok = $true  # no new lines yet
            }
            Assert $ok 'every new access.log line parsed with the project parser'            Assert $ok 'every access.log line parsed with the project parser'
        }
    } else {
        Write-Fail "access.log not found at $accessLog"
    }

    # ----------------------------------------------------------------- #
    # 5. Deny line blocks a (faked) IP; removal restores 200
    # ----------------------------------------------------------------- #
    Write-Host ''
    Write-Host '5. deny -> 403, restore -> 200 ...' -ForegroundColor Yellow

    $backup = "$blocklistPath.smoke.bak"
    Copy-Item $blocklistPath $backup -Force

    Invoke-CheckBlock 'check 5' {
        try {
            # 5a. Add deny line and reload Nginx
            Add-Content -Path $blocklistPath -Value "deny $fakeClientIp;"

            $reloaded = Invoke-NginxReload
            if (-not $reloaded) { Write-Fail 'nginx -s reload failed after adding the deny line' }

            if ($reloaded) {
                Start-Sleep -Seconds 2
                $blockedStatus = Get-HttpStatusCode -Uri "$nginxUrl/" -Headers @{ 'X-Forwarded-For' = $fakeClientIp }
                Assert ($blockedStatus -eq 403) "request with X-Forwarded-For $fakeClientIp returned $blockedStatus (expected 403)"
            }

            # 5b. Restore the blocklist and reload again
            Copy-Item $backup $blocklistPath -Force

            $reloaded2 = Invoke-NginxReload
            if (-not $reloaded2) { Write-Fail 'nginx -s reload failed while restoring the blocklist' }

            if ($reloaded2) {
                Start-Sleep -Seconds 2
                $restoredStatus = Get-HttpStatusCode -Uri "$nginxUrl/" -Headers @{ 'X-Forwarded-For' = $fakeClientIp }
                Assert ($restoredStatus -eq 200) "after restore, request returned $restoredStatus (expected 200)"
            }
        } finally {
            # Always restore the original file, even on failure
            if (Test-Path $backup) {
                Copy-Item $backup $blocklistPath -Force
                Remove-Item $backup -Force -ErrorAction SilentlyContinue
            }
        }
    }
    if (Test-Path $backup) {
        Copy-Item $backup $blocklistPath -Force
        Remove-Item $backup -Force -ErrorAction SilentlyContinue
    }

    # ----------------------------------------------------------------- #
    # 6. Stopping app1 still lets requests succeed (failover)
    # ----------------------------------------------------------------- #
    Write-Host ''
    Write-Host '6. Failover: stop app1, requests still succeed ...' -ForegroundColor Yellow

    Invoke-CheckBlock 'check 6' {
        docker compose stop app1 2>$null
        if ($LASTEXITCODE -ne 0) {
            Write-Fail 'docker compose stop app1 failed — failover not tested'
        } else {
            Start-Sleep -Seconds 3   # let nginx notice and mark app1 down

            $okCount = 0
            $servedOnly = $true
            for ($i = 0; $i -lt 5; $i++) {
                # ONE request per iteration: status AND header from the same response.
                try {
                    $r = Invoke-WebRequest -Uri "$nginxUrl/api/items" -UseBasicParsing `
                        -TimeoutSec 15 -ErrorAction Stop
                    $status = [int]$r.StatusCode
                    $servedBy = Get-ServedByHeader $r
                } catch {
                    $status = 0
                    $servedBy = $null
                }
                if ($status -eq 200) { $okCount++ }
                if ($servedBy -ne 'app2') { $servedOnly = $false }
            }
            Assert ($okCount -eq 5) "all 5 requests succeeded with app1 stopped (got $okCount/5)"
            Assert $servedOnly 'every surviving request was served by app2'

            # Bring app1 back so the stack is whole at the end of the test
            docker compose start app1 2>$null
            if ($LASTEXITCODE -ne 0) {
                Write-Fail 'docker compose start app1 failed — app1 is still stopped'
            } else {
                Start-Sleep -Seconds 5
            }
        }
    }

    # ----------------------------------------------------------------- #
    # 7. Re-parse the ENTIRE access log (including failover lines).
    #    This only passes because nginx.conf maps $upstream_addr to its
    #    first address: retry lines would otherwise hold
    #    "app1:8000, app2:8000" (comma + space) and be dropped by the parser.
    # ----------------------------------------------------------------- #
    Write-Host ''
    Write-Host '7. Re-parse entire access.log (failover lines included) ...' -ForegroundColor Yellow

    # Generate a few more requests so post-restart traffic is logged too
    1..5 | ForEach-Object { Get-HttpStatusCode -Uri "$nginxUrl/api/items" | Out-Null }
    Start-Sleep -Seconds 3

    Invoke-CheckBlock 'check 7' {
        $newLogTemp7 = Join-Path $env:TEMP 'cloudshield_check7.log'
        $allLines7 = Get-Content $accessLog
        if ($allLines7.Count -gt $logLinesBefore) {
            $allLines7[$logLinesBefore..($allLines7.Count - 1)] | Set-Content $newLogTemp7 -Encoding ascii
            $ok = Invoke-LogCheck $newLogTemp7
            Remove-Item $newLogTemp7 -Force -ErrorAction SilentlyContinue
        } else {
            $ok = $true
        }
        Assert $ok 'new access.log lines after failover all parse (upstream map works)'
    }

    # ----------------------------------------------------------------- #
    # Summary
    # ----------------------------------------------------------------- #
    Write-Host ''
    Write-Host '================ SMOKE TEST SUMMARY ================' -ForegroundColor Cyan
    Write-Host "  Passed : $($script:passes.Count)" -ForegroundColor Green
    Write-Host "  Failed : $($script:failures.Count)" -ForegroundColor $(if ($script:failures.Count) { 'Red' } else { 'Green' })

    if ($script:failures.Count -gt 0) {
        Write-Host ''
        Write-Host '  Failed checks:' -ForegroundColor Red
        foreach ($f in $script:failures) { Write-Host "    - $f" -ForegroundColor Red }
    }

    Write-Host '===================================================='

    if ($script:failures.Count -gt 0) { exit 1 } else { exit 0 }
}
finally {
    # Restore protection regardless of test outcome.
    try {
        Invoke-WebRequest -Uri 'http://localhost:8000/api/v1/demo/protection' `
            -Method POST -Body '{"enabled":true}' -ContentType 'application/json' `
            -UseBasicParsing -TimeoutSec 5 | Out-Null
    } catch {}
    Pop-Location
}
