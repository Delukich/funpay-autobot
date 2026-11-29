@echo off
title FunPay AutoBot
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo The .venv folder was not found. Follow docs\SETUP_FROM_SCRATCH.md first.
    pause
    exit /b 1
)

rem Already running: just open the panel.
netstat -ano | findstr /R /C:":8000 .*LISTENING" >nul
if not errorlevel 1 (
    start "" http://127.0.0.1:8000
    exit /b 0
)

echo Updating the database...
".venv\Scripts\python.exe" -m alembic upgrade head
if errorlevel 1 (
    echo.
    echo Could not update the database. Check that PostgreSQL is running and that .env is correct.
    pause
    exit /b 1
)

rem Open the panel a few seconds after the server starts.
start "" /b cmd /c "ping -n 5 127.0.0.1 >nul & start http://127.0.0.1:8000"

echo.
echo FunPay AutoBot is running: http://127.0.0.1:8000
echo Close this window or press Ctrl+C to stop it.
echo.
".venv\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-proxy-headers
echo.
echo The server has stopped.
pause
