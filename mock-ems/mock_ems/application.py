"""FastAPI implementation of the read-only V2.23 northbound surface."""

from __future__ import annotations

import asyncio
import hmac
import inspect
import logging
import math
import os
import re
import time
from collections.abc import Awaitable, Callable, Mapping
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request

from mock_ems.control import FaultState, SchemaVariant
from mock_ems.protocol import PROTOCOL_VERSION, ProtocolError, response
from mock_ems.push import Delivery, PushCoordinator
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

# Kept in step with backend/app/collector/ingress.py by the shared contract in
# docs/DEV-SPEC.md 12.1; duplicated rather than imported because mock-ems must
# stay installable without the backend package.
MAX_DEVICES_PER_PAGE = 500
USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9_]{1,64}$")
LOGGER = logging.getLogger("mock_ems")


@dataclass(frozen=True, slots=True)
class ServerConfig:
    username: str = "admin"
    password: str = "mockpass"
    version: str = PROTOCOL_VERSION
    heartbeat_timeout_s: int = 30
    session_reap_interval_s: float = 1.0
    push_interval_s: float = 10.0
    push_page_devices: int = 50
    push_max_pending_alarms: int = 10_000
    push_allowed_hosts: frozenset[str] = frozenset({"collector"})

    def __post_init__(self) -> None:
        if self.heartbeat_timeout_s <= 0:
            raise ValueError("heartbeat_timeout_s must be positive")
        if (
            not math.isfinite(self.session_reap_interval_s)
            or self.session_reap_interval_s <= 0
        ):
            raise ValueError("session_reap_interval_s must be positive")
        if (
            not math.isfinite(self.push_interval_s)
            or self.push_interval_s <= 0
        ):
            raise ValueError("push_interval_s must be positive")
        # Mirrors the platform ingress bound (issue #65): a mock that can
        # emit a page the platform will refuse is a dev-only trap.
        if not 0 < self.push_page_devices <= MAX_DEVICES_PER_PAGE:
            raise ValueError(
                "push_page_devices must be within the ingress page bound"
            )
        if self.push_max_pending_alarms <= 0:
            raise ValueError("push_max_pending_alarms must be positive")
        if not self.push_allowed_hosts or any(
            not HOST_PATTERN.fullmatch(host)
            for host in self.push_allowed_hosts
        ):
            raise ValueError("push_allowed_hosts must contain valid hostnames")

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
        try:
            push_interval = float(source.get("MOCK_PUSH_INTERVAL_S", "10"))
        except ValueError as exc:
            raise ValueError(
                "MOCK_PUSH_INTERVAL_S must be a positive number"
            ) from exc
        try:
            push_page_devices = int(
                source.get("MOCK_PUSH_PAGE_DEVICES", "50")
            )
        except ValueError as exc:
            raise ValueError(
                "MOCK_PUSH_PAGE_DEVICES must be a positive integer"
            ) from exc
        try:
            push_max_pending_alarms = int(
                source.get("MOCK_PUSH_MAX_PENDING_ALARMS", "10000")
            )
        except ValueError as exc:
            raise ValueError(
                "MOCK_PUSH_MAX_PENDING_ALARMS must be a positive integer"
            ) from exc
        push_allowed_hosts = frozenset(
            host.strip()
            for host in source.get(
                "MOCK_PUSH_ALLOWED_HOSTS",
                "collector",
            ).split(",")
            if host.strip()
        )
        return cls(
            username=source.get("MOCK_EMS_USERNAME", "admin"),
            password=source.get("MOCK_EMS_PASSWORD", "mockpass"),
            version=source.get("MOCK_EMS_VERSION", PROTOCOL_VERSION),
            heartbeat_timeout_s=timeout,
            push_interval_s=push_interval,
            push_page_devices=push_page_devices,
            push_max_pending_alarms=push_max_pending_alarms,
            push_allowed_hosts=push_allowed_hosts,
        )


class MockEmsService:
    def __init__(
        self,
        *,
        config: ServerConfig,
        topology: Topology,
        telemetry_clock: Callable[[], float],
        session_clock: Callable[[], float],
        control_clock: Callable[[], float],
        token_factory: Callable[[], str] | None,
    ) -> None:
        self.config = config
        self.topology = topology
        self.telemetry_clock = telemetry_clock
        self.control = FaultState(
            topology=topology,
            clock=control_clock,
            max_queued_alarms=config.push_max_pending_alarms,
        )
        self.sessions = SessionStore(
            clock=session_clock,
            token_factory=token_factory,
            heartbeat_timeout_s=config.heartbeat_timeout_s,
        )
        self.push = PushCoordinator(
            topology=topology,
            sessions=self.sessions,
            version=config.version,
            page_devices=config.push_page_devices,
            max_pending_alarms=config.push_max_pending_alarms,
            faults=self.control,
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
            or host not in self.config.push_allowed_hosts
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
        request_key = self.control.schema_variant.spot_req_key
        accepted_keys = {request_key}
        if not self.control.schema_variant_strict:
            accepted_keys = {"resource_ids", "resource_id"}
        if len(data) != 1 or next(iter(data)) not in accepted_keys:
            raise ProtocolError(1)
        active_key = next(iter(data))
        device_ids = _string_list(data[active_key])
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
                _realtime_payload(
                    point,
                    timestamp,
                    self.control.value_for(point, timestamp),
                )
                for point in points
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
                                self.control.value_for(
                                    self._points[point_id],
                                    timestamp,
                                )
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
        levels = _integer_list(
            data["event_level"],
            allowed={1, 2, 3, 4, 5},
        )
        event_types = _integer_list(data["event_type"])
        recover_states = _integer_list(
            data["is_recover"],
            allowed={0, 1},
        )
        confirm_types = _integer_list(
            data["confirm_type"],
            allowed={1, 2, 3},
        )
        accept_states = _integer_list(
            data["is_accept"],
            allowed={0, 1, 2},
        )
        masked_states = _integer_list(
            data["masked"],
            allowed={0, 1},
        )
        cep_states = _integer_list(
            data["cep_processed"],
            allowed={0, 1},
        )
        alarms = [
            item
            for item in self.push.alarm_history
            if _alarm_matches(
                item,
                begin=begin,
                end=end,
                resource_ids=set(resource_ids),
                levels=set(levels),
                event_types=set(event_types),
                recover_states=set(recover_states),
                confirm_types=set(confirm_types),
                accept_states=set(accept_states),
                masked_states=set(masked_states),
                cep_states=set(cep_states),
            )
        ]
        alarms.sort(key=_alarm_lifecycle_time)
        return {"total": len(alarms), "alarms": alarms}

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
    control_clock: Callable[[], float] = time.monotonic,
    token_factory: Callable[[], str] | None = None,
    push_delivery: Delivery | None = None,
) -> FastAPI:
    active_config = ServerConfig.from_env() if config is None else config
    active_topology = build_topology() if topology is None else topology
    service = MockEmsService(
        config=active_config,
        topology=active_topology,
        telemetry_clock=telemetry_clock,
        session_clock=session_clock,
        control_clock=control_clock,
        token_factory=token_factory,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        http_client: httpx.AsyncClient | None = None
        active_delivery = push_delivery
        if active_delivery is None:
            http_client = httpx.AsyncClient(
                timeout=5,
                trust_env=False,
            )

            async def deliver(
                url: str,
                payload: dict[str, Any],
                headers: dict[str, str] | None = None,
            ) -> dict[str, Any]:
                assert http_client is not None
                result = await http_client.post(
                    url,
                    json=payload,
                    headers=headers or {},
                )
                result.raise_for_status()
                return result.json()

            active_delivery = deliver

        reaper = asyncio.create_task(_session_reaper(service))
        pusher = asyncio.create_task(
            _push_loop(service, active_delivery),
        )
        try:
            yield
        finally:
            for task in (reaper, pusher):
                task.cancel()
            for task in (reaper, pusher):
                with suppress(asyncio.CancelledError):
                    await task
            if http_client is not None:
                await http_client.aclose()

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

    @app.get("/mock/state")
    async def mock_state(request: Request) -> dict[str, object]:
        _require_control_auth(request)
        return service.control.state()

    @app.post("/mock/set_value")
    async def mock_set_value(request: Request) -> dict[str, bool]:
        return await _control_dispatch(request, service, "set_value")

    @app.post("/mock/trigger_alarm")
    async def mock_trigger_alarm(request: Request) -> dict[str, bool]:
        return await _control_dispatch(request, service, "trigger_alarm")

    @app.post("/mock/flap")
    async def mock_flap(request: Request) -> dict[str, bool]:
        return await _control_dispatch(request, service, "flap")

    @app.post("/mock/storm")
    async def mock_storm(request: Request) -> dict[str, bool]:
        return await _control_dispatch(request, service, "storm")

    @app.post("/mock/device_offline")
    async def mock_device_offline(request: Request) -> dict[str, bool]:
        return await _control_dispatch(request, service, "device_offline")

    @app.post("/mock/disconnect")
    async def mock_disconnect(request: Request) -> dict[str, bool]:
        return await _control_dispatch(request, service, "disconnect")

    @app.post("/mock/drop_recovery")
    async def mock_drop_recovery(request: Request) -> dict[str, bool]:
        return await _control_dispatch(request, service, "drop_recovery")

    @app.post("/mock/token_expire")
    async def mock_token_expire(request: Request) -> dict[str, bool]:
        return await _control_dispatch(request, service, "token_expire")

    @app.post("/mock/latency")
    async def mock_latency(request: Request) -> dict[str, bool]:
        return await _control_dispatch(request, service, "latency")

    @app.post("/mock/schema_variant")
    async def mock_schema_variant(request: Request) -> dict[str, bool]:
        return await _control_dispatch(request, service, "schema_variant")

    @app.post("/mock/reset")
    async def mock_reset(request: Request) -> dict[str, bool]:
        return await _control_dispatch(request, service, "reset")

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
    if service.control.disconnected:
        raise HTTPException(
            status_code=503,
            detail="Mock EMS is disconnected",
        )
    if service.control.latency_ms:
        await asyncio.sleep(service.control.latency_ms / 1_000)
    if service.control.disconnected:
        raise HTTPException(
            status_code=503,
            detail="Mock EMS is disconnected",
        )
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


def _require_control_auth(request: Request) -> None:
    """Optional shared-secret gate for /mock/* (issue #24).

    When MOCK_CONTROL_TOKEN is set, require matching X-Mock-Token header.
    Empty env keeps CI/e2e open for automation on trusted networks.
    """
    expected = os.environ.get("MOCK_CONTROL_TOKEN", "").strip()
    if not expected:
        return
    provided = request.headers.get("x-mock-token")
    if not isinstance(provided, str) or not hmac.compare_digest(
        provided,
        expected,
    ):
        raise HTTPException(status_code=401, detail="mock control unauthorized")


async def _control_dispatch(
    request: Request,
    service: MockEmsService,
    command: str,
) -> dict[str, bool]:
    _require_control_auth(request)
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError) as exc:
        raise _invalid_control() from exc
    if not isinstance(body, dict):
        raise _invalid_control()

    try:
        if command == "set_value":
            _require_control_fields(body, {"point_id", "value"})
            service.control.set_value(
                _control_string(body["point_id"]),
                _control_number(body["value"]),
                event_time=int(service.telemetry_clock()),
            )
        elif command == "trigger_alarm":
            if set(body) not in (
                {"point_id", "level"},
                {"point_id", "level", "content"},
            ):
                raise ValueError
            content = body.get("content", "Mock 手工告警")
            if not isinstance(content, str) or len(content) > 500:
                raise ValueError
            service.control.trigger_alarm(
                point_id=_control_string(body["point_id"]),
                level=_control_integer(body["level"], minimum=1, maximum=5),
                content=content,
                event_time=int(service.telemetry_clock()),
            )
        elif command == "flap":
            _require_control_fields(
                body,
                {"point_id", "times_per_min", "duration_s"},
            )
            service.control.flap(
                point_id=_control_string(body["point_id"]),
                times_per_min=_control_integer(
                    body["times_per_min"],
                    minimum=1,
                    maximum=6_000,
                ),
                duration_s=_control_integer(
                    body["duration_s"],
                    minimum=1,
                    maximum=86_400,
                ),
                event_time=int(service.telemetry_clock()),
            )
        elif command == "storm":
            _require_control_fields(body, {"per_min", "duration_s"})
            service.control.storm(
                per_min=_control_integer(
                    body["per_min"],
                    minimum=1,
                    maximum=6_000,
                ),
                duration_s=_control_integer(
                    body["duration_s"],
                    minimum=1,
                    maximum=86_400,
                ),
                event_time=int(service.telemetry_clock()),
            )
        elif command == "device_offline":
            _require_control_fields(body, {"device_id", "duration_s"})
            service.control.device_offline(
                _control_string(body["device_id"]),
                _control_integer(
                    body["duration_s"],
                    minimum=1,
                    maximum=86_400,
                ),
            )
        elif command == "disconnect":
            _require_control_fields(body, {"duration_s"})
            service.control.disconnect(
                _control_integer(
                    body["duration_s"],
                    minimum=1,
                    maximum=86_400,
                )
            )
        elif command == "drop_recovery":
            _require_control_fields(body, {"enabled"})
            enabled = body["enabled"]
            if not isinstance(enabled, bool):
                raise ValueError
            service.control.drop_recovery = enabled
        elif command == "token_expire":
            _require_control_fields(body, set())
            service.sessions.invalidate_all()
        elif command == "latency":
            _require_control_fields(body, {"ms"})
            service.control.latency_ms = _control_integer(
                body["ms"],
                minimum=0,
                maximum=60_000,
            )
        elif command == "schema_variant":
            _require_control_fields(
                body,
                {"page_key", "alarms_key", "spot_req_key"},
            )
            page_key = body["page_key"]
            alarms_key = body["alarms_key"]
            spot_req_key = body["spot_req_key"]
            if (
                page_key not in {"page_size", "page_num"}
                or alarms_key not in {"alarms", "alarm"}
                or spot_req_key not in {"resource_ids", "resource_id"}
            ):
                raise ValueError
            service.control.set_schema_variant(
                SchemaVariant(
                    page_key=page_key,
                    alarms_key=alarms_key,
                    spot_req_key=spot_req_key,
                )
            )
        elif command == "reset":
            _require_control_fields(body, set())
            service.control.reset()
            service.push.reset()
        else:
            raise ValueError
    except (KeyError, TypeError, ValueError) as exc:
        raise _invalid_control() from exc
    return {"ok": True}


def _invalid_control() -> HTTPException:
    return HTTPException(
        status_code=422,
        detail="invalid Mock EMS control command",
    )


def _require_control_fields(
    body: Mapping[str, Any],
    fields: set[str],
) -> None:
    if set(body) != fields:
        raise ValueError


def _control_string(value: Any) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError
    return value


def _control_integer(
    value: Any,
    *,
    minimum: int,
    maximum: int,
) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not minimum <= value <= maximum
    ):
        raise ValueError
    return value


def _control_number(value: Any) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
    ):
        raise ValueError
    return float(value)


def _require_fields(data: Mapping[str, Any], fields: set[str]) -> None:
    if set(data) != fields:
        raise ProtocolError(1)


async def _session_reaper(service: MockEmsService) -> None:
    while True:
        await asyncio.sleep(service.config.session_reap_interval_s)
        service.sessions.expire_stale()


async def _push_loop(
    service: MockEmsService,
    deliver: Delivery,
) -> None:
    while True:
        try:
            await service.push.push_once(
                deliver,
                timestamp=int(service.telemetry_clock()),
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            LOGGER.exception("Mock EMS push cycle failed")
        await asyncio.sleep(service.config.push_interval_s)


def _alarm_matches(
    item: Mapping[str, Any],
    *,
    begin: int,
    end: int,
    resource_ids: set[str],
    levels: set[int],
    event_types: set[int],
    recover_states: set[int],
    confirm_types: set[int],
    accept_states: set[int],
    masked_states: set[int],
    cep_states: set[int],
) -> bool:
    try:
        lifecycle_time = _alarm_lifecycle_time(item)
        alarm = item["event_alarm"]
        level = int(alarm["event_level"])
        event_type = int(alarm["event_type"])
        recover_state = 1 if item["msg_type"] == 1 else 0
        accept = item.get("event_accept") or {}
        accept_state = 1 if int(accept.get("accept_time", 0)) > 0 else 0
        confirm = item.get("event_confirm") or {}
        confirm_type = 1 if int(confirm.get("confirm_time", 0)) > 0 else 0
        masked = int(item.get("masked", 0))
        cep_processed = int(item.get("cep_processed", 0))
    except (KeyError, TypeError, ValueError):
        return False
    return (
        begin <= lifecycle_time <= end
        and item.get("resource_id") in resource_ids
        and (not levels or level in levels)
        and (not event_types or event_type in event_types)
        and (not recover_states or recover_state in recover_states)
        and (not confirm_types or confirm_type in confirm_types)
        and (not accept_states or accept_state in accept_states)
        and (not masked_states or masked in masked_states)
        and (not cep_states or cep_processed in cep_states)
    )


def _alarm_lifecycle_time(item: Mapping[str, Any]) -> int:
    msg_type = item.get("msg_type")
    section_name, time_name = {
        0: ("event_alarm", "event_time"),
        1: ("event_recover", "recover_time"),
        2: ("event_accept", "accept_time"),
        3: ("event_confirm", "confirm_time"),
    }[msg_type]
    section = item[section_name]
    value = section[time_name]
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("invalid alarm history time")
    return value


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


def _realtime_payload(
    point: Point,
    timestamp: int,
    value: float,
) -> dict[str, Any]:
    return {
        "resource_id": point.resource_id,
        "real_value": _value_string(value),
        "save_time": timestamp,
    }


def _value_string(value: float) -> str:
    if value.is_integer():
        return str(int(value))
    return format(value, "g")
