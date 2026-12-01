"""
Traffic window router.

Owner: Member 3 (backend core).

GET /api/v1/traffic/windows — recent feature windows, newest first.
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import get_db_session
from app.repositories.windows import WindowRepository
from app.schemas.traffic import WindowFeatures

router = APIRouter()


@router.get(
    "/windows",
    response_model=list[WindowFeatures],
    summary="List recent traffic windows",
    description=(
        "Returns aggregated feature snapshots for recent time windows, "
        "ordered by window start (newest first)."
    ),
)
def list_windows(
    limit: int = Query(
        default=100, ge=1, le=1000,
        description="Maximum number of windows to return.",
    ),
    since: datetime | None = Query(
        default=None,
        description="Return only windows after this UTC timestamp.",
    ),
    db: Session = Depends(get_db_session),
) -> list[WindowFeatures]:
    """Return recent traffic windows, newest first."""
    rows = WindowRepository(db).list(limit=limit, since=since)
    return [row.to_features() for row in rows]
