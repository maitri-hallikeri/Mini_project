"""
Tests for the CSV baseline pre-seeder (docs: orchestrator/baseline_seeder.py).
"""

from __future__ import annotations

from datetime import UTC, datetime

from app.modules.traffic_analysis.baseline import InMemoryBaselineStore
from app.orchestrator.baseline_seeder import (
    CSV_TO_PROFILE,
    DEFAULT_BASELINE_CSV,
    seed_baseline_store,
)


def test_seeded_store_returns_profile_immediately() -> None:
    """Without seeding the store returns None for the first 30 windows."""
    store = InMemoryBaselineStore()
    assert store.get(datetime(2026, 1, 23, 10, 0, tzinfo=UTC)) is None

    seed_baseline_store(store, DEFAULT_BASELINE_CSV)
    profile = store.get(datetime(2026, 1, 23, 10, 0, tzinfo=UTC))
    assert profile is not None
    assert profile.sample_count >= 30


def test_seeded_means_match_the_csv() -> None:
    import csv

    with DEFAULT_BASELINE_CSV.open(newline="", encoding="utf-8") as f:
        rows = {r[""]: r for r in csv.DictReader(f)}

    store = InMemoryBaselineStore()
    seed_baseline_store(store, DEFAULT_BASELINE_CSV)
    profile = store.get(datetime(2026, 1, 23, 14, 0, tzinfo=UTC))

    for csv_name, profile_name in CSV_TO_PROFILE.items():
        expected_mean = float(rows[csv_name]["mean"])
        expected_std = float(rows[csv_name]["std"])
        stats = getattr(profile, profile_name)["14"]
        assert stats.mean == expected_mean, f"{csv_name} -> {profile_name} mean"
        assert stats.std == expected_std, f"{csv_name} -> {profile_name} std"


def test_seeded_all_24_hours_for_mapped_features() -> None:
    store = InMemoryBaselineStore()
    seed_baseline_store(store, DEFAULT_BASELINE_CSV)
    profile = store.get(datetime(2026, 1, 23, 3, 0, tzinfo=UTC))
    for profile_name in CSV_TO_PROFILE.values():
        buckets = getattr(profile, profile_name)
        assert set(buckets.keys()) == {str(h) for h in range(24)}, profile_name


def test_seeding_keeps_learning() -> None:
    """update() after seeding must keep the accumulators coherent."""
    from app.schemas.traffic import WindowFeatures

    store = InMemoryBaselineStore()
    seed_baseline_store(store, DEFAULT_BASELINE_CSV)

    start = datetime(2026, 1, 23, 10, 0, 0, tzinfo=UTC)
    features = WindowFeatures(
        window_start=start,
        window_end=start,
        duration_s=10.0,
        total_requests=170,
        requests_per_sec=17.0,
        unique_ips=65,
        top_ip=None,
        top_ip_share=0.0,
        max_requests_per_ip=3,
        mean_requests_per_ip=2.6,
        top_endpoint=None,
        top_endpoint_share=0.0,
        status_4xx_rate=0.0,
        status_5xx_rate=0.0,
        avg_latency_ms=55.0,
        p95_latency_ms=60.0,
        burstiness=0.1,
    )
    store.update(features)
    profile = store.get(start)
    assert profile.sample_count == 31  # 30 seeded + 1 learned
