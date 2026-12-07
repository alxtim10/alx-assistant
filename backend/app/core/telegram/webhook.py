from __future__ import annotations

import hmac
import logging

from fastapi import APIRouter, HTTPException, Request
from telegram import Update

log = logging.getLogger(__name__)
router = APIRouter()

SECRET_HEADER = "X-Telegram-Bot-Api-Secret-Token"


@router.post("/tg/webhook")
async def telegram_webhook(request: Request) -> dict[str, bool]:
    settings = request.app.state.settings
    supplied = request.headers.get(SECRET_HEADER, "")
    # Perbandingan constant-time; header kosong/salah -> 403 sebelum body disentuh
    if not hmac.compare_digest(
        supplied.encode(), settings.telegram_webhook_secret.encode()
    ):
        raise HTTPException(status_code=403, detail="forbidden")

    try:
        data = await request.json()
        update = Update.de_json(data, request.app.state.bot)
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="bad request") from None
    if update is None:
        raise HTTPException(status_code=400, detail="bad request")

    processor = request.app.state.processor
    if hasattr(processor, "enqueue"):
        await processor.enqueue(update, data)
    else:
        processor.submit(update)
    return {"ok": True}
