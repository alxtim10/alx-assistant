"""Test M4 (Dashboard v1): Telegram Login HMAC, session/CSRF, Overview, Finance, Memory, Cicilan, Gemini Cost."""
from __future__ import annotations

import hashlib
import hmac
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import select

from app.config import Settings
from app.core.audit.models import AuditLog
from app.core.auth.service import CSRF_HEADER, clear_rate_limits
from app.core.memory.messages import add_message
from app.core.memory.models import UserFact
from app.core.scheduler.engine import Scheduler
from app.main import create_app
from app.modules.finance import service as fin_svc
from app.modules.finance.models import Category, MerchantRule, Transaction
from app.modules.memory.service import facts_for_prompt, remember_fact

TZ = ZoneInfo("Asia/Jakarta")
NOW = datetime(2026, 12, 8, 14, 0, tzinfo=TZ)
BOT_TOKEN = "123456:TEST_BOT_TOKEN"
SESSION_SECRET = "test-session-secret-0123456789abcdef"


def _make_settings() -> Settings:
    return Settings(
        telegram_token=BOT_TOKEN,
        telegram_webhook_secret="wh-secret",
        allowed_telegram_id=42,
        gemini_api_key="gem-key",
        database_url="sqlite+aiosqlite:///:memory:",
        session_secret=SESSION_SECRET,
        telegram_bot_username="xander_test_bot",
    )


def _sign_telegram_payload(data: dict, bot_token: str = BOT_TOKEN) -> dict:
    payload = dict(data)
    items = [f"{k}={v}" for k, v in sorted(payload.items()) if v is not None]
    dcs = "\n".join(items)
    key = hashlib.sha256(bot_token.encode("utf-8")).digest()
    payload["hash"] = hmac.new(key, dcs.encode("utf-8"), hashlib.sha256).hexdigest()
    return payload


def _make_app(sf):
    clear_rate_limits()
    settings = _make_settings()
    app = create_app(settings)
    app.state.session_factory = sf
    app.state.bot_username = "xander_test_bot"
    app.state.prompt_tokens_est = 1234
    app.state.scheduler = Scheduler(sf, None, settings, [], clock=lambda: NOW)
    app.state.scheduler.last_tick_at = NOW
    return app


async def _login_client(client: httpx.AsyncClient, *, uid: int = 42, auth_date: int | None = None, tamper: bool = False):
    payload = _sign_telegram_payload(
        {
            "id": uid,
            "first_name": "Alex",
            "username": "alxtim",
            "auth_date": auth_date or int(time.time()),
        }
    )
    if tamper:
        payload["hash"] = "0" * 64
    return await client.post(
        "/api/auth/telegram",
        json=payload,
        headers={"X-Forwarded-Proto": "https"},
    )


# --------------------------------------------------------------------------- 1. Auth, 401, CSRF, Rate Limit


async def test_auth_csrf_and_rate_limit(seeded_pg):
    app = _make_app(seeded_pg)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://assistant.alxtim.my.id"
    ) as client:
        # /api/health & /api/auth/config publik
        assert (await client.get("/api/health")).status_code == 200
        cfg = await client.get("/api/auth/config")
        assert cfg.status_code == 200 and cfg.json()["bot_username"] == "xander_test_bot"
        assert "TEST_BOT_TOKEN" not in cfg.text

        # Tanpa login -> 401
        assert (await client.get("/api/overview")).status_code == 401
        assert (await client.get("/api/finance/transactions")).status_code == 401

        # Hash salah -> 401
        bad = await _login_client(client, tamper=True)
        assert bad.status_code == 401

        # auth_date > 24 jam -> 401
        old = await _login_client(client, auth_date=int(time.time()) - 90000)
        assert old.status_code == 401

        # User lain -> 403
        other = await _login_client(client, uid=999)
        assert other.status_code == 403

        # Login valid -> set httpOnly, Secure, SameSite=lax + CSRF cookie
        ok = await _login_client(client, uid=42)
        assert ok.status_code == 200 and ok.json()["user_id"] == 42
        set_cookies = ok.headers.get_list("set-cookie")
        sess_hdr = [c for c in set_cookies if c.startswith("assistant_session=")][0]
        assert "HttpOnly" in sess_hdr and "Secure" in sess_hdr and "samesite=lax" in sess_hdr.lower()
        csrf_token = client.cookies.get("assistant_csrf")
        assert csrf_token

        # GET terautentikasi sukses
        me = await client.get("/api/auth/me")
        assert me.status_code == 200 and me.json()["authenticated"] is True

        # POST tanpa header CSRF -> 403
        no_csrf = await client.post("/api/memory/facts", json={"fact": "tes"})
        assert no_csrf.status_code == 403

        # POST dengan header CSRF -> 200
        with_csrf = await client.post(
            "/api/memory/facts",
            json={"fact": "Minum kopi hitam"},
            headers={CSRF_HEADER: csrf_token},
        )
        assert with_csrf.status_code == 200

        # Logout -> sesi terhapus
        lo = await client.post("/api/auth/logout", headers={CSRF_HEADER: csrf_token})
        assert lo.status_code == 200
        assert (await client.get("/api/auth/me")).status_code == 401

        # Rate limit login (5x dalam 5 menit, ke-6 -> 429)
        clear_rate_limits()
        for _ in range(5):
            r = await _login_client(client, tamper=True)
            assert r.status_code == 401
        r6 = await _login_client(client, tamper=True)
        assert r6.status_code == 429


# --------------------------------------------------------------------------- 2. Overview == /balance & Edit Kategori -> /month + merchant_rules


async def test_overview_matches_balance_and_category_edit_updates_month_and_rules(seeded_pg):
    async with seeded_pg() as s:
        await fin_svc.create_transactions(
            s,
            [fin_svc.TxnInput("expense", 25_000, "Mandiri", None, "Food", "Kopi Susu", "Kopi Susu", NOW)],
            now=NOW,
        )
        await s.commit()
        bot_bal = await fin_svc.get_balances(s)
        jajan_cat = await s.scalar(select(Category).where(Category.name == "Jajan"))

    app = _make_app(seeded_pg)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://assistant.alxtim.my.id"
    ) as client:
        await _login_client(client)
        csrf = client.cookies["assistant_csrf"]

        # Overview net_worth, assets, debt persis sama dengan /balance di bot
        ov = (await client.get("/api/overview")).json()
        assert ov["net_worth"] == bot_bal.net_worth
        assert ov["assets"] == bot_bal.assets
        assert ov["debt"] == bot_bal.debt
        assert len(ov["accounts"]) == len(bot_bal.rows)
        assert "payday" in ov and ov["payday"]["day"] >= 1
        assert "net_worth_delta" in ov
        assert len(ov["net_worth_series"]) == 30
        assert "installment_summary" in ov

        # Ubah kategori transaksi lewat dashboard -> /month di bot berubah, merchant_rules & audit_log(source=dashboard)
        txns = (await client.get("/api/finance/transactions")).json()["items"]
        tid = txns[0]["id"]
        upd = await client.patch(
            f"/api/finance/transactions/{tid}",
            json={"category_id": jajan_cat.id},
            headers={CSRF_HEADER: csrf},
        )
        assert upd.status_code == 200
        assert upd.json()["item"]["category_name"] == "Jajan"

    async with seeded_pg() as s:
        month_sum = await fin_svc.summarize(s, "this_cycle", NOW, type="expense")
        rule = await s.scalar(select(MerchantRule).where(MerchantRule.pattern == "kopi susu"))
        aud = await s.scalar(
            select(AuditLog)
            .where(AuditLog.entity == "transaction", AuditLog.action == "update")
            .order_by(AuditLog.id.desc())
            .limit(1)
        )
    assert [g.name for g in month_sum.groups] == ["Jajan"] and month_sum.total == 25_000
    assert rule is not None and rule.category_id == jajan_cat.id
    assert aud is not None and aud.source == "dashboard"


# --------------------------------------------------------------------------- 3. Bulk delete -> Trash -> Restore & Purge


async def test_dashboard_delete_trash_restore_and_fact_delete(seeded_pg):
    async with seeded_pg() as s:
        batch = await fin_svc.create_transactions(
            s,
            [fin_svc.TxnInput("expense", 30_000, "Mandiri", None, "Food", "Bakmi", None, NOW)],
            now=NOW,
        )
        tid = batch.txns[0].id
        fact, _ = await remember_fact(s, fact="Alergi udang", now=NOW)
        await s.commit()

    app = _make_app(seeded_pg)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://assistant.alxtim.my.id"
    ) as client:
        await _login_client(client)
        csrf = client.cookies["assistant_csrf"]

        # Hapus transaksi ke Trash -> muncul di Trash -> Restore -> kembali
        await client.post(
            "/api/finance/transactions/bulk-delete",
            json={"txn_ids": [tid]},
            headers={CSRF_HEADER: csrf},
        )
        trash = (await client.get("/api/system/trash")).json()["items"]
        assert any(i["entity"] == "transaction" and i["id"] == tid for i in trash)

        await client.post(
            f"/api/system/trash/transaction/{tid}/restore",
            headers={CSRF_HEADER: csrf},
        )
        txns = (await client.get("/api/finance/transactions")).json()["items"]
        assert any(t["id"] == tid for t in txns)

        # Hapus fakta di Memory -> bot tidak lagi mengetahuinya di system prompt
        await client.delete(f"/api/memory/facts/{fact.id}", headers={CSRF_HEADER: csrf})

    async with seeded_pg() as s:
        prompt_facts = await facts_for_prompt(s)
        row = await s.get(UserFact, fact.id)
    assert "Alergi udang" not in prompt_facts
    assert row.deleted_at is not None


# --------------------------------------------------------------------------- 4. Cicilan == /cicilan, Biaya Gemini, Settings & Health


async def test_installments_gemini_cost_and_settings_health(seeded_pg):
    async with seeded_pg() as s:
        await add_message(
            s,
            role="assistant",
            content="Dicatat.",
            model="gemini-3.8-flash",
            input_tokens=1000,
            output_tokens=200,
            thinking_tokens=50,
            latency_ms=320,
            created_at=NOW - timedelta(days=1),
        )
        await add_message(
            s,
            role="assistant",
            content="Halo.",
            model="gemini-3.8-flash",
            input_tokens=500,
            output_tokens=100,
            thinking_tokens=0,
            latency_ms=210,
            created_at=NOW,
        )
        bot_views = await fin_svc.list_installments(s)
        bot_proj = fin_svc.installment_projection(bot_views)

    app = _make_app(seeded_pg)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://assistant.alxtim.my.id"
    ) as client:
        await _login_client(client)
        csrf = client.cookies["assistant_csrf"]

        # Cicilan: 4 plan dan proyeksi sama persis dengan /cicilan
        cic = (await client.get("/api/finance/installments")).json()
        assert len(cic["plans"]) == 4
        assert [(p["month"], p["total"]) for p in cic["projection"]] == [
            (d.strftime("%Y-%m"), amt) for d, amt in bot_proj
        ]

        # Biaya Gemini: 2 hari & 1 siklus, total token akurat
        cost = (await client.get("/api/system/gemini-cost")).json()
        assert cost["totals"]["input_tokens"] == 1500
        assert cost["totals"]["output_tokens"] == 300
        assert cost["totals"]["thinking_tokens"] == 50
        assert len(cost["daily"]) == 2
        assert len(cost["cycles"]) == 1
        assert cost["totals"]["cost_idr"] > 0

        # Settings & Health
        st = (await client.get("/api/system/settings")).json()
        assert st["recap_hour"] == 22
        upd = (
            await client.patch(
                "/api/system/settings",
                json={"recap_hour": 21, "confirm_threshold_idr": 3_000_000},
                headers={CSRF_HEADER: csrf},
            )
        ).json()
        assert upd["recap_hour"] == 21 and upd["confirm_threshold_idr"] == 3_000_000

        hl = (await client.get("/api/system/health")).json()
        assert hl["status"] == "ok" and hl["prompt_tokens_est"] == 1234
