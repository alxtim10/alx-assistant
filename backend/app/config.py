from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# .env ada di root repo (backend/app/config.py -> parents[2]).
# Di VPS, systemd juga memuatnya lewat EnvironmentFile; env var menang atas file.
ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ENV_FILE, env_file_encoding="utf-8", extra="ignore"
    )

    # Wajib: app gagal start kalau kosong/tidak ada
    telegram_token: str = Field(min_length=1)
    telegram_webhook_secret: str = Field(min_length=1, pattern=r"^[A-Za-z0-9_-]{1,256}$")
    allowed_telegram_id: int
    gemini_api_key: str = Field(min_length=1)
    database_url: str = Field(min_length=1)

    # Opsional di M0
    database_url_ro: str | None = None
    session_secret: str | None = None
    telegram_bot_username: str | None = None

    gemini_model: str = "gemini-3.8-flash"
    # Model kecil & cepat tanpa thinking untuk router modul (M8)
    gemini_model_router: str | None = "gemini-2.5-flash-lite"
    # Model lebih kuat untuk saran keuangan hari gajian (M6.5)
    gemini_model_advisor: str = "gemini-2.5-pro"
    # minimal (default) | low | medium | high | default (bawaan model). Minimal = tercepat.
    gemini_thinking: str = "minimal"
    router_timeout_seconds: float = 8.0
    router_confidence_threshold: float = 0.6
    # Harga token USD per 1 juta token (bisa diubah di .env tanpa deploy ulang kode)
    gemini_pricing_json: str = (
        '{"gemini-3.8-flash":{"input":0.10,"output":0.40,"thinking":0.40},'
        '"gemini-2.5-flash":{"input":0.15,"output":0.60,"thinking":0.60},'
        '"gemini-2.5-pro":{"input":1.25,"output":10.00,"thinking":10.00},'
        '"gemini-2.5-flash-lite":{"input":0.075,"output":0.30,"thinking":0.30}}'
    )
    usd_idr_rate: int = 16500
    confirm_threshold_idr: int = 2_000_000

    public_base_url: str = "https://assistant.alxtim.my.id"
    bot_name: str = "Xander"

    # Backup harian (app.backup). Passphrase wajib saat backup jalan; jangan pernah di-log.
    backup_passphrase: str | None = None
    backup_dir: str = "/srv/assistant-backups"
    backup_retention_days: int = 14

    # Google Calendar OAuth (M7). Jangan pernah di-log.
    google_client_id: str | None = None
    google_client_secret: str | None = None
    calendar_token_key: str | None = None

    # Perilaku LLM / konteks
    context_messages: int = 20
    context_hours: int = 6
    recovery_window_minutes: int = 10
    llm_max_rounds: int = 5
    llm_timeout_seconds: float = 30.0

    @property
    def webhook_url(self) -> str:
        return f"{self.public_base_url.rstrip('/')}/tg/webhook"

    @property
    def google_redirect_uri(self) -> str:
        return f"{self.public_base_url.rstrip('/')}/api/calendar/oauth/callback"


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
