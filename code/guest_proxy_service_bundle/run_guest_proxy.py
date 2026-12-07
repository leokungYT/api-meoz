# run_guest_proxy.py
"""
LINE Rangers guest-proxy launcher.

  python run_guest_proxy.py                 # auto-detect emulator, run until Ctrl+C
  python run_guest_proxy.py --serial 127.0.0.1:7555
  python run_guest_proxy.py --no-device     # just run the proxy, configure manually
  python run_guest_proxy.py --regenerate-certs
"""
from __future__ import annotations

import argparse
import logging
import signal
import sys
import time

import code.guest_proxy_service_bundle.config as config
from code.guest_proxy_service_bundle.guest_proxy_service_reconstructed import (
    ensure_proxy_running,
    stop_proxy,
    setup_device,
    cleanup_device,
    begin_nation_check,
    wait_for_nation_check,
    list_devices,
    proxy_status,
    regenerate_certs,
    get_stats,
    CA_HASH_FILENAME,
    PROXY_PORT,
)

logging.basicConfig(level=logging.INFO, format="[%(asctime)s] %(levelname)s %(message)s")
log = logging.getLogger("run_guest_proxy")


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="LINE Rangers guest proxy")
    p.add_argument("--serial", help="ADB serial to configure (default: auto-detect)")
    p.add_argument("--no-device", action="store_true",
                   help="run the proxy only; skip emulator configuration")
    p.add_argument("--nation", default=config.MOCK_NATION_CODE,
                   help=f"nation code to mock (default: {config.MOCK_NATION_CODE})")
    p.add_argument("--wait", type=int, default=30,
                   help="seconds to wait for the first nation check (default: 30)")
    p.add_argument("--regenerate-certs", action="store_true",
                   help="re-mint the CA + leaf certs with current extensions, then exit")
    p.add_argument("--status-interval", type=int, default=30,
                   help="seconds between status lines (0 to disable)")
    return p.parse_args()


def wait_for_device(preferred: str | None, timeout: int = 60) -> str | None:
    """Return a usable ADB serial, waiting up to `timeout` s for one to appear."""
    deadline = time.monotonic() + timeout
    warned = False
    while True:
        devices = list_devices()
        if preferred:
            if preferred in devices:
                return preferred
        elif devices:
            return devices[0]
        if time.monotonic() >= deadline:
            break
        if not warned:
            log.info("waiting for an emulator/device to come online...")
            warned = True
        time.sleep(2)

    if preferred and devices:
        log.warning("serial %s not found; using visible device %s (all: %s)",
                    preferred, devices[0], devices)
        return devices[0]
    return devices[0] if devices else None


def main() -> int:
    args = parse_args()

    if args.nation != config.MOCK_NATION_CODE:
        import code.guest_proxy_service_bundle.guest_proxy_service_reconstructed as svc
        svc.MOCK_NATION_CODE = args.nation

    if args.regenerate_certs:
        regenerate_certs()
        log.info("done. new Android CA filename: %s", CA_HASH_FILENAME)
        return 0

    print("=" * 60)
    print("LINE RANGERS GUEST PROXY SERVICE")
    print("=" * 60)
    print(f"  proxy port      : {PROXY_PORT}")
    print(f"  target host     : {config.TARGET_HOST}")
    print(f"  mock nation     : {args.nation}")
    print(f"  android CA file : {CA_HASH_FILENAME}")
    print(f"  adb binary      : {config.ADB_PATH}")
    print("=" * 60)

    # 1. proxy
    log.info("[1/3] starting proxy on port %d", PROXY_PORT)
    ensure_proxy_running()

    configured_serial: str | None = None

    # 2. device
    if args.no_device:
        log.info("[2/3] --no-device: skipping emulator configuration")
    else:
        log.info("[2/3] locating emulator...")
        serial = wait_for_device(args.serial)
        if serial:
            log.info("configuring device %s", serial)
            if setup_device(serial):
                configured_serial = serial
                log.info("device %s configured", serial)
            else:
                log.warning("device %s configuration incomplete - check root/iptables", serial)
        else:
            log.warning("no emulator found - start MuMu (or pass --serial), "
                        "or configure the proxy manually")

    # 3. nation check
    log.info("[3/3] waiting for nation check (<= %ds)...", args.wait)
    begin_nation_check()
    if wait_for_nation_check(args.wait):
        log.info("nation check answered (%s)", args.nation)
    else:
        log.info("no nation check yet - it will be answered when the game calls it")

    print()
    print("=" * 60)
    print("PROXY RUNNING - open LINE Rangers in the emulator and tap Guest Login")
    print("Ctrl+C to stop")
    print("=" * 60)

    stopping = False

    def shutdown(*_):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    last_status = 0.0
    try:
        while not stopping:
            time.sleep(0.5)
            if args.status_interval and time.monotonic() - last_status >= args.status_interval:
                last_status = time.monotonic()
                s = get_stats()
                log.info("status: conns=%d nation=%d passthrough=%d tls_err=%d up_err=%d",
                         s["connections"], s["nation_checks"], s["passthrough"],
                         s["tls_errors"], s["upstream_errors"])
    finally:
        log.info("stopping...")
        if configured_serial:
            cleanup_device(configured_serial)
            log.info("device %s restored", configured_serial)
        stop_proxy()
        log.info("final stats: %s", get_stats())
    return 0


if __name__ == "__main__":
    sys.exit(main())
