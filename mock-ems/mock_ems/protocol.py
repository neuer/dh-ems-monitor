"""V2.23 envelope primitives and documented error semantics."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


PROTOCOL_VERSION = "20170714124155"

ERROR_MESSAGES = {
    0: "ok",
    1: "abnormal parameter",
    2: "abnormal TOKEN",
    3: "abnormal version",
    4: "other error",
    5: "unknown error",
    100: "user name or password is wrong",
    101: "the requested resource_id does not exist",
    102: "time format is not correct",
    103: "serial_number does not exist",
    104: "abnormal value",
    105: "setting failure",
    106: "heart timeout",
}


@dataclass(slots=True)
class ProtocolError(Exception):
    code: int
    detail: str | None = None

    def __str__(self) -> str:
        return self.detail or ERROR_MESSAGES[self.code]


def response(
    code: int = 0,
    data: Any | None = None,
    *,
    detail: str | None = None,
) -> dict[str, Any]:
    return {
        "error_code": code,
        "error_msg": detail or ERROR_MESSAGES[code],
        "data": {} if data is None else data,
    }
