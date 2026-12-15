"""Authenticated encryption for user supplied provider credentials."""

from cryptography.fernet import Fernet, InvalidToken

from app.config import get_settings


class SecretsEncryptionError(Exception):
    """Raised when a secret cannot be encrypted or authenticated."""


def encrypt(plaintext: str) -> str:
    """Encrypt a secret using the instance's dedicated encryption key."""
    try:
        key = get_settings().secret_encryption_key.get_secret_value().encode("ascii")
        return Fernet(key).encrypt(plaintext.encode("utf-8")).decode("ascii")
    except (UnicodeEncodeError, ValueError):
        raise SecretsEncryptionError("Could not encrypt secret.") from None


def decrypt(token: str) -> str:
    """Decrypt an authenticated secret token or raise a generic typed error."""
    try:
        key = get_settings().secret_encryption_key.get_secret_value().encode("ascii")
        plaintext = Fernet(key).decrypt(token.encode("ascii"))
        return plaintext.decode("utf-8")
    except (InvalidToken, UnicodeDecodeError, UnicodeEncodeError, TypeError, ValueError):
        raise SecretsEncryptionError("Could not decrypt secret.") from None
