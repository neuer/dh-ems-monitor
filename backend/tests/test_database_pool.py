"""Issue #63: the production connection total must be computable."""

from __future__ import annotations

import pytest
from cryptography.fernet import Fernet

from app.core.config import Settings
from app.core.database import (
    API_POOL,
    BATCH_POOL,
    COLLECTOR_POOL,
    PROFILES,
    WORKER_POOL,
    Database,
    PoolProfile,
    _connect_args,
)


def settings() -> Settings:
    return Settings(
        env="test",
        database_url=(
            "postgresql+asyncpg://tester:testpass@database:5432/testdb"
        ),
        redis_url="redis://cache:6379/3",
        secret_key=Fernet.generate_key().decode("ascii"),
        jwt_secret="test-jwt-secret-with-enough-entropy",
        _env_file=None,
    )


def test_every_profile_bounds_every_wait() -> None:
    for name, profile in PROFILES.items():
        assert profile.pool_size > 0, name
        assert profile.pool_timeout_s > 0, name
        assert profile.connect_timeout_s > 0, name
        assert profile.command_timeout_s > 0, name
        assert profile.statement_timeout_ms > 0, name
        assert profile.lock_timeout_ms > 0, name
        assert profile.idle_in_transaction_timeout_ms > 0, name


def test_lock_waits_are_shorter_than_statement_budgets() -> None:
    # A lock wait that outlasts the statement timeout would surface as the
    # less specific error and hide the contention.
    for name, profile in PROFILES.items():
        assert profile.lock_timeout_ms <= profile.statement_timeout_ms, name


def test_production_connection_total_is_bounded_and_computable() -> None:
    total = (
        API_POOL.max_connections
        + COLLECTOR_POOL.max_connections
        + WORKER_POOL.max_connections
        + BATCH_POOL.max_connections
    )

    # One API, one collector, one worker (which also owns the batch pool).
    assert total == 28
    # Comfortably under a stock PostgreSQL max_connections of 100, leaving
    # headroom for migrations, backups and an operator psql session.
    assert total < 100


def test_batch_work_gets_a_separate_budget_from_the_realtime_path() -> None:
    assert BATCH_POOL is not WORKER_POOL
    # Long exports need a long statement budget, which is exactly why they
    # must not share the pool the alarm path uses.
    assert BATCH_POOL.statement_timeout_ms > WORKER_POOL.statement_timeout_ms
    assert BATCH_POOL.pool_size < WORKER_POOL.pool_size


def test_collector_has_the_tightest_budget() -> None:
    # Its database work sits on the EMS ACK path.
    assert COLLECTOR_POOL.statement_timeout_ms <= API_POOL.statement_timeout_ms
    assert COLLECTOR_POOL.pool_timeout_s <= API_POOL.pool_timeout_s


def test_connect_args_carry_the_per_connection_bounds() -> None:
    args = _connect_args(API_POOL)

    assert args["timeout"] == API_POOL.connect_timeout_s
    assert args["command_timeout"] == API_POOL.command_timeout_s
    assert args["server_settings"] == {
        "statement_timeout": "10000",
        "lock_timeout": "3000",
        "idle_in_transaction_session_timeout": "15000",
    }


def test_engine_refuses_to_exceed_its_budget() -> None:
    database = Database(settings(), profile="collector")

    assert database.engine.pool.size() == COLLECTOR_POOL.pool_size
    # max_overflow=0: waiting is visible as a pool timeout, an overflow
    # connection is invisible until PostgreSQL refuses it.
    assert database.engine.pool._max_overflow == 0


def test_pool_status_reports_the_budget_alongside_usage() -> None:
    database = Database(settings(), profile="api")

    status = database.pool_status()

    assert status["limit"] == API_POOL.pool_size
    assert status["checked_out"] == 0
    assert set(status) == {"size", "checked_out", "checked_in", "limit"}


def test_an_unknown_profile_name_is_rejected() -> None:
    with pytest.raises(KeyError):
        Database(settings(), profile="nonexistent")


def test_a_profile_object_can_be_passed_directly() -> None:
    profile = PoolProfile(
        pool_size=2,
        pool_timeout_s=1.0,
        connect_timeout_s=1.0,
        command_timeout_s=1.0,
        statement_timeout_ms=1_000,
        lock_timeout_ms=500,
        idle_in_transaction_timeout_ms=1_000,
    )

    database = Database(settings(), profile=profile)

    assert database.profile is profile
    assert database.pool_status()["limit"] == 2
