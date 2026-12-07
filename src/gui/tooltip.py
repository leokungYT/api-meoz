# -*- coding: utf-8 -*-
import tkinter as tk

class _Tooltip:
    def __init__(self, widget, text: str):
        self._win  = None
        self._text = text
        widget.bind("<Enter>",  self._show, add="+")
        widget.bind("<Leave>",  self._hide, add="+")
        widget.bind("<Destroy>", self._hide, add="+")

    def _show(self, _=None):
        if self._win:
            return
        try:
            w = self._win = tk.Toplevel()
            w.wm_overrideredirect(True)
            w.attributes("-topmost", True)
            tk.Label(w, text=self._text, bg="#2d333b", fg="#cdd9e5",
                     font=("Segoe UI", 8), relief="flat",
                     padx=7, pady=3).pack()
            # วาง tooltip ใต้ widget
            root_x = w.winfo_pointerx() + 12
            root_y = w.winfo_pointery() + 16
            w.wm_geometry(f"+{root_x}+{root_y}")
        except Exception:
            self._win = None

    def _hide(self, _=None):
        if self._win:
            try:
                self._win.destroy()
            except Exception:
                pass
            self._win = None

