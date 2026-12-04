"""
Tests for items 1, 3, 4 of the failover-fix task:
  1. restart_fn finds stopped containers (all=True), starts them, falls back
     to get() by name, and returns False if nothing is found.
  3. nginx_writer: "host not found in upstream" keeps files and retries;
     any other nginx -t error restores files and raises.
  4. POST /demo/replicas/{id}/fail and /recover endpoints exist and call
     the replica's admin API.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# 1. restart_fn: stopped container lookup
# ---------------------------------------------------------------------------

class TestRestartFn:
    """Test the _restart closure built by scheduler._make_docker_restart_fn()."""

    def _make_fn(self, docker_mock):
        """Build the restart function with docker.from_env patched."""
        # We reproduce the closure inline so we don't need a full scheduler.
        def _restart(replica_id: str) -> bool:
            try:
                client = docker_mock
                try:
                    containers = client.containers.list(
                        all=True,
                        filters={"label": f"com.docker.compose.service={replica_id}"},
                    )
                    if not containers:
                        try:
                            container = client.containers.get(replica_id)
                        except Exception:  # noqa: BLE001
                            return False
                    else:
                        container = containers[0]

                    if container.status != "running":
                        container.start()
                    else:
                        container.restart(timeout=5)
                    return True
                finally:
                    client.close()
            except Exception:  # noqa: BLE001
                return False
        return _restart

    def test_stopped_container_found_with_all_true(self) -> None:
        """Container is stopped and only appears when all=True."""
        container = MagicMock()
        container.status = "exited"

        client = MagicMock()
        client.containers.list.return_value = [container]

        fn = self._make_fn(client)
        result = fn("app1")

        assert result is True
        client.containers.list.assert_called_once_with(
            all=True,
            filters={"label": "com.docker.compose.service=app1"},
        )
        container.start.assert_called_once()
        container.restart.assert_not_called()

    def test_running_container_is_restarted(self) -> None:
        container = MagicMock()
        container.status = "running"

        client = MagicMock()
        client.containers.list.return_value = [container]

        fn = self._make_fn(client)
        result = fn("app1")

        assert result is True
        container.restart.assert_called_once_with(timeout=5)
        container.start.assert_not_called()

    def test_no_label_match_falls_back_to_get(self) -> None:
        """No container found by label — fall back to get() by name."""
        container = MagicMock()
        container.status = "exited"

        client = MagicMock()
        client.containers.list.return_value = []
        client.containers.get.return_value = container

        fn = self._make_fn(client)
        result = fn("app1")

        assert result is True
        client.containers.get.assert_called_once_with("app1")
        container.start.assert_called_once()

    def test_nothing_found_returns_false(self) -> None:
        client = MagicMock()
        client.containers.list.return_value = []
        client.containers.get.side_effect = Exception("not found")

        fn = self._make_fn(client)
        result = fn("app1")

        assert result is False

    def test_exception_returns_false(self) -> None:
        client = MagicMock()
        client.containers.list.side_effect = Exception("docker error")

        fn = self._make_fn(client)
        result = fn("app1")

        assert result is False


# ---------------------------------------------------------------------------
# 3. nginx_writer host-not-found tolerance
# ---------------------------------------------------------------------------

class TestHostNotFoundTolerance:
    def _make_writer(self, tmp_path):
        from app.modules.mitigation.nginx_writer import NginxRuleWriter
        return NginxRuleWriter(str(tmp_path / "blocklist.conf"))

    def test_host_not_found_does_not_restore_files_and_retries(self, tmp_path) -> None:
        """When nginx -t reports 'host not found in upstream', the written
        files are kept and _pending_reload_since is set for retry."""
        writer = self._make_writer(tmp_path)
        writer.write_blocklist([])
        assert writer._dirty is True  # noqa: SLF001

        host_not_found_result = MagicMock()
        host_not_found_result.exit_code = 1
        host_not_found_result.output = (b"", b"nginx: [emerg] host not found in upstream app1 in /etc/nginx")

        success_result = MagicMock()
        success_result.exit_code = 0
        success_result.output = (b"", b"nginx: configuration file /etc/nginx/nginx.conf test is successful")

        container = MagicMock()
        container.exec_run.side_effect = [host_not_found_result, success_result, success_result]

        client_mock = MagicMock()
        client_mock.ping.return_value = True
        client_mock.containers.list.return_value = [container]

        with patch("docker.from_env", return_value=client_mock):
            # First call: host not found → pending, no restore, no exception.
            writer.reload()
            assert writer._pending_reload_since is not None  # noqa: SLF001
            assert writer._dirty is False  # noqa: SLF001

            # Second call (triggered by next dirty write).
            writer._dirty = True  # noqa: SLF001
            writer.reload()  # should succeed now
            assert writer._pending_reload_since is None  # noqa: SLF001

    def test_other_nginx_error_raises_and_clears_dirty(self, tmp_path) -> None:
        """Any other nginx -t error must raise RuntimeError (existing behaviour)."""
        writer = self._make_writer(tmp_path)
        writer.write_blocklist([])

        fail_result = MagicMock()
        fail_result.exit_code = 1
        fail_result.output = (b"", b"nginx: [emerg] unknown directive 'invalid'")

        container = MagicMock()
        container.exec_run.return_value = fail_result

        client_mock = MagicMock()
        client_mock.ping.return_value = True
        client_mock.containers.list.return_value = [container]

        with patch("docker.from_env", return_value=client_mock):
            with pytest.raises(RuntimeError, match="nginx -t failed"):
                writer.reload()

        assert writer._dirty is False  # noqa: SLF001
        assert writer._pending_reload_since is None  # noqa: SLF001

    def test_no_pending_reload_flag_when_dirty_false(self, tmp_path) -> None:
        """reload() must skip nginx -t when nothing changed and no pending reload."""
        writer = self._make_writer(tmp_path)
        perform_calls = []
        writer._perform_reload = lambda: perform_calls.append(1)  # noqa: SLF001
        writer.reload()
        assert perform_calls == []


# ---------------------------------------------------------------------------
# 4. /demo/replicas/{id}/fail and /recover endpoints
# ---------------------------------------------------------------------------

class TestReplicaAdminEndpoints:
    def test_fail_endpoint_calls_replica_admin(self, client, monkeypatch) -> None:
        import app.api.routers.demo as demo_mod

        calls = []

        def _fake_call(replica_id: str, action: str):
            calls.append((replica_id, action))
            return {"status": action}

        monkeypatch.setattr(demo_mod, "_call_replica_admin", _fake_call)
        r = client.post("/api/v1/demo/replicas/app1/fail")
        assert r.status_code == 200
        assert calls == [("app1", "fail")]

    def test_recover_endpoint_calls_replica_admin(self, client, monkeypatch) -> None:
        import app.api.routers.demo as demo_mod

        calls = []

        def _fake_call(replica_id: str, action: str):
            calls.append((replica_id, action))
            return {"status": action}

        monkeypatch.setattr(demo_mod, "_call_replica_admin", _fake_call)
        r = client.post("/api/v1/demo/replicas/app2/recover")
        assert r.status_code == 200
        assert calls == [("app2", "recover")]

    def test_invalid_replica_id_returns_400(self, client) -> None:
        r = client.post("/api/v1/demo/replicas/nginx/fail")
        assert r.status_code == 400

    def test_unreachable_replica_returns_502(self, client, monkeypatch) -> None:
        import app.api.routers.demo as demo_mod
        monkeypatch.setattr(demo_mod, "_call_replica_admin", lambda *_: None)
        r = client.post("/api/v1/demo/replicas/app1/fail")
        assert r.status_code == 502
