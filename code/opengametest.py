from ppadb.client import Client as AdbClient
import subprocess
import os
import time

PACKAGE = "com.linecorp.LGRGS"
ADB_PATH = os.path.join(os.path.dirname(__file__), "bin", "adb", "adb.exe")
if not os.path.exists(ADB_PATH):
    ADB_PATH = "adb"

def start_adb():
    print(f"ADB path: {ADB_PATH}")
    subprocess.run([ADB_PATH, "start-server"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1)

def _try_connect(port):
    try:
        r = subprocess.run([ADB_PATH, "connect", f"127.0.0.1:{port}"],
                           capture_output=True, text=True, timeout=1)
        return "connected" in r.stdout.lower() and "unable" not in r.stdout.lower()
    except:
        return False

def connect_mumu_devices():
    from concurrent.futures import ThreadPoolExecutor
    ports = [16384 + i * 32 for i in range(20)]
    with ThreadPoolExecutor(max_workers=20) as ex:
        results = list(ex.map(_try_connect, ports))
    print(f"  connect สำเร็จ {sum(results)} device")
    time.sleep(0.5)

def get_devices():
    start_adb()
    connect_mumu_devices()
    client = AdbClient(host="127.0.0.1", port=5037)
    devices = client.devices()
    return devices

def check_launcher(dv):
    focus = dv.shell("dumpsys window | grep mCurrentFocus")
    print(f"  mCurrentFocus: {focus.strip()}")
    return "Launcher" in focus or "launcher" in focus

def open_game(dv):
    # dv.shell(f"monkey -p {PACKAGE} -c android.intent.category.LAUNCHER 1")
    dv.shell("am start -n com.linecorp.LGRGS/.LineRangersAdr")

def main():
    devices = get_devices()
    if not devices:
        print("ไม่พบ device ที่เชื่อมต่ออยู่")
        return

    print(f"พบ {len(devices)} device:\n")
    for i, dv in enumerate(devices):
        print(f"  [{i}] {dv.serial}")

    idx = input("\nเลือก device (กด Enter เพื่อใช้ตัวแรก): ").strip()
    idx = int(idx) if idx.isdigit() else 0
    dv = devices[idx]

    print(f"\nใช้ device: {dv.serial}")
    print("-" * 40)

    print("เช็ค focus ปัจจุบัน...")
    on_home = check_launcher(dv)

    if on_home:
        print("✅ อยู่หน้า Launcher — กำลังเปิดเกม...")
        open_game(dv)
        time.sleep(3)
        print("✅ ส่งคำสั่งเปิดเกมแล้ว รอดูหน้าจอ")
    else:
        print("❌ ไม่ได้อยู่หน้า Launcher — ไม่เปิดเกม")
        print("   ลอง force-stop แล้ว กด HOME แล้วเช็คอีกครั้ง? (y/n): ", end="")
        ans = input().strip().lower()
        if ans == "y":
            print("  force-stop + HOME...")
            dv.shell(f"am force-stop {PACKAGE}")
            time.sleep(1)
            dv.shell("input keyevent KEYCODE_HOME")
            time.sleep(2)
            print("  เช็คอีกครั้ง...")
            on_home = check_launcher(dv)
            if on_home:
                print("✅ ตอนนี้อยู่หน้า Launcher แล้ว — เปิดเกม")
                open_game(dv)
                time.sleep(3)
                print("✅ ส่งคำสั่งเปิดเกมแล้ว")
            else:
                print("❌ ยังไม่อยู่หน้า Launcher — มีปัญหาอื่น")

if __name__ == "__main__":
    main()
