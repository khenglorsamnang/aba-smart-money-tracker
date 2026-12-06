import logging
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from bson import ObjectId
from bson.errors import InvalidId
from pymongo import ReturnDocument
from pymongo.errors import PyMongoError
from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes, CallbackQueryHandler
from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import Conflict, TelegramError
from app.api_client import APIUnavailableError, get_api_json
from app.config import settings
from app.database import db
from app.logging_config import configure_logging
from app.rbac import get_active_admin, permission_allowed
from app.telegram_service import configured_chat_id
from app.services.store_notifications import enqueue_store_notification


configure_logging()
logger = logging.getLogger(__name__)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_chat is None or update.message is None:
        return
    chat_id = update.effective_chat.id
    await update.message.reply_text(
        "Fashion Store bot is ready.\n"
        f"Your Telegram Chat ID: {chat_id}\n\n"
        "Commands: /orders /products /stock /sales [today|week|month|all] "
        "/today /week /month /customers /lowstock /help"
    )


async def _authorized(update: Update, *, notify: bool = True) -> bool:
    if update.message is None or update.effective_chat is None or update.effective_user is None:
        return False

    configured_chat_id = settings.telegram_chat_id.strip()
    if not configured_chat_id:
        if notify:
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
        if notify:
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
        if notify:
            await update.message.reply_text("The bot's allowed-user configuration is invalid.")
        return False
    if (
        update.effective_chat.id != expected_chat_id
        or (
            allowed_user_ids
            and update.effective_user.id not in allowed_user_ids
        )
    ):
        if notify:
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
    finance_authorized = await _authorized(update, notify=False)
    store_admin = await _store_admin_authorized(
        update,
        "reports.read",
        notify=False,
    )
    if not finance_authorized and not store_admin:
        await _authorized(update)
        return
    if update.message is None:
        return
    messages = []
    if finance_authorized:
        data = await _api_reply(update, f"/api/v1/analytics/{period}")
        if data is not None:
            messages.append(_format_report(data, period))
    if store_admin and period in {"today", "week", "month"}:
        try:
            messages.append(await _format_store_sales_report(period))
        except PyMongoError as exc:
            logger.warning("Telegram period sales report failed (%s)", type(exc).__name__)
            messages.append("Store sales report is temporarily unavailable.")
    if messages:
        await update.message.reply_text("\n\n".join(messages))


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
            "/sales [today|week|month|all] - Paid store sales summary\n"
            "/orders - Store orders and available actions\n"
            "/products - Product search and stock summary\n"
            "/stock - Inventory summary and low-stock variants\n"
            "/customers - Recent store customers\n"
            "/lowstock - Low-stock variants\n"
            "/year - This year's report\n"
            "/balance - Verified balances, if available\n"
            "/history - Recent transactions\n"
            "/categories - Monthly expense categories\n"
            "/top_expenses - Highest spending categories\n"
            "/import_help - Safe statement-import guidance\n"
            "Weekly reports are sent Monday at 08:00; monthly reports on day 1 at 08:00."
        )


def _admin_reply_target(update: Update):
    if update.message is not None:
        return update.message
    if update.callback_query is not None:
        return update.callback_query.message
    return None


async def _store_admin_authorized(
    update: Update,
    permission: str = "orders.read",
    *,
    notify: bool = True,
) -> dict | None:
    if update.effective_user is None:
        return None
    target = _admin_reply_target(update)
    try:
        admin = await get_active_admin(update.effective_user.id)
    except PyMongoError as exc:
        logger.warning("Telegram admin lookup failed (%s)", type(exc).__name__)
        if target is not None and notify:
            await target.reply_text("Admin authorization is temporarily unavailable.")
        return None
    if not admin:
        if target is not None and notify:
            await target.reply_text("You are not authorized to administer the store.")
        return None
    if not permission_allowed(admin, permission):
        if target is not None and notify:
            await target.reply_text(f"Permission required: {permission}")
        return None
    return admin


async def store_orders(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    admin = await _store_admin_authorized(update, "orders.read")
    if not admin or update.message is None:
        return
    query = {}
    if admin and admin.get("role") == "staff":
        query["assigned_admin_id"] = update.effective_user.id
    try:
        orders = await db.orders.find(query).sort("created_at", -1).limit(10).to_list(10)
    except PyMongoError as exc:
        logger.warning("Telegram order listing failed (%s)", type(exc).__name__)
        await update.message.reply_text("Orders are temporarily unavailable.")
        return
    if not orders:
        await update.message.reply_text("No orders found.")
        return
    for order in orders:
        order_id = str(order["_id"])
        text = (
            f"#{order.get('order_number', order_id)} — {order.get('order_status', 'UNKNOWN')}\n"
            f"Total: {order.get('total', 0)} {order.get('currency', 'USD')}\n"
            f"Items: {sum(item.get('quantity', 0) for item in order.get('items', []))}"
        )
        buttons = [[InlineKeyboardButton("View Details", callback_data=f"store:view:{order_id}")]]
        if order.get("order_status") == "PENDING":
            buttons.append([
                InlineKeyboardButton("Confirm", callback_data=f"store:confirm:{order_id}"),
                InlineKeyboardButton("Reject", callback_data=f"store:reject:{order_id}"),
            ])
        elif order.get("order_status") == "CONFIRMED":
            buttons.append([
                InlineKeyboardButton("Processing", callback_data=f"store:process:{order_id}"),
            ])
        elif order.get("order_status") == "PROCESSING":
            buttons.append([
                InlineKeyboardButton("Mark Packed", callback_data=f"store:pack:{order_id}"),
            ])
        elif order.get("order_status") == "PACKED":
            buttons.append([
                InlineKeyboardButton("Ship", callback_data=f"store:ship:{order_id}"),
            ])
        elif order.get("order_status") == "SHIPPED":
            buttons.append([
                InlineKeyboardButton("Complete", callback_data=f"store:complete:{order_id}"),
            ])
        await update.message.reply_text(
            text,
            reply_markup=InlineKeyboardMarkup(buttons),
        )


async def store_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None:
        return
    await query.answer()
    if query.data == "store:help":
        await query.edit_message_text(
            "Admin commands: /orders /products /stock /sales [today|week|month|all] "
            "/today /week /month /help"
        )
        return

    action_map = {
        "view": ("orders.read", None),
        "confirm": ("orders.confirm", ("CONFIRMED", {"PENDING"})),
        "reject": ("orders.reject", ("CANCELLED", {"PENDING", "CONFIRMED"})),
        "process": ("orders.confirm", ("PROCESSING", {"CONFIRMED"})),
        "pack": ("orders.pack", ("PACKED", {"PROCESSING"})),
        "ship": ("orders.ship", ("SHIPPED", {"PROCESSING", "PACKED"})),
        "complete": ("orders.complete", ("COMPLETED", {"SHIPPED"})),
    }
    parts = (query.data or "").split(":")
    if len(parts) != 3 or parts[0] != "store" or parts[1] not in action_map:
        await query.edit_message_text("This action is invalid or expired.")
        return
    action = parts[1]
    admin = await _store_admin_authorized(update, action_map[action][0])
    if not admin:
        return
    try:
        order_id = ObjectId(parts[2])
    except (InvalidId, TypeError):
        await query.edit_message_text("Order not found.")
        return
    try:
        order = await db.orders.find_one({"_id": order_id})
        if not order:
            await query.edit_message_text("Order not found.")
            return
        if (
            admin.get("role") == "staff"
            and order.get("assigned_admin_id") != update.effective_user.id
        ):
            await query.edit_message_text("Order not found.")
            return
        if action == "view":
            await query.edit_message_text(
                f"#{order.get('order_number', str(order_id))}\n"
                f"Status: {order.get('order_status', 'UNKNOWN')}\n"
                f"Payment: {order.get('payment_status', 'UNKNOWN')}\n"
                f"Total: {order.get('total', 0)} {order.get('currency', 'USD')}\n"
                f"Items: {sum(item.get('quantity', 0) for item in order.get('items', []))}"
            )
            return
        new_status, allowed_statuses = action_map[action][1]
        old_status = order.get("order_status")
        if old_status not in allowed_statuses:
            await query.edit_message_text("This order action is no longer available.")
            return
        updated = await db.orders.find_one_and_update(
            {"_id": order_id, "order_status": old_status},
            {
                "$set": {
                    "order_status": new_status,
                    "updated_at": datetime.now(timezone.utc),
                },
                "$push": {
                    "timeline": {
                        "status": new_status,
                        "actor_id": update.effective_user.id,
                        "created_at": datetime.now(timezone.utc),
                    }
                },
            },
            return_document=ReturnDocument.AFTER,
        )
        if not updated:
            await query.edit_message_text("Order was changed by another admin; refresh orders.")
            return
        await db.audit_logs.insert_one({
            "actor_id": update.effective_user.id,
            "action": "order.status.update",
            "target_type": "order",
            "target_id": str(order_id),
            "metadata": {"old_status": old_status, "order_status": new_status},
            "created_at": datetime.now(timezone.utc),
        })
        notification_type = {
            "CONFIRMED": "order.confirmed",
            "SHIPPED": "order.shipped",
            "COMPLETED": "order.completed",
            "CANCELLED": "order.rejected",
        }.get(new_status)
        if notification_type:
            shipping_address = order.get("shipping_address") or {}
            await enqueue_store_notification(
                f"{order_id}:status:{new_status}",
                notification_type,
                {
                    "order_id": str(order_id),
                    "order_number": order.get("order_number"),
                    "customer_name": shipping_address.get("name"),
                    "phone": shipping_address.get("phone"),
                    "total": order.get("total"),
                    "currency": order.get("currency", "USD"),
                    "payment_status": order.get("payment_status"),
                    "order_status": new_status,
                },
            )
        stock_release_failed = False
        if new_status in {"CANCELLED", "REJECTED"}:
            for item in order.get("items", []):
                try:
                    variant_id = ObjectId(item["variant_id"])
                except (KeyError, TypeError, ValueError):
                    logger.error("Cancelled order has an invalid variant reference")
                    stock_release_failed = True
                    continue
                result = await db.product_variants.update_one(
                    {
                        "_id": variant_id,
                        "reserved_stock": {"$gte": item.get("quantity", 0)},
                    },
                    {"$inc": {"reserved_stock": -item.get("quantity", 0)}},
                )
                if result.matched_count != 1:
                    logger.error("Could not release reserved stock for cancelled order")
                    stock_release_failed = True
        confirmation = f"Order updated: {old_status} → {new_status}"
        if stock_release_failed:
            confirmation += "\nStock reservation needs manual review."
        await query.edit_message_text(confirmation)
    except PyMongoError as exc:
        logger.warning("Telegram order action failed (%s)", type(exc).__name__)
        await query.edit_message_text("Order action failed; retry or use the admin dashboard.")


async def store_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _store_admin_authorized(update, "products.read") or update.message is None:
        return
    search = " ".join(context.args).strip()
    query = {"status": "active"}
    if search:
        query["$text"] = {"$search": search}
    try:
        products = await db.products.find(query).sort("created_at", -1).limit(10).to_list(10)
        if not products:
            await update.message.reply_text("No matching products found.")
            return
        for product in products:
            variants = await db.product_variants.find(
                {"product_id": product["_id"], "active": True}
            ).to_list(200)
            category_id = product.get("category_id")
            category_lookup = [category_id] if category_id is not None else []
            if isinstance(category_id, str) and ObjectId.is_valid(category_id):
                category_lookup.append(ObjectId(category_id))
            category = (
                await db.categories.find_one({"_id": {"$in": category_lookup}})
                if category_lookup
                else None
            )
            stock = sum(
                max(0, item.get("stock", 0) - item.get("reserved_stock", 0))
                for item in variants
            )
            name = product.get("name_en") or product.get("name_km") or "Unnamed product"
            price = product.get("sale_price") or product.get("base_price", 0)
            category_name = (
                category.get("name_en") or category.get("name") if category else "Unknown"
            )
            await update.message.reply_text(
                f"{name}\nCategory: {category_name}\n"
                f"SKU: {', '.join(item.get('sku', '') for item in variants[:5]) or 'N/A'}\n"
                f"Price: {price} {product.get('currency', 'USD')}\n"
                f"Available stock: {stock}\nStatus: {product.get('status', 'UNKNOWN')}"
            )
    except PyMongoError as exc:
        logger.warning("Telegram product listing failed (%s)", type(exc).__name__)
        await update.message.reply_text("Products are temporarily unavailable.")


async def store_stock(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _store_admin_authorized(update, "inventory.read") or update.message is None:
        return
    try:
        summary, low = await _inventory_summary()
    except PyMongoError as exc:
        logger.warning("Telegram inventory summary failed (%s)", type(exc).__name__)
        await update.message.reply_text("Inventory is temporarily unavailable.")
        return
    low_items = [
        f"{item['name']} ({item['sku']}): {item['available']} available"
        for item in low[:10]
    ]
    await update.message.reply_text(
        f"Active variants: {summary['variants']}\n"
        f"Available units: {summary['available']}\n"
        f"Low-stock variants: {summary['low']}\n"
        f"Out of stock: {summary['out']}\n"
        "Low stock:\n"
        + ("\n".join(low_items) if low_items else "None")
    )


async def _inventory_summary() -> tuple[dict, list[dict]]:
    variants = await db.product_variants.find({"active": True}).to_list(20000)
    product_ids = list({item["product_id"] for item in variants if item.get("product_id")})
    products = await db.products.find(
        {"_id": {"$in": product_ids}},
        {"name_en": 1, "name_km": 1, "low_stock_threshold": 1},
    ).to_list(max(len(product_ids), 1))
    products_by_id = {item["_id"]: item for item in products}
    summary = {"variants": 0, "available": 0, "low": 0, "out": 0}
    low = []
    for variant in variants:
        product = products_by_id.get(variant.get("product_id"), {})
        available = max(
            0,
            variant.get("stock", 0) - variant.get("reserved_stock", 0),
        )
        threshold = product.get("low_stock_threshold", 5)
        summary["variants"] += 1
        summary["available"] += available
        if available <= threshold:
            summary["low"] += 1
            low.append({
                "name": product.get("name_en") or product.get("name_km") or "Product",
                "sku": variant.get("sku") or "N/A",
                "available": available,
                "threshold": threshold,
            })
        if available == 0:
            summary["out"] += 1
    low.sort(key=lambda item: item["available"])
    return summary, low


def _store_period_match(period: str) -> dict:
    now_local = datetime.now(ZoneInfo(settings.timezone))
    if period == "today":
        start_local = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
    elif period == "week":
        start_local = (now_local - timedelta(days=now_local.weekday())).replace(
            hour=0,
            minute=0,
            second=0,
            microsecond=0,
        )
    elif period == "month":
        start_local = now_local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    else:
        start_local = None

    match = {"order_status": {"$nin": ["CANCELLED", "REJECTED"]}}
    if start_local is not None:
        match["created_at"] = {
            "$gte": start_local.astimezone(timezone.utc),
            "$lte": now_local.astimezone(timezone.utc),
        }
    return match


async def _format_store_sales_report(period: str) -> str:
    match = _store_period_match(period)
    paid_match = {**match, "payment_status": "PAID"}
    pending_match = {**match, "payment_status": "PENDING"}
    paid = await db.orders.aggregate([
        {"$match": paid_match},
        {"$group": {"_id": None, "revenue": {"$sum": "$total"}, "orders": {"$sum": 1}}},
    ]).to_list(1)
    total_orders = await db.orders.count_documents(match)
    pending_payments = await db.orders.count_documents(pending_match)
    best_sellers = await db.orders.aggregate([
        {"$match": paid_match},
        {"$unwind": "$items"},
        {
            "$group": {
                "_id": {
                    "$ifNull": [
                        "$items.name_en",
                        {"$ifNull": ["$items.sku", "Unknown product"]},
                    ]
                },
                "quantity": {"$sum": "$items.quantity"},
            }
        },
        {"$sort": {"quantity": -1}},
        {"$limit": 5},
    ]).to_list(5)
    summary = paid[0] if paid else {"revenue": 0, "orders": 0}
    revenue = Decimal(str(summary["revenue"]))
    paid_orders = summary["orders"]
    average = revenue / paid_orders if paid_orders else Decimal("0")
    best_lines = [f"{item['_id']}: {item['quantity']}" for item in best_sellers]
    return (
        f"ALL FASHION SALES — {period.upper()}\n"
        f"Revenue: {revenue:,.2f} USD\n"
        f"Orders: {total_orders}\n"
        f"Paid orders: {paid_orders}\n"
        f"Pending payments: {pending_payments}\n"
        f"Average order value: {average:,.2f} USD\n"
        f"Best sellers (units):\n{chr(10).join(best_lines) if best_lines else 'No paid items.'}\n"
        f"Timezone: {settings.timezone}"
    )


async def store_sales(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _store_admin_authorized(update, "reports.read") or update.message is None:
        return
    requested_period = context.args[0].lower() if context.args else "all"
    if requested_period not in {"today", "week", "month", "all"}:
        await update.message.reply_text("Usage: /sales [today|week|month|all]")
        return
    try:
        text = await _format_store_sales_report(requested_period)
    except PyMongoError as exc:
        logger.warning("Telegram sales report failed (%s)", type(exc).__name__)
        await update.message.reply_text("Sales report is temporarily unavailable.")
        return
    await update.message.reply_text(text)


async def store_customers(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _store_admin_authorized(update, "customers.read") or update.message is None:
        return
    try:
        count = await db.users.count_documents({"status": {"$ne": "blocked"}})
        users = await db.users.find(
            {"status": {"$ne": "blocked"}},
            {"first_name": 1, "last_name": 1, "username": 1},
        ).sort("created_at", -1).limit(10).to_list(10)
    except PyMongoError as exc:
        logger.warning("Telegram customer listing failed (%s)", type(exc).__name__)
        await update.message.reply_text("Customer data is temporarily unavailable.")
        return
    lines = [f"Customers: {count}"]
    lines.extend(
        " ".join(filter(None, [user.get("first_name"), user.get("last_name")]))
        or (f"@{user['username']}" if user.get("username") else "Telegram customer")
        for user in users
    )
    await update.message.reply_text("\n".join(lines))


async def store_lowstock(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _store_admin_authorized(update, "inventory.read") or update.message is None:
        return
    try:
        _, low = await _inventory_summary()
    except PyMongoError as exc:
        logger.warning("Telegram low-stock listing failed (%s)", type(exc).__name__)
        await update.message.reply_text("Low-stock data is temporarily unavailable.")
        return
    if not low:
        await update.message.reply_text("No low-stock variants.")
        return
    lines = ["LOW-STOCK VARIANTS (up to 20)"]
    lines.extend(
        f"{item['name']} ({item['sku']}): {item['available']} available "
        f"(threshold {item['threshold']})"
        for item in low[:20]
    )
    await update.message.reply_text("\n".join(lines))


def _report_handler(period: str):
    async def handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await report(update, context, period)

    return handler


async def telegram_error_handler(
    update: object,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:
    error = context.error
    if isinstance(error, Conflict):
        logger.error(
            "Telegram polling conflict; ensure only one polling process is running"
        )
    elif isinstance(error, TelegramError):
        logger.warning(
            "Telegram API request failed (%s)",
            type(error).__name__,
        )
    else:
        logger.error(
            "Telegram update handler failed (%s)",
            type(error).__name__ if error is not None else "unknown",
        )


def telegram_polling_error(error: TelegramError) -> None:
    if isinstance(error, Conflict):
        logger.error(
            "Telegram polling conflict; ensure only one polling process is running"
        )
    else:
        logger.warning(
            "Telegram polling request failed (%s)",
            type(error).__name__,
        )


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
    app.add_handler(CommandHandler("orders", store_orders))
    app.add_handler(CommandHandler("products", store_status))
    app.add_handler(CommandHandler("stock", store_stock))
    app.add_handler(CommandHandler("sales", store_sales))
    app.add_handler(CommandHandler("customers", store_customers))
    app.add_handler(CommandHandler("lowstock", store_lowstock))
    app.add_handler(CallbackQueryHandler(store_callback, pattern=r"^store:"))
    app.add_error_handler(telegram_error_handler)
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
