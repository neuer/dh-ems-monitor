from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken
from pydantic import SecretStr


class CredentialError(RuntimeError):
    """Raised when an encrypted credential cannot be safely decoded."""


class CredentialCipher:
    def __init__(self, secret_key: SecretStr) -> None:
        try:
            self._fernet = Fernet(
                secret_key.get_secret_value().encode("ascii")
            )
        except (UnicodeEncodeError, ValueError) as exc:
            raise CredentialError("SECRET_KEY is not a valid Fernet key") from exc

    def encrypt(self, value: SecretStr) -> str:
        plaintext = value.get_secret_value()
        if not plaintext:
            raise CredentialError("credential must not be empty")
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")

    def decrypt(self, value: str) -> SecretStr:
        try:
            plaintext = self._fernet.decrypt(
                value.encode("ascii")
            ).decode("utf-8")
        except (InvalidToken, UnicodeDecodeError, UnicodeEncodeError) as exc:
            raise CredentialError("credential cannot be decrypted") from exc
        if not plaintext:
            raise CredentialError("credential must not be empty")
        return SecretStr(plaintext)
