from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

SECRET = "s3cret-token"


def make_client():
    settings = Settings(
        telegram_token="1:x",
        telegram_webhook_secret=SECRET,
        allowed_telegram_id=42,
        gemini_api_key="k",
        database_url="sqlite+aiosqlite:///:memory:",
    )
    app = create_app(settings)
    submitted = []
    app.state.bot = None
    app.state.processor = SimpleNamespace(submit=submitted.append)
    # Tanpa `with`: lifespan (set_webhook, dll.) tidak dijalankan
    return TestClient(app), submitted


UPDATE = {
    "update_id": 1,
    "message": {
        "message_id": 1,
        "date": 0,
        "chat": {"id": 42, "type": "private"},
        "from": {"id": 42, "is_bot": False, "first_name": "A"},
        "text": "hai",
    },
}


def test_missing_secret_rejected():
    client, submitted = make_client()
    assert client.post("/tg/webhook", json=UPDATE).status_code == 403
    assert submitted == []


def test_wrong_secret_rejected():
    client, submitted = make_client()
    r = client.post(
        "/tg/webhook", json=UPDATE, headers={"X-Telegram-Bot-Api-Secret-Token": "salah"}
    )
    assert r.status_code == 403
    assert submitted == []


def test_correct_secret_accepted():
    client, submitted = make_client()
    r = client.post(
        "/tg/webhook", json=UPDATE, headers={"X-Telegram-Bot-Api-Secret-Token": SECRET}
    )
    assert r.status_code == 200
    assert len(submitted) == 1


def test_health_paths():
    client, _ = make_client()
    assert client.get("/api/health").json() == {"status": "ok"}
    assert client.get("/health").json() == {"status": "ok"}
