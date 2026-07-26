from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.application import create_app
from app.api.assets import (
    AssetDataError,
    AssetQueryService,
    DatabaseAssetRepository,
    DeviceQuery,
    InvalidAssetQueryError,
    ResourceNotFoundError,
    parse_event_rule,
    select_granularity,
)
from app.api.auth import AuthenticatedPrincipal, JwtCodec
from app.collector.backfill import BackfillJob
from app.collector.config_sync import SyncJobResult
from app.core.config import Settings


NOW = datetime(2026, 7, 24, 0, 0, tzinfo=UTC)


def settings() -> Settings:
    return Settings(
        database_url=(
            "postgresql+asyncpg://tester:testpass@database:5432/testdb"
        ),
        redis_url="redis://cache:6379/3",
        secret_key="test-fernet-key",
        jwt_secret="test-jwt-secret-with-enough-entropy",
        mock_ad=True,
        mock_ad_users="viewer1:viewer:viewpass",
        _env_file=None,
    )


@dataclass
class FakeAssetRepository:
    spaces: list[dict[str, Any]] = field(default_factory=list)
    device_rows: list[dict[str, Any]] = field(default_factory=list)
    device_total: int = 0
    device_summary: dict[str, int] | None = None
    one_device: dict[str, Any] | None = None
    point_rows: list[dict[str, Any]] = field(default_factory=list)
    one_point: dict[str, Any] | None = None
    series_rows: list[dict[str, Any]] = field(default_factory=list)
    device_queries: list[tuple[DeviceQuery, set[str]]] = field(
        default_factory=list
    )
    series_queries: list[
        tuple[str, datetime, datetime, str, datetime]
    ] = field(default_factory=list)

    async def list_spaces(self) -> tuple[dict[str, Any], ...]:
        return tuple(self.spaces)

    async def list_devices(
        self,
        query: DeviceQuery,
        *,
        stale_ids: set[str],
    ) -> tuple[
        int,
        tuple[dict[str, Any], ...],
        dict[str, int],
    ]:
        self.device_queries.append((query, set(stale_ids)))
        summary = self.device_summary or {
            "online": sum(
                row["comm_status"] == 1
                and row["resource_id"] not in stale_ids
                for row in self.device_rows
            ),
            "point_count": sum(
                row["point_count"] for row in self.device_rows
            ),
            "active_alarms": sum(
                row["active_alarms"] for row in self.device_rows
            ),
        }
        return self.device_total, tuple(self.device_rows), summary

    async def get_device(
        self,
        resource_id: str,
    ) -> dict[str, Any] | None:
        if (
            self.one_device is None
            or self.one_device["resource_id"] != resource_id
        ):
            return None
        return dict(self.one_device)

    async def list_points(
        self,
        device_id: str,
    ) -> tuple[dict[str, Any], ...]:
        return tuple(
            row
            for row in self.point_rows
            if row["parent_id"] == device_id
        )

    async def get_point(
        self,
        resource_id: str,
    ) -> dict[str, Any] | None:
        if (
            self.one_point is None
            or self.one_point["resource_id"] != resource_id
        ):
            return None
        return dict(self.one_point)

    async def list_values(
        self,
        *,
        point_id: str,
        start: datetime,
        end: datetime,
        granularity: str,
        recent_cutoff: datetime,
    ) -> tuple[dict[str, Any], ...]:
        self.series_queries.append(
            (
                point_id,
                start,
                end,
                granularity,
                recent_cutoff,
            )
        )
        return tuple(self.series_rows)


class FakeRedis:
    def __init__(
        self,
        *,
        stale: set[str] | None = None,
        realtime: dict[str, object] | None = None,
    ) -> None:
        self.stale = stale or set()
        self.realtime = realtime or {}
        self.hmget_calls: list[tuple[str, tuple[str, ...]]] = []

    async def smembers(self, key: str) -> set[str]:
        assert key == "dcm:devices:data-stale"
        return set(self.stale)

    async def hmget(
        self,
        key: str,
        point_ids: list[str],
    ) -> list[object | None]:
        assert key == "dcm:realtime:points"
        self.hmget_calls.append((key, tuple(point_ids)))
        return [self.realtime.get(point_id) for point_id in point_ids]


def device_row(
    resource_id: str,
    *,
    comm_status: int = 1,
) -> dict[str, Any]:
    return {
        "resource_id": resource_id,
        "name": f"Device {resource_id}",
        "device_type": "UPS",
        "parent_id": "room-1",
        "location": "A/1F",
        "comm_status": comm_status,
        "comm_since": NOW - timedelta(minutes=5),
        "last_seen": NOW - timedelta(seconds=10),
        "active_alarms": 2,
        "point_count": 3,
        "is_deleted": False,
    }


def point_row(
    resource_id: str,
    *,
    parent_id: str = "dev-1",
) -> dict[str, Any]:
    return {
        "resource_id": resource_id,
        "name": f"Point {resource_id}",
        "spot_type": 1,
        "unit": "℃",
        "mapper": "",
        "access": "r",
        "event_rules_raw": [
            (
                "id=rule-1;operator=>;operand=28;"
                "content=温度=高;suggest=;disabled=false"
            )
        ],
        "filter_raw": "filter=DefFilter;max=100;min=-20;times=2",
        "parent_id": parent_id,
    }


@pytest.mark.asyncio
async def test_space_tree_is_stable_and_counts_descendant_devices() -> None:
    repository = FakeAssetRepository(
        spaces=[
            {
                "resource_id": "room-a",
                "name": "Room A",
                "space_type": 5,
                "parent_id": "floor-1",
                "direct_device_count": 2,
            },
            {
                "resource_id": "floor-1",
                "name": "Floor 1",
                "space_type": 4,
                "parent_id": "building-a",
                "direct_device_count": 1,
            },
            {
                "resource_id": "building-a",
                "name": "Building A",
                "space_type": 3,
                "parent_id": None,
                "direct_device_count": 0,
            },
            {
                "resource_id": "orphan",
                "name": "Orphan",
                "space_type": -1,
                "parent_id": "missing",
                "direct_device_count": 4,
            },
        ]
    )
    service = AssetQueryService(
        repository=repository,
        redis=FakeRedis(),
        wall_clock=lambda: NOW,
    )

    tree = await service.spaces_tree()

    assert [node["resource_id"] for node in tree] == [
        "orphan",
        "building-a",
    ]
    building = tree[1]
    assert building["device_count"] == 3
    assert building["children"][0]["device_count"] == 3
    assert building["children"][0]["children"][0]["device_count"] == 2
    assert tree[0]["device_count"] == 4


@pytest.mark.asyncio
async def test_corrupt_space_row_is_an_internal_data_error() -> None:
    service = AssetQueryService(
        repository=FakeAssetRepository(
            spaces=[
                {
                    "resource_id": "",
                    "name": "Broken",
                    "space_type": 5,
                    "parent_id": None,
                    "direct_device_count": 0,
                }
            ]
        ),
        redis=FakeRedis(),
        wall_clock=lambda: NOW,
    )

    with pytest.raises(RuntimeError):
        await service.spaces_tree()


@pytest.mark.asyncio
async def test_device_list_merges_stale_status_and_forwards_filters() -> None:
    repository = FakeAssetRepository(
        device_rows=[
            device_row("dev-stale"),
            device_row("dev-offline", comm_status=0),
        ],
        device_total=2,
    )
    service = AssetQueryService(
        repository=repository,
        redis=FakeRedis(stale={"dev-stale"}),
        wall_clock=lambda: NOW,
    )

    result = await service.devices(
        q=" ups%_ ",
        space_id="floor-1",
        device_type="UPS",
        comm_status=0,
        page=2,
        page_size=50,
    )

    assert result["total"] == 2
    assert result["page"] == 2
    assert result["page_size"] == 50
    assert result["summary"] == {
        "devices": 2,
        "online": 0,
        "offline": 2,
        "point_count": 6,
        "active_alarms": 4,
    }
    assert result["items"][0]["comm_status"] == 0
    assert result["items"][0]["data_stale"] is True
    assert result["items"][0]["comm_since"] == (
        NOW - timedelta(seconds=10)
    ).isoformat().replace("+00:00", "Z")
    assert result["items"][1]["data_stale"] is False
    query, stale_ids = repository.device_queries[0]
    assert query == DeviceQuery(
        q="ups%_",
        space_id="floor-1",
        device_type="UPS",
        comm_status=0,
        page=2,
        page_size=50,
    )
    assert stale_ids == {"dev-stale"}


@pytest.mark.asyncio
async def test_corrupt_internal_stale_id_is_not_a_client_query_error() -> None:
    service = AssetQueryService(
        repository=FakeAssetRepository(),
        redis=FakeRedis(stale={""}),
        wall_clock=lambda: NOW,
    )

    with pytest.raises(RuntimeError):
        await service.devices()


@pytest.mark.asyncio
async def test_device_detail_missing_is_not_found() -> None:
    service = AssetQueryService(
        repository=FakeAssetRepository(),
        redis=FakeRedis(),
        wall_clock=lambda: NOW,
    )

    with pytest.raises(ResourceNotFoundError):
        await service.device("missing")


@pytest.mark.asyncio
async def test_corrupt_device_row_is_an_internal_data_error() -> None:
    repository = FakeAssetRepository(
        device_rows=[
            {
                **device_row("dev-1"),
                "resource_id": "",
            }
        ],
        device_total=1,
    )
    service = AssetQueryService(
        repository=repository,
        redis=FakeRedis(),
        wall_clock=lambda: NOW,
    )

    with pytest.raises(RuntimeError):
        await service.devices()


@pytest.mark.asyncio
async def test_points_merge_realtime_and_parse_read_only_rules() -> None:
    repository = FakeAssetRepository(
        one_device=device_row("dev-1"),
        point_rows=[
            point_row("point-1"),
            point_row("point-2"),
            point_row("point-3"),
        ],
    )
    redis = FakeRedis(
        realtime={
            "point-1": json.dumps(
                {
                    "value": "23.4",
                    "save_time": int(NOW.timestamp()),
                    "source": "realtime",
                }
            ),
            "point-2": "{not-json",
            "point-3": json.dumps(
                {
                    "value": "NaN",
                    "save_time": int(NOW.timestamp()),
                }
            ),
        }
    )
    service = AssetQueryService(
        repository=repository,
        redis=redis,
        wall_clock=lambda: NOW,
    )

    points = await service.device_points("dev-1")

    assert redis.hmget_calls == [
        (
            "dcm:realtime:points",
            ("point-1", "point-2", "point-3"),
        )
    ]
    assert points[0]["realtime"] == {
        "value": "23.4",
        "save_time": "2026-07-24T00:00:00Z",
    }
    assert points[1]["realtime"] is None
    assert points[2]["realtime"] is None
    assert points[0]["event_rules"] == [
        {
            "id": "rule-1",
            "operator": ">",
            "operand": "28",
            "content": "温度=高",
            "suggest": "",
            "disabled": "false",
        }
    ]
    assert "event_rules_raw" not in points[0]


def test_event_rule_parser_preserves_malformed_source() -> None:
    assert parse_event_rule("operator=>;broken;=missing-key") == {
        "operator": ">",
        "_raw": "operator=>;broken;=missing-key",
    }


@pytest.mark.parametrize(
    ("span", "expected"),
    [
        (timedelta(hours=24), "raw"),
        (timedelta(hours=24, seconds=1), "5m"),
        (timedelta(days=90), "5m"),
        (timedelta(days=90, seconds=1), "1h"),
    ],
)
def test_auto_granularity_boundaries(
    span: timedelta,
    expected: str,
) -> None:
    assert select_granularity("auto", span) == expected


@pytest.mark.asyncio
async def test_point_values_select_layer_and_filter_non_finite_rows() -> None:
    repository = FakeAssetRepository(
        one_point=point_row("point-1"),
        series_rows=[
            {
                "time": NOW - timedelta(minutes=10),
                "value": 23.0,
                "min_v": 22.0,
                "max_v": 24.0,
                "last_v": 23.5,
                "source": None,
            },
            {
                "time": NOW - timedelta(minutes=5),
                "value": math.inf,
                "min_v": 22.0,
                "max_v": 24.0,
                "last_v": 23.5,
                "source": None,
            },
        ],
    )
    service = AssetQueryService(
        repository=repository,
        redis=FakeRedis(),
        wall_clock=lambda: NOW,
    )
    start = NOW - timedelta(days=7)

    result = await service.point_values(
        "point-1",
        start=start,
        end=NOW,
        granularity="auto",
    )

    assert result == {
        "point_id": "point-1",
        "unit": "℃",
        "granularity": "5m",
        "points": [
            {
                "t": "2026-07-23T23:50:00Z",
                "v": 23.0,
                "min": 22.0,
                "max": 24.0,
                "last": 23.5,
                "src": None,
            }
        ],
    }
    assert repository.series_queries == [
        (
            "point-1",
            start,
            NOW,
            "5m",
            NOW - timedelta(hours=1),
        )
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("start", "end", "granularity"),
    [
        (
            datetime(2026, 7, 23),
            NOW,
            "auto",
        ),
        (NOW, NOW, "auto"),
        (NOW, NOW - timedelta(seconds=1), "auto"),
        (NOW - timedelta(days=366), NOW, "auto"),
        (
            NOW - timedelta(days=366),
            NOW - timedelta(days=365),
            "1h",
        ),
        (NOW - timedelta(days=2), NOW, "raw"),
        (
            NOW - timedelta(days=200),
            NOW - timedelta(days=200) + timedelta(hours=6),
            "raw",
        ),
        (NOW - timedelta(days=91), NOW, "5m"),
        (NOW - timedelta(days=2), NOW, "bad"),
    ],
)
async def test_point_values_reject_unsafe_windows(
    start: datetime,
    end: datetime,
    granularity: str,
) -> None:
    service = AssetQueryService(
        repository=FakeAssetRepository(
            one_point=point_row("point-1"),
        ),
        redis=FakeRedis(),
        wall_clock=lambda: NOW,
    )

    with pytest.raises(InvalidAssetQueryError):
        await service.point_values(
            "point-1",
            start=start,
            end=end,
            granularity=granularity,
        )


@pytest.mark.asyncio
async def test_point_values_accept_exact_retention_boundary() -> None:
    service = AssetQueryService(
        repository=FakeAssetRepository(
            one_point=point_row("point-1"),
        ),
        redis=FakeRedis(),
        wall_clock=lambda: NOW,
    )

    result = await service.point_values(
        "point-1",
        start=NOW - timedelta(days=365),
        end=NOW,
        granularity="auto",
    )

    assert result["granularity"] == "1h"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("start", "end", "granularity"),
    [
        (
            NOW - timedelta(days=200) + timedelta(minutes=30),
            NOW - timedelta(days=199),
            "1h",
        ),
        (
            NOW - timedelta(days=200),
            NOW - timedelta(days=199) + timedelta(minutes=30),
            "1h",
        ),
        (
            NOW - timedelta(days=200) + timedelta(minutes=1),
            NOW - timedelta(days=199),
            "5m",
        ),
    ],
)
async def test_point_values_reject_old_partial_buckets_without_raw(
    start: datetime,
    end: datetime,
    granularity: str,
) -> None:
    service = AssetQueryService(
        repository=FakeAssetRepository(
            one_point=point_row("point-1"),
        ),
        redis=FakeRedis(),
        wall_clock=lambda: NOW,
    )

    with pytest.raises(InvalidAssetQueryError):
        await service.point_values(
            "point-1",
            start=start,
            end=end,
            granularity=granularity,
        )


@pytest.mark.asyncio
async def test_auto_promotes_old_short_window_to_retained_aggregate() -> None:
    repository = FakeAssetRepository(
        one_point=point_row("point-1"),
    )
    service = AssetQueryService(
        repository=repository,
        redis=FakeRedis(),
        wall_clock=lambda: NOW,
    )

    result = await service.point_values(
        "point-1",
        start=NOW - timedelta(days=200),
        end=NOW - timedelta(days=200) + timedelta(hours=6),
        granularity="auto",
    )

    assert result["granularity"] == "5m"
    assert repository.series_queries[0][3] == "5m"


class FakeMappings:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    def all(self) -> list[dict[str, Any]]:
        return self.rows

    def one_or_none(self) -> dict[str, Any] | None:
        if not self.rows:
            return None
        assert len(self.rows) == 1
        return self.rows[0]

    def one(self) -> dict[str, Any]:
        assert len(self.rows) == 1
        return self.rows[0]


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
async def test_device_repository_uses_recursive_space_filter_and_safe_like() -> None:
    session = FakeDatabaseSession(
        [
            FakeResult(
                rows=[
                    {
                        "total": 1,
                        "online": 0,
                        "point_count": 3,
                        "active_alarms": 2,
                        "invalid_status": 0,
                    }
                ]
            ),
            FakeResult(rows=[device_row("dev-1")]),
        ]
    )
    repository = DatabaseAssetRepository(FakeDatabase(session))

    total, rows, summary = await repository.list_devices(
        DeviceQuery(
            q="ups%_",
            space_id="floor-1",
            device_type="UPS",
            comm_status=0,
            page=1,
            page_size=20,
        ),
        stale_ids={"dev-stale"},
    )

    assert total == 1
    assert rows[0]["resource_id"] == "dev-1"
    assert summary == {
        "online": 0,
        "point_count": 3,
        "active_alarms": 2,
    }
    count_sql, params = session.calls[0]
    list_sql, list_params = session.calls[1]
    assert "WITH RECURSIVE descendant_spaces" in count_sql
    assert "UNION" in count_sql
    assert "ILIKE :query ESCAPE" in count_sql
    assert "d.resource_id = ANY" in count_sql
    assert "filtered_devices" in count_sql
    assert "point_count" in count_sql
    assert "active_alarms" in count_sql
    assert "invalid_status" in count_sql
    assert "a.resource_kind = 'device'" in count_sql
    assert "a.resource_kind = 'point'" in count_sql
    assert "a.resource_kind = 'device'" in list_sql
    assert "a.resource_kind = 'point'" in list_sql
    assert "LIMIT :limit OFFSET :offset" in list_sql
    assert params["query"] == r"%ups\%\_%"
    assert params["stale_ids"] == ["dev-stale"]
    assert list_params["offset"] == 0


@pytest.mark.asyncio
async def test_device_repository_rejects_corrupt_status_outside_current_page() -> None:
    session = FakeDatabaseSession(
        [
            FakeResult(
                rows=[
                    {
                        "total": 1,
                        "online": 0,
                        "point_count": 0,
                        "active_alarms": 0,
                        "invalid_status": 1,
                    }
                ]
            ),
            FakeResult(rows=[]),
        ]
    )
    repository = DatabaseAssetRepository(FakeDatabase(session))

    with pytest.raises(AssetDataError):
        await repository.list_devices(
            DeviceQuery(page=2, page_size=20),
            stale_ids=set(),
        )


@pytest.mark.asyncio
async def test_aggregate_repository_reads_recent_hour_from_raw() -> None:
    session = FakeDatabaseSession([FakeResult(rows=[])])
    repository = DatabaseAssetRepository(FakeDatabase(session))

    await repository.list_values(
        point_id="point-1",
        start=NOW - timedelta(days=7),
        end=NOW,
        granularity="5m",
        recent_cutoff=NOW - timedelta(hours=1),
    )

    sql, params = session.calls[0]
    assert "FROM cagg_5m" in sql
    assert "FROM point_values" in sql
    assert "UNION ALL" in sql
    assert "time_bucket('5 minutes'" in sql
    assert params["recent_bucket"] == NOW - timedelta(hours=1)


@pytest.mark.asyncio
async def test_aggregate_repository_uses_raw_for_partial_edge_buckets() -> None:
    session = FakeDatabaseSession([FakeResult(rows=[])])
    repository = DatabaseAssetRepository(FakeDatabase(session))
    start = datetime(2026, 7, 23, 23, 20, 30, tzinfo=UTC)
    end = datetime(2026, 7, 23, 23, 30, 30, tzinfo=UTC)
    cutoff = datetime(2026, 7, 23, 22, 12, 45, tzinfo=UTC)

    await repository.list_values(
        point_id="point-1",
        start=start,
        end=end,
        granularity="5m",
        recent_cutoff=cutoff,
    )

    sql, params = session.calls[0]
    assert params["first_full_bucket"] == datetime(
        2026,
        7,
        23,
        23,
        25,
        tzinfo=UTC,
    )
    assert params["complete_end"] == datetime(
        2026,
        7,
        23,
        23,
        30,
        tzinfo=UTC,
    )
    assert params["recent_bucket"] == datetime(
        2026,
        7,
        23,
        22,
        10,
        tzinfo=UTC,
    )
    assert "bucket >= :first_full_bucket" in sql
    assert "bucket < :complete_end" in sql
    assert "NOT (" in sql
    assert "time >= :first_full_bucket" in sql
    assert "time < :complete_end" in sql
    assert "time < :recent_bucket" in sql


@dataclass
class FakeSyncDispatcher:
    async def dispatch(
        self,
        *,
        username: str,
        client_ip: str,
    ) -> SyncJobResult:
        return SyncJobResult(id=1, trigger="manual", status="running")


@dataclass
class FakeBackfillDispatcher:
    async def dispatch_manual(
        self,
        **_kwargs: object,
    ) -> tuple[BackfillJob, ...]:
        return ()

    async def dispatch_initialize(
        self,
        **_kwargs: object,
    ) -> tuple[BackfillJob, ...]:
        return ()


@pytest.mark.asyncio
async def test_asset_routes_require_jwt_and_allow_viewer() -> None:
    repository = FakeAssetRepository(spaces=[])
    service = AssetQueryService(
        repository=repository,
        redis=FakeRedis(),
        wall_clock=lambda: NOW,
    )
    codec = JwtCodec(
        secret="test-jwt-secret-with-enough-entropy",
        expire_hours=8,
        wall_clock=lambda: NOW,
    )
    token = codec.issue(
        AuthenticatedPrincipal(
            username="viewer1",
            display_name="Viewer 1",
            role="viewer",
        )
    )
    app = create_app(
        settings=settings(),
        sync_dispatcher=FakeSyncDispatcher(),
        backfill_dispatcher=FakeBackfillDispatcher(),
        asset_service=service,
        token_codec=codec,
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            unauthorized = await client.get("/api/v1/spaces/tree")
            authorized = await client.get(
                "/api/v1/spaces/tree",
                headers={"Authorization": f"Bearer {token}"},
            )
            offline = await client.get(
                "/api/v1/devices",
                params={"comm_status": "0"},
                headers={"Authorization": f"Bearer {token}"},
            )

    assert unauthorized.status_code == 401
    assert authorized.status_code == 200
    assert authorized.json() == []
    assert offline.status_code == 200
    assert repository.device_queries[-1][0].comm_status == 0


@pytest.mark.asyncio
async def test_asset_routes_map_domain_errors_without_internal_details() -> None:
    service = AssetQueryService(
        repository=FakeAssetRepository(
            one_device=device_row("dev-1"),
            point_rows=[
                {
                    **point_row("point-1"),
                    "resource_id": "",
                }
            ],
            one_point=point_row("point-1"),
        ),
        redis=FakeRedis(),
        wall_clock=lambda: NOW,
    )
    codec = JwtCodec(
        secret="test-jwt-secret-with-enough-entropy",
        expire_hours=8,
        wall_clock=lambda: NOW,
    )
    token = codec.issue(
        AuthenticatedPrincipal(
            username="viewer1",
            display_name="Viewer 1",
            role="viewer",
        )
    )
    app = create_app(
        settings=settings(),
        sync_dispatcher=FakeSyncDispatcher(),
        backfill_dispatcher=FakeBackfillDispatcher(),
        asset_service=service,
        token_codec=codec,
    )
    headers = {"Authorization": f"Bearer {token}"}

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            missing = await client.get(
                "/api/v1/devices/missing",
                headers=headers,
            )
            invalid = await client.get(
                "/api/v1/points/point-1/values",
                params={
                    "start": "2026-07-24T00:00:00",
                    "end": "2026-07-24T01:00:00Z",
                },
                headers=headers,
            )
            corrupt = await client.get(
                "/api/v1/devices/dev-1/points",
                headers=headers,
            )

    assert missing.status_code == 404
    assert missing.json() == {"detail": "resource not found"}
    assert invalid.status_code == 422
    assert "timezone" not in invalid.text.casefold()
    assert corrupt.status_code == 503
    assert corrupt.json() == {"detail": "asset query unavailable"}
