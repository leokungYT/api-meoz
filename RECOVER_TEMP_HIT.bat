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
Write-Host '  LEONARD HIT Recovery Tool (Multi-PC Portable + MFT)' -ForegroundColor Cyan
Write-Host ('  Output : ' + $outRoot)
Write-Host ('  Admin  : ' + $(if ($isAdmin) { 'YES' } else { 'NO (run as Administrator for Recycle/VSS/MFT)' }))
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
    mft_files      = 0
}

# ------------------------------------------------------------
# [1/5] Scan Temp: onefile_* + Rar$* / 7z* / _MEI* folders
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

$tempContainers = @()
foreach ($r in $tempRoots) {
    foreach ($pat in @('onefile_*', 'Rar$*', '7z*', '_MEI*')) {
        $tempContainers += Get-ChildItem -LiteralPath $r -Directory -Filter $pat -ErrorAction SilentlyContinue
    }
}
Write-Host ('[1/5] Temp roots: ' + $tempRoots.Count + ' | onefile/archive temp folder(s): ' + $tempContainers.Count) -ForegroundColor White

$copiedPaths = New-Object System.Collections.Generic.HashSet[string] ([StringComparer]::OrdinalIgnoreCase)

foreach ($dir in $tempContainers) {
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
    foreach ($f in (Get-ChildItem -LiteralPath $dir.FullName -Recurse -File -Filter '*LINE_COCOS_PREF_KEY.xml' -ErrorAction SilentlyContinue)) {
        if (-not $copiedPaths.Add($f.FullName)) { continue }
        $dest = Join-Path $outRoot ('ONEFILE_XML\' + $dir.Name + '\' + $f.Name)
        if (Copy-SafeFile $f.FullName $dest) {
            $stats.temp_hit_xml++
        }
    }
}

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
# [2/5] Scan Recycle Bin ($I metadata -> restore $R items)
# ------------------------------------------------------------
Write-Host '[2/5] Scanning Recycle Bin...' -ForegroundColor White

$csAll = @'
using System;
using System.Collections.Generic;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using Microsoft.Win32.SafeHandles;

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

public static class LeonardMftScanner {
    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    static extern SafeFileHandle CreateFile(
        string lpFileName, uint dwDesiredAccess, uint dwShareMode,
        IntPtr lpSecurityAttributes, uint dwCreationDisposition,
        uint dwFlagsAndAttributes, IntPtr hTemplateFile);

    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool SetFilePointerEx(
        SafeFileHandle hFile, long liDistanceToMove, out long lpNewFilePointer, uint dwMoveMethod);

    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool ReadFile(
        SafeFileHandle hFile, byte[] lpBuffer, uint nNumberOfBytesToRead,
        out uint lpNumberOfBytesRead, IntPtr lpOverlapped);

    static bool SeekRead(SafeFileHandle h, long offset, byte[] buf, int count) {
        long np;
        if (!SetFilePointerEx(h, offset, out np, 0)) return false;
        int total = 0;
        while (total < count) {
            byte[] tmp = (total == 0) ? buf : new byte[count - total];
            uint rd = 0;
            if (!ReadFile(h, tmp, (uint)(count - total), out rd, IntPtr.Zero) || rd == 0) break;
            if (total > 0) Buffer.BlockCopy(tmp, 0, buf, total, (int)rd);
            total += (int)rd;
        }
        return total == count;
    }

    static bool ApplyFixup(byte[] buf, int off, int recSize) {
        if (buf[off] != 'F' || buf[off+1] != 'I' || buf[off+2] != 'L' || buf[off+3] != 'E') return false;
        int usaOff = BitConverter.ToUInt16(buf, off + 4);
        int usaCnt = BitConverter.ToUInt16(buf, off + 6);
        if (usaCnt < 2 || usaOff + usaCnt * 2 > recSize) return false;
        byte u0 = buf[off + usaOff], u1 = buf[off + usaOff + 1];
        for (int i = 1; i < usaCnt; i++) {
            int secEnd = off + i * 512 - 2;
            if (buf[secEnd] != u0 || buf[secEnd + 1] != u1) return false;
            buf[secEnd] = buf[off + usaOff + i * 2];
            buf[secEnd + 1] = buf[off + usaOff + i * 2 + 1];
        }
        return true;
    }

    static List<long[]> ParseRuns(byte[] buf, int start, int end) {
        var runs = new List<long[]>();
        int pos = start;
        long curLcn = 0;
        while (pos < end) {
            byte hdr = buf[pos++];
            if (hdr == 0) break;
            int lenSz = hdr & 0x0F;
            int offSz = (hdr >> 4) & 0x0F;
            if (pos + lenSz + offSz > end) break;
            long rLen = 0;
            for (int i = 0; i < lenSz; i++) rLen |= ((long)buf[pos++]) << (8 * i);
            if (offSz == 0) {
                runs.Add(new long[] { -1, rLen });
            } else {
                long rOff = 0;
                for (int i = 0; i < offSz; i++) rOff |= ((long)buf[pos++]) << (8 * i);
                if ((buf[pos - 1] & 0x80) != 0 && offSz < 8) {
                    rOff |= (~0L) << (8 * offSz);
                }
                curLcn += rOff;
                runs.Add(new long[] { curLcn, rLen });
            }
        }
        return runs;
    }

    static bool IndexOfBytes(byte[] hay, int start, int len, byte[] needle) {
        int lim = start + len - needle.Length;
        for (int i = start; i <= lim; i++) {
            bool ok = true;
            for (int j = 0; j < needle.Length; j++) {
                if (hay[i + j] != needle[j]) { ok = false; break; }
            }
            if (ok) return true;
        }
        return false;
    }

    public static int[] Scan(string driveLetter, string outDir) {
        string vol = @"\\.\" + driveLetter.TrimEnd(':') + ":";
        using (var h = CreateFile(vol, 0x80000000u, 7u, IntPtr.Zero, 3u, 0u, IntPtr.Zero)) {
            if (h.IsInvalid) return new int[] { -1, Marshal.GetLastWin32Error(), 0, 0 };
            byte[] boot = new byte[512];
            if (!SeekRead(h, 0, boot, 512)) return new int[] { -2, 0, 0, 0 };
            if (Encoding.ASCII.GetString(boot, 3, 4) != "NTFS") return new int[] { -3, 0, 0, 0 };
            int bps = BitConverter.ToUInt16(boot, 11);
            int spc = boot[13];
            int clusterSize = bps * spc;
            long mftLcn = BitConverter.ToInt64(boot, 48);
            sbyte cpm = (sbyte)boot[64];
            int recSize = (cpm < 0) ? (1 << (-cpm)) : (cpm * clusterSize);

            byte[] rec0 = new byte[recSize];
            if (!SeekRead(h, mftLcn * clusterSize, rec0, recSize) || !ApplyFixup(rec0, 0, recSize))
                return new int[] { -4, 0, 0, 0 };

            List<long[]> mftRuns = null;
            long mftTotalBytes = 0;
            int off0 = BitConverter.ToUInt16(rec0, 20);
            while (off0 + 16 <= recSize) {
                uint at = BitConverter.ToUInt32(rec0, off0);
                if (at == 0xFFFFFFFFu) break;
                int al = BitConverter.ToInt32(rec0, off0 + 4);
                if (al < 16 || off0 + al > recSize) break;
                if (at == 0x80u && rec0[off0 + 8] != 0 && rec0[off0 + 9] == 0) {
                    mftTotalBytes = BitConverter.ToInt64(rec0, off0 + 48);
                    int ro = BitConverter.ToUInt16(rec0, off0 + 32);
                    mftRuns = ParseRuns(rec0, off0 + ro, off0 + al);
                    break;
                }
                off0 += al;
            }
            if (mftRuns == null) return new int[] { -5, 0, 0, 0 };

            long totalRecsEst = mftTotalBytes / recSize;
            byte[] encNeedle = Encoding.ASCII.GetBytes("_ENC_LF_AC_KEY");
            int chunkBytes = 4 * 1024 * 1024;
            byte[] chunk = new byte[chunkBytes];
            long recIdx = 0;
            int matched = 0, recovered = 0, wiped = 0;

            foreach (var run in mftRuns) {
                long lcn = run[0], clCnt = run[1];
                if (lcn < 0) { recIdx += (clCnt * clusterSize) / recSize; continue; }
                long totalBytes = clCnt * clusterSize;
                long done = 0;
                while (done < totalBytes) {
                    int toRead = (int)Math.Min(chunkBytes, totalBytes - done);
                    if (!SeekRead(h, lcn * clusterSize + done, chunk, toRead)) break;
                    done += toRead;
                    int nRecs = toRead / recSize;
                    for (int r = 0; r < nRecs; r++) {
                        if ((recIdx % 250000) == 0 && recIdx > 0) {
                            Console.WriteLine("  ... scanned " + recIdx + " / " + totalRecsEst + " MFT records (recovered=" + recovered + ")");
                        }
                        int baseOff = r * recSize;
                        if (chunk[baseOff] != 'F' || chunk[baseOff+1] != 'I' || chunk[baseOff+2] != 'L' || chunk[baseOff+3] != 'E') { recIdx++; continue; }
                        int flags = BitConverter.ToUInt16(chunk, baseOff + 22);
                        if ((flags & 1) != 0) { recIdx++; continue; }
                        if (!ApplyFixup(chunk, baseOff, recSize)) { recIdx++; continue; }

                        string bestName = "";
                        bool isRes = false;
                        int resOff = 0, resLen = 0;
                        long nrSize = 0;
                        List<long[]> nrRuns = null;

                        int aOff = BitConverter.ToUInt16(chunk, baseOff + 20);
                        while (aOff + 16 <= recSize) {
                            uint at = BitConverter.ToUInt32(chunk, baseOff + aOff);
                            if (at == 0xFFFFFFFFu) break;
                            int al = BitConverter.ToInt32(chunk, baseOff + aOff + 4);
                            if (al < 16 || aOff + al > recSize) break;
                            byte nonRes = chunk[baseOff + aOff + 8];
                            byte nLenAttr = chunk[baseOff + aOff + 9];
                            if (at == 0x30u && nonRes == 0) {
                                int vo = BitConverter.ToUInt16(chunk, baseOff + aOff + 20);
                                int vl = BitConverter.ToInt32(chunk, baseOff + aOff + 16);
                                if (vl >= 66) {
                                    int fnLen = chunk[baseOff + aOff + vo + 64];
                                    byte ns = chunk[baseOff + aOff + vo + 65];
                                    string nm = Encoding.Unicode.GetString(chunk, baseOff + aOff + vo + 66, fnLen * 2);
                                    if (ns != 2 || bestName.Length == 0) bestName = nm;
                                }
                            } else if (at == 0x80u && nLenAttr == 0) {
                                if (nonRes == 0) {
                                    isRes = true;
                                    resLen = BitConverter.ToInt32(chunk, baseOff + aOff + 16);
                                    resOff = baseOff + aOff + BitConverter.ToUInt16(chunk, baseOff + aOff + 20);
                                } else {
                                    isRes = false;
                                    nrSize = BitConverter.ToInt64(chunk, baseOff + aOff + 48);
                                    int ro = BitConverter.ToUInt16(chunk, baseOff + aOff + 32);
                                    nrRuns = ParseRuns(chunk, baseOff + aOff + ro, baseOff + aOff + al);
                                }
                            }
                            aOff += al;
                        }

                        bool nameMatch = bestName.IndexOf("LINE_COCOS_PREF_KEY", StringComparison.OrdinalIgnoreCase) >= 0 &&
                                         bestName.EndsWith(".xml", StringComparison.OrdinalIgnoreCase);
                        bool resMatch = isRes && resLen > 0 && resLen <= recSize && IndexOfBytes(chunk, resOff, resLen, encNeedle);
                        if (nameMatch || resMatch) {
                            matched++;
                            byte[] xmlData = null;
                            if (isRes && resLen > 0 && resLen <= recSize) {
                                if (IndexOfBytes(chunk, resOff, resLen, encNeedle)) {
                                    xmlData = new byte[resLen];
                                    Buffer.BlockCopy(chunk, resOff, xmlData, 0, resLen);
                                }
                            } else if (!isRes && nrRuns != null && nrSize > 0 && nrSize <= 65536) {
                                byte[] tmp = new byte[(int)((nrSize + clusterSize - 1) / clusterSize) * clusterSize];
                                int got = 0;
                                foreach (var dr in nrRuns) {
                                    if (dr[0] < 0) break;
                                    int needCl = (int)Math.Min(dr[1], (tmp.Length - got) / clusterSize);
                                    if (needCl <= 0) break;
                                    byte[] cbuf = new byte[needCl * clusterSize];
                                    if (SeekRead(h, dr[0] * clusterSize, cbuf, cbuf.Length)) {
                                        Buffer.BlockCopy(cbuf, 0, tmp, got, cbuf.Length);
                                        got += cbuf.Length;
                                    }
                                }
                                int useLen = (int)Math.Min(nrSize, got);
                                if (useLen > 0 && IndexOfBytes(tmp, 0, useLen, encNeedle)) {
                                    xmlData = new byte[useLen];
                                    Buffer.BlockCopy(tmp, 0, xmlData, 0, useLen);
                                }
                            }
                            if (xmlData != null) {
                                Directory.CreateDirectory(outDir);
                                string safeName = string.IsNullOrEmpty(bestName) ? ("mft_" + recIdx + "_LINE_COCOS_PREF_KEY.xml") : bestName;
                                foreach (char c in Path.GetInvalidFileNameChars()) safeName = safeName.Replace(c, '_');
                                string dst = Path.Combine(outDir, safeName);
                                if (File.Exists(dst)) dst = Path.Combine(outDir, recIdx + "_" + safeName);
                                File.WriteAllBytes(dst, xmlData);
                                recovered++;
                            } else {
                                wiped++;
                            }
                        }
                        recIdx++;
                    }
                }
            }
            return new int[] { (int)Math.Min(recIdx, int.MaxValue), matched, recovered, wiped };
        }
    }
}
'@
try { Add-Type -TypeDefinition $csAll -ErrorAction SilentlyContinue } catch {}
$hasFastRb = ([System.Management.Automation.PSTypeName]'LeonardRbScan').Type -ne $null
$hasMft = ([System.Management.Automation.PSTypeName]'LeonardMftScanner').Type -ne $null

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
# [3/5] Check Volume Shadow Copies (VSS) if available
# ------------------------------------------------------------
Write-Host '[3/5] Checking Volume Shadow Copies...' -ForegroundColor White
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
# [4/5] Direct NTFS $MFT deleted-record scan (if Admin and 0 found so far)
# ------------------------------------------------------------
$preTotal = $stats.temp_hit_xml + $stats.temp_other_xml + $stats.temp_json + $stats.recycle_files + $stats.shadow_files
$mftMatched = 0
$mftWiped = 0
Write-Host '[4/5] NTFS $MFT deleted-file scan...' -ForegroundColor White
if (-not $isAdmin) {
    Write-Host '  Skipped (not running as Administrator).' -ForegroundColor DarkGray
} elseif (-not $hasMft) {
    Write-Host '  Skipped (C# helper unavailable).' -ForegroundColor DarkGray
} elseif ($preTotal -gt 0 -and -not $env:LEONARD_FORCE_MFT) {
    Write-Host '  Skipped (already found active/Temp files above).' -ForegroundColor DarkGray
} else {
    $sysDrive = ($env:SystemDrive).TrimEnd(':')
    if (-not $sysDrive) { $sysDrive = 'C' }
    Write-Host ('  Scanning ' + $sysDrive + ':\ $MFT for deleted *LINE_COCOS_PREF_KEY.xml records...') -ForegroundColor Cyan
    $mftOut = Join-Path $outRoot 'MFT_UNDELETE'
    $rArr = [LeonardMftScanner]::Scan($sysDrive, $mftOut)
    if ($rArr -and $rArr.Length -ge 4 -and $rArr[0] -ge 0) {
        $mftMatched = $rArr[1]
        $stats.mft_files = $rArr[2]
        $mftWiped = $rArr[3]
        Write-Host ('  MFT records: ' + $rArr[0] + ' | matched deleted: ' + $mftMatched + ' | recovered: ' + $stats.mft_files + ' | overwritten/TRIMmed: ' + $mftWiped) -ForegroundColor Gray
    } else {
        Write-Host ('  MFT scan returned code: ' + ($rArr -join ',')) -ForegroundColor Yellow
    }
}

# ------------------------------------------------------------
# [5/5] Summary & deep undelete guidance
# ------------------------------------------------------------
$total = $preTotal + $stats.mft_files
Write-Host ''
Write-Host '============================================================' -ForegroundColor Cyan
Write-Host ('  Temp HIT / COCOS XML : ' + $stats.temp_hit_xml) -ForegroundColor Green
Write-Host ('  Temp Other XML       : ' + $stats.temp_other_xml) -ForegroundColor Cyan
Write-Host ('  Temp JSON            : ' + $stats.temp_json) -ForegroundColor Cyan
Write-Host ('  Recycle Bin          : ' + $stats.recycle_files) -ForegroundColor Green
Write-Host ('  Shadow Copy (VSS)    : ' + $stats.shadow_files) -ForegroundColor Green
Write-Host ('  NTFS $MFT Undelete   : ' + $stats.mft_files) -ForegroundColor Green
Write-Host '============================================================' -ForegroundColor Cyan

if ($total -gt 0) {
    Write-Host ''
    Write-Host ('[OK] Recovered ' + $total + ' file(s) -> ' + $outRoot) -ForegroundColor Green
    if (-not $env:LEONARD_NO_EXPLORER) {
        Start-Process explorer.exe $outRoot
    }
} else {
    Write-Host ''
    Write-Host '[WARN] No recoverable HIT XML files found on this PC.' -ForegroundColor Yellow
    if ($mftWiped -gt 0) {
        Write-Host ('  Found ' + $mftWiped + ' deleted MFT header(s), but data blocks were already overwritten/TRIMmed.') -ForegroundColor Yellow
    } else {
        Write-Host '  Temp\onefile_* was deleted on exit and MFT slots were reused or TRIMmed.' -ForegroundColor Yellow
    }
    $winfrCmd = Get-Command 'winfr.exe' -ErrorAction SilentlyContinue
    $driveOut = if ($outRoot.Substring(0,2) -eq 'C:') {
        $otherDrv = Get-PSDrive -PSProvider FileSystem | Where-Object { $_.Name -ne 'C' -and $_.Free -gt 1GB } | Select-Object -First 1
        if ($otherDrv) { Join-Path ($otherDrv.Root) 'RECOVERED_HIT_WINFR' } else { '' }
    } else {
        Join-Path $outRoot 'WINFR'
    }
    if ($winfrCmd -and $isAdmin -and $driveOut) {
        $ans = Read-Host ('  winfr.exe detected! Run extensive cluster scan on C: -> ' + $driveOut + ' now? [Y/N]')
        if ($ans -match '^[Yy]') {
            New-Item -ItemType Directory -Path $driveOut -Force | Out-Null
            & winfr.exe C: $driveOut /extensive /n '*LINE_COCOS_PREF_KEY.xml'
        }
    } else {
        Write-Host ''
        Write-Host '  Last-resort cluster scan (optional):' -ForegroundColor White
        Write-Host '    winget install 9N26S50LN705' -ForegroundColor DarkCyan
        Write-Host '    winfr C: D:\RECOVERED_HIT_WINFR /extensive /n *LINE_COCOS_PREF_KEY.xml' -ForegroundColor DarkCyan
        Write-Host '    (Note: on SSD with TRIM enabled, deleted XMLs after clean exit are usually unrecoverable.)' -ForegroundColor DarkGray
    }
}
