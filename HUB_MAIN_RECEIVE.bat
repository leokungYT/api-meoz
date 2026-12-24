@echo off
setlocal EnableExtensions
title LEONARD HIT CENTRAL RECEIVER (.bat)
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
echo [Receiver stopped]
pause
goto :eof

###__PS_BEGIN__###
$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}
try { [Console]::InputEncoding  = [System.Text.Encoding]::UTF8 } catch {}

$hubDir = $env:HUB_DIR
if (-not $hubDir) { $hubDir = (Get-Location).Path }
$cfgPath = Join-Path $hubDir 'hub_main.cfg'

function Detect-DefaultOutDir([string]$baseDir) {
    $cand1 = Join-Path $baseDir 'bin\accounts'
    if (Test-Path $cand1) { return (Join-Path $cand1 'HIT') }
    $cand2 = Join-Path $baseDir 'accounts'
    if (Test-Path $cand2) { return (Join-Path $cand2 'HIT') }
    return (Join-Path $baseDir 'CENTRAL_HIT')
}

function Load-Cfg([string]$p, [string]$baseDir) {
    $d = @{
        PORT    = '8788'
        TOKEN   = ''
        OUT_DIR = (Detect-DefaultOutDir $baseDir)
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
        "PORT=$($d.PORT)"
        "TOKEN=$($d.TOKEN)"
        "OUT_DIR=$($d.OUT_DIR)"
    )
    [IO.File]::WriteAllLines($p, $lines, [Text.Encoding]::UTF8)
}

function Show-Banner {
    Clear-Host
    Write-Host '================================================================' -ForegroundColor Cyan
    Write-Host '  LEONARD HIT CENTRAL RECEIVER (Standalone .bat - No Build Needed)' -ForegroundColor Cyan
    Write-Host '================================================================' -ForegroundColor Cyan
}

$cfg = Load-Cfg $cfgPath $hubDir
$needSetup = (-not (Test-Path $cfgPath)) -or (($env:HUB_ARGS -match '--setup|-s'))

if (-not $needSetup) {
    Show-Banner
    Write-Host "  Saved config : $cfgPath" -ForegroundColor DarkGray
    Write-Host "  Port         : $($cfg.PORT)"
    Write-Host "  Token        : $(if ($cfg.TOKEN) { '***set***' } else { '(none)' })"
    Write-Host "  Save Folder  : $($cfg.OUT_DIR)"
    Write-Host ''
    Write-Host '  Press [R] within 2s to reconfigure, or wait to auto-start...' -ForegroundColor Yellow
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
    Write-Host '  [Setup Central Receiver on Main PC]' -ForegroundColor Yellow
    Write-Host ''
    $pIn = Read-Host "  1) Listen TCP Port [$($cfg.PORT)]"
    if ($pIn.Trim()) {
        $pn = 0
        if ([int]::TryParse($pIn.Trim(), [ref]$pn) -and $pn -ge 1 -and $pn -le 65535) { $cfg.PORT = "$pn" }
    }
    $tIn = Read-Host "  2) Secret Token (blank = no token) [$($cfg.TOKEN)]"
    if ($tIn -ne $null -and $tIn.Trim() -ne '') {
        if ($tIn.Trim() -eq '-') { $cfg.TOKEN = '' } else { $cfg.TOKEN = $tIn.Trim() }
    }
    $oIn = Read-Host "  3) Output HIT folder [$($cfg.OUT_DIR)]"
    if ($oIn.Trim()) { $cfg.OUT_DIR = $oIn.Trim().Trim('"') }
    Save-Cfg $cfgPath $cfg
}

$port = [int]$cfg.PORT
$token = [string]$cfg.TOKEN
$outDir = [string]$cfg.OUT_DIR
New-Item -ItemType Directory -Force -Path $outDir | Out-Null

# Try opening Windows Firewall port cleanly (succeeds silently when Admin)
$ruleName = "Leonard HIT Hub ($port)"
try {
    $null = & netsh advfirewall firewall delete rule "name=$ruleName" 2>$null
    $fwOut = & netsh advfirewall firewall add rule "name=$ruleName" dir=in action=allow protocol=TCP "localport=$port" 2>&1
    $fwOk = ($LASTEXITCODE -eq 0)
} catch { $fwOk = $false }

function Get-LocalUrls([int]$p) {
    $list = @()
    $seen = New-Object 'System.Collections.Generic.HashSet[string]'
    try {
        $ips = [System.Net.Dns]::GetHostAddresses([System.Net.Dns]::GetHostName()) |
               Where-Object { $_.AddressFamily -eq 'InterNetwork' } |
               ForEach-Object { $_.IPAddressToString }
        foreach ($ip in $ips) {
            if ($ip.StartsWith('127.') -or $ip.StartsWith('169.254.')) { continue }
            if ($seen.Add($ip)) {
                $lbl = if ($ip.StartsWith('26.')) { 'Radmin VPN' }
                       elseif ($ip.StartsWith('100.')) { 'Tailscale ' }
                       elseif ($ip.StartsWith('192.168.') -or $ip.StartsWith('10.')) { 'LAN       ' }
                       else { 'IPv4      ' }
                $list += [pscustomobject]@{ IP = $ip; Label = $lbl; Url = "http://${ip}:${p}" }
            }
        }
    } catch {}
    return ($list | Sort-Object @{Expression={ if ($_.IP.StartsWith('26.')) {0} elseif ($_.IP.StartsWith('192.168.')) {1} elseif ($_.IP.StartsWith('10.')) {2} else {3} }}, IP)
}

$csharp = @'
using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Web.Script.Serialization;

public class LeoHitReceiver {
    private readonly int _port;
    private readonly string _token;
    private readonly string _outDir;
    private readonly string _hostName;
    private readonly ConcurrentDictionary<string, byte> _hashes = new ConcurrentDictionary<string, byte>(StringComparer.OrdinalIgnoreCase);
    private readonly object _fileLock = new object();
    private TcpListener _listener;
    private volatile bool _running;
    public long SavedCount = 0;
    public long DupCount = 0;

    private static readonly Regex RxUdid = new Regex(@"<string\s+name=""(?:_UDID|_DEVICE_UUID_KEY)""[^>]*>([^<]+)</string>", RegexOptions.Compiled);
    private static readonly Regex RxLf   = new Regex(@"<string\s+name=""(?:_ENC_LF_AC_KEY|LF_AC)""[^>]*>([^<]+)</string>", RegexOptions.Compiled);

    public LeoHitReceiver(int port, string token, string outDir) {
        _port = port;
        _token = (token ?? "").Trim();
        _outDir = Path.GetFullPath(outDir);
        _hostName = Environment.MachineName;
        BuildIndex();
    }

    private void BuildIndex() {
        if (!Directory.Exists(_outDir)) return;
        foreach (string fp in Directory.GetFiles(_outDir, "*.xml", SearchOption.AllDirectories)) {
            try {
                byte[] data = File.ReadAllBytes(fp);
                _hashes[Sha256Hex(data)] = 1;
            } catch {}
        }
    }

    public int ExistingCount() { return _hashes.Count; }

    public void StartBlocking() {
        _listener = new TcpListener(IPAddress.Any, _port);
        _listener.Start();
        _running = true;
        while (_running) {
            try {
                TcpClient client = _listener.AcceptTcpClient();
                ThreadPool.QueueUserWorkItem(_ => HandleClient(client));
            } catch (SocketException) {
                if (!_running) break;
            } catch {}
        }
    }

    public void Stop() {
        _running = false;
        try { if (_listener != null) _listener.Stop(); } catch {}
    }

    private static string Sha256Hex(byte[] data) {
        using (var sha = SHA256.Create()) {
            byte[] h = sha.ComputeHash(data);
            var sb = new StringBuilder(h.Length * 2);
            foreach (byte b in h) sb.Append(b.ToString("x2"));
            return sb.ToString();
        }
    }

    private static string SanitizePart(string s, string fallback, int maxLen) {
        if (string.IsNullOrWhiteSpace(s)) return fallback;
        string cleaned = Regex.Replace(s.Trim(), @"[\\/:*?""<>|\x00-\x1f]+", "_").Replace("..", "_").Trim(' ', '.');
        if (string.IsNullOrEmpty(cleaned)) cleaned = fallback;
        return cleaned.Length > maxLen ? cleaned.Substring(0, maxLen) : cleaned;
    }

    private static string SanitizeFilename(string fn, string heroSlug, string udid, string shaShort) {
        string baseName = Path.GetFileName((fn ?? "").Replace('\\', '/')).Trim();
        if (string.IsNullOrEmpty(baseName) || !baseName.EndsWith(".xml", StringComparison.OrdinalIgnoreCase)) {
            string uidTag = SanitizePart(!string.IsNullOrEmpty(udid) ? udid.Substring(0, Math.Min(8, udid.Length)) : shaShort.Substring(0, 8), "id", 16);
            baseName = heroSlug + "+[" + uidTag + "]+_LINE_COCOS_PREF_KEY.xml";
        }
        baseName = Regex.Replace(baseName, @"[\\/:*?""<>|\x00-\x1f]+", "_").Replace("..", "_").Trim(' ', '.');
        if (!baseName.EndsWith(".xml", StringComparison.OrdinalIgnoreCase)) baseName += ".xml";
        return baseName.Length > 180 ? baseName.Substring(0, 180) : baseName;
    }

    private bool CheckToken(Dictionary<string, string> headers, string bodyTok) {
        if (string.IsNullOrEmpty(_token)) return true;
        string tok = "";
        if (headers.ContainsKey("x-leo-token")) tok = headers["x-leo-token"].Trim();
        else if (headers.ContainsKey("authorization")) {
            string a = headers["authorization"].Trim();
            if (a.StartsWith("Bearer ", StringComparison.OrdinalIgnoreCase)) tok = a.Substring(7).Trim();
        }
        if (string.IsNullOrEmpty(tok) && !string.IsNullOrEmpty(bodyTok)) tok = bodyTok.Trim();
        if (tok.Length != _token.Length) return false;
        int diff = 0;
        for (int i = 0; i < tok.Length; i++) diff |= tok[i] ^ _token[i];
        return diff == 0;
    }

    private static void SendJson(NetworkStream ns, int code, string status, object obj) {
        var ser = new JavaScriptSerializer();
        ser.MaxJsonLength = 1024 * 1024;
        string json = ser.Serialize(obj);
        byte[] body = Encoding.UTF8.GetBytes(json);
        string hdr = "HTTP/1.1 " + code + " " + status + "\r\n" +
                     "Content-Type: application/json; charset=utf-8\r\n" +
                     "Content-Length: " + body.Length + "\r\n" +
                     "Connection: close\r\n" +
                     "Cache-Control: no-store\r\n\r\n";
        byte[] hBytes = Encoding.ASCII.GetBytes(hdr);
        ns.Write(hBytes, 0, hBytes.Length);
        ns.Write(body, 0, body.Length);
        ns.Flush();
    }

    private void HandleClient(TcpClient client) {
        using (client) {
            try {
                client.ReceiveTimeout = 15000;
                client.SendTimeout = 15000;
                NetworkStream ns = client.GetStream();
                string remoteIp = "";
                try { remoteIp = ((IPEndPoint)client.Client.RemoteEndPoint).Address.ToString(); } catch {}

                // Read HTTP headers up to \r\n\r\n
                var ms = new MemoryStream();
                byte[] buf = new byte[4096];
                int hdrEnd = -1;
                while (ms.Length < 65536) {
                    int n = ns.Read(buf, 0, buf.Length);
                    if (n <= 0) break;
                    ms.Write(buf, 0, n);
                    byte[] cur = ms.GetBuffer();
                    int len = (int)ms.Length;
                    for (int i = 0; i <= len - 4; i++) {
                        if (cur[i] == 13 && cur[i+1] == 10 && cur[i+2] == 13 && cur[i+3] == 10) {
                            hdrEnd = i;
                            break;
                        }
                    }
                    if (hdrEnd >= 0) break;
                }
                if (hdrEnd < 0) return;

                byte[] allInit = ms.ToArray();
                string hdrText = Encoding.ASCII.GetString(allInit, 0, hdrEnd);
                string[] lines = hdrText.Split(new[] { "\r\n" }, StringSplitOptions.None);
                if (lines.Length == 0) return;
                string[] reqParts = lines[0].Split(' ');
                if (reqParts.Length < 2) return;
                string method = reqParts[0].ToUpperInvariant();
                string rawPath = reqParts[1].Split('?')[0];

                var headers = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
                for (int i = 1; i < lines.Length; i++) {
                    int col = lines[i].IndexOf(':');
                    if (col > 0) headers[lines[i].Substring(0, col).Trim()] = lines[i].Substring(col + 1).Trim();
                }

                if (method == "GET" && rawPath == "/ping") {
                    if (!CheckToken(headers, "")) {
                        SendJson(ns, 401, "Unauthorized", new { ok = false, err = "invalid token" });
                        return;
                    }
                    SendJson(ns, 200, "OK", new { ok = true, role = "receiver", host = _hostName, version = "bat-1.0" });
                    return;
                }

                if (method != "POST" || rawPath != "/upload-hit") {
                    SendJson(ns, 404, "Not Found", new { ok = false, err = "not found" });
                    return;
                }

                int contentLen = 0;
                if (headers.ContainsKey("content-length")) int.TryParse(headers["content-length"], out contentLen);
                if (contentLen <= 0 || contentLen > 2 * 1024 * 1024) {
                    SendJson(ns, 400, "Bad Request", new { ok = false, err = "invalid content-length" });
                    return;
                }

                int bodyStart = hdrEnd + 4;
                int already = allInit.Length - bodyStart;
                byte[] bodyBytes = new byte[contentLen];
                if (already > 0) Array.Copy(allInit, bodyStart, bodyBytes, 0, Math.Min(already, contentLen));
                int pos = Math.Min(already, contentLen);
                while (pos < contentLen) {
                    int n = ns.Read(bodyBytes, pos, contentLen - pos);
                    if (n <= 0) break;
                    pos += n;
                }
                if (pos < contentLen) {
                    SendJson(ns, 400, "Bad Request", new { ok = false, err = "incomplete body" });
                    return;
                }

                string bodyJson = Encoding.UTF8.GetString(bodyBytes);
                var ser = new JavaScriptSerializer();
                ser.MaxJsonLength = 4 * 1024 * 1024;
                var dict = ser.Deserialize<Dictionary<string, object>>(bodyJson);
                if (dict == null) {
                    SendJson(ns, 400, "Bad Request", new { ok = false, err = "bad json" });
                    return;
                }

                string bodyTok = dict.ContainsKey("token") && dict["token"] != null ? dict["token"].ToString() : "";
                if (!CheckToken(headers, bodyTok)) {
                    SendJson(ns, 401, "Unauthorized", new { ok = false, err = "invalid token" });
                    return;
                }

                string xmlText = dict.ContainsKey("xml") && dict["xml"] != null ? dict["xml"].ToString() : "";
                if (string.IsNullOrWhiteSpace(xmlText)) {
                    SendJson(ns, 400, "Bad Request", new { ok = false, err = "missing xml" });
                    return;
                }
                Match mUdid = RxUdid.Match(xmlText);
                Match mLf   = RxLf.Match(xmlText);
                string udid = mUdid.Success ? mUdid.Groups[1].Value.Trim() : "";
                if (udid.Length != 32 || !mLf.Success) {
                    SendJson(ns, 400, "Bad Request", new { ok = false, err = "invalid COCOS XML" });
                    return;
                }

                byte[] xmlBytes = Encoding.UTF8.GetBytes(xmlText);
                string digest = Sha256Hex(xmlBytes);
                string reqSha = dict.ContainsKey("sha256") && dict["sha256"] != null ? dict["sha256"].ToString().Trim().ToLowerInvariant() : "";
                if (!string.IsNullOrEmpty(reqSha) && reqSha != digest) {
                    SendJson(ns, 400, "Bad Request", new { ok = false, err = "sha256 mismatch" });
                    return;
                }

                string rawFn = dict.ContainsKey("filename") && dict["filename"] != null ? dict["filename"].ToString() : "";
                string rawHero = dict.ContainsKey("hero_slug") && dict["hero_slug"] != null ? dict["hero_slug"].ToString() : "";
                if (string.IsNullOrWhiteSpace(rawHero) && !string.IsNullOrWhiteSpace(rawFn)) {
                    string stem = Path.GetFileName(rawFn);
                    int idx = stem.IndexOf("+[", StringComparison.Ordinal);
                    rawHero = idx > 0 ? stem.Substring(0, idx) : stem.Replace("_LINE_COCOS_PREF_KEY.xml", "").Replace(".xml", "");
                }
                string heroSlug = SanitizePart(rawHero, "HIT", 100);
                string fn = SanitizeFilename(rawFn, heroSlug, udid, digest);
                string worker = SanitizePart(dict.ContainsKey("worker") && dict["worker"] != null ? dict["worker"].ToString() : remoteIp, "worker", 40);

                bool isDup = false;
                string savedRel = "";
                lock (_fileLock) {
                    if (_hashes.ContainsKey(digest)) {
                        isDup = true;
                        Interlocked.Increment(ref DupCount);
                    } else {
                        string destDir = Path.Combine(_outDir, heroSlug);
                        Directory.CreateDirectory(destDir);
                        string destFp = Path.Combine(destDir, fn);
                        if (File.Exists(destFp)) {
                            string exDigest = Sha256Hex(File.ReadAllBytes(destFp));
                            if (exDigest == digest) {
                                _hashes[digest] = 1;
                                isDup = true;
                                Interlocked.Increment(ref DupCount);
                            } else {
                                string noExt = Path.GetFileNameWithoutExtension(fn);
                                fn = noExt + "_" + udid.Substring(0, 6) + "_" + digest.Substring(0, 4) + ".xml";
                                destFp = Path.Combine(destDir, fn);
                            }
                        }
                        if (!isDup) {
                            string tmpFp = destFp + ".tmp";
                            File.WriteAllBytes(tmpFp, xmlBytes);
                            if (File.Exists(destFp)) File.Delete(destFp);
                            File.Move(tmpFp, destFp);
                            _hashes[digest] = 1;
                            Interlocked.Increment(ref SavedCount);
                            savedRel = heroSlug + "/" + fn;
                        }
                    }
                }

                string ts = DateTime.Now.ToString("HH:mm:ss");
                if (isDup) {
                    Console.WriteLine("[" + ts + "] [=DUP ] [" + worker + "] " + heroSlug + " | " + fn);
                    SendJson(ns, 200, "OK", new { ok = true, duplicate = true, sha256 = digest, hero_slug = heroSlug });
                } else {
                    Console.ForegroundColor = ConsoleColor.Green;
                    Console.WriteLine("[" + ts + "] [+HIT ] [" + worker + "] " + heroSlug + " | " + fn + " (New:" + Interlocked.Read(ref SavedCount) + " / Total:" + _hashes.Count + ")");
                    Console.ResetColor();
                    SendJson(ns, 200, "OK", new { ok = true, duplicate = false, sha256 = digest, hero_slug = heroSlug, path = savedRel });
                }
            } catch {}
        }
    }
}
'@

Add-Type -TypeDefinition $csharp -ReferencedAssemblies System.Web.Extensions | Out-Null

$srv = New-Object LeoHitReceiver($port, $token, $outDir)

Show-Banner
Write-Host "  Status       : LISTENING on 0.0.0.0:$port" -ForegroundColor Green
Write-Host "  Save Folder  : $outDir"
Write-Host "  Existing HIT : $($srv.ExistingCount()) XML file(s) indexed (auto-dedup)"
Write-Host "  Secret Token : $(if ($token) { '***set***' } else { '(none)' })"
if ($fwOk) {
    Write-Host "  Firewall     : TCP $port ALLOWED" -ForegroundColor Green
} else {
    Write-Host "  Firewall     : could not auto-add rule (run as Admin once if worker PCs cannot connect)" -ForegroundColor Yellow
}
Write-Host ''
Write-Host '  Worker PCs (HUB_WORKER_SEND.bat or App) should connect to:' -ForegroundColor Cyan
$urls = Get-LocalUrls $port
if ($urls.Count -eq 0) {
    Write-Host "    http://<THIS_PC_IP>:$port" -ForegroundColor White
} else {
    foreach ($u in $urls) {
        Write-Host "    [$($u.Label)] $($u.Url)" -ForegroundColor White
    }
}
Write-Host '================================================================' -ForegroundColor Cyan
Write-Host '  Waiting for HIT XMLs from workers... (Ctrl+C to stop)' -ForegroundColor DarkGray
Write-Host ''

try {
    $srv.StartBlocking()
} finally {
    $srv.Stop()
}
