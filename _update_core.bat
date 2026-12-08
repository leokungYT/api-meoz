@echo off
setlocal enabledelayedexpansion
chcp 65001 >nul 2>&1

:: =========================================================
::  NoelAPI Panel - Auto Update (git)  ::  stage 2 (child)
::  called by UPDATE.bat - not meant to be double-clicked
::
::  Why this file exists: git reset --hard overwrites UPDATE.bat
::  itself. cmd.exe reads a .bat chunk-by-chunk by byte offset, so
::  once the file on disk changes underneath it, it resumes at the
::  wrong place and runs a step twice (or jumps into Thai text).
::  Every mutating command lives here so the parent script - which
::  is never rewritten - stays intact.
:: =========================================================

:: args: %1 = project dir  %2 = backup dir  %3 = repo url  %4 = branch
set "PROJ=%~1"
set "BACKUP=%~2"
set "REPO_URL=%~3"
set "REPO_BRANCH=%~4"
set "GIT=%~5"
if not defined GIT set "GIT=git"

cd /d "%PROJ%"
if !ERRORLEVEL! NEQ 0 goto :bad_dir

:: ---- step 5 - fetch and decide ----
echo [5/7] ดึงเวอร์ชันล่าสุดจาก GitHub...
:: whole-commit --depth=1 comes down as a single pack, so a dropped
:: connection means nothing landed - three tries is enough
set "TRY=1"
:fetch_again
"%GIT%" fetch origin %REPO_BRANCH% --depth=1 --quiet
if !ERRORLEVEL! EQU 0 goto :fetched
if !TRY! GEQ 3 goto :fetch_failed
set /a TRY+=1
echo        ลองใหม่ ครั้งที่ !TRY!/3 ...
timeout /t 2 /nobreak >nul
goto :fetch_again

:fetched
set "NEW_HEAD="
set "OLD_HEAD="
for /f "delims=" %%h in ('"%GIT%" rev-parse --short FETCH_HEAD') do set "NEW_HEAD=%%h"
for /f "delims=" %%h in ('"%GIT%" rev-parse --short HEAD 2^>nul') do set "OLD_HEAD=%%h"
echo        local: !OLD_HEAD!   remote: !NEW_HEAD!
echo.

if /I not "!OLD_HEAD!"=="!NEW_HEAD!" goto :do_update
if not exist ".git\index" goto :do_update
"%GIT%" diff --quiet FETCH_HEAD -- . 2>nul
if !ERRORLEVEL! NEQ 0 goto :do_update

echo ============================================
echo    ไม่มีไฟล์เปลี่ยน - เป็นเวอร์ชันล่าสุดอยู่แล้ว
echo ============================================
echo    commit: !NEW_HEAD!
echo.
rd /s /q "%BACKUP%" >nul 2>&1
exit /b 10

:: ---- first run on a folder that was never a clone ----
:do_update
set "CHANGED=0"
set "CHG=%TEMP%\noel_chg_%RANDOM%.txt"
"%GIT%" diff --name-only HEAD FETCH_HEAD > "%CHG%" 2>nul
echo        ไฟล์ที่จะเปลี่ยน:
for /f "delims=" %%f in ('type "%CHG%"') do (
    echo          %%f
    set "CHANGED=1"
)
del "%CHG%" >nul 2>&1
if !CHANGED! NEQ 0 goto :confirmed
echo          ทั้งหมด - ยังไม่มี commit เดิมให้เทียบ
echo.
echo        [WARN] โฟลเดอร์นี้ไม่เคยดึงจาก GitHub มาก่อน
echo               การอัปเดตจะเขียนทับไฟล์โค้ดทุกตัว
echo               ไฟล์ที่ไม่ได้อยู่ใน repo จะยังอยู่เหมือนเดิม
echo               สำรองของเดิมไว้แล้วที่: %BACKUP%
echo.
set "GO="
set /p "GO=        ดำเนินการต่อ? [y/N] "
echo.
if /I not "!GO!"=="y" goto :cancelled

:: ---- step 6 - overwrite ----
:confirmed
set "STEP=6"
echo [6/7] อัปเดตไฟล์...
:: NOT `reset --hard`: that rewrites UPDATE.bat and _update_core.bat too, and
:: cmd.exe is still reading them by byte offset. It then resumes mid-word in the
:: new file - the symptom is `'r' is not recognized` and an empty commit hash.
:: `checkout FETCH_HEAD -- .` updates the tree without moving HEAD, and the
:: pathspec exclusion keeps both updater files untouched.
"%GIT%" checkout FETCH_HEAD -- . ":(exclude)UPDATE.bat" ":(exclude)_update_core.bat"
if !ERRORLEVEL! NEQ 0 goto :reset_failed
:: move HEAD to match, without touching the working tree
"%GIT%" reset --soft FETCH_HEAD
:: the exclusion above left both updater files staged as deleted; put them back
:: in the index so the next run does not think the tree is dirty
"%GIT%" add -- UPDATE.bat _update_core.bat >nul 2>&1
echo.

:: ---- step 7 - repair line endings of any newly pulled .bat ----
:: a .bat that arrives LF-only reads as garbage on some machines
set "STEP=7"
echo [7/7] ตรวจ line ending ของ .bat ...
set "FIXPS=%TEMP%\noel_crlf.ps1"
call :write_ps1
powershell -NoProfile -ExecutionPolicy Bypass -File "%FIXPS%" >nul 2>&1
del "%FIXPS%" >nul 2>&1
echo updated %DATE% %TIME% -^> !NEW_HEAD! > ".update_stamp"
echo.
exit /b 0

:cancelled
echo        ยกเลิก - ไม่มีไฟล์ใดถูกแก้
exit /b 11

:bad_dir
echo [ERROR] เข้าโฟลเดอร์โปรเจกต์ไม่ได้: %PROJ%
exit /b 1

:fetch_failed
echo.
echo ============================================
echo   [ERROR] ดึงโค้ดไม่สำเร็จ
echo ============================================
echo   สาเหตุที่พบบ่อย:
echo     1. เน็ตหลุด / DNS พัง - ipconfig /flushdns แล้วลองใหม่
echo     2. ยังไม่ได้ login GitHub (repo เป็น private)
echo        login ครั้งแรกด้วย:  git ls-remote %REPO_URL%
echo     3. VPN ค้าง - ปิด VPN แล้วลองใหม่
echo.
exit /b 1

:reset_failed
echo.
echo [ERROR] reset ไม่สำเร็จ - ไฟล์เดิมยังอยู่ครบ
echo         สำรองไว้ที่: %BACKUP%
echo.
exit /b 1

:: ---------------------------------------------------------
:: subroutines
:: ---------------------------------------------------------
:write_ps1
> "%FIXPS%" echo $ErrorActionPreference = "SilentlyContinue"
>>"%FIXPS%" echo foreach ($x in (Get-ChildItem -Path . -Recurse -Include *.bat,*.cmd)) {
>>"%FIXPS%" echo   if ($x.FullName -like "*\\.git\\*") { continue }
>>"%FIXPS%" echo   if ($x.FullName -like "*\\backup_*") { continue }
>>"%FIXPS%" echo   try {
>>"%FIXPS%" echo     $b = [IO.File]::ReadAllBytes($x.FullName)
>>"%FIXPS%" echo     $need = $false
>>"%FIXPS%" echo     for ($i = 0; $i -lt $b.Length; $i++) {
>>"%FIXPS%" echo       if ($b[$i] -eq 10 -and ($i -eq 0 -or $b[$i-1] -ne 13)) { $need = $true; break }
>>"%FIXPS%" echo     }
>>"%FIXPS%" echo     if (-not $need) { continue }
>>"%FIXPS%" echo     $o = New-Object System.Collections.Generic.List[byte]
>>"%FIXPS%" echo     for ($i = 0; $i -lt $b.Length; $i++) {
>>"%FIXPS%" echo       if ($b[$i] -eq 10 -and ($i -eq 0 -or $b[$i-1] -ne 13)) { $o.Add(13) }
>>"%FIXPS%" echo       $o.Add($b[$i])
>>"%FIXPS%" echo     }
>>"%FIXPS%" echo     [IO.File]::WriteAllBytes($x.FullName, $o.ToArray())
>>"%FIXPS%" echo     Write-Host ("        fixed: " + $x.Name)
>>"%FIXPS%" echo   } catch { }
>>"%FIXPS%" echo }
exit /b 0
