# -*- coding: utf-8 -*-
import os
import re
import time
import shutil
import subprocess
from datetime import datetime
from collections import Counter

import cv2
import numpy as np
import requests
from colorama import Fore, Style, Back
from ppadb.client import Client as AdbClient

from src.config import (
    BASE_DIR, DELAY_BOT, ERROR_DIR, INPUT_DIR, OUTPUT_DIR, QUEUE_ROOT, _no_window, pyperclip,
)
from src.imaging import ImgSearchADB, _get_template
from src.nemu_capture import get_screenshot
from src.notify import _notify, _get_discord_webhook, send_discord_webhook
from src.mumu_discovery import _execute_pending_reboot, _is_reboot_pending, start_bot_watchdog
from src.file_queue import _atomic_move, clipboard_lock, get_next_input_file, processed_files, WAIT_TOKEN
from src.settings import _increment_stats_json, _read_config_cached
from src.ocr import (
    _ocr_number_from_crop, _ocr_uid_from_crop,
    ocr_multiple_versions, ocr_multiple_versions_gear,
)
from src.template_scan import scan_heroes_from_screen, push_pref_to_emulator
from src.automation.tooladb import tooladb
from src.automation.checkretry import checkretry
from src.automation.proxy_bridge import rotate_for_device

from src.runtime_status import track_adb_steps, track_device, set_stage, report_action, bot_sleep

@track_adb_steps
class adb():
    def parse_and_display_rules(config, count_key, prefix_key):
        """
        Generic function to parse and display rules for both Hero and Gear.
        """
        try:
            # Check if key exists before getting int to avoid crash
            if not config.has_option('SETTINGS', count_key):
                print(f"\n{Fore.RED}[ERROR] Key '{count_key}' not found in [SETTINGS] section.")
                return

            total_count = config.getint('SETTINGS', count_key)
        except Exception as e:
            print(f"\n{Fore.RED}[ERROR] Could not read '{count_key}': {e}")
            return

        print(f"\n{Fore.BLACK}{Back.MAGENTA} SEARCHING {prefix_key.upper()} CONFIG.INI {Style.RESET_ALL}")
        print(f"{Fore.CYAN}Target {prefix_key.capitalize()} Count: {Fore.WHITE}{total_count}")
        print(f"{Fore.WHITE}{'=' * 45}")

        found_any = False
        for i in range(1, total_count + 1):
            option_name = f'{prefix_key}{i}'
            
            if not config.has_option('SETTINGS', option_name):
                continue
                
            entry = config.get('SETTINGS', option_name).strip()
            if not entry:
                continue
            
            found_any = True
            # Split Condition and Result Name
            if '=' in entry:
                parts = entry.split('=')
                conditions_part = parts[0].strip()
                result_name = parts[1].strip()
            else:
                conditions_part = entry
                result_name = entry

            print(f"{Fore.YELLOW}ID [{i:02}] {Fore.WHITE}| {Style.BRIGHT}{result_name}")
            
            # Parse conditions using + or space
            raw_conditions = re.split(r'\+|\s+', conditions_part)
            raw_conditions = [c.strip() for c in raw_conditions if c.strip()]

            for cond in raw_conditions:
                is_negative = cond.startswith('-')
                keyword = cond[1:].strip().lower() if is_negative else cond.strip().lower()
                
                if is_negative:
                    print(f"  {Fore.RED} NOT FOUND : {Fore.WHITE}'{keyword}'")
                else:
                    print(f"  {Fore.GREEN} MUST FIND : {Fore.WHITE}'{keyword}'")
            
            print(f"{Fore.BLACK}{'-' * 45}")

        if not found_any:
            print(f"{Fore.YELLOW}No {prefix_key} rules found in the specified range.")

    def _export_generated_account(self, device_id, bot_num, destination, game_name, hero_name=""):
        """Publish only complete backups; retain the current account on export failure."""
        import tempfile
        import uuid
        import xml.etree.ElementTree as ET

        adb_path = os.path.join(BASE_DIR, 'bin', 'adb', 'adb.exe')
        remote_path = '/sdcard/temp_root_backup.xml'
        prefs_path = '/data/data/com.linecorp.LGRGS/shared_prefs/_LINE_COCOS_PREF_KEY.xml'
        label = str(game_name).strip() if game_name is not None else ''
        if not label:
            label = f'unknown_bot{bot_num}_{uuid.uuid4().hex}'
            print(f'[BOT {bot_num}] Clipboard name missing; using a unique backup name')
        stem = f'{hero_name}_{label}' if hero_name else label
        stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', stem).strip(' .')[:140]
        filename = f'{stem}_JEABDOOKDUI.xml'
        staging_path = None
        final_path = None
        try:
            os.makedirs(destination, exist_ok=True)
            fd, staging_path = tempfile.mkstemp(prefix=f'backup_bot{bot_num}_', suffix='.part', dir=destination)
            os.close(fd)
            for attempt in range(3):
                try:
                    report_action(f'สำรองบัญชี: คัดลอกข้อมูลในเครื่องจำลอง ({attempt + 1}/3)')
                    subprocess.run(
                        [adb_path, '-s', device_id, 'shell', 'su -c', f"'cp {prefs_path} {remote_path}'"],
                        check=True, timeout=20, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        startupinfo=_no_window())
                    report_action('สำรองบัญชี: ดึงไฟล์เข้าเครื่องคอมพิวเตอร์')
                    subprocess.run(
                        [adb_path, '-s', device_id, 'pull', remote_path, staging_path],
                        check=True, timeout=30, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        startupinfo=_no_window())
                    report_action('สำรองบัญชี: ตรวจ XML และบันทึกไฟล์')
                    root = ET.parse(staging_path).getroot()
                    if root.tag != 'map' or len(root) == 0:
                        raise ValueError('Backup does not contain nonempty Android preferences')
                    final_path = os.path.join(destination, filename)
                    if os.path.exists(final_path):
                        name, ext = os.path.splitext(filename)
                        final_path = os.path.join(destination, f'{name}_{uuid.uuid4().hex}{ext}')
                    if not _atomic_move(staging_path, final_path):
                        raise OSError('Could not publish the completed backup')
                    staging_path = None
                    break
                except (OSError, subprocess.SubprocessError, ET.ParseError, ValueError) as exc:
                    final_path = None
                    print(f'[BOT {bot_num}] Backup attempt {attempt + 1}/3 failed ({type(exc).__name__})')
                    if attempt < 2:
                        bot_sleep(1)
        except OSError as exc:
            print(f'[BOT {bot_num}] Could not prepare backup storage ({type(exc).__name__})')

        if final_path is None:
            # Do not restart the generation cycle: it clears the account's preferences.
            # Preserve any nonempty staging file for manual recovery as well.
            try:
                if staging_path and os.path.exists(staging_path) and os.path.getsize(staging_path) == 0:
                    os.remove(staging_path)
            except OSError as exc:
                print(f'[BOT {bot_num}] Could not remove empty staging file ({type(exc).__name__})')
            print(f'[BOT {bot_num}] BACKUP_FAILED: account retained on emulator; generation stopped')
            return None

        try:
            subprocess.run([adb_path, '-s', device_id, 'shell', 'su -c', f"'rm {remote_path}'"],
                           check=True, timeout=10, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           startupinfo=_no_window())
        except (OSError, subprocess.SubprocessError) as exc:
            print(f'[BOT {bot_num}] Backup saved; remote temporary cleanup failed ({type(exc).__name__})')
        return final_path

    def safe_move_file(self, src_path: str, dest_folder: str):
        """
        ย้ายไฟล์ไปโฟลเดอร์ปลายทางแบบปลอดภัย:
        - เช็คไฟล์มีอยู่จริง
        - กันชื่อซ้ำด้วย timestamp
        """
        try:
            if not src_path:
                return

            if not os.path.exists(src_path):
                return

            os.makedirs(dest_folder, exist_ok=True)

            base_name = os.path.basename(src_path)
            dest_path = os.path.join(dest_folder, base_name)

            if os.path.exists(dest_path):
                name, ext = os.path.splitext(base_name)
                ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
                dest_path = os.path.join(dest_folder, f"{name}_{ts}{ext}")

            # ย้ายแบบ atomic/fallback
            if not _atomic_move(src_path, dest_path):
                raise RuntimeError("move failed")

        except Exception as e:
            print(f"{Fore.RED}✗ Error moving file: {e}{Style.RESET_ALL}")

    def _mark_login_success(self, next_file, bot_num):
        """บอททำงานเสร็จสมบูรณ์ → ย้ายไฟล์ไป OUTPUT_DIR/login_success"""
        target_dir = os.path.join(OUTPUT_DIR, "login_success")
        self.safe_move_file(next_file, target_dir)
        print(f"{Fore.GREEN}✓ BOT {bot_num}: สำเร็จ → {os.path.basename(next_file)}{Style.RESET_ALL}")

    def _mark_play1s_success(self, next_file, bot_num):
        """บอททำงานเสร็จสมบูรณ์ → ย้ายไฟล์ไป OUTPUT_DIR/login_success"""
        target_dir = os.path.join(OUTPUT_DIR, "play1_success")
        os.makedirs(target_dir, exist_ok=True)
        self.safe_move_file(next_file, target_dir)
        print(f"{Fore.GREEN}✓ BOT {bot_num}: สำเร็จ → {os.path.basename(next_file)}{Style.RESET_ALL}")

    def _rotate_proxy_step(self, devicsX, bot_num, reason="reroll"):
        try:
            chosen = rotate_for_device(devicsX, reason=reason)
            if chosen:
                print(f"{Fore.CYAN}[BOT {bot_num}] Proxy ({reason}): {chosen}{Style.RESET_ALL}")
        except Exception as e:
            print(f"{Fore.YELLOW}[BOT {bot_num}] Proxy rotate skip: {e}{Style.RESET_ALL}")

    def _setup_next_file(self, dv, devicsX, bot_num, stop_program, process_dir):
        """
        จัดการ file queue + push ไปยัง emulator
        คืน (next_file, stop_program, should_continue, should_return)
        
        ใช้งาน:
            next_file, stop_program, do_continue, do_return = self._setup_next_file(
                dv, devicsX, bot_num, stop_program, process_dir
            )
            if do_return:  return "READY_DONE"
            if do_continue: continue
        """
        login_fail_dir = os.path.join(OUTPUT_DIR, "login_fail")
        os.makedirs(login_fail_dir, exist_ok=True)

        for filename in os.listdir(process_dir):
            file_path = os.path.join(process_dir, filename)
            if os.path.isfile(file_path):
                self.safe_move_file(file_path, login_fail_dir)

        if stop_program == 1:
            dv.shell("am force-stop com.linecorp.LGRGS")
            from src.bot_manager import manager  # lazy import: avoids circular import with bot_manager.py
            manager.log(f"{Fore.YELLOW}BOT {bot_num}: No files to process. STOP BOT {Style.RESET_ALL}")
            globals()[f'sw_emu{bot_num}'] = False
            return None, stop_program, False, True  # do_return

        next_file = get_next_input_file(bot_num)

        if next_file is None:
            stop_program += 1
            print(f"{Fore.YELLOW}BOT {bot_num}: No files to process. Waiting 5 sec...{Style.RESET_ALL}")
            if stop_program == 1:
                _notify(f"📭 BOT {bot_num}: ไม่มีไฟล์ในคิว กำลังรอ...")
            if not globals().get(f"sw_emu{bot_num}", False):
                return None, stop_program, False, True  # do_return
            bot_sleep(5)
            return None, stop_program, True, False  # do_continue

        if next_file == WAIT_TOKEN:
            bot_sleep(0.2)
            return None, stop_program, True, False  # do_continue

        if not isinstance(next_file, str) or not os.path.exists(next_file):
            bot_sleep(0.1)
            return None, stop_program, True, False  # do_continue

        self._rotate_proxy_step(devicsX, bot_num, reason="next_account")

        # push ไปยัง emulator
        try:
            success, file_still_exists = push_pref_to_emulator(devicsX, next_file, bot_num)
            if not success:
                if file_still_exists and os.path.exists(next_file):
                    self.safe_move_file(next_file, os.path.join(ERROR_DIR, f"bot{bot_num}"))
                return None, stop_program, True, False  # do_continue
        except Exception as e:
            print(f"BOT {bot_num}: Critical error processing file {next_file}: {e}")
            if os.path.exists(next_file):
                self.safe_move_file(next_file, os.path.join(ERROR_DIR, f"bot{bot_num}"))
            return None, stop_program, True, False  # do_continue

        return next_file, stop_program, False, False  # สำเร็จ

    def _save_result_and_notify(self, next_file, hero_names, success_images, bot_num, devicsX, config):
        hero_name_str = "_".join(hero_names) if hero_names else ""
        open_logscan  = config.getboolean('SETTINGS', 'log_scan', fallback=True)
        success_log   = config.getboolean('SETTINGS', 'log_succes', fallback=True)
        webhook_url   = config.get('link', 'discord_webhook', fallback='0').strip()

        final_path = None
        try:
            found_dir = os.path.join(OUTPUT_DIR, "found_hero" if hero_name_str else "no_hero")
            os.makedirs(found_dir, exist_ok=True)

            if os.path.exists(next_file):
                original_name        = os.path.basename(next_file)
                filename_no_ext, ext = os.path.splitext(original_name)
                base_new_name        = f"{hero_name_str}_{filename_no_ext}{ext}" if hero_name_str else original_name
                final_path           = os.path.join(found_dir, base_new_name)

                if os.path.exists(final_path):
                    ts         = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
                    name_part, ext_part = os.path.splitext(base_new_name)
                    final_path = os.path.join(found_dir, f"{name_part}_{ts}{ext_part}")

                shutil.move(next_file, final_path)

                if 'processed_files' in globals() and original_name in processed_files:
                    processed_files.discard(original_name)

                if success_log and hero_name_str:
                    print(f"{Fore.GREEN}✓ BOT {bot_num} Saved: {hero_name_str} -> {os.path.basename(final_path)}{Style.RESET_ALL}")
                elif open_logscan and not hero_name_str:
                    print(f"{Fore.YELLOW}✓ BOT {bot_num} Saved: No Hero -> {os.path.basename(final_path)}{Style.RESET_ALL}")

        except Exception as e:
            print(f"{Fore.RED}✗ Error saving file: {e}{Style.RESET_ALL}")

        if webhook_url not in ('0', '') and hero_names and final_path:
            try:
                header_msg = (
                    f"🏆 **[BOT {bot_num}] MISSION COMPLETE!**\n"
                    f"👤 **Hero Found:** `{' , '.join(hero_names)}`\n"
                    f"📂 **FileName:** `{os.path.basename(final_path)}`\n"
                    f"📱 **Device:** `{devicsX}`"
                )
                if success_images:
                    send_discord_webhook(webhook_url, header_msg, success_images[0])
                    for extra_img in success_images[1:]:
                        hero_label = os.path.basename(extra_img).split('_')[-1].replace('.png', '')
                        send_discord_webhook(webhook_url, f"🖼️ ExtraShot [BOT {bot_num}]: `{hero_label}`", extra_img)
                else:
                    send_discord_webhook(webhook_url, header_msg)

                for img in success_images:
                    if os.path.exists(img):
                        try: os.remove(img)
                        except: pass
                success_images.clear()

            except Exception as e:
                print(f"Discord Final Summary Error: {e}")

    def _save_gear_result_and_notify_gear(self, next_file, gear_names, success_images, bot_num, devicsX, config):
        gear_name_str = "_".join(gear_names) if gear_names else ""
        open_logscan  = config.getboolean('SETTINGS', 'log_scan', fallback=True)
        webhook_url   = config.get('link', 'discord_webhook', fallback='0').strip()

        final_path = None
        try:
            found_dir = os.path.join("outputID", "found_gear" if gear_name_str else "no_gear")
            os.makedirs(found_dir, exist_ok=True)

            if os.path.exists(next_file):
                original_name    = os.path.basename(next_file)
                filename_no_ext, ext = os.path.splitext(original_name)
                new_filename     = f"{gear_name_str}_{filename_no_ext}{ext}" if gear_name_str else original_name
                final_path       = os.path.join(found_dir, new_filename)

                shutil.move(next_file, final_path)

                if open_logscan:
                    if gear_name_str:
                        print(f"{Fore.GREEN}✓ BOT {bot_num} Saved: {gear_name_str} -> {new_filename}{Style.RESET_ALL}")
                    else:
                        print(f"{Fore.YELLOW}✓ BOT {bot_num} Saved: No Gear -> {new_filename}{Style.RESET_ALL}")

        except Exception as e:
            print(f"{Fore.RED}✗ Error saving file: {e}{Style.RESET_ALL}")

        if webhook_url not in ('0', '') and gear_names and final_path:
            try:
                header_msg = (
                    f"🖼️ **บอทสแกนชื่อของใหม่ของดี**\n"
                    f"🏆 **[BOT {bot_num}] MISSION COMPLETE!**\n"
                    f"👤 **Gear Found:** `{' , '.join(gear_names)}`\n"
                    f"📂 **FileName:** `{os.path.basename(final_path)}`\n"
                    f"📱 **Device:** `{devicsX}`"
                )
                if success_images:
                    send_discord_webhook(webhook_url, header_msg, success_images[0])
                    for extra_img in success_images[1:]:
                        hero_label = os.path.basename(extra_img).split('_')[-1].replace('.png', '')
                        send_discord_webhook(webhook_url, f"🖼️ ExtraShot [BOT {bot_num}]: `{hero_label}`", extra_img)
                else:
                    send_discord_webhook(webhook_url, header_msg)

                for img in success_images:
                    if os.path.exists(img):
                        try: os.remove(img)
                        except: pass
                success_images.clear()

            except Exception as e:
                print(f"Discord Final Summary Error: {e}")

    def _save_hero_screenshot(self, img, hero_label, bot_num, hero_shot_counter):
        """
        บันทึกภาพ hero ลง bin/logs
        คืน path หรือ None ถ้า error

        img_path = self._save_hero_screenshot(t.img, hero_names[-1], bot_num, hero_shot_counter)
        if img_path:
            success_images.append(img_path)
        """
        try:
            os.makedirs('bin/logs', exist_ok=True)
            safe_hero = re.sub(r'[^a-zA-Z0-9_-]+', '_', str(hero_label)).strip('_') or "Unknown"
            key = (bot_num, safe_hero)
            hero_shot_counter[key] = hero_shot_counter.get(key, 0) + 1
            seq = hero_shot_counter[key]
            path = f"bin/logs/bot_{bot_num}_hero_{safe_hero}_{seq:03d}.png"
            while os.path.exists(path):
                hero_shot_counter[key] += 1
                seq = hero_shot_counter[key]
                path = f"bin/logs/bot_{bot_num}_hero_{safe_hero}_{seq:03d}.png"
            cv2.imwrite(path, img)
            return path
        except Exception as e:
            print(f"Error saving hero image: {e}")
            return None

    def _save_gear_screenshot(self, img, gear_label, bot_num):
        """
        บันทึกภาพ gear ลง bin/logs แบบง่าย (ไม่มี counter)
        คืน path หรือ None

        img_path = self._save_gear_screenshot(adb_img, gear_names[-1], bot_num)
        if img_path:
            success_images.append(img_path)
        """
        try:
            os.makedirs('bin/logs', exist_ok=True)
            safe_gear = re.sub(r'[^a-zA-Z0-9_-]+', '_', str(gear_label)).strip('_') or "Unknown"
            path = f"bin/logs/bot_{bot_num}_hero_{safe_gear}.png"
            cv2.imwrite(path, img)
            return path
        except Exception as e:
            print(f"Error saving gear image: {e}")
            return None

    @staticmethod
    def _is_terms_checkbox_checked(img, cx, cy):
        """Return True when the checkbox patch around (cx, cy) has a green checkmark."""
        if img is None or img.ndim < 3:
            return False
        h, w = img.shape[:2]
        x1, x2 = max(0, int(cx) - 12), min(w, int(cx) + 12)
        y1, y2 = max(0, int(cy) - 12), min(h, int(cy) + 12)
        if x2 <= x1 or y2 <= y1:
            return False
        patch = img[y1:y2, x1:x2]
        b = patch[:, :, 0].astype(np.int32)
        g = patch[:, :, 1].astype(np.int32)
        r = patch[:, :, 2].astype(np.int32)
        return int(np.sum((g - r > 35) & (g - b > 40) & (g > 110) & (b < 120))) >= 12

    @staticmethod
    def _is_terms_teal_button(img, cx, cy):
        """Return True when (cx, cy) sits on a teal 'Full Text >' button rather than a checkbox."""
        if img is None or img.ndim < 3:
            return False
        h, w = img.shape[:2]
        x1, x2 = max(0, int(cx) - 12), min(w, int(cx) + 12)
        y1, y2 = max(0, int(cy) - 12), min(h, int(cy) + 12)
        if x2 <= x1 or y2 <= y1:
            return False
        patch = img[y1:y2, x1:x2]
        b = patch[:, :, 0].astype(np.int32)
        g = patch[:, :, 1].astype(np.int32)
        r = patch[:, :, 2].astype(np.int32)
        return int(np.sum((b > 110) & (g > 140) & (r < 110))) >= 20

    @staticmethod
    def _find_terms_close_button(img, fail_pos):
        """Locate the green Close button inside the 'You must agree to our terms' modal."""
        fx, fy = int(fail_pos[0]), int(fail_pos[1])
        if img is not None and img.ndim >= 3:
            h, w = img.shape[:2]
            x1, x2 = max(0, fx + 250), min(w, fx + 450)
            y1, y2 = max(0, fy + 15), min(h, fy + 85)
            if x2 > x1 and y2 > y1:
                sub = img[y1:y2, x1:x2]
                b = sub[:, :, 0].astype(np.int32)
                g = sub[:, :, 1].astype(np.int32)
                r = sub[:, :, 2].astype(np.int32)
                ys, xs = np.where((g - r > 35) & (g - b > 40) & (g > 110) & (b < 120))
                if len(xs) >= 10:
                    return (
                        x1 + (int(xs.min()) + int(xs.max())) // 2,
                        y1 + (int(ys.min()) + int(ys.max())) // 2,
                    )
        return fx + 360, fy + 46

    def _find_unchecked_terms_boxes(self, t, allow_fallback=False):
        """Detect visible unchecked Terms-of-Use checkboxes sorted top-to-bottom."""
        if t.img is None:
            return []
        h, w = t.img.shape[:2]
        x_min, y_min, y_max = int(w * 0.85), int(h * 0.17), h - 4
        candidates = []
        for tpl_path, thresh in (
            ('bin/pic/Terms4.png', 0.75),
            ('bin/pic/Terms2.png', 0.76),
            ('bin/pic/Terms.png', 0.76),
        ):
            for cx, cy in t._find(tpl_path, threshold=thresh, multi=True):
                if not (x_min <= cx <= w and y_min <= cy <= y_max):
                    continue
                if self._is_terms_checkbox_checked(t.img, cx, cy) or self._is_terms_teal_button(t.img, cx, cy):
                    continue
                if all(abs(cy - py) >= 20 for _, py in candidates):
                    candidates.append((cx, cy))
        if not candidates and allow_fallback:
            for fx, fy in ((925, 177), (925, 336), (925, 423), (925, 510)):
                cx = int(round(fx * w / 960.0))
                cy = int(round(fy * h / 540.0))
                if self._is_terms_checkbox_checked(t.img, cx, cy) or self._is_terms_teal_button(t.img, cx, cy):
                    continue
                x1, x2 = max(0, cx - 12), min(w, cx + 12)
                y1, y2 = max(0, cy - 12), min(h, cy + 12)
                patch = t.img[y1:y2, x1:x2]
                if not patch.size:
                    continue
                dark = patch < 220 if patch.ndim == 2 else np.min(patch, axis=2) < 220
                if int(np.sum(dark)) >= 20:
                    candidates.append((cx, cy))
        candidates.sort(key=lambda p: p[1])
        return candidates

    def _tap_unchecked_terms_boxes(self, t, allow_fallback=False):
        """Tap all visible unchecked Terms checkboxes without toggling already-checked ones."""
        tapped = False
        for _ in range(2):
            boxes = self._find_unchecked_terms_boxes(t, allow_fallback=allow_fallback)
            if not boxes:
                break
            for cx, cy in boxes:
                t.tap(cx, cy, sleep=0.45, refresh=False)
                tapped = True
            bot_sleep(0.35)
            t.snap()
        return tapped

    def _handle_linegame_terms(self, t, dv=None, include_terms_trigger=False):
        """Dismiss any terms warning modal, tick all unchecked boxes, scroll, and tap Agree."""
        dismissed_fail_popup = False
        for _ in range(2):
            fail_pos = (
                t._find('bin/pic/failterm.png', threshold=0.85)
                or t._find('bin/pic/Mterm.png', threshold=0.85)
            )
            if not fail_pos:
                break
            cx, cy = self._find_terms_close_button(t.img, fail_pos[0])
            t.tap(cx, cy, sleep=0.6)
            dismissed_fail_popup = True

        still_blocked = (
            t._find('bin/pic/failterm.png', threshold=0.85)
            or t._find('bin/pic/Mterm.png', threshold=0.85)
        )
        if still_blocked:
            if dv is not None:
                dv.shell("am force-stop com.linecorp.LGRGS")
            return True

        on_terms = bool(dismissed_fail_popup or t.found('bin/pic/Linegame.png'))
        if not on_terms and include_terms_trigger:
            on_terms = bool(t.found('bin/pic/Terms.png'))
        if not on_terms:
            return False

        h, w = t.img.shape[:2] if t.img is not None else (540, 960)
        sx1 = int(round(597 * w / 960.0))
        sy_top = int(round(150 * h / 540.0))
        sy_bot = int(round(447 * h / 540.0))
        sx2 = int(round(588 * w / 960.0))

        if dismissed_fail_popup:
            # Scroll back up first so off-screen top boxes are not missed after a failed Agree.
            t.swipe(sx2, sy_top, sx1, sy_bot, duration=300, refresh=False)
            bot_sleep(0.8)
            t.snap()

        agree_pos = t._find('bin/pic/agree.png', threshold=0.80)
        self._tap_unchecked_terms_boxes(t, allow_fallback=not bool(agree_pos))

        agree_pos = t._find('bin/pic/agree.png', threshold=0.80)
        if not agree_pos:
            t.swipe(sx1, sy_bot, sx2, sy_top, duration=300, refresh=False)
            bot_sleep(1.0)
            t.snap()
            self._tap_unchecked_terms_boxes(t, allow_fallback=False)
            agree_pos = t._find('bin/pic/agree.png', threshold=0.80)
            if not agree_pos:
                t.swipe(sx1, sy_bot, sx2, int(round(220 * h / 540.0)), duration=300, refresh=False)
                bot_sleep(0.8)
                t.snap()
                self._tap_unchecked_terms_boxes(t, allow_fallback=False)
                agree_pos = t._find('bin/pic/agree.png', threshold=0.80)

        if agree_pos:
            ax, ay = agree_pos[0]
            t.tap(ax, ay, sleep=0.8)
        elif t.found('bin/pic/Linegame.png'):
            t.tap(int(round(425 * w / 960.0)), int(round(430 * h / 540.0)), sleep=0.8)
        return True

    def _find_lobby_gacha(self, t, allow_mainstate_fallback=False):
        """Locate the lobby GACHA button across normal, event, and collab themes."""
        if t.img is None or t.found('bin/pic/gacha2.png') or t.found('bin/pic/gear5.png'):
            return None
        h, w = t.img.shape[:2]
        roi_x1, roi_x2 = int(round(560 * w / 960.0)), int(round(760 * w / 960.0))
        roi_y1, roi_y2 = int(round(80 * h / 540.0)), int(round(210 * h / 540.0))

        for tpl_path, strict_thresh, roi_thresh in (
            ('bin/pic/gacha_event.png', 0.85, 0.80),
            ('bin/pic/gacha.png', 0.85, 0.78),
        ):
            pos = t._find(tpl_path, threshold=strict_thresh)
            if pos:
                return pos[0]
            for cx, cy in t._find(tpl_path, threshold=roi_thresh, multi=True):
                if roi_x1 <= cx <= roi_x2 and roi_y1 <= cy <= roi_y2:
                    return (cx, cy)

        if allow_mainstate_fallback and t.found('bin/pic/mainstate.png'):
            return (int(round(664 * w / 960.0)), int(round(153 * h / 540.0)))
        return None

    def _click_lobby_gacha(self, t, sleep=0.5, refresh=True, allow_mainstate_fallback=True):
        """Click the lobby GACHA button if currently visible."""
        pos = self._find_lobby_gacha(t, allow_mainstate_fallback=allow_mainstate_fallback)
        if not pos:
            return False
        t.tap(pos[0], pos[1], sleep=sleep, refresh=refresh)
        return True

    def _is_patch_bright(self, img, cx, cy, tw, th, min_max=135, min_mean=45.0):
        """Return True when the centered patch is bright rather than dimmed behind a tutorial overlay."""
        if img is None:
            return False
        h, w = img.shape[:2]
        x1, x2 = max(0, int(cx) - tw // 2), min(w, int(cx) + tw // 2)
        y1, y2 = max(0, int(cy) - th // 2), min(h, int(cy) + th // 2)
        if x2 <= x1 or y2 <= y1:
            return False
        patch = img[y1:y2, x1:x2]
        return int(patch.max()) >= min_max and float(patch.mean()) >= min_mean

    def _find_bright_button(self, t, img_path, min_max=135, min_mean=45.0, threshold=0.88):
        """Return matched (cx, cy) for img_path only when not dimmed behind a tutorial spotlight."""
        if t.img is None:
            return None
        pos = t._find(img_path, threshold=threshold)
        if not pos:
            return None
        tpl = _get_template(img_path)
        th, tw = (tpl[1], tpl[2]) if tpl is not None else (48, 64)
        cx, cy = pos[0]
        if self._is_patch_bright(t.img, cx, cy, tw, th, min_max=min_max, min_mean=min_mean):
            return (cx, cy)
        return None

    def _is_lobby_button_bright(self, t, img_path, min_max=135, min_mean=45.0, threshold=0.88):
        """Return True when img_path matches and is not dimmed behind a tutorial spotlight."""
        return self._find_bright_button(
            t, img_path, min_max=min_max, min_mean=min_mean, threshold=threshold
        ) is not None

    def _click_bright_any(self, t, *img_paths, sleep=0.5, threshold=0.88):
        """Click the first template in img_paths that matches and is not dimmed behind a modal/spotlight."""
        for path in img_paths:
            pos = self._find_bright_button(t, path, threshold=threshold)
            if pos:
                t.tap(pos[0], pos[1], sleep=sleep)
                return path
        return None

    def _click_bright_lobby_gacha(self, t, sleep=0.5, refresh=True):
        """Click the lobby GACHA button only when bright and not dimmed by another tutorial spotlight."""
        pos = self._find_lobby_gacha(t, allow_mainstate_fallback=False)
        if not pos:
            return False
        cx, cy = pos
        if not self._is_patch_bright(t.img, cx, cy, 94, 34):
            return False
        t.tap(cx, cy, sleep=sleep, refresh=refresh)
        return True

    def _find_bright_tutorial_gacha_button(self, t):
        """Locate an active (non-dimmed) tutorial gacha roll button: 5+1 times or 1 times."""
        for img_path in ('bin/pic/gacha6.png', 'bin/pic/Ngacha1.png', 'bin/pic/Ngacha2.png'):
            pos = self._find_bright_button(t, img_path)
            if pos:
                return (img_path, pos)
        if t.img is not None and t.found('bin/pic/gacha2.png'):
            pos = self._find_bright_button(t, 'bin/pic/gacha6.png', threshold=0.80)
            if pos:
                return ('bin/pic/gacha6.png', pos)
        return None

    def _click_tutorial_gacha_button(self, t, sleep=0.5):
        """Click the highlighted tutorial gacha roll button without tapping dimmed neighbors."""
        match = self._find_bright_tutorial_gacha_button(t)
        if not match:
            return False
        _, (cx, cy) = match
        t.tap(cx, cy, sleep=sleep)
        return True

    def _click_tutorial_popups(self, t, sleep=0.5):
        """Dismiss tutorial confirmation dialogs, summon skips, level-up banners, and bonus popups."""
        if self._click_bright_any(
            t,
            'bin/pic/ok1.png',
            'bin/pic/ok2.png',
            'bin/pic/ok3.png',
            'bin/pic/okgem.png',
            'bin/pic/okbrown.png',
            sleep=sleep,
        ):
            # "Skip the tutorial this time?" [OK] chains into "Save the current team and continue?" [SAVE].
            self._click_bright_any(t, 'bin/pic/save.png', sleep=sleep)
            return True
        if self._find_bright_button(t, 'bin/pic/jessica_ok.png'):
            t.tap(390, 436, sleep=sleep)
            return True
        if self._click_bright_any(
            t,
            'bin/pic/skip.png',
            'bin/pic/skip1.png',
            'bin/pic/skipgear.png',
            'bin/pic/oklevelup.png',
            'bin/pic/next.png',
            sleep=sleep,
        ):
            return True
        if self._find_bright_button(t, 'bin/pic/GMP.png'):
            t.tap(478, 361, sleep=sleep)
            return True
        if self._find_bright_button(t, 'bin/pic/gear3.png'):
            t.tap(481, 362, sleep=sleep)
            return True
        clicked_bonus = False
        for _ in range(3):
            if not self._find_bright_button(t, 'bin/pic/bonus_ok2.png'):
                break
            t.tap(475, 468, sleep=0.5)
            clicked_bonus = True
        return clicked_bonus

    def _run_tutorial_myteam_step(self, t, click_save=True, sleep=0.5):
        """Handle tutorial MyTeam spotlight and ranger assignment steps."""
        if click_save and self._click_bright_any(t, 'bin/pic/save.png', sleep=sleep):
            return True
        if self._is_lobby_button_bright(t, 'bin/pic/cancel.png'):
            return False
        if self._is_lobby_button_bright(t, 'bin/pic/myteam.png'):
            t.click('bin/pic/myteam.png', sleep=sleep)
            return True
        acted = False
        if self._click_bright_any(t, 'bin/pic/Tor.png', sleep=sleep):
            acted = True
        if t.found('bin/pic/d1.png'):
            t.click('bin/pic/d1.png', refresh=False)
            bot_sleep(0.5)
            t.swipe(475, 200, 172, 417, refresh=False)
            bot_sleep(0.5)
            t.swipe(77, 458, 477, 196)
            acted = True
        if (
            not acted
            and not self._is_lobby_button_bright(t, 'bin/pic/skip.png')
            and self._find_bright_button(t, 'bin/pic/learngacha7.png', threshold=0.80)
            and self._find_bright_button(t, 'bin/pic/myteam1.png', min_max=60, min_mean=20.0)
        ):
            pos = self._find_bright_button(t, 'bin/pic/learngacha7.png', threshold=0.80)
            if pos:
                t.tap(pos[0], pos[1], sleep=sleep)
                return True
        return acted

    def _exit_tutorial_gacha_to_lobby(self, t, sleep=0.5):
        """Return from the Gacha screen to Lobby once back navigation is unlocked or no roll is highlighted."""
        pos = self._find_bright_button(t, 'bin/pic/learngacha7.png', threshold=0.80)
        if pos:
            t.tap(pos[0], pos[1], sleep=sleep)
            return True
        if not self._find_bright_tutorial_gacha_button(t) and self._is_lobby_button_bright(t, 'bin/pic/main.png'):
            t.tap(26, 26, sleep=sleep)
            return True
        return False

    def _run_tutorial_gacha_stage6(self, t, dv, bot_num, stage_loop):
        """Handle tutorial MyTeam + Gacha steps until the tutorial roll completes."""
        gacha_rolled = False
        count_loop = 0
        while count_loop < stage_loop and globals().get(f'sw_emu{bot_num}', False):
            count_loop += 1
            try:
                t.snap()
                on_gacha_screen = t.found('bin/pic/gacha2.png')
                has_gacha_btn = self._find_bright_tutorial_gacha_button(t) is not None
                modal_open = (
                    self._is_lobby_button_bright(t, 'bin/pic/save.png')
                    or self._is_lobby_button_bright(t, 'bin/pic/cancel.png')
                )
                if not has_gacha_btn and not modal_open:
                    if (
                        gacha_rolled
                        and (
                            t.found('bin/pic/X1.png')
                            or self._is_lobby_button_bright(t, 'bin/pic/main.png')
                            or self._is_lobby_button_bright(t, 'bin/pic/mainstate.png')
                        )
                    ):
                        return True
                    if not on_gacha_screen and self._is_lobby_button_bright(t, 'bin/pic/mainstate.png'):
                        return True

                if gacha_rolled:
                    if self._click_tutorial_popups(t, sleep=0.5):
                        bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                        continue
                    if self._exit_tutorial_gacha_to_lobby(t, sleep=0.5):
                        bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                        continue

                if self._run_tutorial_myteam_step(t, click_save=True, sleep=0.5):
                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                    continue

                if self._click_tutorial_gacha_button(t, sleep=0.5):
                    gacha_rolled = True
                elif not self._click_tutorial_popups(t, sleep=0.5):
                    self._click_bright_lobby_gacha(t, sleep=0.5)

                if gacha_rolled and self._find_bright_button(t, 'bin/pic/onemore.png'):
                    if not self._exit_tutorial_gacha_to_lobby(t, sleep=0.5):
                        t.click('bin/pic/cancel.png', sleep=0.5)
                        if self._is_lobby_button_bright(t, 'bin/pic/V.png'):
                            t.click('bin/pic/V.png', sleep=0.5)
                        t.click('bin/pic/home.png', sleep=0.5)
                bot_sleep(DELAY_BOT, reason="DELAY_BOT")
            except Exception as e:
                print(f"[BOT {bot_num}] Error: {str(e)}")
                globals()[f'sw_emu{bot_num}'] = False
                return None
        return False

    def _run_tutorial_stage7(self, t, dv, bot_num, stage_loop):
        """Finish remaining tutorial Gacha/MyTeam/Lobby steps until MAIN STAGE is unlocked and bright."""
        lv3_found = False
        gacha_rolled = False
        count_loop = 0
        while count_loop < stage_loop and globals().get(f'sw_emu{bot_num}', False):
            count_loop += 1
            try:
                t.snap()
                if t.found('bin/pic/lv3.png'):
                    lv3_found = True
                if self._is_lobby_button_bright(t, 'bin/pic/mainstate.png'):
                    return True, lv3_found
                if (gacha_rolled or self._find_bright_tutorial_gacha_button(t) is None) and self._exit_tutorial_gacha_to_lobby(t, sleep=1):
                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                    continue
                if self._click_tutorial_gacha_button(t, sleep=1):
                    gacha_rolled = True
                if t.found('bin/pic/mainstate.png') and not self._is_lobby_button_bright(t, 'bin/pic/mainstate.png'):
                    self._run_tutorial_lobby_step(t)
                self._click_tutorial_popups(t, sleep=1)
                self._run_tutorial_myteam_step(t, click_save=True, sleep=1)
                self._click_bright_any(t, 'bin/pic/X.png', sleep=1)
                if t.found('bin/pic/lv3.png'):
                    lv3_found = True
                if self._is_lobby_button_bright(t, 'bin/pic/mainstate.png'):
                    return True, lv3_found
                bot_sleep(DELAY_BOT, reason="DELAY_BOT")
            except Exception as e:
                print(f"[BOT {bot_num}] Error: {str(e)}")
                globals()[f'sw_emu{bot_num}'] = False
                return None, lv3_found
        return False, lv3_found

    def _run_tutorial_lobby_step(self, t):
        """Click unlocked MAIN STAGE or advance any active lobby tutorial spotlight (e.g. GACHA)."""
        if self._is_lobby_button_bright(t, 'bin/pic/mainstate.png'):
            return t.click('bin/pic/mainstate.png')
        if t.found('bin/pic/mainstate.png'):
            if self._is_lobby_button_bright(t, 'bin/pic/myteam.png'):
                return t.click('bin/pic/myteam.png')
            return self._click_bright_lobby_gacha(t)
        return False

    def login_loop(self, t, dv, bot_num, max_loop=100):
        """รัน login flow คืน True=สำเร็จ, False=timeout, 'restart'=auth fail
        
            login_lrg = self.login_loop(t, dv, bot_num, max_loop=100)
            if login_lrg == 'restart' or login_lrg is False:
                self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))
                if login_lrg == 'restart':
                    _notify(f"❌ BOT {bot_num}: Login ล้มเหลว → {os.path.basename(next_file)}")
                self.autostart2(devicsX, bot_num)  # ใช้ self เดิม
                continue
        
        """
        count_loop = 0
        while count_loop < max_loop and globals().get(f'sw_emu{bot_num}', False):
            count_loop += 1
            try:
                t.snap()

                focus = dv.get_window_focus()
                if "Launcher" in focus or "launcher" in focus:
                    dv.shell("am start -n com.linecorp.LGRGS/.LineRangersAdr")

                if t.found('bin/pic/sale.png'):dv.shell("am force-stop com.linecorp.LGRGS")
                # LINE Game terms
                self._handle_linegame_terms(t, dv)
                t.found_tap('bin/pic/apple_th2.png', 892,482, sleep=0.6)
                t.found_tap('bin/pic/apple_th3.png', 478,406, sleep=0.6)
                if t.found_tap('bin/pic/apple_th5.png', 583,216, sleep=0.6):
                    t.tap(474, 423, sleep=0.6)
                t.found_tap('bin/pic/apple.png', 892,482, sleep=0.6)
                t.click('bin/pic/check.png')
                if t.found('bin/pic/apple_th4.png'):
                    print(f"{Fore.RED}BOT {bot_num}: Found Error files cant connect...{Style.RESET_ALL}")
                    return 'restart'
                if t.found('bin/pic/authfail.png'):
                    print(f"{Fore.RED}BOT {bot_num}: Found Error files cant connect...{Style.RESET_ALL}")
                    return 'restart'
                
                t.click("bin/pic/DSTD.png")
                t.click("bin/pic/X.png")
                t.click("bin/pic/DSTD.png")
                t.click("bin/pic/X.png")
                t.click("bin/pic/DSTD.png")
                t.click("bin/pic/X.png")
                t.click("bin/pic/DSTD.png")
                t.click("bin/pic/X.png")

                t.found_tap('bin/pic/leonard.png', 871,495, sleep=0.6)
                t.found_tap('bin/pic/leonard2.png', 871,495, sleep=0.6)
                if t.click('bin/pic/special_stage.png',sleep=2): dv.shell("input keyevent KEYCODE_BACK")
                if t.found('bin/pic/special_stage1.png'): dv.shell("input keyevent KEYCODE_BACK")
                if t.found('bin/pic/special_stage2.png'): dv.shell("input keyevent KEYCODE_BACK")
                if t.found('bin/pic/mainstate.png'):
                    return True # เจอ mainstate → login สำเร็จ
                t.click("bin/pic/ok1.png")
                t.click("bin/pic/close_adv.png")

                t.click("bin/pic/DSTD.png")
                t.click("bin/pic/X.png")
                t.click("bin/pic/DSTD.png")
                t.click("bin/pic/X.png")
                t.click("bin/pic/DSTD.png")
                t.click("bin/pic/X.png")
                t.click("bin/pic/DSTD.png")
                t.click("bin/pic/X.png")

                if t.found('bin/pic/setnickname.png'):t.click('bin/pic/setnicknameok.png')
                if t.found('bin/pic/setnickname2.png'):t.click('bin/pic/setnicknameok2.png')



                bot_sleep(DELAY_BOT, reason="DELAY_BOT")

            except Exception as e:
                print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                bot_sleep(1)
                continue
        return False  # timeout

    def take_item_gbox(self, t, dv, bot_num, max_loop=100):
        """
            รัน login flow คืน True=สำเร็จ, False=timeout, 'restart'=auth fail
        
            box_main = self.take_item_gbox(t, dv, bot_num, max_loop=100)
            if not box_main:
                self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))
                self.autostart2(devicsX, bot_num)
                continue
        
        """     
        # Stage 3/1: รับของ
        set_stage('Stage 3/1: รับของ')
        count_loop = 0
        while count_loop < max_loop and globals().get(f'sw_emu{bot_num}', False):
            count_loop += 1
            try:
                t.snap()
                if t.found_any('bin/pic/gbox3.png', 'bin/pic/gbox4.png', 'bin/pic/gbox5.png'):
                    break

                t.found_tap("bin/pic/NP.png",838,38)
                t.found_tap("bin/pic/CP.png",838,38)

                t.click('bin/pic/gbox.png',  sleep=0.5)
                t.click('bin/pic/gbox1.png', sleep=0.5)
                t.found_tap('bin/pic/gbox2.png', 549, 356)

                bot_sleep(DELAY_BOT, reason="DELAY_BOT")

            except Exception as e:
                print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                bot_sleep(1)
                continue

        if count_loop >= max_loop:
            return False

        # Stage 3/2: ไป mainstate
        set_stage('Stage 3/2: ไป mainstate')
        count_loop = 0
        while count_loop < max_loop and globals().get(f'sw_emu{bot_num}', False):
            count_loop += 1
            try:
                t.snap()
                if t.found('bin/pic/mainstate.png'):
                    break

                t.found_tap('bin/pic/gbox3.png', 475, 360)
                t.found_tap('bin/pic/gbox4.png', 475, 360)
                t.found_tap('bin/pic/gbox6.png', 803,  35)

                bot_sleep(DELAY_BOT, reason="DELAY_BOT")

            except Exception as e:
                print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                bot_sleep(1)
                continue

        if count_loop >= max_loop:
            return False

        return True

    def autostart2(self, devicsX, bot_num):

        client = AdbClient()
        dv = track_device(client.device(devicsX))
        if not dv:
            return

        t = tooladb(dv, bot_num=bot_num)
        #mainloop

        while globals().get(f'sw_emu{bot_num}', False):
            self._rotate_proxy_step(devicsX, bot_num, reason="reroll")
            dv.shell("am force-stop com.linecorp.LGRGS")
            bot_sleep(0.5)
            dv.shell("su -c 'rm -r /data/data/com.linecorp.LGRGS/shared_prefs'")
            bot_sleep(0.5)

            count_loop = 0
            while count_loop < 80 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    found_icon  = t.found("bin/pic/icongame.png",threshold=0.75)
                    found_apple = t.found('bin/pic/apple.png')

                    if found_icon:
                        dv.shell("am start -n com.linecorp.LGRGS/.LineRangersAdr")
                    if found_apple:
                        dv.shell("am force-stop com.linecorp.LGRGS")
                        return

                    if not found_icon and not found_apple:
                        bot_sleep(DELAY_BOT, reason="DELAY_BOT")

                except Exception as e:
                    print(f"Loop Error: {e}")
                    bot_sleep(1)
            if count_loop >= 80:
                continue
            dv.shell("am force-stop com.linecorp.LGRGS")

    def login_to_main(self, devicsX, bot_num):
        client = AdbClient()
        dv = track_device(client.device(devicsX))
        if not dv:
            return

        # self.autostart2(devicsX, bot_num)
        t = tooladb(dv, bot_num=bot_num)

        # Stage 1: # ย้ายไฟล์จาก backup 
        set_stage('Stage 1:  ย้ายไฟล์จาก backup')
        stop_program = 0
        while globals().get(f'sw_emu{bot_num}', False):
            process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
            os.makedirs(process_dir, exist_ok=True)

            if _is_reboot_pending(devicsX):
                _execute_pending_reboot(devicsX)
                try:
                    _adb = AdbClient()
                    dv = track_device(_adb.device(devicsX))
                    t = tooladb(dv, bot_num=bot_num)
                except Exception as e:
                    print(f"[BOT {bot_num}] reconnect failed: {e}")
                    continue

            dv.shell("am force-stop com.linecorp.LGRGS")
            bot_sleep(1)

            restart = False
            process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
            login_fail_dir = os.path.join(OUTPUT_DIR, "login_fail")
            os.makedirs(login_fail_dir, exist_ok=True)

            next_file, stop_program, do_continue, do_return = self._setup_next_file(
                dv, devicsX, bot_num, stop_program, process_dir
            )
            if do_return:
                return "READY_DONE"
            if do_continue:
                continue

            # Stage 2: เปิดเกมจนเจอ guest login
            set_stage('Stage 2: เปิดเกมจนเจอ guest login')
            login_success = False
            count_loop = 0
            while count_loop < 150 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found("bin/pic/sale.png"):dv.shell("am force-stop com.linecorp.LGRGS")
                    self._handle_linegame_terms(t, dv)
                    if t.found("bin/pic/apple_th2.png"):
                        t.tap(892,482)
                    if t.found("bin/pic/apple_th3.png"):
                        t.tap(478,406)
                    if t.found("bin/pic/apple_th5.png"):
                        t.tap(583,216)
                        bot_sleep(1)
                        t.tap(474,423)
                    if t.found("bin/pic/apple.png"):
                        t.tap(892,482)
                    t.click("bin/pic/check.png")
                    if t.found("bin/pic/apple_th4.png"):
                        print(f"{Fore.RED}BOT {bot_num}: Found Error files cant connect...{Style.RESET_ALL}")
                        restart = True
                        break
                    if t.found("bin/pic/authfail.png"):
                        print(f"{Fore.RED}BOT {bot_num}: Found Error files cant connect...{Style.RESET_ALL}")
                        restart = True
                        break
                    if t.found("bin/pic/mainstate.png"):
                        login_success = True
                        target_dir = os.path.join(OUTPUT_DIR, "login_success")
                        self.safe_move_file(next_file, target_dir)
                        return
                    t.click_all_found('bin/pic/ok1.png', 'bin/pic/X.png', 'bin/pic/X.png','bin/pic/close_adv.png')
                    focus = dv.get_window_focus()
                    if "Launcher" in focus or "launcher" in focus:
                        dv.shell("am start -n com.linecorp.LGRGS/.LineRangersAdr")

                    t.click("bin/pic/check.png")
                    t.click("bin/pic/DSTD.png")
                    t.click("bin/pic/X.png")
                    t.click("bin/pic/DSTD.png")
                    t.click("bin/pic/X.png")
                    t.click("bin/pic/DSTD.png")
                    t.click("bin/pic/X.png")
                    t.click("bin/pic/DSTD.png")
                    t.click("bin/pic/X.png")

                    t.click("bin/pic/check.png")
                    t.click("bin/pic/DSTD.png")
                    t.click("bin/pic/X.png")
                    t.click("bin/pic/DSTD.png")
                    t.click("bin/pic/X.png")
                    t.click("bin/pic/DSTD.png")
                    t.click("bin/pic/X.png")
                    t.click("bin/pic/DSTD.png")
                    t.click("bin/pic/X.png")

                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue
            if count_loop >= 150:
                retry_dir = INPUT_DIR 
                self.safe_move_file(next_file, retry_dir)
                continue
            if restart:
                target_dir = os.path.join(OUTPUT_DIR, "login_fail")
                self.safe_move_file(next_file, target_dir) # ใช้ฟังก์ชันใหม่
                _notify(f"❌ BOT {bot_num}: Login ล้มเหลว → {os.path.basename(next_file)}")
                self.autostart2(devicsX, bot_num)
                continue

    def login_plays1(self, devicsX, bot_num):
        adbs = AdbClient()
        dv = track_device(adbs.device(devicsX))
        if not dv:
            return

        retry_play_thread = start_bot_watchdog(checkretry.check_retry_play, dv, name="BOT")
        t = tooladb(dv, bot_num=bot_num)
        stop_program = 0

        self.autostart2(devicsX, bot_num)
        while globals().get(f'sw_emu{bot_num}', False):
            process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
            os.makedirs(process_dir, exist_ok=True)

            if _is_reboot_pending(devicsX):
                _execute_pending_reboot(devicsX)
                try:
                    _adb = AdbClient()
                    dv = track_device(_adb.device(devicsX))
                    t = tooladb(dv, bot_num=bot_num)
                except Exception as e:
                    print(f"[BOT {bot_num}] reconnect failed: {e}")
                    continue

            dv.shell("am force-stop com.linecorp.LGRGS")
            bot_sleep(1)

            login_fail_dir = os.path.join(OUTPUT_DIR, "login_fail")
            os.makedirs(login_fail_dir, exist_ok=True)

            next_file, stop_program, do_continue, do_return = self._setup_next_file(
                dv, devicsX, bot_num, stop_program, process_dir
            )
            if do_return:
                return "READY_DONE"
            if do_continue:
                continue

            login_lrg = self.login_loop(t, dv, bot_num, max_loop=100)
            if login_lrg == 'restart' or login_lrg is False:
                self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))
                if login_lrg == 'restart':
                    _notify(f"❌ BOT {bot_num}: Login ล้มเหลว → {os.path.basename(next_file)}")
                self.autostart2(devicsX, bot_num)
                continue

            # Stage 4: รับของ
            set_stage('Stage 4: รับของ')
            count_loop = 0
            while count_loop < 150 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found('bin/pic/setnickname.png'):t.click('bin/pic/setnicknameok.png')
                    if t.found('bin/pic/setnickname2.png'):t.click('bin/pic/setnicknameok2.png')


                    if t.found('bin/pic/mainstate.png'):break

                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue
            if count_loop >= 150:
                continue

            # Stage 5: เข้าmain
            set_stage('Stage 5/1: เข้าmainเล่น')
            count_loop = 0
            speedx2=False
            while count_loop < 150 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found('bin/pic/win.png'):
                        break

                    t.click('bin/pic/save.png')
                    t.click('bin/pic/X.png')
                    t.click('bin/pic/mainstate.png')
                    t.click('bin/pic/1s.png')
                    t.click('bin/pic/1s2.png')

                    if not speedx2 :
                        t.click('bin/pic/x2speed.png')
                        speedx2 = True

                    t.click('bin/pic/1s1.png')
                    t.click('bin/pic/start.png', sleep=1)
                    t.click_any('bin/pic/ok1.png', 'bin/pic/ok2.png', 'bin/pic/ok3.png')
                    t.click('bin/pic/skip.png')
                    t.click('bin/pic/skip1.png')
                    t.click('bin/pic/oklevelup.png')
                    if t.found('bin/pic/playstage.png'):
                        t.tap(280, 471, sleep=0.5, refresh=False)
                        t.tap(377, 476, sleep=0.5, refresh=False)
                        t.tap(484, 476, sleep=0.5, refresh=False)
                        t.tap(582, 477, sleep=0.5, refresh=False)
                        t.tap(48, 43, sleep=0.5, refresh=False)
                        t.tap(153, 472)
                    t.found_tap('bin/pic/bonus_ok2.png',475, 468)
                    t.found_tap('bin/pic/bonus_ok2.png',475, 468)
                    t.found_tap('bin/pic/bonus_ok2.png',475, 468)
                    t.found_tap('bin/pic/bonus_ok2.png',475, 468)
                    t.found_tap('bin/pic/bonus_ok2.png',475, 468)
                    t.found_tap('bin/pic/bonus_ok2.png',475, 468)
                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue
            if count_loop >= 150:
                continue

            # Stage 5: เข้าmain
            set_stage('Stage 5/2: หาด่านเล่นซ้ำ')
            count_loop = 0
            while count_loop < 150 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found_any('bin/pic/1s1.png','bin/pic/1s2.png','bin/pic/1s1.png'):
                        break

                    t.click('bin/pic/win.png')

                    t.click('bin/pic/save.png')
                    t.click('bin/pic/X.png')
                    t.click('bin/pic/mainstate.png')
                    t.click('bin/pic/start.png', sleep=1)
                    t.click_any('bin/pic/ok1.png', 'bin/pic/ok2.png', 'bin/pic/ok3.png')
                    t.click('bin/pic/skip.png')
                    t.click('bin/pic/skip1.png')
                    t.click('bin/pic/oklevelup.png')
                    if t.found('bin/pic/playstage.png'):
                        t.tap(280, 471, sleep=0.5, refresh=False)
                        t.tap(377, 476, sleep=0.5, refresh=False)
                        t.tap(484, 476, sleep=0.5, refresh=False)
                        t.tap(582, 477, sleep=0.5, refresh=False)
                        t.tap(48, 43, sleep=0.5, refresh=False)
                        t.tap(153, 472)
                    t.found_tap('bin/pic/bonus_ok2.png',475, 468)
                    t.found_tap('bin/pic/bonus_ok2.png',475, 468)
                    t.found_tap('bin/pic/bonus_ok2.png',475, 468)
                    t.found_tap('bin/pic/bonus_ok2.png',475, 468)
                    t.found_tap('bin/pic/bonus_ok2.png',475, 468)
                    t.found_tap('bin/pic/bonus_ok2.png',475, 468)
                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue
            if count_loop >= 150:
                continue

            # Stage 5: เข้าmain
            set_stage('Stage 5/3: เล่นด่าน')
            count_loop = 0
            while count_loop < 150 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found('bin/pic/win.png'):
                        break

                    t.click('bin/pic/save.png')
                    t.click('bin/pic/X.png')
                    t.click('bin/pic/mainstate.png')
                    t.click('bin/pic/1s.png')
                    t.click('bin/pic/1s2.png')
                    t.click('bin/pic/1s1.png')
                    t.click('bin/pic/start.png', sleep=1)
                    t.click_any('bin/pic/ok1.png', 'bin/pic/ok2.png', 'bin/pic/ok3.png')
                    t.click('bin/pic/skip.png')
                    t.click('bin/pic/skip1.png')
                    t.click('bin/pic/oklevelup.png')
                    if t.found('bin/pic/playstage.png'):
                        t.tap(280, 471, sleep=0.5, refresh=False)
                        t.tap(377, 476, sleep=0.5, refresh=False)
                        t.tap(484, 476, sleep=0.5, refresh=False)
                        t.tap(582, 477, sleep=0.5, refresh=False)
                        t.tap(48, 43, sleep=0.5, refresh=False)
                        t.tap(153, 472)
                    t.found_tap('bin/pic/bonus_ok2.png',475, 468)
                    t.found_tap('bin/pic/bonus_ok2.png',475, 468)
                    t.found_tap('bin/pic/bonus_ok2.png',475, 468)
                    t.found_tap('bin/pic/bonus_ok2.png',475, 468)
                    t.found_tap('bin/pic/bonus_ok2.png',475, 468)
                    t.found_tap('bin/pic/bonus_ok2.png',475, 468)
                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue
            if count_loop >= 150:
                continue

            self._mark_play1s_success(next_file, bot_num)

    # ─── Check Gear & hero OCR ───

    def _check_hero_in_ocr(self, config, herowant, joined_text, short_src_strict,
                            all_detected_text, bot_num, open_logscan, success_log):
        """
        ตรวจ hero list จาก OCR result
        - มี +  → multi-condition เหมือนเดิม
        - ไม่มี + → ต้องเจอชื่อซ้ำ >= 3 ครั้งใน all_detected_text
        """
        # เตรียม token count จาก all_detected_text สำหรับเช็คความถี่
        all_tokens = re.findall(r"[a-z0-9]+", all_detected_text.lower())
        token_count = Counter(all_tokens)

        for i in range(1, herowant + 1):
            try:
                hero_entry = config.get('SETTINGS', f'name{i}', fallback='').strip()
                if not hero_entry:
                    continue

                if '=' in hero_entry:
                    conditions_part, result_name = hero_entry.split('=', 1)
                    conditions_part = conditions_part.strip()
                    result_name     = result_name.strip()

                    if '+' in conditions_part:
                        # ── โหมด multi-condition มี + → เหมือนเดิม ──────────
                        raw_conditions = re.split(r'\+', conditions_part)
                        raw_conditions = [c.strip() for c in raw_conditions if c.strip()]

                        all_ok  = True
                        details = []
                        for cond in raw_conditions:
                            neg    = cond.startswith('-')
                            kw     = cond[1:].lower() if neg else cond.lower()
                            fnd    = kw in joined_text
                            passed = (not fnd) if neg else fnd
                            details.append({'condition': cond, 'found': fnd,
                                            'passed': passed, 'type': 'NEG' if neg else 'POS'})
                            if not passed:
                                all_ok = False

                        if open_logscan and any(d['passed'] for d in details):
                            print(f"{Fore.CYAN}" + "-" * 50)
                            print(f"[BOT {bot_num}] Matching Details for '{result_name}':")
                            for d in sorted(details, key=lambda x: (not x['passed'], x['condition'])):
                                color = Fore.GREEN if d['passed'] else Fore.RED
                                print(f"{color}  {d['condition'].lstrip('-')}: "
                                    f"{'FOUND' if d['found'] else 'NOT FOUND'} "
                                    f"({'PASS' if d['passed'] else 'FAIL'}){Style.RESET_ALL}")
                            print(f"{Fore.CYAN}" + "_" * 50 + Style.RESET_ALL)

                        if all_ok:
                            if success_log or open_logscan:
                                print(f"{Fore.YELLOW}[BOT {bot_num}] Found Hero: {result_name} "
                                    f"(condition: {conditions_part}) | All Text: {all_detected_text}{Style.RESET_ALL}")
                            return result_name

                    else:
                        check_name = result_name.strip().lower()
                        check_tokens = re.findall(r"[a-z0-9]+", check_name)

                        if all(token_count.get(tok, 0) >= 3 for tok in check_tokens if tok):
                            if success_log or open_logscan:
                                print(f"{Fore.GREEN}[BOT {bot_num}] Found Hero: {result_name} "
                                    f"(freq>=3) | All Text: {all_detected_text}{Style.RESET_ALL}")
                            return result_name

                else:
                    check_name   = hero_entry.strip().lower()
                    check_tokens = re.findall(r"[a-z0-9]+", check_name)

                    if all(token_count.get(tok, 0) >= 3 for tok in check_tokens if tok):
                        if success_log or open_logscan:
                            print(f"{Fore.GREEN}[BOT {bot_num}] Found Hero: {hero_entry} "
                                f"(freq>=3) | All Text: {all_detected_text}{Style.RESET_ALL}")
                        return hero_entry

            except Exception as e:
                print(f"{Fore.RED}[BOT {bot_num}] Error scan Hero {i}: {e}{Style.RESET_ALL}")
                continue

        return None

    def _check_gear_in_ocr(self, config, gearwant, texts_only, bot_num, open_logscan, success_log):
        """
        ตรวจ gear list จาก OCR result (alltext array จาก ocr_multiple_versions_gear)
        - มี + หรือ - → multi-condition (split by + หรือ space)
            - POS keyword: ต้องเจอใน array → ไม่ต้องซ้ำ 3 ครั้ง
            - NEG keyword (-kw): ห้ามมีชื่อนั้นใน array
        - ไม่มี + - → ต้องเจอชื่อ/token ซ้ำ >= 3 ครั้งใน alltext array
        """
        all_detected_text = " | ".join(texts_only)
        all_tokens = re.findall(r"[a-z0-9]+", all_detected_text.lower())
        token_count = Counter(all_tokens)
        joined_text = " ".join([re.sub(r"[',:]", "", t.lower()) for t in texts_only])

        for i in range(1, gearwant + 1):
            try:
                gear_entry = config.get('SETTINGS', f'gear{i}', fallback='').strip()
                if not gear_entry:
                    continue

                if '=' in gear_entry:
                    conditions_part, result_name = gear_entry.split('=', 1)
                    conditions_part = conditions_part.strip()
                    result_name     = result_name.strip()

                    if '+' in conditions_part or re.search(r'(?<!\w)-', conditions_part):
                        # ── โหมด multi-condition มี + หรือ - ─────────────────────
                        # split by + หรือ whitespace (ทำให้รองรับ "bident+leonard -soji")
                        raw_conditions = [c.strip() for c in re.split(r'\+|\s+', conditions_part) if c.strip()]

                        all_ok  = True
                        details = []
                        for cond in raw_conditions:
                            neg    = cond.startswith('-')
                            kw     = cond[1:].lower().strip() if neg else cond.lower().strip()
                            fnd    = kw in joined_text
                            passed = (not fnd) if neg else fnd
                            details.append({'condition': cond, 'found': fnd,
                                            'passed': passed, 'type': 'NEG' if neg else 'POS'})
                            if not passed:
                                all_ok = False

                        if open_logscan and any(d['passed'] for d in details):
                            print(f"{Fore.CYAN}" + "-" * 50)
                            print(f"[BOT {bot_num}] Gear Matching Details for '{result_name}':")
                            for d in sorted(details, key=lambda x: (not x['passed'], x['condition'])):
                                color = Fore.GREEN if d['passed'] else Fore.RED
                                print(f"{color}  {d['condition'].lstrip('-')}: "
                                      f"{'FOUND' if d['found'] else 'NOT FOUND'} "
                                      f"({'PASS' if d['passed'] else 'FAIL'}){Style.RESET_ALL}")
                            print(f"{Fore.CYAN}" + "_" * 50 + Style.RESET_ALL)

                        if all_ok:
                            if success_log or open_logscan:
                                print(f"{Fore.YELLOW}[BOT {bot_num}] Found GEAR: {result_name} "
                                      f"(condition: {conditions_part}) | All Text: {all_detected_text}{Style.RESET_ALL}")
                            return result_name

                    else:
                        check_name   = result_name.strip().lower()
                        check_tokens = re.findall(r"[a-z0-9]+", check_name)

                        if all(token_count.get(tok, 0) >= 3 for tok in check_tokens if tok):
                            if success_log or open_logscan:
                                print(f"{Fore.GREEN}[BOT {bot_num}] Found GEAR: {result_name} "
                                      f"(freq>=3) | All Text: {all_detected_text}{Style.RESET_ALL}")
                            return result_name

                else:
                    check_name   = gear_entry.strip().lower()
                    check_tokens = re.findall(r"[a-z0-9]+", check_name)

                    if all(token_count.get(tok, 0) >= 3 for tok in check_tokens if tok):
                        if success_log or open_logscan:
                            print(f"{Fore.GREEN}[BOT {bot_num}] Found GEAR: {gear_entry} "
                                  f"(freq>=3) | All Text: {all_detected_text}{Style.RESET_ALL}")
                        return gear_entry

            except Exception as e:
                print(f"{Fore.RED}[BOT {bot_num}] Error scan GEAR {i}: {e}{Style.RESET_ALL}")
                continue

        return None

    def gacha_scan_loop(self, t, dv, bot_num, config,
                        count_random=None,
                        stop_on_first_hero=False
                        ):
        """
        รัน gacha + scan hero loop
        คืน (hero_names, success_images)
        
        # ไม่นับ ไม่หยุด (login_to_random, login_to_random_Mshop, login_random_7day)
        hero_names, imgs = self.gacha_scan_loop(t, dv, bot_num, config)

        # นับจำนวน (login_random_Count)
        hero_names, imgs = self.gacha_scan_loop(t, dv, bot_num, config, count_random=count_random)

        # นับ + หยุดเจอตัวแรก (login_random_count_oneRanger)
        hero_names, imgs = self.gacha_scan_loop(t, dv, bot_num, config, count_random=count_random, stop_on_first_hero=True)
        """

        herowant            = config.getint('SETTINGS', 'herowant')
        ScanName_or_ScanPic = config.getboolean('SETTINGS', 'ScanName0_or_ScanPic1', fallback=False)
        open_logscan        = config.getboolean('SETTINGS', 'log_scan', fallback=True)
        success_log         = config.getboolean('SETTINGS', 'log_succes', fallback=True)
        ruby_use            = config.getboolean('SETTINGS', 'ruby_use', fallback=True)
        max_ocr_attempts    = int(config.get('SETTINGS', 'max_loop', fallback=3))
        hero_names        = []
        success_images    = []
        hero_shot_counter = {}
        count_loop        = 0
        count_check       = 0
        onemore_ready     = False
        onehero_found     = False

        while count_loop < 140 and globals().get(f'sw_emu{bot_num}', False):
            count_loop += 1
            try:
                # ─── เช็ค stop condition ───────────────────────────────────────
                if count_random is not None and count_check >= count_random:
                    break
                if stop_on_first_hero and onehero_found:
                    break

                t.snap()
                t.found_tap('bin/pic/myteam2.png',28, 29,sleep=2)
                self._click_lobby_gacha(t)
                if t.click('bin/pic/cancel1.png'):
                    break
                t.snap()
                if not ruby_use and t.found('bin/pic/cancel3.png'):
                    break
                if t.found('bin/pic/cancel4.png'):
                    break

                t.click('bin/pic/Ngacha1.png')
                t.click('bin/pic/Ngacha2.png')

                if count_random is not None and count_check >= count_random:
                    break
                if stop_on_first_hero and onehero_found:
                    break

                if t.found_tap('bin/pic/gacha3.png', 550, 407, sleep=1.0):
                    onemore_ready = True
                if t.found_tap('bin/pic/gacha4.png', 550, 407, sleep=1.0):
                    onemore_ready = True
                if ruby_use and t.found_tap('bin/pic/gacha5.png', 550, 407):
                    onemore_ready = True

                t.snap()
                t.click('bin/pic/skip1.png',sleep=1)

                # ─── เช็ค stop condition หลัง skip ───────────────────────────
                if count_random is not None and count_check >= count_random:
                    break
                if stop_on_first_hero and onehero_found:
                    break

                t.snap()
                if onemore_ready and t.found('bin/pic/onemore.png'):
                    t.snap()
                    if t.found_tap('bin/pic/GMP.png', 478, 361):
                        t.snap()

                    hero_found = False

                    if ScanName_or_ScanPic:
                        found = scan_heroes_from_screen(t.img, threshold=0.8)
                        if found:
                            hero_found = True
                            if stop_on_first_hero:
                                onehero_found = True
                            hero_names.extend(found)
                            for _hn in found:
                                print(f"{Fore.GREEN}★ [FOUND HERO] {_hn}{Style.RESET_ALL}")
                                _increment_stats_json("heroes", _hn)
                            bot_sleep(1)

                        if hero_found:
                            img_path = self._save_hero_screenshot(t.img, hero_names[-1], bot_num, hero_shot_counter)
                            if img_path:
                                success_images.append(img_path)

                    else:
                        for ocr_attempts in range(1, max_ocr_attempts + 1):
                            adb_img = get_screenshot(dv)
                            x, y, w, h = 420, 161, 345, 66
                            cropped_bgr = adb_img[y:y+h, x:x+w]

                            detailed_results, _, best_name, filtered_names = ocr_multiple_versions(cropped_bgr)
                            if not filtered_names:
                                if open_logscan:
                                    print(f"{Fore.YELLOW}[BOT {bot_num}] OCR can't found (Times {ocr_attempts}){Style.RESET_ALL}")
                                bot_sleep(0.1)
                                continue

                            all_detected_text = " | ".join(filtered_names)
                            joined_text = " ".join(filtered_names).lower()

                            if open_logscan:
                                stable = filtered_names.count(best_name) if (best_name and filtered_names) else 0
                                print(f"{Fore.CYAN}[BOT {bot_num}] OCR #{ocr_attempts} BEST={best_name} STABLE={stable}{Style.RESET_ALL}")

                            hero_found = self._check_hero_in_ocr(
                                config, herowant, joined_text, [],
                                all_detected_text, bot_num, open_logscan, success_log
                            )
                            if hero_found:
                                hero_names.append(hero_found)
                                print(f"{Fore.GREEN}★ [FOUND HERO] {hero_found}{Style.RESET_ALL}")
                                _increment_stats_json("heroes", hero_found)
                                img_path = self._save_hero_screenshot(adb_img, hero_found, bot_num, hero_shot_counter)
                                if img_path:
                                    success_images.append(img_path)
                                if stop_on_first_hero:
                                    onehero_found = True
                                break

                            bot_sleep(0.1)

                        if not hero_found and open_logscan:
                            print(f"{Fore.YELLOW}[BOT {bot_num}] No hero found after {max_ocr_attempts} tries{Style.RESET_ALL}")

                    onemore_ready = False
                    count_check  += 1
                    print(f"[BOT {bot_num}] [DEBUG] count_check={count_check} / count_random={count_random}")

                # ─── onemore + ruby check ─────────────────────────────────────
                if count_random is not None and count_check >= count_random:
                    break
                if stop_on_first_hero and onehero_found:
                    break

                t.snap()
                t.click('bin/pic/onemore.png')
                if not ruby_use and t.found('bin/pic/ruby.png'):
                    t.tap(401, 404)
                    bot_sleep(1)
                    break
                bot_sleep(DELAY_BOT, reason="DELAY_BOT")
            except Exception as e:
                print(f"[BOT {bot_num}] Error: {str(e)}")
                globals()[f'sw_emu{bot_num}'] = False
                return [], []

        return hero_names, success_images

    def gear_scan_loop(self, t, dv, bot_num, config, max_loop=100, count_random=None, onemore_pic='bin/pic/onemore.png'):
            """
            รัน gear scan loop (OCR version) รวบรวม Logic ทั้ง Normal, Count, 200R
            คืนค่า (gear_names, success_images)
            """
            gear_names = []
            success_images = []
            count_loop = 0
            count_check = 1
            onemore_ready = False
            hero_found = False
            
            max_ocr_attempts = int(config.get('SETTINGS', 'max_loop', fallback=10))
            herowant = int(config.get('SETTINGS', 'gearwant', fallback=1))
            open_logscan = config.getboolean('SETTINGS', 'log_scan', fallback=True)
            success_log = config.getboolean('SETTINGS', 'log_succes', fallback=True)

            while count_loop < max_loop and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap() # แคปจอ 1 ครั้งใช้ได้ตลอดลูป
                    
                    if t.click('bin/pic/cancel1.png'):
                        break

                    t.click('bin/pic/skipgear.png', refresh=False)
                    t.click('bin/pic/gear2.png', refresh=False)
                    t.found_tap('bin/pic/gear3.png', 481, 362, refresh=False)
                    
                    if t.found_any('bin/pic/gear1.png', 'bin/pic/gear6.png'):
                        onemore_ready = True
                        t.tap(551, 401, sleep=0.5, refresh=False)

                    t.snap() # อัปเดตภาพหลังกดอนิเมชั่นต่างๆ

                    # 3. เช็คหน้า onemore และเริ่มกระบวนการ OCR
                    if onemore_ready and t.found(onemore_pic):
                        t.snap()
                        
                        t.found_tap('bin/pic/GMP.png', 478, 361)

                        t.snap()
                        ocr_attempts = 0
                        hero_found = False

                        while ocr_attempts < max_ocr_attempts:
                            ocr_attempts += 1
                            if ocr_attempts == 1:
                                bot_sleep(0.5)
                            t.snap()

                            # ครอปภาพและทำ OCR (x=191, y=334, w=247, h=64)
                            cropped_bgr = t.img[334:398, 191:438]
                            _, _, _, texts_only = ocr_multiple_versions_gear(cropped_bgr)

                            if not texts_only:
                                if open_logscan:
                                    print(f"{Fore.YELLOW}[BOT {bot_num}] OCR can't found (Times {ocr_attempts}){Style.RESET_ALL}")
                                bot_sleep(0.1)
                                continue

                            # แสดง log
                            all_detected_text = " | ".join(texts_only)
                            counter = Counter(texts_only)
                            most_common_text, count = counter.most_common(1)[0]
                            if open_logscan:
                                print(f"{Fore.CYAN}[BOT {bot_num}] Scan Times {ocr_attempts}: {all_detected_text} ({count} vote for '{most_common_text}'){Style.RESET_ALL}")

                            # ตรวจจับ Gear ตาม Config ด้วย _check_gear_in_ocr
                            found_name = self._check_gear_in_ocr(
                                config, herowant, texts_only, bot_num, open_logscan, success_log
                            )
                            if found_name:
                                hero_found = True
                                gear_names.append(found_name)
                                print(f"{Fore.GREEN}★ [FOUND GEAR] {found_name}{Style.RESET_ALL}")
                                _increment_stats_json("gears", found_name)

                            # หากเจอ Gear ที่ต้องการ เซฟรูปแล้ว Break ลูป OCR
                            if hero_found:
                                try:
                                    os.makedirs('bin/logs', exist_ok=True)
                                    last_hero = gear_names[-1] if gear_names else "Unknown"
                                    temp_img_path = f"bin/logs/bot_{bot_num}_hero_{last_hero}.png"
                                    cv2.imwrite(temp_img_path, t.img)
                                    success_images.append(temp_img_path)
                                except Exception as e:
                                    print(f"Error saving temp image: {e}")
                                
                                onemore_ready = False
                                break # ออกจาก while OCR_attempts
                                
                            bot_sleep(0.1)

                        if not hero_found:
                            onemore_ready = False
                            if open_logscan:
                                print(f"{Fore.YELLOW}[BOT {bot_num}] No Found Gear before Try {max_ocr_attempts} Times.{Style.RESET_ALL}")
                        else:
                            break 

                    t.snap()
                    if not onemore_ready and not hero_found and t.found(onemore_pic):
                        if count_random is not None and count_check >= count_random:
                            break # ถ้าครบโควต้าให้หยุดหมุน
                            
                        if t.click(onemore_pic):
                            count_check += 1
                            bot_sleep(0.5)
                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] gear_scan_loop Error: {str(e)}")
                    globals()[f'sw_emu{bot_num}'] = False
                    return [], []

            return gear_names, success_images

    def bot_gen2(self, devicsX, bot_num):
        client = AdbClient()
        dv = track_device(client.device(devicsX))
        if not dv:
            return

        retry_play_thread = start_bot_watchdog(checkretry.check_retry_play_REID, dv, name="BOT_REID")
        print(f"BOT {bot_num} STARTING FASTMODE ...")
        t = tooladb(dv, bot_num=bot_num)

        _init_cfg = _read_config_cached()
        stage_loop = max(100, _init_cfg.getint('SETTINGS', 'stage_loop', fallback=100))

        while globals().get(f'sw_emu{bot_num}', False):
            start_time = time.time()

            if _is_reboot_pending(devicsX):
                _execute_pending_reboot(devicsX)
                try:
                    _adb = AdbClient()
                    dv = track_device(_adb.device(devicsX))
                    t = tooladb(dv, bot_num=bot_num)
                except Exception as e:
                    print(f"[BOT {bot_num}] reconnect failed: {e}")
                    continue

            config = _read_config_cached()

            set_stage('Stage 1: เตรียมเกม')
            print(f"BOT {bot_num}|Stage 1: เตรียมเกม")
            self._rotate_proxy_step(devicsX, bot_num, reason="reroll")
            dv.shell("am force-stop com.android.browser")
            dv.shell("pm clear com.android.browser")
            dv.shell("am force-stop com.linecorp.LGRGS")
            bot_sleep(1)
            dv.shell("su -c 'rm -r /data/data/com.linecorp.LGRGS/shared_prefs'")
            bot_sleep(2)
            
            set_stage('Stage 2: เปิดเกมจนเจอ guest login')
            print(f"BOT {bot_num}|Stage 2: เปิดเกมจนเจอ guest login")
            count_loop = 0
            restart = False
            while count_loop < stage_loop and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found('bin/pic/Glogin.png'):
                        break
                    if t.found("bin/pic/icongame.png",threshold=0.75):
                        dv.shell("am start -n com.linecorp.LGRGS/.LineRangersAdr")
                        bot_sleep(0.5)
                        t.snap()
                    if t.found('bin/pic/Glogin.png'):
                        break
                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Error: {str(e)}")
                    globals()[f'sw_emu{bot_num}'] = False
                    return
            if count_loop >= stage_loop:
                continue
            if restart:
                dv.shell("am force-stop com.linecorp.LGRGS")
                continue

            set_stage('Stage 3: ล็อกอินเกม')
            print(f"BOT {bot_num}|Stage 3: ล็อกอินเกม")
            count_loop = 0
            while count_loop < stage_loop and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found('bin/pic/SNn.png'):
                        break
                    self._handle_linegame_terms(t, dv)
                    if t.found_any('bin/pic/Mterm.png', 'bin/pic/Mterm1.png', 'bin/pic/Mterm2.png', 'bin/pic/Mterm3.png', 'bin/pic/Mterm4.png'):
                        restart = True
                        break
                    t.click('bin/pic/Glogin.png')
                    t.click('bin/pic/login.png')
                    t.click('bin/pic/oklogin.png')
                    t.click('bin/pic/ok1.png')
                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Error: {str(e)}")
                    globals()[f'sw_emu{bot_num}'] = False
                    return
            if count_loop >= stage_loop:
                continue
            if restart:
                dv.shell("am force-stop com.linecorp.LGRGS")
                continue

            set_stage('Stage 4: เล่นหน้าฝึกสอน')
            print(f"BOT {bot_num}|Stage 4: เล่นหน้าฝึกสอน")
            count_loop = 0
            while count_loop < stage_loop and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found('bin/pic/1s.png'):
                        break
                    t.click('bin/pic/mainstate.png')
                    self._handle_linegame_terms(t, dv, include_terms_trigger=True)
                    t.click_any('bin/pic/ok1.png', 'bin/pic/ok2.png', 'bin/pic/ok3.png')
                    if t.found('bin/pic/jessica_ok.png'):
                        t.tap(390, 436)
                    t.click('bin/pic/skip.png')
                    if t.found('bin/pic/playttl.png'):
                        t.tap(280, 471, sleep=0.5, refresh=False)
                        t.tap(377, 476, sleep=0.5, refresh=False)
                        t.tap(484, 476, sleep=0.5, refresh=False)
                        t.tap(582, 477, sleep=0.5, refresh=False)
                        t.tap(685, 480, sleep=0.5, refresh=False)
                        t.tap(809, 474, sleep=0.5, refresh=False)
                        t.tap(153, 472)
                    t.found_tap('bin/pic/bonus_ok2.png',475, 468)
                    t.found_tap('bin/pic/bonus_ok2.png',475, 468)
                    t.found_tap('bin/pic/bonus_ok2.png',475, 468)
                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Error: {str(e)}")
                    globals()[f'sw_emu{bot_num}'] = False
                    return
            if count_loop >= stage_loop:
                continue

            set_stage('Stage 5: ไปเล่นด่าน 1 จนถึงหน้ากาชา')
            print(f"BOT {bot_num}|Stage 5: ไปเล่นด่าน 1 จนถึงหน้ากาชา")
            count_loop = 0
            while count_loop < stage_loop and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if self._find_lobby_gacha(t, allow_mainstate_fallback=False):
                        break
                    t.click('bin/pic/mainstate.png')
                    t.click('bin/pic/1s.png')
                    t.click('bin/pic/1s1.png')
                    t.click('bin/pic/fireball.png')
                    t.click('bin/pic/start.png')
                    t.click('bin/pic/win.png')
                    t.click('bin/pic/SCB.png')
                    t.click_any('bin/pic/ok1.png', 'bin/pic/ok2.png', 'bin/pic/ok3.png')
                    if t.found('bin/pic/jessica_ok.png'):
                        t.tap(390, 436)
                    t.click('bin/pic/skip.png')
                    t.click('bin/pic/oklevelup.png')
                    if t.found('bin/pic/playstage.png'):
                        t.tap(280, 471, sleep=0.5, refresh=False)
                        t.tap(377, 476, sleep=0.5, refresh=False)
                        t.tap(484, 476, sleep=0.5, refresh=False)
                        t.tap(582, 477, sleep=0.5, refresh=False)
                        t.tap(48, 43, sleep=0.5, refresh=False)
                        t.tap(153, 472)
                    t.found_tap('bin/pic/bonus_ok2.png',475, 468)
                    t.found_tap('bin/pic/bonus_ok2.png',475, 468)
                    t.found_tap('bin/pic/bonus_ok2.png',475, 468)
                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Error: {str(e)}")
                    globals()[f'sw_emu{bot_num}'] = False
                    return
            if count_loop >= stage_loop:
                continue

            lv3_found = False
            set_stage('Stage 6: หน้ากาชา จนเจอ save')
            print(f"BOT {bot_num}|Stage 6: หน้ากาชา จนเจอ save")
            stage6_ok = self._run_tutorial_gacha_stage6(t, dv, bot_num, stage_loop)
            if stage6_ok is None:
                return
            if not stage6_ok:
                continue

            set_stage('Stage 7/1: โหลดทรัพยาการ')
            print(f"BOT {bot_num}|Stage 7/1: โหลดทรัพยาการ")
            stage7_ok, lv3_found = self._run_tutorial_stage7(t, dv, bot_num, stage_loop)
            if stage7_ok is None:
                return
            if not stage7_ok:
                continue

            set_stage('Stage 7/2: โหลดทรัพยาการ แล้วเล่นอีกรอบ win ออกเกม')
            print(f"BOT {bot_num}|Stage 7/2: โหลดทรัพยาการ แล้วเล่นอีกรอบ win ออกเกม")
            count_loop = 0
            while count_loop < stage_loop and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found('bin/pic/win.png'):
                        break
                    if t.found('bin/pic/apple.png'):
                        restart = True
                        break
                    t.click('bin/pic/save.png')
                    t.click('bin/pic/X.png')
                    self._click_tutorial_gacha_button(t)
                    self._exit_tutorial_gacha_to_lobby(t)
                    self._run_tutorial_lobby_step(t)
                    t.click('bin/pic/1s.png')
                    t.click('bin/pic/1s2.png')
                    t.click('bin/pic/1s1.png')
                    t.click('bin/pic/start.png', sleep=1)
                    self._click_tutorial_popups(t)
                    if t.found('bin/pic/playstage.png'):
                        t.tap(280, 471, sleep=0.5, refresh=False)
                        t.tap(377, 476, sleep=0.5, refresh=False)
                        t.tap(484, 476, sleep=0.5, refresh=False)
                        t.tap(582, 477, sleep=0.5, refresh=False)
                        t.tap(48, 43, sleep=0.5, refresh=False)
                        t.tap(153, 472)
                    t.found_tap('bin/pic/bonus_ok2.png',475, 468)
                    t.found_tap('bin/pic/bonus_ok2.png',475, 468)
                    t.found_tap('bin/pic/bonus_ok2.png',475, 468)
                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Error: {str(e)}")
                    globals()[f'sw_emu{bot_num}'] = False
                    return
            if count_loop >= stage_loop:
                continue

            if restart:
                dv.shell("am force-stop com.linecorp.LGRGS")
                continue

            set_stage('Stage 8: เข้าเกม จนเจอ mainstart')
            print(f"BOT {bot_num}|Stage 8: เข้าเกม จนเจอ mainstart")
            hero_found = False
            count_loop = 0
            while count_loop < stage_loop and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found('bin/pic/mainstate.png'):
                        hero_found = True
                        break
                    if t.found('bin/pic/apple.png'):
                        restart = True
                        break
                    if t.found('bin/pic/win.png'):
                        dv.shell("am force-stop com.linecorp.LGRGS")
                        bot_sleep(1)
                        t.snap()
                    t.click('bin/pic/Re2.png')
                    t.click('bin/pic/close_adv.png')
                    if t.found("bin/pic/icongame.png",threshold=0.75):
                        dv.shell("am start -n com.linecorp.LGRGS/.LineRangersAdr")
                        bot_sleep(0.5)
                        t.snap()
                    t.click('bin/pic/Re2.png')
                    t.click('bin/pic/X.png', sleep=1)
                    t.click('bin/pic/X.png', sleep=1)
                    t.click('bin/pic/ok1.png')
                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Error in Stage 8: {str(e)}")
                    bot_sleep(1)
            if count_loop >= stage_loop:
                continue
            if restart:
                dv.shell("am force-stop com.linecorp.LGRGS")
                continue

            # helper สำหรับ clipboard section (ใช้ซ้ำทั้ง hero_found และ else)
            def _save_account():
                captured_game_name = None
                while globals().get(f'sw_emu{bot_num}', False):
                    try:
                        t.snap()
                        if t.found('bin/pic/z1.png'):
                            break
                        t.click('bin/pic/ok1.png')
                        if t.found('bin/pic/myteam2.png'):
                            t.tap(35, 27)
                        t.click('bin/pic/settings.png')
                        t.click('bin/pic/settings2.png')
                        p = t.pos('bin/pic/settings3.png')
                        if p:
                            with clipboard_lock:
                                try: pyperclip.copy("")
                                except: pass
                                dv.shell(f"input tap {p[0]} {p[1]}")
                                bot_sleep(0.5)
                                t.snap()
                                for _ in range(10):
                                    bot_sleep(0.2)
                                    temp_text = pyperclip.paste().strip()
                                    if temp_text:
                                        captured_game_name = temp_text
                                        break
                            if captured_game_name:
                                break
                            else:
                                bot_sleep(1)
                                continue
                        if t.found('bin/pic/end1.png'):
                            t.tap(476, 359, sleep=1.5)

                        bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                    except Exception as e:
                        print(f"[BOT] Error: {str(e)}")
                        bot_sleep(1)
                return captured_game_name

            game_name = _save_account()
            backup_path = self._export_generated_account(
                devicsX, bot_num, os.path.join(OUTPUT_DIR, "GenIDv1"), game_name)
            if backup_path is None:
                return "BACKUP_FAILED"

            end_time = time.time()
            elapsed_time = end_time - start_time
            minutes = int(elapsed_time // 60)
            seconds = int(elapsed_time % 60)
            print(f"{bot_num}BOT Time : {minutes} minutes {seconds} seconds")

    def bot_re_gen(self, devicsX, bot_num):
        client = AdbClient()
        dv = track_device(client.device(devicsX))
        if not dv:
            return

        # สร้าง Thread สำหรับตรวจสอบ Retry/Play
        retry_play_thread = start_bot_watchdog(checkretry.check_retry_play_REID, dv, name="BOT_REID")  # [PATCH] watchdog
        t = tooladb(dv, bot_num=bot_num)
        #mainloop

        _init_cfg = _read_config_cached()
        stage_loop = max(100, _init_cfg.getint('SETTINGS', 'stage_loop', fallback=100))

        while globals().get(f'sw_emu{bot_num}', False):
            

            if _is_reboot_pending(devicsX):
                _execute_pending_reboot(devicsX)
                try:
                    _adb = AdbClient()
                    dv = track_device(_adb.device(devicsX))
                    t = tooladb(dv, bot_num=bot_num)
                except Exception as e:
                    print(f"[BOT {bot_num}] reconnect failed: {e}")
                    continue

            
            start_time = time.time()

            config = _read_config_cached()
            gachaselect = config.getint('SETTINGS', 'gachaselect')
            herowant = config.getint('SETTINGS', 'herowant')
            ScanName_or_ScanPic = config.getboolean('SETTINGS', 'ScanName0_or_ScanPic1', fallback=False)
            
            hero_names = []  # เก็บชื่อ Hero ทั้งหมดที่พบ
            count_loop = 0
            max_ocr_attempts = int(config.get('SETTINGS', 'max_loop', fallback=40))
            open_logscan = config.getboolean('SETTINGS', 'log_scan', fallback=True)
            success_log = config.getboolean('SETTINGS', 'log_succes', fallback=True)
            ruby_use = config.getboolean('SETTINGS', 'ruby_use', fallback=True)

            #use_easyocr = config.getint('SETTINGS', 'upgradeOCR', fallback=0)

            ###########################################
            restart = False
            set_stage('Stage 1: เตรียมเกม')
            print(f"BOT {bot_num}|Stage 1: เตรียมเกม")
            self._rotate_proxy_step(devicsX, bot_num, reason="reroll")
            dv.shell("am force-stop com.android.browser")
            dv.shell("pm clear com.android.browser")
            dv.shell("am force-stop com.linecorp.LGRGS")
            bot_sleep(1)
            dv.shell("su -c 'rm -r /data/data/com.linecorp.LGRGS/shared_prefs'")
            bot_sleep(2)

            set_stage('Stage 2: เปิดเกมจนเจอ guest login')
            print(f"BOT {bot_num}|Stage 2: เปิดเกมจนเจอ guest login")
            count_loop = 0
            restart = False
            while count_loop < stage_loop and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found('bin/pic/Glogin.png'):
                        break
                    if t.found("bin/pic/icongame.png",threshold=0.75):
                        dv.shell("am start -n com.linecorp.LGRGS/.LineRangersAdr")
                        bot_sleep(0.5)
                        t.snap()
                    if t.found('bin/pic/Glogin.png'):
                        break
                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Error: {str(e)}")
                    globals()[f'sw_emu{bot_num}'] = False
                    return
            if count_loop >= stage_loop:
                continue
            if restart:
                dv.shell("am force-stop com.linecorp.LGRGS")
                continue

            set_stage('Stage 3: ล็อกอินเกม')
            print(f"BOT {bot_num}|Stage 3: ล็อกอินเกม")
            count_loop = 0
            while count_loop < stage_loop and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found('bin/pic/SNn.png'):
                        break
                    self._handle_linegame_terms(t, dv)
                    if t.found_any('bin/pic/Mterm.png', 'bin/pic/Mterm1.png', 'bin/pic/Mterm2.png', 'bin/pic/Mterm3.png', 'bin/pic/Mterm4.png'):
                        restart = True
                        break
                    t.click('bin/pic/Glogin.png')
                    t.click('bin/pic/login.png')
                    t.click('bin/pic/oklogin.png')
                    t.click('bin/pic/ok1.png')
                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Error: {str(e)}")
                    globals()[f'sw_emu{bot_num}'] = False
                    return
            if count_loop >= stage_loop:
                continue
            if restart:
                dv.shell("am force-stop com.linecorp.LGRGS")
                continue

            set_stage('Stage 4: เล่นหน้าฝึกสอน')
            print(f"BOT {bot_num}|Stage 4: เล่นหน้าฝึกสอน")
            count_loop = 0
            while count_loop < stage_loop and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found('bin/pic/1s.png'):
                        break

                    t.found_tap('bin/pic/bonus_ok2.png',475, 468)
                    t.found_tap('bin/pic/bonus_ok2.png',475, 468)
                    t.found_tap('bin/pic/bonus_ok2.png',475, 468)
                    t.click('bin/pic/mainstate.png')
                    self._handle_linegame_terms(t, dv, include_terms_trigger=True)
                    t.click_any('bin/pic/ok1.png', 'bin/pic/ok2.png', 'bin/pic/ok3.png')
                    if t.found('bin/pic/jessica_ok.png'):
                        t.tap(390, 436)
                    t.click('bin/pic/skip.png')
                    if t.found('bin/pic/playttl.png'):
                        t.tap(280, 471, sleep=0.5, refresh=False)
                        t.tap(377, 476, sleep=0.5, refresh=False)
                        t.tap(484, 476, sleep=0.5, refresh=False)
                        t.tap(582, 477, sleep=0.5, refresh=False)
                        t.tap(685, 480, sleep=0.5, refresh=False)
                        t.tap(809, 474, sleep=0.5, refresh=False)
                        t.tap(153, 472)
                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Error: {str(e)}")
                    globals()[f'sw_emu{bot_num}'] = False
                    return
            if count_loop >= stage_loop:
                continue

            set_stage('Stage 5: ไปเล่นด่าน 1 จนถึงหน้ากาชา')
            print(f"BOT {bot_num}|Stage 5: ไปเล่นด่าน 1 จนถึงหน้ากาชา")
            count_loop = 0
            while count_loop < stage_loop and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if self._find_lobby_gacha(t, allow_mainstate_fallback=False):
                        break
                    t.click('bin/pic/mainstate.png')
                    t.click('bin/pic/1s.png')
                    t.click('bin/pic/1s1.png')
                    t.click('bin/pic/fireball.png')
                    t.click('bin/pic/start.png')
                    t.click('bin/pic/win.png')
                    t.click('bin/pic/SCB.png')
                    t.click_any('bin/pic/ok1.png', 'bin/pic/ok2.png', 'bin/pic/ok3.png')
                    if t.found('bin/pic/jessica_ok.png'):
                        t.tap(390, 436)
                    t.click('bin/pic/skip.png')
                    t.found_tap('bin/pic/bonus_ok2.png',475, 468)
                    t.found_tap('bin/pic/bonus_ok2.png',475, 468)
                    t.found_tap('bin/pic/bonus_ok2.png',475, 468)
                    t.click('bin/pic/oklevelup.png')
                    if t.found('bin/pic/playstage.png'):
                        t.tap(280, 471, sleep=0.5, refresh=False)
                        t.tap(377, 476, sleep=0.5, refresh=False)
                        t.tap(484, 476, sleep=0.5, refresh=False)
                        t.tap(582, 477, sleep=0.5, refresh=False)
                        t.tap(48, 43, sleep=0.5, refresh=False)
                        t.tap(153, 472)
                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Error: {str(e)}")
                    globals()[f'sw_emu{bot_num}'] = False
                    return
            if count_loop >= stage_loop:
                continue

            lv3_found = False

            set_stage('Stage 6: หน้ากาชา จนเจอ save')
            print(f"BOT {bot_num}|Stage 6: หน้ากาชา จนเจอ save")
            stage6_ok = self._run_tutorial_gacha_stage6(t, dv, bot_num, stage_loop)
            if stage6_ok is None:
                return
            if not stage6_ok:
                continue

            set_stage('Stage 7: โหลดทรัพยาการ')
            print(f"BOT {bot_num}|Stage 7: โหลดทรัพยาการ")
            stage7_ok, lv3_found = self._run_tutorial_stage7(t, dv, bot_num, stage_loop)
            if stage7_ok is None:
                return
            if not stage7_ok:
                continue

            # Stage 7/2: โหลดทรัพยาการ แล้วเล่นอีกรอบ win ออกเกม
            set_stage('Stage 7/2: โหลดทรัพยาการ แล้วเล่นอีกรอบ win ออกเกม')
            print(f"BOT {bot_num}|Stage 7/2: โหลดทรัพยาการ แล้วเล่นอีกรอบ win ออกเกม")
            count_loop = 0
            while count_loop < stage_loop and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found('bin/pic/win.png'):
                        break
                    if t.found('bin/pic/apple.png'):
                        restart = True
                        break
                    t.click('bin/pic/save.png')
                    t.click('bin/pic/X.png')
                    self._click_tutorial_gacha_button(t)
                    self._exit_tutorial_gacha_to_lobby(t)
                    self._run_tutorial_lobby_step(t)
                    t.click('bin/pic/1s.png')
                    t.click('bin/pic/1s2.png')
                    t.click('bin/pic/1s1.png')
                    t.click('bin/pic/start.png', sleep=1)
                    self._click_tutorial_popups(t)
                    if t.found('bin/pic/playstage.png'):
                        t.tap(280, 471, sleep=0.5, refresh=False)
                        t.tap(377, 476, sleep=0.5, refresh=False)
                        t.tap(484, 476, sleep=0.5, refresh=False)
                        t.tap(582, 477, sleep=0.5, refresh=False)
                        t.tap(48, 43, sleep=0.5, refresh=False)
                        t.tap(153, 472)
                    t.found_tap('bin/pic/bonus_ok2.png',475, 468)
                    t.found_tap('bin/pic/bonus_ok2.png',475, 468)
                    t.found_tap('bin/pic/bonus_ok2.png',475, 468)
                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Error: {str(e)}")
                    globals()[f'sw_emu{bot_num}'] = False
                    return
            if count_loop >= stage_loop:
                continue

            if restart:
                dv.shell("am force-stop com.linecorp.LGRGS")
                continue

            set_stage('Stage 8: เข้าเกม จนเจอ mainstart')
            print(f"BOT {bot_num}|Stage 8: เข้าเกม จนเจอ mainstart")
            hero_found = False
            count_loop = 0
            while count_loop < stage_loop and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found('bin/pic/mainstate.png'):
                        hero_found = True
                        break
                    if t.found('bin/pic/apple.png'):
                        restart = True
                        break
                    if t.found('bin/pic/win.png'):
                        dv.shell("am force-stop com.linecorp.LGRGS")
                        bot_sleep(1)
                        t.snap()
                    t.click('bin/pic/Re2.png')
                    t.click('bin/pic/close_adv.png')
                    if t.found("bin/pic/icongame.png",threshold=0.75):
                        dv.shell("am start -n com.linecorp.LGRGS/.LineRangersAdr")
                        bot_sleep(0.5)
                        t.snap()
                    t.click('bin/pic/Re2.png')
                    t.click('bin/pic/X.png', sleep=1)
                    t.click('bin/pic/X.png', sleep=1)
                    t.click('bin/pic/ok1.png')
                    t.found_tap('bin/pic/bonus_ok2.png',475, 468)
                    t.found_tap('bin/pic/bonus_ok2.png',475, 468)
                    t.found_tap('bin/pic/bonus_ok2.png',475, 468)

                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Error in Stage 8: {str(e)}")
                    bot_sleep(1)
            if count_loop >= stage_loop:
                continue
            if restart:
                dv.shell("am force-stop com.linecorp.LGRGS")
                continue

            # Stage : 
            set_stage('Stage 9/1: 7days รับตั๋ว')
            print(f"BOT {bot_num}|Stage 9/1: 7days รับตั๋ว")
            count_loop = 0
            while count_loop < stage_loop and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    t.click('bin/pic/7days.png')
                    t.found_tap('bin/pic/7days1.png', 313, 441)
                    if t.found_tap('bin/pic/7days2.png', 839, 36) : break
                    t.click_all_found("bin/pic/ok1.png",'bin/pic/ok2.png','bin/pic/ok3.png')
                    t.found_tap('bin/pic/jessica_ok.png',390,436)
                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Error: {str(e)}")
                    globals()[f'sw_emu{bot_num}'] = False
                    return
            if count_loop >= stage_loop:
                continue  

            set_stage('Stage 9/2: 7days รับตั๋ว')
            print(f"BOT {bot_num}|Stage 9/2: 7days รับตั๋ว")
            count_loop = 0
            while count_loop < stage_loop and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found('bin/pic/acceptall.png'):break

                    t.found_tap('bin/pic/7days2.png',839,36)
                    t.found_tap('bin/pic/BE.png',813,37)
                    t.click("bin/pic/GB.png")
                    t.click_all_found("bin/pic/ok1.png",'bin/pic/ok2.png','bin/pic/ok3.png')
                    t.found_tap('bin/pic/jessica_ok.png',390,436)
                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Error: {str(e)}")
                    globals()[f'sw_emu{bot_num}'] = False
                    return
            if count_loop >= stage_loop:
                continue  

            set_stage('Stage 10/1: รับของ')
            print(f"BOT {bot_num}|Stage 10/1: รับของ")
            count_loop = 0
            while count_loop < stage_loop and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found_any('bin/pic/gbox3.png','bin/pic/gbox4.png','bin/pic/gbox5.png'):break

                    t.click('bin/pic/gbox.png')
                    t.click('bin/pic/gbox1.png')
                    t.found_tap('bin/pic/gbox2.png',549,356)
                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue
            if count_loop >= stage_loop:
                continue

            set_stage('Stage 10/2: ไป main')
            print(f"BOT {bot_num}|Stage 10/2: ไป main")
            count_loop = 0
            while count_loop < stage_loop and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()

                    if t.found('bin/pic/mainstate.png'):break

                    t.found_tap('bin/pic/gbox3.png',549,356)
                    t.found_tap('bin/pic/gbox4.png',549,356)
                    t.found_tap('bin/pic/gbox6.png',803,35)
                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue
            if count_loop >= stage_loop:
                continue

            set_stage('Stage 10/3: ไป หน้ากาชา')
            print(f"BOT {bot_num}|Stage 10/3: ไป หน้ากาชา")
            count_loop = 0
            while count_loop < stage_loop and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    t.click("bin/pic/okgem.png")
                    self._click_lobby_gacha(t)
                    t.found_tap('bin/pic/gbox3.png',475,360)
                    t.found_tap('bin/pic/gbox4.png',475,360)
                    t.found_tap('bin/pic/gbox6.png',803,35)
                    if t.found('bin/pic/gacha2.png'):break

                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue

            t.snap()
            t.click('bin/pic/okgem.png')

            set_stage('Stage 11/1: เลือกกาชา')
            print(f"BOT {bot_num}|Stage 11/1: เลือกกาชา")
            gacha_fixed = {1: (750,180), 2: (747,309), 3: (740,382)}
            if gachaselect in gacha_fixed:
                t.tap(*gacha_fixed[gachaselect])
            elif 4 <= gachaselect <= 7:
                count_loop = 0
                while count_loop < 60:
                    count_loop += 1
                    t.snap()
                    if t.click(f'bin/pic/gachaselect/gacha{gachaselect}.png'):
                        break
                    bot_sleep(1)
                    t.swipe(796,166,796,115,1000)
                    bot_sleep(1.5)

            set_stage('Stage 11/2: เริ่มสุ่มตัว')
            print(f"BOT {bot_num}|Stage 11/2: เริ่มสุ่มตัว")
            hero_names, success_images = self.gacha_scan_loop(t, dv, bot_num, config)

            set_stage('Stage 12: ตรวจสอบ')
            print(f"BOT {bot_num}|Stage 12: ตรวจสอบ ")
            while count_loop < 80 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found('bin/pic/url03.png'):
                        dv.shell("am force-stop com.android.browser")
                        bot_sleep(1)
                    
                    t.found_tap('bin/pic/cancel1.png', 406,355)
                    t.found_tap('bin/pic/ruby.png', 401,404)
                    t.found_tap('bin/pic/cancel3.png', 401,404)
                    t.found_tap('bin/pic/end1.png', 476,359)

                    t.click('bin/pic/V.png')
                    t.click('bin/pic/home.png')

                    if t.found('bin/pic/mainstate.png'):break
                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Error: {str(e)}")
                    globals()[f'sw_emu{bot_num}'] = False
                    return
            if count_loop >= 80:
                continue  

            set_stage('Stage 13: จบ Stageทำการเก็บไฟล์')
            print(f"BOT {bot_num}|Stage 13: จบ Stageทำการเก็บไฟล์")
            hero_name_str = "_".join(hero_names)

            if len(hero_names) > 0:
                captured_game_name = None

                while globals().get(f'sw_emu{bot_num}', False):
                    try:
                        adb_img = get_screenshot(dv)
                        
                        pos_adb = ImgSearchADB(adb_img, 'bin/pic/z1.png')
                        if len(pos_adb) > 0:
                            break

                        pos_adb = ImgSearchADB(adb_img, 'bin/pic/ok1.png')
                        if len(pos_adb) > 0:
                            dv.shell(f"input tap {pos_adb[0][0]} {pos_adb[0][1]}")
                            bot_sleep(0.5)
                            adb_img = get_screenshot(dv)  # ถ่ายภาพใหม่หลัง action
                        pos_adb = ImgSearchADB(adb_img, 'bin/pic/myteam2.png')
                        if len(pos_adb) > 0:
                            dv.shell("input tap 35 27")
                            bot_sleep(0.5)
                            adb_img = get_screenshot(dv)  # ถ่ายภาพใหม่หลัง action
                        pos_adb = ImgSearchADB(adb_img, 'bin/pic/settings.png')
                        if len(pos_adb) > 0:
                            dv.shell(f"input tap {pos_adb[0][0]} {pos_adb[0][1]}")
                            bot_sleep(0.5)
                            adb_img = get_screenshot(dv)  # ถ่ายภาพใหม่หลัง action
                        pos_adb = ImgSearchADB(adb_img, 'bin/pic/settings2.png')
                        if len(pos_adb) > 0:
                            dv.shell(f"input tap {pos_adb[0][0]} {pos_adb[0][1]}")
                            bot_sleep(0.5)
                            adb_img = get_screenshot(dv)  # ถ่ายภาพใหม่หลัง action
                        pos_adb = ImgSearchADB(adb_img, 'bin/pic/settings3.png') #ตรงนี้คือคัดลอกแล้ว
                        if len(pos_adb) > 0:
                            with clipboard_lock:
                                try: pyperclip.copy("") 
                                except: pass
                                
                                # 2. กดปุ่ม Copy ใน Emulator
                                dv.shell(f"input tap {pos_adb[0][0]} {pos_adb[0][1]}")
                                
                                bot_sleep(0.5)  # รอหน้าจอ animate หลัง action
                                adb_img = get_screenshot(dv)  # ถ่ายภาพใหม่หลัง action
                                for _ in range(10): 
                                    bot_sleep(0.2)
                                    temp_text = pyperclip.paste().strip()
                                    if temp_text:
                                        captured_game_name = temp_text # เก็บค่าใส่ตัวแปรไว้
                                        break
                            
                            
                            if captured_game_name:
                                #print(f"BOT {bot_num}: Got Name -> {captured_game_name}")
                                break # ได้ชื่อแล้ว ออกจาก Loop หาภาพได้เลย
                            else:
                                #print(f"BOT {bot_num}: Copy failed (empty), retrying...")
                                bot_sleep(1)
                                continue # ถ้ายังไม่ได้ชื่อ ให้วนลูปไปกดใหม่
                        
                        pos_adb = ImgSearchADB(adb_img, 'bin/pic/end1.png')
                        if len(pos_adb) > 0:
                            dv.shell("input tap 476 359")
                            bot_sleep(1.5)

                            bot_sleep(0.5)  # รอหน้าจอ animate หลัง action
                            adb_img = get_screenshot(dv)  # ถ่ายภาพใหม่หลัง action
                        bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                    except Exception as e:
                        print(f"[BOT] Error: {str(e)}")
                        bot_sleep(1)

                game_name = captured_game_name
                backup_path = self._export_generated_account(
                    devicsX, bot_num, os.path.join(OUTPUT_DIR, "backup"), game_name, hero_name_str)
                if backup_path is None:
                    return "BACKUP_FAILED"
            else:
                captured_game_name = None

                while globals().get(f'sw_emu{bot_num}', False):
                    try:
                        adb_img = get_screenshot(dv)
                        
                        pos_adb = ImgSearchADB(adb_img, 'bin/pic/z1.png')
                        if len(pos_adb) > 0:
                            break

                        pos_adb = ImgSearchADB(adb_img, 'bin/pic/ok1.png')
                        if len(pos_adb) > 0:
                            dv.shell(f"input tap {pos_adb[0][0]} {pos_adb[0][1]}")
                            bot_sleep(0.5)
                            adb_img = get_screenshot(dv)  # ถ่ายภาพใหม่หลัง action
                        pos_adb = ImgSearchADB(adb_img, 'bin/pic/myteam2.png')
                        if len(pos_adb) > 0:
                            dv.shell("input tap 35 27")
                            bot_sleep(0.5)
                            adb_img = get_screenshot(dv)  # ถ่ายภาพใหม่หลัง action
                        pos_adb = ImgSearchADB(adb_img, 'bin/pic/settings.png')
                        if len(pos_adb) > 0:
                            dv.shell(f"input tap {pos_adb[0][0]} {pos_adb[0][1]}")
                            bot_sleep(0.5)
                            adb_img = get_screenshot(dv)  # ถ่ายภาพใหม่หลัง action
                        pos_adb = ImgSearchADB(adb_img, 'bin/pic/settings2.png')
                        if len(pos_adb) > 0:
                            dv.shell(f"input tap {pos_adb[0][0]} {pos_adb[0][1]}")
                            bot_sleep(0.5)
                            adb_img = get_screenshot(dv)  # ถ่ายภาพใหม่หลัง action
                        pos_adb = ImgSearchADB(adb_img, 'bin/pic/settings3.png') #ตรงนี้คือคัดลอกแล้ว
                        if len(pos_adb) > 0:
                            with clipboard_lock:
                                try: pyperclip.copy("") 
                                except: pass
                                
                                # 2. กดปุ่ม Copy ใน Emulator
                                dv.shell(f"input tap {pos_adb[0][0]} {pos_adb[0][1]}")
                                
                                bot_sleep(0.5)  # รอหน้าจอ animate หลัง action
                                adb_img = get_screenshot(dv)  # ถ่ายภาพใหม่หลัง action
                                for _ in range(10): 
                                    bot_sleep(0.2)
                                    temp_text = pyperclip.paste().strip()
                                    if temp_text:
                                        captured_game_name = temp_text # เก็บค่าใส่ตัวแปรไว้
                                        break
                            
                            
                            if captured_game_name:
                                #print(f"BOT {bot_num}: Got Name -> {captured_game_name}")
                                break # ได้ชื่อแล้ว ออกจาก Loop หาภาพได้เลย
                            else:
                                #print(f"BOT {bot_num}: Copy failed (empty), retrying...")
                                bot_sleep(1)
                                continue # ถ้ายังไม่ได้ชื่อ ให้วนลูปไปกดใหม่
                        
                        pos_adb = ImgSearchADB(adb_img, 'bin/pic/end1.png')
                        if len(pos_adb) > 0:
                            dv.shell("input tap 476 359")
                            bot_sleep(1.5)

                            bot_sleep(0.5)  # รอหน้าจอ animate หลัง action
                            adb_img = get_screenshot(dv)  # ถ่ายภาพใหม่หลัง action
                        bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                    except Exception as e:
                        print(f"[BOT] Error: {str(e)}")
                        bot_sleep(1)

                game_name = captured_game_name
                backup_path = self._export_generated_account(
                    devicsX, bot_num, os.path.join(OUTPUT_DIR, "GenIDv2"), game_name)
                if backup_path is None:
                    return "BACKUP_FAILED"

            webhook_url = config.get('link', 'discord_webhook', fallback='0').strip()
            
            if webhook_url != '0' and webhook_url != '' and len(hero_names) > 0:
                try:
                    hero_found_list = " , ".join(hero_names)

                    final_filename = os.path.basename(backup_path)

                    header_msg = (
                        f"🏆 **[BOT {bot_num}] MISSION COMPLETE!**\n"
                        f"👤 **Hero Found:** `{hero_found_list}`\n"
                        f"📂 **FileName:** `{final_filename}`\n"
                        f"📱 **Device:** `{devicsX}`"
                    )

                    first_img = success_images[0] if success_images else None
                    send_discord_webhook(webhook_url, header_msg, first_img)

                    if len(success_images) > 1:
                        for extra_img in success_images[1:]:
                            hero_label = extra_img.split('_')[-1].replace('.png', '')
                            send_discord_webhook(webhook_url, f"🖼️ ExtraShot [BOT {bot_num}]: `{hero_label}`", extra_img)
                    
                    for img in success_images:
                        if os.path.exists(img): os.remove(img)
                    success_images.clear() # เคลียร์ลิสต์รอรอบใหม่

                except Exception as e:
                    print(f"Discord Final Summary Error: {e}")

            end_time = time.time()
            elapsed_time = end_time - start_time
            minutes = int(elapsed_time // 60)
            seconds = int(elapsed_time % 60)
            print(f"{bot_num}BOT Time : {minutes} minutes {seconds} seconds")
    
    def login_fast_pic(self, devicsX, bot_num):

        process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
        os.makedirs(process_dir, exist_ok=True)
           
        client = AdbClient()
        dv = track_device(client.device(devicsX))
        if not dv:
            return


        # สร้าง Thread สำหรับตรวจสอบ Retry/PlayA
        #loop bot reid
        retry_play_thread = start_bot_watchdog(checkretry.check_retry_play, dv, name="BOT")

        t = tooladb(dv, bot_num=bot_num)
        self.autostart2(devicsX, bot_num)

        # Stage 1: # ย้ายไฟล์จาก backup
        set_stage('Stage 1:  ย้ายไฟล์จาก backup')
        stop_program = 0
        while globals().get(f'sw_emu{bot_num}', False):
            if _is_reboot_pending(devicsX):
                _execute_pending_reboot(devicsX)
                try:
                    _adb = AdbClient()
                    dv = track_device(_adb.device(devicsX))
                    t = tooladb(dv, bot_num=bot_num)
                except Exception as e:
                    print(f"[BOT {bot_num}] reconnect failed: {e}")
                    continue
            config = _read_config_cached()
            restart = False

            process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
            login_fail_dir = os.path.join(OUTPUT_DIR, "login_fail")
            os.makedirs(login_fail_dir, exist_ok=True)

            dv.shell("am force-stop com.linecorp.LGRGS")
            bot_sleep(1)

            next_file, stop_program, do_continue, do_return = self._setup_next_file(
                dv, devicsX, bot_num, stop_program, process_dir
            )
            if do_return:
                return "READY_DONE"
            if do_continue:
                continue


            current_file_show = os.path.basename(next_file)


            # Stage 2: เปิดเกมจนเจอ guest login
            set_stage('Stage 2: เปิดเกมจนเจอ guest login')
            login_success = False
            count_loop = 0
            success_images = []
            while count_loop < 150 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found('bin/pic/sale.png'):
                        dv.shell("am force-stop com.linecorp.LGRGS")
                    # LINE Game terms
                    self._handle_linegame_terms(t, dv)
                    t.found_tap('bin/pic/apple_th2.png', 892,482, sleep=0.6)
                    t.found_tap('bin/pic/apple_th3.png', 478,406, sleep=0.6)
                    if t.found_tap('bin/pic/apple_th5.png', 583,216, sleep=0.6):
                        t.tap(474, 423, sleep=0.6)
                    t.found_tap('bin/pic/apple.png', 892,482, sleep=0.6)
                    t.click('bin/pic/check.png')
                    if t.found('bin/pic/apple_th4.png'):
                        print(f"{Fore.RED}BOT {bot_num}: Found Error files cant connect...{Style.RESET_ALL}")
                        return 'restart'
                    if t.found('bin/pic/authfail.png'):
                        print(f"{Fore.RED}BOT {bot_num}: Found Error files cant connect...{Style.RESET_ALL}")
                        return 'restart'
                    
                    t.click("bin/pic/DSTD.png")
                    t.click("bin/pic/X.png")
                    t.click("bin/pic/DSTD.png")
                    t.click("bin/pic/X.png")
                    t.click("bin/pic/DSTD.png")
                    t.click("bin/pic/X.png")
                    t.click("bin/pic/DSTD.png")
                    t.click("bin/pic/X.png")

                    t.found_tap('bin/pic/leonard.png', 871,495, sleep=0.6)
                    t.found_tap('bin/pic/leonard2.png', 871,495, sleep=0.6)
                    if t.click('bin/pic/special_stage.png',sleep=2): dv.shell("input keyevent KEYCODE_BACK")
                    if t.found('bin/pic/special_stage1.png'): dv.shell("input keyevent KEYCODE_BACK")
                    if t.found('bin/pic/special_stage2.png'): dv.shell("input keyevent KEYCODE_BACK")

                    if t.found('bin/pic/mainstate.png'):
                        print(f"BOT {bot_num}: Login Success Found MainState")
                        try:
                            if not os.path.exists('bin/logs'):
                                os.makedirs('bin/logs')

                            timestamp = int(time.time())
                            temp_img_path = f"bin/logs/Success_Bot{bot_num}_{timestamp}.png"

                            cv2.imwrite(temp_img_path, t.img)
                            
                            # 4. เก็บ path รูปไว้ใน list เพื่อส่ง Discord
                            success_images = [temp_img_path] 
                            
                        except Exception as e:
                            print(f"Error saving success image: {e}")

                        login_success = True
                        bot_sleep(1)
                        break 

                    t.click("bin/pic/ok1.png")
                    t.click("bin/pic/close_adv.png")

                    t.click("bin/pic/DSTD.png")
                    t.click("bin/pic/X.png")
                    t.click("bin/pic/DSTD.png")
                    t.click("bin/pic/X.png")
                    t.click("bin/pic/DSTD.png")
                    t.click("bin/pic/X.png")
                    t.click("bin/pic/DSTD.png")
                    t.click("bin/pic/X.png")

                    if t.found("bin/pic/icongame.png",threshold=0.75): dv.shell("am start -n com.linecorp.LGRGS/.LineRangersAdr")

                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue
            if count_loop >= 150:
                retry_dir = INPUT_DIR 
                self.safe_move_file(next_file, retry_dir)
                continue

            if restart:
                target_dir = os.path.join(OUTPUT_DIR, "login_fail")
                self.safe_move_file(next_file, target_dir) # ใช้ฟังก์ชันใหม่

                self.autostart2(devicsX, bot_num)
                continue

            #Stage 2/2 Login_success
            set_stage('Stage 2/2 Login_success')
            if login_success:
                target_dir = os.path.join(OUTPUT_DIR, "login_success")
                self.safe_move_file(next_file, target_dir) # ใช้ฟังก์ชันใหม่
            else:
                target_dir = os.path.join(OUTPUT_DIR, "login_fail")
                self.safe_move_file(next_file, target_dir) # ใช้ฟังก์ชันใหม่


            webhook_url = config.get('link', 'discord_webhook', fallback='0').strip()
            
            # เช็คว่ามี URL และ Login สำเร็จ (มีรูปเซฟไว้)
            if webhook_url != '0' and webhook_url != '' and login_success and len(success_images) > 0:
                try:
                    # current_filename = os.path.basename(next_file) if 'next_file' in locals() and next_file else "Unknown_File"
                    current_filename = current_file_show
                    # ข้อความที่จะส่ง (เหลือแค่ Filesname และ Device:BOTNUM)
                    header_msg = (
                        f"📂 **Filesname:** `{current_filename}`\n"
                        f"📱 **Device:** `{devicsX} : {bot_num}`"
                    )

                    first_img = success_images[0]
                    send_discord_webhook(webhook_url, header_msg, first_img)

                    if os.path.exists(first_img): 
                        os.remove(first_img)
                    success_images.clear()

                except Exception as e:
                    print(f"Discord Final Summary Error: {e}")

    def _run_loginfast_login(self, t, dv, bot_num, next_file, move_on_login=True, max_loop=150):
        """Log in a staged guest account using loginfast flow. Returns 'ok', 'timeout', 'fail', or 'stopped'."""
        set_stage('Stage 2: เปิดเกมจนเจอ guest login')
        count_loop = 0
        while count_loop < max_loop and globals().get(f'sw_emu{bot_num}', False):
            count_loop += 1
            try:
                t.snap()
                if t.found("bin/pic/sale.png"):
                    if move_on_login:
                        self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_success"))
                    return 'ok'
                t.click("bin/pic/SKIP1.png")

                self._handle_linegame_terms(t, dv)

                if t.found("bin/pic/apple_th2.png"):
                    t.tap(892, 482)
                if t.found("bin/pic/apple_th3.png"):
                    t.tap(478, 406)
                if t.found("bin/pic/apple_th5.png"):
                    t.tap(583, 216)
                    bot_sleep(1)
                    t.tap(474, 423)
                if t.found("bin/pic/apple.png"):
                    t.tap(892, 482)
                t.click("bin/pic/check.png")
                if t.found("bin/pic/apple_th4.png") or t.found("bin/pic/authfail.png"):
                    print(f"{Fore.RED}BOT {bot_num}: Found Error files cant connect...{Style.RESET_ALL}")
                    return 'fail'
                if t.found("bin/pic/mainstate.png"):
                    if move_on_login:
                        self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_success"))
                    return 'ok'
                t.found_tap('bin/pic/unlock_advent.png', 747, 116)
                t.click_all_found('bin/pic/ok1.png', 'bin/pic/X.png', 'bin/pic/X.png', 'bin/pic/close_adv.png')
                if t.found("bin/pic/icongame.png"):
                    dv.shell("am start -n com.linecorp.LGRGS/.LineRangersAdr")
                t.click("bin/pic/check.png")
                for _ in range(6):
                    t.click("bin/pic/DSTD.png")
                    t.click("bin/pic/X.png")
                bot_sleep(DELAY_BOT, reason="DELAY_BOT")
            except Exception as e:
                print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                bot_sleep(1)
                continue
        if not globals().get(f'sw_emu{bot_num}', False):
            return 'stopped'
        return 'timeout'

    def loginfast(self, devicsX, bot_num):
        client = AdbClient()
        dv = track_device(client.device(devicsX))
        if not dv:
            return

        # check_retry_play kicks back out of MAIN STAGE via main.png -> use check_retry_play2
        start_bot_watchdog(checkretry.check_retry_play2, dv, name="BOT")  # [PATCH] watchdog
        t = tooladb(dv, bot_num=bot_num)

        self.autostart2(devicsX, bot_num)

        # Stage 1: ย้ายไฟล์จาก backup
        set_stage('Stage 1:  ย้ายไฟล์จาก backup')
        stop_program = 0
        while globals().get(f'sw_emu{bot_num}', False):
            process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
            os.makedirs(process_dir, exist_ok=True)
            login_fail_dir = os.path.join(OUTPUT_DIR, "login_fail")
            os.makedirs(login_fail_dir, exist_ok=True)

            if _is_reboot_pending(devicsX):
                _execute_pending_reboot(devicsX)
                try:
                    _adb = AdbClient()
                    dv = track_device(_adb.device(devicsX))
                    t = tooladb(dv, bot_num=bot_num)
                except Exception as e:
                    print(f"[BOT {bot_num}] reconnect failed: {e}")
                    continue

            dv.shell("am force-stop com.linecorp.LGRGS")
            bot_sleep(1)

            next_file, stop_program, do_continue, do_return = self._setup_next_file(
                dv, devicsX, bot_num, stop_program, process_dir
            )
            if do_return:
                return "READY_DONE"
            if do_continue:
                continue

            status = self._run_loginfast_login(t, dv, bot_num, next_file, move_on_login=True)
            if status == 'stopped':
                return
            if status == 'timeout':
                self.safe_move_file(next_file, INPUT_DIR)
                continue
            if status == 'fail':
                self.safe_move_file(next_file, login_fail_dir)
                _notify(f"❌ BOT {bot_num}: Login ล้มเหลว → {os.path.basename(next_file)}")
                self.autostart2(devicsX, bot_num)
                continue

    def loginfastv2(self, devicsX, bot_num):
        client = AdbClient()
        dv = track_device(client.device(devicsX))
        if not dv:
            return

        self.autostart2(devicsX, bot_num)

        retry_play_thread = start_bot_watchdog(checkretry.check_retry_play, dv, name="BOT")  # [PATCH] watchdog
        t = tooladb(dv, bot_num=bot_num)

        # Stage 1: # ย้ายไฟล์จาก backup 
        set_stage('Stage 1:  ย้ายไฟล์จาก backup')
        stop_program = 0
        while globals().get(f'sw_emu{bot_num}', False):
            process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
            os.makedirs(process_dir, exist_ok=True)
            login_fail_dir = os.path.join(OUTPUT_DIR, "login_fail")
            os.makedirs(login_fail_dir, exist_ok=True)

            if _is_reboot_pending(devicsX):
                _execute_pending_reboot(devicsX)
                try:
                    _adb = AdbClient()
                    dv = track_device(_adb.device(devicsX))
                    t = tooladb(dv, bot_num=bot_num)
                except Exception as e:
                    print(f"[BOT {bot_num}] reconnect failed: {e}")
                    continue

            dv.shell("am force-stop com.linecorp.LGRGS")
            bot_sleep(1)

            restart = False


            next_file, stop_program, do_continue, do_return = self._setup_next_file(
                dv, devicsX, bot_num, stop_program, process_dir
            )
            if do_return:
                return "READY_DONE"
            if do_continue:
                continue

            # Stage 2: เปิดเกมจนเจอ guest login
            set_stage('Stage 2: เปิดเกมจนเจอ guest login')
            login_success = False
            count_loop = 0
            while count_loop < 160 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found("bin/pic/sale.png"):
                        login_success = True
                        target_dir = os.path.join(OUTPUT_DIR, "login_success")
                        self.safe_move_file(next_file, target_dir)
                        break
                    t.click("bin/pic/SKIP1.png")

                    self._handle_linegame_terms(t, dv)

                    if t.found("bin/pic/apple_th2.png"):
                        t.tap(892,482)
                    if t.found("bin/pic/apple_th3.png"):
                        t.tap(478,406)
                    if t.found("bin/pic/apple_th5.png"):
                        t.tap(583,216)
                        bot_sleep(1)
                        t.tap(474,423)
                    if t.found("bin/pic/apple.png"):
                        t.tap(892,482)
                    t.click("bin/pic/check.png")
                    if t.found("bin/pic/apple_th4.png"):
                        print(f"{Fore.RED}BOT {bot_num}: Found Error files cant connect...{Style.RESET_ALL}")
                        restart = True
                        break
                    if t.found("bin/pic/authfail.png"):
                        print(f"{Fore.RED}BOT {bot_num}: Found Error files cant connect...{Style.RESET_ALL}")
                        restart = True
                        break
                    if t.found("bin/pic/mainstate.png"):
                        login_success = True
                        target_dir = os.path.join(OUTPUT_DIR, "login_success")
                        self.safe_move_file(next_file, target_dir)
                        break
                    if t.found("bin/pic/X1.png"):
                        login_success = True
                        target_dir = os.path.join(OUTPUT_DIR, "login_success")
                        self.safe_move_file(next_file, target_dir)
                        break
                    t.click_all_found('bin/pic/ok1.png','bin/pic/close_adv.png')
                    if t.found("bin/pic/icongame.png"):
                        dv.shell("am start -n com.linecorp.LGRGS/.LineRangersAdr")
                    t.click("bin/pic/check.png")
                    if not t.found("bin/pic/check.png") and t.found("bin/pic/X.png"):
                        login_success = True
                        target_dir = os.path.join(OUTPUT_DIR, "login_success")
                        self.safe_move_file(next_file, target_dir)
                        break
                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue
            if count_loop >= 160:
                retry_dir = INPUT_DIR 
                self.safe_move_file(next_file, retry_dir)
                continue
            if restart:
                target_dir = os.path.join(OUTPUT_DIR, "login_fail")
                self.safe_move_file(next_file, target_dir) # ใช้ฟังก์ชันใหม่
                _notify(f"❌ BOT {bot_num}: Login ล้มเหลว → {os.path.basename(next_file)}")
                self.autostart2(devicsX, bot_num)
                continue

    def login_take(self, devicsX, bot_num):
        adbs = AdbClient()
        dv = track_device(adbs.device(devicsX))
        if not dv:
            return

        retry_play_thread = start_bot_watchdog(checkretry.check_retry_play, dv, name="BOT")
        t = tooladb(dv, bot_num=bot_num)

        self.autostart2(devicsX, bot_num)
        stop_program = 0
        while globals().get(f'sw_emu{bot_num}', False):
            process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
            os.makedirs(process_dir, exist_ok=True)

            if _is_reboot_pending(devicsX):
                _execute_pending_reboot(devicsX)
                try:
                    _adb = AdbClient()
                    dv = track_device(_adb.device(devicsX))
                    t = tooladb(dv, bot_num=bot_num)
                except Exception as e:
                    print(f"[BOT {bot_num}] reconnect failed: {e}")
                    continue

            dv.shell("am force-stop com.linecorp.LGRGS")
            bot_sleep(1)

            login_fail_dir = os.path.join(OUTPUT_DIR, "login_fail")
            os.makedirs(login_fail_dir, exist_ok=True)

            next_file, stop_program, do_continue, do_return = self._setup_next_file(
                dv, devicsX, bot_num, stop_program, process_dir
            )
            if do_return:
                return "READY_DONE"
            if do_continue:
                continue

            login_lrg = self.login_loop(t, dv, bot_num, max_loop=100)
            if login_lrg == 'restart' or login_lrg is False:
                self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))
                if login_lrg == 'restart':
                    _notify(f"❌ BOT {bot_num}: Login ล้มเหลว → {os.path.basename(next_file)}")
                self.autostart2(devicsX, bot_num)
                continue

            # Stage 3/1: รับของ
            set_stage('Stage 3/1: รับของ')
            count_loop = 0
            while count_loop < 150 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found_any("bin/pic/gbox3.png","bin/pic/gbox4.png","bin/pic/gbox5.png"):
                        break
                    t.click_all_found("bin/pic/gbox.png",'bin/pic/gbox1.png')
                    t.found_tap('bin/pic/gbox2.png',549,356)
                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue
            if count_loop >= 150:
                continue

            self._mark_login_success(next_file, bot_num)

    def login_take_PVPBOX(self, devicsX, bot_num):
        adbs = AdbClient()
        dv = track_device(adbs.device(devicsX))
        if not dv:
            return

        retry_play_thread = start_bot_watchdog(checkretry.check_retry_play, dv, name="BOT")
        t = tooladb(dv, bot_num=bot_num)

        self.autostart2(devicsX, bot_num)
        stop_program = 0
        while globals().get(f'sw_emu{bot_num}', False):
            process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
            os.makedirs(process_dir, exist_ok=True)

            if _is_reboot_pending(devicsX):
                _execute_pending_reboot(devicsX)
                try:
                    _adb = AdbClient()
                    dv = track_device(_adb.device(devicsX))
                    t = tooladb(dv, bot_num=bot_num)
                except Exception as e:
                    print(f"[BOT {bot_num}] reconnect failed: {e}")
                    continue

            dv.shell("am force-stop com.linecorp.LGRGS")
            bot_sleep(1)

            login_fail_dir = os.path.join(OUTPUT_DIR, "login_fail")
            os.makedirs(login_fail_dir, exist_ok=True)

            next_file, stop_program, do_continue, do_return = self._setup_next_file(
                dv, devicsX, bot_num, stop_program, process_dir
            )
            if do_return:
                return "READY_DONE"
            if do_continue:
                continue

            login_lrg = self.login_loop(t, dv, bot_num, max_loop=100)
            if login_lrg == 'restart' or login_lrg is False:
                self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))
                if login_lrg == 'restart':
                    _notify(f"❌ BOT {bot_num}: Login ล้มเหลว → {os.path.basename(next_file)}")
                self.autostart2(devicsX, bot_num)
                continue

            # Stage 3/1: รับของ
            set_stage('Stage 3/1: รับของ')

            box_main = self.take_item_gbox(t, dv, bot_num, max_loop=100)
            if not box_main:
                self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))
                self.autostart2(devicsX, bot_num)
                continue

            # Stage 4: ออก giftbox
            set_stage('Stage 3/2: ออก giftbox')
            count_loop = 0
            while count_loop < 150 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()

                    if t.found('bin/pic/mainstate.png'):break
                    t.click("bin/pic/okgem.png")
                    t.found_tap('bin/pic/gbox3.png', 475, 360)
                    t.found_tap('bin/pic/gbox4.png', 475, 360)
                    t.found_tap('bin/pic/gbox6.png', 803, 35)
                    if t.found('bin/pic/gacha2.png'):
                        break
                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue

            # Stage 3/3: รับของ
            set_stage('Stage 3/3: เลื่อนหากล่องเขียว')
            count_loop = 0
            scroll_count = 0
            scroll = False
            while count_loop < 150 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()

                    t.click("bin/pic/gbox.png")

                    #เลื่อนจนเจอกล่องเขียว
                    if not scroll :
                        t.swipe(593,168,594,117,500)
                        scroll_count += 1
                        if t.found("bin/pic/greenbox.png"):
                            scroll = True

                    #ถ้าเจอแล้ว
                    if t.found("bin/pic/greenbox.png"):
                        pos = t.pos("bin/pic/greenbox.png")
                        if pos:
                            x, y = pos
                            t.tap(x + 350, y - 3, sleep=0.5)

                    t.click("bin/pic/greenbox1.png")
                    if t.found("bin/pic/greenbox2.png"):break
                    if scroll_count == 80:break

                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue
            if count_loop >= 150:
                continue



            self._mark_login_success(next_file, bot_num)

    def login_takepass(self, devicsX, bot_num):
        client = AdbClient()
        dv = track_device(client.device(devicsX))
        if not dv:
            return

        retry_play_thread = start_bot_watchdog(checkretry.check_retry_play, dv, name="BOT")  # [PATCH] watchdog
        t = tooladb(dv, bot_num=bot_num)

        self.autostart2(devicsX, bot_num)

        # Stage 1: # ย้ายไฟล์จาก backup 
        set_stage('Stage 1:  ย้ายไฟล์จาก backup')
        stop_program = 0
        while globals().get(f'sw_emu{bot_num}', False):

            process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
            login_fail_dir = os.path.join(OUTPUT_DIR, "login_fail")
            os.makedirs(login_fail_dir, exist_ok=True)

            if _is_reboot_pending(devicsX):
                _execute_pending_reboot(devicsX)
                try:
                    _adb = AdbClient()
                    dv = track_device(_adb.device(devicsX))
                    t = tooladb(dv, bot_num=bot_num)
                except Exception as e:
                    print(f"[BOT {bot_num}] reconnect failed: {e}")
                    continue

            dv.shell("am force-stop com.linecorp.LGRGS")
            bot_sleep(1)
            dv.shell("input keyevent KEYCODE_HOME")
            bot_sleep(1)

            next_file, stop_program, do_continue, do_return = self._setup_next_file(
                dv, devicsX, bot_num, stop_program, process_dir
            )
            if do_return:
                return "READY_DONE"
            if do_continue:
                continue

            set_stage('Stage 2: เปิดเกมจนเจอ guest login')
            print(f"BOT {bot_num}|Stage 2: เปิดเกมจนเจอ guest login")

            login_success = False
            restart = False
            count_loop = 0
            while count_loop < 150 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    focus = dv.get_window_focus()
                    if "Launcher" in focus or "launcher" in focus:
                        print(f"BOT {bot_num}|กำลังเปิดเกม!! วิธีที่ 3")
                        dv.shell("am start -n com.linecorp.LGRGS/.LineRangersAdr")

                    if t.found("bin/pic/icongame.png",threshold=0.75):
                        print(f"BOT {bot_num}|กำลังเปิดเกม!! วิธีที่ 1")
                        dv.shell("am start -n com.linecorp.LGRGS/.LineRangersAdr")

                    if t.click("bin/pic/icongame2.png"): print(f"BOT {bot_num}|กำลังเปิดเกม!! วิธีที่ 2")

                    if t.found("bin/pic/sale.png"):dv.shell("am force-stop com.linecorp.LGRGS")
                    self._handle_linegame_terms(t, dv)
                    if t.found("bin/pic/apple_th2.png"):
                        t.tap(892,482)
                    if t.found("bin/pic/apple_th3.png"):
                        t.tap(478,406)
                    if t.found("bin/pic/apple_th5.png"):
                        t.tap(583,216)
                        bot_sleep(1)
                        t.tap(474,423)
                    if t.found("bin/pic/apple.png"):
                        t.tap(892,482)
                    t.click("bin/pic/check.png")
                    if t.found("bin/pic/apple_th4.png"):
                        print(f"{Fore.RED}BOT {bot_num}: Found Error files cant connect...{Style.RESET_ALL}")
                        restart = True
                        break
                    if t.found("bin/pic/authfail.png"):
                        print(f"{Fore.RED}BOT {bot_num}: Found Error files cant connect...{Style.RESET_ALL}")
                        restart = True
                        break
                    if t.found("bin/pic/mainstate.png"):
                        login_success = True
                        break
                    t.click_all_found('bin/pic/ok1.png', 'bin/pic/X.png', 'bin/pic/X.png','bin/pic/close_adv.png')



                    t.click("bin/pic/check.png")
                    t.click("bin/pic/DSTD.png")
                    t.click("bin/pic/X.png")
                    t.click("bin/pic/DSTD.png")
                    t.click("bin/pic/X.png")
                    t.click("bin/pic/DSTD.png")
                    t.click("bin/pic/X.png")
                    t.click("bin/pic/DSTD.png")
                    t.click("bin/pic/X.png")

                    t.click("bin/pic/check.png")
                    t.click("bin/pic/DSTD.png")
                    t.click("bin/pic/X.png")
                    t.click("bin/pic/DSTD.png")
                    t.click("bin/pic/X.png")
                    t.click("bin/pic/DSTD.png")
                    t.click("bin/pic/X.png")
                    t.click("bin/pic/DSTD.png")
                    t.click("bin/pic/X.png")

                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue
            if count_loop >= 150:
                retry_dir = INPUT_DIR 
                self.safe_move_file(next_file, retry_dir)
                continue
            if restart:
                target_dir = os.path.join(OUTPUT_DIR, "login_fail")
                self.safe_move_file(next_file, target_dir) # ใช้ฟังก์ชันใหม่
                _notify(f"❌ BOT {bot_num}: Login ล้มเหลว → {os.path.basename(next_file)}")
                self.autostart2(devicsX, bot_num)
                continue

            # Stage 3: 
            set_stage('Stage 3')
            set_stage('Stage 3: ไป pass จนกด SM')
            print(f"BOT {bot_num}|Stage 3: ไป pass จนกด SM")
            count_loop = 0
            while count_loop < 200 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found('bin/pic/SM.png'):break
                    t.click_all_found("bin/pic/pass1.png",'bin/pic/pass2.png')
                    t.found_tap("bin/pic/passend.png",476, 500)
                    t.found_tap('bin/pic/pass3.png',556,78)
                    t.found_tap('bin/pic/gbox2.png',549,356)

                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue
            if count_loop >= 200:
                retry_dir = INPUT_DIR 
                self.safe_move_file(next_file, retry_dir)
                continue

            # Stage 4: รับบี้ passX
            set_stage('Stage 4: รับบี้ passX')
            set_stage('Stage 4/1: รับบี้')
            print(f"BOT {bot_num}|Stage 4/1: รับบี้")
            count_loop = 0
            while count_loop < 200 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    t.click('bin/pic/SM.png')
                    t.click("bin/pic/pass1.png")

                    if t.found('bin/pic/passok.png'):
                        t.tap(474, 361)
                        t.tap(474, 361)
                    if t.found_any("bin/pic/endpass1.png",'bin/pic/endpass2.png','bin/pic/endpass3.png','bin/pic/endpass4.png','bin/pic/endpass5.png','bin/pic/endpass6.png','bin/pic/endpass7.png','bin/pic/endpass8.png'):
                        target_dir = os.path.join(OUTPUT_DIR, "login_success")
                        self.safe_move_file(next_file, target_dir)
                        set_stage('Stage 4/2: ย้ายไฟล์เรียบร้อยกำลังเริ่มใหม่')
                        print(f"BOT {bot_num}|Stage 4/2: ย้ายไฟล์เรียบร้อยกำลังเริ่มใหม่")
                        break

                    if t.found('bin/pic/passX.png'):
                        t.click_avoid_zone('bin/pic/get.png', zone=(719, 119, 865, 228))  # ห้ามกด GET แถวบนสุด (รางวัลล็อกอิน 3 ครั้ง) ไม่กดเอารูป
                    else :
                        t.click('bin/pic/get.png')

                    if t.found('bin/pic/passok.png'):
                        t.tap(474, 361)
                        t.tap(474, 361)

                    t.found_tap("bin/pic/passend.png",476, 500) #ok1
                    t.found_tap('bin/pic/pass3.png',556,78)
                    t.found_tap('bin/pic/getreward.png',473,409) #ok2
                    t.found_tap('bin/pic/gbox2.png',549,356)
                    if t.found_any("bin/pic/endpass1.png",'bin/pic/endpass2.png','bin/pic/endpass3.png','bin/pic/endpass4.png','bin/pic/endpass5.png','bin/pic/endpass6.png','bin/pic/endpass7.png','bin/pic/endpass8.png'):
                        target_dir = os.path.join(OUTPUT_DIR, "login_success")
                        self.safe_move_file(next_file, target_dir)
                        set_stage('Stage 4/2: ย้ายไฟล์เรียบร้อยกำลังเริ่มใหม่')
                        print(f"BOT {bot_num}|Stage 4/2: ย้ายไฟล์เรียบร้อยกำลังเริ่มใหม่")
                        break

                    # t.click('bin/pic/ok5.png')
                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue
            if count_loop >= 200:
                retry_dir = INPUT_DIR 
                self.safe_move_file(next_file, retry_dir)
                continue

    def login_to_stop(self, devicsX, bot_num):
        client = AdbClient()
        dv = track_device(client.device(devicsX))
        if not dv:
            return

        self.autostart2(devicsX, bot_num)
        t = tooladb(dv, bot_num=bot_num)

        retry_play_thread = start_bot_watchdog(checkretry.check_retry_play, dv, name="BOT")  # [PATCH] watchdog
        # Stage 1: # ย้ายไฟล์จาก backup 
        set_stage('Stage 1:  ย้ายไฟล์จาก backup')
        stop_program = 0
        while globals().get(f'sw_emu{bot_num}', False):
            process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
            os.makedirs(process_dir, exist_ok=True)

            if _is_reboot_pending(devicsX):
                _execute_pending_reboot(devicsX)
                try:
                    _adb = AdbClient()
                    dv = track_device(_adb.device(devicsX))
                    t = tooladb(dv, bot_num=bot_num)
                except Exception as e:
                    print(f"[BOT {bot_num}] reconnect failed: {e}")
                    continue

            dv.shell("am force-stop com.linecorp.LGRGS")
            bot_sleep(1)

            restart = False
            process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
            login_fail_dir = os.path.join(OUTPUT_DIR, "login_fail")
            os.makedirs(login_fail_dir, exist_ok=True)

            next_file, stop_program, do_continue, do_return = self._setup_next_file(
                dv, devicsX, bot_num, stop_program, process_dir
            )
            if do_return:
                return "READY_DONE"
            if do_continue:
                continue

            # Stage 2: เปิดเกมจนเจอ guest login
            set_stage('Stage 2: เปิดเกมจนเจอ guest login')
            login_success = False
            count_loop = 0
            while count_loop < 150 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found("bin/pic/sale.png"):
                        dv.shell("am force-stop com.linecorp.LGRGS")
                        bot_sleep(0.5)

                    self._handle_linegame_terms(t, dv)

                    if t.found("bin/pic/apple_th2.png"):
                        t.tap(892,482)
                    if t.found("bin/pic/apple_th3.png"):
                        t.tap(478,406)
                    if t.found("bin/pic/apple_th5.png"):
                        t.tap(583,216)
                        bot_sleep(1)
                        t.tap(474,423)
                    if t.found("bin/pic/apple.png"):
                        t.tap(892,482)
                    t.click("bin/pic/check.png")
                    if t.found("bin/pic/apple_th4.png"):
                        print(f"{Fore.RED}BOT {bot_num}: Found Error files cant connect...{Style.RESET_ALL}")
                        restart = True
                        break
                    if t.found("bin/pic/authfail.png"):
                        print(f"{Fore.RED}BOT {bot_num}: Found Error files cant connect...{Style.RESET_ALL}")
                        restart = True
                        break
                    if t.found("bin/pic/mainstate.png"):
                        login_success = True
                        target_dir = os.path.join(OUTPUT_DIR, "login_success")
                        self.safe_move_file(next_file, target_dir)
                        print(f"BOT {bot_num} Succes login")
                        globals()[f'sw_emu{bot_num}'] = False
                        return "READY_DONE"
                    t.click_all_found('bin/pic/ok1.png', 'bin/pic/X.png', 'bin/pic/X.png','bin/pic/close_adv.png')
                    focus = dv.get_window_focus()
                    if "Launcher" in focus or "launcher" in focus:
                        dv.shell("am start -n com.linecorp.LGRGS/.LineRangersAdr")
                        bot_sleep(3)
                        continue
                    t.click("bin/pic/DSTD.png")
                    t.click("bin/pic/X.png")
                    t.click("bin/pic/DSTD.png")
                    t.click("bin/pic/X.png")

                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue
            if count_loop >= 150:
                retry_dir = INPUT_DIR 
                self.safe_move_file(next_file, retry_dir)
                continue
            if restart:
                target_dir = os.path.join(OUTPUT_DIR, "login_fail")
                self.safe_move_file(next_file, target_dir) # ใช้ฟังก์ชันใหม่
                _notify(f"❌ BOT {bot_num}: Login ล้มเหลว → {os.path.basename(next_file)}")
                self.autostart2(devicsX, bot_num)
                continue

    def login_7day(self, devicsX, bot_num):
        adbs = AdbClient()
        dv = track_device(adbs.device(devicsX))
        if not dv:
            return

        retry_play_thread = start_bot_watchdog(checkretry.check_retry_play, dv, name="BOT")
        t = tooladb(dv, bot_num=bot_num)
        self.autostart2(devicsX, bot_num)
        stop_program = 0
        while globals().get(f'sw_emu{bot_num}', False):
            process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
            os.makedirs(process_dir, exist_ok=True)

            if _is_reboot_pending(devicsX):
                _execute_pending_reboot(devicsX)
                try:
                    _adb = AdbClient()
                    dv = track_device(_adb.device(devicsX))
                    t = tooladb(dv, bot_num=bot_num)
                except Exception as e:
                    print(f"[BOT {bot_num}] reconnect failed: {e}")
                    continue

            dv.shell("am force-stop com.linecorp.LGRGS")
            bot_sleep(1)

            login_fail_dir = os.path.join(OUTPUT_DIR, "login_fail")
            os.makedirs(login_fail_dir, exist_ok=True)

            next_file, stop_program, do_continue, do_return = self._setup_next_file(
                dv, devicsX, bot_num, stop_program, process_dir
            )
            if do_return:
                return "READY_DONE"
            if do_continue:
                continue

            login_lrg = self.login_loop(t, dv, bot_num, max_loop=100)
            if login_lrg == 'restart' or login_lrg is False:
                self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))
                if login_lrg == 'restart':
                    _notify(f"❌ BOT {bot_num}: Login ล้มเหลว → {os.path.basename(next_file)}")
                self.autostart2(devicsX, bot_num)
                continue

            # Stage 3: รับของใน 7day
            set_stage('Stage 3: รับของใน 7day')
            count_loop = 0
            day7_found = False
            while count_loop < 80 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.click('bin/pic/7days.png'):day7_found = True

                    if not day7_found:
                        break

                    slots = [(311,447),(387,443),(469,446),(549,442),(626,445),(708,445),(786,438)]

                    t.snap()
                    if t.found('bin/pic/NP.png'):
                        for x, y in slots:
                            t.tap(x, y, sleep=2, refresh=False)
                            t.tap(476, 408, sleep=1, refresh=False)
                        break

                    bot_sleep(1)
                    t.snap()
                    t.click('bin/pic/7days.png')
                    if t.found('bin/pic/CP.png'):
                        for x, y in slots:
                            t.tap(x, y, sleep=2, refresh=False)
                            t.tap(476, 408, sleep=1, refresh=False)
                        break

                    t.click('bin/pic/7days.png')
                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")

                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue
            if count_loop >= 80:
                continue

            # Stage 3/1: รับของ
            set_stage('Stage 3/1: รับของ')
            count_loop = 0
            while count_loop < 150 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found_any("bin/pic/gbox3.png","bin/pic/gbox4.png","bin/pic/gbox5.png"):break

                    t.click_all_found("bin/pic/gbox.png",'bin/pic/gbox1.png')
                    t.found_tap("bin/pic/gbox2.png",549,356)
                    t.found_tap("bin/pic/NP.png",838,38)
                    t.found_tap("bin/pic/CP.png",838,38)
                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")

                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue
            if count_loop >= 150:
                continue

            self._mark_login_success(next_file, bot_num)

    def checkRuby_Tricket(self, devicsX, bot_num): 

        process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
        os.makedirs(process_dir, exist_ok=True)
                       
        adbs = AdbClient()
        dv = track_device(adbs.device(devicsX))
        if not dv:
            return
        
        retry_play_thread = start_bot_watchdog(checkretry.check_retry_play, dv, name="BOT")  # [PATCH] watchdog
        t = tooladb(dv, bot_num=bot_num)

        self.autostart2(devicsX, bot_num)

        stop_program = 0
        while globals().get(f'sw_emu{bot_num}', False):
            config = _read_config_cached()
            gachaselect = config.getint('SETTINGS', 'gachaselect')
            count_random = int(config.get('SETTINGS', 'count_random', fallback=1))

            process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
            os.makedirs(process_dir, exist_ok=True)

            if _is_reboot_pending(devicsX):
                _execute_pending_reboot(devicsX)
                try:
                    _adb = AdbClient()
                    dv = track_device(_adb.device(devicsX))
                    t = tooladb(dv, bot_num=bot_num)
                except Exception as e:
                    print(f"[BOT {bot_num}] reconnect failed: {e}")
                    continue

            dv.shell("am force-stop com.linecorp.LGRGS")
            bot_sleep(1)

            restart = False
            process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
            login_fail_dir = os.path.join(OUTPUT_DIR, "login_fail")
            os.makedirs(login_fail_dir, exist_ok=True)

            next_file, stop_program, do_continue, do_return = self._setup_next_file(
                dv, devicsX, bot_num, stop_program, process_dir
            )
            if do_return:
                return "READY_DONE"
            if do_continue:
                continue

            login_lrg = self.login_loop(t, dv, bot_num, max_loop=100)
            if login_lrg == 'restart' or login_lrg is False:
                self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))
                if login_lrg == 'restart':
                    _notify(f"❌ BOT {bot_num}: Login ล้มเหลว → {os.path.basename(next_file)}")
                self.autostart2(devicsX, bot_num)  # ใช้ self เดิม
                continue

            box_main = self.take_item_gbox(t, dv, bot_num, max_loop=100)
            if not box_main:
                self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))
                self.autostart2(devicsX, bot_num)
                continue

            # Stage 4: ไปหน้ากาชา
            set_stage('Stage 4: ไปหน้ากาชา')
            count_loop = 0
            while count_loop < 150 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    t.click("bin/pic/okgem.png")
                    self._click_lobby_gacha(t)
                    t.found_tap('bin/pic/gbox3.png',475,360)
                    t.found_tap('bin/pic/gbox4.png',475,360)
                    t.found_tap('bin/pic/gbox6.png',803,35)
                    if t.found('bin/pic/gacha2.png'):break

                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue

            bot_sleep(2.5)
            t.snap()
            t.click('bin/pic/okgem.png')

            #Stage 5: เช็ค ruby and tricket and save in array
            set_stage('Stage 5: เช็ค ruby and tricket and save in array')
            count_loop = 0
            ruby_val    = -1
            tricket_val = -1
            while count_loop < 80 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    t.click('bin/pic/okgem.png')
                    if t.found('bin/pic/gacha2.png'):
                        if ruby_val < 0:
                            ruby_val = _ocr_number_from_crop(t.img[15:41, 423:479])
                            print(f"{Fore.CYAN}[BOT {bot_num}] Ruby: {ruby_val} {Style.RESET_ALL}")

                        if tricket_val < 0:
                            tricket_val = _ocr_number_from_crop(t.img[16:41, 558:616])
                            print(f"{Fore.CYAN}[BOT {bot_num}]Tricket: {tricket_val}{Style.RESET_ALL}")


                        if ruby_val >= 0 and tricket_val >= 0:
                            # print(f"{Fore.CYAN} [BOT {bot_num}]Ruby: {ruby_val}  Tricket: {tricket_val}{Style.RESET_ALL}")
                            break

                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue

            if ruby_val >= 0 and tricket_val >= 0:
                if next_file and os.path.exists(next_file):
                    try:
                        ruby_tricket_dir     = os.path.join(OUTPUT_DIR, "Ruby_Tricket")
                        os.makedirs(ruby_tricket_dir, exist_ok=True)
                        original_name        = os.path.basename(next_file)
                        base_name            = re.sub(r'^(Tk\d+_Rb\d+_)+', '', original_name)
                        new_name             = f"Tk{tricket_val}_Rb{ruby_val}_{base_name}"
                        final_path           = os.path.join(ruby_tricket_dir, new_name)
                        if os.path.exists(final_path):
                            ts         = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
                            name_part, ext_part = os.path.splitext(new_name)
                            final_path = os.path.join(ruby_tricket_dir, f"{name_part}_{ts}{ext_part}")
                        shutil.move(next_file, final_path)
                        print(f"{Fore.GREEN}[BOT {bot_num}] ✓ Tk{tricket_val} Rb{ruby_val} → {os.path.basename(final_path)}{Style.RESET_ALL}")
                    except Exception as e:
                        print(f"{Fore.RED}[BOT {bot_num}] Error saving file: {e}{Style.RESET_ALL}")
            else:
                print(f"{Fore.YELLOW}[BOT {bot_num}] ⚠ Scan Ruby/Tricket ล้มเหลว → คืนไฟล์กลับ input{Style.RESET_ALL}")
                if next_file and os.path.exists(next_file):
                    self.safe_move_file(next_file, INPUT_DIR)

    def change_uid(self, devicsX, bot_num):

        process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
        os.makedirs(process_dir, exist_ok=True)
                        
        client = AdbClient()
        dv = track_device(client.device(devicsX))
        if not dv:
            return
        
        # สร้าง Thread สำหรับตรวจสอบ Retry/Play
        retry_play_thread = start_bot_watchdog(checkretry.check_retry_play, dv, name="BOT")  # [PATCH] watchdog
        #loop bot reid
        t = tooladb(dv, bot_num=bot_num)
        self.autostart2(devicsX, bot_num)
        # Stage 1: # ย้ายไฟล์จาก backup 
        set_stage('Stage 1:  ย้ายไฟล์จาก backup')
        stop_program = 0
        while globals().get(f'sw_emu{bot_num}', False):
            
            if _is_reboot_pending(devicsX):
                _execute_pending_reboot(devicsX)
                try:
                    _adb = AdbClient()
                    dv = track_device(_adb.device(devicsX))
                    t = tooladb(dv, bot_num=bot_num)
                except Exception as e:
                    print(f"[BOT {bot_num}] reconnect failed: {e}")
                    continue
            restart = False
            process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
            login_fail_dir = os.path.join(OUTPUT_DIR, "login_fail")
            os.makedirs(login_fail_dir, exist_ok=True)

            dv.shell("am force-stop com.linecorp.LGRGS")
            bot_sleep(1)

            next_file, stop_program, do_continue, do_return = self._setup_next_file(
                dv, devicsX, bot_num, stop_program, process_dir
            )
            if do_return:
                return "READY_DONE"
            if do_continue:
                continue

            login_lrg = self.login_loop(t, dv, bot_num, max_loop=100)
            if login_lrg == 'restart' or login_lrg is False:
                self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))
                if login_lrg == 'restart':
                    _notify(f"❌ BOT {bot_num}: Login ล้มเหลว → {os.path.basename(next_file)}")
                self.autostart2(devicsX, bot_num)  # ใช้ self เดิม
                continue

            count_loop = 0
            captured_game_name = None
            while count_loop < 150 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    t.click('bin/pic/settings.png')
                    t.click('bin/pic/settings2.png')

                    if t.found('bin/pic/settings3.png'):
                        crop_uid = t.img[235:289, 394:657]
                        uid_text = _ocr_uid_from_crop(crop_uid)
                        print(f"{Fore.CYAN}[BOT {bot_num}] UID: {uid_text}{Style.RESET_ALL}")
                        if uid_text:
                            captured_game_name = uid_text
                            break

                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")

                except Exception as e:
                    print(f"[BOT {bot_num}] Error: {str(e)}")
                    globals()[f'sw_emu{bot_num}'] = False
                    return


            if captured_game_name:
                found_dir = os.path.join(OUTPUT_DIR, "UID_success")
            else:
                found_dir = os.path.join(OUTPUT_DIR, "UID_fail")

            source_file = next_file
            original_name = os.path.basename(source_file)
            filename_only, ext = os.path.splitext(original_name)

            if captured_game_name:
                safe_game_name = "".join([c for c in captured_game_name if c.isalnum() or c in (' ', '_', '-')]).strip()
                hero_name_str = "_".join(safe_game_name.split())
                new_filename = f"{hero_name_str}_{filename_only}{ext}"
                
                temp_rename_path = os.path.join(os.path.dirname(source_file), new_filename)
                try:
                    if os.path.exists(source_file):
                        os.rename(source_file, temp_rename_path)
                        self.safe_move_file(temp_rename_path, found_dir)
                except Exception as e:
                    print(f"Rename Error: {e}")
                    self.safe_move_file(source_file, found_dir)
                    
            else:
                self.safe_move_file(source_file, found_dir)

    def login_Mshop(self, devicsX, bot_num):
        adbs = AdbClient()
        dv = track_device(adbs.device(devicsX))
        if not dv:
            return

        retry_play_thread = start_bot_watchdog(checkretry.check_retry_play, dv, name="BOT")
        t = tooladb(dv, bot_num=bot_num)
        stop_program = 0

        self.autostart2(devicsX, bot_num)
        while globals().get(f'sw_emu{bot_num}', False):
            process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
            os.makedirs(process_dir, exist_ok=True)

            if _is_reboot_pending(devicsX):
                _execute_pending_reboot(devicsX)
                try:
                    _adb = AdbClient()
                    dv = track_device(_adb.device(devicsX))
                    t = tooladb(dv, bot_num=bot_num)
                except Exception as e:
                    print(f"[BOT {bot_num}] reconnect failed: {e}")
                    continue

            dv.shell("am force-stop com.linecorp.LGRGS")
            bot_sleep(1)

            login_fail_dir = os.path.join(OUTPUT_DIR, "login_fail")
            os.makedirs(login_fail_dir, exist_ok=True)

            next_file, stop_program, do_continue, do_return = self._setup_next_file(
                dv, devicsX, bot_num, stop_program, process_dir
            )
            if do_return:
                return "READY_DONE"
            if do_continue:
                continue

            login_lrg = self.login_loop(t, dv, bot_num, max_loop=100)
            if login_lrg == 'restart' or login_lrg is False:
                self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))
                if login_lrg == 'restart':
                    _notify(f"❌ BOT {bot_num}: Login ล้มเหลว → {os.path.basename(next_file)}")
                self.autostart2(devicsX, bot_num)
                continue

            # Stage 3: รับของ
            set_stage('Stage 3: รับของ')
            count_loop = 0
            while count_loop < 150 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()

                    if t.found_any('bin/pic/Mshop04.png','bin/pic/Mshop05.png'):break

                    self._click_lobby_gacha(t)
                    t.found_tap('bin/pic/gem.png',477,405)
                    t.click('bin/pic/Mshop.png')
                    t.click('bin/pic/Mshop01.png')
                    t.click('bin/pic/Mshop02.png')

                    if t.found('bin/pic/Mshop04.png'):break

                    t.click('bin/pic/Mshop03.png')
                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue
            if count_loop >= 150:
                continue

            self._mark_login_success(next_file, bot_num)

    def stopplay150(self, devicsX, bot_num):
        client = AdbClient()
        dv = track_device(client.device(devicsX))
        if not dv:
            return
        t = tooladb(dv, bot_num=bot_num)

        while globals().get(f'sw_emu{bot_num}', False):
            try:
                t.snap()
                t.click("bin/pic/stop150stage/retry.png")
                t.click("bin/pic/stop150stage/ok.png")
                for _stage, _img in [
                    (151, "bin/pic/stop150stage/151s.png"),
                    (152, "bin/pic/stop150stage/152s.png"),
                    (153, "bin/pic/stop150stage/153s.png"),
                    (154, "bin/pic/stop150stage/154s.png"),
                ]:
                    if t.found(_img):
                        set_stage(f'เล่นถึงด่าน {_stage} แล้ว')
                        dv.shell("am force-stop com.truedevelopersstudio.automatictap.autoclicker")
                        globals()[f'sw_emu{bot_num}'] = False
                        _now = datetime.now().strftime("%H:%M:%S")
                        _msg = f"[BOT {_now}] ✅ BOT {bot_num}: เล่นด่านจนถึง {_stage} แล้ว!!!!"
                        try:
                            _wh = _get_discord_webhook()
                            if _wh:
                                requests.post(_wh, json={"username": "BOT NOTIFY", "content": _msg}, timeout=5)
                        except Exception:
                            pass
                        return "READY_DONE"
                bot_sleep(DELAY_BOT, reason="DELAY_BOT")
            except Exception as e:
                print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                bot_sleep(1)

    #####    #####    #####    #####    #####    #####    #####    #####    #####    #####
    def login_random_7day(self, devicsX, bot_num):

        process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
        os.makedirs(process_dir, exist_ok=True)
                       
        adbs = AdbClient()
        dv = track_device(adbs.device(devicsX))
        if not dv:
            return
        
        retry_play_thread = start_bot_watchdog(checkretry.check_retry_play, dv, name="BOT")  # [PATCH] watchdog
        t = tooladb(dv, bot_num=bot_num)

        self.autostart2(devicsX, bot_num)

        stop_program = 0
        while globals().get(f'sw_emu{bot_num}', False):
            config = _read_config_cached()
            gachaselect = config.getint('SETTINGS', 'gachaselect')
            count_random = int(config.get('SETTINGS', 'count_random', fallback=1))

            process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
            os.makedirs(process_dir, exist_ok=True)

            if _is_reboot_pending(devicsX):
                _execute_pending_reboot(devicsX)
                try:
                    _adb = AdbClient()
                    dv = track_device(_adb.device(devicsX))
                    t = tooladb(dv, bot_num=bot_num)
                except Exception as e:
                    print(f"[BOT {bot_num}] reconnect failed: {e}")
                    continue

            dv.shell("am force-stop com.linecorp.LGRGS")
            bot_sleep(1)

            restart = False
            process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
            login_fail_dir = os.path.join(OUTPUT_DIR, "login_fail")
            os.makedirs(login_fail_dir, exist_ok=True)

            next_file, stop_program, do_continue, do_return = self._setup_next_file(
                dv, devicsX, bot_num, stop_program, process_dir
            )
            if do_return:
                return "READY_DONE"
            if do_continue:
                continue

            login_lrg = self.login_loop(t, dv, bot_num, max_loop=160)
            if login_lrg == 'restart' or login_lrg is False:
                self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))
                if login_lrg == 'restart':
                    _notify(f"❌ BOT {bot_num}: Login ล้มเหลว → {os.path.basename(next_file)}")
                self.autostart2(devicsX, bot_num)  # ใช้ self เดิม
                continue

            # Stage 3: รับของใน 7day
            set_stage('Stage 3: รับของใน 7day')
            count_loop = 0
            day7_found = False
            while count_loop < 80 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.click('bin/pic/7days.png'):day7_found = True

                    if not day7_found :
                        break

                    slots = [(311,447),(387,443),(469,446),(549,442),(626,445),(708,445),(786,438)]

                    t.snap()
                    if t.found('bin/pic/NP.png'):
                        for x, y in slots:
                            t.tap(x, y, sleep=2, refresh=False)
                            t.tap(476, 408, sleep=1, refresh=False)
                        break

                    bot_sleep(1)
                    t.snap()
                    t.click('bin/pic/7days.png')
                    if t.found('bin/pic/CP.png'):
                        for x, y in slots:
                            t.tap(x, y, sleep=2, refresh=False)
                            t.tap(476, 408, sleep=1, refresh=False)
                        break

                    t.click('bin/pic/7days.png')
                    

                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue
            if count_loop >= 80:
                continue 

            t.snap()
            t.found_tap("bin/pic/NP.png",838,38)
            t.found_tap("bin/pic/CP.png",838,38)
            box_main = self.take_item_gbox(t, dv, bot_num, max_loop=100)
            if not box_main:
                self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))
                self.autostart2(devicsX, bot_num)
                continue

            # Stage 4: ไปหน้ากาชา
            set_stage('Stage 4: ไปหน้ากาชา')
            count_loop = 0
            while count_loop < 150 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    t.click("bin/pic/okgem.png")
                    self._click_lobby_gacha(t)
                    t.found_tap('bin/pic/gbox3.png',475,360)
                    t.found_tap('bin/pic/gbox4.png',475,360)
                    t.found_tap('bin/pic/gbox6.png',803,35)
                    if t.found('bin/pic/gacha2.png'):break

                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue

            bot_sleep(2.5)
            t.snap()
            t.click('bin/pic/okgem.png')
            t.click('bin/pic/okgem.png')

            gacha_fixed = {1: (750,180), 2: (747,309), 3: (740,382)}
            if gachaselect in gacha_fixed:
                t.tap(*gacha_fixed[gachaselect])
            elif 4 <= gachaselect <= 7:
                count_loop = 0
                while count_loop < 60:
                    count_loop += 1
                    t.snap()
                    if t.click(f'bin/pic/gachaselect/gacha{gachaselect}.png'):
                        break
                    bot_sleep(1)
                    t.swipe(796,166,796,115,1000)
                    bot_sleep(1.5)

            # ─── Stage 5: gacha + scan ───────────────────────────────────
            set_stage('Stage 5: gacha + scan ───────────────────────────────────')
            hero_names, success_images = self.gacha_scan_loop(t, dv, bot_num, config,count_random=count_random)

            # ─── บันทึกไฟล์ + Discord ────────────────────────────────────
            self._save_result_and_notify(next_file, hero_names, success_images, bot_num, devicsX, config)

    def login_to_random_Mshop_count(self, devicsX, bot_num):

        process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
        os.makedirs(process_dir, exist_ok=True)
                       
        adbs = AdbClient()
        dv = track_device(adbs.device(devicsX))
        if not dv:
            return
        
        retry_play_thread = start_bot_watchdog(checkretry.check_retry_play, dv, name="BOT")  # [PATCH] watchdog

        self.autostart2(devicsX, bot_num)
        t = tooladb(dv, bot_num=bot_num)
        stop_program = 0
        while globals().get(f'sw_emu{bot_num}', False):

            config = _read_config_cached()
            gachaselect = config.getint('SETTINGS', 'gachaselect')
            count_random = int(config.get('SETTINGS', 'count_random', fallback=1))

            process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
            os.makedirs(process_dir, exist_ok=True)

            if _is_reboot_pending(devicsX):
                _execute_pending_reboot(devicsX)
                try:
                    _adb = AdbClient()
                    dv = track_device(_adb.device(devicsX))
                    t = tooladb(dv, bot_num=bot_num)
                except Exception as e:
                    print(f"[BOT {bot_num}] reconnect failed: {e}")
                    continue

            dv.shell("am force-stop com.linecorp.LGRGS")
            bot_sleep(1)

            restart = False
            process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
            login_fail_dir = os.path.join(OUTPUT_DIR, "login_fail")
            os.makedirs(login_fail_dir, exist_ok=True)

            next_file, stop_program, do_continue, do_return = self._setup_next_file(
                dv, devicsX, bot_num, stop_program, process_dir
            )
            if do_return:
                return "READY_DONE"
            if do_continue:
                continue

            login_lrg = self.login_loop(t, dv, bot_num, max_loop=100)
            if login_lrg == 'restart' or login_lrg is False:
                self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))
                if login_lrg == 'restart':
                    _notify(f"❌ BOT {bot_num}: Login ล้มเหลว → {os.path.basename(next_file)}")
                self.autostart2(devicsX, bot_num)  # ใช้ self เดิม
                continue

            box_main = self.take_item_gbox(t, dv, bot_num, max_loop=100)
            if not box_main:
                self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))
                self.autostart2(devicsX, bot_num)
                continue

            # Stage 4: ไปหน้ากาชา
            set_stage('Stage 4: ไปหน้ากาชา')
            count_loop = 0
            while count_loop < 150 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    t.click("bin/pic/okgem.png")
                    self._click_lobby_gacha(t)
                    t.found_tap('bin/pic/gbox3.png',475,360)
                    t.found_tap('bin/pic/gbox4.png',475,360)
                    t.found_tap('bin/pic/gbox6.png',803,35)
                    if t.found('bin/pic/gacha2.png'):break

                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue

            bot_sleep(2.5)
            t.snap()
            t.click('bin/pic/okgem.png')
            t.click('bin/pic/okgem.png')

            #Stage 4/2 Trade Mshop
            set_stage('Stage 4/2 Trade Mshop')
            count_loop = 0
            while count_loop < 150 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    
                    if t.found_any('bin/pic/Mshop04.png','bin/pic/Mshop05.png') : break

                    self._click_lobby_gacha(t)

                    t.found_tap('bin/pic/gem.png',477,405)

                    t.click('bin/pic/Mshop.png')
                    t.click('bin/pic/Mshop01.png')
                    t.click('bin/pic/Mshop02.png')

                    if t.found_any('bin/pic/Mshop04.png'):
                        break

                    t.click('bin/pic/Mshop03.png')

                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue
            if count_loop >= 150:
                continue

            #Stage 4/2 Go back to gacha
            set_stage('Stage 4/2 Go back to gacha')
            count_loop = 0
            while count_loop < 150 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found('bin/pic/gacha2.png'):break
                    self._click_lobby_gacha(t)
                    t.found_tap('bin/pic/gem.png',477,405)
                    t.found_tap('bin/pic/Mshop04.png',480, 361)
                    t.found_tap('bin/pic/Mshop02.png',712, 67)
                    if t.found('bin/pic/gacha2.png'):break
                    t.found_tap('bin/pic/Mshop05.png',28, 29,sleep=2)
                    if t.found('bin/pic/gacha2.png'):break
                    t.found_tap('bin/pic/Mshop01.png',28, 29,sleep=2)
                    t.found_tap('bin/pic/myteam2.png',28, 29,sleep=2)

                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue
            if count_loop >= 150:
                continue

            gacha_fixed = {1: (750,180), 2: (747,309), 3: (740,382)}
            if gachaselect in gacha_fixed:
                t.tap(*gacha_fixed[gachaselect])
            elif 4 <= gachaselect <= 7:
                count_loop = 0
                while count_loop < 60:
                    count_loop += 1
                    t.snap()
                    if t.click(f'bin/pic/gachaselect/gacha{gachaselect}.png'):
                        break
                    bot_sleep(1)
                    t.swipe(796,166,796,115,1000)
                    bot_sleep(1.5)

            hero_names, success_images = self.gacha_scan_loop(t, dv, bot_num, config,count_random=count_random)
            self._save_result_and_notify(next_file, hero_names, success_images, bot_num, devicsX, config)

    def _login_random_core(self, devicsX, bot_num,
                          use_count: bool = False,
                          stop_on_first: bool = False):

        process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
        os.makedirs(process_dir, exist_ok=True)

        adbs = AdbClient()
        dv = track_device(adbs.device(devicsX))
        if not dv:
            return

        retry_play_thread = start_bot_watchdog(checkretry.check_retry_play, dv, name="BOT")
        t = tooladb(dv, bot_num=bot_num)

        self.autostart2(devicsX, bot_num)
        stop_program = 0
        while globals().get(f'sw_emu{bot_num}', False):
            config = _read_config_cached()
            gachaselect = config.getint('SETTINGS', 'gachaselect')
            count_random = int(config.get('SETTINGS', 'count_random', fallback=1)) if use_count else None

            process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
            os.makedirs(process_dir, exist_ok=True)

            if _is_reboot_pending(devicsX):
                _execute_pending_reboot(devicsX)
                try:
                    _adb = AdbClient()
                    dv = track_device(_adb.device(devicsX))
                    t = tooladb(dv, bot_num=bot_num)
                except Exception as e:
                    print(f"[BOT {bot_num}] reconnect failed: {e}")
                    continue

            dv.shell("am force-stop com.linecorp.LGRGS")
            bot_sleep(1)

            restart = False
            login_fail_dir = os.path.join(OUTPUT_DIR, "login_fail")
            os.makedirs(login_fail_dir, exist_ok=True)

            next_file, stop_program, do_continue, do_return = self._setup_next_file(
                dv, devicsX, bot_num, stop_program, process_dir
            )
            if do_return:
                return "READY_DONE"
            if do_continue:
                continue

            login_lrg = self.login_loop(t, dv, bot_num, max_loop=100)
            if login_lrg == 'restart' or login_lrg is False:
                self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))
                if login_lrg == 'restart':
                    _notify(f"❌ BOT {bot_num}: Login ล้มเหลว → {os.path.basename(next_file)}")
                self.autostart2(devicsX, bot_num)
                continue

            box_main = self.take_item_gbox(t, dv, bot_num, max_loop=100)
            if not box_main:
                self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))
                self.autostart2(devicsX, bot_num)
                continue

            # Stage 4: ไปหน้ากาชา
            set_stage('Stage 4: ไปหน้ากาชา')
            count_loop = 0
            while count_loop < 150 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    t.click("bin/pic/okgem.png")
                    self._click_lobby_gacha(t)
                    t.found_tap('bin/pic/gbox3.png', 475, 360)
                    t.found_tap('bin/pic/gbox4.png', 475, 360)
                    t.found_tap('bin/pic/gbox6.png', 803, 35)
                    if t.found('bin/pic/gacha2.png'):
                        break
                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue
            
            bot_sleep(2.5)
            t.snap()
            t.click('bin/pic/okgem.png')
            t.click('bin/pic/okgem.png')

            gacha_fixed = {1: (750, 180), 2: (747, 309), 3: (740, 382)}
            if gachaselect in gacha_fixed:
                t.tap(*gacha_fixed[gachaselect])
            elif 4 <= gachaselect <= 7:
                count_loop = 0
                while count_loop < 60:
                    count_loop += 1
                    t.snap()
                    if t.click(f'bin/pic/gachaselect/gacha{gachaselect}.png'):
                        break
                    bot_sleep(1)
                    t.swipe(796, 166, 796, 115, 1000)
                    bot_sleep(1.5)

            # Stage 5: gacha + scan
            set_stage('Stage 5: gacha + scan')
            kwargs = {}
            if count_random is not None:
                kwargs['count_random'] = count_random
            if stop_on_first:
                kwargs['stop_on_first_hero'] = True
            hero_names, success_images = self.gacha_scan_loop(t, dv, bot_num, config, **kwargs)
            self._save_result_and_notify(next_file, hero_names, success_images, bot_num, devicsX, config)

    def login_to_random(self, devicsX, bot_num):
        return self._login_random_core(devicsX, bot_num, use_count=False, stop_on_first=False)

    def login_random_Count(self, devicsX, bot_num):
        return self._login_random_core(devicsX, bot_num, use_count=True, stop_on_first=False)

    def login_random_count_oneRanger(self, devicsX, bot_num):
        return self._login_random_core(devicsX, bot_num, use_count=True, stop_on_first=True)

    #####    #####    #####    #####    #####    #####    #####    #####    #####    #####
    def _find_stage_node(self, t, stage_pics, scale_tpl=None, scales=(), scale_thresh=0.88):
        """Find a Main Stage node via exact templates first, then scaled grayscale fallback."""
        paths = (stage_pics,) if isinstance(stage_pics, str) else tuple(stage_pics)
        for path in paths:
            pos = t._find(path, threshold=scale_thresh)
            if pos:
                return pos[0]
        if not (scale_tpl and scales):
            return None
        gray = getattr(t, '_gray', None)
        if gray is None:
            img = getattr(t, 'img', None)
            if img is None:
                return None
            gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
        tpl_info = _get_template(scale_tpl)
        if tpl_info is None:
            return None
        tpl, base_h, base_w = tpl_info
        best = None
        best_score = scale_thresh
        for scale in scales:
            tw = max(8, int(round(base_w * scale)))
            th = max(8, int(round(base_h * scale)))
            if gray.shape[0] < th or gray.shape[1] < tw:
                continue
            resized = cv2.resize(tpl, (tw, th), interpolation=cv2.INTER_AREA)
            try:
                res = cv2.matchTemplate(gray, resized, cv2.TM_CCOEFF_NORMED)
            except cv2.error:
                continue
            _, max_val, _, max_loc = cv2.minMaxLoc(res)
            if max_val >= best_score:
                best_score = max_val
                best = (max_loc[0] + tw // 2, max_loc[1] + th // 2)
        return best

    def _play_main_stage(self, t, bot_num, stage_pics, scale_tpl=None, scales=(), scale_thresh=0.88, speed_pic=None, max_loop=200):
        """Play a single Main Stage (30, 100, or 150) until win/clear bonus finishes."""
        playstagefinish = False
        count_loop = 0
        while count_loop < max_loop and globals().get(f'sw_emu{bot_num}', False):
            count_loop += 1
            try:
                t.snap()
                t.click('bin/pic/mainstate.png', sleep=0.5)
                if t.found('bin/pic/win.png'):
                    playstagefinish = True
                    t.click('bin/pic/win.png', sleep=0.5)
                if t.found('bin/pic/stopclearbonus.png'):
                    playstagefinish = True
                    t.click('bin/pic/stopclearbonus.png', sleep=0.5)
                if t.found('bin/pic/stopclearbonus2.png'):
                    playstagefinish = True
                    t.click('bin/pic/stopclearbonus2.png', sleep=0.5)
                t.click('bin/pic/oklevelup.png', sleep=0.5)

                if speed_pic:
                    t.click(speed_pic, sleep=0.5)
                if t.found('bin/pic/playstage.png'):
                    for tx, ty in ((276, 476), (374, 476), (471, 479), (590, 468), (675, 454), (146, 469), (47, 46)):
                        t.tap(tx, ty, sleep=0.3, refresh=False)
                    t.snap()
                    bot_sleep(0.5)
                    continue

                if not playstagefinish:
                    if t.click('bin/pic/next.png', sleep=0.5):
                        continue
                    if t.click('bin/pic/start.png', sleep=0.5):
                        continue
                    node_pos = self._find_stage_node(t, stage_pics, scale_tpl=scale_tpl, scales=scales, scale_thresh=scale_thresh)
                    if node_pos:
                        t.tap(node_pos[0], node_pos[1], sleep=0.5)
                else:
                    if t.click('bin/pic/next.png', sleep=0.5):
                        bot_sleep(0.5)
                        continue
                    node_pos = self._find_stage_node(t, stage_pics, scale_tpl=scale_tpl, scales=scales, scale_thresh=scale_thresh)
                    if node_pos or t.found('bin/pic/stagechange.png'):
                        return True
                bot_sleep(0.5)
            except Exception as e:
                print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                bot_sleep(1)
        return False

    def _goto_main_stage_target(
        self,
        t,
        bot_num,
        stage_pics,
        area_pic=None,
        scale_tpl=None,
        scales=(),
        scale_thresh=0.88,
        swipe_pattern=(),
        max_loop=200,
        initial_area_selected=False,
        swipe_duration=600,
        swipe_sleep=0.35,
    ):
        """Open MAIN STAGE from lobby if needed and navigate fast to the target stage node."""
        area_selected = initial_area_selected
        swipe_idx = 0
        count_loop = 0
        while count_loop < max_loop and globals().get(f'sw_emu{bot_num}', False):
            count_loop += 1
            try:
                t.snap()
                if self._find_stage_node(t, stage_pics, scale_tpl=scale_tpl, scales=scales, scale_thresh=scale_thresh):
                    return True
                if t.found('bin/pic/mainstate.png'):
                    t.click('bin/pic/mainstate.png', sleep=0.6)
                    area_selected = False
                    swipe_idx = 0
                    continue

                on_map = (
                    t.found('bin/pic/stagechange.png')
                    or t.found('bin/pic/stagechange4.png')
                    or t.found('bin/pic/stagechange5.png')
                )
                if not on_map:
                    t.found_tap('bin/pic/unlock_advent.png', 747, 116, sleep=0.4)
                    t.found_tap('bin/pic/sale.png', 821, 47, sleep=0.4)
                    t.click('bin/pic/close_adv.png', sleep=0.4)
                    t.click('bin/pic/stopclearbonus2.png', sleep=0.4)
                    t.click('bin/pic/stopclearbonus.png', sleep=0.4)
                    t.click('bin/pic/oklevelup.png', sleep=0.4)
                    bot_sleep(0.35)
                    continue

                if area_pic and not area_selected:
                    if area_pic == 'bin/pic/stagechange3.png' and t.found('bin/pic/stagechange5.png') and not t.found('bin/pic/stagechange4.png'):
                        area_selected = True
                    else:
                        if not t.found('bin/pic/stagechange4.png') and t.found('bin/pic/stagechange.png'):
                            t.click('bin/pic/stagechange.png', sleep=0.6)
                        if t.found(area_pic):
                            t.click(area_pic, sleep=0.6)
                            area_selected = True
                            swipe_idx = 0
                            if self._find_stage_node(t, stage_pics, scale_tpl=scale_tpl, scales=scales, scale_thresh=scale_thresh):
                                return True
                        elif t.found('bin/pic/stagechange4.png'):
                            t.click('bin/pic/stagechange4.png', sleep=0.5)
                            area_selected = True

                if t.found('bin/pic/stagechange4.png'):
                    if area_pic and t.found(area_pic):
                        t.click(area_pic, sleep=0.6)
                        area_selected = True
                    else:
                        t.click('bin/pic/stagechange4.png', sleep=0.5)
                    if self._find_stage_node(t, stage_pics, scale_tpl=scale_tpl, scales=scales, scale_thresh=scale_thresh):
                        return True

                if swipe_pattern:
                    x1, y1, x2, y2 = swipe_pattern[swipe_idx % len(swipe_pattern)]
                    t.swipe(x1, y1, x2, y2, duration=swipe_duration, refresh=False)
                    swipe_idx += 1
                    bot_sleep(swipe_sleep)
                    if area_pic and swipe_idx >= len(swipe_pattern) * 8:
                        area_selected = False
                        swipe_idx = 0
                else:
                    bot_sleep(0.35)
            except Exception as e:
                print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                bot_sleep(1)
        return False

    def _dismiss_mission_modals(self, t):
        """Close Season Pass or reward dialogs; return 'line_login' when LINE-login-only notice appears."""
        is_line_login = t.found('bin/pic/passok.png')
        for pic in ('bin/pic/okpass.png', 'bin/pic/ok1.png', 'bin/pic/ok4.png', 'bin/pic/ok5.png'):
            if t.click(pic, sleep=0.6):
                return 'line_login' if is_line_login else 'closed'
        if is_line_login:
            t.tap(474, 361, sleep=0.6)
            return 'line_login'
        if t.found('bin/pic/passend.png'):
            t.tap(477, 497, sleep=0.6)
            return 'closed'
        if t.found('bin/pic/getreward.png'):
            t.tap(473, 409, sleep=0.6)
            return 'closed'
        return None

    def _find_claimable_mission_get(self, t, extra_blocked_bands=()):
        """Return top claimable yellow GET button while skipping LINE-account login reward rows."""
        bands = list(extra_blocked_bands)
        for _, y in t._find('bin/pic/pass_line_login.png', multi=True):
            bands.append((y - 15, y + 70))
        for _, y in t._find('bin/pic/pass_clear_badge.png', multi=True):
            bands.append((y - 50, y + 50))
        for _, y in t._find('bin/pic/passX.png', multi=True):
            bands.append((y - 55, y + 55))
        for gx, gy in t._find('bin/pic/get.png', multi=True):
            if not any(y_lo <= gy <= y_hi for y_lo, y_hi in bands):
                return (gx, gy)
        return None

    def _claim_main_mission_rewards(self, t, bot_num, max_loop=120):
        """Open MISSION & PASS and claim all active GET rewards across Daily, Weekly, and Special tabs."""
        entered = False
        count_loop = 0
        while count_loop < 50 and globals().get(f'sw_emu{bot_num}', False):
            count_loop += 1
            try:
                t.snap()
                if self._dismiss_mission_modals(t):
                    continue
                if t.found('bin/pic/pass2.png') or t.found('bin/pic/pass3.png'):
                    entered = True
                    break
                if t.click('bin/pic/menu_mission.png', sleep=1.0):
                    continue
                if t.click('bin/pic/pass1.png', sleep=1.0):
                    continue
                if t.found('bin/pic/stagechange4.png'):
                    t.click('bin/pic/stagechange4.png', sleep=0.5)
                if (
                    t.found('bin/pic/stagechange.png')
                    or t.found('bin/pic/stagechange5.png')
                    or t.found('bin/pic/mainstate.png')
                ):
                    t.tap(914, 44, sleep=0.8)
                    continue
                t.click('bin/pic/stopclearbonus2.png', sleep=0.5)
                t.click('bin/pic/stopclearbonus.png', sleep=0.5)
                t.click('bin/pic/oklevelup.png', sleep=0.5)
                t.click('bin/pic/next.png', sleep=0.5)
                bot_sleep(0.5)
            except Exception as e:
                print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                bot_sleep(1)

        if not entered:
            return False

        tabs = (
            ((235, 91), None),              # DAILY MISSION
            ((395, 91), None),              # WEEKLY MISSION
            ((556, 80), 'bin/pic/SM.png'),  # SPECIAL MISSION
        )
        for tab_pos, active_pic in tabs:
            if not globals().get(f'sw_emu{bot_num}', False):
                return False
            t.snap()
            self._dismiss_mission_modals(t)
            if not (active_pic and t.found(active_pic)):
                t.tap(tab_pos[0], tab_pos[1], sleep=0.6)

            scrolled = False
            idle_rounds = 0
            tab_loop = 0
            blocked_bands = []
            last_get_y = None
            while tab_loop < max_loop and globals().get(f'sw_emu{bot_num}', False):
                tab_loop += 1
                try:
                    t.snap()
                    modal_state = self._dismiss_mission_modals(t)
                    if modal_state:
                        if modal_state == 'line_login' and last_get_y is not None:
                            blocked_bands.append((last_get_y - 40, last_get_y + 40))
                        last_get_y = None
                        idle_rounds = 0
                        continue
                    if (
                        active_pic
                        and (t.found('bin/pic/pass2.png') or t.found('bin/pic/pass3.png'))
                        and not t.found(active_pic)
                    ):
                        t.tap(tab_pos[0], tab_pos[1], sleep=0.6)
                        continue
                    target_pos = self._find_claimable_mission_get(t, extra_blocked_bands=blocked_bands)
                    if target_pos:
                        gx, gy = target_pos
                        last_get_y = gy
                        t.tap(gx, gy, sleep=0.6)
                        idle_rounds = 0
                        continue
                    if idle_rounds == 0:
                        idle_rounds = 1
                        bot_sleep(0.4)
                        continue
                    if not scrolled:
                        scrolled = True
                        blocked_bands.clear()
                        last_get_y = None
                        t.swipe(560, 410, 560, 210, duration=600)
                        bot_sleep(0.5)
                        continue
                    break
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)

        return globals().get(f'sw_emu{bot_num}', False)

    def _run_play30_100_150_sequence(self, t, bot_num):
        """Play Stage 30 → 100 → 150 and claim MISSION GET rewards. Returns True on completion."""
        swipe_to_stage30 = (
            (120, 140, 520, 440),
            (67, 284, 438, 465),
            (480, 140, 480, 430),
            (680, 270, 220, 270),
        )
        swipe_near_100 = (
            (480, 120, 480, 440),
            (240, 270, 680, 270),
            (680, 270, 240, 270),
            (480, 430, 480, 130),
        )
        swipe_up_serpentine = (
            (480, 120, 480, 440),   # climb UP at center
            (240, 270, 660, 270),   # scan LEFT column at this height
            (820, 270, 140, 270),   # scan RIGHT column at this height
            (220, 120, 480, 440),   # climb UP and return to center (net x=0)
        )
        steps = [
            (
                'Stage 1: เข้า Main Stage และหาด่าน 30',
                'Stage 2: เล่นด่าน 30',
                ('bin/pic/30s.png', 'bin/pic/30s_map.png'),
                'bin/pic/stagechange3.png',
                'bin/pic/30s.png',
                (0.78, 0.85, 1.15),
                0.88,
                swipe_to_stage30,
                False,
                None,
                140,
            ),
            (
                'Stage 3: เปลี่ยนไปด่าน 100',
                'Stage 4: เล่นด่าน 100',
                ('bin/pic/100s.png',),
                'bin/pic/stagechange2.png',
                'bin/pic/100s.png',
                (0.72, 0.85, 1.15),
                0.88,
                swipe_near_100,
                False,
                'bin/pic/speedx23.png',
                200,
            ),
            (
                'Stage 5: เปลี่ยนไปด่าน 150',
                'Stage 6: เล่นด่าน 150',
                ('bin/pic/150s.png',),
                'bin/pic/stagechange2.png',
                'bin/pic/150s.png',
                (0.50, 0.72, 0.85, 1.15),
                0.90,
                swipe_up_serpentine,
                False,
                'bin/pic/speedx22.png',
                200,
            ),
        ]
        for nav_label, play_label, stage_pics, area_pic, scale_tpl, scales, scale_thresh, swipe_pattern, skip_initial_area, speed_pic, max_loop in steps:
            if not globals().get(f'sw_emu{bot_num}', False):
                return False
            set_stage(nav_label)
            if not self._goto_main_stage_target(
                t, bot_num, stage_pics,
                area_pic=area_pic, scale_tpl=scale_tpl, scales=scales, scale_thresh=scale_thresh,
                swipe_pattern=swipe_pattern, initial_area_selected=skip_initial_area,
            ):
                return False
            set_stage(play_label)
            if not self._play_main_stage(
                t, bot_num, stage_pics,
                scale_tpl=scale_tpl, scales=scales, scale_thresh=scale_thresh, speed_pic=speed_pic, max_loop=max_loop,
            ):
                return False

        set_stage('Stage 7: ไปหน้า MISSION และกด GET รับของ')
        return bool(self._claim_main_mission_rewards(t, bot_num))

    def loginR_play30_100_150(self, devicsX, bot_num):
        """เข้า Main Stage แล้วเล่นด่าน 30 → 100 → 150 จนจบ จากนั้นไปหน้า MISSION กด GET รับของ"""
        client = AdbClient()
        dv = track_device(client.device(devicsX))
        if not dv:
            return

        start_bot_watchdog(checkretry.check_retry_play2, dv, name="BOT")
        t = tooladb(dv, bot_num=bot_num)

        if not self._run_play30_100_150_sequence(t, bot_num):
            return

        set_stage('เสร็จสิ้น: เล่นด่าน 30 100 150 และรับของ MISSION ครบแล้ว')
        return "READY_DONE"

    def loginfast_play30_100_150(self, devicsX, bot_num):
        """ล็อคอินไว แล้วเล่นด่าน 30 → 100 → 150 และกดรับของ MISSION ต่อเนื่องอัตโนมัติ"""
        client = AdbClient()
        dv = track_device(client.device(devicsX))
        if not dv:
            return

        # check_retry_play kicks back out of MAIN STAGE via main.png -> use check_retry_play2
        start_bot_watchdog(checkretry.check_retry_play2, dv, name="BOT")
        t = tooladb(dv, bot_num=bot_num)

        self.autostart2(devicsX, bot_num)

        set_stage('Stage 1: ย้ายไฟล์จาก backup')
        stop_program = 0
        while globals().get(f'sw_emu{bot_num}', False):
            process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
            os.makedirs(process_dir, exist_ok=True)
            login_fail_dir = os.path.join(OUTPUT_DIR, "login_fail")
            os.makedirs(login_fail_dir, exist_ok=True)

            if _is_reboot_pending(devicsX):
                _execute_pending_reboot(devicsX)
                try:
                    _adb = AdbClient()
                    dv = track_device(_adb.device(devicsX))
                    t = tooladb(dv, bot_num=bot_num)
                except Exception as e:
                    print(f"[BOT {bot_num}] reconnect failed: {e}")
                    continue

            dv.shell("am force-stop com.linecorp.LGRGS")
            bot_sleep(1)

            next_file, stop_program, do_continue, do_return = self._setup_next_file(
                dv, devicsX, bot_num, stop_program, process_dir
            )
            if do_return:
                return "READY_DONE"
            if do_continue:
                continue

            status = self._run_loginfast_login(t, dv, bot_num, next_file, move_on_login=False)
            if status == 'stopped':
                return
            if status == 'timeout':
                self.safe_move_file(next_file, INPUT_DIR)
                continue
            if status == 'fail':
                self.safe_move_file(next_file, login_fail_dir)
                _notify(f"❌ BOT {bot_num}: Login ล้มเหลว → {os.path.basename(next_file)}")
                self.autostart2(devicsX, bot_num)
                continue

            if not self._run_play30_100_150_sequence(t, bot_num):
                if not globals().get(f'sw_emu{bot_num}', False):
                    return
                self.safe_move_file(next_file, INPUT_DIR)
                continue

            self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_success"))
            set_stage('เสร็จสิ้นรอบ: ล็อคอิน + ด่าน 30/100/150 + MISSION สำเร็จ')

        config = _read_config_cached()

        process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
        os.makedirs(process_dir, exist_ok=True)

        client = AdbClient()
        dv = track_device(client.device(devicsX))
        if not dv:
            return

        retry_play_thread = start_bot_watchdog(checkretry.check_retry_play2, dv, name="BOT")
        t = tooladb(dv, bot_num=bot_num)

        self.autostart2(devicsX, bot_num)

        # ─── Stage 1: เคลียร์ไฟล์ค้าง + ดึงไฟล์ใหม่ ───────────────────────────
        set_stage('Stage 1: เคลียร์ไฟล์ค้าง + ดึงไฟล์ใหม่ ───────────────────────────')
        stop_program = 0
        while globals().get(f'sw_emu{bot_num}', False):
            if _is_reboot_pending(devicsX):
                _execute_pending_reboot(devicsX)
                try:
                    _adb = AdbClient()
                    dv = track_device(_adb.device(devicsX))
                    t = tooladb(dv, bot_num=bot_num)
                except Exception as e:
                    print(f"[BOT {bot_num}] reconnect failed: {e}")
                    continue

            restart = False
            process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
            login_fail_dir = os.path.join(OUTPUT_DIR, "login_fail")
            os.makedirs(login_fail_dir, exist_ok=True)

            for filename in os.listdir(process_dir):
                file_path = os.path.join(process_dir, filename)
                if os.path.isfile(file_path):
                    self.safe_move_file(file_path, login_fail_dir)

            dv.shell("am force-stop com.linecorp.LGRGS")
            bot_sleep(1)

            next_file, stop_program, do_continue, do_return = self._setup_next_file(
                dv, devicsX, bot_num, stop_program, process_dir
            )
            if do_return:
                return "READY_DONE"
            if do_continue:
                continue

            login_lrg = self.login_loop(t, dv, bot_num, max_loop=100)
            if login_lrg == 'restart' or login_lrg is False:
                self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))
                if login_lrg == 'restart':
                    _notify(f"❌ BOT {bot_num}: Login ล้มเหลว → {os.path.basename(next_file)}")
                self.autostart2(devicsX, bot_num)  # ใช้ self เดิม
                continue

            # ─── Stage 3: play 150s ───────────────────────────────────────────────
            set_stage('Stage 3: play 150s ───────────────────────────────────────────────')
            playstagefinish = False
            count_loop = 0
            while count_loop < 200 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()

                    if t.found('bin/pic/stopclearbonus.png'):
                        break

                    t.click('bin/pic/mainstate.png', sleep=0.5)

                    if t.found('bin/pic/win.png'):
                        playstagefinish = True
                        t.click('bin/pic/win.png', sleep=0.5)

                    if not playstagefinish and t.found('bin/pic/150s.png'):
                        t.click('bin/pic/150s.png', sleep=0.5)

                    if playstagefinish and t.found('bin/pic/150s.png'):
                        break

                    t.click('bin/pic/next.png',          sleep=0.5)
                    t.click('bin/pic/speedx22.png',       sleep=0.5)
                    t.click('bin/pic/start.png',          sleep=0.0)
                    t.click('bin/pic/oklevelup.png',      sleep=0.5)
                    t.click('bin/pic/stopclearbonus2.png',sleep=0.5)

                    if t.found('bin/pic/playstage.png'):
                        t.tap(276, 476, sleep=0.3)
                        t.tap(374, 476, sleep=0.3)
                        t.tap(471, 479, sleep=0.3)
                        t.tap(590, 468, sleep=0.3)
                        t.tap(675, 454, sleep=0.3)
                        t.tap(146, 469, sleep=0.3)
                        t.tap(47,  46)
                        t.snap()

                    bot_sleep(0.5)

                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue
            if count_loop >= 200:
                continue

            # ─── Stage 4: เปลี่ยนไป 100s ─────────────────────────────────────────
            set_stage('Stage 4: เปลี่ยนไป 100s ─────────────────────────────────────────')
            count_loop = 0
            while count_loop < 200 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()

                    if t.found('bin/pic/stagechange.png'):
                        t.click('bin/pic/stagechange.png', sleep=1)

                    t.snap()
                    if t.found('bin/pic/stagechange4.png'):
                        t.tap(786, 402, sleep=1)

                    t.snap()
                    if t.found('bin/pic/100s.png'):
                        break

                    bot_sleep(0.5)

                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue
            if count_loop >= 200:
                continue

            # ─── Stage 5: play 100s ───────────────────────────────────────────────
            set_stage('Stage 5: play 100s ───────────────────────────────────────────────')
            playstagefinish = False
            count_loop = 0
            while count_loop < 200 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()

                    if t.found('bin/pic/stopclearbonus.png'):
                        break

                    t.click('bin/pic/mainstate.png', sleep=0.5)

                    if not playstagefinish and t.found('bin/pic/100s.png'):
                        t.click('bin/pic/100s.png', sleep=0.5)

                    if playstagefinish and t.found('bin/pic/100s.png'):
                        break

                    t.click('bin/pic/next.png', sleep=0.5)

                    if t.found('bin/pic/win.png'):
                        playstagefinish = True
                        t.click('bin/pic/win.png', sleep=0.5)

                    t.click('bin/pic/speedx23.png',       sleep=0.5)
                    t.click('bin/pic/oklevelup.png',      sleep=0.5)
                    t.click('bin/pic/start.png',          sleep=1)
                    t.click('bin/pic/stopclearbonus2.png',sleep=0.5)

                    if t.found('bin/pic/playstage.png'):
                        t.tap(276, 476, sleep=0.3)
                        t.tap(374, 476, sleep=0.3)
                        t.tap(471, 479, sleep=0.3)
                        t.tap(590, 468, sleep=0.3)
                        t.tap(675, 454, sleep=0.3)
                        t.tap(146, 469)
                        t.snap()

                    bot_sleep(0.5)

                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue
            if count_loop >= 200:
                continue

            # ─── Stage 6: เปลี่ยนไป 30s ──────────────────────────────────────────
            set_stage('Stage 6: เปลี่ยนไป 30s ──────────────────────────────────────────')
            count_loop = 0
            while count_loop < 200 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()

                    if t.found('bin/pic/stagechange.png'):
                        t.click('bin/pic/stagechange.png', sleep=1)

                    t.snap()
                    if t.found('bin/pic/stagechange4.png'):
                        t.tap(784, 446, sleep=1)

                    t.snap()
                    if t.found('bin/pic/stagechange5.png'):
                        break

                    bot_sleep(0.5)

                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue
            if count_loop >= 200:
                continue

            # ─── Stage 7: หา 30s (swipe) ─────────────────────────────────────────
            set_stage('Stage 7: หา 30s (swipe) ─────────────────────────────────────────')
            count_loop = 0
            while count_loop < 200 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found('bin/pic/30s.png'):
                        bot_sleep(0.5)
                        break

                    bot_sleep(1)
                    t.swipe(67, 284, 438, 465, duration=1000)
                    bot_sleep(1.5)

                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue
            if count_loop >= 200:
                continue

            # ─── Stage 8: play 30s ────────────────────────────────────────────────
            set_stage('Stage 8: play 30s ────────────────────────────────────────────────')
            playstagefinish = False
            count_loop = 0
            while count_loop < 140 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()

                    if t.found('bin/pic/stopclearbonus.png'):
                        break

                    t.click('bin/pic/mainstate.png', sleep=0.5)

                    if not playstagefinish and t.found('bin/pic/30s.png'):
                        t.click('bin/pic/30s.png', sleep=0.5)

                    if playstagefinish and t.found('bin/pic/30s.png'):
                        break

                    t.click('bin/pic/next.png',  sleep=0.5)
                    t.click('bin/pic/start.png', sleep=1)

                    if t.found('bin/pic/win.png'):
                        playstagefinish = True
                        t.click('bin/pic/win.png', sleep=0.5)

                    t.click('bin/pic/oklevelup.png',      sleep=0.5)
                    t.click('bin/pic/stopclearbonus2.png',sleep=0.5)

                    if t.found('bin/pic/playstage.png'):
                        t.tap(276, 476, sleep=0.3)
                        t.tap(374, 476, sleep=0.3)
                        t.tap(471, 479, sleep=0.3)
                        t.tap(590, 468, sleep=0.3)
                        t.tap(675, 454, sleep=0.3)
                        t.tap(146, 469)
                        t.snap()

                    bot_sleep(0.5)

                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue
            if count_loop >= 140:
                continue

            # ─── Stage 9: go pass ─────────────────────────────────────────────────
            set_stage('Stage 9: go pass ─────────────────────────────────────────────────')
            count_loop = 0
            while count_loop < 140 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()

                    t.click('bin/pic/V.png', sleep=0.5)

                    if t.found('bin/pic/V2.png'):
                        t.tap(903, 196, sleep=0.5)
                        t.snap()

                    t.click('bin/pic/okpass.png', sleep=0.5)

                    t.snap()
                    if t.found('bin/pic/pass1.png') or t.found('bin/pic/pass2.png'):
                        break

                    bot_sleep(0.5)

                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue
            if count_loop >= 140:
                continue

            # ─── Stage 10: pass จนกด SM ───────────────────────────────────────────
            set_stage('Stage 10: pass จนกด SM ───────────────────────────────────────────')
            count_loop = 0
            while count_loop < 140 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()

                    if t.found('bin/pic/SM.png'):
                        break

                    t.click('bin/pic/pass1.png', sleep=0.5)
                    t.click('bin/pic/pass2.png', sleep=0.5)

                    if t.found('bin/pic/pass3.png'):
                        t.tap(556, 78, sleep=0.5)
                        t.snap()

                    t.click('bin/pic/ok4.png', sleep=0.5)

                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue
            if count_loop >= 140:
                continue

            # ─── Stage 11: รับบี้ทั้งหมด ─────────────────────────────────────────
            set_stage('Stage 11: รับบี้ทั้งหมด ─────────────────────────────────────────')
            count_loop = 0
            while count_loop < 140 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()

                    t.click_avoid_zone('bin/pic/get.png', zone=(719, 119, 865, 228), sleep=0.5)
                    t.click('bin/pic/ok5.png', sleep=0.5)

                    t.snap()
                    endpass_pics = [
                        'bin/pic/endpass1.png',
                        'bin/pic/endpass2.png',
                        'bin/pic/endpass3.png',
                        'bin/pic/endpass4.png',
                        'bin/pic/endpass5.png',
                        'bin/pic/endpass6.png',
                        'bin/pic/endpass7.png',
                    ]
                    if t.found_any(*endpass_pics):
                        self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_success"))
                        break

                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue
            if count_loop >= 140:
                continue

    #####    #####    #####    #####    #####    #####    #####    #####    #####    #####
    def _login_gear_random_core(self, devicsX, bot_num,
                               use_count: bool = False,
                               onemore_pic: str = 'bin/pic/onemore.png'):

        process_dir = os.path.join("bin", "process", f"bot{bot_num}")
        os.makedirs(process_dir, exist_ok=True)

        client = AdbClient()
        dv = track_device(client.device(devicsX))
        if not dv:
            return

        retry_play_thread = start_bot_watchdog(checkretry.check_retry_play, dv, name="BOT")

        self.autostart2(devicsX, bot_num)
        t = tooladb(dv, bot_num=bot_num)

        stop_program = 0
        while globals().get(f'sw_emu{bot_num}', False):
            restart = False
            config = _read_config_cached()
            gachaselect = config.getint('SETTINGS', 'gachaselect')
            herowant = config.getint('SETTINGS', 'gearwant')
            open_logscan = config.getboolean('SETTINGS', 'log_scan', fallback=True)
            success_log = config.getboolean('SETTINGS', 'log_succes', fallback=True)
            count_random = config.getint('SETTINGS', 'count_random') if use_count else None

            process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
            login_fail_dir = os.path.join(OUTPUT_DIR, "login_fail")
            os.makedirs(login_fail_dir, exist_ok=True)

            dv.shell("am force-stop com.linecorp.LGRGS")
            bot_sleep(1)
            dv.shell("am force-stop com.android.gallery3d")

            next_file, stop_program, do_continue, do_return = self._setup_next_file(
                dv, devicsX, bot_num, stop_program, process_dir
            )
            if do_return:
                return "READY_DONE"
            if do_continue:
                continue

            login_lrg = self.login_loop(t, dv, bot_num, max_loop=100)
            if login_lrg == 'restart' or login_lrg is False:
                self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))
                if login_lrg == 'restart':
                    _notify(f"❌ BOT {bot_num}: Login ล้มเหลว → {os.path.basename(next_file)}")
                self.autostart2(devicsX, bot_num)
                continue

            box_main = self.take_item_gbox(t, dv, bot_num, max_loop=100)
            if not box_main:
                self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))
                self.autostart2(devicsX, bot_num)
                continue

            # Stage 4: ไปหน้ากาชา
            set_stage('Stage 4: ไปหน้ากาชา')
            count_loop = 0
            while count_loop < 150 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    t.click("bin/pic/okgem.png")
                    self._click_lobby_gacha(t)
                    t.found_tap('bin/pic/gbox3.png', 475, 360)
                    t.found_tap('bin/pic/gbox4.png', 475, 360)
                    t.found_tap('bin/pic/gbox6.png', 803, 35)
                    if t.found('bin/pic/gacha2.png'):
                        break
                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue

            bot_sleep(2.5)
            t.snap()
            t.click('bin/pic/okgem.png')
            t.click('bin/pic/okgem.png')
            dv.shell("input tap 804 84")

            gacha_fixed = {1: (750, 180), 2: (747, 309), 3: (740, 382)}
            if gachaselect in gacha_fixed:
                t.tap(*gacha_fixed[gachaselect])
            elif 4 <= gachaselect <= 7:
                count_loop = 0
                while count_loop < 60:
                    count_loop += 1
                    t.snap()
                    if t.click(f'bin/pic/gachaselect/gacha{gachaselect}.png'):
                        break
                    bot_sleep(1)
                    t.swipe(796, 166, 796, 115, 1000)
                    bot_sleep(1.5)

            # Stage 5: สุ่มgear
            set_stage('Stage 5: สุ่มgear')
            kwargs = {} if count_random is None else {'count_random': count_random}
            hero_names, success_images = self.gear_scan_loop(
                t, dv, bot_num, config, onemore_pic=onemore_pic, **kwargs
            )
            self._save_gear_result_and_notify_gear(next_file, hero_names, success_images, bot_num, devicsX, config)

    def Login_GearRandom_normal(self, devicsX, bot_num):
        return self._login_gear_random_core(devicsX, bot_num, use_count=False)

    def Login_GearRandom_Count(self, devicsX, bot_num):
        return self._login_gear_random_core(devicsX, bot_num, use_count=True)

    def Login_GearRandom_Count_200R(self, devicsX, bot_num):

        process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
        os.makedirs(process_dir, exist_ok=True)
                       
        adbs = AdbClient()
        dv = track_device(adbs.device(devicsX))
        if not dv:
            return
        
        retry_play_thread = start_bot_watchdog(checkretry.check_retry_play, dv, name="BOT")  # [PATCH] watchdog
        t = tooladb(dv, bot_num=bot_num)
        self.autostart2(devicsX, bot_num)
        stop_program = 0
        while globals().get(f'sw_emu{bot_num}', False):
            config = _read_config_cached()
            gachaselect = config.getint('SETTINGS', 'gachaselect')
            count_random = config.getint('SETTINGS', 'count_random')
            process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
            os.makedirs(process_dir, exist_ok=True)

            if _is_reboot_pending(devicsX):
                _execute_pending_reboot(devicsX)
                try:
                    _adb = AdbClient()
                    dv = track_device(_adb.device(devicsX))
                    t = tooladb(dv, bot_num=bot_num)
                except Exception as e:
                    print(f"[BOT {bot_num}] reconnect failed: {e}")
                    continue

            dv.shell("am force-stop com.linecorp.LGRGS")
            bot_sleep(1)

            restart = False
            process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
            login_fail_dir = os.path.join(OUTPUT_DIR, "login_fail")
            os.makedirs(login_fail_dir, exist_ok=True)

            next_file, stop_program, do_continue, do_return = self._setup_next_file(
                dv, devicsX, bot_num, stop_program, process_dir
            )
            if do_return:
                return "READY_DONE"
            if do_continue:
                continue

            login_lrg = self.login_loop(t, dv, bot_num, max_loop=100)
            if login_lrg == 'restart' or login_lrg is False:
                self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))
                if login_lrg == 'restart':
                    _notify(f"❌ BOT {bot_num}: Login ล้มเหลว → {os.path.basename(next_file)}")
                self.autostart2(devicsX, bot_num)  # ใช้ self เดิม
                continue


            # Stage 3: ไป pass จนกด SM
            set_stage('Stage 3: ไป pass จนกด SM')
            count_loop = 0
            while count_loop < 150 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found('bin/pic/SM.png'):break
                    t.click_all_found("bin/pic/pass1.png",'bin/pic/pass2.png',"bin/pic/ok4.png")
                    t.found_tap('bin/pic/pass3.png',556,78)
                    t.found_tap('bin/pic/gbox2.png',549,356)
                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue
            if count_loop >= 150:
                continue 

            # Stage 4: รับบี้
            set_stage('Stage 4: รับบี้')
            count_loop = 0
            while count_loop < 150 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:

                    t.snap()
                    t.click('bin/pic/SM.png')
                    t.click_all_found("bin/pic/pass1.png","bin/pic/ok4.png")
                    t.found_tap('bin/pic/pass3.png',556,78)
                    t.found_tap('bin/pic/gbox2.png',549,356)
                    t.found_tap('bin/pic/passclear.png',788,156)
                    if t.found_any("bin/pic/endpass1.png",'bin/pic/endpass2.png','bin/pic/endpass3.png','bin/pic/endpass4.png','bin/pic/endpass5.png','bin/pic/endpass6.png','bin/pic/endpass7.png'):break
                    t.click('bin/pic/ok5.png')
                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue
            if count_loop >= 150:
                continue 

            # Stage 5: กดออก pass จนเจอ main
            set_stage('Stage 5: กดออก pass จนเจอ main')
            count_loop = 0
            while count_loop < 150 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()

                    if t.found('bin/pic/mainstate.png'):break

                    if t.found_any("bin/pic/endpass1.png","bin/pic/endpass2.png","bin/pic/endpass3.png","bin/pic/endpass4.png","bin/pic/endpass5.png","bin/pic/endpass6.png","bin/pic/endpass7.png"):
                        t.tap(27, 28)

                    t.click('bin/pic/cancel.png')
                    t.click('bin/pic/x.png')

                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")

                except Exception as e:
                    print(f"[BOT {bot_num}] Error: {str(e)}")
                    bot_sleep(1)
                    return
            if count_loop >= 150:
                continue 
            
            box_main = self.take_item_gbox(t, dv, bot_num, max_loop=100)
            if not box_main:
                self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))
                self.autostart2(devicsX, bot_num)
                continue

            # Stage 4: ไปหน้ากาชา
            set_stage('Stage 4: ไปหน้ากาชา')
            count_loop = 0
            while count_loop < 150 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found('bin/pic/gear5.png'):
                        break
                    t.click('bin/pic/okgem.png')
                    t.click('bin/pic/gear4.png')
                    self._click_lobby_gacha(t)
                    t.found_tap('bin/pic/gbox3.png', 475, 360)
                    t.found_tap('bin/pic/gbox4.png', 475, 360)
                    t.found_tap('bin/pic/gbox6.png', 803, 35)
                except Exception as e:
                    print(f"[BOT {bot_num}] Error: {str(e)}")
                    bot_sleep(1)
                    return
            if count_loop >= 150:
                continue

            bot_sleep(2.5)
            t.snap()
            t.click('bin/pic/okgem.png')
            dv.shell("input tap 804 84")

            gacha_fixed = {1: (750,180), 2: (747,309), 3: (740,382)}
            if gachaselect in gacha_fixed:
                t.tap(*gacha_fixed[gachaselect])
            elif 4 <= gachaselect <= 7:
                count_loop = 0
                while count_loop < 60:
                    count_loop += 1
                    t.snap()
                    if t.click(f'bin/pic/gachaselect/gacha{gachaselect}.png'):
                        break
                    bot_sleep(1)
                    t.swipe(796,166,796,115,1000)
                    bot_sleep(1.5)

            hero_names        = []
            success_images    = []
            count_loop        = 0
            max_ocr_attempts  = int(config.get('SETTINGS', 'max_loop', fallback=10))
            open_logscan      = config.getboolean('SETTINGS', 'log_scan',    fallback=True)
            success_log       = config.getboolean('SETTINGS', 'log_succes',  fallback=True)
            herowant          = int(config.get('SETTINGS', 'gearwant', fallback=1))
            hero_found        = False
            count_Check       = 0
            onemore_ready     = False

            while count_loop < 130 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()

                    if t.click('bin/pic/cancel1.png', refresh=False):
                        break

                    if count_Check == count_random:
                        break

                    # ── 3. gacha6 (เฉพาะ 200R) ──
                    if t.found('bin/pic/gacha6.png'):
                        t.click('bin/pic/gacha6.png', sleep=0.5, refresh=False)
                    bot_sleep(1)

                    t.snap()

                    # ── 4. gear3 → tap 481,362 ──
                    t.found_tap('bin/pic/gear3.png', 481, 362, sleep=0.5, refresh=False)

                    t.snap()

                    # ── 5. gear6 → set onemore_ready ──
                    if t.found('bin/pic/gear6.png'):
                        onemore_ready = True
                        t.tap(551, 401, sleep=0.5, refresh=False)

                    if count_Check == count_random:
                        break

                    t.snap()

                    # ── 7. OCR block (onemore2 + onemore_ready) ──
                    if onemore_ready and t.found('bin/pic/onemore2.png'):
                        t.snap()
                        t.found_tap('bin/pic/GMP.png', 478, 361, sleep=1.0, refresh=False)

                        ocr_attempts = 0
                        hero_found   = False

                        while ocr_attempts < max_ocr_attempts:
                            ocr_attempts += 1
                            t.snap()

                            # crop เดียวกับ gear_scan_loop
                            cropped_bgr = t.img[334:398, 191:438]
                            _, _, _, texts_only = ocr_multiple_versions_gear(cropped_bgr)

                            if not texts_only:
                                if open_logscan:
                                    print(f"{Fore.YELLOW}[BOT {bot_num}] OCR can't found (Times {ocr_attempts}){Style.RESET_ALL}")
                                bot_sleep(0.1)
                                continue

                            all_detected_text = " | ".join(texts_only)
                            counter = Counter(texts_only)
                            most_common_text, cnt = counter.most_common(1)[0]
                            if open_logscan:
                                print(f"{Fore.CYAN}[BOT {bot_num}] Scan Times {ocr_attempts}: {all_detected_text} ({cnt} vote for '{most_common_text}'){Style.RESET_ALL}")

                            found_name = self._check_gear_in_ocr(
                                config, herowant, texts_only, bot_num, open_logscan, success_log
                            )
                            if found_name:
                                hero_found = True
                                hero_names.append(found_name)
                                print(f"{Fore.GREEN}★ [FOUND GEAR] {found_name}{Style.RESET_ALL}")
                                _increment_stats_json("gears", found_name)
                                try:
                                    os.makedirs('bin/logs', exist_ok=True)
                                    temp_img_path = f"bin/logs/bot_{bot_num}_gear_{found_name}.png"
                                    cv2.imwrite(temp_img_path, t.img)
                                    success_images.append(temp_img_path)
                                except Exception as e:
                                    print(f"Error saving temp image: {e}")
                                onemore_ready = False
                                break

                            bot_sleep(0.1)

                        if not hero_found:
                            onemore_ready = False
                        if not hero_found and open_logscan:
                            print(f"{Fore.YELLOW}[BOT {bot_num}] No Found Gear before Try {max_ocr_attempts} Times.{Style.RESET_ALL}")

                    bot_sleep(1)

                    # ── 8. gear3 ท้าย loop ──
                    t.snap()
                    t.found_tap('bin/pic/gear3.png', 481, 362, sleep=0.5, refresh=False)

                    # ── 9. onemore2 (!onemore_ready) → set onemore_ready ──
                    t.snap()
                    if not onemore_ready and t.found('bin/pic/onemore2.png'):
                        onemore_ready = True
                        t.click('bin/pic/onemore2.png', sleep=0.5, refresh=False)

                    if count_Check == count_random:
                        break

                    # ── 11. onemore → นับและกด ──
                    t.snap()
                    if t.found('bin/pic/onemore.png'):
                        count_Check += 1
                        t.click('bin/pic/onemore.png', sleep=0.5, refresh=False)

                except Exception as e:
                    print(f"[BOT {bot_num}] Error: {str(e)}")
                    globals()[f'sw_emu{bot_num}'] = False
                    return
            if count_loop >= 130:
                continue

            # ★★★★★ จบ Stage 5 แล้ว ทำการเก็บไฟล์ ★★★★★
            set_stage('Stage 5 แล้ว ทำการเก็บไฟล์ ★★★★★')
            hero_name_str = "_".join(hero_names) if hero_names else ""

            try:
                if hero_name_str:
                    found_dir = os.path.join("outputID", "found_gear")
                else:
                    found_dir = os.path.join("outputID", "no_gear")

                os.makedirs(found_dir, exist_ok=True)

                source_file = next_file
                original_name = os.path.basename(source_file)
                filename, ext = os.path.splitext(original_name)

                if hero_name_str:
                    new_filename = f"{hero_name_str}_{filename}{ext}"
                else:
                    new_filename = original_name  

                final_path = os.path.join(found_dir, new_filename)

                if os.path.exists(source_file):
                    shutil.move(source_file, final_path)

                    if open_logscan:
                        if hero_name_str:
                            print(f"{Fore.GREEN}✓ BOT {bot_num} Saved: {hero_name_str} -> {new_filename}{Style.RESET_ALL}")
                        else:
                            print(f"{Fore.YELLOW}✓ BOT {bot_num} Saved: No Gear -> {new_filename}{Style.RESET_ALL}")

            except Exception as e:
                print(f"{Fore.RED}✗ Error saving file: {e}{Style.RESET_ALL}")
            webhook_url = config.get('link', 'discord_webhook', fallback='0').strip()

            if webhook_url != '0' and webhook_url != '' and len(hero_names) > 0:
                try:
                    saved_filename = os.path.basename(final_path) 
                    
                    hero_found_list = " , ".join(hero_names)
                    
                    header_msg = (
                        f"🏆 **[BOT {bot_num}] MISSION COMPLETE!**\n"
                        f"👤 **Hero Found:** `{hero_found_list}`\n"
                        f"📂 **FileName:** `{saved_filename}`\n"
                        f"📱 **Device:** `{devicsX}`"
                    )

                    if success_images:
                        first_img = success_images[0]
                        send_discord_webhook(webhook_url, header_msg, first_img)

                        if len(success_images) > 1:
                            for extra_img in success_images[1:]:
                                hero_label = os.path.basename(extra_img).split('_')[-1].replace('.png', '')
                                send_discord_webhook(webhook_url, f"🖼️ ExtraShot [BOT {bot_num}]: `{hero_label}`", extra_img)
                    else:
                        send_discord_webhook(webhook_url, header_msg)

                    for img in success_images:
                        if os.path.exists(img):
                            try: os.remove(img)
                            except: pass
                    success_images.clear()

                except Exception as e:
                    print(f"Discord Final Summary Error: {e}")

    def login_randomGear_takepass(self, devicsX, bot_num):

        process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
        os.makedirs(process_dir, exist_ok=True)
                       
        adbs = AdbClient()
        dv = track_device(adbs.device(devicsX))
        if not dv:
            return
        
        retry_play_thread = start_bot_watchdog(checkretry.check_retry_play, dv, name="BOT")  # [PATCH] watchdog
        t = tooladb(dv, bot_num=bot_num)
        self.autostart2(devicsX, bot_num)
        stop_program = 0
        while globals().get(f'sw_emu{bot_num}', False):
            config = _read_config_cached()
            gachaselect = config.getint('SETTINGS', 'gachaselect')
            process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
            os.makedirs(process_dir, exist_ok=True)

            if _is_reboot_pending(devicsX):
                _execute_pending_reboot(devicsX)
                try:
                    _adb = AdbClient()
                    dv = track_device(_adb.device(devicsX))
                    t = tooladb(dv, bot_num=bot_num)
                except Exception as e:
                    print(f"[BOT {bot_num}] reconnect failed: {e}")
                    continue

            dv.shell("am force-stop com.linecorp.LGRGS")
            bot_sleep(1)

            restart = False
            process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
            login_fail_dir = os.path.join(OUTPUT_DIR, "login_fail")
            os.makedirs(login_fail_dir, exist_ok=True)

            next_file, stop_program, do_continue, do_return = self._setup_next_file(
                dv, devicsX, bot_num, stop_program, process_dir
            )
            if do_return:
                return "READY_DONE"
            if do_continue:
                continue

            login_lrg = self.login_loop(t, dv, bot_num, max_loop=100)
            if login_lrg == 'restart' or login_lrg is False:
                self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))
                if login_lrg == 'restart':
                    _notify(f"❌ BOT {bot_num}: Login ล้มเหลว → {os.path.basename(next_file)}")
                self.autostart2(devicsX, bot_num)  # ใช้ self เดิม
                continue


            # Stage 3: ไป pass จนกด SM
            set_stage('Stage 3: ไป pass จนกด SM')
            count_loop = 0
            while count_loop < 150 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found('bin/pic/SM.png'):break
                    t.click_all_found("bin/pic/pass1.png",'bin/pic/pass2.png',"bin/pic/ok4.png")
                    t.found_tap('bin/pic/pass3.png',556,78)
                    t.found_tap('bin/pic/gbox2.png',549,356)
                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue
            if count_loop >= 150:
                continue 

            # Stage 4: รับบี้
            set_stage('Stage 4: รับบี้')
            count_loop = 0
            while count_loop < 150 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:

                    t.snap()
                    t.click('bin/pic/SM.png')
                    t.click_avoid_zone('bin/pic/get.png', zone=(719, 119, 865, 228), sleep=0.5)
                    t.click_all_found("bin/pic/pass1.png","bin/pic/ok4.png")
                    t.found_tap('bin/pic/pass3.png',556,78)
                    t.found_tap('bin/pic/gbox2.png',549,356)
                    t.found_tap('bin/pic/passclear.png',788,156)
                    if t.found_any("bin/pic/endpass1.png",'bin/pic/endpass2.png','bin/pic/endpass3.png','bin/pic/endpass4.png','bin/pic/endpass5.png','bin/pic/endpass6.png','bin/pic/endpass7.png'):break
                    t.click('bin/pic/ok5.png')
                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue
            if count_loop >= 150:
                continue 

            # Stage 5: กดออก pass จนเจอ main
            set_stage('Stage 5: กดออก pass จนเจอ main')
            count_loop = 0
            while count_loop < 150 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()

                    if t.found('bin/pic/mainstate.png'):break

                    if t.found_any("bin/pic/endpass1.png","bin/pic/endpass2.png","bin/pic/endpass3.png","bin/pic/endpass4.png","bin/pic/endpass5.png","bin/pic/endpass6.png","bin/pic/endpass7.png"):
                        t.tap(27, 28)

                    t.click('bin/pic/cancel.png')
                    t.click('bin/pic/x.png')

                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")

                except Exception as e:
                    print(f"[BOT {bot_num}] Error: {str(e)}")
                    bot_sleep(1)
                    return
            if count_loop >= 150:
                continue 
            
            box_main = self.take_item_gbox(t, dv, bot_num, max_loop=100)
            if not box_main:
                self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))
                self.autostart2(devicsX, bot_num)
                continue

            # Stage 4: ไปหน้ากาชา
            set_stage('Stage 4: ไปหน้ากาชา')
            count_loop = 0
            while count_loop < 150 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found('bin/pic/gear5.png'):
                        break
                    t.click('bin/pic/okgem.png')
                    t.click('bin/pic/gear4.png')
                    self._click_lobby_gacha(t)
                    t.found_tap('bin/pic/gbox3.png', 475, 360)
                    t.found_tap('bin/pic/gbox4.png', 475, 360)
                    t.found_tap('bin/pic/gbox6.png', 803, 35)
                except Exception as e:
                    print(f"[BOT {bot_num}] Error: {str(e)}")
                    bot_sleep(1)
                    return
            if count_loop >= 150:
                continue

            bot_sleep(2.5)
            t.snap()
            t.click('bin/pic/okgem.png')
            dv.shell("input tap 804 84")

            gacha_fixed = {1: (750,180), 2: (747,309), 3: (740,382)}
            if gachaselect in gacha_fixed:
                t.tap(*gacha_fixed[gachaselect])
            elif 4 <= gachaselect <= 7:
                count_loop = 0
                while count_loop < 60:
                    count_loop += 1
                    t.snap()
                    if t.click(f'bin/pic/gachaselect/gacha{gachaselect}.png'):
                        break
                    bot_sleep(1)
                    t.swipe(796,166,796,115,1000)
                    bot_sleep(1.5)

            # Stage 5: สุ่ม gear
            set_stage('Stage 5: สุ่ม gear')
            hero_names, success_images = self.gear_scan_loop(t, dv, bot_num, config)
            self._save_gear_result_and_notify_gear(next_file, hero_names, success_images, bot_num, devicsX, config)

    def login_randomGear_takepass_Count(self, devicsX, bot_num):

        process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
        os.makedirs(process_dir, exist_ok=True)
                       
        adbs = AdbClient()
        dv = track_device(adbs.device(devicsX))
        if not dv:
            return
        
        retry_play_thread = start_bot_watchdog(checkretry.check_retry_play, dv, name="BOT")  # [PATCH] watchdog
        t = tooladb(dv, bot_num=bot_num)
        self.autostart2(devicsX, bot_num)
        stop_program = 0
        while globals().get(f'sw_emu{bot_num}', False):
            config = _read_config_cached()
            count_random = config.getint('SETTINGS', 'count_random')
            gachaselect = config.getint('SETTINGS', 'gachaselect')
            process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
            os.makedirs(process_dir, exist_ok=True)

            if _is_reboot_pending(devicsX):
                _execute_pending_reboot(devicsX)
                try:
                    _adb = AdbClient()
                    dv = track_device(_adb.device(devicsX))
                    t = tooladb(dv, bot_num=bot_num)
                except Exception as e:
                    print(f"[BOT {bot_num}] reconnect failed: {e}")
                    continue

            dv.shell("am force-stop com.linecorp.LGRGS")
            bot_sleep(1)

            restart = False
            process_dir = os.path.join(QUEUE_ROOT, f"bot{bot_num}")
            login_fail_dir = os.path.join(OUTPUT_DIR, "login_fail")
            os.makedirs(login_fail_dir, exist_ok=True)

            next_file, stop_program, do_continue, do_return = self._setup_next_file(
                dv, devicsX, bot_num, stop_program, process_dir
            )
            if do_return:
                return "READY_DONE"
            if do_continue:
                continue

            login_lrg = self.login_loop(t, dv, bot_num, max_loop=100)
            if login_lrg == 'restart' or login_lrg is False:
                self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))
                if login_lrg == 'restart':
                    _notify(f"❌ BOT {bot_num}: Login ล้มเหลว → {os.path.basename(next_file)}")
                self.autostart2(devicsX, bot_num)  # ใช้ self เดิม
                continue


            # Stage 3: ไป pass จนกด SM
            set_stage('Stage 3: ไป pass จนกด SM')
            count_loop = 0
            while count_loop < 150 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found('bin/pic/SM.png'):break
                    t.click_all_found("bin/pic/pass1.png",'bin/pic/pass2.png',"bin/pic/ok4.png")
                    t.found_tap('bin/pic/pass3.png',556,78)
                    t.found_tap('bin/pic/gbox2.png',549,356)
                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue
            if count_loop >= 150:
                continue 

            # Stage 4: รับบี้
            set_stage('Stage 4: รับบี้')
            count_loop = 0
            while count_loop < 150 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    t.click('bin/pic/SM.png')
                    t.click_avoid_zone('bin/pic/get.png', zone=(719, 119, 865, 228), sleep=0.5)
                    t.click_all_found("bin/pic/pass1.png","bin/pic/ok4.png")
                    t.found_tap('bin/pic/pass3.png',556,78)
                    t.found_tap('bin/pic/gbox2.png',549,356)
                    t.found_tap('bin/pic/passclear.png',788,156)
                    if t.found_any("bin/pic/endpass1.png",'bin/pic/endpass2.png','bin/pic/endpass3.png','bin/pic/endpass4.png','bin/pic/endpass5.png','bin/pic/endpass6.png','bin/pic/endpass7.png'):break
                    t.click('bin/pic/ok5.png')
                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    bot_sleep(1)
                    continue
            if count_loop >= 150:
                continue 

            # Stage 5: กดออก pass จนเจอ main
            set_stage('Stage 5: กดออก pass จนเจอ main')
            count_loop = 0
            while count_loop < 150 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()

                    if t.found('bin/pic/mainstate.png'):break

                    if t.found_any("bin/pic/endpass1.png","bin/pic/endpass2.png","bin/pic/endpass3.png","bin/pic/endpass4.png","bin/pic/endpass5.png","bin/pic/endpass6.png","bin/pic/endpass7.png"):
                        t.tap(27, 28)

                    t.click('bin/pic/cancel.png')
                    t.click('bin/pic/x.png')

                    bot_sleep(DELAY_BOT, reason="DELAY_BOT")

                except Exception as e:
                    print(f"[BOT {bot_num}] Error: {str(e)}")
                    bot_sleep(1)
                    return
            if count_loop >= 150:
                continue 
            
            box_main = self.take_item_gbox(t, dv, bot_num, max_loop=100)
            if not box_main:
                self.safe_move_file(next_file, os.path.join(OUTPUT_DIR, "login_fail"))
                self.autostart2(devicsX, bot_num)
                continue

            # Stage 4: ไปหน้ากาชา
            set_stage('Stage 4: ไปหน้ากาชา')
            count_loop = 0
            while count_loop < 150 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    t.snap()
                    if t.found('bin/pic/gear5.png'):
                        break
                    t.click('bin/pic/okgem.png')
                    t.click('bin/pic/gear4.png')
                    self._click_lobby_gacha(t)
                    t.found_tap('bin/pic/gbox3.png', 475, 360)
                    t.found_tap('bin/pic/gbox4.png', 475, 360)
                    t.found_tap('bin/pic/gbox6.png', 803, 35)
                except Exception as e:
                    print(f"[BOT {bot_num}] Error: {str(e)}")
                    bot_sleep(1)
                    return
            if count_loop >= 150:
                continue
            
            bot_sleep(2.5)
            t.snap()
            t.click('bin/pic/okgem.png')
            dv.shell("input tap 804 84")

            gacha_fixed = {1: (750,180), 2: (747,309), 3: (740,382)}
            if gachaselect in gacha_fixed:
                t.tap(*gacha_fixed[gachaselect])
            elif 4 <= gachaselect <= 7:
                count_loop = 0
                while count_loop < 60:
                    count_loop += 1
                    t.snap()
                    if t.click(f'bin/pic/gachaselect/gacha{gachaselect}.png'):
                        break
                    bot_sleep(1)
                    t.swipe(796,166,796,115,1000)
                    bot_sleep(1.5)

            # Stage 5: สุ่ม gear
            set_stage('Stage 5: สุ่ม gear')
            hero_names, success_images = self.gear_scan_loop(t, dv, bot_num, config, count_random=count_random)
            self._save_gear_result_and_notify_gear(next_file, hero_names, success_images, bot_num, devicsX, config)
