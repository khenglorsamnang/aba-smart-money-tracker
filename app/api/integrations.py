import hashlib
import hmac
import time
from collections import defaultdict, deque
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import ValidationError
from pymongo.errors import PyMongoError

from app.config import settings
from app.database import db, ensure_indexes
from app.integrations.aba.adapter import NormalizedWebhookAdapter
from app.schemas import RealtimeTransactionEvent
from app.security import require_api_key
from app.services.transaction_processor import process_transaction_event


router = APIRouter(prefix="/api/v1/integrations/aba", tags=["integrations"])
adapter = NormalizedWebhookAdapter()
_requests_by_ip: dict[str, deque[float]] = defaultdict(deque)


def _check_rate_limit(client_ip: str) -> None:
    now = time.monotonic()
    window = _requests_by_ip[client_ip]
    while window and now - window[0] >= 60:
        window.popleft()
    if len(window) >= max(settings.webhook_rate_limit_per_minute, 1):
        raise HTTPException(status_code=429, detail="Webhook rate limit exceeded")
    window.append(now)


def _validate_signature(timestamp: str, signature: str, body: bytes) -> None:
    if not settings.webhook_secret:
        raise HTTPException(status_code=503, detail="Webhook authentication is not configured")
    try:
        timestamp_value = int(timestamp)
    except ValueError as exc:
        raise HTTPException(status_code=401, detail="Invalid webhook timestamp") from exc
    tolerance = max(settings.webhook_timestamp_tolerance_seconds, 1)
    if abs(int(time.time()) - timestamp_value) > tolerance:
        raise HTTPException(status_code=401, detail="Webhook timestamp is outside the allowed window")
    provided = signature.removeprefix("sha256=").strip().lower()
    expected = hmac.new(
        settings.webhook_secret.encode("utf-8"),
        timestamp.encode("ascii") + b"." + body,
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(provided, expected):
        raise HTTPException(status_code=401, detail="Invalid webhook signature")


@router.post("/webhook")
async def receive_aba_webhook(
    request: Request,
    x_aba_timestamp: str = Header(default=""),
    x_aba_signature: str = Header(default=""),
    x_aba_event_id: str = Header(default=""),
):
    if not settings.aba_integration_enabled:
        raise HTTPException(status_code=503, detail="Authorized ABA ingestion is disabled")
    if request.client is None:
        raise HTTPException(status_code=400, detail="Webhook client address is unavailable")
    _check_rate_limit(request.client.host)

    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > settings.webhook_max_body_bytes:
                raise HTTPException(status_code=413, detail="Webhook body exceeds the size limit")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid content length") from exc
    body = await request.body()
    if len(body) > settings.webhook_max_body_bytes:
        raise HTTPException(status_code=413, detail="Webhook body exceeds the size limit")
    _validate_signature(x_aba_timestamp, x_aba_signature, body)

    try:
        event: RealtimeTransactionEvent = adapter.normalize_webhook(body)
    except ValidationError as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "message": "Webhook must contain a valid normalized transaction event",
                "errors": exc.errors(include_input=False),
            },
        ) from exc
    if not x_aba_event_id or not hmac.compare_digest(x_aba_event_id, event.event_id):
        raise HTTPException(status_code=400, detail="Webhook event ID does not match the signed event")

    try:
        await ensure_indexes()
        return await process_transaction_event(
            event,
            provider="aba",
            signature_verified=True,
        )
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail="Transaction event storage unavailable") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/status", dependencies=[Depends(require_api_key)])
async def integration_status():
    if not settings.aba_integration_enabled:
        return {
            "provider": "aba",
            "status": "disabled",
            "authorized_adapter_configured": False,
            "webhook_secret_configured": bool(settings.webhook_secret),
        }
    try:
        latest = await db.transaction_events.find(
            {"provider": "aba"},
            {"_id": 0, "event_id": 1, "status": 1, "received_at": 1},
        ).sort("received_at", -1).limit(1).to_list(length=1)
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail="Integration status unavailable") from exc
    return {
        "provider": "aba",
        "status": "webhook_enabled",
        "authorized_adapter_configured": False,
        "webhook_secret_configured": bool(settings.webhook_secret),
        "last_event": latest[0] if latest else None,
    }


test_router = APIRouter(
    prefix="/api/v1/transactions",
    tags=["transactions"],
    dependencies=[Depends(require_api_key)],
)


@test_router.post("/test-event")
async def receive_test_event(event: RealtimeTransactionEvent):
    if (
        not settings.transaction_test_events_enabled
        or settings.app_environment.casefold() != "development"
    ):
        raise HTTPException(status_code=404, detail="Test events are disabled")
    try:
        await ensure_indexes()
        return await process_transaction_event(
            event,
            provider="test",
            signature_verified=False,
            is_test_event=True,
        )
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail="Test event storage unavailable") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
