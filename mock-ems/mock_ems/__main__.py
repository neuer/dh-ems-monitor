"""Container entrypoint for the Mock EMS."""

from __future__ import annotations

import os

import uvicorn


def main() -> None:
    uvicorn.run(
        "mock_ems.application:create_app",
        factory=True,
        host="0.0.0.0",
        port=int(os.environ.get("MOCK_PORT", "9000")),
    )


if __name__ == "__main__":
    main()
