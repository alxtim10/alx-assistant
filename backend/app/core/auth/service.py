"""Auth Telegram Login Widget, signed httpOnly session cookie, CSRF double-submit, & rate limit."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from collections import defaultdict, deque
from collections.abc import AsyncIterator
from typing import Any

from fastapi import HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

SESSION_COOKIE = "assistant_session"
CSRF_COOKIE = "assistant_csrf"
CSRF_HEADER = "X-CSRF-Token"
SESSION_TTL_SECONDS = 7 * 86400
AUTH_DATE_MAX_AGE = 86400
LOGIN_RATE_LIMIT = 5
LOGIN_RATE_WINDOW = 300.0

_login_attempts: dict[str, deque[float]] = defaultdict(deque)


def clear_rate_limits() -> None:
    _login_attempts.clear()


def check_login_rate_limit(client_ip: str, now_ts: float | None = None) -> None:
    now = time.monotonic() if now_ts is None else now_ts
    q = _login_attempts[client_ip]
    cutoff = now - LOGIN_RATE_WINDOW
    while q and q[0] < cutoff:
        q.popleft()
    if len(q) >= LOGIN_RATE_LIMIT:
        raise HTTPException(
            status_code=429,
            detail="Terlalu banyak percobaan login. Coba lagi beberapa menit lagi.",
        )
    q.append(now)


def verify_telegram_login(
    payload: dict[str, Any], bot_token: str, *, now_ts: int | None = None
) -> int:
    """Verifikasi hash Telegram Login Widget sesuai dokumentasi resmi Telegram.
    Menolak auth_date > 24 jam dan mengembalikan user id Telegram."""
    supplied_hash = payload.get("hash")
    if not isinstance(supplied_hash, str) or not supplied_hash:
        raise HTTPException(status_code=401, detail="Hash Telegram tidak ada")

    try:
        auth_date = int(payload.get("auth_date", 0))
        uid = int(payload.get("id", 0))
    except (TypeError, ValueError):
        raise HTTPException(status_code=401, detail="Payload login tidak valid") from None

    if uid <= 0 or auth_date <= 0:
        raise HTTPException(status_code=401, detail="Payload login tidak valid")

    now = int(time.time()) if now_ts is None else now_ts
    if now - auth_date > AUTH_DATE_MAX_AGE or auth_date - now > 300:
        raise HTTPException(status_code=401, detail="Sesi login Telegram sudah kadaluarsa (>24 jam)")

    items = [
        f"{k}={v}"
        for k, v in sorted(payload.items())
        if k != "hash" and v is not None
    ]
    data_check_string = "\n".join(items)
    secret_key = hashlib.sha256(bot_token.encode("utf-8")).digest()
    expected_hash = hmac.new(
        secret_key, data_check_string.encode("utf-8"), hashlib.sha256
    ).hexdigest()

    if not hmac.compare_digest(expected_hash, supplied_hash.lower()):
        raise HTTPException(status_code=401, detail="Tanda tangan Telegram tidak valid")
    return uid


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64d(txt: str) -> bytes:
    pad = "=" * (-len(txt) % 4)
    return base64.urlsafe_b64decode(txt + pad)


def sign_session(uid: int, secret: str, *, now_ts: int | None = None) -> str:
    now = int(time.time()) if now_ts is None else now_ts
    body = _b64e(
        json.dumps(
            {"uid": uid, "iat": now, "exp": now + SESSION_TTL_SECONDS},
            separators=(",", ":"),
        ).encode("utf-8")
    )
    sig = hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{body}.{sig}"


def verify_session(token: str, secret: str, *, now_ts: int | None = None) -> int | None:
    if not token or not secret or "." not in token:
        return None
    body, sig = token.rsplit(".", 1)
    expected = hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, sig):
        return None
    try:
        data = json.loads(_b64d(body))
        uid = int(data["uid"])
        exp = int(data["exp"])
    except (ValueError, KeyError, TypeError, json.JSONDecodeError):
        return None
    now = int(time.time()) if now_ts is None else now_ts
    if exp <= now:
        return None
    return uid


def new_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def is_https_request(request: Request) -> bool:
    proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    return proto == "https" or request.url.scheme == "https"


def require_auth(request: Request) -> int:
    settings = request.app.state.settings
    secret = settings.session_secret or ""
    if not secret:
        raise HTTPException(status_code=503, detail="SESSION_SECRET belum dikonfigurasi")

    token = request.cookies.get(SESSION_COOKIE, "")
    uid = verify_session(token, secret)
    if uid is None or uid != settings.allowed_telegram_id:
        raise HTTPException(status_code=401, detail="Belum login")

    if request.method in ("POST", "PATCH", "PUT", "DELETE"):
        cookie_csrf = request.cookies.get(CSRF_COOKIE, "")
        header_csrf = request.headers.get(CSRF_HEADER, "")
        if not cookie_csrf or not header_csrf or not hmac.compare_digest(cookie_csrf, header_csrf):
            raise HTTPException(status_code=403, detail="CSRF token tidak valid")

    return uid


async def get_db(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.session_factory() as session:
        yield session
