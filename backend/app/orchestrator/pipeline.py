"""
Detection-to-recovery pipeline orchestrator.

Owner: Member 3 (backend core).

The ``Pipeline`` wires together all module interfaces through dependency
injection.  ``run_cycle()`` executes the numbered steps below for every
completed traffic window.  Mitigation and recovery are left as clean hook
points (steps 7-10) until those modules are wired into the cycle.

Steps (executed per cycle, every PIPELINE tick):
  1.  Read new log records from the log source.
  2.  Add records to the window aggregator; pop any completed windows.
  3.  For each completed window: extract features (the window's raw
      records are kept — the P99 and persistence detectors need them).
  4.  Fetch the current baseline profile (by window start hour).
  5.  Combined detection: DetectionRunner runs the engine plus the P99,
      multi-signal and temporal persistence detectors and merges them
      into ONE RiskAssessment.
  6.  Persist the TrafficWindow and RiskAssessment via the repositories
      (a fresh DB session is opened and closed for every cycle).
      If the window was LOW risk, update the learned baseline.
  7.  [HOOK — mitigation] decide + apply mitigation actions
      (TODO(member3): call self._mitigation_ctrl.decide/apply).
  8.  [HOOK — mitigation] expire due actions
      (TODO(member3): call self._mitigation_ctrl.expire_due).
  9.  [HOOK — recovery] check replica health
      (TODO(member3): call self._health_checker.check_all()).
  10. [HOOK — recovery] recover unhealthy replicas
      (TODO(member3): call self._recovery_manager.recover / restore_routing).
  11. [HOOK — incidents] update incident timing milestones
      (TODO(member3): incident lifecycle tracking).
  12. Publish a ``risk_update`` event to the event bus for WebSocket clients.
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
from app.schemas.traffic import RequestLogRecord, WindowFeatures

logger = logging.getLogger(__name__)


class Pipeline:
    """
    End-to-end detection pipeline (mitigation/recovery hooks pending).

    All arguments must be fully-constructed, stateful objects that are
    created ONCE by the scheduler (never per cycle — the persistence
    detectors and the mitigation controller keep cross-window state).

    Args:
        log_source:        ``NginxLogSource`` — reads appended log lines.
        window_aggregator: ``FixedWindowAggregator`` — buckets records.
        feature_extractor: ``WindowFeatureExtractor``.
        baseline_store:    ``InMemoryBaselineStore`` (seeded at startup).
        detection_runner:  ``DetectionRunner`` — combined detection.
        mitigation_ctrl:   ``DefaultMitigationController`` (hook, unused yet).
        health_checker:    ``HttpHealthChecker`` (hook, unused yet).
        recovery_manager:  ``DefaultRecoveryManager`` (hook, unused yet).
        session_factory:   SQLAlchemy ``sessionmaker``; one session per cycle.
        bus:               ``EventBus`` for WebSocket broadcasts.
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

    async def run_cycle(self) -> None:
        """Execute one pipeline tick (read → window → features → detect → persist → publish)."""
        now = datetime.now(UTC)

        # Step 1: read new records appended since the last cycle.
        records: list[RequestLogRecord] = self._log_source.read_new_records()

        # Step 2: buffer into 10-second windows and pop completed ones.
        self._window_aggregator.add(records)
        ready_windows = self._window_aggregator.pop_ready_windows(now)

        if not ready_windows:
            return

        for window_start, window_end, window_records in ready_windows:
            # Step 3: extract features (window_records are the raw
            # RequestLogRecords the P99/persistence detectors need).
            features: WindowFeatures = self._feature_extractor.extract(
                window_records, window_start, window_end
            )

            # Step 4: baseline for this window's hour bucket.
            baseline = self._baseline_store.get(window_start)

            # Step 5: combined detection (engine + P99 + persistence).
            assessment = self._detection_runner.run(features, window_records, baseline)

            # Step 6: persist with a fresh session for this cycle.
            with self._session_factory() as session:
                window_repo = WindowRepository(session)
                risk_repo = RiskRepository(session)
                window_repo.add(features)
                risk_repo.add(assessment)

            # Learn from normal traffic only.
            if assessment.level == RiskLevel.LOW:
                self._baseline_store.update(features)

            # --------------------------------------------------------------- #
            # Steps 7-11: hook points (not yet wired).
            #
            # TODO(member3): mitigation
            #   actions = self._mitigation_ctrl.decide(assessment)
            #   self._mitigation_ctrl.apply(actions)
            #   self._mitigation_ctrl.expire_due(now)
            #
            # TODO(member3): recovery
            #   health = self._health_checker.check_all()
            #   unhealthy = [r for r in health if not r.healthy]
            #   self._recovery_manager.recover(unhealthy)
            #
            # TODO(member3): incidents — open on first HIGH/CRITICAL, then
            # stamp t_detect / t_mitigate / t_recover as each milestone hits.
            # --------------------------------------------------------------- #

            # Step 12: broadcast to WebSocket clients.
            await self._bus.publish("risk_update", assessment.model_dump(mode="json"))

            logger.info(
                "window %s → %s: %s requests, %.1f rps, level=%s score=%.1f (%d signals)",
                window_start.isoformat(),
                window_end.isoformat(),
                features.total_requests,
                features.requests_per_sec,
                assessment.level.value,
                assessment.score,
                len(assessment.signals),
            )
