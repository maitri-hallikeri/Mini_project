"""
Demo control endpoints — only for lab use, not production.

POST /api/v1/demo/protection  {"enabled": true|false}
POST /api/v1/demo/reset       rolls back every active action and restores default rule files
"""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

router = APIRouter()


class ProtectionRequest(BaseModel):
    enabled: bool


class ProtectionResponse(BaseModel):
    protection_enabled: bool


class ResetResponse(BaseModel):
    reset: bool
    rolled_back: int


@router.post(
    "/protection",
    response_model=ProtectionResponse,
    summary="[LAB] Enable or disable mitigation",
    tags=["demo"],
)
def set_protection(body: ProtectionRequest) -> ProtectionResponse:
    """Toggle the pipeline's protection switch at runtime (lab / demo only)."""
    from app.orchestrator.scheduler import _scheduler_instance  # noqa: PLC0415

    if _scheduler_instance is not None and _scheduler_instance._pipeline is not None:  # noqa: SLF001
        _scheduler_instance._pipeline.protection_enabled = body.enabled  # noqa: SLF001

    return ProtectionResponse(protection_enabled=body.enabled)


@router.get(
    "/protection",
    response_model=ProtectionResponse,
    summary="[LAB] Get current protection state",
    tags=["demo"],
)
def get_protection() -> ProtectionResponse:
    from app.orchestrator.scheduler import _scheduler_instance  # noqa: PLC0415

    if _scheduler_instance is not None and _scheduler_instance._pipeline is not None:  # noqa: SLF001
        enabled = _scheduler_instance._pipeline.protection_enabled  # noqa: SLF001
    else:
        from app.core.config import get_settings  # noqa: PLC0415
        enabled = get_settings().PROTECTION_ENABLED

    return ProtectionResponse(protection_enabled=enabled)


@router.post(
    "/reset",
    response_model=ResetResponse,
    summary="[LAB] Roll back all active actions and restore default Nginx rule files",
    tags=["demo"],
)
def reset_demo() -> ResetResponse:
    """
    Roll back every ACTIVE mitigation action, restore blocklist.conf,
    rate_limits.conf and ip_rate_map.conf to their empty defaults,
    validate with nginx -t, and reload.  Resets the consecutive-low counter.
    """
    from app.orchestrator.pipeline import _restore_default_rules  # noqa: PLC0415
    from app.orchestrator.scheduler import _scheduler_instance  # noqa: PLC0415
    from app.schemas.mitigation import ActionStatus  # noqa: PLC0415

    rolled_back = 0
    if _scheduler_instance is not None and _scheduler_instance._pipeline is not None:  # noqa: SLF001
        pipeline = _scheduler_instance._pipeline  # noqa: SLF001
        ctrl = pipeline._mitigation_ctrl  # noqa: SLF001
        if ctrl is not None:
            active = [
                a for a in ctrl._actions.values()  # noqa: SLF001
                if a.status == ActionStatus.ACTIVE
            ]
            for action in active:
                try:
                    ctrl.rollback(action.id, actor="demo-reset")
                    rolled_back += 1
                except Exception:  # noqa: BLE001
                    pass
            _restore_default_rules(ctrl._writer)  # noqa: SLF001
        pipeline._consecutive_low = 0  # noqa: SLF001

    return ResetResponse(reset=True, rolled_back=rolled_back)
