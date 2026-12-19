@echo off
cd /d "%~dp0"
title CineFR Web
chcp 65001 >nul
set PYTHONUTF8=1
if not exist ".venv\Scripts\python.exe" (
    echo Run setup.cmd and setup_cuda.cmd first.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -u web_bridge.py
if errorlevel 1 pause
