import subprocess
import os

ADB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bin", "adb", "adb.exe")

def get_devices():
    r = subprocess.run([ADB, "devices"], capture_output=True, text=True)
    return [line.split("\t")[0] for line in r.stdout.splitlines()[1:] if "\tdevice" in line]

def get_package(device_id):
    r = subprocess.run(
        [ADB, "-s", device_id, "shell", "dumpsys window | grep mCurrentFocus"],
        capture_output=True, text=True
    )
    for line in r.stdout.splitlines():
        if "/" in line:
            pkg = line.strip().split()[-1]
            return pkg.split("/")[0].lstrip("{")
    return "Unknown"

def force_stop(device_id, package):
    r = subprocess.run([ADB, "-s", device_id, "shell", "am force-stop", package], capture_output=True, text=True)
    return r.returncode == 0

# ─── ปิด package นี้ในทุก device ───
TARGET = "com.mumu.store"

devices = get_devices()
print(f"พบ {len(devices)} device\n")
# for dev in devices:
#     pkg = get_package(dev)
#     print(f"  {dev}  =>  {pkg}")

# หากต้องการปิดโปรแกรม ให้ uncomment บรรทัดด้านล่าง
for dev in devices:
    result = force_stop(dev, TARGET)
    print(f"  {dev}  force-stop '{TARGET}' -> {'OK' if result else 'FAIL'}")
