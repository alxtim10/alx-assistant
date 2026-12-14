from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI
from telegram.ext import Application

from app.config import Settings, get_settings
from app.core import registry
from app.core.auth.router import router as auth_router
from app.core.auth.service import require_auth
from app.core.dashboard_api import router as dashboard_router
from app.core.llm.client import GeminiClient
from app.core.llm.prompt import build_system_prompt_with_budget
from app.core.scheduler.engine import Scheduler
from app.core.telegram.handler import UpdateProcessor
from app.core.telegram.webhook import router as webhook_router
from app.db import make_engine, make_session_factory
from app.modules.memory.service import facts_for_prompt, recent_summaries_for_prompt

TZ = ZoneInfo("Asia/Jakarta")

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
# httpx mencatat URL request di level INFO, dan URL Telegram memuat token bot
for _noisy in ("httpx", "httpcore"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)
log = logging.getLogger("app")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = make_engine(settings.database_url)
        # updater=None: tidak ada polling, update masuk lewat webhook
        tg_app = Application.builder().token(settings.telegram_token).updater(None).build()
        await tg_app.initialize()

        session_factory = make_session_factory(engine)
        app.state.session_factory = session_factory
        llm_client = GeminiClient(
            settings.gemini_api_key,
            settings.gemini_model,
            timeout_seconds=settings.llm_timeout_seconds,
            thinking=settings.gemini_thinking,
        )
        advisor_model = getattr(settings, "gemini_model_advisor", None) or settings.gemini_model
        advisor_llm_client = (
            llm_client
            if advisor_model == settings.gemini_model
            else GeminiClient(
                settings.gemini_api_key,
                advisor_model,
                timeout_seconds=max(45.0, settings.llm_timeout_seconds),
                thinking="default",
            )
        )
        router_model = (getattr(settings, "gemini_model_router", None) or "").strip()
        router_llm_client = (
            GeminiClient(
                settings.gemini_api_key,
                router_model,
                timeout_seconds=getattr(settings, "router_timeout_seconds", 8.0),
                thinking="minimal",
            )
            if router_model and router_model.lower() not in ("off", "none", "false", "disabled")
            else None
        )
        app.state.bot = tg_app.bot
        app.state.bot_username = settings.telegram_bot_username
        if not app.state.bot_username:
            try:
                me = await tg_app.bot.get_me()
                app.state.bot_username = me.username
            except Exception:  # noqa: BLE001
                log.debug("get_me gagal", exc_info=True)
        app.state.processor = UpdateProcessor(
            bot=tg_app.bot,
            session_factory=session_factory,
            llm=llm_client,
            settings=settings,
            advisor_llm=advisor_llm_client,
            router_llm=router_llm_client,
        )
        app.state.scheduler = Scheduler(
            session_factory=session_factory,
            bot=tg_app.bot,
            settings=settings,
            modules=registry.ACTIVE_MODULES,
            llm=llm_client,
            advisor_llm=advisor_llm_client,
        )
        try:
            async with session_factory() as s:
                now = datetime.now(TZ)
                prompts = await registry.collect_dynamic_prompts(s, registry.ACTIVE_MODULES)
                facts = await facts_for_prompt(s)
                summaries = await recent_summaries_for_prompt(s, now=now)
                _, budget = build_system_prompt_with_budget(
                    settings.bot_name,
                    registry.ACTIVE_MODULES,
                    now=now,
                    user_facts=facts,
                    summaries=summaries,
                    prompts=prompts,
                )
                app.state.prompt_tokens_est = budget.system_total
                log.info(
                    "startup prompt budget: ~%d tokens (core=%d modules=%d facts=%d summaries=%d)",
                    budget.system_total,
                    budget.core,
                    budget.modules,
                    budget.facts,
                    budget.summaries,
                )
        except Exception:  # noqa: BLE001
            log.exception("hitung prompt budget startup gagal")
        try:
            await app.state.scheduler.start()
        except Exception:  # noqa: BLE001
            log.exception("scheduler start gagal")

        try:
            recovered = await app.state.processor.recover_pending()
            if recovered:
                log.info("memproses ulang %d update pending", recovered)
        except Exception:  # noqa: BLE001
            log.exception("recover_pending gagal")

        try:
            await tg_app.bot.set_webhook(
                url=settings.webhook_url,
                secret_token=settings.telegram_webhook_secret,
                allowed_updates=["message", "callback_query"],
                drop_pending_updates=False,
            )
            log.info("webhook di-set ke %s", settings.webhook_url)
        except Exception:  # noqa: BLE001
            # Jangan matikan app; /api/health tetap bisa dicek dan systemd log menunjukkan sebabnya
            log.exception("set_webhook gagal")

        try:
            yield
        finally:
            await app.state.scheduler.stop()
            await app.state.processor.drain()
            await tg_app.shutdown()
            await engine.dispose()

    app = FastAPI(title="Personal Assistant", lifespan=lifespan)
    app.state.settings = settings
    app.include_router(webhook_router)
    app.include_router(auth_router)
    app.include_router(dashboard_router, dependencies=[Depends(require_auth)])
    for mod in registry.ACTIVE_MODULES:
        app.include_router(mod.api, prefix="/api", dependencies=[Depends(require_auth)])

    @app.get("/api/health")
    @app.get("/health")
    async def health() -> dict[str, object]:
        sched = getattr(app.state, "scheduler", None)
        if sched is None:
            return {"status": "ok"}
        return {
            "status": "ok",
            "scheduler_last_tick": sched.last_tick_at.isoformat() if sched.last_tick_at else None,
            "scheduler_stale": sched.is_stale(),
            "prompt_tokens_est": getattr(app.state, "prompt_tokens_est", None),
        }

    return app


def _build() -> FastAPI:
    return create_app()


# uvicorn app.main:app  (dijalankan dengan 1 worker)
app = _build()
