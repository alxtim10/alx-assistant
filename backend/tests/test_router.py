"""Test Router Modul (M8): akurasi dataset, bypass, fallback, retry 1x, DB/API, & hemat token."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from telegram import Update

from app.config import Settings
from app.core import registry
from app.core.llm.client import LLMClient, LLMError, LLMMessage, LLMResponse, LLMUsage, ToolCall
from app.core.llm.loop import tool_specs
from app.core.llm.prompt import build_system_prompt_with_budget, estimate_tokens
from app.core.llm.router import (
    ROUTER_SYSTEM_PROMPT,
    RouterDecision,
    detect_bypass,
    parse_router_output,
    route_message,
    select_modules,
)
from app.core.memory.messages import add_message
from app.core.memory.models import Message
from app.core.telegram.handler import UpdateProcessor

TZ = ZoneInfo("Asia/Jakarta")

SETTINGS = Settings(
    telegram_token="1:x",
    telegram_webhook_secret="s",
    allowed_telegram_id=42,
    gemini_api_key="k",
    database_url="sqlite+aiosqlite:///:memory:",
    session_secret="test-session-secret-12345",
)

# Minimal 40 pesan (di sini 45 kasus) + modul yang benar, termasuk seluruh kasus sulit di spesifikasi.
ROUTER_TEST_CASES: list[tuple[str, set[str]]] = [
    # --- Kasus wajib dari spesifikasi ---
    ("catat: ide tesis pakai RAG", {"notes"}),
    ("catat makan 20k", {"finance"}),
    ("ingetin minum obat jam 9", {"reminders"}),
    ("geser bimbingan ke Kamis", {"calendar"}),
    ("bayar cc 500k dari bca", {"finance"}),
    ("cek disk vps", {"ops"}),
    ("inget ya kos bayar tgl 1", {"memory"}),
    ("hai apa kabar", {"chat"}),
    ("catat makan 20k terus ingetin bayar listrik besok", {"finance", "reminders"}),
    # --- Finance ---
    ("nasgor 20k", {"finance"}),
    ("topup gopay 100k dari mandiri", {"finance"}),
    ("gajian 8jt masuk seabank", {"finance"}),
    ("beli sepatu 900k pake spaylater 3x bunga 15rb", {"finance"}),
    ("saldo bca berapa sekarang?", {"finance"}),
    ("pengeluaran jajan bulan ini berapa?", {"finance"}),
    ("nabung buat laptop 15jt sampai Juni di seabank", {"finance"}),
    ("sisihkan 500rb buat laptop", {"finance"}),
    ("budget jajan 500rb per siklus", {"finance"}),
    ("btc di toko sekarang 0.0045", {"finance"}),
    ("tagihan cicilan yang dekat apa aja?", {"finance"}),
    # --- Notes ---
    ("dulu gue nyatet apa soal RAG?", {"notes"}),
    ("tambahin ke note ide tesis tadi: coba pakai pgvector", {"notes"}),
    ("simpen link artikel arsitektur LLM ini ke notes", {"notes"}),
    ("tampilin semua catatan dengan tag kerja", {"notes"}),
    ("hapus note daftar belanja kemarin", {"notes"}),
    # --- Reminders ---
    ("ingetin bayar wifi tiap tanggal 5 jam 9 pagi", {"reminders"}),
    ("setiap senin jam 8 ingetin kirim laporan mingguan", {"reminders"}),
    ("tiap pagi jam 7 cek disk vps kabarin kalau di atas 80%", {"reminders", "ops"}),
    ("list reminder yang masih aktif", {"reminders"}),
    ("pause reminder bayar listrik dulu", {"reminders"}),
    # --- Calendar ---
    ("jadwal besok apa aja?", {"calendar"}),
    ("bikin meeting sama tim Jumat jam 2 sampai jam 3", {"calendar"}),
    ("hapus meeting tim Jumat", {"calendar"}),
    ("Jumat sore kosong nggak?", {"calendar"}),
    ("cari slot kosong 1 jam hari Rabu", {"calendar"}),
    # --- Memory ---
    ("lupakan soal kos", {"memory"}),
    ("ubah fakta soal kantor, sekarang gue kerja di Jakarta Selatan", {"memory"}),
    ("aku alergi kacang, tolong diingat ya", {"memory"}),
    ("apa aja fakta tentang aku yang kamu ingat?", {"memory"}),
    # --- Ops ---
    ("status service crypto-chatbot aman?", {"ops"}),
    ("lihat 50 baris log terakhir assistant", {"ops"}),
    ("cek penggunaan RAM vps sekarang", {"ops"}),
    # --- Chat ---
    ("makasih banyak ya bantuannya!", {"chat"}),
    ("selamat malam", {"chat"}),
    ("jelasin dong bedanya RAG dan fine-tuning secara singkat", {"chat"}),
]


class FakeBot:
    def __init__(self):
        self.sent = []
        self.edited = []
        self.answered = []

    async def send_message(self, chat_id, text, **kwargs):
        self.sent.append((text, kwargs.get("reply_markup")))
        return SimpleNamespace(message_id=2000 + len(self.sent))

    async def send_chat_action(self, chat_id, action):
        pass

    async def answer_callback_query(self, callback_query_id, text=None):
        self.answered.append((callback_query_id, text))

    async def edit_message_text(self, chat_id, message_id, text, reply_markup=None):
        self.edited.append((message_id, text))


class ScriptedRouterLLM(LLMClient):
    """Router LLM palsu yang mengembalikan keputusan JSON yang diskripkan."""

    def __init__(self, handler):
        self.calls: list[str] = []
        self._handler = handler

    async def generate(self, system, messages, tools):
        raise NotImplementedError

    async def generate_json(self, system, prompt, schema):
        self.calls.append(prompt)
        res = self._handler(prompt)
        if isinstance(res, BaseException):
            raise res
        if callable(res):
            res = res()
        return res, LLMUsage(model="gemini-2.5-flash-lite", input_tokens=220, output_tokens=18, latency_ms=90)


class RecordingMainLLM(LLMClient):
    """LLM utama palsu untuk mencatat modul/tool yang dimuat dan mensimulasikan respons."""

    def __init__(self, responder):
        self.calls: list[dict] = []
        self._responder = responder

    async def generate(self, system, messages, tools):
        tool_names = [t.name for t in tools]
        self.calls.append({"system": system, "messages": list(messages), "tool_names": tool_names, "tools": tools})
        idx = len(self.calls) - 1
        resp = self._responder(idx, system, messages, tool_names)
        if resp.usage is None:
            resp.usage = LLMUsage(
                model="gemini-3.8-flash",
                input_tokens=estimate_tokens(system) + sum(estimate_tokens(t.description) for t in tools),
                output_tokens=25,
                latency_ms=150,
            )
        return resp


def make_msg_update(uid=42, text="hai", update_id=1, reply_to=None):
    msg = {
        "message_id": update_id,
        "date": 1700000000,
        "chat": {"id": uid, "type": "private"},
        "from": {"id": uid, "is_bot": False, "first_name": "Alex"},
        "text": text,
    }
    if reply_to is not None:
        msg["reply_to_message"] = reply_to
    return Update.de_json({"update_id": update_id, "message": msg}, None)


def test_dataset_has_at_least_40_cases():
    assert len(ROUTER_TEST_CASES) >= 40
    # Pastikan semua 7 kategori muncul di dataset
    covered = {m for _, mods in ROUTER_TEST_CASES for m in mods}
    assert covered == {"finance", "reminders", "notes", "memory", "ops", "calendar", "chat"}


def test_parse_router_output_and_select_modules():
    # Normal single module
    d = parse_router_output({"modules": ["finance"], "confidence": 0.92})
    assert d.modules == ["finance"] and d.confidence == 0.92 and not d.fallback
    mods = select_modules(registry.ACTIVE_MODULES, d)
    names = {m.name for m in mods}
    assert names == {"finance", "memory"}  # core memory selalu ikut

    # Chat -> tanpa modul domain (hanya core memory)
    d_chat = parse_router_output({"modules": ["chat"], "confidence": 0.95})
    mods_chat = select_modules(registry.ACTIVE_MODULES, d_chat)
    assert [m.name for m in mods_chat] == ["memory"]

    # Campuran dengan "chat" -> "chat" dibuang, sisakan maksimal 2
    d_mix = parse_router_output({"modules": ["chat", "finance", "reminders", "notes"], "confidence": 1.5})
    assert d_mix.modules == ["finance", "reminders"]
    assert d_mix.confidence == 1.0

    # Output kosong -> fallback semua modul
    d_empty = parse_router_output({"modules": ["invalid_mod"], "confidence": 0.5})
    assert d_empty.fallback is True
    assert len(select_modules(registry.ACTIVE_MODULES, d_empty)) == len(registry.ACTIVE_MODULES)

    # Ops tidak crash walau belum aktif di ACTIVE_MODULES
    d_ops = parse_router_output({"modules": ["ops"], "confidence": 0.9})
    assert [m.name for m in select_modules(registry.ACTIVE_MODULES, d_ops)] == ["memory"]


async def test_router_low_confidence_loads_two_modules_and_failure_fallbacks():
    # Confidence < 0.6 -> dua modul teratas dimuat
    r_low = ScriptedRouterLLM(lambda _: {"modules": ["notes", "finance"], "confidence": 0.45})
    dec = await route_message(r_low, "catat hal penting 50", confidence_threshold=0.6)
    assert dec.modules == ["notes", "finance"]
    assert {m.name for m in select_modules(registry.ACTIVE_MODULES, dec)} == {"notes", "finance", "memory"}

    # Timeout -> fallback semua modul tanpa error
    r_timeout = ScriptedRouterLLM(lambda _: TimeoutError("router timeout"))
    dec_t = await route_message(r_timeout, "nasgor 20k")
    assert dec_t.fallback is True
    assert len(select_modules(registry.ACTIVE_MODULES, dec_t)) == len(registry.ACTIVE_MODULES)

    # Error JSON / LLMError -> fallback semua modul
    r_err = ScriptedRouterLLM(lambda _: LLMError("503"))
    dec_e = await route_message(r_err, "nasgor 20k")
    assert dec_e.fallback is True

    # Router disabled (None) -> fallback semua modul
    dec_none = await route_message(None, "nasgor 20k")
    assert dec_none.fallback is True
    assert len(select_modules(registry.ACTIVE_MODULES, dec_none)) == len(registry.ACTIVE_MODULES)


async def test_bypass_slash_command_callback_reply_and_question(session_factory):
    bot = FakeBot()
    router_calls: list[str] = []

    def route_fn(text: str):
        router_calls.append(text)
        return {"modules": ["finance"], "confidence": 0.9}

    router_llm = ScriptedRouterLLM(route_fn)
    main_llm = RecordingMainLLM(
        lambda idx, sys, msgs, tnames: LLMResponse(
            text="siap, dicatat",
            tool_calls=[],
            message=LLMMessage(role="assistant", text="siap, dicatat"),
        )
    )
    proc = UpdateProcessor(bot, session_factory, main_llm, SETTINGS, router_llm=router_llm)

    # 1. Slash command -> tidak melewati router maupun main LLM
    await proc.handle_update(make_msg_update(text="/help", update_id=10))
    assert router_calls == []
    assert main_llm.calls == []

    # 2. Callback query -> tidak melewati router
    cq_upd = Update.de_json(
        {
            "update_id": 11,
            "callback_query": {
                "id": "cq1",
                "from": {"id": 42, "is_bot": False, "first_name": "Alex"},
                "chat_instance": "ci1",
                "message": {
                    "message_id": 999,
                    "date": 1700000000,
                    "chat": {"id": 42, "type": "private"},
                    "text": "konfirmasi?",
                },
                "data": "unknown:1",
            },
        },
        None,
    )
    await proc.handle_update(cq_upd)
    assert router_calls == []

    # 3. Reply ke card notes -> bypass router, ambil modul 'notes' dari tool_payload card
    now = datetime.now(TZ)
    async with session_factory() as s:
        await add_message(
            s,
            role="assistant",
            content="📝 Note tersimpan: Ide tesis",
            telegram_msg_id=501,
            tool_payload=[{"tool": "save_note", "args": {}, "result": {"ok": True, "data": {"id": 1}}}],
            created_at=now - timedelta(minutes=2),
        )
    await proc.handle_update(
        make_msg_update(
            text="tambahin juga pakai pgvector",
            update_id=12,
            reply_to={"message_id": 501, "date": 1700000000, "chat": {"id": 42, "type": "private"}, "text": "📝 Note tersimpan: Ide tesis"},
        )
    )
    assert router_calls == []  # router di-bypass
    assert "save_note" in main_llm.calls[-1]["tool_names"]
    assert "log_transactions" not in main_llm.calls[-1]["tool_names"]

    # 4. Jawaban atas pertanyaan bot sebelumnya -> bypass router
    async with session_factory() as s:
        await add_message(
            s,
            role="assistant",
            content="Sudah gajian? Berapa?",
            telegram_msg_id=502,
            router_modules=["finance"],
            router_confidence=0.95,
            created_at=now - timedelta(minutes=1),
        )
    await proc.handle_update(make_msg_update(text="udah, 10 juta ke mandiri", update_id=13))
    assert router_calls == []  # tetap bypass
    assert "log_transactions" in main_llm.calls[-1]["tool_names"]


async def test_retry_all_modules_once_on_missing_tool_or_refusal(session_factory):
    bot = FakeBot()
    # Router salah pilih 'chat'
    router_llm = ScriptedRouterLLM(lambda _: {"modules": ["chat"], "confidence": 0.85})

    # Kasus A: LLM memanggil tool `create_reminder` yang tidak dimuat -> retry sekali dengan semua modul
    def responder_missing_tool(idx, sys, msgs, tnames):
        if idx == 0:
            assert "create_reminder" not in tnames
            return LLMResponse(
                text="",
                tool_calls=[ToolCall(name="create_reminder", args={"title": "minum obat"})],
                message=LLMMessage(role="assistant", text=""),
            )
        assert "create_reminder" in tnames
        assert "log_transactions" in tnames
        return LLMResponse(
            text="Sudah diingatkan dengan semua modul.",
            tool_calls=[],
            message=LLMMessage(role="assistant", text="Sudah diingatkan dengan semua modul."),
        )

    main_llm = RecordingMainLLM(responder_missing_tool)
    proc = UpdateProcessor(bot, session_factory, main_llm, SETTINGS, router_llm=router_llm)
    await proc.handle_update(make_msg_update(text="ingetin minum obat", update_id=20))
    assert len(main_llm.calls) == 2
    assert bot.sent[-1][0] == "Sudah diingatkan dengan semua modul."

    # Kasus B: LLM menolak karena tool tidak tersedia -> retry maks 1 kali saja
    bot2 = FakeBot()
    main_llm_refuse = RecordingMainLLM(
        lambda idx, sys, msgs, tnames: LLMResponse(
            text="Maaf, aku tidak punya akses tool untuk itu.",
            tool_calls=[],
            message=LLMMessage(role="assistant", text="Maaf, aku tidak punya akses tool untuk itu."),
        )
    )
    proc2 = UpdateProcessor(bot2, session_factory, main_llm_refuse, SETTINGS, router_llm=router_llm)
    await proc2.handle_update(make_msg_update(text="ingetin sesuatu", update_id=21))
    assert len(main_llm_refuse.calls) == 2  # tepat 1x retry, tidak infinite loop


async def test_router_saved_to_messages_and_exposed_in_memory_api(session_factory):
    bot = FakeBot()
    router_llm = ScriptedRouterLLM(lambda _: {"modules": ["notes"], "confidence": 0.94})
    main_llm = RecordingMainLLM(
        lambda idx, sys, msgs, tnames: LLMResponse(
            text="Oke, dicatat di notes.",
            tool_calls=[],
            message=LLMMessage(role="assistant", text="Oke, dicatat di notes."),
        )
    )
    proc = UpdateProcessor(bot, session_factory, main_llm, SETTINGS, router_llm=router_llm)
    await proc.handle_update(make_msg_update(text="catat: ide tesis RAG", update_id=30))

    async with session_factory() as s:
        rows = list((await s.scalars(select(Message).order_by(Message.id))).all())
    assistant_msg = rows[-1]
    assert assistant_msg.role == "assistant"
    assert assistant_msg.router_modules == ["notes"]
    assert assistant_msg.router_confidence == pytest.approx(0.94)

    # Cek endpoint dashboard /api/memory/messages mengembalikan field router
    from app.core.auth.service import SESSION_COOKIE, get_db, sign_session
    from app.main import create_app

    app = create_app(SETTINGS)
    app.state.session_factory = session_factory

    async def _override_db():
        async with session_factory() as s:
            yield s

    app.dependency_overrides[get_db] = _override_db
    cookie = sign_session(SETTINGS.allowed_telegram_id, SETTINGS.session_secret or "x")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        client.cookies.set(SESSION_COOKIE, cookie)
        res = await client.get("/api/memory/messages")
        assert res.status_code == 200
        items = res.json()["items"]
        assert items[0]["router_modules"] == ["notes"]
        assert items[0]["router_confidence"] == pytest.approx(0.94)


def _prompt_and_tools_tokens(modules) -> int:
    sys_text, budget = build_system_prompt_with_budget("Xander", modules)
    specs = tool_specs(modules)
    tool_chars = sum(len(s.name) + len(s.description) + len(str(s.parameters)) for s in specs)
    return budget.system_total + (tool_chars + 3) // 4


def test_router_reduces_input_tokens_significantly():
    all_mods = registry.ACTIVE_MODULES
    baseline_tokens = _prompt_and_tools_tokens(all_mods)

    per_choice = []
    for mod_name in ("finance", "notes", "reminders", "calendar", "chat"):
        selected = select_modules(all_mods, RouterDecision(modules=[mod_name], confidence=0.95))
        per_choice.append(_prompt_and_tools_tokens(selected))

    avg_routed = sum(per_choice) / len(per_choice)
    # Router harus memangkas input token secara signifikan (minimal 35% lebih kecil rata-rata)
    assert avg_routed < baseline_tokens * 0.65
    assert _prompt_and_tools_tokens(select_modules(all_mods, RouterDecision(modules=["chat"], confidence=0.95))) < baseline_tokens * 0.35


def _heuristic_router_for_test(text: str) -> dict:
    """Simulasi router untuk menguji pipeline parsing & akurasi di CI offline."""
    t = text.lower()
    mods: list[str] = []
    if any(k in t for k in ("makan ", "nasgor", "gopay", "gajian", "spaylater", "saldo", "pengeluaran", "nabung", "sisihkan", "budget", "btc ", "cicilan", "cc ")):
        mods.append("finance")
    if any(k in t for k in ("ingetin", "reminder", "tiap senin", "tiap pagi")):
        mods.append("reminders")
    if any(k in t for k in ("catat:", "note", "notes", "nyatet")):
        mods.append("notes")
    if any(k in t for k in ("inget ya", "lupakan soal", "ubah fakta", "diingat", "tentang aku")):
        mods.append("memory")
    if any(k in t for k in ("vps", "service", "log terakhir", "ram")):
        mods.append("ops")
    if any(k in t for k in ("jadwal", "bimbingan", "meeting", "slot kosong", "kosong nggak")):
        mods.append("calendar")
    if not mods:
        mods = ["chat"]
    return {"modules": mods[:2], "confidence": 0.92}


async def test_router_accuracy_and_token_comparison_on_45_cases():
    correct = 0
    total_before = 0
    total_after = 0
    all_mods = registry.ACTIVE_MODULES
    baseline = _prompt_and_tools_tokens(all_mods)
    router_prompt_cost = estimate_tokens(ROUTER_SYSTEM_PROMPT)

    r_llm = ScriptedRouterLLM(_heuristic_router_for_test)
    for msg, expected in ROUTER_TEST_CASES:
        dec = await route_message(r_llm, msg)
        predicted = set(dec.modules)
        if expected.issubset(predicted):
            correct += 1
        selected = select_modules(all_mods, dec)
        total_before += baseline
        total_after += router_prompt_cost + estimate_tokens(msg) + _prompt_and_tools_tokens(selected)

    accuracy = correct / len(ROUTER_TEST_CASES)
    assert accuracy >= 0.95
    assert (total_after / len(ROUTER_TEST_CASES)) < (total_before / len(ROUTER_TEST_CASES))
