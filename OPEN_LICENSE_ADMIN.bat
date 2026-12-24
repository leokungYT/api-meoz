@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
cd /d "%~dp0"

if not exist "license_config.env" (
    echo [ERROR] license_config.env not found. Run SETUP_LICENSE_SERVER.bat first!
    pause
    exit /b 1
)

set "LICENSE_SERVER_URL="
for /f "usebackq tokens=1,* delims==" %%a in ("license_config.env") do (
    if /I "%%a"=="LICENSE_SERVER_URL" set "LICENSE_SERVER_URL=%%b"
)

if "%LICENSE_SERVER_URL%"=="" (
    echo [ERROR] LICENSE_SERVER_URL is empty in license_config.env
    pause
    exit /b 1
)

echo Opening Admin Panel: %LICENSE_SERVER_URL%/admin
start "" "%LICENSE_SERVER_URL%/admin"
