"""Repository for mitigation action records (SQLite via SQLAlchemy 2.0)."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from app.models.mitigation_action import MitigationActionModel
from app.schemas.mitigation import ActionStatus, ActionType, MitigationAction

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


class MitigationRepository:
    """CRUD access to the ``mitigation_actions`` table."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def add(self, action: MitigationAction) -> MitigationActionModel:
        row = MitigationActionModel(
            id=action.id,
            action_type=action.action_type.value,
            status=action.status.value,
            target=action.target,
            parameters_json=json.dumps(action.parameters),
            risk_level=action.risk_level,
            reason=action.reason,
            incident_id=action.incident_id,
            action_created_at=action.created_at,
            expires_at=action.expires_at,
        )
        self._db.merge(row)  # merge so upsert works when called on update too
        self._db.commit()
        return row

    def get(self, action_id: str) -> MitigationActionModel | None:
        return self._db.get(MitigationActionModel, action_id)

    def list(self, status: ActionStatus | None = None) -> list[MitigationActionModel]:
        q = self._db.query(MitigationActionModel).order_by(
            MitigationActionModel.action_created_at.desc()
        )
        if status is not None:
            q = q.filter(MitigationActionModel.status == status.value)
        return q.all()

    def update_status(self, action_id: str, status: ActionStatus) -> MitigationActionModel | None:
        row = self._db.get(MitigationActionModel, action_id)
        if row is not None:
            row.status = status.value
            self._db.commit()
        return row

    # ------------------------------------------------------------------ #
    # Schema conversion helper used by API routers
    # ------------------------------------------------------------------ #

    @staticmethod
    def to_schema(row: MitigationActionModel) -> MitigationAction:
        return MitigationAction(
            id=row.id,
            action_type=ActionType(row.action_type),
            status=ActionStatus(row.status),
            target=row.target,
            parameters=json.loads(row.parameters_json or "{}"),
            risk_level=row.risk_level,
            reason=row.reason,
            incident_id=row.incident_id,
            created_at=row.action_created_at,
            expires_at=row.expires_at,
        )
