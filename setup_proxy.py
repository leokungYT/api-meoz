# -*- coding: utf-8 -*-
"""Interactive 1-click Proxy Setup for Leo API (api-meoz).

Supports:
  1. Auto-paste from Windows Clipboard (Copy All from Nettify / Webshare / any proxy panel)
  2. Manual Nettify / Residential generator (or paste single line)
Saves cleanly into bin/chan-proxy/web_proxies.txt (highest priority) + bin/proxy.txt,
clears conflicting old *.txt files in bin/chan-proxy/, and live-tests the first proxy
against both api.ipify.org and LINE Rangers API (rangers-api.line-apps.com).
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
            ["powershell", "-NoProfile", "-Command", "Get-Clipboard -Raw"],
            capture_output=True, text=True, timeout=8,
        )
        return (r.stdout or "").strip()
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
        # host:port:user:pass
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
    # Remove old *.txt in bin/chan-proxy so old Webshare/expired lists never mix in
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
    print(f"\n[TEST] กำลังทดสอบ Proxy: {re.sub(r'://[^@]+@', '://***@', proxy_url)} ...")
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
    )
    # 1) Check external IP
    t0 = time.monotonic()
    try:
        req = urllib.request.Request("https://api.ipify.org", headers={"User-Agent": "LGR-Setup/1.0"})
        with opener.open(req, timeout=12) as r:
            ip = r.read().decode("utf-8", "replace").strip()
            ms = int((time.monotonic() - t0) * 1000)
            print(f"  ✓ ต่อเน็ตผ่าน Proxy สำเร็จ! IP ขาออก: {ip} ({ms} ms)")
    except Exception as exc:
        print(f"  ✗ ทดสอบ IP ไม่ผ่าน: {exc}")
        return

    # 2) Check LINE Rangers API reachability (401 = clean IP, 403 = IP blocked)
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
            print(f"  ✓ เข้าเซิร์ฟเวอร์ LINE Rangers ได้ปกติ! (HTTP {r2.status}, {ms2} ms)")
    except urllib.error.HTTPError as he:
        ms2 = int((time.monotonic() - t1) * 1000)
        if he.code == 401:
            print(f"  ✓ เข้าเซิร์ฟเวอร์ LINE Rangers ได้ปกติ! (IP สะอาด ไม่โดนบล็อก 403, {ms2} ms)")
        elif he.code == 403:
            print(f"  ⚠ IP นี้ติด HTTP 403 จาก LINE Rangers ({ms2} ms) — แนะนำเปลี่ยนประเทศหรือสร้าง Sticky หลายบรรทัด")
        else:
            print(f"  ℹ LINE Rangers ตอบ HTTP {he.code} ({ms2} ms)")
    except Exception as exc:
        print(f"  ⚠ ต่อ LINE Rangers ไม่ได้: {exc}")


def main() -> int:
    print("=" * 62)
    print("   LEO API - ตั้งค่า Proxy อัตโนมัติ (Nettify / Webshare / ทั่วไป)")
    print("=" * 62)
    print()
    print("  วิธีตั้งค่าในเว็บ Nettify (แนะนำ):")
    print("    • Session Type : Sticky")
    print("    • Rotation     : 1 หรือ 3 (นาที)")
    print("    • Count        : 300 (หรือ 500)")
    print("    • Protocol     : HTTP")
    print("    • Proxy Format : user:pass@ip:port")
    print("    • แล้วกดปุ่ม [ Copy All ] จากเว็บ Nettify")
    print()
    print("  เลือกวิธีใส่ Proxy:")
    print("    [1] ดึงจาก Clipboard ทันที (หลังกด Copy All)  <-- แนะนำ!")
    print("    [2] วางไฟล์/พิมพ์ Proxy เองทีละบรรทัด (พิมพ์ END เมื่อเสร็จ)")
    print("    [3] ทดสอบ Proxy ปัจจุบันที่มีอยู่แล้ว")
    print()
    choice = input("  เลือก (1 / 2 / 3) [ค่าเริ่มต้น = 1]: ").strip() or "1"

    if choice == "3":
        src = CHAN_OUT if os.path.isfile(CHAN_OUT) else DEFAULT_OUT
        if not os.path.isfile(src):
            print("\n[!] ยังไม่มีไฟล์ Proxy — กรุณาเลือกข้อ 1 เพื่อตั้งค่าก่อนครับ")
            return 1
        lines = parse_lines(open(src, encoding="utf-8", errors="ignore").read())
        print(f"\n[INFO] พบ {len(lines)} บรรทัดใน {os.path.relpath(src, HERE)}")
        if lines:
            test_proxy(lines[0])
        return 0

    raw_text = ""
    if choice == "1":
        raw_text = read_clipboard()
        if not raw_text:
            print("\n[!] ไม่พบข้อความใน Clipboard — กดปุ่ม Copy All จากเว็บ Nettify ก่อนแล้วลองใหม่ครับ")
            return 1
    elif choice == "2":
        print("\nวางรายการ Proxy แล้วกด Enter (พิมพ์ END บนบรรทัดใหม่เมื่อเสร็จ):")
        buf = []
        while True:
            try:
                ln = input()
            except EOFError:
                break
            if ln.strip().upper() == "END":
                break
            buf.append(ln)
        raw_text = "\n".join(buf)
    else:
        print("\n[!] กรุณาเลือก 1, 2 หรือ 3")
        return 1

    lines = parse_lines(raw_text, default_proto="http")
    if not lines:
        print("\n[!] ไม่พบบรรทัด Proxy ที่ถูกต้อง (รองรับ user:pass@host:port และ host:port:user:pass)")
        return 1

    save_proxies(lines)
    print(f"\n[OK] บันทึก Proxy สำเร็จทั้งหมด {len(lines):,} บรรทัด!")
    print(f"     -> {os.path.relpath(CHAN_OUT, HERE)}")
    print(f"     -> {os.path.relpath(DEFAULT_OUT, HERE)}")
    if len(lines) == 1:
        print("  💡 หมายเหตุ: มี 1 บรรทัด (โหมด Rotating) — แนะนำตั้ง Count = 300 แบบ Sticky จะนิ่งกว่าครับ")

    test_proxy(lines[0])
    print("\n" + "=" * 62)
    print("  เสร็จเรียบร้อย! ปิดหน้านี้แล้วเปิด WEB.bat (หรือรีสตาร์ท WEB.bat) ได้เลยครับ")
    print("=" * 62)
    return 0


if __name__ == "__main__":
    sys.exit(main())
