"""Plain-text notification templates (issue #71).

Rendering has no business with claiming, retrying or channel health, and
mixing it into the pipeline meant a wording change and a delivery-semantics
change looked alike in review.

PRD D13: notification text is plain and carries no links, so every rendered
value is stripped of URLs and bounded in length here rather than at each
call site.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo


class NotificationTemplateError(ValueError):
    """A stored value cannot be rendered into a notification safely."""


_LINK = re.compile(r"(?i)(?:https?://|www\.)\S*")
_DISPLAY_ZONE = ZoneInfo("Asia/Shanghai")
_LEVEL_NAMES = {
    1: "一级",
    2: "二级",
    3: "三级",
    4: "四级",
    5: "五级",
}


def _display_time(value: datetime) -> str:
    return value.astimezone(_DISPLAY_ZONE).strftime("%Y-%m-%d %H:%M:%S")


def render_alarm_notification(
    row: Mapping[str, Any],
    *,
    kind: str,
    level: int,
    occurred_at: datetime,
    recovered_at: datetime | None = None,
) -> str:
    labels = {
        "alarm": "告警",
        "selfmon": "平台自监控告警",
        "remind": "未确认重复提醒",
        "recover": "告警已恢复",
    }
    label = labels.get(kind)
    if label is None:
        raise NotificationTemplateError(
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
        if recovered_at is None:
            raise NotificationTemplateError(
                "recover notification has no recover time"
            )
        lines.append(f"恢复：{_display_time(recovered_at)}")
    return _bounded_template("\n".join(lines))


def render_storm_notification(
    summary: Mapping[str, Any],
    *,
    alarm_count: int,
    window_start: datetime,
    window_end: datetime,
) -> str:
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
        raise NotificationTemplateError(
            "notification template value is invalid"
        )
    return _LINK.sub("[链接已移除]", value.replace("\x00", ""))[:512]


def summary_level(value: object) -> int:
    counts = _count_mapping(value, "storm level_counts")
    levels: list[int] = []
    for key in counts:
        if not key.isdecimal() or int(key) not in {1, 2, 3, 4, 5}:
            raise NotificationTemplateError(
                "storm level_counts is invalid"
            )
        levels.append(int(key))
    return min(levels)


def _count_mapping(
    value: object,
    name: str,
) -> dict[str, int]:
    if not isinstance(value, Mapping) or not value:
        raise NotificationTemplateError(f"{name} is invalid")
    result: dict[str, int] = {}
    for key, count in value.items():
        if (
            not isinstance(key, str)
            or not key
            or isinstance(count, bool)
            or not isinstance(count, int)
            or count <= 0
        ):
            raise NotificationTemplateError(
                f"{name} is invalid"
            )
        result[key] = count
    return result
