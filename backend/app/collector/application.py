from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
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
    IngressRejection,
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
from app.core.database import Database


_MAX_PUSH_BODY_BYTES = 4 * 1024 * 1024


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
    resolved_database = database or Database(resolved_settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        active_manager = manager
        redis = redis_client
        active_ems_client = ems_client
        active_config_sync_runtime = config_sync_runtime
        active_drift_monitor = configuration_drift_monitor
        active_ingress = ingress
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
                )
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
        state = active_manager.state
        state_value = getattr(state, "value", str(state))
        if not active_manager.is_running or (
            sync_runtime is not None
            and not sync_runtime.is_running
        ):
            return JSONResponse(
                status_code=503,
                content={
                    "status": "error",
                    "service": "collector",
                    "session": state_value,
                },
            )
        return {"status": "ok", "service": "collector"}

    @app.post("/north/online_data_push")
    async def online_data_push(request: Request) -> dict[str, Any]:
        active_ingress = app.state.ingress
        if active_ingress is None:
            return {
                "error_code": 1,
                "error_msg": "receiver unavailable",
                "data": {"status": False},
            }
        try:
            async with asyncio.timeout(0.18):
                peer_ip = (
                    request.client.host
                    if request.client is not None
                    else ""
                )
                token = request.headers.get("token")
                forwarded_for = request.headers.get(
                    "x-forwarded-for"
                )
                policy = await active_ingress.authorize(
                    peer_ip=peer_ip,
                    token=token,
                    forwarded_for=forwarded_for,
                )
                payload = await _read_push_json(request)
                return await active_ingress.receive_data(
                    payload,
                    peer_ip=peer_ip,
                    token=token,
                    forwarded_for=forwarded_for,
                    authorized_policy=policy,
                )
        except TimeoutError:
            return {
                "error_code": 1,
                "error_msg": "receiver timeout",
                "data": {"status": False},
            }
        except IngressRejection as exc:
            return {
                "error_code": exc.code,
                "error_msg": exc.message,
                "data": {"status": False},
            }
        except ValueError:
            return {
                "error_code": 1,
                "error_msg": "request rejected",
                "data": {"status": False},
            }

    @app.post("/north/online_alarm_push")
    async def online_alarm_push(request: Request) -> dict[str, Any]:
        active_ingress = app.state.ingress
        if active_ingress is None:
            return {
                "error_code": 1,
                "error_msg": "receiver unavailable",
                "data": {"status": False},
            }
        try:
            async with asyncio.timeout(0.18):
                peer_ip = (
                    request.client.host
                    if request.client is not None
                    else ""
                )
                token = request.headers.get("token")
                forwarded_for = request.headers.get(
                    "x-forwarded-for"
                )
                policy = await active_ingress.authorize(
                    peer_ip=peer_ip,
                    token=token,
                    forwarded_for=forwarded_for,
                )
                payload = await _read_push_json(request)
                return await active_ingress.receive_alarm(
                    payload,
                    peer_ip=peer_ip,
                    token=token,
                    forwarded_for=forwarded_for,
                    authorized_policy=policy,
                )
        except TimeoutError:
            return {
                "error_code": 1,
                "error_msg": "receiver timeout",
                "data": {"status": False},
            }
        except IngressRejection as exc:
            return {
                "error_code": exc.code,
                "error_msg": exc.message,
                "data": {"status": False},
            }
        except ValueError:
            return {
                "error_code": 1,
                "error_msg": "request rejected",
                "data": {"status": False},
            }

    return app


async def _read_push_json(request: Request) -> object:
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
    return json.loads(body)


def _append_push_chunk(
    body: bytearray,
    chunk: bytes,
) -> None:
    if len(body) + len(chunk) > _MAX_PUSH_BODY_BYTES:
        raise ValueError("EMS push body is too large")
    body.extend(chunk)
