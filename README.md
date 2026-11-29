# FunPay AutoBot

[![CI](https://github.com/Delukich/funpay-autobot/actions/workflows/ci.yml/badge.svg)](https://github.com/Delukich/funpay-autobot/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.13-blue)
![FastAPI](https://img.shields.io/badge/FastAPI-009688)
![License](https://img.shields.io/badge/license-MIT-green)

**A self-hosted listing and sales-management tool for FunPay sellers.**

FunPay AutoBot brings market research, listing preparation, publication tracking, and optional automation into one local web panel. An optional Telegram bot provides auto-copy controls, original-listing lookup, and notifications.

> This is an independent project and is not affiliated with or endorsed by FunPay. It interacts with FunPay through its website; there is no official listings API used by this application.

## What it does

- **Analyze a category:** inspect listing prices and seller information, compare offers, and filter by rating, reviews, price, online status, auto-delivery, rentals, and seller blocklist.
- **Prepare listings:** create drafts from products or competitor listings, map category fields, transfer competitor images, and optionally generate Russian and English listing text through a configurable AI provider chain.
- **Publish and manage offers:** review drafts, queue publications, track offer state, and manage supported offer fields such as price, stock, and activity.
- **Run auto-copy campaigns:** choose categories, copy targets, filters, ordering, and pacing; preview matching competitor listings before enabling a campaign.
- **Monitor originals:** check copied source listings and choose whether disappearance should trigger a notification or a replacement workflow.
- **Use the web panel or Telegram:** the web panel is the primary interface. The optional bot supports auto-copy operations and original-listing lookup. The web panel, bot, and notifications support English and Ukrainian.

The application does not guarantee that a marketplace operation will succeed. It validates offer forms and reconciles uncertain publication results to reduce duplicate risk, but FunPay page changes or ambiguous remote outcomes may still require manual review.

## How it works

1. The application stores configuration, catalog data, drafts, products, publications, and monitoring state in PostgreSQL.
2. The web panel calls the API; Telegram handlers delegate to the same application service operations.
3. Services use the FunPay website for catalog, listing, account, and publication operations. AI rewriting is sent to the configured provider when requested.
4. Optional background jobs process the publication queue, auto-copy campaigns, account monitoring, and original-listing monitoring.

Background jobs are controlled by configuration. The publication worker and account monitor are disabled by default; auto-copy and original monitoring require a configured FunPay session and their respective settings.

## Architecture and technology

| Component | Responsibility |
| --- | --- |
| `app/main.py`, `app/templates/`, `app/static/` | FastAPI application and browser-based panel (Jinja templates and vanilla JavaScript). |
| `app/api/` | HTTP routes, input validation, and response schemas. |
| `app/services/` | Listing, market, publication, pacing, monitoring, notification, and AI-provider logic. |
| `app/integrations/` | FunPay HTTP/parsing code and Telegram notification client. |
| `app/telegram/` | aiogram bot handlers, keyboards, access checks, and translation middleware. |
| `app/jobs/` | Background publication, auto-copy, monitoring, and original-watch loops. |
| `app/db/models/`, `migrations/` | SQLAlchemy models and Alembic schema migrations. |
| `app/i18n/` | Ukrainian source messages and English translation catalogs. |
| `tests/` | Unit and API tests using fixtures, mock transports, and SQLite test databases. |

The stack includes Python 3.13 (the version used by CI), FastAPI, SQLAlchemy, Alembic, PostgreSQL, httpx, aiogram, Jinja2, and pytest. See [Architecture](docs/ARCHITECTURE.md) for implementation details.

## Requirements

- Windows 10/11 for the installation steps below.
- Python 3.13, which is the version tested in CI. The repository does not declare a formal minimum Python version.
- PostgreSQL. CI runs migration checks against PostgreSQL 16; the project does not declare a minimum supported PostgreSQL version.
- A FunPay account and session cookie for FunPay operations.
- An API key for at least one selected remote AI provider if you use AI rewriting, or a running local Ollama service.
- Telegram is optional.

## Install on Windows

1. Install Git, Python 3.13, and PostgreSQL. Start PostgreSQL before continuing.
2. Clone the repository and create a virtual environment:

   ```powershell
   git clone https://github.com/Delukich/funpay-autobot.git
   Set-Location funpay-autobot
   python -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   ```

3. Create a database and application user in PostgreSQL (for example, in SQL Shell):

   ```sql
   CREATE USER funpay_app WITH PASSWORD 'replace_with_a_password';
   CREATE DATABASE funpay_autobot OWNER funpay_app;
   ```

4. Create and edit the local configuration:

   ```powershell
   Copy-Item .env.example .env
   notepad .env
   ```

   Replace `DB_PASSWORD=your_password_here`. Add your `FUNPAY_GOLDEN_KEY` and the credentials for the AI providers you intend to use. `.env.example` documents the available options. If Ollama is not installed and running, remove `ollama` from `AI_PROVIDERS`.

5. Apply the database migrations:

   ```powershell
   .\.venv\Scripts\python.exe -m alembic upgrade head
   ```

6. Start the application by double-clicking `Start FunPayAutoBot.bat`, or run:

   ```powershell
   .\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-proxy-headers
   ```

7. Open <http://127.0.0.1:8000>. In **Settings**, check the FunPay connection and synchronize the catalog before selecting categories.

The launcher applies migrations before starting the server. For a more detailed Windows walkthrough, see [Setup from scratch](docs/SETUP_FROM_SCRATCH.md).

## Configuration

Configuration is read from `.env`; do not commit that file. Common settings include:

| Setting | Purpose |
| --- | --- |
| `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD` | PostgreSQL connection. `DB_PASSWORD` is required. |
| `FUNPAY_GOLDEN_KEY` | FunPay session cookie used for authenticated marketplace operations. Treat it as an account credential. |
| `AI_PROVIDERS` and provider keys | Ordered AI providers: `groq`, `gemini`, `openrouter`, and/or `ollama`. Providers without required credentials/configuration are skipped. |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ALLOWED_USER_IDS` | Enable the optional bot and restrict who can control it. User IDs are comma-separated. |
| `TELEGRAM_CHAT_ID` | Optional destination for application notifications. |
| `TELEGRAM_BOT_IN_SERVER` | Start bot polling with the web server (`true`, default), or run the bot separately (`false`). Use only one polling process per bot token. |
| `PUBLICATION_WORKER_ENABLED`, `MONITOR_ENABLED` | Enable the publication queue worker and account monitor; both default to `false`. |
| `PUBLISH_MIN_DELAY_SECONDS`, `PUBLISH_MAX_DELAY_SECONDS`, `PUBLISH_DAILY_LIMIT` | Default publication pacing, configurable in the application for auto-copy. |

See [`.env.example`](.env.example) for all settings and defaults. Provider availability, terms, and quotas depend on each provider and can change. Ollama runs locally when configured; remote providers receive the prompt and listing text submitted for rewriting.

## Telegram

Create a bot with BotFather, set `TELEGRAM_BOT_TOKEN`, and add one or more authorized numeric IDs to `TELEGRAM_ALLOWED_USER_IDS`. Start a private chat with the bot and send `/start`. The bot can run in the server process by default or separately with `python -m app.telegram.main` when `TELEGRAM_BOT_IN_SERVER=false`.

Only one process should poll a given bot token at a time. Telegram control access is restricted to the configured IDs. `TELEGRAM_CHAT_ID` is separately used for outbound notifications.

## AI providers

`AI_PROVIDERS` controls provider order. Supported providers are Groq and OpenRouter (OpenAI-compatible APIs), Gemini, and local Ollama. Set the corresponding API key and, where needed, model list in `.env`. OpenRouter models are configured through `OPENROUTER_MODELS`. If Ollama is included, its server must be reachable at `OLLAMA_BASE_URL` and the configured model must be available locally.

The application requests Russian and English rewritten listing text together. Remote providers receive the prompt, which includes the listing content and relevant offer facts. Provider-specific availability and billing are outside the application's control.

## Security and privacy

- The web server binds to loopback (`127.0.0.1:8000`) and applies local Host and same-origin checks. It has no user-login system; do not expose it to a network or put it behind a proxy without reviewing the security model.
- `.env` contains credentials and is excluded from Git. It is not encrypted; protect access to the file and the computer account.
- FunPay operations use the configured session cookie. AI prompts go to the configured provider; choose local Ollama if you do not want prompts sent to a remote AI provider.
- Telegram messages are sent to the configured bot/chat. Avoid including private customer or account information in listing content or notifications.
- Review FunPay's current rules before automating marketplace activity. Site markup and behavior can change.

## Testing

Install development dependencies and run the test suite from PowerShell:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
$env:DB_PASSWORD = "ci"
.\.venv\Scripts\python.exe -m pytest -q
```

The required test password is a placeholder; API tests use SQLite fixtures. CI also applies and checks migrations against its own PostgreSQL service. The suite does not require FunPay, Telegram, or AI credentials.

## Limitations

- FunPay integration uses website pages rather than an official listings API; markup changes can require code updates. No live compatibility claim is made by the fixture-based tests.
- Auto-copy and publishing support lot categories, not currency (`chips`) categories.
- The publication worker and account monitor are disabled by default and must be enabled in `.env`.
- A publication with an ambiguous result is not blindly retried, but manual reconciliation may be needed.
- The panel is designed for local access on port 8000; the launcher and Host validation do not support changing the port through a command-line override alone.

## License

This repository includes an [MIT License](LICENSE).
