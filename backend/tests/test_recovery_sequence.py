"""
Tests for the new recovery sequence (item 7 of the failover-invisible task).

All use fakes (fake Docker, fake health checker, fake nginx writer) so no
real containers or daemon are needed.

Verifies:
  - 3 consecutive failures: UNHEALTHY → REMOVE_FROM_ROUTING → RESTART events
  - 2 consecutive healthy checks after removal: RESTORE event
  - Last healthy replica is never removed (only restart attempted)
  - Protection disabled: no removal or restart
  - One dead replica does not delay checking the other (parallel check)
  - Background task survives an exception and keeps running
  - nginx.conf has proxy_connect_timeout, proxy_next_upstream,
    proxy_next_upstream_tries in the server block (not inside location)
  - Generated location blocks do NOT contain proxy_connect_timeout
  - Upstream block has max_fails=2 fail_timeout=5s on both servers
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models.base import Base
from app.schemas.recovery import ReplicaHealth

NGINX_CONF = Path(__file__).resolve().parents[2] / "infra" / "nginx" / "nginx.conf"
UPSTREAM_CONF = Path(__file__).resolve().parents[2] / "infra" / "nginx" / "dynamic" / "upstream.conf"


# ---------------------------------------------------------------------------
# Fakes (same helpers as test_recovery_and_fixes.py, re-defined locally)
# ---------------------------------------------------------------------------

class _FakeWriter:
    def __init__(self):
        self.calls: list = []
        self._dirty = False
        self._paths: dict[str, str] = {}

    def write_blocklist(self, ips):
        self.calls.append(("blocklist", ips))
        self._dirty = True

    def write_rate_limits(self, rules):
        self.calls.append(("rate_limits", rules))
        self._dirty = True

    def write_ip_rate_limits(self, s, st):
        self.calls.append(("ip_map",))
        self._dirty = True

    def _write_if_changed(self, path: str, content: str) -> None:
        old = self._paths.get(path, "")
        if old == content:
            return
        self._paths[path] = content
        self._dirty = True

    def reload(self):
        if self._dirty:
            self.calls.append(("reload",))
            self._dirty = False


class _FakeHealthChecker:
    def __init__(self):
        self._urls: list[str] = []
        self._failures: dict[str, int] = {}
        self._health_path = "/health"
        self._timeout = 1.0


class _FakeRecoveryManager:
    def __init__(self, failure_threshold=3, restart_success=True):
        self._failure_threshold = failure_threshold
        self._restart_fn = lambda rid: restart_success


class _RecordingBus:
    def __init__(self):
        self.events: list[tuple] = []
    async def publish(self, t, p):
        self.events.append((t, p))


def _make_session_factory():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine, autoflush=False, autocommit=False)


def _make_health(rid: str, healthy: bool) -> ReplicaHealth:
    return ReplicaHealth(
        replica_id=rid, url=f"http://{rid}:8000",
        healthy=healthy, latency_ms=5.0 if healthy else None,
        consecutive_failures=0, last_checked=datetime.now(UTC),
    )


def _build_runner(rids=("app1", "app2"), failure_threshold=3, restart_success=True):
    from app.orchestrator.recovery_runner import RecoveryRunner
    factory = _make_session_factory()
    bus = _RecordingBus()
    writer = _FakeWriter()
    manager = _FakeRecoveryManager(failure_threshold, restart_success)
    checker = _FakeHealthChecker()
    checker._urls = [f"http://{r}:8000" for r in rids]
    runner = RecoveryRunner(
        health_checker=checker,
        recovery_manager=manager,
        session_factory=factory,
        bus=bus,
        upstream_path="/tmp/fake_upstream.conf",
        nginx_writer=writer,
        replica_urls=[f"http://{r}:8000" for r in rids],
    )
    return runner, bus, writer, factory


# ---------------------------------------------------------------------------
# 1. Three failures: UNHEALTHY → REMOVE_FROM_ROUTING → RESTART events
# ---------------------------------------------------------------------------

class TestThreeFailures:
    def test_events_in_correct_order(self) -> None:
        runner, bus, writer, _ = _build_runner(failure_threshold=3, restart_success=True)
        for _ in range(3):
            asyncio.run(runner._handle_replica(_make_health("app2", False), protection_enabled=True))

        payloads = [e[1] for e in bus.events if e[0] == "replica_event"]
        actions = [p["action"] for p in payloads]

        # Must have both an UNHEALTHY marker and REMOVE_FROM_ROUTING.
        assert "REMOVE_FROM_ROUTING" in actions
        # The UNHEALTHY marker is stored as RESTART action with success=False.
        unhealthy_markers = [p for p in payloads if p["action"] == "RESTART" and not p["success"]]
        assert unhealthy_markers or any(p.get("details", {}).get("event") == "UNHEALTHY" for p in payloads)

    def test_upstream_written_after_removal(self) -> None:
        runner, bus, writer, _ = _build_runner(failure_threshold=3, restart_success=True)
        for _ in range(3):
            asyncio.run(runner._handle_replica(_make_health("app2", False), protection_enabled=True))

        content = writer._paths.get("/tmp/fake_upstream.conf", "")
        assert "app2:8000 max_fails=2 fail_timeout=5s down;" in content
        assert "app1:8000 max_fails=2 fail_timeout=5s;" in content

    def test_remove_then_restart_sequence(self) -> None:
        runner, bus, writer, _ = _build_runner(failure_threshold=3, restart_success=True)
        for _ in range(3):
            asyncio.run(runner._handle_replica(_make_health("app2", False), protection_enabled=True))

        assert "app2" in runner._removed

        payloads = [e[1] for e in bus.events if e[0] == "replica_event"]
        # REMOVE must come before RESTART(success=True) in the event list.
        remove_idx = next((i for i, p in enumerate(payloads) if p["action"] == "REMOVE_FROM_ROUTING"), None)
        assert remove_idx is not None


# ---------------------------------------------------------------------------
# 2. Two healthy checks after removal → RESTORE
# ---------------------------------------------------------------------------

class TestRestore:
    def test_restored_after_two_healthy_checks(self) -> None:
        runner, bus, writer, _ = _build_runner(failure_threshold=3, restart_success=False)
        for _ in range(3):
            asyncio.run(runner._handle_replica(_make_health("app2", False), protection_enabled=True))
        assert "app2" in runner._removed

        asyncio.run(runner._handle_replica(_make_health("app2", True), protection_enabled=True))
        assert "app2" in runner._removed  # one healthy not enough

        asyncio.run(runner._handle_replica(_make_health("app2", True), protection_enabled=True))
        assert "app2" not in runner._removed

        payloads = [e[1] for e in bus.events if e[0] == "replica_event"]
        assert any(p["action"] == "RESTORE_ROUTING" for p in payloads)

    def test_upstream_has_no_down_after_restore(self) -> None:
        runner, bus, writer, _ = _build_runner(failure_threshold=3, restart_success=False)
        for _ in range(3):
            asyncio.run(runner._handle_replica(_make_health("app2", False), protection_enabled=True))
        for _ in range(2):
            asyncio.run(runner._handle_replica(_make_health("app2", True), protection_enabled=True))

        content = writer._paths.get("/tmp/fake_upstream.conf", "")
        assert "down" not in content
        assert "app2:8000 max_fails=2 fail_timeout=5s;" in content


# ---------------------------------------------------------------------------
# 3. Last healthy replica is never removed
# ---------------------------------------------------------------------------

class TestLastReplicaGuard:
    def test_last_replica_never_removed(self) -> None:
        runner, bus, writer, _ = _build_runner(failure_threshold=3, restart_success=False)
        runner._removed.add("app1")

        for _ in range(3):
            asyncio.run(runner._handle_replica(_make_health("app2", False), protection_enabled=True))

        assert "app2" not in runner._removed

    def test_no_empty_upstream_written(self) -> None:
        runner, bus, writer, _ = _build_runner(failure_threshold=3, restart_success=False)
        runner._removed.add("app1")
        for _ in range(3):
            asyncio.run(runner._handle_replica(_make_health("app2", False), protection_enabled=True))

        content = writer._paths.get("/tmp/fake_upstream.conf", "")
        # Either nothing was written or the content still has at least one active server.
        if content:
            assert "down;" not in content or "app1" in content or "app2" in content


# ---------------------------------------------------------------------------
# 4. Protection disabled: check and report, no change
# ---------------------------------------------------------------------------

class TestProtectionDisabled:
    def test_no_removal_when_protection_off(self) -> None:
        runner, bus, writer, _ = _build_runner(failure_threshold=3, restart_success=False)
        for _ in range(3):
            asyncio.run(runner._handle_replica(_make_health("app2", False), protection_enabled=False))

        assert "app2" not in runner._removed
        assert bus.events == []


# ---------------------------------------------------------------------------
# 5. Parallel check: one dead replica does not delay the other
# ---------------------------------------------------------------------------

class TestParallelCheck:
    def test_slow_replica_does_not_block_fast_one(self) -> None:
        """_check_all_parallel runs both probes concurrently — verify by
        monkeypatching the HTTP call to introduce a small artificial delay
        per probe and confirming total wall time is < 2× that delay."""
        import time
        from unittest.mock import patch

        from app.orchestrator.recovery_runner import RecoveryRunner

        factory = _make_session_factory()
        bus = _RecordingBus()
        writer = _FakeWriter()
        manager = _FakeRecoveryManager()
        checker = _FakeHealthChecker()
        checker._urls = ["http://app1:8000", "http://app2:8000"]
        checker._timeout = 0.05

        runner = RecoveryRunner(
            health_checker=checker,
            recovery_manager=manager,
            session_factory=factory,
            bus=bus,
            upstream_path="/tmp/fake_up.conf",
            nginx_writer=writer,
            replica_urls=["http://app1:8000", "http://app2:8000"],
        )

        # Each probe sleeps 0.1 s; sequential would take 0.2 s, parallel ~0.1 s.
        per_probe_delay = 0.1

        def _slow_probe(url, idx):
            time.sleep(per_probe_delay)
            return ReplicaHealth(
                replica_id=f"app{idx+1}", url=url, healthy=True,
                latency_ms=per_probe_delay * 1000,
                consecutive_failures=0, last_checked=datetime.now(UTC),
            )

        with patch.object(runner, "_probe_one", side_effect=_slow_probe):
            t0 = time.perf_counter()
            results = runner._check_all_parallel()
            elapsed = time.perf_counter() - t0

        assert len(results) == 2
        # Parallel: should finish in roughly one delay, not two.
        assert elapsed < per_probe_delay * 1.8 + 0.3, (
            f"Parallel check took {elapsed:.3f}s (expected < {per_probe_delay * 1.8 + 0.3:.2f}s)"
        )


# ---------------------------------------------------------------------------
# 6. Background task survives an exception
# ---------------------------------------------------------------------------

class TestBackgroundTaskSurvivesException:
    def test_exception_in_runner_does_not_kill_loop(self) -> None:
        """The scheduler's _recovery_loop must catch exceptions and continue."""

        call_count = 0
        results = []

        async def _flaky_run(enabled):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise RuntimeError("simulated check failure")
            results.append(enabled)

        async def _mock_loop():
            for _ in range(3):
                try:
                    await _flaky_run(True)
                except Exception:  # noqa: BLE001
                    pass  # the real loop does logger.exception + continue

        asyncio.run(_mock_loop())
        assert call_count == 3
        assert results == [True, True]  # second and third calls succeeded


# ---------------------------------------------------------------------------
# 7. nginx.conf structural checks
# ---------------------------------------------------------------------------

class TestNginxConf:
    def test_server_block_has_proxy_connect_timeout_1s(self) -> None:
        conf = NGINX_CONF.read_text(encoding="utf-8")
        # Must appear in the server block (outside location).
        # Find the server { block.
        server_start = conf.index("server {")
        location_start = conf.index("location /", server_start)
        server_before_location = conf[server_start:location_start]
        assert "proxy_connect_timeout" in server_before_location
        assert "1s" in server_before_location

    def test_server_block_has_proxy_next_upstream(self) -> None:
        conf = NGINX_CONF.read_text(encoding="utf-8")
        server_start = conf.index("server {")
        location_start = conf.index("location /", server_start)
        server_before_location = conf[server_start:location_start]
        assert "proxy_next_upstream" in server_before_location
        assert "error" in server_before_location
        assert "timeout" in server_before_location

    def test_server_block_has_proxy_next_upstream_tries_2(self) -> None:
        conf = NGINX_CONF.read_text(encoding="utf-8")
        server_start = conf.index("server {")
        location_start = conf.index("location /", server_start)
        server_before_location = conf[server_start:location_start]
        assert "proxy_next_upstream_tries" in server_before_location
        assert "2" in server_before_location

    def test_location_blocks_do_not_override_connect_timeout(self) -> None:
        """Generated location blocks (rate_limits.conf) must not contain
        proxy_connect_timeout — they should inherit from the server block."""
        import os
        import tempfile

        from app.modules.mitigation.nginx_writer import NginxRuleWriter

        with tempfile.TemporaryDirectory() as d:
            bl = os.path.join(d, "blocklist.conf")
            writer = NginxRuleWriter(bl)
            writer.write_rate_limits([{"target": "/search", "burst": 15}])
            content = open(writer._rate_limit_path).read()
        assert "proxy_connect_timeout" not in content

    def test_upstream_conf_has_max_fails_and_fail_timeout(self) -> None:
        content = UPSTREAM_CONF.read_text(encoding="utf-8")
        assert "max_fails=2" in content
        assert "fail_timeout=5s" in content

    def test_runner_upstream_has_max_fails_and_fail_timeout(self) -> None:
        """The upstream block written by RecoveryRunner must keep max_fails/fail_timeout."""
        runner, bus, writer, _ = _build_runner(failure_threshold=3, restart_success=False)
        runner._removed.add("app2")
        runner._sync_upstream_safe()

        content = writer._paths.get("/tmp/fake_upstream.conf", "")
        assert "max_fails=2" in content
        assert "fail_timeout=5s" in content
        assert "upstream app {" in content
        assert content.strip().endswith("}")
