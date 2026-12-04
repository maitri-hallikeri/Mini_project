"""
Integration tests for the full pipeline cycle.

Drives the REAL ``Pipeline.run_cycle()`` end to end against a temporary
access-log file and an in-memory SQLite database:

  log file (append) → NginxLogSource → FixedWindowAggregator →
  WindowFeatureExtractor → seeded baseline → DetectionRunner →
  repositories (persist) → event bus (risk_update).

The flood case proves that a HIGH window is persisted and published;
the normal case proves baseline learning continues from LOW windows.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.models.base import Base
from app.modules.traffic_analysis.baseline import InMemoryBaselineStore
from app.modules.traffic_analysis.features import WindowFeatureExtractor
from app.modules.traffic_analysis.log_source import NginxLogSource
from app.modules.traffic_analysis.windowing import FixedWindowAggregator
from app.orchestrator.baseline_seeder import DEFAULT_BASELINE_CSV, seed_baseline_store
from app.orchestrator.detection_runner import DetectionRunner
from app.orchestrator.pipeline import Pipeline
from app.repositories.risk import RiskRepository
from app.repositories.windows import WindowRepository
from app.schemas.detection import RiskLevel


class RecordingBus:
    """Stands in for the EventBus; records every published event."""

    def __init__(self) -> None:
        self.events: list[dict] = []

    async def publish(self, event_type: str, payload: object) -> None:
        self.events.append({"type": event_type, "payload": payload})


def build_pipeline(log_path: Path, bus: RecordingBus, baseline_store: InMemoryBaselineStore):
    from app.core.config import get_settings
    from app.modules.detection.engine import DetectionEngine
    from app.modules.detection.multi_signal_persistence import MultiSignalPersistenceDetector
    from app.modules.detection.p99_detector import P99Detector
    from app.modules.detection.risk_scoring import WeightedRiskScorer
    from app.modules.detection.rules import RuleDetector
    from app.modules.detection.statistical import StatisticalDetector
    from app.modules.detection.temporal_persistence import TemporalPersistenceDetector

    settings = get_settings()

    engine = DetectionEngine(
        detectors=[RuleDetector(), StatisticalDetector()],
        scorer=WeightedRiskScorer(),
    )
    runner = DetectionRunner(
        engine=engine,
        p99=P99Detector(DEFAULT_BASELINE_CSV),
        multi=MultiSignalPersistenceDetector(baseline_path=DEFAULT_BASELINE_CSV),
        temporal=TemporalPersistenceDetector(baseline_path=DEFAULT_BASELINE_CSV),
    )

    db_engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=db_engine)
    session_factory = sessionmaker(bind=db_engine, autoflush=False, autocommit=False)

    pipeline = Pipeline(
        log_source=NginxLogSource(str(log_path)),
        window_aggregator=FixedWindowAggregator(settings.WINDOW_SECONDS),
        feature_extractor=WindowFeatureExtractor(),
        baseline_store=baseline_store,
        detection_runner=runner,
        mitigation_ctrl=None,
        health_checker=None,
        recovery_manager=None,
        session_factory=session_factory,
        bus=bus,
    )
    return pipeline, session_factory


@pytest.fixture()
def log_file(tmp_path: Path) -> Path:
    """An empty access log; the first cycle opens it, then lines are appended."""
    path = tmp_path / "access.log"
    path.write_text("", encoding="utf-8")
    return path


def append_lines(path: Path, lines: list[str]) -> None:
    with path.open("a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


class TestRunCycle:
    def test_flood_window_is_detected_persisted_and_published(
        self, log_file: Path
    ) -> None:
        from tests.data.generate_logs import flood_3ip_search

        bus = RecordingBus()
        store = InMemoryBaselineStore()
        seed_baseline_store(store, DEFAULT_BASELINE_CSV)
        pipeline, session_factory = build_pipeline(log_file, bus, store)

        # Cycle 1 opens the (empty) log file.
        asyncio.run(pipeline.run_cycle())
        assert bus.events == []

        # Append the flood and run cycle 2: the window is complete
        # (timestamps are in the past) so it must be processed.
        append_lines(log_file, flood_3ip_search())
        asyncio.run(pipeline.run_cycle())

        # At least one risk_update event (incident_opened may also be present).
        risk_events = [e for e in bus.events if e["type"] == "risk_update"]
        assert len(risk_events) == 1
        event = risk_events[0]
        assert event["type"] == "risk_update"
        payload = event["payload"]
        assert payload["level"] in ("HIGH", "CRITICAL")
        assert payload["score"] >= 50
        assert "/search" in payload["offending_endpoints"]
        assert any(s["triggered"] for s in payload["signals"])
        assert len(payload["detectors_used"]) >= 3

        # The window and the assessment are both persisted.
        with session_factory() as session:
            windows = WindowRepository(session).list(limit=10)
            assert len(windows) == 1
            assert windows[0].total_requests == 1200
            assert windows[0].requests_per_sec == pytest.approx(120.0, abs=1.0)

            latest = RiskRepository(session).latest()
            assert latest is not None
            schema = latest.to_schema()
            assert schema.level in (RiskLevel.HIGH, RiskLevel.CRITICAL)
            assert schema.offending_endpoints == ["/search"]

    def test_normal_window_is_low_and_updates_baseline(
        self, log_file: Path
    ) -> None:
        from tests.data.generate_logs import normal_traffic

        bus = RecordingBus()
        store = InMemoryBaselineStore()
        seed_baseline_store(store, DEFAULT_BASELINE_CSV)
        # Snapshot the seeded requests_per_sec mean for hour 10 to prove
        # the LOW window moved it.
        seeded_mean = store._means["requests_per_sec:10"]  # noqa: SLF001

        pipeline, session_factory = build_pipeline(log_file, bus, store)
        asyncio.run(pipeline.run_cycle())
        append_lines(log_file, normal_traffic())
        asyncio.run(pipeline.run_cycle())

        assert len(bus.events) == 1
        assert bus.events[0]["payload"]["level"] == "LOW"

        # Baseline learning: the mean for hour 10 shifted toward 16.0.
        learned_mean = store._means["requests_per_sec:10"]  # noqa: SLF001
        assert learned_mean != seeded_mean

        with session_factory() as session:
            windows = WindowRepository(session).list(limit=10)
            assert len(windows) == 1
            assert windows[0].total_requests == 160

            latest = RiskRepository(session).latest()
            assert latest is not None
            assert latest.level == "LOW"


class TestNginxLogSourceMissingFile:
    def test_missing_log_returns_empty(self, tmp_path: Path) -> None:
        """NginxLogSource must cope with a not-yet-existing log file."""
        source = NginxLogSource(str(tmp_path / "does-not-exist.log"))
        assert source.read_new_records() == []
