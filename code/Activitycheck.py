from ppadb.client import Client as AdbClient
from concurrent.futures import ThreadPoolExecutor
import subprocess
import os

PACKAGE = "com.linecorp.LGRGS"
ADB_PATH = os.path.join(os.path.dirname(__file__), "bin", "adb", "adb.exe")
if not os.path.exists(ADB_PATH):
    ADB_PATH = "adb"

def start_adb():
    subprocess.run([ADB_PATH, "start-server"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

def _try_connect(port):
    try:
        r = subprocess.run([ADB_PATH, "connect", f"127.0.0.1:{port}"],
                           capture_output=True, text=True, timeout=1)
        return "connected" in r.stdout.lower() and "unable" not in r.stdout.lower()
    except:
        return False

def connect_mumu():
    ports = [16384 + i * 32 for i in range(20)]
    with ThreadPoolExecutor(max_workers=20) as ex:
        ex.map(_try_connect, ports)

def get_devices():
    start_adb()
    connect_mumu()
    return AdbClient(host="127.0.0.1", port=5037).devices()

def main():
    devices = get_devices()
    if not devices:
        print("ไม่พบ device")
        return

    print(f"พบ {len(devices)} device:")
    for i, dv in enumerate(devices):
        print(f"  [{i}] {dv.serial}")

    idx = input("\nเลือก device (Enter = ตัวแรก): ").strip()
    dv = devices[int(idx) if idx.isdigit() else 0]
    print(f"\nใช้ device: {dv.serial}\n" + "-" * 50)

    # วิธีที่ 1: resolve-activity
    print("[1] resolve-activity:")
    out = dv.shell(f"cmd package resolve-activity --brief {PACKAGE}")
    print(f"  {out.strip()}\n")

    # วิธีที่ 2: dumpsys package (หา MAIN + LAUNCHER)
    print("[2] MAIN activity จาก dumpsys package:")
    out = dv.shell(f"dumpsys package {PACKAGE}")
    for line in out.splitlines():
        if "android.intent.action.MAIN" in line or "LAUNCHER" in line or "Activity" in line:
            stripped = line.strip()
            if stripped:
                print(f"  {stripped}")

    # วิธีที่ 3: เช็ค activity ที่กำลัง focus อยู่ตอนนี้ (ถ้าเกมเปิดอยู่)
    print("\n[3] mCurrentFocus ตอนนี้:")
    focus = dv.shell("dumpsys window | grep mCurrentFocus")
    print(f"  {focus.strip()}")

if __name__ == "__main__":
    main()
