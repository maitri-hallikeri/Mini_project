"""
Replicas router.

GET /api/v1/replicas              — current status per replica
GET /api/v1/replicas/events       — recent recovery events, newest first
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import get_db_session
from app.repositories.replica_events import ReplicaEventRepository

router = APIRouter()


def _utc_z(dt: datetime | None) -> str | None:
    """Return dt as a UTC ISO string ending in 'Z', or None."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    else:
        dt = dt.astimezone(UTC)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


class ReplicaStatusResponse(BaseModel):
    replica_id: str
    status: str  # HEALTHY | UNHEALTHY | RESTARTING
    consecutive_failures: int
    last_check: str | None = None   # UTC "Z" string from last health probe
    last_event: str | None = None   # name of the latest recovery event


class ReplicaEventResponse(BaseModel):
    id: int
    replica_id: str
    action: str
    success: bool
    timestamp: str    # UTC "Z" string
    details: dict


@router.get(
    "",
    response_model=list[ReplicaStatusResponse],
    summary="Current status of every configured replica",
)
def list_replicas(db: Session = Depends(get_db_session)) -> list[ReplicaStatusResponse]:
    from app.orchestrator.scheduler import _scheduler_instance  # noqa: PLC0415

    base_statuses: list[dict] = []
    if (
        _scheduler_instance is not None
        and hasattr(_scheduler_instance, "_recovery_runner")
        and _scheduler_instance._recovery_runner is not None  # noqa: SLF001
    ):
        base_statuses = _scheduler_instance._recovery_runner.current_status()  # noqa: SLF001

    latest_events = ReplicaEventRepository(db).latest_per_replica()

    result = []
    for s in base_statuses:
        rid = s["replica_id"]
        row = latest_events.get(rid)
        last_event = row.action if row else None
        # last_check comes from the runner's in-memory probe timestamp (item 2).
        last_check = _utc_z(s.get("last_check"))
        result.append(ReplicaStatusResponse(
            replica_id=rid,
            status=s["status"],
            consecutive_failures=s["consecutive_failures"],
            last_check=last_check,
            last_event=last_event,
        ))
    return result


@router.get(
    "/events",
    response_model=list[ReplicaEventResponse],
    summary="Recent replica recovery events, newest first",
)
def list_replica_events(
    limit: int = Query(default=50, ge=1, le=500),
    since: str | None = Query(default=None, description="Return only events after this UTC ISO timestamp"),
    db: Session = Depends(get_db_session),
) -> list[ReplicaEventResponse]:
    since_dt: datetime | None = None
    if since is not None:
        # Treat a string without timezone info as UTC.
        s = since.rstrip("Z")
        try:
            since_dt = datetime.fromisoformat(s).replace(tzinfo=UTC)
        except ValueError:
            since_dt = None

    rows = ReplicaEventRepository(db).list(limit=limit, since=since_dt)
    return [
        ReplicaEventResponse(
            id=row.id,
            replica_id=row.replica_id,
            action=row.action,
            success=row.success,
            timestamp=_utc_z(row.timestamp) or "",
            details=json.loads(row.details_json or "{}"),
        )
        for row in rows
    ]
