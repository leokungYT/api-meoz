@echo off
chcp 65001 >nul
setlocal

:: Auto-elevate to Administrator
net session >nul 2>&1
if %errorlevel% neq 0 (
    echo Requesting Administrator permission to optimize Windows TCP ports...
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)

echo ============================================================
echo   Windows TCP Port Boost (High-Concurrency Workers)
echo ============================================================
echo.

echo [1/3] Expanding IPv4/IPv6 dynamic TCP ports (10000 - 65534)...
netsh int ipv4 set dynamicport tcp start=10000 num=55535
netsh int ipv6 set dynamicport tcp start=10000 num=55535

echo.
echo [2/3] Setting TcpTimedWaitDelay=30s and MaxUserPort=65534...
reg add "HKLM\SYSTEM\CurrentControlSet\Services\Tcpip\Parameters" /v TcpTimedWaitDelay /t REG_DWORD /d 30 /f
reg add "HKLM\SYSTEM\CurrentControlSet\Services\Tcpip\Parameters" /v MaxUserPort /t REG_DWORD /d 65534 /f

echo.
echo [3/3] Verifying current settings...
netsh int ipv4 show dynamicport tcp
reg query "HKLM\SYSTEM\CurrentControlSet\Services\Tcpip\Parameters" /v TcpTimedWaitDelay
reg query "HKLM\SYSTEM\CurrentControlSet\Services\Tcpip\Parameters" /v MaxUserPort

echo.
echo ============================================================
echo   DONE!
echo   - 55,535 TCP ports: active immediately
echo   - TcpTimedWaitDelay (30s): active after 1 PC restart
echo ============================================================
echo.
pause
