from __future__ import annotations

import os
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import backup
from app.config import Settings
from app.modules.finance.fmt import TZ


def test_parse_pg_env():
    env, dbname = backup.parse_pg_env("postgresql+asyncpg://assistant_app:p%40ss@127.0.0.1:5432/assistant")
    assert env == {
        "PGHOST": "127.0.0.1",
        "PGPORT": "5432",
        "PGUSER": "assistant_app",
        "PGPASSWORD": "p@ss",
    }
    assert dbname == "assistant"


def test_run_backup_full_flow(tmp_path: Path, monkeypatch):
    # Buat file lama (20 hari lalu) dan file baru (2 hari lalu)
    now = datetime(2026, 12, 8, 3, 0, tzinfo=TZ)
    old_file = tmp_path / "assistant-20261118-0300.dump"
    recent_file = tmp_path / "assistant-20261206-0300.dump"
    old_file.write_bytes(b"old")
    recent_file.write_bytes(b"recent")
    old_ts = (now - timedelta(days=20)).timestamp()
    recent_ts = (now - timedelta(days=2)).timestamp()
    os.utime(old_file, (old_ts, old_ts))
    os.utime(recent_file, (recent_ts, recent_ts))

    calls: list[tuple[list[str], dict | None, bytes | None]] = []

    def fake_run(cmd, env=None, input=None, capture_output=False, text=False, check=False):
        calls.append((list(cmd), env, input))
        if cmd[0] == "pg_dump":
            out_idx = cmd.index("-f") + 1
            Path(cmd[out_idx]).write_bytes(b"PGDMP-fake-data")
        elif cmd[0] == "gpg":
            out_idx = cmd.index("--output") + 1
            Path(cmd[out_idx]).write_bytes(b"GPG-encrypted")
        return SimpleNamespace(returncode=0, stdout="", stderr="" if text else b"")

    sent: list[tuple[str, dict, bytes]] = []

    def fake_post(url, data=None, files=None, timeout=None, **kwargs):
        fname, fh, _ = files["document"]
        sent.append((url, data, fh.read()))
        return SimpleNamespace(status_code=200, json=lambda: {"ok": True})

    monkeypatch.setattr(backup.subprocess, "run", fake_run)
    monkeypatch.setattr(backup.httpx, "post", fake_post)

    settings = Settings(
        telegram_token="123:secret-tok",
        telegram_webhook_secret="wh",
        allowed_telegram_id=42,
        gemini_api_key="k",
        database_url="postgresql+asyncpg://assistant_app:supersecret@127.0.0.1:5432/assistant",
        backup_passphrase="my-passphrase",
        backup_dir=str(tmp_path),
        backup_retention_days=14,
    )

    dump_path = backup.run_backup(settings, now=now)
    assert dump_path.exists()
    assert dump_path.name == "assistant-20261208-0300.dump"
    assert (dump_path.stat().st_mode & 0o777) == 0o600

    # Password DB tidak muncul di argumen CLI pg_dump, hanya di env
    pg_cmd, pg_env, _ = calls[0]
    assert pg_cmd[0] == "pg_dump" and "-Fc" in pg_cmd
    assert all("supersecret" not in arg for arg in pg_cmd)
    assert pg_env["PGPASSWORD"] == "supersecret"

    # Passphrase GPG lewat stdin, bukan argumen CLI; pakai --homedir temp (aman dengan ProtectHome=true)
    gpg_cmd, _, gpg_in = calls[1]
    assert gpg_cmd[0] == "gpg" and "AES256" in gpg_cmd and "--homedir" in gpg_cmd
    assert all("my-passphrase" not in arg for arg in gpg_cmd)
    assert gpg_in == b"my-passphrase"

    # Terkirim ke Telegram pemilik
    assert len(sent) == 1
    assert "/sendDocument" in sent[0][0]
    assert sent[0][1]["chat_id"] == "42"
    assert sent[0][2] == b"GPG-encrypted"

    # Retensi: file > 14 hari terhapus, file baru tetap ada
    assert not old_file.exists()
    assert recent_file.exists()


def test_backup_requires_passphrase(tmp_path: Path):
    settings = Settings(
        telegram_token="123:tok",
        telegram_webhook_secret="wh",
        allowed_telegram_id=42,
        gemini_api_key="k",
        database_url="postgresql+asyncpg://assistant_app:x@127.0.0.1:5432/assistant",
        backup_passphrase=None,
        backup_dir=str(tmp_path),
    )
    with pytest.raises(RuntimeError, match="BACKUP_PASSPHRASE"):
        backup.run_backup(settings)
