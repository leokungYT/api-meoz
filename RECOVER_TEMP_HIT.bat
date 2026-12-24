@echo off
chcp 65001 >nul
setlocal
set "BAT_SELF=%~f0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$s = [IO.File]::ReadAllText($env:BAT_SELF, [Text.Encoding]::UTF8); $k = '::PS_BEGIN::'; Invoke-Expression $s.Substring($s.LastIndexOf($k) + $k.Length)"
echo.
pause
exit /b

::PS_BEGIN::
$ErrorActionPreference = 'SilentlyContinue'

$outRoot = Join-Path ([Environment]::GetFolderPath('Desktop')) 'RECOVERED_HIT'
New-Item -ItemType Directory -Path $outRoot -Force | Out-Null

$isAdmin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)

Write-Host '============================================================' -ForegroundColor Cyan
Write-Host '  LEONARD HIT Recovery Tool (Multi-PC Portable)' -ForegroundColor Cyan
Write-Host ('  Output : ' + $outRoot)
Write-Host ('  Admin  : ' + $(if ($isAdmin) { 'YES' } else { 'NO (run as Administrator for Recycle/VSS/winfr)' }))
Write-Host '============================================================' -ForegroundColor Cyan
Write-Host ''

function Copy-SafeFile([string]$src, [string]$dst) {
    try {
        $dir = Split-Path $dst -Parent
        if ($dir -and -not (Test-Path -LiteralPath $dir)) {
            New-Item -ItemType Directory -Path $dir -Force | Out-Null
        }
        if (Test-Path -LiteralPath $dst) {
            $base = [IO.Path]::GetFileNameWithoutExtension($dst)
            $ext = [IO.Path]::GetExtension($dst)
            $i = 1
            while (Test-Path -LiteralPath $dst) {
                $dst = Join-Path $dir ($base + '_' + $i + $ext)
                $i++
            }
        }
        Copy-Item -LiteralPath $src -Destination $dst -Force
        return $true
    } catch {
        return $false
    }
}

$stats = @{
    temp_hit_xml   = 0
    temp_other_xml = 0
    temp_json      = 0
    recycle_files  = 0
    shadow_files   = 0
}

# ------------------------------------------------------------
# [1/4] Scan Temp & onefile_* folders (all accessible users)
# ------------------------------------------------------------
$rootSet = New-Object System.Collections.Generic.HashSet[string] ([StringComparer]::OrdinalIgnoreCase)
$tempRoots = New-Object System.Collections.Generic.List[string]
$candidates = @($env:TEMP, (Join-Path $env:LOCALAPPDATA 'Temp'), 'C:\Windows\Temp')
foreach ($u in (Get-ChildItem 'C:\Users' -Directory -ErrorAction SilentlyContinue)) {
    $candidates += (Join-Path $u.FullName 'AppData\Local\Temp')
}
foreach ($cand in $candidates) {
    if (-not $cand) { continue }
    try {
        if (Test-Path -LiteralPath $cand) {
            $full = [IO.Path]::GetFullPath($cand).TrimEnd('\')
            if ($rootSet.Add($full)) {
                $tempRoots.Add($full)
            }
        }
    } catch {}
}

$onefiles = @()
foreach ($r in $tempRoots) {
    $onefiles += Get-ChildItem -LiteralPath $r -Directory -Filter 'onefile_*' -ErrorAction SilentlyContinue
}
Write-Host ('[1/4] Temp roots: ' + $tempRoots.Count + ' | onefile_* folder(s): ' + $onefiles.Count) -ForegroundColor White

$copiedPaths = New-Object System.Collections.Generic.HashSet[string] ([StringComparer]::OrdinalIgnoreCase)

foreach ($dir in $onefiles) {
    $accCandidates = @(
        (Join-Path $dir.FullName 'lgrgs_api\accounts'),
        (Join-Path $dir.FullName 'bin\accounts')
    )
    foreach ($accDir in $accCandidates) {
        if (-not (Test-Path -LiteralPath $accDir)) { continue }
        Write-Host ('  Found accounts in: ' + $dir.Name) -ForegroundColor Gray
        foreach ($sub in @('HIT', 'NORANDOM', 'CHECKED', 'XML_GACHA\HIT')) {
            $srcSub = Join-Path $accDir $sub
            if (-not (Test-Path -LiteralPath $srcSub)) { continue }
            $dstSub = Join-Path $outRoot $sub
            foreach ($f in (Get-ChildItem -LiteralPath $srcSub -Recurse -File -ErrorAction SilentlyContinue)) {
                if (-not $copiedPaths.Add($f.FullName)) { continue }
                $rel = $f.FullName.Substring($srcSub.Length).TrimStart('\')
                $dest = Join-Path $dstSub $rel
                if (Copy-SafeFile $f.FullName $dest) {
                    if ($f.Extension -eq '.xml') {
                        if ($sub -like '*HIT*') { $stats.temp_hit_xml++ } else { $stats.temp_other_xml++ }
                    } elseif ($f.Extension -eq '.json') {
                        $stats.temp_json++
                    }
                }
            }
        }
        foreach ($f in (Get-ChildItem -LiteralPath $accDir -File -ErrorAction SilentlyContinue)) {
            if ($f.Extension -notin @('.xml', '.json')) { continue }
            if (-not $copiedPaths.Add($f.FullName)) { continue }
            $dest = Join-Path $outRoot ('LOOSE\' + $f.Name)
            if (Copy-SafeFile $f.FullName $dest) {
                if ($f.Extension -eq '.xml') { $stats.temp_other_xml++ } else { $stats.temp_json++ }
            }
        }
    }
    # Fallback: any *_LINE_COCOS_PREF_KEY.xml anywhere inside onefile_*
    foreach ($f in (Get-ChildItem -LiteralPath $dir.FullName -Recurse -File -Filter '*LINE_COCOS_PREF_KEY.xml' -ErrorAction SilentlyContinue)) {
        if (-not $copiedPaths.Add($f.FullName)) { continue }
        $dest = Join-Path $outRoot ('ONEFILE_XML\' + $dir.Name + '\' + $f.Name)
        if (Copy-SafeFile $f.FullName $dest) {
            $stats.temp_hit_xml++
        }
    }
}

# Stray XML directly under Temp roots
foreach ($r in $tempRoots) {
    foreach ($f in (Get-ChildItem -LiteralPath $r -File -Filter '*LINE_COCOS_PREF_KEY.xml' -ErrorAction SilentlyContinue)) {
        if (-not $copiedPaths.Add($f.FullName)) { continue }
        $dest = Join-Path $outRoot ('TEMP_ROOT_XML\' + $f.Name)
        if (Copy-SafeFile $f.FullName $dest) {
            $stats.temp_other_xml++
        }
    }
}

# ------------------------------------------------------------
# [2/4] Scan Recycle Bin ($I metadata -> restore $R items)
# ------------------------------------------------------------
Write-Host '[2/4] Scanning Recycle Bin...' -ForegroundColor White

$cs = @'
using System;
using System.Collections.Generic;
using System.IO;
using System.Text;

public static class LeonardRbScan {
    public static List<string[]> FindMatches(string sidDir) {
        var results = new List<string[]>();
        byte[] buf = new byte[1024];
        foreach (string iPath in Directory.EnumerateFiles(sidDir, "$I*")) {
            try {
                using (var fs = new FileStream(iPath, FileMode.Open, FileAccess.Read, FileShare.ReadWrite)) {
                    int n = fs.Read(buf, 0, buf.Length);
                    if (n <= 28) continue;
                    string orig = Encoding.Unicode.GetString(buf, 28, n - 28).TrimEnd('\0');
                    if (orig.IndexOf("LINE_COCOS_PREF_KEY", StringComparison.OrdinalIgnoreCase) >= 0 ||
                        orig.IndexOf("onefile_", StringComparison.OrdinalIgnoreCase) >= 0 ||
                        orig.IndexOf(@"\lgrgs_api\accounts\HIT", StringComparison.OrdinalIgnoreCase) >= 0 ||
                        orig.IndexOf(@"\bin\accounts\HIT", StringComparison.OrdinalIgnoreCase) >= 0) {
                        results.Add(new string[] { iPath, orig });
                    }
                }
            } catch {}
        }
        return results;
    }
}
'@
try { Add-Type -TypeDefinition $cs -ErrorAction SilentlyContinue } catch {}
$hasFastRb = ([System.Management.Automation.PSTypeName]'LeonardRbScan').Type -ne $null

$rbRoots = @()
foreach ($drv in (Get-PSDrive -PSProvider FileSystem -ErrorAction SilentlyContinue)) {
    $rb = Join-Path $drv.Root '$Recycle.Bin'
    if (Test-Path -LiteralPath $rb) { $rbRoots += $rb }
}
foreach ($rb in $rbRoots) {
    $sidDirs = @()
    try { $sidDirs = [IO.Directory]::GetDirectories($rb) } catch { continue }
    foreach ($sid in $sidDirs) {
        $matches = @()
        if ($hasFastRb) {
            try { $matches = [LeonardRbScan]::FindMatches($sid) } catch {}
        } else {
            try {
                foreach ($iPath in [IO.Directory]::EnumerateFiles($sid, '$I*')) {
                    $bytes = [IO.File]::ReadAllBytes($iPath)
                    if ($bytes.Length -lt 28) { continue }
                    $origPath = [Text.Encoding]::Unicode.GetString($bytes, 28, $bytes.Length - 28).TrimEnd([char]0)
                    if ($origPath.IndexOf('LINE_COCOS_PREF_KEY', [StringComparison]::OrdinalIgnoreCase) -ge 0 -or
                        $origPath.IndexOf('onefile_', [StringComparison]::OrdinalIgnoreCase) -ge 0) {
                        $matches += ,@($iPath, $origPath)
                    }
                }
            } catch {}
        }
        foreach ($pair in $matches) {
            $iPath = $pair[0]
            $origPath = $pair[1]
            $iName = [IO.Path]::GetFileName($iPath)
            $rPath = Join-Path $sid ('$R' + $iName.Substring(2))
            if (Test-Path -LiteralPath $rPath -PathType Leaf) {
                $leaf = [IO.Path]::GetFileName($origPath)
                if (-not $leaf) { $leaf = $iName.Substring(2) }
                $dest = Join-Path $outRoot ('RECYCLE_BIN\' + $leaf)
                if (Copy-SafeFile $rPath $dest) { $stats.recycle_files++ }
            } elseif (Test-Path -LiteralPath $rPath -PathType Container) {
                $subFiles = Get-ChildItem -LiteralPath $rPath -Recurse -File -ErrorAction SilentlyContinue | Where-Object { $_.Extension -in @('.xml', '.json') }
                foreach ($sf in $subFiles) {
                    $rel = $sf.FullName.Substring($rPath.Length).TrimStart('\')
                    $dest = Join-Path $outRoot ('RECYCLE_BIN\' + [IO.Path]::GetFileName($origPath) + '\' + $rel)
                    if (Copy-SafeFile $sf.FullName $dest) { $stats.recycle_files++ }
                }
            }
        }
    }
}

# ------------------------------------------------------------
# [3/4] Check Volume Shadow Copies (VSS) if available
# ------------------------------------------------------------
Write-Host '[3/4] Checking Volume Shadow Copies...' -ForegroundColor White
if ($isAdmin) {
    try {
        $vssOut = & vssadmin list shadows 2>$null
        $shadowVols = @()
        foreach ($ln in $vssOut) {
            if ($ln -match 'Shadow Copy Volume:\s*(\\\\\?\\GLOBALROOT\\Device\\HarddiskVolumeShadowCopy\d+)') {
                $shadowVols += $Matches[1]
            }
        }
        if ($shadowVols.Count -gt 0) {
            Write-Host ('  Found ' + $shadowVols.Count + ' shadow copy volume(s). Scanning Temp...') -ForegroundColor Cyan
            foreach ($sv in $shadowVols) {
                $svTag = [IO.Path]::GetFileName($sv)
                $usersDir = $sv + '\Users'
                try {
                    foreach ($uDir in [IO.Directory]::GetDirectories($usersDir)) {
                        $tDir = Join-Path $uDir 'AppData\Local\Temp'
                        if (-not [IO.Directory]::Exists($tDir)) { continue }
                        foreach ($ofDir in [IO.Directory]::GetDirectories($tDir, 'onefile_*')) {
                            $ofName = [IO.Path]::GetFileName($ofDir)
                            foreach ($f in (Get-ChildItem -LiteralPath $ofDir -Recurse -File -Filter '*LINE_COCOS_PREF_KEY.xml' -ErrorAction SilentlyContinue)) {
                                $dest = Join-Path $outRoot ('SHADOW_COPY\' + $svTag + '\' + $ofName + '\' + $f.Name)
                                if (Copy-SafeFile $f.FullName $dest) { $stats.shadow_files++ }
                            }
                        }
                    }
                } catch {}
            }
        } else {
            Write-Host '  No Volume Shadow Copies found.' -ForegroundColor DarkGray
        }
    } catch {
        Write-Host '  VSS check skipped.' -ForegroundColor DarkGray
    }
} else {
    Write-Host '  Skipped (not running as Administrator).' -ForegroundColor DarkGray
}

# ------------------------------------------------------------
# [4/4] Summary & Windows File Recovery (winfr) helper
# ------------------------------------------------------------
$total = $stats.temp_hit_xml + $stats.temp_other_xml + $stats.temp_json + $stats.recycle_files + $stats.shadow_files
Write-Host ''
Write-Host '============================================================' -ForegroundColor Cyan
Write-Host ('  Temp HIT / COCOS XML : ' + $stats.temp_hit_xml) -ForegroundColor Green
Write-Host ('  Temp Other XML       : ' + $stats.temp_other_xml) -ForegroundColor Cyan
Write-Host ('  Temp JSON            : ' + $stats.temp_json) -ForegroundColor Cyan
Write-Host ('  Recycle Bin          : ' + $stats.recycle_files) -ForegroundColor Green
Write-Host ('  Shadow Copy (VSS)    : ' + $stats.shadow_files) -ForegroundColor Green
Write-Host '============================================================' -ForegroundColor Cyan

if ($total -gt 0) {
    Write-Host ''
    Write-Host ('[OK] Recovered ' + $total + ' file(s) -> ' + $outRoot) -ForegroundColor Green
    if (-not $env:LEONARD_NO_EXPLORER) {
        Start-Process explorer.exe $outRoot
    }
} else {
    Write-Host ''
    Write-Host '[WARN] No leftover/Recycle/VSS HIT files found.' -ForegroundColor Yellow
    Write-Host '  If Nuitka --onefile closed cleanly, Temp\onefile_* was deleted.' -ForegroundColor Yellow
    $winfrCmd = Get-Command 'winfr.exe' -ErrorAction SilentlyContinue
    $driveOut = if ($outRoot.Substring(0,2) -eq 'C:') {
        $otherDrv = Get-PSDrive -PSProvider FileSystem | Where-Object { $_.Name -ne 'C' -and $_.Free -gt 1GB } | Select-Object -First 1
        if ($otherDrv) { Join-Path ($otherDrv.Root) 'RECOVERED_HIT_WINFR' } else { '' }
    } else {
        Join-Path $outRoot 'WINFR'
    }
    if ($winfrCmd -and $isAdmin -and $driveOut) {
        $ans = Read-Host ('  winfr.exe detected! Scan C: into ' + $driveOut + ' now? [Y/N]')
        if ($ans -match '^[Yy]') {
            New-Item -ItemType Directory -Path $driveOut -Force | Out-Null
            & winfr.exe C: $driveOut /extensive /n '*LINE_COCOS_PREF_KEY.xml'
        }
    } else {
        Write-Host ''
        Write-Host '  Deep undelete options for the target PC:' -ForegroundColor White
        Write-Host '    1) Install Windows File Recovery (Microsoft Store / winget):' -ForegroundColor Gray
        Write-Host '       winget install 9N26S50LN705' -ForegroundColor DarkCyan
        Write-Host '       Then run as Admin (save to a DIFFERENT drive e.g. D:\ or USB E:\):' -ForegroundColor Gray
        Write-Host '       winfr C: D:\RECOVERED_HIT_WINFR /extensive /n *LINE_COCOS_PREF_KEY.xml' -ForegroundColor DarkCyan
        Write-Host '    2) Or run Recuva / DMDE on C:\Users\<user>\AppData\Local\Temp for *.xml' -ForegroundColor Gray
        Write-Host '       (Do NOT write large files to C: before scanning, and on SSD TRIM may clear deleted blocks.)' -ForegroundColor DarkGray
    }
}
