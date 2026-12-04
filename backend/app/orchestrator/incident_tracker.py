"""
In-memory incident tracker — opened by the pipeline on the first HIGH/CRITICAL
assessment, updated each window, closed by the calm-period rollback.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from app.models.incident import Incident as IncidentModel
from app.schemas.detection import RiskLevel
from app.schemas.mitigation import ActionType
from app.schemas.traffic import RequestLogRecord

logger = logging.getLogger(__name__)


class IncidentTracker:
    """Holds one open incident and handles all mutations."""

    def __init__(self, session_factory: Any, bus: Any, allowlist_fn: Any) -> None:
        self._session_factory = session_factory
        self._bus = bus
        self._is_allowlisted = allowlist_fn  # callable(ip) -> bool
        self._current: IncidentModel | None = None

    # ------------------------------------------------------------------ #
    # Public API (called from pipeline.run_cycle)
    # ------------------------------------------------------------------ #

    def is_open(self) -> bool:
        return self._current is not None

    def current_id(self) -> str | None:
        return self._current.id if self._current else None

    async def on_assessment(
        self,
        assessment: Any,
        window_records: list[RequestLogRecord],
        window_start: datetime,
    ) -> None:
        level = assessment.level
        now = datetime.now(UTC)

        if not self.is_open():
            if level in (RiskLevel.HIGH, RiskLevel.CRITICAL):
                await self._open(assessment, window_start, now)
        else:
            await self._update(assessment, window_records, now)

    async def on_action_applied(self, action: Any) -> None:
        if not self.is_open():
            return
        inc = self._current
        if inc.mitigated_at is None and action.action_type in (
            ActionType.RATE_LIMIT, ActionType.TEMP_BLOCK_IP,
        ):
            inc.mitigated_at = datetime.now(UTC)
            self._save(inc)
            await self._bus.publish("mitigation_applied", {"incident_id": inc.id, "action_type": action.action_type.value})
        elif inc.mitigated_at is None and action.action_type == ActionType.PROTECT_ENDPOINT:
            # Fallback: endpoint rule is first
            inc.mitigated_at = datetime.now(UTC)
            self._save(inc)

    async def on_rollback(self) -> None:
        if not self.is_open():
            return
        await self._close(datetime.now(UTC))

    def close_now(self) -> None:
        """Synchronous close for demo/reset."""
        if not self.is_open():
            return
        inc = self._current
        inc.status = "CLOSED"
        inc.recovered_at = datetime.now(UTC)
        self._save(inc)
        self._current = None

    # ------------------------------------------------------------------ #
    # Private
    # ------------------------------------------------------------------ #

    async def _open(self, assessment: Any, window_start: datetime, now: datetime) -> None:
        ips_json = json.dumps(assessment.offending_ips)
        inc = IncidentModel(
            id=str(uuid.uuid4()),
            status="OPEN",
            scenario=assessment.scenario.value,
            peak_risk_level=assessment.level.value,
            peak_score=assessment.score,
            started_at=now,
            attack_start=window_start,
            detected_at=now,
            offending_ips=ips_json,
            total_requests=0,
            ok_requests=0,
            legit_total=0,
            legit_ok=0,
        )
        with self._session_factory() as s:
            from app.repositories.incidents import IncidentRepository  # noqa: PLC0415
            self._current = IncidentRepository(s).add(inc)
        logger.info("Incident %s opened (level=%s)", inc.id, assessment.level.value)
        payload = self._to_payload(self._current)
        await self._bus.publish("incident_opened", payload)

    async def _update(self, assessment: Any, records: list[RequestLogRecord], now: datetime) -> None:
        inc = self._current
        level = assessment.level

        # Update peak
        if _level_order(level) > _level_order(RiskLevel(inc.peak_risk_level)):
            inc.peak_risk_level = level.value
        if assessment.score > (inc.peak_score or 0.0):
            inc.peak_score = assessment.score

        # Merge offending IPs
        existing = set(json.loads(inc.offending_ips or "[]"))
        existing.update(assessment.offending_ips)
        inc.offending_ips = json.dumps(sorted(existing))

        # Update counters
        offender_set = existing
        for rec in records:
            inc.total_requests = (inc.total_requests or 0) + 1
            if rec.status < 500:
                inc.ok_requests = (inc.ok_requests or 0) + 1
            if rec.remote_addr not in offender_set and not self._is_allowlisted(rec.remote_addr):
                inc.legit_total = (inc.legit_total or 0) + 1
                if rec.status < 400:
                    inc.legit_ok = (inc.legit_ok or 0) + 1

        self._save(inc)

    async def _close(self, now: datetime) -> None:
        inc = self._current
        inc.status = "CLOSED"
        inc.recovered_at = now
        if inc.total_requests and inc.total_requests > 0:
            inc.legit_success_rate = (inc.legit_ok or 0) / inc.total_requests
        self._save(inc)
        logger.info("Incident %s closed", inc.id)
        payload = self._to_payload(inc)
        await self._bus.publish("incident_closed", payload)
        self._current = None

    def _save(self, inc: IncidentModel) -> None:
        with self._session_factory() as s:
            s.merge(inc)
            s.commit()

    def _to_payload(self, inc: IncidentModel) -> dict:
        return {
            "id": inc.id,
            "status": inc.status,
            "scenario": inc.scenario,
            "peak_risk_level": inc.peak_risk_level,
        }


def _level_order(level: RiskLevel) -> int:
    return {RiskLevel.LOW: 0, RiskLevel.MEDIUM: 1, RiskLevel.HIGH: 2, RiskLevel.CRITICAL: 3}.get(level, 0)
