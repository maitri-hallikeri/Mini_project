"""CLOUDSHIELD demo website — one container per replica (app1, app2).

Deliberately simple: no database, no auth. Endpoints:

  GET  /                     -> small HTML page
  GET  /api/items?limit=N    -> item list from memory
  GET  /search?q=...         -> CPU-bound search (duration from SEARCH_WORK_MS)
  GET  /health               -> 200 {"status":"ok"} (503 after /admin/health/fail)
  POST /admin/health/fail    -> makes /health return 503
  POST /admin/health/recover -> makes /health return 200 again

Every response carries an ``X-Served-By`` header with the container name so
the smoke test can verify that both replicas serve traffic.
"""

from __future__ import annotations

import os
import socket
import time

from fastapi import FastAPI, Query
from fastapi.responses import HTMLResponse, JSONResponse

CONTAINER_NAME: str = os.getenv("CONTAINER_NAME", socket.gethostname())
SEARCH_WORK_MS: int = int(os.getenv("SEARCH_WORK_MS", "30"))

app = FastAPI(title="CLOUDSHIELD demo site")

# Small in-memory catalogue (50 items across 4 categories).
_CATEGORIES = ["tools", "books", "toys", "food"]
ITEMS: list[dict] = [
    {
        "id": i,
        "name": f"item-{i:03d}",
        "category": _CATEGORIES[i % 4],
        "price": round(1.5 * i, 2),
    }
    for i in range(1, 51)
]

# Failure flag toggled by the admin endpoints (used to demo health checking).
_health_failed: bool = False


def _burn_cpu(duration_ms: int) -> int:
    """Busy-wait for ``duration_ms`` milliseconds doing trivial arithmetic."""
    deadline = time.perf_counter() + duration_ms / 1000.0
    counter = 0
    while time.perf_counter() < deadline:
        counter = (counter + 1) % 1000003
    return counter


@app.middleware("http")
async def add_served_by_header(request, call_next):
    """Stamp every response with the serving container's name."""
    response = await call_next(request)
    response.headers["X-Served-By"] = CONTAINER_NAME
    return response


@app.get("/", response_class=HTMLResponse, summary="Small HTML home page")
def home() -> str:
    """Return a small HTML page so the proxy logs realistic 200 responses."""
    return (
        "<!doctype html><html><head><title>CLOUDSHIELD demo</title></head>"
        f"<body style='font-family:sans-serif'>"
        "<h1>CLOUDSHIELD Demo Site</h1>"
        f"<p>Served by <b>{CONTAINER_NAME}</b>.</p>"
        "</body></html>"
    )


@app.get("/api/items", summary="List items from memory")
def list_items(limit: int = Query(default=50, ge=1, le=100)) -> dict:
    """Return up to ``limit`` items from the in-memory catalogue."""
    return {
        "count": min(limit, len(ITEMS)),
        "items": ITEMS[:limit],
        "served_by": CONTAINER_NAME,
    }


@app.get("/search", summary="CPU-bound search")
def search(q: str = Query(default="")) -> dict:
    """
    Simulate a CPU-heavy endpoint.

    The busy-loop duration is controlled by ``SEARCH_WORK_MS`` (default 30)
    so a flood of /search requests can visibly exhaust the 0.5-CPU limit.
    """
    _burn_cpu(SEARCH_WORK_MS)
    needle = q.lower()
    results = [it for it in ITEMS if needle in it["name"]] if needle else ITEMS[:5]
    return {"query": q, "results": results, "served_by": CONTAINER_NAME}


@app.get("/health", response_model=None, summary="Replica health endpoint")
def health() -> JSONResponse | dict:
    """Return 503 after ``POST /admin/health/fail`` until ``/admin/health/recover``."""
    if _health_failed:
        return JSONResponse(status_code=503, content={"status": "unhealthy"})
    return {"status": "ok"}


@app.post("/admin/health/fail", summary="Force health failure (demo)")
def fail_health() -> dict:
    """Make ``GET /health`` return 503 until recovery is triggered."""
    global _health_failed  # PLW0603: intentional module-level flag
    _health_failed = True
    return {"status": "failing", "served_by": CONTAINER_NAME}


@app.post("/admin/health/recover", summary="Clear health failure (demo)")
def recover_health() -> dict:
    """Make ``GET /health`` return 200 again."""
    global _health_failed  # PLW0603: intentional module-level flag
    _health_failed = False
    return {"status": "ok", "served_by": CONTAINER_NAME}
