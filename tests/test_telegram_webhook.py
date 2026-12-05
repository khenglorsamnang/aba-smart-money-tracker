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

    async def no_op_indexes():
        return None

    async def wait_for_cancellation():
        await asyncio.Event().wait()

    class NoOpClient:
        def close(self):
            return None

    monkeypatch.setattr(main, "ensure_indexes", no_op_indexes)
    monkeypatch.setattr(main, "client", NoOpClient())
    monkeypatch.setattr(main, "notification_worker_loop", wait_for_cancellation)
    monkeypatch.setattr(
        main, "build_telegram_application", lambda: telegram_application
    )
    monkeypatch.setattr(Bot, "set_webhook", set_webhook)
    monkeypatch.setattr(settings, "telegram_bot_token", "123456:ABC-test-token")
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
