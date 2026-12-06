import logging
from datetime import datetime, timedelta, timezone

from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import TelegramError

from app.config import settings
from app.database import db
from app.rbac import get_active_admin
from pymongo.errors import PyMongoError


logger = logging.getLogger(__name__)


async def enqueue_store_notification(
    event_id: str,
    event_type: str,
    payload: dict,
) -> None:
    if not settings.telegram_notifications_enabled:
        return
    try:
        store_settings = await db.store_settings.find_one(
            {"_id": "all_fashion"},
            {"notifications_enabled": 1},
        )
        if store_settings and not store_settings.get("notifications_enabled", True):
            return
        now = datetime.now(timezone.utc)
        await db.store_notification_logs.update_one(
            {"_id": event_id},
            {
                "$setOnInsert": {
                    "event_type": event_type,
                    "payload": payload,
                    "status": "pending",
                    "attempts": 0,
                    "delivered_to": [],
                    "next_attempt_at": now,
                    "created_at": now,
                    "updated_at": now,
                }
            },
            upsert=True,
        )
    except PyMongoError as exc:
        logger.error(
            "Store notification could not be queued (%s)",
            type(exc).__name__,
        )


async def enqueue_inventory_transition(
    event_id: str,
    *,
    product_name: str,
    sku: str,
    old_available: int,
    new_available: int,
    threshold: int,
) -> None:
    if new_available == 0 and old_available > 0:
        event_type = "inventory.out_of_stock"
    elif old_available > threshold and new_available <= threshold:
        event_type = "inventory.low_stock"
    else:
        return
    await enqueue_store_notification(
        event_id,
        event_type,
        {
            "product_name": product_name,
            "sku": sku,
            "available": new_available,
            "threshold": threshold,
        },
    )


def _format_notification(event_type: str, payload: dict) -> str:
    order_number = payload.get("order_number", "Unknown")
    total = payload.get("total")
    currency = payload.get("currency", "USD")
    titles = {
        "order.new": "🛍️ NEW ORDER",
        "payment.pending": "⏳ PAYMENT PENDING",
        "payment.confirmed": "✅ PAYMENT CONFIRMED",
        "payment.rejected": "❌ PAYMENT REJECTED",
        "inventory.low_stock": "⚠️ LOW STOCK",
        "inventory.out_of_stock": "🚨 OUT OF STOCK",
        "order.confirmed": "✅ ORDER CONFIRMED",
        "order.shipped": "📦 ORDER SHIPPED",
        "order.completed": "🎉 ORDER COMPLETED",
        "order.rejected": "❌ ORDER REJECTED",
    }
    lines = [titles.get(event_type, "ALL FASHION UPDATE")]
    if payload.get("order_number"):
        lines.append(f"Order: #{order_number}")
    if payload.get("customer_name"):
        lines.append(f"Customer: {payload['customer_name']}")
    if payload.get("phone"):
        lines.append(f"Phone: {payload['phone']}")
    if payload.get("item_count") is not None:
        lines.append(f"Items: {payload['item_count']}")
    if total is not None:
        lines.append(f"Total: {total} {currency}")
    if payload.get("payment_method"):
        lines.append(f"Payment: {payload['payment_method']}")
    if payload.get("payment_status"):
        lines.append(f"Payment status: {payload['payment_status']}")
    if payload.get("order_status"):
        lines.append(f"Status: {payload['order_status']}")
    if payload.get("product_name"):
        lines.append(f"Product: {payload['product_name']}")
    if payload.get("sku"):
        lines.append(f"SKU: {payload['sku']}")
    if payload.get("available") is not None:
        lines.append(f"Available stock: {payload['available']}")
    if payload.get("threshold") is not None:
        lines.append(f"Low-stock threshold: {payload['threshold']}")
    return "\n".join(lines)


def _notification_keyboard(event_type: str, payload: dict):
    order_id = payload.get("order_id")
    if not order_id:
        return None
    if event_type == "order.new":
        return InlineKeyboardMarkup([
            [InlineKeyboardButton("View Order", callback_data=f"store:view:{order_id}")],
            [
                InlineKeyboardButton("Confirm", callback_data=f"store:confirm:{order_id}"),
                InlineKeyboardButton("Reject", callback_data=f"store:reject:{order_id}"),
            ],
        ])
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("View Order", callback_data=f"store:view:{order_id}"),
    ]])


async def _active_admin_ids() -> list[int]:
    candidates = set()
    admins = await db.admins.find(
        {"status": "active"},
        {"telegram_id": 1},
    ).to_list(500)
    candidates.update(
        row["telegram_id"]
        for row in admins
        if isinstance(row.get("telegram_id"), int) and row["telegram_id"] > 0
    )
    candidates.update(
        int(value.strip())
        for value in settings.telegram_admin_ids.split(",")
        if value.strip().isdigit() and int(value.strip()) > 0
    )

    active = []
    for telegram_id in candidates:
        admin = await get_active_admin(telegram_id)
        if admin and admin.get("status") == "active":
            active.append(telegram_id)
    return sorted(active)


async def dispatch_pending_store_notifications(limit: int = 20) -> int:
    if not settings.telegram_bot_token or not settings.telegram_notifications_enabled:
        return 0
    now = datetime.now(timezone.utc)
    rows = await db.store_notification_logs.find({
        "$or": [
            {
                "status": {"$in": ["pending", "failed"]},
                "next_attempt_at": {"$lte": now},
            },
            {"status": "sending", "lease_until": {"$lte": now}},
        ]
    }).sort("next_attempt_at", 1).limit(max(limit, 1)).to_list(max(limit, 1))

    processed = 0
    for row in rows:
        claimed = await db.store_notification_logs.find_one_and_update(
            {
                "_id": row["_id"],
                "$or": [
                    {
                        "status": {"$in": ["pending", "failed"]},
                        "next_attempt_at": {"$lte": now},
                    },
                    {"status": "sending", "lease_until": {"$lte": now}},
                ],
            },
            {
                "$set": {
                    "status": "sending",
                    "lease_until": now
                    + timedelta(seconds=max(settings.notification_lease_seconds, 1)),
                    "updated_at": now,
                },
                "$inc": {"attempts": 1},
            },
        )
        if not claimed:
            continue
        processed += 1
        recipients = await _active_admin_ids()
        if not recipients:
            await db.store_notification_logs.update_one(
                {"_id": row["_id"], "status": "sending"},
                {
                    "$set": {
                        "status": "skipped",
                        "skip_reason": "no_active_admin_recipients",
                        "lease_until": None,
                        "updated_at": datetime.now(timezone.utc),
                    }
                },
            )
            continue

        delivered = set(row.get("delivered_to", []))
        failures = []
        keyboard = _notification_keyboard(row["event_type"], row["payload"])
        try:
            async with Bot(settings.telegram_bot_token) as telegram_bot:
                for telegram_id in recipients:
                    if telegram_id in delivered:
                        continue
                    try:
                        await telegram_bot.send_message(
                            chat_id=telegram_id,
                            text=_format_notification(row["event_type"], row["payload"]),
                            reply_markup=keyboard,
                        )
                        await db.store_notification_logs.update_one(
                            {"_id": row["_id"], "status": "sending"},
                            {"$addToSet": {"delivered_to": telegram_id}},
                        )
                    except TelegramError as exc:
                        failures.append(type(exc).__name__)
        except TelegramError as exc:
            failures.append(type(exc).__name__)

        current = await db.store_notification_logs.find_one({"_id": row["_id"]})
        delivered = set(current.get("delivered_to", [])) if current else delivered
        remaining = set(recipients) - delivered
        attempts = int(row.get("attempts", 0)) + 1
        if not remaining:
            status = "sent"
            retry_at = None
        elif attempts >= max(settings.notification_max_attempts, 1):
            status = "dead_letter"
            retry_at = None
        else:
            status = "failed"
            delay = max(settings.telegram_retry_delay_seconds, 1) * (2 ** max(attempts - 1, 0))
            retry_at = datetime.now(timezone.utc) + timedelta(seconds=delay)

        changes = {
            "status": status,
            "lease_until": None,
            "updated_at": datetime.now(timezone.utc),
        }
        if retry_at is not None:
            changes["next_attempt_at"] = retry_at
        if failures:
            changes["last_error_type"] = failures[-1]
        await db.store_notification_logs.update_one(
            {"_id": row["_id"], "status": "sending"},
            {"$set": changes},
        )
        if remaining:
            logger.warning(
                "Store notification delivery incomplete (%s recipients remain)",
                len(remaining),
            )
    return processed
