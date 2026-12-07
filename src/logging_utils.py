# -*- coding: utf-8 -*-
import os
import sys
import time
import threading
from datetime import datetime, timedelta
from collections import deque
from threading import Lock

from src.config import LOG_DIR, _be_date_logfile, _be_now_str, _strip_ansi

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
            try:
                message = queue.get()
            except (EOFError, OSError, ValueError):
                # The queue has closed; retrying here would spin without useful work.
                return
            _gui_log._add_from_subprocess(message)
    threading.Thread(target=_reader, daemon=True, name="LogQueueReader").start()
    threading.Thread(target=LogManager.flush_worker, daemon=True, name="LogFlushWorker").start()
