# -*- coding: utf-8 -*-
import multiprocessing as mp

import src.config          # noqa: F401  (env setup, constants, paths — must run first)
import src.logging_utils   # noqa: F401
import src.settings        # noqa: F401
import src.imaging         # noqa: F401
import src.nemu_capture    # noqa: F401
import src.notify          # noqa: F401  (starts the discord notify-worker thread on import)
import src.mumu_discovery  # noqa: F401
import src.file_queue      # noqa: F401
import src.ocr             # noqa: F401
import src.template_scan   # noqa: F401
import src.automation.tooladb    # noqa: F401
import src.automation.checkretry # noqa: F401
import src.automation.bot        # noqa: F401
# src.automation.guest_proxy is imported lazily (only when [SETTINGS] guest_proxy=1)
# by src/main.py and src/process_entry.py — keep it out of the unconditional path.
import src.bot_manager     # noqa: F401  (creates the `manager` singleton + starts its monitor thread on import — matches original behavior where this ran at module import time, before any __main__ guard)
import src.adb_server      # noqa: F401
import src.gui.theme       # noqa: F401
import src.gui.tooltip     # noqa: F401
import src.gui.xml_sorter  # noqa: F401
import src.gui.main_window # noqa: F401
import src.process_entry   # noqa: F401

from src.main import run_gui

if __name__ == "__main__":
    mp.freeze_support()
    run_gui()
