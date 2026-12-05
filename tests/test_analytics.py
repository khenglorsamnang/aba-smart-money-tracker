from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from app.analytics import period_bounds, resolve_period_bounds, summarize_transactions
from app.config import settings


def test_period_bounds_week():
    now = datetime(2026, 12, 4, 12, tzinfo=ZoneInfo(settings.timezone))
    start, end = period_bounds("week", now)
    assert start < end
    assert start.astimezone(ZoneInfo(settings.timezone)).weekday() == 0


def test_period_bounds_month():
    now = datetime(2026, 12, 4, 12, tzinfo=ZoneInfo(settings.timezone))
    start, end = period_bounds("month", now)
    assert start < end
    assert start.astimezone(ZoneInfo(settings.timezone)).day == 1


def test_period_bounds_all_time_has_no_date_restriction():
    assert period_bounds("all") == (None, None)


def test_all_time_custom_date_bounds_use_cambodia_local_days():
    start, end = resolve_period_bounds(
        "all",
        start_date=datetime(2026, 12, 1).date(),
        end_date=datetime(2026, 12, 2).date(),
    )

    assert start.astimezone(ZoneInfo(settings.timezone)).isoformat() == "2026-12-01T00:00:00+07:00"
    assert end.astimezone(ZoneInfo(settings.timezone)).isoformat() == "2026-12-03T00:00:00+07:00"


@pytest.mark.parametrize(
    ("period", "expected_start"),
    [
        ("today", datetime(2026, 12, 4, 0, tzinfo=ZoneInfo(settings.timezone))),
        ("week", datetime(2026, 11, 30, 0, tzinfo=ZoneInfo(settings.timezone))),
        ("month", datetime(2026, 12, 1, 0, tzinfo=ZoneInfo(settings.timezone))),
        ("year", datetime(2026, 1, 1, 0, tzinfo=ZoneInfo(settings.timezone))),
    ],
)
def test_period_bounds_all_reports(period, expected_start):
    now = datetime(2026, 12, 4, 12, tzinfo=ZoneInfo(settings.timezone))
    start, end = period_bounds(period, now)

    assert start == expected_start.astimezone(ZoneInfo("UTC"))
    assert end == now.astimezone(ZoneInfo("UTC"))


def test_summary_keeps_currency_exact_and_calculates_categories_and_savings():
    local_timezone = ZoneInfo(settings.timezone)
    start = datetime(2026, 12, 4, tzinfo=local_timezone).astimezone(ZoneInfo("UTC"))
    end = datetime(2026, 12, 4, 12, tzinfo=local_timezone).astimezone(ZoneInfo("UTC"))
    transactions = [
        {
            "currency": "USD",
            "direction": "income",
            "amount": Decimal("100.00"),
            "verification_status": "reviewed",
            "occurred_at": datetime(2026, 12, 4, 1, tzinfo=ZoneInfo("UTC")),
        },
        {
            "currency": "USD",
            "direction": "expense",
            "amount": Decimal("10.10"),
            "verification_status": "statement_confirmed",
            "category": "Food",
            "description": "Lunch",
            "occurred_at": datetime(2026, 12, 4, 2, tzinfo=ZoneInfo("UTC")),
        },
        {
            "currency": "KHR",
            "direction": "expense",
            "amount": Decimal("2000"),
            "verification_status": "reviewed",
            "category": "Transport",
            "occurred_at": datetime(2026, 12, 4, 3, tzinfo=ZoneInfo("UTC")),
        },
        {
            "currency": "USD",
            "direction": "income",
            "amount": Decimal("50.00"),
            "verification_status": "reviewed",
            "occurred_at": end,
        },
    ]

    result = summarize_transactions(transactions, "today", start, end)["currencies"]

    assert result["USD"] == {
        "income": "100.00",
        "expense": "10.10",
        "net": "89.90",
        "income_count": 1,
        "expense_count": 1,
        "transaction_count": 2,
        "spending_categories": {"Food": "10.10"},
        "savings_rate": "89.90",
        "average_daily_spending": "10.10",
        "average_monthly_spending": "10.10",
        "largest_expense": {"amount": "10.10", "description": "Lunch"},
        "recurring_expenses": [],
    }
    assert result["KHR"]["expense"] == "2000"
    assert result["KHR"]["income"] == "0"
    assert result["KHR"]["savings_rate"] is None


def test_all_time_summary_separates_currencies_and_excludes_ineligible_rows():
    local_tz = ZoneInfo(settings.timezone)
    transactions = [
        {
            "currency": "USD",
            "direction": "income",
            "amount": Decimal("100.25"),
            "verification_status": "statement_confirmed",
            "occurred_at": datetime(2020, 1, 2, tzinfo=local_tz),
        },
        {
            "currency": "USD",
            "direction": "expense",
            "amount": Decimal("12.50"),
            "verification_status": "reviewed",
            "category": "Food & Drinks",
            "occurred_at": datetime(2026, 12, 3, tzinfo=local_tz),
        },
        {
            "currency": "KHR",
            "direction": "expense",
            "amount": Decimal("5000"),
            "verification_status": "statement_confirmed",
            "category": "Other Expense",
            "occurred_at": datetime(2024, 6, 1, tzinfo=local_tz),
        },
        {
            "currency": "USD",
            "direction": "income",
            "amount": Decimal("999"),
            "verification_status": "unverified",
            "occurred_at": datetime(2026, 12, 4, tzinfo=local_tz),
        },
        {
            "currency": "USD",
            "direction": "expense",
            "amount": Decimal("500"),
            "verification_status": "rejected",
            "occurred_at": datetime(2026, 12, 4, tzinfo=local_tz),
        },
        {
            "currency": "USD",
            "direction": "expense",
            "amount": Decimal("700"),
            "verification_status": "reviewed",
            "is_deleted": True,
            "occurred_at": datetime(2026, 12, 4, tzinfo=local_tz),
        },
        {
            "currency": "USD",
            "direction": "expense",
            "amount": Decimal("800"),
            "verification_status": "reviewed",
            "is_internal_transfer": True,
            "occurred_at": datetime(2026, 12, 4, tzinfo=local_tz),
        },
    ]

    result = summarize_transactions(transactions, "all", None, None)

    assert result["currencies"]["USD"]["income"] == "100.25"
    assert result["currencies"]["USD"]["expense"] == "12.50"
    assert result["currencies"]["USD"]["net"] == "87.75"
    assert result["currencies"]["USD"]["transaction_count"] == 2
    assert result["currencies"]["USD"]["spending_categories"] == {"Food": "12.50"}
    assert result["currencies"]["KHR"]["income"] == "0"
    assert result["currencies"]["KHR"]["expense"] == "5000"
    assert result["currencies"]["KHR"]["spending_categories"] == {"Other Expenses": "5000"}
    assert result["monthly_breakdown"][0]["month"] == "2020-01"
    assert all(row["currency"] in {"USD", "KHR"} for row in result["monthly_breakdown"])


def test_empty_all_time_summary_has_no_fabricated_totals():
    result = summarize_transactions([], "all", None, None)

    assert result["currencies"] == {}
    assert result["from"] is None
    assert result["to"] is None
    assert result["monthly_breakdown"] == []
