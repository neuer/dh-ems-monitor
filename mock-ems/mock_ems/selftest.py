"""Deterministic Sprint 1 acceptance report for the Mock EMS."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import Any

from httpx import ASGITransport, AsyncClient

from mock_ems.application import ServerConfig, create_app
from mock_ems.protocol import PROTOCOL_VERSION
from mock_ems.push import ACK
from mock_ems.topology import MockConfig, build_topology


@dataclass(slots=True)
class SelftestClock:
    value: float = 1_700_000_000.0

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


async def run_selftest() -> dict[str, Any]:
    """Run session, backfill, variant, push, and control acceptance."""

    clock = SelftestClock()
    tokens = iter(f"selftest-token-{index}" for index in range(1, 20))
    topology = build_topology(MockConfig(device_count=3), seed=17)
    deliveries: list[tuple[str, dict[str, Any]]] = []
    data_ready = asyncio.Event()
    alarm_ready = asyncio.Event()

    async def deliver(
        url: str,
        payload: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        deliveries.append((url, payload))
        if url.endswith("/north/online_data_push"):
            data_pages = [
                item
                for item_url, item in deliveries
                if item_url.endswith("/north/online_data_push")
            ]
            if len(data_pages) >= 2:
                data_ready.set()
        if url.endswith("/north/online_alarm_push"):
            alarm_items = payload["data"].get(
                "alarm",
                payload["data"].get("alarms", []),
            )
            if any(
                item["event_alarm"]["content"] == "Sprint 1 自测告警"
                for item in alarm_items
            ):
                alarm_ready.set()
        return ACK

    app = create_app(
        config=ServerConfig(
            heartbeat_timeout_s=30,
            push_interval_s=0.01,
            push_page_devices=2,
            push_max_pending_alarms=1_000,
            push_allowed_hosts=frozenset({"collector"}),
        ),
        topology=topology,
        telemetry_clock=clock,
        session_clock=clock,
        control_clock=clock,
        token_factory=lambda: next(tokens),
        push_delivery=deliver,
    )
    async with (
        app.router.lifespan_context(app),
        AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://mock-selftest",
        ) as client,
    ):
        initial_state = (await client.get("/mock/state")).json()

        expired_token = await _login(client)
        clock.advance(30)
        timeout_code = (
            await _north(client, "/north/heart", {}, expired_token)
        )["error_code"]
        invalid_after_timeout = (
            await _north(client, "/north/heart", {}, expired_token)
        )["error_code"]

        kicked_token = await _login(client)
        active_token = await _login(client)
        kickout_code = (
            await _north(client, "/north/heart", {}, kicked_token)
        )["error_code"]

        point_id = topology.points[0].resource_id
        device_id = topology.devices[0].resource_id
        offline_base = {
            "start": int(clock()),
            "end": int(clock()) + 300,
            "resource_ids": [point_id],
            "interval": "five",
        }
        too_many_points = (
            await _north(
                client,
                "/north/offline_value",
                {**offline_base, "resource_ids": [point_id] * 101},
                active_token,
            )
        )["error_code"]
        too_long_range = (
            await _north(
                client,
                "/north/offline_value",
                {**offline_base, "end": int(clock()) + 86_401},
                active_token,
            )
        )["error_code"]
        bad_interval = (
            await _north(
                client,
                "/north/offline_value",
                {**offline_base, "interval": "one"},
                active_token,
            )
        )["error_code"]

        variant = {
            "page_key": "page_num",
            "alarms_key": "alarm",
            "spot_req_key": "resource_id",
        }
        await _control(client, "schema_variant", variant)
        old_spot_key_code = (
            await _north(
                client,
                "/north/get_spot_list",
                {"resource_ids": [device_id]},
                active_token,
            )
        )["error_code"]
        new_spot_key_code = (
            await _north(
                client,
                "/north/get_spot_list",
                {"resource_id": [device_id]},
                active_token,
            )
        )["error_code"]

        await _north(
            client,
            "/north/online_data_subscribe",
            {"subscribe": True},
            active_token,
        )
        await _north(
            client,
            "/north/online_alarm_subscribe",
            {"subscribe": True},
            active_token,
        )
        await asyncio.wait_for(data_ready.wait(), timeout=2)
        first_data_pages = [
            payload
            for url, payload in deliveries
            if url.endswith("/north/online_data_push")
        ][:2]

        await _control(
            client,
            "trigger_alarm",
            {
                "point_id": point_id,
                "level": 1,
                "content": "Sprint 1 自测告警",
            },
        )
        await asyncio.wait_for(alarm_ready.wait(), timeout=2)
        alarm_payloads = [
            payload
            for url, payload in deliveries
            if url.endswith("/north/online_alarm_push")
        ]
        selftest_alarms = [
            alarm
            for payload in alarm_payloads
            for alarm in payload["data"].get(
                "alarm",
                payload["data"].get("alarms", []),
            )
            if alarm["event_alarm"]["content"] == "Sprint 1 自测告警"
        ]

        control_commands = (
            ("set_value", {"point_id": point_id, "value": 238.6}),
            (
                "trigger_alarm",
                {"point_id": point_id, "level": 1},
            ),
            (
                "flap",
                {
                    "point_id": point_id,
                    "times_per_min": 10,
                    "duration_s": 60,
                },
            ),
            ("storm", {"per_min": 60, "duration_s": 180}),
            (
                "device_offline",
                {"device_id": device_id, "duration_s": 300},
            ),
            ("drop_recovery", {"enabled": True}),
            ("latency", {"ms": 0}),
            ("schema_variant", variant),
            ("token_expire", {}),
            ("disconnect", {"duration_s": 120}),
            ("reset", {}),
        )
        control_results = [
            await _control(client, command, body)
            for command, body in control_commands
        ]
        final_state = (await client.get("/mock/state")).json()
        expired_token_code = (
            await _north(client, "/north/heart", {}, active_token)
        )["error_code"]
        reset_token = await _login(client)
        resource_ids_code = (
            await _north(
                client,
                "/north/get_spot_list",
                {"resource_ids": [device_id]},
                reset_token,
            )
        )["error_code"]
        resource_id_code = (
            await _north(
                client,
                "/north/get_spot_list",
                {"resource_id": [device_id]},
                reset_token,
            )
        )["error_code"]

    report: dict[str, Any] = {
        "heartbeat_expiry": {
            "timeout_code": timeout_code,
            "invalid_after_timeout_code": invalid_after_timeout,
        },
        "kickout_code": kickout_code,
        "offline_value_rejections": {
            "too_many_points": too_many_points,
            "too_long_range": too_long_range,
            "bad_interval": bad_interval,
        },
        "schema_variant": {
            "old_spot_key_code": old_spot_key_code,
            "new_spot_key_code": new_spot_key_code,
            "data_page_key": _variant_key(
                first_data_pages[0]["data"],
                "page_size",
                "page_num",
            ),
            "alarm_list_key": _variant_key(
                alarm_payloads[-1]["data"],
                "alarms",
                "alarm",
            ),
        },
        "flow": {
            "data_pages": len(first_data_pages),
            "devices": sum(
                len(page["data"]["devices"])
                for page in first_data_pages
            ),
            "alarm_messages": len(selftest_alarms),
            "alarm_level": selftest_alarms[0]["event_alarm"][
                "event_level"
            ],
            "alarm_content": selftest_alarms[0]["event_alarm"]["content"],
        },
        "controls": {
            "passed": sum(
                result == {"ok": True} for result in control_results
            ),
            "reset_to_initial": final_state == initial_state,
        },
        "reset_checks": {
            "expired_token_code": expired_token_code,
            "resource_ids_code": resource_ids_code,
            "resource_id_code": resource_id_code,
        },
    }
    report["ok"] = _report_is_success(report)
    return report


async def _login(client: AsyncClient) -> str:
    result = await _north(
        client,
        "/north/login",
        {
            "ip": "collector",
            "port": "8800",
            "username": "admin",
            "password": "mockpass",
        },
        token=None,
    )
    if result["error_code"] != 0:
        raise RuntimeError(f"selftest login failed: {result}")
    return result["data"]["token"]


async def _north(
    client: AsyncClient,
    path: str,
    data: dict[str, Any],
    token: str | None,
) -> dict[str, Any]:
    headers = {} if token is None else {"token": token}
    response = await client.post(
        path,
        headers=headers,
        json={"version": PROTOCOL_VERSION, "data": data},
    )
    response.raise_for_status()
    result = response.json()
    if not isinstance(result, dict):
        raise RuntimeError(f"selftest received invalid envelope: {result}")
    return result


async def _control(
    client: AsyncClient,
    command: str,
    body: dict[str, Any],
) -> dict[str, Any]:
    response = await client.post(f"/mock/{command}", json=body)
    response.raise_for_status()
    result = response.json()
    if result != {"ok": True}:
        raise RuntimeError(f"selftest control {command} failed: {result}")
    return result


def _variant_key(
    data: dict[str, Any],
    first: str,
    second: str,
) -> str:
    keys = [key for key in (first, second) if key in data]
    if len(keys) != 1:
        raise RuntimeError(f"selftest variant key is ambiguous: {data}")
    return keys[0]


def _report_is_success(report: dict[str, Any]) -> bool:
    return (
        report["heartbeat_expiry"]
        == {"timeout_code": 106, "invalid_after_timeout_code": 2}
        and report["kickout_code"] == 2
        and report["offline_value_rejections"]
        == {
            "too_many_points": 1,
            "too_long_range": 102,
            "bad_interval": 1,
        }
        and report["schema_variant"]
        == {
            "old_spot_key_code": 1,
            "new_spot_key_code": 0,
            "data_page_key": "page_num",
            "alarm_list_key": "alarm",
        }
        and report["flow"]
        == {
            "data_pages": 2,
            "devices": 3,
            "alarm_messages": 1,
            "alarm_level": "1",
            "alarm_content": "Sprint 1 自测告警",
        }
        and report["controls"]
        == {"passed": 11, "reset_to_initial": True}
        and report["reset_checks"]
        == {
            "expired_token_code": 2,
            "resource_ids_code": 0,
            "resource_id_code": 0,
        }
    )


def main() -> None:
    report = asyncio.run(run_selftest())
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    if not report["ok"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
