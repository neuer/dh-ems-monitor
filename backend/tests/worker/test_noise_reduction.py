from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from app.worker.alarm_consumer import DatabaseAlarmRepository, parse_alarm_entry
from app.worker.noise import (
    DatabaseNoiseReducer,
    DatabaseStormSummaryRepository,
    NoiseConfigError,
    NoiseDecision,
    StormSummary,
    StormSummaryScheduler,
    parse_noise_settings,
)
from tests.worker.test_alarm_consumer import (
    FakeDatabase as AlarmFakeDatabase,
    _alarm_row,
    _entry,
    _occurrence_payload,
)

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
NOW = datetime(2026, 7, 26, 4, 0, tzinfo=UTC)


class FakeMappings:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def all(self) -> list[dict[str, Any]]:
        return self._rows

    def one(self) -> dict[str, Any]:
        assert len(self._rows) == 1
        return self._rows[0]

    def one_or_none(self) -> dict[str, Any] | None:
        assert len(self._rows) <= 1
        return None if not self._rows else self._rows[0]


class FakeResult:
    def __init__(
        self,
        *,
        rows: list[dict[str, Any]] | None = None,
        scalar: object = None,
    ) -> None:
        self._rows = rows or []
        self._scalar = scalar

    def mappings(self) -> FakeMappings:
        return FakeMappings(self._rows)

    def scalar_one(self) -> object:
        assert self._scalar is not None
        return self._scalar

    def scalar_one_or_none(self) -> object:
        return self._scalar


class ScriptedSession:
    def __init__(self, responses: list[FakeResult]) -> None:
        self._responses = responses
        self.calls: list[tuple[str, Any]] = []
        self.committed = False

    async def execute(
        self,
        statement: object,
        parameters: Any = None,
    ) -> FakeResult:
        self.calls.append((str(statement), parameters))
        assert self._responses, f"unexpected SQL: {statement}"
        return self._responses.pop(0)

    async def commit(self) -> None:
        self.committed = True


class ScriptedDatabase:
    def __init__(self, session: ScriptedSession) -> None:
        self.session_value = session

    @asynccontextmanager
    async def session(self):
        yield self.session_value


def _settings_rows(
    *,
    window_min: float = 5,
    global_per_min: int = 50,
    device_per_min: int = 10,
    summary_interval_min: float = 5,
) -> list[dict[str, Any]]:
    return [
        {"key": "debounce", "value": {"window_min": window_min}},
        {
            "key": "storm",
            "value": {
                "global_per_min": global_per_min,
                "device_per_min": device_per_min,
                "summary_interval_min": summary_interval_min,
            },
        },
    ]


def _message(*, guid: str = "alarm-1", event_time: datetime = NOW):
    return parse_alarm_entry(
        _entry(
            _occurrence_payload(
                guid=guid,
                event_time=int(event_time.timestamp()),
            )
        ),
        now=NOW + timedelta(minutes=10),
    )


def test_noise_settings_accept_time_acceleration_but_reject_corruption() -> None:
    config = parse_noise_settings(
        {
            "debounce": {"window_min": 0.2},
            "storm": {
                "global_per_min": 50,
                "device_per_min": 10,
                "summary_interval_min": 0.2,
            },
        }
    )

    assert config.debounce_window == timedelta(seconds=12)
    assert config.storm_window == timedelta(minutes=1)
    assert config.summary_interval == timedelta(seconds=12)

    invalid_values = (
        {},
        {"debounce": {"window_min": True}, "storm": {}},
        {
            "debounce": {"window_min": 5},
            "storm": {
                "global_per_min": 50.5,
                "device_per_min": 10,
                "summary_interval_min": 5,
            },
        },
        {
            "debounce": {"window_min": 5},
            "storm": {
                "global_per_min": 50,
                "device_per_min": 0,
                "summary_interval_min": float("inf"),
            },
        },
        {
            "debounce": {"window_min": 1e308},
            "storm": {
                "global_per_min": 50,
                "device_per_min": 10,
                "summary_interval_min": 5,
            },
        },
    )
    for value in invalid_values:
        with pytest.raises(NoiseConfigError):
            parse_noise_settings(value)


@pytest.mark.asyncio
async def test_silence_short_circuits_debounce_and_storm_queries() -> None:
    session = ScriptedSession([])
    reducer = DatabaseNoiseReducer()

    decision = await reducer.decide(
        session,
        _message(),
        silenced=True,
    )

    assert decision == NoiseDecision()
    assert session.calls == []


@pytest.mark.asyncio
async def test_duplicate_guid_reuses_original_noise_decision_without_counting_twice() -> (
    None
):
    session = ScriptedSession(
        [
            FakeResult(
                rows=[
                    {
                        "occurred": True,
                        "dedup_parent_guid": "alarm-root",
                        "storm_merged": False,
                    }
                ]
            )
        ]
    )
    reducer = DatabaseNoiseReducer()

    decision = await reducer.decide(
        session,
        _message(),
        silenced=False,
    )

    assert decision == NoiseDecision(dedup_parent_guid="alarm-root")
    assert len(session.calls) == 1


@pytest.mark.asyncio
async def test_debounce_points_child_to_first_guid_and_increments_only_parent() -> None:
    session = ScriptedSession(
        [
            FakeResult(rows=[]),
            FakeResult(rows=_settings_rows()),
            FakeResult(scalar="alarm-root"),
            FakeResult(),
        ]
    )
    reducer = DatabaseNoiseReducer()

    decision = await reducer.decide(
        session,
        _message(guid="alarm-child"),
        silenced=False,
    )

    assert decision == NoiseDecision(dedup_parent_guid="alarm-root")
    dedup_sql, dedup_params = session.calls[2]
    assert "dedup_parent_guid IS NULL" in dedup_sql
    # 窗口内已恢复的父行仍可吸收抖动（DEC-061）；人工关闭的不再当父行
    assert "NOT a.recovered" not in dedup_sql
    assert "NOT a.manual_closed" in dedup_sql
    assert "a.event_time > :window_start" in dedup_sql
    assert "a.event_type IS NOT DISTINCT FROM :event_type" in dedup_sql
    assert dedup_params["window_start"] == NOW - timedelta(minutes=5)


@pytest.mark.asyncio
async def test_storm_count_sql_excludes_recovered_and_closed() -> None:
    session = ScriptedSession(
        [
            FakeResult(rows=[]),
            FakeResult(rows=_settings_rows()),
            FakeResult(scalar=None),
            FakeResult(scalar="device-1"),
            FakeResult(
                rows=[
                    {
                        "global_count": 0,
                        "device_count": 0,
                    }
                ]
            ),
        ]
    )
    reducer = DatabaseNoiseReducer()
    await reducer.decide(
        session,
        _message(guid="alarm-new"),
        silenced=False,
    )
    count_sql = next(
        sql for sql, _ in session.calls if "global_count" in sql
    )
    assert "NOT a.recovered" in count_sql
    assert "NOT a.manual_closed" in count_sql


@pytest.mark.asyncio
async def test_initialization_history_is_grouped_but_never_enters_storm() -> None:
    session = ScriptedSession(
        [
            FakeResult(rows=[]),
            FakeResult(rows=_settings_rows()),
            FakeResult(scalar="history-parent"),
            FakeResult(),
        ]
    )
    reducer = DatabaseNoiseReducer()
    original = _occurrence_payload(guid="history-root")
    message = parse_alarm_entry(
        _entry(
            {
                **original,
                "_raw_payload": original,
                "_ingest_source": "init",
            }
        ),
        now=NOW + timedelta(minutes=10),
    )

    decision = await reducer.decide(
        session,
        message,
        silenced=False,
    )

    assert decision == NoiseDecision(dedup_parent_guid="history-parent")
    assert len(session.calls) == 4
    assert "FROM points" not in "\n".join(sql for sql, _ in session.calls)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("global_count", "device_count"),
    [
        (50, 0),
        (0, 10),
    ],
)
async def test_storm_marks_the_alarm_that_strictly_crosses_either_threshold(
    global_count: int,
    device_count: int,
) -> None:
    session = ScriptedSession(
        [
            FakeResult(rows=[]),
            FakeResult(rows=_settings_rows()),
            FakeResult(scalar=None),
            FakeResult(scalar="device-1"),
            FakeResult(
                rows=[
                    {
                        "global_count": global_count,
                        "device_count": device_count,
                    }
                ]
            ),
        ]
    )
    reducer = DatabaseNoiseReducer()

    decision = await reducer.decide(
        session,
        _message(),
        silenced=False,
    )

    assert decision == NoiseDecision(storm_merged=True)
    count_sql, count_params = session.calls[4]
    assert "a.dedup_parent_guid IS NULL" in count_sql
    assert "NOT a.silenced" in count_sql
    assert "NOT a.masked" in count_sql
    assert "CAST(:device_id AS text)" in count_sql
    assert count_params["window_start"] == NOW - timedelta(minutes=1)


@pytest.mark.asyncio
async def test_storm_automatically_exits_when_rolling_window_falls_below_limits() -> (
    None
):
    session = ScriptedSession(
        [
            FakeResult(rows=[]),
            FakeResult(rows=_settings_rows()),
            FakeResult(scalar=None),
            FakeResult(scalar="device-1"),
            FakeResult(
                rows=[
                    {
                        "global_count": 49,
                        "device_count": 9,
                    }
                ]
            ),
        ]
    )
    reducer = DatabaseNoiseReducer()

    decision = await reducer.decide(
        session,
        _message(),
        silenced=False,
    )

    assert decision == NoiseDecision()


@dataclass
class OrderedMatcher:
    events: list[str]

    async def match(self, _session: Any, **_kwargs: Any) -> int | None:
        self.events.append("silence")
        return None


@dataclass
class OrderedReducer:
    events: list[str]

    async def decide(
        self,
        _session: Any,
        _message_value: Any,
        *,
        silenced: bool,
    ) -> NoiseDecision:
        assert silenced is False
        self.events.append("noise")
        return NoiseDecision(
            dedup_parent_guid="alarm-root",
            storm_merged=False,
        )


@pytest.mark.asyncio
async def test_alarm_transaction_runs_silence_then_noise_and_keeps_child_row() -> None:
    row = _alarm_row(occurred=True)
    row["guid"] = "alarm-child"
    row["dedup_parent_guid"] = "alarm-root"
    database = AlarmFakeDatabase(alarm_row=row)
    events: list[str] = []
    repository = DatabaseAlarmRepository(
        database=database,
        silence_matcher=OrderedMatcher(events),
        noise_reducer=OrderedReducer(events),
    )

    await repository.apply("30-1", _message(guid="alarm-child"))

    assert events == ["silence", "noise"]
    alarm_sql, params = next(
        (sql, params)
        for sql, params in database.session_value.commands
        if "INSERT INTO alarms" in sql
    )
    assert "dedup_parent_guid" in alarm_sql
    assert "storm_merged" in alarm_sql
    assert "last_occur_at = GREATEST" in alarm_sql
    assert params["dedup_parent_guid"] == "alarm-root"
    assert params["storm_merged"] is False
    assert params["guid"] == "alarm-child"


@pytest.mark.asyncio
async def test_due_storm_rows_become_one_durable_summary_and_are_linked() -> None:
    first_created = NOW - timedelta(minutes=6)
    session = ScriptedSession(
        [
            FakeResult(scalar=first_created),
            FakeResult(rows=_settings_rows()),
            FakeResult(
                rows=[
                    {
                        "guid": "storm-1",
                        "event_time": NOW - timedelta(minutes=6),
                        "created_at": first_created,
                        "level": 2,
                        "device_id": "device-1",
                    },
                    {
                        "guid": "storm-2",
                        "event_time": NOW - timedelta(minutes=5, seconds=30),
                        "created_at": first_created + timedelta(seconds=30),
                        "level": 3,
                        "device_id": "device-2",
                    },
                ]
            ),
            FakeResult(scalar=7),
            FakeResult(),
        ]
    )
    repository = DatabaseStormSummaryRepository(
        database=ScriptedDatabase(session)
    )

    summaries = await repository.flush_due(NOW)

    assert summaries == (
        StormSummary(
            id=7,
            window_start=first_created,
            window_end=first_created + timedelta(minutes=5),
            first_event_at=NOW - timedelta(minutes=6),
            last_event_at=NOW - timedelta(minutes=5, seconds=30),
            alarm_count=2,
            level_counts={"2": 1, "3": 1},
            device_counts={"device-1": 1, "device-2": 1},
        ),
    )
    insert_sql, insert_params = session.calls[3]
    assert "INSERT INTO storm_summary_outbox" in insert_sql
    assert insert_params["alarm_count"] == 2
    link_sql, link_params = session.calls[4]
    assert "storm_summary_id = :summary_id" in link_sql
    assert link_params == {
        "summary_id": 7,
        "guids": ["storm-1", "storm-2"],
    }
    assert session.committed is True


@pytest.mark.asyncio
async def test_storm_summary_waits_for_settings_driven_interval() -> None:
    session = ScriptedSession(
        [
            FakeResult(scalar=NOW - timedelta(minutes=4)),
            FakeResult(rows=_settings_rows(summary_interval_min=5)),
        ]
    )
    repository = DatabaseStormSummaryRepository(
        database=ScriptedDatabase(session)
    )

    assert await repository.flush_due(NOW) == ()
    assert len(session.calls) == 2
    assert session.committed is False


@pytest.mark.asyncio
async def test_no_pending_storm_skips_settings_lock() -> None:
    session = ScriptedSession([FakeResult(scalar=None)])
    repository = DatabaseStormSummaryRepository(
        database=ScriptedDatabase(session)
    )

    assert await repository.flush_due(NOW) == ()
    assert len(session.calls) == 1
    assert "FROM app_settings" not in session.calls[0][0]


@dataclass
class FakeSummaryRepository:
    calls: list[datetime] = field(default_factory=list)

    async def flush_due(self, now: datetime) -> tuple[StormSummary, ...]:
        self.calls.append(now)
        return ()


@pytest.mark.asyncio
async def test_scheduler_run_once_uses_injected_utc_clock() -> None:
    repository = FakeSummaryRepository()
    scheduler = StormSummaryScheduler(
        repository=repository,
        wall_clock=lambda: NOW,
    )

    await scheduler.run_once()

    assert repository.calls == [NOW]


def test_fresh_and_existing_databases_include_storm_summary_outbox() -> None:
    schema = (REPOSITORY_ROOT / "schema.sql").read_text(encoding="utf-8")
    migration = (
        REPOSITORY_ROOT / "deploy/migrations/006_alarm_noise_pipeline.sql"
    ).read_text(encoding="utf-8")

    assert "CREATE TABLE storm_summary_outbox" in schema
    assert "CREATE TABLE IF NOT EXISTS storm_summary_outbox" in migration
    for sql in (schema, migration):
        assert "storm_summary_id" in sql
        assert "idx_storm_summary_pending" in sql
