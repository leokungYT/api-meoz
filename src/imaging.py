# -*- coding: utf-8 -*-
import threading
import gc
from collections import OrderedDict

import cv2
import numpy as np

from src.config import _GC_EVERY_N
from src.runtime_status import report_template

_template_cache      = OrderedDict()
_TEMPLATE_CACHE_MAX  = 128
_TEMPLATE_CACHE_BYTES = 16 * 1024 * 1024
_template_cache_lock = threading.RLock()
_gc_loop_counter     = 0
_tick_gc_lock        = threading.Lock()

def _template_cache_set(key, value):
    with _template_cache_lock:
        if value[0].nbytes > _TEMPLATE_CACHE_BYTES:
            return
        _template_cache[key] = value
        _template_cache.move_to_end(key)
        size = sum(item[0].nbytes for item in _template_cache.values())
        while len(_template_cache) > _TEMPLATE_CACHE_MAX or size > _TEMPLATE_CACHE_BYTES:
            _, removed = _template_cache.popitem(last=False)
            size -= removed[0].nbytes


def _get_template(path, flags=cv2.IMREAD_GRAYSCALE):
    # A color scan and a grayscale button scan may use the same file.
    key = (path, flags)
    with _template_cache_lock:
        cached = _template_cache.get(key)
        if cached is not None:
            _template_cache.move_to_end(key)
            return cached
        image = cv2.imread(path, flags)
        if image is None:
            return None
        cached = (image, image.shape[0], image.shape[1])
        _template_cache_set(key, cached)
        return cached

def _tick_gc():
    global _gc_loop_counter
    with _tick_gc_lock:
        _gc_loop_counter += 1
        do_gc = (_gc_loop_counter % _GC_EVERY_N == 0)
    if do_gc:
        gc.collect()

def ImgSearchADB(adb_img, find_img_path, threshold=0.88, method=cv2.TM_CCOEFF_NORMED):
    report_template(find_img_path)
    if adb_img is None: return []
    template = _get_template(find_img_path)
    if template is None: return []
    find_img, needle_h, needle_w = template
    adb_gray = cv2.cvtColor(adb_img, cv2.COLOR_BGR2GRAY) if adb_img.ndim == 3 else adb_img
    if adb_gray.shape[0] < needle_h or adb_gray.shape[1] < needle_w: return []
    try: result = cv2.matchTemplate(adb_gray, find_img, method)
    except cv2.error: return []
    _, max_val, _, max_loc = cv2.minMaxLoc(result)
    if max_val < threshold: return []
    report_template(find_img_path, found=True)
    return [(max_loc[0] + needle_w // 2, max_loc[1] + needle_h // 2)]

def ImgSearchADB_multi(adb_img, find_img_path, threshold=0.88, method=cv2.TM_CCOEFF_NORMED):
    """เหมือน ImgSearchADB แต่คืนค่าตำแหน่งที่ match ได้ 'ทุกจุด' (เรียงจากบนลงล่าง)
    ใช้ตอนที่ปุ่มเดียวกัน (เช่น GET) โผล่ซ้ำกันหลายแถวบนจอเดียว แล้วต้องแยกว่าจะกดจุดไหน"""
    if adb_img is None: return []
    template = _get_template(find_img_path)
    if template is None: return []
    find_img, needle_h, needle_w = template
    adb_gray = cv2.cvtColor(adb_img, cv2.COLOR_BGR2GRAY) if adb_img.ndim == 3 else adb_img
    if adb_gray.shape[0] < needle_h or adb_gray.shape[1] < needle_w: return []
    try: result = cv2.matchTemplate(adb_gray, find_img, method)
    except cv2.error: return []
    ys, xs = np.where(result >= threshold)
    candidates = sorted(zip(xs.tolist(), ys.tolist(), result[ys, xs].tolist()), key=lambda p: -p[2])
    min_dx, min_dy = needle_w * 0.6, needle_h * 0.6
    picked = []
    for x, y, _ in candidates:
        cx, cy = x + needle_w // 2, y + needle_h // 2
        if all(abs(cx - px) >= min_dx or abs(cy - py) >= min_dy for px, py in picked):
            picked.append((cx, cy))
    picked.sort(key=lambda p: p[1])
    return picked

def is_black_screen_fullmatch(adb_img, black_img_path, diff_threshold=10, match_ratio=0.90):
    if adb_img is None: return False
    template = _get_template(black_img_path, cv2.IMREAD_COLOR)
    if template is None: return False
    black_img, _, _ = template
    resized = adb_img if adb_img.shape[:2] == black_img.shape[:2] else cv2.resize(
        adb_img, (black_img.shape[1], black_img.shape[0]))
    diff    = cv2.absdiff(resized, black_img)
    score   = np.sum(np.all(diff <= diff_threshold, axis=2)) / (black_img.shape[0] * black_img.shape[1])
    del resized, diff
    return score >= match_ratio

def screenshots_are_identical(img1, img2, threshold=0.90):
    if img1 is None or img2 is None or img1.shape != img2.shape: return False
    result = cv2.matchTemplate(img1, img2, cv2.TM_CCOEFF_NORMED)
    _, max_val, _, _ = cv2.minMaxLoc(result)
    del result
    return max_val >= threshold
