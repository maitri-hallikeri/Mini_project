"""
Risk assessment router.

Owner: Member 3 (backend core).

GET /api/v1/risk/current  — most recent assessment (null before the first one).
GET /api/v1/risk/history — stored assessments, newest first.
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import get_db_session
from app.repositories.risk import RiskRepository
from app.schemas.detection import RiskAssessment

router = APIRouter()


@router.get(
    "/current",
    response_model=RiskAssessment | None,
    summary="Most recent risk assessment",
    description=(
        "Returns the risk assessment for the latest completed traffic window, "
        "or null if no assessment has been produced yet."
    ),
)
def get_current_risk(
    db: Session = Depends(get_db_session),
) -> RiskAssessment | None:
    """Return the most recent risk assessment, or null."""
    row = RiskRepository(db).latest()
    if row is None:
        return None
    return row.to_schema()


@router.get(
    "/history",
    response_model=list[RiskAssessment],
    summary="Risk assessment history",
    description="Returns all stored risk assessments ordered by window start, newest first.",
)
def list_risk_history(
    limit: int = Query(default=100, ge=1, le=1000, description="Maximum number of assessments."),
    since: datetime | None = Query(default=None, description="Only assessments after this UTC time."),
    db: Session = Depends(get_db_session),
) -> list[RiskAssessment]:
    """Return historical risk assessments, newest first."""
    rows = RiskRepository(db).list(limit=limit, since=since)
    return [row.to_schema() for row in rows]
