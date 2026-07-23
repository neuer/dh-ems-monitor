from __future__ import annotations

from cryptography.fernet import Fernet
from pydantic import SecretStr
import pytest

from app.collector.config import (
    EmsConfigError,
    merge_dev_ems_setting,
    parse_ems_setting,
)
from app.core.credentials import CredentialCipher


def test_dev_seed_encrypts_mock_password_and_preserves_extra_fields() -> None:
    cipher = CredentialCipher(
        SecretStr(Fernet.generate_key().decode("ascii"))
    )
    stored = {
        "base_url": "http://EMS_IP:PORT",
        "username": "",
        "password_enc": "",
        "version": "20170714124155",
        "recv_host": "",
        "recv_port": 8800,
        "allowed_sources": ["172.20.0.0/16"],
    }

    seeded = merge_dev_ems_setting(stored, cipher)
    parsed = parse_ems_setting(seeded, cipher)

    assert seeded["base_url"] == "http://mock-ems:9000"
    assert seeded["username"] == "admin"
    assert seeded["recv_host"] == "collector"
    assert seeded["recv_port"] == 8800
    assert seeded["allowed_sources"] == ["172.20.0.0/16"]
    assert seeded["password_enc"] != "mockpass"
    assert "mockpass" not in repr(seeded)
    assert parsed.password.get_secret_value() == "mockpass"
    assert parsed.base_url == "http://mock-ems:9000"


def test_invalid_encrypted_password_is_redacted_configuration_error() -> None:
    cipher = CredentialCipher(
        SecretStr(Fernet.generate_key().decode("ascii"))
    )
    stored = {
        "base_url": "http://mock-ems:9000",
        "username": "admin",
        "password_enc": "not-a-fernet-token",
        "version": "20170714124155",
        "recv_host": "collector",
        "recv_port": 8800,
    }

    with pytest.raises(EmsConfigError) as captured:
        parse_ems_setting(stored, cipher)

    assert "not-a-fernet-token" not in str(captured.value)
