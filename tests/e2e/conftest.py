from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Callable
from typing import Any

import asyncpg
import httpx
import pytest
from redis import Redis


API_URL = os.getenv("E2E_API_URL", "http://127.0.0.1:38000")
MOCK_URL = os.getenv("E2E_MOCK_URL", "http://127.0.0.1:39000")
DB_DSN = os.getenv(
    "E2E_DB_DSN",
    "postgresql://dcm:dcm_dev@127.0.0.1:35432/dcm",
)
REDIS_URL = os.getenv(
    "E2E_REDIS_URL",
    "redis://127.0.0.1:36379/0",
)


def pytest_configure(config: pytest.Config) -> None:
    for scenario in (1, 2, 3, 4, 5, 6, 7, 8, 10, 11, 12):
        config.addinivalue_line(
            "markers",
            f"a{scenario}: PRD acceptance scenario A{scenario}",
        )
    config.addinivalue_line(
        "markers",
        "external: orchestration performed by tests/e2e/run.sh",
    )


def eventually(
    operation: Callable[[], Any],
    *,
    timeout: float = 30,
    interval: float = 0.25,
    description: str,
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
    message = f"timed out waiting for {description}"
    if last_error is not None:
        raise AssertionError(message) from last_error
    raise AssertionError(message)


async def _fetch(
    query: str,
    *args: object,
) -> list[dict[str, Any]]:
    connection = await asyncpg.connect(DB_DSN)
    try:
        rows = await connection.fetch(query, *args)
        return [dict(row) for row in rows]
    finally:
        await connection.close()


async def _execute(query: str, *args: object) -> str:
    connection = await asyncpg.connect(DB_DSN)
    try:
        return await connection.execute(query, *args)
    finally:
        await connection.close()


def db_fetch(query: str, *args: object) -> list[dict[str, Any]]:
    return asyncio.run(_fetch(query, *args))


def db_execute(query: str, *args: object) -> str:
    return asyncio.run(_execute(query, *args))


@pytest.fixture(scope="session")
def api() -> httpx.Client:
    with httpx.Client(
        base_url=API_URL,
        timeout=10,
        trust_env=False,
    ) as client:
        yield client


@pytest.fixture(scope="session")
def mock() -> httpx.Client:
    import os

    control_token = os.environ.get(
        "MOCK_CONTROL_TOKEN",
        "dev-mock-control-token",
    )
    with httpx.Client(
        base_url=MOCK_URL,
        timeout=10,
        trust_env=False,
        headers={"X-Mock-Token": control_token},
    ) as client:
        yield client


@pytest.fixture(scope="session")
def redis_client() -> Redis:
    client = Redis.from_url(REDIS_URL, decode_responses=True)
    yield client
    client.close()


def _login(client: httpx.Client, username: str) -> dict[str, str]:
    response = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": "devpass"},
    )
    assert response.status_code == 200
    token = response.json()["token"]
    assert isinstance(token, str) and token
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(scope="session")
def admin_headers(api: httpx.Client) -> dict[str, str]:
    return _login(api, "tong")


@pytest.fixture(scope="session")
def viewer_headers(api: httpx.Client) -> dict[str, str]:
    return _login(api, "viewer1")


@pytest.fixture(scope="session", autouse=True)
def environment_ready(
    api: httpx.Client,
    mock: httpx.Client,
    admin_headers: dict[str, str],
) -> None:
    eventually(
        lambda: api.get("/healthz").json().get("status") == "ok",
        timeout=120,
        description="API health",
    )
    eventually(
        lambda: mock.get("/mock/state").status_code == 200,
        timeout=60,
        description="Mock control plane",
    )

    def ready() -> bool:
        response = api.get(
            "/api/v1/system/health",
            headers=admin_headers,
        )
        if response.status_code != 200:
            return False
        health = response.json()
        return (
            health["ems_session"]["online"] is True
            and health["data_push"]["last_at"] is not None
            and health["queue"]["backlog"] == 0
        )

    eventually(
        ready,
        timeout=180,
        interval=1,
        description="collector session and first data push",
    )


@pytest.fixture(scope="session", autouse=True)
def accelerated_settings(
    api: httpx.Client,
    admin_headers: dict[str, str],
    environment_ready: None,
) -> None:
    original_response = api.get(
        "/api/v1/settings",
        headers=admin_headers,
    )
    assert original_response.status_code == 200
    original = original_response.json()
    response = api.put(
        "/api/v1/settings",
        headers=admin_headers,
        json={
            "debounce": {"window_min": 0.2},
            "storm": {
                "global_per_min": 100_000,
                "device_per_min": 100_000,
                "summary_interval_min": 0.2,
            },
            "remind": {"interval_min": 0.2},
        },
    )
    assert response.status_code == 200
    yield
    restore = api.put(
        "/api/v1/settings",
        headers=admin_headers,
        json={
            "debounce": original["debounce"],
            "storm": original["storm"],
            "remind": original["remind"],
        },
    )
    assert restore.status_code == 200


@pytest.fixture(scope="session", autouse=True)
def notification_receiver(
    api: httpx.Client,
    admin_headers: dict[str, str],
    accelerated_settings: None,
) -> None:
    groups = api.get(
        "/api/v1/notify/groups",
        headers=admin_headers,
    )
    assert groups.status_code == 200
    group = next(item for item in groups.json() if item["id"] == 1)
    response = api.put(
        "/api/v1/notify/groups/1",
        headers=admin_headers,
        json={
            "name": group["name"],
            "members": [
                {
                    "name": "E2E值守员",
                    "phone": "13800138000",
                    "email": "e2e@example.com",
                    "wecom": "e2e_operator",
                    "enabled": True,
                }
            ],
        },
    )
    assert response.status_code == 200


@pytest.fixture(scope="session")
def point_ids(
    api: httpx.Client,
    viewer_headers: dict[str, str],
    notification_receiver: None,
) -> list[str]:
    devices = api.get(
        "/api/v1/devices?page=1&page_size=20",
        headers=viewer_headers,
    )
    assert devices.status_code == 200
    plain: list[str] = []
    ruled: list[str] = []
    for device in devices.json()["items"]:
        points = api.get(
            f"/api/v1/devices/{device['resource_id']}/points",
            headers=viewer_headers,
        )
        assert points.status_code == 200
        for item in points.json():
            target = ruled if item["event_rules"] else plain
            target.append(item["resource_id"])
        if len(plain) >= 12:
            break
    result = [*plain, *ruled]
    assert len(result) >= 12
    return result


@pytest.fixture(autouse=True)
def reset_mock(mock: httpx.Client, environment_ready: None) -> None:
    response = mock.post("/mock/reset", json={})
    assert response.status_code == 200
    yield
    response = mock.post("/mock/reset", json={})
    assert response.status_code == 200
