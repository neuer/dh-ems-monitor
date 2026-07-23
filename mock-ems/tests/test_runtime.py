from __future__ import annotations

import json
import os
import queue
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx

from mock_ems.protocol import PROTOCOL_VERSION
from mock_ems.push import ACK


ROOT = Path(__file__).resolve().parents[1]


def _available_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def test_module_entrypoint_serves_real_tcp_and_token_header() -> None:
    port = _available_port()
    received: queue.Queue[tuple[str, dict]] = queue.Queue()

    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers["content-length"])
            payload = json.loads(self.rfile.read(length))
            received.put((self.path, payload))
            body = json.dumps(ACK).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format: str, *_args: object) -> None:
            return

    receiver = ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
    receiver_thread = threading.Thread(
        target=receiver.serve_forever,
        daemon=True,
    )
    receiver_thread.start()
    receiver_port = receiver.server_address[1]
    environment = os.environ.copy()
    environment.update(
        {
            "MOCK_PORT": str(port),
            "MOCK_EMS_USERNAME": "admin",
            "MOCK_EMS_PASSWORD": "mockpass",
            "MOCK_PUSH_INTERVAL_S": "0.05",
            "MOCK_PUSH_PAGE_DEVICES": "200",
            "MOCK_PUSH_ALLOWED_HOSTS": "127.0.0.1",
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
                        "ip": "127.0.0.1",
                        "port": str(receiver_port),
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

            subscribed = client.post(
                f"{base_url}/north/online_data_subscribe",
                json={
                    "version": PROTOCOL_VERSION,
                    "data": {"subscribe": True},
                },
                headers={"token": token},
                timeout=1,
            )
            assert subscribed.json()["error_code"] == 0
            push_path, push_payload = received.get(timeout=2)
            assert push_path == "/north/online_data_push"
            assert push_payload["version"] == PROTOCOL_VERSION
            assert push_payload["data"]["page_no"] == 1
            assert len(push_payload["data"]["devices"]) == 128
    finally:
        client.close()
        if process.poll() is None:
            process.terminate()
        try:
            output = process.communicate(timeout=3)[0]
        except subprocess.TimeoutExpired:
            process.kill()
            output = process.communicate(timeout=3)[0]
        receiver.shutdown()
        receiver.server_close()
        receiver_thread.join(timeout=3)

    assert not startup_error, f"{startup_error}\n{output}"
    assert process.returncode is not None
    assert "mockpass" not in output
    assert not token or token not in output
