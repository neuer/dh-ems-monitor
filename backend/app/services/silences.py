from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any, Literal, Protocol
from zoneinfo import ZoneInfo

from sqlalchemy import text

from app.api.alarms import AlarmEventPublisher, AlarmMutation
from app.services.notification_state import cancel_pending_reminders
from app.services.ws_outbox import enqueue_event

LOGGER = logging.getLogger(__name__)

SHANGHAI = ZoneInfo("Asia/Shanghai")
QUICK_DURATIONS = frozenset({30, 120, 480, 1_440})
_SCOPE_TYPES = frozenset({"space", "device", "point"})
_WINDOW_TYPES = frozenset({"once", "daily", "weekly"})
_LIST_STATES = frozenset({"active", "expired", "all"})
_TIME_PATTERN = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")


class InvalidSilenceRuleError(ValueError):
    """A silence definition is outside the supported platform contract."""


class SilenceRuleNotFoundError(LookupError):
    """A silence rule does not exist."""


class SilenceScopeNotFoundError(LookupError):
    """The requested active platform scope does not exist."""


class SilenceDataError(RuntimeError):
    """Stored silence data violates the internal contract."""


@dataclass(frozen=True, slots=True)
class SilenceRuleDraft:
    scope_type: Literal["space", "device", "point"]
    scope_id: str
    include_children: bool
    window_type: Literal["once", "daily", "weekly"]
    once_start: datetime | None
    once_end: datetime | None
    daily_start: time | None
    daily_end: time | None
    weekdays: tuple[int, ...]
    levels: tuple[int, ...]
    reason: str
    quick: bool
    enabled: bool


@dataclass(frozen=True, slots=True)
class SilenceScope:
    resource_kind: str
    resource_id: str
    device_id: str | None
    space_ids: tuple[str, ...]


class SilenceRepository(Protocol):
    async def list_rules(
        self,
        *,
        state: str,
        now: datetime,
    ) -> tuple[dict[str, Any], ...]: ...

    async def create(
        self,
        draft: SilenceRuleDraft,
        *,
        username: str,
        client_ip: str,
        occurred_at: datetime,
    ) -> dict[str, Any]: ...

    async def update(
        self,
        rule_id: int,
        draft: SilenceRuleDraft,
        *,
        username: str,
        client_ip: str,
        occurred_at: datetime,
    ) -> dict[str, Any]: ...

    async def delete(
        self,
        rule_id: int,
        *,
        username: str,
        client_ip: str,
        occurred_at: datetime,
    ) -> None: ...

    async def quick(
        self,
        draft: SilenceRuleDraft,
        *,
        username: str,
        client_ip: str,
        occurred_at: datetime,
    ) -> tuple[dict[str, Any], tuple[AlarmMutation, ...]]: ...

    async def scope_options(
        self,
        *,
        scope_type: str,
        q: str,
        limit: int,
    ) -> tuple[dict[str, str], ...]: ...


class DatabaseProvider(Protocol):
    def session(self) -> Any: ...


class SilenceMatcher(Protocol):
    async def match(
        self,
        session: Any,
        *,
        resource_kind: str,
        resource_id: str,
        level: int,
        occurred_at: datetime,
    ) -> int | None: ...


_RULE_FIELDS = """
  sr.id, sr.scope_type, sr.scope_id,
  CASE sr.scope_type
    WHEN 'space' THEN s.name
    WHEN 'device' THEN d.name
    WHEN 'point' THEN CONCAT(pd.name, ' / ', p.name)
  END AS scope_name,
  sr.include_children, sr.window_type, sr.once_start, sr.once_end,
  sr.daily_start, sr.daily_end, sr.weekdays, sr.levels, sr.reason,
  sr.quick, sr.enabled, sr.created_by, sr.created_at,
  sr.updated_by, sr.updated_at
"""

_RULE_JOINS = """
LEFT JOIN spaces AS s
  ON sr.scope_type = 'space' AND s.resource_id = sr.scope_id
LEFT JOIN devices AS d
  ON sr.scope_type = 'device' AND d.resource_id = sr.scope_id
LEFT JOIN points AS p
  ON sr.scope_type = 'point' AND p.resource_id = sr.scope_id
LEFT JOIN devices AS pd
  ON sr.scope_type = 'point' AND pd.resource_id = p.parent_id
"""


class DatabaseSilenceRepository:
    def __init__(self, database: DatabaseProvider) -> None:
        self._database = database

    async def list_rules(
        self,
        *,
        state: str,
        now: datetime,
    ) -> tuple[dict[str, Any], ...]:
        condition = {
            "all": "true",
            "active": (
                "sr.enabled AND "
                "(sr.window_type <> 'once' OR sr.once_end > :now)"
            ),
            "expired": (
                "sr.window_type = 'once' AND sr.once_end <= :now"
            ),
        }[state]
        async with self._database.session() as session:
            result = await session.execute(
                text(
                    f"""
                    SELECT {_RULE_FIELDS}
                    FROM silence_rules AS sr
                    {_RULE_JOINS}
                    WHERE {condition}
                    ORDER BY sr.enabled DESC, sr.quick DESC,
                             sr.created_at DESC, sr.id DESC
                    LIMIT 1000
                    """
                ),
                {"now": now},
            )
            return tuple(dict(row) for row in result.mappings().all())

    async def create(
        self,
        draft: SilenceRuleDraft,
        *,
        username: str,
        client_ip: str,
        occurred_at: datetime,
    ) -> dict[str, Any]:
        async with self._database.session() as session:
            await self._require_scope(session, draft.scope_type, draft.scope_id)
            rule_id = await self._insert_rule(
                session,
                draft,
                username=username,
                occurred_at=occurred_at,
            )
            row = await self._rule_for_update(session, rule_id)
            await self._audit(
                session,
                action="silence_create",
                rule_id=rule_id,
                username=username,
                client_ip=client_ip,
                occurred_at=occurred_at,
                before=None,
                after=row,
            )
            await session.commit()
            return row

    async def update(
        self,
        rule_id: int,
        draft: SilenceRuleDraft,
        *,
        username: str,
        client_ip: str,
        occurred_at: datetime,
    ) -> dict[str, Any]:
        async with self._database.session() as session:
            before = await self._rule_for_update(session, rule_id)
            await self._require_scope(session, draft.scope_type, draft.scope_id)
            await session.execute(
                text(
                    """
                    UPDATE silence_rules
                    SET scope_type = :scope_type,
                        scope_id = :scope_id,
                        include_children = :include_children,
                        window_type = :window_type,
                        once_start = :once_start,
                        once_end = :once_end,
                        daily_start = :daily_start,
                        daily_end = :daily_end,
                        weekdays = CAST(:weekdays AS smallint[]),
                        levels = CAST(:levels AS smallint[]),
                        reason = :reason,
                        enabled = :enabled,
                        updated_by = :updated_by,
                        updated_at = :updated_at
                    WHERE id = :rule_id
                    """
                ),
                {
                    **_draft_params(draft),
                    "rule_id": rule_id,
                    "updated_by": username,
                    "updated_at": occurred_at,
                },
            )
            after = await self._read_rule(session, rule_id)
            if after is None:
                raise SilenceRuleNotFoundError
            await self._audit(
                session,
                action="silence_update",
                rule_id=rule_id,
                username=username,
                client_ip=client_ip,
                occurred_at=occurred_at,
                before=before,
                after=after,
            )
            await session.commit()
            return after

    async def delete(
        self,
        rule_id: int,
        *,
        username: str,
        client_ip: str,
        occurred_at: datetime,
    ) -> None:
        async with self._database.session() as session:
            before = await self._rule_for_update(session, rule_id)
            await session.execute(
                text("DELETE FROM silence_rules WHERE id = :rule_id"),
                {"rule_id": rule_id},
            )
            await self._audit(
                session,
                action="silence_delete",
                rule_id=rule_id,
                username=username,
                client_ip=client_ip,
                occurred_at=occurred_at,
                before=before,
                after=None,
            )
            await session.commit()

    async def quick(
        self,
        draft: SilenceRuleDraft,
        *,
        username: str,
        client_ip: str,
        occurred_at: datetime,
    ) -> tuple[dict[str, Any], tuple[AlarmMutation, ...]]:
        async with self._database.session() as session:
            await self._require_scope(session, "point", draft.scope_id)
            rule_id = await self._insert_rule(
                session,
                draft,
                username=username,
                occurred_at=occurred_at,
            )
            row = await self._rule_for_update(session, rule_id)
            updated_result = await session.execute(
                text(
                    """
                    UPDATE alarms
                    SET silenced = true,
                        silence_rule_id = :rule_id,
                        updated_at = :occurred_at
                    WHERE resource_kind = 'point'
                      AND resource_id = :point_id
                      AND occurred
                      AND NOT recovered
                      AND NOT manual_closed
                      AND NOT silenced
                    RETURNING guid
                    """
                ),
                {
                    "rule_id": rule_id,
                    "point_id": draft.scope_id,
                    "occurred_at": occurred_at,
                },
            )
            guids = sorted(
                str(item["guid"])
                for item in updated_result.mappings().all()
            )
            if guids:
                await cancel_pending_reminders(
                    session,
                    alarm_guids=guids,
                    now=occurred_at,
                    detail="alarm_silenced",
                )
            await self._audit(
                session,
                action="silence_create",
                rule_id=rule_id,
                username=username,
                client_ip=client_ip,
                occurred_at=occurred_at,
                before=None,
                after=row,
            )
            mutations = tuple(
                AlarmMutation(
                    action="silence",
                    guid=guid,
                    data={
                        "guid": guid,
                        "silenced": True,
                        "silence_rule_id": rule_id,
                    },
                )
                for guid in guids
            )
            for mutation in mutations:
                await enqueue_event(
                    session,
                    channel="alarms",
                    event_type="update",
                    data=mutation.data,
                    now=occurred_at,
                )
            await session.commit()
            return row, mutations

    async def scope_options(
        self,
        *,
        scope_type: str,
        q: str,
        limit: int,
    ) -> tuple[dict[str, str], ...]:
        pattern = f"%{_escape_like(q)}%"
        statements = {
            "space": """
                SELECT resource_id AS id, name
                FROM spaces
                WHERE NOT is_deleted
                  AND (
                    resource_id ILIKE :query ESCAPE '\\'
                    OR name ILIKE :query ESCAPE '\\'
                  )
                ORDER BY name, resource_id
                LIMIT :limit
            """,
            "device": """
                SELECT resource_id AS id, name
                FROM devices
                WHERE NOT is_deleted
                  AND (
                    resource_id ILIKE :query ESCAPE '\\'
                    OR name ILIKE :query ESCAPE '\\'
                  )
                ORDER BY name, resource_id
                LIMIT :limit
            """,
            "point": """
                SELECT p.resource_id AS id,
                       CONCAT(d.name, ' / ', p.name) AS name
                FROM points AS p
                JOIN devices AS d
                  ON d.resource_id = p.parent_id
                 AND NOT d.is_deleted
                WHERE NOT p.is_deleted
                  AND (
                    p.resource_id ILIKE :query ESCAPE '\\'
                    OR p.name ILIKE :query ESCAPE '\\'
                    OR d.name ILIKE :query ESCAPE '\\'
                  )
                ORDER BY d.name, p.name, p.resource_id
                LIMIT :limit
            """,
        }
        async with self._database.session() as session:
            result = await session.execute(
                text(statements[scope_type]),
                {"query": pattern, "limit": limit},
            )
            return tuple(
                {"id": str(row["id"]), "name": str(row["name"])}
                for row in result.mappings().all()
            )

    async def _insert_rule(
        self,
        session: Any,
        draft: SilenceRuleDraft,
        *,
        username: str,
        occurred_at: datetime,
    ) -> int:
        result = await session.execute(
            text(
                """
                INSERT INTO silence_rules (
                  scope_type, scope_id, include_children, window_type,
                  once_start, once_end, daily_start, daily_end,
                  weekdays, levels, reason, quick, enabled,
                  created_by, created_at, updated_by, updated_at
                )
                VALUES (
                  :scope_type, :scope_id, :include_children, :window_type,
                  :once_start, :once_end, :daily_start, :daily_end,
                  CAST(:weekdays AS smallint[]),
                  CAST(:levels AS smallint[]),
                  :reason, :quick, :enabled,
                  :created_by, :created_at, :updated_by, :updated_at
                )
                RETURNING id
                """
            ),
            {
                **_draft_params(draft),
                "created_by": username,
                "created_at": occurred_at,
                "updated_by": username,
                "updated_at": occurred_at,
            },
        )
        rule_id = result.scalar_one()
        if isinstance(rule_id, bool) or not isinstance(rule_id, int):
            raise SilenceDataError("invalid silence rule identifier")
        return rule_id

    async def _rule_for_update(
        self,
        session: Any,
        rule_id: int,
    ) -> dict[str, Any]:
        locked = await session.execute(
            text(
                "SELECT id FROM silence_rules "
                "WHERE id = :rule_id FOR UPDATE"
            ),
            {"rule_id": rule_id},
        )
        if locked.scalar_one_or_none() is None:
            raise SilenceRuleNotFoundError
        row = await self._read_rule(session, rule_id)
        if row is None:
            raise SilenceRuleNotFoundError
        return row

    async def _read_rule(
        self,
        session: Any,
        rule_id: int,
    ) -> dict[str, Any] | None:
        result = await session.execute(
            text(
                f"""
                SELECT {_RULE_FIELDS}
                FROM silence_rules AS sr
                {_RULE_JOINS}
                WHERE sr.id = :rule_id
                """
            ),
            {"rule_id": rule_id},
        )
        row = result.mappings().one_or_none()
        return None if row is None else dict(row)

    async def _require_scope(
        self,
        session: Any,
        scope_type: str,
        scope_id: str,
    ) -> None:
        table = {
            "space": "spaces",
            "device": "devices",
            "point": "points",
        }[scope_type]
        result = await session.execute(
            text(
                f"""
                SELECT resource_id
                FROM {table}
                WHERE resource_id = :scope_id
                  AND NOT is_deleted
                """
            ),
            {"scope_id": scope_id},
        )
        if result.scalar_one_or_none() is None:
            raise SilenceScopeNotFoundError

    async def _audit(
        self,
        session: Any,
        *,
        action: str,
        rule_id: int,
        username: str,
        client_ip: str,
        occurred_at: datetime,
        before: Mapping[str, Any] | None,
        after: Mapping[str, Any] | None,
    ) -> None:
        await session.execute(
            text(
                """
                INSERT INTO audit_logs (
                  created_at, username, action, object_type, object_id,
                  before, after, client_ip
                )
                VALUES (
                  :created_at, :username, :action,
                  'silence_rule', :object_id,
                  CAST(:before AS jsonb), CAST(:after AS jsonb),
                  :client_ip
                )
                """
            ),
            {
                "created_at": occurred_at,
                "username": username,
                "action": action,
                "object_id": str(rule_id),
                "before": _audit_json(before),
                "after": _audit_json(after),
                "client_ip": client_ip,
            },
        )


class DatabaseSilenceMatcher:
    async def match(
        self,
        session: Any,
        *,
        resource_kind: str,
        resource_id: str,
        level: int,
        occurred_at: datetime,
    ) -> int | None:
        scope = await self._scope(
            session,
            resource_kind=resource_kind,
            resource_id=resource_id,
        )
        result = await session.execute(
            text(
                """
                SELECT id, scope_type, scope_id, include_children,
                       window_type, once_start, once_end,
                       daily_start, daily_end, weekdays,
                       levels, enabled, updated_at
                FROM silence_rules
                WHERE enabled
                  AND updated_at <= :occurred_at
                  AND (
                    cardinality(levels) = 0
                    OR :level = ANY(levels)
                  )
                ORDER BY quick DESC, id DESC
                LIMIT 1000
                """
            ),
            {
                "occurred_at": occurred_at,
                "level": level,
            },
        )
        for raw in result.mappings().all():
            row = dict(raw)
            try:
                if (
                    rule_scope_matches(row, scope)
                    and silence_window_matches(row, occurred_at)
                ):
                    rule_id = row.get("id")
                    if isinstance(rule_id, bool) or not isinstance(
                        rule_id,
                        int,
                    ):
                        raise ValueError("invalid silence rule id")
                    return rule_id
            except (SilenceDataError, TypeError, ValueError):
                LOGGER.warning(
                    "invalid enabled silence rule skipped: %s",
                    type(row.get("id")).__name__,
                )
        return None

    async def _scope(
        self,
        session: Any,
        *,
        resource_kind: str,
        resource_id: str,
    ) -> SilenceScope:
        device_id: str | None = None
        space_id: str | None = None
        if resource_kind == "point":
            result = await session.execute(
                text(
                    """
                    SELECT p.parent_id AS device_id,
                           d.parent_id AS space_id
                    FROM points AS p
                    LEFT JOIN devices AS d
                      ON d.resource_id = p.parent_id
                    WHERE p.resource_id = :resource_id
                    """
                ),
                {"resource_id": resource_id},
            )
            row = result.mappings().one_or_none()
            if row is not None:
                device_id = (
                    None
                    if row["device_id"] is None
                    else str(row["device_id"])
                )
                space_id = (
                    None
                    if row["space_id"] is None
                    else str(row["space_id"])
                )
        elif resource_kind == "device":
            device_id = resource_id
            result = await session.execute(
                text(
                    """
                    SELECT parent_id AS space_id
                    FROM devices
                    WHERE resource_id = :resource_id
                    """
                ),
                {"resource_id": resource_id},
            )
            row = result.mappings().one_or_none()
            if row is not None and row["space_id"] is not None:
                space_id = str(row["space_id"])
        elif resource_kind == "space":
            space_id = resource_id

        space_ids: tuple[str, ...] = ()
        if space_id is not None:
            result = await session.execute(
                text(
                    """
                    WITH RECURSIVE lineage AS (
                      SELECT resource_id, parent_id, 0 AS depth
                      FROM spaces
                      WHERE resource_id = :space_id
                      UNION ALL
                      SELECT parent.resource_id,
                             parent.parent_id,
                             child.depth + 1
                      FROM spaces AS parent
                      JOIN lineage AS child
                        ON parent.resource_id = child.parent_id
                      WHERE child.depth < 64
                    )
                    SELECT resource_id
                    FROM lineage
                    ORDER BY depth
                    """
                ),
                {"space_id": space_id},
            )
            space_ids = tuple(
                str(row["resource_id"])
                for row in result.mappings().all()
            )
        return SilenceScope(
            resource_kind=resource_kind,
            resource_id=resource_id,
            device_id=device_id,
            space_ids=space_ids,
        )


class SilenceRuleService:
    def __init__(
        self,
        *,
        repository: SilenceRepository,
        publisher: AlarmEventPublisher | None = None,
        wall_clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._repository = repository
        self._publisher = publisher
        self._wall_clock = wall_clock or (lambda: datetime.now(UTC))

    async def list(self, *, state: str = "active") -> list[dict[str, Any]]:
        normalized_state = _enum(
            state,
            field="state",
            values=_LIST_STATES,
        )
        now = _operation_time(self._wall_clock())
        rows = await self._repository.list_rules(
            state=normalized_state,
            now=now,
        )
        if len(rows) > 1000:
            raise SilenceDataError("too many silence rules")
        return [_serialize_rule(row, now=now) for row in rows]

    async def create(
        self,
        *,
        scope_type: str,
        scope_id: str,
        include_children: bool = True,
        window_type: str,
        once_start: datetime | None = None,
        once_end: datetime | None = None,
        daily_start: str | time | None = None,
        daily_end: str | time | None = None,
        weekdays: Iterable[int] | None = None,
        levels: Iterable[int] | None = None,
        reason: str,
        enabled: bool = True,
        username: str,
        client_ip: str,
    ) -> dict[str, Any]:
        now = _operation_time(self._wall_clock())
        draft = _draft(
            scope_type=scope_type,
            scope_id=scope_id,
            include_children=include_children,
            window_type=window_type,
            once_start=once_start,
            once_end=once_end,
            daily_start=daily_start,
            daily_end=daily_end,
            weekdays=weekdays,
            levels=levels,
            reason=reason,
            quick=False,
            enabled=enabled,
            now=now,
        )
        row = await self._repository.create(
            draft,
            username=_identity(username, "username", 128),
            client_ip=_identity(client_ip, "client_ip", 256),
            occurred_at=now,
        )
        return _serialize_rule(row, now=now)

    async def update(
        self,
        rule_id: int,
        **kwargs: Any,
    ) -> dict[str, Any]:
        normalized_id = _positive_id(rule_id)
        username = _identity(kwargs.pop("username"), "username", 128)
        client_ip = _identity(kwargs.pop("client_ip"), "client_ip", 256)
        now = _operation_time(self._wall_clock())
        draft = _draft(
            **kwargs,
            quick=False,
            require_future=False,
            now=now,
        )
        row = await self._repository.update(
            normalized_id,
            draft,
            username=username,
            client_ip=client_ip,
            occurred_at=now,
        )
        return _serialize_rule(row, now=now)

    async def delete(
        self,
        rule_id: int,
        *,
        username: str,
        client_ip: str,
    ) -> dict[str, bool]:
        now = _operation_time(self._wall_clock())
        await self._repository.delete(
            _positive_id(rule_id),
            username=_identity(username, "username", 128),
            client_ip=_identity(client_ip, "client_ip", 256),
            occurred_at=now,
        )
        return {"ok": True}

    async def quick(
        self,
        *,
        point_id: str,
        duration_min: int,
        reason: str,
        username: str,
        client_ip: str,
    ) -> dict[str, Any]:
        if (
            isinstance(duration_min, bool)
            or not isinstance(duration_min, int)
            or duration_min not in QUICK_DURATIONS
        ):
            raise InvalidSilenceRuleError("invalid duration_min")
        now = _operation_time(self._wall_clock())
        draft = _draft(
            scope_type="point",
            scope_id=point_id,
            include_children=False,
            window_type="once",
            once_start=now,
            once_end=now + timedelta(minutes=duration_min),
            daily_start=None,
            daily_end=None,
            weekdays=None,
            levels=None,
            reason=reason,
            quick=True,
            enabled=True,
            now=now,
        )
        row, mutations = await self._repository.quick(
            draft,
            username=_identity(username, "username", 128),
            client_ip=_identity(client_ip, "client_ip", 256),
            occurred_at=now,
        )
        for mutation in mutations:
            if (
                mutation.action != "silence"
                or mutation.data.get("silenced") is not True
            ):
                raise SilenceDataError("invalid quick silence mutation")
        await self._publish(mutations)
        return {
            "rule": _serialize_rule(row, now=now),
            "affected_alarm_count": len(mutations),
        }

    async def scope_options(
        self,
        *,
        scope_type: str,
        q: str = "",
        limit: int = 20,
    ) -> list[dict[str, str]]:
        normalized_scope = _enum(
            scope_type,
            field="scope_type",
            values=_SCOPE_TYPES,
        )
        normalized_query = _text(
            q,
            field="query",
            minimum=0,
            maximum=128,
        )
        if (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or not 1 <= limit <= 50
        ):
            raise InvalidSilenceRuleError("invalid limit")
        rows = await self._repository.scope_options(
            scope_type=normalized_scope,
            q=normalized_query,
            limit=limit,
        )
        if len(rows) > limit:
            raise SilenceDataError("invalid scope option count")
        result: list[dict[str, str]] = []
        for row in rows:
            result.append(
                {
                    "id": _stored_text(
                        row.get("id"),
                        field="scope option id",
                        maximum=256,
                    ),
                    "name": _stored_text(
                        row.get("name"),
                        field="scope option name",
                        maximum=512,
                    ),
                }
            )
        return result

    async def _publish(
        self,
        mutations: Iterable[AlarmMutation],
    ) -> None:
        """Nudge the outbox; durability comes from the in-transaction row."""
        if self._publisher is None or not list(mutations):
            return
        try:
            await self._publisher.flush()
        except Exception as exc:
            LOGGER.warning(
                "silence update outbox flush failed: %s",
                type(exc).__name__,
            )


def silence_window_matches(
    rule: Mapping[str, Any],
    occurred_at: datetime,
) -> bool:
    instant = _aware_utc_value(occurred_at)
    window_type = rule.get("window_type")
    if window_type == "once":
        start = _aware_utc_value(rule.get("once_start"))
        end = _aware_utc_value(rule.get("once_end"))
        return start <= instant < end

    local = instant.astimezone(SHANGHAI)
    start_time = _stored_time(rule.get("daily_start"))
    end_time = _stored_time(rule.get("daily_end"))
    current_time = local.time().replace(tzinfo=None)
    if start_time == end_time:
        raise ValueError("invalid recurring silence window")
    crosses_midnight = start_time > end_time
    if not crosses_midnight:
        time_matches = start_time <= current_time < end_time
        schedule_day = local.isoweekday()
    elif current_time >= start_time:
        time_matches = True
        schedule_day = local.isoweekday()
    elif current_time < end_time:
        time_matches = True
        schedule_day = (local - timedelta(days=1)).isoweekday()
    else:
        time_matches = False
        schedule_day = local.isoweekday()
    if not time_matches:
        return False
    if window_type == "daily":
        return True
    if window_type == "weekly":
        weekdays = _stored_ints(
            rule.get("weekdays"),
            field="weekdays",
            minimum=1,
            maximum=7,
            allow_empty=False,
        )
        return schedule_day in weekdays
    raise ValueError("invalid silence window type")


def rule_scope_matches(
    rule: Mapping[str, Any],
    scope: SilenceScope,
) -> bool:
    scope_type = rule.get("scope_type")
    scope_id = rule.get("scope_id")
    include_children = rule.get("include_children")
    if (
        scope_type not in _SCOPE_TYPES
        or not isinstance(scope_id, str)
        or not scope_id
        or not isinstance(include_children, bool)
    ):
        raise ValueError("invalid silence scope rule")
    if scope_type == scope.resource_kind and scope_id == scope.resource_id:
        return True
    if not include_children:
        return False
    if scope_type == "device":
        return scope_id == scope.device_id
    if scope_type == "space":
        return scope_id in scope.space_ids
    return False


def _draft(
    *,
    scope_type: str,
    scope_id: str,
    include_children: bool = True,
    window_type: str,
    once_start: datetime | None = None,
    once_end: datetime | None = None,
    daily_start: str | time | None = None,
    daily_end: str | time | None = None,
    weekdays: Iterable[int] | None = None,
    levels: Iterable[int] | None = None,
    reason: str,
    quick: bool,
    enabled: bool = True,
    require_future: bool = True,
    now: datetime,
) -> SilenceRuleDraft:
    normalized_scope = _enum(
        scope_type,
        field="scope_type",
        values=_SCOPE_TYPES,
    )
    normalized_scope_id = _text(
        scope_id,
        field="scope_id",
        minimum=1,
        maximum=256,
    )
    normalized_window = _enum(
        window_type,
        field="window_type",
        values=_WINDOW_TYPES,
    )
    if not isinstance(include_children, bool):
        raise InvalidSilenceRuleError("invalid include_children")
    if not isinstance(enabled, bool):
        raise InvalidSilenceRuleError("invalid enabled")
    if not isinstance(quick, bool):
        raise InvalidSilenceRuleError("invalid quick")
    normalized_reason = _text(
        reason,
        field="reason",
        minimum=2,
        maximum=512,
    )
    normalized_levels = _integers(
        levels,
        field="levels",
        minimum=1,
        maximum=5,
        allow_empty=True,
    )
    normalized_weekdays = _integers(
        weekdays,
        field="weekdays",
        minimum=1,
        maximum=7,
        allow_empty=True,
    )

    start: datetime | None = None
    end: datetime | None = None
    recurring_start: time | None = None
    recurring_end: time | None = None
    if normalized_window == "once":
        if (
            daily_start is not None
            or daily_end is not None
            or normalized_weekdays
        ):
            raise InvalidSilenceRuleError("invalid once fields")
        start = _aware_utc(once_start, field="once_start")
        end = _aware_utc(once_end, field="once_end")
        if end <= start or (require_future and end <= now):
            raise InvalidSilenceRuleError("invalid once window")
    else:
        if once_start is not None or once_end is not None:
            raise InvalidSilenceRuleError("invalid recurring fields")
        recurring_start = _clock_time(daily_start, field="daily_start")
        recurring_end = _clock_time(daily_end, field="daily_end")
        if recurring_start == recurring_end:
            raise InvalidSilenceRuleError("invalid recurring window")
        if normalized_window == "daily" and normalized_weekdays:
            raise InvalidSilenceRuleError("invalid daily weekdays")
        if normalized_window == "weekly" and not normalized_weekdays:
            raise InvalidSilenceRuleError("invalid weekly weekdays")
    return SilenceRuleDraft(
        scope_type=normalized_scope,
        scope_id=normalized_scope_id,
        include_children=include_children,
        window_type=normalized_window,
        once_start=start,
        once_end=end,
        daily_start=recurring_start,
        daily_end=recurring_end,
        weekdays=normalized_weekdays,
        levels=normalized_levels,
        reason=normalized_reason,
        quick=quick,
        enabled=enabled,
    )


def _serialize_rule(
    row: Mapping[str, Any],
    *,
    now: datetime,
) -> dict[str, Any]:
    rule_id = _stored_id(row.get("id"))
    scope_type = _stored_enum(
        row.get("scope_type"),
        field="scope_type",
        values=_SCOPE_TYPES,
    )
    scope_id = _stored_text(
        row.get("scope_id"),
        field="scope_id",
        maximum=256,
    )
    scope_name = _stored_text(
        row.get("scope_name"),
        field="scope_name",
        maximum=512,
    )
    include_children = _stored_bool(
        row.get("include_children"),
        field="include_children",
    )
    window_type = _stored_enum(
        row.get("window_type"),
        field="window_type",
        values=_WINDOW_TYPES,
    )
    once_start = row.get("once_start")
    once_end = row.get("once_end")
    daily_start = row.get("daily_start")
    daily_end = row.get("daily_end")
    weekdays = row.get("weekdays")
    if window_type == "once":
        normalized_once_start = _stored_datetime(
            once_start,
            field="once_start",
        )
        normalized_once_end = _stored_datetime(
            once_end,
            field="once_end",
        )
        if normalized_once_end <= normalized_once_start:
            raise SilenceDataError("invalid stored once window")
        normalized_daily_start = None
        normalized_daily_end = None
        normalized_weekdays: list[int] | None = None
    else:
        if once_start is not None or once_end is not None:
            raise SilenceDataError("invalid stored recurring rule")
        normalized_once_start = None
        normalized_once_end = None
        normalized_daily_start = _stored_time(
            daily_start,
        )
        normalized_daily_end = _stored_time(
            daily_end,
        )
        if normalized_daily_start == normalized_daily_end:
            raise SilenceDataError("invalid stored recurring window")
        values = _stored_ints(
            weekdays,
            field="weekdays",
            minimum=1,
            maximum=7,
            allow_empty=window_type == "daily",
        )
        if window_type == "daily" and values:
            raise SilenceDataError("invalid stored daily weekdays")
        if window_type == "weekly" and not values:
            raise SilenceDataError("invalid stored weekly weekdays")
        normalized_weekdays = list(values) if values else None
    levels = _stored_ints(
        row.get("levels"),
        field="levels",
        minimum=1,
        maximum=5,
        allow_empty=True,
    )
    enabled = _stored_bool(row.get("enabled"), field="enabled")
    rule_for_match = {
        "window_type": window_type,
        "once_start": normalized_once_start,
        "once_end": normalized_once_end,
        "daily_start": normalized_daily_start,
        "daily_end": normalized_daily_end,
        "weekdays": normalized_weekdays,
    }
    return {
        "id": rule_id,
        "scope_type": scope_type,
        "scope_id": scope_id,
        "scope_name": scope_name,
        "include_children": include_children,
        "window_type": window_type,
        "once_start": _iso(normalized_once_start),
        "once_end": _iso(normalized_once_end),
        "daily_start": _time_text(normalized_daily_start),
        "daily_end": _time_text(normalized_daily_end),
        "weekdays": normalized_weekdays,
        "levels": list(levels),
        "reason": _stored_text(
            row.get("reason"),
            field="reason",
            maximum=512,
        ),
        "quick": _stored_bool(row.get("quick"), field="quick"),
        "enabled": enabled,
        "active_now": (
            enabled and silence_window_matches(rule_for_match, now)
        ),
        "created_by": _stored_text(
            row.get("created_by"),
            field="created_by",
            maximum=128,
        ),
        "created_at": _iso(
            _stored_datetime(row.get("created_at"), field="created_at")
        ),
        "updated_by": _stored_text(
            row.get("updated_by"),
            field="updated_by",
            maximum=128,
        ),
        "updated_at": _iso(
            _stored_datetime(row.get("updated_at"), field="updated_at")
        ),
    }


def _draft_params(draft: SilenceRuleDraft) -> dict[str, Any]:
    return {
        "scope_type": draft.scope_type,
        "scope_id": draft.scope_id,
        "include_children": draft.include_children,
        "window_type": draft.window_type,
        "once_start": draft.once_start,
        "once_end": draft.once_end,
        "daily_start": draft.daily_start,
        "daily_end": draft.daily_end,
        "weekdays": list(draft.weekdays),
        "levels": list(draft.levels),
        "reason": draft.reason,
        "quick": draft.quick,
        "enabled": draft.enabled,
    }


def _audit_json(value: Mapping[str, Any] | None) -> str:
    if value is None:
        return "null"
    allowed = {
        key: item
        for key, item in value.items()
        if key
        in {
            "id",
            "scope_type",
            "scope_id",
            "include_children",
            "window_type",
            "once_start",
            "once_end",
            "daily_start",
            "daily_end",
            "weekdays",
            "levels",
            "reason",
            "quick",
            "enabled",
            "created_by",
            "created_at",
            "updated_by",
            "updated_at",
        }
    }
    return json.dumps(
        allowed,
        ensure_ascii=False,
        separators=(",", ":"),
        default=_json_default,
        allow_nan=False,
    )


def _json_default(value: object) -> str:
    if isinstance(value, datetime):
        return _aware_utc_value(value).isoformat()
    if isinstance(value, time):
        return value.strftime("%H:%M")
    raise TypeError("unsupported silence audit value")


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _positive_id(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise InvalidSilenceRuleError("invalid silence rule id")
    return value


def _stored_id(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise SilenceDataError("invalid stored silence rule id")
    return value


def _identity(value: object, field: str, maximum: int) -> str:
    return _text(
        value,
        field=field,
        minimum=1,
        maximum=maximum,
    )


def _text(
    value: object,
    *,
    field: str,
    minimum: int,
    maximum: int,
) -> str:
    if not isinstance(value, str):
        raise InvalidSilenceRuleError(f"invalid {field}")
    normalized = value.strip()
    if (
        not minimum <= len(normalized) <= maximum
        or any(ord(character) < 32 for character in normalized)
    ):
        raise InvalidSilenceRuleError(f"invalid {field}")
    return normalized


def _enum(
    value: object,
    *,
    field: str,
    values: Iterable[str],
) -> Any:
    if not isinstance(value, str) or value not in values:
        raise InvalidSilenceRuleError(f"invalid {field}")
    return value


def _integers(
    values: Iterable[int] | None,
    *,
    field: str,
    minimum: int,
    maximum: int,
    allow_empty: bool,
) -> tuple[int, ...]:
    if values is None:
        normalized: tuple[int, ...] = ()
    else:
        try:
            candidates = tuple(values)
        except TypeError as exc:
            raise InvalidSilenceRuleError(f"invalid {field}") from exc
        if any(
            isinstance(value, bool)
            or not isinstance(value, int)
            or not minimum <= value <= maximum
            for value in candidates
        ):
            raise InvalidSilenceRuleError(f"invalid {field}")
        normalized = tuple(sorted(set(candidates)))
    if not allow_empty and not normalized:
        raise InvalidSilenceRuleError(f"invalid {field}")
    return normalized


def _clock_time(value: object, *, field: str) -> time:
    if isinstance(value, time):
        if value.tzinfo is not None or value.second or value.microsecond:
            raise InvalidSilenceRuleError(f"invalid {field}")
        return value
    if not isinstance(value, str) or not _TIME_PATTERN.fullmatch(value):
        raise InvalidSilenceRuleError(f"invalid {field}")
    return time.fromisoformat(value)


def _aware_utc(value: object, *, field: str) -> datetime:
    try:
        return _aware_utc_value(value)
    except (TypeError, ValueError) as exc:
        raise InvalidSilenceRuleError(f"invalid {field}") from exc


def _aware_utc_value(value: object) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError("timezone-aware datetime required")
    normalized = value.astimezone(UTC)
    if normalized.utcoffset() != timedelta(0):
        raise ValueError("invalid datetime")
    return normalized


def _operation_time(value: object) -> datetime:
    try:
        # EMS lifecycle timestamps have Unix-second precision. Use the same
        # precision for rule versions so an immediately following Mock/EMS
        # event in the same second cannot appear older than the new rule.
        return _aware_utc_value(value).replace(microsecond=0)
    except (TypeError, ValueError) as exc:
        raise InvalidSilenceRuleError("invalid operation time") from exc


def _stored_text(value: object, *, field: str, maximum: int) -> str:
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= maximum
        or any(ord(character) < 32 for character in value)
    ):
        raise SilenceDataError(f"invalid stored {field}")
    return value


def _stored_bool(value: object, *, field: str) -> bool:
    if not isinstance(value, bool):
        raise SilenceDataError(f"invalid stored {field}")
    return value


def _stored_enum(
    value: object,
    *,
    field: str,
    values: Iterable[str],
) -> str:
    if not isinstance(value, str) or value not in values:
        raise SilenceDataError(f"invalid stored {field}")
    return value


def _stored_datetime(value: object, *, field: str) -> datetime:
    try:
        return _aware_utc_value(value)
    except (TypeError, ValueError) as exc:
        raise SilenceDataError(f"invalid stored {field}") from exc


def _stored_time(value: object, *, field: str = "time") -> time:
    if (
        not isinstance(value, time)
        or value.tzinfo is not None
        or value.second
        or value.microsecond
    ):
        raise SilenceDataError(f"invalid stored {field}")
    return value


def _stored_ints(
    value: object,
    *,
    field: str,
    minimum: int,
    maximum: int,
    allow_empty: bool,
) -> tuple[int, ...]:
    if not isinstance(value, (list, tuple)):
        raise SilenceDataError(f"invalid stored {field}")
    if any(
        isinstance(item, bool)
        or not isinstance(item, int)
        or not minimum <= item <= maximum
        for item in value
    ):
        raise SilenceDataError(f"invalid stored {field}")
    normalized = tuple(sorted(set(value)))
    if len(normalized) != len(value) or (not allow_empty and not normalized):
        raise SilenceDataError(f"invalid stored {field}")
    return normalized


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.astimezone(UTC).isoformat()


def _time_text(value: time | None) -> str | None:
    return None if value is None else value.strftime("%H:%M")
