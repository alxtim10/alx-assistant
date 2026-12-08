"""Endpoint autentikasi Telegram Login Widget & manajemen session."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from app.core.auth.service import (
    CSRF_COOKIE,
    SESSION_COOKIE,
    SESSION_TTL_SECONDS,
    check_login_rate_limit,
    is_https_request,
    new_csrf_token,
    require_auth,
    sign_session,
    verify_telegram_login,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


@router.get("/config")
async def auth_config(request: Request) -> dict[str, Any]:
    settings = request.app.state.settings
    bot_username = getattr(request.app.state, "bot_username", None) or settings.telegram_bot_username
    return {
        "bot_username": bot_username,
        "bot_name": settings.bot_name,
    }


@router.post("/telegram")
async def login_telegram(
    payload: dict[str, Any], request: Request, response: Response
) -> dict[str, Any]:
    check_login_rate_limit(_client_ip(request))
    settings = request.app.state.settings
    if not settings.session_secret:
        raise HTTPException(status_code=503, detail="SESSION_SECRET belum dikonfigurasi")

    uid = verify_telegram_login(payload, settings.telegram_token)
    if uid != settings.allowed_telegram_id:
        raise HTTPException(status_code=403, detail="Akun Telegram tidak diizinkan")

    session_val = sign_session(uid, settings.session_secret)
    csrf_val = new_csrf_token()
    secure = is_https_request(request)

    response.set_cookie(
        key=SESSION_COOKIE,
        value=session_val,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        secure=secure,
        samesite="lax",
        path="/",
    )
    response.set_cookie(
        key=CSRF_COOKIE,
        value=csrf_val,
        max_age=SESSION_TTL_SECONDS,
        httponly=False,
        secure=secure,
        samesite="lax",
        path="/",
    )
    return {"ok": True, "user_id": uid}


@router.get("/me")
async def auth_me(request: Request, uid: int = Depends(require_auth)) -> dict[str, Any]:
    settings = request.app.state.settings
    return {"authenticated": True, "user_id": uid, "bot_name": settings.bot_name}


@router.post("/logout")
async def logout(
    request: Request, response: Response, _uid: int = Depends(require_auth)
) -> dict[str, bool]:
    secure = is_https_request(request)
    response.delete_cookie(SESSION_COOKIE, path="/", samesite="lax", secure=secure)
    response.delete_cookie(CSRF_COOKIE, path="/", samesite="lax", secure=secure)
    return {"ok": True}
