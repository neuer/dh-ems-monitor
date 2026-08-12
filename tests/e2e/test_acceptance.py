from __future__ import annotations

import hashlib
import hmac
import io
import json
import os
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx
import openpyxl
import pytest
from redis import Redis

from conftest import db_execute, db_fetch, eventually


def _content(scenario: str) -> str:
    return f"E2E-{scenario}-{uuid.uuid4().hex[:12]}"


def _trigger(
    mock: httpx.Client,
    point_id: str,
    *,
    level: int,
    content: str,
) -> None:
    response = mock.post(
        "/mock/trigger_alarm",
        json={
            "point_id": point_id,
            "level": level,
            "content": content,
        },
    )
    assert response.status_code == 200
    assert response.json() == {"ok": True}


def _alarm(content: str) -> dict[str, Any] | None:
    rows = db_fetch(
        """
        SELECT *
        FROM alarms
        WHERE content = $1 AND occurred
        ORDER BY created_at DESC
        LIMIT 1
        """,
        content,
    )
    return rows[0] if rows else None


def _wait_alarm(content: str, timeout: float = 30) -> dict[str, Any]:
    return eventually(
        lambda: _alarm(content),
        timeout=timeout,
        description=f"alarm {content}",
    )


def _notification_rows(guid: str, kind: str = "alarm") -> list[dict[str, Any]]:
    return db_fetch(
        """
        SELECT channel, kind, status, attempt, sent_at, detail
        FROM notifications
        WHERE alarm_guid = $1 AND kind = $2
        ORDER BY channel, id
        """,
        guid,
        kind,
    )


@pytest.mark.a1
def test_a1_level_one_alarm_reaches_fake_channels_and_is_red_first(
    api: httpx.Client,
    mock: httpx.Client,
    redis_client: Redis,
    viewer_headers: dict[str, str],
    point_ids: list[str],
) -> None:
    content = _content("A1")
    outbox_before = redis_client.llen("fake_outbox")
    started = time.monotonic()
    _trigger(mock, point_ids[0], level=1, content=content)
    alarm = _wait_alarm(content, timeout=10)

    rows = eventually(
        lambda: (
            values
            if len(
                values := _notification_rows(alarm["guid"])
            )
            >= 4
            and all(item["status"] == "sent" for item in values)
            else None
        ),
        timeout=10,
        description="A1 fake channel delivery",
    )
    assert time.monotonic() - started <= 10
    assert {item["channel"] for item in rows} == {
        "voice",
        "sms",
        "wecom",
        "email",
    }

    outbox_added = redis_client.llen("fake_outbox") - outbox_before
    assert outbox_added >= 4
    outbox = [
        json.loads(item)
        for item in redis_client.lrange(
            "fake_outbox",
            0,
            outbox_added - 1,
        )
    ]
    assert {"sms", "wecom", "email"} <= {
        item["channel"] for item in outbox
    }
    assert all(
        "http://" not in item["text"] and "https://" not in item["text"]
        for item in outbox
    )

    response = api.get(
        "/api/v1/alarms/active",
        headers=viewer_headers,
        params={"q": content, "sort": "level", "order": "asc"},
    )
    assert response.status_code == 200
    assert response.json()["items"][0]["level"] == 1
    assert response.json()["items"][0]["guid"] == alarm["guid"]


@pytest.mark.a2
def test_a2_flap_keeps_ten_guids_but_notifies_only_the_parent(
    mock: httpx.Client,
    point_ids: list[str],
) -> None:
    point_id = point_ids[1]
    started = datetime.now(UTC) - timedelta(seconds=1)
    response = mock.post(
        "/mock/flap",
        json={
            "point_id": point_id,
            "times_per_min": 600,
            "duration_s": 1,
        },
    )
    assert response.status_code == 200

    rows = eventually(
        lambda: (
            values
            if len(
                values := db_fetch(
                    """
                    SELECT guid, dedup_count, dedup_parent_guid
                    FROM alarms
                    WHERE resource_id = $1
                      AND occurred
                      AND created_at >= $2
                    ORDER BY created_at, guid
                    """,
                    point_id,
                    started,
                )
            )
            >= 10
            else None
        ),
        timeout=20,
        description="A2 ten flap occurrences",
    )
    rows = rows[:10]
    parents = [row for row in rows if row["dedup_parent_guid"] is None]
    children = [row for row in rows if row["dedup_parent_guid"] is not None]
    assert len(parents) == 1
    assert parents[0]["dedup_count"] == 10
    assert len(children) == 9
    assert {row["dedup_parent_guid"] for row in children} == {
        parents[0]["guid"]
    }
    notified = db_fetch(
        """
        SELECT count(DISTINCT alarm_guid)::int AS alarm_count
        FROM notifications
        WHERE alarm_guid = ANY($1::text[]) AND kind = 'alarm'
        """,
        [row["guid"] for row in rows],
    )[0]
    assert notified["alarm_count"] == 1


@pytest.mark.a3
def test_a3_storm_keeps_details_and_routes_a_summary(
    api: httpx.Client,
    mock: httpx.Client,
    admin_headers: dict[str, str],
) -> None:
    response = api.put(
        "/api/v1/settings",
        headers=admin_headers,
        json={
            "storm": {
                "global_per_min": 50,
                "device_per_min": 10,
                "summary_interval_min": 0.2,
            }
        },
    )
    assert response.status_code == 200
    started = datetime.now(UTC) - timedelta(seconds=1)
    try:
        # worker 的降噪设置为 30s TTL 缓存(DEC-075),设置变更跨进程最终收敛;
        # 首轮风暴可能仍按旧阈值处理,因此每个轮询周期补一轮风暴,
        # 缓存收敛后的新一轮即产生 storm_merged 明细。
        def storm_and_check() -> dict[str, Any] | None:
            burst = mock.post(
                "/mock/storm",
                json={"per_min": 3_600, "duration_s": 1},
            )
            assert burst.status_code == 200
            row = db_fetch(
                """
                SELECT count(*)::int AS total,
                       count(*) FILTER (
                         WHERE storm_merged
                       )::int AS merged
                FROM alarms
                WHERE occurred AND created_at >= $1
                """,
                started,
            )[0]
            if row["total"] >= 60 and row["merged"] > 0:
                return row
            return None

        facts = eventually(
            storm_and_check,
            timeout=90,
            interval=10,
            description="A3 complete storm details",
        )
        assert facts["total"] >= 60

        closure = eventually(
            lambda: (
                row
                if (
                    row := db_fetch(
                        """
                        WITH detail AS (
                          SELECT count(*)::int AS merged,
                                 count(storm_summary_id)::int AS linked
                          FROM alarms
                          WHERE occurred
                            AND created_at >= $1
                            AND storm_merged
                        ),
                        summary_total AS (
                          SELECT coalesce(sum(summary.alarm_count), 0)::int
                                   AS summarized,
                                 count(*) FILTER (
                                   WHERE summary.routed_at IS NULL
                                 )::int AS pending
                          FROM storm_summary_outbox AS summary
                          WHERE summary.id IN (
                            SELECT DISTINCT storm_summary_id
                            FROM alarms
                            WHERE occurred
                              AND created_at >= $1
                              AND storm_merged
                              AND storm_summary_id IS NOT NULL
                          )
                        )
                        SELECT detail.merged,
                               detail.linked,
                               summary_total.summarized,
                               summary_total.pending
                        FROM detail
                        CROSS JOIN summary_total
                        """,
                        started,
                    )[0]
                )["merged"]
                > 0
                and row["linked"] == row["merged"]
                and row["summarized"] == row["linked"]
                and row["pending"] == 0
                else None
            ),
            timeout=30,
            description="A3 storm summary closure",
        )
        assert closure["summarized"] == closure["merged"]
        notifications = db_fetch(
            """
            SELECT count(*)::int AS count
            FROM notifications
            WHERE kind = 'storm_summary'
              AND created_at >= $1
            """,
            started,
        )[0]
        assert notifications["count"] >= 1
        raw = db_fetch(
            """
            SELECT count(*)::int AS count
            FROM alarm_msg_log
            WHERE msg_type = 0 AND received_at >= $1
            """,
            started,
        )[0]
        assert raw["count"] >= 60
    finally:
        restore = api.put(
            "/api/v1/settings",
            headers=admin_headers,
            json={
                "storm": {
                    "global_per_min": 100_000,
                    "device_per_min": 100_000,
                    "summary_interval_min": 0.2,
                }
            },
        )
        assert restore.status_code == 200


@pytest.mark.a4
def test_a4_silenced_alarm_is_visible_but_has_zero_notifications(
    api: httpx.Client,
    mock: httpx.Client,
    admin_headers: dict[str, str],
    viewer_headers: dict[str, str],
    point_ids: list[str],
) -> None:
    point_id = point_ids[2]
    now = datetime.now(UTC)
    created = api.post(
        "/api/v1/silences",
        headers=admin_headers,
        json={
            "scope_type": "point",
            "scope_id": point_id,
            "include_children": False,
            "window_type": "once",
            "once_start": (now - timedelta(minutes=1)).isoformat(),
            "once_end": (now + timedelta(minutes=5)).isoformat(),
            "daily_start": None,
            "daily_end": None,
            "weekdays": None,
            "levels": [1],
            "reason": "A4 自动验收静默",
            "enabled": True,
        },
    )
    assert created.status_code == 201
    rule_id = created.json()["id"]
    try:
        content = _content("A4")
        _trigger(mock, point_id, level=1, content=content)
        alarm = _wait_alarm(content)
        assert alarm["silenced"] is True
        time.sleep(1)
        assert _notification_rows(alarm["guid"]) == []
        visible = api.get(
            "/api/v1/alarms/active",
            headers=viewer_headers,
            params={"q": content},
        )
        assert visible.status_code == 200
        assert visible.json()["items"][0]["silenced"] is True
    finally:
        deleted = api.delete(
            f"/api/v1/silences/{rule_id}",
            headers=admin_headers,
        )
        assert deleted.status_code == 200


@pytest.mark.a5
def test_a5_disconnect_self_alarms_recovers_and_backfills(
    api: httpx.Client,
    mock: httpx.Client,
    viewer_headers: dict[str, str],
) -> None:
    started = datetime.now(UTC) - timedelta(seconds=1)
    response = mock.post(
        "/mock/disconnect",
        json={"duration_s": 35},
    )
    assert response.status_code == 200

    session_alarm = eventually(
        lambda: (
            rows[0]
            if (
                rows := db_fetch(
                    """
                    SELECT guid, event_time, recovered
                    FROM alarms
                    WHERE resource_id = 'platform:ems_session'
                      AND occurred
                      AND event_time >= $1
                    ORDER BY event_time DESC
                    LIMIT 1
                    """,
                    started,
                )
            )
            else None
        ),
        timeout=60,
        interval=1,
        description="A5 EMS session self-monitor alarm",
    )
    assert (
        session_alarm["event_time"] - started
    ).total_seconds() <= 60

    recovered = eventually(
        lambda: (
            rows[0]
            if (
                rows := db_fetch(
                    """
                    SELECT recovered, recover_source
                    FROM alarms
                    WHERE guid = $1
                    """,
                    session_alarm["guid"],
                )
            )
            and rows[0]["recovered"]
            else None
        ),
        timeout=90,
        interval=1,
        description="A5 session recovery",
    )
    assert recovered["recover_source"] == "platform"

    health = eventually(
        lambda: (
            body
            if (
                response := api.get(
                    "/api/v1/system/health",
                    headers=viewer_headers,
                )
            ).status_code
            == 200
            and (body := response.json())["ems_session"]["online"]
            and body["data_push"]["stalled"] is False
            else None
        ),
        timeout=90,
        interval=1,
        description="A5 healthy relogin and resumed push",
    )
    assert health["ems_session"]["heartbeat_streak"] >= 1

    jobs = eventually(
        lambda: (
            rows
            if (
                rows := db_fetch(
                    """
                    SELECT kind, status
                    FROM backfill_jobs
                    WHERE trigger = 'reconnect'
                      AND created_at >= $1
                    ORDER BY id
                    """,
                    started,
                )
            )
            and all(row["status"] == "success" for row in rows)
            and {"alarm", "data"} <= {row["kind"] for row in rows}
            else None
        ),
        timeout=150,
        interval=1,
        description="A5 reconnect alarm and data backfill",
    )
    assert all(row["status"] == "success" for row in jobs)


@pytest.mark.a6
@pytest.mark.external
def test_a6_compose_restart_recovers_without_manual_intervention(
    api: httpx.Client,
    mock: httpx.Client,
    viewer_headers: dict[str, str],
) -> None:
    assert os.getenv("E2E_A6_RESTARTED") == "1"
    health = eventually(
        lambda: (
            body
            if (
                response := api.get(
                    "/api/v1/system/health",
                    headers=viewer_headers,
                )
            ).status_code
            == 200
            and (body := response.json())["ems_session"]["online"]
            and body["data_push"]["last_at"] is not None
            and body["queue"]["backlog"] == 0
            else None
        ),
        timeout=180,
        interval=1,
        description="A6 automatic login subscription and push",
    )
    assert health["ems_session"]["heartbeat_streak"] >= 1
    assert mock.get("/mock/state").json()["disconnect_remaining_s"] == 0


@pytest.mark.a7
def test_a7_viewer_cannot_ack_or_change_configuration(
    api: httpx.Client,
    viewer_headers: dict[str, str],
) -> None:
    ack = api.post(
        "/api/v1/alarms/ack",
        headers=viewer_headers,
        json={"guids": ["viewer-must-not-change"], "note": "forbidden"},
    )
    settings = api.put(
        "/api/v1/settings",
        headers=viewer_headers,
        json={"debounce": {"window_min": 1}},
    )
    matrix = api.put(
        "/api/v1/notify/matrix",
        headers=viewer_headers,
        json=[],
    )
    assert [ack.status_code, settings.status_code, matrix.status_code] == [
        403,
        403,
        403,
    ]


@pytest.mark.a8
def test_a8_ninety_day_point_export_equals_curve_query(
    api: httpx.Client,
    viewer_headers: dict[str, str],
    point_ids: list[str],
) -> None:
    point_id = point_ids[3]
    end = datetime.now(UTC).replace(microsecond=0)
    start = end - timedelta(days=90) + timedelta(minutes=1)
    params = {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "granularity": "auto",
    }
    series = api.get(
        f"/api/v1/points/{point_id}/values",
        headers=viewer_headers,
        params=params,
    )
    assert series.status_code == 200
    curve = series.json()
    assert curve["granularity"] == "5m"
    assert curve["points"]

    created = api.post(
        "/api/v1/exports",
        headers=viewer_headers,
        json={
            "kind": "point_data",
            "params": {
                "point_ids": [point_id],
                **params,
            },
        },
    )
    assert created.status_code == 202
    job_id = created.json()["id"]
    job = eventually(
        lambda: next(
            (
                item
                for item in api.get(
                    "/api/v1/exports",
                    headers=viewer_headers,
                ).json()
                if item["id"] == job_id and item["status"] == "success"
            ),
            None,
        ),
        timeout=60,
        interval=0.5,
        description="A8 Excel export",
    )
    assert job["row_count"] == len(curve["points"])
    downloaded = api.get(
        f"/api/v1/exports/{job_id}/download",
        headers=viewer_headers,
    )
    assert downloaded.status_code == 200
    workbook = openpyxl.load_workbook(
        io.BytesIO(downloaded.content),
        read_only=True,
        data_only=True,
    )
    try:
        sheet = workbook["测点数据"]
        rows = list(sheet.iter_rows(min_row=2, values_only=True))
    finally:
        workbook.close()
    assert len(rows) == len(curve["points"])
    assert {row[0] for row in rows} == {point_id}
    assert [float(row[4]) for row in rows] == pytest.approx(
        [point["v"] for point in curve["points"]]
    )


class _WebhookReceiver(BaseHTTPRequestHandler):
    requests: list[dict[str, Any]] = []
    succeed = False

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length", "0"))
        body = self.rfile.read(length)
        self.__class__.requests.append(
            {
                "body": body,
                "timestamp": self.headers.get("X-DCM-Timestamp"),
                "delivery_id": self.headers.get("X-DCM-Delivery-ID"),
                "signature": self.headers.get("X-DCM-Signature"),
                "received_at": time.monotonic(),
            }
        )
        self.send_response(204 if self.__class__.succeed else 503)
        self.end_headers()

    def log_message(self, _format: str, *_args: object) -> None:
        return


@pytest.mark.a10
def test_a10_webhook_hmac_retry_and_delivery_history(
    api: httpx.Client,
    mock: httpx.Client,
    admin_headers: dict[str, str],
    point_ids: list[str],
) -> None:
    secret = "e2e-webhook-secret-0123456789"
    _WebhookReceiver.requests = []
    _WebhookReceiver.succeed = False
    server = ThreadingHTTPServer(("0.0.0.0", 0), _WebhookReceiver)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    settings = api.get(
        "/api/v1/settings",
        headers=admin_headers,
    ).json()
    ports = sorted(set([*settings["webhook"]["allowed_ports"], port]))
    cidrs = sorted(
        set(
            [
                *settings["webhook"]["allowed_cidrs"],
                "0.0.0.0/8",
                "127.0.0.0/8",
            ]
        )
    )
    changed = api.put(
        "/api/v1/settings",
        headers=admin_headers,
        json={
            "webhook": {
                "allowed_cidrs": cidrs,
                "allowed_ports": ports,
            }
        },
    )
    assert changed.status_code == 200
    endpoint_id: int | None = None
    try:
        created = api.post(
            "/api/v1/webhooks",
            headers=admin_headers,
            json={
                "name": _content("A10"),
                "url": f"http://host.docker.internal:{port}/events",
                "secret": secret,
                "enabled": True,
                "level_filter": [1],
                "event_filter": ["occur"],
            },
        )
        assert created.status_code == 201, created.text
        endpoint_id = created.json()["id"]
        content = _content("A10-alarm")
        _trigger(mock, point_ids[4], level=1, content=content)
        alarm = _wait_alarm(content)

        retrying = eventually(
            lambda: (
                rows[0]
                if (
                    rows := db_fetch(
                        """
                        SELECT id, status, attempt, next_attempt_at,
                               updated_at
                        FROM webhook_deliveries
                        WHERE endpoint_id = $1 AND alarm_guid = $2
                        """,
                        endpoint_id,
                        alarm["guid"],
                    )
                )
                and rows[0]["attempt"] == 1
                and rows[0]["status"] == "retrying"
                else None
            ),
            timeout=15,
            description="A10 initial failed delivery",
        )
        retry_delay = (
            retrying["next_attempt_at"] - retrying["updated_at"]
        ).total_seconds()
        assert 59 <= retry_delay <= 61

        _WebhookReceiver.succeed = True
        db_execute(
            """
            UPDATE webhook_deliveries
            SET next_attempt_at = now()
            WHERE id = $1
            """,
            retrying["id"],
        )
        sent = eventually(
            lambda: (
                rows[0]
                if (
                    rows := db_fetch(
                        """
                        SELECT status, attempt, http_code
                        FROM webhook_deliveries
                        WHERE id = $1
                        """,
                        retrying["id"],
                    )
                )
                and rows[0]["status"] == "sent"
                else None
            ),
            timeout=15,
            description="A10 recovered webhook delivery",
        )
        assert sent == {"status": "sent", "attempt": 2, "http_code": 204}
        assert len(_WebhookReceiver.requests) >= 2
        bodies = {
            request["body"] for request in _WebhookReceiver.requests
        }
        assert len(bodies) == 1
        # DEC-067: 重试复用同一 delivery_id,签名覆盖 timestamp.delivery_id.body
        delivery_ids = {
            request["delivery_id"] for request in _WebhookReceiver.requests
        }
        assert len(delivery_ids) == 1
        for request in _WebhookReceiver.requests:
            timestamp = request["timestamp"]
            assert timestamp is not None
            assert request["delivery_id"] is not None
            expected_hmac = hmac.new(
                secret.encode(),
                timestamp.encode()
                + b"."
                + request["delivery_id"].encode()
                + b"."
                + request["body"],
                hashlib.sha256,
            ).hexdigest()
            assert hmac.compare_digest(
                expected_hmac,
                request["signature"],
            )

        history = api.get(
            f"/api/v1/webhooks/{endpoint_id}/deliveries",
            headers=admin_headers,
        )
        assert history.status_code == 200
        assert history.json()["items"][0]["attempt"] == 2
        assert history.json()["items"][0]["status"] == "sent"
    finally:
        if endpoint_id is not None:
            deleted = api.delete(
                f"/api/v1/webhooks/{endpoint_id}",
                headers=admin_headers,
            )
            assert deleted.status_code == 200
        restored = api.put(
            "/api/v1/settings",
            headers=admin_headers,
            json={"webhook": settings["webhook"]},
        )
        assert restored.status_code == 200
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.mark.a11
def test_a11_unacked_alarm_repeats_then_ack_stops_reminders(
    api: httpx.Client,
    mock: httpx.Client,
    admin_headers: dict[str, str],
    point_ids: list[str],
) -> None:
    content = _content("A11")
    _trigger(mock, point_ids[5], level=1, content=content)
    alarm = _wait_alarm(content)
    reminders = eventually(
        lambda: (
            rows
            if (
                rows := _notification_rows(alarm["guid"], "remind")
            )
            and all(row["status"] == "sent" for row in rows)
            else None
        ),
        timeout=25,
        interval=0.5,
        description="A11 first accelerated reminder",
    )
    before = len(reminders)
    ack = api.post(
        "/api/v1/alarms/ack",
        headers=admin_headers,
        json={"guids": [alarm["guid"]], "note": "A11 自动验收确认"},
    )
    assert ack.status_code == 200
    assert ack.json()["count"] == 1
    time.sleep(13)
    assert len(_notification_rows(alarm["guid"], "remind")) == before


@pytest.mark.a12
def test_a12_quick_silence_expires_then_notifications_resume(
    api: httpx.Client,
    mock: httpx.Client,
    admin_headers: dict[str, str],
    point_ids: list[str],
) -> None:
    point_id = point_ids[6]
    quick = api.post(
        "/api/v1/silences/quick",
        headers=admin_headers,
        json={
            "point_id": point_id,
            "duration_min": 120,
            "reason": "A12 自动验收快速静默",
        },
    )
    assert quick.status_code == 201
    rule_id = quick.json()["rule"]["id"]
    first_content = _content("A12-silenced")
    _trigger(mock, point_id, level=1, content=first_content)
    first = _wait_alarm(first_content)
    assert first["silenced"] is True
    time.sleep(1)
    assert _notification_rows(first["guid"]) == []

    db_execute(
        """
        UPDATE silence_rules
        SET once_end = now() - interval '1 second',
            enabled = false,
            updated_at = now()
        WHERE id = $1
        """,
        rule_id,
    )
    time.sleep(13)
    second_content = _content("A12-resumed")
    _trigger(mock, point_id, level=1, content=second_content)
    second = _wait_alarm(second_content)
    assert second["silenced"] is False
    rows = eventually(
        lambda: (
            values
            if len(
                values := _notification_rows(second["guid"])
            )
            >= 4
            and all(item["status"] == "sent" for item in values)
            else None
        ),
        timeout=10,
        description="A12 notifications after expiry",
    )
    assert {row["channel"] for row in rows} == {
        "voice",
        "sms",
        "wecom",
        "email",
    }
