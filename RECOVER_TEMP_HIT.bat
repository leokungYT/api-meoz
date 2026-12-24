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
Write-Host '  LEONARD HIT Recovery Tool (Multi-PC + MFT Tree + Carve)' -ForegroundColor Cyan
Write-Host ('  Output : ' + $outRoot)
Write-Host ('  Admin  : ' + $(if ($isAdmin) { 'YES' } else { 'NO (RIGHT-CLICK -> Run as administrator for MFT/Carve)' }))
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
    carved_files   = 0
}

# ------------------------------------------------------------
# [1/5] Scan Temp: onefile_* + Rar$* / 7z* / wz* / _MEI*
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
    foreach ($pat in @('onefile_*', 'Rar$*', '7z*', 'wz*', '_MEI*')) {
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
using System.Security.Cryptography;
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

    class DirNode {
        public long ParentRef;
        public string Name;
        public bool IsDeleted;
    }

    class FileCandidate {
        public long RecIdx;
        public long ParentRef;
        public string Name;
        public bool IsRes;
        public byte[] ResData;
        public long NrSize;
        public List<long[]> NrRuns;
    }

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

    static int FindBytes(byte[] hay, int start, int len, byte[] needle) {
        int lim = start + len - needle.Length;
        for (int i = start; i <= lim; i++) {
            bool ok = true;
            for (int j = 0; j < needle.Length; j++) {
                if (hay[i + j] != needle[j]) { ok = false; break; }
            }
            if (ok) return i;
        }
        return -1;
    }

    static string SanitizePart(string s) {
        if (string.IsNullOrEmpty(s)) return "_";
        foreach (char c in Path.GetInvalidFileNameChars()) s = s.Replace(c, '_');
        return s.Trim();
    }

    static string BuildRelFolder(Dictionary<long, DirNode> dirMap, long parentRef) {
        var parts = new List<string>();
        var seen = new HashSet<long>();
        long cur = parentRef;
        bool hasKnownAnchor = false;
        while (cur >= 0 && seen.Add(cur) && parts.Count < 16) {
            DirNode node;
            if (!dirMap.TryGetValue(cur, out node)) break;
            string nm = node.Name ?? "";
            if (nm == "." || nm.Length == 0) break;
            parts.Add(SanitizePart(nm));
            if (nm.StartsWith("onefile_", StringComparison.OrdinalIgnoreCase) ||
                nm.Equals("lgrgs_api", StringComparison.OrdinalIgnoreCase) ||
                nm.Equals("HIT", StringComparison.OrdinalIgnoreCase) ||
                nm.Equals("accounts", StringComparison.OrdinalIgnoreCase)) {
                hasKnownAnchor = true;
            }
            if (nm.StartsWith("onefile_", StringComparison.OrdinalIgnoreCase) ||
                nm.Equals("Temp", StringComparison.OrdinalIgnoreCase) ||
                nm.Equals("$Recycle.Bin", StringComparison.OrdinalIgnoreCase)) {
                break;
            }
            if (node.ParentRef == cur) break;
            cur = node.ParentRef;
        }
        parts.Reverse();
        if (parts.Count > 1 && parts[0].Equals("Temp", StringComparison.OrdinalIgnoreCase)) {
            parts.RemoveAt(0);
        }
        if (parts.Count == 0) return hasKnownAnchor ? "" : "_ORPHAN";
        return string.Join(@"\", parts);
    }

    static string HashBytes(byte[] data) {
        using (var sha = SHA256.Create()) {
            byte[] h = sha.ComputeHash(data);
            var sb = new StringBuilder(16);
            for (int i = 0; i < 8; i++) sb.Append(h[i].ToString("x2"));
            return sb.ToString();
        }
    }

    public static int[] ScanMft(string driveLetter, string outDir, HashSet<string> seenHashes) {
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
            byte[] xmlTagNeedle = Encoding.ASCII.GetBytes("<?xml");
            byte[] endMapNeedle = Encoding.ASCII.GetBytes("</map>");
            byte[] jsonTokNeedle = Encoding.ASCII.GetBytes("refresh_user_token");
            byte[] jsonLfNeedle = Encoding.ASCII.GetBytes("\"LF_AC\"");
            int chunkBytes = 4 * 1024 * 1024;
            byte[] chunk = new byte[chunkBytes];
            long recIdx = 0;

            var dirMap = new Dictionary<long, DirNode>(65536);
            var candidates = new List<FileCandidate>();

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
                            Console.WriteLine("  ... scanned " + recIdx + " / " + totalRecsEst + " MFT records (candidates=" + candidates.Count + ")");
                        }
                        int baseOff = r * recSize;
                        if (chunk[baseOff] != 'F' || chunk[baseOff+1] != 'I' || chunk[baseOff+2] != 'L' || chunk[baseOff+3] != 'E') { recIdx++; continue; }
                        int flags = BitConverter.ToUInt16(chunk, baseOff + 22);
                        bool isActive = (flags & 1) != 0;
                        bool isDir = (flags & 2) != 0;
                        if (!ApplyFixup(chunk, baseOff, recSize)) { recIdx++; continue; }

                        string bestName = "";
                        long bestParent = -1;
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
                                    long pRef = BitConverter.ToInt64(chunk, baseOff + aOff + vo) & 0x0000FFFFFFFFFFFFL;
                                    int fnLen = chunk[baseOff + aOff + vo + 64];
                                    byte ns = chunk[baseOff + aOff + vo + 65];
                                    string nm = Encoding.Unicode.GetString(chunk, baseOff + aOff + vo + 66, fnLen * 2);
                                    if (ns != 2 || bestName.Length == 0) {
                                        bestName = nm;
                                        bestParent = pRef;
                                    }
                                }
                            } else if (!isDir && !isActive && at == 0x80u && nLenAttr == 0) {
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

                        if (isDir) {
                            if (bestName.Length > 0) {
                                dirMap[recIdx] = new DirNode { ParentRef = bestParent, Name = bestName, IsDeleted = !isActive };
                            }
                        } else if (!isActive) {
                            bool nameCocos = bestName.IndexOf("LINE_COCOS_PREF_KEY", StringComparison.OrdinalIgnoreCase) >= 0 &&
                                             bestName.EndsWith(".xml", StringComparison.OrdinalIgnoreCase);
                            bool resHit = isRes && resLen > 0 && resLen <= recSize && (
                                FindBytes(chunk, resOff, resLen, encNeedle) >= 0 ||
                                FindBytes(chunk, resOff, resLen, jsonTokNeedle) >= 0 ||
                                FindBytes(chunk, resOff, resLen, jsonLfNeedle) >= 0);
                            bool nrAccountCandidate = !isRes && nrRuns != null && nrRuns.Count > 0 && nrSize <= 32768 && (
                                bestName.EndsWith(".xml", StringComparison.OrdinalIgnoreCase) ||
                                (bestName.EndsWith(".json", StringComparison.OrdinalIgnoreCase) &&
                                 (bestName.IndexOf('[') >= 0 || bestName.IndexOf('+') >= 0 ||
                                  bestName.StartsWith("rr_", StringComparison.OrdinalIgnoreCase) ||
                                  bestName.StartsWith("t_", StringComparison.OrdinalIgnoreCase) ||
                                  bestName.StartsWith("guest_", StringComparison.OrdinalIgnoreCase))));

                            if (nameCocos || resHit || nrAccountCandidate) {
                                byte[] rBytes = null;
                                if (resHit) {
                                    rBytes = new byte[resLen];
                                    Buffer.BlockCopy(chunk, resOff, rBytes, 0, resLen);
                                }
                                candidates.Add(new FileCandidate {
                                    RecIdx = recIdx,
                                    ParentRef = bestParent,
                                    Name = bestName,
                                    IsRes = isRes,
                                    ResData = rBytes,
                                    NrSize = nrSize,
                                    NrRuns = nrRuns
                                });
                            }
                        }
                        recIdx++;
                    }
                }
            }

            int matched = 0, recovered = 0, wiped = 0;
            foreach (var fc in candidates) {
                string relDir = BuildRelFolder(dirMap, fc.ParentRef);
                // Exclude Recycle Bin (handled by dedicated [2/5] pass)
                if (relDir.IndexOf("$Recycle.Bin", StringComparison.OrdinalIgnoreCase) >= 0) continue;

                bool inAccountTree = relDir.IndexOf("onefile_", StringComparison.OrdinalIgnoreCase) >= 0 ||
                                     relDir.IndexOf("lgrgs_api", StringComparison.OrdinalIgnoreCase) >= 0 ||
                                     relDir.IndexOf(@"\HIT", StringComparison.OrdinalIgnoreCase) >= 0 ||
                                     relDir.Equals("HIT", StringComparison.OrdinalIgnoreCase);
                bool nameCocos = fc.Name.IndexOf("LINE_COCOS_PREF_KEY", StringComparison.OrdinalIgnoreCase) >= 0 &&
                                 fc.Name.EndsWith(".xml", StringComparison.OrdinalIgnoreCase);
                bool resHasPayload = fc.ResData != null && (
                    FindBytes(fc.ResData, 0, fc.ResData.Length, encNeedle) >= 0 ||
                    FindBytes(fc.ResData, 0, fc.ResData.Length, jsonTokNeedle) >= 0 ||
                    FindBytes(fc.ResData, 0, fc.ResData.Length, jsonLfNeedle) >= 0);

                if (!inAccountTree && !nameCocos && !resHasPayload) continue;
                matched++;

                byte[] fileData = null;
                bool isJson = fc.Name.EndsWith(".json", StringComparison.OrdinalIgnoreCase);
                if (fc.IsRes && fc.ResData != null && fc.ResData.Length > 0) {
                    fileData = fc.ResData;
                } else if (!fc.IsRes && fc.NrRuns != null && fc.NrRuns.Count > 0) {
                    long readSz = (fc.NrSize > 0 && fc.NrSize <= 131072) ? fc.NrSize : clusterSize;
                    byte[] tmp = new byte[(int)((readSz + clusterSize - 1) / clusterSize) * clusterSize];
                    int got = 0;
                    foreach (var dr in fc.NrRuns) {
                        if (dr[0] < 0) break;
                        int needCl = (int)Math.Min(dr[1], (tmp.Length - got) / clusterSize);
                        if (needCl <= 0) break;
                        byte[] cbuf = new byte[needCl * clusterSize];
                        if (SeekRead(h, dr[0] * clusterSize, cbuf, cbuf.Length)) {
                            Buffer.BlockCopy(cbuf, 0, tmp, got, cbuf.Length);
                            got += cbuf.Length;
                        }
                    }
                    int useLen = (int)Math.Min(readSz, got);
                    if (useLen > 0) {
                        if (!isJson && FindBytes(tmp, 0, useLen, encNeedle) >= 0 && FindBytes(tmp, 0, useLen, xmlTagNeedle) >= 0) {
                            if (fc.NrSize == 0) {
                                int endPos = FindBytes(tmp, 0, useLen, endMapNeedle);
                                if (endPos > 0) useLen = Math.Min(useLen, endPos + endMapNeedle.Length);
                            }
                            fileData = new byte[useLen];
                            Buffer.BlockCopy(tmp, 0, fileData, 0, useLen);
                        } else if (isJson && (FindBytes(tmp, 0, useLen, jsonTokNeedle) >= 0 || FindBytes(tmp, 0, useLen, jsonLfNeedle) >= 0)) {
                            fileData = new byte[useLen];
                            Buffer.BlockCopy(tmp, 0, fileData, 0, useLen);
                        }
                    }
                }

                if (fileData != null) {
                    if (seenHashes != null) seenHashes.Add(HashBytes(fileData));
                    string targetDir = Path.Combine(outDir, relDir);
                    Directory.CreateDirectory(targetDir);
                    string safeName = string.IsNullOrEmpty(fc.Name) ? ("mft_" + fc.RecIdx + "_LINE_COCOS_PREF_KEY.xml") : SanitizePart(fc.Name);
                    string dst = Path.Combine(targetDir, safeName);
                    if (File.Exists(dst)) dst = Path.Combine(targetDir, fc.RecIdx + "_" + safeName);
                    File.WriteAllBytes(dst, fileData);
                    recovered++;
                } else {
                    wiped++;
                }
            }
            return new int[] { (int)Math.Min(recIdx, int.MaxValue), matched, recovered, wiped };
        }
    }

    public static long GetFreeGB(string driveLetter) {
        try {
            var di = new DriveInfo(driveLetter);
            return di.AvailableFreeSpace / (1024L * 1024L * 1024L);
        } catch { return 0; }
    }

    public static int[] CarveFreeClusters(string driveLetter, string outDir, HashSet<string> seenHashes) {
        string vol = @"\\.\" + driveLetter.TrimEnd(':') + ":";
        using (var h = CreateFile(vol, 0x80000000u, 7u, IntPtr.Zero, 3u, 0u, IntPtr.Zero)) {
            if (h.IsInvalid) return new int[] { -1, Marshal.GetLastWin32Error() };
            byte[] boot = new byte[512];
            if (!SeekRead(h, 0, boot, 512)) return new int[] { -2, 0 };
            if (Encoding.ASCII.GetString(boot, 3, 4) != "NTFS") return new int[] { -3, 0 };
            int bps = BitConverter.ToUInt16(boot, 11);
            int spc = boot[13];
            int clusterSize = bps * spc;
            long totalClusters = BitConverter.ToInt64(boot, 40) / spc;
            long mftLcn = BitConverter.ToInt64(boot, 48);
            sbyte cpm = (sbyte)boot[64];
            int recSize = (cpm < 0) ? (1 << (-cpm)) : (cpm * clusterSize);

            byte[] rec6 = new byte[recSize];
            if (!SeekRead(h, mftLcn * clusterSize + 6L * recSize, rec6, recSize) || !ApplyFixup(rec6, 0, recSize))
                return new int[] { -4, 0 };

            long bmpSize = 0;
            List<long[]> bmpRuns = null;
            int off = BitConverter.ToUInt16(rec6, 20);
            while (off + 16 <= recSize) {
                uint at = BitConverter.ToUInt32(rec6, off);
                if (at == 0xFFFFFFFFu) break;
                int al = BitConverter.ToInt32(rec6, off + 4);
                if (al < 16 || off + al > recSize) break;
                if (at == 0x80u && rec6[off + 8] != 0 && rec6[off + 9] == 0) {
                    bmpSize = BitConverter.ToInt64(rec6, off + 48);
                    int ro = BitConverter.ToUInt16(rec6, off + 32);
                    bmpRuns = ParseRuns(rec6, off + ro, off + al);
                    break;
                }
                off += al;
            }
            if (bmpRuns == null) return new int[] { -5, 0 };

            byte[] bmp = new byte[(int)((bmpSize + clusterSize - 1) / clusterSize) * clusterSize];
            int got = 0;
            foreach (var r in bmpRuns) {
                if (r[0] < 0) continue;
                int bytesToRead = (int)Math.Min(r[1] * clusterSize, bmp.Length - got);
                byte[] tmp = new byte[bytesToRead];
                if (SeekRead(h, r[0] * clusterSize, tmp, bytesToRead)) {
                    Buffer.BlockCopy(tmp, 0, bmp, got, bytesToRead);
                    got += bytesToRead;
                }
            }

            byte[] encNeedle = Encoding.ASCII.GetBytes("_ENC_LF_AC_KEY");
            byte[] endNeedle = Encoding.ASCII.GetBytes("</map>");
            byte[] jsonTokNeedle = Encoding.ASCII.GetBytes("\"refresh_user_token\"");
            byte[] jsonLfNeedle = Encoding.ASCII.GetBytes("\"LF_AC\"");
            int clustersPerChunk = 1024;
            byte[] chunk = new byte[clustersPerChunk * clusterSize];
            int carved = 0, skippedDup = 0;
            long scannedClusters = 0;
            long nextReport = 1000000;

            for (long baseCl = 0; baseCl < totalClusters; baseCl += clustersPerChunk) {
                int clInChunk = (int)Math.Min(clustersPerChunk, totalClusters - baseCl);
                bool anyFree = false;
                long bStart = baseCl >> 3;
                long bEnd = (baseCl + clInChunk + 7) >> 3;
                for (long b = bStart; b < bEnd && b < bmp.Length; b++) {
                    if (bmp[b] != 0xFF) { anyFree = true; break; }
                }
                if (!anyFree) continue;

                int bytesRead = clInChunk * clusterSize;
                if (!SeekRead(h, baseCl * clusterSize, chunk, bytesRead)) continue;
                scannedClusters += clInChunk;

                for (int c = 0; c < clInChunk; c++) {
                    long lcn = baseCl + c;
                    if ((bmp[lcn >> 3] & (1 << (int)(lcn & 7))) != 0) continue;
                    int co = c * clusterSize;
                    if (chunk[co] == '<' && chunk[co+1] == '?' && chunk[co+2] == 'x' && chunk[co+3] == 'm' && chunk[co+4] == 'l') {
                        if (FindBytes(chunk, co, clusterSize, encNeedle) >= 0) {
                            int endPos = FindBytes(chunk, co, clusterSize, endNeedle);
                            if (endPos > co) {
                                int xmlLen = (endPos - co) + endNeedle.Length;
                                if (co + xmlLen < co + clusterSize && chunk[co + xmlLen] == '\r') xmlLen++;
                                if (co + xmlLen < co + clusterSize && chunk[co + xmlLen] == '\n') xmlLen++;
                                byte[] xmlData = new byte[xmlLen];
                                Buffer.BlockCopy(chunk, co, xmlData, 0, xmlLen);
                                string hKey = HashBytes(xmlData);
                                if (seenHashes != null && !seenHashes.Add(hKey)) { skippedDup++; continue; }
                                Directory.CreateDirectory(outDir);
                                string dst = Path.Combine(outDir, "carved_" + hKey + "_LINE_COCOS_PREF_KEY.xml");
                                File.WriteAllBytes(dst, xmlData);
                                carved++;
                            }
                        }
                    } else if (chunk[co] == '{' && FindBytes(chunk, co, clusterSize, jsonLfNeedle) >= 0 && FindBytes(chunk, co, clusterSize, jsonTokNeedle) >= 0) {
                        // Find closing brace of single-cluster JSON
                        int lastBrace = -1;
                        for (int k = co + clusterSize - 1; k > co; k--) {
                            if (chunk[k] == '}') { lastBrace = k; break; }
                        }
                        if (lastBrace > co) {
                            int jLen = (lastBrace - co) + 1;
                            byte[] jData = new byte[jLen];
                            Buffer.BlockCopy(chunk, co, jData, 0, jLen);
                            string hKey = HashBytes(jData);
                            if (seenHashes != null && !seenHashes.Add(hKey)) { skippedDup++; continue; }
                            Directory.CreateDirectory(outDir);
                            string dst = Path.Combine(outDir, "carved_" + hKey + ".json");
                            File.WriteAllBytes(dst, jData);
                            carved++;
                        }
                    }
                }
                if (scannedClusters >= nextReport) {
                    int pct = (int)((baseCl * 100) / Math.Max(1, totalClusters));
                    Console.WriteLine("  ... free-space scan " + pct + "% (carved=" + carved + ", dup_skipped=" + skippedDup + ")");
                    nextReport += 2500000;
                }
            }
            return new int[] { carved, skippedDup };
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
# [4/5] Direct NTFS $MFT deleted-record scan across NTFS drives
# ------------------------------------------------------------
$preTotal = $stats.temp_hit_xml + $stats.temp_other_xml + $stats.temp_json + $stats.recycle_files + $stats.shadow_files
$mftMatched = 0
$mftWiped = 0
$seenHashes = New-Object 'System.Collections.Generic.HashSet[string]'
$sysDrive = ($env:SystemDrive).TrimEnd(':')
if (-not $sysDrive) { $sysDrive = 'C' }

$ntfsDrives = @($sysDrive)
foreach ($d in ([IO.DriveInfo]::GetDrives() | Where-Object { $_.IsReady -and $_.DriveType -eq 'Fixed' -and $_.DriveFormat -eq 'NTFS' })) {
    $dl = $d.Name.Substring(0, 1)
    if ($ntfsDrives -notcontains $dl) { $ntfsDrives += $dl }
}

Write-Host '[4/5] NTFS $MFT deleted-file scan (full folder tree)...' -ForegroundColor White
if (-not $isAdmin) {
    Write-Host '  Skipped (not running as Administrator).' -ForegroundColor DarkGray
} elseif (-not $hasMft) {
    Write-Host '  Skipped (C# helper unavailable).' -ForegroundColor DarkGray
} elseif ($env:LEONARD_SKIP_MFT) {
    Write-Host '  Skipped (LEONARD_SKIP_MFT=1).' -ForegroundColor DarkGray
} else {
    foreach ($dl in $ntfsDrives) {
        Write-Host ('  Scanning ' + $dl + ':\ $MFT for deleted onefile/HIT XML & JSON records...') -ForegroundColor Cyan
        $mftOut = Join-Path $outRoot ('MFT_UNDELETE\' + $dl)
        $rArr = [LeonardMftScanner]::ScanMft($dl, $mftOut, $seenHashes)
        if ($rArr -and $rArr.Length -ge 4 -and $rArr[0] -ge 0) {
            $mftMatched += $rArr[1]
            $stats.mft_files += $rArr[2]
            $mftWiped += $rArr[3]
            Write-Host ('  Drive ' + $dl + ': records=' + $rArr[0] + ' | matched=' + $rArr[1] + ' | recovered=' + $rArr[2] + ' | overwritten/TRIMmed=' + $rArr[3]) -ForegroundColor Gray
        } else {
            Write-Host ('  Drive ' + $dl + ': MFT scan code ' + ($rArr -join ',')) -ForegroundColor Yellow
        }
    }
}

# ------------------------------------------------------------
# [5/5] Optional Deep Free-Space Cluster Carve (like 4DDiG)
# ------------------------------------------------------------
Write-Host '[5/5] Deep Free-Space Cluster Carve...' -ForegroundColor White
if ($isAdmin -and $hasMft -and -not $env:LEONARD_NO_CARVE) {
    $shouldAsk = ($stats.mft_files -eq 0 -and $stats.temp_hit_xml -eq 0) -or ($mftWiped -gt 0)
    if ($shouldAsk -or $env:LEONARD_FORCE_CARVE) {
        $freeGb = [LeonardMftScanner]::GetFreeGB($sysDrive)
        $ansCarve = if ($env:LEONARD_FORCE_CARVE) { 'Y' } else { Read-Host ('  Run Deep Free-Space XML/JSON Carve on ' + $sysDrive + ': (' + $freeGb + ' GB free)? [Y/N]') }
        if ($ansCarve -match '^[Yy]') {
            Write-Host ('  Carving unallocated clusters on ' + $sysDrive + ': (finds files whose MFT slots were reused)...') -ForegroundColor Cyan
            $carveOut = Join-Path $outRoot 'CARVED_XML'
            $cArr = [LeonardMftScanner]::CarveFreeClusters($sysDrive, $carveOut, $seenHashes)
            if ($cArr -and $cArr.Length -ge 2 -and $cArr[0] -ge 0) {
                $stats.carved_files = $cArr[0]
                Write-Host ('  Carved unique files: ' + $cArr[0] + ' (duplicates skipped: ' + $cArr[1] + ')') -ForegroundColor Green
            }
        }
    } else {
        Write-Host ('  Skipped (recovered ' + $stats.mft_files + ' intact files from $MFT with 0 wiped).') -ForegroundColor DarkGray
    }
} else {
    Write-Host '  Skipped.' -ForegroundColor DarkGray
}

# ------------------------------------------------------------
# Summary + RECOVERY_REPORT.txt
# ------------------------------------------------------------
$total = $preTotal + $stats.mft_files + $stats.carved_files
Write-Host ''
Write-Host '============================================================' -ForegroundColor Cyan
Write-Host ('  Temp HIT / COCOS XML : ' + $stats.temp_hit_xml) -ForegroundColor Green
Write-Host ('  Temp Other XML       : ' + $stats.temp_other_xml) -ForegroundColor Cyan
Write-Host ('  Temp JSON            : ' + $stats.temp_json) -ForegroundColor Cyan
Write-Host ('  Recycle Bin          : ' + $stats.recycle_files) -ForegroundColor Green
Write-Host ('  Shadow Copy (VSS)    : ' + $stats.shadow_files) -ForegroundColor Green
Write-Host ('  NTFS $MFT Undelete   : ' + $stats.mft_files) -ForegroundColor Green
Write-Host ('  Raw Cluster Carve    : ' + $stats.carved_files) -ForegroundColor Green
Write-Host '============================================================' -ForegroundColor Cyan

if ($total -gt 0) {
    $reportPath = Join-Path $outRoot 'RECOVERY_REPORT.txt'
    $rep = New-Object System.Collections.Generic.List[string]
    $rep.Add(('LEONARD Recovery Report - ' + (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')))
    $rep.Add(('Total recovered: ' + $total))
    $rep.Add(('MFT matched=' + $mftMatched + ', recovered=' + $stats.mft_files + ', wiped/TRIMmed=' + $mftWiped))
    $rep.Add('')
    $dirs = Get-ChildItem -LiteralPath $outRoot -Recurse -File -ErrorAction SilentlyContinue | Group-Object DirectoryName | Sort-Object Count -Descending
    foreach ($g in $dirs) {
        $rep.Add(($g.Count.ToString().PadLeft(6) + '  ' + $g.Name))
    }
    [IO.File]::WriteAllLines($reportPath, $rep, [Text.Encoding]::UTF8)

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
}
