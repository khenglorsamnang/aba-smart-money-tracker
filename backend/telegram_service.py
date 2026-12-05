import asyncio
import html
import logging
from datetime import datetime, time, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from bson.decimal128 import Decimal128
from telegram import Bot
from telegram.error import TelegramError

from app.config import settings
from app.services.transaction_description import (
    ParsedTransactionDescription,
    parse_transaction_description,
    sanitize_counterparty,
)


logger = logging.getLogger(__name__)


def money(amount: Decimal | Decimal128 | float | str, currency: str) -> str:
    value = _decimal_amount(amount)
    return f"{abs(value):,.2f} {currency}"


def _decimal_amount(amount: Decimal | Decimal128 | float | str) -> Decimal:
    return amount.to_decimal() if isinstance(amount, Decimal128) else Decimal(str(amount))


def format_transaction_amount(
    amount: Decimal | Decimal128 | float | str,
    direction: str,
) -> str:
    if direction not in {"income", "expense"}:
        raise ValueError("Transaction direction must be income or expense")
    sign = "+" if direction == "income" else "-"
    return f"{sign}{abs(_decimal_amount(amount)):,.2f}"


def _as_utc_datetime(value: object) -> datetime | None:
    if isinstance(value, datetime):
        result = value
    elif isinstance(value, str):
        try:
            result = datetime.fromisoformat(value)
        except ValueError:
            return None
    else:
        return None
    if result.tzinfo is None or result.utcoffset() is None:
        result = result.replace(tzinfo=timezone.utc)
    return result.astimezone(timezone.utc)


def transaction_display_datetime(
    transaction: dict,
    parsed_description: ParsedTransactionDescription,
) -> tuple[datetime | None, bool]:
    local_zone = ZoneInfo(settings.timezone)
    timestamp = _as_utc_datetime(transaction.get("occurred_at"))
    if timestamp is None:
        timestamp = _as_utc_datetime(transaction.get("transaction_date"))
    description_timestamp = parsed_description.occurred_at
    precision = transaction.get("occurred_at_precision")

    if timestamp is not None:
        local_timestamp = timestamp.astimezone(local_zone)
        if precision in {"minute", "second"}:
            return local_timestamp, True
        is_midnight = local_timestamp.timetz().replace(tzinfo=None) == time.min
        if not is_midnight and precision != "date":
            return local_timestamp, True
        if description_timestamp is not None:
            description_local = description_timestamp.astimezone(local_zone)
            if description_local.date() == local_timestamp.date():
                return description_local, True
            return local_timestamp, False
        if (
            parsed_description.transaction_time is not None
            and (
                parsed_description.transaction_date is None
                or parsed_description.transaction_date == local_timestamp.date()
            )
        ):
            return (
                datetime.combine(
                    local_timestamp.date(),
                    parsed_description.transaction_time,
                    tzinfo=local_zone,
                ),
                True,
            )
        return local_timestamp, False

    if description_timestamp is not None:
        return description_timestamp.astimezone(local_zone), True
    if parsed_description.transaction_date is not None:
        return (
            datetime.combine(
                parsed_description.transaction_date,
                time.min,
                tzinfo=local_zone,
            ),
            False,
        )
    return None, False


def _format_transaction_date(
    occurred_at: datetime | None,
    includes_time: bool,
) -> str:
    if occurred_at is None:
        return "Unavailable"
    local = occurred_at.astimezone(ZoneInfo(settings.timezone))
    result = f"{local.strftime('%b')} {local.day}, {local.year}"
    if includes_time:
        result += f" · {local.strftime('%I:%M %p').lstrip('0')}"
    return result


def configured_chat_id() -> int | None:
    if not settings.telegram_bot_token or not settings.telegram_chat_id:
        return None
    try:
        chat_id = int(settings.telegram_chat_id)
        if chat_id == 0:
            raise ValueError
    except ValueError:
        return None
    return chat_id


async def _send_text(chat_id: int, text: str) -> int | bool:
    retries = max(settings.telegram_notification_retries, 0)
    for attempt in range(retries + 1):
        try:
            async with Bot(settings.telegram_bot_token) as bot:
                message = await bot.send_message(
                    chat_id=chat_id,
                    text=text,
                    parse_mode="HTML",
                )
            return getattr(message, "message_id", True)
        except TelegramError:
            if attempt == retries:
                raise
            await asyncio.sleep(
                max(settings.telegram_retry_delay_seconds, 0) * (2**attempt)
            )
    return False


async def send_transaction_alert(tx: dict) -> int | bool | None:
    if (
        tx.get("verification_status") not in {"reviewed", "statement_confirmed"}
        or tx.get("is_test_event")
        or tx.get("is_deleted")
    ):
        logger.info("Skipping transaction alert because the transaction is not verified")
        return None
    chat_id = configured_chat_id()
    if chat_id is None:
        logger.info("Skipping transaction alert because Telegram is not configured")
        return None
    direction = tx.get("direction")
    if direction not in {"income", "expense"}:
        raise ValueError("Transaction direction must be income or expense")
    currency = tx.get("currency")
    if currency not in {"KHR", "USD"}:
        raise ValueError("Transaction currency must be KHR or USD")
    is_income = direction == "income"
    label = "MONEY IN" if is_income else "MONEY OUT"
    marker = "🟢" if is_income else "🔴"
    raw_description = str(
        tx.get("original_description") or tx.get("description") or ""
    )
    parsed_description = parse_transaction_description(
        raw_description,
        direction=direction,
        reference_number=(
            tx.get("external_reference")
            or tx.get("reference_number")
        ),
    )
    counterparty = parsed_description.counterparty or sanitize_counterparty(
        tx.get("counterparty")
    )
    saved_description = str(tx.get("description") or "").strip()
    display_description = (
        saved_description
        if saved_description and saved_description != raw_description.strip()
        else parsed_description.description
    )
    reference = (
        str(tx.get("external_reference") or "").strip()
        or str(tx.get("reference_number") or "").strip()
        or parsed_description.reference_number
    )
    occurred_at, includes_time = transaction_display_datetime(
        tx,
        parsed_description,
    )
    text = (
        "💳 <b>ABA SMART MONEY TRACKER</b>\n\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"{marker} <b>{label}</b>\n\n"
        f"{'💚' if is_income else '💸'} "
        f"<b>{format_transaction_amount(tx['amount'], direction)} "
        f"{html.escape(currency)}</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
    )
    if counterparty:
        party_label = "From:" if is_income else "To:"
        party_icon = "👤" if is_income else "🏪"
        text += f"{party_icon} <b>{party_label}</b> {html.escape(counterparty)}\n\n"
    text += (
        f"📝 <b>Description:</b>\n{html.escape(display_description or '-')}\n\n"
        f"📅 <b>Date:</b> "
        f"{html.escape(_format_transaction_date(occurred_at, includes_time))}"
    )
    if reference:
        text += f"\n\n🔖 <b>Reference:</b>\n{html.escape(str(reference))}"
    text += (
        "\n\n━━━━━━━━━━━━━━━━━━\n"
        f"{'✅ Incoming transaction recorded' if is_income else '📤 Outgoing transaction recorded'}"
    )
    return await _send_text(chat_id, text)


async def send_money_in(tx: dict) -> int | bool | None:
    if tx.get("direction") != "income":
        raise ValueError("Money-in alerts require an income transaction")
    return await send_transaction_alert(tx)


async def send_money_out(tx: dict) -> int | bool | None:
    if tx.get("direction") != "expense":
        raise ValueError("Money-out alerts require an expense transaction")
    return await send_transaction_alert(tx)


async def send_import_alert(
    statement_id: str,
    imported_count: int,
    duplicate_count: int,
) -> int | bool | None:
    chat_id = configured_chat_id()
    if chat_id is None:
        logger.info("Skipping import alert because Telegram is not configured")
        return None
    text = (
        "<b>ABA SMART MONEY TRACKER</b>\n\n"
        "<b>STATEMENT IMPORT COMPLETED</b>\n"
        f"Imported transactions: {imported_count}\n"
        f"Duplicates skipped: {duplicate_count}\n"
        f"Import reference: {html.escape(statement_id)}"
    )
    return await _send_text(chat_id, text)


async def send_import_summary(
    statement_id: str, imported_count: int, duplicate_count: int
) -> int | bool | None:
    return await send_import_alert(statement_id, imported_count, duplicate_count)


async def send_system_alert(message: str) -> int | bool | None:
    chat_id = configured_chat_id()
    if chat_id is None:
        logger.info("Skipping system alert because Telegram is not configured")
        return None
    return await _send_text(
        chat_id,
        "<b>ABA SMART MONEY SYSTEM ALERT</b>\n\n"
        f"{html.escape(message)}",
    )
