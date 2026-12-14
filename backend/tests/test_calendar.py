"""Test M7 (Google Calendar): enkripsi Fernet, OAuth state/session, disconnect/revoke,
tools CRUD + konfirmasi hapus + free slots, /agenda, agenda pagi 07:30, dan sinkronisasi cicilan idempoten."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
from cryptography.fernet import Fernet
from sqlalchemy import select

from app.core.confirmations import service as confirmations_service
from app.core.contracts import CallbackContext, CommandContext, JobContext, ToolContext
from app.modules.calendar import commands as cal_cmd
from app.modules.calendar import jobs as cal_jobs
from app.modules.calendar import service as cal_svc
from app.modules.calendar import tools as cal_tools
from app.modules.calendar.client import CalendarAuthError, CalendarClient, CalendarEvent
from app.modules.calendar.crypto import CalendarCryptoError, decrypt_token, encrypt_token
from app.modules.calendar.models import CalendarConnection
from app.modules.finance import m6
from app.modules.finance.models import InstallmentPlan, InstallmentSchedule
from app.modules.reminders import service as rem_svc
from tests.test_dashboard_api import _login_client, _make_app, _make_settings

TZ = ZoneInfo("Asia/Jakarta")
NOW = datetime(2026, 12, 14, 10, 0, tzinfo=TZ)
TEST_FERNET_KEY = Fernet.generate_key().decode("ascii")


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_message(self, *, chat_id: int, text: str, reply_markup=None) -> None:
        self.sent.append({"chat_id": chat_id, "text": text, "reply_markup": reply_markup})


class MockGoogleCalendarClient(CalendarClient):
    def __init__(self) -> None:
        self.events: dict[str, CalendarEvent] = {}
        self.seq = 0
        self.revoked_tokens: list[str] = []
        self.fail_refresh_invalid_grant: bool = False
        self.deleted_ids: list[str] = []

    def build_auth_url(self, state: str) -> str:
        return f"https://accounts.google.com/o/oauth2/v2/auth?state={state}&scope=calendar.events"

    async def exchange_code(self, code: str) -> dict:
        return {"refresh_token": f"refresh-for-{code}", "access_token": "acc-1"}

    async def refresh_access_token(self, refresh_token: str) -> str:
        if self.fail_refresh_invalid_grant:
            raise CalendarAuthError("invalid_grant")
        return f"access-{refresh_token}"

    async def revoke_token(self, token: str) -> None:
        self.revoked_tokens.append(token)

    async def list_events(
        self, access_token: str, time_min: datetime, time_max: datetime, calendar_id: str = "primary"
    ) -> list[CalendarEvent]:
        out: list[CalendarEvent] = []
        for ev in self.events.values():
            if ev.all_day:
                d = date.fromisoformat(ev.start[:10])
                if time_min.date() <= d < time_max.date() + timedelta(days=1):
                    out.append(ev)
            else:
                s = datetime.fromisoformat(ev.start)
                e = datetime.fromisoformat(ev.end)
                if e > time_min and s < time_max:
                    out.append(ev)
        out.sort(key=lambda x: x.start)
        return out

    async def create_event(
        self, access_token: str, payload: dict, calendar_id: str = "primary"
    ) -> CalendarEvent:
        self.seq += 1
        eid = f"gcal-{self.seq}"
        st = payload["start"]
        en = payload["end"]
        all_day = "date" in st
        ev = CalendarEvent(
            id=eid,
            summary=payload["summary"],
            start=st.get("dateTime") or st.get("date"),
            end=en.get("dateTime") or en.get("date"),
            all_day=all_day,
            location=payload.get("location"),
            description=payload.get("description"),
            extended_private=(payload.get("extendedProperties") or {}).get("private") or {},
        )
        self.events[eid] = ev
        return ev

    async def update_event(
        self, access_token: str, event_id: str, payload: dict, calendar_id: str = "primary"
    ) -> CalendarEvent:
        ev = self.events[event_id]
        if "summary" in payload:
            ev.summary = payload["summary"]
        if "start" in payload:
            ev.start = payload["start"].get("dateTime") or payload["start"].get("date")
        if "end" in payload:
            ev.end = payload["end"].get("dateTime") or payload["end"].get("date")
        if "location" in payload:
            ev.location = payload["location"]
        if "description" in payload:
            ev.description = payload["description"]
        return ev

    async def delete_event(
        self, access_token: str, event_id: str, calendar_id: str = "primary"
    ) -> None:
        self.deleted_ids.append(event_id)
        self.events.pop(event_id, None)


def _cal_settings():
    s = _make_settings()
    s.google_client_id = "test-client-id"
    s.google_client_secret = "test-client-secret"
    s.calendar_token_key = TEST_FERNET_KEY
    return s


def _make_cal_app(sf):
    app = _make_app(sf)
    app.state.settings.google_client_id = "test-client-id"
    app.state.settings.google_client_secret = "test-client-secret"
    app.state.settings.calendar_token_key = TEST_FERNET_KEY
    return app


# --------------------------------------------------------------------------- 1. Fernet Encryption


def test_m7_fernet_token_encryption():
    secret = "1//0gTEST-REFRESH-TOKEN"
    enc = encrypt_token(secret, TEST_FERNET_KEY)
    assert secret not in enc
    assert decrypt_token(enc, TEST_FERNET_KEY) == secret

    other_key = Fernet.generate_key().decode("ascii")
    try:
        decrypt_token(enc, other_key)
        assert False, "harus gagal dengan kunci berbeda"
    except CalendarCryptoError:
        pass


# --------------------------------------------------------------------------- 2. OAuth State, Session & Disconnect


async def test_m7_oauth_flow_state_encryption_and_disconnect(seeded_pg):
    mock_cli = MockGoogleCalendarClient()
    cal_svc.set_client_override(mock_cli)
    try:
        app = _make_cal_app(seeded_pg)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="https://assistant.alxtim.my.id",
            follow_redirects=False,
        ) as client:
            # Tanpa session dashboard -> 401
            assert (await client.get("/api/calendar/status")).status_code == 401
            assert (await client.get("/api/calendar/oauth/callback?code=abc&state=xyz")).status_code == 401

            await _login_client(client)
            csrf = client.cookies["assistant_csrf"]

            # Mulai OAuth -> dapat auth_url + state
            start_res = await client.post("/api/calendar/oauth/start", headers={"X-CSRF-Token": csrf})
            assert start_res.status_code == 200
            state = start_res.json()["state"]
            assert "calendar.events" in start_res.json()["auth_url"]

            # State salah ditolak 400
            bad_cb = await client.get("/api/calendar/oauth/callback?code=abc&state=wrong-state")
            assert bad_cb.status_code == 400

            # Callback dengan state valid -> 302 redirect & token tersimpan terenkripsi
            ok_cb = await client.get(f"/api/calendar/oauth/callback?code=auth-code-1&state={state}")
            assert ok_cb.status_code == 302
            assert "calendar=connected" in ok_cb.headers["location"]

            # Replay state yang sama ditolak 400 (sekali pakai)
            replay = await client.get(f"/api/calendar/oauth/callback?code=abc&state={state}")
            assert replay.status_code == 400

            # Status terhubung
            st = (await client.get("/api/calendar/status")).json()
            assert st["connected"] is True and st["status"] == "connected"

            # Verifikasi DB menyimpan terenkripsi (bukan plaintext refresh token)
            async with seeded_pg() as s:
                conn = await cal_svc.get_connection(s)
                assert conn is not None
                assert "refresh-for-auth-code-1" not in conn.encrypted_refresh_token
                assert decrypt_token(conn.encrypted_refresh_token, TEST_FERNET_KEY) == "refresh-for-auth-code-1"

            # Putuskan koneksi -> revoke token ke Google & hapus dari DB
            disc = await client.post("/api/calendar/disconnect", headers={"X-CSRF-Token": csrf})
            assert disc.status_code == 200 and disc.json()["ok"] is True
            assert "refresh-for-auth-code-1" in mock_cli.revoked_tokens

            st2 = (await client.get("/api/calendar/status")).json()
            assert st2["connected"] is False
    finally:
        cal_svc.set_client_override(None)


# --------------------------------------------------------------------------- 3. Tools, Free Slots & /agenda


async def test_m7_tools_confirmation_free_slots_and_revoked_handling(seeded_pg, monkeypatch):
    mock_cli = MockGoogleCalendarClient()
    cal_svc.set_client_override(mock_cli)
    settings = _cal_settings()
    monkeypatch.setattr("app.modules.calendar.tools.get_settings", lambda: settings)
    monkeypatch.setattr("app.modules.calendar.commands.get_settings", lambda: settings)
    try:
        async with seeded_pg() as s:
            await cal_svc.save_connection(
                s, refresh_token="tok-1", token_key=TEST_FERNET_KEY, now=NOW
            )
            await s.commit()

            ctx = ToolContext(session=s, now=NOW, chat_id=42, source="telegram")
            # 1. create_event ("bikin meeting sama tim Jumat jam 2", default 1 jam -> 14:00-15:00)
            fri_14 = datetime(2026, 12, 18, 14, 0, tzinfo=TZ)
            c_res = await cal_tools.create_event_tool(
                cal_tools.CreateEventArgs(summary="Meeting sama tim", start_at=fri_14),
                ctx,
            )
            assert c_res.ok and c_res.card is not None
            assert "Meeting sama tim" in c_res.card.text
            assert "14:00–15:00" in c_res.card.text
            assert any("Hapus" in lbl for row in c_res.card.buttons for lbl, _ in row)
            eid = c_res.data["id"]

            # 2. list_events -> terbungkus <<<CALENDAR_DATA>>>
            l_res = await cal_tools.list_events_tool(
                cal_tools.ListEventsArgs(
                    start_at=datetime(2026, 12, 18, 0, 0, tzinfo=TZ),
                    end_at=datetime(2026, 12, 19, 0, 0, tzinfo=TZ),
                ),
                ctx,
            )
            assert l_res.ok and "<<<CALENDAR_DATA>>>" in l_res.message
            assert l_res.data["count"] == 1

            # 3. find_free_slots Jumat sore (13:00-18:00): terpotong meeting 14:00-15:00 -> [13:00-14:00, 15:00-18:00]
            f_res = await cal_tools.find_free_slots_tool(
                cal_tools.FindFreeSlotsArgs(
                    start_at=datetime(2026, 12, 18, 13, 0, tzinfo=TZ),
                    end_at=datetime(2026, 12, 18, 18, 0, tzinfo=TZ),
                    duration_minutes=60,
                ),
                ctx,
            )
            assert f_res.ok and len(f_res.data["slots"]) == 2
            assert "13:00" in f_res.message and "15:00" in f_res.message

            # 4. update_event ("geser ke jam 16")
            u_res = await cal_tools.update_event_tool(
                cal_tools.UpdateEventArgs(
                    event_id=eid, start_at=datetime(2026, 12, 18, 16, 0, tzinfo=TZ)
                ),
                ctx,
            )
            assert u_res.ok and "16:00–17:00" in u_res.card.text

            # 5. delete_event -> destructive! Harus lewat pending confirmation sebelum terhapus
            d_res = await cal_tools.delete_event_tool(
                cal_tools.DeleteEventArgs(event_id=eid, summary="Meeting sama tim"),
                ctx,
            )
            assert d_res.ok and d_res.pending is not None
            assert eid in mock_cli.events  # belum terhapus sebelum konfirmasi!

            pending_row, _ = await confirmations_service.create_pending(s, d_res.pending, NOW)
            await s.commit()
            cfm = await confirmations_service.on_callback(
                CallbackContext(s, NOW, ["ok", pending_row.id.hex], chat_id=42)
            )
            assert cfm.edit is not None and "dihapus" in cfm.edit.text.lower()
            assert eid not in mock_cli.events  # sekarang terhapus!

            # 6. /agenda tanpa LLM
            await cal_svc.create_event(
                s, settings, summary="Standup Pagi", start_dt=datetime(2026, 12, 14, 9, 30, tzinfo=TZ), now=NOW
            )
            await s.commit()
            ag = await cal_cmd.cmd_agenda(CommandContext(s, NOW))
            assert "Standup Pagi" in ag.text

            # 7. Token revoked -> beri tahu hubungkan ulang, TIDAK crash job lain
            mock_cli.fail_refresh_invalid_grant = True
            ag_err = await cal_cmd.cmd_agenda(CommandContext(s, NOW))
            assert "Hubungkan ulang" in ag_err.text
    finally:
        cal_svc.set_client_override(None)


# --------------------------------------------------------------------------- 4. Agenda Pagi 07:30 & Sinkronisasi Cicilan


async def test_m7_morning_agenda_and_idempotent_installment_sync(seeded_pg):
    mock_cli = MockGoogleCalendarClient()
    cal_svc.set_client_override(mock_cli)
    settings = _cal_settings()
    try:
        async with seeded_pg() as s:
            await cal_svc.save_connection(
                s, refresh_token="tok-sync", token_key=TEST_FERNET_KEY, now=NOW
            )
            # Event manual milik user (TIDAK boleh disentuh oleh sinkronisasi cicilan)
            manual_ev = await mock_cli.create_event(
                "acc",
                {
                    "summary": "Acara pribadi user",
                    "start": {"date": "2027-01-11"},
                    "end": {"date": "2027-01-12"},
                },
            )
            await s.commit()

            # 1. Sinkronisasi cicilan -> buat all-day event untuk jadwal unpaid (hanya sekali, idempoten!)
            res1 = await cal_svc.sync_installment_events(s, settings, now=NOW)
            await s.commit()
            assert res1.created > 0 and res1.error is None
            bot_events_1 = [
                e for e in mock_cli.events.values() if e.extended_private.get("source") == cal_svc.INSTALLMENT_SOURCE_TAG
            ]
            assert len(bot_events_1) == res1.created
            assert all(e.all_day and e.summary.startswith("Jatuh tempo:") for e in bot_events_1)

            # Jalankan lagi -> tidak ada event baru (skipped semua, tanpa dobel)
            res2 = await cal_svc.sync_installment_events(s, settings, now=NOW)
            assert res2.created == 0 and res2.skipped == res1.created

            # Tandai satu jadwal lunas -> sync berikutnya menghapus event cicilan tsb saja; event user utuh!
            first_sched = await s.scalar(
                select(InstallmentSchedule).where(InstallmentSchedule.google_event_id.is_not(None)).limit(1)
            )
            assert first_sched is not None
            removed_geid = first_sched.google_event_id
            await m6.pay_installment_schedule(s, first_sched.id, from_account="BCA", now=NOW)
            await s.commit()

            res3 = await cal_svc.sync_installment_events(s, settings, now=NOW)
            await s.commit()
            assert res3.deleted == 1
            assert removed_geid not in mock_cli.events
            assert manual_ev.id in mock_cli.events  # event buatan user tidak pernah tersentuh!

            # 2. Agenda pagi 07:30: gabungkan Hari ini gajian + calendar + tagihan + reminder
            # Uji pada 24 Des 2026 (hari gajian efektif Des!) pukul 07:30
            dec24_morning = datetime(2026, 12, 24, 7, 30, tzinfo=TZ)
            await cal_svc.create_event(
                s,
                settings,
                summary="Meeting Klien",
                start_dt=datetime(2026, 12, 24, 10, 0, tzinfo=TZ),
                now=dec24_morning,
            )
            await rem_svc.create_reminder(
                s,
                title="Bayar internet",
                schedule_type="once",
                run_at=datetime(2026, 12, 24, 13, 0, tzinfo=TZ),
                now=dec24_morning,
            )
            await s.commit()

            bot = FakeBot()
            await cal_jobs.morning_agenda_job(
                JobContext(session=s, bot=bot, chat_id=42, now=dec24_morning, settings=settings)
            )
            assert len(bot.sent) == 1
            msg = bot.sent[0]["text"]
            assert "Hari ini gajian!" in msg
            assert "Meeting Klien" in msg
            assert "Bayar internet" in msg

            # Jika semua kosong (mis. hari biasa tanpa event, tagihan, reminder, bukan gajian) -> tidak kirim pesan
            empty_day = datetime(2026, 12, 16, 7, 30, tzinfo=TZ)
            bot_empty = FakeBot()
            await cal_jobs.morning_agenda_job(
                JobContext(session=s, bot=bot_empty, chat_id=42, now=empty_day, settings=settings)
            )
            assert bot_empty.sent == []
    finally:
        cal_svc.set_client_override(None)
