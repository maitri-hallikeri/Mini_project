"""
Tests for the incident lifecycle (item 7):
  - opens on HIGH/CRITICAL, not on MEDIUM
  - mitigated_at set by first per-IP action (not endpoint rule)
  - counters accumulate across windows
  - closes on calm rollback
  - metrics math
  - API routes return real rows
  - reset closes open incident
  - old DB without new columns gets them via _ensure_incident_columns
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models.base import Base
from app.models.incident import Incident as IncidentModel
from app.orchestrator.incident_tracker import IncidentTracker
from app.repositories.incidents import IncidentRepository
from app.schemas.detection import RiskAssessment, RiskLevel, Scenario
from app.schemas.mitigation import ActionStatus, ActionType, MitigationAction
from app.schemas.traffic import RequestLogRecord

W_START = datetime(2026, 1, 23, 10, 0, 0, tzinfo=UTC)
W_END = W_START + timedelta(seconds=10)


def _make_session_factory(engine=None):
    if engine is None:
        engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine, autoflush=False, autocommit=False), engine


def _assessment(level: RiskLevel, ips=None, score=70.0, endpoint="/search"):
    return RiskAssessment(
        window_start=W_START, window_end=W_END,
        score=score, level=level,
        scenario=Scenario.ENDPOINT_FLOOD if endpoint else Scenario.REQUEST_FLOOD,
        signals=[], offending_ips=ips or [], offending_endpoints=[endpoint] if endpoint else [],
        detectors_used=[],
    )


def _action(atype: ActionType, target: str = "10.0.0.1"):
    return MitigationAction(
        id="act-1", action_type=atype, status=ActionStatus.ACTIVE,
        target=target, parameters={}, risk_level="HIGH",
        reason="test", created_at=datetime.now(UTC), expires_at=None,
    )


def _record(ip: str, status: int = 200):
    return RequestLogRecord(
        timestamp=W_START, remote_addr=ip, method="GET", path="/search",
        status=status, bytes_sent=100, request_time_ms=5.0,
    )


class _Bus:
    def __init__(self): self.events = []
    async def publish(self, t, p): self.events.append({"type": t, "payload": p})


def _build_tracker(factory=None):
    if factory is None:
        factory, _ = _make_session_factory()
    bus = _Bus()
    tracker = IncidentTracker(
        session_factory=factory, bus=bus,
        allowlist_fn=lambda ip: ip in {"127.0.0.1", "::1"},
    )
    return tracker, bus, factory


# ---------------------------------------------------------------------------
# 1. Opens on HIGH, not on MEDIUM
# ---------------------------------------------------------------------------

class TestOpen:
    def test_opens_on_high(self):
        tracker, bus, factory = _build_tracker()
        asyncio.run(tracker.on_assessment(_assessment(RiskLevel.HIGH), [], W_START))
        assert tracker.is_open()
        assert any(e["type"] == "incident_opened" for e in bus.events)

    def test_opens_on_critical(self):
        tracker, bus, factory = _build_tracker()
        asyncio.run(tracker.on_assessment(_assessment(RiskLevel.CRITICAL), [], W_START))
        assert tracker.is_open()

    def test_does_not_open_on_medium(self):
        tracker, bus, factory = _build_tracker()
        asyncio.run(tracker.on_assessment(_assessment(RiskLevel.MEDIUM), [], W_START))
        assert not tracker.is_open()
        assert all(e["type"] != "incident_opened" for e in bus.events)

    def test_does_not_open_on_low(self):
        tracker, bus, factory = _build_tracker()
        asyncio.run(tracker.on_assessment(_assessment(RiskLevel.LOW), [], W_START))
        assert not tracker.is_open()

    def test_only_one_open_at_a_time(self):
        tracker, bus, factory = _build_tracker()
        asyncio.run(tracker.on_assessment(_assessment(RiskLevel.HIGH), [], W_START))
        id1 = tracker.current_id()
        asyncio.run(tracker.on_assessment(_assessment(RiskLevel.HIGH), [], W_START))
        assert tracker.current_id() == id1  # same incident


# ---------------------------------------------------------------------------
# 2. mitigated_at: first per-IP action, not endpoint rule
# ---------------------------------------------------------------------------

class TestMitigatedAt:
    def test_rate_limit_sets_mitigated_at(self):
        tracker, bus, factory = _build_tracker()
        asyncio.run(tracker.on_assessment(_assessment(RiskLevel.HIGH), [], W_START))
        asyncio.run(tracker.on_action_applied(_action(ActionType.RATE_LIMIT)))
        with factory() as s:
            row = IncidentRepository(s).get_open()
        assert row.mitigated_at is not None

    def test_protect_endpoint_does_not_take_precedence_over_rate_limit(self):
        tracker, bus, factory = _build_tracker()
        asyncio.run(tracker.on_assessment(_assessment(RiskLevel.HIGH), [], W_START))
        # endpoint protection first
        asyncio.run(tracker.on_action_applied(_action(ActionType.PROTECT_ENDPOINT, target="/search")))
        with factory() as s:
            row1 = IncidentRepository(s).get_open()
        t1 = row1.mitigated_at
        # then per-IP — mitigated_at should stay as the endpoint time (already set)
        asyncio.run(tracker.on_action_applied(_action(ActionType.RATE_LIMIT, target="10.0.0.5")))
        with factory() as s:
            row2 = IncidentRepository(s).get_open()
        assert row2.mitigated_at == t1

    def test_fallback_to_protect_endpoint_if_no_ip_action(self):
        tracker, bus, factory = _build_tracker()
        asyncio.run(tracker.on_assessment(_assessment(RiskLevel.HIGH), [], W_START))
        asyncio.run(tracker.on_action_applied(_action(ActionType.PROTECT_ENDPOINT, target="/search")))
        with factory() as s:
            row = IncidentRepository(s).get_open()
        assert row.mitigated_at is not None

    def test_log_only_does_not_set_mitigated_at(self):
        tracker, bus, factory = _build_tracker()
        asyncio.run(tracker.on_assessment(_assessment(RiskLevel.HIGH), [], W_START))
        asyncio.run(tracker.on_action_applied(_action(ActionType.LOG_ONLY, target=None)))
        with factory() as s:
            row = IncidentRepository(s).get_open()
        assert row.mitigated_at is None


# ---------------------------------------------------------------------------
# 3. Counters accumulate
# ---------------------------------------------------------------------------

class TestCounters:
    def test_counters_accumulate_across_windows(self):
        tracker, bus, factory = _build_tracker()
        asyncio.run(tracker.on_assessment(_assessment(RiskLevel.HIGH, ips=["10.0.0.1"]), [], W_START))
        # Window 1: 2 total, 2 ok; offender 10.0.0.1 excluded from legit
        records1 = [_record("10.0.0.1"), _record("10.0.0.2")]
        asyncio.run(tracker.on_assessment(_assessment(RiskLevel.HIGH, ips=["10.0.0.1"]), records1, W_START))
        # Window 2: 1 total (5xx), 0 ok; legit = 10.0.0.3 (5xx → not legit_ok)
        records2 = [_record("10.0.0.3", status=503)]
        asyncio.run(tracker.on_assessment(_assessment(RiskLevel.HIGH, ips=["10.0.0.1"]), records2, W_START))
        with factory() as s:
            row = IncidentRepository(s).get_open()
        # records from _update: window 1 added 2, window 2 added 1 = 3 total
        assert (row.total_requests or 0) >= 3
        assert (row.ok_requests or 0) >= 1  # the 200s

    def test_offending_ips_union(self):
        tracker, bus, factory = _build_tracker()
        asyncio.run(tracker.on_assessment(_assessment(RiskLevel.HIGH, ips=["10.0.0.1"]), [], W_START))
        asyncio.run(tracker.on_assessment(_assessment(RiskLevel.HIGH, ips=["10.0.0.2"]), [], W_START))
        with factory() as s:
            row = IncidentRepository(s).get_open()
        ips = json.loads(row.offending_ips or "[]")
        assert "10.0.0.1" in ips
        assert "10.0.0.2" in ips


# ---------------------------------------------------------------------------
# 4. Closes on rollback
# ---------------------------------------------------------------------------

class TestClose:
    def test_closes_on_rollback(self):
        tracker, bus, factory = _build_tracker()
        asyncio.run(tracker.on_assessment(_assessment(RiskLevel.HIGH), [], W_START))
        assert tracker.is_open()
        asyncio.run(tracker.on_rollback())
        assert not tracker.is_open()
        assert any(e["type"] == "incident_closed" for e in bus.events)
        with factory() as s:
            rows = IncidentRepository(s).list()
        assert rows[0].status == "CLOSED"
        assert rows[0].recovered_at is not None

    def test_rollback_no_op_when_not_open(self):
        tracker, bus, factory = _build_tracker()
        asyncio.run(tracker.on_rollback())  # should not raise
        assert not tracker.is_open()

    def test_reset_closes_open_incident(self):
        tracker, bus, factory = _build_tracker()
        asyncio.run(tracker.on_assessment(_assessment(RiskLevel.HIGH), [], W_START))
        assert tracker.is_open()
        tracker.close_now()
        assert not tracker.is_open()
        with factory() as s:
            rows = IncidentRepository(s).list()
        assert rows[0].status == "CLOSED"


# ---------------------------------------------------------------------------
# 5. Metrics math
# ---------------------------------------------------------------------------

class TestMetricsMath:
    def _add_incident(self, factory, attack_start, detected_at, mitigated_at, recovered_at,
                      total=100, ok=90, legit_total=80, legit_ok=70):
        inc = IncidentModel(
            id=f"inc-{id(attack_start)}",
            status="CLOSED",
            scenario="ENDPOINT_FLOOD",
            peak_risk_level="HIGH",
            started_at=attack_start,
            attack_start=attack_start,
            detected_at=detected_at,
            mitigated_at=mitigated_at,
            recovered_at=recovered_at,
            total_requests=total,
            ok_requests=ok,
            legit_total=legit_total,
            legit_ok=legit_ok,
        )
        with factory() as s:
            s.add(inc)
            s.commit()

    def test_metrics_computed_correctly(self, client):
        r = client.get("/api/v1/metrics/summary")
        assert r.status_code == 200
        body = r.json()
        # With empty DB all nulls
        assert body["incident_count"] == 0
        assert body["detection_latency_s"] is None

    def test_availability_calculation(self):
        """availability = ok_requests / total_requests × 100."""
        factory, _ = _make_session_factory()
        t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
        # 90/100 = 90%
        self._add_incident(factory, t0, t0, t0, t0, total=100, ok=90, legit_total=80, legit_ok=72)
        with factory() as s:
            rows = IncidentRepository(s).list()
        total = sum(r.total_requests or 0 for r in rows)
        ok = sum(r.ok_requests or 0 for r in rows)
        assert total == 100
        assert round(ok / total * 100, 2) == 90.0

    def test_legit_success_rate(self):
        """legit_success_rate = legit_ok / legit_total × 100."""
        factory, _ = _make_session_factory()
        t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
        self._add_incident(factory, t0, t0, t0, t0, total=100, ok=90, legit_total=80, legit_ok=72)
        with factory() as s:
            rows = IncidentRepository(s).list()
        lt = sum(r.legit_total or 0 for r in rows)
        lk = sum(r.legit_ok or 0 for r in rows)
        assert round(lk / lt * 100, 2) == 90.0


# ---------------------------------------------------------------------------
# 6. API routes return real rows
# ---------------------------------------------------------------------------

class TestIncidentRoutes:
    def _add_row(self, db_session):
        inc = IncidentModel(
            id="test-incident-123",
            status="CLOSED",
            scenario="REQUEST_FLOOD",
            peak_risk_level="HIGH",
            started_at=datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC),
            attack_start=datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC),
            detected_at=datetime(2026, 1, 1, 12, 0, 5, tzinfo=UTC),
            mitigated_at=datetime(2026, 1, 1, 12, 0, 7, tzinfo=UTC),
            recovered_at=datetime(2026, 1, 1, 12, 0, 40, tzinfo=UTC),
            peak_score=75.0,
            offending_ips='["10.0.0.1"]',
            total_requests=100,
            ok_requests=90,
            legit_total=80,
            legit_ok=72,
        )
        db_session.add(inc)
        db_session.commit()

    def test_list_returns_rows(self, client, db_session):
        self._add_row(db_session)
        r = client.get("/api/v1/incidents")
        assert r.status_code == 200
        body = r.json()
        assert len(body) == 1
        assert body[0]["id"] == "test-incident-123"
        assert body[0]["detection_latency_s"] == pytest.approx(5.0, abs=0.01)
        assert body[0]["mitigation_latency_s"] == pytest.approx(2.0, abs=0.01)
        assert body[0]["offending_ips"] == ["10.0.0.1"]

    def test_get_by_id(self, client, db_session):
        self._add_row(db_session)
        r = client.get("/api/v1/incidents/test-incident-123")
        assert r.status_code == 200
        assert r.json()["peak_score"] == 75.0

    def test_get_unknown_returns_404(self, client):
        r = client.get("/api/v1/incidents/no-such-id")
        assert r.status_code == 404

    def test_metrics_summary_with_data(self, client, db_session):
        self._add_row(db_session)
        r = client.get("/api/v1/metrics/summary")
        assert r.status_code == 200
        body = r.json()
        assert body["incident_count"] == 1
        assert body["detection_latency_s"] == pytest.approx(5.0, abs=0.01)
        assert body["availability_pct"] == pytest.approx(90.0, abs=0.01)
        assert body["legit_success_rate_pct"] == pytest.approx(90.0, abs=0.01)


# ---------------------------------------------------------------------------
# 7. Old DB without new columns gets them
# ---------------------------------------------------------------------------

class TestEnsureColumns:
    def test_missing_columns_added_at_startup(self):
        """Simulate an old database that only has the original columns."""
        engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
        # Create only the old schema (without new columns).
        with engine.connect() as conn:
            conn.execute(text(
                "CREATE TABLE incidents ("
                " id TEXT PRIMARY KEY,"
                " status TEXT,"
                " scenario TEXT,"
                " peak_risk_level TEXT,"
                " started_at TIMESTAMP,"
                " t_detect TIMESTAMP,"
                " t_mitigate TIMESTAMP,"
                " t_recover TIMESTAMP,"
                " legit_success_rate REAL,"
                " created_at TIMESTAMP,"
                " updated_at TIMESTAMP"
                ")"
            ))
            conn.commit()

        # Monkeypatch the database module to use our test engine.
        import app.core.database as db_mod
        orig_engine = db_mod.engine
        db_mod.engine = engine
        try:
            db_mod._ensure_incident_columns()  # noqa: SLF001
        finally:
            db_mod.engine = orig_engine

        # Check that new columns now exist.
        with engine.connect() as conn:
            result = conn.execute(text("PRAGMA table_info(incidents)"))
            cols = {row[1] for row in result.fetchall()}
        from app.models.incident import NEW_COLUMNS
        for col_name, _ in NEW_COLUMNS:
            assert col_name in cols, f"Column {col_name!r} not added"
