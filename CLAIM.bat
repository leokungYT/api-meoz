@echo off
setlocal
cd /d "%~dp0"

set ACCOUNT=guest_lv3
if not "%~1"=="" set ACCOUNT=%~1

echo === CLAIM for %ACCOUNT% (run after opening game with XML) ===

echo.
echo [1/3] giftbox gift claim
python -m lgrgs_api giftbox --account %ACCOUNT% --claim-all --box gift

echo.
echo [2/3] giftbox friendship claim
python -m lgrgs_api giftbox --account %ACCOUNT% --claim-all --box friendship

echo.
echo [3/3] status check
python -m lgrgs_api status --account %ACCOUNT%

echo.
echo done -- account %ACCOUNT% claimed.
