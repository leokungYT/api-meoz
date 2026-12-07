# -*- coding: utf-8 -*-
import os
import time
import ctypes
import threading
import configparser

import cv2
import numpy as np
from colorama import Fore, Style

from src.config import LINKURL_PATH
from src.mumu_discovery import _serial_to_vmindex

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
            self._dll = ctypes.CDLL(ipc_dll)

            # ต้องตั้ง restype ก่อนเรียก — handle เป็น uint64 ถ้าไม่ตั้งจะถูกตัดเป็น int32
            # ทำให้ instance 30+ ใช้ IPC ไม่ได้เพราะ handle เสียหาย
            self._dll.nemu_connect.restype              = ctypes.c_uint64
            self._dll.nemu_connect.argtypes             = [ctypes.c_wchar_p, ctypes.c_int]
            self._dll.nemu_disconnect.restype           = ctypes.c_int
            self._dll.nemu_disconnect.argtypes          = [ctypes.c_uint64]
            self._dll.nemu_capture_display.restype      = ctypes.c_int
            self._dll.nemu_capture_display.argtypes     = [
                ctypes.c_uint64, ctypes.c_uint, ctypes.c_int,
                ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_ubyte)
            ]
            self._dll.nemu_input_event_touch_down.restype  = ctypes.c_int
            self._dll.nemu_input_event_touch_down.argtypes = [
                ctypes.c_uint64, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32
            ]
            self._dll.nemu_input_event_touch_up.restype    = ctypes.c_int
            self._dll.nemu_input_event_touch_up.argtypes   = [ctypes.c_uint64, ctypes.c_uint32]

            # stagger เพื่อลด congestion เมื่อ 30+ process start พร้อมกัน
            stagger = (vm_index % 10) * 0.1
            if stagger: time.sleep(stagger)

            for attempt in range(4):
                self._handle = self._dll.nemu_connect(mumu_folder, vm_index)
                if self._handle != 0:
                    break
                time.sleep(0.5 * (attempt + 1))

            self._ok = self._handle != 0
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
_screencap_locks: dict = {}
_screencap_locks_meta  = threading.Lock()

_nemu_fail_time: dict = {}   # vm_index → timestamp ล่าสุดที่ fail
_NEMU_RETRY_INTERVAL = 30   # วินาที ก่อน retry IPC สำหรับ instance ที่เคย fail

def _get_nemu(vm_index: int):
    with _nemu_pool_lock:
        cam = _nemu_pool.get(vm_index)
        if cam is not None and cam._ok:
            return cam
        failed_at = _nemu_fail_time.get(vm_index)
        if failed_at is not None and time.monotonic() - failed_at < _NEMU_RETRY_INTERVAL:
            return None
        cam = NemuCapture(vm_index)
        if cam._ok:
            _nemu_pool[vm_index] = cam
            _nemu_fail_time.pop(vm_index, None)
            return cam
        cam.close()
        _nemu_fail_time[vm_index] = time.monotonic()
        return None


def _invalidate_nemu(vm_index, cam):
    # Call while holding this device's capture lock, also used by IPC touches.
    with _nemu_pool_lock:
        if _nemu_pool.get(vm_index) is cam:
            cam.close()
            _nemu_pool.pop(vm_index, None)
            _nemu_fail_time[vm_index] = time.monotonic()

def _get_screencap_lock(key):
    with _screencap_locks_meta:
        if key not in _screencap_locks: _screencap_locks[key] = threading.Lock()
        return _screencap_locks[key]

def get_screenshot(dv, retries=3, delay=1.0):
    from src.runtime_status import report_action
    report_action('จับภาพหน้าจอ')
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
                    _invalidate_nemu(vm_index, cam)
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
