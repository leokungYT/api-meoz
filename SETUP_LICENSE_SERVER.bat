@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
cd /d "%~dp0"

echo ============================================================
echo   LEONARD License Server - One-Click Cloudflare Setup
echo ============================================================
echo.

where npx >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Node.js / npx not found on this PC!
    echo         Download and install Node.js LTS from: https://nodejs.org/
    echo         Then close and re-run this file.
    echo.
    start "" https://nodejs.org/
    pause
    exit /b 1
)

cd /d "%~dp0license_server"

echo [1/5] Logging into Cloudflare (browser will open - click Allow)...
call npx --yes wrangler login
if errorlevel 1 (
    echo [ERROR] Cloudflare login failed or cancelled.
    pause
    exit /b 1
)

echo.
echo [2/5] Checking / creating KEYS_KV namespace...
findstr /C:"REPLACE_WITH_YOUR_KV_NAMESPACE_ID" wrangler.toml >nul 2>&1
if !ERRORLEVEL! EQU 0 (
    powershell -NoProfile -ExecutionPolicy Bypass -Command ^
      "$out = (npx --yes wrangler kv namespace create KEYS_KV 2>&1 | Out-String); " ^
      "Write-Host $out; " ^
      "if ($out -match 'id\s*=\s*\"([a-f0-9]+)\"' -or $out -match '\"id\"\s*:\s*\"([a-f0-9]+)\"') { " ^
      "  $id = $Matches[1]; " ^
      "  $txt = Get-Content 'wrangler.toml' -Raw; " ^
      "  $txt = $txt -replace 'REPLACE_WITH_YOUR_KV_NAMESPACE_ID', $id; " ^
      "  Set-Content 'wrangler.toml' -Value $txt -Encoding UTF8; " ^
      "  Write-Host ('[OK] Updated wrangler.toml with KV id: ' + $id) -ForegroundColor Green; " ^
      "} else { " ^
      "  Write-Host '[WARN] Could not auto-detect KV id (maybe already exists). Checking list...' -ForegroundColor Yellow; " ^
      "  $lst = (npx --yes wrangler kv namespace list 2>&1 | Out-String); " ^
      "  if ($lst -match '\"id\"\s*:\s*\"([a-f0-9]+)\"[^}]*KEYS_KV' -or $lst -match 'KEYS_KV[^}]*\"id\"\s*:\s*\"([a-f0-9]+)\"') { " ^
      "    $id = $Matches[1]; " ^
      "    $txt = Get-Content 'wrangler.toml' -Raw; " ^
      "    $txt = $txt -replace 'REPLACE_WITH_YOUR_KV_NAMESPACE_ID', $id; " ^
      "    Set-Content 'wrangler.toml' -Value $txt -Encoding UTF8; " ^
      "    Write-Host ('[OK] Reused existing KEYS_KV id: ' + $id) -ForegroundColor Green; " ^
      "  } else { Write-Host '[ERROR] Please check wrangler.toml KV id manually.' -ForegroundColor Red; exit 1 } " ^
      "}"
    if errorlevel 1 (
        pause
        exit /b 1
    )
) else (
    echo   [OK] wrangler.toml already has a KV namespace ID.
)

echo.
echo [3/5] Deploying Worker first so secrets can attach...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$out = (npx --yes wrangler deploy 2>&1 | Out-String); " ^
  "Write-Host $out; " ^
  "if ($out -match '(https://[a-zA-Z0-9._-]+\.workers\.dev)') { " ^
  "  Set-Content '..\_worker_url.tmp' -Value $Matches[1] -NoNewline -Encoding ASCII; " ^
  "} else { exit 1 }"
if errorlevel 1 (
    echo [ERROR] wrangler deploy failed. Scroll up for details.
    pause
    exit /b 1
)

set /p "WORKER_URL="<"..\_worker_url.tmp"
del "..\_worker_url.tmp" >nul 2>&1
echo   [OK] Worker live at: !WORKER_URL!

echo.
echo [4/5] Setting ADMIN_SECRET and SIGNING_SECRET...
set "ADM_SEC="
set /p "ADM_SEC=Enter ADMIN_SECRET (password for /admin web panel): "
if "!ADM_SEC!"=="" (
    echo [ERROR] ADMIN_SECRET cannot be empty!
    pause
    exit /b 1
)

set "SIG_SEC="
set /p "SIG_SEC=Enter SIGNING_SECRET (press Enter to auto-generate strong secret): "
if "!SIG_SEC!"=="" (
    for /f "usebackq delims=" %%s in (`powershell -NoProfile -Command "[guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N')"`) do set "SIG_SEC=%%s"
    echo   [OK] Auto-generated SIGNING_SECRET: !SIG_SEC!
)

powershell -NoProfile -Command "$env:ADM_SEC | npx --yes wrangler secret put ADMIN_SECRET"
powershell -NoProfile -Command "$env:SIG_SEC | npx --yes wrangler secret put SIGNING_SECRET"

echo.
echo [5/5] Saving license_config.env for BUILD_EXE.bat...
(
    echo LICENSE_SERVER_URL=!WORKER_URL!
    echo SIGNING_SECRET=!SIG_SEC!
    echo HEARTBEAT_SEC=300
) > "..\license_config.env"

echo.
echo ============================================================
echo   ALL DONE! License Server is LIVE!
echo.
echo   Admin Web Panel : !WORKER_URL!/admin
echo   Admin Password  : !ADM_SEC!
echo   Saved config    : license_config.env (ready for BUILD_EXE.bat)
echo.
echo   Next step: Double-click BUILD_EXE.bat to build LeonardAPI.exe!
echo ============================================================
echo.
start "" "!WORKER_URL!/admin"
pause
