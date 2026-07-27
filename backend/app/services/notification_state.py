from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text


async def cancel_pending_reminders(
    session: Any,
    *,
    alarm_guids: Sequence[str],
    now: datetime,
    detail: str,
) -> None:
    if (
        not alarm_guids
        or any(
            not isinstance(guid, str) or not guid
            for guid in alarm_guids
        )
        or not isinstance(detail, str)
        or not detail
    ):
        raise ValueError("invalid reminder cancellation")
    if (
        not isinstance(now, datetime)
        or now.tzinfo is None
        or now.utcoffset() is None
    ):
        raise ValueError("invalid reminder cancellation time")
    await session.execute(
        text(
            """
            UPDATE notifications
            SET status = 'cancelled',
                next_attempt_at = NULL,
                detail = :detail,
                error = NULL,
                updated_at = :now
            WHERE alarm_guid = ANY(CAST(:alarm_guids AS text[]))
              AND kind = 'remind'
              AND status IN ('pending', 'retrying', 'sending')
            """
        ),
        {
            "alarm_guids": list(alarm_guids),
            "now": now.astimezone(UTC),
            "detail": detail,
        },
    )
