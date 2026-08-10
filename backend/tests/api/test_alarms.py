from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.alarms import (
    ActiveAlarmQuery,
    AlarmDataError,
    AlarmDetailRecords,
    AlarmHistoryQuery,
    AlarmNotFoundError,
    AlarmQueryService,
    DatabaseAlarmRepository,
    InvalidAlarmQueryError,
)
from app.api.application import create_app
from app.api.auth import AuthenticatedPrincipal, JwtCodec
from app.core.config import Settings


NOW = datetime(2026, 7, 26, 2, 0, tzinfo=UTC)
REPOSITORY_ROOT = Path(__file__).resolve().parents[3]


def settings() -> Settings:
    return Settings(
        database_url=("postgresql+asyncpg://tester:testpass@database:5432/testdb"),
        redis_url="redis://cache:6379/3",
        secret_key="test-fernet-key",
        jwt_secret="test-jwt-secret-with-enough-entropy",
        mock_ad=True,
        mock_ad_users="viewer1:viewer:viewpass",
        _env_file=None,
    )


def alarm_row(
    guid: str = "alarm-1",
    *,
    event_time: datetime = NOW - timedelta(minutes=10),
    recovered: bool = False,
    acked: bool = False,
    manual_closed: bool = False,
) -> dict[str, Any]:
    return {
        "guid": guid,
        "resource_id": "point-1",
        "resource_kind": "point",
        "occurred": True,
        "level": 1,
        "event_type": 2,
        "content": "回风温度过高",
        "snapshot": "28.6",
        "event_time": event_time,
        "event_location": "园区/1号楼/机房301",
        "event_source": "1#精密空调/回风温度",
        "masked": False,
        "silenced": False,
        "storm_merged": False,
        "dedup_count": 1,
        "dedup_parent_guid": None,
        "last_occur_at": event_time,
        "recovered": recovered,
        "recover_time": (event_time + timedelta(minutes=8) if recovered else None),
        "recover_source": "ems" if recovered else None,
        "acked": acked,
        "ack_by": "operator" if acked else None,
        "ack_time": (event_time + timedelta(minutes=4) if acked else None),
        "ack_note": "已检查" if acked else None,
        "manual_closed": manual_closed,
        "closed_by": "operator" if manual_closed else None,
        "closed_time": (event_time + timedelta(minutes=9) if manual_closed else None),
        "closed_note": "现场确认无恢复报文" if manual_closed else None,
        "remind_count": 0,
        "ems_accept_time": None,
        "ems_confirm_time": None,
    }


@dataclass
class FakeAlarmRepository:
    total: int = 0
    rows: tuple[dict[str, Any], ...] = ()
    detail_records: AlarmDetailRecords | None = None
    list_queries: list[object] = field(default_factory=list)
    detail_guids: list[str] = field(default_factory=list)

    async def list_alarms(
        self,
        query: ActiveAlarmQuery | AlarmHistoryQuery,
    ) -> tuple[int, tuple[dict[str, Any], ...]]:
        self.list_queries.append(query)
        return self.total, self.rows

    async def get_alarm_detail(
        self,
        guid: str,
    ) -> AlarmDetailRecords | None:
        self.detail_guids.append(guid)
        return self.detail_records


@pytest.mark.asyncio
async def test_active_alarm_service_normalizes_filters_and_serializes_page() -> None:
    repository = FakeAlarmRepository(
        total=1,
        rows=(alarm_row(),),
    )
    service = AlarmQueryService(repository=repository)

    result = await service.active(
        levels=[3, 1, 3],
        acked=False,
        q="  温度%_  ",
        page=2,
        page_size=10,
        sort="time",
        order="asc",
    )

    query = repository.list_queries[0]
    assert query == ActiveAlarmQuery(
        levels=(1, 3),
        acked=False,
        q="温度%_",
        page=2,
        page_size=10,
        sort="time",
        order="asc",
    )
    assert result == {
        "total": 1,
        "page": 2,
        "page_size": 10,
        "items": [
            {
                **alarm_row(),
                "event_time": (NOW - timedelta(minutes=10)).isoformat(),
                "last_occur_at": (NOW - timedelta(minutes=10)).isoformat(),
            }
        ],
    }


@pytest.mark.asyncio
async def test_history_alarm_service_uses_utc_half_open_window_and_all_filters() -> (
    None
):
    repository = FakeAlarmRepository()
    service = AlarmQueryService(repository=repository)
    begin = datetime(2026, 7, 25, 8, 0, tzinfo=UTC)
    end = datetime(2026, 7, 26, 8, 0, tzinfo=UTC)

    await service.history(
        begin=begin,
        end=end,
        levels=[5, 1],
        types=[35, 0, 6],
        recovered=True,
        acked=False,
        include_silenced=False,
        q="  故障  ",
        page=1,
        page_size=20,
        sort="level",
        order="desc",
    )

    assert repository.list_queries == [
        AlarmHistoryQuery(
            begin=begin,
            end=end,
            levels=(1, 5),
            types=(0, 6, 35),
            recovered=True,
            acked=False,
            include_silenced=False,
            q="故障",
            page=1,
            page_size=20,
            sort="level",
            order="desc",
        )
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"levels": [0]}, "levels"),
        ({"page": 0}, "page"),
        ({"page_size": 201}, "page_size"),
        ({"q": "x" * 257}, "query"),
        ({"sort": "source"}, "sort"),
        ({"order": "sideways"}, "order"),
    ],
)
async def test_alarm_service_rejects_unbounded_or_invalid_filters(
    kwargs: dict[str, Any],
    message: str,
) -> None:
    service = AlarmQueryService(repository=FakeAlarmRepository())

    with pytest.raises(InvalidAlarmQueryError, match=message):
        await service.active(**kwargs)


@pytest.mark.asyncio
async def test_history_service_requires_aware_increasing_window() -> None:
    service = AlarmQueryService(repository=FakeAlarmRepository())

    with pytest.raises(InvalidAlarmQueryError, match="time window"):
        await service.history(
            begin=datetime(2026, 7, 25, 8, 0),
            end=datetime(2026, 7, 26, 8, 0, tzinfo=UTC),
        )
    with pytest.raises(InvalidAlarmQueryError, match="time window"):
        await service.history(
            begin=NOW,
            end=NOW,
        )
    with pytest.raises(InvalidAlarmQueryError, match="types"):
        await service.history(
            begin=NOW - timedelta(hours=1),
            end=NOW,
            types=[32_768],
        )


@pytest.mark.asyncio
async def test_alarm_service_fails_closed_on_skeleton_or_corrupt_state() -> None:
    skeleton = alarm_row()
    skeleton["occurred"] = False
    service = AlarmQueryService(
        repository=FakeAlarmRepository(total=1, rows=(skeleton,))
    )

    with pytest.raises(AlarmDataError):
        await service.active()

    corrupt = alarm_row(recovered=True)
    corrupt["recover_time"] = None
    service = AlarmQueryService(
        repository=FakeAlarmRepository(total=1, rows=(corrupt,))
    )
    with pytest.raises(AlarmDataError):
        await service.active()

    corrupt = alarm_row()
    corrupt["last_occur_at"] = datetime(2026, 7, 26, 1, 50)
    service = AlarmQueryService(
        repository=FakeAlarmRepository(total=1, rows=(corrupt,))
    )
    with pytest.raises(AlarmDataError):
        await service.active()

    corrupt = alarm_row()
    corrupt["ack_time"] = NOW
    service = AlarmQueryService(
        repository=FakeAlarmRepository(total=1, rows=(corrupt,))
    )
    with pytest.raises(AlarmDataError):
        await service.active()

    corrupt = alarm_row()
    corrupt["content"] = "x" * 4_097
    service = AlarmQueryService(
        repository=FakeAlarmRepository(total=1, rows=(corrupt,))
    )
    with pytest.raises(AlarmDataError):
        await service.active()

    corrupt = alarm_row(acked=True)
    corrupt["ack_by"] = ""
    service = AlarmQueryService(
        repository=FakeAlarmRepository(total=1, rows=(corrupt,))
    )
    with pytest.raises(AlarmDataError):
        await service.active()


@pytest.mark.asyncio
async def test_alarm_detail_aggregates_messages_notifications_audits_and_dedup() -> (
    None
):
    event_time = NOW - timedelta(minutes=10)
    row = alarm_row(
        event_time=event_time,
        recovered=True,
        acked=True,
        manual_closed=True,
    )
    row["ems_accept_time"] = event_time + timedelta(minutes=2)
    records = AlarmDetailRecords(
        alarm=row,
        messages=(
            {
                "received_at": event_time + timedelta(seconds=1),
                "msg_type": 0,
                "payload": {
                    "event_alarm": {
                        "event_time": int(event_time.timestamp()),
                        "content": "回风温度过高",
                    }
                },
            },
            {
                "received_at": event_time + timedelta(minutes=2),
                "msg_type": 2,
                "payload": {
                    "event_accept": {
                        "accept_time": int(
                            (event_time + timedelta(minutes=2)).timestamp()
                        ),
                        "accept_by": "ems-user",
                        "accept_des": "EMS 已受理",
                    }
                },
            },
            {
                "received_at": event_time + timedelta(minutes=8),
                "msg_type": 1,
                "payload": {
                    "event_recover": {
                        "recover_time": int(
                            (event_time + timedelta(minutes=8)).timestamp()
                        ),
                        "recover_des": "温度恢复",
                    }
                },
            },
        ),
        notifications=(
            {
                "kind": "alarm",
                "channel": "wecom",
                "receiver": "secret-receiver",
                "status": "sent",
                "sent_at": event_time + timedelta(minutes=1),
                "created_at": event_time + timedelta(seconds=30),
                "error": "secret-provider-error",
            },
            {
                "kind": "remind",
                "channel": "sms",
                "receiver": "13800000000",
                "status": "sent",
                "sent_at": event_time + timedelta(minutes=3),
                "created_at": event_time + timedelta(minutes=3),
                "error": None,
            },
        ),
        audits=(
            {
                "created_at": event_time + timedelta(minutes=4),
                "username": "operator",
                "action": "ack",
                "after": {"note": "已检查"},
            },
            {
                "created_at": event_time + timedelta(minutes=9),
                "username": "operator",
                "action": "close",
                "after": {"note": "现场关闭"},
            },
        ),
        deduplicates=(
            {
                "guid": "alarm-child",
                "event_time": event_time + timedelta(minutes=5),
                "content": "回风温度再次越限",
            },
        ),
    )
    repository = FakeAlarmRepository(detail_records=records)
    service = AlarmQueryService(repository=repository)

    result = await service.detail(" alarm-1 ")

    assert result["guid"] == "alarm-1"
    assert [item["kind"] for item in result["timeline"]] == [
        "occur",
        "notify",
        "ems_accept",
        "remind",
        "ack",
        "dedup",
        "recover",
        "close",
    ]
    encoded = str(result)
    assert "secret-receiver" not in encoded
    assert "13800000000" not in encoded
    assert "secret-provider-error" not in encoded
    assert repository.detail_guids == ["alarm-1"]


@pytest.mark.asyncio
async def test_alarm_detail_reconstructs_lifecycle_after_raw_log_retention() -> None:
    event_time = NOW - timedelta(days=100)
    row = alarm_row(
        event_time=event_time,
        recovered=True,
        acked=True,
    )
    row["ems_confirm_time"] = event_time + timedelta(minutes=2)
    service = AlarmQueryService(
        repository=FakeAlarmRepository(
            detail_records=AlarmDetailRecords(
                alarm=row,
                messages=(),
                notifications=(),
                audits=(),
                deduplicates=(),
            )
        )
    )

    result = await service.detail("alarm-1")

    assert [item["kind"] for item in result["timeline"]] == [
        "occur",
        "ems_confirm",
        "ack",
        "recover",
    ]


@pytest.mark.asyncio
async def test_alarm_detail_hides_skeleton_and_missing_alarm() -> None:
    service = AlarmQueryService(repository=FakeAlarmRepository())
    with pytest.raises(AlarmNotFoundError):
        await service.detail("missing")

    skeleton = alarm_row()
    skeleton["occurred"] = False
    service = AlarmQueryService(
        repository=FakeAlarmRepository(
            detail_records=AlarmDetailRecords(
                alarm=skeleton,
                messages=(),
                notifications=(),
                audits=(),
                deduplicates=(),
            )
        )
    )
    with pytest.raises(AlarmDataError):
        await service.detail("alarm-1")


class FakeMappings:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    def all(self) -> list[dict[str, Any]]:
        return self.rows

    def one_or_none(self) -> dict[str, Any] | None:
        assert len(self.rows) <= 1
        return None if not self.rows else self.rows[0]


class FakeResult:
    def __init__(
        self,
        *,
        rows: list[dict[str, Any]] | None = None,
        scalar: int | None = None,
    ) -> None:
        self.rows = rows or []
        self.scalar = scalar

    def mappings(self) -> FakeMappings:
        return FakeMappings(self.rows)

    def scalar_one(self) -> int:
        assert self.scalar is not None
        return self.scalar


class FakeDatabaseSession:
    def __init__(self, results: list[FakeResult]) -> None:
        self.results = list(results)
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def execute(
        self,
        statement: object,
        params: dict[str, Any] | None = None,
    ) -> FakeResult:
        self.calls.append((str(statement), params or {}))
        return self.results.pop(0)


class FakeSessionContext:
    def __init__(self, session: FakeDatabaseSession) -> None:
        self.session = session

    async def __aenter__(self) -> FakeDatabaseSession:
        return self.session

    async def __aexit__(self, *args: object) -> None:
        return None


class FakeDatabase:
    def __init__(self, session: FakeDatabaseSession) -> None:
        self.session_value = session

    def session(self) -> FakeSessionContext:
        return FakeSessionContext(self.session_value)


@pytest.mark.asyncio
async def test_database_active_query_is_grouped_bounded_and_safely_escaped() -> None:
    session = FakeDatabaseSession(
        [
            FakeResult(scalar=1),
            FakeResult(rows=[alarm_row()]),
        ]
    )
    repository = DatabaseAlarmRepository(FakeDatabase(session))
    query = ActiveAlarmQuery(
        levels=(1, 3),
        acked=False,
        q=r"temp%_\\",
        page=3,
        page_size=10,
        sort="time",
        order="asc",
    )

    total, rows = await repository.list_alarms(query)

    assert total == 1
    assert rows[0]["guid"] == "alarm-1"
    count_sql, count_params = session.calls[0]
    list_sql, list_params = session.calls[1]
    for sql in (count_sql, list_sql):
        assert "a.occurred" in sql
        assert "NOT member.recovered" in sql
        assert "NOT member.manual_closed" in sql
        assert "PARTITION BY COALESCE(member.dedup_parent_guid, member.guid)" in sql
        assert "a.group_rank = 1" in sql
        assert "a.level = ANY(CAST(:levels AS smallint[]))" in sql
        assert "a.acked = :acked" in sql
        assert "ILIKE :query ESCAPE" in sql
    assert "root.dedup_count" in list_sql
    assert "root.last_occur_at" in list_sql
    assert "ORDER BY COALESCE(a.last_occur_at, a.event_time) ASC NULLS LAST" in (
        list_sql
    )
    assert "LIMIT :limit OFFSET :offset" in list_sql
    assert count_params["query"] == r"%temp\%\_\\\\%"
    assert count_params["levels"] == [1, 3]
    assert list_params["limit"] == 10
    assert list_params["offset"] == 20


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("query", "expected_types"),
    [
        ("过高", [2]),
        ("报警", [2, 4]),
        ("停止采集", [30]),
    ],
)
async def test_database_alarm_search_matches_localized_event_type_names(
    query: str,
    expected_types: list[int],
) -> None:
    session = FakeDatabaseSession([FakeResult(scalar=0), FakeResult(rows=[])])
    repository = DatabaseAlarmRepository(FakeDatabase(session))

    await repository.list_alarms(
        ActiveAlarmQuery(q=query, page_size=10),
    )

    sql, params = session.calls[1]
    assert "a.event_type = ANY(CAST(:query_types AS smallint[]))" in sql
    assert params["query_types"] == expected_types
    assert params["query"] == f"%{query}%"


@pytest.mark.asyncio
async def test_database_history_query_applies_every_filter_and_half_open_window() -> (
    None
):
    session = FakeDatabaseSession([FakeResult(scalar=0), FakeResult(rows=[])])
    repository = DatabaseAlarmRepository(FakeDatabase(session))
    begin = NOW - timedelta(days=1)
    query = AlarmHistoryQuery(
        begin=begin,
        end=NOW,
        levels=(1, 5),
        types=(0, 6, 35),
        recovered=True,
        acked=False,
        include_silenced=False,
        q=None,
        page=1,
        page_size=20,
        sort="level",
        order="desc",
    )

    await repository.list_alarms(query)

    sql, params = session.calls[1]
    assert "a.event_time >= :begin" in sql
    assert "a.event_time < :end" in sql
    assert "a.event_type = ANY(CAST(:types AS smallint[]))" in sql
    assert "a.recovered = :recovered" in sql
    assert "a.acked = :acked" in sql
    assert "NOT a.silenced" in sql
    assert "a.dedup_parent_guid IS NULL" in sql
    assert "ORDER BY a.level DESC NULLS LAST" in sql
    assert params["begin"] == begin
    assert params["end"] == NOW
    assert params["types"] == [0, 6, 35]


@pytest.mark.asyncio
async def test_database_detail_reads_all_timeline_sources_without_raw_payload_output() -> (
    None
):
    session = FakeDatabaseSession(
        [
            FakeResult(rows=[alarm_row()]),
            FakeResult(rows=[{"msg_type": 0}]),
            FakeResult(rows=[{"kind": "alarm"}]),
            FakeResult(rows=[{"action": "ack"}]),
            FakeResult(rows=[{"guid": "child"}]),
        ]
    )
    repository = DatabaseAlarmRepository(FakeDatabase(session))

    records = await repository.get_alarm_detail("alarm-1")

    assert records is not None
    assert records.alarm["guid"] == "alarm-1"
    assert records.messages == ({"msg_type": 0},)
    assert records.notifications == ({"kind": "alarm"},)
    assert records.audits == ({"action": "ack"},)
    assert records.deduplicates == ({"guid": "child"},)
    assert len(session.calls) == 5
    alarm_sql, alarm_params = session.calls[0]
    message_sql, _ = session.calls[1]
    notification_sql, _ = session.calls[2]
    audit_sql, _ = session.calls[3]
    dedup_sql, _ = session.calls[4]
    assert "FROM alarms AS a" in alarm_sql
    assert "a.occurred" in alarm_sql
    assert alarm_params == {"guid": "alarm-1"}
    assert "FROM alarm_msg_log" in message_sql
    assert "FROM notifications" in notification_sql
    assert "FROM audit_logs" in audit_sql
    assert "action IN ('ack', 'close')" in audit_sql
    assert "dedup_parent_guid = :guid" in dedup_sql


def test_alarm_detail_lookup_indexes_cover_fresh_and_existing_databases() -> None:
    schema = (REPOSITORY_ROOT / "schema.sql").read_text(encoding="utf-8")
    migration = (
        REPOSITORY_ROOT / "deploy/migrations/004_alarm_detail_indexes.sql"
    ).read_text(encoding="utf-8")

    for index_name in (
        "idx_alarms_dedup_parent",
        "idx_audit_object",
    ):
        assert index_name in schema
        assert index_name in migration
    assert "dedup_parent_guid" in migration
    assert "object_type, object_id" in migration


@dataclass
class FakeAlarmService:
    payload: dict[str, Any] = field(
        default_factory=lambda: {
            "total": 0,
            "page": 1,
            "page_size": 20,
            "items": [],
        }
    )
    detail_payload: dict[str, Any] = field(
        default_factory=lambda: {
            **alarm_row(),
            "timeline": [],
        }
    )
    error: Exception | None = None
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    async def active(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("active", kwargs))
        if self.error is not None:
            raise self.error
        return self.payload

    async def history(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("history", kwargs))
        if self.error is not None:
            raise self.error
        return self.payload

    async def detail(self, guid: str) -> dict[str, Any]:
        self.calls.append(("detail", {"guid": guid}))
        if self.error is not None:
            raise self.error
        return self.detail_payload


def bearer(codec: JwtCodec) -> dict[str, str]:
    token = codec.issue(
        AuthenticatedPrincipal(
            username="viewer1",
            display_name="Viewer 1",
            role="viewer",
        )
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_alarm_routes_require_jwt_accept_csv_filters_and_allow_viewer() -> None:
    codec = JwtCodec(
        secret="test-jwt-secret-with-enough-entropy",
        expire_hours=8,
        wall_clock=lambda: NOW,
    )
    service = FakeAlarmService()
    app = create_app(
        settings=settings(),
        token_codec=codec,
        alarm_service=service,
    )
    headers = bearer(codec)
    begin = NOW - timedelta(days=1)

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            unauthorized = await client.get("/api/v1/alarms/active")
            active = await client.get(
                "/api/v1/alarms/active",
                params={
                    "levels": "3,1,3",
                    "acked": "false",
                    "q": "温度",
                    "page": 2,
                    "page_size": 10,
                    "sort": "status",
                    "order": "desc",
                },
                headers=headers,
            )
            history = await client.get(
                "/api/v1/alarms",
                params={
                    "begin": begin.isoformat(),
                    "end": NOW.isoformat(),
                    "levels": "1,5",
                    "types": "0,6,35",
                    "recovered": "true",
                    "acked": "false",
                    "include_silenced": "false",
                    "sort": "level",
                    "order": "asc",
                },
                headers=headers,
            )
            detail = await client.get(
                "/api/v1/alarms/alarm-1",
                headers=headers,
            )
            invalid = await client.get(
                "/api/v1/alarms/active",
                params={"levels": "1,6"},
                headers=headers,
            )

    assert unauthorized.status_code == 401
    assert active.status_code == 200
    assert history.status_code == 200
    assert detail.status_code == 200
    assert invalid.status_code == 422
    assert service.calls[0] == (
        "active",
        {
            "levels": (1, 3),
            "acked": False,
            "q": "温度",
            "page": 2,
            "page_size": 10,
            "sort": "status",
            "order": "desc",
        },
    )
    assert service.calls[1] == (
        "history",
        {
            "begin": begin,
            "end": NOW,
            "levels": (1, 5),
            "types": (0, 6, 35),
            "recovered": True,
            "acked": False,
            "include_silenced": False,
            "q": None,
            "page": 1,
            "page_size": 20,
            "sort": "level",
            "order": "asc",
            "cursor": None,
        },
    )
    assert service.calls[2] == ("detail", {"guid": "alarm-1"})


@pytest.mark.asyncio
async def test_alarm_routes_map_domain_errors_without_leaking_dependencies() -> None:
    codec = JwtCodec(
        secret="test-jwt-secret-with-enough-entropy",
        expire_hours=8,
        wall_clock=lambda: NOW,
    )
    service = FakeAlarmService()
    app = create_app(
        settings=settings(),
        token_codec=codec,
        alarm_service=service,
    )
    headers = bearer(codec)

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            service.error = AlarmNotFoundError()
            missing = await client.get(
                "/api/v1/alarms/missing",
                headers=headers,
            )
            service.error = InvalidAlarmQueryError("secret invalid")
            invalid = await client.get(
                "/api/v1/alarms/active",
                headers=headers,
            )
            service.error = RuntimeError("database password")
            unavailable = await client.get(
                "/api/v1/alarms/active",
                headers=headers,
            )

    assert missing.status_code == 404
    assert missing.json() == {"detail": "alarm not found"}
    assert invalid.status_code == 422
    assert invalid.json() == {"detail": "invalid alarm query"}
    assert unavailable.status_code == 503
    assert unavailable.json() == {"detail": "alarm query unavailable"}
    assert "secret" not in invalid.text
    assert "password" not in unavailable.text
