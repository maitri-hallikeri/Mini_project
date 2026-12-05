"""Report builder — assembles a data dict for a single incident."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import get_settings

# ------------------------------------------------------------------ #
# Plain-language meanings for mitigation action types
# ------------------------------------------------------------------ #
_ACTION_MEANINGS = {
    "TEMP_BLOCK_IP": "Blocks all traffic from this IP address.",
    "RATE_LIMIT": "Allows at most {rate} requests per second from this IP.",
    "PROTECT_ENDPOINT": "Restricts access to this endpoint to {rate} requests per second.",
    "INCREASE_MONITORING": "Shortens the detection window and lowers alert thresholds.",
    "LOG_ONLY": "Records the event without changing traffic rules.",
    "ROLLBACK": "Removes all active traffic restrictions.",
}


def _meaning(action_type: str, params: dict) -> str:
    tpl = _ACTION_MEANINGS.get(action_type, action_type)
    rate = params.get("rate", "?")
    return tpl.format(rate=rate)


# ------------------------------------------------------------------ #
# Time-range helpers (work directly with the ORM session)
# ------------------------------------------------------------------ #

def _windows_in_range(session: Session, from_dt: datetime, to_dt: datetime) -> list[Any]:
    from app.models.traffic_window import TrafficWindow  # noqa: PLC0415
    return (
        session.query(TrafficWindow)
        .filter(TrafficWindow.window_start >= from_dt, TrafficWindow.window_start <= to_dt)
        .order_by(TrafficWindow.window_start.asc())
        .all()
    )


def _risk_in_range(session: Session, from_dt: datetime, to_dt: datetime) -> list[Any]:
    from app.models.risk_assessment import RiskAssessmentModel  # noqa: PLC0415
    return (
        session.query(RiskAssessmentModel)
        .filter(RiskAssessmentModel.window_start >= from_dt, RiskAssessmentModel.window_start <= to_dt)
        .order_by(RiskAssessmentModel.window_start.asc())
        .all()
    )


def _mitigations_for_incident(session: Session, incident_id: str, from_dt: datetime, to_dt: datetime) -> list[Any]:
    from app.models.mitigation_action import MitigationActionModel  # noqa: PLC0415
    return (
        session.query(MitigationActionModel)
        .filter(
            (MitigationActionModel.incident_id == incident_id)
            | (
                (MitigationActionModel.action_created_at >= from_dt)
                & (MitigationActionModel.action_created_at <= to_dt)
            )
        )
        .filter(MitigationActionModel.action_type != "LOG_ONLY")
        .order_by(MitigationActionModel.action_created_at.asc())
        .all()
    )


def _replica_events_in_range(session: Session, from_dt: datetime, to_dt: datetime) -> list[Any]:
    from app.models.replica_event import ReplicaEvent  # noqa: PLC0415
    return (
        session.query(ReplicaEvent)
        .filter(ReplicaEvent.timestamp >= from_dt, ReplicaEvent.timestamp <= to_dt)
        .order_by(ReplicaEvent.timestamp.asc())
        .all()
    )


# ------------------------------------------------------------------ #
# Main builder
# ------------------------------------------------------------------ #

def build_report(session: Session, incident_id: str) -> dict | None:
    """Return a fully-assembled report dict, or None if the incident is not found."""
    from app.models.incident import Incident  # noqa: PLC0415

    inc = session.get(Incident, incident_id)
    if inc is None:
        return None

    settings = get_settings()
    now = datetime.now(UTC)

    # Time range
    attack_start = _ensure_utc(inc.attack_start) or _ensure_utc(inc.started_at) or now
    recovered_at = _ensure_utc(inc.recovered_at)
    range_from = attack_start - timedelta(seconds=40)
    range_to = (recovered_at or now) + timedelta(seconds=20)

    # Incident dict
    incident = {
        "id": inc.id,
        "status": inc.status,
        "scenario": inc.scenario,
        "peak_risk_level": inc.peak_risk_level,
        "peak_score": inc.peak_score,
        "attack_start": _iso(attack_start),
        "detected_at": _iso(_ensure_utc(inc.detected_at)),
        "mitigated_at": _iso(_ensure_utc(inc.mitigated_at)),
        "recovered_at": _iso(recovered_at),
        "detection_latency_s": (
            inc.detection_latency_s if hasattr(inc, "detection_latency_s") else _secs(inc.detected_at, inc.attack_start)
        ),
        "mitigation_latency_s": (
            inc.mitigation_latency_s if hasattr(inc, "mitigation_latency_s") else _secs(inc.mitigated_at, inc.detected_at)
        ),
        "recovery_time_s": (
            inc.recovery_time_s if hasattr(inc, "recovery_time_s") else _secs(inc.recovered_at, inc.detected_at)
        ),
        "offending_ips": json.loads(inc.offending_ips or "[]"),
        "total_requests": inc.total_requests,
        "ok_requests": inc.ok_requests,
        "legit_total": inc.legit_total,
        "legit_ok": inc.legit_ok,
    }

    # Traffic windows
    raw_windows = _windows_in_range(session, range_from, range_to)
    traffic = [
        {
            "window_start": _iso(_ensure_utc(w.window_start)),
            "total_requests": w.total_requests,
            "requests_per_sec": w.requests_per_sec,
            "unique_ips": w.unique_ips,
            "top_ip_share": w.top_ip_share,
            "top_endpoint_share": w.top_endpoint_share,
            "avg_latency_ms": w.avg_latency_ms,
            "p95_latency_ms": w.p95_latency_ms,
            "status_4xx_rate": w.status_4xx_rate,
            "status_5xx_rate": w.status_5xx_rate,
        }
        for w in raw_windows
    ]

    # Risk assessments
    raw_risk = _risk_in_range(session, range_from, range_to)
    risk = [
        {
            "window_start": _iso(_ensure_utc(r.window_start)),
            "score": r.score,
            "level": r.level,
            "scenario": r.scenario,
        }
        for r in raw_risk
    ]

    # Peak assessment (highest score)
    peak_row = max(raw_risk, key=lambda r: r.score, default=None)
    peak: dict = {}
    if peak_row:
        try:
            sigs = json.loads(peak_row.signals_json or "[]")
        except Exception:  # noqa: BLE001
            sigs = []
        peak = {
            "window_start": _iso(_ensure_utc(peak_row.window_start)),
            "score": peak_row.score,
            "level": peak_row.level,
            "scenario": peak_row.scenario,
            "triggered_signals": [s for s in sigs if s.get("triggered")],
            "offending_ips": json.loads(peak_row.offending_ips_json or "[]"),
            "offending_endpoints": json.loads(peak_row.offending_endpoints_json or "[]"),
            "detectors_used": json.loads(peak_row.detectors_used_json or "[]"),
        }

    # Mitigations
    mit_rows = _mitigations_for_incident(session, incident_id, range_from, range_to)
    mitigations = []
    for m in mit_rows:
        try:
            params = json.loads(m.parameters_json or "{}")
        except Exception:  # noqa: BLE001
            params = {}
        mitigations.append({
            "action_type": m.action_type,
            "target": m.target,
            "status": m.status,
            "risk_level": m.risk_level,
            "reason": m.reason,
            "created_at": _iso(_ensure_utc(m.action_created_at)),
            "expires_at": _iso(_ensure_utc(m.expires_at)),
            "meaning": _meaning(m.action_type, params),
            "parameters": params,
        })

    # Replica events
    rev_rows = _replica_events_in_range(session, range_from, range_to)
    replica_events = [
        {
            "time": _iso(_ensure_utc(r.timestamp)),
            "replica_id": r.replica_id,
            "action": r.action,
            "success": r.success,
            "details": json.loads(r.details_json or "{}"),
        }
        for r in rev_rows
    ]

    # Phases
    detected_at = _ensure_utc(inc.detected_at)
    mitigated_at = _ensure_utc(inc.mitigated_at)
    phases = []
    phases.append({"name": "Normal", "start": _iso(range_from), "end": _iso(attack_start)})
    phases.append({"name": "Under attack", "start": _iso(attack_start), "end": _iso(detected_at) if detected_at else None})
    if detected_at:
        phases.append({"name": "Detection", "start": _iso(detected_at), "end": _iso(mitigated_at) if mitigated_at else None})
    if mitigated_at:
        phases.append({"name": "Mitigated", "start": _iso(mitigated_at), "end": _iso(recovered_at) if recovered_at else None})
    if recovered_at:
        phases.append({"name": "Calm-down / rollback", "start": _iso(recovered_at), "end": _iso(range_to)})
    phases = [p for p in phases if p["start"] is not None and p["end"] is not None]

    # Parameters from settings
    parameters = {
        "window_seconds": settings.WINDOW_SECONDS,
        "min_window_requests": settings.MIN_WINDOW_REQUESTS,
        "min_offender_requests": settings.MIN_OFFENDER_REQUESTS,
        "risk_medium_min": settings.RISK_MEDIUM_MIN,
        "risk_high_min": settings.RISK_HIGH_MIN,
        "risk_critical_min": settings.RISK_CRITICAL_MIN,
        "mitigation_ttl_s": settings.MITIGATION_DEFAULT_TTL_S,
        "calm_windows_before_rollback": settings.CALM_WINDOWS_BEFORE_ROLLBACK,
        "nginx_zone_baseline_rps": 100,
        "nginx_zone_soft_rps": 20,
        "nginx_zone_strict_rps": 5,
    }

    # Summary
    t_total = inc.total_requests or 0
    t_ok = inc.ok_requests or 0
    t_legit = inc.legit_total or 0
    t_legit_ok = inc.legit_ok or 0
    peak_rps = max((w["requests_per_sec"] or 0 for w in traffic), default=0)
    peak_blocked = max(
        ((w.get("status_4xx_rate") or 0) * (w.get("requests_per_sec") or 0) for w in traffic),
        default=0,
    )
    after_mit = [
        w for w in traffic
        if mitigated_at and _ensure_utc(datetime.fromisoformat(w["window_start"].rstrip("Z"))) >= mitigated_at
    ]
    total_after = sum(w["requests_per_sec"] or 0 for w in after_mit)
    blocked_after = sum((w.get("status_4xx_rate") or 0) * (w.get("requests_per_sec") or 0) for w in after_mit)
    blocked_share = (blocked_after / total_after * 100) if total_after else None
    summary = {
        "peak_requests_per_sec": round(peak_rps, 2),
        "peak_blocked_per_sec": round(peak_blocked, 2),
        "blocked_share_after_mitigation": round(blocked_share, 1) if blocked_share is not None else None,
        "legit_success_pct": round(t_legit_ok / t_legit * 100, 2) if t_legit else None,
        "availability_pct": round(t_ok / t_total * 100, 2) if t_total else None,
    }

    # Timeline
    timeline = []
    if attack_start:
        timeline.append({"time": _iso(attack_start), "kind": "attack", "text": "Attack began."})
    if detected_at:
        lvl = inc.peak_risk_level or "HIGH"
        sc = round(inc.peak_score or 0, 1)
        timeline.append({"time": _iso(detected_at), "kind": "detection", "text": f"Attack detected: level {lvl}, score {sc}."})
    for m in mitigations:
        txt = f"Action {m['action_type']} on {m['target'] or 'endpoint'}: {m['meaning']}"
        timeline.append({"time": m["created_at"], "kind": "mitigation", "text": txt})
    for rev in replica_events:
        ev = rev["details"].get("event") or rev["action"]
        timeline.append({"time": rev["time"], "kind": "replica", "text": f"Replica {rev['replica_id']}: {ev}."})
    if recovered_at:
        timeline.append({"time": _iso(recovered_at), "kind": "recovery", "text": "Rules rolled back. Incident closed."})
    timeline.sort(key=lambda x: x["time"] or "")

    return {
        "incident": incident,
        "range": {"from": _iso(range_from), "to": _iso(range_to)},
        "traffic": traffic,
        "risk": risk,
        "peak": peak,
        "mitigations": mitigations,
        "replica_events": replica_events,
        "phases": phases,
        "parameters": parameters,
        "summary": summary,
        "timeline": timeline,
        "generated_at": _iso(now),
    }


# ------------------------------------------------------------------ #
# Utilities
# ------------------------------------------------------------------ #

def _ensure_utc(dt: Any) -> datetime | None:
    if dt is None:
        return None
    if isinstance(dt, str):
        s = dt.rstrip("Z")
        try:
            dt = datetime.fromisoformat(s)
        except ValueError:
            return None
    if isinstance(dt, datetime):
        if dt.tzinfo is None:
            return dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC)
    return None


def _iso(dt: Any) -> str | None:
    dt = _ensure_utc(dt)
    if dt is None:
        return None
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _secs(a: Any, b: Any) -> float | None:
    da, db = _ensure_utc(a), _ensure_utc(b)
    if da is None or db is None:
        return None
    try:
        return round((da - db).total_seconds(), 3)
    except Exception:  # noqa: BLE001
        return None
