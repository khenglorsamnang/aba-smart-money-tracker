import secrets
from fastapi import Header, HTTPException
from app.config import settings

async def require_api_key(x_api_key: str = Header(default="")):
    if not settings.transaction_api_key:
        raise HTTPException(status_code=503, detail="Transaction API is not configured")
    if not secrets.compare_digest(x_api_key, settings.transaction_api_key):
        raise HTTPException(status_code=401, detail="Invalid API key")
