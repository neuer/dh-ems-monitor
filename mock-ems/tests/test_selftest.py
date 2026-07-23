from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

from mock_ems.selftest import run_selftest


ROOT = Path(__file__).resolve().parents[2]


def test_selftest_covers_required_session_and_protocol_failures() -> None:
    report = asyncio.run(run_selftest())

    assert report["ok"] is True
    assert report["heartbeat_expiry"] == {
        "timeout_code": 106,
        "invalid_after_timeout_code": 2,
    }
    assert report["kickout_code"] == 2
    assert report["offline_value_rejections"] == {
        "too_many_points": 1,
        "too_long_range": 102,
        "bad_interval": 1,
    }
    assert report["schema_variant"] == {
        "old_spot_key_code": 1,
        "new_spot_key_code": 0,
        "data_page_key": "page_num",
        "alarm_list_key": "alarm",
    }
    assert report["reset_checks"] == {
        "expired_token_code": 2,
        "resource_ids_code": 0,
        "resource_id_code": 0,
    }


def test_selftest_demonstrates_sprint_one_flow_and_all_controls() -> None:
    report = asyncio.run(run_selftest())

    assert report["flow"] == {
        "data_pages": 2,
        "devices": 3,
        "alarm_messages": 1,
        "alarm_level": "1",
        "alarm_content": "Sprint 1 自测告警",
    }
    assert report["controls"] == {
        "passed": 11,
        "reset_to_initial": True,
    }


def test_selftest_module_is_an_executable_json_report() -> None:
    environment = {
        **os.environ,
        "PYTHONPATH": str(ROOT / "mock-ems"),
    }
    result = subprocess.run(
        [sys.executable, "-m", "mock_ems.selftest"],
        cwd=ROOT,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )

    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["ok"] is True
    assert report["flow"]["data_pages"] == 2
    assert report["controls"]["passed"] == 11


def test_makefile_exposes_the_mock_selftest_entrypoint() -> None:
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    assert "mock-selftest:" in makefile
    assert "-m mock_ems.selftest" in makefile


def test_selftest_uses_the_application_lifespan_push_loop() -> None:
    source = (
        ROOT / "mock-ems" / "mock_ems" / "selftest.py"
    ).read_text(encoding="utf-8")
    assert "lifespan_context" in source
    assert ".push.push_once" not in source
