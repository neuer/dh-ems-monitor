from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import uuid
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from openpyxl import Workbook
from sqlalchemy import text

from app.api.alarms import (
    alarm_search_event_types,
    escape_alarm_query,
)
from app.services.exports import EXPORT_STREAM


LOGGER = logging.getLogger(__name__)
SHANGHAI = ZoneInfo("Asia/Shanghai")
POINT_ROW_LIMIT = 500_000
ALARM_ROW_LIMIT = 50_000
RETENTION = timedelta(days=7)
POLL_BLOCK_MS = 1_000
CLEANUP_INTERVAL = timedelta(hours=1)
_FILE_NAME = re.compile(r"^export-\d+-[0-9a-f]{32}\.xlsx$")
_PARTIAL_NAME = re.compile(
    r"^\.export-\d+-[0-9a-f]{32}\.xlsx\.partial$"
)


class ExportSourceDataError(RuntimeError):
    """Stored export state or source data is invalid."""


class ExportRepository(Protocol):
    async def claim_next(self) -> Mapping[str, Any] | None: ...

    def iter_rows(
        self,
        job: Mapping[str, Any],
    ) -> AsyncIterator[Mapping[str, Any]]: ...

    async def complete(
        self,
        *,
        job_id: int,
        file_path: str,
        row_count: int,
        expires_at: datetime,
    ) -> None: ...

    async def fail(self, job_id: int, error: str) -> None: ...

    async def completion_matches(
        self,
        *,
        job_id: int,
        file_path: str,
        row_count: int,
    ) -> bool: ...

    async def successful_files(self) -> frozenset[str]: ...

    async def expired_files(
        self,
        now: datetime,
    ) -> tuple[Mapping[str, Any], ...]: ...

    async def clear_file(self, job_id: int) -> None: ...


class DatabaseProvider(Protocol):
    def session(self) -> Any: ...


class DatabaseExportRepository:
    def __init__(self, database: DatabaseProvider) -> None:
        self._database = database

    async def reset_interrupted(self) -> int:
        async with self._database.session() as session:
            result = await session.execute(
                text(
                    """
                    UPDATE export_jobs
                    SET status = 'queued',
                        file_path = NULL,
                        row_count = NULL,
                        error = NULL,
                        expires_at = NULL
                    WHERE status = 'running'
                    """
                )
            )
            await session.commit()
        rowcount = result.rowcount
        if isinstance(rowcount, bool) or not isinstance(rowcount, int):
            raise RuntimeError("invalid export recovery result")
        return rowcount

    async def claim_next(self) -> Mapping[str, Any] | None:
        async with self._database.session() as session:
            result = await session.execute(
                text(
                    """
                    WITH candidate AS (
                      SELECT id
                      FROM export_jobs
                      WHERE status = 'queued'
                      ORDER BY created_at, id
                      LIMIT 1
                      FOR UPDATE SKIP LOCKED
                    )
                    UPDATE export_jobs AS job
                    SET status = 'running'
                    FROM candidate
                    WHERE job.id = candidate.id
                    RETURNING job.id, job.kind, job.params
                    """
                )
            )
            row = result.mappings().one_or_none()
            await session.commit()
        return row

    async def iter_rows(
        self,
        job: Mapping[str, Any],
    ) -> AsyncIterator[Mapping[str, Any]]:
        kind = job.get("kind")
        params = job.get("params")
        if not isinstance(params, dict):
            raise ExportSourceDataError("invalid export params")
        if kind == "point_data":
            async for row in self._iter_point_rows(params):
                yield row
            return
        if kind == "alarm_list":
            async for row in self._iter_alarm_rows(params):
                yield row
            return
        raise ExportSourceDataError("invalid export kind")

    async def _iter_point_rows(
        self,
        params: dict[str, Any],
    ) -> AsyncIterator[Mapping[str, Any]]:
        point_ids = params.get("point_ids")
        start = _stored_time(params.get("start"))
        end = _stored_time(params.get("end"))
        granularity = params.get("granularity")
        if (
            not isinstance(point_ids, list)
            or not point_ids
            or any(
                not isinstance(point_id, str) or not point_id
                for point_id in point_ids
            )
            or granularity not in {"raw", "5m", "1h"}
        ):
            raise ExportSourceDataError("invalid point export params")
        for point_id in point_ids:
            statement, query_params = _point_statement(
                point_id=point_id,
                start=start,
                end=end,
                granularity=granularity,
                now=datetime.now(UTC),
            )
            async with self._database.session() as session:
                result = await session.stream(statement, query_params)
                async for row in result.mappings():
                    yield row

    async def _iter_alarm_rows(
        self,
        params: dict[str, Any],
    ) -> AsyncIterator[Mapping[str, Any]]:
        statement, query_params = _alarm_statement(params)
        async with self._database.session() as session:
            result = await session.stream(statement, query_params)
            async for row in result.mappings():
                yield row

    async def complete(
        self,
        *,
        job_id: int,
        file_path: str,
        row_count: int,
        expires_at: datetime,
    ) -> None:
        async with self._database.session() as session:
            result = await session.execute(
                text(
                    """
                    UPDATE export_jobs
                    SET status = 'success',
                        file_path = :file_path,
                        row_count = :row_count,
                        error = NULL,
                        expires_at = :expires_at
                    WHERE id = :job_id
                      AND status = 'running'
                    """
                ),
                {
                    "job_id": job_id,
                    "file_path": file_path,
                    "row_count": row_count,
                    "expires_at": expires_at,
                },
            )
            if result.rowcount != 1:
                raise RuntimeError("export completion lost its claim")
            await session.commit()

    async def fail(self, job_id: int, error: str) -> None:
        async with self._database.session() as session:
            result = await session.execute(
                text(
                    """
                    UPDATE export_jobs
                    SET status = 'failed',
                        file_path = NULL,
                        row_count = NULL,
                        error = :error,
                        expires_at = NULL
                    WHERE id = :job_id
                      AND status = 'running'
                    """
                ),
                {
                    "job_id": job_id,
                    "error": error,
                },
            )
            if result.rowcount != 1:
                raise RuntimeError("export failure lost its claim")
            await session.commit()

    async def completion_matches(
        self,
        *,
        job_id: int,
        file_path: str,
        row_count: int,
    ) -> bool:
        async with self._database.session() as session:
            result = await session.execute(
                text(
                    """
                    SELECT status, file_path, row_count
                    FROM export_jobs
                    WHERE id = :job_id
                    """
                ),
                {"job_id": job_id},
            )
            row = result.mappings().one_or_none()
        return bool(
            row is not None
            and row.get("status") == "success"
            and row.get("file_path") == file_path
            and row.get("row_count") == row_count
        )

    async def successful_files(self) -> frozenset[str]:
        async with self._database.session() as session:
            result = await session.execute(
                text(
                    """
                    SELECT file_path
                    FROM export_jobs
                    WHERE status = 'success'
                      AND file_path IS NOT NULL
                    """
                )
            )
            values = result.scalars().all()
        if any(
            not isinstance(value, str)
            or _FILE_NAME.fullmatch(value) is None
            for value in values
        ):
            raise ExportSourceDataError(
                "invalid stored export file path"
            )
        return frozenset(values)

    async def expired_files(
        self,
        now: datetime,
    ) -> tuple[Mapping[str, Any], ...]:
        async with self._database.session() as session:
            result = await session.execute(
                text(
                    """
                    SELECT id, file_path
                    FROM export_jobs
                    WHERE status = 'success'
                      AND expires_at <= :now
                      AND file_path IS NOT NULL
                    ORDER BY expires_at, id
                    LIMIT 100
                    """
                ),
                {"now": now},
            )
        return tuple(result.mappings().all())

    async def clear_file(self, job_id: int) -> None:
        async with self._database.session() as session:
            result = await session.execute(
                text(
                    """
                    UPDATE export_jobs
                    SET file_path = NULL
                    WHERE id = :job_id
                      AND status = 'success'
                      AND file_path IS NOT NULL
                    """
                ),
                {"job_id": job_id},
            )
            if result.rowcount not in {0, 1}:
                raise RuntimeError("invalid export cleanup result")
            await session.commit()


class ExportProcessor:
    def __init__(
        self,
        *,
        repository: ExportRepository,
        export_dir: Path,
        point_row_limit: int = POINT_ROW_LIMIT,
        alarm_row_limit: int = ALARM_ROW_LIMIT,
        wall_clock: Any = lambda: datetime.now(UTC),
    ) -> None:
        self._repository = repository
        self._export_dir = _export_root(export_dir)
        self._point_row_limit = _positive_limit(point_row_limit)
        self._alarm_row_limit = _positive_limit(alarm_row_limit)
        self._wall_clock = wall_clock

    async def process_next(self) -> bool:
        job = await self._repository.claim_next()
        if job is None:
            return False
        job_id = _job_id(job.get("id"))
        kind = job.get("kind")
        limit = {
            "point_data": self._point_row_limit,
            "alarm_list": self._alarm_row_limit,
        }.get(kind)
        if limit is None:
            await self._repository.fail(job_id, "invalid_job")
            return True
        self._export_dir.mkdir(mode=0o750, parents=True, exist_ok=True)
        suffix = uuid.uuid4().hex
        file_name = f"export-{job_id}-{suffix}.xlsx"
        partial = self._export_dir / f".{file_name}.partial"
        final = self._export_dir / file_name
        workbook: Workbook | None = None
        renamed = False
        persisted = False
        retain_final = False
        try:
            workbook = Workbook(write_only=True)
            sheet = workbook.create_sheet(
                "测点数据" if kind == "point_data" else "告警列表"
            )
            sheet.append(
                POINT_HEADERS if kind == "point_data" else ALARM_HEADERS
            )
            row_count = 0
            async for row in self._repository.iter_rows(job):
                row_count += 1
                if row_count > limit:
                    raise _ExportFailure("row_limit_exceeded")
                values = (
                    _point_values(row)
                    if kind == "point_data"
                    else _alarm_values(row)
                )
                sheet.append(values)
                if row_count % 1_000 == 0:
                    await asyncio.sleep(0)
            await asyncio.to_thread(workbook.save, partial)
            workbook.close()
            workbook = None
            os.replace(partial, final)
            renamed = True
            os.chmod(final, 0o640)
            now = _aware_utc(self._wall_clock())
            try:
                await self._repository.complete(
                    job_id=job_id,
                    file_path=file_name,
                    row_count=row_count,
                    expires_at=now + RETENTION,
                )
            except Exception as exc:
                LOGGER.warning(
                    "export completion result uncertain: %s",
                    type(exc).__name__,
                )
                try:
                    persisted = (
                        await self._repository.completion_matches(
                            job_id=job_id,
                            file_path=file_name,
                            row_count=row_count,
                        )
                    )
                except Exception as reconcile_exc:
                    retain_final = True
                    LOGGER.warning(
                        "export completion reconciliation failed: %s",
                        type(reconcile_exc).__name__,
                    )
                if not persisted and not retain_final:
                    try:
                        await self._repository.fail(
                            job_id,
                            "processing_failed",
                        )
                    except Exception as fail_exc:
                        retain_final = True
                        LOGGER.warning(
                            "export failure result uncertain: %s",
                            type(fail_exc).__name__,
                        )
            else:
                persisted = True
        except _ExportFailure as exc:
            await self._repository.fail(job_id, exc.code)
        except Exception as exc:
            LOGGER.warning(
                "export processing failed: %s",
                type(exc).__name__,
            )
            try:
                await self._repository.fail(
                    job_id,
                    "processing_failed",
                )
            except Exception as fail_exc:
                retain_final = renamed
                LOGGER.warning(
                    "export failure result uncertain: %s",
                    type(fail_exc).__name__,
                )
        finally:
            if workbook is not None:
                _discard_workbook(workbook)
            for path in (
                partial,
                (
                    final
                    if renamed
                    and not persisted
                    and not retain_final
                    else None
                ),
            ):
                if path is None:
                    continue
                try:
                    path.unlink(missing_ok=True)
                except OSError as exc:
                    LOGGER.warning(
                        "export partial cleanup failed: %s",
                        type(exc).__name__,
                    )
        return True

    async def cleanup_orphans(self) -> int:
        self._export_dir.mkdir(
            mode=0o750,
            parents=True,
            exist_ok=True,
        )
        referenced = await self._repository.successful_files()
        removed = 0
        for candidate in self._export_dir.iterdir():
            name = candidate.name
            if (
                (
                    _FILE_NAME.fullmatch(name)
                    and name not in referenced
                )
                or _PARTIAL_NAME.fullmatch(name)
            ):
                try:
                    candidate.unlink(missing_ok=True)
                except OSError as exc:
                    LOGGER.warning(
                        "export orphan cleanup failed: %s",
                        type(exc).__name__,
                    )
                else:
                    removed += 1
        return removed

    async def cleanup_expired(self) -> int:
        now = _aware_utc(self._wall_clock())
        rows = await self._repository.expired_files(now)
        count = 0
        root = self._export_dir.resolve()
        for row in rows:
            job_id = _job_id(row.get("id"))
            file_path = row.get("file_path")
            candidate: Path | None = None
            if (
                isinstance(file_path, str)
                and _FILE_NAME.fullmatch(file_path)
            ):
                unresolved = root / file_path
                try:
                    resolved = unresolved.resolve(strict=True)
                except FileNotFoundError:
                    resolved = unresolved
                if resolved.parent == root:
                    candidate = unresolved
            if candidate is not None:
                try:
                    candidate.unlink(missing_ok=True)
                except OSError as exc:
                    LOGGER.warning(
                        "export expiry unlink failed: %s",
                        type(exc).__name__,
                    )
                    continue
            await self._repository.clear_file(job_id)
            count += 1
        return count


class ExportScheduler:
    def __init__(
        self,
        *,
        processor: ExportProcessor,
        repository: DatabaseExportRepository,
        redis: Any,
    ) -> None:
        self._processor = processor
        self._repository = repository
        self._redis = redis
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        if self._task is not None:
            raise RuntimeError("export scheduler is already running")
        await self._repository.reset_interrupted()
        await self._processor.cleanup_orphans()
        await self._processor.cleanup_expired()
        self._task = asyncio.create_task(
            self._run(),
            name="export-job-scheduler",
        )

    async def stop(self) -> None:
        task = self._task
        self._task = None
        if task is None:
            return
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def wait(self) -> None:
        if self._task is None:
            raise RuntimeError("export scheduler is not running")
        await self._task

    async def _run(self) -> None:
        next_cleanup = datetime.now(UTC) + CLEANUP_INTERVAL
        while True:
            if await self._processor.process_next():
                continue
            now = datetime.now(UTC)
            if now >= next_cleanup:
                await self._processor.cleanup_expired()
                next_cleanup = now + CLEANUP_INTERVAL
            try:
                entries = await self._redis.xread(
                    {EXPORT_STREAM: "0-0"},
                    count=1,
                    block=POLL_BLOCK_MS,
                )
                await self._discard_wakes(entries)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                LOGGER.warning(
                    "export wake read failed: %s",
                    type(exc).__name__,
                )
                await asyncio.sleep(1)

    async def _discard_wakes(self, entries: object) -> None:
        if not isinstance(entries, list):
            raise RuntimeError("invalid export wake response")
        for stream in entries:
            if (
                not isinstance(stream, (tuple, list))
                or len(stream) != 2
                or stream[0] != EXPORT_STREAM
                or not isinstance(stream[1], list)
            ):
                raise RuntimeError("invalid export wake response")
            for item in stream[1]:
                if (
                    not isinstance(item, (tuple, list))
                    or len(item) != 2
                    or not isinstance(item[0], str)
                ):
                    raise RuntimeError("invalid export wake item")
                await self._redis.xdel(EXPORT_STREAM, item[0])


POINT_HEADERS = (
    "测点 ID",
    "测点名称",
    "单位",
    "时间（Asia/Shanghai）",
    "值",
    "最小值",
    "最大值",
    "最后值",
    "来源",
    "粒度",
)
ALARM_HEADERS = (
    "GUID",
    "级别",
    "事件类型",
    "发生时间（Asia/Shanghai）",
    "对象类型",
    "对象 ID",
    "内容",
    "位置",
    "来源",
    "触发值",
    "恢复状态",
    "恢复时间（Asia/Shanghai）",
    "确认状态",
    "确认人",
    "确认时间（Asia/Shanghai）",
    "静默",
    "屏蔽",
    "重复计数",
)


class _ExportFailure(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def sanitize_excel_text(value: str) -> str:
    if not isinstance(value, str):
        raise TypeError("excel text must be a string")
    cleaned = "".join(
        character
        if ord(character) >= 32 or character in {"\t", "\n", "\r"}
        else "�"
        for character in value
    )
    if cleaned.lstrip().startswith(("=", "+", "-", "@")):
        cleaned = "'" + cleaned
    return cleaned[:32_767]


def _point_values(row: Mapping[str, Any]) -> tuple[Any, ...]:
    time = _stored_datetime(row.get("time"))
    return (
        _cell_text(row.get("point_id")),
        _cell_text(row.get("point_name")),
        _optional_cell_text(row.get("unit")),
        _display_time(time),
        _finite(row.get("value")),
        _optional_finite(row.get("min_v")),
        _optional_finite(row.get("max_v")),
        _optional_finite(row.get("last_v")),
        _optional_cell_text(row.get("source")),
        _cell_text(row.get("granularity")),
    )


def _alarm_values(row: Mapping[str, Any]) -> tuple[Any, ...]:
    return (
        _cell_text(row.get("guid")),
        _integer(row.get("level"), minimum=1, maximum=5),
        _optional_integer(
            row.get("event_type"),
            minimum=-32_768,
            maximum=32_767,
        ),
        _display_time(_stored_datetime(row.get("event_time"))),
        _cell_text(row.get("resource_kind")),
        _cell_text(row.get("resource_id")),
        _optional_cell_text(row.get("content")),
        _optional_cell_text(row.get("event_location")),
        _optional_cell_text(row.get("event_source")),
        _optional_cell_text(row.get("snapshot")),
        "已恢复" if _boolean(row.get("recovered")) else "未恢复",
        _optional_display_time(row.get("recover_time")),
        "已确认" if _boolean(row.get("acked")) else "未确认",
        _optional_cell_text(row.get("ack_by")),
        _optional_display_time(row.get("ack_time")),
        "是" if _boolean(row.get("silenced")) else "否",
        "是" if _boolean(row.get("masked")) else "否",
        _integer(row.get("dedup_count"), minimum=1, maximum=2_147_483_647),
    )


def _point_statement(
    *,
    point_id: str,
    start: datetime,
    end: datetime,
    granularity: str,
    now: datetime,
) -> tuple[Any, dict[str, Any]]:
    params: dict[str, Any] = {
        "point_id": point_id,
        "start": start,
        "end": end,
        "granularity": granularity,
    }
    if granularity == "raw":
        return (
            text(
                """
                SELECT
                  pv.point_id, point.name AS point_name, point.unit,
                  pv.time, pv.value,
                  NULL::double precision AS min_v,
                  NULL::double precision AS max_v,
                  NULL::double precision AS last_v,
                  pv.source, CAST(:granularity AS text) AS granularity
                FROM point_values AS pv
                JOIN points AS point
                  ON point.resource_id = pv.point_id
                WHERE pv.point_id = :point_id
                  AND pv.time >= :start
                  AND pv.time < :end
                  AND NOT point.is_deleted
                ORDER BY pv.time
                """
            ),
            params,
        )
    interval = "5 minutes" if granularity == "5m" else "1 hour"
    aggregate = "cagg_5m" if granularity == "5m" else "cagg_1h"
    bucket_size = (
        timedelta(minutes=5)
        if granularity == "5m"
        else timedelta(hours=1)
    )
    start_bucket = _bucket_floor(start, granularity)
    first_full_bucket = (
        start if start == start_bucket else start_bucket + bucket_size
    )
    params.update(
        {
            "first_full_bucket": first_full_bucket,
            "complete_end": _bucket_floor(end, granularity),
            "recent_bucket": _bucket_floor(
                now - timedelta(hours=1),
                granularity,
            ),
        }
    )
    return (
        text(
            f"""
            WITH combined AS (
              SELECT
                point_id, bucket AS time, avg_v AS value,
                min_v, max_v, last_v, NULL::text AS source
              FROM {aggregate}
              WHERE point_id = :point_id
                AND bucket >= :first_full_bucket
                AND bucket < :complete_end
                AND bucket < :recent_bucket
              UNION ALL
              SELECT
                point_id, time_bucket('{interval}', time) AS time,
                avg(value) AS value, min(value) AS min_v,
                max(value) AS max_v, last(value, time) AS last_v,
                NULL::text AS source
              FROM point_values
              WHERE point_id = :point_id
                AND time >= :start
                AND time < :end
                AND NOT (
                  time >= :first_full_bucket
                  AND time < :complete_end
                  AND time < :recent_bucket
                )
              GROUP BY point_id, time_bucket('{interval}', time)
            )
            SELECT
              combined.point_id, point.name AS point_name, point.unit,
              combined.time, combined.value, combined.min_v,
              combined.max_v, combined.last_v, combined.source,
              CAST(:granularity AS text) AS granularity
            FROM combined
            JOIN points AS point
              ON point.resource_id = combined.point_id
            WHERE NOT point.is_deleted
            ORDER BY combined.time
            """
        ),
        params,
    )


def _alarm_statement(
    params: dict[str, Any],
) -> tuple[Any, dict[str, Any]]:
    begin = _stored_time(params.get("from"))
    end = _stored_time(params.get("to"))
    levels = params.get("levels")
    types = params.get("types")
    recovered = params.get("recovered")
    acked = params.get("acked")
    include_silenced = params.get("include_silenced")
    query = params.get("q")
    sort = params.get("sort")
    order = params.get("order")
    if (
        not isinstance(levels, list)
        or not isinstance(types, list)
        or recovered is not None
        and not isinstance(recovered, bool)
        or acked is not None
        and not isinstance(acked, bool)
        or not isinstance(include_silenced, bool)
        or query is not None
        and not isinstance(query, str)
        or sort not in {"level", "time"}
        or order not in {"asc", "desc"}
    ):
        raise ExportSourceDataError("invalid alarm export params")
    conditions = [
        "a.occurred",
        "a.dedup_parent_guid IS NULL",
        "a.event_time >= :begin",
        "a.event_time < :end",
    ]
    query_params: dict[str, Any] = {
        "begin": begin,
        "end": end,
    }
    if levels:
        conditions.append("a.level = ANY(CAST(:levels AS smallint[]))")
        query_params["levels"] = levels
    if types:
        conditions.append("a.event_type = ANY(CAST(:types AS smallint[]))")
        query_params["types"] = types
    if recovered is not None:
        conditions.append("a.recovered = :recovered")
        query_params["recovered"] = recovered
    if acked is not None:
        conditions.append("a.acked = :acked")
        query_params["acked"] = acked
    if not include_silenced:
        conditions.append("NOT a.silenced")
    if query is not None:
        search_terms = [
            "a.guid ILIKE :query ESCAPE '\\'",
            "a.resource_id ILIKE :query ESCAPE '\\'",
            "COALESCE(a.content, '') ILIKE :query ESCAPE '\\'",
            "COALESCE(a.event_location, '') ILIKE :query ESCAPE '\\'",
            "COALESCE(a.event_source, '') ILIKE :query ESCAPE '\\'",
        ]
        matched_types = alarm_search_event_types(query)
        if matched_types:
            search_terms.append(
                "a.event_type = ANY(CAST(:query_types AS smallint[]))"
            )
            query_params["query_types"] = list(matched_types)
        query_params["query"] = f"%{escape_alarm_query(query)}%"
        conditions.append(f"({' OR '.join(search_terms)})")
    direction = str(order).upper()
    primary = {
        "level": f"a.level {direction} NULLS LAST",
        "time": f"a.event_time {direction} NULLS LAST",
    }[str(sort)]
    ordering = f"{primary}, a.event_time DESC NULLS LAST, a.guid"
    where = " AND ".join(conditions)
    return (
        text(
            f"""
            SELECT
              a.guid, a.level, a.event_type, a.event_time,
              a.resource_kind, a.resource_id, a.content,
              a.event_location, a.event_source, a.snapshot,
              a.recovered, a.recover_time, a.acked, a.ack_by,
              a.ack_time, a.silenced, a.masked, a.dedup_count
            FROM alarms AS a
            WHERE {where}
            ORDER BY {ordering}
            """
        ),
        query_params,
    )


def _job_id(value: object) -> int:
    return _integer(value, minimum=1, maximum=9_223_372_036_854_775_807)


def _positive_limit(value: object) -> int:
    return _integer(value, minimum=1, maximum=1_000_000)


def _integer(value: object, *, minimum: int, maximum: int) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not minimum <= value <= maximum
    ):
        raise ExportSourceDataError("invalid export integer")
    return value


def _optional_integer(
    value: object,
    *,
    minimum: int,
    maximum: int,
) -> int | None:
    if value is None:
        return None
    return _integer(value, minimum=minimum, maximum=maximum)


def _boolean(value: object) -> bool:
    if not isinstance(value, bool):
        raise ExportSourceDataError("invalid export boolean")
    return value


def _finite(value: object) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
    ):
        raise ExportSourceDataError("invalid export number")
    return float(value)


def _optional_finite(value: object) -> float | None:
    return None if value is None else _finite(value)


def _cell_text(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ExportSourceDataError("invalid export text")
    return sanitize_excel_text(value)


def _optional_cell_text(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        value = json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    return sanitize_excel_text(value)


def _stored_time(value: object) -> datetime:
    if not isinstance(value, str) or len(value) > 64:
        raise ExportSourceDataError("invalid export timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ExportSourceDataError(
            "invalid export timestamp"
        ) from exc
    return _aware_utc(parsed)


def _stored_datetime(value: object) -> datetime:
    if not isinstance(value, datetime):
        raise ExportSourceDataError("invalid export timestamp")
    return _aware_utc(value)


def _aware_utc(value: object) -> datetime:
    if (
        not isinstance(value, datetime)
        or value.tzinfo is None
        or value.utcoffset() is None
    ):
        raise ExportSourceDataError("invalid export timestamp")
    return value.astimezone(UTC)


def _display_time(value: datetime) -> str:
    return value.astimezone(SHANGHAI).strftime("%Y-%m-%d %H:%M:%S")


def _optional_display_time(value: object) -> str | None:
    if value is None:
        return None
    return _display_time(_stored_datetime(value))


def _bucket_floor(value: datetime, granularity: str) -> datetime:
    if granularity == "5m":
        return value.replace(
            minute=(value.minute // 5) * 5,
            second=0,
            microsecond=0,
        )
    if granularity == "1h":
        return value.replace(minute=0, second=0, microsecond=0)
    raise ExportSourceDataError("invalid export granularity")


def _export_root(value: object) -> Path:
    path = value if isinstance(value, Path) else Path(str(value))
    if not path.is_absolute() or path == Path("/"):
        raise ValueError("EXPORT_DIR must be an absolute subdirectory")
    return path


def _discard_workbook(workbook: Workbook) -> None:
    for sheet in workbook.worksheets:
        writer = getattr(sheet, "_writer", None)
        try:
            if not sheet.closed:
                sheet.close()
        finally:
            if writer is not None:
                writer.cleanup()
    workbook.close()
