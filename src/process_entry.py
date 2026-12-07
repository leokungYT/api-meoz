# -*- coding: utf-8 -*-
import os
import sys
import time
import random
import traceback
import faulthandler
from datetime import datetime

from colorama import Fore, Style

import src.config as config
from src.logging_utils import _QueueWriter
from src.mumu_discovery import _is_reboot_pending, _execute_pending_reboot
import src.automation.bot as _botmod
from src.automation.bot import adb
from src.runtime_status import configure_status, report_action, finish_status


def _crash_report(bot_num, mode, device_id, text: str):
    """
    Persist a bot-death reason to outputID/error/bot_crash.log so it survives
    even when the log queue is full / its reader is gone / the process is about
    to exit. Also echoes to stdout (-> GUI log) best-effort.
    """
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    block = (f"\n===== [{stamp}] BOT {bot_num} | mode={mode} | dev={device_id} =====\n"
             f"{text.rstrip()}\n")
    try:
        print(f"{Fore.RED}[BOT {bot_num}] {text.strip()}{Style.RESET_ALL}")
    except Exception:
        pass
    try:
        os.makedirs(config.ERROR_DIR, exist_ok=True)
        with open(os.path.join(config.ERROR_DIR, "bot_crash.log"), "a", encoding="utf-8") as f:
            f.write(block)
    except Exception:
        pass


def run_bot_process(device_id: str, bot_num: int, mode: str, log_queue=None, status_buffer=None):
    configure_status(status_buffer, mode)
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

    # Native-crash catcher: a segfault inside cv2/numpy/tesserocr otherwise kills
    # the worker with zero output. Dump the C + Python stack to a file and stderr.
    _fh = None
    try:
        os.makedirs(config.ERROR_DIR, exist_ok=True)
        _fh = open(os.path.join(config.ERROR_DIR, f"faulthandler_bot{bot_num}.log"),
                   "a", encoding="utf-8")
        faulthandler.enable(_fh)
    except Exception:
        try:
            faulthandler.enable()
        except Exception:
            pass

    batch_size = 3
    try:
        config_path = config.CONFIG_PATH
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
        report_action(f'รอคิวเริ่มกลุ่ม {group + 1} ({total_delay:.1f} วินาที)')
        print(f"[BOT {bot_num}] Group {group+1} - Waiting {total_delay:.1f}s...")
        time.sleep(total_delay)

    try:
        # A pending request survives a worker crash; never discard it at startup.
        if _is_reboot_pending(device_id):
            report_action('กำลังรีบูตเครื่องจำลองตามคำขอที่ค้างอยู่')
            if not _execute_pending_reboot(device_id):
                raise RuntimeError("Pending emulator reboot failed")
        # IN_BOT_PROCESS is declared in src/config.py; a bare `global IN_BOT_PROCESS` here would
        # only rebind a name in this module's own namespace, not in config.py, so any later
        # `config.IN_BOT_PROCESS` read elsewhere would never see this write. Qualified assignment
        # into the module that actually owns the name instead.
        config.IN_BOT_PROCESS = True
        # `sw_emu{N}` is the per-bot run switch. Every bot mode in
        # src/automation/bot.py reads/writes it as `globals()[f'sw_emu{N}']` —
        # i.e. an attribute of the *bot* module. After the 2026-08 split this
        # function lives in a different module, so a bare `globals()[...] = True`
        # here sets it in the wrong namespace and every mode's `while
        # globals().get('sw_emuN')` loop is instantly False → the mode returns
        # None → exit 1 → silent restart loop. Write it into the bot module
        # (Gotcha #3). Read it back the same way.
        setattr(_botmod, f'sw_emu{bot_num}', True)

        # NOTE: bot worker processes deliberately do NOTHING for the guest proxy.
        # All of it (adb reverse + CA + iptables) is owned by the single watchdog
        # thread in the main GUI process (src/automation/guest_proxy.py), so a bot
        # child never imports that module, never touches adb/su for it, and can't
        # be destabilised by it.

        # Modes service reboot requests at their safe loop boundaries. A separate
        # watcher must not switch off that loop before it can handle the request.
        bot  = adb()
        func = getattr(bot, mode, None)
        if func is None or not callable(func):
            raise RuntimeError(f"Unknown bot mode: {mode}")

        result = func(device_id, bot_num)

        if result == "BACKUP_FAILED":
            finish_status('หยุดเพื่อรักษาบัญชี', 'สำรองไฟล์ไม่สำเร็จ — บัญชียังอยู่ในเครื่องจำลอง')
            _crash_report(bot_num, mode, device_id,
                          "BACKUP_FAILED: generation stopped to preserve the current account. "
                          "Recover its backup before starting this mode again; automatic restart disabled.")
            sys.exit(0)

        # Also cover modes that finish before reaching their next loop boundary.
        if _is_reboot_pending(device_id):
            report_action('กำลังรีบูตเครื่องจำลอง')
            if not _execute_pending_reboot(device_id):
                raise RuntimeError("Pending emulator reboot failed")

        if result == "READY_DONE":
            finish_status('เสร็จสิ้น', 'ทำงานครบแล้ว')
            print(f"{Fore.GREEN}[BOT {bot_num}] finished OK (READY_DONE){Style.RESET_ALL}")
            _exit_code = 0
        else:
            finish_status('จบผิดปกติ', 'โหมดจบก่อนสำเร็จ — รอระบบเริ่มใหม่')
            # A bare `return` from the mode function lands here — make that
            # visible instead of a silent exit-1 restart loop.
            _crash_report(bot_num, mode, device_id,
                          f"mode function returned {result!r} (not 'READY_DONE') → "
                          f"exiting with code 1, monitor will restart")
            _exit_code = 1
        sys.exit(_exit_code)

    except SystemExit:
        raise
    except BaseException as e:
        finish_status('เกิดข้อผิดพลาด', f'{type(e).__name__} — ดูรายละเอียดใน bot_crash.log')
        _crash_report(bot_num, mode, device_id,
                      f"CRASHED: {type(e).__name__}: {e}\n{traceback.format_exc()}")
        sys.exit(1)
    finally:
        setattr(_botmod, f'sw_emu{bot_num}', False)
        if _fh is not None:
            faulthandler.disable()
            _fh.close()
