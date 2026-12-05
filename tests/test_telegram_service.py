from datetime import datetime, timezone

import pytest

import app.telegram_service as telegram_service
from app.config import settings

INCOME_DESCRIPTION = (
    "PAYMENT FROM Srun Nay 0884812617 BANK ACLBKHPPXXX ORIGINAL AMOUNT "
    "10.00 USD AT LORSAMNANG KHENG ON Nov 19, 2026 10:52 AM REMARK: "
    "63231935412 KHQR|APV:|Purchase #: REF# 100FT40438856517 "
    "TRAN# HASH# c8a23fbb"
)
EXPENSE_DESCRIPTION = (
    "PURCHASE AT OUL THEAVINNY ON Nov 19, 2026 12:12 PM ORIGINAL AMOUNT "
    "1.24 USD REMARK: REF# 100FT40439899278 PURCHASE# 179506513665142 "
    "APV 334063"
)


class FakeBot:
    sent = []

    def __init__(self, token):
        self.token = token

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_value, traceback):
        return False

    async def send_message(self, **kwargs):
        self.sent.append(kwargs)


@pytest.mark.asyncio
async def test_transaction_alert_includes_transaction_details(monkeypatch):
    FakeBot.sent = []
    monkeypatch.setattr(telegram_service, "Bot", FakeBot)
    monkeypatch.setattr(settings, "telegram_bot_token", "test-token")
    monkeypatch.setattr(settings, "telegram_chat_id", "123456")

    await telegram_service.send_transaction_alert(
        {
            "direction": "expense",
            "amount": "1.24",
            "currency": "USD",
            "description": EXPENSE_DESCRIPTION,
            "original_description": EXPENSE_DESCRIPTION,
            "occurred_at": datetime(2026, 11, 18, 17, 0, tzinfo=timezone.utc),
            "occurred_at_precision": "date",
            "transaction_id": "txn-expense",
            "verification_status": "statement_confirmed",
        }
    )

    message = FakeBot.sent[0]
    assert message["chat_id"] == 123456
    assert "🔴 <b>MONEY OUT</b>" in message["text"]
    assert "💸 <b>-1.24 USD</b>" in message["text"]
    assert "🏪 <b>To:</b> OUL THEAVINNY" in message["text"]
    assert "📝 <b>Description:</b>\nPurchase" in message["text"]
    assert "📅 <b>Date:</b> Nov 19, 2026 · 12:12 PM" in message["text"]
    assert "🔖 <b>Reference:</b>\n100FT40439899278" in message["text"]
    assert FakeBot.sent[0]["parse_mode"] == "HTML"


@pytest.mark.asyncio
async def test_income_alert_uses_green_marker(monkeypatch):
    FakeBot.sent = []
    monkeypatch.setattr(telegram_service, "Bot", FakeBot)
    monkeypatch.setattr(settings, "telegram_bot_token", "test-token")
    monkeypatch.setattr(settings, "telegram_chat_id", "123456")

    await telegram_service.send_transaction_alert(
        {
            "direction": "income",
            "amount": "10",
            "currency": "USD",
            "description": INCOME_DESCRIPTION,
            "original_description": INCOME_DESCRIPTION,
            "occurred_at": datetime(2026, 11, 19, 3, 52, tzinfo=timezone.utc),
            "transaction_id": "ref-income",
            "verification_status": "reviewed",
        }
    )

    assert "🟢 <b>MONEY IN</b>" in FakeBot.sent[0]["text"]
    assert "💚 <b>+10.00 USD</b>" in FakeBot.sent[0]["text"]
    assert "👤 <b>From:</b> Srun Nay" in FakeBot.sent[0]["text"]
    assert "📝 <b>Description:</b>\nPayment received" in FakeBot.sent[0]["text"]
    assert "📅 <b>Date:</b> Nov 19, 2026 · 10:52 AM" in FakeBot.sent[0]["text"]
    assert "🔖 <b>Reference:</b>\n100FT40438856517" in FakeBot.sent[0]["text"]


@pytest.mark.asyncio
async def test_khr_amount_is_formatted_without_double_negative_or_html_injection(
    monkeypatch,
):
    FakeBot.sent = []
    monkeypatch.setattr(telegram_service, "Bot", FakeBot)
    monkeypatch.setattr(settings, "telegram_bot_token", "test-token")
    monkeypatch.setattr(settings, "telegram_chat_id", "123456")

    await telegram_service.send_transaction_alert(
        {
            "direction": "expense",
            "amount": "-7000",
            "currency": "KHR",
            "description": "<b>Meal</b> & more",
            "counterparty": "Shop <One>",
            "occurred_at": datetime(2026, 12, 4, 3, 0, tzinfo=timezone.utc),
            "reference_number": "TXN-1",
            "transaction_id": "txn-khr",
            "verification_status": "reviewed",
        }
    )

    text = FakeBot.sent[0]["text"]
    assert "💸 <b>-7,000.00 KHR</b>" in text
    assert "--7,000" not in text
    assert "&lt;b&gt;Meal&lt;/b&gt; &amp; more" in text
    assert "Shop &lt;One&gt;" in text


@pytest.mark.asyncio
async def test_date_only_is_shown_when_exact_transaction_time_is_unavailable(
    monkeypatch,
):
    FakeBot.sent = []
    monkeypatch.setattr(telegram_service, "Bot", FakeBot)
    monkeypatch.setattr(settings, "telegram_bot_token", "test-token")
    monkeypatch.setattr(settings, "telegram_chat_id", "123456")

    await telegram_service.send_transaction_alert(
        {
            "direction": "income",
            "amount": "10",
            "currency": "USD",
            "description": "Salary credit",
            "occurred_at": datetime(2026, 11, 18, 17, 0, tzinfo=timezone.utc),
            "occurred_at_precision": "date",
            "verification_status": "reviewed",
            "transaction_id": "txn-date-only",
        }
    )

    assert "📅 <b>Date:</b> Nov 19, 2026" in FakeBot.sent[0]["text"]
    assert "00:00" not in FakeBot.sent[0]["text"]
    assert "🆔 <b>Reference:</b>" not in FakeBot.sent[0]["text"]


@pytest.mark.asyncio
async def test_explicit_transaction_timestamp_precedes_description_timestamp(
    monkeypatch,
):
    FakeBot.sent = []
    monkeypatch.setattr(telegram_service, "Bot", FakeBot)
    monkeypatch.setattr(settings, "telegram_bot_token", "test-token")
    monkeypatch.setattr(settings, "telegram_chat_id", "123456")

    await telegram_service.send_transaction_alert(
        {
            "direction": "income",
            "amount": "10",
            "currency": "USD",
            "description": INCOME_DESCRIPTION,
            "original_description": INCOME_DESCRIPTION,
            "occurred_at": datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc),
            "occurred_at_precision": "minute",
            "verification_status": "reviewed",
        }
    )

    assert "📅 <b>Date:</b> Nov 20, 2026 · 7:00 AM" in FakeBot.sent[0]["text"]


@pytest.mark.asyncio
async def test_unverified_transactions_and_missing_telegram_credentials_are_skipped(
    monkeypatch,
):
    FakeBot.sent = []
    monkeypatch.setattr(telegram_service, "Bot", FakeBot)
    monkeypatch.setattr(settings, "telegram_bot_token", "test-token")
    monkeypatch.setattr(settings, "telegram_chat_id", "123456")

    result = await telegram_service.send_transaction_alert(
        {
            "direction": "income",
            "amount": "1000",
            "currency": "KHR",
            "description": "Pending record",
            "occurred_at": datetime(2026, 12, 4, 3, 0, tzinfo=timezone.utc),
            "transaction_id": "pending",
            "verification_status": "unverified",
        }
    )

    assert result is None
    assert FakeBot.sent == []

    monkeypatch.setattr(settings, "telegram_bot_token", "")
    monkeypatch.setattr(settings, "telegram_chat_id", "")
    result = await telegram_service.send_transaction_alert(
        {
            "direction": "income",
            "amount": "1000",
            "currency": "KHR",
            "description": "Reviewed record",
            "occurred_at": datetime(2026, 12, 4, 3, 0, tzinfo=timezone.utc),
            "transaction_id": "reviewed",
            "verification_status": "reviewed",
        }
    )
    assert result is None
    assert FakeBot.sent == []
