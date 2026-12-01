"""
Configuration path consistency tests.

These tests lock the contract between:

  1. The root docker-compose.yml (volume mounts + backend environment)
  2. backend/app/core/config.py (Settings defaults)
  3. backend/.env.example (documented values)
  4. The files that NginxRuleWriter and DefaultRecoveryManager write to
     (infra/nginx/dynamic/*).

If any one side changes, these tests fail, so the four cannot drift apart.

The writer derives the rate-limit file path from the blocklist directory
(``os.path.join(os.path.dirname(blocklist), "rate_limits.conf")``), so the
rate-limit setting MUST stay in the same directory as the blocklist setting.
"""

from __future__ import annotations

import posixpath
from pathlib import Path

import pytest
import yaml

from app.core.config import Settings

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPOSE_PATH = REPO_ROOT / "docker-compose.yml"
ENV_EXAMPLE_PATH = Path(__file__).resolve().parents[1] / ".env.example"
INFRA_DYNAMIC = REPO_ROOT / "infra" / "nginx" / "dynamic"

EXPECTED_ACCESS_LOG = "/var/log/nginx/access.log"
EXPECTED_DYNAMIC_DIR = "/etc/nginx/dynamic"
EXPECTED_BLOCKLIST = f"{EXPECTED_DYNAMIC_DIR}/blocklist.conf"
EXPECTED_RATE_LIMITS = f"{EXPECTED_DYNAMIC_DIR}/rate_limits.conf"
EXPECTED_UPSTREAM = f"{EXPECTED_DYNAMIC_DIR}/upstream.conf"


@pytest.fixture(scope="module")
def compose() -> dict:
    """Parse the root docker-compose.yml once for all tests in this module."""
    with open(COMPOSE_PATH, encoding="utf-8") as f:
        return yaml.safe_load(f)


@pytest.fixture(scope="module")
def backend_service(compose: dict) -> dict:
    return compose["services"]["backend"]


# ---------------------------------------------------------------------------
# Settings defaults
# ---------------------------------------------------------------------------


class TestSettingsDefaults:
    def test_nginx_path_defaults(self) -> None:
        s = Settings()
        assert s.NGINX_ACCESS_LOG_PATH == EXPECTED_ACCESS_LOG
        assert s.NGINX_BLOCKLIST_PATH == EXPECTED_BLOCKLIST
        assert s.NGINX_RATE_LIMITS_PATH == EXPECTED_RATE_LIMITS
        assert s.NGINX_UPSTREAM_PATH == EXPECTED_UPSTREAM

    def test_rate_limits_path_is_derived_from_blocklist_dir(self) -> None:
        """NginxRuleWriter derives the rate-limit path from the blocklist dir,
        so the setting must land on exactly the file the writer produces.

        Uses posixpath because the paths are container (Linux) paths even when
        the tests run on Windows.
        """
        s = Settings()
        derived = posixpath.join(posixpath.dirname(s.NGINX_BLOCKLIST_PATH), "rate_limits.conf")
        assert s.NGINX_RATE_LIMITS_PATH == derived

    def test_replica_urls_default_points_at_site_port(self) -> None:
        s = Settings()
        assert s.replica_url_list == ["http://app1:8000", "http://app2:8000"]

    def test_failure_threshold_default(self) -> None:
        assert Settings().FAILURE_THRESHOLD == 3


# ---------------------------------------------------------------------------
# docker-compose.yml backend service
# ---------------------------------------------------------------------------


class TestComposeBackendService:
    def test_env_paths(self, backend_service: dict) -> None:
        env = backend_service["environment"]
        assert env["NGINX_ACCESS_LOG_PATH"] == EXPECTED_ACCESS_LOG
        assert env["NGINX_BLOCKLIST_PATH"] == EXPECTED_BLOCKLIST
        assert env["NGINX_RATE_LIMITS_PATH"] == EXPECTED_RATE_LIMITS
        assert env["NGINX_UPSTREAM_PATH"] == EXPECTED_UPSTREAM

    def test_access_log_path_matches_read_only_logs_mount(self, backend_service: dict) -> None:
        """NGINX_ACCESS_LOG_PATH must live inside the mounted logs directory."""
        mounts = backend_service["volumes"]
        logs_mounts = [v for v in mounts if v.startswith("./infra/nginx/logs")]
        assert logs_mounts, "backend must mount ./infra/nginx/logs"
        target = logs_mounts[0].split(":")[1].removesuffix(":ro")
        assert target == "/var/log/nginx"
        assert EXPECTED_ACCESS_LOG.startswith(target + "/")

    def test_dynamic_paths_match_read_write_dynamic_mount(self, backend_service: dict) -> None:
        """Blocklist, rate-limit and upstream paths must live inside the
        read-write mounted dynamic directory."""
        mounts = backend_service["volumes"]
        dyn_mounts = [v for v in mounts if v.startswith("./infra/nginx/dynamic")]
        assert dyn_mounts, "backend must mount ./infra/nginx/dynamic"
        target = dyn_mounts[0].split(":")[1].removesuffix(":rw")
        for path in (EXPECTED_BLOCKLIST, EXPECTED_RATE_LIMITS, EXPECTED_UPSTREAM):
            assert path.startswith(target + "/"), f"{path} must be under {target}"

    def test_replica_urls_point_at_site_containers(self, backend_service: dict) -> None:
        env = backend_service["environment"]
        assert env["REPLICA_URLS"] == "http://app1:8000,http://app2:8000"

    def test_docker_socket_mounted(self, backend_service: dict) -> None:
        assert any(v.endswith("/var/run/docker.sock") for v in backend_service["volumes"])


# ---------------------------------------------------------------------------
# infra/nginx/dynamic placeholder files
# ---------------------------------------------------------------------------


class TestDynamicFiles:
    def test_all_dynamic_rule_files_exist(self) -> None:
        """The three include files must exist before Nginx starts (an include
        of a missing file is a fatal config error) and be writable by the
        backend container."""
        for name in ("blocklist.conf", "rate_limits.conf", "upstream.conf"):
            path = INFRA_DYNAMIC / name
            assert path.is_file(), f"missing dynamic rule file: {path}"

    def test_upstream_conf_contains_both_replicas(self) -> None:
        text = (INFRA_DYNAMIC / "upstream.conf").read_text(encoding="utf-8")
        assert "upstream app {" in text
        assert "server app1:8000" in text
        assert "server app2:8000" in text


# ---------------------------------------------------------------------------
# .env.example documentation
# ---------------------------------------------------------------------------


class TestEnvExample:
    def test_documents_all_new_settings(self) -> None:
        text = ENV_EXAMPLE_PATH.read_text(encoding="utf-8")
        for key in (
            "NGINX_ACCESS_LOG_PATH",
            "NGINX_BLOCKLIST_PATH",
            "NGINX_RATE_LIMITS_PATH",
            "NGINX_UPSTREAM_PATH",
            "REPLICA_URLS",
            "HEALTH_CHECK_INTERVAL_S",
            "FAILURE_THRESHOLD",
        ):
            assert key in text, f".env.example is missing {key}"

    def test_env_example_paths_match_defaults(self) -> None:
        text = ENV_EXAMPLE_PATH.read_text(encoding="utf-8")
        assert EXPECTED_ACCESS_LOG in text
        assert EXPECTED_BLOCKLIST in text
        assert EXPECTED_RATE_LIMITS in text
        assert EXPECTED_UPSTREAM in text
