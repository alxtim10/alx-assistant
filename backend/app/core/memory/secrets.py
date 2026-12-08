"""Deteksi rahasia (password, PIN, OTP, API key/token, nomor kartu, nomor rekening lengkap).
Nilai yang cocok tidak pernah di-log."""
from __future__ import annotations

import re

_PASSWORD_RE = re.compile(
    r"(?i)\b(password|passwd|pwd|kata\s+sandi|sandi|passphrase)\b\s*[:=\-]?\s*\S+"
)
_PIN_RE = re.compile(
    r"(?i)\bpin\b(?:\s+(?:atm|bca|mandiri|seabank|kartu|hp|transaksi|ovo|gopay|dana|bank|debit|kredit)){0,3}\s*[:=\-]?\s*\d{4,8}\b"
)
_OTP_RE = re.compile(r"(?i)\botp\b\s*[:=\-]?\s*\d{4,8}\b")
_TOKEN_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9]{16,}|AIza[0-9A-Za-z\-_]{20,}|ghp_[A-Za-z0-9]{20,}|\d{8,10}:[A-Za-z0-9_-]{30,})\b"
)
_BANK_ACC_RE = re.compile(
    r"(?i)\b(?:no\.?\s*rek(?:ening)?|norek|rekening|account\s+number)\b[^\n\d]{0,15}\d{10,16}\b"
)
_CARD_CAND_RE = re.compile(r"\b(?:\d[ -]?){13,19}\b")


def _luhn_ok(digits: str) -> bool:
    total = 0
    for idx, ch in enumerate(reversed(digits)):
        d = int(ch)
        if idx % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def detect_secret(text: str) -> str | None:
    """Kembalikan alasan singkat kalau teks terindikasi mengandung rahasia; None jika aman."""
    if not text:
        return None
    if _TOKEN_RE.search(text):
        return "API key/token"
    if _PASSWORD_RE.search(text):
        return "password/kata sandi"
    if _PIN_RE.search(text):
        return "PIN"
    if _OTP_RE.search(text):
        return "OTP"
    if _BANK_ACC_RE.search(text):
        return "nomor rekening lengkap"
    for m in _CARD_CAND_RE.finditer(text):
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and _luhn_ok(digits):
            return "nomor kartu"
    return None
