"""Deterministic topology and telemetry generation for the Mock EMS."""

from __future__ import annotations

import math
import os
import random
from collections import Counter
from dataclasses import dataclass, field
from typing import Mapping


DEFAULT_DEVICE_COUNT = 128
DEFAULT_POINT_COUNT = 0


def _number(value: float) -> str:
    return format(value, "g")


@dataclass(frozen=True, slots=True)
class MockConfig:
    """Scale controls shared by Compose and the generator."""

    device_count: int = DEFAULT_DEVICE_COUNT
    point_count: int = DEFAULT_POINT_COUNT

    def __post_init__(self) -> None:
        if self.device_count <= 0:
            raise ValueError("MOCK_DEVICES must be a positive integer")
        if self.point_count < 0:
            raise ValueError("MOCK_POINTS must be zero or a positive integer")
        if 0 < self.point_count < self.device_count:
            raise ValueError(
                "MOCK_POINTS must allow at least one point per device"
            )

    @classmethod
    def from_env(
        cls,
        values: Mapping[str, str] | None = None,
    ) -> MockConfig:
        source = os.environ if values is None else values
        try:
            device_count = int(
                source.get("MOCK_DEVICES", str(DEFAULT_DEVICE_COUNT))
            )
        except ValueError as exc:
            raise ValueError("MOCK_DEVICES must be a positive integer") from exc
        try:
            point_count = int(
                source.get("MOCK_POINTS", str(DEFAULT_POINT_COUNT))
            )
        except ValueError as exc:
            raise ValueError(
                "MOCK_POINTS must be zero or a positive integer"
            ) from exc
        return cls(device_count=device_count, point_count=point_count)


@dataclass(frozen=True, slots=True)
class RuleDefinition:
    operator: str
    operand: float
    restore_operator: str
    restore_operand: float
    level: int
    alarm_type: int = 2


@dataclass(frozen=True, slots=True)
class EventRule:
    """Structured rule plus the V2.23 raw-string representation."""

    rule_id: str
    operator: str
    operand: float
    restore_operator: str
    restore_operand: float
    level: int
    content: str
    alarm_type: int = 2
    event_generator: str = "DefEventGenerator"
    disabled: bool = False
    twinkle_time: int = 0
    continuous_time: int = 0

    def to_raw(self) -> str:
        disabled = str(self.disabled).lower()
        return (
            f"id={self.rule_id};"
            f"event_generator={self.event_generator};"
            f"operator={self.operator};"
            f"operand={_number(self.operand)};"
            f"restore_operator={self.restore_operator};"
            f"restore_operand={_number(self.restore_operand)};"
            f"content={self.content};"
            "suggest=;"
            f"alarm_type={self.alarm_type};"
            f"level={self.level};"
            f"disabled={disabled};"
            "codec=;codecex=;"
            f"twinkle_time={self.twinkle_time};"
            f"continuous_time={self.continuous_time}"
        )


@dataclass(frozen=True, slots=True)
class PointDefinition:
    name: str
    spot_type: str
    unit: str = ""
    baseline: float = 50.0
    amplitude: float = 5.0
    mapper: str = ""
    normal_value: int = 0
    rules: tuple[RuleDefinition, ...] = ()
    filter_min: float = -100.0
    filter_max: float = 1_000.0
    filter_times: int = 2


@dataclass(frozen=True, slots=True)
class DeviceTemplate:
    name: str
    point_count: int
    points: tuple[PointDefinition, ...]
    room_id: str


@dataclass(frozen=True, slots=True)
class Space:
    resource_id: str
    name: str
    space_type: str
    parent_id: str
    location: str
    ci_type: str = "5"


@dataclass(frozen=True, slots=True)
class Device:
    resource_id: str
    name: str
    device_type: str
    parent_id: str
    location: str
    ci_type: str = "2"
    link: str = ""


@dataclass(frozen=True, slots=True)
class Point:
    resource_id: str
    name: str
    spot_type: str
    parent_id: str
    unit: str
    mapper: str
    baseline: float
    amplitude: float
    normal_value: int
    rules: tuple[EventRule, ...]
    filter_raw: str
    period_s: float
    phase: float
    flip_interval_s: int
    flip_phase_s: int
    noise_seed: str = field(repr=False)
    ci_type: str = "3"
    access: str = "r"

    @property
    def event_rules(self) -> tuple[str, ...]:
        return tuple(rule.to_raw() for rule in self.rules)

    def value_at(self, timestamp: float) -> float:
        """Return a deterministic AI wave or low-frequency DI state."""

        if self.spot_type == "2":
            if self.rules:
                return float(self.normal_value)
            step = math.floor(
                (timestamp + self.flip_phase_s) / self.flip_interval_s
            )
            return float(self.normal_value ^ (step % 2))

        angle = (timestamp / self.period_s) * math.tau + self.phase
        noise_rng = random.Random(f"{self.noise_seed}:{timestamp:.6f}")
        noise_limit = self.amplitude * 0.2
        noise = max(
            -noise_limit,
            min(noise_limit, noise_rng.gauss(0.0, self.amplitude * 0.08)),
        )
        return round(
            self.baseline + self.amplitude * math.sin(angle) + noise,
            3,
        )


@dataclass(frozen=True, slots=True)
class Topology:
    spaces: tuple[Space, ...]
    devices: tuple[Device, ...]
    points: tuple[Point, ...]
    _points_by_device: Mapping[str, tuple[Point, ...]] = field(
        repr=False,
        compare=False,
    )

    def points_for(self, device_id: str) -> tuple[Point, ...]:
        return self._points_by_device.get(device_id, ())


def _rule(
    operator: str,
    operand: float,
    restore_operator: str,
    restore_operand: float,
    level: int,
) -> RuleDefinition:
    return RuleDefinition(
        operator=operator,
        operand=operand,
        restore_operator=restore_operator,
        restore_operand=restore_operand,
        level=level,
    )


def _ai(
    name: str,
    unit: str,
    baseline: float,
    amplitude: float,
    *rules: RuleDefinition,
    filter_min: float = -100.0,
    filter_max: float = 1_000.0,
) -> PointDefinition:
    return PointDefinition(
        name=name,
        spot_type="1",
        unit=unit,
        baseline=baseline,
        amplitude=amplitude,
        rules=tuple(rules),
        filter_min=filter_min,
        filter_max=filter_max,
    )


def _di(
    name: str,
    mapper: str,
    normal_value: int,
    *rules: RuleDefinition,
) -> PointDefinition:
    return PointDefinition(
        name=name,
        spot_type="2",
        mapper=mapper,
        baseline=float(normal_value),
        amplitude=0.0,
        normal_value=normal_value,
        rules=tuple(rules),
        filter_min=0.0,
        filter_max=1.0,
    )


def _fill(
    points: list[PointDefinition],
    target: int,
) -> tuple[PointDefinition, ...]:
    synthetic_index = 1
    while len(points) < target:
        points.append(
            _ai(
                f"虚拟AI-{synthetic_index:02d}",
                "",
                50.0,
                5.0,
            )
        )
        synthetic_index += 1
    return tuple(points)


def _ups_template() -> DeviceTemplate:
    points = [
        *[
            _ai(
                f"输出电压{phase}相",
                "V",
                220.0,
                3.0,
                _rule(">", 235, "<", 230, 1),
            )
            for phase in "ABC"
        ],
        *[
            _ai(f"输入电压{phase}相", "V", 224.0, 2.0)
            for phase in "ABC"
        ],
        _ai(
            "输出负载率",
            "%",
            60.0,
            8.0,
            _rule(">", 85, "<", 80, 2),
        ),
        _ai(
            "电池组电压",
            "V",
            432.0,
            3.0,
            _rule("<", 400, ">", 410, 2),
        ),
        _ai("电池后备时间", "min", 42.0, 2.0),
        _di(
            "旁路状态",
            "1=旁路;0=正常",
            0,
            _rule("=", 1, "=", 0, 2),
        ),
        _di(
            "市电状态",
            "1=正常;0=停电",
            1,
            _rule("=", 0, "=", 1, 1),
        ),
    ]
    return DeviceTemplate(
        name="UPS",
        point_count=24,
        points=_fill(points, 24),
        room_id="space_room_301",
    )


def _cooling_template() -> DeviceTemplate:
    points = [
        _ai(
            "回风温度",
            "℃",
            23.0,
            1.5,
            _rule(">", 28, "<", 26, 2),
        ),
        _ai("送风温度", "℃", 16.0, 1.0),
        _ai(
            "回风湿度",
            "%RH",
            45.0,
            5.0,
            _rule("<", 20, ">", 30, 3),
        ),
        _di("压缩机运行", "1=运行;0=停止", 1),
        _di(
            "滤网告警",
            "1=告警;0=正常",
            0,
            _rule("=", 1, "=", 0, 4),
        ),
    ]
    return DeviceTemplate(
        name="精密空调",
        point_count=18,
        points=_fill(points, 18),
        room_id="space_room_301",
    )


def _power_template() -> DeviceTemplate:
    voltage_rules = (
        _rule(">", 242, "<", 238, 2),
        _rule("<", 198, ">", 202, 2),
    )
    points = [
        *[
            _ai(f"回路电压-{index}", "V", 220.0, 3.0, *voltage_rules)
            for index in range(1, 7)
        ],
        *[
            _ai(f"回路电流-{index}", "A", 30.0, 10.0)
            for index in range(1, 7)
        ],
        _di(
            "主开关状态",
            "1=合闸;0=分闸",
            1,
            _rule("=", 0, "=", 1, 1),
        ),
        _di(
            "A路市电",
            "1=正常;0=停电",
            1,
            _rule("=", 0, "=", 1, 1),
        ),
        _di(
            "B路市电",
            "1=正常;0=停电",
            1,
            _rule("=", 0, "=", 1, 1),
        ),
    ]
    return DeviceTemplate(
        name="配电柜",
        point_count=32,
        points=_fill(points, 32),
        room_id="space_room_303",
    )


def _temperature_template() -> DeviceTemplate:
    return DeviceTemplate(
        name="温湿度",
        point_count=2,
        points=(
            _ai(
                "温度",
                "℃",
                24.0,
                1.5,
                _rule(">", 28, "<", 26, 3),
            ),
            _ai(
                "湿度",
                "%RH",
                45.0,
                5.0,
                _rule("<", 20, ">", 30, 3),
            ),
        ),
        room_id="space_room_301",
    )


def _battery_template() -> DeviceTemplate:
    points = [
        *[
            _ai(
                f"单体电压-{index:02d}",
                "V",
                2.23,
                0.05,
                _rule("<", 2.0, ">", 2.1, 3),
            )
            for index in range(1, 13)
        ],
        _ai("组电压", "V", 432.0, 3.0),
        _ai(
            "环境温度",
            "℃",
            25.0,
            3.0,
            _rule(">", 35, "<", 32, 3),
        ),
    ]
    return DeviceTemplate(
        name="蓄电池组",
        point_count=16,
        points=_fill(points, 16),
        room_id="space_room_302",
    )


def _generator_template() -> DeviceTemplate:
    points = [
        _ai(
            "油位",
            "%",
            80.0,
            5.0,
            _rule("<", 20, ">", 30, 2),
        ),
        _ai("水温", "℃", 75.0, 4.0),
        _ai(
            "转速",
            "rpm",
            1_500.0,
            20.0,
            filter_min=0.0,
            filter_max=3_000.0,
        ),
        _di("运行状态", "1=运行;0=停止", 0),
        _di(
            "综合故障",
            "1=故障;0=正常",
            0,
            _rule("=", 1, "=", 0, 1),
        ),
    ]
    return DeviceTemplate(
        name="柴油发电机",
        point_count=12,
        points=_fill(points, 12),
        room_id="space_room_303",
    )


def _virtual_template() -> DeviceTemplate:
    return DeviceTemplate(
        name="虚拟设备",
        point_count=8,
        points=_fill([], 8),
        room_id="space_room_301",
    )


DEVICE_TEMPLATES: dict[str, DeviceTemplate] = {
    template.name: template
    for template in (
        _ups_template(),
        _cooling_template(),
        _power_template(),
        _temperature_template(),
        _battery_template(),
        _generator_template(),
        _virtual_template(),
    )
}

DEVICE_WEIGHTS: tuple[tuple[str, int], ...] = (
    ("UPS", 4),
    ("精密空调", 8),
    ("配电柜", 6),
    ("温湿度", 80),
    ("蓄电池组", 4),
    ("柴油发电机", 1),
    ("虚拟设备", 25),
)


def _spaces() -> tuple[Space, ...]:
    return (
        Space("space_park", "华东园区", "2", "project_root", "project_root/"),
        Space(
            "space_building_1",
            "1号楼",
            "3",
            "space_park",
            "project_root/space_park/",
        ),
        Space(
            "space_floor_3",
            "3F",
            "4",
            "space_building_1",
            "project_root/space_park/space_building_1/",
        ),
        Space(
            "space_room_301",
            "机房301",
            "5",
            "space_floor_3",
            "project_root/space_park/space_building_1/space_floor_3/",
        ),
        Space(
            "space_room_302",
            "电池间302",
            "5",
            "space_floor_3",
            "project_root/space_park/space_building_1/space_floor_3/",
        ),
        Space(
            "space_room_303",
            "配电室303",
            "5",
            "space_floor_3",
            "project_root/space_park/space_building_1/space_floor_3/",
        ),
    )


def _device_type_sequence(count: int) -> list[str]:
    """Smooth weighted round-robin with the exact 128-device baseline."""

    total_weight = sum(weight for _, weight in DEVICE_WEIGHTS)
    current = [0] * len(DEVICE_WEIGHTS)
    result: list[str] = []
    for _ in range(count):
        for index, (_, weight) in enumerate(DEVICE_WEIGHTS):
            current[index] += weight
        selected = max(range(len(current)), key=lambda index: current[index])
        current[selected] -= total_weight
        result.append(DEVICE_WEIGHTS[selected][0])
    return result


def _devices(count: int, spaces: tuple[Space, ...]) -> tuple[Device, ...]:
    room_locations = {
        space.resource_id: f"{space.location}{space.resource_id}/"
        for space in spaces
        if space.space_type == "5"
    }
    counters: Counter[str] = Counter()
    devices: list[Device] = []
    for index, device_type in enumerate(_device_type_sequence(count), start=1):
        counters[device_type] += 1
        template = DEVICE_TEMPLATES[device_type]
        devices.append(
            Device(
                resource_id=f"0_{index:04d}",
                name=f"{counters[device_type]}#{device_type}",
                device_type=device_type,
                parent_id=template.room_id,
                location=room_locations[template.room_id],
            )
        )
    return tuple(devices)


def _make_point(
    device: Device,
    point_index: int,
    definition: PointDefinition,
    seed: int,
) -> Point:
    resource_id = f"{device.resource_id}_1_{point_index}_0"
    profile_rng = random.Random(f"{seed}:{resource_id}:profile")
    rules = tuple(
        EventRule(
            rule_id=f"{resource_id}_{index}",
            operator=rule_definition.operator,
            operand=rule_definition.operand,
            restore_operator=rule_definition.restore_operator,
            restore_operand=rule_definition.restore_operand,
            level=rule_definition.level,
            alarm_type=rule_definition.alarm_type,
            content=f"{definition.name}越限",
        )
        for index, rule_definition in enumerate(definition.rules, start=1)
    )
    return Point(
        resource_id=resource_id,
        name=definition.name,
        spot_type=definition.spot_type,
        parent_id=device.resource_id,
        unit=definition.unit,
        mapper=definition.mapper,
        baseline=definition.baseline,
        amplitude=definition.amplitude,
        normal_value=definition.normal_value,
        rules=rules,
        filter_raw=(
            "filter=DefFilter;"
            f"max={_number(definition.filter_max)};"
            f"min={_number(definition.filter_min)};"
            f"times={definition.filter_times}"
        ),
        period_s=float(profile_rng.randint(300, 1_800)),
        phase=profile_rng.uniform(0.0, math.tau),
        flip_interval_s=profile_rng.randint(600, 3_600),
        flip_phase_s=profile_rng.randint(0, 599),
        noise_seed=f"{seed}:{resource_id}",
    )


def _natural_points(
    devices: tuple[Device, ...],
    seed: int,
) -> dict[str, list[Point]]:
    result: dict[str, list[Point]] = {}
    for device in devices:
        template = DEVICE_TEMPLATES[device.device_type]
        result[device.resource_id] = [
            _make_point(device, index, definition, seed)
            for index, definition in enumerate(template.points, start=1)
        ]
    return result


def _resize_points(
    devices: tuple[Device, ...],
    points_by_device: dict[str, list[Point]],
    target: int,
    seed: int,
) -> None:
    natural_count = sum(len(points) for points in points_by_device.values())
    if target == 0 or target == natural_count:
        return

    ordered_devices = sorted(devices, key=lambda device: device.resource_id)
    if target < natural_count:
        kept = {
            device.resource_id: [points_by_device[device.resource_id][0]]
            for device in ordered_devices
        }
        remaining = target - len(ordered_devices)
        next_index = 1
        while remaining:
            progressed = False
            for device in ordered_devices:
                source = points_by_device[device.resource_id]
                if next_index < len(source) and remaining:
                    kept[device.resource_id].append(source[next_index])
                    remaining -= 1
                    progressed = True
            if not progressed:
                break
            next_index += 1
        points_by_device.clear()
        points_by_device.update(kept)
        return

    remaining = target - natural_count
    extra_number = 1
    while remaining:
        for device in ordered_devices:
            if not remaining:
                break
            device_points = points_by_device[device.resource_id]
            definition = _ai(
                f"虚拟AI-{extra_number:05d}",
                "",
                50.0,
                5.0,
            )
            device_points.append(
                _make_point(
                    device,
                    len(device_points) + 1,
                    definition,
                    seed,
                )
            )
            remaining -= 1
            extra_number += 1


def build_topology(
    config: MockConfig | None = None,
    *,
    seed: int = 0,
) -> Topology:
    """Build the fixed hierarchy and an exact, deterministic device scale."""

    active_config = MockConfig.from_env() if config is None else config
    spaces = _spaces()
    devices = _devices(active_config.device_count, spaces)
    mutable_points = _natural_points(devices, seed)
    _resize_points(
        devices,
        mutable_points,
        active_config.point_count,
        seed,
    )
    points_by_device = {
        device.resource_id: tuple(mutable_points[device.resource_id])
        for device in devices
    }
    points = tuple(
        point
        for device in devices
        for point in points_by_device[device.resource_id]
    )
    return Topology(
        spaces=spaces,
        devices=devices,
        points=points,
        _points_by_device=points_by_device,
    )
