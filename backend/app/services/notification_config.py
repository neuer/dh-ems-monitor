from __future__ import annotations

import json
import re
import secrets
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Callable, Literal, Protocol

from sqlalchemy import text

from app.services.pagination import bounded_offset
from sqlalchemy.exc import IntegrityError

from app.worker.notification_rendering import (
    render_alarm_notification,
    render_storm_notification,
)
from app.worker.notifications import NotificationInputError, Receiver


_sql_text = text
Channel = Literal["voice", "sms", "wecom", "email"]
NotificationKind = Literal[
    "alarm",
    "remind",
    "recover",
    "storm_summary",
    "selfmon",
    "test",
]

_CHANNELS = ("voice", "sms", "wecom", "email")
_CHANNEL_SET = frozenset(_CHANNELS)
_KINDS = frozenset(
    {
        "alarm",
        "remind",
        "recover",
        "storm_summary",
        "selfmon",
        "test",
    }
)
_STATUSES = frozenset(
    {"pending", "retrying", "sent", "failed", "cancelled", "unknown"}
)
_LINK = re.compile(r"(?i)(?:https?://|www\.)")
_SAFE_DETAIL = re.compile(r"^[a-z0-9_:;-]{1,128}$")


class InvalidNotificationConfigError(ValueError):
    """A notification configuration request is invalid."""


class NotificationConfigNotFoundError(LookupError):
    """A requested notification group or member does not exist."""


class NotificationConfigConflictError(RuntimeError):
    """A requested notification mutation conflicts with current state."""


class NotificationConfigDataError(RuntimeError):
    """Stored notification state violates the platform contract."""


class NotificationDeliveryExecutor(Protocol):
    async def deliver_one(
        self,
        notification_id: int,
        *,
        now: datetime,
    ) -> bool: ...


class DatabaseNotificationConfigService:
    def __init__(
        self,
        *,
        database: Any,
        delivery_executor: NotificationDeliveryExecutor | None = None,
        wall_clock: Callable[[], datetime] = (
            lambda: datetime.now(UTC)
        ),
    ) -> None:
        self._database = database
        self._delivery_executor = delivery_executor
        self._wall_clock = wall_clock

    async def matrix(self) -> list[dict[str, Any]]:
        async with self._database.session() as session:
            result = await session.execute(
                text(
                    """
                    SELECT level, voice, sms, wecom, email, group_id
                    FROM notify_matrix
                    ORDER BY level
                    """
                )
            )
        return _matrix_rows(result.mappings().all())

    async def update_matrix(
        self,
        rows: Sequence[Mapping[str, Any]],
        *,
        username: str,
        client_ip: str,
    ) -> list[dict[str, Any]]:
        normalized = _matrix_input(rows)
        identity = _identity(username, "username", maximum=128)
        peer = _identity(client_ip, "client_ip", maximum=256)
        current = _aware_utc(self._wall_clock())
        group_ids = sorted({row["group_id"] for row in normalized})
        async with self._database.session() as session:
            current_result = await session.execute(
                text(
                    """
                    SELECT level, voice, sms, wecom, email, group_id
                    FROM notify_matrix
                    ORDER BY level
                    FOR UPDATE
                    """
                )
            )
            before = _matrix_rows(current_result.mappings().all())
            group_result = await session.execute(
                text(
                    """
                    SELECT id
                    FROM notify_groups
                    WHERE id = ANY(CAST(:group_ids AS bigint[]))
                    ORDER BY id
                    """
                ),
                {"group_ids": group_ids},
            )
            try:
                found_ids = {
                    _positive_id(row.get("id"), "notify group id")
                    for row in group_result.mappings().all()
                }
            except InvalidNotificationConfigError as exc:
                raise NotificationConfigDataError(
                    "stored notification group id is invalid"
                ) from exc
            if found_ids != set(group_ids):
                raise NotificationConfigNotFoundError
            await session.execute(
                text(
                    """
                    UPDATE notify_matrix
                    SET voice = :voice,
                        sms = :sms,
                        wecom = :wecom,
                        email = :email,
                        group_id = :group_id
                    WHERE level = :level
                    """
                ),
                normalized,
            )
            await _audit(
                session,
                action="config_change",
                object_type="notify_matrix",
                object_id="all",
                before=before,
                after=normalized,
                username=identity,
                client_ip=peer,
                now=current,
            )
            await session.commit()
        return normalized

    async def groups(self) -> list[dict[str, Any]]:
        async with self._database.session() as session:
            rows = await _load_group_rows(session)
        return _group_rows(rows)

    async def create_group(
        self,
        *,
        name: str,
        members: Sequence[Mapping[str, Any]],
        username: str,
        client_ip: str,
    ) -> dict[str, Any]:
        group_name = _input_text(name, "group name", maximum=128)
        member_inputs = _member_inputs(members)
        identity = _identity(username, "username", maximum=128)
        peer = _identity(client_ip, "client_ip", maximum=256)
        current = _aware_utc(self._wall_clock())
        async with self._database.session() as session:
            try:
                inserted = await session.execute(
                    text(
                        """
                        INSERT INTO notify_groups(name)
                        VALUES (:name)
                        RETURNING id
                        """
                    ),
                    {"name": group_name},
                )
            except IntegrityError as exc:
                raise NotificationConfigConflictError from exc
            row = inserted.mappings().one_or_none()
            if row is None:
                raise NotificationConfigDataError(
                    "notification group insert failed"
                )
            try:
                group_id = _positive_id(
                    row.get("id"),
                    "notify group id",
                )
            except InvalidNotificationConfigError as exc:
                raise NotificationConfigDataError(
                    "notification group insert id is invalid"
                ) from exc
            await _insert_members(session, group_id, member_inputs)
            response = await _group_by_id(session, group_id)
            await _audit(
                session,
                action="config_change",
                object_type="notify_group",
                object_id=str(group_id),
                before=None,
                after=response,
                username=identity,
                client_ip=peer,
                now=current,
            )
            await session.commit()
        return response

    async def update_group(
        self,
        group_id: int,
        *,
        name: str,
        members: Sequence[Mapping[str, Any]],
        username: str,
        client_ip: str,
    ) -> dict[str, Any]:
        normalized_id = _positive_id(group_id, "notify group id")
        group_name = _input_text(name, "group name", maximum=128)
        member_inputs = _member_inputs(members)
        identity = _identity(username, "username", maximum=128)
        peer = _identity(client_ip, "client_ip", maximum=256)
        current = _aware_utc(self._wall_clock())
        async with self._database.session() as session:
            existing = await session.execute(
                text(
                    """
                    SELECT id
                    FROM notify_groups
                    WHERE id = :group_id
                    FOR UPDATE
                    """
                ),
                {"group_id": normalized_id},
            )
            if existing.mappings().one_or_none() is None:
                raise NotificationConfigNotFoundError
            before = await _group_by_id(session, normalized_id)
            try:
                changed = await session.execute(
                    text(
                        """
                        UPDATE notify_groups
                        SET name = :name
                        WHERE id = :group_id
                        """
                    ),
                    {
                        "group_id": normalized_id,
                        "name": group_name,
                    },
                )
            except IntegrityError as exc:
                raise NotificationConfigConflictError from exc
            if getattr(changed, "rowcount", 0) != 1:
                raise NotificationConfigDataError(
                    "notification group update failed"
                )
            await session.execute(
                text(
                    """
                    DELETE FROM notify_members
                    WHERE group_id = :group_id
                    """
                ),
                {"group_id": normalized_id},
            )
            await _insert_members(session, normalized_id, member_inputs)
            response = await _group_by_id(session, normalized_id)
            await _audit(
                session,
                action="config_change",
                object_type="notify_group",
                object_id=str(normalized_id),
                before=before,
                after=response,
                username=identity,
                client_ip=peer,
                now=current,
            )
            await session.commit()
        return response

    async def delete_group(
        self,
        group_id: int,
        *,
        username: str,
        client_ip: str,
    ) -> dict[str, bool]:
        normalized_id = _positive_id(group_id, "notify group id")
        identity = _identity(username, "username", maximum=128)
        peer = _identity(client_ip, "client_ip", maximum=256)
        current = _aware_utc(self._wall_clock())
        async with self._database.session() as session:
            existing = await session.execute(
                text(
                    """
                    SELECT id
                    FROM notify_groups
                    WHERE id = :group_id
                    FOR UPDATE
                    """
                ),
                {"group_id": normalized_id},
            )
            if existing.mappings().one_or_none() is None:
                raise NotificationConfigNotFoundError
            before = await _group_by_id(session, normalized_id)
            referenced = await session.execute(
                text(
                    """
                    SELECT 1
                    FROM notify_matrix
                    WHERE group_id = :group_id
                    LIMIT 1
                    """
                ),
                {"group_id": normalized_id},
            )
            if referenced.mappings().one_or_none() is not None:
                raise NotificationConfigConflictError
            deleted = await session.execute(
                text(
                    """
                    DELETE FROM notify_groups
                    WHERE id = :group_id
                    """
                ),
                {"group_id": normalized_id},
            )
            if getattr(deleted, "rowcount", 0) != 1:
                raise NotificationConfigDataError(
                    "notification group delete failed"
                )
            await _audit(
                session,
                action="config_change",
                object_type="notify_group",
                object_id=str(normalized_id),
                before=before,
                after=None,
                username=identity,
                client_ip=peer,
                now=current,
            )
            await session.commit()
        return {"ok": True}

    async def logs(
        self,
        *,
        channel: str | None,
        status: str | None,
        kind: str | None,
        q: str,
        page: int,
        page_size: int,
    ) -> dict[str, Any]:
        normalized_channel = _optional_choice(
            channel,
            _CHANNEL_SET,
            "channel",
        )
        normalized_status = _optional_choice(
            status,
            _STATUSES,
            "status",
        )
        normalized_kind = _optional_choice(kind, _KINDS, "kind")
        query = _input_text(
            q,
            "query",
            maximum=128,
            allow_empty=True,
        )
        normalized_page = _bounded_int(
            page,
            "page",
            minimum=1,
            maximum=1_000_000,
        )
        normalized_page_size = _bounded_int(
            page_size,
            "page_size",
            minimum=1,
            maximum=200,
        )
        where, params = _notification_filters(
            channel=normalized_channel,
            status=normalized_status,
            kind=normalized_kind,
            query=query,
        )
        async with self._database.session() as session:
            count_result = await session.execute(
                text(
                    f"""
                    SELECT count(*)
                    FROM notifications AS notification
                    LEFT JOIN alarms AS alarm
                      ON alarm.guid = notification.alarm_guid
                    WHERE {where}
                    """
                ),
                params,
            )
            total = count_result.scalar_one()
            if (
                isinstance(total, bool)
                or not isinstance(total, int)
                or total < 0
            ):
                raise NotificationConfigDataError(
                    "notification log count is invalid"
                )
            page_result = await session.execute(
                text(
                    f"""
                    SELECT
                      notification.id,
                      notification.alarm_guid,
                      alarm.content AS alarm_content,
                      notification.kind,
                      notification.channel,
                      notification.receiver,
                      notification.status,
                      notification.attempt,
                      notification.next_attempt_at,
                      notification.sent_at,
                      notification.error,
                      notification.detail,
                      notification.cost_ms,
                      notification.created_at
                    FROM notifications AS notification
                    LEFT JOIN alarms AS alarm
                      ON alarm.guid = notification.alarm_guid
                    WHERE {where}
                    ORDER BY notification.created_at DESC,
                             notification.id DESC
                    LIMIT :limit OFFSET :offset
                    """
                ),
                {
                    **params,
                    "limit": normalized_page_size,
                    "offset": bounded_offset(
                        normalized_page,
                        normalized_page_size,
                    ),
                },
            )
        return {
            "total": total,
            "page": normalized_page,
            "page_size": normalized_page_size,
            "items": [
                _notification_log(row)
                for row in page_result.mappings().all()
            ],
        }

    async def template_preview(self, *, level: int) -> dict[str, Any]:
        normalized_level = _bounded_int(
            level,
            "level",
            minimum=1,
            maximum=5,
        )
        occurred_at = datetime(2026, 7, 26, 8, 30, tzinfo=UTC)
        sample = {
            "guid": "preview-alarm-guid",
            "resource_id": "0_0001_1_1_0",
            "level": normalized_level,
            "content": "UPS 输出电压过高",
            "snapshot": "235.6 V",
            "event_time": occurred_at,
            "event_location": "园区A / 1号楼 / 3层机房",
            "recover_time": occurred_at + timedelta(minutes=8),
        }
        recovered_at = occurred_at + timedelta(minutes=8)
        return {
            "level": normalized_level,
            "alarm": render_alarm_notification(
                sample,
                kind="alarm",
                level=normalized_level,
                occurred_at=occurred_at,
            ),
            "remind": render_alarm_notification(
                sample,
                kind="remind",
                level=normalized_level,
                occurred_at=occurred_at,
            ),
            "recover": render_alarm_notification(
                sample,
                kind="recover",
                level=normalized_level,
                occurred_at=occurred_at,
                recovered_at=recovered_at,
            ),
            "storm_summary": render_storm_notification(
                {
                    "level_counts": {
                        str(normalized_level): 52,
                    },
                    "device_counts": {"1#UPS": 31, "2#UPS": 21},
                },
                alarm_count=52,
                window_start=occurred_at,
                window_end=occurred_at + timedelta(minutes=5),
            ),
        }

    async def test(
        self,
        *,
        channel: str,
        member_id: int,
        text: str,
        username: str,
        client_ip: str,
    ) -> dict[str, Any]:
        normalized_channel = _channel(channel)
        normalized_member_id = _positive_id(
            member_id,
            "notify member id",
        )
        body = _input_text(
            text,
            "notification text",
            minimum=1,
            maximum=500,
            allow_newline=True,
        )
        if _LINK.search(body):
            raise InvalidNotificationConfigError(
                "notification test text cannot contain links"
            )
        identity = _identity(username, "username", maximum=128)
        peer = _identity(client_ip, "client_ip", maximum=256)
        current = _aware_utc(self._wall_clock())
        async with self._database.session() as session:
            member_result = await session.execute(
                _sql_text(
                    """
                    SELECT id, name, phone, email, wecom, enabled
                    FROM notify_members
                    WHERE id = :member_id
                    """
                ),
                {"member_id": normalized_member_id},
            )
            raw_member = member_result.mappings().one_or_none()
            if raw_member is None:
                raise NotificationConfigNotFoundError
            try:
                member = _member_receiver(raw_member)
            except InvalidNotificationConfigError as exc:
                raise NotificationConfigDataError(
                    "stored notification member is invalid"
                ) from exc
            if raw_member.get("enabled") is not True:
                raise NotificationConfigConflictError
            receiver = member.contact_for(normalized_channel)
            if receiver is None:
                raise InvalidNotificationConfigError(
                    "member has no contact for notification channel"
                )
            inserted = await session.execute(
                _sql_text(
                    """
                    INSERT INTO notifications (
                      dedupe_key, alarm_guid, kind, channel,
                      receiver, text, next_attempt_at,
                      created_at, updated_at
                    )
                    VALUES (
                      :dedupe_key, NULL, 'test', :channel,
                      :receiver, :text, :fallback_at,
                      :now, :now
                    )
                    RETURNING id
                    """
                ),
                {
                    "dedupe_key": (
                        "notification:test:"
                        f"{secrets.token_urlsafe(24)}"
                    ),
                    "channel": normalized_channel,
                    "receiver": receiver,
                    "text": body,
                    "fallback_at": current + timedelta(seconds=30),
                    "now": current,
                },
            )
            inserted_row = inserted.mappings().one_or_none()
            if inserted_row is None:
                raise NotificationConfigDataError(
                    "notification test insert failed"
                )
            try:
                notification_id = _positive_id(
                    inserted_row.get("id"),
                    "notification id",
                )
            except InvalidNotificationConfigError as exc:
                raise NotificationConfigDataError(
                    "notification test insert id is invalid"
                ) from exc
            await _audit(
                session,
                action="notify_test",
                object_type="notification",
                object_id=str(notification_id),
                before=None,
                after={
                    "notification_id": notification_id,
                    "channel": normalized_channel,
                    "member_id": normalized_member_id,
                },
                username=identity,
                client_ip=peer,
                now=current,
            )
            await session.commit()
        if self._delivery_executor is None:
            raise NotificationConfigDataError(
                "notification test executor is unavailable"
            )
        await self._delivery_executor.deliver_one(
            notification_id,
            now=current,
        )
        return await self._notification_by_id(notification_id)

    async def _notification_by_id(
        self,
        notification_id: int,
    ) -> dict[str, Any]:
        async with self._database.session() as session:
            result = await session.execute(
                text(
                    """
                    SELECT
                      notification.id,
                      notification.alarm_guid,
                      alarm.content AS alarm_content,
                      notification.kind,
                      notification.channel,
                      notification.receiver,
                      notification.status,
                      notification.attempt,
                      notification.next_attempt_at,
                      notification.sent_at,
                      notification.error,
                      notification.detail,
                      notification.cost_ms,
                      notification.created_at
                    FROM notifications AS notification
                    LEFT JOIN alarms AS alarm
                      ON alarm.guid = notification.alarm_guid
                    WHERE notification.id = :notification_id
                    """
                ),
                {"notification_id": notification_id},
            )
            row = result.mappings().one_or_none()
        if row is None:
            raise NotificationConfigDataError(
                "notification test log is missing"
            )
        return _notification_log(row)


async def _load_group_rows(session: Any) -> list[Mapping[str, Any]]:
    result = await session.execute(
        text(
            """
            SELECT
              group_row.id AS group_id,
              group_row.name AS group_name,
              member.id AS member_id,
              member.name AS member_name,
              member.phone,
              member.email,
              member.wecom,
              member.enabled
            FROM notify_groups AS group_row
            LEFT JOIN notify_members AS member
              ON member.group_id = group_row.id
            ORDER BY group_row.id, member.id
            """
        )
    )
    return result.mappings().all()


async def _group_by_id(
    session: Any,
    group_id: int,
) -> dict[str, Any]:
    result = await session.execute(
        text(
            """
            SELECT
              group_row.id AS group_id,
              group_row.name AS group_name,
              member.id AS member_id,
              member.name AS member_name,
              member.phone,
              member.email,
              member.wecom,
              member.enabled
            FROM notify_groups AS group_row
            LEFT JOIN notify_members AS member
              ON member.group_id = group_row.id
            WHERE group_row.id = :group_id
            ORDER BY member.id
            """
        ),
        {"group_id": group_id},
    )
    groups = _group_rows(result.mappings().all())
    if len(groups) != 1:
        raise NotificationConfigDataError(
            "notification group response is invalid"
        )
    return groups[0]


async def _insert_members(
    session: Any,
    group_id: int,
    members: list[dict[str, Any]],
) -> None:
    if not members:
        return
    await session.execute(
        text(
            """
            INSERT INTO notify_members (
              group_id, name, phone, email, wecom, enabled
            )
            VALUES (
              :group_id, :name, :phone, :email, :wecom, :enabled
            )
            """
        ),
        [
            {"group_id": group_id, **member}
            for member in members
        ],
    )


async def _audit(
    session: Any,
    *,
    action: str,
    object_type: str,
    object_id: str,
    before: Any,
    after: Any,
    username: str,
    client_ip: str,
    now: datetime,
) -> None:
    await session.execute(
        text(
            """
            INSERT INTO audit_logs (
              created_at, username, action, object_type, object_id,
              before, after, client_ip
            )
            VALUES (
              :now, :username, :action, :object_type, :object_id,
              CAST(:before AS jsonb), CAST(:after AS jsonb), :client_ip
            )
            """
        ),
        {
            "now": now,
            "username": username,
            "action": action,
            "object_type": object_type,
            "object_id": object_id,
            "before": (
                None
                if before is None
                else json.dumps(
                    before,
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            ),
            "after": (
                None
                if after is None
                else json.dumps(
                    after,
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            ),
            "client_ip": client_ip,
        },
    )


def _matrix_input(
    rows: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    if (
        isinstance(rows, (str, bytes))
        or not isinstance(rows, Sequence)
        or len(rows) != 5
    ):
        raise InvalidNotificationConfigError(
            "notification matrix must contain five rows"
        )
    normalized = [_matrix_row(row) for row in rows]
    normalized.sort(key=lambda row: row["level"])
    if [row["level"] for row in normalized] != [1, 2, 3, 4, 5]:
        raise InvalidNotificationConfigError(
            "notification matrix levels are invalid"
        )
    return normalized


def _matrix_rows(
    rows: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    try:
        normalized = [_matrix_row(row) for row in rows]
        normalized.sort(key=lambda row: row["level"])
    except InvalidNotificationConfigError as exc:
        raise NotificationConfigDataError(
            "stored notification matrix is invalid"
        ) from exc
    if [row["level"] for row in normalized] != [1, 2, 3, 4, 5]:
        raise NotificationConfigDataError(
            "stored notification matrix is incomplete"
        )
    return normalized


def _matrix_row(row: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(row, Mapping):
        raise InvalidNotificationConfigError(
            "notification matrix row is invalid"
        )
    level = _bounded_int(
        row.get("level"),
        "level",
        minimum=1,
        maximum=5,
    )
    group_id = _positive_id(row.get("group_id"), "notify group id")
    values: dict[str, Any] = {
        "level": level,
        "group_id": group_id,
    }
    for channel in _CHANNELS:
        value = row.get(channel)
        if not isinstance(value, bool):
            raise InvalidNotificationConfigError(
                "notification matrix channel is invalid"
            )
        values[channel] = value
    return {
        "level": values["level"],
        "voice": values["voice"],
        "sms": values["sms"],
        "wecom": values["wecom"],
        "email": values["email"],
        "group_id": values["group_id"],
    }


def _member_inputs(
    rows: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    if (
        isinstance(rows, (str, bytes))
        or not isinstance(rows, Sequence)
        or len(rows) > 100
    ):
        raise InvalidNotificationConfigError(
            "notification group members are invalid"
        )
    normalized: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, Mapping):
            raise InvalidNotificationConfigError(
                "notification member is invalid"
            )
        name = _input_text(
            row.get("name"),
            "member name",
            maximum=128,
        )
        key = name.casefold()
        if key in seen:
            raise InvalidNotificationConfigError(
                "notification member name is duplicated"
            )
        seen.add(key)
        phone = _optional_contact(row.get("phone"), "phone", 32)
        email = _optional_contact(row.get("email"), "email", 320)
        wecom = _optional_contact(row.get("wecom"), "wecom", 64)
        enabled = row.get("enabled", True)
        if not isinstance(enabled, bool):
            raise InvalidNotificationConfigError(
                "notification member enabled is invalid"
            )
        try:
            Receiver(
                name=name,
                phone=phone,
                email=email,
                wecom_account=wecom,
            )
        except NotificationInputError as exc:
            raise InvalidNotificationConfigError(
                "notification member contact is invalid"
            ) from exc
        if phone is None and email is None and wecom is None:
            raise InvalidNotificationConfigError(
                "notification member requires a contact"
            )
        normalized.append(
            {
                "name": name,
                "phone": phone,
                "email": email,
                "wecom": wecom,
                "enabled": enabled,
            }
        )
    return normalized


def _group_rows(
    rows: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    groups: list[dict[str, Any]] = []
    by_id: dict[int, dict[str, Any]] = {}
    member_ids: set[int] = set()
    for row in rows:
        try:
            group_id = _positive_id(
                row.get("group_id"),
                "notify group id",
            )
            group_name = _input_text(
                row.get("group_name"),
                "group name",
                maximum=128,
            )
        except InvalidNotificationConfigError as exc:
            raise NotificationConfigDataError(
                "stored notification group is invalid"
            ) from exc
        group = by_id.get(group_id)
        if group is None:
            group = {
                "id": group_id,
                "name": group_name,
                "members": [],
            }
            by_id[group_id] = group
            groups.append(group)
        elif group["name"] != group_name:
            raise NotificationConfigDataError(
                "stored notification group name is inconsistent"
            )
        raw_member_id = row.get("member_id")
        if raw_member_id is None:
            continue
        try:
            member_id = _positive_id(
                raw_member_id,
                "notify member id",
            )
        except InvalidNotificationConfigError as exc:
            raise NotificationConfigDataError(
                "stored notification member id is invalid"
            ) from exc
        if member_id in member_ids:
            raise NotificationConfigDataError(
                "stored notification member is duplicated"
            )
        member_ids.add(member_id)
        try:
            receiver = _member_receiver(
                {
                    "name": row.get("member_name"),
                    "phone": row.get("phone"),
                    "email": row.get("email"),
                    "wecom": row.get("wecom"),
                    "enabled": row.get("enabled"),
                }
            )
        except InvalidNotificationConfigError as exc:
            raise NotificationConfigDataError(
                "stored notification member is invalid"
            ) from exc
        group["members"].append(
            {
                "id": member_id,
                "name": receiver.name,
                "phone": receiver.phone,
                "email": receiver.email,
                "wecom": receiver.wecom_account,
                "enabled": row.get("enabled"),
            }
        )
    return groups


def _member_receiver(row: Mapping[str, Any]) -> Receiver:
    name = _input_text(row.get("name"), "member name", maximum=128)
    phone = _optional_contact(row.get("phone"), "phone", 32)
    email = _optional_contact(row.get("email"), "email", 320)
    wecom = _optional_contact(row.get("wecom"), "wecom", 64)
    enabled = row.get("enabled")
    if not isinstance(enabled, bool):
        raise InvalidNotificationConfigError(
            "notification member enabled is invalid"
        )
    try:
        return Receiver(
            name=name,
            phone=phone,
            email=email,
            wecom_account=wecom,
        )
    except NotificationInputError as exc:
        raise InvalidNotificationConfigError(
            "notification member contact is invalid"
        ) from exc


def _notification_filters(
    *,
    channel: str | None,
    status: str | None,
    kind: str | None,
    query: str,
) -> tuple[str, dict[str, Any]]:
    clauses = ["TRUE"]
    params: dict[str, Any] = {}
    for name, value in (
        ("channel", channel),
        ("status", status),
        ("kind", kind),
    ):
        if value is not None:
            clauses.append(f"notification.{name} = :{name}")
            params[name] = value
    if query:
        clauses.append(
            """
            (
              notification.receiver ILIKE :query ESCAPE '\\'
              OR notification.alarm_guid ILIKE :query ESCAPE '\\'
              OR alarm.content ILIKE :query ESCAPE '\\'
              OR alarm.resource_id ILIKE :query ESCAPE '\\'
              OR alarm.event_location ILIKE :query ESCAPE '\\'
            )
            """
        )
        params["query"] = f"%{_escape_like(query)}%"
    return " AND ".join(clauses), params


def _notification_log(row: Mapping[str, Any]) -> dict[str, Any]:
    try:
        notification_id = _positive_id(
            row.get("id"),
            "notification id",
        )
        receiver = _input_text(
            row.get("receiver"),
            "receiver",
            maximum=320,
        )
        attempt = _bounded_int(
            row.get("attempt"),
            "attempt",
            minimum=0,
            maximum=32_767,
        )
    except InvalidNotificationConfigError as exc:
        raise NotificationConfigDataError(
            "stored notification log is invalid"
        ) from exc
    alarm_guid = _optional_text(
        row.get("alarm_guid"),
        "alarm guid",
        maximum=256,
    )
    alarm_content = _optional_text(
        row.get("alarm_content"),
        "alarm content",
        maximum=4_096,
        allow_newline=True,
    )
    kind = _stored_choice(row.get("kind"), _KINDS, "kind")
    channel = _stored_choice(
        row.get("channel"),
        _CHANNEL_SET,
        "channel",
    )
    status = _stored_choice(
        row.get("status"),
        _STATUSES,
        "status",
    )
    next_attempt_at = _optional_time(
        row.get("next_attempt_at"),
        "next_attempt_at",
    )
    sent_at = _optional_time(row.get("sent_at"), "sent_at")
    error = _optional_detail(row.get("error"), "error")
    detail = _optional_detail(row.get("detail"), "detail")
    cost_ms = _optional_int(
        row.get("cost_ms"),
        "cost_ms",
        minimum=0,
        maximum=2_147_483_647,
    )
    created_at = _stored_time(row.get("created_at"), "created_at")
    return {
        "id": notification_id,
        "alarm_guid": alarm_guid,
        "alarm_content": alarm_content,
        "kind": kind,
        "channel": channel,
        "receiver": receiver,
        "status": status,
        "attempt": attempt,
        "next_attempt_at": next_attempt_at,
        "sent_at": sent_at,
        "error": error,
        "detail": detail,
        "cost_ms": cost_ms,
        "created_at": created_at,
    }


def _channel(value: object) -> Channel:
    if not isinstance(value, str) or value not in _CHANNEL_SET:
        raise InvalidNotificationConfigError(
            "notification channel is invalid"
        )
    return value  # type: ignore[return-value]


def _optional_choice(
    value: object,
    allowed: frozenset[str],
    field: str,
) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or value not in allowed:
        raise InvalidNotificationConfigError(
            f"notification {field} is invalid"
        )
    return value


def _stored_choice(
    value: object,
    allowed: frozenset[str],
    field: str,
) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise NotificationConfigDataError(
            f"stored notification {field} is invalid"
        )
    return value


def _input_text(
    value: object,
    field: str,
    *,
    maximum: int,
    minimum: int = 1,
    allow_empty: bool = False,
    allow_newline: bool = False,
) -> str:
    if not isinstance(value, str):
        raise InvalidNotificationConfigError(
            f"notification {field} is invalid"
        )
    normalized = value.strip()
    if (
        (not normalized and not allow_empty)
        or len(normalized) < (0 if allow_empty else minimum)
        or len(normalized) > maximum
        or any(
            ord(character) < 32
            and not (
                allow_newline
                and character in {"\n", "\t"}
            )
            for character in normalized
        )
    ):
        raise InvalidNotificationConfigError(
            f"notification {field} is invalid"
        )
    return normalized


def _optional_contact(
    value: object,
    field: str,
    maximum: int,
) -> str | None:
    if value is None:
        return None
    normalized = _input_text(
        value,
        field,
        maximum=maximum,
        allow_empty=True,
    )
    return normalized or None


def _optional_text(
    value: object,
    field: str,
    *,
    maximum: int,
    allow_newline: bool = False,
) -> str | None:
    if value is None:
        return None
    try:
        return _input_text(
            value,
            field,
            maximum=maximum,
            allow_newline=allow_newline,
        )
    except InvalidNotificationConfigError as exc:
        raise NotificationConfigDataError(
            f"stored notification {field} is invalid"
        ) from exc


def _optional_detail(value: object, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not _SAFE_DETAIL.fullmatch(value):
        raise NotificationConfigDataError(
            f"stored notification {field} is invalid"
        )
    return value


def _identity(value: object, field: str, *, maximum: int) -> str:
    return _input_text(value, field, maximum=maximum)


def _positive_id(value: object, field: str) -> int:
    return _bounded_int(
        value,
        field,
        minimum=1,
        maximum=9_223_372_036_854_775_807,
    )


def _bounded_int(
    value: object,
    field: str,
    *,
    minimum: int,
    maximum: int,
) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not minimum <= value <= maximum
    ):
        raise InvalidNotificationConfigError(
            f"notification {field} is invalid"
        )
    return value


def _optional_int(
    value: object,
    field: str,
    *,
    minimum: int,
    maximum: int,
) -> int | None:
    if value is None:
        return None
    try:
        return _bounded_int(
            value,
            field,
            minimum=minimum,
            maximum=maximum,
        )
    except InvalidNotificationConfigError as exc:
        raise NotificationConfigDataError(
            f"stored notification {field} is invalid"
        ) from exc


def _stored_time(value: object, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise NotificationConfigDataError(
            f"stored notification {field} is invalid"
        )
    return value.astimezone(UTC)


def _optional_time(value: object, field: str) -> datetime | None:
    if value is None:
        return None
    return _stored_time(value, field)


def _aware_utc(value: object) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError("notification time must be timezone-aware")
    return value.astimezone(UTC)


def _escape_like(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace("%", "\\%")
        .replace("_", "\\_")
    )
