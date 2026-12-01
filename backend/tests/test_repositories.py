"""
Round-trip tests for the Windows and Risk repositories (in-memory SQLite).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.models.base import Base
from app.repositories.risk import RiskRepository
from app.repositories.windows import WindowRepository
from app.schemas.detection import RiskAssessment, RiskLevel, Scenario, SignalEvidence
from app.schemas.traffic import WindowFeatures

WINDOW_START = datetime(2026, 1, 23, 10, 0, 0, tzinfo=UTC)
WINDOW_END = WINDOW_START + timedelta(seconds=10)


@pytest.fixture()
def session():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    with factory() as s:
        yield s


def make_features(start: datetime) -> WindowFeatures:
    return WindowFeatures(
        window_start=start,
        window_end=start + timedelta(seconds=10),
        duration_s=10.0,
        total_requests=100,
        requests_per_sec=10.0,
        unique_ips=12,
        top_ip="10.0.0.1",
        top_ip_share=0.2,
        max_requests_per_ip=20,
        mean_requests_per_ip=8.3,
        top_endpoint="/api/items",
        top_endpoint_share=0.4,
        status_4xx_rate=0.01,
        status_5xx_rate=0.0,
        avg_latency_ms=42.0,
        p95_latency_ms=80.0,
        burstiness=0.5,
    )


def make_assessment(start: datetime, level: RiskLevel, score: float) -> RiskAssessment:
    return RiskAssessment(
        window_start=start,
        window_end=start + timedelta(seconds=10),
        score=score,
        level=level,
        scenario=Scenario.ENDPOINT_FLOOD,
        signals=[
            SignalEvidence(
                name="top_ip_share",
                observed_value=0.9,
                baseline_value=0.2,
                threshold=0.5,
                deviation=22.0,
                weight=0.3,
                triggered=True,
                description="test signal",
            )
        ],
        offending_ips=["10.0.0.1"],
        offending_endpoints=["/api/items"],
        detectors_used=["RuleDetector", "StatisticalDetector", "P99Detector"],
    )


class TestWindowRepository:
    def test_add_and_get_round_trip(self, session) -> None:
        repo = WindowRepository(session)
        row = repo.add(make_features(WINDOW_START))
        assert row.id is not None

        fetched = repo.get(row.id)
        assert fetched is not None
        assert fetched.total_requests == 100

        # The ORM row converts back into the shared schema losslessly.
        features = fetched.to_features()
        assert features.total_requests == 100
        assert features.requests_per_sec == 10.0
        assert features.top_endpoint == "/api/items"
        assert features.duration_s == 10.0

    def test_list_orders_newest_first_and_filters_since(self, session) -> None:
        repo = WindowRepository(session)
        for i in range(5):
            repo.add(make_features(WINDOW_START + timedelta(seconds=10 * i)))

        rows = repo.list(limit=10)
        assert len(rows) == 5
        starts = [r.window_start for r in rows]
        assert starts == sorted(starts, reverse=True)

        cutoff = WINDOW_START + timedelta(seconds=20)
        recent = repo.list(limit=10, since=cutoff)
        assert len(recent) == 3

    def test_list_respects_limit(self, session) -> None:
        repo = WindowRepository(session)
        for i in range(5):
            repo.add(make_features(WINDOW_START + timedelta(seconds=10 * i)))
        assert len(repo.list(limit=2)) == 2


class TestRiskRepository:
    def test_add_latest_and_list_round_trip(self, session) -> None:
        repo = RiskRepository(session)
        assert repo.latest() is None

        repo.add(make_assessment(WINDOW_START, RiskLevel.MEDIUM, 40.0))
        row = repo.add(make_assessment(WINDOW_START + timedelta(seconds=10), RiskLevel.HIGH, 75.0))

        latest = repo.latest()
        assert latest is not None
        assert latest.id == row.id
        assert latest.level == "HIGH"

        schema = latest.to_schema()
        assert schema.level == RiskLevel.HIGH
        assert schema.score == 75.0
        assert schema.signals[0].name == "top_ip_share"
        assert schema.signals[0].triggered is True
        assert schema.offending_ips == ["10.0.0.1"]
        assert "P99Detector" in schema.detectors_used

        history = repo.list(limit=10)
        assert len(history) == 2
        assert history[0].level == "HIGH"  # newest first

    def test_list_filters_since(self, session) -> None:
        repo = RiskRepository(session)
        repo.add(make_assessment(WINDOW_START, RiskLevel.MEDIUM, 40.0))
        repo.add(make_assessment(WINDOW_START + timedelta(seconds=30), RiskLevel.LOW, 5.0))

        cutoff = WINDOW_START + timedelta(seconds=10)
        recent = repo.list(limit=10, since=cutoff)
        assert len(recent) == 1
        assert recent[0].level == "LOW"

    def test_get_by_id(self, session) -> None:
        repo = RiskRepository(session)
        row = repo.add(make_assessment(WINDOW_START, RiskLevel.LOW, 0.0))
        assert repo.get(row.id).id == row.id
        assert repo.get(99999) is None
