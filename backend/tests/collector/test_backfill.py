from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from app.collector.backfill import (
    ActiveInitializationError,
    BackfillDispatcher,
    BackfillJob,
    BackfillJobSpec,
    BackfillPlanner,
    BackfillService,
    DatabaseBackfillRepository,
)
from app.collector.client import EmsNorthboundClient
from app.collector.session import EmsConnectionConfig
from app.schemas.ems_alarm import parse_alarm_payload


def utc(year: int, month: int, day: int, hour: int = 0) -> datetime:
    return datetime(year, month, day, hour, tzinfo=UTC)


def ems_config() -> EmsConnectionConfig:
    return EmsConnectionConfig(
        base_url="http://mock-ems:9000",
        username="admin",
        password=SecretStr("mockpass"),
        version="20170714124155",
        recv_host="collector",
        recv_port=8800,
    )


def test_long_manual_window_is_sliced_and_all_alarms_precede_data() -> None:
    planner = BackfillPlanner()

    jobs = planner.plan_manual(
        kind="both",
        window_start=utc(2026, 7, 20, 6),
        window_end=utc(2026, 7, 22, 18),
    )

    assert [job.kind for job in jobs] == [
        "alarm",
        "alarm",
        "alarm",
        "data",
        "data",
        "data",
    ]
    assert [
        (job.window_start, job.window_end) for job in jobs[:3]
    ] == [
        (utc(2026, 7, 20, 6), utc(2026, 7, 21, 6)),
        (utc(2026, 7, 21, 6), utc(2026, 7, 22, 6)),
        (utc(2026, 7, 22, 6), utc(2026, 7, 22, 18)),
    ]
    assert all(
        job.window_end - job.window_start <= timedelta(days=1)
        for job in jobs
    )
    assert {job.trigger for job in jobs} == {"manual"}


def test_initialize_defaults_to_thirty_alarm_days_then_seven_data_days() -> None:
    planner = BackfillPlanner()
    now = utc(2026, 7, 24, 6)

    jobs = planner.plan_initialize(now=now)

    assert len(jobs) == 37
    assert [job.kind for job in jobs[:30]] == ["init_alarm"] * 30
    assert [job.kind for job in jobs[30:]] == ["init_data"] * 7
    assert jobs[0].window_start == now - timedelta(days=30)
    assert jobs[29].window_end == now
    assert jobs[30].window_start == now - timedelta(days=7)
    assert jobs[-1].window_end == now
    assert {job.trigger for job in jobs} == {"deploy"}


@pytest.mark.parametrize(
    ("alarm_days", "data_days"),
    [(0, 7), (31, 7), (30, -1), (30, 8)],
)
def test_initialize_rejects_windows_beyond_product_limits(
    alarm_days: int,
    data_days: int,
) -> None:
    planner = BackfillPlanner()

    with pytest.raises(ValueError):
        planner.plan_initialize(
            now=utc(2026, 7, 24),
            alarm_days=alarm_days,
            data_days=data_days,
        )


@pytest.mark.parametrize(
    ("kind", "window_start", "window_end"),
    [
        ("unknown", utc(2026, 7, 20), utc(2026, 7, 21)),
        ("data", utc(2026, 7, 21), utc(2026, 7, 21)),
        ("alarm", utc(2026, 7, 22), utc(2026, 7, 21)),
    ],
)
def test_manual_plan_rejects_invalid_requests(
    kind: str,
    window_start: datetime,
    window_end: datetime,
) -> None:
    planner = BackfillPlanner()

    with pytest.raises(ValueError):
        planner.plan_manual(
            kind=kind,
            window_start=window_start,
            window_end=window_end,
        )


@pytest.mark.asyncio
async def test_offline_value_uses_five_minute_read_only_contract() -> None:
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "error_code": 0,
                "error_msg": "ok",
                "data": [],
            },
        )

    client = EmsNorthboundClient(
        http_client=httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        )
    )

    result = await client.offline_value(
        ems_config(),
        "opaque",
        window_start=utc(2026, 7, 20, 6),
        window_end=utc(2026, 7, 21, 6),
        point_ids=["point-1", "point-2"],
    )
    await client.aclose()

    assert result == []
    assert requests[0].url.path == "/north/offline_value"
    assert requests[0].headers["token"] == "opaque"
    assert json.loads(requests[0].content)["data"] == {
        "start": int(utc(2026, 7, 20, 6).timestamp()),
        "end": int(utc(2026, 7, 21, 6).timestamp()),
        "resource_ids": ["point-1", "point-2"],
        "interval": "five",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("point_count", "window_hours"),
    [(0, 1), (101, 1), (1, 25)],
)
async def test_offline_value_rejects_ems_limit_violations_before_http(
    point_count: int,
    window_hours: int,
) -> None:
    called = False

    async def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(500)

    client = EmsNorthboundClient(
        http_client=httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        )
    )

    with pytest.raises(ValueError):
        await client.offline_value(
            ems_config(),
            "opaque",
            window_start=utc(2026, 7, 20),
            window_end=utc(2026, 7, 20)
            + timedelta(hours=window_hours),
            point_ids=[
                f"point-{index}" for index in range(point_count)
            ],
        )
    await client.aclose()

    assert not called


@pytest.mark.asyncio
async def test_offline_alarm_sends_complete_filter_contract() -> None:
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "error_code": 0,
                "error_msg": "ok",
                "data": {"total": 0, "alarms": []},
            },
        )

    client = EmsNorthboundClient(
        http_client=httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        )
    )

    await client.offline_alarm(
        ems_config(),
        "opaque",
        window_start=utc(2026, 7, 20),
        window_end=utc(2026, 7, 21),
        resource_ids=["room-1", "device-1", "point-1"],
    )
    await client.aclose()

    assert requests[0].url.path == "/north/offline_alarm"
    assert json.loads(requests[0].content)["data"] == {
        "begin_time": int(utc(2026, 7, 20).timestamp()),
        "end_time": int(utc(2026, 7, 21).timestamp()),
        "resource_ids": ["room-1", "device-1", "point-1"],
        "event_level": [1, 2, 3, 4, 5],
        "event_type": [],
        "is_recover": [0, 1],
        "confirm_type": [],
        "is_accept": [],
        "masked": [],
        "cep_processed": [],
    }


@dataclass
class FakeBackfillRepository:
    jobs: dict[int, BackfillJob]
    point_ids: tuple[str, ...] = ()
    point_filters: dict[str, str | None] = field(default_factory=dict)
    resource_ids: tuple[str, ...] = ("room-1",)
    events: list[str] = field(default_factory=list)
    stored: list[tuple[int, str, list[object]]] = field(
        default_factory=list
    )

    async def load_job(self, job_id: int) -> BackfillJob:
        return self.jobs[job_id]

    async def active_point_ids(self) -> tuple[str, ...]:
        return self.point_ids

    async def active_point_filters(self) -> dict[str, str | None]:
        return {
            point_id: self.point_filters.get(point_id)
            for point_id in self.point_ids
        }

    async def active_resource_ids(self) -> tuple[str, ...]:
        return self.resource_ids

    async def mark_running(
        self,
        job_id: int,
        *,
        batches_total: int,
    ) -> None:
        self.events.append(f"{job_id}:running:{batches_total}")

    async def store_values(
        self,
        job_id: int,
        *,
        values: list[object],
        source: str,
        batches_done: int,
    ) -> None:
        self.stored.append((job_id, source, values))
        self.events.append(f"{job_id}:batch:{batches_done}")

    async def mark_batch_done(
        self,
        job_id: int,
        *,
        batches_done: int,
    ) -> None:
        self.events.append(f"{job_id}:batch:{batches_done}")

    async def refresh_aggregates(
        self,
        *,
        window_start: datetime,
        window_end: datetime,
    ) -> None:
        self.events.append(
            "refresh:"
            f"{window_start.isoformat()}:{window_end.isoformat()}"
        )

    async def finish_job(
        self,
        job_id: int,
        *,
        status: str,
        error: str | None,
    ) -> None:
        self.events.append(f"{job_id}:{status}:{error}")


@dataclass
class FakePlanRepository:
    next_id: int = 10
    specs: list[BackfillJobSpec] = field(default_factory=list)
    audit: list[tuple[str | None, str]] = field(default_factory=list)
    failed: list[int] = field(default_factory=list)

    async def create_plan(
        self,
        specs: tuple[BackfillJobSpec, ...],
        *,
        username: str | None,
        action: str,
        reject_active_initialize: bool = False,
        request_key: str | None = None,
    ) -> tuple[BackfillJob, ...]:
        assert not (
            reject_active_initialize and action != "initialize"
        )
        self.specs.extend(specs)
        self.audit.append((username, action))
        if action == "reconnect":
            assert request_key is not None
        jobs = tuple(
            BackfillJob(
                id=self.next_id + index,
                kind=spec.kind,
                window_start=spec.window_start,
                window_end=spec.window_end,
                status="queued",
                batches_done=0,
                trigger=spec.trigger,
            )
            for index, spec in enumerate(specs)
        )
        self.next_id += len(jobs)
        return jobs

    async def fail_jobs(
        self,
        job_ids: list[int],
        *,
        error: str,
    ) -> None:
        assert error.endswith("backfill dispatch failed")
        self.failed.extend(job_ids)


@dataclass
class FakeBackfillRedis:
    entries: list[tuple[str, dict[str, str]]] = field(
        default_factory=list
    )
    fail: bool = False

    async def xadd(
        self,
        stream: str,
        fields: dict[str, str],
    ) -> str:
        if self.fail:
            raise RuntimeError("sensitive redis detail")
        self.entries.append((stream, fields))
        return "41-0"


class FakeScalarResult:
    def __init__(
        self,
        *,
        scalar: object = None,
        rows: list[tuple[object, ...]] | None = None,
    ) -> None:
        self._scalar = scalar
        self._rows = rows or []

    def scalar_one(self) -> object:
        return self._scalar

    def scalar_one_or_none(self) -> object:
        return self._scalar

    def all(self) -> list[tuple[object, ...]]:
        return self._rows


@dataclass
class FakeBackfillDbSession:
    next_id: int = 80
    active_initialize: bool = False
    calls: list[tuple[str, object]] = field(default_factory=list)
    commits: int = 0

    async def execute(
        self,
        statement: object,
        params: object = None,
    ) -> FakeScalarResult:
        sql = " ".join(str(statement).split())
        self.calls.append((sql, params))
        if sql.startswith("SELECT pg_advisory_xact_lock"):
            return FakeScalarResult()
        if "FROM backfill_jobs" in sql and "LIMIT 1" in sql:
            return FakeScalarResult(
                scalar=1 if self.active_initialize else None
            )
        if sql.startswith("INSERT INTO backfill_jobs"):
            job_id = self.next_id
            self.next_id += 1
            return FakeScalarResult(scalar=job_id)
        if sql.startswith("SELECT resource_id FROM points"):
            return FakeScalarResult(rows=[("point-1",), ("point-2",)])
        if sql.startswith("SELECT resource_id FROM spaces"):
            return FakeScalarResult(
                rows=[("room-1",), ("device-1",), ("point-1",)]
            )
        return FakeScalarResult()

    async def commit(self) -> None:
        self.commits += 1


@dataclass
class FakeBackfillDatabase:
    session_value: FakeBackfillDbSession
    autocommit_entries: int = 0

    @asynccontextmanager
    async def session(self) -> Any:
        yield self.session_value

    @asynccontextmanager
    async def autocommit_connection(self) -> Any:
        self.autocommit_entries += 1
        yield self.session_value


@dataclass
class FakeBackfillSession:
    snapshot: object

    def session_snapshot(self) -> object:
        return self.snapshot


@dataclass
class FakeBackfillClient:
    calls: list[list[str]] = field(default_factory=list)
    active: int = 0
    max_active: int = 0

    async def offline_value(
        self,
        _config: object,
        _token: str,
        *,
        window_start: datetime,
        window_end: datetime,
        point_ids: list[str],
    ) -> list[dict[str, Any]]:
        assert window_end - window_start <= timedelta(days=1)
        self.calls.append(point_ids)
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        await asyncio.sleep(0)
        self.active -= 1
        return [
            {
                "resource_id": point_id,
                "data_list": [
                    {
                        "value": "220.5",
                        "time": str(int(window_start.timestamp())),
                    }
                ],
            }
            for point_id in point_ids
        ]

    async def offline_alarm(
        self,
        _config: object,
        _token: str,
        *,
        window_start: datetime,
        window_end: datetime,
        resource_ids: list[str],
    ) -> dict[str, Any]:
        assert window_end - window_start <= timedelta(days=1)
        assert resource_ids
        occurred_at = int(window_start.timestamp()) + 1
        return {
            "total": 1,
            "alarms": [
                {
                    "guid": "history-guid",
                    "resource_id": resource_ids[0],
                    "msg_type": 0,
                    "event_alarm": {
                        "event_time": occurred_at,
                        "event_type": 1,
                        "event_level": 2,
                        "content": "历史告警",
                    },
                    "event_recover": None,
                    "event_accept": None,
                    "event_confirm": None,
                    "event_location": "机房",
                    "event_source": "EMS",
                    "masked": 0,
                }
            ],
        }


def data_job(job_id: int, *, kind: str = "data") -> BackfillJob:
    return BackfillJob(
        id=job_id,
        kind=kind,
        window_start=utc(2026, 7, 20),
        window_end=utc(2026, 7, 21),
        status="queued",
        batches_done=0,
        trigger="manual",
    )


@dataclass
class FakeAlarmRedis:
    entries: list[tuple[str, dict[str, str]]] = field(
        default_factory=list
    )
    cursor: str = "0-0"

    async def xadd(
        self,
        stream: str,
        fields: dict[str, str],
    ) -> str:
        message_id = f"{len(self.entries) + 1}-0"
        self.entries.append((stream, fields))
        self.cursor = message_id
        return message_id

    async def get(self, key: str) -> str | None:
        if key.startswith("dcm:worker:alarm-applied:"):
            # Issue #34: success marker preferred when present.
            return None
        if key.startswith("dcm:worker:alarm-dead:"):
            return None
        assert key == "dcm:worker:alarm-cursor"
        return self.cursor


@dataclass
class FakeMetricsRedis:
    metrics: dict[str, int] = field(default_factory=dict)

    async def hincrby(
        self,
        key: str,
        field_name: str,
        amount: int,
    ) -> None:
        assert key == "dcm:worker:metrics"
        self.metrics[field_name] = (
            self.metrics.get(field_name, 0) + amount
        )


@pytest.mark.asyncio
async def test_data_backfill_batches_points_and_waits_configured_gap() -> None:
    repository = FakeBackfillRepository(
        jobs={7: data_job(7)},
        point_ids=tuple(f"point-{index:03d}" for index in range(205)),
    )
    client = FakeBackfillClient()
    sleeps: list[float] = []

    async def record_sleep(delay: float) -> None:
        sleeps.append(delay)

    service = BackfillService(
        session_manager=FakeBackfillSession(
            snapshot=type(
                "Snapshot",
                (),
                {"config": ems_config(), "token": "opaque"},
            )()
        ),
        client=client,
        repository=repository,
        redis=object(),
        sleep=record_sleep,
        batch_gap_s=2.5,
    )

    await service.run_jobs([7], point_ids=[])

    assert [len(batch) for batch in client.calls] == [100, 100, 5]
    assert sleeps == [2.5, 2.5]
    assert [source for _, source, _ in repository.stored] == [
        "backfill",
        "backfill",
        "backfill",
    ]
    assert all(
        value.value == 220.5
        and value.time == utc(2026, 7, 20)
        for _, _, values in repository.stored
        for value in values
    )
    assert repository.events == [
        "7:running:3",
        "7:batch:1",
        "7:batch:2",
        "7:batch:3",
        "refresh:2026-07-20T00:00:00+00:00:"
        "2026-07-21T00:00:00+00:00",
        "7:success:None",
    ]


@pytest.mark.asyncio
async def test_completed_backfill_command_triggers_one_alarm_reconcile() -> None:
    repository = FakeBackfillRepository(
        jobs={6: data_job(6)},
        point_ids=(),
    )
    reconciles: list[str] = []

    async def reconcile(trigger: str) -> int:
        reconciles.append(trigger)
        return 0

    service = BackfillService(
        session_manager=FakeBackfillSession(snapshot=object()),
        client=FakeBackfillClient(),
        repository=repository,
        redis=FakeBackfillRedis(),
        reconcile=reconcile,
    )

    await service.run_jobs([6])

    assert repository.events == [
        "6:running:0",
        "refresh:2026-07-20T00:00:00+00:00:"
        "2026-07-21T00:00:00+00:00",
        "6:success:None",
    ]
    assert reconciles == ["backfill"]


@pytest.mark.asyncio
async def test_data_backfill_refresh_failure_marks_job_failed() -> None:
    class RefreshFailureRepository(FakeBackfillRepository):
        async def refresh_aggregates(
            self,
            *,
            window_start: datetime,
            window_end: datetime,
        ) -> None:
            del window_start, window_end
            raise RuntimeError("refresh failed")

    repository = RefreshFailureRepository(
        jobs={13: data_job(13)},
        point_ids=(),
    )
    service = BackfillService(
        session_manager=FakeBackfillSession(snapshot=object()),
        client=FakeBackfillClient(),
        repository=repository,
        redis=object(),
    )

    with pytest.raises(RuntimeError, match="refresh failed"):
        await service.run_jobs([13])

    assert repository.events == [
        "13:running:0",
        "13:failed:RuntimeError: backfill failed",
    ]


@pytest.mark.asyncio
async def test_requested_unknown_point_fails_instead_of_false_success() -> None:
    repository = FakeBackfillRepository(
        jobs={8: data_job(8)},
        point_ids=("point-1",),
    )
    service = BackfillService(
        session_manager=FakeBackfillSession(
            snapshot=type(
                "Snapshot",
                (),
                {"config": ems_config(), "token": "opaque"},
            )()
        ),
        client=FakeBackfillClient(),
        repository=repository,
        redis=object(),
    )

    with pytest.raises(ValueError):
        await service.run_jobs([8], point_ids=["missing"])

    assert repository.events == [
        "8:failed:ValueError: backfill failed"
    ]


@pytest.mark.asyncio
async def test_terminal_job_does_not_skip_later_jobs_in_command() -> None:
    repository = FakeBackfillRepository(
        jobs={
            14: data_job(14, kind="invalid"),
            15: data_job(15),
        },
        point_ids=(),
    )
    service = BackfillService(
        session_manager=FakeBackfillSession(snapshot=object()),
        client=FakeBackfillClient(),
        repository=repository,
        redis=object(),
    )

    with pytest.raises(ValueError, match="invalid backfill job kind"):
        await service.run_jobs([14, 15])

    assert repository.events == [
        "14:failed:ValueError: backfill failed",
        "15:running:0",
        (
            "refresh:2026-07-20T00:00:00+00:00:"
            "2026-07-21T00:00:00+00:00"
        ),
        "15:success:None",
    ]


@pytest.mark.asyncio
async def test_subsecond_checkpoint_accepts_ems_integer_second_value() -> None:
    job = data_job(9)
    job = BackfillJob(
        id=job.id,
        kind=job.kind,
        window_start=job.window_start + timedelta(microseconds=700_000),
        window_end=job.window_start
        + timedelta(hours=1, microseconds=900_000),
        status=job.status,
        batches_done=job.batches_done,
        trigger=job.trigger,
    )
    repository = FakeBackfillRepository(
        jobs={9: job},
        point_ids=("point-1",),
    )
    service = BackfillService(
        session_manager=FakeBackfillSession(
            snapshot=type(
                "Snapshot",
                (),
                {"config": ems_config(), "token": "opaque"},
            )()
        ),
        client=FakeBackfillClient(),
        repository=repository,
        redis=object(),
    )

    await service.run_jobs([9])

    assert repository.stored[0][2][0].time == utc(2026, 7, 20)


@pytest.mark.asyncio
async def test_partial_offline_value_response_fails_the_batch() -> None:
    class PartialClient(FakeBackfillClient):
        async def offline_value(
            self,
            _config: object,
            _token: str,
            *,
            window_start: datetime,
            window_end: datetime,
            point_ids: list[str],
        ) -> list[dict[str, Any]]:
            assert point_ids == ["point-1", "point-2"]
            return []

    repository = FakeBackfillRepository(
        jobs={10: data_job(10)},
        point_ids=("point-1", "point-2"),
    )
    service = BackfillService(
        session_manager=FakeBackfillSession(
            snapshot=type(
                "Snapshot",
                (),
                {"config": ems_config(), "token": "opaque"},
            )()
        ),
        client=PartialClient(),
        repository=repository,
        redis=object(),
    )

    with pytest.raises(ValueError):
        await service.run_jobs([10])

    assert repository.stored == []


@pytest.mark.asyncio
async def test_invalid_or_out_of_filter_values_are_dropped_and_counted() -> None:
    class InvalidValuesClient(FakeBackfillClient):
        async def offline_value(
            self,
            _config: object,
            _token: str,
            *,
            window_start: datetime,
            window_end: datetime,
            point_ids: list[str],
        ) -> list[dict[str, Any]]:
            return [
                {
                    "resource_id": point_ids[0],
                    "data_list": [
                        {
                            "value": "",
                            "time": str(int(window_start.timestamp())),
                        },
                        {
                            "value": "NaN",
                            "time": str(int(window_start.timestamp()) + 300),
                        },
                        {
                            "value": "999",
                            "time": str(int(window_start.timestamp()) + 600),
                        },
                    ],
                }
            ]

    repository = FakeBackfillRepository(
        jobs={12: data_job(12)},
        point_ids=("point-1",),
        point_filters={"point-1": "min=0;max=300"},
    )
    redis = FakeMetricsRedis()
    service = BackfillService(
        session_manager=FakeBackfillSession(
            snapshot=type(
                "Snapshot",
                (),
                {"config": ems_config(), "token": "opaque"},
            )()
        ),
        client=InvalidValuesClient(),
        repository=repository,
        redis=redis,
    )

    await service.run_jobs([12])

    assert repository.stored[0][2] == []
    assert redis.metrics == {"invalid_backfill_values": 3}


@pytest.mark.asyncio
async def test_failed_http_attempt_still_throttles_the_retry() -> None:
    class FailOnceClient(FakeBackfillClient):
        attempts = 0

        async def offline_value(
            self,
            *args: object,
            **kwargs: object,
        ) -> list[dict[str, Any]]:
            self.attempts += 1
            if self.attempts == 1:
                raise RuntimeError("transport failed after request")
            return await super().offline_value(*args, **kwargs)

    repository = FakeBackfillRepository(
        jobs={11: data_job(11)},
        point_ids=("point-1",),
    )
    client = FailOnceClient()
    sleeps: list[float] = []

    async def record_sleep(delay: float) -> None:
        sleeps.append(delay)

    service = BackfillService(
        session_manager=FakeBackfillSession(
            snapshot=type(
                "Snapshot",
                (),
                {"config": ems_config(), "token": "opaque"},
            )()
        ),
        client=client,
        repository=repository,
        redis=object(),
        sleep=record_sleep,
    )

    with pytest.raises(RuntimeError):
        await service.run_jobs([11])
    await service.run_jobs([11])

    assert sleeps == [2]


@pytest.mark.asyncio
async def test_service_lock_prevents_parallel_offline_value_calls() -> None:
    repository = FakeBackfillRepository(
        jobs={1: data_job(1), 2: data_job(2)},
        point_ids=("point-1",),
    )
    client = FakeBackfillClient()

    async def no_wait(_delay: float) -> None:
        return None

    service = BackfillService(
        session_manager=FakeBackfillSession(
            snapshot=type(
                "Snapshot",
                (),
                {"config": ems_config(), "token": "opaque"},
            )()
        ),
        client=client,
        repository=repository,
        redis=object(),
        sleep=no_wait,
    )

    await asyncio.gather(
        service.run_jobs([1]),
        service.run_jobs([2]),
    )

    assert client.max_active == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "ingest_source"),
    [("alarm", "backfill"), ("init_alarm", "init")],
)
async def test_alarm_backfill_waits_for_worker_and_marks_batch(
    kind: str,
    ingest_source: str,
) -> None:
    repository = FakeBackfillRepository(
        jobs={3: data_job(3, kind=kind)},
        resource_ids=("room-1", "device-1", "point-1"),
    )
    redis = FakeAlarmRedis()
    service = BackfillService(
        session_manager=FakeBackfillSession(
            snapshot=type(
                "Snapshot",
                (),
                {"config": ems_config(), "token": "opaque"},
            )()
        ),
        client=FakeBackfillClient(),
        repository=repository,
        redis=redis,
    )

    await service.run_jobs([3])

    assert repository.events == [
        "3:running:1",
        "3:batch:1",
        "3:success:None",
    ]
    assert len(redis.entries) == 1
    stream, fields = redis.entries[0]
    assert stream == "dcm:ingress:alarm"
    assert fields["kind"] == "alarm"
    payload = json.loads(fields["payload"])
    message = parse_alarm_payload(payload)
    assert message.guid == "history-guid"
    assert message.ingest_source == ingest_source
    assert "_ingest_source" not in message.raw_payload


@pytest.mark.asyncio
async def test_alarm_backfill_rejects_resource_outside_request() -> None:
    class WrongResourceClient(FakeBackfillClient):
        async def offline_alarm(
            self,
            _config: object,
            _token: str,
            *,
            window_start: datetime,
            window_end: datetime,
            resource_ids: list[str],
        ) -> dict[str, Any]:
            result = await super().offline_alarm(
                _config,
                _token,
                window_start=window_start,
                window_end=window_end,
                resource_ids=resource_ids,
            )
            result["alarms"][0]["resource_id"] = "not-requested"
            return result

    repository = FakeBackfillRepository(
        jobs={4: data_job(4, kind="alarm")},
        resource_ids=("point-1",),
    )
    service = BackfillService(
        session_manager=FakeBackfillSession(
            snapshot=type(
                "Snapshot",
                (),
                {"config": ems_config(), "token": "opaque"},
            )()
        ),
        client=WrongResourceClient(),
        repository=repository,
        redis=FakeAlarmRedis(),
    )

    with pytest.raises(ValueError):
        await service.run_jobs([4])


@pytest.mark.asyncio
async def test_manual_dispatch_persists_audit_then_enqueues_job_ids() -> None:
    repository = FakePlanRepository()
    redis = FakeBackfillRedis()
    dispatcher = BackfillDispatcher(
        repository=repository,
        redis=redis,
    )

    jobs = await dispatcher.dispatch_manual(
        username="admin",
        kind="both",
        window_start=utc(2026, 7, 20),
        window_end=utc(2026, 7, 21),
        point_ids=["point-1"],
    )

    assert [job.kind for job in jobs] == ["alarm", "data"]
    assert repository.audit == [("admin", "backfill")]
    assert redis.entries == [
        (
            "dcm:collector:jobs",
            {
                "type": "backfill",
                "job_ids": "[10,11]",
                "point_ids": '["point-1"]',
            },
        )
    ]


@pytest.mark.asyncio
async def test_initialize_enqueues_alarm_days_before_data_days() -> None:
    repository = FakePlanRepository()
    redis = FakeBackfillRedis()
    dispatcher = BackfillDispatcher(
        repository=repository,
        redis=redis,
        wall_clock=lambda: utc(2026, 7, 24),
    )

    jobs = await dispatcher.dispatch_initialize(
        username="admin",
        alarm_days=2,
        data_days=1,
    )

    assert [job.kind for job in jobs] == [
        "init_alarm",
        "init_alarm",
        "init_data",
    ]
    assert repository.audit == [("admin", "initialize")]
    assert json.loads(redis.entries[0][1]["job_ids"]) == [10, 11, 12]
    assert redis.entries[0][1]["point_ids"] == "[]"


@pytest.mark.asyncio
async def test_dispatch_failure_marks_every_created_job_failed_safely() -> None:
    repository = FakePlanRepository()
    dispatcher = BackfillDispatcher(
        repository=repository,
        redis=FakeBackfillRedis(fail=True),
    )

    with pytest.raises(RuntimeError, match="backfill dispatch failed") as exc:
        await dispatcher.dispatch_manual(
            username="admin",
            kind="both",
            window_start=utc(2026, 7, 20),
            window_end=utc(2026, 7, 21),
            point_ids=None,
        )

    assert "sensitive redis detail" not in repr(exc.value)
    assert repository.failed == [10, 11]


@pytest.mark.asyncio
async def test_cancel_after_plan_commit_waits_for_enqueue_outcome() -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    class SlowRedis(FakeBackfillRedis):
        async def xadd(
            self,
            stream: str,
            fields: dict[str, str],
        ) -> str:
            started.set()
            await release.wait()
            return await super().xadd(stream, fields)

    repository = FakePlanRepository()
    redis = SlowRedis()
    dispatcher = BackfillDispatcher(
        repository=repository,
        redis=redis,
    )
    task = asyncio.create_task(
        dispatcher.dispatch_manual(
            username="admin",
            kind="data",
            window_start=utc(2026, 7, 20),
            window_end=utc(2026, 7, 21),
            point_ids=None,
        )
    )
    await started.wait()

    task.cancel()
    release.set()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(redis.entries) == 1
    assert repository.failed == []


@pytest.mark.asyncio
async def test_database_repository_creates_plan_and_audit_atomically() -> None:
    session = FakeBackfillDbSession()
    repository = DatabaseBackfillRepository(
        FakeBackfillDatabase(session)
    )
    specs = BackfillPlanner().plan_manual(
        kind="both",
        window_start=utc(2026, 7, 20),
        window_end=utc(2026, 7, 21),
    )

    jobs = await repository.create_plan(
        specs,
        username="admin",
        action="backfill",
    )

    assert [job.id for job in jobs] == [80, 81]
    assert session.commits == 1
    assert any(
        sql.startswith("INSERT INTO audit_logs")
        and params["username"] == "admin"
        and params["action"] == "backfill"
        and json.loads(params["job_ids"]) == [80, 81]
        for sql, params in session.calls
    )


@pytest.mark.asyncio
async def test_database_repository_rejects_second_active_initialize() -> None:
    session = FakeBackfillDbSession(active_initialize=True)
    repository = DatabaseBackfillRepository(
        FakeBackfillDatabase(session)
    )
    specs = BackfillPlanner().plan_initialize(
        now=utc(2026, 7, 24),
        alarm_days=1,
        data_days=0,
    )

    with pytest.raises(ActiveInitializationError):
        await repository.create_plan(
            specs,
            username="admin",
            action="initialize",
            reject_active_initialize=True,
        )

    assert not any(
        sql.startswith("INSERT INTO backfill_jobs")
        for sql, _ in session.calls
    )
    assert session.commits == 0


@pytest.mark.asyncio
async def test_database_repository_stores_values_and_progress_together() -> None:
    session = FakeBackfillDbSession()
    repository = DatabaseBackfillRepository(
        FakeBackfillDatabase(session)
    )

    await repository.store_values(
        80,
        values=[
            type(
                "Value",
                (),
                {
                    "point_id": "point-1",
                    "time": utc(2026, 7, 20),
                    "value": 220.5,
                },
            )()
        ],
        source="backfill",
        batches_done=1,
    )

    assert session.commits == 1
    value_call = next(
        (sql, params)
        for sql, params in session.calls
        if sql.startswith("INSERT INTO point_values")
    )
    assert "ON CONFLICT (point_id, time) DO NOTHING" in value_call[0]
    assert value_call[1] == [
        {
            "time": utc(2026, 7, 20),
            "point_id": "point-1",
            "value": 220.5,
            "source": "backfill",
        }
    ]
    assert any(
        sql.startswith("UPDATE backfill_jobs")
        and params == {"job_id": 80, "batches_done": 1}
        for sql, params in session.calls
    )


@pytest.mark.asyncio
async def test_database_repository_refreshes_both_continuous_aggregates() -> None:
    session = FakeBackfillDbSession()
    database = FakeBackfillDatabase(session)
    repository = DatabaseBackfillRepository(database)

    await repository.refresh_aggregates(
        window_start=utc(2026, 7, 20, 6) + timedelta(minutes=15),
        window_end=utc(2026, 7, 20, 7) + timedelta(minutes=14),
    )

    refresh_calls = [
        (sql, params)
        for sql, params in session.calls
        if sql.startswith("CALL refresh_continuous_aggregate")
    ]
    assert [params["view_name"] for _, params in refresh_calls] == [
        "cagg_5m",
        "cagg_1h",
    ]
    assert all(
        "CAST(:window_start AS timestamptz)" in sql
        and "CAST(:window_end AS timestamptz)" in sql
        for sql, _ in refresh_calls
    )
    assert all(
        params["window_start"] == utc(2026, 7, 20, 6)
        and params["window_end"] == utc(2026, 7, 20, 8)
        for _, params in refresh_calls
    )
    assert database.autocommit_entries == 1
    assert session.commits == 0
