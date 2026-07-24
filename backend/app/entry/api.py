from __future__ import annotations

import uvicorn

from app.core.logging import configure_logging


def main() -> None:
    configure_logging("api")
    uvicorn.run(
        "app.api.application:create_app",
        factory=True,
        host="0.0.0.0",
        port=8000,
        log_config=None,
        ws_max_size=8192,
        ws_max_queue=32,
        ws_ping_interval=20.0,
        ws_ping_timeout=20.0,
    )


if __name__ == "__main__":
    main()
