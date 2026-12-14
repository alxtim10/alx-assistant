# Personal Assistant Bot (Telegram + Dashboard)

Sumber kebenaran: [docs/PRD.md](docs/PRD.md). Status: **M4 (Dashboard v1)** — backend FastAPI + bot Telegram (Finance, Reminders, Notes, Memory, Scheduler, Backup) dan dashboard web Next.js (`assistant.alxtim.my.id`) dengan login Telegram Widget, session `httpOnly`, proteksi CSRF, Overview, Finance (Transaksi, Akun, Kategori, Cicilan), Reminders, Notes, Memory, dan System (Trash, Audit Log, Biaya Gemini, Settings, Health).

```
backend/    FastAPI + webhook Telegram + LLM loop + modul (uv, SQLAlchemy async, Alembic)
dashboard/  Next.js App Router + Tailwind 4 + standalone server (:3000)
deploy/     Caddyfile, assistant-backend.service, assistant-dashboard.service, assistant-backup.{service,timer}
```

## Setup di VPS

Prasyarat: Postgres (database `assistant`, role `assistant_app` sudah ada dan **pemilik** database/schema `public` supaya bisa menjalankan migrasi), DNS `assistant.alxtim.my.id` → VPS, Caddy terpasang, `gnupg` (`gpg`) dan `postgresql-client` (`pg_dump`/`pg_restore`) terpasang.

1. **Cek port** (kalau terpakai, ganti 8000 → 8010 di `deploy/assistant-backend.service` dan `deploy/Caddyfile`):
   ```bash
   ss -ltnp | grep 8000
   ```
2. **User dan kode:**
   ```bash
   sudo useradd --system --create-home --shell /usr/sbin/nologin assistant
   sudo mkdir -p /srv/assistant && sudo chown assistant:assistant /srv/assistant
   sudo -u assistant git clone <URL-REPO> /srv/assistant
   ```
3. **Install uv dan dependensi** (sebagai user `assistant`):
   ```bash
   sudo -u assistant bash -c 'curl -LsSf https://astral.sh/uv/install.sh | sh'
   cd /srv/assistant/backend && sudo -u assistant ~assistant/.local/bin/uv sync --frozen --no-dev
   ```
   (Catatan: `ProtectHome=true` di unit tidak masalah karena venv ada di `/srv/assistant/backend/.venv`.)
4. **Konfigurasi:**
   ```bash
   sudo -u assistant cp /srv/assistant/.env.example /srv/assistant/.env
   sudo chmod 600 /srv/assistant/.env
   sudo -u assistant nano /srv/assistant/.env   # isi token, secret, ID, API key, DATABASE_URL, BACKUP_PASSPHRASE
   ```
   Bikin webhook secret / passphrase: `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`.
   ID Telegram kamu: kirim pesan ke @userinfobot.
5. **Migrasi:**
   ```bash
   cd /srv/assistant/backend && sudo -u assistant .venv/bin/alembic upgrade head
   ```
6. **Seed Finance (saldo awal, kategori, cicilan):**
   Salin template ke `seed.local.yaml` (file ini di-`.gitignore`, jangan pernah commit saldo asli):
   ```bash
   sudo -u assistant cp /srv/assistant/backend/app/modules/finance/seed.example.yaml \
     /srv/assistant/backend/app/modules/finance/seed.local.yaml
   sudo chmod 600 /srv/assistant/backend/app/modules/finance/seed.local.yaml
   sudo -u assistant nano /srv/assistant/backend/app/modules/finance/seed.local.yaml
   cd /srv/assistant/backend && sudo -u assistant ~assistant/.local/bin/uv run --no-dev python -m app.modules.finance.seed
   ```
   Seed bersifat idempoten (aman dijalankan ulang). Saldo awal yang sudah tersimpan tidak ditimpa kecuali dengan `--reset-opening`.
7. **Backend (systemd):**
   ```bash
   sudo cp /srv/assistant/deploy/assistant-backend.service /etc/systemd/system/
   sudo systemctl daemon-reload && sudo systemctl enable --now assistant-backend
   journalctl -u assistant-backend -f
   ```
8. **Backup harian (systemd timer):**
   ```bash
   sudo mkdir -p /srv/assistant-backups && sudo chown assistant:assistant /srv/assistant-backups && sudo chmod 700 /srv/assistant-backups
   sudo cp /srv/assistant/deploy/assistant-backup.service /srv/assistant/deploy/assistant-backup.timer /etc/systemd/system/
   sudo systemctl daemon-reload && sudo systemctl enable --now assistant-backup.timer
   systemctl list-timers assistant-backup.timer
   ```
   Uji backup manual (pastikan `BACKUP_PASSPHRASE` sudah diisi di `.env` dan `gpg` terpasang):
   ```bash
   sudo systemctl start assistant-backup.service
   journalctl -u assistant-backup.service -n 30 --no-pager
   ```
9. **Caddy:** gabungkan isi `deploy/Caddyfile` ke `/etc/caddy/Caddyfile` (atau `import`), lalu `sudo systemctl reload caddy`.
   Kalau DNS diproxy Cloudflare: SSL mode **Full (strict)**.
10. **Verifikasi:**
    ```bash
    curl https://assistant.alxtim.my.id/api/health          # {"status":"ok"}
    curl -i -X POST https://assistant.alxtim.my.id/tg/webhook -d '{}'   # harus 403
    ```
    Lalu kirim `/balance`, `/cicilan`, dan "nasgor 20k" ke bot dari akunmu.

Backend memasang webhook sendiri saat start (`setWebhook` + secret token).

## Setup Google Calendar (M7)

1. **Google Cloud Console:**
   - Buka [Google Cloud Console](https://console.cloud.google.com/), pilih/buat project.
   - Masuk ke **APIs & Services › Library** → aktifkan **Google Calendar API**.
   - Masuk ke **Google Auth platform › Branding / Audience** (OAuth consent screen):
     - User Type: **External**.
     - Scopes: tambahkan `https://www.googleapis.com/auth/calendar.events`.
     - **Publishing status:** selama masih *Testing*, refresh token otomatis kedaluwarsa setelah 7 hari (wajib tambahkan email akun Google kamu di **Test users**). Untuk pemakaian pribadi jangka panjang tanpa kadaluwarsa 7 hari, klik **Publish App** (ubah ke *In production*; tidak perlu proses verifikasi Google selama hanya dipakai akun sendiri dengan peringatan "Unverified app" sekali saat login).
   - Masuk ke **Clients › Create OAuth client ID**:
     - Application type: **Web application**.
     - Authorized redirect URI: `https://assistant.alxtim.my.id/api/calendar/oauth/callback`.
     - Salin **Client ID** dan **Client secret**.

2. **Variabel `.env` baru:**
   ```env
   GOOGLE_CLIENT_ID=...
   GOOGLE_CLIENT_SECRET=...
   CALENDAR_TOKEN_KEY=...   # generate: python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   ```
   Setelah migrasi (`alembic upgrade head`) dan restart backend, buka Dashboard → **System › Settings** → klik **Hubungkan Google Calendar**.

## Restore Backup

File backup disimpan di dua tempat:
- Lokal di VPS: `/srv/assistant-backups/assistant-YYYYmmdd-HHMM.dump` (format custom `pg_dump -Fc`, terkompresi, izin `600`, retensi 14 hari).
- Telegram pemilik: `assistant-YYYYmmdd-HHMM.dump.gpg` (terenkripsi simetris GPG AES256 dengan `BACKUP_PASSPHRASE`).

> **Catatan versi:** Versi `pg_dump`/`pg_restore` harus sama atau lebih baru dari versi server Postgres.

### 1. Dekripsi file dari Telegram (kalau restore dari salinan Telegram)

```bash
gpg --decrypt --output assistant.dump assistant-20261208-0300.dump.gpg
```
Masukkan passphrase yang sama dengan `BACKUP_PASSPHRASE` di `.env`.

### 2. Uji restore ke database scratch (disarankan sebelum menyentuh DB produksi)

```bash
sudo -u postgres createdb -O assistant_app assistant_restore_test
pg_restore --no-owner --no-acl -h 127.0.0.1 -U assistant_app -d assistant_restore_test assistant.dump
# Cek isi tabel & view
psql -h 127.0.0.1 -U assistant_app -d assistant_restore_test -c "SELECT * FROM account_balances;"
# Hapus DB scratch setelah selesai
sudo -u postgres dropdb assistant_restore_test
```

### 3. Restore ke database produksi (`assistant`)

```bash
sudo systemctl stop assistant-backend
pg_restore --clean --if-exists --no-owner --no-acl -h 127.0.0.1 -U assistant_app -d assistant assistant.dump
sudo systemctl start assistant-backend
```

## Dev lokal

```bash
cd backend
uv sync
uv run pytest
uv run alembic upgrade head
uv run uvicorn app.main:app --workers 1
```

Test Finance berjalan di Postgres sungguhan (memakai `TEST_DATABASE_URL` jika diset, atau otomatis membuat cluster sementara lewat `initdb`/`pg_ctl` jika Postgres terpasang lokal).

Evaluasi manual akurasi parsing & latensi dengan Gemini asli (butuh `GEMINI_API_KEY` di `.env`):
```bash
cd backend && uv run python scripts/eval_finance.py
```

## Catatan desain

- Backend native (systemd), **uvicorn 1 worker** (wajib; scheduler M2 jalan dobel kalau lebih).
- Webhook: header `X-Telegram-Bot-Api-Secret-Token` salah → 403; user selain `ALLOWED_TELEGRAM_ID` diabaikan tanpa disimpan dan tanpa balasan.
- Semua nominal disimpan sebagai integer `BIGINT` rupiah (tidak pernah float); saldo tidak pernah disimpan, selalu dihitung dari view `account_balances`.
- Semua konfigurasi dari `.env`. Ganti provider LLM: implementasikan `LLMClient` di `app/core/llm/client.py`.
- Error Gemini: retry sekali (timeout/429/5xx); pesan error disimpan dengan `is_error=true` dan tidak masuk konteks.
