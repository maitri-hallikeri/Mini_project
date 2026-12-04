"""Repository for incident records."""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.models.incident import Incident
from app.schemas.incident import IncidentStatus

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


class IncidentRepository:
    def __init__(self, db: Session) -> None:
        self._db = db

    def add(self, incident: Incident) -> Incident:
        self._db.add(incident)
        self._db.commit()
        self._db.refresh(incident)
        return incident

    def get(self, incident_id: str) -> Incident | None:
        return self._db.get(Incident, incident_id)

    def get_open(self) -> Incident | None:
        return (
            self._db.query(Incident)
            .filter(Incident.status == "OPEN")
            .order_by(Incident.started_at.desc())
            .first()
        )

    def list(self, status: IncidentStatus | None = None, limit: int = 100) -> list[Incident]:
        q = self._db.query(Incident).order_by(Incident.started_at.desc())
        if status is not None:
            q = q.filter(Incident.status == status.value)
        return q.limit(limit).all()

    def update(self, incident: Incident) -> Incident:
        self._db.add(incident)
        self._db.commit()
        self._db.refresh(incident)
        return incident

    def close_all_open(self) -> int:
        from datetime import UTC, datetime  # noqa: PLC0415
        rows = self._db.query(Incident).filter(Incident.status == "OPEN").all()
        now = datetime.now(UTC)
        for row in rows:
            row.status = "CLOSED"
            row.recovered_at = now
        self._db.commit()
        return len(rows)

    def delete_all(self) -> None:
        self._db.query(Incident).delete(synchronize_session=False)
        self._db.commit()
