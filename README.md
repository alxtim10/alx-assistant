# Personal Assistant Bot (Telegram + Dashboard)

Sumber kebenaran: [docs/PRD.md](docs/PRD.md). Status: **M0 (Fondasi)** — bot membalas obrolan lewat Gemini (tanpa tool), semua pesan masuk/keluar tersimpan di tabel `messages`, 20 pesan teks terakhir jadi konteks.

```
backend/    FastAPI + webhook Telegram + LLM loop (uv, SQLAlchemy async, Alembic)
dashboard/  (kosong, mulai M4)
deploy/     Caddyfile, assistant-backend.service
```

## Setup di VPS

Prasyarat: Postgres (database `assistant`, role `assistant_app` sudah ada dan **pemilik** database/schema `public` supaya bisa menjalankan migrasi), DNS `assistant.alxtim.my.id` → VPS, Caddy terpasang.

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
   cd /srv/assistant/backend && sudo -u assistant ~assistant/.local/bin/uv sync --no-dev
   ```
   (Catatan: `ProtectHome=true` di unit tidak masalah karena venv ada di `/srv/assistant/backend/.venv`.)
4. **Konfigurasi:**
   ```bash
   sudo -u assistant cp /srv/assistant/.env.example /srv/assistant/.env
   sudo chmod 600 /srv/assistant/.env
   sudo -u assistant nano /srv/assistant/.env   # isi token, secret, ID, API key, DATABASE_URL
   ```
   Bikin webhook secret: `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`.
   ID Telegram kamu: kirim pesan ke @userinfobot.
5. **Migrasi:**
   ```bash
   cd /srv/assistant/backend && sudo -u assistant .venv/bin/alembic upgrade head
   ```
6. **Backend (systemd):**
   ```bash
   sudo cp /srv/assistant/deploy/assistant-backend.service /etc/systemd/system/
   sudo systemctl daemon-reload && sudo systemctl enable --now assistant-backend
   journalctl -u assistant-backend -f
   ```
7. **Caddy:** gabungkan isi `deploy/Caddyfile` ke `/etc/caddy/Caddyfile` (atau `import`), lalu `sudo systemctl reload caddy`.
   Kalau DNS diproxy Cloudflare: SSL mode **Full (strict)**.
8. **Verifikasi:**
   ```bash
   curl https://assistant.alxtim.my.id/api/health          # {"status":"ok"}
   curl -i -X POST https://assistant.alxtim.my.id/tg/webhook -d '{}'   # harus 403
   ```
   Lalu kirim "hai" ke bot dari akunmu. Cek webhook: `https://api.telegram.org/bot<TOKEN>/getWebhookInfo`.

Backend memasang webhook sendiri saat start (`setWebhook` + secret token).

## Dev lokal

```bash
cd backend
uv sync
uv run pytest
uv run alembic upgrade head
uv run uvicorn app.main:app --workers 1
```

Setelah `uv sync` pertama, commit `backend/uv.lock`.

## Catatan desain

- Backend native (systemd), **uvicorn 1 worker** (wajib; scheduler M2 jalan dobel kalau lebih).
- Webhook: header `X-Telegram-Bot-Api-Secret-Token` salah → 403; user selain `ALLOWED_TELEGRAM_ID` diabaikan tanpa disimpan dan tanpa balasan.
- Semua konfigurasi dari `.env`. Ganti provider LLM: implementasikan `LLMClient` di `app/core/llm/client.py`.
- Error Gemini: retry sekali (timeout/429/5xx); pesan error disimpan dengan `is_error=true` dan tidak masuk konteks.
