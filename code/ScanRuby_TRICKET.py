# -*- coding: utf-8 -*-
import multiprocessing as mp
mp_import_done = True

import os, sys, io, time, subprocess, threading, shutil, traceback, random, re
import hashlib, json, math, gc, asyncio, ctypes, base64, locale, uuid, platform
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

BASE_DIR = os.path.dirname(sys.executable) if getattr(sys, 'frozen', False) else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT_DIR = BASE_DIR
BIN_DIR    = os.path.join(BASE_DIR, 'bin');  os.makedirs(BIN_DIR, exist_ok=True)
_ADB_PATH  = os.path.join(BIN_DIR, 'adb', 'adb.exe')

CONFIG_PATH       = os.path.join(BIN_DIR, 'config.ini')
LINKURL_PATH      = os.path.join(BIN_DIR, 'LinkURL.ini')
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
def clear_screen(): os.system('cls' if os.name == 'nt' else 'clear')
def resource_path(rel):
    return os.path.join(getattr(sys, '_MEIPASS', os.path.abspath('.')), rel)
def _dlog(msg, color=Fore.WHITE):
    if _DEBUG: print(f"{color}{msg}{Style.RESET_ALL}")
def _runtime_base_dir():
    if getattr(sys, 'frozen', False) or hasattr(sys, '_MEIPASS'):
        return os.path.dirname(sys.executable)
    try: return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    except NameError: return os.path.dirname(sys.executable)
def _no_window():
    if os.name == 'nt':
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 0
        return si
    return None

class LogManager:
    _buffer: list = []
    _lock = threading.Lock()

    @staticmethod
    def cleanup_old(keep_days=7):
        try:
            os.makedirs(LOG_DIR, exist_ok=True)
            cutoff = datetime.now() - timedelta(days=keep_days)
            for fn in os.listdir(LOG_DIR):
                fp = os.path.join(LOG_DIR, fn)
                if os.path.isfile(fp):
                    try:
                        if datetime.fromtimestamp(os.path.getmtime(fp)) < cutoff:
                            os.remove(fp)
                    except: pass
        except: pass

    @staticmethod
    def write(msg: str):
        with LogManager._lock:
            LogManager._buffer.append(msg + "\n")

    @staticmethod
    def flush_worker():
        while True:
            time.sleep(5.0)
            with LogManager._lock:
                if not LogManager._buffer: continue
                lines = LogManager._buffer[:]
                LogManager._buffer.clear()
            try:
                os.makedirs(LOG_DIR, exist_ok=True)
                with open(os.path.join(LOG_DIR, _be_date_logfile()), 'a', encoding='utf-8') as f:
                    f.writelines(lines)
            except: pass

def _cleanup_old_logs(): LogManager.cleanup_old()
def _write_to_log_file(msg): LogManager.write(msg)
def _log_flush_worker(): LogManager.flush_worker()

class _GuiLogRedirector:
    def __init__(self):
        self._real_stdout = None
        self._lines: deque = deque(maxlen=500)
        self._lock = Lock()
        self._total_count = 0

    def install(self):
        self._real_stdout = sys.stdout
        sys.stdout = self

    def write(self, text: str):
        if self._real_stdout:
            try: self._real_stdout.write(text)
            except: pass
        clean = _strip_ansi(text).strip()
        if not clean: return
        entry = f"[{_be_now_str()}] {clean}"
        with self._lock:
            self._lines.appendleft(entry)
            self._total_count += 1
        LogManager.write(entry)

    def flush(self):
        if self._real_stdout:
            try: self._real_stdout.flush()
            except: pass

    def isatty(self): return False

    def get_lines(self, n=50):
        with self._lock: return list(self._lines)[:n]

    def get_new_lines(self, since: int):
        with self._lock:
            total = self._total_count
            n_new = total - since
            if n_new <= 0: return [], total
            lines = list(self._lines)[:min(n_new, len(self._lines))]
            return list(reversed(lines)), total

    def _add_from_subprocess(self, text: str):
        clean = _strip_ansi(text).strip()
        if not clean: return
        entry = f"[{_be_now_str()}] {clean}"
        with self._lock:
            self._lines.appendleft(entry)
            self._total_count += 1
        LogManager.write(entry)

_gui_log = _GuiLogRedirector()

class _QueueWriter:
    def __init__(self, q): self._q = q
    def write(self, text: str):
        clean = _strip_ansi(text).strip()
        if clean:
            try: self._q.put_nowait(clean)
            except: pass
    def flush(self): pass
    def isatty(self): return False

_log_queue = None

def _start_log_queue_reader(queue):
    def _reader():
        while True:
            try: _gui_log._add_from_subprocess(queue.get(timeout=0.5))
            except _queue_mod.Empty: pass
            except: pass
    threading.Thread(target=_reader, daemon=True, name="LogQueueReader").start()
    threading.Thread(target=LogManager.flush_worker, daemon=True, name="LogFlushWorker").start()

class _SimpleSettings:
    def __init__(self):
        self._data = {}
        try:
            if os.path.exists(SETTINGS_PATH):
                with open(SETTINGS_PATH, 'r', encoding='utf-8') as f:
                    self._data = json.load(f)
        except: pass

    def _save(self):
        try:
            with open(SETTINGS_PATH, 'w', encoding='utf-8') as f:
                json.dump(self._data, f)
        except: pass

    def value(self, key, default=None, type=None):
        v = self._data.get(key, default)
        if type is not None and v is not None:
            try: return type(v)
            except: return default
        return v

    def setValue(self, key, value): self._data[key] = value; self._save()
    def remove(self, key):          self._data.pop(key, None); self._save()
    def sync(self):                 self._save()

_config_cached_obj: configparser.ConfigParser = None
_config_mtime_ini  = -1.0
_config_mtime_link = -1.0
_config_cache_lock = threading.Lock()

def _read_config_cached() -> configparser.ConfigParser:
    global _config_cached_obj, _config_mtime_ini, _config_mtime_link
    try: mt_ini, mt_link = os.path.getmtime(CONFIG_PATH), os.path.getmtime(LINKURL_PATH)
    except OSError: mt_ini = mt_link = 0.0
    with _config_cache_lock:
        if (_config_cached_obj is not None
                and mt_ini == _config_mtime_ini and mt_link == _config_mtime_link):
            return _config_cached_obj
        cfg = configparser.ConfigParser()
        cfg.read(CONFIG_PATH,  encoding='utf-8')
        cfg.read(LINKURL_PATH, encoding='utf-8')
        _config_cached_obj, _config_mtime_ini, _config_mtime_link = cfg, mt_ini, mt_link
        return cfg

_stats_json_lock = threading.Lock()

def _increment_stats_json(category: str, name: str):
    try:
        with _stats_json_lock:
            data = {"heroes": {}, "gears": {}}
            if os.path.exists(STATS_PATH):
                try:
                    with open(STATS_PATH, 'r', encoding='utf-8') as f: data = json.load(f)
                except: pass
            data.setdefault(category, {})[name] = data.get(category, {}).get(name, 0) + 1
            with open(STATS_PATH, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
    except: pass




_template_cache      = {}
_TEMPLATE_CACHE_MAX  = 128
_template_cache_lock = threading.RLock()
_gc_loop_counter     = 0
_tick_gc_lock        = threading.Lock()

def _template_cache_set(key, value):
    with _template_cache_lock:
        if len(_template_cache) >= _TEMPLATE_CACHE_MAX:
            del _template_cache[next(iter(_template_cache))]
        _template_cache[key] = value

def _tick_gc():
    global _gc_loop_counter
    with _tick_gc_lock:
        _gc_loop_counter += 1
        do_gc = (_gc_loop_counter % _GC_EVERY_N == 0)
    if do_gc:
        gc.collect()
        with _template_cache_lock:
            if len(_template_cache) > 64:
                keys = list(_template_cache.keys())
                for k in keys[:len(keys) // 2]: del _template_cache[k]

def ImgSearchADB(adb_img, find_img_path, threshold=0.88, method=cv2.TM_CCOEFF_NORMED):
    if adb_img is None: return []
    if find_img_path in _template_cache:
        find_img, needle_h, needle_w = _template_cache[find_img_path]
    else:
        find_img = cv2.imread(find_img_path, cv2.IMREAD_GRAYSCALE)
        if find_img is None: return []
        needle_h, needle_w = find_img.shape[:2]
        _template_cache_set(find_img_path, (find_img, needle_h, needle_w))
    adb_gray = cv2.cvtColor(adb_img, cv2.COLOR_BGR2GRAY) if adb_img.ndim == 3 else adb_img
    if adb_gray.shape[0] < needle_h or adb_gray.shape[1] < needle_w: return []
    try: result = cv2.matchTemplate(adb_gray, find_img, method)
    except cv2.error: return []
    _, max_val, _, max_loc = cv2.minMaxLoc(result)
    if max_val < threshold: return []
    return [(max_loc[0] + needle_w // 2, max_loc[1] + needle_h // 2)]

def is_black_screen_fullmatch(adb_img, black_img_path, diff_threshold=10, match_ratio=0.90):
    if adb_img is None: return False
    if black_img_path in _template_cache: black_img, _, _ = _template_cache[black_img_path]
    else:
        black_img = cv2.imread(black_img_path, cv2.IMREAD_COLOR)
        if black_img is None: return False
        _template_cache_set(black_img_path, (black_img, black_img.shape[0], black_img.shape[1]))
    resized = cv2.resize(adb_img, (black_img.shape[1], black_img.shape[0]))
    diff    = cv2.absdiff(resized, black_img)
    score   = np.sum(np.all(diff <= diff_threshold, axis=2)) / (black_img.shape[0] * black_img.shape[1])
    del resized, diff
    return score >= match_ratio

def screenshots_are_identical(img1, img2, threshold=0.90):
    if img1 is None or img2 is None or img1.shape != img2.shape: return False
    result = cv2.matchTemplate(img1, img2, cv2.TM_CCOEFF_NORMED)
    _, max_val, _, _ = cv2.minMaxLoc(result)
    del result
    return max_val >= threshold

# ─── NemuCapture / ScreenCapture ───
def _get_nemu_paths():
    try:
        cfg = configparser.ConfigParser()
        cfg.read(LINKURL_PATH, encoding='utf-8')
        nx_main = cfg.get('link', 'PathMumu', fallback='0').strip()
        if not nx_main or nx_main in ('0', 'NOT_FOUND', ''): return None, None
        ipc_dll = os.path.join(nx_main, 'sdk', 'external_renderer_ipc.dll')
        return (os.path.dirname(nx_main), ipc_dll) if os.path.exists(ipc_dll) else (None, None)
    except: return None, None

class NemuCapture:
    def __init__(self, vm_index: int):
        self.vm_index = vm_index; self._handle = 0; self._dll = None; self._ok = False
        mumu_folder, ipc_dll = _get_nemu_paths()
        if not mumu_folder: return
        try:
            self._dll    = ctypes.CDLL(ipc_dll)
            self._handle = self._dll.nemu_connect(ctypes.c_wchar_p(mumu_folder), ctypes.c_int(vm_index))
            self._ok     = self._handle != 0
            if self._ok: print(f"{Fore.GREEN}[NEMU] ✅ vm_index={vm_index} handle={self._handle}{Style.RESET_ALL}")
            else:         print(f"{Fore.YELLOW}[NEMU] ⚠ connect failed vm_index={vm_index}{Style.RESET_ALL}")
        except Exception as e:
            print(f"{Fore.YELLOW}[NEMU] ❌ init error vm_index={vm_index}: {e}{Style.RESET_ALL}")

    def snap(self):
        if not self._ok or not self._handle: return None
        try:
            w, h = ctypes.c_int(0), ctypes.c_int(0)
            self._dll.nemu_capture_display(self._handle, ctypes.c_uint(0), ctypes.c_int(0),
                                            ctypes.byref(w), ctypes.byref(h), None)
            if w.value == 0 or h.value == 0: return None
            buf_size = w.value * h.value * 4
            buf = (ctypes.c_ubyte * buf_size)()
            ret = self._dll.nemu_capture_display(self._handle, ctypes.c_uint(0), ctypes.c_int(buf_size),
                                                  ctypes.byref(w), ctypes.byref(h), buf)
            if ret != 0: return None
            img = np.frombuffer(buf, dtype=np.uint8).reshape((h.value, w.value, 4))
            return cv2.flip(cv2.cvtColor(img, cv2.COLOR_RGBA2BGR), 0)
        except: return None

    def close(self):
        if self._dll and self._handle:
            try: self._dll.nemu_disconnect(self._handle)
            except: pass
        self._handle = 0; self._ok = False

_nemu_pool: dict = {}
_nemu_pool_lock  = threading.Lock()
_nemu_available  = None
_screencap_locks: dict = {}
_screencap_locks_meta  = threading.Lock()

def _get_nemu(vm_index: int):
    global _nemu_available
    if _nemu_available is False: return None
    with _nemu_pool_lock:
        if vm_index not in _nemu_pool:
            cam = NemuCapture(vm_index)
            _nemu_pool[vm_index] = cam
            if _nemu_available is None:
                _nemu_available = cam._ok
                if _nemu_available: print(f"{Fore.GREEN}[SCREENSHOT] ✅ โหมด: MuMu IPC (เร็วกว่า ADB ~10-20x){Style.RESET_ALL}")
                else:                print(f"{Fore.YELLOW}[SCREENSHOT] ⚠ โหมด: ADB screencap{Style.RESET_ALL}")
        cam = _nemu_pool[vm_index]
        return cam if cam._ok else None

def _get_screencap_lock(key):
    with _screencap_locks_meta:
        if key not in _screencap_locks: _screencap_locks[key] = threading.Lock()
        return _screencap_locks[key]

def get_screenshot(dv, retries=3, delay=1.0):
    serial   = getattr(dv, 'serial', None)
    vm_index = _serial_to_vmindex(serial) if serial else None
    lock_key = vm_index if vm_index is not None else 'global'
    with _get_screencap_lock(lock_key):
        if vm_index is not None:
            try:
                cam = _get_nemu(vm_index)
                if cam:
                    img = cam.snap()
                    if img is not None: return img
            except: pass
        for attempt in range(retries):
            cap = image = None
            try:
                cap   = dv.screencap()
                if not cap: raise ValueError("screencap returned empty")
                image   = np.frombuffer(cap, dtype=np.uint8)
                adb_img = cv2.imdecode(image, cv2.IMREAD_COLOR)
                if adb_img is None: raise ValueError("imdecode failed")
                return adb_img
            except Exception as e:
                print(f"{Fore.YELLOW}[WARN] Screen grab failed ({attempt+1}/{retries}): {e}{Style.RESET_ALL}")
                if attempt < retries - 1: time.sleep(delay)
            finally: del cap; del image
    return None

# ─── Notify / Discord ───
_discord_webhook_cache      = {"url": None, "loaded": False}
_discord_webhook_cache_lock = threading.Lock()

def _get_discord_webhook():
    with _discord_webhook_cache_lock:
        if _discord_webhook_cache["loaded"]: return _discord_webhook_cache["url"]
        try:
            cfg = configparser.ConfigParser()
            cfg.read(LINKURL_PATH, encoding='utf-8')
            url = cfg.get('link', 'discord_webhook', fallback='0').strip()
            if url and url != '0': _discord_webhook_cache["url"] = url
        except: pass
        _discord_webhook_cache["loaded"] = True
        return _discord_webhook_cache["url"]

_notify_queue = _queue_mod.Queue(maxsize=200)

def _notify_worker():
    while True:
        try:
            full_msg = _notify_queue.get(timeout=2)
            webhook  = _get_discord_webhook()
            if webhook:
                try: requests.post(webhook, json={"username": "BOT NOTIFY", "content": full_msg}, timeout=5)
                except: pass
        except _queue_mod.Empty: pass
        except: pass

threading.Thread(target=_notify_worker, daemon=True, name="NotifyWorker").start()

def _notify(msg: str):
    now = datetime.now().strftime("%H:%M:%S")
    full_msg = f"[BOT {now}] {msg}"
    try: _notify_queue.put_nowait(full_msg)
    except _queue_mod.Full: pass
    try: print(f"{Fore.LIGHTMAGENTA_EX}[NOTIFY] {full_msg}{Style.RESET_ALL}")
    except: pass

def send_discord_webhook(webhook_url, message, image_path=None):
    try:
        lines = message.split('\n')
        title = lines[0].replace('**', '').strip() if lines else "Target Found!"
        desc  = '\n'.join(lines[1:]).strip() if len(lines) > 1 else message
        embed   = {"title": title, "description": desc, "color": 5763719}
        payload = {"username": "LOG_VIEWER",
                   "avatar_url": "https://img5.pic.in.th/file/secure-sv1/IMG_540421bc6d8bfe3727bb.png",
                   "embeds": [embed]}
        if image_path and os.path.exists(image_path):
            fn = os.path.basename(image_path)
            embed["image"] = {"url": f"attachment://{fn}"}
            with open(image_path, "rb") as f:
                resp = requests.post(webhook_url, files={"file": (fn, f), "payload_json": (None, json.dumps(payload))})
        else:
            resp = requests.post(webhook_url, json=payload)
        return resp.status_code in [200, 204]
    except Exception as e: print(f"Error sending Discord: {e}"); return False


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
                _notify(f"❌ {serial} boot timeout"); return False
        except Exception as e: print(f"{Fore.RED}[REBOOT] error: {e}{Style.RESET_ALL}")
    _adb_run(serial, ["shell", "reboot"]); time.sleep(30)
    if _wait_device_ready(serial, max_wait=120):
        _notify(f"✅ {serial} reboot เสร็จ (fallback)"); return True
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
    t = threading.Thread(target=_watchdog_loop, args=(bot_func, dv, name, device_serial),
                         daemon=True, name=f"Watchdog-{name}")
    t.start(); return t

file_lock       = Lock()
processed_files = set()
clipboard_lock  = Lock()
WAIT_TOKEN      = "__WAIT__"
_queue_dirs_ready: set = set()

def _atomic_move(src: str, dst: str) -> bool:
    try: os.replace(src, dst); return True
    except OSError:
        try: shutil.move(src, dst); return True
        except: return False

def get_next_input_file(bot_num: int, spin: int = 20, spin_sleep: float = 0.05):
    process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
    key = f"bot{bot_num}"
    if key not in _queue_dirs_ready:
        os.makedirs(INPUT_DIR, exist_ok=True); os.makedirs(QUEUE_DIR, exist_ok=True)
        os.makedirs(process_dir, exist_ok=True); _queue_dirs_ready.add(key)
    for _ in range(spin):
        try: queue_files = sorted(f for f in os.listdir(QUEUE_DIR) if os.path.isfile(os.path.join(QUEUE_DIR, f)))
        except FileNotFoundError: queue_files = []
        for fname in queue_files:
            if _atomic_move(os.path.join(QUEUE_DIR, fname), os.path.join(process_dir, fname)):
                return os.path.join(process_dir, fname)
        try: input_files = sorted(f for f in os.listdir(INPUT_DIR) if os.path.isfile(os.path.join(INPUT_DIR, f)))
        except FileNotFoundError: input_files = []
        if not input_files: return None
        for fname in input_files:
            if _atomic_move(os.path.join(INPUT_DIR, fname), os.path.join(QUEUE_DIR, fname)): break
        else: return WAIT_TOKEN
        time.sleep(spin_sleep)
    return WAIT_TOKEN

def clear_all_stuck_files():
    moved = 0; dest_dir = os.path.join(OUTPUT_DIR, "login_fail")
    os.makedirs(dest_dir, exist_ok=True)
    if not os.path.exists(QUEUE_ROOT):
        print(f"{Fore.YELLOW}[CLEAR] ไม่พบโฟลเดอร์ {QUEUE_ROOT}{Style.RESET_ALL}"); return 0
    for item in os.listdir(QUEUE_ROOT):
        item_path = os.path.join(QUEUE_ROOT, item)
        if os.path.isdir(item_path) and item.startswith("bot"):
            for fname in os.listdir(item_path):
                src = os.path.join(item_path, fname)
                if os.path.isfile(src) and _atomic_move(src, os.path.join(dest_dir, fname)): moved += 1
    print(f"{Fore.GREEN}[CLEAR] ย้ายไฟล์ค้างไป outputID/login_fail: {moved} ไฟล์{Style.RESET_ALL}")
    return moved

_global_ocr_api = None

def get_ocr_api():
    global _global_ocr_api
    if _global_ocr_api is None:
        try: _global_ocr_api = tesserocr.PyTessBaseAPI(path=TESSDATA_PATH, lang='eng')
        except Exception as e:
            print(f"โหลด OCR API ไม่สำเร็จ: {e}")
            print(f"โปรดตรวจสอบให้แน่ใจว่ามีไฟล์ eng.traineddata อยู่ใน: {TESSDATA_PATH}")
            return None
    return _global_ocr_api

def normalize_ocr_name(s: str) -> str:
    if not s: return ""
    s = s.lower().replace("\n", " ").replace("\r", " ")
    s = re.sub(r"[^a-z\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()

def looks_like_name(s: str) -> bool:
    s = normalize_ocr_name(s)
    if not s: return False
    words = s.split()
    if len(words) < 2: return False
    if any(len(w) <= 2 for w in words): return False
    return all(len(w) < 14 for w in words)

def pick_best_name(ocr_texts):
    clean = [normalize_ocr_name(t) for t in ocr_texts if looks_like_name(normalize_ocr_name(t))]
    if not clean: return "", []
    best, _ = Counter(clean).most_common(1)[0]
    return best, clean

def normalize_ocr_namegear(s: str) -> str:
    if not s: return ""
    s = s.lower().replace("\n", " ").replace("\r", " ")
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()

def looks_like_namegear(s: str) -> bool:
    s = normalize_ocr_namegear(s)
    if not s: return False
    return len("".join(s.split())) >= 4

def pick_best_namegear(ocr_texts):
    clean = [normalize_ocr_namegear(t) for t in ocr_texts if looks_like_namegear(normalize_ocr_namegear(t))]
    if not clean: return "", []
    most_common = Counter(clean).most_common()
    sorted_names = sorted(most_common, key=lambda x: (x[1], len(x[0])), reverse=True)
    return sorted_names[0][0], clean

PSM_NAMES = {}
try: PSM_NAMES = {tesserocr.PSM.AUTO: "3 (Auto)"}
except: pass

def ocr_multiple_versions(cropped_bgr):
    try:
        from PIL import Image as PILImage
        api = get_ocr_api()
        if not api: return [], cropped_bgr, "", []
        detailed_results = []; texts_only = []
        img_resized = cv2.resize(cropped_bgr, None, fx=2.5, fy=2.5, interpolation=cv2.INTER_LANCZOS4)
        gray = cv2.cvtColor(img_resized, cv2.COLOR_BGR2GRAY); del img_resized
        thresholds = list(range(150, 201, 5))
        best_img_to_show = None; mid_th = thresholds[len(thresholds) // 2]
        for th_val in thresholds:
            _, thresh = cv2.threshold(gray, th_val, 255, cv2.THRESH_BINARY)
            thresh_inv = cv2.bitwise_not(thresh); del thresh
            if th_val == mid_th: best_img_to_show = thresh_inv.copy()
            rgb_img = cv2.cvtColor(thresh_inv, cv2.COLOR_GRAY2RGB); del thresh_inv
            pil_img = PILImage.fromarray(rgb_img); del rgb_img
            api.SetImage(pil_img)
            try:
                raw_text = api.GetUTF8Text().strip().replace("\n", " ").replace("\r", " ")
                detailed_results.append({'thresh': th_val, 'text': raw_text or None})
                if raw_text: texts_only.append(raw_text)
            except: pass
            finally: api.Clear(); pil_img.close(); del pil_img
        del gray
        best_name, _ = pick_best_name(texts_only)
        if not best_name and texts_only: best_name = normalize_ocr_name(texts_only[0])
        return detailed_results, best_img_to_show, best_name, texts_only
    except: return [], cropped_bgr, "", []

def ocr_multiple_versions_gear(cropped_bgr, psm_list=None, th_range=(162, 201, 3)):
    try:
        from PIL import Image as PILImage
        if psm_list is None:
            try: psm_list = [tesserocr.PSM.AUTO]
            except: psm_list = []
        api = get_ocr_api()
        if not api: return [], cropped_bgr, "", []
        detailed_results = []; texts_only = []
        img_resized = cv2.resize(cropped_bgr, None, fx=2.5, fy=2.5, interpolation=cv2.INTER_LANCZOS4)
        gray = cv2.cvtColor(img_resized, cv2.COLOR_BGR2GRAY); del img_resized
        start_th, end_th, step = th_range
        thresholds = list(range(start_th, end_th + 1, step))
        best_img_to_show = None; mid_th = thresholds[len(thresholds) // 2]
        for th_val in thresholds:
            _, thresh = cv2.threshold(gray, th_val, 255, cv2.THRESH_BINARY)
            thresh_inv = cv2.bitwise_not(thresh); del thresh
            if th_val == mid_th: best_img_to_show = thresh_inv.copy()
            rgb_img = cv2.cvtColor(thresh_inv, cv2.COLOR_GRAY2RGB); del thresh_inv
            pil_img = PILImage.fromarray(rgb_img); del rgb_img
            api.SetImage(pil_img)
            for psm in psm_list:
                try:
                    api.SetPageSegMode(psm)
                    raw_text = api.GetUTF8Text().strip().replace("\n", " ")
                    detailed_results.append({'thresh': th_val, 'text': raw_text or None})
                    if raw_text: texts_only.append(raw_text)
                except: pass
            api.Clear(); pil_img.close(); del pil_img
        del gray
        best_name, _ = pick_best_namegear(texts_only)
        if not best_name and texts_only: best_name = normalize_ocr_namegear(texts_only[0])
        return detailed_results, best_img_to_show, best_name, texts_only
    except: return [], cropped_bgr, "", []

def _ocr_number_from_crop(crop_bgr):
    """OCR ตัวเลขจาก crop ภาพ คืนค่า int หรือ -1 ถ้าไม่พบ"""
    try:
        from PIL import Image as PILImage
        api = get_ocr_api()
        if api is None or crop_bgr is None or crop_bgr.size == 0:
            return -1
        img_big = cv2.resize(crop_bgr, None, fx=3.0, fy=3.0, interpolation=cv2.INTER_LANCZOS4)
        gray    = cv2.cvtColor(img_big, cv2.COLOR_BGR2GRAY)
        for invert in (False, True):
            _, thresh = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
            if invert:
                thresh = cv2.bitwise_not(thresh)
            pil_img = PILImage.fromarray(cv2.cvtColor(thresh, cv2.COLOR_GRAY2RGB))
            api.SetImage(pil_img)
            api.SetVariable("tessedit_char_whitelist", "0123456789,")
            try: api.SetPageSegMode(tesserocr.PSM.SINGLE_LINE)
            except: pass
            raw = api.GetUTF8Text().strip().replace(",", "").replace(" ", "").replace("\n", "")
            api.Clear(); pil_img.close()
            if raw.isdigit():
                return int(raw)
        return -1
    except:
        return -1

def _ocr_uid_from_crop(crop_bgr):
    """OCR UID string จาก crop ภาพ — sweep threshold หลายค่า แล้วโหวต majority
    คืนค่า str (ยาว ≥ 8) ที่ปรากฏ ≥ 2 ครั้ง หรือ '' ถ้าไม่ผ่าน"""
    try:
        from PIL import Image as PILImage
        api = get_ocr_api()
        if api is None or crop_bgr is None or crop_bgr.size == 0:
            return ''
        img_big = cv2.resize(crop_bgr, None, fx=3.0, fy=3.0, interpolation=cv2.INTER_LANCZOS4)
        gray    = cv2.cvtColor(img_big, cv2.COLOR_BGR2GRAY)
        whitelist = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
        results = []
        for th_val in (100, 130, 150, 170, 190):
            for invert in (False, True):
                _, thresh = cv2.threshold(gray, th_val, 255, cv2.THRESH_BINARY)
                if invert:
                    thresh = cv2.bitwise_not(thresh)
                pil_img = PILImage.fromarray(cv2.cvtColor(thresh, cv2.COLOR_GRAY2RGB))
                api.SetImage(pil_img)
                api.SetVariable("tessedit_char_whitelist", whitelist)
                try: api.SetPageSegMode(tesserocr.PSM.SINGLE_LINE)
                except: pass
                raw = api.GetUTF8Text().strip().replace(" ", "").replace("\n", "")
                api.Clear(); pil_img.close()
                if len(raw) >= 8:
                    results.append(raw)
        if not results:
            return ''
        best, count = Counter(results).most_common(1)[0]
        return best if count >= 2 else ''
    except:
        return ''

# ─── Hero / Gear Scanner ───
_hero_files_cache: list = None
_hero_files_dir:   str  = None
_gear_files_cache: list = None
_gear_files_dir:   str  = None

def scan_heroes_from_screen(adb_img, threshold=0.8):
    global _hero_files_cache, _hero_files_dir
    found_heroes = []
    heroes_dir = os.path.join(_runtime_base_dir(), "bin", "pic", "HEROS")
    if not os.path.exists(heroes_dir): return found_heroes
    if _hero_files_cache is None or _hero_files_dir != heroes_dir:
        _hero_files_dir   = heroes_dir
        _hero_files_cache = [f for f in os.listdir(heroes_dir) if f.lower().endswith(('.png','.jpg','.jpeg','.bmp'))]
    for hero_file in _hero_files_cache:
        hero_path = os.path.join(heroes_dir, hero_file)
        if hero_path in _template_cache: template, _, _ = _template_cache[hero_path]
        else:
            template = cv2.imread(hero_path)
            if template is None: continue
            _template_cache_set(hero_path, (template, template.shape[0], template.shape[1]))
        result = cv2.matchTemplate(adb_img, template, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(result)
        if max_val >= threshold:
            hero_name = os.path.splitext(hero_file)[0]
            found_heroes.append(hero_name)
            print(f"{Fore.GREEN}★ [FOUND HERO] {hero_name}  Score:{max_val:.3f}  Pos:{max_loc}{Style.RESET_ALL}")
            break
    return found_heroes

def scan_gears_from_screen(adb_img, threshold=0.8):
    global _gear_files_cache, _gear_files_dir
    found_gears = []
    gear_dir = os.path.join(_runtime_base_dir(), "bin", "pic", "GEARS")
    if not os.path.exists(gear_dir): return found_gears
    if _gear_files_cache is None or _gear_files_dir != gear_dir:
        _gear_files_dir   = gear_dir
        _gear_files_cache = [f for f in os.listdir(gear_dir) if f.lower().endswith(('.png','.jpg','.jpeg','.bmp'))]
    for gear_file in _gear_files_cache:
        gear_path = os.path.join(gear_dir, gear_file)
        if gear_path in _template_cache: template, _, _ = _template_cache[gear_path]
        else:
            template = cv2.imread(gear_path)
            if template is None: continue
            _template_cache_set(gear_path, (template, template.shape[0], template.shape[1]))
        result = cv2.matchTemplate(adb_img, template, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(result)
        if max_val >= threshold:
            gear_name = os.path.splitext(gear_file)[0]
            found_gears.append(gear_name)
            print(f"{Fore.GREEN}★ [FOUND GEAR] {gear_name}  Score:{max_val:.3f}  Pos:{max_loc}{Style.RESET_ALL}")
            break
    return found_gears

def push_pref_to_emulator(dev_id, user_file, bot_num):
    temp_path = None; file_still_exists = True
    adb_path  = os.path.join(BASE_DIR, 'bin', 'adb', 'adb.exe')
    try:
        if not os.path.exists(adb_path):
            print(f"{Fore.RED}BOT {bot_num}: Critical Error - ADB not found at: {adb_path}{Style.RESET_ALL}")
            return False, True
        if not os.path.exists(user_file):
            file_still_exists = False; return False, file_still_exists
        process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
        temp_path   = os.path.join(process_dir, "_LINE_COCOS_PREF_KEY.xml")
        shutil.copy2(user_file, temp_path)
        subprocess.run([adb_path, "-s", dev_id, "push", temp_path, "/sdcard/temp_root_backup.xml"],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, startupinfo=_no_window())
        subprocess.run([adb_path, "-s", dev_id, "shell", "su -c",
                        "'cp /sdcard/temp_root_backup.xml /data/data/com.linecorp.LGRGS/shared_prefs/_LINE_COCOS_PREF_KEY.xml'"],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, startupinfo=_no_window())
        return True, file_still_exists
    except subprocess.CalledProcessError:
        print(f"{Fore.RED}BOT {bot_num}: ADB Command Failed (Check connection/Root permission){Style.RESET_ALL}")
        return False, file_still_exists
    except Exception as e:
        print(f"{Fore.RED}BOT {bot_num}: Error in push_pref: {e}{Style.RESET_ALL}")
        return False, file_still_exists
    finally:
        try:
            if temp_path and os.path.exists(temp_path): os.remove(temp_path)
        except: pass

class tooladb:
    """Helper class สำหรับ ADB actions"""

    def __init__(self, dv, label: str = None, log_color=None):
        self.dv         = dv
        self.img        = None
        self._serial    = getattr(dv, 'serial', str(dv))
        self._label     = label
        self._log_color = log_color

    def _log(self, msg: str, color=None):
        if not SHOWLOG_ACTION:
            return
        c = color or self._log_color or Fore.WHITE
        prefix = f"[{self._label}]" if self._label else ""
        print(f"{c}{prefix}[{self._serial}] {msg}{Style.RESET_ALL}")

    def _fname(self, path: str) -> str:
        return os.path.basename(path)

    def _tap(self, x, y, label: str = ""):
        t0 = time.perf_counter()
        self.dv.shell(f"input tap {x} {y}")
        ms     = (time.perf_counter() - t0) * 1000
        suffix = f"  [{self._fname(label)}]" if label else ""
        self._log(f"👆 tap  ({x}, {y}){suffix}  {ms:.0f} ms", Fore.YELLOW)

    def snap(self):
        t0       = time.perf_counter()
        self.img = get_screenshot(self.dv)
        ms       = (time.perf_counter() - t0) * 1000
        self._log(f"📷 snap  {ms:.0f} ms", Fore.CYAN)
        return self

    def found(self, img_path, threshold=0.88):
        result = len(ImgSearchADB(self.img, img_path, threshold)) > 0
        if result:
            self._log(f"🔍 found  ✔ {self._fname(img_path)}", Fore.GREEN)
        return result

    def found_any(self, *img_paths):
        for path in img_paths:
            if len(ImgSearchADB(self.img, path)) > 0:
                self._log(f"🔍 found_any  ✔ {self._fname(path)}", Fore.GREEN)
                return path
        return None

    def click(self, img_path, sleep=0.5, refresh=True):
        pos = ImgSearchADB(self.img, img_path)
        if pos:
            x, y = pos[0]
            self._tap(x, y, img_path)
            if sleep:   time.sleep(sleep)
            if refresh: self.snap()
            return True
        return False

    def tap(self, x, y, sleep=0.0, refresh=True):
        self._tap(x, y)
        if sleep:   time.sleep(sleep)
        if refresh: self.snap()

    def swipe(self, x1, y1, x2, y2, duration=300, refresh=True):
        t0 = time.perf_counter()
        self.dv.shell(f"input swipe {x1} {y1} {x2} {y2} {duration}")
        ms = (time.perf_counter() - t0) * 1000
        self._log(f"👉 swipe  ({x1},{y1}) → ({x2},{y2})  {duration}ms  [{ms:.0f} ms]", Fore.YELLOW)
        if refresh: self.snap()

    def key(self, keycode, refresh=False):
        _key_names = {3: "HOME", 4: "BACK", 66: "ENTER", 26: "POWER"}
        name = _key_names.get(keycode, str(keycode))
        t0   = time.perf_counter()
        self.dv.shell(f"input keyevent {keycode}")
        ms   = (time.perf_counter() - t0) * 1000
        self._log(f"⌨  key  {name}  {ms:.0f} ms", Fore.YELLOW)
        if refresh: self.snap()

    def text(self, msg):
        t0 = time.perf_counter()
        self.dv.shell(f"input text '{msg}'")
        ms = (time.perf_counter() - t0) * 1000
        self._log(f"⌨  text  '{msg}'  {ms:.0f} ms", Fore.YELLOW)

    def wait_for(self, img_path, timeout=10, interval=0.5, threshold=0.88):
        self._log(f"⏳ wait_for  {self._fname(img_path)}  (max {timeout}s)", Fore.CYAN)
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.snap()
            if len(ImgSearchADB(self.img, img_path, threshold)) > 0:
                self._log(f"⏳ wait_for  ✔ {self._fname(img_path)}", Fore.GREEN)
                return True
            time.sleep(interval)
        self._log(f"⏳ wait_for  ✘ timeout  {self._fname(img_path)}", Fore.RED)
        return False

    def wait_gone(self, img_path, timeout=10, interval=0.5):
        self._log(f"⏳ wait_gone  {self._fname(img_path)}  (max {timeout}s)", Fore.CYAN)
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.snap()
            if len(ImgSearchADB(self.img, img_path)) == 0:
                self._log(f"⏳ wait_gone  ✔ หายแล้ว  {self._fname(img_path)}", Fore.GREEN)
                return True
            time.sleep(interval)
        self._log(f"⏳ wait_gone  ✘ timeout  {self._fname(img_path)}", Fore.RED)
        return False

    def pos(self, img_path):
        result = ImgSearchADB(self.img, img_path)
        if result:
            self._log(f"📍 pos  {self._fname(img_path)}  → {result[0]}", Fore.CYAN)
            return result[0]
        return None

    def click_any(self, *img_paths, sleep=0.5, refresh=True):
        for path in img_paths:
            pos = ImgSearchADB(self.img, path)
            if pos:
                x, y = pos[0]
                self._tap(x, y, path)
                if sleep:   time.sleep(sleep)
                if refresh: self.snap()
                return path
        return None

    def click_all(self, *img_paths, sleep=0.5, refresh=True):
        clicked = []
        for path in img_paths:
            pos = ImgSearchADB(self.img, path)
            if pos:
                x, y = pos[0]
                self._tap(x, y, path)
                if sleep:   time.sleep(sleep)
                if refresh: self.snap()
                clicked.append(path)
        return clicked

    def click_all_found(self, *img_paths, sleep=0.5):
        for path in img_paths:
            pos = ImgSearchADB(self.img, path)
            if pos:
                x, y = pos[0]
                self._tap(x, y, path)
                if sleep: time.sleep(sleep)
                self.snap()

    def found_tap(self, img_path, x, y, sleep=0.5, refresh=True):
        if len(ImgSearchADB(self.img, img_path)) > 0:
            self._tap(x, y, img_path)
            if sleep:   time.sleep(sleep)
            if refresh: self.snap()
            return True
        return False

class checkretry():

    @staticmethod
    def _watchdog_core(dv, action_defs, label="WATCHDOG", log_color=Fore.WHITE):
        """Core watchdog loop shared by all check_retry_play variants.

        action_defs: list of tuples
            ('click', img_path)
            ('tap',   img_path, x, y)
            ('back',  img_path)
        """
        t = tooladb(dv, label=label, log_color=log_color)

        def _run(spec):
            kind = spec[0]
            if kind == 'click':
                return t.click(spec[1], sleep=0.5, refresh=False)
            if kind == 'tap':
                return t.found_tap(spec[1], spec[2], spec[3], sleep=0.5, refresh=False)
            if kind == 'back':
                if t.found(spec[1]):
                    t.key("KEYCODE_BACK")
                    time.sleep(0.5)
                    return True
                return False
            return False

        BLACK_SCREEN_CHECK = 'bin/pic/black.png'
        _force_stop_counter = 0
        _FORCE_STOP_INTERVAL = 300

        while True:
            try:
                _tick_gc()

                _force_stop_counter += 1
                if _force_stop_counter >= _FORCE_STOP_INTERVAL:
                    _force_stop_counter = 0
                    dv.shell("am force-stop com.android.gallery3d")
                    dv.shell("am force-stop com.android.vending")
                    dv.shell("am force-stop com.android.settings")
                    dv.shell("am force-stop com.mumu.store")
                    dv.shell("am force-stop com.speedsoftware.rootexplorer")
                    time.sleep(0.3)

                t.snap()

                if is_black_screen_fullmatch(t.img, BLACK_SCREEN_CHECK):
                    snapshot_img = t.img.copy()
                    time.sleep(random.uniform(20, 30))
                    t.snap()
                    if screenshots_are_identical(snapshot_img, t.img):
                        dv.shell("am force-stop com.linecorp.LGRGS")
                    del snapshot_img
                    continue

                action_taken = False
                for spec in action_defs:
                    time.sleep(0.05)          # CPU breathing between each template check
                    if _run(spec):
                        action_taken = True
                        break

                sleep_time = 0.5 if action_taken else random.uniform(15, 30)
                time.sleep(sleep_time)

            except Exception as e:
                time.sleep(5)


    _ACTIONS_REID = [
        ('click', 'bin/pic/accept2.png'),
        ('tap',   'bin/pic/unknow_error.png', 476, 356),
        ('tap',   'bin/pic/collection.png', 27, 27),
        ('tap',   'bin/pic/treasure.png', 27, 27),
        ('tap',   'bin/pic/endgame.png', 407, 358),
        ('tap',   'bin/pic/event_dice1.png', 42, 235),
        ('back',  'bin/pic/event_dice2.png'),
        ('back',  'bin/pic/event_spacetrain.png'),
        ('tap',   'bin/pic/purchase.png', 384, 492),
        ('tap',   'bin/pic/masterlevel.png', 477, 404),
        ('tap',   'bin/pic/bonus_ok2.png', 475, 468),
        ('click', 'bin/pic/retry.png'),
        ('tap',   'bin/pic/lose.png', 631, 454),
        ('click', 'bin/pic/X2.png'),
        ('click', 'bin/pic/play.png'),
        ('tap',   'bin/pic/shop.png', 27, 27),
        ('tap',   'bin/pic/moveto.png', 474, 362),
        ('tap',   'bin/pic/Puzzle.png', 744, 105),
        ('tap',   'bin/pic/belevel.png', 474, 360),
        ('back',  'bin/pic/apple3.png'),
        ('tap',   'bin/pic/CMS.png', 818, 37),
        ('click', 'bin/pic/allterm.png'),
        ('click', 'bin/pic/unless.png'),
        ('tap',   'bin/pic/Gold.png', 824, 48),
        ('tap',   'bin/pic/Gold2.png', 824, 48),
        ('tap',   'bin/pic/exit_note.png', 923, 35),
        ('tap',   'bin/pic/authfail.png', 474, 358),
        ('tap',   'bin/pic/bonus_ok.png', 475, 459),
        ('tap',   'bin/pic/sale.png', 821, 47),
        ('click', 'bin/pic/accept.png'),
        ('tap',   'bin/pic/Puzzleok.png', 477, 431),
    ]

    _ACTIONS_NORMAL = [
        ('tap',   'bin/pic/unknow_error.png', 476, 356),
        ('tap',   'bin/pic/event_raid1.png', 175, 134),
        ('tap',   'bin/pic/event_raid3.png', 685, 378),
        ('tap',   'bin/pic/event_raid5.png', 755, 224),
        ('tap',   'bin/pic/event_raid7.png', 30, 25),
        ('click', 'bin/pic/event_raid2.png'),
        ('click', 'bin/pic/event_raid4.png'),
        ('click', 'bin/pic/event_raid6.png'),
        ('tap',   'bin/pic/bingo01.png', 39, 163),
        ('click', 'bin/pic/accept2.png'),
        ('click', 'bin/pic/r11.png'),
        ('click', 'bin/pic/event_space1.png'),
        ('back',  'bin/pic/event_space2.png'),
        ('tap',   'bin/pic/comeback.png', 841, 47),
        ('tap',   'bin/pic/endgame.png', 407, 358),
        ('tap',   'bin/pic/event_dice11.png', 42, 158),
        ('tap',   'bin/pic/event_dice1.png', 42, 235),
        ('back',  'bin/pic/event_dice2.png'),
        ('back',  'bin/pic/event_spacetrain.png'),
        ('click', 'bin/pic/r4.png'),
        ('click', 'bin/pic/special_stage.png'),
        ('back',  'bin/pic/special_stage1.png'),
        ('back',  'bin/pic/special_stage2.png'),
        ('tap',   'bin/pic/r1.png', 322, 454),
        ('tap',   'bin/pic/r2.png', 625, 460),
        ('tap',   'bin/pic/r3.png', 673, 475),
        ('tap',   'bin/pic/r5.png', 764, 473),
        ('tap',   'bin/pic/r6.png', 321, 435),
        ('tap',   'bin/pic/r7.png', 746, 109),
        ('tap',   'bin/pic/r8.png', 740, 123),
        ('tap',   'bin/pic/r10.png', 879, 491),
        ('click', 'bin/pic/r9.png'),
        ('tap',   'bin/pic/collection.png', 27, 27),
        ('tap',   'bin/pic/endgame.png', 407, 358),
        ('tap',   'bin/pic/event_dice1.png', 42, 235),
        ('back',  'bin/pic/event_dice2.png'),
        ('back',  'bin/pic/event_spacetrain.png'),
        ('tap',   'bin/pic/labskip.png', 875, 488),
        ('tap',   'bin/pic/collection.png', 27, 27),
        ('tap',   'bin/pic/endgame.png', 407, 358),
        ('tap',   'bin/pic/event_dice1.png', 42, 235),
        ('back',  'bin/pic/event_dice2.png'),
        ('back',  'bin/pic/event_spacetrain.png'),
        ('tap',   'bin/pic/purchase.png', 384, 492),
        ('tap',   'bin/pic/masterlevel.png', 477, 404),
        ('tap',   'bin/pic/bonus_ok2.png', 475, 468),
        ('tap',   'bin/pic/Puzzleok.png', 477, 431),
        ('click', 'bin/pic/retry.png'),
        ('tap',   'bin/pic/lose.png', 631, 454),
        ('click', 'bin/pic/X2.png'),
        ('click', 'bin/pic/play.png'),
        ('tap',   'bin/pic/shop.png', 27, 27),
        ('tap',   'bin/pic/level!.png', 509, 132),
        ('back',  'bin/pic/apple3.png'),
        ('click', 'bin/pic/allterm.png'),
        ('click', 'bin/pic/unless.png'),
        ('tap',   'bin/pic/Gold.png', 824, 48),
        ('tap',   'bin/pic/Gold2.png', 824, 48),
        ('tap',   'bin/pic/main.png', 29, 25),
        ('tap',   'bin/pic/exit_note.png', 923, 35),
        ('tap',   'bin/pic/authfail.png', 474, 358),
        ('tap',   'bin/pic/bonus_ok.png', 475, 459),
        ('tap',   'bin/pic/bingo01.png', 41, 235),
        ('back',  'bin/pic/bingo02.png'),
        ('tap',   'bin/pic/infinitower.png', 41, 235),
        ('tap',   'bin/pic/sale.png', 821, 47),
        ('tap',   'bin/pic/joinguild.png', 649, 146),
        ('back',  'bin/pic/joinguild2.png'),
        ('click', 'bin/pic/accept.png'),
        ('tap',   'bin/pic/event_wheel.png', 29, 25),
        ('tap',   'bin/pic/swapshop1.png', 677, 158),
        ('tap',   'bin/pic/swapshop2.png', 677, 158),
    ]

    _ACTIONS_2 = [
        ('tap',   'bin/pic/unknow_error.png', 476, 356),
        ('tap',   'bin/pic/event_raid1.png', 175, 134),
        ('tap',   'bin/pic/event_raid3.png', 685, 378),
        ('tap',   'bin/pic/event_raid5.png', 755, 224),
        ('tap',   'bin/pic/event_raid7.png', 30, 25),
        ('click', 'bin/pic/event_raid2.png'),
        ('click', 'bin/pic/event_raid4.png'),
        ('click', 'bin/pic/event_raid6.png'),
        ('tap',   'bin/pic/bingo01.png', 39, 163),
        ('click', 'bin/pic/accept2.png'),
        ('click', 'bin/pic/r11.png'),
        ('back',  'bin/pic/event_space2.png'),
        ('tap',   'bin/pic/comeback.png', 841, 47),
        ('tap',   'bin/pic/endgame.png', 407, 358),
        ('tap',   'bin/pic/event_dice11.png', 42, 158),
        ('tap',   'bin/pic/event_dice1.png', 42, 235),
        ('back',  'bin/pic/event_dice2.png'),
        ('back',  'bin/pic/event_spacetrain.png'),
        ('click', 'bin/pic/r4.png'),
        ('click', 'bin/pic/special_stage.png'),
        ('back',  'bin/pic/special_stage1.png'),
        ('back',  'bin/pic/special_stage2.png'),
        ('tap',   'bin/pic/r1.png', 322, 454),
        ('tap',   'bin/pic/r2.png', 625, 460),
        ('tap',   'bin/pic/r3.png', 673, 475),
        ('tap',   'bin/pic/r5.png', 764, 473),
        ('tap',   'bin/pic/r6.png', 321, 435),
        ('tap',   'bin/pic/r7.png', 746, 109),
        ('tap',   'bin/pic/r8.png', 740, 123),
        ('click', 'bin/pic/r9.png'),
        ('tap',   'bin/pic/r10.png', 879, 491),
        ('tap',   'bin/pic/collection.png', 27, 27),
        ('tap',   'bin/pic/endgame.png', 407, 358),
        ('tap',   'bin/pic/event_dice1.png', 42, 235),
        ('back',  'bin/pic/event_dice2.png'),
        ('back',  'bin/pic/event_spacetrain.png'),
        ('tap',   'bin/pic/labskip.png', 875, 488),
        ('tap',   'bin/pic/purchase.png', 384, 492),
        ('tap',   'bin/pic/masterlevel.png', 477, 404),
        ('tap',   'bin/pic/bonus_ok2.png', 475, 468),
        ('tap',   'bin/pic/Puzzleok.png', 477, 431),
        ('click', 'bin/pic/retry.png'),
        ('tap',   'bin/pic/lose.png', 631, 454),
        ('click', 'bin/pic/X2.png'),
        ('click', 'bin/pic/play.png'),
        ('tap',   'bin/pic/shop.png', 27, 27),
        ('tap',   'bin/pic/level!.png', 509, 132),
        ('back',  'bin/pic/apple3.png'),
        ('click', 'bin/pic/allterm.png'),
        ('click', 'bin/pic/unless.png'),
        ('tap',   'bin/pic/Gold.png', 824, 48),
        ('tap',   'bin/pic/Gold2.png', 824, 48),
        ('tap',   'bin/pic/exit_note.png', 923, 35),
        ('tap',   'bin/pic/authfail.png', 474, 358),
        ('tap',   'bin/pic/bonus_ok.png', 475, 459),
        ('tap',   'bin/pic/bingo01.png', 41, 235),
        ('back',  'bin/pic/bingo02.png'),
        ('tap',   'bin/pic/infinitower.png', 41, 235),
        ('tap',   'bin/pic/sale.png', 821, 47),
        ('tap',   'bin/pic/joinguild.png', 649, 146),
        ('back',  'bin/pic/joinguild2.png'),
        ('click', 'bin/pic/accept.png'),
        ('tap',   'bin/pic/event_wheel.png', 29, 25),
        ('tap',   'bin/pic/swapshop1.png', 677, 158),
        ('tap',   'bin/pic/swapshop2.png', 677, 158),
    ]

    # ── public entry points (names preserved for getattr dispatch) ────────────

    def check_retry_play_REID(dv):
        checkretry._watchdog_core(dv, checkretry._ACTIONS_REID,
                                  label="RETRY-REID", log_color=Fore.MAGENTA)

    def check_retry_play(dv):
        checkretry._watchdog_core(dv, checkretry._ACTIONS_NORMAL,
                                  label="RETRY", log_color=Fore.LIGHTBLUE_EX)

    def check_retry_play2(dv):
        checkretry._watchdog_core(dv, checkretry._ACTIONS_2)

class adb():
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

            if os.path.exists(dest_path):
                name, ext = os.path.splitext(base_name)
                ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
                dest_path = os.path.join(dest_folder, f"{name}_{ts}{ext}")

            # ย้ายแบบ atomic/fallback
            if not _atomic_move(src_path, dest_path):
                raise RuntimeError("move failed")

        except Exception as e:
            print(f"{Fore.RED}✗ Error moving file: {e}{Style.RESET_ALL}")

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

        for filename in os.listdir(process_dir):
            file_path = os.path.join(process_dir, filename)
            if os.path.isfile(file_path):
                self.safe_move_file(file_path, login_fail_dir)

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

    def _save_result_and_notify(self, next_file, hero_names, success_images, bot_num, devicsX, config):
        hero_name_str = "_".join(hero_names) if hero_names else ""
        open_logscan  = config.getboolean('SETTINGS', 'log_scan', fallback=True)
        success_log   = config.getboolean('SETTINGS', 'log_succes', fallback=True)
        webhook_url   = config.get('link', 'discord_webhook', fallback='0').strip()

        final_path = None
        try:
            found_dir = os.path.join(OUTPUT_DIR, "found_hero" if hero_name_str else "no_hero")
            os.makedirs(found_dir, exist_ok=True)

            if os.path.exists(next_file):
                original_name        = os.path.basename(next_file)
                filename_no_ext, ext = os.path.splitext(original_name)
                base_new_name        = f"{hero_name_str}_{filename_no_ext}{ext}" if hero_name_str else original_name
                final_path           = os.path.join(found_dir, base_new_name)

                if os.path.exists(final_path):
                    ts         = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
                    name_part, ext_part = os.path.splitext(base_new_name)
                    final_path = os.path.join(found_dir, f"{name_part}_{ts}{ext_part}")

                shutil.move(next_file, final_path)

                if 'processed_files' in globals() and original_name in processed_files:
                    processed_files.discard(original_name)

                if success_log and hero_name_str:
                    print(f"{Fore.GREEN}✓ BOT {bot_num} Saved: {hero_name_str} -> {os.path.basename(final_path)}{Style.RESET_ALL}")
                elif open_logscan and not hero_name_str:
                    print(f"{Fore.YELLOW}✓ BOT {bot_num} Saved: No Hero -> {os.path.basename(final_path)}{Style.RESET_ALL}")

        except Exception as e:
            print(f"{Fore.RED}✗ Error saving file: {e}{Style.RESET_ALL}")

        if webhook_url not in ('0', '') and hero_names and final_path:
            try:
                header_msg = (
                    f"🏆 **[BOT {bot_num}] MISSION COMPLETE!**\n"
                    f"👤 **Hero Found:** `{' , '.join(hero_names)}`\n"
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

    def _save_gear_result_and_notify_gear(self, next_file, gear_names, success_images, bot_num, devicsX, config):
        gear_name_str = "_".join(gear_names) if gear_names else ""
        open_logscan  = config.getboolean('SETTINGS', 'log_scan', fallback=True)
        webhook_url   = config.get('link', 'discord_webhook', fallback='0').strip()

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

        if webhook_url not in ('0', '') and gear_names and final_path:
            try:
                header_msg = (
                    f"🖼️ **บอทสแกนชื่อของใหม่ของดี**\n"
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
                if t.found('bin/pic/sale.png'):dv.shell("am force-stop com.linecorp.LGRGS")
                if t.found('bin/pic/failterm.png'):dv.shell("am force-stop com.linecorp.LGRGS")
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

                time.sleep(DELAY_BOT)

            except Exception as e:
                print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                time.sleep(1)
                continue
        return False  # timeout

    def autostart2(self, devicsX, bot_num):

        client = AdbClient()
        dv = client.device(devicsX)
        if not dv:
            return

        t = tooladb(dv)
        #mainloop

        while globals().get(f'sw_emu{bot_num}', False):
            restart = False
            dv.shell("am force-stop com.linecorp.LGRGS")
            time.sleep(1)
            dv.shell("su -c 'rm -r /data/data/com.linecorp.LGRGS/shared_prefs'")
            time.sleep(3)

            count_loop = 0
            while count_loop < 80 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()

                    if t.found('bin/pic/icongame.png'):dv.shell("monkey -p com.linecorp.LGRGS -c android.intent.category.LAUNCHER 1")

                    if t.found('bin/pic/apple.png'):
                        dv.shell("am force-stop com.linecorp.LGRGS")
                        return
                    
                    time.sleep(DELAY_BOT)

                except Exception as e:
                    print(f"Loop Error: {e}")
                    time.sleep(1)
            if count_loop >= 80:
                continue
            dv.shell("am force-stop com.linecorp.LGRGS")

    def take_item_gbox(self, t, dv, bot_num, max_loop=100):
        """
            รัน login flow คืน True=สำเร็จ, False=timeout, 'restart'=auth fail
        
            box_main = self.take_item_gbox(t, dv, bot_num, max_loop=100)
            if not box_main:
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

                time.sleep(DELAY_BOT) 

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

                time.sleep(DELAY_BOT)

            except Exception as e:
                print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                time.sleep(1)
                continue

        if count_loop >= max_loop:
            return False

        return True

    def checkRuby_Tricket(self, devicsX, bot_num):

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
            config = _read_config_cached()
            gachaselect = config.getint('SETTINGS', 'gachaselect')
            count_random = int(config.get('SETTINGS', 'count_random', fallback=1))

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

            box_main = self.take_item_gbox(t, dv, bot_num, max_loop=100)
            if not box_main:
                self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))
                self.autostart2(devicsX, bot_num)
                continue

            # Stage 4: ไปหน้ากาชา
            count_loop = 0
            while count_loop < 150 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    t.click("bin/pic/okgem.png")
                    t.found_tap('bin/pic/mainstate.png',664,142)
                    t.found_tap('bin/pic/gbox3.png',475,360)
                    t.found_tap('bin/pic/gbox4.png',475,360)
                    t.found_tap('bin/pic/gbox6.png',803,35)
                    if t.found('bin/pic/gacha2.png'):break

                    time.sleep(DELAY_BOT)       
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    time.sleep(1)
                    continue

            time.sleep(2.5)
            t.snap()
            t.click('bin/pic/okgem.png')

            #Stage 5: เช็ค ruby and tricket and save in array
            count_loop = 0
            ruby_val    = -1
            tricket_val = -1
            while count_loop < 150 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.img is None:
                        time.sleep(DELAY_BOT)
                        continue

                    crop_ruby    = t.img[15:41, 423:479]
                    crop_tricket = t.img[16:41, 558:616]

                    ruby_val    = _ocr_number_from_crop(crop_ruby)
                    tricket_val = _ocr_number_from_crop(crop_tricket)

                    print(f"{Fore.CYAN}[BOT {bot_num}] Ruby: {ruby_val}  Tricket: {tricket_val}{Style.RESET_ALL}")
                    if ruby_val >= 0 and tricket_val >= 0:
                        break

                    time.sleep(DELAY_BOT)
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    time.sleep(1)
                    continue

            if ruby_val >= 0 and tricket_val >= 0:
                if next_file and os.path.exists(next_file):
                    try:
                        original_name        = os.path.basename(next_file)
                        base_name            = re.sub(r'^(Tk\d+_Rb\d+_)+', '', original_name)
                        new_name             = f"Tk{tricket_val}_Rb{ruby_val}_{base_name}"
                        final_path           = os.path.join(OUTPUT_DIR, new_name)
                        if os.path.exists(final_path):
                            ts         = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
                            name_part, ext_part = os.path.splitext(new_name)
                            final_path = os.path.join(OUTPUT_DIR, f"{name_part}_{ts}{ext_part}")
                        shutil.move(next_file, final_path)
                        print(f"{Fore.GREEN}[BOT {bot_num}] ✓ Tk{tricket_val} Rb{ruby_val} → {os.path.basename(final_path)}{Style.RESET_ALL}")
                    except Exception as e:
                        print(f"{Fore.RED}[BOT {bot_num}] Error saving file: {e}{Style.RESET_ALL}")
            else:
                print(f"{Fore.YELLOW}[BOT {bot_num}] ⚠ Scan Ruby/Tricket ล้มเหลว → login_fail{Style.RESET_ALL}")
                if next_file and os.path.exists(next_file):
                    self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))

    def change_uid(self, devicsX, bot_num):

        process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
        os.makedirs(process_dir, exist_ok=True)
                        
        client = AdbClient()
        dv = client.device(devicsX)
        if not dv:
            return
        
        # สร้าง Thread สำหรับตรวจสอบ Retry/Play
        retry_play_thread = start_bot_watchdog(checkretry.check_retry_play, dv, name="BOT")  # [PATCH] watchdog
        #loop bot reid
        t = tooladb(dv)
        adb().autostart2(devicsX, bot_num)


        # Stage 1: # ย้ายไฟล์จาก backup 
        stop_program = 0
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
            restart = False
            process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
            login_fail_dir = os.path.join(OUTPUT_DIR, "login_fail")
            os.makedirs(login_fail_dir, exist_ok=True)

            dv.shell("am force-stop com.linecorp.LGRGS")
            time.sleep(1)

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

            count_loop = 0
            captured_game_name = None
            while count_loop < 150 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    t.click('bin/pic/settings.png')
                    t.click('bin/pic/settings2.png')

                    if t.found('bin/pic/settings3.png'):
                        crop_uid = t.img[235:289, 394:657]
                        uid_text = _ocr_uid_from_crop(crop_uid)
                        print(f"{Fore.CYAN}[BOT {bot_num}] UID: {uid_text}{Style.RESET_ALL}")
                        if uid_text:
                            captured_game_name = uid_text
                            break

                    time.sleep(DELAY_BOT)

                except Exception as e:
                    print(f"[BOT {bot_num}] Error: {str(e)}")
                    globals()[f'sw_emu{bot_num}'] = False
                    return


            if captured_game_name:
                found_dir = os.path.join(OUTPUT_DIR, "UID_success")
            else:
                found_dir = os.path.join(OUTPUT_DIR, "UID_fail")

            source_file = next_file
            original_name = os.path.basename(source_file)
            filename_only, ext = os.path.splitext(original_name)

            if captured_game_name:
                safe_game_name = "".join([c for c in captured_game_name if c.isalnum() or c in (' ', '_', '-')]).strip()
                hero_name_str = "_".join(safe_game_name.split())
                new_filename = f"{hero_name_str}_{filename_only}{ext}"
                
                temp_rename_path = os.path.join(os.path.dirname(source_file), new_filename)
                try:
                    if os.path.exists(source_file):
                        os.rename(source_file, temp_rename_path)
                        self.safe_move_file(temp_rename_path, found_dir)
                except Exception as e:
                    print(f"Rename Error: {e}")
                    self.safe_move_file(source_file, found_dir)
                    
            else:
                self.safe_move_file(source_file, found_dir)


class BotManager:
    def __init__(self):
        self.active_devices  = {}
        self.bot_status      = {}
        self.bot_procs       = {}
        self.bot_modes       = {}
        self.bot_start_times = {}   # idx → time.time() เมื่อ start
        self.logs            = deque(maxlen=200)
        self.load_history_log()

    def log(self, msg):
        ts        = datetime.now().strftime("%H:%M:%S")
        log_entry = f"[{ts}] {msg}"
        self.logs.appendleft(log_entry)  # deque(maxlen=200) — O(1)
        print(msg)  # GuiLogRedirector จะจับและใส่ BE timestamp + บันทึกไฟล์
        try:
            with open(HISTORY_LOG_PATH, 'a', encoding='utf-8') as f:
                f.write(f"{datetime.now().strftime('%Y-%m-%d')} {log_entry}\n")
        except: pass

    def load_history_log(self):
        if os.path.exists(HISTORY_LOG_PATH):
            try:
                with open(HISTORY_LOG_PATH, 'r', encoding='utf-8') as f:
                    lines     = f.readlines()
                    self.logs = deque(
                        [line.strip() for line in lines[-50:]][::-1], maxlen=200)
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
        proc   = mp.Process(target=run_bot_process, args=(serial, idx, mode, _log_queue),
                            name=f"BOT_{idx}")
        proc.daemon = True
        proc.start()
        self.bot_procs[idx]       = proc
        self.bot_status[idx]      = 1
        self.bot_modes[idx]       = mode
        self.bot_start_times[idx] = time.time()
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
            self.bot_start_times.pop(idx, None)
            self.log(f"Stopped Bot #{idx}")
        return True, "Stopped"

    def start_process_monitor(self):
        def _monitor():
            while True:
                time.sleep(10)
                for idx, proc in list(self.bot_procs.items()):
                    if self.bot_status.get(idx) != 1:
                        continue
                    if proc and proc.is_alive():
                        continue
                    mode   = self.bot_modes.get(idx)
                    serial = self.active_devices.get(idx, "?")
                    if not mode:
                        self.bot_status[idx] = 0
                        continue
                    if proc and proc.exitcode == 0:
                        self.bot_status[idx] = 0
                        self.bot_modes.pop(idx, None)
                        print(f"{Fore.GREEN}[MONITOR] BOT {idx} ({serial}) จบปกติ → ไม่ restart{Style.RESET_ALL}")
                        continue
                    print(f"{Fore.YELLOW}[MONITOR] BOT {idx} ({serial}) หยุด → restart ใน 5s...{Style.RESET_ALL}")
                    self.log(f"[MONITOR] Bot #{idx} died → restarting")
                    time.sleep(5)
                    if self.bot_status.get(idx) == 1 and idx in self.active_devices:
                        self.bot_status[idx] = 0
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
            response = requests.get(INTERNAL_SERVER_URL, timeout=3.0)
            if response.status_code == 200:
                for d in response.json().get('devices', []):
                    try:
                        idx  = int(d.get('index'))
                        addr = d.get('address')
                        if addr:
                            found[idx] = addr
                    except (TypeError, ValueError):
                        continue
        except Exception:
            return
        self.active_devices = found
        for idx in list(self.bot_procs.keys()):
            if self.bot_procs[idx] and not self.bot_procs[idx].is_alive():
                if self.bot_status.get(idx) == 1:
                    self.bot_status[idx] = 0
                    self.bot_modes.pop(idx, None)

    def get_status_json(self):
        self.scan_devices()
        data           = []
        sorted_indices = sorted(self.active_devices.keys())
        for idx in sorted_indices:
            status = self.bot_status.get(idx, 0)
            if status == 1 and idx in self.bot_procs:
                if self.bot_procs[idx] is None or not self.bot_procs[idx].is_alive():
                    status = 0
                    self.bot_status[idx] = 0
                    self.bot_modes.pop(idx, None)
            start_t = self.bot_start_times.get(idx)
            uptime  = int(time.time() - start_t) if (status == 1 and start_t) else 0
            data.append({
                "index":  idx,
                "serial": self.active_devices[idx],
                "status": status,
                "mode":   self.bot_modes.get(idx, ""),
                "uptime": uptime,
            })
        return data

manager = BotManager()
manager.start_process_monitor()

def run_internal_adb_server():
    """Server Process สำหรับ scan ADB devices — รันใน mp.Process แยก"""
    if not HAS_SERVER_DEPS:
        return

    _srv_port = globals().get('SERVER_PORT', 8000)

    class ADBManager:
        def __init__(self):
            if getattr(sys, 'frozen', False):
                self.SCRIPT_DIR = os.path.dirname(sys.executable)
            else:
                self.SCRIPT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            self.ADB_PATH = os.path.join(self.SCRIPT_DIR, "bin", "adb", "adb.exe")
            if not os.path.exists(self.ADB_PATH):
                self.ADB_PATH = "adb"
            self.connected_devices: Set[str] = set()
            self.range_low         = range(7500, 7751)
            self.range_high        = range(16000, 19001)
            self.standard_base     = 16384
            self.restart_adb_server()

        def restart_adb_server(self):
            try:
                si = None
                if os.name == 'nt':
                    si = subprocess.STARTUPINFO()
                    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                subprocess.run([self.ADB_PATH, "kill-server"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               timeout=5, startupinfo=si)
                subprocess.run([self.ADB_PATH, "start-server"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               timeout=10, startupinfo=si)
            except: pass

        def get_index_from_port(self, port: int) -> int:
            if port >= self.standard_base:
                diff = port - self.standard_base
                if diff % 32 == 0:
                    return diff // 32
            return 90000 + port

        def is_target_port(self, port: int) -> bool:
            if port in (7555, 5555): return False
            return port in self.range_high or port in self.range_low

        async def _async_connect(self, addr):
            try:
                loop = asyncio.get_event_loop()
                si = None
                if os.name == 'nt':
                    si = subprocess.STARTUPINFO()
                    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                await loop.run_in_executor(None, lambda: subprocess.run(
                    [self.ADB_PATH, "connect", addr],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    timeout=2, startupinfo=si))
            except: pass

        def _adb_sync(self, *args):
            try:
                si = None
                if os.name == 'nt':
                    si = subprocess.STARTUPINFO()
                    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                return subprocess.run([self.ADB_PATH, *args],
                                      capture_output=True, text=True, shell=False,
                                      timeout=3, startupinfo=si)
            except: return None

        def get_listening_ports(self) -> List[int]:
            found = []
            try:
                si = None
                if os.name == 'nt':
                    si = subprocess.STARTUPINFO()
                    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                out = subprocess.check_output("netstat -an -p tcp", shell=True,
                                              text=True, startupinfo=si)
                for line in out.splitlines():
                    if "LISTENING" in line.upper() and "127.0.0.1" in line:
                        for part in line.split():
                            if part.startswith("127.0.0.1:"):
                                try:
                                    p = int(part.split(':')[1])
                                    if self.is_target_port(p):
                                        found.append(p)
                                except ValueError: pass
            except: return []
            return list(set(found))

        def get_online_devices(self) -> List[str]:
            res = self._adb_sync("devices")
            if not res: return []
            online = []
            for line in res.stdout.splitlines():
                parts = line.split()
                if len(parts) >= 2 and parts[1] == 'device':
                    if "127.0.0.1" in parts[0] and "7555" not in parts[0]:
                        online.append(parts[0])
            return online

        async def update_cycle(self):
            target_ports = self.get_listening_ports()
            tasks = []
            for port in target_ports:
                addr = f"127.0.0.1:{port}"
                if addr not in self.connected_devices:
                    tasks.append(self._async_connect(addr))
            if tasks:
                await asyncio.gather(*tasks)
            loop = asyncio.get_event_loop()
            online = await loop.run_in_executor(None, self.get_online_devices)
            self.connected_devices = set(online)

    _app         = FastAPI(title="ADB Monitor")
    _adb_manager = ADBManager()

    @_app.on_event("startup")
    async def _startup():
        asyncio.create_task(_scanner())

    async def _scanner():
        while True:
            try:
                await _adb_manager.update_cycle()
            except Exception: pass
            await asyncio.sleep(10)

    @_app.get("/devices")
    def _get_devices():
        known, unknown = [], []
        for addr in _adb_manager.connected_devices:
            try:
                port = int(addr.split(':')[1])
                if port == 7555: continue
                index = _adb_manager.get_index_from_port(port)
                item = {"address": addr, "raw_index": index, "raw_port": port, "status": "online"}
                (known if index < 90000 else unknown).append(item)
            except: pass
        known.sort(key=lambda x: x['raw_index'])
        unknown.sort(key=lambda x: x['raw_port'])
        cur = known[-1]['raw_index'] if known else -1
        final = []
        for d in known:
            d['index'] = d['raw_index']
            d['type']  = 'standard'
            final.append(d)
        for d in unknown:
            cur += 1
            d['index'] = cur
            d['type']  = 'auto-assigned'
            final.append(d)
        return {"total": len(final), "devices": final}

    uvicorn.run(_app, host="127.0.0.1", port=_srv_port, log_level="error", log_config=None)

def _disable_quick_edit():
    try:
        kernel32 = ctypes.windll.kernel32
        handle   = kernel32.GetStdHandle(-10)
        mode     = ctypes.wintypes.DWORD()
        kernel32.GetConsoleMode(handle, ctypes.byref(mode))
        new_mode = mode.value & ~0x0040 & ~0x0020
        kernel32.SetConsoleMode(handle, new_mode)
    except Exception:
        pass

def run_subtool(script_name: str):
    script_path = os.path.join(BASE_DIR, script_name)
    if not os.path.exists(script_path):
        print(f"{Fore.RED}[!] ไม่พบไฟล์: {script_path}{Style.RESET_ALL}")
        return
    try:
        if os.name == 'nt':
            proc = subprocess.Popen([sys.executable, script_path],
                                    creationflags=subprocess.CREATE_NEW_CONSOLE)
            proc.wait()
        else:
            result = subprocess.run([sys.executable, script_path], check=False)
    except KeyboardInterrupt:
        print(f"{Fore.YELLOW}[!] Subtool launch cancelled{Style.RESET_ALL}")
    except Exception as e:
        print(f"{Fore.RED}[!] Error: {e}{Style.RESET_ALL}")
        traceback.print_exc()

_MODE_NAMES: Dict[str, tuple] = {
    "bot_re_gen":                      ("รีไอดี & สร้าง ⬆️",                  "ReID & Create ⬆️"),
    "bot_gen2":                        ("สร้างไอดีเร็ว",                        "Fast Create ID"),
    "loginfast":                       ("ล็อคอินไว",                            "Fast Login"),
    "login_Mshop":                     ("แลกตั๋วแต้มเขียว",                     "Exchange Green Points"),
    "login_to_stop":                   ("ตัวช่วยล็อคอิน",                       "Login Helper"),
    "login_take":                      ("ล็อคอินรับของจดหมาย",                  "Login Get Mail"),
    "login_takepass":                  ("ล็อคอินรับของในพาส",                   "Login Get Pass"),
    "login_7day":                      ("ล็อคอินรับของใน 7day",                 "Login Get 7day"),
    "login_fast_pic":                  ("ล็อคอินส่งภาพไปดิส 📸",               "Login Send Pic 📸"),
    "autostart2":                      ("Autosetup mumu",                        "Autosetup mumu"),
    "login_to_random":                 ("สุ่มตัวทั่วไป ⬆️",                     "Random General ⬆️"),
    "login_random_7day":               ("สุ่มตัว & รับตั๋วใน 7Days ⬆️",         "Random & 7Days ⬆️"),
    "login_random_Count":              ("สุ่มตัวตามจำนวนรอบ ⬆️",               "Random by Count ⬆️"),
    "login_random_count_oneRanger":    ("สุ่มตัว & เจอ 1 ตัวหยุด ⬆️",          "Random 1-Stop ⬆️"),
    "login_to_random_Mshop_count":     ("แลกแต้มเขียว + สุ่มตัวตามที่ตั้ง ⬆️", "Green+Random ⬆️"),
    "Login_GearRandom_normal":         ("สุ่มเกียร์ธรรมดา",                    "Gear Random"),
    "login_randomGear_takepass":       ("พาสแล้วสุ่มเกียร์",                    "Pass+Gear Random"),
    "login_randomGear_takepass_Count": ("พาสสุ่มเกียร์ & ตามจำนวน",             "Pass+Gear Count"),
    "Login_GearRandom_Count":          ("สุ่มเกียร์ตามจำนวน",                   "Gear Random Count"),
    "Login_GearRandom_Count_200R":     ("สุ่มเกียร์ 200 บี้ & ตามจำนวน",        "Gear 200R Count"),
    "loginR_play30_100_150":           ("เล่น 30 100 150",                       "Play 30 100 150"),
    "change_uid":                      ("เพิ่ม UID ลงในไฟล์",                   "Add UID to File"),
}

def _mode_display(mode_value: str, lang: str = "th") -> str:
    if not mode_value or mode_value == "-":
        return "-"
    entry = _MODE_NAMES.get(mode_value)
    if entry:
        return entry[0] if lang == "th" else entry[1]
    return mode_value   # fallback: แสดง value เดิม

BOT_MENU = {
    "รีไอดี & เจนไอดี": [
        ("รีไอดี & สร้าง ⬆️",   "bot_re_gen"),
        ("สร้างไอดีเร็ว",         "bot_gen2"),
    ],
    "เครื่องมือเสริม": [
        ("เช็คตั๋วและบี้", "checkRuby_Tricket"),
        ("เพิ่ม UID ลงในไฟล์", "change_uid"),
        ("ฟีเจอร์เสริม SATO", "stopplay150"),
    ],
}

STRINGS = {
    "th": {
        # Header
        "lang_btn":       "EN",
        # Field labels
        # Buttons
        # Validation
        "fill_all":       "กรุณากรอกข้อมูลให้ครบ",
        # Main tabs
        "tab_dashboard":  "แดชบอร์ด",
        "tab_config":     "ตั้งค่า",
        "tab_url":        "ลิงก์ URL",
        "tab_log":        "ประวัติ",
        "tab_schedule":   "ตั้งเวลา",
        # Dashboard controls
        "category":       "หมวดหมู่ :",
        "mode_lbl":       "โหมด :",
        "start_sel":      "▶  เริ่ม (เลือก)",
        "stop_sel":       "■  หยุด (เลือก)",
        "start_all":      "▶▶ เริ่มทั้งหมด",
        "stop_all":       "■■ หยุดทั้งหมด",
        "sel_all":        "☑ เลือกทั้งหมด",
        "desel":          "☐ ยกเลิกการเลือก",
        # Stats
        "stat_devices":   "อุปกรณ์ :",
        "stat_running":   "ทำงาน :",
        "stat_selected":  "เลือกอยู่ :",
        "stat_heroes":    "เจอตัว :",
        "stat_gears":     "เจอเกียร์ :",
        # Table headers
        "col_check":      "✓",
        "col_no":         "#",
        "col_serial":     "Serial",
        "col_status":     "สถานะ",
        "col_mode":       "โหมด",
        # Status text
        "status_run":     "● ทำงาน",
        "status_stop":    "○ หยุด",
        # Warnings
        "no_sel_warn":    "กรุณาเลือก device ก่อน",
        "no_sel_title":   "ยังไม่ได้เลือก",
        # Editor
        "save_btn":       "บันทึก",
        "reload_btn":     "โหลดใหม่",
        "refresh_btn":    "รีเฟรช",
        "saved_ok":       "บันทึกสำเร็จ",
        "no_log":         "(ยังไม่มี log)\n",
        # Loading states
        "loading":        "กำลังดำเนินการ...",
        # Preset
        "preset_lbl":     "Preset :",
        "preset_load":    "📥 Load",
        "preset_save":    "💾 Save As",
        "preset_del":     "🗑 ลบ",
        # Schedule
        "sched_start_lbl": "▶  เริ่มบอทอัตโนมัติ",
        "sched_stop_lbl":  "■  หยุดบอทอัตโนมัติ",
        "sched_enable":    "เปิดใช้งาน",
        "sched_time_lbl":  "เวลาที่กำหนด",
        "sched_mode_lbl":  "โหมดที่รัน",
        "sched_save":      "💾 บันทึกตาราง",
        "sched_no_active": "ไม่มีตารางที่ใช้งาน",
        "stats_reset":     "↺ Reset",
    },
    "en": {
        # Header
        "lang_btn":       "TH",
        # Login modes
        # Field labels
        # Buttons
        # Validation
        "fill_all":       "Please fill in all fields",
        # Main tabs
        "tab_dashboard":  "DASHBOARD",
        "tab_config":     "CONFIG",
        "tab_url":        "URL",
        "tab_log":        "LOG",
        "tab_schedule":   "SCHEDULE",
        # Dashboard controls
        "category":       "Category :",
        "mode_lbl":       "Mode :",
        "start_sel":      "▶  START (SEL)",
        "stop_sel":       "■  STOP  (SEL)",
        "start_all":      "▶▶ START ALL",
        "stop_all":       "■■ STOP  ALL",
        "sel_all":        "☑ SELECT ALL",
        "desel":          "☐ DESELECT",
        # Stats
        "stat_devices":   "Devices :",
        "stat_running":   "Running :",
        "stat_selected":  "Selected :",
        "stat_heroes":    "Heroes :",
        "stat_gears":     "Gears :",
        # Table headers
        "col_check":      "✓",
        "col_no":         "#",
        "col_serial":     "Serial",
        "col_status":     "Status",
        "col_mode":       "Mode",
        # Status text
        "status_run":     "● RUNNING",
        "status_stop":    "○ STOPPED",
        # Warnings
        "no_sel_warn":    "Please select a device first",
        "no_sel_title":   "No Selection",
        # Editor
        "save_btn":       "SAVE",
        "reload_btn":     "RELOAD",
        "refresh_btn":    "REFRESH",
        "saved_ok":       "Saved successfully",
        "no_log":         "(No log yet)\n",
        # Loading states
        "loading":        "Processing...",
        # Preset
        "preset_lbl":     "Preset :",
        "preset_load":    "📥 Load",
        "preset_save":    "💾 Save As",
        "preset_del":     "🗑 Del",
        # Schedule
        "sched_start_lbl": "▶  Auto-Start Bot",
        "sched_stop_lbl":  "■  Auto-Stop Bot",
        "sched_enable":    "Enable",
        "sched_time_lbl":  "Scheduled Time",
        "sched_mode_lbl":  "Bot Mode",
        "sched_save":      "💾 Save Schedule",
        "sched_no_active": "No active schedule",
        "stats_reset":     "↺ Reset",
    },
}

def _uptime_str(seconds: int) -> str:
    if seconds <= 0:
        return ""
    h, r = divmod(seconds, 3600)
    m, s = divmod(r, 60)
    if h:
        return f"{h}h {m:02d}m"
    if m:
        return f"{m}m {s:02d}s"
    return f"{s}s"

# ── สี theme ──
BG       = "#001514"
BG2      = "#041e1c"
BG3      = "#082824"
BG4      = "#000c0b"
FG       = "#fbfffe"
FG_DIM   = "#7a9490"
GREEN    = "#e6af2e"
GREEN_B  = "#f0c450"
RED      = "#c44020"
YELLOW   = "#e6af2e"
CYAN     = "#e6af2e"
ORANGE   = "#a3320b"
PURPLE   = "#6b0504"
BORDER   = "#0e2822"
BORDER_B = "#e6af2e"
FONT_M   = ("Segoe UI", 9)
FONT_B   = ("Segoe UI Semibold", 9)
FONT_BIG = ("Segoe UI Semibold", 11)
FONT_HDR = ("Segoe UI Semibold", 13)

THEMES = {
    # --- Original Themes ---
    "Garnet": {
        "BG": "#001514", "BG2": "#041e1c", "BG3": "#082824", "BG4": "#000c0b",
        "FG": "#fbfffe", "FG_DIM": "#7a9490", "GREEN": "#e6af2e", "GREEN_B": "#f0c450",
        "RED": "#c44020", "YELLOW": "#e6af2e", "CYAN": "#e6af2e", "ORANGE": "#a3320b",
        "PURPLE": "#6b0504", "BORDER": "#0e2822", "BORDER_B": "#e6af2e",
    },
    "Navy": {
        "BG": "#090f1a", "BG2": "#0d1e32", "BG3": "#13315c", "BG4": "#060c14",
        "FG": "#eef4ed", "FG_DIM": "#8da9c4", "GREEN": "#4ecba8", "GREEN_B": "#6ddabb",
        "RED": "#f06878", "YELLOW": "#f0b85a", "CYAN": "#8da9c4", "ORANGE": "#e8924e",
        "PURPLE": "#6a95c0", "BORDER": "#134074", "BORDER_B": "#8da9c4",
    },
    "Violet": {
        "BG": "#0d0818", "BG2": "#140c24", "BG3": "#1c1032", "BG4": "#080510",
        "FG": "#fff3f0", "FG_DIM": "#8868a8", "GREEN": "#4ecba8", "GREEN_B": "#6ddabb",
        "RED": "#f487b6", "YELLOW": "#fde12d", "CYAN": "#9046cf", "ORANGE": "#cc59d2",
        "PURPLE": "#cc59d2", "BORDER": "#2a1448", "BORDER_B": "#9046cf",
    },
    "Teal": {
        "BG": "#060f0d", "BG2": "#0c1916", "BG3": "#112218", "BG4": "#040a08",
        "FG": "#cce8e2", "FG_DIM": "#7e998a", "GREEN": "#2de1c2", "GREEN_B": "#6ad5cb",
        "RED": "#f06878", "YELLOW": "#f0b85a", "CYAN": "#2de1c2", "ORANGE": "#e8924e",
        "PURPLE": "#7fbeab", "BORDER": "#163828", "BORDER_B": "#6ad5cb",
    },
    "Forest": {
        "BG": "#07100a", "BG2": "#0e1a10", "BG3": "#142018", "BG4": "#050a06",
        "FG": "#f2f5de", "FG_DIM": "#6a8a70", "GREEN": "#86e7b8", "GREEN_B": "#93ff96",
        "RED": "#f06878", "YELLOW": "#d0ffb7", "CYAN": "#86e7b8", "ORANGE": "#b2ffa8",
        "PURPLE": "#93ff96", "BORDER": "#1a2e1e", "BORDER_B": "#86e7b8",
    },

    # --- New Added Themes ---
    
    # 1. Dracula (Dark & Vibrant, Purple/Pink/Cyan accents)
    "Dracula": {
        "BG": "#282a36", "BG2": "#44475a", "BG3": "#6272a4", "BG4": "#1e1f29",
        "FG": "#f8f8f2", "FG_DIM": "#8a96c3", "GREEN": "#50fa7b", "GREEN_B": "#69ff94",
        "RED": "#ff5555", "YELLOW": "#f1fa8c", "CYAN": "#8be9fd", "ORANGE": "#ffb86c",
        "PURPLE": "#bd93f9", "BORDER": "#44475a", "BORDER_B": "#bd93f9",
    },

    # 2. Nord (Arctic, Cool, Bluish-grey)
    "Nord": {
        "BG": "#2e3440", "BG2": "#3b4252", "BG3": "#434c5e", "BG4": "#242933",
        "FG": "#eceff4", "FG_DIM": "#d8dee9", "GREEN": "#a3be8c", "GREEN_B": "#b4cc9d",
        "RED": "#bf616a", "YELLOW": "#ebcb8b", "CYAN": "#88c0d0", "ORANGE": "#d08770",
        "PURPLE": "#b48ead", "BORDER": "#4c566a", "BORDER_B": "#88c0d0",
    },

    # 3. Gruvbox (Retro, Warm, Earthy tones)
    "Gruvbox": {
        "BG": "#282828", "BG2": "#3c3836", "BG3": "#504945", "BG4": "#1d2021",
        "FG": "#ebdbb2", "FG_DIM": "#a89984", "GREEN": "#b8bb26", "GREEN_B": "#d79921",
        "RED": "#cc241d", "YELLOW": "#fabd2f", "CYAN": "#8ec07c", "ORANGE": "#fe8019",
        "PURPLE": "#d3869b", "BORDER": "#665c54", "BORDER_B": "#b8bb26",
    },

    # 4. Cyberpunk (High contrast, Neon lights)
    "Cyberpunk": {
        "BG": "#0d0f18", "BG2": "#151822", "BG3": "#1e2233", "BG4": "#07080d",
        "FG": "#fdf6e3", "FG_DIM": "#7a819b", "GREEN": "#00ff9f", "GREEN_B": "#00ffff",
        "RED": "#ff003c", "YELLOW": "#fcee0a", "CYAN": "#00f0ff", "ORANGE": "#ff6600",
        "PURPLE": "#d122e3", "BORDER": "#262b42", "BORDER_B": "#00f0ff",
    },

    # 5. Sakura (Cherry Blossom, Dark warm purple & soft pink)
    "Sakura": {
        "BG": "#2d202a", "BG2": "#3f2f3d", "BG3": "#544051", "BG4": "#1e151c",
        "FG": "#ffe6f0", "FG_DIM": "#bd98b1", "GREEN": "#a8e6cf", "GREEN_B": "#c4f0df",
        "RED": "#ff8b94", "YELLOW": "#ffd3b6", "CYAN": "#99e1e5", "ORANGE": "#ffaaa5",
        "PURPLE": "#d4a5a5", "BORDER": "#6b5468", "BORDER_B": "#ff8b94",
    },

    # 6. Espresso (Coffee inspired, Deep brown and creamy text)
    "Espresso": {
        "BG": "#221a16", "BG2": "#352923", "BG3": "#493931", "BG4": "#17120f",
        "FG": "#e3d3c8", "FG_DIM": "#9c877a", "GREEN": "#859900", "GREEN_B": "#a3ba00",
        "RED": "#dc322f", "YELLOW": "#b58900", "CYAN": "#2aa198", "ORANGE": "#cb4b16",
        "PURPLE": "#d33682", "BORDER": "#57473d", "BORDER_B": "#d3a886",
    },

    # 7. Abyss (Deep Sea, Darkest Blue with Aqua accents)
    "Abyss": {
        "BG": "#000b18", "BG2": "#00152b", "BG3": "#002447", "BG4": "#00050c",
        "FG": "#e0f0ff", "FG_DIM": "#5c7c99", "GREEN": "#18e3c8", "GREEN_B": "#5ff5e2",
        "RED": "#e33454", "YELLOW": "#e3c818", "CYAN": "#00bfff", "ORANGE": "#ff7f50",
        "PURPLE": "#9370db", "BORDER": "#00376b", "BORDER_B": "#00bfff",
    },

    # 8. Sunset (Warm Twilight, Deep purples and bright orange/yellow)
    "Sunset": {
        "BG": "#1c0d16", "BG2": "#2d1624", "BG3": "#422135", "BG4": "#10070c",
        "FG": "#fdf0ed", "FG_DIM": "#b3829b", "GREEN": "#8fdb8c", "GREEN_B": "#b0f0ad",
        "RED": "#e64553", "YELLOW": "#f9e2af", "CYAN": "#8caaee", "ORANGE": "#fab387",
        "PURPLE": "#cba6f7", "BORDER": "#593149", "BORDER_B": "#fab387",
    },

    # 9. Monokai (Classic Editor Theme, High contrast)
    "Monokai": {
        "BG": "#272822", "BG2": "#3e3d32", "BG3": "#49483e", "BG4": "#1c1d19",
        "FG": "#f8f8f2", "FG_DIM": "#75715e", "GREEN": "#a6e22e", "GREEN_B": "#bdf048",
        "RED": "#f92672", "YELLOW": "#e6db74", "CYAN": "#66d9ef", "ORANGE": "#fd971f",
        "PURPLE": "#ae81ff", "BORDER": "#49483e", "BORDER_B": "#a6e22e",
    },

    # 10. Hacker (Matrix style, Pure black and bright greens)
    "Hacker": {
        "BG": "#050505", "BG2": "#111111", "BG3": "#222222", "BG4": "#000000",
        "FG": "#00ff00", "FG_DIM": "#008800", "GREEN": "#00ff00", "GREEN_B": "#33ff33",
        "RED": "#ff0000", "YELLOW": "#ffff00", "CYAN": "#00ffff", "ORANGE": "#ff8800",
        "PURPLE": "#ff00ff", "BORDER": "#333333", "BORDER_B": "#00ff00",
    },

    # 11. Matcha (Zen, Soft muted greens and earthy text)
    "Matcha": {
        "BG": "#1d201a", "BG2": "#2b2f27", "BG3": "#3b4036", "BG4": "#141612",
        "FG": "#e2e2d5", "FG_DIM": "#909983", "GREEN": "#a1b56c", "GREEN_B": "#b8cc81",
        "RED": "#ab4642", "YELLOW": "#f7ca88", "CYAN": "#86c1b9", "ORANGE": "#dc9656",
        "PURPLE": "#ba8baf", "BORDER": "#4c5246", "BORDER_B": "#a1b56c",
    },

    # 12. Amethyst (Rich Dark Purples with bright colorful accents)
    "Amethyst": {
        "BG": "#110b1a", "BG2": "#1d142a", "BG3": "#2e2142", "BG4": "#0a060f",
        "FG": "#e9e1f5", "FG_DIM": "#8b7a9e", "GREEN": "#78e098", "GREEN_B": "#9cf0b5",
        "RED": "#e05e7a", "YELLOW": "#e6c16c", "CYAN": "#75d4e0", "ORANGE": "#e08b5e",
        "PURPLE": "#b675e0", "BORDER": "#42315c", "BORDER_B": "#b675e0",
    },

    # 13. Solarized Dark (Classic developer favorite, low contrast deep teal)
    "Solarized Dark": {
        "BG": "#002b36", "BG2": "#073642", "BG3": "#586e75", "BG4": "#001e26",
        "FG": "#839496", "FG_DIM": "#657b83", "GREEN": "#859900", "GREEN_B": "#859900",
        "RED": "#dc322f", "YELLOW": "#b58900", "CYAN": "#2aa198", "ORANGE": "#cb4b16",
        "PURPLE": "#6c71c4", "BORDER": "#073642", "BORDER_B": "#2aa198",
    },
    
    # 14. Midnight Gold (Deep dark blue with luxurious gold accents)
    "Midnight Gold": {
        "BG": "#0a0c10", "BG2": "#131722", "BG3": "#1e2436", "BG4": "#050608",
        "FG": "#f0f2f5", "FG_DIM": "#7d8590", "GREEN": "#3fb950", "GREEN_B": "#56d364",
        "RED": "#f85149", "YELLOW": "#d29922", "CYAN": "#2f81f7", "ORANGE": "#db6d28",
        "PURPLE": "#bf87fc", "BORDER": "#30363d", "BORDER_B": "#d29922",
    }
}

class _Tooltip:
    def __init__(self, widget, text: str):
        self._win  = None
        self._text = text
        widget.bind("<Enter>",  self._show, add="+")
        widget.bind("<Leave>",  self._hide, add="+")
        widget.bind("<Destroy>", self._hide, add="+")

    def _show(self, _=None):
        if self._win:
            return
        try:
            w = self._win = tk.Toplevel()
            w.wm_overrideredirect(True)
            w.attributes("-topmost", True)
            tk.Label(w, text=self._text, bg="#2d333b", fg="#cdd9e5",
                     font=("Segoe UI", 8), relief="flat",
                     padx=7, pady=3).pack()
            # วาง tooltip ใต้ widget
            root_x = w.winfo_pointerx() + 12
            root_y = w.winfo_pointery() + 16
            w.wm_geometry(f"+{root_x}+{root_y}")
        except Exception:
            self._win = None

    def _hide(self, _=None):
        if self._win:
            try:
                self._win.destroy()
            except Exception:
                pass
            self._win = None

class XMLSorterWindow:
    """คัดแยกไฟล์ XML ตาม USER_NATION_CODE — embedded GUI (Toplevel)"""

    _BG        = "#0d1f1e"
    _BG2       = "#122322"
    _CARD      = "#0a1a19"
    _CARD2     = "#162e2c"
    _BORDER    = "#1e3a37"
    _ACCENT    = "#e6af2e"
    _ACCENT_H  = "#f0c450"
    _FG        = "#e8f5f4"
    _FG_DIM    = "#7a9490"
    _SUCCESS   = "#4ADE80"
    _ERROR     = "#F87171"
    _LOG_BG    = "#060f0e"
    _LOG_FG    = "#94A3B8"
    _LOG_OK    = "#4ADE80"
    _LOG_ERR   = "#F87171"
    _LOG_INFO  = "#7DD3FC"

    _instance = None

    def __init__(self, master):
        # ถ้าหน้าต่างเปิดอยู่แล้ว ให้ focus แทน
        if XMLSorterWindow._instance and XMLSorterWindow._instance.win.winfo_exists():
            XMLSorterWindow._instance.win.lift()
            XMLSorterWindow._instance.win.focus_force()
            return
        XMLSorterWindow._instance = self
        self.master      = master
        self.total_files = 0
        self.msg_queue   = None
        self._build()

    # ── Business logic ───────────────────────────────────────────────────────

    def _process_single_file(self, filepath, folder_path, filename, pattern):
        try:
            with open(filepath, 'r', encoding='utf-8', errors='ignore') as f:
                content = f.read()
            m = pattern.search(content)
            if m:
                code = m.group(1).strip()
                if code:
                    dest = os.path.join(folder_path, code)
                    os.makedirs(dest, exist_ok=True)
                    shutil.move(filepath, os.path.join(dest, filename))
                    return (True, code, None)
        except Exception as e:
            return (False, None, f"{filename}: {e}")
        return (False, None, None)

    def _background_task(self, folder_path, files):
        pattern = re.compile(r'<string name="USER_NATION_CODE">([^<]+)</string>')
        processed = moved = 0
        max_w = (os.cpu_count() or 4) * 2
        from concurrent.futures import ThreadPoolExecutor, as_completed
        with ThreadPoolExecutor(max_workers=max_w) as ex:
            futs = [ex.submit(self._process_single_file,
                              os.path.join(folder_path, fn), folder_path, fn, pattern)
                    for fn in files]
            for fut in as_completed(futs):
                processed += 1
                ok, code, err = fut.result()
                if ok: moved += 1
                if processed % 100 == 0 or processed == len(files):
                    self.msg_queue.put(("progress", processed, moved))
                if err:
                    self.msg_queue.put(("error", err))
        self.msg_queue.put(("done", processed, moved))

    def _check_queue(self):
        try:
            while True:
                msg = self.msg_queue.get_nowait()
                kind = msg[0]
                if kind == "progress":
                    p, m = msg[1], msg[2]
                    self._update_stats(p, m, int(p / self.total_files * 100) if self.total_files else 0)
                elif kind == "error":
                    self._log(f"  ✗  {msg[1]}", "err")
                elif kind == "done":
                    p, m = msg[1], msg[2]
                    self._update_stats(p, m, 100)
                    self.select_btn.config(state=tk.NORMAL, bg=self._ACCENT,
                                          activebackground=self._ACCENT_H)
                    self._log(f"\n  ✔  เสร็จสิ้น! สแกน {p:,} ไฟล์ · ย้ายแล้ว {m:,} ไฟล์", "ok")
                    self.status_dot.config(fg=self._SUCCESS)
                    self.status_lbl.config(text="เสร็จสิ้น", fg=self._SUCCESS)
                    import tkinter.messagebox as _mb
                    _mb.showinfo("เสร็จสิ้น",
                                 f"ประมวลผลครบ!\n\nสแกน {p:,} ไฟล์\nย้ายสำเร็จ {m:,} ไฟล์",
                                 parent=self.win)
                    return
        except __import__('queue').Empty:
            pass
        self.win.after(100, self._check_queue)

    def _draw_progress(self):
        c = self.prog_canvas
        w = c.winfo_width()
        h = c.winfo_height()
        if w <= 1:
            return
        c.delete("all")
        c.create_rectangle(0, 0, w, h, fill=self._BORDER, outline="")
        if self._prog_max > 0:
            fill_w = int(w * min(self._prog_val / self._prog_max, 1.0))
            if fill_w > 0:
                c.create_rectangle(0, 0, fill_w, h, fill=self._ACCENT, outline="")

    def _update_stats(self, processed, moved, pct):
        self.stat_proc.config(text=f"{processed:,}")
        self.stat_move.config(text=f"{moved:,}")
        self.stat_pct.config(text=f"{pct}%")
        self._prog_val = processed
        self._draw_progress()
        self.prog_pct.config(text=f"{pct}%")

    def _log(self, text, tag=""):
        if int(self.log_area.index('end-1c').split('.')[0]) > 500:
            return
        self.log_area.config(state=tk.NORMAL)
        self.log_area.insert(tk.END, text + "\n", tag)
        self.log_area.see(tk.END)
        self.log_area.config(state=tk.DISABLED)

    def _select_and_run(self):
        from tkinter import filedialog
        folder = filedialog.askdirectory(title="เลือกโฟลเดอร์ที่มีไฟล์ XML", parent=self.win)
        if not folder:
            return
        self.log_area.config(state=tk.NORMAL)
        self.log_area.delete(1.0, tk.END)
        self.log_area.config(state=tk.DISABLED)
        self.stat_proc.config(text="—")
        self.stat_move.config(text="—")
        self.stat_pct.config(text="—")
        self._prog_val = 0
        self._draw_progress()
        self.select_btn.config(state=tk.DISABLED, bg=self._FG_DIM)
        self.status_dot.config(fg=self._ACCENT)
        self.status_lbl.config(text="กำลังทำงาน...", fg=self._ACCENT)
        self._log(f"  📂  {folder}", "info")
        files = [f.name for f in os.scandir(folder) if f.is_file()]
        self.total_files = len(files)
        if not files:
            self._log("  ✗  ไม่พบไฟล์ในโฟลเดอร์นี้", "err")
            self.select_btn.config(state=tk.NORMAL, bg=self._ACCENT,
                                   activebackground=self._ACCENT_H)
            self.status_dot.config(fg=self._FG_DIM)
            self.status_lbl.config(text="รอการทำงาน", fg=self._FG_DIM)
            return
        self._log(f"  ℹ  พบ {self.total_files:,} ไฟล์ · Multi-threading เปิดใช้งาน", "info")
        self._prog_max = self.total_files
        self.msg_queue = __import__('queue').Queue()
        threading.Thread(target=self._background_task,
                         args=(folder, files), daemon=True).start()
        self.win.after(100, self._check_queue)

    # ── Build UI ─────────────────────────────────────────────────────────────

    def _stat_card(self, parent, label):
        card = tk.Frame(parent, bg=self._CARD2, highlightbackground=self._BORDER,
                        highlightthickness=1)
        card.pack(side=tk.LEFT, expand=True, fill=tk.X, padx=(0, 6))
        tk.Label(card, text=label, font=("Segoe UI", 8),
                 bg=self._CARD2, fg=self._FG_DIM).pack(pady=(10, 2))
        val = tk.Label(card, text="—", font=("Segoe UI", 20, "bold"),
                       bg=self._CARD2, fg=self._FG)
        val.pack(pady=(0, 10))
        return val

    def _build(self):
        win = tk.Toplevel(self.master)
        self.win = win
        win.title("XML File Sorter — คัดแยกไอดีไทยนอก")
        win.geometry("700x640")
        win.resizable(False, False)
        win.config(bg=self._BG)
        win.protocol("WM_DELETE_WINDOW", self._on_close)

        # ── Header ───────────────────────────────────────────────────────────
        hdr = tk.Frame(win, bg=self._BG2, padx=24, pady=16)
        hdr.pack(fill=tk.X)
        tk.Frame(hdr, bg=self._ACCENT, width=4, height=36).pack(side=tk.LEFT, padx=(0, 14))
        hdr_text = tk.Frame(hdr, bg=self._BG2)
        hdr_text.pack(side=tk.LEFT)
        tk.Label(hdr_text, text="XML File Sorter",
                 font=("Segoe UI", 17, "bold"),
                 bg=self._BG2, fg=self._FG).pack(anchor="w")
        tk.Label(hdr_text, text="คัดแยกไฟล์ตาม USER_NATION_CODE  ·  Multi-core Turbo Mode",
                 font=("Segoe UI", 9), bg=self._BG2, fg=self._FG_DIM).pack(anchor="w", pady=(2, 0))
        tk.Frame(win, bg=self._BORDER, height=1).pack(fill=tk.X)

        # ── Body ─────────────────────────────────────────────────────────────
        body = tk.Frame(win, bg=self._BG, padx=20, pady=16)
        body.pack(fill=tk.BOTH, expand=True)

        # action row
        act = tk.Frame(body, bg=self._BG)
        act.pack(fill=tk.X, pady=(0, 14))
        self.select_btn = tk.Button(
            act, text="  📁  เลือกโฟลเดอร์และเริ่มทำงาน",
            font=("Segoe UI", 11, "bold"),
            bg=self._ACCENT, fg=self._BG, activebackground=self._ACCENT_H,
            activeforeground=self._BG, relief="flat", bd=0,
            padx=18, pady=10, cursor="hand2",
            command=self._select_and_run)
        self.select_btn.pack(side=tk.LEFT)
        self.select_btn.bind("<Enter>", lambda _: self.select_btn.config(bg=self._ACCENT_H)
                             if self.select_btn["state"] == tk.NORMAL else None)
        self.select_btn.bind("<Leave>", lambda _: self.select_btn.config(bg=self._ACCENT)
                             if self.select_btn["state"] == tk.NORMAL else None)

        # stat cards
        cards = tk.Frame(body, bg=self._BG)
        cards.pack(fill=tk.X, pady=(0, 14))
        self.stat_proc = self._stat_card(cards, "ไฟล์ที่สแกน")
        self.stat_move = self._stat_card(cards, "ย้ายสำเร็จ")

        pct_card = tk.Frame(cards, bg=self._CARD2,
                            highlightbackground=self._BORDER, highlightthickness=1)
        pct_card.pack(side=tk.LEFT, expand=True, fill=tk.X)
        tk.Label(pct_card, text="ความคืบหน้า", font=("Segoe UI", 8),
                 bg=self._CARD2, fg=self._FG_DIM).pack(pady=(10, 2))
        self.stat_pct = tk.Label(pct_card, text="—",
                                 font=("Segoe UI", 20, "bold"),
                                 bg=self._CARD2, fg=self._ACCENT)
        self.stat_pct.pack(pady=(0, 10))

        # progress bar (Canvas-based — ไม่ยุ่งกับ ttk theme)
        prog_f = tk.Frame(body, bg=self._BG)
        prog_f.pack(fill=tk.X, pady=(0, 4))
        self._prog_max = 100
        self._prog_val = 0
        self.prog_canvas = tk.Canvas(prog_f, bg=self._BORDER, height=8,
                                     highlightthickness=0, bd=0)
        self.prog_canvas.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.prog_canvas.bind("<Configure>", lambda e: self._draw_progress())
        self.prog_pct = tk.Label(prog_f, text="0%", font=("Segoe UI", 9, "bold"),
                                 bg=self._BG, fg=self._ACCENT, width=5)
        self.prog_pct.pack(side=tk.LEFT, padx=(8, 0))

        # log area header
        log_hdr = tk.Frame(body, bg=self._BG)
        log_hdr.pack(fill=tk.X, pady=(10, 4))
        tk.Label(log_hdr, text="Activity Log", font=("Segoe UI", 9, "bold"),
                 bg=self._BG, fg=self._FG).pack(side=tk.LEFT)

        from tkinter import scrolledtext as _st
        self.log_area = _st.ScrolledText(
            body, font=("Consolas", 9),
            bg=self._LOG_BG, fg=self._LOG_FG,
            insertbackground=self._LOG_FG,
            relief="flat", bd=0, padx=10, pady=8,
            state=tk.DISABLED, height=11)
        self.log_area.pack(fill=tk.BOTH, expand=True)
        self.log_area.tag_config("ok",   foreground=self._LOG_OK)
        self.log_area.tag_config("err",  foreground=self._LOG_ERR)
        self.log_area.tag_config("info", foreground=self._LOG_INFO)

        # ── Footer ───────────────────────────────────────────────────────────
        tk.Frame(win, bg=self._BORDER, height=1).pack(fill=tk.X)
        foot = tk.Frame(win, bg=self._CARD, padx=16, pady=6)
        foot.pack(fill=tk.X, side=tk.BOTTOM)
        self.status_dot = tk.Label(foot, text="●", font=("Segoe UI", 10),
                                   bg=self._CARD, fg=self._FG_DIM)
        self.status_dot.pack(side=tk.LEFT)
        self.status_lbl = tk.Label(foot, text="รอการทำงาน",
                                   font=("Segoe UI", 9), bg=self._CARD, fg=self._FG_DIM)
        self.status_lbl.pack(side=tk.LEFT, padx=(4, 0))
        tk.Label(foot, text="Multi-core · Thread Pool",
                 font=("Segoe UI", 8), bg=self._CARD, fg=self._BORDER).pack(side=tk.RIGHT)

    def _on_close(self):
        XMLSorterWindow._instance = None
        self.win.destroy()

class BotGUI:
    def __init__(self, root: tk.Tk):
        self.root       = root
        self.root.title("BOTLINERANGER — CONTROL PANEL")
        self.root.configure(bg=BG)
        self.root.minsize(860, 580)
        self.root.resizable(True, True)

        # state
        self._settings = _SimpleSettings()
        self._selection    = set()
        self._refresh_job  = None
        self._log_paused   = False
        self._current_tab  = "dashboard"
        self._lang         = "th"
        self._i18n: dict   = {}
        self._log_last_hash = None
        self._view_mode    = "list"
        self._stats        = {"heroes": {}, "gears": {}}
        self._stats_cursor = 0

        # โหลด theme ก่อน build UI
        self._theme_name = "Garnet"
        self._load_theme_early()

        self._build_ui()
        self._restore_geometry()
        self._load_stats()
        self._start_refresh()
        self._start_schedule_loop()

    def _t(self, key: str) -> str:
        return STRINGS[self._lang].get(key, key)

    def _reg(self, widget, key: str, attr: str = "text"):
        self._i18n[id(widget)] = (widget, key, attr)
        return widget

    def _toggle_lang(self):
        self._lang = "en" if self._lang == "th" else "th"
        self._apply_lang()

    def _apply_lang(self):
        for _, (widget, key, attr) in list(self._i18n.items()):
            try:
                if attr == "text":
                    widget.config(text=self._t(key))
                elif attr == "heading":
                    pass
            except tk.TclError:
                pass
        # treeview column headings
        if hasattr(self, "_tv"):
            self._tv.heading("sel",    text=self._t("col_check"))
            self._tv.heading("idx",    text=self._t("col_no"))
            self._tv.heading("serial", text=self._t("col_serial"))
            self._tv.heading("status", text=self._t("col_status"))
            self._tv.heading("mode",   text=self._t("col_mode"))
        # sidebar tab buttons
        _tab_meta = {
            "dashboard": ("⊞", "tab_dashboard"),
            "config":    ("⚙", "tab_config"),
            "linkurl":   ("⛓", "tab_url"),
            "history":   ("☰",  "tab_log"),
            "schedule":  ("⏱", "tab_schedule"),
        }
        if hasattr(self, "_tab_btns"):
            for tid, btn in self._tab_btns.items():
                icon, str_key = _tab_meta.get(tid, ("", tid))
                active = (tid == self._current_tab)
                btn.config(
                    fg=CYAN if active else FG_DIM,
                    text=f"  {icon}  {self._t(str_key)}")
        # lang toggle button
        if hasattr(self, "_btn_lang"):
            self._btn_lang.config(text=self._t("lang_btn"))
        # re-render device list
        if hasattr(self, "_tv"):
            try:
                self._refresh_devices()
            except Exception:
                pass

    def _restore_geometry(self):
        g = self._settings.value("window_geometry")
        if g:
            try:
                self.root.geometry(g)
                return
            except Exception:
                pass

    def _save_geometry(self):
        try:
            self._settings.setValue("window_geometry", self.root.geometry())
        except Exception:
            pass

    # ── Theme system ─────────────────────────────────────────────────────────

    def _load_theme_early(self):
        """โหลด theme จาก settings ก่อน build UI เพื่อ set globals ให้ถูกต้อง"""
        try:
            saved = self._settings.value("theme")
            if saved and saved in THEMES:
                self._theme_name = saved
                g = globals()
                for k, v in THEMES[saved].items():
                    g[k] = v
        except Exception:
            pass

    def _show_theme_picker(self):
        popup = tk.Toplevel(self.root)
        popup.wm_overrideredirect(True)
        popup.attributes("-topmost", True)
        popup.configure(bg=BG3)
        popup.resizable(False, False)

        tk.Label(popup, text="SELECT THEME", bg=BG3, fg=FG_DIM,
                 font=("Segoe UI", 7, "bold")).pack(anchor="w", padx=14, pady=(10, 6))
        tk.Frame(popup, bg=BORDER, height=1).pack(fill="x", padx=10)

        for name, colors in THEMES.items():
            row = tk.Frame(popup, bg=BG3)
            row.pack(fill="x", padx=10, pady=3)
            # Accent swatch
            swatch = tk.Canvas(row, bg=BG3, width=24, height=24,
                               bd=0, highlightthickness=0)
            swatch.pack(side="left", padx=(0, 8))
            swatch.create_rectangle(4, 4, 20, 20, fill=colors["CYAN"], outline="")
            # Button
            is_active = (name == self._theme_name)
            btn = tk.Button(
                row, text=("  " + name + ("  ✓" if is_active else "")),
                bg=BG3, fg=CYAN if is_active else FG,
                font=("Segoe UI Semibold" if is_active else "Segoe UI", 9),
                bd=0, relief="flat", cursor="hand2", anchor="w", pady=3,
                activebackground=BG2, activeforeground=CYAN,
                command=lambda n=name: (self._change_theme(n), popup.destroy()))
            btn.pack(fill="x")

        tk.Frame(popup, bg=BORDER, height=1).pack(fill="x", padx=10, pady=(6, 0))
        tk.Button(popup, text="  Close  ", bg=BG3, fg=FG_DIM,
                  font=("Segoe UI", 8), bd=0, relief="flat", cursor="hand2",
                  activebackground=BG2, activeforeground=FG,
                  command=popup.destroy).pack(pady=6)

        popup.update_idletasks()
        bx = self._btn_theme.winfo_rootx()
        by = self._btn_theme.winfo_rooty() + self._btn_theme.winfo_height() + 4
        pw = popup.winfo_width()
        sw = self.root.winfo_screenwidth()
        if bx + pw > sw:
            bx = sw - pw - 4
        popup.geometry(f"+{bx}+{by}")
        popup.focus_set()
        popup.bind("<FocusOut>", lambda e: popup.destroy() if popup.winfo_exists() else None)

    def _change_theme(self, theme_name: str):
        if theme_name == self._theme_name:
            return
        old_t = THEMES[self._theme_name]
        new_t = THEMES[theme_name]
        # build color remap
        color_map = {}
        for key in old_t:
            old_c = old_t[key].lower()
            new_c = new_t[key].lower()
            if old_c != new_c:
                color_map[old_c] = new_c
        self._theme_name = theme_name
        # update globals
        g = globals()
        for k, v in new_t.items():
            g[k] = v
        # walk all widgets
        self._remap_colors(self.root, color_map)
        # re-style ttk
        if hasattr(self, "_tv"):
            self._style_treeview()
        self._style_combobox()
        # re-apply log box tags
        if hasattr(self, "_log_box"):
            self._log_box.tag_configure("log_success", foreground=GREEN)
            self._log_box.tag_configure("log_info",    foreground=CYAN)
            self._log_box.tag_configure("log_error",   foreground=RED)
            self._log_box.tag_configure("log_warn",    foreground=YELLOW)
        # save
        try:
            self._settings.setValue("theme", theme_name)
        except Exception:
            pass
        self._toast(f"Theme: {theme_name}", color=CYAN)

    def _remap_colors(self, widget, color_map: dict):
        COLOR_ATTRS = (
            "bg", "fg", "activebackground", "activeforeground",
            "highlightbackground", "highlightcolor",
            "selectbackground", "selectforeground",
            "insertbackground", "disabledforeground",
        )
        for attr in COLOR_ATTRS:
            try:
                cur = widget.cget(attr)
                if isinstance(cur, str):
                    mapped = color_map.get(cur.lower())
                    if mapped:
                        widget.configure(**{attr: mapped})
            except Exception:
                pass
        # Text widget tags
        if isinstance(widget, tk.Text):
            try:
                for tag in widget.tag_names():
                    try:
                        fg = widget.tag_cget(tag, "foreground")
                        if fg and fg.lower() in color_map:
                            widget.tag_configure(tag, foreground=color_map[fg.lower()])
                    except Exception:
                        pass
            except Exception:
                pass
        for child in widget.winfo_children():
            self._remap_colors(child, color_map)

    # ─────────────────────────────────────────────────────────────────────────

    def _toast(self, msg: str, color: str = None, duration: int = 2000):
        if color is None:
            color = GREEN
        try:
            toast = tk.Toplevel(self.root)
            toast.wm_overrideredirect(True)
            toast.attributes("-topmost", True)
            toast.attributes("-alpha", 0.92)
            tk.Label(toast, text=f"  {msg}  ", bg="#1e2b1e" if color == GREEN else "#2b1e1e",
                     fg=color, font=("Segoe UI Semibold", 9),
                     relief="flat", padx=10, pady=7).pack()
            self.root.update_idletasks()
            rx = self.root.winfo_x() + self.root.winfo_width()
            ry = self.root.winfo_y() + self.root.winfo_height()
            toast.update_idletasks()
            tw = toast.winfo_width()
            th = toast.winfo_height()
            toast.wm_geometry(f"+{rx - tw - 16}+{ry - th - 16}")
            toast.after(duration, toast.destroy)
        except Exception:
            pass

    def _build_ui(self):
        # ── Header bar ──
        hdr = tk.Frame(self.root, bg=BG2, height=54)
        hdr.pack(fill="x")
        hdr.pack_propagate(False)

        # Left accent stripe
        tk.Frame(hdr, bg=CYAN, width=3).pack(side="left", fill="y")

        # Logo — center vertically using expand=True on inner row
        logo_f = tk.Frame(hdr, bg=BG2)
        logo_f.pack(side="left", padx=16, fill="y")
        logo_row = tk.Frame(logo_f, bg=BG2)
        logo_row.pack(expand=True)
        tk.Label(logo_row, text="◈", bg=BG2, fg=CYAN,
                 font=("Segoe UI", 22)).pack(side="left", padx=(2, 10))
        name_f = tk.Frame(logo_row, bg=BG2)
        name_f.pack(side="left", anchor="center")
        tk.Label(name_f, text="JEAB DOOKDUI", bg=BG2, fg=FG,
                 font=("Segoe UI Semibold", 13)).pack(anchor="w")
        tk.Label(name_f, text="Bot Controller  ·  botlineranger", bg=BG2, fg=FG_DIM,
                 font=("Segoe UI", 8)).pack(anchor="w")

        # Right side
        right_f = tk.Frame(hdr, bg=BG2)
        right_f.pack(side="right", padx=14, fill="y")

        self._btn_lang = tk.Button(
            right_f, text=self._t("lang_btn"),
            bg=BG3, fg=CYAN, font=("Segoe UI Semibold", 8),
            bd=0, relief="flat", cursor="hand2", padx=10, pady=5,
            activebackground=BORDER, activeforeground=CYAN,
            command=self._toggle_lang)
        self._btn_lang.pack(side="right", pady=14, padx=2)

        self._btn_ocr_check = tk.Button(
            right_f, text="  OCR Check  ",
            bg=BG3, fg=FG_DIM, font=("Segoe UI Semibold", 8),
            bd=0, relief="flat", cursor="hand2", padx=8, pady=5,
            activebackground=BORDER, activeforeground=FG,
            command=self._run_ocr_check)
        self._btn_ocr_check.pack(side="right", pady=14, padx=2)

        self._btn_theme = tk.Button(
            right_f, text="◑ Theme",
            bg=BG3, fg=FG_DIM, font=("Segoe UI Semibold", 8),
            bd=0, relief="flat", cursor="hand2", padx=8, pady=5,
            activebackground=BORDER, activeforeground=CYAN,
            command=self._show_theme_picker)
        self._btn_theme.pack(side="right", pady=14, padx=2)

        tk.Frame(right_f, bg=BORDER, width=1).pack(side="right", fill="y", pady=12)


        # Bottom accent line (indigo glow effect)
        tk.Frame(self.root, bg=CYAN, height=1).pack(fill="x")

        self._frm_main = tk.Frame(self.root, bg=BG)
        self._build_main_frame(self._frm_main)
        self._frm_main.pack(fill="both", expand=True)

    def _lf(self, parent, text):
        return tk.Label(parent, text=text, bg=BG2, fg=FG_DIM,
                        font=("Segoe UI", 9))


    def _run_ocr_check(self):
        """Run OCR check in background; show green/red popup with result."""
        self._btn_ocr_check.config(text="  Checking...  ", state="disabled")
        import threading
        def _bg():
            ok = False
            err_msg = ""
            try:
                import numpy as np
                import cv2
                from PIL import Image
                import tesserocr
                img = np.ones((60, 300, 3), dtype=np.uint8) * 255
                cv2.putText(img, 'Hello World', (10, 40), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 0, 0), 2)
                pil_img = Image.fromarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB))
                with tesserocr.PyTessBaseAPI(path=TESSDATA_PATH, lang='eng') as api:
                    api.SetImage(pil_img)
                    result = api.GetUTF8Text().strip()
                ok = bool(result)
                if not ok:
                    err_msg = "API loaded but returned no text."
            except Exception as e:
                ok = False
                err_msg = str(e)
            self.root.after(0, lambda: self._show_ocr_result_popup(ok, err_msg))
            self.root.after(0, lambda: self._btn_ocr_check.config(
                text="  OCR Check  ", state="normal"))
        threading.Thread(target=_bg, daemon=True).start()

    def _show_ocr_result_popup(self, ok: bool, err_msg: str = ""):
        """Centered popup: green = OCR OK, red = OCR FAILED."""
        bg_dark  = "#0e2a1c" if ok else "#2a0e0e"
        accent   = "#22cc66" if ok else "#ff4444"
        icon     = "✔" if ok else "✘"
        title    = "OCR OK" if ok else "OCR FAILED"
        headline = "Tesseract is working correctly." if ok else "Tesseract could not be loaded."

        win = tk.Toplevel(self.root)
        win.title(title)
        win.configure(bg=bg_dark)
        win.resizable(False, False)
        win.grab_set()
        win.attributes("-topmost", True)

        tk.Label(win, text=icon, bg=bg_dark, fg=accent,
                 font=("Segoe UI", 32)).pack(pady=(20, 2))
        tk.Label(win, text=title, bg=bg_dark, fg=accent,
                 font=("Segoe UI Semibold", 14)).pack()
        tk.Label(win, text=headline, bg=bg_dark, fg="#cccccc",
                 font=("Segoe UI", 10)).pack(pady=(4, 0))

        path_frame = tk.Frame(win, bg="#0a0a0a")
        path_frame.pack(fill="x", padx=20, pady=(10, 0))
        tk.Label(path_frame, text="Tessdata path:", bg="#0a0a0a", fg="#666666",
                 font=("Segoe UI", 8)).pack(anchor="w", padx=8, pady=(6, 0))
        tk.Label(path_frame, text=TESSDATA_PATH, bg="#0a0a0a", fg="#ffcc44",
                 font=("Courier New", 8), wraplength=360).pack(anchor="w", padx=8, pady=(0, 6))

        if not ok and err_msg:
            tk.Label(win, text=err_msg, bg=bg_dark, fg="#ff8888",
                     font=("Segoe UI", 8), wraplength=380,
                     justify="center").pack(padx=20, pady=(6, 0))
            tk.Label(win, text="Please check TESSDATA_PATH and ensure eng.traineddata exists.",
                     bg=bg_dark, fg="#888888", font=("Segoe UI", 8),
                     wraplength=380, justify="center").pack(padx=20, pady=(2, 0))

        tk.Button(win, text="  OK  ", command=win.destroy,
                  bg=accent, fg="white" if ok else "black",
                  font=("Segoe UI Semibold", 10),
                  relief="flat", padx=14, pady=5, cursor="hand2").pack(pady=16)

        win.update_idletasks()
        rx = self.root.winfo_x() + (self.root.winfo_width()  - win.winfo_width())  // 2
        ry = self.root.winfo_y() + (self.root.winfo_height() - win.winfo_height()) // 2
        win.geometry(f"+{rx}+{ry}")

    def _run_clear_process(self):
        """ย้ายไฟล์ค้างกลับ inputID แล้วแสดง popup บอกจำนวน"""
        import threading
        def _bg():
            try:
                moved = clear_all_stuck_files() or 0
            except Exception as e:
                moved = -1
                self.root.after(0, lambda error=str(e): self._show_clear_popup(moved, error))
                return
            self.root.after(0, lambda: self._show_clear_popup(moved))
        threading.Thread(target=_bg, daemon=True).start()

    def _show_clear_popup(self, moved: int, err: str = ""):
        if moved < 0:
            mode = "error"
        elif moved == 0:
            mode = "empty"
        else:
            mode = "success"

        THEME = {
            "success": {
                "bg":      "#0f2318",
                "card":    "#122a1a",
                "border":  "#2ea043",
                "accent":  "#3fb950",
                "accent2": "#2ea043",
                "dim":     "#4d8c5e",
                "icon":    "✔",
                "head":    "Clear Process",
                "sub":     "ย้ายไฟล์สำเร็จแล้ว",
                "ok_fg":   "#0d1117",
            },
            "empty": {
                "bg":      "#10131a",
                "card":    "#161b27",
                "border":  "#3880cc",
                "accent":  "#58a6ff",
                "accent2": "#3880cc",
                "dim":     "#4a6ea0",
                "icon":    "○",
                "head":    "Clear Process",
                "sub":     "ไม่พบไฟล์ค้างอยู่",
                "ok_fg":   "white",
            },
            "error": {
                "bg":      "#1a0e0e",
                "card":    "#231212",
                "border":  "#c03030",
                "accent":  "#f85149",
                "accent2": "#c03030",
                "dim":     "#8c4040",
                "icon":    "✘",
                "head":    "Clear Process",
                "sub":     "เกิดข้อผิดพลาด",
                "ok_fg":   "white",
            },
        }
        T = THEME[mode]

        W      = 310
        H      = 220 if mode == "success" else 185
        R      = 16       # corner radius
        PAD    = 6        # canvas padding สำหรับเงา
        CHROMA = "#010203"

        win = tk.Toplevel(self.root)
        win.wm_overrideredirect(True)
        win.attributes("-topmost", True)
        win.configure(bg=CHROMA)
        win.resizable(False, False)
        try:
            win.attributes("-transparentcolor", CHROMA)
        except Exception:
            win.configure(bg=T["bg"])

        # ── Canvas layer (วาด bg เท่านั้น) ──
        cv = tk.Canvas(win, width=W, height=H, bg=CHROMA,
                       highlightthickness=0, bd=0)
        cv.pack()

        def _rrect(x1, y1, x2, y2, r, **kw):
            pts = [x1+r,y1, x2-r,y1, x2-r,y1, x2,y1, x2,y1,
                   x2,y1+r, x2,y1+r, x2,y2-r, x2,y2-r, x2,y2,
                   x2,y2, x2-r,y2, x2-r,y2, x1+r,y2, x1+r,y2,
                   x1,y2, x1,y2, x1,y2-r, x1,y2-r, x1,y1+r,
                   x1,y1+r, x1,y1, x1,y1, x1+r,y1]
            return cv.create_polygon(pts, smooth=True, **kw)

        _rrect(PAD+2, PAD+3, W-PAD+2, H-PAD+2, R, fill="#000000", outline="")
        # border ring
        _rrect(PAD-1, PAD-1, W-PAD+1, H-PAD+1, R, fill=T["border"], outline="")
        # main bg
        _rrect(PAD, PAD, W-PAD, H-PAD, R-1, fill=T["bg"], outline="")

        # ── content frame วาง place บนหน้าต่างตรงๆ ──
        body = tk.Frame(win, bg=T["bg"])
        body.place(x=PAD+1, y=PAD+1, width=W-2*PAD-2, height=H-2*PAD-2)

        _d = {"x": 0, "y": 0}
        def _ds(e): _d["x"]=e.x_root; _d["y"]=e.y_root
        def _dm(e):
            win.geometry(f"+{win.winfo_x()+e.x_root-_d['x']}+{win.winfo_y()+e.y_root-_d['y']}")
            _d["x"]=e.x_root; _d["y"]=e.y_root
        for w in (cv, body):
            w.bind("<Button-1>", _ds)
            w.bind("<B1-Motion>", _dm)

        hrow = tk.Frame(body, bg=T["bg"])
        hrow.pack(fill="x", padx=12, pady=(10, 0))

        tk.Label(hrow, text=T["icon"], bg=T["bg"], fg=T["accent"],
                 font=("Segoe UI", 22)).pack(side="left")

        title_f = tk.Frame(hrow, bg=T["bg"])
        title_f.pack(side="left", padx=8, fill="y")
        tk.Label(title_f, text=T["head"], bg=T["bg"], fg=T["accent"],
                 font=("Segoe UI Semibold", 11, "bold"), anchor="w").pack(anchor="w")
        tk.Label(title_f, text=T["sub"], bg=T["bg"], fg=T["dim"],
                 font=("Segoe UI", 8), anchor="w").pack(anchor="w")

        tk.Button(hrow, text="×", bg=T["bg"], fg="#555555",
                  font=("Segoe UI", 13), bd=0, relief="flat",
                  cursor="hand2", padx=4, pady=0,
                  activebackground=T["bg"], activeforeground="#ff4444",
                  command=win.destroy).pack(side="right")

        tk.Frame(body, bg=T["border"], height=1).pack(fill="x", padx=12, pady=(8, 0))

        card = tk.Frame(body, bg=T["card"])
        card.pack(fill="x", padx=12, pady=8)

        if mode == "success":
            row = tk.Frame(card, bg=T["card"])
            row.pack(pady=(8, 8))
            tk.Label(row, text=str(moved), bg=T["card"], fg=T["accent"],
                     font=("Segoe UI Semibold", 40)).pack(side="left", padx=(16, 10))
            right_f = tk.Frame(row, bg=T["card"])
            right_f.pack(side="left", fill="y", pady=6)
            tk.Label(right_f, text="FILES", bg=T["card"], fg=T["accent"],
                     font=("Segoe UI Semibold", 11), anchor="w").pack(anchor="w")
            tk.Label(right_f, text="moved to", bg=T["card"], fg=T["dim"],
                     font=("Segoe UI", 7), anchor="w").pack(anchor="w")
            tk.Label(right_f, text="outputID/login_fail", bg=T["card"], fg=T["dim"],
                     font=("Segoe UI", 7), anchor="w", wraplength=140).pack(anchor="w")

        elif mode == "empty":
            tk.Label(card,
                     text="ทุก bot folder ว่างเปล่า\nไม่มีไฟล์ค้างใน bin/process",
                     bg=T["card"], fg="#8b949e",
                     font=("Segoe UI", 9), justify="center").pack(pady=14)

        else:
            tk.Label(card, text=err or "Unknown error",
                     bg=T["card"], fg="#ff8888",
                     font=("Courier New", 8), wraplength=270,
                     justify="left").pack(padx=10, pady=12, anchor="w")

        ok_btn = tk.Button(body, text="   OK   ",
                           bg=T["accent"], fg=T["ok_fg"],
                           font=("Segoe UI Semibold", 9),
                           relief="flat", bd=0, padx=24, pady=5,
                           cursor="hand2",
                           activebackground=T["accent2"],
                           activeforeground=T["ok_fg"],
                           command=win.destroy)
        ok_btn.pack(pady=(2, 8))

        win.grab_set()
        win.update_idletasks()
        rx = self.root.winfo_x() + (self.root.winfo_width()  - W) // 2
        ry = self.root.winfo_y() + (self.root.winfo_height() - H) // 2
        win.geometry(f"{W}x{H}+{rx}+{ry}")


    def _build_main_frame(self, parent):
        # ── Status bar (pack first, side=bottom) ──
        tk.Frame(parent, bg=BORDER, height=1).pack(fill="x", side="bottom")
        sb = tk.Frame(parent, bg=BG2, height=24)
        sb.pack(fill="x", side="bottom")
        sb.pack_propagate(False)
        self._sb_frame = sb
        self._sb_running = tk.Label(sb, text="● 0 รัน", bg=BG2, fg=GREEN,
                                    font=("Segoe UI", 8))
        self._sb_running.pack(side="left", padx=12)
        tk.Label(sb, text="│", bg=BG2, fg=BORDER,
                 font=("Segoe UI", 8)).pack(side="left")
        self._sb_stopped = tk.Label(sb, text="○ 0 หยุด", bg=BG2, fg=FG_DIM,
                                    font=("Segoe UI", 8))
        self._sb_stopped.pack(side="left", padx=12)
        tk.Label(sb, text="│", bg=BG2, fg=BORDER,
                 font=("Segoe UI", 8)).pack(side="left")
        self._sb_time = tk.Label(sb, text="", bg=BG2, fg=FG_DIM,
                                 font=("Segoe UI", 8))
        self._sb_time.pack(side="left", padx=12)
        _Tooltip(self._sb_running, "จำนวน Bot ที่กำลังรันอยู่")
        _Tooltip(self._sb_stopped, "จำนวน Bot ที่หยุดอยู่")

        # ── Body: sidebar | content ──
        body = tk.Frame(parent, bg=BG)
        body.pack(fill="both", expand=True)

        # Sidebar
        side = tk.Frame(body, bg=BG2, width=168)
        side.pack(side="left", fill="y")
        side.pack_propagate(False)
        tk.Frame(body, bg=BORDER, width=1).pack(side="left", fill="y")

        # Sidebar header
        side_hdr = tk.Frame(side, bg=BG3, height=34)
        side_hdr.pack(fill="x")
        side_hdr.pack_propagate(False)
        tk.Label(side_hdr, text="NAVIGATION", bg=BG3, fg=FG_DIM,
                 font=("Segoe UI", 7, "bold")).pack(anchor="w", padx=14, pady=10)

        TAB_DEFS = [
            ("dashboard", "tab_dashboard", "⊞"),
            ("config",    "tab_config",    "⚙"),
            ("linkurl",   "tab_url",       "⛓"),
            ("history",   "tab_log",       "☰"),
            ("schedule",  "tab_schedule",  "⏱"),
        ]
        self._tab_btns = {}
        for tab_id, str_key, icon in TAB_DEFS:
            btn = tk.Button(
                side,
                text=f"  {icon}  {self._t(str_key)}",
                bg=BG2, fg=FG_DIM,
                font=("Segoe UI", 10),
                bd=0, cursor="hand2", relief="flat",
                anchor="w", padx=10, pady=9,
                activebackground=BG3, activeforeground=CYAN,
                command=lambda t=tab_id: self._switch_tab(t))
            btn.pack(fill="x", pady=1, padx=6)
            self._tab_btns[tab_id] = btn

        # ── ปุ่มเครื่องมือเสริม ──────────────────────────────────────────────
        tk.Frame(side, bg=BORDER, height=1).pack(fill="x", padx=8, pady=(6, 0))
        tk.Label(side, text="TOOLS", bg=BG2, fg=FG_DIM,
                 font=("Segoe UI", 7, "bold")).pack(anchor="w", padx=14, pady=(6, 2))
        btn_xmlsort = tk.Button(
            side,
            text="  🗂  คัดไอดีไทยนอก",
            bg=BG2, fg=FG_DIM,
            font=("Segoe UI", 10),
            bd=0, cursor="hand2", relief="flat",
            anchor="w", padx=10, pady=9,
            activebackground=BG2, activeforeground=FG_DIM,
            command=lambda: XMLSorterWindow(self.root))
        btn_xmlsort.pack(fill="x", pady=1, padx=6)

        # Fill the remaining sidebar space
        tk.Frame(side, bg=BG2).pack(fill="both", expand=True)
        tk.Frame(side, bg=BORDER, height=1).pack(fill="x", padx=8)

        # ── ปุ่มต่ออายุ ──
        # ── Content area ──
        self._content = tk.Frame(body, bg=BG)
        self._content.pack(side="left", fill="both", expand=True)

        self._pages = {}
        self._pages["dashboard"] = self._build_dashboard(self._content)
        self._pages["config"]    = self._build_editor(self._content, "config")
        self._pages["linkurl"]   = self._build_editor(self._content, "linkurl")
        self._pages["history"]   = self._build_history(self._content)
        self._pages["schedule"]  = self._build_schedule(self._content)

        self._switch_tab("dashboard")

    def _switch_tab(self, tab_id):
        self._current_tab = tab_id
        for tid, page in self._pages.items():
            page.pack_forget()
        self._pages[tab_id].pack(fill="both", expand=True)
        _tab_meta = {
            "dashboard": ("⊞", "tab_dashboard"),
            "config":    ("⚙", "tab_config"),
            "linkurl":   ("⛓", "tab_url"),
            "history":   ("☰",  "tab_log"),
            "schedule":  ("⏱", "tab_schedule"),
        }
        for tid, btn in self._tab_btns.items():
            active = (tid == tab_id)
            icon, str_key = _tab_meta[tid]
            btn.config(
                bg=BG3 if active else BG2,
                fg=CYAN if active else FG_DIM,
                text=f"  {icon}  {self._t(str_key)}")
        if tab_id == "config":   self._load_config_file()
        if tab_id == "linkurl":  self._load_linkurl_file()
        if tab_id == "history":  self._load_history()

    def _build_dashboard(self, parent) -> tk.Frame:
        frm = tk.Frame(parent, bg=BG)

        ctrl = tk.Frame(frm, bg=BG2, pady=8)
        ctrl.pack(fill="x")

        # Row 1 — Category / Mode selectors
        row1 = tk.Frame(ctrl, bg=BG2)
        row1.pack(fill="x", padx=12, pady=(0, 4))

        lbl_cat = tk.Label(row1, bg=BG2, fg=FG_DIM,
                           font=("Segoe UI", 9))
        self._reg(lbl_cat, "category")
        lbl_cat.config(text=self._t("category"))
        lbl_cat.pack(side="left")

        self._var_cat = tk.StringVar()
        cats = list(BOT_MENU.keys())
        self._cb_cat = ttk.Combobox(row1, textvariable=self._var_cat, values=cats,
                                    state="readonly", width=26,
                                    font=("Segoe UI", 9))
        self._cb_cat.pack(side="left", padx=(6, 14))
        self._cb_cat.current(0)
        self._cb_cat.bind("<<ComboboxSelected>>", self._on_cat_change)
        self._style_combobox()

        lbl_mode = tk.Label(row1, bg=BG2, fg=FG_DIM,
                            font=("Segoe UI", 9))
        self._reg(lbl_mode, "mode_lbl")
        lbl_mode.config(text=self._t("mode_lbl"))
        lbl_mode.pack(side="left")

        self._var_mode = tk.StringVar()
        self._cb_mode = ttk.Combobox(row1, textvariable=self._var_mode,
                                     state="readonly", width=34,
                                     font=("Segoe UI", 9))
        self._cb_mode.pack(side="left", padx=6)
        self._on_cat_change()

        # Row 2 — Action buttons
        row2 = tk.Frame(ctrl, bg=BG2)
        row2.pack(fill="x", padx=12, pady=2)

        def _abtn(parent, str_key, fg_color, cmd, width=None):
            kw = dict(bg=BG3, fg=fg_color,
                      font=("Segoe UI Semibold", 9),
                      bd=0, relief="flat", cursor="hand2",
                      activebackground="#2d333b",
                      activeforeground=fg_color,
                      command=cmd, pady=4)
            if width:
                kw["width"] = width
            b = tk.Button(parent, **kw)
            self._reg(b, str_key)
            b.config(text=self._t(str_key))
            return b

        _abtn(row2, "start_sel",  GREEN,  self._start_selected, 16).pack(side="left", padx=2)
        _abtn(row2, "stop_sel",   RED,    self._stop_selected,  16).pack(side="left", padx=2)
        _abtn(row2, "start_all",  GREEN,  self._start_all,      16).pack(side="left", padx=2)
        _abtn(row2, "stop_all",   RED,    self._stop_all,       16).pack(side="left", padx=2)
        tk.Frame(row2, bg=BG2, width=12).pack(side="left")
        _abtn(row2, "sel_all",    CYAN,   self._sel_all,        16).pack(side="left", padx=2)
        _abtn(row2, "desel",      FG_DIM, self._sel_none,       14).pack(side="left", padx=2)
        tk.Frame(row2, bg=BG2, width=12).pack(side="left")
        tk.Button(
            row2, text="  ⟳ Clear Process  ",
            bg=BG3, fg=ORANGE,
            font=("Segoe UI Semibold", 9),
            bd=0, relief="flat", cursor="hand2",
            activebackground="#2d333b", activeforeground=ORANGE, pady=4,
            command=self._run_clear_process).pack(side="left", padx=2)
        # View toggle (right-aligned)
        self._btn_view = tk.Button(
            row2, text="⊞ Cards", bg=BG3, fg=FG_DIM,
            font=("Segoe UI Semibold", 9), bd=0, relief="flat", cursor="hand2",
            activebackground="#2d333b", activeforeground=CYAN, pady=4,
            command=self._toggle_view_mode)
        self._btn_view.pack(side="right", padx=4)

        stats = tk.Frame(frm, bg=BG, pady=4)
        stats.pack(fill="x", padx=12)

        def _stat_badge(parent, str_key, val_txt, fg):
            grp = tk.Frame(parent, bg=BG)
            grp.pack(side="left", padx=8)
            lbl_k = tk.Label(grp, bg=BG, fg=FG_DIM, font=("Segoe UI", 8))
            self._reg(lbl_k, str_key)
            lbl_k.config(text=self._t(str_key))
            lbl_k.pack(side="left")
            lbl_v = tk.Label(grp, text=val_txt, bg=BG, fg=fg,
                             font=("Segoe UI Semibold", 9))
            lbl_v.pack(side="left", padx=(4, 0))
            return lbl_v

        self._lbl_total   = _stat_badge(stats, "stat_devices",  "0", FG_DIM)
        self._lbl_running = _stat_badge(stats, "stat_running",  "0", GREEN)
        self._lbl_sel     = _stat_badge(stats, "stat_selected", "0", CYAN)
        tk.Label(stats, text="|", bg=BG, fg=BORDER,
                 font=("Segoe UI", 8)).pack(side="left", padx=4)
        self._lbl_stat_heroes = _stat_badge(stats, "stat_heroes", "0", PURPLE)
        self._lbl_stat_gears  = _stat_badge(stats, "stat_gears",  "0", YELLOW)
        tk.Button(stats, text="↺", bg=BG, fg=FG_DIM,
                  font=("Segoe UI", 8), bd=0, relief="flat", cursor="hand2",
                  activebackground=BG, activeforeground=RED,
                  command=self._reset_stats).pack(side="left", padx=2)
        _Tooltip(self._lbl_stat_heroes.master, "จำนวนตัวละครที่เจอในเซสชั่นนี้")
        _Tooltip(self._lbl_stat_gears.master,  "จำนวนเกียร์ที่เจอในเซสชั่นนี้")

        self._ocr_warn_bar = tk.Frame(frm, bg="#1a1206", pady=4)
        self._ocr_warn_bar.pack(fill="x")
        _warn_inner = tk.Frame(self._ocr_warn_bar, bg="#1a1206")
        _warn_inner.pack()
        tk.Label(_warn_inner, text="⚠", bg="#1a1206", fg=ORANGE,
                 font=("Segoe UI", 10)).pack(side="left", padx=(0, 6))
        tk.Label(_warn_inner,
                 text="กรุณาทดสอบ OCR ก่อนใช้งาน — กดปุ่ม  ",
                 bg="#1a1206", fg=YELLOW,
                 font=("Segoe UI", 9)).pack(side="left")
        tk.Button(_warn_inner, text="OCR Check",
                  bg="#2a1e04", fg=ORANGE,
                  font=("Segoe UI Semibold", 9),
                  bd=1, relief="flat", cursor="hand2", padx=8, pady=1,
                  activebackground="#5a3d00", activeforeground=ORANGE,
                  command=self._run_ocr_check).pack(side="left")
        tk.Label(_warn_inner,
                 text="  ที่มุมขวาบน เพื่อเช็คว่า OCR ใช้งานได้",
                 bg="#1a1206", fg=YELLOW,
                 font=("Segoe UI", 9)).pack(side="left")
        tk.Button(_warn_inner, text="✕",
                  bg="#1a1206", fg="#666666",
                  font=("Segoe UI", 8), bd=0, relief="flat", cursor="hand2",
                  activebackground="#1a1206", activeforeground=RED, padx=4,
                  command=lambda: self._ocr_warn_bar.pack_forget()).pack(side="left", padx=(10, 0))

        tk.Frame(frm, bg=BORDER, height=1).pack(fill="x")

        # ── Content row: treeview (left) + log panel (right, toggleable) ──
        content_row = tk.Frame(frm, bg=BG)
        content_row.pack(fill="both", expand=True)

        # Left column: treeview + log header bar
        self._left_col = tk.Frame(content_row, bg=BG)
        self._left_col.pack(side="left", fill="both", expand=True)

        # ── TV Wrapper: ใส่ทั้ง list view และ card view ──
        self._tv_wrapper = tk.Frame(self._left_col, bg=BG)
        self._tv_wrapper.pack(fill="both", expand=True)

        # List view frame (default)
        self._tv_frame = tk.Frame(self._tv_wrapper, bg=BG)
        self._tv_frame.pack(fill="both", expand=True)
        tv_frame = self._tv_frame

        cols = ("sel", "idx", "serial", "status", "uptime", "mode")
        self._tv = ttk.Treeview(tv_frame, columns=cols, show="headings",
                                selectmode="browse", height=14)
        self._tv.heading("sel",    text=self._t("col_check"), anchor="center")
        self._tv.heading("idx",    text=self._t("col_no"),    anchor="center")
        self._tv.heading("serial", text=self._t("col_serial"), anchor="w")
        self._tv.heading("status", text=self._t("col_status"), anchor="center")
        self._tv.heading("uptime", text="Uptime",              anchor="center")
        self._tv.heading("mode",   text=self._t("col_mode"),   anchor="w")
        self._tv.column("sel",    width=36,  minwidth=30,  stretch=False, anchor="center")
        self._tv.column("idx",    width=48,  minwidth=40,  stretch=False, anchor="center")
        self._tv.column("serial", width=180, minwidth=140, stretch=True,  anchor="w")
        self._tv.column("status", width=80,  minwidth=60,  stretch=False, anchor="center")
        self._tv.column("uptime", width=76,  minwidth=60,  stretch=False, anchor="center")
        self._tv.column("mode",   width=200, minwidth=120, stretch=True,  anchor="w")
        self._style_treeview()

        sb = ttk.Scrollbar(tv_frame, orient="vertical", command=self._tv.yview)
        self._tv.configure(yscrollcommand=sb.set)
        self._tv.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self._tv.bind("<Button-1>",  self._on_tv_click)
        self._tv.bind("<Button-3>",  self._on_tv_right_click)

        # ── Card view (hidden by default, in same wrapper as tv_frame) ──
        self._card_outer = tk.Frame(self._tv_wrapper, bg=BG)
        _card_canvas = tk.Canvas(self._card_outer, bg=BG, highlightthickness=0)
        _card_vsb = ttk.Scrollbar(self._card_outer, orient="vertical",
                                  command=_card_canvas.yview)
        _card_canvas.configure(yscrollcommand=_card_vsb.set)
        self._card_inner = tk.Frame(_card_canvas, bg=BG)
        _cwin2 = _card_canvas.create_window((0, 0), window=self._card_inner, anchor="nw")
        self._card_inner.bind("<Configure>",
            lambda e: _card_canvas.configure(scrollregion=_card_canvas.bbox("all")))
        _card_canvas.bind("<Configure>",
            lambda e: _card_canvas.itemconfig(_cwin2, width=e.width))
        def _cmw(e): _card_canvas.yview_scroll(int(-1 * (e.delta / 120)), "units")
        self._card_outer.bind("<Enter>", lambda _: _card_canvas.bind_all("<MouseWheel>", _cmw))
        self._card_outer.bind("<Leave>", lambda _: _card_canvas.unbind_all("<MouseWheel>"))
        _card_vsb.pack(side="right", fill="y")
        _card_canvas.pack(side="left", fill="both", expand=True)
        self._card_canvas = _card_canvas
        # card_outer ไม่ pack ตอนนี้ — จะ pack เมื่อ toggle ไป card mode

        # ── Log toggle button — อยู่ใน status bar ขวาสุด ──
        self._btn_log_toggle = tk.Button(
            self._sb_frame, text="◀ LOG", bg=BG3, fg=CYAN,
            font=("Segoe UI", 8), bd=0, relief="flat",
            cursor="hand2", activebackground=BG3, activeforeground=CYAN,
            padx=6, pady=0, command=self._toggle_log_panel)
        self._btn_log_toggle.pack(side="right", padx=6)
        tk.Frame(self._sb_frame, bg=BORDER, width=1).pack(side="right", fill="y", pady=3)
        self._lbl_logfile = tk.Label(
            self._sb_frame, text="", bg=BG2, fg=FG_DIM,
            font=("Segoe UI", 7))
        self._lbl_logfile.pack(side="right", padx=6)
        self._update_logfile_label()

        # ── Right log panel (initially hidden) ──
        self._log_visible = False
        self._log_panel = tk.Frame(content_row, bg=BG2, width=420)
        self._log_panel.pack_propagate(False)

        _log_txt_frame = tk.Frame(self._log_panel, bg=BG2)
        _log_txt_frame.pack(fill="both", expand=True, padx=2, pady=2)
        _log_txt_frame.rowconfigure(0, weight=1)
        _log_txt_frame.columnconfigure(0, weight=1)

        self._log_box = tk.Text(
            _log_txt_frame, bg=BG2, fg=FG_DIM,
            font=("Consolas", 8),
            bd=0, relief="flat", state="disabled",
            wrap="none",               # ← ไม่ตัดบรรทัด
            cursor="arrow")
        vsb_log = ttk.Scrollbar(_log_txt_frame, orient="vertical",
                                command=self._log_box.yview)
        hsb_log = ttk.Scrollbar(_log_txt_frame, orient="horizontal",
                                command=self._log_box.xview)
        self._log_box.configure(yscrollcommand=vsb_log.set,
                                xscrollcommand=hsb_log.set)

        self._log_box.grid(row=0, column=0, sticky="nsew")
        vsb_log.grid(row=0, column=1, sticky="ns")
        hsb_log.grid(row=1, column=0, sticky="ew")

        self._log_box.tag_configure("log_error",   foreground="#ff6b6b")
        self._log_box.tag_configure("log_warn",     foreground="#f0c040")
        self._log_box.tag_configure("log_success",  foreground="#56d364")
        self._log_box.tag_configure("log_info",     foreground="#79c0ff")
        self._log_box.tag_configure("log_ocr",      foreground="#ffffff", font=("Consolas", 8, "bold"))
        self._log_box.tag_configure("log_dim",      foreground=FG_DIM)

        return frm

    def _style_combobox(self):
        style = ttk.Style()
        style.theme_use("default")
        style.configure("TCombobox",
                        fieldbackground=BG3, background=BG3,
                        foreground=CYAN, selectbackground=BG3,
                        selectforeground=CYAN, borderwidth=0)
        style.map("TCombobox", fieldbackground=[("readonly", BG3)])

    def _style_treeview(self):
        style = ttk.Style()
        style.theme_use("default")
        style.configure("Treeview",
                        background=BG2, foreground=FG,
                        fieldbackground=BG2, rowheight=28,
                        font=("Segoe UI", 9))
        style.configure("Treeview.Heading",
                        background=BG3, foreground=CYAN,
                        font=("Segoe UI Semibold", 9), relief="flat")
        style.map("Treeview",
                  background=[("selected", "#1a1a40")],
                  foreground=[("selected", CYAN)])
        self._tv.tag_configure("running",  foreground=GREEN)
        self._tv.tag_configure("stopped",  foreground=FG_DIM)
        self._tv.tag_configure("selected", background="#1a1a40", foreground=CYAN)

    def _on_cat_change(self, event=None):
        cat   = self._var_cat.get()
        items = BOT_MENU.get(cat, [])
        names = [name for name, _ in items]
        self._cb_mode["values"] = names
        if names:
            self._cb_mode.current(0)

    def _get_selected_mode_value(self) -> str:
        cat   = self._var_cat.get()
        name  = self._var_mode.get()
        items = BOT_MENU.get(cat, [])
        for n, v in items:
            if n == name:
                return v
        return name  # fallback: ใช้ชื่อเป็น value

    def _update_logfile_label(self):
        try:
            self._lbl_logfile.config(text=f"📄 {_be_date_logfile()}")
        except Exception:
            pass

    def _toggle_log_panel(self):
        """กดปุ่ม LOG → ไปหน้าประวัติโดยตรง"""
        self._switch_tab("history")

    def _refresh_devices(self):
        data = manager.get_status_json()

        running = 0
        for d in data:
            if d["status"] == 1:
                running += 1

        if self._view_mode == "list":
            for item in self._tv.get_children():
                self._tv.delete(item)
            for d in data:
                idx    = d["index"]
                serial = d["serial"]
                status = d["status"]
                mode   = _mode_display(d["mode"] or "-", self._lang)
                sel    = "✓" if idx in self._selection else " "
                st_txt = self._t("status_run") if status == 1 else self._t("status_stop")
                up_txt = _uptime_str(d.get("uptime", 0))
                tag    = "running" if status == 1 else "stopped"
                if idx in self._selection:
                    tag = "selected"
                self._tv.insert("", "end",
                                iid=str(idx),
                                values=(sel, idx, serial, st_txt, up_txt, mode),
                                tags=(tag,))
        else:
            self._update_card_view(data)

        self._lbl_total.config(  text=str(len(data)))
        self._lbl_running.config(text=str(running))
        self._lbl_sel.config(    text=str(len(self._selection)))

        # อัปเดต session stats badges — sync จาก stats.json โดยตรง
        if hasattr(self, "_lbl_stat_heroes"):
            try:
                with _stats_json_lock:
                    if os.path.exists(STATS_PATH):
                        with open(STATS_PATH, 'r', encoding='utf-8') as _sf:
                            _sd = json.load(_sf)
                        self._stats = _sd
            except Exception:
                pass
            total_h = sum(self._stats.get("heroes", {}).values())
            total_g = sum(self._stats.get("gears", {}).values())
            self._lbl_stat_heroes.config(text=str(total_h))
            self._lbl_stat_gears.config(text=str(total_g))


        # อัปเดต status bar
        stopped = len(data) - running
        if hasattr(self, "_sb_running"):
            import datetime as _dt
            self._sb_running.config(text=f"● {running} รัน")
            self._sb_stopped.config(text=f"○ {stopped} หยุด")
            self._sb_time.config(text=f"🕐 {_dt.datetime.now().strftime('%H:%M:%S')}")

        self._refresh_logs()

    def _log_line_tag(self, line: str) -> str:
        l = line.lower()
        if any(k in l for k in ("error", "crash", "failed", "critical", "timeout", "adb command failed")):
            return "log_error"
        if any(k in l for k in ("[warn]", "warning", "ล้มเหลว", "not_found", "หยุดทำงาน", "หน่วง → restart")):
            return "log_warn"
        if any(k in line for k in ("★ [FOUND", "สำเร็จ", "✅", "เริ่มแล้ว", "ปกติดี", "boot เสร็จ")):
            return "log_success"
        if " OCR " in line or "] OCR" in line:
            return "log_ocr"
        if any(k in line for k in ("[SCHEDULER]", "[SMART]", "[MUMU]", "[System]")):
            return "log_info"
        return "log_dim"

    def _refresh_logs(self):
        if self._log_paused:
            return
        lines = _gui_log.get_lines(50)
        h = hash(tuple(lines))
        if h != self._log_last_hash:
            self._log_last_hash = h
            self._log_box.config(state="normal")
            self._log_box.delete("1.0", "end")
            for line in reversed(lines):
                self._log_box.insert("end", line + "\n", self._log_line_tag(line))
            self._log_box.config(state="disabled")
            self._log_box.see("end")

        # auto-refresh history tab เมื่อดูไฟล์ของวันนี้
        if self._current_tab == "history" and hasattr(self, "_log_current_file"):
            today = os.path.join(LOG_DIR, _be_date_logfile())
            if self._log_current_file == today:
                try:
                    mtime = os.path.getmtime(today)
                    if mtime != getattr(self, "_log_mtime", None):
                        self._log_mtime = mtime
                        self._load_log_file(today)
                except Exception:
                    pass

        # stats ถูกอัปเดตผ่าน _increment_stats_json() โดยตรงแล้ว

    def _on_tv_click(self, event):
        region = self._tv.identify_region(event.x, event.y)
        row    = self._tv.identify_row(event.y)
        if not row:
            return
        idx = int(row)
        if idx in self._selection:
            self._selection.discard(idx)
        else:
            self._selection.add(idx)
        self._refresh_devices()

    def _on_tv_right_click(self, event):
        row = self._tv.identify_row(event.y)
        if not row:
            return
        idx = int(row)
        menu = tk.Menu(self.root, tearoff=0, bg=BG3, fg=FG,
                       activebackground="#1a1a40", activeforeground=CYAN,
                       relief="flat", bd=0, font=("Segoe UI", 9))
        d_info = next((d for d in manager.get_status_json() if d["index"] == idx), None)
        is_running = d_info and d_info["status"] == 1

        def _start():
            mode = self._get_selected_mode_value()
            manager.start_bot(idx, mode)
            self._refresh_devices()
            self._toast(f"▶ BOT {idx} เริ่มแล้ว")

        def _stop():
            manager.stop_bot(idx)
            self._refresh_devices()
            self._toast(f"■ BOT {idx} หยุดแล้ว")

        def _restart():
            mode = manager.bot_modes.get(idx) or self._get_selected_mode_value()
            manager.stop_bot(idx)
            self.root.after(800, lambda: (manager.start_bot(idx, mode),
                                          self._refresh_devices(),
                                          self._toast(f"↺ BOT {idx} restart แล้ว")))

        menu.add_command(label=f"  BOT {idx} — {(d_info or {}).get('serial','')[:22]}",
                         state="disabled", font=("Segoe UI Semibold", 9))
        menu.add_separator()
        if not is_running:
            menu.add_command(label="  ▶  Start",   command=_start)
        if is_running:
            menu.add_command(label="  ■  Stop",    command=_stop)
            menu.add_command(label="  ↺  Restart", command=_restart)
        menu.tk_popup(event.x_root, event.y_root)

    def _start_selected(self):
        mode = self._get_selected_mode_value()
        if not self._selection:
            messagebox.showwarning(self._t("no_sel_title"), self._t("no_sel_warn"))
            return
        for idx in list(self._selection):
            ok, msg = manager.start_bot(idx, mode)
            if not ok:
                print(f"[GUI] start_bot #{idx}: {msg}")
        self._refresh_devices()

    def _stop_selected(self):
        for idx in list(self._selection):
            manager.stop_bot(idx)
        self._refresh_devices()

    def _start_all(self):
        mode = self._get_selected_mode_value()
        for d in manager.get_status_json():
            manager.start_bot(d["index"], mode)
        self._refresh_devices()

    def _stop_all(self):
        for d in manager.get_status_json():
            manager.stop_bot(d["index"])
        self._refresh_devices()

    def _sel_all(self):
        self._selection = {d["index"] for d in manager.get_status_json()}
        self._refresh_devices()

    def _sel_none(self):
        self._selection.clear()
        self._refresh_devices()

    def _start_refresh(self):
        def _loop():
            self._refresh_devices()
            self._refresh_job = self.root.after(3000, _loop)
        _loop()

    def _build_editor(self, parent, kind: str) -> tk.Frame:
        frm = tk.Frame(parent, bg=BG)

        hdr = tk.Frame(frm, bg=BG2, height=30)
        hdr.pack(fill="x")
        hdr.pack_propagate(False)
        file_name = "config.ini" if kind == "config" else "LinkURL.ini"
        path_str  = CONFIG_PATH   if kind == "config" else LINKURL_PATH
        tk.Label(hdr, text=f"  ▸ {file_name}   {path_str}",
                 bg=BG2, fg=FG_DIM, font=("Segoe UI", 8)).pack(side="left", pady=4)

        _mode    = ["visual"]
        _widgets = {}

        raw_frm = tk.Frame(frm, bg=BG)
        txt = scrolledtext.ScrolledText(
            raw_frm, bg=BG2, fg=GREEN, insertbackground=CYAN,
            font=("Consolas", 9), bd=0, relief="flat",
            selectbackground=BG3, selectforeground=FG,
            undo=True, maxundo=50)
        txt.pack(fill="both", expand=True)

        # ── Visual panel (scrollable canvas) ──
        vis_outer = tk.Frame(frm, bg=BG)
        canvas    = tk.Canvas(vis_outer, bg=BG, highlightthickness=0)
        vsb       = ttk.Scrollbar(vis_outer, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=vsb.set)
        vis_inner = tk.Frame(canvas, bg=BG)
        _cwin     = canvas.create_window((0, 0), window=vis_inner, anchor="nw")

        vis_inner.bind("<Configure>", lambda e: canvas.configure(
            scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfig(_cwin, width=e.width))

        def _mw(e):
            canvas.yview_scroll(int(-1 * (e.delta / 120)), "units")

        def _bind_mw(_=None):
            canvas.bind_all("<MouseWheel>", _mw)
        def _unbind_mw(_=None):
            canvas.unbind_all("<MouseWheel>")

        def _click_unfocus(_=None):
            canvas.focus_set()

        for w in (vis_outer, canvas, vis_inner):
            w.bind("<Enter>", _bind_mw)
            w.bind("<Leave>", _unbind_mw)
            w.bind("<Button-1>", _click_unfocus)

        vsb.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)

        if kind == "config":
            self._build_vis_config(vis_inner, _widgets)
        else:
            self._build_vis_linkurl(vis_inner, _widgets)

        # ── Preset bar (config.ini เท่านั้น) ──
        if kind == "config":
            os.makedirs(PRESETS_DIR, exist_ok=True)
            preset_bar = tk.Frame(frm, bg=BG2, pady=3)
            preset_bar.pack(fill="x")
            tk.Label(preset_bar, text="  Preset:", bg=BG2, fg=FG_DIM,
                     font=("Segoe UI", 8)).pack(side="left", padx=(4, 0))
            self._preset_var = tk.StringVar()
            self._cb_preset  = ttk.Combobox(
                preset_bar, textvariable=self._preset_var,
                state="readonly", width=18, font=("Segoe UI", 8))
            self._cb_preset.pack(side="left", padx=4)
            self._refresh_presets()

            def _load_preset_click():
                name = self._preset_var.get()
                if not name:
                    self._toast("เลือก Preset ก่อน", color=YELLOW)
                    return
                src = os.path.join(PRESETS_DIR, f"{name}.ini")
                if os.path.exists(src):
                    shutil.copy2(src, CONFIG_PATH)
                    if _mode[0] == "visual":
                        self._load_vis("config", _widgets)
                    else:
                        self._load_editor("config", txt)
                    self._toast(f"✔ โหลด '{name}' แล้ว")
                else:
                    self._toast(f"✗ ไม่พบ preset '{name}'", color=RED)

            def _save_preset_click():
                self._show_save_preset_dialog(_mode, _widgets, txt)

            def _del_preset_click():
                name = self._preset_var.get()
                if not name:
                    self._toast("เลือก Preset ก่อน", color=YELLOW)
                    return
                p = os.path.join(PRESETS_DIR, f"{name}.ini")
                if os.path.exists(p):
                    os.remove(p)
                    self._refresh_presets()
                    self._toast(f"✔ ลบ '{name}' แล้ว", color=RED)
                else:
                    self._toast(f"✗ ไม่พบ preset '{name}'", color=RED)

            def _pbtn(text, fg_col, cmd):
                return tk.Button(
                    preset_bar, text=text, bg=BG3, fg=fg_col,
                    font=("Segoe UI", 8), bd=0, relief="flat", cursor="hand2",
                    padx=6, pady=2,
                    activebackground="#2d333b", activeforeground=fg_col,
                    command=cmd)
            _pbtn("📥 Load",    CYAN,  _load_preset_click).pack(side="left", padx=2)
            _pbtn("💾 Save As", GREEN, _save_preset_click).pack(side="left", padx=2)
            _pbtn("🗑 ลบ",     RED,   _del_preset_click).pack(side="left", padx=2)

        btn_bar = tk.Frame(frm, bg=BG, pady=6)
        btn_bar.pack(fill="x", padx=10)

        def _save():
            if _mode[0] == "visual":
                self._save_vis(kind, _widgets)
            else:
                self._save_editor(kind, txt)

        def _reload():
            if _mode[0] == "visual":
                self._load_vis(kind, _widgets)
            else:
                self._load_editor(kind, txt)
            self._toast("↺ โหลดข้อมูลแล้ว", color=CYAN)

        def _switch_mode():
            if _mode[0] == "visual":
                vis_outer.pack_forget()
                raw_frm.pack(fill="both", expand=True)
                self._load_editor(kind, txt)
                _mode[0] = "raw"
                btn_mode.config(text="🎛 Visual", fg=CYAN)
            else:
                raw_frm.pack_forget()
                vis_outer.pack(fill="both", expand=True)
                self._load_vis(kind, _widgets)
                _mode[0] = "visual"
                btn_mode.config(text="✎ Raw", fg=FG_DIM)

        btn_mode = tk.Button(
            hdr, text="✎ Raw", bg=BG3, fg=FG_DIM,
            font=("Segoe UI", 8), bd=0, relief="flat", cursor="hand2",
            activebackground=BG3, activeforeground=CYAN,
            padx=8, pady=0, command=_switch_mode)
        btn_mode.pack(side="right", padx=6)

        def _ebtn(str_key, fg_color, cmd):
            b = tk.Button(btn_bar, bg=BG3, fg=fg_color,
                          font=("Segoe UI Semibold", 9),
                          bd=0, relief="flat", cursor="hand2",
                          padx=14, pady=5,
                          activebackground="#2d333b", activeforeground=fg_color,
                          command=cmd)
            self._reg(b, str_key)
            b.config(text=self._t(str_key))
            return b

        _ebtn("save_btn",   GREEN_B, _save).pack(side="left", padx=4)
        _ebtn("reload_btn", CYAN,    _reload).pack(side="left", padx=4)

        # Start in visual mode
        vis_outer.pack(fill="both", expand=True)

        setattr(self, f"_txt_{kind}",      txt)
        setattr(self, f"_vis_{kind}",      _widgets)
        setattr(self, f"_mode_{kind}",     _mode)
        setattr(self, f"_load_vis_{kind}", lambda: self._load_vis(kind, _widgets))

        def _on_ctrl_s(_):
            if self._current_tab == kind:
                _save()
        def _on_ctrl_r(_):
            if self._current_tab == kind:
                _reload()
        self.root.bind("<Control-s>", _on_ctrl_s, add="+")
        self.root.bind("<Control-r>", _on_ctrl_r, add="+")

        return frm

    # ── Visual builder: config.ini ──────────────────────────────────────────
    def _build_vis_config(self, container, widgets):
        PAD = {"padx": 14, "pady": 3}

        def _sec(title):
            tk.Frame(container, bg=BORDER, height=1).pack(fill="x", padx=10, pady=(10, 0))
            tk.Label(container, text=title, bg=BG, fg=CYAN,
                     font=("Segoe UI Semibold", 9)).pack(anchor="w", padx=14, pady=(4, 2))

        def _toggle(key, label):
            row = tk.Frame(container, bg=BG)
            row.pack(fill="x", **PAD)
            tk.Label(row, text=label, bg=BG, fg=FG,
                     font=("Segoe UI", 9), width=32, anchor="w").pack(side="left")
            var = tk.IntVar(value=0)
            widgets[key] = var
            btn = tk.Button(row, bg=BG3, bd=0, relief="flat",
                            cursor="hand2", font=("Segoe UI", 9), width=10)
            def _upd(b=btn, v=var):
                if v.get():
                    b.config(text="● เปิด", fg=GREEN,  bg="#1a2e1a",
                             activebackground="#1a2e1a", activeforeground=GREEN)
                else:
                    b.config(text="○ ปิด",  fg=FG_DIM, bg=BG3,
                             activebackground=BG3, activeforeground=FG_DIM)
            def _click(v=var, upd=_upd):
                v.set(0 if v.get() else 1); upd()
            btn.config(command=_click)
            var.trace_add("write", lambda *_: _upd())
            _upd()
            btn.pack(side="left", padx=6)

        def _num(key, label, mn=0, mx=9999, is_float=False):
            row = tk.Frame(container, bg=BG)
            row.pack(fill="x", **PAD)
            tk.Label(row, text=label, bg=BG, fg=FG,
                     font=("Segoe UI", 9), width=32, anchor="w").pack(side="left")
            var = tk.StringVar(value="0")
            widgets[key] = var
            if is_float:
                ent = tk.Entry(row, textvariable=var, width=10, bg=BG3, fg=FG,
                               insertbackground=CYAN, relief="flat",
                               font=("Segoe UI", 9))
                ent.pack(side="left", padx=6, ipady=3)
            else:
                sp = tk.Spinbox(row, textvariable=var, from_=mn, to=mx, width=9,
                                bg=BG3, fg=FG, insertbackground=CYAN,
                                buttonbackground=BG3, relief="flat",
                                font=("Segoe UI", 9))
                sp.pack(side="left", padx=6)

        # ── Section: Port & System ──
        _sec("⚙️  พอร์ต & ระบบ")
        _num("server_port",  "ADB Server Port",           1, 65535)
        _num("grouprun",     "จอต่อรอบที่รัน (grouprun)",        1, 40)
        _num("delaybot",     "Delay บอท (วินาที)",          0, 30,  is_float=True)
        _num("stage_loop",     "REID&GENID ปรับเยอะแก้เน็ตช้า",         100, 400)

        # ── Section: Log ──
        _sec("📋  Log & Debug")
        _toggle("showlog_action",         "โชว์ Log Action")
        _toggle("log_scan",              "โชว์ Log สแกน")
        _toggle("log_succes",            "โชว์ Log เฉพาะเจอ ตัว/เกียร์")

        # ── Section: Random & Gacha ──
        _sec("🎲  การสุ่ม & กาชา")
        _toggle("ruby_use",              "ใช้สุ่มด้วยบี้  (ruby_use)")
        _toggle("scanname0_or_scanpic1", "สแกนด้วยภาพ[สุ่มตัว]  (1=ภาพ  0=ชื่อ)")
        _num("max_loop",     "Max Loop สแกน",              1, 5)
        _num("count_random", "จำนวนรอบสุ่ม  (count_random)", 1, 9999)
        _num("gachaselect",  "เลือกตู้กาชา  (1-7)",          1, 7)

        # ── Section: Hero conditions ──
        _sec("🦸  เงื่อนไขตัวละคร")
        tk.Label(container,
                 text="  + เจอคำนี้  |  - ไม่เอาคำนี้  |  = ชื่อที่แสดงผล",
                 bg=BG, fg=FG_DIM, font=("Segoe UI", 8)).pack(anchor="w", padx=14)

        hw_row = tk.Frame(container, bg=BG)
        hw_row.pack(fill="x", padx=14, pady=(4, 2))
        tk.Label(hw_row, text="จำนวนเงื่อนไข  (herowant)",
                 bg=BG, fg=FG, font=("Segoe UI", 9), width=32, anchor="w").pack(side="left")
        hero_count_var = tk.StringVar(value="9")
        widgets["herowant"] = hero_count_var
        tk.Spinbox(hw_row, textvariable=hero_count_var, from_=1, to=20, width=5,
                   bg=BG3, fg=FG, buttonbackground=BG3, relief="flat",
                   font=("Segoe UI", 9)).pack(side="left", padx=6)

        # column header
        hdr_row = tk.Frame(container, bg=BG)
        hdr_row.pack(fill="x", padx=14, pady=(2, 0))
        tk.Label(hdr_row, text="#",   bg=BG, fg=FG_DIM, font=("Segoe UI", 8), width=4).pack(side="left")
        tk.Label(hdr_row, text="เงื่อนไข  (word1+word2 หรือ -word)",
                 bg=BG, fg=FG_DIM, font=("Segoe UI", 8), width=30).pack(side="left")
        tk.Label(hdr_row, text="= ชื่อที่แสดง",
                 bg=BG, fg=FG_DIM, font=("Segoe UI", 8)).pack(side="left", padx=(10, 0))

        hero_rows_frm = tk.Frame(container, bg=BG)
        hero_rows_frm.pack(fill="x", padx=14, pady=(0, 4))
        _hero_ent: Dict[int, tuple] = {}
        widgets["_hero_ent"] = _hero_ent

        def _rebuild_hero(n: int):
            saved = {i: (cv.get(), lv.get()) for i, (cv, lv) in _hero_ent.items()}
            for w in hero_rows_frm.winfo_children():
                w.destroy()
            _hero_ent.clear()
            for i in range(1, n + 1):
                r = tk.Frame(hero_rows_frm, bg=BG)
                r.pack(fill="x", pady=1)
                tk.Label(r, text=f"{i}.", bg=BG, fg=FG_DIM,
                         font=("Consolas", 9), width=4).pack(side="left")
                cv = tk.StringVar(value=saved.get(i, ("", ""))[0])
                lv = tk.StringVar(value=saved.get(i, ("", ""))[1])
                tk.Entry(r, textvariable=cv, bg=BG3, fg=FG,
                         insertbackground=CYAN, relief="flat",
                         font=("Consolas", 9), width=28).pack(
                             side="left", ipady=3, padx=(0, 2))
                tk.Label(r, text="=", bg=BG, fg=CYAN,
                         font=("Segoe UI", 10)).pack(side="left", padx=2)
                tk.Entry(r, textvariable=lv, bg=BG3, fg=GREEN,
                         insertbackground=CYAN, relief="flat",
                         font=("Consolas", 9), width=16).pack(
                             side="left", ipady=3, padx=(0, 4))
                _hero_ent[i] = (cv, lv)

        _rebuild_hero(9)

        def _hero_count_changed(*_):
            try:
                _rebuild_hero(max(1, min(20, int(hero_count_var.get()))))
            except ValueError:
                pass
        hero_count_var.trace_add("write", _hero_count_changed)

        # ── Section: Gear conditions ──
        _sec("⚙️  เงื่อนไขเกียร์")
        tk.Label(container,
                 text="  + เจอคำนี้  |  - ไม่เอาคำนี้  |  = ชื่อที่แสดงผล",
                 bg=BG, fg=FG_DIM, font=("Segoe UI", 8)).pack(anchor="w", padx=14)

        gw_row = tk.Frame(container, bg=BG)
        gw_row.pack(fill="x", padx=14, pady=(4, 2))
        tk.Label(gw_row, text="จำนวนเงื่อนไข  (gearwant)",
                 bg=BG, fg=FG, font=("Segoe UI", 9), width=32, anchor="w").pack(side="left")
        gear_count_var = tk.StringVar(value="5")
        widgets["gearwant"] = gear_count_var
        tk.Spinbox(gw_row, textvariable=gear_count_var, from_=1, to=20, width=5,
                   bg=BG3, fg=FG, buttonbackground=BG3, relief="flat",
                   font=("Segoe UI", 9)).pack(side="left", padx=6)

        ghdr_row = tk.Frame(container, bg=BG)
        ghdr_row.pack(fill="x", padx=14, pady=(2, 0))
        tk.Label(ghdr_row, text="#",   bg=BG, fg=FG_DIM, font=("Segoe UI", 8), width=4).pack(side="left")
        tk.Label(ghdr_row, text="เงื่อนไข  (word1+word2 หรือ -word)",
                 bg=BG, fg=FG_DIM, font=("Segoe UI", 8), width=30).pack(side="left")
        tk.Label(ghdr_row, text="= ชื่อที่แสดง",
                 bg=BG, fg=FG_DIM, font=("Segoe UI", 8)).pack(side="left", padx=(10, 0))

        gear_rows_frm = tk.Frame(container, bg=BG)
        gear_rows_frm.pack(fill="x", padx=14, pady=(0, 4))
        _gear_ent: Dict[int, tuple] = {}
        widgets["_gear_ent"] = _gear_ent

        def _rebuild_gear(n: int):
            saved = {i: (cv.get(), lv.get()) for i, (cv, lv) in _gear_ent.items()}
            for w in gear_rows_frm.winfo_children():
                w.destroy()
            _gear_ent.clear()
            for i in range(1, n + 1):
                r = tk.Frame(gear_rows_frm, bg=BG)
                r.pack(fill="x", pady=1)
                tk.Label(r, text=f"{i}.", bg=BG, fg=FG_DIM,
                         font=("Consolas", 9), width=4).pack(side="left")
                cv = tk.StringVar(value=saved.get(i, ("", ""))[0])
                lv = tk.StringVar(value=saved.get(i, ("", ""))[1])
                tk.Entry(r, textvariable=cv, bg=BG3, fg=FG,
                         insertbackground=CYAN, relief="flat",
                         font=("Consolas", 9), width=28).pack(
                             side="left", ipady=3, padx=(0, 2))
                tk.Label(r, text="=", bg=BG, fg=CYAN,
                         font=("Segoe UI", 10)).pack(side="left", padx=2)
                tk.Entry(r, textvariable=lv, bg=BG3, fg=GREEN,
                         insertbackground=CYAN, relief="flat",
                         font=("Consolas", 9), width=16).pack(
                             side="left", ipady=3, padx=(0, 4))
                _gear_ent[i] = (cv, lv)

        _rebuild_gear(5)

        def _gear_count_changed(*_):
            try:
                _rebuild_gear(max(1, min(20, int(gear_count_var.get()))))
            except ValueError:
                pass
        gear_count_var.trace_add("write", _gear_count_changed)

        tk.Frame(container, bg=BG, height=20).pack()

    # ── Visual builder: LinkURL.ini ─────────────────────────────────────────
    def _build_vis_linkurl(self, container, widgets):
        PAD = {"padx": 14, "pady": 6}

        def _sec(title):
            tk.Frame(container, bg=BORDER, height=1).pack(fill="x", padx=10, pady=(12, 0))
            tk.Label(container, text=title, bg=BG, fg=CYAN,
                     font=("Segoe UI Semibold", 9)).pack(anchor="w", padx=14, pady=(4, 2))

        def _url_row(key, label, hint=""):
            row = tk.Frame(container, bg=BG)
            row.pack(fill="x", **PAD)
            hdr_r = tk.Frame(row, bg=BG)
            hdr_r.pack(fill="x")
            tk.Label(hdr_r, text=label, bg=BG, fg=FG,
                     font=("Segoe UI", 9)).pack(side="left")
            if hint:
                tk.Label(hdr_r, text=f"  {hint}", bg=BG, fg=FG_DIM,
                         font=("Segoe UI", 8)).pack(side="left")
            var = tk.StringVar()
            widgets[key] = var
            ent = tk.Entry(row, textvariable=var, bg=BG3, fg=FG,
                           insertbackground=CYAN, relief="flat",
                           font=("Consolas", 9))
            ent.pack(fill="x", ipady=4, padx=0, pady=(2, 0))

        _sec("🔔  Discord")
        _url_row("discord_webhook", "Webhook URL",
                 "(ใส่ 0 เพื่อปิด)")

        _sec("📂  MuMu Path")
        _url_row("pathmumu", "MuMu Install Path",
                 "(เช่น C:\\Program Files\\Netease\\MuMuPlayer\\nx_main)")

        _sec("🌐  URLs (url01 – url05)")
        for i in range(1, 6):
            _url_row(f"url0{i}", f"URL 0{i}", "(ใส่ 0 เพื่อปิด)")

        tk.Frame(container, bg=BG, height=20).pack()

    # ── Load / Save visual widgets ──────────────────────────────────────────
    def _load_vis(self, kind: str, widgets: dict):
        path = CONFIG_PATH if kind == "config" else LINKURL_PATH
        cfg  = configparser.ConfigParser()
        cfg.read(path, encoding="utf-8")

        def _get(key: str, default: str = "") -> str:
            for sec in cfg.sections():
                if cfg.has_option(sec, key):
                    return cfg.get(sec, key)
            return default

        if kind == "config":
            for key, wgt in widgets.items():
                if key.startswith("_"):
                    continue
                raw = _get(key, "")
                if isinstance(wgt, tk.IntVar):
                    try:
                        wgt.set(int(raw))
                    except Exception:
                        wgt.set(0)
                elif isinstance(wgt, tk.StringVar):
                    wgt.set(raw)

            # hero entries
            hero_ent = widgets.get("_hero_ent", {})
            for i, (cv, lv) in hero_ent.items():
                raw = _get(f"name{i}", "")
                idx = raw.rfind("=")
                cv.set(raw[:idx] if idx >= 0 else raw)
                lv.set(raw[idx + 1:] if idx >= 0 else "")

            # gear entries
            gear_ent = widgets.get("_gear_ent", {})
            for i, (cv, lv) in gear_ent.items():
                raw = _get(f"gear{i}", "")
                idx = raw.rfind("=")
                cv.set(raw[:idx] if idx >= 0 else raw)
                lv.set(raw[idx + 1:] if idx >= 0 else "")

        else:  # linkurl
            for key, wgt in widgets.items():
                raw = _get(key, "")
                if isinstance(wgt, tk.StringVar):
                    wgt.set("" if raw == "0" else raw)

    def _validate_config(self, widgets: dict) -> list:
        """ตรวจสอบค่า config ก่อน save — คืน list ข้อผิดพลาด (ว่าง = OK)"""
        errs = []
        def _num(key, label, mn, mx, is_float=False):
            var = widgets.get(key)
            if var is None:
                return
            try:
                v = float(var.get()) if is_float else int(var.get())
                if v < mn or v > mx:
                    errs.append(f"{label}: ต้องอยู่ระหว่าง {mn}–{mx}")
            except (ValueError, TypeError):
                errs.append(f"{label}: ต้องเป็นตัวเลข")
        _num("server_port",  "ADB Server Port",    1,   65535)
        _num("grouprun",     "grouprun",            1,   999)
        _num("delaybot",     "Delay บอท",           0,   30,   is_float=True)
        _num("stage_loop",   "stage_loop",          100, 9999)
        _num("max_loop",     "max_loop",            1,   999)
        _num("count_random", "count_random",        1,   9999)
        _num("gachaselect",  "gachaselect",         1,   7)
        _num("herowant",     "herowant",            1,   20)
        _num("gearwant",     "gearwant",            1,   20)
        return errs

    def _save_vis(self, kind: str, widgets: dict):
        if kind == "config":
            errs = self._validate_config(widgets)
            if errs:
                self._toast("✗ " + errs[0], color=RED)
                return

        path = CONFIG_PATH if kind == "config" else LINKURL_PATH
        try:
            with open(path, "r", encoding="utf-8") as f:
                lines = f.readlines()
        except Exception:
            lines = []

        updates: Dict[str, str] = {}

        if kind == "config":
            for key, wgt in widgets.items():
                if key.startswith("_"):
                    continue
                if isinstance(wgt, (tk.IntVar, tk.StringVar)):
                    updates[key.lower()] = str(wgt.get())
            for i, (cv, lv) in widgets.get("_hero_ent", {}).items():
                c, l = cv.get().strip(), lv.get().strip()
                updates[f"name{i}"] = f"{c}={l}" if l else c
            for i, (cv, lv) in widgets.get("_gear_ent", {}).items():
                c, l = cv.get().strip(), lv.get().strip()
                updates[f"gear{i}"] = f"{c}={l}" if l else c
        else:
            for key, wgt in widgets.items():
                if isinstance(wgt, tk.StringVar):
                    v = wgt.get().strip()
                    updates[key.lower()] = v if v else "0"

        # Rewrite lines preserving comments
        new_lines = []
        written   = set()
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

        # Append keys not yet in file
        for k, v in updates.items():
            if k not in written:
                new_lines.append(f"{k}={v}\n")

        try:
            with open(path, "w", encoding="utf-8") as f:
                f.writelines(new_lines)
            manager.log(f"{'Config' if kind=='config' else 'LinkURL'} saved.")
            self._toast(f"✔ {self._t('saved_ok')}")
        except Exception as e:
            self._toast(f"✗ {e}", color=RED)

    # ── Raw editor helpers (unchanged) ──────────────────────────────────────
    def _load_editor(self, kind, txt):
        path = CONFIG_PATH if kind == "config" else LINKURL_PATH
        try:
            with open(path, "r", encoding="utf-8") as f:
                content = f.read()
            txt.delete("1.0", "end")
            txt.insert("1.0", content)
        except Exception as e:
            messagebox.showerror("Error", str(e))

    def _save_editor(self, kind, txt):
        path = CONFIG_PATH if kind == "config" else LINKURL_PATH
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(txt.get("1.0", "end-1c"))
            manager.log(f"{'Config' if kind=='config' else 'LinkURL'} saved via GUI.")
            self._toast(f"✔ {self._t('saved_ok')}")
        except Exception as e:
            self._toast(f"✗ {e}", color=RED)

    def _load_config_file(self):
        if getattr(self, "_mode_config", ["visual"])[0] == "visual":
            fn = getattr(self, "_load_vis_config", None)
            if fn:
                fn()
        else:
            self._load_editor("config", self._txt_config)

    def _load_linkurl_file(self):
        if getattr(self, "_mode_linkurl", ["visual"])[0] == "visual":
            fn = getattr(self, "_load_vis_linkurl", None)
            if fn:
                fn()
        else:
            self._load_editor("linkurl", self._txt_linkurl)

    def _build_history(self, parent) -> tk.Frame:
        frm = tk.Frame(parent, bg=BG)

        # ── Top: search bar ──
        top = tk.Frame(frm, bg=BG2, height=36)
        top.pack(fill="x")
        top.pack_propagate(False)
        tk.Label(top, text="  🔍", bg=BG2, fg=FG_DIM,
                 font=("Segoe UI", 9)).pack(side="left", pady=8)
        self._log_search_var = tk.StringVar()
        self._log_search_var.trace_add("write", lambda *_: self._filter_log())
        ent = tk.Entry(top, textvariable=self._log_search_var,
                       bg=BG3, fg=FG, insertbackground=CYAN,
                       font=("Segoe UI", 9), bd=0, relief="flat", width=30)
        ent.pack(side="left", ipady=5, padx=4)
        tk.Button(top, text="✕", bg=BG2, fg=FG_DIM, font=("Segoe UI", 9),
                  bd=0, relief="flat", cursor="hand2",
                  activebackground=BG2, activeforeground=RED,
                  command=lambda: self._log_search_var.set("")).pack(side="left")
        tk.Frame(top, bg=BORDER, width=1).pack(side="left", fill="y", pady=6, padx=6)
        tk.Label(top, text="แสดง:", bg=BG2, fg=FG_DIM,
                 font=("Segoe UI", 9)).pack(side="left")
        self._log_filter_var = tk.StringVar(value="ทั้งหมด")
        _FILTER_OPTIONS = ["ทั้งหมด", "OCR", "Found Hero", "Found Gear", "Error / Crash"]
        cb = ttk.Combobox(top, textvariable=self._log_filter_var,
                          values=_FILTER_OPTIONS, state="readonly",
                          width=14, font=("Segoe UI", 9))
        cb.pack(side="left", padx=6, ipady=2)
        cb.bind("<<ComboboxSelected>>", lambda *_: self._filter_log())
        self._lbl_log_count = tk.Label(top, text="", bg=BG2, fg=FG_DIM,
                                       font=("Segoe UI", 8))
        self._lbl_log_count.pack(side="left", padx=10)
        tk.Button(top, text="  ⬇ Export  ", bg=BG3, fg=CYAN,
                  font=("Segoe UI Semibold", 8), bd=0, relief="flat",
                  cursor="hand2", padx=6,
                  activebackground=BORDER, activeforeground=CYAN,
                  command=self._export_log).pack(side="right", padx=8, pady=6)
        self._log_autoscroll = True
        self._btn_autoscroll = tk.Button(
            top, text="⏸ Auto-scroll", bg=BG3, fg=GREEN,
            font=("Segoe UI Semibold", 8), bd=0, relief="flat",
            cursor="hand2", padx=6,
            activebackground=BORDER, activeforeground=GREEN,
            command=self._toggle_autoscroll)
        self._btn_autoscroll.pack(side="right", padx=4, pady=6)
        tk.Frame(frm, bg=BORDER, height=1).pack(fill="x")

        stats_bar = tk.Frame(frm, bg=BG3, height=26)
        stats_bar.pack(fill="x")
        stats_bar.pack_propagate(False)
        def _stat(label, color):
            tk.Label(stats_bar, text=label, bg=BG3, fg=FG_DIM,
                     font=("Segoe UI", 8)).pack(side="left", padx=(12, 2), pady=4)
            lbl = tk.Label(stats_bar, text="—", bg=BG3, fg=color,
                           font=("Segoe UI Semibold", 8))
            lbl.pack(side="left", padx=(0, 8))
            return lbl
        self._stat_hero  = _stat("Hero:",  GREEN)
        self._stat_gear  = _stat("Gear:",  YELLOW)
        self._stat_error = _stat("Error:", RED)
        self._stat_ocr   = _stat("OCR:",   "#79c0ff")
        tk.Button(stats_bar, text="⬇ Error", bg=BG3, fg=RED,
                  font=("Segoe UI Semibold", 8), bd=0, relief="flat",
                  cursor="hand2", padx=6,
                  activebackground=BORDER, activeforeground=RED,
                  command=self._jump_error_next).pack(side="right", padx=4, pady=4)
        tk.Button(stats_bar, text="⬆ Error", bg=BG3, fg=RED,
                  font=("Segoe UI Semibold", 8), bd=0, relief="flat",
                  cursor="hand2", padx=6,
                  activebackground=BORDER, activeforeground=RED,
                  command=self._jump_error_prev).pack(side="right", padx=4, pady=4)
        tk.Frame(frm, bg=BORDER, height=1).pack(fill="x")

        # ── Body: file list left + text right ──
        body = tk.Frame(frm, bg=BG)
        body.pack(fill="both", expand=True)

        lf = tk.Frame(body, bg=BG2, width=170)
        lf.pack(side="left", fill="y")
        lf.pack_propagate(False)
        tk.Label(lf, text="  Log Files", bg=BG2, fg=CYAN,
                 font=("Segoe UI Semibold", 8)).pack(anchor="w", padx=4, pady=(6, 2))
        tk.Frame(lf, bg=BORDER, height=1).pack(fill="x", padx=4)
        self._log_lb = tk.Listbox(lf, bg=BG2, fg=FG_DIM,
                                   font=("Consolas", 8),
                                   selectbackground="#1c2a3a",
                                   selectforeground=CYAN,
                                   bd=0, relief="flat",
                                   highlightthickness=0,
                                   activestyle="none")
        self._log_lb.pack(fill="both", expand=True, padx=4, pady=4)
        self._log_lb.bind("<<ListboxSelect>>", self._on_log_file_select)
        tk.Frame(body, bg=BORDER, width=1).pack(side="left", fill="y")

        txt_f = tk.Frame(body, bg=BG)
        txt_f.pack(side="left", fill="both", expand=True)
        txt_f.rowconfigure(0, weight=1)
        txt_f.columnconfigure(0, weight=1)
        self._txt_history = tk.Text(
            txt_f, bg=BG2, fg=FG_DIM, font=("Consolas", 8),
            bd=0, relief="flat", state="disabled", wrap="none", cursor="arrow")
        vsb = ttk.Scrollbar(txt_f, orient="vertical",   command=self._txt_history.yview)
        hsb = ttk.Scrollbar(txt_f, orient="horizontal", command=self._txt_history.xview)
        self._txt_history.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        self._txt_history.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="ew")

        for tag, fg, kw in [
            ("log_error",   "#ff6b6b", {}),
            ("log_warn",    "#f0c040", {}),
            ("log_success", "#56d364", {}),
            ("log_info",    "#79c0ff", {}),
            ("log_ocr",     "#ffffff", {"font": ("Consolas", 8, "bold")}),
            ("log_dim",     FG_DIM,   {}),
            ("log_match",   "#ffffff", {"background": "#2a3a1a"}),
        ]:
            self._txt_history.tag_configure(tag, foreground=fg, **kw)

        self._log_all_lines    = []
        self._log_current_file = None
        self._log_mtime        = None
        return frm

    def _load_history(self):
        files = []
        if os.path.isdir(LOG_DIR):
            files = sorted(
                [f for f in os.listdir(LOG_DIR) if f.endswith(".txt")],
                reverse=True)
        self._log_lb.delete(0, "end")
        for f in files:
            self._log_lb.insert("end", f"  {f}")
        today = _be_date_logfile()
        if today in files:
            idx = files.index(today)
            self._log_lb.selection_set(idx)
            self._log_lb.see(idx)
            self._load_log_file(os.path.join(LOG_DIR, today))
        elif files:
            self._log_lb.selection_set(0)
            self._load_log_file(os.path.join(LOG_DIR, files[0]))

    def _on_log_file_select(self, _event=None):
        sel = self._log_lb.curselection()
        if not sel:
            return
        fname = self._log_lb.get(sel[0]).strip()
        self._load_log_file(os.path.join(LOG_DIR, fname))

    def _load_log_file(self, path: str):
        self._log_current_file = path
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                self._log_all_lines = f.readlines()
        except Exception:
            self._log_all_lines = []
        self._filter_log()

    def _filter_log(self):
        if not hasattr(self, "_txt_history"):
            return
        _PRESET = {
            "OCR":           lambda l: " OCR " in l or "] OCR" in l,
            "Found Hero":    lambda l: "FOUND HERO" in l.upper(),
            "Found Gear":    lambda l: "FOUND GEAR" in l.upper(),
            "Error / Crash": lambda l: any(k in l.lower() for k in
                                 ("error", "crash", "failed", "critical", "timeout")),
        }
        preset = getattr(self, "_log_filter_var", tk.StringVar()).get()
        q      = getattr(self, "_log_search_var", tk.StringVar()).get().strip().lower()
        lines  = self._log_all_lines
        if preset in _PRESET:
            lines = [l for l in lines if _PRESET[preset](l)]
        if q:
            lines = [l for l in lines if q in l.lower()]
        self._txt_history.config(state="normal")
        self._txt_history.delete("1.0", "end")
        for line in lines[-500:]:
            tag = "log_match" if q else self._log_line_tag(line)
            self._txt_history.insert("end", line, tag)
        self._txt_history.config(state="disabled")
        if getattr(self, "_log_autoscroll", True):
            self._txt_history.see("end")
        shown = len(lines)
        total = len(self._log_all_lines)
        self._lbl_log_count.config(
            text=f"{shown}/{total} บรรทัด" if (q or preset != "ทั้งหมด") else f"{total} บรรทัด")
        self._update_log_stats()

    def _toggle_autoscroll(self):
        self._log_autoscroll = not self._log_autoscroll
        if self._log_autoscroll:
            self._btn_autoscroll.config(text="⏸ Auto-scroll", fg=GREEN)
        else:
            self._btn_autoscroll.config(text="▶ Auto-scroll", fg=FG_DIM)

    def _jump_error_next(self):
        if not hasattr(self, "_txt_history"):
            return
        start = self._txt_history.index("insert") if self._txt_history.tag_ranges("log_error") else "1.0"
        pos = self._txt_history.tag_nextrange("log_error", f"{start}+1c")
        if not pos:
            pos = self._txt_history.tag_nextrange("log_error", "1.0")
        if pos:
            self._txt_history.mark_set("insert", pos[0])
            self._txt_history.see(pos[0])

    def _jump_error_prev(self):
        if not hasattr(self, "_txt_history"):
            return
        start = self._txt_history.index("insert") if self._txt_history.tag_ranges("log_error") else "end"
        pos = self._txt_history.tag_prevrange("log_error", start)
        if not pos:
            pos = self._txt_history.tag_prevrange("log_error", "end")
        if pos:
            self._txt_history.mark_set("insert", pos[0])
            self._txt_history.see(pos[0])

    def _update_log_stats(self):
        if not hasattr(self, "_stat_hero"):
            return
        all_lines = self._log_all_lines
        hero  = sum(1 for l in all_lines if "FOUND HERO" in l.upper())
        gear  = sum(1 for l in all_lines if "FOUND GEAR" in l.upper())
        error = sum(1 for l in all_lines if any(k in l.lower() for k in
                    ("error", "crash", "failed", "critical", "timeout")))
        ocr   = sum(1 for l in all_lines if " OCR " in l or "] OCR" in l)
        self._stat_hero.config( text=str(hero)  or "0")
        self._stat_gear.config( text=str(gear)  or "0")
        self._stat_error.config(text=str(error) or "0")
        self._stat_ocr.config(  text=str(ocr)   or "0")

    def _export_log(self):
        if not hasattr(self, "_txt_history"):
            return
        content = self._txt_history.get("1.0", "end-1c")
        if not content.strip():
            self._toast("ไม่มีข้อมูลให้ export", color=RED)
            return
        import tkinter.filedialog as fd
        fname = os.path.basename(self._log_current_file or "log") if self._log_current_file else "log"
        preset = getattr(self, "_log_filter_var", tk.StringVar()).get().replace(" ", "_").replace("/", "")
        default = fname.replace(".txt", f"_{preset}.txt") if preset != "ทั้งหมด" else fname
        path = fd.asksaveasfilename(
            defaultextension=".txt", initialfile=default,
            filetypes=[("Text files", "*.txt"), ("All files", "*.*")])
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(content)
            self._toast(f"✔ Export สำเร็จ")
        except Exception as e:
            self._toast(f"✗ {e}", color=RED)

    def _toggle_view_mode(self):
        if self._view_mode == "list":
            self._view_mode = "card"
            self._tv_frame.pack_forget()
            self._card_outer.pack(fill="both", expand=True)
            self._btn_view.config(text="☰ List", fg=CYAN)
        else:
            self._view_mode = "list"
            self._card_outer.pack_forget()
            self._tv_frame.pack(fill="both", expand=True)
            self._btn_view.config(text="⊞ Cards", fg=FG_DIM)
        self._refresh_devices()

    def _update_card_view(self, data):
        for w in self._card_inner.winfo_children():
            w.destroy()
        if not data:
            tk.Label(self._card_inner, text="ไม่พบ Device", bg=BG, fg=FG_DIM,
                     font=("Segoe UI", 10)).pack(pady=30)
            return
        COLS = 3
        for i, d in enumerate(data):
            row_idx = i // COLS
            col_idx = i % COLS
            idx    = d["index"]
            serial = d["serial"]
            status = d["status"]
            mode   = _mode_display(d["mode"] or "-", self._lang)
            is_sel = idx in self._selection
            st_color = GREEN if status == 1 else FG_DIM
            st_txt   = (self._t("status_run") if status == 1
                        else self._t("status_stop"))
            hl_color = CYAN if is_sel else BORDER
            card = tk.Frame(self._card_inner, bg=BG2,
                            highlightthickness=1, highlightbackground=hl_color,
                            cursor="hand2")
            card.grid(row=row_idx, column=col_idx, padx=5, pady=4, sticky="nsew")
            self._card_inner.columnconfigure(col_idx, weight=1)
            # Header row: index + checkbox
            top = tk.Frame(card, bg=BG2)
            top.pack(fill="x", padx=8, pady=(6, 2))
            tk.Label(top, text=f"#{idx}", bg=BG2, fg=FG_DIM,
                     font=("Consolas", 8)).pack(side="left")
            tk.Label(top, text="☑" if is_sel else "☐", bg=BG2,
                     fg=CYAN if is_sel else FG_DIM,
                     font=("Segoe UI", 11)).pack(side="right")
            # Serial
            tk.Label(card, text=serial[:22], bg=BG2, fg=FG,
                     font=("Consolas", 8), anchor="w").pack(fill="x", padx=8, pady=1)
            # Status
            tk.Label(card, text=st_txt, bg=BG2, fg=st_color,
                     font=("Segoe UI Semibold", 8), anchor="w").pack(
                         fill="x", padx=8, pady=1)
            # Mode
            tk.Label(card, text=mode[:26], bg=BG2, fg=CYAN,
                     font=("Segoe UI", 7), anchor="w").pack(
                         fill="x", padx=8, pady=(1, 6))
            # Click to toggle selection
            def _on_card_click(e, i=idx):
                if i in self._selection:
                    self._selection.discard(i)
                else:
                    self._selection.add(i)
                self._refresh_devices()
            def _bind_click(widget, handler):
                widget.bind("<Button-1>", handler)
                for child in widget.winfo_children():
                    _bind_click(child, handler)
            _bind_click(card, _on_card_click)

    def _load_stats(self):
        try:
            if os.path.exists(STATS_PATH):
                with open(STATS_PATH, 'r', encoding='utf-8') as f:
                    saved = json.load(f)
                self._stats = saved
        except Exception:
            pass

    def _save_stats(self):
        try:
            with open(STATS_PATH, 'w', encoding='utf-8') as f:
                json.dump(self._stats, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def _reset_stats(self):
        total_h = sum(self._stats.get("heroes", {}).values())
        total_g = sum(self._stats.get("gears", {}).values())

        dlg = tk.Toplevel(self.root)
        dlg.title("ยืนยันการรีเซ็ต Stats")
        dlg.resizable(False, False)
        dlg.grab_set()          # modal
        dlg.configure(bg=BG)

        self.root.update_idletasks()
        rx = self.root.winfo_x() + self.root.winfo_width()  // 2
        ry = self.root.winfo_y() + self.root.winfo_height() // 2
        dlg.geometry(f"360x210+{rx - 180}+{ry - 105}")

        hdr = tk.Frame(dlg, bg="#c0392b", height=6)
        hdr.pack(fill="x")

        tk.Label(dlg, text="↺  รีเซ็ต Stats", bg=BG, fg=RED,
                 font=("Segoe UI", 13, "bold")).pack(pady=(14, 4))

        info_frame = tk.Frame(dlg, bg="#1e1e2e", bd=0, relief="flat",
                              padx=12, pady=8)
        info_frame.pack(fill="x", padx=20, pady=4)

        tk.Label(info_frame,
                 text=f"🦸  เจอตัว    :  {total_h}  ครั้ง",
                 bg="#1e1e2e", fg=PURPLE,
                 font=("Segoe UI", 10)).pack(anchor="w")
        tk.Label(info_frame,
                 text=f"⚙️  เจอเกียร์ :  {total_g}  ครั้ง",
                 bg="#1e1e2e", fg=YELLOW,
                 font=("Segoe UI", 10)).pack(anchor="w")

        tk.Label(dlg, text="ต้องการรีเซ็ตค่าทั้งหมดกลับเป็น 0 ใช่หรือไม่?",
                 bg=BG, fg=FG_DIM,
                 font=("Segoe UI", 9)).pack(pady=(6, 10))

        btn_row = tk.Frame(dlg, bg=BG)
        btn_row.pack()

        def _do_reset():
            dlg.destroy()
            with _stats_json_lock:
                self._stats = {"heroes": {}, "gears": {}}
                try:
                    with open(STATS_PATH, 'w', encoding='utf-8') as f:
                        json.dump(self._stats, f, ensure_ascii=False, indent=2)
                except Exception:
                    pass
            if hasattr(self, "_lbl_stat_heroes"):
                self._lbl_stat_heroes.config(text="0")
                self._lbl_stat_gears.config(text="0")
            self._toast("↺ รีเซ็ต Stats แล้ว", color=CYAN)

        tk.Button(btn_row, text="✔  รีเซ็ต", bg=RED, fg="white",
                  font=("Segoe UI", 9, "bold"), bd=0, relief="flat",
                  padx=16, pady=5, cursor="hand2",
                  activebackground="#a93226", activeforeground="white",
                  command=_do_reset).pack(side="left", padx=8)

        tk.Button(btn_row, text="✖  ยกเลิก", bg="#2a2a3e", fg=FG_DIM,
                  font=("Segoe UI", 9), bd=0, relief="flat",
                  padx=16, pady=5, cursor="hand2",
                  activebackground="#333350", activeforeground=FG,
                  command=dlg.destroy).pack(side="left", padx=8)

        dlg.wait_window()

    def _refresh_presets(self):
        os.makedirs(PRESETS_DIR, exist_ok=True)
        try:
            files = sorted(f[:-4] for f in os.listdir(PRESETS_DIR)
                           if f.endswith('.ini'))
        except Exception:
            files = []
        if hasattr(self, '_cb_preset'):
            self._cb_preset['values'] = files
            current = self._preset_var.get()
            if not files:
                self._preset_var.set("")          # ล้างถ้าไม่มีเหลือ
            elif current not in files:
                self._cb_preset.current(0)        # เปลี่ยนไปตัวแรกถ้าตัวปัจจุบันถูกลบ

    def _show_save_preset_dialog(self, _mode, _widgets, txt):
        dlg = tk.Toplevel(self.root)
        dlg.title("บันทึก Preset")
        dlg.resizable(False, False)
        dlg.configure(bg=BG)
        dlg.attributes("-topmost", True)
        dlg.grab_set()
        self.root.update_idletasks()
        px = self.root.winfo_x() + self.root.winfo_width()  // 2 - 150
        py = self.root.winfo_y() + self.root.winfo_height() // 2 - 60
        dlg.geometry(f"300x130+{px}+{py}")
        tk.Label(dlg, text="ชื่อ Preset:", bg=BG, fg=FG,
                 font=("Segoe UI", 9)).pack(pady=(16, 4))
        var = tk.StringVar()
        ent = tk.Entry(dlg, textvariable=var, bg=BG3, fg=FG,
                       insertbackground=CYAN, font=("Segoe UI", 10),
                       relief="flat", width=24)
        ent.pack(padx=16, ipady=4)
        ent.focus_set()
        def _do():
            name = var.get().strip()
            if not name:
                return
            # บันทึก config ปัจจุบันก่อน copy ไป preset
            if _mode[0] == "visual":
                self._save_vis("config", _widgets)
            else:
                self._save_editor("config", txt)
            os.makedirs(PRESETS_DIR, exist_ok=True)
            dest = os.path.join(PRESETS_DIR, f"{name}.ini")
            try:
                shutil.copy2(CONFIG_PATH, dest)
                self._refresh_presets()
                dlg.destroy()
                self._toast(f"✔ บันทึก Preset '{name}' แล้ว")
            except Exception as e:
                self._toast(f"✗ {e}", color=RED)
        ent.bind("<Return>", lambda e: _do())
        tk.Button(dlg, text="บันทึก", bg=BG3, fg=GREEN,
                  font=("Segoe UI", 9), bd=0, relief="flat", cursor="hand2",
                  padx=12, pady=5, activebackground="#2d333b",
                  activeforeground=GREEN, command=_do).pack(pady=8)
        dlg.bind("<Escape>", lambda _: dlg.destroy())

    def _build_schedule(self, parent) -> tk.Frame:
        frm = tk.Frame(parent, bg=BG)
        hdr = tk.Frame(frm, bg=BG2, height=30)
        hdr.pack(fill="x")
        hdr.pack_propagate(False)
        tk.Label(hdr, text="  ▸ ตั้งเวลาเริ่ม/หยุดบอทอัตโนมัติ",
                 bg=BG2, fg=FG_DIM, font=("Segoe UI", 8)).pack(side="left", pady=4)

        body = tk.Frame(frm, bg=BG)
        body.pack(fill="both", expand=True, padx=30, pady=16)

        self._sched_start_en  = tk.IntVar(value=0)
        self._sched_stop_en   = tk.IntVar(value=0)
        self._sched_start_h   = tk.StringVar(value="22")
        self._sched_start_m   = tk.StringVar(value="00")
        self._sched_stop_h    = tk.StringVar(value="06")
        self._sched_stop_m    = tk.StringVar(value="00")
        self._sched_mode_var  = tk.StringVar()
        self._sched_mode_map: dict = {}

        self._load_schedule()

        def _section(title, color):
            f = tk.Frame(body, bg=BG2, highlightthickness=1,
                         highlightbackground=BORDER)
            f.pack(fill="x", pady=6)
            tk.Label(f, text=title, bg=BG2, fg=color,
                     font=("Segoe UI Semibold", 10)).pack(
                         anchor="w", padx=14, pady=(10, 2))
            return f

        def _toggle_row(parent, var, label, color):
            row = tk.Frame(parent, bg=BG2)
            row.pack(fill="x", padx=14, pady=4)
            tk.Label(row, text=label, bg=BG2, fg=FG,
                     font=("Segoe UI", 9), width=28, anchor="w").pack(side="left")
            btn = tk.Button(row, bg=BG3, bd=0, relief="flat", cursor="hand2",
                            font=("Segoe UI", 9), width=12)
            def _upd(b=btn, v=var):
                if v.get():
                    bg_col = "#1a2e1a" if color == GREEN else "#2a1a1a"
                    b.config(text="● เปิด", fg=color, bg=bg_col,
                             activebackground=bg_col, activeforeground=color)
                else:
                    b.config(text="○ ปิด", fg=FG_DIM, bg=BG3,
                             activebackground=BG3, activeforeground=FG_DIM)
            def _click(v=var, upd=_upd):
                v.set(0 if v.get() else 1); upd()
            btn.config(command=_click)
            var.trace_add("write", lambda *_: _upd())
            _upd()
            btn.pack(side="left", padx=6)

        def _time_row(parent, h_var, m_var, label):
            row = tk.Frame(parent, bg=BG2)
            row.pack(fill="x", padx=14, pady=4)
            tk.Label(row, text=label, bg=BG2, fg=FG,
                     font=("Segoe UI", 9), width=28, anchor="w").pack(side="left")
            tk.Spinbox(row, textvariable=h_var, from_=0, to=23, width=4,
                       bg=BG3, fg=FG, insertbackground=CYAN,
                       buttonbackground=BG3, relief="flat",
                       font=("Segoe UI", 9), format="%02.0f").pack(
                           side="left", padx=4, ipady=2)
            tk.Label(row, text=":", bg=BG2, fg=FG_DIM,
                     font=("Segoe UI", 11)).pack(side="left")
            tk.Spinbox(row, textvariable=m_var, from_=0, to=59, width=4,
                       bg=BG3, fg=FG, insertbackground=CYAN,
                       buttonbackground=BG3, relief="flat",
                       font=("Segoe UI", 9), format="%02.0f").pack(
                           side="left", padx=4, ipady=2)

        start_sec = _section("▶  เริ่มบอทอัตโนมัติ", GREEN)
        _toggle_row(start_sec, self._sched_start_en, "เปิดใช้งาน", GREEN)
        _time_row(start_sec, self._sched_start_h, self._sched_start_m, "เวลาที่กำหนด")
        # Mode selector
        mode_row = tk.Frame(start_sec, bg=BG2)
        mode_row.pack(fill="x", padx=14, pady=4)
        tk.Label(mode_row, text="โหมดที่รัน", bg=BG2, fg=FG,
                 font=("Segoe UI", 9), width=28, anchor="w").pack(side="left")
        all_mode_labels = []
        for cat, items in BOT_MENU.items():
            for name, val in items:
                lbl = f"{cat} › {name}"
                all_mode_labels.append(lbl)
                self._sched_mode_map[lbl] = val
        self._cb_sched_mode = ttk.Combobox(
            mode_row, textvariable=self._sched_mode_var,
            values=all_mode_labels, state="readonly",
            width=34, font=("Segoe UI", 9))
        self._cb_sched_mode.pack(side="left", padx=4)
        if all_mode_labels:
            # ลอง restore mode ที่บันทึกไว้
            saved_mode = self._sched_mode_var.get()
            if saved_mode in all_mode_labels:
                self._cb_sched_mode.set(saved_mode)
            else:
                self._cb_sched_mode.current(0)
        tk.Frame(start_sec, bg=BG, height=6).pack()

        stop_sec = _section("■  หยุดบอทอัตโนมัติ", RED)
        _toggle_row(stop_sec, self._sched_stop_en, "เปิดใช้งาน", RED)
        _time_row(stop_sec, self._sched_stop_h, self._sched_stop_m, "เวลาที่กำหนด")
        tk.Frame(stop_sec, bg=BG, height=6).pack()

        # ── Status label + save button ──
        self._sched_status_lbl = tk.Label(
            body, text="", bg=BG, fg=FG_DIM, font=("Segoe UI", 8))
        self._sched_status_lbl.pack(pady=(8, 0))

        tk.Button(body, text="💾 บันทึกตาราง", bg=BG3, fg=GREEN,
                  font=("Segoe UI Semibold", 9), bd=0, relief="flat",
                  cursor="hand2", padx=16, pady=6,
                  activebackground="#2d333b", activeforeground=GREEN,
                  command=self._save_schedule).pack(pady=8)
        self._update_schedule_status()
        return frm

    def _load_schedule(self):
        d = self._settings.value("schedule") or {}
        if not d:
            return
        try:
            if "start_en" in d: self._sched_start_en.set(int(d["start_en"]))
            if "stop_en"  in d: self._sched_stop_en.set(int(d["stop_en"]))
            if "start_h"  in d: self._sched_start_h.set(str(d["start_h"]))
            if "start_m"  in d: self._sched_start_m.set(str(d["start_m"]))
            if "stop_h"   in d: self._sched_stop_h.set(str(d["stop_h"]))
            if "stop_m"   in d: self._sched_stop_m.set(str(d["stop_m"]))
            if "mode"     in d: self._sched_mode_var.set(str(d["mode"]))
        except Exception:
            pass

    def _save_schedule(self):
        try:
            h_s = int(self._sched_start_h.get()) % 24
            m_s = int(self._sched_start_m.get()) % 60
            h_e = int(self._sched_stop_h.get()) % 24
            m_e = int(self._sched_stop_m.get()) % 60
            self._sched_start_h.set(f"{h_s:02d}")
            self._sched_start_m.set(f"{m_s:02d}")
            self._sched_stop_h.set(f"{h_e:02d}")
            self._sched_stop_m.set(f"{m_e:02d}")
        except Exception:
            pass
        d = {
            "start_en": self._sched_start_en.get(),
            "stop_en":  self._sched_stop_en.get(),
            "start_h":  self._sched_start_h.get(),
            "start_m":  self._sched_start_m.get(),
            "stop_h":   self._sched_stop_h.get(),
            "stop_m":   self._sched_stop_m.get(),
            "mode":     self._sched_mode_var.get(),
        }
        self._settings.setValue("schedule", d)
        self._update_schedule_status()
        self._toast("✔ บันทึกตารางแล้ว")

    def _update_schedule_status(self):
        if not hasattr(self, "_sched_status_lbl"):
            return
        parts = []
        try:
            if self._sched_start_en.get():
                h = self._sched_start_h.get()
                m = self._sched_start_m.get()
                parts.append(f"▶ Start {h}:{m}")
            if self._sched_stop_en.get():
                h = self._sched_stop_h.get()
                m = self._sched_stop_m.get()
                parts.append(f"■ Stop {h}:{m}")
        except Exception:
            pass
        txt = "  |  ".join(parts) if parts else self._t("sched_no_active")
        try:
            self._sched_status_lbl.config(text=txt,
                fg=CYAN if parts else FG_DIM)
        except Exception:
            pass

    def _start_schedule_loop(self):
        def _tick():
            try:
                now = datetime.now()
                hh, mm = now.hour, now.minute
                # START
                if (hasattr(self, "_sched_start_en") and
                        self._sched_start_en.get() == 1):
                    try:
                        sh = int(self._sched_start_h.get())
                        sm = int(self._sched_start_m.get())
                        if hh == sh and mm == sm:
                            mode_lbl = self._sched_mode_var.get()
                            val = self._sched_mode_map.get(mode_lbl, "")
                            if val:
                                for d in manager.get_status_json():
                                    if d["status"] != 1:
                                        manager.start_bot(d["index"], val)
                                self._refresh_devices()
                                print(f"[SCHEDULE] Auto-Start {sh:02d}:{sm:02d} mode={val}")
                    except Exception:
                        pass
                # STOP
                if (hasattr(self, "_sched_stop_en") and
                        self._sched_stop_en.get() == 1):
                    try:
                        eh = int(self._sched_stop_h.get())
                        em = int(self._sched_stop_m.get())
                        if hh == eh and mm == em:
                            for d in manager.get_status_json():
                                manager.stop_bot(d["index"])
                            self._refresh_devices()
                            print(f"[SCHEDULE] Auto-Stop {eh:02d}:{em:02d}")
                    except Exception:
                        pass
            except Exception:
                pass
            self.root.after(30000, _tick)   # ตรวจทุก 30 วิ
        self.root.after(30000, _tick)


def run_bot_process(device_id: str, bot_num: int, mode: str, log_queue=None):
    import os
    os.environ["OMP_NUM_THREADS"] = "1"
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
    os.environ["MKL_NUM_THREADS"] = "1"
    os.environ["VECLIB_MAXIMUM_THREADS"] = "1"
    os.environ["NUMEXPR_NUM_THREADS"] = "1"
    os.environ["OPENCV_OPENCL_RUNTIME"] = "disabled"
    import cv2
    cv2.setNumThreads(1)
    cv2.ocl.setUseOpenCL(False)
    if log_queue is not None:
        sys.stdout = _QueueWriter(log_queue)
    batch_size = 3
    try:
        config_path = os.path.join('bin', 'config.ini')
        if os.path.exists(config_path):
            with open(config_path, 'r', encoding='utf-8') as f:
                for line in f:
                    if line.strip().lower().startswith('grouprun'):
                        val = line.split('=')[1].strip()
                        batch_size = int(val)
                        break
    except Exception:
        pass
    if batch_size < 1:
        batch_size = 1

    group = (bot_num - 1) // batch_size
    if group > 0:
        total_delay = (group * 5.0) + random.uniform(0.5, 1.5)
        print(f"[BOT {bot_num}] Group {group+1} - Waiting {total_delay:.1f}s...")
        time.sleep(total_delay)

    _clear_reboot_flag(device_id)

    try:
        global IN_BOT_PROCESS
        IN_BOT_PROCESS = True
        globals()[f'sw_emu{bot_num}'] = True

        def _reboot_watcher():
            while globals().get(f'sw_emu{bot_num}', False):
                if _is_reboot_pending(device_id):
                    print(f"{Fore.YELLOW}[REBOOT] พบ flag {device_id} → หยุดบอท {bot_num}{Style.RESET_ALL}")
                    globals()[f'sw_emu{bot_num}'] = False
                    break
                time.sleep(3)

        threading.Thread(target=_reboot_watcher, daemon=True,
                         name=f"RebootWatcher-{bot_num}").start()

        bot  = adb()
        func = getattr(bot, mode, None)
        if func is None or not callable(func):
            raise RuntimeError(f"Unknown bot mode: {mode}")

        result = func(device_id, bot_num)
        sys.exit(0 if result == "READY_DONE" else 1)

    except Exception as e:
        print(f"[BOT {bot_num}] Process crashed ({mode}): {e}")
        sys.exit(1)

    if _is_reboot_pending(device_id):
        _execute_pending_reboot(device_id)

if __name__ == "__main__":
    # ── PyInstaller + multiprocessing (Windows spawn) ──
    # freeze_support() ต้องเป็นบรรทัดแรกสุดใน __main__ block
    # เพื่อให้ child process ที่ถูก spawn รู้ว่าเป็น worker แล้วหยุด re-import
    mp.freeze_support()

    os.makedirs("inputID",  exist_ok=True)
    os.makedirs("outputID", exist_ok=True)
    os.makedirs(LOG_DIR,    exist_ok=True)

    _cleanup_old_logs()                    # ลบ log เก่ากว่า 7 วัน
    _gui_log.install()                     # redirect stdout → GUI + ไฟล์ log

    _log_queue = mp.Queue(maxsize=5000)    # queue รับ log จาก bot subprocesses
    _start_log_queue_reader(_log_queue)    # background thread drain queue → GUI

    print(f"[SYSTEM] เริ่มต้นโปรแกรม {_be_now_str()}")

    _init_mumu_path()

    # gc.set_threshold(300, 5, 5)
    # gc.enable()
    start_mumu_scheduler()

    _disable_quick_edit()

    print(f"{Fore.CYAN}[SYSTEM] Starting Internal ADB Service...{Style.RESET_ALL}")
    adb_server_thread = threading.Thread(target=run_internal_adb_server,
                                         name="ADB_SERVER", daemon=True)
    adb_server_thread.start()

    for _ in range(10):
        try:
            with socket.create_connection(("127.0.0.1", SERVER_PORT), timeout=0.5):
                break
        except:
            time.sleep(0.5)

    # print(f"{Fore.GREEN}[SYSTEM] ADB Service ready on port {SERVER_PORT}{Style.RESET_ALL}")

    root = tk.Tk()
    root.withdraw()   # ซ่อนก่อน จัดกลางหน้าจอแล้วค่อยแสดง

    sw = root.winfo_screenwidth()
    sh = root.winfo_screenheight()
    w, h = 880, 600
    root.geometry(f"{w}x{h}+{(sw-w)//2}+{(sh-h)//2}")
    root.deiconify()

    for _ico in (
        os.path.join(BASE_DIR, "bin", "pic", "logo.ico"),
        os.path.join(BASE_DIR, "bin", "icon.ico"),
    ):
        if os.path.exists(_ico):
            try:
                from PIL import Image, ImageTk
                _img = Image.open(_ico)
                _icon = ImageTk.PhotoImage(_img)
                root.wm_iconphoto(True, _icon)
                root._icon_ref = _icon  # prevent GC
            except Exception:
                try:
                    root.wm_iconbitmap(default=_ico)
                except Exception:
                    pass
            break

    app = BotGUI(root)

    _tray = [None]   # ใช้ list เพื่อ mutate ได้ใน nested function

    def _make_tray():
        if not _TRAY_OK:
            return
        try:
            from PIL import Image as _PILImage
            # รองรับทั้ง frozen EXE (sys._MEIPASS) และ dev mode
            _base = getattr(sys, '_MEIPASS', BASE_DIR)
            # ลำดับ path: bin/pic/logo.ico → logo.ico ที่ root → fallback สี
            _candidates = [
                os.path.join(BASE_DIR, "bin", "pic", "logo.ico"),
                os.path.join(BASE_DIR, "logo.ico"),
                os.path.join(_base, "bin", "pic", "logo.ico"),
                os.path.join(_base, "logo.ico"),
            ]
            img = None
            for _ico in _candidates:
                if os.path.exists(_ico):
                    try:
                        img = _PILImage.open(_ico).convert("RGBA").resize((64, 64))
                        break
                    except Exception:
                        continue
            if img is None:
                img = _PILImage.new("RGBA", (64, 64), color=(22, 160, 133, 255))
            menu = pystray.Menu(
                TrayItem("แสดงหน้าต่าง", lambda: root.after(0, _show_window)),
                pystray.Menu.SEPARATOR,
                TrayItem("ออกโปรแกรม",   lambda: root.after(0, _force_quit)),
            )
            _tray[0] = pystray.Icon("BOTLINERANGER", img, "BOTLINERANGER", menu)
            threading.Thread(target=_tray[0].run, daemon=True).start()
        except Exception as _e:
            print(f"[TRAY] Error: {_e}")

    def _show_window():
        root.deiconify()
        root.lift()
        root.focus_force()

    def _force_quit():
        if _tray[0]:
            try:
                _tray[0].stop()
            except Exception:
                pass
        app._save_geometry()
        root.destroy()

    def _on_close():
        dlg = tk.Toplevel(root)
        dlg.title("ปิดโปรแกรม")
        dlg.resizable(False, False)
        dlg.configure(bg=BG)
        dlg.attributes("-topmost", True)
        dlg.grab_set()
        root.update_idletasks()
        px = root.winfo_x() + root.winfo_width()  // 2 - 170
        py = root.winfo_y() + root.winfo_height() // 2 - 65
        dlg.geometry(f"340x130+{px}+{py}")

        tk.Label(dlg, text="ต้องการทำอะไร?", bg=BG, fg=FG,
                 font=("Segoe UI Semibold", 10)).pack(pady=(18, 4))
        tk.Label(dlg, text="บอทที่รันอยู่จะยังทำงานต่อถ้าเลือกซ่อน",
                 bg=BG, fg=FG_DIM, font=("Segoe UI", 8)).pack(pady=(0, 14))

        btn_row = tk.Frame(dlg, bg=BG)
        btn_row.pack()

        def _hide():
            dlg.destroy()
            if _TRAY_OK:
                if _tray[0] is None:
                    _make_tray()
                app._save_geometry()
                root.withdraw()

        def _quit():
            dlg.destroy()
            app._save_geometry()
            if _tray[0]:
                try:
                    _tray[0].stop()
                except Exception:
                    pass
            root.destroy()

        tk.Button(btn_row, text="  ซ่อนไว้ใน Tray  ", bg=BG3, fg=CYAN,
                  font=("Segoe UI Semibold", 9), bd=0, relief="flat",
                  cursor="hand2", padx=10, pady=6,
                  activebackground="#2d333b", activeforeground=CYAN,
                  command=_hide).pack(side="left", padx=8)
        tk.Button(btn_row, text="  ออกโปรแกรม  ", bg=BG3, fg=RED,
                  font=("Segoe UI Semibold", 9), bd=0, relief="flat",
                  cursor="hand2", padx=10, pady=6,
                  activebackground="#2d333b", activeforeground=RED,
                  command=_quit).pack(side="left", padx=8)

        dlg.bind("<Escape>", lambda _: dlg.destroy())

    root.protocol("WM_DELETE_WINDOW", _on_close)
    root.mainloop()