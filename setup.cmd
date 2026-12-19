@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" py -3.13 -m venv .venv
if errorlevel 1 goto failed
if exist ".wheels\numpy-*.whl" (
    ".venv\Scripts\python.exe" -m pip install --no-index --find-links=.wheels -r requirements.txt
) else (
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
)
if errorlevel 1 goto failed
".venv\Scripts\python.exe" download.py
if errorlevel 1 goto failed
echo Ready. Run CineFR.cmd to start.
pause
exit /b 0
:failed
echo Setup failed. Check Python 3.13 and your Internet connection, then try again.
pause
exit /b 1
