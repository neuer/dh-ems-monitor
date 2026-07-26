from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.alarms import (
    AlarmDataError,
    AlarmMutation,
    AlarmNotFoundError,
    AlarmQueryService,
    AlarmStateConflictError,
    DatabaseAlarmRepository,
    InvalidAlarmOperationError,
    RedisAlarmEventPublisher,
)
from app.api.application import create_app
from app.api.auth import AuthenticatedPrincipal, JwtCodec
from app.core.config import Settings


NOW = datetime(2026, 7, 26, 3, 0, tzinfo=UTC)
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


@dataclass
class FakeOperationRepository:
    ack_result: tuple[AlarmMutation, ...] = ()
    close_result: AlarmMutation | None = None
    error: Exception | None = None
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    async def list_alarms(self, _query: object) -> tuple[int, tuple[dict, ...]]:
        return 0, ()

    async def get_alarm_detail(self, _guid: str) -> None:
        return None

    async def acknowledge(
        self,
        guids: tuple[str, ...],
        *,
        username: str,
        note: str | None,
        client_ip: str,
        occurred_at: datetime,
    ) -> tuple[AlarmMutation, ...]:
        self.calls.append(
            (
                "ack",
                {
                    "guids": guids,
                    "username": username,
                    "note": note,
                    "client_ip": client_ip,
                    "occurred_at": occurred_at,
                },
            )
        )
        if self.error is not None:
            raise self.error
        return self.ack_result

    async def close(
        self,
        guid: str,
        *,
        username: str,
        note: str,
        client_ip: str,
        occurred_at: datetime,
    ) -> AlarmMutation:
        self.calls.append(
            (
                "close",
                {
                    "guid": guid,
                    "username": username,
                    "note": note,
                    "client_ip": client_ip,
                    "occurred_at": occurred_at,
                },
            )
        )
        if self.error is not None:
            raise self.error
        assert self.close_result is not None
        return self.close_result


@dataclass
class FakePublisher:
    error: Exception | None = None
    mutations: list[AlarmMutation] = field(default_factory=list)

    async def publish(self, mutation: AlarmMutation) -> None:
        self.mutations.append(mutation)
        if self.error is not None:
            raise self.error


@pytest.mark.asyncio
async def test_ack_normalizes_batch_is_idempotent_and_publishes_changes() -> None:
    mutation = AlarmMutation(
        action="ack",
        guid="alarm-1",
        data={
            "guid": "alarm-1",
            "acked": True,
            "ack_by": "tong",
            "ack_time": NOW.isoformat(),
            "ack_note": "已检查",
        },
    )
    repository = FakeOperationRepository(ack_result=(mutation,))
    publisher = FakePublisher()
    service = AlarmQueryService(
        repository=repository,
        publisher=publisher,
        wall_clock=lambda: NOW,
    )

    result = await service.acknowledge(
        [" alarm-2 ", "alarm-1", "alarm-2"],
        username=" tong ",
        note=" 已检查 ",
        client_ip="192.0.2.10",
    )

    assert result == {"ok": True, "count": 1}
    assert repository.calls == [
        (
            "ack",
            {
                "guids": ("alarm-2", "alarm-1"),
                "username": "tong",
                "note": "已检查",
                "client_ip": "192.0.2.10",
                "occurred_at": NOW,
            },
        )
    ]
    assert publisher.mutations == [mutation]


@pytest.mark.asyncio
async def test_close_requires_note_and_publishes_local_close() -> None:
    mutation = AlarmMutation(
        action="close",
        guid="alarm-1",
        data={
            "guid": "alarm-1",
            "manual_closed": True,
            "closed_by": "tong",
            "closed_time": NOW.isoformat(),
            "closed_note": "长期无恢复报文",
        },
    )
    repository = FakeOperationRepository(close_result=mutation)
    publisher = FakePublisher()
    service = AlarmQueryService(
        repository=repository,
        publisher=publisher,
        wall_clock=lambda: NOW,
    )

    result = await service.close(
        " alarm-1 ",
        username="tong",
        note="  长期无恢复报文  ",
        client_ip="192.0.2.10",
    )

    assert result == {"ok": True}
    assert repository.calls[0][1] == {
        "guid": "alarm-1",
        "username": "tong",
        "note": "长期无恢复报文",
        "client_ip": "192.0.2.10",
        "occurred_at": NOW,
    }
    assert publisher.mutations == [mutation]


@pytest.mark.asyncio
async def test_alarm_operations_reject_unbounded_or_invalid_input() -> None:
    service = AlarmQueryService(repository=FakeOperationRepository())

    for guids in ([], ["a"] * 101, [" \n "]):
        with pytest.raises(InvalidAlarmOperationError):
            await service.acknowledge(
                guids,
                username="tong",
                note=None,
                client_ip="192.0.2.10",
            )
    with pytest.raises(InvalidAlarmOperationError):
        await service.acknowledge(
            ["alarm-1"],
            username="tong",
            note="x" * 4_097,
            client_ip="192.0.2.10",
        )
    for note in (" ", "一", "x" * 4_097):
        with pytest.raises(InvalidAlarmOperationError):
            await service.close(
                "alarm-1",
                username="tong",
                note=note,
                client_ip="192.0.2.10",
            )


@pytest.mark.asyncio
async def test_committed_alarm_operation_survives_pubsub_outage() -> None:
    mutations = tuple(
        AlarmMutation(
            action="ack",
            guid=f"alarm-{index}",
            data={
                "guid": f"alarm-{index}",
                "acked": True,
                "ack_by": "tong",
                "ack_time": NOW.isoformat(),
                "ack_note": None,
            },
        )
        for index in (1, 2)
    )
    repository = FakeOperationRepository(ack_result=mutations)
    publisher = FakePublisher(error=RuntimeError("redis password"))
    service = AlarmQueryService(
        repository=repository,
        publisher=publisher,
        wall_clock=lambda: NOW,
    )

    result = await service.acknowledge(
        ["alarm-1", "alarm-2"],
        username="tong",
        note=None,
        client_ip="192.0.2.10",
    )

    assert result == {"ok": True, "count": 2}
    assert publisher.mutations == [mutations[0]]


class FakeMappings:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    def all(self) -> list[dict[str, Any]]:
        return self.rows


class FakeResult:
    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self.rows = rows or []

    def mappings(self) -> FakeMappings:
        return FakeMappings(self.rows)


class FakeDatabaseSession:
    def __init__(self, results: list[FakeResult]) -> None:
        self.results = list(results)
        self.calls: list[tuple[str, object]] = []
        self.commits = 0

    async def execute(
        self,
        statement: object,
        params: object = None,
    ) -> FakeResult:
        self.calls.append((str(statement), params))
        return self.results.pop(0)

    async def commit(self) -> None:
        self.commits += 1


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


@dataclass
class FakeAckWebhookRouter:
    calls: list[
        tuple[FakeDatabaseSession, list[dict[str, Any]]]
    ] = field(default_factory=list)

    async def route_ack(
        self,
        session: FakeDatabaseSession,
        rows: list[dict[str, Any]],
    ) -> int:
        self.calls.append((session, rows))
        return len(rows)


def selected_alarm(
    guid: str,
    *,
    acked: bool = False,
    recovered: bool = False,
    manual_closed: bool = False,
) -> dict[str, Any]:
    return {
        "guid": guid,
        "acked": acked,
        "ack_by": "prior" if acked else None,
        "ack_time": NOW if acked else None,
        "ack_note": "prior note" if acked else None,
        "recovered": recovered,
        "manual_closed": manual_closed,
        "closed_by": "prior" if manual_closed else None,
        "closed_time": NOW if manual_closed else None,
        "closed_note": "prior close" if manual_closed else None,
    }


@pytest.mark.asyncio
async def test_database_ack_locks_batch_updates_only_new_and_audits_each_change() -> None:
    session = FakeDatabaseSession(
        [
            FakeResult(
                [
                    selected_alarm("alarm-1"),
                    selected_alarm("alarm-2", acked=True),
                ]
            ),
            FakeResult([{"guid": "alarm-1"}]),
            FakeResult(),
            FakeResult(),
        ]
    )
    repository = DatabaseAlarmRepository(FakeDatabase(session))

    mutations = await repository.acknowledge(
        ("alarm-1", "alarm-2"),
        username="tong",
        note="已检查",
        client_ip="192.0.2.20",
        occurred_at=NOW,
    )

    assert session.commits == 1
    select_sql, select_params = session.calls[0]
    update_sql, update_params = session.calls[1]
    audit_sql, audit_params = session.calls[2]
    cancel_sql, cancel_params = session.calls[3]
    assert "FOR UPDATE" in select_sql
    assert "ORDER BY a.guid" in select_sql
    assert "a.occurred" in select_sql
    assert select_params == {"guids": ["alarm-1", "alarm-2"]}
    assert "UPDATE alarms" in update_sql
    assert "NOT acked" in update_sql
    assert update_params["guids"] == ["alarm-1"]
    assert update_params["occurred_at"] == NOW
    assert "INSERT INTO audit_logs" in audit_sql
    assert len(audit_params) == 1
    assert audit_params[0]["username"] == "tong"
    assert audit_params[0]["client_ip"] == "192.0.2.20"
    assert audit_params[0]["occurred_at"] == NOW
    assert json.loads(audit_params[0]["before"]) == {
        "acked": False,
        "by": None,
        "time": None,
        "note": None,
    }
    assert json.loads(audit_params[0]["after"]) == {
        "acked": True,
        "by": "tong",
        "time": NOW.isoformat(),
        "note": "已检查",
    }
    assert "UPDATE notifications" in cancel_sql
    assert "status = 'cancelled'" in cancel_sql
    assert "kind = 'remind'" in cancel_sql
    assert cancel_params == {
        "alarm_guids": ["alarm-1"],
        "now": NOW,
        "detail": "alarm_acked",
    }
    assert [item.guid for item in mutations] == ["alarm-1"]
    assert mutations[0].data["ack_time"] == NOW.isoformat()


@pytest.mark.asyncio
async def test_database_ack_queues_webhook_before_commit() -> None:
    session = FakeDatabaseSession(
        [
            FakeResult([selected_alarm("alarm-1")]),
            FakeResult([{"guid": "alarm-1"}]),
            FakeResult(),
            FakeResult(),
        ]
    )
    webhook_router = FakeAckWebhookRouter()
    repository = DatabaseAlarmRepository(
        FakeDatabase(session),
        webhook_router=webhook_router,
    )

    await repository.acknowledge(
        ("alarm-1",),
        username="tong",
        note="现场已检查",
        client_ip="192.0.2.20",
        occurred_at=NOW,
    )

    assert session.commits == 1
    assert len(webhook_router.calls) == 1
    routed_session, routed_rows = webhook_router.calls[0]
    assert routed_session is session
    assert routed_rows == [
        {
            **selected_alarm("alarm-1"),
            "acked": True,
            "ack_by": "tong",
            "ack_time": NOW,
            "ack_note": "现场已检查",
        }
    ]


@pytest.mark.asyncio
async def test_database_ack_of_already_confirmed_batch_has_no_write_or_audit() -> (
    None
):
    session = FakeDatabaseSession(
        [
            FakeResult(
                [
                    selected_alarm("alarm-1", acked=True),
                    selected_alarm("alarm-2", acked=True),
                ]
            )
        ]
    )
    repository = DatabaseAlarmRepository(FakeDatabase(session))

    mutations = await repository.acknowledge(
        ("alarm-1", "alarm-2"),
        username="tong",
        note="不会覆盖原备注",
        client_ip="192.0.2.20",
        occurred_at=NOW,
    )

    assert mutations == ()
    assert len(session.calls) == 1
    assert session.commits == 0


@pytest.mark.asyncio
async def test_database_ack_is_atomic_for_missing_or_closed_alarm() -> None:
    missing_session = FakeDatabaseSession(
        [FakeResult([selected_alarm("alarm-1")])]
    )
    repository = DatabaseAlarmRepository(FakeDatabase(missing_session))
    with pytest.raises(AlarmNotFoundError):
        await repository.acknowledge(
            ("alarm-1", "missing"),
            username="tong",
            note=None,
            client_ip="192.0.2.20",
            occurred_at=NOW,
        )
    assert len(missing_session.calls) == 1
    assert missing_session.commits == 0

    closed_session = FakeDatabaseSession(
        [FakeResult([selected_alarm("alarm-1", manual_closed=True)])]
    )
    repository = DatabaseAlarmRepository(FakeDatabase(closed_session))
    with pytest.raises(AlarmStateConflictError):
        await repository.acknowledge(
            ("alarm-1",),
            username="tong",
            note=None,
            client_ip="192.0.2.20",
            occurred_at=NOW,
        )
    assert len(closed_session.calls) == 1
    assert closed_session.commits == 0

    corrupt = selected_alarm("alarm-1")
    corrupt["ack_by"] = "ghost"
    corrupt_session = FakeDatabaseSession([FakeResult([corrupt])])
    repository = DatabaseAlarmRepository(FakeDatabase(corrupt_session))
    with pytest.raises(AlarmDataError):
        await repository.acknowledge(
            ("alarm-1",),
            username="tong",
            note=None,
            client_ip="192.0.2.20",
            occurred_at=NOW,
        )
    assert len(corrupt_session.calls) == 1
    assert corrupt_session.commits == 0


@pytest.mark.asyncio
async def test_database_close_locks_active_alarm_and_audits_transition() -> None:
    session = FakeDatabaseSession(
        [
            FakeResult([selected_alarm("alarm-1")]),
            FakeResult([{"guid": "alarm-1"}]),
            FakeResult(),
            FakeResult(),
        ]
    )
    repository = DatabaseAlarmRepository(FakeDatabase(session))

    mutation = await repository.close(
        "alarm-1",
        username="tong",
        note="长期无恢复报文",
        client_ip="192.0.2.20",
        occurred_at=NOW,
    )

    assert session.commits == 1
    select_sql, _ = session.calls[0]
    update_sql, update_params = session.calls[1]
    audit_sql, audit_params = session.calls[2]
    cancel_sql, cancel_params = session.calls[3]
    assert "FOR UPDATE" in select_sql
    assert "a.occurred" in select_sql
    assert "NOT recovered" in update_sql
    assert "NOT manual_closed" in update_sql
    assert update_params["closed_note"] == "长期无恢复报文"
    assert "INSERT INTO audit_logs" in audit_sql
    assert audit_params["occurred_at"] == NOW
    assert json.loads(audit_params["before"]) == {
        "manual_closed": False,
        "by": None,
        "time": None,
        "note": None,
    }
    assert json.loads(audit_params["after"]) == {
        "manual_closed": True,
        "by": "tong",
        "time": NOW.isoformat(),
        "note": "长期无恢复报文",
    }
    assert "UPDATE notifications" in cancel_sql
    assert "status = 'cancelled'" in cancel_sql
    assert cancel_params == {
        "alarm_guids": ["alarm-1"],
        "now": NOW,
        "detail": "alarm_closed",
    }
    assert mutation.action == "close"
    assert mutation.data["closed_time"] == NOW.isoformat()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "row",
    [
        selected_alarm("alarm-1", recovered=True),
        selected_alarm("alarm-1", manual_closed=True),
    ],
)
async def test_database_close_rejects_non_active_state(
    row: dict[str, Any],
) -> None:
    session = FakeDatabaseSession([FakeResult([row])])
    repository = DatabaseAlarmRepository(FakeDatabase(session))

    with pytest.raises(AlarmStateConflictError):
        await repository.close(
            "alarm-1",
            username="tong",
            note="长期无恢复报文",
            client_ip="192.0.2.20",
            occurred_at=NOW,
        )
    assert len(session.calls) == 1
    assert session.commits == 0


@dataclass
class FakeRedis:
    calls: list[tuple[str, str]] = field(default_factory=list)

    async def publish(self, channel: str, payload: str) -> int:
        self.calls.append((channel, payload))
        return 1


@pytest.mark.asyncio
async def test_redis_alarm_event_publisher_uses_bounded_ws_envelope() -> None:
    redis = FakeRedis()
    publisher = RedisAlarmEventPublisher(redis)
    mutation = AlarmMutation(
        action="ack",
        guid="alarm-1",
        data={
            "guid": "alarm-1",
            "acked": True,
            "ack_by": "tong",
            "ack_time": NOW.isoformat(),
            "ack_note": None,
        },
    )

    await publisher.publish(mutation)

    assert len(redis.calls) == 1
    channel, payload = redis.calls[0]
    assert channel == "dcm:ws:events"
    assert json.loads(payload) == {
        "ch": "alarms",
        "type": "update",
        "data": {
            "guid": "alarm-1",
            "acked": True,
            "ack_by": "tong",
            "ack_time": NOW.isoformat(),
            "ack_note": None,
        },
    }
    assert len(payload.encode("utf-8")) <= 1_048_576


@dataclass
class FakeRouteService:
    error: Exception | None = None
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    async def active(self, **_kwargs: Any) -> dict[str, Any]:
        return {"total": 0, "page": 1, "page_size": 20, "items": []}

    async def history(self, **_kwargs: Any) -> dict[str, Any]:
        return {"total": 0, "page": 1, "page_size": 20, "items": []}

    async def detail(self, _guid: str) -> dict[str, Any]:
        return {}

    async def acknowledge(self, guids: list[str], **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("ack", {"guids": guids, **kwargs}))
        if self.error is not None:
            raise self.error
        return {"ok": True, "count": len(set(guids))}

    async def close(self, guid: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("close", {"guid": guid, **kwargs}))
        if self.error is not None:
            raise self.error
        return {"ok": True}


def bearer(codec: JwtCodec, *, role: str) -> dict[str, str]:
    token = codec.issue(
        AuthenticatedPrincipal(
            username="tong" if role == "admin" else "viewer1",
            display_name="Test User",
            role=role,
        )
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_alarm_operation_routes_require_admin_and_pass_socket_identity() -> None:
    codec = JwtCodec(
        secret="test-jwt-secret-with-enough-entropy",
        expire_hours=8,
        wall_clock=lambda: NOW,
    )
    service = FakeRouteService()
    app = create_app(
        settings=settings(),
        token_codec=codec,
        alarm_service=service,
    )
    transport = ASGITransport(app=app, client=("192.0.2.44", 1234))

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            unauthorized = await client.post(
                "/api/v1/alarms/ack",
                json={"guids": ["alarm-1"]},
            )
            forbidden = await client.post(
                "/api/v1/alarms/ack",
                json={"guids": ["alarm-1"]},
                headers=bearer(codec, role="viewer"),
            )
            ack = await client.post(
                "/api/v1/alarms/ack",
                json={
                    "guids": [" alarm-1 ", "alarm-1", "alarm-2"],
                    "note": " 已处理 ",
                },
                headers=bearer(codec, role="admin"),
            )
            close = await client.post(
                "/api/v1/alarms/alarm-2/close",
                json={"note": " 长期无恢复报文 "},
                headers=bearer(codec, role="admin"),
            )

    assert unauthorized.status_code == 401
    assert forbidden.status_code == 403
    assert ack.status_code == 200
    assert ack.json() == {"ok": True, "count": 2}
    assert close.status_code == 200
    assert close.json() == {"ok": True}
    assert service.calls == [
        (
            "ack",
            {
                "guids": ["alarm-1", "alarm-2"],
                "username": "tong",
                "note": "已处理",
                "client_ip": "192.0.2.44",
            },
        ),
        (
            "close",
            {
                "guid": "alarm-2",
                "username": "tong",
                "note": "长期无恢复报文",
                "client_ip": "192.0.2.44",
            },
        ),
    ]


@pytest.mark.asyncio
async def test_alarm_operation_routes_validate_bounded_closed_payloads() -> None:
    codec = JwtCodec(
        secret="test-jwt-secret-with-enough-entropy",
        expire_hours=8,
        wall_clock=lambda: NOW,
    )
    service = FakeRouteService()
    app = create_app(
        settings=settings(),
        token_codec=codec,
        alarm_service=service,
    )
    headers = bearer(codec, role="admin")

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            responses = [
                await client.post(
                    "/api/v1/alarms/ack",
                    json={"guids": []},
                    headers=headers,
                ),
                await client.post(
                    "/api/v1/alarms/ack",
                    json={"guids": ["a"] * 101},
                    headers=headers,
                ),
                await client.post(
                    "/api/v1/alarms/ack",
                    json={"guids": ["a"], "unexpected": "secret"},
                    headers=headers,
                ),
                await client.post(
                    "/api/v1/alarms/alarm-1/close",
                    json={"note": " "},
                    headers=headers,
                ),
                await client.post(
                    "/api/v1/alarms/alarm-1/close",
                    json={"note": "一"},
                    headers=headers,
                ),
            ]

    assert [response.status_code for response in responses] == [422] * 5
    assert service.calls == []
    assert "secret" not in responses[2].text


@pytest.mark.asyncio
async def test_alarm_operation_routes_map_state_errors_without_leaking() -> None:
    codec = JwtCodec(
        secret="test-jwt-secret-with-enough-entropy",
        expire_hours=8,
        wall_clock=lambda: NOW,
    )
    service = FakeRouteService()
    app = create_app(
        settings=settings(),
        token_codec=codec,
        alarm_service=service,
    )
    headers = bearer(codec, role="admin")

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            service.error = AlarmNotFoundError("database detail")
            missing = await client.post(
                "/api/v1/alarms/ack",
                json={"guids": ["missing"]},
                headers=headers,
            )
            service.error = AlarmStateConflictError("secret state")
            conflict = await client.post(
                "/api/v1/alarms/alarm-1/close",
                json={"note": "长期无恢复报文"},
                headers=headers,
            )
            service.error = RuntimeError("database password")
            unavailable = await client.post(
                "/api/v1/alarms/ack",
                json={"guids": ["alarm-1"]},
                headers=headers,
            )

    assert missing.status_code == 404
    assert missing.json() == {"detail": "alarm not found"}
    assert conflict.status_code == 409
    assert conflict.json() == {"detail": "alarm state conflict"}
    assert unavailable.status_code == 503
    assert unavailable.json() == {"detail": "alarm operation unavailable"}
    assert "secret" not in conflict.text
    assert "password" not in unavailable.text


def test_alarm_operation_openapi_is_bounded_and_documents_state_errors() -> None:
    contract = (REPOSITORY_ROOT / "openapi.yaml").read_text(encoding="utf-8")
    ack_path = contract.split("  /api/v1/alarms/ack:", 1)[1].split(
        "  /api/v1/alarms/{guid}/close:",
        1,
    )[0]
    close_path = contract.split(
        "  /api/v1/alarms/{guid}/close:",
        1,
    )[1].split("  # ================= 静默", 1)[0]
    ack_schema = contract.split("    AckRequest:", 1)[1].split(
        "    CloseAlarmRequest:",
        1,
    )[0]
    close_schema = contract.split("    CloseAlarmRequest:", 1)[1].split(
        "    AlarmStats:",
        1,
    )[0]

    for path in (ack_path, close_path):
        for status_code in ("'401'", "'403'", "'404'", "'409'", "'422'", "'503'"):
            assert status_code in path
    assert "maxItems: 100" in ack_schema
    assert "maxLength: 256" in ack_schema
    assert "maxLength: 4096" in ack_schema
    assert "additionalProperties: false" in ack_schema
    assert "minLength: 2" in close_schema
    assert "maxLength: 4096" in close_schema
    assert "additionalProperties: false" in close_schema
