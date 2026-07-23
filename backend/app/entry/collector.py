from __future__ import annotations

import uvicorn
from fastapi import FastAPI

from app.api.application import create_app
from app.core.logging import configure_logging


def create_collector_app() -> FastAPI:
    return create_app(service_name="collector")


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
