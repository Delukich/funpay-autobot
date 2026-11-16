# Знайти оригінал + Автокопіювання: як це реалізовано

Документ для іншого ШІ/розробника. Стек: FastAPI, SQLAlchemy, PostgreSQL, Alembic, Jinja + vanilla JS; FunPay через httpx-клієнт `FunPayClient` (cookie `golden_key`).

---

## 1. «Знайти оригінал» (зворотний пошук: наш проданий лот -> лот конкурента)

Мета: покупець купив наш лот, FunPay показує його назву (з емодзі, інколи з параметрами категорії через кому). Вставляємо назву -> бачимо, з якого лота конкурента бот зробив копію.

Файли:
- `app/services/originals.py` - матчинг (лише БД, без запитів до FunPay).
- `app/api/originals.py` - `GET /api/originals/search?q=...` і `GET /api/originals/{offer_id}?category_id=...`.
- UI: `app/templates/index.html`, секція «Знайти оригінал» (JS від ~рядка 189): поле, кнопка, картки результатів; кнопка «Знайти оригінал» на картці розкриває живі деталі.

Алгоритм `find_originals(db, title)`:
1. `normalize()`: NFKC + casefold; символи категорій Unicode `So, Sk, Cf, Mn, Me, Cs, Co` (емодзі, піктограми, variation selectors, ZWJ) замінюються пробілом; лишаються слова `\w+`.
2. Кандидати: усі `ListingDraft` з `source_offer_id IS NOT NULL` і `source_kind IS DISTINCT FROM 'own'` (лише копії конкурентів, чернетки «власний лот» виключені).
3. Порівнюються і `title` (RU), і `title_en`; береться кращий бал:
   - `exact` (1.0): списки слів рівні;
   - `with_params` (0.95): слова запиту починаються з усіх слів заголовка (FunPay дописує ", Акції, ...") або вставлена назва обрізана (запит ≥3 слів і є префіксом заголовка);
   - `similar` (SequenceMatcher ratio ≥ 0.6): нечітке співпадіння.
4. Для збігу береться Publication цього драфта (пріоритет `status == published`, потім найновіша).
5. Сортування за балом; якщо є exact/with_params, слабкі `similar` приховуються. Максимум 5 результатів.

Відповідь `/search`: match, score, draft_id, title, title_en, категорія («Гра → Підкатегорія»), наша ціна/валюта, `our_offer_id/our_url/our_state` (offer_state або status публікації), `original_offer_id/original_url`.

`GET /api/originals/{offer_id}` (читає FunPay вживу): `client.get_offer_detail(offer_id)`; якщо передано `category_id` - ще й сторінка категорії (кеш `cached_page_and_form`) для актуальної ціни та кількості. FunPay редіректить видалені лоти на інший, тому якщо `detail.offer_id != offer_id`, лот вважається недоступним (`available=false`). Повертає продавця (+ посилання), заголовок, ціну, кількість, автовидачу, параметри, короткий/повний опис, фото.

---

## 2. Автокопіювання (фонове наповнення категорій копіями лотів конкурентів)

Файли:
- `app/db/models/auto_copy.py` - модель `AutoCopyCategory` (черга категорій).
- `app/services/auto_copy.py` - логіка одного тіку.
- `app/jobs/auto_copy.py` - фоновий цикл (кожні `AUTO_COPY_TICK_SECONDS`=20 с; нічого не робить, поки `AppSettings.auto_copy_enabled` = false; перемикається з UI без рестарту).
- `app/api/auto_copy.py` - REST `/api/auto-copy`; UI `app/templates/auto_copy.html`.
- `app/services/competitor_copy.py` - копіювання ОДНОГО лота (спільне для кнопки на «Ринку», автокопіювання і заміни в моніторі оригіналів).
- `app/services/publish_pacing.py` - антиспам.
- `app/services/market.py` - `OfferFilter`, ранжування кандидатів.
- `app/services/pricing.py` - ціна з урахуванням комісії.

### 2.1 Модель `AutoCopyCategory`

| поле | зміст |
|---|---|
| `category_id` (unique, FK funpay_categories) | підкатегорія лотів |
| `position` | порядок обробки черги |
| `enabled` | вимкнена категорія пропускається |
| `target_count` | скільки живих копій бота тримати; `NULL` = до ліміту FunPay |
| `filters` (JSON) | критерії відбору (поля `OfferFilter`); `NULL` = дефолтний фільтр зі сторінки «Ринок» (`AppSettings.market_filters`) |
| `sort_by` | `strongest` / `cheapest` / `reviews` |
| `status` | `active`, `done` (досягнуто target), `limit` (FunPay відмовив), `exhausted` (нема кандидатів), `error` (потрібна увага) |
| `skipped_offer_ids` (JSON) | лоти конкурентів, які не вдалось скопіювати |
| `save_failures` | відмов збереження підряд |
| `last_error`, `last_run_at`, `next_try_at` | діагностика/бекофф |

### 2.2 Критерії (`OfferFilter`, окремо для кожної категорії)
- рейтинг продавця min/max (без відгуків = рейтинг 0);
- кількість відгуків min/max;
- ціна min/max (ціна покупця зі сторінки категорії);
- `online_only`, `auto_delivery_only`, `skip_rentals` (параметр `type` починається з аренд/оренд/rent);
- чорний список продавців (`seller_blocklist`: ніки та ID).

`exclusion_reason` повертає причину відсіву (`blocked, rating, reviews, online, auto, rental, price`); з них будується лічильник «чому відсіяно» у превʼю. `validate()` перевіряє low ≤ high. Платні промо-лоти (`promoted`) виключаються, якщо є хоч один не-промо.

Порядок копіювання (`rank_candidates`):
- `strongest`: за `offer_score = (rating/5)*ln(1+reviews) + 0.5 (онлайн) + 0.3 (автовидача)`, не більше `MAX_PER_SELLER` лотів від одного продавця;
- `cheapest`: за зростанням ціни;
- `reviews`: за спаданням відгуків.

`criteria_summary()` формує текст для UI («рейтинг від 4★ · відгуків від 50 · ціна 1–10 · порядок: найсильніші продавці»).

### 2.3 Один тік `run_auto_copy_once` (максимум ОДИН save на FunPay за тік)
Перевірки по черзі:
1. `auto_copy_enabled`, інакше "disabled".
2. Глобальна пауза після HTTP 429 (15 хв, у памʼяті).
3. `publish_pacing.blocking_reason` (див. 2.5).
4. `funpay_session.ensure`: чи сесія залогінена (інакше пауза + банер/сповіщення, треба оновити `FUNPAY_GOLDEN_KEY`).
5. Беруться категорії `enabled AND status=active` за `position`; ті, в яких `next_try_at` у майбутньому, пропускаються.

`_work_on(entry)`:
- `copied_count >= target_count` -> `done`. `copied_count` = опубліковані драфти-копії (`source_kind != own`, `Publication.status=published`, `offer_state` не `deleted/missing`) у цій категорії.
- `candidate_pool`: `copy_candidates(...)` мінус вже скопійовані, мінус `skipped_offer_ids`, мінус власні лоти (`own_seller_id`). `MarketError` -> `exhausted`; `PublishError` -> 429 = глобальна пауза, інакше retry через 5 хв.
- Пробує до `CANDIDATES_PER_TICK=2` кандидатів через `copy_and_publish_source_offer`. Обробка результатів:
  - `AIGenerationError` -> retry через 10 хв;
  - 429 від FunPay -> пауза 15 хв; транзієнтна помилка -> retry 5 хв;
  - `ServiceError 429` (антиспам) / `409` (інший лот публікується) -> просто чекати;
  - невизначений результат публікації (`UNCERTAIN_PUBLISH_MARKER`) -> статус `error`;
  - save було відправлено (`save_total` зріс) і текст відмови має ключове слово ліміту (`ліміт/limit/максимальн/exceed/...`) -> `limit`;
  - помилка поля (`is_field_error`: «заповніть усі поля», «забагато рядків», «порушення правил») -> пропускається ЛОТ, а не категорія;
  - інша відмова save -> `save_failures += 1`; 2 підряд = вважається лімітом категорії (`limit`);
  - 404/422 до save (параметри/форма не підходять) -> `_skip` лота й наступний кандидат; та сама причина 3 рази підряд -> `error` (категорія не підтримується);
  - інші збої FunPay -> retry 5 хв; неочікуване -> retry 5 хв + `last_error`.
- Успіх: скидання лічильників, при досягненні target -> `done`.

`reopen_category` повертає `done/limit/exhausted` в `active`, коли звільнився слот (використовується заміною).

### 2.4 Копіювання одного лота (`copy_and_publish_source_offer`)
Під PG advisory lock (category_id, offer_id) + `publish_pacing.exclusive_publish()`. Порядок:
1. Якщо вже є Publication для цього джерела: `published` -> повертає її (`reused`); `failed` -> ретрай (з `fit_description` і `persist_retry_snapshot` як before_save; невизначені лише звіряються, без нового create); інакше 409.
2. `ensure_allowed` (антиспам) ДО генерації тексту, щоб не палити AI-квоту.
3. Сторінка/форма категорії (кеш) -> `load_source_offer` (заголовок, описи, параметри, фото). Валідація: ціна > 0, є текст.
4. `_map_source_params`: мапінг параметрів конкурента на поля форми, `type` не переноситься; кількість з ринку або з картки (`_detail_amount`); `amount` лише якщо у формі є таке поле.
5. **Ціна**: на сторінках це ціна ПОКУПЦЯ (з комісією), у формі - ціна ПРОДАВЦЯ. `pricing.seller_price_for` через `POST /lots/calc` (nodeId, price) підбирає seller-ціну так, щоб покупець бачив ту саму ціну (фактор кешується 1 год, ROUND_HALF_UP, підгонка ±1 цент).
6. AI-переписування RU+EN одним запитом (`ai_text.rewrite_listing_bilingual`, ланцюг Groq -> Gemini -> OpenRouter -> Ollama з кулдаунами на 429) або готові `texts` (ручне «Опублікувати цей текст» із превʼю на «Ринку»).
7. Чернетка `ListingDraft(source_kind="competitor", status="ready")`; `fit_description` (ліміт FunPay 30 рядків включно з порожніми: спочатку викидає порожні, потім склеює залишок в останній рядок); `get_readiness_errors`; `build_offer_values` (звірка з реальною формою, незаповнені required-поля -> 422).
8. Фото конкурента копіюються на FunPay (`copy_offer_images`) -> ID у `fields[images]`; при помилці публікація зупиняється (нічого не збережено). Автовидача не копіюється.
9. Знімок власних лотів (`source_offer_snapshot`) -> `Publication` -> `_process_one` + `publish_offer` (той самий state machine, що й у воркері; snapshot оновлюється перед save для безпечного ретраю після таймауту).

### 2.5 Антиспам (`publish_pacing`)
- Між двома save - ВИПАДКОВА пауза [min, max] сек; детермінована від часу попереднього save (стабільна між перевірками і рестартами).
- Денний ліміт за ковзні 24 год (0 = без ліміту).
- Значення з UI («Пауза і ліміт», `PUT/DELETE /api/auto-copy/pacing`, зберігаються в `AppSettings`), інакше `.env`: `PUBLISH_MIN_DELAY_SECONDS=30`, `PUBLISH_MAX_DELAY_SECONDS=120`, `PUBLISH_DAILY_LIMIT=50`.
- Один публікуючий слот на процес (`exclusive_publish` -> 409, `try_exclusive_publish` -> False).

### 2.6 API (`/api/auto-copy`)
- `GET` - стан: enabled, pacing, категорії (criteria, copied_count, skipped_count, статус...).
- `PUT /enabled`; `PUT/DELETE /pacing`.
- `POST /categories` (category_id, target_count, filters, sort_by); `PATCH /categories/{id}` (enabled, target_count, `move` ±1, filters, sort_by, `restart` - відновити й забути skipped); `DELETE /categories/{id}`.
- `GET /categories/{id}/preview?limit=15` - що буде скопійовано далі (читає FunPay): total/matched/excluded по причинах, queued, елементи зі станом `queued|copied|skipped|own` і номером у черзі.

---

## 3. Звʼязок із «Контролем оригіналів» (`app/services/original_watch.py`)
Окрема функція на тих самих блоках: моніторить оригінали (200 = живий; 404 + маркер «Пропозицію не знайдено» = зник; 2 підтвердження, захист від масової аномалії). У режимі `replace` бере кандидата так само (критерії черги, якщо категорія в ній, інакше дефолтний фільтр ринку; до 3 спроб), публікує нову копію через `copy_and_publish_source_offer`, записує `replaced_by_offer_id` і лише потім видаляє стару. Автокопіювання для цього не потрібне.

## 4. Ключові факти FunPay
- Ціни на сторінках категорій = ціна покупця (з комісією); форма приймає ціну продавця.
- Опис ≤ 30 рядків (з порожніми); EN-опис має бути англійською і не надто коротким.
- Видалений лот -> HTTP 404 «Пропозицію не знайдено»; розлогінена сесія віддає сторінку логіну (user_id=0).
- Безпечна перевірка форми: збереження з порожньою ціною повертає всі помилки полів і нічого не створює.
