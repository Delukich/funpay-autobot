@echo off
chcp 1251 >nul
title FunPay AutoBot
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Не знайдено .venv. Спочатку виконай установку з docs\uk\SETUP_FROM_SCRATCH.md.
    pause
    exit /b 1
)

rem Already running: just open the panel.
netstat -ano | findstr /R /C:":8000 .*LISTENING" >nul
if not errorlevel 1 (
    start "" http://localhost:8000
    exit /b 0
)

echo Оновлення бази даних...
".venv\Scripts\python.exe" -m alembic upgrade head
if errorlevel 1 (
    echo.
    echo Не вдалося оновити базу. Перевір, що PostgreSQL запущено і дані в .env правильні.
    pause
    exit /b 1
)

rem Open the panel a few seconds after the server starts.
start "" /b cmd /c "ping -n 5 127.0.0.1 >nul & start http://localhost:8000"

echo.
echo FunPay AutoBot працює: http://localhost:8000
echo Щоб зупинити, закрий це вікно або натисни Ctrl+C.
echo.
".venv\Scripts\python.exe" -m uvicorn app.main:app --port 8000
echo.
echo Сервер зупинено.
pause
