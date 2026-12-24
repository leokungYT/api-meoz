@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
cd /d "%~dp0"

set "PY=python"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"

echo ============================================================
echo   LeonardAPI Nuitka Native C .EXE Builder
echo   Mode: Offline Ed25519 Signed Key + HWID Lock + Anti-Clock
echo ============================================================
echo.

echo [1/4] Checking Nuitka + core dependencies...
"%PY%" -m pip install --upgrade nuitka ordered-set zstandard cryptography pycryptodome msgpack requests certifi
if errorlevel 1 (
    echo [ERROR] pip install failed.
    pause
    exit /b 1
)

echo.
echo [2/4] Baking ONLY Public Key into license_config.py (Private Key stays secret)...
copy /Y "license_config.py" "license_config.py.bak" >nul
"%PY%" make_key.py --bake-config
if errorlevel 1 (
    move /Y "license_config.py.bak" "license_config.py" >nul
    echo [ERROR] Failed to bake license_config.py!
    pause
    exit /b 1
)

echo.
echo [3/4] Compiling dist_exe\LeonardAPI.exe with Nuitka (first run downloads MinGW64 C compiler ~3-8 min)...
if not exist "dist_exe" mkdir "dist_exe"

"%PY%" -m nuitka ^
    --standalone ^
    --onefile ^
    --lto=no ^
    --jobs=%NUMBER_OF_PROCESSORS% ^
    --assume-yes-for-downloads ^
    --enable-plugin=tk-inter ^
    --include-package=lgrgs_api ^
    --include-package=cryptography ^
    --include-data-dir=web=web ^
    --nofollow-import-to=cv2,numpy,PIL,tesserocr,easyocr,torch,scipy,matplotlib ^
    --output-dir=dist_exe ^
    --output-filename=LeonardAPI.exe ^
    --remove-output ^
    web_app.py

set "BUILD_RC=!ERRORLEVEL!"

echo.
echo [4/4] Restoring clean license_config.py...
move /Y "license_config.py.bak" "license_config.py" >nul

if !BUILD_RC! NEQ 0 (
    echo [ERROR] Nuitka build failed with exit code !BUILD_RC!.
    pause
    exit /b !BUILD_RC!
)

echo.
echo ============================================================
echo   BUILD SUCCESS!
echo   EXE File  : dist_exe\LeonardAPI.exe
echo   Key Gen   : Double-click MAKE_KEY.bat to issue LEONARD-... keys
echo.
echo   [IMPORTANT] NEVER delete or share private_keygen\ folder!
echo   Send ONLY dist_exe\LeonardAPI.exe to customers.
echo ============================================================
echo.
pause
