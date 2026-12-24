@echo off
setlocal EnableExtensions
title LEONARD WORKER AUTO-SENDER (.bat)
set "HUB_SELF=%~f0"
set "HUB_DIR=%~dp0"
set "HUB_ARGS=%*"

where powershell >nul 2>&1
if errorlevel 1 (
    echo [ERR] PowerShell is required on Windows.
    pause
    exit /b 1
)

powershell -NoProfile -ExecutionPolicy Bypass -Command "$c=[IO.File]::ReadAllText($env:HUB_SELF,[Text.Encoding]::UTF8); $m='###__PS_BEGIN__'+'###'; $i=$c.IndexOf($m); if($i -lt 0){throw 'Payload marker not found'}; & ([ScriptBlock]::Create($c.Substring($i+$m.Length)))"
echo.
echo [Sender stopped]
pause
goto :eof

###__PS_BEGIN__###
$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}
try { [Console]::InputEncoding  = [System.Text.Encoding]::UTF8 } catch {}

$hubDir = $env:HUB_DIR
if (-not $hubDir) { $hubDir = (Get-Location).Path }
$cfgPath  = Join-Path $hubDir 'hub_worker.cfg'
$sentPath = Join-Path $hubDir 'hub_sent.log'

try { [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12 } catch {}

function Normalize-HubUrl([string]$u) {
    if (-not $u) { return '' }
    $u = $u.Trim().TrimEnd('/')
    if (-not $u) { return '' }
    if ($u -notmatch '^https?://') { $u = 'http://' + $u }
    if ($u -match '^http://[^/:]+$') { $u = $u + ':8788' }
    return $u
}

function Load-Cfg([string]$p) {
    $d = @{
        TARGET_URL   = ''
        TOKEN        = ''
        WORKER_NAME  = $env:COMPUTERNAME
        DELETE_AFTER = 'N'
        EXTRA_DIR    = ''
    }
    if (Test-Path $p) {
        foreach ($line in Get-Content -Path $p -Encoding UTF8) {
            if ($line -match '^\s*([^=]+)=(.*)$') {
                $k = $Matches[1].Trim()
                $v = $Matches[2].Trim()
                if ($d.ContainsKey($k)) { $d[$k] = $v }
            }
        }
    }
    return $d
}

function Save-Cfg([string]$p, [hashtable]$d) {
    $lines = @(
        "TARGET_URL=$($d.TARGET_URL)"
        "TOKEN=$($d.TOKEN)"
        "WORKER_NAME=$($d.WORKER_NAME)"
        "DELETE_AFTER=$($d.DELETE_AFTER)"
        "EXTRA_DIR=$($d.EXTRA_DIR)"
    )
    [IO.File]::WriteAllLines($p, $lines, [Text.Encoding]::UTF8)
}

function Show-Banner {
    Clear-Host
    Write-Host '================================================================' -ForegroundColor Cyan
    Write-Host '  LEONARD WORKER HIT AUTO-SENDER (Standalone .bat)' -ForegroundColor Cyan
    Write-Host '================================================================' -ForegroundColor Cyan
}

$cfg = Load-Cfg $cfgPath
$needSetup = (-not (Test-Path $cfgPath)) -or (-not $cfg.TARGET_URL) -or (($env:HUB_ARGS -match '--setup|-s'))

if (-not $needSetup) {
    Show-Banner
    Write-Host "  Main PC URL  : $($cfg.TARGET_URL)"
    Write-Host "  Worker Name  : $($cfg.WORKER_NAME)"
    Write-Host "  Delete Local : $($cfg.DELETE_AFTER)"
    Write-Host ''
    Write-Host '  Press [R] within 2s to change Main PC IP/settings, or wait to auto-start...' -ForegroundColor Yellow
    $sw = [Diagnostics.Stopwatch]::StartNew()
    while ($sw.ElapsedMilliseconds -lt 2000) {
        if ([Console]::KeyAvailable) {
            $k = [Console]::ReadKey($true)
            if ($k.Key -eq 'R') { $needSetup = $true; break }
        }
        Start-Sleep -Milliseconds 80
    }
}

if ($needSetup) {
    Show-Banner
    Write-Host '  [Setup Worker Auto-Sender]' -ForegroundColor Yellow
    Write-Host ''
    do {
        $uIn = Read-Host "  1) Main PC IP or URL (e.g. 26.x.x.x:8788 or 192.168.1.50:8788) [$($cfg.TARGET_URL)]"
        if ($uIn.Trim()) { $cfg.TARGET_URL = Normalize-HubUrl $uIn }
    } while (-not $cfg.TARGET_URL)

    $tIn = Read-Host "  2) Secret Token (blank = none, enter '-' to clear) [$($cfg.TOKEN)]"
    if ($tIn -ne $null -and $tIn.Trim() -ne '') {
        if ($tIn.Trim() -eq '-') { $cfg.TOKEN = '' } else { $cfg.TOKEN = $tIn.Trim() }
    }
    $wIn = Read-Host "  3) Worker Name [$($cfg.WORKER_NAME)]"
    if ($wIn.Trim()) { $cfg.WORKER_NAME = $wIn.Trim() }

    $dIn = Read-Host "  4) Delete local HIT XML after confirmed upload to Main PC? (Y/N) [$($cfg.DELETE_AFTER)]"
    if ($dIn.Trim().ToUpperInvariant() -eq 'Y') { $cfg.DELETE_AFTER = 'Y' }
    elseif ($dIn.Trim().ToUpperInvariant() -eq 'N') { $cfg.DELETE_AFTER = 'N' }

    $eIn = Read-Host "  5) Extra folder to watch (optional, blank = auto) [$($cfg.EXTRA_DIR)]"
    if ($eIn -ne $null -and $eIn.Trim() -ne '') {
        if ($eIn.Trim() -eq '-') { $cfg.EXTRA_DIR = '' } else { $cfg.EXTRA_DIR = $eIn.Trim().Trim('"') }
    }
    Save-Cfg $cfgPath $cfg
}

$targetUrl = Normalize-HubUrl $cfg.TARGET_URL
$token = [string]$cfg.TOKEN
$workerName = [string]$cfg.WORKER_NAME
$deleteAfter = ($cfg.DELETE_AFTER -eq 'Y')
$extraDir = [string]$cfg.EXTRA_DIR

$csharp = @'
using System;
using System.Collections.Generic;
using System.IO;
using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Web.Script.Serialization;

public class LeoHitSenderClient {
    static LeoHitSenderClient() {
        try { ServicePointManager.SecurityProtocol |= SecurityProtocolType.Tls12; } catch {}
    }
    private static readonly Regex RxUdid = new Regex(@"<string\s+name=""(?:_UDID|_DEVICE_UUID_KEY)""[^>]*>([^<]+)</string>", RegexOptions.Compiled);
    private static readonly Regex RxLf   = new Regex(@"<string\s+name=""(?:_ENC_LF_AC_KEY|LF_AC)""[^>]*>([^<]+)</string>", RegexOptions.Compiled);

    public static string Sha256Hex(byte[] data) {
        using (var sha = SHA256.Create()) {
            byte[] h = sha.ComputeHash(data);
            var sb = new StringBuilder(h.Length * 2);
            foreach (byte b in h) sb.Append(b.ToString("x2"));
            return sb.ToString();
        }
    }

    public static bool IsValidCocosXml(string txt) {
        if (string.IsNullOrWhiteSpace(txt)) return false;
        Match mU = RxUdid.Match(txt);
        Match mL = RxLf.Match(txt);
        return mU.Success && mU.Groups[1].Value.Trim().Length == 32 && mL.Success;
    }

    public static string Ping(string baseUrl, string token, out string err) {
        err = "";
        try {
            var req = (HttpWebRequest)WebRequest.Create(baseUrl + "/ping");
            req.Method = "GET";
            req.Proxy = null;
            req.Timeout = 5000;
            if (!string.IsNullOrEmpty(token)) req.Headers["X-Leo-Token"] = token;
            using (var resp = (HttpWebResponse)req.GetResponse())
            using (var sr = new StreamReader(resp.GetResponseStream(), Encoding.UTF8)) {
                return sr.ReadToEnd();
            }
        } catch (WebException we) {
            err = we.Message;
            try {
                if (we.Response != null) {
                    using (var sr = new StreamReader(we.Response.GetResponseStream(), Encoding.UTF8)) {
                        string body = sr.ReadToEnd();
                        if (!string.IsNullOrEmpty(body)) err = body;
                    }
                }
            } catch {}
            return null;
        } catch (Exception ex) {
            err = ex.Message;
            return null;
        }
    }

    public static int UploadHit(string baseUrl, string token, string filename, string heroSlug, string bucket, string xml, string sha, string worker, out bool isDup, out string err) {
        isDup = false;
        err = "";
        try {
            var ser = new JavaScriptSerializer();
            ser.MaxJsonLength = 4 * 1024 * 1024;
            string payload = ser.Serialize(new {
                filename = filename,
                hero_slug = heroSlug,
                bucket = bucket,
                xml = xml,
                sha256 = sha,
                worker = worker,
                token = token
            });
            byte[] data = Encoding.UTF8.GetBytes(payload);
            var req = (HttpWebRequest)WebRequest.Create(baseUrl + "/upload-hit");
            req.Method = "POST";
            req.Proxy = null;
            req.Timeout = 12000;
            req.ContentType = "application/json; charset=utf-8";
            req.ContentLength = data.Length;
            if (!string.IsNullOrEmpty(token)) req.Headers["X-Leo-Token"] = token;
            using (var rs = req.GetRequestStream()) {
                rs.Write(data, 0, data.Length);
            }
            using (var resp = (HttpWebResponse)req.GetResponse())
            using (var sr = new StreamReader(resp.GetResponseStream(), Encoding.UTF8)) {
                string txt = sr.ReadToEnd();
                var d = ser.Deserialize<Dictionary<string, object>>(txt);
                if (d != null && d.ContainsKey("ok") && Convert.ToBoolean(d["ok"])) {
                    isDup = d.ContainsKey("duplicate") && Convert.ToBoolean(d["duplicate"]);
                    return 1;
                }
                err = (d != null && d.ContainsKey("err") && d["err"] != null) ? d["err"].ToString() : "upload rejected";
                return 0;
            }
        } catch (WebException we) {
            err = we.Message;
            try {
                if (we.Response != null) {
                    using (var sr = new StreamReader(we.Response.GetResponseStream(), Encoding.UTF8)) {
                        string body = sr.ReadToEnd();
                        if (!string.IsNullOrEmpty(body)) err = body;
                    }
                }
            } catch {}
            return 0;
        } catch (Exception ex) {
            err = ex.Message;
            return 0;
        }
    }
}
'@

Add-Type -TypeDefinition $csharp -ReferencedAssemblies System.Web.Extensions | Out-Null

$sentHashes = New-Object 'System.Collections.Generic.HashSet[string]' ([StringComparer]::OrdinalIgnoreCase)
if (Test-Path $sentPath) {
    foreach ($line in Get-Content -Path $sentPath -Encoding UTF8) {
        $h = ($line -split '\s+')[0].Trim()
        if ($h.Length -eq 64) { $null = $sentHashes.Add($h) }
    }
}

function Get-WatchRoots([string]$baseDir, [string]$extra) {
    $roots = New-Object 'System.Collections.Generic.List[string]'
    $seen  = New-Object 'System.Collections.Generic.HashSet[string]' ([StringComparer]::OrdinalIgnoreCase)
    $addIf = {
        param([string]$p)
        if ($p -and (Test-Path -LiteralPath $p -PathType Container)) {
            $full = [IO.Path]::GetFullPath($p)
            if ($seen.Add($full)) { $roots.Add($full) }
        }
    }

    # Standard EXE / repo output locations next to this .bat
    foreach ($rel in @('bin\accounts\HIT', 'accounts\HIT', 'bin\accounts\XML_GACHA\HIT', 'accounts\XML_GACHA\HIT', 'HIT', 'ALL_HIT_READY')) {
        & $addIf (Join-Path $baseDir $rel)
    }
    if ($extra) { & $addIf $extra }

    # Also catch Nuitka --onefile temp folders BEFORE the exe exits and wipes Temp!
    $tempRoots = @()
    if ($env:LOCALAPPDATA) { $tempRoots += (Join-Path $env:LOCALAPPDATA 'Temp') }
    if ($env:TEMP) { $tempRoots += $env:TEMP }
    foreach ($tr in ($tempRoots | Select-Object -Unique)) {
        if (-not (Test-Path $tr)) { continue }
        try {
            foreach ($one in Get-ChildItem -Path $tr -Directory -Filter 'onefile_*' -ErrorAction SilentlyContinue) {
                foreach ($sub in @('lgrgs_api\accounts\HIT', 'bin\accounts\HIT', 'accounts\HIT', 'lgrgs_api\accounts\XML_GACHA\HIT', 'bin\accounts\XML_GACHA\HIT', 'HIT')) {
                    & $addIf (Join-Path $one.FullName $sub)
                }
            }
        } catch {}
    }
    return $roots
}

function Infer-HeroSlug([string]$filePath, [string]$rootPath) {
    $fn = [IO.Path]::GetFileName($filePath)
    $parent = Split-Path -Path $filePath -Parent
    $rootNorm = $rootPath.TrimEnd('\','/')
    $parNorm  = $parent.TrimEnd('\','/')
    if ($parNorm.Length -gt $rootNorm.Length) {
        $sub = $parNorm.Substring($rootNorm.Length).TrimStart('\','/')
        $first = ($sub -split '[\\/]')[0]
        if ($first -and ($first -ne '_ORPHAN') -and ($first -ne 'HIT')) { return $first }
    }
    $idx = $fn.IndexOf('+[')
    if ($idx -gt 0) { return $fn.Substring(0, $idx) }
    $stem = $fn -replace '_LINE_COCOS_PREF_KEY\.xml$','' -replace '\.xml$',''
    if ($stem) { return $stem }
    return 'HIT'
}

Show-Banner
Write-Host "  Target Hub   : $targetUrl"
Write-Host "  Worker Name  : $workerName"
Write-Host "  Delete Local : $deleteAfter"
Write-Host "  Already Sent : $($sentHashes.Count) cached hash(es)"
Write-Host ''

$pingErr = ''
$pingRes = [LeoHitSenderClient]::Ping($targetUrl, $token, [ref]$pingErr)
if ($pingRes) {
    Write-Host "  [OK] Connected to Main PC! ($pingRes)" -ForegroundColor Green
} else {
    Write-Host "  [WARN] Cannot reach Main PC yet: $pingErr" -ForegroundColor Yellow
    Write-Host '         (Will keep scanning & retry automatically until Main PC comes online)' -ForegroundColor Yellow
}
Write-Host '================================================================' -ForegroundColor Cyan
Write-Host '  Watching for new HIT XMLs every 2s... (Ctrl+C to stop)' -ForegroundColor DarkGray
Write-Host ''

$sentCount = 0
$dupCount = 0
$lastErrMsg = ''
$lastWatchPrint = -1

while ($true) {
    $roots = Get-WatchRoots $hubDir $extraDir
    if ($roots.Count -ne $lastWatchPrint) {
        $lastWatchPrint = $roots.Count
        Write-Host ("[{0}] Watching {1} folder(s): {2}" -f (Get-Date -Format 'HH:mm:ss'), $roots.Count, ($roots -join '; ')) -ForegroundColor DarkCyan
    }

    $hadNetErr = $false
    foreach ($root in $roots) {
        $files = @()
        try {
            $files = Get-ChildItem -LiteralPath $root -Recurse -File -Filter '*.xml' -ErrorAction SilentlyContinue
        } catch { continue }

        foreach ($f in $files) {
            if ($f.Name.EndsWith('.tmp', [StringComparison]::OrdinalIgnoreCase)) { continue }
            if ($f.Length -le 0 -or $f.Length -gt 2097152) { continue }
            if (([DateTime]::UtcNow - $f.LastWriteTimeUtc).TotalMilliseconds -lt 200) { continue }

            $bytes = $null
            try { $bytes = [IO.File]::ReadAllBytes($f.FullName) } catch { continue }
            $sha = [LeoHitSenderClient]::Sha256Hex($bytes)
            if ($sentHashes.Contains($sha)) { continue }

            $xmlText = [Text.Encoding]::UTF8.GetString($bytes)
            if (-not [LeoHitSenderClient]::IsValidCocosXml($xmlText)) { continue }

            $heroSlug = Infer-HeroSlug $f.FullName $root
            $bucket = if ($root -match 'XML_GACHA') { 'XML_GACHA' } else { 'HIT' }
            $isDup = $false
            $upErr = ''
            $ok = [LeoHitSenderClient]::UploadHit($targetUrl, $token, $f.Name, $heroSlug, $bucket, $xmlText, $sha, $workerName, [ref]$isDup, [ref]$upErr)

            if ($ok -eq 1) {
                $null = $sentHashes.Add($sha)
                try {
                    [IO.File]::AppendAllText($sentPath, "$sha`t$($f.Name)`n", [Text.Encoding]::UTF8)
                } catch {}
                if ($deleteAfter) {
                    try { Remove-Item -LiteralPath $f.FullName -Force -ErrorAction SilentlyContinue } catch {}
                }
                $ts = Get-Date -Format 'HH:mm:ss'
                if ($isDup) {
                    $dupCount++
                    Write-Host "[$ts] [=DUP ] $heroSlug | $($f.Name)" -ForegroundColor DarkYellow
                } else {
                    $sentCount++
                    Write-Host "[$ts] [SENT] $heroSlug | $($f.Name) (Sent:$sentCount)" -ForegroundColor Green
                }
                $lastErrMsg = ''
            } else {
                $hadNetErr = $true
                if ($upErr -ne $lastErrMsg) {
                    $lastErrMsg = $upErr
                    Write-Host ("[{0}] [RETRY] {1} -> {2}" -f (Get-Date -Format 'HH:mm:ss'), $f.Name, $upErr) -ForegroundColor Red
                }
                break
            }
        }
        if ($hadNetErr) { break }
    }

    Start-Sleep -Seconds $(if ($hadNetErr) { 4 } else { 2 })
}
