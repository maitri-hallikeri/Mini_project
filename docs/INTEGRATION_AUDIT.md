# INTEGRATION AUDIT

Branch: `feature/backend-scaffold`  
Date: 2026-01-30  
Author: Member 3 (backend core)

---

## 1. Log Contract

### 1.1 Parser — `NginxLogParser.parse_line(line: str) -> RequestLogRecord | None`

The parser uses a **single combined-format regex** (not JSON). Every field is positional, not key-based.

| Position in regex | Group name | Required? | Type after parsing | Notes |
|---|---|---|---|---|
| 1 | `remote_addr` | Required | `str` | Client IP |
| 2 | _(ident, ignored)_ | Required | — | Matched as `\S+`, discarded |
| 3 | _(auth user, ignored)_ | Required | — | Matched as `\S+`, discarded |
| 4 | `time_local` | Required | `datetime` UTC | Format: `%d/%b/%Y:%H:%M:%S %z` e.g. `23/Jan/2026:10:00:00 +0000` |
| 5 | `request` | Required | split → `method`, `path`, `_protocol` | Must have exactly 3 space-separated parts; `path` is query-stripped |
| 6 | `status` | Required | `int` | HTTP status code |
| 7 | `bytes_sent` | Required | `int` | Response body bytes |
| 8 | `referer` | Required | `str` (ignored, not stored) | Matched but not placed in schema |
| 9 | `user_agent` | Optional | `str \| None` | `-` → `None` |
| 10 | `request_time` | Required | `float` ms | Log value is seconds; multiplied × 1000 |
| 11 | `upstream` | Optional | `str \| None` | `-` → `None` |

**Time format**: `%d/%b/%Y:%H:%M:%S %z` — the timezone offset is parsed by `strptime` and the result is then `.astimezone(UTC)`.

**Returns**: `RequestLogRecord` on success; `None` on empty line, regex mismatch, wrong request-part count, empty path, or any `ValueError`/`TypeError`/`ValidationError`.

**Important**: This is the **Nginx combined log format**, NOT JSON. The project context note saying "JSON keys" is incorrect — the parser uses a regex against the standard text combined format.

### 1.2 `NginxLogSource` construction and behaviour

```python
NginxLogSource(log_path: str) -> NginxLogSource
```

| Argument | Type | Purpose |
|---|---|---|
| `log_path` | `str` | Absolute path to the Nginx access log file |

**Internal state**: `_file` (open file handle or `None`), `_file_identity` `(st_dev, st_ino)`, `_position` (byte offset), `_pending` (incomplete-line buffer as `bytes`).

**`read_new_records() -> list[RequestLogRecord]`** behaviour:
1. If file does not exist → returns `[]`.
2. First call → opens file, seeks to **end** (skips history), returns `[]`.
3. Subsequent calls → detects rotation via `(st_dev, st_ino)` change → reopens from byte 0.
4. Detects truncation via `st_size < _position` → seeks to 0.
5. Reads only newly appended bytes, splits on `\n`/`\r`, holds incomplete last line in `_pending`.
6. Decodes as UTF-8 (replace errors), parses each complete line through `NginxLogParser`.
7. Returns records **sorted ascending by timestamp**.
8. `close()` closes the file handle.

---

## 2. Call Signatures

### 2.1 Traffic Analysis

#### `FixedWindowAggregator`
```python
FixedWindowAggregator(window_seconds: int = 10)
```
| Method | Signature | Returns | Notes |
|---|---|---|---|
| `add` | `(records: list[RequestLogRecord]) -> None` | — | Buckets each record by `floor(ts / window_s) * window_s`; raises if timestamp is naive |
| `pop_ready_windows` | `(now: datetime) -> list[tuple[datetime, datetime, list[RequestLogRecord]]]` | Completed windows as `(start, end, records)` | Returns windows where `window_end <= now`; raises if `now` is naive |

#### `WindowFeatureExtractor`
```python
WindowFeatureExtractor()   # no arguments
```
| Method | Signature | Returns |
|---|---|---|
| `extract` | `(records: list[RequestLogRecord], window_start: datetime, window_end: datetime) -> WindowFeatures` | Fully-populated `WindowFeatures`; raises if `duration <= 0` |

Computed fields: `total_requests`, `requests_per_sec`, `unique_ips`, `top_ip`, `top_ip_share`, `max_requests_per_ip`, `mean_requests_per_ip`, `top_endpoint`, `top_endpoint_share`, `status_4xx_rate`, `status_5xx_rate`, `avg_latency_ms`, `p95_latency_ms` (uses `statistics.quantiles` with `method="inclusive"`), `burstiness` (pstdev / mean of per-second counts).

#### `InMemoryBaselineStore`
```python
InMemoryBaselineStore()   # no arguments
```
| Method | Signature | Returns | Notes |
|---|---|---|---|
| `get` | `(at: datetime) -> BaselineProfile \| None` | Profile if `sample_count >= 30`, else `None` | Raises if `at` is naive |
| `update` | `(features: WindowFeatures) -> None` | — | Welford incremental mean+pstdev per feature×hour; call only on LOW-risk windows |

Tracked features: `requests_per_sec`, `unique_ips`, `top_ip_share`, `top_endpoint_share`, `status_5xx_rate`, `avg_latency_ms` (6 features × 24 hours = 144 Welford accumulators).

**Threshold**: 30 samples before `get()` returns a non-`None` profile. With 10-second windows that is ~5 minutes of clean traffic.

### 2.2 Detection

#### `RuleDetector`
```python
RuleDetector(
    max_top_ip_share: float = 0.50,
    max_rps: float = 100.0,
    max_top_endpoint_share: float = 0.75,
    max_5xx_rate: float = 0.15,
)
```
| Method | Signature | Returns |
|---|---|---|
| `evaluate` | `(features: WindowFeatures, baseline: BaselineProfile \| None) -> list[SignalEvidence]` | Always 4 signals; `baseline` is ignored |

Weights: `top_ip_share`=0.30, `requests_per_sec`=0.30, `top_endpoint_share`=0.25, `status_5xx_rate`=0.15.

#### `StatisticalDetector`
```python
StatisticalDetector(z_threshold: float = 3.0)
```
| Method | Signature | Returns |
|---|---|---|
| `evaluate` | `(features: WindowFeatures, baseline: BaselineProfile \| None) -> list[SignalEvidence]` | 5 signals; if `baseline` is `None`, all signals have `triggered=False` |

Monitored features: `requests_per_sec`(0.25), `top_ip_share`(0.25), `top_endpoint_share`(0.20), `status_5xx_rate`(0.15), `avg_latency_ms`(0.15). Uses `hour_key = str(features.window_start.hour)` to look up the hourly bucket in `BaselineProfile`.

#### `WeightedRiskScorer`
```python
WeightedRiskScorer(
    medium_min: int | None = None,   # falls back to Settings.RISK_MEDIUM_MIN (30)
    high_min: int | None = None,     # falls back to Settings.RISK_HIGH_MIN (60)
    critical_min: int | None = None, # falls back to Settings.RISK_CRITICAL_MIN (85)
)
```
| Method | Signature | Returns |
|---|---|---|
| `score` | `(features: WindowFeatures, signals: list[SignalEvidence]) -> RiskAssessment` | Full `RiskAssessment` with `detectors_used=[]` |

Multi-signal guard: CRITICAL→HIGH if `triggered_count < 3`; HIGH→MEDIUM if `triggered_count < 2`. Score = `(sum of triggered weights / sum of all weights) × 100`.

#### `DetectionEngine`
```python
DetectionEngine(
    detectors: list[Detector],
    scorer: RiskScorer,
)
```
| Method | Signature | Returns | Notes |
|---|---|---|---|
| `assess` | `(features: WindowFeatures, baseline: BaselineProfile \| None) -> RiskAssessment` | Assessment with `detectors_used` stamped | Calls each detector, merges signals, calls scorer, then `model_copy(update={"detectors_used": ...})` |

### 2.3 Mitigation

#### `DefaultMitigationController`
```python
DefaultMitigationController(
    rule_writer: RuleWriter | None = None,     # defaults to NginxRuleWriter(Settings.NGINX_BLOCKLIST_PATH)
    audit_logger: AuditLogger | None = None,   # defaults to DbAuditLogger()
    mitigation_repo: Any = None,               # optional; NotImplementedError swallowed
    default_ttl_s: int | None = None,          # defaults to Settings.MITIGATION_DEFAULT_TTL_S (300)
)
```
| Method | Signature | Returns | Notes |
|---|---|---|---|
| `decide` | `(assessment: RiskAssessment) -> list[MitigationAction]` | List of actions (not yet written to Nginx) | |
| `apply` | `(actions: list[MitigationAction]) -> list[MitigationAction]` | Same list, statuses set | Calls `_sync_nginx()` which writes files and reloads |
| `expire_due` | `(now: datetime) -> list[MitigationAction]` | Expired actions | Calls `_sync_nginx()` if anything expired |
| `rollback` | `(action_id: str, actor: str = "operator") -> MitigationAction` | Updated action | Raises `KeyError` if not found; calls `_sync_nginx()` |

### 2.4 Recovery

#### `HttpHealthChecker`
```python
HttpHealthChecker(
    replica_urls: list[str],
    timeout_s: float = 5.0,
    health_path: str = "/health",
    client: httpx.Client | None = None,   # injected for testing
)
```
| Method | Signature | Returns | Notes |
|---|---|---|---|
| `check_all` | `() -> list[ReplicaHealth]` | One `ReplicaHealth` per URL | Creates/closes its own `httpx.Client` unless one is injected; probes `{base_url}/health` |

`replica_id` is derived from `urlparse(url).hostname` (e.g., `"http://app1:8080"` → `"app1"`).

#### `DefaultRecoveryManager`
```python
DefaultRecoveryManager(
    failure_threshold: int = 3,
    restart_fn: Callable[[str], bool] | None = None,  # defaults to lambda: True (no-op)
    upstream_path: str | None = None,                  # optional; if None, no file is written
)
```
| Method | Signature | Returns | Notes |
|---|---|---|---|
| `recover` | `(unhealthy: list[ReplicaHealth]) -> list[RecoveryEvent]` | Events for replicas that crossed threshold | Skips replicas with `consecutive_failures < failure_threshold` or `healthy=True` |
| `restore_routing` | `(replica_id: str) -> RecoveryEvent` | One `RecoveryEvent` | Removes from `_removed_from_routing`, rewrites upstream file |

---

## 3. Detection Wiring

### 3.1 `P99Detector` (`p99_detector.py`)

**What it measures**: Eight traffic indicators against **P99** thresholds from `normal_baseline.csv`.

| Indicator | Mapped from `WindowFeatures` / computed | Weight (of 100) |
|---|---|---|
| `unique_source_ips` | `features.unique_ips` | 10 |
| `max_requests_per_ip` | `features.max_requests_per_ip` | 10 |
| `max_endpoint_concentration` | `features.top_endpoint_share` | 15 |
| `avg_latency_ms` | `features.avg_latency_ms` | 15 |
| `p95_latency_ms` | `features.p95_latency_ms` | 15 |
| `error_rate` | computed from `records` (statuses in `{400,403,404,500,503}`) | 15 |
| `rate_limit_rate` | computed from `records` (status 429) | 10 |
| `requests_per_second` | `features.requests_per_sec` | 10 |

**Window constraint**: `duration_s` must be exactly `10.0` seconds (raises `ValueError` otherwise).  
**Record constraint**: `len(records)` must equal `features.total_requests`.

**Files loaded**: `backend/data/normal_baseline.csv` — reads `feature` (first unnamed column) and `p99` columns via `csv.DictReader`. Default path is `Path(__file__).resolve().parents[3] / "data" / "normal_baseline.csv"`.

**Classification thresholds** (raw score out of 100):
- ≥ 50 → ATTACK / `RiskLevel.HIGH`
- 25–49 → SUSPICIOUS / `RiskLevel.MEDIUM`
- 0–24 → BENIGN / `RiskLevel.LOW`

**Signature**:
```python
P99Detector(baseline_path: Path | str | None = None)
result = detector.assess(features: WindowFeatures, records: Sequence[RequestLogRecord]) -> P99DetectionResult
```
Returns `P99DetectionResult` (a dataclass), **not** a plain `RiskAssessment`. Contains `.risk_assessment: RiskAssessment`, `.classification`, `.candidate_source_ips`, `.suspicious_endpoints`.

**Does `engine.py` use it?** **No.** `DetectionEngine.assess()` only calls the `Detector` interface (`.evaluate(features, baseline)`). `P99Detector` does not implement that interface — it has `.assess(features, records)` with a different signature (requires raw `records`, not `baseline`). It cannot be passed to `DetectionEngine` as-is.

**How to add it**: Either (a) wrap it in an adapter class that implements `Detector` and stores the records between the aggregator step and the detection step, or (b) call it separately in `pipeline.run_cycle()` after step 3 and merge its `RiskAssessment` with the engine's output before step 6.

---

### 3.2 `MultiSignalPersistenceDetector` (`multi_signal_persistence.py`)

**What it does**: Stateful detector that counts how many consecutive windows have had ≥ `required_indicators` (default 3) metrics above their **P95** thresholds. Triggers when `consecutive_windows >= required_windows` (default 2).

**Indicators**: Same eight names as P99Detector (see table above).

**Files loaded**: Same `normal_baseline.csv`; reads `p95` column via positional `csv.reader`. Raises `ValueError` if `p95` column is absent or any of the 8 feature names are missing.

**Signature**:
```python
MultiSignalPersistenceDetector(
    required_indicators: int = 3,
    required_windows: int = 2,
    baseline_path: str | Path | None = None,
)
result = detector.evaluate(features: WindowFeatures, records: list[RequestLogRecord]) -> MultiSignalPersistenceResult
detector.reset()  # resets consecutive_windows counter
```
Returns `MultiSignalPersistenceResult` (dataclass): `triggered`, `indicators_exceeded`, `consecutive_windows`, `required_windows`, `triggered_indicators`, `observed_values`, `thresholds`, `description`.

**Does `engine.py` use it?** **No.** Same reason: does not implement the `Detector` ABC interface, and its `.evaluate()` requires both `features` and raw `records`.

**How to add it**: Call it separately in `pipeline.run_cycle()` after step 3 alongside the engine. Its stateful consecutive-window counter must be preserved across cycles (hold the instance on the `Pipeline` object).

---

### 3.3 `TemporalPersistenceDetector` (`temporal_persistence.py`)

**What it does**: Stateful detector tracking consecutive windows where `requests_per_sec > P95` threshold. Triggers when `consecutive_windows >= required_windows` (default 3).

**Files loaded**: Same `normal_baseline.csv`; reads `p95` column for the row named `requests_per_second`. Raises if column or row is absent.

**Signature**:
```python
TemporalPersistenceDetector(
    required_windows: int = 3,
    baseline_path: str | Path | None = None,
)
result = detector.evaluate(features: WindowFeatures) -> PersistenceResult
detector.reset()
```
Returns `PersistenceResult` (dataclass): `triggered`, `consecutive_windows`, `observed_requests_per_sec`, `threshold`, `description`.

**Does `engine.py` use it?** **No.** Does not implement `Detector` ABC; its `.evaluate()` takes only `features` (no `baseline`). However, it is the closest to being compatible — an adapter is trivial.

**How to add it**: Wrap in a `Detector` adapter or call it after step 5 in `pipeline.run_cycle()`.

---

### 3.4 Summary: who uses what

| Component | Implements `Detector` ABC | Used by `DetectionEngine` | Requires raw `records` | Stateful |
|---|---|---|---|---|
| `RuleDetector` | Yes | Yes (once wired) | No | No |
| `StatisticalDetector` | Yes | Yes (once wired) | No | No |
| `P99Detector` | No | No — wrong signature | Yes | No |
| `MultiSignalPersistenceDetector` | No | No — wrong signature | Yes | Yes |
| `TemporalPersistenceDetector` | No | No — wrong signature | No | Yes |

---

## 4. Nginx Contract

### 4.1 `NginxRuleWriter` — files written

```python
NginxRuleWriter(blocklist_path: str)
```

| File | Path | Derived from |
|---|---|---|
| Blocklist | `blocklist_path` (constructor arg) | `Settings.NGINX_BLOCKLIST_PATH` default: `/etc/nginx/conf.d/blocklist.conf` |
| Rate-limit rules | `os.path.join(os.path.dirname(blocklist_path), "rate_limits.conf")` | Same directory as blocklist |

Both parent directories are created with `os.makedirs(..., exist_ok=True)`.

### 4.2 Exact content written

**`write_blocklist(ips: list[str])`** — overwrites completely on every call:
```nginx
# Auto-generated by CLOUDSHIELD Mitigation Module
deny 1.2.3.4;
deny 5.6.7.8;
```
IPs are `sorted(set(ips))`. If `ips` is empty, only the comment line is written.

**`write_rate_limits(rules: list[dict])`** — overwrites completely on every call:
```nginx
# Auto-generated rate-limit rules by CLOUDSHIELD
# target=/api/login rate=10r/s burst=20
location /api/login { limit_req zone=cloudshield_zone burst=20 nodelay; }
```
Only targets whose `target.startswith("/")` get a `location` block. IP-only rules (no leading `/`) produce only a comment line, **no Nginx directive**.

### 4.3 Nginx context assumptions

| Assumption | Detail |
|---|---|
| Zone name | `cloudshield_zone` — must be declared with `limit_req_zone` in the `http {}` block |
| `limit_req_zone` declaration | Not written by this module; must exist in the base Nginx config |
| `include` directives | Both files must be `include`-d inside the right context: blocklist inside `server {}` or `location {}`, rate-limit file inside `server {}` |
| Rate per IP (`rate=` parameter) | **Not written** — the writer emits `limit_req zone=... burst=... nodelay` but never the per-IP `limit_req_zone $binary_remote_addr zone=... rate=...` directive |

### 4.4 Reload mechanism

```python
def reload(self) -> None:
    if shutil.which("nginx") is None:
        logger.debug("nginx binary not found on PATH; skipping reload.")
        return
    subprocess.run(["nginx", "-s", "reload"], check=True, capture_output=True, text=True)
```
- Silently skips if `nginx` is not on `PATH` (development / Windows).
- Uses `subprocess.run` with `check=True` — raises `subprocess.CalledProcessError` on non-zero exit, caught as `subprocess.SubprocessError` and logged as a warning (not re-raised).

### 4.5 Recovery upstream file

`DefaultRecoveryManager._sync_upstream()` writes:
```nginx
# Auto-generated upstream routing state by CLOUDSHIELD
# server app1:8080 down;
```
Path: `upstream_path` constructor argument (default `None` → no file written). Port `8080` is hard-coded in the comment. The file format is **comments only** — these are not active Nginx directives unless the `#` is removed. The intent appears to be a template for a real upstream reload mechanism, but as written it has no effect on Nginx.

---

## 5. Settings

### 5.1 Settings read by each module

| Module / Class | Setting key | Default | Present in `config.py`? |
|---|---|---|---|
| `DefaultMitigationController` | `NGINX_BLOCKLIST_PATH` | `/etc/nginx/conf.d/blocklist.conf` | Yes |
| `DefaultMitigationController` | `MITIGATION_DEFAULT_TTL_S` | `300` | Yes |
| `WeightedRiskScorer` | `RISK_MEDIUM_MIN` | `30` | Yes |
| `WeightedRiskScorer` | `RISK_HIGH_MIN` | `60` | Yes |
| `WeightedRiskScorer` | `RISK_CRITICAL_MIN` | `85` | Yes |
| `DetectionEngine` | `ML_DETECTOR_ENABLED` | `False` | Yes (read but not acted on in engine) |
| `PipelineScheduler` | `PIPELINE_ENABLED` | `False` | Yes |
| `PipelineScheduler` | `WINDOW_SECONDS` | `10` | Yes |
| `NginxLogSource` | _(reads `log_path` via constructor arg, not Settings directly)_ | — | `NGINX_ACCESS_LOG_PATH` exists but is not consumed by any real code yet |
| `HttpHealthChecker` | _(reads `replica_urls` via constructor arg)_ | — | `REPLICA_URLS` / `replica_url_list` property exists |
| `DefaultRecoveryManager` | `failure_threshold` via constructor arg | `3` | **Missing** — no `FAILURE_THRESHOLD` setting |
| `DefaultRecoveryManager` | `upstream_path` via constructor arg | `None` | **Missing** — no `NGINX_UPSTREAM_PATH` setting |
| `P99Detector` | `baseline_path` via constructor arg | `backend/data/normal_baseline.csv` | **Missing** — no `P99_BASELINE_PATH` setting |
| `MultiSignalPersistenceDetector` | `baseline_path` via constructor arg | same CSV | **Missing** — no setting |
| `TemporalPersistenceDetector` | `baseline_path` via constructor arg | same CSV | **Missing** — no setting |

### 5.2 Settings present in `config.py` but not yet consumed

| Setting | Default | Intended consumer (not yet wired) |
|---|---|---|
| `NGINX_ACCESS_LOG_PATH` | `/var/log/nginx/access.log` | `NginxLogSource` via `scheduler._build_pipeline()` |
| `REPLICA_URLS` / `replica_url_list` | `http://app1:8080,http://app2:8080` | `HttpHealthChecker` via `scheduler._build_pipeline()` |
| `HEALTH_CHECK_INTERVAL_S` | `10` | `PipelineScheduler._loop()` (currently uses `WINDOW_SECONDS` only) |
| `ML_DETECTOR_ENABLED` | `False` | `DetectionEngine` / `scheduler._build_pipeline()` |

---

## 6. Orchestrator

### 6.1 `pipeline.py` — `Pipeline.run_cycle()`

The method body is a **single `raise NotImplementedError`**. The 12 steps are documented only as comments in the docstring:

| Step | Description |
|---|---|
| 1 | Read new log records from the log source |
| 2 | Add records to the window aggregator; pop any completed windows |
| 3 | For each completed window: extract features |
| 4 | Fetch the current baseline profile (by window start hour) |
| 5 | Assess risk: run all enabled detectors, produce a `RiskAssessment` |
| 6 | Persist the `TrafficWindow` and `RiskAssessment` via repositories |
| 7 | Decide mitigation actions from the assessment; apply them |
| 8 | Expire any actions whose TTL has elapsed |
| 9 | Check health of all configured replicas |
| 10 | Recover any unhealthy replicas (restart / reroute) |
| 11 | Update incident timing milestones (`T_detect`, `T_mitigate`, `T_recover`) |
| 12 | Publish events to the event bus for live WebSocket clients |

### 6.2 `scheduler.py` — `PipelineScheduler._build_pipeline()`

All 14 dependency injection slots are set to `None`:

```python
Pipeline(
    log_source=None,          # needs: NginxLogSource(settings.NGINX_ACCESS_LOG_PATH)
    window_aggregator=None,   # needs: FixedWindowAggregator(settings.WINDOW_SECONDS)
    feature_extractor=None,   # needs: WindowFeatureExtractor()
    baseline_store=None,      # needs: InMemoryBaselineStore()
    detection_engine=None,    # needs: DetectionEngine([RuleDetector(), StatisticalDetector()], WeightedRiskScorer())
    mitigation_ctrl=None,     # needs: DefaultMitigationController()
    health_checker=None,      # needs: HttpHealthChecker(settings.replica_url_list)
    recovery_manager=None,    # needs: DefaultRecoveryManager(upstream_path=settings.NGINX_UPSTREAM_PATH)
    window_repo=None,         # needs: WindowRepository(db) — but db session is not available here
    risk_repo=None,           # needs: RiskRepository(db)
    mitigation_repo=None,     # needs: MitigationRepository(db)
    audit_repo=None,          # needs: AuditRepository(db)
    incident_repo=None,       # needs: IncidentRepository(db)
    bus=event_bus,            # ✓ already wired
)
```

The scheduler's `_loop()` catches `NotImplementedError` and logs a warning, so the server starts safely with `PIPELINE_ENABLED=true` even with the current `None` slots — but no pipeline work is done.

**DB session problem**: `_build_pipeline()` is called inside `_loop()`, which is a background asyncio task. Repository classes require a SQLAlchemy `Session`. The scheduler has no access to a session factory. This needs either a `SessionLocal()` import or a repository-free in-memory approach for the initial wire-up.

---

## 7. Frontend

### 7.1 Data sources

`App.jsx` uses **`fetch()` only** — no WebSocket connection, no mock data.

All 7 fetches are inside a single `useEffect(() => { ... }, [])` (empty dependency array → runs once on mount).

### 7.2 URLs and expected JSON shapes

| URL | Method | Expected shape | Stored in state |
|---|---|---|---|
| `http://127.0.0.1:8000/api/v1/health` | GET | `{ status: string, app_version, env, pipeline_enabled, server_time }` | `health` |
| `http://127.0.0.1:8000/api/v1/traffic/windows?limit=100` | GET | `WindowFeatures[]` | `traffic` |
| `http://127.0.0.1:8000/api/v1/risk/current` | GET | `RiskAssessment \| null` | `risk` |
| `http://127.0.0.1:8000/api/v1/mitigations` | GET | `MitigationAction[]` | `mitigations` |
| `http://127.0.0.1:8000/api/v1/incidents` | GET | `Incident[]` | `incidents` |
| `http://127.0.0.1:8000/api/v1/replicas` | GET | `ReplicaHealth[]` | `replicas` |
| `http://127.0.0.1:8000/api/v1/metrics/summary` | GET | `MetricsSummary` | `metrics` |

### 7.3 Why the page appears blank

The page should **not** be blank — the Vite build succeeds and all fetch errors are caught and stored in `*Error` state variables rather than thrown. The JSX renders with or without data (empty states and "Unavailable" strings are all guarded).

The most likely causes in order:

1. **Backend not running** — Every fetch to `http://127.0.0.1:8000/...` fails with a network error. All 7 `catch` handlers set their `*Error` state to `true`. The page renders but shows "Offline", "Unavailable", "No traffic data available.", "No active mitigations.", etc. If this looks like a blank/broken page to the reviewer, it is because all content panels are in their empty-state branches.

2. **CORS only matters if served from a different origin** — With Vite's dev server on a different port (5173) and the backend on 8000, CORS would apply; however `allow_origins=["*"]` is set in `main.py`, so CORS is not the issue.

3. **`index.css` applies `#root { width: 1126px; display: flex; flex-direction: column; }` and `App.css` uses `background-color: #0b1120` with light-coloured text** — The two CSS files conflict: `index.css` sets `color: var(--text)` (which is `#6b6375` in light mode and `#9ca3af` in dark mode) and a white/dark background via `--bg`, while `App.css` sets `background-color: #0b1120` and `color: #e2e8f0`. The `index.css` `:root` rules load first and override some App colours. In a light-mode browser the text colour from `index.css` (`#6b6375`) may be rendered on the dark `#0b1120` background making text hard to see, but the page is not literally blank.

4. **`traffic[traffic.length - 1]` is safe** — only rendered when `traffic.length > 0`.

5. **To confirm in the browser**: Open DevTools → Console. If you see 7 `fetch` errors all saying `net::ERR_CONNECTION_REFUSED`, the backend is not running. If the page loads but looks dark with no readable text, it is the CSS conflict above.

---

## 8. Gap Table — Pipeline Steps

| Step | Description | Teammate code to call | Mismatch / Missing piece |
|---|---|---|---|
| 1 | Read new log records | `NginxLogSource.read_new_records()` → `list[RequestLogRecord]` | `log_source=None` in scheduler. Must construct `NginxLogSource(settings.NGINX_ACCESS_LOG_PATH)`. First call returns `[]` (seeks to EOF). |
| 2 | Add to aggregator; pop completed windows | `FixedWindowAggregator.add(records)` then `.pop_ready_windows(datetime.now(UTC))` | `window_aggregator=None`. Must construct `FixedWindowAggregator(settings.WINDOW_SECONDS)`. `run_cycle()` is `async` but both methods are sync — no issue. |
| 3 | Extract features per window | `WindowFeatureExtractor().extract(records, window_start, window_end)` | `feature_extractor=None`. Requires raw `records` list to still be available (must pass them through from step 2). `P99Detector` and `MultiSignalPersistenceDetector` also need the same `records` here. |
| 4 | Fetch baseline | `InMemoryBaselineStore.get(window_start)` → `BaselineProfile \| None` | `baseline_store=None`. Returns `None` for the first ~30 windows (5 minutes). All detectors handle `None` baseline correctly. |
| 5 | Assess risk | `DetectionEngine.assess(features, baseline)` → `RiskAssessment` | `detection_engine=None`. Engine is not constructed in scheduler. Must build: `DetectionEngine([RuleDetector(), StatisticalDetector()], WeightedRiskScorer())`. `P99Detector`, `MultiSignalPersistenceDetector`, `TemporalPersistenceDetector` are **not** wired to the engine and need separate calls or adapters (see §3). |
| 6 | Persist window and assessment | `WindowRepository(db).add(features)`, `RiskRepository(db).add(assessment)` | All repos raise `NotImplementedError`. No DB session available in scheduler. Need to implement repos **and** pass a `SessionLocal` factory to the pipeline. |
| 7 | Decide and apply mitigation | `controller.decide(assessment)` → `list[MitigationAction]`, then `controller.apply(actions)` | `mitigation_ctrl=None`. `NginxRuleWriter.reload()` calls `subprocess.run(["nginx", "-s", "reload"])` — this will silently skip on Windows (no `nginx` on PATH), but will fail inside Docker if the nginx process is in a separate container (must use `docker exec` or HTTP reload API instead). |
| 8 | Expire due actions | `controller.expire_due(datetime.now(UTC))` | Same `mitigation_ctrl=None`. Also: the controller keeps an in-memory `_actions` dict — if the pipeline is rebuilt on every `_loop()` tick (current code: `pipeline = self._build_pipeline()` inside the loop), the entire in-memory state is reset every 10 seconds. The controller must be constructed **once** outside the loop. |
| 9 | Check replica health | `HttpHealthChecker.check_all()` → `list[ReplicaHealth]` | `health_checker=None`. Must construct `HttpHealthChecker(settings.replica_url_list)`. Health check makes real HTTP calls — will fail during development if replicas are not running (exceptions are caught and `healthy=False` is returned). |
| 10 | Recover unhealthy replicas | `recovery_manager.recover(unhealthy)` | `recovery_manager=None`. `restart_fn` defaults to `lambda _: True` (always reports success, does nothing). An actual Docker restart callback must be injected. `upstream_path` is `None` by default — no upstream file is written. |
| 11 | Update incident timings | `IncidentRepository(db).get/update(...)` | No incident tracking logic exists anywhere — not in the controller, not in any module. The `Incident` ORM model and schema exist but nothing creates or updates them. This entire step must be written from scratch. |
| 12 | Publish to event bus | `await event_bus.publish(event_type, payload)` | `bus=event_bus` is already wired. `event_bus.publish()` is `async` and `run_cycle()` is `async`, so `await event_bus.publish(...)` will work. The WebSocket handler in `api/websocket.py` is fully implemented and will forward events. |

---

## 9. Ten Riskiest Integration Problems, Ranked

| Rank | Problem | One-line fix |
|---|---|---|
| 1 | **`pipeline.run_cycle()` raises `NotImplementedError` unconditionally** — the entire backend loop does nothing. | Implement the 12-step body in `pipeline.py` using the teammates' classes. |
| 2 | **`_build_pipeline()` is called inside `_loop()` on every tick** — `DefaultMitigationController`'s in-memory `_actions` dict and the two stateful persistence detectors reset every 10 seconds, destroying all active mitigations and consecutive-window counts. | Construct all stateful objects once in `PipelineScheduler.__init__` or at scheduler `start()` and pass them into `_build_pipeline()`. |
| 3 | **All 5 repositories raise `NotImplementedError`** — steps 6, 11 and the API list endpoints return empty data forever. | Implement the 3-line `add`/`get`/`list` body for each repo (SQLAlchemy `session.add` / `session.query`). |
| 4 | **`P99Detector`, `MultiSignalPersistenceDetector`, and `TemporalPersistenceDetector` are not connected to `DetectionEngine`** — the richer detection logic is completely unused. | Call them separately in `run_cycle()` after step 5 and fold their results into the final `RiskAssessment`. |
| 5 | **`NginxRuleWriter.reload()` calls `nginx -s reload` as a subprocess** — this works only if the backend and Nginx share a process namespace; in a typical Docker Compose setup where Nginx is a separate container it will silently do nothing (nginx not on PATH) or fail. | Replace with an HTTP POST to the Nginx management API, or use `docker exec nginx nginx -s reload` via the Docker socket. |
| 6 | **`DefaultRecoveryManager.restart_fn` defaults to `lambda _: True`** — it always claims a successful restart without doing anything, so failed replicas are never actually restarted. | Inject a real restart callback (e.g. Docker SDK `containers.get(id).restart()`) when constructing the manager in the scheduler. |
| 7 | **`DefaultRecoveryManager._sync_upstream()` writes comments, not directives** — lines like `# server app1:8080 down;` have no effect in Nginx. | Either remove the `#` and write real `server ... down;` directives, or use `ngx_http_upstream_conf` / a reload-triggered include file. |
| 8 | **`InMemoryBaselineStore` requires 30 windows (≈ 5 minutes of clean traffic) before returning a non-`None` profile** — `StatisticalDetector` signals are all `triggered=False` during cold-start, reducing effective detection to threshold rules only. | Pre-load the baseline from `normal_baseline.csv` at startup using the same CSV that `P99Detector` reads, converting the per-feature means and stds into Welford state. |
| 9 | **Frontend `App.jsx` has no WebSocket connection** — the live event bus in `websocket.py` is fully implemented but the dashboard never connects to it, so risk updates and mitigation events are not shown in real time. | Add a `useEffect` in `App.jsx` that opens `new WebSocket("ws://127.0.0.1:8000/ws/live")` and updates state on `risk_update`, `mitigation_event`, `health_update`, and `incident_update` messages. |
| 10 | **No `Incident` creation logic exists anywhere** — `pipeline.py` step 11 refers to timing milestones (`T_detect`, `T_mitigate`, `T_recover`) but no code creates or updates `Incident` rows in response to detection or mitigation events. | Add incident lifecycle management to `run_cycle()`: open an incident on first HIGH/CRITICAL assessment, stamp `T_detect`; stamp `T_mitigate` on first `apply()` returning ACTIVE actions; stamp `T_recover` and close the incident once all replicas are healthy and mitigations expired. |

---

*End of audit.*
