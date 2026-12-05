from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "ABA Smart Money Tracker"
    app_environment: str = "development"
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
    telegram_chat_id: str = ""
    telegram_allowed_user_ids: str = ""
    telegram_webhook_secret: str = ""
    telegram_webhook_url: str = ""
    aba_integration_enabled: bool = False
    aba_api_base_url: str = ""
    aba_api_key: str = ""
    webhook_secret: str = ""
    webhook_timestamp_tolerance_seconds: int = 300
    webhook_max_body_bytes: int = 65536
    webhook_rate_limit_per_minute: int = 60
    transaction_test_events_enabled: bool = False
    timezone: str = "Asia/Phnom_Penh"
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
