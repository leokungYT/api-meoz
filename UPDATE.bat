@echo off
setlocal enabledelayedexpansion
chcp 65001 >nul 2>&1

:: =========================================================
::  NoelAPI Panel - Auto Update (git)
::  repo: https://github.com/leokungYT/api-meoz   branch: master
:: =========================================================
::  วิธีใช้: ดับเบิลคลิก
::    - ถ้าโฟลเดอร์นี้เป็น git repo อยู่แล้ว จะ git fetch + reset มาทับให้
::    - ถ้ายังไม่ใช่ จะ git init + remote add แล้วดึงมาให้เอง
::
::  สิ่งที่ "ไม่" ถูกแตะ (gitignore กันไว้แล้ว):
::    lgrgs_api\accounts\      บัญชี + session
::    bin\proxy.txt            proxy list
::    bin\settings.json        ค่าที่ตั้งไว้
::    bin\certs\               certificate ที่ติดตั้งในเครื่อง
::    lgrgs_api\_artifacts\    ของที่แกะจาก APK
::    _tmp\                    ยกเว้วย lang_unit.ndb / lang_equip.ndb (อยู่ใน repo)
:: =========================================================

set "REPO_URL=https://github.com/leokungYT/api-meoz.git"
set "REPO_BRANCH=master"
set "STAMP_FILE=.update_stamp"

cd /d "%~dp0"

echo.
echo ============================================
echo    NoelAPI Auto Update
echo    leokungYT/api-meoz @ %REPO_BRANCH%
echo ============================================
echo.

:: ── 0. ตรวจว่าใช่โฟลเดอร์โปรเจกต์ไหม ─────────────────────────
if not exist "%~dp0web_app.py" (
    if exist "%~dp0NoelAPI\web_app.py" (
        cd /d "%~dp0NoelAPI"
    ) else (
        echo [ERROR] ไม่พบ web_app.py
        echo.
        echo   วางไฟล์ .bat นี้ไว้ในโฟลเดอร์ NoelAPI ^(ที่มี web_app.py^)
        echo   หรือไว้ข้างๆ โฟลเดอร์ NoelAPI
        echo.
        pause
        exit /b 1
    )
)
echo [INFO] โปรเจกต์: %CD%
echo.

:: ── 1. ตรวจ git ────────────────────────────────────────────
echo [1/7] ตรวจ git...
where git >nul 2>&1
if !ERRORLEVEL! NEQ 0 (
    echo.
    echo [ERROR] ไม่พบ git ในเครื่องนี้
    echo.
    echo   ติดตั้ง Git for Windows: https://git-scm.com/download/win
    echo   ติดตั้งแล้วปิดหน้าต่างนี้ เปิดใหม่ แล้วรันอีกครั้ง
    echo.
    pause
    exit /b 1
)
for /f "delims=" %%v in ('git --version') do echo        %%v
echo.

:: ── 2. เตรียม repo ─────────────────────────────────────────
echo [2/7] เตรียม repo...
if not exist ".git" (
    echo        ยังไม่ใช่ git repo - เริ่มต้นใหม่
    git init -q
    if !ERRORLEVEL! NEQ 0 (
        echo        [ERROR] git init ไม่สำเร็จ
        pause
        exit /b 1
    )
    :: ตั้งชื่อ branch ให้ตรงกับ origin กัน warning ตอน reset
    git checkout -q -B %REPO_BRANCH% 2>nul
)

git remote get-url origin >nul 2>&1
if !ERRORLEVEL! NEQ 0 (
    echo        เพิ่ม remote origin
    git remote add origin "%REPO_URL%"
) else (
    for /f "delims=" %%r in ('git remote get-url origin') do set "CUR_REMOTE=%%r"
    if /I not "!CUR_REMOTE!"=="%REPO_URL%" (
        echo        แก้ remote เดิม: !CUR_REMOTE!
        git remote set-url origin "%REPO_URL%"
    )
)
echo        remote: %REPO_URL%
echo.

:: ── 3. ปิดโปรเซสที่ล็อกไฟล์ ────────────────────────────────
:: python.exe ที่รัน web_app.py ล็อกไฟล์ไว้ - ต้องปิดก่อน
echo [3/7] ปิดโปรเซสที่อาจล็อกไฟล์...
tasklist /FI "IMAGENAME eq python.exe" 2>nul | findstr /I "python.exe" >nul
if !ERRORLEVEL! EQU 0 (
    echo        พบ python.exe - ปิด...
    taskkill /F /IM python.exe >nul 2>&1
    timeout /t 2 /nobreak >nul
)
taskkill /F /IM pythonw.exe >nul 2>&1
echo.

:: ── 4. สำรองไฟล์ที่อาจถูกแก้ในเครื่อง ───────────────────────
echo [4/7] สำรองไฟล์สำคัญ...
set "BACKUP=backup_%date:~-4%%date:~3,2%%date:~0,2%_%time:~0,2%%time:~3,2%"
set "BACKUP=%BACKUP: =0%"
if exist "%BACKUP%" rd /s /q "%BACKUP%" >nul 2>&1
mkdir "%BACKUP%" >nul 2>&1
if exist "web_app.py" copy /Y "web_app.py" "%BACKUP%\" >nul 2>&1
if exist "lgrgs_api\flows\runner.py" (
    mkdir "%BACKUP%\flows" >nul 2>&1
    copy /Y "lgrgs_api\flows\runner.py" "%BACKUP%\flows\" >nul 2>&1
)
if exist "web\index.html" (
    mkdir "%BACKUP%\web" >nul 2>&1
    copy /Y "web\index.html" "%BACKUP%\web\" >nul 2>&1
)
echo        ^> %BACKUP%
echo.

:: ── 5. ดึงเวอร์ชันล่าสุด ───────────────────────────────────
echo [5/7] ดึงเวอร์ชันล่าสุดจาก GitHub...
set "FETCH_OK=0"
for /L %%i in (1,1,3) do (
    if !FETCH_OK! EQU 0 (
        echo        [git fetch] ครั้งที่ %%i/3 ...
        git fetch origin %REPO_BRANCH% --depth=1 --progress
        if !ERRORLEVEL! EQU 0 set "FETCH_OK=1"
    )
)

if !FETCH_OK! EQU 0 (
    echo.
    echo ============================================
    echo   [ERROR] ดึงโค้ดไม่สำเร็จ
    echo ============================================
    echo   สาเหตุที่พบบ่อย:
    echo     1. เน็ตหลุด / DNS พัง  ^> ipconfig /flushdns แล้วลองใหม่
    echo     2. ยังไม่ได้ login GitHub ^(repo เป็น private^)
    echo        login ครั้งแรกด้วย:  git ls-remote %REPO_URL%
    echo        จะมีหน้าต่างขอ username / token
    echo     3. VPN ค้าง  ^> ปิด VPN แล้วลองใหม่
    echo.
    if exist "%BACKUP%" rd /s /q "%BACKUP%" >nul 2>&1
    pause
    exit /b 1
)

:: เก็บ hash ไว้เทียบว่ามีอะไรเปลี่ยนไหม
for /f "delims=" %%h in ('git rev-parse --short FETCH_HEAD') do set "NEW_HEAD=%%h"
for /f "delims=" %%h in ('git rev-parse --short HEAD 2^>nul') do set "OLD_HEAD=%%h"
echo.
echo        local: !OLD_HEAD!   remote: !NEW_HEAD!
echo.

if /I "!OLD_HEAD!"=="!NEW_HEAD!" (
    if exist ".git\index" (
        git diff --quiet FETCH_HEAD -- . 2>nul
        if !ERRORLEVEL! EQU 0 (
            echo ============================================
            echo    ไม่มีไฟล์เปลี่ยน - เป็นเวอร์ชันล่าสุดอยู่แล้ว
            echo ============================================
            echo    commit: !NEW_HEAD!
            echo.
            rd /s /q "%BACKUP%" >nul 2>&1
            pause
            exit /b 0
        )
    )
)

echo        ไฟล์ที่จะเปลี่ยน:
git diff --name-only HEAD FETCH_HEAD 2>nul | findstr /V /I /C:"backup_" | findstr /V /I /C:".update_stamp"
echo.

:: ── 6. ทับไฟล์ ─────────────────────────────────────────────
echo [6/7] อัปเดตไฟล์...
git reset --hard FETCH_HEAD
if !ERRORLEVEL! NEQ 0 (
    echo.
    echo [ERROR] reset ไม่สำเร็จ - ไฟล์เดิมยังอยู่ครบ
    echo         สำรองไว้ที่: %BACKUP%
    echo.
    pause
    exit /b 1
)
echo.

:: ── 7. ซ่อม line ending + เก็บกวาด ─────────────────────────
echo [7/7] ตรวจ line ending ของ .bat ...
powershell -NoProfile -Command "$f=Get-ChildItem -Path . -Recurse -Include *.bat,*.cmd -ErrorAction SilentlyContinue | Where-Object { $_.FullName -notmatch '\\(\.git|backup_)' }; foreach($x in $f){ try { $b=[IO.File]::ReadAllBytes($x.FullName); $need=$false; for($i=0;$i -lt $b.Length;$i++){ if($b[$i] -eq 10 -and ($i -eq 0 -or $b[$i-1] -ne 13)){ $need=$true; break } }; if($need){ $o=New-Object System.Collections.Generic.List[byte]; for($i=0;$i -lt $b.Length;$i++){ if($b[$i] -eq 10 -and ($i -eq 0 -or $b[$i-1] -ne 13)){ $o.Add(13); $o.Add(10) } else { $o.Add($b[$i]) } }; [IO.File]::WriteAllBytes($x.FullName,$o.ToArray()); Write-Host ('        CRLF fixed: ' + $x.Name) } } catch {} }"

:: ลบโฟลเดอร์สำรองเก่า เก็บไว้แค่ 3 อันล่าสุด
set "BC=0"
for /d %%d in (backup_*) do (
    set /a BC+=1
    set "_b!BC!=%%d"
)
if !BC! GTR 3 (
    set /a KEEP=!BC!-3
    for /L %%n in (1,1,!KEEP!) do (
        for %%v in (!_b%%n!) do rd /s /q "%%v" >nul 2>&1
    )
)

:: เขียน stamp ไว้ดูว่ารันล่าสุดเมื่อไร
echo updated %DATE% %TIME% ^-^> !NEW_HEAD! > "%STAMP_FILE%"

echo.
echo ============================================
echo    อัปเดตสำเร็จ  ^(!OLD_HEAD! -^> !NEW_HEAD!^)
echo ============================================
echo    สำรองไฟล์เดิมไว้ที่:
echo      %CD%\%BACKUP%
echo.
echo    เริ่มใช้งาน: ดับเบิลคลิก WEB.bat
echo    ถ้าเบราว์เซอร์ยังโชว์หน้าเก่า: กด Ctrl+F5
echo.
pause
endlocal
