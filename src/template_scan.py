# -*- coding: utf-8 -*-
import os
import shutil
import subprocess

import cv2
from colorama import Fore, Style

from src.config import BASE_DIR, QUEUE_ROOT, _no_window, _runtime_base_dir
from src.imaging import _get_template
from src.runtime_status import tracked_step

# ─── Hero / Gear Scanner ───
_hero_files_cache: list = None
_hero_files_dir:   str  = None
_gear_files_cache: list = None
_gear_files_dir:   str  = None

@tracked_step('ตรวจภาพตัวละคร')
def scan_heroes_from_screen(adb_img, threshold=0.8):
    global _hero_files_cache, _hero_files_dir
    found_heroes = []
    if adb_img is None: return found_heroes
    heroes_dir = os.path.join(_runtime_base_dir(), "bin", "pic", "HEROS")
    if not os.path.exists(heroes_dir): return found_heroes
    if _hero_files_cache is None or _hero_files_dir != heroes_dir:
        _hero_files_dir   = heroes_dir
        _hero_files_cache = [f for f in os.listdir(heroes_dir) if f.lower().endswith(('.png','.jpg','.jpeg','.bmp'))]
    for hero_file in _hero_files_cache:
        hero_path = os.path.join(heroes_dir, hero_file)
        cached = _get_template(hero_path, cv2.IMREAD_COLOR)
        if cached is None: continue
        template, height, width = cached
        if adb_img.shape[0] < height or adb_img.shape[1] < width: continue
        result = cv2.matchTemplate(adb_img, template, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(result)
        if max_val >= threshold:
            hero_name = os.path.splitext(hero_file)[0]
            found_heroes.append(hero_name)
            print(f"{Fore.GREEN}★ [FOUND HERO] {hero_name}  Score:{max_val:.3f}  Pos:{max_loc}{Style.RESET_ALL}")
            break
    return found_heroes

@tracked_step('ตรวจภาพเกียร์')
def scan_gears_from_screen(adb_img, threshold=0.8):
    global _gear_files_cache, _gear_files_dir
    found_gears = []
    if adb_img is None: return found_gears
    gear_dir = os.path.join(_runtime_base_dir(), "bin", "pic", "GEARS")
    if not os.path.exists(gear_dir): return found_gears
    if _gear_files_cache is None or _gear_files_dir != gear_dir:
        _gear_files_dir   = gear_dir
        _gear_files_cache = [f for f in os.listdir(gear_dir) if f.lower().endswith(('.png','.jpg','.jpeg','.bmp'))]
    for gear_file in _gear_files_cache:
        gear_path = os.path.join(gear_dir, gear_file)
        cached = _get_template(gear_path, cv2.IMREAD_COLOR)
        if cached is None: continue
        template, height, width = cached
        if adb_img.shape[0] < height or adb_img.shape[1] < width: continue
        result = cv2.matchTemplate(adb_img, template, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(result)
        if max_val >= threshold:
            gear_name = os.path.splitext(gear_file)[0]
            found_gears.append(gear_name)
            print(f"{Fore.GREEN}★ [FOUND GEAR] {gear_name}  Score:{max_val:.3f}  Pos:{max_loc}{Style.RESET_ALL}")
            break
    return found_gears

@tracked_step('นำบัญชีเข้าเครื่องจำลอง')
def push_pref_to_emulator(dev_id, user_file, bot_num):
    temp_path = None; file_still_exists = True
    adb_path  = os.path.join(BASE_DIR, 'bin', 'adb', 'adb.exe')
    try:
        if not os.path.exists(adb_path):
            print(f"{Fore.RED}BOT {bot_num}: Critical Error - ADB not found at: {adb_path}{Style.RESET_ALL}")
            return False, True
        if not os.path.exists(user_file):
            file_still_exists = False; return False, file_still_exists
        process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
        temp_path   = os.path.join(process_dir, "_LINE_COCOS_PREF_KEY.xml")
        shutil.copy2(user_file, temp_path)
        subprocess.run([adb_path, "-s", dev_id, "push", temp_path, "/sdcard/temp_root_backup.xml"],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, startupinfo=_no_window())
        subprocess.run([adb_path, "-s", dev_id, "shell", "su -c",
                        "'cp /sdcard/temp_root_backup.xml /data/data/com.linecorp.LGRGS/shared_prefs/_LINE_COCOS_PREF_KEY.xml'"],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, startupinfo=_no_window())
        return True, file_still_exists
    except subprocess.CalledProcessError:
        print(f"{Fore.RED}BOT {bot_num}: ADB Command Failed (Check connection/Root permission){Style.RESET_ALL}")
        return False, file_still_exists
    except Exception as e:
        print(f"{Fore.RED}BOT {bot_num}: Error in push_pref: {e}{Style.RESET_ALL}")
        return False, file_still_exists
    finally:
        try:
            if temp_path and os.path.exists(temp_path): os.remove(temp_path)
        except: pass
