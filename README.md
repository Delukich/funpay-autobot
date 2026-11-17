# FunPay AutoBot

[![CI](https://github.com/Delukich/funpay-autobot/actions/workflows/ci.yml/badge.svg)](https://github.com/Delukich/funpay-autobot/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.13-blue)
![FastAPI](https://img.shields.io/badge/FastAPI-009688)
![License](https://img.shields.io/badge/license-MIT-green)

**A self-hosted automation tool for sellers on [FunPay](https://funpay.com), a marketplace for game accounts, items and services.**
It watches competitors' listings, copies the best ones into your own shop with freshly AI-written texts, prices them correctly after the marketplace fee, publishes them at a safe pace, and replaces them automatically when the original disappears. Everything is controlled from a web panel or a Telegram bot.

> 🇺🇦 [Українська версія](README.uk.md) · The web panel and the Telegram bot are available in **English and Ukrainian** (switch in the sidebar or with `/language` in the bot).

> **Disclaimer.** This is an independent hobby project, not affiliated with or endorsed by FunPay. FunPay has no public API for listings, so the app drives the website with your own session cookie. Use it only with your own account and check the marketplace rules before automating anything.

## Why it exists

Running a FunPay shop by hand means opening hundreds of competitor listings, rewriting their texts, calculating prices that include the marketplace fee, creating lots one by one (FunPay punishes bursts of identical activity) and noticing when a source listing is gone. AutoBot turns that into a queue you configure once.

## What it does

| Area | Highlights |
| --- | --- |
| **Market analysis** | Price statistics (min, quartiles, median), share of online / auto-delivery sellers, strongest listings ranked by *rating × reviews + online + auto-delivery*, category parameters and common title words. Filter by rating, reviews, price, online, auto-delivery, rentals and a seller blocklist. |
| **Competitor copying** | Copies a listing in one click: category parameters mapped only when confirmed, competitor photos re-uploaded to your account, **RU + EN texts rewritten by AI in a single request** (facts kept, no new promises added), price calculated so buyers see the competitor's price *after* FunPay's fee. |
| **Auto-copy campaigns** | A queue of categories, each with a target number of copies, selection criteria and ordering. Criteria can be **shared by all categories** or overridden per category. A live preview shows exactly which listings would be copied next. Runs in the background, one listing at a time. |
| **Anti-spam pacing** | Random pause between publications (configurable range), rolling 24-hour limit, a single exclusive publish slot, automatic pause when FunPay answers HTTP 429. |
| **Original watch** | Periodically checks that each competitor original still exists. When one vanishes (confirmed twice, with a guard against mass false alarms) it can notify you, or **publish a replacement first and delete the old copy afterwards**. |
| **Find the original** | Paste the title of a sold lot and see which competitor listing it was copied from. |
| **Price multiplier** | Sell copies at `competitor price × N` (for example `×1.2`), applied everywhere copies are made. |
| **Publishing queue** | Draft → ready → queue → published. Duplicate protection, retries only for network errors, and a manual mode that prepares copy-paste data for you. |
| **Offer management** | Sync the state of all your lots, change price / stock / activity with verification, delete lots. |
| **Monitoring & alerts** | Detects lots that disappeared from FunPay and new paid orders, with Telegram notifications. |
| **Telegram control panel** | Manage the whole auto-copy queue from your phone: status, categories, targets, criteria, ordering, price multiplier, pacing, previews, on/off. Access is restricted to allowed Telegram user IDs. |
| **Two interface languages** | English and Ukrainian in the web panel, the Telegram bot and the notifications, switchable at any time. Translations live in plain JSON files and a test fails if a new text is left untranslated. |
| **Free AI text generation** | Provider chain *Groq → Gemini → OpenRouter → local Ollama* with per-model cooldowns on rate limits. No paid API required. |

## Architecture

```mermaid
flowchart LR
    subgraph UI["Interfaces"]
        WEB["Web panel<br/>(Jinja + vanilla JS)"]
        TG["Telegram bot<br/>(aiogram 3)"]
    end

    subgraph APP["FastAPI application"]
        API["REST API"]
        SVC["Services<br/>copy · pricing · pacing · AI · watch"]
        JOBS["Background jobs<br/>auto-copy · publisher · original watch · monitor"]
    end

    DB[("PostgreSQL")]
    FP["FunPay<br/>(web interface, session cookie)"]
    AI["AI providers<br/>Groq · Gemini · OpenRouter · Ollama"]

    WEB --> API
    TG --> SVC
    API --> SVC
    JOBS --> SVC
    SVC --> DB
    SVC --> FP
    SVC --> AI
```

- **One business-logic layer.** The REST API, the Telegram bot and the background jobs all call the same services, so a rule (for example "a category cannot be added twice") exists once and behaves identically everywhere.
- **Single process.** `uvicorn app.main:app` starts the web panel, the background loops and the Telegram bot together.
- **SQLAlchemy 2 + Alembic** for persistence and schema migrations.
- **`httpx`** client with hand-written HTML parsers for FunPay pages (there is no official API).

### Engineering notes

A few problems that shaped the design:

- **Never publish twice.** FunPay does not return the ID of a newly created lot. The publisher stores a snapshot of your existing lots before saving, then reconciles by diffing afterwards. If the result is ambiguous (timeout, ambiguous match) it refuses to retry automatically and flags the publication for a human instead of risking a duplicate.
- **Correct prices.** Category pages show the *buyer* price (with the marketplace fee) while the lot form takes the *seller* price. The app asks FunPay's own calculator for the fee factor and searches for the seller price whose buyer price matches the target, handling rounding to the cent.
- **Rate-limit friendly.** Pacing is derived from the time of the previous save, so the random pause stays stable across checks and restarts. A process-wide lock guarantees one publication at a time across the UI, the queue and the auto-copy loop.
- **Safe form validation.** Marketplace limits (for example the 30-line description limit) were discovered with a probe that submits the form with an empty price: FunPay returns every field error and creates nothing.
- **Resilient background loops.** Session expiry is detected and surfaced as a banner and a notification; 429 responses pause the loop; repeated failures of the same kind stop a category instead of hammering the site.
- **Tests without the internet.** 460+ tests run against in-memory SQLite and saved HTML fixtures; nothing talks to FunPay or to an AI provider.

## Tech stack

Python 3.13 · FastAPI · SQLAlchemy 2 · Alembic · PostgreSQL · httpx · aiogram 3 · Jinja2 · vanilla JavaScript · pytest

## Quick start

Requirements: Python 3.13, PostgreSQL, a FunPay account.

```bash
git clone https://github.com/Delukich/funpay-autobot.git
cd funpay-autobot
python -m venv .venv
# Windows: .venv\Scripts\activate    Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
```

Create the database:

```sql
CREATE USER funpay_app WITH PASSWORD 'choose_a_password';
CREATE DATABASE funpay_autobot OWNER funpay_app;
```

Configure and migrate:

```bash
cp .env.example .env        # then edit .env
alembic upgrade head
```

Start everything (web panel, background jobs and the Telegram bot) with one command:

```bash
uvicorn app.main:app --port 8000
```

Open <http://localhost:8000>, go to **Settings → Check connection → Sync catalog**, then to **Auto-copy** to add your first category.

New to Python or PostgreSQL? There is a step-by-step Windows guide in Ukrainian: [docs/uk/SETUP_FROM_SCRATCH.md](docs/uk/SETUP_FROM_SCRATCH.md).

### Configuration

All settings live in `.env` (see [`.env.example`](.env.example) for every option). The important ones:

| Variable | Purpose |
| --- | --- |
| `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD` | PostgreSQL connection. |
| `FUNPAY_GOLDEN_KEY` | Your FunPay session cookie (`golden_key`). **Full access to your account — keep it secret.** Get it from your browser's DevTools → Application → Cookies → `funpay.com`. |
| `GROQ_API_KEY` | Free key from [console.groq.com](https://console.groq.com/keys). Gemini / OpenRouter / Ollama are optional fallbacks. |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ALLOWED_USER_IDS` | Optional Telegram control. Create a bot with [@BotFather](https://t.me/BotFather); only the listed user IDs can use it. |
| `PUBLISH_MIN_DELAY_SECONDS`, `PUBLISH_MAX_DELAY_SECONDS`, `PUBLISH_DAILY_LIMIT` | Default pacing (also editable in the UI). |
| `TELEGRAM_BOT_IN_SERVER` | `true` starts the bot together with the server; `false` to run `python -m app.telegram.main` separately. |

Secrets never leave `.env`, which is git-ignored.

## Using the Telegram bot

Send `/start` to your bot, then **⚙️ Auto-copy**:

```
⚙️ Auto-copy
├─ 📋 Categories → category card
│    ├─ enable / disable, move up / down, delete
│    ├─ 🎯 target number of copies (or "until FunPay's limit")
│    ├─ 🎛 criteria and ordering (own or shared)
│    └─ 👀 preview of the listings that will be copied
├─ 🎛 Shared criteria for all categories
├─ 💰 Copy price multiplier
├─ ⏱ Pause and daily limit
└─ ▶️ Turn auto-copy on / off
```

Dangerous actions (turning auto-copy on, deleting a category, resetting criteria) ask for confirmation.

## Project structure

```
app/
  api/                  FastAPI routers
  db/models/            SQLAlchemy models
  integrations/funpay/  HTTP client and page parsers for FunPay
  jobs/                 background loops: publisher, auto-copy, original watch, monitor
  services/             business logic: catalog, drafts, publishing, pricing, pacing, AI, auto-copy
  telegram/             aiogram bot: menus, keyboards, FSM states
  static/, templates/   web panel
migrations/             Alembic migrations
i18n/                   English translations (JSON message catalogs)
tests/                  pytest suite (+ saved HTML fixtures)
docs/                   architecture notes
```

More detail: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Tests

```bash
pip install -r requirements-dev.txt
pytest
```

The suite uses in-memory SQLite and recorded FunPay markup, so it needs neither the internet nor your account.

## Translating the interface

Ukrainian is the source language: every user-facing string in the code and the templates is written in Ukrainian and is looked up in `app/i18n/en/*.json` to get its English version. Strings built at run time use patterns such as `"Показано {0} із {1}"`, so the code that builds them does not need to know about translations. A missing translation simply falls back to Ukrainian, and `tests/test_i18n.py` fails until it is added, so the catalog cannot silently fall behind. See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#internationalisation) for the design and for how to add another language.

## Limitations

- Only **lot** categories are supported; in-game currency tables (`/chips/…`) are not.
- FunPay has no official listing API. Site changes may require parser updates.
- Photos can be transferred only from competitor listings while copying; there is no photo upload for hand-written drafts.
- The texts of a published lot cannot be edited from the app (only price, stock and activity); delete and republish instead.
- Texts that come from FunPay itself (listing titles, FunPay's own error messages) are shown as FunPay returns them.

## Roadmap

- Screenshots / demo mode with sample data
- Optional per-category price multiplier
- Docker Compose setup

## License

[MIT](LICENSE)
