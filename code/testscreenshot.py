# -*- coding: utf-8 -*-
"""
nemu_screenshot.py
ใช้แทน get_screenshot(dv) + ADB screencap
เร็วกว่าประมาณ 10-20x

วิธีใช้:
    from nemu_screenshot import NemuCapture
    cam = NemuCapture(vm_index=2)   # vm_index ที่ใช้งาน
    img = cam.snap()                # คืน numpy BGR เหมือน get_screenshot()
    cam.close()
"""

import ctypes
import numpy as np
import cv2
import os

# ════════════════════════════════════════════════════════════
#  CONFIG — แก้ตรงนี้อย่างเดียว
# ════════════════════════════════════════════════════════════
MUMU_FOLDER = r"C:\Program Files\Netease\MuMuPlayer"
IPC_DLL     = r"C:\Program Files\Netease\MuMuPlayer\nx_main\sdk\external_renderer_ipc.dll"

# vm_index ↔ MuMuPlayerGlobal-12.0-X
# ดูจาก vms folder ในเครื่อง:
#   MuMuPlayerGlobal-12.0-0 → vm_index = 0
#   MuMuPlayerGlobal-12.0-2 → vm_index = 2
#   MuMuPlayerGlobal-12.0-3 → vm_index = 3
# ════════════════════════════════════════════════════════════


class NemuCapture:
    """
    Screenshot จาก MuMu 12 ผ่าน IPC โดยตรง (ไม่ผ่าน ADB)

    ตัวอย่าง:
        cam = NemuCapture(vm_index=2)
        img = cam.snap()          # numpy BGR (H, W, 3)
        cv2.imwrite("out.png", img)
        cam.close()

    ใช้เป็น context manager ได้:
        with NemuCapture(vm_index=2) as cam:
            img = cam.snap()
    """

    def __init__(self, vm_index: int = 0):
        self.vm_index = vm_index
        self._handle  = 0
        self._dll     = None
        self._connect()

    # ── private ────────────────────────────────────────────
    def _connect(self):
        if not os.path.exists(IPC_DLL):
            raise FileNotFoundError(f"[NEMU] ไม่พบ DLL: {IPC_DLL}")

        self._dll = ctypes.CDLL(IPC_DLL)

        self._handle = self._dll.nemu_connect(
            ctypes.c_wchar_p(MUMU_FOLDER),
            ctypes.c_int(self.vm_index)
        )

        if self._handle == 0:
            raise RuntimeError(
                f"[NEMU] connect ล้มเหลว vm_index={self.vm_index}\n"
                f"  ตรวจสอบ: MuMu เปิดอยู่? vm_index ถูกต้อง?"
            )

        print(f"[NEMU] ✅ vm_index={self.vm_index} handle={self._handle}")

    # ── public ─────────────────────────────────────────────
    def snap(self) -> np.ndarray | None:
        """
        ถ่ายภาพหน้าจอ คืน numpy array BGR (H, W, 3)
        คืน None ถ้า capture ล้มเหลว
        """
        if not self._handle:
            return None

        w = ctypes.c_int(0)
        h = ctypes.c_int(0)

        # รอบ 1: ดึง size
        self._dll.nemu_capture_display(
            self._handle,
            ctypes.c_uint(0),   # display_id
            ctypes.c_int(0),    # buf_size=0 → แค่ดึง w,h
            ctypes.byref(w),
            ctypes.byref(h),
            None
        )

        if w.value == 0 or h.value == 0:
            return None

        # รอบ 2: ดึงภาพ BGRA
        buf_size = w.value * h.value * 4
        buf = (ctypes.c_ubyte * buf_size)()

        ret = self._dll.nemu_capture_display(
            self._handle,
            ctypes.c_uint(0),
            ctypes.c_int(buf_size),
            ctypes.byref(w),
            ctypes.byref(h),
            buf
        )

        if ret != 0:
            return None

        # BGRA → BGR + flip (nemu ส่งภาพกลับหัว)
        img = np.frombuffer(buf, dtype=np.uint8).reshape((h.value, w.value, 4))
        img = cv2.cvtColor(img, cv2.COLOR_RGBA2BGR)
        img = cv2.flip(img, 0)
        return img

    def close(self):
        """ตัดการเชื่อมต่อ — เรียกตอนปิดโปรแกรม"""
        if self._dll and self._handle:
            self._dll.nemu_disconnect(self._handle)
            self._handle = 0
            print(f"[NEMU] vm_index={self.vm_index} disconnect แล้ว")

    # ── context manager ────────────────────────────────────
    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


# ════════════════════════════════════════════════════════════
#  สำหรับบอทหลายตัว — จัดการ instance รวมศูนย์
# ════════════════════════════════════════════════════════════

class NemuPool:
    """
    จัดการ NemuCapture หลายตัวพร้อมกัน (1 ตัวต่อ emulator)

    ตัวอย่าง:
        pool = NemuPool({1: 0, 2: 2, 3: 3})
        # bot1→vm0, bot2→vm2, bot3→vm3

        img = pool.snap(bot_num=2)   # ถ่ายภาพของ bot2
        pool.close_all()
    """

    def __init__(self, bot_vm_map: dict[int, int]):
        """
        bot_vm_map: {bot_num: vm_index}
        เช่น {1: 0, 2: 2, 3: 3}
        """
        self._cams: dict[int, NemuCapture] = {}
        for bot_num, vm_index in bot_vm_map.items():
            try:
                self._cams[bot_num] = NemuCapture(vm_index)
            except Exception as e:
                print(f"[NEMU] bot{bot_num} (vm{vm_index}) ❌ {e}")

    def snap(self, bot_num: int) -> np.ndarray | None:
        cam = self._cams.get(bot_num)
        if cam is None:
            return None
        return cam.snap()

    def close_all(self):
        for cam in self._cams.values():
            cam.close()
        self._cams.clear()


# ════════════════════════════════════════════════════════════
#  ทดสอบ — รันไฟล์นี้ตรงๆ
# ════════════════════════════════════════════════════════════

if __name__ == "__main__":
    import time

    VM_INDEX = 2   # ← แก้ตามที่ใช้งาน

    print(f"ทดสอบ NemuCapture vm_index={VM_INDEX}")
    print("-" * 40)

    try:
        # with NemuCapture(vm_index=VM_INDEX) as cam:

        #     # ทดสอบ 1: ถ่ายภาพครั้งเดียว
        #     img = cam.snap()
        #     if img is not None:
        #         cv2.imwrite("nemu_test.png", img)
        #         print(f"✅ ภาพขนาด {img.shape[1]}x{img.shape[0]} — บันทึก nemu_test.png แล้ว")
        #     else:
        #         print("❌ snap() คืน None")

        #     # ทดสอบ 2: วัดความเร็ว 30 รอบ
        #     print("\nวัดความเร็ว 30 รอบ...")
        #     times = []
        #     for _ in range(30):
        #         t = time.perf_counter()
        #         cam.snap()
        #         times.append(time.perf_counter() - t)

        #     avg = sum(times) / len(times)
        #     mn  = min(times)
        #     mx  = max(times)
        #     print(f"  avg : {avg*1000:.1f} ms")
        #     print(f"  min : {mn*1000:.1f} ms")
        #     print(f"  max : {mx*1000:.1f} ms")
        #     print(f"  fps : ~{1/avg:.0f} fps")
        with NemuCapture(vm_index=VM_INDEX) as cam:

            # ทดสอบ 1: ถ่ายภาพครั้งเดียว
            img = cam.snap()
            if img is not None:
                # 1. เซฟภาพสีปกติ (หน้าจอเกมปกติ)
                cv2.imwrite("nemu_test_color.png", img)
                
                # 2. แปลงเป็นขาว-ดำ (จำลองสิ่งที่บอทมองเห็นตอนหาปุ่ม)
                img_gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
                cv2.imwrite("nemu_test_gray.png", img_gray)

                print(f"✅ ภาพขนาด {img.shape[1]}x{img.shape[0]} — บันทึกสำเร็จ!")
                print(f"   -> ภาพสีปกติ: nemu_test_color.png")
                print(f"   -> ภาพขาวดำ: nemu_test_gray.png")
            else:
                print("❌ snap() คืน None")
    except Exception as e:
        print(f"❌ Error: {e}")