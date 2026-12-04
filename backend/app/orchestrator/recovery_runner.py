"""
Recovery runner — health check, restart/reroute, upstream sync, event persistence.

Owner: Member 3 (backend core).

Runs as an independent asyncio background task (scheduler._recovery_loop),
completely decoupled from the pipeline cycle so a slow/dead replica never
delays detection or mitigation.

Sequence at FAILURE_THRESHOLD (3) consecutive failures:
  1. Record UNHEALTHY event.
  2. Remove replica from routing (write upstream.conf with "down", nginx -t/reload).
  3. Restart the container (Docker SDK).
  4. Record RESTARTED or RESTART_FAILED; on failure retry every 10 s.
  5. After 2 consecutive healthy checks, restore routing (write upstream.conf
     without "down", nginx -t/reload — also re-resolves the new container IP),
     record RESTORED.

Guards:
  - Never remove the last remaining healthy replica (only restart it).
  - Protection disabled: check and report, no removal/restart/restore.
  - Upstream reload forced after a successful restart even when file content
    is unchanged, so Nginx re-resolves the new container IP.

Parallel checks: replicas are probed concurrently via asyncio.to_thread so
one dead replica (5 s connect timeout, here overridden to 1 s) never delays
checking the other.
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
# Seconds between restart retries when the first restart fails.
RESTART_RETRY_S = 10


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
        # Replicas currently removed from routing.
        self._removed: set[str] = set()
        # Replicas whose container was just restarted — force a DNS reload even
        # if the upstream file content is unchanged (new IP after restart).
        self._needs_dns_reload: set[str] = set()
        # Replicas currently being restarted (avoid double-restart).
        self._restarting: set[str] = set()

    # ------------------------------------------------------------------ #
    # Public entry point
    # ------------------------------------------------------------------ #

    async def run(self, protection_enabled: bool) -> None:
        """Run one health-check cycle with parallel probes."""
        try:
            snapshots: list[ReplicaHealth] = await asyncio.to_thread(
                self._check_all_parallel
            )
        except Exception:  # noqa: BLE001
            logger.exception("Health check failed")
            return

        for snap in snapshots:
            await self._handle_replica(snap, protection_enabled)

    # ------------------------------------------------------------------ #
    # Parallel health check
    # ------------------------------------------------------------------ #

    def _check_all_parallel(self) -> list[ReplicaHealth]:
        """Check all replicas in parallel using a thread pool."""
        import concurrent.futures  # noqa: PLC0415

        urls = list(self._checker._urls)  # noqa: SLF001
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(urls) or 1) as pool:
            futures = {pool.submit(self._probe_one, url, idx): url for idx, url in enumerate(urls)}
            results = []
            for f in concurrent.futures.as_completed(futures):
                results.append(f.result())
        # Sort by replica_id for determinism.
        results.sort(key=lambda r: r.replica_id)
        return results

    def _probe_one(self, url: str, idx: int) -> ReplicaHealth:
        """Probe one replica URL and return a ReplicaHealth."""
        import time  # noqa: PLC0415
        from urllib.parse import urlparse  # noqa: PLC0415

        import httpx  # noqa: PLC0415

        parsed = urlparse(url)
        rid = parsed.hostname or f"replica-{idx + 1}"
        health_path = getattr(self._checker, "_health_path", "/health")
        timeout = getattr(self._checker, "_timeout", 1.0)
        probe_url = f"{url.rstrip('/')}{health_path}"
        now = datetime.now(UTC)
        t0 = time.perf_counter()
        try:
            with httpx.Client(timeout=timeout) as c:
                resp = c.get(probe_url)
            latency_ms = round((time.perf_counter() - t0) * 1000, 2)
            healthy = 200 <= resp.status_code < 400
        except Exception:  # noqa: BLE001
            latency_ms = None
            healthy = False

        if healthy:
            self._checker._failures[rid] = 0  # noqa: SLF001
        else:
            self._checker._failures[rid] = self._checker._failures.get(rid, 0) + 1  # noqa: SLF001

        return ReplicaHealth(
            replica_id=rid,
            url=url,
            healthy=healthy,
            latency_ms=latency_ms,
            consecutive_failures=self._checker._failures[rid],  # noqa: SLF001
            last_checked=now,
        )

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
                    force_reload = rid in self._needs_dns_reload
                    self._needs_dns_reload.discard(rid)
                    event = RecoveryEvent(
                        replica_id=rid,
                        action=RecoveryAction.RESTORE_ROUTING,
                        success=True,
                        timestamp=datetime.now(UTC),
                        details={"message": f"Replica {rid!r} restored after {streak} healthy checks."},
                    )
                    await self._emit(event)
                    self._sync_upstream_safe(force_reload=force_reload)
        else:
            self._healthy_streak[rid] = 0
            count = self._failures.get(rid, 0) + 1
            self._failures[rid] = count

            # Always record UNHEALTHY at threshold.
            if count == self._manager._failure_threshold and rid not in self._removed:  # noqa: SLF001
                if not protection_enabled:
                    logger.info(
                        "Replica %s unhealthy (%d failures) but protection disabled.",
                        rid, count,
                    )
                    return

                # Guard: never remove the last healthy replica.
                healthy_replicas = set(self._replica_port) - self._removed - {rid}
                if not healthy_replicas:
                    logger.warning("Would remove last healthy replica %s — restart only.", rid)
                    # Still try to restart, but do not remove from routing.
                    asyncio.create_task(self._restart_task(rid, count, remove=False))
                    return

                # Emit UNHEALTHY.
                await self._emit(RecoveryEvent(
                    replica_id=rid,
                    action=RecoveryAction.RESTART,  # RecoveryAction has no UNHEALTHY; use sentinel
                    success=False,
                    timestamp=datetime.now(UTC),
                    details={"event": "UNHEALTHY", "consecutive_failures": count},
                ))

                # Remove from routing first.
                self._removed.add(rid)
                await self._emit(RecoveryEvent(
                    replica_id=rid,
                    action=RecoveryAction.REMOVE_FROM_ROUTING,
                    success=True,
                    timestamp=datetime.now(UTC),
                    details={"consecutive_failures": count},
                ))
                self._sync_upstream_safe()

                # Restart in a separate task so we don't block the check loop.
                if rid not in self._restarting:
                    asyncio.create_task(self._restart_task(rid, count, remove=True))

    async def _restart_task(self, rid: str, count: int, remove: bool) -> None:
        """Try to restart; on failure retry every RESTART_RETRY_S."""
        self._restarting.add(rid)
        try:
            while rid in self._removed or not remove:
                restarted = False
                try:
                    restarted = bool(self._manager._restart_fn(rid))  # noqa: SLF001
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Restart of %s failed: %s", rid, exc)

                if restarted:
                    self._needs_dns_reload.add(rid)
                    await self._emit(RecoveryEvent(
                        replica_id=rid,
                        action=RecoveryAction.RESTART,
                        success=True,
                        timestamp=datetime.now(UTC),
                        details={"consecutive_failures": count},
                    ))
                    return
                else:
                    await self._emit(RecoveryEvent(
                        replica_id=rid,
                        action=RecoveryAction.RESTART,
                        success=False,
                        timestamp=datetime.now(UTC),
                        details={"event": "RESTART_FAILED", "consecutive_failures": count},
                    ))
                    await asyncio.sleep(RESTART_RETRY_S)
        finally:
            self._restarting.discard(rid)

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #

    async def _emit(self, event: RecoveryEvent) -> None:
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

    def _sync_upstream_safe(self, force_reload: bool = False) -> None:
        """Write a valid upstream block and reload Nginx safely."""
        all_replicas = sorted(self._replica_port)
        lines = ["# Auto-generated upstream routing by CLOUDSHIELD\n", "upstream app {\n"]
        for replica_id in all_replicas:
            port = self._replica_port[replica_id]
            suffix = " down" if replica_id in self._removed else ""
            lines.append(f"    server {replica_id}:{port} max_fails=2 fail_timeout=5s{suffix};\n")
        lines.append("}\n")
        content = "".join(lines)
        try:
            self._writer._write_if_changed(self._upstream_path, content)  # noqa: SLF001
            if force_reload:
                # Force a reload even if content is unchanged (new container IP).
                self._writer._dirty = True  # noqa: SLF001
            self._writer.reload()
        except Exception:  # noqa: BLE001
            logger.exception("Failed to sync upstream conf")

    def reset(self) -> None:
        """Clear in-memory recovery state (called by demo/reset)."""
        self._failures.clear()
        self._healthy_streak.clear()
        self._removed.clear()
        self._needs_dns_reload.clear()
        self._restarting.clear()

    def current_status(self) -> list[dict]:
        """Return a status dict for each known replica (for the API)."""
        result = []
        for rid in sorted(self._replica_port):
            if rid in self._removed:
                status = "REMOVED"
            elif rid in self._restarting:
                status = "RESTARTING"
            elif self._failures.get(rid, 0) >= getattr(self._manager, "_failure_threshold", 3):
                status = "UNHEALTHY"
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
