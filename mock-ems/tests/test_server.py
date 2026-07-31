from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from mock_ems.application import ServerConfig, create_app
from mock_ems.protocol import ERROR_MESSAGES, PROTOCOL_VERSION, ProtocolError
from mock_ems.push import ACK
from mock_ems.sessions import MAX_EXPIRED_TOMBSTONES, SessionStore
from mock_ems.topology import MockConfig, build_topology


@dataclass
class FakeClock:
    value: float = 1_700_000_000.0

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest_asyncio.fixture
async def client(clock: FakeClock) -> AsyncIterator[AsyncClient]:
    issued = iter(f"token-{index}" for index in range(1, 20))
    app = create_app(
        config=ServerConfig(
            username="admin",
            password="mockpass",
            version=PROTOCOL_VERSION,
            heartbeat_timeout_s=30,
            session_reap_interval_s=0.01,
            push_allowed_hosts=frozenset({"collector", "127.0.0.1"}),
        ),
        topology=build_topology(MockConfig(), seed=7),
        telemetry_clock=clock,
        session_clock=clock,
        token_factory=lambda: next(issued),
    )
    transport = ASGITransport(app=app)
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=transport,
            base_url="http://mock",
        ) as value:
            value.app = app
            yield value


def request_body(data: object, *, version: str = PROTOCOL_VERSION) -> dict:
    return {"version": version, "data": data}


async def login(
    client: AsyncClient,
    *,
    ip: str = "collector",
    port: str = "8800",
) -> str:
    response = await client.post(
        "/north/login",
        json=request_body(
            {
                "ip": ip,
                "port": port,
                "username": "admin",
                "password": "mockpass",
            }
        ),
    )
    assert response.json()["error_code"] == 0
    return response.json()["data"]["token"]


async def protocol_post(
    client: AsyncClient,
    path: str,
    data: object,
    token: str,
) -> dict:
    response = await client.post(
        path,
        json=request_body(data),
        headers={"token": token},
    )
    assert response.status_code == 200
    return response.json()


def test_error_messages_match_the_v223_constant_table() -> None:
    assert ERROR_MESSAGES == {
        0: "ok",
        1: "abnormal parameter",
        2: "abnormal TOKEN",
        3: "abnormal version",
        4: "other error",
        5: "unknown error",
        100: "user name or password is wrong",
        101: "the requested resource_id does not exist",
        102: "time format is not correct",
        103: "serial_number does not exist",
        104: "abnormal value",
        105: "setting failure",
        106: "heart timeout",
    }


def test_expired_session_tombstones_are_bounded() -> None:
    clock = FakeClock(0)
    issued = iter(
        f"expired-{index}" for index in range(MAX_EXPIRED_TOMBSTONES + 1)
    )
    store = SessionStore(
        clock=clock,
        token_factory=lambda: next(issued),
        heartbeat_timeout_s=1,
    )
    for index in range(MAX_EXPIRED_TOMBSTONES + 1):
        store.login(
            username=f"user-{index}",
            receiver_host="collector",
            receiver_port=8800,
        )
        clock.advance(1)
        store.expire_stale()

    with pytest.raises(ProtocolError) as evicted:
        store.authenticate("expired-0")
    assert evicted.value.code == 2

    with pytest.raises(ProtocolError) as remembered:
        store.authenticate(f"expired-{MAX_EXPIRED_TOMBSTONES}")
    assert remembered.value.code == 106


@pytest.mark.asyncio
async def test_login_validates_envelope_credentials_and_receiver(
    client: AsyncClient,
) -> None:
    malformed = await client.post(
        "/north/login",
        content="{",
        headers={"content-type": "application/json"},
    )
    assert malformed.status_code == 200
    assert malformed.json() == {
        "error_code": 1,
        "error_msg": "abnormal parameter",
        "data": {},
    }

    bad_version = await client.post(
        "/north/login",
        json=request_body({}, version="wrong"),
    )
    assert bad_version.json()["error_code"] == 3
    assert bad_version.json()["error_msg"] == "abnormal version"

    missing = await client.post(
        "/north/login",
        json=request_body(
            {
                "ip": "collector",
                "port": "8800",
                "username": "admin",
            }
        ),
    )
    assert missing.json()["error_code"] == 1

    oversized_password = await client.post(
        "/north/login",
        json=request_body(
            {
                "ip": "collector",
                "port": "8800",
                "username": "admin",
                "password": "x" * 65,
            }
        ),
    )
    assert oversized_password.json()["error_code"] == 1

    wrong_password = await client.post(
        "/north/login",
        json=request_body(
            {
                "ip": "collector",
                "port": "8800",
                "username": "admin",
                "password": "wrong",
            }
        ),
    )
    assert wrong_password.json()["error_code"] == 100

    blocked_receiver = await client.post(
        "/north/login",
        json=request_body(
            {
                "ip": "metadata.internal",
                "port": "80",
                "username": "admin",
                "password": "mockpass",
            }
        ),
    )
    assert blocked_receiver.json()["error_code"] == 1

    token = await login(client, ip="127.0.0.1", port="")
    assert token == "token-1"
    app = client.app
    session = app.state.mock_ems.sessions.get(token)
    assert session is not None
    assert session.receiver_host == "127.0.0.1"
    assert session.receiver_port == 80


@pytest.mark.asyncio
async def test_token_lifecycle_heartbeat_timeout_and_same_account_kickout(
    client: AsyncClient,
    clock: FakeClock,
) -> None:
    first = await login(client)
    second = await login(client, ip="collector", port="8801")

    kicked = await protocol_post(client, "/north/heart", {}, first)
    assert kicked["error_code"] == 2
    assert (await protocol_post(client, "/north/heart", {}, second)) == {
        "error_code": 0,
        "error_msg": "ok",
        "data": {},
    }

    clock.advance(29.9)
    assert (
        await protocol_post(client, "/north/heart", {}, second)
    )["error_code"] == 0
    clock.advance(30)
    expired = await protocol_post(client, "/north/get_space_list", {}, second)
    assert expired["error_code"] == 106
    assert (
        await protocol_post(client, "/north/get_space_list", {}, second)
    )["error_code"] == 2

    third = await login(client)
    assert (
        await protocol_post(client, "/north/logout", {}, third)
    )["error_code"] == 0
    assert (
        await protocol_post(client, "/north/heart", {}, third)
    )["error_code"] == 2

    reaped_token = await login(client)
    clock.advance(30)
    await asyncio.sleep(0.03)
    assert client.app.state.mock_ems.sessions.get(reaped_token) is None
    reaped = await protocol_post(client, "/north/heart", {}, reaped_token)
    assert reaped["error_code"] == 106
    forgotten = await protocol_post(client, "/north/heart", {}, reaped_token)
    assert forgotten["error_code"] == 2


@pytest.mark.asyncio
async def test_invalid_heartbeat_does_not_extend_the_session(
    client: AsyncClient,
    clock: FakeClock,
) -> None:
    token = await login(client)
    clock.advance(29)
    invalid = await protocol_post(
        client,
        "/north/heart",
        {"unexpected": True},
        token,
    )
    assert invalid["error_code"] == 1
    clock.advance(1)
    expired = await protocol_post(client, "/north/heart", {}, token)
    assert expired == {
        "error_code": 106,
        "error_msg": "heart timeout",
        "data": {},
    }


@pytest.mark.asyncio
async def test_session_timeout_uses_monotonic_clock_not_telemetry_time() -> None:
    telemetry_clock = FakeClock(1_700_000_000)
    session_clock = FakeClock(10)
    app = create_app(
        config=ServerConfig(
            username="admin",
            password="mockpass",
            heartbeat_timeout_s=30,
            session_reap_interval_s=0.01,
        ),
        topology=build_topology(MockConfig(device_count=1), seed=7),
        telemetry_clock=telemetry_clock,
        session_clock=session_clock,
        token_factory=lambda: "split-clock-token",
    )
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://mock",
        ) as split_client:
            token = await login(split_client)
            telemetry_clock.advance(10_000)
            online = await protocol_post(
                split_client,
                "/north/online_data",
                {"device_ids": [], "spot_ids": []},
                token,
            )
            assert online["error_code"] == 0
            assert online["data"]["points"][0]["save_time"] == int(
                telemetry_clock()
            )
            session_clock.advance(30)
            expired = await protocol_post(
                split_client,
                "/north/heart",
                {},
                token,
            )
            assert expired["error_code"] == 106


@pytest.mark.asyncio
async def test_configuration_endpoints_serialize_v223_objects(
    client: AsyncClient,
) -> None:
    token = await login(client)
    spaces = await protocol_post(client, "/north/get_space_list", {}, token)
    assert spaces["error_code"] == 0
    assert spaces["data"]["total_count"] == 6
    assert spaces["data"]["resource_count"] == 6
    assert set(spaces["data"]["resources"][0]) == {
        "resource_id",
        "name",
        "ci_type",
        "location",
        "parent_id",
        "space_type",
    }

    devices = await protocol_post(client, "/north/get_device_list", {}, token)
    assert devices["data"]["total_count"] == 128
    first_device = devices["data"]["resources"][0]
    assert set(first_device) == {
        "resource_id",
        "name",
        "ci_type",
        "device_type",
        "parent_id",
        "location",
        "link",
    }

    spots = await protocol_post(
        client,
        "/north/get_spot_list",
        {"resource_ids": [first_device["resource_id"]]},
        token,
    )
    assert spots["error_code"] == 0
    assert spots["data"]["resource_count"] == 1
    point = spots["data"]["devices"][0]["points"][0]
    assert set(point) == {
        "resource_id",
        "name",
        "ci_type",
        "spot_type",
        "unit",
        "mapper",
        "parent_id",
        "access",
        "event_rules",
        "filter",
    }

    variant = await protocol_post(
        client,
        "/north/get_spot_list",
        {"resource_id": [first_device["resource_id"]]},
        token,
    )
    assert variant["data"] == spots["data"]

    unknown = await protocol_post(
        client,
        "/north/get_spot_list",
        {"resource_ids": ["missing-device"]},
        token,
    )
    assert unknown["error_code"] == 101


@pytest.mark.asyncio
async def test_subscriptions_and_online_data_are_session_scoped(
    client: AsyncClient,
    clock: FakeClock,
) -> None:
    token = await login(client)
    assert (
        await protocol_post(
            client,
            "/north/online_data_subscribe",
            {"subscribe": True},
            token,
        )
    )["error_code"] == 0
    assert (
        await protocol_post(
            client,
            "/north/online_alarm_subscribe",
            {"subscribe": True},
            token,
        )
    )["error_code"] == 0

    app = client.app
    session = app.state.mock_ems.sessions.get(token)
    assert session is not None
    assert session.data_subscribed
    assert session.alarm_subscribed

    topology = app.state.mock_ems.topology
    device = topology.devices[0]
    pulled = await protocol_post(
        client,
        "/north/online_data",
        {"device_ids": [device.resource_id], "spot_ids": []},
        token,
    )
    assert len(pulled["data"]["points"]) == len(
        topology.points_for(device.resource_id)
    )
    assert all(
        isinstance(point["real_value"], str)
        and point["save_time"] == int(clock())
        for point in pulled["data"]["points"]
    )

    both = await protocol_post(
        client,
        "/north/online_data",
        {
            "device_ids": [device.resource_id],
            "spot_ids": [topology.points[0].resource_id],
        },
        token,
    )
    assert both["error_code"] == 1

    unknown = await protocol_post(
        client,
        "/north/online_data",
        {"device_ids": [], "spot_ids": ["missing-point"]},
        token,
    )
    assert unknown["error_code"] == 101


@pytest.mark.asyncio
async def test_offline_value_enforces_limits_serialization_and_interval(
    client: AsyncClient,
) -> None:
    token = await login(client)
    app = client.app
    point_id = app.state.mock_ems.topology.points[0].resource_id
    request = {
        "start": 0,
        "end": 600,
        "resource_ids": [point_id],
        "interval": "five",
    }
    history = await protocol_post(
        client,
        "/north/offline_value",
        request,
        token,
    )
    assert history["error_code"] == 0
    assert history["data"][0]["resource_id"] == point_id
    assert [item["time"] for item in history["data"][0]["data_list"]] == [
        "0",
        "300",
        "600",
    ]
    assert all(
        isinstance(item["value"], str)
        for item in history["data"][0]["data_list"]
    )

    too_many = await protocol_post(
        client,
        "/north/offline_value",
        {**request, "resource_ids": [point_id] * 101},
        token,
    )
    assert too_many["error_code"] == 1

    too_long = await protocol_post(
        client,
        "/north/offline_value",
        {**request, "end": 86_401},
        token,
    )
    assert too_long["error_code"] == 102

    invalid_interval = await protocol_post(
        client,
        "/north/offline_value",
        {**request, "interval": "one"},
        token,
    )
    assert invalid_interval["error_code"] == 1

    app.state.mock_ems.offline_value_delay_s = 0.05
    first_request = asyncio.create_task(
        protocol_post(
            client,
            "/north/offline_value",
            request,
            token,
        )
    )
    await asyncio.sleep(0.01)
    busy = await protocol_post(
        client,
        "/north/offline_value",
        request,
        token,
    )
    first = await first_request
    assert first["error_code"] == 0
    assert busy["error_code"] == 4
    assert busy["error_msg"] == "other error"


@pytest.mark.asyncio
async def test_offline_alarm_and_read_only_route_surface(
    client: AsyncClient,
    clock: FakeClock,
) -> None:
    token = await login(client)
    app = client.app
    point_id = app.state.mock_ems.topology.points[0].resource_id
    request = {
        "begin_time": 0,
        "end_time": 600,
        "resource_ids": [point_id],
        "event_level": [1, 2, 3, 4, 5],
        "event_type": [],
        "is_recover": [0, 1],
        "confirm_type": [],
        "is_accept": [],
        "masked": [],
        "cep_processed": [],
    }
    response = await protocol_post(
        client,
        "/north/offline_alarm",
        request,
        token,
    )
    assert response == {
        "error_code": 0,
        "error_msg": "ok",
        "data": {"total": 0, "alarms": []},
    }

    subscribed = await protocol_post(
        client,
        "/north/online_alarm_subscribe",
        {"subscribe": True},
        token,
    )
    assert subscribed["error_code"] == 0
    injected = await client.post(
        "/mock/trigger_alarm",
        json={
            "point_id": point_id,
            "level": 2,
            "content": "历史可查告警",
        },
    )
    assert injected.json() == {"ok": True}

    async def accept(
        _url: str,
        _payload: dict[str, object],
        headers: dict[str, str] | None = None,
    ) -> dict[str, object]:
        return ACK

    await app.state.mock_ems.push.push_once(
        accept,
        timestamp=int(clock()),
    )
    history_request = {
        **request,
        "begin_time": int(clock()) - 1,
        "end_time": int(clock()) + 1,
        "event_level": [2],
    }
    history = await protocol_post(
        client,
        "/north/offline_alarm",
        history_request,
        token,
    )
    assert history["error_code"] == 0
    assert history["data"]["total"] == 1
    assert history["data"]["alarms"][0]["msg_type"] == 0
    assert history["data"]["alarms"][0]["event_alarm"]["content"] == (
        "历史可查告警"
    )

    recovered_only = await protocol_post(
        client,
        "/north/offline_alarm",
        {**history_request, "is_recover": [1]},
        token,
    )
    assert recovered_only["data"] == {"total": 0, "alarms": []}

    unknown = await protocol_post(
        client,
        "/north/offline_alarm",
        {**request, "resource_ids": ["missing-resource"]},
        token,
    )
    assert unknown["error_code"] == 101

    for path in (
        "/north/" + "set_" + "event_rules",
        "/north/" + "setting",
    ):
        blocked = await client.post(
            path,
            json=request_body({}),
            headers={"token": token},
        )
        assert blocked.status_code == 404
