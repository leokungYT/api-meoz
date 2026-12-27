@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"
title LEONARD - MuMu ADB Auto-Reviver (mumu-revive-in -^> help-xml)

if not exist "help-xml" mkdir "help-xml" >nul 2>&1
if not exist "mumu-revive-in" mkdir "mumu-revive-in" >nul 2>&1

set "PY=python"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"

echo ==================================================================
echo   LEONARD MuMu + ADB AUTO REVIVER
echo   Queue Folder : %~dp0mumu-revive-in\
echo   Output Folder: %~dp0help-xml\  (original filenames)
echo ==================================================================
echo.

if not "%~1"=="" (
    echo [Drop/Arg mode] Copying files to mumu-revive-in\ and watching MuMu...
    "%PY%" revive_mumu_adb.py %*
    pause
    exit /b 0
)

echo Mode:
echo   [1] Auto Watch (push .xml -^> launch MuMu -^> wait mainstate -^> pull to help-xml\)
echo   [2] Wait Manual Login if 401/authfail (pause on MuMu so you login manually, then auto pull)
echo.
set "MODE=1"
set /p "MODE=Choose [1 or 2] (default 1): "

set "PX_FLAG="
set "USE_PX=Y"
set /p "USE_PX=Use Proxy Pool/Bridge on network errors? [Y/n] (default Y): "
if /i "%USE_PX%"=="n" set "PX_FLAG=--no-proxy"

echo.
echo Put .xml files into: %~dp0mumu-revive-in\
echo (Leave this window open; it picks up new files automatically. Ctrl+C to stop.)
echo.

if "%MODE%"=="2" (
    "%PY%" revive_mumu_adb.py --wait-manual %PX_FLAG%
) else (
    "%PY%" revive_mumu_adb.py %PX_FLAG%
)
pause
