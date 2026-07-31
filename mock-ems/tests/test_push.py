from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from mock_ems.application import ServerConfig, create_app
from mock_ems.control import FaultState
from mock_ems.protocol import PROTOCOL_VERSION
from mock_ems.push import (
    ACK,
    AckError,
    PendingOverflowError,
    PushCoordinator,
)
from mock_ems.sessions import Session, SessionStore
from mock_ems.topology import (
    Device,
    EventRule,
    MockConfig,
    Point,
    Topology,
    build_topology,
)


Delivery = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]


def _session_store() -> SessionStore:
    return SessionStore(
        clock=lambda: 0,
        token_factory=lambda: "push-token",
        heartbeat_timeout_s=30,
    )


def _login(store: SessionStore, *, data: bool, alarm: bool) -> Session:
    session = store.login(
        username="admin",
        receiver_host="collector",
        receiver_port=8800,
    )
    session.data_subscribed = data
    session.alarm_subscribed = alarm
    return session


def _crossing_topology() -> Topology:
    rule = EventRule(
        rule_id="crossing",
        operator=">",
        operand=5,
        restore_operator="<",
        restore_operand=3,
        level=1,
        content="测试越限",
    )
    device = Device(
        resource_id="device-1",
        name="测试设备",
        device_type="virtual",
        parent_id="room-1",
        location="project_root/room-1",
    )
    point = Point(
        resource_id="point-1",
        name="测试测点",
        spot_type="1",
        parent_id=device.resource_id,
        unit="V",
        mapper="",
        baseline=0,
        amplitude=10,
        normal_value=0,
        rules=(rule,),
        filter_raw="min=-20;max=20;times=2",
        period_s=40,
        phase=0,
        flip_interval_s=600,
        flip_phase_s=0,
        noise_seed="crossing",
    )
    return Topology(
        spaces=(),
        devices=(device,),
        points=(point,),
        _points_by_device={device.resource_id: (point,)},
    )


def test_push_runtime_configuration_is_finite_and_positive() -> None:
    config = ServerConfig.from_env(
        {
            "MOCK_PUSH_INTERVAL_S": "2.5",
            "MOCK_PUSH_PAGE_DEVICES": "25",
            "MOCK_PUSH_MAX_PENDING_ALARMS": "250",
            "MOCK_PUSH_ALLOWED_HOSTS": "collector,127.0.0.1",
        }
    )
    assert config.push_interval_s == 2.5
    assert config.push_page_devices == 25
    assert config.push_max_pending_alarms == 250
    assert config.push_allowed_hosts == frozenset({"collector", "127.0.0.1"})

    for value in ("0", "-1", "nan", "inf"):
        with pytest.raises(ValueError):
            ServerConfig.from_env({"MOCK_PUSH_INTERVAL_S": value})
    for value in ("0", "-1", "not-an-int"):
        with pytest.raises(ValueError):
            ServerConfig.from_env({"MOCK_PUSH_PAGE_DEVICES": value})
        with pytest.raises(ValueError):
            ServerConfig.from_env({"MOCK_PUSH_MAX_PENDING_ALARMS": value})
    for value in ("", "collector,http://metadata"):
        with pytest.raises(ValueError):
            ServerConfig.from_env({"MOCK_PUSH_ALLOWED_HOSTS": value})


@pytest.mark.asyncio
async def test_data_push_is_full_paginated_and_ack_serialized() -> None:
    topology = build_topology(MockConfig(device_count=3), seed=7)
    sessions = _session_store()
    _login(sessions, data=True, alarm=False)
    coordinator = PushCoordinator(
        topology=topology,
        sessions=sessions,
        version=PROTOCOL_VERSION,
        page_devices=2,
    )
    calls: list[tuple[str, dict[str, Any]]] = []

    async def deliver(url: str, payload: dict[str, Any], headers: dict[str, str] | None = None) -> dict[str, Any]:
        calls.append((url, payload))
        return ACK

    await coordinator.push_once(deliver, timestamp=1_700_000_000)

    assert [url for url, _payload in calls] == [
        "http://collector:8800/north/online_data_push",
        "http://collector:8800/north/online_data_push",
    ]
    pages = [payload["data"] for _url, payload in calls]
    assert [page["page_no"] for page in pages] == [1, 2]
    assert [page["page_size"] for page in pages] == [2, 2]
    assert {page["period"] for page in pages} == {1_700_000_000}
    assert sum(len(page["devices"]) for page in pages) == 3
    assert all(
        isinstance(point["real_value"], str)
        and point["save_time"] == 1_700_000_000
        for page in pages
        for device in page["devices"]
        for point in device["points"]
    )


@pytest.mark.asyncio
async def test_bad_ack_stops_before_the_next_data_page() -> None:
    topology = build_topology(MockConfig(device_count=3), seed=7)
    sessions = _session_store()
    _login(sessions, data=True, alarm=False)
    coordinator = PushCoordinator(
        topology=topology,
        sessions=sessions,
        version=PROTOCOL_VERSION,
        page_devices=1,
    )
    calls: list[dict[str, Any]] = []

    async def reject(
        _url: str,
        payload: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        calls.append(payload)
        if len(calls) == 1:
            return {"error_code": 0, "error_msg": "ok", "data": {"status": 1}}
        return ACK

    with pytest.raises(AckError):
        await coordinator.push_once(reject, timestamp=1_700_000_000)
    await coordinator.push_once(reject, timestamp=1_700_000_010)

    assert [call["data"]["page_no"] for call in calls] == [1, 1, 2, 3]
    assert {call["data"]["period"] for call in calls} == {1_700_000_000}


@pytest.mark.parametrize(
    "bad_ack",
    [
        {"error_code": False, "error_msg": "ok", "data": {"status": True}},
        ["not", "an", "envelope"],
    ],
)
@pytest.mark.asyncio
async def test_ack_requires_exact_envelope_types(bad_ack: Any) -> None:
    topology = build_topology(MockConfig(device_count=1), seed=7)
    sessions = _session_store()
    _login(sessions, data=True, alarm=False)
    coordinator = PushCoordinator(
        topology=topology,
        sessions=sessions,
        version=PROTOCOL_VERSION,
        page_devices=50,
    )

    async def reject(_url: str, _payload: dict[str, Any], headers: dict[str, str] | None = None) -> Any:
        return bad_ack

    with pytest.raises(AckError):
        await coordinator.push_once(reject, timestamp=1_700_000_000)


@pytest.mark.asyncio
async def test_session_invalidation_stops_remaining_pages_to_old_receiver() -> None:
    topology = build_topology(MockConfig(device_count=3), seed=7)
    sessions = _session_store()
    old_session = _login(sessions, data=True, alarm=False)
    coordinator = PushCoordinator(
        topology=topology,
        sessions=sessions,
        version=PROTOCOL_VERSION,
        page_devices=1,
    )
    pages: list[int] = []

    async def logout_after_first(
        _url: str,
        payload: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        pages.append(payload["data"]["page_no"])
        sessions.logout(old_session)
        return ACK

    await coordinator.push_once(logout_after_first, timestamp=100)
    await coordinator.push_once(logout_after_first, timestamp=110)

    assert pages == [1]


@pytest.mark.asyncio
async def test_reused_token_does_not_inherit_old_session_pending_data() -> None:
    topology = build_topology(MockConfig(device_count=1), seed=7)
    sessions = SessionStore(
        clock=lambda: 0,
        token_factory=lambda: "reused-token",
        heartbeat_timeout_s=30,
    )
    old_session = _login(sessions, data=True, alarm=False)
    coordinator = PushCoordinator(
        topology=topology,
        sessions=sessions,
        version=PROTOCOL_VERSION,
        page_devices=50,
    )

    async def fail(_url: str, _payload: dict[str, Any], headers: dict[str, str] | None = None) -> dict[str, Any]:
        return {
            "error_code": 0,
            "error_msg": "ok",
            "data": {"status": False},
        }

    with pytest.raises(AckError):
        await coordinator.push_once(fail, timestamp=100)

    new_session = _login(sessions, data=True, alarm=False)
    assert new_session is not old_session
    periods: list[int] = []

    async def accept(
        _url: str,
        payload: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        periods.append(payload["data"]["period"])
        return ACK

    await coordinator.push_once(accept, timestamp=200)

    assert periods == [200]


@pytest.mark.asyncio
async def test_data_ack_failure_does_not_block_alarm_delivery() -> None:
    sessions = _session_store()
    _login(sessions, data=True, alarm=True)
    coordinator = PushCoordinator(
        topology=_crossing_topology(),
        sessions=sessions,
        version=PROTOCOL_VERSION,
        page_devices=50,
    )
    paths: list[str] = []

    async def deliver(url: str, _payload: dict[str, Any], headers: dict[str, str] | None = None) -> dict[str, Any]:
        paths.append(url)
        if url.endswith("/online_data_push"):
            return {
                "error_code": 0,
                "error_msg": "ok",
                "data": {"status": False},
            }
        return ACK

    with pytest.raises(AckError):
        await coordinator.push_once(deliver, timestamp=10)

    assert paths == [
        "http://collector:8800/north/online_data_push",
        "http://collector:8800/north/online_alarm_push",
    ]


@pytest.mark.asyncio
async def test_alarm_push_comes_from_real_rule_transition_and_recovers() -> None:
    sessions = _session_store()
    _login(sessions, data=False, alarm=True)
    coordinator = PushCoordinator(
        topology=_crossing_topology(),
        sessions=sessions,
        version=PROTOCOL_VERSION,
        page_devices=50,
    )
    pushed: list[dict[str, Any]] = []

    async def deliver(_url: str, payload: dict[str, Any], headers: dict[str, str] | None = None) -> dict[str, Any]:
        pushed.append(payload)
        return ACK

    await coordinator.push_once(deliver, timestamp=10)
    await coordinator.push_once(deliver, timestamp=30)

    assert len(pushed) == 2
    occurrence = pushed[0]["data"]["alarms"][0]
    recovery = pushed[1]["data"]["alarms"][0]
    assert occurrence["msg_type"] == 0
    assert occurrence["event_alarm"]["event_level"] == "1"
    assert occurrence["event_alarm"]["event_time"] == 10
    assert occurrence["event_alarm"]["content"] == "测试越限"
    assert float(occurrence["event_alarm"]["event_snapshot"]) > 5
    assert recovery["msg_type"] == 1
    assert recovery["guid"] == occurrence["guid"]
    assert recovery["event_recover"]["recover_time"] == 30
    assert recovery["event_recover"]["recover_des"] == "测试越限恢复"
    assert [
        item["msg_type"] for item in coordinator.alarm_history
    ] == [0, 1]

    coordinator.reset()

    assert coordinator.alarm_history == ()


@pytest.mark.asyncio
async def test_alarm_history_continues_without_any_active_session() -> None:
    coordinator = PushCoordinator(
        topology=_crossing_topology(),
        sessions=_session_store(),
        version=PROTOCOL_VERSION,
        page_devices=50,
    )

    async def should_not_deliver(
        _url: str,
        _payload: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        raise AssertionError("history generation must not deliver")

    await coordinator.push_once(should_not_deliver, timestamp=10)
    await coordinator.push_once(should_not_deliver, timestamp=30)

    assert [
        (
            item["msg_type"],
            item["event_alarm"]["event_time"],
            item["event_recover"]["recover_time"],
        )
        for item in coordinator.alarm_history
    ] == [(0, 10, 0), (1, 10, 30)]


@pytest.mark.asyncio
async def test_alarm_history_continues_while_ems_is_disconnected() -> None:
    topology = _crossing_topology()
    sessions = _session_store()
    _login(sessions, data=False, alarm=True)
    faults = FaultState(topology=topology, clock=lambda: 0)
    faults.disconnect(60)
    coordinator = PushCoordinator(
        topology=topology,
        sessions=sessions,
        version=PROTOCOL_VERSION,
        page_devices=50,
        faults=faults,
    )

    async def should_not_deliver(
        _url: str,
        _payload: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        raise AssertionError("disconnected EMS must not deliver")

    await coordinator.push_once(should_not_deliver, timestamp=10)
    await coordinator.push_once(should_not_deliver, timestamp=30)

    assert [
        item["msg_type"] for item in coordinator.alarm_history
    ] == [0, 1]


@pytest.mark.asyncio
async def test_alarm_transition_remains_pending_until_success_ack() -> None:
    sessions = _session_store()
    _login(sessions, data=False, alarm=True)
    coordinator = PushCoordinator(
        topology=_crossing_topology(),
        sessions=sessions,
        version=PROTOCOL_VERSION,
        page_devices=50,
    )
    payloads: list[dict[str, Any]] = []

    async def deliver(_url: str, payload: dict[str, Any], headers: dict[str, str] | None = None) -> dict[str, Any]:
        payloads.append(payload)
        if len(payloads) == 1:
            return {
                "error_code": 0,
                "error_msg": "ok",
                "data": {"status": False},
            }
        return ACK

    with pytest.raises(AckError):
        await coordinator.push_once(deliver, timestamp=10)
    await coordinator.push_once(deliver, timestamp=11)

    first = payloads[0]["data"]["alarms"]
    retried = payloads[1]["data"]["alarms"]
    assert len(first) == len(retried) == 1
    assert retried[0]["guid"] == first[0]["guid"]
    assert retried[0]["msg_type"] == 0


@pytest.mark.asyncio
async def test_alarm_pending_is_bounded_and_preserves_acked_lifecycle() -> None:
    sessions = _session_store()
    _login(sessions, data=False, alarm=True)
    coordinator = PushCoordinator(
        topology=_crossing_topology(),
        sessions=sessions,
        version=PROTOCOL_VERSION,
        page_devices=50,
        max_pending_alarms=1,
    )
    occurrence_guid = ""

    async def fail(
        _url: str,
        payload: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        nonlocal occurrence_guid
        occurrence_guid = payload["data"]["alarms"][0]["guid"]
        return {
            "error_code": 0,
            "error_msg": "ok",
            "data": {"status": False},
        }

    with pytest.raises(AckError):
        await coordinator.push_once(fail, timestamp=10)
    assert coordinator.pending_alarm_count == 1

    with pytest.raises(PendingOverflowError):
        await coordinator.push_once(fail, timestamp=30)
    assert coordinator.pending_alarm_count == 1
    assert coordinator.alarm_overflow_count == 1

    async def accept(
        _url: str,
        _payload: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        return ACK

    with pytest.raises(PendingOverflowError):
        await coordinator.push_once(accept, timestamp=30)
    assert coordinator.pending_alarm_count == 0

    recovered: list[dict[str, Any]] = []

    async def capture(
        _url: str,
        payload: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        recovered.extend(payload["data"]["alarms"])
        return ACK

    await coordinator.push_once(capture, timestamp=30)
    assert recovered[0]["msg_type"] == 1
    assert recovered[0]["guid"] == occurrence_guid


def test_alarm_capacity_rejects_less_than_the_maximum_transition_batch() -> None:
    topology = _crossing_topology()
    first = topology.points[0]
    second = replace(
        first,
        resource_id="point-2",
        name="测试测点2",
        noise_seed="crossing-2",
    )
    two_rule_topology = Topology(
        spaces=topology.spaces,
        devices=topology.devices,
        points=(first, second),
        _points_by_device={
            topology.devices[0].resource_id: (first, second),
        },
    )

    with pytest.raises(
        ValueError,
        match="at least the enabled event rule count",
    ):
        PushCoordinator(
            topology=two_rule_topology,
            sessions=_session_store(),
            version=PROTOCOL_VERSION,
            page_devices=50,
            max_pending_alarms=1,
        )


@pytest.mark.asyncio
async def test_app_lifespan_pushes_to_the_login_receiver_after_subscribe() -> None:
    calls: list[tuple[str, dict[str, Any]]] = []
    received = asyncio.Event()

    async def deliver(url: str, payload: dict[str, Any], headers: dict[str, str] | None = None) -> dict[str, Any]:
        calls.append((url, payload))
        received.set()
        return ACK

    app = create_app(
        config=ServerConfig(
            username="admin",
            password="mockpass",
            heartbeat_timeout_s=30,
            session_reap_interval_s=0.01,
            push_interval_s=0.01,
            push_page_devices=50,
            push_allowed_hosts=frozenset({"receiver"}),
        ),
        topology=build_topology(MockConfig(device_count=1), seed=7),
        token_factory=lambda: "background-push-token",
        push_delivery=deliver,
    )
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://mock",
        ) as client:
            login_response = await client.post(
                "/north/login",
                json={
                    "version": PROTOCOL_VERSION,
                    "data": {
                        "ip": "receiver",
                        "port": "8800",
                        "username": "admin",
                        "password": "mockpass",
                    },
                },
            )
            token = login_response.json()["data"]["token"]
            subscribed = await client.post(
                "/north/online_data_subscribe",
                json={
                    "version": PROTOCOL_VERSION,
                    "data": {"subscribe": True},
                },
                headers={"token": token},
            )
            assert subscribed.json()["error_code"] == 0
            await asyncio.wait_for(
                received.wait(),
                timeout=0.2,
            )

    assert calls[0][0] == "http://receiver:8800/north/online_data_push"
    assert calls[0][1]["data"]["page_no"] == 1
