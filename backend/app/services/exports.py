from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, Protocol

from sqlalchemy import text

from app.api.assets import select_granularity


LOGGER = logging.getLogger(__name__)
MAX_EXPORT_WINDOW = timedelta(days=365)
RAW_RETENTION = timedelta(days=90)
MAX_POINT_IDS = 100
MAX_LIST_JOBS = 100
EXPORT_STREAM = "dcm:worker:exports"
ExportKind = Literal["point_data", "alarm_list"]


class InvalidExportRequestError(ValueError):
    """An export request is outside the bounded contract."""


class ExportNotFoundError(LookupError):
    """An export job or retained file is unavailable to this user."""


class ExportNotReadyError(RuntimeError):
    """An export exists but has not produced a downloadable file."""


@dataclass(frozen=True, slots=True)
class ExportDownload:
    path: Path
    filename: str


class ExportRepository(Protocol):
    async def existing_point_ids(
        self,
        point_ids: tuple[str, ...],
    ) -> tuple[str, ...]: ...

    async def create(
        self,
        *,
        kind: str,
        params: dict[str, Any],
        username: str,
        client_ip: str,
    ) -> Mapping[str, Any]: ...

    async def list_for_user(
        self,
        username: str,
    ) -> tuple[Mapping[str, Any], ...]: ...

    async def get_download(
        self,
        job_id: int,
        username: str,
    ) -> Mapping[str, Any] | None: ...


class ExportNotifier(Protocol):
    async def notify(self, job_id: int) -> None: ...


class DatabaseProvider(Protocol):
    def session(self) -> Any: ...


class DatabaseExportJobRepository:
    def __init__(self, database: DatabaseProvider) -> None:
        self._database = database

    async def existing_point_ids(
        self,
        point_ids: tuple[str, ...],
    ) -> tuple[str, ...]:
        async with self._database.session() as session:
            result = await session.execute(
                text(
                    """
                    SELECT resource_id
                    FROM points
                    WHERE resource_id = ANY(CAST(:point_ids AS text[]))
                      AND NOT is_deleted
                    ORDER BY resource_id
                    """
                ),
                {"point_ids": list(point_ids)},
            )
        return tuple(row[0] for row in result.all())

    async def create(
        self,
        *,
        kind: str,
        params: dict[str, Any],
        username: str,
        client_ip: str,
    ) -> Mapping[str, Any]:
        encoded_params = json.dumps(
            params,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        async with self._database.session() as session:
            result = await session.execute(
                text(
                    """
                    INSERT INTO export_jobs (
                      kind, params, created_by
                    )
                    VALUES (
                      :kind, CAST(:params AS jsonb), :username
                    )
                    RETURNING
                      id, kind, params, status, row_count, error,
                      created_at, expires_at
                    """
                ),
                {
                    "kind": kind,
                    "params": encoded_params,
                    "username": username,
                },
            )
            row = result.mappings().one()
            await session.execute(
                text(
                    """
                    INSERT INTO audit_logs (
                      username, action, object_type, object_id,
                      before, after, client_ip
                    )
                    VALUES (
                      :username, 'export', 'export_job',
                      :object_id, NULL, CAST(:after AS jsonb),
                      CAST(:client_ip AS inet)
                    )
                    """
                ),
                {
                    "username": username,
                    "object_id": str(row["id"]),
                    "after": json.dumps(
                        {
                            "kind": kind,
                            "params": params,
                        },
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                    "client_ip": client_ip,
                },
            )
            await session.commit()
        return row

    async def list_for_user(
        self,
        username: str,
    ) -> tuple[Mapping[str, Any], ...]:
        async with self._database.session() as session:
            result = await session.execute(
                text(
                    """
                    SELECT
                      id, kind, params, status, row_count, error,
                      created_at, expires_at
                    FROM export_jobs
                    WHERE created_by = :username
                    ORDER BY created_at DESC, id DESC
                    LIMIT :limit
                    """
                ),
                {
                    "username": username,
                    "limit": MAX_LIST_JOBS,
                },
            )
        return tuple(result.mappings().all())

    async def get_download(
        self,
        job_id: int,
        username: str,
    ) -> Mapping[str, Any] | None:
        async with self._database.session() as session:
            result = await session.execute(
                text(
                    """
                    SELECT
                      id, kind, status, file_path, row_count,
                      error, created_at, expires_at
                    FROM export_jobs
                    WHERE id = :job_id
                      AND created_by = :username
                    """
                ),
                {
                    "job_id": job_id,
                    "username": username,
                },
            )
        return result.mappings().one_or_none()


class RedisExportNotifier:
    def __init__(self, redis: Any) -> None:
        self._redis = redis

    async def notify(self, job_id: int) -> None:
        if isinstance(job_id, bool) or not isinstance(job_id, int) or job_id < 1:
            raise ValueError("invalid export job id")
        await self._redis.xadd(
            EXPORT_STREAM,
            {"job_id": str(job_id)},
            maxlen=10_000,
            approximate=True,
        )


class ExportJobService:
    def __init__(
        self,
        *,
        repository: ExportRepository,
        notifier: ExportNotifier,
        export_dir: Path,
        wall_clock: Any = lambda: datetime.now(UTC),
    ) -> None:
        self._repository = repository
        self._notifier = notifier
        self._export_dir = _export_root(export_dir)
        self._wall_clock = wall_clock

    async def create(
        self,
        *,
        kind: str,
        params: object,
        username: str,
        client_ip: str,
    ) -> dict[str, Any]:
        normalized_username = _text(
            username,
            "username",
            maximum=256,
        )
        normalized_client_ip = _text(
            client_ip,
            "client ip",
            maximum=64,
        )
        now = _aware_utc(self._wall_clock(), "clock")
        if kind == "point_data":
            normalized = _point_params(params, now=now)
            point_ids = tuple(normalized["point_ids"])
            existing = await self._repository.existing_point_ids(
                point_ids
            )
            if set(existing) != set(point_ids):
                raise InvalidExportRequestError(
                    "export point does not exist"
                )
        elif kind == "alarm_list":
            normalized = _alarm_params(params, now=now)
        else:
            raise InvalidExportRequestError("invalid export kind")
        row = await self._repository.create(
            kind=kind,
            params=normalized,
            username=normalized_username,
            client_ip=normalized_client_ip,
        )
        payload = _job_payload(row)
        try:
            await self._notifier.notify(payload["id"])
        except Exception as exc:
            LOGGER.warning(
                "export wake notification failed: %s",
                type(exc).__name__,
            )
        return payload

    async def list_for_user(
        self,
        username: str,
    ) -> list[dict[str, Any]]:
        normalized = _text(username, "username", maximum=256)
        rows = await self._repository.list_for_user(normalized)
        if len(rows) > MAX_LIST_JOBS:
            raise RuntimeError("too many export jobs returned")
        return [_job_payload(row) for row in rows]

    async def prepare_download(
        self,
        job_id: int,
        username: str,
    ) -> ExportDownload:
        if (
            isinstance(job_id, bool)
            or not isinstance(job_id, int)
            or job_id < 1
        ):
            raise ExportNotFoundError
        normalized = _text(username, "username", maximum=256)
        row = await self._repository.get_download(job_id, normalized)
        if row is None:
            raise ExportNotFoundError
        status = row.get("status")
        if status != "success":
            if status in {"queued", "running", "failed"}:
                raise ExportNotReadyError
            raise RuntimeError("invalid export job status")
        expires_at = _aware_utc(row.get("expires_at"), "expires at")
        if expires_at <= _aware_utc(self._wall_clock(), "clock"):
            raise ExportNotFoundError
        file_name = _file_name(row.get("file_path"))
        root = self._export_dir.resolve()
        try:
            candidate = (root / file_name).resolve(strict=True)
        except OSError:
            raise ExportNotFoundError from None
        if (
            candidate.parent != root
            or not candidate.is_file()
        ):
            raise ExportNotFoundError
        kind = row.get("kind")
        prefix = {
            "point_data": "测点数据导出",
            "alarm_list": "告警列表导出",
        }.get(kind)
        if prefix is None:
            raise RuntimeError("invalid export job kind")
        return ExportDownload(
            path=candidate,
            filename=f"{prefix}_{job_id}.xlsx",
        )


def _point_params(params: object, *, now: datetime) -> dict[str, Any]:
    value = _exact_object(
        params,
        required={"point_ids", "start", "end", "granularity"},
        allowed={"point_ids", "start", "end", "granularity"},
    )
    raw_ids = value["point_ids"]
    if (
        not isinstance(raw_ids, list)
        or not 1 <= len(raw_ids) <= MAX_POINT_IDS
    ):
        raise InvalidExportRequestError("invalid export point ids")
    point_ids: list[str] = []
    seen: set[str] = set()
    for raw_id in raw_ids:
        point_id = _text(raw_id, "point id", maximum=256)
        if point_id not in seen:
            point_ids.append(point_id)
            seen.add(point_id)
    start = _parse_time(value["start"], "start")
    end = _parse_time(value["end"], "end")
    span = _window(start, end, now=now)
    requested = value["granularity"]
    if requested not in {"auto", "raw", "5m", "1h"}:
        raise InvalidExportRequestError("invalid export granularity")
    resolved = select_granularity(str(requested), span)
    raw_cutoff = now - RAW_RETENTION
    if requested == "auto" and resolved == "raw" and start < raw_cutoff:
        resolved = "5m"
    if (
        resolved == "raw"
        and (span > timedelta(hours=24) or start < raw_cutoff)
        or resolved == "5m"
        and span > timedelta(days=90)
    ):
        raise InvalidExportRequestError("invalid export time window")
    if resolved != "raw":
        start_bucket = _bucket_floor(start, resolved)
        end_bucket = _bucket_floor(end, resolved)
        if (
            start != start_bucket
            and start < raw_cutoff
            or end != end_bucket
            and end_bucket < raw_cutoff
        ):
            raise InvalidExportRequestError(
                "old export aggregate windows require aligned boundaries"
            )
    return {
        "point_ids": point_ids,
        "start": _iso_utc(start),
        "end": _iso_utc(end),
        "granularity": resolved,
    }


def _alarm_params(params: object, *, now: datetime) -> dict[str, Any]:
    allowed = {
        "from",
        "to",
        "levels",
        "types",
        "recovered",
        "acked",
        "include_silenced",
        "q",
        "sort",
        "order",
    }
    value = _exact_object(
        params,
        required={"from", "to"},
        allowed=allowed,
    )
    begin = _parse_time(value["from"], "from")
    end = _parse_time(value["to"], "to")
    _window(begin, end, now=now)
    levels = _integer_list(
        value.get("levels", []),
        "levels",
        minimum=1,
        maximum=5,
        maximum_items=5,
    )
    types = _integer_list(
        value.get("types", []),
        "types",
        minimum=-32_768,
        maximum=32_767,
        maximum_items=128,
    )
    recovered = _optional_bool(value.get("recovered"), "recovered")
    acked = _optional_bool(value.get("acked"), "acked")
    include_silenced = value.get("include_silenced", True)
    if not isinstance(include_silenced, bool):
        raise InvalidExportRequestError(
            "invalid export include_silenced"
        )
    query = value.get("q")
    if query is not None:
        query = _text(query, "query", maximum=256).strip()
        if not query:
            query = None
    sort = value.get("sort", "time")
    order = value.get("order", "desc")
    if sort not in {"level", "time"} or order not in {"asc", "desc"}:
        raise InvalidExportRequestError("invalid export sort")
    return {
        "from": _iso_utc(begin),
        "to": _iso_utc(end),
        "levels": levels,
        "types": types,
        "recovered": recovered,
        "acked": acked,
        "include_silenced": include_silenced,
        "q": query,
        "sort": sort,
        "order": order,
    }


def _job_payload(row: Mapping[str, Any]) -> dict[str, Any]:
    expected = {
        "id",
        "kind",
        "params",
        "status",
        "row_count",
        "error",
        "created_at",
        "expires_at",
    }
    if set(row) != expected:
        raise RuntimeError("invalid export job record")
    job_id = row.get("id")
    if isinstance(job_id, bool) or not isinstance(job_id, int) or job_id < 1:
        raise RuntimeError("invalid export job id")
    kind = row.get("kind")
    if kind not in {"point_data", "alarm_list"}:
        raise RuntimeError("invalid export job kind")
    params = row.get("params")
    if not isinstance(params, dict):
        raise RuntimeError("invalid export job params")
    status = row.get("status")
    if status not in {"queued", "running", "success", "failed"}:
        raise RuntimeError("invalid export job status")
    row_count = row.get("row_count")
    error = row.get("error")
    expires_at = row.get("expires_at")
    if status == "success":
        if (
            isinstance(row_count, bool)
            or not isinstance(row_count, int)
            or row_count < 0
            or error is not None
            or expires_at is None
        ):
            raise RuntimeError("invalid successful export job")
    elif status == "failed":
        if (
            row_count is not None
            or not isinstance(error, str)
            or not error
            or len(error) > 128
            or expires_at is not None
        ):
            raise RuntimeError("invalid failed export job")
    elif row_count is not None or error is not None or expires_at is not None:
        raise RuntimeError("invalid pending export job")
    return {
        "id": job_id,
        "kind": kind,
        "params": params,
        "status": status,
        "row_count": row_count,
        "error": error,
        "created_at": _iso_utc(
            _aware_utc(row.get("created_at"), "created at")
        ),
        "expires_at": (
            None
            if expires_at is None
            else _iso_utc(_aware_utc(expires_at, "expires at"))
        ),
    }


def _exact_object(
    value: object,
    *,
    required: set[str],
    allowed: set[str],
) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise InvalidExportRequestError("invalid export params")
    keys = set(value)
    if not required <= keys or not keys <= allowed:
        raise InvalidExportRequestError("invalid export params")
    try:
        encoded = json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        )
    except (TypeError, ValueError) as exc:
        raise InvalidExportRequestError("invalid export params") from exc
    if len(encoded.encode("utf-8")) > 8_192:
        raise InvalidExportRequestError("export params are too large")
    return dict(value)


def _window(
    begin: datetime,
    end: datetime,
    *,
    now: datetime,
) -> timedelta:
    span = end - begin
    if (
        span <= timedelta(0)
        or span > MAX_EXPORT_WINDOW
        or begin < now - MAX_EXPORT_WINDOW
        or end > now + timedelta(minutes=5)
    ):
        raise InvalidExportRequestError("invalid export time window")
    return span


def _integer_list(
    value: object,
    field: str,
    *,
    minimum: int,
    maximum: int,
    maximum_items: int,
) -> list[int]:
    if not isinstance(value, list) or len(value) > maximum_items:
        raise InvalidExportRequestError(f"invalid export {field}")
    result: set[int] = set()
    for item in value:
        if (
            isinstance(item, bool)
            or not isinstance(item, int)
            or not minimum <= item <= maximum
        ):
            raise InvalidExportRequestError(f"invalid export {field}")
        result.add(item)
    return sorted(result)


def _optional_bool(value: object, field: str) -> bool | None:
    if value is None or isinstance(value, bool):
        return value
    raise InvalidExportRequestError(f"invalid export {field}")


def _parse_time(value: object, field: str) -> datetime:
    if not isinstance(value, str) or len(value) > 64:
        raise InvalidExportRequestError(f"invalid export {field}")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise InvalidExportRequestError(
            f"invalid export {field}"
        ) from exc
    return _aware_utc(parsed, field)


def _aware_utc(value: object, field: str) -> datetime:
    if (
        not isinstance(value, datetime)
        or value.tzinfo is None
        or value.utcoffset() is None
    ):
        error = (
            InvalidExportRequestError
            if field in {"start", "end", "from", "to", "clock"}
            else RuntimeError
        )
        raise error(f"invalid export {field}")
    return value.astimezone(UTC)


def _bucket_floor(value: datetime, granularity: str) -> datetime:
    if granularity == "5m":
        return value.replace(
            minute=(value.minute // 5) * 5,
            second=0,
            microsecond=0,
        )
    if granularity == "1h":
        return value.replace(minute=0, second=0, microsecond=0)
    raise InvalidExportRequestError("invalid export granularity")


def _text(value: object, field: str, *, maximum: int) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > maximum
        or any(ord(character) < 32 for character in value)
    ):
        raise InvalidExportRequestError(f"invalid export {field}")
    return value


def _iso_utc(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _export_root(value: object) -> Path:
    if not isinstance(value, Path):
        value = Path(str(value))
    if not value.is_absolute() or value == Path("/"):
        raise ValueError("EXPORT_DIR must be an absolute subdirectory")
    return value


def _file_name(value: object) -> str:
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= 255
        or Path(value).name != value
        or not value.endswith(".xlsx")
        or any(
            not (
                character.isascii()
                and (
                    character.isalnum()
                    or character in {"-", "_", "."}
                )
            )
            for character in value
        )
    ):
        raise RuntimeError("invalid export file path")
    return value
