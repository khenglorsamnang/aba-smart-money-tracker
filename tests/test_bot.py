from datetime import datetime, timedelta, timezone

import pytest
import httpx
from bson import ObjectId

import bot
from app import api_client
from app.api_client import APIUnavailableError
from app.config import settings
from app.main import app as fastapi_app


async def no_store_admin(_telegram_id):
    return None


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
    monkeypatch.setattr(bot, "get_active_admin", no_store_admin)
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
    monkeypatch.setattr(bot, "get_active_admin", no_store_admin)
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
    monkeypatch.setattr(bot, "get_active_admin", no_store_admin)
    monkeypatch.setattr(settings, "telegram_chat_id", "123")
    monkeypatch.setattr(settings, "telegram_allowed_user_ids", "999")

    update = FakeUpdate()
    await bot.report(update, object(), "today")

    assert update.message.replies == [
        "You are not authorized to view this tracker."
    ]


@pytest.mark.asyncio
async def test_store_sales_report_formats_paid_sales_and_pending_orders(monkeypatch):
    class Cursor:
        def __init__(self, rows):
            self.rows = rows

        async def to_list(self, length=None):
            return self.rows

    class Orders:
        def aggregate(self, pipeline):
            if any("$unwind" in stage for stage in pipeline):
                return Cursor([{"_id": "T-shirt", "quantity": 3}])
            return Cursor([{"revenue": 45, "orders": 2}])

        async def count_documents(self, query):
            return 4 if "payment_status" not in query else 1

    monkeypatch.setattr(bot, "db", type("Database", (), {"orders": Orders()})())
    report_text = await bot._format_store_sales_report("today")

    assert "ALL FASHION SALES — TODAY" in report_text
    assert "Revenue: 45.00 USD" in report_text
    assert "Orders: 4" in report_text
    assert "Pending payments: 1" in report_text
    assert "T-shirt: 3" in report_text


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


@pytest.mark.asyncio
async def test_order_callback_checks_transition_and_writes_audit(monkeypatch):
    order_id = ObjectId()
    updates = []
    audits = []

    class Orders:
        async def find_one(self, query):
            return {
                "_id": order_id,
                "order_status": "PENDING",
                "order_number": "AF-TEST",
                "items": [],
            }

        async def find_one_and_update(self, query, update, return_document=None):
            updates.append((query, update))
            return {
                "_id": order_id,
                "order_status": update["$set"]["order_status"],
                "items": [],
            }

    class AuditLogs:
        async def insert_one(self, document):
            audits.append(document)

    class Query:
        data = f"store:confirm:{order_id}"
        message = None

        def __init__(self):
            self.answers = 0
            self.edits = []

        async def answer(self):
            self.answers += 1

        async def edit_message_text(self, text):
            self.edits.append(text)

    query = Query()
    update = type(
        "Update",
        (),
        {
            "effective_user": type("User", (), {"id": 789})(),
            "callback_query": query,
            "message": None,
        },
    )()

    async def authorized(_update, permission):
        assert permission == "orders.confirm"
        return {"role": "manager", "permissions": []}

    monkeypatch.setattr(bot, "_store_admin_authorized", authorized)
    monkeypatch.setattr(
        bot,
        "db",
        type("Database", (), {"orders": Orders(), "audit_logs": AuditLogs()})(),
    )

    await bot.store_callback(update, object())

    assert query.answers == 1
    assert query.edits == ["Order updated: PENDING → CONFIRMED"]
    assert updates[0][0]["order_status"] == "PENDING"
    assert audits[0]["metadata"] == {
        "old_status": "PENDING",
        "order_status": "CONFIRMED",
    }
