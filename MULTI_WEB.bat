@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
cd /d "%~dp0"

set "PY=python"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"

"%PY%" -c "import Crypto.Cipher.AES, msgpack, requests" >nul 2>&1
if errorlevel 1 (
    echo [MULTI_WEB] installing missing packages: pycryptodome msgpack requests ...
    "%PY%" -m pip install pycryptodome msgpack requests
)

echo ============================================================
echo   NoelAPI Multi-Process Launcher (Bypass Python GIL)
echo   Tip: 4 ports x 1,500-2,500 workers = 6,000-10,000 workers
echo ============================================================
set /p "N=How many windows/ports to open? (default 4, max 10): "
if "%N%"=="" set "N=4"
if %N% LSS 1 set "N=1"
if %N% GTR 10 set "N=10"

for /L %%i in (0,1,9) do (
    if %%i LSS %N% (
        set /a "PORT=8770+%%i"
        echo Starting port !PORT! ...
        start "NoelAPI :!PORT!" cmd /k ""%PY%" web_app.py --port !PORT!"
        timeout /t 1 /nobreak >nul
        start "" http://127.0.0.1:!PORT!/
    )
)
echo.
echo Opened %N% independent panel processes!
pause
