"""FastAPI implementation of the read-only V2.23 northbound surface."""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
import re
import time
from collections.abc import Awaitable, Callable, Mapping
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI, Request

from mock_ems.protocol import PROTOCOL_VERSION, ProtocolError, response
from mock_ems.sessions import Session, SessionStore
from mock_ems.topology import (
    Device,
    Point,
    Space,
    Topology,
    build_topology,
)


INTERVAL_SECONDS = {
    "five": 300,
    "ten": 600,
    "quarter": 900,
    "twenty": 1_200,
    "half": 1_800,
    "hour": 3_600,
}
HOST_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{0,254}$")
USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9_]{1,64}$")
LOGGER = logging.getLogger("mock_ems")


@dataclass(frozen=True, slots=True)
class ServerConfig:
    username: str = "admin"
    password: str = "mockpass"
    version: str = PROTOCOL_VERSION
    heartbeat_timeout_s: int = 30
    session_reap_interval_s: float = 1.0

    def __post_init__(self) -> None:
        if self.heartbeat_timeout_s <= 0:
            raise ValueError("heartbeat_timeout_s must be positive")
        if self.session_reap_interval_s <= 0:
            raise ValueError("session_reap_interval_s must be positive")

    @classmethod
    def from_env(
        cls,
        values: Mapping[str, str] | None = None,
    ) -> ServerConfig:
        source = os.environ if values is None else values
        try:
            timeout = int(source.get("MOCK_HEARTBEAT_TIMEOUT_S", "30"))
        except ValueError as exc:
            raise ValueError(
                "MOCK_HEARTBEAT_TIMEOUT_S must be a positive integer"
            ) from exc
        if timeout <= 0:
            raise ValueError(
                "MOCK_HEARTBEAT_TIMEOUT_S must be a positive integer"
            )
        return cls(
            username=source.get("MOCK_EMS_USERNAME", "admin"),
            password=source.get("MOCK_EMS_PASSWORD", "mockpass"),
            version=source.get("MOCK_EMS_VERSION", PROTOCOL_VERSION),
            heartbeat_timeout_s=timeout,
        )


class MockEmsService:
    def __init__(
        self,
        *,
        config: ServerConfig,
        topology: Topology,
        telemetry_clock: Callable[[], float],
        session_clock: Callable[[], float],
        token_factory: Callable[[], str] | None,
    ) -> None:
        self.config = config
        self.topology = topology
        self.telemetry_clock = telemetry_clock
        self.sessions = SessionStore(
            clock=session_clock,
            token_factory=token_factory,
            heartbeat_timeout_s=config.heartbeat_timeout_s,
        )
        self.offline_value_lock = asyncio.Lock()
        self.offline_value_delay_s = 0.0
        self._devices = {
            device.resource_id: device for device in topology.devices
        }
        self._points = {point.resource_id: point for point in topology.points}
        self._resources = {
            "project_root",
            *(space.resource_id for space in topology.spaces),
            *self._devices,
            *self._points,
        }

    async def parse_envelope(self, request: Request) -> dict[str, Any]:
        try:
            body = await request.json()
        except (ValueError, UnicodeDecodeError) as exc:
            raise ProtocolError(1) from exc
        if not isinstance(body, dict) or set(body) != {"version", "data"}:
            raise ProtocolError(1)
        version = body["version"]
        if not isinstance(version, str):
            raise ProtocolError(1)
        if version != self.config.version:
            raise ProtocolError(3)
        data = body["data"]
        if not isinstance(data, dict):
            raise ProtocolError(1)
        return data

    def login(self, data: dict[str, Any]) -> dict[str, str]:
        _require_fields(data, {"ip", "port", "username", "password"})
        host = data["ip"]
        port = data["port"]
        username = data["username"]
        password = data["password"]
        if (
            not isinstance(host, str)
            or not HOST_PATTERN.fullmatch(host)
            or not isinstance(port, str)
            or not isinstance(username, str)
            or not USERNAME_PATTERN.fullmatch(username)
            or not isinstance(password, str)
            or not 1 <= len(password) <= 64
        ):
            raise ProtocolError(1)
        if username != self.config.username or password != self.config.password:
            raise ProtocolError(100)
        if port == "":
            receiver_port = 80
        else:
            try:
                receiver_port = int(port)
            except ValueError as exc:
                raise ProtocolError(1) from exc
            if not 1 <= receiver_port <= 65_535:
                raise ProtocolError(1)
        session = self.sessions.login(
            username=username,
            receiver_host=host,
            receiver_port=receiver_port,
        )
        return {"token": session.token}

    def logout(
        self,
        data: dict[str, Any],
        session: Session,
    ) -> dict[str, Any]:
        _require_fields(data, set())
        self.sessions.logout(session)
        return {}

    def heart(
        self,
        data: dict[str, Any],
        _session: Session,
    ) -> dict[str, Any]:
        _require_fields(data, set())
        return {}

    def get_space_list(
        self,
        data: dict[str, Any],
        _session: Session,
    ) -> dict[str, Any]:
        _require_fields(data, set())
        resources = [_space_payload(space) for space in self.topology.spaces]
        return {
            "total_count": len(resources),
            "resource_count": len(resources),
            "resources": resources,
        }

    def get_device_list(
        self,
        data: dict[str, Any],
        _session: Session,
    ) -> dict[str, Any]:
        _require_fields(data, set())
        resources = [
            _device_payload(device) for device in self.topology.devices
        ]
        return {
            "total_count": len(resources),
            "resource_count": len(resources),
            "resources": resources,
        }

    def get_spot_list(
        self,
        data: dict[str, Any],
        _session: Session,
    ) -> dict[str, Any]:
        if set(data) == {"resource_ids"}:
            device_ids = _string_list(data["resource_ids"])
        elif set(data) == {"resource_id"}:
            device_ids = _string_list(data["resource_id"])
        else:
            raise ProtocolError(1)
        self._require_known(device_ids, self._devices)
        devices = [
            {
                "resource_id": device_id,
                "points": [
                    _point_payload(point)
                    for point in self.topology.points_for(device_id)
                ],
            }
            for device_id in device_ids
        ]
        return {"resource_count": len(devices), "devices": devices}

    def subscribe_data(
        self,
        data: dict[str, Any],
        session: Session,
    ) -> dict[str, Any]:
        session.data_subscribed = _subscription_value(data)
        return {}

    def subscribe_alarm(
        self,
        data: dict[str, Any],
        session: Session,
    ) -> dict[str, Any]:
        session.alarm_subscribed = _subscription_value(data)
        return {}

    def online_data(
        self,
        data: dict[str, Any],
        _session: Session,
    ) -> dict[str, Any]:
        _require_fields(data, {"device_ids", "spot_ids"})
        device_ids = _string_list(data["device_ids"])
        spot_ids = _string_list(data["spot_ids"])
        if device_ids and spot_ids:
            raise ProtocolError(1)
        self._require_known(device_ids, self._devices)
        self._require_known(spot_ids, self._points)

        if device_ids:
            points = [
                point
                for device_id in device_ids
                for point in self.topology.points_for(device_id)
            ]
        elif spot_ids:
            points = [self._points[point_id] for point_id in spot_ids]
        else:
            points = list(self.topology.points)
        timestamp = int(self.telemetry_clock())
        return {
            "points": [
                _realtime_payload(point, timestamp) for point in points
            ]
        }

    async def offline_value(
        self,
        data: dict[str, Any],
        _session: Session,
    ) -> list[dict[str, Any]]:
        _require_fields(
            data,
            {"start", "end", "resource_ids", "interval"},
        )
        start = _integer(data["start"])
        end = _integer(data["end"])
        point_ids = _string_list(data["resource_ids"])
        interval = data["interval"]
        if end < start or end - start > 86_400:
            raise ProtocolError(102)
        if not point_ids or len(point_ids) > 100:
            raise ProtocolError(1)
        if not isinstance(interval, str) or interval not in INTERVAL_SECONDS:
            raise ProtocolError(1)
        self._require_known(point_ids, self._points)
        if self.offline_value_lock.locked():
            raise ProtocolError(4)

        async with self.offline_value_lock:
            if self.offline_value_delay_s > 0:
                await asyncio.sleep(self.offline_value_delay_s)
            step = INTERVAL_SECONDS[interval]
            timestamps = range(start, end + 1, step)
            return [
                {
                    "resource_id": point_id,
                    "data_list": [
                        {
                            "value": _value_string(
                                self._points[point_id].value_at(timestamp)
                            ),
                            "time": str(timestamp),
                        }
                        for timestamp in timestamps
                    ],
                }
                for point_id in point_ids
            ]

    def offline_alarm(
        self,
        data: dict[str, Any],
        _session: Session,
    ) -> dict[str, Any]:
        fields = {
            "begin_time",
            "end_time",
            "resource_ids",
            "event_level",
            "event_type",
            "is_recover",
            "confirm_type",
            "is_accept",
            "masked",
            "cep_processed",
        }
        _require_fields(data, fields)
        begin = _integer(data["begin_time"])
        end = _integer(data["end_time"])
        if end < begin:
            raise ProtocolError(102)
        resource_ids = _string_list(data["resource_ids"])
        self._require_known(resource_ids, self._resources)
        _integer_list(data["event_level"], allowed={1, 2, 3, 4, 5})
        _integer_list(data["event_type"])
        _integer_list(data["is_recover"], allowed={0, 1})
        _integer_list(data["confirm_type"], allowed={1, 2, 3})
        _integer_list(data["is_accept"], allowed={0, 1, 2})
        _integer_list(data["masked"], allowed={0, 1})
        _integer_list(data["cep_processed"], allowed={0, 1})
        return {"total": 0, "alarms": []}

    @staticmethod
    def _require_known(
        resource_ids: list[str],
        known: Mapping[str, Any] | set[str],
    ) -> None:
        if any(resource_id not in known for resource_id in resource_ids):
            raise ProtocolError(101)


def create_app(
    *,
    config: ServerConfig | None = None,
    topology: Topology | None = None,
    telemetry_clock: Callable[[], float] = time.time,
    session_clock: Callable[[], float] = time.monotonic,
    token_factory: Callable[[], str] | None = None,
) -> FastAPI:
    active_config = ServerConfig.from_env() if config is None else config
    active_topology = build_topology() if topology is None else topology
    service = MockEmsService(
        config=active_config,
        topology=active_topology,
        telemetry_clock=telemetry_clock,
        session_clock=session_clock,
        token_factory=token_factory,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        reaper = asyncio.create_task(_session_reaper(service))
        try:
            yield
        finally:
            reaper.cancel()
            with suppress(asyncio.CancelledError):
                await reaper

    app = FastAPI(
        title="DH-EMS Mock EMS",
        version="1.0.0",
        lifespan=lifespan,
    )
    app.state.mock_ems = service

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "service": "mock-ems"}

    @app.post("/north/login")
    async def login(request: Request) -> dict[str, Any]:
        return await _dispatch(request, service, service.login, auth=False)

    @app.post("/north/logout")
    async def logout(request: Request) -> dict[str, Any]:
        return await _dispatch(request, service, service.logout)

    @app.post("/north/heart")
    async def heart(request: Request) -> dict[str, Any]:
        return await _dispatch(
            request,
            service,
            service.heart,
            heartbeat=True,
        )

    @app.post("/north/get_space_list")
    async def get_space_list(request: Request) -> dict[str, Any]:
        return await _dispatch(request, service, service.get_space_list)

    @app.post("/north/get_device_list")
    async def get_device_list(request: Request) -> dict[str, Any]:
        return await _dispatch(request, service, service.get_device_list)

    @app.post("/north/get_spot_list")
    async def get_spot_list(request: Request) -> dict[str, Any]:
        return await _dispatch(request, service, service.get_spot_list)

    @app.post("/north/online_data_subscribe")
    async def online_data_subscribe(request: Request) -> dict[str, Any]:
        return await _dispatch(request, service, service.subscribe_data)

    @app.post("/north/online_alarm_subscribe")
    async def online_alarm_subscribe(request: Request) -> dict[str, Any]:
        return await _dispatch(request, service, service.subscribe_alarm)

    @app.post("/north/online_data")
    async def online_data(request: Request) -> dict[str, Any]:
        return await _dispatch(request, service, service.online_data)

    @app.post("/north/offline_value")
    async def offline_value(request: Request) -> dict[str, Any]:
        return await _dispatch(request, service, service.offline_value)

    @app.post("/north/offline_alarm")
    async def offline_alarm(request: Request) -> dict[str, Any]:
        return await _dispatch(request, service, service.offline_alarm)

    return app


Handler = Callable[..., Any | Awaitable[Any]]


async def _dispatch(
    request: Request,
    service: MockEmsService,
    handler: Handler,
    *,
    auth: bool = True,
    heartbeat: bool = False,
) -> dict[str, Any]:
    try:
        data = await service.parse_envelope(request)
        if auth:
            session = service.sessions.authenticate(request.headers.get("token"))
            result = handler(data, session)
        else:
            result = handler(data)
        if inspect.isawaitable(result):
            result = await result
        if heartbeat:
            service.sessions.heartbeat(session)
        return response(data=result)
    except ProtocolError as exc:
        return response(exc.code, detail=exc.detail)
    except Exception:
        LOGGER.exception("unhandled Mock EMS request")
        return response(5)


def _require_fields(data: Mapping[str, Any], fields: set[str]) -> None:
    if set(data) != fields:
        raise ProtocolError(1)


async def _session_reaper(service: MockEmsService) -> None:
    while True:
        await asyncio.sleep(service.config.session_reap_interval_s)
        service.sessions.expire_stale()


def _integer(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ProtocolError(102)
    return value


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list) or any(
        not isinstance(item, str) or not item for item in value
    ):
        raise ProtocolError(1)
    return value


def _integer_list(
    value: Any,
    *,
    allowed: set[int] | None = None,
) -> list[int]:
    if not isinstance(value, list) or any(
        isinstance(item, bool) or not isinstance(item, int) for item in value
    ):
        raise ProtocolError(1)
    if allowed is not None and any(item not in allowed for item in value):
        raise ProtocolError(1)
    return value


def _subscription_value(data: Mapping[str, Any]) -> bool:
    _require_fields(data, {"subscribe"})
    value = data["subscribe"]
    if not isinstance(value, bool):
        raise ProtocolError(1)
    return value


def _space_payload(space: Space) -> dict[str, str]:
    return {
        "resource_id": space.resource_id,
        "name": space.name,
        "ci_type": space.ci_type,
        "location": space.location,
        "parent_id": space.parent_id,
        "space_type": space.space_type,
    }


def _device_payload(device: Device) -> dict[str, str]:
    return {
        "resource_id": device.resource_id,
        "name": device.name,
        "ci_type": device.ci_type,
        "device_type": device.device_type,
        "parent_id": device.parent_id,
        "location": device.location,
        "link": device.link,
    }


def _point_payload(point: Point) -> dict[str, Any]:
    return {
        "resource_id": point.resource_id,
        "name": point.name,
        "ci_type": point.ci_type,
        "spot_type": point.spot_type,
        "unit": point.unit,
        "mapper": point.mapper,
        "parent_id": point.parent_id,
        "access": point.access,
        "event_rules": list(point.event_rules),
        "filter": point.filter_raw,
    }


def _realtime_payload(point: Point, timestamp: int) -> dict[str, Any]:
    return {
        "resource_id": point.resource_id,
        "real_value": _value_string(point.value_at(timestamp)),
        "save_time": timestamp,
    }


def _value_string(value: float) -> str:
    if value.is_integer():
        return str(int(value))
    return format(value, "g")
