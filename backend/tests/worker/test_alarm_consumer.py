from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, Mapping

import pytest

from app.worker.alarm_consumer import (
    AlarmEvent,
    AlarmMessage,
    AlarmStreamConsumer,
    AlarmWriteResult,
    DatabaseAlarmRepository,
    SingletonAlarmLeaseUnavailable,
    parse_alarm_entry,
)


def _occurrence_payload(
    *,
    event_time: int = 100,
    guid: str = "alarm-1",
) -> dict[str, Any]:
    return {
        "guid": guid,
        "resource_id": "point-1",
        "msg_type": 0,
        "event_location": "机房 A",
        "event_source": "UPS/输出电压",
        "masked": 0,
        "event_alarm": {
            "event_type": 2,
            "event_snapshot": "238.6",
            "event_level": "1",
            "event_time": event_time,
            "content": "输出电压过高",
        },
    }


def _entry(payload: dict[str, Any]) -> dict[str, str]:
    return {
        "kind": "alarm",
        "payload": json.dumps(payload, ensure_ascii=False),
    }


def _lifecycle_payload(
    msg_type: int,
    timestamp: int | None,
    *,
    guid: str = "alarm-1",
) -> dict[str, Any]:
    definitions = {
        1: ("event_recover", "recover_time", "recover_des", "recover_by"),
        2: ("event_accept", "accept_time", "accept_des", "accept_by"),
        3: ("event_confirm", "confirm_time", "confirm_des", "confirm_by"),
    }
    section_name, time_name, description_name, actor_name = definitions[msg_type]
    return {
        "guid": guid,
        "resource_id": "point-1",
        "msg_type": msg_type,
        section_name: {
            time_name: timestamp,
            description_name: "处理说明",
            actor_name: "operator",
        },
    }


def test_occurrence_is_parsed_and_original_item_is_preserved() -> None:
    original = {
        **_occurrence_payload(),
        "resource_ids": "point-1",
    }
    queued = _occurrence_payload()
    queued["_raw_payload"] = original

    message = parse_alarm_entry(
        _entry(queued),
        now=datetime.fromtimestamp(100, UTC),
    )

    assert message == AlarmMessage(
        guid="alarm-1",
        resource_id="point-1",
        msg_type=0,
        lifecycle_time=datetime.fromtimestamp(100, UTC),
        event_type=2,
        level=1,
        content="输出电压过高",
        snapshot="238.6",
        event_location="机房 A",
        event_source="UPS/输出电压",
        masked=False,
        description=None,
        actor=None,
        raw_payload=original,
    )


@pytest.mark.parametrize(
    (
        "msg_type",
        "section_name",
        "time_name",
        "time_value",
        "description_name",
        "actor_name",
    ),
    [
        (1, "event_recover", "recover_time", 101, "recover_des", "recover_by"),
        (2, "event_accept", "accept_time", 102, "accept_des", "accept_by"),
        (3, "event_confirm", "confirm_time", 103, "confirm_des", "confirm_by"),
        (2, "event_accept", "accept_time", None, "accept_des", "accept_by"),
    ],
)
def test_non_occurrence_lifecycle_is_parsed(
    msg_type: int,
    section_name: str,
    time_name: str,
    time_value: int | None,
    description_name: str,
    actor_name: str,
) -> None:
    payload = {
        "guid": "alarm-1",
        "resource_id": "point-1",
        "msg_type": msg_type,
        section_name: {
            time_name: time_value,
            description_name: "处理说明",
            actor_name: "operator",
        },
    }

    message = parse_alarm_entry(
        _entry(payload),
        now=datetime.fromtimestamp(200, UTC),
    )

    assert message.lifecycle_time == (
        None if time_value is None else datetime.fromtimestamp(time_value, UTC)
    )
    assert message.description == "处理说明"
    assert message.actor == "operator"


def test_future_lifecycle_time_cannot_lock_alarm_state() -> None:
    with pytest.raises(ValueError, match="future"):
        parse_alarm_entry(
            _entry(_occurrence_payload(event_time=401)),
            now=datetime.fromtimestamp(100, UTC),
        )


def test_occurrence_requires_routable_alarm_level() -> None:
    payload = _occurrence_payload()
    del payload["event_alarm"]["event_level"]

    with pytest.raises(ValueError, match="event_level"):
        parse_alarm_entry(
            _entry(payload),
            now=datetime.fromtimestamp(100, UTC),
        )


class FakeMappingView:
    def __init__(self, row: dict[str, Any] | None) -> None:
        self._row = row

    def one_or_none(self) -> dict[str, Any] | None:
        return self._row


class FakeResult:
    def __init__(
        self,
        *,
        scalar: Any = None,
        row: dict[str, Any] | None = None,
    ) -> None:
        self._scalar = scalar
        self._row = row

    def scalar_one_or_none(self) -> Any:
        return self._scalar

    def mappings(self) -> FakeMappingView:
        return FakeMappingView(self._row)


def _alarm_row(*, occurred: bool) -> dict[str, Any]:
    return {
        "guid": "alarm-1",
        "resource_id": "point-1",
        "resource_kind": "point",
        "occurred": occurred,
        "level": 1 if occurred else None,
        "event_type": 2 if occurred else None,
        "content": "输出电压过高" if occurred else None,
        "snapshot": "238.6" if occurred else None,
        "event_time": (datetime.fromtimestamp(100, UTC) if occurred else None),
        "event_location": "机房 A" if occurred else None,
        "event_source": "UPS/输出电压" if occurred else None,
        "masked": False,
        "silenced": False,
        "storm_merged": False,
        "dedup_count": 1,
        "dedup_parent_guid": None,
        "last_occur_at": (datetime.fromtimestamp(100, UTC) if occurred else None),
        "recovered": not occurred,
        "recover_time": (None if occurred else datetime.fromtimestamp(101, UTC)),
        "recover_source": None if occurred else "ems",
        "acked": False,
        "ack_by": None,
        "ack_time": None,
        "ack_note": None,
        "manual_closed": False,
        "closed_by": None,
        "closed_time": None,
        "closed_note": None,
        "remind_count": 0,
        "ems_accept_time": None,
        "ems_accept_des": None,
        "ems_accept_by": None,
        "ems_confirm_time": None,
        "ems_confirm_des": None,
        "ems_confirm_by": None,
    }


class FakeSession:
    def __init__(
        self,
        *,
        alarm_row: dict[str, Any] | None,
        outbox: object = None,
    ) -> None:
        self.alarm_row = alarm_row
        self.outbox = outbox
        self.commands: list[tuple[str, Any]] = []
        self.committed = False

    async def execute(
        self,
        statement: object,
        parameters: Any = None,
    ) -> FakeResult:
        sql = str(statement)
        self.commands.append((sql, parameters))
        if "SELECT result FROM alarm_ingest_outbox" in sql:
            return FakeResult(scalar=self.outbox)
        if "RETURNING" in sql and "alarms" in sql:
            return FakeResult(row=self.alarm_row)
        return FakeResult()

    async def commit(self) -> None:
        self.committed = True


class FakeDatabase:
    def __init__(
        self,
        *,
        alarm_row: dict[str, Any] | None,
        outbox: object = None,
    ) -> None:
        self.session_value = FakeSession(
            alarm_row=alarm_row,
            outbox=outbox,
        )

    @asynccontextmanager
    async def session(self):
        yield self.session_value


class FakeNotificationRouter:
    def __init__(self) -> None:
        self.calls: list[
            tuple[FakeSession, AlarmMessage, Mapping[str, Any]]
        ] = []

    async def route_lifecycle(
        self,
        session: FakeSession,
        message: AlarmMessage,
        row: Mapping[str, Any],
    ) -> int:
        self.calls.append((session, message, row))
        return 4


class FakeWebhookRouter(FakeNotificationRouter):
    pass


@pytest.mark.asyncio
async def test_occurrence_logs_raw_upserts_and_emits_alarm_event_atomically() -> None:
    database = FakeDatabase(alarm_row=_alarm_row(occurred=True))
    repository = DatabaseAlarmRepository(database=database)
    message = parse_alarm_entry(
        _entry(_occurrence_payload()),
        now=datetime.fromtimestamp(100, UTC),
    )

    result = await repository.apply("10-2", message)

    commands = database.session_value.commands
    raw_index = next(
        index
        for index, (sql, _parameters) in enumerate(commands)
        if "INSERT INTO alarm_msg_log" in sql
    )
    alarm_index = next(
        index
        for index, (sql, _parameters) in enumerate(commands)
        if "INSERT INTO alarms" in sql
    )
    outbox_index = next(
        index
        for index, (sql, _parameters) in enumerate(commands)
        if "INSERT INTO alarm_ingest_outbox" in sql
    )
    assert raw_index < alarm_index < outbox_index
    assert commands[raw_index][1]["payload"] == json.dumps(
        message.raw_payload,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    assert "alarms.event_time < EXCLUDED.event_time" in (commands[alarm_index][0])
    assert len(result.events) == 1
    event = json.loads(result.events[0].payload)
    assert event["ch"] == "alarms"
    assert event["type"] == "alarm"
    assert event["data"]["occurred"] is True
    assert database.session_value.committed is True


@pytest.mark.asyncio
async def test_notification_intents_are_routed_before_alarm_commit() -> None:
    database = FakeDatabase(alarm_row=_alarm_row(occurred=True))
    router = FakeNotificationRouter()
    repository = DatabaseAlarmRepository(
        database=database,
        notification_router=router,
    )
    message = parse_alarm_entry(
        _entry(_occurrence_payload()),
        now=datetime.fromtimestamp(100, UTC),
    )

    await repository.apply("10-3", message)

    assert router.calls == [
        (
            database.session_value,
            message,
            _alarm_row(occurred=True),
        )
    ]
    assert database.session_value.committed is True
    outbox_index = next(
        index
        for index, (sql, _params) in enumerate(
            database.session_value.commands
        )
        if "INSERT INTO alarm_ingest_outbox" in sql
    )
    assert outbox_index == len(database.session_value.commands) - 1


@pytest.mark.asyncio
async def test_notification_config_error_fails_closed_without_outbox() -> None:
    from app.worker.notification_pipeline import (
        NotificationPipelineConfigError,
    )

    class BrokenRouter:
        async def route_lifecycle(
            self,
            session: FakeSession,
            message: AlarmMessage,
            row: Mapping[str, Any],
        ) -> int:
            raise NotificationPipelineConfigError("matrix broken")

    database = FakeDatabase(alarm_row=_alarm_row(occurred=True))
    repository = DatabaseAlarmRepository(
        database=database,
        notification_router=BrokenRouter(),
    )
    message = parse_alarm_entry(
        _entry(_occurrence_payload()),
        now=datetime.fromtimestamp(100, UTC),
    )

    with pytest.raises(NotificationPipelineConfigError):
        await repository.apply("10-5", message)

    assert database.session_value.committed is False
    assert not any(
        "INSERT INTO alarm_ingest_outbox" in sql
        for sql, _ in database.session_value.commands
    )


@pytest.mark.asyncio
async def test_webhook_intents_are_routed_in_same_alarm_transaction() -> None:
    database = FakeDatabase(alarm_row=_alarm_row(occurred=True))
    notification_router = FakeNotificationRouter()
    webhook_router = FakeWebhookRouter()
    repository = DatabaseAlarmRepository(
        database=database,
        notification_router=notification_router,
        webhook_router=webhook_router,
    )
    message = parse_alarm_entry(
        _entry(_occurrence_payload()),
        now=datetime.fromtimestamp(100, UTC),
    )

    await repository.apply("10-4", message)

    assert webhook_router.calls == [
        (
            database.session_value,
            message,
            _alarm_row(occurred=True),
        )
    ]
    assert database.session_value.committed is True


@pytest.mark.asyncio
async def test_skeleton_is_persisted_without_realtime_event() -> None:
    database = FakeDatabase(alarm_row=_alarm_row(occurred=False))
    repository = DatabaseAlarmRepository(database=database)
    payload = {
        "guid": "alarm-1",
        "resource_id": "point-1",
        "msg_type": 1,
        "event_recover": {
            "recover_time": 101,
            "recover_des": "恢复",
            "recover_by": "EMS",
        },
    }
    message = parse_alarm_entry(
        _entry(payload),
        now=datetime.fromtimestamp(200, UTC),
    )

    result = await repository.apply("11-0", message)

    assert result == AlarmWriteResult(events=())
    alarm_sql = next(
        sql
        for sql, _parameters in database.session_value.commands
        if "INSERT INTO alarms" in sql
    )
    assert "recovered" in alarm_sql
    assert "recover_source" in alarm_sql
    assert "alarms.recover_time < EXCLUDED.recover_time" in alarm_sql


@pytest.mark.parametrize(
    ("msg_type", "column", "action"),
    [
        (1, "recover_time", "recover"),
        (2, "ems_accept_time", "ems_accept"),
        (3, "ems_confirm_time", "ems_confirm"),
    ],
)
@pytest.mark.asyncio
async def test_lifecycle_updates_use_own_strict_clock_and_emit_update(
    msg_type: int,
    column: str,
    action: str,
) -> None:
    row = _alarm_row(occurred=True)
    row[column] = datetime.fromtimestamp(120, UTC)
    database = FakeDatabase(alarm_row=row)
    repository = DatabaseAlarmRepository(database=database)
    message = parse_alarm_entry(
        _entry(_lifecycle_payload(msg_type, 120)),
        now=datetime.fromtimestamp(200, UTC),
    )

    result = await repository.apply(f"13-{msg_type}", message)

    alarm_sql = next(
        sql
        for sql, _parameters in database.session_value.commands
        if "INSERT INTO alarms" in sql
    )
    comparator = (
        f"alarms.{column} < EXCLUDED.{column}"
        if msg_type == 1
        else f"alarms.{column} < :lifecycle_time"
    )
    assert comparator in alarm_sql
    assert f"alarms.{column} <= " not in alarm_sql
    assert len(result.events) == 1
    assert result.events[0].action == action
    event = json.loads(result.events[0].payload)
    assert event["type"] == "update"
    assert event["data"]["guid"] == "alarm-1"


@pytest.mark.asyncio
async def test_old_or_duplicate_lifecycle_is_logged_without_realtime_event() -> None:
    database = FakeDatabase(alarm_row=None)
    repository = DatabaseAlarmRepository(database=database)
    message = parse_alarm_entry(
        _entry(_lifecycle_payload(1, 101)),
        now=datetime.fromtimestamp(200, UTC),
    )

    result = await repository.apply("14-0", message)

    assert result.events == ()
    commands = database.session_value.commands
    assert any("INSERT INTO alarm_msg_log" in sql for sql, _parameters in commands)
    assert any("INSERT INTO alarm_ingest_outbox" in sql for sql, _parameters in commands)


@pytest.mark.asyncio
async def test_initialization_alarm_is_stored_without_realtime_event() -> None:
    original = _occurrence_payload(guid="history-only")
    payload = {
        **original,
        "_raw_payload": original,
        "_ingest_source": "init",
    }
    row = _alarm_row(occurred=True)
    row["guid"] = "history-only"
    database = FakeDatabase(alarm_row=row)
    router = FakeNotificationRouter()
    repository = DatabaseAlarmRepository(
        database=database,
        notification_router=router,
    )
    message = parse_alarm_entry(
        _entry(payload),
        now=datetime.fromtimestamp(200, UTC),
    )

    result = await repository.apply("14-1", message)

    assert result.events == ()
    assert router.calls == []
    raw_parameters = next(
        parameters
        for sql, parameters in database.session_value.commands
        if "INSERT INTO alarm_msg_log" in sql
    )
    assert json.loads(raw_parameters["payload"]) == original


@pytest.mark.asyncio
async def test_reconcile_recovery_records_reconcile_source() -> None:
    original = _lifecycle_payload(1, 120)
    payload = {
        **original,
        "_raw_payload": original,
        "_ingest_source": "reconcile",
    }
    row = _alarm_row(occurred=True)
    row["recovered"] = True
    row["recover_time"] = datetime.fromtimestamp(120, UTC)
    row["recover_source"] = "reconcile"
    database = FakeDatabase(alarm_row=row)
    repository = DatabaseAlarmRepository(database=database)
    message = parse_alarm_entry(
        _entry(payload),
        now=datetime.fromtimestamp(200, UTC),
    )

    result = await repository.apply("14-2", message)

    _sql, parameters = next(
        (sql, parameters)
        for sql, parameters in database.session_value.commands
        if "INSERT INTO alarms" in sql
    )
    assert parameters["recover_source"] == "reconcile"
    assert result.events[0].action == "recover"
    assert json.loads(result.events[0].payload)["data"][
        "recover_source"
    ] == "reconcile"


@pytest.mark.asyncio
async def test_platform_occurrence_persists_platform_resource_kind() -> None:
    original = _occurrence_payload(guid="platform-guid")
    original["resource_id"] = "platform:data_stall"
    payload = {
        **original,
        "_raw_payload": original,
        "_ingest_source": "platform",
        "_resource_kind": "platform",
    }
    row = _alarm_row(occurred=True)
    row["guid"] = "platform-guid"
    row["resource_id"] = "platform:data_stall"
    row["resource_kind"] = "platform"
    database = FakeDatabase(alarm_row=row)
    repository = DatabaseAlarmRepository(database=database)
    message = parse_alarm_entry(
        _entry(payload),
        now=datetime.fromtimestamp(200, UTC),
    )

    result = await repository.apply("14-3", message)

    _sql, parameters = next(
        (sql, parameters)
        for sql, parameters in database.session_value.commands
        if "INSERT INTO alarms" in sql
    )
    assert parameters["resource_kind"] == "platform"
    event = json.loads(result.events[0].payload)
    assert event["data"]["resource_kind"] == "platform"


@pytest.mark.asyncio
async def test_platform_recovery_records_platform_source() -> None:
    original = _lifecycle_payload(
        1,
        130,
        guid="platform-guid",
    )
    original["resource_id"] = "platform:data_stall"
    payload = {
        **original,
        "_raw_payload": original,
        "_ingest_source": "platform",
        "_resource_kind": "platform",
    }
    row = _alarm_row(occurred=True)
    row["guid"] = "platform-guid"
    row["resource_id"] = "platform:data_stall"
    row["resource_kind"] = "platform"
    row["recovered"] = True
    row["recover_source"] = "platform"
    database = FakeDatabase(alarm_row=row)
    repository = DatabaseAlarmRepository(database=database)
    message = parse_alarm_entry(
        _entry(payload),
        now=datetime.fromtimestamp(200, UTC),
    )

    result = await repository.apply("14-4", message)

    _sql, parameters = next(
        (sql, parameters)
        for sql, parameters in database.session_value.commands
        if "INSERT INTO alarms" in sql
    )
    assert parameters["resource_kind"] == "platform"
    assert parameters["recover_source"] == "platform"
    assert json.loads(result.events[0].payload)["data"][
        "recover_source"
    ] == "platform"


@pytest.mark.asyncio
async def test_unknown_accept_time_uses_first_write_sentinel() -> None:
    payload = _lifecycle_payload(2, None)
    payload["event_accept"].pop("accept_des")
    payload["event_accept"].pop("accept_by")
    database = FakeDatabase(alarm_row=_alarm_row(occurred=False))
    repository = DatabaseAlarmRepository(database=database)
    message = parse_alarm_entry(
        _entry(payload),
        now=datetime.fromtimestamp(200, UTC),
    )

    await repository.apply("15-0", message)

    _sql, parameters = next(
        (sql, parameters)
        for sql, parameters in database.session_value.commands
        if "INSERT INTO alarms" in sql
    )
    assert parameters["description"] == ""
    assert parameters["actor"] == ""


@pytest.mark.asyncio
async def test_existing_outbox_replays_without_duplicate_raw_log() -> None:
    saved = {
        "events": [
            {
                "action": "recover",
                "guid": "alarm-1",
                "payload": (
                    '{"ch":"alarms","type":"update",'
                    '"data":{"guid":"alarm-1","recovered":true}}'
                ),
            }
        ]
    }
    database = FakeDatabase(
        alarm_row=None,
        outbox=saved,
    )
    repository = DatabaseAlarmRepository(database=database)

    result = await repository.apply(
        "12-0",
        parse_alarm_entry(
            _entry(_occurrence_payload()),
            now=datetime.fromtimestamp(100, UTC),
        ),
    )

    assert result.events == (
        AlarmEvent(
            action="recover",
            guid="alarm-1",
            payload=saved["events"][0]["payload"],
        ),
    )
    assert not any(
        "INSERT INTO alarm_msg_log" in sql
        for sql, _parameters in database.session_value.commands
    )


@pytest.mark.asyncio
async def test_alarm_outbox_ack_uses_numeric_cursor_columns() -> None:
    database = FakeDatabase(alarm_row=None)
    repository = DatabaseAlarmRepository(database=database)

    await repository.acknowledge("10-2")

    sql, parameters = database.session_value.commands[0]
    assert "source_ms < :source_ms" in sql
    assert "source_seq <= :source_seq" in sql
    assert parameters == {"source_ms": 10, "source_seq": 2}


class FakeRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.eval_calls: list[tuple[str, int, tuple[Any, ...]]] = []
        self.xread_calls: list[tuple[dict[str, str], int, int]] = []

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
        nx: bool = False,
        ex: int | None = None,
    ) -> bool | None:
        if nx:
            assert ex is None or ex > 0
            if key in self.values:
                return False
            self.values[key] = value
            return True
        self.values[key] = value
        return True

    async def eval(
        self,
        script: str,
        numkeys: int,
        *values: Any,
    ) -> Any:
        self.eval_calls.append((script, numkeys, values))
        keys = values[:numkeys]
        arguments = values[numkeys:]
        if numkeys == 5:
            self.values[str(keys[2])] = str(arguments[0])
            return [1, 1]
        if numkeys == 4:
            self.values[str(keys[1])] = str(arguments[0])
            return 1
        if "EXPIRE" in script:
            return 1
        if "'DEL'" in script:
            self.values.pop(str(keys[0]), None)
            return 1
        return 1

    async def xread(
        self,
        streams: dict[str, str],
        *,
        count: int,
        block: int,
    ) -> list[Any]:
        self.xread_calls.append((streams, count, block))
        return []


class FakeRepository:
    def __init__(self, result: AlarmWriteResult) -> None:
        self.result = result
        self.messages: list[tuple[str, AlarmMessage]] = []
        self.acknowledged: list[str] = []
        self.cleaned: list[str] = []

    async def apply(
        self,
        source_id: str,
        message: AlarmMessage,
    ) -> AlarmWriteResult:
        self.messages.append((source_id, message))
        return self.result

    async def acknowledge(self, source_id: str) -> None:
        self.acknowledged.append(source_id)

    async def cleanup_acknowledged(self, cursor: str) -> None:
        self.cleaned.append(cursor)


@pytest.mark.asyncio
async def test_consumer_atomically_publishes_events_advances_and_acks() -> None:
    event = AlarmEvent(
        action="occur",
        guid="alarm-1",
        payload=(
            '{"ch":"alarms","type":"alarm","data":{"guid":"alarm-1","occurred":true}}'
        ),
    )
    repository = FakeRepository(AlarmWriteResult(events=(event,)))
    redis = FakeRedis()
    consumer = AlarmStreamConsumer(
        redis=redis,
        repository=repository,
    )

    handled = await consumer.process_entry(
        "20-0",
        _entry(_occurrence_payload()),
    )

    assert handled is True
    assert repository.messages[0][0] == "20-0"
    assert repository.acknowledged == ["20-0"]
    script, numkeys, values = redis.eval_calls[0]
    assert numkeys == 5
    assert values[:5] == (
        "dcm:internal:events",
        "dcm:ws:events",
        "dcm:worker:alarm-cursor",
        "dcm:ingress:alarm",
        "dcm:worker:alarm-lease",
    )
    assert "MAXLEN" in script
    assert "10000" in script
    assert "XDEL" in script
    assert event.payload in values
    assert redis.values["dcm:worker:alarm-cursor"] == "20-0"


@pytest.mark.asyncio
async def test_redis_failure_retains_outbox_for_retry() -> None:
    class FailingRedis(FakeRedis):
        async def eval(
            self,
            _script: str,
            _numkeys: int,
            *_values: Any,
        ) -> Any:
            raise ConnectionError("redis unavailable")

    repository = FakeRepository(AlarmWriteResult(events=()))
    consumer = AlarmStreamConsumer(
        redis=FailingRedis(),
        repository=repository,
    )

    with pytest.raises(ConnectionError):
        await consumer.process_entry(
            "21-0",
            _entry(_occurrence_payload()),
        )

    assert len(repository.messages) == 1
    assert repository.acknowledged == []


@pytest.mark.asyncio
async def test_bad_alarm_entry_is_bounded_dead_letter_without_payload() -> None:
    repository = FakeRepository(AlarmWriteResult(events=()))
    redis = FakeRedis()
    consumer = AlarmStreamConsumer(
        redis=redis,
        repository=repository,
    )

    handled = await consumer.process_entry(
        "22-0",
        {"kind": "alarm", "payload": "{bad-json"},
    )

    assert handled is False
    assert repository.messages == []
    script, numkeys, values = redis.eval_calls[0]
    assert numkeys == 4
    assert "MAXLEN" in script
    assert "1000" in script
    assert "{bad-json" not in values


@pytest.mark.asyncio
async def test_unhashable_alarm_field_is_dead_lettered_without_blocking() -> None:
    repository = FakeRepository(AlarmWriteResult(events=()))
    redis = FakeRedis()
    consumer = AlarmStreamConsumer(
        redis=redis,
        repository=repository,
        wall_clock=lambda: datetime.fromtimestamp(100, UTC),
    )
    payload = _occurrence_payload()
    payload["masked"] = []

    handled = await consumer.process_entry(
        "22-1",
        _entry(payload),
    )

    assert handled is False
    assert repository.messages == []
    assert redis.values["dcm:worker:alarm-cursor"] == "22-1"


@pytest.mark.asyncio
async def test_alarm_consumer_reads_one_entry_at_a_time() -> None:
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
    consumer = AlarmStreamConsumer(
        redis=redis,
        repository=FakeRepository(AlarmWriteResult(events=())),
    )

    with pytest.raises(asyncio.CancelledError):
        await consumer.run()

    assert redis.xread_calls == [({"dcm:ingress:alarm": "0-0"}, 1, 1_000)]


@pytest.mark.asyncio
async def test_alarm_startup_cleanup_removes_entries_through_cursor() -> None:
    redis = FakeRedis()
    repository = FakeRepository(AlarmWriteResult(events=()))
    consumer = AlarmStreamConsumer(
        redis=redis,
        repository=repository,
    )

    await consumer.cleanup_consumed("9-0")

    script, numkeys, values = redis.eval_calls[0]
    assert numkeys == 2
    assert values[:3] == (
        "dcm:ingress:alarm",
        "dcm:worker:alarm-lease",
        "9-0",
    )
    assert "XTRIM" in script
    assert "MINID" in script
    assert "XDEL" in script
    assert repository.cleaned == ["9-0"]


@pytest.mark.asyncio
async def test_alarm_ambiguous_redis_failure_reloads_persisted_cursor() -> None:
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
            cursor = streams["dcm:ingress:alarm"]
            self.cursors.append(cursor)
            if len(self.cursors) == 1:
                return [
                    (
                        "dcm:ingress:alarm",
                        [("24-0", _entry(_occurrence_payload()))],
                    )
                ]
            raise asyncio.CancelledError

        async def eval(
            self,
            script: str,
            numkeys: int,
            *values: Any,
        ) -> Any:
            result = await super().eval(script, numkeys, *values)
            if numkeys == 5 and not self.eval_failed:
                self.eval_failed = True
                raise ConnectionError("response lost")
            return result

    redis = AmbiguousRedis()
    repository = FakeRepository(AlarmWriteResult(events=()))
    consumer = AlarmStreamConsumer(
        redis=redis,
        repository=repository,
        sleep=(lambda _delay: asyncio.sleep(0)),
        wall_clock=lambda: datetime.fromtimestamp(100, UTC),
    )

    with pytest.raises(asyncio.CancelledError):
        await consumer.run()

    assert redis.cursors == ["0-0", "24-0"]
    assert repository.cleaned[-1] == "24-0"


@pytest.mark.asyncio
async def test_alarm_dependency_failures_back_off_to_sixty_seconds() -> None:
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

    consumer = AlarmStreamConsumer(
        redis=FailingRedis(),
        repository=FakeRepository(AlarmWriteResult(events=())),
        sleep=sleep,
    )

    with pytest.raises(asyncio.CancelledError):
        await consumer.run()

    assert delays == [1, 2, 4, 8, 16, 32, 60]


@pytest.mark.asyncio
async def test_second_alarm_consumer_fails_fast_on_lease() -> None:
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

    consumer = AlarmStreamConsumer(
        redis=HeldLeaseRedis(),
        repository=FakeRepository(AlarmWriteResult(events=())),
    )

    with pytest.raises(
        SingletonAlarmLeaseUnavailable,
        match="already held",
    ):
        await consumer.start()


@pytest.mark.asyncio
async def test_alarm_lease_loss_terminates_consumer_supervisor() -> None:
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
    consumer = AlarmStreamConsumer(
        redis=redis,
        repository=FakeRepository(AlarmWriteResult(events=())),
        lease_ttl_s=1,
        lease_renew_interval_s=0.01,
    )

    await consumer.start()
    try:
        with pytest.raises(
            SingletonAlarmLeaseUnavailable,
            match="was lost",
        ):
            await consumer.wait()
    finally:
        await consumer.stop()
