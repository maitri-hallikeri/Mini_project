"""Incident report routes — JSON and PDF."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.api.deps import get_db_session
from app.core.errors import not_found
from app.reports.builder import build_report

router = APIRouter()


def _latest_incident_id(db: Session) -> str | None:
    from app.models.incident import Incident  # noqa: PLC0415
    row = db.query(Incident).order_by(Incident.started_at.desc()).first()
    return row.id if row else None


def _pdf_filename(incident_id: str, generated_at: str | None) -> str:
    short = incident_id[:8]
    if generated_at:
        try:
            dt = datetime.fromisoformat(generated_at.rstrip("Z"))
            stamp = dt.strftime("%Y%m%d-%H%M")
        except ValueError:
            stamp = "unknown"
    else:
        stamp = datetime.utcnow().strftime("%Y%m%d-%H%M")
    return f"cloudshield-report-{short}-{stamp}.pdf"


# NOTE: define "latest" routes BEFORE {id} routes so FastAPI matches correctly.

@router.get("/latest/report.pdf", summary="PDF report for the latest incident")
def latest_report_pdf(db: Session = Depends(get_db_session)) -> Response:
    incident_id = _latest_incident_id(db)
    if incident_id is None:
        raise not_found("Incident", "latest")
    report = build_report(db, incident_id)
    if report is None:
        raise not_found("Incident", incident_id)
    from app.reports.pdf import render_pdf  # noqa: PLC0415
    pdf_bytes = render_pdf(report)
    fname = _pdf_filename(incident_id, report.get("generated_at"))
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@router.get("/{incident_id}/report", summary="JSON report for a specific incident")
def incident_report_json(incident_id: str, db: Session = Depends(get_db_session)) -> dict:
    report = build_report(db, incident_id)
    if report is None:
        raise not_found("Incident", incident_id)
    return report


@router.get("/{incident_id}/report.pdf", summary="PDF report for a specific incident")
def incident_report_pdf(incident_id: str, db: Session = Depends(get_db_session)) -> Response:
    report = build_report(db, incident_id)
    if report is None:
        raise not_found("Incident", incident_id)
    from app.reports.pdf import render_pdf  # noqa: PLC0415
    pdf_bytes = render_pdf(report)
    fname = _pdf_filename(incident_id, report.get("generated_at"))
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )
