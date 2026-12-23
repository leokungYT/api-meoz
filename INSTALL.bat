@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

echo === NoelAPI dependency installer ===
echo.

rem --- pick python: .venv if present, else system python ---
set "PY=python"
if exist ".venv\Scripts\python.exe" (
    set "PY=.venv\Scripts\python.exe"
    echo [venv] using .venv\Scripts\python.exe
) else (
    where python >nul 2>&1
    if errorlevel 1 (
        echo [error] python not found on PATH. Install Python 3.10+ from python.org
        echo         and re-run this script. Tick "tcl/tk and IDLE" in the installer
        echo         so the GUI panel works.
        pause
        exit /b 1
    )
    echo [sys] no .venv found. Creating one in .venv ...
    python -m venv .venv
    if errorlevel 1 (
        echo [error] failed to create .venv. Falling back to system python.
    ) else (
        set "PY=.venv\Scripts\python.exe"
        echo [venv] created .venv\Scripts\python.exe
    )
)

echo.
echo [pip] upgrading pip / setuptools / wheel ...
"%PY%" -m pip install --upgrade pip setuptools wheel
if errorlevel 1 goto :fail

echo.
echo [pip] installing web panel core deps (pycryptodome, msgpack, requests) ...
"%PY%" -m pip install pycryptodome msgpack requests
if errorlevel 1 goto :fail

echo.
echo [pip] installing requirements-dev.txt (includes requirements.txt) ...
"%PY%" -m pip install -r requirements-dev.txt
if errorlevel 1 (
    echo [warn] some optional packages in requirements-dev.txt failed, but web panel core deps are installed.
)

echo.
echo [check] verifying imports ...
"%PY%" -c "import colorama, cryptography, fastapi, numpy, cv2, PIL, Crypto.Cipher.AES, ppadb, pyperclip, pystray, rapidfuzz, requests, tesserocr, uvicorn, pyflakes; print('core deps OK')"
if errorlevel 1 (
    echo [warn] one of the core imports failed. Scroll up for the traceback.
)

"%PY%" -c "import tkinter, ttkbootstrap; print('gui deps OK')" 2>nul
if errorlevel 1 (
    echo.
    echo [warn] tkinter / ttkbootstrap missing. The CLI bot and web panel still
    echo        run fine. For the GUI, reinstall Python from python.org and
    echo        tick "tcl/tk and IDLE" in the installer, then re-run this script.
)

echo.
echo === done ===
pause
exit /b 0

:fail
echo.
echo [error] pip install failed. Scroll up for the traceback.
pause
exit /b 1
