"""
Pre-seed the InMemoryBaselineStore from backend/data/normal_baseline.csv.

Owner: Member 3 (backend core / orchestrator).

Without seeding, ``InMemoryBaselineStore.get()`` returns ``None`` for the
first 30 windows (~5 minutes) and the StatisticalDetector is blind during
cold start.  The CSV recorded during the traffic-analysis calibration
(see docs/INTEGRATION_AUDIT.md section 5) already contains per-feature
mean / std for normal traffic, so the store is seeded for ALL 24 hour
buckets with ``SAMPLES_PER_HOUR`` synthetic samples, giving
``sample_count >= 30`` from the first cycle.

CSV → BaselineProfile feature mapping
-------------------------------------
The CSV rows are named after the original detector's feature names; the
BaselineProfile uses the shared-schema names:

  CSV row                        BaselineProfile feature
  ----------------------------   -----------------------
  requests_per_second        →   requests_per_sec
  unique_source_ips          →   unique_ips
  max_endpoint_concentration →   top_endpoint_share
  avg_latency_ms             →   avg_latency_ms

Skipped CSV rows (no matching BaselineProfile feature):
  max_requests_per_ip, p95_latency_ms, error_rate, rate_limit_rate.
  (The P99/persistence detectors read these directly from the same CSV,
  so the values are not lost — the baseline profile simply has no fields
  for them.  ``error_rate`` covers 4xx+5xx whereas the profile's
  ``status_5xx_rate`` covers only 5xx, so the two are NOT equivalent.)

Profile features with no CSV row (left empty, never trigger):
  top_ip_share, status_5xx_rate.

The seeding writes directly into the store's Welford accumulators
(``_counts`` / ``_means`` / ``_m2``) so that later ``update()`` calls from
LOW-risk windows continue learning from the seeded values.
"""

from __future__ import annotations

import csv
import logging
from datetime import UTC, datetime
from pathlib import Path

from app.modules.traffic_analysis.baseline import InMemoryBaselineStore

logger = logging.getLogger(__name__)

# Synthetic sample count per (feature, hour) bucket.  Must keep the store's
# MIN_SAMPLES (30) satisfied, hence >= 30.
SAMPLES_PER_HOUR = 30

# CSV row name -> BaselineProfile feature name.
CSV_TO_PROFILE: dict[str, str] = {
    "requests_per_second": "requests_per_sec",
    "unique_source_ips": "unique_ips",
    "max_endpoint_concentration": "top_endpoint_share",
    "avg_latency_ms": "avg_latency_ms",
}

# Default location of the calibration CSV (same default the P99 detector uses):
# backend/data/normal_baseline.csv — in the container: /app/data/normal_baseline.csv.
DEFAULT_BASELINE_CSV = Path(__file__).resolve().parents[2] / "data" / "normal_baseline.csv"


def seed_baseline_store(
    store: InMemoryBaselineStore,
    csv_path: Path | str | None = None,
    samples_per_hour: int = SAMPLES_PER_HOUR,
) -> dict[str, str]:
    """
    Seed ``store`` for all 24 hours from the calibration CSV.

    Args:
        store:           The (freshly constructed) baseline store to seed.
        csv_path:        Path to normal_baseline.csv; defaults to
                         ``backend/data/normal_baseline.csv``.
        samples_per_hour: Synthetic per-bucket sample count (>= 30).

    Returns:
        The CSV→profile feature mapping that was applied (for logging).

    Raises:
        FileNotFoundError: If the CSV does not exist.
        ValueError: If a mapped CSV row is missing its mean/std columns.
    """
    if samples_per_hour < 30:
        raise ValueError("samples_per_hour must be >= 30 (the store's MIN_SAMPLES)")

    path = Path(csv_path) if csv_path is not None else DEFAULT_BASELINE_CSV
    if not path.is_file():
        raise FileNotFoundError(f"baseline CSV not found: {path}")

    # Read mean and std for every CSV row.
    stats: dict[str, tuple[float, float]] = {}
    with path.open("r", newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            feature = (row.get("feature") or row.get("") or "").strip()
            if not feature:
                continue
            try:
                mean = float(row["mean"])
                std = float(row["std"])
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError(f"bad mean/std for CSV row {feature!r}: {exc}") from exc
            stats[feature] = (mean, std)

    # Write the Welford accumulators for all 24 hours of each mapped feature.
    for csv_name, profile_name in CSV_TO_PROFILE.items():
        if csv_name not in stats:
            raise ValueError(f"CSV row {csv_name!r} missing from {path}")
        mean, std = stats[csv_name]
        variance = std * std
        for hour in range(24):
            key = f"{profile_name}:{hour}"
            store._counts[key] = samples_per_hour          # noqa: SLF001 (seed by design)
            store._means[key] = mean                        # noqa: SLF001
            store._m2[key] = samples_per_hour * variance    # noqa: SLF001

    # Mark the store as ready (sample_count >= MIN_SAMPLES).
    store._sample_count = max(store._sample_count, samples_per_hour)  # noqa: SLF001
    store._last_updated = datetime.now(UTC)                           # noqa: SLF001

    skipped = sorted(set(stats) - set(CSV_TO_PROFILE))
    logger.info(
        "Baseline seeded from %s: mapped %s; skipped CSV rows (no profile field): %s",
        path,
        sorted(CSV_TO_PROFILE),
        skipped,
    )
    return dict(CSV_TO_PROFILE)
