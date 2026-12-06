import asyncio
import hmac
import logging
import re
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from collections import deque
import json
from decimal import Decimal
from uuid import uuid4
from zoneinfo import ZoneInfo

from bson.decimal128 import Decimal128
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError
from telegram import Update
from telegram.error import Conflict, TelegramError

from app.api.integrations import router as integrations_router, test_router
from app.api.notifications import router as notifications_router
from app.api.statements import router as statements_router
from app.api.store import router as store_router
from app.api.admin import router as admin_router
from app.config import settings
from app.database import client, db, ensure_indexes
from app.logging_config import configure_logging
from app.schemas import CategoryRuleIn, TransactionIn, TransactionPatch
from app.security import require_api_key
from app.analytics import (
    CATEGORY_ALIASES,
    PERIODS,
    SPENDING_CATEGORIES,
    eligible_transaction_query,
    resolve_period_bounds,
    summarize,
)
from app.services.classifier import classify_transaction
from app.services.notifications import (
    notification_worker_loop,
    notify_transaction_once,
)
from app.realtime import publish_transaction_event, transaction_event_hub
from bot import build_telegram_application, telegram_polling_error


configure_logging()
logger = logging.getLogger(__name__)

TELEGRAM_POLLING_LOCK_SECONDS = 90
TELEGRAM_POLLING_RENEW_SECONDS = 30


async def _claim_telegram_polling_lock(owner_id: str) -> bool:
    now = datetime.now(timezone.utc)
    try:
        lock = await db.telegram_bot_locks.find_one_and_update(
            {
                "_id": "polling",
                "$or": [
                    {"expires_at": {"$lte": now}},
                    {"owner_id": owner_id},
                ],
            },
            {
                "$set": {
                    "owner_id": owner_id,
                    "expires_at": now + timedelta(seconds=TELEGRAM_POLLING_LOCK_SECONDS),
                }
            },
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
    except DuplicateKeyError:
        return False
    return bool(lock and lock.get("owner_id") == owner_id)


async def _release_telegram_polling_lock(owner_id: str) -> None:
    await db.telegram_bot_locks.delete_one({"_id": "polling", "owner_id": owner_id})


async def _renew_telegram_polling_lock(owner_id: str, updater) -> None:
    while True:
        await asyncio.sleep(TELEGRAM_POLLING_RENEW_SECONDS)
        now = datetime.now(timezone.utc)
        try:
            result = await db.telegram_bot_locks.update_one(
                {
                    "_id": "polling",
                    "owner_id": owner_id,
                    "expires_at": {"$gt": now},
                },
                {
                    "$set": {
                        "expires_at": now
                        + timedelta(seconds=TELEGRAM_POLLING_LOCK_SECONDS)
                    }
                },
            )
        except PyMongoError as exc:
            logger.error(
                "Telegram polling lock renewal failed (%s); stopping polling",
                type(exc).__name__,
            )
            await updater.stop()
            return
        if result.matched_count != 1:
            logger.error("Telegram polling lock was lost; stopping polling")
            await updater.stop()
            return


@asynccontextmanager
async def lifespan(app: FastAPI):
    worker = None
    telegram_application = None
    telegram_initialized = False
    telegram_started = False
    telegram_polling_started = False
    telegram_polling_owner = None
    telegram_polling_lock_task = None
    app.state.telegram_application = None
    app.state.telegram_mode = None
    try:
        settings.validate_runtime()
        try:
            await ensure_indexes()
        except PyMongoError as exc:
            logger.error(
                "MongoDB unavailable while creating indexes (%s); writes will be unavailable",
                type(exc).__name__,
            )
        worker = asyncio.create_task(notification_worker_loop())

        if settings.telegram_bot_token:
            try:
                telegram_application = build_telegram_application()
                app.state.telegram_application = telegram_application
                updater = None
                if not settings.use_telegram_webhook:
                    updater = telegram_application.updater
                    if updater is None:
                        raise RuntimeError("Telegram polling requires an Application updater")
                    telegram_polling_owner = uuid4().hex
                    if not await _claim_telegram_polling_lock(telegram_polling_owner):
                        raise RuntimeError(
                            "Another application instance already owns Telegram polling; "
                            "stop it or wait for its polling lease to expire"
                        )
                await telegram_application.initialize()
                telegram_initialized = True
                await telegram_application.start()
                telegram_started = True
                if settings.use_telegram_webhook:
                    app.state.telegram_mode = "webhook"
                    await telegram_application.bot.set_webhook(
                        url=settings.telegram_webhook_url.strip(),
                        secret_token=settings.telegram_webhook_secret,
                    )
                else:
                    app.state.telegram_mode = "polling"
                    await telegram_application.bot.delete_webhook(
                        drop_pending_updates=settings.telegram_drop_pending_updates,
                    )
                    await updater.start_polling(
                        poll_interval=settings.telegram_poll_interval_seconds,
                        drop_pending_updates=settings.telegram_drop_pending_updates,
                        error_callback=telegram_polling_error,
                    )
                    telegram_polling_started = True
                    telegram_polling_lock_task = asyncio.create_task(
                        _renew_telegram_polling_lock(telegram_polling_owner, updater)
                    )
            except TelegramError as exc:
                if isinstance(exc, Conflict):
                    logger.error(
                        "Telegram polling conflict; ensure only one polling process is running"
                    )
                    raise RuntimeError(
                        "Telegram polling conflict; stop other processes using this bot token"
                    ) from None
                logger.error("Telegram startup failed (%s)", type(exc).__name__)
                raise RuntimeError(
                    "Telegram startup failed; check bot configuration and connectivity"
                ) from None
        yield
    finally:
        try:
            if telegram_polling_lock_task is not None:
                telegram_polling_lock_task.cancel()
                try:
                    await telegram_polling_lock_task
                except asyncio.CancelledError:
                    pass
            if telegram_application is not None and telegram_polling_started:
                await telegram_application.updater.stop()
        finally:
            try:
                if telegram_polling_owner is not None:
                    await _release_telegram_polling_lock(telegram_polling_owner)
            finally:
                try:
                    if telegram_application is not None and telegram_started:
                        await telegram_application.stop()
                finally:
                    try:
                        if telegram_application is not None and telegram_initialized:
                            await telegram_application.shutdown()
                    finally:
                        try:
                            if worker is not None:
                                worker.cancel()
                                try:
                                    await worker
                                except asyncio.CancelledError:
                                    pass
                        finally:
                            client.close()


app = FastAPI(title=settings.app_name, version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        origin.strip()
        for origin in settings.cors_origins.split(",")
        if origin.strip()
    ],
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH", "DELETE"],
    allow_headers=["Content-Type", "Authorization", "X-API-Key", "Idempotency-Key"],
)
app.include_router(statements_router)
app.include_router(integrations_router)
app.include_router(test_router)
app.include_router(notifications_router)
app.include_router(store_router)
app.include_router(admin_router)


def _amount_from_bson(value):
    if isinstance(value, Decimal128):
        value = value.to_decimal()
    return value


def _serialize_transaction(transaction: dict) -> dict:
    serialized = dict(transaction)
    for key, value in tuple(serialized.items()):
        if isinstance(value, Decimal128):
            serialized[key] = str(value.to_decimal())
        elif isinstance(value, Decimal):
            serialized[key] = str(value)
        elif isinstance(value, datetime):
            if value.tzinfo is None or value.utcoffset() is None:
                value = value.replace(tzinfo=timezone.utc)
            serialized[key] = value.astimezone(ZoneInfo(settings.timezone)).isoformat()
    return serialized


@app.get("/health")
async def health():
    try:
        await db.command("ping")
    except PyMongoError as exc:
        logger.warning("Health check failed because MongoDB is unavailable (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Database unavailable") from exc
    return {"status": "ok", "service": "ABA Smart Money Tracker"}


@app.post("/telegram/webhook")
async def telegram_webhook(request: Request):
    if not settings.use_telegram_webhook:
        raise HTTPException(status_code=404, detail="Telegram webhook mode is disabled")
    expected_secret = settings.telegram_webhook_secret
    provided_secret = request.headers.get(
        "X-Telegram-Bot-Api-Secret-Token", ""
    )
    if not expected_secret or not hmac.compare_digest(
        provided_secret.encode("utf-8"),
        expected_secret.encode("utf-8"),
    ):
        raise HTTPException(status_code=403, detail="Invalid webhook secret")

    telegram_application = getattr(
        request.app.state, "telegram_application", None
    )
    if telegram_application is None:
        raise HTTPException(status_code=503, detail="Telegram webhook unavailable")

    try:
        payload = json.loads(await request.body())
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(status_code=400, detail="Malformed JSON update") from None
    if (
        not isinstance(payload, dict)
        or not isinstance(payload.get("update_id"), int)
        or isinstance(payload.get("update_id"), bool)
        or payload["update_id"] < 0
    ):
        raise HTTPException(status_code=400, detail="Invalid Telegram update")

    try:
        update = Update.de_json(payload, telegram_application.bot)
    except (AttributeError, KeyError, TelegramError, TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Invalid Telegram update") from None
    if update is None or update.update_id != payload["update_id"]:
        raise HTTPException(status_code=400, detail="Invalid Telegram update")

    try:
        await db.telegram_updates.insert_one({
            "update_id": update.update_id,
            "received_at": datetime.now(timezone.utc),
        })
    except DuplicateKeyError:
        return {"status": "duplicate"}
    except PyMongoError as exc:
        logger.error("Telegram update deduplication storage unavailable (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Telegram update queue unavailable") from exc

    await telegram_application.update_queue.put(update)
    return {"status": "accepted"}


@app.get(
    "/api/v1/dashboard/events",
    dependencies=[Depends(require_api_key)],
)
async def dashboard_events(request: Request):
    queue = transaction_event_hub.subscribe()

    async def stream():
        cursor = datetime.now(timezone.utc) - timedelta(seconds=2)
        cursor = cursor.replace(microsecond=(cursor.microsecond // 1000) * 1000)
        seen: set[str] = set()
        seen_order: deque[str] = deque()
        last_keepalive = datetime.now(timezone.utc)
        try:
            yield "retry: 1000\n: connected\n\n"
            while not await request.is_disconnected():
                try:
                    local_event = await asyncio.wait_for(queue.get(), timeout=1)
                    event = json.loads(local_event)
                    if event["event_id"] not in seen:
                        seen.add(event["event_id"])
                        seen_order.append(event["event_id"])
                        yield (
                            f"id: {event['event_id']}\nevent: transaction\n"
                            f"data: {local_event}\n\n"
                        )
                except asyncio.TimeoutError:
                    pass

                try:
                    rows = await db.transactions.find(
                        {"created_at": {"$gte": cursor}},
                        {
                            "_id": 0,
                            "transaction_id": 1,
                            "currency": 1,
                            "direction": 1,
                            "created_at": 1,
                        },
                    ).sort("created_at", 1).limit(1000).to_list(length=1000)
                except PyMongoError as exc:
                    logger.warning(
                        "Dashboard event poll failed (%s)",
                        type(exc).__name__,
                    )
                    rows = []

                for row in rows:
                    event_id = row["transaction_id"]
                    created_at = row.get("created_at")
                    if created_at and (
                        created_at.tzinfo is None or created_at.utcoffset() is None
                    ):
                        created_at = created_at.replace(tzinfo=timezone.utc)
                    if created_at and created_at > cursor:
                        cursor = created_at
                    if event_id in seen:
                        continue
                    event = {
                        "event_id": event_id,
                        "transaction_id": event_id,
                        "currency": row.get("currency"),
                        "direction": row.get("direction"),
                    }
                    seen.add(event_id)
                    seen_order.append(event_id)
                    yield (
                        f"id: {event_id}\nevent: transaction\n"
                        f"data: {json.dumps(event, separators=(',', ':'))}\n\n"
                    )
                while len(seen_order) > 5000:
                    seen.discard(seen_order.popleft())
                now = datetime.now(timezone.utc)
                if (now - last_keepalive).total_seconds() >= 15:
                    last_keepalive = now
                    yield ": keep-alive\n\n"
        finally:
            transaction_event_hub.unsubscribe(queue)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/v1/transactions", dependencies=[Depends(require_api_key)])
async def create_transaction(payload: TransactionIn):
    doc = payload.model_dump()
    doc["occurred_at"] = doc["occurred_at"].astimezone(timezone.utc)
    if doc["occurred_at_precision"] is None:
        doc["occurred_at_precision"] = (
            "second"
            if doc["occurred_at"].second or doc["occurred_at"].microsecond
            else "minute"
        )
    doc["transaction_date"] = doc["occurred_at"]
    doc["amount"] = Decimal128(doc["amount"])
    doc["balance_after"] = (
        Decimal128(doc["balance_after"]) if doc["balance_after"] is not None else None
    )
    doc["created_at"] = datetime.now(timezone.utc)
    doc["reference_number"] = doc["reference_number"] or payload.transaction_id
    doc["original_description"] = (
        doc["original_description"] or payload.description
    )
    doc["verification_status"] = "unverified"
    try:
        category_rules = await db.transaction_categories.find(
            {"user_id": "local"}, {"_id": 0, "name": 1, "keywords": 1, "direction": 1}
        ).to_list(length=200)
    except PyMongoError as exc:
        logger.error("MongoDB failed while loading transaction categories (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Transaction storage unavailable") from exc
    configured_rules = {
        row["name"]: row["keywords"]
        for row in category_rules
        if row.get("keywords") and row.get("direction") in {None, payload.direction}
    }
    classification = classify_transaction(
        payload.description,
        payload.direction,
        user_category=payload.category,
        keyword_rules=configured_rules,
    )
    doc["category"] = classification.category
    doc["classification_confidence"] = Decimal128(
        Decimal(str(payload.classification_confidence or classification.confidence))
    )
    doc["source_confidence"] = Decimal128(Decimal(str(payload.source_confidence)))
    doc["classification_reason"] = (
        payload.classification_reason or classification.reason
    )
    doc["needs_manual_review"] = False
    doc["is_deleted"] = False
    try:
        await ensure_indexes()
    except PyMongoError as exc:
        logger.error("MongoDB failed while preparing transaction storage (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Transaction storage unavailable") from exc

    try:
        await db.transactions.insert_one(doc)
    except DuplicateKeyError:
        existing = await db.transactions.find_one(
            {"transaction_id": payload.transaction_id}
        )
        if existing:
            await notify_transaction_once(existing)
        return {"status": "duplicate_ignored", "transaction_id": payload.transaction_id}
    except PyMongoError as exc:
        logger.error("MongoDB failed while saving a transaction (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Transaction storage unavailable") from exc

    publish_transaction_event(doc)
    await notify_transaction_once(doc)
    return {"status": "created", "transaction_id": payload.transaction_id}

@app.get("/api/v1/transactions", dependencies=[Depends(require_api_key)])
async def list_transactions(
    limit: int = Query(default=50, ge=1, le=200),
    skip: int = Query(default=0, ge=0),
    page: int | None = Query(default=None, ge=1),
    direction: str | None = Query(default=None, pattern="^(income|expense)$"),
    currency: str | None = Query(default=None, pattern="^(USD|KHR)$"),
    category: str | None = Query(default=None, max_length=80),
    search: str | None = Query(default=None, max_length=100),
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    sort_by: str = Query(default="occurred_at", pattern="^(occurred_at|amount)$"),
    sort_order: str = Query(default="desc", pattern="^(asc|desc)$"),
):
    try:
        query = {"is_deleted": {"$ne": True}}
        if direction:
            query["direction"] = direction
        if currency:
            query["currency"] = currency
        if category:
            if category == "Other Expenses":
                excluded = [
                    *(
                        name
                        for name in SPENDING_CATEGORIES
                        if name != "Other Expenses"
                    ),
                    *(
                        name
                        for name, canonical in CATEGORY_ALIASES.items()
                        if canonical != "Other Expenses"
                    ),
                ]
                query["category"] = {
                    "$nin": [
                        re.compile(f"^{re.escape(name)}$", re.IGNORECASE)
                        for name in excluded
                    ]
                }
            else:
                aliases = [
                    name
                    for name, canonical in CATEGORY_ALIASES.items()
                    if canonical == category
                ]
                query["category"] = (
                    {
                        "$in": [
                            category,
                            *(
                                re.compile(f"^{re.escape(alias)}$", re.IGNORECASE)
                                for alias in aliases
                            ),
                        ]
                    }
                    if aliases
                    else category
                )
        if search:
            query["$or"] = [
                {"description": {"$regex": re.escape(search), "$options": "i"}},
                {"reference_number": {"$regex": re.escape(search), "$options": "i"}},
            ]
        occurred_at = {}
        if (date_from or start_date) and (date_from and start_date):
            raise HTTPException(
                status_code=422,
                detail="Use either date_from or start_date, not both",
            )
        if (date_to or end_date) and (date_to and end_date):
            raise HTTPException(
                status_code=422,
                detail="Use either date_to or end_date, not both",
            )
        if date_from:
            if date_from.tzinfo is None or date_from.utcoffset() is None:
                raise HTTPException(status_code=422, detail="date_from must include a timezone")
            occurred_at["$gte"] = date_from.astimezone(timezone.utc)
        elif start_date:
            range_start, _ = resolve_period_bounds("all", start_date=start_date)
            occurred_at["$gte"] = range_start
        if date_to:
            if date_to.tzinfo is None or date_to.utcoffset() is None:
                raise HTTPException(status_code=422, detail="date_to must include a timezone")
            occurred_at["$lte"] = date_to.astimezone(timezone.utc)
        elif end_date:
            _, range_end = resolve_period_bounds("all", end_date=end_date)
            occurred_at["$lt"] = range_end
        if occurred_at:
            if "$gte" in occurred_at and "$lte" in occurred_at and occurred_at["$gte"] > occurred_at["$lte"]:
                raise HTTPException(status_code=422, detail="date_from must be before date_to")
            if "$gte" in occurred_at and "$lt" in occurred_at and occurred_at["$gte"] >= occurred_at["$lt"]:
                raise HTTPException(status_code=422, detail="start_date must be on or before end_date")
            query["occurred_at"] = occurred_at
        if page is not None and skip:
            raise HTTPException(status_code=422, detail="Use either page or skip, not both")
        page_skip = (page - 1) * limit if page is not None else skip
        cursor = (
            db.transactions.find(query, {"_id": 0})
            .sort(sort_by, -1 if sort_order == "desc" else 1)
            .skip(page_skip)
            .limit(limit)
        )
        rows = await cursor.to_list(length=limit)
        if page is not None:
            total = await db.transactions.count_documents(query)
    except PyMongoError as exc:
        logger.error("MongoDB failed while listing transactions (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Transaction storage unavailable") from exc
    serialized = [_serialize_transaction(row) for row in rows]
    if page is None:
        return serialized
    return {
        "items": serialized,
        "page": page,
        "limit": limit,
        "total": total,
        "total_pages": (total + limit - 1) // limit,
    }

@app.get("/api/v1/transactions/{transaction_id}", dependencies=[Depends(require_api_key)])
async def get_transaction(transaction_id: str):
    try:
        row = await db.transactions.find_one(
            {"transaction_id": transaction_id, "is_deleted": {"$ne": True}},
            {"_id": 0},
        )
    except PyMongoError as exc:
        logger.error("MongoDB failed while reading a transaction (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Transaction storage unavailable") from exc
    if not row:
        raise HTTPException(status_code=404, detail="Transaction not found")
    return _serialize_transaction(row)


@app.patch(
    "/api/v1/transactions/{transaction_id}",
    dependencies=[Depends(require_api_key)],
)
async def patch_transaction(transaction_id: str, payload: TransactionPatch):
    updates = payload.model_dump(exclude_unset=True)
    if not updates:
        raise HTTPException(status_code=422, detail="At least one editable field is required")
    if "category" in updates and updates["category"]:
        updates["classification_confidence"] = Decimal128(Decimal("1"))
        updates["classification_reason"] = "User-selected category"
    updates["updated_at"] = datetime.now(timezone.utc)
    try:
        result = await db.transactions.update_one(
            {"transaction_id": transaction_id, "is_deleted": {"$ne": True}},
            {"$set": updates},
        )
    except PyMongoError as exc:
        logger.error("MongoDB failed while updating a transaction (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Transaction storage unavailable") from exc
    if not result.matched_count:
        raise HTTPException(status_code=404, detail="Transaction not found")
    if updates.get("verification_status") in {"reviewed", "statement_confirmed"}:
        try:
            transaction = await db.transactions.find_one(
                {"transaction_id": transaction_id, "is_deleted": {"$ne": True}},
                {"_id": 0},
            )
            if transaction:
                await notify_transaction_once(transaction)
        except PyMongoError as exc:
            logger.error(
                "MongoDB failed while queuing a verified transaction alert (%s)",
                type(exc).__name__,
            )
            raise HTTPException(
                status_code=503,
                detail="Transaction saved but notification queue unavailable",
            ) from exc
    return {"status": "updated", "transaction_id": transaction_id}


@app.delete(
    "/api/v1/transactions/{transaction_id}",
    dependencies=[Depends(require_api_key)],
)
async def delete_transaction(transaction_id: str):
    try:
        result = await db.transactions.update_one(
            {"transaction_id": transaction_id, "is_deleted": {"$ne": True}},
            {
                "$set": {
                    "is_deleted": True,
                    "deleted_at": datetime.now(timezone.utc),
                }
            },
        )
    except PyMongoError as exc:
        logger.error("MongoDB failed while deleting a transaction (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Transaction storage unavailable") from exc
    if not result.matched_count:
        raise HTTPException(status_code=404, detail="Transaction not found")
    return {"status": "deleted", "transaction_id": transaction_id}


async def _load_verified_balances(currency: str | None = None):
    query = {"verified": True}
    if currency:
        query["currency"] = currency
    try:
        rows = await db.verified_balances.find(
            query,
            {
                "_id": 0,
                "currency": 1,
                "amount": 1,
                "updated_at": 1,
                "account_id": 1,
                "opening_balance": 1,
                "closing_balance": 1,
                "balance_date": 1,
                "source_statement_id": 1,
            },
        ).to_list(length=None)
    except PyMongoError as exc:
        logger.error("MongoDB failed while reading verified balances (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Balance data unavailable") from exc

    accounts_by_currency = {}
    for row in rows:
        if (
            row.get("amount") is None
            or row.get("currency") not in {"USD", "KHR"}
            or not row.get("account_id")
            or not row.get("source_statement_id")
            or row.get("closing_balance") is None
            or row.get("balance_date") is None
        ):
            continue
        updated_at = row.get("updated_at")
        if updated_at is not None and (
            updated_at.tzinfo is None or updated_at.utcoffset() is None
        ):
            updated_at = updated_at.replace(tzinfo=timezone.utc)
        balance_date = row.get("balance_date")
        if isinstance(balance_date, datetime):
            balance_date = balance_date.date().isoformat()
        elif balance_date is not None:
            balance_date = str(balance_date)
        account = {
            "account_id": row["account_id"],
            "amount": _amount_from_bson(row["closing_balance"]),
            "updated_at": (
                updated_at.astimezone(ZoneInfo(settings.timezone)).isoformat()
                if updated_at
                else None
            ),
            "balance_date": balance_date,
            "opening_balance": (
                str(_amount_from_bson(row["opening_balance"]))
                if row.get("opening_balance") is not None
                else None
            ),
            "closing_balance": (
                str(_amount_from_bson(row["closing_balance"]))
                if row.get("closing_balance") is not None
                else None
            ),
            "source_statement_id": row.get("source_statement_id"),
        }
        accounts_by_currency.setdefault(row["currency"], []).append(account)

    balances = {}
    for code, accounts in accounts_by_currency.items():
        dates = {account["balance_date"] for account in accounts}
        compatible_dates = len(dates) == 1 and None not in dates
        is_verified = len(accounts) == 1 or compatible_dates
        amount = (
            sum((account["amount"] for account in accounts), Decimal("0"))
            if is_verified
            else None
        )
        single_account = accounts[0] if len(accounts) == 1 else {}
        balances[code] = {
            "verified": is_verified,
            "amount": str(amount) if amount is not None else None,
            "updated_at": max(
                (account["updated_at"] for account in accounts if account["updated_at"]),
                default=None,
            ),
            "account_id": single_account.get("account_id"),
            "opening_balance": single_account.get("opening_balance"),
            "closing_balance": single_account.get("closing_balance"),
            "source_statement_id": single_account.get("source_statement_id"),
            "accounts": [
                {
                    **account,
                    "amount": str(account["amount"]),
                }
                for account in accounts
            ],
        }
    return {
        "verified": any(balance["verified"] for balance in balances.values()),
        "balances": balances,
    }


@app.get("/api/v1/balance", dependencies=[Depends(require_api_key)])
async def get_verified_balances(
    currency: str | None = Query(default=None, pattern="^(USD|KHR)$"),
):
    return await _load_verified_balances(currency)


@app.get("/api/v1/dashboard/summary", dependencies=[Depends(require_api_key)])
async def get_dashboard_summary(
    period: str = Query(default="all", pattern="^(all|today|week|month|year)$"),
    currency: str | None = Query(default=None, pattern="^(USD|KHR)$"),
    start_date: date | None = None,
    end_date: date | None = None,
):
    try:
        summary = await summarize(db, period, start_date, end_date, currency)
        summary["verified_balances"] = (await _load_verified_balances(currency))["balances"]
        return summary
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except PyMongoError as exc:
        logger.error("MongoDB failed while computing dashboard summary (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Dashboard data unavailable") from exc


@app.get("/api/v1/categories", dependencies=[Depends(require_api_key)])
async def list_categories():
    try:
        return await db.transaction_categories.find(
            {"user_id": "local"}, {"_id": 0, "user_id": 0}
        ).to_list(length=200)
    except PyMongoError as exc:
        logger.error("MongoDB failed while listing categories (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Category data unavailable") from exc


@app.post("/api/v1/categories", dependencies=[Depends(require_api_key)])
async def create_category_rule(payload: CategoryRuleIn):
    document = {
        "user_id": "local",
        "name": payload.name.strip(),
        "keywords": [keyword.strip() for keyword in payload.keywords if keyword.strip()],
        "direction": payload.direction,
        "created_at": datetime.now(timezone.utc),
    }
    if not document["keywords"]:
        raise HTTPException(status_code=422, detail="At least one non-empty keyword is required")
    try:
        await db.transaction_categories.insert_one(document)
    except DuplicateKeyError:
        raise HTTPException(status_code=409, detail="Category rule already exists")
    except PyMongoError as exc:
        logger.error("MongoDB failed while saving a category rule (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Category data unavailable") from exc
    return {"status": "created", "name": document["name"]}


@app.get("/api/v1/analytics/categories", dependencies=[Depends(require_api_key)])
async def get_category_analytics(
    period: str = Query(default="month", pattern="^(all|today|week|month|year)$"),
    currency: str | None = Query(default=None, pattern="^(USD|KHR)$"),
    start_date: date | None = None,
    end_date: date | None = None,
):
    if period not in PERIODS:
        raise HTTPException(status_code=400, detail="Use all, today, week, month, or year")
    try:
        summary = await summarize(db, period, start_date, end_date, currency)
    except PyMongoError as exc:
        logger.error("MongoDB failed while computing category analytics (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Analytics data unavailable") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {
        currency: values["spending_categories"]
        for currency, values in summary["currencies"].items()
    }


@app.get("/api/v1/dashboard/categories", dependencies=[Depends(require_api_key)])
async def get_dashboard_categories(
    period: str = Query(default="all", pattern="^(all|today|week|month|year)$"),
    currency: str | None = Query(default=None, pattern="^(USD|KHR)$"),
    start_date: date | None = None,
    end_date: date | None = None,
):
    if period not in PERIODS:
        raise HTTPException(status_code=400, detail="Use all, today, week, month, or year")
    try:
        summary = await summarize(db, period, start_date, end_date, currency)
        return {
            "period": period,
            "categories": list(SPENDING_CATEGORIES),
            "currencies": {
                code: values["spending_categories"]
                for code, values in summary["currencies"].items()
            },
        }
    except PyMongoError as exc:
        logger.error("MongoDB failed while computing dashboard categories (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Dashboard data unavailable") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


async def _cashflow_series(
    period: str,
    start_date: date | None = None,
    end_date: date | None = None,
    currency: str | None = None,
):
    start, end = resolve_period_bounds(period, start_date, end_date)
    query = eligible_transaction_query()
    if start is not None or end is not None:
        query["occurred_at"] = {}
        if start is not None:
            query["occurred_at"]["$gte"] = start
        if end is not None:
            query["occurred_at"]["$lt"] = end
    if currency:
        query["currency"] = currency
    rows = await db.transactions.find(
        query,
        {"_id": 0, "occurred_at": 1, "direction": 1, "amount": 1, "currency": 1},
    ).to_list(length=None)
    buckets = {}
    for row in rows:
        occurred_at = row["occurred_at"]
        if occurred_at.tzinfo is None or occurred_at.utcoffset() is None:
            occurred_at = occurred_at.replace(tzinfo=timezone.utc)
        local_date = occurred_at.astimezone(ZoneInfo(settings.timezone))
        bucket = (
            local_date.strftime("%Y-%m")
            if period in {"all", "year"}
            else local_date.date().isoformat()
        )
        currency = row["currency"]
        totals = buckets.setdefault(
            (bucket, currency),
            {"income": Decimal("0"), "expense": Decimal("0"), "transaction_count": 0},
        )
        amount = row["amount"].to_decimal() if isinstance(row["amount"], Decimal128) else Decimal(str(row["amount"]))
        totals[row["direction"]] += amount
        totals["transaction_count"] += 1
    return [
        {
            "period": bucket,
            "currency": currency,
            "income": str(values["income"]),
            "expense": str(values["expense"]),
            "net": str(values["income"] - values["expense"]),
            "transaction_count": values["transaction_count"],
        }
        for (bucket, currency), values in sorted(buckets.items())
    ]


@app.get("/api/v1/analytics/cashflow", dependencies=[Depends(require_api_key)])
async def get_cashflow_analytics(
    period: str = Query(default="year", pattern="^(all|today|week|month|year)$"),
    currency: str | None = Query(default=None, pattern="^(USD|KHR)$"),
    start_date: date | None = None,
    end_date: date | None = None,
):
    if period not in PERIODS:
        raise HTTPException(status_code=400, detail="Use all, today, week, month, or year")
    try:
        return await _cashflow_series(period, start_date, end_date, currency)
    except PyMongoError as exc:
        logger.error("MongoDB failed while computing cashflow (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Analytics data unavailable") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/v1/dashboard/cashflow", dependencies=[Depends(require_api_key)])
async def get_dashboard_cashflow(
    period: str = Query(default="all", pattern="^(all|today|week|month|year)$"),
    currency: str | None = Query(default=None, pattern="^(USD|KHR)$"),
    start_date: date | None = None,
    end_date: date | None = None,
):
    if period not in PERIODS:
        raise HTTPException(status_code=400, detail="Use all, today, week, month, or year")
    try:
        series = await _cashflow_series(period, start_date, end_date, currency)
        return {"period": period, "series": series}
    except PyMongoError as exc:
        logger.error("MongoDB failed while computing dashboard cashflow (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Dashboard data unavailable") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/v1/analytics/top-expenses", dependencies=[Depends(require_api_key)])
async def get_top_expenses(
    period: str = Query(default="month", pattern="^(all|today|week|month|year)$"),
    limit: int = Query(default=5, ge=1, le=50),
    currency: str | None = Query(default=None, pattern="^(USD|KHR)$"),
    start_date: date | None = None,
    end_date: date | None = None,
):
    if period not in PERIODS:
        raise HTTPException(status_code=400, detail="Use all, today, week, month, or year")
    try:
        summary = await summarize(db, period, start_date, end_date, currency)
    except PyMongoError as exc:
        logger.error("MongoDB failed while computing top expenses (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Analytics data unavailable") from exc
    result = {}
    for currency, values in summary["currencies"].items():
        result[currency] = [
            {"category": category, "amount": amount}
            for category, amount in sorted(
                values["spending_categories"].items(),
                key=lambda entry: Decimal(entry[1]),
                reverse=True,
            )[:limit]
        ]
    return result


@app.get("/api/v1/analytics/{period}", dependencies=[Depends(require_api_key)])
async def get_analytics(
    period: str,
    currency: str | None = Query(default=None, pattern="^(USD|KHR)$"),
    start_date: date | None = None,
    end_date: date | None = None,
):
    if period not in PERIODS:
        raise HTTPException(status_code=400, detail="Use all, today, week, month, or year")
    try:
        return await summarize(db, period, start_date, end_date, currency)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except PyMongoError as exc:
        logger.error(
            "MongoDB failed while computing %s analytics (%s)", period, type(exc).__name__
        )
        raise HTTPException(status_code=503, detail="Analytics data unavailable") from exc


@app.get("/api/v1/reports/{period}", dependencies=[Depends(require_api_key)])
async def get_period_report(period: str):
    if period not in {"weekly", "monthly", "yearly"}:
        raise HTTPException(status_code=404, detail="Use weekly, monthly, or yearly")
    analytics_period = {"weekly": "week", "monthly": "month", "yearly": "year"}[period]
    try:
        report = await summarize(db, analytics_period)
    except PyMongoError as exc:
        logger.error("MongoDB failed while computing period report (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Analytics data unavailable") from exc
    report["report_type"] = period
    return report
