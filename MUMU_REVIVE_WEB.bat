@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"
title LEONARD - MuMu Revive Web (Port 8775)

set "PY=python"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"

echo ============================================================
echo   LEONARD MuMu Revive Web  -^>  http://127.0.0.1:8775
echo   Drag .zip / .xml / folder + Proxy Pool -^> help-xml\
echo ============================================================
echo.
"%PY%" mumu_revive_web.py --port 8775
if errorlevel 1 (
    echo.
    echo [ERR] Failed to start mumu_revive_web.py
    pause
)
