import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from telegram import Bot
from telegram.ext import JobQueue

import app.main as main
import bot
from app.config import settings


class FakeUpdatesCollection:
    def __init__(self):
        self.ids = set()

    async def insert_one(self, document):
        from pymongo.errors import DuplicateKeyError

        if document["update_id"] in self.ids:
            raise DuplicateKeyError("duplicate update id")
        self.ids.add(document["update_id"])


class FakeDatabase:
    def __init__(self):
        self.telegram_updates = FakeUpdatesCollection()


class FakeUpdater:
    def __init__(self, calls):
        self.calls = calls

    async def start_polling(self, **kwargs):
        self.calls.append(("start_polling", kwargs))

    async def stop(self):
        self.calls.append("polling_stop")


class FakeUpdateQueue:
    def __init__(self):
        self.updates = []

    async def put(self, update):
        self.updates.append(update)


class FakeTelegramApplication:
    def __init__(self):
        self.bot = Bot("123456:ABC-test-token")
        self.update_queue = FakeUpdateQueue()
        self.calls = []
        self.updater = FakeUpdater(self.calls)

    async def initialize(self):
        self.calls.append("initialize")

    async def start(self):
        self.calls.append("start")

    async def stop(self):
        self.calls.append("stop")

    async def shutdown(self):
        self.calls.append("shutdown")
@pytest.fixture
def telegram_environment(monkeypatch):
    telegram_application = FakeTelegramApplication()

    async def set_webhook(_bot, **kwargs):
        telegram_application.calls.append(("set_webhook", kwargs))

    async def delete_webhook(_bot, **kwargs):
        telegram_application.calls.append(("delete_webhook", kwargs))

    async def claim_lock(_owner_id):
        return True

    async def release_lock(_owner_id):
        return None

    async def no_op_indexes():
        return None

    async def wait_for_cancellation():
        await asyncio.Event().wait()

    class NoOpClient:
        def close(self):
            return None

    monkeypatch.setattr(main, "ensure_indexes", no_op_indexes)
    monkeypatch.setattr(main, "db", FakeDatabase())
    monkeypatch.setattr(main, "client", NoOpClient())
    monkeypatch.setattr(main, "notification_worker_loop", wait_for_cancellation)
    monkeypatch.setattr(
        main, "build_telegram_application", lambda: telegram_application
    )
    monkeypatch.setattr(Bot, "set_webhook", set_webhook)
    monkeypatch.setattr(Bot, "delete_webhook", delete_webhook)
    monkeypatch.setattr(main, "_claim_telegram_polling_lock", claim_lock)
    monkeypatch.setattr(main, "_release_telegram_polling_lock", release_lock)
    monkeypatch.setattr(settings, "telegram_bot_token", "123456:ABC-test-token")
    monkeypatch.setattr(settings, "telegram_webhook_enabled", True)
    monkeypatch.setattr(settings, "telegram_webhook_secret", "hook_secret-123")
    monkeypatch.setattr(
        settings,
        "telegram_webhook_url",
        "https://tracker.onrender.com/telegram/webhook",
    )
    return telegram_application


@pytest.fixture
def webhook_client(telegram_environment):
    with TestClient(main.app) as client:
        yield client, telegram_environment


def test_webhook_rejects_missing_or_incorrect_secret(webhook_client):
    client, telegram_application = webhook_client

    response = client.post(
        "/telegram/webhook",
        json={"update_id": 1},
    )
    wrong_secret_response = client.post(
        "/telegram/webhook",
        headers={"X-Telegram-Bot-Api-Secret-Token": "incorrect"},
        json={"update_id": 1},
    )

    assert response.status_code == 403
    assert wrong_secret_response.status_code == 403
    assert telegram_application.update_queue.updates == []


def test_webhook_rejects_malformed_and_invalid_updates(webhook_client):
    client, telegram_application = webhook_client
    headers = {"X-Telegram-Bot-Api-Secret-Token": "hook_secret-123"}

    malformed = client.post(
        "/telegram/webhook",
        headers=headers,
        content=b'{"update_id":',
    )
    invalid = client.post(
        "/telegram/webhook",
        headers=headers,
        json={"message": {"text": "/help"}},
    )
    invalid_nested = client.post(
        "/telegram/webhook",
        headers=headers,
        json={"update_id": 2, "message": []},
    )

    assert malformed.status_code == 400
    assert invalid.status_code == 400
    assert invalid_nested.status_code == 400
    assert telegram_application.update_queue.updates == []


def test_webhook_queues_valid_telegram_update(webhook_client):
    client, telegram_application = webhook_client

    response = client.post(
        "/telegram/webhook",
        headers={"X-Telegram-Bot-Api-Secret-Token": "hook_secret-123"},
        json={
            "update_id": 1,
            "message": {
                "message_id": 10,
                "date": 1700000000,
                "chat": {"id": 123, "type": "private"},
                "from": {
                    "id": 123,
                    "is_bot": False,
                    "first_name": "Test",
                },
                "text": "/help",
            },
        },
    )

    assert response.status_code == 200
    assert response.json() == {"status": "accepted"}
    assert len(telegram_application.update_queue.updates) == 1
    assert telegram_application.update_queue.updates[0].update_id == 1


def test_webhook_duplicate_update_is_ignored(webhook_client):
    client, telegram_application = webhook_client
    headers = {"X-Telegram-Bot-Api-Secret-Token": "hook_secret-123"}
    payload = {
        "update_id": 45,
        "message": {
            "message_id": 10,
            "date": 1700000000,
            "chat": {"id": 123, "type": "private"},
            "from": {"id": 123, "is_bot": False, "first_name": "Test"},
            "text": "/help",
        },
    }

    first = client.post("/telegram/webhook", headers=headers, json=payload)
    second = client.post("/telegram/webhook", headers=headers, json=payload)

    assert first.json() == {"status": "accepted"}
    assert second.json() == {"status": "duplicate"}
    assert len(telegram_application.update_queue.updates) == 1


def test_telegram_application_starts_configures_webhook_and_shuts_down(
    telegram_environment,
):
    with TestClient(main.app):
        pass

    assert telegram_environment.calls == [
        "initialize",
        "start",
        (
            "set_webhook",
            {
                "url": "https://tracker.onrender.com/telegram/webhook",
                "secret_token": "hook_secret-123",
            },
        ),
        "stop",
        "shutdown",
    ]


def test_polling_mode_never_registers_webhook(telegram_environment, monkeypatch):
    monkeypatch.setattr(settings, "telegram_webhook_enabled", False)
    monkeypatch.setattr(settings, "telegram_webhook_url", "")
    monkeypatch.setattr(settings, "telegram_webhook_secret", "")

    with TestClient(main.app):
        assert main.app.state.telegram_mode == "polling"

    assert ("start_polling", {
        "poll_interval": settings.telegram_poll_interval_seconds,
        "drop_pending_updates": settings.telegram_drop_pending_updates,
        "error_callback": bot.telegram_polling_error,
    }) in telegram_environment.calls
    assert (
        "delete_webhook",
        {"drop_pending_updates": settings.telegram_drop_pending_updates},
    ) in telegram_environment.calls
    assert "polling_stop" in telegram_environment.calls
    assert not any(
        isinstance(call, tuple) and call[0] == "set_webhook"
        for call in telegram_environment.calls
    )


def test_second_polling_instance_is_rejected_before_starting(telegram_environment, monkeypatch):
    async def lock_is_held(_owner_id):
        return False

    monkeypatch.setattr(main, "_claim_telegram_polling_lock", lock_is_held)
    monkeypatch.setattr(settings, "telegram_webhook_enabled", False)
    monkeypatch.setattr(settings, "telegram_webhook_url", "")
    monkeypatch.setattr(settings, "telegram_webhook_secret", "")

    with pytest.raises(RuntimeError, match="already owns Telegram polling"):
        with TestClient(main.app):
            pass

    assert not any(
        isinstance(call, tuple) and call[0] == "start_polling"
        for call in telegram_environment.calls
    )
    assert "initialize" not in telegram_environment.calls


def test_invalid_webhook_configuration_fails_validation(monkeypatch):
    monkeypatch.setattr(settings, "telegram_bot_token", "test-token")
    monkeypatch.setattr(settings, "telegram_webhook_enabled", True)
    monkeypatch.setattr(settings, "telegram_webhook_url", "http://example.test/webhook")
    monkeypatch.setattr(settings, "telegram_webhook_secret", "valid-secret")

    with pytest.raises(ValueError, match="absolute HTTPS URL"):
        settings.validate_runtime()


@pytest.mark.asyncio
async def test_start_handler_replies_with_setup_and_commands():
    class Message:
        def __init__(self):
            self.replies = []

        async def reply_text(self, text):
            self.replies.append(text)

    update = type(
        "Update",
        (),
        {
            "effective_chat": type("Chat", (), {"id": 123})(),
            "message": Message(),
        },
    )()

    await bot.start(update, object())

    assert "Fashion Store bot is ready." in update.message.replies[0]
    assert "/orders" in update.message.replies[0]


@pytest.mark.asyncio
async def test_store_admin_rejects_unauthorized_user(monkeypatch):
    async def no_admin(_telegram_id):
        return None

    monkeypatch.setattr(bot, "get_active_admin", no_admin)

    class Message:
        def __init__(self):
            self.replies = []

        async def reply_text(self, text):
            self.replies.append(text)

    update = type(
        "Update",
        (),
        {
            "effective_user": type("User", (), {"id": 777})(),
            "message": Message(),
        },
    )()

    assert await bot._store_admin_authorized(update) is None
    assert "not authorized" in update.message.replies[0]


def test_all_existing_commands_and_report_schedules_are_registered(monkeypatch):
    scheduled = []

    def capture_daily(_self, callback, **kwargs):
        scheduled.append(("daily", callback, kwargs))

    def capture_monthly(_self, callback, **kwargs):
        scheduled.append(("monthly", callback, kwargs))

    monkeypatch.setattr(JobQueue, "run_daily", capture_daily)
    monkeypatch.setattr(JobQueue, "run_monthly", capture_monthly)

    application = bot.build_telegram_application("123456:ABC-test-token")
    commands = {
        command
        for handlers in application.handlers.values()
        for handler in handlers
        if hasattr(handler, "commands")
        for command in handler.commands
    }

    assert commands == {
        "start",
        "help",
        "today",
        "week",
        "month",
        "year",
        "balance",
        "history",
        "categories",
        "top_expenses",
        "import_help",
        "orders",
        "products",
        "stock",
        "sales",
        "customers",
        "lowstock",
    }

    weekly = next(job for job in scheduled if job[0] == "daily")
    monthly = next(job for job in scheduled if job[0] == "monthly")
    assert weekly[2]["days"] == (0,)
    assert weekly[2]["time"] == datetime.min.replace(
        hour=8, tzinfo=ZoneInfo("Asia/Phnom_Penh")
    ).time()
    assert monthly[2]["day"] == 1
    assert monthly[2]["when"] == datetime.min.replace(
        hour=8, tzinfo=ZoneInfo("Asia/Phnom_Penh")
    ).time()
