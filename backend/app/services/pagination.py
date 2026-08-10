"""Bounded offset pagination and keyset cursors for history endpoints.

Issue #64: the history endpoints accepted page numbers up to one million and
paginated with LIMIT/OFFSET, so a single request could ask PostgreSQL to scan
and discard twenty million rows. Deep offsets are also unstable under
concurrent inserts, which makes them the wrong tool for walking a log.
"""

from __future__ import annotations

import base64
import binascii
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any


# Beyond this the query stops being interactive and starts being a scan. Bulk
# retrieval belongs to the export job, which streams instead of paging.
MAX_OFFSET = 10_000

# A page number is still accepted so existing UI paging keeps working, but it
# can no longer address an arbitrary depth.
MAX_PAGE = 1_000


class InvalidCursorError(ValueError):
    """A cursor is malformed, or does not belong to this sort key."""


class OffsetTooDeepError(ValueError):
    """The requested page is past the bounded offset window."""


@dataclass(frozen=True, slots=True)
class KeysetCursor:
    """Position in a `(timestamp, tiebreak)` descending traversal."""

    timestamp: datetime
    tiebreak: str

    def encode(self) -> str:
        document = json.dumps(
            {
                "t": self.timestamp.astimezone(UTC).isoformat(),
                "k": self.tiebreak,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return base64.urlsafe_b64encode(
            document.encode("utf-8")
        ).decode("ascii").rstrip("=")


def decode_cursor(value: str) -> KeysetCursor:
    if not isinstance(value, str) or not value or len(value) > 512:
        raise InvalidCursorError("invalid cursor")
    padded = value + "=" * (-len(value) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        document = json.loads(raw.decode("utf-8"))
    except (
        binascii.Error,
        UnicodeDecodeError,
        json.JSONDecodeError,
        ValueError,
    ) as exc:
        raise InvalidCursorError("invalid cursor") from exc
    if not isinstance(document, dict) or set(document) != {"t", "k"}:
        raise InvalidCursorError("invalid cursor")
    timestamp = document["t"]
    tiebreak = document["k"]
    if (
        not isinstance(timestamp, str)
        or not isinstance(tiebreak, str)
        or not tiebreak
        or len(tiebreak) > 256
    ):
        raise InvalidCursorError("invalid cursor")
    try:
        parsed = datetime.fromisoformat(timestamp)
    except ValueError as exc:
        raise InvalidCursorError("invalid cursor") from exc
    if parsed.tzinfo is None:
        raise InvalidCursorError("invalid cursor")
    return KeysetCursor(
        timestamp=parsed.astimezone(UTC),
        tiebreak=tiebreak,
    )


def bounded_offset(page: int, page_size: int) -> int:
    """Offset for a page, refusing depths that would become a scan."""
    if (
        isinstance(page, bool)
        or not isinstance(page, int)
        or page < 1
        or isinstance(page_size, bool)
        or not isinstance(page_size, int)
        or page_size < 1
    ):
        raise ValueError("invalid pagination")
    offset = (page - 1) * page_size
    if page > MAX_PAGE or offset > MAX_OFFSET:
        raise OffsetTooDeepError(
            "page is beyond the bounded pagination window; "
            "use a cursor or an export job"
        )
    return offset


def next_cursor(
    rows: list[dict[str, Any]],
    *,
    page_size: int,
    timestamp_field: str,
    tiebreak_field: str,
) -> str | None:
    """Cursor for the row after the last one returned, or None at the end."""
    if len(rows) < page_size or not rows:
        return None
    last = rows[-1]
    timestamp = last.get(timestamp_field)
    tiebreak = last.get(tiebreak_field)
    if not isinstance(timestamp, datetime) or timestamp.tzinfo is None:
        return None
    if tiebreak is None:
        return None
    return KeysetCursor(
        timestamp=timestamp,
        tiebreak=str(tiebreak),
    ).encode()
