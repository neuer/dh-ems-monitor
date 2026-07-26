from __future__ import annotations

import asyncio
import sys
from urllib.error import URLError
from urllib.request import urlopen

from redis.asyncio import Redis

from app.core.config import get_settings


def _http(port: int) -> None:
    try:
        with urlopen(
            f"http://127.0.0.1:{port}/healthz",
            timeout=3,
        ) as response:
            if response.status != 200:
                raise RuntimeError("unhealthy HTTP status")
    except (OSError, URLError) as exc:
        raise RuntimeError("health endpoint unavailable") from exc


async def _worker() -> None:
    settings = get_settings()
    redis = Redis.from_url(
        settings.redis_url.get_secret_value(),
        encoding="utf-8",
        decode_responses=True,
    )
    try:
        ttls = await redis.ttl(
            "dcm:worker:data-lease"
        ), await redis.ttl("dcm:worker:alarm-lease")
    finally:
        await redis.aclose()
    if any(ttl <= 0 for ttl in ttls):
        raise RuntimeError("worker lease is unhealthy")


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit(2)
    target = sys.argv[1]
    try:
        if target == "api":
            _http(8000)
        elif target == "collector":
            _http(8800)
        elif target == "worker":
            asyncio.run(_worker())
        else:
            raise SystemExit(2)
    except Exception:
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
