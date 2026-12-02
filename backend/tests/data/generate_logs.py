"""Generate the sample access logs used by the pipeline tests.

Run from the backend directory:

    .venv\\Scripts\\python.exe tests\\data\\generate_logs.py

Produces (in tests/data/):
  normal_traffic.log    — ~16 rps, 65 IPs, spread endpoints  → LOW
  flood_3ip_search.log  — 120 rps, 3 IPs, all /search, slow  → HIGH
  spike_many_ips.log    — 50 rps, 150 IPs, hot /flash page   → MEDIUM

All lines use the cloudshield_combined format (see
backend/tests/test_nginx_log_format.py) with timestamps inside a single
10-second window on 23/Jan/2026, safely in the past so the aggregator
pops them immediately.
"""

from __future__ import annotations

import random
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent
DAY = "23/Jan/2026"

# The (ip, path, status, latency_s, second) tuples are deterministic via a
# fixed seed so the generated logs are reproducible.
random.seed(42)


def line(ip: str, second: int, path: str, status: int, latency_s: float, method: str = "GET") -> str:
    # All sample lines sit in the 10:00:00-10:00:09 window (seconds 0-9).
    return (
        f'{ip} - - [{DAY}:10:00:{second:02d} +0000] '
        f'"{method} {path} HTTP/1.1" {status} 512 "-" "test/1.0" '
        f"{latency_s:.3f} 172.18.0.2:8000"
    )


def normal_traffic() -> list[str]:
    """~160 requests from 65 IPs, spread over 5 endpoints, ~10% 404s."""
    ips = [f"10.1.0.{i}" for i in range(1, 66)]
    paths = ["/", "/api/items", "/search", "/about", "/health"] * 32  # 160 entries
    lines = []
    for i, path in enumerate(paths):
        second = i % 10
        ip = ips[i % 65]
        status = 404 if i % 10 == 0 else 200
        latency = random.uniform(0.040, 0.070)
        lines.append(line(ip, second, path, status, latency))
    return lines


def flood_3ip_search() -> list[str]:
    """1200 requests from 3 IPs, all against /search, 400 ms each."""
    ips = ["10.9.8.1", "10.9.8.2", "10.9.8.3"]
    lines = []
    for i in range(1200):
        second = i % 10
        ip = ips[i % 3]
        lines.append(line(ip, second, "/search?q=flood", 200, 0.400))
    return lines


def spike_many_ips() -> list[str]:
    """500 requests from 150 IPs, 70% against the hot /flash page."""
    ips = [f"10.5.0.{i}" for i in range(1, 151)]
    hot = ["/flash"] * 7
    rest = ["/", "/api/items", "/search", "/health"]
    lines = []
    for i in range(500):
        second = i % 10
        ip = ips[i % 150]
        path = hot[i % len(hot)] if (i % 10) < 7 else rest[i % len(rest)]
        latency = random.uniform(0.050, 0.070)
        lines.append(line(ip, second, path, 200, latency))
    return lines


def flood_3ip_300() -> list[str]:
    """300 requests from 3 IPs (100 each), all /search, 400 ms each."""
    ips = ["10.9.8.1", "10.9.8.2", "10.9.8.3"]
    lines = []
    for i in range(300):
        second = i % 10
        ip = ips[i % 3]
        lines.append(line(ip, second, "/search?q=flood", 200, 0.400))
    return lines


def main() -> None:
    for name, lines in (
        ("normal_traffic.log", normal_traffic()),
        ("flood_3ip_search.log", flood_3ip_search()),
        ("spike_many_ips.log", spike_many_ips()),
        ("flood_3ip_300.log", flood_3ip_300()),
    ):
        out = DATA_DIR / name
        out.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"wrote {out} ({len(lines)} lines)")


if __name__ == "__main__":
    main()
