from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.schemas.ems_alarm import AlarmMessage
from app.services.webhooks import DatabaseWebhookRouter


NOW = datetime(2026, 7, 26, 6, 0, tzinfo=UTC)


def alarm_row(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "guid": "alarm-1",
        "resource_id": "point-1",
        "resource_kind": "point",
        "occurred": True,
        "level": 1,
        "event_type": 2,
        "content": "输出电压过高",
        "snapshot": "238.6",
        "event_time": NOW,
        "event_location": "园区 / A楼 / UPS机房",
        "event_source": "EMS",
        "masked": True,
        "silenced": True,
        "storm_merged": True,
        "dedup_count": 3,
        "dedup_parent_guid": "parent-1",
        "last_occur_at": NOW,
        "recovered": False,
        "recover_time": None,
        "recover_source": None,
        "acked": False,
        "ack_by": None,
        "ack_time": None,
        "ack_note": None,
        "manual_closed": False,
        "closed_by": None,
        "closed_time": None,
        "closed_note": None,
    }
    row.update(overrides)
    return row


def occurrence_message(
    *,
    guid: str = "alarm-1",
    ingest_source: str = "realtime",
) -> AlarmMessage:
    return AlarmMessage(
        guid=guid,
        resource_id="point-1",
        msg_type=0,
        lifecycle_time=NOW,
        event_type=2,
        level=1,
        content="输出电压过高",
        snapshot="238.6",
        event_location="园区 / A楼 / UPS机房",
        event_source="EMS",
        masked=True,
        description=None,
        actor=None,
        raw_payload={},
        ingest_source=ingest_source,
        resource_kind="point",
    )


def recovery_message() -> AlarmMessage:
    return AlarmMessage(
        guid="alarm-1",
        resource_id="point-1",
        msg_type=1,
        lifecycle_time=NOW + timedelta(minutes=2),
        event_type=None,
        level=None,
        content=None,
        snapshot=None,
        event_location=None,
        event_source=None,
        masked=False,
        description="指标恢复",
        actor="EMS",
        raw_payload={},
        resource_kind="point",
    )


class FakeResult:
    def __init__(
        self,
        rows: list[Mapping[str, Any]] | None = None,
        *,
        rowcount: int = 0,
    ) -> None:
        self.rows = list(rows or [])
        self.rowcount = rowcount

    def mappings(self) -> FakeResult:
        return self

    def all(self) -> list[Mapping[str, Any]]:
        return self.rows


@dataclass
class RoutingSession:
    endpoints: list[Mapping[str, Any]] = field(
        default_factory=lambda: [
            {
                "id": 7,
                "level_filter": [1],
                "event_filter": ["occur", "recover", "ack"],
            },
            {
                "id": 8,
                "level_filter": [2],
                "event_filter": ["occur"],
            },
        ]
    )
    calls: list[tuple[str, Any]] = field(default_factory=list)

    async def execute(
        self,
        statement: object,
        params: Any = None,
    ) -> FakeResult:
        sql = str(statement)
        self.calls.append((sql, params))
        if "FROM webhook_endpoints" in sql:
            events = set(params["events"])
            rows = [
                row
                for row in self.endpoints
                if params["level"] in row["level_filter"]
                and events.intersection(row["event_filter"])
            ]
            return FakeResult(rows)
        if "INSERT INTO webhook_deliveries" in sql:
            return FakeResult(
                rowcount=len(params) if isinstance(params, list) else 1
            )
        return FakeResult()


@pytest.mark.asyncio
async def test_occurrence_bypasses_noise_and_matrix_and_queues_canonical_body() -> (
    None
):
    session = RoutingSession()
    router = DatabaseWebhookRouter()

    count = await router.route_lifecycle(
        session,
        occurrence_message(),
        alarm_row(),
    )

    assert count == 1
    select_sql, select_params = session.calls[0]
    assert "FROM webhook_endpoints" in select_sql
    assert "notify_matrix" not in select_sql
    assert select_params == {"level": 1, "events": ["occur"]}
    insert_sql, inserted = session.calls[1]
    assert "ON CONFLICT (dedupe_key) DO NOTHING" in insert_sql
    assert len(inserted) == 1
    assert inserted[0]["dedupe_key"] == "webhook:7:alarm-1:occur"
    body = json.loads(inserted[0]["body"])
    assert body["event"] == "occur"
    assert body["ts"] == NOW.isoformat()
    assert body["alarm"] == {
        "guid": "alarm-1",
        "resource_id": "point-1",
        "resource_kind": "point",
        "occurred": True,
        "level": 1,
        "event_type": 2,
        "content": "输出电压过高",
        "snapshot": "238.6",
        "event_time": NOW.isoformat(),
        "event_location": "园区 / A楼 / UPS机房",
        "event_source": "EMS",
        "masked": True,
        "silenced": True,
        "storm_merged": True,
        "dedup_count": 3,
        "dedup_parent_guid": "parent-1",
        "recovered": False,
        "recover_time": None,
        "recover_source": None,
        "acked": False,
        "ack_by": None,
        "ack_time": None,
        "ack_note": None,
    }


@pytest.mark.asyncio
async def test_recovery_queues_after_occurrence_but_skeleton_waits() -> None:
    router = DatabaseWebhookRouter()
    skeleton_session = RoutingSession()

    count = await router.route_lifecycle(
        skeleton_session,
        recovery_message(),
        alarm_row(
            occurred=False,
            level=None,
            event_type=None,
            content=None,
            event_time=None,
            recovered=True,
            recover_time=NOW + timedelta(minutes=2),
        ),
    )

    assert count == 0
    assert skeleton_session.calls == []

    session = RoutingSession()
    recovered_row = alarm_row(
        recovered=True,
        recover_time=NOW + timedelta(minutes=2),
        recover_source="ems",
    )
    count = await router.route_lifecycle(
        session,
        recovery_message(),
        recovered_row,
    )

    assert count == 1
    assert session.calls[0][1] == {"level": 1, "events": ["recover"]}
    inserted = session.calls[1][1]
    assert inserted[0]["dedupe_key"] == "webhook:7:alarm-1:recover"
    body = json.loads(inserted[0]["body"])
    assert body["event"] == "recover"
    assert body["ts"] == (NOW + timedelta(minutes=2)).isoformat()
    assert body["alarm"]["recovered"] is True
    assert body["alarm"]["recover_source"] == "ems"


@pytest.mark.asyncio
async def test_occurrence_after_recovery_queues_both_in_lifecycle_order() -> None:
    session = RoutingSession()
    router = DatabaseWebhookRouter()
    row = alarm_row(
        recovered=True,
        recover_time=NOW - timedelta(minutes=1),
        recover_source="ems",
    )

    count = await router.route_lifecycle(
        session,
        occurrence_message(),
        row,
    )

    assert count == 2
    assert session.calls[0][1] == {
        "level": 1,
        "events": ["occur", "recover"],
    }
    inserted = session.calls[1][1]
    assert [item["event"] for item in inserted] == ["occur", "recover"]
    assert [
        json.loads(item["body"])["ts"]
        for item in inserted
    ] == [
        NOW.isoformat(),
        (NOW - timedelta(minutes=1)).isoformat(),
    ]


@pytest.mark.asyncio
async def test_ack_queues_full_alarm_snapshot_with_actor_and_note() -> None:
    session = RoutingSession()
    router = DatabaseWebhookRouter()
    row = alarm_row(
        acked=True,
        ack_by="tong",
        ack_time=NOW + timedelta(minutes=3),
        ack_note="现场已检查",
    )

    count = await router.route_ack(session, [row])

    assert count == 1
    assert session.calls[0][1] == {"level": 1, "events": ["ack"]}
    inserted = session.calls[1][1]
    body = json.loads(inserted[0]["body"])
    assert body["event"] == "ack"
    assert body["ts"] == (NOW + timedelta(minutes=3)).isoformat()
    assert body["alarm"]["acked"] is True
    assert body["alarm"]["ack_by"] == "tong"
    assert body["alarm"]["ack_note"] == "现场已检查"


@pytest.mark.asyncio
async def test_init_and_non_webhook_ems_lifecycle_never_queue() -> None:
    router = DatabaseWebhookRouter()
    session = RoutingSession()

    assert (
        await router.route_lifecycle(
            session,
            occurrence_message(ingest_source="init"),
            alarm_row(),
        )
        == 0
    )
    accepted = occurrence_message()
    object.__setattr__(accepted, "msg_type", 2)
    assert await router.route_lifecycle(session, accepted, alarm_row()) == 0
    assert session.calls == []
