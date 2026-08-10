from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

from sqlalchemy import text

from app.services.notification_state import cancel_pending_reminders
from app.services.pagination import (
    InvalidCursorError,
    KeysetCursor,
    bounded_offset,
    decode_cursor,
    next_cursor,
)
from app.services.ws_outbox import enqueue_event

LOGGER = logging.getLogger(__name__)


class InvalidAlarmQueryError(ValueError):
    """An alarm query is outside the supported read contract."""


class InvalidAlarmOperationError(ValueError):
    """An alarm mutation is outside the supported local contract."""


class AlarmNotFoundError(LookupError):
    """An occurred alarm does not exist."""


class AlarmStateConflictError(RuntimeError):
    """An alarm cannot make the requested local state transition."""


class AlarmDataError(RuntimeError):
    """Stored alarm state violates the internal read contract."""


@dataclass(frozen=True, slots=True)
class ActiveAlarmQuery:
    levels: tuple[int, ...] | None = None
    acked: bool | None = None
    q: str | None = None
    page: int = 1
    page_size: int = 20
    sort: Literal["level", "time", "status"] = "level"
    order: Literal["asc", "desc"] = "asc"


@dataclass(frozen=True, slots=True)
class AlarmHistoryQuery:
    begin: datetime
    end: datetime
    levels: tuple[int, ...] | None = None
    types: tuple[int, ...] | None = None
    recovered: bool | None = None
    acked: bool | None = None
    include_silenced: bool = True
    q: str | None = None
    page: int = 1
    page_size: int = 20
    sort: Literal["level", "time"] = "time"
    order: Literal["asc", "desc"] = "desc"
    # Keyset position for a stable walk; mutually exclusive with page, and
    # only valid on the default (event_time DESC, guid) traversal (#64).
    cursor: KeysetCursor | None = None


AlarmListQuery = ActiveAlarmQuery | AlarmHistoryQuery


@dataclass(frozen=True, slots=True)
class AlarmDetailRecords:
    alarm: dict[str, Any]
    messages: tuple[dict[str, Any], ...]
    notifications: tuple[dict[str, Any], ...]
    audits: tuple[dict[str, Any], ...]
    deduplicates: tuple[dict[str, Any], ...]


@dataclass(frozen=True, slots=True)
class AlarmMutation:
    action: Literal["ack", "close", "silence"]
    guid: str
    data: dict[str, Any]


class AlarmRepository(Protocol):
    async def list_alarms(
        self,
        query: AlarmListQuery,
    ) -> tuple[int, tuple[dict[str, Any], ...]]: ...

    async def get_alarm_detail(
        self,
        guid: str,
    ) -> AlarmDetailRecords | None: ...

    async def acknowledge(
        self,
        guids: tuple[str, ...],
        *,
        username: str,
        note: str | None,
        client_ip: str,
        occurred_at: datetime,
    ) -> tuple[AlarmMutation, ...]: ...

    async def close(
        self,
        guid: str,
        *,
        username: str,
        note: str,
        client_ip: str,
        occurred_at: datetime,
    ) -> AlarmMutation: ...


class AlarmEventPublisher(Protocol):
    async def flush(self) -> None: ...


class AlarmWebhookRouter(Protocol):
    async def route_ack(
        self,
        session: Any,
        rows: list[dict[str, Any]],
    ) -> int: ...


class DatabaseProvider(Protocol):
    def session(self) -> Any: ...


_ALARM_FIELDS = """
  a.guid, a.resource_id, a.resource_kind, a.occurred, a.level,
  a.event_type, a.content, a.snapshot, a.event_time,
  a.event_location, a.event_source, a.masked, a.silenced,
  a.storm_merged, a.dedup_count, a.dedup_parent_guid,
  a.last_occur_at, a.recovered, a.recover_time,
  a.recover_source, a.acked, a.ack_by, a.ack_time, a.ack_note,
  a.manual_closed, a.closed_by, a.closed_time, a.closed_note,
  a.remind_count, a.ems_accept_time, a.ems_confirm_time
"""
_ACTIVE_ALARM_FIELDS = _ALARM_FIELDS.replace(
    "a.storm_merged, a.dedup_count, a.dedup_parent_guid,",
    (
        "a.storm_merged, root.dedup_count, "
        "a.dedup_parent_guid,"
    ),
).replace(
    "a.last_occur_at,",
    "root.last_occur_at,",
)
_ACTIVE_ALARM_SOURCE = """
  FROM (
    SELECT
      member.*,
      row_number() OVER (
        PARTITION BY COALESCE(member.dedup_parent_guid, member.guid)
        ORDER BY member.event_time, member.guid
      ) AS group_rank
    FROM alarms AS member
    WHERE member.occurred
      AND NOT member.recovered
      AND NOT member.manual_closed
  ) AS a
  JOIN alarms AS root
    ON root.guid = COALESCE(a.dedup_parent_guid, a.guid)
"""

_EVENT_TYPE_NAMES = {
    0: "通信中断",
    2: "过高报警",
    3: "不正常值",
    4: "过低报警",
    5: "错误数据",
    7: "事件",
    21: "故障",
    30: "停止采集",
}


class DatabaseAlarmRepository:
    """Read bounded alarm pages and their timeline source records."""

    def __init__(
        self,
        database: DatabaseProvider,
        *,
        webhook_router: AlarmWebhookRouter | None = None,
    ) -> None:
        self._database = database
        self._webhook_router = webhook_router

    async def list_alarms(
        self,
        query: AlarmListQuery,
    ) -> tuple[int, tuple[dict[str, Any], ...]]:
        conditions = ["a.occurred"]
        cursor = getattr(query, "cursor", None)
        params: dict[str, Any] = {"limit": query.page_size}
        if cursor is None:
            params["offset"] = bounded_offset(
                query.page,
                query.page_size,
            )
        else:
            # Keyset traversal is stable under concurrent inserts, which is
            # what deep OFFSET could never be (issue #64).
            conditions.append(
                "(a.event_time, a.guid) < (:cursor_time, :cursor_guid)"
            )
            params["cursor_time"] = cursor.timestamp
            params["cursor_guid"] = cursor.tiebreak
        if isinstance(query, ActiveAlarmQuery):
            conditions.append("a.group_rank = 1")
            source = _ACTIVE_ALARM_SOURCE
            fields = _ACTIVE_ALARM_FIELDS
            direction = query.order.upper()
            primary_order = {
                "level": f"a.level {direction} NULLS LAST",
                "time": (
                    "COALESCE(a.last_occur_at, a.event_time) "
                    f"{direction} NULLS LAST"
                ),
                "status": f"a.acked {direction}",
            }[query.sort]
            order = (
                f"{primary_order}, "
                "a.level ASC NULLS LAST, "
                "COALESCE(a.last_occur_at, a.event_time) DESC "
                "NULLS LAST, a.guid"
            )
        else:
            conditions.append("a.dedup_parent_guid IS NULL")
            source = "FROM alarms AS a"
            fields = _ALARM_FIELDS
            conditions.extend(
                [
                    "a.event_time >= :begin",
                    "a.event_time < :end",
                ]
            )
            params.update(
                {
                    "begin": query.begin,
                    "end": query.end,
                }
            )
            if query.types:
                conditions.append("a.event_type = ANY(CAST(:types AS smallint[]))")
                params["types"] = list(query.types)
            if query.recovered is not None:
                conditions.append("a.recovered = :recovered")
                params["recovered"] = query.recovered
            if not query.include_silenced:
                conditions.append("NOT a.silenced")
            direction = query.order.upper()
            primary_order = {
                "level": f"a.level {direction} NULLS LAST",
                "time": f"a.event_time {direction} NULLS LAST",
            }[query.sort]
            order = (
                f"{primary_order}, "
                "a.event_time DESC NULLS LAST, a.guid"
            )
        if query.levels:
            conditions.append("a.level = ANY(CAST(:levels AS smallint[]))")
            params["levels"] = list(query.levels)
        if query.acked is not None:
            conditions.append("a.acked = :acked")
            params["acked"] = query.acked
        if query.q is not None:
            search_terms = [
                "a.guid ILIKE :query ESCAPE '\\'",
                "a.resource_id ILIKE :query ESCAPE '\\'",
                "COALESCE(a.content, '') ILIKE :query ESCAPE '\\'",
                (
                    "COALESCE(a.event_location, '') "
                    "ILIKE :query ESCAPE '\\'"
                ),
                (
                    "COALESCE(a.event_source, '') "
                    "ILIKE :query ESCAPE '\\'"
                ),
            ]
            query_types = alarm_search_event_types(query.q)
            if query_types:
                search_terms.append(
                    "a.event_type = ANY(CAST(:query_types AS smallint[]))"
                )
                params["query_types"] = list(query_types)
            conditions.append(f"({' OR '.join(search_terms)})")
            params["query"] = f"%{escape_alarm_query(query.q)}%"
        where = " AND ".join(conditions)
        offset_clause = "" if cursor is not None else " OFFSET :offset"
        async with self._database.session() as session:
            total = -1
            if cursor is None:
                # A cursor walk has no page numbers to size, so it skips the
                # count entirely rather than paying for it every page.
                count_result = await session.execute(
                    text(
                        f"""
                        SELECT count(*)::bigint
                        {source}
                        WHERE {where}
                        """
                    ),
                    params,
                )
                total = int(count_result.scalar_one())
            rows_result = await session.execute(
                text(
                    f"""
                    SELECT {fields}
                    {source}
                    WHERE {where}
                    ORDER BY {order}
                    LIMIT :limit{offset_clause}
                    """
                ),
                params,
            )
        return (
            total,
            tuple(dict(row) for row in rows_result.mappings().all()),
        )

    async def get_alarm_detail(
        self,
        guid: str,
    ) -> AlarmDetailRecords | None:
        params = {"guid": guid}
        async with self._database.session() as session:
            alarm_result = await session.execute(
                text(
                    f"""
                    SELECT {_ALARM_FIELDS}
                    FROM alarms AS a
                    WHERE a.guid = :guid
                      AND a.occurred
                    """
                ),
                params,
            )
            alarm = alarm_result.mappings().one_or_none()
            if alarm is None:
                return None
            message_result = await session.execute(
                text(
                    """
                    SELECT received_at, msg_type, payload
                    FROM alarm_msg_log
                    WHERE guid = :guid
                    ORDER BY received_at, msg_type
                    """
                ),
                params,
            )
            notification_result = await session.execute(
                text(
                    """
                    SELECT
                      kind, channel, receiver, status, sent_at,
                      created_at, error
                    FROM notifications
                    WHERE alarm_guid = :guid
                    ORDER BY
                      COALESCE(sent_at, created_at), id
                    """
                ),
                params,
            )
            audit_result = await session.execute(
                text(
                    """
                    SELECT created_at, username, action, after
                    FROM audit_logs
                    WHERE object_type = 'alarm'
                      AND object_id = :guid
                      AND action IN ('ack', 'close')
                    ORDER BY created_at, id
                    """
                ),
                params,
            )
            dedup_result = await session.execute(
                text(
                    """
                    SELECT guid, event_time, content
                    FROM alarms
                    WHERE dedup_parent_guid = :guid
                      AND occurred
                    ORDER BY event_time, guid
                    """
                ),
                params,
            )
        return AlarmDetailRecords(
            alarm=dict(alarm),
            messages=_mapping_rows(message_result),
            notifications=_mapping_rows(notification_result),
            audits=_mapping_rows(audit_result),
            deduplicates=_mapping_rows(dedup_result),
        )

    async def acknowledge(
        self,
        guids: tuple[str, ...],
        *,
        username: str,
        note: str | None,
        client_ip: str,
        occurred_at: datetime,
    ) -> tuple[AlarmMutation, ...]:
        params = {"guids": list(guids)}
        async with self._database.session() as session:
            selected_result = await session.execute(
                text(
                    f"""
                    SELECT {_ALARM_FIELDS}
                    FROM alarms AS a
                    WHERE a.guid = ANY(CAST(:guids AS text[]))
                      AND a.occurred
                    ORDER BY a.guid
                    FOR UPDATE
                    """
                ),
                params,
            )
            selected = {
                str(row["guid"]): dict(row)
                for row in selected_result.mappings().all()
            }
            if set(selected) != set(guids):
                raise AlarmNotFoundError
            for row in selected.values():
                _validate_selected_operation_state(row)
            if any(bool(row["manual_closed"]) for row in selected.values()):
                raise AlarmStateConflictError
            changed = tuple(guid for guid in guids if not bool(selected[guid]["acked"]))
            if not changed:
                return ()
            update_result = await session.execute(
                text(
                    """
                    UPDATE alarms
                    SET
                      acked = true,
                      ack_by = :username,
                      ack_time = :occurred_at,
                      ack_note = :note,
                      updated_at = :occurred_at
                    WHERE guid = ANY(CAST(:guids AS text[]))
                      AND occurred
                      AND NOT manual_closed
                      AND NOT acked
                    RETURNING guid
                    """
                ),
                {
                    "guids": list(changed),
                    "username": username,
                    "occurred_at": occurred_at,
                    "note": note,
                },
            )
            updated = {
                str(row["guid"]) for row in update_result.mappings().all()
            }
            if updated != set(changed):
                raise AlarmStateConflictError
            audit_params = [
                {
                    "username": username,
                    "object_id": guid,
                    "before": _audit_state(
                        state="acked",
                        enabled=False,
                        actor=None,
                        occurred_at=None,
                        note=None,
                    ),
                    "after": _audit_state(
                        state="acked",
                        enabled=True,
                        actor=username,
                        occurred_at=occurred_at,
                        note=note,
                    ),
                    "client_ip": client_ip,
                    "occurred_at": occurred_at,
                }
                for guid in changed
            ]
            await session.execute(
                text(
                    """
                    INSERT INTO audit_logs (
                      created_at, username, action, object_type, object_id,
                      before, after, client_ip
                    )
                    VALUES (
                      :occurred_at, :username, 'ack', 'alarm', :object_id,
                      CAST(:before AS jsonb), CAST(:after AS jsonb),
                      :client_ip
                    )
                    """
                ),
                audit_params,
            )
            await cancel_pending_reminders(
                session,
                alarm_guids=changed,
                now=occurred_at,
                detail="alarm_acked",
            )
            if self._webhook_router is not None:
                await self._webhook_router.route_ack(
                    session,
                    [
                        {
                            **selected[guid],
                            "acked": True,
                            "ack_by": username,
                            "ack_time": occurred_at,
                            "ack_note": note,
                        }
                        for guid in changed
                    ],
                )
            timestamp = occurred_at.isoformat()
            mutations = tuple(
                AlarmMutation(
                    action="ack",
                    guid=guid,
                    data={
                        "guid": guid,
                        "acked": True,
                        "ack_by": username,
                        "ack_time": timestamp,
                        "ack_note": note,
                    },
                )
                for guid in changed
            )
            # The fan-out event is part of the same transaction, so a Redis
            # outage can no longer leave clients showing the pre-ack state
            # while the database says otherwise (issue #62).
            for mutation in mutations:
                await enqueue_event(
                    session,
                    channel="alarms",
                    event_type="update",
                    data=mutation.data,
                    now=occurred_at,
                )
            await session.commit()
        return mutations

    async def close(
        self,
        guid: str,
        *,
        username: str,
        note: str,
        client_ip: str,
        occurred_at: datetime,
    ) -> AlarmMutation:
        async with self._database.session() as session:
            selected_result = await session.execute(
                text(
                    """
                    SELECT
                      a.guid, a.acked, a.ack_by, a.ack_time, a.ack_note,
                      a.recovered, a.manual_closed,
                      a.closed_by, a.closed_time, a.closed_note
                    FROM alarms AS a
                    WHERE a.guid = :guid
                      AND a.occurred
                    FOR UPDATE
                    """
                ),
                {"guid": guid},
            )
            selected_rows = selected_result.mappings().all()
            if not selected_rows:
                raise AlarmNotFoundError
            if len(selected_rows) != 1:
                raise AlarmDataError("duplicate alarm state")
            selected = dict(selected_rows[0])
            _validate_selected_operation_state(selected)
            if bool(selected["recovered"]) or bool(selected["manual_closed"]):
                raise AlarmStateConflictError
            update_result = await session.execute(
                text(
                    """
                    UPDATE alarms
                    SET
                      manual_closed = true,
                      closed_by = :username,
                      closed_time = :occurred_at,
                      closed_note = :closed_note,
                      updated_at = :occurred_at
                    WHERE guid = :guid
                      AND occurred
                      AND NOT recovered
                      AND NOT manual_closed
                    RETURNING guid
                    """
                ),
                {
                    "guid": guid,
                    "username": username,
                    "occurred_at": occurred_at,
                    "closed_note": note,
                },
            )
            updated = update_result.mappings().all()
            if len(updated) != 1 or str(updated[0]["guid"]) != guid:
                raise AlarmStateConflictError
            await session.execute(
                text(
                    """
                    INSERT INTO audit_logs (
                      created_at, username, action, object_type, object_id,
                      before, after, client_ip
                    )
                    VALUES (
                      :occurred_at, :username, 'close', 'alarm', :object_id,
                      CAST(:before AS jsonb), CAST(:after AS jsonb),
                      :client_ip
                    )
                    """
                ),
                {
                    "username": username,
                    "object_id": guid,
                    "before": _audit_state(
                        state="manual_closed",
                        enabled=False,
                        actor=None,
                        occurred_at=None,
                        note=None,
                    ),
                    "after": _audit_state(
                        state="manual_closed",
                        enabled=True,
                        actor=username,
                        occurred_at=occurred_at,
                        note=note,
                    ),
                    "client_ip": client_ip,
                    "occurred_at": occurred_at,
                },
            )
            await cancel_pending_reminders(
                session,
                alarm_guids=[guid],
                now=occurred_at,
                detail="alarm_closed",
            )
            timestamp = occurred_at.isoformat()
            mutation = AlarmMutation(
                action="close",
                guid=guid,
                data={
                    "guid": guid,
                    "manual_closed": True,
                    "closed_by": username,
                    "closed_time": timestamp,
                    "closed_note": note,
                },
            )
            await enqueue_event(
                session,
                channel="alarms",
                event_type="update",
                data=mutation.data,
                now=occurred_at,
            )
            await session.commit()
        return mutation


class AlarmQueryService:
    def __init__(
        self,
        *,
        repository: AlarmRepository,
        publisher: AlarmEventPublisher | None = None,
        wall_clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._repository = repository
        self._publisher = publisher
        self._wall_clock = wall_clock or (lambda: datetime.now(UTC))

    async def active(
        self,
        *,
        levels: Iterable[int] | None = None,
        acked: bool | None = None,
        q: str | None = None,
        page: int = 1,
        page_size: int = 20,
        sort: str = "level",
        order: str = "asc",
    ) -> dict[str, Any]:
        query = ActiveAlarmQuery(
            levels=_integers(
                levels,
                field="levels",
                minimum=1,
                maximum=5,
            ),
            acked=_optional_bool(acked, field="acked"),
            q=_optional_query(q),
            page=_bounded_int(page, field="page", minimum=1, maximum=1_000_000),
            page_size=_bounded_int(
                page_size,
                field="page_size",
                minimum=1,
                maximum=200,
            ),
            sort=_enum_value(
                sort,
                field="sort",
                values={"level", "time", "status"},
            ),
            order=_enum_value(
                order,
                field="order",
                values={"asc", "desc"},
            ),
        )
        return await self._page(query)

    async def history(
        self,
        *,
        begin: datetime,
        end: datetime,
        levels: Iterable[int] | None = None,
        types: Iterable[int] | None = None,
        recovered: bool | None = None,
        acked: bool | None = None,
        include_silenced: bool = True,
        q: str | None = None,
        page: int = 1,
        page_size: int = 20,
        sort: str = "time",
        order: str = "desc",
        cursor: str | None = None,
    ) -> dict[str, Any]:
        begin_utc = _aware_utc(begin, field="time window")
        end_utc = _aware_utc(end, field="time window")
        if end_utc <= begin_utc:
            raise InvalidAlarmQueryError("invalid time window")
        parsed_cursor: KeysetCursor | None = None
        if cursor is not None:
            # A cursor only describes a position in the default descending
            # walk, so any other sort would silently return the wrong rows.
            if sort != "time" or order != "desc":
                raise InvalidAlarmQueryError(
                    "cursor requires sort=time and order=desc"
                )
            try:
                parsed_cursor = decode_cursor(cursor)
            except InvalidCursorError as exc:
                raise InvalidAlarmQueryError("invalid cursor") from exc
        query = AlarmHistoryQuery(
            begin=begin_utc,
            end=end_utc,
            levels=_integers(
                levels,
                field="levels",
                minimum=1,
                maximum=5,
            ),
            types=_integers(
                types,
                field="types",
                minimum=-32_768,
                maximum=32_767,
            ),
            recovered=_optional_bool(
                recovered,
                field="recovered",
            ),
            acked=_optional_bool(acked, field="acked"),
            include_silenced=_required_bool(
                include_silenced,
                field="include_silenced",
            ),
            q=_optional_query(q),
            page=_bounded_int(page, field="page", minimum=1, maximum=1_000_000),
            page_size=_bounded_int(
                page_size,
                field="page_size",
                minimum=1,
                maximum=200,
            ),
            sort=_enum_value(
                sort,
                field="sort",
                values={"level", "time"},
            ),
            order=_enum_value(
                order,
                field="order",
                values={"asc", "desc"},
            ),
            cursor=parsed_cursor,
        )
        return await self._page(query)

    async def detail(self, guid: str) -> dict[str, Any]:
        normalized = _identifier(guid, field="alarm guid")
        records = await self._repository.get_alarm_detail(normalized)
        if records is None:
            raise AlarmNotFoundError
        alarm = _serialize_alarm(records.alarm)
        alarm["timeline"] = _timeline(records, alarm)
        return alarm

    async def acknowledge(
        self,
        guids: Iterable[str],
        *,
        username: str,
        note: str | None,
        client_ip: str,
    ) -> dict[str, Any]:
        normalized_guids = _operation_guids(guids)
        normalized_username = _operation_identity(
            username,
            field="username",
            maximum=128,
        )
        normalized_note = _operation_note(note, required=False)
        normalized_client_ip = _operation_identity(
            client_ip,
            field="client_ip",
            maximum=256,
        )
        occurred_at = _operation_time(self._wall_clock())
        mutations = await self._repository.acknowledge(
            normalized_guids,
            username=normalized_username,
            note=normalized_note,
            client_ip=normalized_client_ip,
            occurred_at=occurred_at,
        )
        for mutation in mutations:
            _validate_mutation(mutation, expected_action="ack")
        await self._publish(mutations)
        return {"ok": True, "count": len(mutations)}

    async def close(
        self,
        guid: str,
        *,
        username: str,
        note: str,
        client_ip: str,
    ) -> dict[str, bool]:
        normalized_guid = _operation_identifier(guid, field="alarm guid")
        normalized_username = _operation_identity(
            username,
            field="username",
            maximum=128,
        )
        normalized_note = _operation_note(note, required=True)
        assert normalized_note is not None
        normalized_client_ip = _operation_identity(
            client_ip,
            field="client_ip",
            maximum=256,
        )
        occurred_at = _operation_time(self._wall_clock())
        mutation = await self._repository.close(
            normalized_guid,
            username=normalized_username,
            note=normalized_note,
            client_ip=normalized_client_ip,
            occurred_at=occurred_at,
        )
        _validate_mutation(mutation, expected_action="close")
        await self._publish((mutation,))
        return {"ok": True}

    async def _publish(
        self,
        mutations: Iterable[AlarmMutation],
    ) -> None:
        """Nudge the outbox so the UI updates now rather than next poll.

        Durability is already guaranteed by the row written inside the
        business transaction; this call only shortens latency, so a failure
        is logged and left to the scheduler (issue #62).
        """
        if self._publisher is None or not list(mutations):
            return
        try:
            await self._publisher.flush()
        except Exception as exc:
            LOGGER.warning(
                "alarm update outbox flush failed: %s",
                type(exc).__name__,
            )

    async def _page(
        self,
        query: AlarmListQuery,
    ) -> dict[str, Any]:
        cursor = getattr(query, "cursor", None)
        total, rows = await self._repository.list_alarms(query)
        if (
            isinstance(total, bool)
            or not isinstance(total, int)
            or (total < 0 and cursor is None)
            or len(rows) > query.page_size
        ):
            raise AlarmDataError("invalid alarm page")
        page = {
            "total": total,
            "page": query.page,
            "page_size": query.page_size,
            "items": [_serialize_alarm(row) for row in rows],
        }
        if cursor is not None:
            # total is meaningless mid-walk, so it is not advertised.
            page.pop("total")
            page.pop("page")
            page["next_cursor"] = next_cursor(
                [dict(row) for row in rows],
                page_size=query.page_size,
                timestamp_field="event_time",
                tiebreak_field="guid",
            )
        return page


@dataclass(frozen=True, slots=True)
class _TimelineEntry:
    ts: datetime
    kind: Literal[
        "occur",
        "dedup",
        "notify",
        "remind",
        "ems_accept",
        "ems_confirm",
        "ack",
        "recover",
        "close",
        "webhook",
    ]
    detail: str


_TIMELINE_ORDER = {
    "occur": 0,
    "dedup": 1,
    "notify": 2,
    "remind": 3,
    "ems_accept": 4,
    "ems_confirm": 5,
    "ack": 6,
    "recover": 7,
    "close": 8,
    "webhook": 9,
}


def _timeline(
    records: AlarmDetailRecords,
    alarm: Mapping[str, Any],
) -> list[dict[str, str]]:
    entries: list[_TimelineEntry] = []
    for row in records.messages:
        entry = _message_entry(row)
        if entry is not None:
            entries.append(entry)
    for row in records.notifications:
        entry = _notification_entry(row)
        if entry is not None:
            entries.append(entry)
    for row in records.audits:
        entry = _audit_entry(row)
        if entry is not None:
            entries.append(entry)
    for row in records.deduplicates:
        entry = _dedup_entry(row)
        if entry is not None:
            entries.append(entry)

    kinds = {entry.kind for entry in entries}
    event_time = _iso_to_datetime(alarm["event_time"])
    if "occur" not in kinds:
        entries.append(
            _TimelineEntry(
                event_time,
                "occur",
                _timeline_text(alarm.get("content")) or "告警产生",
            )
        )
    for kind, time_field, fallback in (
        ("ems_accept", "ems_accept_time", "EMS 受理"),
        ("ems_confirm", "ems_confirm_time", "EMS 确认"),
        ("recover", "recover_time", "告警恢复"),
    ):
        raw_time = alarm.get(time_field)
        if kind not in kinds and raw_time is not None:
            entries.append(
                _TimelineEntry(
                    _iso_to_datetime(raw_time),
                    kind,
                    fallback,
                )
            )
    if "ack" not in kinds and alarm["acked"]:
        entries.append(
            _TimelineEntry(
                _iso_to_datetime(alarm["ack_time"]),
                "ack",
                _actor_detail(
                    alarm.get("ack_by"),
                    alarm.get("ack_note"),
                    fallback="平台确认",
                ),
            )
        )
    if "close" not in kinds and alarm["manual_closed"]:
        entries.append(
            _TimelineEntry(
                _iso_to_datetime(alarm["closed_time"]),
                "close",
                _actor_detail(
                    alarm.get("closed_by"),
                    alarm.get("closed_note"),
                    fallback="人工关闭",
                ),
            )
        )

    unique = {(entry.ts, entry.kind, entry.detail): entry for entry in entries}
    ordered = sorted(
        unique.values(),
        key=lambda item: (
            item.ts,
            _TIMELINE_ORDER[item.kind],
            item.detail,
        ),
    )
    return [
        {
            "ts": entry.ts.isoformat(),
            "kind": entry.kind,
            "detail": entry.detail,
        }
        for entry in ordered
    ]


def _message_entry(row: Mapping[str, Any]) -> _TimelineEntry | None:
    msg_type = row.get("msg_type")
    if (
        isinstance(msg_type, bool)
        or not isinstance(msg_type, int)
        or msg_type not in {0, 1, 2, 3}
    ):
        return None
    received_at = _optional_stored_datetime(row.get("received_at"))
    payload = row.get("payload")
    if not isinstance(payload, Mapping):
        payload = {}
    section_name, time_name, kind, fallback = {
        0: ("event_alarm", "event_time", "occur", "告警产生"),
        1: (
            "event_recover",
            "recover_time",
            "recover",
            "告警恢复",
        ),
        2: (
            "event_accept",
            "accept_time",
            "ems_accept",
            "EMS 受理",
        ),
        3: (
            "event_confirm",
            "confirm_time",
            "ems_confirm",
            "EMS 确认",
        ),
    }[msg_type]
    section = payload.get(section_name)
    if not isinstance(section, Mapping):
        section = {}
    lifecycle_at = _unix_datetime(section.get(time_name))
    ts = lifecycle_at or received_at
    if ts is None:
        return None
    detail_fields = {
        0: ("content",),
        1: ("recover_by", "recover_des"),
        2: ("accept_by", "accept_des"),
        3: ("confirm_by", "confirm_des"),
    }[msg_type]
    detail = _actor_detail(
        section.get(detail_fields[0]),
        (section.get(detail_fields[1]) if len(detail_fields) > 1 else None),
        fallback=fallback,
    )
    return _TimelineEntry(ts, kind, detail)


def _notification_entry(
    row: Mapping[str, Any],
) -> _TimelineEntry | None:
    ts = _optional_stored_datetime(row.get("sent_at")) or _optional_stored_datetime(
        row.get("created_at")
    )
    channel = _timeline_text(row.get("channel"))
    status = _timeline_text(row.get("status"))
    notification_kind = _timeline_text(row.get("kind"))
    if ts is None or channel is None or status is None:
        return None
    kind: Literal["notify", "remind"] = (
        "remind" if notification_kind == "remind" else "notify"
    )
    detail = " · ".join(part for part in (channel, notification_kind, status) if part)
    return _TimelineEntry(ts, kind, detail)


def _audit_entry(row: Mapping[str, Any]) -> _TimelineEntry | None:
    ts = _optional_stored_datetime(row.get("created_at"))
    action = row.get("action")
    if ts is None or action not in {"ack", "close"}:
        return None
    after = row.get("after")
    note = after.get("note") if isinstance(after, Mapping) else None
    return _TimelineEntry(
        ts,
        action,
        _actor_detail(
            row.get("username"),
            note,
            fallback="平台确认" if action == "ack" else "人工关闭",
        ),
    )


def _dedup_entry(row: Mapping[str, Any]) -> _TimelineEntry | None:
    ts = _optional_stored_datetime(row.get("event_time"))
    if ts is None:
        return None
    return _TimelineEntry(
        ts,
        "dedup",
        _timeline_text(row.get("content")) or "重复告警",
    )


def _serialize_alarm(row: Mapping[str, Any]) -> dict[str, Any]:
    occurred = _stored_bool(row.get("occurred"), field="occurred")
    if not occurred:
        raise AlarmDataError("alarm skeleton is not queryable")
    level = _stored_int(
        row.get("level"),
        field="level",
        minimum=1,
        maximum=5,
    )
    event_type = _optional_stored_int(
        row.get("event_type"),
        field="event_type",
        minimum=-32_768,
        maximum=32_767,
    )
    event_time = _stored_datetime(
        row.get("event_time"),
        field="event_time",
    )
    resource_kind = _stored_text(
        row.get("resource_kind"),
        field="resource_kind",
        maximum=16,
    )
    if resource_kind not in {"point", "device", "space", "platform"}:
        raise AlarmDataError("invalid alarm resource_kind")
    recovered = _stored_bool(
        row.get("recovered"),
        field="recovered",
    )
    recover_time = _optional_stored_datetime(row.get("recover_time"))
    recover_source = _optional_stored_text(
        row.get("recover_source"),
        field="recover_source",
        maximum=16,
    )
    if recovered and recover_time is None:
        raise AlarmDataError("recovered alarm has no time")
    if not recovered and (recover_time is not None or recover_source is not None):
        raise AlarmDataError("unrecovered alarm has recovery state")
    if recover_source not in {None, "ems", "reconcile", "platform"}:
        raise AlarmDataError("invalid alarm recover_source")
    acked = _stored_bool(row.get("acked"), field="acked")
    ack_time = _optional_stored_datetime(row.get("ack_time"))
    ack_by = _optional_stored_text(
        row.get("ack_by"),
        field="ack_by",
        maximum=256,
    )
    ack_note = _optional_stored_text(
        row.get("ack_note"),
        field="ack_note",
        maximum=4_096,
    )
    if acked and (ack_time is None or not ack_by):
        raise AlarmDataError("acked alarm is incomplete")
    if not acked and any(value is not None for value in (ack_time, ack_by, ack_note)):
        raise AlarmDataError("unacked alarm has acknowledgement state")
    manual_closed = _stored_bool(
        row.get("manual_closed"),
        field="manual_closed",
    )
    closed_time = _optional_stored_datetime(row.get("closed_time"))
    closed_by = _optional_stored_text(
        row.get("closed_by"),
        field="closed_by",
        maximum=256,
    )
    closed_note = _optional_stored_text(
        row.get("closed_note"),
        field="closed_note",
        maximum=4_096,
    )
    if manual_closed and (closed_time is None or not closed_by or not closed_note):
        raise AlarmDataError("closed alarm is incomplete")
    if not manual_closed and any(
        value is not None for value in (closed_time, closed_by, closed_note)
    ):
        raise AlarmDataError("open alarm has close state")
    return {
        "guid": _stored_text(
            row.get("guid"),
            field="guid",
            maximum=256,
        ),
        "resource_id": _stored_text(
            row.get("resource_id"),
            field="resource_id",
            maximum=256,
        ),
        "resource_kind": resource_kind,
        "occurred": occurred,
        "level": level,
        "event_type": event_type,
        "content": _optional_stored_text(
            row.get("content"),
            field="content",
            maximum=4_096,
        ),
        "snapshot": _optional_stored_text(
            row.get("snapshot"),
            field="snapshot",
            maximum=2_048,
        ),
        "event_time": event_time.isoformat(),
        "event_location": _optional_stored_text(
            row.get("event_location"),
            field="event_location",
            maximum=2_048,
        ),
        "event_source": _optional_stored_text(
            row.get("event_source"),
            field="event_source",
            maximum=2_048,
        ),
        "masked": _stored_bool(row.get("masked"), field="masked"),
        "silenced": _stored_bool(
            row.get("silenced"),
            field="silenced",
        ),
        "storm_merged": _stored_bool(
            row.get("storm_merged"),
            field="storm_merged",
        ),
        "dedup_count": _stored_int(
            row.get("dedup_count"),
            field="dedup_count",
            minimum=1,
            maximum=2_147_483_647,
        ),
        "dedup_parent_guid": _optional_stored_text(
            row.get("dedup_parent_guid"),
            field="dedup_parent_guid",
            maximum=256,
        ),
        "last_occur_at": _optional_iso(
            _optional_stored_datetime(row.get("last_occur_at"))
        ),
        "recovered": recovered,
        "recover_time": _optional_iso(recover_time),
        "recover_source": recover_source,
        "acked": acked,
        "ack_by": ack_by,
        "ack_time": _optional_iso(ack_time),
        "ack_note": ack_note,
        "manual_closed": manual_closed,
        "closed_by": closed_by,
        "closed_time": _optional_iso(closed_time),
        "closed_note": closed_note,
        "remind_count": _stored_int(
            row.get("remind_count"),
            field="remind_count",
            minimum=0,
            maximum=2_147_483_647,
        ),
        "ems_accept_time": _optional_iso(
            _optional_stored_datetime(row.get("ems_accept_time"))
        ),
        "ems_confirm_time": _optional_iso(
            _optional_stored_datetime(row.get("ems_confirm_time"))
        ),
    }


def _audit_state(
    *,
    state: Literal["acked", "manual_closed"],
    enabled: bool,
    actor: str | None,
    occurred_at: datetime | None,
    note: str | None,
) -> str:
    return json.dumps(
        {
            state: enabled,
            "by": actor,
            "time": None if occurred_at is None else occurred_at.isoformat(),
            "note": note,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _operation_guids(values: Iterable[str]) -> tuple[str, ...]:
    if isinstance(values, (str, bytes)):
        raise InvalidAlarmOperationError("invalid alarm guids")
    try:
        candidates = list(values)
    except TypeError as exc:
        raise InvalidAlarmOperationError("invalid alarm guids") from exc
    if not candidates or len(candidates) > 100:
        raise InvalidAlarmOperationError("invalid alarm guids")
    normalized: list[str] = []
    seen: set[str] = set()
    for value in candidates:
        guid = _operation_identifier(value, field="alarm guid")
        if guid not in seen:
            seen.add(guid)
            normalized.append(guid)
    return tuple(normalized)


def _operation_identifier(value: object, *, field: str) -> str:
    if not isinstance(value, str):
        raise InvalidAlarmOperationError(f"invalid {field}")
    normalized = value.strip()
    if not normalized or len(normalized) > 256 or _has_control(normalized):
        raise InvalidAlarmOperationError(f"invalid {field}")
    return normalized


def _operation_identity(
    value: object,
    *,
    field: str,
    maximum: int,
) -> str:
    normalized = _operation_identifier(value, field=field)
    if len(normalized) > maximum:
        raise InvalidAlarmOperationError(f"invalid {field}")
    return normalized


def _operation_note(
    value: object,
    *,
    required: bool,
) -> str | None:
    if value is None:
        if required:
            raise InvalidAlarmOperationError("invalid alarm note")
        return None
    if not isinstance(value, str):
        raise InvalidAlarmOperationError("invalid alarm note")
    normalized = value.strip()
    if not normalized:
        if required:
            raise InvalidAlarmOperationError("invalid alarm note")
        return None
    minimum = 2 if required else 1
    if (
        len(normalized) < minimum
        or len(normalized) > 4_096
        or _has_control(normalized)
    ):
        raise InvalidAlarmOperationError("invalid alarm note")
    return normalized


def _operation_time(value: object) -> datetime:
    if (
        not isinstance(value, datetime)
        or value.tzinfo is None
        or value.utcoffset() is None
    ):
        raise InvalidAlarmOperationError("invalid operation time")
    return value.astimezone(UTC)


def _validate_selected_operation_state(row: Mapping[str, Any]) -> None:
    for field in ("acked", "recovered", "manual_closed"):
        if not isinstance(row.get(field), bool):
            raise AlarmDataError(f"invalid alarm {field}")
    ack_by = row.get("ack_by")
    ack_time = row.get("ack_time")
    ack_note = row.get("ack_note")
    if row["acked"]:
        _stored_text(ack_by, field="ack_by", maximum=256)
        _stored_datetime(ack_time, field="ack_time")
        _optional_stored_text(
            ack_note,
            field="ack_note",
            maximum=4_096,
        )
    elif any(value is not None for value in (ack_by, ack_time, ack_note)):
        raise AlarmDataError("unacked alarm has acknowledgement state")
    closed_by = row.get("closed_by")
    closed_time = row.get("closed_time")
    closed_note = row.get("closed_note")
    if row["manual_closed"]:
        _stored_text(closed_by, field="closed_by", maximum=256)
        _stored_datetime(closed_time, field="closed_time")
        _stored_text(closed_note, field="closed_note", maximum=4_096)
    elif any(
        value is not None for value in (closed_by, closed_time, closed_note)
    ):
        raise AlarmDataError("open alarm has close state")


def _validate_mutation(
    mutation: object,
    *,
    expected_action: Literal["ack", "close", "silence"] | None = None,
) -> None:
    if not isinstance(mutation, AlarmMutation):
        raise AlarmDataError("invalid alarm mutation")
    if (
        mutation.action not in {"ack", "close", "silence"}
        or (
            expected_action is not None
            and mutation.action != expected_action
        )
    ):
        raise AlarmDataError("invalid alarm mutation action")
    try:
        guid = _operation_identifier(mutation.guid, field="mutation guid")
    except InvalidAlarmOperationError as exc:
        raise AlarmDataError("invalid alarm mutation guid") from exc
    if (
        not isinstance(mutation.data, dict)
        or mutation.data.get("guid") != guid
    ):
        raise AlarmDataError("invalid alarm mutation data")
    expected_fields = {
        "ack": {
            "guid",
            "acked",
            "ack_by",
            "ack_time",
            "ack_note",
        },
        "close": {
            "guid",
            "manual_closed",
            "closed_by",
            "closed_time",
            "closed_note",
        },
        "silence": {
            "guid",
            "silenced",
            "silence_rule_id",
        },
    }[mutation.action]
    if set(mutation.data) != expected_fields:
        raise AlarmDataError("invalid alarm mutation data")
    if mutation.action == "silence":
        rule_id = mutation.data.get("silence_rule_id")
        if (
            mutation.data.get("silenced") is not True
            or isinstance(rule_id, bool)
            or not isinstance(rule_id, int)
            or rule_id < 1
        ):
            raise AlarmDataError("invalid alarm mutation state")
        return
    prefix = "ack" if mutation.action == "ack" else "closed"
    state = "acked" if mutation.action == "ack" else "manual_closed"
    if mutation.data.get(state) is not True:
        raise AlarmDataError("invalid alarm mutation state")
    _stored_text(
        mutation.data.get(f"{prefix}_by"),
        field=f"{prefix}_by",
        maximum=256,
    )
    _iso_to_datetime(mutation.data.get(f"{prefix}_time"))
    note = mutation.data.get(f"{prefix}_note")
    if mutation.action == "close":
        _stored_text(note, field="closed_note", maximum=4_096)
    else:
        _optional_stored_text(note, field="ack_note", maximum=4_096)


def parse_csv_integers(
    value: str | None,
    *,
    field: str,
    minimum: int,
    maximum: int,
) -> tuple[int, ...] | None:
    if value is None:
        return None
    parts = value.split(",")
    if not parts or any(not part.strip() for part in parts):
        raise InvalidAlarmQueryError(f"invalid {field}")
    try:
        values = tuple(int(part.strip(), 10) for part in parts)
    except ValueError as exc:
        raise InvalidAlarmQueryError(f"invalid {field}") from exc
    return _integers(
        values,
        field=field,
        minimum=minimum,
        maximum=maximum,
    )


def _integers(
    values: Iterable[int] | None,
    *,
    field: str,
    minimum: int,
    maximum: int,
) -> tuple[int, ...] | None:
    if values is None:
        return None
    normalized: set[int] = set()
    try:
        for value in values:
            if (
                isinstance(value, bool)
                or not isinstance(value, int)
                or value < minimum
                or value > maximum
            ):
                raise InvalidAlarmQueryError(f"invalid {field}")
            normalized.add(value)
    except TypeError as exc:
        raise InvalidAlarmQueryError(f"invalid {field}") from exc
    if not normalized:
        raise InvalidAlarmQueryError(f"invalid {field}")
    return tuple(sorted(normalized))


def _optional_query(value: str | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise InvalidAlarmQueryError("invalid query")
    normalized = value.strip()
    if not normalized:
        return None
    if len(normalized) > 256 or _has_control(normalized):
        raise InvalidAlarmQueryError("invalid query")
    return normalized


def _enum_value(
    value: object,
    *,
    field: str,
    values: set[str],
) -> Any:
    if not isinstance(value, str) or value not in values:
        raise InvalidAlarmQueryError(f"invalid {field}")
    return value


def _identifier(value: str, *, field: str) -> str:
    if not isinstance(value, str):
        raise InvalidAlarmQueryError(f"invalid {field}")
    normalized = value.strip()
    if not normalized or len(normalized) > 256 or _has_control(normalized):
        raise InvalidAlarmQueryError(f"invalid {field}")
    return normalized


def _bounded_int(
    value: int,
    *,
    field: str,
    minimum: int,
    maximum: int,
) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value < minimum
        or value > maximum
    ):
        raise InvalidAlarmQueryError(f"invalid {field}")
    return value


def _optional_bool(value: bool | None, *, field: str) -> bool | None:
    if value is None:
        return None
    return _required_bool(value, field=field)


def _required_bool(value: object, *, field: str) -> bool:
    if not isinstance(value, bool):
        raise InvalidAlarmQueryError(f"invalid {field}")
    return value


def _aware_utc(value: datetime, *, field: str) -> datetime:
    if (
        not isinstance(value, datetime)
        or value.tzinfo is None
        or value.utcoffset() is None
    ):
        raise InvalidAlarmQueryError(f"invalid {field}")
    return value.astimezone(UTC)


def _stored_datetime(value: object, *, field: str) -> datetime:
    parsed = _optional_stored_datetime(value)
    if parsed is None:
        raise AlarmDataError(f"invalid alarm {field}")
    return parsed


def _optional_stored_datetime(value: object) -> datetime | None:
    if value is None:
        return None
    if (
        not isinstance(value, datetime)
        or value.tzinfo is None
        or value.utcoffset() is None
    ):
        raise AlarmDataError("invalid alarm timestamp")
    return value.astimezone(UTC)


def _unix_datetime(value: object) -> datetime | None:
    if isinstance(value, str) and value.isdecimal():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return None
    try:
        return datetime.fromtimestamp(value, UTC)
    except (OverflowError, OSError, ValueError):
        return None


def _stored_text(
    value: object,
    *,
    field: str,
    maximum: int,
) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > maximum
        or _has_control(value)
    ):
        raise AlarmDataError(f"invalid alarm {field}")
    return value


def _optional_stored_text(
    value: object,
    *,
    field: str,
    maximum: int,
) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > maximum or "\x00" in value:
        raise AlarmDataError(f"invalid alarm {field}")
    return value


def _stored_bool(value: object, *, field: str) -> bool:
    if not isinstance(value, bool):
        raise AlarmDataError(f"invalid alarm {field}")
    return value


def _stored_int(
    value: object,
    *,
    field: str,
    minimum: int,
    maximum: int,
) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value < minimum
        or value > maximum
    ):
        raise AlarmDataError(f"invalid alarm {field}")
    return value


def _optional_stored_int(
    value: object,
    *,
    field: str,
    minimum: int,
    maximum: int,
) -> int | None:
    if value is None:
        return None
    return _stored_int(
        value,
        field=field,
        minimum=minimum,
        maximum=maximum,
    )


def _timeline_text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = " ".join(value.split())
    if not normalized or _has_control(normalized):
        return None
    return normalized[:512]


def _actor_detail(
    actor: object,
    note: object,
    *,
    fallback: str,
) -> str:
    parts = [
        item
        for item in (
            _timeline_text(actor),
            _timeline_text(note),
        )
        if item
    ]
    return " · ".join(parts) if parts else fallback


def _optional_iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def _iso_to_datetime(value: object) -> datetime:
    if not isinstance(value, str):
        raise AlarmDataError("invalid alarm timeline time")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise AlarmDataError("invalid alarm timeline time") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise AlarmDataError("invalid alarm timeline time")
    return parsed.astimezone(UTC)


def _mapping_rows(result: Any) -> tuple[dict[str, Any], ...]:
    return tuple(dict(row) for row in result.mappings().all())


def escape_alarm_query(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def alarm_search_event_types(value: str) -> tuple[int, ...]:
    query = value.casefold()
    return tuple(
        event_type
        for event_type, name in _EVENT_TYPE_NAMES.items()
        if query in name.casefold()
    )


def _has_control(value: str) -> bool:
    return any(ord(character) < 32 for character in value)
