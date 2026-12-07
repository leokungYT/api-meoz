import sys
import os
import subprocess
import time
import asyncio
from typing import Set, List, Dict
import uvicorn
from fastapi import FastAPI
from fastapi.responses import HTMLResponse

# เช็ค Dependencies
HAS_SERVER_DEPS = True
try:
    import uvicorn
    from fastapi import FastAPI
except ImportError:
    HAS_SERVER_DEPS = False
    print("Missing dependencies. Please run: pip install fastapi uvicorn")

def run_internal_adb_server():
    """Server Process (High Performance for 120+ Instances + JSON API)"""
    
    if not HAS_SERVER_DEPS:
        return

    SERVER_HOST = "127.0.0.1"
    SERVER_PORT = 8000
    
    # ✅ 1. ขยาย Limit รองรับสูงสุด 200 จอ (เผื่อไว้)
    MAX_MUMU_INDEX = 200 

    class ADBManager:
        def __init__(self):
            # Setup Path
            if getattr(sys, 'frozen', False):
                self.SCRIPT_DIR = os.path.dirname(sys.executable)
            else:
                self.SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
            
            # พยายามหา ADB ในโฟลเดอร์ bin ก่อน ถ้าไม่มีใช้ adb system
            self.ADB_PATH = os.path.join(self.SCRIPT_DIR, "bin", "adb", "adb.exe")
            if not os.path.exists(self.ADB_PATH):
                self.ADB_PATH = "adb"

            self.connected_devices: Set[str] = set()

            # กำหนดช่วง Port ที่ต้องการสแกน
            self.range_low = range(7500, 7751)      # 7500 - 7750
            self.range_high = range(16000, 19001)   # 16000 - 19000
            self.standard_base = 16384

            # Reset ADB Server 1 ครั้งเมื่อเริ่มโปรแกรม
            self.restart_adb_server()

        def restart_adb_server(self):
            try:
                startupinfo = None
                if os.name == 'nt':
                    startupinfo = subprocess.STARTUPINFO()
                    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                
                print("Restarting ADB Server...")
                subprocess.run([self.ADB_PATH, "kill-server"], 
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             timeout=5, startupinfo=startupinfo)
                
                subprocess.run([self.ADB_PATH, "start-server"], 
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             timeout=10, startupinfo=startupinfo)
            except:
                pass

        def get_index_from_port(self, port: int) -> int:
            """คำนวณเลขจอจาก Port"""
            # สูตรมาตรฐาน MuMu 12 / X / Nebula
            if port >= self.standard_base:
                diff = port - self.standard_base
                if diff % 32 == 0:
                    return diff // 32
            
            # (ลบ Logic ของ 7555 ออก เพราะเราไม่ต้องการมันแล้ว)
            
            # กรณี Port หลุดสูตร
            return 90000 + port 

        def is_target_port(self, port: int) -> bool:
            """เช็คว่าเป็น Port ที่เราสนใจหรือไม่"""
            
            # ❌ บล็อค 7555 ไม่ให้ผ่านเงื่อนไขนี้
            if port == 7555:
                return False

            # 1. เช็คช่วง High (16000-19000)
            if port in self.range_high:
                return True
            # 2. เช็คช่วง Low (7500-7750)
            if port in self.range_low:
                return True
            # 3. เช็คพอร์ตมาตรฐานอื่นๆ
            if port == 5555:
                return True
            
            return False

        async def _async_adb_command_no_output(self, *args):
            """รันคำสั่ง ADB แบบไม่รอ Output เพื่อความเร็วสูงสุด"""
            try:
                loop = asyncio.get_event_loop()
                startupinfo = None
                if os.name == 'nt':
                    startupinfo = subprocess.STARTUPINFO()
                    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                
                await loop.run_in_executor(
                    None, 
                    lambda: subprocess.run(
                        [self.ADB_PATH, *args],
                        stdout=subprocess.DEVNULL, 
                        stderr=subprocess.DEVNULL,
                        timeout=2, 
                        startupinfo=startupinfo
                    )
                )
            except:
                pass

        def _adb_command_sync_output(self, *args):
            try:
                startupinfo = None
                if os.name == 'nt':
                    startupinfo = subprocess.STARTUPINFO()
                    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                
                result = subprocess.run(
                    [self.ADB_PATH, *args],
                    capture_output=True, text=True, shell=False,
                    timeout=3, startupinfo=startupinfo
                )
                return result
            except:
                return None

        def get_listening_mumu_ports(self) -> List[int]:
            """สแกนหา Port ที่เปิดอยู่จริงๆ ผ่าน Netstat"""
            found_ports = []
            try:
                startupinfo = None
                if os.name == 'nt':
                    startupinfo = subprocess.STARTUPINFO()
                    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                
                output = subprocess.check_output("netstat -an -p tcp", shell=True, text=True, startupinfo=startupinfo)
                
                lines = output.splitlines()
                for line in lines:
                    line = line.strip()
                    if "LISTENING" in line.upper() and "127.0.0.1" in line:
                        parts = line.split()
                        for part in parts:
                            if part.startswith("127.0.0.1:"):
                                try:
                                    port_str = part.split(':')[1]
                                    port = int(port_str)
                                    
                                    # ✅ เช็คผ่าน is_target_port (ซึ่งบล็อค 7555 แล้ว)
                                    if self.is_target_port(port):
                                        found_ports.append(port)
                                        
                                except ValueError:
                                    pass
            except:
                return []
            
            return list(set(found_ports))

        def get_online_devices(self) -> List[str]:
            res = self._adb_command_sync_output("devices")
            if not res: 
                return []
            
            online = []
            for line in res.stdout.splitlines():
                parts = line.split()
                if len(parts) >= 2 and parts[1] == 'device':
                    if "127.0.0.1" in parts[0] or "localhost" in parts[0]:
                        # กรองออกอีกชั้นเพื่อความชัวร์ ถ้า ADB มันจำค่าเก่า
                        if "7555" not in parts[0]:
                            online.append(parts[0])
            return online

        async def update_cycle(self):
            target_ports = self.get_listening_mumu_ports()
            connect_tasks = []
            current_connected = self.connected_devices 
            
            for port in target_ports:
                addr = f"127.0.0.1:{port}"
                if addr not in current_connected:
                    connect_tasks.append(self._async_adb_command_no_output("connect", addr))
            
            if connect_tasks:
                await asyncio.gather(*connect_tasks)

            loop = asyncio.get_event_loop()
            online_devices = await loop.run_in_executor(None, self.get_online_devices)
            self.connected_devices = set(online_devices)

    # --- FastAPI App Setup ---
    app = FastAPI(title="MuMu Monitor Universal")
    adb_manager = ADBManager()

    @app.on_event("startup")
    async def startup_event():
        import asyncio
        asyncio.create_task(background_scanner())

    async def background_scanner():
        while True:
            try:
                await adb_manager.update_cycle()
            except Exception as e:
                print(f"Scanner Error: {e}")
            await asyncio.sleep(4)

    @app.get("/devices")
    def get_devices_json():
        """คืนค่ารายการอุปกรณ์ทั้งหมดเป็น JSON"""
        known_devices = []
        unknown_devices = []

        for addr in adb_manager.connected_devices:
            try:
                port = int(addr.split(':')[1])
                
                # ❌ Filter 7555 ทิ้ง
                if port == 7555: 
                    continue

                index = adb_manager.get_index_from_port(port)
                
                item = {
                    "address": addr, 
                    "raw_index": index,
                    "raw_port": port,
                    "status": "online"
                }
                
                if index < 90000:
                    known_devices.append(item)
                else:
                    unknown_devices.append(item)
            except: pass
        
        known_devices.sort(key=lambda x: x['raw_index'])
        unknown_devices.sort(key=lambda x: x['raw_port'])

        current_run_index = -1
        if known_devices:
            current_run_index = known_devices[-1]['raw_index']
            
        final_list = []
        
        for d in known_devices:
            d['index'] = d['raw_index']
            d['type'] = 'standard'
            final_list.append(d)
            
        for d in unknown_devices:
            current_run_index += 1
            d['index'] = current_run_index
            d['type'] = 'auto-assigned'
            final_list.append(d)
        
        return {
            "total": len(final_list),
            "devices": final_list
        }

    @app.get("/", response_class=HTMLResponse)
    def read_root():
        known_devices = []
        unknown_devices = []

        for addr in adb_manager.connected_devices:
            try:
                port = int(addr.split(':')[1])

                # ❌ Filter 7555 ทิ้ง
                if port == 7555:
                    continue

                index = adb_manager.get_index_from_port(port)
                item = {"addr": addr, "raw_index": index, "port": port}
                
                if index < 90000:
                    known_devices.append(item)
                else:
                    unknown_devices.append(item)
            except: pass
        
        known_devices.sort(key=lambda x: x["raw_index"])
        unknown_devices.sort(key=lambda x: x["port"])

        current_run_index = -1
        if known_devices:
            current_run_index = known_devices[-1]["raw_index"]

        final_display_list = []

        for item in known_devices:
            item["display_index"] = item["raw_index"]
            item["is_virtual"] = False
            final_display_list.append(item)

        for item in unknown_devices:
            current_run_index += 1
            item["display_index"] = current_run_index
            item["is_virtual"] = True
            final_display_list.append(item)

        list_html = ""
        for item in final_display_list:
            idx_text = str(item['display_index'])
            
            badge_color = "#eff6ff" 
            text_color = "#3b82f6"
            
            if item['is_virtual']:
                badge_color = "#f3e8ff" 
                text_color = "#7e22ce" 

            list_html += f"""
            <div class="device-card">
                <div class="card-top">
                    <span class="index-badge" style="background-color: {badge_color}; color: {text_color};">#{idx_text}</span>
                    <span class="status-dot"></span>
                </div>
                <div class="card-ip">{item['addr']}</div>
            </div>
            """
        
        if not final_display_list:
            list_html = """
            <div class="empty-state">
                <div class="empty-text">Scanning MuMu (Wide Range)...</div>
            </div>
            """

        html_content = f"""
        <!DOCTYPE html>
        <html lang="en">
        <head>
            <meta charset="UTF-8">
            <meta name="viewport" content="width=device-width, initial-scale=1.0">
            <title>MuMu Monitor Universal</title>
            <meta http-equiv="refresh" content="3">
            <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;600;700&display=swap" rel="stylesheet">
            <style>
                :root {{
                    --bg-color: #f8fafc;
                    --primary: #3b82f6;
                    --success: #22c55e;
                }}
                
                body {{
                    font-family: 'Inter', sans-serif;
                    background-color: var(--bg-color);
                    margin: 0;
                    padding: 20px;
                    color: #334155;
                }}

                .header {{
                    background: white;
                    padding: 15px 20px;
                    border-radius: 12px;
                    box-shadow: 0 1px 3px rgba(0,0,0,0.1);
                    margin-bottom: 20px;
                    display: flex;
                    justify-content: space-between;
                    align-items: center;
                }}

                .header h1 {{ margin: 0; font-size: 20px; color: #0f172a; }}
                .count-badge {{ 
                    background: #eff6ff; color: var(--primary); 
                    padding: 6px 16px; border-radius: 20px; font-weight: 700; font-size: 16px;
                }}

                /* Grid รองรับจอเยอะๆ ได้ดีขึ้น */
                .grid-container {{
                    display: grid;
                    grid-template-columns: repeat(auto-fill, minmax(120px, 1fr)); 
                    gap: 12px;
                }}

                .device-card {{
                    background: white;
                    border-radius: 10px;
                    padding: 12px;
                    border: 1px solid #e2e8f0;
                    display: flex;
                    flex-direction: column;
                    justify-content: center;
                    transition: all 0.2s;
                    box-shadow: 0 1px 2px rgba(0,0,0,0.05);
                }}
                
                .device-card:hover {{
                    border-color: var(--primary);
                    transform: translateY(-2px);
                    box-shadow: 0 4px 6px -1px rgba(0, 0, 0, 0.1);
                }}

                .card-top {{
                    display: flex;
                    justify-content: space-between;
                    align-items: center;
                    margin-bottom: 8px;
                }}

                .index-badge {{
                    font-size: 16px;
                    font-weight: 700;
                    padding: 2px 8px;
                    border-radius: 6px;
                }}

                .status-dot {{
                    width: 10px; height: 10px;
                    background-color: var(--success);
                    border-radius: 50%;
                    box-shadow: 0 0 5px var(--success);
                }}

                .card-ip {{
                    font-family: monospace;
                    font-size: 11px;
                    color: #64748b;
                    text-align: right;
                }}

                .empty-state {{
                    grid-column: 1 / -1;
                    text-align: center;
                    padding: 60px;
                    color: #94a3b8;
                    font-size: 18px;
                }}
            </style>
        </head>
        <body>
            <div class="header">
                <div style="display:flex; flex-direction:column;">
                    <h1>MuMu Monitor (Auto-Chain)</h1>
                    <span style="font-size:12px; color:#64748b;">Scanning Ports: 16000-19000, 7500-7750 (Excluding 7555)</span>
                </div>
                <span class="count-badge">Online: {len(final_display_list)}</span>
            </div>
            
            <div class="grid-container">
                {list_html}
            </div>
        </body>
        </html>
        """
        return html_content

    try:
        print(f"Starting Wide-Range Monitor at http://{SERVER_HOST}:{SERVER_PORT}")
        print("Scanning ranges: 7500-7750 and 16000-19000 ...")
        uvicorn.run(app, host=SERVER_HOST, port=SERVER_PORT, log_level="error")
    except:
        pass

if __name__ == "__main__":
    run_internal_adb_server()