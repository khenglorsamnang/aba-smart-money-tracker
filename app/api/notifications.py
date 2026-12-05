from fastapi import APIRouter, Depends, HTTPException, Query
from pymongo.errors import PyMongoError
from telegram.error import TelegramError

from app.database import db
from app.security import require_api_key
from app.services.notifications import (
    get_notification_status_counts,
    notify_system_once,
)
from app.telegram_service import configured_chat_id


router = APIRouter(
    prefix="/api/v1/notifications",
    tags=["notifications"],
    dependencies=[Depends(require_api_key)],
)


@router.get("")
async def list_notifications(
    limit: int = Query(default=50, ge=1, le=200),
    skip: int = Query(default=0, ge=0),
):
    try:
        items = await db.notification_logs.find(
            {},
            {
                "_id": 0,
                "transaction_id": 1,
                "notification_type": 1,
                "status": 1,
                "attempts": 1,
                "created_at": 1,
                "updated_at": 1,
                "next_attempt_at": 1,
                "telegram_message_id": 1,
                "last_error_type": 1,
            },
        ).sort("created_at", -1).skip(skip).limit(limit).to_list(length=limit)
        total = await db.notification_logs.count_documents({})
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail="Notification history unavailable") from exc
    return {"items": items, "limit": limit, "skip": skip, "total": total}


@router.get("/status")
async def notification_status():
    try:
        counts = await get_notification_status_counts()
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail="Notification status unavailable") from exc
    return {
        "telegram_configured": configured_chat_id() is not None,
        "counts": counts,
    }


@router.post("/test")
async def send_test_notification():
    if configured_chat_id() is None:
        raise HTTPException(status_code=409, detail="Telegram is not configured")
    try:
        from secrets import token_urlsafe

        identity = f"system-test-{token_urlsafe(12)}"
        await notify_system_once(identity, "Test notification. This is not a bank transaction.")
        job = await db.notification_logs.find_one(
            {"transaction_id": identity, "notification_type": "system"},
            {"_id": 0, "status": 1},
        )
    except TelegramError as exc:
        raise HTTPException(status_code=502, detail="Telegram test notification failed") from exc
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail="Notification queue unavailable") from exc
    return {"status": job.get("status", "pending") if job else "pending"}
