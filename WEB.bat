@echo off
cd /d "%~dp0"
set "PY=python"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
"%PY%" -c "import Crypto.Cipher.AES, msgpack, requests" >nul 2>&1
if errorlevel 1 (
    echo [WEB] installing missing packages: pycryptodome msgpack requests ...
    "%PY%" -m pip install pycryptodome msgpack requests
)
start "" http://127.0.0.1:8770/
"%PY%" web_app.py %*
