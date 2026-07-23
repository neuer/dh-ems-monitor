"""Deterministic, observable fault-injection state for the Mock EMS."""

from __future__ import annotations

import math
import uuid
from collections.abc import Callable
from dataclasses import dataclass

from mock_ems.topology import Point, Topology


@dataclass(frozen=True, slots=True)
class SchemaVariant:
    page_key: str = "page_size"
    alarms_key: str = "alarms"
    spot_req_key: str = "resource_ids"


@dataclass(frozen=True, slots=True)
class InjectedTransition:
    guid: str
    point_id: str
    level: int
    content: str
    msg_type: int
    occurrence_time: int
    transition_time: int
    snapshot: float
    source: str


@dataclass(slots=True)
class FlapSchedule:
    point_id: str
    times_per_min: int
    started_at: float
    ends_at: float
    next_at: float
    event_epoch: int
    active_guid: str | None = None
    occurrence_time: int = 0
    snapshot: float = 0

    @property
    def half_interval_s(self) -> float:
        return 30.0 / self.times_per_min


@dataclass(slots=True)
class StormSchedule:
    per_min: int
    started_at: float
    ends_at: float
    next_at: float
    event_epoch: int
    sequence: int = 0

    @property
    def interval_s(self) -> float:
        return 60.0 / self.per_min


class FaultState:
    """Own all mutable fault injection without changing the base topology."""

    def __init__(
        self,
        *,
        topology: Topology,
        clock: Callable[[], float],
        max_queued_alarms: int = 10_000,
    ) -> None:
        if max_queued_alarms <= 0:
            raise ValueError("max_queued_alarms must be positive")
        self.topology = topology
        self._clock = clock
        self.max_queued_alarms = max_queued_alarms
        self._points = {
            point.resource_id: point for point in topology.points
        }
        self._device_ids = {
            device.resource_id for device in topology.devices
        }
        self._point_order = tuple(topology.points)
        self._sequence = 0
        self.reset()

    def reset(self) -> None:
        self.values: dict[str, float] = {}
        self._value_since: dict[str, int | None] = {}
        self._pending: list[InjectedTransition] = []
        self._flaps: list[FlapSchedule] = []
        self._storms: list[StormSchedule] = []
        self._offline_until: dict[str, float] = {}
        self._disconnect_until = 0.0
        self.drop_recovery = False
        self.latency_ms = 0
        self.schema_variant = SchemaVariant()
        self.schema_variant_strict = False

    def set_schema_variant(self, variant: SchemaVariant) -> None:
        self.schema_variant = variant
        self.schema_variant_strict = True

    @property
    def disconnected(self) -> bool:
        return self._clock() < self._disconnect_until

    def value_for(self, point: Point, timestamp: float) -> float:
        override = self.values.get(point.resource_id)
        since = self._value_since.get(point.resource_id)
        if override is not None and (since is None or timestamp >= since):
            return override
        return point.value_at(timestamp)

    def set_value(
        self,
        point_id: str,
        value: float,
        *,
        event_time: int | None = None,
    ) -> None:
        self._require_point(point_id)
        self.values[point_id] = value
        self._value_since[point_id] = event_time

    def trigger_alarm(
        self,
        *,
        point_id: str,
        level: int,
        content: str,
        event_time: int,
    ) -> None:
        point = self._require_point(point_id)
        self._require_alarm_capacity()
        self._pending.append(
            self._occurrence(
                point=point,
                level=level,
                content=content,
                event_time=event_time,
                source="direct",
            )
        )

    def flap(
        self,
        *,
        point_id: str,
        times_per_min: int,
        duration_s: int,
        event_time: int,
    ) -> None:
        self._require_point(point_id)
        self._require_schedule_capacity()
        now = self._clock()
        self._flaps.append(
            FlapSchedule(
                point_id=point_id,
                times_per_min=times_per_min,
                started_at=now,
                ends_at=now + duration_s,
                next_at=now,
                event_epoch=event_time,
            )
        )

    def storm(
        self,
        *,
        per_min: int,
        duration_s: int,
        event_time: int,
    ) -> None:
        if not self._point_order:
            raise ValueError("storm requires at least one point")
        self._require_schedule_capacity()
        now = self._clock()
        self._storms.append(
            StormSchedule(
                per_min=per_min,
                started_at=now,
                ends_at=now + duration_s,
                next_at=now,
                event_epoch=event_time,
            )
        )

    def device_offline(self, device_id: str, duration_s: int) -> None:
        if device_id not in self._device_ids:
            raise KeyError(device_id)
        self._offline_until[device_id] = self._clock() + duration_s

    def is_device_offline(self, device_id: str) -> bool:
        deadline = self._offline_until.get(device_id, 0)
        if self._clock() < deadline:
            return True
        self._offline_until.pop(device_id, None)
        return False

    def disconnect(self, duration_s: int) -> None:
        self._disconnect_until = self._clock() + duration_s

    def collect_transitions(
        self,
        *,
        event_time: int,
    ) -> tuple[InjectedTransition, ...]:
        if self.drop_recovery:
            self._drop_pending_recoveries()
        self._advance_flaps(event_time)
        self._advance_storms(event_time)
        if self.drop_recovery:
            self._drop_pending_recoveries()
        return tuple(self._pending)

    def consume_transitions(self, count: int) -> None:
        if count < 0 or count > len(self._pending):
            raise ValueError("invalid injected transition count")
        del self._pending[:count]

    def state(self) -> dict[str, object]:
        now = self._clock()
        self._prune(now)
        return {
            "values": dict(self.values),
            "triggered_alarms": sum(
                item.source == "direct" for item in self._pending
            ),
            "flaps": [
                {
                    "point_id": item.point_id,
                    "times_per_min": item.times_per_min,
                    "remaining_s": _remaining(item.ends_at, now),
                }
                for item in self._flaps
            ],
            "storms": [
                {
                    "per_min": item.per_min,
                    "remaining_s": _remaining(item.ends_at, now),
                }
                for item in self._storms
            ],
            "offline_devices": {
                device_id: _remaining(deadline, now)
                for device_id, deadline in self._offline_until.items()
            },
            "disconnect_remaining_s": _remaining(
                self._disconnect_until,
                now,
            ),
            "drop_recovery": self.drop_recovery,
            "latency_ms": self.latency_ms,
            "schema_variant": {
                "page_key": self.schema_variant.page_key,
                "alarms_key": self.schema_variant.alarms_key,
                "spot_req_key": self.schema_variant.spot_req_key,
            },
        }

    def _advance_flaps(self, fallback_event_time: int) -> None:
        now = self._clock()
        retained: list[FlapSchedule] = []
        for schedule in self._flaps:
            point = self._points[schedule.point_id]
            while (
                schedule.next_at <= now
                and schedule.next_at < schedule.ends_at
                and self._has_alarm_capacity()
            ):
                transition_time = schedule.event_epoch + int(
                    schedule.next_at - schedule.started_at
                )
                if schedule.active_guid is None:
                    occurrence = self._occurrence(
                        point=point,
                        level=2,
                        content="Mock 告警抖动",
                        event_time=transition_time,
                        source="flap",
                    )
                    schedule.active_guid = occurrence.guid
                    schedule.occurrence_time = occurrence.occurrence_time
                    schedule.snapshot = occurrence.snapshot
                    self._pending.append(occurrence)
                else:
                    self._pending.append(
                        InjectedTransition(
                            guid=schedule.active_guid,
                            point_id=point.resource_id,
                            level=2,
                            content="Mock 告警抖动",
                            msg_type=1,
                            occurrence_time=schedule.occurrence_time,
                            transition_time=transition_time,
                            snapshot=schedule.snapshot,
                            source="flap",
                        )
                    )
                    schedule.active_guid = None
                schedule.next_at += schedule.half_interval_s
            if (
                now >= schedule.ends_at
                and schedule.active_guid is not None
                and self._has_alarm_capacity()
            ):
                self._pending.append(
                    InjectedTransition(
                        guid=schedule.active_guid,
                        point_id=point.resource_id,
                        level=2,
                        content="Mock 告警抖动",
                        msg_type=1,
                        occurrence_time=schedule.occurrence_time,
                        transition_time=fallback_event_time,
                        snapshot=schedule.snapshot,
                        source="flap",
                    )
                )
                schedule.active_guid = None
            if (
                schedule.next_at < schedule.ends_at
                or schedule.active_guid is not None
            ):
                retained.append(schedule)
        self._flaps = retained

    def _advance_storms(self, _fallback_event_time: int) -> None:
        now = self._clock()
        retained: list[StormSchedule] = []
        for schedule in self._storms:
            while (
                schedule.next_at <= now
                and schedule.next_at < schedule.ends_at
                and self._has_alarm_capacity()
            ):
                point = self._point_order[
                    schedule.sequence % len(self._point_order)
                ]
                transition_time = schedule.event_epoch + int(
                    schedule.next_at - schedule.started_at
                )
                self._pending.append(
                    self._occurrence(
                        point=point,
                        level=2,
                        content="Mock 告警风暴",
                        event_time=transition_time,
                        source="storm",
                    )
                )
                schedule.sequence += 1
                schedule.next_at += schedule.interval_s
            if schedule.next_at < schedule.ends_at:
                retained.append(schedule)
        self._storms = retained

    def _occurrence(
        self,
        *,
        point: Point,
        level: int,
        content: str,
        event_time: int,
        source: str,
    ) -> InjectedTransition:
        self._sequence += 1
        guid = str(
            uuid.uuid5(
                uuid.NAMESPACE_URL,
                (
                    f"dh-ems:mock-control:{source}:{point.resource_id}:"
                    f"{event_time}:{self._sequence}"
                ),
            )
        )
        return InjectedTransition(
            guid=guid,
            point_id=point.resource_id,
            level=level,
            content=content,
            msg_type=0,
            occurrence_time=event_time,
            transition_time=event_time,
            snapshot=self.value_for(point, event_time),
            source=source,
        )

    def _require_point(self, point_id: str) -> Point:
        try:
            return self._points[point_id]
        except KeyError:
            raise KeyError(point_id) from None

    def _has_alarm_capacity(self) -> bool:
        return len(self._pending) < self.max_queued_alarms

    def _drop_pending_recoveries(self) -> None:
        self._pending = [
            item for item in self._pending if item.msg_type != 1
        ]

    def _require_alarm_capacity(self) -> None:
        if not self._has_alarm_capacity():
            raise ValueError("injected alarm queue capacity reached")

    def _require_schedule_capacity(self) -> None:
        if len(self._flaps) + len(self._storms) >= self.max_queued_alarms:
            raise ValueError("injected alarm schedule capacity reached")

    def _prune(self, now: float) -> None:
        self._offline_until = {
            device_id: deadline
            for device_id, deadline in self._offline_until.items()
            if now < deadline
        }


def _remaining(deadline: float, now: float) -> int:
    return max(0, math.ceil(deadline - now))
