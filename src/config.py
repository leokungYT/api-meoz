# -*- coding: utf-8 -*-
import multiprocessing as mp
mp_import_done = True

import os, sys, io, time, subprocess, threading, shutil, traceback, random, re
import hashlib, json, math, gc, asyncio, ctypes, base64, locale, uuid, platform, zlib
import glob, zipfile, importlib, configparser, socket, logging, tempfile
import queue as _queue_mod
from datetime import datetime, timedelta
from collections import Counter, deque
from threading import Lock, Thread
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Set, List, Dict

for _k in ("OMP_NUM_THREADS","OPENBLAS_NUM_THREADS","MKL_NUM_THREADS",
           "VECLIB_MAXIMUM_THREADS","NUMEXPR_NUM_THREADS"):
    os.environ[_k] = "1"
os.environ["OPENCV_OPENCL_RUNTIME"] = "disabled"

if sys.stdout is None: sys.stdout = io.open(os.devnull, 'w', encoding='utf-8')
if sys.stderr is None: sys.stderr = io.open(os.devnull, 'w', encoding='utf-8')

try:
    import cv2, numpy as np, requests
    from ppadb.client import Client as AdbClient
    from colorama import init as colorama_init, Fore, Style, Back
    try:
        import tesserocr
        from PIL import Image, ImageGrab
        from rapidfuzz import fuzz
    except ImportError: pass
except ImportError as e:
    print(f"Missing Library: {e}")
    print("Please install: pip install requests opencv-python numpy pure-python-adb colorama")
    sys.exit(1)

HAS_SERVER_DEPS = True
try:
    import uvicorn
    from fastapi import FastAPI
    from fastapi.responses import HTMLResponse, JSONResponse
    from fastapi.middleware.cors import CORSMiddleware
except ImportError:
    HAS_SERVER_DEPS = False
    print("Missing: pip install fastapi uvicorn")

try: import winreg as _winreg
except ImportError: _winreg = None
try: import pyperclip
except ImportError: pyperclip = None
try: import runpy
except ImportError: runpy = None
try: import msvcrt
except ImportError: msvcrt = None

import tkinter as tk
from tkinter import ttk, scrolledtext, messagebox, font as tkfont
try:
    import pystray
    from pystray import MenuItem as TrayItem
    _TRAY_OK = True
except ImportError:
    _TRAY_OK = False

colorama_init()
try: sys.stdout.reconfigure(encoding='utf-8')
except: pass

# ─── Constants & Paths ───
IN_BOT_PROCESS      = False
SERVER_PORT         = 8000
BOT_PORT            = 3000
_GAME_PACKAGE       = "com.linecorp.LGRGS"
_DEBUG              = False
_GC_EVERY_N         = 100
_CHECK_INTERVAL_MIN    = 30
_SLOW_COUNT_TO_RESTART = 5
_CALIBRATE_SAMPLES     = 10
_ADB_RETRY_COUNT       = 5
_ADB_RETRY_DELAY       = 10

# This file now lives one level deeper (src/config.py) than the original START.py did at the
# project root, so the non-frozen branch needs an extra dirname() hop to still land on the
# project root (where bin/, inputID/, outputID/ etc. actually live).
BASE_DIR   = os.path.dirname(sys.executable) if getattr(sys,'frozen',False) else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT_DIR = BASE_DIR
BIN_DIR    = os.path.join(BASE_DIR, 'bin');  os.makedirs(BIN_DIR, exist_ok=True)
_ADB_PATH  = os.path.join(BIN_DIR, 'adb', 'adb.exe')

CONFIG_PATH       = os.path.join(BIN_DIR, 'config.ini')
LINKURL_PATH      = os.path.join(BIN_DIR, 'LinkURL.ini')
PROXY_CONFIG_PATH = os.path.join(BIN_DIR, 'proxy.ini')
PROXY_LIST_PATH   = os.path.join(BIN_DIR, 'proxy.txt')
PROXY_RUNTIME_PATH = os.path.join(BIN_DIR, 'proxy_runtime.json')
HISTORY_LOG_PATH  = os.path.join(BIN_DIR, 'history.log')
SETTINGS_PATH     = os.path.join(BIN_DIR, 'settings.json')
STATS_PATH        = os.path.join(BIN_DIR, 'stats.json')
PRESETS_DIR       = os.path.join(BIN_DIR, 'presets')
TESSDATA_PATH     = os.path.join(BASE_DIR, 'bin', 'tessdata')

INPUT_DIR  = os.path.join(BASE_DIR, "inputID")
QUEUE_ROOT = os.path.join(BASE_DIR, "bin", "process")
QUEUE_DIR  = os.path.join(QUEUE_ROOT, "queue")
OUTPUT_DIR = os.path.join(BASE_DIR, "outputID")
ERROR_DIR  = os.path.join(OUTPUT_DIR, "error")
LOG_DIR    = os.path.join(OUTPUT_DIR, "logs")

if not os.path.exists(CONFIG_PATH):
    with open(CONFIG_PATH, 'w', encoding='utf-8') as f:
        f.write("[General]\nversion=1.0\ndebug=False\n\n[Bot]\nloop_delay=1\nretry_limit=5")
if not os.path.exists(LINKURL_PATH):
    with open(LINKURL_PATH, 'w', encoding='utf-8') as f:
        f.write("[link]\nPathMumu = 0\ndiscord_webhook = 0\nURL01= 0\nURL02= 0\nURL03= 0\nURL04= 0\nURL05= 0\n")

_cfg_ports = configparser.ConfigParser()
_cfg_ports.read(CONFIG_PATH, encoding='utf-8')
SERVER_PORT    = _cfg_ports.getint('SETTINGS', 'server_port',    fallback=8000)
BOT_PORT       = _cfg_ports.getint('SETTINGS', 'bot_port',       fallback=3000)
SHOWLOG_ACTION = _cfg_ports.getint('SETTINGS', 'showlog_action', fallback=1) == 1
DELAY_BOT      = _cfg_ports.getfloat('General', 'delaybot',      fallback=1.5)
INTERNAL_SERVER_URL = f"http://127.0.0.1:{SERVER_PORT}/devices"

_ANSI_RE = re.compile(r'\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])')
def _strip_ansi(t): return _ANSI_RE.sub('', t)
def _be_now_str():
    n = datetime.now(); return f"{n.day}/{n.month}/{n.year+543} {n.strftime('%H:%M')}"
def _be_date_logfile():
    n = datetime.now(); return f"{n.year+543}-{n.month:02d}-{n.day:02d}.txt"

def _encode_config_code(text: str) -> str:
    """แปลง config.ini เป็นโค้ดสั้นๆ: ตัดคอมเมนต์/บรรทัดว่างออกก่อนบีบอัด แล้วเข้ารหัส base85"""
    cp = configparser.RawConfigParser()
    cp.read_string(text)
    lines = []
    for sec in cp.sections():
        lines.append(f"[{sec}]")
        for k, v in cp.items(sec):
            lines.append(f"{k}={v}")
    compact = "\n".join(lines)
    comp = zlib.compress(compact.encode("utf-8"), 9)
    return base64.b85encode(comp).decode("ascii")
def _decode_config_code(code: str) -> str:
    comp = base64.b85decode(code.strip().encode("ascii"))
    return zlib.decompress(comp).decode("utf-8")
def _merge_ini_updates(path: str, updates: dict):
    """เขียนค่า key=value ทับไฟล์ ini เดิม โดยคงคอมเมนต์/หัวข้อ [SECTION] เดิมไว้"""
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.readlines()
    except Exception:
        lines = []
    new_lines = []
    written = set()
    for line in lines:
        s = line.strip()
        if not s or s.startswith(";") or s.startswith("["):
            new_lines.append(line)
            continue
        if "=" in s:
            k = s.split("=", 1)[0].strip().lower()
            if k in updates:
                new_lines.append(f"{k}={updates[k]}\n")
                written.add(k)
                continue
        new_lines.append(line)
    for k, v in updates.items():
        if k not in written:
            new_lines.append(f"{k}={v}\n")
    with open(path, "w", encoding="utf-8") as f:
        f.writelines(new_lines)
def clear_screen(): os.system('cls' if os.name == 'nt' else 'clear')
def resource_path(rel):
    return os.path.join(getattr(sys, '_MEIPASS', os.path.abspath('.')), rel)
def _dlog(msg, color=Fore.WHITE):
    if _DEBUG: print(f"{color}{msg}{Style.RESET_ALL}")
def _runtime_base_dir():
    if getattr(sys, 'frozen', False) or hasattr(sys, '_MEIPASS'):
        return os.path.dirname(sys.executable)
    # +1 dirname() vs. the original: this file is now src/config.py, one level below the
    # project root that __file__ used to point at directly.
    try: return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    except NameError: return os.path.dirname(sys.executable)
def _no_window():
    if os.name == 'nt':
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 0
        return si
    return None

# ─── Public API (for `from src.config import *` in downstream modules) ───
__all__ = [
    # stdlib / third-party re-exports (always bound)
    "mp", "os", "sys", "io", "time", "subprocess", "threading", "shutil", "traceback", "random", "re",
    "hashlib", "json", "math", "gc", "asyncio", "ctypes", "base64", "locale", "uuid", "platform", "zlib",
    "glob", "zipfile", "importlib", "configparser", "socket", "logging", "tempfile", "_queue_mod",
    "datetime", "timedelta", "Counter", "deque", "Lock", "Thread", "ThreadPoolExecutor", "as_completed",
    "Set", "List", "Dict",
    "cv2", "np", "requests", "AdbClient", "colorama_init", "Fore", "Style", "Back",
    "HAS_SERVER_DEPS",
    "tk", "ttk", "scrolledtext", "messagebox", "tkfont",
    "_TRAY_OK",
    # constants / paths
    "IN_BOT_PROCESS", "SERVER_PORT", "BOT_PORT",
    "_GAME_PACKAGE", "_DEBUG", "_GC_EVERY_N", "_CHECK_INTERVAL_MIN", "_SLOW_COUNT_TO_RESTART",
    "_CALIBRATE_SAMPLES", "_ADB_RETRY_COUNT", "_ADB_RETRY_DELAY",
    "BASE_DIR", "SCRIPT_DIR", "BIN_DIR", "_ADB_PATH",
    "CONFIG_PATH", "LINKURL_PATH", "PROXY_CONFIG_PATH", "PROXY_LIST_PATH", "PROXY_RUNTIME_PATH",
    "HISTORY_LOG_PATH",
    "SETTINGS_PATH", "STATS_PATH", "PRESETS_DIR", "TESSDATA_PATH",
    "INPUT_DIR", "QUEUE_ROOT", "QUEUE_DIR", "OUTPUT_DIR", "ERROR_DIR", "LOG_DIR",
    "SHOWLOG_ACTION", "DELAY_BOT", "INTERNAL_SERVER_URL", "_ANSI_RE",
    # functions
    "_strip_ansi", "_be_now_str", "_be_date_logfile", "_encode_config_code", "_decode_config_code",
    "_merge_ini_updates", "clear_screen", "resource_path", "_dlog", "_runtime_base_dir", "_no_window",
]

# Optional third-party names that only exist if their guarded import succeeded above.
# Appended conditionally so `from src.config import *` never raises ImportError on a
# machine missing an optional dependency.
for _optional_name in (
    "tesserocr", "Image", "ImageGrab", "fuzz",
    "uvicorn", "FastAPI", "HTMLResponse", "JSONResponse", "CORSMiddleware",
    "_winreg", "pyperclip", "runpy", "msvcrt",
    "pystray", "TrayItem",
):
    if _optional_name in globals():
        __all__.append(_optional_name)
del _optional_name
