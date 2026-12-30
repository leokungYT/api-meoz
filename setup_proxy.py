# -*- coding: utf-8 -*-
"""Interactive 1-click Proxy Setup for Leo API (api-meoz).

Supports:
  1. Nettify Quick Setup: just enter Username + Password (auto-generates & tests!)
  2. Import from Windows Clipboard (Copy All from Nettify Sticky 300 lines / Webshare)
  3. Manual paste line-by-line
  4. Live test current saved proxy
Saves cleanly into bin/chan-proxy/web_proxies.txt (highest priority) + bin/proxy.txt,
clears conflicting old *.txt files in bin/chan-proxy/, and live-tests the proxy
against api.ipify.org and LINE Rangers API (rangers-api.line-apps.com).
"""
from __future__ import annotations

import glob
import os
import re
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
BIN_DIR = os.path.join(HERE, "bin")
CHAN_DIR = os.path.join(BIN_DIR, "chan-proxy")
CHAN_OUT = os.path.join(CHAN_DIR, "web_proxies.txt")
DEFAULT_OUT = os.path.join(BIN_DIR, "proxy.txt")


def read_clipboard() -> str:
    try:
        r = subprocess.run(
            [
                "powershell", "-NoProfile", "-Command",
                "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; Get-Clipboard -Raw",
            ],
            capture_output=True, timeout=8,
        )
        raw = r.stdout or b""
        txt = raw.decode("utf-8", errors="ignore").strip()
        if txt:
            return txt
    except Exception:
        pass
    try:
        import tkinter as tk
        root = tk.Tk()
        root.withdraw()
        txt = str(root.clipboard_get() or "").strip()
        root.destroy()
        return txt
    except Exception:
        return ""


def normalize_line(raw: str, default_proto: str = "http") -> str | None:
    s = (raw or "").strip()
    if not s or s.startswith(("#", ";")):
        return None
    if " " in s or "\t" in s or ":" not in s:
        return None
    if "://" in s:
        return s
    if "@" in s:
        return f"{default_proto}://{s}"
    parts = s.split(":")
    if len(parts) == 4:
        h, p, u, pw = parts
        if p.isdigit():
            return f"{default_proto}://{u}:{pw}@{h}:{p}"
    if len(parts) == 2 and parts[1].isdigit():
        return f"{default_proto}://{s}"
    return None


def parse_lines(raw_text: str, default_proto: str = "http") -> list[str]:
    seen = set()
    out = []
    for ln in (raw_text or "").splitlines():
        norm = normalize_line(ln, default_proto=default_proto)
        if norm and norm not in seen:
            seen.add(norm)
            out.append(norm)
    return out


def save_proxies(lines: list[str]) -> None:
    os.makedirs(CHAN_DIR, exist_ok=True)
    for old_fp in glob.glob(os.path.join(CHAN_DIR, "*.txt")):
        try:
            os.remove(old_fp)
        except OSError:
            pass
    body = "\n".join(lines) + "\n"
    with open(CHAN_OUT, "w", encoding="utf-8", newline="\n") as fw:
        fw.write(body)
    with open(DEFAULT_OUT, "w", encoding="utf-8", newline="\n") as fw:
        fw.write(body)


def test_proxy(proxy_url: str) -> None:
    masked = re.sub(r"://[^@]+@", "://***@", proxy_url)
    print(f"\n[TEST] Testing proxy: {masked} ...")
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
    )
    t0 = time.monotonic()
    try:
        req = urllib.request.Request("https://api.ipify.org", headers={"User-Agent": "LGR-Setup/1.0"})
        with opener.open(req, timeout=12) as r:
            ip = r.read().decode("utf-8", "replace").strip()
            ms = int((time.monotonic() - t0) * 1000)
            print(f"  [OK] Proxy connected! Exit IP: {ip} ({ms} ms)")
    except Exception as exc:
        print(f"  [FAIL] IP test failed: {exc}")
        return

    t1 = time.monotonic()
    try:
        req2 = urllib.request.Request(
            "https://rangers-api.line-apps.com/v12.4/home",
            headers={
                "User-Agent": "LGRGS/12.4.6 (Linux; U; Android 12; en-US; SM-S9260 Build/V417IR)",
                "app-version": "LGRGS/12.4.6;android/12",
                "uselgc": "true",
                "nation-code": "TH",
                "Cookie": "LF_AC=dummy; udid=00000000000000000000000000000000",
            },
        )
        with opener.open(req2, timeout=12) as r2:
            ms2 = int((time.monotonic() - t1) * 1000)
            print(f"  [OK] LINE Rangers API reachable! (HTTP {r2.status}, {ms2} ms)")
    except urllib.error.HTTPError as he:
        ms2 = int((time.monotonic() - t1) * 1000)
        if he.code == 401:
            print(f"  [OK] LINE Rangers API reachable! (Clean IP, no 403 block, {ms2} ms)")
        elif he.code == 403:
            print(f"  [WARN] This IP returned HTTP 403 from LINE Rangers ({ms2} ms)")
        else:
            print(f"  [INFO] LINE Rangers API returned HTTP {he.code} ({ms2} ms)")
    except Exception as exc:
        print(f"  [WARN] Could not reach LINE Rangers API: {exc}")


def main() -> int:
    print("=" * 62)
    print("   LEO API - Auto Proxy Setup (Nettify / Webshare / General)")
    print("=" * 62)
    print()
    print("  Choose setup mode:")
    print("    [1] Nettify Quick Setup (just enter Username + Password) <-- Easiest!")
    print("    [2] Import from Clipboard (after Copy All from Nettify/Webshare)")
    print("    [3] Paste proxies manually (type END when done)")
    print("    [4] Test current saved proxy")
    print()
    choice = input("  Select (1 / 2 / 3 / 4) [default = 1]: ").strip() or "1"

    if choice == "4":
        src = CHAN_OUT if os.path.isfile(CHAN_OUT) else DEFAULT_OUT
        if not os.path.isfile(src):
            print("\n[!] No proxy file found yet. Run option [1] or [2] first.")
            return 1
        lines = parse_lines(open(src, encoding="utf-8", errors="ignore").read())
        print(f"\n[INFO] Found {len(lines):,} proxy line(s) in {os.path.relpath(src, HERE)}")
        if lines:
            test_proxy(lines[0])
        return 0

    lines: list[str] = []
    if choice == "1":
        print()
        u = input("  Nettify Username : ").strip()
        p = input("  Nettify Password : ").strip()
        host = input("  Server Host:Port [default = eu.nettify.xyz:8080]: ").strip() or "eu.nettify.xyz:8080"
        if not u or not p:
            print("\n[!] Username and Password are required.")
            return 1
        host = re.sub(r"^https?://", "", host, flags=re.IGNORECASE).strip("/")
        if ":" not in host:
            host = f"{host}:8080"
        lines = [f"http://{u}:{p}@{host}"]
    elif choice == "2":
        raw_text = read_clipboard()
        if not raw_text:
            print("\n[!] Clipboard is empty. Click [ Copy All ] first, then retry.")
            return 1
        lines = parse_lines(raw_text, default_proto="http")
    elif choice == "3":
        print("\nPaste proxy lines below (type END on a new line when finished):")
        buf = []
        while True:
            try:
                ln = input()
            except EOFError:
                break
            if ln.strip().upper() == "END":
                break
            buf.append(ln)
        lines = parse_lines("\n".join(buf), default_proto="http")
    else:
        print("\n[!] Please enter 1, 2, 3, or 4.")
        return 1

    if not lines:
        print("\n[!] No valid proxy lines found.")
        return 1

    save_proxies(lines)
    print(f"\n[OK] Saved {len(lines):,} proxy line(s)!")
    print(f"     -> {os.path.relpath(CHAN_OUT, HERE)}")
    print(f"     -> {os.path.relpath(DEFAULT_OUT, HERE)}")

    test_proxy(lines[0])
    print("\n" + "=" * 62)
    print("  DONE! Close this window and start/restart WEB.bat.")
    print("=" * 62)
    return 0


if __name__ == "__main__":
    sys.exit(main())
