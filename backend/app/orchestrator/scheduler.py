"""
Background scheduler that drives the pipeline loop.

Owner: Member 3 (backend core).

Every STATEFUL object (log source, aggregator, extractor, baseline store,
detectors, scorer, persistence detectors, mitigation controller, recovery
manager) is constructed exactly ONCE in ``start()`` — never inside the tick
loop, so cross-window state (persistence counters, active mitigation
actions, learned baseline) survives between cycles.

The loop ticks every ``TICK_SECONDS`` (2 s) while windows stay 10 s wide
(``Settings.WINDOW_SECONDS``).  If the Nginx access log does not exist yet
(e.g. nginx started after the backend), the scheduler waits for it instead
of failing.
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

from app.core.config import get_settings
from app.orchestrator.baseline_seeder import DEFAULT_BASELINE_CSV, seed_baseline_store
from app.orchestrator.event_bus import event_bus

logger = logging.getLogger(__name__)

# Module-level reference so API endpoints can reach the running scheduler.
_scheduler_instance: PipelineScheduler | None = None

# How often run_cycle() is called. Windows remain 10 s wide
# (Settings.WINDOW_SECONDS); the shorter tick means a completed window is
# picked up quickly instead of waiting a full window length.
TICK_SECONDS = 2

# How long to wait (seconds) for the access log to appear before giving up.
LOG_WAIT_TIMEOUT_S = 120


class PipelineScheduler:
    """
    Runs the detection pipeline on a fixed interval in the background.

    Usage (called from ``app/main.py`` lifespan)::

        scheduler = PipelineScheduler()
        await scheduler.start()   # non-blocking
        ...
        await scheduler.stop()    # graceful shutdown
    """

    def __init__(self) -> None:
        self._settings = get_settings()
        self._task: asyncio.Task | None = None
        self._recovery_task: asyncio.Task | None = None
        self._running = False
        self._pipeline = None

    async def start(self) -> None:
        """Build every stateful component once, then launch the tick loop."""
        global _scheduler_instance  # noqa: PLW0603
        _scheduler_instance = self
        settings = self._settings
        log_path = settings.NGINX_ACCESS_LOG_PATH

        # Wait for the Nginx access log (nginx may start after the backend).
        waited = 0
        while not os.path.exists(log_path):
            if waited >= LOG_WAIT_TIMEOUT_S:
                logger.error(
                    "Access log %s still missing after %ds — pipeline not started.",
                    log_path,
                    waited,
                )
                return
            if waited == 0:
                logger.info("Waiting for access log at %s ...", log_path)
            await asyncio.sleep(1)
            waited += 1

        # ------------------------------------------------------------------ #
        # Traffic analysis (Member 1) — stateful, build once.
        # ------------------------------------------------------------------ #
        from app.modules.traffic_analysis.baseline import InMemoryBaselineStore
        from app.modules.traffic_analysis.features import WindowFeatureExtractor
        from app.modules.traffic_analysis.log_source import NginxLogSource
        from app.modules.traffic_analysis.windowing import FixedWindowAggregator

        log_source = NginxLogSource(log_path)
        window_aggregator = FixedWindowAggregator(settings.WINDOW_SECONDS)
        feature_extractor = WindowFeatureExtractor()

        baseline_store = InMemoryBaselineStore()
        csv_path = Path(DEFAULT_BASELINE_CSV)
        if csv_path.is_file():
            seed_baseline_store(baseline_store, csv_path)
            logger.info("Baseline store pre-seeded from %s", csv_path)
        else:
            logger.warning(
                "Baseline CSV %s not found — StatisticalDetector stays blind "
                "until 30 windows are learned.",
                csv_path,
            )

        # ------------------------------------------------------------------ #
        # Detection (Member 2) — stateful persistence counters, build once.
        # ------------------------------------------------------------------ #
        from app.modules.detection.engine import DetectionEngine
        from app.modules.detection.multi_signal_persistence import (
            MultiSignalPersistenceDetector,
        )
        from app.modules.detection.p99_detector import P99Detector
        from app.modules.detection.risk_scoring import WeightedRiskScorer
        from app.modules.detection.rules import RuleDetector
        from app.modules.detection.statistical import StatisticalDetector
        from app.modules.detection.temporal_persistence import (
            TemporalPersistenceDetector,
        )
        from app.orchestrator.detection_runner import DetectionRunner

        engine = DetectionEngine(
            detectors=[RuleDetector(), StatisticalDetector()],
            scorer=WeightedRiskScorer(),
        )
        detection_runner = DetectionRunner(
            engine=engine,
            p99=P99Detector(),
            multi=MultiSignalPersistenceDetector(),
            temporal=TemporalPersistenceDetector(),
        )

        # ------------------------------------------------------------------ #
        # Mitigation and recovery (Member 2) — constructed once for the
        # upcoming hook points; NOT called by the pipeline yet.
        # ------------------------------------------------------------------ #
        from app.modules.mitigation.audit import DbAuditLogger
        from app.modules.mitigation.controller import DefaultMitigationController
        from app.modules.mitigation.nginx_writer import NginxRuleWriter
        from app.modules.recovery.health_checker import HttpHealthChecker
        from app.modules.recovery.recovery_manager import DefaultRecoveryManager

        # Real restart_fn: find the container by its compose service name
        # (which equals the replica_id — app1, app2) and restart it.
        def _make_docker_restart_fn():
            def _restart(replica_id: str) -> bool:
                try:
                    import docker  # noqa: PLC0415
                    client = docker.from_env()
                    try:
                        # all=True finds stopped containers too.
                        containers = client.containers.list(
                            all=True,
                            filters={"label": f"com.docker.compose.service={replica_id}"},
                        )
                        if not containers:
                            # Fallback: look up by container name directly.
                            try:
                                container = client.containers.get(replica_id)
                            except Exception:  # noqa: BLE001
                                logger.warning("No container found for replica %s", replica_id)
                                return False
                        else:
                            container = containers[0]

                        if container.status != "running":
                            container.start()
                            logger.info("Started stopped container for replica %s", replica_id)
                        else:
                            container.restart(timeout=5)
                            logger.info("Restarted running container for replica %s", replica_id)
                        return True
                    finally:
                        client.close()
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Docker restart of %s failed: %s", replica_id, exc)
                    return False
            return _restart

        nginx_writer = NginxRuleWriter(settings.NGINX_BLOCKLIST_PATH)
        mitigation_ctrl = DefaultMitigationController(
            audit_logger=DbAuditLogger(),
            rule_writer=nginx_writer,
        )
        health_checker = HttpHealthChecker(
            replica_urls=settings.replica_url_list,
            timeout_s=settings.HEALTH_TIMEOUT_S,
        )
        recovery_manager = DefaultRecoveryManager(
            failure_threshold=settings.FAILURE_THRESHOLD,
            restart_fn=_make_docker_restart_fn(),
            upstream_path=settings.NGINX_UPSTREAM_PATH,
        )

        # ------------------------------------------------------------------ #
        # DB session factory — one session per pipeline cycle.
        # ------------------------------------------------------------------ #
        from app.core.database import SessionLocal
        from app.orchestrator.pipeline import Pipeline
        from app.repositories.audit import AuditRepository
        from app.repositories.mitigations import MitigationRepository

        # Wire a persistent mitigation repo and audit repo into the controller.
        # We open a long-lived session for the controller (it manages its own
        # commit cadence via the repo.add calls).
        _mitigation_session = SessionLocal()
        mitigation_ctrl._repo = MitigationRepository(_mitigation_session)  # noqa: SLF001
        mitigation_ctrl._audit._repo = AuditRepository(_mitigation_session)  # noqa: SLF001

        from app.orchestrator.recovery_runner import RecoveryRunner

        recovery_runner = RecoveryRunner(
            health_checker=health_checker,
            recovery_manager=recovery_manager,
            session_factory=SessionLocal,
            bus=event_bus,
            upstream_path=settings.NGINX_UPSTREAM_PATH,
            nginx_writer=nginx_writer,
            replica_urls=settings.replica_url_list,
        )

        self._recovery_runner = recovery_runner
        self._recovery_task: asyncio.Task | None = None

        self._pipeline = Pipeline(
            log_source=log_source,
            window_aggregator=window_aggregator,
            feature_extractor=feature_extractor,
            baseline_store=baseline_store,
            detection_runner=detection_runner,
            mitigation_ctrl=mitigation_ctrl,
            health_checker=health_checker,
            recovery_manager=recovery_manager,
            session_factory=SessionLocal,
            bus=event_bus,
            protection_enabled=settings.PROTECTION_ENABLED,
            calm_windows=settings.CALM_WINDOWS_BEFORE_ROLLBACK,
            allowlist=settings.mitigation_allowlist_entries,
            min_window_requests=settings.MIN_WINDOW_REQUESTS,
            recovery_runner=recovery_runner,
        )

        self._running = True
        self._task = asyncio.create_task(self._loop(), name="pipeline-scheduler")
        self._recovery_task = asyncio.create_task(
            self._recovery_loop(), name="recovery-scheduler"
        )
        logger.info(
            "PipelineScheduler started (tick=%ds, window=%ds, log=%s).",
            TICK_SECONDS,
            settings.WINDOW_SECONDS,
            log_path,
        )

    async def stop(self) -> None:
        """Cancel the background loops and wait for them to exit."""
        self._running = False
        for task in (self._task, self._recovery_task):
            if task is not None and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        logger.info("PipelineScheduler stopped.")

    async def _loop(self) -> None:
        """Tick the pipeline every TICK_SECONDS; one bad cycle never kills the loop."""
        while self._running:
            try:
                await self._pipeline.run_cycle()
            except Exception:  # noqa: BLE001
                logger.exception("Pipeline cycle error")
            await asyncio.sleep(TICK_SECONDS)

    async def _recovery_loop(self) -> None:
        """Check health and run recovery every HEALTH_CHECK_INTERVAL_S; never dies."""
        while self._running:
            try:
                enabled = (
                    self._pipeline.protection_enabled
                    if self._pipeline is not None
                    else True
                )
                await self._recovery_runner.run(enabled)
            except Exception:  # noqa: BLE001
                logger.exception("Recovery loop error")
            await asyncio.sleep(self._settings.HEALTH_CHECK_INTERVAL_S)
