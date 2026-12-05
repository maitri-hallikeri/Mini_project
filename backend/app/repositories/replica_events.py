"""Repository for replica health/recovery events (SQLite via SQLAlchemy 2.0)."""

from __future__ import annotations

import json
from datetime import datetime
from typing import TYPE_CHECKING

from app.models.replica_event import ReplicaEvent
from app.schemas.recovery import RecoveryEvent

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


class ReplicaEventRepository:
    """Write-once CRUD access to the ``replica_events`` table."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def add(self, event: RecoveryEvent) -> ReplicaEvent:
        row = ReplicaEvent(
            replica_id=event.replica_id,
            action=event.action.value,
            success=event.success,
            timestamp=event.timestamp,
            details_json=json.dumps(event.details),
        )
        self._db.add(row)
        self._db.commit()
        return row

    def list(self, limit: int = 50, replica_id: str | None = None, since: datetime | None = None) -> list[ReplicaEvent]:
        q = self._db.query(ReplicaEvent).order_by(ReplicaEvent.timestamp.desc())
        if replica_id is not None:
            q = q.filter(ReplicaEvent.replica_id == replica_id)
        if since is not None:
            q = q.filter(ReplicaEvent.timestamp > since)
        return q.limit(limit).all()

    def latest_per_replica(self) -> dict[str, ReplicaEvent]:
        """Return the most recent event row for each replica_id."""
        rows = (
            self._db.query(ReplicaEvent)
            .order_by(ReplicaEvent.replica_id, ReplicaEvent.timestamp.desc())
            .all()
        )
        seen: dict[str, ReplicaEvent] = {}
        for row in rows:
            seen.setdefault(row.replica_id, row)
        return seen
