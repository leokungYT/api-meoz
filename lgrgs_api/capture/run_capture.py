# -*- coding: utf-8 -*-
"""Start a TLS capture session for LINE Rangers on one emulator.

What it does, in order:
  1. installs the project Root CA into the emulator's system trust store
     (reuses src/automation/guest_proxy.py, needs root)
  2. points the emulator at a local mitmproxy instance
       route=proxy     -> `adb reverse` + global http_proxy (Java/OkHttp stacks)
       route=iptables  -> NAT redirect of tcp/443 to the host (native TLS too)
  3. runs mitmdump with capture/addon.py, which writes flows.jsonl + bodies
  4. restores the device (proxy off, iptables rule removed) on exit

Examples:
    python lgrgs_api/capture/run_capture.py --launch
    python lgrgs_api/capture/run_capture.py --route iptables --duration 120
    python lgrgs_api/capture/run_capture.py --serial 127.0.0.1:16416 --no-ca
"""
import argparse
import os
import shutil
import signal
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.chdir(ROOT)

PKG = "com.linecorp.LGRGS"
ACTIVITY = f"{PKG}/.LineRangersAdr"
CADIR = os.path.join(ROOT, "lgrgs_api", "_certs")


def _mitmdump() -> str:
    # Prefer the binary next to the running interpreter: a system-wide mitmdump
    # may be a different mitmproxy version than the one this venv has, and the
    # addon imports `mitmproxy.ctx` from whichever install launches it.
    for name in ("mitmdump.exe", "mitmdump"):
        candidate = os.path.join(os.path.dirname(sys.executable), name)
        if os.path.exists(candidate):
            return candidate
    exe = shutil.which("mitmdump")
    if exe:
        return exe
    raise SystemExit("mitmdump not found — pip install mitmproxy")


def _prepare_cadir(guest_proxy) -> None:
    """mitmproxy expects mitmproxy-ca.pem; reuse the FastGuest CA the bots use."""
    guest_proxy._get_or_create_ca()
    os.makedirs(CADIR, exist_ok=True)
    combined = os.path.join(CADIR, "mitmproxy-ca.pem")
    with open(guest_proxy.CA_KEY_FILE, "rb") as key, open(guest_proxy.CA_CERT_FILE, "rb") as cert:
        data = key.read().rstrip() + b"\n" + cert.read()
    with open(combined, "wb") as out:
        out.write(data)
    print(f"[capture] mitmproxy CA -> {combined}")


def _apply_route(guest_proxy, serial: str, route: str, port: int) -> str:
    adb = guest_proxy._adb
    if route == "proxy":
        adb(serial, "reverse", f"tcp:{port}", f"tcp:{port}", timeout=10)
        adb(serial, "shell", "settings", "put", "global", "http_proxy", f"127.0.0.1:{port}", timeout=10)
        return "proxy"
    host_ip = guest_proxy._detect_host_ip(serial)
    if not host_ip:
        raise SystemExit("could not detect a host address reachable from the emulator")
    # Transparent mode must not also carry a system proxy, or the few stacks that
    # honour it would be proxied twice.
    adb(serial, "shell", "settings", "put", "global", "http_proxy", ":0", timeout=10)
    guest_proxy._su(serial, "iptables -t nat -D OUTPUT -p tcp --dport 443 "
                            f"-j DNAT --to-destination {host_ip}:{port} 2>/dev/null")
    guest_proxy._su(serial, "iptables -t nat -A OUTPUT -p tcp --dport 443 "
                            f"-j DNAT --to-destination {host_ip}:{port}")
    print(f"[capture] iptables: tcp/443 -> {host_ip}:{port}")
    return host_ip


def _restore_route(guest_proxy, serial: str, route: str, port: int, host_ip: str = "") -> None:
    adb = guest_proxy._adb
    try:
        if route == "proxy":
            adb(serial, "shell", "settings", "put", "global", "http_proxy", ":0", timeout=10)
            adb(serial, "reverse", "--remove", f"tcp:{port}", timeout=10)
        elif host_ip:
            guest_proxy._su(serial, "iptables -t nat -D OUTPUT -p tcp --dport 443 "
                                    f"-j DNAT --to-destination {host_ip}:{port}")
    except Exception as exc:
        print(f"[capture] restore warning: {exc}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial", default=os.environ.get("LGRGS_SERIAL", "127.0.0.1:16416"))
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--route", choices=("proxy", "iptables"), default="proxy")
    parser.add_argument("--out", default=os.path.join("lgrgs_api", "_captures"))
    parser.add_argument("--launch", action="store_true", help="force-stop and start the game")
    parser.add_argument("--no-ca", action="store_true", help="skip CA installation")
    parser.add_argument("--relax-tls", action="store_true",
                        help="rewrite /login clientNetworkSetting to disable the game's "
                             "own certificate check (needed for gameplay endpoints)")
    parser.add_argument("--duration", type=int, default=0,
                        help="stop after N seconds (default: wait for Ctrl+C)")
    args = parser.parse_args()

    from src.automation import guest_proxy

    if not args.no_ca:
        ok = guest_proxy._install_ca(args.serial)
        print(f"[capture] CA installed: {ok}")
        if not ok:
            print("[capture] continuing anyway — pinned/native TLS will fail to decrypt")

    _prepare_cadir(guest_proxy)
    host_ip = _apply_route(guest_proxy, args.serial, args.route, args.port)

    addon = os.path.join(ROOT, "lgrgs_api", "capture", "addon.py")
    cmd = [
        _mitmdump(),
        "-p", str(args.port),
        "-s", addon,
        "--set", f"lgrgs_out={args.out}",
        "--set", f"cadir={CADIR}",
        "--set", "confdir=" + CADIR,
        "--set", "stream_large_bodies=10m",
        "--ssl-insecure",
    ]
    if args.relax_tls:
        cmd += ["--set", "lgrgs_relax_tls=true"]
    print("[capture] " + " ".join(cmd), flush=True)
    # CREATE_NEW_PROCESS_GROUP keeps CTRL_BREAK aimed at mitmdump; without it the
    # break also lands on this process and kills the capture before it flushes.
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    proc = subprocess.Popen(cmd, creationflags=flags)

    try:
        if args.launch:
            guest_proxy._adb(args.serial, "shell", "am", "force-stop", PKG, timeout=10)
            time.sleep(1)
            guest_proxy._adb(args.serial, "shell", "am", "start", "-n", ACTIVITY, timeout=15)
            print("[capture] game launched — drive Guest Login / stage / gacha now")

        if args.duration:
            print(f"[capture] running {args.duration}s ...")
            for _ in range(args.duration):
                if proc.poll() is not None:
                    break
                time.sleep(1)
        else:
            print("[capture] Ctrl+C to stop")
            while proc.poll() is None:
                time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        _restore_route(guest_proxy, args.serial, args.route, args.port, host_ip)
        if proc.poll() is None:
            if os.name == "nt":
                proc.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        print("[capture] device restored")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
