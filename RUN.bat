@echo off
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" START.py
) else (
    python START.py
)
if errorlevel 1 (
    echo.
    echo Startup failed. Install dependencies with: python -m pip install -r requirements.txt
    pause
    exit /b 1
)
