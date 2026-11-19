# Architecture notes

How the main features of FunPay AutoBot are built. For setup and usage see the [README](../README.md).

## Layers

```
interfaces        web panel (Jinja + vanilla JS)      Telegram bot (aiogram)
                          │                                   │
application       REST API (app/api)  ───────────►  services (app/services)  ◄── background jobs (app/jobs)
                                                          │        │        │
infrastructure                                    PostgreSQL    FunPay    AI providers
```

- `app/api` – thin FastAPI routers: validation, serialization, HTTP errors.
- `app/services` – all business rules. The Telegram bot reuses these (and the router functions) instead of re-implementing them.
- `app/jobs` – long-running asyncio loops started by the FastAPI lifespan: publication worker, auto-copy, original watch, monitor, Telegram polling.
- `app/integrations/funpay` – an `httpx` client plus HTML parsers for category pages, offer pages, the offer form and account pages.

## Copying a competitor listing

Entry point: `competitor_copy.copy_and_publish_source_offer`. The pipeline is ordered so that everything that can reject an offer runs **before** the AI call and before anything is sent to FunPay:

1. Take a PostgreSQL advisory lock on *(category, source offer)* and the process-wide publish slot.
2. Return the existing publication if the source was already copied; resume a failed one safely.
3. Check pacing (pause + daily limit) – refused attempts cost no AI quota.
4. Load the cached category page and the live offer form, then the competitor's offer page.
5. Map the competitor's parameters onto the form fields. A parameter is transferred only when its id and label are both confirmed by the form; unknown values are never guessed.
6. Compute the price (see below) and the stock. The stock is read from the category list or the offer page; when the original shows none (typical for single accounts) it is 1.
7. Generate Russian and English texts in **one** AI request.
8. Fit the description to FunPay's 30-line limit.
9. Validate the full payload against the real form (required fields).
10. Re-upload photos to the seller's account and put their ids in the form.
11. Record a snapshot of the seller's existing offers, then save the offer and reconcile.

## Pricing

One rule everywhere: the price seen in the original lot (on the category page) times the *price multiplier* goes into the "price per piece" field of the offer form as it is (`app_settings.copy_target_price`: 300 × 1.1 = 330). FunPay adds its own marketplace fee on top of the form price, so the app never calculates the fee itself. Copying (auto-copy, the Market button, replacement of vanished originals), the copy preview and lots composed from market statistics all follow this rule.

## Publishing without duplicates

FunPay does not return the id of a created offer. `funpay_publisher.publish_offer`:

- stores a snapshot of the seller's offers in the category **before** the save request,
- after saving, diffs the offer list and matches the new offer by its full form payload,
- raises an *uncertain result* error (never retried automatically) when the request or the follow-up listing fails, or when zero or several candidates match.

Uncertain publications are surfaced in the UI and can be reconciled manually by entering the offer id.

## Auto-copy

`auto_copy.run_auto_copy_once` performs at most one save per tick:

1. Guards: feature switch, global 429 pause, pacing, valid FunPay session.
2. Categories are processed in order. A category finishes when it reaches its target, FunPay refuses more offers (keyword detection, or two refused saves in a row), or no candidates are left.
3. Candidates = market offers passing the category's criteria (own, or the shared ones), ordered by the chosen strategy, minus own offers, already-copied offers and offers previously skipped.
4. Failure classification decides whether the *offer* is bad (skip it), the *category* is unsupported (same reason three times → stop), FunPay is unhappy (retry later) or the result is uncertain (stop and ask a human).

Criteria resolution: a category has either its own criteria/order or follows the shared ones stored in the application settings; changing the shared criteria immediately affects every following category.

## Anti-spam pacing

`publish_pacing` keeps a random but reproducible pause (seeded from the previous save time), a rolling 24-hour counter combining database and in-memory saves, and an exclusive publish lock. Values come from the UI settings, falling back to `.env`.

## Original watch

For every copy the app periodically requests the competitor's offer page:

| Response | Meaning |
| --- | --- |
| 200 | alive |
| 404 with the "offer not found" marker | gone (needs two confirmations, rechecked after 10 minutes) |
| 429 | rate limited – back off |
| anything else | unknown – never counted as "gone" |

A mass-anomaly guard ignores a batch where most originals appear gone at once. In *replace* mode the app **publishes the replacement first** (one that satisfies the category criteria), records which offer replaced which, and only then deletes the old copy.

## AI text generation

`ai_text.rewrite_listing_bilingual` tries providers in the configured order (Groq → Gemini → OpenRouter → Ollama). Each provider/model has a cooldown after a rate-limit response; providers without a key are skipped. One request returns both languages as JSON, which is validated (language checks, minimum length, line limit) before use.

## Telegram bot

`app/telegram` contains aiogram routers with an `AccessMiddleware` that allows only configured user ids. Callback data uses a short `ac:` prefix with compact action codes (well below Telegram's 64-byte limit). Multi-step input (target counts, criteria values, adding a category) uses FSM states. Every operation delegates to the same functions as the web API, executed in a worker thread so the event loop never blocks.

The bot can run inside the web server process or alone; a cross-process lock on the bot token prevents two processes from polling the same bot.

## Testing strategy

- Unit and API tests run against in-memory SQLite with FastAPI's `TestClient`.
- FunPay behaviour is covered by saved HTML fixtures and fake clients; nothing in the suite performs a real request.
- Telegram handlers are tested with fake `Message` / `CallbackQuery` objects and an in-memory FSM storage.
- Database schema drift is checked with `alembic check` in CI.

## Internationalisation

The interface exists in Ukrainian (the source language) and English.

**Message ids are the Ukrainian texts themselves.** A catalog (`app/i18n/<lang>/*.json`) maps a Ukrainian string to its translation:

```json
{
  "Зберегти": "Save",
  "Показано {0} із {1} чернеток": "Showing {0} of {1} drafts"
}
```

Strings with `{0}`, `{1}`… are *patterns*. Text that the code builds at run time (f-strings, template literals) is matched against the patterns and its parts are put back into the translation, so the code that produces it stays free of translation calls. Arguments are translated recursively, and multi-line or `" · "`/`", "`-joined text is translated part by part. A text without a translation is shown as it is, so the interface degrades gracefully.

One algorithm, three places (`app/core/i18n.py`, mirrored in `app/static/app.js`):

| Where | How |
| --- | --- |
| Jinja templates | `{{ _("Зберегти") }}`; the language comes from the request |
| Browser scripts | `window.I18N` (served by `/i18n.js`) plus a thin layer over `textContent`, `append`, `confirm`… that translates the text on its way to the page |
| Python messages (API errors, notifications) | translated at the boundary: the error handlers translate `detail`, `send_telegram` translates the notification |
| Telegram bot | an aiogram session middleware translates texts, captions and button labels of every outgoing request |

**Choosing the language.** A cookie set by the language switch wins, then the language saved in the settings (shared with the Telegram bot and the notifications, which have no browser), then the browser's `Accept-Language` (Ukrainian/Russian → Ukrainian, otherwise English).

**Keeping translations complete.** `app/i18n/extract.py` finds every Cyrillic string in the templates (`_()` calls), the scripts (string and template literals) and the Python code (constants and f-strings), and `tests/test_i18n.py` fails if one has no translation. Strings that are not shown to people (parsing patterns, keywords, FunPay markers) are listed in `app/i18n/ignore.json`. Further tests check that translations keep their placeholders, contain no Cyrillic, and that every page renders without Cyrillic text when English is chosen.

**Adding a language.** Add its code to `SUPPORTED_LANGUAGES` in `app/core/i18n.py`, create `app/i18n/<code>/*.json` with the translations and extend `LANGUAGE_NAMES`; the switch, the browser script and the bot pick it up.
