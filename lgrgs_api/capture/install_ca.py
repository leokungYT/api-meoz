# -*- coding: utf-8 -*-
"""Install the project Root CA into one emulator's system trust store.

Reuses the exact routine the guest proxy already uses (tmpfs over
/system/etc/security/cacerts + the Conscrypt APEX copy), so the capture proxy
can terminate TLS without touching the APK.

    python lgrgs_api/capture/install_ca.py --serial 127.0.0.1:16416
    python lgrgs_api/capture/install_ca.py --serial 127.0.0.1:16416 --verify
"""
import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.chdir(ROOT)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial", default=os.environ.get("LGRGS_SERIAL", "127.0.0.1:16416"))
    parser.add_argument("--verify", action="store_true", help="only report the current state")
    args = parser.parse_args()

    from src.automation import guest_proxy

    ca_key, ca_cert = guest_proxy._get_or_create_ca()
    name = guest_proxy.ca_hash_filename()
    print(f"CA file : {guest_proxy.CA_CERT_FILE}")
    print(f"On device: {guest_proxy.ANDROID_CACERTS}{name}")

    if args.verify:
        ok = guest_proxy._ca_installed(args.serial)
        print("installed" if ok else "NOT installed")
        return 0 if ok else 1

    ok = guest_proxy._install_ca(args.serial)
    print("CA installed" if ok else "CA install FAILED (need root on the device)")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
