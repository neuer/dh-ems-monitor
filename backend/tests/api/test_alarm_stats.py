from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from cryptography.fernet import Fernet
from httpx import ASGITransport, AsyncClient

from app.api.alarm_stats import (
    AlarmStatsDataError,
    AlarmStatsQuery,
    AlarmStatsRecords,
    AlarmStatsService,
    DatabaseAlarmStatsRepository,
    InvalidAlarmStatsQueryError,
)
from app.api.application import create_app
from app.api.auth import AuthenticatedPrincipal, JwtCodec
from app.core.config import Settings


BEGIN = datetime(2026, 7, 1, tzinfo=UTC)
END = datetime(2026, 7, 4, tzinfo=UTC)


class FakeMappings:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def all(self) -> list[dict[str, Any]]:
        return self._rows

    def one(self) -> dict[str, Any]:
        assert len(self._rows) == 1
        return self._rows[0]


class FakeResult:
    def __init__(
        self,
        rows: list[dict[str, Any]] | None = None,
        *,
        scalar: Any = None,
    ) -> None:
        self._rows = rows or []
        self._scalar = scalar

    def mappings(self) -> FakeMappings:
        return FakeMappings(self._rows)

    def scalar_one(self) -> Any:
        return self._scalar


class FakeSession:
    def __init__(self, results: list[FakeResult]) -> None:
        self.results = list(results)
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def __aenter__(self) -> FakeSession:
        return self

    async def __aexit__(self, *_args: Any) -> None:
        pass

    async def execute(
        self,
        statement: Any,
        params: dict[str, Any] | None = None,
    ) -> FakeResult:
        self.calls.append((str(statement), params or {}))
        return self.results.pop(0)


class FakeDatabase:
    def __init__(self, session: FakeSession) -> None:
        self._session = session

    def session(self) -> FakeSession:
        return self._session


@dataclass
class FakeRepository:
    records: AlarmStatsRecords
    queries: list[AlarmStatsQuery] = field(default_factory=list)

    async def query(self, query: AlarmStatsQuery) -> AlarmStatsRecords:
        self.queries.append(query)
        return self.records


def records(*, invalid_lifecycle: int = 0) -> AlarmStatsRecords:
    return AlarmStatsRecords(
        summary={
            "total": 8,
            "mtta_avg_s": Decimal("120.5"),
            "mtta_median_s": Decimal("90"),
            "mttr_avg_s": Decimal("1800"),
            "silenced_blocked": 2,
            "debounce_merged": 3,
            "invalid_lifecycle": invalid_lifecycle,
        },
        previous_total=4,
        by_level=(
            {"level": 1, "count": 2},
            {"level": 3, "count": 6},
        ),
        by_type=(
            {"event_type": 2, "count": 5},
            {"event_type": None, "count": 3},
        ),
        top_devices=(
            {"resource_id": "0_0001", "name": "1# UPS", "count": 5},
        ),
        top_points=(
            {
                "resource_id": "0_0001_1_1_0",
                "name": "输出电压",
                "count": 4,
            },
        ),
        daily=(
            {"day": datetime(2026, 7, 1).date(), "level": 1, "count": 2},
            {"day": datetime(2026, 7, 3).date(), "level": 3, "count": 6},
        ),
    )


@pytest.mark.asyncio
async def test_stats_service_fills_fixed_levels_days_and_percentages() -> None:
    repository = FakeRepository(records())
    service = AlarmStatsService(repository=repository)

    result = await service.stats(
        begin=BEGIN,
        end=END,
        include_silenced=False,
    )

    assert repository.queries == [
        AlarmStatsQuery(
            begin=BEGIN,
            end=END,
            include_silenced=False,
        )
    ]
    assert result["total"] == 8
    assert result["delta_pct"] == 100.0
    assert result["mtta_avg_s"] == 120.5
    assert result["mtta_median_s"] == 90.0
    assert result["mttr_avg_s"] == 1800.0
    assert result["by_level"] == {
        "1": 2,
        "2": 0,
        "3": 6,
        "4": 0,
        "5": 0,
    }
    assert result["by_type"] == {"2": 5, "unknown": 3}
    assert result["top_devices"][0]["percentage"] == 62.5
    assert result["top_points"][0]["percentage"] == 50.0
    assert result["daily"] == [
        {
            "date": "2026-07-01",
            "by_level": {"1": 2, "2": 0, "3": 0, "4": 0, "5": 0},
        },
        {
            "date": "2026-07-02",
            "by_level": {"1": 0, "2": 0, "3": 0, "4": 0, "5": 0},
        },
        {
            "date": "2026-07-03",
            "by_level": {"1": 0, "2": 0, "3": 6, "4": 0, "5": 0},
        },
        {
            "date": "2026-07-04",
            "by_level": {"1": 0, "2": 0, "3": 0, "4": 0, "5": 0},
        },
    ]


@pytest.mark.asyncio
async def test_stats_service_rejects_unbounded_and_corrupt_inputs() -> None:
    service = AlarmStatsService(repository=FakeRepository(records()))
    with pytest.raises(InvalidAlarmStatsQueryError):
        await service.stats(
            begin=BEGIN.replace(tzinfo=None),
            end=END,
            include_silenced=False,
        )
    with pytest.raises(InvalidAlarmStatsQueryError):
        await service.stats(
            begin=END,
            end=BEGIN,
            include_silenced=False,
        )
    with pytest.raises(InvalidAlarmStatsQueryError):
        await service.stats(
            begin=BEGIN,
            end=BEGIN + timedelta(days=366),
            include_silenced=False,
        )
    with pytest.raises(InvalidAlarmStatsQueryError):
        await service.stats(
            begin=BEGIN,
            end=END,
            include_silenced=1,  # type: ignore[arg-type]
        )

    corrupt = AlarmStatsService(
        repository=FakeRepository(records(invalid_lifecycle=1))
    )
    with pytest.raises(AlarmStatsDataError):
        await corrupt.stats(
            begin=BEGIN,
            end=END,
            include_silenced=False,
        )


@pytest.mark.asyncio
async def test_database_stats_query_keeps_every_guid_and_shanghai_days() -> None:
    session = FakeSession(
        [
            FakeResult([records().summary]),
            FakeResult(scalar=4),
            FakeResult(list(records().by_level)),
            FakeResult(list(records().by_type)),
            FakeResult(list(records().top_devices)),
            FakeResult(list(records().top_points)),
            FakeResult(list(records().daily)),
        ]
    )
    repository = DatabaseAlarmStatsRepository(FakeDatabase(session))

    result = await repository.query(
        AlarmStatsQuery(
            begin=BEGIN,
            end=END,
            include_silenced=False,
        )
    )

    assert result.previous_total == 4
    all_sql = "\n".join(sql for sql, _params in session.calls)
    assert "a.occurred" in all_sql
    assert "NOT a.silenced" in all_sql
    assert "NOT a.masked" in all_sql
    assert "dedup_parent_guid IS NULL" not in all_sql
    assert "AT TIME ZONE 'Asia/Shanghai'" in all_sql
    assert "LIMIT 10" in all_sql
    assert all(
        call[1]["begin"] == BEGIN and call[1]["end"] == END
        for call in session.calls
        if "begin" in call[1]
    )


def settings() -> Settings:
    return Settings(
        database_url=(
            "postgresql+asyncpg://tester:testpass@database:5432/testdb"
        ),
        redis_url="redis://cache:6379/3",
        secret_key=Fernet.generate_key().decode("ascii"),
        jwt_secret="test-jwt-secret-with-enough-entropy",
        mock_ad=True,
        mock_ad_users="viewer1:viewer:viewpass",
        _env_file=None,
    )


def bearer(codec: JwtCodec) -> dict[str, str]:
    token = codec.issue(
        AuthenticatedPrincipal(
            username="viewer1",
            display_name="Viewer",
            role="viewer",
        )
    )
    return {"Authorization": f"Bearer {token}"}


@dataclass
class FakeStatsService:
    result: dict[str, Any]
    error: Exception | None = None
    calls: list[dict[str, Any]] = field(default_factory=list)

    async def stats(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.result


@pytest.mark.asyncio
async def test_stats_route_is_authenticated_and_forwards_contract() -> None:
    resolved = settings()
    codec = JwtCodec(
        secret=resolved.jwt_secret.get_secret_value(),
        expire_hours=8,
        wall_clock=lambda: BEGIN,
    )
    expected = await AlarmStatsService(
        repository=FakeRepository(records())
    ).stats(
        begin=BEGIN,
        end=END,
        include_silenced=False,
    )
    service = FakeStatsService(expected)
    app = create_app(
        settings=resolved,
        token_codec=codec,
        alarm_stats_service=service,
    )
    transport = ASGITransport(app=app)

    async with AsyncClient(
        transport=transport,
        base_url="http://testserver",
    ) as client:
        path = "/api/v1/alarms/stats"
        assert (
            await client.get(
                path,
                params={
                    "from": BEGIN.isoformat(),
                    "to": END.isoformat(),
                },
            )
        ).status_code == 401
        response = await client.get(
            path,
            headers=bearer(codec),
            params={
                "from": BEGIN.isoformat(),
                "to": END.isoformat(),
                "include_silenced": "false",
            },
        )

    assert response.status_code == 200
    assert response.json()["total"] == 8
    assert service.calls == [
        {
            "begin": BEGIN,
            "end": END,
            "include_silenced": False,
        }
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "expected_status", "expected_detail"),
    [
        (
            InvalidAlarmStatsQueryError("raw range"),
            422,
            "invalid alarm statistics query",
        ),
        (
            RuntimeError("database DSN and row content"),
            503,
            "alarm statistics unavailable",
        ),
    ],
)
async def test_stats_route_maps_errors_without_internal_details(
    error: Exception,
    expected_status: int,
    expected_detail: str,
) -> None:
    resolved = settings()
    codec = JwtCodec(
        secret=resolved.jwt_secret.get_secret_value(),
        expire_hours=8,
        wall_clock=lambda: BEGIN,
    )
    app = create_app(
        settings=resolved,
        token_codec=codec,
        alarm_stats_service=FakeStatsService({}, error=error),
    )
    transport = ASGITransport(app=app)

    async with AsyncClient(
        transport=transport,
        base_url="http://testserver",
    ) as client:
        response = await client.get(
            "/api/v1/alarms/stats",
            headers=bearer(codec),
            params={
                "from": BEGIN.isoformat(),
                "to": END.isoformat(),
            },
        )

    assert response.status_code == expected_status
    assert response.json() == {"detail": expected_detail}
    assert "DSN" not in response.text
