"""Metrics summary router — computed from closed incidents."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import get_db_session
from app.repositories.incidents import IncidentRepository
from app.schemas.incident import MetricsSummary

router = APIRouter()


@router.get("/summary", response_model=MetricsSummary, summary="Aggregated evaluation metrics")
def get_metrics_summary(db: Session = Depends(get_db_session)) -> MetricsSummary:
    rows = IncidentRepository(db).list()

    if not rows:
        return MetricsSummary(incident_count=0)

    det_lats, mit_lats, rec_times = [], [], []
    total_req, ok_req, l_total, l_ok = 0, 0, 0, 0

    for r in rows:
        def _secs(a, b):  # noqa: ANN001
            if a and b:
                try:
                    return (a - b).total_seconds()
                except Exception:  # noqa: BLE001
                    pass
            return None

        v = _secs(r.detected_at, r.attack_start)
        if v is not None:
            det_lats.append(v)
        v = _secs(r.mitigated_at, r.detected_at)
        if v is not None:
            mit_lats.append(v)
        v = _secs(r.recovered_at, r.detected_at)
        if v is not None:
            rec_times.append(v)

        total_req += r.total_requests or 0
        ok_req += r.ok_requests or 0
        l_total += r.legit_total or 0
        l_ok += r.legit_ok or 0

    def _mean(lst: list[float]) -> float | None:
        return round(sum(lst) / len(lst), 3) if lst else None

    return MetricsSummary(
        incident_count=len(rows),
        detection_latency_s=_mean(det_lats),
        mitigation_latency_s=_mean(mit_lats),
        recovery_time_s=_mean(rec_times),
        availability_pct=round(ok_req / total_req * 100, 2) if total_req else None,
        legit_success_rate_pct=round(l_ok / l_total * 100, 2) if l_total else None,
    )
