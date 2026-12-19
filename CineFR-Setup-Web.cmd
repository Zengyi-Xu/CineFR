@echo off
cd /d "%~dp0"
chcp 65001 >/dev/null
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup_web.ps1" %*
if errorlevel 1 (
    echo.
    echo Setup failed. Read the messages above and run smoke_web.py --fix after fixing.
)
pause
