@echo off
setlocal
cd /d "%~dp0"

set ACCOUNT=guest_lv3
if not "%~1"=="" set ACCOUNT=%~1

echo [1/7] create guest -> %ACCOUNT% (+ auto-claim first-login gifts)
python -m lgrgs_api newguest --account %ACCOUNT% --claim
if errorlevel 1 goto :fail

echo.
echo [2/7] run tutorial
python -m lgrgs_api tutorial --account %ACCOUNT% --wait 1
if errorlevel 1 goto :fail

echo.
echo [3/7] grind st01 until level >= 3
python -m lgrgs_api grind --account %ACCOUNT% --level 3 --wait 1 --max-runs 20
if errorlevel 1 goto :fail

echo.
echo [4/7] claim 7-day quest (drops reward into giftbox)
python -m lgrgs_api sevendays --account %ACCOUNT% --claim

echo.
echo [5/7] trigger first-login + popup rewards + claim giftbox (x2 pass)
python -m lgrgs_api first-login --account %ACCOUNT%
python -m lgrgs_api giftbox --account %ACCOUNT% --claim-all --box gift
python -m lgrgs_api giftbox --account %ACCOUNT% --claim-all --box friendship
python -m lgrgs_api sevendays --account %ACCOUNT% --claim
python -m lgrgs_api giftbox --account %ACCOUNT% --claim-all --box gift

echo.
echo [6/7] status check
python -m lgrgs_api status --account %ACCOUNT%
if errorlevel 1 goto :fail

echo.
echo [7/7] export XML
python -m lgrgs_api export-xml --account %ACCOUNT% --out "%~dp0lgrgs_api\accounts\%ACCOUNT%_LINE_COCOS_PREF_KEY.xml" --country TH
if errorlevel 1 goto :fail

echo.
echo ============================================
echo  DONE -- account %ACCOUNT% cooked.
echo  xml: %~dp0lgrgs_api\accounts\%ACCOUNT%_LINE_COCOS_PREF_KEY.xml
echo ============================================
pause
goto :eof

:fail
echo.
echo FAILED on account %ACCOUNT% -- check output above.
pause
exit /b 1
