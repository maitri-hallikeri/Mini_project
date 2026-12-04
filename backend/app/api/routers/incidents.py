"""Incidents router — real data from IncidentRepository."""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import get_db_session
from app.core.errors import not_found
from app.models.incident import Incident as IncidentModel
from app.repositories.incidents import IncidentRepository
from app.schemas.incident import Incident

router = APIRouter()


def _to_schema(row: IncidentModel) -> Incident:
    def _secs(a, b) -> float | None:  # noqa: ANN001
        if a is None or b is None:
            return None
        try:
            return round((a - b).total_seconds(), 3)
        except Exception:  # noqa: BLE001
            return None

    return Incident(
        id=row.id,
        status=row.status,
        scenario=row.scenario,
        peak_risk_level=row.peak_risk_level,
        peak_score=row.peak_score,
        started_at=row.started_at,
        attack_start=row.attack_start,
        detected_at=row.detected_at,
        mitigated_at=row.mitigated_at,
        recovered_at=row.recovered_at,
        detection_latency_s=_secs(row.detected_at, row.attack_start),
        mitigation_latency_s=_secs(row.mitigated_at, row.detected_at),
        recovery_time_s=_secs(row.recovered_at, row.detected_at),
        offending_ips=json.loads(row.offending_ips or "[]"),
        total_requests=row.total_requests,
        ok_requests=row.ok_requests,
        legit_total=row.legit_total,
        legit_ok=row.legit_ok,
        legit_success_rate=row.legit_success_rate,
    )


@router.get("", response_model=list[Incident], summary="List incidents")
def list_incidents(db: Session = Depends(get_db_session)) -> list[Incident]:
    rows = IncidentRepository(db).list()
    return [_to_schema(r) for r in rows]


@router.get("/{incident_id}", response_model=Incident, summary="Get incident by ID")
def get_incident(incident_id: str, db: Session = Depends(get_db_session)) -> Incident:
    row = IncidentRepository(db).get(incident_id)
    if row is None:
        raise not_found("Incident", incident_id)
    return _to_schema(row)
