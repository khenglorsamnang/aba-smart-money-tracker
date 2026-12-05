import logging
from datetime import datetime, time
from decimal import Decimal
from zoneinfo import ZoneInfo

from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes
from telegram.error import TelegramError
from app.api_client import APIUnavailableError, get_api_json
from app.config import settings
from app.logging_config import configure_logging
from app.telegram_service import configured_chat_id


configure_logging()
logger = logging.getLogger(__name__)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_chat is None or update.message is None:
        return
    chat_id = update.effective_chat.id
    await update.message.reply_text(
        "ABA Smart Money Tracker is ready.\n"
        f"Your Telegram Chat ID: {chat_id}\n\n"
        "Add this ID to TELEGRAM_CHAT_ID in .env, then restart the bot and backend.\n"
        "Commands: /today /week /month /year /balance /history /help"
    )


async def _authorized(update: Update) -> bool:
    if update.message is None or update.effective_chat is None or update.effective_user is None:
        return False

    configured_chat_id = settings.telegram_chat_id.strip()
    if not configured_chat_id:
        await update.message.reply_text(
            "Reports are not configured yet. Set TELEGRAM_CHAT_ID in .env and restart the bot."
        )
        return False
    try:
        expected_chat_id = int(configured_chat_id)
        if expected_chat_id == 0:
            raise ValueError
    except ValueError:
        logger.error("TELEGRAM_CHAT_ID must be a non-zero integer")
        await update.message.reply_text("The bot's chat ID configuration is invalid.")
        return False

    configured_user_ids = [
        value.strip()
        for value in settings.telegram_allowed_user_ids.split(",")
        if value.strip()
    ]
    try:
        allowed_user_ids = {int(value) for value in configured_user_ids}
        if any(user_id <= 0 for user_id in allowed_user_ids):
            raise ValueError
    except ValueError:
        logger.error("TELEGRAM_ALLOWED_USER_IDS contains an invalid user ID")
        await update.message.reply_text("The bot's allowed-user configuration is invalid.")
        return False
    if (
        update.effective_chat.id != expected_chat_id
        or (
            allowed_user_ids
            and update.effective_user.id not in allowed_user_ids
        )
    ):
        await update.message.reply_text("You are not authorized to view this tracker.")
        return False
    return True


async def _api_reply(update: Update, path: str):
    try:
        return await get_api_json(path)
    except APIUnavailableError:
        logger.warning("Local API request failed for %s", path)
        if update.message is not None:
            await update.message.reply_text(
                "The tracker API is temporarily unavailable. Please try again shortly."
            )
        return None


async def report(update: Update, context: ContextTypes.DEFAULT_TYPE, period: str) -> None:
    if not await _authorized(update):
        return
    data = await _api_reply(update, f"/api/v1/analytics/{period}")
    if data is None or update.message is None:
        return
    await update.message.reply_text(_format_report(data, period))


def _format_report(data: dict, period: str) -> str:
    lines = [f"ABA MONEY REPORT — {period.upper()}"]
    if not data["currencies"]:
        lines.append("No transactions found for this period.")
    for currency, values in data["currencies"].items():
        savings_rate = (
            f"{Decimal(str(values['savings_rate'])):.2f}"
            if values["savings_rate"] is not None
            else "N/A"
        )
        lines += [
            f"\n{currency}",
            f"Income: +{Decimal(str(values['income'])):,.2f}",
            f"Expense: -{Decimal(str(values['expense'])):,.2f}",
            f"Net: {Decimal(str(values['net'])):,.2f}",
            f"Transactions: {values['income_count'] + values['expense_count']}",
            f"Savings rate: {savings_rate}%",
        ]
        if values["spending_categories"]:
            lines.append("Spending categories:")
            lines.extend(
                f"  {category}: {Decimal(str(amount)):,.2f} {currency}"
                for category, amount in values["spending_categories"].items()
            )
    return "\n".join(lines)


async def _scheduled_report(
    context: ContextTypes.DEFAULT_TYPE,
    period: str,
    monthly_only: bool = False,
) -> None:
    chat_id = configured_chat_id()
    if chat_id is None:
        return
    if monthly_only and datetime.now(ZoneInfo(settings.timezone)).day != 1:
        return
    try:
        data = await get_api_json(f"/api/v1/analytics/{period}")
    except APIUnavailableError:
        logger.warning("Scheduled %s report skipped because the local API is unavailable", period)
        return
    try:
        await context.bot.send_message(
            chat_id=chat_id,
            text=_format_report(data, period),
        )
    except TelegramError:
        logger.warning("Scheduled %s Telegram report could not be delivered", period)


async def weekly_report_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    await _scheduled_report(context, "week")


async def monthly_report_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    await _scheduled_report(context, "month", monthly_only=True)


async def history(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _authorized(update):
        return
    rows = await _api_reply(update, "/api/v1/transactions?limit=10")
    if rows is None or update.message is None:
        return
    if not rows:
        await update.message.reply_text("No transactions yet.")
        return
    lines = ["LATEST TRANSACTIONS"]
    for tx in rows:
        sign = "+" if tx["direction"] == "income" else "-"
        lines.append(
            f"{sign}{Decimal(str(tx['amount'])):,.2f} {tx['currency']} — {tx['description']}"
        )
    await update.message.reply_text("\n".join(lines))


async def balance(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _authorized(update):
        return
    data = await _api_reply(update, "/api/v1/balance")
    if data is None or update.message is None:
        return
    if not data["verified"] or not data["balances"]:
        await update.message.reply_text("No verified balance data is available.")
        return
    lines = ["VERIFIED BALANCES"]
    for currency, values in data["balances"].items():
        lines.append(f"{Decimal(str(values['amount'])):,.2f} {currency}")
        lines.append(f"Updated: {values['updated_at']}")
    await update.message.reply_text("\n".join(lines))


async def categories(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _authorized(update):
        return
    data = await _api_reply(update, "/api/v1/analytics/categories?period=month")
    if data is None or update.message is None:
        return
    lines = ["MONTHLY SPENDING CATEGORIES"]
    if not data:
        lines.append("No categorized expenses found.")
    for currency, category_totals in data.items():
        lines.append(f"\n{currency}")
        lines.extend(
            f"{category}: {Decimal(str(amount)):,.2f}"
            for category, amount in category_totals.items()
        )
    await update.message.reply_text("\n".join(lines))


async def top_expenses(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _authorized(update):
        return
    data = await _api_reply(update, "/api/v1/analytics/top-expenses?period=month&limit=5")
    if data is None or update.message is None:
        return
    lines = ["TOP MONTHLY EXPENSES"]
    if not any(data.values()):
        lines.append("No expenses found.")
    for currency, expenses in data.items():
        lines.append(f"\n{currency}")
        lines.extend(
            f"{item['category']}: {Decimal(str(item['amount'])):,.2f}"
            for item in expenses
        )
    await update.message.reply_text("\n".join(lines))


async def import_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message is not None:
        await update.message.reply_text(
            "Statement import: upload an authorized ABA PDF in the dashboard, review every "
            "extracted field, then confirm. OCR and unsupported layouts require manual review. "
            "Never provide your ABA password, PIN, or OTP."
        )


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message is not None:
        await update.message.reply_text(
            "/start - Set up the bot\n"
            "/help - Show commands\n"
            "/today - Today's income and expenses\n"
            "/week - This week's report\n"
            "/month - This month's report\n"
            "/year - This year's report\n"
            "/balance - Verified balances, if available\n"
            "/history - Recent transactions\n"
            "/categories - Monthly expense categories\n"
            "/top_expenses - Highest spending categories\n"
            "/import_help - Safe statement-import guidance\n"
            "Weekly reports are sent Monday at 08:00; monthly reports on day 1 at 08:00."
        )


def _report_handler(period: str):
    async def handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await report(update, context, period)

    return handler


def build_telegram_application(token: str | None = None) -> Application:
    bot_token = token or settings.telegram_bot_token
    if not bot_token:
        raise RuntimeError("Set TELEGRAM_BOT_TOKEN in the environment")
    app = Application.builder().token(bot_token).build()
    app.add_handler(CommandHandler("start", start))
    for period in ("today", "week", "month", "year"):
        app.add_handler(CommandHandler(period, _report_handler(period)))
    app.add_handler(CommandHandler("balance", balance))
    app.add_handler(CommandHandler("categories", categories))
    app.add_handler(CommandHandler("top_expenses", top_expenses))
    app.add_handler(CommandHandler("import_help", import_help))
    app.add_handler(CommandHandler("history", history))
    app.add_handler(CommandHandler("help", help_cmd))
    if app.job_queue is None:
        raise RuntimeError(
            "python-telegram-bot JobQueue support is required for scheduled reports"
        )

    weekly_report_time = time(
        hour=settings.telegram_weekly_report_hour,
        tzinfo=ZoneInfo(settings.timezone),
    )
    monthly_report_time = time(
        hour=settings.telegram_monthly_report_hour,
        tzinfo=ZoneInfo(settings.timezone),
    )
    if not app.job_queue.get_jobs_by_name("weekly-financial-report"):
        app.job_queue.run_daily(
            weekly_report_job,
            time=weekly_report_time,
            days=(0,),
            name="weekly-financial-report",
        )
    if not app.job_queue.get_jobs_by_name("monthly-financial-report"):
        app.job_queue.run_monthly(
            monthly_report_job,
            when=monthly_report_time,
            day=1,
            name="monthly-financial-report",
        )
    return app


def main() -> None:
    raise RuntimeError(
        "Run the combined service with: uvicorn app.main:app --host 0.0.0.0 --port 8000"
    )


if __name__ == "__main__":
    main()
