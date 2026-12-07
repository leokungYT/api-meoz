# -*- coding: utf-8 -*-
import os
import shutil
import threading
import configparser
from datetime import datetime
from typing import Dict

import tkinter as tk
from tkinter import ttk, scrolledtext, messagebox

from src.config import (
    CONFIG_PATH, LINKURL_PATH, PROXY_CONFIG_PATH, PROXY_LIST_PATH,
    LOG_DIR, PRESETS_DIR, TESSDATA_PATH,
    pyperclip,
    _be_date_logfile, _decode_config_code, _encode_config_code, _merge_ini_updates,
)
from src.automation import proxy_bridge
from src.logging_utils import _gui_log
from src.settings import _SimpleSettings, read_stats, write_stats
from src.file_queue import clear_all_stuck_files
from src.bot_manager import manager
from src.gui.theme import (
    BG, BG2, BG3, BORDER, CYAN, FG, FG_DIM, GREEN, GREEN_B,
    ORANGE, PURPLE, RED, YELLOW, THEMES, STRINGS, BOT_MENU,
    _cat_display, _mode_display, _uptime_str,
)
from src.gui.tooltip import _Tooltip
from src.gui.xml_sorter import XMLSorterWindow
import multiprocessing as mp
from src.gui.capture_tool import launch_capture_tool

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
        self._progress_job = None
        self._card_progress_labels = {}
        self._log_paused   = False
        self._current_tab  = "dashboard"
        self._lang         = "th"
        self._i18n: dict   = {}
        self._log_last_hash = None
        self._view_mode    = "list"
        self._stats        = {"heroes": {}, "gears": {}}
        self._stats_cursor = 0
        self._sched_fired: dict = {}   # kind → "YYYYMMDDHHMM" ที่ทำงานไปแล้ว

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
            self._tv.heading("stage", text=self._t("col_stage"))
            self._tv.heading("action", text=self._t("col_action"))
        # sidebar tab buttons
        _tab_meta = {
            "dashboard": ("⊞", "tab_dashboard"),
            "config":    ("⚙", "tab_config"),
            "linkurl":   ("⛓", "tab_url"),
            "proxy":     ("🌐", "tab_proxy"),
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
        # mode/category selectors use localized labels, so rebuild them in place
        if hasattr(self, "_cb_cat") and hasattr(self, "_cb_mode"):
            try:
                keep_mode = self._get_selected_mode_value()
                self._rebuild_cat_selector(self._cat_key)
                self._on_cat_change()
                for i, (_, value) in enumerate(self._mode_items):
                    if value == keep_mode:
                        self._cb_mode.current(i)
                        break
            except Exception:
                pass
        # schedule mode selector (same labels, different combobox)
        if hasattr(self, "_cb_sched_mode"):
            try:
                self._rebuild_schedule_modes()
                self._update_schedule_status()
            except Exception:
                pass
        # view toggle label
        if hasattr(self, "_btn_view"):
            try:
                self._btn_view.config(
                    text=self._t("sb_list") if self._view_mode == "card"
                    else self._t("sb_cards"))
            except Exception:
                pass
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
                self.root.after(0, lambda err=str(e): self._show_clear_popup(moved, err))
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
            ("proxy",     "tab_proxy",     "🌐"),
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

        btn_capture = tk.Button(
            side,
            text="  📸  แคปหน้าจอ (ADB)",
            bg=BG2, fg=FG_DIM,
            font=("Segoe UI", 10),
            bd=0, cursor="hand2", relief="flat",
            anchor="w", padx=10, pady=9,
            activebackground=BG2, activeforeground=FG_DIM,
            command=lambda: mp.Process(target=launch_capture_tool, daemon=True).start())
        btn_capture.pack(fill="x", pady=1, padx=6)

        # ── ปุ่มโปรโมท บอทไก่บี้ ──
        tk.Frame(side, bg=BORDER, height=1).pack(fill="x", padx=8, pady=(8, 0))
        tk.Label(side, text="PARTNER", bg=BG2, fg=FG_DIM,
                 font=("Segoe UI", 7, "bold")).pack(anchor="w", padx=14, pady=(4, 2))
        self._btn_promo = tk.Button(
            side,
            text=" 🐔 บอทไก่บี้",
            bg="#1a1a00", fg="#FFD700",
            font=("Segoe UI Semibold", 10),
            bd=0, cursor="hand2", relief="flat",
            anchor="w", padx=10, pady=10,
            activebackground="#2a2a00", activeforeground="#FFFFFF",
            command=self._open_promo_link)
        self._btn_promo.pack(fill="x", pady=(0, 4), padx=6)
        self._promo_glow_step = 0
        self._animate_promo()

        # Fill the remaining sidebar space
        tk.Frame(side, bg=BG2).pack(fill="both", expand=True)
        tk.Frame(side, bg=BORDER, height=1).pack(fill="x", padx=8)


        # ── Content area ──
        self._content = tk.Frame(body, bg=BG)
        self._content.pack(side="left", fill="both", expand=True)

        self._pages = {}
        self._pages["dashboard"] = self._build_dashboard(self._content)
        self._pages["config"]    = self._build_editor(self._content, "config")
        self._pages["linkurl"]   = self._build_editor(self._content, "linkurl")
        self._pages["proxy"]     = self._build_proxy(self._content)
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
            "proxy":     ("🌐", "tab_proxy"),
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
        if tab_id == "proxy":    self._load_proxy_page()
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
        self._cat_map: Dict[str, str] = {}
        self._cat_key: str = next(iter(BOT_MENU), "")
        self._mode_items: list = []
        self._cb_cat = ttk.Combobox(row1, textvariable=self._var_cat,
                                    state="readonly", width=26,
                                    font=("Segoe UI", 9))
        self._cb_cat.pack(side="left", padx=(6, 14))
        self._cb_cat.bind("<<ComboboxSelected>>", self._on_cat_change)
        self._style_combobox()
        self._rebuild_cat_selector()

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
        self._cb_mode.bind("<<ComboboxSelected>>", self._on_mode_change)
        self._on_cat_change()
        self._restore_last_selection()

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
            row2, text=self._t("sb_cards"), bg=BG3, fg=FG_DIM,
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

        cols = ("sel", "idx", "serial", "status", "uptime", "mode", "stage", "action")
        self._tv = ttk.Treeview(tv_frame, columns=cols, show="headings",
                                selectmode="browse", height=14)
        self._tv.heading("sel",    text=self._t("col_check"), anchor="center")
        self._tv.heading("idx",    text=self._t("col_no"),    anchor="center")
        self._tv.heading("serial", text=self._t("col_serial"), anchor="w")
        self._tv.heading("status", text=self._t("col_status"), anchor="center")
        self._tv.heading("uptime", text="Uptime",              anchor="center")
        self._tv.heading("mode",   text=self._t("col_mode"),   anchor="w")
        self._tv.heading('stage', text=self._t('col_stage'), anchor='w')
        self._tv.heading('action', text=self._t('col_action'), anchor='w')
        self._tv.column("sel",    width=36,  minwidth=30,  stretch=False, anchor="center")
        self._tv.column("idx",    width=48,  minwidth=40,  stretch=False, anchor="center")
        self._tv.column("serial", width=140, minwidth=120, stretch=False, anchor="w")
        self._tv.column("status", width=80,  minwidth=60,  stretch=False, anchor="center")
        self._tv.column("uptime", width=76,  minwidth=60,  stretch=False, anchor="center")
        self._tv.column("mode", width=130, minwidth=100, stretch=False, anchor="w")
        self._tv.column('stage', width=220, minwidth=150, stretch=True, anchor='w')
        self._tv.column('action', width=260, minwidth=180, stretch=True, anchor='w')
        self._style_treeview()

        sb = ttk.Scrollbar(tv_frame, orient="vertical", command=self._tv.yview)
        self._tv.configure(yscrollcommand=sb.set)
        hsb = ttk.Scrollbar(tv_frame, orient='horizontal', command=self._tv.xview)
        self._tv.configure(xscrollcommand=hsb.set)
        tv_frame.rowconfigure(0, weight=1)
        tv_frame.columnconfigure(0, weight=1)
        self._tv.grid(row=0, column=0, sticky='nsew')
        sb.grid(row=0, column=1, sticky='ns')
        hsb.grid(row=1, column=0, sticky='ew')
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

    def _rebuild_cat_selector(self, keep: str = None):
        """Fill the category combobox in the current language (labels are localized)."""
        cats = list(BOT_MENU.keys())
        labels = [_cat_display(c, self._lang) for c in cats]
        self._cat_map = dict(zip(labels, cats))
        self._cb_cat["values"] = labels
        target = keep or self._cat_key
        idx = cats.index(target) if target in cats else 0
        if cats:
            self._cb_cat.current(idx)
            self._cat_key = cats[idx]

    def _on_cat_change(self, event=None):
        cat = self._cat_map.get(self._var_cat.get(), self._var_cat.get())
        if cat not in BOT_MENU:
            cat = next(iter(BOT_MENU), "")
        self._cat_key = cat
        items = BOT_MENU.get(cat, [])
        # Keep a (label, value) list instead of a label→value dict: two modes in
        # different categories may legitimately share the same display label.
        self._mode_items = [(_mode_display(value, self._lang), value) for _, value in items]
        labels = [label for label, _ in self._mode_items]
        self._cb_mode["values"] = labels
        if labels:
            self._cb_mode.current(0)
        if event is not None:
            self._remember_selection()

    def _on_mode_change(self, event=None):
        self._remember_selection()

    def _remember_selection(self):
        try:
            self._settings.setValue("last_mode", {
                "cat":  self._cat_key,
                "mode": self._get_selected_mode_value(),
            })
        except Exception:
            pass

    def _restore_last_selection(self):
        """Restore the category/mode the operator used last (survives restarts)."""
        saved = self._settings.value("last_mode")
        if not isinstance(saved, dict):
            return
        cat = saved.get("cat")
        if cat in BOT_MENU:
            self._cb_cat.current(list(BOT_MENU).index(cat))
            self._on_cat_change()
        mode = saved.get("mode")
        if mode:
            for i, (_, value) in enumerate(self._mode_items):
                if value == mode:
                    self._cb_mode.current(i)
                    break

    def _get_selected_mode_value(self) -> str:
        # Index-based lookup is immune to duplicate labels and language changes.
        idx = self._cb_mode.current()
        if 0 <= idx < len(getattr(self, "_mode_items", [])):
            return self._mode_items[idx][1]
        name = self._var_mode.get()
        for _label, value in BOT_MENU.get(getattr(self, "_cat_key", ""), []):
            if _label == name or _mode_display(value, self._lang) == name:
                return value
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
            current_order = self._tv.get_children()
            existing = set(current_order)
            desired_order = tuple(str(d['index']) for d in data)
            removed = existing - set(desired_order)
            if removed:
                self._tv.delete(*removed)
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
                iid = str(idx)
                values = (sel, idx, serial, st_txt, up_txt, mode,
                          d.get('stage', '-'), d.get('action', '-'))
                if iid in existing:
                    previous = self._tv.item(iid)
                    if tuple(map(str, previous['values'])) != tuple(map(str, values)) or previous['tags'] != (tag,):
                        self._tv.item(iid, values=values, tags=(tag,))
                else:
                    self._tv.insert("", "end", iid=iid, values=values, tags=(tag,))
            if current_order != desired_order:
                for position, iid in enumerate(desired_order):
                    self._tv.move(iid, "", position)
        else:
            self._update_card_view(data)


        self._lbl_total.config(  text=str(len(data)))
        self._lbl_running.config(text=str(running))
        self._lbl_sel.config(    text=str(len(self._selection)))

        # อัปเดต session stats badges — sync จาก stats.json โดยตรง
        if hasattr(self, "_lbl_stat_heroes"):
            try:
                self._stats = read_stats()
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
            self._sb_running.config(text=f"● {running} {self._t('sb_run')}")
            self._sb_stopped.config(text=f"○ {stopped} {self._t('sb_stop')}")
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
        if self._progress_job is None:
            self._refresh_progress()
        def _loop():
            self._refresh_devices()
            self._refresh_job = self.root.after(3000, _loop)
        _loop()

    def _refresh_progress(self):
        self._progress_job = None
        if self.root.winfo_viewable() and self._current_tab == 'dashboard':
            # Do not rescan ADB, reread stats, rebuild rows or refresh logs here.
            data = manager.get_status_json(scan=False)
            for item in data:
                idx = item['index']
                stage = item.get('stage', '-')
                action = item.get('action', '-')
                if self._view_mode == 'list' and self._tv.exists(str(idx)):
                    for column, text in (('stage', stage), ('action', action)):
                        if self._tv.set(str(idx), column) != text:
                            self._tv.set(str(idx), column, text)
                elif idx in self._card_progress_labels:
                    label = self._card_progress_labels[idx]
                    text = f'{stage}\n{action}'
                    if label.cget('text') != text:
                        label.config(text=text)
        interval = 500 if self.root.winfo_viewable() and self._current_tab == 'dashboard' else 1500
        self._progress_job = self.root.after(interval, self._refresh_progress)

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

            tk.Frame(preset_bar, bg=BORDER, width=1).pack(side="left", fill="y", padx=6, pady=3)

            def _export_code_click():
                if _mode[0] == "visual":
                    self._save_vis("config", _widgets)
                else:
                    self._save_editor("config", txt)
                self._show_export_code_dialog()

            def _import_code_click():
                self._show_import_code_dialog(_mode, _widgets, txt)

            _pbtn("🔗 Export Code", CYAN,   _export_code_click).pack(side="left", padx=2)
            _pbtn("📋 Import Code", YELLOW, _import_code_click).pack(side="left", padx=2)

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
        _toggle("bypassguest", "บายพาสเกรซ (US Guest Login)")

        # ── Section: Log ──
        _sec("📋  Log & Debug")
        _toggle("showlog_action",         "โชว์ Log Action")
        _toggle("log_scan",              "โชว์ Log สแกน")
        _toggle("log_succes",            "โชว์ Log เฉพาะเจอ ตัว/เกียร์")

        # ── Section: Random & Gacha ──
        _sec("🎲  การสุ่ม & กาชา")
        _toggle("ruby_use",              "ใช้สุ่มด้วยบี้  (ruby_use)")
        _toggle("scanname0_or_scanpic1", "สแกนด้วยภาพ[สุ่มตัว]  (1=ภาพ  0=ชื่อ)")
        _num("max_loop",     "Max Loop สแกน",              1, 10)
        _num("count_random", "จำนวนรอบสุ่ม  (count_random)", 1, 9999)
        _num("gachaselect",  "เลือกตู้กาชา  (1-7)",          1, 7)

        # ── Section: Hero conditions ──
        _sec("🦸  เงื่อนไขตัวละคร")
        _yt_row_hero = tk.Frame(container, bg=BG)
        _yt_row_hero.pack(fill="x", padx=14, pady=(2, 0))
        tk.Label(_yt_row_hero,
                 text="  + เจอคำนี้  |  - ไม่เอาคำนี้  |  = ชื่อที่แสดงผล",
                 bg=BG, fg=FG_DIM, font=("Segoe UI", 8)).pack(side="left")
        tk.Button(_yt_row_hero, text="▶  คลิปสอนตั้งค่า",
                  bg="#CC0000", fg="#FFFFFF",
                  font=("Segoe UI Semibold", 8),
                  bd=0, relief="flat", cursor="hand2", padx=10, pady=3,
                  activebackground="#FF0000", activeforeground="#FFFFFF",
                  command=lambda: __import__("webbrowser").open(
                      "https://www.youtube.com/watch?v=Bx21LC52g_Y&t=371s")
                  ).pack(side="right", padx=(4, 0))
        tk.Button(_yt_row_hero, text="📖  Rangerbook",
                  bg="#1a3a5c", fg="#7ec8e3",
                  font=("Segoe UI Semibold", 8),
                  bd=0, relief="flat", cursor="hand2", padx=10, pady=3,
                  activebackground="#1e4d7a", activeforeground="#FFFFFF",
                  command=lambda: __import__("webbrowser").open(
                      "https://rangers.lerico.net/en/rangers-book")
                  ).pack(side="right", padx=(4, 0))
        tk.Button(_yt_row_hero, text="📗  Guidebook",
                  bg="#1a4a2a", fg="#56d364",
                  font=("Segoe UI Semibold", 8),
                  bd=0, relief="flat", cursor="hand2", padx=10, pady=3,
                  activebackground="#1e5c32", activeforeground="#FFFFFF",
                  command=lambda: __import__("webbrowser").open(
                      "https://guidebookbot.jeabdookdui.com/")
                  ).pack(side="right", padx=(4, 0))

        hw_row = tk.Frame(container, bg=BG)
        hw_row.pack(fill="x", padx=14, pady=(4, 2))
        tk.Label(hw_row, text="จำนวนเงื่อนไข  (herowant)",
                 bg=BG, fg=FG, font=("Segoe UI", 9), width=32, anchor="w").pack(side="left")
        hero_count_var = tk.StringVar(value="9")
        widgets["herowant"] = hero_count_var
        tk.Spinbox(hw_row, textvariable=hero_count_var, from_=1, to=40, width=5,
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
                _rebuild_hero(max(1, min(40, int(hero_count_var.get()))))
            except ValueError:
                pass
        hero_count_var.trace_add("write", _hero_count_changed)

        # ── Section: Gear conditions ──
        _sec("⚙️  เงื่อนไขเกียร์")
        _yt_row_gear = tk.Frame(container, bg=BG)
        _yt_row_gear.pack(fill="x", padx=14, pady=(2, 0))
        tk.Label(_yt_row_gear,
                 text="  + เจอคำนี้  |  - ไม่เอาคำนี้  |  = ชื่อที่แสดงผล",
                 bg=BG, fg=FG_DIM, font=("Segoe UI", 8)).pack(side="left")
        tk.Button(_yt_row_gear, text="▶  คลิปสอนตั้งค่า",
                  bg="#CC0000", fg="#FFFFFF",
                  font=("Segoe UI Semibold", 8),
                  bd=0, relief="flat", cursor="hand2", padx=10, pady=3,
                  activebackground="#FF0000", activeforeground="#FFFFFF",
                  command=lambda: __import__("webbrowser").open(
                      "https://www.youtube.com/watch?v=Bx21LC52g_Y&t=371s")
                  ).pack(side="right", padx=(4, 0))
        tk.Button(_yt_row_gear, text="📖  Rangerbook",
                  bg="#1a3a5c", fg="#7ec8e3",
                  font=("Segoe UI Semibold", 8),
                  bd=0, relief="flat", cursor="hand2", padx=10, pady=3,
                  activebackground="#1e4d7a", activeforeground="#FFFFFF",
                  command=lambda: __import__("webbrowser").open(
                      "https://rangers.lerico.net/en/rangers-book")
                  ).pack(side="right", padx=(4, 0))
        tk.Button(_yt_row_gear, text="📗  Guidebook",
                  bg="#1a4a2a", fg="#56d364",
                  font=("Segoe UI Semibold", 8),
                  bd=0, relief="flat", cursor="hand2", padx=10, pady=3,
                  activebackground="#1e5c32", activeforeground="#FFFFFF",
                  command=lambda: __import__("webbrowser").open(
                      "https://guidebookbot.jeabdookdui.com/")
                  ).pack(side="right", padx=(4, 0))

        gw_row = tk.Frame(container, bg=BG)
        gw_row.pack(fill="x", padx=14, pady=(4, 2))
        tk.Label(gw_row, text="จำนวนเงื่อนไข  (gearwant)",
                 bg=BG, fg=FG, font=("Segoe UI", 9), width=32, anchor="w").pack(side="left")
        gear_count_var = tk.StringVar(value="5")
        widgets["gearwant"] = gear_count_var
        tk.Spinbox(gw_row, textvariable=gear_count_var, from_=1, to=40, width=5,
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
                _rebuild_gear(max(1, min(40, int(gear_count_var.get()))))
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
        _num("herowant",     "herowant",            1,   40)
        _num("gearwant",     "gearwant",            1,   40)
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
            self._toast("✔ Export สำเร็จ")
        except Exception as e:
            self._toast(f"✗ {e}", color=RED)

    def _toggle_view_mode(self):
        if self._view_mode == "list":
            self._view_mode = "card"
            self._tv_frame.pack_forget()
            self._card_outer.pack(fill="both", expand=True)
            self._btn_view.config(text=self._t("sb_list"), fg=CYAN)
        else:
            self._view_mode = "list"
            self._card_outer.pack_forget()
            self._tv_frame.pack(fill="both", expand=True)
            self._btn_view.config(text=self._t("sb_cards"), fg=FG_DIM)
        self._refresh_devices()

    def _update_card_view(self, data):
        self._card_progress_labels = {}
        for w in self._card_inner.winfo_children():
            w.destroy()
        if not data:
            tk.Label(self._card_inner, text=self._t("sb_no_device"), bg=BG, fg=FG_DIM,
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
            progress = tk.Label(card, bg=BG2, fg=FG, font=('Segoe UI', 8),
                                anchor='w', justify='left', wraplength=210,
                                text=f"{d.get('stage', '-')}\n{d.get('action', '-')}")
            progress.pack(fill='x', padx=8, pady=(0, 6))
            self._card_progress_labels[idx] = progress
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
            self._stats = read_stats()
        except (OSError, ValueError) as exc:
            print(f"[STATS] Could not load statistics: {exc}")

    def _save_stats(self):
        try:
            write_stats(self._stats)
        except (OSError, ValueError) as exc:
            print(f"[STATS] Could not save statistics: {exc}")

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
            empty_stats = {"heroes": {}, "gears": {}}
            try:
                write_stats(empty_stats)
            except (OSError, ValueError) as exc:
                print(f"[STATS] Could not reset statistics: {exc}")
                self._toast("Stats reset failed", color=RED)
                return
            self._stats = empty_stats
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

    def _show_export_code_dialog(self):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                content = f.read()
            code = _encode_config_code(content)
        except Exception as e:
            self._toast(f"✗ {e}", color=RED)
            return

        dlg = tk.Toplevel(self.root)
        dlg.title("Export Code")
        dlg.resizable(True, True)
        dlg.configure(bg=BG)
        dlg.attributes("-topmost", True)
        dlg.grab_set()
        self.root.update_idletasks()
        px = self.root.winfo_x() + self.root.winfo_width()  // 2 - 220
        py = self.root.winfo_y() + self.root.winfo_height() // 2 - 90
        dlg.geometry(f"440x200+{px}+{py}")
        dlg.minsize(320, 170)

        tk.Label(dlg, text="โค้ดตั้งค่า — คัดลอกไปแชร์ให้คนอื่นได้เลย",
                 bg=BG, fg=FG, font=("Segoe UI", 9)).pack(pady=(16, 6))

        txt_f = tk.Frame(dlg, bg=BG)
        txt_f.pack(fill="both", expand=True, padx=16)
        code_txt = tk.Text(txt_f, height=5, bg=BG3, fg=GREEN,
                            insertbackground=CYAN, font=("Consolas", 9),
                            bd=0, relief="flat", wrap="char")
        code_txt.pack(side="left", fill="both", expand=True)
        vsb = ttk.Scrollbar(txt_f, orient="vertical", command=code_txt.yview)
        vsb.pack(side="right", fill="y")
        code_txt.configure(yscrollcommand=vsb.set)
        code_txt.insert("1.0", code)
        code_txt.config(state="disabled")

        def _copy():
            try:
                if pyperclip:
                    pyperclip.copy(code)
                else:
                    self.root.clipboard_clear()
                    self.root.clipboard_append(code)
            except Exception:
                self.root.clipboard_clear()
                self.root.clipboard_append(code)
            self._toast("✔ คัดลอกโค้ดแล้ว")

        tk.Button(dlg, text="📋 คัดลอก", bg=BG3, fg=GREEN,
                  font=("Segoe UI Semibold", 9), bd=0, relief="flat",
                  cursor="hand2", padx=14, pady=5,
                  activebackground="#2d333b", activeforeground=GREEN,
                  command=_copy).pack(pady=10)
        dlg.bind("<Escape>", lambda _: dlg.destroy())

    def _show_import_code_dialog(self, _mode, _widgets, txt):
        dlg = tk.Toplevel(self.root)
        dlg.title("Import Code")
        dlg.resizable(True, True)
        dlg.configure(bg=BG)
        dlg.attributes("-topmost", True)
        dlg.grab_set()
        self.root.update_idletasks()
        px = self.root.winfo_x() + self.root.winfo_width()  // 2 - 220
        py = self.root.winfo_y() + self.root.winfo_height() // 2 - 90
        dlg.geometry(f"440x220+{px}+{py}")
        dlg.minsize(320, 190)

        tk.Label(dlg, text="วางโค้ดตั้งค่าที่ได้รับมาตรงนี้:",
                 bg=BG, fg=FG, font=("Segoe UI", 9)).pack(pady=(16, 6))

        txt_f = tk.Frame(dlg, bg=BG)
        txt_f.pack(fill="both", expand=True, padx=16)
        code_txt = tk.Text(txt_f, height=5, bg=BG3, fg=FG,
                            insertbackground=CYAN, font=("Consolas", 9),
                            bd=0, relief="flat", wrap="char")
        code_txt.pack(side="left", fill="both", expand=True)
        vsb = ttk.Scrollbar(txt_f, orient="vertical", command=code_txt.yview)
        vsb.pack(side="right", fill="y")
        code_txt.configure(yscrollcommand=vsb.set)

        def _get_clipboard() -> str:
            try:
                if pyperclip:
                    return pyperclip.paste()
            except Exception:
                pass
            try:
                return self.root.clipboard_get()
            except Exception:
                return ""

        def _paste_clipboard(_event=None):
            clip = _get_clipboard().strip()
            if clip:
                code_txt.delete("1.0", "end")
                code_txt.insert("1.0", clip)
            return "break"

        # right-click context menu: วาง (paste)
        menu = tk.Menu(code_txt, tearoff=0, bg=BG3, fg=FG,
                        activebackground=BORDER, activeforeground=CYAN)
        menu.add_command(label="วาง (Paste)", command=_paste_clipboard)
        def _popup_menu(e):
            menu.tk_popup(e.x_root, e.y_root)
        code_txt.bind("<Button-3>", _popup_menu)
        code_txt.bind("<Control-v>", _paste_clipboard)
        code_txt.bind("<Control-V>", _paste_clipboard)

        def _do():
            raw = code_txt.get("1.0", "end").strip()
            if not raw:
                self._toast("✗ ยังไม่มีโค้ด", color=RED)
                return
            try:
                content = _decode_config_code(raw)
                cp = configparser.RawConfigParser()
                cp.read_string(content)
                updates = {k.lower(): v for sec in cp.sections() for k, v in cp.items(sec)}
                if not updates:
                    raise ValueError("empty config code")
            except Exception:
                self._toast("✗ โค้ดไม่ถูกต้องหรือเสียหาย", color=RED)
                return
            try:
                _merge_ini_updates(CONFIG_PATH, updates)
            except Exception as e:
                self._toast(f"✗ {e}", color=RED)
                return
            if _mode[0] == "visual":
                self._load_vis("config", _widgets)
            else:
                self._load_editor("config", txt)
            dlg.destroy()
            self._toast("✔ นำเข้าค่าตั้งค่าแล้ว")

        btn_row = tk.Frame(dlg, bg=BG)
        btn_row.pack(pady=10)
        tk.Button(btn_row, text="📋 วางจากคลิปบอร์ด", bg=BG3, fg=CYAN,
                  font=("Segoe UI Semibold", 9), bd=0, relief="flat",
                  cursor="hand2", padx=14, pady=5,
                  activebackground="#2d333b", activeforeground=CYAN,
                  command=_paste_clipboard).pack(side="left", padx=4)
        tk.Button(btn_row, text="📥 นำเข้า", bg=BG3, fg=GREEN,
                  font=("Segoe UI Semibold", 9), bd=0, relief="flat",
                  cursor="hand2", padx=14, pady=5,
                  activebackground="#2d333b", activeforeground=GREEN,
                  command=_do).pack(side="left", padx=4)
        dlg.bind("<Escape>", lambda _: dlg.destroy())

        def _grab_focus():
            dlg.focus_force()
            code_txt.focus_set()
        dlg.after(120, _grab_focus)

    def _build_proxy(self, parent) -> tk.Frame:
        frm = tk.Frame(parent, bg=BG)

        hdr = tk.Frame(frm, bg=BG2, height=30)
        hdr.pack(fill="x")
        hdr.pack_propagate(False)
        tk.Label(hdr, text=f"  ▸ Proxy  ({PROXY_CONFIG_PATH}  |  {PROXY_LIST_PATH})",
                 bg=BG2, fg=FG_DIM, font=("Segoe UI", 8)).pack(side="left", pady=4)

        btn_bar = tk.Frame(frm, bg=BG, pady=8)
        btn_bar.pack(fill="x", padx=16)

        tk.Button(btn_bar, text="💾 บันทึก & ใช้งาน",
                  bg="#1a2e1a", fg=GREEN, font=("Segoe UI Semibold", 9),
                  bd=0, relief="flat", cursor="hand2", padx=12, pady=5,
                  activebackground="#233d23", activeforeground=GREEN,
                  command=self._save_proxy_page).pack(side="left", padx=(0, 6))

        tk.Button(btn_bar, text="🧪 ทดสอบ Proxy",
                  bg=BG3, fg=CYAN, font=("Segoe UI Semibold", 9),
                  bd=0, relief="flat", cursor="hand2", padx=12, pady=5,
                  activebackground="#1a3a5c", activeforeground=CYAN,
                  command=self._test_proxy_page).pack(side="left", padx=4)

        tk.Button(btn_bar, text="🔄 สลับ Proxy ทุกจอ",
                  bg=BG3, fg=FG, font=("Segoe UI", 9),
                  bd=0, relief="flat", cursor="hand2", padx=10, pady=5,
                  command=self._rotate_proxy_now).pack(side="left", padx=4)

        tk.Button(btn_bar, text="🧹 ล้าง Proxy ในจอ",
                  bg=BG3, fg=RED, font=("Segoe UI", 9),
                  bd=0, relief="flat", cursor="hand2", padx=10, pady=5,
                  command=self._clear_proxy_devices).pack(side="left", padx=4)

        tk.Button(btn_bar, text="↻ รีเฟรชสถานะ",
                  bg=BG3, fg=FG_DIM, font=("Segoe UI", 9),
                  bd=0, relief="flat", cursor="hand2", padx=10, pady=5,
                  command=self._refresh_proxy_status_box).pack(side="right")

        card = tk.Frame(frm, bg=BG2, highlightthickness=1, highlightbackground=BORDER)
        card.pack(fill="x", padx=16, pady=(0, 8))

        self._proxy_enabled_var = tk.IntVar(value=0)
        self._proxy_rot_var = tk.StringVar(value="per_reroll")
        self._proxy_route_var = tk.StringVar(value="hybrid")
        self._proxy_rotate_url_var = tk.StringVar(value="")
        self._proxy_cooldown_var = tk.StringVar(value="15")

        r1 = tk.Frame(card, bg=BG2)
        r1.pack(fill="x", padx=12, pady=(8, 4))
        tk.Label(r1, text="ใช้งาน Proxy:", bg=BG2, fg=FG,
                 font=("Segoe UI", 9), width=18, anchor="w").pack(side="left")
        en_btn = tk.Button(r1, bg=BG3, bd=0, relief="flat", cursor="hand2",
                           font=("Segoe UI Semibold", 9), width=10)
        def _upd_en(*_):
            if self._proxy_enabled_var.get():
                en_btn.config(text="● เปิด", fg=GREEN, bg="#1a2e1a",
                              activebackground="#1a2e1a", activeforeground=GREEN)
            else:
                en_btn.config(text="○ ปิด", fg=FG_DIM, bg=BG3,
                              activebackground=BG3, activeforeground=FG_DIM)
        en_btn.config(command=lambda: (
            self._proxy_enabled_var.set(0 if self._proxy_enabled_var.get() else 1), _upd_en()
        ))
        self._proxy_enabled_var.trace_add("write", _upd_en)
        _upd_en()
        en_btn.pack(side="left", padx=(0, 14))

        tk.Label(r1, text="โหมดหมุน Proxy:", bg=BG2, fg=FG,
                 font=("Segoe UI", 9)).pack(side="left", padx=(4, 6))
        self._proxy_rot_labels = {
            "per_reroll": "เปลี่ยนทุกรอบรีไอดี (per_reroll)",
            "per_device": "แยก 1 Proxy ต่อจอ (per_device)",
            "fixed":      "ใช้ตัวแรกคงที่ / Gateway (fixed)",
        }
        self._proxy_rot_rev = {v: k for k, v in self._proxy_rot_labels.items()}
        self._proxy_rot_cb = ttk.Combobox(
            r1, textvariable=self._proxy_rot_var, state="readonly", width=32,
            values=list(self._proxy_rot_labels.values()),
        )
        self._proxy_rot_cb.pack(side="left")

        r2 = tk.Frame(card, bg=BG2)
        r2.pack(fill="x", padx=12, pady=4)
        tk.Label(r2, text="วิธีส่งทราฟฟิก:", bg=BG2, fg=FG,
                 font=("Segoe UI", 9), width=18, anchor="w").pack(side="left")
        self._proxy_route_labels = {
            "hybrid":     "Hybrid (http_proxy + iptables 80/443 + ปิด QUIC)",
            "http_proxy": "Android http_proxy เท่านั้น",
        }
        self._proxy_route_rev = {v: k for k, v in self._proxy_route_labels.items()}
        self._proxy_route_cb = ttk.Combobox(
            r2, textvariable=self._proxy_route_var, state="readonly", width=44,
            values=list(self._proxy_route_labels.values()),
        )
        self._proxy_route_cb.pack(side="left", padx=(0, 14))

        tk.Label(r2, text="Cooldown (วิ):", bg=BG2, fg=FG,
                 font=("Segoe UI", 9)).pack(side="left", padx=(4, 4))
        tk.Spinbox(r2, textvariable=self._proxy_cooldown_var, from_=1, to=600, width=5,
                   bg=BG3, fg=FG, insertbackground=CYAN, buttonbackground=BG3,
                   relief="flat", font=("Segoe UI", 9)).pack(side="left")

        r3 = tk.Frame(card, bg=BG2)
        r3.pack(fill="x", padx=12, pady=(4, 10))
        tk.Label(r3, text="Rotate IP URL:", bg=BG2, fg=FG,
                 font=("Segoe UI", 9), width=18, anchor="w").pack(side="left")
        tk.Entry(r3, textvariable=self._proxy_rotate_url_var, bg=BG3, fg=FG,
                 insertbackground=CYAN, relief="flat",
                 font=("Consolas", 9)).pack(side="left", fill="x", expand=True, ipady=4)
        tk.Label(r3, text="  (ลิงก์รีเซ็ต IP ของ 4G/Mobile Proxy, ว่างหรือ 0 = ปิด)",
                 bg=BG2, fg=FG_DIM, font=("Segoe UI", 8)).pack(side="left")

        # Proxy list editor
        lbl_list = tk.Frame(frm, bg=BG)
        lbl_list.pack(fill="x", padx=16, pady=(2, 2))
        tk.Label(lbl_list, text="รายการ Proxy (1 บรรทัดต่อ 1 ตัว)",
                 bg=BG, fg=CYAN, font=("Segoe UI Semibold", 9)).pack(side="left")
        tk.Label(lbl_list,
                 text="  รองรับ: ip:port | ip:port:user:pass | http://user:pass@ip:port | socks5://user:pass@ip:port",
                 bg=BG, fg=FG_DIM, font=("Segoe UI", 8)).pack(side="left")

        self._proxy_txt = scrolledtext.ScrolledText(
            frm, bg=BG3, fg=FG, insertbackground=CYAN, relief="flat",
            font=("Consolas", 9), height=9, undo=True,
        )
        self._proxy_txt.pack(fill="both", expand=True, padx=16, pady=(0, 8))

        # Status / Test output
        tk.Label(frm, text="สถานะอุปกรณ์ & ผลทดสอบ Proxy",
                 bg=BG, fg=CYAN, font=("Segoe UI Semibold", 9)).pack(anchor="w", padx=16, pady=(0, 2))
        self._proxy_status_txt = scrolledtext.ScrolledText(
            frm, bg=BG2, fg=FG_DIM, relief="flat", font=("Consolas", 8),
            height=7, state="disabled",
        )
        self._proxy_status_txt.pack(fill="x", padx=16, pady=(0, 12))

        self._load_proxy_page()
        return frm

    def _set_proxy_status_text(self, text: str):
        if not hasattr(self, "_proxy_status_txt"):
            return
        self._proxy_status_txt.config(state="normal")
        self._proxy_status_txt.delete("1.0", "end")
        self._proxy_status_txt.insert("1.0", text)
        self._proxy_status_txt.config(state="disabled")

    def _load_proxy_page(self):
        proxy_bridge.ensure_default_files()
        s = proxy_bridge.load_proxy_settings()
        self._proxy_enabled_var.set(1 if s.get("enabled", "0") in ("1", "true", "yes") else 0)
        rot_code = s.get("rotation", "per_reroll")
        route_code = s.get("route", "hybrid")
        self._proxy_rot_var.set(self._proxy_rot_labels.get(rot_code, self._proxy_rot_labels["per_reroll"]))
        self._proxy_route_var.set(self._proxy_route_labels.get(route_code, self._proxy_route_labels["hybrid"]))
        raw_url = s.get("rotate_url", "0")
        self._proxy_rotate_url_var.set("" if raw_url in ("0", "") else raw_url)
        self._proxy_cooldown_var.set(s.get("rotate_cooldown", "15"))
        try:
            with open(PROXY_LIST_PATH, "r", encoding="utf-8") as f:
                list_text = f.read()
        except OSError:
            list_text = ""
        self._proxy_txt.delete("1.0", "end")
        self._proxy_txt.insert("1.0", list_text)
        self._refresh_proxy_status_box()

    def _save_proxy_page(self):
        enabled = "1" if self._proxy_enabled_var.get() else "0"
        rot_code = self._proxy_rot_rev.get(self._proxy_rot_var.get(), "per_reroll")
        route_code = self._proxy_route_rev.get(self._proxy_route_var.get(), "hybrid")
        rot_url = self._proxy_rotate_url_var.get().strip() or "0"
        try:
            cd = str(max(1, int(self._proxy_cooldown_var.get())))
        except ValueError:
            self._toast("✗ Cooldown ต้องเป็นตัวเลข (วินาที)", color=RED)
            return
        raw_list = self._proxy_txt.get("1.0", "end-1c")
        specs = proxy_bridge.parse_proxy_list(raw_list)
        if enabled == "1" and not specs:
            self._toast("✗ กรุณาใส่ Proxy อย่างน้อย 1 บรรทัดก่อนเปิดใช้งาน", color=RED)
            return

        proxy_bridge.save_proxy_settings(
            {
                "enabled": enabled,
                "rotation": rot_code,
                "route": route_code,
                "rotate_url": rot_url,
                "rotate_cooldown": cd,
            },
            proxy_list_text=raw_list,
        )
        manager.log(f"Proxy saved: enabled={enabled} pool={len(specs)} mode={rot_code}/{route_code}")
        self._toast(f"✔ บันทึก Proxy แล้ว ({len(specs)} รายการ)")

        def _apply():
            mgr = proxy_bridge.get_proxy_manager()
            if enabled == "1":
                mgr.sync_once()
            else:
                mgr.disable_all("GUI disabled")
            self.root.after(0, self._refresh_proxy_status_box)

        threading.Thread(target=_apply, daemon=True, name="ProxyApply").start()

    def _refresh_proxy_status_box(self):
        snap = proxy_bridge.get_proxy_manager().get_status_snapshot()
        lines = [
            f"Status: {'ON' if snap['enabled'] else 'OFF'}  |  Pool: {snap['pool_size']}  |  "
            f"Rotation: {snap['rotation']}  |  Route: {snap['route']}  |  API Port: {snap['ctrl_port']}"
        ]
        if snap["devices"]:
            lines.append("-" * 72)
            for d in snap["devices"]:
                lines.append(
                    f"  {d['serial']:<18} local=:{d['local_port']:<6} "
                    f"route={d['route']:<10} -> {d['proxy']}"
                )
        else:
            lines.append("  (ยังไม่มีจอที่ตั้งค่า Proxy หรือ Proxy ปิดอยู่)")
        self._set_proxy_status_text("\n".join(lines))

    def _test_proxy_page(self):
        raw_list = self._proxy_txt.get("1.0", "end-1c")
        specs = proxy_bridge.parse_proxy_list(raw_list)
        if not specs:
            self._toast("✗ ไม่พบ Proxy ที่ถูกต้องในรายการ", color=RED)
            return
        self._set_proxy_status_text(f"กำลังทดสอบ {len(specs)} Proxy... (อาจใช้เวลา 2-8 วินาที)")

        def _run():
            results = proxy_bridge.test_proxy_list(specs)
            ok_cnt = sum(1 for r in results if r.get("ok"))
            out = [f"ผลทดสอบ Proxy: ใช้งานได้ {ok_cnt}/{len(results)} ตัว", "-" * 72]
            for r in results:
                if r.get("ok"):
                    out.append(f"  ✔ {r['proxy']:<36} IP={r['ip']:<16} ({r['latency_ms']} ms)")
                else:
                    out.append(f"  ✘ {r['proxy']:<36} ERR: {r.get('error', '')}")
            txt = "\n".join(out)
            self.root.after(0, lambda: self._set_proxy_status_text(txt))

        threading.Thread(target=_run, daemon=True, name="ProxyTest").start()

    def _rotate_proxy_now(self):
        def _run():
            res = proxy_bridge.get_proxy_manager().rotate_all("GUI manual")
            self.root.after(0, lambda: (
                self._refresh_proxy_status_box(),
                self._toast(f"🔄 สลับ Proxy แล้ว {len(res)} จอ"),
            ))
        threading.Thread(target=_run, daemon=True, name="ProxyRotateNow").start()

    def _clear_proxy_devices(self):
        def _run():
            proxy_bridge.get_proxy_manager().disable_all("GUI clear")
            self.root.after(0, lambda: (
                self._refresh_proxy_status_box(),
                self._toast("🧹 ล้าง Proxy ออกจากทุกจอแล้ว"),
            ))
        threading.Thread(target=_run, daemon=True, name="ProxyClearAll").start()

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
        self._sched_mode_items: list = []
        self._sched_saved_mode: str = ""
        self._sched_saved_label: str = ""

        self._load_schedule()

        def _section(title, color, str_key=None):
            f = tk.Frame(body, bg=BG2, highlightthickness=1,
                         highlightbackground=BORDER)
            f.pack(fill="x", pady=6)
            lbl = tk.Label(f, text=title, bg=BG2, fg=color,
                           font=("Segoe UI Semibold", 10))
            lbl.pack(anchor="w", padx=14, pady=(10, 2))
            if str_key:
                self._reg(lbl, str_key)
            return f

        def _toggle_row(parent, var, label, color, str_key=None):
            row = tk.Frame(parent, bg=BG2)
            row.pack(fill="x", padx=14, pady=4)
            lbl = tk.Label(row, text=label, bg=BG2, fg=FG,
                           font=("Segoe UI", 9), width=28, anchor="w")
            lbl.pack(side="left")
            if str_key:
                self._reg(lbl, str_key)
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

        def _time_row(parent, h_var, m_var, label, str_key=None):
            row = tk.Frame(parent, bg=BG2)
            row.pack(fill="x", padx=14, pady=4)
            lbl = tk.Label(row, text=label, bg=BG2, fg=FG,
                           font=("Segoe UI", 9), width=28, anchor="w")
            lbl.pack(side="left")
            if str_key:
                self._reg(lbl, str_key)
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

        start_sec = _section("▶  เริ่มบอทอัตโนมัติ", GREEN, "sched_start_lbl")
        _toggle_row(start_sec, self._sched_start_en, "เปิดใช้งาน", GREEN, "sched_enable")
        _time_row(start_sec, self._sched_start_h, self._sched_start_m,
                  "เวลาที่กำหนด", "sched_time_lbl")
        # Mode selector
        mode_row = tk.Frame(start_sec, bg=BG2)
        mode_row.pack(fill="x", padx=14, pady=4)
        mode_lbl = tk.Label(mode_row, text="โหมดที่รัน", bg=BG2, fg=FG,
                            font=("Segoe UI", 9), width=28, anchor="w")
        mode_lbl.pack(side="left")
        self._reg(mode_lbl, "sched_mode_lbl")
        all_mode_labels = []
        for cat, items in BOT_MENU.items():
            for name, val in items:
                lbl = f"{_cat_display(cat, self._lang)} › {_mode_display(val, self._lang)}"
                all_mode_labels.append(lbl)
                self._sched_mode_map[lbl] = val
        self._cb_sched_mode = ttk.Combobox(
            mode_row, textvariable=self._sched_mode_var,
            values=all_mode_labels, state="readonly",
            width=34, font=("Segoe UI", 9))
        self._cb_sched_mode.pack(side="left", padx=4)
        self._cb_sched_mode.bind("<<ComboboxSelected>>",
                                 lambda _e: self._update_schedule_status())
        # Restore the saved mode by its stored value (labels change with language).
        self._rebuild_schedule_modes(self._sched_saved_mode or None)
        if not self._sched_saved_mode and self._sched_saved_label:
            for i, (label, _value) in enumerate(self._sched_mode_items):
                if label == self._sched_saved_label:
                    self._cb_sched_mode.current(i)
                    break
        tk.Frame(start_sec, bg=BG, height=6).pack()

        stop_sec = _section("■  หยุดบอทอัตโนมัติ", RED, "sched_stop_lbl")
        _toggle_row(stop_sec, self._sched_stop_en, "เปิดใช้งาน", RED, "sched_enable")
        _time_row(stop_sec, self._sched_stop_h, self._sched_stop_m,
                  "เวลาที่กำหนด", "sched_time_lbl")
        tk.Frame(stop_sec, bg=BG, height=6).pack()

        # ── Status label + save button ──
        self._sched_status_lbl = tk.Label(
            body, text="", bg=BG, fg=FG_DIM, font=("Segoe UI", 8))
        self._sched_status_lbl.pack(pady=(8, 0))

        btn_save_sched = tk.Button(body, text="💾 บันทึกตาราง", bg=BG3, fg=GREEN,
                  font=("Segoe UI Semibold", 9), bd=0, relief="flat",
                  cursor="hand2", padx=16, pady=6,
                  activebackground="#2d333b", activeforeground=GREEN,
                  command=self._save_schedule)
        btn_save_sched.pack(pady=8)
        self._reg(btn_save_sched, "sched_save")
        self._update_schedule_status()
        return frm

    def _rebuild_schedule_modes(self, keep_value: str = None):
        """Rebuild the schedule mode list with labels for the current language."""
        if not hasattr(self, "_cb_sched_mode"):
            return
        if keep_value is None:
            keep_value = self._sched_mode_value()
        items = []
        for cat, entries in BOT_MENU.items():
            for _name, value in entries:
                items.append((f"{_cat_display(cat, self._lang)} › "
                              f"{_mode_display(value, self._lang)}", value))
        self._sched_mode_items = items
        self._sched_mode_map = {label: value for label, value in items}
        self._cb_sched_mode["values"] = [label for label, _ in items]
        for i, (_label, value) in enumerate(items):
            if value == keep_value:
                self._cb_sched_mode.current(i)
                return
        if items:
            self._cb_sched_mode.current(0)

    def _sched_mode_value(self) -> str:
        idx = self._cb_sched_mode.current() if hasattr(self, "_cb_sched_mode") else -1
        items = getattr(self, "_sched_mode_items", [])
        if 0 <= idx < len(items):
            return items[idx][1]
        return ""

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
            if "mode"     in d:
                self._sched_saved_label = str(d["mode"])
                self._sched_mode_var.set(str(d["mode"]))
            if "mode_value" in d:
                self._sched_saved_mode = str(d["mode_value"])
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
            "mode":       self._sched_mode_var.get(),
            "mode_value": self._sched_mode_value(),
        }
        self._settings.setValue("schedule", d)
        self._sched_saved_mode = d["mode_value"]
        self._sched_saved_label = d["mode"]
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
                # The ticker runs every 30 s, so a matching hour:minute is seen
                # twice. Remember the minute that already fired to avoid running
                # the start/stop action a second time within the same minute.
                stamp = now.strftime("%Y%m%d%H%M")
                # START
                if (hasattr(self, "_sched_start_en") and
                        self._sched_start_en.get() == 1):
                    try:
                        sh = int(self._sched_start_h.get())
                        sm = int(self._sched_start_m.get())
                        if (hh == sh and mm == sm
                                and self._sched_fired.get("start") != stamp):
                            self._sched_fired["start"] = stamp
                            val = self._sched_mode_value()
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
                        if (hh == eh and mm == em
                                and self._sched_fired.get("stop") != stamp):
                            self._sched_fired["stop"] = stamp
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

    # ── บอทไก่บี้ promo ──────────────────────────────────────────────────────

    _PROMO_COLORS = [
        "#FFD700", "#FFC000", "#FF9900", "#FF7700",
        "#FF9900", "#FFD700", "#FFFFFF", "#FFD700",
        "#FFE566", "#FFD700", "#FF8800", "#FFD700",
    ]

    def _open_promo_link(self):
        import webbrowser
        webbrowser.open("https://www.facebook.com/profile.php?id=100052636535265")

    def _animate_promo(self):
        try:
            if not self._btn_promo.winfo_viewable():
                self.root.after(1000, self._animate_promo)
                return
            color = self._PROMO_COLORS[self._promo_glow_step % len(self._PROMO_COLORS)]
            self._btn_promo.config(fg=color)
            self._promo_glow_step += 1
        except Exception:
            return
        self.root.after(130, self._animate_promo)


    # ─────────────────────────────────────────────────────────────────────────
