"""Issue #64: a page number must not be able to request a table scan."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.services.pagination import (
    MAX_OFFSET,
    MAX_PAGE,
    InvalidCursorError,
    KeysetCursor,
    OffsetTooDeepError,
    bounded_offset,
    decode_cursor,
    next_cursor,
)


NOW = datetime(2026, 8, 7, 12, 0, tzinfo=UTC)


def test_shallow_pages_still_work() -> None:
    assert bounded_offset(1, 20) == 0
    assert bounded_offset(5, 20) == 80
    assert bounded_offset(500, 20) == 9_980


def test_a_deep_page_is_refused_rather_than_scanned() -> None:
    with pytest.raises(OffsetTooDeepError, match="bounded pagination"):
        bounded_offset(1_000_000, 20)


def test_the_offset_bound_applies_even_within_the_page_bound() -> None:
    # page 1000 is allowed, but not at a page size that puts the offset past
    # the scan budget.
    assert bounded_offset(MAX_PAGE, 10) == 9_990
    with pytest.raises(OffsetTooDeepError):
        bounded_offset(MAX_PAGE, 200)


def test_the_bound_is_stated_in_rows_not_just_pages() -> None:
    assert MAX_OFFSET == 10_000
    assert MAX_PAGE == 1_000


def test_invalid_pagination_inputs_are_refused() -> None:
    for page, page_size in ((0, 20), (-1, 20), (1, 0), (True, 20)):
        with pytest.raises(ValueError):
            bounded_offset(page, page_size)  # type: ignore[arg-type]


def test_a_cursor_round_trips() -> None:
    cursor = KeysetCursor(timestamp=NOW, tiebreak="alarm-1")

    decoded = decode_cursor(cursor.encode())

    assert decoded == cursor


def test_a_cursor_is_opaque_and_url_safe() -> None:
    encoded = KeysetCursor(timestamp=NOW, tiebreak="alarm/1+2").encode()

    assert "=" not in encoded
    assert "/" not in encoded
    assert "+" not in encoded


def test_malformed_cursors_are_refused() -> None:
    for value in (
        "",
        "not-base64!!",
        "eyJ0IjoxfQ",
        "e30",
        "x" * 513,
    ):
        with pytest.raises(InvalidCursorError):
            decode_cursor(value)


def test_a_naive_timestamp_cursor_is_refused() -> None:
    import base64
    import json

    payload = json.dumps(
        {"t": "2026-08-07T12:00:00", "k": "alarm-1"}
    ).encode()
    encoded = base64.urlsafe_b64encode(payload).decode().rstrip("=")

    with pytest.raises(InvalidCursorError):
        decode_cursor(encoded)


def test_next_cursor_points_past_the_last_row() -> None:
    rows = [
        {"event_time": NOW - timedelta(minutes=index), "guid": f"a-{index}"}
        for index in range(3)
    ]

    cursor = next_cursor(
        rows,
        page_size=3,
        timestamp_field="event_time",
        tiebreak_field="guid",
    )

    assert cursor is not None
    decoded = decode_cursor(cursor)
    assert decoded.timestamp == rows[-1]["event_time"]
    assert decoded.tiebreak == "a-2"


def test_a_short_page_means_the_walk_is_finished() -> None:
    rows = [{"event_time": NOW, "guid": "a-1"}]

    assert (
        next_cursor(
            rows,
            page_size=20,
            timestamp_field="event_time",
            tiebreak_field="guid",
        )
        is None
    )
    assert (
        next_cursor(
            [],
            page_size=20,
            timestamp_field="event_time",
            tiebreak_field="guid",
        )
        is None
    )


def test_unusable_sort_values_do_not_produce_a_cursor() -> None:
    for rows in (
        [{"event_time": None, "guid": "a-1"}],
        [{"event_time": datetime(2026, 8, 7), "guid": "a-1"}],
        [{"event_time": NOW, "guid": None}],
    ):
        assert (
            next_cursor(
                rows,
                page_size=1,
                timestamp_field="event_time",
                tiebreak_field="guid",
            )
            is None
        )


def simulated_walk(
    rows: list[dict[str, object]],
    *,
    page_size: int,
    insert_after_first_page: list[dict[str, object]] | None = None,
) -> list[str]:
    """Walk a descending (event_time, guid) list the way the SQL does."""

    def sort_key(row: dict[str, object]) -> tuple[datetime, str]:
        return (row["event_time"], str(row["guid"]))  # type: ignore[index]

    table = sorted(rows, key=sort_key, reverse=True)
    seen: list[str] = []
    cursor: KeysetCursor | None = None
    for page in range(10):
        if cursor is None:
            candidates = table
        else:
            position = (cursor.timestamp, cursor.tiebreak)
            candidates = [
                row for row in table if sort_key(row) < position
            ]
        chunk = candidates[:page_size]
        seen.extend(str(row["guid"]) for row in chunk)
        encoded = next_cursor(
            chunk,
            page_size=page_size,
            timestamp_field="event_time",
            tiebreak_field="guid",
        )
        if page == 0 and insert_after_first_page:
            table = sorted(
                [*table, *insert_after_first_page],
                key=sort_key,
                reverse=True,
            )
        if encoded is None:
            break
        cursor = decode_cursor(encoded)
    return seen


def history_rows(count: int) -> list[dict[str, object]]:
    return [
        {
            "event_time": NOW - timedelta(minutes=index),
            "guid": f"alarm-{index:03d}",
        }
        for index in range(count)
    ]


def test_a_cursor_walk_visits_every_row_exactly_once() -> None:
    rows = history_rows(25)

    seen = simulated_walk(rows, page_size=10)

    assert seen == [str(row["guid"]) for row in rows]
    assert len(set(seen)) == len(seen)


def test_concurrent_inserts_do_not_duplicate_or_skip_older_rows() -> None:
    rows = history_rows(25)
    # New alarms arrive at the head of a descending walk, which is exactly
    # what shifts every OFFSET page by one.
    newer = [
        {
            "event_time": NOW + timedelta(minutes=index + 1),
            "guid": f"fresh-{index}",
        }
        for index in range(5)
    ]

    seen = simulated_walk(
        rows,
        page_size=10,
        insert_after_first_page=newer,
    )

    original = [str(row["guid"]) for row in rows]
    assert len(set(seen)) == len(seen)
    # Every pre-existing row is still visited exactly once.
    assert [guid for guid in seen if guid in original] == original


def test_ties_on_the_timestamp_are_broken_deterministically() -> None:
    rows = [
        {"event_time": NOW, "guid": f"alarm-{index:03d}"}
        for index in range(15)
    ]

    seen = simulated_walk(rows, page_size=5)

    assert seen == sorted(
        (str(row["guid"]) for row in rows),
        reverse=True,
    )
    assert len(set(seen)) == 15
