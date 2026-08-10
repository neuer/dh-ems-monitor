"""Service boundaries the API composes against (issue #71).

Kept apart from the wiring and the routes so a change to what a service must
provide is reviewable without reading the request handlers, and so the routes
depend on an interface rather than on a concrete implementation.
"""

from __future__ import annotations

from datetime import datetime
from enum import IntEnum
from typing import Any, Protocol

from starlette.websockets import WebSocket

from app.api.auth import AuthenticationResult
from app.collector.backfill import BackfillJob
from app.collector.config_sync import SyncJobResult


class SyncDispatcher(Protocol):
    async def dispatch(
        self,
        *,
        username: str,
        client_ip: str,
    ) -> SyncJobResult: ...


class CommunicationStatus(IntEnum):
    OFFLINE = 0
    ONLINE = 1


class AuthenticationServiceProtocol(Protocol):
    async def login(
        self,
        *,
        username: str,
        password: str,
        client_ip: str,
    ) -> AuthenticationResult: ...


class BackfillDispatcherProtocol(Protocol):
    async def dispatch_manual(
        self,
        *,
        username: str,
        kind: str,
        window_start: datetime,
        window_end: datetime,
        point_ids: list[str] | None,
    ) -> tuple[BackfillJob, ...]: ...

    async def dispatch_initialize(
        self,
        *,
        username: str,
        alarm_days: int,
        data_days: int,
    ) -> tuple[BackfillJob, ...]: ...


class AssetServiceProtocol(Protocol):
    async def spaces_tree(self) -> list[dict[str, Any]]: ...

    async def devices(
        self,
        *,
        q: str | None,
        space_id: str | None,
        device_type: str | None,
        comm_status: int | None,
        page: int,
        page_size: int,
    ) -> dict[str, Any]: ...

    async def device(self, resource_id: str) -> dict[str, Any]: ...

    async def device_points(
        self,
        resource_id: str,
    ) -> list[dict[str, Any]]: ...

    async def point_values(
        self,
        resource_id: str,
        *,
        start: datetime,
        end: datetime,
        granularity: str,
    ) -> dict[str, Any]: ...


class OverviewServiceProtocol(Protocol):
    async def snapshot(self) -> dict[str, Any]: ...


class BigscreenServiceProtocol(Protocol):
    async def snapshot(self) -> dict[str, Any]: ...


class AlarmServiceProtocol(Protocol):
    async def active(self, **kwargs: Any) -> dict[str, Any]: ...

    async def history(self, **kwargs: Any) -> dict[str, Any]: ...

    async def detail(self, guid: str) -> dict[str, Any]: ...

    async def acknowledge(
        self,
        guids: list[str],
        *,
        username: str,
        note: str | None,
        client_ip: str,
    ) -> dict[str, Any]: ...

    async def close(
        self,
        guid: str,
        *,
        username: str,
        note: str,
        client_ip: str,
    ) -> dict[str, Any]: ...


class AlarmStatsServiceProtocol(Protocol):
    async def stats(self, **kwargs: Any) -> dict[str, Any]: ...


class ExportServiceProtocol(Protocol):
    async def create(self, **kwargs: Any) -> dict[str, Any]: ...

    async def list_for_user(
        self,
        username: str,
    ) -> list[dict[str, Any]]: ...

    async def prepare_download(
        self,
        job_id: int,
        username: str,
    ) -> Any: ...


class SystemServiceProtocol(Protocol):
    async def health(self) -> dict[str, Any]: ...

    async def jobs(self, *, kind: str) -> dict[str, Any]: ...

    async def settings(self) -> dict[str, Any]: ...

    async def update_settings(self, **kwargs: Any) -> dict[str, Any]: ...

    async def audit(self, **kwargs: Any) -> dict[str, Any]: ...


class SilenceServiceProtocol(Protocol):
    async def list(self, *, state: str) -> list[dict[str, Any]]: ...

    async def create(self, **kwargs: Any) -> dict[str, Any]: ...

    async def update(
        self,
        rule_id: int,
        **kwargs: Any,
    ) -> dict[str, Any]: ...

    async def delete(
        self,
        rule_id: int,
        *,
        username: str,
        client_ip: str,
    ) -> dict[str, bool]: ...

    async def quick(self, **kwargs: Any) -> dict[str, Any]: ...

    async def scope_options(
        self,
        *,
        scope_type: str,
        q: str,
        limit: int,
    ) -> list[dict[str, str]]: ...


class WebhookServiceProtocol(Protocol):
    async def list(self) -> list[dict[str, Any]]: ...

    async def create(self, **kwargs: Any) -> dict[str, Any]: ...

    async def update(
        self,
        endpoint_id: int,
        **kwargs: Any,
    ) -> dict[str, Any]: ...

    async def delete(
        self,
        endpoint_id: int,
        **kwargs: Any,
    ) -> dict[str, bool]: ...

    async def test(
        self,
        endpoint_id: int,
        **kwargs: Any,
    ) -> dict[str, Any]: ...

    async def deliveries(
        self,
        endpoint_id: int,
        *,
        page: int,
        page_size: int,
    ) -> dict[str, Any]: ...


class NotificationServiceProtocol(Protocol):
    async def matrix(self) -> list[dict[str, Any]]: ...

    async def update_matrix(
        self,
        rows: list[dict[str, Any]],
        **kwargs: Any,
    ) -> list[dict[str, Any]]: ...

    async def groups(self) -> list[dict[str, Any]]: ...

    async def create_group(self, **kwargs: Any) -> dict[str, Any]: ...

    async def update_group(
        self,
        group_id: int,
        **kwargs: Any,
    ) -> dict[str, Any]: ...

    async def delete_group(
        self,
        group_id: int,
        **kwargs: Any,
    ) -> dict[str, bool]: ...

    async def logs(self, **kwargs: Any) -> dict[str, Any]: ...

    async def template_preview(
        self,
        *,
        level: int,
    ) -> dict[str, Any]: ...

    async def test(self, **kwargs: Any) -> dict[str, Any]: ...


class WebSocketGatewayProtocol(Protocol):
    async def start(self) -> None: ...

    async def stop(self) -> None: ...

    async def serve(self, websocket: WebSocket) -> None: ...
