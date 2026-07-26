from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from app.services.notification_config import (
    DatabaseNotificationConfigService,
    NotificationConfigConflictError,
)


NOW = datetime(2026, 7, 26, 8, 0, tzinfo=UTC)
REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
MATRIX = [
    {
        "level": level,
        "voice": level <= 2,
        "sms": level <= 3,
        "wecom": True,
        "email": level <= 4,
        "group_id": 1,
    }
    for level in range(1, 6)
]
MEMBER_ROW = {
    "group_id": 3,
    "group_name": "夜班组",
    "member_id": 7,
    "member_name": "张三",
    "phone": "13800138000",
    "email": "zhangsan@example.com",
    "wecom": "zhangsan",
    "enabled": True,
}
LOG_ROW = {
    "id": 19,
    "alarm_guid": None,
    "alarm_content": None,
    "kind": "test",
    "channel": "wecom",
    "receiver": "zhangsan",
    "status": "sent",
    "attempt": 1,
    "next_attempt_at": None,
    "sent_at": NOW,
    "error": None,
    "detail": "fake",
    "cost_ms": 1,
    "created_at": NOW,
}


class FakeResult:
    def __init__(
        self,
        rows: list[Mapping[str, Any]] | None = None,
        *,
        scalar: Any = None,
        rowcount: int = 0,
    ) -> None:
        self.rows = list(rows or [])
        self.scalar = scalar
        self.rowcount = rowcount

    def mappings(self) -> FakeResult:
        return self

    def all(self) -> list[Mapping[str, Any]]:
        return self.rows

    def one_or_none(self) -> Mapping[str, Any] | None:
        if not self.rows:
            return None
        assert len(self.rows) == 1
        return self.rows[0]

    def scalar_one(self) -> Any:
        return self.scalar


@dataclass
class FakeSession:
    results: list[FakeResult]
    calls: list[tuple[str, Any]] = field(default_factory=list)
    committed: bool = False

    async def execute(
        self,
        statement: object,
        params: Any = None,
    ) -> FakeResult:
        self.calls.append((str(statement), params))
        assert self.results
        return self.results.pop(0)

    async def commit(self) -> None:
        self.committed = True


class FakeDatabase:
    def __init__(self, *sessions: FakeSession) -> None:
        self.sessions = list(sessions)

    @asynccontextmanager
    async def session(self) -> AsyncIterator[FakeSession]:
        assert self.sessions
        yield self.sessions.pop(0)


@dataclass
class FakeExecutor:
    calls: list[tuple[int, datetime]] = field(default_factory=list)

    async def deliver_one(
        self,
        notification_id: int,
        *,
        now: datetime,
    ) -> bool:
        self.calls.append((notification_id, now))
        return True


@pytest.mark.asyncio
async def test_matrix_update_is_atomic_complete_and_audited() -> None:
    session = FakeSession(
        [
            FakeResult(MATRIX),
            FakeResult([{"id": 1}]),
            FakeResult(rowcount=5),
            FakeResult(),
        ]
    )
    service = DatabaseNotificationConfigService(
        database=FakeDatabase(session),
        wall_clock=lambda: NOW,
    )

    updated = await service.update_matrix(
        list(reversed(MATRIX)),
        username="tong",
        client_ip="192.0.2.44",
    )

    assert updated == MATRIX
    assert session.committed is True
    assert "FOR UPDATE" in session.calls[0][0]
    update_sql, update_params = session.calls[2]
    assert "UPDATE notify_matrix" in update_sql
    assert update_params == MATRIX
    audit_sql, audit_params = session.calls[3]
    assert "INSERT INTO audit_logs" in audit_sql
    assert audit_params["object_type"] == "notify_matrix"
    assert audit_params["username"] == "tong"
    assert audit_params["client_ip"] == "192.0.2.44"


@pytest.mark.asyncio
async def test_group_create_replaces_ids_with_server_generated_rows() -> None:
    session = FakeSession(
        [
            FakeResult([{"id": 3}]),
            FakeResult(rowcount=1),
            FakeResult([MEMBER_ROW]),
            FakeResult(),
        ]
    )
    service = DatabaseNotificationConfigService(
        database=FakeDatabase(session),
        wall_clock=lambda: NOW,
    )

    group = await service.create_group(
        name=" 夜班组 ",
        members=[
            {
                "name": " 张三 ",
                "phone": "13800138000",
                "email": "zhangsan@example.com",
                "wecom": "zhangsan",
                "enabled": True,
            }
        ],
        username="tong",
        client_ip="192.0.2.44",
    )

    assert group == {
        "id": 3,
        "name": "夜班组",
        "members": [
            {
                "id": 7,
                "name": "张三",
                "phone": "13800138000",
                "email": "zhangsan@example.com",
                "wecom": "zhangsan",
                "enabled": True,
            }
        ],
    }
    assert session.committed is True
    member_params = session.calls[1][1]
    assert member_params == [
        {
            "group_id": 3,
            "name": "张三",
            "phone": "13800138000",
            "email": "zhangsan@example.com",
            "wecom": "zhangsan",
            "enabled": True,
        }
    ]


@pytest.mark.asyncio
async def test_referenced_group_delete_is_rejected_without_mutation() -> None:
    session = FakeSession(
        [
            FakeResult([{"id": 3}]),
            FakeResult([MEMBER_ROW]),
            FakeResult([{"exists": 1}]),
        ]
    )
    service = DatabaseNotificationConfigService(
        database=FakeDatabase(session),
        wall_clock=lambda: NOW,
    )

    with pytest.raises(NotificationConfigConflictError):
        await service.delete_group(
            3,
            username="tong",
            client_ip="192.0.2.44",
        )

    assert session.committed is False
    assert all("DELETE FROM notify_groups" not in sql for sql, _ in session.calls)


@pytest.mark.asyncio
async def test_logs_escape_query_and_never_select_message_text() -> None:
    session = FakeSession(
        [
            FakeResult(scalar=1),
            FakeResult([LOG_ROW]),
        ]
    )
    service = DatabaseNotificationConfigService(
        database=FakeDatabase(session),
    )

    result = await service.logs(
        channel="wecom",
        status="sent",
        kind="test",
        q=r"zhang%_\\",
        page=2,
        page_size=10,
    )

    assert result["items"] == [LOG_ROW]
    assert "notification.text" not in session.calls[1][0]
    assert "alarm.content AS alarm_content" in session.calls[1][0]
    assert session.calls[0][1]["query"] == r"%zhang\%\_\\\\%"
    assert session.calls[1][1]["offset"] == 10


@pytest.mark.asyncio
async def test_channel_test_queues_audit_and_delivers_exact_member() -> None:
    first = FakeSession(
        [
            FakeResult(
                [
                    {
                        "id": 7,
                        "name": "张三",
                        "phone": "13800138000",
                        "email": "zhangsan@example.com",
                        "wecom": "zhangsan",
                        "enabled": True,
                    }
                ]
            ),
            FakeResult([{"id": 19}]),
            FakeResult(),
        ]
    )
    second = FakeSession([FakeResult([LOG_ROW])])
    executor = FakeExecutor()
    service = DatabaseNotificationConfigService(
        database=FakeDatabase(first, second),
        delivery_executor=executor,
        wall_clock=lambda: NOW,
    )

    result = await service.test(
        channel="wecom",
        member_id=7,
        text=" 动环通知渠道测试 ",
        username="tong",
        client_ip="192.0.2.44",
    )

    assert result == LOG_ROW
    assert executor.calls == [(19, NOW)]
    insert_sql, insert_params = first.calls[1]
    assert "INSERT INTO notifications" in insert_sql
    assert insert_params["receiver"] == "zhangsan"
    assert insert_params["text"] == "动环通知渠道测试"
    audit_params = first.calls[2][1]
    assert "动环通知渠道测试" not in str(audit_params)
    assert "zhangsan" not in str(audit_params)
    assert first.committed is True


@pytest.mark.asyncio
async def test_template_preview_reuses_pure_text_delivery_renderer() -> None:
    service = DatabaseNotificationConfigService(
        database=FakeDatabase(),
    )

    preview = await service.template_preview(level=2)

    assert preview["level"] == 2
    assert "2级告警" in preview["alarm"]
    assert "未确认重复提醒" in preview["remind"]
    assert "告警已恢复" in preview["recover"]
    assert "风暴汇总" in preview["storm_summary"]
    assert all(
        "http://" not in value
        and "https://" not in value
        and "www." not in value
        for key, value in preview.items()
        if key != "level"
    )


def test_initial_schema_and_upgrade_migration_share_named_boundaries() -> None:
    schema = (REPOSITORY_ROOT / "schema.sql").read_text(
        encoding="utf-8"
    )
    migration = (
        REPOSITORY_ROOT
        / "deploy/migrations/010_notification_config.sql"
    ).read_text(encoding="utf-8")
    names = (
        "ck_notify_groups_name",
        "ck_notify_members_name",
        "ck_notify_members_phone",
        "ck_notify_members_email",
        "ck_notify_members_wecom",
        "ck_notify_members_contact",
        "ux_notify_members_group_name",
        "idx_notif_filter",
    )

    for name in names:
        assert name in schema
        assert name in migration
    assert "ON notify_members(group_id, lower(name))" in schema
    assert "ON notify_members(group_id, lower(name))" in migration
    assert "IF NOT EXISTS" in migration
    assert "VALIDATE CONSTRAINT" in migration
