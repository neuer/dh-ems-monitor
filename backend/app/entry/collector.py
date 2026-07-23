from __future__ import annotations

import uvicorn
from fastapi import FastAPI

from app.collector.application import create_collector_app as build_app
from app.core.logging import configure_logging


def create_collector_app() -> FastAPI:
    return build_app()


def main() -> None:
    configure_logging("collector")
    uvicorn.run(
        "app.entry.collector:create_collector_app",
        factory=True,
        host="0.0.0.0",
        port=8800,
        log_config=None,
    )


if __name__ == "__main__":
    main()
