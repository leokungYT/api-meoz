from ppadb.client import Client as AdbClient  # pip install pure-python-adb
from threading import Thread
import cv2
import numpy as np
import time
import configparser
import subprocess
import os
import pyperclip
import requests
from datetime import datetime
from colorama import Fore, Style, init
import time
import socket
import uuid
import platform
import firebase_admin
from firebase_admin import credentials, db
import sys
import threading
import locale #line:12
from dotenv import load_dotenv #line:13
import random
import shutil
import traceback
from threading import Lock

# Initialize colorama
init()
locale .setlocale (locale .LC_ALL ,'en_US.UTF-8')
def get_env_path():
    if getattr(sys, 'frozen', False):
        # ถ้าไฟล์ถูกแช่แข็ง (เช่น ไฟล์ .exe)
        base_path = sys._MEIPASS
    else:
        # ถ้าไม่ได้แช่แข็ง (รันจากสคริปต์ Python)
        base_path = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base_path, ".env")

def clear_screen ():#line:23
    ""#line:24
    os .system ('cls'if os .name =='nt'else 'clear')#line:25

### adb search ###
def ImgSearchADB(adb_img, find_img_path, threshold=0.95, method=cv2.TM_CCOEFF_NORMED):
    find_img = cv2.imread(find_img_path, cv2.IMREAD_COLOR)
    needle_w = find_img.shape[1]
    needle_h = find_img.shape[0]
    result = cv2.matchTemplate(adb_img, find_img, method)
    locations = np.where(result >= threshold)
    locations = list(zip(*locations[::-1]))
    rectangles = []
    for loc in locations:
        rect = [int(loc[0]), int(loc[1]), needle_w, needle_h]
        rectangles.append(rect)
        rectangles.append(rect)
    rectangles, _ = cv2.groupRectangles(rectangles, groupThreshold=1, eps=1)
    points = []
    if len(rectangles):
        for (x, y, w, h) in rectangles:
            center_x = x + int(w/2)
            center_y = y + int(h/2)
            points.append((center_x, center_y))
            break
    if len(points) > 0:
        return points
    else:
        return []

### check_retry_play_install
def check_retry_play(dv):
    """Optimized version of the retry/play checking function"""
    
    # Define all image targets and their actions 
    IMAGE_ACTIONS = [
        #('bin/pic/icongame.png', lambda pos: dv.shell(f"input tap {pos[0][0]} {pos[0][1]}")),
        ('bin/pic/lose.png', lambda _: dv.shell("input tap 631 454")),
        ('bin/pic/X2.png', lambda pos: dv.shell(f"input tap {pos[0][0]} {pos[0][1]}")),
        ('bin/pic/play.png', lambda pos: dv.shell(f"input tap {pos[0][0]} {pos[0][1]}")),
        ('bin/pic/shop.png', lambda _: dv.shell("input tap 27 27")),
        ('bin/pic/level!.png', lambda _: dv.shell("input tap 509 132")),
        ('bin/pic/apple3.png', lambda _: dv.shell("input keyevent KEYCODE_BACK")),
        ('bin/pic/allterm.png', lambda pos: dv.shell(f"input tap {pos[0][0]} {pos[0][1]}")),
        ('bin/pic/unless.png', lambda pos: dv.shell(f"input tap {pos[0][0]} {pos[0][1]}"))
    ]
    
    BLACK_SCREEN_CHECK = 'bin/pic/black.png'
    
    while True:
        try:
            # Get screen capture once per iteration
            cap = dv.screencap() 
            image = np.frombuffer(cap, dtype=np.uint8)
            adb_img = cv2.imdecode(image, cv2.IMREAD_COLOR)
            
            # Check for black screen (special handling)
            pos_adb = ImgSearchADB(adb_img, BLACK_SCREEN_CHECK)
            if len(pos_adb) > 0:
                time.sleep(10)
                cap = dv.screencap() 
                image = np.frombuffer(cap, dtype=np.uint8)
                adb_img = cv2.imdecode(image, cv2.IMREAD_COLOR)
                pos_adb = ImgSearchADB(adb_img, BLACK_SCREEN_CHECK)
                if len(pos_adb) > 0:
                    dv.shell("am force-stop com.linecorp.LGRGS")
                continue  # Skip other checks if we had black screen
            
            # Check all other image patterns
            action_taken = False
            for img_path, action in IMAGE_ACTIONS:
                pos_adb = ImgSearchADB(adb_img, img_path)
                if len(pos_adb) > 0:
                    action(pos_adb)
                    action_taken = True
                    break  # Only handle one action per iteration
            
            # Dynamic sleep based on whether we took action
            sleep_time = 1 if action_taken else 5
            time.sleep(sleep_time)
            
        except Exception as e:
            time.sleep(3)       

########################################################
class adb():

    def botnumber1(self, devicsX, bot_num):

        process_dir = os.path.join("bin", "process", f"bot{bot_num}")
        os.makedirs(process_dir, exist_ok=True)
        
        adb = AdbClient()
        dv = adb.device(devicsX)
        if not dv:
            return
        
        # สร้าง Thread สำหรับตรวจสอบ Retry/Play
        # retry_play_thread = threading.Thread(target=check_retry_play, args=(dv,))
        # retry_play_thread.daemon = True
        # retry_play_thread.start()
        #loop bot reid

        # Setup.autostart(self, devicsX, bot_num)

        # Stage 1: # ย้ายไฟล์จาก backup 
        while globals().get(f'sw_emu{bot_num}', False):

            print("Stage 7: find 30s")
            count_loop = 0
            while count_loop < 140 and globals().get(f'sw_emu{bot_num}', False):
                count_loop += 1
                try:
                    cap = dv.screencap() 
                    image = np.frombuffer(cap, dtype=np.uint8)
                    adb_img = cv2.imdecode(image, cv2.IMREAD_COLOR)
                    pos_adb = ImgSearchADB(adb_img,'bin/pic/stagechange.png')
                    if len(pos_adb) > 0:
                        dv.shell(f"input tap {pos_adb[0][0]} {pos_adb[0][1]}")
                        time.sleep(2)
                        dv.shell("input tap 793 448")
                        time.sleep(9999)

                    

                  
                except Exception as e:
                    print(f"[BOT {bot_num}] Loop Error: {str(e)}")
                    time.sleep(1)
                    continue

            

def run_bot_process(device_id: str, bot_num: int):
    """
    ฟังก์ชันนี้คือ entry ของแต่ละ Process
    - แต่ละ process จะ bind กับ device ตัวเอง แล้วเรียก adb().botnumber1()
    - ต้อง set globals()['sw_emu{bot_num}'] = True ใน process ลูก
      เพราะ botnumber1() ใช้ตัวแปรนี้ใน while-loop ของมันเอง
    """
    try:
        # ให้ process ลูกมี flag sw_emu ของตัวเอง
        globals()[f'sw_emu{bot_num}'] = True

        bot = adb()
        bot.botnumber1(device_id, bot_num)

    except Exception as e:
        # log error ฝั่ง process ลูก
        try:
            from colorama import Fore, Style
            print(f"{Fore.RED}[BOT {bot_num}] Process crashed: {e}{Style.RESET_ALL}")
        except Exception:
            print(f"[BOT {bot_num}] Process crashed: {e}")

#   MAIN (MULTIPROCESS MENU)
def main():
    import os, sys, time, re, socket, subprocess, threading, configparser, random
    from concurrent.futures import ThreadPoolExecutor, as_completed
    import multiprocessing as mp

    # ==== MULTIPROCESS INIT (สำคัญมากบน Windows / PyInstaller) ====
    mp.freeze_support()
    try:
        mp.set_start_method("spawn")
    except RuntimeError:
        # set_start_method เรียกได้ครั้งเดียว ถ้าเคยตั้งแล้วจะ error ก็ข้ามไป
        pass

    # colorama / cv2 เป็น optional
    try:
        from colorama import Fore, Style, init as colorama_init
        colorama_init(autoreset=True)
    except Exception:
        class _Dummy:
            def __getattr__(self, _): return ''
        Fore = Style = _Dummy()

    try:
        import cv2
    except Exception:
        cv2 = None

    # ===== Console helpers =====
    def clear_screen():
        os.system('cls' if os.name == 'nt' else 'clear')

    # ==== PATH ADB ====
    SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
    ADB_PATH   = os.path.join(SCRIPT_DIR, "bin", "adb", "adb.exe")

    # ============================================================
    #                 MuMu ADB CONNECTOR (FAST)
    # ============================================================
    class MuMuADBConnector:
        """
        สแกนพอร์ตครอบคลุม + connect แบบขนาน เร็วและทน:
        - 16xxx/17xxx/18xxx + กลุ่มกว้าง
        - retry เฉพาะ offline
        - ตัด 127.0.0.1:7555 หากมีหลายเครื่อง
        """

        def __init__(self):
            self.MAX_MUMU_INSTANCES = 120
            self.ADB_CONNECT_RETRIES = 3
            self.RETRY_DELAY = 1.2

        # ---------- Low-level ----------
        def _check_port_open(self, port: int, timeout_s: float = 0.05) -> bool:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(timeout_s)
                try:
                    s.connect(('127.0.0.1', port))
                    return True
                except Exception:
                    return False

        def _fast_port_scan(self, ports):
            open_ports = []
            with ThreadPoolExecutor(max_workers=min(800, max(1, len(ports)))) as ex:
                futures = {ex.submit(self._check_port_open, p): p for p in ports}
                for fu in as_completed(futures):
                    if fu.result():
                        open_ports.append(futures[fu])
            return open_ports

        def _adb(self, *args, timeout=3.0, check=False):
            return subprocess.run(
                [ADB_PATH, *args],
                capture_output=True,
                text=True,
                shell=True,
                timeout=timeout,
                check=check
            )

        def _connect_port_once(self, port: int) -> bool:
            addr = f"127.0.0.1:{port}"
            try:
                out = self._adb("connect", addr, timeout=0.9).stdout.strip().lower()
                return ("connected to" in out) or ("already connected" in out)
            except Exception:
                return False

        def _disconnect(self, addr: str):
            try:
                self._adb("disconnect", addr, timeout=0.4)
            except Exception:
                pass

        def _device_status(self, addr: str) -> str:
            # 'device' / 'offline' / 'unauthorized' / 'not found' / 'unknown'
            try:
                res = self._adb("devices", timeout=3.0)
                for line in res.stdout.splitlines():
                    line = line.strip()
                    if addr in line:
                        if '\t' in line:
                            st = line.split('\t', 1)[1].strip()
                            if "offline" in st:       return "offline"
                            if "unauthorized" in st:  return "unauthorized"
                            if st == "device":        return "device"
                            return st or "unknown"
                        return "unknown"
            except Exception:
                return "status_check_error"
            return "not found"

        def _retry_connect_port(self, port: int, retries: int, delay: float) -> bool:
            addr = f"127.0.0.1:{port}"
            for _ in range(retries):
                time.sleep(delay)
                self._disconnect(addr)
                if self._connect_port_once(port) and self._device_status(addr) == "device":
                    return True
            return self._device_status(addr) == "device"

        # ---------- Public: ใช้ตอนเริ่มโปรแกรม (kill-server) ----------
        def connect_all(self) -> list:
            """
            สแกน+เชื่อมทุก instance ที่เปิดอยู่ แล้วคืนลิสต์ serial (เฉพาะ 'device')
            ใช้ครั้งแรกตอนเริ่มโปรแกรม (มี kill-server/start-server)
            """
            try:
                self._adb("kill-server", timeout=3.0)
                self._adb("start-server", timeout=3.0)
            except Exception:
                pass

            # ครอบคลุม MuMu หลายเวอร์ชัน
            seq_ports      = [16384 + i * 32 for i in range(self.MAX_MUMU_INSTANCES + 30)]
            group16_17_18  = list(range(16000, 19000))
            broad_ports    = list(range(16300, 18000))
            lower_ports    = list(range(7500,  7750))

            scan_set = sorted(set(seq_ports + group16_17_18 + broad_ports + lower_ports))
            open_ports = self._fast_port_scan(scan_set)
            if not open_ports:
                return []

            # connect ขนานครั้งแรก
            with ThreadPoolExecutor(max_workers=min(600, max(1, len(open_ports)))) as ex:
                futures = {ex.submit(self._connect_port_once, p): p for p in open_ports}
                for _ in as_completed(futures):
                    pass

            # เก็บ offline เพื่อ retry เฉพาะที่จำเป็น
            offline_ports = []
            try:
                res = self._adb("devices", timeout=3.0)
                for line in res.stdout.splitlines():
                    line = line.strip()
                    if '\t' in line and "127.0.0.1:" in line:
                        addr, st = line.split('\t', 1)
                        if st.strip() == "offline":
                            try:
                                offline_ports.append(int(addr.split(":")[1]))
                            except Exception:
                                pass
            except Exception:
                pass

            if offline_ports:
                with ThreadPoolExecutor(max_workers=min(300, max(1, len(offline_ports)))) as ex:
                    futures = {
                        ex.submit(self._retry_connect_port, p, self.ADB_CONNECT_RETRIES, self.RETRY_DELAY): p
                        for p in offline_ports
                    }
                    for _ in as_completed(futures):
                        pass

            # คืนลิสต์สุดท้าย (เฉพาะ device) และตัด 7555 ถ้ามีหลายตัว
            final_devices = []
            try:
                res = self._adb("devices", timeout=3.0)
                for line in res.stdout.splitlines():
                    line = line.strip()
                    if '\t' in line and "127.0.0.1:" in line:
                        addr, st = line.split('\t', 1)
                        if st.strip() == "device":
                            final_devices.append(addr)
            except Exception:
                pass

            if len(final_devices) > 1:
                final_devices = [a for a in final_devices if a != "127.0.0.1:7555"]
            return final_devices

        # ---------- Public: ใช้ตอน Rescan (ไม่ kill-server) ----------
        def rescan_no_kill(self) -> None:
            """
            สแกน+เชื่อม instance ที่เปิดอยู่ เพิ่มเติม โดยไม่ kill-server
            ใช้ใน background thread สำหรับตรวจจอใหม่
            """
            # ใช้พอร์ตช่วงเดียวกับ connect_all
            seq_ports      = [16384 + i * 32 for i in range(self.MAX_MUMU_INSTANCES + 30)]
            group16_17_18  = list(range(16000, 19000))
            broad_ports    = list(range(16300, 18000))
            lower_ports    = list(range(7500,  7750))

            scan_set = sorted(set(seq_ports + group16_17_18 + broad_ports + lower_ports))
            open_ports = self._fast_port_scan(scan_set)
            if not open_ports:
                return

            # connect ขนาน (แต่ไม่ kill-server)
            with ThreadPoolExecutor(max_workers=min(600, max(1, len(open_ports)))) as ex:
                futures = {ex.submit(self._connect_port_once, p): p for p in open_ports}
                for _ in as_completed(futures):
                    pass

            # retry offline เฉพาะที่จำเป็น (เหมือน connect_all)
            offline_ports = []
            try:
                res = self._adb("devices", timeout=3.0)
                for line in res.stdout.splitlines():
                    line = line.strip()
                    if '\t' in line and "127.0.0.1:" in line:
                        addr, st = line.split('\t', 1)
                        if st.strip() == "offline":
                            try:
                                offline_ports.append(int(addr.split(":")[1]))
                            except Exception:
                                pass
            except Exception:
                pass

            if offline_ports:
                with ThreadPoolExecutor(max_workers=min(300, max(1, len(offline_ports)))) as ex:
                    futures = {
                        ex.submit(self._retry_connect_port, p, self.ADB_CONNECT_RETRIES, self.RETRY_DELAY): p
                        for p in offline_ports
                    }
                    for _ in as_completed(futures):
                        pass

    # ============================================================
    #             ADB DEVICE FILTERS (ALLOW/DENY via INI)
    # ============================================================
    def _compile_patterns(patterns_str):
        pats = []
        for raw in (patterns_str or "").split(","):
            raw = raw.strip()
            if not raw:
                continue
            try:
                pats.append(re.compile(raw))
            except re.error:
                pass
        return pats

    def _load_adb_filters():
        """
        bin/config.ini
        [ADB]
        ALLOW_PATTERNS = ^127\.0\.0\.1:(16|17|18)\d{3}$
        DENY_PATTERNS  = ^127\.0\.0\.1:7555$, ^emulator-
        """
        cfg = configparser.ConfigParser()
        cfg.read(os.path.join(SCRIPT_DIR, 'bin', 'config.ini'), encoding='utf-8')

        allow_raw  = r"^127\.0\.0\.1:(16|17|18)\d{3}$"
        deny_raw   = r"^127\.0\.0\.1:7555$, ^emulator-"

        if cfg.has_section('ADB'):
            allow_raw = cfg.get('ADB', 'ALLOW_PATTERNS', fallback=allow_raw)
            deny_raw  = cfg.get('ADB', 'DENY_PATTERNS',  fallback=deny_raw)

        return _compile_patterns(allow_raw), _compile_patterns(deny_raw)

    def _match_any(regex_list, text):
        return any(p.search(text) for p in regex_list)

    def _device_visible(serial, allow_pats, deny_pats):
        if _match_any(deny_pats, serial):
            return False
        return _match_any(allow_pats, serial) if allow_pats else True

    # ============================================================
    #                     DEVICE DISCOVERY
    # ============================================================
    def get_connected_devices():
        """ดึงรายชื่อ ADB devices ที่เป็นสถานะ device + ผ่านตัวกรอง"""
        allow_pats, deny_pats = _load_adb_filters()
        try:
            res = subprocess.run(
                [ADB_PATH, 'devices'],
                stdout=subprocess.PIPE,
                text=True,
                shell=True,
                timeout=4
            )
        except Exception:
            return []
        devs = []
        for line in res.stdout.splitlines():
            if '\tdevice' in line:
                serial = line.split('\t', 1)[0].strip()
                if _device_visible(serial, allow_pats, deny_pats):
                    devs.append(serial)
        return devs

    # ============================================================
    #         เชื่อมต่อ MuMu จำนวนมาก ก่อนสร้างบอท (ครั้งแรก)
    # ============================================================
    clear_screen()
    if not os.path.exists(ADB_PATH):
        print(Fore.RED + f"ADB not found at {ADB_PATH}")
        sys.exit(1)

    connector = MuMuADBConnector()

    # โหลด config สำหรับ autoStart (ครั้งแรก)
    global_cfg = configparser.ConfigParser()
    global_cfg.read(os.path.join(SCRIPT_DIR, 'bin', 'config.ini'), encoding='utf-8')
    try:
        AUTO_START_DEFAULT = global_cfg.getint('SETTINGS', 'autoStart', fallback=0)
    except Exception:
        AUTO_START_DEFAULT = 0

    # เร่งเชื่อมต่อให้ครบก่อน แล้วค่อยอ่านรายชื่อจริงจาก adb devices
    _ = connector.connect_all()
    emu_idpass = get_connected_devices()
    if not emu_idpass:
        print(f"{Fore.RED}No devices connected!{Style.RESET_ALL}")
        time.sleep(1)
        print(f"{Fore.YELLOW}Use ADB_MANAGER TO CHECK.{Style.RESET_ALL}")
        time.sleep(2)
        sys.exit(1)

    # ============================================================
    #              BOT PROCESS STATE / MGMT (MULTIPROCESS)
    # ============================================================
    bot_status  = {i: 0 for i in range(1, len(emu_idpass) + 1)}   # 0 = stopped, 1 = running, 2 = crashed
    bot_procs   = {i: None for i in range(1, len(emu_idpass) + 1)}

    # ===== helpers: start/stop bot =====
    def start_bot(i: int):
        """สตาร์ทบอทหมายเลข i ใน process แยก ถ้ายังไม่รัน"""
        if not (1 <= i <= len(emu_idpass)):
            return False

        proc = bot_procs.get(i)
        if proc is not None and proc.is_alive():
            return False

        device_id = emu_idpass[i - 1]

        #print(f"{Fore.CYAN}Starting BOT {i} on {device_id}...{Style.RESET_ALL}")

        proc = mp.Process(
            target=run_bot_process,
            args=(device_id, i),
            name=f"BOT_PROC_{i}"
        )
        proc.daemon = False
        proc.start()

        bot_procs[i]  = proc
        bot_status[i] = 1
        return True

    def stop_bot(i: int):
        """หยุดบอทหมายเลข i โดย terminate process"""
        if not (1 <= i <= len(emu_idpass)):
            return False

        proc = bot_procs.get(i)
        if proc is None:
            bot_status[i] = 0
            return False

        if proc.is_alive():
            #print(f"{Fore.YELLOW}Stopping BOT {i}...{Style.RESET_ALL}")
            proc.terminate()
            try:
                proc.join(timeout=3)
            except Exception:
                pass

        bot_status[i] = 0
        bot_procs[i]  = None
        return True

    def refresh_bot_status_from_process():
        """
        อัปเดตสถานะจาก is_alive / exitcode ของ process จริง ๆ
        - RUNNING  = 1
        - STOPPED  = 0
        - CRASHED  = 2  (exitcode != 0 และไม่ได้ถูกสั่ง stop จากเมนู)
        """
        for i in range(1, len(emu_idpass) + 1):
            proc = bot_procs.get(i)
            if proc is None:
                bot_status[i] = 0
                continue

            if proc.is_alive():
                bot_status[i] = 1
                continue

            # process ตายแล้ว
            if proc.exitcode is None:
                bot_status[i] = 0
            elif proc.exitcode == 0:
                bot_status[i] = 0
            else:
                # แครช
                bot_status[i] = 2

    # ============================================================
    #                       เมนูควบคุมหลัก (MULTIPROCESS)
    # ============================================================
    def render_menu():
        clear_screen()
        refresh_bot_status_from_process()

        # นับเฉพาะจอที่ยัง "device" อยู่จริง ๆ
        current_set = set(get_connected_devices())
        total_devices = sum(1 for s in emu_idpass if s in current_set)
        running_bots  = sum(
            1 for i, v in bot_status.items()
            if v == 1 and i - 1 < len(emu_idpass) and emu_idpass[i - 1] in current_set
        )

        print(f"{Fore.YELLOW}================= BOT CONTROL PANEL ================={Style.RESET_ALL}")
        print(f"{Fore.CYAN}Devices found: {total_devices}{Style.RESET_ALL} | "
              f"{Fore.GREEN}Running bots: {running_bots}{Style.RESET_ALL}")
        print("-" * 60)
        print(f"{Fore.RED}  0.{Style.RESET_ALL} Exit Program")
        print(f"{Fore.CYAN}  1.{Style.RESET_ALL} Start ALL bots")
        print(f"{Fore.CYAN}  2.{Style.RESET_ALL} Stop ALL bots")
        print(f"{Fore.MAGENTA}  3.{Style.RESET_ALL} Individual bot control")
        print("-" * 60)

    def render_bot_status():
        clear_screen()
        refresh_bot_status_from_process()
        current_set = set(get_connected_devices())

        print(f"{Fore.YELLOW}=========== BOT STATUS (PER DEVICE / PROCESS) ==========={Style.RESET_ALL}")
        print(f"{'BOT':<5} {'SERIAL':<22} {'STATUS':<10}")
        print("-" * 50)
        for i in range(1, len(emu_idpass) + 1):
            serial = emu_idpass[i - 1]
            st = bot_status[i]

            if serial not in current_set:
                status_txt = "DISCONNECT"
                color      = Fore.RED
            else:
                if st == 1:
                    status_txt = "RUNNING"
                    color      = Fore.GREEN
                elif st == 2:
                    status_txt = "CRASHED"
                    color      = Fore.YELLOW
                else:
                    status_txt = "STOPPED"
                    color      = Fore.RED

            print(f"{i:<5} {serial:<22} {color}{status_txt:<10}{Style.RESET_ALL}")

        print("-" * 50)

    # วาดเมนูครั้งแรก
    render_menu()

    # === Background rescan thread =====================================
    # Periodically rescans for new devices (10-30s). If new serials are found
    # they are appended to emu_idpass (no overwriting). การ auto-start
    # จะขึ้นกับ SETTINGS.autoStart ใน bin/config.ini
    rescan_lock = threading.Lock()
    rescan_stop_event = threading.Event()

    def _rescan_loop():
        while not rescan_stop_event.is_set():
            try:
                # อ่านค่า autoStart ทุกครั้ง เผื่อผู้ใช้แก้ config ตอนรันอยู่
                try:
                    cfg = configparser.ConfigParser()
                    cfg.read(os.path.join(SCRIPT_DIR, 'bin', 'config.ini'), encoding='utf-8')
                    auto_start_new = cfg.getint('SETTINGS', 'autoStart', fallback=AUTO_START_DEFAULT)
                except Exception:
                    auto_start_new = AUTO_START_DEFAULT

                interval = random.randint(10, 30)
                time.sleep(interval)

                # refresh driver / เชื่อม MuMu ใหม่โดยไม่ kill-server
                try:
                    connector.rescan_no_kill()
                except Exception:
                    pass

                current = get_connected_devices()
                current_set = set(current)

                removed = []
                added   = []

                with rescan_lock:
                    # ----- จอที่ "หายไป" (ไม่อยู่ใน current_set) ให้หยุดบอท -----
                    for idx, s in enumerate(emu_idpass, start=1):
                        if s not in current_set and bot_status.get(idx, 0) == 1:
                            removed.append((idx, s))
                            try:
                                stop_bot(idx)
                            except Exception:
                                pass

                    # ----- จอใหม่ที่เพิ่มเข้ามา -----
                    for s in current:
                        if s not in emu_idpass:
                            emu_idpass.append(s)
                            idx = len(emu_idpass)
                            bot_status[idx] = 0
                            bot_procs[idx]  = None
                            added.append((idx, s))

                if removed:
                    try:
                        print(f"{Fore.RED}Devices disconnected: {', '.join([s for _, s in removed])}{Style.RESET_ALL}")
                    except Exception:
                        print("Devices disconnected:", ', '.join([s for _, s in removed]))

                if added:
                    try:
                        print(f"{Fore.GREEN}Auto-detected new devices: {', '.join([s for _, s in added])}{Style.RESET_ALL}")
                    except Exception:
                        print("New devices detected:", ', '.join([s for _, s in added]))

                    # ถ้า autoStart = 1 -> auto-start bots สำหรับ device ใหม่
                    if auto_start_new == 1:
                        for idx, _ in added:
                            try:
                                start_bot(idx)
                            except Exception:
                                pass
                    else:
                        # autoStart = 0 -> แค่แจ้งว่ามีจอใหม่ แต่ไม่สตาร์ทอัตโนมัติ
                        try:
                            print(f"{Fore.YELLOW}autoStart=0: New devices added but not started automatically.{Style.RESET_ALL}")
                        except Exception:
                            print("autoStart=0: new devices added but not started automatically.")

                    # Refresh menu to reflect new devices
                    try:
                        render_menu()
                    except Exception:
                        pass

                                # 👇 ทำ render_menu() ถ้ามี removed หรือ added

                if removed or added:
                    # อัปเดตสถานะ process ก่อน
                    refresh_bot_status_from_process()

                    # รีเซ็ตการแสดงผลเมนูทันที
                    try:
                        render_menu()
                    except Exception:
                        pass

            except Exception:
                # ignore and continue scanning
                time.sleep(3)

    t_rescan = threading.Thread(target=_rescan_loop, daemon=True)
    t_rescan.start()

    # ============================================================
    #                        MAIN MENU LOOP
    # ============================================================
    while True:
        try:
            choice_raw = input("Select option: ").strip()
            if not choice_raw:
                continue
            choice = int(choice_raw)

            if choice == 0:
                print(f"{Fore.YELLOW}Stopping all bots before exit...{Style.RESET_ALL}")
                for i in list(bot_procs.keys()):
                    stop_bot(i)
                time.sleep(1)
                sys.exit(0)

            elif choice == 1:  # Start all
                changed = False
                for i in range(1, len(emu_idpass) + 1):
                    if start_bot(i):
                        changed = True
                if not changed:
                    print(f"{Fore.YELLOW}No additional bots started (maybe all are already running).{Style.RESET_ALL}")
                    time.sleep(1.0)
                render_menu()

            elif choice == 2:  # Stop all
                changed = False
                for i in range(1, len(emu_idpass) + 1):
                    if stop_bot(i):
                        changed = True
                if not changed:
                    print(f"{Fore.YELLOW}No bots were running.{Style.RESET_ALL}")
                    time.sleep(1.0)
                render_menu()

            elif choice == 3:  # Individual control
                while True:
                    render_bot_status()
                    bot_num_raw = input(
                        f"{Fore.CYAN}Select bot number to toggle (0 to go back): {Style.RESET_ALL}"
                    ).strip()
                    try:
                        bot_num = int(bot_num_raw)
                    except ValueError:
                        continue

                    if bot_num == 0:
                        break

                    if 1 <= bot_num <= len(emu_idpass):
                        refresh_bot_status_from_process()
                        if bot_status.get(bot_num, 0) == 1:
                            stop_bot(bot_num)
                        else:
                            start_bot(bot_num)
                    else:
                        print(f"{Fore.RED}Invalid bot number.{Style.RESET_ALL}")
                        time.sleep(0.8)

                render_menu()

            else:
                render_menu()

        except ValueError:
            render_menu()
        except KeyboardInterrupt:
            print(f"\n{Fore.YELLOW}KeyboardInterrupt: Stopping all bots and exit...{Style.RESET_ALL}")
            for i in list(bot_procs.keys()):
                stop_bot(i)
            time.sleep(1)
            sys.exit(0)

if __name__ == '__main__':
    main()