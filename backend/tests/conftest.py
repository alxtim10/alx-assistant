from __future__ import annotations

import os
import shutil
import socket
import subprocess
import tempfile
from pathlib import Path

# Env minimal supaya `import app.main` (yang membuat app di level modul) tidak gagal di test
os.environ.setdefault("TELEGRAM_TOKEN", "123:test")
os.environ.setdefault("TELEGRAM_WEBHOOK_SECRET", "test-secret")
os.environ.setdefault("ALLOWED_TELEGRAM_ID", "42")
os.environ.setdefault("GEMINI_API_KEY", "test")
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.audit import models as _audit_models  # noqa: F401
from app.core.confirmations import models as _confirmations_models  # noqa: F401
from app.core.memory import models as _memory_models  # noqa: F401
from app.core.scheduler import models as _scheduler_models  # noqa: F401
from app.db import Base, make_session_factory
from app.modules.calendar import models as _calendar_models  # noqa: F401
from app.modules.finance import models as _finance_models  # noqa: F401
from app.modules.notes import models as _notes_models  # noqa: F401
from app.modules.reminders import models as _reminders_models  # noqa: F401
from app.modules.finance.seed import SeedFile, apply_seed

BACKEND_DIR = Path(__file__).resolve().parents[1]


@pytest_asyncio.fixture
async def session_factory():
    """SQLite in-memory untuk test M0."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield make_session_factory(engine)
    await engine.dispose()


def _find_pg_bin(name: str) -> str | None:
    for prefix in ("/opt/homebrew/opt/postgresql@15/bin", "/opt/homebrew/opt/postgresql@14/bin"):
        cand = Path(prefix) / name
        if cand.exists():
            return str(cand)
    return shutil.which(name)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _run_alembic_upgrade(async_url: str) -> None:
    alembic_bin = BACKEND_DIR / ".venv" / "bin" / "alembic"
    cmd = [str(alembic_bin) if alembic_bin.exists() else "alembic", "upgrade", "head"]
    env = {**os.environ, "DATABASE_URL": async_url, "PYTHONPATH": str(BACKEND_DIR)}
    proc = subprocess.run(cmd, cwd=BACKEND_DIR, env=env, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"alembic upgrade head gagal:\n{proc.stdout}\n{proc.stderr}")


@pytest.fixture(scope="session")
def pg_url():
    """Database Postgres untuk test Finance (dengan migrasi Alembic sungguhan):
    1. TEST_DATABASE_URL kalau diset.
    2. Database sementara di Postgres lokal yang sudah berjalan (127.0.0.1:5432).
    3. Cluster sementara lewat initdb/pg_ctl.
    """
    if env_url := os.environ.get("TEST_DATABASE_URL"):
        _run_alembic_upgrade(env_url)
        yield env_url
        return

    createdb = _find_pg_bin("createdb")
    dropdb = _find_pg_bin("dropdb")
    pg_isready = _find_pg_bin("pg_isready")

    # Coba pakai Postgres lokal yang sudah berjalan
    if createdb and dropdb and pg_isready:
        ready = subprocess.run([pg_isready, "-h", "127.0.0.1", "-p", "5432"], capture_output=True)
        if ready.returncode == 0:
            dbname = f"assistant_test_{os.getpid()}"
            user = os.environ.get("USER") or "postgres"
            mk = subprocess.run(
                [createdb, "-h", "127.0.0.1", "-p", "5432", "-U", user, dbname],
                capture_output=True,
                text=True,
            )
            if mk.returncode == 0:
                url = f"postgresql+asyncpg://{user}@127.0.0.1:5432/{dbname}"
                try:
                    _run_alembic_upgrade(url)
                    yield url
                    return
                finally:
                    subprocess.run(
                        [dropdb, "--if-exists", "--force", "-h", "127.0.0.1", "-p", "5432", "-U", user, dbname],
                        capture_output=True,
                        check=False,
                    )

    initdb = _find_pg_bin("initdb")
    pg_ctl = _find_pg_bin("pg_ctl")
    if not (initdb and pg_ctl and createdb):
        pytest.skip("Postgres lokal tidak ditemukan; set TEST_DATABASE_URL atau install postgresql")

    tmp = Path(tempfile.mkdtemp(prefix="alx-pgtest-"))
    data_dir = tmp / "data"
    sock_dir = tmp / "sock"
    sock_dir.mkdir()
    log_file = tmp / "pg.log"
    port = _free_port()

    try:
        r = subprocess.run(
            [initdb, "-D", str(data_dir), "-U", "postgres", "--auth=trust", "--encoding=UTF8", "--no-sync"],
            capture_output=True,
            text=True,
        )
        if r.returncode != 0:
            pytest.skip(f"initdb gagal ({r.stderr.strip().splitlines()[-1] if r.stderr else r.returncode}); set TEST_DATABASE_URL")
        subprocess.run(
            [
                pg_ctl,
                "-D",
                str(data_dir),
                "-l",
                str(log_file),
                "-o",
                f"-p {port} -k {sock_dir} -F -c listen_addresses=127.0.0.1",
                "start",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        subprocess.run(
            [createdb, "-h", "127.0.0.1", "-p", str(port), "-U", "postgres", "assistant_test"],
            check=True,
            capture_output=True,
            text=True,
        )
        url = f"postgresql+asyncpg://postgres@127.0.0.1:{port}/assistant_test"
        _run_alembic_upgrade(url)
        yield url
    finally:
        subprocess.run(
            [pg_ctl, "-D", str(data_dir), "-m", "immediate", "stop"],
            capture_output=True,
            check=False,
        )
        shutil.rmtree(tmp, ignore_errors=True)


@pytest_asyncio.fixture
async def pg_session_factory(pg_url):
    engine = create_async_engine(pg_url)
    sf = make_session_factory(engine)
    async with sf() as s:
        await s.execute(
            text(
                "TRUNCATE calendar_oauth_states, calendar_connections, "
                "advisor_notes, goal_allocations, savings_goals, holiday_overrides, "
                "recurring_rules, cycle_plans, budgets, notes, user_facts, conversation_summaries, "
                "holdings, merchant_rules, reminder_runs, reminders, pending_actions, "
                "scheduled_jobs, telegram_updates, messages, audit_log, installment_schedule, "
                "installment_plans, transactions, categories, accounts, finance_settings "
                "RESTART IDENTITY CASCADE"
            )
        )
        await s.commit()
    yield sf
    await engine.dispose()


TEST_SEED_DATA = {
    "start_date": "2026-12-01",
    "payday_day": 25,
    "accounts": [
        {"name": "Mandiri", "type": "bank", "opening_balance": 5_000_000, "aliases": ["mandiri", "livin"], "default": True},
        {"name": "BCA", "type": "bank", "opening_balance": 10_000_000, "aliases": ["bca"]},
        {"name": "Seabank", "type": "bank", "opening_balance": 4_000_000, "aliases": ["seabank", "sea"]},
        {"name": "Cash", "type": "cash", "opening_balance": 500_000, "aliases": ["cash", "tunai"]},
        {"name": "GoPay", "type": "ewallet", "opening_balance": 100_000, "aliases": ["gopay", "gojek"]},
        {"name": "OVO", "type": "ewallet", "opening_balance": 50_000, "aliases": ["ovo"]},
        {"name": "Dana", "type": "ewallet", "opening_balance": 0, "aliases": ["dana"]},
        {"name": "Bibit", "type": "investment", "opening_balance": 2_000_000, "aliases": ["bibit", "reksadana"]},
        {"name": "Tokocrypto", "type": "investment", "opening_balance": 1_000_000, "aliases": ["toko", "tokocrypto"]},
        {"name": "Credit Card", "type": "credit_card", "opening_balance": 0, "aliases": ["cc", "kartu kredit"], "track_balance": False},
        {"name": "SPayLater", "type": "paylater", "opening_balance": -1_500_000, "aliases": ["spaylater", "spay"], "credit_limit": 5_000_000, "due_day": 11},
        {"name": "SPinjam", "type": "loan", "opening_balance": -16_100_000, "aliases": ["spinjam"]},
        {"name": "Indodana", "type": "loan", "opening_balance": -15_000_000, "aliases": ["indodana"]},
    ],
    "categories": {
        "expense": [
            "Food",
            "Jajan",
            "Groceries",
            "Transport",
            {"name": "Car (EV)", "children": ["Charging", "Maintenance", "Insurance", "Tax/STNK", "Parking & Toll"]},
            {"name": "Rent & Bills", "children": ["Rent", "Electricity", "Water", "Internet", "Phone credit/data"]},
            "Subscriptions",
            "Shopping",
            "Entertainment",
            "Health",
            "Education",
            "Personal Care",
            "Gifts",
            "Charity",
            "Travel",
            "Fees & Interest",
            "Misc",
        ],
        "income": [
            "Salary",
            "Freelance/Side Income",
            "Bonus",
            "Refund & Cashback",
            "Investment Returns",
            "Other",
        ],
    },
    "installments": [
        {
            "account": "SPinjam",
            "description": "SPinjam 6,1jt",
            "principal": 6_100_000,
            "monthly_amount": 749_000,
            "next_due": "2027-01-05",
            "remaining": 10,  # Jan..Okt 2027 -> lunas 5 Okt 2027
        },
        {
            "account": "Indodana",
            "description": "Indodana 15jt",
            "principal": 15_000_000,
            "monthly_amount": 1_882_000,
            "next_due": "2027-01-04",
            "remaining": 10,  # Jan..Okt 2027 -> lunas 4 Okt 2027
        },
        {
            "account": "SPinjam",
            "description": "SPinjam 10jt",
            "principal": 10_000_000,
            "monthly_amount": 1_650_000,
            "next_due": "2027-01-05",
            "remaining": 7,  # Jan..Jul 2027 -> lunas 5 Jul 2027
        },
        {
            "account": "SPayLater",
            "description": "SPayLater (gabungan)",
            "schedule": [
                {"due": "2027-01-11", "amount": 350_000},
                {"due": "2027-02-11", "amount": 300_000},
                {"due": "2027-03-11", "amount": 250_000},
                {"due": "2027-04-11", "amount": 200_000},
                {"due": "2027-05-11", "amount": 150_000},
                {"due": "2027-06-11", "amount": 150_000},
                {"due": "2027-07-11", "amount": 100_000},  # lunas 11 Jul 2027
            ],
        },
    ],
}


@pytest_asyncio.fixture
async def seeded_pg(pg_session_factory):
    seed = SeedFile.model_validate(TEST_SEED_DATA)
    async with pg_session_factory() as s:
        await apply_seed(s, seed)
        await s.commit()
    return pg_session_factory
