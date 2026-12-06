import secrets
import hashlib
import hmac
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs

from fastapi import Header, HTTPException, Depends
from app.config import settings

async def require_api_key(x_api_key: str = Header(default="")):
    if not settings.transaction_api_key:
        raise HTTPException(status_code=503, detail="Transaction API is not configured")
    if not secrets.compare_digest(x_api_key, settings.transaction_api_key):
        raise HTTPException(status_code=401, detail="Invalid API key")


def verify_telegram_init_data(init_data: str) -> dict:
    if not settings.telegram_bot_token:
        raise HTTPException(status_code=503, detail="Telegram authentication is not configured")
    if not init_data:
        raise HTTPException(status_code=401, detail="Telegram initData is required")

    parsed = parse_qs(init_data, keep_blank_values=True)
    received_hash = parsed.pop("hash", [None])[0]
    if not received_hash:
        raise HTTPException(status_code=401, detail="Invalid Telegram initData")

    data_check_string = "\n".join(
        f"{key}={value}"
        for key, value in sorted(
            (key, values[0]) for key, values in parsed.items()
        )
    )
    secret_key = hmac.new(
        b"WebAppData", settings.telegram_bot_token.encode(), hashlib.sha256
    ).digest()
    calculated_hash = hmac.new(
        secret_key, data_check_string.encode(), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(calculated_hash, received_hash):
        raise HTTPException(status_code=401, detail="Invalid Telegram initData signature")

    try:
        auth_date = int(parsed["auth_date"][0])
    except (KeyError, ValueError, IndexError):
        raise HTTPException(status_code=401, detail="Invalid Telegram auth_date") from None
    if abs(int(time.time()) - auth_date) > settings.telegram_initdata_max_age_seconds:
        raise HTTPException(status_code=401, detail="Telegram initData has expired")

    import json
    try:
        telegram_user = json.loads(parsed["user"][0])
        telegram_id = int(telegram_user["id"])
    except (KeyError, ValueError, json.JSONDecodeError, TypeError):
        raise HTTPException(status_code=401, detail="Invalid Telegram user") from None
    return {"telegram_id": telegram_id, "telegram_user": telegram_user}


def create_session_token(telegram_id: int) -> str:
    secret = settings.session_secret or settings.telegram_bot_token
    if not secret:
        raise HTTPException(status_code=503, detail="Session authentication is not configured")
    expires = int(time.time()) + settings.session_ttl_hours * 3600
    payload = f"{telegram_id}.{expires}"
    signature = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}.{signature}"


async def require_store_session(authorization: str = Header(default="")):
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(status_code=401, detail="Authentication required")
    secret = settings.session_secret or settings.telegram_bot_token
    if not secret:
        raise HTTPException(status_code=503, detail="Session authentication is not configured")
    try:
        payload, signature = token.rsplit(".", 1)
        telegram_id_text, expires_text = payload.rsplit(".", 1)
        telegram_id = int(telegram_id_text)
        expires = int(expires_text)
    except (ValueError, AttributeError):
        raise HTTPException(status_code=401, detail="Invalid session") from None
    expected = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        raise HTTPException(status_code=401, detail="Invalid session")
    if expires < int(time.time()):
        raise HTTPException(status_code=401, detail="Session has expired")
    return {"telegram_id": telegram_id}
