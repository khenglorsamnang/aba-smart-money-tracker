import re
from urllib.parse import urlsplit

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "Fashion Store Telegram Mini App"
    app_environment: str = Field(
        default="development",
        validation_alias=AliasChoices("APP_ENVIRONMENT", "APP_ENV"),
    )
    debug: bool = False
    mongodb_uri: str = "mongodb://localhost:27017"
    mongodb_database: str = "aba_money_tracker"
    transaction_api_key: str = ""
    api_base_url: str = "http://127.0.0.1:8081"
    api_timeout_seconds: float = 5.0
    api_retries: int = 2
    api_retry_delay_seconds: float = 0.25
    max_statement_size_bytes: int = 10 * 1024 * 1024
    max_statement_pages: int = 100
    tesseract_cmd: str = ""
    ocr_languages: str = "eng"
    ocr_timeout_seconds: int = 30
    telegram_notification_retries: int = 2
    telegram_retry_delay_seconds: float = 1.0
    notification_worker_interval_seconds: float = 2.0
    notification_max_attempts: int = 8
    notification_lease_seconds: int = 60
    telegram_weekly_report_hour: int = 8
    telegram_monthly_report_hour: int = 8
    cors_origins: str = "http://127.0.0.1:5173,http://localhost:5173"
    telegram_bot_token: str = ""
    telegram_bot_username: str = ""
    telegram_notifications_enabled: bool = True
    telegram_webhook_enabled: bool | None = None
    telegram_chat_id: str = ""
    telegram_allowed_user_ids: str = ""
    telegram_webhook_secret: str = ""
    telegram_webhook_url: str = ""
    telegram_poll_interval_seconds: float = 1.0
    telegram_drop_pending_updates: bool = False
    aba_integration_enabled: bool = False
    aba_api_base_url: str = ""
    aba_api_key: str = ""
    webhook_secret: str = ""
    webhook_timestamp_tolerance_seconds: int = 300
    webhook_max_body_bytes: int = 65536
    webhook_rate_limit_per_minute: int = 60
    transaction_test_events_enabled: bool = False
    timezone: str = "Asia/Phnom_Penh"
    session_secret: str = ""
    session_ttl_hours: int = 168
    telegram_initdata_max_age_seconds: int = 86400
    telegram_admin_ids: str = ""
    abapayway_base_url: str = Field(
        default="",
        validation_alias=AliasChoices("ABAPAYWAY_BASE_URL", "ABA_PAYWAY_API_URL"),
    )
    abapayway_merchant_id: str = Field(
        default="",
        validation_alias=AliasChoices("ABAPAYWAY_MERCHANT_ID", "ABA_PAYWAY_MERCHANT_ID"),
    )
    abapayway_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("ABAPAYWAY_API_KEY", "ABA_PAYWAY_API_KEY"),
    )
    abapayway_secret: str = ""
    abapayway_mode: str = "sandbox"
    cloudinary_url: str = ""
    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore",
        populate_by_name=True,
    )

    @field_validator("mongodb_uri")
    @classmethod
    def validate_mongodb_uri(cls, value: str) -> str:
        parsed = urlsplit(value.strip())
        if parsed.scheme not in {"mongodb", "mongodb+srv"} or not parsed.netloc:
            raise ValueError("MONGODB_URI must be a valid mongodb:// or mongodb+srv:// URI")
        return value.strip()

    @field_validator("mongodb_database")
    @classmethod
    def validate_mongodb_database(cls, value: str) -> str:
        if not value.strip() or any(
            character in value for character in ("/", "\\", ".", '"', "$", "\x00")
        ):
            raise ValueError("MONGODB_DATABASE must be a valid non-empty database name")
        return value.strip()

    @field_validator(
        "telegram_admin_ids",
        "telegram_allowed_user_ids",
        mode="before",
    )
    @classmethod
    def normalize_labeled_telegram_ids(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        normalized = []
        for item in value.split(","):
            item = item.strip()
            labeled_id = re.fullmatch(r"ID\s*[:#]?\s*(\d+)", item, re.IGNORECASE)
            normalized.append(labeled_id.group(1) if labeled_id else item)
        return ",".join(normalized)

    @property
    def use_telegram_webhook(self) -> bool:
        if self.telegram_webhook_enabled is not None:
            return self.telegram_webhook_enabled
        # Preserve deployments that used a webhook URL before the mode flag existed.
        return bool(self.telegram_bot_token and self.telegram_webhook_url.strip())

    def validate_runtime(self) -> None:
        if self.telegram_poll_interval_seconds <= 0:
            raise ValueError("TELEGRAM_POLL_INTERVAL_SECONDS must be greater than zero")

        self._validate_id_list("TELEGRAM_ADMIN_IDS", self.telegram_admin_ids, positive=True)
        self._validate_id_list(
            "TELEGRAM_ALLOWED_USER_IDS", self.telegram_allowed_user_ids, positive=True
        )

        if self.use_telegram_webhook:
            if not self.telegram_bot_token:
                raise ValueError("TELEGRAM_BOT_TOKEN is required when webhook mode is enabled")
            parsed_webhook_url = urlsplit(self.telegram_webhook_url.strip())
            if (
                parsed_webhook_url.scheme != "https"
                or not parsed_webhook_url.netloc
                or parsed_webhook_url.username
                or parsed_webhook_url.password
            ):
                raise ValueError(
                    "TELEGRAM_WEBHOOK_URL must be an absolute HTTPS URL without embedded credentials"
                )
            if not _is_valid_telegram_webhook_secret(self.telegram_webhook_secret):
                raise ValueError(
                    "TELEGRAM_WEBHOOK_SECRET must be 1-256 characters using only letters, numbers, underscores, or hyphens"
                )

        if self.app_environment.lower() in {"production", "prod"}:
            if len(self.session_secret) < 32:
                raise ValueError("SESSION_SECRET must contain at least 32 characters in production")
            if len(self.transaction_api_key) < 32:
                raise ValueError(
                    "TRANSACTION_API_KEY must contain at least 32 characters in production"
                )
            if self.aba_integration_enabled and len(self.webhook_secret) < 32:
                raise ValueError(
                    "WEBHOOK_SECRET must contain at least 32 characters when ABA integration is enabled"
                )

    @staticmethod
    def _validate_id_list(name: str, values: str, *, positive: bool) -> None:
        for value in (part.strip() for part in values.split(",")):
            if not value:
                continue
            try:
                identifier = int(value)
            except ValueError:
                raise ValueError(
                    f"{name} must be blank or a comma-separated list of positive numeric "
                    "Telegram user IDs (an `ID:` label before a number is allowed)"
                ) from None
            if positive and identifier <= 0:
                raise ValueError(
                    f"{name} must contain only positive numeric Telegram user IDs"
                )


def _is_valid_telegram_webhook_secret(value: str) -> bool:
    import re

    return bool(re.fullmatch(r"[A-Za-z0-9_-]{1,256}", value))


settings = Settings()
