from __future__ import annotations

import asyncio
import json
import math
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from time import monotonic
from typing import Any, Protocol

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from redis.asyncio import Redis

from app.collector.backfill import (
    BackfillService,
    DatabaseBackfillRepository,
)
from app.collector.client import EmsNorthboundClient
from app.collector.config import DatabaseEmsConfigProvider
from app.collector.config_sync import (
    ConfigurationDriftMonitor,
    ConfigSyncCommandConsumer,
    ConfigSyncRuntime,
    ConfigSyncService,
    DatabaseConfigSyncRepository,
    build_configuration_drift_monitor,
)
from app.collector.hooks import RedisSessionHooks
from app.collector.ingress import (
    DatabaseIngressPolicyProvider,
    DatabaseKnownResourceProvider,
    EmsPushIngress,
    MAX_JSON_DEPTH,
    IngressRejection,
    PushObservation,
)
from app.collector.monitoring import (
    AlarmReconciler,
    DataFreshnessMonitor,
    DatabaseMonitoringRepository,
    PlatformAlarmPublisher,
)
from app.collector.session import EmsSessionManager
from app.collector.token_store import RedisTokenStore
from app.core.config import Settings, get_settings
from app.core.credentials import CredentialCipher
from app.core.leader import LeaderLease
from app.core.database import Database


_MAX_PUSH_BODY_BYTES = 4 * 1024 * 1024

# Stage budgets (issue #56). Reading the body is bounded generously because it
# includes network transfer of a page up to _MAX_PUSH_BODY_BYTES; the Redis and
# CPU stages stay tight so a dependency stall still fails fast. Total ACK
# latency is an SLO to observe, not a deadline to enforce across the upload.
_AUTHORIZE_TIMEOUT_S = 0.3
_BODY_READ_TIMEOUT_S = 5.0
_PROCESS_TIMEOUT_S = 0.5


class SessionManagerLifecycle(Protocol):
    @property
    def is_running(self) -> bool: ...

    @property
    def state(self) -> object: ...

    async def start(self) -> None: ...

    async def stop(self) -> None: ...


class ConfigSyncLifecycle(Protocol):
    @property
    def is_running(self) -> bool: ...

    async def start(self) -> None: ...

    async def stop(self) -> None: ...


def create_collector_app(
    settings: Settings | None = None,
    *,
    manager: SessionManagerLifecycle | None = None,
    database: Database | None = None,
    redis_client: Any | None = None,
    ems_client: EmsNorthboundClient | None = None,
    config_sync_runtime: ConfigSyncLifecycle | None = None,
    configuration_drift_monitor: (
        ConfigurationDriftMonitor | None
    ) = None,
    ingress: EmsPushIngress | None = None,
) -> FastAPI:
    resolved_settings = settings or get_settings()
    resolved_database = database or Database(
        resolved_settings,
        profile="collector",
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        active_manager = manager
        redis = redis_client
        active_ems_client = ems_client
        active_config_sync_runtime = config_sync_runtime
        active_drift_monitor = configuration_drift_monitor
        active_ingress = ingress
        leader_lease: LeaderLease | None = None
        ingress_self_monitor = None
        manager_started = False
        sync_started = False
        try:
            if active_manager is None:
                if redis is None:
                    redis = Redis.from_url(
                        resolved_settings.redis_url.get_secret_value(),
                        encoding="utf-8",
                        decode_responses=True,
                    )
                if active_ems_client is None:
                    active_ems_client = EmsNorthboundClient()
                session_hooks = RedisSessionHooks(redis)
                ingress_self_monitor = session_hooks.self_monitor
                active_manager = EmsSessionManager(
                    config_provider=DatabaseEmsConfigProvider(
                        database=resolved_database,
                        settings=resolved_settings,
                    ),
                    client=active_ems_client,
                    token_store=RedisTokenStore(redis),
                    hooks=session_hooks.as_hooks(),
                )
                sync_repository = DatabaseConfigSyncRepository(
                    resolved_database
                )
                sync_service = ConfigSyncService(
                    session_manager=active_manager,
                    client=active_ems_client,
                    repository=sync_repository,
                    self_monitor=session_hooks.self_monitor,
                )
                monitoring_repository = DatabaseMonitoringRepository(
                    resolved_database
                )
                collector_settings = (
                    await monitoring_repository.collector_runtime_settings()
                )
                platform_alarm_publisher = PlatformAlarmPublisher(
                    redis=redis
                )
                history_execution_lock = asyncio.Lock()
                reconciler = AlarmReconciler(
                    session_manager=active_manager,
                    client=active_ems_client,
                    repository=monitoring_repository,
                    redis=redis,
                    execution_lock=history_execution_lock,
                )
                backfill_service = BackfillService(
                    session_manager=active_manager,
                    client=active_ems_client,
                    repository=DatabaseBackfillRepository(
                        resolved_database
                    ),
                    redis=redis,
                    reconcile=reconciler.reconcile,
                    execution_lock=history_execution_lock,
                    batch_gap_s=(
                        collector_settings.backfill_batch_gap_s
                    ),
                )
                freshness_monitor = DataFreshnessMonitor(
                    redis=redis,
                    publisher=platform_alarm_publisher,
                    threshold_s=(
                        collector_settings.freshness_threshold_s
                    ),
                )
                active_config_sync_runtime = ConfigSyncRuntime(
                    service=sync_service,
                    consumer=ConfigSyncCommandConsumer(
                        redis=redis,
                        service=sync_service,
                        backfill_service=backfill_service,
                        platform_alarm_publisher=(
                            platform_alarm_publisher
                        ),
                    ),
                    reconciler=reconciler,
                    freshness_monitor=freshness_monitor,
                    reconcile_hour=collector_settings.reconcile_hour,
                    reconcile_minute=(
                        collector_settings.reconcile_minute
                    ),
                )
                if active_drift_monitor is None:
                    active_drift_monitor = (
                        await build_configuration_drift_monitor(
                            redis=redis,
                            trigger_compare=(
                                session_hooks.config_compare
                            ),
                        )
                    )
            should_build_ingress = (
                manager is None
                or (
                    redis_client is not None
                    and database is not None
                )
            )
            if (
                active_ingress is None
                and should_build_ingress
            ):
                if redis is None:
                    redis = Redis.from_url(
                        resolved_settings.redis_url.get_secret_value(),
                        encoding="utf-8",
                        decode_responses=True,
                    )
                policy_provider = DatabaseIngressPolicyProvider(
                    database=resolved_database,
                    env=resolved_settings.env,
                    self_monitor=ingress_self_monitor,
                    cipher=CredentialCipher(
                        resolved_settings.secret_key
                    ),
                )
                await policy_provider()
                known_resources = None
                if active_drift_monitor is not None:
                    known_resources = DatabaseKnownResourceProvider(
                        database=resolved_database,
                    )
                    await known_resources()
                active_ingress = EmsPushIngress(
                    redis=redis,
                    policy_provider=policy_provider,
                    drift_monitor=active_drift_monitor,
                    known_resources=known_resources,
                    self_monitor=ingress_self_monitor,
                )
            if redis is not None and leader_lease is None:
                # A second collector must fail fast: both would log into the
                # same EMS account, and EMS kicks the previous session off, so
                # the pair would knock each other offline forever (#68).
                leader_lease = LeaderLease(redis, role="collector")
                await leader_lease.acquire()
                await leader_lease.start_renewing()
            app.state.leader_lease = leader_lease
            app.state.session_manager = active_manager
            app.state.config_sync_runtime = (
                active_config_sync_runtime
            )
            app.state.configuration_drift_monitor = (
                active_drift_monitor
            )
            app.state.ingress = active_ingress
            if active_config_sync_runtime is not None:
                sync_started = True
                await active_config_sync_runtime.start()
            manager_started = True
            await active_manager.start()
            yield
        finally:
            try:
                if manager_started and active_manager is not None:
                    await active_manager.stop()
            finally:
                try:
                    if (
                        sync_started
                        and active_config_sync_runtime is not None
                    ):
                        await active_config_sync_runtime.stop()
                finally:
                    try:
                        if active_ingress is not None:
                            await active_ingress.aclose()
                    finally:
                        try:
                            if active_ems_client is not None:
                                await active_ems_client.aclose()
                        finally:
                            try:
                                # Released before Redis closes, so a standby
                                # can take over without waiting out the TTL.
                                if leader_lease is not None:
                                    await leader_lease.release()
                            finally:
                                try:
                                    if redis is not None:
                                        await redis.aclose()
                                finally:
                                    await resolved_database.dispose()

    app = FastAPI(
        title="动环监控平台采集服务",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.settings = resolved_settings
    app.state.database = resolved_database
    app.state.ingress = ingress

    @app.get(
        "/healthz",
        include_in_schema=False,
        response_model=None,
    )
    async def healthz() -> dict[str, str] | JSONResponse:
        active_manager = app.state.session_manager
        sync_runtime = app.state.config_sync_runtime
        lease = getattr(app.state, "leader_lease", None)
        # leader / standby / lease-lost are distinguishable, so an operator
        # can tell "correctly idle" from "should be running" (issue #68).
        role = "leader" if lease is None else lease.status.state.value
        if role == "lease-lost" or not active_manager.is_running or (
            sync_runtime is not None
            and not sync_runtime.is_running
        ):
            # Issue #28: omit session detail on the public push port.
            return JSONResponse(
                status_code=503,
                content={
                    "status": "error",
                    "service": "collector",
                    "role": role,
                },
            )
        return {"status": "ok", "service": "collector"}

    @app.post("/north/online_data_push")
    async def online_data_push(request: Request) -> dict[str, Any]:
        return await _handle_push(request, kind="data")

    @app.post("/north/online_alarm_push")
    async def online_alarm_push(request: Request) -> dict[str, Any]:
        return await _handle_push(request, kind="alarm")

    async def _handle_push(
        request: Request,
        *,
        kind: str,
    ) -> dict[str, Any]:
        active_ingress = app.state.ingress
        if active_ingress is None:
            return _push_error(1, "receiver unavailable")
        peer_ip = (
            request.client.host if request.client is not None else ""
        )
        token = request.headers.get("token")
        forwarded_for = request.headers.get("x-forwarded-for")
        stage = "authorize"
        started = monotonic()
        try:
            # Each stage carries its own budget. A single deadline spanning
            # network upload and processing cannot distinguish a slow 4 MiB
            # transfer from a stalled Redis, and made large legal pages fail
            # on links where the transfer alone outlasts it (issue #56).
            async with asyncio.timeout(_AUTHORIZE_TIMEOUT_S):
                policy = await active_ingress.authorize(
                    peer_ip=peer_ip,
                    token=token,
                    forwarded_for=forwarded_for,
                )
            stage = "read"
            read_started = monotonic()
            async with asyncio.timeout(_BODY_READ_TIMEOUT_S):
                body = await _read_push_body(request)
            read_ms = _elapsed_ms(read_started)
            stage = "process"
            async with asyncio.timeout(_PROCESS_TIMEOUT_S):
                # Signed pushes can only be checked once the body is known,
                # but still before it is parsed (issue #55).
                await active_ingress.verify_signature(
                    policy=policy,
                    method=request.method,
                    path=request.url.path,
                    body=body,
                    headers=request.headers,
                )
                parse_started = monotonic()
                payload = _parse_push_body(body)
                receive = (
                    active_ingress.receive_data
                    if kind == "data"
                    else active_ingress.receive_alarm
                )
                return await receive(
                    payload,
                    peer_ip=peer_ip,
                    token=token,
                    forwarded_for=forwarded_for,
                    authorized_policy=policy,
                    observed=PushObservation(
                        body_bytes=len(body),
                        read_ms=read_ms,
                        parse_ms=_elapsed_ms(parse_started),
                        started=started,
                    ),
                )
        except TimeoutError:
            await active_ingress.record_timeout(stage)
            return _push_error(1, f"{stage} timeout")
        except IngressRejection as exc:
            return _push_error(exc.code, exc.message)
        except ValueError:
            return _push_error(1, "request rejected")

    return app


def _elapsed_ms(since: float) -> int:
    return max(0, round((monotonic() - since) * 1000))


def _push_error(code: int, message: str) -> dict[str, Any]:
    return {
        "error_code": code,
        "error_msg": message,
        "data": {"status": False},
    }


async def _read_push_body(request: Request) -> bytes:
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared_size = int(content_length)
        except ValueError as exc:
            raise ValueError("invalid content length") from exc
        if (
            declared_size < 0
            or declared_size > _MAX_PUSH_BODY_BYTES
        ):
            raise ValueError("EMS push body is too large")

    body = bytearray()
    try:
        async for chunk in request.stream():
            _append_push_chunk(body, chunk)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("invalid EMS push body") from exc
    return bytes(body)


def _parse_push_body(body: bytes) -> object:
    """Parse strictly: duplicate keys and non-finite numbers are rejected.

    Issue #65: the default decoder silently keeps the last of a duplicated
    key, so two parsers reading the same bytes could disagree about what the
    request said.
    """
    try:
        text_body = body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("invalid EMS push encoding") from exc
    if not _json_nesting_within(text_body, maximum=MAX_JSON_DEPTH):
        raise ValueError("EMS push nesting is too deep")

    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate EMS push key")
            result[key] = value
        return result

    def reject_constant(_value: str) -> None:
        raise ValueError("invalid EMS push constant")

    def finite_float(value: str) -> float:
        parsed = float(value)
        if not math.isfinite(parsed):
            raise ValueError("invalid EMS push number")
        return parsed

    return json.loads(
        text_body,
        object_pairs_hook=unique_object,
        parse_constant=reject_constant,
        parse_float=finite_float,
    )


def _json_nesting_within(serialized: str, *, maximum: int) -> bool:
    depth = 0
    in_string = False
    escaped = False
    for character in serialized:
        if in_string:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                in_string = False
            continue
        if character == '"':
            in_string = True
        elif character in "[{":
            depth += 1
            if depth > maximum:
                return False
        elif character in "]}":
            depth -= 1
            if depth < 0:
                return False
    return True


def _append_push_chunk(
    body: bytearray,
    chunk: bytes,
) -> None:
    if len(body) + len(chunk) > _MAX_PUSH_BODY_BYTES:
        raise ValueError("EMS push body is too large")
    body.extend(chunk)
