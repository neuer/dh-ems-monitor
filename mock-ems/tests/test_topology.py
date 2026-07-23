from __future__ import annotations

import math
from collections import Counter

import pytest

from mock_ems.topology import DEVICE_TEMPLATES, MockConfig, build_topology


EXPECTED_DEVICE_COUNTS = {
    "UPS": 4,
    "精密空调": 8,
    "配电柜": 6,
    "温湿度": 80,
    "蓄电池组": 4,
    "柴油发电机": 1,
    "虚拟设备": 25,
}

EXPECTED_TEMPLATE_POINT_COUNTS = {
    "UPS": 24,
    "精密空调": 18,
    "配电柜": 32,
    "温湿度": 2,
    "蓄电池组": 16,
    "柴油发电机": 12,
    "虚拟设备": 8,
}


def test_config_defaults_and_rejects_impossible_exact_point_targets() -> None:
    assert MockConfig.from_env({}) == MockConfig(device_count=128, point_count=0)
    assert MockConfig.from_env(
        {"MOCK_DEVICES": "500", "MOCK_POINTS": "10000"}
    ) == MockConfig(device_count=500, point_count=10000)

    with pytest.raises(ValueError, match="MOCK_DEVICES"):
        MockConfig.from_env({"MOCK_DEVICES": "0"})
    with pytest.raises(ValueError, match="MOCK_POINTS"):
        MockConfig.from_env({"MOCK_POINTS": "-1"})
    with pytest.raises(ValueError, match="at least one point per device"):
        MockConfig(device_count=10, point_count=9)


def test_default_topology_matches_the_fixed_business_world() -> None:
    topology = build_topology(MockConfig(), seed=20260724)

    assert [
        (space.name, space.space_type, space.parent_id)
        for space in topology.spaces
    ] == [
        ("华东园区", "2", "project_root"),
        ("1号楼", "3", "space_park"),
        ("3F", "4", "space_building_1"),
        ("机房301", "5", "space_floor_3"),
        ("电池间302", "5", "space_floor_3"),
        ("配电室303", "5", "space_floor_3"),
    ]
    assert all(space.ci_type == "5" for space in topology.spaces)
    assert topology.spaces[0].location == "project_root/"
    assert topology.spaces[-1].location.endswith("/space_floor_3/")

    assert len(topology.devices) == 128
    assert Counter(device.device_type for device in topology.devices) == (
        EXPECTED_DEVICE_COUNTS
    )
    assert {device.parent_id for device in topology.devices} == {
        "space_room_301",
        "space_room_302",
        "space_room_303",
    }
    assert all(device.ci_type == "2" for device in topology.devices)
    assert all(device.location.endswith(f"/{device.parent_id}/") for device in topology.devices)
    assert len({device.resource_id for device in topology.devices}) == 128

    assert len(topology.points) == 868
    assert len({point.resource_id for point in topology.points}) == 868
    assert all(point.ci_type == "3" for point in topology.points)
    assert all(point.spot_type in {"1", "2"} for point in topology.points)
    assert all(point.access == "r" for point in topology.points)


def test_templates_include_protocol_faithful_rules_filters_and_mappers() -> None:
    assert {
        name: template.point_count for name, template in DEVICE_TEMPLATES.items()
    } == EXPECTED_TEMPLATE_POINT_COUNTS

    topology = build_topology(MockConfig(), seed=7)
    ups = next(device for device in topology.devices if device.device_type == "UPS")
    ups_points = {point.name: point for point in topology.points_for(ups.resource_id)}

    output_voltage = ups_points["输出电压A相"]
    assert output_voltage.filter_raw == (
        "filter=DefFilter;max=1000;min=-100;times=2"
    )
    assert output_voltage.event_rules == (
        f"id={output_voltage.resource_id}_1;"
        "event_generator=DefEventGenerator;"
        "operator=>;operand=235;"
        "restore_operator=<;restore_operand=230;"
        "content=输出电压A相越限;suggest=;"
        "alarm_type=2;level=1;disabled=false;"
        "codec=;codecex=;twinkle_time=0;continuous_time=0",
    )

    battery_voltage = ups_points["电池组电压"]
    assert battery_voltage.event_rules == (
        f"id={battery_voltage.resource_id}_1;"
        "event_generator=DefEventGenerator;"
        "operator=<;operand=400;"
        "restore_operator=>;restore_operand=410;"
        "content=电池组电压越限;suggest=;"
        "alarm_type=2;level=2;disabled=false;"
        "codec=;codecex=;twinkle_time=0;continuous_time=0",
    )

    mains = ups_points["市电状态"]
    assert mains.spot_type == "2"
    assert mains.mapper == "1=正常;0=停电"
    assert mains.event_rules == (
        f"id={mains.resource_id}_1;"
        "event_generator=DefEventGenerator;"
        "operator==;operand=0;"
        "restore_operator==;restore_operand=1;"
        "content=市电状态越限;suggest=;"
        "alarm_type=2;level=1;disabled=false;"
        "codec=;codecex=;twinkle_time=0;continuous_time=0",
    )
    assert mains.normal_value == 1

    representative_points = {
        "UPS": "输出电压A相",
        "精密空调": "回风温度",
        "配电柜": "回路电压-1",
        "温湿度": "温度",
        "蓄电池组": "单体电压-01",
        "柴油发电机": "油位",
    }
    for device_type, point_name in representative_points.items():
        device = next(
            item for item in topology.devices if item.device_type == device_type
        )
        assert len(topology.points_for(device.resource_id)) == (
            EXPECTED_TEMPLATE_POINT_COUNTS[device_type]
        )
        representative = next(
            point
            for point in topology.points_for(device.resource_id)
            if point.name == point_name
        )
        assert representative.event_rules
        assert representative.filter_raw.startswith("filter=DefFilter;max=")
        assert ";min=" in representative.filter_raw
        assert representative.filter_raw.endswith(";times=2")

    virtual = next(
        item for item in topology.devices if item.device_type == "虚拟设备"
    )
    assert len(topology.points_for(virtual.resource_id)) == 8

    power = next(
        item for item in topology.devices if item.device_type == "配电柜"
    )
    circuit_voltage = next(
        point
        for point in topology.points_for(power.resource_id)
        if point.name == "回路电压-1"
    )
    common_suffix = (
        "content=回路电压-1越限;suggest=;"
        "alarm_type=2;level=2;disabled=false;"
        "codec=;codecex=;twinkle_time=0;continuous_time=0"
    )
    assert circuit_voltage.event_rules == (
        f"id={circuit_voltage.resource_id}_1;"
        "event_generator=DefEventGenerator;"
        "operator=>;operand=242;"
        "restore_operator=<;restore_operand=238;"
        f"{common_suffix}",
        f"id={circuit_voltage.resource_id}_2;"
        "event_generator=DefEventGenerator;"
        "operator=<;operand=198;"
        "restore_operator=>;restore_operand=202;"
        f"{common_suffix}",
    )

    generator = next(
        device
        for device in topology.devices
        if device.device_type == "柴油发电机"
    )
    rpm = next(
        point
        for point in topology.points_for(generator.resource_id)
        if point.name == "转速"
    )
    assert rpm.filter_raw == "filter=DefFilter;max=3000;min=0;times=2"
    assert 0 <= rpm.value_at(900) <= 3_000


def test_exact_capacity_target_is_deterministic_and_preserves_every_device() -> None:
    config = MockConfig(device_count=500, point_count=10000)
    first = build_topology(config, seed=42)
    second = build_topology(config, seed=42)

    assert len(first.devices) == 500
    assert len(first.points) == 10000
    assert first.spaces == second.spaces
    assert first.devices == second.devices
    assert first.points == second.points
    assert [point.value_at(12_345) for point in first.points[:200]] == [
        point.value_at(12_345) for point in second.points[:200]
    ]
    assert all(first.points_for(device.resource_id) for device in first.devices)
    assert any(point.name.startswith("虚拟AI-") for point in first.points)

    cropped = build_topology(
        MockConfig(device_count=128, point_count=128),
        seed=42,
    )
    assert len(cropped.points) == 128
    assert all(
        len(cropped.points_for(device.resource_id)) == 1
        for device in cropped.devices
    )

    natural = build_topology(MockConfig(), seed=42)
    partly_cropped = build_topology(
        MockConfig(device_count=128, point_count=500),
        seed=42,
    )
    repeated_crop = build_topology(
        MockConfig(device_count=128, point_count=500),
        seed=42,
    )
    assert len(partly_cropped.points) == 500
    assert len({point.resource_id for point in partly_cropped.points}) == 500
    assert partly_cropped.points == repeated_crop.points
    for device in partly_cropped.devices:
        retained = partly_cropped.points_for(device.resource_id)
        source = natural.points_for(device.resource_id)
        assert retained
        assert retained == source[: len(retained)]


def test_ai_waveform_and_di_low_frequency_behavior_are_reproducible() -> None:
    topology = build_topology(MockConfig(), seed=123)
    ai = next(point for point in topology.points if point.spot_type == "1")

    value = ai.value_at(1_800.0)
    assert value == ai.value_at(1_800.0)
    assert value != ai.value_at(1_800.0 + ai.period_s / 4)
    assert ai.baseline - ai.amplitude * 2 <= value <= ai.baseline + ai.amplitude * 2
    residuals = [
        ai.value_at(timestamp)
        - round(
            ai.baseline
            + ai.amplitude
            * math.sin((timestamp / ai.period_s) * math.tau + ai.phase),
            3,
        )
        for timestamp in (600.0, 900.0, 1_200.0, 1_500.0)
    ]
    assert any(abs(residual) >= 0.01 for residual in residuals)
    assert len({round(residual, 3) for residual in residuals}) > 1

    free_di = next(
        point
        for point in topology.points
        if point.spot_type == "2" and not point.event_rules
    )
    assert 600 <= free_di.flip_interval_s <= 3_600
    assert free_di.value_at(0) != free_di.value_at(free_di.flip_interval_s)

    ruled_di = next(
        point
        for point in topology.points
        if point.spot_type == "2" and point.event_rules
    )
    assert ruled_di.value_at(0) == ruled_di.normal_value
    assert ruled_di.value_at(100_000) == ruled_di.normal_value
