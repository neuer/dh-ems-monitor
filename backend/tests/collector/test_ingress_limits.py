"""Issue #65: byte size alone is not a bound on the work a push can cause."""

from __future__ import annotations

import json
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from app.collector.application import _parse_push_body
from app.collector.ingress import (
    MAX_ALARMS_PER_BATCH,
    MAX_DEVICES_PER_PAGE,
    MAX_POINTS_PER_DEVICE,
    _normalize_alarm_push,
    _normalize_data_push,
    _resource_id,
)
from tests.collector.test_ingress_auth import (
    NOW,
    FakeRedis,
    build_app,
    make_policy,
)


VERSION = "20170714124155"
PERIOD = int(NOW.timestamp())


def device(index: int, *, points: int = 0) -> dict[str, Any]:
    return {
        "resource_id": f"device-{index}",
        "status": 1,
        "points": [
            {
                "resource_id": f"point-{index}-{n}",
                "real_value": "1.0",
                "save_time": PERIOD,
            }
            for n in range(points)
        ]
        or None,
    }


def data_payload(devices: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "version": VERSION,
        "data": {
            "period": PERIOD,
            "page_no": 1,
            "page_size": 1,
            "devices": devices,
        },
    }


def alarm_item(index: int) -> dict[str, Any]:
    return {
        "guid": f"alarm-{index}",
        "resource_id": f"point-{index}",
        "msg_type": 0,
        "event_alarm": {
            "event_time": PERIOD,
            "event_level": 1,
            "content": "温度过高",
        },
    }


def normalize_data(devices: list[dict[str, Any]]) -> dict[str, Any]:
    return _normalize_data_push(
        data_payload(devices),
        expected_version=VERSION,
        now=NOW,
    )


def test_conflicting_resource_aliases_are_refused() -> None:
    with pytest.raises(ValueError, match="conflicting"):
        _resource_id({"resource_id": "a", "resource_ids": ["b"]})


def test_agreeing_resource_aliases_are_accepted() -> None:
    assert _resource_id({"resource_id": "a", "resource_ids": ["a"]}) == "a"
    assert _resource_id({"resource_id": "a"}) == "a"
    assert _resource_id({"resource_ids": ["a"]}) == "a"


def test_overlong_identifiers_are_refused() -> None:
    with pytest.raises(ValueError, match="invalid EMS resource_id"):
        _resource_id({"resource_id": "x" * 257})


def test_conflicting_alarm_aliases_are_refused() -> None:
    payload = {
        "version": VERSION,
        "data": {"alarms": [alarm_item(1)], "alarm": [alarm_item(2)]},
    }

    with pytest.raises(ValueError, match="conflicting EMS alarm aliases"):
        _normalize_alarm_push(payload, expected_version=VERSION, now=NOW)


def test_agreeing_alarm_aliases_are_accepted() -> None:
    items = [alarm_item(1)]
    payload = {
        "version": VERSION,
        "data": {"alarms": items, "alarm": items},
    }

    assert len(
        _normalize_alarm_push(payload, expected_version=VERSION, now=NOW)
    ) == 1


def test_conflicting_page_aliases_are_refused() -> None:
    payload = data_payload([])
    payload["data"]["page_num"] = 9

    with pytest.raises(ValueError, match="conflicting EMS page aliases"):
        _normalize_data_push(payload, expected_version=VERSION, now=NOW)


def test_device_count_is_bounded() -> None:
    ok = [device(index) for index in range(MAX_DEVICES_PER_PAGE)]
    too_many = [device(index) for index in range(MAX_DEVICES_PER_PAGE + 1)]

    assert len(normalize_data(ok)["data"]["devices"]) == MAX_DEVICES_PER_PAGE
    with pytest.raises(ValueError, match="too many EMS devices"):
        normalize_data(too_many)


def test_points_per_device_are_bounded() -> None:
    with pytest.raises(ValueError, match="too many EMS points on one device"):
        normalize_data([device(1, points=MAX_POINTS_PER_DEVICE + 1)])


def test_total_points_per_page_are_bounded() -> None:
    # Each device stays under its own cap, but together they exceed the page
    # budget -- the case a per-device limit alone would miss.
    devices = [
        device(index, points=MAX_POINTS_PER_DEVICE)
        for index in range(50)
    ]

    with pytest.raises(ValueError, match="too many EMS points in one page"):
        normalize_data(devices)


def test_alarm_batch_size_is_bounded() -> None:
    payload = {
        "version": VERSION,
        "data": {
            "alarms": [
                alarm_item(index)
                for index in range(MAX_ALARMS_PER_BATCH + 1)
            ]
        },
    }

    with pytest.raises(ValueError, match="too many EMS alarms"):
        _normalize_alarm_push(payload, expected_version=VERSION, now=NOW)


def test_duplicate_json_keys_are_refused() -> None:
    with pytest.raises(ValueError, match="duplicate EMS push key"):
        _parse_push_body(b'{"version":"a","version":"b"}')


def test_non_finite_numbers_are_refused() -> None:
    for body in (b'{"v":NaN}', b'{"v":Infinity}', b'{"v":-Infinity}'):
        with pytest.raises(ValueError):
            _parse_push_body(body)


def test_deep_nesting_is_refused() -> None:
    deep = b"[" * 40 + b"]" * 40

    with pytest.raises(ValueError, match="nesting is too deep"):
        _parse_push_body(deep)


def test_shallow_nesting_is_accepted() -> None:
    assert _parse_push_body(b"[" * 8 + b"]" * 8) == json.loads(
        "[" * 8 + "]" * 8
    )


def test_invalid_encoding_is_refused() -> None:
    with pytest.raises(ValueError, match="invalid EMS push encoding"):
        _parse_push_body(b"\xff\xfe")


def test_brackets_inside_strings_do_not_count_as_nesting() -> None:
    assert _parse_push_body(b'{"note":"[[[[[[[[[[[[[[[[[[[[[[[[[[[[[["}') == {
        "note": "[" * 30
    }


@pytest.mark.asyncio
async def test_a_conflicting_alias_is_rejected_over_http_without_enqueue() -> None:
    redis = FakeRedis({"token": "active-token"})
    app = build_app(redis, make_policy())
    body = json.dumps(
        {
            "version": VERSION,
            "data": {
                "period": PERIOD,
                "page_no": 1,
                "page_size": 1,
                "devices": [
                    {
                        "resource_id": "device-1",
                        "resource_ids": ["device-2"],
                        "status": 1,
                        "points": None,
                    }
                ],
            },
        }
    ).encode("utf-8")

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://collector",
    ) as client:
        response = await client.post(
            "/north/online_data_push",
            content=body,
            headers={"token": "active-token"},
        )

    assert response.json() == {
        "error_code": 1,
        "error_msg": "request rejected",
        "data": {"status": False},
    }
    assert redis.entries == []


@pytest.mark.asyncio
async def test_a_duplicate_key_is_rejected_over_http_without_enqueue() -> None:
    redis = FakeRedis({"token": "active-token"})
    app = build_app(redis, make_policy())

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://collector",
    ) as client:
        response = await client.post(
            "/north/online_data_push",
            content=b'{"version":"a","version":"' + VERSION.encode() + b'"}',
            headers={"token": "active-token"},
        )

    assert response.json()["error_code"] == 1
    assert redis.entries == []


def test_bounds_are_documented_as_constants() -> None:
    # Kept as module constants so the protocol document and the mock can cite
    # the same numbers.
    assert MAX_DEVICES_PER_PAGE == 500
    assert MAX_POINTS_PER_DEVICE == 500
    assert MAX_ALARMS_PER_BATCH == 500
