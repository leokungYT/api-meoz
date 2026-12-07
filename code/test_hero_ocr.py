"""
test_hero_ocr.py — ทดสอบความแม่นของ OCR หาชื่อฮีโร่ (ลอจิกเดียวกับ _check_hero_in_ocr ใน START.py)
อ่านเงื่อนไข herowant/name1..nameN จาก bin/config.ini ตัวจริงที่บอทใช้งานอยู่ (แค่ "อ่าน" ไม่แก้ไขไฟล์)

รัน:
    python test_hero_ocr.py [vm_index]                    # วน snap ทุก 10s จนกด Ctrl+C
    python test_hero_ocr.py [vm_index] --interval 5        # ปรับ delay เอง
    python test_hero_ocr.py [vm_index] --once              # snap ครั้งเดียวแล้วจบ
    python test_hero_ocr.py --img path\to\shot.png --once  # ใช้ภาพที่ capture ไว้แล้วแทนการ snap สด
    python test_hero_ocr.py --config path\to\other.ini     # ใช้ไฟล์เงื่อนไขอื่น

ทุกครั้งที่ OCR จะ save crop ที่ใช้ไปที่ code/test_ocr_out/hero_ocr/ ไว้ให้ดูย้อนหลังได้
"""
import argparse, configparser, ctypes, os, re, sys, time
from collections import Counter

try: sys.stdout.reconfigure(encoding='utf-8')
except: pass

import cv2
import numpy as np
from PIL import Image as PILImage
import tesserocr

BASE_DIR      = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT  = os.path.dirname(BASE_DIR)
BIN_DIR       = os.path.join(PROJECT_ROOT, 'bin')
LINKURL_PATH  = os.path.join(BIN_DIR, 'LinkURL.ini')
TESSDATA_PATH = os.path.join(BIN_DIR, 'tessdata')
DEFAULT_CONFIG = os.path.join(BIN_DIR, 'config.ini')
OUT_DIR       = os.path.join(BASE_DIR, 'test_ocr_out', 'hero_ocr')

# ตำแหน่ง crop ป้ายชื่อฮีโร่บนหน้าจอ "onemore" (เหมือนใน START.py บรรทัด scan hero)
CROP_X, CROP_Y, CROP_W, CROP_H = 420, 161, 345, 66

OCR_THRESHOLDS = list(range(150, 201, 5))


# ── MuMu IPC snap (เหมือน code/test_ocr_out/test_ocr.py) ──────────────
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
    dll.nemu_connect.restype  = ctypes.c_uint64
    dll.nemu_connect.argtypes = [ctypes.c_wchar_p, ctypes.c_int]
    handle = dll.nemu_connect(mumu_folder, vm_index)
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


def scan_vm_index():
    print("scan หา vm_index ที่รันอยู่ (0-15) ...")
    for i in range(16):
        img = snap_mumu(i)
        if img is not None:
            print(f"  ✅ vm_index={i}  {img.shape[1]}x{img.shape[0]}")
            return img, i
        print(f"  ✗  vm_index={i}")
    return None, -1


# ── OCR (ลอจิกเดียวกับ ocr_multiple_versions ใน START.py) ─────────────
_ocr_api = None
def get_ocr_api():
    global _ocr_api
    if _ocr_api is None:
        _ocr_api = tesserocr.PyTessBaseAPI(path=TESSDATA_PATH, lang='eng')
    return _ocr_api


def ocr_multiple_versions(cropped_bgr):
    api = get_ocr_api()
    texts_only = []
    img_resized = cv2.resize(cropped_bgr, None, fx=2.5, fy=2.5, interpolation=cv2.INTER_LANCZOS4)
    gray = cv2.cvtColor(img_resized, cv2.COLOR_BGR2GRAY)
    for th_val in OCR_THRESHOLDS:
        _, thresh = cv2.threshold(gray, th_val, 255, cv2.THRESH_BINARY)
        thresh_inv = cv2.bitwise_not(thresh)
        rgb_img = cv2.cvtColor(thresh_inv, cv2.COLOR_GRAY2RGB)
        pil_img = PILImage.fromarray(rgb_img)
        api.SetImage(pil_img)
        try:
            raw_text = api.GetUTF8Text().strip().replace("\n", " ").replace("\r", " ")
            if raw_text: texts_only.append(raw_text)
        except Exception:
            pass
        finally:
            api.Clear(); pil_img.close()
    return texts_only


# ── Matching (ก็อปมาจาก BotManager._check_hero_in_ocr แบบเหมือนเดิมทุกจุด) ─
def check_hero_in_ocr(config, herowant, joined_text, all_detected_text):
    all_tokens  = re.findall(r"[a-z0-9]+", all_detected_text.lower())
    token_count = Counter(all_tokens)

    for i in range(1, herowant + 1):
        hero_entry = config.get('SETTINGS', f'name{i}', fallback='').strip()
        if not hero_entry:
            continue

        if '=' in hero_entry:
            conditions_part, result_name = hero_entry.split('=', 1)
            conditions_part = conditions_part.strip()
            result_name     = result_name.strip()

            if '+' in conditions_part:
                raw_conditions = [c.strip() for c in re.split(r'\+', conditions_part) if c.strip()]
                all_ok  = True
                details = []
                for cond in raw_conditions:
                    neg    = cond.startswith('-')
                    kw     = cond[1:].lower() if neg else cond.lower()
                    fnd    = kw in joined_text
                    passed = (not fnd) if neg else fnd
                    details.append({'condition': cond, 'found': fnd, 'passed': passed,
                                     'type': 'NEG' if neg else 'POS'})
                    if not passed:
                        all_ok = False

                if any(d['passed'] for d in details):
                    print(f"  -- '{result_name}' --")
                    for d in sorted(details, key=lambda x: (not x['passed'], x['condition'])):
                        mark = "PASS" if d['passed'] else "FAIL"
                        print(f"     {d['condition'].lstrip('-')}: "
                              f"{'FOUND' if d['found'] else 'NOT FOUND'} ({mark})")

                if all_ok:
                    return result_name
            else:
                check_tokens = re.findall(r"[a-z0-9]+", result_name.strip().lower())
                if all(token_count.get(tok, 0) >= 3 for tok in check_tokens if tok):
                    return result_name
        else:
            check_tokens = re.findall(r"[a-z0-9]+", hero_entry.strip().lower())
            if all(token_count.get(tok, 0) >= 3 for tok in check_tokens if tok):
                return hero_entry

    return None


def run_once(img, config, herowant, save_prefix):
    h_img, w_img = img.shape[:2]
    x, y, w, h = CROP_X, CROP_Y, CROP_W, CROP_H
    if y + h > h_img or x + w > w_img:
        print(f"[WARN] ภาพขนาด {w_img}x{h_img} เล็กกว่ากรอบ crop ที่ตั้งไว้ ({x},{y},{w},{h}) — ผลอาจผิดเพี้ยน")
    cropped = img[y:y + h, x:x + w]

    os.makedirs(OUT_DIR, exist_ok=True)
    cv2.imwrite(os.path.join(OUT_DIR, f"{save_prefix}_crop.png"), cropped)

    filtered_names = ocr_multiple_versions(cropped)
    if not filtered_names:
        print("[OCR] ไม่เจอข้อความเลย (ทุก threshold ว่างหมด)")
        return None

    all_detected_text = " | ".join(filtered_names)
    joined_text        = " ".join(filtered_names).lower()
    stable = Counter(filtered_names).most_common(1)[0]

    print(f"[OCR] เจอ {len(filtered_names)}/{len(OCR_THRESHOLDS)} threshold, ข้อความที่ซ้ำบ่อยสุด: '{stable[0]}' (x{stable[1]})")
    print(f"[OCR] all text: {all_detected_text}")

    result = check_hero_in_ocr(config, herowant, joined_text, all_detected_text)
    if result:
        print(f"\033[92m★ FOUND HERO: {result}\033[0m")
    else:
        print("\033[93m✗ ไม่พบฮีโร่ที่ตรงเงื่อนไขไหนเลย\033[0m")
    return result


def load_config(path):
    if not os.path.exists(path):
        print(f"[ERROR] ไม่พบไฟล์เงื่อนไข: {path}")
        sys.exit(1)
    cfg = configparser.ConfigParser()
    cfg.read(path, encoding='utf-8')
    herowant = cfg.getint('SETTINGS', 'herowant', fallback=0)
    print(f"[CONFIG] ใช้ไฟล์: {path}  (herowant={herowant})")
    return cfg, herowant


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('vm_index', nargs='?', type=int, default=None, help='vm_index ของ MuMu (ไม่ใส่ = สแกนหาเอง)')
    ap.add_argument('--img', help='ใช้ไฟล์ภาพที่มีอยู่แล้วแทนการ snap สด')
    ap.add_argument('--config', default=DEFAULT_CONFIG, help='ไฟล์เงื่อนไข herowant/nameN (ค่าเริ่มต้น bin/config.ini)')
    ap.add_argument('--once', action='store_true', help='snap ครั้งเดียวแล้วจบ (ค่าเริ่มต้น = วนไปเรื่อยๆ)')
    ap.add_argument('--interval', type=float, default=10.0, help='delay ระหว่างรอบตอนวนลูป (วินาที, ค่าเริ่มต้น 10)')
    args = ap.parse_args()

    found_count = 0
    attempt = 0

    def get_frame():
        if args.img:
            img = cv2.imread(args.img)
            if img is None:
                print(f"[ERROR] เปิดไฟล์ภาพไม่ได้: {args.img}")
                sys.exit(1)
            return img
        if args.vm_index is not None:
            img = snap_mumu(args.vm_index)
            if img is None:
                print(f"[ERROR] vm_index={args.vm_index} ใช้งานไม่ได้")
                sys.exit(1)
            return img
        img, _ = scan_vm_index()
        if img is None:
            print("[ERROR] ไม่พบ MuMu instance ที่รันอยู่เลย")
            sys.exit(1)
        return img

    try:
        while True:
            attempt += 1
            print(f"\n=== รอบที่ {attempt} ===")
            config, herowant = load_config(args.config)   # อ่านใหม่ทุกรอบ เผื่อแก้ config.ini ระหว่างวนลูป
            if herowant <= 0:
                print("[ERROR] herowant ในไฟล์ config ต้อง > 0")
                sys.exit(1)
            img = get_frame()
            result = run_once(img, config, herowant, save_prefix=f"attempt{attempt:03d}")
            if result:
                found_count += 1
            if args.once:
                break
            time.sleep(args.interval)
    except KeyboardInterrupt:
        pass
    finally:
        if attempt:
            print(f"\n=== สรุป: เจอ {found_count}/{attempt} รอบ ({found_count / attempt * 100:.1f}%) ===")
            print(f"crop ที่ใช้ทดสอบถูกเก็บไว้ที่: {OUT_DIR}")


if __name__ == "__main__":
    main()
