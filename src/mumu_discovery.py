# -*- coding: utf-8 -*-
import os
import time
import threading
import subprocess
import configparser
from datetime import datetime

import requests
from colorama import Fore, Style
from ppadb.client import Client as AdbClient

from src.config import (
    _winreg, _no_window, _dlog,
    _ADB_PATH, _ADB_RETRY_COUNT, _ADB_RETRY_DELAY,
    LINKURL_PATH, INTERNAL_SERVER_URL, BIN_DIR,
    _CALIBRATE_SAMPLES, _CHECK_INTERVAL_MIN, _SLOW_COUNT_TO_RESTART,
)
from src.notify import _notify
from src.runtime_status import tracked_step

_MUMU_NOT_FOUND = "NOT_FOUND"

def _find_mumu_install_folder() -> str | None:
    def _valid(path):
        if not path or not os.path.isdir(path): return False
        return any(os.path.exists(os.path.join(path, m)) for m in [
            "nx_main", os.path.join("nx_main","MuMuNxMain.exe"), os.path.join("nx_main","MuMuManager.exe")])
    if _winreg:
        for kp in [r"SOFTWARE\Netease\MuMuPlayer", r"SOFTWARE\WOW6432Node\Netease\MuMuPlayer",
                   r"SOFTWARE\Netease\MuMuPlayerGlobal", r"SOFTWARE\WOW6432Node\Netease\MuMuPlayerGlobal",
                   r"SOFTWARE\Netease\MuMu Player 12", r"SOFTWARE\WOW6432Node\Netease\MuMu Player 12"]:
            for hive in [_winreg.HKEY_LOCAL_MACHINE, _winreg.HKEY_CURRENT_USER]:
                try:
                    key = _winreg.OpenKey(hive, kp)
                    for vn in ["InstallDir", "InstallPath", "Path", ""]:
                        try:
                            path, _ = _winreg.QueryValueEx(key, vn)
                            if _valid(path): _winreg.CloseKey(key); return path
                        except: pass
                    _winreg.CloseKey(key)
                except: pass
        for unreg in [r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
                      r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"]:
            for hive in [_winreg.HKEY_LOCAL_MACHINE, _winreg.HKEY_CURRENT_USER]:
                try:
                    key = _winreg.OpenKey(hive, unreg); i = 0
                    while True:
                        try:
                            sn = _winreg.EnumKey(key, i); i += 1
                            if not any(k in sn.lower() for k in ["mumu","mumuplayer","netease"]): continue
                            sub = _winreg.OpenKey(key, sn)
                            for v in ["InstallLocation", "InstallDir", "InstallPath"]:
                                try:
                                    p, _ = _winreg.QueryValueEx(sub, v)
                                    if _valid(p): _winreg.CloseKey(sub); _winreg.CloseKey(key); return p
                                except: pass
                            _winreg.CloseKey(sub)
                        except OSError: break
                    _winreg.CloseKey(key)
                except: pass
    for drive in [l + ":\\" for l in "CDEFGHIJKLMNOPQRSTUVWXYZ" if os.path.exists(l + ":\\")]:
        for sub in [["Program Files","Netease"],["Program Files (x86)","Netease"],
                    ["Netease"],["Games","Netease"],["Games"],[]]:
            for name in ["MuMuPlayer","MuMuPlayerGlobal","MuMu Player 12","MuMuPlayer12"]:
                p = os.path.join(drive, *sub, name)
                if _valid(p): return p
    for proc in ["MuMuNxMain.exe", "MuMuPlayer.exe", "MuMuManager.exe"]:
        try:
            r = subprocess.run(["wmic","process","where",f"name='{proc}'","get","ExecutablePath","/value"],
                               capture_output=True, text=True, timeout=5, startupinfo=_no_window())
            for line in r.stdout.splitlines():
                if "ExecutablePath=" in line:
                    exe = line.split("=",1)[1].strip()
                    if not exe: continue
                    for levels in [2, 1]:
                        path = exe
                        for _ in range(levels): path = os.path.dirname(path)
                        if _valid(path): return path
        except: pass
    try:
        r = subprocess.run(["powershell","-NoProfile","-Command",
                            "Get-Process MuMuNxMain,MuMuPlayer -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Path"],
                           capture_output=True, text=True, timeout=8, startupinfo=_no_window())
        for line in r.stdout.splitlines():
            line = line.strip()
            if not line: continue
            for levels in [2, 1]:
                path = line
                for _ in range(levels): path = os.path.dirname(path)
                if _valid(path): return path
    except: pass
    return None

def _find_mumu_manager() -> str | None:
    folder = _find_mumu_install_folder()
    if folder:
        nx = os.path.join(folder, "nx_main")
        if os.path.isdir(nx): print(f"{Fore.GREEN}[MUMU] พบ MuMu: {nx}{Style.RESET_ALL}"); return nx
    return None

def _save_linkurl(cfg):
    with open(LINKURL_PATH, 'w', encoding='utf-8') as f: cfg.write(f)

def _init_mumu_path():
    try:
        cfg = configparser.ConfigParser(); cfg.read(LINKURL_PATH, encoding='utf-8')
        if not cfg.has_section('link'): cfg.add_section('link')
        val = cfg.get('link', 'PathMumu', fallback='0').strip()
        _exe_suffix = '\\MuMuManager.exe'
        if val.lower().endswith(_exe_suffix.lower()):
            val = val[:-len(_exe_suffix)]; cfg.set('link', 'PathMumu', val); _save_linkurl(cfg)
        if val == _MUMU_NOT_FOUND: return
        if val and val not in ('0', '') and os.path.exists(os.path.join(val, "MuMuManager.exe")): return
        found = _find_mumu_manager()
        if found: cfg.set('link', 'PathMumu', found)
        else:     cfg.set('link', 'PathMumu', _MUMU_NOT_FOUND)
        _save_linkurl(cfg)
    except: pass

def _get_mumu_manager() -> str | None:
    try:
        cfg = configparser.ConfigParser(); cfg.read(LINKURL_PATH, encoding='utf-8')
        val = cfg.get('link', 'PathMumu', fallback='0').strip()
        if val and val not in ('0', _MUMU_NOT_FOUND, '') and os.path.isdir(val): return val
    except: pass
    return None

def _adb_run(device_serial, args, timeout=30):
    try:
        cmd = [_ADB_PATH, "-s", device_serial] + args
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, startupinfo=_no_window())
        return r.returncode == 0
    except Exception as e: print(f"{Fore.RED}[ADB] error: {e}{Style.RESET_ALL}"); return False

_device_baseline: dict = {}
_slow_counter:    dict = {}
_baseline_lock         = threading.Lock()

@tracked_step('เชื่อมต่อ ADB ใหม่')
def _adb_reconnect(device_serial, retries=_ADB_RETRY_COUNT, delay=_ADB_RETRY_DELAY):
    for i in range(1, retries + 1):
        _dlog(f"[ADB] reconnect {device_serial} ครั้งที่ {i}/{retries}...", Fore.YELLOW)
        try:
            subprocess.run([_ADB_PATH, "connect", device_serial],
                           capture_output=True, text=True, timeout=10, startupinfo=_no_window())
            r = subprocess.run([_ADB_PATH, "-s", device_serial, "shell", "echo", "OK"],
                               capture_output=True, text=True, timeout=5, startupinfo=_no_window())
            if "OK" in r.stdout:
                print(f"{Fore.GREEN}[ADB] reconnect {device_serial} สำเร็จ!{Style.RESET_ALL}")
                _notify(f"✅ ADB reconnect {device_serial} สำเร็จ"); return True
        except: pass
        time.sleep(delay)
    _notify(f"❌ ADB reconnect {device_serial} ล้มเหลวทุก {retries} ครั้ง")
    return False

def _get_active_devices_from_server():
    try:
        resp = requests.get(INTERNAL_SERVER_URL, timeout=5)
        if resp.status_code != 200: return []
        return [d["address"] for d in resp.json().get("devices", []) if d.get("status") == "online"]
    except Exception as e: print(f"{Fore.RED}[SCHEDULER] ดึง device ไม่ได้: {e}{Style.RESET_ALL}"); return []

def _wait_device_ready(device_serial, max_wait=120):
    print(f"{Fore.YELLOW}[SCHEDULER] รอ {device_serial} boot...{Style.RESET_ALL}")
    for _ in range(max_wait // 5):
        time.sleep(5)
        try:
            r = subprocess.run([_ADB_PATH, "-s", device_serial, "shell", "echo", "OK"],
                               capture_output=True, text=True, timeout=5, startupinfo=_no_window())
            if "OK" in r.stdout:
                print(f"{Fore.GREEN}[SCHEDULER] {device_serial} boot เสร็จแล้ว!{Style.RESET_ALL}")
                return True
        except: pass
    print(f"{Fore.RED}[SCHEDULER] {device_serial} boot timeout!{Style.RESET_ALL}")
    return False

def _measure_screencap(device_serial):
    start = time.time()
    try:
        subprocess.run([_ADB_PATH, "-s", device_serial, "shell", "screencap", "/dev/null"],
                       capture_output=True, timeout=10, startupinfo=_no_window())
    except: return 999.0
    return time.time() - start

def _calibrate_device(device_serial):
    times = []
    for _ in range(_CALIBRATE_SAMPLES):
        t = _measure_screencap(device_serial)
        if t < 90: times.append(t)
        time.sleep(0.3)
    if not times:
        _device_baseline[device_serial] = {"avg": 1.0, "worst": 1.0, "threshold": 3.0}; return
    avg = sum(times) / len(times); worst = max(times); threshold = max(worst * 3, 0.5)
    _device_baseline[device_serial] = {"avg": round(avg,3), "worst": round(worst,3), "threshold": round(threshold,3)}
    print(f"{Fore.GREEN}[CALIBRATE] {device_serial} → avg={avg:.3f}s | threshold={threshold:.3f}s{Style.RESET_ALL}")

def _is_lagging(device_serial):
    if device_serial not in _device_baseline: _calibrate_device(device_serial)
    threshold = _device_baseline[device_serial]["threshold"]
    elapsed   = _measure_screencap(device_serial)
    if elapsed >= threshold: _slow_counter[device_serial] = _slow_counter.get(device_serial, 0) + 1
    else:                    _slow_counter[device_serial] = 0
    return _slow_counter.get(device_serial, 0) >= _SLOW_COUNT_TO_RESTART

def _serial_to_vmindex(serial: str) -> int | None:
    try:
        port = int(serial.rsplit(":", 1)[1])
        diff = port - 16384
        if diff >= 0 and diff % 32 == 0: return diff // 32
    except: pass
    return None

def _reboot_flag_path(serial: str) -> str:
    safe = serial.replace(":", "_").replace(".", "_")
    return os.path.join(BIN_DIR, "process", f"reboot_{safe}.flag")

def _request_reboot(serial: str):
    try:
        os.makedirs(os.path.join(BIN_DIR, "process"), exist_ok=True)
        with open(_reboot_flag_path(serial), 'w') as f: f.write(serial)
    except Exception as e: print(f"{Fore.RED}[REBOOT] เขียน flag ไม่ได้: {e}{Style.RESET_ALL}")

def _is_reboot_pending(serial: str) -> bool: return os.path.exists(_reboot_flag_path(serial))

def _clear_reboot_flag(serial: str):
    try: os.remove(_reboot_flag_path(serial))
    except: pass

@tracked_step('รีบูตเครื่องจำลองและรอพร้อมใช้งาน')
def _execute_pending_reboot(serial: str) -> bool:
    if not _is_reboot_pending(serial): return False
    _clear_reboot_flag(serial)
    _notify(f"🔄 บอทหยุดแล้ว — กำลัง reboot {serial}...")
    mumu_path = _get_mumu_manager()
    vmindex   = _serial_to_vmindex(serial)
    if mumu_path and vmindex is not None:
        try:
            r = subprocess.run([os.path.join(mumu_path, "MuMuManager.exe"), "control", "-v", str(vmindex), "restart"],
                               capture_output=True, text=True, timeout=30, startupinfo=_no_window())
            if r.returncode == 0:
                time.sleep(15)
                subprocess.run([_ADB_PATH, "connect", serial], capture_output=True, timeout=10, startupinfo=_no_window())
                if _wait_device_ready(serial, max_wait=120):
                    _device_baseline.pop(serial, None); _slow_counter[serial] = 0
                    _calibrate_device(serial); _notify(f"✅ {serial} reboot เสร็จ บอทจะทำงานต่อเอง"); return True
                _request_reboot(serial)
                _notify(f"❌ {serial} boot timeout"); return False
        except Exception as e: print(f"{Fore.RED}[REBOOT] error: {e}{Style.RESET_ALL}")
    _adb_run(serial, ["shell", "reboot"]); time.sleep(30)
    if _wait_device_ready(serial, max_wait=120):
        _notify(f"✅ {serial} reboot เสร็จ (fallback)"); return True
    _request_reboot(serial)
    _notify(f"❌ {serial} reboot fallback ล้มเหลว"); return False

def _do_reboot(serial): _notify(f"⏳ {serial} — ขอ reboot รอบอททำงานรอบนี้ให้เสร็จก่อน..."); _request_reboot(serial); return True

def _scheduler_loop():
    time.sleep(60)
    for serial in _get_active_devices_from_server(): _calibrate_device(serial)
    while True:
        wait_sec  = _CHECK_INTERVAL_MIN * 60
        next_time = datetime.fromtimestamp(time.time() + wait_sec).strftime("%H:%M:%S")
        print(f"{Fore.CYAN}[SCHEDULER] เช็คครั้งถัดไป {next_time} (อีก {_CHECK_INTERVAL_MIN} นาที){Style.RESET_ALL}")
        time.sleep(wait_sec)
        for serial in (_get_active_devices_from_server() or []):
            if _is_lagging(serial):
                print(f"{Fore.RED}[SCHEDULER] {serial} หน่วง → restart!{Style.RESET_ALL}")
                _do_reboot(serial); time.sleep(10)
            else: print(f"{Fore.GREEN}[SCHEDULER] {serial} ปกติดี ✅{Style.RESET_ALL}")

def start_mumu_scheduler():
    t = threading.Thread(target=_scheduler_loop, daemon=True, name="MumuScheduler"); t.start()
    print(f"{Fore.GREEN}[SCHEDULER] Smart Scheduler เริ่มแล้ว — เช็คทุก {_CHECK_INTERVAL_MIN} นาที{Style.RESET_ALL}")
    return t

def _watchdog_loop(bot_func, dv, name, device_serial):
    while True:
        try:
            _dlog(f"[WATCHDOG] เริ่ม {name}", Fore.GREEN)
            bot_func(dv)
            print(f"{Fore.YELLOW}[WATCHDOG] {name} หยุดทำงาน — restart ใน 5s{Style.RESET_ALL}")
            _notify(f"⚠️ {name} หยุดทำงาน กำลัง restart..."); time.sleep(5)
        except Exception as e:
            err = str(e)
            print(f"{Fore.RED}[WATCHDOG] {name} crash: {err}{Style.RESET_ALL}")
            _notify(f"❌ {name} crash: {err}")
            if any(k in err.lower() for k in ["connection","disconnected","closed","broken","reset","refused"]):
                print(f"{Fore.YELLOW}[WATCHDOG] ADB หลุด — กำลัง reconnect...{Style.RESET_ALL}")
                if device_serial and _adb_reconnect(device_serial):
                    try: dv = AdbClient(host="127.0.0.1", port=5037).device(device_serial)
                    except Exception as ae: print(f"{Fore.RED}[WATCHDOG] สร้าง device ใหม่ไม่ได้: {ae}{Style.RESET_ALL}")
            time.sleep(10)

def start_bot_watchdog(bot_func, dv, name="BOT", device_serial=None):
    if device_serial is None:
        device_serial = getattr(dv, 'serial', None)
    t = threading.Thread(target=_watchdog_loop, args=(bot_func, dv, name, device_serial),
                         daemon=True, name=f"Watchdog-{name}")
    t.start(); return t
