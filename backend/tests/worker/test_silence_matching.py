from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import pytest

from app.services.silences import SilenceScope, rule_scope_matches
from app.worker.alarm_consumer import (
    DatabaseAlarmRepository,
    parse_alarm_entry,
)
from tests.worker.test_alarm_consumer import (
    FakeDatabase,
    _alarm_row,
    _entry,
    _occurrence_payload,
)


def test_scope_matching_respects_exact_and_descendant_boundaries() -> None:
    point = SilenceScope(
        resource_kind="point",
        resource_id="point-1",
        device_id="device-1",
        space_ids=("room-1", "floor-1"),
    )
    assert rule_scope_matches(
        {"scope_type": "point", "scope_id": "point-1", "include_children": False},
        point,
    )
    assert rule_scope_matches(
        {"scope_type": "device", "scope_id": "device-1", "include_children": True},
        point,
    )
    assert not rule_scope_matches(
        {"scope_type": "device", "scope_id": "device-1", "include_children": False},
        point,
    )
    assert rule_scope_matches(
        {"scope_type": "space", "scope_id": "floor-1", "include_children": True},
        point,
    )
    assert not rule_scope_matches(
        {"scope_type": "space", "scope_id": "other", "include_children": True},
        point,
    )


@dataclass
class FakeMatcher:
    rule_id: int | None
    calls: list[dict[str, Any]]

    async def match(self, session: Any, **kwargs: Any) -> int | None:
        self.calls.append(kwargs)
        return self.rule_id


@pytest.mark.asyncio
async def test_occurrence_is_marked_silenced_before_atomic_outbox_commit() -> None:
    row = _alarm_row(occurred=True)
    row["silenced"] = True
    database = FakeDatabase(alarm_row=row)
    matcher = FakeMatcher(rule_id=9, calls=[])
    repository = DatabaseAlarmRepository(
        database=database,
        silence_matcher=matcher,
    )
    message = parse_alarm_entry(
        _entry(_occurrence_payload()),
        now=datetime.fromtimestamp(100, UTC),
    )

    result = await repository.apply("20-1", message)

    assert matcher.calls == [
        {
            "resource_kind": "point",
            "resource_id": "point-1",
            "level": 1,
            "occurred_at": datetime.fromtimestamp(100, UTC),
        }
    ]
    alarm_sql, parameters = next(
        (sql, parameters)
        for sql, parameters in database.session_value.commands
        if "INSERT INTO alarms" in sql
    )
    assert "silence_rule_id" in alarm_sql
    assert parameters["silenced"] is True
    assert parameters["silence_rule_id"] == 9
    assert result.events
    assert '"silenced":true' in result.events[0].payload


@pytest.mark.asyncio
async def test_non_occurrence_lifecycle_never_rechecks_silence_rules() -> None:
    database = FakeDatabase(alarm_row=None)
    matcher = FakeMatcher(rule_id=9, calls=[])
    repository = DatabaseAlarmRepository(
        database=database,
        silence_matcher=matcher,
    )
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

    await repository.apply("20-2", message)

    assert matcher.calls == []
