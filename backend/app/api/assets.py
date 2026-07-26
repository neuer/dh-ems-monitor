from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Protocol

from sqlalchemy import text


Granularity = Literal["auto", "raw", "5m", "1h"]
ResolvedGranularity = Literal["raw", "5m", "1h"]


class InvalidAssetQueryError(ValueError):
    """An asset or series query is outside the supported safe bounds."""


class ResourceNotFoundError(LookupError):
    """An active device or point does not exist."""


class AssetDataError(RuntimeError):
    """Stored asset state violates the internal read contract."""


@dataclass(frozen=True, slots=True)
class DeviceQuery:
    q: str | None = None
    space_id: str | None = None
    device_type: str | None = None
    comm_status: int | None = None
    page: int = 1
    page_size: int = 20


class AssetRepository(Protocol):
    async def list_spaces(self) -> tuple[dict[str, Any], ...]: ...

    async def list_devices(
        self,
        query: DeviceQuery,
        *,
        stale_ids: set[str],
    ) -> tuple[
        int,
        tuple[dict[str, Any], ...],
        dict[str, int],
    ]: ...

    async def get_device(
        self,
        resource_id: str,
    ) -> dict[str, Any] | None: ...

    async def list_points(
        self,
        device_id: str,
    ) -> tuple[dict[str, Any], ...]: ...

    async def get_point(
        self,
        resource_id: str,
    ) -> dict[str, Any] | None: ...

    async def list_values(
        self,
        *,
        point_id: str,
        start: datetime,
        end: datetime,
        granularity: ResolvedGranularity,
        recent_cutoff: datetime,
    ) -> tuple[dict[str, Any], ...]: ...


class DatabaseProvider(Protocol):
    def session(self) -> Any: ...


class DatabaseAssetRepository:
    """Read active assets and bounded time-series slices from PostgreSQL."""

    _DEVICE_FIELDS = """
      d.resource_id, d.name, d.device_type, d.parent_id, d.location,
      d.comm_status, d.last_seen, d.is_deleted,
      (
        SELECT log.time
        FROM device_status_log AS log
        WHERE log.device_id = d.resource_id
        ORDER BY log.time DESC
        LIMIT 1
      ) AS comm_since,
      (
        SELECT count(*)::integer
        FROM points AS p
        WHERE p.parent_id = d.resource_id
          AND NOT p.is_deleted
      ) AS point_count,
      (
        SELECT count(*)::integer
        FROM alarms AS a
        WHERE a.occurred
          AND NOT a.recovered
          AND NOT a.manual_closed
          AND (
            (
              a.resource_kind = 'device'
              AND a.resource_id = d.resource_id
            )
            OR (
              a.resource_kind = 'point'
              AND a.resource_id IN (
                SELECT p.resource_id
                FROM points AS p
                WHERE p.parent_id = d.resource_id
                  AND NOT p.is_deleted
              )
            )
          )
      ) AS active_alarms
    """

    def __init__(self, database: DatabaseProvider) -> None:
        self._database = database

    async def list_spaces(self) -> tuple[dict[str, Any], ...]:
        async with self._database.session() as session:
            result = await session.execute(
                text(
                    """
                    SELECT
                      s.resource_id, s.name, s.space_type, s.parent_id,
                      count(d.resource_id)::integer
                        AS direct_device_count
                    FROM spaces AS s
                    LEFT JOIN devices AS d
                      ON d.parent_id = s.resource_id
                     AND NOT d.is_deleted
                    WHERE NOT s.is_deleted
                    GROUP BY
                      s.resource_id, s.name, s.space_type, s.parent_id
                    ORDER BY s.space_type, s.name, s.resource_id
                    """
                )
            )
        return tuple(dict(row) for row in result.mappings().all())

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
        prefix = ""
        conditions = ["NOT d.is_deleted"]
        params: dict[str, Any] = {
            "stale_ids": sorted(stale_ids),
            "limit": query.page_size,
            "offset": (query.page - 1) * query.page_size,
        }
        if query.space_id is not None:
            prefix = """
            WITH RECURSIVE descendant_spaces(resource_id) AS (
              SELECT resource_id
              FROM spaces
              WHERE resource_id = :space_id
                AND NOT is_deleted
              UNION
              SELECT child.resource_id
              FROM spaces AS child
              JOIN descendant_spaces AS parent
                ON child.parent_id = parent.resource_id
              WHERE NOT child.is_deleted
            )
            """
            conditions.append(
                "d.parent_id IN "
                "(SELECT resource_id FROM descendant_spaces)"
            )
            params["space_id"] = query.space_id
        if query.q is not None:
            conditions.append(
                "(d.name ILIKE :query ESCAPE '\\' "
                "OR d.resource_id ILIKE :query ESCAPE '\\')"
            )
            params["query"] = f"%{_escape_like(query.q)}%"
        if query.device_type is not None:
            conditions.append("d.device_type = :device_type")
            params["device_type"] = query.device_type
        if query.comm_status == 0:
            conditions.append(
                "(d.comm_status = 0 OR d.resource_id = "
                "ANY(CAST(:stale_ids AS text[])))"
            )
        elif query.comm_status == 1:
            conditions.append(
                "(d.comm_status = 1 AND NOT (d.resource_id = "
                "ANY(CAST(:stale_ids AS text[]))))"
            )
        where = " AND ".join(conditions)
        summary_prefix = f"{prefix.rstrip()}," if prefix else "WITH"
        async with self._database.session() as session:
            summary_result = await session.execute(
                text(
                    f"""
                    {summary_prefix}
                    filtered_devices AS (
                      SELECT d.resource_id, d.comm_status
                      FROM devices AS d
                      WHERE {where}
                    )
                    SELECT
                      count(*)::integer AS total,
                      count(*) FILTER (
                        WHERE d.comm_status = 1
                          AND NOT (
                            d.resource_id =
                            ANY(CAST(:stale_ids AS text[]))
                          )
                      )::integer AS online,
                      count(*) FILTER (
                        WHERE d.comm_status IS NULL
                           OR d.comm_status NOT IN (0, 1)
                      )::integer AS invalid_status,
                      (
                        SELECT count(*)::integer
                        FROM points AS p
                        JOIN filtered_devices AS point_devices
                          ON point_devices.resource_id = p.parent_id
                        WHERE NOT p.is_deleted
                      ) AS point_count,
                      (
                        SELECT count(*)::integer
                        FROM alarms AS a
                        WHERE a.occurred
                          AND NOT a.recovered
                          AND NOT a.manual_closed
                          AND (
                            (
                              a.resource_kind = 'device'
                              AND a.resource_id IN (
                                SELECT resource_id
                                FROM filtered_devices
                              )
                            )
                            OR (
                              a.resource_kind = 'point'
                              AND a.resource_id IN (
                                SELECT p.resource_id
                                FROM points AS p
                                JOIN filtered_devices AS alarm_devices
                                  ON alarm_devices.resource_id = p.parent_id
                                WHERE NOT p.is_deleted
                              )
                            )
                          )
                      ) AS active_alarms
                    FROM filtered_devices AS d
                    """
                ),
                params,
            )
            rows_result = await session.execute(
                text(
                    f"""
                    {prefix}
                    SELECT {self._DEVICE_FIELDS}
                    FROM devices AS d
                    WHERE {where}
                    ORDER BY d.name, d.resource_id
                    LIMIT :limit OFFSET :offset
                    """
                ),
                params,
            )
        summary_row = dict(summary_result.mappings().one())
        total = _stored_count(
            summary_row.get("total"),
            field="device total",
        )
        if _stored_count(
            summary_row.get("invalid_status"),
            field="invalid device status count",
        ):
            raise AssetDataError("invalid device communication status")
        summary = {
            field: _stored_count(
                summary_row.get(field),
                field=f"device summary {field}",
            )
            for field in ("online", "point_count", "active_alarms")
        }
        if summary["online"] > total:
            raise AssetDataError("invalid device summary online count")
        return (
            total,
            tuple(
                dict(row) for row in rows_result.mappings().all()
            ),
            summary,
        )

    async def get_device(
        self,
        resource_id: str,
    ) -> dict[str, Any] | None:
        async with self._database.session() as session:
            result = await session.execute(
                text(
                    f"""
                    SELECT {self._DEVICE_FIELDS}
                    FROM devices AS d
                    WHERE d.resource_id = :resource_id
                      AND NOT d.is_deleted
                    """
                ),
                {"resource_id": resource_id},
            )
        row = result.mappings().one_or_none()
        return None if row is None else dict(row)

    async def list_points(
        self,
        device_id: str,
    ) -> tuple[dict[str, Any], ...]:
        async with self._database.session() as session:
            result = await session.execute(
                text(
                    """
                    SELECT
                      resource_id, name, spot_type, unit, mapper, access,
                      event_rules_raw, filter_raw, parent_id
                    FROM points
                    WHERE parent_id = :device_id
                      AND NOT is_deleted
                    ORDER BY name, resource_id
                    """
                ),
                {"device_id": device_id},
            )
        return tuple(dict(row) for row in result.mappings().all())

    async def get_point(
        self,
        resource_id: str,
    ) -> dict[str, Any] | None:
        async with self._database.session() as session:
            result = await session.execute(
                text(
                    """
                    SELECT resource_id, unit
                    FROM points
                    WHERE resource_id = :resource_id
                      AND NOT is_deleted
                    """
                ),
                {"resource_id": resource_id},
            )
        row = result.mappings().one_or_none()
        return None if row is None else dict(row)

    async def list_values(
        self,
        *,
        point_id: str,
        start: datetime,
        end: datetime,
        granularity: ResolvedGranularity,
        recent_cutoff: datetime,
    ) -> tuple[dict[str, Any], ...]:
        params = {
            "point_id": point_id,
            "start": start,
            "end": end,
        }
        if granularity == "raw":
            statement = text(
                """
                SELECT
                  time, value, NULL::double precision AS min_v,
                  NULL::double precision AS max_v,
                  NULL::double precision AS last_v, source
                FROM point_values
                WHERE point_id = :point_id
                  AND time >= :start
                  AND time < :end
                ORDER BY time
                """
            )
        else:
            interval = "5 minutes" if granularity == "5m" else "1 hour"
            aggregate = "cagg_5m" if granularity == "5m" else "cagg_1h"
            bucket_size = (
                timedelta(minutes=5)
                if granularity == "5m"
                else timedelta(hours=1)
            )
            start_bucket = _bucket_floor(start, granularity)
            first_full_bucket = (
                start
                if start == start_bucket
                else start_bucket + bucket_size
            )
            params.update(
                {
                    "first_full_bucket": first_full_bucket,
                    "complete_end": _bucket_floor(
                        end,
                        granularity,
                    ),
                    "recent_bucket": _bucket_floor(
                        recent_cutoff,
                        granularity,
                    ),
                }
            )
            statement = text(
                f"""
                WITH combined AS (
                  SELECT
                    bucket AS time, avg_v AS value, min_v, max_v,
                    last_v, NULL::text AS source
                  FROM {aggregate}
                  WHERE point_id = :point_id
                    AND bucket >= :first_full_bucket
                    AND bucket < :complete_end
                    AND bucket < :recent_bucket
                  UNION ALL
                  SELECT
                    time_bucket('{interval}', time) AS time,
                    avg(value) AS value, min(value) AS min_v,
                    max(value) AS max_v, last(value, time) AS last_v,
                    NULL::text AS source
                  FROM point_values
                  WHERE point_id = :point_id
                    AND time >= :start
                    AND time < :end
                    AND NOT (
                      time >= :first_full_bucket
                      AND time < :complete_end
                      AND time < :recent_bucket
                    )
                  GROUP BY time_bucket('{interval}', time)
                )
                SELECT time, value, min_v, max_v, last_v, source
                FROM combined
                ORDER BY time
                """
            )
        async with self._database.session() as session:
            result = await session.execute(statement, params)
        return tuple(dict(row) for row in result.mappings().all())


class AssetQueryService:
    def __init__(
        self,
        *,
        repository: AssetRepository,
        redis: Any,
        wall_clock: Callable[[], datetime] = (
            lambda: datetime.now(UTC)
        ),
    ) -> None:
        self._repository = repository
        self._redis = redis
        self._wall_clock = wall_clock

    async def spaces_tree(self) -> list[dict[str, Any]]:
        rows = await self._repository.list_spaces()
        nodes: dict[str, dict[str, Any]] = {}
        parent_by_id: dict[str, str | None] = {}
        for row in rows:
            resource_id = _stored_resource_id(
                row.get("resource_id")
            )
            if resource_id in nodes:
                raise RuntimeError("duplicate space resource")
            parent_id = _stored_optional_resource_id(
                row.get("parent_id")
            )
            nodes[resource_id] = {
                "resource_id": resource_id,
                "name": _required_text(row.get("name")),
                "space_type": int(row.get("space_type", -1)),
                "device_count": int(
                    row.get("direct_device_count", 0)
                ),
                "children": [],
            }
            parent_by_id[resource_id] = parent_id
        _break_parent_cycles(parent_by_id, set(nodes))
        roots: list[dict[str, Any]] = []
        for resource_id, node in nodes.items():
            parent_id = parent_by_id[resource_id]
            if parent_id is None or parent_id not in nodes:
                roots.append(node)
            else:
                nodes[parent_id]["children"].append(node)
        for node in nodes.values():
            node["children"].sort(key=_space_sort_key)
        roots.sort(key=_space_sort_key)
        for root in roots:
            _sum_device_counts(root)
        return roots

    async def devices(
        self,
        *,
        q: str | None = None,
        space_id: str | None = None,
        device_type: str | None = None,
        comm_status: int | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]:
        query = DeviceQuery(
            q=_optional_filter(q, 128),
            space_id=_optional_resource_id(space_id),
            device_type=_optional_filter(device_type, 128),
            comm_status=_comm_status(comm_status),
            page=_bounded_int(page, 1, 1_000_000),
            page_size=_bounded_int(page_size, 1, 200),
        )
        stale_ids = await self._stale_ids()
        total, rows, summary = await self._repository.list_devices(
            query,
            stale_ids=stale_ids,
        )
        online = _stored_count(
            summary.get("online"),
            field="device summary online",
        )
        if online > total:
            raise AssetDataError("invalid device summary online count")
        return {
            "total": int(total),
            "page": query.page,
            "page_size": query.page_size,
            "summary": {
                "devices": int(total),
                "online": online,
                "offline": int(total) - online,
                "point_count": _stored_count(
                    summary.get("point_count"),
                    field="device summary point count",
                ),
                "active_alarms": _stored_count(
                    summary.get("active_alarms"),
                    field="device summary active alarms",
                ),
            },
            "items": [
                _device_payload(row, stale_ids)
                for row in rows
            ],
        }

    async def device(self, resource_id: str) -> dict[str, Any]:
        normalized = _resource_id(resource_id)
        row = await self._repository.get_device(normalized)
        if row is None:
            raise ResourceNotFoundError
        return _device_payload(row, await self._stale_ids())

    async def device_points(
        self,
        resource_id: str,
    ) -> list[dict[str, Any]]:
        device_id = _resource_id(resource_id)
        if await self._repository.get_device(device_id) is None:
            raise ResourceNotFoundError
        rows = await self._repository.list_points(device_id)
        point_ids = [
            _stored_resource_id(row.get("resource_id"))
            for row in rows
        ]
        cached = (
            []
            if not point_ids
            else await self._redis.hmget(
                "dcm:realtime:points",
                point_ids,
            )
        )
        return [
            _point_payload(row, realtime)
            for row, realtime in zip(rows, cached, strict=True)
        ]

    async def point_values(
        self,
        resource_id: str,
        *,
        start: datetime,
        end: datetime,
        granularity: Granularity = "auto",
    ) -> dict[str, Any]:
        point_id = _resource_id(resource_id)
        start_utc = _aware_utc(start)
        end_utc = _aware_utc(end)
        if end_utc <= start_utc:
            raise InvalidAssetQueryError("invalid time window")
        span = end_utc - start_utc
        now = _aware_utc(self._wall_clock())
        aggregate_cutoff = now - timedelta(days=365)
        raw_cutoff = now - timedelta(days=90)
        if start_utc < aggregate_cutoff:
            raise InvalidAssetQueryError(
                "time window is outside retention"
            )
        resolved = select_granularity(granularity, span)
        if (
            granularity == "auto"
            and resolved == "raw"
            and start_utc < raw_cutoff
        ):
            resolved = "5m"
        if (
            span > timedelta(days=365)
            or resolved == "raw"
            and span > timedelta(hours=24)
            or resolved == "raw"
            and start_utc < raw_cutoff
            or resolved == "5m"
            and span > timedelta(days=90)
        ):
            raise InvalidAssetQueryError("time window is too large")
        if resolved != "raw":
            start_bucket = _bucket_floor(start_utc, resolved)
            end_bucket = _bucket_floor(end_utc, resolved)
            if (
                start_utc != start_bucket
                and start_utc < raw_cutoff
                or end_utc != end_bucket
                and end_bucket < raw_cutoff
            ):
                raise InvalidAssetQueryError(
                    "old aggregate windows require aligned boundaries"
                )
        point = await self._repository.get_point(point_id)
        if point is None:
            raise ResourceNotFoundError
        rows = await self._repository.list_values(
            point_id=point_id,
            start=start_utc,
            end=end_utc,
            granularity=resolved,
            recent_cutoff=now - timedelta(hours=1),
        )
        values = []
        for row in rows:
            payload = _series_point(row)
            if payload is not None:
                values.append(payload)
        return {
            "point_id": point_id,
            "unit": _optional_text(point.get("unit")),
            "granularity": resolved,
            "points": values,
        }

    async def _stale_ids(self) -> set[str]:
        values = await self._redis.smembers(
            "dcm:devices:data-stale"
        )
        try:
            return {
                _resource_id(_redis_text(value)) for value in values
            }
        except (
            InvalidAssetQueryError,
            UnicodeDecodeError,
        ) as exc:
            raise RuntimeError(
                "invalid device staleness state"
            ) from exc


def select_granularity(
    requested: str,
    span: timedelta,
) -> ResolvedGranularity:
    if span <= timedelta(0):
        raise InvalidAssetQueryError("invalid time window")
    if requested == "auto":
        if span <= timedelta(hours=24):
            return "raw"
        if span <= timedelta(days=90):
            return "5m"
        return "1h"
    if requested not in {"raw", "5m", "1h"}:
        raise InvalidAssetQueryError("invalid granularity")
    return requested


def parse_event_rule(raw: str) -> dict[str, str]:
    if not isinstance(raw, str):
        return {"_raw": ""}
    parsed: dict[str, str] = {}
    malformed = False
    for fragment in raw.split(";"):
        if not fragment:
            continue
        key, separator, value = fragment.partition("=")
        normalized_key = key.strip()
        if (
            not separator
            or not normalized_key
            or normalized_key in parsed
        ):
            malformed = True
            continue
        parsed[normalized_key] = value
    if malformed or not parsed:
        parsed["_raw"] = raw
    return parsed


def _break_parent_cycles(
    parent_by_id: dict[str, str | None],
    known_ids: set[str],
) -> None:
    checked: set[str] = set()
    for start in sorted(known_ids):
        if start in checked:
            continue
        path: list[str] = []
        positions: dict[str, int] = {}
        current: str | None = start
        while current in known_ids and current not in checked:
            if current in positions:
                cycle = path[positions[current] :]
                parent_by_id[min(cycle)] = None
                break
            positions[current] = len(path)
            path.append(current)
            current = parent_by_id[current]
        checked.update(path)


def _sum_device_counts(node: dict[str, Any]) -> int:
    count = int(node["device_count"])
    for child in node["children"]:
        count += _sum_device_counts(child)
    node["device_count"] = count
    return count


def _space_sort_key(node: Mapping[str, Any]) -> tuple[int, str, str]:
    return (
        int(node["space_type"]),
        str(node["name"]).casefold(),
        str(node["resource_id"]),
    )


def _device_payload(
    row: Mapping[str, Any],
    stale_ids: set[str],
) -> dict[str, Any]:
    resource_id = _stored_resource_id(row.get("resource_id"))
    raw_status = row.get("comm_status")
    if (
        isinstance(raw_status, bool)
        or not isinstance(raw_status, int)
        or raw_status not in {0, 1}
    ):
        raise RuntimeError("invalid device communication status")
    database_status = raw_status
    data_stale = resource_id in stale_ids
    effective_status = 0 if data_stale else database_status
    comm_since = row.get("comm_since")
    if data_stale and database_status == 1:
        comm_since = row.get("last_seen")
    return {
        "resource_id": resource_id,
        "name": _required_text(row.get("name")),
        "device_type": _optional_text(row.get("device_type")),
        "parent_id": _stored_optional_resource_id(
            row.get("parent_id")
        ),
        "location": _optional_text(row.get("location")),
        "comm_status": effective_status,
        "data_stale": data_stale,
        "comm_since": _optional_iso(comm_since),
        "last_seen": _optional_iso(row.get("last_seen")),
        "active_alarms": int(row.get("active_alarms", 0)),
        "point_count": int(row.get("point_count", 0)),
        "is_deleted": bool(row.get("is_deleted", False)),
    }


def _point_payload(
    row: Mapping[str, Any],
    raw_realtime: object,
) -> dict[str, Any]:
    rules = row.get("event_rules_raw")
    if not isinstance(rules, (list, tuple)):
        rules = ()
    return {
        "resource_id": _stored_resource_id(
            row.get("resource_id")
        ),
        "name": _required_text(row.get("name")),
        "spot_type": (
            None
            if row.get("spot_type") is None
            else int(row["spot_type"])
        ),
        "unit": _optional_text(row.get("unit")),
        "mapper": _optional_text(row.get("mapper")),
        "access": _optional_text(row.get("access")) or "",
        "event_rules": [
            parse_event_rule(rule)
            for rule in rules
            if isinstance(rule, str) and rule
        ],
        "filter": _optional_text(row.get("filter_raw")),
        "parent_id": _stored_resource_id(row.get("parent_id")),
        "realtime": _realtime_payload(raw_realtime),
    }


def _realtime_payload(raw: object) -> dict[str, str] | None:
    try:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        payload = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(payload, Mapping):
            return None
        value = payload.get("value")
        save_time = payload.get("save_time")
        if (
            not isinstance(value, str)
            or not value
            or not math.isfinite(float(value))
            or isinstance(save_time, bool)
            or not isinstance(save_time, (int, float))
        ):
            return None
        saved_at = datetime.fromtimestamp(float(save_time), tz=UTC)
    except (
        json.JSONDecodeError,
        OverflowError,
        OSError,
        TypeError,
        UnicodeDecodeError,
        ValueError,
    ):
        return None
    return {"value": value, "save_time": _iso_utc(saved_at)}


def _series_point(
    row: Mapping[str, Any],
) -> dict[str, Any] | None:
    time = row.get("time")
    value = _finite_number(row.get("value"))
    if not isinstance(time, datetime) or value is None:
        return None
    minimum = _nullable_finite(row.get("min_v"))
    maximum = _nullable_finite(row.get("max_v"))
    last = _nullable_finite(row.get("last_v"))
    if any(
        raw is not None and parsed is None
        for raw, parsed in (
            (row.get("min_v"), minimum),
            (row.get("max_v"), maximum),
            (row.get("last_v"), last),
        )
    ):
        return None
    source = row.get("source")
    if source not in {"realtime", "backfill", "init"}:
        source = None
    return {
        "t": _iso_utc(_stored_datetime(time)),
        "v": value,
        "min": minimum,
        "max": maximum,
        "last": last,
        "src": source,
    }


def _finite_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _nullable_finite(value: object) -> float | None:
    return None if value is None else _finite_number(value)


def _comm_status(value: int | None) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or value not in {0, 1}:
        raise InvalidAssetQueryError("invalid communication status")
    return value


def _bounded_int(value: int, minimum: int, maximum: int) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not minimum <= value <= maximum
    ):
        raise InvalidAssetQueryError("integer is out of range")
    return value


def _stored_count(value: object, *, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise AssetDataError(f"invalid {field}")
    return value


def _resource_id(value: object) -> str:
    if not isinstance(value, str):
        raise InvalidAssetQueryError("invalid resource id")
    normalized = value.strip()
    if (
        not normalized
        or len(normalized) > 256
        or any(ord(character) < 32 for character in normalized)
    ):
        raise InvalidAssetQueryError("invalid resource id")
    return normalized


def _stored_resource_id(value: object) -> str:
    try:
        return _resource_id(value)
    except InvalidAssetQueryError as exc:
        raise AssetDataError("invalid stored resource id") from exc


def _stored_optional_resource_id(value: object) -> str | None:
    if value is None or value == "":
        return None
    return _stored_resource_id(value)


def _optional_resource_id(value: str | None) -> str | None:
    return None if value is None else _resource_id(value)


def _required_text(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise RuntimeError("invalid database text")
    return value


def _optional_text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _optional_filter(
    value: str | None,
    maximum: int,
) -> str | None:
    if value is None:
        return None
    normalized = value.strip()
    if not normalized:
        return None
    if (
        len(normalized) > maximum
        or any(ord(character) < 32 for character in normalized)
    ):
        raise InvalidAssetQueryError("invalid filter")
    return normalized


def _aware_utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise InvalidAssetQueryError("timezone-aware datetime required")
    return value.astimezone(UTC)


def _optional_iso(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, datetime):
        raise AssetDataError("invalid database timestamp")
    return _iso_utc(_stored_datetime(value))


def _stored_datetime(value: datetime) -> datetime:
    try:
        return _aware_utc(value)
    except InvalidAssetQueryError as exc:
        raise AssetDataError("invalid database timestamp") from exc


def _iso_utc(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _escape_like(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace("%", "\\%")
        .replace("_", "\\_")
    )


def _bucket_floor(
    value: datetime,
    granularity: ResolvedGranularity,
) -> datetime:
    normalized = _aware_utc(value)
    if granularity == "5m":
        return normalized.replace(
            minute=(normalized.minute // 5) * 5,
            second=0,
            microsecond=0,
        )
    if granularity == "1h":
        return normalized.replace(
            minute=0,
            second=0,
            microsecond=0,
        )
    raise InvalidAssetQueryError("raw has no aggregate bucket")


def _redis_text(value: object) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8")
    if not isinstance(value, str):
        raise InvalidAssetQueryError("invalid stale device id")
    return value
