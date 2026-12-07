# -*- coding: utf-8 -*-
import os
import time
import threading
import multiprocessing as mp
from datetime import datetime
from collections import deque

import requests
from colorama import Fore, Style

from src.config import HISTORY_LOG_PATH, INTERNAL_SERVER_URL
from src import logging_utils
from src.process_entry import run_bot_process
from src.runtime_status import STATUS_BYTES, read_status

class BotManager:
    def __init__(self):
        self.active_devices  = {}
        self.bot_status      = {}
        self.bot_procs       = {}
        self.bot_modes       = {}
        self.bot_start_times = {}   # idx → time.time() เมื่อ start
        self.logs            = deque(maxlen=200)
        self._lock = threading.RLock()
        self._restart_at = {}
        self._bot_serials = {}
        self._scan_running = False
        self._last_scan = float('-inf')
        self._monitor_wake = threading.Event()
        self._progress_buffers = {}
        self._progress = {}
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
        with self._lock:
            return self._start_bot_locked(idx, mode)

    def _start_bot_locked(self, idx, mode):
        if idx not in self.active_devices:
            return False, "Device not found"
        previous = self.bot_procs.get(idx)
        if previous is not None:
            if previous.is_alive():
                return False, "Already running" if self.bot_status.get(idx) == 1 else "Still stopping"
            previous.join(timeout=0)
            previous.close()
            self.bot_procs.pop(idx, None)
        self._progress_buffers.pop(idx, None)
        serial = self.active_devices[idx]
        # Read `_log_queue` fresh via qualified attribute access — it is declared as None in
        # logging_utils.py and only reassigned later (to a real mp.Queue) from src/main.py.
        # `from src.logging_utils import _log_queue` would bind this module's own copy at
        # import time (still None) and never observe the later reassignment.
        status_buffer = mp.RawArray('B', STATUS_BYTES)
        proc   = mp.Process(target=run_bot_process, args=(serial, idx, mode, logging_utils._log_queue, status_buffer),
                            name=f"BOT_{idx}")
        proc.daemon = True
        try:
            proc.start()
        except Exception as exc:
            proc.close()
            if self.bot_status.get(idx) == 1:
                self.bot_procs[idx] = None
            self._progress[idx] = dict(stage='เริ่มไม่สำเร็จ', action=type(exc).__name__)
            self.log(f"[ERROR] Could not start Bot #{idx}: {exc}")
            return False, str(exc)
        self.bot_procs[idx]       = proc
        self._progress_buffers[idx] = status_buffer
        self._progress[idx] = dict(stage='กำลังเริ่ม', action='เตรียมโปรเซสบอท')
        self.bot_status[idx]      = 1
        self.bot_modes[idx]       = mode
        self.bot_start_times[idx] = time.time()
        self._bot_serials[idx] = serial
        self._restart_at.pop(idx, None)
        self._monitor_wake.set()
        self.log(f"Started Bot #{idx} ({serial}) Mode: {mode}")
        return True, "Started"

    def stop_bot(self, idx):
        with self._lock:
            proc = self.bot_procs.get(idx)
            if proc is not None and proc.is_alive():
                try:
                    proc.terminate()
                except OSError as exc:
                    self.log(f"[ERROR] Could not stop Bot #{idx}: {exc}")
                    return False, str(exc)
            was_running = self.bot_status.get(idx) == 1
            self.bot_status[idx] = 0
            self.bot_modes.pop(idx, None)
            self.bot_start_times.pop(idx, None)
            self._restart_at.pop(idx, None)
            self._read_progress(idx)
            self._progress_buffers.pop(idx, None)
            self._progress[idx] = dict(stage='หยุด', action='ผู้ใช้สั่งหยุดบอท')
            self._monitor_wake.set()
            if was_running:
                self.log(f"Stopped Bot #{idx}")
        return True, "Stopped"

    def _monitor_once(self):
        with self._lock:
            for idx, proc in list(self.bot_procs.items()):
                if proc is not None and proc.is_alive():
                    continue
                if self.bot_status.get(idx) != 1 or (proc is not None and proc.exitcode == 0):
                    self._read_progress(idx)
                    self._progress_buffers.pop(idx, None)
                    if self.bot_status.get(idx) == 1 and not self._progress.get(idx, {}).get('terminal'):
                        self._progress[idx] = dict(stage='เสร็จสิ้น', action='โปรเซสจบการทำงาน')
                    self.bot_status[idx] = 0
                    self.bot_modes.pop(idx, None)
                    self.bot_start_times.pop(idx, None)
                    self._restart_at.pop(idx, None)
                    self._bot_serials.pop(idx, None)
                    if proc is not None:
                        proc.join(timeout=0)
                        proc.close()
                    self.bot_procs.pop(idx, None)
                    continue
                mode = self.bot_modes.get(idx)
                if not mode:
                    self.bot_status[idx] = 0
                    continue
                now = time.monotonic()
                if idx not in self._restart_at:
                    self._read_progress(idx)
                    self._progress_buffers.pop(idx, None)
                    progress = self._progress.get(idx, {})
                    previous = progress.get('last_stage') or progress.get('stage', '')
                    self._progress[idx] = dict(stage='รอเริ่มใหม่', action=f'โปรเซสหยุดที่: {previous}')
                    self._restart_at[idx] = now + 5.0
                    exitcode = proc.exitcode if proc is not None else None
                    self.log(f"[MONITOR] Bot #{idx} died (exitcode={exitcode}); restart in 5s. See outputID/error/bot_crash.log")
                if now < self._restart_at[idx]:
                    continue
                # A rediscovered index must not silently redirect a worker to another device.
                if self.active_devices.get(idx) != self._bot_serials.get(idx):
                    continue
                ok, msg = self._start_bot_locked(idx, mode)
                if not ok:
                    self._restart_at[idx] = now + 5.0
                    self.log(f"[MONITOR] Bot #{idx} restart failed: {msg}")

    def start_process_monitor(self):
        def _monitor():
            while True:
                with self._lock:
                    timeout = 1.0 if self.bot_procs else None
                self._monitor_wake.wait(timeout)
                self._monitor_wake.clear()
                try:
                    self._monitor_once()
                except Exception as exc:
                    self.log(f"[MONITOR] Check failed: {exc}")
        t = threading.Thread(target=_monitor, daemon=True, name="BotProcessMonitor")
        t.start()
        print(f"{Fore.GREEN}[MONITOR] Process Monitor เริ่มแล้ว{Style.RESET_ALL}")

    def scan_devices(self):
        found = {}
        try:
            response = requests.get(INTERNAL_SERVER_URL, timeout=3.0)
            if response.status_code != 200:
                return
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
        with self._lock:
            self.active_devices = found

    def _request_device_scan(self):
        with self._lock:
            if self._scan_running or time.monotonic() - self._last_scan < 3.0:
                return
            self._scan_running = True
            self._last_scan = time.monotonic()

        def _scan():
            try:
                self.scan_devices()
            finally:
                with self._lock:
                    self._scan_running = False
        threading.Thread(target=_scan, daemon=True, name="DeviceSnapshot").start()

    def get_status_json(self, scan=True):
        if scan:
            self._request_device_scan()
        with self._lock:
            return self._status_snapshot()

    def _read_progress(self, idx):
        snapshot = read_status(self._progress_buffers.get(idx))
        if snapshot is not None:
            self._progress[idx] = snapshot
        return self._progress.get(idx, {})

    def _status_snapshot(self):
        data           = []
        devices = dict(self.active_devices)
        for idx in self.bot_procs:
            if idx in self._bot_serials:
                devices[idx] = self._bot_serials[idx]
        sorted_indices = sorted(devices)
        for idx in sorted_indices:
            progress = self._read_progress(idx)
            status = self.bot_status.get(idx, 0)
            if status == 1 and idx in self.bot_procs:
                if self.bot_procs[idx] is None or not self.bot_procs[idx].is_alive():
                    status = 0
            start_t = self.bot_start_times.get(idx)
            uptime  = int(time.time() - start_t) if (status == 1 and start_t) else 0
            data.append({
                "index":  idx,
                "serial": devices[idx],
                "status": status,
                "mode":   self.bot_modes.get(idx, ""),
                "uptime": uptime,
                "stage": progress.get('stage', '-'),
                "action": progress.get('action', '-'),
                "watchdog": progress.get('watchdog', ''),
            })
        return data

manager = BotManager()
manager.start_process_monitor()
