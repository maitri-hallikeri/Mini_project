"""
Tests for NginxRuleWriter generated file content and the demo/protection endpoint.
"""

from __future__ import annotations

import pytest

# ---------------------------------------------------------------------------
# NginxRuleWriter content tests
# ---------------------------------------------------------------------------


@pytest.fixture()
def writer(tmp_path):
    from app.modules.mitigation.nginx_writer import NginxRuleWriter
    return NginxRuleWriter(str(tmp_path / "blocklist.conf"))


class TestWriteBlocklist:
    def test_deny_lines_sorted(self, writer, tmp_path):
        writer.write_blocklist(["10.0.0.3", "10.0.0.1", "10.0.0.2"])
        txt = (tmp_path / "blocklist.conf").read_text()
        assert "deny 10.0.0.1;" in txt
        assert "deny 10.0.0.2;" in txt
        assert "deny 10.0.0.3;" in txt
        lines = [ln for ln in txt.splitlines() if ln.startswith("deny")]
        assert lines == sorted(lines)

    def test_empty_blocklist_has_comment_only(self, writer, tmp_path):
        writer.write_blocklist([])
        txt = (tmp_path / "blocklist.conf").read_text()
        assert "deny" not in txt
        assert "CLOUDSHIELD" in txt

    def test_duplicates_removed(self, writer, tmp_path):
        writer.write_blocklist(["1.2.3.4", "1.2.3.4"])
        txt = (tmp_path / "blocklist.conf").read_text()
        assert txt.count("deny 1.2.3.4;") == 1


class TestWriteRateLimits:
    def test_location_block_has_limit_req_and_proxy_pass(self, writer, tmp_path):
        writer.write_rate_limits([{"target": "/search", "rate": 10, "burst": 20}])
        txt = (tmp_path / "rate_limits.conf").read_text()
        assert "location /search {" in txt
        assert "limit_req zone=cloudshield_zone" in txt
        assert "proxy_pass         http://app;" in txt
        assert "proxy_set_header" in txt

    def test_location_block_also_carries_soft_and_strict_zones(self, writer, tmp_path):
        """Each generated location must repeat the per-IP zones — nginx does
        not inherit limit_req from an outer location (the /search bypass)."""
        writer.write_rate_limits([{"target": "/search", "burst": 15}])
        txt = (tmp_path / "rate_limits.conf").read_text()
        assert "limit_req zone=cloudshield_zone burst=15 nodelay;" in txt
        assert "limit_req zone=cloudshield_soft burst=40 nodelay;" in txt
        assert "limit_req zone=cloudshield_strict burst=10 nodelay;" in txt

    def test_every_location_block_has_all_three_zones(self, writer, tmp_path):
        writer.write_rate_limits([
            {"target": "/search", "burst": 15},
            {"target": "/api/items", "burst": 30},
        ])
        txt = (tmp_path / "rate_limits.conf").read_text()
        for path in ("/search", "/api/items"):
            block = txt.split(f"location {path} {{")[1].split("}")[0]
            assert "limit_req zone=cloudshield_zone" in block, path
            assert "limit_req zone=cloudshield_soft" in block, path
            assert "limit_req zone=cloudshield_strict" in block, path

    def test_ip_target_produces_comment_not_location(self, writer, tmp_path):
        writer.write_rate_limits([{"target": "10.0.0.1", "rate": 5, "burst": 10}])
        txt = (tmp_path / "rate_limits.conf").read_text()
        assert "location" not in txt
        assert "# target=10.0.0.1" in txt

    def test_multiple_endpoints(self, writer, tmp_path):
        writer.write_rate_limits([
            {"target": "/api/items", "burst": 15},
            {"target": "/search", "burst": 5},
        ])
        txt = (tmp_path / "rate_limits.conf").read_text()
        assert "location /api/items {" in txt
        assert "location /search {" in txt

    def test_empty_rules(self, writer, tmp_path):
        writer.write_rate_limits([])
        txt = (tmp_path / "rate_limits.conf").read_text()
        assert "location" not in txt


class TestWriteIpRateLimits:
    def test_soft_map_contains_ip(self, writer, tmp_path):
        writer.write_ip_rate_limits(soft_ips=["1.2.3.4"], strict_ips=[])
        txt = (tmp_path / "ip_rate_map.conf").read_text()
        assert 'map $remote_addr $cloudshield_limit_key_soft' in txt
        assert '"1.2.3.4" $remote_addr;' in txt

    def test_strict_map_contains_ip(self, writer, tmp_path):
        writer.write_ip_rate_limits(soft_ips=[], strict_ips=["5.6.7.8"])
        txt = (tmp_path / "ip_rate_map.conf").read_text()
        assert 'map $remote_addr $cloudshield_limit_key_strict' in txt
        assert '"5.6.7.8" $remote_addr;' in txt

    def test_empty_maps_default_to_empty_string(self, writer, tmp_path):
        writer.write_ip_rate_limits(soft_ips=[], strict_ips=[])
        txt = (tmp_path / "ip_rate_map.conf").read_text()
        assert 'default "";' in txt
        assert "$remote_addr;" not in txt

    def test_duplicates_removed(self, writer, tmp_path):
        writer.write_ip_rate_limits(["9.9.9.9", "9.9.9.9"], [])
        txt = (tmp_path / "ip_rate_map.conf").read_text()
        assert txt.count('"9.9.9.9"') == 1


# ---------------------------------------------------------------------------
# Repository tests
# ---------------------------------------------------------------------------


class TestMitigationRepository:
    def test_add_and_list(self, db_session):
        from datetime import UTC, datetime, timedelta

        from app.repositories.mitigations import MitigationRepository
        from app.schemas.mitigation import ActionStatus, ActionType, MitigationAction

        repo = MitigationRepository(db_session)
        now = datetime.now(UTC)
        action = MitigationAction(
            id="test-uuid-1",
            action_type=ActionType.TEMP_BLOCK_IP,
            status=ActionStatus.ACTIVE,
            target="1.2.3.4",
            parameters={"duration_s": 300},
            risk_level="CRITICAL",
            reason="test block",
            created_at=now,
            expires_at=now + timedelta(seconds=300),
        )
        repo.add(action)
        rows = repo.list()
        assert len(rows) == 1
        schema = repo.to_schema(rows[0])
        assert schema.target == "1.2.3.4"
        assert schema.action_type == ActionType.TEMP_BLOCK_IP

    def test_update_status(self, db_session):
        from datetime import UTC, datetime, timedelta

        from app.repositories.mitigations import MitigationRepository
        from app.schemas.mitigation import ActionStatus, ActionType, MitigationAction

        repo = MitigationRepository(db_session)
        now = datetime.now(UTC)
        action = MitigationAction(
            id="test-uuid-2",
            action_type=ActionType.RATE_LIMIT,
            status=ActionStatus.ACTIVE,
            target="2.3.4.5",
            parameters={},
            risk_level="MEDIUM",
            reason="rate limit",
            created_at=now,
            expires_at=now + timedelta(seconds=120),
        )
        repo.add(action)
        repo.update_status("test-uuid-2", ActionStatus.EXPIRED)
        row = repo.get("test-uuid-2")
        assert row.status == "EXPIRED"

    def test_list_filter_by_status(self, db_session):
        from datetime import UTC, datetime, timedelta

        from app.repositories.mitigations import MitigationRepository
        from app.schemas.mitigation import ActionStatus, ActionType, MitigationAction

        repo = MitigationRepository(db_session)
        now = datetime.now(UTC)
        for i, (aid, status) in enumerate([
            ("id-a", ActionStatus.ACTIVE),
            ("id-b", ActionStatus.EXPIRED),
        ]):
            repo.add(MitigationAction(
                id=aid, action_type=ActionType.RATE_LIMIT, status=status,
                target=f"10.0.0.{i}", parameters={}, risk_level="MEDIUM",
                reason="test", created_at=now, expires_at=now + timedelta(seconds=60),
            ))
        active = repo.list(status=ActionStatus.ACTIVE)
        assert len(active) == 1
        assert active[0].id == "id-a"


class TestAuditRepository:
    def test_add_and_list(self, db_session):
        from datetime import UTC, datetime

        from app.repositories.audit import AuditRepository
        from app.schemas.mitigation import AuditRecord

        repo = AuditRepository(db_session)
        import uuid
        record = AuditRecord(
            id=str(uuid.uuid4()),
            timestamp=datetime.now(UTC),
            actor="controller",
            event_type="ACTION_APPLIED",
            details={"target": "1.2.3.4"},
            action_id=None,
        )
        repo.add(record)
        rows = repo.list()
        assert len(rows) == 1
        assert rows[0].event_type == "ACTION_APPLIED"


# ---------------------------------------------------------------------------
# Demo/protection endpoint tests
# ---------------------------------------------------------------------------


class TestDemoProtectionEndpoint:
    def test_get_protection_default(self, client):
        r = client.get("/api/v1/demo/protection")
        assert r.status_code == 200
        assert "protection_enabled" in r.json()

    def test_set_protection_false(self, client):
        r = client.post("/api/v1/demo/protection", json={"enabled": False})
        assert r.status_code == 200
        assert r.json()["protection_enabled"] is False

    def test_set_protection_true(self, client):
        r = client.post("/api/v1/demo/protection", json={"enabled": True})
        assert r.status_code == 200
        assert r.json()["protection_enabled"] is True
