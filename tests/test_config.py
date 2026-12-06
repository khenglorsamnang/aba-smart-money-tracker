import pytest
from pydantic import ValidationError

from app.config import Settings


def test_invalid_mongodb_uri_is_rejected_during_settings_load():
    with pytest.raises(ValidationError, match="MONGODB_URI"):
        Settings(_env_file=None, mongodb_uri="https://not-mongodb.example")


def test_runtime_validation_rejects_non_numeric_admin_ids():
    settings = Settings(_env_file=None, telegram_admin_ids="123,not-a-number")
    with pytest.raises(ValueError, match="positive numeric Telegram user IDs"):
        settings.validate_runtime()


def test_production_requires_strong_application_secrets():
    settings = Settings(
        _env_file=None,
        app_environment="production",
        transaction_api_key="too-short",
        session_secret="also-too-short",
    )
    with pytest.raises(ValueError, match="SESSION_SECRET"):
        settings.validate_runtime()


def test_polling_mode_does_not_require_webhook_url_or_secret():
    settings = Settings(
        _env_file=None,
        telegram_bot_token="test-token",
        telegram_webhook_enabled=False,
        telegram_webhook_url="",
        telegram_webhook_secret="",
    )
    settings.validate_runtime()


def test_webhook_mode_requires_valid_secret():
    settings = Settings(
        _env_file=None,
        telegram_bot_token="test-token",
        telegram_webhook_enabled=True,
        telegram_webhook_url="https://store.example/telegram/webhook",
        telegram_webhook_secret="invalid secret",
    )
    with pytest.raises(ValueError, match="TELEGRAM_WEBHOOK_SECRET"):
        settings.validate_runtime()


def test_app_env_and_payway_variable_aliases(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("ABA_PAYWAY_API_URL", "https://payway.example/api")
    monkeypatch.setenv("ABA_PAYWAY_MERCHANT_ID", "merchant")
    monkeypatch.setenv("ABA_PAYWAY_API_KEY", "api-key")

    settings = Settings(_env_file=None)

    assert settings.app_environment == "production"
    assert settings.abapayway_base_url == "https://payway.example/api"
    assert settings.abapayway_merchant_id == "merchant"
    assert settings.abapayway_api_key == "api-key"


def test_telegram_admin_ids_accept_a_copied_id_label():
    settings = Settings(
        _env_file=None,
        telegram_admin_ids="ID: 123456789",
        telegram_allowed_user_ids="ID987654321",
    )

    assert settings.telegram_admin_ids == "123456789"
    assert settings.telegram_allowed_user_ids == "987654321"
    settings.validate_runtime()


def test_http_client_logs_do_not_emit_request_urls():
    import logging

    from app.logging_config import configure_logging

    configure_logging()

    assert logging.getLogger("httpx").level == logging.WARNING
    assert logging.getLogger("httpcore").level == logging.WARNING
