# FunPay AutoBot: setup from scratch (Windows)

A step-by-step guide for a Windows computer with no project dependencies installed.
Run every command in **PowerShell** (Start → type "PowerShell" → Enter).

---

## 0. What you need

- A Windows 10 or 11 computer with internet access.
- A **FunPay** account to sell from. The seller rules must already be accepted on it (FunPay asks for this on the page where you create a lot).
- **Telegram** on your phone to control the bot (optional, but handy).

---

## 1. Install the programs

### Python 3.13
Python 3.13 is the version used by CI. The repository does not declare a formal minimum Python version.
1. Download the **3.13** installer from https://www.python.org/downloads/windows/ (Windows installer, 64-bit).
2. On the first screen **tick "Add python.exe to PATH"**, then click "Install Now".
3. Check it in a **new** PowerShell window:
   ```powershell
   python --version
   ```
   It should print `Python 3.13.x`.

### Git
1. Download it from https://git-scm.com/download/win and install with the default options.
2. Check it: `git --version`.

### PostgreSQL (the database)
1. Download the Windows installer from https://www.postgresql.org/download/windows/ ("Download the installer").
2. During the installation:
   - keep the port **5432**;
   - choose a password for the `postgres` user and **write it down**, you need it below;
   - you can skip Stack Builder at the end.

---

## 2. Create the database

1. Start → open **"SQL Shell (psql)"**.
2. Press Enter for every question (Server, Database, Port, Username); at "Password" type the `postgres` password from step 1.
3. Run two commands (use your own password instead of `choose_a_password` and remember it):
   ```sql
   CREATE USER funpay_app WITH PASSWORD 'choose_a_password';
   CREATE DATABASE funpay_autobot OWNER funpay_app;
   ```
   Each must answer `CREATE ROLE` / `CREATE DATABASE`.
4. Close the window (`\q`).

---

## 3. Download the project

```powershell
cd $HOME
git clone https://github.com/Delukich/funpay-autobot.git
cd funpay-autobot
```

---

## 4. Install the dependencies

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

From here on every command runs through `.venv\Scripts\python.exe`, so you never need to "activate" the environment.

---

## 5. Get the keys

### FunPay key (`golden_key`)
1. Sign in at https://funpay.com in your browser (Chrome or Edge).
2. Press **F12** → **Application** tab → **Cookies** on the left → `https://funpay.com`.
3. Find the `golden_key` row and copy its **Value**.

> ⚠️ This key gives full access to your FunPay account. Never send it to anyone or publish it.
> If you sign out on the website the key stops working; get a new one the same way.

### AI provider (optional)
Choose a remote provider and follow its current account and key setup instructions. Provider terms, availability, and pricing may change.

- Groq: https://console.groq.com/keys
- Gemini: https://aistudio.google.com/apikey
- OpenRouter: https://openrouter.ai/keys
- Ollama: install and run Ollama locally, then make the selected model available on this computer.

At least one configured provider is needed for AI rewriting. Add only providers you intend to use to `AI_PROVIDERS`; include Ollama only when its local service is running.

### Telegram bot (optional)
1. In Telegram open **@BotFather** → `/newbot` → choose a name and a username. Copy the **token**.
   Run only one polling instance for a bot token at a time. Multiple authorized Telegram user IDs can use the same bot instance.
2. Find your ID: message **@userinfobot**; it answers with a number (`Id: 123456789`).
3. Open your new bot and press **Start** (otherwise it cannot write to you).

---

## 6. Fill in the settings (`.env`)

```powershell
copy .env.example .env
notepad .env
```

In Notepad fill in the following (leave the rest as it is):

```ini
DB_HOST=localhost
DB_PORT=5432
DB_NAME=funpay_autobot
DB_USER=funpay_app
DB_PASSWORD=the_password_from_step_2

FUNPAY_GOLDEN_KEY=your_golden_key_value

GROQ_API_KEY=your_groq_key
# Include only providers you intend to use; include Ollama only if it is running locally.
AI_PROVIDERS=groq,gemini,openrouter

# Telegram (if you created a bot):
TELEGRAM_BOT_TOKEN=token_from_BotFather
TELEGRAM_ALLOWED_USER_IDS=your_ID

# Optional destination for outbound notifications:
TELEGRAM_CHAT_ID=your_ID
```

Save the file (Ctrl+S) and close it.
Replace every placeholder you use. Keep `.env` private; it contains account credentials.

---

## 7. Create the tables

```powershell
.venv\Scripts\python.exe -m alembic upgrade head
```

There must be no errors at the end (the last lines read `Running upgrade ...`).

---

## 8. Start

The easiest way: double-click **`Start FunPayAutoBot.bat`** in the project folder. It

- applies the database updates, starts the server and opens the panel in your browser;
- opens a terminal window, which **is** the program: while it is open the app runs. Close the window (or press **Ctrl+C**) to stop it;
- if port 8000 is occupied, opens the panel URL; confirm that the page belongs to this application.

To start it from a desktop icon, right-click the file → **Send to → Desktop (create shortcut)**. To start it with Windows, put the shortcut into the folder that `Win + R` → `shell:startup` opens.

Or start it by hand:

```powershell
.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-proxy-headers
```

- Open **http://127.0.0.1:8000** in the browser: this is the control panel.
- The Telegram bot starts **together with the server** when a bot token and allowed user IDs are configured. Send the bot `/start`.
- Do not close the PowerShell window while you need the app. Stop it with **Ctrl+C**.

The panel and the bot speak English or Ukrainian: use the switch at the bottom of the menu (or `/language` in the bot).

---

## 9. First setup in the panel

1. **Settings** → "Check connection" (it must show your FunPay account) → "Sync catalog" (downloads the FunPay games and categories; a minute or two).
2. **Auto-copy** → "Pause between lots and daily limit": review the configured pacing values and set values appropriate for your account and use.
3. Optional: "Copy price (multiplier)": `1` means the competitor's price, `1.2` means 20% more.
4. **Common criteria** (on the same page): which competitor lots to copy (seller rating, reviews, price, online only…) and in what order. They apply to **every** category without its own criteria, so you set them once.
5. **Add a category**: choose a FunPay category and the number of copies. It follows the common criteria by default; pick "Own criteria" to set separate ones for that category only.
6. Press **"What will be copied"** to check which lots the bot would take.
7. When you are happy, press **"Turn on auto-copy"**. The bot publishes one lot at a time with pauses. While it is off, categories are labelled "Ready · auto-copy is off" and nothing is published.

The same is available in Telegram: the **"⚙️ Auto-copy"** button (categories, common and own criteria, copy price, pause and limit, turning it on).

---

## 10. Daily use

- **Start:** double-click `Start FunPayAutoBot.bat`, or in a console
  ```powershell
  cd $HOME\funpay-autobot
  .venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-proxy-headers
  ```
- **Auto-copy works only while the server is running.** If you turn the computer off or close the window, copying stops and continues after the next start.
- **Updating the app** (when the author fixed something):
  ```powershell
  cd $HOME\funpay-autobot
  git pull
  .venv\Scripts\python.exe -m pip install -r requirements.txt
  .venv\Scripts\python.exe -m alembic upgrade head
  ```
  Then start the server again. (`Start FunPayAutoBot.bat` applies the database update by itself.)

---

## 11. Troubleshooting

| Problem | What to do |
| --- | --- |
| `python` not found | Reinstall Python with "Add python.exe to PATH" ticked and open a **new** PowerShell window. |
| `password authentication failed` | The password in `DB_PASSWORD` differs from the one you set in step 2. |
| `connection refused` / database unavailable | The PostgreSQL service is not running: Start → "Services" → `postgresql-x64-…` → Start. |
| `address already in use` / port 8000 is taken | Check whether this application is already running. The panel currently expects port 8000; changing only Uvicorn's port is not supported by its Host validation. Stop the conflicting listener before starting the application. |
| A red banner about the FunPay session in the panel | The `golden_key` is out of date: take a new one (step 5), put it in `.env`, restart the server. |
| Telegram reports `Conflict: terminated by other getUpdates request` | More than one process is polling with the same bot token. Keep one instance running for that token. |
| The bot answers "Access denied" | Your ID is not in `TELEGRAM_ALLOWED_USER_IDS`. |
| `DLL load failed ... Application Control policy` | Run `$env:DISABLE_SQLALCHEMY_CEXT = "1"`, then `.venv\Scripts\python.exe -m pip install --force-reinstall --no-deps --no-binary sqlalchemy SQLAlchemy==2.1.4`. |
| AI does not generate text | Check the selected providers, their credentials and model configuration, and whether local Ollama is running if selected. Provider availability and quotas are controlled by each provider. |

A detailed description of every setting and feature is in the [README](../README.md).
