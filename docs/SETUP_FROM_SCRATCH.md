# FunPay AutoBot: встановлення з нуля (Windows)

Інструкція для тих, у кого на комп'ютері ще нічого не встановлено. Займе приблизно 30–40 хвилин.
Усі команди виконуються в **PowerShell** (Пуск → введи «PowerShell» → Enter).

---

## 0. Що знадобиться

- Комп'ютер з Windows 10 або 11 та інтернетом.
- Акаунт **GitHub** і запрошення до репозиторію `Delukich/funpay-autobot` (попроси власника додати тебе; прийми запрошення в пошті або на github.com).
- Акаунт **FunPay**, на якому ти продаватимеш. У ньому мають бути прийняті правила продавця (FunPay просить погодитися з ними на сторінці створення лота).
- **Telegram** на телефоні — для керування ботом (необов'язково, але зручно).

---

## 1. Встановити програми

### Python 3.13
1. Завантаж інсталятор Python **3.13** з https://www.python.org/downloads/windows/ (Windows installer 64-bit).
2. На першому екрані інсталятора **обов'язково постав галочку «Add python.exe to PATH»**, потім «Install Now».
3. Перевір у **новому** вікні PowerShell:
   ```powershell
   python --version
   ```
   Має бути `Python 3.13.x`.

### Git
1. Завантаж з https://git-scm.com/download/win і встанови з усіма налаштуваннями за замовчуванням.
2. Перевір: `git --version`.

### PostgreSQL (база даних)
1. Завантаж інсталятор PostgreSQL для Windows з https://www.postgresql.org/download/windows/ (кнопка «Download the installer»).
2. Під час встановлення:
   - залиш порт **5432**;
   - придумай пароль для користувача `postgres` і **запиши його** — він знадобиться далі;
   - Stack Builder в кінці можна не запускати.

---

## 2. Створити базу даних

1. Пуск → знайди **«SQL Shell (psql)»** і відкрий.
2. На всі питання (Server, Database, Port, Username) просто тисни Enter, на «Password» введи пароль `postgres` з кроку 1.
3. Виконай дві команди (свій пароль замість `придумай_пароль`; запам'ятай його):
   ```sql
   CREATE USER funpay_app WITH PASSWORD 'придумай_пароль';
   CREATE DATABASE funpay_autobot OWNER funpay_app;
   ```
   Після кожної має з'явитися `CREATE ROLE` / `CREATE DATABASE`.
4. Закрий вікно (`\q`).

---

## 3. Завантажити проєкт

```powershell
cd $HOME
git clone https://github.com/Delukich/funpay-autobot.git
cd funpay-autobot
```

Якщо Git попросить увійти — увійди в GitHub у вікні браузера, що відкриється.

---

## 4. Встановити залежності

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Далі всі команди запускаються через `.venv\Scripts\python.exe` — так не потрібно «активувати» середовище.

---

## 5. Отримати ключі

### Ключ FunPay (`golden_key`)
1. Увійди на https://funpay.com у браузері (Chrome/Edge).
2. Натисни **F12** → вкладка **Application** → зліва **Cookies** → `https://funpay.com`.
3. Знайди рядок `golden_key` і скопіюй його **Value**.

> ⚠️ Цей ключ — повний доступ до акаунта FunPay. Нікому його не надсилай і не публікуй.
> Якщо вийти з акаунта на сайті, ключ перестане діяти — тоді отримай новий так само.

### Ключ AI (Groq, безкоштовно)
1. Зареєструйся на https://console.groq.com (картка не потрібна).
2. https://console.groq.com/keys → **Create API Key** → скопіюй ключ.

За бажанням (запасні варіанти): ключ Gemini — https://aistudio.google.com/apikey.

### Telegram-бот (необов'язково)
1. У Telegram відкрий **@BotFather** → `/newbot` → придумай назву та ім'я бота. Скопіюй **токен**.
2. Дізнайся свій ID: напиши **@userinfobot** — він відповість числом (`Id: 123456789`).
3. Відкрий свого нового бота й натисни **Start** (інакше він не зможе тобі писати).

---

## 6. Заповнити налаштування (`.env`)

```powershell
copy .env.example .env
notepad .env
```

У Блокноті заповни (решту можна не чіпати):

```ini
DB_HOST=localhost
DB_PORT=5432
DB_NAME=funpay_autobot
DB_USER=funpay_app
DB_PASSWORD=пароль_з_кроку_2

FUNPAY_GOLDEN_KEY=значення_golden_key

GROQ_API_KEY=ключ_groq
# якщо Ollama не встановлено, прибери її зі списку:
AI_PROVIDERS=groq,gemini,openrouter

# Telegram (якщо створив бота):
TELEGRAM_BOT_TOKEN=токен_від_BotFather
TELEGRAM_CHAT_ID=твій_ID
TELEGRAM_ALLOWED_USER_IDS=твій_ID
```

Збережи файл (Ctrl+S) і закрий.

---

## 7. Створити таблиці в базі

```powershell
.venv\Scripts\python.exe -m alembic upgrade head
```

Наприкінці не має бути помилок (останні рядки — `Running upgrade ...`).

---

## 8. Запуск

```powershell
.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000
```

- Відкрий у браузері **http://localhost:8000** — це панель керування.
- Telegram-бот запускається **разом із сервером** (якщо заповнені токен і ID). Напиши боту `/start`.
- **Не закривай вікно PowerShell**, поки програма потрібна. Зупинити — **Ctrl+C**.

---

## 9. Перше налаштування в панелі

1. **Налаштування** → «Перевірити з'єднання» (має показати твій акаунт FunPay) → «Синхронізувати каталог» (завантажить ігри й категорії FunPay; хвилина-дві).
2. **Автокопіювання** → «Пауза між лотами і денний ліміт»: для початку залиш паузу 30–120 с і ліміт 50 на добу.
3. За бажанням — «Ціна копій (множник)»: `1` — як у конкурента, `1.2` — на 20% дорожче.
4. **Загальні критерії** (блок на тій самій сторінці): які лоти конкурентів копіювати (рейтинг продавця, відгуки, ціна, лише онлайн тощо) і в якому порядку. Вони діють для **всіх** категорій, у яких немає власних критеріїв, тож налаштувати їх досить один раз.
5. **Додати категорію**: обери категорію FunPay і кількість копій. Типово вона бере загальні критерії; щоб задати окремі лише для неї, обери «Власні критерії».
6. Натисни **«Що буде скопійовано»** — перевір, які лоти бот візьме.
7. Коли все влаштовує — **«Увімкнути автокопіювання»**. Бот публікуватиме по одному лоту з паузами. Поки воно вимкнене, категорії мають підпис «Готова · автокопіювання вимкнене»: нічого не публікується.

Те саме доступно в Telegram: кнопка **«⚙️ Автокопіювання»** (категорії, загальні й власні критерії, ціна копій, пауза і ліміт, ввімкнення).

---

## 10. Щоденне використання

- **Запуск:** відкрий PowerShell і виконай
  ```powershell
  cd $HOME\funpay-autobot
  .venv\Scripts\python.exe -m uvicorn app.main:app --port 8000
  ```
- **Автокопіювання працює лише поки запущений сервер.** Вимкнеш комп'ютер або закриєш вікно — копіювання зупиниться і продовжиться після наступного запуску.
- **Оновлення програми** (коли автор щось виправив):
  ```powershell
  cd $HOME\funpay-autobot
  git pull
  .venv\Scripts\python.exe -m pip install -r requirements.txt
  .venv\Scripts\python.exe -m alembic upgrade head
  ```
  Потім запусти сервер знову.

---

## 11. Якщо щось не так

| Проблема | Що робити |
| --- | --- |
| `python` не знайдено | Перевстанови Python з галочкою «Add python.exe to PATH» і відкрий **нове** вікно PowerShell. |
| `password authentication failed` | Пароль у `DB_PASSWORD` не збігається з тим, що ти задав у кроці 2. |
| `connection refused` / база недоступна | Служба PostgreSQL не запущена: Пуск → «Служби» → `postgresql-x64-…` → Запустити. |
| `address already in use` / порт 8000 зайнятий | Сервер уже запущений в іншому вікні. Закрий його або запусти з `--port 8001`. |
| У панелі червоний банер про сесію FunPay | `golden_key` застарів: візьми новий (крок 5), встав у `.env`, перезапусти сервер. |
| Telegram пише `Conflict: terminated by other getUpdates request` | Бот запущений двічі (наприклад, у двох вікнах або на двох комп'ютерах з одним токеном). Залиш лише один запуск. |
| Бот відповідає «Доступ заборонено» | Твого ID немає в `TELEGRAM_ALLOWED_USER_IDS`. |
| `DLL load failed ... Application Control policy` | Виконай: `$env:DISABLE_SQLALCHEMY_CEXT = "1"`, потім `.venv\Scripts\python.exe -m pip install --force-reinstall --no-deps --no-binary sqlalchemy SQLAlchemy==2.1.4`. |
| AI не генерує текст | Перевір `GROQ_API_KEY`; безкоштовний ліміт міг закінчитися — додай ключ Gemini як запасний. |

Детальний опис усіх налаштувань і функцій — у `README.md`.
