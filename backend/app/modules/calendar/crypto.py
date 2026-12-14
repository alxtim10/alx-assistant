"""Enkripsi Fernet untuk refresh token Google Calendar (kunci dari CALENDAR_TOKEN_KEY)."""
from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken


class CalendarCryptoError(Exception):
    """Kesalahan kunci atau dekripsi token kalender."""


def _fernet(key: str | None) -> Fernet:
    if not key or not key.strip():
        raise CalendarCryptoError("CALENDAR_TOKEN_KEY belum dikonfigurasi di .env")
    try:
        return Fernet(key.strip().encode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise CalendarCryptoError("CALENDAR_TOKEN_KEY tidak valid (harus kunci Fernet base64 32-byte)") from exc


def encrypt_token(token: str, key: str | None) -> str:
    if not token:
        raise CalendarCryptoError("refresh token kosong")
    return _fernet(key).encrypt(token.encode("utf-8")).decode("utf-8")


def decrypt_token(ciphertext: str, key: str | None) -> str:
    try:
        return _fernet(key).decrypt(ciphertext.encode("utf-8")).decode("utf-8")
    except InvalidToken as exc:
        raise CalendarCryptoError("gagal mendekripsi refresh token kalender") from exc
