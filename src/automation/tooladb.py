# -*- coding: utf-8 -*-
import os
import time
import cv2
import numpy as np

from colorama import Fore, Style

from src.config import SHOWLOG_ACTION
from src.imaging import ImgSearchADB, ImgSearchADB_multi
from src.nemu_capture import get_screenshot, _get_nemu, _get_screencap_lock
from src.mumu_discovery import _serial_to_vmindex
from src.runtime_status import track_device, report_action, report_template, bot_sleep

class tooladb:
    """Helper class สำหรับ ADB actions"""

    def __init__(self, dv, label: str = None, log_color=None, bot_num=None):
        self.dv         = track_device(dv)
        self.img        = None
        self._serial    = getattr(dv, 'serial', str(dv))
        self._label     = label
        self._log_color = log_color
        self._bot_num   = bot_num

    @property
    def img(self):
        return self._img

    @img.setter
    def img(self, image):
        self._img = image
        self._gray = None
        self._matches = {}

    def _find(self, img_path, threshold=0.88, multi=False):
        report_template(img_path)
        if self.img is None:
            return []
        if self._gray is None:
            self._gray = cv2.cvtColor(self.img, cv2.COLOR_BGR2GRAY) if self.img.ndim == 3 else self.img
        key = (img_path, threshold, multi)
        if key not in self._matches:
            search = ImgSearchADB_multi if multi else ImgSearchADB
            self._matches[key] = search(self._gray, img_path, threshold)
        if self._matches[key]:
            report_template(img_path, found=True)
        return self._matches[key]

    def _log(self, msg: str, color=None):
        if not SHOWLOG_ACTION:
            return
        c = color or self._log_color or Fore.WHITE
        prefix = f"[{self._label}]" if self._label else ""
        tag = f"BOT{self._bot_num}" if self._bot_num is not None else self._serial
        print(f"{c}{prefix}[{tag}] {msg}{Style.RESET_ALL}")

    def _fname(self, path: str) -> str:
        return os.path.basename(path)

    def _tap(self, x, y, label: str = ""):
        t0 = time.perf_counter()
        self.dv.shell(f"input tap {x} {y}")
        ms     = (time.perf_counter() - t0) * 1000
        suffix = f"  [{self._fname(label)}]" if label else ""
        report_action(f'กด ({x}, {y}){suffix}')
        self._log(f"👆 tap  ({x}, {y}){suffix}  {ms:.0f} ms", Fore.YELLOW)

    def snap(self):
        image = get_screenshot(self.dv)
        if image is not None and self._gray is not None and self._matches:
            gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
            # Matching uses grayscale only; reuse results only for exactly equal pixels.
            if gray.dtype == self._gray.dtype and np.array_equal(gray, self._gray):
                self._img = image
                self._gray = gray
                return self
            self.img = image
            self._gray = gray
        else:
            self.img = image
        return self

    def found(self, img_path, threshold=0.88):
        result = len(self._find(img_path, threshold)) > 0
        if result:
            self._log(f"🔍 found  ✔ {self._fname(img_path)}", Fore.GREEN)
        return result

    def found_any(self, *img_paths):
        for path in img_paths:
            if len(self._find(path)) > 0:
                self._log(f"🔍 found_any  ✔ {self._fname(path)}", Fore.GREEN)
                return path
        return None

    def click(self, img_path, sleep=0.5, refresh=True):
        pos = self._find(img_path)
        if pos:
            x, y = pos[0]
            self._tap(x, y, img_path)
            if sleep:   bot_sleep(sleep)
            if refresh: self.snap()
            return True
        return False

    def tap(self, x, y, sleep=0.0, refresh=True):
        self._tap(x, y)
        if sleep:   bot_sleep(sleep)
        if refresh: self.snap()

    def click_skip_top(self, img_path, skip=1, threshold=0.88, sleep=0.5, refresh=True):
        """กดปุ่มที่ match ได้ทุกจุด (เรียงบนลงล่าง) ยกเว้น `skip` จุดบนสุด
        ใช้ตอนปุ่มหน้าตาเดียวกัน (เช่น GET) มีหลายแถว แต่ไม่อยากกดแถวบนสุด (เช่น รางวัลล็อกอิน 3 ครั้ง)"""
        positions = self._find(img_path, threshold, multi=True)
        if len(positions) <= skip:
            return []  # เหลือแค่ (หรือน้อยกว่า) จุดที่ต้องข้าม ไม่กดอะไรเลย
        targets = positions[skip:]
        for x, y in targets:
            self._tap(x, y, img_path)
            if sleep: bot_sleep(sleep)
        if refresh: self.snap()
        return targets

    def click_avoid_zone(self, img_path, zone, pad=15, threshold=0.88, sleep=0.5, refresh=True):
        """กดปุ่มที่ match ได้ทุกจุด ยกเว้นจุดที่อยู่ในโซนต้องห้าม (บังคับตายตัวด้วยพิกัด)
        zone = (x1, y1, x2, y2)  ขยายขอบเขตออกด้านละ `pad` px กันพลาดจุดขอบๆ"""
        x1, y1, x2, y2 = zone
        x1, y1, x2, y2 = x1 - pad, y1 - pad, x2 + pad, y2 + pad
        positions = self._find(img_path, threshold, multi=True)
        targets   = [(x, y) for x, y in positions if not (x1 <= x <= x2 and y1 <= y <= y2)]
        for x, y in targets:
            self._tap(x, y, img_path)
            if sleep: bot_sleep(sleep)
        if refresh: self.snap()
        return targets

    def _tap2(self, x, y, label: str = ""):
        """MuMu IPC touch — ส่งตรงเข้า emulator, fallback ADB ถ้า IPC ไม่พร้อม"""
        t0 = time.perf_counter()
        report_action(f'กดผ่าน IPC ({x}, {y}) · {self._fname(label)}')
        used_ipc = False
        vm_index = _serial_to_vmindex(self._serial)
        if vm_index is not None:
            with _get_screencap_lock(vm_index):
                cam = _get_nemu(vm_index)
                if cam and cam._ok:
                    try:
                        cam._dll.nemu_input_event_touch_down(cam._handle, 0, int(x), int(y))
                        bot_sleep(0.05)
                        cam._dll.nemu_input_event_touch_up(cam._handle, 0)
                        used_ipc = True
                    except Exception:
                        pass
        if not used_ipc:
            self.dv.shell(f"input tap {x} {y}")
        ms = (time.perf_counter() - t0) * 1000
        suffix = f"  [{self._fname(label)}]" if label else ""
        mode = "IPC" if used_ipc else "ADB"
        report_action(f'กดผ่าน {mode} ({x}, {y}){suffix}')
        self._log(f"👆 tap2({mode})  ({x}, {y}){suffix}  {ms:.0f} ms", Fore.YELLOW)

    def click2(self, img_path, sleep=0.5, refresh=True):
        """click ผ่าน MuMu IPC แทน ADB shell input tap"""
        pos = self._find(img_path)
        if pos:
            x, y = pos[0]
            self._tap2(x, y, img_path)
            if sleep:   bot_sleep(sleep)
            if refresh: self.snap()
            return True
        return False

    def tap2(self, x, y, sleep=0.0, refresh=True):
        """tap พิกัดตรงผ่าน MuMu IPC แทน ADB"""
        self._tap2(x, y)
        if sleep:   bot_sleep(sleep)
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
            if len(self._find(img_path, threshold)) > 0:
                self._log(f"⏳ wait_for  ✔ {self._fname(img_path)}", Fore.GREEN)
                return True
            bot_sleep(interval)
        self._log(f"⏳ wait_for  ✘ timeout  {self._fname(img_path)}", Fore.RED)
        return False

    def wait_gone(self, img_path, timeout=10, interval=0.5):
        self._log(f"⏳ wait_gone  {self._fname(img_path)}  (max {timeout}s)", Fore.CYAN)
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.snap()
            if len(self._find(img_path)) == 0:
                self._log(f"⏳ wait_gone  ✔ หายแล้ว  {self._fname(img_path)}", Fore.GREEN)
                return True
            bot_sleep(interval)
        self._log(f"⏳ wait_gone  ✘ timeout  {self._fname(img_path)}", Fore.RED)
        return False

    def pos(self, img_path):
        result = self._find(img_path)
        if result:
            self._log(f"📍 pos  {self._fname(img_path)}  → {result[0]}", Fore.CYAN)
            return result[0]
        return None

    def click_any(self, *img_paths, sleep=0.5, refresh=True):
        for path in img_paths:
            pos = self._find(path)
            if pos:
                x, y = pos[0]
                self._tap(x, y, path)
                if sleep:   bot_sleep(sleep)
                if refresh: self.snap()
                return path
        return None

    def click_all(self, *img_paths, sleep=0.5, refresh=True):
        clicked = []
        for path in img_paths:
            pos = self._find(path)
            if pos:
                x, y = pos[0]
                self._tap(x, y, path)
                if sleep:   bot_sleep(sleep)
                if refresh: self.snap()
                clicked.append(path)
        return clicked

    def click_all_found(self, *img_paths, sleep=0.5):
        for path in img_paths:
            pos = self._find(path)
            if pos:
                x, y = pos[0]
                self._tap(x, y, path)
                if sleep: bot_sleep(sleep)
                self.snap()

    def found_tap(self, img_path, x, y, sleep=0.5, refresh=True):
        if len(self._find(img_path)) > 0:
            self._tap(x, y, img_path)
            if sleep:   bot_sleep(sleep)
            if refresh: self.snap()
            return True
        return False
