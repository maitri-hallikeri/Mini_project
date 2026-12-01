"""
Prove that the Nginx log format defined in infra/nginx/nginx.conf produces
lines that the project's NginxLogParser can parse correctly.

This test acts as the contract between the Nginx config (infra) and the
traffic-analysis module so that any change to either side is caught immediately.

The reference line is a hand-written sample that matches the log_format
directive in infra/nginx/nginx.conf (the ``cloudshield_combined`` format):

    '$remote_addr - $remote_user [$time_local] '
    '"$request" $status $body_bytes_sent '
    '"$http_referer" "$http_user_agent" '
    '$request_time $upstream_addr'
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.modules.traffic_analysis.parser import NginxLogParser

# ---------------------------------------------------------------------------
# Reference lines produced by the cloudshield_combined log format
# ---------------------------------------------------------------------------

SAMPLE_GET_OK = (
    '203.0.113.5 - - [23/Jan/2026:10:00:00 +0000] '
    '"GET /api/items HTTP/1.1" 200 512 '
    '"-" "smoke-test/1.0" '
    '0.012 10.0.0.2:8000'
)

SAMPLE_POST_NO_UPSTREAM = (
    '10.0.0.9 - admin [23/Jan/2026:10:00:01 +0000] '
    '"POST /admin/health/fail HTTP/1.1" 200 32 '
    '"http://example.com/" "curl/8.0" '
    '0.005 -'
)

SAMPLE_404_RATE_LIMITED = (
    '198.51.100.42 - - [23/Jan/2026:10:00:05 +0000] '
    '"GET /does-not-exist HTTP/1.1" 404 162 '
    '"-" "python-httpx/0.27" '
    '0.002 10.0.0.3:8000'
)


@pytest.fixture
def parser() -> NginxLogParser:
    return NginxLogParser()


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestLogFormatContract:
    """Every case corresponds to one real line the Nginx config can produce."""

    def test_basic_get_200_all_fields(self, parser: NginxLogParser) -> None:
        rec = parser.parse_line(SAMPLE_GET_OK)
        assert rec is not None, f"Parser returned None for: {SAMPLE_GET_OK!r}"

        assert rec.remote_addr == "203.0.113.5"
        assert rec.method == "GET"
        assert rec.path == "/api/items"       # query-stripped
        assert rec.status == 200
        assert rec.bytes_sent == 512
        assert pytest.approx(rec.request_time_ms, abs=0.01) == 12.0  # 0.012 s × 1000
        assert rec.upstream == "10.0.0.2:8000"
        assert rec.user_agent == "smoke-test/1.0"

    def test_timestamp_parsed_to_utc(self, parser: NginxLogParser) -> None:
        rec = parser.parse_line(SAMPLE_GET_OK)
        assert rec is not None
        expected = datetime(2026, 1, 23, 10, 0, 0, tzinfo=UTC)
        assert rec.timestamp == expected

    def test_upstream_dash_becomes_none(self, parser: NginxLogParser) -> None:
        rec = parser.parse_line(SAMPLE_POST_NO_UPSTREAM)
        assert rec is not None
        assert rec.upstream is None, "'-' upstream should map to None"
        assert rec.path == "/admin/health/fail"
        assert rec.status == 200

    def test_404_response(self, parser: NginxLogParser) -> None:
        rec = parser.parse_line(SAMPLE_404_RATE_LIMITED)
        assert rec is not None
        assert rec.status == 404
        assert rec.path == "/does-not-exist"

    def test_path_query_string_stripped(self, parser: NginxLogParser) -> None:
        line = (
            '1.2.3.4 - - [01/Mar/2026:08:00:00 +0000] '
            '"GET /search?q=flood&limit=99 HTTP/1.1" 200 100 '
            '"-" "-" 0.003 192.168.1.5:8000'
        )
        rec = parser.parse_line(line)
        assert rec is not None
        assert rec.path == "/search"   # query string must be stripped

    def test_empty_line_returns_none(self, parser: NginxLogParser) -> None:
        assert parser.parse_line("") is None
        assert parser.parse_line("   ") is None

    def test_malformed_line_returns_none(self, parser: NginxLogParser) -> None:
        # Only two tokens in the request field — will fail the 3-part check
        line = (
            '1.2.3.4 - - [01/Mar/2026:08:00:00 +0000] '
            '"GET HTTP/1.1" 200 100 '
            '"-" "-" 0.003 192.168.1.5:8000'
        )
        assert parser.parse_line(line) is None

    def test_user_agent_dash_becomes_none(self, parser: NginxLogParser) -> None:
        line = (
            '1.2.3.4 - - [01/Mar/2026:08:00:00 +0000] '
            '"GET / HTTP/1.1" 200 100 '
            '"-" "-" 0.003 192.168.1.5:8000'
        )
        rec = parser.parse_line(line)
        assert rec is not None
        assert rec.user_agent is None, "'-' user-agent should map to None"


# ---------------------------------------------------------------------------
# Upstream failover (retry) lines and the nginx.conf map that fixes them
# ---------------------------------------------------------------------------

# A real failover line as Nginx writes it WITHOUT the map: $upstream_addr
# holds BOTH addresses separated by ", " because the request was retried
# from app1 to app2 after a connection failure.
RAW_RETRY_LINE = (
    '10.0.0.7 - - [23/Jan/2026:10:00:02 +0000] '
    '"GET /api/items HTTP/1.1" 200 512 '
    '"-" "smoke/1.0" '
    '0.087 172.18.0.3:8000, 172.18.0.4:8000'
)

# The SAME failover event as logged WITH the map in infra/nginx/nginx.conf:
# only the FIRST upstream address appears in the upstream position.
MAPPED_RETRY_LINE = (
    '10.0.0.7 - - [23/Jan/2026:10:00:02 +0000] '
    '"GET /api/items HTTP/1.1" 200 512 '
    '"-" "smoke/1.0" '
    '0.087 172.18.0.3:8000'
)

NGINX_CONF_PATH = (
    Path(__file__).resolve().parents[2] / "infra" / "nginx" / "nginx.conf"
)


class TestUpstreamFailoverLines:
    """The comma-list upstream problem and the nginx.conf map that solves it."""

    def test_raw_retry_line_is_dropped_by_parser(self, parser: NginxLogParser) -> None:
        """
        Document the risk: a raw $upstream_addr comma-list ("a, b") breaks the
        parser's single-token regex, so the whole line is silently dropped.

        This is WHY infra/nginx/nginx.conf must map $upstream_addr to its
        first address before logging.
        """
        assert parser.parse_line(RAW_RETRY_LINE) is None

    def test_mapped_retry_line_parses(self, parser: NginxLogParser) -> None:
        """
        With the map, the same failover event is logged with only the first
        upstream address, and the line parses correctly.
        """
        rec = parser.parse_line(MAPPED_RETRY_LINE)
        assert rec is not None, (
            "mapped retry line must parse — check the map in infra/nginx/nginx.conf"
        )
        assert rec.remote_addr == "10.0.0.7"
        assert rec.status == 200
        assert rec.path == "/api/items"
        assert rec.upstream == "172.18.0.3:8000"  # first address only
        assert pytest.approx(rec.request_time_ms, abs=0.01) == 87.0

    def test_nginx_conf_defines_the_map(self) -> None:
        """The http block must contain the map that keeps the first address."""
        conf = NGINX_CONF_PATH.read_text(encoding="utf-8")
        assert "map $upstream_addr $upstream_addr_first" in conf, (
            "infra/nginx/nginx.conf must define: "
            "map $upstream_addr $upstream_addr_first { ... }"
        )
        assert "default                 -;" in conf, (
            "the map must default to '-' when no upstream was contacted"
        )

    def test_nginx_conf_log_format_uses_mapped_variable(self) -> None:
        """
        The cloudshield_combined log_format must reference the MAPPED
        variable ($upstream_addr_first), never the raw $upstream_addr.
        """
        conf = NGINX_CONF_PATH.read_text(encoding="utf-8")

        # Isolate the log_format directive (from "log_format" to the ";").
        match = re.search(r"log_format\s+cloudshield_combined(.*?);", conf, re.DOTALL)
        assert match is not None, "cloudshield_combined log_format not found in nginx.conf"
        format_body = match.group(1)

        assert "$upstream_addr_first" in format_body, (
            "log_format must use $upstream_addr_first (the mapped variable)"
        )
        assert "$upstream_addr" not in format_body.replace("$upstream_addr_first", ""), (
            "log_format must not reference the raw $upstream_addr variable"
        )
