
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    DB_HOST: str = "localhost"
    DB_PORT: int = 5432
    DB_NAME: str = "funpay_autobot"
    DB_USER: str = "funpay_app"
    DB_PASSWORD: str
    FUNPAY_GOLDEN_KEY: str | None = None
    # Ordered AI providers for listing rewrites; ones without a key are skipped.
    AI_PROVIDERS: str = "groq,gemini,openrouter,ollama"
    AI_TOTAL_TIMEOUT_SECONDS: float = 240
    AI_REQUEST_TIMEOUT_SECONDS: float = 60
    AI_MAX_OUTPUT_TOKENS: int = 4096
    # Emojis in rewritten listings: "match" - new, fitting emojis in about the
    # source's amount (none if the source has none); "always"; "off".
    AI_EMOJI_MODE: str = "match"

    # Groq: free key at https://console.groq.com/keys (no card needed).
    GROQ_API_KEY: str | None = None
    GROQ_MODELS: str = "qwen/qwen3.8-27b,openai/gpt-oss-120b,openai/gpt-oss-20b"
    GROQ_BASE_URL: str = "https://api.groq.com/openai/v1"

    # OpenRouter: free key at https://openrouter.ai/keys; use models ending in ":free".
    OPENROUTER_API_KEY: str | None = None
    OPENROUTER_MODELS: str = ""
    OPENROUTER_BASE_URL: str = "https://openrouter.ai/api/v1"

    GEMINI_API_KEY: str | None = None
    GEMINI_MODEL: str = "gemini-3.6-flash"
    # Tried in order when the main model is overloaded (503) or out of quota (429).
    GEMINI_FALLBACK_MODELS: str = "gemini-3.1-flash-lite,gemini-3.5-flash-lite,gemini-3.5-flash"
    GEMINI_TIMEOUT_SECONDS: float = 30
    GEMINI_MAX_RETRIES: int = 1
    GEMINI_RETRY_DELAY_SECONDS: float = 2
    OLLAMA_BASE_URL: str = "http://localhost:11434"
    OLLAMA_MODEL: str = "qwen3.5:4b"
    OLLAMA_TIMEOUT_SECONDS: float = 180
    OLLAMA_CONNECT_TIMEOUT_SECONDS: float = 5
    OLLAMA_TOTAL_TIMEOUT_SECONDS: float = 300
    OLLAMA_NUM_CTX: int = 4096
    OLLAMA_NUM_PREDICT: int = 2048

    PUBLICATION_WORKER_ENABLED: bool = False
    PUBLICATION_WORKER_INTERVAL_SECONDS: int = 10
    PUBLICATION_WORKER_BATCH_SIZE: int = 10
    PUBLICATION_MAX_ATTEMPTS: int = 3
    PUBLICATION_RETRY_DELAY_SECONDS: int = 60

    # Anti-spam pacing for every offer created on FunPay (copy button and
    # background queue): random pause between offers and a 24-hour cap.
    PUBLISH_MIN_DELAY_SECONDS: float = 30
    PUBLISH_MAX_DELAY_SECONDS: float = 120
    PUBLISH_DAILY_LIMIT: int = 50
    # How often the auto-copy loop checks whether it may publish the next offer.
    AUTO_COPY_TICK_SECONDS: int = 20
    # The monitor, the original watch and auto-copy start this many seconds
    # after each other, so FunPay does not see a burst of requests (HTTP 429).
    BACKGROUND_START_STAGGER_SECONDS: int = 25
    # Smallest gap between any two requests to funpay.com from this program
    # (all jobs, the panel and the bot together); it grows after HTTP 429.
    FUNPAY_MIN_REQUEST_INTERVAL_SECONDS: float = 0.25
    # One copy (text, photos, save) must finish within this time; otherwise it
    # is stopped at the next step and retried later instead of hanging.
    COPY_OPERATION_TIMEOUT_SECONDS: int = 240
    # A background cycle running longer than this is reported; the next cycle
    # waits for it instead of piling up.
    BACKGROUND_CYCLE_TIMEOUT_SECONDS: int = 900
    # Pause between two photo uploads of one copy (randomly up to 1.5x), so
    # FunPay does not see a burst of images; 0 = no pause.
    PHOTO_UPLOAD_PAUSE_SECONDS: float = 3.0

    # Watching the originals of copied lots (mode is chosen in Settings).
    # Each original is checked at most this often; a missing one is rechecked
    # sooner to confirm it.
    ORIGINAL_CHECK_INTERVAL_MINUTES: int = 15
    ORIGINAL_WATCH_TICK_SECONDS: int = 15
    ORIGINAL_WATCH_BATCH_SIZE: int = 100
    ORIGINAL_WATCH_MAX_CONCURRENCY: int = 4
    ORIGINAL_WATCH_INITIAL_REQUESTS_PER_SECOND: float = 1.0
    ORIGINAL_WATCH_MAX_REQUESTS_PER_SECOND: float = 4.0

    # Background monitor: checks own offers and new sales on FunPay.
    MONITOR_ENABLED: bool = False
    MONITOR_INTERVAL_MINUTES: int = 15

    # Optional Telegram notifications about publication results.
    TELEGRAM_BOT_TOKEN: str | None = None
    TELEGRAM_CHAT_ID: str | None = None
    TELEGRAM_ALLOWED_USER_IDS: str | None = None
    # Start the Telegram bot together with the web server (needs the token and
    # TELEGRAM_ALLOWED_USER_IDS). Set to false to run app.telegram.main separately.
    TELEGRAM_BOT_IN_SERVER: bool = True

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = Settings()
