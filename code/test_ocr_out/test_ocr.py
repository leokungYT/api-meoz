"""
test_ocr.py — ทดสอบ OCR ruby/tricket ผ่าน MuMu IPC (multi-thread voting)
รัน: python test_ocr.py [vm_index]   (ไม่ใส่ = scan หาเอง)
"""
import ctypes, configparser, os, sys
import cv2
import numpy as np
from PIL import Image as PILImage
import tesserocr
from concurrent.futures import ThreadPoolExecutor, as_completed
from collections import Counter

BASE_DIR      = os.path.dirname(os.path.abspath(__file__))
BIN_DIR       = os.path.join(BASE_DIR, 'bin')
LINKURL_PATH  = os.path.join(BIN_DIR, 'LinkURL.ini')
TESSDATA_PATH = os.path.join(BIN_DIR, 'tessdata')

CROP_RUBY    = (15, 41, 423, 479)   # y1,y2,x1,x2
CROP_TRICKET = (16, 41, 558, 616)

THRESH_COMBOS = [
    ("otsu",    lambda g: cv2.threshold(g, 0,   255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[1]),
    ("otsu_inv",lambda g: cv2.bitwise_not(cv2.threshold(g, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[1])),
    ("t80",     lambda g: cv2.threshold(g, 80,  255, cv2.THRESH_BINARY)[1]),
    ("t80_inv", lambda g: cv2.bitwise_not(cv2.threshold(g, 80,  255, cv2.THRESH_BINARY)[1])),
    ("t100",    lambda g: cv2.threshold(g, 100, 255, cv2.THRESH_BINARY)[1]),
    ("t100_inv",lambda g: cv2.bitwise_not(cv2.threshold(g, 100, 255, cv2.THRESH_BINARY)[1])),
    ("t127",    lambda g: cv2.threshold(g, 127, 255, cv2.THRESH_BINARY)[1]),
    ("t127_inv",lambda g: cv2.bitwise_not(cv2.threshold(g, 127, 255, cv2.THRESH_BINARY)[1])),
    ("t150",    lambda g: cv2.threshold(g, 150, 255, cv2.THRESH_BINARY)[1]),
    ("t150_inv",lambda g: cv2.bitwise_not(cv2.threshold(g, 150, 255, cv2.THRESH_BINARY)[1])),
    ("t180",    lambda g: cv2.threshold(g, 180, 255, cv2.THRESH_BINARY)[1]),
    ("t180_inv",lambda g: cv2.bitwise_not(cv2.threshold(g, 180, 255, cv2.THRESH_BINARY)[1])),
]

# ── MuMu IPC ──────────────────────────────────────────────
def get_nemu_paths():
    cfg = configparser.ConfigParser()
    cfg.read(LINKURL_PATH, encoding='utf-8')
    nx_main = cfg.get('link', 'PathMumu', fallback='0').strip()
    if not nx_main or nx_main in ('0', 'NOT_FOUND', ''):
        return None, None
    ipc_dll = os.path.join(nx_main, 'sdk', 'external_renderer_ipc.dll')
    return (os.path.dirname(nx_main), ipc_dll) if os.path.exists(ipc_dll) else (None, None)

def snap_mumu(vm_index: int):
    mumu_folder, ipc_dll = get_nemu_paths()
    if not mumu_folder:
        return None
    dll = ctypes.CDLL(ipc_dll)
    handle = dll.nemu_connect(ctypes.c_wchar_p(mumu_folder), ctypes.c_int(vm_index))
    if not handle:
        return None
    try:
        w, h = ctypes.c_int(0), ctypes.c_int(0)
        dll.nemu_capture_display(handle, ctypes.c_uint(0), ctypes.c_int(0),
                                 ctypes.byref(w), ctypes.byref(h), None)
        if w.value == 0 or h.value == 0:
            return None
        buf_size = w.value * h.value * 4
        buf = (ctypes.c_ubyte * buf_size)()
        ret = dll.nemu_capture_display(handle, ctypes.c_uint(0), ctypes.c_int(buf_size),
                                       ctypes.byref(w), ctypes.byref(h), buf)
        if ret != 0:
            return None
        img = np.frombuffer(buf, dtype=np.uint8).reshape((h.value, w.value, 4))
        return cv2.flip(cv2.cvtColor(img, cv2.COLOR_RGBA2BGR), 0)
    finally:
        try: dll.nemu_disconnect(handle)
        except: pass

# ── Single OCR worker (1 thread = 1 combo) ────────────────
def _ocr_worker(gray_img, name, fn):
    try:
        thresh  = fn(gray_img)
        pil_img = PILImage.fromarray(cv2.cvtColor(thresh, cv2.COLOR_GRAY2RGB))
        with tesserocr.PyTessBaseAPI(path=TESSDATA_PATH, lang='eng') as api:
            api.SetImage(pil_img)
            api.SetVariable("tessedit_char_whitelist", "0123456789")
            try: api.SetPageSegMode(tesserocr.PSM.SINGLE_LINE)
            except: pass
            raw = api.GetUTF8Text().strip().replace(",","").replace(" ","").replace("\n","")
        pil_img.close()
        return (name, int(raw)) if raw.isdigit() else (name, None)
    except:
        return (name, None)

# ── Multi-thread voting OCR ────────────────────────────────
def ocr_vote(gray_img) -> tuple[int, int, list]:
    """คืน (best_value, vote_count, raw_results)"""
    results = []
    with ThreadPoolExecutor(max_workers=len(THRESH_COMBOS)) as pool:
        futures = {pool.submit(_ocr_worker, gray_img, name, fn): name
                   for name, fn in THRESH_COMBOS}
        for f in as_completed(futures):
            name, val = f.result()
            results.append((name, val))

    votes = Counter(v for _, v in results if v is not None)
    if not votes:
        return -1, 0, results
    best_val, best_count = votes.most_common(1)[0]
    return best_val, best_count, results

# ── Main ──────────────────────────────────────────────────
def main():
    if len(sys.argv) > 1:
        vm_index = int(sys.argv[1])
        img = snap_mumu(vm_index)
        if img is None:
            print(f"[ERROR] vm_index={vm_index} ใช้งานไม่ได้")
            sys.exit(1)
        print(f"[MuMu] vm_index={vm_index}  ขนาด {img.shape[1]}x{img.shape[0]}")
    else:
        print("scan หา vm_index ที่รันอยู่ (0-15) ...")
        img, vm_index = None, -1
        for i in range(16):
            candidate = snap_mumu(i)
            if candidate is not None:
                print(f"  ✅ vm_index={i}  {candidate.shape[1]}x{candidate.shape[0]}")
                if img is None:
                    img, vm_index = candidate, i
            else:
                print(f"  ✗  vm_index={i}")
        if img is None:
            print("ไม่พบ emulator")
            sys.exit(1)
        print(f"ใช้ vm_index={vm_index}\n")

    os.makedirs("test_ocr_out", exist_ok=True)
    cv2.imwrite("test_ocr_out/full.png", img)

    for label, (y1, y2, x1, x2) in [("RUBY", CROP_RUBY), ("TRICKET", CROP_TRICKET)]:
        crop = img[y1:y2, x1:x2]
        big  = cv2.resize(crop, None, fx=3, fy=3, interpolation=cv2.INTER_LANCZOS4)
        cv2.imwrite(f"test_ocr_out/crop_{label.lower()}.png", big)
        gray = cv2.cvtColor(big, cv2.COLOR_BGR2GRAY)

        best_val, vote_count, raw = ocr_vote(gray)

        total  = len(THRESH_COMBOS)
        detail = ", ".join(f"{n}={v}" for n, v in sorted(raw, key=lambda x: x[0]))
        print(f"[{label}]  ผล = {best_val}  ({vote_count}/{total} votes)")
        print(f"         detail: {detail}\n")

if __name__ == "__main__":
    main()
