from __future__ import annotations

import asyncio
import logging
import math
import re
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Protocol
from zoneinfo import ZoneInfo

from sqlalchemy import text

from app.schemas.ems_alarm import AlarmMessage
from app.services.notification_state import cancel_pending_reminders
from app.worker.notifications import (
    NotificationAdapter,
    NotificationInputError,
    Receiver,
    SendResult,
)


LOGGER = logging.getLogger(__name__)
SHANGHAI = ZoneInfo("Asia/Shanghai")

_CHANNELS = ("voice", "sms", "wecom", "email")
_CHANNEL_SET = frozenset(_CHANNELS)
_LINK = re.compile(r"(?i)(?:https?://|www\.)[^\s]*")
_DETAIL = re.compile(r"^[a-z0-9_:;-]{1,128}$")
_RETRY_DELAYS = (
    timedelta(minutes=1),
    timedelta(minutes=5),
    timedelta(minutes=15),
)
# Voice stays at one: a duplicate or interleaved call is the most disruptive
# outcome, and the provider is the slowest link anyway.
_DEFAULT_CHANNEL_CONCURRENCY: dict[str, int] = {
    "voice": 1,
    "sms": 4,
    "wecom": 4,
    "email": 2,
}

_CIRCUIT_THRESHOLD = 10
_CIRCUIT_COOLDOWN = timedelta(minutes=5)


class NotificationPipelineConfigError(RuntimeError):
    """Stored routing configuration is incomplete or invalid."""


@dataclass(frozen=True, slots=True)
class FailureTransition:
    status: Literal["retrying", "failed"]
    next_attempt_at: datetime | None


@dataclass(frozen=True, slots=True)
class NotificationIntent:
    dedupe_key: str
    alarm_guid: str | None
    kind: str
    channel: str
    receiver: str
    text: str


class ChannelHealthReporter(Protocol):
    async def opened(self, channel: str, now: datetime) -> None: ...

    async def recovered(self, channel: str, now: datetime) -> None: ...


class PlatformChannelHealthReporter:
    def __init__(self, publisher: Any) -> None:
        self._publisher = publisher

    async def opened(self, channel: str, now: datetime) -> None:
        await self._publisher.occur(
            f"notification_channel_{channel}",
            reason=f"通知渠道 {channel} 连续失败，已熔断",
            level=1,
            event_time=now,
        )

    async def recovered(self, channel: str, now: datetime) -> None:
        await self._publisher.recover(
            f"notification_channel_{channel}",
            event_time=now,
            description=f"通知渠道 {channel} 已恢复",
        )


class DatabaseNotificationPipeline:
    def __init__(
        self,
        *,
        database: Any,
        adapters: Mapping[str, NotificationAdapter],
        reporter: ChannelHealthReporter | None = None,
        channel_concurrency: Mapping[str, int] | None = None,
    ) -> None:
        self._database = database
        self._adapters = dict(adapters)
        self._reporter = reporter
        # Per-channel pool sizes. SMTP and the HTTP adapters can each block for
        # ten seconds, so a channel gets its own budget rather than sharing one
        # serial queue with every other channel (issue #59).
        self._channel_concurrency = dict(
            channel_concurrency or _DEFAULT_CHANNEL_CONCURRENCY
        )

    def replace_adapters(
        self,
        adapters: Mapping[str, NotificationAdapter],
    ) -> None:
        self._adapters = dict(adapters)

    @property
    def channel_concurrency(self) -> dict[str, int]:
        return dict(self._channel_concurrency)

    async def route_lifecycle(
        self,
        session: Any,
        message: AlarmMessage,
        row: Mapping[str, Any],
    ) -> int:
        if message.msg_type == 1:
            await cancel_pending_reminders(
                session,
                alarm_guids=[message.guid],
                now=message.lifecycle_time or datetime.now(UTC),
                detail="alarm_recovered",
            )
            return await self._route_recover_notice(session, row)
        if message.msg_type != 0:
            return 0
        if _eligible_occurrence(row):
            kind = (
                "selfmon"
                if row.get("resource_kind") == "platform"
                else "alarm"
            )
            return await self._route_level(
                session,
                row=row,
                kind=kind,
                source_key=f"alarm:{message.guid}:{kind}",
                channels=None,
                body=render_alarm_notification(row, kind=kind),
            )
        # recover-before-occur: skeleton recovery suppressed notify; when
        # occurrence completes a already-recovered row, emit recover_notice
        # so SOC is not left without a recovery signal (issue #8 / DEC-043).
        if _eligible_recovery(row):
            return await self._route_recover_notice(session, row)
        return 0

    async def _route_recover_notice(
        self,
        session: Any,
        row: Mapping[str, Any],
    ) -> int:
        if not _eligible_recovery(row):
            return 0
        setting = await _load_setting(
            session,
            "recover_notice",
        )
        enabled, levels, channels = _recover_setting(setting)
        level = _alarm_level(row)
        if not enabled or level not in levels:
            return 0
        return await self._route_level(
            session,
            row=row,
            kind="recover",
            source_key=f"alarm:{row['guid']}:recover",
            channels=channels,
            body=render_alarm_notification(row, kind="recover"),
        )

    async def route_due_reminders(
        self,
        now: datetime,
        *,
        limit: int = 100,
    ) -> int:
        normalized_now = _aware_utc(now, "reminder now")
        bounded_limit = _bounded_limit(limit)
        async with self._database.session() as session:
            setting = await _load_setting(session, "remind")
            levels, interval = _remind_setting(setting)
            result = await session.execute(
                text(
                    """
                    SELECT
                      a.guid, a.resource_id, a.resource_kind, a.occurred,
                      a.level, a.event_type, a.content, a.snapshot,
                      a.event_time, a.event_location, a.event_source,
                      a.masked, a.silenced, a.storm_merged,
                      a.dedup_parent_guid, a.recovered, a.recover_time,
                      a.acked, a.manual_closed,
                      a.remind_count, a.last_remind_at
                    FROM alarms AS a
                    WHERE a.occurred
                      AND NOT a.recovered
                      AND NOT a.acked
                      AND NOT a.manual_closed
                      AND NOT a.masked
                      AND NOT a.silenced
                      AND NOT a.storm_merged
                      AND a.dedup_parent_guid IS NULL
                      AND a.level = ANY(CAST(:levels AS smallint[]))
                      AND COALESCE(a.last_remind_at, a.event_time)
                          <= :due_before
                    ORDER BY
                      COALESCE(a.last_remind_at, a.event_time),
                      a.guid
                    FOR UPDATE SKIP LOCKED
                    LIMIT :limit
                    """
                ),
                {
                    "levels": list(levels),
                    "due_before": normalized_now - interval,
                    "limit": bounded_limit,
                },
            )
            routed = 0
            for raw in result.mappings().all():
                row = dict(raw)
                guid = _stored_text(
                    row.get("guid"),
                    "alarm guid",
                    maximum=256,
                )
                remind_count = _nonnegative_integer(
                    row.get("remind_count"),
                    "alarm remind_count",
                )
                sequence = remind_count + 1
                inserted = await self._route_level(
                    session,
                    row=row,
                    kind="remind",
                    source_key=(
                        f"alarm:{guid}:remind:{sequence}"
                    ),
                    channels=None,
                    body=render_alarm_notification(row, kind="remind"),
                )
                await session.execute(
                    text(
                        """
                        UPDATE alarms
                        SET last_remind_at = :last_remind_at,
                            remind_count = :remind_count,
                            updated_at = :last_remind_at
                        WHERE guid = :guid
                          AND occurred
                          AND NOT recovered
                          AND NOT acked
                          AND NOT manual_closed
                          AND NOT silenced
                          AND NOT storm_merged
                        """
                    ),
                    {
                        "guid": guid,
                        "last_remind_at": normalized_now,
                        "remind_count": (
                            sequence if inserted else remind_count
                        ),
                    },
                )
                routed += inserted
            await session.commit()
            return routed

    async def route_due_storm_summaries(
        self,
        now: datetime,
        *,
        limit: int = 100,
    ) -> int:
        normalized_now = _aware_utc(now, "storm route now")
        bounded_limit = _bounded_limit(limit)
        async with self._database.session() as session:
            result = await session.execute(
                text(
                    """
                    SELECT
                      id, window_start, window_end,
                      first_event_at, last_event_at,
                      alarm_count, level_counts, device_counts
                    FROM storm_summary_outbox
                    WHERE routed_at IS NULL
                    ORDER BY created_at, id
                    FOR UPDATE SKIP LOCKED
                    LIMIT :limit
                    """
                ),
                {"limit": bounded_limit},
            )
            routed = 0
            for raw in result.mappings().all():
                summary = dict(raw)
                summary_id = _positive_integer(
                    summary.get("id"),
                    "storm summary id",
                )
                level = _summary_level(summary.get("level_counts"))
                row = {
                    "guid": None,
                    "level": level,
                }
                inserted = await self._route_level(
                    session,
                    row=row,
                    kind="storm_summary",
                    source_key=f"storm:{summary_id}",
                    channels=None,
                    body=render_storm_notification(summary),
                )
                await session.execute(
                    text(
                        """
                        UPDATE storm_summary_outbox
                        SET routed_at = :routed_at
                        WHERE id = :summary_id
                          AND routed_at IS NULL
                        """
                    ),
                    {
                        "summary_id": summary_id,
                        "routed_at": normalized_now,
                    },
                )
                routed += inserted
            await session.commit()
            return routed

    async def deliver_due(
        self,
        now: datetime,
        *,
        limit: int = 100,
    ) -> int:
        """Drain every channel in parallel within one round.

        Issue #59: draining one global queue serially let a single slow
        provider -- an HTTP adapter and SMTP both wait up to ten seconds --
        hold up every other channel behind it, because each receiver and
        channel is its own row.
        """
        normalized_now = _aware_utc(now, "delivery now")
        bounded_limit = _bounded_limit(limit)
        await self._prepare_round(normalized_now)
        channels = sorted(self._adapters)
        if not channels:
            return 0
        per_channel = max(1, bounded_limit // len(channels))
        counts = await asyncio.gather(
            *(
                self._drain_channel(
                    normalized_now,
                    channel=channel,
                    limit=per_channel,
                )
                for channel in channels
            ),
            return_exceptions=True,
        )
        processed = 0
        for channel, count in zip(channels, counts, strict=True):
            if isinstance(count, BaseException):
                if isinstance(count, asyncio.CancelledError):
                    raise count
                # One channel failing must not lose the others' progress; the
                # stale-claim reclaim converges whatever it left behind.
                LOGGER.warning(
                    "notification channel drain failed channel=%s error_type=%s",
                    channel,
                    type(count).__name__,
                )
                continue
            processed += count
        return processed

    async def _drain_channel(
        self,
        now: datetime,
        *,
        channel: str,
        limit: int,
    ) -> int:
        """Run this channel's own bounded pool, isolated from the others."""
        concurrency = min(
            limit,
            max(1, self._channel_concurrency.get(channel, 1)),
        )
        budget = limit
        lock = asyncio.Lock()
        processed = 0

        async def worker() -> None:
            nonlocal budget, processed
            while True:
                async with lock:
                    if budget <= 0:
                        return
                    budget -= 1
                delivered = await self._deliver_one(
                    now,
                    channel_filter=channel,
                )
                if not delivered:
                    async with lock:
                        # Nothing left for this channel; release the rest of
                        # the budget so siblings stop immediately too.
                        budget = 0
                    return
                async with lock:
                    processed += 1

        await asyncio.gather(*(worker() for _ in range(concurrency)))
        return processed

    async def deliver_one(
        self,
        notification_id: int,
        *,
        now: datetime,
    ) -> bool:
        normalized_id = _positive_integer(
            notification_id,
            "notification id",
        )
        normalized_now = _aware_utc(now, "delivery now")
        await self._prepare_round(normalized_now)
        return await self._deliver_one(
            normalized_now,
            notification_id=normalized_id,
        )

    async def _route_level(
        self,
        session: Any,
        *,
        row: Mapping[str, Any],
        kind: str,
        source_key: str,
        channels: Sequence[str] | None,
        body: str,
    ) -> int:
        level = _alarm_level(row)
        result = await session.execute(
            text(
                """
                SELECT
                  member.id AS member_id,
                  member.name,
                  member.phone,
                  member.email,
                  member.wecom,
                  matrix.voice,
                  matrix.sms,
                  matrix.wecom AS wecom_enabled,
                  matrix.email AS email_enabled
                FROM notify_matrix AS matrix
                JOIN notify_members AS member
                  ON member.group_id = matrix.group_id
                WHERE matrix.level = :level
                  AND member.enabled
                ORDER BY member.id
                """
            ),
            {"level": level},
        )
        selected = (
            _channel_sequence(channels)
            if channels is not None
            else None
        )
        intents: list[NotificationIntent] = []
        for raw_member in result.mappings().all():
            intents.extend(
                _member_intents(
                    row=raw_member,
                    selected=selected,
                    source_key=source_key,
                    alarm_guid=_optional_guid(row.get("guid")),
                    kind=kind,
                    body=body,
                )
            )
        if not intents:
            return 0
        params = [
            {
                "dedupe_key": intent.dedupe_key,
                "alarm_guid": intent.alarm_guid,
                "kind": intent.kind,
                "channel": intent.channel,
                "receiver": intent.receiver,
                "text": intent.text,
            }
            for intent in intents
        ]
        insert_result = await session.execute(
            text(
                """
                INSERT INTO notifications (
                  dedupe_key, alarm_guid, kind,
                  channel, receiver, text
                )
                VALUES (
                  :dedupe_key, :alarm_guid, :kind,
                  :channel, :receiver, :text
                )
                ON CONFLICT (dedupe_key) DO NOTHING
                """
            ),
            params,
        )
        rowcount = getattr(insert_result, "rowcount", None)
        return (
            len(intents)
            if not isinstance(rowcount, int) or rowcount < 0
            else rowcount
        )

    def _idempotent_channels(self) -> list[str]:
        """Channels whose provider deduplicates on the delivery id."""
        return sorted(
            channel
            for channel, adapter in self._adapters.items()
            if getattr(adapter, "idempotent", False)
        )

    async def _prepare_round(self, now: datetime) -> None:
        """Per-round housekeeping, hoisted out of the delivery loop.

        Reclaiming stale claims and cancelling obsolete reminders are
        table-wide statements; running them once per claimed row made the
        cost scale with queue depth rather than with rounds (issue #59).
        """
        async with self._database.session() as session:
            # A stale 'sending' claim means the process died between the
            # claim and the terminal write. The provider may or may not have
            # accepted the request; only a channel that deduplicates on the
            # delivery id can safely be retried (issue #57). Everything else
            # goes to 'unknown' and waits for a person.
            await session.execute(
                text(
                    """
                    UPDATE notifications
                    SET status = 'retrying',
                        attempt = GREATEST(attempt - 1, 0),
                        next_attempt_at = :now,
                        detail = 'sending_reclaimed',
                        updated_at = :now
                    WHERE status = 'sending'
                      AND updated_at < :stale_before
                      AND channel = ANY(CAST(:idempotent AS text[]))
                    """
                ),
                {
                    "now": now,
                    "stale_before": now - timedelta(minutes=5),
                    "idempotent": self._idempotent_channels(),
                },
            )
            await session.execute(
                text(
                    """
                    UPDATE notifications
                    SET status = 'unknown',
                        next_attempt_at = NULL,
                        detail = 'provider_outcome_unknown',
                        updated_at = :now
                    WHERE status = 'sending'
                      AND updated_at < :stale_before
                      AND NOT (channel = ANY(CAST(:idempotent AS text[])))
                    """
                ),
                {
                    "now": now,
                    "stale_before": now - timedelta(minutes=5),
                    "idempotent": self._idempotent_channels(),
                },
            )
            await session.execute(
                text(
                    """
                    UPDATE notifications AS notification
                    SET status = 'cancelled',
                        next_attempt_at = NULL,
                        detail = 'alarm_inactive',
                        error = NULL,
                        updated_at = :now
                    WHERE notification.kind = 'remind'
                      AND notification.status IN (
                        'pending', 'retrying', 'sending'
                      )
                      AND NOT EXISTS (
                        SELECT 1
                        FROM alarms AS alarm
                        WHERE alarm.guid = notification.alarm_guid
                          AND alarm.occurred
                          AND NOT alarm.recovered
                          AND NOT alarm.acked
                          AND NOT alarm.manual_closed
                          AND NOT alarm.silenced
                          AND NOT alarm.masked
                          AND NOT alarm.storm_merged
                          AND alarm.dedup_parent_guid IS NULL
                      )
                    """
                ),
                {"now": now},
            )
            await session.commit()

    async def _deliver_one(
        self,
        now: datetime,
        *,
        notification_id: int | None = None,
        channel_filter: str | None = None,
    ) -> bool:
        opened_channel: str | None = None
        recovered_channel: str | None = None
        async with self._database.session() as session:
            if notification_id is None:
                # A first-level alarm must not queue behind a test message or
                # a low-priority reminder that happened to come due earlier
                # (issue #59).
                select_sql = """
                    SELECT
                      notification.id,
                      notification.delivery_id,
                      notification.kind,
                      notification.channel,
                      notification.receiver,
                      notification.text,
                      notification.attempt,
                      state.consecutive_failures,
                      state.circuit_open_until
                    FROM notifications AS notification
                    LEFT JOIN notification_channel_state AS state
                      ON state.channel = notification.channel
                    WHERE notification.status IN ('pending', 'retrying')
                      AND notification.next_attempt_at <= :now
                      AND (
                        :channel_filter IS NULL
                        OR notification.channel = :channel_filter
                      )
                    ORDER BY
                      CASE notification.kind
                        WHEN 'alarm' THEN 0
                        WHEN 'recover' THEN 1
                        WHEN 'selfmon' THEN 1
                        WHEN 'remind' THEN 2
                        WHEN 'storm_summary' THEN 2
                        ELSE 3
                      END,
                      notification.next_attempt_at,
                      notification.id
                    FOR UPDATE OF notification SKIP LOCKED
                    LIMIT 1
                """
                select_params = {
                    "now": now,
                    "channel_filter": channel_filter,
                }
            else:
                select_sql = """
                    SELECT
                      notification.id,
                      notification.delivery_id,
                      notification.kind,
                      notification.channel,
                      notification.receiver,
                      notification.text,
                      notification.attempt,
                      state.consecutive_failures,
                      state.circuit_open_until
                    FROM notifications AS notification
                    LEFT JOIN notification_channel_state AS state
                      ON state.channel = notification.channel
                    WHERE notification.id = :notification_id
                      AND notification.status IN ('pending', 'retrying')
                    FOR UPDATE OF notification SKIP LOCKED
                    LIMIT 1
                """
                select_params = {"notification_id": notification_id}
            result = await session.execute(
                text(select_sql),
                select_params,
            )
            raw = result.mappings().one_or_none()
            if raw is None:
                await session.commit()
                return False
            row = dict(raw)
            notification_id = _positive_integer(
                row.get("id"),
                "notification id",
            )
            delivery_id = _stored_delivery_id(row.get("delivery_id"))
            channel = _stored_channel(row.get("channel"))
            circuit_until = _optional_utc(
                row.get("circuit_open_until"),
                "channel circuit_open_until",
            )
            if circuit_until is not None and circuit_until > now:
                await session.execute(
                    text(
                        """
                        UPDATE notifications
                        SET next_attempt_at = :next_attempt_at,
                            detail = 'circuit_open',
                            updated_at = :now
                        WHERE id = :notification_id
                        """
                    ),
                    {
                        "notification_id": notification_id,
                        "next_attempt_at": circuit_until,
                        "now": now,
                    },
                )
                await session.commit()
                return True

            try:
                kind = _stored_kind(row.get("kind"))
                receiver_value = _stored_text(
                    row.get("receiver"),
                    "notification receiver",
                    maximum=320,
                )
                body = _stored_text(
                    row.get("text"),
                    "notification text",
                    maximum=4096,
                    allow_newline=True,
                )
                attempt = _nonnegative_integer(
                    row.get("attempt"),
                    "notification attempt",
                )
                receiver = _receiver_for(channel, receiver_value)
            except (NotificationInputError, NotificationPipelineConfigError):
                await _terminal_invalid_notification(
                    session,
                    notification_id=notification_id,
                    now=now,
                )
                await session.commit()
                return True

            adapter = self._adapters.get(channel)
            if adapter is None:
                await _terminal_invalid_notification(
                    session,
                    notification_id=notification_id,
                    now=now,
                )
                await session.commit()
                return True
            # Issue #38: claim as sending and commit before external I/O so a
            # crash after provider accept cannot re-deliver the same intent.
            completed_attempt = attempt + 1
            await session.execute(
                text(
                    """
                    UPDATE notifications
                    SET status = 'sending',
                        attempt = :attempt,
                        detail = 'sending',
                        updated_at = :now
                    WHERE id = :notification_id
                      AND status IN ('pending', 'retrying')
                    """
                ),
                {
                    "notification_id": notification_id,
                    "attempt": completed_attempt,
                    "now": now,
                },
            )
            await session.commit()

        # Re-check claim still active (cancel may have raced after claim).
        async with self._database.session() as session:
            still = await session.execute(
                text(
                    """
                    SELECT id
                    FROM notifications
                    WHERE id = :notification_id
                      AND status = 'sending'
                    """
                ),
                {"notification_id": notification_id},
            )
            rows = still.mappings().all()
            if not rows:
                return True

        try:
            send_result = await adapter.send(
                kind,
                [receiver],
                body,
                delivery_id,
            )
        except NotificationInputError:
            async with self._database.session() as session:
                await _terminal_invalid_notification(
                    session,
                    notification_id=notification_id,
                    now=now,
                )
                await session.commit()
            return True
        except Exception:
            send_result = SendResult(
                ok=False,
                detail="adapter_unavailable",
                cost_ms=0,
            )
        safe_result = _safe_send_result(send_result)
        previous_failures = _optional_nonnegative_integer(
            row.get("consecutive_failures"),
            "channel consecutive_failures",
        )
        async with self._database.session() as session:
            if safe_result.ok:
                terminal = await session.execute(
                    text(
                        """
                        UPDATE notifications
                        SET status = 'sent',
                            attempt = :attempt,
                            next_attempt_at = NULL,
                            sent_at = :sent_at,
                            error = NULL,
                            detail = :detail,
                            cost_ms = :cost_ms,
                            updated_at = :sent_at
                        WHERE id = :notification_id
                          AND status = 'sending'
                        """
                    ),
                    {
                        "notification_id": notification_id,
                        "attempt": completed_attempt,
                        "sent_at": now,
                        "detail": safe_result.detail,
                        "cost_ms": safe_result.cost_ms,
                    },
                )
                # Only advance channel health when we still owned the claim.
                if getattr(terminal, "rowcount", 0) == 1:
                    await _save_channel_state(
                        session,
                        channel=channel,
                        failures=0,
                        circuit_open_until=None,
                        now=now,
                    )
                    if (
                        circuit_until is not None
                        or previous_failures >= _CIRCUIT_THRESHOLD
                    ):
                        recovered_channel = channel
            else:
                transition = failure_transition(
                    completed_attempt,
                    now,
                )
                failures = previous_failures + 1
                new_circuit_until = (
                    now + _CIRCUIT_COOLDOWN
                    if failures >= _CIRCUIT_THRESHOLD
                    else None
                )
                terminal = await session.execute(
                    text(
                        """
                        UPDATE notifications
                        SET status = :status,
                            attempt = :attempt,
                            next_attempt_at = :next_attempt_at,
                            sent_at = NULL,
                            error = :error,
                            detail = :detail,
                            cost_ms = :cost_ms,
                            updated_at = :now
                        WHERE id = :notification_id
                          AND status = 'sending'
                        """
                    ),
                    {
                        "notification_id": notification_id,
                        "status": transition.status,
                        "attempt": completed_attempt,
                        "next_attempt_at": (
                            transition.next_attempt_at
                        ),
                        "error": safe_result.detail,
                        "detail": safe_result.detail,
                        "cost_ms": safe_result.cost_ms,
                        "now": now,
                    },
                )
                if getattr(terminal, "rowcount", 0) == 1:
                    await _save_channel_state(
                        session,
                        channel=channel,
                        failures=failures,
                        circuit_open_until=new_circuit_until,
                        now=now,
                    )
                    if (
                        previous_failures < _CIRCUIT_THRESHOLD
                        and failures >= _CIRCUIT_THRESHOLD
                    ):
                        opened_channel = channel
            await session.commit()
        if opened_channel is not None:
            await self._report_opened(opened_channel, now)
        if recovered_channel is not None:
            await self._report_recovered(recovered_channel, now)
        return True

    async def _report_opened(
        self,
        channel: str,
        now: datetime,
    ) -> None:
        if self._reporter is None:
            return
        try:
            await self._reporter.opened(channel, now)
        except Exception as exc:
            LOGGER.warning(
                "notification circuit report failed: %s",
                type(exc).__name__,
            )

    async def _report_recovered(
        self,
        channel: str,
        now: datetime,
    ) -> None:
        if self._reporter is None:
            return
        try:
            await self._reporter.recovered(channel, now)
        except Exception as exc:
            LOGGER.warning(
                "notification circuit recovery report failed: %s",
                type(exc).__name__,
            )


class NotificationPipelineScheduler:
    def __init__(
        self,
        *,
        pipeline: DatabaseNotificationPipeline,
        poll_interval_s: float = 0.5,
        delivery_batch_size: int = 100,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        wall_clock: Callable[[], datetime] = (
            lambda: datetime.now(UTC)
        ),
        adapter_reloader: Callable[[], Awaitable[None]] | None = None,
        adapter_reload_interval_s: float = 30.0,
        shutdown_grace_s: float = 15.0,
    ) -> None:
        if (
            isinstance(poll_interval_s, bool)
            or not isinstance(poll_interval_s, (int, float))
            or not math.isfinite(float(poll_interval_s))
            or poll_interval_s <= 0
        ):
            raise ValueError("poll_interval_s must be positive")
        self._pipeline = pipeline
        self._poll_interval_s = float(poll_interval_s)
        self._delivery_batch_size = _bounded_limit(
            delivery_batch_size
        )
        self._sleep = sleep
        self._wall_clock = wall_clock
        self._adapter_reloader = adapter_reloader
        self._adapter_reload_interval_s = float(
            adapter_reload_interval_s
        )
        self._next_adapter_reload_at = 0.0
        self._shutdown_grace_s = max(0.0, float(shutdown_grace_s))
        self._stopping = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        if self.is_running:
            raise RuntimeError(
                "notification pipeline scheduler is already running"
            )
        self._stopping.clear()
        self._task = asyncio.create_task(
            self.run(),
            name="worker-notification-pipeline-scheduler",
        )

    @property
    def stopping(self) -> bool:
        return self._stopping.is_set()

    async def stop(self) -> None:
        task = self._task
        self._task = None
        if task is None:
            return
        # Let the round in flight land its terminal writes first. Cancelling
        # mid-delivery leaves 'sending' rows that the reclaim later turns into
        # 'unknown' for non-idempotent channels -- noise a clean restart
        # should not produce (issue #59).
        self._stopping.set()
        if self._shutdown_grace_s > 0:
            done, _ = await asyncio.wait(
                (task,),
                timeout=self._shutdown_grace_s,
            )
            if done:
                self._stopping.clear()
                return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        finally:
            self._stopping.clear()

    async def wait(self) -> None:
        if self._task is None:
            raise RuntimeError(
                "notification pipeline scheduler is not running"
            )
        await asyncio.shield(self._task)

    async def run_once(self) -> tuple[int, int, int]:
        now = _aware_utc(
            self._wall_clock(),
            "notification scheduler clock",
        )
        # Issue #16: periodically reload channel adapters so settings
        # updates (wecom/sms/smtp secrets) take effect without restart.
        if self._adapter_reloader is not None:
            monotonic_now = asyncio.get_running_loop().time()
            if monotonic_now >= self._next_adapter_reload_at:
                try:
                    await self._adapter_reloader()
                except Exception:
                    LOGGER.warning(
                        "notification adapter reload failed",
                        exc_info=False,
                    )
                self._next_adapter_reload_at = (
                    monotonic_now + self._adapter_reload_interval_s
                )
        storms = await self._run_stage(
            "storm",
            self._pipeline.route_due_storm_summaries(now),
        )
        reminders = await self._run_stage(
            "remind",
            self._pipeline.route_due_reminders(now),
        )
        deliveries = await self._run_stage(
            "deliver",
            self._pipeline.deliver_due(
                now,
                limit=self._delivery_batch_size,
            ),
        )
        return storms, reminders, deliveries

    async def _run_stage(
        self,
        name: str,
        operation: Awaitable[int],
    ) -> int:
        try:
            return await operation
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            LOGGER.warning(
                "notification pipeline stage failed: %s (%s)",
                name,
                type(exc).__name__,
            )
            return 0

    async def run(self) -> None:
        while not self._stopping.is_set():
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                LOGGER.warning(
                    "notification pipeline scheduler failed: %s",
                    type(exc).__name__,
                )
            if self._stopping.is_set():
                return
            await self._sleep(self._poll_interval_s)


def failure_transition(
    completed_attempt: int,
    now: datetime,
) -> FailureTransition:
    if (
        isinstance(completed_attempt, bool)
        or not isinstance(completed_attempt, int)
        or completed_attempt < 1
    ):
        raise ValueError("completed_attempt must be positive")
    normalized_now = _aware_utc(now, "failure transition now")
    if completed_attempt <= len(_RETRY_DELAYS):
        return FailureTransition(
            status="retrying",
            next_attempt_at=(
                normalized_now
                + _RETRY_DELAYS[completed_attempt - 1]
            ),
        )
    return FailureTransition(
        status="failed",
        next_attempt_at=None,
    )


def _member_intents(
    *,
    row: Mapping[str, Any],
    selected: tuple[str, ...] | None,
    source_key: str,
    alarm_guid: str | None,
    kind: str,
    body: str,
) -> tuple[NotificationIntent, ...]:
    member_id = _positive_integer(
        row.get("member_id"),
        "notify member id",
    )
    name = _stored_text(
        row.get("name"),
        "notify member name",
        maximum=128,
    )
    enabled = {
        "voice": row.get("voice"),
        "sms": row.get("sms"),
        "wecom": row.get("wecom_enabled"),
        "email": row.get("email_enabled"),
    }
    contacts = {
        "voice": row.get("phone"),
        "sms": row.get("phone"),
        "wecom": row.get("wecom"),
        "email": row.get("email"),
    }
    intents: list[NotificationIntent] = []
    for channel in _CHANNELS:
        # Matrix channel switches always apply; recover_notice.channels is
        # an additional allow-list, not a bypass (issue #19).
        if enabled[channel] is not True:
            continue
        if selected is not None and channel not in selected:
            continue
        contact = contacts[channel]
        if contact is None:
            continue
        if not isinstance(contact, str):
            LOGGER.warning(
                "invalid notification member contact skipped "
                "channel=%s member_id=%d",
                channel,
                member_id,
            )
            continue
        try:
            _receiver_for(channel, contact, name=name)
        except NotificationInputError:
            LOGGER.warning(
                "invalid notification member contact skipped "
                "channel=%s member_id=%d",
                channel,
                member_id,
            )
            continue
        intents.append(
            NotificationIntent(
                dedupe_key=(
                    f"{source_key}:{channel}:{member_id}"
                ),
                alarm_guid=alarm_guid,
                kind=kind,
                channel=channel,
                receiver=contact,
                text=body,
            )
        )
    return tuple(intents)


def _receiver_for(
    channel: str,
    contact: str,
    *,
    name: str = "notification",
) -> Receiver:
    if channel in {"voice", "sms"}:
        return Receiver(name=name, phone=contact)
    if channel == "wecom":
        return Receiver(name=name, wecom_account=contact)
    if channel == "email":
        return Receiver(name=name, email=contact)
    raise NotificationPipelineConfigError(
        "notification channel is invalid"
    )


async def _terminal_invalid_notification(
    session: Any,
    *,
    notification_id: int,
    now: datetime,
) -> None:
    await session.execute(
        text(
            """
            UPDATE notifications
            SET status = 'failed',
                next_attempt_at = NULL,
                error = 'invalid_record',
                detail = 'invalid_record',
                updated_at = :now
            WHERE id = :notification_id
            """
        ),
        {
            "notification_id": notification_id,
            "now": now,
        },
    )


async def _save_channel_state(
    session: Any,
    *,
    channel: str,
    failures: int,
    circuit_open_until: datetime | None,
    now: datetime,
) -> None:
    await session.execute(
        text(
            """
            INSERT INTO notification_channel_state (
              channel, consecutive_failures,
              circuit_open_until, updated_at
            )
            VALUES (
              :channel, :consecutive_failures,
              :circuit_open_until, :updated_at
            )
            ON CONFLICT (channel) DO UPDATE SET
              consecutive_failures = EXCLUDED.consecutive_failures,
              circuit_open_until = EXCLUDED.circuit_open_until,
              updated_at = EXCLUDED.updated_at
            """
        ),
        {
            "channel": channel,
            "consecutive_failures": failures,
            "circuit_open_until": circuit_open_until,
            "updated_at": now,
        },
    )


async def _load_setting(
    session: Any,
    key: str,
) -> Mapping[str, Any]:
    result = await session.execute(
        text(
            """
            SELECT key, value
            FROM app_settings
            WHERE key = :key
            FOR SHARE
            """
        ),
        {"key": key},
    )
    rows = result.mappings().all()
    if len(rows) != 1 or rows[0].get("key") != key:
        raise NotificationPipelineConfigError(
            f"app_settings.{key} is missing or invalid"
        )
    value = rows[0].get("value")
    if not isinstance(value, Mapping):
        raise NotificationPipelineConfigError(
            f"app_settings.{key} is missing or invalid"
        )
    return value


def _recover_setting(
    value: Mapping[str, Any],
) -> tuple[bool, tuple[int, ...], tuple[str, ...]]:
    if set(value) != {"enabled", "levels", "channels"}:
        raise NotificationPipelineConfigError(
            "app_settings.recover_notice is invalid"
        )
    enabled = value.get("enabled")
    if not isinstance(enabled, bool):
        raise NotificationPipelineConfigError(
            "app_settings.recover_notice.enabled is invalid"
        )
    return (
        enabled,
        _levels(value.get("levels"), "recover_notice.levels"),
        _channel_sequence(value.get("channels")),
    )


def _remind_setting(
    value: Mapping[str, Any],
) -> tuple[tuple[int, ...], timedelta]:
    if set(value) != {"levels", "interval_min"}:
        raise NotificationPipelineConfigError(
            "app_settings.remind is invalid"
        )
    interval_value = value.get("interval_min")
    if (
        isinstance(interval_value, bool)
        or not isinstance(interval_value, (int, float))
        or not math.isfinite(float(interval_value))
        or not 0 < float(interval_value) <= 1440
    ):
        raise NotificationPipelineConfigError(
            "app_settings.remind.interval_min is invalid"
        )
    try:
        interval = timedelta(minutes=float(interval_value))
    except OverflowError as exc:
        raise NotificationPipelineConfigError(
            "app_settings.remind.interval_min is invalid"
        ) from exc
    return _levels(value.get("levels"), "remind.levels"), interval


def _levels(value: object, name: str) -> tuple[int, ...]:
    if (
        not isinstance(value, list)
        or not value
        or any(
            isinstance(level, bool)
            or not isinstance(level, int)
            or level not in {1, 2, 3, 4, 5}
            for level in value
        )
        or len(set(value)) != len(value)
    ):
        raise NotificationPipelineConfigError(
            f"app_settings.{name} is invalid"
        )
    return tuple(value)


def _channel_sequence(value: object) -> tuple[str, ...]:
    if (
        not isinstance(value, (list, tuple))
        or not value
        or any(
            not isinstance(channel, str)
            or channel not in _CHANNEL_SET
            for channel in value
        )
        or len(set(value)) != len(value)
    ):
        raise NotificationPipelineConfigError(
            "notification channels are invalid"
        )
    return tuple(value)


def _eligible_occurrence(row: Mapping[str, Any]) -> bool:
    return (
        row.get("occurred") is True
        and row.get("recovered") is False
        and row.get("masked") is False
        and row.get("silenced") is False
        and row.get("storm_merged") is False
        and row.get("dedup_parent_guid") is None
    )


def _eligible_recovery(row: Mapping[str, Any]) -> bool:
    return (
        row.get("occurred") is True
        and row.get("recovered") is True
        and row.get("masked") is False
        and row.get("silenced") is False
        and row.get("storm_merged") is False
        and row.get("dedup_parent_guid") is None
    )


def render_alarm_notification(
    row: Mapping[str, Any],
    *,
    kind: str,
) -> str:
    level = _alarm_level(row)
    occurred_at = _stored_utc(
        row.get("event_time"),
        "alarm event_time",
    )
    labels = {
        "alarm": "告警",
        "selfmon": "平台自监控告警",
        "remind": "未确认重复提醒",
        "recover": "告警已恢复",
    }
    label = labels.get(kind)
    if label is None:
        raise NotificationPipelineConfigError(
            "notification kind is invalid"
        )
    lines = [
        f"[动环监控] {level}级{label}",
        f"位置：{_template_value(row.get('event_location'))}",
        f"对象：{_template_value(row.get('resource_id'))}",
        f"内容：{_template_value(row.get('content'))}",
        f"快照：{_template_value(row.get('snapshot'))}",
        f"时间：{_display_time(occurred_at)}",
    ]
    if kind == "recover":
        recovered_at = _stored_utc(
            row.get("recover_time"),
            "alarm recover_time",
        )
        lines.append(f"恢复：{_display_time(recovered_at)}")
    return _bounded_template("\n".join(lines))


def render_storm_notification(summary: Mapping[str, Any]) -> str:
    alarm_count = _positive_integer(
        summary.get("alarm_count"),
        "storm alarm_count",
    )
    window_start = _stored_utc(
        summary.get("window_start"),
        "storm window_start",
    )
    window_end = _stored_utc(
        summary.get("window_end"),
        "storm window_end",
    )
    level_counts = _count_mapping(
        summary.get("level_counts"),
        "storm level_counts",
    )
    device_counts = _count_mapping(
        summary.get("device_counts"),
        "storm device_counts",
    )
    level_text = "、".join(
        f"{key}级 {value}"
        for key, value in sorted(
            level_counts.items(),
            key=lambda item: int(item[0]),
        )
    )
    device_text = "、".join(
        f"{_template_value(key)} {value}"
        for key, value in sorted(
            device_counts.items(),
            key=lambda item: (-item[1], item[0]),
        )[:10]
    )
    return _bounded_template(
        "\n".join(
            (
                f"[动环监控] 风暴汇总（{alarm_count} 条）",
                (
                    "窗口："
                    f"{_display_time(window_start)} 至 "
                    f"{_display_time(window_end)}"
                ),
                f"级别：{level_text}",
                f"设备：{device_text or '无'}",
            )
        )
    )


def _bounded_template(value: str) -> str:
    cleaned = value.replace("\x00", "").replace("\r", "")
    cleaned = _LINK.sub("[链接已移除]", cleaned)
    return cleaned[:4096]


def _template_value(value: object) -> str:
    if value is None or value == "":
        return "无"
    if not isinstance(value, str):
        raise NotificationPipelineConfigError(
            "notification template value is invalid"
        )
    return _LINK.sub("[链接已移除]", value.replace("\x00", ""))[:512]


def _summary_level(value: object) -> int:
    counts = _count_mapping(value, "storm level_counts")
    levels: list[int] = []
    for key in counts:
        if not key.isdecimal() or int(key) not in {1, 2, 3, 4, 5}:
            raise NotificationPipelineConfigError(
                "storm level_counts is invalid"
            )
        levels.append(int(key))
    return min(levels)


def _count_mapping(
    value: object,
    name: str,
) -> dict[str, int]:
    if not isinstance(value, Mapping) or not value:
        raise NotificationPipelineConfigError(f"{name} is invalid")
    result: dict[str, int] = {}
    for key, count in value.items():
        if (
            not isinstance(key, str)
            or not key
            or isinstance(count, bool)
            or not isinstance(count, int)
            or count <= 0
        ):
            raise NotificationPipelineConfigError(
                f"{name} is invalid"
            )
        result[key] = count
    return result


def _safe_send_result(value: object) -> SendResult:
    if not isinstance(value, SendResult):
        return SendResult(
            ok=False,
            detail="adapter_invalid_result",
            cost_ms=0,
        )
    detail = (
        value.detail
        if isinstance(value.detail, str)
        and _DETAIL.fullmatch(value.detail)
        else "adapter_invalid_result"
    )
    cost_ms = (
        value.cost_ms
        if isinstance(value.cost_ms, int)
        and not isinstance(value.cost_ms, bool)
        and 0 <= value.cost_ms <= 2_147_483_647
        else 0
    )
    return SendResult(
        ok=value.ok is True and detail != "adapter_invalid_result",
        detail=detail,
        cost_ms=cost_ms,
    )


def _stored_kind(value: object) -> str:
    if value not in {
        "alarm",
        "remind",
        "recover",
        "storm_summary",
        "selfmon",
        "test",
    }:
        raise NotificationPipelineConfigError(
            "notification kind is invalid"
        )
    return str(value)


def _stored_delivery_id(value: object) -> str:
    if isinstance(value, uuid.UUID):
        return str(value)
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 64
        or any(ord(char) < 32 for char in value)
    ):
        raise NotificationPipelineConfigError(
            "notification delivery id is invalid"
        )
    return value


def _stored_channel(value: object) -> str:
    if not isinstance(value, str) or value not in _CHANNEL_SET:
        raise NotificationPipelineConfigError(
            "notification channel is invalid"
        )
    return value


def _alarm_level(row: Mapping[str, Any]) -> int:
    value = row.get("level")
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value not in {1, 2, 3, 4, 5}
    ):
        raise NotificationPipelineConfigError(
            "alarm level is invalid"
        )
    return value


def _optional_guid(value: object) -> str | None:
    if value is None:
        return None
    return _stored_text(value, "alarm guid", maximum=256)


def _stored_text(
    value: object,
    name: str,
    *,
    maximum: int,
    allow_newline: bool = False,
) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > maximum
        or "\x00" in value
        or "\r" in value
        or (not allow_newline and "\n" in value)
    ):
        raise NotificationPipelineConfigError(f"{name} is invalid")
    return value


def _stored_utc(value: object, name: str) -> datetime:
    if (
        not isinstance(value, datetime)
        or value.tzinfo is None
        or value.utcoffset() is None
    ):
        raise NotificationPipelineConfigError(f"{name} is invalid")
    return value.astimezone(UTC)


def _optional_utc(
    value: object,
    name: str,
) -> datetime | None:
    if value is None:
        return None
    return _stored_utc(value, name)


def _aware_utc(value: object, name: str) -> datetime:
    return _stored_utc(value, name)


def _display_time(value: datetime) -> str:
    return value.astimezone(SHANGHAI).strftime("%Y-%m-%d %H:%M:%S")


def _positive_integer(value: object, name: str) -> int:
    result = _nonnegative_integer(value, name)
    if result == 0:
        raise NotificationPipelineConfigError(f"{name} is invalid")
    return result


def _nonnegative_integer(value: object, name: str) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value < 0
    ):
        raise NotificationPipelineConfigError(f"{name} is invalid")
    return value


def _optional_nonnegative_integer(
    value: object,
    name: str,
) -> int:
    if value is None:
        return 0
    return _nonnegative_integer(value, name)


def _bounded_limit(value: int) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 1 <= value <= 1000
    ):
        raise ValueError("limit must be between 1 and 1000")
    return value
