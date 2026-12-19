@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" call setup.cmd
if errorlevel 1 goto failed
".venv\Scripts\python.exe" -m pip install --only-binary=:all: --find-links=.wheels -r requirements-cuda.txt
if errorlevel 1 goto failed
".venv\Scripts\python.exe" -c "from download import install,CUDA_REPOS; [install(k,*v) for k,v in CUDA_REPOS.items()]"
if errorlevel 1 goto failed
".venv\Scripts\python.exe" -X utf8 bench_asr.py turbo
if errorlevel 1 goto failed
echo CUDA is ready.
pause
exit /b 0
:failed
echo CUDA check failed. Run CineFR.cmd in Intel mode if the card is unavailable.
pause
exit /b 1
