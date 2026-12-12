@echo off
chcp 65001 >nul
setlocal

:: Auto-elevate to Administrator so service/adapter reset works without rebooting
net session >nul 2>&1
if %errorlevel% neq 0 (
    echo Requesting Administrator permission to reset ExpressVPN...
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)

echo ============================================================
echo   ExpressVPN Deep Reset (No Reboot Required)
echo ============================================================

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ErrorActionPreference = 'SilentlyContinue'; " ^
  "$ctl = (Get-ChildItem 'C:\Program Files*\ExpressVPN' -Recurse -Filter 'expressvpnctl.exe' | Select-Object -First 1).FullName; " ^
  "if (-not $ctl) { Write-Host '[ERROR] expressvpnctl.exe not found!' -ForegroundColor Red; exit 1 }; " ^
  "Write-Host '[1/6] Disconnect + Remove stuck WFP firewall rules...'; " ^
  "& $ctl disconnect | Out-Null; " ^
  "& $ctl remove-firewall | Out-Null; " ^
  "Write-Host '[2/6] Stopping ExpressVPN services...'; " ^
  "$wg = @(Get-Service -Name '*ExpressVpnWireguard*'); " ^
  "$svcs = @(Get-Service -Name '*ExpressVpn*' | Where-Object { $_.Name -eq 'ExpressVpnService' -or $_.Name -eq 'ExpressVPNService' -or $_.DisplayName -like 'ExpressVPN Service*' }); " ^
  "foreach ($s in ($wg + $svcs)) { Stop-Service -Name $s.Name -Force }; " ^
  "Start-Sleep -Seconds 1; " ^
  "Write-Host '[3/6] Killing orphan tunnel processes (lightway/openvpn/wireguard/unbound)...'; " ^
  "@('expressvpn-service','expressvpn-lightway','expressvpn-lightway-client','expressvpn-lightway-rs','expressvpn-openvpn','expressvpn-wireguard-client','expressvpn-unbound','wgservice') | ForEach-Object { Get-Process -Name $_ | Stop-Process -Force }; " ^
  "Write-Host '[4/6] Resetting ExpressVPN virtual network adapters + flushing DNS...'; " ^
  "$ads = @(Get-NetAdapter -IncludeHidden | Where-Object { $_.InterfaceDescription -match 'ExpressVPN|Wintun|Lightway|OpenVPN Data Channel Offload for ExpressVPN' -or $_.Name -match 'ExpressVPN' }); " ^
  "foreach ($a in $ads) { Write-Host ('  reset adapter: ' + $a.Name + ' (' + $a.InterfaceDescription + ')'); Disable-NetAdapter -Name $a.Name -Confirm:$false }; " ^
  "if ($ads.Count -gt 0) { Start-Sleep -Seconds 2; foreach ($a in $ads) { Enable-NetAdapter -Name $a.Name -Confirm:$false } }; " ^
  "ipconfig /flushdns | Out-Null; " ^
  "Start-Sleep -Seconds 1; " ^
  "Write-Host '[5/6] Starting ExpressVpnService...'; " ^
  "foreach ($s in $svcs) { Start-Service -Name $s.Name }; " ^
  "$ready = $false; " ^
  "for ($i=0; $i -lt 15; $i++) { Start-Sleep -Seconds 1; $st = (& $ctl status 2>&1 | Out-String); if ($LASTEXITCODE -eq 0 -and $st -notmatch 'Timed out after 5 sec|Service unavailable') { $ready = $true; break } }; " ^
  "if (-not $ready) { Write-Host '[WARN] Service still starting...' -ForegroundColor Yellow }; " ^
  "& $ctl remove-firewall | Out-Null; " ^
  "& $ctl set networklock false | Out-Null; " ^
  "& $ctl set lightwayTurbo false | Out-Null; " ^
  "Write-Host '[6/6] Testing connection (auto-fallback protocol)...'; " ^
  "$connected = $false; " ^
  "foreach ($proto in @('lightwayudp','openvpnudp','openvpntcp','wireguard')) { " ^
  "  Write-Host ('  trying protocol: ' + $proto + ' -> smart'); " ^
  "  & $ctl disconnect | Out-Null; Start-Sleep -Seconds 1; " ^
  "  & $ctl set protocol $proto | Out-Null; " ^
  "  & $ctl connect smart | Out-Null; " ^
  "  Start-Sleep -Seconds 4; " ^
  "  $st = (& $ctl status 2>&1 | Out-String); " ^
  "  if ($st -match '(?m)^Connected') { Write-Host ('[OK] Connected with ' + $proto + '!') -ForegroundColor Green; Write-Host $st; $connected = $true; break } " ^
  "}; " ^
  "if (-not $connected) { Write-Host '[WARN] Still could not connect. Check ExpressVPN login (Sign Out -> Sign In) or internet.' -ForegroundColor Yellow; & $ctl status }"

echo.
pause
