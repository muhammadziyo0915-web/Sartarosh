@echo off
cd /d %~dp0
start "BARBER AURA SERVER" cmd /k "call .venv\Scripts\activate && py manage.py migrate && py manage.py runserver"
start "BARBER AURA TELEGRAM BOT" cmd /k "call .venv\Scripts\activate && py bot.py"
