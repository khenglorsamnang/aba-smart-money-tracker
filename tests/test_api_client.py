import httpx
import pytest

from app import api_client
import app.main as main
from app.config import settings


@pytest.mark.asyncio
async def test_bot_api_client_reaches_fastapi_health(monkeypatch):
    class HealthyDatabase:
        async def command(self, command):
            return {"ok": 1}

    seen_urls = []
    transport = httpx.ASGITransport(app=main.app)
    original_client = httpx.AsyncClient

    def client_factory(**kwargs):
        async def record_request(request):
            seen_urls.append(str(request.url))
            return await transport.handle_async_request(request)

        return original_client(transport=httpx.MockTransport(record_request), **kwargs)

    monkeypatch.setattr(api_client.httpx, "AsyncClient", client_factory)
    monkeypatch.setattr(settings, "api_base_url", "http://127.0.0.1:8081")
    monkeypatch.setattr(settings, "api_retries", 0)
    monkeypatch.setattr(main, "db", HealthyDatabase())

    result = await api_client.get_api_json("/health")

    assert result["status"] == "ok"
    assert seen_urls == ["http://127.0.0.1:8081/health"]


@pytest.mark.asyncio
async def test_bot_api_client_retries_connection_failure(monkeypatch):
    attempts = 0
    original_client = httpx.AsyncClient

    async def fail_request(request):
        nonlocal attempts
        attempts += 1
        raise httpx.ConnectError("connection refused", request=request)

    monkeypatch.setattr(
        api_client.httpx,
        "AsyncClient",
        lambda **kwargs: original_client(
            transport=httpx.MockTransport(fail_request), **kwargs
        ),
    )
    monkeypatch.setattr(settings, "api_base_url", "http://127.0.0.1:8081")
    monkeypatch.setattr(settings, "api_retries", 2)
    monkeypatch.setattr(settings, "api_retry_delay_seconds", 0)

    with pytest.raises(api_client.APIUnavailableError):
        await api_client.get_api_json("/health")

    assert attempts == 3
