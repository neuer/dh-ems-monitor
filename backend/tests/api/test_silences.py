from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta, timezone
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.alarms import AlarmMutation
from app.api.application import create_app
from app.api.auth import AuthenticatedPrincipal, JwtCodec
from app.core.config import Settings
from app.services.silences import (
    DatabaseSilenceRepository,
    InvalidSilenceRuleError,
    SilenceRuleDraft,
    SilenceRuleService,
    silence_window_matches,
)


NOW = datetime(2026, 7, 26, 4, 0, tzinfo=UTC)


def settings() -> Settings:
    return Settings(
        database_url="postgresql+asyncpg://tester:testpass@database:5432/testdb",
        redis_url="redis://cache:6379/3",
        secret_key="test-fernet-key",
        jwt_secret="test-jwt-secret-with-enough-entropy",
        mock_ad=True,
        mock_ad_users="viewer1:viewer:viewpass,tong:admin:adminpass",
        _env_file=None,
    )


def rule_row(**overrides: Any) -> dict[str, Any]:
    row = {
        "id": 7,
        "scope_type": "point",
        "scope_id": "point-1",
        "scope_name": "1#UPS / 输出负载率",
        "include_children": False,
        "window_type": "once",
        "once_start": NOW,
        "once_end": NOW + timedelta(hours=2),
        "daily_start": None,
        "daily_end": None,
        "weekdays": None,
        "levels": [],
        "reason": "计划检修",
        "quick": False,
        "enabled": True,
        "created_by": "tong",
        "created_at": NOW,
        "updated_by": "tong",
        "updated_at": NOW,
    }
    row.update(overrides)
    return row


class RepositoryResult:
    def __init__(
        self,
        *,
        scalar: object = None,
        rows: list[dict[str, Any]] | None = None,
    ) -> None:
        self.scalar = scalar
        self.rows = rows or []

    def scalar_one(self) -> object:
        return self.scalar

    def scalar_one_or_none(self) -> object:
        return self.scalar

    def mappings(self) -> RepositoryResult:
        return self

    def one_or_none(self) -> dict[str, Any] | None:
        return self.rows[0] if self.rows else None

    def all(self) -> list[dict[str, Any]]:
        return self.rows


class QuickSilenceSession:
    def __init__(self) -> None:
        self.events: list[str] = []

    async def execute(
        self,
        statement: Any,
        _params: Any = None,
    ) -> RepositoryResult:
        sql = str(statement)
        if "SELECT resource_id" in sql and "FROM points" in sql:
            self.events.append("scope")
            return RepositoryResult(scalar="point-1")
        if "INSERT INTO silence_rules" in sql:
            self.events.append("insert_rule")
            return RepositoryResult(scalar=7)
        if "SELECT id FROM silence_rules" in sql:
            self.events.append("lock_rule")
            return RepositoryResult(scalar=7)
        if "FROM silence_rules AS sr" in sql:
            self.events.append("read_rule")
            return RepositoryResult(rows=[rule_row(quick=True)])
        if "UPDATE alarms" in sql:
            self.events.append("silence_alarms")
            return RepositoryResult(
                rows=[{"guid": "alarm-2"}, {"guid": "alarm-1"}]
            )
        if "INSERT INTO audit_logs" in sql:
            self.events.append("audit")
            return RepositoryResult()
        if "INSERT INTO ws_event_outbox" in sql:
            self.events.append("ws_outbox")
            return RepositoryResult()
        raise AssertionError(sql)

    async def commit(self) -> None:
        self.events.append("commit")


class QuickSilenceDatabase:
    def __init__(self, session: QuickSilenceSession) -> None:
        self.session_value = session

    class _Context:
        def __init__(self, session: QuickSilenceSession) -> None:
            self.session = session

        async def __aenter__(self) -> QuickSilenceSession:
            return self.session

        async def __aexit__(
            self,
            _exc_type: object,
            _exc: object,
            _traceback: object,
        ) -> None:
            return None

    def session(self) -> _Context:
        return self._Context(self.session_value)


@dataclass
class FakeSilenceRepository:
    rows: tuple[dict[str, Any], ...] = ()
    created: list[tuple[SilenceRuleDraft, str, str, datetime]] = field(
        default_factory=list,
    )
    quick_calls: list[tuple[SilenceRuleDraft, str, str, datetime]] = field(
        default_factory=list,
    )

    async def list_rules(
        self,
        *,
        state: str,
        now: datetime,
    ) -> tuple[dict[str, Any], ...]:
        return self.rows

    async def create(
        self,
        draft: SilenceRuleDraft,
        *,
        username: str,
        client_ip: str,
        occurred_at: datetime,
    ) -> dict[str, Any]:
        self.created.append((draft, username, client_ip, occurred_at))
        return rule_row(
            scope_type=draft.scope_type,
            scope_id=draft.scope_id,
            include_children=draft.include_children,
            window_type=draft.window_type,
            once_start=draft.once_start,
            once_end=draft.once_end,
            daily_start=draft.daily_start,
            daily_end=draft.daily_end,
            weekdays=list(draft.weekdays) if draft.weekdays else None,
            levels=list(draft.levels),
            reason=draft.reason,
            enabled=draft.enabled,
            quick=draft.quick,
        )

    async def update(
        self,
        rule_id: int,
        draft: SilenceRuleDraft,
        *,
        username: str,
        client_ip: str,
        occurred_at: datetime,
    ) -> dict[str, Any]:
        self.created.append((draft, username, client_ip, occurred_at))
        return rule_row(
            id=rule_id,
            scope_type=draft.scope_type,
            scope_id=draft.scope_id,
            include_children=draft.include_children,
            window_type=draft.window_type,
            once_start=draft.once_start,
            once_end=draft.once_end,
            daily_start=draft.daily_start,
            daily_end=draft.daily_end,
            weekdays=list(draft.weekdays) if draft.weekdays else None,
            levels=list(draft.levels),
            reason=draft.reason,
            enabled=draft.enabled,
            quick=draft.quick,
            updated_at=occurred_at,
        )

    async def quick(
        self,
        draft: SilenceRuleDraft,
        *,
        username: str,
        client_ip: str,
        occurred_at: datetime,
    ) -> tuple[dict[str, Any], tuple[AlarmMutation, ...]]:
        self.quick_calls.append((draft, username, client_ip, occurred_at))
        row = await self.create(
            draft,
            username=username,
            client_ip=client_ip,
            occurred_at=occurred_at,
        )
        return (
            row,
            (
                AlarmMutation(
                    action="silence",
                    guid="alarm-1",
                    data={
                        "guid": "alarm-1",
                        "silenced": True,
                        "silence_rule_id": 7,
                    },
                ),
            ),
        )


@dataclass
class FakePublisher:
    """Stands in for the outbox drain the service nudges after commit."""

    flushes: int = 0

    async def flush(self) -> None:
        self.flushes += 1


@pytest.mark.asyncio
async def test_database_quick_silence_cancels_pending_reminders_atomically(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = QuickSilenceSession()
    database = QuickSilenceDatabase(session)
    cancellation: dict[str, Any] = {}

    async def fake_cancel(
        active_session: Any,
        *,
        alarm_guids: list[str],
        now: datetime,
        detail: str,
    ) -> None:
        assert active_session is session
        cancellation.update(
            {
                "alarm_guids": alarm_guids,
                "now": now,
                "detail": detail,
            }
        )
        session.events.append("cancel")

    monkeypatch.setattr(
        "app.services.silences.cancel_pending_reminders",
        fake_cancel,
    )
    repository = DatabaseSilenceRepository(database)
    draft = SilenceRuleDraft(
        scope_type="point",
        scope_id="point-1",
        include_children=False,
        window_type="once",
        once_start=NOW,
        once_end=NOW + timedelta(minutes=30),
        daily_start=None,
        daily_end=None,
        weekdays=(),
        levels=(),
        reason="检修",
        quick=True,
        enabled=True,
    )

    _row, mutations = await repository.quick(
        draft,
        username="tong",
        client_ip="127.0.0.1",
        occurred_at=NOW,
    )

    assert cancellation == {
        "alarm_guids": ["alarm-1", "alarm-2"],
        "now": NOW,
        "detail": "alarm_silenced",
    }
    assert [mutation.guid for mutation in mutations] == [
        "alarm-1",
        "alarm-2",
    ]
    # The WebSocket events are written before the commit, so they land with
    # the silence itself rather than being published best-effort after (#62).
    assert session.events[-3:] == ["ws_outbox", "ws_outbox", "commit"]
    assert session.events.index("silence_alarms") < session.events.index(
        "ws_outbox"
    )


@pytest.mark.asyncio
async def test_service_normalizes_once_rule_and_keeps_audit_identity() -> None:
    repository = FakeSilenceRepository()
    service = SilenceRuleService(
        repository=repository,
        wall_clock=lambda: NOW + timedelta(microseconds=987_654),
    )

    result = await service.create(
        scope_type="point",
        scope_id=" point-1 ",
        include_children=False,
        window_type="once",
        once_start=datetime(
            2026,
            7,
            26,
            12,
            0,
            tzinfo=timezone(timedelta(hours=8)),
        ),
        once_end=datetime(
            2026,
            7,
            26,
            14,
            0,
            tzinfo=timezone(timedelta(hours=8)),
        ),
        levels=[3, 1, 3],
        reason="  计划检修  ",
        enabled=True,
        username="tong",
        client_ip="127.0.0.1",
    )

    draft, username, client_ip, occurred_at = repository.created[0]
    assert draft == SilenceRuleDraft(
        scope_type="point",
        scope_id="point-1",
        include_children=False,
        window_type="once",
        once_start=datetime(2026, 7, 26, 4, 0, tzinfo=UTC),
        once_end=datetime(2026, 7, 26, 6, 0, tzinfo=UTC),
        daily_start=None,
        daily_end=None,
        weekdays=(),
        levels=(1, 3),
        reason="计划检修",
        quick=False,
        enabled=True,
    )
    assert (username, client_ip, occurred_at) == (
        "tong",
        "127.0.0.1",
        NOW,
    )
    assert result["once_start"] == "2026-07-26T04:00:00+00:00"
    assert result["levels"] == [1, 3]


@pytest.mark.asyncio
async def test_service_accepts_cross_midnight_recurring_rules_and_rejects_mixed_shapes() -> (
    None
):
    repository = FakeSilenceRepository()
    service = SilenceRuleService(repository=repository, wall_clock=lambda: NOW)

    await service.create(
        scope_type="space",
        scope_id="room-1",
        include_children=True,
        window_type="weekly",
        daily_start="22:00",
        daily_end="06:00",
        weekdays=[5, 1, 5],
        levels=[],
        reason="夜间维护",
        enabled=True,
        username="tong",
        client_ip="127.0.0.1",
    )
    draft = repository.created[0][0]
    assert draft.daily_start == time(22, 0)
    assert draft.daily_end == time(6, 0)
    assert draft.weekdays == (1, 5)

    with pytest.raises(InvalidSilenceRuleError):
        await service.create(
            scope_type="device",
            scope_id="device-1",
            include_children=True,
            window_type="daily",
            once_start=NOW,
            daily_start="08:00",
            daily_end="18:00",
            reason="字段混用",
            username="tong",
            client_ip="127.0.0.1",
        )
    with pytest.raises(InvalidSilenceRuleError):
        await service.create(
            scope_type="device",
            scope_id="device-1",
            include_children=True,
            window_type="weekly",
            daily_start="08:00",
            daily_end="18:00",
            weekdays=[],
            reason="缺少星期",
            username="tong",
            client_ip="127.0.0.1",
        )


@pytest.mark.asyncio
async def test_service_can_update_an_expired_once_rule_without_reactivating_it() -> (
    None
):
    repository = FakeSilenceRepository()
    service = SilenceRuleService(repository=repository, wall_clock=lambda: NOW)

    result = await service.update(
        7,
        scope_type="point",
        scope_id="point-1",
        include_children=False,
        window_type="once",
        once_start=NOW - timedelta(hours=2),
        once_end=NOW - timedelta(hours=1),
        daily_start=None,
        daily_end=None,
        weekdays=None,
        levels=[],
        reason="历史静默备注",
        enabled=False,
        username="tong",
        client_ip="127.0.0.1",
    )

    assert result["enabled"] is False
    assert result["active_now"] is False


def test_window_matching_uses_shanghai_and_previous_weekday_for_cross_midnight() -> (
    None
):
    daily = rule_row(
        window_type="daily",
        once_start=None,
        once_end=None,
        daily_start=time(22, 0),
        daily_end=time(6, 0),
        weekdays=None,
    )
    assert silence_window_matches(
        daily,
        datetime(2026, 7, 26, 17, 0, tzinfo=UTC),
    )
    assert not silence_window_matches(
        daily,
        datetime(2026, 7, 26, 7, 0, tzinfo=UTC),
    )

    weekly = {
        **daily,
        "window_type": "weekly",
        "weekdays": [1],
    }
    # Monday 22:00–Tuesday 06:00 in Asia/Shanghai.
    assert silence_window_matches(
        weekly,
        datetime(2026, 7, 27, 21, 0, tzinfo=UTC),
    )
    assert not silence_window_matches(
        weekly,
        datetime(2026, 7, 28, 21, 0, tzinfo=UTC),
    )


@pytest.mark.asyncio
async def test_quick_silence_uses_only_presets_marks_active_alarm_and_publishes() -> (
    None
):
    repository = FakeSilenceRepository()
    publisher = FakePublisher()
    service = SilenceRuleService(
        repository=repository,
        publisher=publisher,
        wall_clock=lambda: NOW,
    )

    result = await service.quick(
        point_id="point-1",
        duration_min=120,
        reason="UPS 计划检修",
        username="tong",
        client_ip="127.0.0.1",
    )

    draft = repository.quick_calls[0][0]
    assert draft.quick is True
    assert draft.scope_type == "point"
    assert draft.include_children is False
    assert draft.once_start == NOW
    assert draft.once_end == NOW + timedelta(minutes=120)
    assert result["affected_alarm_count"] == 1
    assert publisher.flushes == 1

    with pytest.raises(InvalidSilenceRuleError):
        await service.quick(
            point_id="point-1",
            duration_min=60,
            reason="错误档位",
            username="tong",
            client_ip="127.0.0.1",
        )


@dataclass
class FakeRouteSilenceService:
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    async def list(self, *, state: str) -> list[dict[str, Any]]:
        self.calls.append(("list", {"state": state}))
        return []

    async def create(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("create", kwargs))
        return rule_row()

    async def update(self, rule_id: int, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("update", {"rule_id": rule_id, **kwargs}))
        return rule_row(id=rule_id)

    async def delete(self, rule_id: int, **kwargs: Any) -> dict[str, bool]:
        self.calls.append(("delete", {"rule_id": rule_id, **kwargs}))
        return {"ok": True}

    async def quick(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("quick", kwargs))
        return {"rule": rule_row(quick=True), "affected_alarm_count": 1}

    async def scope_options(
        self,
        *,
        scope_type: str,
        q: str,
        limit: int,
    ) -> list[dict[str, str]]:
        self.calls.append(
            (
                "scope_options",
                {"scope_type": scope_type, "q": q, "limit": limit},
            )
        )
        return [{"id": "point-1", "name": "UPS / 输出负载率"}]


def bearer(codec: JwtCodec, role: str) -> dict[str, str]:
    token = codec.issue(
        AuthenticatedPrincipal(
            username="tong" if role == "admin" else "viewer1",
            display_name=role,
            role=role,
        )
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_routes_allow_viewer_reads_and_require_admin_for_every_mutation() -> (
    None
):
    codec = JwtCodec(
        secret="test-jwt-secret-with-enough-entropy",
        expire_hours=8,
        wall_clock=lambda: NOW,
    )
    service = FakeRouteSilenceService()
    app = create_app(
        settings=settings(),
        token_codec=codec,
        silence_service=service,
    )
    viewer = bearer(codec, "viewer")
    admin = bearer(codec, "admin")
    payload = {
        "scope_type": "point",
        "scope_id": "point-1",
        "include_children": False,
        "window_type": "daily",
        "daily_start": "22:00",
        "daily_end": "06:00",
        "weekdays": None,
        "levels": [1, 2],
        "reason": "计划维护",
        "enabled": True,
    }

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            listing = await client.get(
                "/api/v1/silences",
                headers=viewer,
            )
            scopes = await client.get(
                "/api/v1/silences/scope-options",
                params={"scope_type": "point", "q": "UPS"},
                headers=viewer,
            )
            forbidden = await client.post(
                "/api/v1/silences",
                json=payload,
                headers=viewer,
            )
            created = await client.post(
                "/api/v1/silences",
                json=payload,
                headers=admin,
            )
            quick = await client.post(
                "/api/v1/silences/quick",
                json={
                    "point_id": "point-1",
                    "duration_min": 120,
                    "reason": "计划维护",
                },
                headers=admin,
            )

    assert listing.status_code == 200
    assert scopes.status_code == 200
    assert forbidden.status_code == 403
    assert created.status_code == 201
    assert quick.status_code == 201
    assert service.calls[0] == ("list", {"state": "active"})
    assert service.calls[1][0] == "scope_options"
    assert service.calls[2][0] == "create"
    assert service.calls[3][0] == "quick"
