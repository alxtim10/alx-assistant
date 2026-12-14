"""REST API Google Calendar (/api/calendar/*) — wajib session dashboard."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth.service import get_db
from app.modules.calendar import service as svc
from app.modules.calendar.client import CalendarError
from app.modules.calendar.crypto import CalendarCryptoError
from app.modules.finance.fmt import TZ

router = APIRouter(prefix="/calendar", tags=["calendar"])


def _now() -> datetime:
    return datetime.now(TZ)


@router.get("/status")
async def calendar_status_api(
    request: Request, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    settings = request.app.state.settings
    conn = await svc.get_connection(session)
    configured = bool(
        getattr(settings, "google_client_id", None)
        and getattr(settings, "google_client_secret", None)
        and getattr(settings, "calendar_token_key", None)
    )
    return {
        "configured": configured,
        "connected": conn is not None and conn.status == "connected",
        "status": conn.status if conn else "disconnected",
        "calendar_id": conn.calendar_id if conn else None,
        "account_email": conn.account_email if conn else None,
        "sync_installments": conn.sync_installments if conn else True,
        "last_error": conn.last_error if conn else None,
        "connected_at": conn.connected_at.isoformat() if conn and conn.connected_at else None,
        "redirect_uri": settings.google_redirect_uri,
    }


@router.post("/oauth/start")
async def oauth_start_api(
    request: Request, session: AsyncSession = Depends(get_db)
) -> dict[str, str]:
    settings = request.app.state.settings
    if not getattr(settings, "calendar_token_key", None):
        raise HTTPException(status_code=503, detail="CALENDAR_TOKEN_KEY belum dikonfigurasi")
    try:
        cli = svc.resolve_client(settings)
    except CalendarError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None

    state = await svc.create_oauth_state(session, _now())
    await session.commit()
    return {"auth_url": cli.build_auth_url(state), "state": state}


@router.get("/oauth/callback")
async def oauth_callback_api(
    request: Request,
    code: str | None = Query(None),
    state: str | None = Query(None),
    error: str | None = Query(None),
    session: AsyncSession = Depends(get_db),
):
    if error:
        raise HTTPException(status_code=400, detail=f"OAuth Google ditolak: {error}")
    now = _now()
    if not state or not await svc.consume_oauth_state(session, state, now):
        await session.commit()
        raise HTTPException(status_code=400, detail="State OAuth tidak valid atau sudah kadaluarsa")
    if not code:
        raise HTTPException(status_code=400, detail="Kode otorisasi Google tidak ditemukan")

    settings = request.app.state.settings
    try:
        cli = svc.resolve_client(settings)
        token_data = await cli.exchange_code(code)
    except CalendarError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None

    refresh_token = token_data.get("refresh_token")
    if not refresh_token:
        existing = await svc.get_connection(session)
        if existing is None:
            raise HTTPException(
                status_code=400,
                detail="Google tidak mengembalikan refresh_token. Putuskan akses app di akun Google lalu coba lagi.",
            )
    else:
        try:
            await svc.save_connection(
                session,
                refresh_token=str(refresh_token),
                token_key=getattr(settings, "calendar_token_key", None),
                now=now,
                source="dashboard",
            )
        except CalendarCryptoError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from None

    # Sinkronisasi awal cicilan (best-effort)
    try:
        await svc.sync_installment_events(session, settings, now=now, client=cli)
    except Exception:  # noqa: BLE001
        pass

    await session.commit()
    return RedirectResponse("/system?tab=settings&calendar=connected", status_code=302)


@router.post("/disconnect")
async def disconnect_calendar_api(
    request: Request, session: AsyncSession = Depends(get_db)
) -> dict[str, bool]:
    ok = await svc.disconnect_calendar(
        session, settings=request.app.state.settings, now=_now(), source="dashboard"
    )
    await session.commit()
    return {"ok": ok}


class CalendarSettingsBody(BaseModel):
    sync_installments: bool


@router.patch("/settings")
async def patch_calendar_settings_api(
    body: CalendarSettingsBody, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    try:
        conn = await svc.set_sync_installments(
            session, body.sync_installments, now=_now(), source="dashboard"
        )
        await session.commit()
    except CalendarError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return {"ok": True, "sync_installments": conn.sync_installments}


@router.post("/sync")
async def sync_calendar_now_api(
    request: Request, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    res = await svc.sync_installment_events(
        session, request.app.state.settings, now=_now()
    )
    await session.commit()
    if res.error:
        raise HTTPException(status_code=400, detail=res.error)
    return {"created": res.created, "deleted": res.deleted, "skipped": res.skipped}
