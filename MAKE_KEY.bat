@echo off
chcp 65001 >nul
cd /d "%~dp0"

set "PY=python"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"

:again
cls
"%PY%" make_key.py
echo.
set "ANS="
set /p "ANS=Create another key? (y/n): "
if /I "%ANS%"=="y" goto :again
pause