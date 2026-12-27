@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"
title LEONARD - Revive XML (help-xml) + Auto Proxy

if not exist "help-xml" mkdir "help-xml" >nul 2>&1
if not exist "help-xml-in" mkdir "help-xml-in" >nul 2>&1

set "PY=python"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"

echo ============================================================
echo   LEONARD XML REVIVER  -^>  help-xml\ (original filenames)
echo   Auto Proxy Pool + Auto-Swap on 403/429/Network Error
echo ============================================================
echo.

if not "%~1"=="" (
    echo [Drag/Arg mode] %*
    "%PY%" revive_xml.py %*
    goto :done
)

echo Tip: Drop .xml / .zip / Folder directly onto REVIVE_XML.bat
echo      Or put files into: %~dp0help-xml-in\
echo.
set "TARGET_PATH="
set /p "TARGET_PATH=Path (.xml/.zip/folder) or Enter = scan help-xml-in\: "
if "%TARGET_PATH%"=="" set "TARGET_PATH=%~dp0help-xml-in"

set "WORKERS=10"
set /p "WORKERS=Workers (default 10): "
if "%WORKERS%"=="" set "WORKERS=10"

set "EXTRA_PX="
set /p "EXTRA_PX=Extra Proxy (host:port or user:pass@host:port, Enter=use pool): "

echo.
if "%EXTRA_PX%"=="" (
    "%PY%" revive_xml.py "%TARGET_PATH%" --workers %WORKERS%
) else (
    "%PY%" revive_xml.py "%TARGET_PATH%" --workers %WORKERS% --proxy "%EXTRA_PX%"
)

:done
echo.
pause
