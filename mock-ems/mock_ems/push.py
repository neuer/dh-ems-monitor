"""Stateful V2.23 data and alarm push client for the Mock EMS."""

from __future__ import annotations

import asyncio
import copy
import math
import uuid
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from mock_ems.control import FaultState, InjectedTransition
from mock_ems.sessions import Session, SessionStore
from mock_ems.topology import Device, EventRule, Point, Topology


ACK: dict[str, Any] = {
    "error_code": 0,
    "error_msg": "ok",
    "data": {"status": True},
}

Delivery = Callable[
    [str, dict[str, Any], Mapping[str, str] | None],
    Awaitable[Any],
]


class AckError(RuntimeError):
    """Raised when a receiver does not return the exact V2.23 success ACK."""


class PendingOverflowError(RuntimeError):
    """Raised when unacknowledged alarm transitions reach the memory bound."""


@dataclass(frozen=True, slots=True)
class ActiveAlarm:
    guid: str
    event_time: int
    snapshot: str


@dataclass(slots=True)
class PendingData:
    owner: Session
    pages: list[dict[str, Any]]


@dataclass(slots=True)
class PendingAlarms:
    owner: Session
    items: list[dict[str, Any]]


class PushCoordinator:
    """Generate one coherent telemetry period and deliver it in ACKed pages."""

    def __init__(
        self,
        *,
        topology: Topology,
        sessions: SessionStore,
        version: str,
        page_devices: int,
        max_pending_alarms: int = 10_000,
        faults: FaultState | None = None,
    ) -> None:
        if page_devices <= 0:
            raise ValueError("page_devices must be positive")
        if max_pending_alarms <= 0:
            raise ValueError("max_pending_alarms must be positive")
        enabled_rule_count = sum(
            not rule.disabled
            for point in topology.points
            for rule in point.rules
        )
        if max_pending_alarms < enabled_rule_count:
            raise ValueError(
                "max_pending_alarms must be at least the enabled event rule "
                f"count ({enabled_rule_count})"
            )
        self.topology = topology
        self.sessions = sessions
        self.version = version
        self.page_devices = page_devices
        self.max_pending_alarms = max_pending_alarms
        self.faults = faults
        self._active_alarms: dict[tuple[str, str], ActiveAlarm] = {}
        self._pending_data_by_token: dict[str, PendingData] = {}
        self._pending_by_token: dict[str, PendingAlarms] = {}
        self._undelivered_alarms: list[dict[str, Any]] = []
        self._alarm_history: deque[dict[str, Any]] = deque(
            maxlen=max_pending_alarms,
        )
        self._alarm_overflow_count = 0
        self._generation = 0
        self._devices = {
            device.resource_id: device for device in topology.devices
        }
        self._points = {
            point.resource_id: point for point in topology.points
        }

    @property
    def pending_alarm_count(self) -> int:
        return len(self._undelivered_alarms) + sum(
            len(pending.items)
            for pending in self._pending_by_token.values()
        )

    @property
    def alarm_overflow_count(self) -> int:
        return self._alarm_overflow_count

    @property
    def alarm_history(self) -> tuple[dict[str, Any], ...]:
        return tuple(copy.deepcopy(item) for item in self._alarm_history)

    def reset(self) -> None:
        self._generation += 1
        self._active_alarms.clear()
        self._pending_data_by_token.clear()
        self._pending_by_token.clear()
        self._undelivered_alarms.clear()
        self._alarm_history.clear()
        self._alarm_overflow_count = 0

    async def push_once(
        self,
        deliver: Delivery,
        *,
        timestamp: int,
    ) -> None:
        generation = self._generation
        period = int(timestamp)
        sessions = self.sessions.active()
        active_by_token = {session.token: session for session in sessions}
        for token, pending in tuple(self._pending_data_by_token.items()):
            if active_by_token.get(token) is not pending.owner:
                self._pending_data_by_token.pop(token, None)
        for token, pending in tuple(self._pending_by_token.items()):
            if active_by_token.get(token) is not pending.owner:
                self._retain_undelivered_alarms(pending.items)
                self._pending_by_token.pop(token, None)

        values = {
            point.resource_id: (
                self.faults.value_for(point, period)
                if self.faults is not None
                else point.value_at(period)
            )
            for point in self.topology.points
        }
        alarm_sessions = [
            session for session in sessions if session.alarm_subscribed
        ]
        disconnected = (
            self.faults is not None and self.faults.disconnected
        )
        if disconnected or not alarm_sessions:
            self._record_alarm_history_without_delivery(values, period)
        if disconnected or not sessions:
            return

        first_delivery_error: Exception | None = None
        if alarm_sessions:
            rule_history, next_active = self._evaluate_rules(
                values,
                period,
            )
            injected: tuple[InjectedTransition, ...] = ()
            drop_recovery = False
            if self.faults is not None:
                drop_recovery = self.faults.drop_recovery
                injected = self.faults.collect_transitions(
                    event_time=period,
                )
            rule_delivery = [
                item
                for item in rule_history
                if not (
                    drop_recovery and item["msg_type"] == 1
                )
            ]
            pending_batches = [
                self._pending_by_token.setdefault(
                    session.token,
                    PendingAlarms(owner=session, items=[]),
                )
                for session in alarm_sessions
            ]
            available = min(
                self.max_pending_alarms - len(batch.items)
                for batch in pending_batches
            )
            retained_count = min(
                len(self._undelivered_alarms),
                available,
            )
            retained = self._undelivered_alarms[:retained_count]
            for batch in pending_batches:
                batch.items.extend(retained)
            del self._undelivered_alarms[:retained_count]
            available = min(
                self.max_pending_alarms - len(batch.items)
                for batch in pending_batches
            )
            accepted_injected_count = 0
            if len(rule_delivery) <= available:
                remaining = available - len(rule_delivery)
                for transition in injected:
                    if not (
                        drop_recovery
                        and transition.msg_type == 1
                    ):
                        if remaining <= 0:
                            break
                        remaining -= 1
                    accepted_injected_count += 1
                accepted_injected = injected[:accepted_injected_count]
                history_transitions = [
                    *rule_history,
                    *(
                        self._injected_payload(item)
                        for item in accepted_injected
                    ),
                ]
                delivery_transitions = [
                    *rule_delivery,
                    *(
                        self._injected_payload(item)
                        for item in accepted_injected
                        if not (
                            drop_recovery
                            and item.msg_type == 1
                        )
                    ),
                ]
                self._alarm_history.extend(
                    copy.deepcopy(item)
                    for item in history_transitions
                )
                self._active_alarms = next_active
                for batch in pending_batches:
                    batch.items.extend(delivery_transitions)
                if self.faults is not None:
                    self.faults.consume_transitions(
                        accepted_injected_count
                    )
            if (
                self._undelivered_alarms
                or
                len(rule_delivery) > available
                or accepted_injected_count < len(injected)
            ):
                self._alarm_overflow_count += 1
                first_delivery_error = PendingOverflowError(
                    "alarm pending capacity reached"
                )

        for session in sessions:
            if session.data_subscribed:
                try:
                    await self._push_data(
                        session,
                        values,
                        period,
                        deliver,
                        generation=generation,
                    )
                except Exception as exc:
                    if first_delivery_error is None:
                        first_delivery_error = exc

        if self._generation != generation:
            return
        if not alarm_sessions:
            if first_delivery_error is not None:
                raise first_delivery_error
            return
        for session in alarm_sessions:
            pending = self._pending_by_token.get(session.token)
            if pending is None or pending.owner is not session:
                continue
            if not pending.items:
                continue
            if not self.sessions.is_active(session):
                self._discard_pending_alarms(
                    session,
                    pending,
                    preserve=True,
                )
                continue
            if self.faults is not None and self.faults.disconnected:
                continue
            try:
                await self._wait_latency()
                if self._generation != generation:
                    self._discard_pending_alarms(
                        session,
                        pending,
                        preserve=False,
                    )
                    continue
                if not self.sessions.is_active(session):
                    self._discard_pending_alarms(
                        session,
                        pending,
                        preserve=True,
                    )
                    continue
                if self.faults is not None and self.faults.disconnected:
                    continue
                alarms_key = (
                    self.faults.schema_variant.alarms_key
                    if self.faults is not None
                    else "alarms"
                )
                await _deliver(
                    deliver,
                    _receiver_url(session, "online_alarm_push"),
                    {
                        "version": self.version,
                        "data": {alarms_key: list(pending.items)},
                    },
                    token=session.token,
                )
            except Exception as exc:
                if first_delivery_error is None:
                    first_delivery_error = exc
            else:
                if (
                    self._generation != generation
                    or not self.sessions.is_active(session)
                ):
                    self._discard_pending_alarms(
                        session,
                        pending,
                        preserve=False,
                    )
                    continue
                pending.items.clear()
        if first_delivery_error is not None:
            raise first_delivery_error

    def _record_alarm_history_without_delivery(
        self,
        values: Mapping[str, float],
        period: int,
    ) -> None:
        rule_transitions, next_active = self._evaluate_rules(values, period)
        injected: tuple[InjectedTransition, ...] = ()
        if self.faults is not None:
            injected = self.faults.collect_transitions(
                event_time=period,
            )
        transitions = [
            *rule_transitions,
            *(self._injected_payload(item) for item in injected),
        ]
        self._alarm_history.extend(
            copy.deepcopy(item) for item in transitions
        )
        self._active_alarms = next_active
        if self.faults is not None:
            self.faults.consume_transitions(len(injected))

    async def _push_data(
        self,
        session: Session,
        values: Mapping[str, float],
        period: int,
        deliver: Delivery,
        *,
        generation: int,
    ) -> None:
        pending = self._pending_data_by_token.get(session.token)
        if pending is None or pending.owner is not session:
            pending = PendingData(
                owner=session,
                pages=self._data_pages(values, period),
            )
            self._pending_data_by_token[session.token] = pending
        while pending.pages:
            if (
                self._generation != generation
                or not self.sessions.is_active(session)
            ):
                self._discard_pending_data(session, pending)
                return
            if self.faults is not None and self.faults.disconnected:
                return
            await self._wait_latency()
            if (
                self._generation != generation
                or not self.sessions.is_active(session)
                or (
                    self.faults is not None
                    and self.faults.disconnected
                )
            ):
                self._discard_pending_data(session, pending)
                return
            await _deliver(
                deliver,
                _receiver_url(session, "online_data_push"),
                pending.pages[0],
                token=session.token,
            )
            if (
                self._generation != generation
                or not self.sessions.is_active(session)
            ):
                self._discard_pending_data(session, pending)
                return
            pending.pages.pop(0)
        self._discard_pending_data(session, pending)

    def _discard_pending_data(
        self,
        session: Session,
        pending: PendingData,
    ) -> None:
        if self._pending_data_by_token.get(session.token) is pending:
            self._pending_data_by_token.pop(session.token, None)

    def _discard_pending_alarms(
        self,
        session: Session,
        pending: PendingAlarms,
        *,
        preserve: bool,
    ) -> None:
        if self._pending_by_token.get(session.token) is pending:
            if preserve:
                self._retain_undelivered_alarms(pending.items)
            self._pending_by_token.pop(session.token, None)

    def _retain_undelivered_alarms(
        self,
        items: list[dict[str, Any]],
    ) -> None:
        known = {
            (item["guid"], item["msg_type"])
            for item in self._undelivered_alarms
        }
        for item in items:
            key = (item["guid"], item["msg_type"])
            if key in known:
                continue
            if len(self._undelivered_alarms) >= self.max_pending_alarms:
                raise PendingOverflowError(
                    "undelivered alarm capacity reached"
                )
            self._undelivered_alarms.append(item)
            known.add(key)

    def _data_pages(
        self,
        values: Mapping[str, float],
        period: int,
    ) -> list[dict[str, Any]]:
        devices = self.topology.devices
        total_pages = math.ceil(len(devices) / self.page_devices)
        page_key = (
            self.faults.schema_variant.page_key
            if self.faults is not None
            else "page_size"
        )
        return [
            {
                "version": self.version,
                "data": {
                    "period": period,
                    "page_no": offset // self.page_devices + 1,
                    page_key: total_pages,
                    "devices": [
                        self._device_payload(device, values, period)
                        for device in devices[
                            offset : offset + self.page_devices
                        ]
                    ],
                },
            }
            for offset in range(0, len(devices), self.page_devices)
        ]

    def _device_payload(
        self,
        device: Device,
        values: Mapping[str, float],
        period: int,
    ) -> dict[str, Any]:
        points = self.topology.points_for(device.resource_id)
        offline = (
            self.faults is not None
            and self.faults.is_device_offline(device.resource_id)
        )
        return {
            "resource_id": device.resource_id,
            "status": 0 if offline else 1,
            "points": None
            if offline
            else [
                {
                    "resource_id": point.resource_id,
                    "real_value": _value_string(values[point.resource_id]),
                    "save_time": period,
                }
                for point in points
            ]
            or None,
        }

    async def _wait_latency(self) -> None:
        if self.faults is not None and self.faults.latency_ms:
            await asyncio.sleep(self.faults.latency_ms / 1_000)

    def _injected_payload(
        self,
        transition: InjectedTransition,
    ) -> dict[str, Any]:
        point = self._points[transition.point_id]
        device = self._devices[point.parent_id]
        recovery = {
            "recover_time": (
                transition.transition_time
                if transition.msg_type == 1
                else 0
            ),
            "recover_des": (
                f"{transition.content}恢复"
                if transition.msg_type == 1
                else ""
            ),
            "recover_by": "",
        }
        return {
            "guid": transition.guid,
            "resource_id": transition.point_id,
            "msg_type": transition.msg_type,
            "event_location": device.location,
            "event_source": f"{device.name}/{point.name}",
            "masked": 0,
            "event_alarm": {
                "event_type": 2,
                "event_snapshot": _value_string(transition.snapshot),
                "event_level": str(transition.level),
                "event_time": transition.occurrence_time,
                "content": transition.content,
                "event_suggest": "",
            },
            "event_recover": recovery,
            "event_accept": {
                "accept_time": 0,
                "accept_des": "",
                "accept_by": "",
            },
            "event_confirm": {
                "confirm_time": 0,
                "confirm_des": "",
                "confirm_by": "",
            },
        }

    def _evaluate_rules(
        self,
        values: Mapping[str, float],
        period: int,
    ) -> tuple[
        list[dict[str, Any]],
        dict[tuple[str, str], ActiveAlarm],
    ]:
        transitions: list[dict[str, Any]] = []
        next_active = dict(self._active_alarms)
        for point in self.topology.points:
            value = values[point.resource_id]
            device = self._devices[point.parent_id]
            for rule in point.rules:
                if rule.disabled:
                    continue
                key = (point.resource_id, rule.rule_id)
                active = next_active.get(key)
                if active is None and _compare(
                    value,
                    rule.operator,
                    rule.operand,
                ):
                    active = ActiveAlarm(
                        guid=str(
                            uuid.uuid5(
                                uuid.NAMESPACE_URL,
                                (
                                    f"dh-ems:{point.resource_id}:"
                                    f"{rule.rule_id}:{period}"
                                ),
                            )
                        ),
                        event_time=period,
                        snapshot=_value_string(value),
                    )
                    next_active[key] = active
                    transitions.append(
                        _alarm_payload(
                            device,
                            point,
                            rule,
                            active,
                            msg_type=0,
                            transition_time=period,
                        )
                    )
                elif active is not None and _compare(
                    value,
                    rule.restore_operator,
                    rule.restore_operand,
                ):
                    transitions.append(
                        _alarm_payload(
                            device,
                            point,
                            rule,
                            active,
                            msg_type=1,
                            transition_time=period,
                        )
                    )
                    next_active.pop(key, None)
        return transitions, next_active


async def _deliver(
    deliver: Delivery,
    url: str,
    payload: dict[str, Any],
    *,
    token: str | None = None,
) -> None:
    # 平台在存在活动会话 token 时要求推送携带该 token（issue #12）。
    ack = await deliver(url, payload, {"token": token} if token else None)
    if not _is_success_ack(ack):
        raise AckError(f"receiver returned an invalid ACK for {url}")


def _is_success_ack(ack: Any) -> bool:
    if not isinstance(ack, Mapping):
        return False
    if set(ack) != {"error_code", "error_msg", "data"}:
        return False
    error_code = ack["error_code"]
    data = ack["data"]
    return (
        isinstance(error_code, int)
        and not isinstance(error_code, bool)
        and error_code == 0
        and ack["error_msg"] == "ok"
        and isinstance(data, Mapping)
        and set(data) == {"status"}
        and data["status"] is True
    )


def _receiver_url(session: Session, endpoint: str) -> str:
    return (
        f"http://{session.receiver_host}:{session.receiver_port}"
        f"/north/{endpoint}"
    )


def _compare(value: float, operator: str, operand: float) -> bool:
    if operator == ">":
        return value > operand
    if operator == "<":
        return value < operand
    if operator == "=":
        return math.isclose(value, operand, rel_tol=0.0, abs_tol=1e-9)
    if operator == ">=":
        return value >= operand
    if operator == "<=":
        return value <= operand
    if operator == "!=":
        return not math.isclose(value, operand, rel_tol=0.0, abs_tol=1e-9)
    raise ValueError(f"unsupported event rule operator: {operator}")


def _alarm_payload(
    device: Device,
    point: Point,
    rule: EventRule,
    active: ActiveAlarm,
    *,
    msg_type: int,
    transition_time: int,
) -> dict[str, Any]:
    recovery = {
        "recover_time": transition_time if msg_type == 1 else 0,
        "recover_des": f"{rule.content}恢复" if msg_type == 1 else "",
        "recover_by": "",
    }
    return {
        "guid": active.guid,
        "resource_id": point.resource_id,
        "msg_type": msg_type,
        "event_location": device.location,
        "event_source": f"{device.name}/{point.name}",
        "masked": 0,
        "event_alarm": {
            "event_type": rule.alarm_type,
            "event_snapshot": active.snapshot,
            "event_level": str(rule.level),
            "event_time": active.event_time,
            "content": rule.content,
            "event_suggest": "",
        },
        "event_recover": recovery,
        "event_accept": {
            "accept_time": 0,
            "accept_des": "",
            "accept_by": "",
        },
        "event_confirm": {
            "confirm_time": 0,
            "confirm_des": "",
            "confirm_by": "",
        },
    }


def _value_string(value: float) -> str:
    if value.is_integer():
        return str(int(value))
    return format(value, "g")
