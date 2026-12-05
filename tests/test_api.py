import asyncio
from datetime import datetime, timezone
from decimal import Decimal
import re
import hashlib
import hmac
import json
import time
from datetime import timedelta

import pytest
from bson.decimal128 import Decimal128
from fastapi.testclient import TestClient
from pymongo.errors import DuplicateKeyError, PyMongoError
from telegram.error import NetworkError

import app.main as main
import app.api.statements as statement_api
import app.services.notifications as notifications
import app.telegram_service as telegram_service
import app.api.integrations as integrations_api
import app.api.notifications as notifications_api
import app.services.transaction_processor as transaction_processor
from app.config import settings


class FakeTelegramBot:
    sent = []

    def __init__(self, token):
        self.token = token

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_value, traceback):
        return False

    async def send_message(self, **kwargs):
        self.sent.append(kwargs)


class FakeCursor:
    def __init__(self, rows):
        self.rows = list(rows)

    def sort(self, key, direction):
        self.rows.sort(key=lambda row: row[key], reverse=direction < 0)
        return self

    def skip(self, count):
        self.rows = self.rows[count:]
        return self

    def limit(self, count):
        self.rows = self.rows[:count]
        return self

    async def to_list(self, length=None):
        return self.rows if length is None else self.rows[:length]


class FakeCollection:
    def __init__(self, unique_fields=()):
        self.documents = []
        self.indexes = []
        self.unique_fields = unique_fields
        self.last_projection = None

    async def create_index(self, keys, unique=False):
        self.indexes.append((keys, unique))

    async def insert_one(self, document):
        for row in self.documents:
            if self.unique_fields and all(
                row.get(field) == document.get(field) for field in self.unique_fields
            ):
                raise DuplicateKeyError("duplicate document")
        self.documents.append(dict(document))

    def _matches(self, row, query):
        for key, expected in (query or {}).items():
            if key == "$or":
                if not any(self._matches(row, clause) for clause in expected):
                    return False
                continue
            actual = row.get(key)
            if isinstance(expected, dict):
                if "$exists" in expected and (key in row) != expected["$exists"]:
                    return False
                if "$ne" in expected and actual == expected["$ne"]:
                    return False
                if "$in" in expected:
                    accepted = any(
                        value.search(str(actual or "")) is not None
                        if isinstance(value, re.Pattern)
                        else actual == value
                        for value in expected["$in"]
                    )
                    if not accepted:
                        return False
                if "$nin" in expected and any(
                    value.search(str(actual or "")) is not None
                    if isinstance(value, re.Pattern)
                    else actual == value
                    for value in expected["$nin"]
                ):
                    return False
                if "$gte" in expected and actual < expected["$gte"]:
                    return False
                if "$lte" in expected and actual > expected["$lte"]:
                    return False
                if "$lt" in expected and actual >= expected["$lt"]:
                    return False
                if "$regex" in expected:
                    flags = re.IGNORECASE if expected.get("$options") == "i" else 0
                    if not re.search(expected["$regex"], str(actual or ""), flags):
                        return False
            elif actual != expected:
                return False
        return True

    def find(self, query=None, projection=None):
        self.last_projection = projection
        rows = [row for row in self.documents if self._matches(row, query)]
        return FakeCursor([self._project(row, projection) for row in rows])

    async def find_one(self, query=None, projection=None):
        row = next((row for row in self.documents if self._matches(row, query)), None)
        return self._project(row, projection) if row is not None else None

    @staticmethod
    def _project(row, projection):
        if not projection:
            return dict(row)
        included = {key for key, value in projection.items() if value == 1}
        if included:
            return {key: value for key, value in row.items() if key in included}
        return {key: value for key, value in row.items() if projection.get(key) != 0}

    async def update_one(self, query, update, upsert=False):
        row = next(
            (row for row in self.documents if self._matches(row, query)),
            None,
        )
        if not row:
            if upsert:
                row = {
                    key: value
                    for key, value in query.items()
                    if not isinstance(value, dict)
                }
                row.update(update.get("$setOnInsert", {}))
                row.update(update.get("$set", {}))
                for field, value in update.get("$inc", {}).items():
                    row[field] = row.get(field, 0) + value
                self.documents.append(row)
                return type(
                    "UpdateResult", (), {"matched_count": 0, "upserted_id": "upserted"}
                )()
            return type("UpdateResult", (), {"matched_count": 0})()
        row.update(update.get("$set", {}))
        for field, value in update.get("$inc", {}).items():
            row[field] = row.get(field, 0) + value
        for field, value in update.get("$addToSet", {}).items():
            values = row.setdefault(field, [])
            if value not in values:
                values.append(value)
        return type("UpdateResult", (), {"matched_count": 1})()

    async def find_one_and_update(self, query, update, return_document=None):
        row = next(
            (row for row in self.documents if self._matches(row, query)),
            None,
        )
        if not row:
            return None
        row.update(update.get("$set", {}))
        for field, value in update.get("$inc", {}).items():
            row[field] = row.get(field, 0) + value
        return dict(row)

    async def update_many(self, query, update):
        matched = 0
        for row in self.documents:
            if self._matches(row, query):
                row.update(update.get("$set", {}))
                matched += 1
        return type("UpdateResult", (), {"matched_count": matched})()

    async def count_documents(self, query):
        return sum(1 for row in self.documents if self._matches(row, query))


class FakeDatabase:
    def __init__(self):
        self.transactions = FakeCollection(("transaction_id",))
        self.verified_balances = FakeCollection(("account_id", "currency"))
        self.transaction_categories = FakeCollection(("user_id", "name"))
        self.statement_imports = FakeCollection(("statement_id",))
        self.notification_logs = FakeCollection(("transaction_id", "notification_type"))
        self.transaction_events = FakeCollection(("provider", "event_id"))
        self.ping_error = None

    async def command(self, command):
        if self.ping_error:
            raise self.ping_error
        return {"ok": 1}


@pytest.fixture
def api(monkeypatch):
    database = FakeDatabase()

    async def no_op_indexes():
        return None

    class NoOpClient:
        def close(self):
            return None

    monkeypatch.setattr(main, "db", database)
    monkeypatch.setattr(main, "ensure_indexes", no_op_indexes)
    monkeypatch.setattr(main, "client", NoOpClient())
    monkeypatch.setattr(statement_api, "db", database)
    monkeypatch.setattr(statement_api, "ensure_indexes", no_op_indexes)
    monkeypatch.setattr(notifications, "db", database)
    monkeypatch.setattr(integrations_api, "db", database)
    monkeypatch.setattr(integrations_api, "ensure_indexes", no_op_indexes)
    monkeypatch.setattr(notifications_api, "db", database)
    monkeypatch.setattr(transaction_processor, "db", database)
    monkeypatch.setattr(settings, "aba_integration_enabled", False)
    monkeypatch.setattr(settings, "transaction_test_events_enabled", False)
    monkeypatch.setattr(settings, "app_environment", "development")
    monkeypatch.setattr(settings, "webhook_secret", "")
    monkeypatch.setattr(settings, "transaction_api_key", "test-api-key")
    monkeypatch.setattr(settings, "telegram_bot_token", "")
    monkeypatch.setattr(settings, "telegram_chat_id", "")
    with TestClient(main.app) as test_client:
        yield test_client, database


def transaction_payload(reference="test-transaction-001"):
    return {
        "transaction_id": reference,
        "direction": "income",
        "amount": "25.50",
        "currency": "USD",
        "occurred_at": datetime.now(timezone.utc).isoformat(),
        "description": "Test transfer",
        "category": "Transfer",
        "source": "manual",
    }


def test_health_endpoint(api):
    client, _ = api

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "service": "ABA Smart Money Tracker",
    }


def test_health_endpoint_reports_database_failure(api):
    client, database = api
    database.ping_error = PyMongoError("unavailable")

    response = client.get("/health")

    assert response.status_code == 503
    assert response.json()["detail"] == "Database unavailable"


def test_all_time_dashboard_uses_confirmed_currency_separated_transactions(api):
    client, database = api
    older = datetime(2020, 1, 2, tzinfo=timezone.utc)
    newer = datetime(2026, 12, 3, tzinfo=timezone.utc)
    database.transactions.documents = [
        {
            "transaction_id": "usd-income",
            "currency": "USD",
            "direction": "income",
            "amount": Decimal128(Decimal("100.25")),
            "occurred_at": older,
            "verification_status": "statement_confirmed",
        },
        {
            "transaction_id": "usd-expense",
            "currency": "USD",
            "direction": "expense",
            "amount": Decimal128(Decimal("12.50")),
            "occurred_at": newer,
            "verification_status": "reviewed",
            "category": "Food & Drinks",
            "description": "Cafe",
        },
        {
            "transaction_id": "khr-expense",
            "currency": "KHR",
            "direction": "expense",
            "amount": Decimal128(Decimal("5000")),
            "occurred_at": newer,
            "verification_status": "statement_confirmed",
            "category": "Other Expense",
        },
        {
            "transaction_id": "unverified-income",
            "currency": "USD",
            "direction": "income",
            "amount": Decimal128(Decimal("900")),
            "occurred_at": newer,
            "verification_status": "unverified",
        },
    ]

    response = client.get(
        "/api/v1/dashboard/summary?period=all&currency=USD",
        headers={"X-API-Key": "test-api-key"},
    )

    assert response.status_code == 200
    body = response.json()
    assert set(body["currencies"]) == {"USD"}
    assert body["currencies"]["USD"]["income"] == "100.25"
    assert body["currencies"]["USD"]["expense"] == "12.50"
    assert body["currencies"]["USD"]["net"] == "87.75"
    assert body["currencies"]["USD"]["income_count"] == 1
    assert body["currencies"]["USD"]["expense_count"] == 1
    assert body["currencies"]["USD"]["transaction_count"] == 2
    assert body["currencies"]["USD"]["spending_categories"] == {"Food": "12.50"}

    all_currencies = client.get(
        "/api/v1/analytics/all",
        headers={"X-API-Key": "test-api-key"},
    ).json()["currencies"]
    assert all_currencies["KHR"]["expense"] == "5000"
    assert all_currencies["USD"]["expense"] == "12.50"


def test_dashboard_cashflow_and_categories_return_monthly_eligible_data(api):
    client, database = api
    database.transactions.documents = [
        {
            "transaction_id": "monthly-in",
            "currency": "USD",
            "direction": "income",
            "amount": Decimal128(Decimal("100.00")),
            "occurred_at": datetime(2026, 12, 2, tzinfo=timezone.utc),
            "verification_status": "reviewed",
        },
        {
            "transaction_id": "monthly-out",
            "currency": "USD",
            "direction": "expense",
            "amount": Decimal128(Decimal("20.00")),
            "occurred_at": datetime(2026, 12, 3, tzinfo=timezone.utc),
            "verification_status": "statement_confirmed",
            "category": "Bank Transfer Out",
        },
    ]
    headers = {"X-API-Key": "test-api-key"}

    cashflow = client.get(
        "/api/v1/dashboard/cashflow?period=all&currency=USD",
        headers=headers,
    )
    categories = client.get(
        "/api/v1/dashboard/categories?period=all&currency=USD",
        headers=headers,
    )

    assert cashflow.status_code == 200
    assert cashflow.json()["series"] == [
        {
            "period": "2026-12",
            "currency": "USD",
            "income": "100.00",
            "expense": "20.00",
            "net": "80.00",
            "transaction_count": 2,
        }
    ]
    assert categories.json()["currencies"] == {"USD": {"Transfer": "20.00"}}
    assert categories.json()["categories"] == [
        "Food",
        "Shopping",
        "Transportation",
        "Bills",
        "Healthcare",
        "Education",
        "Transfer",
        "Other Expenses",
    ]


def test_transactions_support_filtered_pagination_and_reference_search(api):
    client, database = api
    database.transactions.documents = [
        {
            "transaction_id": f"page-{number}",
            "reference_number": f"reference-{number}",
            "currency": "USD",
            "direction": "expense",
            "amount": Decimal128(Decimal(str(number))),
            "occurred_at": datetime(2026, 12, number, tzinfo=timezone.utc),
            "description": "Daily purchase",
            "category": "Food",
            "is_deleted": False,
        }
        for number in (1, 2, 3)
    ]

    response = client.get(
        "/api/v1/transactions?page=1&limit=1&search=reference-2&currency=USD"
        "&sort_by=amount&sort_order=desc",
        headers={"X-API-Key": "test-api-key"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["page"] == 1
    assert body["total"] == 1
    assert body["items"][0]["reference_number"] == "reference-2"


def test_transaction_filters_support_canonical_category_and_cambodia_dates(api):
    client, database = api
    database.transactions.documents = [
        {
            "transaction_id": "food-row",
            "currency": "USD",
            "direction": "expense",
            "amount": Decimal128(Decimal("5.00")),
            "occurred_at": datetime(2026, 12, 1, 1, tzinfo=timezone.utc),
            "description": "Cafe",
            "category": "Food & Drinks",
            "is_deleted": False,
        },
        {
            "transaction_id": "other-row",
            "currency": "USD",
            "direction": "expense",
            "amount": Decimal128(Decimal("8.00")),
            "occurred_at": datetime(2026, 12, 1, 2, tzinfo=timezone.utc),
            "description": "Shopping",
            "category": "Shopping",
            "is_deleted": False,
        },
        {
            "transaction_id": "misc-row",
            "currency": "USD",
            "direction": "expense",
            "amount": Decimal128(Decimal("3.00")),
            "occurred_at": datetime(2026, 12, 1, 3, tzinfo=timezone.utc),
            "description": "Uncategorized",
            "category": "Legacy misc category",
            "is_deleted": False,
        },
    ]

    response = client.get(
        "/api/v1/transactions?page=1&limit=10&category=Food"
        "&start_date=2026-12-01&end_date=2026-12-01",
        headers={"X-API-Key": "test-api-key"},
    )

    assert response.status_code == 200
    assert response.json()["total"] == 1
    assert response.json()["items"][0]["transaction_id"] == "food-row"

    other_expenses = client.get(
        "/api/v1/transactions?page=1&limit=10&category=Other+Expenses",
        headers={"X-API-Key": "test-api-key"},
    )
    assert other_expenses.json()["total"] == 1
    assert other_expenses.json()["items"][0]["transaction_id"] == "misc-row"


def test_unverified_balances_are_not_returned_as_trusted(api):
    client, database = api
    database.verified_balances.documents = [
        {
            "currency": "USD",
            "amount": Decimal128(Decimal("75.00")),
            "verified": True,
            "account_id": "account-1",
            "opening_balance": Decimal128(Decimal("50.00")),
            "closing_balance": Decimal128(Decimal("75.00")),
            "balance_date": "2026-12-04",
            "source_statement_id": "statement-1",
            "updated_at": datetime(2026, 12, 4, tzinfo=timezone.utc),
        },
        {
            "currency": "KHR",
            "amount": Decimal128(Decimal("9000")),
            "verified": False,
            "updated_at": datetime(2026, 12, 4, tzinfo=timezone.utc),
        },
        {
            "currency": "KHR",
            "amount": Decimal128(Decimal("15000")),
            "verified": True,
            "updated_at": datetime(2026, 12, 4, tzinfo=timezone.utc),
        },
    ]

    response = client.get(
        "/api/v1/balance?currency=USD",
        headers={"X-API-Key": "test-api-key"},
    )

    assert response.json()["verified"] is True
    assert response.json()["balances"]["USD"]["amount"] == "75.00"
    assert response.json()["balances"]["USD"]["account_id"] == "account-1"
    assert response.json()["balances"]["USD"]["opening_balance"] == "50.00"
    assert response.json()["balances"]["USD"]["closing_balance"] == "75.00"
    assert "KHR" not in response.json()["balances"]
    assert database.verified_balances.last_projection["balance_date"] == 1
    khr = client.get(
        "/api/v1/balance?currency=KHR",
        headers={"X-API-Key": "test-api-key"},
    )
    assert khr.json() == {"verified": False, "balances": {}}


def test_different_account_balance_dates_are_not_summed_as_current(api):
    client, database = api
    database.verified_balances.documents = [
        {
            "account_id": "account-1",
            "currency": "USD",
            "amount": Decimal128(Decimal("75.00")),
            "balance_date": "2026-12-03",
            "closing_balance": Decimal128(Decimal("75.00")),
            "source_statement_id": "statement-1",
            "verified": True,
        },
        {
            "account_id": "account-2",
            "currency": "USD",
            "amount": Decimal128(Decimal("25.00")),
            "balance_date": "2026-12-04",
            "closing_balance": Decimal128(Decimal("25.00")),
            "source_statement_id": "statement-2",
            "verified": True,
        },
    ]

    response = client.get(
        "/api/v1/balance?currency=USD",
        headers={"X-API-Key": "test-api-key"},
    )

    balance = response.json()["balances"]["USD"]
    assert response.json()["verified"] is False
    assert balance["amount"] is None
    assert len(balance["accounts"]) == 2


def test_transaction_alert_is_queued_only_after_verification_and_is_idempotent(
    api, monkeypatch
):
    client, database = api
    FakeTelegramBot.sent = []
    monkeypatch.setattr(telegram_service, "Bot", FakeTelegramBot)
    monkeypatch.setattr(settings, "telegram_bot_token", "test-token")
    monkeypatch.setattr(settings, "telegram_chat_id", "123456")
    monkeypatch.setattr(notifications, "send_transaction_alert", telegram_service.send_transaction_alert)
    headers = {"X-API-Key": "test-api-key"}
    payload = transaction_payload()

    created = client.post("/api/v1/transactions", json=payload, headers=headers)
    duplicate = client.post("/api/v1/transactions", json=payload, headers=headers)

    assert created.status_code == 200
    assert created.json()["status"] == "created"
    assert duplicate.json()["status"] == "duplicate_ignored"
    assert len(database.transactions.documents) == 1
    assert database.transactions.documents[0]["amount"] == Decimal128(Decimal("25.50"))
    assert database.notification_logs.documents == []
    assert FakeTelegramBot.sent == []

    verified = client.patch(
        f"/api/v1/transactions/{payload['transaction_id']}",
        json={"verification_status": "reviewed"},
        headers=headers,
    )
    assert verified.status_code == 200
    assert len(database.notification_logs.documents) == 1
    assert database.notification_logs.documents[0]["status"] == "pending"
    assert FakeTelegramBot.sent == []

    asyncio.run(
        notifications.notify_transaction_once(database.transactions.documents[0])
    )
    assert len(database.notification_logs.documents) == 1
    assert asyncio.run(notifications.dispatch_pending_notifications()) == 1
    assert len(FakeTelegramBot.sent) == 1
    assert "💚 <b>+25.50 USD</b>" in FakeTelegramBot.sent[0]["text"]

    history = client.get(
        "/api/v1/transactions",
        headers={"X-API-Key": "test-api-key"},
    )
    assert history.json()[0]["amount"] == "25.50"


def test_notification_failure_does_not_undo_saved_transaction(api, monkeypatch):
    client, database = api
    headers = {"X-API-Key": "test-api-key"}
    monkeypatch.setattr(settings, "telegram_bot_token", "test-token")
    monkeypatch.setattr(settings, "telegram_chat_id", "123456")

    async def telegram_failure(transaction):
        raise NetworkError("temporary network error")

    monkeypatch.setattr(notifications, "send_transaction_alert", telegram_failure)
    response = client.post(
        "/api/v1/transactions",
        json=transaction_payload(),
        headers=headers,
    )
    verification = client.patch(
        "/api/v1/transactions/test-transaction-001",
        json={"verification_status": "reviewed"},
        headers=headers,
    )

    assert response.status_code == 200
    assert response.json()["status"] == "created"
    assert verification.status_code == 200
    assert len(database.transactions.documents) == 1
    assert database.notification_logs.documents[0]["status"] == "pending"
    asyncio.run(notifications.dispatch_pending_notifications())
    assert database.notification_logs.documents[0]["status"] == "failed"
    assert database.transactions.documents[0]["notification_status"] == "failed"


def test_transaction_requires_api_key(api):
    client, _ = api

    response = client.post("/api/v1/transactions", json=transaction_payload())

    assert response.status_code == 401


def test_verified_alert_stays_durable_when_telegram_is_not_configured(api):
    client, database = api
    headers = {"X-API-Key": "test-api-key"}
    created = client.post(
        "/api/v1/transactions",
        json=transaction_payload(),
        headers=headers,
    )
    reviewed = client.patch(
        "/api/v1/transactions/test-transaction-001",
        json={"verification_status": "reviewed"},
        headers=headers,
    )

    assert created.status_code == 200
    assert reviewed.status_code == 200
    job = database.notification_logs.documents[0]
    assert job["status"] == "pending"
    assert asyncio.run(notifications.dispatch_pending_notifications()) == 1
    assert job["status"] == "pending"
    assert job["attempts"] == 0


def test_statement_upload_returns_manual_review_preview(api, monkeypatch):
    client, _ = api
    table = [
        ["Date", "Description", "Debit", "Credit", "Balance", "Reference", "Currency"],
        ["04 Dec 2026", "Cafe", "5.00", "", "95.00", "ref-1", "USD"],
    ]
    monkeypatch.setattr(
        statement_api,
        "extract_pdf",
        lambda content, max_pages: type(
            "Extraction",
            (),
            {
                "tables": [table],
                "text": "Opening Balance 100.00 USD",
                "ocr_used": False,
                "confidence": 1.0,
                "page_count": 1,
            },
        )(),
    )

    response = client.post(
        "/api/v1/statements/upload",
        headers={"X-API-Key": "test-api-key"},
        files={"file": ("sample.pdf", b"%PDF-1.7 sample", "application/pdf")},
    )

    assert response.status_code == 200
    preview = response.json()
    assert preview["status"] == "preview_ready"
    assert preview["transactions"][0]["direction"] == "expense"
    assert preview["transactions"][0]["amount"] == "5.00"
    assert preview["transactions"][0]["needs_manual_review"] is False
    assert preview["imported_count"] == 0


def test_non_pdf_upload_is_rejected(api):
    client, _ = api
    response = client.post(
        "/api/v1/statements/upload",
        headers={"X-API-Key": "test-api-key"},
        files={"file": ("statement.txt", b"not a pdf", "text/plain")},
    )

    assert response.status_code == 415


def test_statement_preview_requires_explicit_confirmation_before_import(api, monkeypatch):
    client, database = api
    table = [
        ["Date", "Description", "Debit", "Credit", "Balance", "Reference", "Currency"],
        ["04 Dec 2026", "Cafe", "5.00", "", "95.00", "ref-1", "USD"],
    ]
    monkeypatch.setattr(
        statement_api,
        "extract_pdf",
        lambda content, max_pages: type(
            "Extraction",
            (),
            {
                "tables": [table],
                "text": "Opening Balance 100.00 USD",
                "ocr_used": False,
                "confidence": 1.0,
                "page_count": 1,
            },
        )(),
    )
    headers = {"X-API-Key": "test-api-key"}
    preview = client.post(
        "/api/v1/statements/upload",
        headers=headers,
        files={"file": ("sample.pdf", b"%PDF-1.7 sample confirm", "application/pdf")},
    ).json()
    statement_id = preview["statement_id"]
    transaction = preview["transactions"][0]

    before_confirmation = len(database.transactions.documents)
    confirmed = client.post(
        f"/api/v1/statements/{statement_id}/confirm",
        headers=headers,
        json={"transactions": [transaction]},
    )

    assert before_confirmation == 0
    assert confirmed.status_code == 200
    assert confirmed.json()["imported_count"] == 1
    assert database.transactions.documents[0]["verification_status"] == "statement_confirmed"
    repeated = client.post(
        f"/api/v1/statements/{statement_id}/confirm",
        headers=headers,
        json={"transactions": [transaction]},
    )
    assert repeated.json()["status"] == "already_confirmed"
    assert len(database.transactions.documents) == 1


def test_statement_confirmation_preserves_preview_values_and_accepts_long_description(
    api, monkeypatch
):
    client, database = api
    description = "A long original statement description. " * 100
    table = [
        ["Date", "Description", "Debit", "Credit", "Balance", "Reference", "Currency"],
        ["04 Dec 2026", description, "12.50", "", "0.00", "long-desc-ref", "USD"],
    ]
    monkeypatch.setattr(
        statement_api,
        "extract_pdf",
        lambda content, max_pages: type(
            "Extraction",
            (),
            {
                "tables": [table],
                "text": "",
                "ocr_used": True,
                "confidence": 0.62,
                "page_count": 1,
            },
        )(),
    )
    headers = {"X-API-Key": "test-api-key"}
    preview = client.post(
        "/api/v1/statements/upload",
        headers=headers,
        files={"file": ("sample.pdf", b"%PDF-1.7 long description", "application/pdf")},
    ).json()
    original = preview["transactions"][0]
    assert len(original["description"]) > 500

    submitted = {
        "transaction_id": original["transaction_id"],
        "reference_number": original["reference_number"],
        "direction": "income",
        "amount": "999.00",
        "currency": "KHR",
        "occurred_at": "2020-01-01T00:00:00+00:00",
        "description": original["description"],
        "category": "Reviewed category",
        "balance_after": "0.00",
        "source": "aba_statement",
    }
    response = client.post(
        f"/api/v1/statements/{preview['statement_id']}/confirm",
        headers=headers,
        json={"transactions": [submitted]},
    )

    assert response.status_code == 200
    saved = database.transactions.documents[0]
    assert saved["direction"] == "expense"
    assert saved["amount"] == Decimal128(Decimal("12.50"))
    assert saved["currency"] == "USD"
    assert saved["balance_after"] == Decimal128(Decimal("0.00"))
    assert saved["description"] == original["description"]
    assert saved["original_description"] == original["description"]
    assert saved["occurred_at_precision"] == "date"
    assert saved["category"] == "Reviewed category"
    assert saved["source_confidence"] == Decimal128(Decimal("0.62"))
    assert saved["needs_manual_review"] is False
    assert database.statement_imports.documents[0]["transactions"][0]["needs_manual_review"] is True
    assert database.statement_imports.documents[0]["status"] == "confirmed"


def test_reconciled_statement_can_update_account_linked_verified_balance(api, monkeypatch):
    client, database = api
    table = [
        ["Date", "Description", "Debit", "Credit", "Balance", "Reference", "Currency"],
        ["04 Dec 2026", "Cafe", "12.50", "", "87.50", "balance-ref", "USD"],
    ]
    monkeypatch.setattr(
        statement_api,
        "extract_pdf",
        lambda content, max_pages: type(
            "Extraction",
            (),
            {
                "tables": [table],
                "text": "Opening Balance 100.00 USD\nClosing Balance 87.50 USD",
                "ocr_used": False,
                "confidence": 1.0,
                "page_count": 1,
            },
        )(),
    )
    headers = {"X-API-Key": "test-api-key"}
    preview = client.post(
        "/api/v1/statements/upload",
        headers=headers,
        files={"file": ("sample.pdf", b"%PDF-1.7 verified balance", "application/pdf")},
    ).json()
    assert preview["reconciliation"]["status"] == "matched"

    confirmed = client.post(
        f"/api/v1/statements/{preview['statement_id']}/confirm",
        headers=headers,
        json={"transactions": preview["transactions"], "account_id": "ABA checking"},
    )

    assert confirmed.status_code == 200
    assert confirmed.json()["balance_verification_status"] == "verified"
    saved_balance = database.verified_balances.documents[0]
    assert saved_balance["account_id"] == "ABA checking"
    assert saved_balance["currency"] == "USD"
    assert saved_balance["opening_balance"] == Decimal128(Decimal("100.00"))
    assert saved_balance["closing_balance"] == Decimal128(Decimal("87.50"))
    assert saved_balance["source_statement_id"] == preview["statement_id"]
    assert saved_balance["verified"] is True
    assert database.transactions.documents[0]["account_id"] == "ABA checking"


def test_statement_balance_continuity_mismatch_does_not_replace_verified_balance(
    api, monkeypatch
):
    client, database = api
    database.verified_balances.documents.append(
        {
            "account_id": "ABA checking",
            "currency": "USD",
            "amount": Decimal128(Decimal("100.00")),
            "closing_balance": Decimal128(Decimal("100.00")),
            "balance_date": "2026-12-03",
            "verified": True,
        }
    )
    table = [
        ["Date", "Description", "Debit", "Credit", "Balance", "Reference", "Currency"],
        ["04 Dec 2026", "Cafe", "12.50", "", "87.50", "continuity-ref", "USD"],
    ]
    monkeypatch.setattr(
        statement_api,
        "extract_pdf",
        lambda content, max_pages: type(
            "Extraction",
            (),
            {
                "tables": [table],
                "text": "Opening Balance 80.00 USD\nClosing Balance 67.50 USD",
                "ocr_used": False,
                "confidence": 1.0,
                "page_count": 1,
            },
        )(),
    )
    headers = {"X-API-Key": "test-api-key"}
    preview = client.post(
        "/api/v1/statements/upload",
        headers=headers,
        files={"file": ("sample.pdf", b"%PDF-1.7 continuity mismatch", "application/pdf")},
    ).json()
    assert preview["reconciliation"]["status"] == "matched"

    confirmed = client.post(
        f"/api/v1/statements/{preview['statement_id']}/confirm",
        headers=headers,
        json={"transactions": preview["transactions"], "account_id": "ABA checking"},
    )

    assert confirmed.json()["balance_verification_status"] == "not_updated_continuity_mismatch"
    assert database.verified_balances.documents[0]["closing_balance"] == Decimal128(
        Decimal("100.00")
    )
    assert database.statement_imports.documents[0]["status"] == "confirmed"


def test_statement_confirmation_reports_missing_and_invalid_transaction_fields(api):
    client, database = api
    headers = {"X-API-Key": "test-api-key"}

    missing = client.post(
        "/api/v1/statements/unknown/confirm",
        headers=headers,
        json={"transactions": [{"transaction_id": "missing-fields"}]},
    )
    invalid = client.post(
        "/api/v1/statements/unknown/confirm",
        headers=headers,
        json={
            "transactions": [
                {
                    **transaction_payload(),
                    "amount": "0",
                    "source": "aba_statement",
                }
            ]
        },
    )

    assert missing.status_code == 422
    assert invalid.status_code == 422
    assert database.transactions.documents == []
    assert database.statement_imports.documents == []


def test_statement_confirmation_requires_api_key_and_valid_statement(api):
    client, database = api
    payload = {"transactions": [transaction_payload("transaction-from-preview")]}

    unauthorized = client.post("/api/v1/statements/unknown/confirm", json=payload)
    missing_statement = client.post(
        "/api/v1/statements/unknown/confirm",
        headers={"X-API-Key": "test-api-key"},
        json=payload,
    )

    assert unauthorized.status_code == 401
    assert missing_statement.status_code == 404
    assert database.transactions.documents == []


def test_statement_confirmation_rejects_rows_not_in_preview(api, monkeypatch):
    client, database = api
    table = [
        ["Date", "Description", "Debit", "Credit", "Currency", "Reference"],
        ["04 Dec 2026", "Cafe", "5.00", "", "USD", "ref-1"],
        ["04 Dec 2026", "Market", "8.00", "", "USD", "ref-2"],
    ]
    monkeypatch.setattr(
        statement_api,
        "extract_pdf",
        lambda content, max_pages: type(
            "Extraction",
            (),
            {
                "tables": [table],
                "text": "",
                "ocr_used": False,
                "confidence": 1.0,
                "page_count": 1,
            },
        )(),
    )
    headers = {"X-API-Key": "test-api-key"}
    preview = client.post(
        "/api/v1/statements/upload",
        headers=headers,
        files={"file": ("sample.pdf", b"%PDF-1.7 forged", "application/pdf")},
    ).json()
    forged_row = dict(preview["transactions"][0], transaction_id="not-from-preview")

    response = client.post(
        f"/api/v1/statements/{preview['statement_id']}/confirm",
        headers=headers,
        json={"transactions": [forged_row]},
    )

    assert response.status_code == 422
    assert database.transactions.documents == []

    missing_row = client.post(
        f"/api/v1/statements/{preview['statement_id']}/confirm",
        headers=headers,
        json={"transactions": [preview["transactions"][0]]},
    )

    assert missing_row.status_code == 422
    assert "every unique row" in missing_row.json()["detail"]
    assert database.transactions.documents == []


def _signed_webhook(client, event, secret):
    body = json.dumps(event, separators=(",", ":")).encode("utf-8")
    timestamp = str(int(time.time()))
    digest = hmac.new(
        secret.encode("utf-8"),
        timestamp.encode("ascii") + b"." + body,
        hashlib.sha256,
    ).hexdigest()
    return client.post(
        "/api/v1/integrations/aba/webhook",
        content=body,
        headers={
            "X-ABA-Timestamp": timestamp,
            "X-ABA-Signature": f"sha256={digest}",
            "X-ABA-Event-ID": event["event_id"],
        },
    )


def _realtime_event(event_id="provider-event-1", **overrides):
    event = {
        "event_id": event_id,
        "account_id": "aba-account-1",
        "external_reference": "provider-ref-1",
        "event_type": "incoming_transfer",
        "direction": "income",
        "amount": "18.25",
        "currency": "USD",
        "occurred_at": "2026-12-04T10:30:00+07:00",
        "description": "Incoming transfer received",
        "sender": "Example sender",
    }
    event.update(overrides)
    return event


def test_aba_webhook_requires_enablement_and_valid_signature(api, monkeypatch):
    client, database = api
    disabled = _signed_webhook(client, _realtime_event(), "not-used")
    assert disabled.status_code == 503

    monkeypatch.setattr(settings, "aba_integration_enabled", True)
    monkeypatch.setattr(settings, "webhook_secret", "test-webhook-secret")
    event = _realtime_event()
    accepted = _signed_webhook(client, event, "test-webhook-secret")
    replay = _signed_webhook(client, event, "test-webhook-secret")

    assert accepted.status_code == 200
    assert accepted.json()["status"] == "accepted"
    assert replay.status_code == 200
    assert replay.json()["status"] == "duplicate_event"
    assert len(database.transactions.documents) == 1
    saved = database.transactions.documents[0]
    assert saved["amount"] == Decimal128(Decimal("18.25"))
    assert saved["currency"] == "USD"
    assert saved["direction"] == "income"
    assert saved["verification_status"] == "reviewed"
    assert saved["source_provider"] == "aba"
    assert saved["counterparty"] == "Example sender"
    assert database.transaction_events.documents[0]["signature_verified"] is True
    assert len(database.notification_logs.documents) == 1


def test_aba_webhook_rejects_invalid_signature_and_stale_timestamp(api, monkeypatch):
    client, database = api
    monkeypatch.setattr(settings, "aba_integration_enabled", True)
    monkeypatch.setattr(settings, "webhook_secret", "test-webhook-secret")
    event = _realtime_event()
    body = json.dumps(event, separators=(",", ":")).encode("utf-8")
    timestamp = str(int(time.time()))

    invalid = client.post(
        "/api/v1/integrations/aba/webhook",
        content=body,
        headers={
            "X-ABA-Timestamp": timestamp,
            "X-ABA-Signature": "sha256=invalid",
            "X-ABA-Event-ID": event["event_id"],
        },
    )
    stale_timestamp = str(int(time.time()) - 1000)
    stale_signature = hmac.new(
        b"test-webhook-secret",
        stale_timestamp.encode("ascii") + b"." + body,
        hashlib.sha256,
    ).hexdigest()
    stale = client.post(
        "/api/v1/integrations/aba/webhook",
        content=body,
        headers={
            "X-ABA-Timestamp": stale_timestamp,
            "X-ABA-Signature": f"sha256={stale_signature}",
            "X-ABA-Event-ID": event["event_id"],
        },
    )

    assert invalid.status_code == 401
    assert stale.status_code == 401
    assert database.transactions.documents == []
    assert database.transaction_events.documents == []


def test_test_events_are_disabled_by_default_and_remain_unverified(api, monkeypatch):
    client, database = api
    headers = {"X-API-Key": "test-api-key"}
    event = _realtime_event(event_id="dev-simulation")

    disabled = client.post(
        "/api/v1/transactions/test-event",
        headers=headers,
        json=event,
    )
    monkeypatch.setattr(settings, "transaction_test_events_enabled", True)
    simulated = client.post(
        "/api/v1/transactions/test-event",
        headers=headers,
        json=event,
    )

    assert disabled.status_code == 404
    assert simulated.status_code == 200
    saved = database.transactions.documents[0]
    assert saved["is_test_event"] is True
    assert saved["verification_status"] == "unverified"
    assert saved["source"] == "test_event"
    assert "test" in saved["source_provider"]
    assert database.transaction_events.documents[0]["signature_verified"] is False


def test_notification_jobs_retry_after_restartable_failure(api, monkeypatch):
    client, database = api
    calls = []
    monkeypatch.setattr(settings, "telegram_bot_token", "test-token")
    monkeypatch.setattr(settings, "telegram_chat_id", "123456")

    async def send_with_transient_failure(transaction):
        calls.append(transaction["transaction_id"])
        if len(calls) == 1:
            raise NetworkError("temporary network error")
        return 98765

    monkeypatch.setattr(
        notifications,
        "send_transaction_alert",
        send_with_transient_failure,
    )
    response = client.post(
        "/api/v1/transactions",
        json=transaction_payload(),
        headers={"X-API-Key": "test-api-key"},
    )
    verified = client.patch(
        "/api/v1/transactions/test-transaction-001",
        json={"verification_status": "statement_confirmed"},
        headers={"X-API-Key": "test-api-key"},
    )
    job = database.notification_logs.documents[0]

    assert response.status_code == 200
    assert verified.status_code == 200
    assert job["status"] == "pending"
    assert job["attempts"] == 0
    assert calls == []

    assert asyncio.run(notifications.dispatch_pending_notifications()) == 1
    assert job["status"] == "failed"
    assert job["attempts"] == 1
    assert database.transactions.documents[0]["notification_status"] == "failed"

    job["next_attempt_at"] = datetime.now(timezone.utc) - timedelta(seconds=1)
    retried = asyncio.run(notifications.dispatch_pending_notifications())

    assert retried == 1
    assert calls == [response.json()["transaction_id"]] * 2
    assert job["status"] == "sent"
    assert job["attempts"] == 2
    assert job["telegram_message_id"] == 98765
    assert database.transactions.documents[0]["notification_status"] == "sent"


def test_expired_notification_lease_at_attempt_limit_is_dead_lettered(api, monkeypatch):
    _, database = api
    sent = []

    async def send_alert(_transaction):
        sent.append(True)
        return 123

    monkeypatch.setattr(notifications, "send_transaction_alert", send_alert)
    monkeypatch.setattr(settings, "notification_max_attempts", 2)
    database.notification_logs.documents.append(
        {
            "transaction_id": "expired-job",
            "notification_type": "transaction",
            "payload": {"transaction_id": "expired-job"},
            "status": "sending",
            "attempts": 2,
            "lease_until": datetime.now(timezone.utc) - timedelta(seconds=1),
            "next_attempt_at": datetime.now(timezone.utc),
        }
    )

    processed = asyncio.run(notifications.dispatch_pending_notifications())

    assert processed == 0
    assert sent == []
    assert database.notification_logs.documents[0]["status"] == "dead_letter"


def test_notification_apis_require_api_key_and_omit_payload(api):
    client, database = api
    database.notification_logs.documents.append(
        {
            "transaction_id": "private-tx",
            "notification_type": "transaction",
            "status": "sent",
            "attempts": 1,
            "created_at": datetime.now(timezone.utc),
            "payload": {"description": "private financial content"},
        }
    )

    unauthorized = client.get("/api/v1/notifications")
    authorized = client.get(
        "/api/v1/notifications",
        headers={"X-API-Key": "test-api-key"},
    )

    assert unauthorized.status_code == 401
    assert authorized.status_code == 200
    assert "payload" not in authorized.json()["items"][0]
    assert authorized.json()["items"][0]["transaction_id"] == "private-tx"


def test_dashboard_event_stream_requires_api_key(api):
    client, _ = api

    response = client.get("/api/v1/dashboard/events")

    assert response.status_code == 401


def test_statement_confirmation_matches_realtime_rows_without_duplicate_alerts(
    api, monkeypatch
):
    client, database = api
    realtime_date = datetime(2026, 12, 3, 17, tzinfo=timezone.utc)
    database.transactions.documents.append(
        {
            "transaction_id": "webhook-tx-1",
            "source_provider": "aba",
            "account_id": "aba-account-1",
            "external_reference": "ref-match",
            "reference_number": "ref-match",
            "amount": Decimal128(Decimal("5.00")),
            "currency": "USD",
            "direction": "expense",
            "occurred_at": realtime_date,
            "description": "Cafe",
            "verification_status": "reviewed",
            "source": "aba_webhook",
            "is_deleted": False,
        }
    )
    table = [
        ["Date", "Description", "Debit", "Credit", "Currency", "Reference"],
        ["04 Dec 2026", "Cafe", "5.00", "", "USD", "ref-match"],
        ["04 Dec 2026", "Market", "8.00", "", "USD", "ref-new"],
    ]
    monkeypatch.setattr(
        statement_api,
        "extract_pdf",
        lambda content, max_pages: type(
            "Extraction",
            (),
            {
                "tables": [table],
                "text": "",
                "ocr_used": False,
                "confidence": 1.0,
                "page_count": 1,
            },
        )(),
    )
    headers = {"X-API-Key": "test-api-key"}
    preview = client.post(
        "/api/v1/statements/upload",
        headers=headers,
        files={"file": ("sample.pdf", b"%PDF-1.7 reconcile", "application/pdf")},
    ).json()

    confirmed = client.post(
        f"/api/v1/statements/{preview['statement_id']}/confirm",
        headers=headers,
        json={
            "transactions": preview["transactions"],
            "account_id": "aba-account-1",
        },
    )

    assert confirmed.status_code == 200
    result = confirmed.json()
    assert result["imported_count"] == 1, result["reconciliation_report"]
    assert result["duplicate_count"] == 1
    assert result["reconciliation_report"] == {
        "matched_realtime_count": 1,
        "unmatched_statement_count": 1,
        "missing_from_statement_count": 0,
    }, result["reconciliation_report"]
    linked = next(
        row
        for row in database.transactions.documents
        if row["transaction_id"] == "webhook-tx-1"
    )
    assert linked["reconciled_statement_ids"] == [preview["statement_id"]]
    transaction_jobs = [
        job for job in database.notification_logs.documents
        if job["notification_type"] == "transaction"
    ]
    assert len(transaction_jobs) == 1
