"""Repository for the immutable audit log (SQLite via SQLAlchemy 2.0)."""

from __future__ import annotations

import json
from datetime import datetime
from typing import TYPE_CHECKING

from app.models.audit_log import AuditLog
from app.schemas.mitigation import AuditRecord

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


class AuditRepository:
    """Write-once CRUD access to the ``audit_logs`` table."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def add(self, record: AuditRecord) -> AuditLog:
        row = AuditLog(
            id=record.id,
            timestamp=record.timestamp,
            actor=record.actor,
            event_type=record.event_type,
            details_json=json.dumps(record.details),
            action_id=record.action_id,
        )
        self._db.add(row)
        self._db.commit()
        return row

    def list(
        self,
        action_id: str | None = None,
        since: datetime | None = None,
        limit: int = 200,
    ) -> list[AuditLog]:
        q = self._db.query(AuditLog).order_by(AuditLog.timestamp.desc())
        if action_id is not None:
            q = q.filter(AuditLog.action_id == action_id)
        if since is not None:
            q = q.filter(AuditLog.timestamp >= since)
        return q.limit(limit).all()
