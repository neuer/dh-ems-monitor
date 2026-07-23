from __future__ import annotations

import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


class SpecClosureTests(unittest.TestCase):
    def test_v14_is_the_confirmed_active_baseline(self) -> None:
        self.assertIn("v1.4（已确认开发基线）", read("docs/PRD.md"))
        for path in (
            "AGENTS.md",
            "CLAUDE.md",
            "TASKS.md",
            "openapi.yaml",
            "schema.sql",
        ):
            self.assertNotRegex(read(path), r"PRD\s*v1\.3")

    def test_authoritative_inputs_are_registered(self) -> None:
        vendor_pdf = ROOT / "docs/共济基础设施监控数据接入标准V2.23.pdf"
        self.assertGreater(vendor_pdf.stat().st_size, 500_000)
        agents = read("AGENTS.md")
        self.assertIn(vendor_pdf.name, agents)
        self.assertIn("BLOCKED_UI_PROTOTYPE", read("docs/READINESS.md"))

    def test_ems_push_ack_uses_v223_envelope(self) -> None:
        expected = '{"error_code":0,"error_msg":"ok","data":{"status":true}}'
        for path in ("AGENTS.md", "CLAUDE.md", "TASKS.md"):
            text = read(path).replace(" ", "")
            self.assertIn(expected, text)

    def test_platform_api_covers_v14_commands(self) -> None:
        openapi = read("openapi.yaml")
        for path in (
            "/api/v1/notify/test:",
            "/api/v1/system/backfill:",
            "/api/v1/system/initialize:",
        ):
            self.assertIn(path, openapi)
        self.assertIn("dedup_parent_guid:", openapi)

    def test_alarm_schema_can_store_lifecycle_messages_before_occurrence(self) -> None:
        schema = read("schema.sql")
        self.assertIn("occurred        boolean NOT NULL DEFAULT false", schema)
        self.assertNotIn("level           smallint NOT NULL", schema)
        self.assertNotIn("event_time      timestamptz NOT NULL", schema)
        self.assertIn("WHERE occurred AND NOT recovered", schema)

    def test_a13_development_and_release_gates_are_distinct(self) -> None:
        dev_spec = read("docs/DEV-SPEC.md")
        tasks = read("TASKS.md")
        self.assertIn("A13-smoke", dev_spec)
        self.assertIn("A13-soak", dev_spec)
        self.assertIn("A13-soak 不属于目标模式完成条件", tasks)
        self.assertIn("MOCK_POINTS=10000", dev_spec)

    def test_compose_host_ports_and_mock_scale_are_overridable(self) -> None:
        compose = read("deploy/docker-compose.dev.yml")
        for token in (
            "${DB_PORT:-25432}:5432",
            "${REDIS_PORT:-26379}:6379",
            "${MOCK_EMS_PORT:-29000}:9000",
            "${API_PORT:-28000}:8000",
            "${COLLECTOR_RECV_PORT:-28800}:8800",
            "${FRONTEND_PORT:-25173}:5173",
            "MOCK_DEVICES: ${MOCK_DEVICES:-128}",
            "MOCK_POINTS: ${MOCK_POINTS:-0}",
        ):
            self.assertIn(token, compose)

    def test_security_boundaries_are_implementation_ready(self) -> None:
        dev_spec = read("docs/DEV-SPEC.md")
        self.assertIn("应用层强制校验", dev_spec)
        self.assertIn("DNS 重绑定", dev_spec)
        self.assertIn("禁止跟随重定向", dev_spec)

    def test_unattended_control_plane_exists(self) -> None:
        for path in (
            "docs/AUTOPILOT.md",
            "docs/PROGRESS.md",
            "docs/READINESS.md",
            "scripts/preflight.py",
            "scripts/verify_spec.py",
        ):
            self.assertTrue((ROOT / path).is_file(), path)
        tasks = read("TASKS.md")
        self.assertIn("requirements.lock", tasks)
        self.assertIn("package-lock.json", tasks)

    def test_document_inventory_matches_current_contract(self) -> None:
        self.assertIn("20 表", read("README.md"))
        self.assertIn("§9.1 八项", read("TASKS.md"))
        self.assertIsNone(re.search(r"§9\.1 七项", read("TASKS.md")))


if __name__ == "__main__":
    unittest.main()
