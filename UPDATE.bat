@echo off
setlocal enabledelayedexpansion
chcp 65001 >nul 2>&1

:: =========================================================
::  NoelAPI Panel - Auto Update (git)
::  repo: https://github.com/leokungYT/api-meoz   branch: master
:: =========================================================
::  วิธีใช้: ดับเบิลคลิก
::    - ถ้าโฟลเดอร์นี้เป็น git repo อยู่แล้ว จะ fetch + reset มาทับให้
::    - ถ้ายังไม่ใช่ จะ git init + remote add แล้วดึงมาให้เอง
::    - อัปเดตรอบถัดไปไม่ต้องโหลดไฟล์นี้ใหม่ มันอัปเดตตัวเองด้วย
::
::  สิ่งที่ "ไม่" ถูกแตะ (gitignore กันไว้แล้ว):
::    lgrgs_api\accounts\      บัญชี + session
::    bin\proxy.txt            proxy list
::    bin\settings.json        ค่าที่ตั้งไว้
::    bin\certs\               certificate ที่ติดตั้งในเครื่อง
::    lgrgs_api\_artifacts\    ของที่แกะจาก APK
::    _tmp\                    ยกเว้น lang_unit.ndb / lang_equip.ndb (อยู่ใน repo)
::
::  NOTE สำหรับคนแก้ไฟล์นี้:
::    1. ห้ามเขียน if (...) ที่มีหลายบรรทัดซ้อนกัน cmd.exe จะกิน
::       บรรทัดถัดไปหายไปเงียบ ๆ - ใช้ goto กับ label แทน
::    2. งานที่เขียนไฟล์ (fetch / reset / stamp) ทั้งหมดอยู่ใน
::       _update_core.bat ไม่ใช่ที่นี่ - เพราะ git reset จะเขียนทับ
::       UPDATE.bat ระหว่างที่ cmd ยังอ่านมันอยู่ แล้ว cmd จะกลับไป
::       อ่านที่ตำแหน่งเดิมในไฟล์ใหม่ = บางสเต็ปถูกรันซ้ำสองรอบ
:: =========================================================

set "REPO_URL=https://github.com/leokungYT/api-meoz.git"
set "REPO_BRANCH=master"

cd /d "%~dp0"

echo.
echo ============================================
echo    NoelAPI Auto Update
echo    leokungYT/api-meoz @ %REPO_BRANCH%
echo ============================================
echo.

:: ---- find the project folder ----
if exist "%~dp0web_app.py" goto :have_target
if exist "%~dp0NoelAPI\web_app.py" goto :nested_target
echo [ERROR] ไม่พบ web_app.py
echo.
echo   วางไฟล์ .bat นี้ไว้ในโฟลเดอร์ NoelAPI ที่มี web_app.py
echo   หรือไว้ข้างๆ โฟลเดอร์ NoelAPI
echo.
pause
exit /b 1

:nested_target
cd /d "%~dp0NoelAPI"

:have_target
echo [INFO] โปรเจกต์: %CD%
echo.

:: ---- 1 - git present? ----
echo [1/7] ตรวจ git...
where git >nul 2>&1
if !ERRORLEVEL! NEQ 0 goto :no_git
for /f "delims=" %%v in ('git --version') do echo        %%v
echo.
goto :repo_check

:no_git
echo.
echo [ERROR] ไม่พบ git ในเครื่องนี้
echo   ติดตั้ง Git for Windows: https://git-scm.com/download/win
echo   ติดตั้งแล้วปิดหน้าต่างนี้ เปิดใหม่ แล้วรันอีกครั้ง
echo.
pause
exit /b 1

:: ---- 2 - make sure this folder is a repo pointing at ours ----
:repo_check
echo [2/7] เตรียม repo...
if exist ".git" goto :repo_exists
echo        ยังไม่ใช่ git repo - เริ่มต้นใหม่
git init -q
if !ERRORLEVEL! NEQ 0 goto :init_failed
git checkout -q -B %REPO_BRANCH% 2>nul

:repo_exists
git remote get-url origin >nul 2>&1
if !ERRORLEVEL! NEQ 0 goto :add_remote
set "CUR_REMOTE="
for /f "delims=" %%r in ('git remote get-url origin') do set "CUR_REMOTE=%%r"
if /I "!CUR_REMOTE!"=="%REPO_URL%" goto :remote_ok
echo        แก้ remote เดิม: !CUR_REMOTE!
git remote set-url origin "%REPO_URL%"
goto :remote_ok

:add_remote
echo        เพิ่ม remote origin
git remote add origin "%REPO_URL%"

:remote_ok
echo        remote: %REPO_URL%
echo.

:: ---- 3 - kill whatever holds the files open ----
echo [3/7] ปิดโปรเซสที่อาจล็อกไฟล์...
tasklist /FI "IMAGENAME eq python.exe" 2>nul | findstr /I "python.exe" >nul
if !ERRORLEVEL! NEQ 0 goto :kill_pythonw
echo        พบ python.exe - ปิด...
taskkill /F /IM python.exe >nul 2>&1
timeout /t 2 /nobreak >nul

:kill_pythonw
taskkill /F /IM pythonw.exe >nul 2>&1
echo.

:: ---- 4 - back up the files people tend to hand-edit ----
echo [4/7] สำรองไฟล์สำคัญ...
set "BACKUP=backup_%date:~-4%%date:~3,2%%date:~0,2%_%time:~0,2%%time:~3,2%"
set "BACKUP=%BACKUP: =0%"
if exist "%BACKUP%" rd /s /q "%BACKUP%" >nul 2>&1
mkdir "%BACKUP%" >nul 2>&1
if exist "web_app.py" copy /Y "web_app.py" "%BACKUP%\" >nul 2>&1
if exist "lgrgs_api\flows\runner.py" copy /Y "lgrgs_api\flows\runner.py" "%BACKUP%\" >nul 2>&1
if exist "web\index.html" copy /Y "web\index.html" "%BACKUP%\" >nul 2>&1
echo        ^> %BACKUP%
echo.

:: ---- 5,6,7 - hand off to the child, which is never executed by us ----
set "CORE=%~dp0_update_core.bat"
if not exist "%CORE%" goto :core_missing

:: runs in the same window so the user still sees every step
call "%CORE%" "%CD%" "%CD%\%BACKUP%" "%REPO_URL%" "%REPO_BRANCH%" ""
set "RC=!ERRORLEVEL!"

if "!RC!"=="10" goto :up_to_date
if "!RC!"=="11" goto :cancelled
if "!RC!"=="0" goto :done
goto :failed

:core_missing
echo [ERROR] ไม่พบ _update_core.bat ข้างๆ ไฟล์นี้
echo         ดาวน์โหลดสองไฟล์คู่กัน: UPDATE.bat + _update_core.bat
echo.
pause
exit /b 1

:up_to_date
pause
exit /b 0

:cancelled
if exist "%BACKUP%" rd /s /q "%BACKUP%" >nul 2>&1
pause
exit /b 1

:failed
if exist "%BACKUP%" rd /s /q "%BACKUP%" >nul 2>&1
echo.
echo        การอัปเดตไม่สำเร็จ - ไฟล์เดิมยังใช้งานได้
echo.
pause
exit /b 1

:done
:: prune old backups, keep the newest 3
set "BC=0"
for /d %%d in (backup_*) do (
    set /a BC+=1
    set "_b!BC!=%%d"
)
if !BC! LEQ 3 goto :report
set /a KEEP=!BC!-3
for /L %%n in (1,1,!KEEP!) do call :drop "!_b%%n!"

:report
set "NEW_HEAD="
for /f "delims=" %%h in ('git rev-parse --short HEAD 2^>nul') do set "NEW_HEAD=%%h"
echo.
echo ============================================
echo    อัปเดตสำเร็จ   commit: !NEW_HEAD!
echo ============================================
echo    สำรองไฟล์เดิมไว้ที่:
echo      %CD%\%BACKUP%
echo.
echo    เริ่มใช้งาน: ดับเบิลคลิก WEB.bat
echo    ถ้าเบราว์เซอร์ยังโชว์หน้าเก่า: กด Ctrl+F5
echo.
pause
exit /b 0

:init_failed
echo        [ERROR] git init ไม่สำเร็จ
pause
exit /b 1

:drop
if "%~1"=="" exit /b 0
rd /s /q "%~1" >nul 2>&1
exit /b 0
