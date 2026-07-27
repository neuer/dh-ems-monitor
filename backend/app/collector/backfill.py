from __future__ import annotations

import asyncio
import json
import logging
import math
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Protocol, cast

from sqlalchemy import text

from app.schemas.ems_alarm import parse_alarm_payload

BackfillJobKind = Literal["data", "alarm", "init_data", "init_alarm"]
BackfillTrigger = Literal["reconnect", "manual", "deploy"]
LOGGER = logging.getLogger("collector.backfill")


class ActiveInitializationError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class BackfillJobSpec:
    kind: BackfillJobKind
    window_start: datetime
    window_end: datetime
    trigger: BackfillTrigger


@dataclass(frozen=True, slots=True)
class BackfillJob:
    id: int
    kind: str
    window_start: datetime
    window_end: datetime
    status: str
    batches_done: int
    trigger: str
    batches_total: int | None = None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class BackfillPointValue:
    point_id: str
    time: datetime
    value: float


class BackfillRepository(Protocol):
    async def create_plan(
        self,
        specs: tuple[BackfillJobSpec, ...],
        *,
        username: str | None,
        action: str,
        reject_active_initialize: bool = False,
        request_key: str | None = None,
    ) -> tuple[BackfillJob, ...]: ...

    async def load_job(self, job_id: int) -> BackfillJob: ...

    async def active_point_ids(self) -> tuple[str, ...]: ...

    async def active_point_filters(self) -> dict[str, str | None]: ...

    async def active_resource_ids(self) -> tuple[str, ...]: ...

    async def mark_running(
        self,
        job_id: int,
        *,
        batches_total: int,
    ) -> None: ...

    async def store_values(
        self,
        job_id: int,
        *,
        values: list[BackfillPointValue],
        source: str,
        batches_done: int,
    ) -> None: ...

    async def mark_batch_done(
        self,
        job_id: int,
        *,
        batches_done: int,
    ) -> None: ...

    async def refresh_aggregates(
        self,
        *,
        window_start: datetime,
        window_end: datetime,
    ) -> None: ...

    async def finish_job(
        self,
        job_id: int,
        *,
        status: str,
        error: str | None,
    ) -> None: ...


class BackfillPlanRepository(Protocol):
    async def create_plan(
        self,
        specs: tuple[BackfillJobSpec, ...],
        *,
        username: str | None,
        action: str,
        reject_active_initialize: bool = False,
        request_key: str | None = None,
    ) -> tuple[BackfillJob, ...]: ...

    async def fail_jobs(
        self,
        job_ids: list[int],
        *,
        error: str,
    ) -> None: ...


class DatabaseProvider(Protocol):
    def session(self) -> AbstractAsyncContextManager[Any]: ...

    def autocommit_connection(
        self,
    ) -> AbstractAsyncContextManager[Any]: ...


class BackfillSessionManager(Protocol):
    def session_snapshot(self) -> object | None: ...


class BackfillClient(Protocol):
    async def offline_value(
        self,
        config: object,
        token: str,
        *,
        window_start: datetime,
        window_end: datetime,
        point_ids: list[str],
    ) -> list[dict[str, Any]]: ...

    async def offline_alarm(
        self,
        config: object,
        token: str,
        *,
        window_start: datetime,
        window_end: datetime,
        resource_ids: list[str],
    ) -> dict[str, Any]: ...


class BackfillPlanner:
    """Build bounded jobs in the one allowed global execution order."""

    def plan_manual(
        self,
        *,
        kind: str,
        window_start: datetime,
        window_end: datetime,
    ) -> tuple[BackfillJobSpec, ...]:
        if kind not in {"data", "alarm", "both"}:
            raise ValueError("invalid backfill kind")
        self._validate_window(window_start, window_end)
        kinds = (
            ("alarm", "data")
            if kind == "both"
            else (kind,)
        )
        return self._plan(
            kinds=kinds,
            window_start=window_start,
            window_end=window_end,
            trigger="manual",
        )

    def plan_reconnect(
        self,
        *,
        window_start: datetime,
        window_end: datetime,
    ) -> tuple[BackfillJobSpec, ...]:
        self._validate_window(window_start, window_end)
        return self._plan(
            kinds=("alarm", "data"),
            window_start=window_start,
            window_end=window_end,
            trigger="reconnect",
        )

    def plan_initialize(
        self,
        *,
        now: datetime,
        alarm_days: int = 30,
        data_days: int = 7,
    ) -> tuple[BackfillJobSpec, ...]:
        if not 1 <= alarm_days <= 30:
            raise ValueError("alarm_days must be between 1 and 30")
        if not 0 <= data_days <= 7:
            raise ValueError("data_days must be between 0 and 7")
        alarm_jobs = self._plan(
            kinds=("init_alarm",),
            window_start=now - timedelta(days=alarm_days),
            window_end=now,
            trigger="deploy",
        )
        data_jobs = (
            self._plan(
                kinds=("init_data",),
                window_start=now - timedelta(days=data_days),
                window_end=now,
                trigger="deploy",
            )
            if data_days
            else ()
        )
        return alarm_jobs + data_jobs

    @staticmethod
    def _validate_window(
        window_start: datetime,
        window_end: datetime,
    ) -> None:
        if (
            window_start.tzinfo is None
            or window_end.tzinfo is None
            or window_end <= window_start
        ):
            raise ValueError("backfill window must be timezone-aware and positive")

    def _plan(
        self,
        *,
        kinds: tuple[str, ...],
        window_start: datetime,
        window_end: datetime,
        trigger: BackfillTrigger,
    ) -> tuple[BackfillJobSpec, ...]:
        self._validate_window(window_start, window_end)
        slices: list[tuple[datetime, datetime]] = []
        cursor = window_start
        while cursor < window_end:
            slice_end = min(cursor + timedelta(days=1), window_end)
            slices.append((cursor, slice_end))
            cursor = slice_end
        return tuple(
            BackfillJobSpec(
                kind=cast(BackfillJobKind, kind),
                window_start=slice_start,
                window_end=slice_end,
                trigger=trigger,
            )
            for kind in kinds
            for slice_start, slice_end in slices
        )


class BackfillDispatcher:
    """Persist a plan before handing its identifiers to collector."""

    def __init__(
        self,
        *,
        repository: BackfillPlanRepository,
        redis: Any,
        planner: BackfillPlanner | None = None,
        stream: str = "dcm:collector:jobs",
        wall_clock: Callable[[], datetime] = (
            lambda: datetime.now(UTC)
        ),
    ) -> None:
        self._repository = repository
        self._redis = redis
        self._planner = planner or BackfillPlanner()
        self._stream = stream
        self._wall_clock = wall_clock

    async def dispatch_manual(
        self,
        *,
        username: str,
        kind: str,
        window_start: datetime,
        window_end: datetime,
        point_ids: Sequence[str] | None,
    ) -> tuple[BackfillJob, ...]:
        if point_ids is not None and (
            len(point_ids) > 100
            or any(
                not isinstance(point_id, str) or not point_id
                for point_id in point_ids
            )
        ):
            raise ValueError("invalid manual backfill point_ids")
        specs = self._planner.plan_manual(
            kind=kind,
            window_start=window_start,
            window_end=window_end,
        )
        return await self._dispatch(
            specs,
            username=username,
            action="backfill",
            point_ids=point_ids,
            reject_active_initialize=False,
        )

    async def dispatch_initialize(
        self,
        *,
        username: str,
        alarm_days: int = 30,
        data_days: int = 7,
    ) -> tuple[BackfillJob, ...]:
        specs = self._planner.plan_initialize(
            now=self._wall_clock(),
            alarm_days=alarm_days,
            data_days=data_days,
        )
        return await self._dispatch(
            specs,
            username=username,
            action="initialize",
            point_ids=None,
            reject_active_initialize=True,
        )

    async def _dispatch(
        self,
        specs: tuple[BackfillJobSpec, ...],
        *,
        username: str,
        action: str,
        point_ids: Sequence[str] | None,
        reject_active_initialize: bool,
    ) -> tuple[BackfillJob, ...]:
        create_task = asyncio.create_task(
            self._repository.create_plan(
                specs,
                username=username,
                action=action,
                reject_active_initialize=reject_active_initialize,
                request_key=None,
            )
        )
        try:
            jobs = await asyncio.shield(create_task)
        except asyncio.CancelledError as cancelled:
            try:
                jobs = await create_task
            except (Exception, asyncio.CancelledError):
                raise cancelled
            await self._fail_created_jobs(
                [job.id for job in jobs],
                error="CancelledError: backfill dispatch failed",
            )
            raise cancelled
        job_ids = [job.id for job in jobs]
        enqueue_task = asyncio.create_task(
            self._redis.xadd(
                self._stream,
                {
                    "type": "backfill",
                    "job_ids": json.dumps(
                        job_ids,
                        separators=(",", ":"),
                    ),
                    "point_ids": json.dumps(
                        list(point_ids or ()),
                        separators=(",", ":"),
                        ensure_ascii=False,
                    ),
                },
            )
        )
        try:
            await asyncio.shield(enqueue_task)
        except asyncio.CancelledError as cancelled:
            try:
                await enqueue_task
            except (Exception, asyncio.CancelledError) as exc:
                await self._fail_created_jobs(
                    job_ids,
                    error=(
                        f"{type(exc).__name__}: "
                        "backfill dispatch failed"
                    ),
                )
            raise cancelled
        except Exception as exc:
            error = f"{type(exc).__name__}: backfill dispatch failed"
            await self._fail_created_jobs(job_ids, error=error)
            raise RuntimeError("backfill dispatch failed") from exc
        return jobs

    async def _fail_created_jobs(
        self,
        job_ids: list[int],
        *,
        error: str,
    ) -> None:
        try:
            await asyncio.shield(
                self._repository.fail_jobs(
                    job_ids,
                    error=error,
                )
            )
        except (Exception, asyncio.CancelledError):
            pass


class DatabaseBackfillRepository:
    """Persist backfill plans, progress and values transactionally."""

    def __init__(self, database: DatabaseProvider) -> None:
        self._database = database

    async def create_plan(
        self,
        specs: tuple[BackfillJobSpec, ...],
        *,
        username: str | None,
        action: str,
        reject_active_initialize: bool = False,
        request_key: str | None = None,
    ) -> tuple[BackfillJob, ...]:
        if not specs:
            raise ValueError("backfill plan is empty")
        if action not in {"backfill", "initialize", "reconnect"}:
            raise ValueError("invalid backfill action")
        if action in {"backfill", "initialize"} and not username:
            raise ValueError("manual backfill requires username")
        if request_key is not None and (
            not request_key or len(request_key) > 200
        ):
            raise ValueError("invalid backfill request key")
        if action == "reconnect" and request_key is None:
            raise ValueError("reconnect backfill requires request key")
        async with self._database.session() as session:
            await session.execute(
                text(
                    "SELECT pg_advisory_xact_lock("
                    "hashtext('dcm_backfill_plan'))"
                )
            )
            if reject_active_initialize:
                active = await session.execute(
                    text(
                        """
                        SELECT 1
                        FROM backfill_jobs
                        WHERE kind IN ('init_data', 'init_alarm')
                          AND status IN ('queued', 'running')
                        LIMIT 1
                        """
                    )
                )
                if active.scalar_one_or_none() is not None:
                    raise ActiveInitializationError(
                        "an initialization plan is already active"
                    )
            jobs: list[BackfillJob] = []
            for spec in specs:
                result = await session.execute(
                    text(
                        """
                        INSERT INTO backfill_jobs (
                          kind, window_start, window_end, trigger,
                          request_key
                        )
                        VALUES (
                          :kind, :window_start, :window_end, :trigger,
                          :request_key
                        )
                        ON CONFLICT (
                          request_key, kind, window_start, window_end
                        ) WHERE request_key IS NOT NULL
                        DO UPDATE SET request_key = EXCLUDED.request_key
                        RETURNING id
                        """
                    ),
                    {
                        "kind": spec.kind,
                        "window_start": spec.window_start,
                        "window_end": spec.window_end,
                        "trigger": spec.trigger,
                        "request_key": request_key,
                    },
                )
                jobs.append(
                    BackfillJob(
                        id=int(result.scalar_one()),
                        kind=spec.kind,
                        window_start=spec.window_start,
                        window_end=spec.window_end,
                        status="queued",
                        batches_done=0,
                        trigger=spec.trigger,
                    )
                )
            if username is not None:
                await session.execute(
                    text(
                        """
                        INSERT INTO audit_logs (
                          username, action, object_type, object_id, after
                        )
                        VALUES (
                          :username, :action, 'backfill_plan',
                          :object_id, CAST(:job_ids AS jsonb)
                        )
                        """
                    ),
                    {
                        "username": username,
                        "action": action,
                        "object_id": str(jobs[0].id),
                        "job_ids": json.dumps(
                            [job.id for job in jobs],
                            separators=(",", ":"),
                        ),
                    },
                )
            await session.commit()
        return tuple(jobs)

    async def fail_jobs(
        self,
        job_ids: list[int],
        *,
        error: str,
    ) -> None:
        if not job_ids:
            return
        async with self._database.session() as session:
            await session.execute(
                text(
                    """
                    UPDATE backfill_jobs
                    SET status = 'failed',
                        error = :error,
                        ended_at = now()
                    WHERE id = ANY(:job_ids)
                      AND status IN ('queued', 'running')
                    """
                ),
                {"job_ids": job_ids, "error": error},
            )
            await session.commit()

    async def load_job(self, job_id: int) -> BackfillJob:
        async with self._database.session() as session:
            result = await session.execute(
                text(
                    """
                    SELECT id, kind, window_start, window_end, status,
                           batches_done, trigger, batches_total, error
                    FROM backfill_jobs
                    WHERE id = :job_id
                    """
                ),
                {"job_id": job_id},
            )
            row = result.mappings().one_or_none()
        if row is None:
            raise ValueError("backfill job does not exist")
        return BackfillJob(
            id=int(row["id"]),
            kind=str(row["kind"]),
            window_start=row["window_start"],
            window_end=row["window_end"],
            status=str(row["status"]),
            batches_done=int(row["batches_done"]),
            trigger=str(row["trigger"]),
            batches_total=(
                int(row["batches_total"])
                if row["batches_total"] is not None
                else None
            ),
            error=(
                str(row["error"])
                if row["error"] is not None
                else None
            ),
        )

    async def active_point_ids(self) -> tuple[str, ...]:
        async with self._database.session() as session:
            result = await session.execute(
                text(
                    """
                    SELECT resource_id
                    FROM points
                    WHERE is_deleted = false
                    ORDER BY resource_id
                    """
                )
            )
            return tuple(str(row[0]) for row in result.all())

    async def active_point_filters(self) -> dict[str, str | None]:
        async with self._database.session() as session:
            result = await session.execute(
                text(
                    """
                    SELECT resource_id, filter_raw
                    FROM points
                    WHERE is_deleted = false
                    ORDER BY resource_id
                    """
                )
            )
            return {
                str(resource_id): (
                    str(filter_raw)
                    if filter_raw is not None
                    else None
                )
                for resource_id, filter_raw in result.all()
            }

    async def active_resource_ids(self) -> tuple[str, ...]:
        async with self._database.session() as session:
            result = await session.execute(
                text(
                    """
                    SELECT resource_id
                    FROM spaces
                    WHERE is_deleted = false
                    UNION
                    SELECT resource_id
                    FROM devices
                    WHERE is_deleted = false
                    UNION
                    SELECT resource_id
                    FROM points
                    WHERE is_deleted = false
                    ORDER BY resource_id
                    """
                )
            )
            return tuple(str(row[0]) for row in result.all())

    async def mark_running(
        self,
        job_id: int,
        *,
        batches_total: int,
    ) -> None:
        async with self._database.session() as session:
            await session.execute(
                text(
                    """
                    UPDATE backfill_jobs
                    SET status = 'running',
                        batches_total = :batches_total,
                        error = NULL,
                        ended_at = NULL
                    WHERE id = :job_id
                      AND status <> 'success'
                    """
                ),
                {
                    "job_id": job_id,
                    "batches_total": batches_total,
                },
            )
            await session.commit()

    async def store_values(
        self,
        job_id: int,
        *,
        values: list[BackfillPointValue],
        source: str,
        batches_done: int,
    ) -> None:
        if source not in {"backfill", "init"}:
            raise ValueError("invalid point value source")
        async with self._database.session() as session:
            if values:
                await session.execute(
                    text(
                        """
                        INSERT INTO point_values (
                          time, point_id, value, source
                        )
                        VALUES (
                          :time, :point_id, :value, :source
                        )
                        ON CONFLICT (point_id, time) DO NOTHING
                        """
                    ),
                    [
                        {
                            "time": value.time,
                            "point_id": value.point_id,
                            "value": value.value,
                            "source": source,
                        }
                        for value in values
                    ],
                )
            await session.execute(
                text(
                    """
                    UPDATE backfill_jobs
                    SET batches_done = GREATEST(
                      batches_done, :batches_done
                    )
                    WHERE id = :job_id
                    """
                ),
                {
                    "job_id": job_id,
                    "batches_done": batches_done,
                },
            )
            await session.commit()

    async def mark_batch_done(
        self,
        job_id: int,
        *,
        batches_done: int,
    ) -> None:
        async with self._database.session() as session:
            await session.execute(
                text(
                    """
                    UPDATE backfill_jobs
                    SET batches_done = GREATEST(
                      batches_done, :batches_done
                    )
                    WHERE id = :job_id
                    """
                ),
                {
                    "job_id": job_id,
                    "batches_done": batches_done,
                },
            )
            await session.commit()

    async def refresh_aggregates(
        self,
        *,
        window_start: datetime,
        window_end: datetime,
    ) -> None:
        start = _aware_utc(window_start)
        end = _aware_utc(window_end)
        if end <= start:
            raise ValueError("invalid aggregate refresh window")
        refresh_start = start.replace(
            minute=0,
            second=0,
            microsecond=0,
        )
        refresh_end = end.replace(
            minute=0,
            second=0,
            microsecond=0,
        )
        if refresh_end < end:
            refresh_end += timedelta(hours=1)
        async with self._database.autocommit_connection() as connection:
            for view_name in ("cagg_5m", "cagg_1h"):
                await connection.execute(
                    text(
                        """
                        CALL refresh_continuous_aggregate(
                          CAST(:view_name AS regclass),
                          CAST(:window_start AS timestamptz),
                          CAST(:window_end AS timestamptz)
                        )
                        """
                    ),
                    {
                        "view_name": view_name,
                        "window_start": refresh_start,
                        "window_end": refresh_end,
                    },
                )

    async def finish_job(
        self,
        job_id: int,
        *,
        status: str,
        error: str | None,
    ) -> None:
        if status not in {"success", "failed"}:
            raise ValueError("invalid backfill final status")
        async with self._database.session() as session:
            await session.execute(
                text(
                    """
                    UPDATE backfill_jobs
                    SET status = :status,
                        error = :error,
                        ended_at = now()
                    WHERE id = :job_id
                    """
                ),
                {
                    "job_id": job_id,
                    "status": status,
                    "error": error,
                },
            )
            await session.commit()


class BackfillService:
    """Execute one durable global queue without parallel EMS history calls."""

    def __init__(
        self,
        *,
        session_manager: BackfillSessionManager,
        client: BackfillClient,
        repository: BackfillRepository,
        redis: Any,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        reconcile: Callable[[str], Awaitable[int]] | None = None,
        execution_lock: asyncio.Lock | None = None,
        batch_gap_s: float = 2,
    ) -> None:
        if (
            isinstance(batch_gap_s, bool)
            or not isinstance(batch_gap_s, (int, float))
            or not math.isfinite(batch_gap_s)
            or not 2 <= batch_gap_s <= 60
        ):
            raise ValueError("invalid backfill batch gap")
        self._session_manager = session_manager
        self._client = client
        self._repository = repository
        self._redis = redis
        self._sleep = sleep
        self._reconcile = reconcile
        self._execution_lock = execution_lock or asyncio.Lock()
        self._batch_gap_s = float(batch_gap_s)
        self._made_data_request = False
        self._planner = BackfillPlanner()

    async def run_reconnect(
        self,
        *,
        window_start: datetime,
        window_end: datetime,
        request_key: str,
    ) -> None:
        specs = self._planner.plan_reconnect(
            window_start=window_start,
            window_end=window_end,
        )
        jobs = await self._repository.create_plan(
            specs,
            username=None,
            action="reconnect",
            request_key=request_key,
        )
        await self.run_jobs([job.id for job in jobs])

    async def run_jobs(
        self,
        job_ids: Sequence[int],
        *,
        point_ids: Sequence[str] | None = None,
    ) -> None:
        if not job_ids:
            raise ValueError("backfill command has no jobs")
        terminal_error: ValueError | None = None
        async with self._execution_lock:
            for job_id in job_ids:
                try:
                    await self._run_job(job_id, point_ids=point_ids)
                except ValueError as exc:
                    terminal_error = terminal_error or exc
        if terminal_error is not None:
            raise terminal_error
        if self._reconcile is not None:
            await self._reconcile("backfill")

    async def _run_job(
        self,
        job_id: int,
        *,
        point_ids: Sequence[str] | None,
    ) -> None:
        job = await self._repository.load_job(job_id)
        if job.status == "success":
            return
        try:
            if job.kind in {"data", "init_data"}:
                await self._run_data_job(job, requested=point_ids)
                await self._repository.refresh_aggregates(
                    window_start=job.window_start,
                    window_end=job.window_end,
                )
            elif job.kind in {"alarm", "init_alarm"}:
                await self._run_alarm_job(job)
            else:
                raise ValueError("invalid backfill job kind")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            error = f"{type(exc).__name__}: backfill failed"
            await self._repository.finish_job(
                job.id,
                status="failed",
                error=error,
            )
            raise
        await self._repository.finish_job(
            job.id,
            status="success",
            error=None,
        )

    async def _run_data_job(
        self,
        job: BackfillJob,
        *,
        requested: Sequence[str] | None,
    ) -> None:
        active_filters = (
            await self._repository.active_point_filters()
        )
        active = tuple(active_filters)
        if not requested:
            point_ids = active
        else:
            requested_set = set(requested)
            if requested_set.difference(active):
                raise ValueError(
                    "requested backfill point is not active"
                )
            point_ids = tuple(
                point_id
                for point_id in active
                if point_id in requested_set
            )
        batches = tuple(_chunks(point_ids, 100))
        await self._repository.mark_running(
            job.id,
            batches_total=len(batches),
        )
        if not batches:
            return
        snapshot = self._session_manager.session_snapshot()
        if snapshot is None:
            raise RuntimeError("EMS session is unavailable")
        config = getattr(snapshot, "config", None)
        token = getattr(snapshot, "token", None)
        if config is None or not isinstance(token, str) or not token:
            raise RuntimeError("EMS session is unavailable")
        for index, batch in enumerate(batches, start=1):
            if index <= job.batches_done:
                continue
            if self._made_data_request:
                await self._sleep(self._batch_gap_s)
            self._made_data_request = True
            response = await self._client.offline_value(
                config,
                token,
                window_start=job.window_start,
                window_end=job.window_end,
                point_ids=list(batch),
            )
            values, discarded = _parse_offline_values(
                response,
                expected_ids=frozenset(batch),
                point_filters=active_filters,
                window_start=job.window_start,
                window_end=job.window_end,
            )
            await self._repository.store_values(
                job.id,
                values=values,
                source=(
                    "init"
                    if job.kind == "init_data"
                    else "backfill"
                ),
                batches_done=index,
            )
            if discarded:
                try:
                    await self._redis.hincrby(
                        "dcm:worker:metrics",
                        "invalid_backfill_values",
                        discarded,
                    )
                except Exception as exc:
                    LOGGER.warning(
                        "backfill metric update failed: %s",
                        type(exc).__name__,
                    )

    async def _run_alarm_job(self, job: BackfillJob) -> None:
        resources = await self._repository.active_resource_ids()
        await self._repository.mark_running(
            job.id,
            batches_total=1,
        )
        if job.batches_done >= 1:
            return
        if not resources:
            await self._repository.mark_batch_done(
                job.id,
                batches_done=1,
            )
            return
        snapshot = self._session_manager.session_snapshot()
        if snapshot is None:
            raise RuntimeError("EMS session is unavailable")
        config = getattr(snapshot, "config", None)
        token = getattr(snapshot, "token", None)
        if config is None or not isinstance(token, str) or not token:
            raise RuntimeError("EMS session is unavailable")
        response = await self._client.offline_alarm(
            config,
            token,
            window_start=job.window_start,
            window_end=job.window_end,
            resource_ids=list(resources),
        )
        alarms = _historical_alarms(
            response,
            ingest_source=(
                "init" if job.kind == "init_alarm" else "backfill"
            ),
            expected_resources=frozenset(resources),
            window_start=job.window_start,
            window_end=job.window_end,
        )
        for alarm in alarms:
            message_id = await self._redis.xadd(
                "dcm:ingress:alarm",
                {
                    "kind": "alarm",
                    "payload": json.dumps(
                        alarm,
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                },
            )
            await self._wait_for_alarm_worker(str(message_id))
        await self._repository.mark_batch_done(
            job.id,
            batches_done=1,
        )

    async def _wait_for_alarm_worker(self, message_id: str) -> None:
        """Wait until worker has processed the stream id (issue #34).

        Prefer an explicit applied marker; fall back to cursor advance while
        ensuring the id is not only present in the dead-letter stream.
        """
        target = _stream_id(message_id)
        marker_key = f"dcm:worker:alarm-applied:{message_id}"
        async with asyncio.timeout(30):
            while True:
                if await self._redis.get(marker_key) is not None:
                    return
                raw_cursor = await self._redis.get(
                    "dcm:worker:alarm-cursor"
                )
                if (
                    raw_cursor is not None
                    and _stream_id(str(raw_cursor)) >= target
                ):
                    # Cursor advanced; accept unless known dead-lettered.
                    dead = await self._redis.get(
                        f"dcm:worker:alarm-dead:{message_id}"
                    )
                    if dead is None:
                        return
                await self._sleep(0.05)


def _chunks(
    values: Sequence[str],
    size: int,
) -> tuple[tuple[str, ...], ...]:
    return tuple(
        tuple(values[offset : offset + size])
        for offset in range(0, len(values), size)
    )


def _parse_offline_values(
    response: object,
    *,
    expected_ids: frozenset[str],
    point_filters: Mapping[str, str | None],
    window_start: datetime,
    window_end: datetime,
) -> tuple[list[BackfillPointValue], int]:
    if not isinstance(response, list):
        raise ValueError("invalid EMS offline_value response")
    result: list[BackfillPointValue] = []
    discarded = 0
    seen_resources: set[str] = set()
    for raw_resource in response:
        if not isinstance(raw_resource, Mapping):
            raise ValueError("invalid EMS offline_value resource")
        point_id = raw_resource.get("resource_id")
        if (
            not isinstance(point_id, str)
            or point_id not in expected_ids
            or point_id in seen_resources
        ):
            raise ValueError("invalid EMS offline_value resource_id")
        seen_resources.add(point_id)
        raw_values = raw_resource.get("data_list")
        if not isinstance(raw_values, list):
            raise ValueError("invalid EMS offline_value data_list")
        for raw_value in raw_values:
            if not isinstance(raw_value, Mapping):
                raise ValueError("invalid EMS offline_value item")
            raw_timestamp = raw_value.get("time")
            if isinstance(raw_timestamp, str) and raw_timestamp.isdecimal():
                raw_timestamp = int(raw_timestamp)
            if (
                isinstance(raw_timestamp, bool)
                or not isinstance(raw_timestamp, int)
            ):
                raise ValueError("invalid EMS offline_value time")
            observed_at = datetime.fromtimestamp(raw_timestamp, tz=UTC)
            if not (
                int(window_start.timestamp())
                <= raw_timestamp
                <= int(window_end.timestamp())
            ):
                raise ValueError("EMS offline_value time is outside job window")
            raw_number = raw_value.get("value")
            if not isinstance(raw_number, str):
                discarded += 1
                continue
            stripped = raw_number.strip()
            try:
                value = float(stripped)
            except ValueError:
                discarded += 1
                continue
            minimum, maximum = _filter_bounds(
                point_filters.get(point_id)
            )
            if (
                not stripped
                or not math.isfinite(value)
                or (minimum is not None and value < minimum)
                or (maximum is not None and value > maximum)
            ):
                discarded += 1
                continue
            result.append(
                BackfillPointValue(
                    point_id=point_id,
                    time=observed_at,
                    value=value,
                )
            )
    if seen_resources != expected_ids:
        raise ValueError("incomplete EMS offline_value response")
    return result, discarded


def _filter_bounds(
    filter_raw: str | None,
) -> tuple[float | None, float | None]:
    if not filter_raw:
        return None, None
    parts: dict[str, str] = {}
    for fragment in filter_raw.split(";"):
        key, separator, value = fragment.partition("=")
        if separator:
            parts[key.strip().lower()] = value.strip()

    def bound(name: str) -> float | None:
        raw = parts.get(name)
        if raw is None:
            return None
        try:
            value = float(raw)
        except ValueError:
            return None
        return value if math.isfinite(value) else None

    return bound("min"), bound("max")


def _historical_alarms(
    response: object,
    *,
    ingest_source: str,
    expected_resources: frozenset[str],
    window_start: datetime,
    window_end: datetime,
) -> list[dict[str, Any]]:
    if not isinstance(response, Mapping):
        raise ValueError("invalid EMS offline_alarm response")
    raw_total = response.get("total")
    raw_alarms = response.get("alarms", response.get("alarm"))
    if (
        isinstance(raw_total, bool)
        or not isinstance(raw_total, int)
        or raw_total < 0
        or not isinstance(raw_alarms, list)
        or raw_total != len(raw_alarms)
    ):
        raise ValueError("invalid EMS offline_alarm response")
    normalized: list[dict[str, Any]] = []
    for raw_alarm in raw_alarms:
        if not isinstance(raw_alarm, Mapping):
            raise ValueError("invalid EMS offline_alarm item")
        item = dict(raw_alarm)
        resource_id = item.get(
            "resource_id",
            item.get("resource_ids"),
        )
        if (
            isinstance(resource_id, list)
            and len(resource_id) == 1
            and isinstance(resource_id[0], str)
        ):
            resource_id = resource_id[0]
        if not isinstance(resource_id, str) or not resource_id:
            raise ValueError("invalid EMS offline_alarm resource_id")
        item["resource_id"] = resource_id
        item.pop("resource_ids", None)
        item["_raw_payload"] = dict(raw_alarm)
        item["_ingest_source"] = ingest_source
        # Historical offline_alarm batches are point-scoped by job design;
        # keep kind explicit for parse (issue #39).
        item["_resource_kind"] = item.get("_resource_kind", "point")
        message = parse_alarm_payload(item)
        if (
            message.resource_id not in expected_resources
            or message.lifecycle_time is None
            or not (
                int(window_start.timestamp())
                <= int(message.lifecycle_time.timestamp())
                <= int(window_end.timestamp())
            )
        ):
            raise ValueError("EMS offline_alarm item is outside job request")
        normalized.append(item)
    return normalized


def _stream_id(value: str) -> tuple[int, int]:
    try:
        milliseconds, sequence = value.split("-", 1)
        parsed = (int(milliseconds), int(sequence))
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValueError("invalid Redis stream id") from exc
    if parsed[0] < 0 or parsed[1] < 0:
        raise ValueError("invalid Redis stream id")
    return parsed


def _aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("backfill time must include timezone")
    return value.astimezone(UTC)
