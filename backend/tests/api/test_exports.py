from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from cryptography.fernet import Fernet
from httpx import ASGITransport, AsyncClient

from app.api.application import create_app
from app.api.auth import AuthenticatedPrincipal, JwtCodec
from app.core.config import Settings
from app.services.exports import (
    ExportDownload,
    ExportJobService,
    ExportNotFoundError,
    InvalidExportRequestError,
)


NOW = datetime(2026, 7, 26, 8, 0, tzinfo=UTC)


@dataclass
class FakeExportRepository:
    existing_points: tuple[str, ...] = ("point-a",)
    created: list[dict[str, Any]] = field(default_factory=list)
    jobs: list[dict[str, Any]] = field(default_factory=list)

    async def existing_point_ids(
        self,
        point_ids: tuple[str, ...],
    ) -> tuple[str, ...]:
        return tuple(
            point_id
            for point_id in point_ids
            if point_id in self.existing_points
        )

    async def create(
        self,
        *,
        kind: str,
        params: dict[str, Any],
        username: str,
        client_ip: str,
    ) -> dict[str, Any]:
        call = {
            "kind": kind,
            "params": params,
            "username": username,
            "client_ip": client_ip,
        }
        self.created.append(call)
        return {
            "id": 41,
            "kind": kind,
            "params": params,
            "status": "queued",
            "row_count": None,
            "error": None,
            "created_at": NOW,
            "expires_at": None,
        }

    async def list_for_user(
        self,
        username: str,
    ) -> tuple[dict[str, Any], ...]:
        assert username == "viewer1"
        return tuple(self.jobs)

    async def get_download(
        self,
        job_id: int,
        username: str,
    ) -> dict[str, Any] | None:
        assert username == "viewer1"
        return next(
            (job for job in self.jobs if job["id"] == job_id),
            None,
        )


@dataclass
class FakeNotifier:
    calls: list[int] = field(default_factory=list)
    error: Exception | None = None

    async def notify(self, job_id: int) -> None:
        self.calls.append(job_id)
        if self.error is not None:
            raise self.error


@pytest.mark.asyncio
async def test_point_export_normalizes_curve_window_and_survives_wake_failure(
) -> None:
    repository = FakeExportRepository()
    notifier = FakeNotifier(error=RuntimeError("redis DSN"))
    service = ExportJobService(
        repository=repository,
        notifier=notifier,
        export_dir=Path("/var/lib/dcm/exports"),
        wall_clock=lambda: NOW,
    )

    result = await service.create(
        kind="point_data",
        params={
            "point_ids": ["point-a", "point-a"],
            "start": (NOW - timedelta(days=90)).isoformat(),
            "end": NOW.isoformat(),
            "granularity": "auto",
        },
        username="viewer1",
        client_ip="10.0.0.8",
    )

    assert result["status"] == "queued"
    assert notifier.calls == [41]
    assert repository.created[0]["params"] == {
        "point_ids": ["point-a"],
        "start": "2026-04-27T08:00:00Z",
        "end": "2026-07-26T08:00:00Z",
        "granularity": "5m",
    }


@pytest.mark.asyncio
async def test_export_requests_are_strict_bounded_and_require_existing_points(
) -> None:
    service = ExportJobService(
        repository=FakeExportRepository(existing_points=()),
        notifier=FakeNotifier(),
        export_dir=Path("/var/lib/dcm/exports"),
        wall_clock=lambda: NOW,
    )
    invalid = [
        (
            "point_data",
            {
                "point_ids": ["missing"],
                "start": (NOW - timedelta(days=1)).isoformat(),
                "end": NOW.isoformat(),
                "granularity": "auto",
            },
        ),
        (
            "point_data",
            {
                "point_ids": ["point-a"],
                "start": (NOW - timedelta(days=2)).isoformat(),
                "end": NOW.isoformat(),
                "granularity": "raw",
                "extra": True,
            },
        ),
        (
            "alarm_list",
            {
                "from": (NOW - timedelta(days=366)).isoformat(),
                "to": NOW.isoformat(),
            },
        ),
        (
            "alarm_list",
            {
                "from": (NOW - timedelta(days=1)).isoformat(),
                "to": NOW.isoformat(),
                "levels": [0],
            },
        ),
    ]
    for kind, params in invalid:
        with pytest.raises(InvalidExportRequestError):
            await service.create(
                kind=kind,
                params=params,
                username="viewer1",
                client_ip="10.0.0.8",
            )


@pytest.mark.asyncio
async def test_alarm_export_preserves_the_current_history_filter() -> None:
    repository = FakeExportRepository()
    service = ExportJobService(
        repository=repository,
        notifier=FakeNotifier(),
        export_dir=Path("/var/lib/dcm/exports"),
        wall_clock=lambda: NOW,
    )

    await service.create(
        kind="alarm_list",
        params={
            "from": (NOW - timedelta(days=30)).isoformat(),
            "to": NOW.isoformat(),
            "levels": [3, 1, 3],
            "types": [21, 2],
            "recovered": True,
            "acked": False,
            "include_silenced": False,
            "q": "UPS_01",
            "sort": "level",
            "order": "asc",
        },
        username="viewer1",
        client_ip="10.0.0.8",
    )

    assert repository.created[0]["params"] == {
        "from": "2026-06-26T08:00:00Z",
        "to": "2026-07-26T08:00:00Z",
        "levels": [1, 3],
        "types": [2, 21],
        "recovered": True,
        "acked": False,
        "include_silenced": False,
        "q": "UPS_01",
        "sort": "level",
        "order": "asc",
    }


def settings(export_dir: Path) -> Settings:
    return Settings(
        database_url=(
            "postgresql+asyncpg://tester:testpass@database:5432/testdb"
        ),
        redis_url="redis://cache:6379/3",
        secret_key=Fernet.generate_key().decode("ascii"),
        jwt_secret="test-jwt-secret-with-enough-entropy",
        mock_ad=True,
        mock_ad_users="viewer1:viewer:viewpass",
        export_dir=export_dir,
        _env_file=None,
    )


def bearer(codec: JwtCodec) -> dict[str, str]:
    token = codec.issue(
        AuthenticatedPrincipal(
            username="viewer1",
            display_name="Viewer",
            role="viewer",
        )
    )
    return {"Authorization": f"Bearer {token}"}


@dataclass
class FakeExportService:
    file_path: Path
    calls: list[tuple[str, Any]] = field(default_factory=list)

    async def create(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("create", kwargs))
        return {
            "id": 41,
            "kind": "alarm_list",
            "params": kwargs["params"],
            "status": "queued",
            "row_count": None,
            "error": None,
            "created_at": NOW.isoformat().replace("+00:00", "Z"),
            "expires_at": None,
        }

    async def list_for_user(self, username: str) -> list[dict[str, Any]]:
        self.calls.append(("list", username))
        return []

    async def prepare_download(
        self,
        job_id: int,
        username: str,
    ) -> ExportDownload:
        self.calls.append(("download", (job_id, username)))
        if job_id != 41:
            raise ExportNotFoundError
        return ExportDownload(
            path=self.file_path,
            filename="告警导出_41.xlsx",
        )


@pytest.mark.asyncio
async def test_export_routes_authenticate_queue_list_and_stream_download(
    tmp_path: Path,
) -> None:
    file_path = tmp_path / "job.xlsx"
    file_path.write_bytes(b"PK-safe-xlsx")
    service = FakeExportService(file_path)
    resolved = settings(tmp_path)
    codec = JwtCodec(
        secret=resolved.jwt_secret.get_secret_value(),
        expire_hours=8,
        wall_clock=lambda: NOW,
    )
    app = create_app(
        settings=resolved,
        token_codec=codec,
        export_service=service,
    )
    transport = ASGITransport(app=app)

    async with AsyncClient(
        transport=transport,
        base_url="http://testserver",
    ) as client:
        assert (await client.get("/api/v1/exports")).status_code == 401
        created = await client.post(
            "/api/v1/exports",
            headers=bearer(codec),
            json={
                "kind": "alarm_list",
                "params": {
                    "from": (NOW - timedelta(days=1)).isoformat(),
                    "to": NOW.isoformat(),
                },
            },
        )
        listed = await client.get(
            "/api/v1/exports",
            headers=bearer(codec),
        )
        downloaded = await client.get(
            "/api/v1/exports/41/download",
            headers=bearer(codec),
        )
        missing = await client.get(
            "/api/v1/exports/42/download",
            headers=bearer(codec),
        )

    assert created.status_code == 202
    assert listed.status_code == 200
    assert downloaded.content == b"PK-safe-xlsx"
    assert downloaded.headers["content-type"].startswith(
        "application/vnd.openxmlformats-officedocument"
    )
    assert "filename*=UTF-8''" in downloaded.headers[
        "content-disposition"
    ]
    assert missing.status_code == 404
