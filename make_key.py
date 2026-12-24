# -*- coding: utf-8 -*-
"""Offline Ed25519 License Key Generator for LEONARD API.

KEEP `private_keygen/` STRICTLY ON YOUR OWN PC — NEVER SHIP IT TO CUSTOMERS.

Usage:
  python make_key.py                     # interactive mode (used by MAKE_KEY.bat)
  python make_key.py --init-only         # ensure keypair exists (used by BUILD_EXE.bat)
  python make_key.py --hwid XXXX-XXXX-XXXX-XXXX --hours 24 [--note "customer"]
"""
from __future__ import annotations

import argparse
import base64
import datetime
import os
import struct
import subprocess
import sys
import time

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

HERE = os.path.dirname(os.path.abspath(__file__))
KEY_DIR = os.path.join(HERE, "private_keygen")
PRIV_PATH = os.path.join(KEY_DIR, "ed25519_private.pem")
PUB_PATH = os.path.join(KEY_DIR, "ed25519_public.txt")
LOG_PATH = os.path.join(KEY_DIR, "issued_keys.log")


def ensure_keypair() -> tuple[Ed25519PrivateKey, str]:
    """Load existing Ed25519 keypair, or generate a new one on first run."""
    os.makedirs(KEY_DIR, exist_ok=True)
    if os.path.isfile(PRIV_PATH):
        with open(PRIV_PATH, "rb") as fh:
            priv = serialization.load_pem_private_key(fh.read(), password=None)
        if not isinstance(priv, Ed25519PrivateKey):
            raise RuntimeError("Invalid private key type in ed25519_private.pem")
    else:
        priv = Ed25519PrivateKey.generate()
        pem = priv.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
        with open(PRIV_PATH, "wb") as fh:
            fh.write(pem)
        print(f"[keygen] Created new Private Key at: {PRIV_PATH}")
        print("[keygen] *** NEVER delete or share private_keygen/ folder! ***")

    raw_pub = priv.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    pub_b64 = base64.b64encode(raw_pub).decode("ascii")
    with open(PUB_PATH, "w", encoding="ascii") as fh:
        fh.write(pub_b64)
    return priv, pub_b64


def normalize_hwid_bytes(hwid: str) -> tuple[str, bytes]:
    clean = "".join(ch for ch in hwid.strip().upper() if ch in "0123456789ABCDEF")
    if len(clean) != 16:
        raise ValueError(f"Invalid HWID (must be 16 hex chars, e.g. 2220-1CF5-910C-6AE4), got: {hwid!r}")
    fmt = f"{clean[0:4]}-{clean[4:8]}-{clean[8:12]}-{clean[12:16]}"
    return fmt, bytes.fromhex(clean)


def issue_key(hwid: str, hours: float, note: str = "") -> tuple[str, str, int]:
    """Sign an offline HWID-bound LEONARD key valid for `hours` from now."""
    priv, _ = ensure_keypair()
    fmt_hwid, hwid_bytes = normalize_hwid_bytes(hwid)
    if hours <= 0:
        raise ValueError("Hours must be greater than 0")
    now = int(time.time())
    # Cap at year ~2999 so Windows datetime.fromtimestamp never overflows
    max_exp = 32503680000
    expires_at = min(now + int(round(hours * 3600)), max_exp)
    # 16-byte binary payload: 8-byte HWID + 8-byte big-endian uint64 expiry timestamp
    payload = hwid_bytes + struct.pack(">Q", expires_at)
    sig = priv.sign(payload)  # 64-byte Ed25519 signature
    token = base64.urlsafe_b64encode(payload + sig).decode("ascii").rstrip("=")
    key = f"LEONARD-{token}"

    try:
        exp_str = datetime.datetime.fromtimestamp(expires_at).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        exp_str = f"ts={expires_at}"
    created_str = datetime.datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S")
    with open(LOG_PATH, "a", encoding="utf-8") as fh:
        fh.write(f"[{created_str}] hwid={fmt_hwid} hours={hours} exp={exp_str} note={note!r} key={key}\n")
    return key, exp_str, expires_at


def _copy_clipboard(text: str) -> bool:
    try:
        subprocess.run(["clip"], input=text.encode("utf-8"), check=True, creationflags=0x08000000)
        return True
    except Exception:
        return False


def bake_license_config() -> str:
    """Write ENABLED=True + MODE='offline' + PUBLIC_KEY_B64 into license_config.py."""
    _, pub_b64 = ensure_keypair()
    cfg_path = os.path.join(HERE, "license_config.py")
    content = (
        "# -*- coding: utf-8 -*-\n"
        '"""Auto-baked build config (restored after Nuitka build)."""\n\n'
        "ENABLED = True\n"
        'MODE = "offline"\n'
        f"PUBLIC_KEY_B64 = {pub_b64!r}\n"
        'SERVER_URL = ""\n'
        'SIGNING_SECRET = ""\n'
        "HEARTBEAT_SEC = 60\n"
    )
    with open(cfg_path, "w", encoding="utf-8") as fh:
        fh.write(content)
    return pub_b64


def main():
    ap = argparse.ArgumentParser(description="LEONARD Offline Ed25519 License Key Generator")
    ap.add_argument("--init-only", action="store_true", help="Only create keypair if missing")
    ap.add_argument("--bake-config", action="store_true", help="Bake Public Key into license_config.py for EXE build")
    ap.add_argument("--hwid", default="", help="Customer HWID (XXXX-XXXX-XXXX-XXXX)")
    ap.add_argument("--hours", type=float, default=0.0, help="Duration in hours (e.g. 24, 168, 720)")
    ap.add_argument("--note", default="", help="Optional customer note")
    args = ap.parse_args()

    _, pub_b64 = ensure_keypair()
    if args.bake_config:
        bake_license_config()
        print(f"[keygen] Baked ENABLED=True + Public Key into license_config.py ({pub_b64[:12]}...)")
        return
    if args.init_only:
        print(f"[keygen] Public Key ready: {pub_b64}")
        return

    hwid = args.hwid.strip()
    hours = args.hours
    note = args.note.strip()

    if not hwid:
        print("=" * 60)
        print("  LEONARD Offline Key Generator (Ed25519 + HWID Lock)")
        print("=" * 60)
        hwid = input("1) Customer HWID (e.g. 2220-1CF5-910C-6AE4): ").strip()
    if hours <= 0:
        raw_h = input("2) Duration in hours (e.g. 1, 12, 24, 168=7d, 720=30d): ").strip()
        hours = float(raw_h)
    if not note and not args.hwid:
        note = input("3) Note / Customer name (optional): ").strip()

    key, exp_str, _ = issue_key(hwid, hours, note=note)
    copied = _copy_clipboard(key)

    print()
    print("=" * 60)
    print(f"  HWID      : {normalize_hwid_bytes(hwid)[0]}")
    print(f"  Duration  : {hours:g} hours (expires {exp_str})")
    if note:
        print(f"  Note      : {note}")
    print("-" * 60)
    print(f"  KEY       : {key}")
    print("-" * 60)
    if copied:
        print("  [OK] Key copied to clipboard! Press Ctrl+V to send.")
    print(f"  [i] Saved history to: {LOG_PATH}")
    print("=" * 60)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"\n[ERROR] {exc}")
        sys.exit(1)
