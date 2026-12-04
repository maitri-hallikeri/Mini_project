"""
Application configuration loaded from environment variables or a .env file.

Owner: Member 3 (backend core).
All settings are centralised here; modules import `get_settings()` and never
read `os.environ` directly.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Annotated

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """
    Runtime configuration for the CLOUDSHIELD backend.

    All fields can be overridden via environment variables or a .env file
    placed next to the process working directory.  See .env.example for
    documentation of every variable.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    # ------------------------------------------------------------------ #
    # Application identity
    # ------------------------------------------------------------------ #
    APP_NAME: str = "CLOUDSHIELD Backend"
    APP_ENV: str = "development"
    APP_VERSION: str = "0.1.0"
    API_PREFIX: str = "/api/v1"

    # ------------------------------------------------------------------ #
    # Database
    # ------------------------------------------------------------------ #
    DATABASE_URL: str = "sqlite:///./data/app.db"

    # ------------------------------------------------------------------ #
    # Logging
    # ------------------------------------------------------------------ #
    LOG_LEVEL: str = "INFO"

    # ------------------------------------------------------------------ #
    # Pipeline
    # ------------------------------------------------------------------ #
    # Keep false by default so the server boots without module stubs failing.
    PIPELINE_ENABLED: bool = False
    WINDOW_SECONDS: int = Field(default=10, ge=1)

    # ------------------------------------------------------------------ #
    # Nginx integration
    # ------------------------------------------------------------------ #
    # Paths inside the CONTAINER (see root docker-compose.yml volume mounts):
    #   /var/log/nginx        — mounted read-only from ./infra/nginx/logs
    #   /etc/nginx/dynamic    — mounted read-write from ./infra/nginx/dynamic
    #
    # The NginxRuleWriter derives the rate-limit file path from the blocklist
    # directory (os.path.join(dirname(blocklist), "rate_limits.conf")), so
    # NGINX_RATE_LIMITS_PATH must stay in the same directory as the blocklist.
    # The DefaultRecoveryManager rewrites the upstream file at
    # NGINX_UPSTREAM_PATH when a replica is removed from or restored to the
    # routing pool.
    NGINX_ACCESS_LOG_PATH: str = "/var/log/nginx/access.log"
    NGINX_BLOCKLIST_PATH: str = "/etc/nginx/dynamic/blocklist.conf"
    NGINX_RATE_LIMITS_PATH: str = "/etc/nginx/dynamic/rate_limits.conf"
    NGINX_UPSTREAM_PATH: str = "/etc/nginx/dynamic/upstream.conf"

    # ------------------------------------------------------------------ #
    # Replica health
    # ------------------------------------------------------------------ #
    # Comma-separated list; parsed into a Python list by the validator below.
    # The demo site (testbed/site) listens on port 8000 inside its container.
    REPLICA_URLS: str = "http://app1:8000,http://app2:8000"
    HEALTH_CHECK_INTERVAL_S: int = Field(default=2, ge=1)
    HEALTH_TIMEOUT_S: float = Field(default=1.0, gt=0.0)
    # Consecutive failed health checks before DefaultRecoveryManager
    # attempts a restart (then removes the replica from routing).
    FAILURE_THRESHOLD: int = Field(default=3, ge=1)

    # ------------------------------------------------------------------ #
    # Mitigation
    # ------------------------------------------------------------------ #
    MITIGATION_DEFAULT_TTL_S: int = Field(default=300, ge=1)
    # Comma-separated IPs/CIDRs never blocked or rate-limited.
    # Only 127.0.0.1 and ::1 by default — do NOT add private ranges.
    # The pipeline strips these IPs from offending_ips before detection.
    MITIGATION_ALLOWLIST: str = "127.0.0.1,::1"
    # When false, the pipeline detects and records but applies no Nginx rules.
    PROTECTION_ENABLED: bool = True
    # Number of consecutive LOW-risk windows before active rules are rolled back.
    CALM_WINDOWS_BEFORE_ROLLBACK: int = Field(default=3, ge=1)
    # Minimum real requests in a window (after allowlist filter) to run detectors.
    MIN_WINDOW_REQUESTS: int = Field(default=20, ge=1)
    # An IP is only kept in offending_ips when it sent at least this many
    # requests in the window (prevents low-volume legit IPs being limited).
    MIN_OFFENDER_REQUESTS: int = Field(default=50, ge=1)

    # ------------------------------------------------------------------ #
    # Risk thresholds — placeholder values, to be tuned by Member 2.
    # ------------------------------------------------------------------ #
    RISK_MEDIUM_MIN: Annotated[int, Field(ge=0, le=100)] = 30
    RISK_HIGH_MIN: Annotated[int, Field(ge=0, le=100)] = 60
    RISK_CRITICAL_MIN: Annotated[int, Field(ge=0, le=100)] = 85

    # ------------------------------------------------------------------ #
    # ML detector
    # ------------------------------------------------------------------ #
    ML_DETECTOR_ENABLED: bool = False

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #
    @property
    def replica_url_list(self) -> list[str]:
        """Return REPLICA_URLS as a list of stripped URL strings."""
        return [u.strip() for u in self.REPLICA_URLS.split(",") if u.strip()]

    @property
    def mitigation_allowlist_entries(self) -> list[str]:
        """Return MITIGATION_ALLOWLIST as a list of stripped strings."""
        return [e.strip() for e in self.MITIGATION_ALLOWLIST.split(",") if e.strip()]

    def is_allowlisted(self, ip: str) -> bool:
        """Return True if *ip* matches any entry in MITIGATION_ALLOWLIST (plain IP or CIDR)."""
        import ipaddress  # noqa: PLC0415
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            return ip in self.mitigation_allowlist_entries
        for entry in self.mitigation_allowlist_entries:
            try:
                if addr in ipaddress.ip_network(entry, strict=False):
                    return True
            except ValueError:
                if ip == entry:
                    return True
        return False

    @field_validator("LOG_LEVEL")
    @classmethod
    def _validate_log_level(cls, v: str) -> str:
        allowed = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
        upper = v.upper()
        if upper not in allowed:
            raise ValueError(f"LOG_LEVEL must be one of {allowed}")
        return upper

    @field_validator("APP_ENV")
    @classmethod
    def _validate_app_env(cls, v: str) -> str:
        allowed = {"development", "staging", "production"}
        lower = v.lower()
        if lower not in allowed:
            raise ValueError(f"APP_ENV must be one of {allowed}")
        return lower


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """
    Return the cached application settings singleton.

    Use this in FastAPI dependency injection::

        from app.core.config import get_settings
        settings = Depends(get_settings)
    """
    return Settings()
