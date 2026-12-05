# CLOUDSHIELD Demo Runbook (8-minute presentation)

## Pre-demo checklist (do this 10 minutes before)

| Step | Command / action |
|---|---|
| Start Docker Desktop | Wait for the whale icon in the system tray |
| Bring up the stack | `.\scripts\up.ps1` |
| Run preflight | `.\scripts\demo_check.ps1` → all green? |
| Open Chrome/Edge | Navigate to `http://localhost:5173/#/dashboard` |
| Close everything else | Teams notifications, Outlook, Windows Update, screen-saver |
| Silence phone | — |
| Set display to 1920×1080 | For readable charts |

**Download the PDF report BEFORE you reset**, because `POST /demo/reset?clear_history=true` deletes all incidents.

---

## Story phases

### Phase 0 — Set the scene (30 s)

> "We built a backend that reads Nginx logs in real time, groups them into 10-second windows, extracts traffic features, and runs three layers of detection: hard thresholds, z-score against a learned baseline, and P99 outlier detection."

**Command:** nothing yet — show the blank dashboard.

**Dashboard should show:** both replicas HEALTHY, risk LOW, mitigations 0.

---

### Phase 1 — Normal traffic (30 s)

```powershell
.\scripts\demo.ps1   # then choose [1]
# OR directly:
backend\.venv\Scripts\python.exe scripts\demo_traffic.py --warmup 30 --duration 0 --cooldown 0
```

**Dashboard should show:** Traffic chart filling in (~16 req/s), Risk Timeline all LOW/green.

**Talking point:** "During normal traffic the baseline keeps learning. The statistical detector compares each window to the per-hour average."

---

### Phase 2 — Attack (60 s)

```powershell
.\scripts\demo.ps1   # then choose [2]
# OR directly:
backend\.venv\Scripts\python.exe scripts\demo_traffic.py
```

**Dashboard should show (in order):**
1. Traffic chart: `req/s` and `blocked/s` both rise.
2. Risk Timeline: amber → orange → red dots.
3. Status strip: "ATTACK IN PROGRESS", CRITICAL badge.
4. Evidence panel: `top_ip_share`, `top_endpoint_share`, z-score signals triggered.
5. Mitigations table: RATE_LIMIT and PROTECT_ENDPOINT rows appear, countdown running.
6. Incident panel: OPEN incident, Detected and Mitigated milestones stamping.

**Talking points:**
- "Mitigation fires 5–18 seconds after the flood starts — one 10-second window to collect features, then the offender-threshold check (`MIN_OFFENDER_REQUESTS = 50`) requires the IP to send ≥ 50 requests before we rate-limit it."
- "The endpoint protection rule applies on the first HIGH window; per-IP rate-limits arrive one window later."
- "All rules have a TTL — nothing is permanent."

---

### Phase 3 — Replica failure (recovery demo)

```powershell
.\scripts\demo.ps1   # then choose [5] to hard-kill app1
```

**Dashboard should show:** app1 → RESTARTING (within ~6 s), then RESTARTED, then HEALTHY after two clean health probes.  Nginx passive failover (`proxy_next_upstream`) means users see no errors during the outage.

**Talking point:** "The Recovery Runner polls every 2 seconds. After 3 failures it calls `container.restart()` via the Docker SDK. After 2 consecutive healthy responses, it forces a Nginx reload so the new container IP is re-resolved by DNS."

---

### Phase 4 — Cooldown and rollback

Let traffic stop.  After 3 consecutive LOW windows the calm-period rollback fires automatically.

**Dashboard should show:** Mitigations expire → "0 active", incident closes (CLOSED badge), Risk Timeline goes green, Metric cards populate.

**Talking point:** "Every mitigation action has an expiry time. The calm-window rollback is an extra safety net: 30 seconds of clean traffic and all rules are cleared."

---

### Phase 5 — Results

```powershell
.\scripts\collect_results.ps1
# or in demo.ps1 choose [6]
```

Walk through detection latency, mitigation latency, availability, legit success rate.

---

## If something goes wrong

| Symptom | Fix |
|---|---|
| Dashboard blank | Hard-refresh (`Ctrl+Shift+R`). Check backend: `Invoke-WebRequest http://localhost:8000/api/v1/health -UseBasicParsing` |
| Attacker not blocked | Check protection: `.\scripts\demo_check.ps1`. Then `.\scripts\reset_demo.ps1 -ClearHistory` |
| Replica stuck in RESTARTING | `.\scripts\reset_demo.ps1 -ClearHistory` |
| Last resort | `.\scripts\down.ps1`, `.\scripts\up.ps1`, `.\scripts\reset_demo.ps1 -ClearHistory`, `.\scripts\demo_check.ps1` |
| npm not found | `cd frontend; npm install; npm run dev` |

---

## Honest limitations

| Limitation | Detail |
|---|---|
| Simulated attacks | Source IPs are faked via `X-Forwarded-For` from `demo_traffic.py` running on the same machine. A real attacker would use thousands of IPs from many networks. |
| Docker socket recovery | The recovery manager restarts containers by calling the Docker daemon directly. In production a container orchestrator (Kubernetes, ECS) would handle this. |
| Single machine | All containers run on one laptop. CPU contention between app1/app2 and the traffic generator can affect latency numbers. |
| Simulated source IPs | Nginx `set_real_ip_from 0.0.0.0/0` trusts the `X-Forwarded-For` header — safe only in this lab environment. |
| Mitigation delay | 5–18 s after the flood starts because: 10 s window + 50-request offender threshold. The endpoint protection rule fires one window earlier than per-IP rate-limits. |
| Availability counting | 429 (rate-limited) responses count as "served" in `ok_requests` (status < 500). This inflates availability slightly. |
| Legit success rate | Without a client retry: ~94.8 %. With one retry: ~100 %. The demo uses no retry in `demo_traffic.py`. |
| Baseline cold start | The statistical detector is blind for the first 30 windows (~5 minutes) until `InMemoryBaselineStore` accumulates enough samples. The CSV baseline pre-seeds it. |

---

## Q & A cheat sheet

**Why not just use AWS Shield?**  
Shield costs $3,000/month minimum for Advanced and abstracts all the detection. This project shows the detection and mitigation logic explicitly — it is a learning exercise, not a product replacement.

**How do you tell an attack from a flash crowd?**  
A flash crowd has many different source IPs (`unique_ips` ≈ normal), low per-IP share, and no endpoint concentration.  An attack has a small number of IPs each sending hundreds of requests (`top_ip_share` high, `top_endpoint_share` high).  The rule detector catches the shape; the statistical detector catches the volume anomaly against the learned baseline.

**What are the limits of this approach?**  
Slow-rate attacks (< 50 req per 10 s per IP) stay under the offender threshold.  Distributed attacks with thousands of IPs would not trigger `top_ip_share`.  The P95/P99 baselines are calibrated on 10-second windows from the demo site — they would need recalibration for production traffic.

**How would this scale?**  
Replace the single-node Nginx with a cluster behind a load balancer.  Move the backend to a stateless process and share the baseline/incident state via Redis.  Replace in-process mitigation with calls to WAF APIs (AWS WAF, Cloudflare, etc.).

**Which algorithms?**  
Rule-based threshold detector (Member 2), z-score statistical detector against a Welford online mean/std baseline (Member 2), P99 outlier detector from a calibration CSV (Member 1), multi-signal persistence (≥ 3 indicators over P95 for 2 consecutive windows), temporal persistence (request rate over P95 for 3 consecutive windows).  The final score is the maximum across all detectors with a two-signal guard before escalating to HIGH or CRITICAL.
