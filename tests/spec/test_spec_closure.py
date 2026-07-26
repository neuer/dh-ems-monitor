from __future__ import annotations

import hashlib
import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


class SpecClosureTests(unittest.TestCase):
    def test_v15_is_the_confirmed_active_baseline(self) -> None:
        self.assertIn("v1.5（已确认开发基线）", read("docs/PRD.md"))
        for path in (
            "AGENTS.md",
            "CLAUDE.md",
            "TASKS.md",
            "openapi.yaml",
            "schema.sql",
        ):
            self.assertNotRegex(read(path), r"PRD\s*v1\.[34]")

    def test_authoritative_inputs_are_registered(self) -> None:
        vendor_pdf = ROOT / "docs/共济基础设施监控数据接入标准V2.23.pdf"
        self.assertGreater(vendor_pdf.stat().st_size, 500_000)
        agents = read("AGENTS.md")
        self.assertIn(vendor_pdf.name, agents)
        self.assertIn("design_handoff_dcim_monitoring", agents)
        self.assertIn("UI handoff", read("docs/READINESS.md"))

    def test_ems_push_ack_uses_v223_envelope(self) -> None:
        expected = '{"error_code":0,"error_msg":"ok","data":{"status":true}}'
        for path in ("AGENTS.md", "CLAUDE.md", "TASKS.md"):
            text = read(path).replace(" ", "")
            self.assertIn(expected, text)

    def test_platform_api_covers_v15_commands(self) -> None:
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

    def test_platform_alarm_recovery_source_is_in_contract(self) -> None:
        openapi = read("openapi.yaml")
        schema = read("schema.sql")
        self.assertIn(
            "recover_source: { type: string, nullable: true, enum: [ems, reconcile, platform] }",
            openapi,
        )
        self.assertIn("-- ems | reconcile | platform", schema)

    def test_authentication_contract_is_fail_closed_and_password_safe(self) -> None:
        openapi = read("openapi.yaml")
        dev_spec = read("docs/DEV-SPEC.md")
        requirements = read("backend/requirements.txt")
        self.assertIn("password: { type: string, writeOnly: true", openapi)
        self.assertIn("JWT（HS256）", dev_spec)
        self.assertIn("dcm:auth:failures:", dev_spec)
        self.assertIn("dcm:auth:pending:", dev_spec)
        self.assertIn("第 5 次", dev_spec)
        self.assertIn("15min", dev_spec)
        self.assertIn("ldaps://", dev_spec)
        self.assertIn("result=49", dev_spec)
        self.assertIn("input / ctx", dev_spec)
        self.assertIn("MOCK_AD=0", dev_spec)
        self.assertIn("PyJWT", requirements)

    def test_asset_and_timeseries_contract_is_bounded_and_read_only(self) -> None:
        openapi = read("openapi.yaml")
        dev_spec = read("docs/DEV-SPEC.md")
        self.assertIn("data_stale:", openapi)
        self.assertIn("≤365d 1h", openapi)
        self.assertIn("[start,end)", openapi)
        self.assertIn("ValidationIssue", openapi)
        self.assertIn("dcm:realtime:points", dev_spec)
        self.assertIn("cagg_5m / cagg_1h", dev_spec)
        self.assertIn("UNION ALL", dev_spec)
        self.assertIn("刷新 `cagg_5m` / `cagg_1h`", dev_spec)
        self.assertIn("不产生任何 EMS 写能力", dev_spec)
        self.assertIn("DeviceSummary:", openapi)
        self.assertIn(
            "required: [summary, items]",
            openapi,
        )
        self.assertIn(
            "required: [devices, online, offline, point_count, active_alarms]",
            openapi,
        )

    def test_websocket_contract_is_authenticated_bounded_and_visible(self) -> None:
        openapi = read("openapi.yaml")
        dev_spec = read("docs/DEV-SPEC.md")
        self.assertIn('{"token":"<JWT>"}', openapi)
        self.assertIn("token 禁止放 query string", openapi)
        self.assertIn("dcm:ws:events", dev_spec)
        self.assertIn("全局最多 500", dev_spec)
        self.assertIn("关闭 1013", dev_spec)
        self.assertIn("关闭全部已订阅客户端 1012", dev_spec)
        self.assertIn("REST 取得快照", dev_spec)
        self.assertIn('{"type":"ready","sub":[', dev_spec)
        self.assertIn("先提交订阅并等 ready", dev_spec)
        self.assertIn("Redis `subscribe` 确认帧", dev_spec)

    def test_overview_contract_carries_snapshot_and_subsystem_identity(self) -> None:
        openapi = read("openapi.yaml")
        self.assertIn(
            "required: [generated_at, alarm_by_level, devices, subsystems, link",
            openapi,
        )
        self.assertIn("SubsystemHealth:", openapi)
        self.assertIn(
            "required: [name, en, abbr, health, devices, online, active_alarms]",
            openapi,
        )
        self.assertIn(
            "required: [ts, '1', '2', '3', '4', '5', total]",
            openapi,
        )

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
        self.assertIn("25 表", read("README.md"))
        self.assertIn("40 路径 / 65 schema", read("README.md"))
        self.assertIn("§9.1 八项", read("TASKS.md"))
        self.assertIsNone(re.search(r"§9\.1 七项", read("TASKS.md")))

    def test_agent_instruction_mirrors_do_not_drift(self) -> None:
        agents = read("AGENTS.md").splitlines()
        claude = read("CLAUDE.md").splitlines()
        self.assertEqual(agents[1:], claude[1:])

    def test_ui_handoff_files_are_preserved_byte_for_byte(self) -> None:
        handoff = ROOT / "docs/design_handoff_dcim_monitoring"
        expected = {
            "README.md": "fb580cd956a55895e2fa9f1c7ffb8fe86b77bc7744197b604f8bea9de061dd9d",
            "SPEC_DATA_AND_API.md": "9d36a75cc25d1285581f5b75bfa0940055c581fca49f006b72d1be7897898b2a",
            "support.js": "c60c49083997f51a592df118c0068475337afd20b8cfd8e1cd9d5eb0c7e254f6",
            "监控预警系统.dc.html": "2006dd5ff95b0b77ca08a5a179caad9f5dac4be49d8fc537278c0723d1c7253e",
        }
        for name, digest in expected.items():
            payload = (handoff / name).read_bytes()
            self.assertEqual(hashlib.sha256(payload).hexdigest(), digest, name)

    def test_ui_handoff_replaces_the_missing_single_file_baseline(self) -> None:
        for path in (
            "AGENTS.md",
            "CLAUDE.md",
            "TASKS.md",
            "README.md",
            "docs/DEV-SPEC.md",
            "docs/READINESS.md",
            "scripts/preflight.py",
        ):
            text = read(path)
            self.assertIn("design_handoff_dcim_monitoring", text, path)
            self.assertNotIn("docs/ui-prototype.html", text, path)
        readiness = read("docs/READINESS.md")
        self.assertNotIn("BLOCKED_UI_PROTOTYPE", readiness)
        self.assertIn("UI handoff", readiness)

    def test_ui_scope_mapping_protects_fidelity_and_phase_one_read_only(self) -> None:
        baseline = read("docs/UI_BASELINE.md")
        for token in (
            "DESIGN_FIDELITY_LOCK",
            "UI_BEHAVIOR_SOURCE",
            "PRD_SCOPE_WINS",
            "bigscreen",
            "mobile",
            "/north/set_event_rules",
            "/north/setting",
        ):
            self.assertIn(token, baseline)

    def test_phase_one_includes_mobile_and_bigscreen(self) -> None:
        prd = read("docs/PRD.md")
        baseline = read("docs/UI_BASELINE.md")
        tasks = read("TASKS.md")
        dev_spec = read("docs/DEV-SPEC.md")

        self.assertIn("D4 | 展示形态 | 桌面运维端 + 1920×1080 监控大屏", prd)
        self.assertIn("D13 | 移动端 | 纳入原型移动端值守子集", prd)
        self.assertIn("| `bigscreen` 监控大屏 | 一期实现 |", baseline)
        self.assertIn("| `mobile` 六个移动视图 | 一期实现 |", baseline)
        self.assertIn("T3-08 移动端", tasks)
        self.assertIn("T6-04 监控大屏", tasks)
        self.assertIn("pull-to-refresh", tasks)
        self.assertIn("min(vw/1920, vh/1080)", dev_spec)
        self.assertIn("| A14 | mobile / bigscreen", prd)
        self.assertIn("A14", dev_spec)

        for path in (
            "AGENTS.md",
            "CLAUDE.md",
            "TASKS.md",
            "README.md",
            "docs/DEV-SPEC.md",
            "docs/UI_BASELINE.md",
            "docs/READINESS.md",
        ):
            text = read(path)
            self.assertNotIn("不做 mobile / bigscreen", text, path)
            self.assertNotIn("mobile / bigscreen / EMS 写功能保留原件但不进入一期", text, path)

    def test_mobile_and_bigscreen_acceptance_preserves_ems_read_only_boundary(self) -> None:
        baseline = read("docs/UI_BASELINE.md")
        tasks = read("TASKS.md")
        for viewport in ("393×852", "430×932", "1920×1080"):
            self.assertIn(viewport, baseline)
            self.assertIn(viewport, tasks)
        for token in ("/north/set_event_rules", "/north/setting"):
            self.assertIn(token, baseline)
            self.assertIn(token, tasks)
        self.assertIn("一期绝不写 EMS", tasks)
        self.assertIn("mobile + bigscreen 已进入一期", read("docs/READINESS.md"))


if __name__ == "__main__":
    unittest.main()
