"""Encryption helpers for biometric templates."""

from __future__ import annotations

import os

from cryptography.fernet import Fernet, InvalidToken


def _fernet() -> Fernet:
    key = os.environ.get("FACE_ENCRYPTION_KEY", "").strip()
    if not key:
        raise RuntimeError("Face enrollment is disabled. Set FACE_ENCRYPTION_KEY in .env first.")
    try:
        return Fernet(key.encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise RuntimeError("FACE_ENCRYPTION_KEY is not a valid Fernet key.") from exc


def encrypt_data(data: bytes) -> bytes:
    return _fernet().encrypt(data)


def decrypt_data(ciphertext: bytes) -> bytes:
    try:
        return _fernet().decrypt(ciphertext)
    except InvalidToken as exc:
        raise RuntimeError("Cannot decrypt this face template. Check the configured key.") from exc


def new_key() -> str:
    return Fernet.generate_key().decode("ascii")
