"""
Mitigation actions router.

Owner: Member 3 (backend core).
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.orm import Session

from app.api.deps import get_db_session
from app.repositories.mitigations import MitigationRepository
from app.schemas.mitigation import ActionStatus, MitigationAction

router = APIRouter()


@router.get(
    "",
    response_model=list[MitigationAction],
    summary="List mitigation actions",
)
def list_mitigations(
    status: ActionStatus | None = Query(default=None, description="Filter by action status."),
    db: Session = Depends(get_db_session),
) -> list[MitigationAction]:
    repo = MitigationRepository(db)
    rows = repo.list(status=status)
    return [repo.to_schema(row) for row in rows]


@router.post(
    "/{action_id}/rollback",
    response_model=MitigationAction,
    summary="Roll back a mitigation action",
)
def rollback_mitigation(
    action_id: str = Path(..., description="UUID of the action to roll back."),
    db: Session = Depends(get_db_session),
) -> MitigationAction:
    from fastapi import HTTPException  # noqa: PLC0415

    from app.orchestrator.scheduler import _scheduler_instance  # noqa: PLC0415

    # First try in-memory controller (live pipeline).
    if _scheduler_instance is not None and _scheduler_instance._pipeline is not None:  # noqa: SLF001
        ctrl = _scheduler_instance._pipeline._mitigation_ctrl  # noqa: SLF001
        if ctrl is not None:
            try:
                action = ctrl.rollback(action_id, actor="operator")
                # Sync DB status.
                MitigationRepository(db).update_status(action_id, action.status)
                return action
            except KeyError:
                pass

    # Fallback: DB-only rollback.
    repo = MitigationRepository(db)
    row = repo.update_status(action_id, ActionStatus.ROLLED_BACK)
    if row is None:
        raise HTTPException(status_code=404, detail=f"Action '{action_id}' not found.")
    return repo.to_schema(row)
