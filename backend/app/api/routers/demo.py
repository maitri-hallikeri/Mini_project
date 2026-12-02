"""
Demo control endpoints — only for lab use, not production.

POST /api/v1/demo/protection  {"enabled": true|false}
  Enable or disable mitigation.  When false the pipeline detects and
  records but applies no Nginx rules.
"""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

router = APIRouter()


class ProtectionRequest(BaseModel):
    enabled: bool


class ProtectionResponse(BaseModel):
    protection_enabled: bool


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
