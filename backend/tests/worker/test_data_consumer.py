from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import pytest

from app.worker.data_consumer import (
    DataStreamConsumer,
    DatabaseRealtimeRepository,
    DeviceSample,
    DeviceStatusChange,
    PointDefinition,
    PointSample,
    RealtimePage,
    RealtimeValue,
    RealtimeWriteResult,
    SingletonLeaseUnavailable,
    filter_point_values,
    parse_data_entry,
)


async def _no_sleep(_delay: float) -> None:
    return None


class FakeRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.eval_calls: list[tuple[str, int, tuple[Any, ...]]] = []
        self.xread_calls: list[tuple[dict[str, str], int, int]] = []
        self.hashes: dict[str, dict[str, str]] = {}
        self.deleted_hash_fields: list[tuple[str, ...]] = []

    async def get(self, key: str) -> str | None:
        return self.values.get(key)

    async def setnx(self, key: str, value: str) -> bool:
        if key in self.values:
            return False
        self.values[key] = value
        return True

    async def set(
        self,
        key: str,
        value: str,
        *,
        nx: bool,
        ex: int,
    ) -> bool:
        assert nx is True
        assert ex > 0
        if key in self.values:
            return False
        self.values[key] = value
        return True

    async def eval(
        self,
        script: str,
        numkeys: int,
        *values: Any,
    ) -> list[int]:
        self.eval_calls.append((script, numkeys, values))
        keys = values[:numkeys]
        arguments = values[numkeys:]
        if numkeys == 7:
            cursor_key = keys[3]
            self.values[str(cursor_key)] = str(arguments[0])
        elif numkeys == 4:
            self.values[str(keys[1])] = str(arguments[0])
        elif "EXPIRE" in script:
            return [1]
        elif "'DEL'" in script:
            self.values.pop(str(keys[0]), None)
            return [1]
        return [1]

    async def xread(
        self,
        streams: dict[str, str],
        *,
        count: int,
        block: int,
    ) -> list[Any]:
        self.xread_calls.append((streams, count, block))
        return []

    async def hscan(
        self,
        key: str,
        cursor: int,
        *,
        count: int,
    ) -> tuple[int, dict[str, str]]:
        assert count == 500
        assert cursor == 0
        return 0, dict(self.hashes.get(key, {}))

    async def hdel(self, key: str, *fields: str) -> int:
        self.deleted_hash_fields.append(tuple(fields))
        values = self.hashes.setdefault(key, {})
        deleted = 0
        for field in fields:
            if field in values:
                values.pop(field)
                deleted += 1
        return deleted


class FakeRepository:
    def __init__(self, result: RealtimeWriteResult) -> None:
        self.result = result
        self.pages: list[tuple[str, RealtimePage]] = []
        self.acknowledged: list[str] = []
        self.cleaned: list[str] = []
        self.active_points = frozenset({"point-1"})

    async def apply(
        self,
        source_id: str,
        page: RealtimePage,
    ) -> RealtimeWriteResult:
        self.pages.append((source_id, page))
        return self.result

    async def acknowledge(self, source_id: str) -> None:
        self.acknowledged.append(source_id)

    async def cleanup_acknowledged(self, cursor: str) -> None:
        self.cleaned.append(cursor)

    async def active_point_ids(self) -> frozenset[str]:
        return self.active_points


def test_data_stream_entry_is_parsed_to_typed_page() -> None:
    page = parse_data_entry(
        {
            b"kind": b"data",
            b"payload": json.dumps(
                {
                    "version": "20170714124155",
                    "data": {
                        "period": 1_721_865_600,
                        "page_no": 2,
                        "page_size": 3,
                        "devices": [
                            {
                                "resource_id": "device-1",
                                "status": 1,
                                "points": [
                                    {
                                        "resource_id": "point-1",
                                        "real_value": "23.8",
                                        "save_time": 1_721_865_599,
                                    }
                                ],
                            },
                            {
                                "resource_id": "device-2",
                                "status": 0,
                                "points": None,
                            },
                        ],
                    },
                }
            ).encode(),
        }
    )

    assert page == RealtimePage(
        period=1_721_865_600,
        page_no=2,
        page_size=3,
        devices=(
            DeviceSample(
                device_id="device-1",
                status=1,
                points=(
                    PointSample(
                        point_id="point-1",
                        device_id="device-1",
                        raw_value="23.8",
                        save_time=1_721_865_599,
                    ),
                ),
            ),
            DeviceSample(
                device_id="device-2",
                status=0,
                points=(),
            ),
        ),
    )


@pytest.mark.parametrize(
    "devices",
    [
        [
            {
                "resource_id": "device-1",
                "status": 1,
                "points": [],
            },
            {
                "resource_id": "device-1",
                "status": 0,
                "points": None,
            },
        ],
        [
            {
                "resource_id": "device-1",
                "status": 1,
                "points": [
                    {
                        "resource_id": "point-1",
                        "real_value": "1",
                        "save_time": 100,
                    }
                ],
            },
            {
                "resource_id": "device-2",
                "status": 1,
                "points": [
                    {
                        "resource_id": "point-1",
                        "real_value": "2",
                        "save_time": 100,
                    }
                ],
            },
        ],
    ],
)
def test_duplicate_resources_in_page_are_rejected(
    devices: list[dict[str, Any]],
) -> None:
    with pytest.raises(ValueError, match="duplicate"):
        parse_data_entry(
            {
                "kind": "data",
                "payload": json.dumps(
                    {
                        "data": {
                            "period": 100,
                            "page_no": 1,
                            "page_size": 1,
                            "devices": devices,
                        }
                    }
                ),
            }
        )


def test_out_of_range_period_is_rejected_as_bad_payload() -> None:
    with pytest.raises(ValueError, match="timestamp"):
        parse_data_entry(
            {
                "kind": "data",
                "payload": json.dumps(
                    {
                        "data": {
                            "period": 10**30,
                            "page_no": 1,
                            "page_size": 1,
                            "devices": [],
                        }
                    }
                ),
            }
        )


@pytest.mark.parametrize(
    ("period", "save_time"),
    [
        (401, None),
        (100, 401),
    ],
)
def test_future_timestamps_cannot_poison_realtime_state(
    period: int,
    save_time: int | None,
) -> None:
    points = (
        []
        if save_time is None
        else [
            {
                "resource_id": "point-1",
                "real_value": "1",
                "save_time": save_time,
            }
        ]
    )
    with pytest.raises(ValueError, match="future"):
        parse_data_entry(
            {
                "kind": "data",
                "payload": json.dumps(
                    {
                        "data": {
                            "period": period,
                            "page_no": 1,
                            "page_size": 1,
                            "devices": [
                                {
                                    "resource_id": "device-1",
                                    "status": 1,
                                    "points": points,
                                }
                            ],
                        }
                    }
                ),
            },
            now=datetime.fromtimestamp(100, UTC),
        )


def test_non_finite_empty_and_out_of_filter_values_are_counted() -> None:
    page = RealtimePage(
        period=100,
        page_no=1,
        page_size=1,
        devices=(
            DeviceSample(
                device_id="device-1",
                status=1,
                points=tuple(
                    PointSample(
                        point_id=f"point-{index}",
                        device_id="device-1",
                        raw_value=value,
                        save_time=100,
                    )
                    for index, value in enumerate(
                        ("23.8", "", "NaN", "Inf", "31"),
                        start=1,
                    )
                ),
            ),
        ),
    )

    values, discarded = filter_point_values(
        page,
        {
            f"point-{index}": PointDefinition(
                parent_id="device-1",
                filter_raw=(
                    "filter=DefFilter;max=30;min=20;times=2"
                    if index in {1, 5}
                    else None
                ),
            )
            for index in range(1, 6)
        },
    )

    assert values == (
        RealtimeValue(
            point_id="point-1",
            device_id="device-1",
            value=23.8,
            raw_value="23.8",
            save_time=datetime.fromtimestamp(100, UTC),
        ),
    )
    assert discarded == 4


def test_unknown_and_wrong_parent_points_are_discarded() -> None:
    page = RealtimePage(
        period=100,
        page_no=1,
        page_size=1,
        devices=(
            DeviceSample(
                device_id="device-1",
                status=1,
                points=(
                    PointSample(
                        point_id="unknown-point",
                        device_id="device-1",
                        raw_value="1",
                        save_time=100,
                    ),
                    PointSample(
                        point_id="wrong-parent",
                        device_id="device-1",
                        raw_value="2",
                        save_time=100,
                    ),
                ),
            ),
        ),
    )

    values, discarded = filter_point_values(
        page,
        {
            "wrong-parent": PointDefinition(
                parent_id="device-2",
                filter_raw=None,
            )
        },
    )

    assert values == ()
    assert discarded == 2


@pytest.mark.asyncio
async def test_consumer_commits_cache_events_metrics_and_cursor_atomically() -> None:
    saved_at = datetime.fromtimestamp(100, UTC)
    result = RealtimeWriteResult(
        cache_values=(
            RealtimeValue(
                point_id="point-1",
                device_id="device-1",
                value=23.8,
                raw_value="23.8",
                save_time=saved_at,
            ),
        ),
        accepted_devices=(
            DeviceSample(
                device_id="device-1",
                status=1,
                points=(),
            ),
        ),
        status_changes=(
            DeviceStatusChange(
                device_id="device-1",
                previous_status=0,
                status=1,
                changed_at=saved_at,
            ),
        ),
        discarded_values=2,
    )
    repository = FakeRepository(result)
    redis = FakeRedis()
    consumer = DataStreamConsumer(
        redis=redis,
        repository=repository,
    )

    handled = await consumer.process_entry(
        "9-0",
        {
            "kind": "data",
            "payload": json.dumps(
                {
                    "version": "20170714124155",
                    "data": {
                        "period": 100,
                        "page_no": 1,
                        "page_size": 1,
                        "devices": [
                            {
                                "resource_id": "device-1",
                                "status": 1,
                                "points": [],
                            }
                        ],
                    },
                }
            ),
        },
    )

    assert handled is True
    assert len(repository.pages) == 1
    assert repository.pages[0][0] == "9-0"
    assert repository.acknowledged == ["9-0"]
    assert len(redis.eval_calls) == 1
    script, numkeys, values = redis.eval_calls[0]
    assert numkeys == 7
    assert values[:7] == (
        "dcm:realtime:points",
        "dcm:internal:events",
        "dcm:ws:events",
        "dcm:worker:data-cursor",
        "dcm:worker:metrics",
        "dcm:ingress:data",
        "dcm:worker:data-lease",
    )
    assert "XDEL" in script
    assert redis.values["dcm:worker:data-cursor"] == "9-0"
    serialized = "\n".join(str(value) for value in values)
    assert '"value":"23.8"' in serialized
    assert (
        '"ch":"device:device-1","type":"values","data":{"status":1,"points":['
    ) in serialized
    assert (
        '"ch":"overview","type":"stats","data":{"device":{"id":"device-1","status":1'
    ) in serialized
    assert '"id":"point-1","v":"23.8","t":100' in serialized
    ws_events = [
        json.loads(value)
        for value in values
        if isinstance(value, str) and value.startswith('{"ch":')
    ]
    assert ws_events == [
        {
            "ch": "device:device-1",
            "type": "values",
            "data": {
                "status": 1,
                "points": [
                    {
                        "id": "point-1",
                        "v": "23.8",
                        "t": 100,
                    }
                ],
            },
        },
        {
            "ch": "overview",
            "type": "stats",
            "data": {
                "device": {
                    "id": "device-1",
                    "status": 1,
                    "t": 100,
                }
            },
        },
    ]
    assert "device_status" in script


@pytest.mark.asyncio
async def test_new_data_consumer_starts_at_stream_origin() -> None:
    redis = FakeRedis()
    consumer = DataStreamConsumer(
        redis=redis,
        repository=FakeRepository(
            RealtimeWriteResult(
                cache_values=(),
                accepted_devices=(),
                status_changes=(),
                discarded_values=0,
            )
        ),
    )

    cursor = await consumer.initial_cursor()

    assert cursor == "0-0"
    assert redis.values["dcm:worker:data-cursor"] == "0-0"


@pytest.mark.asyncio
async def test_startup_cleanup_removes_entries_through_cursor() -> None:
    redis = FakeRedis()
    consumer = DataStreamConsumer(
        redis=redis,
        repository=FakeRepository(
            RealtimeWriteResult(
                cache_values=(),
                accepted_devices=(),
                status_changes=(),
                discarded_values=0,
            )
        ),
    )

    await consumer.cleanup_consumed("9-0")

    script, numkeys, values = redis.eval_calls[0]
    assert numkeys == 2
    assert values[:3] == (
        "dcm:ingress:data",
        "dcm:worker:data-lease",
        "9-0",
    )
    assert "XTRIM" in script
    assert "MINID" in script
    assert "XDEL" in script
    assert consumer._repository.cleaned == ["9-0"]


@pytest.mark.asyncio
async def test_malformed_entry_is_dead_lettered_and_does_not_block() -> None:
    repository = FakeRepository(
        RealtimeWriteResult(
            cache_values=(),
            accepted_devices=(),
            status_changes=(),
            discarded_values=0,
        )
    )
    redis = FakeRedis()
    consumer = DataStreamConsumer(
        redis=redis,
        repository=repository,
    )

    handled = await consumer.process_entry(
        "10-0",
        {
            "kind": "data",
            "payload": "{not-json",
        },
    )

    assert handled is False
    assert repository.pages == []
    assert len(redis.eval_calls) == 1
    script, numkeys, values = redis.eval_calls[0]
    assert numkeys == 4
    assert values[:4] == (
        "dcm:worker:data-dead-letter",
        "dcm:worker:data-cursor",
        "dcm:ingress:data",
        "dcm:worker:data-lease",
    )
    assert "XADD" in script
    assert "XDEL" in script
    assert redis.values["dcm:worker:data-cursor"] == "10-0"


@pytest.mark.asyncio
async def test_redis_commit_failure_keeps_cursor_for_retry() -> None:
    class FailingRedis(FakeRedis):
        async def eval(
            self,
            _script: str,
            _numkeys: int,
            *_values: Any,
        ) -> list[int]:
            raise ConnectionError("redis unavailable")

    repository = FakeRepository(
        RealtimeWriteResult(
            cache_values=(),
            accepted_devices=(),
            status_changes=(),
            discarded_values=0,
        )
    )
    redis = FailingRedis()
    consumer = DataStreamConsumer(
        redis=redis,
        repository=repository,
    )

    with pytest.raises(ConnectionError):
        await consumer.process_entry(
            "11-0",
            {
                "kind": "data",
                "payload": json.dumps(
                    {
                        "data": {
                            "period": 100,
                            "page_no": 1,
                            "page_size": 1,
                            "devices": [],
                        }
                    }
                ),
            },
        )

    assert len(repository.pages) == 1
    assert repository.acknowledged == []
    assert "dcm:worker:data-cursor" not in redis.values


def test_cache_script_rejects_older_point_values() -> None:
    from app.worker.data_consumer import (
        _COMMIT_REALTIME,
        _DEAD_LETTER,
    )

    assert _COMMIT_REALTIME.index("'HGET'") < (_COMMIT_REALTIME.index("'HSET'"))
    assert "old_value['save_time']" in _COMMIT_REALTIME
    assert "> tonumber(new_value['save_time'])" in _COMMIT_REALTIME
    assert "updated_points[point_id] = true" in _COMMIT_REALTIME
    assert "filtered_points" in _COMMIT_REALTIME
    assert "table.concat(filtered_points, ',')" in _COMMIT_REALTIME
    assert ',"points":[' in _COMMIT_REALTIME
    assert _COMMIT_REALTIME.index("if should_publish then") < (
        _COMMIT_REALTIME.index("'PUBLISH'")
    )
    assert "'MAXLEN'," in _COMMIT_REALTIME
    assert "'10000'," in _COMMIT_REALTIME
    assert "'MAXLEN'," in _DEAD_LETTER
    assert "'1000'," in _DEAD_LETTER
    assert "worker singleton lease lost" in _COMMIT_REALTIME
    assert "worker singleton lease lost" in _DEAD_LETTER


@pytest.mark.asyncio
async def test_second_consumer_fails_fast_on_singleton_lease() -> None:
    class HeldLeaseRedis(FakeRedis):
        async def set(
            self,
            _key: str,
            _value: str,
            *,
            nx: bool,
            ex: int,
        ) -> bool:
            assert nx is True
            assert ex == 30
            return False

    consumer = DataStreamConsumer(
        redis=HeldLeaseRedis(),
        repository=FakeRepository(
            RealtimeWriteResult(
                cache_values=(),
                accepted_devices=(),
                status_changes=(),
                discarded_values=0,
            )
        ),
    )

    with pytest.raises(SingletonLeaseUnavailable, match="already held"):
        await consumer.start()


@pytest.mark.asyncio
async def test_lease_loss_terminates_consumer_supervisor() -> None:
    class LostLeaseRedis(FakeRedis):
        async def xread(
            self,
            streams: dict[str, str],
            *,
            count: int,
            block: int,
        ) -> list[Any]:
            self.xread_calls.append((streams, count, block))
            await asyncio.sleep(0)
            return []

        async def eval(
            self,
            script: str,
            numkeys: int,
            *values: Any,
        ) -> Any:
            if "EXPIRE" in script:
                return 0
            return await super().eval(script, numkeys, *values)

    redis = LostLeaseRedis()
    consumer = DataStreamConsumer(
        redis=redis,
        repository=FakeRepository(
            RealtimeWriteResult(
                cache_values=(),
                accepted_devices=(),
                status_changes=(),
                discarded_values=0,
            )
        ),
        lease_ttl_s=1,
        lease_renew_interval_s=0.01,
    )

    await consumer.start()
    try:
        with pytest.raises(
            SingletonLeaseUnavailable,
            match="was lost",
        ):
            await consumer.wait()
    finally:
        await consumer.stop()


@pytest.mark.asyncio
async def test_ambiguous_redis_failure_reloads_persisted_cursor() -> None:
    class AmbiguousRedis(FakeRedis):
        def __init__(self) -> None:
            super().__init__()
            self.cursors: list[str] = []
            self.eval_failed = False

        async def xread(
            self,
            streams: dict[str, str],
            *,
            count: int,
            block: int,
        ) -> list[Any]:
            del count, block
            cursor = streams["dcm:ingress:data"]
            self.cursors.append(cursor)
            if len(self.cursors) == 1:
                return [
                    (
                        "dcm:ingress:data",
                        [
                            (
                                "9-0",
                                {
                                    "kind": "data",
                                    "payload": json.dumps(
                                        {
                                            "data": {
                                                "period": 100,
                                                "page_no": 1,
                                                "page_size": 1,
                                                "devices": [],
                                            }
                                        }
                                    ),
                                },
                            )
                        ],
                    )
                ]
            raise asyncio.CancelledError

        async def eval(
            self,
            script: str,
            numkeys: int,
            *values: Any,
        ) -> list[int]:
            result = await super().eval(
                script,
                numkeys,
                *values,
            )
            if not self.eval_failed:
                self.eval_failed = True
                raise ConnectionError("response lost")
            return result

    redis = AmbiguousRedis()
    consumer = DataStreamConsumer(
        redis=redis,
        repository=FakeRepository(
            RealtimeWriteResult(
                cache_values=(),
                accepted_devices=(),
                status_changes=(),
                discarded_values=0,
            )
        ),
        sleep=_no_sleep,
    )

    with pytest.raises(asyncio.CancelledError):
        await consumer.run()

    assert redis.cursors == ["0-0", "9-0"]
    assert consumer._repository.cleaned[-1] == "9-0"


@pytest.mark.asyncio
async def test_consumer_reads_one_large_entry_at_a_time() -> None:
    class OneReadRedis(FakeRedis):
        async def xread(
            self,
            streams: dict[str, str],
            *,
            count: int,
            block: int,
        ) -> list[Any]:
            self.xread_calls.append((streams, count, block))
            raise asyncio.CancelledError

    redis = OneReadRedis()
    consumer = DataStreamConsumer(
        redis=redis,
        repository=FakeRepository(
            RealtimeWriteResult(
                cache_values=(),
                accepted_devices=(),
                status_changes=(),
                discarded_values=0,
            )
        ),
    )

    with pytest.raises(asyncio.CancelledError):
        await consumer.run()

    assert redis.xread_calls == [({"dcm:ingress:data": "0-0"}, 1, 1_000)]


@pytest.mark.asyncio
async def test_cache_reconciliation_removes_soft_deleted_point_fields() -> None:
    redis = FakeRedis()
    redis.hashes["dcm:realtime:points"] = {
        "point-1": "{}",
        "deleted-point": "{}",
    }
    repository = FakeRepository(
        RealtimeWriteResult(
            cache_values=(),
            accepted_devices=(),
            status_changes=(),
            discarded_values=0,
        )
    )
    consumer = DataStreamConsumer(
        redis=redis,
        repository=repository,
    )

    await consumer.reconcile_cache()

    assert redis.hashes["dcm:realtime:points"] == {"point-1": "{}"}
    assert redis.deleted_hash_fields == [("deleted-point",)]


@pytest.mark.asyncio
async def test_consumer_dependency_failures_back_off_to_sixty_seconds() -> None:
    class FailingRedis(FakeRedis):
        async def xread(
            self,
            _streams: dict[str, str],
            *,
            count: int,
            block: int,
        ) -> list[Any]:
            del count, block
            raise ConnectionError("redis unavailable")

    delays: list[float] = []

    async def sleep(delay: float) -> None:
        delays.append(delay)
        if len(delays) == 7:
            raise asyncio.CancelledError

    consumer = DataStreamConsumer(
        redis=FailingRedis(),
        repository=FakeRepository(
            RealtimeWriteResult(
                cache_values=(),
                accepted_devices=(),
                status_changes=(),
                discarded_values=0,
            )
        ),
        sleep=sleep,
    )

    with pytest.raises(asyncio.CancelledError):
        await consumer.run()

    assert delays == [1, 2, 4, 8, 16, 32, 60]


class FakeResult:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows

    def all(self) -> list[tuple[Any, ...]]:
        return self._rows

    def scalar_one_or_none(self) -> Any:
        if not self._rows:
            return None
        return self._rows[0][0]


class FakeSession:
    def __init__(self) -> None:
        self.commands: list[tuple[str, Any]] = []
        self.committed = False

    async def execute(
        self,
        statement: object,
        parameters: Any = None,
    ) -> FakeResult:
        sql = str(statement)
        self.commands.append((sql, parameters))
        if "FROM realtime_ingest_outbox" in sql:
            return FakeResult([])
        if "SELECT resource_id, filter_raw" in sql:
            return FakeResult(
                [
                    (
                        "point-1",
                        "filter=DefFilter;max=30;min=20;times=2",
                        "device-1",
                    ),
                    ("point-2", None, "device-2"),
                ]
            )
        if "SELECT resource_id, comm_status, last_seen" in sql:
            return FakeResult(
                [
                    (
                        "device-1",
                        0,
                        datetime.fromtimestamp(90, UTC),
                    ),
                    (
                        "device-2",
                        1,
                        datetime.fromtimestamp(110, UTC),
                    ),
                ]
            )
        return FakeResult([])

    async def commit(self) -> None:
        self.committed = True


class FakeDatabase:
    def __init__(self) -> None:
        self.session_value = FakeSession()

    @asynccontextmanager
    async def session(self):
        yield self.session_value


@pytest.mark.asyncio
async def test_database_write_is_batched_idempotent_and_order_safe() -> None:
    database = FakeDatabase()
    repository = DatabaseRealtimeRepository(database=database)
    page = RealtimePage(
        period=100,
        page_no=1,
        page_size=1,
        devices=(
            DeviceSample(
                device_id="device-1",
                status=1,
                points=(
                    PointSample(
                        point_id="point-1",
                        device_id="device-1",
                        raw_value="23.8",
                        save_time=100,
                    ),
                ),
            ),
            DeviceSample(
                device_id="device-2",
                status=0,
                points=(
                    PointSample(
                        point_id="point-2",
                        device_id="device-2",
                        raw_value="1",
                        save_time=100,
                    ),
                ),
            ),
        ),
    )

    result = await repository.apply("9-0", page)

    commands = database.session_value.commands
    point_insert = next(
        command for command in commands if "INSERT INTO point_values" in command[0]
    )
    assert "ON CONFLICT (point_id, time) DO NOTHING" in point_insert[0]
    assert len(point_insert[1]) == 2
    device_update = next(
        command for command in commands if "UPDATE devices" in command[0]
    )
    assert device_update[1] == [
        {
            "device_id": "device-1",
            "status": 1,
            "last_seen": datetime.fromtimestamp(100, UTC),
        }
    ]
    status_insert = next(
        command for command in commands if "INSERT INTO device_status_log" in command[0]
    )
    assert status_insert[1][0]["device_id"] == "device-1"
    assert result.status_changes == (
        DeviceStatusChange(
            device_id="device-1",
            previous_status=0,
            status=1,
            changed_at=datetime.fromtimestamp(100, UTC),
        ),
    )
    # Reordered-device pages still cache every persisted point; only device
    # last_seen/status acceptance stays period-gated (issue #6).
    assert [value.point_id for value in result.cache_values] == [
        "point-1",
        "point-2",
    ]
    assert [device.device_id for device in result.accepted_devices] == ["device-1"]
    assert database.session_value.committed is True
    outbox_insert = next(
        command
        for command in commands
        if "INSERT INTO realtime_ingest_outbox" in command[0]
    )
    assert outbox_insert[1]["source_id"] == "9-0"
    assert outbox_insert[1]["source_ms"] == 9
    assert outbox_insert[1]["source_seq"] == 0


@pytest.mark.asyncio
async def test_existing_outbox_replays_exact_result_without_db_reapply() -> None:
    saved = {
        "cache_values": [
            {
                "point_id": "point-1",
                "device_id": "device-1",
                "value": 23.8,
                "raw_value": "23.8",
                "save_time": 100,
            }
        ],
        "accepted_devices": [{"device_id": "device-1", "status": 1}],
        "status_changes": [
            {
                "device_id": "device-1",
                "previous_status": 0,
                "status": 1,
                "changed_at": 100,
            }
        ],
        "discarded_values": 2,
    }

    class ExistingOutboxSession(FakeSession):
        async def execute(
            self,
            statement: object,
            parameters: Any = None,
        ) -> FakeResult:
            sql = str(statement)
            self.commands.append((sql, parameters))
            if "FROM realtime_ingest_outbox" in sql:
                return FakeResult([(saved,)])
            return FakeResult([])

    database = FakeDatabase()
    database.session_value = ExistingOutboxSession()
    repository = DatabaseRealtimeRepository(database=database)

    result = await repository.apply(
        "10-2",
        RealtimePage(
            period=100,
            page_no=1,
            page_size=1,
            devices=(),
        ),
    )

    assert result.status_changes == (
        DeviceStatusChange(
            device_id="device-1",
            previous_status=0,
            status=1,
            changed_at=datetime.fromtimestamp(100, UTC),
        ),
    )
    assert not any(
        "INSERT INTO point_values" in sql
        or "UPDATE devices" in sql
        or "INSERT INTO device_status_log" in sql
        for sql, _parameters in database.session_value.commands
    )


@pytest.mark.asyncio
async def test_outbox_cleanup_uses_numeric_stream_id_columns() -> None:
    database = FakeDatabase()
    repository = DatabaseRealtimeRepository(database=database)

    await repository.cleanup_acknowledged("10-2")

    sql, parameters = database.session_value.commands[0]
    assert "source_ms < :source_ms" in sql
    assert "source_seq <= :source_seq" in sql
    assert parameters == {"source_ms": 10, "source_seq": 2}


@pytest.mark.asyncio
async def test_outbox_acknowledgement_clears_all_results_through_cursor() -> None:
    database = FakeDatabase()
    repository = DatabaseRealtimeRepository(database=database)

    await repository.acknowledge("10-2")

    sql, parameters = database.session_value.commands[0]
    assert "source_ms < :source_ms" in sql
    assert "source_seq <= :source_seq" in sql
    assert parameters == {"source_ms": 10, "source_seq": 2}
