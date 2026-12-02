"""
Tests for: reload-on-change (item 2), LOG_ONLY removal (item 3),
and the offender volume filter (item 4).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.models.base import Base
from app.modules.mitigation.controller import DefaultMitigationController
from app.modules.mitigation.nginx_writer import NginxRuleWriter
from app.schemas.detection import RiskAssessment, RiskLevel, Scenario
from app.schemas.traffic import RequestLogRecord

WINDOW_START = datetime(2026, 1, 23, 10, 0, 0, tzinfo=UTC)
WINDOW_END = WINDOW_START + timedelta(seconds=10)


def _record(ip: str, second: int, path: str = "/search") -> RequestLogRecord:
    return RequestLogRecord(
        timestamp=WINDOW_START + timedelta(seconds=second % 10),
        remote_addr=ip,
        method="GET",
        path=path,
        status=200,
        bytes_sent=512,
        request_time_ms=5.0,
        upstream=None,
        user_agent="test",
    )


def _assessment(level: RiskLevel, ips: list[str], score: float = 70.0) -> RiskAssessment:
    return RiskAssessment(
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        score=score,
        level=level,
        scenario=Scenario.REQUEST_FLOOD,
        offending_ips=ips,
        offending_endpoints=["/search"],
        detectors_used=["test"],
    )


# ---------------------------------------------------------------------------
# Item 2: reload only on change
# ---------------------------------------------------------------------------


class TestReloadOnlyOnChange:
    def _make_controller(self, tmp_path):
        writer = NginxRuleWriter(str(tmp_path / "blocklist.conf"))
        ctrl = DefaultMitigationController(rule_writer=writer)
        # Count real reload attempts instead of touching Docker.
        ctrl._writer._perform_reload = lambda: None  # noqa: SLF001
        calls = []
        ctrl._writer._perform_reload = (  # noqa: SLF001
            lambda: calls.append(1)
        )
        return ctrl, calls

    def test_sync_twice_triggers_exactly_one_reload(self, tmp_path) -> None:
        ctrl, calls = self._make_controller(tmp_path)

        # One active CRITICAL action against one IP.
        assessment = _assessment(RiskLevel.CRITICAL, ["198.51.100.43"], score=95.0)
        ctrl.apply(ctrl.decide(assessment))
        assert len(calls) == 1, "first sync must reload (files changed)"

        # Second sync with the SAME active action: rendered content is
        # identical, so no write, no dirty flag, no reload.
        ctrl._sync_nginx()  # noqa: SLF001
        assert len(calls) == 1, "second identical sync must NOT reload"

    def test_no_reload_when_action_set_is_empty(self, tmp_path) -> None:
        ctrl, calls = self._make_controller(tmp_path)
        # No actions at all: files render to (existing) defaults.
        # Prime the files once so they exist with default content.
        ctrl._sync_nginx()  # noqa: SLF001 — first sync writes the files
        first = len(calls)
        ctrl._sync_nginx()  # noqa: SLF001
        assert len(calls) == first, "empty sync after files exist must not reload"

    def test_writer_skips_identical_write(self, tmp_path) -> None:
        writer = NginxRuleWriter(str(tmp_path / "blocklist.conf"))
        writer.write_blocklist(["1.2.3.4"])
        mtime_first = (tmp_path / "blocklist.conf").stat().st_mtime_ns
        import time

        time.sleep(0.01)
        writer.write_blocklist(["1.2.3.4"])
        mtime_second = (tmp_path / "blocklist.conf").stat().st_mtime_ns
        assert mtime_first == mtime_second, "identical content must not rewrite the file"

    def test_reload_skipped_without_changes(self, tmp_path, monkeypatch) -> None:
        writer = NginxRuleWriter(str(tmp_path / "blocklist.conf"))
        writer.write_blocklist(["1.2.3.4"])
        assert writer._dirty is True  # noqa: SLF001 — first write changed the file

        # First reload runs (dirty) and clears the flag.
        writer.reload()
        assert writer._dirty is False  # noqa: SLF001

        # An identical write leaves the flag clear; the next reload must
        # be a pure no-op (the monkeypatched reload would raise otherwise).
        def _boom():
            raise AssertionError("reload must be skipped when nothing changed")

        monkeypatch.setattr(writer, "_perform_reload", _boom)
        writer.write_blocklist(["1.2.3.4"])  # identical content
        writer.reload()  # must NOT reach _perform_reload


# ---------------------------------------------------------------------------
# Item 3: LOG_ONLY never created or persisted
# ---------------------------------------------------------------------------


class TestLogOnlyRemoved:
    def test_low_decides_nothing(self, tmp_path) -> None:
        writer = NginxRuleWriter(str(tmp_path / "blocklist.conf"))
        ctrl = DefaultMitigationController(rule_writer=writer)
        calls: list[int] = []
        ctrl._writer._perform_reload = lambda: calls.append(1)  # noqa: SLF001

        actions = ctrl.decide(_assessment(RiskLevel.LOW, [], score=5.0))
        applied = ctrl.apply(actions)

        assert actions == []
        assert applied == []
        assert calls == [], "LOG_ONLY path must never touch _sync_nginx"

    def test_log_only_never_persisted_or_listed(self, tmp_path, db_session) -> None:
        from app.repositories.mitigations import MitigationRepository

        repo = MitigationRepository(db_session)
        writer = NginxRuleWriter(str(tmp_path / "blocklist.conf"))
        ctrl = DefaultMitigationController(rule_writer=writer, mitigation_repo=repo)

        # A LOW cycle must add nothing to the repository.
        ctrl.apply(ctrl.decide(_assessment(RiskLevel.LOW, [], score=5.0)))
        rows = repo.list()
        assert all(r.action_type != "LOG_ONLY" for r in rows)
        assert rows == []

        # A MEDIUM cycle adds only real actions (no LOG_ONLY rows).
        ctrl.apply(ctrl.decide(_assessment(RiskLevel.MEDIUM, ["198.51.100.20"], score=45.0)))
        rows = repo.list()
        assert rows, "MEDIUM must persist actions"
        assert all(r.action_type != "LOG_ONLY" for r in rows)

    def test_api_lists_no_log_only_after_low_cycle(self, tmp_path, db_session, client) -> None:
        from app.repositories.mitigations import MitigationRepository

        repo = MitigationRepository(db_session)
        writer = NginxRuleWriter(str(tmp_path / "blocklist.conf"))
        ctrl = DefaultMitigationController(rule_writer=writer, mitigation_repo=repo)

        # Several LOW cycles (what used to flood the endpoint).
        for _ in range(3):
            ctrl.apply(ctrl.decide(_assessment(RiskLevel.LOW, [], score=5.0)))

        r = client.get("/api/v1/mitigations")
        assert r.status_code == 200
        assert r.json() == []


# ---------------------------------------------------------------------------
# Item 4: offender volume filter
# ---------------------------------------------------------------------------


def _build_pipeline():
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
    )


class TestOffenderFilter:
    def test_16_ips_10_requests_yield_no_rate_limit(self, tmp_path) -> None:
        """A detector flags 16 legit IPs (10 requests each); the filter
        drops them all, so no RATE_LIMIT action is created."""
        pipeline = _build_pipeline()
        ips = [f"10.20.0.{i}" for i in range(1, 17)]
        records = [
            _record(ip, s, path="/api/items")
            for ip in ips
            for s in range(10)
        ]
        assert len(records) == 160

        assessment = _assessment(RiskLevel.HIGH, ips, score=70.0)
        filtered = pipeline._filter_offenders(assessment, records)  # noqa: SLF001
        assert filtered.offending_ips == []

        # The controller sees no offenders -> no RATE_LIMIT.
        ctrl = DefaultMitigationController(rule_writer=NginxRuleWriter(str(tmp_path / "b1.conf")))
        actions = ctrl.decide(filtered)
        assert not any(a.action_type.value == "RATE_LIMIT" for a in actions)

    def test_3_ips_100_requests_yield_three_strict_limits(self, tmp_path) -> None:
        """3 IPs x 100 requests on /search: all three survive the filter
        and each gets a strict (rate=5) RATE_LIMIT action."""
        pipeline = _build_pipeline()
        ips = ["10.9.8.1", "10.9.8.2", "10.9.8.3"]
        records = [
            _record(ip, s, path="/search")
            for ip in ips
            for s in range(100)
        ]
        assert len(records) == 300

        assessment = _assessment(RiskLevel.HIGH, ips, score=75.0)
        filtered = pipeline._filter_offenders(assessment, records)  # noqa: SLF001
        assert sorted(filtered.offending_ips) == sorted(ips)

        writer = NginxRuleWriter(str(tmp_path / "b2.conf"))
        ctrl = DefaultMitigationController(rule_writer=writer)
        actions = ctrl.decide(filtered)
        rate_limits = [a for a in actions if a.action_type.value == "RATE_LIMIT"]
        assert len(rate_limits) == 3
        assert {a.target for a in rate_limits} == set(ips)
        assert all(a.parameters["rate"] == 5 for a in rate_limits)  # strict

    def test_allowlisted_ip_dropped_even_at_high_volume(self) -> None:
        pipeline = _build_pipeline()
        records = [_record("127.0.0.1", s) for s in range(100)]
        assessment = _assessment(RiskLevel.HIGH, ["127.0.0.1"], score=70.0)
        filtered = pipeline._filter_offenders(assessment, records)  # noqa: SLF001
        assert filtered.offending_ips == []

    def test_boundary_49_requests_dropped_50_kept(self) -> None:
        pipeline = _build_pipeline()
        low = [_record("10.30.0.1", s) for s in range(49)]
        ok = [_record("10.30.0.2", s) for s in range(50)]
        assessment = _assessment(RiskLevel.HIGH, ["10.30.0.1", "10.30.0.2"])
        filtered = pipeline._filter_offenders(assessment, low + ok)  # noqa: SLF001
        assert filtered.offending_ips == ["10.30.0.2"]
