"""
Recovery runner — health check, restart/reroute, upstream sync, event persistence.

Owner: Member 3 (backend core).

Runs every 2nd pipeline cycle (every HEALTH_CHECK_CYCLE_TICKS ticks) to
avoid blocking the main cycle with blocking HTTP calls.

Design:
  - check_all() runs in asyncio.to_thread so the event loop is never blocked.
  - 3 consecutive failures trigger RESTART (or REMOVE_FROM_ROUTING if restart
    fails), tracked in _failures: dict[replica_id, int].
  - A removed replica is restored after 2 consecutive healthy checks.
  - The last healthy replica is NEVER removed from the upstream.
  - When protection_enabled is False, health status is still tracked and
    exposed, but no removal, restart or restore is performed.
  - _sync_upstream reuses the nginx_writer's safe reload path (nginx -t,
    reload, restore on failure, skip if unchanged).  The file is a valid
    complete upstream block with server <id>:8000 down; for removed replicas.
  - Every RecoveryEvent is persisted via ReplicaEventRepository.
  - A replica_event message is published on the event bus after each event.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from app.schemas.recovery import RecoveryAction, RecoveryEvent, ReplicaHealth

logger = logging.getLogger(__name__)

# Consecutive healthy checks before a removed replica is restored.
HEALTHY_TO_RESTORE = 2


class RecoveryRunner:
    """Runs the health-check / restart / reroute cycle."""

    def __init__(
        self,
        health_checker: Any,
        recovery_manager: Any,
        session_factory: Callable,
        bus: Any,
        upstream_path: str,
        nginx_writer: Any,
        replica_urls: list[str],
    ) -> None:
        self._checker = health_checker
        self._manager = recovery_manager
        self._session_factory = session_factory
        self._bus = bus
        self._upstream_path = upstream_path
        self._writer = nginx_writer
        # replica_id -> port mapping (all use 8000 internally)
        self._replica_port: dict[str, int] = {}
        for url in replica_urls:
            from urllib.parse import urlparse  # noqa: PLC0415
            parsed = urlparse(url)
            if parsed.hostname:
                self._replica_port[parsed.hostname] = parsed.port or 8000

        # Consecutive-failure counters (reset to 0 on healthy).
        self._failures: dict[str, int] = {}
        # Consecutive-healthy counters for removed replicas (reset on unhealthy).
        self._healthy_streak: dict[str, int] = {}
        # Set of replica_ids currently removed from routing.
        self._removed: set[str] = set()

    # ------------------------------------------------------------------ #
    # Public entry point
    # ------------------------------------------------------------------ #

    async def run(self, protection_enabled: bool) -> None:
        """Run one health-check cycle (called by the pipeline every Nth tick)."""
        try:
            snapshots: list[ReplicaHealth] = await asyncio.to_thread(
                self._checker.check_all
            )
        except Exception:  # noqa: BLE001
            logger.exception("Health check failed")
            return

        for snap in snapshots:
            await self._handle_replica(snap, protection_enabled)

    # ------------------------------------------------------------------ #
    # Per-replica logic
    # ------------------------------------------------------------------ #

    async def _handle_replica(self, snap: ReplicaHealth, protection_enabled: bool) -> None:
        rid = snap.replica_id

        if snap.healthy:
            self._failures[rid] = 0
            if rid in self._removed:
                streak = self._healthy_streak.get(rid, 0) + 1
                self._healthy_streak[rid] = streak
                if streak >= HEALTHY_TO_RESTORE and protection_enabled:
                    self._removed.discard(rid)
                    self._healthy_streak[rid] = 0
                    event = RecoveryEvent(
                        replica_id=rid,
                        action=RecoveryAction.RESTORE_ROUTING,
                        success=True,
                        timestamp=datetime.now(UTC),
                        details={"message": f"Replica {rid!r} restored after {streak} healthy checks."},
                    )
                    await self._emit(event)
                    self._sync_upstream_safe()
        else:
            self._healthy_streak[rid] = 0
            count = self._failures.get(rid, 0) + 1
            self._failures[rid] = count

            if count >= self._manager._failure_threshold and rid not in self._removed:  # noqa: SLF001
                if not protection_enabled:
                    logger.info(
                        "Replica %s unhealthy (%d failures) but protection disabled — no action.",
                        rid, count,
                    )
                    return

                # Guard: never remove the last healthy replica.
                healthy_replicas = set(self._replica_port) - self._removed - {rid}
                if not healthy_replicas:
                    logger.warning("Would remove last healthy replica %s — skipping.", rid)
                    return

                # Try restart first.
                restarted = False
                try:
                    restarted = bool(self._manager._restart_fn(rid))  # noqa: SLF001
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Restart of %s failed: %s", rid, exc)

                if restarted:
                    self._failures[rid] = 0
                    event = RecoveryEvent(
                        replica_id=rid,
                        action=RecoveryAction.RESTART,
                        success=True,
                        timestamp=datetime.now(UTC),
                        details={"consecutive_failures": count},
                    )
                    await self._emit(event)
                else:
                    # Restart failed — remove from routing.
                    self._removed.add(rid)
                    event = RecoveryEvent(
                        replica_id=rid,
                        action=RecoveryAction.REMOVE_FROM_ROUTING,
                        success=True,
                        timestamp=datetime.now(UTC),
                        details={"reason": "Restart failed; removed from routing.", "consecutive_failures": count},
                    )
                    await self._emit(event)
                    self._sync_upstream_safe()

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #

    async def _emit(self, event: RecoveryEvent) -> None:
        """Persist the event and publish it on the event bus."""
        try:
            with self._session_factory() as session:
                from app.repositories.replica_events import ReplicaEventRepository  # noqa: PLC0415
                ReplicaEventRepository(session).add(event)
        except Exception:  # noqa: BLE001
            logger.exception("Failed to persist ReplicaEvent for %s", event.replica_id)
        try:
            await self._bus.publish("replica_event", event.model_dump(mode="json"))
        except Exception:  # noqa: BLE001
            logger.exception("Failed to publish replica_event")

    def _sync_upstream_safe(self) -> None:
        """Write a valid upstream block and reload Nginx safely."""
        all_replicas = sorted(self._replica_port)
        lines = ["# Auto-generated upstream routing by CLOUDSHIELD\n", "upstream app {\n"]
        for rid in all_replicas:
            port = self._replica_port[rid]
            suffix = " down" if rid in self._removed else ""
            lines.append(f"    server {rid}:{port} max_fails=2 fail_timeout=5s{suffix};\n")
        lines.append("}\n")
        content = "".join(lines)
        try:
            self._writer._write_if_changed(self._upstream_path, content)  # noqa: SLF001
            self._writer.reload()
        except Exception:  # noqa: BLE001
            logger.exception("Failed to sync upstream conf")

    def current_status(self) -> list[dict]:
        """Return a status dict for each known replica (for the API)."""
        result = []
        for rid in sorted(self._replica_port):
            if rid in self._removed:
                status = "REMOVED"
            elif self._failures.get(rid, 0) > 0:
                status = "UNHEALTHY"
            else:
                status = "HEALTHY"
            result.append({
                "replica_id": rid,
                "status": status,
                "consecutive_failures": self._failures.get(rid, 0),
            })
        return result
