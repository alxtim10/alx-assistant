"""Evaluasi manual akurasi parsing & latensi Finance dengan Gemini asli (tidak masuk CI).

Jalankan:
    cd backend && uv run python scripts/eval_finance.py
"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from app.config import get_settings
from app.core.llm.client import GeminiClient, LLMMessage
from app.core.llm.loop import tool_specs
from app.core.llm.prompt import build_system_prompt
from app.modules.finance.module import build_module

TZ = ZoneInfo("Asia/Jakarta")

SAMPLE_ACCOUNTS = (
    "Mandiri (bank, alias: mandiri/livin, DEFAULT); BCA (bank, alias: bca); "
    "Seabank (bank, alias: seabank/sea); Cash (cash, alias: cash/tunai); "
    "GoPay (ewallet, alias: gopay/gojek); OVO (ewallet, alias: ovo); "
    "Dana (ewallet, alias: dana); Bibit (investment, alias: bibit/reksadana); "
    "Tokocrypto (investment, alias: toko/tokocrypto); "
    "Credit Card (credit_card, alias: cc/kartu kredit, saldo tidak dilacak); "
    "SPayLater (paylater, alias: spaylater/spay); SPinjam (loan, alias: spinjam); "
    "Indodana (loan, alias: indodana)"
)
SAMPLE_EXP_CATS = (
    "Food, Jajan, Groceries, Transport, "
    "Car (EV) › [Charging, Maintenance, Insurance, Tax/STNK, Parking & Toll], "
    "Rent & Bills › [Rent, Electricity, Water, Internet, Phone credit/data], "
    "Subscriptions, Shopping, Entertainment, Health, Education, Personal Care, "
    "Gifts, Charity, Travel, Fees & Interest, Misc"
)
SAMPLE_INC_CATS = "Salary, Freelance/Side Income, Bonus, Refund & Cashback, Investment Returns, Other"

CASES = [
    "nasgor 20k",
    "lunch 25k, parkir 5k, kopi 18k",
    "topup gopay 100k admin 1k",
    "eh salah 25k",
    "saldo gopay sekarang 150k",
    "beli sepatu 300k pake cc",
    "bayar cc 3jt dari bca",
    "bayar indodana 1.882.000 dari seabank",
    "bayar spinjam 749k dari seabank",
    "gajian 8jt",
    "nabung ke bibit 1jt",
    "kemarin makan padang 35k",
    "beli laptop 15jt",
    "pengeluaran bulan ini berapa?",
    "pengeluaran November berapa?",
]


async def main() -> None:
    settings = get_settings()
    mod = build_module()
    prompt_text = (
        mod.prompt.replace("{default_account}", "Mandiri")
        .replace("{payday}", "25")
        .replace("{accounts}", SAMPLE_ACCOUNTS)
        .replace("{categories_expense}", SAMPLE_EXP_CATS)
        .replace("{categories_income}", SAMPLE_INC_CATS)
    )
    now = datetime(2026, 12, 7, 15, 0, tzinfo=TZ)
    system = build_system_prompt(settings.bot_name, [mod], now=now, prompts=[prompt_text])
    specs = tool_specs([mod])
    llm = GeminiClient(
        settings.gemini_api_key,
        settings.gemini_model,
        timeout_seconds=settings.llm_timeout_seconds,
        thinking=settings.gemini_thinking,
    )

    print(f"Model: {settings.gemini_model} | thinking: {settings.gemini_thinking}\n")
    latencies: list[float] = []
    for text in CASES:
        t0 = time.perf_counter()
        resp = await llm.generate(system, [LLMMessage(role="user", text=text)], specs)
        dt = time.perf_counter() - t0
        latencies.append(dt)
        calls = [(c.name, c.args) for c in resp.tool_calls]
        print(f"[{dt:4.2f}s] {text!r}")
        if calls:
            for name, args in calls:
                print(f"   -> {name}({args})")
        else:
            print(f"   -> TEXT: {resp.text!r}")
    avg = sum(latencies) / len(latencies)
    print(f"\nRata-rata: {avg:.2f}s | Maks: {max(latencies):.2f}s")


if __name__ == "__main__":
    asyncio.run(main())
