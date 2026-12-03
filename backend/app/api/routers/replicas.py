"""
Replicas router.

Owner: Member 3 (backend core).

GET /api/v1/replicas              — current status per replica
GET /api/v1/replicas/events       — recent recovery events, newest first
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import get_db_session
from app.repositories.replica_events import ReplicaEventRepository

router = APIRouter()


class ReplicaStatusResponse(BaseModel):
    replica_id: str
    status: str  # HEALTHY | UNHEALTHY | REMOVED
    consecutive_failures: int
    last_event: str | None = None


class ReplicaEventResponse(BaseModel):
    id: int
    replica_id: str
    action: str
    success: bool
    timestamp: datetime
    details: dict


@router.get(
    "",
    response_model=list[ReplicaStatusResponse],
    summary="Current status of every configured replica",
)
def list_replicas() -> list[ReplicaStatusResponse]:
    """Return per-replica status from the RecoveryRunner's in-memory state."""
    from app.orchestrator.scheduler import _scheduler_instance  # noqa: PLC0415

    if (
        _scheduler_instance is not None
        and hasattr(_scheduler_instance, "_recovery_runner")
        and _scheduler_instance._recovery_runner is not None  # noqa: SLF001
    ):
        statuses = _scheduler_instance._recovery_runner.current_status()  # noqa: SLF001
        return [ReplicaStatusResponse(**s) for s in statuses]
    return []


@router.get(
    "/events",
    response_model=list[ReplicaEventResponse],
    summary="Recent replica recovery events, newest first",
)
def list_replica_events(
    limit: int = Query(default=50, ge=1, le=500),
    db: Session = Depends(get_db_session),
) -> list[ReplicaEventResponse]:
    import json  # noqa: PLC0415

    rows = ReplicaEventRepository(db).list(limit=limit)
    return [
        ReplicaEventResponse(
            id=row.id,
            replica_id=row.replica_id,
            action=row.action,
            success=row.success,
            timestamp=row.timestamp,
            details=json.loads(row.details_json or "{}"),
        )
        for row in rows
    ]
