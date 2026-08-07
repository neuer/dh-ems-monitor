from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import (
    AsyncConnection,
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Settings


@dataclass(frozen=True, slots=True)
class PoolProfile:
    """Connection budget and timeouts for one service (issue #63).

    max_overflow is 0 everywhere: an overflow connection is an unbudgeted one,
    and the point of this profile is that the production total is computable
    and stays under the PostgreSQL limit.
    """

    pool_size: int
    pool_timeout_s: float
    connect_timeout_s: float
    command_timeout_s: float
    statement_timeout_ms: int
    lock_timeout_ms: int
    idle_in_transaction_timeout_ms: int
    pool_recycle_s: int = 1_800

    @property
    def max_connections(self) -> int:
        return self.pool_size


# API serves interactive requests: many short queries, fail fast so a stuck
# query surfaces as an error rather than a hung request.
API_POOL = PoolProfile(
    pool_size=10,
    pool_timeout_s=5.0,
    connect_timeout_s=5.0,
    command_timeout_s=15.0,
    statement_timeout_ms=10_000,
    lock_timeout_ms=3_000,
    idle_in_transaction_timeout_ms=15_000,
)

# Collector's database work is small and on the ACK path, so its budget is
# tight and its timeouts are the tightest of the three.
COLLECTOR_POOL = PoolProfile(
    pool_size=5,
    pool_timeout_s=2.0,
    connect_timeout_s=5.0,
    command_timeout_s=10.0,
    statement_timeout_ms=5_000,
    lock_timeout_ms=2_000,
    idle_in_transaction_timeout_ms=10_000,
)

# Worker runs the alarm and notification pipelines plus exports and backfill,
# which legitimately take longer than an interactive query.
WORKER_POOL = PoolProfile(
    pool_size=10,
    pool_timeout_s=10.0,
    connect_timeout_s=5.0,
    command_timeout_s=60.0,
    statement_timeout_ms=30_000,
    lock_timeout_ms=5_000,
    idle_in_transaction_timeout_ms=60_000,
)

# Exports stream hundreds of thousands of rows and backfill walks history, so
# they get their own small budget instead of competing with the alarm path for
# the shared one.
BATCH_POOL = PoolProfile(
    pool_size=3,
    pool_timeout_s=30.0,
    connect_timeout_s=5.0,
    command_timeout_s=600.0,
    statement_timeout_ms=600_000,
    lock_timeout_ms=10_000,
    idle_in_transaction_timeout_ms=600_000,
)

PROFILES: dict[str, PoolProfile] = {
    "api": API_POOL,
    "collector": COLLECTOR_POOL,
    "worker": WORKER_POOL,
    "batch": BATCH_POOL,
}


class Database:
    def __init__(
        self,
        settings: Settings,
        *,
        profile: PoolProfile | str = "api",
    ) -> None:
        resolved = (
            PROFILES[profile] if isinstance(profile, str) else profile
        )
        self.profile = resolved
        self.engine: AsyncEngine = create_async_engine(
            settings.database_url.get_secret_value(),
            pool_pre_ping=True,
            pool_size=resolved.pool_size,
            # Never exceed the budget: waiting is visible as a pool timeout,
            # while an overflow connection is invisible until PostgreSQL
            # refuses it.
            max_overflow=0,
            pool_timeout=resolved.pool_timeout_s,
            pool_recycle=resolved.pool_recycle_s,
            connect_args=_connect_args(resolved),
        )
        self.session_factory = async_sessionmaker(
            bind=self.engine,
            class_=AsyncSession,
            expire_on_commit=False,
        )

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        async with self.session_factory() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    @asynccontextmanager
    async def autocommit_connection(
        self,
    ) -> AsyncIterator[AsyncConnection]:
        async with self.engine.connect() as connection:
            yield await connection.execution_options(
                isolation_level="AUTOCOMMIT"
            )

    def pool_status(self) -> dict[str, int]:
        """Checked-out, idle and waiting counts, for monitoring."""
        pool = self.engine.pool
        return {
            "size": _pool_metric(pool, "size"),
            "checked_out": _pool_metric(pool, "checkedout"),
            "checked_in": _pool_metric(pool, "checkedin"),
            "limit": self.profile.max_connections,
        }

    async def dispose(self) -> None:
        await self.engine.dispose()


def _connect_args(profile: PoolProfile) -> dict[str, Any]:
    """asyncpg connect options plus per-connection statement bounds.

    Setting the timeouts as connection options means every session inherits
    them, so a slow query or a lock wait cannot hang indefinitely regardless
    of which code path opened the session.
    """
    return {
        "timeout": profile.connect_timeout_s,
        "command_timeout": profile.command_timeout_s,
        "server_settings": {
            "statement_timeout": str(profile.statement_timeout_ms),
            "lock_timeout": str(profile.lock_timeout_ms),
            "idle_in_transaction_session_timeout": str(
                profile.idle_in_transaction_timeout_ms
            ),
        },
    }


def _pool_metric(pool: Any, name: str) -> int:
    reader = getattr(pool, name, None)
    if reader is None:
        return 0
    try:
        value = reader()
    except Exception:
        return 0
    return value if isinstance(value, int) and value >= 0 else 0
