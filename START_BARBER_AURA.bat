@echo off
cd /d %~dp0

if exist "%~dp0desktop_shortcut.vbs" (
    echo [Desktop app] Creating Windows shortcut...
    cscript //nologo "%~dp0desktop_shortcut.vbs"
)

for /f "tokens=*" %%i in ('powershell -NoProfile -Command "(Get-NetTCPConnection -LocalPort 8000 -ErrorAction SilentlyContinue | Measure-Object).Count" 2^>nul') do set PORT_COUNT=%%i
if defined PORT_COUNT if not "%PORT_COUNT%"=="0" (
    echo Barber Aura already running on http://127.0.0.1:8000
    start "" http://127.0.0.1:8000/
    exit /b 0
)

start "BARBER AURA SERVER" cmd /k "call .venv\Scripts\activate && py manage.py migrate && py manage.py runserver 0.0.0.0:8000"
start "BARBER AURA TELEGRAM BOT" cmd /k "call .venv\Scripts\activate && py bot.py"
