# -*- coding: utf-8 -*-
import os
import time
import uuid
from threading import Lock, local

from colorama import Fore, Style

from src.config import QUEUE_ROOT, QUEUE_DIR, INPUT_DIR, OUTPUT_DIR
from src.settings import _file_transaction

class _ClipboardLock:
    """Coordinate emulator clipboard transfers across spawned bot workers."""
    def __init__(self):
        self._thread_lock = Lock()
        self._local = local()

    def __enter__(self):
        transaction = _file_transaction(
            os.path.join(QUEUE_ROOT, '.clipboard.lock'), self._thread_lock, timeout=30.0)
        transaction.__enter__()
        self._local.transaction = transaction
        return self

    def __exit__(self, *exc_info):
        transaction = self._local.transaction
        del self._local.transaction
        return transaction.__exit__(*exc_info)


file_lock       = Lock()
processed_files = set()
clipboard_lock  = _ClipboardLock()
WAIT_TOKEN      = "__WAIT__"
_queue_dirs_ready: set = set()

def _atomic_move(src: str, dst: str) -> bool:
    # Concurrent Windows rename calls can open the same source before either
    # completes. Serialize claims so only one worker receives a successful move.
    try:
        with _file_transaction(os.path.join(QUEUE_ROOT, '.claim.lock'), file_lock):
            if os.path.exists(dst):
                return False
            os.rename(src, dst)
        return True
    except OSError:
        return False


def _queue_files(directory):
    try:
        with os.scandir(directory) as entries:
            return sorted(entry.name for entry in entries if entry.is_file())
    except FileNotFoundError:
        return []

def get_next_input_file(bot_num: int, spin: int = 20, spin_sleep: float = 0.05):
    from src.runtime_status import report_action
    report_action('กำลังรับบัญชีถัดไปจากคิว')
    process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
    key = f"bot{bot_num}"
    if key not in _queue_dirs_ready:
        os.makedirs(INPUT_DIR, exist_ok=True); os.makedirs(QUEUE_DIR, exist_ok=True)
        os.makedirs(process_dir, exist_ok=True); _queue_dirs_ready.add(key)
    for _ in range(spin):
        queue_files = _queue_files(QUEUE_DIR)
        for fname in queue_files:
            if _atomic_move(os.path.join(QUEUE_DIR, fname), os.path.join(process_dir, fname)):
                report_action('รับบัญชีจากคิวแล้ว')
                return os.path.join(process_dir, fname)
        input_files = _queue_files(INPUT_DIR)
        if not input_files:
            report_action('ไม่มีบัญชีในคิว')
            return None
        for fname in input_files:
            if _atomic_move(os.path.join(INPUT_DIR, fname), os.path.join(QUEUE_DIR, fname)): break
        else: return WAIT_TOKEN
        # The rename has already finished; try claiming the queued file now.
        if spin_sleep and not os.path.exists(os.path.join(QUEUE_DIR, fname)):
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
                if os.path.isfile(src):
                    dest_path = os.path.join(dest_dir, fname)
                    if os.path.exists(dest_path):
                        stem, ext = os.path.splitext(fname)
                        dest_path = os.path.join(dest_dir, f"{stem}_{uuid.uuid4().hex}{ext}")
                    if _atomic_move(src, dest_path):
                        moved += 1
    print(f"{Fore.GREEN}[CLEAR] ย้ายไฟล์ค้างไป outputID/login_fail: {moved} ไฟล์{Style.RESET_ALL}")
    return moved
