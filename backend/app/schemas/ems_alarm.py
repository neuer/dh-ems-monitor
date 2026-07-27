from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

MAX_FUTURE_SKEW_S = 300


@dataclass(frozen=True, slots=True)
class AlarmMessage:
    guid: str
    resource_id: str
    msg_type: int
    lifecycle_time: datetime | None
    event_type: int | None
    level: int | None
    content: str | None
    snapshot: str | None
    event_location: str | None
    event_source: str | None
    masked: bool
    description: str | None
    actor: str | None
    raw_payload: Mapping[str, Any]
    ingest_source: str = "realtime"
    resource_kind: str = "point"


def parse_alarm_payload(
    payload: object,
    *,
    now: datetime | None = None,
) -> AlarmMessage:
    if not isinstance(payload, Mapping):
        raise ValueError("invalid alarm payload")
    raw_payload = payload.get("_raw_payload", payload)
    if not isinstance(raw_payload, Mapping):
        raise ValueError("invalid alarm raw payload")
    ingest_source = payload.get("_ingest_source", "realtime")
    if ingest_source not in {
        "realtime",
        "backfill",
        "init",
        "reconcile",
        "platform",
    }:
        raise ValueError("invalid alarm ingest source")
    if ingest_source == "platform":
        if payload.get("_resource_kind") != "platform":
            raise ValueError("invalid platform alarm resource kind")
        resource_kind = "platform"
    else:
        # Allow ingress/worker to resolve device/space vs point (issue #17).
        declared = payload.get("_resource_kind", "point")
        if declared not in {"point", "device", "space"}:
            raise ValueError("invalid alarm resource kind")
        resource_kind = declared

    guid = _nonempty_string(payload.get("guid"), "guid")
    resource_id = _nonempty_string(
        payload.get("resource_id"),
        "resource_id",
    )
    msg_type = payload.get("msg_type")
    if (
        isinstance(msg_type, bool)
        or not isinstance(msg_type, int)
        or msg_type not in {0, 1, 2, 3}
    ):
        raise ValueError("invalid alarm msg_type")
    section_name, time_name = {
        0: ("event_alarm", "event_time"),
        1: ("event_recover", "recover_time"),
        2: ("event_accept", "accept_time"),
        3: ("event_confirm", "confirm_time"),
    }[msg_type]
    section = payload.get(section_name)
    if not isinstance(section, Mapping):
        raise ValueError(f"invalid alarm {section_name}")
    raw_time = section.get(time_name)
    if raw_time is None and msg_type in {2, 3}:
        lifecycle_time = None
    else:
        timestamp = _positive_integer(raw_time, time_name)
        current = now or datetime.now(UTC)
        if timestamp > int(current.timestamp()) + MAX_FUTURE_SKEW_S:
            raise ValueError("future alarm lifecycle time")
        lifecycle_time = _utc_from_timestamp(timestamp)

    if msg_type == 0:
        event_type = _optional_integer(
            section.get("event_type"),
            "event_type",
        )
        level = _alarm_level(section.get("event_level"))
        content = _optional_string(
            section.get("content"),
            "content",
        )
        snapshot = _optional_string(
            section.get("event_snapshot"),
            "event_snapshot",
        )
        event_location = _optional_string(
            payload.get("event_location"),
            "event_location",
        )
        event_source = _optional_string(
            payload.get("event_source"),
            "event_source",
        )
        masked = _masked(payload.get("masked", 0))
        description = None
        actor = None
    else:
        event_type = None
        level = None
        content = None
        snapshot = None
        event_location = None
        event_source = None
        masked = False
        description_name, actor_name = {
            1: ("recover_des", "recover_by"),
            2: ("accept_des", "accept_by"),
            3: ("confirm_des", "confirm_by"),
        }[msg_type]
        description = _optional_string(
            section.get(description_name),
            description_name,
        )
        actor = _optional_string(
            section.get(actor_name),
            actor_name,
        )

    return AlarmMessage(
        guid=guid,
        resource_id=resource_id,
        msg_type=msg_type,
        lifecycle_time=lifecycle_time,
        event_type=event_type,
        level=level,
        content=content,
        snapshot=snapshot,
        event_location=event_location,
        event_source=event_source,
        masked=masked,
        description=description,
        actor=actor,
        raw_payload=dict(raw_payload),
        ingest_source=ingest_source,
        resource_kind=resource_kind,
    )


def _alarm_level(value: object) -> int:
    if value is None or value == "":
        raise ValueError("invalid alarm event_level")
    if isinstance(value, str) and value.isdecimal():
        value = int(value)
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value not in {1, 2, 3, 4, 5}
    ):
        raise ValueError("invalid alarm event_level")
    return value


def _optional_integer(value: object, name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"invalid alarm {name}")
    return value


def _optional_string(value: object, name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"invalid alarm {name}")
    return value


def _masked(value: object) -> bool:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value not in {0, 1}
    ):
        raise ValueError("invalid alarm masked")
    return bool(value)


def _positive_integer(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"invalid alarm {name}")
    return value


def _nonempty_string(value: object, name: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"invalid alarm {name}")
    return value


def _utc_from_timestamp(value: int) -> datetime:
    try:
        return datetime.fromtimestamp(value, UTC)
    except (OverflowError, OSError) as exc:
        raise ValueError("invalid alarm timestamp") from exc
