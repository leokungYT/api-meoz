# -*- coding: utf-8 -*-
import os
import sys
import time
import socket
import threading
import multiprocessing as mp

import tkinter as tk
from colorama import Fore, Style

from src.config import BASE_DIR, LOG_DIR, SERVER_PORT, _TRAY_OK
try:
    from src.config import pystray, TrayItem
except ImportError:
    pystray = None
    TrayItem = None

from src import logging_utils
from src.logging_utils import _cleanup_old_logs, _gui_log, _start_log_queue_reader
from src.config import _be_now_str
from src.mumu_discovery import _init_mumu_path, start_mumu_scheduler
from src.adb_server import _disable_quick_edit, run_internal_adb_server
from src.gui.theme import BG, FG, FG_DIM, BG3, CYAN, RED
from src.gui.main_window import BotGUI


def run_gui():
    # NOTE: mp.freeze_support() is intentionally NOT called here — it must be the very
    # first statement inside the root START.py's own `if __name__ == "__main__":` block,
    # executed before run_gui is even imported/called (see START.py at the project root).

    os.makedirs("inputID",  exist_ok=True)
    os.makedirs("outputID", exist_ok=True)
    os.makedirs(LOG_DIR,    exist_ok=True)

    _cleanup_old_logs()                    # ลบ log เก่ากว่า 7 วัน
    _gui_log.install()                     # redirect stdout → GUI + ไฟล์ log

    # `_log_queue` is declared as None in src/logging_utils.py. Assign into that module's
    # namespace via qualified attribute access (not `from src.logging_utils import _log_queue`
    # + a local rebind) so every other module that reads `logging_utils._log_queue` later
    # (e.g. src/bot_manager.py inside BotManager.start_bot) observes this real queue instead
    # of the stale `None` a plain import would have copied at import time.
    logging_utils._log_queue = mp.Queue(maxsize=5000)    # queue รับ log จาก bot subprocesses
    _start_log_queue_reader(logging_utils._log_queue)    # background thread drain queue → GUI

    print(f"[SYSTEM] เริ่มต้นโปรแกรม {_be_now_str()}")

    # Bind the LINE Rangers guest proxy as early as possible (just a socket bind
    # in this process) so the game's country check is answered with US from the
    # very first moment a bot can open the game. The device-side setup (adb
    # reverse + CA + iptables) runs later in its own watchdog thread.
    # Always on; emergency off: env GUEST_PROXY_DISABLE=1.
    try:
        from src.automation.guest_proxy import start_guest_proxy_watchdog
        start_guest_proxy_watchdog()
    except Exception as _e:
        print(f"{Fore.YELLOW}[GUEST PROXY] failed to start: {_e}{Style.RESET_ALL}")

    try:
        from src.automation.proxy_bridge import start_proxy_watchdog
        start_proxy_watchdog()
    except Exception as _e:
        print(f"{Fore.YELLOW}[PROXY] failed to start: {_e}{Style.RESET_ALL}")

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
            # ลำดับ path: bin/pic/logo.ico (ข้าง exe) → bin/pic/logo.ico (ใน _MEIPASS) → fallback สี
            _candidates = [
                os.path.join(BASE_DIR, "bin", "pic", "logo.ico"),
                os.path.join(_base, "bin", "pic", "logo.ico"),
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
        try:
            from src.automation.proxy_bridge import get_proxy_manager
            get_proxy_manager().disable_all("app exit")
        except Exception:
            pass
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
            try:
                from src.automation.proxy_bridge import get_proxy_manager
                get_proxy_manager().disable_all("app exit")
            except Exception:
                pass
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
