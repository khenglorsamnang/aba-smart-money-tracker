import hashlib
import logging
from datetime import datetime, timezone
from decimal import Decimal

from bson.decimal128 import Decimal128
from pymongo.errors import DuplicateKeyError

from app.database import db
from app.realtime import publish_transaction_event
from app.schemas import RealtimeTransactionEvent, TransactionIn
from app.services.classifier import classify_transaction
from app.services.notifications import notify_transaction_once


logger = logging.getLogger(__name__)


def _transaction_id(provider: str, event: RealtimeTransactionEvent) -> str:
    identity = event.external_reference or event.event_id
    raw = f"{provider}:{event.account_id}:{identity}".encode("utf-8")
    return f"evt_{hashlib.sha256(raw).hexdigest()}"


async def _finish_event(
    provider: str,
    event_id: str,
    *,
    status: str,
    transaction_id: str | None = None,
) -> None:
    changes = {
        "status": status,
        "processed_at": datetime.now(timezone.utc),
    }
    if transaction_id:
        changes["transaction_id"] = transaction_id
    await db.transaction_events.update_one(
        {"provider": provider, "event_id": event_id},
        {"$set": changes},
    )


async def _ensure_notification_for_existing(transaction: dict) -> None:
    await notify_transaction_once(transaction)


async def process_transaction_event(
    event: RealtimeTransactionEvent,
    *,
    provider: str,
    signature_verified: bool,
    is_test_event: bool = False,
) -> dict:
    if not signature_verified and not is_test_event:
        raise ValueError("Transaction event source is not authenticated")

    now = datetime.now(timezone.utc)
    event_doc = {
        "provider": provider,
        "event_id": event.event_id,
        "payload": event.model_dump(mode="json"),
        "status": "received",
        "signature_verified": signature_verified,
        "is_test_event": is_test_event,
        "received_at": now,
    }
    try:
        await db.transaction_events.insert_one(event_doc)
    except DuplicateKeyError:
        previous = await db.transaction_events.find_one(
            {"provider": provider, "event_id": event.event_id}
        )
        if not previous:
            raise
        if previous.get("status") in {"processed", "duplicate"}:
            return {
                "status": "duplicate_event",
                "event_id": event.event_id,
                "transaction_id": previous.get("transaction_id"),
            }

    transaction_id = _transaction_id(provider, event)
    existing = await db.transactions.find_one({"transaction_id": transaction_id})
    if existing:
        await _ensure_notification_for_existing(existing)
        await _finish_event(
            provider,
            event.event_id,
            status="duplicate",
            transaction_id=existing["transaction_id"],
        )
        return {
            "status": "duplicate_transaction",
            "event_id": event.event_id,
            "transaction_id": existing["transaction_id"],
        }

    if event.external_reference:
        existing = await db.transactions.find_one(
            {
                "source_provider": provider,
                "account_id": event.account_id,
                "external_reference": event.external_reference,
            }
        )
        if existing:
            await _ensure_notification_for_existing(existing)
            await _finish_event(
                provider,
                event.event_id,
                status="duplicate",
                transaction_id=existing["transaction_id"],
            )
            return {
                "status": "duplicate_transaction",
                "event_id": event.event_id,
                "transaction_id": existing["transaction_id"],
            }

    validated = TransactionIn.model_validate(
        {
            "transaction_id": transaction_id,
            "reference_number": event.external_reference or event.event_id,
            "account_id": event.account_id,
            "direction": event.direction,
            "amount": event.amount,
            "currency": event.currency,
            "occurred_at": event.occurred_at,
            "description": event.description,
            "counterparty": event.sender,
            "category": event.category,
            "source": "manual",
            "verification_status": "unverified",
        }
    )
    classification = classify_transaction(
        validated.description,
        validated.direction,
        user_category=validated.category,
    )
    occurred_at = validated.occurred_at.astimezone(timezone.utc)
    transaction = validated.model_dump()
    transaction.update(
        {
            "occurred_at": occurred_at,
            "occurred_at_precision": (
                "second"
                if occurred_at.second or occurred_at.microsecond
                else "minute"
            ),
            "transaction_date": occurred_at,
            "amount": Decimal128(validated.amount),
            "created_at": now,
            "updated_at": now,
            "reference_number": event.external_reference or event.event_id,
            "external_reference": event.external_reference,
            "source_provider": provider,
            "event_type": event.event_type,
            "source": "test_event" if is_test_event else "aba_webhook",
            "verification_status": "unverified" if is_test_event else "reviewed",
            "is_test_event": is_test_event,
            "original_description": validated.description,
            "category": classification.category,
            "classification_confidence": Decimal128(
                Decimal(str(classification.confidence))
            ),
            "classification_reason": classification.reason,
            "source_confidence": Decimal128(Decimal("1")),
            "needs_manual_review": False,
            "is_deleted": False,
        }
    )

    try:
        await db.transactions.insert_one(transaction)
    except DuplicateKeyError:
        existing = await db.transactions.find_one(
            {
                "source_provider": provider,
                "account_id": event.account_id,
                "external_reference": event.external_reference,
            }
        ) if event.external_reference else await db.transactions.find_one(
            {"transaction_id": transaction_id}
        )
        if not existing:
            raise
        await _ensure_notification_for_existing(existing)
        await _finish_event(
            provider,
            event.event_id,
            status="duplicate",
            transaction_id=existing["transaction_id"],
        )
        return {
            "status": "duplicate_transaction",
            "event_id": event.event_id,
            "transaction_id": existing["transaction_id"],
        }

    publish_transaction_event(transaction)
    await notify_transaction_once(transaction)
    await _finish_event(
        provider,
        event.event_id,
        status="processed",
        transaction_id=transaction_id,
    )
    return {
        "status": "accepted",
        "event_id": event.event_id,
        "transaction_id": transaction_id,
        "is_test_event": is_test_event,
    }
