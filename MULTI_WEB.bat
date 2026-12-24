@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
cd /d "%~dp0"

set "PY=python"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"

"%PY%" -c "import Crypto.Cipher.AES, msgpack, requests" >nul 2>&1
if errorlevel 1 (
    echo [MULTI_WEB] installing missing packages: pycryptodome msgpack requests ...
    "%PY%" -m pip install pycryptodome msgpack requests
)

echo ============================================================
echo   NoelAPI Multi-Process Launcher + Auto-Tiled Chrome Grid
echo   Tip: 4-10 ports x 1,000 workers (shared settings from 8770)
echo ============================================================
set /p "N=How many windows/ports to open? (default 4, max 10): "
if "%N%"=="" set "N=4"
if %N% LSS 1 set "N=1"
if %N% GTR 10 set "N=10"

echo.
echo [1/2] Starting %N% panel servers (ports 8770..)...
for /L %%i in (0,1,9) do (
    if %%i LSS %N% (
        set /a "PORT=8770+%%i"
        echo   - server :!PORT!
        start /MIN "NoelAPI :!PORT!" cmd /k ""%PY%" web_app.py --port !PORT!"
    )
)

echo.
echo [2/2] Waiting 3s for servers, then tiling %N% Chrome windows neatly...
timeout /t 3 /nobreak >nul

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "Add-Type -AssemblyName System.Windows.Forms; " ^
  "$n = %N%; " ^
  "$wa = [System.Windows.Forms.Screen]::PrimaryScreen.WorkingArea; " ^
  "$cols = if ($n -le 1) { 1 } elseif ($n -le 2) { 2 } elseif ($n -le 4) { 2 } elseif ($n -le 6) { 3 } elseif ($n -le 8) { 4 } else { 5 }; " ^
  "$rows = [Math]::Ceiling($n / $cols); " ^
  "$w = [Math]::Floor($wa.Width / $cols); " ^
  "$h = [Math]::Floor($wa.Height / $rows); " ^
  "$chrome = @(" ^
  "  (Join-Path $env:ProgramFiles 'Google\Chrome\Application\chrome.exe'), " ^
  "  (Join-Path ${env:ProgramFiles(x86)} 'Google\Chrome\Application\chrome.exe'), " ^
  "  (Join-Path $env:LocalAppData 'Google\Chrome\Application\chrome.exe'), " ^
  "  (Join-Path ${env:ProgramFiles(x86)} 'Microsoft\Edge\Application\msedge.exe'), " ^
  "  (Join-Path $env:ProgramFiles 'Microsoft\Edge\Application\msedge.exe') " ^
  ") | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1; " ^
  "for ($i = 0; $i -lt $n; $i++) { " ^
  "  $port = 8770 + $i; " ^
  "  $url = 'http://127.0.0.1:' + $port + '/'; " ^
  "  $col = $i %% $cols; $row = [Math]::Floor($i / $cols); " ^
  "  $x = $wa.Left + ($col * $w); $y = $wa.Top + ($row * $h); " ^
  "  if ($chrome) { " ^
  "    $prof = Join-Path $env:TEMP ('noel_tile_' + $port); " ^
  "    $args = @('--app=' + $url, '--window-position=' + $x + ',' + $y, '--window-size=' + $w + ',' + $h, '--user-data-dir=' + $prof, '--no-first-run', '--no-default-browser-check'); " ^
  "    Start-Process -FilePath $chrome -ArgumentList $args; " ^
  "    Start-Sleep -Milliseconds 350; " ^
  "  } else { Start-Process $url } " ^
  "}"

echo.
echo Opened and tiled %N% Chrome windows! All ports auto-sync banners from 8770.
pause
