from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from bson.decimal128 import Decimal128

from app.config import settings


PERIODS = {"all", "today", "week", "month", "year"}
ELIGIBLE_VERIFICATION_STATUSES = ("reviewed", "statement_confirmed")
SPENDING_CATEGORIES = (
    "Food",
    "Shopping",
    "Transportation",
    "Bills",
    "Healthcare",
    "Education",
    "Transfer",
    "Other Expenses",
)
CATEGORY_ALIASES = {
    "food & drinks": "Food",
    "transport": "Transportation",
    "bank transfer out": "Transfer",
    "bank transfer in": "Transfer",
    "other expense": "Other Expenses",
    "uncategorized": "Other Expenses",
}


def eligible_transaction_query() -> dict:
    return {
        "verification_status": {"$in": list(ELIGIBLE_VERIFICATION_STATUSES)},
        "is_deleted": {"$ne": True},
        "is_internal_transfer": {"$ne": True},
    }


def period_bounds(period: str, now: datetime | None = None):
    if period == "all":
        return None, None
    local_now = now.astimezone(ZoneInfo(settings.timezone)) if now else datetime.now(
        ZoneInfo(settings.timezone)
    )
    if period == "today":
        start = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    elif period == "week":
        start = (local_now - timedelta(days=local_now.weekday())).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
    elif period == "month":
        start = local_now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    elif period == "year":
        start = local_now.replace(
            month=1, day=1, hour=0, minute=0, second=0, microsecond=0
        )
    else:
        raise ValueError(f"period must be one of {', '.join(sorted(PERIODS))}")
    return start.astimezone(timezone.utc), local_now.astimezone(timezone.utc)


def resolve_period_bounds(
    period: str,
    start_date: date | None = None,
    end_date: date | None = None,
    now: datetime | None = None,
):
    if period not in PERIODS:
        raise ValueError(f"period must be one of {', '.join(sorted(PERIODS))}")
    start, end = period_bounds(period, now)
    local_tz = ZoneInfo(settings.timezone)
    if start_date is not None:
        custom_start = datetime.combine(start_date, time.min, tzinfo=local_tz).astimezone(
            timezone.utc
        )
        start = max(start, custom_start) if start is not None else custom_start
    if end_date is not None:
        custom_end = datetime.combine(
            end_date + timedelta(days=1), time.min, tzinfo=local_tz
        ).astimezone(timezone.utc)
        end = min(end, custom_end) if end is not None else custom_end
    if start is not None and end is not None and start >= end:
        raise ValueError("start_date must be on or before end_date")
    return start, end


def _as_decimal(value) -> Decimal:
    if isinstance(value, Decimal128):
        return value.to_decimal()
    return value if isinstance(value, Decimal) else Decimal(str(value))


def summarize_transactions(
    transactions: list[dict],
    period: str,
    start: datetime | None,
    end: datetime | None,
) -> dict:
    currencies: dict[str, dict] = {}
    daily_totals: dict[tuple[str, str], dict[str, Decimal | int]] = {}
    monthly_totals: dict[tuple[str, str], dict[str, Decimal | int]] = {}
    recurring: dict[tuple[str, str, str], int] = {}
    largest: dict[str, tuple[Decimal, str]] = {}
    eligible_dates = []
    for transaction in transactions:
        if (
            transaction.get("verification_status")
            not in ELIGIBLE_VERIFICATION_STATUSES
            or transaction.get("is_deleted")
            or transaction.get("is_internal_transfer")
        ):
            continue
        occurred_at = transaction["occurred_at"]
        if occurred_at.tzinfo is None:
            occurred_at = occurred_at.replace(tzinfo=timezone.utc)
        occurred_at = occurred_at.astimezone(timezone.utc)
        if (start is not None and occurred_at < start) or (
            end is not None and occurred_at >= end
        ):
            continue

        local_date = occurred_at.astimezone(ZoneInfo(settings.timezone))
        eligible_dates.append(local_date.date())
        currency = transaction["currency"]
        direction = transaction["direction"]
        amount = _as_decimal(transaction["amount"])
        if direction not in {"income", "expense"} or amount < 0:
            raise ValueError("Eligible transactions require a valid direction and non-negative amount")
        values = currencies.setdefault(
            currency,
            {
                "income": Decimal("0"),
                "expense": Decimal("0"),
                "income_count": 0,
                "expense_count": 0,
                "spending_categories": {},
            },
        )
        values[direction] += amount
        values[f"{direction}_count"] += 1
        if direction == "expense":
            day_key = (local_date.date().isoformat(), currency)
            day = daily_totals.setdefault(
                day_key, {"income": Decimal("0"), "expense": Decimal("0"), "count": 0}
            )
            day["expense"] += amount
            day["count"] += 1
            month_key = (local_date.strftime("%Y-%m"), currency)
            month = monthly_totals.setdefault(
                month_key, {"income": Decimal("0"), "expense": Decimal("0"), "count": 0}
            )
            month["expense"] += amount
            month["count"] += 1
        else:
            day_key = (local_date.date().isoformat(), currency)
            day = daily_totals.setdefault(
                day_key, {"income": Decimal("0"), "expense": Decimal("0"), "count": 0}
            )
            day["income"] += amount
            day["count"] += 1
            month_key = (local_date.strftime("%Y-%m"), currency)
            month = monthly_totals.setdefault(
                month_key, {"income": Decimal("0"), "expense": Decimal("0"), "count": 0}
            )
            month["income"] += amount
            month["count"] += 1
        if transaction["direction"] == "expense":
            key = (
                currency,
                (transaction.get("description") or "").casefold().strip(),
                str(amount),
            )
            recurring[key] = recurring.get(key, 0) + 1
        if direction == "expense" and (
            currency not in largest or amount > largest[currency][0]
        ):
            largest[currency] = (amount, transaction.get("description", ""))
        if direction == "expense":
            original_category = (transaction.get("category") or "Other Expenses").strip()
            category = CATEGORY_ALIASES.get(
                original_category.casefold(), original_category
            )
            if category not in SPENDING_CATEGORIES:
                category = "Other Expenses"
            values["spending_categories"][category] = (
                values["spending_categories"].get(category, Decimal("0")) + amount
            )

    result = {}
    if period == "all":
        range_start = min(eligible_dates) if eligible_dates else None
        range_end = max(eligible_dates) if eligible_dates else None
        day_count = (
            max((range_end - range_start).days + 1, 1)
            if range_start is not None and range_end is not None
            else 1
        )
        month_count = (
            max(
                (range_end.year - range_start.year) * 12
                + range_end.month
                - range_start.month
                + 1,
                1,
            )
            if range_start is not None and range_end is not None
            else 1
        )
    else:
        local_start = start.astimezone(ZoneInfo(settings.timezone))
        local_end = end.astimezone(ZoneInfo(settings.timezone))
        range_start = local_start.date()
        range_end = (local_end - timedelta(microseconds=1)).date()
        day_count = max((local_end.date() - local_start.date()).days + 1, 1)
        month_count = max(
            (local_end.year - local_start.year) * 12 + local_end.month - local_start.month + 1,
            1,
        )
    for currency, values in currencies.items():
        income = values["income"]
        expense = values["expense"]
        result[currency] = {
            "income": str(income),
            "expense": str(expense),
            "net": str(income - expense),
            "income_count": values["income_count"],
            "expense_count": values["expense_count"],
            "transaction_count": values["income_count"] + values["expense_count"],
            "spending_categories": {
                category: str(amount)
                for category, amount in sorted(values["spending_categories"].items())
            },
            "average_daily_spending": str(
                (expense / Decimal(day_count)).quantize(Decimal("0.01"))
            ),
            "average_monthly_spending": str(
                (expense / Decimal(month_count)).quantize(Decimal("0.01"))
            ),
            "largest_expense": (
                {
                    "amount": str(largest[currency][0]),
                    "description": largest[currency][1],
                }
                if currency in largest
                else None
            ),
            "recurring_expenses": [
                {"description": description, "amount": amount}
                for (entry_currency, description, amount), count in recurring.items()
                if entry_currency == currency and count >= 2
            ],
            "savings_rate": (
                str(
                    ((income - expense) / income * Decimal("100")).quantize(
                        Decimal("0.01")
                    )
                )
                if income
                else None
            ),
        }
    return {
        "period": period,
        "from": range_start.isoformat() if period == "all" and range_start else (
            start.isoformat() if start is not None else None
        ),
        "to": range_end.isoformat() if period == "all" and range_end else (
            end.isoformat() if end is not None else None
        ),
        "currencies": result,
        "daily_breakdown": [
            {
                "date": date,
                "currency": currency,
                "income": str(values["income"]),
                "expense": str(values["expense"]),
                "transaction_count": values["count"],
            }
            for (date, currency), values in sorted(daily_totals.items())
        ]
        if period == "week"
        else [],
        "monthly_breakdown": [
            {
                "month": month,
                "currency": currency,
                "income": str(values["income"]),
                "expense": str(values["expense"]),
                "transaction_count": values["count"],
            }
            for (month, currency), values in sorted(monthly_totals.items())
        ]
        if period in {"all", "year"}
        else [],
    }


async def _fetch_transactions(
    db,
    start: datetime | None,
    end: datetime | None,
    currency: str | None = None,
) -> list[dict]:
    query = eligible_transaction_query()
    if start is not None or end is not None:
        query["occurred_at"] = {}
        if start is not None:
            query["occurred_at"]["$gte"] = start
        if end is not None:
            query["occurred_at"]["$lt"] = end
    if currency:
        query["currency"] = currency
    return await db.transactions.find(
        query,
        {
            "_id": 0,
            "amount": 1,
            "currency": 1,
            "direction": 1,
            "category": 1,
            "description": 1,
            "occurred_at": 1,
            "verification_status": 1,
            "is_deleted": 1,
            "is_internal_transfer": 1,
        },
    ).to_list(length=None)


async def summarize(
    db,
    period: str,
    start_date: date | None = None,
    end_date: date | None = None,
    currency: str | None = None,
):
    start, end = resolve_period_bounds(period, start_date, end_date)
    transactions = await _fetch_transactions(db, start, end, currency)
    summary = summarize_transactions(transactions, period, start, end)
    summary["previous_period_comparison"] = {}
    if period == "month":
        local_start = start.astimezone(ZoneInfo(settings.timezone))
        previous_end_local = local_start
        previous_start_local = (
            previous_end_local - timedelta(days=1)
        ).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        previous_start = previous_start_local.astimezone(timezone.utc)
        previous_end = previous_end_local.astimezone(timezone.utc)
        previous_rows = await _fetch_transactions(
            db, previous_start, previous_end, currency
        )
        previous = summarize_transactions(
            previous_rows, "previous_month", previous_start, previous_end
        )["currencies"]
        for currency in set(summary["currencies"]) | set(previous):
            current_values = summary["currencies"].get(currency, {})
            previous_values = previous.get(currency, {})
            summary["previous_period_comparison"][currency] = {
                metric: str(
                    Decimal(current_values.get(metric, "0"))
                    - Decimal(previous_values.get(metric, "0"))
                )
                for metric in ("income", "expense", "net")
            }
    return summary
