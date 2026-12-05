import asyncio

import httpx

from app.config import settings


class APIUnavailableError(Exception):
    """Raised when the local API cannot return a usable response."""


async def get_api_json(path: str):
    url = f"{settings.api_base_url.rstrip('/')}/{path.lstrip('/')}"
    timeout = httpx.Timeout(max(settings.api_timeout_seconds, 0.1))
    retries = max(settings.api_retries, 0)
    headers = (
        {"X-API-Key": settings.transaction_api_key}
        if settings.transaction_api_key
        else {}
    )

    for attempt in range(retries + 1):
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                response = await client.get(url, headers=headers)
            response.raise_for_status()
            return response.json()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code < 500 or attempt == retries:
                raise APIUnavailableError("The local API returned an error.") from exc
        except (httpx.RequestError, ValueError) as exc:
            if attempt == retries:
                raise APIUnavailableError("The local API is temporarily unavailable.") from exc

        await asyncio.sleep(max(settings.api_retry_delay_seconds, 0) * (attempt + 1))

    raise APIUnavailableError("The local API is temporarily unavailable.")
