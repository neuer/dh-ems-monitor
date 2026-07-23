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
    )


if __name__ == "__main__":
    main()
