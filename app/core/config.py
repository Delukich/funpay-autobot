
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    DB_HOST: str = "localhost"
    DB_PORT: int = 5432
    DB_NAME: str = "funpay_autobot"
    DB_USER: str = "funpay_app"
    DB_PASSWORD: str
    FUNPAY_GOLDEN_KEY: str | None = None
    GEMINI_API_KEY: str | None = None
    GEMINI_MODEL: str = "gemini-2.5-flash"

    PUBLICATION_WORKER_ENABLED: bool = False
    PUBLICATION_WORKER_INTERVAL_SECONDS: int = 10
    PUBLICATION_WORKER_BATCH_SIZE: int = 10
    PUBLICATION_MAX_ATTEMPTS: int = 3
    PUBLICATION_RETRY_DELAY_SECONDS: int = 60
    PUBLICATION_DELAY_BETWEEN_SECONDS: float = 5

    # Background monitor: checks own offers and new sales on FunPay.
    MONITOR_ENABLED: bool = False
    MONITOR_INTERVAL_MINUTES: int = 15

    # Optional Telegram notifications about publication results.
    TELEGRAM_BOT_TOKEN: str | None = None
    TELEGRAM_CHAT_ID: str | None = None

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = Settings()
