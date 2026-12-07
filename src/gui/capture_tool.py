# -*- coding: utf-8 -*-
"""เครื่องมือแคปหน้าจอ MuMu ผ่าน ADB + ตัดครอปภาพ — ย้าย/ปรับจาก captureadb.py เดิม

เปิดผ่าน `launch_capture_tool()` ซึ่งต้องรันใน multiprocessing.Process แยกจากโปรแกรมหลัก
(ไม่ใช่ Toplevel ฝังใน interpreter เดียวกัน) เพราะธีม ttk เป็นค่าระดับ interpreter เดียวทั้งโปรแกรม —
ดูรายละเอียดที่ docstring ของ launch_capture_tool()

สำคัญ: `ttkbootstrap` (และคลาส GUI ที่ใช้มัน) ต้อง import แบบ deferred อยู่ *ข้างใน*
launch_capture_tool() เท่านั้น ห้ามมี `import ttkbootstrap` อยู่ที่ระดับบนสุดของไฟล์นี้ — เพราะไฟล์นี้
ถูก import เข้าไปใน src/gui/main_window.py (โปรเซสหลัก) ตั้งแต่ตอนเปิดโปรแกรม แค่ import
ttkbootstrap เฉยๆ (ยังไม่ทันสร้างหน้าต่างด้วยซ้ำ) ก็เจอมาแล้วว่าทำให้ tk.Button แบบ bd=0/relief=flat
ในหน้าต่างหลักถูก Windows visual styles เข้ามาแทนที่สีที่ตั้งไว้ (bg=BG2 ฯลฯ) กลายเป็นสีฟ้า/ขาวทั้งโปรแกรม
ทั้งที่รันเป็นคนละโปรเซสกับหน้าต่างเครื่องมือแคปภาพแล้วก็ตาม ต้องเลื่อน import ttkbootstrap ให้เกิดขึ้น
เฉพาะตอนที่ launch_capture_tool() ถูกเรียกจริง (คือในโปรเซสลูกเท่านั้น) โปรเซสหลักจะไม่โดน import
เส้นทางนี้เลย
"""
import os
import threading
from datetime import datetime

import cv2
import numpy as np
import requests
from ppadb.client import Client as AdbClient

from src.config import INTERNAL_SERVER_URL


class MuMuADBConnector:
    """ดึงรายชื่อเครื่อง MuMu จาก internal ADB API server ของโปรแกรมหลัก (endpoint `/devices`)
    แทนที่จะ kill-server/start-server/สแกนพอร์ตเอง — เซิร์ฟเวอร์ตัวนี้ (run_internal_adb_server,
    src/adb_server.py) สแกน/เชื่อมต่ออุปกรณ์อยู่แล้วเป็นพื้นหลังตลอดเวลาที่โปรแกรมหลักเปิดอยู่ ถ้าเครื่องมือ
    แคปภาพนี้ไป kill-server เอง จะตัดการเชื่อมต่อ adb ของบอทตัวอื่นที่กำลังรันอยู่พร้อมกันด้วย"""

    def __init__(self):
        self.client = None

    def connect_all(self) -> list:
        try:
            resp = requests.get(INTERNAL_SERVER_URL, timeout=3)
            resp.raise_for_status()
            data = resp.json()
            return [d["address"] for d in data.get("devices", [])]
        except Exception:
            return []

    def capture_screen(self, device_serial):
        if not self.client:
            try:
                self.client = AdbClient(host="127.0.0.1", port=5037)
            except: return None

        try:
            device = self.client.device(device_serial)
            if device:
                screen = device.screencap()
                image = cv2.imdecode(np.frombuffer(screen, dtype=np.uint8), cv2.IMREAD_COLOR)
                return cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
        except Exception:
            pass
        return None


def launch_capture_tool():
    """เปิดเครื่องมือแคปภาพในโปรเซสแยกต่างหาก (เรียกผ่าน multiprocessing.Process จากปุ่มใน GUI หลัก)

    เหตุผลที่ต้องแยกโปรเซส ไม่ฝังเป็น Toplevel ในโปรแกรมหลัก: ธีมของ ttk (ttkbootstrap ใช้ ttk
    ข้างใต้) เป็นค่า *ระดับ Tcl interpreter เดียวทั้งโปรแกรม* ไม่ใช่ระดับหน้าต่าง — ถ้าฝังไว้ใน
    interpreter เดียวกับโปรแกรมหลัก การเรียก ttk.Style()/theme ของเครื่องมือนี้จะเปลี่ยนสีปุ่ม/หน้าต่าง
    ของ GUI หลักไปด้วยทั้งหมด และแค่ import ttkbootstrap เฉยๆ (แม้ไม่ทันสร้างหน้าต่าง) ก็พอแล้วที่จะ
    ทำให้ Windows visual styles เข้ามาแทนที่สีของปุ่ม bd=0/relief=flat ในหน้าต่างหลัก — ทุกอย่างที่
    เกี่ยวกับ ttkbootstrap/tkinter GUI จึงต้อง import และสร้างอยู่ *ข้างใน* ฟังก์ชันนี้เท่านั้น
    เพื่อให้เกิดขึ้นเฉพาะในโปรเซสลูก ไม่กระทบโปรเซสหลักเลย
    """
    from tkinter import Canvas, filedialog, messagebox

    import ttkbootstrap as ttk
    from PIL import Image, ImageTk
    from ttkbootstrap.constants import BOTH, HORIZONTAL, LEFT, X, Y

    class _CaptureToolApp:
        """แคปหน้าจอ MuMu ผ่าน ADB + ตัดครอปภาพ — รันในโปรเซสแยก โดยมี ttk.Window เป็น root ของตัวเอง"""

        def __init__(self, root):
            self.root = root
            self.root.title("ADB SNIPER PRO - Dark Edition")
            self.root.geometry("1300x850")
            self.root.minsize(1000, 700)

            self._init_variables()
            self.adb_manager = MuMuADBConnector()

            self._setup_styles()
            self._build_layout()
            self._bind_events()

            self.root.after(500, self.start_async_scan)

        def _init_variables(self):
            self.original_image = None
            self.tk_image = None
            self.zoom_level = 1.0
            self.pan_x, self.pan_y = 0, 0
            self.rects, self.crops = [], []
            self.current_rect = None
            self.img_w, self.img_h = 0, 0
            self.current_img_coords = (0, 0)

        def _setup_styles(self):
            self.root.style.configure('Custom.TFrame', background='#1e1e1e')
            self.root.style.configure('Dark.TLabelframe', background='#252526', bordercolor='#3e3e42')
            self.root.style.configure('Dark.TLabelframe.Label', background='#252526', foreground='#dcdcdc', font=('Segoe UI', 10, 'bold'))

        def _build_layout(self):
            self.root.grid_rowconfigure(0, weight=1)
            self.root.grid_columnconfigure(1, weight=1)

            # --- LEFT SIDEBAR ---
            sidebar = ttk.Frame(self.root, padding=15, bootstyle="secondary")
            sidebar.grid(row=0, column=0, sticky="ns")

            title = ttk.Label(sidebar, text="ADB SNIPER", font=("Impact", 26), bootstyle="inverse-secondary", anchor="center")
            title.pack(fill=X, pady=(10, 5))
            ttk.Label(sidebar, text="MUMU EDITION", font=("Consolas", 9), bootstyle="inverse-secondary", anchor="center").pack(fill=X, pady=(0, 20))

            # 1. Device Section
            dev_frame = ttk.Labelframe(sidebar, text=" 📱 DEVICES ", padding=10, style='Dark.TLabelframe')
            dev_frame.pack(fill=X, pady=10)

            self.device_combo = ttk.Combobox(dev_frame, state="readonly", bootstyle="primary")
            self.device_combo.pack(fill=X, pady=5)
            self.device_combo.set("Scanning...")
            self.device_combo.bind("<<ComboboxSelected>>", self._update_ui_state)

            self.btn_scan = ttk.Button(dev_frame, text="🔍 SCAN PORTS", command=self.start_async_scan, bootstyle="info-outline")
            self.btn_scan.pack(fill=X, pady=5)

            # 2. Capture Section
            cap_frame = ttk.Labelframe(sidebar, text=" 📸 ACTION ", padding=10, style='Dark.TLabelframe')
            cap_frame.pack(fill=X, pady=10)

            self.btn_snap = ttk.Button(cap_frame, text="CAPTURE SCREEN (Space)", command=self.take_screenshot, bootstyle="success", state="disabled")
            self.btn_snap.pack(fill=X, pady=5, ipady=5)

            zoom_row = ttk.Frame(cap_frame)
            zoom_row.pack(fill=X, pady=5)
            ttk.Button(zoom_row, text="-", command=lambda: self.zoom(0.8), bootstyle="secondary", width=3).pack(side=LEFT, padx=2)
            ttk.Button(zoom_row, text="100%", command=self.reset_view, bootstyle="secondary-outline").pack(side=LEFT, fill=X, expand=True, padx=2)
            ttk.Button(zoom_row, text="+", command=lambda: self.zoom(1.2), bootstyle="secondary", width=3).pack(side=LEFT, padx=2)

            # 3. Edit Section
            edit_frame = ttk.Labelframe(sidebar, text=" ✂️ EDITING ", padding=10, style='Dark.TLabelframe')
            edit_frame.pack(fill=X, pady=10)

            self.btn_undo = ttk.Button(edit_frame, text="↩ Undo (Ctrl+Z)", command=self.undo_crop, bootstyle="warning-outline", state="disabled")
            self.btn_undo.pack(fill=X, pady=2)

            self.btn_clear = ttk.Button(edit_frame, text="❌ Clear All (Esc)", command=self.clear_all, bootstyle="danger-outline", state="disabled")
            self.btn_clear.pack(fill=X, pady=2)

            ttk.Separator(edit_frame, orient=HORIZONTAL).pack(fill=X, pady=10)

            self.btn_save = ttk.Button(edit_frame, text="💾 SAVE CROPS (Ctrl+S)", command=self.save_crops, bootstyle="primary", state="disabled")
            self.btn_save.pack(fill=X, pady=2, ipady=3)

            # Footer
            ttk.Frame(sidebar).pack(fill=Y, expand=True)
            theme_lbl = ttk.Label(sidebar, text="Theme:", bootstyle="inverse-secondary")
            theme_lbl.pack(anchor="w")
            self.theme_combo = ttk.Combobox(sidebar, values=self.root.style.theme_names(), state="readonly")
            self.theme_combo.set("darkly")
            self.theme_combo.pack(fill=X, pady=5)
            self.theme_combo.bind("<<ComboboxSelected>>", self.change_theme)

            # --- RIGHT MAIN AREA ---
            main_area = ttk.Frame(self.root, padding=0)
            main_area.grid(row=0, column=1, sticky="nsew")

            self.canvas = Canvas(main_area, bg="#181818", highlightthickness=0, cursor="cross")
            self.canvas.pack(fill=BOTH, expand=True)

            self.placeholder = self.canvas.create_text(
                600, 400, text="WAITING FOR CONNECTION...",
                fill="#444444", font=("Segoe UI Black", 24)
            )

            self.status_var = ttk.StringVar(value="Ready")
            self.status = ttk.Label(self.root, textvariable=self.status_var, bootstyle="dark-inverse", font=("Consolas", 10), padding=5)
            self.status.grid(row=1, column=0, columnspan=2, sticky="ew")

        # ================= LOGIC =================

        def start_async_scan(self):
            self.btn_scan.config(state="disabled", text="Scanning...")
            self.status_var.set("Scanning MuMu Ports (Deep Scan)...")
            threading.Thread(target=self._scan_process, daemon=True).start()

        def _scan_process(self):
            devices = self.adb_manager.connect_all()
            self.root.after(0, lambda: self._scan_finished(devices))

        def _scan_finished(self, devices):
            self.btn_scan.config(state="normal", text="🔍 SCAN PORTS")
            if devices:
                self.device_combo['values'] = devices
                self.device_combo.current(0)
                self.status_var.set(f"Connected: {len(devices)} devices found.")
            else:
                self.device_combo['values'] = ["No Devices Found"]
                self.device_combo.current(0)
                self.status_var.set("No devices found. Ensure emulator is running.")
            self._update_ui_state()

        def take_screenshot(self):
            device = self.device_combo.get()
            if not device or device == "No Devices Found": return

            self.status_var.set("Capturing...")
            self.root.update()

            img = self.adb_manager.capture_screen(device)
            if img is not None:
                self.original_image = img
                self.img_h, self.img_w = img.shape[:2]
                self.reset_view()
                self.clear_all()
                self.status_var.set(f"Captured {self.img_w}x{self.img_h} px")
            else:
                messagebox.showerror("Error", "Capture Failed")
                self.status_var.set("Capture Failed")
            self._update_ui_state()

        def _update_ui_state(self, event=None):
            has_device = self.device_combo.get() not in ["", "No Devices Found", "Scanning..."]
            has_image = self.original_image is not None
            has_crops = len(self.crops) > 0

            self.btn_snap.config(state="normal" if has_device else "disabled")
            self.btn_undo.config(state="normal" if has_crops else "disabled")
            self.btn_clear.config(state="normal" if has_crops else "disabled")
            self.btn_save.config(state="normal" if has_crops else "disabled")

            if has_image:
                self.canvas.delete(self.placeholder)

        # --- Canvas Drawing & Interactions ---
        def draw_image(self):
            if self.original_image is None: return
            self.canvas.delete("all")

            c_w, c_h = self.canvas.winfo_width(), self.canvas.winfo_height()
            scale = min(c_w/self.img_w, c_h/self.img_h) * self.zoom_level

            new_w, new_h = int(self.img_w * scale), int(self.img_h * scale)
            if new_w <= 0 or new_h <= 0: return

            pil_img = Image.fromarray(self.original_image)
            self.tk_image = ImageTk.PhotoImage(pil_img.resize((new_w, new_h), Image.LANCZOS))

            center_x = max(0, (c_w - new_w)//2) + self.pan_x
            center_y = max(0, (c_h - new_h)//2) + self.pan_y

            self.canvas.create_image(center_x, center_y, image=self.tk_image, anchor="nw")

            for (x1, y1, x2, y2) in self.crops:
                cx1 = x1 * scale + center_x
                cy1 = y1 * scale + center_y
                cx2 = x2 * scale + center_x
                cy2 = y2 * scale + center_y
                self.canvas.create_rectangle(cx1, cy1, cx2, cy2, outline="#00ff00", width=2)

        def zoom(self, factor):
            self.zoom_level = max(0.1, min(10.0, self.zoom_level * factor))
            self.draw_image()

        def on_mouse_wheel(self, event):
            if self.original_image is None: return
            if event.delta:
                if event.delta > 0:
                    self.zoom(1.1)
                else:
                    self.zoom(0.9)
            elif event.num == 4:
                self.zoom(1.1)
            elif event.num == 5:
                self.zoom(0.9)

        def reset_view(self):
            self.zoom_level, self.pan_x, self.pan_y = 1.0, 0, 0
            self.draw_image()

        # --- Mouse Events ---
        def _bind_events(self):
            self.canvas.bind("<Configure>", lambda e: self.draw_image())
            self.canvas.bind("<ButtonPress-1>", self.on_click)
            self.canvas.bind("<B1-Motion>", self.on_drag)
            self.canvas.bind("<ButtonRelease-1>", self.on_release)
            self.canvas.bind("<ButtonPress-3>", self.on_right_click)
            self.canvas.bind("<B3-Motion>", self.do_pan)

            self.canvas.bind("<MouseWheel>", self.on_mouse_wheel)
            self.canvas.bind("<Button-4>", self.on_mouse_wheel)
            self.canvas.bind("<Button-5>", self.on_mouse_wheel)

            self.root.bind("<space>", lambda e: self.take_screenshot())
            self.root.bind("<Control-s>", lambda e: self.save_crops())
            self.root.bind("<Control-z>", lambda e: self.undo_crop())
            self.root.bind("<Escape>", lambda e: self.clear_all())

        # --- Crop Logic ---
        def to_img_coords(self, cx, cy):
            if self.original_image is None: return 0, 0
            c_w, c_h = self.canvas.winfo_width(), self.canvas.winfo_height()
            scale = min(c_w/self.img_w, c_h/self.img_h) * self.zoom_level
            new_w, new_h = int(self.img_w * scale), int(self.img_h * scale)
            center_x = max(0, (c_w - new_w)//2) + self.pan_x
            center_y = max(0, (c_h - new_h)//2) + self.pan_y

            img_x = int((cx - center_x)/scale)
            img_y = int((cy - center_y)/scale)

            img_x = max(0, min(self.img_w, img_x))
            img_y = max(0, min(self.img_h, img_y))

            return img_x, img_y

        def on_click(self, event):
            if self.original_image is None: return
            self.start_x, self.start_y = self.to_img_coords(event.x, event.y)
            self.curr_rect_id = self.canvas.create_rectangle(event.x, event.y, event.x, event.y, outline="yellow", dash=(2,2))

        def on_drag(self, event):
            if self.original_image is None or not hasattr(self, 'curr_rect_id'): return
            x0, y0 = self.canvas.coords(self.curr_rect_id)[:2]
            self.canvas.coords(self.curr_rect_id, x0, y0, event.x, event.y)

        def on_release(self, event):
            if self.original_image is None or not hasattr(self, 'curr_rect_id'): return
            self.canvas.delete(self.curr_rect_id)
            del self.curr_rect_id
            end_x, end_y = self.to_img_coords(event.x, event.y)
            x1, x2 = sorted([self.start_x, end_x])
            y1, y2 = sorted([self.start_y, end_y])
            x1, y1 = max(0, x1), max(0, y1)
            x2, y2 = min(self.img_w, x2), min(self.img_h, y2)
            if x2 - x1 > 5 and y2 - y1 > 5:
                self.crops.append((x1, y1, x2, y2))
                self.draw_image()
                self._update_ui_state()

        # --- Pan/Coords Logic ---
        def start_pan(self, event):
            self._pan_start = (event.x, event.y)
            self.canvas.config(cursor="fleur")

        def on_right_click(self, event):
            if self.original_image is None:
                self.start_pan(event)
                return

            img_x, img_y = self.to_img_coords(event.x, event.y)
            self.current_img_coords = (img_x, img_y)

            status_text = f"Mouse Coords: ({img_x}, {img_y}) | Image Size: {self.img_w}x{self.img_h} | Zoom: {self.zoom_level:.2f}x"
            self.status_var.set(status_text)

            self._pan_start = (event.x, event.y)
            self.canvas.config(cursor="fleur")

        def do_pan(self, event):
            if self.original_image is None: return

            dx = event.x - self._pan_start[0]
            dy = event.y - self._pan_start[1]
            self.pan_x += dx
            self.pan_y += dy
            self._pan_start = (event.x, event.y)
            self.draw_image()

            img_x, img_y = self.to_img_coords(event.x, event.y)
            status_text = f"Mouse Coords: ({img_x}, {img_y}) | Image Size: {self.img_w}x{self.img_h} | Zoom: {self.zoom_level:.2f}x"
            self.status_var.set(status_text)

            self.canvas.config(cursor="fleur")

        # --- Actions ---
        def undo_crop(self):
            if self.crops: self.crops.pop(); self.draw_image(); self._update_ui_state()

        def clear_all(self):
            self.crops.clear(); self.draw_image(); self._update_ui_state()

        def save_crops(self):
            if not self.crops: return
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            path = filedialog.asksaveasfilename(initialfile=f"crop_{ts}.png", defaultextension=".png")
            if not path: return
            pil = Image.fromarray(self.original_image)
            folder, name = os.path.split(path)
            base, ext = os.path.splitext(name)
            for i, (x1, y1, x2, y2) in enumerate(self.crops):
                fname = f"{base}_{i+1}{ext}" if len(self.crops) > 1 else f"{base}{ext}"
                try: pil.crop((x1, y1, x2, y2)).save(os.path.join(folder, fname))
                except Exception as e: print(e)
            messagebox.showinfo("Saved", f"Saved {len(self.crops)} images.")

        def change_theme(self, event):
            t = self.theme_combo.get()
            self.root.style.theme_use(t)

    root = ttk.Window(themename="darkly")
    _CaptureToolApp(root)
    root.mainloop()
