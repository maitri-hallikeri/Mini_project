"""
Recovery runner — health check, restart, DNS-reload-on-restore, event persistence.

Owner: Member 3 (backend core).

Recovery sequence at FAILURE_THRESHOLD (3) consecutive failures:
  1. Record UNHEALTHY.
  2. Attempt restart (Docker SDK).
     - Success → record RESTARTED; await 2 consecutive healthy checks.
     - Failure → record RESTART_FAILED; retry every 10 s.
  3. After 2 consecutive healthy checks following a restart, force ONE safe
     Nginx reload (nginx -t then reload) so Nginx re-resolves the new
     container IP, then record RESTORED.

Key design decisions:
  - upstream.conf is NEVER written with "down" — a stopped container
    causes nginx -t to fail because Docker DNS drops it, breaking any
    reload.  Passive failover (max_fails/fail_timeout/proxy_next_upstream)
    already handles dead replicas without touching upstream.conf.
  - The force-reload on RESTORE uses _dirty=True so the writer's safety
    checks (nginx -t, restore on failure) still apply.
  - Never restart or stop monitoring the last remaining healthy replica.
  - Protection disabled: check and report status only.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from app.schemas.recovery import RecoveryAction, RecoveryEvent, ReplicaHealth

logger = logging.getLogger(__name__)

HEALTHY_TO_RESTORE = 2
RESTART_RETRY_S = 10


class RecoveryRunner:
    """Runs the health-check / restart / DNS-re-resolve cycle."""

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
        # Consecutive-healthy streak for replicas that are restarting.
        self._healthy_streak: dict[str, int] = {}
        # Replicas currently being restarted (manager fired restart_fn).
        self._restarting: set[str] = set()
        # Time of the most recent completed health probe per replica (UTC aware).
        self._last_check_times: dict[str, datetime] = {}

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
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(len(urls), 1)) as pool:
            futures = {pool.submit(self._probe_one, url, idx): url for idx, url in enumerate(urls)}
            results = [f.result() for f in concurrent.futures.as_completed(futures)]
        results.sort(key=lambda r: r.replica_id)
        return results

    def _probe_one(self, url: str, idx: int) -> ReplicaHealth:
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
        self._last_check_times[rid] = snap.last_checked  # always stamp, every probe

        if snap.healthy:
            self._failures[rid] = 0
            if rid in self._restarting:
                streak = self._healthy_streak.get(rid, 0) + 1
                self._healthy_streak[rid] = streak
                if streak >= HEALTHY_TO_RESTORE and protection_enabled:
                    self._restarting.discard(rid)
                    self._healthy_streak[rid] = 0
                    # Force a Nginx reload so it re-resolves the new container IP.
                    self._force_dns_reload()
                    event = RecoveryEvent(
                        replica_id=rid,
                        action=RecoveryAction.RESTORE_ROUTING,
                        success=True,
                        timestamp=datetime.now(UTC),
                        details={"message": f"Replica {rid!r} restored after {streak} healthy checks."},
                    )
                    await self._emit(event)
        else:
            self._healthy_streak[rid] = 0
            count = self._failures.get(rid, 0) + 1
            self._failures[rid] = count

            threshold = self._manager._failure_threshold  # noqa: SLF001
            if count == threshold and rid not in self._restarting:
                if not protection_enabled:
                    logger.info(
                        "Replica %s unhealthy (%d failures) but protection disabled.",
                        rid, count,
                    )
                    return

                # Guard: never disturb the last healthy replica.
                healthy_replicas = set(self._replica_port) - self._restarting - {rid}
                if not healthy_replicas:
                    logger.warning(
                        "Would restart last healthy replica %s — skipping.", rid
                    )
                    return

                # Record UNHEALTHY.
                await self._emit(RecoveryEvent(
                    replica_id=rid,
                    action=RecoveryAction.RESTART,
                    success=False,
                    timestamp=datetime.now(UTC),
                    details={"event": "UNHEALTHY", "consecutive_failures": count},
                ))

                # Mark as restarting and attempt restart in background.
                self._restarting.add(rid)
                asyncio.create_task(self._restart_task(rid, count))

    async def _restart_task(self, rid: str, count: int) -> None:
        """Try to restart; on failure retry every RESTART_RETRY_S."""
        while rid in self._restarting:
            restarted = False
            try:
                restarted = bool(self._manager._restart_fn(rid))  # noqa: SLF001
            except Exception as exc:  # noqa: BLE001
                logger.warning("Restart of %s failed: %s", rid, exc)

            if restarted:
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

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #

    def _force_dns_reload(self) -> None:
        """Force a Nginx reload to re-resolve container IPs after a restart."""
        try:
            self._writer._dirty = True  # noqa: SLF001
            self._writer.reload()
        except Exception:  # noqa: BLE001
            logger.exception("DNS-re-resolve reload failed")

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
        """Write a valid upstream block WITHOUT 'down' — only used by reset."""
        all_replicas = sorted(self._replica_port)
        lines = ["# Auto-generated upstream routing by CLOUDSHIELD\n", "upstream app {\n"]
        for replica_id in all_replicas:
            port = self._replica_port[replica_id]
            lines.append(f"    server {replica_id}:{port} max_fails=2 fail_timeout=5s;\n")
        lines.append("}\n")
        content = "".join(lines)
        try:
            self._writer._write_if_changed(self._upstream_path, content)  # noqa: SLF001
            if force_reload:
                self._writer._dirty = True  # noqa: SLF001
            self._writer.reload()
        except Exception:  # noqa: BLE001
            logger.exception("Failed to sync upstream conf")

    def reset(self) -> None:
        """Clear in-memory recovery state (called by demo/reset)."""
        self._failures.clear()
        self._healthy_streak.clear()
        self._restarting.clear()
        self._last_check_times.clear()

    def current_status(self) -> list[dict]:
        """Return a status dict for each known replica (for the API)."""
        result = []
        for rid in sorted(self._replica_port):
            if rid in self._restarting:
                status = "RESTARTING"
            elif self._failures.get(rid, 0) >= self._manager._failure_threshold:  # noqa: SLF001
                status = "UNHEALTHY"
            elif self._failures.get(rid, 0) > 0:
                status = "UNHEALTHY"
            else:
                status = "HEALTHY"
            result.append({
                "replica_id": rid,
                "status": status,
                "consecutive_failures": self._failures.get(rid, 0),
                "last_check": self._last_check_times.get(rid),
            })
        return result
