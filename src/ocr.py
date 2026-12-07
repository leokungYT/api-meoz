# -*- coding: utf-8 -*-
import re
import threading
from collections import Counter

import cv2
from src.runtime_status import tracked_step

from src.config import TESSDATA_PATH
try:
    from src.config import tesserocr
except ImportError:
    tesserocr = None

_ocr_local = threading.local()

def get_ocr_api():
    api = getattr(_ocr_local, 'api', None)
    if api is None:
        try:
            api = tesserocr.PyTessBaseAPI(path=TESSDATA_PATH, lang='eng')
            _ocr_local.api = api
        except Exception as e:
            print(f"โหลด OCR API ไม่สำเร็จ: {e}")
            print(f"โปรดตรวจสอบให้แน่ใจว่ามีไฟล์ eng.traineddata อยู่ใน: {TESSDATA_PATH}")
            return None
    # UID and numeric scans change these settings; Clear() does not reset them.
    api.SetVariable('tessedit_char_whitelist', '')
    api.SetPageSegMode(tesserocr.PSM.AUTO)
    return api

def normalize_ocr_name(s: str) -> str:
    if not s: return ""
    s = s.lower().replace("\n", " ").replace("\r", " ")
    s = re.sub(r"[^a-z\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()

def looks_like_name(s: str) -> bool:
    s = normalize_ocr_name(s)
    if not s: return False
    words = s.split()
    if len(words) < 2: return False
    if any(len(w) <= 2 for w in words): return False
    return all(len(w) < 14 for w in words)

def pick_best_name(ocr_texts):
    clean = [normalize_ocr_name(t) for t in ocr_texts if looks_like_name(normalize_ocr_name(t))]
    if not clean: return "", []
    best, _ = Counter(clean).most_common(1)[0]
    return best, clean

def normalize_ocr_namegear(s: str) -> str:
    if not s: return ""
    s = s.lower().replace("\n", " ").replace("\r", " ")
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()

def looks_like_namegear(s: str) -> bool:
    s = normalize_ocr_namegear(s)
    if not s: return False
    return len("".join(s.split())) >= 4

def pick_best_namegear(ocr_texts):
    clean = [normalize_ocr_namegear(t) for t in ocr_texts if looks_like_namegear(normalize_ocr_namegear(t))]
    if not clean: return "", []
    most_common = Counter(clean).most_common()
    sorted_names = sorted(most_common, key=lambda x: (x[1], len(x[0])), reverse=True)
    return sorted_names[0][0], clean

PSM_NAMES = {}
try: PSM_NAMES = {tesserocr.PSM.AUTO: "3 (Auto)"}
except: pass

@tracked_step('OCR: อ่านชื่อตัวละคร')
def ocr_multiple_versions(cropped_bgr):
    try:
        from PIL import Image as PILImage
        api = get_ocr_api()
        if not api: return [], cropped_bgr, "", []
        detailed_results = []; texts_only = []
        img_resized = cv2.resize(cropped_bgr, None, fx=2.5, fy=2.5, interpolation=cv2.INTER_LANCZOS4)
        gray = cv2.cvtColor(img_resized, cv2.COLOR_BGR2GRAY); del img_resized
        thresholds = list(range(150, 201, 5))
        best_img_to_show = None; mid_th = thresholds[len(thresholds) // 2]
        for th_val in thresholds:
            _, thresh = cv2.threshold(gray, th_val, 255, cv2.THRESH_BINARY)
            thresh_inv = cv2.bitwise_not(thresh); del thresh
            if th_val == mid_th: best_img_to_show = thresh_inv.copy()
            rgb_img = cv2.cvtColor(thresh_inv, cv2.COLOR_GRAY2RGB); del thresh_inv
            pil_img = PILImage.fromarray(rgb_img); del rgb_img
            api.SetImage(pil_img)
            try:
                raw_text = api.GetUTF8Text().strip().replace("\n", " ").replace("\r", " ")
                detailed_results.append({'thresh': th_val, 'text': raw_text or None})
                if raw_text: texts_only.append(raw_text)
            except: pass
            finally: api.Clear(); pil_img.close(); del pil_img
        del gray
        best_name, _ = pick_best_name(texts_only)
        if not best_name and texts_only: best_name = normalize_ocr_name(texts_only[0])
        return detailed_results, best_img_to_show, best_name, texts_only
    except: return [], cropped_bgr, "", []

@tracked_step('OCR: อ่านชื่อเกียร์')
def ocr_multiple_versions_gear(cropped_bgr, psm_list=None, th_range=(162, 201, 3)):
    try:
        from PIL import Image as PILImage
        if psm_list is None:
            try: psm_list = [tesserocr.PSM.AUTO]
            except: psm_list = []
        api = get_ocr_api()
        if not api: return [], cropped_bgr, "", []
        detailed_results = []; texts_only = []
        img_resized = cv2.resize(cropped_bgr, None, fx=2.5, fy=2.5, interpolation=cv2.INTER_LANCZOS4)
        gray = cv2.cvtColor(img_resized, cv2.COLOR_BGR2GRAY); del img_resized
        start_th, end_th, step = th_range
        thresholds = list(range(start_th, end_th + 1, step))
        best_img_to_show = None; mid_th = thresholds[len(thresholds) // 2]
        for th_val in thresholds:
            _, thresh = cv2.threshold(gray, th_val, 255, cv2.THRESH_BINARY)
            thresh_inv = cv2.bitwise_not(thresh); del thresh
            if th_val == mid_th: best_img_to_show = thresh_inv.copy()
            rgb_img = cv2.cvtColor(thresh_inv, cv2.COLOR_GRAY2RGB); del thresh_inv
            pil_img = PILImage.fromarray(rgb_img); del rgb_img
            api.SetImage(pil_img)
            for psm in psm_list:
                try:
                    api.SetPageSegMode(psm)
                    raw_text = api.GetUTF8Text().strip().replace("\n", " ")
                    detailed_results.append({'thresh': th_val, 'text': raw_text or None})
                    if raw_text: texts_only.append(raw_text)
                except: pass
            api.Clear(); pil_img.close(); del pil_img
        del gray
        best_name, _ = pick_best_namegear(texts_only)
        if not best_name and texts_only: best_name = normalize_ocr_namegear(texts_only[0])
        return detailed_results, best_img_to_show, best_name, texts_only
    except: return [], cropped_bgr, "", []

_OCR_NUM_COMBOS = [
    ("otsu",     lambda g: cv2.threshold(g, 0,   255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[1]),
    ("otsu_inv", lambda g: cv2.bitwise_not(cv2.threshold(g, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[1])),
    ("t80",      lambda g: cv2.threshold(g, 80,  255, cv2.THRESH_BINARY)[1]),
    ("t80_inv",  lambda g: cv2.bitwise_not(cv2.threshold(g, 80,  255, cv2.THRESH_BINARY)[1])),
    ("t100",     lambda g: cv2.threshold(g, 100, 255, cv2.THRESH_BINARY)[1]),
    ("t100_inv", lambda g: cv2.bitwise_not(cv2.threshold(g, 100, 255, cv2.THRESH_BINARY)[1])),
    ("t127",     lambda g: cv2.threshold(g, 127, 255, cv2.THRESH_BINARY)[1]),
    ("t127_inv", lambda g: cv2.bitwise_not(cv2.threshold(g, 127, 255, cv2.THRESH_BINARY)[1])),
    ("t150",     lambda g: cv2.threshold(g, 150, 255, cv2.THRESH_BINARY)[1]),
    ("t150_inv", lambda g: cv2.bitwise_not(cv2.threshold(g, 150, 255, cv2.THRESH_BINARY)[1])),
    ("t180",     lambda g: cv2.threshold(g, 180, 255, cv2.THRESH_BINARY)[1]),
    ("t180_inv", lambda g: cv2.bitwise_not(cv2.threshold(g, 180, 255, cv2.THRESH_BINARY)[1])),
]

def _ocr_num_worker(gray, name, fn):
    api = None
    try:
        from PIL import Image as PILImage
        thresh  = fn(gray)
        api = get_ocr_api()
        if api is None:
            return name, None
        # Keep all twelve votes, but reuse one engine instead of loading twelve
        # traineddata copies and creating twelve threads for every crop.
        api.ClearAdaptiveClassifier()
        with PILImage.fromarray(thresh) as pil_img:
            api.SetImage(pil_img)
            api.SetVariable("tessedit_char_whitelist", "0123456789")
            try: api.SetPageSegMode(tesserocr.PSM.SINGLE_LINE)
            except: pass
            raw = api.GetUTF8Text().strip().replace(",","").replace(" ","").replace("\n","")
        return (name, int(raw)) if raw.isdigit() else (name, None)
    except Exception:
        return (name, None)
    finally:
        if api is not None:
            api.Clear()

@tracked_step('OCR: อ่านจำนวนบี้หรือตั๋ว')
def _ocr_number_from_crop(crop_bgr):
    """Read all threshold variants with one thread-local engine; return int or -1."""
    try:
        if crop_bgr is None or crop_bgr.size == 0:
            return -1
        big  = cv2.resize(crop_bgr, None, fx=3.0, fy=3.0, interpolation=cv2.INTER_LANCZOS4)
        gray = cv2.cvtColor(big, cv2.COLOR_BGR2GRAY)
        results = [_ocr_num_worker(gray, name, fn) for name, fn in _OCR_NUM_COMBOS]
        counts = Counter(v for _, v in results if v is not None)
        if not counts:
            return -1
        return counts.most_common(1)[0][0]
    except:
        return -1

@tracked_step('OCR: อ่าน UID')
def _ocr_uid_from_crop(crop_bgr):
    """OCR UID string จาก crop ภาพ — sweep threshold หลายค่า แล้วโหวต majority
    คืนค่า str (ยาว ≥ 8) ที่ปรากฏ ≥ 2 ครั้ง หรือ '' ถ้าไม่ผ่าน"""
    try:
        from PIL import Image as PILImage
        api = get_ocr_api()
        if api is None or crop_bgr is None or crop_bgr.size == 0:
            return ''
        img_big = cv2.resize(crop_bgr, None, fx=3.0, fy=3.0, interpolation=cv2.INTER_LANCZOS4)
        gray    = cv2.cvtColor(img_big, cv2.COLOR_BGR2GRAY)
        whitelist = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
        results = []
        for th_val in (100, 130, 150, 170, 190):
            for invert in (False, True):
                _, thresh = cv2.threshold(gray, th_val, 255, cv2.THRESH_BINARY)
                if invert:
                    thresh = cv2.bitwise_not(thresh)
                pil_img = PILImage.fromarray(cv2.cvtColor(thresh, cv2.COLOR_GRAY2RGB))
                api.SetImage(pil_img)
                api.SetVariable("tessedit_char_whitelist", whitelist)
                try: api.SetPageSegMode(tesserocr.PSM.SINGLE_LINE)
                except: pass
                raw = api.GetUTF8Text().strip().replace(" ", "").replace("\n", "")
                api.Clear(); pil_img.close()
                if len(raw) >= 8:
                    results.append(raw)
        if not results:
            return ''
        best, count = Counter(results).most_common(1)[0]
        return best if count >= 2 else ''
    except:
        return ''
