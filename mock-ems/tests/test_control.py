from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from typing import Any

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from mock_ems.application import ServerConfig, create_app
from mock_ems.control import FaultState
from mock_ems.protocol import PROTOCOL_VERSION
from mock_ems.push import ACK, PendingOverflowError
from mock_ems.topology import Device, EventRule, Point, Topology


@dataclass
class FakeClock:
    value: float = 1_700_000_000.0

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


def _topology() -> Topology:
    device = Device(
        resource_id="device-1",
        name="测试设备",
        device_type="virtual",
        parent_id="room-1",
        location="project_root/room-1/",
    )
    point = Point(
        resource_id="point-1",
        name="测试测点",
        spot_type="1",
        parent_id=device.resource_id,
        unit="V",
        mapper="",
        baseline=10,
        amplitude=0,
        normal_value=0,
        rules=(),
        filter_raw="filter=DefFilter;max=100;min=0;times=2",
        period_s=300,
        phase=0,
        flip_interval_s=600,
        flip_phase_s=0,
        noise_seed="control",
    )
    return Topology(
        spaces=(),
        devices=(device,),
        points=(point,),
        _points_by_device={device.resource_id: (point,)},
    )


def _rule_topology() -> Topology:
    topology = _topology()
    point = replace(
        topology.points[0],
        baseline=0,
        rules=(
            EventRule(
                rule_id="control-rule",
                operator=">",
                operand=5,
                restore_operator="<",
                restore_operand=3,
                level=1,
                content="规则越限",
            ),
        ),
    )
    return Topology(
        spaces=(),
        devices=topology.devices,
        points=(point,),
        _points_by_device={"device-1": (point,)},
    )


@pytest_asyncio.fixture
async def control_client(
) -> AsyncIterator[tuple[AsyncClient, FakeClock]]:
    clock = FakeClock()
    app = create_app(
        config=ServerConfig(
            username="admin",
            password="mockpass",
            heartbeat_timeout_s=300,
            push_interval_s=3_600,
            push_max_pending_alarms=100,
            push_allowed_hosts=frozenset({"collector"}),
        ),
        topology=_topology(),
        telemetry_clock=clock,
        session_clock=clock,
        control_clock=clock,
        token_factory=lambda: "control-token",
        push_delivery=lambda _url, _payload, _headers=None: _ack(),
    )
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://mock",
    ) as client:
        client.app = app
        yield client, clock


async def _ack() -> dict[str, Any]:
    return ACK


def test_fault_alarm_queue_is_bounded_and_schedules_resume(
) -> None:
    clock = FakeClock()
    faults = FaultState(
        topology=_topology(),
        clock=clock,
        max_queued_alarms=2,
    )
    faults.trigger_alarm(
        point_id="point-1",
        level=2,
        content="one",
        event_time=int(clock()),
    )
    faults.trigger_alarm(
        point_id="point-1",
        level=2,
        content="two",
        event_time=int(clock()),
    )
    with pytest.raises(ValueError, match="capacity"):
        faults.trigger_alarm(
            point_id="point-1",
            level=2,
            content="three",
            event_time=int(clock()),
        )
    faults.consume_transitions(2)

    faults.storm(per_min=60, duration_s=10, event_time=int(clock()))
    clock.advance(10)
    assert len(faults.collect_transitions(event_time=int(clock()))) == 2
    faults.consume_transitions(2)
    assert len(faults.collect_transitions(event_time=int(clock()))) == 2


def test_flap_and_storm_rates_have_exact_duration_counts() -> None:
    clock = FakeClock()
    flap = FaultState(topology=_topology(), clock=clock)
    flap.flap(
        point_id="point-1",
        times_per_min=2,
        duration_s=60,
        event_time=int(clock()),
    )
    clock.advance(60)
    transitions = flap.collect_transitions(event_time=int(clock()))
    assert [item.msg_type for item in transitions] == [0, 1, 0, 1]
    assert transitions[0].guid == transitions[1].guid
    assert transitions[2].guid == transitions[3].guid
    assert flap.state()["flaps"] == []

    storm = FaultState(topology=_topology(), clock=clock)
    storm.storm(
        per_min=60,
        duration_s=3,
        event_time=int(clock()),
    )
    clock.advance(3)
    storm_events = storm.collect_transitions(event_time=int(clock()))
    assert len(storm_events) == 3
    assert len({item.guid for item in storm_events}) == 3
    assert storm.state()["storms"] == []

    high_rate_flap = FaultState(topology=_topology(), clock=clock)
    high_rate_flap.flap(
        point_id="point-1",
        times_per_min=600,
        duration_s=1,
        event_time=int(clock()),
    )
    clock.advance(1)
    high_rate_transitions = high_rate_flap.collect_transitions(
        event_time=int(clock())
    )
    assert len(
        [item for item in high_rate_transitions if item.msg_type == 0]
    ) == 10
    assert len(
        [item for item in high_rate_transitions if item.msg_type == 1]
    ) == 10

    high_rate_storm = FaultState(topology=_topology(), clock=clock)
    high_rate_storm.storm(
        per_min=3_600,
        duration_s=1,
        event_time=int(clock()),
    )
    clock.advance(1)
    high_rate_events = high_rate_storm.collect_transitions(
        event_time=int(clock())
    )
    assert len(high_rate_events) == 60


async def _login_and_subscribe(
    client: AsyncClient,
    *,
    data: bool = False,
    alarm: bool = False,
) -> str:
    login = await client.post(
        "/north/login",
        json={
            "version": PROTOCOL_VERSION,
            "data": {
                "ip": "collector",
                "port": "8800",
                "username": "admin",
                "password": "mockpass",
            },
        },
    )
    assert login.status_code == 200
    token = login.json()["data"]["token"]
    if data:
        result = await client.post(
            "/north/online_data_subscribe",
            headers={"token": token},
            json={
                "version": PROTOCOL_VERSION,
                "data": {"subscribe": True},
            },
        )
        assert result.json()["error_code"] == 0
    if alarm:
        result = await client.post(
            "/north/online_alarm_subscribe",
            headers={"token": token},
            json={
                "version": PROTOCOL_VERSION,
                "data": {"subscribe": True},
            },
        )
        assert result.json()["error_code"] == 0
    return token


@pytest.mark.asyncio
async def test_all_eleven_commands_are_available_and_reset_state(
    control_client: tuple[AsyncClient, FakeClock],
) -> None:
    client, _clock = control_client
    initial = (await client.get("/mock/state")).json()
    assert initial == {
        "values": {},
        "triggered_alarms": 0,
        "flaps": [],
        "storms": [],
        "offline_devices": {},
        "disconnect_remaining_s": 0,
        "drop_recovery": False,
        "latency_ms": 0,
        "schema_variant": {
            "page_key": "page_size",
            "alarms_key": "alarms",
            "spot_req_key": "resource_ids",
        },
    }

    commands = (
        ("set_value", {"point_id": "point-1", "value": 238.6}),
        (
            "trigger_alarm",
            {"point_id": "point-1", "level": 1, "content": "手工测试"},
        ),
        (
            "flap",
            {"point_id": "point-1", "times_per_min": 10, "duration_s": 60},
        ),
        ("storm", {"per_min": 60, "duration_s": 180}),
        (
            "device_offline",
            {"device_id": "device-1", "duration_s": 300},
        ),
        ("disconnect", {"duration_s": 120}),
        ("drop_recovery", {"enabled": True}),
        ("token_expire", {}),
        ("latency", {"ms": 500}),
        (
            "schema_variant",
            {
                "page_key": "page_num",
                "alarms_key": "alarm",
                "spot_req_key": "resource_id",
            },
        ),
    )
    for command, body in commands:
        response = await client.post(f"/mock/{command}", json=body)
        assert response.status_code == 200
        assert response.json() == {"ok": True}

    state = (await client.get("/mock/state")).json()
    assert state["values"] == {"point-1": 238.6}
    assert state["triggered_alarms"] == 1
    assert len(state["flaps"]) == 1
    assert len(state["storms"]) == 1
    assert state["offline_devices"] == {"device-1": 300}
    assert state["disconnect_remaining_s"] == 120
    assert state["drop_recovery"] is True
    assert state["latency_ms"] == 500
    assert state["schema_variant"] == {
        "page_key": "page_num",
        "alarms_key": "alarm",
        "spot_req_key": "resource_id",
    }

    reset = await client.post("/mock/reset", json={})
    assert reset.json() == {"ok": True}
    assert (await client.get("/mock/state")).json() == initial


@pytest.mark.parametrize(
    ("command", "body"),
    [
        ("set_value", {"point_id": "missing", "value": 1}),
        ("set_value", {"point_id": "point-1", "value": "Infinity"}),
        ("trigger_alarm", {"point_id": "point-1", "level": 0}),
        (
            "flap",
            {"point_id": "point-1", "times_per_min": 0, "duration_s": 1},
        ),
        ("storm", {"per_min": True, "duration_s": 1}),
        (
            "device_offline",
            {"device_id": "missing", "duration_s": 1},
        ),
        ("disconnect", {"duration_s": -1}),
        ("drop_recovery", {"enabled": 1}),
        ("token_expire", {"unexpected": True}),
        ("latency", {"ms": -1}),
        (
            "schema_variant",
            {
                "page_key": "other",
                "alarms_key": "alarms",
                "spot_req_key": "resource_ids",
            },
        ),
        ("reset", {"unexpected": True}),
    ],
)
@pytest.mark.asyncio
async def test_control_commands_fail_closed_on_invalid_input(
    control_client: tuple[AsyncClient, FakeClock],
    command: str,
    body: dict[str, Any],
) -> None:
    client, _clock = control_client
    before = (await client.get("/mock/state")).json()
    response = await client.post(f"/mock/{command}", json=body)
    assert response.status_code == 422
    assert (await client.get("/mock/state")).json() == before


@pytest.mark.asyncio
async def test_set_value_and_device_offline_change_data_push(
    control_client: tuple[AsyncClient, FakeClock],
) -> None:
    client, clock = control_client
    await _login_and_subscribe(client, data=True)
    assert (
        await client.post(
            "/mock/set_value",
            json={"point_id": "point-1", "value": 238.6},
        )
    ).json() == {"ok": True}
    service = client.app.state.mock_ems
    point_definition = service.topology.points[0]
    assert service.control.value_for(point_definition, clock() - 1) == 10
    assert service.control.value_for(point_definition, clock()) == 238.6
    assert (
        await client.post(
            "/mock/device_offline",
            json={"device_id": "device-1", "duration_s": 30},
        )
    ).json() == {"ok": True}

    payloads: list[dict[str, Any]] = []

    async def deliver(
        _url: str,
        payload: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        payloads.append(payload)
        return ACK

    await service.push.push_once(deliver, timestamp=int(clock()))
    device = payloads[0]["data"]["devices"][0]
    assert device == {
        "resource_id": "device-1",
        "status": 0,
        "points": None,
    }

    clock.advance(31)
    await service.push.push_once(deliver, timestamp=int(clock()))
    point = payloads[1]["data"]["devices"][0]["points"][0]
    assert point["real_value"] == "238.6"


@pytest.mark.asyncio
async def test_trigger_flap_storm_and_drop_recovery_drive_alarm_push(
    control_client: tuple[AsyncClient, FakeClock],
) -> None:
    client, clock = control_client
    await _login_and_subscribe(client, alarm=True)
    service = client.app.state.mock_ems
    payloads: list[dict[str, Any]] = []

    async def deliver(
        _url: str,
        payload: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        payloads.append(payload)
        return ACK

    await client.post(
        "/mock/trigger_alarm",
        json={"point_id": "point-1", "level": 1, "content": "指定告警"},
    )
    await service.push.push_once(deliver, timestamp=int(clock()))
    direct = payloads[-1]["data"]["alarms"][0]
    assert direct["resource_id"] == "point-1"
    assert direct["msg_type"] == 0
    assert direct["event_alarm"]["event_level"] == "1"
    assert direct["event_alarm"]["content"] == "指定告警"

    await client.post(
        "/mock/flap",
        json={"point_id": "point-1", "times_per_min": 2, "duration_s": 60},
    )
    await service.push.push_once(deliver, timestamp=int(clock()))
    flap_start = payloads[-1]["data"]["alarms"][0]
    assert flap_start["msg_type"] == 0
    clock.advance(15)
    await client.post("/mock/drop_recovery", json={"enabled": True})
    call_count = len(payloads)
    await service.push.push_once(deliver, timestamp=int(clock()))
    assert len(payloads) == call_count

    await client.post(
        "/mock/storm",
        json={"per_min": 60, "duration_s": 2},
    )
    await service.push.push_once(deliver, timestamp=int(clock()))
    first_storm = payloads[-1]["data"]["alarms"][0]
    clock.advance(1)
    await service.push.push_once(deliver, timestamp=int(clock()))
    second_storm = payloads[-1]["data"]["alarms"][0]
    assert first_storm["guid"] != second_storm["guid"]
    assert first_storm["event_alarm"]["content"] == "Mock 告警风暴"


@pytest.mark.asyncio
async def test_drop_recovery_also_suppresses_real_rule_recovery() -> None:
    clock = FakeClock()
    app = create_app(
        config=ServerConfig(
            heartbeat_timeout_s=300,
            push_interval_s=3_600,
            push_max_pending_alarms=10,
            push_allowed_hosts=frozenset({"collector"}),
        ),
        topology=_rule_topology(),
        telemetry_clock=clock,
        session_clock=clock,
        control_clock=clock,
        token_factory=lambda: "rule-token",
    )
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://mock",
    ) as client:
        client.app = app
        await _login_and_subscribe(client, alarm=True)
        await client.post(
            "/mock/set_value",
            json={"point_id": "point-1", "value": 10},
        )
        payloads: list[dict[str, Any]] = []

        async def deliver(
            _url: str,
            payload: dict[str, Any],
            headers: dict[str, str] | None = None,
        ) -> dict[str, Any]:
            payloads.append(payload)
            return ACK

        await app.state.mock_ems.push.push_once(
            deliver,
            timestamp=int(clock()),
        )
        assert payloads[-1]["data"]["alarms"][0]["msg_type"] == 0

        clock.advance(1)
        await client.post(
            "/mock/set_value",
            json={"point_id": "point-1", "value": 0},
        )
        await client.post("/mock/drop_recovery", json={"enabled": True})
        before = len(payloads)
        await app.state.mock_ems.push.push_once(
            deliver,
            timestamp=int(clock()),
        )
        assert len(payloads) == before
        assert [
            item["msg_type"]
            for item in app.state.mock_ems.push.alarm_history
        ] == [0, 1]


@pytest.mark.asyncio
async def test_disconnect_stops_north_requests_and_push_until_deadline(
    control_client: tuple[AsyncClient, FakeClock],
) -> None:
    client, clock = control_client
    await _login_and_subscribe(client, data=True)
    service = client.app.state.mock_ems
    await client.post("/mock/disconnect", json={"duration_s": 5})

    rejected = await client.post(
        "/north/login",
        json={"version": PROTOCOL_VERSION, "data": {}},
    )
    assert rejected.status_code == 503
    calls = 0

    async def deliver(
        _url: str,
        _payload: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return ACK

    await service.push.push_once(deliver, timestamp=int(clock()))
    assert calls == 0

    clock.advance(5)
    recovered = await client.post(
        "/north/heart",
        headers={"token": "control-token"},
        json={"version": PROTOCOL_VERSION, "data": {}},
    )
    assert recovered.status_code == 200
    assert recovered.json()["error_code"] == 0


@pytest.mark.asyncio
async def test_token_expire_returns_error_code_two(
    control_client: tuple[AsyncClient, FakeClock],
) -> None:
    client, _clock = control_client
    token = await _login_and_subscribe(client)
    assert (await client.post("/mock/token_expire", json={})).json() == {
        "ok": True
    }
    heart = await client.post(
        "/north/heart",
        headers={"token": token},
        json={"version": PROTOCOL_VERSION, "data": {}},
    )
    assert heart.json()["error_code"] == 2


@pytest.mark.asyncio
async def test_reset_preserves_a_still_valid_session(
    control_client: tuple[AsyncClient, FakeClock],
) -> None:
    client, _clock = control_client
    token = await _login_and_subscribe(client, data=True)
    await client.post(
        "/mock/set_value",
        json={"point_id": "point-1", "value": 99},
    )
    assert (await client.post("/mock/reset", json={})).json() == {"ok": True}
    heart = await client.post(
        "/north/heart",
        headers={"token": token},
        json={"version": PROTOCOL_VERSION, "data": {}},
    )
    assert heart.json()["error_code"] == 0


@pytest.mark.asyncio
async def test_latency_delays_north_response_and_push_delivery(
    control_client: tuple[AsyncClient, FakeClock],
) -> None:
    client, clock = control_client
    token = await _login_and_subscribe(client, data=True)
    await client.post("/mock/latency", json={"ms": 30})

    started = time.perf_counter()
    heart = await client.post(
        "/north/heart",
        headers={"token": token},
        json={"version": PROTOCOL_VERSION, "data": {}},
    )
    assert heart.json()["error_code"] == 0
    assert time.perf_counter() - started >= 0.02

    async def deliver(
        _url: str,
        _payload: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        return ACK

    started = time.perf_counter()
    await client.app.state.mock_ems.push.push_once(
        deliver,
        timestamp=int(clock()),
    )
    assert time.perf_counter() - started >= 0.02


@pytest.mark.parametrize("channel", ["data", "alarm", "both"])
@pytest.mark.parametrize("interrupt", ["token_expire", "relogin", "reset"])
@pytest.mark.asyncio
async def test_latency_window_rechecks_session_and_reset_generation(
    control_client: tuple[AsyncClient, FakeClock],
    channel: str,
    interrupt: str,
) -> None:
    client, clock = control_client
    await _login_and_subscribe(
        client,
        data=channel in {"data", "both"},
        alarm=channel in {"alarm", "both"},
    )
    if channel in {"alarm", "both"}:
        await client.post(
            "/mock/trigger_alarm",
            json={"point_id": "point-1", "level": 1},
        )
    await client.post("/mock/latency", json={"ms": 30})
    calls = 0

    async def deliver(
        _url: str,
        _payload: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return ACK

    push = asyncio.create_task(
        client.app.state.mock_ems.push.push_once(
            deliver,
            timestamp=int(clock()),
        )
    )
    await asyncio.sleep(0.005)
    if interrupt == "relogin":
        client.app.state.mock_ems.sessions.login(
            username="admin",
            receiver_host="collector",
            receiver_port=8800,
        )
    else:
        await client.post(f"/mock/{interrupt}", json={})
    await push
    assert calls == 0


@pytest.mark.parametrize("interrupt", ["token_expire", "relogin"])
@pytest.mark.asyncio
async def test_session_change_preserves_unacked_alarm_for_new_session(
    control_client: tuple[AsyncClient, FakeClock],
    interrupt: str,
) -> None:
    client, clock = control_client
    await _login_and_subscribe(client, alarm=True)
    await client.post(
        "/mock/trigger_alarm",
        json={"point_id": "point-1", "level": 1, "content": "必须保留"},
    )
    await client.post("/mock/latency", json={"ms": 30})
    payloads: list[dict[str, Any]] = []

    async def deliver(
        _url: str,
        payload: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        payloads.append(payload)
        return ACK

    service = client.app.state.mock_ems
    push = asyncio.create_task(
        service.push.push_once(deliver, timestamp=int(clock()))
    )
    await asyncio.sleep(0.005)
    if interrupt == "token_expire":
        await client.post("/mock/token_expire", json={})
        new_session = service.sessions.login(
            username="admin",
            receiver_host="collector",
            receiver_port=8800,
        )
    else:
        new_session = service.sessions.login(
            username="admin",
            receiver_host="collector",
            receiver_port=8800,
        )
    new_session.alarm_subscribed = True
    await push
    assert payloads == []

    service.control.latency_ms = 0
    await service.push.push_once(deliver, timestamp=int(clock()) + 10)
    alarms = payloads[0]["data"]["alarms"]
    assert len(alarms) == 1
    assert alarms[0]["event_alarm"]["content"] == "必须保留"


@pytest.mark.asyncio
async def test_schema_variant_switches_all_three_documented_keys(
    control_client: tuple[AsyncClient, FakeClock],
) -> None:
    client, clock = control_client
    token = await _login_and_subscribe(client, data=True, alarm=True)
    await client.post(
        "/mock/schema_variant",
        json={
            "page_key": "page_num",
            "alarms_key": "alarm",
            "spot_req_key": "resource_id",
        },
    )

    old_spot_key = await client.post(
        "/north/get_spot_list",
        headers={"token": token},
        json={
            "version": PROTOCOL_VERSION,
            "data": {"resource_ids": ["device-1"]},
        },
    )
    assert old_spot_key.json()["error_code"] == 1
    new_spot_key = await client.post(
        "/north/get_spot_list",
        headers={"token": token},
        json={
            "version": PROTOCOL_VERSION,
            "data": {"resource_id": ["device-1"]},
        },
    )
    assert new_spot_key.json()["error_code"] == 0

    await client.post(
        "/mock/trigger_alarm",
        json={"point_id": "point-1", "level": 2},
    )
    payloads: list[dict[str, Any]] = []

    async def deliver(
        _url: str,
        payload: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        payloads.append(payload)
        return ACK

    await client.app.state.mock_ems.push.push_once(
        deliver,
        timestamp=int(clock()),
    )
    data_payload = next(
        payload
        for payload in payloads
        if "devices" in payload["data"]
    )
    alarm_payload = next(
        payload
        for payload in payloads
        if "alarm" in payload["data"]
    )
    assert "page_num" in data_payload["data"]
    assert "page_size" not in data_payload["data"]
    assert "alarm" in alarm_payload["data"]
    assert "alarms" not in alarm_payload["data"]


@pytest.mark.asyncio
async def test_injected_alarm_backlog_makes_bounded_forward_progress(
    control_client: tuple[AsyncClient, FakeClock],
) -> None:
    client, clock = control_client
    await _login_and_subscribe(client, alarm=True)
    service = client.app.state.mock_ems
    service.push.max_pending_alarms = 2
    for index in range(3):
        response = await client.post(
            "/mock/trigger_alarm",
            json={
                "point_id": "point-1",
                "level": 2,
                "content": f"待发送-{index}",
            },
        )
        assert response.json() == {"ok": True}

    batches: list[list[dict[str, Any]]] = []

    async def deliver(
        _url: str,
        payload: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        batches.append(payload["data"]["alarms"])
        return ACK

    with pytest.raises(PendingOverflowError):
        await service.push.push_once(deliver, timestamp=int(clock()))
    await service.push.push_once(deliver, timestamp=int(clock()) + 10)

    assert [len(batch) for batch in batches] == [2, 1]
    assert service.push.alarm_overflow_count == 1
    assert (await client.get("/mock/state")).json()["triggered_alarms"] == 0
