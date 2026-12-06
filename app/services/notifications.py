import asyncio
import logging
from datetime import datetime, timedelta, timezone

from pymongo import ReturnDocument
from pymongo.errors import PyMongoError
from telegram.error import TelegramError

from app.config import settings
from app.database import db
from app.telegram_service import (
    configured_chat_id,
    send_import_summary,
    send_system_alert,
    send_transaction_alert,
)
from app.services.store_notifications import dispatch_pending_store_notifications


logger = logging.getLogger(__name__)


async def notify_transaction_once(transaction: dict) -> None:
    if (
        transaction.get("verification_status")
        not in {"reviewed", "statement_confirmed"}
        or transaction.get("is_test_event")
        or transaction.get("is_deleted")
    ):
        return
    await _enqueue_once(
        transaction["transaction_id"],
        "transaction",
        transaction,
    )


async def notify_import_once(
    statement_id: str, imported_count: int, duplicate_count: int
) -> None:
    payload = {
        "statement_id": statement_id,
        "imported_count": imported_count,
        "duplicate_count": duplicate_count,
    }
    await _enqueue_once(statement_id, "import_completed", payload)


async def notify_system_once(identity: str, message: str) -> None:
    await _enqueue_once(identity, "system", {"message": message})


async def _enqueue_once(identity: str, notification_type: str, payload: dict) -> None:
    now = datetime.now(timezone.utc)
    await db.notification_logs.update_one(
        {
            "transaction_id": identity,
            "notification_type": notification_type,
        },
        {
            "$setOnInsert": {
                "transaction_id": identity,
                "notification_type": notification_type,
                "payload": payload,
                "status": "pending",
                "attempts": 0,
                "next_attempt_at": now,
                "created_at": now,
                "updated_at": now,
            }
        },
        upsert=True,
    )
    if notification_type == "transaction":
        job = await db.notification_logs.find_one(
            {
                "transaction_id": identity,
                "notification_type": notification_type,
            },
            {"_id": 0, "status": 1},
        )
        await db.transactions.update_one(
            {"transaction_id": identity},
            {"$set": {"notification_status": job.get("status", "pending")}},
        )


def _claim_query(identity: str, notification_type: str, now: datetime) -> dict:
    return {
        "transaction_id": identity,
        "notification_type": notification_type,
        "payload": {"$exists": True},
        "$or": [
            {
                "status": {"$in": ["pending", "failed"]},
                "next_attempt_at": {"$lte": now},
            },
            {
                "status": "sending",
                "lease_until": {"$lte": now},
                "attempts": {"$lt": max(settings.notification_max_attempts, 1)},
            },
        ],
    }


async def _process_job(identity: str, notification_type: str) -> None:
    if configured_chat_id() is None:
        return
    now = datetime.now(timezone.utc)
    job = await db.notification_logs.find_one_and_update(
        _claim_query(identity, notification_type, now),
        {
            "$set": {
                "status": "sending",
                "lease_until": now
                + timedelta(seconds=max(settings.notification_lease_seconds, 1)),
                "updated_at": now,
            },
            "$inc": {"attempts": 1},
        },
        return_document=ReturnDocument.AFTER,
    )
    if not job:
        return

    payload = job["payload"]
    if notification_type == "transaction":
        transaction = await db.transactions.find_one(
            {"transaction_id": identity},
            {"_id": 0},
        )
        if (
            not transaction
            or transaction.get("verification_status")
            not in {"reviewed", "statement_confirmed"}
            or transaction.get("is_test_event")
            or transaction.get("is_deleted")
        ):
            await _update_status(job, "skipped")
            return
        payload = transaction
    try:
        if notification_type == "transaction":
            result = await send_transaction_alert(payload)
        elif notification_type == "import_completed":
            result = await send_import_summary(
                payload["statement_id"],
                payload["imported_count"],
                payload["duplicate_count"],
            )
        elif notification_type == "system":
            result = await send_system_alert(payload["message"])
        else:
            logger.error("Unsupported persisted notification type")
            result = None
    except TelegramError as exc:
        attempts = int(job.get("attempts", 1))
        max_attempts = max(settings.notification_max_attempts, 1)
        retry_at = None
        if attempts < max_attempts:
            delay = max(settings.telegram_retry_delay_seconds, 1) * (2 ** (attempts - 1))
            retry_at = datetime.now(timezone.utc) + timedelta(seconds=delay)
        await _update_status(
            job,
            "failed" if retry_at is not None else "dead_letter",
            retry_at=retry_at,
            error_type=type(exc).__name__,
        )
        logger.warning(
            "Telegram delivery failed; notification remains queued (attempt %s)",
            attempts,
        )
        return

    if result is None or result is False:
        await _update_status(job, "skipped")
        return
    message_id = result if isinstance(result, int) and not isinstance(result, bool) else None
    await _update_status(job, "sent", message_id=message_id)


async def _update_status(
    job: dict,
    status: str,
    *,
    retry_at: datetime | None = None,
    error_type: str | None = None,
    message_id: int | None = None,
) -> None:
    now = datetime.now(timezone.utc)
    changes = {
        "status": status,
        "updated_at": now,
        "lease_until": None,
    }
    if retry_at is not None:
        changes["next_attempt_at"] = retry_at
    if error_type is not None:
        changes["last_error_type"] = error_type
    if message_id is not None:
        changes["telegram_message_id"] = message_id
    try:
        result = await db.notification_logs.update_one(
            {
                "transaction_id": job["transaction_id"],
                "notification_type": job["notification_type"],
                "status": "sending",
                "lease_until": job["lease_until"],
            },
            {"$set": changes},
        )
        if result.matched_count and job["notification_type"] == "transaction":
            await db.transactions.update_one(
                {"transaction_id": job["transaction_id"]},
                {"$set": {"notification_status": status}},
            )
    except PyMongoError as exc:
        logger.error(
            "Could not persist Telegram delivery status (%s)",
            type(exc).__name__,
        )


async def dispatch_pending_notifications(limit: int = 50) -> int:
    now = datetime.now(timezone.utc)
    await db.notification_logs.update_many(
        {
            "payload": {"$exists": True},
            "status": "sending",
            "lease_until": {"$lte": now},
            "attempts": {"$gte": max(settings.notification_max_attempts, 1)},
        },
        {
            "$set": {
                "status": "dead_letter",
                "lease_until": None,
                "updated_at": now,
            }
        },
    )
    query = {
        "payload": {"$exists": True},
        "$or": [
            {
                "status": {"$in": ["pending", "failed"]},
                "next_attempt_at": {"$lte": now},
            },
            {"status": "sending", "lease_until": {"$lte": now}},
        ],
    }
    jobs = await db.notification_logs.find(query).sort("next_attempt_at", 1).limit(
        max(limit, 1)
    ).to_list(length=max(limit, 1))
    for job in jobs:
        await _process_job(job["transaction_id"], job["notification_type"])
    return len(jobs)


async def notification_worker_loop() -> None:
    while True:
        try:
            await dispatch_pending_notifications()
            await dispatch_pending_store_notifications()
        except PyMongoError as exc:
            logger.error(
                "Notification queue unavailable; retrying on next poll (%s)",
                type(exc).__name__,
            )
        await asyncio.sleep(max(settings.notification_worker_interval_seconds, 0.1))


async def get_notification_status_counts() -> dict[str, int]:
    rows = await db.notification_logs.find(
        {"payload": {"$exists": True}},
        {"_id": 0, "status": 1},
    ).to_list(length=None)
    counts: dict[str, int] = {}
    for row in rows:
        status = row.get("status", "unknown")
        counts[status] = counts.get(status, 0) + 1
    return counts
