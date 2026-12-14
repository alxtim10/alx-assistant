"""Router modul (M8): pilih 1-2 modul relevan sebelum panggilan LLM utama."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

from app.core.llm.client import LLMClient, LLMUsage
from app.core.registry import Module

if TYPE_CHECKING:
    from app.core.llm.loop import LoopResult
    from app.core.memory.models import Message

log = logging.getLogger(__name__)

ROUTER_MODULES = ("finance", "reminders", "notes", "memory", "ops", "calendar", "chat")
_VALID_SET = set(ROUTER_MODULES)
# Modul memory berperan sebagai core tools yang selalu dimuat di panggilan utama.
CORE_MODULE_NAMES = ("memory",)

ROUTER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "modules": {
            "type": "array",
            "items": {"type": "string", "enum": list(ROUTER_MODULES)},
            "minItems": 1,
            "maxItems": 2,
        },
        "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
    },
    "required": ["modules", "confidence"],
}

ROUTER_SYSTEM_PROMPT = """Kamu adalah router modul untuk asisten pribadi berbahasa Indonesia/Inggris.
Pilih 1 sampai 2 modul paling relevan untuk pesan pengguna dan beri skor confidence (0.0-1.0).

Daftar modul:
- finance: catat pengeluaran/pemasukan/transfer/utang/cicilan/budget/gajian/tabungan, cek saldo/tagihan/laporan keuangan.
  Contoh: "catat makan 20k", "bayar cc 500k dari bca", "saldo seabank berapa", "nabung buat laptop 15jt".
- reminders: buat/ubah/hapus/pause/daftar pengingat waktu atau jadwal rutin berulang di bot (termasuk cron/aksi terjadwal).
  Contoh: "ingetin minum obat jam 9", "tiap senin jam 8 ingetin kirim laporan", "hapus reminder minum air".
- notes: simpan/tambah/cari/hapus catatan teks, ide, link, ringkasan tulisan ("catat: ...", "simpen ke notes").
  Contoh: "catat: ide tesis pakai RAG", "tambahin ke note tesis tadi", "dulu gue nyatet apa soal RAG?".
- memory: simpan/ubah/lupakan fakta atau preferensi jangka panjang tentang pengguna.
  Contoh: "inget ya kos aku bayar tgl 1", "lupakan soal kos", "aku sekarang kerja di kantor baru".
- ops: cek atau kelola server VPS (disk, RAM, status service, log, restart, deploy).
  Contoh: "cek disk vps", "status service assistant", "lihat log error backend".
- calendar: lihat/buat/geser/ubah/hapus event atau meeting di Google Calendar, cek jam/slot kosong.
  Contoh: "jadwal besok apa?", "bikin meeting tim Jumat jam 2-3", "geser bimbingan ke Kamis", "Jumat sore kosong nggak?".
- chat: sapaan, basa-basi, terima kasih, atau pertanyaan pengetahuan umum tanpa perlu tool modul mana pun.
  Contoh: "hai apa kabar", "makasih ya", "jelasin apa itu inflasi".

Aturan:
1. Bedakan dengan teliti: "catat <nominal>" -> finance; "catat: <ide/teks>" -> notes; "inget ya <fakta>" -> memory; "ingetin <aksi+jam>" -> reminders; "meeting/jadwal/bimbingan <hari/jam>" -> calendar.
2. Pesan gabungan dua maksud (mis. catat jajan + ingetin bayar listrik) -> kembalikan kedua modul (maksimal 2).
3. Jika ragu (confidence < 0.6), kembalikan 2 modul teratas. Jangan gabungkan "chat" dengan modul lain."""

_REFUSAL_RE = re.compile(
    r"(tidak|nggak|gak|belum)\s+(bisa|punya|ada)\s+(akses|tool|fitur|kemampuan|melakukan)"
    r"|can'?t\s+(do|access)"
    r"|no\s+tool",
    re.IGNORECASE,
)


@dataclass
class RouterDecision:
    modules: list[str]
    confidence: float
    bypassed: bool = False
    fallback: bool = False
    reason: str | None = None
    usage: LLMUsage | None = None


def parse_router_output(raw: dict[str, Any]) -> RouterDecision:
    raw_mods = raw.get("modules")
    if not isinstance(raw_mods, list):
        raw_mods = []

    cleaned: list[str] = []
    for item in raw_mods:
        if not isinstance(item, str):
            continue
        name = item.strip().lower()
        if name in _VALID_SET and name not in cleaned:
            cleaned.append(name)

    if len(cleaned) > 1 and "chat" in cleaned:
        cleaned = [m for m in cleaned if m != "chat"]

    cleaned = cleaned[:2]

    try:
        conf = float(raw.get("confidence", 0.0))
    except (TypeError, ValueError):
        conf = 0.0
    conf = max(0.0, min(1.0, conf))

    if not cleaned:
        return RouterDecision(modules=[], confidence=0.0, fallback=True, reason="empty_router_output")

    return RouterDecision(modules=cleaned, confidence=conf)


async def route_message(
    router_llm: LLMClient | None,
    text: str,
    *,
    confidence_threshold: float = 0.6,
) -> RouterDecision:
    if router_llm is None:
        return RouterDecision(modules=[], confidence=0.0, fallback=True, reason="router_disabled")
    query = (text or "").strip()
    if not query:
        return RouterDecision(modules=[], confidence=0.0, fallback=True, reason="empty_text")

    try:
        raw, usage = await router_llm.generate_json(ROUTER_SYSTEM_PROMPT, query, ROUTER_SCHEMA)
        if not isinstance(raw, dict):
            raise ValueError("router output is not a JSON object")
    except Exception as exc:  # noqa: BLE001
        log.warning("router gagal/timeout (%s), fallback semua modul", exc)
        return RouterDecision(
            modules=[],
            confidence=0.0,
            fallback=True,
            reason=f"error:{type(exc).__name__}",
        )

    decision = parse_router_output(raw)
    decision.usage = usage
    # Saat confidence >= threshold dan router menyarankan 1 modul, tetap 1; jika < threshold
    # atau router memang mengembalikan 2 modul, keduanya dipertahankan (maks 2).
    if decision.confidence >= confidence_threshold and len(decision.modules) > 2:
        decision.modules = decision.modules[:2]
    return decision


def select_modules(all_modules: list[Module], decision: RouterDecision) -> list[Module]:
    """Pilih subset Module aktif untuk panggilan utama; core (`memory`) selalu ikut."""
    if decision.fallback:
        return list(all_modules)

    if decision.modules == ["chat"]:
        return [m for m in all_modules if m.name in CORE_MODULE_NAMES]

    wanted = set(decision.modules) | set(CORE_MODULE_NAMES)
    selected = [m for m in all_modules if m.name in wanted]
    return selected


def infer_modules_from_tool_payload(tool_payload: Any, all_modules: list[Module]) -> list[str]:
    """Petakan nama tool di `tool_payload` kembali ke nama modul pemiliknya."""
    if not isinstance(tool_payload, list):
        return []
    tool_to_mod: dict[str, str] = {}
    for mod in all_modules:
        for tool in mod.tools:
            tool_to_mod[tool.name] = mod.name

    found: list[str] = []
    for entry in tool_payload:
        if not isinstance(entry, dict):
            continue
        t_name = entry.get("tool")
        if not isinstance(t_name, str):
            continue
        mod_name = tool_to_mod.get(t_name)
        if mod_name and mod_name not in found:
            found.append(mod_name)
        if len(found) >= 2:
            break
    return found


def _modules_from_assistant_message(msg: Message, all_modules: list[Module]) -> list[str]:
    mods = infer_modules_from_tool_payload(msg.tool_payload, all_modules)
    if mods:
        return mods
    if isinstance(msg.router_modules, list):
        cleaned = [
            m for m in msg.router_modules
            if isinstance(m, str) and m in _VALID_SET and m not in ("chat", "all")
        ]
        if cleaned:
            return cleaned[:2]
    text_low = (msg.content or "").lower()
    if "sudah gajian" in text_low or "jatuh tempo" in text_low or "cicilan" in text_low:
        return ["finance"]
    return []


def detect_bypass(
    replied_msg: Message | None,
    recent_rows: list[Message],
    all_modules: list[Module],
    *,
    now: datetime,
    reply_window_minutes: int = 30,
) -> RouterDecision | None:
    """Bypass router untuk reply ke card atau jawaban atas pertanyaan bot sebelumnya."""
    if replied_msg is not None and replied_msg.role == "assistant":
        mods = _modules_from_assistant_message(replied_msg, all_modules)
        if mods:
            return RouterDecision(
                modules=mods,
                confidence=1.0,
                bypassed=True,
                reason="reply_to_card",
            )

    last_assistant = next((r for r in reversed(recent_rows) if r.role == "assistant"), None)
    if last_assistant is None:
        return None

    created = last_assistant.created_at
    if created is not None:
        ref = now.astimezone(timezone.utc) if now.tzinfo else now.replace(tzinfo=timezone.utc)
        c_utc = created.astimezone(timezone.utc) if created.tzinfo else created.replace(tzinfo=timezone.utc)
        if ref - c_utc > timedelta(minutes=reply_window_minutes):
            return None

    content = (last_assistant.content or "").strip()
    if not content:
        return None
    non_empty_lines = [ln.strip() for ln in content.splitlines() if ln.strip()]
    last_line = non_empty_lines[-1] if non_empty_lines else ""
    if content.endswith("?") or "?" in last_line:
        mods = _modules_from_assistant_message(last_assistant, all_modules)
        if mods:
            return RouterDecision(
                modules=mods,
                confidence=1.0,
                bypassed=True,
                reason="answer_to_bot_question",
            )
    return None


def needs_all_modules_retry(
    result: LoopResult,
    selected_modules: list[Module],
    all_modules: list[Module],
) -> bool:
    """Deteksi bila panggilan utama butuh tool yang tidak ikut dimuat di putaran pertama."""
    if len(selected_modules) >= len(all_modules):
        return False

    all_tool_names = {t.name for m in all_modules for t in m.tools}
    for entry in result.trace:
        if not isinstance(entry, dict):
            continue
        res = entry.get("result") or {}
        err = str(res.get("error") or "")
        if not res.get("ok") and err.startswith("unknown tool: "):
            missing_name = err.split("unknown tool: ", 1)[1].strip()
            if missing_name in all_tool_names:
                return True

    has_ok_tool = bool(result.cards) or any(
        isinstance(e, dict) and bool((e.get("result") or {}).get("ok")) for e in result.trace
    )
    if not has_ok_tool and result.text and _REFUSAL_RE.search(result.text):
        return True

    return False
