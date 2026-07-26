from __future__ import annotations

import importlib
import io
import json
import logging
import signal
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import PostgresDsn, RedisDsn, SecretStr, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession


APP_ROOT = Path(__file__).resolve().parents[1] / "app"


def test_settings_read_environment_and_mask_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    config = importlib.import_module("app.core.config")
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+asyncpg://tester:testpass@database:5432/testdb",
    )
    monkeypatch.setenv("REDIS_URL", "redis://:redis-password@cache:6379/3")
    monkeypatch.setenv("SECRET_KEY", "test-fernet-key")
    monkeypatch.setenv(
        "JWT_SECRET",
        "test-jwt-secret-with-enough-entropy",
    )
    monkeypatch.setenv(
        "MOCK_AD_USERS",
        "tong:admin:never-log-this-password",
    )

    settings = config.Settings(_env_file=None)

    assert isinstance(settings.database_url, SecretStr)
    database_dsn = PostgresDsn(settings.database_url.get_secret_value())
    assert database_dsn.hosts()[0]["host"] == "database"
    assert database_dsn.scheme == "postgresql+asyncpg"
    assert isinstance(settings.redis_url, SecretStr)
    redis_dsn = RedisDsn(settings.redis_url.get_secret_value())
    assert redis_dsn.host == "cache"
    assert redis_dsn.path == "/3"
    assert settings.secret_key.get_secret_value() == "test-fernet-key"
    assert "testpass" not in repr(settings)
    assert "testpass" not in settings.model_dump_json()
    assert "redis-password" not in repr(settings)
    assert "redis-password" not in settings.model_dump_json()
    assert "test-fernet-key" not in repr(settings)
    assert "test-jwt-secret-with-enough-entropy" not in repr(settings)
    assert "never-log-this-password" not in repr(settings)
    assert "never-log-this-password" not in settings.model_dump_json()

    with pytest.raises(ValidationError) as captured:
        config.Settings(
            database_url=(
                "postgresql+asyncpg://tester:"
                "invalid-db-password@database:notaport/testdb"
            ),
            redis_url="redis://cache:6379/3",
            secret_key="test-fernet-key",
            jwt_secret="test-jwt-secret-with-enough-entropy",
            _env_file=None,
        )
    error_text = str(captured.value)
    assert "input_value" not in error_text
    assert "invalid-db-password" not in error_text


def test_settings_load_production_secrets_from_files(tmp_path: Path) -> None:
    config = importlib.import_module("app.core.config")
    values = {
        "database_url": (
            "postgresql+asyncpg://tester:testpass@database:5432/testdb"
        ),
        "redis_url": "redis://:redis-password@cache:6379/3",
        "secret_key": "test-fernet-key",
        "jwt_secret": "test-jwt-secret-with-enough-entropy",
        "ad_bind_password": "directory-secret",
    }
    paths: dict[str, Path] = {}
    for name, value in values.items():
        path = tmp_path / name
        path.write_text(f"{value}\n", encoding="utf-8")
        paths[f"{name}_file"] = path

    settings = config.Settings(
        **paths,
        _env_file=None,
    )

    assert settings.database_url.get_secret_value() == values["database_url"]
    assert settings.redis_url.get_secret_value() == values["redis_url"]
    assert settings.secret_key.get_secret_value() == values["secret_key"]
    assert settings.jwt_secret.get_secret_value() == values["jwt_secret"]
    assert (
        settings.ad_bind_password.get_secret_value()
        == values["ad_bind_password"]
    )
    assert "directory-secret" not in repr(settings)

    with pytest.raises(ValidationError):
        config.Settings(
            database_url=values["database_url"],
            database_url_file=paths["database_url_file"],
            redis_url_file=paths["redis_url_file"],
            secret_key_file=paths["secret_key_file"],
            jwt_secret_file=paths["jwt_secret_file"],
            _env_file=None,
        )


@pytest.mark.asyncio
async def test_application_factory_exposes_public_health_probe() -> None:
    application = importlib.import_module("app.api.application")
    config = importlib.import_module("app.core.config")
    settings = config.Settings(
        database_url="postgresql+asyncpg://tester:testpass@database:5432/testdb",
        redis_url="redis://cache:6379/3",
        secret_key="test-fernet-key",
        jwt_secret="test-jwt-secret-with-enough-entropy",
        mock_ad_users="tong:admin:devpass",
        _env_file=None,
    )

    app = application.create_app(settings=settings)
    transport = ASGITransport(app=app)
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            response = await client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "api"}
    assert app.state.settings is settings


@pytest.mark.asyncio
async def test_application_lifespan_runs_runtime_bootstrap() -> None:
    application = importlib.import_module("app.api.application")
    config = importlib.import_module("app.core.config")
    settings = config.Settings(
        database_url="postgresql+asyncpg://tester:testpass@database:5432/testdb",
        redis_url="redis://cache:6379/3",
        secret_key="test-fernet-key",
        jwt_secret="test-jwt-secret-with-enough-entropy",
        mock_ad_users="tong:admin:devpass",
        _env_file=None,
    )
    events: list[str] = []

    class FakeDatabase:
        async def dispose(self) -> None:
            events.append("dispose")

    database = FakeDatabase()

    async def bootstrap(
        received_database: object,
        received_settings: object,
    ) -> None:
        assert received_database is database
        assert received_settings is settings
        events.append("bootstrap")

    app = application.create_app(
        settings=settings,
        database=database,
        bootstrap=bootstrap,
    )

    async with app.router.lifespan_context(app):
        assert events == ["bootstrap"]

    assert events == ["bootstrap", "dispose"]


@pytest.mark.asyncio
async def test_database_uses_asyncpg_and_async_sessionmaker() -> None:
    config = importlib.import_module("app.core.config")
    database_module = importlib.import_module("app.core.database")
    settings = config.Settings(
        database_url="postgresql+asyncpg://tester:testpass@database:5432/testdb",
        redis_url="redis://cache:6379/3",
        secret_key="test-fernet-key",
        jwt_secret="test-jwt-secret-with-enough-entropy",
        _env_file=None,
    )

    database = database_module.Database(settings)

    assert database.engine.dialect.driver == "asyncpg"
    assert database.session_factory.class_ is AsyncSession
    await database.dispose()


def test_logging_emits_json_with_service_context() -> None:
    logging_module = importlib.import_module("app.core.logging")
    sink = io.StringIO()

    app_logger = logging_module.configure_logging("test-service", sink=sink)
    app_logger.bind(request_id="req-1").info("ready")

    payload = json.loads(sink.getvalue())
    assert payload["record"]["message"] == "ready"
    assert payload["record"]["extra"] == {
        "service": "test-service",
        "request_id": "req-1",
    }

    logging.getLogger("uvicorn.error").info("uvicorn-ready")
    intercepted = json.loads(sink.getvalue().splitlines()[-1])
    assert intercepted["record"]["message"] == "uvicorn-ready"
    assert intercepted["record"]["file"]["name"] == "test_app_skeleton.py"


def test_logging_redacts_webhook_query_key() -> None:
    logging_module = importlib.import_module("app.core.logging")

    redacted = logging_module._redact_log_message(
        "HTTP Request: POST "
        "https://qyapi.weixin.qq.com/cgi-bin/webhook/send"
        "?key=wecom-secret HTTP/1.1 200"
    )

    assert "wecom-secret" not in redacted
    assert "key=[REDACTED]" in redacted


def test_logging_suppresses_http_client_request_urls() -> None:
    logging_module = importlib.import_module("app.core.logging")

    logging_module.configure_logging("worker")

    assert logging.getLogger("httpx").level == logging.WARNING
    assert logging.getLogger("httpcore").level == logging.WARNING


def test_worker_registers_sigterm_for_graceful_shutdown() -> None:
    worker = importlib.import_module("app.entry.worker")
    callbacks: dict[signal.Signals, object] = {}

    class FakeLoop:
        def add_signal_handler(
            self,
            sig: signal.Signals,
            callback: object,
        ) -> None:
            callbacks[sig] = callback

    shutdown_event = importlib.import_module("asyncio").Event()
    registered = worker.install_shutdown_handlers(FakeLoop(), shutdown_event)

    assert set(registered) == {signal.SIGINT, signal.SIGTERM}
    callback = callbacks[signal.SIGTERM]
    assert callable(callback)
    callback()
    assert shutdown_event.is_set()


def test_all_three_process_entry_modules_are_importable() -> None:
    for module_name in (
        "app.entry.api",
        "app.entry.collector",
        "app.entry.worker",
    ):
        module = importlib.import_module(module_name)
        assert callable(module.main)


def test_skeleton_does_not_create_schema_or_write_to_ems() -> None:
    source = "\n".join(
        path.read_text(encoding="utf-8") for path in APP_ROOT.rglob("*.py")
    )
    forbidden_ems_writes = (
        "set_" + "event_rules",
        "/north/" + "setting",
    )

    assert "create_all" not in source
    for forbidden in forbidden_ems_writes:
        assert forbidden not in source
