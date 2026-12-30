@echo off
chcp 65001 >nul
title LEO API - Setup Proxy (Nettify / Webshare)
cd /d "%~dp0"

set "PY=python"
if exist "%~dp0.venv\Scripts\python.exe" set "PY=%~dp0.venv\Scripts\python.exe"

"%PY%" "%~dp0setup_proxy.py"
echo.
pause
