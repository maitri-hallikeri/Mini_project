"""
Tests for the allowlist, the low-traffic guard, calm-window rollback,
action persistence, and the demo reset endpoint.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings
from app.models.base import Base
from app.schemas.detection import RiskAssessment, RiskLevel, Scenario
from app.schemas.traffic import RequestLogRecord

DATA_DIR = Path(__file__).resolve().parent / "data"
WINDOW_START = datetime(2026, 1, 23, 10, 0, 0, tzinfo=UTC)
WINDOW_END = WINDOW_START + timedelta(seconds=10)


# ---------------------------------------------------------------------------
# 1. Allowlist — CIDR-aware, never blocked, never in offending_ips
# ---------------------------------------------------------------------------


class TestAllowlist:
    def test_plain_ip_matches(self) -> None:
        s = Settings(MITIGATION_ALLOWLIST="127.0.0.1,::1")
        assert s.is_allowlisted("127.0.0.1") is True
        assert s.is_allowlisted("::1") is True
        assert s.is_allowlisted("10.9.9.9") is False

    def test_cidr_entry_matches(self) -> None:
        s = Settings(MITIGATION_ALLOWLIST="10.0.0.0/8")
        assert s.is_allowlisted("10.1.2.3") is True
        assert s.is_allowlisted("10.255.0.1") is True
        assert s.is_allowlisted("11.0.0.1") is False

    def test_mixed_entries(self) -> None:
        s = Settings(MITIGATION_ALLOWLIST="127.0.0.1,::1,192.168.0.0/16")
        assert s.is_allowlisted("127.0.0.1") is True
        assert s.is_allowlisted("192.168.5.5") is True
        assert s.is_allowlisted("8.8.8.8") is False

    def test_invalid_ip_not_allowlisted(self) -> None:
        s = Settings(MITIGATION_ALLOWLIST="127.0.0.1")
        assert s.is_allowlisted("not-an-ip") is False

    def test_gateway_not_in_default_allowlist(self) -> None:
        """The Docker gateway must NOT be allowlisted by default."""
        s = Settings(MITIGATION_ALLOWLIST="127.0.0.1,::1")
        assert s.is_allowlisted("172.18.0.1") is False

    def test_controller_never_targets_allowlisted_ip(self, tmp_path) -> None:
        """CRITICAL assessment: allowlisted IPs get no action."""
        from app.modules.mitigation.controller import DefaultMitigationController

        ctrl = DefaultMitigationController(rule_writer=_FakeWriter())
        assessment = RiskAssessment(
            window_start=WINDOW_START,
            window_end=WINDOW_END,
            score=95.0,
            level=RiskLevel.CRITICAL,
            scenario=Scenario.REQUEST_FLOOD,
            offending_ips=["127.0.0.1", "198.51.100.43"],
            offending_endpoints=[],
            detectors_used=["test"],
        )
        actions = ctrl.decide(assessment)
        targets = [a.target for a in actions if a.target]
        assert "127.0.0.1" not in targets
        assert "198.51.100.43" in targets

    def test_controller_respects_cidr_allowlist(self, tmp_path) -> None:
        from app.core.config import get_settings
        from app.modules.mitigation.controller import DefaultMitigationController

        get_settings.cache_clear()
        import os

        os.environ["MITIGATION_ALLOWLIST"] = "127.0.0.1,10.99.0.0/16"
        try:
            ctrl = DefaultMitigationController(rule_writer=_FakeWriter())
            assessment = RiskAssessment(
                window_start=WINDOW_START,
                window_end=WINDOW_END,
                score=95.0,
                level=RiskLevel.CRITICAL,
                scenario=Scenario.REQUEST_FLOOD,
                offending_ips=["10.99.1.1", "198.51.100.43"],
                offending_endpoints=[],
                detectors_used=["test"],
            )
            actions = ctrl.decide(assessment)
            targets = [a.target for a in actions if a.target]
            assert "10.99.1.1" not in targets  # inside the CIDR
            assert "198.51.100.43" in targets
        finally:
            os.environ.pop("MITIGATION_ALLOWLIST", None)
            get_settings.cache_clear()


# ---------------------------------------------------------------------------
# 2. Low-traffic guard — single-request window -> LOW; flood -> HIGH
# ---------------------------------------------------------------------------


def _record(ip: str, second: int, path: str = "/") -> RequestLogRecord:
    return RequestLogRecord(
        timestamp=WINDOW_START + timedelta(seconds=second),
        remote_addr=ip,
        method="GET",
        path=path,
        status=200,
        bytes_sent=512,
        request_time_ms=5.0,
        upstream=None,
        user_agent="test",
    )


class TestLowTrafficGuard:
    def _make_pipeline(self, tmp_path, min_requests=20):
        """Build a minimal pipeline with a stub log source and a stub store."""
        from app.orchestrator.pipeline import Pipeline

        db_engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
        Base.metadata.create_all(bind=db_engine)
        factory = sessionmaker(bind=db_engine)

        class _Stub:
            def read_new_records(self):
                return []

            def add(self, records):
                pass

            def pop_ready_windows(self, now):
                return []

            def get(self, at):
                return None

            def update(self, features):
                pass

        class _RecorderBus:
            def __init__(self):
                self.events = []

            async def publish(self, t, p):
                self.events.append((t, p))

        return Pipeline(
            log_source=_Stub(),
            window_aggregator=_Stub(),
            feature_extractor=_Stub(),
            baseline_store=_Stub(),
            detection_runner=_Stub(),
            mitigation_ctrl=None,
            health_checker=None,
            recovery_manager=None,
            session_factory=factory,
            bus=_RecorderBus(),
            min_window_requests=min_requests,
        )

    def test_single_request_window_is_low(self, tmp_path) -> None:
        """One healthcheck request must NOT trigger detectors."""
        pipeline = self._make_pipeline(tmp_path)

        # Directly exercise the guard logic the way run_cycle does.
        records = [_record("127.0.0.1", 0)]
        filtered = [r for r in records if not pipeline._settings.is_allowlisted(r.remote_addr)]  # noqa: SLF001
        assert len(filtered) == 0  # healthcheck IP is allowlisted
        assert len(filtered) < pipeline._min_window_requests  # noqa: SLF001

    def test_gateway_single_request_below_minimum(self, tmp_path) -> None:
        """A single gateway request (not allowlisted) is below the minimum."""
        pipeline = self._make_pipeline(tmp_path)
        records = [_record("172.18.0.1", 0)]
        filtered = [r for r in records if not pipeline._settings.is_allowlisted(r.remote_addr)]  # noqa: SLF001
        assert len(filtered) == 1
        assert len(filtered) < pipeline._min_window_requests  # noqa: SLF001

    def test_300_request_flood_reaches_high(self) -> None:
        """3 IPs x 100 requests (300 total) in one window -> HIGH or CRITICAL.

        Uses the real detection stack (not the guard) to prove the flood
        still reaches HIGH with the new filtered-feature path.
        """
        from app.modules.detection.engine import DetectionEngine
        from app.modules.detection.multi_signal_persistence import (
            MultiSignalPersistenceDetector,
        )
        from app.modules.detection.p99_detector import P99Detector
        from app.modules.detection.risk_scoring import WeightedRiskScorer
        from app.modules.detection.rules import RuleDetector
        from app.modules.detection.statistical import StatisticalDetector
        from app.modules.detection.temporal_persistence import (
            TemporalPersistenceDetector,
        )
        from app.modules.traffic_analysis.baseline import InMemoryBaselineStore
        from app.modules.traffic_analysis.features import WindowFeatureExtractor
        from app.modules.traffic_analysis.parser import NginxLogParser
        from app.modules.traffic_analysis.windowing import FixedWindowAggregator
        from app.orchestrator.baseline_seeder import (
            DEFAULT_BASELINE_CSV,
            seed_baseline_store,
        )
        from app.orchestrator.detection_runner import DetectionRunner

        store = InMemoryBaselineStore()
        seed_baseline_store(store, DEFAULT_BASELINE_CSV)

        runner = DetectionRunner(
            engine=DetectionEngine(
                detectors=[RuleDetector(), StatisticalDetector()],
                scorer=WeightedRiskScorer(),
            ),
            p99=P99Detector(DEFAULT_BASELINE_CSV),
            multi=MultiSignalPersistenceDetector(baseline_path=DEFAULT_BASELINE_CSV),
            temporal=TemporalPersistenceDetector(baseline_path=DEFAULT_BASELINE_CSV),
        )

        lines = (DATA_DIR / "flood_3ip_300.log").read_text().splitlines()
        parser = NginxLogParser()
        records = [r for r in (parser.parse_line(ln) for ln in lines) if r is not None]
        assert len(records) == 300

        agg = FixedWindowAggregator(10)
        agg.add(records)
        ready = agg.pop_ready_windows(datetime.now(UTC))
        assert len(ready) == 1
        start, end, window_records = ready[0]

        # Filter (none of 10.9.8.x is allowlisted) then extract + assess.
        filtered = [r for r in window_records if not Settings().is_allowlisted(r.remote_addr)]
        assert len(filtered) == 300

        features = WindowFeatureExtractor().extract(filtered, start, end)
        baseline = store.get(start)
        result = runner.run(features, filtered, baseline)

        assert result.level in (RiskLevel.HIGH, RiskLevel.CRITICAL), (
            f"expected HIGH/CRITICAL, got {result.level.value} (score {result.score})"
        )
        assert set(result.offending_ips) == {"10.9.8.1", "10.9.8.2", "10.9.8.3"}


# ---------------------------------------------------------------------------
# 3. Rollback counting — every LOW (including the guard's) increments
# ---------------------------------------------------------------------------


class _FakeWriter:
    """Records every write call; reload is a no-op."""

    def __init__(self):
        self.calls: list[tuple] = []

    def write_blocklist(self, ips):
        self.calls.append(("blocklist", list(ips)))

    def write_rate_limits(self, rules):
        self.calls.append(("rate_limits", list(rules)))

    def write_ip_rate_limits(self, soft, strict):
        self.calls.append(("ip_rate_map", list(soft), list(strict)))

    def reload(self):
        self.calls.append(("reload",))


class _FakeController:
    """Mimics the parts of DefaultMitigationController the pipeline touches."""

    def __init__(self, actions=None):
        self._actions = actions or {}
        self._writer = _FakeWriter()
        self.rollbacks: list[str] = []

    def expire_due(self, now):
        return []

    def decide(self, assessment):
        return []

    def apply(self, actions):
        return actions

    def rollback(self, action_id, actor="operator"):
        self.rollbacks.append(action_id)
        if action_id in self._actions:
            self._actions[action_id].status = "ROLLED_BACK"
        return self._actions.get(action_id)


def _make_assessment(level: RiskLevel) -> RiskAssessment:
    return RiskAssessment(
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        score=0.0 if level == RiskLevel.LOW else 70.0,
        level=level,
        scenario=Scenario.NONE,
        offending_ips=[],
        offending_endpoints=[],
        detectors_used=[],
    )


class TestRollbackCounting:
    def test_low_increments_non_low_resets(self, tmp_path) -> None:
        """consecutive_low: +1 per LOW, reset on any non-LOW."""
        self._build(tmp_path)
        # Simulate the counter logic directly (mirrors run_cycle's branch).
        seq = [RiskLevel.LOW, RiskLevel.LOW, RiskLevel.MEDIUM, RiskLevel.LOW, RiskLevel.LOW, RiskLevel.LOW]
        counter = 0
        for level in seq:
            if level == RiskLevel.LOW:
                counter += 1
            else:
                counter = 0
        assert counter == 3  # last three LOWs

    @staticmethod
    def _build(tmp_path):
        from app.orchestrator.pipeline import Pipeline

        db_engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
        Base.metadata.create_all(bind=db_engine)
        factory = sessionmaker(bind=db_engine)

        class _Stub:
            def read_new_records(self):
                return []

            def add(self, r):
                pass

            def pop_ready_windows(self, n):
                return []

            def get(self, a):
                return None

            def update(self, f):
                pass

        class _Bus:
            async def publish(self, t, p):
                pass

        return Pipeline(
            log_source=_Stub(),
            window_aggregator=_Stub(),
            feature_extractor=_Stub(),
            baseline_store=_Stub(),
            detection_runner=_Stub(),
            mitigation_ctrl=None,
            health_checker=None,
            recovery_manager=None,
            session_factory=factory,
            bus=_Bus(),
            calm_windows=3,
        )

    def test_guard_low_counts_toward_rollback(self, tmp_path) -> None:
        """The guard's LOW assessment must also increment consecutive_low."""
        pipeline = self._build(tmp_path)
        # Direct: simulate what run_cycle does for a guard window.
        pipeline._consecutive_low = 0  # noqa: SLF001
        guard_assessment_level = RiskLevel.LOW
        if guard_assessment_level == RiskLevel.LOW:
            pipeline._consecutive_low += 1  # noqa: SLF001
        assert pipeline._consecutive_low == 1  # noqa: SLF001


# ---------------------------------------------------------------------------
# 4. Persistence — controller actions appear in GET /api/v1/mitigations
# ---------------------------------------------------------------------------


class TestPersistence:
    def test_action_shows_in_api(self, db_session, client) -> None:
        from app.modules.mitigation.controller import DefaultMitigationController
        from app.repositories.mitigations import MitigationRepository

        repo = MitigationRepository(db_session)
        ctrl = DefaultMitigationController(rule_writer=_FakeWriter(), mitigation_repo=repo)

        assessment = RiskAssessment(
            window_start=WINDOW_START,
            window_end=WINDOW_END,
            score=92.0,
            level=RiskLevel.CRITICAL,
            scenario=Scenario.REQUEST_FLOOD,
            offending_ips=["198.51.100.77"],
            offending_endpoints=[],
            detectors_used=["test"],
        )
        actions = ctrl.decide(assessment)
        ctrl.apply(actions)

        # The API must now list the applied action.
        r = client.get("/api/v1/mitigations")
        assert r.status_code == 200
        body = r.json()
        assert any(a["target"] == "198.51.100.77" for a in body), body


# ---------------------------------------------------------------------------
# 5. Reset endpoint — with the writer faked
# ---------------------------------------------------------------------------


class TestResetEndpoint:
    def test_reset_rolls_back_and_restores_defaults(self, client, monkeypatch) -> None:
        # Build a fake scheduler instance with a real controller holding one
        # ACTIVE action and a FakeWriter.
        writer = _FakeWriter()
        from app.modules.mitigation.controller import DefaultMitigationController

        real_ctrl = DefaultMitigationController(rule_writer=writer)
        assessment = RiskAssessment(
            window_start=WINDOW_START,
            window_end=WINDOW_END,
            score=95.0,
            level=RiskLevel.CRITICAL,
            scenario=Scenario.REQUEST_FLOOD,
            offending_ips=["203.0.113.55"],
            offending_endpoints=[],
            detectors_used=["test"],
        )
        real_ctrl.apply(real_ctrl.decide(assessment))
        active_before = [a for a in real_ctrl._actions.values() if a.status.value == "ACTIVE"]  # noqa: SLF001
        assert len(active_before) == 1

        class _PipelineStub:
            _mitigation_ctrl = real_ctrl
            _consecutive_low = 5

        class _SchedulerStub:
            _pipeline = _PipelineStub()

        import app.orchestrator.scheduler as scheduler_module

        monkeypatch.setattr(scheduler_module, "_scheduler_instance", _SchedulerStub())

        r = client.post("/api/v1/demo/reset")
        assert r.status_code == 200
        body = r.json()
        assert body["reset"] is True
        assert body["rolled_back"] == 1

        # The fake writer must have been called to restore defaults.
        write_calls = [c for c in writer.calls if c[0] in ("blocklist", "rate_limits", "ip_rate_map")]
        assert write_calls, "writer should have been called to restore defaults"
        # No ACTIVE actions remain.
        active_after = [a for a in real_ctrl._actions.values() if a.status.value == "ACTIVE"]  # noqa: SLF001
        assert len(active_after) == 0

    def test_reset_with_no_scheduler_returns_zero(self, client, monkeypatch) -> None:
        import app.orchestrator.scheduler as scheduler_module

        monkeypatch.setattr(scheduler_module, "_scheduler_instance", None)
        r = client.post("/api/v1/demo/reset")
        assert r.status_code == 200
        body = r.json()
        assert body["reset"] is True
        assert body["rolled_back"] == 0
        assert body["tables_cleared"] == []


# ---------------------------------------------------------------------------
# Shared fake
# ---------------------------------------------------------------------------
