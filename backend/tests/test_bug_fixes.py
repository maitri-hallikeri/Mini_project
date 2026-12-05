"""
Tests for the bug fixes:
  1/2. UTC "Z" timestamps in /replicas and /replicas/events
  2.   last_check comes from runner probe timestamp, not event DB
  3.   /demo/reset?clear_history=true clears replica_events;
       /replicas/events accepts since= parameter
  4.   legit_success_rate = legit_ok / legit_total (not / total_requests)
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta, timezone

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models.base import Base
from app.models.replica_event import ReplicaEvent
from app.orchestrator.recovery_runner import RecoveryRunner
from app.schemas.recovery import ReplicaHealth

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _sf():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine, autoflush=False, autocommit=False)


class _Bus:
    def __init__(self): self.events = []
    async def publish(self, t, p): self.events.append((t, p))


class _FakeManager:
    _failure_threshold = 3
    _restart_fn = staticmethod(lambda _: True)


class _FakeChecker:
    def __init__(self):
        self._urls = ["http://app1:8000", "http://app2:8000"]
        self._health_path = "/health"
        self._timeout = 1.0
        self._failures = {}


def _build_runner(factory=None):
    factory = factory or _sf()
    bus = _Bus()
    runner = RecoveryRunner(
        health_checker=_FakeChecker(),
        recovery_manager=_FakeManager(),
        session_factory=factory,
        bus=bus,
        upstream_path="/tmp/fake.conf",
        nginx_writer=type("W", (), {
            "_write_if_changed": lambda *a: None,
            "reload": lambda self=None: None,
            "_dirty": False,
        })(),
        replica_urls=["http://app1:8000", "http://app2:8000"],
    )
    return runner, bus, factory


def _health(rid, healthy=True):
    return ReplicaHealth(
        replica_id=rid, url=f"http://{rid}:8000", healthy=healthy,
        latency_ms=5.0 if healthy else None, consecutive_failures=0,
        last_checked=datetime.now(UTC),
    )


# ---------------------------------------------------------------------------
# 1. /replicas timestamps end in "Z"
# ---------------------------------------------------------------------------

class TestUTCZTimestamps:
    def test_replica_last_check_ends_in_z(self, client, monkeypatch):
        runner, bus, factory = _build_runner()
        # Simulate one check so runner has a last_check time.
        asyncio.run(runner._handle_replica(_health("app1"), protection_enabled=False))
        asyncio.run(runner._handle_replica(_health("app2"), protection_enabled=False))

        class _FakeScheduler:
            _recovery_runner = runner
            _pipeline = None
        import app.orchestrator.scheduler as sm
        monkeypatch.setattr(sm, "_scheduler_instance", _FakeScheduler())

        r = client.get("/api/v1/replicas")
        assert r.status_code == 200
        for item in r.json():
            lc = item.get("last_check")
            if lc is not None:
                assert lc.endswith("Z"), f"last_check not UTC Z: {lc!r}"

    def test_event_timestamp_ends_in_z(self, client, db_session):
        # Insert a naive timestamp to simulate old data.
        naive_ts = datetime(2026, 1, 1, 10, 0, 0)  # no tzinfo
        row = ReplicaEvent(
            replica_id="app1", action="RESTART", success=True,
            timestamp=naive_ts, details_json="{}",
        )
        db_session.add(row)
        db_session.commit()

        r = client.get("/api/v1/replicas/events")
        assert r.status_code == 200
        events = r.json()
        assert len(events) >= 1
        for e in events:
            assert e["timestamp"].endswith("Z"), f"timestamp not UTC Z: {e['timestamp']!r}"

    def test_aware_timestamp_still_ends_in_z(self, client, db_session):
        aware_ts = datetime(2026, 1, 1, 10, 0, 0, tzinfo=timezone(timedelta(hours=5)))
        row = ReplicaEvent(
            replica_id="app2", action="RESTORE_ROUTING", success=True,
            timestamp=aware_ts, details_json="{}",
        )
        db_session.add(row)
        db_session.commit()

        r = client.get("/api/v1/replicas/events")
        assert r.status_code == 200
        ts_found = [e["timestamp"] for e in r.json() if e["replica_id"] == "app2"]
        assert ts_found
        assert ts_found[0].endswith("Z")


# ---------------------------------------------------------------------------
# 2. last_check = runner probe time, not event DB
# ---------------------------------------------------------------------------

class TestLastCheck:
    def test_last_check_matches_probe_time(self, client, monkeypatch):
        runner, bus, factory = _build_runner()
        t0 = datetime.now(UTC)
        asyncio.run(runner._handle_replica(_health("app1"), protection_enabled=False))
        asyncio.run(runner._handle_replica(_health("app2"), protection_enabled=False))

        class _FakeScheduler:
            _recovery_runner = runner
            _pipeline = None
        import app.orchestrator.scheduler as sm
        monkeypatch.setattr(sm, "_scheduler_instance", _FakeScheduler())

        r = client.get("/api/v1/replicas")
        body = r.json()
        for item in body:
            lc = item.get("last_check")
            assert lc is not None, f"{item['replica_id']} has no last_check"
            dt = datetime.fromisoformat(lc.rstrip("Z")).replace(tzinfo=UTC)
            # Allow 1-second tolerance for millisecond truncation in ISO string
            assert dt >= t0 - timedelta(seconds=1)

    def test_no_check_yet_gives_null(self, client, monkeypatch):
        runner, bus, factory = _build_runner()
        # Don't call handle_replica — no check has run

        class _FakeScheduler:
            _recovery_runner = runner
            _pipeline = None
        import app.orchestrator.scheduler as sm
        monkeypatch.setattr(sm, "_scheduler_instance", _FakeScheduler())

        r = client.get("/api/v1/replicas")
        body = r.json()
        for item in body:
            assert item.get("last_check") is None


# ---------------------------------------------------------------------------
# 3. reset clears replica_events; /events accepts since=
# ---------------------------------------------------------------------------

class TestResetAndSince:
    def test_clear_history_deletes_replica_events(self, client, db_session, monkeypatch):
        # Add two events
        for rid in ("app1", "app2"):
            db_session.add(ReplicaEvent(
                replica_id=rid, action="RESTART", success=True,
                timestamp=datetime.now(UTC), details_json="{}",
            ))
        db_session.commit()

        import app.orchestrator.scheduler as sm
        monkeypatch.setattr(sm, "_scheduler_instance", None)

        r = client.post("/api/v1/demo/reset?clear_history=true")
        assert r.status_code == 200
        body = r.json()
        assert "replica_events" in body["tables_cleared"]

    def test_since_filters_older_events(self, client, db_session):
        t_old = datetime(2026, 1, 1, 9, 0, 0, tzinfo=UTC)
        t_new = datetime(2026, 1, 1, 11, 0, 0, tzinfo=UTC)
        for t, rid in [(t_old, "app1"), (t_new, "app2")]:
            db_session.add(ReplicaEvent(
                replica_id=rid, action="RESTART", success=True,
                timestamp=t, details_json="{}",
            ))
        db_session.commit()

        cutoff = "2026-01-01T10:00:00Z"
        r = client.get(f"/api/v1/replicas/events?since={cutoff}")
        assert r.status_code == 200
        events = r.json()
        rids = {e["replica_id"] for e in events}
        assert "app2" in rids
        assert "app1" not in rids


# ---------------------------------------------------------------------------
# 4. legit_success_rate = legit_ok / legit_total
# ---------------------------------------------------------------------------

class TestLegitSuccessRate:
    def test_rate_uses_legit_total_not_total_requests(self):
        from app.orchestrator.incident_tracker import IncidentTracker
        from app.schemas.detection import RiskAssessment, RiskLevel, Scenario

        factory = _sf()
        bus = _Bus()
        tracker = IncidentTracker(
            session_factory=factory, bus=bus,
            allowlist_fn=lambda ip: ip == "127.0.0.1",
        )

        t = datetime(2026, 1, 1, 10, 0, 0, tzinfo=UTC)
        assessment = RiskAssessment(
            window_start=t, window_end=t + timedelta(seconds=10),
            score=75.0, level=RiskLevel.HIGH, scenario=Scenario.REQUEST_FLOOD,
            signals=[], offending_ips=["10.0.0.1"],
            offending_endpoints=[], detectors_used=[],
        )
        asyncio.run(tracker.on_assessment(assessment, [], t))

        from app.schemas.traffic import RequestLogRecord
        records = []
        # 886 legit OK + 8 legit non-OK = 894 legit total; plus 100 from offender
        for _ in range(886):
            records.append(RequestLogRecord(
                timestamp=t, remote_addr="10.0.0.2", method="GET",
                path="/", status=200, bytes_sent=100, request_time_ms=5.0,
            ))
        for _ in range(8):
            records.append(RequestLogRecord(
                timestamp=t, remote_addr="10.0.0.2", method="GET",
                path="/", status=404, bytes_sent=100, request_time_ms=5.0,
            ))
        for _ in range(100):
            records.append(RequestLogRecord(
                timestamp=t, remote_addr="10.0.0.1", method="GET",
                path="/search", status=200, bytes_sent=100, request_time_ms=5.0,
            ))

        asyncio.run(tracker.on_assessment(assessment, records, t))
        asyncio.run(tracker.on_rollback())

        with factory() as s:
            from app.repositories.incidents import IncidentRepository
            rows = IncidentRepository(s).list()
        assert rows
        inc = rows[0]
        assert inc.legit_total == 894
        assert inc.legit_ok == 886
        assert inc.total_requests == 994  # 894 legit + 100 offender
        # legit_success_rate must be 886/894, NOT 886/994
        expected = 886 / 894
        assert abs((inc.legit_success_rate or 0) - expected) < 1e-6

    def test_legit_success_rate_null_when_no_legit(self):
        from app.orchestrator.incident_tracker import IncidentTracker
        from app.schemas.detection import RiskAssessment, RiskLevel, Scenario

        factory = _sf()
        bus = _Bus()
        tracker = IncidentTracker(
            session_factory=factory, bus=bus,
            allowlist_fn=lambda ip: False,
        )
        t = datetime(2026, 1, 1, 10, 0, 0, tzinfo=UTC)
        assessment = RiskAssessment(
            window_start=t, window_end=t + timedelta(seconds=10),
            score=75.0, level=RiskLevel.HIGH, scenario=Scenario.REQUEST_FLOOD,
            signals=[], offending_ips=["10.0.0.1"],
            offending_endpoints=[], detectors_used=[],
        )
        asyncio.run(tracker.on_assessment(assessment, [], t))
        # Close without any windows (legit_total stays 0)
        asyncio.run(tracker.on_rollback())

        with factory() as s:
            from app.repositories.incidents import IncidentRepository
            rows = IncidentRepository(s).list()
        inc = rows[0]
        assert inc.legit_success_rate is None
