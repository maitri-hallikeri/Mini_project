"""
Demo control endpoints — only for lab use, not production.

POST /api/v1/demo/protection  {"enabled": true|false}
POST /api/v1/demo/reset       rolls back every active action and restores default rule files
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import get_db_session

logger = logging.getLogger(__name__)

router = APIRouter()


class ProtectionRequest(BaseModel):
    enabled: bool


class ProtectionResponse(BaseModel):
    protection_enabled: bool


class ResetResponse(BaseModel):
    reset: bool
    rolled_back: int
    tables_cleared: list[str]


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
    "/replicas/{replica_id}/fail",
    summary="[LAB] Make a replica's /health return 503",
    tags=["demo"],
)
def replica_fail(replica_id: str) -> dict:
    """POST /admin/health/fail to the named replica (app1 or app2)."""
    from fastapi import HTTPException  # noqa: PLC0415
    _validate_replica_id(replica_id)
    result = _call_replica_admin(replica_id, "fail")
    if result is None:
        raise HTTPException(status_code=502, detail=f"Could not reach {replica_id}")
    return result


@router.post(
    "/replicas/{replica_id}/recover",
    summary="[LAB] Make a replica's /health return 200 again",
    tags=["demo"],
)
def replica_recover(replica_id: str) -> dict:
    """POST /admin/health/recover to the named replica (app1 or app2)."""
    from fastapi import HTTPException  # noqa: PLC0415
    _validate_replica_id(replica_id)
    result = _call_replica_admin(replica_id, "recover")
    if result is None:
        raise HTTPException(status_code=502, detail=f"Could not reach {replica_id}")
    return result


def _validate_replica_id(replica_id: str) -> None:
    from fastapi import HTTPException  # noqa: PLC0415
    if replica_id not in {"app1", "app2"}:
        raise HTTPException(status_code=400, detail="replica_id must be app1 or app2")


def _call_replica_admin(replica_id: str, action: str) -> dict | None:
    """POST http://<replica_id>:8000/admin/health/<action> over the compose network."""
    import httpx  # noqa: PLC0415
    try:
        resp = httpx.post(f"http://{replica_id}:8000/admin/health/{action}", timeout=5.0)
        return resp.json()
    except Exception:  # noqa: BLE001
        return None


@router.post(
    "/reset",    response_model=ResetResponse,
    summary="[LAB] Roll back all active actions and restore default Nginx rule files",
    tags=["demo"],
)
def reset_demo(
    clear_history: bool = Query(default=False, description="Also delete all rows from mitigations, audit, risk, and window tables."),
    db: Session = Depends(get_db_session),
) -> ResetResponse:
    """
    Roll back every ACTIVE mitigation action, restore blocklist.conf,
    rate_limits.conf and ip_rate_map.conf to their empty defaults,
    validate with nginx -t, and reload.  Resets the consecutive-low counter.
    When clear_history=true also truncates the mitigations, audit_logs,
    risk_assessments, and traffic_windows tables (never the baseline).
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
        # Close any open incident.
        try:
            pipeline._incident_tracker.close_now()  # noqa: SLF001
        except Exception:  # noqa: BLE001
            pass

    # Also restore the upstream file, start any stopped containers, and clear
    # the recovery runner's in-memory counters.
    if _scheduler_instance is not None and hasattr(_scheduler_instance, "_recovery_runner"):
        runner = _scheduler_instance._recovery_runner  # noqa: SLF001
        if runner is not None:
            runner.reset()
            runner._sync_upstream_safe(force_reload=True)  # noqa: SLF001
            # Clear any pending "host not found" retry on the nginx writer.
            if hasattr(runner._writer, "_pending_reload_since"):  # noqa: SLF001
                runner._writer._pending_reload_since = None  # noqa: SLF001
            # Attempt to start any containers that may be stopped.
            try:
                import docker  # noqa: PLC0415
                client = docker.from_env()
                for rid in runner._replica_port:  # noqa: SLF001
                    try:
                        containers = client.containers.list(
                            all=True,
                            filters={"label": f"com.docker.compose.service={rid}"},
                        )
                        for container in containers:
                            if container.status != "running":
                                container.start()
                                logger.info("Started stopped container %s", rid)
                    except Exception:  # noqa: BLE001
                        pass
                client.close()
            except Exception:  # noqa: BLE001
                logger.debug("Could not start containers via Docker SDK (not critical)")

    tables_cleared: list[str] = []
    if clear_history:
        from app.models.audit_log import AuditLog  # noqa: PLC0415
        from app.models.mitigation_action import MitigationActionModel  # noqa: PLC0415
        from app.models.risk_assessment import RiskAssessmentModel  # noqa: PLC0415
        from app.models.traffic_window import TrafficWindow  # noqa: PLC0415

        for model_cls in (AuditLog, MitigationActionModel, RiskAssessmentModel, TrafficWindow):
            db.query(model_cls).delete(synchronize_session=False)
            tables_cleared.append(model_cls.__tablename__)
        from app.models.incident import Incident as IncidentModel  # noqa: PLC0415
        db.query(IncidentModel).delete(synchronize_session=False)
        tables_cleared.append(IncidentModel.__tablename__)
        from app.models.replica_event import ReplicaEvent as ReplicaEventModel  # noqa: PLC0415
        db.query(ReplicaEventModel).delete(synchronize_session=False)
        tables_cleared.append(ReplicaEventModel.__tablename__)
        db.commit()

    return ResetResponse(reset=True, rolled_back=rolled_back, tables_cleared=tables_cleared)
