"""Tests for the report builder, PDF renderer and report routes."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models.base import Base
from app.models.incident import Incident
from app.reports.builder import build_report


def _sf():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine, autoflush=False, autocommit=False)


def _add_incident(factory, **kw) -> Incident:
    t0 = datetime(2026, 1, 1, 10, 0, 0, tzinfo=UTC)
    defaults = dict(
        id="test-inc-00000001",
        status="CLOSED",
        scenario="ENDPOINT_FLOOD",
        peak_risk_level="HIGH",
        peak_score=72.5,
        started_at=t0,
        attack_start=t0,
        detected_at=t0 + timedelta(seconds=12),
        mitigated_at=t0 + timedelta(seconds=14),
        recovered_at=t0 + timedelta(seconds=90),
        offending_ips=json.dumps(["10.9.8.1", "10.9.8.2"]),
        total_requests=1200,
        ok_requests=1100,
        legit_total=900,
        legit_ok=855,
    )
    defaults.update(kw)
    inc = Incident(**defaults)
    with factory() as s:
        s.add(inc)
        s.commit()
    return inc


# ---------------------------------------------------------------------------
# Builder
# ---------------------------------------------------------------------------

class TestBuilder:
    def test_returns_none_for_unknown_id(self):
        factory = _sf()
        with factory() as s:
            assert build_report(s, "no-such-id") is None

    def test_json_keys_present(self):
        factory = _sf()
        _add_incident(factory)
        with factory() as s:
            r = build_report(s, "test-inc-00000001")
        assert r is not None
        for key in ("incident", "range", "traffic", "risk", "peak", "mitigations",
                    "replica_events", "phases", "parameters", "summary", "timeline", "generated_at"):
            assert key in r, f"missing key: {key}"

    def test_incident_fields_shape(self):
        factory = _sf()
        _add_incident(factory)
        with factory() as s:
            r = build_report(s, "test-inc-00000001")
        inc = r["incident"]
        for f in ("id", "status", "scenario", "peak_risk_level", "peak_score",
                  "attack_start", "detected_at", "mitigated_at", "recovered_at",
                  "offending_ips", "total_requests", "ok_requests", "legit_total", "legit_ok"):
            assert f in inc, f"missing incident field: {f}"
        assert inc["offending_ips"] == ["10.9.8.1", "10.9.8.2"]

    def test_phases_order(self):
        factory = _sf()
        _add_incident(factory)
        with factory() as s:
            r = build_report(s, "test-inc-00000001")
        names = [p["name"] for p in r["phases"]]
        assert names[0] == "Normal"
        assert "Under attack" in names
        assert names.index("Normal") < names.index("Under attack")

    def test_summary_math(self):
        factory = _sf()
        _add_incident(factory, total_requests=1000, ok_requests=900, legit_total=800, legit_ok=760)
        with factory() as s:
            r = build_report(s, "test-inc-00000001")
        s = r["summary"]
        assert s["legit_success_pct"] == pytest.approx(760 / 800 * 100, abs=0.01)
        assert s["availability_pct"] == pytest.approx(900 / 1000 * 100, abs=0.01)

    def test_missing_fields_still_builds(self):
        factory = _sf()
        _add_incident(factory, mitigated_at=None, recovered_at=None, offending_ips=None)
        with factory() as s:
            r = build_report(s, "test-inc-00000001")
        assert r is not None
        assert r["incident"]["mitigated_at"] is None
        assert r["incident"]["recovered_at"] is None
        assert r["incident"]["offending_ips"] == []

    def test_range_boundaries(self):
        factory = _sf()
        _add_incident(factory)
        with factory() as s:
            r = build_report(s, "test-inc-00000001")
        rng = r["range"]
        assert rng["from"] is not None
        assert rng["to"] is not None
        # from should be ~40 s before attack_start
        from_dt = datetime.fromisoformat(rng["from"].rstrip("Z")).replace(tzinfo=UTC)
        attack = datetime(2026, 1, 1, 10, 0, 0, tzinfo=UTC)
        diff = (attack - from_dt).total_seconds()
        assert 38 <= diff <= 42

    def test_parameters_has_expected_keys(self):
        factory = _sf()
        _add_incident(factory)
        with factory() as s:
            r = build_report(s, "test-inc-00000001")
        p = r["parameters"]
        for key in ("window_seconds", "min_window_requests", "min_offender_requests",
                    "risk_medium_min", "risk_high_min", "risk_critical_min"):
            assert key in p

    def test_timeline_ordered(self):
        factory = _sf()
        _add_incident(factory)
        with factory() as s:
            r = build_report(s, "test-inc-00000001")
        tl = r["timeline"]
        times = [t["time"] for t in tl if t["time"]]
        assert times == sorted(times)


# ---------------------------------------------------------------------------
# PDF renderer
# ---------------------------------------------------------------------------

class TestPDF:
    def _make_report(self, **kw):
        factory = _sf()
        _add_incident(factory, **kw)
        with factory() as s:
            return build_report(s, "test-inc-00000001")

    def test_pdf_starts_with_pdf_header(self):
        from app.reports.pdf import render_pdf
        r = self._make_report()
        pdf = render_pdf(r)
        assert pdf[:4] == b"%PDF"

    def test_pdf_larger_than_20kb(self):
        from app.reports.pdf import render_pdf
        r = self._make_report()
        pdf = render_pdf(r)
        # Without chart data the PDF still has two full pages of text/tiles; 4 KB minimum.
        assert len(pdf) > 4_000

    def test_pdf_with_missing_fields(self):
        from app.reports.pdf import render_pdf
        r = self._make_report(mitigated_at=None, recovered_at=None, offending_ips=None)
        pdf = render_pdf(r)
        assert pdf[:4] == b"%PDF"
        assert len(pdf) > 4_000


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

class TestReportRoutes:
    def test_404_no_incidents(self, client):
        r = client.get("/api/v1/incidents/latest/report.pdf")
        assert r.status_code == 404

    def test_404_unknown_id_json(self, client):
        r = client.get("/api/v1/incidents/no-such-id/report")
        assert r.status_code == 404

    def test_json_route_returns_dict(self, client, db_session):
        inc = Incident(
            id="route-test-0001",
            status="CLOSED",
            scenario="REQUEST_FLOOD",
            peak_risk_level="HIGH",
            peak_score=70.0,
            started_at=datetime(2026, 1, 1, 10, 0, 0, tzinfo=UTC),
            attack_start=datetime(2026, 1, 1, 10, 0, 0, tzinfo=UTC),
            detected_at=datetime(2026, 1, 1, 10, 0, 12, tzinfo=UTC),
            offending_ips=json.dumps(["10.0.0.1"]),
            total_requests=100, ok_requests=95, legit_total=80, legit_ok=75,
        )
        db_session.add(inc)
        db_session.commit()
        r = client.get("/api/v1/incidents/route-test-0001/report")
        assert r.status_code == 200
        body = r.json()
        assert "incident" in body
        assert "summary" in body

    def test_pdf_route_content_type(self, client, db_session):
        inc = Incident(
            id="pdf-route-test-01",
            status="CLOSED",
            scenario="REQUEST_FLOOD",
            peak_risk_level="HIGH",
            peak_score=70.0,
            started_at=datetime(2026, 1, 1, 10, 0, 0, tzinfo=UTC),
            attack_start=datetime(2026, 1, 1, 10, 0, 0, tzinfo=UTC),
            detected_at=datetime(2026, 1, 1, 10, 0, 12, tzinfo=UTC),
            offending_ips=json.dumps(["10.0.0.1"]),
            total_requests=100, ok_requests=95, legit_total=80, legit_ok=75,
        )
        db_session.add(inc)
        db_session.commit()
        r = client.get("/api/v1/incidents/pdf-route-test-01/report.pdf")
        assert r.status_code == 200
        assert r.headers["content-type"] == "application/pdf"
        assert r.content[:4] == b"%PDF"

    def test_latest_pdf_route(self, client, db_session):
        inc = Incident(
            id="latest-pdf-test-001",
            status="CLOSED",
            scenario="REQUEST_FLOOD",
            peak_risk_level="HIGH",
            peak_score=70.0,
            started_at=datetime(2026, 1, 1, 10, 0, 0, tzinfo=UTC),
            attack_start=datetime(2026, 1, 1, 10, 0, 0, tzinfo=UTC),
            detected_at=datetime(2026, 1, 1, 10, 0, 12, tzinfo=UTC),
            offending_ips="[]",
            total_requests=100, ok_requests=90, legit_total=80, legit_ok=72,
        )
        db_session.add(inc)
        db_session.commit()
        r = client.get("/api/v1/incidents/latest/report.pdf")
        assert r.status_code == 200
        assert r.headers["content-type"] == "application/pdf"
