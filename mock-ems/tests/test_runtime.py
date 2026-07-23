from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx

from mock_ems.protocol import PROTOCOL_VERSION


ROOT = Path(__file__).resolve().parents[1]


def _available_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def test_module_entrypoint_serves_real_tcp_and_token_header() -> None:
    port = _available_port()
    environment = os.environ.copy()
    environment.update(
        {
            "MOCK_PORT": str(port),
            "MOCK_EMS_USERNAME": "admin",
            "MOCK_EMS_PASSWORD": "mockpass",
            "PYTHONPATH": str(ROOT),
        }
    )
    process = subprocess.Popen(
        [sys.executable, "-m", "mock_ems"],
        cwd=ROOT,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    client = httpx.Client(trust_env=False)
    token = ""
    output = ""
    startup_error = ""
    try:
        base_url = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 5
        while True:
            try:
                health = client.get(f"{base_url}/healthz", timeout=0.2)
                if health.status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            if process.poll() is not None:
                startup_error = "mock EMS exited before becoming healthy"
                break
            if time.monotonic() >= deadline:
                startup_error = "mock EMS did not start within 5 seconds"
                break
            time.sleep(0.05)

        if not startup_error:
            login = client.post(
                f"{base_url}/north/login",
                json={
                    "version": PROTOCOL_VERSION,
                    "data": {
                        "ip": "collector",
                        "port": "8800",
                        "username": "admin",
                        "password": "mockpass",
                    },
                },
                timeout=1,
            )
            assert login.status_code == 200
            assert login.json()["error_code"] == 0
            token = login.json()["data"]["token"]

            heart = client.post(
                f"{base_url}/north/heart",
                json={"version": PROTOCOL_VERSION, "data": {}},
                headers={"token": token},
                timeout=1,
            )
            assert heart.json() == {
                "error_code": 0,
                "error_msg": "ok",
                "data": {},
            }
    finally:
        client.close()
        if process.poll() is None:
            process.terminate()
        try:
            output = process.communicate(timeout=3)[0]
        except subprocess.TimeoutExpired:
            process.kill()
            output = process.communicate(timeout=3)[0]

    assert not startup_error, f"{startup_error}\n{output}"
    assert process.returncode is not None
    assert "mockpass" not in output
    assert not token or token not in output
