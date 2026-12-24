# -*- coding: utf-8 -*-
"""HWID-locked expiring license client for LEONARD API (Offline Ed25519 + Online).

Offline Ed25519 Mode (default):
  - Key format: `LEONARD-<urlsafe_base64(8B_hwid + 8B_expires_at + 64B_ed25519_sig)>`
  - Unforgeable without the master Private Key (only the 32B Public Key lives in the EXE)
  - Strictly bound to this PC's hardware ID (HWID)
  - Anti-clock-rollback: fetches real UTC time via HTTPS `Date` headers from
    global servers (Cloudflare / Google / GitHub) + maintains local high-water mark
  - Background watchdog checks expiry every 60 seconds and stops the app immediately
    when time runs out
"""
from __future__ import annotations

import base64
import email.utils
import hashlib
import hmac
import json
import os
import platform
import struct
import subprocess
import sys
import threading
import time
from typing import Any, Dict, Optional, Tuple

for _s in (sys.stdout, sys.stderr):
    try:
        if _s and hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import requests

try:
    import license_config as _cfg
except Exception:
    class _cfg:  # type: ignore
        ENABLED = False
        MODE = "offline"
        PUBLIC_KEY_B64 = ""
        SERVER_URL = ""
        SIGNING_SECRET = ""
        HEARTBEAT_SEC = 60


_ACTIVE_LICENSE: Dict[str, Any] = {}
_LICENSE_LOCK = threading.Lock()
_TIME_SOURCES = (
    "https://www.cloudflare.com/cdn-cgi/trace",
    "https://www.google.com/generate_204",
    "https://api.github.com",
)


def is_license_enforced() -> bool:
    """True when compiled into an EXE with license_config.ENABLED=True, or
    explicitly enabled via LEONARD_LICENSE_ENABLED=1 for testing."""
    if os.environ.get("LEONARD_LICENSE_ENABLED", "").strip() == "1":
        return True
    return bool(getattr(_cfg, "ENABLED", False))


def _license_mode() -> str:
    return (os.environ.get("LEONARD_LICENSE_MODE") or getattr(_cfg, "MODE", "offline") or "offline").strip().lower()


def _public_key_b64() -> str:
    return (os.environ.get("LEONARD_PUBLIC_KEY_B64") or getattr(_cfg, "PUBLIC_KEY_B64", "") or "").strip()


def _server_url() -> str:
    return (os.environ.get("LEONARD_LICENSE_URL") or getattr(_cfg, "SERVER_URL", "") or "").strip().rstrip("/")


def _signing_secret() -> str:
    return (os.environ.get("LEONARD_SIGNING_SECRET") or getattr(_cfg, "SIGNING_SECRET", "") or "").strip()


def _storage_dir() -> str:
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    folder = os.path.join(base, "LeonardAPI")
    os.makedirs(folder, exist_ok=True)
    return folder


def _key_file_path() -> str:
    return os.path.join(_storage_dir(), "license.json")


def _clock_mark_path() -> str:
    return os.path.join(_storage_dir(), ".clk_hwm")


def _read_machine_guid() -> str:
    if platform.system() != "Windows":
        return ""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography") as k:
            val, _ = winreg.QueryValueEx(k, "MachineGuid")
            return str(val or "").strip()
    except Exception:
        return ""


def _read_hardware_uuid() -> str:
    if platform.system() != "Windows":
        return ""
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "(Get-CimInstance Win32_ComputerSystemProduct).UUID"],
            capture_output=True, text=True, timeout=5,
            creationflags=0x08000000,
        )
        out = (r.stdout or "").strip()
        if out and out.upper() not in ("FFFFFFFF-FFFF-FFFF-FFFF-FFFFFFFFFFFF", "NONE"):
            return out
    except Exception:
        pass
    return ""


def _read_cpu_id() -> str:
    if platform.system() != "Windows":
        return ""
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "(Get-CimInstance Win32_Processor | Select-Object -First 1 -ExpandProperty ProcessorId)"],
            capture_output=True, text=True, timeout=5,
            creationflags=0x08000000,
        )
        return (r.stdout or "").strip()
    except Exception:
        return ""


def get_hwid() -> str:
    """Stable machine-bound HWID formatted as XXXX-XXXX-XXXX-XXXX."""
    parts = [
        _read_machine_guid(),
        _read_hardware_uuid(),
        _read_cpu_id(),
        platform.node(),
    ]
    raw = "|".join(p for p in parts if p)
    if not raw:
        raw = f"fallback|{platform.machine()}|{os.getlogin() if hasattr(os, 'getlogin') else 'u'}"
    digest = hashlib.sha256(("LEONARD-HWID-V1|" + raw).encode("utf-8")).hexdigest().upper()[:16]
    return f"{digest[0:4]}-{digest[4:8]}-{digest[8:12]}-{digest[12:16]}"


def _hwid_to_bytes(hwid: str) -> bytes:
    clean = "".join(ch for ch in hwid.strip().upper() if ch in "0123456789ABCDEF")
    if len(clean) != 16:
        raise ValueError("Invalid HWID")
    return bytes.fromhex(clean)


def _update_high_water_mark(ts: int) -> int:
    """Persist the highest observed UTC timestamp so rolling back Windows clock
    can never extend an expired key."""
    hwm = ts
    path = _clock_mark_path()
    try:
        if os.path.isfile(path):
            with open(path, "r", encoding="ascii") as fh:
                old = int(fh.read().strip() or "0")
            if old > hwm:
                hwm = old
    except Exception:
        pass
    try:
        with open(path, "w", encoding="ascii") as fh:
            fh.write(str(hwm))
    except Exception:
        pass
    return hwm


def get_real_utc_now(require_network: bool = True) -> Tuple[Optional[int], str]:
    """Fetch real UTC epoch seconds from trusted HTTPS servers (blocks clock rollback)."""
    for url in _TIME_SOURCES:
        try:
            resp = requests.head(url, timeout=5.0, allow_redirects=False)
            date_hdr = resp.headers.get("Date")
            if date_hdr:
                dt = email.utils.parsedate_to_datetime(date_hdr)
                ts = int(dt.timestamp())
                if ts > 1700000000:
                    return _update_high_water_mark(ts), "network"
        except Exception:
            continue
    if require_network:
        return None, "ไม่สามารถตรวจสอบเวลาจริงจากอินเทอร์เน็ตได้ (กรุณาเช็กการเชื่อมต่อเน็ต)"
    return _update_high_water_mark(int(time.time())), "local"


def verify_offline_key(key: str, hwid: Optional[str] = None,
                       pub_b64: Optional[str] = None,
                       now_ts: Optional[int] = None,
                       require_network_time: bool = True) -> Tuple[bool, str, Dict[str, Any]]:
    """Verify an offline Ed25519-signed `LEONARD-...` key."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    pk_str = (pub_b64 if pub_b64 is not None else _public_key_b64()).strip()
    if not pk_str:
        return False, "ยังไม่ได้ฝัง Public Key ในไฟล์โปรแกรม", {}

    clean_key = key.strip()
    if not clean_key.upper().startswith("LEONARD-"):
        return False, "รูปแบบคีย์ไม่ถูกต้อง (ต้องขึ้นต้นด้วย LEONARD-)", {}

    token = clean_key.split("-", 1)[1].strip()
    pad = "=" * (-len(token) % 4)
    try:
        raw = base64.urlsafe_b64decode(token + pad)
    except Exception:
        return False, "คีย์ไม่ถูกต้อง (decode ไม่ได้)", {}

    if len(raw) != 80:
        return False, "คีย์ไม่ถูกต้อง (ขนาดไม่ครบ)", {}

    payload = raw[:16]
    sig = raw[16:]
    key_hwid_bytes = payload[:8]
    (expires_at,) = struct.unpack(">Q", payload[8:16])

    try:
        pub_key = Ed25519PublicKey.from_public_bytes(base64.b64decode(pk_str))
        pub_key.verify(sig, payload)
    except Exception:
        return False, "คีย์ไม่ถูกต้องหรือถูกดัดแปลง (Invalid Signature)", {}

    my_hwid = (hwid or get_hwid()).strip().upper()
    try:
        my_hwid_bytes = _hwid_to_bytes(my_hwid)
    except Exception:
        return False, "อ่านค่า HWID เครื่องไม่สำเร็จ", {}

    if not hmac.compare_digest(key_hwid_bytes, my_hwid_bytes):
        return False, "คีย์นี้ถูกล็อกไว้สำหรับเครื่องอื่น (HWID ไม่ตรงกัน)", {}

    if now_ts is None:
        real_now, src = get_real_utc_now(require_network=require_network_time)
        if real_now is None:
            return False, src, {}
        now_ts = real_now

    if now_ts >= expires_at:
        return False, "คีย์หมดอายุแล้ว (Expired) — กรุณาติดต่อขอต่อเวลา", {
            "expires_at": expires_at,
            "server_ts": now_ts,
        }

    return True, "OK", {
        "ok": True,
        "key": clean_key,
        "hwid": my_hwid,
        "expires_at": expires_at,
        "remaining_sec": expires_at - now_ts,
        "server_ts": now_ts,
    }


def verify_server_signature(data: Dict[str, Any], secret: str, expected_key: str,
                            expected_hwid: str, sent_ts: int) -> Tuple[bool, str]:
    """Verify HMAC-SHA256 signature and replay window on an online server response."""
    if not data.get("ok"):
        return False, str(data.get("err") or "การยืนยันคีย์ไม่ผ่าน")
    key = str(data.get("key") or "").upper()
    hwid = str(data.get("hwid") or "").upper()
    expires_at = int(data.get("expires_at") or 0)
    server_ts = int(data.get("server_ts") or 0)
    client_ts = int(data.get("client_ts") or 0)
    got_sig = str(data.get("sig") or "").lower()

    if key != expected_key.upper() or hwid != expected_hwid.upper():
        return False, "ข้อมูลคีย์หรือ HWID ไม่ตรงกับเซิร์ฟเวอร์"
    if client_ts != sent_ts:
        return False, "พบการตอบกลับไม่ถูกต้อง (replay mismatch)"
    if server_ts >= expires_at:
        return False, "คีย์หมดอายุแล้ว (Expired)"

    if secret:
        canonical = f"1|{key}|{hwid}|{expires_at}|{server_ts}|{client_ts}"
        expected_sig = hmac.new(
            secret.encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256
        ).hexdigest().lower()
        if not hmac.compare_digest(got_sig, expected_sig):
            return False, "ลายเซ็นจากเซิร์ฟเวอร์ไม่ถูกต้อง (Signature mismatch)"

    return True, "OK"


def verify_key_online(key: str, hwid: Optional[str] = None,
                      endpoint: str = "/api/activate",
                      timeout: float = 12.0) -> Tuple[bool, str, Dict[str, Any]]:
    """Call the online Cloudflare Worker license server."""
    url = _server_url()
    secret = _signing_secret()
    if not url:
        return False, "ยังไม่ได้ตั้งค่า LICENSE_SERVER_URL", {}

    clean_key = key.strip().upper()
    if not clean_key:
        return False, "กรุณากรอก License Key", {}

    my_hwid = (hwid or get_hwid()).strip().upper()
    sent_ts = int(time.time())
    try:
        resp = requests.post(
            f"{url}{endpoint}",
            json={"key": clean_key, "hwid": my_hwid, "ts": sent_ts},
            timeout=timeout,
        )
        data = resp.json()
    except requests.RequestException as exc:
        return False, f"เชื่อมต่อเซิร์ฟเวอร์ตรวจสอบคีย์ไม่ได้: {exc}", {}
    except Exception as exc:
        return False, f"อ่านผลจากเซิร์ฟเวอร์ไม่ได้: {exc}", {}

    ok, msg = verify_server_signature(data, secret, clean_key, my_hwid, sent_ts)
    if not ok:
        return False, msg, data
    return True, "OK", data


def verify_key(key: str, hwid: Optional[str] = None,
               is_heartbeat: bool = False) -> Tuple[bool, str, Dict[str, Any]]:
    """Dispatch verification to Offline Ed25519 or Online server mode."""
    if _license_mode() == "online":
        return verify_key_online(
            key, hwid=hwid,
            endpoint="/api/heartbeat" if is_heartbeat else "/api/activate",
        )
    return verify_offline_key(
        key, hwid=hwid,
        require_network_time=not is_heartbeat,
    )


def load_saved_key() -> str:
    try:
        with open(_key_file_path(), "r", encoding="utf-8") as fh:
            d = json.load(fh)
        return str(d.get("key") or "").strip()
    except Exception:
        return ""


def save_key(key: str) -> None:
    try:
        with open(_key_file_path(), "w", encoding="utf-8") as fh:
            json.dump({"key": key.strip(), "saved_at": int(time.time())}, fh)
    except Exception:
        pass


def format_remaining(seconds: int) -> str:
    sec = max(0, int(seconds))
    d, rem = divmod(sec, 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    parts = []
    if d:
        parts.append(f"{d} วัน")
    if h or d:
        parts.append(f"{h} ชม.")
    parts.append(f"{m} นาที")
    return " ".join(parts)


def get_active_license() -> Dict[str, Any]:
    with _LICENSE_LOCK:
        if not _ACTIVE_LICENSE:
            return {"enforced": is_license_enforced(), "ok": not is_license_enforced()}
        info = dict(_ACTIVE_LICENSE)
        now = int(time.time())
        exp = int(info.get("expires_at") or 0)
        info["remaining_sec"] = max(0, exp - now)
        info["remaining_text"] = format_remaining(info["remaining_sec"])
        return info


def _prompt_key_gui(hwid: str, last_err: str = "") -> Optional[str]:
    """Show a sleek Tkinter activation dialog with 1-click Copy HWID button."""
    try:
        import tkinter as tk
    except Exception:
        return None

    result = {"key": None}
    root = tk.Tk()
    root.title("LEONARD API — ยืนยัน License Key")
    root.geometry("500x300")
    root.resizable(False, False)
    root.configure(bg="#0f172a")

    tk.Label(root, text="🔑 LEONARD API — เปิดใช้งานโปรแกรม",
             font=("Segoe UI", 13, "bold"), fg="#f8fafc", bg="#0f172a").pack(pady=(16, 6))

    hw_frame = tk.Frame(root, bg="#1e293b", padx=10, pady=8)
    hw_frame.pack(fill="x", padx=24, pady=(2, 8))
    tk.Label(hw_frame, text=f"HWID เครื่องนี้:  {hwid}",
             font=("Consolas", 10, "bold"), fg="#38bdf8", bg="#1e293b").pack(side="left")

    copy_btn = tk.Button(hw_frame, text="📋 คัดลอก HWID", bg="#0284c7", fg="#fff",
                         font=("Segoe UI", 9, "bold"), relief="flat", padx=8, pady=2)

    def _copy_hw():
        root.clipboard_clear()
        root.clipboard_append(hwid)
        root.update()
        copy_btn.config(text="✓ คัดลอกแล้ว!", bg="#16a34a")
        root.after(1500, lambda: copy_btn.config(text="📋 คัดลอก HWID", bg="#0284c7"))

    copy_btn.config(command=_copy_hw)
    copy_btn.pack(side="right")

    tk.Label(root, text="ส่ง HWID ด้านบนให้ผู้ขายเพื่อรับคีย์ LEONARD-... แล้วนำมาวางด้านล่าง",
             font=("Segoe UI", 9), fg="#94a3b8", bg="#0f172a").pack(pady=(0, 6))

    if last_err:
        tk.Label(root, text=last_err, font=("Segoe UI", 9, "bold"),
                 fg="#f87171", bg="#0f172a", wraplength=450).pack(pady=(0, 4))

    ent = tk.Entry(root, font=("Consolas", 11), width=42, justify="center",
                   bg="#1e293b", fg="#f8fafc", insertbackground="#f8fafc", relief="flat")
    ent.pack(ipady=7, pady=6, padx=24)
    ent.insert(0, load_saved_key() or "")
    ent.focus_set()

    def _ok(_ev=None):
        val = ent.get().strip()
        if val:
            result["key"] = val
            root.destroy()

    def _cancel():
        root.destroy()

    btn_row = tk.Frame(root, bg="#0f172a")
    btn_row.pack(pady=12)
    tk.Button(btn_row, text="ยืนยันคีย์", command=_ok, width=15,
              bg="#2563eb", fg="#fff", font=("Segoe UI", 10, "bold"), relief="flat").pack(side="left", padx=6, ipady=4)
    tk.Button(btn_row, text="ออก", command=_cancel, width=10,
              bg="#334155", fg="#e2e8f0", font=("Segoe UI", 10), relief="flat").pack(side="left", padx=6, ipady=4)

    root.bind("<Return>", _ok)
    root.protocol("WM_DELETE_WINDOW", _cancel)
    root.mainloop()
    return result["key"]


def _prompt_key_console(hwid: str, last_err: str = "") -> Optional[str]:
    print("=" * 60)
    print("  LEONARD API — License Activation")
    print(f"  HWID เครื่องนี้: {hwid}")
    if last_err:
        print(f"  [!] {last_err}")
    print("=" * 60)
    try:
        val = input("วางคีย์ LEONARD-... ที่ได้รับ: ").strip()
        return val or None
    except (EOFError, KeyboardInterrupt):
        return None


def _start_heartbeat(key: str, hwid: str) -> None:
    interval = max(30, int(getattr(_cfg, "HEARTBEAT_SEC", 60) or 60))

    def _loop():
        net_fails = 0
        while True:
            time.sleep(interval)
            ok, msg, data = verify_key(key, hwid=hwid, is_heartbeat=True)
            if ok:
                net_fails = 0
                with _LICENSE_LOCK:
                    _ACTIVE_LICENSE.update({
                        "ok": True,
                        "key": key,
                        "hwid": hwid,
                        "expires_at": int(data.get("expires_at") or 0),
                    })
                continue
            if "เชื่อมต่อเซิร์ฟเวอร์" in msg and net_fails < 3:
                net_fails += 1
                continue
            print(f"\n[LICENSE] หยุดทำงานทันที: {msg}", flush=True)
            os._exit(2)

    threading.Thread(target=_loop, daemon=True, name="license-heartbeat").start()


def assert_runtime_ok() -> None:
    """Fast scattered license guard (<1ms) called inside core job entrypoints.

    Re-checks the Ed25519 signature, HWID, and high-water-mark expiry so
    patching only startup `require_license()` is not sufficient.
    """
    if not is_license_enforced():
        return
    with _LICENSE_LOCK:
        key = str(_ACTIVE_LICENSE.get("key") or "") or load_saved_key()
        hwid = str(_ACTIVE_LICENSE.get("hwid") or "") or get_hwid()
    if not key:
        raise RuntimeError("ไม่พบ License Key — กรุณาเปิดโปรแกรมใหม่เพื่อยืนยันคีย์")
    if _license_mode() == "online":
        with _LICENSE_LOCK:
            exp = int(_ACTIVE_LICENSE.get("expires_at") or 0)
            ok_flag = bool(_ACTIVE_LICENSE.get("ok"))
        now = _update_high_water_mark(int(time.time()))
        if not ok_flag or now >= exp:
            raise RuntimeError("License หมดอายุหรือถูกระงับการใช้งาน")
        return
    ok, msg, _ = verify_offline_key(key, hwid=hwid, require_network_time=False)
    if not ok:
        raise RuntimeError(f"License check failed: {msg}")


def require_license() -> Dict[str, Any]:
    """Block startup until a valid HWID-bound LEONARD key is verified."""
    if not is_license_enforced():
        return {"enforced": False, "ok": True}

    hwid = get_hwid()
    saved = load_saved_key()
    last_err = ""

    if saved and saved.upper().startswith("LEONARD-"):
        ok, msg, data = verify_key(saved, hwid=hwid, is_heartbeat=False)
        if ok:
            with _LICENSE_LOCK:
                _ACTIVE_LICENSE.update({
                    "enforced": True,
                    "mode": _license_mode(),
                    "ok": True,
                    "key": saved,
                    "hwid": hwid,
                    "expires_at": int(data.get("expires_at") or 0),
                })
            _start_heartbeat(saved, hwid)
            rem = format_remaining(int(data.get("remaining_sec") or 0))
            print(f"[LICENSE] OK ({saved[:16]}...) · เหลือเวลา {rem}", flush=True)
            return get_active_license()
        last_err = msg

    for _ in range(5):
        entered = _prompt_key_gui(hwid, last_err)
        if entered is None and sys.stdin and sys.stdin.isatty():
            entered = _prompt_key_console(hwid, last_err)
        if not entered:
            print("[LICENSE] ยกเลิกการยืนยันคีย์ — ปิดโปรแกรม", flush=True)
            sys.exit(1)
        ok, msg, data = verify_key(entered, hwid=hwid, is_heartbeat=False)
        if ok:
            save_key(entered)
            with _LICENSE_LOCK:
                _ACTIVE_LICENSE.update({
                    "enforced": True,
                    "mode": _license_mode(),
                    "ok": True,
                    "key": entered,
                    "hwid": hwid,
                    "expires_at": int(data.get("expires_at") or 0),
                })
            _start_heartbeat(entered, hwid)
            rem = format_remaining(int(data.get("remaining_sec") or 0))
            print(f"[LICENSE] เปิดใช้งานสำเร็จ · เหลือเวลา {rem}", flush=True)
            return get_active_license()
        last_err = msg

    print(f"[LICENSE] ยืนยันคีย์ไม่สำเร็จ: {last_err}", flush=True)
    sys.exit(1)
