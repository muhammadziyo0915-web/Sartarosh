@echo off
cd /d %~dp0

if exist "%~dp0desktop_shortcut.vbs" (
    cscript //nologo "%~dp0desktop_shortcut.vbs"
)

if exist "%~dp0.venv\Scripts\pythonw.exe" (
    start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0launch_barber_aura.py"
) else (
    start "" pyw "%~dp0launch_barber_aura.py"
)
exit /b 0
