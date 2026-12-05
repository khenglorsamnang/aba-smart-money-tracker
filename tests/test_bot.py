from datetime import datetime, timedelta, timezone

import pytest
import httpx

import bot
from app import api_client
from app.api_client import APIUnavailableError
from app.config import settings
from app.main import app as fastapi_app


class FakeMessage:
    def __init__(self):
        self.replies = []

    async def reply_text(self, text):
        self.replies.append(text)


class FakeUpdate:
    def __init__(self):
        self.message = FakeMessage()
        self.effective_chat = type("Chat", (), {"id": 123})()
        self.effective_user = type("User", (), {"id": 456})()


@pytest.mark.asyncio
async def test_report_handles_api_unavailable_without_crashing(monkeypatch):
    async def unavailable(path):
        raise APIUnavailableError("unavailable")

    monkeypatch.setattr(bot, "get_api_json", unavailable)
    monkeypatch.setattr(settings, "telegram_chat_id", "123")
    monkeypatch.setattr(settings, "telegram_allowed_user_ids", "")

    update = FakeUpdate()
    await bot.report(update, object(), "today")

    assert update.message.replies == [
        "The tracker API is temporarily unavailable. Please try again shortly."
    ]


@pytest.mark.asyncio
async def test_telegram_report_command_calls_fastapi_and_formats_response(monkeypatch):
    class Cursor:
        async def to_list(self, length=None):
            return [
                {
                    "currency": "USD",
                    "direction": "income",
                    "amount": 40.25,
                    "occurred_at": datetime.now(timezone.utc) - timedelta(seconds=2),
                    "category": "Transfer",
                    "verification_status": "reviewed",
                }
            ]

    class Transactions:
        def find(self, query, projection):
            return Cursor()

    class Database:
        transactions = Transactions()

    original_client = httpx.AsyncClient
    transport = httpx.ASGITransport(app=fastapi_app)

    def client_factory(**kwargs):
        return original_client(transport=transport, **kwargs)

    monkeypatch.setattr(api_client.httpx, "AsyncClient", client_factory)
    monkeypatch.setattr("app.main.db", Database())
    monkeypatch.setattr(settings, "api_base_url", "http://127.0.0.1:8081")
    monkeypatch.setattr(settings, "api_retries", 0)
    monkeypatch.setattr(settings, "telegram_chat_id", "123")
    monkeypatch.setattr(settings, "telegram_allowed_user_ids", "")
    monkeypatch.setattr(settings, "transaction_api_key", "test-api-key")

    update = FakeUpdate()
    await bot.report(update, object(), "today")

    assert "TODAY" in update.message.replies[0]
    assert "Income: +40.25" in update.message.replies[0]


@pytest.mark.asyncio
async def test_report_rejects_non_allowlisted_user(monkeypatch):
    monkeypatch.setattr(settings, "telegram_chat_id", "123")
    monkeypatch.setattr(settings, "telegram_allowed_user_ids", "999")

    update = FakeUpdate()
    await bot.report(update, object(), "today")

    assert update.message.replies == [
        "You are not authorized to view this tracker."
    ]


@pytest.mark.asyncio
async def test_authorized_user_must_match_chat_and_user_allowlist(monkeypatch):
    monkeypatch.setattr(settings, "telegram_chat_id", "123")
    monkeypatch.setattr(settings, "telegram_allowed_user_ids", "456")
    authorized_update = FakeUpdate()

    assert await bot._authorized(authorized_update) is True
    assert authorized_update.message.replies == []

    wrong_chat_update = FakeUpdate()
    wrong_chat_update.effective_chat.id = 789
    assert await bot._authorized(wrong_chat_update) is False
    assert wrong_chat_update.message.replies == [
        "You are not authorized to view this tracker."
    ]
