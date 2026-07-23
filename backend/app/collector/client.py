from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

import httpx

if TYPE_CHECKING:
    from app.collector.session import EmsConnectionConfig


class EmsTransportError(RuntimeError):
    """A network, HTTP, or malformed-envelope failure without secret data."""


class EmsProtocolError(RuntimeError):
    """A non-zero V2.23 response."""

    def __init__(self, code: int, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"EMS protocol error {code}: {message}")


class EmsNorthboundClient:
    """Small read-only client for the V2.23 session endpoints."""

    def __init__(
        self,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._http = http_client or httpx.AsyncClient(
            timeout=5,
            trust_env=False,
        )
        self._spot_request_key = "resource_ids"

    async def login(self, config: EmsConnectionConfig) -> str:
        data = await self._post(
            config,
            "/north/login",
            {
                "ip": config.recv_host,
                "port": str(config.recv_port),
                "username": config.username,
                "password": config.password.get_secret_value(),
            },
            token=None,
        )
        token = data.get("token")
        if not isinstance(token, str) or not token:
            raise EmsTransportError("EMS login returned no token")
        return token

    async def heartbeat(
        self,
        config: EmsConnectionConfig,
        token: str,
    ) -> None:
        await self._post(config, "/north/heart", {}, token=token)

    async def subscribe_data(
        self,
        config: EmsConnectionConfig,
        token: str,
    ) -> None:
        await self._post(
            config,
            "/north/online_data_subscribe",
            {"subscribe": True},
            token=token,
        )

    async def subscribe_alarm(
        self,
        config: EmsConnectionConfig,
        token: str,
    ) -> None:
        await self._post(
            config,
            "/north/online_alarm_subscribe",
            {"subscribe": True},
            token=token,
        )

    async def logout(
        self,
        config: EmsConnectionConfig,
        token: str,
    ) -> None:
        await self._post(config, "/north/logout", {}, token=token)

    async def get_space_list(
        self,
        config: EmsConnectionConfig,
        token: str,
    ) -> dict[str, Any]:
        return await self._post(
            config,
            "/north/get_space_list",
            {},
            token=token,
        )

    async def get_device_list(
        self,
        config: EmsConnectionConfig,
        token: str,
    ) -> dict[str, Any]:
        return await self._post(
            config,
            "/north/get_device_list",
            {},
            token=token,
        )

    async def get_spot_list(
        self,
        config: EmsConnectionConfig,
        token: str,
        device_ids: list[str],
    ) -> dict[str, Any]:
        if not 1 <= len(device_ids) <= 50:
            raise ValueError(
                "get_spot_list requires 1 to 50 device ids"
            )
        preferred = self._spot_request_key
        try:
            return await self._post(
                config,
                "/north/get_spot_list",
                {preferred: device_ids},
                token=token,
            )
        except EmsProtocolError as exc:
            if exc.code != 1:
                raise
        alternate = (
            "resource_id"
            if preferred == "resource_ids"
            else "resource_ids"
        )
        result = await self._post(
            config,
            "/north/get_spot_list",
            {alternate: device_ids},
            token=token,
        )
        self._spot_request_key = alternate
        return result

    async def offline_value(
        self,
        config: EmsConnectionConfig,
        token: str,
        *,
        window_start: datetime,
        window_end: datetime,
        point_ids: list[str],
    ) -> list[dict[str, Any]]:
        if (
            not 1 <= len(point_ids) <= 100
            or window_start.tzinfo is None
            or window_end.tzinfo is None
            or window_end < window_start
            or window_end - window_start > timedelta(days=1)
        ):
            raise ValueError("offline_value request exceeds EMS limits")
        data = await self._post(
            config,
            "/north/offline_value",
            {
                "start": int(window_start.timestamp()),
                "end": int(window_end.timestamp()),
                "resource_ids": point_ids,
                "interval": "five",
            },
            token=token,
            allow_list=True,
        )
        if not isinstance(data, list) or any(
            not isinstance(item, dict) for item in data
        ):
            raise EmsTransportError(
                "EMS offline_value response is malformed"
            )
        return data

    async def offline_alarm(
        self,
        config: EmsConnectionConfig,
        token: str,
        *,
        window_start: datetime,
        window_end: datetime,
        resource_ids: list[str],
        recover_states: list[int] | None = None,
    ) -> dict[str, Any]:
        selected_recover_states = (
            [0, 1] if recover_states is None else recover_states
        )
        if (
            not resource_ids
            or window_start.tzinfo is None
            or window_end.tzinfo is None
            or window_end < window_start
            or window_end - window_start > timedelta(days=1)
            or not selected_recover_states
            or any(
                isinstance(state, bool)
                or not isinstance(state, int)
                or state not in {0, 1}
                for state in selected_recover_states
            )
        ):
            raise ValueError("invalid offline_alarm request")
        data = await self._post(
            config,
            "/north/offline_alarm",
            {
                "begin_time": int(window_start.timestamp()),
                "end_time": int(window_end.timestamp()),
                "resource_ids": resource_ids,
                "event_level": [1, 2, 3, 4, 5],
                "event_type": [],
                "is_recover": selected_recover_states,
                "confirm_type": [],
                "is_accept": [],
                "masked": [],
                "cep_processed": [],
            },
            token=token,
        )
        if not isinstance(data, dict):
            raise EmsTransportError(
                "EMS offline_alarm response is malformed"
            )
        return data

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _post(
        self,
        config: EmsConnectionConfig,
        path: str,
        data: dict[str, Any],
        *,
        token: str | None,
        allow_list: bool = False,
    ) -> dict[str, Any] | list[Any]:
        headers = {} if token is None else {"token": token}
        try:
            response = await self._http.post(
                f"{config.base_url.rstrip('/')}{path}",
                headers=headers,
                json={"version": config.version, "data": data},
            )
            response.raise_for_status()
            envelope = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise EmsTransportError(
                f"EMS request failed for {path}"
            ) from exc
        if not isinstance(envelope, dict):
            raise EmsTransportError("EMS response is not an object")
        code = envelope.get("error_code")
        message = envelope.get("error_msg")
        response_data = envelope.get("data")
        if (
            isinstance(code, bool)
            or not isinstance(code, int)
            or not isinstance(message, str)
            or (
                not isinstance(response_data, dict)
                and not (allow_list and isinstance(response_data, list))
            )
        ):
            raise EmsTransportError("EMS response envelope is malformed")
        if code != 0:
            raise EmsProtocolError(code, message)
        return response_data
