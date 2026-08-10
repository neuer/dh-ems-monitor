"""Single-active-instance lease with a monotonic fencing generation.

Issue #68: the worker already held a Redis lease, but the collector had none.
A mis-scaled or double-started collector therefore raced for the same EMS
account, and since EMS kicks the previous session off on a second login, the
two instances would knock each other offline indefinitely -- a failure that
looks like a flapping EMS rather than a deployment mistake.

The lease token alone is enough to fence Redis writes, because the check and
the write happen inside one Lua script. It is not enough for anything that
cannot re-check: a paused leader that resumes must be able to discover it was
superseded. The generation is monotonic for exactly that, and is the same
counter the EMS session hash already advances on every login (issue #61).
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import Enum
from typing import Any


LOGGER = logging.getLogger(__name__)


class LeaseUnavailableError(RuntimeError):
    """Another instance already holds this role's lease."""


class LeaseLostError(RuntimeError):
    """The lease expired or was taken over while we believed we held it."""


class LeaderState(Enum):
    STANDBY = "standby"
    LEADER = "leader"
    LOST = "lease-lost"


# Claim the lease and take the next generation in one round trip, so two
# instances starting together cannot both believe they won.
_ACQUIRE = """
if redis.call('SET', KEYS[1], ARGV[1], 'NX', 'EX', tonumber(ARGV[2])) then
  return redis.call('INCR', KEYS[2])
end
return 0
"""

_RENEW = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  redis.call('EXPIRE', KEYS[1], tonumber(ARGV[2]))
  return 1
end
return 0
"""

_RELEASE = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  return redis.call('DEL', KEYS[1])
end
return 0
"""

# A write is only accepted from the instance still holding the lease *and*
# still carrying the current generation. A resumed old leader fails both.
_FENCE = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then
  return 0
end
if tonumber(redis.call('GET', KEYS[2]) or '0') ~= tonumber(ARGV[2]) then
  return 0
end
return 1
"""


@dataclass(frozen=True, slots=True)
class LeaseStatus:
    state: LeaderState
    generation: int

    @property
    def is_leader(self) -> bool:
        return self.state is LeaderState.LEADER


class LeaderLease:
    """Acquire, renew and fence a named single-instance role."""

    def __init__(
        self,
        redis: Any,
        *,
        role: str,
        ttl_s: int = 30,
        renew_interval_s: float = 10.0,
        on_lost: Callable[[], Awaitable[None]] | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if not role or ttl_s <= 0:
            raise ValueError("invalid leader lease configuration")
        if renew_interval_s <= 0 or renew_interval_s >= ttl_s:
            # Renewing no faster than the TTL guarantees an expiry window.
            raise ValueError("renew_interval_s must be below ttl_s")
        self._redis = redis
        self._role = role
        self._lease_key = f"dcm:leader:{role}"
        self._generation_key = f"dcm:leader:{role}:generation"
        self._ttl_s = ttl_s
        self._renew_interval_s = renew_interval_s
        self._on_lost = on_lost
        self._sleep = sleep
        self._token = secrets.token_urlsafe(32)
        self._state = LeaderState.STANDBY
        self._generation = 0
        self._renewer: asyncio.Task[None] | None = None

    @property
    def status(self) -> LeaseStatus:
        return LeaseStatus(state=self._state, generation=self._generation)

    @property
    def generation(self) -> int:
        return self._generation

    @property
    def is_leader(self) -> bool:
        return self._state is LeaderState.LEADER

    async def acquire(self) -> int:
        """Become leader, or raise if someone else already is."""
        raw = await self._redis.eval(
            _ACQUIRE,
            2,
            self._lease_key,
            self._generation_key,
            self._token,
            str(self._ttl_s),
        )
        generation = _as_int(raw)
        if generation <= 0:
            self._state = LeaderState.STANDBY
            raise LeaseUnavailableError(
                f"{self._role} lease is already held"
            )
        self._generation = generation
        self._state = LeaderState.LEADER
        return generation

    async def start_renewing(self) -> None:
        if self._renewer is not None and not self._renewer.done():
            return
        self._renewer = asyncio.create_task(
            self._renew_loop(),
            name=f"leader-lease-{self._role}",
        )

    async def _renew_loop(self) -> None:
        while True:
            await self._sleep(self._renew_interval_s)
            try:
                renewed = _as_int(
                    await self._redis.eval(
                        _RENEW,
                        1,
                        self._lease_key,
                        self._token,
                        str(self._ttl_s),
                    )
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                LOGGER.warning(
                    "leader lease renew failed role=%s error_type=%s",
                    self._role,
                    type(exc).__name__,
                )
                continue
            if renewed != 1:
                self._state = LeaderState.LOST
                LOGGER.warning(
                    "leader lease lost role=%s generation=%d",
                    self._role,
                    self._generation,
                )
                if self._on_lost is not None:
                    await self._on_lost()
                raise LeaseLostError(
                    f"{self._role} lease was lost"
                )

    async def fenced(self) -> bool:
        """True while this instance may still cause external side effects."""
        if self._state is not LeaderState.LEADER:
            return False
        try:
            allowed = _as_int(
                await self._redis.eval(
                    _FENCE,
                    2,
                    self._lease_key,
                    self._generation_key,
                    self._token,
                    str(self._generation),
                )
            )
        except Exception as exc:
            LOGGER.warning(
                "leader fence check failed role=%s error_type=%s",
                self._role,
                type(exc).__name__,
            )
            return False
        if allowed != 1:
            self._state = LeaderState.LOST
        return allowed == 1

    async def release(self) -> None:
        renewer = self._renewer
        self._renewer = None
        if renewer is not None:
            renewer.cancel()
            await asyncio.gather(renewer, return_exceptions=True)
        if self._state is LeaderState.STANDBY:
            return
        try:
            await self._redis.eval(
                _RELEASE,
                1,
                self._lease_key,
                self._token,
            )
        except Exception as exc:
            # The TTL is the fail-safe; a standby simply waits it out.
            LOGGER.warning(
                "leader lease release failed role=%s error_type=%s",
                self._role,
                type(exc).__name__,
            )
        finally:
            self._state = LeaderState.STANDBY


def _as_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        try:
            return int(str(value))
        except (TypeError, ValueError):
            return 0
    return value
