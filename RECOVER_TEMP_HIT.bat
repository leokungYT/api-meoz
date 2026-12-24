@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion

set "OUT=%USERPROFILE%\Desktop\RECOVERED_HIT"
if not exist "%OUT%" mkdir "%OUT%"

echo ============================================================
echo   LEONARD Temp HIT Recovery Tool (Nuitka onefile -> Desktop)
echo   Output folder: %OUT%
echo ============================================================
echo.

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ErrorActionPreference = 'SilentlyContinue'; " ^
  "$outRoot = [Environment]::GetFolderPath('Desktop') + '\RECOVERED_HIT'; " ^
  "New-Item -ItemType Directory -Path $outRoot -Force | Out-Null; " ^
  "$searchRoots = @($env:TEMP, (Join-Path $env:LOCALAPPDATA 'Temp')) | Where-Object { $_ -and (Test-Path $_) } | Select-Object -Unique; " ^
  "$onefiles = @(); " ^
  "foreach ($r in $searchRoots) { $onefiles += Get-ChildItem -Path $r -Directory -Filter 'onefile_*' }; " ^
  "Write-Host ('[1/3] Found ' + $onefiles.Count + ' Nuitka onefile temp folder(s)...'); " ^
  "$xmlCount = 0; $jsonCount = 0; " ^
  "foreach ($dir in $onefiles) { " ^
  "  $accDir = Join-Path $dir.FullName 'lgrgs_api\accounts'; " ^
  "  if (Test-Path $accDir) { " ^
  "    Write-Host ('  Scanning: ' + $dir.Name); " ^
  "    foreach ($sub in @('HIT','NORANDOM','CHECKED')) { " ^
  "      $srcSub = Join-Path $accDir $sub; " ^
  "      if (Test-Path $srcSub) { " ^
  "        $dstSub = Join-Path $outRoot $sub; " ^
  "        New-Item -ItemType Directory -Path $dstSub -Force | Out-Null; " ^
  "        $files = Get-ChildItem -Path $srcSub -Recurse -File; " ^
  "        foreach ($f in $files) { " ^
  "          $rel = $f.FullName.Substring($srcSub.Length).TrimStart('\'); " ^
  "          $dest = Join-Path $dstSub $rel; " ^
  "          New-Item -ItemType Directory -Path (Split-Path $dest -Parent) -Force | Out-Null; " ^
  "          Copy-Item -Path $f.FullName -Destination $dest -Force; " ^
  "          if ($f.Extension -eq '.xml') { $xmlCount++ } elseif ($f.Extension -eq '.json') { $jsonCount++ } " ^
  "        } " ^
  "      } " ^
  "    } " ^
  "    $looseXml = Get-ChildItem -Path $accDir -File -Filter '*.xml'; " ^
  "    if ($looseXml) { " ^
  "      $dstLoose = Join-Path $outRoot 'LOOSE_XML'; " ^
  "      New-Item -ItemType Directory -Path $dstLoose -Force | Out-Null; " ^
  "      foreach ($f in $looseXml) { Copy-Item $f.FullName -Destination (Join-Path $dstLoose $f.Name) -Force; $xmlCount++ } " ^
  "    } " ^
  "  } " ^
  "}; " ^
  "Write-Host ''; " ^
  "Write-Host ('[2/3] Recovered XML files : ' + $xmlCount) -ForegroundColor Green; " ^
  "Write-Host ('      Recovered JSON files: ' + $jsonCount) -ForegroundColor Cyan; " ^
  "if ($xmlCount -eq 0 -and $jsonCount -eq 0) { " ^
  "  Write-Host ''; " ^
  "  Write-Host '[WARN] No leftover HIT files found in TEMP.' -ForegroundColor Yellow; " ^
  "  Write-Host '    If the old EXE closed cleanly, Nuitka already deleted its temp folder.' -ForegroundColor Yellow; " ^
  "  Write-Host '    To undelete deleted XMLs from disk, use Recuva or Windows File Recovery (winfr)' -ForegroundColor Yellow; " ^
  "  Write-Host '    and scan C:\Users\<user>\AppData\Local\Temp for *.xml immediately.' -ForegroundColor Yellow; " ^
  "} else { " ^
  "  Write-Host ''; " ^
  "  Write-Host ('[3/3] Opening Desktop folder: ' + $outRoot) -ForegroundColor Green; " ^
  "  Start-Process explorer.exe $outRoot; " ^
  "}"

echo.
pause