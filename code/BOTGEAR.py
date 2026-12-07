# -*- coding: utf-8 -*-
# ===== Python built-in =====
import os
import sys
import time
import subprocess
import threading
import shutil
import traceback
import random
import re
import hashlib
import json
import math
import multiprocessing as mp
import configparser
from datetime import datetime, timedelta
from collections import Counter
from threading import Lock, Thread
import socket
import logging
import io
import gc

# ===== 3rd Party =====
try:
    import cv2
    import numpy as np
    import requests
    from ppadb.client import Client as AdbClient
    from colorama import init as colorama_init, Fore, Style
    from fastapi import FastAPI, Request, HTTPException, Depends, Body
    from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, StreamingResponse
    from fastapi.staticfiles import StaticFiles
    from fastapi.middleware.cors import CORSMiddleware
    from pydantic import BaseModel
    import uvicorn
    try:
        import pytesseract
        from rapidfuzz import fuzz
        from PIL import ImageGrab
    except ImportError:
        pass
except ImportError as e:
    print(f"Missing Library: {e}")
    print("Please install: pip install fastapi uvicorn requests opencv-python numpy pure-python-adb colorama python-multipart pytesseract rapidfuzz")
    sys.exit(1)

# ===== Init console =====
colorama_init()
try:
    sys.stdout.reconfigure(encoding='utf-8')
except Exception:
    pass
import tempfile
import base64
import locale
import uuid
import platform
import glob
import zipfile
import importlib
import multiprocessing
from concurrent.futures import ThreadPoolExecutor, as_completed
from colorama import Back
try:
    import msvcrt
except ImportError:
    msvcrt = None
try:
    import pyperclip
except ImportError:
    pyperclip = None
try:
    from dotenv import load_dotenv
except ImportError:
    load_dotenv = None
try:
    import questionary
except ImportError:
    questionary = None
try:
    from rich.progress import Progress
except ImportError:
    Progress = None
try:
    import runpy
except ImportError:
    runpy = None


# ===== Initial Setup =====
colorama_init() 
IN_BOT_PROCESS = False
SERVER_PORT = 8000   # จะอ่านจาก config.ini ใหม่หลัง path พร้อม
BOT_PORT = 3000      # จะอ่านจาก config.ini ใหม่หลัง path พร้อม
INTERNAL_SERVER_URL = f"http://127.0.0.1:{SERVER_PORT}/devices"  # URL เช็คจอ

# กำหนด Path
if getattr(sys, 'frozen', False):
    BASE_DIR = os.path.dirname(sys.executable)
else:
    BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

BIN_DIR = os.path.join(BASE_DIR, 'bin')
if not os.path.exists(BIN_DIR): os.makedirs(BIN_DIR)

CONFIG_PATH = os.path.join(BIN_DIR, 'config.ini')
LINKURL_PATH = os.path.join(BIN_DIR, 'LinkURL.ini')
HISTORY_LOG_PATH = os.path.join(BIN_DIR, 'history.log')


# สร้างไฟล์ config ถ้ายังไม่มี
if not os.path.exists(CONFIG_PATH):
    with open(CONFIG_PATH, 'w', encoding='utf-8') as f:
        f.write("[General]\nversion=1.0\ndebug=False\n\n[Bot]\nloop_delay=1\nretry_limit=5")

# สร้างไฟล์ LinkURL ถ้ายังไม่มี พร้อม PathMumu key
if not os.path.exists(LINKURL_PATH):
    with open(LINKURL_PATH, 'w', encoding='utf-8') as f:
        f.write("[link]\nPathMumu = 0\ndiscord_webhook = 0\nURL01= 0\nURL02= 0\nURL03= 0\nURL04= 0\nURL05= 0\n")

# อ่าน Port จาก config.ini (ลูกค้าแก้ได้)
_cfg_ports = configparser.ConfigParser()
_cfg_ports.read(CONFIG_PATH, encoding='utf-8')
SERVER_PORT = _cfg_ports.getint('SETTINGS', 'server_port', fallback=8000)
BOT_PORT    = _cfg_ports.getint('SETTINGS', 'bot_port',    fallback=3000)
INTERNAL_SERVER_URL = f"http://127.0.0.1:{SERVER_PORT}/devices"

# ===== Utils & Core Logic =====
def clear_screen():
    os.system('cls' if os.name == 'nt' else 'clear')

def resource_path(relative_path: str) -> str:
    """Return absolute path for dev and PyInstaller"""
    try:
        base_path = sys._MEIPASS  # type: ignore
    except Exception:
        base_path = os.path.abspath(".")
    return os.path.join(base_path, relative_path)




from datetime import datetime
from colorama import Fore, Style


# ====== CHECK_RETRY BOT  ======
_template_cache = {}
_TEMPLATE_CACHE_MAX = 128  # จำกัดจำนวน template สูงสุดใน cache

def _template_cache_set(key, value):
    """เก็บ template ลง cache พร้อม evict entry เก่าที่สุดเมื่อเกินขีดจำกัด"""
    global _template_cache
    if len(_template_cache) >= _TEMPLATE_CACHE_MAX:
        oldest = next(iter(_template_cache))
        del _template_cache[oldest]
    _template_cache[key] = value

# ─────────────────────────────────────────────────────
# Config — แก้ค่าตรงนี้ได้เลย
# ─────────────────────────────────────────────────────
_DEBUG                 = False     # True = แสดง log ละเอียด, False = แสดงแค่สำคัญ
_GC_EVERY_N            = 100       # เรียก gc ทุกกี่รอบ loop
_GAME_PACKAGE          = "com.linecorp.LGRGS"
_ADB_PATH              = os.path.join(BASE_DIR, 'bin', 'adb', 'adb.exe')
_CHECK_INTERVAL_MIN    = 30        # เช็คความหน่วงทุกกี่นาที
_SLOW_COUNT_TO_RESTART = 5         # หน่วงติดกันกี่ครั้งถึง restart
_CALIBRATE_SAMPLES     = 10        # วัดค่าปกติกี่ครั้งตอนเริ่ม
_ADB_RETRY_COUNT       = 5         # retry reconnect ADB กี่ครั้ง
_ADB_RETRY_DELAY       = 10        # รอกี่วินาทีก่อน retry

def _dlog(msg: str, color=Fore.WHITE):
    """แสดง log เฉพาะตอน _DEBUG = True"""
    if _DEBUG:
        print(f"{color}{msg}{Style.RESET_ALL}")

_gc_loop_counter = 0

def _tick_gc():
    """เรียกทุกรอบ loop — collect GC ทุก _GC_EVERY_N รอบ"""
    global _gc_loop_counter
    _gc_loop_counter += 1
    if _gc_loop_counter % _GC_EVERY_N == 0:
        gc.collect()
        if len(_template_cache) > 64:
            keys = list(_template_cache.keys())
            for k in keys[:len(keys) // 2]:
                del _template_cache[k]
        _dlog(f"[GC] collect รอบ {_gc_loop_counter} — cache เหลือ {len(_template_cache)}", Fore.MAGENTA)

def _get_discord_webhook():
    """อ่าน discord_webhook จาก bin/LinkURL.ini [link] ทุกครั้งที่เรียก"""
    try:
        cfg = configparser.ConfigParser()
        cfg.read(LINKURL_PATH, encoding='utf-8')
        url = cfg.get('link', 'discord_webhook', fallback='0').strip()
        if url and url != '0':
            return url
    except Exception:
        pass
    return None

def _find_mumu_manager() -> str | None:
    """หา folder nx_main ของ MuMu อัตโนมัติจาก default path"""
    candidates = [
        r"C:\Program Files\Netease\MuMuPlayer\nx_main",
        r"C:\Program Files (x86)\Netease\MuMuPlayer\nx_main",
    ]
    for p in candidates:
        if os.path.exists(os.path.join(p, "MuMuManager.exe")):
            return p
    return None

_MUMU_NOT_FOUND = "NOT_FOUND"   # marker บันทึกลง ini เมื่อหาไม่เจอ

def _save_linkurl(cfg):
    with open(LINKURL_PATH, 'w', encoding='utf-8') as f:
        cfg.write(f)

def _init_mumu_path():
    """
    เรียกตอน startup — เช็ค PathMumu ใน LinkURL.ini ทันที
    - ไม่มี key → เพิ่มอัตโนมัติ แล้วสแกนหา path
    - เป็น 0    → สแกนหา path แล้วบันทึก
    - มี path   → ใช้เลย ไม่ต้องสแกน
    PathMumu เก็บเป็น folder nx_main (ไม่มี \\MuMuManager.exe ต่อท้าย)
    """
    try:
        cfg = configparser.ConfigParser()
        cfg.read(LINKURL_PATH, encoding='utf-8')

        if not cfg.has_section('link'):
            cfg.add_section('link')

        val = cfg.get('link', 'PathMumu', fallback='0').strip()

        # migration: ค่าเก่าที่มี \MuMuManager.exe ต่อท้าย → ตัดออก บันทึกใหม่
        _exe_suffix = '\\MuMuManager.exe'
        if val.lower().endswith(_exe_suffix.lower()):
            val = val[:-len(_exe_suffix)]
            cfg.set('link', 'PathMumu', val)
            _save_linkurl(cfg)
            print(f"{Fore.CYAN}[MUMU] migration: ตัด \\MuMuManager.exe ออกจาก PathMumu → {val}{Style.RESET_ALL}")

        # เคยสแกนแล้วไม่เจอ
        if val == _MUMU_NOT_FOUND:
            print(f"{Fore.YELLOW}[MUMU] PathMumu = NOT_FOUND — แก้ไขเองได้ใน LinkURL.ini{Style.RESET_ALL}")
            return

        # มี folder จริงอยู่แล้ว (และมี MuMuManager.exe อยู่ใน folder)
        if val and val not in ('0', '') and os.path.exists(os.path.join(val, "MuMuManager.exe")):
            print(f"{Fore.GREEN}[MUMU] PathMumu โหลดแล้ว: {val}{Style.RESET_ALL}")
            return

        # ยังไม่มี หรือเป็น 0 → สแกนหาเลย
        print(f"{Fore.CYAN}[MUMU] กำลังค้นหา nx_main folder ของ MuMu...{Style.RESET_ALL}")
        found = _find_mumu_manager()
        if found:
            cfg.set('link', 'PathMumu', found)
            _save_linkurl(cfg)
            print(f"{Fore.GREEN}[MUMU] พบ MuMu nx_main → บันทึกลง LinkURL.ini: {found}{Style.RESET_ALL}")
        else:
            cfg.set('link', 'PathMumu', _MUMU_NOT_FOUND)
            _save_linkurl(cfg)
            print(f"{Fore.YELLOW}[MUMU] หา nx_main ของ MuMu ไม่เจอ → บันทึก NOT_FOUND ลง LinkURL.ini{Style.RESET_ALL}")
            print(f"{Fore.YELLOW}[MUMU] แก้ไขเอง: PathMumu = C:\\...\\nx_main{Style.RESET_ALL}")

    except Exception as e:
        print(f"{Fore.RED}[MUMU] _init_mumu_path error: {e}{Style.RESET_ALL}")

def _get_mumu_manager() -> str | None:
    """
    อ่าน PathMumu จาก bin/LinkURL.ini [link]
    คืนค่าเป็น folder nx_main (ไม่มี \\MuMuManager.exe ต่อท้าย)
    - ไม่มี key / เป็น 0  → สแกนหา path อัตโนมัติ
      - เจอ  → บันทึก folder path ใช้เลย
      - ไม่เจอ → บันทึก NOT_FOUND ไว้ ครั้งหน้าไม่ต้องสแกนซ้ำ
    - เป็น NOT_FOUND → ข้ามการสแกน แจ้งเตือนให้ user ตั้งเอง
    - มี folder จริง → ใช้เลย
    """
    try:
        cfg = configparser.ConfigParser()
        cfg.read(LINKURL_PATH, encoding='utf-8')

        if not cfg.has_section('link'):
            cfg.add_section('link')

        val = cfg.get('link', 'PathMumu', fallback='0').strip()

        # migration: ค่าเก่าที่มี \MuMuManager.exe ต่อท้าย → ตัดออก บันทึกใหม่
        _exe_suffix = '\\MuMuManager.exe'
        if val.lower().endswith(_exe_suffix.lower()):
            val = val[:-len(_exe_suffix)]
            cfg.set('link', 'PathMumu', val)
            _save_linkurl(cfg)
            print(f"{Fore.CYAN}[MUMU] migration: ตัด \\MuMuManager.exe ออกจาก PathMumu → {val}{Style.RESET_ALL}")

        # เคยสแกนแล้วไม่เจอ — ไม่สแกนซ้ำ
        if val == _MUMU_NOT_FOUND:
            print(f"{Fore.YELLOW}[MUMU] PathMumu = NOT_FOUND — ตั้งค่า path ใน LinkURL.ini แล้วรันใหม่{Style.RESET_ALL}")
            return None

        # มี folder จริงอยู่แล้ว (และมี MuMuManager.exe อยู่ใน folder)
        if val and val not in ('0', '') and os.path.exists(os.path.join(val, "MuMuManager.exe")):
            return val

        # สแกนหาอัตโนมัติ
        found = _find_mumu_manager()
        if found:
            cfg.set('link', 'PathMumu', found)
            _save_linkurl(cfg)
            print(f"{Fore.GREEN}[MUMU] พบ MuMu nx_main → บันทึกลง LinkURL.ini: {found}{Style.RESET_ALL}")
            return found

        # ไม่เจอ — บันทึก NOT_FOUND ป้องกันสแกนซ้ำครั้งหน้า
        cfg.set('link', 'PathMumu', _MUMU_NOT_FOUND)
        _save_linkurl(cfg)
        print(f"{Fore.YELLOW}[MUMU] หา nx_main ของ MuMu ไม่เจอ → บันทึก NOT_FOUND ลง LinkURL.ini{Style.RESET_ALL}")
        print(f"{Fore.YELLOW}[MUMU] แก้ไขเอง: PathMumu = C:\\...\\nx_main{Style.RESET_ALL}")

    except Exception as e:
        print(f"{Fore.RED}[MUMU] _get_mumu_manager error: {e}{Style.RESET_ALL}")
    return None

def _notify(msg: str):
    """
    ส่งแจ้งเตือนไป Discord
    ดึง webhook URL จาก bin/LinkURL.ini [link] discord_webhook
    ถ้าค่าเป็น 0 หรือว่าง → ไม่ส่ง
    """
    now      = datetime.now().strftime("%H:%M:%S")
    full_msg = f"[BOT {now}] {msg}"
    print(f"{Fore.LIGHTMAGENTA_EX}[NOTIFY] {full_msg}{Style.RESET_ALL}")

    webhook = _get_discord_webhook()
    if not webhook:
        return

    try:
        requests.post(
            webhook,
            json={"username": "BOT NOTIFY", "content": full_msg},
            timeout=5
        )
    except Exception as e:
        print(f"{Fore.RED}[NOTIFY] Discord error: {e}{Style.RESET_ALL}")

def _adb_run(device_serial, args, timeout=30):
    try:
        cmd = [_ADB_PATH, "-s", device_serial] + args
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode == 0
    except Exception as e:
        print(f"{Fore.RED}[ADB] error: {e}{Style.RESET_ALL}")
        return False

def _adb_reconnect(device_serial, retries=_ADB_RETRY_COUNT, delay=_ADB_RETRY_DELAY):
    """
    reconnect ADB เมื่อหลุด
    คืน True ถ้า reconnect สำเร็จ
    """
    for i in range(1, retries + 1):
        _dlog(f"[ADB] reconnect {device_serial} ครั้งที่ {i}/{retries}...", Fore.YELLOW)
        try:
            subprocess.run(
                [_ADB_PATH, "connect", device_serial],
                capture_output=True, text=True, timeout=10
            )
            # เช็คว่าติดมั้ย
            r = subprocess.run(
                [_ADB_PATH, "-s", device_serial, "shell", "echo", "OK"],
                capture_output=True, text=True, timeout=5
            )
            if "OK" in r.stdout:
                print(f"{Fore.GREEN}[ADB] reconnect {device_serial} สำเร็จ!{Style.RESET_ALL}")
                _notify(f"✅ ADB reconnect {device_serial} สำเร็จ")
                return True
        except Exception:
            pass
        time.sleep(delay)

    _notify(f"❌ ADB reconnect {device_serial} ล้มเหลวทุก {retries} ครั้ง")
    return False

def _get_active_devices_from_server():
    """ดึง device list จาก INTERNAL_SERVER_URL"""
    try:
        resp = requests.get(INTERNAL_SERVER_URL, timeout=5)
        if resp.status_code != 200:
            return []
        data = resp.json()
        devices = data.get("devices", [])
        return [d["address"] for d in devices if d.get("status") == "online"]
    except Exception as e:
        print(f"{Fore.RED}[SCHEDULER] ดึง device จาก server ไม่ได้: {e}{Style.RESET_ALL}")
        return []

def _wait_device_ready(device_serial, max_wait=120):
    print(f"{Fore.YELLOW}[SCHEDULER] รอ {device_serial} boot...{Style.RESET_ALL}")
    for _ in range(max_wait // 5):
        time.sleep(5)
        try:
            r = subprocess.run(
                [_ADB_PATH, "-s", device_serial, "shell", "echo", "OK"],
                capture_output=True, text=True, timeout=5
            )
            if "OK" in r.stdout:
                print(f"{Fore.GREEN}[SCHEDULER] {device_serial} boot เสร็จแล้ว!{Style.RESET_ALL}")
                return True
        except Exception:
            pass
    print(f"{Fore.RED}[SCHEDULER] {device_serial} boot timeout!{Style.RESET_ALL}")
    return False

_device_baseline  = {}   # {"serial": {"avg": 0.02, "threshold": 0.06}}
_slow_counter     = {}   # {"serial": 3}

def _measure_screencap(device_serial):
    """วัดเวลา screencap — ยิ่งนานยิ่งหน่วง"""
    start = time.time()
    try:
        subprocess.run(
            [_ADB_PATH, "-s", device_serial, "shell", "screencap", "/dev/null"],
            capture_output=True, timeout=10
        )
    except Exception:
        return 999.0
    return time.time() - start

def _calibrate_device(device_serial):
    """วัดค่าปกติตอนเริ่ม → คำนวณ threshold อัตโนมัติ"""
    # print(f"{Fore.CYAN}[CALIBRATE] วัดค่าปกติของ {device_serial}...{Style.RESET_ALL}")
    times = []
    for i in range(_CALIBRATE_SAMPLES):
        t = _measure_screencap(device_serial)
        if t < 90:
            times.append(t)
            _dlog(f"  ครั้งที่ {i+1}: {t:.3f}s", Fore.WHITE)
        time.sleep(0.3)

    if not times:
        _device_baseline[device_serial] = {"avg": 1.0, "worst": 1.0, "threshold": 3.0}
        print(f"{Fore.RED}[CALIBRATE] วัดไม่ได้ → ใช้ default threshold 3.0s{Style.RESET_ALL}")
        return

    avg       = sum(times) / len(times)
    worst     = max(times)
    threshold = max(worst * 3, 0.5)

    _device_baseline[device_serial] = {
        "avg":       round(avg, 3),
        "worst":     round(worst, 3),
        "threshold": round(threshold, 3),
    }
    print(f"{Fore.GREEN}[CALIBRATE] {device_serial} → avg={avg:.3f}s | worst={worst:.3f}s | threshold={threshold:.3f}s{Style.RESET_ALL}")

def _is_lagging(device_serial):
    """คืน True ถ้า Mumu หน่วงจริง"""
    if device_serial not in _device_baseline:
        _calibrate_device(device_serial)

    threshold = _device_baseline[device_serial]["threshold"]
    elapsed   = _measure_screencap(device_serial)

    _dlog(f"[SMART] {device_serial} screencap={elapsed:.3f}s | threshold={threshold:.3f}s", Fore.CYAN)

    if elapsed >= threshold:
        _slow_counter[device_serial] = _slow_counter.get(device_serial, 0) + 1
        _dlog(f"[SMART] หน่วงติดกัน {_slow_counter[device_serial]}/{_SLOW_COUNT_TO_RESTART} ครั้ง", Fore.YELLOW)
    else:
        _slow_counter[device_serial] = 0

    return _slow_counter.get(device_serial, 0) >= _SLOW_COUNT_TO_RESTART

def _serial_to_vmindex(serial: str) -> int | None:
    """แปลง 127.0.0.1:PORT → vmindex  (สูตร MuMu 12: index = (port-16384)//32)"""
    try:
        port = int(serial.rsplit(":", 1)[1])
        diff = port - 16384
        if diff >= 0 and diff % 32 == 0:
            return diff // 32
    except Exception:
        pass
    return None

def _reboot_flag_path(serial: str) -> str:
    """path ของ flag file สำหรับ serial นี้"""
    safe = serial.replace(":", "_").replace(".", "_")
    return os.path.join(BIN_DIR, "process", f"reboot_{safe}.flag")

def _request_reboot(serial: str):
    """เขียน flag ขอ reboot — บอทจะ reboot หลังทำงานรอบนี้เสร็จ"""
    try:
        os.makedirs(os.path.join(BIN_DIR, "process"), exist_ok=True)
        with open(_reboot_flag_path(serial), 'w') as f:
            f.write(serial)
        print(f"{Fore.YELLOW}[REBOOT] ตั้ง pending flag → {serial}{Style.RESET_ALL}")
    except Exception as e:
        print(f"{Fore.RED}[REBOOT] เขียน flag ไม่ได้: {e}{Style.RESET_ALL}")

def _is_reboot_pending(serial: str) -> bool:
    """คืน True ถ้ามี reboot flag ของ serial นี้อยู่"""
    return os.path.exists(_reboot_flag_path(serial))

def _clear_reboot_flag(serial: str):
    """ลบ flag หลัง reboot เสร็จ"""
    try:
        os.remove(_reboot_flag_path(serial))
    except Exception:
        pass

def _execute_pending_reboot(serial: str) -> bool:
    """
    เรียกหลัง while loop จบ — ถ้ามี flag จะ reboot จริงผ่าน MuMuManager
    คืน True ถ้า reboot สำเร็จ
    """
    if not _is_reboot_pending(serial):
        return False

    _clear_reboot_flag(serial)
    _notify(f"🔄 บอทหยุดแล้ว — กำลัง reboot {serial}...")

    mumu_path = _get_mumu_manager()
    vmindex   = _serial_to_vmindex(serial)

    if mumu_path and vmindex is not None:
        try:
            r = subprocess.run(
                [os.path.join(mumu_path, "MuMuManager.exe"), "control", "-v", str(vmindex), "restart"],
                capture_output=True, text=True, timeout=30
            )
            if r.returncode == 0:
                time.sleep(15)
                subprocess.run([_ADB_PATH, "connect", serial], capture_output=True, timeout=10)
                if _wait_device_ready(serial, max_wait=120):
                    if serial in _device_baseline:
                        del _device_baseline[serial]
                    _slow_counter[serial] = 0
                    _calibrate_device(serial)
                    _notify(f"✅ {serial} reboot เสร็จ บอทจะทำงานต่อเอง")
                    return True
                _notify(f"❌ {serial} boot timeout")
                return False
            print(f"{Fore.YELLOW}[REBOOT] MuMuManager ล้มเหลว: {r.stderr.strip()}{Style.RESET_ALL}")
        except Exception as e:
            print(f"{Fore.RED}[REBOOT] error: {e}{Style.RESET_ALL}")

    # fallback: adb shell reboot
    _adb_run(serial, ["shell", "reboot"])
    time.sleep(30)
    if _wait_device_ready(serial, max_wait=120):
        _notify(f"✅ {serial} reboot เสร็จ (fallback)")
        return True
    _notify(f"❌ {serial} reboot fallback ล้มเหลว")
    return False

def _do_reboot(serial):
    """
    ขอ reboot — ไม่ reboot ทันที แต่เขียน flag ให้บอทรับรู้
    บอทจะ reboot จริงหลังจบรอบงานปัจจุบัน ผ่าน _execute_pending_reboot()
    """
    _notify(f"⏳ {serial} — ขอ reboot รอบอททำงานรอบนี้ให้เสร็จก่อน...")
    _request_reboot(serial)
    return True
    return True

def _scheduler_loop():
    # รอให้ server และ Mumu พร้อมก่อน
    time.sleep(60)

    # calibrate ทุก device ตอนเริ่ม
    devices = _get_active_devices_from_server()
    for serial in devices:
        _calibrate_device(serial)

    while True:
        wait_sec = _CHECK_INTERVAL_MIN * 60
        next_time = datetime.fromtimestamp(time.time() + wait_sec).strftime("%H:%M:%S")
        print(f"{Fore.CYAN}[SCHEDULER] เช็คครั้งถัดไป {next_time} (อีก {_CHECK_INTERVAL_MIN} นาที){Style.RESET_ALL}")
        time.sleep(wait_sec)

        devices = _get_active_devices_from_server()
        if not devices:
            print(f"{Fore.RED}[SCHEDULER] ไม่พบ device ที่ online{Style.RESET_ALL}")
            continue

        print(f"{Fore.CYAN}[SCHEDULER] เช็ค {len(devices)} device...{Style.RESET_ALL}")

        for serial in devices:
            if _is_lagging(serial):
                print(f"{Fore.RED}[SCHEDULER] {serial} หน่วง → restart!{Style.RESET_ALL}")
                _do_reboot(serial)
                time.sleep(10)
            else:
                print(f"{Fore.GREEN}[SCHEDULER] {serial} ปกติดี → ไม่ restart ✅{Style.RESET_ALL}")

def start_mumu_scheduler():
    """เริ่ม Smart Scheduler — เช็คความหน่วงทุก 30 นาที"""
    t = threading.Thread(
        target=_scheduler_loop,
        daemon=True,
        name="MumuScheduler"
    )
    t.start()
    print(f"{Fore.GREEN}[SCHEDULER] Smart Scheduler เริ่มแล้ว — เช็คทุก {_CHECK_INTERVAL_MIN} นาที{Style.RESET_ALL}")
    return t

def _watchdog_loop(bot_func, dv, name, device_serial):
    while True:
        try:
            _dlog(f"[WATCHDOG] เริ่ม {name}", Fore.GREEN)
            bot_func(dv)
            print(f"{Fore.YELLOW}[WATCHDOG] {name} หยุดทำงาน — restart ใน 5s{Style.RESET_ALL}")
            _notify(f"⚠️ {name} หยุดทำงาน กำลัง restart...")
            time.sleep(5)

        except Exception as e:
            err = str(e)
            print(f"{Fore.RED}[WATCHDOG] {name} crash: {err}{Style.RESET_ALL}")
            _notify(f"❌ {name} crash: {err}")

            adb_keywords = ["connection", "disconnected", "closed", "broken", "reset", "refused"]
            if any(k in err.lower() for k in adb_keywords):
                print(f"{Fore.YELLOW}[WATCHDOG] ADB หลุด — กำลัง reconnect...{Style.RESET_ALL}")
                if device_serial and _adb_reconnect(device_serial):
                    try:
                        new_adb = AdbClient(host="127.0.0.1", port=5037)
                        dv = new_adb.device(device_serial)
                        _dlog(f"[WATCHDOG] สร้าง ADB device ใหม่สำเร็จ", Fore.GREEN)
                    except Exception as ae:
                        print(f"{Fore.RED}[WATCHDOG] สร้าง device ใหม่ไม่ได้: {ae}{Style.RESET_ALL}")

            time.sleep(10)

def start_bot_watchdog(bot_func, dv, name="BOT", device_serial=None):
    """
    ใช้แทน Thread(target=check_retry_play,...) ทุกที่
    เพิ่ม device_serial เพื่อให้ reconnect ADB ได้เมื่อหลุด
    """
    t = threading.Thread(
        target=_watchdog_loop,
        args=(bot_func, dv, name, device_serial),
        daemon=True,
        name=f"Watchdog-{name}"
    )
    t.start()
    return t

# ====== [END PATCH] ======
def ImgSearchADB(adb_img, find_img_path, threshold=0.88, method=cv2.TM_CCOEFF_NORMED):
    """
    Template Matching — Color (BGR) + Cache พร้อม Size Limit
    """
    if adb_img is None:
        return []

    # 1. ให้แน่ใจว่าเป็น BGR 3-channel
    if adb_img.ndim == 2:
        adb_src = cv2.cvtColor(adb_img, cv2.COLOR_GRAY2BGR)
    else:
        adb_src = adb_img

    # 2. โหลด template (BGR) จาก cache
    if find_img_path in _template_cache:
        find_img, needle_h, needle_w = _template_cache[find_img_path]
    else:
        find_img = cv2.imread(find_img_path, cv2.IMREAD_COLOR)
        if find_img is None:
            return []
        needle_h, needle_w = find_img.shape[:2]
        _template_cache_set(find_img_path, (find_img, needle_h, needle_w))

    # 3. ถ้าจอเล็กกว่า template → หาไม่เจอแน่
    if adb_src.shape[0] < needle_h or adb_src.shape[1] < needle_w:
        return []

    # 4. Template Matching (BGR)
    try:
        result = cv2.matchTemplate(adb_src, find_img, method)
    except cv2.error:
        return []

    # 5. Fast fail
    _, max_val, _, max_loc = cv2.minMaxLoc(result)
    if max_val < threshold:
        return []

    # 6. คืนจุดที่ match ดีที่สุด
    center_x = max_loc[0] + needle_w // 2
    center_y = max_loc[1] + needle_h // 2
    return [(center_x, center_y)]

_screencap_lock = threading.Lock()
def get_screenshot(dv, retries=3, delay=1.0):
    # [FIX 3] ใช้ lock เพื่อป้องกัน check_retry_play thread และ main loop ยิง screencap ซ้อนกัน
    with _screencap_lock:
        for attempt in range(retries):
            cap = None    # [FIX 1] declare ก่อนเพื่อให้ finally del ได้เสมอ
            image = None  # [FIX 1] declare ก่อนเพื่อให้ finally del ได้เสมอ
            try:
                cap = dv.screencap()
                if not cap:
                    raise ValueError("screencap returned empty")
                image = np.frombuffer(cap, dtype=np.uint8)
                adb_img = cv2.imdecode(image, cv2.IMREAD_COLOR)
                if adb_img is None:
                    raise ValueError("imdecode failed")
                return adb_img
            except Exception as e:
                print(f"{Fore.YELLOW}[WARN] Screen grab failed ({attempt+1}/{retries}): {e}{Style.RESET_ALL}")
                if attempt < retries - 1:
                    time.sleep(delay)
            finally:
                # [FIX 1] บังคับ release bytes ~3MB และ numpy view ทันทีไม่รอ GC
                del cap
                del image
    return None

def is_black_screen_fullmatch(adb_img, black_img_path, diff_threshold=10, match_ratio=0.90):
    """
    เทียบ pixel ทั้งภาพ — resize หน้าจอให้เท่า black.png แล้วเทียบด้วย numpy
    diff_threshold: ยอมให้ pixel ต่างกันได้กี่ค่า (0-255)
    match_ratio: ต้องเหมือนกันกี่ % (0.90 = 90%)
    """
    if adb_img is None:
        return False

    # โหลดจาก Cache เพื่อลด Disk I/O ตอนเช็คสีดำรัวๆ
    if black_img_path in _template_cache:
        black_img, _, _ = _template_cache[black_img_path]
    else:
        black_img = cv2.imread(black_img_path, cv2.IMREAD_COLOR)
        if black_img is None:
            return False
        _template_cache_set(black_img_path, (black_img, black_img.shape[0], black_img.shape[1]))

    # Resize หน้าจอให้เท่า black.png
    resized = cv2.resize(adb_img, (black_img.shape[1], black_img.shape[0]))

    # เทียบ pixel ตรงๆ ทั้งภาพด้วย numpy
    diff = cv2.absdiff(resized, black_img)
    same_pixels = np.sum(np.all(diff <= diff_threshold, axis=2))
    total_pixels = black_img.shape[0] * black_img.shape[1]
    score = same_pixels / total_pixels

    # บังคับลบตัวแปรเพื่อคืน RAM ทันที กัน Memory Leak สะสม
    del resized
    del diff

    # print(f"[DEBUG] black screen score: {score:.4f} (ต้องมากกว่า {match_ratio})")
    return score >= match_ratio

def screenshots_are_identical(img1, img2, threshold=0.90):
    """
    เทียบ 2 ภาพว่าเหมือนกันมั้ย
    """
    if img1 is None or img2 is None:
        return False
    if img1.shape != img2.shape:
        return False
    result = cv2.matchTemplate(img1, img2, cv2.TM_CCOEFF_NORMED)
    _, max_val, _, _ = cv2.minMaxLoc(result)
    del result # บังคับลบเพื่อคืนเมมมอรี่
    return max_val >= threshold

# ====== files fix  ======

if getattr(sys, 'frozen', False):
    # รันจาก .exe → เอาโฟลเดอร์ที่วาง EXE เป็นฐาน
    BASE_DIR = os.path.dirname(sys.executable)
else:
    # รันจาก .py ปกติ
    BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

if getattr(sys, 'frozen', False):
    # รันจาก .exe → เอาโฟลเดอร์ที่วาง EXE เป็นฐาน
    SCRIPT_DIR = os.path.dirname(sys.executable)
else:
    # รันจาก .py ปกติ
    SCRIPT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    
INPUT_DIR  = os.path.join(BASE_DIR, "inputID")
QUEUE_ROOT = os.path.join(BASE_DIR, "bin", "process")
QUEUE_DIR  = os.path.join(QUEUE_ROOT, "queue")
OUTPUT_DIR = os.path.join(BASE_DIR, "outputID")
ERROR_DIR  = os.path.join(OUTPUT_DIR, "error")

file_lock = Lock()
processed_files = set()  # เซตเก็บรายชื่อไฟล์ที่กำลังประมวลผล
clipboard_lock = Lock()

import os, time, shutil
from datetime import datetime

WAIT_TOKEN = "__WAIT__"

def _atomic_move(src: str, dst: str) -> bool:
    """
    ย้ายไฟล์แบบ atomic (ถ้าอยู่ drive เดียวกันจะชัวร์มาก)
    ถ้าข้าม drive จะ fallback ไป shutil.move
    """
    try:
        os.replace(src, dst)  # atomic rename/replace (same filesystem)
        return True
    except OSError:
        try:
            shutil.move(src, dst)
            return True
        except Exception:
            return False

def get_next_input_file(bot_num: int, spin: int = 20, spin_sleep: float = 0.05):
    """
    คืนค่า:
      - path (str)  : ได้ไฟล์แล้ว (อยู่ใน bin/process/botX/)
      - None        : ไม่มีงานจริง ๆ (inputID ว่าง + queue ว่าง)
      - "__WAIT__"  : ยังมีงานอยู่ แต่ชนกัน/จังหวะยังหยิบไม่ได้ ให้ caller sleep แล้ววนใหม่
    """

    # สร้างโฟลเดอร์ที่จำเป็น
    os.makedirs(INPUT_DIR, exist_ok=True)
    os.makedirs(QUEUE_DIR, exist_ok=True)

    process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
    os.makedirs(process_dir, exist_ok=True)

    for _ in range(spin):
        # ----------------------------
        # A) ลองหยิบจาก queue -> botX ก่อน
        # ----------------------------
        try:
            queue_files = sorted(
                f for f in os.listdir(QUEUE_DIR)
                if os.path.isfile(os.path.join(QUEUE_DIR, f))
            )
        except FileNotFoundError:
            queue_files = []

        for fname in queue_files:
            src_q = os.path.join(QUEUE_DIR, fname)
            dst_b = os.path.join(process_dir, fname)
            if _atomic_move(src_q, dst_b):
                return dst_b
            # ถ้าย้ายไม่สำเร็จ แปลว่าไฟล์โดนอีก process หยิบ/หายไปแล้ว -> ลองไฟล์ถัดไป

        # ----------------------------
        # B) ถ้า queue ว่าง -> ย้าย 1 ไฟล์จาก inputID -> queue แล้ววนไปหยิบต่อ
        # ----------------------------
        try:
            input_files = sorted(
                f for f in os.listdir(INPUT_DIR)
                if os.path.isfile(os.path.join(INPUT_DIR, f))
            )
        except FileNotFoundError:
            input_files = []

        if input_files:
            moved_one = False
            for fname in input_files:
                src_in = os.path.join(INPUT_DIR, fname)

                # กันชนชื่อซ้ำใน queue: ถ้ามีชื่อเดียวกันอยู่แล้ว ให้เติม timestamp
                dst_name = fname
                dst_q = os.path.join(QUEUE_DIR, dst_name)
                if os.path.exists(dst_q):
                    name, ext = os.path.splitext(fname)
                    ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
                    dst_name = f"{name}_{ts}{ext}"
                    dst_q = os.path.join(QUEUE_DIR, dst_name)

                if _atomic_move(src_in, dst_q):
                    moved_one = True
                    break  # ย้ายแค่ 1 ไฟล์ต่อรอบตามแนวคิดเดิม

            # ย้ายเข้า queue ได้แล้ว -> วนกลับไป A เพื่อหยิบไป botX ใน call เดียวกัน
            if moved_one:
                continue

            # input มี แต่ย้ายไม่ได้ (เช่น ถูกอีก process ย้ายไปก่อน) -> รอแล้ว spin ต่อ
            time.sleep(spin_sleep)
            continue

        # ----------------------------
        # C) ทั้ง queue ว่าง และ input ว่าง -> ไม่มีงานจริง
        # ----------------------------
        return None

    # ----------------------------
    # ถ้า spin ครบแล้วยังไม่ได้ไฟล์ แต่ input/queue อาจมีการชนกันอยู่
    # ----------------------------
    # เช็คอีกทีว่ามีไฟล์ค้างไหม ถ้ามีให้ WAIT
    try:
        has_queue = any(
            os.path.isfile(os.path.join(QUEUE_DIR, f))
            for f in os.listdir(QUEUE_DIR)
        )
    except Exception:
        has_queue = False

    try:
        has_input = any(
            os.path.isfile(os.path.join(INPUT_DIR, f))
            for f in os.listdir(INPUT_DIR)
        )
    except Exception:
        has_input = False

    if has_queue or has_input:
        return WAIT_TOKEN

    return None

def push_pref_to_emulator(dev_id, user_file, bot_num):
    temp_path = None
    file_still_exists = True
    
    # กำหนด Path ของ ADB ให้ชัดเจน
    adb_path = os.path.join(BASE_DIR, 'bin', 'adb', 'adb.exe')

    try:
        # 1. เช็คว่ามีไฟล์ ADB ไหม (แก้ WinError 2)
        if not os.path.exists(adb_path):
            print(f"{Fore.RED}BOT {bot_num}: Critical Error - ADB not found at: {adb_path}{Style.RESET_ALL}")
            return False, True # return True เพราะไฟล์ข้อมูลยังอยู่ แต่ระบบพัง

        # 2. เช็คว่ามีไฟล์ข้อมูลผู้ใช้ไหม (แก้ File not found)
        if not os.path.exists(user_file):
            #print(f"{Fore.RED}BOT {bot_num}: Input file missing (stolen/deleted): {user_file}{Style.RESET_ALL}")
            file_still_exists = False
            return False, file_still_exists

        # เตรียมไฟล์สำหรับ ADB
        process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
        temp_name = "_LINE_COCOS_PREF_KEY.xml"
        temp_path = os.path.join(process_dir, temp_name)
        
        # ก๊อปปี้ไฟล์ (ใช้ shutil.copy2 เพื่อความชัวร์)
        shutil.copy2(user_file, temp_path)

        # ส่งไฟล์ผ่าน ADB (เพิ่ม capture_output=True เพื่อไม่ให้ Error หลุดถ้า ADB พัง)
        subprocess.run([
            adb_path, "-s", dev_id, "push",
            temp_path, "/sdcard/temp_root_backup.xml"
        ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        subprocess.run([
            adb_path, "-s", dev_id, "shell", "su -c",
            "'cp /sdcard/temp_root_backup.xml /data/data/com.linecorp.LGRGS/shared_prefs/_LINE_COCOS_PREF_KEY.xml'"
        ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        return True, file_still_exists

    except subprocess.CalledProcessError:
        print(f"{Fore.RED}BOT {bot_num}: ADB Command Failed (Check connection/Root permission){Style.RESET_ALL}")
        return False, file_still_exists
        
    except Exception as e:
        print(f"{Fore.RED}BOT {bot_num}: Error in push_pref: {e}{Style.RESET_ALL}")
        return False, file_still_exists
        
    finally:
        try:
            if temp_path and os.path.exists(temp_path):
                os.remove(temp_path)
        except:
            pass

def clear_all_stuck_files():
    """
    ฟังก์ชันสำหรับกวาดไฟล์ที่ค้างใน:
    1. โฟลเดอร์ bin/process/bot...
    2. โฟลเดอร์ error/bot... (ถ้ามี)
    ไปไว้ที่ outputID/login_fail ทั้งหมด
    """
    print(f"\n{Fore.CYAN}[System] Cleaning stuck files...{Style.RESET_ALL}")
    
    # ปลายทาง
    login_fail_dir = os.path.join(OUTPUT_DIR, "login_fail")
    os.makedirs(login_fail_dir, exist_ok=True)

    moved_count = 0

    # ==========================================
    # ส่วนที่ 1: กวาดจาก bin/process (QUEUE_ROOT)
    # ==========================================
    if os.path.exists(QUEUE_ROOT):
        print(f"{Fore.YELLOW}checking process folders...{Style.RESET_ALL}")
        for item in os.listdir(QUEUE_ROOT):
            bot_dir = os.path.join(QUEUE_ROOT, item)
            
            # เช็คว่าเป็นโฟลเดอร์และชื่อขึ้นต้นด้วย bot
            if os.path.isdir(bot_dir) and item.lower().startswith("bot"):
                for filename in os.listdir(bot_dir):
                    src_path = os.path.join(bot_dir, filename)
                    dst_path = os.path.join(login_fail_dir, filename)
                    
                    try:
                        if os.path.isfile(src_path):
                            # ถ้าไฟล์ปลายทางซ้ำ ให้ลบปลายทางก่อน
                            if os.path.exists(dst_path):
                                os.remove(dst_path)
                            
                            shutil.move(src_path, dst_path)
                            moved_count += 1
                            print(f" - Moved (Process): {item}/{filename} -> login_fail")
                    except Exception as e:
                        print(f"{Fore.RED} - Error moving {filename} from process: {e}{Style.RESET_ALL}")
    else:
        # ถ้าไม่มี bin/process ก็ไม่ทำอะไร
        pass

    # ==========================================
    # ส่วนที่ 2: กวาดจาก error (ERROR_DIR) - เพิ่มใหม่
    # ==========================================
    if os.path.exists(ERROR_DIR):
        print(f"{Fore.YELLOW}checking error folders...{Style.RESET_ALL}")
        for item in os.listdir(ERROR_DIR):
            bot_error_dir = os.path.join(ERROR_DIR, item)

            # เช็คว่าเป็นโฟลเดอร์ (เช่น error/bot1)
            if os.path.isdir(bot_error_dir):
                for filename in os.listdir(bot_error_dir):
                    src_path = os.path.join(bot_error_dir, filename)
                    dst_path = os.path.join(login_fail_dir, filename)

                    try:
                        if os.path.isfile(src_path):
                            # ถ้าไฟล์ปลายทางซ้ำ ให้ลบปลายทางก่อน
                            if os.path.exists(dst_path):
                                os.remove(dst_path)

                            shutil.move(src_path, dst_path)
                            moved_count += 1
                            print(f" - Moved (Error): {item}/{filename} -> login_fail")
                    except Exception as e:
                        print(f"{Fore.RED} - Error moving {filename} from error: {e}{Style.RESET_ALL}")
    else:
        # ถ้าไม่มีโฟลเดอร์ error ก็ข้ามไปเลย ไม่ทำอะไร
        pass

    # *** สำคัญ: เคลียร์ List ไฟล์ที่จำสถานะไว้ด้วย ***
    processed_files.clear()
    
    print(f"{Fore.GREEN}[Success] Total files moved: {moved_count}{Style.RESET_ALL}")
    input("Press Enter to continue...")

# ====== OCR SCAN NAME ======

# ตั้งค่า path
if getattr(sys, 'frozen', False):
    project_path = os.path.dirname(sys.executable)
    # ตอน pack เป็น exe ใช้ _MEIPASS (temp) สำหรับ tesseract เพื่อหลีกเลี่ยงปัญหา path ภาษาไทย
    _tess_base = sys._MEIPASS  # type: ignore
else:
    project_path = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    _tess_base = project_path

def _to_short_path(path: str) -> str:
    """แปลง path เป็น Windows Short Path (8.3) เพื่อแก้ปัญหา path มีภาษาไทย/Unicode"""
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(512)
        ctypes.windll.kernel32.GetShortPathNameW(path, buf, 512)
        short = buf.value
        return short if short else path
    except Exception:
        return path

# ====== OCR SCAN NAME ======
# ===== หลังจากนี้ค่อย import torch / easyocr =====
import torch
from torch.utils.data import DataLoader, TensorDataset
import easyocr

# ===== Init console =====
colorama_init()
try:
    sys.stdout.reconfigure(encoding='utf-8')
except Exception:
    pass


features = torch.randn(100, 10)  # 100 ตัวอย่าง, 10 ฟีเจอร์
labels = torch.randint(0, 2, (100,))  # binary labels

dataset = TensorDataset(features, labels)

dataloader = DataLoader(
    dataset,
    batch_size=32,
    shuffle=True,
    pin_memory=torch.cuda.is_available()
)

import threading, traceback

reader = None
ocr_lock = threading.RLock()      # ใช้ RLock กัน deadlock ซ้อนชั้น
OCR_FORCE_CPU = False            # เปลี่ยนเป็น True เพื่อเทสว่า GPU ทำให้ดับไหม

def init_ocr_reader_once():
    global reader
    try:
        import torch, easyocr
    except Exception:
        traceback.print_exc()
        return None

    with ocr_lock:
        if reader is not None:
            return reader

        use_gpu = False
        try:
            use_gpu = torch.cuda.is_available() and (not OCR_FORCE_CPU)
        except Exception:
            use_gpu = False

        try:
            # print(f"[OCR] Initializing EasyOCR... gpu={use_gpu}")
            reader = easyocr.Reader(['en'], gpu=use_gpu)
            # print("[OCR] EasyOCR ready.")
            return reader
        except Exception:
            # print("[OCR] GPU init failed -> fallback CPU")
            traceback.print_exc()
            try:
                reader = easyocr.Reader(['en'], gpu=False)
                # print("[OCR] EasyOCR CPU ready.")
                return reader
            except Exception:
                # print("[OCR] CPU init also failed:")
                traceback.print_exc()
                reader = None
                return None

def init_ocr_reader_1():
    global reader
    try:
        import torch, easyocr
    except Exception:
        print("[OCR] torch/easyocr import failed:")
        traceback.print_exc()
        return None

    with ocr_lock:
        if reader is not None:
            return reader

        use_gpu = False
        try:
            use_gpu = torch.cuda.is_available() and (not OCR_FORCE_CPU)
        except Exception:
            use_gpu = False

        try:
            print(f"[OCR] Initializing EasyOCR... gpu={use_gpu}")
            reader = easyocr.Reader(['en'], gpu=use_gpu)
            print("[OCR] EasyOCR ready.")
            return reader
        except Exception:
            print("[OCR] GPU init failed -> fallback CPU")
            traceback.print_exc()
            try:
                reader = easyocr.Reader(['en'], gpu=False)
                print("[OCR] EasyOCR CPU ready.")
                return reader
            except Exception:
                print("[OCR] CPU init also failed:")
                traceback.print_exc()
                reader = None
                return None

def ocr_simple_easyocr(cropped_gray):
    global reader
    try:
        if reader is None:
            if init_ocr_reader_once() is None:
                return []

        # กัน input แปลก ๆ
        if cropped_gray is None:
            return []

        import re
        with ocr_lock:
            results = reader.readtext(cropped_gray, detail=0, paragraph=False)

        cleaned = []
        for text in results:
            clean_text = re.sub(r'[^a-zA-Z0-9\s\.]', '', str(text)).strip()
            if clean_text and len(clean_text) > 1:
                cleaned.append(clean_text.lower())
        return cleaned

    except Exception:
        print("[OCR] readtext crashed:")
        traceback.print_exc()
        return []

def clean_text(text):
    import re

    if not text:
        return ""

    text = re.sub(r'[^a-zA-Z0-9\s\.]', '', str(text))
    text = re.sub(r'\s+', ' ', text).strip()

    words = text.split()
    filtered_words = []

    for word in words:
        if len(word) <= 1:
            continue
        if word.isdigit():
            continue
        if sum(c.isdigit() for c in word) > len(word) / 2:
            continue
        if re.search(r'([a-zA-Z])\1{2,}', word):
            continue
        filtered_words.append(word)

    return " ".join(filtered_words).lower()

def send_discord_webhook(webhook_url, message, image_path=None):
    """ส่งข้อความแบบ Embed พร้อมรูปภาพเข้า Discord โดยกำหนดชื่อและโลโก้บอท"""
    try:
        # แยกหัวข้อและเนื้อหา
        lines = message.split('\n')
        title = lines[0].replace('**', '').strip() if lines else "Target Found!"
        description = '\n'.join(lines[1:]).strip() if len(lines) > 1 else message

        # ตั้งค่าชื่อและโลโก้บอทตรงนี้
        bot_name = "LOG_VIEWER"
        bot_logo_url = "https://img5.pic.in.th/file/secure-sv1/IMG_540421bc6d8bfe3727bb.png" # เปลี่ยนเป็น URL รูปของคุณ

        # 1. สร้างโครงสร้าง Embed
        embed = {
            "title": title,
            "description": description,
            "color": 5763719,  # สีเขียวสด
        }

        # 2. เตรียม Payload หลัก
        payload = {
            "username": bot_name,
            "avatar_url": bot_logo_url,
            "embeds": [embed]
        }

        # 3. กรณีมีรูปภาพประกอบ (Screenshot)
        if image_path and os.path.exists(image_path):
            filename = os.path.basename(image_path)
            embed["image"] = {"url": f"attachment://{filename}"}
            
            with open(image_path, "rb") as f:
                # ส่งแบบ multipart/form-data
                files = {
                    "file": (filename, f),
                    "payload_json": (None, json.dumps(payload)) # ใช้ payload ที่มีชื่อบอทแล้ว
                }
                response = requests.post(webhook_url, files=files)
        
        # 4. กรณีไม่มีรูปภาพ
        else:
            response = requests.post(webhook_url, json=payload)
            
        return response.status_code in [200, 204]

    except Exception as e:
        print(f"Error sending Discord: {e}")
        return False


HEROES_DIR = os.path.join(BASE_DIR, "bin", "pic", "HEROS")
GEAR_DIR   = os.path.join(BASE_DIR, "bin", "pic", "GEARS")

def _runtime_base_dir():
    """ดึง base dir ที่ถูกต้องทั้งใน .py และ .exe รวมถึง mp.Process child process"""
    if getattr(sys, 'frozen', False) or hasattr(sys, '_MEIPASS'):
        return os.path.dirname(sys.executable)
    try:
        return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    except NameError:
        return os.path.dirname(sys.executable)

def scan_heroes_from_screen(adb_img, threshold=0.8):
    found_heroes = []

    heroes_dir = os.path.join(_runtime_base_dir(), "bin", "pic", "HEROS")
    if not os.path.exists(heroes_dir):
        print(f"{Fore.RED}[ERROR] ไม่พบโฟลเดอร์: {heroes_dir}{Style.RESET_ALL}")
        return found_heroes

    hero_files = [
        f for f in os.listdir(heroes_dir)
        if f.lower().endswith(('.png', '.jpg', '.jpeg', '.bmp'))
    ]

    if not hero_files:
        print(f"{Fore.YELLOW}[WARN] ไม่มีรูปใน {heroes_dir}{Style.RESET_ALL}")
        return found_heroes

    for hero_file in hero_files:
        hero_path = os.path.join(heroes_dir, hero_file)
        template = cv2.imread(hero_path)

        if template is None:
            print(f"{Fore.YELLOW}[WARN] โหลดรูปไม่ได้: {hero_file}{Style.RESET_ALL}")
            continue

        result = cv2.matchTemplate(adb_img, template, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(result)

        if max_val >= threshold:
            hero_name = os.path.splitext(hero_file)[0]
            found_heroes.append(hero_name)
            print(f"{Fore.GREEN}{'='*40}{Style.RESET_ALL}")
            print(f"{Fore.GREEN}★ [FOUND HERO] {Style.RESET_ALL}{Fore.CYAN}{hero_name}{Style.RESET_ALL}")
            print(f"{Fore.WHITE}  Score : {Fore.YELLOW}{max_val:.3f}{Style.RESET_ALL}")
            print(f"{Fore.WHITE}  Pos   : {Fore.YELLOW}{max_loc}{Style.RESET_ALL}")
            print(f"{Fore.GREEN}{'='*40}{Style.RESET_ALL}")
            break

    return found_heroes

def scan_gears_from_screen(adb_img, threshold=0.8):
    found_heroes = []

    gear_dir = os.path.join(_runtime_base_dir(), "bin", "pic", "GEARS")
    if not os.path.exists(gear_dir):
        print(f"{Fore.RED}[ERROR] ไม่พบโฟลเดอร์: {gear_dir}{Style.RESET_ALL}")
        return found_heroes

    hero_files = [
        f for f in os.listdir(gear_dir)
        if f.lower().endswith(('.png', '.jpg', '.jpeg', '.bmp'))
    ]

    if not hero_files:
        print(f"{Fore.YELLOW}[WARN] ไม่มีรูปใน {gear_dir}{Style.RESET_ALL}")
        return found_heroes

    for hero_file in hero_files:
        hero_path = os.path.join(gear_dir, hero_file)
        template = cv2.imread(hero_path)

        if template is None:
            print(f"{Fore.YELLOW}[WARN] โหลดรูปไม่ได้: {hero_file}{Style.RESET_ALL}")
            continue

        result = cv2.matchTemplate(adb_img, template, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(result)

        if max_val >= threshold:
            hero_name = os.path.splitext(hero_file)[0]
            found_heroes.append(hero_name)
            print(f"{Fore.GREEN}{'='*40}{Style.RESET_ALL}")
            print(f"{Fore.GREEN}★ [FOUND GEARS] {Style.RESET_ALL}{Fore.CYAN}{hero_name}{Style.RESET_ALL}")
            print(f"{Fore.WHITE}  Score : {Fore.YELLOW}{max_val:.3f}{Style.RESET_ALL}")
            print(f"{Fore.WHITE}  Pos   : {Fore.YELLOW}{max_loc}{Style.RESET_ALL}")
            print(f"{Fore.GREEN}{'='*40}{Style.RESET_ALL}")
            break

    return found_heroes

# ====== CLASS ADB BOT ALL ======


def clear_screen():
    os.system('cls' if os.name == 'nt' else 'clear')

class checkretry() :
    def check_retry_play_REID(dv):
        """Optimized version of the retry/play checking function"""
        
        IMAGE_ACTIONS = [
            ('bin/pic/collection.png', lambda _: dv.shell("input tap 27 27")),
            ('bin/pic/treasure.png', lambda _: dv.shell("input tap 27 27")),
            ('bin/pic/endgame.png', lambda _: dv.shell("input tap 407 358")),
            ('bin/pic/event_dice1.png', lambda _: dv.shell("input tap 42 235")),
            ('bin/pic/event_dice2.png', lambda _: dv.shell("input keyevent KEYCODE_BACK")),
            ('bin/pic/event_spacetrain.png', lambda _: dv.shell("input keyevent KEYCODE_BACK")),
            ('bin/pic/purchase.png', lambda pos: dv.shell("input tap 384 492")),
            ('bin/pic/masterlevel.png', lambda pos: dv.shell("input tap 477 404")),
            ('bin/pic/bonus_ok2.png', lambda pos: dv.shell("input tap 475 468")),
            ('bin/pic/retry.png', lambda pos: dv.shell(f"input tap {pos[0][0]} {pos[0][1]}")),
            ('bin/pic/lose.png', lambda _: dv.shell("input tap 631 454")),
            ('bin/pic/X2.png', lambda pos: dv.shell(f"input tap {pos[0][0]} {pos[0][1]}")),
            ('bin/pic/play.png', lambda pos: dv.shell(f"input tap {pos[0][0]} {pos[0][1]}")),
            ('bin/pic/shop.png', lambda _: dv.shell("input tap 27 27")),
            ('bin/pic/moveto.png', lambda _: dv.shell("input tap 474 362")),
            ('bin/pic/Puzzle.png', lambda _: dv.shell("input tap 744 105")),
            ('bin/pic/belevel.png', lambda _: dv.shell("input tap 474 360")),
            ('bin/pic/apple3.png', lambda _: dv.shell("input keyevent KEYCODE_BACK")),
            ('bin/pic/CMS.png', lambda _: dv.shell("input tap 818 37")),
            ('bin/pic/allterm.png', lambda pos: dv.shell(f"input tap {pos[0][0]} {pos[0][1]}")),
            ('bin/pic/unless.png', lambda pos: dv.shell(f"input tap {pos[0][0]} {pos[0][1]}")),
            ('bin/pic/Gold.png', lambda pos: dv.shell("input tap 824 48")),
            ('bin/pic/Gold2.png', lambda pos: dv.shell("input tap 824 48")),
            ('bin/pic/exit_note.png', lambda pos: dv.shell("input tap 923 35")),
            ('bin/pic/authfail.png', lambda pos: dv.shell("input tap 474 358")),
            ('bin/pic/bonus_ok.png', lambda pos: dv.shell("input tap 475 459")),
            ('bin/pic/sale.png', lambda pos: dv.shell("input tap 821 47")),
            ('bin/pic/accept.png', lambda pos: dv.shell(f"input tap {pos[0][0]} {pos[0][1]}")),
            ('bin/pic/Puzzleok.png', lambda pos: dv.shell("input tap 477 431")),
        ]

        BLACK_SCREEN_CHECK = 'bin/pic/black.png'
        _force_stop_counter = 0
        _FORCE_STOP_INTERVAL = 300

        while True:
            try:
                _tick_gc()  # [PATCH] GC ทุก 100 รอบ

                _force_stop_counter += 1
                if _force_stop_counter >= _FORCE_STOP_INTERVAL:
                    _force_stop_counter = 0
                    dv.shell("am force-stop com.android.gallery3d")
                    dv.shell("am force-stop com.android.vending")
                    dv.shell("am force-stop com.android.settings")
                    dv.shell("am force-stop com.speedsoftware.rootexplorer")
                    time.sleep(0.3)

                adb_img = get_screenshot(dv)

                # เช็ค black screen แบบ numpy
                if is_black_screen_fullmatch(adb_img, BLACK_SCREEN_CHECK):
                    snapshot_img = adb_img.copy()
                    del adb_img

                    wait_time = random.uniform(20, 30)
                    # print(f"{Fore.MAGENTA}ฺบอท: เจอหน้าจอสีดำ รอ {wait_time:.1f} วิ...{Style.RESET_ALL}")
                    time.sleep(wait_time)

                    adb_img2 = get_screenshot(dv)
                    if screenshots_are_identical(snapshot_img, adb_img2):
                        # print(f"{Fore.RED}บอท: หน้าจอเหมือนเดิม -> กำลังปิดเกม...{Style.RESET_ALL}")
                        dv.shell("am force-stop com.linecorp.LGRGS")

                    del snapshot_img
                    del adb_img2
                    continue

                action_taken = False
                for img_path, action in IMAGE_ACTIONS:
                    pos_adb = ImgSearchADB(adb_img, img_path)
                    if len(pos_adb) > 0:
                        action(pos_adb)
                        action_taken = True
                        time.sleep(0.5)
                        # ลบ adb_img = get_screenshot(dv) ออก เพราะเมื่อเบรกเดี๋ยวลูปใหญ่ก็จะไปแคปซ้ำอีก ดันทำให้ RAM รั่วและช้าเปล่าๆ
                        break

                # ล้างรูปเก่าเมื่อจบกระบวนการ เพื่อคืนเมมมอรี่
                del adb_img

                sleep_time = 0.5 if action_taken else 3
                time.sleep(sleep_time)

            except Exception as e:
                time.sleep(5)

    def check_retry_play(dv):
        """Optimized version of the retry/play checking function"""

        IMAGE_ACTIONS = [
            ('bin/pic/r11.png', lambda pos: dv.shell(f"input tap {pos[0][0]} {pos[0][1]}")),
            ('bin/pic/event_space1.png', lambda pos: dv.shell(f"input tap {pos[0][0]} {pos[0][1]}")),
            ('bin/pic/event_space2.png', lambda _: dv.shell("input keyevent KEYCODE_BACK")),
            ('bin/pic/comeback.png', lambda _: dv.shell("input tap 841 47")),
            ('bin/pic/endgame.png', lambda _: dv.shell("input tap 407 358")),
            ('bin/pic/event_dice11.png', lambda _: dv.shell("input tap 42 158")),
            ('bin/pic/event_dice1.png', lambda _: dv.shell("input tap 42 235")),
            ('bin/pic/event_dice2.png', lambda _: dv.shell("input keyevent KEYCODE_BACK")),
            ('bin/pic/event_spacetrain.png', lambda _: dv.shell("input keyevent KEYCODE_BACK")),
            ('bin/pic/r4.png', lambda pos: dv.shell(f"input tap {pos[0][0]} {pos[0][1]}")),
            ('bin/pic/special_stage.png', lambda pos: dv.shell(f"input tap {pos[0][0]} {pos[0][1]}")),
            ('bin/pic/special_stage1.png', lambda _: dv.shell("input keyevent KEYCODE_BACK")),
            ('bin/pic/special_stage2.png', lambda _: dv.shell("input keyevent KEYCODE_BACK")),
            ('bin/pic/r1.png', lambda _: dv.shell("input tap 322 454")),
            ('bin/pic/r2.png', lambda _: dv.shell("input tap 625 460")),
            ('bin/pic/r3.png', lambda _: dv.shell("input tap 673 475")),
            ('bin/pic/r5.png', lambda _: dv.shell("input tap 764 473")),
            ('bin/pic/r6.png', lambda _: dv.shell("input tap 321 435")),
            ('bin/pic/r7.png', lambda _: dv.shell("input tap 746 109")),
            ('bin/pic/r8.png', lambda _: dv.shell("input tap 740 123")),
            ('bin/pic/r10.png', lambda _: dv.shell("input tap 879 491")),
            ('bin/pic/r9.png', lambda pos: dv.shell(f"input tap {pos[0][0]} {pos[0][1]}")),
            ('bin/pic/collection.png', lambda _: dv.shell("input tap 27 27")),
            ('bin/pic/endgame.png', lambda _: dv.shell("input tap 407 358")),
            ('bin/pic/event_dice1.png', lambda _: dv.shell("input tap 42 235")),
            ('bin/pic/event_dice2.png', lambda _: dv.shell("input keyevent KEYCODE_BACK")),
            ('bin/pic/event_spacetrain.png', lambda _: dv.shell("input keyevent KEYCODE_BACK")),
            ('bin/pic/labskip.png', lambda _: dv.shell("input tap 875 488")),
            ('bin/pic/collection.png', lambda _: dv.shell("input tap 27 27")),
            ('bin/pic/endgame.png', lambda _: dv.shell("input tap 407 358")),
            ('bin/pic/event_dice1.png', lambda _: dv.shell("input tap 42 235")),
            ('bin/pic/event_dice2.png', lambda _: dv.shell("input keyevent KEYCODE_BACK")),
            ('bin/pic/event_spacetrain.png', lambda _: dv.shell("input keyevent KEYCODE_BACK")),
            ('bin/pic/purchase.png', lambda pos: dv.shell("input tap 384 492")),
            ('bin/pic/masterlevel.png', lambda pos: dv.shell("input tap 477 404")),
            ('bin/pic/bonus_ok2.png', lambda pos: dv.shell("input tap 475 468")),
            ('bin/pic/Puzzleok.png', lambda pos: dv.shell("input tap 477 431")),
            ('bin/pic/retry.png', lambda pos: dv.shell(f"input tap {pos[0][0]} {pos[0][1]}")),
            ('bin/pic/lose.png', lambda _: dv.shell("input tap 631 454")),
            ('bin/pic/X2.png', lambda pos: dv.shell(f"input tap {pos[0][0]} {pos[0][1]}")),
            ('bin/pic/play.png', lambda pos: dv.shell(f"input tap {pos[0][0]} {pos[0][1]}")),
            ('bin/pic/shop.png', lambda _: dv.shell("input tap 27 27")),
            ('bin/pic/level!.png', lambda _: dv.shell("input tap 509 132")),
            ('bin/pic/apple3.png', lambda _: dv.shell("input keyevent KEYCODE_BACK")),
            ('bin/pic/allterm.png', lambda pos: dv.shell(f"input tap {pos[0][0]} {pos[0][1]}")),
            ('bin/pic/unless.png', lambda pos: dv.shell(f"input tap {pos[0][0]} {pos[0][1]}")),
            ('bin/pic/Gold.png', lambda pos: dv.shell("input tap 824 48")),
            ('bin/pic/Gold2.png', lambda pos: dv.shell("input tap 824 48")),
            ('bin/pic/main.png', lambda pos: dv.shell("input tap 29 25")),
            ('bin/pic/exit_note.png', lambda pos: dv.shell("input tap 923 35")),
            ('bin/pic/authfail.png', lambda pos: dv.shell("input tap 474 358")),
            ('bin/pic/bonus_ok.png', lambda pos: dv.shell("input tap 475 459")),
            ('bin/pic/bingo01.png', lambda pos: dv.shell("input tap 41 235")),
            ('bin/pic/bingo02.png', lambda _: dv.shell("input keyevent KEYCODE_BACK")),
            ('bin/pic/infinitower.png', lambda pos: dv.shell("input tap 41 235")),
            ('bin/pic/sale.png', lambda pos: dv.shell("input tap 821 47")),
            ('bin/pic/joinguild.png', lambda pos: dv.shell("input tap 649 146")),
            ('bin/pic/joinguild2.png', lambda _: dv.shell("input keyevent KEYCODE_BACK")),
            ('bin/pic/accept.png', lambda pos: dv.shell(f"input tap {pos[0][0]} {pos[0][1]}")),
            ('bin/pic/event_wheel.png', lambda pos: dv.shell("input tap 29 25")),
            ('bin/pic/swapshop1.png', lambda pos: dv.shell("input tap 677 158")),
            ('bin/pic/swapshop2.png', lambda pos: dv.shell("input tap 677 158")),
        ]

        BLACK_SCREEN_CHECK = 'bin/pic/black.png'
        _force_stop_counter = 0
        _FORCE_STOP_INTERVAL = 300

        while True:
            try:
                _tick_gc()  # [PATCH] GC ทุก 100 รอบ

                _force_stop_counter += 1
                if _force_stop_counter >= _FORCE_STOP_INTERVAL:
                    _force_stop_counter = 0
                    dv.shell("am force-stop com.android.gallery3d")
                    dv.shell("am force-stop com.android.vending")
                    dv.shell("am force-stop com.android.settings")
                    dv.shell("am force-stop com.speedsoftware.rootexplorer")
                    time.sleep(0.3)

                adb_img = get_screenshot(dv)

                # เช็ค black screen แบบ numpy
                if is_black_screen_fullmatch(adb_img, BLACK_SCREEN_CHECK):
                    snapshot_img = adb_img.copy()
                    del adb_img

                    wait_time = random.uniform(20, 30)
                    # print(f"{Fore.MAGENTA}บอท: เจอหน้าจอสีดำ รอ {wait_time:.1f} วิ...{Style.RESET_ALL}")
                    time.sleep(wait_time)

                    adb_img2 = get_screenshot(dv)
                    if screenshots_are_identical(snapshot_img, adb_img2):
                        # print(f"{Fore.RED}บอท: หน้าจอเหมือนเดิม -> กำลังปิดเกม...{Style.RESET_ALL}")
                        dv.shell("am force-stop com.linecorp.LGRGS")

                    del snapshot_img
                    del adb_img2
                    continue

                action_taken = False
                for img_path, action in IMAGE_ACTIONS:
                    pos_adb = ImgSearchADB(adb_img, img_path)
                    if len(pos_adb) > 0:
                        action(pos_adb)
                        action_taken = True
                        time.sleep(0.5)
                        # ลบ adb_img = get_screenshot(dv) ออกเหมือนกัน ลดการใช้ resource ซ้ำซ้อน
                        break

                # ล้างรูปเก่าเมื่อจบกระบวนการ เพื่อคืน เมมมอรี่
                del adb_img

                sleep_time = 0.5 if action_taken else 3
                time.sleep(sleep_time)

            except Exception as e:
                time.sleep(5)

    def check_retry_play2(dv):
        """Optimized version of the retry/play checking function"""

        IMAGE_ACTIONS = [
            ('bin/pic/r11.png', lambda pos: dv.shell(f"input tap {pos[0][0]} {pos[0][1]}")),
            ('bin/pic/event_space2.png', lambda _: dv.shell("input keyevent KEYCODE_BACK")),
            ('bin/pic/comeback.png', lambda _: dv.shell("input tap 841 47")),
            ('bin/pic/endgame.png', lambda _: dv.shell("input tap 407 358")),
            ('bin/pic/event_dice11.png', lambda _: dv.shell("input tap 42 158")),
            ('bin/pic/event_dice1.png', lambda _: dv.shell("input tap 42 235")),
            ('bin/pic/event_dice2.png', lambda _: dv.shell("input keyevent KEYCODE_BACK")),
            ('bin/pic/event_spacetrain.png', lambda _: dv.shell("input keyevent KEYCODE_BACK")),
            ('bin/pic/r4.png', lambda pos: dv.shell(f"input tap {pos[0][0]} {pos[0][1]}")),
            ('bin/pic/special_stage.png', lambda pos: dv.shell(f"input tap {pos[0][0]} {pos[0][1]}")),
            ('bin/pic/special_stage1.png', lambda _: dv.shell("input keyevent KEYCODE_BACK")),
            ('bin/pic/special_stage2.png', lambda _: dv.shell("input keyevent KEYCODE_BACK")),
            ('bin/pic/r1.png', lambda _: dv.shell("input tap 322 454")),
            ('bin/pic/r2.png', lambda _: dv.shell("input tap 625 460")),
            ('bin/pic/r3.png', lambda _: dv.shell("input tap 673 475")),
            ('bin/pic/r5.png', lambda _: dv.shell("input tap 764 473")),
            ('bin/pic/r6.png', lambda _: dv.shell("input tap 321 435")),
            ('bin/pic/r7.png', lambda _: dv.shell("input tap 746 109")),
            ('bin/pic/r8.png', lambda _: dv.shell("input tap 740 123")),
            ('bin/pic/r9.png', lambda pos: dv.shell(f"input tap {pos[0][0]} {pos[0][1]}")),
            ('bin/pic/r10.png', lambda _: dv.shell("input tap 879 491")),
            ('bin/pic/collection.png', lambda _: dv.shell("input tap 27 27")),
            ('bin/pic/endgame.png', lambda _: dv.shell("input tap 407 358")),
            ('bin/pic/event_dice1.png', lambda _: dv.shell("input tap 42 235")),
            ('bin/pic/event_dice2.png', lambda _: dv.shell("input keyevent KEYCODE_BACK")),
            ('bin/pic/event_spacetrain.png', lambda _: dv.shell("input keyevent KEYCODE_BACK")),
            ('bin/pic/labskip.png', lambda _: dv.shell("input tap 875 488")),
        
            ('bin/pic/purchase.png', lambda pos: dv.shell("input tap 384 492")),
            ('bin/pic/masterlevel.png', lambda pos: dv.shell("input tap 477 404")),
            ('bin/pic/bonus_ok2.png', lambda pos: dv.shell("input tap 475 468")),
            ('bin/pic/Puzzleok.png', lambda pos: dv.shell("input tap 477 431")),
            ('bin/pic/retry.png', lambda pos: dv.shell(f"input tap {pos[0][0]} {pos[0][1]}")),
            ('bin/pic/lose.png', lambda _: dv.shell("input tap 631 454")),
            ('bin/pic/X2.png', lambda pos: dv.shell(f"input tap {pos[0][0]} {pos[0][1]}")),
            ('bin/pic/play.png', lambda pos: dv.shell(f"input tap {pos[0][0]} {pos[0][1]}")),
            ('bin/pic/shop.png', lambda _: dv.shell("input tap 27 27")),
            ('bin/pic/level!.png', lambda _: dv.shell("input tap 509 132")),
            ('bin/pic/apple3.png', lambda _: dv.shell("input keyevent KEYCODE_BACK")),
            ('bin/pic/allterm.png', lambda pos: dv.shell(f"input tap {pos[0][0]} {pos[0][1]}")),
            ('bin/pic/unless.png', lambda pos: dv.shell(f"input tap {pos[0][0]} {pos[0][1]}")),
            ('bin/pic/Gold.png', lambda pos: dv.shell("input tap 824 48")),
            ('bin/pic/Gold2.png', lambda pos: dv.shell("input tap 824 48")),
            ('bin/pic/exit_note.png', lambda pos: dv.shell("input tap 923 35")),
            ('bin/pic/authfail.png', lambda pos: dv.shell("input tap 474 358")),
            ('bin/pic/bonus_ok.png', lambda pos: dv.shell("input tap 475 459")),
            ('bin/pic/bingo01.png', lambda pos: dv.shell("input tap 41 235")),
            ('bin/pic/bingo02.png', lambda _: dv.shell("input keyevent KEYCODE_BACK")),
            ('bin/pic/infinitower.png', lambda pos: dv.shell("input tap 41 235")),
            ('bin/pic/sale.png', lambda pos: dv.shell("input tap 821 47")),
            ('bin/pic/joinguild.png', lambda pos: dv.shell("input tap 649 146")),
            ('bin/pic/joinguild2.png', lambda _: dv.shell("input keyevent KEYCODE_BACK")),
            ('bin/pic/accept.png', lambda pos: dv.shell(f"input tap {pos[0][0]} {pos[0][1]}")),
            ('bin/pic/event_wheel.png', lambda pos: dv.shell("input tap 29 25")),
            ('bin/pic/swapshop1.png', lambda pos: dv.shell("input tap 677 158")),
            ('bin/pic/swapshop2.png', lambda pos: dv.shell("input tap 677 158")),
        ]

        BLACK_SCREEN_CHECK = 'bin/pic/black.png'
        _force_stop_counter = 0
        _FORCE_STOP_INTERVAL = 300

        while True:
            try:
                _tick_gc()  # [PATCH] GC ทุก 100 รอบ

                _force_stop_counter += 1
                if _force_stop_counter >= _FORCE_STOP_INTERVAL:
                    _force_stop_counter = 0
                    dv.shell("am force-stop com.android.gallery3d")
                    dv.shell("am force-stop com.android.vending")
                    dv.shell("am force-stop com.android.settings")
                    dv.shell("am force-stop com.speedsoftware.rootexplorer")
                    time.sleep(0.3)

                adb_img = get_screenshot(dv)

                # เช็ค black screen แบบ numpy
                if is_black_screen_fullmatch(adb_img, BLACK_SCREEN_CHECK):
                    snapshot_img = adb_img.copy()
                    del adb_img

                    wait_time = random.uniform(20, 30)
                    # print(f"{Fore.MAGENTA}บอท: เจอหน้าจอสีดำ รอ {wait_time:.1f} วิ...{Style.RESET_ALL}")
                    time.sleep(wait_time)

                    adb_img2 = get_screenshot(dv)
                    if screenshots_are_identical(snapshot_img, adb_img2):
                        # print(f"{Fore.RED}บอท: หน้าจอเหมือนเดิม -> กำลังปิดเกม...{Style.RESET_ALL}")
                        dv.shell("am force-stop com.linecorp.LGRGS")

                    del snapshot_img
                    del adb_img2
                    continue

                action_taken = False
                for img_path, action in IMAGE_ACTIONS:
                    pos_adb = ImgSearchADB(adb_img, img_path)
                    if len(pos_adb) > 0:
                        action(pos_adb)
                        action_taken = True
                        time.sleep(0.5)
                        # ลบ adb_img = get_screenshot(dv) ออกเหมือนกัน ลดการใช้ resource ซ้ำซ้อน
                        break

                # ล้างรูปเก่าเมื่อจบกระบวนการ เพื่อคืน เมมมอรี่
                del adb_img

                sleep_time = 0.5 if action_taken else 3
                time.sleep(sleep_time)

            except Exception as e:
                time.sleep(5)

class tooladb:
    """Helper class สำหรับ ADB actions ให้โค้ดสั้นลง"""

    def __init__(self, dv):
        self.dv = dv
        self.img = None

    def snap(self):
        """แคปหน้าจอใหม่ เก็บใน self.img"""
        self.img = get_screenshot(self.dv)
        return self

    def found(self, img_path, threshold=0.88):
        """เช็คว่าเจอภาพใน self.img มั้ย"""
        return len(ImgSearchADB(self.img, img_path, threshold)) > 0

    def found_any(self, *img_paths):
        """เช็คหลายภาพพร้อมกัน คืนชื่อไฟล์แรกที่เจอ หรือ None"""
        for path in img_paths:
            if self.found(path):
                return path
        return None

    def click(self, img_path, sleep=0.5, refresh=True):
        """ถ้าเจอภาพ → tap ตรงจุดนั้น → แคปใหม่"""
        pos = ImgSearchADB(self.img, img_path)
        if pos:
            self.dv.shell(f"input tap {pos[0][0]} {pos[0][1]}")
            if sleep:
                time.sleep(sleep)
            if refresh:
                self.snap()
            return True
        return False

    def tap(self, x, y, sleep=0.0, refresh=True):
        """tap พิกัดตรงๆ"""
        self.dv.shell(f"input tap {x} {y}")
        if sleep:
            time.sleep(sleep)
        if refresh:
            self.snap()

    def swipe(self, x1, y1, x2, y2, duration=300, refresh=True):
        """swipe จากจุดนึงไปอีกจุด"""
        self.dv.shell(f"input swipe {x1} {y1} {x2} {y2} {duration}")
        if refresh:
            self.snap()

    def key(self, keycode, refresh=False):
        """กด keycode — BACK=4, HOME=3, ENTER=66"""
        self.dv.shell(f"input keyevent {keycode}")
        if refresh:
            self.snap()

    def text(self, msg):
        """พิมพ์ข้อความ (ASCII only)"""
        self.dv.shell(f"input text '{msg}'")

    def wait_for(self, img_path, timeout=10, interval=0.5, threshold=0.88):
        """รอจนกว่าจะเจอภาพ คืน True/False"""
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.snap()
            if self.found(img_path, threshold):
                return True
            time.sleep(interval)
        return False

    def wait_gone(self, img_path, timeout=10, interval=0.5):
        """รอจนกว่าภาพจะหายไป คืน True/False"""
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.snap()
            if not self.found(img_path):
                return True
            time.sleep(interval)
        return False

    def pos(self, img_path):
        """คืน (x, y) ถ้าเจอ หรือ None — ใช้เมื่อต้องการ offset"""
        result = ImgSearchADB(self.img, img_path)
        return result[0] if result else None

    def click_any(self, *img_paths, sleep=0.5, refresh=True):
        """ลองเจออันไหนก่อนก็คลิกอันนั้น คืนชื่อไฟล์ที่คลิก หรือ None"""
        for path in img_paths:
            pos = ImgSearchADB(self.img, path)
            if pos:
                self.dv.shell(f"input tap {pos[0][0]} {pos[0][1]}")
                if sleep:
                    time.sleep(sleep)
                if refresh:
                    self.snap()
                return path
        return None

    def click_all(self, *img_paths, sleep=0.5, refresh=True):
        """คลิกทุกภาพที่เจอ (ไม่หยุดที่อันแรก) คืน list ชื่อที่คลิก"""
        clicked = []
        for path in img_paths:
            pos = ImgSearchADB(self.img, path)
            if pos:
                self.dv.shell(f"input tap {pos[0][0]} {pos[0][1]}")
                if sleep:
                    time.sleep(sleep)
                if refresh:
                    self.snap()
                clicked.append(path)
        return clicked

    def click_all_found(self, *img_paths, sleep=0.5):
        """คลิกทุกภาพที่เจอในหน้าจอปัจจุบัน"""
        for path in img_paths:
            pos = ImgSearchADB(self.img, path)
            if pos:
                self.dv.shell(f"input tap {pos[0][0]} {pos[0][1]}")
                if sleep:
                    time.sleep(sleep)
                self.snap()
        # ไม่ return กลาง loop → วนครบทุก path

    def found_tap(self, img_path, x, y, sleep=0.5, refresh=True):
        """เจอภาพ → คลิกที่พิกัดที่กำหนด (ไม่ใช่ตำแหน่งภาพ) คืน True/False"""
        if self.found(img_path):
            self.dv.shell(f"input tap {x} {y}")
            if sleep:
                time.sleep(sleep)
            if refresh:
                self.snap()
            return True
        return False

class adb():
    # ─── Support function ───
    def parse_and_display_rules(config, count_key, prefix_key):
        """
        Generic function to parse and display rules for both Hero and Gear.
        """
        try:
            # Check if key exists before getting int to avoid crash
            if not config.has_option('SETTINGS', count_key):
                print(f"\n{Fore.RED}[ERROR] Key '{count_key}' not found in [SETTINGS] section.")
                return

            total_count = config.getint('SETTINGS', count_key)
        except Exception as e:
            print(f"\n{Fore.RED}[ERROR] Could not read '{count_key}': {e}")
            return

        print(f"\n{Fore.BLACK}{Back.MAGENTA} SEARCHING {prefix_key.upper()} CONFIG.INI {Style.RESET_ALL}")
        print(f"{Fore.CYAN}Target {prefix_key.capitalize()} Count: {Fore.WHITE}{total_count}")
        print(f"{Fore.WHITE}{'=' * 45}")

        found_any = False
        for i in range(1, total_count + 1):
            option_name = f'{prefix_key}{i}'
            
            if not config.has_option('SETTINGS', option_name):
                continue
                
            entry = config.get('SETTINGS', option_name).strip()
            if not entry:
                continue
            
            found_any = True
            # Split Condition and Result Name
            if '=' in entry:
                parts = entry.split('=')
                conditions_part = parts[0].strip()
                result_name = parts[1].strip()
            else:
                conditions_part = entry
                result_name = entry

            print(f"{Fore.YELLOW}ID [{i:02}] {Fore.WHITE}| {Style.BRIGHT}{result_name}")
            
            # Parse conditions using + or space
            raw_conditions = re.split(r'\+|\s+', conditions_part)
            raw_conditions = [c.strip() for c in raw_conditions if c.strip()]

            for cond in raw_conditions:
                is_negative = cond.startswith('-')
                keyword = cond[1:].strip().lower() if is_negative else cond.strip().lower()
                
                if is_negative:
                    print(f"  {Fore.RED} NOT FOUND : {Fore.WHITE}'{keyword}'")
                else:
                    print(f"  {Fore.GREEN} MUST FIND : {Fore.WHITE}'{keyword}'")
            
            print(f"{Fore.BLACK}{'-' * 45}")

        if not found_any:
            print(f"{Fore.YELLOW}No {prefix_key} rules found in the specified range.")

    def safe_move_file(self, src_path: str, dest_folder: str):
        """
        ย้ายไฟล์ไปโฟลเดอร์ปลายทางแบบปลอดภัย:
        - เช็คไฟล์มีอยู่จริง
        - กันชื่อซ้ำด้วย timestamp
        """
        try:
            if not src_path:
                return

            if not os.path.exists(src_path):
                return

            os.makedirs(dest_folder, exist_ok=True)

            base_name = os.path.basename(src_path)
            dest_path = os.path.join(dest_folder, base_name)

            # กันชื่อซ้ำ
            if os.path.exists(dest_path):
                name, ext = os.path.splitext(base_name)
                ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
                dest_path = os.path.join(dest_folder, f"{name}_{ts}{ext}")

            # ย้ายแบบ atomic/fallback
            if not _atomic_move(src_path, dest_path):
                raise RuntimeError("move failed")

        except Exception as e:
            print(f"{Fore.RED}✗ Error moving file: {e}{Style.RESET_ALL}")

    def _save_hero_screenshot(self, img, hero_label, bot_num, hero_shot_counter):
        """
        บันทึกภาพ hero ลง bin/logs
        คืน path หรือ None ถ้า error

        img_path = self._save_hero_screenshot(t.img, hero_names[-1], bot_num, hero_shot_counter)
        if img_path:
            success_images.append(img_path)
        """
        try:
            os.makedirs('bin/logs', exist_ok=True)
            safe_hero = re.sub(r'[^a-zA-Z0-9_-]+', '_', str(hero_label)).strip('_') or "Unknown"
            key = (bot_num, safe_hero)
            hero_shot_counter[key] = hero_shot_counter.get(key, 0) + 1
            seq = hero_shot_counter[key]
            path = f"bin/logs/bot_{bot_num}_hero_{safe_hero}_{seq:03d}.png"
            while os.path.exists(path):
                hero_shot_counter[key] += 1
                seq = hero_shot_counter[key]
                path = f"bin/logs/bot_{bot_num}_hero_{safe_hero}_{seq:03d}.png"
            cv2.imwrite(path, img)
            return path
        except Exception as e:
            print(f"Error saving hero image: {e}")
            return None

    def _check_hero_in_ocr(self, config, herowant, joined_text, short_src_strict,
                            all_detected_text, bot_num, open_logscan, success_log):
        """
        ตรวจ hero list จาก OCR result
        - มี +  → multi-condition เหมือนเดิม
        - ไม่มี + → ต้องเจอชื่อซ้ำ >= 3 ครั้งใน all_detected_text
        """
        # เตรียม token count จาก all_detected_text สำหรับเช็คความถี่
        all_tokens = re.findall(r"[a-z0-9]+", all_detected_text.lower())
        token_count = Counter(all_tokens)

        for i in range(1, herowant + 1):
            try:
                hero_entry = config.get('SETTINGS', f'name{i}', fallback='').strip()
                if not hero_entry:
                    continue

                if '=' in hero_entry:
                    conditions_part, result_name = hero_entry.split('=', 1)
                    conditions_part = conditions_part.strip()
                    result_name     = result_name.strip()

                    if '+' in conditions_part:
                        # ── โหมด multi-condition มี + → เหมือนเดิม ──────────
                        raw_conditions = re.split(r'\+', conditions_part)
                        raw_conditions = [c.strip() for c in raw_conditions if c.strip()]

                        all_ok  = True
                        details = []
                        for cond in raw_conditions:
                            neg    = cond.startswith('-')
                            kw     = cond[1:].lower() if neg else cond.lower()
                            fnd    = kw in joined_text
                            passed = (not fnd) if neg else fnd
                            details.append({'condition': cond, 'found': fnd,
                                            'passed': passed, 'type': 'NEG' if neg else 'POS'})
                            if not passed:
                                all_ok = False

                        if open_logscan and any(d['passed'] for d in details):
                            print(f"{Fore.CYAN}" + "-" * 50)
                            print(f"[BOT {bot_num}] Matching Details for '{result_name}':")
                            for d in sorted(details, key=lambda x: (not x['passed'], x['condition'])):
                                color = Fore.GREEN if d['passed'] else Fore.RED
                                print(f"{color}  {d['condition'].lstrip('-')}: "
                                    f"{'FOUND' if d['found'] else 'NOT FOUND'} "
                                    f"({'PASS' if d['passed'] else 'FAIL'}){Style.RESET_ALL}")
                            print(f"{Fore.CYAN}" + "_" * 50 + Style.RESET_ALL)

                        if all_ok:
                            if success_log or open_logscan:
                                print(f"{Fore.YELLOW}[BOT {bot_num}] Found Hero: {result_name} "
                                    f"(condition: {conditions_part}) | All Text: {all_detected_text}{Style.RESET_ALL}")
                            return result_name

                    else:
                        # ── ไม่มี + → เช็คความถี่ >= 3 ──────────────────────
                        # ใช้ result_name เป็นชื่อที่เช็ค
                        check_name = result_name.strip().lower()
                        check_tokens = re.findall(r"[a-z0-9]+", check_name)

                        # ทุก token ของชื่อต้องซ้ำ >= 3 ครั้ง
                        if all(token_count.get(tok, 0) >= 3 for tok in check_tokens if tok):
                            if success_log or open_logscan:
                                print(f"{Fore.GREEN}[BOT {bot_num}] Found Hero: {result_name} "
                                    f"(freq>=3) | All Text: {all_detected_text}{Style.RESET_ALL}")
                            return result_name

                else:
                    # ── ไม่มี = ไม่มี + → เช็คความถี่ >= 3 ─────────────────
                    check_name   = hero_entry.strip().lower()
                    check_tokens = re.findall(r"[a-z0-9]+", check_name)

                    if all(token_count.get(tok, 0) >= 3 for tok in check_tokens if tok):
                        if success_log or open_logscan:
                            print(f"{Fore.GREEN}[BOT {bot_num}] Found Hero: {hero_entry} "
                                f"(freq>=3) | All Text: {all_detected_text}{Style.RESET_ALL}")
                        return hero_entry

            except Exception as e:
                print(f"{Fore.RED}[BOT {bot_num}] Error scan Hero {i}: {e}{Style.RESET_ALL}")
                continue

        return None

    def _save_result_and_notify(self, next_file, hero_names, success_images, bot_num, devicsX, config):
        """บันทึกไฟล์ผลลัพธ์ + ส่ง Discord webhook"""
        hero_name_str = "_".join(hero_names) if hero_names else ""
        open_logscan  = config.getboolean('SETTINGS', 'log_scan', fallback=True)
        success_log   = config.getboolean('SETTINGS', 'log_succes', fallback=True)
        webhook_url   = config.get('link', 'discord_webhook', fallback='0').strip()

        # ── บันทึกไฟล์ ──────────────────────────────────────────────────
        final_path = None
        try:
            # ใช้คำว่า found_gear และ no_gear เพื่อให้ตรงกับบริบทสุ่มเกียร์
            found_dir = os.path.join("outputID", "found_gear" if hero_name_str else "no_gear")
            os.makedirs(found_dir, exist_ok=True)

            if os.path.exists(next_file):
                original_name        = os.path.basename(next_file)
                filename_no_ext, ext = os.path.splitext(original_name)
                base_new_name        = f"{hero_name_str}_{filename_no_ext}{ext}" if hero_name_str else original_name
                final_path           = os.path.join(found_dir, base_new_name)

                # กันไฟล์ชื่อซ้ำ
                if os.path.exists(final_path):
                    ts         = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
                    name_part, ext_part = os.path.splitext(base_new_name)
                    final_path = os.path.join(found_dir, f"{name_part}_{ts}{ext_part}")

                shutil.move(next_file, final_path)

                if 'processed_files' in globals() and original_name in globals().get('processed_files', set()):
                    globals()['processed_files'].discard(original_name)

                if success_log and hero_name_str:
                    print(f"{Fore.GREEN}✓ BOT {bot_num} Saved: {hero_name_str} -> {os.path.basename(final_path)}{Style.RESET_ALL}")
                elif open_logscan and not hero_name_str:
                    print(f"{Fore.YELLOW}✓ BOT {bot_num} Saved: No Gear -> {os.path.basename(final_path)}{Style.RESET_ALL}")

        except Exception as e:
            print(f"{Fore.RED}✗ Error saving file: {e}{Style.RESET_ALL}")

        # ── Discord webhook ──────────────────────────────────────────────
        if webhook_url not in ('0', '') and hero_names and final_path:
            try:
                header_msg = (
                    f"🏆 **[BOT {bot_num}] MISSION COMPLETE!**\n"
                    f"👤 **Gear Found:** `{' , '.join(hero_names)}`\n"
                    f"📂 **FileName:** `{os.path.basename(final_path)}`\n"
                    f"📱 **Device:** `{devicsX}`"
                )
                if success_images:
                    send_discord_webhook(webhook_url, header_msg, success_images[0])
                    for extra_img in success_images[1:]:
                        hero_label = os.path.basename(extra_img).split('_')[-1].replace('.png', '')
                        send_discord_webhook(webhook_url, f"🖼️ ExtraShot [BOT {bot_num}]: `{hero_label}`", extra_img)
                else:
                    send_discord_webhook(webhook_url, header_msg)

                # เคลียร์ไฟล์ภาพหลังส่ง Discord เสร็จ
                for img in success_images:
                    if os.path.exists(img):
                        try: os.remove(img)
                        except: pass
                success_images.clear()

            except Exception as e:
                print(f"Discord Final Summary Error: {e}")

    def _setup_next_file(self, dv, devicsX, bot_num, stop_program, process_dir):
        """
        จัดการ file queue + push ไปยัง emulator
        คืน (next_file, stop_program, should_continue, should_return)
        
        ใช้งาน:
            next_file, stop_program, do_continue, do_return = self._setup_next_file(
                dv, devicsX, bot_num, stop_program, process_dir
            )
            if do_return:  return "READY_DONE"
            if do_continue: continue
        """
        login_fail_dir = os.path.join(OUTPUT_DIR, "login_fail")
        os.makedirs(login_fail_dir, exist_ok=True)

        # เคลียร์ไฟล์ค้าง
        for filename in os.listdir(process_dir):
            file_path = os.path.join(process_dir, filename)
            if os.path.isfile(file_path):
                self.safe_move_file(file_path, login_fail_dir)

        # หยุดถ้ารอนานเกิน
        if stop_program == 1:
            dv.shell("am force-stop com.linecorp.LGRGS")
            manager.log(f"{Fore.YELLOW}BOT {bot_num}: No files to process. STOP BOT {Style.RESET_ALL}")
            globals()[f'sw_emu{bot_num}'] = False
            return None, stop_program, False, True  # do_return

        next_file = get_next_input_file(bot_num)

        if next_file is None:
            stop_program += 1
            print(f"{Fore.YELLOW}BOT {bot_num}: No files to process. Waiting 5 sec...{Style.RESET_ALL}")
            if stop_program == 1:
                _notify(f"📭 BOT {bot_num}: ไม่มีไฟล์ในคิว กำลังรอ...")
            if not globals().get(f"sw_emu{bot_num}", False):
                return None, stop_program, False, True  # do_return
            time.sleep(5)
            return None, stop_program, True, False  # do_continue

        if next_file == WAIT_TOKEN:
            time.sleep(0.2)
            return None, stop_program, True, False  # do_continue

        if not isinstance(next_file, str) or not os.path.exists(next_file):
            time.sleep(0.1)
            return None, stop_program, True, False  # do_continue

        # push ไปยัง emulator
        try:
            success, file_still_exists = push_pref_to_emulator(devicsX, next_file, bot_num)
            if not success:
                if file_still_exists and os.path.exists(next_file):
                    self.safe_move_file(next_file, os.path.join(ERROR_DIR, f"bot{bot_num}"))
                return None, stop_program, True, False  # do_continue
        except Exception as e:
            print(f"BOT {bot_num}: Critical error processing file {next_file}: {e}")
            if os.path.exists(next_file):
                self.safe_move_file(next_file, os.path.join(ERROR_DIR, f"bot{bot_num}"))
            return None, stop_program, True, False  # do_continue

        return next_file, stop_program, False, False  # สำเร็จ

    # ─── BOT FUNCTION can call ───

    def _check_gear_in_ocr(self, config, herowant, ocr_results, bot_num, open_logscan, success_log):
        """
        ตรวจ gear list จาก EasyOCR result
        คืนชื่อ gear ที่เจอ (str) หรือ None

        gear_found = self._check_gear_in_ocr(config, herowant, ocr_results, bot_num, open_logscan, success_log)
        if gear_found:
            gear_names.append(gear_found)
        """
        counter          = Counter(ocr_results)
        most_common, cnt = counter.most_common(1)[0]
        all_detected     = " | ".join(ocr_results)
        joined_text      = " ".join([l.strip() for l in ocr_results if l.strip()]).lower()

        if open_logscan:
            print(f"{Fore.CYAN}[BOT {bot_num}] Scan: {all_detected} ({cnt} vote for '{most_common}'){Style.RESET_ALL}")

        for i in range(1, herowant + 1):
            try:
                hero_entry = config.get('SETTINGS', f'gear{i}')

                if '=' in hero_entry:
                    conditions_part, result_name = hero_entry.split('=', 1)
                    result_name = result_name.strip()
                    raw_conditions = re.split(r'\+|\s+', conditions_part.strip())
                    raw_conditions = [c.strip() for c in raw_conditions if c.strip()]

                    all_ok  = True
                    details = []
                    for cond in raw_conditions:
                        neg    = cond.startswith('-')
                        kw     = cond[1:].strip().lower() if neg else cond.strip().lower()
                        fnd    = kw in joined_text
                        passed = (not fnd) if neg else fnd
                        details.append({'condition': cond, 'found': fnd, 'passed': passed})
                        if not passed:
                            all_ok = False

                    if open_logscan and any(d['passed'] for d in details):
                        print(f"{Fore.CYAN}" + "-" * 50)
                        print(f"[BOT {bot_num}] Matching Details for '{result_name}':")
                        for d in sorted(details, key=lambda x: (not x['passed'], x['condition'])):
                            color = Fore.GREEN if d['passed'] else Fore.RED
                            print(f"{color}  {d['condition'].lstrip('-')}: "
                                f"{'FOUND' if d['found'] else 'NOT FOUND'} "
                                f"({'PASS' if d['passed'] else 'FAIL'}){Style.RESET_ALL}")
                        print(f"{Fore.CYAN}" + "_" * 50 + Style.RESET_ALL)

                    if all_ok:
                        if success_log or open_logscan:
                            print(f"{Fore.YELLOW}[BOT {bot_num}] Found GEAR: {result_name} "
                                f"(condition: {conditions_part}) | All Text: {all_detected}{Style.RESET_ALL}")
                        return result_name

                else:
                    hero_name = hero_entry.strip().lower()
                    max_score = max(fuzz.partial_ratio(hero_name, t.lower()) for t in ocr_results)
                    if max_score >= 92:
                        if success_log or open_logscan:
                            print(f"{Fore.GREEN}[BOT {bot_num}] Found GEAR: {hero_entry.strip()} "
                                f"| All Text: {all_detected}{Style.RESET_ALL}")
                        return hero_entry.strip()

            except Exception as e:
                print(f"{Fore.RED}[BOT {bot_num}] Error scan GEAR {i}: {e}{Style.RESET_ALL}")
                continue

        return None

    def _save_gear_screenshot(self, img, gear_label, bot_num):
        """
        บันทึกภาพ gear ลง bin/logs แบบง่าย (ไม่มี counter)
        คืน path หรือ None

        img_path = self._save_gear_screenshot(adb_img, gear_names[-1], bot_num)
        if img_path:
            success_images.append(img_path)
        """
        try:
            os.makedirs('bin/logs', exist_ok=True)
            safe_gear = re.sub(r'[^a-zA-Z0-9_-]+', '_', str(gear_label)).strip('_') or "Unknown"
            path = f"bin/logs/bot_{bot_num}_hero_{safe_gear}.png"
            cv2.imwrite(path, img)
            return path
        except Exception as e:
            print(f"Error saving gear image: {e}")
            return None
    
    def gear_scan_loop(self, t, dv, bot_num, config, max_loop=100, count_random=None, onemore_pic='bin/pic/onemore.png'):
            """
            รัน gear scan loop (OCR version) รวบรวม Logic ทั้ง Normal, Count, 200R
            คืนค่า (gear_names, success_images)
            """
            gear_names = []
            success_images = []
            count_loop = 0
            count_check = 1
            onemore_ready = False
            hero_found = False
            
            max_ocr_attempts = int(config.get('SETTINGS', 'max_loop', fallback=10))
            herowant = int(config.get('SETTINGS', 'gearwant', fallback=1))
            open_logscan = config.getboolean('SETTINGS', 'log_scan', fallback=True)
            success_log = config.getboolean('SETTINGS', 'log_succes', fallback=True)

            while count_loop < max_loop and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap() # แคปจอ 1 ครั้งใช้ได้ตลอดลูป
                    
                    # 1. เช็คปุ่มออก (ถ้ากาชาหมด หรือกดยกเลิก)
                    if t.click('bin/pic/cancel1.png'):
                        break

                    # 2. จัดการปุ่ม Skip และ อนิเมชั่นเกียร์
                    t.click('bin/pic/skipgear.png', refresh=False)
                    t.click('bin/pic/gear2.png', refresh=False)
                    t.found_tap('bin/pic/gear3.png', 481, 362, refresh=False)
                    
                    # กดที่เกียร์ 1 หรือ 6 (200R) เพื่อเตรียมเปิดปุ่ม onemore
                    if t.found_any('bin/pic/gear1.png', 'bin/pic/gear6.png'):
                        onemore_ready = True
                        t.tap(551, 401, sleep=0.5, refresh=False)

                    t.snap() # อัปเดตภาพหลังกดอนิเมชั่นต่างๆ

                    # 3. เช็คหน้า onemore และเริ่มกระบวนการ OCR
                    if onemore_ready and t.found(onemore_pic):
                        t.snap()
                        
                        # ปิด Popup เลเวลอัป/กระเป๋าเต็ม
                        t.found_tap('bin/pic/GMP.png', 478, 361)

                        ocr_attempts = 0
                        hero_found = False

                        while ocr_attempts < max_ocr_attempts:
                            ocr_attempts += 1
                            t.snap()

                            # ครอปภาพและทำ OCR
                            gray = cv2.cvtColor(t.img, cv2.COLOR_BGR2GRAY)
                            cropped_gray = gray[330:410, 190:444] # [y:y+h, x:x+w]
                            ocr_results = ocr_simple_easyocr(cropped_gray)

                            if not ocr_results:
                                if open_logscan:
                                    print(f"{Fore.YELLOW}[BOT {bot_num}] OCR can't found (Times {ocr_attempts}){Style.RESET_ALL}")
                                time.sleep(0.1)
                                continue

                            # นับ Vote ข้อความ
                            counter = Counter(ocr_results)
                            most_common_text, count = counter.most_common(1)[0]
                            all_detected_text = " | ".join(ocr_results)
                            joined_text = " ".join([line.strip() for line in ocr_results if line.strip() != ""]).lower()

                            if open_logscan:
                                print(f"{Fore.CYAN}[BOT {bot_num}] Scan Times {ocr_attempts}: {all_detected_text} ({count} vote for '{most_common_text}'){Style.RESET_ALL}")

                            # ตรวจจับ Gear/Hero ตาม Config
                            for i in range(1, herowant + 1):
                                try:
                                    hero_entry = config.get('SETTINGS', f'gear{i}')
                                    if '=' in hero_entry:
                                        conditions_part, result_name = hero_entry.split('=', 1)
                                        result_name = result_name.strip()
                                        raw_conditions = [c.strip() for c in re.split(r'\+|\s+', conditions_part.strip()) if c.strip()]
                                        
                                        all_conditions_met = True
                                        for cond in raw_conditions:
                                            is_negative = cond.startswith('-')
                                            keyword = cond[1:].strip().lower() if is_negative else cond.strip().lower()
                                            found = keyword in joined_text
                                            passed = not found if is_negative else found
                                            if not passed:
                                                all_conditions_met = False
                                                break
                                                
                                        if all_conditions_met:
                                            hero_found = True
                                            gear_names.append(result_name)
                                            if success_log or open_logscan:
                                                print(f"{Fore.YELLOW}[BOT {bot_num}] Found GEAR: {result_name} | All Text: {all_detected_text}{Style.RESET_ALL}")
                                            break
                                    else:
                                        hero_name = hero_entry.strip().lower()
                                        max_score = max(fuzz.partial_ratio(hero_name, ocr_text.lower()) for ocr_text in ocr_results)
                                        if max_score >= 92:
                                            hero_found = True
                                            gear_names.append(hero_entry.strip())
                                            if success_log or open_logscan:
                                                print(f"{Fore.GREEN}[BOT {bot_num}] Found GEAR: {hero_entry.strip()} | All Text: {all_detected_text}{Style.RESET_ALL}")
                                            break
                                except Exception as hero_error:
                                    print(f"{Fore.RED}[BOT {bot_num}] Error to scan GEAR {i}: {str(hero_error)}{Style.RESET_ALL}")
                                    continue

                            # หากเจอ Gear ที่ต้องการ เซฟรูปแล้ว Break ลูป OCR
                            if hero_found:
                                try:
                                    os.makedirs('bin/logs', exist_ok=True)
                                    last_hero = gear_names[-1] if gear_names else "Unknown"
                                    temp_img_path = f"bin/logs/bot_{bot_num}_hero_{last_hero}.png"
                                    cv2.imwrite(temp_img_path, t.img)
                                    success_images.append(temp_img_path)
                                except Exception as e:
                                    print(f"Error saving temp image: {e}")
                                
                                onemore_ready = False
                                break # ออกจาก while OCR_attempts
                                
                            time.sleep(0.1)

                        # สิ้นสุดการ Scan ของรอบนี้
                        if not hero_found:
                            onemore_ready = False
                            if open_logscan:
                                print(f"{Fore.YELLOW}[BOT {bot_num}] No Found Gear before Try {max_ocr_attempts} Times.{Style.RESET_ALL}")
                        else:
                            # ถ้าเจอตัวที่ต้องการแล้ว ให้ออกจาก Loop Gacha ไปเลย (ตามโค้ดเดิม)
                            break 

                    # 4. ลอจิกการกด One More และนับจำนวน
                    t.snap()
                    if not onemore_ready and not hero_found and t.found(onemore_pic):
                        if count_random is not None and count_check >= count_random:
                            break # ถ้าครบโควต้าให้หยุดหมุน
                            
                        if t.click(onemore_pic):
                            count_check += 1
                            time.sleep(0.5)

                except Exception as e:
                    print(f"[BOT {bot_num}] gear_scan_loop Error: {str(e)}")
                    globals()[f'sw_emu{bot_num}'] = False
                    return [], []

            return gear_names, success_images

    def _save_gear_result_and_notify(self, next_file, gear_names, success_images, bot_num, devicsX, config):
        """บันทึกไฟล์ gear + ส่ง Discord"""
        gear_name_str = "_".join(gear_names) if gear_names else ""
        open_logscan  = config.getboolean('SETTINGS', 'log_scan', fallback=True)
        webhook_url   = config.get('link', 'discord_webhook', fallback='0').strip()

        # ── บันทึกไฟล์ ──────────────────────────────────────────────────
        final_path = None
        try:
            found_dir = os.path.join("outputID", "found_gear" if gear_name_str else "no_gear")
            os.makedirs(found_dir, exist_ok=True)

            if os.path.exists(next_file):
                original_name    = os.path.basename(next_file)
                filename_no_ext, ext = os.path.splitext(original_name)
                new_filename     = f"{gear_name_str}_{filename_no_ext}{ext}" if gear_name_str else original_name
                final_path       = os.path.join(found_dir, new_filename)

                shutil.move(next_file, final_path)

                if open_logscan:
                    if gear_name_str:
                        print(f"{Fore.GREEN}✓ BOT {bot_num} Saved: {gear_name_str} -> {new_filename}{Style.RESET_ALL}")
                    else:
                        print(f"{Fore.YELLOW}✓ BOT {bot_num} Saved: No Gear -> {new_filename}{Style.RESET_ALL}")

        except Exception as e:
            print(f"{Fore.RED}✗ Error saving file: {e}{Style.RESET_ALL}")

        # ── Discord ──────────────────────────────────────────────────────
        if webhook_url not in ('0', '') and gear_names and final_path:
            try:
                header_msg = (
                    f"🖼️ **บอทสแกนด้วยภาพของใหม่ของดี**\n"
                    f"🏆 **[BOT {bot_num}] MISSION COMPLETE!**\n"
                    f"👤 **Gear Found:** `{' , '.join(gear_names)}`\n"
                    f"📂 **FileName:** `{os.path.basename(final_path)}`\n"
                    f"📱 **Device:** `{devicsX}`"
                )
                if success_images:
                    send_discord_webhook(webhook_url, header_msg, success_images[0])
                    for extra_img in success_images[1:]:
                        hero_label = os.path.basename(extra_img).split('_')[-1].replace('.png', '')
                        send_discord_webhook(webhook_url, f"🖼️ ExtraShot [BOT {bot_num}]: `{hero_label}`", extra_img)
                else:
                    send_discord_webhook(webhook_url, header_msg)

                for img in success_images:
                    if os.path.exists(img):
                        try: os.remove(img)
                        except: pass
                success_images.clear()

            except Exception as e:
                print(f"Discord Final Summary Error: {e}")

    def login_loop(self, t, dv, bot_num, max_loop=100):
        """รัน login flow คืน True=สำเร็จ, False=timeout, 'restart'=auth fail
        
            login_lrg = self.login_loop(t, dv, bot_num, max_loop=100)
            if login_lrg == 'restart' or login_lrg is False:
                self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))
                if login_lrg == 'restart':
                    _notify(f"❌ BOT {bot_num}: Login ล้มเหลว → {os.path.basename(next_file)}")
                self.autostart2(devicsX, bot_num)  # ใช้ self เดิม
                continue
        
        """
        count_loop = 0
        while count_loop < max_loop and globals().get(f'sw_emu{bot_num}', False):
            count_loop += 1
            try:
                t.snap()
                if t.found('bin/pic/sale.png'):
                    dv.shell("am force-stop com.linecorp.LGRGS")
                # LINE Game terms
                if t.found('bin/pic/Linegame.png'):
                    t.tap(926, 177, sleep=1)
                    t.tap(925, 312, sleep=1)
                    t.tap(924, 396, sleep=1)
                    t.tap(925, 486, sleep=3)
                    t.swipe(597, 447, 588, 150)
                    t.tap(421, 432, sleep=0.5)
                    t.snap()
                t.found_tap('bin/pic/apple_th2.png', 892,482, sleep=0.6)
                t.found_tap('bin/pic/apple_th3.png', 478,406, sleep=0.6)
                if t.found_tap('bin/pic/apple_th5.png', 583,216, sleep=0.6):
                    t.tap(474, 423, sleep=0.6)
                t.found_tap('bin/pic/apple.png', 892,482, sleep=0.6)
                t.click('bin/pic/check.png')
                if t.found('bin/pic/apple_th4.png'):
                    print(f"{Fore.RED}BOT {bot_num}: Found Error files cant connect...{Style.RESET_ALL}")
                    return 'restart'
                if t.found('bin/pic/authfail.png'):
                    print(f"{Fore.RED}BOT {bot_num}: Found Error files cant connect...{Style.RESET_ALL}")
                    return 'restart'
                
                t.click("bin/pic/DSTD.png")
                t.click("bin/pic/X.png")
                t.click("bin/pic/DSTD.png")
                t.click("bin/pic/X.png")
                t.click("bin/pic/DSTD.png")
                t.click("bin/pic/X.png")
                t.click("bin/pic/DSTD.png")
                t.click("bin/pic/X.png")

                t.found_tap('bin/pic/leonard.png', 871,495, sleep=0.6)
                t.found_tap('bin/pic/leonard2.png', 871,495, sleep=0.6)
                if t.click('bin/pic/special_stage.png',sleep=2): dv.shell("input keyevent KEYCODE_BACK")
                if t.found('bin/pic/special_stage1.png'): dv.shell("input keyevent KEYCODE_BACK")
                if t.found('bin/pic/special_stage2.png'): dv.shell("input keyevent KEYCODE_BACK")
                if t.found('bin/pic/mainstate.png'):
                    return True # เจอ mainstate → login สำเร็จ
                t.click("bin/pic/ok1.png")
                t.click("bin/pic/close_adv.png")

                t.click("bin/pic/DSTD.png")
                t.click("bin/pic/X.png")
                t.click("bin/pic/DSTD.png")
                t.click("bin/pic/X.png")
                t.click("bin/pic/DSTD.png")
                t.click("bin/pic/X.png")
                t.click("bin/pic/DSTD.png")
                t.click("bin/pic/X.png")

                if t.found('bin/pic/icongame.png'): dv.shell("monkey -p com.linecorp.LGRGS -c android.intent.category.LAUNCHER 1")

                time.sleep(0.8)

            except Exception as e:
                print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                time.sleep(1)
                continue
        return False  # timeout

    def take_item_gbox(self, t, dv, bot_num, max_loop=100):
        """
            รัน login flow คืน True=สำเร็จ, False=timeout, 'restart'=auth fail
        
            box_main = self.take_item_gbox(t, dv, bot_num, max_loop=100)
            if not box_main:
                # ❌ timeout → เริ่ม loop ใหม่ (ไปดึงไฟล์ถัดไป)
                self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))
                self.autostart2(devicsX, bot_num)
                continue
        
        """     
        # Stage 3/1: รับของ
        count_loop = 0
        while count_loop < max_loop and globals().get(f'sw_emu{bot_num}', False):
            count_loop += 1
            try:
                t.snap()
                if t.found_any('bin/pic/gbox3.png', 'bin/pic/gbox4.png', 'bin/pic/gbox5.png'):
                    break

                t.found_tap("bin/pic/NP.png",838,38)
                t.found_tap("bin/pic/CP.png",838,38)

                t.click('bin/pic/gbox.png',  sleep=0.5)
                t.click('bin/pic/gbox1.png', sleep=0.5)
                t.found_tap('bin/pic/gbox2.png', 549, 356)

            except Exception as e:
                print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                time.sleep(1)
                continue

        if count_loop >= max_loop:
            return False

        # Stage 3/2: ไป mainstate
        count_loop = 0
        while count_loop < max_loop and globals().get(f'sw_emu{bot_num}', False):
            count_loop += 1
            try:
                t.snap()
                if t.found('bin/pic/mainstate.png'):
                    break

                t.found_tap('bin/pic/gbox3.png', 475, 360)
                t.found_tap('bin/pic/gbox4.png', 475, 360)
                t.found_tap('bin/pic/gbox6.png', 803,  35)

            except Exception as e:
                print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                time.sleep(1)
                continue

        if count_loop >= max_loop:
            return False

        return True

    def autostart2(self, devicsX, bot_num):

        adb = AdbClient()
        dv = adb.device(devicsX)
        if not dv:
            return
        #mainloop

        while globals().get(f'sw_emu{bot_num}', False):
            restart = False
            dv.shell("am force-stop com.linecorp.LGRGS")
            time.sleep(1)
            dv.shell("su -c 'rm -r /data/data/com.linecorp.LGRGS/shared_prefs'")
            time.sleep(3)

            #เข้าแบบใหม่2
            count_loop = 0
            while count_loop < 80 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    adb_img = get_screenshot(dv)
                    pos_adb = ImgSearchADB(adb_img, 'bin/pic/icongame.png')
                    if len(pos_adb) > 0:
                        dv.shell("monkey -p com.linecorp.LGRGS -c android.intent.category.LAUNCHER 1")

                        time.sleep(0.5)
                        adb_img = get_screenshot(dv)  # ถ่ายภาพใหม่หลัง action
                    time.sleep(0.8)

                    time.sleep(0.8)
                    adb_img = get_screenshot(dv)
                    pos_adb = ImgSearchADB(adb_img, 'bin/pic/apple.png')
                    if len(pos_adb) > 0:
                        time.sleep(1)
                        dv.shell("am force-stop com.linecorp.LGRGS")
                        return

                except Exception as e:
                    print(f"Loop Error: {e}")
                    time.sleep(1)
            if count_loop >= 80:
                continue
            dv.shell("am force-stop com.linecorp.LGRGS")

    #####    #####    #####    #####    #####    #####    #####    #####    #####    #####

    def bot_re_gen(self, devicsX, bot_num):
        adb = AdbClient()
        dv = adb.device(devicsX)
        if not dv:
            return

        # สร้าง Thread สำหรับตรวจสอบ Retry/Play
        retry_play_thread = start_bot_watchdog(checkretry.check_retry_play_REID, dv, name="BOT_REID")  # [PATCH] watchdog
        t = tooladb(dv)
        #mainloop

        while globals().get(f'sw_emu{bot_num}', False):

            if _is_reboot_pending(devicsX):
                _execute_pending_reboot(devicsX)
                try:
                    _adb = AdbClient()
                    dv = _adb.device(devicsX)
                    t = tooladb(dv)
                except Exception as e:
                    print(f"[BOT {bot_num}] reconnect failed: {e}")
                    continue

            # โหลดค่าตั้งจาก config
            config = configparser.ConfigParser()
            config.read('bin/config.ini', encoding='utf-8')
            config.read('bin/LinkURL.ini', encoding='utf-8')
            gachaselect = config.getint('SETTINGS', 'gachaselect')
            herowant = config.getint('SETTINGS', 'gearwant')
            max_ocr_attempts = int(config.get('SETTINGS', 'max_loop', fallback=40))
            open_logscan = config.getboolean('SETTINGS', 'log_scan', fallback=True)
            success_log = config.getboolean('SETTINGS', 'log_succes', fallback=True)
            ruby_use = config.getboolean('SETTINGS', 'ruby_use', fallback=True)
            hero_names = []  # เก็บชื่อ Hero ทั้งหมดที่พบ
            count_loop = 0

            ###########################################
            restart = False
            # Stage 1: เตรียมเกม
            dv.shell("am force-stop com.android.browser")
            dv.shell("pm clear com.android.browser")
            dv.shell("am force-stop com.linecorp.LGRGS")
            time.sleep(1)
            dv.shell("su -c 'rm -r /data/data/com.linecorp.LGRGS/shared_prefs'")
            time.sleep(2)

            # Stage 2: เปิดเกมจนเจอ guest login
            count_loop = 0
            restart = False
            while count_loop < 180 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found('bin/pic/Glogin.png'):
                        break
                    if t.found('bin/pic/icongame.png'):
                        dv.shell("monkey -p com.linecorp.LGRGS -c android.intent.category.LAUNCHER 1")
                        time.sleep(0.5)
                        t.snap()
                    if t.found('bin/pic/Glogin.png'):
                        break
                    time.sleep(0.5)
                except Exception as e:
                    print(f"[BOT {bot_num}] Error: {str(e)}")
                    globals()[f'sw_emu{bot_num}'] = False
                    return
            if count_loop >= 180:
                continue
            if restart:
                dv.shell("am force-stop com.linecorp.LGRGS")
                continue

            # Stage 3: ล็อกอินเกม
            count_loop = 0
            while count_loop < 180 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found('bin/pic/SNn.png'):
                        break
                    if t.found_any('bin/pic/Mterm.png', 'bin/pic/Mterm1.png', 'bin/pic/Mterm2.png', 'bin/pic/Mterm3.png', 'bin/pic/Mterm4.png'):
                        restart = True
                        break
                    t.click('bin/pic/Glogin.png')
                    t.click('bin/pic/login.png')
                    t.click('bin/pic/oklogin.png')
                    t.click('bin/pic/ok1.png')
                    if t.found('bin/pic/Linegame.png'):
                        t.tap(926, 177, sleep=1, refresh=False)
                        t.tap(925, 312, sleep=1, refresh=False)
                        t.tap(924, 396, sleep=1, refresh=False)
                        t.tap(925, 486, sleep=3, refresh=False)
                        t.swipe(597, 447, 588, 150, refresh=False)
                        time.sleep(1)
                        t.tap(421, 432)
                    time.sleep(0.5)
                except Exception as e:
                    print(f"[BOT {bot_num}] Error: {str(e)}")
                    globals()[f'sw_emu{bot_num}'] = False
                    return
            if count_loop >= 180:
                continue
            if restart:
                dv.shell("am force-stop com.linecorp.LGRGS")
                continue

            # Stage 4: เล่นหน้าฝึกสอน
            count_loop = 0
            while count_loop < 180 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found('bin/pic/1s.png'):
                        break
                    t.click('bin/pic/mainstate.png')
                    if t.found('bin/pic/Terms.png'):
                        t.tap(924, 151, sleep=0.5, refresh=False)
                        t.tap(924, 281, sleep=0.5, refresh=False)
                        t.tap(924, 367, sleep=0.5, refresh=False)
                        t.tap(420, 453)
                    t.click_any('bin/pic/ok1.png', 'bin/pic/ok2.png', 'bin/pic/ok3.png')
                    if t.found('bin/pic/jessica_ok.png'):
                        t.tap(390, 436)
                    t.click('bin/pic/skip.png')
                    if t.found('bin/pic/playttl.png'):
                        t.tap(280, 471, sleep=0.5, refresh=False)
                        t.tap(377, 476, sleep=0.5, refresh=False)
                        t.tap(484, 476, sleep=0.5, refresh=False)
                        t.tap(582, 477, sleep=0.5, refresh=False)
                        t.tap(685, 480, sleep=0.5, refresh=False)
                        t.tap(809, 474, sleep=0.5, refresh=False)
                        t.tap(153, 472)
                    time.sleep(0.5)
                except Exception as e:
                    print(f"[BOT {bot_num}] Error: {str(e)}")
                    globals()[f'sw_emu{bot_num}'] = False
                    return
            if count_loop >= 180:
                continue

            # Stage 5: ไปเล่นด่าน 1 จนถึงหน้ากาชา
            count_loop = 0
            while count_loop < 180 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found('bin/pic/gacha.png'):
                        break
                    t.click('bin/pic/mainstate.png')
                    t.click('bin/pic/1s.png')
                    t.click('bin/pic/1s1.png')
                    t.click('bin/pic/fireball.png')
                    t.click('bin/pic/start.png')
                    t.click('bin/pic/win.png')
                    t.click('bin/pic/SCB.png')
                    t.click_any('bin/pic/ok1.png', 'bin/pic/ok2.png', 'bin/pic/ok3.png')
                    if t.found('bin/pic/jessica_ok.png'):
                        t.tap(390, 436)
                    t.click('bin/pic/skip.png')
                    t.click('bin/pic/oklevelup.png')
                    if t.found('bin/pic/playstage.png'):
                        t.tap(280, 471, sleep=0.5, refresh=False)
                        t.tap(377, 476, sleep=0.5, refresh=False)
                        t.tap(484, 476, sleep=0.5, refresh=False)
                        t.tap(582, 477, sleep=0.5, refresh=False)
                        t.tap(48, 43, sleep=0.5, refresh=False)
                        t.tap(153, 472)
                    time.sleep(0.5)
                except Exception as e:
                    print(f"[BOT {bot_num}] Error: {str(e)}")
                    globals()[f'sw_emu{bot_num}'] = False
                    return
            if count_loop >= 180:
                continue

            lv3_found = False

            # Stage 6: หน้ากาชา จนเจอ save
            count_loop = 0
            while count_loop < 180 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found_any('bin/pic/save.png', 'bin/pic/X1.png', 'bin/pic/main.png'):
                        break
                    t.click('bin/pic/myteam.png')
                    t.click('bin/pic/Tor.png')
                    if t.found('bin/pic/d1.png'):
                        t.click('bin/pic/d1.png', refresh=False)
                        time.sleep(0.5)
                        t.swipe(475, 200, 172, 417, refresh=False)
                        time.sleep(0.5)
                        t.swipe(77, 458, 477, 196)
                    t.click('bin/pic/myteam1.png')
                    t.click('bin/pic/Ngacha1.png')
                    t.click('bin/pic/gacha.png')
                    t.click_any('bin/pic/ok1.png', 'bin/pic/ok2.png', 'bin/pic/ok3.png')
                    if t.found('bin/pic/jessica_ok.png'):
                        t.tap(390, 436)
                    t.click('bin/pic/skip.png')
                    t.click('bin/pic/skip1.png')
                    t.click('bin/pic/oklevelup.png')
                    time.sleep(0.5)
                except Exception as e:
                    print(f"[BOT {bot_num}] Error: {str(e)}")
                    globals()[f'sw_emu{bot_num}'] = False
                    return
            if count_loop >= 180:
                continue

            # Stage 7/1: โหลดทรัพยาการ
            count_loop = 0
            while count_loop < 180 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found('bin/pic/lv3.png'):
                        lv3_found = True
                    if t.found('bin/pic/main.png'):
                        t.tap(26, 26, sleep=1)
                    t.click('bin/pic/save.png', sleep=1)
                    t.click('bin/pic/X.png', sleep=1)
                    if t.found('bin/pic/lv3.png'):
                        lv3_found = True
                    if t.found('bin/pic/mainstate.png'):
                        break
                    t.click('bin/pic/ok1.png', sleep=1)
                    t.click('bin/pic/ok2.png', sleep=1)
                    t.click('bin/pic/ok3.png')
                    if t.found('bin/pic/jessica_ok.png'):
                        t.tap(390, 436, sleep=1)
                    t.click('bin/pic/skip.png', sleep=1)
                    t.click('bin/pic/skip1.png', sleep=1)
                    t.click('bin/pic/oklevelup.png', sleep=1)
                    time.sleep(0.5)
                except Exception as e:
                    print(f"[BOT {bot_num}] Error: {str(e)}")
                    globals()[f'sw_emu{bot_num}'] = False
                    return
            if count_loop >= 180:
                continue

            if lv3_found:
                count_loop = 0
                while count_loop < 180 and globals().get(f'sw_emu{bot_num}', False):
                    count_loop += 1
                    try:
                        t.snap()
                        if t.found_any('bin/pic/1s.png', 'bin/pic/1s2.png'):
                            dv.shell("am force-stop com.linecorp.LGRGS")
                            break
                        t.click('bin/pic/save.png')
                        t.click('bin/pic/X.png')
                        t.click('bin/pic/mainstate.png')
                    except Exception as e:
                        print(f"[BOT {bot_num}] Error: {str(e)}")
                        globals()[f'sw_emu{bot_num}'] = False
                        return
                if count_loop >= 180:
                    continue

            else:
                # Stage 7/2: โหลดทรัพยาการ แล้วเล่นอีกรอบ win ออกเกม
                count_loop = 0
                while count_loop < 180 and globals().get(f'sw_emu{bot_num}', False):
                    count_loop += 1
                    try:
                        t.snap()
                        if t.found('bin/pic/win.png'):
                            break
                        if t.found('bin/pic/apple.png'):
                            restart = True
                            break
                        t.click('bin/pic/save.png')
                        t.click('bin/pic/X.png')
                        t.click('bin/pic/mainstate.png')
                        t.click('bin/pic/1s.png')
                        t.click('bin/pic/1s2.png')
                        t.click('bin/pic/1s1.png')
                        t.click('bin/pic/start.png', sleep=1)
                        t.click_any('bin/pic/ok1.png', 'bin/pic/ok2.png', 'bin/pic/ok3.png')
                        t.click('bin/pic/skip.png')
                        t.click('bin/pic/skip1.png')
                        t.click('bin/pic/oklevelup.png')
                        if t.found('bin/pic/playstage.png'):
                            t.tap(280, 471, sleep=0.5, refresh=False)
                            t.tap(377, 476, sleep=0.5, refresh=False)
                            t.tap(484, 476, sleep=0.5, refresh=False)
                            t.tap(582, 477, sleep=0.5, refresh=False)
                            t.tap(48, 43, sleep=0.5, refresh=False)
                            t.tap(153, 472)
                    except Exception as e:
                        print(f"[BOT {bot_num}] Error: {str(e)}")
                        globals()[f'sw_emu{bot_num}'] = False
                        return
                if count_loop >= 180:
                    continue

            if restart:
                dv.shell("am force-stop com.linecorp.LGRGS")
                continue

            t.snap()
            if t.found('bin/pic/win.png'):
                dv.shell("am force-stop com.linecorp.LGRGS")
                time.sleep(1)

            # Stage 8: เข้าเกม จนเจอ mainstart
            hero_found = False
            count_loop = 0
            while count_loop < 180 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found('bin/pic/mainstate.png'):
                        hero_found = True
                        break
                    if t.found('bin/pic/apple.png'):
                        restart = True
                        break
                    if t.found('bin/pic/win.png'):
                        dv.shell("am force-stop com.linecorp.LGRGS")
                        time.sleep(1)
                        t.snap()
                    t.click('bin/pic/Re2.png')
                    t.click('bin/pic/close_adv.png')
                    if t.found('bin/pic/icongame.png'):
                        dv.shell("monkey -p com.linecorp.LGRGS -c android.intent.category.LAUNCHER 1")
                        time.sleep(0.5)
                        t.snap()
                    t.click('bin/pic/Re2.png')
                    t.click('bin/pic/X.png', sleep=1)
                    t.click('bin/pic/X.png', sleep=1)
                    t.click('bin/pic/ok1.png')
                    time.sleep(0.5)
                except Exception as e:
                    print(f"[BOT {bot_num}] Error in Stage 8: {str(e)}")
                    time.sleep(1)
            if count_loop >= 180:
                continue
            if restart:
                dv.shell("am force-stop com.linecorp.LGRGS")
                continue

            # Stage 9/1: 7days รับตั๋ว
            count_loop = 0
            while count_loop < 180 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    t.click('bin/pic/7days.png')
                    t.found_tap('bin/pic/7days1.png', 313, 441)
                    if t.found_tap('bin/pic/7days2.png', 839, 36) : break
                    t.click_all_found("bin/pic/ok1.png",'bin/pic/ok2.png','bin/pic/ok3.png')
                    t.found_tap('bin/pic/jessica_ok.png',390,436)
                    time.sleep(0.5)
                except Exception as e:
                    print(f"[BOT {bot_num}] Error: {str(e)}")
                    globals()[f'sw_emu{bot_num}'] = False
                    return
            if count_loop >= 180:
                continue  

            # Stage 9/2: 7days รับตั๋ว
            count_loop = 0
            while count_loop < 180 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found('bin/pic/acceptall.png'):break

                    t.found_tap('bin/pic/7days2.png',839,36)
                    t.found_tap('bin/pic/BE.png',813,37)
                    t.click("bin/pic/GB.png")
                    t.click_all_found("bin/pic/ok1.png",'bin/pic/ok2.png','bin/pic/ok3.png')
                    t.found_tap('bin/pic/jessica_ok.png',390,436)
                    time.sleep(0.5)
                except Exception as e:
                    print(f"[BOT {bot_num}] Error: {str(e)}")
                    globals()[f'sw_emu{bot_num}'] = False
                    return
            if count_loop >= 180:
                continue  

            # Stage 10/1: รับของ
            count_loop = 0
            while count_loop < 100 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found_any('bin/pic/gbox3.png','bin/pic/gbox4.png','bin/pic/gbox5.png'):break

                    t.click('bin/pic/gbox.png')
                    t.click('bin/pic/gbox1.png')
                    t.found_tap('bin/pic/gbox2.png',549,356)

                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    time.sleep(1)
                    continue
            if count_loop >= 100:
                continue

            # Stage 10/2: ไป main 
            count_loop = 0
            while count_loop < 100 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()

                    if t.found('bin/pic/mainstate.png'):break

                    t.found_tap('bin/pic/gbox3.png',549,356)
                    t.found_tap('bin/pic/gbox4.png',549,356)
                    t.found_tap('bin/pic/gbox6.png',803,35)

                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    time.sleep(1)
                    continue
            if count_loop >= 100:
                continue

            # Stage 10/3: ไปหน้ากาชา
            count_loop = 0
            while count_loop < 100 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    t.click("bin/pic/okgem.png")
                    t.found_tap('bin/pic/mainstate.png',664,142)
                    t.found_tap('bin/pic/gbox3.png',475,360)
                    t.found_tap('bin/pic/gbox4.png',475,360)
                    t.found_tap('bin/pic/gbox6.png',803,35)
                    if t.found('bin/pic/gacha2.png'):break

                    time.sleep(0.8)        
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    time.sleep(1)
                    continue

            t.snap()
            t.click('bin/pic/okgem.png')
            dv.shell("input tap 804 84")

            gacha_fixed = {1: (750,180), 2: (747,309), 3: (740,382)}
            if gachaselect in gacha_fixed:
                t.tap(*gacha_fixed[gachaselect])
            elif 4 <= gachaselect <= 7:
                count_loop = 0
                while count_loop < 60:
                    count_loop += 1
                    t.snap()
                    if t.click(f'bin/pic/gachaselect/gacha{gachaselect}.png'):
                        break
                    time.sleep(1)
                    t.swipe(796,166,796,115,1000)
                    time.sleep(1.5)

            hero_names, success_images = self.gear_scan_loop(t, dv, bot_num, config)

            # Stage 12 : gacha  และตรวจสอบ 
            while count_loop < 100 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()

                    if t.found('bin/pic/url03.png'):dv.shell("am force-stop com.android.browser")
                    t.found_tap('bin/pic/cancel1.png',406,355)
                    t.found_tap('bin/pic/ruby.png',401,404)
                    t.found_tap('bin/pic/cancel3.png',401,404)
                    t.click('bin/pic/V.png')
                    t.click('bin/pic/home.png')
                    t.found_tap('bin/pic/end1.png',476,359)
                    if t.found('bin/pic/mainstate.png'):break
                except Exception as e:
                    print(f"[BOT {bot_num}] Error: {str(e)}")
                    globals()[f'sw_emu{bot_num}'] = False
                    return
            if count_loop >= 100:
                continue                  

            # ★★★★★ จบ Stage 5 แล้ว ทำการเก็บไฟล์ ★★★★★
            hero_name_str = "_".join(hero_names)

            # บันทึกบัญชีหรือเริ่มใหม่ 402, 404
            if len(hero_names) > 0:
                # รอจนกว่าจะเจอหน้าหลัก
                while globals().get(f'sw_emu{bot_num}', False):
                    try:
                        t.snap()

                        if t.found('bin/pic/coppyid.png'):break

                        t.click('bin/pic/settings.png')
                        t.click('bin/pic/settings2.png')
                        t.click('bin/pic/settings3.png')

                    except Exception as e:
                        print(f"[BOT] Error: {str(e)}")
                        time.sleep(1)

                # ดึงข้อมูลบัญชี
                game_name = pyperclip.paste()
                os.makedirs("outputID/backup", exist_ok=True)

                # คัดลอกไฟล์บัญชี (ไม่แสดงผลลัพธ์)
                subprocess.run([
                    'bin/adb/adb.exe', "-s", devicsX, "shell", "su -c",
                    "'cp /data/data/com.linecorp.LGRGS/shared_prefs/_LINE_COCOS_PREF_KEY.xml /sdcard/temp_root_backup.xml'"
                ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                time.sleep(1)

                # ดึงไฟล์จากอุปกรณ์ (ไม่แสดงผลลัพธ์)
                subprocess.run([
                    'bin/adb/adb.exe', "-s", devicsX, "pull",
                    "/sdcard/temp_root_backup.xml",
                    f"outputID/backup/{hero_name_str}_{game_name}_JEABDOOKDUIBOT.xml"
                ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

                # ลบไฟล์ชั่วคราว (ไม่แสดงผลลัพธ์)
                subprocess.run([
                    'bin/adb/adb.exe', "-s", devicsX, "shell", "su -c",
                    "'rm /sdcard/temp_root_backup.xml'"
                ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                time.sleep(1)
                
                #print(f"[BOT {bot_num}] บันทึกบัญชี {hero_name} สำเร็จแล้ว")
            else:
                while globals().get(f'sw_emu{bot_num}', False):
                    try:
                        t.snap()

                        if t.found('bin/pic/coppyid.png'):break

                        t.click('bin/pic/settings.png')
                        t.click('bin/pic/settings2.png')
                        t.click('bin/pic/settings3.png')
                    except Exception as e:
                        print(f"[BOT] Error: {str(e)}")
                        time.sleep(1)

                # ดึงข้อมูลบัญชี
                game_name = pyperclip.paste()
                os.makedirs("outputID/GenIDv2", exist_ok=True)

                # คัดลอกไฟล์บัญชี (ไม่แสดงผลลัพธ์)
                subprocess.run([
                    'bin/adb/adb.exe', "-s", devicsX, "shell", "su -c",
                    "'cp /data/data/com.linecorp.LGRGS/shared_prefs/_LINE_COCOS_PREF_KEY.xml /sdcard/temp_root_backup.xml'"
                ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                time.sleep(1)

                # ดึงไฟล์จากอุปกรณ์ (ไม่แสดงผลลัพธ์)
                subprocess.run([
                    'bin/adb/adb.exe', "-s", devicsX, "pull",
                    "/sdcard/temp_root_backup.xml",
                    f"outputID/GenIDv2/{game_name}_JEABDOOKDUIBOT.xml"
                ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

                # ลบไฟล์ชั่วคราว (ไม่แสดงผลลัพธ์)
                subprocess.run([
                    'bin/adb/adb.exe', "-s", devicsX, "shell", "su -c",
                    "'rm /sdcard/temp_root_backup.xml'"
                ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                time.sleep(1)

            # ปิดเกมไม่ว่าจะเจอ Hero หรือไม่
            dv.shell("am force-stop com.linecorp.LGRGS")
            time.sleep(1)
            # ★★★★★ ส่วนส่งสรุปเข้า Discord (วางไว้หลังบันทึกไฟล์ XML) ★★★★★
            webhook_url = config.get('link', 'discord_webhook', fallback='0').strip()
            
            if webhook_url != '0' and webhook_url != '' and len(hero_names) > 0:
                try:
                    # 1. เตรียมข้อมูลข้อความ
                    hero_found_list = " , ".join(hero_names)

                    # ชื่อไฟล์ที่บันทึก (อ้างอิงจากโค้ดที่คุณใช้ pull ไฟล์)
                    final_filename = f"{hero_name_str}_{game_name}_JEABDOOKDUI.xml"

                    header_msg = (
                        f"🏆 **[BOT {bot_num}] MISSION COMPLETE!**\n"
                        f"👤 **Hero Found:** `{hero_found_list}`\n"
                        f"📂 **FileName:** `{final_filename}`\n"
                        f"📱 **Device:** `{devicsX}`"
                    )

                    # 2. ส่งข้อความหลักพร้อมรูปแรก
                    first_img = success_images[0] if success_images else None
                    send_discord_webhook(webhook_url, header_msg, first_img)

                    # 3. ถ้ามีรูปมากกว่า 1 (เช่น เจอหลายตัว) ให้ส่งรูปที่เหลือตามไป
                    if len(success_images) > 1:
                        for extra_img in success_images[1:]:
                            hero_label = extra_img.split('_')[-1].replace('.png', '')
                            send_discord_webhook(webhook_url, f"🖼️ ExtraShot [BOT {bot_num}]: `{hero_label}`", extra_img)
                    
                    # 4. (Option) ลบรูปทิ้งหลังส่งเสร็จเพื่อประหยัดพื้นที่
                    for img in success_images:
                        if os.path.exists(img): os.remove(img)
                    success_images.clear() # เคลียร์ลิสต์รอรอบใหม่

                except Exception as e:
                    print(f"Discord Final Summary Error: {e}")

    def Login_GearRandom_normal(self, devicsX, bot_num):
        
        # สร้างโฟลเดอร์ process สำหรับบอทนี้
        process_dir = os.path.join("bin", "process", f"bot{bot_num}")
        os.makedirs(process_dir, exist_ok=True)
        
        adb = AdbClient()
        dv = adb.device(devicsX)
        if not dv:
            return
        
        # สร้าง Thread สำหรับตรวจสอบ Retry/Play
        retry_play_thread = threading.Thread(target=checkretry.check_retry_play, args=(dv,))
        retry_play_thread.daemon = True
        retry_play_thread.start()
        #loop bot reid

        adb().autostart2(devicsX, bot_num)
        t = tooladb(dv)

        # Stage 1: # ย้ายไฟล์จาก backup 
        stop_program =0
        while globals().get(f'sw_emu{bot_num}', False):
            restart=False
            # โหลดค่าตั้งจาก config
            config = configparser.ConfigParser()
            config.read('bin/config.ini', encoding='utf-8')
            config.read('bin/LinkURL.ini', encoding='utf-8')
            gachaselect = config.getint('SETTINGS', 'gachaselect')
            herowant = config.getint('SETTINGS', 'gearwant')
            open_logscan = config.getboolean('SETTINGS', 'log_scan', fallback=True)
            success_log = config.getboolean('SETTINGS', 'log_succes', fallback=True)

            # 🔍 เคลียร์ไฟล์ค้างก่อนเริ่มทำงานใหม่
            process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
            login_fail_dir = os.path.join(OUTPUT_DIR, "login_fail")
            os.makedirs(login_fail_dir, exist_ok=True)

            dv.shell("am force-stop com.linecorp.LGRGS")
            time.sleep(1)
            dv.shell("am force-stop com.android.gallery3d")

            next_file, stop_program, do_continue, do_return = self._setup_next_file(
                dv, devicsX, bot_num, stop_program, process_dir
            )
            if do_return:
                return "READY_DONE"
            if do_continue:
                continue

            login_lrg = self.login_loop(t, dv, bot_num, max_loop=100)
            if login_lrg == 'restart' or login_lrg is False:
                self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))
                if login_lrg == 'restart':
                    _notify(f"❌ BOT {bot_num}: Login ล้มเหลว → {os.path.basename(next_file)}")
                self.autostart2(devicsX, bot_num)  # ใช้ self เดิม
                continue

            box_main = self.take_item_gbox(t, dv, bot_num, max_loop=100)
            if not box_main:
                # ❌ timeout → เริ่ม loop ใหม่ (ไปดึงไฟล์ถัดไป)
                self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))
                self.autostart2(devicsX, bot_num)
                continue


            # Stage 4: ไปหน้ากาชา
            count_loop = 0
            while count_loop < 100 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    t.click("bin/pic/okgem.png")
                    t.found_tap('bin/pic/mainstate.png',664,142)
                    t.found_tap('bin/pic/gbox3.png',475,360)
                    t.found_tap('bin/pic/gbox4.png',475,360)
                    t.found_tap('bin/pic/gbox6.png',803,35)
                    if t.found('bin/pic/gacha2.png'):break

                    time.sleep(0.8)        
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    time.sleep(1)
                    continue

            t.snap()
            t.click('bin/pic/okgem.png')
            dv.shell("input tap 804 84")

            gacha_fixed = {1: (750,180), 2: (747,309), 3: (740,382)}
            if gachaselect in gacha_fixed:
                t.tap(*gacha_fixed[gachaselect])
            elif 4 <= gachaselect <= 7:
                count_loop = 0
                while count_loop < 60:
                    count_loop += 1
                    t.snap()
                    if t.click(f'bin/pic/gachaselect/gacha{gachaselect}.png'):
                        break
                    time.sleep(1)
                    t.swipe(796,166,796,115,1000)
                    time.sleep(1.5)

            # Stage 5: สุ่มgear
            hero_names, success_images = self.gear_scan_loop(t, dv, bot_num, config)
            self._save_result_and_notify(next_file, hero_names, success_images, bot_num, devicsX, config)

    def login_randomGear_takepass(self, devicsX, bot_num):

        process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
        os.makedirs(process_dir, exist_ok=True)
                       
        adbs = AdbClient()
        dv = adbs.device(devicsX)
        if not dv:
            return
        
        retry_play_thread = start_bot_watchdog(checkretry.check_retry_play, dv, name="BOT")  # [PATCH] watchdog
        t = tooladb(dv)
        adb().autostart2(devicsX, bot_num)
        stop_program = 0
        while globals().get(f'sw_emu{bot_num}', False):
            config = configparser.ConfigParser()
            config.read('bin/config.ini', encoding='utf-8')
            config.read('bin/LinkURL.ini', encoding='utf-8')
            gachaselect = config.getint('SETTINGS', 'gachaselect')
            process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
            os.makedirs(process_dir, exist_ok=True)

            if _is_reboot_pending(devicsX):
                _execute_pending_reboot(devicsX)
                try:
                    _adb = AdbClient()
                    dv = _adb.device(devicsX)
                    t = tooladb(dv)
                except Exception as e:
                    print(f"[BOT {bot_num}] reconnect failed: {e}")
                    continue

            dv.shell("am force-stop com.linecorp.LGRGS")
            time.sleep(1)

            restart = False
            # 🔍 เคลียร์ไฟล์ค้างก่อนเริ่มทำงานใหม่
            process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
            login_fail_dir = os.path.join(OUTPUT_DIR, "login_fail")
            os.makedirs(login_fail_dir, exist_ok=True)

            next_file, stop_program, do_continue, do_return = self._setup_next_file(
                dv, devicsX, bot_num, stop_program, process_dir
            )
            if do_return:
                return "READY_DONE"
            if do_continue:
                continue

            login_lrg = self.login_loop(t, dv, bot_num, max_loop=100)
            if login_lrg == 'restart' or login_lrg is False:
                self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))
                if login_lrg == 'restart':
                    _notify(f"❌ BOT {bot_num}: Login ล้มเหลว → {os.path.basename(next_file)}")
                self.autostart2(devicsX, bot_num)  # ใช้ self เดิม
                continue


            # Stage 3: ไป pass จนกด SM
            count_loop = 0
            while count_loop < 100 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found('bin/pic/SM.png'):break
                    t.click_all_found("bin/pic/pass1.png",'bin/pic/pass2.png',"bin/pic/ok4.png")
                    t.found_tap('bin/pic/pass3.png',556,78)
                    t.found_tap('bin/pic/gbox2.png',549,356)
                    time.sleep(0.8)
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    time.sleep(1)
                    continue
            if count_loop >= 100:
                continue 

            # Stage 4: รับบี้
            count_loop = 0
            while count_loop < 100 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    t.found_tap('bin/pic/passclear.png',788,156)
                    if t.found_any("bin/pic/endpass1.png",'bin/pic/endpass2.png','bin/pic/endpass3.png','bin/pic/endpass4.png','bin/pic/endpass5.png','bin/pic/endpass6.png','bin/pic/endpass7.png'):break
                    t.click('bin/pic/ok5.png')
                    t.click('bin/pic/SM.png')
                    t.click_all_found("bin/pic/pass1.png","bin/pic/ok4.png")
                    time.sleep(0.8)
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    time.sleep(1)
                    continue
            if count_loop >= 100:
                continue 

            # Stage 5: กดออก pass จนเจอ main
            count_loop = 0
            while count_loop < 100 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()

                    if t.found('bin/pic/mainstate.png'):break

                    if t.found_any("bin/pic/endpass1.png","bin/pic/endpass2.png","bin/pic/endpass3.png","bin/pic/endpass4.png","bin/pic/endpass5.png","bin/pic/endpass6.png","bin/pic/endpass7.png"):
                        t.tap(27, 28)

                    t.click('bin/pic/cancel.png')
                    t.click('bin/pic/x.png')

                    time.sleep(0.8)

                except Exception as e:
                    print(f"[BOT {bot_num}] Error: {str(e)}")
                    time.sleep(1)
                    return
            if count_loop >= 100:
                continue 
            
            box_main = self.take_item_gbox(t, dv, bot_num, max_loop=100)
            if not box_main:
                # ❌ timeout → เริ่ม loop ใหม่ (ไปดึงไฟล์ถัดไป)
                self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))
                self.autostart2(devicsX, bot_num)
                continue

            # Stage 4: ไปหน้ากาชา
            count_loop = 0
            while count_loop < 100 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found('bin/pic/gear5.png'):
                        break
                    t.click('bin/pic/okgem.png')
                    t.click('bin/pic/gear4.png')
                    t.found_tap('bin/pic/mainstate.png', 664, 142)
                    t.found_tap('bin/pic/gbox3.png', 475, 360)
                    t.found_tap('bin/pic/gbox4.png', 475, 360)
                    t.found_tap('bin/pic/gbox6.png', 803, 35)
                except Exception as e:
                    print(f"[BOT {bot_num}] Error: {str(e)}")
                    time.sleep(1)
                    return
            if count_loop >= 100:
                continue

            dv.shell("input tap 804 84")

            gacha_fixed = {1: (750,180), 2: (747,309), 3: (740,382)}
            if gachaselect in gacha_fixed:
                t.tap(*gacha_fixed[gachaselect])
            elif 4 <= gachaselect <= 7:
                count_loop = 0
                while count_loop < 60:
                    count_loop += 1
                    t.snap()
                    if t.click(f'bin/pic/gachaselect/gacha{gachaselect}.png'):
                        break
                    time.sleep(1)
                    t.swipe(796,166,796,115,1000)
                    time.sleep(1.5)

            # Stage 5: สุ่ม gear
            hero_names, success_images = self.gear_scan_loop(t, dv, bot_num, config)
            self._save_result_and_notify(next_file, hero_names, success_images, bot_num, devicsX, config)

    def login_randomGear_takepass_Count(self, devicsX, bot_num):

        process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
        os.makedirs(process_dir, exist_ok=True)
                       
        adbs = AdbClient()
        dv = adbs.device(devicsX)
        if not dv:
            return
        
        retry_play_thread = start_bot_watchdog(checkretry.check_retry_play, dv, name="BOT")  # [PATCH] watchdog
        t = tooladb(dv)
        adb().autostart2(devicsX, bot_num)
        stop_program = 0
        while globals().get(f'sw_emu{bot_num}', False):
            config = configparser.ConfigParser()
            config.read('bin/config.ini', encoding='utf-8')
            config.read('bin/LinkURL.ini', encoding='utf-8')
            count_random = config.getint('SETTINGS', 'count_random')
            gachaselect = config.getint('SETTINGS', 'gachaselect')
            process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
            os.makedirs(process_dir, exist_ok=True)

            if _is_reboot_pending(devicsX):
                _execute_pending_reboot(devicsX)
                try:
                    _adb = AdbClient()
                    dv = _adb.device(devicsX)
                    t = tooladb(dv)
                except Exception as e:
                    print(f"[BOT {bot_num}] reconnect failed: {e}")
                    continue

            dv.shell("am force-stop com.linecorp.LGRGS")
            time.sleep(1)

            restart = False
            # 🔍 เคลียร์ไฟล์ค้างก่อนเริ่มทำงานใหม่
            process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
            login_fail_dir = os.path.join(OUTPUT_DIR, "login_fail")
            os.makedirs(login_fail_dir, exist_ok=True)

            next_file, stop_program, do_continue, do_return = self._setup_next_file(
                dv, devicsX, bot_num, stop_program, process_dir
            )
            if do_return:
                return "READY_DONE"
            if do_continue:
                continue

            login_lrg = self.login_loop(t, dv, bot_num, max_loop=100)
            if login_lrg == 'restart' or login_lrg is False:
                self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))
                if login_lrg == 'restart':
                    _notify(f"❌ BOT {bot_num}: Login ล้มเหลว → {os.path.basename(next_file)}")
                self.autostart2(devicsX, bot_num)  # ใช้ self เดิม
                continue


            # Stage 3: ไป pass จนกด SM
            count_loop = 0
            while count_loop < 100 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found('bin/pic/SM.png'):break
                    t.click_all_found("bin/pic/pass1.png",'bin/pic/pass2.png',"bin/pic/ok4.png")
                    t.found_tap('bin/pic/pass3.png',556,78)
                    t.found_tap('bin/pic/gbox2.png',549,356)
                    time.sleep(0.8)
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    time.sleep(1)
                    continue
            if count_loop >= 100:
                continue 

            # Stage 4: รับบี้
            count_loop = 0
            while count_loop < 100 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    t.click('bin/pic/SM.png')
                    t.click_all_found("bin/pic/pass1.png","bin/pic/ok4.png")
                    t.found_tap('bin/pic/pass3.png',556,78)
                    t.found_tap('bin/pic/gbox2.png',549,356)
                    t.found_tap('bin/pic/passclear.png',788,156)
                    if t.found_any("bin/pic/endpass1.png",'bin/pic/endpass2.png','bin/pic/endpass3.png','bin/pic/endpass4.png','bin/pic/endpass5.png','bin/pic/endpass6.png','bin/pic/endpass7.png'):break
                    t.click('bin/pic/ok5.png')
                    time.sleep(0.8)
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    time.sleep(1)
                    continue
            if count_loop >= 100:
                continue 

            # Stage 5: กดออก pass จนเจอ main
            count_loop = 0
            while count_loop < 100 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()

                    if t.found('bin/pic/mainstate.png'):break

                    if t.found_any("bin/pic/endpass1.png","bin/pic/endpass2.png","bin/pic/endpass3.png","bin/pic/endpass4.png","bin/pic/endpass5.png","bin/pic/endpass6.png","bin/pic/endpass7.png"):
                        t.tap(27, 28)

                    t.click('bin/pic/cancel.png')
                    t.click('bin/pic/x.png')

                    time.sleep(0.8)

                except Exception as e:
                    print(f"[BOT {bot_num}] Error: {str(e)}")
                    time.sleep(1)
                    return
            if count_loop >= 100:
                continue 
            
            box_main = self.take_item_gbox(t, dv, bot_num, max_loop=100)
            if not box_main:
                # ❌ timeout → เริ่ม loop ใหม่ (ไปดึงไฟล์ถัดไป)
                self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))
                self.autostart2(devicsX, bot_num)
                continue

            # Stage 4: ไปหน้ากาชา
            count_loop = 0
            while count_loop < 100 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found('bin/pic/gear5.png'):
                        break
                    t.click('bin/pic/okgem.png')
                    t.click('bin/pic/gear4.png')
                    t.found_tap('bin/pic/mainstate.png', 664, 142)
                    t.found_tap('bin/pic/gbox3.png', 475, 360)
                    t.found_tap('bin/pic/gbox4.png', 475, 360)
                    t.found_tap('bin/pic/gbox6.png', 803, 35)
                except Exception as e:
                    print(f"[BOT {bot_num}] Error: {str(e)}")
                    time.sleep(1)
                    return
            if count_loop >= 100:
                continue

            dv.shell("input tap 804 84")

            gacha_fixed = {1: (750,180), 2: (747,309), 3: (740,382)}
            if gachaselect in gacha_fixed:
                t.tap(*gacha_fixed[gachaselect])
            elif 4 <= gachaselect <= 7:
                count_loop = 0
                while count_loop < 60:
                    count_loop += 1
                    t.snap()
                    if t.click(f'bin/pic/gachaselect/gacha{gachaselect}.png'):
                        break
                    time.sleep(1)
                    t.swipe(796,166,796,115,1000)
                    time.sleep(1.5)

            # Stage 5: สุ่ม gear
            hero_names, success_images = self.gear_scan_loop(t, dv, bot_num, config, count_random=count_random)
            self._save_result_and_notify(next_file, hero_names, success_images, bot_num, devicsX, config)

    def Login_GearRandom_Count(self, devicsX, bot_num):
        
        # สร้างโฟลเดอร์ process สำหรับบอทนี้
        process_dir = os.path.join("bin", "process", f"bot{bot_num}")
        os.makedirs(process_dir, exist_ok=True)
        
        adb = AdbClient()
        dv = adb.device(devicsX)
        if not dv:
            return
        
        # สร้าง Thread สำหรับตรวจสอบ Retry/Play
        retry_play_thread = threading.Thread(target=checkretry.check_retry_play, args=(dv,))
        retry_play_thread.daemon = True
        retry_play_thread.start()
        #loop bot reid

        adb().autostart2(devicsX, bot_num)
        t = tooladb(dv)

        # Stage 1: # ย้ายไฟล์จาก backup 
        stop_program =0
        while globals().get(f'sw_emu{bot_num}', False):
            restart=False
            # โหลดค่าตั้งจาก config
            config = configparser.ConfigParser()
            config.read('bin/config.ini', encoding='utf-8')
            config.read('bin/LinkURL.ini', encoding='utf-8')
            gachaselect = config.getint('SETTINGS', 'gachaselect')
            herowant = config.getint('SETTINGS', 'gearwant')
            open_logscan = config.getboolean('SETTINGS', 'log_scan', fallback=True)
            success_log = config.getboolean('SETTINGS', 'log_succes', fallback=True)
            count_random = config.getint('SETTINGS', 'count_random')

            # 🔍 เคลียร์ไฟล์ค้างก่อนเริ่มทำงานใหม่
            process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
            login_fail_dir = os.path.join(OUTPUT_DIR, "login_fail")
            os.makedirs(login_fail_dir, exist_ok=True)

            dv.shell("am force-stop com.linecorp.LGRGS")
            time.sleep(1)
            dv.shell("am force-stop com.android.gallery3d")

            next_file, stop_program, do_continue, do_return = self._setup_next_file(
                dv, devicsX, bot_num, stop_program, process_dir
            )
            if do_return:
                return "READY_DONE"
            if do_continue:
                continue

            login_lrg = self.login_loop(t, dv, bot_num, max_loop=100)
            if login_lrg == 'restart' or login_lrg is False:
                self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))
                if login_lrg == 'restart':
                    _notify(f"❌ BOT {bot_num}: Login ล้มเหลว → {os.path.basename(next_file)}")
                self.autostart2(devicsX, bot_num)  # ใช้ self เดิม
                continue

            box_main = self.take_item_gbox(t, dv, bot_num, max_loop=100)
            if not box_main:
                # ❌ timeout → เริ่ม loop ใหม่ (ไปดึงไฟล์ถัดไป)
                self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))
                self.autostart2(devicsX, bot_num)
                continue

            # Stage 4: ไปหน้ากาชา
            count_loop = 0
            while count_loop < 100 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    t.click("bin/pic/okgem.png")
                    t.found_tap('bin/pic/mainstate.png',664,142)
                    t.found_tap('bin/pic/gbox3.png',475,360)
                    t.found_tap('bin/pic/gbox4.png',475,360)
                    t.found_tap('bin/pic/gbox6.png',803,35)
                    if t.found('bin/pic/gacha2.png'):break

                    time.sleep(0.8)        
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    time.sleep(1)
                    continue

            t.snap()
            t.click('bin/pic/okgem.png')
            dv.shell("input tap 804 84")

            gacha_fixed = {1: (750,180), 2: (747,309), 3: (740,382)}
            if gachaselect in gacha_fixed:
                t.tap(*gacha_fixed[gachaselect])
            elif 4 <= gachaselect <= 7:
                count_loop = 0
                while count_loop < 60:
                    count_loop += 1
                    t.snap()
                    if t.click(f'bin/pic/gachaselect/gacha{gachaselect}.png'):
                        break
                    time.sleep(1)
                    t.swipe(796,166,796,115,1000)
                    time.sleep(1.5)

            # Stage 5: สุ่มgear count
            hero_names, success_images = self.gear_scan_loop(t, dv, bot_num, config, count_random=count_random)
            self._save_result_and_notify(next_file, hero_names, success_images, bot_num, devicsX, config)

    def Login_GearRandom_Count_200R(self, devicsX, bot_num):
        
        # สร้างโฟลเดอร์ process สำหรับบอทนี้
        process_dir = os.path.join("bin", "process", f"bot{bot_num}")
        os.makedirs(process_dir, exist_ok=True)
        
        adb = AdbClient()
        dv = adb.device(devicsX)
        if not dv:
            return
        
        # สร้าง Thread สำหรับตรวจสอบ Retry/Play
        retry_play_thread = threading.Thread(target=checkretry.check_retry_play, args=(dv,))
        retry_play_thread.daemon = True
        retry_play_thread.start()
        #loop bot reid

        adb().autostart2(devicsX, bot_num)
        t = tooladb(dv)

        # Stage 1: # ย้ายไฟล์จาก backup 
        stop_program =0
        while globals().get(f'sw_emu{bot_num}', False):
            restart=False
            # โหลดค่าตั้งจาก config
            config = configparser.ConfigParser()
            config.read('bin/config.ini', encoding='utf-8')
            config.read('bin/LinkURL.ini', encoding='utf-8')
            gachaselect = config.getint('SETTINGS', 'gachaselect')
            herowant = config.getint('SETTINGS', 'gearwant')
            open_logscan = config.getboolean('SETTINGS', 'log_scan', fallback=True)
            success_log = config.getboolean('SETTINGS', 'log_succes', fallback=True)
            count_random = config.getint('SETTINGS', 'count_random')

            # 🔍 เคลียร์ไฟล์ค้างก่อนเริ่มทำงานใหม่
            process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
            login_fail_dir = os.path.join(OUTPUT_DIR, "login_fail")
            os.makedirs(login_fail_dir, exist_ok=True)

            dv.shell("am force-stop com.linecorp.LGRGS")
            time.sleep(1)
            dv.shell("am force-stop com.android.gallery3d")

            next_file, stop_program, do_continue, do_return = self._setup_next_file(
                dv, devicsX, bot_num, stop_program, process_dir
            )
            if do_return:
                return "READY_DONE"
            if do_continue:
                continue

            login_lrg = self.login_loop(t, dv, bot_num, max_loop=100)
            if login_lrg == 'restart' or login_lrg is False:
                self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))
                if login_lrg == 'restart':
                    _notify(f"❌ BOT {bot_num}: Login ล้มเหลว → {os.path.basename(next_file)}")
                self.autostart2(devicsX, bot_num)  # ใช้ self เดิม
                continue

            box_main = self.take_item_gbox(t, dv, bot_num, max_loop=100)
            if not box_main:
                # ❌ timeout → เริ่ม loop ใหม่ (ไปดึงไฟล์ถัดไป)
                self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))
                self.autostart2(devicsX, bot_num)
                continue

            # Stage 4: ไปหน้ากาชา
            count_loop = 0
            while count_loop < 100 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    t.click("bin/pic/okgem.png")
                    t.found_tap('bin/pic/mainstate.png',664,142)
                    t.found_tap('bin/pic/gbox3.png',475,360)
                    t.found_tap('bin/pic/gbox4.png',475,360)
                    t.found_tap('bin/pic/gbox6.png',803,35)
                    if t.found('bin/pic/gacha2.png'):break

                    time.sleep(0.8)        
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    time.sleep(1)
                    continue

            t.snap()
            t.click('bin/pic/okgem.png')
            dv.shell("input tap 804 84")

            gacha_fixed = {1: (750,180), 2: (747,309), 3: (740,382)}
            if gachaselect in gacha_fixed:
                t.tap(*gacha_fixed[gachaselect])
            elif 4 <= gachaselect <= 7:
                count_loop = 0
                while count_loop < 60:
                    count_loop += 1
                    t.snap()
                    if t.click(f'bin/pic/gachaselect/gacha{gachaselect}.png'):
                        break
                    time.sleep(1)
                    t.swipe(796,166,796,115,1000)
                    time.sleep(1.5)

            # Stage 5: สุ่มgear count
            hero_names, success_images = self.gear_scan_loop(t, dv, bot_num, config, count_random=count_random, onemore_pic='bin/pic/onemore2.png')
            self._save_result_and_notify(next_file, hero_names, success_images, bot_num, devicsX, config)

### อันนี้ไฟล์ ไว้รันบอท
def run_bot_process(device_id: str, bot_num: int, mode: str):
    """
    ใช้ mode เป็นชื่อเมธอดใน class adb
    """
    # ==========================================
    # ระบบอ่านค่าจำนวนกลุ่มจาก bin/config.ini
    # ==========================================
    batch_size = 3  # ค่าเริ่มต้น ถ้าหาไฟล์ไม่เจอ หรือเกิดข้อผิดพลาด
    
    try:
        # กำหนดที่อยู่ไฟล์ config.ini
        config_path = os.path.join('bin', 'config.ini')
        
        if os.path.exists(config_path):
            with open(config_path, 'r', encoding='utf-8') as f:
                for line in f:
                    # ค้นหาบรรทัดที่ขึ้นต้นด้วย grouprun (ไม่สนตัวพิมพ์เล็ก/ใหญ่)
                    if line.strip().lower().startswith('grouprun'):
                        # แยกข้อความด้วยเครื่องหมาย = แล้วดึงตัวเลขด้านหลังมาใช้
                        val = line.split('=')[1].strip()
                        batch_size = int(val)
                        break
    except Exception as e:
        print(f"[BOT {bot_num}] ⚠️ อ่านค่า grouprun ไม่สำเร็จ กำลังใช้ค่าเริ่มต้น {batch_size} จอ ({e})")

    # ป้องกันกรณีใน config เผลอตั้งเป็น 0 หรือค่าติดลบ
    if batch_size < 1:
        batch_size = 1

    # ==========================================
    # ระบบรอคิวแบบ "แบ่งกลุ่ม" (Batching)
    # ==========================================
    # คำนวณว่าจอนี้อยู่กลุ่มที่เท่าไหร่ (เริ่มนับกลุ่มที่ 0)
    group = (bot_num - 1) // batch_size
    
    if group > 0:
        base_delay = 5.0 # เวลาหน่วงระหว่างกลุ่ม (เช่น 5 วินาที)
        
        # คำนวณเวลารอของกลุ่มนั้นๆ + สุ่มเวลานิดหน่อยไม่ให้ชนกันเป๊ะๆ
        total_delay = (group * base_delay) + random.uniform(0.5, 1.5)
        
        print(f"[BOT {bot_num}] Group {group+1} - Waiting {total_delay:.1f} Sec...")
        time.sleep(total_delay)
    # ==========================================

    # ล้าง flag ค้างจากรอบก่อน ป้องกัน watcher หยุดบอททันทีตอนเริ่ม
    _clear_reboot_flag(device_id)

    try:
        global IN_BOT_PROCESS
        IN_BOT_PROCESS = True
        globals()[f'sw_emu{bot_num}'] = True

        # ── Reboot Watcher — ตรวจ flag ทุก 3s แล้วหยุด loop ตอนจบรอบ ──────
        def _reboot_watcher():
            while globals().get(f'sw_emu{bot_num}', False):
                if _is_reboot_pending(device_id):
                    print(f"{Fore.YELLOW}[REBOOT] พบ flag {device_id} → หยุดบอท {bot_num} หลังรอบนี้เสร็จ{Style.RESET_ALL}")
                    globals()[f'sw_emu{bot_num}'] = False
                    break
                time.sleep(3)

        threading.Thread(target=_reboot_watcher, daemon=True,
                         name=f"RebootWatcher-{bot_num}").start()
        # ─────────────────────────────────────────────────────────────────────

        bot = adb()
        func = getattr(bot, mode, None)
        if func is None or not callable(func):
            raise RuntimeError(f"Unknown bot mode: {mode}")

        result = func(device_id, bot_num)  # ← while loop อยู่ในนี้
        if result == "READY_DONE":
            sys.exit(0)  # จบปกติ → Monitor จะไม่ restart
        else:
            sys.exit(1)  # จบโดยไม่ success → Monitor จะ restart

    except Exception as e:
        try:
            from colorama import Fore, Style
            print(f"{Fore.RED}[BOT {bot_num}] Process crashed ({mode}): {e}{Style.RESET_ALL}")
        except Exception:
            print(f"[BOT {bot_num}] Process crashed ({mode}): {e}")
        sys.exit(1)  # crash → Monitor จะ restart

    # ── หลัง while loop จบ — ถ้ามี pending reboot ให้ reboot จริงเลย ────────
    if _is_reboot_pending(device_id):
        print(f"{Fore.CYAN}[REBOOT] บอท {bot_num} หยุดแล้ว → เริ่ม reboot {device_id}{Style.RESET_ALL}")
        _execute_pending_reboot(device_id)

# ====== Manager System ======
class BotManager:
    def __init__(self):
        self.active_devices = {}
        self.bot_status = {}
        self.bot_procs = {}
        self.bot_modes = {} 
        self.logs = []
        self.load_history_log()

    def log(self, msg):
        ts = datetime.now().strftime("%H:%M:%S")
        log_entry = f"[{ts}] {msg}"
        self.logs.insert(0, log_entry)
        if len(self.logs) > 200: self.logs.pop()
        
        try:
            with open(HISTORY_LOG_PATH, 'a', encoding='utf-8') as f:
                f.write(f"{datetime.now().strftime('%Y-%m-%d')} {log_entry}\n")
        except: pass

    def load_history_log(self):
        if os.path.exists(HISTORY_LOG_PATH):
            try:
                with open(HISTORY_LOG_PATH, 'r', encoding='utf-8') as f:
                    lines = f.readlines()
                    self.logs = [line.strip() for line in lines[-50:]][::-1]
            except: pass

    def start_bot(self, idx, mode):
        if idx not in self.active_devices: return False, "Device not found"
        if self.bot_status.get(idx) == 1: 
             if idx in self.bot_procs and not self.bot_procs[idx].is_alive():
                 self.bot_status[idx] = 0
                 self.bot_modes.pop(idx, None) 
             else:
                 return False, "Already running"
        
        serial = self.active_devices[idx]
        proc = mp.Process(target=run_bot_process, args=(serial, idx, mode), name=f"BOT_{idx}")
        proc.daemon = True
        proc.start()
        
        self.bot_procs[idx] = proc
        self.bot_status[idx] = 1
        self.bot_modes[idx] = mode 
        self.log(f"Started Bot #{idx} ({serial}) Mode: {mode}")
        return True, "Started"

    def stop_bot(self, idx):
        if idx in self.bot_procs:
            proc = self.bot_procs[idx]
            if proc and proc.is_alive(): proc.terminate()
            self.bot_procs[idx] = None

        if self.bot_status.get(idx) == 1:
            self.bot_status[idx] = 0
            self.bot_modes.pop(idx, None)
            self.log(f"Stopped Bot #{idx}")
        return True, "Stopped"

    def start_process_monitor(self):
        """
        Monitor thread — ตรวจทุก 10s
        ถ้าบอทที่ status=1 แต่ process ตายแล้ว → รอ 5s แล้ว restart อัตโนมัติ
        (ใช้หลัง reboot เสร็จ เพื่อให้บอทกลับมาทำงานต่อ)
        """
        def _monitor():
            while True:
                time.sleep(10)
                for idx, proc in list(self.bot_procs.items()):
                    if self.bot_status.get(idx) != 1:
                        continue
                    if proc and proc.is_alive():
                        continue
                    # process ตายแล้ว แต่ status ยังเป็น running
                    mode = self.bot_modes.get(idx)
                    serial = self.active_devices.get(idx, "?")
                    if not mode:
                        self.bot_status[idx] = 0
                        continue
                    # exitcode == 0 = จบปกติ (READY_DONE) → ไม่ restart
                    if proc and proc.exitcode == 0:
                        self.bot_status[idx] = 0
                        self.bot_modes.pop(idx, None)
                        print(f"{Fore.GREEN}[MONITOR] BOT {idx} ({serial}) จบปกติ → ไม่ restart{Style.RESET_ALL}")
                        continue
                    print(f"{Fore.YELLOW}[MONITOR] BOT {idx} ({serial}) หยุดทำงาน → restart ใน 5s...{Style.RESET_ALL}")
                    self.log(f"[MONITOR] Bot #{idx} died → restarting")
                    time.sleep(5)
                    # restart เฉพาะถ้า device ยังอยู่ และ status ยังเป็น 1
                    if self.bot_status.get(idx) == 1 and idx in self.active_devices:
                        self.bot_status[idx] = 0  # reset ก่อน start
                        ok, msg = self.start_bot(idx, mode)
                        if ok:
                            print(f"{Fore.GREEN}[MONITOR] BOT {idx} restart สำเร็จ{Style.RESET_ALL}")
                        else:
                            print(f"{Fore.RED}[MONITOR] BOT {idx} restart ล้มเหลว: {msg}{Style.RESET_ALL}")

        t = threading.Thread(target=_monitor, daemon=True, name="BotProcessMonitor")
        t.start()
        print(f"{Fore.GREEN}[MONITOR] Process Monitor เริ่มแล้ว{Style.RESET_ALL}")

    def scan_devices(self):
        found = {}
        try:
            # เพิ่ม timeout และตรวจสอบ URL ให้แน่ใจว่าเรียกไปที่ /devices ของ server 8000
            response = requests.get(INTERNAL_SERVER_URL, timeout=3.0) 
            if response.status_code == 200:
                devices_list = response.json().get('devices', [])
                for d in devices_list:
                    # ✅ บังคับให้ index เป็น int เสมอ เพื่อป้องกันการ sorting error
                    try:
                        idx = int(d.get('index'))
                        addr = d.get('address')
                        if addr:
                            found[idx] = addr
                    except (TypeError, ValueError):
                        continue # ข้ามตัวที่แปลงเลขไม่ได้
        except Exception as e:
            # print(f"Scan failed: {e}") # เปิดไว้ดู debug ได้ถ้ายังไม่มา
            return
        
        # อัปเดตรายการจอที่เจอจริง
        self.active_devices = found
                
        # ตรวจเช็คสถานะ Process บอทที่รันอยู่
        for idx in list(self.bot_procs.keys()):
            if self.bot_procs[idx] and not self.bot_procs[idx].is_alive():
                if self.bot_status.get(idx) == 1:
                    self.bot_status[idx] = 0
                    self.bot_modes.pop(idx, None)

    def get_status_json(self):
        self.scan_devices()
        data = []
        # ✅ ใช้ list(self.active_devices.keys()) มาเรียง เพื่อความปลอดภัย
        sorted_indices = sorted(self.active_devices.keys())
        
        for idx in sorted_indices:
            status = self.bot_status.get(idx, 0)
            # ตรวจสอบซ้ำเผื่อ process ตายกระทันหัน
            if status == 1 and idx in self.bot_procs:
                if self.bot_procs[idx] is None or not self.bot_procs[idx].is_alive():
                    status = 0
                    self.bot_status[idx] = 0
                    self.bot_modes.pop(idx, None)
            
            data.append({
                "index": idx,
                "serial": self.active_devices[idx],
                "status": status,
                "mode": self.bot_modes.get(idx, "") 
            })
        return data
manager = BotManager()
manager.start_process_monitor()

# ====== FastAPI App ======
app = FastAPI(title="Jeab Dookdui Bot Web")


class BotActionModel(BaseModel):
    indices: list[int]
    mode: str = "login_fast"

class ConfigModel(BaseModel):
    content: str

class LinkURLModel(BaseModel):
    content: str

# --- Screen Stream Generator ---
def generate_screen_frames():
    """Generator สำหรับส่งภาพหน้าจอ PC แบบ Realtime"""
    while True:
        try:
            # Capture Screen
            screen = ImageGrab.grab()
            # Convert to numpy array
            img_np = np.array(screen)
            # Convert RGB to BGR (Opencv standard)
            frame = cv2.cvtColor(img_np, cv2.COLOR_RGB2BGR)
            
            # Encode as JPEG
            # ลดคุณภาพเหลือ 60 เพื่อความลื่นไหล
            ret, buffer = cv2.imencode('.jpg', frame, [int(cv2.IMWRITE_JPEG_QUALITY), 60])
            frame_bytes = buffer.tobytes()
            
            yield (b'--frame\r\n'
                   b'Content-Type: image/jpeg\r\n\r\n' + frame_bytes + b'\r\n')
            
            # Limit FPS ~20
            time.sleep(0.05)
        except Exception as e:
            print(f"Screen stream error: {e}")
            time.sleep(1)

@app.get("/video_feed")
async def video_feed():
    """Endpoint สำหรับ Stream หน้าจอ"""
    return StreamingResponse(generate_screen_frames(), media_type='multipart/x-mixed-replace; boundary=frame')

@app.get("/api/status")
async def api_status():
    return {
        "devices": manager.get_status_json(),
        "logs": manager.logs,
    }


@app.post("/api/bot/start")
async def api_start_bot(data: BotActionModel):
    count = 0
    for idx in data.indices:
        ok, _ = manager.start_bot(idx, data.mode)
        if ok: count += 1
    return {"success": True, "message": f"Started {count} bots"}

@app.post("/api/bot/stop")
async def api_stop_bot(data: BotActionModel):
    for idx in data.indices: manager.stop_bot(idx)
    return {"success": True, "message": "Stopped selected bots"}

# --- Config Endpoints ---
@app.get("/api/config")
async def get_config():
    try:
        with open(CONFIG_PATH, 'r', encoding='utf-8') as f:
            return {"content": f.read()}
    except: return {"content": ""}

@app.post("/api/config")
async def save_config(data: ConfigModel):
    try:
        with open(CONFIG_PATH, 'w', encoding='utf-8') as f:
            f.write(data.content)
        manager.log("Configuration updated via Web.")
        return {"success": True}
    except Exception as e:
        return {"success": False, "message": str(e)}

# --- LinkURL Endpoints ---
@app.get("/api/linkurl")
async def get_linkurl():
    try:
        with open(LINKURL_PATH, 'r', encoding='utf-8') as f:
            return {"content": f.read()}
    except: return {"content": ""}

@app.post("/api/linkurl")
async def save_linkurl(data: LinkURLModel):
    try:
        with open(LINKURL_PATH, 'w', encoding='utf-8') as f:
            f.write(data.content)
        manager.log("LinkURL updated via Web.")
        return {"success": True}
    except Exception as e:
        return {"success": False, "message": str(e)}

@app.get("/api/history")
async def get_history_log():
    try:
        with open(HISTORY_LOG_PATH, 'r', encoding='utf-8') as f:
            return {"content": f.read()}
    except: return {"content": "No history found."}


# --- HTML Frontend (GRID & DARK GREEN THEME) ---
HTML_TEMPLATE = """
<!DOCTYPE html>
<html lang="en" class="dark">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no, viewport-fit=cover">
    <title>JEAB DOOKDUI | SYSTEM CONTROL</title>
    <!-- Vue 3 -->
    <script src="https://unpkg.com/vue@3/dist/vue.global.js"></script>
    <!-- Tailwind CSS -->
    <script src="https://cdn.tailwindcss.com"></script>
    <script>
        tailwind.config = {
            darkMode: 'class',
            theme: {
                extend: {
                    colors: {
                        dark: { 
                            950: '#020402', 
                            900: '#050a05', 
                            800: '#0a140a', 
                            700: '#112211' 
                        },
                        primary: { 
                            400: '#4ade80', 
                            500: '#22c55e', 
                            600: '#16a34a', 
                            700: '#15803d'
                        },
                        accent: {
                            green: '#00ff41',
                            darkgreen: '#008F11'
                        }
                    },
                    fontFamily: {
                        sans: ['Kanit', 'sans-serif'],
                        mono: ['JetBrains Mono', 'Fira Code', 'monospace'],
                    },
                    boxShadow: {
                        'neon': '0 0 5px theme("colors.primary.500"), 0 0 15px theme("colors.primary.500")',
                        'grid': 'inset 0 0 20px rgba(0, 0, 0, 0.8)'
                    }
                }
            }
        }
    </script>
    <!-- Fonts -->
    <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;600&family=Kanit:wght@300;400;600&family=JetBrains+Mono:wght@400;700&display=swap" rel="stylesheet">
    <link href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css" rel="stylesheet">
    
    <style>
        body { 
            background-color: #020202; 
            color: #dcfce7; /* green-100 */
            font-family: 'Kanit', sans-serif; 
            /* Remove overflow:hidden on body to prevent issues on mobile */
            /* overflow: hidden; */ 
            -webkit-tap-highlight-color: transparent;
            
            /* CSS GRID BACKGROUND */
            background-image: 
                linear-gradient(rgba(0, 255, 65, 0.07) 1px, transparent 1px),
                linear-gradient(90deg, rgba(0, 255, 65, 0.07) 1px, transparent 1px);
            background-size: 40px 40px;
        }
        
        /* Vignette overlay for depth */
        .vignette {
            position: fixed;
            top: 0; left: 0; right: 0; bottom: 0;
            background: radial-gradient(circle, transparent 40%, #000000 120%);
            pointer-events: none;
            z-index: 0;
        }

        /* Hacker Glassmorphism */
        .glass-panel {
            background: rgba(5, 20, 5, 0.85);
            backdrop-filter: blur(8px);
            -webkit-backdrop-filter: blur(8px);
            border: 1px solid rgba(0, 255, 65, 0.2);
            box-shadow: 0 4px 6px -1px rgba(0, 0, 0, 0.5), 0 0 15px rgba(0, 255, 65, 0.05);
        }
        
        .glass-card {
            background: rgba(10, 25, 10, 0.6);
            backdrop-filter: blur(5px);
            border: 1px solid rgba(0, 255, 65, 0.15);
            transition: all 0.2s ease;
        }
        
        .nav-item {
            position: relative;
            transition: all 0.2s ease;
        }
        .nav-item.active {
            background: rgba(0, 255, 65, 0.1);
            color: #00ff41;
            border: 1px solid rgba(0, 255, 65, 0.3);
            box-shadow: 0 0 10px rgba(0, 255, 65, 0.1);
        }

        /* Utilities */
        .custom-scrollbar::-webkit-scrollbar { width: 4px; height: 4px; }
        .custom-scrollbar::-webkit-scrollbar-track { background: #020402; }
        .custom-scrollbar::-webkit-scrollbar-thumb { background: #15803d; }
        .custom-scrollbar::-webkit-scrollbar-thumb:hover { background: #22c55e; }
        
        /* Hide scrollbar on mobile but keep functionality */
        .no-scrollbar::-webkit-scrollbar { display: none; }
        .no-scrollbar { -ms-overflow-style: none; scrollbar-width: none; }

        .code-editor { font-family: 'JetBrains Mono', monospace; line-height: 1.6; color: #4ade80; }
        
        /* Grid Pulse Animation on Hover */
        .grid-hover:hover {
            background-color: rgba(0, 255, 65, 0.05);
            border-color: rgba(0, 255, 65, 0.5);
            box-shadow: 0 0 15px rgba(0, 255, 65, 0.2);
        }
        
        .text-neon { text-shadow: 0 0 5px rgba(74, 222, 128, 0.5); }

        /* FB Widget Vertical Text */
        .writing-vertical {
            writing-mode: vertical-rl;
            text-orientation: mixed;
            transform: rotate(180deg);
        }
    </style>
</head>
<body>
    <!-- Use h-[100dvh] to fix mobile browser bar issue -->
    <div id="app" class="h-[100dvh] flex flex-col relative overflow-hidden">
        
        <!-- Vignette & Effects -->
        <div class="vignette"></div>

        <!-- APP CONTENT -->
        <div class="relative z-10 flex flex-col h-full md:flex-row">
            
            <!-- --- MAIN INTERFACE --- -->
            <div class="flex-1 flex flex-col md:flex-row h-full overflow-hidden">
                
                <!-- SIDEBAR (Desktop) -->
                <aside class="hidden md:flex w-64 glass-panel border-r border-white/5 flex-col z-20">
                    <div class="h-20 flex items-center px-6 border-b border-primary-500/20 bg-dark-900/50">
                        <img src="https://img2.pic.in.th/IMG_5374.png" class="w-10 h-10 mr-3 object-contain">
                        <div>
                            <h2 class="font-bold text-white text-base font-mono tracking-tight">CONTROL BOT</h2>
                            <span class="text-[9px] text-primary-500 font-mono block">STATUS: CONNECTED</span>
                        </div>
                    </div>

                    <nav class="flex-1 py-6 px-4 space-y-2">
                        <template v-for="(item, key) in navItems" :key="key">
                            <a href="#" @click="currentTab=item.id" 
                               :class="currentTab==item.id ? 'active' : 'text-gray-500 hover:text-primary-400 hover:bg-white/5'" 
                               class="nav-item flex items-center px-4 py-3 border border-transparent transition-all group font-mono text-sm">
                                <div class="w-6 flex justify-center"><i :class="item.icon" class="text-sm"></i></div>
                                <span class="ml-3">{{ item.label }}</span>
                            </a>
                        </template>

                        <!-- NEW: Live Monitor Button in Sidebar -->
                        <div class="my-2 border-t border-gray-800 mx-4"></div>
                        <a href="#" @click.prevent="showScreenModal = true" 
                           class="nav-item flex items-center px-4 py-3 border border-transparent transition-all group font-mono text-sm text-primary-400 hover:bg-primary-900/20">
                            <div class="w-6 flex justify-center"><i class="fas fa-video text-sm animate-pulse"></i></div>
                            <span class="ml-3 font-bold">LIVE MONITOR</span>
                        </a>
                    </nav>

                </aside>

                <!-- MAIN CONTENT AREA -->
                <main class="flex-1 flex flex-col min-w-0 bg-transparent relative z-10 h-full overflow-hidden">
                    
                    <!-- Top Bar (Mobile) -->
                    <header class="md:hidden h-14 glass-panel flex items-center justify-between px-4 z-30 shrink-0 border-b border-primary-500/30">
                        <div class="flex items-center gap-2 font-mono">
                            <img src="https://img2.pic.in.th/IMG_5374.png" class="w-8 h-8 object-contain">
                            <span class="text-primary-500 font-bold">> SYSTEM</span>
                        </div>
                        <div class="flex items-center gap-3">
                            <div class="text-[9px] bg-primary-900/50 text-primary-400 px-2 py-0.5 border border-primary-500/30 font-mono">
                                ACT: {{ devices.filter(d => d.status === 1).length }}
                            </div>
                            <!-- NEW: Live Monitor Icon for Mobile -->
                            <button @click="showScreenModal = true" class="text-primary-400 mr-1"><i class="fas fa-video"></i></button>
                        </div>
                    </header>

                    <!-- VIEW: DASHBOARD -->
                    <div v-if="currentTab === 'dashboard'" class="flex-1 flex flex-col h-full overflow-hidden">
                        
                        <!-- Main Content Wrapper: Scrollable on Mobile, Flex on Desktop -->
                        <div class="flex-1 h-full flex flex-col overflow-y-auto md:overflow-hidden custom-scrollbar md:custom-scrollbar-none">
                            
                            <!-- Controls Section -->
                            <div class="p-4 md:p-6 pb-2 shrink-0 space-y-4">
                                <!-- Categories (Horizontal Scroll) -->
                                <div class="flex overflow-x-auto gap-2 pb-2 no-scrollbar">
                                    <div v-for="(catName, idx) in Object.keys(categories)" :key="idx" 
                                         @click="selectCategory(catName)"
                                         class="whitespace-nowrap px-4 py-2 border cursor-pointer flex items-center gap-2 transition-all shrink-0 text-[10px] font-bold font-mono uppercase tracking-wider"
                                         :class="selectedCategory === catName ? 'bg-primary-900/40 text-primary-400 border-primary-500 shadow-[0_0_10px_rgba(0,255,65,0.2)]' : 'bg-dark-900/60 border-gray-800 text-gray-500 hover:border-primary-500/50'">
                                        <span>{{ catName }}</span>
                                    </div>
                                </div>

                                <!-- Action Bar -->
                                <div class="glass-card p-3 md:p-4 flex flex-col md:flex-row gap-3">
                                    <div class="flex-1 relative">
                                        <div class="absolute inset-y-0 left-0 pl-3 flex items-center pointer-events-none">
                                            <i class="fas fa-terminal text-primary-700 text-xs"></i>
                                        </div>
                                        <select v-model="selectedMode" class="w-full bg-dark-950 border border-primary-900 text-primary-400 text-xs pl-9 pr-8 py-3 focus:border-primary-500 focus:ring-0 outline-none appearance-none font-mono uppercase">
                                            <option v-for="opt in categories[selectedCategory]" :value="opt.value">{{ opt.name }}</option>
                                        </select>
                                        <div class="absolute inset-y-0 right-0 pr-3 flex items-center pointer-events-none">
                                            <i class="fas fa-chevron-down text-primary-700 text-xs"></i>
                                        </div>
                                    </div>
                                    
                                    <div class="flex gap-2 h-11 md:h-auto">
                                        <button @click="toggleSelected(true)" class="flex-1 md:flex-none md:w-32 bg-primary-700 hover:bg-primary-600 border border-primary-500 text-white font-mono font-bold text-xs flex items-center justify-center gap-2 active:scale-95 transition-all shadow-lg hover:shadow-neon">
                                            <i class="fas fa-play"></i> START
                                        </button>
                                        <button @click="toggleSelected(false)" class="flex-1 md:flex-none md:w-32 bg-red-900/80 hover:bg-red-800 border border-red-700 text-red-100 font-mono font-bold text-xs flex items-center justify-center gap-2 active:scale-95 transition-all">
                                            <i class="fas fa-stop"></i> STOP
                                        </button>
                                    </div>
                                </div>
                                
                                <!-- Filter & Select -->
                                <div class="flex justify-between items-center px-1 font-mono">
                                    <div class="flex items-center gap-2">
                                        <span class="text-[10px] text-gray-500 uppercase">TARGETS: {{ devices.length }}</span>
                                        <span v-if="selection.length > 0" class="text-[9px] bg-primary-900/50 text-primary-400 px-2 border border-primary-500/30">SELECTED: {{ selection.length }}</span>
                                    </div>
                                    <div class="flex gap-2">
                                        <button @click="selectAll" class="text-[9px] bg-dark-900 hover:bg-dark-800 text-gray-400 px-3 py-1 border border-gray-800 transition-colors">ALL</button>
                                        <button @click="selection=[]" class="text-[9px] bg-dark-900 hover:bg-dark-800 text-gray-400 px-3 py-1 border border-gray-800 transition-colors">NONE</button>
                                    </div>
                                </div>
                            </div>

                            <!-- Device Grid -->
                            <!-- On mobile: part of flow, padding-bottom to clear nav -->
                            <!-- On Desktop: internal scroll -->
                            <div class="p-4 md:p-6 pt-0 pb-24 md:pb-6 md:flex-1 md:overflow-y-auto custom-scrollbar">
                                <transition-group name="list" tag="div" class="grid grid-cols-2 md:grid-cols-4 lg:grid-cols-5 xl:grid-cols-6 gap-2">
                                    <div v-for="dev in devices" :key="dev.index" @click="toggleSelection(dev.index)"
                                        class="relative p-2 cursor-pointer transition-all duration-200 border group select-none grid-hover"
                                        :class="selection.includes(dev.index) 
                                            ? 'bg-primary-900/20 border-primary-500 shadow-[0_0_10px_rgba(0,255,65,0.15)]' 
                                            : 'bg-dark-900/40 border-gray-800 hover:border-primary-500/40'">
                                        
                                        <!-- Header -->
                                        <div class="flex justify-between items-start mb-2">
                                            <span class="text-[9px] font-mono text-gray-500">ID:{{ dev.index }}</span>
                                            <div v-if="selection.includes(dev.index)" class="w-3 h-3 bg-primary-500 flex items-center justify-center">
                                                <i class="fas fa-check text-[8px] text-black"></i>
                                            </div>
                                        </div>

                                        <div class="py-2 flex flex-col items-center justify-center text-center">
                                            <i class="fas fa-mobile-alt text-2xl mb-2 transition-colors" :class="dev.status === 1 ? 'text-primary-400 drop-shadow-[0_0_5px_rgba(74,222,128,0.8)]' : 'text-gray-700'"></i>
                                            
                                            <div class="w-full">
                                                <div class="text-[10px] font-mono font-bold tracking-wider mb-1" :class="dev.status === 1 ? 'text-primary-400' : 'text-gray-600'">
                                                    {{ dev.status === 1 ? 'RUNNING' : 'OFFLINE' }}
                                                </div>
                                                <div v-if="dev.status === 1" class="mx-auto max-w-full px-1 bg-primary-900/30 text-[8px] text-primary-300 border border-primary-500/20 truncate font-mono">
                                                    {{ getModeName(dev.mode) }}
                                                </div>
                                                <div v-else class="h-4 border border-dashed border-gray-800 mx-auto w-2/3 opacity-30"></div>
                                            </div>
                                        </div>

                                        <!-- Footer Serial -->
                                        <div class="mt-2 pt-1 border-t border-gray-800 text-[8px] text-gray-600 font-mono text-center truncate">
                                            {{ dev.serial }}
                                        </div>
                                    </div>
                                </transition-group>
                                
                                <!-- Empty State -->
                                <div v-if="devices.length === 0" class="flex flex-col items-center justify-center h-64 border border-dashed border-gray-800 bg-dark-900/30 mx-2">
                                    <div class="text-primary-900 mb-2 animate-pulse">
                                        <i class="fas fa-search text-4xl"></i>
                                    </div>
                                    <h3 class="text-gray-500 font-mono text-xs">SEARCHING_NET...</h3>
                                </div>
                            </div>
                        </div>
                    </div>

                    <!-- VIEW: CONFIG & LINK & HISTORY -->
                    <div v-else class="flex-1 flex flex-col p-4 md:p-6 h-full overflow-hidden">
                        <div class="flex justify-between items-center mb-4 shrink-0 border-b border-primary-500/30 pb-2">
                            <h1 class="text-lg font-bold text-primary-400 font-mono flex items-center gap-3">
                                <i :class="getCurrentPageIcon()"></i> {{ getCurrentPageTitle() }}
                            </h1>
                            <button v-if="currentTab !== 'history'" @click="saveCurrentTab" class="bg-primary-900 border border-primary-500 text-primary-400 px-4 py-1.5 text-xs font-mono font-bold hover:bg-primary-800 active:scale-95 transition-all">
                                [ SAVE DATA ]
                            </button>
                            <button v-else @click="loadHistory" class="bg-dark-800 border border-gray-600 text-gray-300 px-4 py-1.5 text-xs font-mono font-bold hover:bg-gray-700 active:scale-95 transition-all">
                                [ REFRESH ]
                            </button>
                        </div>
                        
                        <div class="flex-1 border border-primary-500/20 bg-dark-950/80 relative shadow-lg flex flex-col overflow-hidden">
                            <!-- Editors -->
                            <textarea v-if="currentTab === 'config'" v-model="configContent" class="absolute inset-0 w-full h-full bg-transparent p-4 code-editor resize-none focus:outline-none" spellcheck="false"></textarea>
                            <textarea v-if="currentTab === 'linkurl'" v-model="linkUrlContent" class="absolute inset-0 w-full h-full bg-transparent p-4 code-editor resize-none focus:outline-none" spellcheck="false"></textarea>
                            
                            <!-- Logs Viewer -->
                            <div v-if="currentTab === 'history'" class="relative flex-1 overflow-hidden flex flex-col">
                                <div class="flex-1 overflow-auto custom-scrollbar p-4">
                                    <div v-if="historyContent" class="mb-10">
                                        <div v-for="(line, i) in historyContent.split('\\n')" :key="i" class="font-mono text-xs mb-1 border-b border-gray-900/50 pb-1 hover:bg-primary-900/10 px-1">
                                            <span class="text-primary-600 mr-2">{{ line.split(']')[0] + ']' }}</span>
                                            <span class="text-gray-400">{{ line.split(']').slice(1).join(']') }}</span>
                                        </div>
                                    </div>
                                    <div v-else class="flex items-center justify-center h-full text-gray-700 font-mono text-xs">// LOG_EMPTY</div>
                                </div>
                            </div>
                        </div>
                        <!-- Space for Mobile Nav -->
                        <div class="h-16 md:hidden shrink-0"></div>
                    </div>

                    <!-- Bottom Nav (Mobile Only) -->
                    <div class="md:hidden glass-panel border-t border-primary-500/30 pb-safe pt-2 px-2 flex justify-around shrink-0 z-50 bg-black fixed bottom-0 left-0 right-0">
                        <template v-for="(item, key) in navItems" :key="key">
                            <button @click="currentTab=item.id" class="flex flex-col items-center justify-center p-2 w-16 transition-all"
                                :class="currentTab==item.id ? 'text-primary-400' : 'text-gray-600'">
                                <div class="mb-1 p-1 rounded transition-all" :class="currentTab==item.id ? 'bg-primary-900/40 border border-primary-500/30' : ''">
                                    <i :class="item.icon" class="text-lg"></i>
                                </div>
                                <span class="text-[8px] font-mono font-bold">{{ item.label }}</span>
                            </button>
                        </template>
                    </div>

                </main>
            </div>
        </div>
        
        <!-- ============================================== -->
        <!-- SCREEN PC MODAL -->
        <!-- ============================================== -->
        <transition name="fade">
            <div v-if="showScreenModal" class="fixed inset-0 z-[100] flex items-center justify-center bg-black/90 p-4">
                <div class="glass-panel w-full max-w-4xl h-[80vh] flex flex-col relative border-2 border-primary-500 shadow-[0_0_30px_rgba(0,255,65,0.2)]">
                    <!-- Header -->
                    <div class="flex justify-between items-center p-4 border-b border-primary-500/30 bg-dark-900/80">
                        <h2 class="text-primary-400 font-mono font-bold text-lg"><i class="fas fa-desktop mr-2"></i>DESKTOP_LIVE_FEED</h2>
                        <button @click="showScreenModal = false" class="text-red-500 hover:text-red-400 font-bold px-3 py-1 border border-red-900 hover:bg-red-900/20 text-xs font-mono">
                            [ CLOSE ]
                        </button>
                    </div>
                    
                    <!-- Video Feed -->
                    <div class="flex-1 bg-black relative flex items-center justify-center overflow-hidden">
                        <img src="/video_feed" class="max-w-full max-h-full object-contain" alt="Live Desktop">
                        
                        <!-- Overlay Text -->
                        <div class="absolute top-2 left-2 text-[10px] font-mono text-primary-500 bg-black/50 px-2 rounded">
                            ● LIVE
                        </div>
                    </div>
                    
                    <!-- Footer -->
                    <div class="p-2 border-t border-primary-500/30 bg-dark-900 text-center">
                         <p class="text-[10px] text-gray-500 font-mono">STREAMING PROTOCOL: MJPEG / 20FPS</p>
                    </div>
                </div>
            </div>
        </transition>

        <!-- ============================================== -->
        <!-- FACEBOOK FLOATING WIDGET (RIGHT SIDE) -->
        <!-- ============================================== -->
        <a href="https://www.facebook.com/profile.php?id=61566873689009" target="_blank"
           class="fixed right-0 top-1/2 -translate-y-1/2 z-[60] group flex flex-col items-center gap-2 p-2 rounded-l-lg bg-dark-900/80 backdrop-blur border-l border-y border-primary-500/50 shadow-[0_0_15px_rgba(0,255,65,0.2)] hover:shadow-[0_0_20px_rgba(0,255,65,0.4)] transition-all hover:-translate-x-1 cursor-pointer no-underline">
            <!-- Icon -->
            <div class="w-10 h-10 rounded-full bg-[#1877F2] flex items-center justify-center text-white shadow-lg">
                <i class="fab fa-facebook-f text-xl"></i>
            </div>
            <!-- Vertical Text -->
            <span class="writing-vertical text-[10px] font-mono font-bold text-primary-400 tracking-widest uppercase opacity-70 group-hover:opacity-100 transition-opacity">
                Contact
            </span>
        </a>
        <!-- ============================================== -->



    </div>

    <script>
        const { createApp } = Vue
        
        // --- Configuration หน้าเมนู  ---ผ
        const MENU_STRUCTURE = {
            "รีไอดี&เจนไอดี": [
                { name: "รีไอดี&สร้าง", value: "bot_re_gen" },
            ],
            "ล็อคอินสุ่มเกียร์ lv3": [
                { name: "สุ่มเกียร์ทั่วไป", value: "Login_GearRandom_normal" },
                { name: "รับของในพาสแล้วสุ่ม", value: "login_randomGear_takepass" },
                { name: "พาสแล้วสุ่ม & จำนวนที่ตั้ง", value: "login_randomGear_takepass_Count" },
                { name: "สุ่มเกียร์ตามจำนวนที่ตั้ง", value: "Login_GearRandom_Count" },
                { name: "สุ่มตามจำนวนที่ตั้ง & 200บี้", value: "Login_GearRandom_Count_200R" },
            ]
        };

        const NAV_ITEMS = [
            { id: 'dashboard', label: 'DASHBOARD', icon: 'fas fa-th-large' },
            { id: 'config', label: 'CONFIG', icon: 'fas fa-code' },
            { id: 'linkurl', label: 'URL', icon: 'fas fa-link' },
            { id: 'history', label: 'SYSTEM LOG', icon: 'fas fa-terminal' }
        ];

        createApp({
            data() {
                return {
                    devices: [],
                    logs: [],
                    selection: [],
                    categories: MENU_STRUCTURE,
                    selectedCategory: 'AutoLogin',
                    selectedMode: 'login_fast',
                    currentTab: 'dashboard',
                    navItems: NAV_ITEMS,
                    configContent: '',
                    linkUrlContent: '',
                    historyContent: '',
                    timer: null,
                    showScreenModal: false, // State for Screen Modal
                }
            },
            mounted() {
                this.startLoop();
            },
            methods: {
                getCurrentPageTitle() {
                    const item = this.navItems.find(i => i.id === this.currentTab);
                    return item ? item.label : '';
                },
                getCurrentPageIcon() {
                    const item = this.navItems.find(i => i.id === this.currentTab);
                    return item ? item.icon : '';
                },
                getModeName(modeValue) {
                    if (!modeValue) return '';
                    for (const cat in this.categories) {
                        const found = this.categories[cat].find(opt => opt.value === modeValue);
                        if (found) return found.name;
                    }
                    return modeValue;
                },
                selectCategory(cat) {
                    this.selectedCategory = cat;
                    if (this.categories[cat] && this.categories[cat].length > 0) {
                        this.selectedMode = this.categories[cat][0].value;
                    }
                },
                startLoop() {
                    this.fetchStatus();
                    this.timer = setInterval(this.fetchStatus, 2000);
                },
                async fetchStatus() {
                    try {
                        const res = await fetch('/api/status');
                        const data = await res.json();
                        this.devices = data.devices;
                        this.logs = data.logs;
                    } catch (e) { console.error("Connection lost"); }
                },
                async loadConfig() {
                    const res = await fetch('/api/config');
                    const data = await res.json();
                    this.configContent = data.content;
                },
                async loadLinkURL() {
                    const res = await fetch('/api/linkurl');
                    const data = await res.json();
                    this.linkUrlContent = data.content;
                },
                async loadHistory() {
                    const res = await fetch('/api/history');
                    const data = await res.json();
                    this.historyContent = data.content;
                },
                async saveCurrentTab() {
                    let endpoint = '';
                    let body = {};
                    
                    if (this.currentTab === 'config') {
                        endpoint = '/api/config';
                        body = { content: this.configContent };
                    } else if (this.currentTab === 'linkurl') {
                        endpoint = '/api/linkurl';
                        body = { content: this.linkUrlContent };
                    } else return;

                    try {
                        const res = await fetch(endpoint, {
                            method: 'POST',
                            headers: {'Content-Type': 'application/json'},
                            body: JSON.stringify(body)
                        });
                        const data = await res.json();
                        if(data.success) alert("Saved successfully!");
                        else alert("Failed: " + data.message);
                    } catch(e) { alert("Error saving"); }
                },
                toggleSelection(index) {
                    if (this.selection.includes(index)) this.selection = this.selection.filter(i => i !== index);
                    else this.selection.push(index);
                },
                selectAll() { this.selection = this.devices.map(d => d.index); },
                async toggleSelected(start) {
                    if (this.selection.length === 0) return alert('โปรดเลือก 1 จอก่อน');
                    const endpoint = start ? '/api/bot/start' : '/api/bot/stop';
                    await fetch(endpoint, {
                        method: 'POST',
                        headers: {'Content-Type': 'application/json'},
                        body: JSON.stringify({ indices: this.selection, mode: this.selectedMode })
                    });
                    this.fetchStatus();
                }
            },
            watch: {
                currentTab(newVal) {
                    if (newVal === 'config') this.loadConfig();
                    if (newVal === 'linkurl') this.loadLinkURL();
                    if (newVal === 'history') this.loadHistory();
                }
            }
        }).mount('#app')
    </script>
</body>
</html>
"""
@app.get("/", response_class=HTMLResponse)
async def read_root():
    return HTML_TEMPLATE

def suppress_win_error_10054():
    """
    ฟังก์ชันสำหรับแก้ปัญหา ConnectionResetError: [WinError 10054] 
    ที่มักจะ Spam ใน Console เมื่อ Client ตัดการเชื่อมต่อบน Windows
    """
    if sys.platform != 'win32':
        return
    
    def handle_exception(loop, context):
        msg = context.get("exception", context.get("message"))
        
        # ตรวจสอบว่าเป็น Error 10054 หรือไม่
        if "ConnectionResetError" in str(msg) or "WinError 10054" in str(msg):
            # ถ้าใช่ ให้ข้ามไปเลย (ไม่ต้อง print error)
            return
            
        if "Exception in callback _ProactorBasePipeTransport" in str(msg):
             # ซ่อน Error ของ Proactor ที่มักเกิดคู่กัน
            return

        # ถ้าเป็น Error อื่นๆ ให้แสดงผลตามปกติ
        loop.default_exception_handler(context)

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        # กรณีเรียกใช้ก่อน loop start
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

    loop.set_exception_handler(handle_exception)
    #print("[SYSTEM] Applied Windows Asyncio Fix (WinError 10054 suppressed)")

import sys
import os
import subprocess
import time
import asyncio
from typing import Set, List, Dict
import uvicorn
from fastapi import FastAPI
from fastapi.responses import HTMLResponse

# เช็ค Dependencies
HAS_SERVER_DEPS = True
try:
    import uvicorn
    from fastapi import FastAPI
except ImportError:
    HAS_SERVER_DEPS = False
    print("Missing dependencies. Please run: pip install fastapi uvicorn")

def run_internal_adb_server():
    """Server Process (High Performance for 120+ Instances + JSON API)"""
    
    if not HAS_SERVER_DEPS:
        return

    SERVER_HOST = "127.0.0.1"
    # อ่านจาก global (config.ini → server_port)
    _srv_port = globals().get('SERVER_PORT', 8000)

    # ✅ 1. ขยาย Limit รองรับสูงสุด 200 จอ (เผื่อไว้)
    MAX_MUMU_INDEX = 200 

    class ADBManager:
        def __init__(self):
            # Setup Path
            if getattr(sys, 'frozen', False):
                self.SCRIPT_DIR = os.path.dirname(sys.executable)
            else:
                self.SCRIPT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            
            # พยายามหา ADB ในโฟลเดอร์ bin ก่อน ถ้าไม่มีใช้ adb system
            self.ADB_PATH = os.path.join(self.SCRIPT_DIR, "bin", "adb", "adb.exe")
            if not os.path.exists(self.ADB_PATH):
                self.ADB_PATH = "adb"

            self.connected_devices: Set[str] = set()

            # กำหนดช่วง Port ที่ต้องการสแกน
            self.range_low = range(7500, 7751)      # 7500 - 7750
            self.range_high = range(16000, 19001)   # 16000 - 19000
            self.standard_base = 16384

            # Reset ADB Server 1 ครั้งเมื่อเริ่มโปรแกรม
            self.restart_adb_server()

        def restart_adb_server(self):
            try:
                startupinfo = None
                if os.name == 'nt':
                    startupinfo = subprocess.STARTUPINFO()
                    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                
                # print("Restarting ADB Server...")
                subprocess.run([self.ADB_PATH, "kill-server"], 
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             timeout=5, startupinfo=startupinfo)
                
                subprocess.run([self.ADB_PATH, "start-server"], 
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             timeout=10, startupinfo=startupinfo)
            except:
                pass

        def get_index_from_port(self, port: int) -> int:
            """คำนวณเลขจอจาก Port"""
            # สูตรมาตรฐาน MuMu 12 / X / Nebula
            if port >= self.standard_base:
                diff = port - self.standard_base
                if diff % 32 == 0:
                    return diff // 32
            
            # (ลบ Logic ของ 7555 ออก เพราะเราไม่ต้องการมันแล้ว)
            
            # กรณี Port หลุดสูตร
            return 90000 + port 

        def is_target_port(self, port: int) -> bool:
            """เช็คว่าเป็น Port ที่เราสนใจหรือไม่"""
            
            # ❌ บล็อค 7555 ไม่ให้ผ่านเงื่อนไขนี้
            if port == 7555:
                return False
            if port == 5555:
                return False
            # 1. เช็คช่วง High (16000-19000)
            if port in self.range_high:
                return True
            # 2. เช็คช่วง Low (7500-7750)
            if port in self.range_low:
                return True
            # 3. เช็คพอร์ตมาตรฐานอื่นๆ
            if port == 5555:
                return True
            
            return False

        async def _async_adb_command_no_output(self, *args):
            """รันคำสั่ง ADB แบบไม่รอ Output เพื่อความเร็วสูงสุด"""
            try:
                loop = asyncio.get_event_loop()
                startupinfo = None
                if os.name == 'nt':
                    startupinfo = subprocess.STARTUPINFO()
                    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                
                await loop.run_in_executor(
                    None, 
                    lambda: subprocess.run(
                        [self.ADB_PATH, *args],
                        stdout=subprocess.DEVNULL, 
                        stderr=subprocess.DEVNULL,
                        timeout=2, 
                        startupinfo=startupinfo
                    )
                )
            except:
                pass

        def _adb_command_sync_output(self, *args):
            try:
                startupinfo = None
                if os.name == 'nt':
                    startupinfo = subprocess.STARTUPINFO()
                    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                
                result = subprocess.run(
                    [self.ADB_PATH, *args],
                    capture_output=True, text=True, shell=False,
                    timeout=3, startupinfo=startupinfo
                )
                return result
            except:
                return None

        def get_listening_mumu_ports(self) -> List[int]:
            """สแกนหา Port ที่เปิดอยู่จริงๆ ผ่าน Netstat"""
            found_ports = []
            try:
                startupinfo = None
                if os.name == 'nt':
                    startupinfo = subprocess.STARTUPINFO()
                    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                
                output = subprocess.check_output("netstat -an -p tcp", shell=True, text=True, startupinfo=startupinfo)
                
                lines = output.splitlines()
                for line in lines:
                    line = line.strip()
                    if "LISTENING" in line.upper() and "127.0.0.1" in line:
                        parts = line.split()
                        for part in parts:
                            if part.startswith("127.0.0.1:"):
                                try:
                                    port_str = part.split(':')[1]
                                    port = int(port_str)
                                    
                                    # ✅ เช็คผ่าน is_target_port (ซึ่งบล็อค 7555 แล้ว)
                                    if self.is_target_port(port):
                                        found_ports.append(port)
                                        
                                except ValueError:
                                    pass
            except:
                return []
            
            return list(set(found_ports))

        def get_online_devices(self) -> List[str]:
            res = self._adb_command_sync_output("devices")
            if not res: 
                return []
            
            online = []
            for line in res.stdout.splitlines():
                parts = line.split()
                if len(parts) >= 2 and parts[1] == 'device':
                    if "127.0.0.1" in parts[0] or "localhost" in parts[0]:
                        # กรองออกอีกชั้นเพื่อความชัวร์ ถ้า ADB มันจำค่าเก่า
                        if "7555" not in parts[0]:
                            online.append(parts[0])
            return online

        async def update_cycle(self):
            target_ports = self.get_listening_mumu_ports()
            connect_tasks = []
            current_connected = self.connected_devices 
            
            for port in target_ports:
                addr = f"127.0.0.1:{port}"
                if addr not in current_connected:
                    connect_tasks.append(self._async_adb_command_no_output("connect", addr))
            
            if connect_tasks:
                await asyncio.gather(*connect_tasks)

            loop = asyncio.get_event_loop()
            online_devices = await loop.run_in_executor(None, self.get_online_devices)
            self.connected_devices = set(online_devices)
    
    # --- FastAPI App Setup ---
    app = FastAPI(title="MuMu Monitor Universal")
    adb_manager = ADBManager()

    @app.on_event("startup")
    async def startup_event():
        import asyncio
        asyncio.create_task(background_scanner())

    async def background_scanner():
        while True:
            try:
                await adb_manager.update_cycle()
            except Exception as e:
                print(f"Scanner Error: {e}")
            await asyncio.sleep(4)

    @app.get("/devices")
    def get_devices_json():
        """คืนค่ารายการอุปกรณ์ทั้งหมดเป็น JSON"""
        known_devices = []
        unknown_devices = []

        for addr in adb_manager.connected_devices:
            try:
                port = int(addr.split(':')[1])
                
                # ❌ Filter 7555 ทิ้ง
                if port == 7555: 
                    continue

                index = adb_manager.get_index_from_port(port)
                
                item = {
                    "address": addr, 
                    "raw_index": index,
                    "raw_port": port,
                    "status": "online"
                }
                
                if index < 90000:
                    known_devices.append(item)
                else:
                    unknown_devices.append(item)
            except: pass
        
        known_devices.sort(key=lambda x: x['raw_index'])
        unknown_devices.sort(key=lambda x: x['raw_port'])

        current_run_index = -1
        if known_devices:
            current_run_index = known_devices[-1]['raw_index']
            
        final_list = []
        
        for d in known_devices:
            d['index'] = d['raw_index']
            d['type'] = 'standard'
            final_list.append(d)
            
        for d in unknown_devices:
            current_run_index += 1
            d['index'] = current_run_index
            d['type'] = 'auto-assigned'
            final_list.append(d)
        
        return {
            "total": len(final_list),
            "devices": final_list
        }

    @app.get("/", response_class=HTMLResponse)
    def read_root():
        known_devices = []
        unknown_devices = []

        for addr in adb_manager.connected_devices:
            try:
                port = int(addr.split(':')[1])

                # ❌ Filter 7555 ทิ้ง
                if port == 7555:
                    continue

                index = adb_manager.get_index_from_port(port)
                item = {"addr": addr, "raw_index": index, "port": port}
                
                if index < 90000:
                    known_devices.append(item)
                else:
                    unknown_devices.append(item)
            except: pass
        
        known_devices.sort(key=lambda x: x["raw_index"])
        unknown_devices.sort(key=lambda x: x["port"])

        current_run_index = -1
        if known_devices:
            current_run_index = known_devices[-1]["raw_index"]

        final_display_list = []

        for item in known_devices:
            item["display_index"] = item["raw_index"]
            item["is_virtual"] = False
            final_display_list.append(item)

        for item in unknown_devices:
            current_run_index += 1
            item["display_index"] = current_run_index
            item["is_virtual"] = True
            final_display_list.append(item)

        list_html = ""
        for item in final_display_list:
            idx_text = str(item['display_index'])
            
            badge_color = "#eff6ff" 
            text_color = "#3b82f6"
            
            if item['is_virtual']:
                badge_color = "#f3e8ff" 
                text_color = "#7e22ce" 

            list_html += f"""
            <div class="device-card">
                <div class="card-top">
                    <span class="index-badge" style="background-color: {badge_color}; color: {text_color};">#{idx_text}</span>
                    <span class="status-dot"></span>
                </div>
                <div class="card-ip">{item['addr']}</div>
            </div>
            """
        
        if not final_display_list:
            list_html = """
            <div class="empty-state">
                <div class="empty-text">Scanning MuMu (Wide Range)...</div>
            </div>
            """

        html_content = f"""
        <!DOCTYPE html>
        <html lang="en">
        <head>
            <meta charset="UTF-8">
            <meta name="viewport" content="width=device-width, initial-scale=1.0">
            <title>MuMu Monitor Universal</title>
            <meta http-equiv="refresh" content="3">
            <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;600;700&display=swap" rel="stylesheet">
            <style>
                :root {{
                    --bg-color: #f8fafc;
                    --primary: #3b82f6;
                    --success: #22c55e;
                }}
                
                body {{
                    font-family: 'Inter', sans-serif;
                    background-color: var(--bg-color);
                    margin: 0;
                    padding: 20px;
                    color: #334155;
                }}

                .header {{
                    background: white;
                    padding: 15px 20px;
                    border-radius: 12px;
                    box-shadow: 0 1px 3px rgba(0,0,0,0.1);
                    margin-bottom: 20px;
                    display: flex;
                    justify-content: space-between;
                    align-items: center;
                }}

                .header h1 {{ margin: 0; font-size: 20px; color: #0f172a; }}
                .count-badge {{ 
                    background: #eff6ff; color: var(--primary); 
                    padding: 6px 16px; border-radius: 20px; font-weight: 700; font-size: 16px;
                }}

                /* Grid รองรับจอเยอะๆ ได้ดีขึ้น */
                .grid-container {{
                    display: grid;
                    grid-template-columns: repeat(auto-fill, minmax(120px, 1fr)); 
                    gap: 12px;
                }}

                .device-card {{
                    background: white;
                    border-radius: 10px;
                    padding: 12px;
                    border: 1px solid #e2e8f0;
                    display: flex;
                    flex-direction: column;
                    justify-content: center;
                    transition: all 0.2s;
                    box-shadow: 0 1px 2px rgba(0,0,0,0.05);
                }}
                
                .device-card:hover {{
                    border-color: var(--primary);
                    transform: translateY(-2px);
                    box-shadow: 0 4px 6px -1px rgba(0, 0, 0, 0.1);
                }}

                .card-top {{
                    display: flex;
                    justify-content: space-between;
                    align-items: center;
                    margin-bottom: 8px;
                }}

                .index-badge {{
                    font-size: 16px;
                    font-weight: 700;
                    padding: 2px 8px;
                    border-radius: 6px;
                }}

                .status-dot {{
                    width: 10px; height: 10px;
                    background-color: var(--success);
                    border-radius: 50%;
                    box-shadow: 0 0 5px var(--success);
                }}

                .card-ip {{
                    font-family: monospace;
                    font-size: 11px;
                    color: #64748b;
                    text-align: right;
                }}

                .empty-state {{
                    grid-column: 1 / -1;
                    text-align: center;
                    padding: 60px;
                    color: #94a3b8;
                    font-size: 18px;
                }}
            </style>
        </head>
        <body>
            <div class="header">
                <div style="display:flex; flex-direction:column;">
                    <h1>MuMu Monitor (Auto-Chain)</h1>
                    <span style="font-size:12px; color:#64748b;">Scanning Ports: 16000-19000, 7500-7750 (Excluding 7555)</span>
                </div>
                <span class="count-badge">Online: {len(final_display_list)}</span>
            </div>
            
            <div class="grid-container">
                {list_html}
            </div>
        </body>
        </html>
        """
        return html_content

    try:
        print(f"Starting Wide-Range Monitor at http://{SERVER_HOST}:{_srv_port}")
        print("Scanning ranges: 7500-7750 and 16000-19000 ...")
        uvicorn.run(app, host=SERVER_HOST, port=_srv_port, log_level="error")
    except:
        pass

def run_subtool(script_name: str):
    """
    รันสคริปต์ย่อย (.py) ที่ถูก pack มาด้วย PyInstaller --add-data

    - DEV mode (ไม่ frozen): เรียกด้วย sys.executable script.py (จะเปิด console ใหม่ให้)
    - FROZEN (START.exe): ใช้ runpy.run_path() รันไฟล์ .py จากโฟลเดอร์ sys._MEIPASS
      โดยไม่ต้องมี python.exe แยก และไม่ต้องมี .exe ลูก

    NOTE: โหมด frozen จะรันใน console เดียวกับ START
    """
    try:
        # base_dir ปกติ
        if getattr(sys, "frozen", False):
            # PyInstaller onefile: ทุกอย่างแตกอยู่ในโฟลเดอร์ sys._MEIPASS
            base_dir = sys._MEIPASS  # type: ignore
        else:
            base_dir = os.path.abspath(".")

        script_path = os.path.join(base_dir, script_name)

        if not os.path.exists(script_path):
            print(Fore.RED + f"\n[!] Script file not found: {script_path}" + Style.RESET_ALL)
            time.sleep(2)
            return

        # ---------- โหมด FROZEN (START.exe) ----------
        if getattr(sys, "frozen", False):
            try:
                # ล้างหน้าจอก่อนรันบอท
                clear_screen()
                print(Fore.YELLOW + f"\n{'='*60}" + Style.RESET_ALL)
                print(Fore.CYAN + f"Starting {script_name}..." + Style.RESET_ALL)
                print(Fore.YELLOW + f"{'='*60}" + Style.RESET_ALL)
                print("\n")
                
                # รันไฟล์บอทใน process เดียวกัน
                # run_name="__main__" เพื่อให้ if __name__ == '__main__' ในไฟล์ย่อยทำงาน
                runpy.run_path(script_path, run_name="__main__")
                
                # ล้างหน้าจอหลังจากบอททำงานเสร็จ
                print(Fore.YELLOW + f"\n{'='*60}" + Style.RESET_ALL)
                print(Fore.GREEN + f"{script_name} completed." + Style.RESET_ALL)
                print(Fore.YELLOW + f"{'='*60}" + Style.RESET_ALL)
                time.sleep(2)
                clear_screen()
                
            except KeyboardInterrupt:
                print(Fore.YELLOW + "\n[!] Subtool interrupted with Ctrl+C" + Style.RESET_ALL)
                time.sleep(1)
                clear_screen()
            except SystemExit:
                # รับการออกจากระบบที่มาจากบอทย่อย
                clear_screen()
                return
            except Exception as e:
                print(Fore.RED + f"\n[!] Error while running {script_name}: {e}" + Style.RESET_ALL)
                traceback.print_exc()
                time.sleep(2)
                clear_screen()
            return

        # ---------- โหมด DEV (ยังไม่ pack, ใช้ Python ตรง ๆ) ----------
        try:
            if os.name == 'nt':
                CREATE_NEW_CONSOLE = 0x00000010
                # ใช้ subprocess.Popen เพื่อให้มี console แยก
                print(Fore.CYAN + f"\nLaunching {script_name} in new console..." + Style.RESET_ALL)
                time.sleep(1)
                process = subprocess.Popen(
                    [sys.executable, script_path],
                    creationflags=CREATE_NEW_CONSOLE
                )
                # รอให้บอททำงานจนกว่าผู้ใช้จะปิดมันเอง
                process.wait()
                print(Fore.GREEN + f"\n{script_name} closed." + Style.RESET_ALL)
                time.sleep(1)
            else:
                # สำหรับ Linux/Mac
                print(Fore.CYAN + f"\nRunning {script_name}..." + Style.RESET_ALL)
                result = subprocess.run([sys.executable, script_path], check=False)
                if result.returncode != 0:
                    print(Fore.YELLOW + f"\n{script_name} exited with code {result.returncode}" + Style.RESET_ALL)
                else:
                    print(Fore.GREEN + f"\n{script_name} completed successfully." + Style.RESET_ALL)
                time.sleep(1)
        except KeyboardInterrupt:
            print(Fore.YELLOW + "\n[!] Subtool launch cancelled" + Style.RESET_ALL)
            time.sleep(1)
        except Exception as e:
            print(Fore.RED + f"\n[!] Error while launching {script_name}: {e}" + Style.RESET_ALL)
            traceback.print_exc()
            time.sleep(2)

    except Exception as e:
        print(Fore.RED + f"\n[!] Unexpected error in run_subtool({script_name}): {e}" + Style.RESET_ALL)
        traceback.print_exc()
        time.sleep(2)

def _disable_quick_edit():
    """ปิด Quick Edit Mode ของ Windows Console เพื่อป้องกันลูกค้ากด pause บอทโดยไม่ตั้งใจ"""
    try:
        import ctypes
        import ctypes.wintypes
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-10)  # STD_INPUT_HANDLE
        mode = ctypes.wintypes.DWORD()
        kernel32.GetConsoleMode(handle, ctypes.byref(mode))
        # ลบ ENABLE_QUICK_EDIT_MODE (0x0040) และ ENABLE_INSERT_MODE (0x0020)
        new_mode = mode.value & ~0x0040 & ~0x0020
        kernel32.SetConsoleMode(handle, new_mode)
    except Exception:
        pass  # ไม่ใช่ Windows หรือไม่มี console → ข้ามไป

def start_bot_server():
    import webbrowser
    import uvicorn
    
    _disable_quick_edit()

    # อ่านจาก global (config.ini → bot_port)
    _bot_port = globals().get('BOT_PORT', 3000)

    # แจ้งเตือนผู้ใช้
    print(f"{Fore.GREEN}[SYSTEM] WEB UI STARTED AT http://localhost:{_bot_port}{Style.RESET_ALL}")

    # เปิด Browser
    webbrowser.open(f"http://localhost:{_bot_port}")

    # รัน Server (โค้ดจะค้างอยู่ที่บรรทัดนี้จนกว่าจะปิด Server)
    uvicorn.run(app, host="127.0.0.1", port=_bot_port, log_level="error")

class Menus:
    @staticmethod
    def utilities_menu():
        while True:
            clear_screen()
            options = [
                ("[01]", "Clear Stuck Files (Move Process)"),
                ("[99]", "Back to Main Menu"),
            ]
            Menus._display("Utilities MENU", options)

            choice = input("Select option: ").strip()

            if choice == '1':
                # <-- เรียกใช้ฟังก์ชันกวาดไฟล์
                clear_all_stuck_files()
                continue
            
            elif choice == '99':
                break

            else:
                print(
                    Fore.RED
                    + "Invalid option. Please select a valid option or 99 to go back."
                    + Style.RESET_ALL
                )
                time.sleep(1)

    @staticmethod
    def _display(title, options):
        # จัดสองคอลัมน์สวย ๆ
        main_options = [opt for opt in options if opt[0] != "[99]"]
        back_option = next((opt for opt in options if opt[0] == "[99]"), None)
        max_item_length = max(len(f"{c} {d}") for c, d in main_options) if main_options else 0
        num_columns = 2
        items_per_column = math.ceil(len(main_options) / num_columns)
        column_width = max_item_length + 3
        frame_width = (column_width * num_columns) + (num_columns - 1) * 2
        if len(title) + 8 > frame_width:
            frame_width = len(title) + 8

        print(f"\n{Fore.CYAN}{Style.BRIGHT}{'=' * frame_width}")
        print(f"{Fore.CYAN}{Style.BRIGHT}{' ' * ((frame_width - len(title)) // 2)}{title.upper()}{Style.RESET_ALL}")
        print(f"{Fore.CYAN}{Style.BRIGHT}{'=' * frame_width}{Style.RESET_ALL}")

        for i in range(items_per_column):
            line_parts = []
            for col in range(num_columns):
                idx = i + (col * items_per_column)
                if idx < len(main_options):
                    code, desc = main_options[idx]
                    line_parts.append(f"{Fore.GREEN}{code} {desc:<{max_item_length - len(code) - 1}}{Style.RESET_ALL}")
                else:
                    line_parts.append(f"{' ' * column_width}")
            print("  ".join(line_parts))

        print(f"{Fore.CYAN}{Style.BRIGHT}{'-' * frame_width}{Style.RESET_ALL}")
        if back_option:
            code, desc = back_option
            print(f"{Fore.MAGENTA}{code} {desc:<{frame_width - len(code) - 1}}{Style.RESET_ALL}")
        print(f"{Fore.CYAN}{Style.BRIGHT}{'=' * frame_width}{Style.RESET_ALL}")

    @staticmethod
    def admintest_menu():
        """ADMINTEST — ทดสอบระบบ reboot ผ่าน MuMuManager"""
        while True:
            clear_screen()
            # ── header ────────────────────────────────────────────────────────
            w = 64
            print(f"{Fore.LIGHTYELLOW_EX}\n{'=' * w}")
            print(f"{Fore.LIGHTWHITE_EX}||{'ADMIN TEST — MUMU REBOOT SYSTEM':^{w-4}}||")
            print(f"{Fore.LIGHTYELLOW_EX}{'=' * w}{Style.RESET_ALL}")

            # ── PathMumu status ───────────────────────────────────────────────
            mumu_path = _get_mumu_manager()
            if mumu_path:
                print(f"\n  {Fore.GREEN}✔ MuMuManager : {mumu_path}{Style.RESET_ALL}")
            else:
                print(f"\n  {Fore.RED}✘ MuMuManager  : ไม่พบ — ตั้งค่า PathMumu ใน LinkURL.ini{Style.RESET_ALL}")

            # ── VM list ───────────────────────────────────────────────────────
            vm_data = {}
            if mumu_path:
                try:
                    r = subprocess.run([os.path.join(mumu_path, "MuMuManager.exe"), "info", "-v", "all"],
                                       capture_output=True, text=True, timeout=10)
                    import json as _json
                    vm_data = _json.loads(r.stdout) if r.returncode == 0 else {}
                except Exception:
                    pass

            if vm_data:
                print(f"\n  {Fore.CYAN}{'IDX':<5}{'NAME':<25}{'PORT':<10}STATUS{Style.RESET_ALL}")
                print(f"  {Fore.CYAN}{'─'*4:<5}{'─'*24:<25}{'─'*9:<10}{'─'*10}{Style.RESET_ALL}")
                for k, v in vm_data.items():
                    idx  = int(v.get("index", k))
                    name = v.get("name", "-")
                    port = 16384 + idx * 32
                    live = v.get("is_android_started", False)
                    sc   = Fore.GREEN if live else Fore.WHITE
                    st   = "● running" if live else "○ stopped"
                    print(f"  {sc}{idx:<5}{name:<25}{port:<10}{st}{Style.RESET_ALL}")
            else:
                print(f"\n  {Fore.YELLOW}(ไม่สามารถดึงข้อมูล VM ได้){Style.RESET_ALL}")

            # ── options ───────────────────────────────────────────────────────
            print(f"\n  {Fore.CYAN}[1]{Style.RESET_ALL} ทดสอบ _init_mumu_path()   — สแกนหา path ใหม่")
            print(f"  {Fore.CYAN}[2]{Style.RESET_ALL} ทดสอบ _get_mumu_manager() — อ่าน path จาก ini")
            print(f"  {Fore.CYAN}[3]{Style.RESET_ALL} ทดสอบ _do_reboot()        — รัน reboot จริง (เลือก vmindex)")
            print(f"  {Fore.CYAN}[4]{Style.RESET_ALL} ทดสอบ _serial_to_vmindex()— แปลง serial → vmindex")
            print(f"  {Fore.RED}[0]{Style.RESET_ALL} กลับ Main Menu")
            print(f"\n{Fore.LIGHTYELLOW_EX}{'=' * w}{Style.RESET_ALL}")

            choice = input(f"{Fore.LIGHTWHITE_EX}Select : {Style.RESET_ALL}").strip()

            # ── [1] init path ─────────────────────────────────────────────────
            if choice == '1':
                clear_screen()
                print(f"{Fore.CYAN}\n[TEST] _init_mumu_path(){Style.RESET_ALL}")
                print(f"{Fore.YELLOW}{'─'*50}{Style.RESET_ALL}")
                _init_mumu_path()
                input(f"\n{Fore.WHITE}กด Enter เพื่อกลับ...{Style.RESET_ALL}")

            # ── [2] get path ──────────────────────────────────────────────────
            elif choice == '2':
                clear_screen()
                print(f"{Fore.CYAN}\n[TEST] _get_mumu_manager(){Style.RESET_ALL}")
                print(f"{Fore.YELLOW}{'─'*50}{Style.RESET_ALL}")
                result = _get_mumu_manager()
                if result:
                    print(f"{Fore.GREEN}✔ path : {result}{Style.RESET_ALL}")
                    exists = os.path.exists(result)
                    print(f"  ไฟล์มีอยู่จริง : {Fore.GREEN+'YES' if exists else Fore.RED+'NO'}{Style.RESET_ALL}")
                else:
                    print(f"{Fore.RED}✘ ได้ค่า None — หา path ไม่เจอ{Style.RESET_ALL}")
                input(f"\n{Fore.WHITE}กด Enter เพื่อกลับ...{Style.RESET_ALL}")

            # ── [3] do reboot ─────────────────────────────────────────────────
            elif choice == '3':
                clear_screen()
                print(f"{Fore.CYAN}\n[TEST] _do_reboot(){Style.RESET_ALL}")
                print(f"{Fore.YELLOW}{'─'*50}{Style.RESET_ALL}")
                if not vm_data:
                    print(f"{Fore.RED}✘ ไม่มีข้อมูล VM — เช็ค MuMuManager ก่อน{Style.RESET_ALL}")
                else:
                    running = [(int(v.get("index",k)), v.get("name","-"))
                               for k, v in vm_data.items() if v.get("is_android_started")]
                    if not running:
                        print(f"{Fore.YELLOW}⚠ ไม่มี VM ที่กำลัง running{Style.RESET_ALL}")
                    else:
                        print(f"  VM ที่ running: {[(i, n) for i, n in running]}")
                    raw = input(f"\n  ใส่ vmindex ที่ต้องการ reboot (หรือ Enter ยกเลิก): ").strip()
                    if raw.isdigit():
                        idx    = int(raw)
                        serial = f"127.0.0.1:{16384 + idx * 32}"
                        print(f"\n{Fore.YELLOW}⚠ กำลัง reboot {serial} จริง!{Style.RESET_ALL}")
                        confirm = input(f"  ยืนยัน? (y/N): ").strip().lower()
                        if confirm == 'y':
                            result = _do_reboot(serial)
                            if result:
                                print(f"\n{Fore.GREEN}✔ reboot สำเร็จ{Style.RESET_ALL}")
                            else:
                                print(f"\n{Fore.RED}✘ reboot ล้มเหลว{Style.RESET_ALL}")
                        else:
                            print(f"{Fore.YELLOW}ยกเลิก{Style.RESET_ALL}")
                input(f"\n{Fore.WHITE}กด Enter เพื่อกลับ...{Style.RESET_ALL}")

            # ── [4] serial to vmindex (auto จาก VM list) ─────────────────────
            elif choice == '4':
                clear_screen()
                print(f"{Fore.CYAN}\n[TEST] _serial_to_vmindex() — แปลงทุก VM อัตโนมัติ{Style.RESET_ALL}")
                print(f"{Fore.YELLOW}{'─'*50}{Style.RESET_ALL}")
                if not vm_data:
                    print(f"{Fore.RED}✘ ไม่มีข้อมูล VM — เช็ค MuMuManager ก่อน{Style.RESET_ALL}")
                else:
                    print(f"\n  {'SERIAL':<25} {'VMINDEX':<10} {'PORT':<10} STATUS")
                    print(f"  {'─'*24:<25} {'─'*9:<10} {'─'*9:<10} {'─'*10}")
                    for k, v in vm_data.items():
                        idx    = int(v.get("index", k))
                        port   = 16384 + idx * 32
                        serial = f"127.0.0.1:{port}"
                        result = _serial_to_vmindex(serial)
                        live   = v.get("is_android_started", False)
                        sc     = Fore.GREEN if live else Fore.WHITE
                        st     = "● running" if live else "○ stopped"
                        vi_str = str(result) if result is not None else f"{Fore.RED}ERROR{Fore.WHITE}"
                        print(f"  {sc}{serial:<25} {vi_str:<10} {port:<10} {st}{Style.RESET_ALL}")
                input(f"\n{Fore.WHITE}กด Enter เพื่อกลับ...{Style.RESET_ALL}")

            elif choice == '0':
                break
            else:
                print(f"{Fore.RED}Invalid option!{Style.RESET_ALL}")
                time.sleep(1)

    @staticmethod
    def main_menu():
        """Main category"""
        while True:
            clear_screen()

            header_text = "MAIN MENU BOTLINERANGER GEAR!!"
            header_width = 60
            total_width = header_width + 4
            print(f"{Fore.LIGHTYELLOW_EX}\n{'=' * total_width}")
            print(f"{Fore.LIGHTWHITE_EX}||{header_text:^{header_width}}{Fore.LIGHTWHITE_EX}||")
            print(f"{Fore.LIGHTYELLOW_EX}{'=' * total_width}{Style.RESET_ALL}")

            main_options = [
                ("[01]", "STARTBOT"),
                ("[02]", "Utilities"),
                ("[99]", "Exit Program"),
                # ("[98]", "ADMINTEST"),  # ปิดไว้ก่อนส่ง
            ]

            num_columns = 2
            max_item_text_len = max(len(text) for _, text in main_options)
            column_width = len("[XX] -> ") + max_item_text_len + 2
            items_per_column = math.ceil(len(main_options) / num_columns)

            print("\n")
            for i in range(items_per_column):
                line_parts = []
                for col in range(num_columns):
                    idx = i + (col * items_per_column)
                    if idx < len(main_options):
                        num, text = main_options[idx]
                        line_parts.append(
                            f"{Fore.CYAN}{num} -> {Fore.WHITE}{text:<{max_item_text_len}}{Style.RESET_ALL}"
                        )
                    else:
                        line_parts.append(f"{' ' * column_width}")
                print("    ".join(line_parts))

            print(f"{Fore.RED}{Style.BRIGHT}\n[!] Please turn off your {Fore.YELLOW}Antivirus{Fore.RED} before using this program.{Style.RESET_ALL}")
            print(f"{Fore.YELLOW}{Style.BRIGHT}{'=' * total_width}{Style.RESET_ALL}")
            print(f"{Fore.LIGHTGREEN_EX}Made by Jeabdookdui{Style.RESET_ALL}")

            choice = input(f"{Fore.LIGHTWHITE_EX}Select a category : {Style.RESET_ALL}").strip()
            if choice == '1':
                clear_screen()
                start_bot_server()
            elif choice == '2':
                Menus.utilities_menu()
            elif choice == '98':
                Menus.admintest_menu()
            elif choice == '99':
                print(f"{Fore.GREEN}Exiting program. Goodbye!{Style.RESET_ALL}")
                time.sleep(1)
                sys.exit(0)
            else:
                print(f"{Fore.RED}{Style.BRIGHT}Invalid option!{Style.NORMAL} Please select a number between 1 and 99.{Style.RESET_ALL}")
                time.sleep(1)


# ====== Main Entry ======
if __name__ == "__main__":
    import webbrowser
    print("----------------------------------------------")

    # ✅ init OCR ครั้งเดียว
    try:
        init_ocr_reader_1()
        time.sleep(1.0)
    except Exception:
        pass


    mp.freeze_support()

    os.makedirs("inputID", exist_ok=True)
    os.makedirs("outputID", exist_ok=True)

    _init_mumu_path()
    gc.set_threshold(300, 5, 5)
    gc.enable()

    start_mumu_scheduler()
    suppress_win_error_10054()
    
    print(f"{Fore.CYAN}[SYSTEM] Starting Internal ADB Service...{Style.RESET_ALL}")
    adb_server_proc = mp.Process(target=run_internal_adb_server, name="ADB_SERVER", daemon=True)
    adb_server_proc.start()

    # print(f"{Fore.CYAN}[SYSTEM] Waiting for internal server...{Style.RESET_ALL}")
    for _ in range(10):
        try:
            with socket.create_connection(("127.0.0.1", 8000), timeout=0.5): break
        except: time.sleep(0.5)


    try:
        clear_screen()
        Menus.main_menu()
            
    except Exception as e:
        print(Fore.RED + f"\nAn error occurred: {e}" + Style.RESET_ALL)
        traceback.print_exc() # เปิดไว้ดูตอน Debug ได้
        time.sleep(2)