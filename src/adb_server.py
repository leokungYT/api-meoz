# -*- coding: utf-8 -*-
import os
import sys
import asyncio
import ctypes
import subprocess
import traceback
from typing import Set, List

from colorama import Fore, Style

from src.config import HAS_SERVER_DEPS, BASE_DIR, SERVER_PORT
if HAS_SERVER_DEPS:
    import uvicorn
    from fastapi import FastAPI

def run_internal_adb_server():
    """Server Process สำหรับ scan ADB devices — รันใน mp.Process แยก"""
    if not HAS_SERVER_DEPS:
        return

    _srv_port = globals().get('SERVER_PORT', 8000)

    class ADBManager:
        def __init__(self):
            if getattr(sys, 'frozen', False):
                self.SCRIPT_DIR = os.path.dirname(sys.executable)
            else:
                # This file is src/adb_server.py, one level below the project root that
                # __file__ used to point at directly in the original monolith.
                self.SCRIPT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            self.ADB_PATH = os.path.join(self.SCRIPT_DIR, "bin", "adb", "adb.exe")
            if not os.path.exists(self.ADB_PATH):
                self.ADB_PATH = "adb"
            self.connected_devices: Set[str] = set()
            self.range_low         = range(7500, 7751)
            self.range_high        = range(16000, 19001)
            self.standard_base     = 16384
            self.restart_adb_server()

        def restart_adb_server(self):
            try:
                si = None
                if os.name == 'nt':
                    si = subprocess.STARTUPINFO()
                    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                subprocess.run([self.ADB_PATH, "kill-server"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               timeout=5, startupinfo=si)
                subprocess.run([self.ADB_PATH, "start-server"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               timeout=10, startupinfo=si)
            except: pass

        def get_index_from_port(self, port: int) -> int:
            if port >= self.standard_base:
                diff = port - self.standard_base
                if diff % 32 == 0:
                    return diff // 32
            return 90000 + port

        def is_target_port(self, port: int) -> bool:
            if port in (7555, 5555): return False
            return port in self.range_high or port in self.range_low

        async def _async_connect(self, addr):
            try:
                loop = asyncio.get_event_loop()
                si = None
                if os.name == 'nt':
                    si = subprocess.STARTUPINFO()
                    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                await loop.run_in_executor(None, lambda: subprocess.run(
                    [self.ADB_PATH, "connect", addr],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    timeout=2, startupinfo=si))
            except: pass

        def _adb_sync(self, *args):
            try:
                si = None
                if os.name == 'nt':
                    si = subprocess.STARTUPINFO()
                    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                return subprocess.run([self.ADB_PATH, *args],
                                      capture_output=True, text=True, shell=False,
                                      timeout=3, startupinfo=si)
            except: return None

        def get_listening_ports(self) -> List[int]:
            found = []
            try:
                si = None
                if os.name == 'nt':
                    si = subprocess.STARTUPINFO()
                    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                out = subprocess.check_output("netstat -an -p tcp", shell=True,
                                              text=True, startupinfo=si)
                for line in out.splitlines():
                    if "LISTENING" in line.upper() and "127.0.0.1" in line:
                        for part in line.split():
                            if part.startswith("127.0.0.1:"):
                                try:
                                    p = int(part.split(':')[1])
                                    if self.is_target_port(p):
                                        found.append(p)
                                except ValueError: pass
            except: return []
            return list(set(found))

        def get_online_devices(self) -> List[str]:
            res = self._adb_sync("devices")
            if not res: return []
            online = []
            for line in res.stdout.splitlines():
                parts = line.split()
                if len(parts) >= 2 and parts[1] == 'device':
                    if "127.0.0.1" in parts[0] and "7555" not in parts[0]:
                        online.append(parts[0])
            return online

        async def update_cycle(self):
            target_ports = self.get_listening_ports()
            tasks = []
            for port in target_ports:
                addr = f"127.0.0.1:{port}"
                if addr not in self.connected_devices:
                    tasks.append(self._async_connect(addr))
            if tasks:
                await asyncio.gather(*tasks)
            loop = asyncio.get_event_loop()
            online = await loop.run_in_executor(None, self.get_online_devices)
            self.connected_devices = set(online)

    _app         = FastAPI(title="ADB Monitor")
    _adb_manager = ADBManager()

    @_app.on_event("startup")
    async def _startup():
        asyncio.create_task(_scanner())

    async def _scanner():
        while True:
            try:
                await _adb_manager.update_cycle()
            except Exception: pass
            await asyncio.sleep(10)

    @_app.get("/devices")
    def _get_devices():
        known, unknown = [], []
        for addr in _adb_manager.connected_devices:
            try:
                port = int(addr.split(':')[1])
                if port == 7555: continue
                index = _adb_manager.get_index_from_port(port)
                item = {"address": addr, "raw_index": index, "raw_port": port, "status": "online"}
                (known if index < 90000 else unknown).append(item)
            except: pass
        known.sort(key=lambda x: x['raw_index'])
        unknown.sort(key=lambda x: x['raw_port'])
        cur = known[-1]['raw_index'] if known else -1
        final = []
        for d in known:
            d['index'] = d['raw_index']
            d['type']  = 'standard'
            final.append(d)
        for d in unknown:
            cur += 1
            d['index'] = cur
            d['type']  = 'auto-assigned'
            final.append(d)
        return {"total": len(final), "devices": final}

    uvicorn.run(_app, host="127.0.0.1", port=_srv_port, log_level="error", log_config=None)

def _disable_quick_edit():
    try:
        kernel32 = ctypes.windll.kernel32
        handle   = kernel32.GetStdHandle(-10)
        mode     = ctypes.wintypes.DWORD()
        kernel32.GetConsoleMode(handle, ctypes.byref(mode))
        new_mode = mode.value & ~0x0040 & ~0x0020
        kernel32.SetConsoleMode(handle, new_mode)
    except Exception:
        pass

def run_subtool(script_name: str):
    script_path = os.path.join(BASE_DIR, script_name)
    if not os.path.exists(script_path):
        print(f"{Fore.RED}[!] ไม่พบไฟล์: {script_path}{Style.RESET_ALL}")
        return
    try:
        if os.name == 'nt':
            proc = subprocess.Popen([sys.executable, script_path],
                                    creationflags=subprocess.CREATE_NEW_CONSOLE)
            proc.wait()
        else:
            result = subprocess.run([sys.executable, script_path], check=False)
    except KeyboardInterrupt:
        print(f"{Fore.YELLOW}[!] Subtool launch cancelled{Style.RESET_ALL}")
    except Exception as e:
        print(f"{Fore.RED}[!] Error: {e}{Style.RESET_ALL}")
        traceback.print_exc()
