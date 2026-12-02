"""
Detection-to-recovery pipeline orchestrator.

Owner: Member 3 (backend core).

Steps executed per cycle:
  1.  Read new log records from the log source.
  2.  Add records to the window aggregator; pop any completed windows.
  3.  For each completed window: extract features.
  4.  Fetch the current baseline profile (by window start hour).
  5.  Combined detection (DetectionRunner).
  6.  Persist TrafficWindow and RiskAssessment.
  7.  If PROTECTION_ENABLED: decide + apply mitigation actions.
  8.  Expire due actions every cycle.
  8b. Auto-rollback: after CALM_WINDOWS_BEFORE_ROLLBACK consecutive LOW
      windows roll back all ACTIVE actions and reset the calm counter.
  9.  [HOOK — recovery] check replica health (pending).
  10. [HOOK — recovery] recover unhealthy replicas (pending).
  11. [HOOK — incidents] incident lifecycle (pending).
  12. Publish risk_update event to the event bus.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from app.orchestrator.event_bus import EventBus
from app.repositories.risk import RiskRepository
from app.repositories.windows import WindowRepository
from app.schemas.detection import RiskLevel
from app.schemas.mitigation import ActionStatus
from app.schemas.traffic import RequestLogRecord, WindowFeatures

logger = logging.getLogger(__name__)


class Pipeline:
    """
    End-to-end detection + mitigation pipeline.

    All arguments must be fully-constructed, stateful objects built ONCE
    by the scheduler so cross-window state survives between cycles.
    """

    def __init__(
        self,
        log_source: Any,
        window_aggregator: Any,
        feature_extractor: Any,
        baseline_store: Any,
        detection_runner: Any,
        mitigation_ctrl: Any,
        health_checker: Any,
        recovery_manager: Any,
        session_factory: Callable,
        bus: EventBus,
        protection_enabled: bool = True,
        calm_windows: int = 3,
    ) -> None:
        self._log_source = log_source
        self._window_aggregator = window_aggregator
        self._feature_extractor = feature_extractor
        self._baseline_store = baseline_store
        self._detection_runner = detection_runner
        self._mitigation_ctrl = mitigation_ctrl
        self._health_checker = health_checker
        self._recovery_manager = recovery_manager
        self._session_factory = session_factory
        self._bus = bus
        self._protection_enabled = protection_enabled
        self._calm_window_threshold = calm_windows
        self._consecutive_low = 0

    # ------------------------------------------------------------------ #
    # Protection switch — toggled by POST /api/v1/demo/protection
    # ------------------------------------------------------------------ #
    @property
    def protection_enabled(self) -> bool:
        return self._protection_enabled

    @protection_enabled.setter
    def protection_enabled(self, value: bool) -> None:
        self._protection_enabled = value
        logger.info("Protection switch set to %s", value)

    # ------------------------------------------------------------------ #
    # Main cycle
    # ------------------------------------------------------------------ #

    async def run_cycle(self) -> None:
        now = datetime.now(UTC)

        # Step 1: read new records.
        records: list[RequestLogRecord] = self._log_source.read_new_records()

        # Step 2: aggregate into windows.
        self._window_aggregator.add(records)
        ready_windows = self._window_aggregator.pop_ready_windows(now)

        # Step 8: expire due actions every cycle regardless of windows.
        if self._mitigation_ctrl is not None:
            try:
                self._mitigation_ctrl.expire_due(now)
            except Exception:  # noqa: BLE001
                logger.exception("expire_due error")

        if not ready_windows:
            return

        for window_start, window_end, window_records in ready_windows:
            # Step 3.
            features: WindowFeatures = self._feature_extractor.extract(
                window_records, window_start, window_end
            )

            # Step 4.
            baseline = self._baseline_store.get(window_start)

            # Step 5.
            assessment = self._detection_runner.run(features, window_records, baseline)

            # Step 6: persist.
            with self._session_factory() as session:
                WindowRepository(session).add(features)
                RiskRepository(session).add(assessment)

            # Baseline update on LOW.
            if assessment.level == RiskLevel.LOW:
                self._baseline_store.update(features)
                self._consecutive_low += 1
            else:
                self._consecutive_low = 0

            # Step 7: mitigation.
            if self._protection_enabled and self._mitigation_ctrl is not None:
                try:
                    actions = self._mitigation_ctrl.decide(assessment)
                    self._mitigation_ctrl.apply(actions)
                except Exception:  # noqa: BLE001
                    logger.exception("Mitigation apply error")

            # Step 8b: calm-window auto-rollback.
            if (
                self._consecutive_low >= self._calm_window_threshold
                and self._mitigation_ctrl is not None
            ):
                active = [
                    a for a in self._mitigation_ctrl._actions.values()  # noqa: SLF001
                    if a.status == ActionStatus.ACTIVE
                ]
                for action in active:
                    try:
                        self._mitigation_ctrl.rollback(action.id, actor="auto-rollback")
                        logger.info("Auto-rolled back action %s after calm period.", action.id)
                    except Exception:  # noqa: BLE001
                        logger.exception("Auto-rollback error for %s", action.id)
                if active:
                    self._consecutive_low = 0

            # Steps 9-11: hooks (pending).
            # TODO(member3): recovery, incidents.

            # Step 12: publish.
            await self._bus.publish("risk_update", assessment.model_dump(mode="json"))

            logger.info(
                "window %s→%s: %d req %.1f rps level=%s score=%.1f",
                window_start.isoformat(),
                window_end.isoformat(),
                features.total_requests,
                features.requests_per_sec,
                assessment.level.value,
                assessment.score,
            )
