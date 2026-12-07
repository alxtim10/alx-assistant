"""Backup harian database `assistant`:
1. `pg_dump -Fc` (format custom, sudah terkompresi) -> `/srv/assistant-backups/assistant-YYYYmmdd-HHMM.dump`
2. Enkripsi simetris dengan GPG (`AES256`, passphrase lewat stdin dari `BACKUP_PASSPHRASE`) ke file sementara
3. Kirim file terenkripsi ke `ALLOWED_TELEGRAM_ID` lewat Bot API (`sendDocument`)
4. Hapus file sementara dan file backup lokal yang lebih tua dari `BACKUP_RETENTION_DAYS` (default 14 hari)

Kredensial DB diteruskan lewat environment `PG*` (tidak pernah di argumen CLI supaya tidak tampil di `ps`),
dan token/passphrase tidak pernah di-log.

Jalankan manual:
    cd /srv/assistant/backend && uv run --no-dev python -m app.backup
"""
from __future__ import annotations

import logging
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import unquote, urlparse
from zoneinfo import ZoneInfo

import httpx

from app.config import Settings, get_settings

TZ = ZoneInfo("Asia/Jakarta")
log = logging.getLogger("app.backup")


def parse_pg_env(database_url: str) -> tuple[dict[str, str], str]:
    """Ubah DATABASE_URL (sqlalchemy asyncpg/postgresql) menjadi env PG* + nama database."""
    url = database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
    parsed = urlparse(url)
    if parsed.scheme not in ("postgresql", "postgres") or not parsed.path.lstrip("/"):
        raise ValueError("DATABASE_URL harus berupa URL Postgres yang valid")
    env: dict[str, str] = {}
    if parsed.hostname:
        env["PGHOST"] = parsed.hostname
    if parsed.port:
        env["PGPORT"] = str(parsed.port)
    if parsed.username:
        env["PGUSER"] = unquote(parsed.username)
    if parsed.password:
        env["PGPASSWORD"] = unquote(parsed.password)
    dbname = unquote(parsed.path.lstrip("/"))
    return env, dbname


def dump_database(database_url: str, output_path: Path) -> None:
    pg_env, dbname = parse_pg_env(database_url)
    env = {**os.environ, **pg_env}
    proc = subprocess.run(
        ["pg_dump", "-Fc", "--no-owner", "--no-acl", "-f", str(output_path), dbname],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"pg_dump gagal (exit {proc.returncode}): {proc.stderr.strip()}")
    os.chmod(output_path, 0o600)


def encrypt_file(src: Path, dst: Path, passphrase: str) -> None:
    gnupg_home = dst.parent / "gnupg"
    gnupg_home.mkdir(mode=0o700, exist_ok=True)
    proc = subprocess.run(
        [
            "gpg",
            "--homedir",
            str(gnupg_home),
            "--symmetric",
            "--batch",
            "--yes",
            "--cipher-algo",
            "AES256",
            "--pinentry-mode",
            "loopback",
            "--passphrase-fd",
            "0",
            "--output",
            str(dst),
            str(src),
        ],
        input=passphrase.encode("utf-8"),
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"gpg gagal (exit {proc.returncode}): {err}")


def send_telegram_document(token: str, chat_id: int, file_path: Path, caption: str) -> None:
    url = f"https://api.telegram.org/bot{token}/sendDocument"
    with file_path.open("rb") as fh:
        resp = httpx.post(
            url,
            data={"chat_id": str(chat_id), "caption": caption},
            files={"document": (file_path.name, fh, "application/octet-stream")},
            timeout=60.0,
        )
    if resp.status_code != 200 or not resp.json().get("ok"):
        raise RuntimeError(f"sendDocument gagal (HTTP {resp.status_code})")


def send_telegram_alert(token: str, chat_id: int, text: str) -> None:
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        httpx.post(url, json={"chat_id": chat_id, "text": text}, timeout=15.0)
    except Exception:  # noqa: BLE001
        log.error("gagal mengirim alert backup ke Telegram")


def prune_old_backups(backup_dir: Path, retention_days: int, now: datetime) -> list[Path]:
    cutoff = (now - timedelta(days=retention_days)).timestamp()
    removed: list[Path] = []
    for p in backup_dir.glob("assistant-*.dump"):
        if p.is_file() and p.stat().st_mtime < cutoff:
            p.unlink()
            removed.append(p)
    return removed


def run_backup(settings: Settings, *, now: datetime | None = None) -> Path:
    if not settings.backup_passphrase:
        raise RuntimeError("BACKUP_PASSPHRASE belum diset di .env")

    now = (now or datetime.now(TZ)).astimezone(TZ)
    backup_dir = Path(settings.backup_dir)
    backup_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(backup_dir, 0o700)

    stamp = now.strftime("%Y%m%d-%H%M")
    dump_path = backup_dir / f"assistant-{stamp}.dump"
    dump_database(settings.database_url, dump_path)

    size_kb = max(1, dump_path.stat().st_size // 1024)
    caption = f"Backup DB assistant ({now.strftime('%d %b %Y %H:%M')} WIB, {size_kb} KB)"

    with tempfile.TemporaryDirectory(prefix="assistant-bkp-") as tmpdir:
        gpg_path = Path(tmpdir) / f"{dump_path.name}.gpg"
        encrypt_file(dump_path, gpg_path, settings.backup_passphrase)
        send_telegram_document(
            settings.telegram_token, settings.allowed_telegram_id, gpg_path, caption
        )

    removed = prune_old_backups(backup_dir, settings.backup_retention_days, now)
    log.info("Backup selesai: %s (%d KB), dihapus %d file lama", dump_path.name, size_kb, len(removed))
    return dump_path


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    settings = get_settings()
    try:
        run_backup(settings)
    except Exception as exc:  # noqa: BLE001
        log.error("Backup gagal: %s", exc)
        send_telegram_alert(
            settings.telegram_token,
            settings.allowed_telegram_id,
            f"⚠️ Backup harian database gagal: {exc}",
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
