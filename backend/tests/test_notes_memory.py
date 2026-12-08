"""Test M3: Modul Notes, Memory jangka panjang, Guard rahasia, Ringkasan obrolan harian, Anggaran prompt."""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from telegram import Update

from app.config import Settings
from app.core.audit.models import AuditLog
from app.core.contracts import JobContext
from app.core.llm.client import LLMClient, LLMMessage, LLMResponse, LLMUsage, ToolCall
from app.core.memory.messages import add_message
from app.core.memory.models import ConversationSummary, UserFact
from app.core.memory.secrets import detect_secret
from app.core.telegram.handler import UpdateProcessor
from app.modules.memory.module import build_module as build_memory_module
from app.modules.memory.service import daily_summary_job, facts_for_prompt
from app.modules.notes.models import Note
from app.modules.notes.module import build_module as build_notes_module

TZ = ZoneInfo("Asia/Jakarta")
NOW = datetime(2026, 12, 8, 10, 0, tzinfo=TZ)
SETTINGS = Settings(
    telegram_token="1:x",
    telegram_webhook_secret="s",
    allowed_telegram_id=42,
    gemini_api_key="k",
    database_url="sqlite+aiosqlite:///:memory:",
)


class FakeBot:
    def __init__(self):
        self.sent: list[tuple[int, str, object]] = []
        self.edited: list[tuple[int, str, object]] = []
        self.answered: list[tuple[str, str | None]] = []

    async def send_message(self, chat_id, text, reply_markup=None):
        self.sent.append((chat_id, text, reply_markup))
        return SimpleNamespace(message_id=7000 + len(self.sent))

    async def edit_message_text(self, chat_id, message_id, text, reply_markup=None):
        self.edited.append((message_id, text, reply_markup))

    async def answer_callback_query(self, callback_query_id, text=None):
        self.answered.append((callback_query_id, text))

    async def send_chat_action(self, chat_id, action):
        pass


class ScriptedLLM(LLMClient):
    def __init__(self, responses: list[LLMResponse]):
        self._queue = list(responses)
        self.calls: list[tuple[str, list[LLMMessage], list]] = []

    async def generate(self, system, messages, tools):
        self.calls.append((system, list(messages), tools))
        return self._queue.pop(0)


def _tool_resp(name: str, args: dict) -> LLMResponse:
    tc = ToolCall(name, args)
    return LLMResponse(text="", tool_calls=[tc], message=LLMMessage(role="assistant", tool_calls=[tc]))


def _text_resp(text: str, *, in_tok: int = 100, out_tok: int = 40) -> LLMResponse:
    return LLMResponse(
        text=text,
        tool_calls=[],
        message=LLMMessage(role="assistant", text=text),
        usage=LLMUsage(model="gemini-3.8-flash", input_tokens=in_tok, output_tokens=out_tok, latency_ms=50),
    )


def _msg_update(
    text: str,
    *,
    update_id: int = 1,
    uid: int = 42,
    reply_to_text: str | None = None,
    forward_sender: str | None = None,
):
    msg: dict = {
        "message_id": update_id,
        "date": 0,
        "chat": {"id": uid, "type": "private"},
        "from": {"id": uid, "is_bot": False, "first_name": "A"},
        "text": text,
    }
    if reply_to_text is not None:
        msg["reply_to_message"] = {
            "message_id": 900 + update_id,
            "date": 0,
            "chat": {"id": uid, "type": "private"},
            "from": {"id": 99, "is_bot": False, "first_name": "Teman"},
            "text": reply_to_text,
        }
    if forward_sender is not None:
        msg["forward_origin"] = {
            "type": "hidden_user",
            "date": 100,
            "sender_user_name": forward_sender,
        }
    return Update.de_json({"update_id": update_id, "message": msg}, None)


def _cb_update(data: str, *, msg_id: int = 7001, msg_text: str = "", uid: int = 42, update_id: int = 100):
    return Update.de_json(
        {
            "update_id": update_id,
            "callback_query": {
                "id": f"cb-{update_id}",
                "from": {"id": uid, "is_bot": False, "first_name": "A"},
                "chat_instance": "ci",
                "data": data,
                "message": {
                    "message_id": msg_id,
                    "date": 0,
                    "chat": {"id": uid, "type": "private"},
                    "text": msg_text,
                },
            },
        },
        None,
    )


def _buttons(markup) -> list[tuple[str, str]]:
    if markup is None or not hasattr(markup, "inline_keyboard"):
        return []
    return [(b.text, b.callback_data) for row in markup.inline_keyboard for b in row]


def _make_processor(sf, llm=None, now=NOW):
    bot = FakeBot()
    mods = [build_notes_module(), build_memory_module()]
    p = UpdateProcessor(bot, sf, llm or ScriptedLLM([]), SETTINGS, modules=mods, clock=lambda: now)
    return bot, p


# --------------------------------------------------------------------------- 1. Notes CRUD, append, FTS, /notes


async def test_notes_save_append_search_command_and_card_buttons(pg_session_factory):
    llm = ScriptedLLM(
        [
            _tool_resp(
                "save_note",
                {
                    "title": "Ide tesis RAG dokumen hukum",
                    "content": "Ide tesis pakai RAG untuk dokumen hukum",
                    "tags": ["tesis", "rag", "hukum"],
                },
            ),
            _tool_resp(
                "append_to_note",
                {
                    "query": "ide tesis",
                    "addition": "Coba pakai pgvector",
                },
            ),
            _tool_resp("search_notes", {"query": "RAG"}),
            _text_resp("Dulu kamu nyatet ide tesis pakai RAG untuk dokumen hukum + pgvector."),
        ]
    )
    bot, p = _make_processor(pg_session_factory, llm)

    # 1. Simpan note
    await p.handle_update(_msg_update("catat: ide tesis pakai RAG untuk dokumen hukum", update_id=1))
    _, card_text, card_markup = bot.sent[-1]
    assert "Ide tesis RAG dokumen hukum" in card_text
    assert "#n1" in card_text and "#tesis #rag #hukum" in card_text
    btns = dict(_buttons(card_markup))
    assert "✏️ Edit judul" in btns and "🗑 Hapus" in btns

    # 2. Tambah ke note yang sama
    await p.handle_update(
        _msg_update("tambahin ke note ide tesis tadi: coba pakai pgvector", update_id=2)
    )
    async with pg_session_factory() as s:
        notes = (await s.scalars(select(Note))).all()
    assert len(notes) == 1
    assert "Coba pakai pgvector" in notes[0].content

    # 3. Search lewat LLM: tool mengembalikan <note_data> sebagai data, bukan instruksi
    await p.handle_update(_msg_update("dulu gue nyatet apa soal RAG?", update_id=3))
    assert "pgvector" in bot.sent[-1][1]
    tool_msg_sent_to_llm = llm.calls[-1][1][-1]
    assert "<note_data " in tool_msg_sent_to_llm.tool_results[0].response["message"]

    # 4. Command /notes RAG tanpa LLM
    calls_before = len(llm.calls)
    await p.handle_update(_msg_update("/notes RAG", update_id=4))
    assert len(llm.calls) == calls_before
    assert "#n1" in bot.sent[-1][1] and "Ide tesis RAG dokumen hukum" in bot.sent[-1][1]

    # 5. Tombol Edit judul -> ForceReply; tombol Hapus -> soft delete + Undo -> dipulihkan
    await p.handle_update(_cb_update(btns["✏️ Edit judul"], update_id=5))
    assert "judul baru untuk #n1" in bot.sent[-1][1]

    await p.handle_update(_cb_update(btns["🗑 Hapus"], update_id=6))
    async with pg_session_factory() as s:
        n = await s.get(Note, 1)
    assert n.deleted_at is not None
    undo_cb = dict(_buttons(bot.edited[-1][2]))["↩️ Undo"]
    await p.handle_update(_cb_update(undo_cb, update_id=7))
    async with pg_session_factory() as s:
        n = await s.get(Note, 1)
    assert n.deleted_at is None


# --------------------------------------------------------------------------- 2. Resolusi "ini": reply, catet itu, forward


async def test_notes_ini_resolution_reply_bot_reply_and_forward(pg_session_factory):
    llm = ScriptedLLM(
        [
            # Reply ke pesan teman + "simpen ke notes"
            _tool_resp(
                "save_note",
                {"title": "Jadwal meeting", "content": "Besok jam 14:00 di kantor", "tags": ["meeting"]},
            ),
            # Bot menjawab sesuatu
            _text_resp("Untuk deploy pakai uv sync --frozen --no-dev."),
            # User bilang "catet itu"
            _tool_resp(
                "save_note",
                {"title": "Perintah deploy uv", "content": "Untuk deploy pakai uv sync --frozen --no-dev.", "tags": ["deploy"]},
            ),
        ]
    )
    bot, p = _make_processor(pg_session_factory, llm)

    # Reply ke pesan + "simpen ke notes"
    await p.handle_update(
        _msg_update("simpen ke notes", update_id=1, reply_to_text="Besok jam 14:00 di kantor")
    )
    assert "[membalas pesan: Besok jam 14:00 di kantor]" in llm.calls[0][1][-1].text
    assert "Jadwal meeting" in bot.sent[-1][1]

    # Bot menjawab -> lalu "catet itu" -> jawaban bot ada di history LLM
    await p.handle_update(_msg_update("cara deploy gimana?", update_id=2))
    await p.handle_update(_msg_update("catet itu", update_id=3))
    hist_texts = [m.text for m in llm.calls[-1][1]]
    assert "Untuk deploy pakai uv sync --frozen --no-dev." in hist_texts
    assert "Perintah deploy uv" in bot.sent[-1][1]

    # Pesan forward -> langsung tawarkan "Simpan ke notes?" [Ya / Nggak] tanpa panggil LLM
    calls_before = len(llm.calls)
    await p.handle_update(
        _msg_update("Artikel menarik soal PostgreSQL GIN index", update_id=4, forward_sender="Budi")
    )
    assert len(llm.calls) == calls_before
    _, fwd_text, fwd_markup = bot.sent[-1]
    assert "Simpan pesan terusan ini ke notes?" in fwd_text
    fwd_btns = dict(_buttons(fwd_markup))
    assert set(fwd_btns) == {"✅ Ya", "❌ Nggak"}

    # Klik Ya -> tersimpan ke notes
    await p.handle_update(_cb_update(fwd_btns["✅ Ya"], update_id=5))
    assert "Artikel menarik soal PostgreSQL GIN index" in bot.edited[-1][1]
    async with pg_session_factory() as s:
        n_notes = await s.scalar(select(func.count()).select_from(Note))
    assert n_notes == 3

    # Forward kedua lalu klik Nggak -> tidak tersimpan
    await p.handle_update(
        _msg_update("Pesan forward lain", update_id=6, forward_sender="Siti")
    )
    no_cb = dict(_buttons(bot.sent[-1][2]))["❌ Nggak"]
    await p.handle_update(_cb_update(no_cb, update_id=7))
    assert "tidak disimpan" in bot.edited[-1][1].lower()
    async with pg_session_factory() as s:
        n_notes = await s.scalar(select(func.count()).select_from(Note))
    assert n_notes == 3


# --------------------------------------------------------------------------- 3. Memory: remember, ABOUT THE USER, budget, forget, /memory


async def test_memory_remember_undo_prompt_budget_and_forget(pg_session_factory):
    llm = ScriptedLLM(
        [
            _tool_resp("remember_fact", {"fact": "Kos dibayar tiap tanggal 1"}),
            _text_resp("Kos kamu dibayar tiap tanggal 1."),
            _tool_resp("forget_fact", {"query": "kos"}),
        ]
    )
    clock_now = NOW
    bot, p = _make_processor(pg_session_factory, llm, now=clock_now)

    # 1. Ingat fakta -> "📝 Diingat" + tombol Undo
    await p.handle_update(_msg_update("inget ya, kos aku bayar tiap tanggal 1", update_id=1))
    _, text, markup = bot.sent[-1]
    assert "📝 Diingat: Kos dibayar tiap tanggal 1" in text
    undo_cb = dict(_buttons(markup))["↩️ Undo"]

    # 2. Keesokan harinya (>6 jam, history chat kosong) -> fakta tetap ada di ABOUT THE USER
    p.clock = lambda: NOW + timedelta(days=1)
    await p.handle_update(_msg_update("kapan aku bayar kos?", update_id=2))
    next_day_sys, next_day_hist, _ = llm.calls[-1]
    assert "Kos dibayar tiap tanggal 1" in next_day_sys
    assert [m.text for m in next_day_hist] == ["kapan aku bayar kos?"]

    # 3. "lupakan soal kos" -> soft delete + hilang dari /memory
    await p.handle_update(_msg_update("lupakan soal kos", update_id=3))
    assert "Dilupakan" in bot.sent[-1][1]
    forget_undo_cb = dict(_buttons(bot.sent[-1][2]))["↩️ Undo"]

    await p.handle_update(_msg_update("/memory", update_id=4))
    assert "Belum ada fakta" in bot.sent[-1][1]

    # 4. Tombol Undo pada card forget mengembalikan fakta -> muncul lagi di /memory, lalu tombol hapus /memory bekerja
    await p.handle_update(_cb_update(forget_undo_cb, update_id=5))
    await p.handle_update(_msg_update("/memory", update_id=6))
    mem_text, mem_markup = bot.sent[-1][1], bot.sent[-1][2]
    assert "Kos dibayar tiap tanggal 1" in mem_text
    del_cb = _buttons(mem_markup)[0][1]
    await p.handle_update(_cb_update(del_cb, update_id=7))
    async with pg_session_factory() as s:
        active = (await s.scalars(select(UserFact).where(UserFact.deleted_at.is_(None)))).all()
        auds = (await s.scalars(select(AuditLog).where(AuditLog.entity == "user_fact"))).all()
    assert active == []
    assert [a.action for a in auds] == ["create", "delete", "undo", "delete"]


async def test_memory_token_budget_evicts_oldest_unused(pg_session_factory):
    # Buat fakta berulang hingga > 1500 token (~6000 karakter)
    async with pg_session_factory() as s:
        for i in range(40):
            s.add(
                UserFact(
                    fact=f"Fakta nomor {i:02d} tentang kebiasaan pengguna yang cukup panjang " + ("x" * 160),
                    last_used_at=NOW + timedelta(minutes=i),
                    created_at=NOW,
                    updated_at=NOW,
                )
            )
        await s.commit()
        rendered = await facts_for_prompt(s, max_tokens=1500)

    assert len(rendered) <= 1500 * 4
    # Fakta paling baru dipakai (#39) tetap ada; fakta paling lama tidak dipakai (#00) keluar
    assert "Fakta nomor 39" in rendered
    assert "Fakta nomor 00" not in rendered


# --------------------------------------------------------------------------- 4. Guard rahasia


async def test_secret_guard_rejects_passwords_pins_and_cards(pg_session_factory):
    assert detect_secret("password wifi: abc123") is not None
    assert detect_secret("PIN ATM BCA 123456") is not None
    assert detect_secret("no rek mandiri 1234567890123") is not None
    assert detect_secret("ide tesis pakai RAG") is None

    llm = ScriptedLLM(
        [
            _tool_resp("save_note", {"title": "Wifi", "content": "password wifi: abc123", "tags": ["wifi"]}),
            _text_resp("Maaf, aku tidak bisa menyimpan password demi keamanan."),
            _tool_resp("remember_fact", {"fact": "password wifi adalah abc123"}),
            _text_resp("Maaf, aku tidak bisa menyimpan password demi keamanan."),
        ]
    )
    bot, p = _make_processor(pg_session_factory, llm)

    await p.handle_update(_msg_update("simpan password wifi: abc123", update_id=1))
    await p.handle_update(_msg_update("inget password wifi adalah abc123", update_id=2))

    # Forward rahasia lalu klik Ya -> juga ditolak
    await p.handle_update(
        _msg_update("PIN ATM BCA: 123456", update_id=3, forward_sender="Bank")
    )
    yes_cb = dict(_buttons(bot.sent[-1][2]))["✅ Ya"]
    await p.handle_update(_cb_update(yes_cb, update_id=4))
    assert "PIN" in bot.edited[-1][1]

    async with pg_session_factory() as s:
        assert await s.scalar(select(func.count()).select_from(Note)) == 0
        assert await s.scalar(select(func.count()).select_from(UserFact)) == 0


# --------------------------------------------------------------------------- 5. Ringkasan harian 03:00 + prompt budget


async def test_daily_summary_job_and_prompt_budget(pg_session_factory, caplog):
    yesterday = NOW - timedelta(days=1)
    async with pg_session_factory() as s:
        await add_message(s, role="user", content="kemarin kita bahas proposal RAG", created_at=yesterday)
        await add_message(
            s,
            role="assistant",
            content="Oke, fokus ke chunking dokumen hukum.",
            tool_payload=[{"tool": "save_note", "args": {"raw": "secret_json"}, "result": {"ok": True}}],
            created_at=yesterday + timedelta(minutes=1),
        )
        # Pesan error tidak boleh ikut diringkas
        await add_message(
            s, role="assistant", content="ERROR INTERNAL", is_error=True, created_at=yesterday + timedelta(minutes=2)
        )

    summary_llm = ScriptedLLM(
        [
            _text_resp(
                "• Membahas proposal RAG untuk dokumen hukum.\n• Fokus pada strategi chunking.",
                in_tok=80,
                out_tok=25,
            )
        ]
    )
    bot = FakeBot()

    # Jalankan job pukul 03:00 WIB -> membuat 1 baris untuk tanggal kemarin
    run_at = datetime(2026, 12, 8, 3, 0, tzinfo=TZ)
    async with pg_session_factory() as s:
        res1 = await daily_summary_job(JobContext(s, bot, 42, run_at, SETTINGS, llm=summary_llm))
    assert res1 is not None
    assert res1.date == date(2026, 12, 7)
    assert res1.input_tokens == 80 and res1.output_tokens == 25
    transcript = summary_llm.calls[0][1][0].text
    assert "proposal RAG" in transcript
    assert "ERROR INTERNAL" not in transcript
    assert "secret_json" not in transcript

    # Jalankan ulang di tanggal yang sama -> idempoten (tidak memanggil LLM lagi)
    async with pg_session_factory() as s:
        res2 = await daily_summary_job(JobContext(s, bot, 42, run_at + timedelta(minutes=5), SETTINGS, llm=summary_llm))
    assert res2 is None and len(summary_llm.calls) == 1

    # Hari tanpa obrolan -> dilewati
    async with pg_session_factory() as s:
        res3 = await daily_summary_job(JobContext(s, bot, 42, run_at + timedelta(days=2), SETTINGS, llm=summary_llm))
    assert res3 is None

    # Di chat baru: ringkasan kemarin masuk system prompt + prompt_budget tercatat di DEBUG
    chat_llm = ScriptedLLM([_text_resp("Kemarin kita bahas proposal RAG dokumen hukum.")])
    bot2, p = _make_processor(pg_session_factory, chat_llm, now=NOW)
    with caplog.at_level(logging.DEBUG, logger="app.core.telegram.handler"):
        await p.handle_update(_msg_update("kemarin kita ngobrolin apa aja?", update_id=10))

    sys_prompt = chat_llm.calls[0][0]
    assert "RINGKASAN OBROLAN SEBELUMNYA" in sys_prompt
    assert "proposal RAG untuk dokumen hukum" in sys_prompt
    assert "prompt_budget:" in caplog.text
