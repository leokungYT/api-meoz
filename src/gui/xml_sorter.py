# -*- coding: utf-8 -*-
import os
import re
import shutil
import threading
import tkinter as tk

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

