from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import asyncpg
import httpx
from redis import Redis


class _Receiver(BaseHTTPRequestHandler):
    received_at: list[float] = []

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length", "0"))
        self.rfile.read(length)
        self.__class__.received_at.append(time.monotonic())
        self.send_response(204)
        self.end_headers()

    def log_message(self, _format: str, *_args: object) -> None:
        return


def _p95(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, math.ceil(len(ordered) * 0.95) - 1)
    return round(ordered[index], 4)


async def _fetch(
    dsn: str,
    query: str,
    *args: object,
) -> list[dict[str, Any]]:
    connection = await asyncpg.connect(dsn)
    try:
        return [
            dict(row)
            for row in await connection.fetch(query, *args)
        ]
    finally:
        await connection.close()


def _db(
    dsn: str,
    query: str,
    *args: object,
) -> list[dict[str, Any]]:
    return asyncio.run(_fetch(dsn, query, *args))


def _wait(
    operation: Any,
    *,
    timeout: float,
    description: str,
    interval: float = 0.5,
) -> Any:
    deadline = time.monotonic() + timeout
    last_error: BaseException | None = None
    while time.monotonic() < deadline:
        try:
            result = operation()
            if result:
                return result
        except (
            AssertionError,
            asyncpg.PostgresError,
            httpx.HTTPError,
            OSError,
        ) as exc:
            last_error = exc
        time.sleep(interval)
    raise RuntimeError(f"timed out waiting for {description}") from last_error


def _login(client: httpx.Client, username: str) -> dict[str, str]:
    response = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": "devpass"},
    )
    response.raise_for_status()
    return {
        "Authorization": f"Bearer {response.json()['token']}"
    }


def _latency_request(
    client: httpx.Client,
    path: str,
    *,
    headers: dict[str, str],
    params: dict[str, str] | None = None,
) -> float:
    started = time.perf_counter()
    response = client.get(path, headers=headers, params=params)
    elapsed = time.perf_counter() - started
    response.raise_for_status()
    return elapsed


def collect(args: argparse.Namespace) -> dict[str, Any]:
    api = httpx.Client(
        base_url=args.api,
        timeout=15,
        trust_env=False,
    )
    mock = httpx.Client(
        base_url=args.mock,
        timeout=15,
        trust_env=False,
        # dev compose 默认给 /mock/* 启用 MOCK_CONTROL_TOKEN（issue #41），
        # 与 tests/e2e/run.sh 同一约定默认值。
        headers={
            "X-Mock-Token": os.environ.get(
                "MOCK_CONTROL_TOKEN", "dev-mock-control-token"
            )
        },
    )
    collector = httpx.Client(
        base_url=args.collector,
        timeout=5,
        trust_env=False,
    )
    redis = Redis.from_url(args.redis, decode_responses=True)
    receiver = ThreadingHTTPServer(("0.0.0.0", 0), _Receiver)
    receiver_thread = threading.Thread(
        target=receiver.serve_forever,
        daemon=True,
    )
    receiver_thread.start()
    endpoint_id: int | None = None
    settings: dict[str, Any] | None = None
    try:
        admin = _login(api, "tong")
        viewer = _login(api, "viewer1")

        def healthy() -> dict[str, Any] | None:
            response = api.get(
                "/api/v1/system/health",
                headers=viewer,
            )
            if response.status_code != 200:
                return None
            body = response.json()
            if (
                body["ems_session"]["online"]
                and body["data_push"]["last_at"] is not None
            ):
                return body
            return None

        _wait(
            healthy,
            timeout=300,
            description="capacity environment steady state",
            interval=1,
        )
        counts = _db(
            args.db,
            """
            SELECT
              (SELECT count(*)::int FROM devices WHERE NOT is_deleted)
                AS devices,
              (SELECT count(*)::int FROM points WHERE NOT is_deleted)
                AS points
            """,
        )[0]
        if counts != {"devices": 500, "points": 10_000}:
            raise RuntimeError(f"capacity mismatch: {counts}")

        point_rows = _db(
            args.db,
            """
            SELECT resource_id
            FROM points
            WHERE NOT is_deleted
            ORDER BY resource_id
            LIMIT 40
            """,
        )
        point_ids = [row["resource_id"] for row in point_rows]
        if len(point_ids) < 30:
            raise RuntimeError("insufficient capacity point sample")

        groups = api.get(
            "/api/v1/notify/groups",
            headers=admin,
        )
        groups.raise_for_status()
        group = next(item for item in groups.json() if item["id"] == 1)
        configured = api.put(
            "/api/v1/notify/groups/1",
            headers=admin,
            json={
                "name": group["name"],
                "members": [
                    {
                        "name": "容量验收",
                        "phone": "13800138000",
                        "email": "capacity@example.com",
                        "wecom": "capacity_operator",
                        "enabled": True,
                    }
                ],
            },
        )
        configured.raise_for_status()

        settings_response = api.get(
            "/api/v1/settings",
            headers=admin,
        )
        settings_response.raise_for_status()
        settings = settings_response.json()
        trusted = api.put(
            "/api/v1/settings",
            headers=admin,
            json={
                # 覆盖 Docker 网段且满足 min_prefixlen≥9(issue #12),
                # 使宿主机探针推送的 X-Forwarded-For 被信任。
                "ems": {
                    "trusted_proxies": [
                        "172.16.0.0/12",
                        "192.168.0.0/16",
                    ]
                },
                "webhook": {
                    "allowed_cidrs": sorted(
                        set(
                            [
                                *settings["webhook"]["allowed_cidrs"],
                                "0.0.0.0/8",
                                "127.0.0.0/8",
                            ]
                        )
                    ),
                    "allowed_ports": sorted(
                        set(
                            [
                                *settings["webhook"]["allowed_ports"],
                                receiver.server_address[1],
                            ]
                        )
                    )
                },
            },
        )
        trusted.raise_for_status()

        sample_started_at = datetime.now(UTC)
        before_rows = _db(
            args.db,
            "SELECT count(*)::bigint AS count FROM point_values",
        )[0]["count"]
        queue_samples: list[int] = []
        sample_deadline = time.monotonic() + args.duration
        while time.monotonic() < sample_deadline:
            health = healthy()
            if health is not None:
                queue_samples.append(int(health["queue"]["backlog"]))
            time.sleep(min(2, max(0.1, sample_deadline - time.monotonic())))
        after_rows = _db(
            args.db,
            "SELECT count(*)::bigint AS count FROM point_values",
        )[0]["count"]
        write_rate = (after_rows - before_rows) / args.duration

        end = datetime.now(UTC).replace(microsecond=0)
        start = end - timedelta(hours=1)
        query_params = {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "granularity": "raw",
        }
        curve_latencies = [
            _latency_request(
                api,
                f"/api/v1/points/{point_ids[index]}/values",
                headers=viewer,
                params=query_params,
            )
            for index in range(10)
        ]
        active_latencies = [
            _latency_request(
                api,
                "/api/v1/alarms/active",
                headers=viewer,
                params={"page": "1", "page_size": "20"},
            )
            for _ in range(10)
        ]

        realtime_lags: list[float] = []
        now_epoch = time.time()
        for raw in list(
            redis.hgetall("dcm:realtime:points").values()
        )[:1_000]:
            try:
                saved = float(json.loads(raw)["save_time"])
            except (KeyError, TypeError, ValueError, json.JSONDecodeError):
                continue
            realtime_lags.append(max(0.0, now_epoch - saved))

        alarm_prefix = f"PERF-ALARM-{uuid.uuid4().hex[:10]}"
        alarm_started_at = datetime.now(UTC)
        for index in range(10):
            response = mock.post(
                "/mock/trigger_alarm",
                json={
                    "point_id": point_ids[index],
                    "level": 1,
                    "content": f"{alarm_prefix}-{index}",
                },
            )
            response.raise_for_status()

        alarm_rows = _wait(
            lambda: (
                rows
                if len(
                    rows := _db(
                        args.db,
                        """
                        SELECT
                          min(log.received_at) AS received_at,
                          min(n.sent_at) AS sent_at
                        FROM alarms AS a
                        JOIN alarm_msg_log AS log
                          ON log.guid = a.guid
                         AND log.msg_type = 0
                        JOIN notifications AS n
                          ON n.alarm_guid = a.guid
                         AND n.kind = 'alarm'
                         AND n.status = 'sent'
                        WHERE a.content LIKE $1
                          AND a.event_time >= $2
                        GROUP BY a.guid
                        """,
                        f"{alarm_prefix}%",
                        alarm_started_at - timedelta(seconds=1),
                    )
                )
                >= 10
                else None
            ),
            timeout=30,
            description="capacity alarm notification sample",
        )
        alarm_latencies = [
            max(
                0.0,
                (
                    row["sent_at"] - row["received_at"]
                ).total_seconds(),
            )
            for row in alarm_rows
        ]

        endpoint = api.post(
            "/api/v1/webhooks",
            headers=admin,
            json={
                "name": f"capacity-{uuid.uuid4().hex[:10]}",
                "url": (
                    "http://host.docker.internal:"
                    f"{receiver.server_address[1]}/events"
                ),
                "secret": "capacity-webhook-secret-012345",
                "enabled": True,
                "level_filter": [2],
                "event_filter": ["occur"],
            },
        )
        endpoint.raise_for_status()
        endpoint_id = endpoint.json()["id"]
        webhook_prefix = f"PERF-WEBHOOK-{uuid.uuid4().hex[:10]}"
        for index in range(5):
            response = mock.post(
                "/mock/trigger_alarm",
                json={
                    "point_id": point_ids[20 + index],
                    "level": 2,
                    "content": f"{webhook_prefix}-{index}",
                },
            )
            response.raise_for_status()
        deliveries = _wait(
            lambda: (
                rows
                if len(
                    rows := _db(
                        args.db,
                        """
                        SELECT d.created_at, d.updated_at
                        FROM webhook_deliveries AS d
                        JOIN alarms AS a ON a.guid = d.alarm_guid
                        WHERE d.endpoint_id = $1
                          AND d.status = 'sent'
                          AND a.content LIKE $2
                        """,
                        endpoint_id,
                        f"{webhook_prefix}%",
                    )
                )
                >= 5
                else None
            ),
            timeout=30,
            description="capacity webhook sample",
        )
        webhook_latencies = [
            max(
                0.0,
                (row["updated_at"] - row["created_at"]).total_seconds(),
            )
            for row in deliveries
        ]

        allowed_source = settings["ems"]["allowed_sources"][0]
        # 推送认证(#55/#12):活动会话存在时推送必须出示会话 token,
        # 由 Redis 单 Hash `dcm:ems:session` 读取(DEC-066)。
        session_token = redis.hget("dcm:ems:session", "token")
        if not session_token:
            raise RuntimeError("EMS session token is missing")
        ack_latencies: list[float] = []
        for index in range(20):
            payload = {
                "version": settings["ems"]["version"],
                "data": {
                    "period": int(time.time()) + index,
                    "page_no": 1,
                    "page_size": 1,
                    "devices": [],
                },
            }
            started = time.perf_counter()
            response = collector.post(
                "/north/online_data_push",
                headers={
                    "X-Forwarded-For": allowed_source,
                    "token": session_token,
                },
                json=payload,
            )
            ack_latencies.append((time.perf_counter() - started) * 1_000)
            response.raise_for_status()
            if response.json() != {
                "error_code": 0,
                "error_msg": "ok",
                "data": {"status": True},
            }:
                raise RuntimeError(
                    f"invalid collector ACK: {response.json()!r}"
                )

        def drained_health() -> dict[str, Any] | None:
            value = healthy()
            if value is None or value["queue"]["backlog"] != 0:
                return None
            return value

        final_health = _wait(
            drained_health,
            timeout=60,
            description="capacity queue drain",
            interval=1,
        )
        queue_samples.append(int(final_health["queue"]["backlog"]))
        failures = _db(
            args.db,
            """
            SELECT
              (SELECT count(*)::int
               FROM notifications
               WHERE status = 'failed') AS notifications,
              (SELECT count(*)::int
               FROM webhook_deliveries
               WHERE status = 'failed') AS webhooks,
              (SELECT count(*)::int
               FROM backfill_jobs
               WHERE status = 'failed') AS backfills
            """,
        )[0]
        report = {
            "ok": True,
            "window": {
                "started_at": sample_started_at.isoformat(),
                "ended_at": datetime.now(UTC).isoformat(),
                "duration_s": args.duration,
                "samples": len(queue_samples),
            },
            "capacity": counts,
            "write_rows_per_s": round(write_rate, 2),
            "queue": {
                "max_backlog": max(queue_samples, default=0),
                "end_backlog": queue_samples[-1],
            },
            "alarm_p95_s": _p95(alarm_latencies),
            "alarm_latency_window": (
                "alarm_msg_log.received_at_to_notifications.sent_at"
            ),
            "curve_p95_s": _p95(curve_latencies),
            "active_alarm_p95_s": _p95(active_latencies),
            "realtime_p95_s": _p95(realtime_lags),
            "ack_p95_ms": _p95(ack_latencies),
            "webhook_p95_s": _p95(webhook_latencies),
            "failure_count": failures,
        }
        checks = {
            "write throughput below 500 rows/s": write_rate >= 500,
            "queue did not drain": report["queue"]["end_backlog"] == 0,
            "alarm P95 exceeds 10s": (
                report["alarm_p95_s"] is not None
                and report["alarm_p95_s"] <= 10
            ),
            "curve P95 exceeds 3s": (
                report["curve_p95_s"] is not None
                and report["curve_p95_s"] <= 3
            ),
            "active alarm P95 exceeds 1s": (
                report["active_alarm_p95_s"] is not None
                and report["active_alarm_p95_s"] <= 1
            ),
            "realtime P95 exceeds 15s": (
                report["realtime_p95_s"] is not None
                and report["realtime_p95_s"] <= 15
            ),
            "ACK P95 exceeds 200ms": (
                report["ack_p95_ms"] is not None
                and report["ack_p95_ms"] < 200
            ),
            "webhook P95 exceeds 5s": (
                report["webhook_p95_s"] is not None
                and report["webhook_p95_s"] <= 5
            ),
            "failure count is nonzero": not any(failures.values()),
        }
        report["failed_checks"] = [
            message for message, passed in checks.items() if not passed
        ]
        report["ok"] = not report["failed_checks"]
        return report
    finally:
        if endpoint_id is not None:
            try:
                api.delete(
                    f"/api/v1/webhooks/{endpoint_id}",
                    headers=admin,
                )
            except (NameError, httpx.HTTPError):
                pass
        if settings is not None:
            try:
                api.put(
                    "/api/v1/settings",
                    headers=admin,
                    json={
                        "ems": {
                            "trusted_proxies": settings["ems"][
                                "trusted_proxies"
                            ]
                        },
                        "webhook": settings["webhook"],
                    },
                )
            except (NameError, httpx.HTTPError):
                pass
        receiver.shutdown()
        receiver.server_close()
        receiver_thread.join(timeout=5)
        redis.close()
        collector.close()
        mock.close()
        api.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--api", required=True)
    parser.add_argument("--mock", required=True)
    parser.add_argument("--collector", required=True)
    parser.add_argument("--db", required=True)
    parser.add_argument("--redis", required=True)
    parser.add_argument("--duration", type=int, default=30)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.duration < 30:
        parser.error("--duration must be at least 30 seconds")
    report = collect(args)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(
            report,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    print(json.dumps(report, ensure_ascii=False, separators=(",", ":")))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
