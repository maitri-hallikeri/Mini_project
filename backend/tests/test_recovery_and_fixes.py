"""
Tests covering items 1-10 of the recovery task:
  1. log_source OSError is caught, offset preserved, returns []
  2. INCREASE_MONITORING at most one active; second MEDIUM refreshes expiry
  3. POST /demo/reset?clear_history=true deletes rows from 4 tables
  4-6/9. RecoveryRunner: 3 failures→remove+event; healthy×2→restore; last
     replica never removed; protection off→no removal; nginx-t/reload reused;
     valid upstream written; replica_event published
  7. ReplicaEventRepository: add + list
  8. /replicas returns real rows; /replicas/events returns real rows
  10. All above use fakes (fake docker, fake checker, fake nginx reload)
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models.base import Base
from app.schemas.recovery import RecoveryAction, RecoveryEvent, ReplicaHealth

WINDOW_START = datetime(2026, 1, 23, 10, 0, 0, tzinfo=UTC)
WINDOW_END = WINDOW_START + timedelta(seconds=10)


# ---------------------------------------------------------------------------
# Shared fakes
# ---------------------------------------------------------------------------


class _FakeWriter:
    def __init__(self):
        self.calls: list[tuple] = []
        self._dirty = False
        self._paths: dict[str, str] = {}

    def write_blocklist(self, ips):
        self.calls.append(("blocklist", list(ips)))
        self._dirty = True

    def write_rate_limits(self, rules):
        self.calls.append(("rate_limits", list(rules)))
        self._dirty = True

    def write_ip_rate_limits(self, soft, strict):
        self.calls.append(("ip_map", list(soft), list(strict)))
        self._dirty = True

    def _write_if_changed(self, path: str, content: str) -> None:
        """Simulate the writer's change-detect method used by _sync_upstream_safe."""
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
    def __init__(self, results: list[ReplicaHealth]):
        self._results = results
        self.call_count = 0

    def check_all(self) -> list[ReplicaHealth]:
        self.call_count += 1
        return self._results


class _FakeRecoveryManager:
    def __init__(self, failure_threshold: int = 3, restart_success: bool = True):
        self._failure_threshold = failure_threshold
        self._restart_fn = lambda rid: restart_success
        self.events: list[RecoveryEvent] = []


def _make_health(replica_id: str, healthy: bool, failures: int = 0) -> ReplicaHealth:
    return ReplicaHealth(
        replica_id=replica_id,
        url=f"http://{replica_id}:8000",
        healthy=healthy,
        latency_ms=5.0 if healthy else None,
        consecutive_failures=failures,
        last_checked=datetime.now(UTC),
    )


def _make_session_factory():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine, autoflush=False, autocommit=False)


class _RecordingBus:
    def __init__(self):
        self.events: list[tuple[str, dict]] = []

    async def publish(self, event_type: str, payload: object) -> None:
        self.events.append((event_type, payload))


# ---------------------------------------------------------------------------
# 1. log_source: OSError caught, offset preserved
# ---------------------------------------------------------------------------


class TestLogSourceOSError:
    def test_oserror_on_read_returns_empty(self, tmp_path: Path) -> None:
        from app.modules.traffic_analysis.log_source import NginxLogSource

        log = tmp_path / "access.log"
        log.write_text("", encoding="utf-8")

        source = NginxLogSource(str(log))
        source.read_new_records()  # first call: seek to end, returns []

        # Append a line so there's data to read.
        log.write_text(
            '1.2.3.4 - - [23/Jan/2026:10:00:00 +0000] "GET / HTTP/1.1" 200 100 "-" "-" 0.001 -\n',
            encoding="utf-8",
        )

        # Monkey-patch the internal file to raise OSError on read.

        class _BadFile:
            def seek(self, *a, **kw):
                pass

            def read(self, *a, **kw):
                raise OSError(61, "Connection refused")

            def tell(self):
                return 0

        source._file = _BadFile()  # noqa: SLF001
        saved_pos = source._position  # noqa: SLF001

        result = source.read_new_records()

        assert result == []
        # Offset must be unchanged so the next read retries from the same point.
        assert source._position == saved_pos  # noqa: SLF001

    def test_file_not_found_returns_empty(self, tmp_path: Path) -> None:
        from app.modules.traffic_analysis.log_source import NginxLogSource

        source = NginxLogSource(str(tmp_path / "nonexistent.log"))
        assert source.read_new_records() == []


# ---------------------------------------------------------------------------
# 2. INCREASE_MONITORING: at most one active; second MEDIUM refreshes expiry
# ---------------------------------------------------------------------------


class TestIncreaseMonitoring:
    def _make_assessment(self, level, ips=None, score=50.0):
        from app.schemas.detection import RiskAssessment, Scenario

        return RiskAssessment(
            window_start=WINDOW_START,
            window_end=WINDOW_END,
            score=score,
            level=level,
            scenario=Scenario.NONE,
            offending_ips=ips or [],
            offending_endpoints=[],
            detectors_used=["test"],
        )

    def test_second_medium_refreshes_not_creates(self, tmp_path) -> None:
        from app.modules.mitigation.controller import DefaultMitigationController
        from app.schemas.detection import RiskLevel
        from app.schemas.mitigation import ActionType

        ctrl = DefaultMitigationController(rule_writer=_FakeWriter())
        a = self._make_assessment(RiskLevel.MEDIUM, score=45.0)

        actions1 = ctrl.decide(a)
        ctrl.apply(actions1)
        mon1 = next(x for x in ctrl._actions.values() if x.action_type == ActionType.INCREASE_MONITORING)  # noqa: SLF001
        old_expires = mon1.expires_at
        old_id = mon1.id

        # Second MEDIUM: should NOT create a new INCREASE_MONITORING row.
        actions2 = ctrl.decide(a)
        new_mon_actions = [x for x in actions2 if x.action_type == ActionType.INCREASE_MONITORING]
        assert new_mon_actions == [], "second MEDIUM must not append a new INCREASE_MONITORING"

        # Existing monitoring action should have a refreshed expiry.
        mon_after = ctrl._actions[old_id]  # noqa: SLF001
        assert mon_after.expires_at >= old_expires
        assert mon_after.id == old_id  # same row

    def test_monitoring_does_not_call_sync_nginx(self, tmp_path) -> None:
        """Refreshing expiry must never trigger a nginx reload."""
        from app.modules.mitigation.controller import DefaultMitigationController
        from app.schemas.detection import RiskLevel

        writer = _FakeWriter()
        ctrl = DefaultMitigationController(rule_writer=writer)
        a = self._make_assessment(RiskLevel.MEDIUM, score=45.0)

        ctrl.apply(ctrl.decide(a))
        reload_count = sum(1 for c in writer.calls if c[0] == "reload")

        # Second cycle — should NOT add another reload (no nginx-impacting change).
        ctrl.apply(ctrl.decide(a))
        reload_count_after = sum(1 for c in writer.calls if c[0] == "reload")
        assert reload_count_after == reload_count


# ---------------------------------------------------------------------------
# 3. demo/reset with clear_history=true
# ---------------------------------------------------------------------------


class TestDemoResetClearHistory:
    def test_clear_history_deletes_four_tables(self, client, db_session) -> None:
        from app.models.audit_log import AuditLog
        from app.models.mitigation_action import MitigationActionModel
        from app.models.risk_assessment import RiskAssessmentModel
        from app.models.traffic_window import TrafficWindow

        # Insert one row in each of the 4 tables.
        db_session.add(TrafficWindow(
            window_start=WINDOW_START, window_end=WINDOW_END, duration_s=10.0,
            total_requests=1, requests_per_sec=0.1, unique_ips=1, top_ip="1.1.1.1",
            top_ip_share=1.0, max_requests_per_ip=1, mean_requests_per_ip=1.0,
            top_endpoint="/", top_endpoint_share=1.0, status_4xx_rate=0.0,
            status_5xx_rate=0.0, avg_latency_ms=5.0, p95_latency_ms=5.0, burstiness=0.0,
        ))
        db_session.add(RiskAssessmentModel(
            window_start=WINDOW_START, window_end=WINDOW_END, score=0.0, level="LOW",
            scenario="NONE", signals_json="[]", offending_ips_json="[]",
            offending_endpoints_json="[]", detectors_used_json="[]",
        ))
        import uuid
        from datetime import UTC
        db_session.add(MitigationActionModel(
            id=str(uuid.uuid4()), action_type="LOG_ONLY", status="EXPIRED",
            target=None, parameters_json="{}", risk_level="LOW",
            reason="test", action_created_at=datetime.now(UTC),
        ))
        db_session.add(AuditLog(
            id=str(uuid.uuid4()), timestamp=datetime.now(UTC),
            actor="test", event_type="TEST", details_json="{}",
        ))
        db_session.commit()

        r = client.post("/api/v1/demo/reset?clear_history=true")
        assert r.status_code == 200
        body = r.json()
        assert body["reset"] is True
        assert set(body["tables_cleared"]) >= {"traffic_windows", "risk_assessments", "mitigation_actions", "audit_logs"}

    def test_clear_history_false_leaves_data(self, client, db_session) -> None:
        from app.models.traffic_window import TrafficWindow

        db_session.add(TrafficWindow(
            window_start=WINDOW_START, window_end=WINDOW_END, duration_s=10.0,
            total_requests=1, requests_per_sec=0.1, unique_ips=1, top_ip="1.1.1.1",
            top_ip_share=1.0, max_requests_per_ip=1, mean_requests_per_ip=1.0,
            top_endpoint="/", top_endpoint_share=1.0, status_4xx_rate=0.0,
            status_5xx_rate=0.0, avg_latency_ms=5.0, p95_latency_ms=5.0, burstiness=0.0,
        ))
        db_session.commit()

        r = client.post("/api/v1/demo/reset")
        assert r.json()["tables_cleared"] == []
        assert db_session.query(TrafficWindow).count() == 1


# ---------------------------------------------------------------------------
# 4-6/9. RecoveryRunner behaviour
# ---------------------------------------------------------------------------


def _build_runner(
    replica_ids=("app1", "app2"),
    failure_threshold=3,
    restart_success=True,
    writer=None,
    bus=None,
    factory=None,
):
    from app.orchestrator.recovery_runner import RecoveryRunner

    factory = factory or _make_session_factory()
    bus = bus or _RecordingBus()
    writer = writer or _FakeWriter()
    manager = _FakeRecoveryManager(failure_threshold=failure_threshold, restart_success=restart_success)
    checker = _FakeHealthChecker([])

    runner = RecoveryRunner(
        health_checker=checker,
        recovery_manager=manager,
        session_factory=factory,
        bus=bus,
        upstream_path="/tmp/test_upstream.conf",
        nginx_writer=writer,
        replica_urls=[f"http://{rid}:8000" for rid in replica_ids],
    )
    return runner, bus, writer, factory


class TestRecoveryRunner:
    def test_three_failures_trigger_remove_and_event(self) -> None:
        """3 consecutive unhealthy → REMOVE_FROM_ROUTING + event persisted."""
        runner, bus, writer, factory = _build_runner(failure_threshold=3, restart_success=False)

        for _ in range(3):
            asyncio.run(runner._handle_replica(_make_health("app2", False), protection_enabled=True))

        assert "app2" in runner._removed
        assert any(e[0] == "replica_event" for e in bus.events)
        event_payloads = [e[1] for e in bus.events if e[0] == "replica_event"]
        assert any(p["action"] == "REMOVE_FROM_ROUTING" for p in event_payloads)

    def test_restart_success_clears_failures(self) -> None:
        """New sequence: remove first, then restart async.
        After 3 failures the replica is removed and a restart task fires.
        The restart task emits RESTARTED when restart_success=True."""
        runner, bus, writer, factory = _build_runner(failure_threshold=3, restart_success=True)
        for _ in range(3):
            asyncio.run(runner._handle_replica(_make_health("app2", False), protection_enabled=True))

        # Replica is removed immediately (new sequence: remove then restart).
        assert "app2" in runner._removed
        event_payloads = [e[1] for e in bus.events if e[0] == "replica_event"]
        assert any(p["action"] == "REMOVE_FROM_ROUTING" for p in event_payloads)

        # Run the pending restart task to completion.
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(asyncio.gather(*asyncio.all_tasks(loop)))
        except Exception:  # noqa: BLE001
            pass
        finally:
            loop.close()

        # After the restart task fires, a RESTART event (success=True) is emitted.
        event_payloads_after = [e[1] for e in bus.events if e[0] == "replica_event"]
        restart_events = [p for p in event_payloads_after if p["action"] == "RESTART" and p["success"]]
        assert restart_events, "expected a successful RESTART event after the async task"

    def test_healthy_twice_restores_removed_replica(self) -> None:
        runner, bus, writer, factory = _build_runner(failure_threshold=3, restart_success=False)
        for _ in range(3):
            asyncio.run(runner._handle_replica(_make_health("app2", False), protection_enabled=True))
        assert "app2" in runner._removed

        # First healthy check — not yet restored.
        asyncio.run(runner._handle_replica(_make_health("app2", True), protection_enabled=True))
        assert "app2" in runner._removed  # still removed

        # Second healthy check — now restored.
        asyncio.run(runner._handle_replica(_make_health("app2", True), protection_enabled=True))
        assert "app2" not in runner._removed

        event_payloads = [e[1] for e in bus.events if e[0] == "replica_event"]
        assert any(p["action"] == "RESTORE_ROUTING" for p in event_payloads)

    def test_last_healthy_replica_never_removed(self) -> None:
        """When app1 is already removed, app2 must not be removable."""
        runner, bus, writer, factory = _build_runner(failure_threshold=3, restart_success=False)
        runner._removed.add("app1")

        for _ in range(3):
            asyncio.run(runner._handle_replica(_make_health("app2", False), protection_enabled=True))

        # app2 should NOT be in removed (last healthy replica).
        assert "app2" not in runner._removed

    def test_protection_off_means_no_removal(self) -> None:
        runner, bus, writer, factory = _build_runner(failure_threshold=3, restart_success=False)
        for _ in range(3):
            asyncio.run(runner._handle_replica(_make_health("app2", False), protection_enabled=False))

        assert "app2" not in runner._removed
        assert bus.events == []

    def test_upstream_written_as_valid_nginx_block(self) -> None:
        runner, bus, writer, factory = _build_runner(failure_threshold=3, restart_success=False)
        runner._removed.add("app2")
        runner._sync_upstream_safe()

        upstream_path = "/tmp/test_upstream.conf"
        content = writer._paths.get(upstream_path, "")
        assert "upstream app {" in content
        assert "server app1:8000" in content
        assert "server app2:8000" in content
        assert "app2:8000 max_fails=2 fail_timeout=5s down;" in content
        assert content.strip().endswith("}")
        # Must NOT contain comment-only lines for down replicas
        assert "# server" not in content

    def test_event_rows_persisted(self) -> None:
        factory = _make_session_factory()
        runner, bus, writer, _ = _build_runner(failure_threshold=3, restart_success=False, factory=factory)

        for _ in range(3):
            asyncio.run(runner._handle_replica(_make_health("app2", False), protection_enabled=True))

        with factory() as s:
            from app.repositories.replica_events import ReplicaEventRepository
            rows = ReplicaEventRepository(s).list(limit=10)
        assert len(rows) > 0
        assert any(row.action == "REMOVE_FROM_ROUTING" for row in rows)


# ---------------------------------------------------------------------------
# 7. ReplicaEventRepository
# ---------------------------------------------------------------------------


class TestReplicaEventRepository:
    def test_add_and_list(self) -> None:
        from app.repositories.replica_events import ReplicaEventRepository

        factory = _make_session_factory()
        with factory() as s:
            repo = ReplicaEventRepository(s)
            repo.add(RecoveryEvent(
                replica_id="app1",
                action=RecoveryAction.RESTART,
                success=True,
                timestamp=datetime.now(UTC),
                details={"msg": "test"},
            ))
            rows = repo.list()
        assert len(rows) == 1
        assert rows[0].replica_id == "app1"
        assert rows[0].action == "RESTART"

    def test_list_ordered_newest_first(self) -> None:
        from app.repositories.replica_events import ReplicaEventRepository

        factory = _make_session_factory()
        with factory() as s:
            repo = ReplicaEventRepository(s)
            t1 = datetime(2026, 1, 1, 10, 0, 0, tzinfo=UTC)
            t2 = datetime(2026, 1, 1, 11, 0, 0, tzinfo=UTC)
            repo.add(RecoveryEvent(replica_id="app1", action=RecoveryAction.RESTART, success=True, timestamp=t1, details={}))
            repo.add(RecoveryEvent(
                replica_id="app2",
                action=RecoveryAction.REMOVE_FROM_ROUTING,
                success=True,
                timestamp=t2,
                details={},
            ))
            rows = repo.list()
        assert rows[0].timestamp >= rows[1].timestamp


# ---------------------------------------------------------------------------
# 8. API routes
# ---------------------------------------------------------------------------


class TestReplicaRoutes:
    def test_replicas_returns_empty_without_scheduler(self, client, monkeypatch) -> None:
        import app.orchestrator.scheduler as sched_mod
        monkeypatch.setattr(sched_mod, "_scheduler_instance", None)
        r = client.get("/api/v1/replicas")
        assert r.status_code == 200
        assert r.json() == []

    def test_replicas_events_returns_rows(self, client, db_session) -> None:
        from app.repositories.replica_events import ReplicaEventRepository
        repo = ReplicaEventRepository(db_session)
        repo.add(RecoveryEvent(
            replica_id="app1",
            action=RecoveryAction.RESTART,
            success=True,
            timestamp=datetime.now(UTC),
            details={"note": "test"},
        ))

        r = client.get("/api/v1/replicas/events")
        assert r.status_code == 200
        body = r.json()
        assert len(body) == 1
        assert body[0]["replica_id"] == "app1"
        assert body[0]["action"] == "RESTART"
        assert body[0]["details"] == {"note": "test"}

    def test_replicas_with_runner(self, client, monkeypatch) -> None:
        runner, _, _, _ = _build_runner()
        runner._failures["app1"] = 0
        runner._failures["app2"] = 2

        class _FakePipeline:
            _recovery_runner = runner

        class _FakeScheduler:
            _pipeline = _FakePipeline()
            _recovery_runner = runner

        import app.orchestrator.scheduler as sched_mod
        monkeypatch.setattr(sched_mod, "_scheduler_instance", _FakeScheduler())

        r = client.get("/api/v1/replicas")
        assert r.status_code == 200
        body = r.json()
        ids = {item["replica_id"] for item in body}
        assert ids == {"app1", "app2"}
        app2 = next(x for x in body if x["replica_id"] == "app2")
        assert app2["consecutive_failures"] == 2
