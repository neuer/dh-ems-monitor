from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


class ProbeState:
    def __init__(self, *, secret: bytes, fail_first: int) -> None:
        self.secret = secret
        self.fail_first = fail_first
        self.requests: list[dict[str, Any]] = []
        self.lock = threading.Lock()


class ProbeServer(ThreadingHTTPServer):
    state: ProbeState


class ProbeHandler(BaseHTTPRequestHandler):
    server: ProbeServer

    def do_GET(self) -> None:
        if self.path not in {"/healthz", "/state"}:
            self.send_error(404)
            return
        with self.server.state.lock:
            payload = {
                "status": "ok",
                "count": len(self.server.state.requests),
                "requests": list(self.server.state.requests),
            }
        self._json(200, payload)

    def do_POST(self) -> None:
        if self.path != "/events":
            self.send_error(404)
            return
        raw_length = self.headers.get("content-length", "")
        try:
            length = int(raw_length)
        except ValueError:
            self.send_error(400)
            return
        if not 1 <= length <= 65_536:
            self.send_error(413)
            return
        body = self.rfile.read(length)
        timestamp = self.headers.get("x-dcm-timestamp", "")
        signature = self.headers.get("x-dcm-signature", "")
        expected = hmac.new(
            self.server.state.secret,
            timestamp.encode("ascii", errors="ignore") + b"." + body,
            hashlib.sha256,
        ).hexdigest()
        try:
            timestamp_valid = abs(time.time() - int(timestamp)) <= 300
        except ValueError:
            timestamp_valid = False
        signature_valid = hmac.compare_digest(signature, expected)
        try:
            payload = json.loads(body)
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = None
        valid = (
            timestamp_valid
            and signature_valid
            and isinstance(payload, dict)
        )
        with self.server.state.lock:
            ordinal = len(self.server.state.requests) + 1
            status = (
                503
                if valid and ordinal <= self.server.state.fail_first
                else (204 if valid else 401)
            )
            self.server.state.requests.append(
                {
                    "ordinal": ordinal,
                    "timestamp_valid": timestamp_valid,
                    "signature_valid": signature_valid,
                    "event": (
                        payload.get("event")
                        if isinstance(payload, dict)
                        else None
                    ),
                    "status": status,
                    "body_sha256": hashlib.sha256(body).hexdigest(),
                }
            )
        self.send_response(status)
        self.send_header("content-length", "0")
        self.end_headers()

    def log_message(self, _format: str, *_args: object) -> None:
        return

    def _json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--fail-first", type=int, default=0)
    args = parser.parse_args()
    secret = os.environ.get("WEBHOOK_PROBE_SECRET", "")
    if (
        not 16 <= len(secret.encode("utf-8")) <= 1_024
        or not 1 <= args.port <= 65_535
        or not 0 <= args.fail_first <= 3
    ):
        raise SystemExit("invalid Webhook probe configuration")
    server = ProbeServer((args.host, args.port), ProbeHandler)
    server.state = ProbeState(
        secret=secret.encode("utf-8"),
        fail_first=args.fail_first,
    )
    try:
        server.serve_forever(poll_interval=0.1)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
