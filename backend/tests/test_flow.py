import asyncio
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from telegram import Update

from app.config import Settings
from app.core.llm.client import (
    LLMClient, LLMError, LLMMessage, LLMResponse, call_with_retry,
)  # fmt: skip
from app.core.memory.messages import add_message, recent_context
from app.core.memory.models import Message
from app.core.telegram.handler import ERROR_TEXT, UpdateProcessor

SETTINGS = Settings(
    telegram_token="1:x",
    telegram_webhook_secret="s",
    allowed_telegram_id=42,
    gemini_api_key="k",
    database_url="sqlite+aiosqlite:///:memory:",
)


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text):
        self.sent.append(text)
        return SimpleNamespace(message_id=1000 + len(self.sent))

    async def send_chat_action(self, chat_id, action):
        pass


class FakeLLM(LLMClient):
    def __init__(self, fail=False):
        self.calls = []
        self.fail = fail

    async def generate(self, system, messages, tools):
        self.calls.append((system, list(messages), tools))
        if self.fail:
            raise LLMError("boom")
        return LLMResponse(
            text="halo juga",
            tool_calls=[],
            message=LLMMessage(role="assistant", text="halo juga"),
        )


def make_update(uid=42, text="hai", update_id=1, **extra):
    msg = {
        "message_id": update_id,
        "date": 0,
        "chat": {"id": uid, "type": "private"},
        "from": {"id": uid, "is_bot": False, "first_name": "A"},
        **({"text": text} if text is not None else {}),
        **extra,
    }
    return Update.de_json({"update_id": update_id, "message": msg}, None)


async def all_messages(sf):
    async with sf() as s:
        return list((await s.scalars(select(Message).order_by(Message.id))).all())


async def test_other_user_ignored(session_factory):
    bot, llm = FakeBot(), FakeLLM()
    p = UpdateProcessor(bot, session_factory, llm, SETTINGS, modules=[])
    await p.handle_update(make_update(uid=999))
    assert bot.sent == [] and llm.calls == []
    assert await all_messages(session_factory) == []


async def test_chat_stores_in_and_out(session_factory):
    bot, llm = FakeBot(), FakeLLM()
    p = UpdateProcessor(bot, session_factory, llm, SETTINGS, modules=[])
    await p.handle_update(make_update(text="hai"))
    assert bot.sent == ["halo juga"]
    rows = await all_messages(session_factory)
    assert [(r.role, r.content) for r in rows] == [("user", "hai"), ("assistant", "halo juga")]
    assert rows[1].telegram_msg_id == 1001
    # pesan user ikut sebagai konteks, dan tools kosong (tanpa tool)
    assert llm.calls[0][1][-1].text == "hai" and llm.calls[0][2] == []
    assert "Xander" in llm.calls[0][0]


async def test_context_limited_to_20(session_factory):
    async with session_factory() as s:
        for i in range(30):
            await add_message(s, role="user" if i % 2 == 0 else "assistant", content=f"m{i}")
        rows = await recent_context(s, 20)
    assert len(rows) == 20
    assert rows[0].content == "m10" and rows[-1].content == "m29"


async def test_error_saved_but_excluded_from_context(session_factory):
    bot = FakeBot()
    p = UpdateProcessor(bot, session_factory, FakeLLM(fail=True), SETTINGS, modules=[])
    await p.handle_update(make_update(text="hai"))
    assert bot.sent == [ERROR_TEXT]
    rows = await all_messages(session_factory)
    assert rows[1].is_error is True and rows[1].content == ERROR_TEXT
    async with session_factory() as s:
        ctx = await recent_context(s, 20)
    assert [m.content for m in ctx] == ["hai"]


async def test_non_text_logged_not_sent_to_llm(session_factory):
    bot, llm = FakeBot(), FakeLLM()
    p = UpdateProcessor(bot, session_factory, llm, SETTINGS, modules=[])
    update = make_update(
        text=None, photo=[{"file_id": "a", "file_unique_id": "b", "width": 1, "height": 1}],
        caption="nasgor 20k",
    )  # fmt: skip
    await p.handle_update(update)
    assert llm.calls == []
    assert len(bot.sent) == 1 and "belum didukung" in bot.sent[0]
    rows = await all_messages(session_factory)
    assert rows[0].msg_type == "photo" and rows[0].content is None
    async with session_factory() as s:
        assert await recent_context(s, 20) == []


async def test_command_skips_llm(session_factory):
    bot, llm = FakeBot(), FakeLLM()
    p = UpdateProcessor(bot, session_factory, llm, SETTINGS, modules=[])
    await p.handle_update(make_update(text="/help"))
    assert llm.calls == [] and len(bot.sent) == 1


async def test_retry_once_then_succeed():
    class Timeout(Exception): ...

    n = {"c": 0}

    async def fn():
        n["c"] += 1
        if n["c"] == 1:
            raise Timeout()
        return "ok"

    assert await call_with_retry(fn, lambda e: isinstance(e, Timeout), delay=0) == "ok"
    assert n["c"] == 2


async def test_no_retry_on_non_retryable_and_gives_up_after_one_retry():
    n = {"c": 0}

    async def bad():
        n["c"] += 1
        raise ValueError("x")

    with pytest.raises(LLMError):
        await call_with_retry(bad, lambda e: False, delay=0)
    assert n["c"] == 1
    n["c"] = 0
    with pytest.raises(LLMError):
        await call_with_retry(bad, lambda e: True, delay=0)
    assert n["c"] == 2
