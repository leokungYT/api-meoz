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
$cpuCount = [Environment]::ProcessorCount

Write-Host '============================================================' -ForegroundColor Cyan
Write-Host '  LEONARD HIT Recovery Tool (MAX Multi-Core + MFT/USN + Raw)' -ForegroundColor Cyan
Write-Host ('  Output : ' + $outRoot)
Write-Host ('  CPU    : ' + $cpuCount + ' logical cores | Admin: ' + $(if ($isAdmin) { 'YES' } else { 'NO (Run as admin!)' }))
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
    logfile_files  = 0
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
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Threading.Tasks;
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

    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool DeviceIoControl(
        SafeFileHandle hDevice, uint dwIoControlCode,
        byte[] lpInBuffer, int nInBufferSize,
        byte[] lpOutBuffer, int nOutBufferSize,
        out int lpBytesReturned, IntPtr lpOverlapped);

    class DirNode {
        public long ParentRef;
        public ushort ParentSeq;
        public ushort Seq;
        public string Name;
        public bool IsActive;
    }

    class FileCandidate {
        public long RecIdx;
        public long ParentRef;
        public ushort ParentSeq;
        public string Name;
        public bool IsRes;
        public byte[] ResData;
        public long NrSize;
        public List<long[]> NrRuns;
    }

    class CarvedItem {
        public bool IsJson;
        public byte[] Data;
        public string AccName;
        public bool RepairedHeader;
    }

    static readonly byte[] XML_HDR = Encoding.ASCII.GetBytes("<?xml version='1.0'");
    static readonly byte[] XML_HDR2 = Encoding.ASCII.GetBytes("<?xml version=\"1.0\"");
    static readonly byte[] MAP_OPEN = Encoding.ASCII.GetBytes("<map>");
    static readonly byte[] ENC_NEEDLE = Encoding.ASCII.GetBytes("_ENC_LF_AC_KEY");
    static readonly byte[] ENC_ATTR = Encoding.ASCII.GetBytes("name=\"_ENC_LF_AC_KEY\">");
    static readonly byte[] DEV_ATTR = Encoding.ASCII.GetBytes("name=\"_DEVICE_UUID_KEY\">");
    static readonly byte[] END_MAP = Encoding.ASCII.GetBytes("</map>");
    static readonly byte[] JSON_TOK = Encoding.ASCII.GetBytes("\"refresh_user_token\"");
    static readonly byte[] JSON_LF = Encoding.ASCII.GetBytes("\"LF_AC\":");
    static readonly byte[] JSON_NAME = Encoding.ASCII.GetBytes("\"name\":");
    static readonly byte[] XML_PROLOG = Encoding.ASCII.GetBytes("<?xml version='1.0' encoding='utf-8' standalone='yes' ?>\n<map>\n    <string ");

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

    static int SeekReadPartial(SafeFileHandle h, long offset, byte[] buf, int count) {
        long np;
        if (!SetFilePointerEx(h, offset, out np, 0)) return 0;
        int total = 0;
        while (total < count) {
            byte[] tmp = (total == 0) ? buf : new byte[count - total];
            uint rd = 0;
            if (!ReadFile(h, tmp, (uint)(count - total), out rd, IntPtr.Zero) || rd == 0) break;
            if (total > 0) Buffer.BlockCopy(tmp, 0, buf, total, (int)rd);
            total += (int)rd;
        }
        return total;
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

    static int FindBytes(byte[] hay, int start, int endLim, byte[] needle) {
        int lim = Math.Min(hay.Length, endLim) - needle.Length;
        if (start < 0 || start > lim) return -1;
        byte first = needle[0];
        int nLen = needle.Length;
        for (int i = start; i <= lim; i++) {
            if (hay[i] != first) continue;
            bool ok = true;
            for (int j = 1; j < nLen; j++) {
                if (hay[i + j] != needle[j]) { ok = false; break; }
            }
            if (ok) return i;
        }
        return -1;
    }

    static int FindBytesLen(byte[] hay, int start, int len, byte[] needle) {
        return FindBytes(hay, start, start + len, needle);
    }

    static string SanitizePart(string s) {
        if (string.IsNullOrEmpty(s)) return "_";
        foreach (char c in Path.GetInvalidFileNameChars()) s = s.Replace(c, '_');
        return s.Trim();
    }

    static void ReadUsnJournalIoctl(
        SafeFileHandle h,
        Dictionary<ulong, DirNode> usnExactMap, Dictionary<long, DirNode> usnLastMap) {
        byte[] qOut = new byte[64];
        int ret;
        if (!DeviceIoControl(h, 0x000900f4u, null, 0, qOut, qOut.Length, out ret, IntPtr.Zero)) {
            return;
        }
        ulong journalId = BitConverter.ToUInt64(qOut, 0);
        long firstUsn = BitConverter.ToInt64(qOut, 8);
        long nextUsn = BitConverter.ToInt64(qOut, 16);

        byte[] rIn = new byte[44];
        byte[] rOut = new byte[1024 * 1024];
        long curUsn = firstUsn;
        int guard = 0;
        while (curUsn < nextUsn && guard < 2048) {
            guard++;
            Buffer.BlockCopy(BitConverter.GetBytes(curUsn), 0, rIn, 0, 8);
            Buffer.BlockCopy(BitConverter.GetBytes(0xFFFFFFFFu), 0, rIn, 8, 4);
            Buffer.BlockCopy(BitConverter.GetBytes(journalId), 0, rIn, 32, 8);
            Buffer.BlockCopy(BitConverter.GetBytes((ushort)2), 0, rIn, 40, 2);
            Buffer.BlockCopy(BitConverter.GetBytes((ushort)3), 0, rIn, 42, 2);
            if (!DeviceIoControl(h, 0x000900bbu, rIn, 44, rOut, rOut.Length, out ret, IntPtr.Zero)) {
                break;
            }
            if (ret <= 8) break;
            long nextStart = BitConverter.ToInt64(rOut, 0);
            int p = 8;
            while (p + 60 <= ret) {
                uint rlen = BitConverter.ToUInt32(rOut, p);
                if (rlen < 60 || p + rlen > ret) break;
                ushort maj = BitConverter.ToUInt16(rOut, p + 4);
                if (maj == 2 || maj == 3) {
                    ulong fRefFull = BitConverter.ToUInt64(rOut, p + 8);
                    ulong pRefFull = BitConverter.ToUInt64(rOut, p + (maj == 2 ? 16 : 24));
                    long fIdx = (long)(fRefFull & 0x0000FFFFFFFFFFFFUL);
                    ushort fSeq = (ushort)((fRefFull >> 48) & 0xFFFF);
                    long pIdx = (long)(pRefFull & 0x0000FFFFFFFFFFFFUL);
                    ushort pSeq = (ushort)((pRefFull >> 48) & 0xFFFF);
                    uint attrs = BitConverter.ToUInt32(rOut, p + (maj == 2 ? 52 : 68));
                    int fnLen = BitConverter.ToUInt16(rOut, p + (maj == 2 ? 56 : 72));
                    int fnOff = BitConverter.ToUInt16(rOut, p + (maj == 2 ? 58 : 74));
                    if ((attrs & 0x10) != 0 && fnLen > 0 && fnOff + fnLen <= rlen) {
                        string fn = Encoding.Unicode.GetString(rOut, p + fnOff, fnLen);
                        var dn = new DirNode {
                            ParentRef = pIdx,
                            ParentSeq = pSeq,
                            Seq = fSeq,
                            Name = fn,
                            IsActive = false
                        };
                        usnExactMap[fRefFull] = dn;
                        usnLastMap[fIdx] = dn;
                    }
                }
                p += (int)rlen;
            }
            if (nextStart <= curUsn) break;
            curUsn = nextStart;
        }
    }

    static string BuildRelFolder(
        Dictionary<long, DirNode> dirMap,
        Dictionary<ulong, DirNode> usnExactMap,
        Dictionary<long, DirNode> usnLastMap,
        long parentRef, ushort parentSeq) {
        var parts = new List<string>();
        var seen = new HashSet<long>();
        long cur = parentRef;
        ushort curSeq = parentSeq;
        bool hasKnownAnchor = false;
        while (cur >= 0 && seen.Add(cur) && parts.Count < 16) {
            DirNode node = null;
            DirNode mftNode = null;
            dirMap.TryGetValue(cur, out mftNode);
            bool mftSeqOk = false;
            if (mftNode != null && curSeq > 0) {
                if (mftNode.IsActive && mftNode.Seq == curSeq) mftSeqOk = true;
                else if (!mftNode.IsActive && (mftNode.Seq == curSeq || mftNode.Seq == (ushort)(curSeq + 1))) mftSeqOk = true;
            } else if (mftNode != null) {
                mftSeqOk = true;
            }

            if (mftSeqOk) {
                node = mftNode;
            } else {
                ulong key = ((ulong)curSeq << 48) | ((ulong)cur & 0x0000FFFFFFFFFFFFUL);
                if (curSeq > 0 && usnExactMap != null && usnExactMap.TryGetValue(key, out node)) {
                } else if (usnLastMap != null && usnLastMap.TryGetValue(cur, out node)) {
                } else if (mftNode != null) {
                    node = mftNode;
                }
            }
            if (node == null) break;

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
            curSeq = node.ParentSeq;
            cur = node.ParentRef;
        }
        parts.Reverse();
        if (parts.Count > 1 && parts[0].Equals("Temp", StringComparison.OrdinalIgnoreCase)) {
            parts.RemoveAt(0);
        }
        if (parts.Count == 0) return hasKnownAnchor ? "" : "_ORPHAN";
        return string.Join(@"\", parts);
    }

    public static string HashBytes(byte[] data) {
        using (var sha = SHA256.Create()) {
            byte[] h = sha.ComputeHash(data);
            var sb = new StringBuilder(16);
            for (int i = 0; i < 8; i++) sb.Append(h[i].ToString("x2"));
            return sb.ToString();
        }
    }

    static string ExtractXmlTag(byte[] xmlData) {
        try {
            string txt = Encoding.UTF8.GetString(xmlData);
            string ut = "UNK";
            int iUt = txt.IndexOf("name=\"_LF_UT_KEY\">", StringComparison.Ordinal);
            if (iUt >= 0) {
                iUt += 18;
                int eUt = txt.IndexOf("</string>", iUt, StringComparison.Ordinal);
                if (eUt > iUt && eUt - iUt <= 16) ut = SanitizePart(txt.Substring(iUt, eUt - iUt));
            }
            string dev = "";
            int iDev = txt.IndexOf("name=\"_DEVICE_UUID_KEY\">", StringComparison.Ordinal);
            if (iDev >= 0) {
                iDev += 24;
                int eDev = txt.IndexOf("</string>", iDev, StringComparison.Ordinal);
                if (eDev > iDev && eDev - iDev <= 48) dev = SanitizePart(txt.Substring(iDev, Math.Min(8, eDev - iDev)));
            }
            return string.IsNullOrEmpty(dev) ? ut : (ut + "_" + dev);
        } catch { return "XML"; }
    }

    static bool IsBase64StartChar(byte b) {
        return (b >= 'A' && b <= 'Z') || (b >= 'a' && b <= 'z') || (b >= '0' && b <= '9') || b == '+' || b == '/';
    }

    static List<CarvedItem> ScanSliceParallel(byte[] buf, int sliceStart, int sliceEnd, int totalValidLen) {
        var found = new List<CarvedItem>();

        // 1) Scan directly for name="_ENC_LF_AC_KEY"> (catches intact XMLs AND clipped-header XMLs!)
        int scanPos = sliceStart;
        while (scanPos < sliceEnd) {
            int encPos = FindBytes(buf, scanPos, sliceEnd + ENC_ATTR.Length, ENC_ATTR);
            if (encPos < 0 || encPos >= sliceEnd) break;

            int valStart = encPos + ENC_ATTR.Length;
            if (valStart + 64 >= totalValidLen || !IsBase64StartChar(buf[valStart])) {
                scanPos = encPos + ENC_ATTR.Length;
                continue;
            }

            int fwdLim = Math.Min(totalValidLen, encPos + 2048);
            int endPos = FindBytes(buf, valStart, fwdLim, END_MAP);
            int devPos = (endPos > valStart) ? FindBytes(buf, valStart, endPos, DEV_ATTR) : -1;
            if (endPos > valStart && devPos > valStart) {
                int backMin = Math.Max(0, encPos - 256);
                int hdrPos = FindBytes(buf, backMin, encPos, XML_HDR);
                if (hdrPos < 0) hdrPos = FindBytes(buf, backMin, encPos, XML_HDR2);
                if (hdrPos < 0) hdrPos = FindBytes(buf, backMin, encPos, MAP_OPEN);

                int tailLen = END_MAP.Length;
                if (endPos + tailLen < totalValidLen && buf[endPos + tailLen] == '\r') tailLen++;
                if (endPos + tailLen < totalValidLen && buf[endPos + tailLen] == '\n') tailLen++;

                if (hdrPos >= 0) {
                    int xmlLen = (endPos - hdrPos) + tailLen;
                    byte[] xmlData = new byte[xmlLen];
                    Buffer.BlockCopy(buf, hdrPos, xmlData, 0, xmlLen);
                    found.Add(new CarvedItem { IsJson = false, Data = xmlData, RepairedHeader = false });
                } else {
                    // Header clipped/overwritten, but _ENC_LF_AC_KEY + _DEVICE_UUID_KEY intact: rebuild valid XML!
                    int bodyLen = (endPos - encPos) + tailLen;
                    byte[] xmlData = new byte[XML_PROLOG.Length + bodyLen];
                    Buffer.BlockCopy(XML_PROLOG, 0, xmlData, 0, XML_PROLOG.Length);
                    Buffer.BlockCopy(buf, encPos, xmlData, XML_PROLOG.Length, bodyLen);
                    found.Add(new CarvedItem { IsJson = false, Data = xmlData, RepairedHeader = true });
                }
                scanPos = endPos + tailLen;
                continue;
            }
            scanPos = encPos + ENC_ATTR.Length;
        }

        // 2) Scan directly for "LF_AC": inside account JSONs (handles up to 8KB HIT JSONs)
        scanPos = sliceStart;
        while (scanPos < sliceEnd) {
            int lfPos = FindBytes(buf, scanPos, sliceEnd + JSON_LF.Length, JSON_LF);
            if (lfPos < 0 || lfPos >= sliceEnd) break;

            // Quick reject: ensure LF_AC value looks like a real string token (> 40 chars, not empty "" or code)
            int qCheck = FindBytes(buf, lfPos + JSON_LF.Length, Math.Min(totalValidLen, lfPos + 32), new byte[] { (byte)'"' });
            if (qCheck < 0 || qCheck + 45 >= totalValidLen || buf[qCheck + 1] == '"' || buf[qCheck + 1] == ' ') {
                scanPos = lfPos + JSON_LF.Length;
                continue;
            }

            int backStart = Math.Max(0, lfPos - 512);
            int namePos = FindBytes(buf, backStart, lfPos, JSON_NAME);
            if (namePos >= 0) {
                int openBrace = -1;
                for (int k = namePos; k >= Math.Max(0, namePos - 32); k--) {
                    if (buf[k] == '{') { openBrace = k; break; }
                }
                if (openBrace >= 0) {
                    int fwdLim = Math.Min(totalValidLen, openBrace + 8192);
                    int depth = 0;
                    bool inStr = false;
                    bool esc = false;
                    int closeBrace = -1;
                    for (int k = openBrace; k < fwdLim; k++) {
                        byte ch = buf[k];
                        if (inStr) {
                            if (esc) { esc = false; }
                            else if (ch == '\\') { esc = true; }
                            else if (ch == '"') { inStr = false; }
                        } else {
                            if (ch == '"') { inStr = true; }
                            else if (ch == '{') { depth++; }
                            else if (ch == '}') {
                                depth--;
                                if (depth == 0) { closeBrace = k; break; }
                            }
                        }
                    }
                    if (closeBrace > lfPos) {
                        int jLen = (closeBrace - openBrace) + 1;
                        byte[] jData = new byte[jLen];
                        Buffer.BlockCopy(buf, openBrace, jData, 0, jLen);
                        if (FindBytesLen(jData, 0, jLen, JSON_TOK) >= 0 || FindBytesLen(jData, 0, jLen, Encoding.ASCII.GetBytes("\"user_key\"")) >= 0) {
                            string accNm = "";
                            try {
                                string head = Encoding.UTF8.GetString(jData, 0, Math.Min(256, jLen));
                                int q1 = head.IndexOf("\"name\":", StringComparison.Ordinal);
                                if (q1 >= 0) {
                                    int q2 = head.IndexOf('"', q1 + 7);
                                    int q3 = (q2 >= 0) ? head.IndexOf('"', q2 + 1) : -1;
                                    if (q3 > q2 && q3 - q2 <= 64) accNm = SanitizePart(head.Substring(q2 + 1, q3 - q2 - 1));
                                }
                            } catch {}
                            found.Add(new CarvedItem { IsJson = true, Data = jData, AccName = accNm });
                            scanPos = closeBrace + 1;
                            continue;
                        }
                    }
                }
            }
            scanPos = lfPos + JSON_LF.Length;
        }

        return found;
    }

    static int CarveBufferParallel(
        byte[] buf, int coreLen, int totalValidLen,
        string outDir, string prefix, HashSet<string> seenHashes, ref int skippedDup) {
        if (coreLen <= 0) return 0;
        int nThreads = Math.Max(1, Math.Min(Environment.ProcessorCount, 32));
        int sliceSize = Math.Max(262144, (coreLen + nThreads - 1) / nThreads);
        int numSlices = (coreLen + sliceSize - 1) / sliceSize;
        var bag = new ConcurrentBag<List<CarvedItem>>();

        Parallel.For(0, numSlices, s => {
            int sStart = s * sliceSize;
            int sEnd = Math.Min(coreLen, sStart + sliceSize);
            if (sStart < sEnd) {
                var items = ScanSliceParallel(buf, sStart, sEnd, totalValidLen);
                if (items.Count > 0) bag.Add(items);
            }
        });

        int carved = 0;
        foreach (var list in bag) {
            foreach (var it in list) {
                string hKey = HashBytes(it.Data);
                if (seenHashes != null && !seenHashes.Add(hKey)) {
                    skippedDup++;
                    continue;
                }
                Directory.CreateDirectory(outDir);
                if (it.IsJson) {
                    string fn = string.IsNullOrEmpty(it.AccName)
                        ? (prefix + "_" + hKey + ".json")
                        : (prefix + "_" + it.AccName + "_" + hKey + ".json");
                    File.WriteAllBytes(Path.Combine(outDir, fn), it.Data);
                } else {
                    string tag = ExtractXmlTag(it.Data);
                    string pfx = it.RepairedHeader ? (prefix + "_rep") : prefix;
                    string dst = Path.Combine(outDir, pfx + "_" + tag + "_" + hKey + "_LINE_COCOS_PREF_KEY.xml");
                    File.WriteAllBytes(dst, it.Data);
                }
                carved++;
            }
        }
        return carved;
    }

    public static int[] ScanMftAndSystem(
        string driveLetter, string mftOutDir, string logOutDir,
        HashSet<string> seenHashes) {
        string vol = @"\\.\" + driveLetter.TrimEnd(':') + ":";
        using (var h = CreateFile(vol, 0x80000000u, 7u, IntPtr.Zero, 3u, 0u, IntPtr.Zero)) {
            if (h.IsInvalid) return new int[] { -1, Marshal.GetLastWin32Error(), 0, 0, 0 };
            byte[] boot = new byte[512];
            if (!SeekRead(h, 0, boot, 512)) return new int[] { -2, 0, 0, 0, 0 };
            if (Encoding.ASCII.GetString(boot, 3, 4) != "NTFS") return new int[] { -3, 0, 0, 0, 0 };
            int bps = BitConverter.ToUInt16(boot, 11);
            int spc = boot[13];
            int clusterSize = bps * spc;
            long mftLcn = BitConverter.ToInt64(boot, 48);
            sbyte cpm = (sbyte)boot[64];
            int recSize = (cpm < 0) ? (1 << (-cpm)) : (cpm * clusterSize);

            byte[] rec0 = new byte[recSize];
            if (!SeekRead(h, mftLcn * clusterSize, rec0, recSize) || !ApplyFixup(rec0, 0, recSize))
                return new int[] { -4, 0, 0, 0, 0 };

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
            if (mftRuns == null) return new int[] { -5, 0, 0, 0, 0 };

            long totalRecsEst = mftTotalBytes / recSize;
            int chunkBytes = 8 * 1024 * 1024;
            byte[] chunk = new byte[chunkBytes];
            long recIdx = 0;

            var dirMap = new Dictionary<long, DirNode>(65536);
            var candidates = new List<FileCandidate>();
            List<long[]> logFileRuns = null;
            long logFileSize = 0;
            int logRecovered = 0;
            int logDup = 0;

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
                        ushort recSeq = BitConverter.ToUInt16(chunk, baseOff + 16);
                        int flags = BitConverter.ToUInt16(chunk, baseOff + 22);
                        bool isActive = (flags & 1) != 0;
                        bool isDir = (flags & 2) != 0;
                        if (!ApplyFixup(chunk, baseOff, recSize)) { recIdx++; continue; }

                        string bestName = "";
                        long bestParent = -1;
                        ushort bestParentSeq = 0;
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
                                    ulong pRaw = BitConverter.ToUInt64(chunk, baseOff + aOff + vo);
                                    long pRef = (long)(pRaw & 0x0000FFFFFFFFFFFFUL);
                                    ushort pSeq = (ushort)((pRaw >> 48) & 0xFFFF);
                                    int fnLen = chunk[baseOff + aOff + vo + 64];
                                    byte ns = chunk[baseOff + aOff + vo + 65];
                                    string nm = Encoding.Unicode.GetString(chunk, baseOff + aOff + vo + 66, fnLen * 2);
                                    if (ns != 2 || bestName.Length == 0) {
                                        bestName = nm;
                                        bestParent = pRef;
                                        bestParentSeq = pSeq;
                                    }
                                }
                            } else if (!isDir && at == 0x80u && nLenAttr == 0) {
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

                        if (recIdx == 2 && nrRuns != null) {
                            logFileRuns = nrRuns;
                            logFileSize = nrSize;
                        }

                        if (isDir) {
                            if (bestName.Length > 0) {
                                dirMap[recIdx] = new DirNode {
                                    ParentRef = bestParent,
                                    ParentSeq = bestParentSeq,
                                    Seq = recSeq,
                                    Name = bestName,
                                    IsActive = isActive
                                };
                            }
                        } else if (!isActive) {
                            bool nameCocos = bestName.IndexOf("LINE_COCOS_PREF_KEY", StringComparison.OrdinalIgnoreCase) >= 0 &&
                                             bestName.EndsWith(".xml", StringComparison.OrdinalIgnoreCase);
                            bool resHit = isRes && resLen > 0 && resLen <= recSize && (
                                FindBytesLen(chunk, resOff, resLen, ENC_NEEDLE) >= 0 ||
                                FindBytesLen(chunk, resOff, resLen, JSON_TOK) >= 0 ||
                                FindBytesLen(chunk, resOff, resLen, JSON_LF) >= 0);
                            bool nrAccountCandidate = !isRes && nrRuns != null && nrRuns.Count > 0 && nrSize <= 131072 && (
                                bestName.EndsWith(".xml", StringComparison.OrdinalIgnoreCase) ||
                                (bestName.EndsWith(".json", StringComparison.OrdinalIgnoreCase) && nrSize <= 32768));

                            if (nameCocos || resHit || nrAccountCandidate) {
                                byte[] rBytes = null;
                                if (resHit) {
                                    rBytes = new byte[resLen];
                                    Buffer.BlockCopy(chunk, resOff, rBytes, 0, resLen);
                                }
                                candidates.Add(new FileCandidate {
                                    RecIdx = recIdx,
                                    ParentRef = bestParent,
                                    ParentSeq = bestParentSeq,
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

            var usnExactMap = new Dictionary<ulong, DirNode>();
            var usnLastMap = new Dictionary<long, DirNode>();
            ReadUsnJournalIoctl(h, usnExactMap, usnLastMap);
            if (usnLastMap.Count > 0) {
                Console.WriteLine("  ... loaded " + usnLastMap.Count + " historical folder entries from $UsnJrnl");
            }

            int matched = 0, recovered = 0, wiped = 0;
            foreach (var fc in candidates) {
                string relDir = BuildRelFolder(dirMap, usnExactMap, usnLastMap, fc.ParentRef, fc.ParentSeq);
                if (relDir.IndexOf("$Recycle.Bin", StringComparison.OrdinalIgnoreCase) >= 0) continue;

                bool inAccountTree = relDir.IndexOf("onefile_", StringComparison.OrdinalIgnoreCase) >= 0 ||
                                     relDir.IndexOf("lgrgs_api", StringComparison.OrdinalIgnoreCase) >= 0 ||
                                     relDir.IndexOf(@"\HIT", StringComparison.OrdinalIgnoreCase) >= 0 ||
                                     relDir.Equals("HIT", StringComparison.OrdinalIgnoreCase);
                bool nameCocos = fc.Name.IndexOf("LINE_COCOS_PREF_KEY", StringComparison.OrdinalIgnoreCase) >= 0 &&
                                 fc.Name.EndsWith(".xml", StringComparison.OrdinalIgnoreCase);
                bool resHasPayload = fc.ResData != null && (
                    FindBytesLen(fc.ResData, 0, fc.ResData.Length, ENC_NEEDLE) >= 0 ||
                    FindBytesLen(fc.ResData, 0, fc.ResData.Length, JSON_TOK) >= 0 ||
                    FindBytesLen(fc.ResData, 0, fc.ResData.Length, JSON_LF) >= 0);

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
                        if (!isJson && FindBytesLen(tmp, 0, useLen, ENC_NEEDLE) >= 0 &&
                            (FindBytesLen(tmp, 0, useLen, XML_HDR) >= 0 || FindBytesLen(tmp, 0, useLen, XML_HDR2) >= 0)) {
                            if (fc.NrSize == 0) {
                                int endPos = FindBytesLen(tmp, 0, useLen, END_MAP);
                                if (endPos > 0) useLen = Math.Min(useLen, endPos + END_MAP.Length);
                            }
                            fileData = new byte[useLen];
                            Buffer.BlockCopy(tmp, 0, fileData, 0, useLen);
                        } else if (isJson && (FindBytesLen(tmp, 0, useLen, JSON_TOK) >= 0 || FindBytesLen(tmp, 0, useLen, JSON_LF) >= 0)) {
                            fileData = new byte[useLen];
                            Buffer.BlockCopy(tmp, 0, fileData, 0, useLen);
                        }
                    }
                }

                if (fileData != null) {
                    if (seenHashes != null) seenHashes.Add(HashBytes(fileData));
                    string targetDir = Path.Combine(mftOutDir, relDir);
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

            if (logFileRuns != null && logFileSize > 0 && logFileSize <= 256L * 1024 * 1024 && !string.IsNullOrEmpty(logOutDir)) {
                int logChunkBytes = 8 * 1024 * 1024;
                byte[] logBuf = new byte[logChunkBytes + 8192];
                long doneLog = 0;
                foreach (var run in logFileRuns) {
                    if (run[0] < 0) { doneLog += run[1] * clusterSize; continue; }
                    long rBytes = run[1] * clusterSize;
                    long off = 0;
                    while (off < rBytes && doneLog < logFileSize) {
                        int toRead = (int)Math.Min(logChunkBytes, Math.Min(rBytes - off, logFileSize - doneLog));
                        if (toRead <= 0) break;
                        if (!SeekRead(h, run[0] * clusterSize + off, logBuf, toRead)) break;
                        logRecovered += CarveBufferParallel(logBuf, toRead, toRead, logOutDir, "logfile", seenHashes, ref logDup);
                        off += toRead;
                        doneLog += toRead;
                    }
                }
            }

            return new int[] { (int)Math.Min(recIdx, int.MaxValue), matched, recovered, wiped, logRecovered };
        }
    }

    public static long GetVolumeGB(string driveLetter) {
        try {
            var di = new DriveInfo(driveLetter);
            return di.TotalSize / (1024L * 1024L * 1024L);
        } catch { return 0; }
    }

    public static long GetFreeGB(string driveLetter) {
        try {
            var di = new DriveInfo(driveLetter);
            return di.AvailableFreeSpace / (1024L * 1024L * 1024L);
        } catch { return 0; }
    }

    public static int[] CarveVolumeMaxParallel(string driveLetter, string outDir, HashSet<string> seenHashes, bool fullAllSectors) {
        string vol = @"\\.\" + driveLetter.TrimEnd(':') + ":";
        using (var h = CreateFile(vol, 0x80000000u, 7u, IntPtr.Zero, 3u, 0x08000000u /* FILE_FLAG_SEQUENTIAL_SCAN */, IntPtr.Zero)) {
            if (h.IsInvalid) return new int[] { -1, Marshal.GetLastWin32Error() };
            byte[] boot = new byte[512];
            if (!SeekRead(h, 0, boot, 512)) return new int[] { -2, 0 };
            if (Encoding.ASCII.GetString(boot, 3, 4) != "NTFS") return new int[] { -3, 0 };
            int bps = BitConverter.ToUInt16(boot, 11);
            int spc = boot[13];
            int clusterSize = bps * spc;
            long totalClusters = BitConverter.ToInt64(boot, 40) / spc;
            long totalVolumeBytes = totalClusters * clusterSize;

            byte[] bmp = null;
            if (!fullAllSectors) {
                long mftLcn = BitConverter.ToInt64(boot, 48);
                sbyte cpm = (sbyte)boot[64];
                int recSize = (cpm < 0) ? (1 << (-cpm)) : (cpm * clusterSize);
                byte[] rec6 = new byte[recSize];
                if (SeekRead(h, mftLcn * clusterSize + 6L * recSize, rec6, recSize) && ApplyFixup(rec6, 0, recSize)) {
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
                    if (bmpRuns != null) {
                        bmp = new byte[(int)((bmpSize + clusterSize - 1) / clusterSize) * clusterSize];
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
                    }
                }
            }

            // 32 MB double-buffered sequential reader + parallel CPU workers across all cores
            int chunkBytes = 32 * 1024 * 1024;
            int overlap = 8192;
            byte[] bufA = new byte[chunkBytes + overlap];
            byte[] bufB = new byte[chunkBytes + overlap];
            byte[] tail = new byte[overlap];
            int tailLen = 0;

            int carved = 0, skippedDup = 0;
            long pos = 0;
            int nextPct = 5;
            var sw = System.Diagnostics.Stopwatch.StartNew();

            while (pos < totalVolumeBytes) {
                int toRead = (int)Math.Min(chunkBytes, totalVolumeBytes - pos);

                // In free-space-only mode, skip entire 32 MB block if all clusters are allocated
                if (!fullAllSectors && bmp != null) {
                    long baseCl = pos / clusterSize;
                    int clCnt = toRead / clusterSize;
                    bool anyFree = false;
                    long bStart = baseCl >> 3;
                    long bEnd = (baseCl + clCnt + 7) >> 3;
                    for (long b = bStart; b < bEnd && b < bmp.Length; b++) {
                        if (bmp[b] != 0xFF) { anyFree = true; break; }
                    }
                    if (!anyFree) {
                        pos += toRead;
                        tailLen = 0;
                        continue;
                    }
                }

                // Read next 32 MB block into bufA (placed after overlap tail from previous block)
                if (tailLen > 0) Buffer.BlockCopy(tail, 0, bufA, 0, tailLen);
                byte[] ioTmp = new byte[toRead];
                int rd = SeekReadPartial(h, pos, ioTmp, toRead);
                if (rd <= 0) break;
                Buffer.BlockCopy(ioTmp, 0, bufA, tailLen, rd);

                int totalValid = tailLen + rd;
                // Only scan coreLen = totalValid - overlap (except at very end of volume) so overlapping tail is scanned cleanly next block
                int nextTailLen = (pos + rd < totalVolumeBytes) ? Math.Min(overlap, totalValid) : 0;
                int coreLen = totalValid - nextTailLen;
                if (nextTailLen > 0) {
                    Buffer.BlockCopy(bufA, totalValid - nextTailLen, tail, 0, nextTailLen);
                }

                carved += CarveBufferParallel(bufA, coreLen, totalValid, outDir, fullAllSectors ? "max" : "carved", seenHashes, ref skippedDup);

                tailLen = nextTailLen;
                pos += rd;

                int pct = (int)((pos * 100) / Math.Max(1, totalVolumeBytes));
                if (pct >= nextPct || pos >= totalVolumeBytes) {
                    double sec = Math.Max(0.1, sw.Elapsed.TotalSeconds);
                    double mbps = (pos / (1024.0 * 1024.0)) / sec;
                    Console.WriteLine(string.Format("  ... {0} scan {1}% ({2:0} MB/s | new={3}, dup_skipped={4})",
                        fullAllSectors ? "MAX ALL-SECTORS" : "free-space", pct, mbps, carved, skippedDup));
                    nextPct = pct + 5;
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
# Pre-seed seenHashes from any existing files in Desktop\RECOVERED_HIT
# ------------------------------------------------------------
$seenHashes = New-Object 'System.Collections.Generic.HashSet[string]'
if ($hasMft -and (Test-Path -LiteralPath $outRoot)) {
    foreach ($ef in (Get-ChildItem -LiteralPath $outRoot -Recurse -File -ErrorAction SilentlyContinue)) {
        if ($ef.Extension -in @('.xml', '.json')) {
            try {
                $b = [IO.File]::ReadAllBytes($ef.FullName)
                [void]$seenHashes.Add([LeonardMftScanner]::HashBytes($b))
            } catch {}
        }
    }
}

# ------------------------------------------------------------
# [4/5] Direct NTFS $MFT + $UsnJrnl + $LogFile scan
# ------------------------------------------------------------
$preTotal = $stats.temp_hit_xml + $stats.temp_other_xml + $stats.temp_json + $stats.recycle_files + $stats.shadow_files
$mftMatched = 0
$mftWiped = 0
$sysDrive = ($env:SystemDrive).TrimEnd(':')
if (-not $sysDrive) { $sysDrive = 'C' }

$ntfsDrives = @($sysDrive)
foreach ($d in ([IO.DriveInfo]::GetDrives() | Where-Object { $_.IsReady -and $_.DriveType -eq 'Fixed' -and $_.DriveFormat -eq 'NTFS' })) {
    $dl = $d.Name.Substring(0, 1)
    if ($ntfsDrives -notcontains $dl) { $ntfsDrives += $dl }
}

Write-Host '[4/5] NTFS $MFT + $UsnJrnl + $LogFile scan...' -ForegroundColor White
if (-not $isAdmin) {
    Write-Host '  Skipped (not running as Administrator).' -ForegroundColor DarkGray
} elseif (-not $hasMft) {
    Write-Host '  Skipped (C# helper unavailable).' -ForegroundColor DarkGray
} elseif ($env:LEONARD_SKIP_MFT) {
    Write-Host '  Skipped (LEONARD_SKIP_MFT=1).' -ForegroundColor DarkGray
} else {
    foreach ($dl in $ntfsDrives) {
        Write-Host ('  Scanning ' + $dl + ':\ $MFT, $UsnJrnl & $LogFile...') -ForegroundColor Cyan
        $mftOut = Join-Path $outRoot ('MFT_UNDELETE\' + $dl)
        $logOut = Join-Path $outRoot 'LOGFILE_CARVED'
        $rArr = [LeonardMftScanner]::ScanMftAndSystem($dl, $mftOut, $logOut, $seenHashes)
        if ($rArr -and $rArr.Length -ge 5 -and $rArr[0] -ge 0) {
            $mftMatched += $rArr[1]
            $stats.mft_files += $rArr[2]
            $mftWiped += $rArr[3]
            $stats.logfile_files += $rArr[4]
            Write-Host ('  Drive ' + $dl + ': MFT=' + $rArr[0] + ' | matched=' + $rArr[1] + ' | recovered=' + $rArr[2] + ' | TRIMmed/overwritten=' + $rArr[3] + ' | $LogFile=' + $rArr[4]) -ForegroundColor Gray
        } else {
            Write-Host ('  Drive ' + $dl + ': MFT scan code ' + ($rArr -join ',')) -ForegroundColor Yellow
        }
    }
}

# ------------------------------------------------------------
# [5/5] MAX Multi-Core Raw Volume Carve (32 MB buffer x All Cores)
# ------------------------------------------------------------
Write-Host '[5/5] MAX Multi-Core Raw Volume Carve...' -ForegroundColor White
if ($isAdmin -and $hasMft -and -not $env:LEONARD_NO_CARVE) {
    $freeGb = [LeonardMftScanner]::GetFreeGB($sysDrive)
    $totGb = [LeonardMftScanner]::GetVolumeGB($sysDrive)
    Write-Host ('  Mode [M] MAX ALL-SECTORS (' + $totGb + ' GB total across ' + $cpuCount + ' CPU cores: scans free + allocated + System Volume Info + pagefile + slack)') -ForegroundColor Cyan
    Write-Host ('  Mode [F] Free-Space Only (' + $freeGb + ' GB free across ' + $cpuCount + ' CPU cores)') -ForegroundColor Gray
    Write-Host '  Mode [N] Skip' -ForegroundColor DarkGray
    $ansCarve = if ($env:LEONARD_FORCE_CARVE) { $env:LEONARD_FORCE_CARVE } else { Read-Host '  Choose [M / F / N] (default M)' }
    if (-not $ansCarve) { $ansCarve = 'M' }
    if ($ansCarve -match '^[MmYyFf]') {
        $fullMode = ($ansCarve -notmatch '^[Ff]')
        $carveOut = Join-Path $outRoot 'CARVED_XML'
        foreach ($dl in $ntfsDrives) {
            if ($dl -ne $sysDrive -and -not $fullMode) { continue }
            $dTot = [LeonardMftScanner]::GetVolumeGB($dl)
            Write-Host ('  Running ' + $(if ($fullMode) { 'MAX ALL-SECTORS' } else { 'Free-Space' }) + ' scan on ' + $dl + ': (' + $dTot + ' GB)...') -ForegroundColor Cyan
            $cArr = [LeonardMftScanner]::CarveVolumeMaxParallel($dl, $carveOut, $seenHashes, $fullMode)
            if ($cArr -and $cArr.Length -ge 2 -and $cArr[0] -ge 0) {
                $stats.carved_files += $cArr[0]
                Write-Host ('  Drive ' + $dl + ': new unique files=' + $cArr[0] + ' (duplicates skipped=' + $cArr[1] + ')') -ForegroundColor Green
            }
        }
    }
} else {
    Write-Host '  Skipped.' -ForegroundColor DarkGray
}

# ------------------------------------------------------------
# Build unified ALL_HIT_READY (sorted by hero folder) + ALL_JSON_READY + RECOVERY_REPORT.txt
# ------------------------------------------------------------
$total = $preTotal + $stats.mft_files + $stats.logfile_files + $stats.carved_files
$readyXmlDir = Join-Path $outRoot 'ALL_HIT_READY'
$readyJsonDir = Join-Path $outRoot 'ALL_JSON_READY'
$readyXmlCount = 0
$readyJsonCount = 0

if ($total -gt 0 -or (Test-Path -LiteralPath $outRoot)) {
    $allOutFiles = Get-ChildItem -LiteralPath $outRoot -Recurse -File -ErrorAction SilentlyContinue | Where-Object {
        (-not $_.FullName.StartsWith($readyXmlDir + '\', [StringComparison]::OrdinalIgnoreCase)) -and
        (-not $_.FullName.StartsWith($readyJsonDir + '\', [StringComparison]::OrdinalIgnoreCase)) -and
        ($_.Extension -in @('.xml', '.json'))
    }
    if ($allOutFiles) {
        if (Test-Path -LiteralPath $readyXmlDir) { Remove-Item -LiteralPath $readyXmlDir -Recurse -Force -ErrorAction SilentlyContinue }
        if (Test-Path -LiteralPath $readyJsonDir) { Remove-Item -LiteralPath $readyJsonDir -Recurse -Force -ErrorAction SilentlyContinue }

        $seenReady = New-Object 'System.Collections.Generic.HashSet[string]'
        $sha = [Security.Cryptography.SHA256]::Create()
        $devToHero = @{}

        function Get-HeroFolderFromName([string]$fname) {
            $stem = [IO.Path]::GetFileNameWithoutExtension($fname)
            if ($stem -match '^(carved|max|logfile|pagefile|hiberfil|swapfile)(_rep)?_') { return '' }
            if ($stem.EndsWith('_LINE_COCOS_PREF_KEY', [StringComparison]::OrdinalIgnoreCase)) {
                $stem = $stem.Substring(0, $stem.Length - '_LINE_COCOS_PREF_KEY'.Length)
            }
            $idxBr = $stem.IndexOf('[')
            $prefix = if ($idxBr -ge 0) { $stem.Substring(0, $idxBr) } else { $stem }
            $prefix = $prefix.Trim('+', '_', '-', ' ')
            if (-not $prefix) { return '' }
            if ($prefix -match '^(rr|t|guest|chk|mft)_') { return '' }
            if ($prefix.StartsWith('HIT_', [StringComparison]::OrdinalIgnoreCase)) { $prefix = $prefix.Substring(4) }
            $parts = @()
            foreach ($p in ($prefix -split '\+')) {
                $tp = $p.Trim(' ', '_', '-')
                if ($tp -and $tp.ToUpperInvariant() -ne 'HIT') { $parts += $tp }
            }
            if ($parts.Count -eq 0) { return '' }
            $slug = ($parts -join '+') -replace '[\\/:*?"<>|]', '_'
            return $slug
        }

        $ordered = $allOutFiles | Sort-Object @{Expression={ $_.Name -match '^(carved|max|logfile|pagefile|hiberfil|swapfile)(_rep)?_' }}, FullName

        foreach ($f in $ordered) {
            if ($f.Extension -ne '.json') { continue }
            try {
                $bytes = [IO.File]::ReadAllBytes($f.FullName)
                $txt = [Text.Encoding]::UTF8.GetString($bytes)
                if (-not ($txt.Contains('refresh_user_token') -or $txt.Contains('"LF_AC"'))) { continue }
                try {
                    $j = $txt | ConvertFrom-Json -ErrorAction Stop
                    $did = [string]($j.device_id)
                    if (-not $did -and $j.cookies -and $j.cookies.udid) { $did = [string]$j.cookies.udid }
                    if ($did -and $j.matched_heroes -and $j.matched_heroes.Count -gt 0) {
                        $hNames = @()
                        foreach ($mh in $j.matched_heroes) {
                            $hn = if ($mh -is [string]) { $mh } else { [string]$mh.name }
                            if ($hn -and ($hNames -notcontains $hn)) { $hNames += $hn }
                        }
                        if ($hNames.Count -gt 0) {
                            $devToHero[$did] = (($hNames -join '+') -replace '[\\/:*?"<>|]', '_')
                        }
                    }
                } catch {}
                $hashHex = ([BitConverter]::ToString($sha.ComputeHash($bytes))).Replace('-', '')
                if ($seenReady.Add('J:' + $hashHex)) {
                    if (Copy-SafeFile $f.FullName (Join-Path $readyJsonDir $f.Name)) { $readyJsonCount++ }
                }
            } catch {}
        }

        foreach ($f in $ordered) {
            if ($f.Extension -ne '.xml') { continue }
            try {
                $bytes = [IO.File]::ReadAllBytes($f.FullName)
                $txt = [Text.Encoding]::UTF8.GetString($bytes)
                if (-not $txt.Contains('_ENC_LF_AC_KEY')) { continue }
                $hashHex = ([BitConverter]::ToString($sha.ComputeHash($bytes))).Replace('-', '')
                if (-not $seenReady.Add('X:' + $hashHex)) { continue }

                $heroFolder = Get-HeroFolderFromName $f.Name
                if (-not $heroFolder -and $txt -match 'name="_DEVICE_UUID_KEY">([^<]+)</string>') {
                    $xmlDid = $Matches[1].Trim()
                    if ($devToHero.ContainsKey($xmlDid)) {
                        $heroFolder = $devToHero[$xmlDid]
                    }
                }
                if (-not $heroFolder) {
                    if ($f.Name -match '^(carved|max|logfile|pagefile|hiberfil|swapfile)(_rep)?_') {
                        $heroFolder = '_CARVED_NO_NAME'
                    } else {
                        $heroFolder = '_GUEST_NO_HERO'
                    }
                }
                $dest = Join-Path (Join-Path $readyXmlDir $heroFolder) $f.Name
                if (Copy-SafeFile $f.FullName $dest) { $readyXmlCount++ }
            } catch {}
        }

        $reportPath = Join-Path $outRoot 'RECOVERY_REPORT.txt'
        $rep = New-Object System.Collections.Generic.List[string]
        $rep.Add(('LEONARD Recovery Report - ' + (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')))
        $rep.Add(('Unique usable HIT XMLs (ALL_HIT_READY)  : ' + $readyXmlCount))
        $rep.Add(('Unique usable JSONs    (ALL_JSON_READY) : ' + $readyJsonCount))
        $rep.Add(('MFT matched=' + $mftMatched + ', recovered=' + $stats.mft_files + ', TRIMmed/overwritten=' + $mftWiped))
        $rep.Add(('MAX/Carved=' + $stats.carved_files + ', $LogFile=' + $stats.logfile_files))
        $rep.Add('')
        $dirs = Get-ChildItem -LiteralPath $readyXmlDir -Recurse -File -ErrorAction SilentlyContinue | Group-Object DirectoryName | Sort-Object Count -Descending
        foreach ($g in $dirs) {
            $rep.Add(($g.Count.ToString().PadLeft(6) + '  ' + $g.Name))
        }
        [IO.File]::WriteAllLines($reportPath, $rep, [Text.Encoding]::UTF8)
    }
}

Write-Host ''
Write-Host '============================================================' -ForegroundColor Cyan
Write-Host ('  Temp HIT / COCOS XML : ' + $stats.temp_hit_xml) -ForegroundColor Green
Write-Host ('  Temp Other XML       : ' + $stats.temp_other_xml) -ForegroundColor Cyan
Write-Host ('  Temp JSON            : ' + $stats.temp_json) -ForegroundColor Cyan
Write-Host ('  Recycle Bin          : ' + $stats.recycle_files) -ForegroundColor Green
Write-Host ('  Shadow Copy (VSS)    : ' + $stats.shadow_files) -ForegroundColor Green
Write-Host ('  NTFS $MFT Undelete   : ' + $stats.mft_files) -ForegroundColor Green
Write-Host ('  NTFS $LogFile        : ' + $stats.logfile_files) -ForegroundColor Green
Write-Host ('  MAX Raw Volume Carve : ' + $stats.carved_files) -ForegroundColor Green
Write-Host '============================================================' -ForegroundColor Cyan

if ($total -gt 0 -or $readyXmlCount -gt 0 -or $readyJsonCount -gt 0) {
    Write-Host ''
    Write-Host ('[OK] Total unique usable XML -> ' + $readyXmlCount + ' in ' + $readyXmlDir) -ForegroundColor Green
    if ($readyJsonCount -gt 0) {
        Write-Host ('[OK] Total unique usable JSON -> ' + $readyJsonCount + ' in ' + $readyJsonDir) -ForegroundColor Green
    }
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
