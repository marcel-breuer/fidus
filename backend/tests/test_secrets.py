import logging

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr, ValidationError

from app.config import Settings
from app.services import secrets


def test_secret_encryption_round_trip(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings(_env_file=None, secret_encryption_key=SecretStr(Fernet.generate_key().decode("ascii")))
    monkeypatch.setattr(secrets, "get_settings", lambda: settings)

    plaintext = "provider-key-with-unicode-ä"
    token = secrets.encrypt(plaintext)

    assert token != plaintext
    assert secrets.decrypt(token) == plaintext


@pytest.mark.parametrize("token_source", ["tampered", "foreign"])
def test_decrypt_rejects_tampered_and_foreign_tokens(
    monkeypatch: pytest.MonkeyPatch, token_source: str
) -> None:
    first = Settings(_env_file=None, secret_encryption_key=SecretStr(Fernet.generate_key().decode("ascii")))
    second = Settings(_env_file=None, secret_encryption_key=SecretStr(Fernet.generate_key().decode("ascii")))
    monkeypatch.setattr(secrets, "get_settings", lambda: first)
    token = secrets.encrypt("private-provider-secret")
    if token_source == "tampered":
        token = token[:10] + ("A" if token[10] != "A" else "B") + token[11:]
    else:
        monkeypatch.setattr(secrets, "get_settings", lambda: second)

    with pytest.raises(secrets.SecretsEncryptionError, match="Could not decrypt secret") as error:
        secrets.decrypt(token)

    assert "private-provider-secret" not in str(error.value)


def test_secret_plaintext_is_not_logged_or_included_in_errors(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    settings = Settings(_env_file=None, secret_encryption_key=SecretStr(Fernet.generate_key().decode("ascii")))
    monkeypatch.setattr(secrets, "get_settings", lambda: settings)
    plaintext = "sensitive-provider-key-value"
    token = secrets.encrypt(plaintext)
    tampered_token = token[:10] + ("A" if token[10] != "A" else "B") + token[11:]

    with caplog.at_level(logging.DEBUG), pytest.raises(secrets.SecretsEncryptionError) as error:
        secrets.decrypt(tampered_token)

    assert plaintext not in str(error.value)
    assert plaintext not in caplog.text


@pytest.mark.parametrize("value", ["change-me", "generate-with-scripts/prepare-env.sh", ""])
def test_settings_reject_missing_or_placeholder_encryption_key(value: str) -> None:
    with pytest.raises(ValidationError, match="SECRET_ENCRYPTION_KEY must be a valid Fernet key"):
        Settings(_env_file=None, secret_encryption_key=SecretStr(value))


def test_settings_reject_missing_encryption_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SECRET_ENCRYPTION_KEY", raising=False)
    with pytest.raises(ValidationError, match="SECRET_ENCRYPTION_KEY must be a valid Fernet key"):
        Settings(_env_file=None)
