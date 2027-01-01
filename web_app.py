#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""web_app.py — local-only control panel for NoelAPI's lgrgs_api.

Usage:
  python web_app.py                 # http://127.0.0.1:8770
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import os
import re
import shutil
import sys
import threading
import time
import traceback
import uuid
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

for _s in (sys.stdout, sys.stderr):
    try:
        if _s and hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

_IS_COMPILED = ("__compiled__" in globals()) or bool(getattr(sys, "frozen", False))
BUNDLE_DIR = os.path.dirname(os.path.abspath(__file__))
HERE = os.path.dirname(os.path.abspath(sys.argv[0])) if _IS_COMPILED else BUNDLE_DIR
for _p in (HERE, BUNDLE_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import license_client
from lgrgs_api.flows import runner, session as store


CHAN_PROXY_DIR = os.path.join(HERE, "bin", "chan-proxy")
DEFAULT_PROXY_FILE = os.path.join(HERE, "bin", "proxy.txt")


def _chan_proxy_has_content():
    if not os.path.isdir(CHAN_PROXY_DIR):
        return False
    try:
        for name in os.listdir(CHAN_PROXY_DIR):
            low = name.lower()
            if not low.endswith(".txt"):
                continue
            # README and notes do not count as pool content.
            if low in ("readme.txt", "notes.txt") or low.startswith("readme."):
                continue
            full = os.path.join(CHAN_PROXY_DIR, name)
            try:
                if os.path.getsize(full) > 0:
                    return True
            except OSError:
                continue
    except OSError:
        pass
    return False


def _resolve_proxy_source():
    """Pick the active pool source. Priority:
    1. bin/chan-proxy/ when it holds a non-empty *.txt (override).
    2. bin/proxy.txt when it exists and is non-empty.
    3. bin/chan-proxy/ as last resort.
    Returns (path, kind) where kind is 'chan-proxy', 'proxy.txt', or 'none'.
    """
    if _chan_proxy_has_content():
        return CHAN_PROXY_DIR, "chan-proxy"
    try:
        if os.path.isfile(DEFAULT_PROXY_FILE) and os.path.getsize(DEFAULT_PROXY_FILE) > 0:
            return DEFAULT_PROXY_FILE, "proxy.txt"
    except OSError:
        pass
    if os.path.isdir(CHAN_PROXY_DIR):
        return CHAN_PROXY_DIR, "chan-proxy"
    return DEFAULT_PROXY_FILE, "none"


WEB_PROXY_FILE = os.path.join(CHAN_PROXY_DIR, "web_proxies.txt")


def _normalize_proxy_lines(raw_text: str, protocol: str = "http") -> list[str]:
    proto = "socks5" if str(protocol or "").lower().strip() == "socks5" else "http"
    out = []
    for raw in str(raw_text or "").splitlines():
        ln = raw.strip()
        if not ln or ln.startswith(("#", ";")):
            continue
        if " " in ln or "\t" in ln or ":" not in ln:
            continue
        if "://" in ln:
            out.append(ln)
            continue
        parts = ln.split(":")
        if "@" not in ln and len(parts) == 4 and parts[1].isdigit():
            host, port, user, pwd = parts
            out.append(f"{proto}://{user}:{pwd}@{host}:{port}")
        else:
            out.append(f"{proto}://{ln}")
    return out


def _find_tuto_classic_banner(overview_rows, chain, targets):
    """Return the starter 4-Ruby CLASSIC gacha banner (``grp_gacha_tuto_12.4`` idx=1).

    Pulled once per guest (4 Rubies, no tickets) when ``tuto_classic`` is enabled
    so newly rerolled guests match manual ADB rerolls. Returns ``None`` if the
    caller's chain already includes that banner.
    """
    existing = {(str(b.get("group") or ""), int(b.get("index") or 1)) for b in (chain or [])}
    picked = None
    for row in overview_rows or []:
        grp = str(row.get("group") or "")
        gid = str(row.get("gacha_id") or "")
        idx = int(row.get("index") or 1)
        disp = str(row.get("display") or "").upper()
        ruby = int(row.get("ruby") or 0)
        if not grp or not gid or idx != 1:
            continue
        if grp == "grp_gacha_tuto_12.4" or ("tuto" in grp.lower() and disp == "CLASSIC" and ruby == 4):
            picked = (grp, gid, idx, ruby or 4)
            break
    if picked is None:
        picked = ("grp_gacha_tuto_12.4", "gacha_grp_tuto_12.4", 1, 4)
    grp, gid, idx, ruby = picked
    if (grp, idx) in existing:
        return None
    return {
        "group": grp,
        "gacha": gid,
        "index": idx,
        "targets": targets,
        "pay": "ruby",
        "per_cap": 1,
        "min_ruby": ruby,
        "auto": True,
        "role_label": f"Classic เริ่มต้น ({ruby} ruby)",
    }


UI_STATE_FILE = os.path.join(HERE, "bin", "ui_state.json")
_UI_STATE_LOCK = threading.Lock()


def _load_ui_state() -> dict:
    with _UI_STATE_LOCK:
        if not os.path.isfile(UI_STATE_FILE):
            return {}
        try:
            with open(UI_STATE_FILE, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}


def _save_ui_state(payload: dict) -> dict:
    with _UI_STATE_LOCK:
        cur = {}
        if os.path.isfile(UI_STATE_FILE):
            try:
                with open(UI_STATE_FILE, "r", encoding="utf-8") as fh:
                    old = json.load(fh)
                if isinstance(old, dict):
                    cur = old
            except Exception:
                pass
        for k in ("banners", "picked", "sel", "list", "xg_list", "settings", "hero_presets"):
            if k in payload and payload[k] is not None:
                cur[k] = payload[k]
        cur["updated_at"] = int(time.time())
        os.makedirs(os.path.dirname(UI_STATE_FILE), exist_ok=True)
        tmp = UI_STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(cur, fh, ensure_ascii=False)
        os.replace(tmp, UI_STATE_FILE)
        return cur


def _read_proxy_text() -> tuple[str, str]:
    if os.path.isfile(WEB_PROXY_FILE):
        try:
            with open(WEB_PROXY_FILE, "r", encoding="utf-8") as fh:
                return fh.read(), "chan-proxy"
        except OSError:
            pass
    path, kind = _resolve_proxy_source()
    if kind == "chan-proxy" and os.path.isdir(path):
        chunks = []
        for fn in sorted(os.listdir(path)):
            low = fn.lower()
            if not low.endswith(".txt") or low in ("readme.txt", "notes.txt") or low.startswith("readme."):
                continue
            try:
                with open(os.path.join(path, fn), "r", encoding="utf-8") as fh:
                    txt = fh.read().strip()
                    if txt:
                        chunks.append(txt)
            except OSError:
                continue
        return "\n".join(chunks), "chan-proxy"
    if os.path.isfile(DEFAULT_PROXY_FILE):
        try:
            with open(DEFAULT_PROXY_FILE, "r", encoding="utf-8") as fh:
                return fh.read(), "proxy.txt"
        except OSError:
            pass
    return "", "chan-proxy"


def _save_proxy_text(raw_text: str, protocol: str = "http", target: str = "chan-proxy") -> dict:
    tgt = "proxy.txt" if str(target or "").strip() == "proxy.txt" else "chan-proxy"
    lines = _normalize_proxy_lines(raw_text, protocol=protocol)
    if tgt == "proxy.txt":
        os.makedirs(os.path.dirname(DEFAULT_PROXY_FILE), exist_ok=True)
        with open(DEFAULT_PROXY_FILE, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + ("\n" if lines else ""))
    else:
        os.makedirs(CHAN_PROXY_DIR, exist_ok=True)
        if lines:
            with open(WEB_PROXY_FILE, "w", encoding="utf-8") as fh:
                fh.write("\n".join(lines) + "\n")
        elif os.path.isfile(WEB_PROXY_FILE):
            try:
                os.remove(WEB_PROXY_FILE)
            except OSError:
                pass
    for holder in (_ACTIVE_FARM_BALANCER, _ACTIVE_PVP_BALANCER):
        bal = holder[0]
        if bal is not None:
            try:
                p_src, p_kind = _resolve_proxy_source()
                new_pool = runner.load_proxy_pool(p_src) if p_kind != "none" else []
                bal.reload(new_pool)
            except Exception:
                pass
    st = _proxy_status()
    st["ok"] = True
    st["saved_count"] = len(lines)
    st["target"] = tgt
    return st


def _read_webshare_cfg() -> dict:
    try:
        import revive_mumu_adb as _mumu
        lc = _mumu.load_mumu_login_config()
        return {
            "username": str(lc.get("username") or ""),
            "password": str(lc.get("password") or ""),
            "ip_start": int(lc.get("ip_start") or 1),
            "ip_count": int(lc.get("ip_count") or 1000),
            "ws_port": int(lc.get("ws_port") or 0),
        }
    except Exception:
        return {"username": "", "password": "", "ip_start": 1, "ip_count": 1000, "ws_port": 0}


def _handle_proxy_post(body: dict) -> dict:
    import revive_mumu_adb as _mumu
    mode = str(body.get("mode") or "").strip().lower()
    raw_text = str(body.get("text") or "")
    protocol = str(body.get("protocol") or "http")
    target = str(body.get("target") or "chan-proxy")
    if mode == "webshare" or any(k in body for k in ("username", "password")):
        u = _mumu.clean_webshare_base_user(str(body.get("username") or ""))
        pw = str(body.get("password") or "").strip()
        ip_start = max(1, int(body.get("ip_start") or 1))
        ip_count = max(1, min(5000, int(body.get("ip_count") or 1000)))
        ws_port = int(body.get("ws_port") or 0)
        _mumu.save_mumu_login_config({
            "username": u,
            "password": pw,
            "ip_start": ip_start,
            "ip_count": ip_count,
            "ws_port": ws_port,
        })
        if mode == "webshare":
            if not u or not pw:
                return {"ok": False, "err": "กรุณากรอก Username และ Password ของ Webshare ก่อน"}
            norm_text, nu, npw, cnt = _mumu.build_proxy_pool_text("", u, pw, ip_start, ip_count, ws_port)
            if not cnt:
                return {"ok": False, "err": "สร้างรายการ Webshare IP ไม่สำเร็จ (ตรวจสอบ Username/Password หรืออินเทอร์เน็ต)"}
            raw_text = norm_text
            protocol = "http"
    out = _save_proxy_text(raw_text, protocol=protocol, target=target)
    out.update(_read_webshare_cfg())
    out["text"] = raw_text if mode == "webshare" else None
    return out


def _handle_proxy_test_post(body: dict) -> dict:
    import revive_mumu_adb as _mumu
    from src.automation import proxy_bridge as _pb
    u = _mumu.clean_webshare_base_user(str(body.get("username") or ""))
    pw = str(body.get("password") or "").strip()
    ip_start = max(1, int(body.get("ip_start") or 1))
    ws_port = int(body.get("ws_port") or 0)
    custom_text = str(body.get("text") or "")
    valid_custom = [
        ln.strip() for ln in custom_text.splitlines()
        if ln.strip() and _pb.parse_proxy_line(ln.strip()) is not None
    ] if str(body.get("mode") or "") != "webshare" else []
    best_port = ws_port
    if u and pw and (str(body.get("mode") or "") == "webshare" or not valid_custom):
        best_port = ws_port if ws_port > 0 else _mumu.pick_best_webshare_port(u, pw, ip_index=ip_start)
        sample_lines = _mumu.build_webshare_backbone_lines(u, pw, ip_start=ip_start, ip_count=1, port=best_port)
        specs = _pb.parse_proxy_list("\n".join(sample_lines))
    elif valid_custom:
        specs = _pb.parse_proxy_list("\n".join(valid_custom[:5]))[:5]
    else:
        return {"ok": False, "err": "กรุณากรอก Username และ Password หรือวางรายการ Proxy ก่อน"}
    results = _pb.test_proxy_list(specs, max_workers=min(5, len(specs)))
    ok_res = [r for r in results if r.get("ok")]
    ips = [str(r.get("ip") or "") for r in ok_res[:3] if r.get("ip")]
    best_ms = min([int(r.get("latency_ms") or 0) for r in ok_res], default=0)
    if not best_port and ok_res and specs:
        best_port = specs[0].port
    hint = ""
    if not ok_res:
        for r in results:
            if "407" in str(r.get("error") or ""):
                hint = "❌ Webshare ปฏิเสธ (407): ตรวจสอบ Username/Password หรือช่วง IP (-1..1000)"
                break
    return {
        "ok": True, "alive": len(ok_res), "total": len(results),
        "ips": ips, "best_ms": best_ms, "best_port": best_port, "hint": hint,
    }


def _proxy_status():
    """Snapshot of the active proxy source for the UI badge."""
    path, kind = _resolve_proxy_source()
    pool = runner.load_proxy_pool(path) if kind != "none" else []
    sample = ""
    if pool:
        first = pool[0]
        at = first.rfind("@")
        sample = first[at + 1:] if at >= 0 else first.split("://", 1)[-1]
    rel = os.path.relpath(path, HERE).replace("\\", "/") if os.path.exists(path) else "bin/proxy.txt"
    return {"kind": kind, "source": rel, "entries": len(pool), "sample": sample,
            "has_override": _chan_proxy_has_content()}

WEB_DIR = (
    os.path.join(BUNDLE_DIR, "web")
    if os.path.isdir(os.path.join(BUNDLE_DIR, "web"))
    else os.path.join(HERE, "web")
)
ACCOUNTS_DIR = store.DEFAULT_DIR
HIT_DIR = os.path.join(ACCOUNTS_DIR, "HIT")
NORAND_DIR = os.path.join(ACCOUNTS_DIR, "NORANDOM")
CHECKED_DIR = os.path.join(ACCOUNTS_DIR, "CHECKED")
CHECKED_HIT_DIR = os.path.join(HERE, "checked-hit")
CHECKED_DB = os.path.join(CHECKED_DIR, "_db.json")
CHECKED_LOCK = threading.Lock()
LOGIN_DIR = os.path.join(ACCOUNTS_DIR, "LOGIN_BATCH")
LOGIN_DB = os.path.join(LOGIN_DIR, "_db.json")
TEAM_DIR = os.path.join(ACCOUNTS_DIR, "TEAM_SHOW")
TEAM_DB = os.path.join(TEAM_DIR, "_db.json")
XML_GACHA_DIR = os.path.join(HERE, "xml-to-random")
XML_GACHA_HIT_DIR = os.path.join(XML_GACHA_DIR, "hit")
XML_GACHA_NORAND_DIR = os.path.join(XML_GACHA_DIR, "norandom")
XML_GACHA_DB = os.path.join(XML_GACHA_DIR, "_db.json")
FARM_DIR = os.path.join(ACCOUNTS_DIR, "FARM_RUBY")
FARM_DB = os.path.join(FARM_DIR, "_db.json")
FROG_DIR = os.path.join(ACCOUNTS_DIR, "FROG_SELL")
FROG_DB = os.path.join(FROG_DIR, "_db.json")
PVP_DIR = os.path.join(ACCOUNTS_DIR, "PVP_GRIND")
PVP_DB = os.path.join(PVP_DIR, "_db.json")
REVIVE_DIR = os.path.join(ACCOUNTS_DIR, "REVIVED_XML")
REVIVE_DB = os.path.join(REVIVE_DIR, "_db.json")
HELP_XML_DIR = os.path.join(HERE, "help-xml")

# --- VPN rotator (inline, no external swap_bot.py) ---
import random as _random
import subprocess as _sp

PROJ_ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))

# ---------- live-reload (SSE + file watcher) ----------
LIVERELOAD_TICK = [0]            # bumped on any watched-file change
_LR_PY_STAMP = [0.0]             # latest mtime across watched .py files
BOOT_ID = str(int(time.time()))  # changes each process start — client reloads on mismatch

def _lr_scan_files():
    """Return (max_web_mtime, max_py_mtime) across watched folders."""
    import glob as _glob
    web_m = 0.0; py_m = 0.0
    for root, patterns, bucket in (
        (WEB_DIR, ("*.html", "*.js", "*.css"), "web"),
        (os.path.join(HERE, "lgrgs_api"), ("**/*.py",), "py"),
    ):
        for pat in patterns:
            for p in _glob.glob(os.path.join(root, pat), recursive=True):
                try:
                    m = os.path.getmtime(p)
                    if bucket == "web" and m > web_m: web_m = m
                    if bucket == "py"  and m > py_m: py_m = m
                except Exception: pass
    try:
        m = os.path.getmtime(os.path.join(HERE, "web_app.py"))
        if m > py_m: py_m = m
    except Exception: pass
    return web_m, py_m

def _lr_watcher():
    """Thread: bump LIVERELOAD_TICK on web change; os.execv on .py change."""
    web0, py0 = _lr_scan_files()
    _LR_PY_STAMP[0] = py0
    while True:
        time.sleep(1.0)
        try:
            web, py = _lr_scan_files()
            if py > py0 + 0.1:
                print("[livereload] .py changed → restarting process")
                LIVERELOAD_TICK[0] += 1   # bump so last SSE client sees change
                time.sleep(0.3)
                import subprocess as _sp_lr
                _sp_lr.Popen([sys.executable, os.path.abspath(sys.argv[0])] + sys.argv[1:])
                os._exit(0)
            if web > web0 + 0.1:
                print(f"[livereload] web asset changed → notify clients")
                LIVERELOAD_TICK[0] += 1
                web0 = web
        except Exception:
            pass

# rare/obscure ExpressVPN regions — lower contention than US/UK/SG
_RARE_COUNTRIES = [
    "Uruguay","Uzbekistan","Venezuela","Bangladesh","Belarus","Bermuda","Bhutan",
    "Bolivia","Bosnia and Herzegovina","Bulgaria","Chile","Colombia","Costa Rica",
    "Croatia","Cuba","Cyprus","Dominican Republic","Ecuador","Albania","Algeria",
    "Andorra","Armenia","Azerbaijan","Georgia","Guatemala","Honduras","Iceland",
    "Kazakhstan","Kenya","Kyrgyzstan","Latvia","Liechtenstein","Lithuania",
    "Luxembourg","Malta","Mongolia","Montenegro","Moldova","Monaco","Nepal",
    "Nicaragua","North Macedonia","Pakistan","Panama","Paraguay","Peru","Serbia",
    "Slovakia","Slovenia","Sri Lanka","Tajikistan","Trinidad and Tobago","Tunisia",
    "Turkmenistan","Jersey","Isle of Man","Jamaica","Bahamas","Barbados","Belize",
    "Haiti","El Salvador","Suriname","Guyana","Aruba","Cayman Islands",
    "British Virgin Islands","Puerto Rico","Greenland","Faroe Islands","Gibraltar",
    "Guernsey","San Marino","Kosovo","Mauritius","Morocco","Nigeria","Ghana",
    "Angola","Ethiopia","Zimbabwe","Zambia","Senegal","Rwanda","Uganda","Tanzania",
    "Mozambique","Botswana","Cameroon","Madagascar","Mali","Namibia","Jordan",
    "Lebanon","Oman","Bahrain","Qatar","Kuwait","Iraq","Palestine","Afghanistan",
    "Maldives","Papua New Guinea","Fiji",
]

_VPN_CLI_DIRS = [
    r"C:\Program Files (x86)\ExpressVPN\services",
    r"C:\Program Files\ExpressVPN\services",
    r"C:\Program Files (x86)\ExpressVPN",
    r"C:\Program Files\ExpressVPN",
]

def _find_vpn_cli():
    for d in _VPN_CLI_DIRS:
        p = os.path.join(d, "expressvpnctl.exe")
        if os.path.exists(p):
            return p
    # ExpressVPN 12.x puts the ctl binary in the install root, and some builds
    # nest it deeper — glob both trees before giving up.
    import glob as _glob
    for pat in (r"C:\Program Files\ExpressVPN\**\expressvpnctl.exe",
                r"C:\Program Files (x86)\ExpressVPN\**\expressvpnctl.exe"):
        hits = _glob.glob(pat, recursive=True)
        if hits:
            return hits[0]
    import shutil as _sh
    return _sh.which("expressvpnctl.exe")

VPN_CLI = _find_vpn_cli()
VPN_LOCATIONS: list[str] = []  # populated at startup
_rotate_lock = threading.Lock()
_last_rotate = [0.0]
_recent_locs: list[str] = []

def _vpn_run(args, timeout=60):
    if not VPN_CLI:
        return 1, "no expressvpnctl.exe"
    try:
        r = _sp.run([VPN_CLI, *args], capture_output=True, text=True,
                    encoding="utf-8", errors="replace", timeout=timeout,
                    creationflags=0x08000000)  # CREATE_NO_WINDOW
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except Exception as exc:
        return 1, str(exc)

def _vpn_fetch_locations():
    global VPN_LOCATIONS
    if not VPN_CLI:
        return
    rc, out = _vpn_run(["get", "regions"], timeout=60)
    if rc != 0 and _vpn_is_service_down(out):
        if _vpn_restart_service():
            rc, out = _vpn_run(["get", "regions"], timeout=60)
    if rc != 0:
        print(f"[vpn] get regions failed: {out[:120]}"); return
    locs = []
    for line in out.splitlines():
        s = line.strip().strip('"').strip()
        if not s or s.lower().startswith(("smart","region","----","available","to connect","note")):
            continue
        if len(s) > 2 and s[0].isdigit() and s[1] in ".:":
            s = s[2:].strip().strip('"').strip()
        if s and len(s) > 1:
            locs.append(s)
    rare_lc = {c.lower() for c in _RARE_COUNTRIES}
    picked = sorted({l for l in locs if any(r in l.lower() for r in rare_lc)})
    VPN_LOCATIONS = picked or list(_RARE_COUNTRIES)
    print(f"[vpn] loaded {len(VPN_LOCATIONS)} rare regions")

def _vpn_is_connected():
    """True only when the status line says so.

    The old check was ``"connected" in out and "not connected" not in out``,
    which matches "Disconnected" (substring) and also matches the unrelated
    line "Network Lock: enabled when connected" — so it reported connected
    while disconnected, and every failed swap looked like a success.
    """
    rc, out = _vpn_run(["status"], timeout=30)
    if rc != 0:
        return False
    first = next((ln.strip() for ln in out.splitlines() if ln.strip()), "")
    low = first.lower()
    if low.startswith("disconnected") or low.startswith("not connected"):
        return False
    return low.startswith("connected")

def _pick_next_location():
    if not VPN_LOCATIONS: return None
    recent_ban = set(_recent_locs[-4:])
    candidates = [x for x in VPN_LOCATIONS if x not in recent_ban] or list(VPN_LOCATIONS)
    return _random.choice(candidates)

def _vpn_harden_settings():
    """Disable Network Lock & Lightway Turbo at startup to prevent ExpressVPN
    v14.3 dual-tunnel / WFP firewall deadlocks during long rotation runs.
    """
    if not VPN_CLI:
        return
    for args in (["set", "networklock", "false"], ["set", "lightwayTurbo", "false"]):
        try:
            _vpn_run(args, timeout=15)
        except Exception:
            pass


_VPN_KILL_LOCK = threading.Lock()
_VPN_KILL_PROCS = (
    "ExpressVPN.exe", "ExpressVPN.AppService.exe", "ExpressVPN.NotificationService.exe",
    "expressvpn-lightway.exe", "expressvpn-lightway-client.exe", "expressvpn-lightway-rs.exe",
    "expressvpn-openvpn.exe", "expressvpn-wireguard-client.exe", "expressvpn-unbound.exe",
    "NordVPN.exe", "nordvpn-service.exe", "Surfshark.exe",
    "ProtonVPN.exe", "ProtonVPNService.exe", "wireguard.exe",
    "openvpn.exe", "openvpn-gui.exe", "Cloudflare WARP.exe", "warp-svc.exe",
    "BullVPN.exe", "VPN4Games.exe", "ExitLag.exe", "HMA.exe", "Windscribe.exe",
    "Clash for Windows.exe", "clash-verge.exe", "mihomo.exe", "v2rayN.exe",
)


def _kill_all_vpns(log=None):
    """Cleanly disconnect ExpressVPN (removing Network Lock firewall rules so
    internet stays alive) and terminate all common VPN processes before running
    Proxy Pool jobs."""
    with _VPN_KILL_LOCK:
        if VPN_CLI:
            for args in (["disconnect"], ["set", "networklock", "false"], ["remove-firewall"]):
                try:
                    _vpn_run(args, timeout=10)
                except Exception:
                    pass
        cmd = ["taskkill", "/F"]
        for proc in _VPN_KILL_PROCS:
            cmd.extend(["/IM", proc])
        try:
            _sp.run(cmd, capture_output=True, timeout=10, creationflags=0x08000000)
        except Exception:
            pass
        try:
            _sp.run(["ipconfig", "/flushdns"], capture_output=True, timeout=8, creationflags=0x08000000)
        except Exception:
            pass
        if log:
            try:
                log("[vpn-kill] ตัดการเชื่อมต่อและปิด VPN ทั้งหมดก่อนเริ่มแล้ว")
            except Exception:
                pass

def _ensure_swap_bot_running():
    _vpn_harden_settings()
    _vpn_fetch_locations()

_ROTATE_COOLOFF = 45  # seconds between real reconnects
_SVC_RESTART_COOLOFF = 60  # seconds between ExpressVPN Windows service restarts
_last_svc_restart = [0.0]
_vpn_consecutive_fails = [0]
_VPN_PROTO_FALLBACK = ("lightwayudp", "openvpnudp", "openvpntcp", "wireguard", "auto")
_vpn_proto_idx = [0]

# Responses from expressvpnctl.exe that mean the *local* ExpressVPN background
# service is hung/stopped (not that the remote VPN region is full). ExpressVPN
# v14's CLI uses a 5-second IPC timeout to talk to ExpressVpnService.
_SERVICE_DOWN_HINTS = (
    "timed out after 5 sec",
    "service unavailable",
    "service is not running",
    "daemon is not running",
    "cannot connect to the background service",
    "background service",
    "failed to connect to daemon",
    "not running",
    "rpc server",
    "pipe",
)

# Responses that mean "this region is unusable right now" — switch, don't retry.
_CONNECT_LIMIT_HINTS = (
    "connection limit", "too many", "max connections", "limit reached",
    "server full", "capacity", "overload", "rate limit",
    "could not connect", "unable to connect", "failed to connect",
    "connection refused", "timed out", "timeout",
)

def _vpn_is_service_down(out: str) -> bool:
    low = (out or "").lower()
    return any(h in low for h in _SERVICE_DOWN_HINTS)

def _vpn_restart_service(log=None, force: bool = False) -> bool:
    """Deep-reset ExpressVPN on Windows WITHOUT rebooting the PC.

    A plain ``Restart-Service`` leaves behind orphan Lightway/OpenVPN/Unbound
    child processes, stuck WFP Network Lock firewall rules, wedged virtual
    network adapters, and stale DNS cache — which is why users previously had
    to reboot Windows to recover. This performs all of those cleanup steps:
      1. ``expressvpnctl disconnect`` + ``remove-firewall``
      2. Stop ExpressVpnService / ExpressVpnWireguard
      3. Kill orphan tunnel processes (lightway / openvpn / wireguard / unbound)
      4. Disable & re-enable ExpressVPN/OpenVPN/Wintun virtual network adapters
      5. Flush Windows DNS cache (``ipconfig /flushdns``)
      6. Start ExpressVpnService & wait until ``expressvpnctl status`` responds
      7. Re-apply ``networklock false`` & ``lightwayTurbo false``
    """
    def _say(msg: str):
        print(f"[vpn] {msg}")
        if log:
            try: log(msg)
            except Exception: pass

    if os.name != "nt":
        return False
    import time as _t
    now = _t.time()
    gap = now - _last_svc_restart[0]
    if not force and gap < _SVC_RESTART_COOLOFF:
        _say(f"ExpressVPN ยังค้าง (เพิ่งรีเซ็ตไป {gap:.0f}s ที่แล้ว) — รอสักครู่หรือรัน FIX_VPN.bat")
        return False
    _last_svc_restart[0] = now
    _say("ExpressVPN ค้าง/เชื่อมไม่ติด — กำลังรีเซ็ตเต็มระบบ (firewall + ไดรเวอร์การ์ด VPN + service) โดยไม่ต้องรีเครื่อง...")

    # Step 1: best-effort disconnect & WFP firewall cleanup before stopping daemon
    if VPN_CLI:
        _vpn_run(["disconnect"], timeout=10)
        _vpn_run(["remove-firewall"], timeout=10)

    ps_cmd = (
        "$ErrorActionPreference = 'SilentlyContinue'; "
        "$svcs = @(Get-Service -Name '*ExpressVpn*' | Where-Object { $_.Name -eq 'ExpressVpnService' -or $_.Name -eq 'ExpressVPNService' -or $_.DisplayName -like 'ExpressVPN Service*' }); "
        "if ($svcs.Count -eq 0) { $svcs = @(Get-Service -Name '*Express*' | Where-Object { $_.Name -notmatch 'Wireguard' }) }; "
        "if ($svcs.Count -eq 0) { Write-Error 'NO_SERVICE_FOUND'; exit 2 }; "
        "$wg = @(Get-Service -Name '*ExpressVpnWireguard*'); "
        "foreach ($s in ($wg + $svcs)) { Stop-Service -Name $s.Name -Force -ErrorAction Stop }; "
        "Start-Sleep -Seconds 1; "
        "$procs = @('expressvpn-service','expressvpn-lightway','expressvpn-lightway-client','expressvpn-lightway-rs','expressvpn-openvpn','expressvpn-wireguard-client','expressvpn-unbound','wgservice'); "
        "foreach ($pn in $procs) { Get-Process -Name $pn | Stop-Process -Force }; "
        "$adapters = @(Get-NetAdapter -IncludeHidden | Where-Object { $_.InterfaceDescription -match 'ExpressVPN|Wintun|Lightway|OpenVPN Data Channel Offload for ExpressVPN' -or $_.Name -match 'ExpressVPN' }); "
        "foreach ($ad in $adapters) { Disable-NetAdapter -Name $ad.Name -Confirm:$false }; "
        "if ($adapters.Count -gt 0) { Start-Sleep -Seconds 2; foreach ($ad in $adapters) { Enable-NetAdapter -Name $ad.Name -Confirm:$false } }; "
        "ipconfig /flushdns | Out-Null; "
        "Start-Sleep -Seconds 1; "
        "foreach ($s in $svcs) { Start-Service -Name $s.Name -ErrorAction Stop; Write-Output $s.Name }"
    )
    try:
        r = _sp.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=60, creationflags=0x08000000,
        )
        out = ((r.stdout or "") + "\n" + (r.stderr or "")).strip()
    except Exception as exc:
        _say(f"รีเซ็ต ExpressVpnService ล้มเหลว: {str(exc)[:120]}")
        return False
    if r.returncode != 0:
        low = out.lower()
        if any(k in low for k in ("access is denied", "cannot open", "permission", "unauthorized")):
            _say("ไม่มีสิทธิ์ Administrator รีเซ็ต ExpressVPN อัตโนมัติ — รัน WEB.bat แบบ Run as Administrator หรือดับเบิลคลิก FIX_VPN.bat")
        else:
            _say(f"รีเซ็ต ExpressVpnService ไม่สำเร็จ: {out[:140]}")
        return False
    # Wait up to 15s for the restarted daemon to accept expressvpnctl IPC calls.
    for _ in range(15):
        _t.sleep(1)
        rc_s, out_s = _vpn_run(["status"], timeout=10)
        if rc_s == 0 or not _vpn_is_service_down(out_s):
            _vpn_run(["remove-firewall"], timeout=10)
            _vpn_run(["set", "networklock", "false"], timeout=10)
            _vpn_run(["set", "lightwayTurbo", "false"], timeout=10)
            _say("รีเซ็ต ExpressVPN สำเร็จ (ไม่ต้องรีเครื่อง) — พร้อมเชื่อมต่อ")
            return True
    _say("รีสตาร์ท ExpressVpnService แล้วแต่ยังไม่ตอบสนอง — ลองดับเบิลคลิก FIX_VPN.bat")
    return False

def _vpn_cycle_protocol(log=None) -> str:
    """Switch ExpressVPN protocol to the next fallback (e.g. openvpnudp/tcp, wireguard)."""
    proto = _VPN_PROTO_FALLBACK[_vpn_proto_idx[0] % len(_VPN_PROTO_FALLBACK)]
    _vpn_proto_idx[0] += 1
    _vpn_run(["set", "lightwayTurbo", "false"], timeout=10)
    rc, out = _vpn_run(["set", "protocol", proto], timeout=15)
    msg = f"สลับ VPN protocol → {proto}" + ("" if rc == 0 else f" ({(out or '').strip()[:60]})")
    print(f"[vpn] {msg}")
    if log:
        try: log(msg)
        except Exception: pass
    return proto

def _rotate_ip(reason: str, wait_sec: int = 15, log=None) -> bool:
    """Reconnect to a different rare region via expressvpnctl, in-process.

    ``log`` gets one line per step so the panel shows whether the swap actually
    happened. The previous version only printed to stdout, which made a dead
    rotator look exactly like a working one.

    The cool-off now sleeps *then* rotates. It used to sleep and return False
    without touching the connection, so every retry inside the window rode the
    same banned IP while the caller believed it had rotated.
    """
    def _say(msg: str):
        print(f"[vpn] {msg}")
        if log:
            try: log(msg)
            except Exception: pass

    with _rotate_lock:
        import time as _t
        if not VPN_CLI:
            _say("no expressvpnctl.exe found — VPN swap unavailable")
            return False
        if not VPN_LOCATIONS:
            _vpn_fetch_locations()          # startup fetch may have failed
        if not VPN_LOCATIONS:
            _say("no regions loaded — cannot rotate")
            return False

        gap = _t.time() - _last_rotate[0]
        if gap < _ROTATE_COOLOFF:
            remain = int(_ROTATE_COOLOFF - gap) + 1
            _say(f"cool-off ({gap:.0f}s since last swap) — wait {remain}s")
            _t.sleep(remain)

        loc = _pick_next_location()
        if not loc:
            _say("no candidate region — cannot rotate")
            return False

        _say(f"rotate ({reason}) → {loc}")
        svc_restarted = False
        rc_d, out_d = _vpn_run(["disconnect"], timeout=30)
        if rc_d != 0 and _vpn_is_service_down(out_d):
            svc_restarted = True
            if not _vpn_restart_service(log=_say):
                _last_rotate[0] = _t.time() - max(0, _ROTATE_COOLOFF - 12)
                return False
        elif wait_sec > 0:
            # Give ExpressVPN daemon 2s to cleanly tear down the old tunnel/adapter
            # before starting a new connection (prevents v14.3 driver deadlock).
            _t.sleep(2)

        # Ported from swap_bot.connect_vpn: a region that answers "server full"
        # or "connection limit" is dead for this cycle, so switch instead of
        # burning the retry on the same box.
        ok = False
        for attempt in range(1, 5):
            rc, out = _vpn_run(["connect", loc], timeout=180)
            if rc == 0 and _vpn_is_connected():
                ok = True
                break
            if _vpn_is_service_down(out):
                if not svc_restarted:
                    svc_restarted = True
                    if _vpn_restart_service(log=_say):
                        continue
                _say(f"connect {loc} FAILED (service unavailable): {(out or '').strip()[:120]}")
                break
            low = (out or "").lower()
            if any(h in low for h in _CONNECT_LIMIT_HINTS) and attempt < 4:
                nxt = _pick_next_location() or loc
                _say(f"{loc} เต็ม/ปฏิเสธ ({attempt}/4) — สลับเป็น {nxt}")
                loc = nxt
                _vpn_run(["disconnect"], timeout=30)
                if wait_sec > 0:
                    _t.sleep(2)
                continue
            # A fresh connect reports "Disconnected" for a second or two while the
            # tunnel comes up, so an early attempt is a retry, not a failure —
            # only the last one is worth calling FAILED.
            if attempt < 4:
                _say(f"connect {loc} ยังไม่ติด ({attempt}/4) — ลองใหม่")
            else:
                _say(f"connect {loc} FAILED: {(out or '').strip()[:120]}")
            _t.sleep(2 if wait_sec > 0 else 0)

        # If all 4 regions failed (classic wedged Wintun/OpenVPN adapter or protocol
        # block), run a full no-reboot deep reset + protocol fallback and retry once.
        if not ok and not svc_restarted:
            _vpn_consecutive_fails[0] += 1
            if _vpn_restart_service(log=_say):
                _vpn_cycle_protocol(log=_say)
                recovery_loc = "smart" if _vpn_consecutive_fails[0] >= 2 else (_pick_next_location() or loc)
                _say(f"ลองเชื่อมใหม่หลังรีเซ็ต → {recovery_loc}")
                rc2, out2 = _vpn_run(["connect", recovery_loc], timeout=120)
                if rc2 == 0 and _vpn_is_connected():
                    loc = recovery_loc
                    ok = True
                else:
                    _say(f"เชื่อมหลังรีเซ็ตยังไม่ติด: {(out2 or '').strip()[:120]}")

        if not ok:
            # Short backoff on failed rotate instead of full 45s cool-off.
            _last_rotate[0] = _t.time() - max(0, _ROTATE_COOLOFF - 12)
            return False

        _vpn_consecutive_fails[0] = 0
        _last_rotate[0] = _t.time()
        _recent_locs.append(loc)
        del _recent_locs[:-8]
        _say(f"connected: {loc}")
    import time as _t
    _t.sleep(max(3, int(wait_sec)))  # let the route settle before caller retries
    return True

_IP_PACE_LOCK = threading.Lock()
_IP_LAST_HIT: dict[str, float] = {}


def _ip_pace(proxy: str | None, min_gap: float = 0.25) -> None:
    """Space requests sharing the same exit IP so concurrent workers don't trip 403/429 WAF."""
    if min_gap <= 0:
        return
    key = proxy or "__direct__"
    with _IP_PACE_LOCK:
        now = time.monotonic()
        last = _IP_LAST_HIT.get(key, 0.0)
        wait = (last + min_gap) - now
        if wait > 0:
            _IP_LAST_HIT[key] = last + min_gap
        else:
            _IP_LAST_HIT[key] = now
        if len(_IP_LAST_HIT) > 4096:
            _IP_LAST_HIT.clear()
    if wait > 0:
        time.sleep(min(wait, 2.0))


def _is_ipban(exc) -> bool:
    """IP-level block: 403 forbidden, 429 rate-limit, 405/451 limit — all mean rotate proxy."""
    s = str(exc).lower()
    for marker in ("errorcode=403", "errorcode=429", "errorcode=451", "errorcode=405",
                   "http 403", "http 429", "http 451", "http 405",
                   " 403 ", " 429 ", " 451 ", "forbidden", "too many requests",
                   "rate limit", "ratelimit", "rate-limit", "limit exceeded",
                   "access denied"):
        if marker in s:
            return True
    return False

_is_403 = _is_ipban  # backward-compat alias

# Errors that mean "the route just changed under us", not "you are banned".
# A VPN swap tears down open sockets, so the first request after a rotation can
# legitimately fail — retry it without rotating again.
_TRANSIENT_HINTS = ("connection", "timed out", "timeout", "temporarily",
                    "reset by peer", "ssl", "eof", "proxy", "max retries",
                    "failed to establish", "name resolution",
                    "http 500", "http 502", "http 503", "http 504", "http 407",
                    "remote end closed", "broken pipe", "non-json",
                    "bad gateway", "service unavailable",
                    "protocol", "chunked", "incomplete", "badstatus",
                    "unable to connect", "cannot connect")

def _is_transient(exc) -> bool:
    s = str(exc).lower()
    return any(h in s for h in _TRANSIENT_HINTS)

def _retry_on_ipban(jid, label, fn, max_tries=4):
    """Call fn(); rotate VPN on 403/429/451, plain-retry on network errors."""
    for attempt in range(max_tries):
        last = attempt >= max_tries - 1
        try:
            return True, fn()
        except Exception as exc:
            if _is_ipban(exc) and not last:
                _job_log(jid, f"  {label}: IP ban ({str(exc)[:60]}) — rotate VPN #{attempt+1}")
                rotated = _rotate_ip(f"web_app:{label}",
                                     log=lambda m: _job_log(jid, f"     [vpn] {m}"))
                if not rotated:
                    time.sleep(10)   # don't hammer the same banned IP
                continue
            if _is_transient(exc) and not last:
                _job_log(jid, f"  {label}: network error ({str(exc)[:60]}) — retry #{attempt+1}")
                time.sleep(3)
                continue
            return False, exc
    return False, None


def _json(payload) -> bytes:
    return json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")


# ---------- account index ----------
def _xml_path(name: str) -> str:
    return os.path.join(ACCOUNTS_DIR, f"{name}_LINE_COCOS_PREF_KEY.xml")


def _acc_key(acc) -> str:
    return (acc.user_key or acc.name)


_ACC_FILE_CACHE: dict[str, tuple[int, int, dict]] = {}
_ACC_FILE_CACHE_LOCK = threading.Lock()
_HIT_STEM_UID_RE = re.compile(r"\[([^\]]+)\]")


def _parse_heroes_from_stem(stem: str) -> tuple[list[dict], str]:
    """Extract hero names + UID from renamed HIT file stems like
    ``Katsuki+AllMight+[20f5d515]+`` so accounts saved before JSON metadata
    persistence still display their HIT heroes and counts accurately.
    """
    uid = ""
    s = (stem or "").strip()
    m = _HIT_STEM_UID_RE.search(s)
    if m:
        uid = m.group(1).strip()
        prefix = s[:m.start()].strip("+_- ")
    else:
        prefix = s.strip("+_- ")
    if not prefix or prefix.startswith("rr_") or prefix.startswith("guest_"):
        return [], uid
    if prefix.upper().startswith("HIT_"):
        prefix = prefix[4:]
    heroes = []
    for part in prefix.split("+"):
        p = part.strip(" _-")
        if not p or p.upper() == "HIT":
            continue
        heroes.append({"code": "", "name": p})
    return heroes, uid


def _read_account_json_cached(fp: str) -> dict | None:
    try:
        st = os.stat(fp)
    except OSError:
        return None
    sig = (st.st_mtime_ns, st.st_size)
    with _ACC_FILE_CACHE_LOCK:
        cached = _ACC_FILE_CACHE.get(fp)
        if cached and cached[0] == sig[0] and cached[1] == sig[1]:
            return cached[2]
    try:
        with open(fp, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            return None
    except Exception:
        return None
    with _ACC_FILE_CACHE_LOCK:
        if len(_ACC_FILE_CACHE) > 25000:
            _ACC_FILE_CACHE.clear()
        _ACC_FILE_CACHE[fp] = (sig[0], sig[1], data)
    return data


def _normalize_hero_list(items) -> list[dict]:
    out = []
    for it in items or []:
        if isinstance(it, dict):
            code = str(it.get("code") or it.get("id") or "").strip()
            name = str(it.get("name") or code).strip()
            if not (code or name):
                continue
            entry = {"code": code, "name": name}
            if it.get("grade"):
                entry["grade"] = it.get("grade")
            out.append(entry)
        elif isinstance(it, str) and it.strip():
            s = it.strip()
            out.append({"code": s if re.match(r"^u\d+[a-z]-", s, re.I) else "", "name": s})
    return out


def _find_tuto_classic_banner(overview_rows, chain, targets):
    """Return the starter 4-Ruby CLASSIC gacha banner (``grp_gacha_tuto_12.4`` idx=1).

    Pulled once per guest (4 Rubies, no tickets) when ``tuto_classic`` is enabled
    so newly rerolled guests match manual ADB rerolls. Returns ``None`` if the
    caller's chain already includes that banner.
    """
    existing = {(str(b.get("group") or ""), int(b.get("index") or 1)) for b in (chain or [])}
    picked = None
    for row in overview_rows or []:
        grp = str(row.get("group") or "")
        gid = str(row.get("gacha_id") or "")
        idx = int(row.get("index") or 1)
        disp = str(row.get("display") or "").upper()
        ruby = int(row.get("ruby") or 0)
        if not grp or not gid or idx != 1:
            continue
        if grp == "grp_gacha_tuto_12.4" or ("tuto" in grp.lower() and disp == "CLASSIC" and ruby == 4):
            picked = (grp, gid, idx, ruby or 4)
            break
    if picked is None:
        picked = ("grp_gacha_tuto_12.4", "gacha_grp_tuto_12.4", 1, 4)
    grp, gid, idx, ruby = picked
    if (grp, idx) in existing:
        return None
    return {
        "group": grp,
        "gacha": gid,
        "index": idx,
        "targets": targets,
        "pay": "ruby",
        "per_cap": 1,
        "min_ruby": ruby,
        "auto": True,
        "role_label": f"Classic เริ่มต้น ({ruby} ruby)",
    }


_UI_GACHA_INFO_CACHE: dict = {"ts": 0.0, "groups": None}
_UI_GACHA_INFO_LOCK = threading.Lock()
_ACCOUNTS_SNAP_LOCK = threading.Lock()
_ACCOUNTS_SNAP_CACHE: dict = {"ts": 0.0, "sig": None, "rows": [], "stats": {}, "heroes": []}


def _dir_sig() -> tuple:
    sig = []
    for d in (HIT_DIR, ACCOUNTS_DIR, NORAND_DIR, CHECKED_DIR):
        try:
            st = os.stat(d)
            sig.append((st.st_mtime_ns, st.st_size))
        except OSError:
            sig.append(None)
    return tuple(sig)


def _list_accounts_snapshot(force: bool = False) -> tuple[list[dict], dict, list[dict]]:
    now = time.time()
    sig = _dir_sig()
    with _ACCOUNTS_SNAP_LOCK:
        if (not force
                and _ACCOUNTS_SNAP_CACHE["sig"] == sig
                and (now - _ACCOUNTS_SNAP_CACHE["ts"]) < 5.0):
            return (
                _ACCOUNTS_SNAP_CACHE["rows"],
                _ACCOUNTS_SNAP_CACHE["stats"],
                _ACCOUNTS_SNAP_CACHE["heroes"],
            )
    rows = _list_accounts_uncached()
    hit_n = 0
    hit2_n = 0
    xml_n = 0
    hit_xml_n = 0
    hero_counts: dict[str, list] = {}
    for r in rows:
        has_xml = bool(r.get("xml_exists") or r.get("has_xml"))
        if has_xml:
            xml_n += 1
        if r.get("hit"):
            hit_n += 1
            if has_xml:
                hit_xml_n += 1
            hc = int(r.get("hit_count") or len(r.get("matched_heroes") or []) or 1)
            if hc >= 2:
                hit2_n += 1
            seen_h = set()
            for h in (r.get("matched_heroes") or []):
                nm = str((h.get("name") if isinstance(h, dict) else h) or "").strip()
                k = nm.lower()
                if not k or k in seen_h:
                    continue
                seen_h.add(k)
                cur = hero_counts.get(k)
                if cur is None:
                    hero_counts[k] = [nm, 1]
                else:
                    cur[1] += 1
    stats = {
        "total": len(rows),
        "hit": hit_n,
        "hit2": hit2_n,
        "xml": xml_n,
        "hit_xml": hit_xml_n,
    }
    heroes = sorted(
        ({"key": k, "label": v[0], "count": v[1]} for k, v in hero_counts.items()),
        key=lambda x: (-x["count"], x["label"]),
    )
    with _ACCOUNTS_SNAP_LOCK:
        _ACCOUNTS_SNAP_CACHE["ts"] = time.time()
        _ACCOUNTS_SNAP_CACHE["sig"] = sig
        _ACCOUNTS_SNAP_CACHE["rows"] = rows
        _ACCOUNTS_SNAP_CACHE["stats"] = stats
        _ACCOUNTS_SNAP_CACHE["heroes"] = heroes
    return rows, stats, heroes


def _list_accounts() -> list[dict]:
    rows, _, _ = _list_accounts_snapshot()
    return rows


def _list_accounts_uncached() -> list[dict]:
    rows = []
    seen = set()
    # Walk HIT first so HIT metadata wins over any stale copy in accounts/ root.
    for bucket, src_dir in (("HIT", HIT_DIR),
                            ("", ACCOUNTS_DIR),
                            ("NORANDOM", NORAND_DIR),
                            ("CHECKED", CHECKED_DIR)):
        if not os.path.isdir(src_dir):
            continue
        json_entries = []
        xml_files_in_dir = set()
        try:
            with os.scandir(src_dir) as it:
                for de in it:
                    fn = de.name
                    low = fn.lower()
                    if low.endswith(".xml"):
                        xml_files_in_dir.add(fn)
                    elif low.endswith(".json") and not fn.startswith("_"):
                        json_entries.append((fn, de.path, de))
        except OSError:
            continue
        json_entries.sort(key=lambda x: x[0])
        seen_xml_in_dir = set()
        for entry, fp, de in json_entries:
            stem = entry[:-5]
            data = _read_account_json_cached(fp)
            if not data:
                continue
            acc_name = str(data.get("name") or stem).strip()
            dedup_key = f"{bucket}:{stem}" if bucket == "HIT" else acc_name
            if dedup_key in seen or (acc_name in seen and bucket != "HIT"):
                continue
            seen.add(dedup_key)
            seen.add(acc_name)

            # Fast O(1) XML lookup in memory before falling back to disk stat.
            xml_fp = ""
            rec_xml = os.path.basename(str(data["xml_file"])) if data.get("xml_file") else ""
            for cand_fn in (
                rec_xml,
                f"{stem}_LINE_COCOS_PREF_KEY.xml",
                f"{acc_name}_LINE_COCOS_PREF_KEY.xml",
            ):
                if cand_fn and cand_fn in xml_files_in_dir:
                    xml_fp = os.path.join(src_dir, cand_fn)
                    seen_xml_in_dir.add(cand_fn)
                    break
            if not xml_fp and bucket != "":
                root_cand = _xml_path(acc_name)
                if os.path.exists(root_cand):
                    xml_fp = root_cand
            xml_rel = os.path.relpath(xml_fp, ACCOUNTS_DIR).replace("\\", "/") if xml_fp else ""

            is_hit = bool(data.get("hit")) or bucket == "HIT" or ("HIT" in stem.upper())
            matched_heroes = _normalize_hero_list(data.get("matched_heroes"))
            parsed_uid = ""
            if is_hit and not matched_heroes:
                matched_heroes, parsed_uid = _parse_heroes_from_stem(stem)
            pulled_heroes = _normalize_hero_list(data.get("pulled_heroes"))
            hit_count = int(data.get("hit_count") or len(matched_heroes) or (1 if is_hit else 0))

            uid = str(data.get("uid") or data.get("rsn") or parsed_uid or "").strip()
            display_name = str(data.get("display_name") or "").strip()
            if not display_name:
                if is_hit and matched_heroes:
                    h_txt = " + ".join(h["name"] for h in matched_heroes)
                    display_name = f"{h_txt} [{uid}]" if uid else h_txt
                else:
                    display_name = uid or acc_name

            saved_at = str(data.get("reroll_at") or data.get("saved_at") or "").strip()
            if not saved_at:
                try:
                    saved_at = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(de.stat().st_mtime))
                except OSError:
                    saved_at = ""

            rows.append({
                "key": str(data.get("user_key") or acc_name),
                "user_key": str(data.get("user_key") or ""),
                "name": acc_name,
                "file_stem": stem,
                "uid": uid,
                "display_name": display_name,
                "mid": str(data.get("mid") or ""),
                "level": int(data.get("level") or 0),
                "type": str(data.get("user_type") or ""),
                "last_stage": str(data.get("last_stage") or ""),
                "saved_at": saved_at,
                "bucket": bucket,
                "hit": is_hit,
                "hit_count": hit_count,
                "matched_heroes": matched_heroes,
                "pulled_count": len(pulled_heroes),
                "has_xml": bool(xml_fp),
                "xml_exists": bool(xml_fp),
                "xml_rel": xml_rel,
            })

        # Also surface orphan HIT XMLs (including per-hero subfolders) that have no paired .json file.
        if bucket == "HIT":
            for root_dir, _, fns in os.walk(src_dir):
                for fn in sorted(fns):
                    if not fn.endswith("_LINE_COCOS_PREF_KEY.xml"):
                        continue
                    xml_fp = os.path.join(root_dir, fn)
                    rel_from_hit = os.path.relpath(xml_fp, src_dir).replace("\\", "/")
                    if rel_from_hit in seen_xml_in_dir or fn in seen_xml_in_dir:
                        continue
                    stem = fn[:-len("_LINE_COCOS_PREF_KEY.xml")]
                    matched_heroes, parsed_uid = _parse_heroes_from_stem(stem)
                    xml_rel = os.path.relpath(xml_fp, ACCOUNTS_DIR).replace("\\", "/")
                    try:
                        saved_at = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(os.path.getmtime(xml_fp)))
                    except OSError:
                        saved_at = ""
                    h_txt = " + ".join(h["name"] for h in matched_heroes) or stem
                    rows.append({
                        "key": stem,
                        "user_key": "",
                        "name": stem,
                    "file_stem": stem,
                    "uid": parsed_uid,
                    "display_name": f"{h_txt} [{parsed_uid}]" if parsed_uid else h_txt,
                    "mid": "",
                    "level": 0,
                    "type": "GUEST",
                    "last_stage": "",
                    "saved_at": saved_at,
                    "bucket": "HIT",
                    "hit": True,
                    "hit_count": len(matched_heroes) or 1,
                    "matched_heroes": matched_heroes,
                    "pulled_count": 0,
                    "has_xml": True,
                    "xml_exists": True,
                    "xml_rel": xml_rel,
                    })
    rows.sort(key=lambda r: r.get("saved_at") or "", reverse=True)
    return rows


def _resolve_name(key: str) -> str | None:
    if not key:
        return None
    direct = os.path.join(ACCOUNTS_DIR, f"{key}.json")
    if os.path.isfile(direct):
        data = _read_account_json_cached(direct)
        if data:
            return str(data.get("name") or key).strip()
    rows, _, _ = _list_accounts_snapshot()
    for r in rows:
        if key in (r.get("file_stem"), r.get("name"), r.get("user_key"), r.get("uid")):
            return r.get("name")
    return None


# ---------- jobs ----------
JOBS: dict = {}
JOBS_LOCK = threading.Lock()


def _job_new(kind: str, payload) -> str:
    jid = uuid.uuid4().hex[:12]
    with JOBS_LOCK:
        JOBS[jid] = {
            "id": jid, "kind": kind, "state": "running",
            "started_at": int(time.time()), "log": [],
            "payload": payload, "result": None, "error": None,
        }
    return jid


def _job_log(jid: str, msg: str) -> None:
    with JOBS_LOCK:
        j = JOBS.get(jid)
        if j is not None:
            log = j["log"]
            log.append(f"[{time.strftime('%H:%M:%S')}] {msg}")
            if len(log) > 500:
                del log[:-500]


def _job_wlog(jid: str, wid: int, line: str = "", ok_inc: int = 0,
              fail_inc: int = 0, hit_inc: int = 0) -> None:
    """Append a compact per-worker log line for the Live Workers grid view."""
    with JOBS_LOCK:
        j = JOBS.get(jid)
        if j is None:
            return
        wmap = j.setdefault("workers", {})
        w = wmap.get(wid)
        if w is None:
            w = {"id": wid, "ok": 0, "fail": 0, "hit": 0, "lines": []}
            wmap[wid] = w
        if ok_inc:
            w["ok"] += ok_inc
        if fail_inc:
            w["fail"] += fail_inc
        if hit_inc:
            w["hit"] += hit_inc
        if line:
            lines = w["lines"]
            lines.append(line)
            if len(lines) > 8:
                del lines[:-8]


def _job_done(jid: str, result=None, error=None) -> None:
    with JOBS_LOCK:
        j = JOBS.get(jid)
        if j is not None:
            j["state"] = "error" if error else "done"
            j["result"] = result
            j["error"] = error
            j["finished_at"] = int(time.time())
    _JOB_STEP.pop(jid, None)


def _resolve_gacha_id(rows, group_id: str, gacha_index: int) -> str:
    """Pick the live ``gachaId`` for one banner out of a ``gacha_overview`` list.

    The id is what ``/gacha/group/reserve`` actually keys on, and the server
    rotates it when a banner is reissued. A stale id is answered with 104404,
    which looks like "banner closed" but is usually just an old id.
    """
    for row in rows or []:
        if str(row.get("group") or "") == str(group_id) and \
           int(row.get("index") or 0) == int(gacha_index):
            return str(row.get("gacha_id") or "")
    return ""


# --- step tracking + heartbeat ---------------------------------------------
# A mint that hits 429, rotates, reconnects and retries can sit quiet for a
# couple of minutes. Without these two the panel shows "running" and nothing
# else, which reads as a hang even when the worker is fine.
_JOB_STEP: dict = {}

def _job_step(jid: str, label: str) -> None:
    _JOB_STEP[jid] = label

def _start_job_heartbeat(jid: str, every: float = 25.0) -> None:
    """One thread per job: logs elapsed time + current step while it runs.
    Exits on its own once the job is no longer running."""
    def _beat():
        while True:
            time.sleep(every)
            with JOBS_LOCK:
                j = JOBS.get(jid)
                if not j or j.get("state") != "running":
                    return
                started = j.get("started_at") or time.time()
            _job_log(jid, f"  … ยังทำงานอยู่ {int(time.time() - started)}s"
                          f" · ขั้น: {_JOB_STEP.get(jid, '-')}")
    threading.Thread(target=_beat, daemon=True).start()


def _auto_event_banners(overview_rows, chain, bal_tk_map, pay_mode: str, targets):
    """In ``all`` (All-in) mode, auto-append live EVENT_TICKET banners when the
    guest holds unused ``event`` tickets and the user's chain does not already
    include an EVENT_TICKET banner.

    Orders affordable options from highest ticket cost to lowest per group (e.g.
    10-pull first, then 1-pull for the remainder) so 16 event tickets finish in
    1x10 + 6x1 pulls instead of 16 single requests.
    """
    if str(pay_mode or "").lower() != "all":
        return []
    avail_ev = int((bal_tk_map or {}).get("event") or 0)
    if avail_ev <= 0:
        return []
    existing_groups = {str(b.get("group") or "") for b in (chain or [])}
    # If the user already included any EVENT_TICKET banner, respect their chain.
    for row in overview_rows or []:
        if str(row.get("group") or "") in existing_groups and \
           str(row.get("gacha_type") or row.get("type") or "").upper() == "EVENT_TICKET":
            return []
    by_group = {}
    for row in overview_rows or []:
        grp = str(row.get("group") or "")
        gid = str(row.get("gacha_id") or "")
        gtype = str(row.get("gacha_type") or row.get("type") or "").upper()
        tk_cost = int(row.get("ticket") or 0)
        if not grp or not gid or gtype != "EVENT_TICKET" or tk_cost <= 0 or tk_cost > avail_ev:
            continue
        if "tuto" in grp.lower() or "tuto" in gid.lower():
            continue
        by_group.setdefault(grp, []).append({
            "group": grp,
            "gacha": gid,
            "index": int(row.get("index") or 1),
            "targets": targets,
            "pay": "all",
            "ticket": tk_cost,
            "auto": True,
            "role_label": f"ตั๋วอีเวนต์ x{tk_cost} (all-in)",
        })
    out = []
    for opts in by_group.values():
        opts.sort(key=lambda b: b["ticket"], reverse=True)
        out.extend(opts)
    return out


def _find_tuto_classic_banner(overview_rows, chain, targets):
    """Return the starter 4-Ruby CLASSIC gacha banner (``grp_gacha_tuto_12.4`` idx=1).

    Pulled once per guest (4 Rubies, no tickets) when ``tuto_classic`` is enabled
    so newly rerolled guests match manual ADB rerolls. Returns ``None`` if the
    caller's chain already includes that banner.
    """
    existing = {(str(b.get("group") or ""), int(b.get("index") or 1)) for b in (chain or [])}
    picked = None
    for row in overview_rows or []:
        grp = str(row.get("group") or "")
        gid = str(row.get("gacha_id") or "")
        idx = int(row.get("index") or 1)
        disp = str(row.get("display") or "").upper()
        ruby = int(row.get("ruby") or 0)
        if not grp or not gid or idx != 1:
            continue
        if grp == "grp_gacha_tuto_12.4" or ("tuto" in grp.lower() and disp == "CLASSIC" and ruby == 4):
            picked = (grp, gid, idx, ruby or 4)
            break
    if picked is None:
        picked = ("grp_gacha_tuto_12.4", "gacha_grp_tuto_12.4", 1, 4)
    grp, gid, idx, ruby = picked
    if (grp, idx) in existing:
        return None
    return {
        "group": grp,
        "gacha": gid,
        "index": idx,
        "targets": targets,
        "pay": "ruby",
        "per_cap": 1,
        "min_ruby": ruby,
        "auto": True,
        "role_label": f"Classic เริ่มต้น ({ruby} ruby)",
    }


_GACHA_OVERVIEW_LOCK = threading.Lock()
_GACHA_OVERVIEW_CACHE = {"rows": None, "at": 0.0}


def _get_gacha_overview_cached(name: str, proxy=None, force: bool = False, ttl: float = 300.0):
    """Cache /gacha/info across reroll guests for ``ttl`` seconds (invalidated on 104404)."""
    now = time.time()
    if not force:
        with _GACHA_OVERVIEW_LOCK:
            if _GACHA_OVERVIEW_CACHE["rows"] is not None and (now - _GACHA_OVERVIEW_CACHE["at"]) < ttl:
                return _GACHA_OVERVIEW_CACHE["rows"]
    rows = runner.gacha_overview(name, proxy=proxy)
    with _GACHA_OVERVIEW_LOCK:
        _GACHA_OVERVIEW_CACHE["rows"] = rows
        _GACHA_OVERVIEW_CACHE["at"] = time.time()
    return rows


def _proxy_host_key(proxy: str) -> str:
    """Extract gateway ``host:port`` from a proxy URL so 600 sticky sessions
    sharing 3 hosts (eu / eu-1 / na) balance & rate-limit per gateway host."""
    s = str(proxy or "").strip()
    if "://" in s:
        s = s.split("://", 1)[1]
    if "@" in s:
        s = s.rsplit("@", 1)[1]
    return s.split("/", 1)[0].lower() or "default"


class _ProxyBalancer:
    """Host-aware least-in-flight + per-session cooldown proxy balancer.

    When a user pastes 200 EU + 200 EU-1 + 200 NA sticky lines in blocks,
    naive round-robin sends the first 100 workers all to EU and creates 600
    independent semaphores (no real gateway cap). This balancer:
      1. Interleaves sessions across gateway hosts (eu, eu-1, na, ...).
      2. Picks the least-loaded gateway host first, then least-used session.
      3. Enforces per-gateway-host mint concurrency semaphores.
    """
    def __init__(self, proxies, cooldown_sec: float = 10.0, mint_per_gateway: int = 20):
        self._mint_per_gw = max(1, int(mint_per_gateway))
        self._inflight = {}
        self._host_inflight = {}
        self._host_rr = {}
        self._cooldown_until = {}
        self._fail_streak = {}
        self._ok_count = {}
        self._mint_sems = {}
        self._rr = 0
        self._cooldown_sec = cooldown_sec
        self._lock = threading.Lock()
        self._rebuild_locked(proxies)

    def _rebuild_locked(self, proxies) -> None:
        raw = list(dict.fromkeys(p for p in (proxies or []) if p))
        by_host: dict[str, list[str]] = {}
        for p in raw:
            by_host.setdefault(_proxy_host_key(p), []).append(p)
        interleaved: list[str] = []
        hosts = list(by_host.keys())
        max_len = max((len(v) for v in by_host.values()), default=0)
        for idx in range(max_len):
            for h in hosts:
                bucket = by_host[h]
                if idx < len(bucket):
                    interleaved.append(bucket[idx])
        self._proxies = interleaved
        self._by_host = by_host
        self._hosts = hosts
        self._host_of = {p: _proxy_host_key(p) for p in self._proxies}
        for p in self._proxies:
            self._inflight.setdefault(p, 0)
            self._cooldown_until.setdefault(p, 0.0)
            self._fail_streak.setdefault(p, 0)
            self._ok_count.setdefault(p, 0)
        for h in hosts:
            self._host_inflight.setdefault(h, 0)
            self._host_rr.setdefault(h, 0)
            self._mint_sems.setdefault(h, threading.Semaphore(self._mint_per_gw))

    def reload(self, proxies) -> None:
        """Hot-reload proxy list while preserving in-flight counts and cooldowns."""
        with self._lock:
            self._rebuild_locked(proxies)

    def __len__(self) -> int:
        return len(self._proxies)

    def __bool__(self) -> bool:
        return bool(self._proxies)

    @property
    def host_count(self) -> int:
        return len(self._hosts)

    def acquire(self, exclude=None):
        if not self._proxies:
            return None
        now = time.time()
        excl_host = self._host_of.get(exclude) if exclude else None
        with self._lock:
            nh = len(self._hosts)
            ordered_hosts = [self._hosts[(self._rr + k) % nh] for k in range(nh)]
            self._rr = (self._rr + 1) % nh

            def _healthy_in(h):
                return [p for p in self._by_host[h] if p != exclude and self._cooldown_until.get(p, 0.0) <= now]

            # Prefer hosts that actually have at least one non-cooldown proxy,
            # and prefer a different gateway host only if another host is healthy.
            healthy_other = [h for h in ordered_hosts if h != excl_host and _healthy_in(h)]
            healthy_any = healthy_other or [h for h in ordered_hosts if _healthy_in(h)]
            if healthy_any:
                chosen_host = min(healthy_any, key=lambda h: self._host_inflight.get(h, 0))
                pool = _healthy_in(chosen_host)
            else:
                host_cands = [h for h in ordered_hosts if h != excl_host] if (excl_host and nh > 1) else ordered_hosts
                chosen_host = min(host_cands, key=lambda h: self._host_inflight.get(h, 0))
                bucket = self._by_host[chosen_host]
                nb = len(bucket)
                off = self._host_rr[chosen_host] % nb
                self._host_rr[chosen_host] = (off + 1) % nb
                step_n = min(nb, 16)
                sample = [bucket[(off + k) % nb] for k in range(step_n)]
                pool = [p for p in sample if p != exclude] if (exclude and step_n > 1) else sample

            chosen = min(pool, key=lambda p: (self._cooldown_until.get(p, 0.0) > now, self._fail_streak.get(p, 0), 0 if self._ok_count.get(p, 0) > 0 else 1, self._inflight.get(p, 0)))
            self._inflight[chosen] = self._inflight.get(chosen, 0) + 1
            self._host_inflight[chosen_host] = self._host_inflight.get(chosen_host, 0) + 1
            return chosen

    def release(self, proxy) -> None:
        if not proxy:
            return
        h = self._host_of.get(proxy)
        with self._lock:
            if proxy in self._inflight:
                self._inflight[proxy] = max(0, self._inflight[proxy] - 1)
            if h and h in self._host_inflight:
                self._host_inflight[h] = max(0, self._host_inflight[h] - 1)

    def report_ok(self, proxy) -> None:
        if not proxy:
            return
        with self._lock:
            if proxy in self._fail_streak:
                self._fail_streak[proxy] = 0
            if proxy in self._cooldown_until:
                self._cooldown_until[proxy] = 0.0
            if proxy in self._ok_count:
                self._ok_count[proxy] = min(1000, self._ok_count.get(proxy, 0) + 1)

    def report_fail(self, proxy, cooldown_sec=None) -> None:
        if not proxy or len(self._proxies) <= 1:
            return
        base_cd = self._cooldown_sec if cooldown_sec is None else cooldown_sec
        with self._lock:
            streak = self._fail_streak.get(proxy, 0) + 1
            self._fail_streak[proxy] = streak
            if proxy in self._ok_count:
                self._ok_count[proxy] = 0
            max_cd = max(120.0, float(base_cd) * 2.0)
            cd = min(max_cd, float(base_cd) * (2 ** min(4, streak - 1)))
            if proxy in self._cooldown_until:
                self._cooldown_until[proxy] = time.time() + cd

    def swap(self, old_proxy, failed: bool = True, cooldown_sec=None):
        if failed:
            self.report_fail(old_proxy, cooldown_sec=cooldown_sec)
        self.release(old_proxy)
        return self.acquire(exclude=old_proxy)

    def mint_sem(self, proxy, fallback_sem):
        h = self._host_of.get(proxy) if proxy else None
        if h and h in self._mint_sems:
            return self._mint_sems[h]
        return fallback_sem


# ---------- workers ----------
def _format_net_err(exc) -> str:
    """Keep the actionable root cause when urllib3 wraps an inner SSLError/ProxyError."""
    if exc is None:
        return ""
    s = str(exc)
    idx = s.rfind("Caused by ")
    if idx >= 0:
        tail = s[idx + 10:].strip().rstrip(")")
        if tail:
            return tail[:160]
    return s[:160]


def _short_err_tag(exc) -> str:
    s = str(exc).lower()
    if "429" in s or "too many requests" in s: return "429"
    if "403" in s or "forbidden" in s: return "403"
    if "407" in s: return "407-auth"
    if "502" in s or "bad gateway" in s: return "502"
    if "503" in s: return "503"
    if "timed out" in s or "timeout" in s: return "timeout"
    if "proxy" in s: return "ProxyErr"
    if "ssl" in s: return "SSL"
    if "reset" in s or "closed" in s or "eof" in s: return "closed"
    return "net"


def _run_batch_create(jid, count, prefix, target_level, do_claim, workers=1, use_proxy_pool=False):
    try:
        license_client.assert_runtime_ok()
    except Exception as exc:
        _job_done(jid, error=str(exc))
        return
    proxy_pool = []
    if use_proxy_pool or _chan_proxy_has_content():
        proxy_path, _ = _resolve_proxy_source()
        proxy_pool = runner.load_proxy_pool(proxy_path)
    _n_hosts = len({_proxy_host_key(p) for p in proxy_pool}) if proxy_pool else 1
    # Scale per-host mint cap smoothly up to 80/host for 1k-10k workers
    _per_gw_mint = min(max(15, int(workers) // max(1, _n_hosts * 10)), 80) if proxy_pool else 15
    proxy_bal = _ProxyBalancer(proxy_pool, cooldown_sec=10.0, mint_per_gateway=_per_gw_mint)

    if proxy_pool:
        _kill_all_vpns(log=lambda m: _job_log(jid, m))
        _pstat = _proxy_status()
        _job_log(jid, f"[proxy] active: {_pstat['source']} · {len(proxy_pool)} entries across {_n_hosts} hosts ({_per_gw_mint} mint/host)")

    def step(label, fn):
        t0 = time.time()
        try:
            r = fn()
            _job_log(jid, f"  {label} ok ({time.time()-t0:.1f}s)")
            return r
        except Exception as exc:
            _job_log(jid, f"  {label} failed ({time.time()-t0:.1f}s): {str(exc)[:150]}")
            return None
    counter = {"i": 0, "ok": 0}
    lock = threading.Lock()
    created = []   # recent per-account results, surfaced on the create tab (capped at 500)

    def _record(rec):
        with lock:
            if rec.get("ok"):
                counter["ok"] += 1
            created.append(rec)
            if len(created) > 500:
                del created[:-500]

    _batch_mint_cap = max(1, int(workers)) if proxy_pool else min(max(1, int(workers)), 20)
    batch_mint_sem = threading.Semaphore(_batch_mint_cap)

    def _one(wid: int = 0):
        while True:
            with lock:
                if counter["i"] >= count:
                    return
                counter["i"] += 1
                i = counter["i"]
            if i % 50 == 0:
                try:
                    license_client.assert_runtime_ok()
                except Exception as exc:
                    _job_log(jid, f"[LICENSE] {exc}")
                    return
            name = f"{prefix}_{int(time.time())}_{i:03d}_{uuid.uuid4().hex[:4]}"
            rec = {"name": name, "ok": False, "level": None, "xml": None, "error": None}
            px = [proxy_bal.acquire()]
            _job_log(jid, f"[{i}/{count}] mint {name}")
            _job_wlog(jid, wid, f"[{i}] mint...")

            def _bstep(label, fn_px, max_tries=4):
                tries = max_tries if proxy_pool else 1
                t0 = time.time()
                for _att in range(tries):
                    try:
                        r = fn_px(px[0])
                        proxy_bal.report_ok(px[0])
                        _job_log(jid, f"  {label} ok ({time.time()-t0:.1f}s)")
                        return r
                    except Exception as exc:
                        if proxy_pool and (_is_ipban(exc) or _is_transient(exc)) and _att < tries - 1:
                            runner.drop_session(name)
                            px[0] = proxy_bal.swap(px[0], failed=True)
                            time.sleep(0.1)
                            continue
                        _job_log(jid, f"  {label} failed ({time.time()-t0:.1f}s): {_format_net_err(exc)}")
                        return None
                return None

            try:
                def _do_batch_mint(p):
                    with proxy_bal.mint_sem(p, batch_mint_sem):
                        return runner.create_guest_account(
                            name=name, auto_claim=False, verify=False,
                            fast_fail_429=bool(proxy_pool), proxy=p)
                _mint_tries = max(3, min(10, len(proxy_pool) + 2)) if proxy_pool else 3
                minted = _bstep("mint", _do_batch_mint, max_tries=_mint_tries)
                if minted is None:
                    rec["error"] = "mint failed"
                    _record(rec)
                    continue
                _bstep("tutorial", lambda p: runner.run_tutorial(name, proxy=p), max_tries=4)
                if target_level > 1:
                    g = _bstep(f"grind st01→st02 lv{target_level}",
                               lambda p: runner.grind_to_level(name, target_level=target_level,
                                                               stage_code="st01",
                                                               stage_codes=("st01", "st02"),
                                                               wait_sec=0, max_runs=20, proxy=p),
                               max_tries=4)
                    if isinstance(g, dict):
                        rec["level"] = g.get("final_level")
                if do_claim:
                    # Strict order on one session: 7day first -> first-login/popups
                    # (spawn into giftbox without claiming early) -> giftbox all.
                    sev_res = _bstep("sevendays", lambda p: runner.sevendays(name, claim=True, proxy=p), max_tries=4)
                    _bstep("first-login", lambda p: runner.trigger_first_login(name, claim_box=False, proxy=p), max_tries=4)
                    if not (isinstance(sev_res, dict) and sev_res.get("claimed_ok")):
                        _bstep("sevendays(2)", lambda p: runner.sevendays(name, claim=True, proxy=p), max_tries=3)
                    _bstep("giftbox all", lambda p: runner.claim_giftbox(name, box_type="all", proxy=p), max_tries=4)
                xp = _xml_path(name)
                step("export xml",
                     lambda: runner.export_xml(name, nation_code="TH", out_path=xp))
                # Say where the file landed. "export xml ok" without a path is how a
                # successful job still ends with nobody able to find its output.
                if os.path.exists(xp):
                    rec["xml"] = os.path.basename(xp)
                    rec["ok"] = True
                    _job_log(jid, f"     → {xp} ({os.path.getsize(xp)} bytes)")
                    _job_wlog(jid, wid, f"[{i}] OK {name[-9:]} lv={rec.get('level') or 1}", ok_inc=1)
                else:
                    rec["error"] = "no xml on disk"
                    _job_log(jid, f"     ⚠ export reported ok but no file at {xp}")
                _record(rec)
            finally:
                proxy_bal.release(px[0])
                runner.drop_session(name)
    try:
        try:
            threading.stack_size(128 * 1024)
        except Exception:
            try:
                threading.stack_size(256 * 1024)
            except Exception:
                pass
        n_threads = min(max(1, int(workers)), max(1, int(count)))
        ts = []
        for idx in range(n_threads):
            t = threading.Thread(target=_one, args=(idx,), daemon=True)
            try:
                t.start()
            except RuntimeError:
                _job_log(jid, f"[warn] OS thread limit reached at {len(ts)}/{n_threads} — running with {len(ts)} workers")
                break
            ts.append(t)
            if n_threads > 50 and (idx + 1) % 50 == 0:
                time.sleep(0.05)
        for t in ts: t.join()
        with lock:
            done = list(created)
            ok_total = counter["ok"]
        _job_done(jid, result={"count": count, "accounts": done,
                               "ok_count": ok_total})
    except Exception as exc:
        _job_done(jid, error=f"{exc}\n{traceback.format_exc()[:400]}")


def _run_single_claim(jid, name, do_missions=True):
    try:
        sev = None
        if do_missions:
            _job_log(jid, "sevendays claim...")
            sev = runner.sevendays(name, claim=True)
        _job_log(jid, "first-login trigger...")
        runner.trigger_first_login(name, claim_box=False)
        if do_missions and not (isinstance(sev, dict) and sev.get("claimed_ok")):
            runner.sevendays(name, claim=True)
        _job_log(jid, "giftbox claim all...")
        runner.claim_giftbox(name, box_type="all")
        _job_done(jid, result={"account": name, "ok": True})
    except Exception as exc:
        _job_done(jid, error=str(exc))


def _run_reroll_worker(jid, group, gacha_id, gacha_index, targets, presets,
                      min_grade, max_attempts, prefix, use_ticket, workers,
                      pay_mode="all", claim_first=True, per_guest=1,
                      keep_rolling=False, banners_list=None, keep_miss=False,
                      use_proxy_pool=False, auto_event_banner=False,
                      natural_adb=True, tuto_classic=True):
    try:
        license_client.assert_runtime_ok()
    except Exception as exc:
        _job_done(jid, error=str(exc))
        return
    # banners_list: optional [{group, gacha, index, targets, pay}] chain.
    # When set, each guest cycles through the banners in order — hit on one
    # advances to the next on the SAME guest (ตู้หลัก→ตู้รอง).
    _chain = [b for b in (banners_list or []) if b.get("group") and b.get("gacha")]
    if not _chain:
        _chain = [{"group": group, "gacha": gacha_id, "index": gacha_index,
                   "targets": targets, "pay": pay_mode}]
    proxy_pool = []
    # chan-proxy override folder auto-enables the pool: if the user dropped
    # a *.txt into bin/chan-proxy/, the pool is on whether the UI toggle was
    # flipped or not, so VPN never silently takes over.
    _override = _chan_proxy_has_content()
    if use_proxy_pool or _override:
        proxy_path, _ = _resolve_proxy_source()
        proxy_pool = runner.load_proxy_pool(proxy_path)
    _n_hosts = len({_proxy_host_key(p) for p in proxy_pool}) if proxy_pool else 1
    _per_gw_mint = min(max(15, int(workers) // max(1, _n_hosts * 10)), 80) if proxy_pool else 15
    proxy_bal = _ProxyBalancer(proxy_pool, cooldown_sec=10.0, mint_per_gateway=_per_gw_mint)

    os.makedirs(HIT_DIR, exist_ok=True)
    if keep_miss:
        os.makedirs(NORAND_DIR, exist_ok=True)
    hits, misses = [], []
    miss_total = [0]
    lock = threading.Lock()

    def _safe(s):
        return re.sub(r"[^A-Za-z0-9ก-๙_\-]+", "", (s or "")).strip() or "_"

    def _file_the_account(name, keep, extra):
        from lgrgs_api.client import catalog as _cat
        bucket = HIT_DIR if keep else NORAND_DIR
        tag = "HIT" if keep else "NORANDOM"
        jpath = os.path.join(ACCOUNTS_DIR, f"{name}.json")

        # Grab in-game UID (rsn = USER_GAME_ID shown in game UI) for both HIT and miss rows.
        game_uid = ""
        game_mid = ""
        try:
            acc = store.load(name)
            if acc is not None:
                game_uid = (acc.rsn or "").strip() or (acc.mid or "").strip() or (acc.user_key or "")[-8:]
                game_mid = (acc.mid or "").strip()
        except Exception:
            pass

        def _resolve_hero(item) -> dict | None:
            if isinstance(item, dict):
                code = str(item.get("code") or item.get("id") or "").strip()
                h = str(item.get("name") or "").strip()
                if (not h or h == code) and code:
                    try:
                        rn = _cat.resolve_name(code) or {}
                        h = str(rn.get("en") or rn.get("th") or code).strip()
                    except Exception:
                        h = code
                if not (code or h):
                    return None
                rec = {"code": code, "name": h or code}
                if item.get("grade"):
                    rec["grade"] = item.get("grade")
                return rec
            s = str(item or "").strip()
            if not s:
                return None
            h = s
            code = s if re.match(r"^u\d+[a-z]-", s, re.I) else ""
            if code:
                try:
                    rn = _cat.resolve_name(code) or {}
                    h = str(rn.get("en") or rn.get("th") or code).strip()
                except Exception:
                    pass
            return {"code": code, "name": h}

        matched_norm = [x for x in (_resolve_hero(m) for m in (extra.get("matched") or [])) if x]
        pulled_norm = [x for x in (_resolve_hero(p) for p in (extra.get("pulled") or [])) if x]
        # Preserve duplicate HIT copies (e.g., 2x Izuku in one guest -> hit_count=2)
        m_codes = {m["code"].lower() for m in matched_norm if m.get("code")}
        m_names = {m["name"].lower() for m in matched_norm if m.get("name")}
        matched_copies = [
            p for p in pulled_norm
            if (p.get("code") and p["code"].lower() in m_codes)
            or (p.get("name") and p["name"].lower() in m_names)
        ] if keep else []
        saved_matched = matched_copies or (matched_norm if keep else [])

        hero_names = []
        for m in saved_matched:
            h = m.get("name") or m.get("code") or ""
            if h and h not in hero_names:
                hero_names.append(h)

        extra["account"] = name
        extra["uid"] = game_uid
        if game_mid:
            extra["mid"] = game_mid
        if keep:
            hero_disp = " + ".join(hero_names) or "HIT"
            extra["display_name"] = f"{hero_disp} [{game_uid}]" if game_uid else hero_disp
        else:
            extra["display_name"] = game_uid or name

        if keep or keep_miss:
            # HIT: save ONLY .xml inside HIT/<hero_folder>/<HeroName>+[gameUid]+_LINE_COCOS_PREF_KEY.xml
            xml_base = name  # default (NORANDOM keeps account name)
            dest_dir = bucket
            if keep:
                hero_slug = "+".join(_safe(h) for h in hero_names) or "HIT"
                xml_base = f"{hero_slug}+[{_safe(game_uid)}]+" if game_uid else hero_slug
                dest_dir = os.path.join(HIT_DIR, hero_slug)
                os.makedirs(dest_dir, exist_ok=True)
            xml_exported = ""
            try:
                xml = runner.export_xml(
                    name, out_path=os.path.join(dest_dir, f"{xml_base}_LINE_COCOS_PREF_KEY.xml"))
                xml_exported = os.path.basename(xml)
                extra["xml"] = os.path.relpath(xml, ACCOUNTS_DIR).replace("\\", "/")
                if keep:
                    try:
                        sync_enqueue_hit(xml, hero_slug=hero_slug, bucket="HIT", source="reroll")
                    except Exception:
                        pass
            except Exception as exc:
                extra["xml_error"] = str(exc)[:120]
            if keep:
                # Keep HIT/ clean with .xml files only: remove temporary .json in accounts/
                for fp in (jpath, _xml_path(name)):
                    try:
                        if os.path.exists(fp):
                            os.remove(fp)
                    except OSError:
                        pass
            else:
                try:
                    if os.path.exists(jpath):
                        json_name = f"{name}.json"
                        dest_json = os.path.join(bucket, json_name)
                        try:
                            with open(jpath, "r", encoding="utf-8") as fh:
                                acc_data = json.load(fh)
                            if not isinstance(acc_data, dict):
                                acc_data = {"name": name}
                        except Exception:
                            acc_data = {"name": name}
                        acc_data["hit"] = False
                        acc_data["hit_count"] = 0
                        acc_data["matched_heroes"] = []
                        acc_data["pulled_heroes"] = pulled_norm
                        acc_data["uid"] = game_uid
                        acc_data["display_name"] = extra["display_name"]
                        if isinstance(extra.get("level"), int) and extra["level"] > int(acc_data.get("level") or 0):
                            acc_data["level"] = extra["level"]
                        if isinstance(extra.get("ruby"), int):
                            acc_data["ruby"] = extra["ruby"]
                        if xml_exported:
                            acc_data["xml_file"] = xml_exported
                        acc_data["reroll_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
                        tmp_j = dest_json + ".tmp"
                        with open(tmp_j, "w", encoding="utf-8") as fh:
                            json.dump(acc_data, fh, ensure_ascii=False, indent=2)
                        os.replace(tmp_j, dest_json)
                        if os.path.abspath(jpath) != os.path.abspath(dest_json):
                            try:
                                os.remove(jpath)
                            except OSError:
                                pass
                        extra["json"] = os.path.join(tag, json_name)
                except Exception as exc:
                    extra["move_error"] = str(exc)[:120]
        else:
            # User opted to keep HITs only: delete non-HIT temp files immediately.
            extra["discarded"] = True
            for fp in (jpath, _xml_path(name)):
                try:
                    if os.path.exists(fp):
                        os.remove(fp)
                except Exception:
                    pass

        # Release cached HTTP session so 10,000-guest runs never leak memory.
        try:
            runner.drop_session(name)
            runner._PERSISTED.pop(name, None)
        except Exception:
            pass

        with lock:
            if keep:
                hits.append(extra)
            else:
                miss_total[0] += 1
                misses.append(extra)
                if len(misses) > 200:
                    del misses[:-200]

    counter = {"i": 0, "done": 0}
    cond = threading.Lock()

    per_desc = "all-in (จนทรัพย์หมด)" if not int(per_guest) else f"สูงสุด {int(per_guest)} รอบ/ไอดี"
    miss_desc = "เก็บ NORANDOM" if keep_miss else "ลบทิ้ง (เก็บเฉพาะ HIT)"
    _pstat = _proxy_status()
    if proxy_pool:
        proxy_desc = f"proxy-pool({len(proxy_pool)}) ← {_pstat['source']}"
        if _pstat.get("sample"):
            proxy_desc += f" [{_pstat['sample']}]"
    elif use_proxy_pool or _chan_proxy_has_content():
        proxy_desc = "proxy-pool(ว่าง→VPN)"
    else:
        proxy_desc = "VPN/direct"
    _job_log(jid, f"[config] per_guest={per_desc} · workers={workers} · pay={pay_mode} · claim_first={claim_first} · ไม่เจอ={miss_desc} · net={proxy_desc}")
    if proxy_pool:
        _kill_all_vpns(log=lambda m: _job_log(jid, m))
        _job_log(jid, f"[proxy] active source: {_pstat['source']} · {_pstat['entries']} entries · sample={_pstat.get('sample','')}")
    elif _chan_proxy_has_content():
        _job_log(jid, f"[proxy] chan-proxy folder present but empty after parsing — falling back to VPN/direct")
    else:
        _job_log(jid, f"[proxy] no pool active (no chan-proxy *.txt, no bin/proxy.txt) — using VPN/direct")
    _start_job_heartbeat(jid)

    def _bump_progress(hit=False, miss=False):
        with JOBS_LOCK:
            j = JOBS.get(jid)
            if not j: return
            p = j.setdefault("progress", {"total": max_attempts, "done": 0,
                                           "hits": 0, "misses": 0})
            p["total"] = max_attempts
            p["done"] = counter["done"]
            # snapshot all hits + recent misses so UI stays fast even at 10,000 runs
            with lock:
                p["hits"] = len(hits)
                p["misses"] = miss_total[0]
                p["rows"] = [{**h, "hit": True} for h in hits] + \
                            [{**m, "hit": False} for m in misses[-100:]]
            if hit: p["last_hit"] = True
            if miss: p["last_hit"] = False

    # Full parallel minting when proxy_pool is active (no artificial queue bottleneck).
    _mint_cap = max(1, int(workers)) if proxy_pool else min(max(1, int(workers)), 20)
    mint_sem = threading.Semaphore(_mint_cap)

    def _one_run(wid: int = 0):
        while True:
            with cond:
                if counter["i"] >= max_attempts:
                    return
                counter["i"] += 1
                i = counter["i"]
            if i % 50 == 0:
                try:
                    license_client.assert_runtime_ok()
                except Exception as exc:
                    _job_log(jid, f"[LICENSE] {exc}")
                    return
            name = f"{prefix}_{int(time.time())}_{i:03d}_{uuid.uuid4().hex[:4]}"
            g_proxy = [proxy_bal.acquire()]

            def _retry_step(label, fn_with_proxy, max_tries=4):
                """Original gentle retry: swap proxy on 429/403/network error with
                short backoff so we stay under the proxy provider's rate limit."""
                if not proxy_pool:
                    return _retry_on_ipban(jid, label, lambda: fn_with_proxy(None), max_tries=min(max_tries, 4))
                for attempt in range(max_tries):
                    last = attempt >= max_tries - 1
                    try:
                        res = fn_with_proxy(g_proxy[0])
                        proxy_bal.report_ok(g_proxy[0])
                        return True, res
                    except Exception as exc:
                        if (_is_ipban(exc) or _is_transient(exc)) and not last:
                            runner.drop_session(name)
                            g_proxy[0] = proxy_bal.swap(g_proxy[0], failed=True)
                            time.sleep(0.3 * (attempt + 1))
                            continue
                        return False, exc
                return False, None

            try:
                _job_log(jid, f"[{i}/{max_attempts}] mint {name}")
                _job_step(jid, f"mint {i}/{max_attempts}")
                _job_wlog(jid, wid, f"[{i}] mint...")
                # verify=False skips the extra post-signup /stage/last round-trip;
                # create_guest_account pre-warms _SESSIONS with the signup LoginResult.
                def _do_mint(px):
                    with proxy_bal.mint_sem(px, mint_sem):
                        return runner.create_guest_account(
                            name=name, auto_claim=False,
                            fast_fail_429=True, verify=False, proxy=px)
                _mint_tries = max(4, min(10, len(proxy_pool) + 2)) if proxy_pool else 4
                ok, mint_err = _retry_step("mint", _do_mint, max_tries=_mint_tries)
                if not ok:
                    _err_txt = f" ({_format_net_err(mint_err)})" if mint_err else ""
                    _job_log(jid, f"  mint failed after retries{_err_txt}")
                    runner.drop_session(name)
                    proxy_bal.release(g_proxy[0])
                    g_proxy[0] = None
                    continue
            except BaseException:
                proxy_bal.release(g_proxy[0])
                g_proxy[0] = None
                raise
            _job_log(jid, "  mint ok")
            _job_wlog(jid, wid, f"[{i}] mint ok → grind/pull")

            _t_phase = time.time()
            _job_step(jid, "tutorial")
            # fast=True runs only the required START stage win (~0.5s vs 45-74s).
            ok, _ = _retry_step("tutorial",
                lambda px: runner.run_tutorial(name, fast=True, proxy=px))
            _job_log(jid, (f"  tutorial ok ({time.time()-_t_phase:.1f}s)" if ok
                           else "  tutorial failed after retries"))

            # top up ruby/tickets before pull — fresh guest has ~20 ruby after tutorial
            grind_level = None
            if claim_first:
                _t0 = time.time()
                if natural_adb:
                    _job_step(jid, "grind st01→st02 (quest 2/3)")
                    ok, g = _retry_step("grind→lv3",
                        lambda px: runner.grind_to_level(name, target_level=3,
                                                         stage_code="st01",
                                                         stage_codes=("st01", "st02"),
                                                         wait_sec=0, max_runs=20,
                                                         min_runs=2, init_quest=True,
                                                         claim_completed_quest=False,
                                                         proxy=px))
                else:
                    _job_step(jid, "grind st01→st02 → lv3+")
                    ok, g = _retry_step("grind→lv3",
                        lambda px: runner.grind_to_level(name, target_level=3,
                                                         stage_code="st01",
                                                         stage_codes=("st01", "st02"),
                                                         wait_sec=0, max_runs=20,
                                                         proxy=px))
                if ok and isinstance(g, dict):
                    if isinstance(g.get("final_level"), int):
                        grind_level = g["final_level"]
                    _st_str = "→".join(g.get("stages_played") or [g.get("stage_code") or "st01"])
                    _q_note = f" · quest +{g.get('quests_claimed')}" if g.get("quests_claimed") else ""
                    _job_log(jid, f"  grind {_st_str} → lv={g.get('final_level')} · {g.get('runs')} รอบ{_q_note}"
                                  f" ({time.time()-_t0:.1f}s)")
                    if int(g.get("final_level") or 0) < 3:
                        _job_log(jid, f"  ⚠ เลเวลยังไม่ถึง 3 (lv={g.get('final_level')})")
                else:
                    _job_log(jid, f"  grind→lv3 failed ({time.time()-_t0:.1f}s): {str(g)[:120]}")
                _t0 = time.time()

                # Strict sequential order on the single account session:
                #   1. 7day fast_day1 (1 POST using cached seq, drops into giftbox)
                #   2. active ticket popups only (fast=True, claim_box=False)
                #   3. retry full 7day once if step 1 got 0 claims
                #   4. giftbox("gift") claim all items into wallet in 1 POST
                _job_step(jid, "claim 7day")
                ok_sd, _sev = _retry_step("sevendays",
                    lambda px: runner.sevendays(name, claim=True, fast_day1=True, proxy=px))
                if not ok_sd:
                    _job_log(jid, f"  7day failed: {str(_sev)[:120]}")

                _job_step(jid, "claim first-login/popup")
                ok_fl, res_fl = _retry_step("first-login",
                    lambda px: runner.trigger_first_login(name, claim_box=False, fast=True, proxy=px))
                if not ok_fl:
                    _job_log(jid, f"  first-login failed: {str(res_fl)[:120]}")

                if not (ok_sd and isinstance(_sev, dict) and _sev.get("claimed_ok")):
                    ok_sd2, _sev2 = _retry_step("sevendays",
                        lambda px: runner.sevendays(name, claim=True, proxy=px))
                    if ok_sd2 and isinstance(_sev2, dict):
                        ok_sd, _sev = ok_sd2, _sev2

                _job_step(jid, "claim giftbox")
                ok_gb, res_gb = _retry_step("giftbox",
                    lambda px: runner.claim_giftbox(name, box_type="gift", proxy=px))
                if not ok_gb:
                    _job_log(jid, f"  giftbox failed: {str(res_gb)[:120]}")
                _job_log(jid, f"  claim pass done ({time.time()-_t0:.1f}s)")

                if ok_sd and isinstance(_sev, dict):
                    _ev = (_sev.get("events") or [{}])[0]
                    _rw = _sev.get("rewards") or []
                    _sum = ", ".join(f"{r.get('type')}:{r.get('code')}x{r.get('amount')}"
                                     for r in _rw) or "ไม่มีของให้รับตอนนี้"
                    _job_log(jid, f"  7day: day {_ev.get('current_day', '?')}/7"
                                  f" · รับได้ {len(_rw)} อย่าง — {_sum}")

                if ok_gb and isinstance(res_gb, dict):
                    _claimed = res_gb.get("claimed") or {}
                    for _box, _detail in _claimed.items():
                        if isinstance(_detail, dict):
                            _rec = _detail.get("received") or {}
                            _job_log(jid,
                                f"  giftbox/{_box}: รับ {len(_rec)} ชิ้น"
                                f" · เหลือ {_detail.get('remaining', '?')}")
            # pull loop per guest — chain through each banner in _chain.
            # advance to next banner on HIT (ตู้หลัก→ตู้รอง), same guest.
            per = int(per_guest) if per_guest else 0  # 0 = all-in (until err)
            all_picked, all_matched = [], []
            final_keep = False
            final_error = None
            round_n = 0
            pulls_done = 0
            ticket_exhausted = False
            spent_tk = 0; spent_rb = 0
            pre_ruby = None; pre_tk = None
            bal_tk_map = {}
            banner_hits = 0
            stop_guest = False
            capped = False
            try:
                st_pre = runner.status(name, use_cached_login=True, proxy=g_proxy[0])
                pre_ruby = st_pre.get("ruby")
                _tk0 = st_pre.get("tickets") or {}
                pre_tk = _tk0.get("total")
                for _k in ("premium", "classic", "event"):
                    if isinstance(_tk0.get(_k), int):
                        bal_tk_map[_k] = _tk0[_k]
                # Per-type breakdown: "11 tickets" that the banner keeps refusing
                # is almost always a type split, and the total hides it.
                _job_log(jid, f"  ก่อนสุ่ม: ruby={pre_ruby} · ตั๋ว={pre_tk}"
                              f" (premium {_tk0.get('premium', '?')} · classic {_tk0.get('classic', '?')}"
                              f" · event {_tk0.get('event', '?')})")
            except Exception as exc:
                _job_log(jid, f"  (อ่านยอดก่อนสุ่มไม่ได้: {str(exc)[:80]})")

            # Running balances, decremented by the banner price after each pull.
            bal_rb = pre_ruby if isinstance(pre_ruby, int) else None
            bal_tk = pre_tk if isinstance(pre_tk, int) else None

            # Use globally cached /gacha/info (5-min TTL, invalidated on 104404).
            prices = {}
            overview_rows = []
            try:
                overview_rows = _get_gacha_overview_cached(name, proxy=g_proxy[0])
                prices = {
                    (row.get("group"), int(row.get("index") or 0)): {
                        "ruby": int(row.get("ruby") or 0),
                        "ticket": int(row.get("ticket") or 0),
                        "ticket_kind": str(row.get("ticket_kind") or ""),
                        "gacha_type": str(row.get("gacha_type") or row.get("type") or "").upper(),
                    } for row in overview_rows
                }
            except Exception as exc:
                _job_log(jid, f"  (อ่านราคาตู้ไม่ได้: {str(exc)[:80]} — จะเดาจาก error แทน)")
            guest_chain = list(_chain)
            if auto_event_banner:
                auto_ev = _auto_event_banners(overview_rows, guest_chain, bal_tk_map, pay_mode, targets)
                if auto_ev:
                    guest_chain.extend(auto_ev)
            if tuto_classic:
                tuto_cls = _find_tuto_classic_banner(overview_rows, guest_chain, targets)
                if tuto_cls:
                    guest_chain.append(tuto_cls)
            for b_idx, banner in enumerate(guest_chain):
                if stop_guest: break
                _min_rb = int(banner.get("min_ruby") or 0)
                if _min_rb and bal_rb is not None and bal_rb < _min_rb:
                    _job_log(jid, f"  ข้ามตู้ {banner.get('role_label') or banner.get('group')} — ruby เหลือ {bal_rb} (< {_min_rb})")
                    if b_idx + 1 >= len(guest_chain):
                        stop_guest = True
                    continue
                b_group  = banner["group"]; b_gacha = banner["gacha"]
                b_index  = int(banner.get("index") or 1)
                b_tgts   = banner.get("targets") or targets
                b_pay    = str(banner.get("pay") or pay_mode).lower()
                if b_pay not in ("ticket","ruby","all"): b_pay = pay_mode
                role = banner.get("role_label") or ("หลัก" if b_idx==0 else ("รอง" if b_idx==1 else f"#{b_idx+1}"))
                _job_log(jid, f"  ── ตู้{role}: {b_group}/{b_gacha} idx={b_index} · เป้า={','.join(b_tgts) or '(ใช้ default)'}")
                _job_step(jid, f"สุ่ม ตู้{role} · รอบ {round_n + 1}")
                price = prices.get((b_group, b_index)) or {}
                price_rb = int(price.get("ruby") or 0)
                price_tk = int(price.get("ticket") or 0)
                tk_kind = str(price.get("ticket_kind") or "")
                gacha_type = str(price.get("gacha_type") or "").upper()
                is_event_ticket = (gacha_type == "EVENT_TICKET")
                if price_rb or price_tk:
                    tk_tag = f"{price_tk} ({tk_kind})" if (price_tk and tk_kind) else (str(price_tk) if price_tk else "-")
                    _job_log(jid, f"     ราคาต่อครั้ง: ตั๋ว {tk_tag} · ruby {price_rb or '-'}")
                banner_hit_here = False
                ticket_exhausted = False  # reset per banner (different ticket types)
                ticket_strikes = [0]      # 104107 seen while paying by ticket
                banner_dead = [0]         # 104404 consecutive — banner unusable for this account
                force_no_ticket_flag = is_event_ticket  # EVENT_TICKET requires useTicket=False
                # "All in" means spend everything; a round cap contradicts it. The
                # cap is skipped in that mode and said out loud, so a guest is
                # never cut off with currency still on the table.
                banner_per = per
                banner_round_n = 0
                if banner.get("per_cap"):
                    banner_per = int(banner["per_cap"])
                elif b_pay == "all" and per:
                    _job_log(jid, f"     pay=all → ไม่จำกัดรอบ/ไอดี (ข้าม per_guest={per})")
                    banner_per = 0
                while True:
                    avail_tk = bal_tk_map.get(tk_kind) if (tk_kind and tk_kind in bal_tk_map) else bal_tk
                    # Balance beats the stale flag: if the wallet still covers the
                    # ticket price, try the ticket again. 104203 was retiring
                    # tickets for the whole banner even when the count said the
                    # player could still pay, which is how 11 tickets produced
                    # zero ticket pulls.
                    if ticket_exhausted or bal_tk is None or bal_tk <= 0:
                        # No tickets on hand, or this banner already refused them.
                        can_ticket = False
                    elif avail_tk is not None and avail_tk <= 0:
                        # No tickets of the specific type this banner accepts.
                        can_ticket = False
                    elif price_tk:
                        can_ticket = (avail_tk if avail_tk is not None else bal_tk) >= price_tk
                    else:
                        # The catalogue says nothing about tickets for this banner,
                        # but the account has some.  Probe once: a 104404 answer is
                        # treated as "this banner doesn't take tickets" and the loop
                        # automatically falls back to rubies instead of killing the
                        # guest with an error row.
                        can_ticket = True
                    can_ruby = (price_rb == 0 or bal_rb is None or bal_rb >= price_rb)
                    if is_event_ticket:
                        can_ruby = False
                    if b_pay == "ruby":
                        want_ticket, affordable = False, can_ruby
                    elif b_pay == "ticket":
                        want_ticket, affordable = True, can_ticket
                    else:
                        want_ticket = can_ticket
                        affordable = can_ticket or can_ruby
                    if not affordable:
                        tk_disp = f"{avail_tk} ({tk_kind})" if (tk_kind and avail_tk is not None) else f"{bal_tk}"
                        _job_log(jid, f"  ทรัพย์ไม่พอตู้{role} — ruby {bal_rb} (ต้อง {price_rb or '?'})"
                                      f" · ตั๋ว {tk_disp} (ต้อง {price_tk or '?'})")
                        # Keep going to the next banner in the chain if this guest
                        # still has other ticket types or rubies left.
                        if b_idx + 1 >= len(guest_chain) or ((bal_tk or 0) <= 0 and (bal_rb or 0) <= 0):
                            stop_guest = True
                        break

                    round_n += 1
                    banner_round_n += 1
                    if round_n > 300:
                        _job_log(jid, f"  [r{round_n}] ถึงเพดานรอบสุ่ม — หยุดกันลูปค้าง")
                        stop_guest = True
                        capped = True
                        break
                    # Say the decision out loud; guessing from the result is how
                    # the previous round went undiagnosed.
                    tk_disp = f"{avail_tk}" if avail_tk is not None else f"{bal_tk}"
                    _job_log(jid, f"  [r{round_n}] จ่ายด้วย{'ตั๋ว' if want_ticket else 'ruby'}"
                                  f" (ตั๋ว {tk_disp}/{price_tk or '?'} · ruby {bal_rb}/{price_rb or '?'})")
                    prev_tk = bal_tk
                    prev_rb = bal_rb
                    out = None
                    final_error = None
                    funds_out = False
                    pull_403 = 0

                    while True:
                        api_use_ticket = False if force_no_ticket_flag else want_ticket
                        try:
                            out = runner.gacha_pull_and_check(
                                name, group_id=b_group, gacha_id=b_gacha,
                                gacha_index=b_index, use_ticket=api_use_ticket,
                                targets=b_tgts or None, presets=presets or None,
                                min_grade=min_grade, proxy=g_proxy[0])
                            break
                        except Exception as exc:
                            msg = str(exc)
                            if _is_403(exc) or (proxy_pool and _is_transient(exc)):
                                pull_403 += 1
                                if pull_403 > 8:
                                    _job_log(jid, f"  [r{round_n}] 403 ติดกัน {pull_403-1} ครั้ง — ยอมแพ้รอบนี้")
                                    final_error = msg
                                    break
                                if proxy_pool:
                                    runner.drop_session(name)
                                    g_proxy[0] = proxy_bal.swap(g_proxy[0], failed=True)
                                    time.sleep(0.1)
                                    continue
                                _job_log(jid, f"  [r{round_n}] pull 403 ({pull_403}/8) — rotate VPN")
                                rotated = _rotate_ip("web_app:pull-403",
                                                     log=lambda m: _job_log(jid, f"     [vpn] {m}"))
                                if not rotated:
                                    time.sleep(15)   # no swap happened; back off instead of spinning
                                continue
                            # 104207 = native-ticket banner (e.g. EVENT_TICKET) rejects
                            # useTicket=true because the ticket is already its default currency.
                            if api_use_ticket and "104207" in msg:
                                force_no_ticket_flag = True
                                _job_log(jid, f"  [r{round_n}] ตู้{role} ตอบ 104207 — ส่ง useTicket=false ลองใหม่")
                                continue
                            # 104203 = no ticket of this type left.
                            # 104107 = currency short; server sends playErrorPrice/gachaPrice.
                            # Neither is fatal — they only mean "switch source" or "done".
                            if want_ticket and ("104203" in msg or "104107" in msg):
                                # Neither code is proof the pool is dry — 104203 can
                                # mean "not this ticket type" while the total still
                                # looks healthy. Take two strikes before retiring
                                # tickets for the banner, so a usable ticket is not
                                # written off after a single refusal.
                                ticket_strikes[0] += 1
                                if ticket_strikes[0] >= 2:
                                    ticket_exhausted = True
                                if is_event_ticket or b_pay == "ticket":
                                    funds_out = True
                                    final_error = msg
                                    break
                                want_ticket = False
                                _job_log(jid, f"  [r{round_n}] ตั๋วใช้ไม่ได้ ({msg.strip()[:100]})"
                                              f" — เหลือตั๋ว {bal_tk} · ต่อด้วย ruby"
                                              f" [strike {ticket_strikes[0]}/2]")
                                continue
                            if "104107" in msg:
                                funds_out = True
                                final_error = msg
                                break
                            # 104404 / 104206 = the server refuses this banner for this
                            # account (expired, closed, rotated gachaId, or region lock).
                            #   1. gachaId went stale -> re-read /gacha/info
                            #   2. banner closed/unavailable (104206 on confirm) -> skip it, try next
                            if "104404" in msg or "104206" in msg:
                                err_code = "104206" if "104206" in msg else "104404"
                                banner_dead[0] += 1
                                if banner_dead[0] == 1:
                                    _job_log(jid, f"  [r{round_n}] ตู้{role} ตอบ {err_code}"
                                                  f" — อ่าน gacha_info ใหม่แล้วลองอีกรอบ")
                                    try:
                                        rows = _get_gacha_overview_cached(name, proxy=g_proxy[0], force=True)
                                        new_g = _resolve_gacha_id(rows, b_group, b_index)
                                        if not new_g:
                                            _job_log(jid, f"     ตู้{role} หายไปจาก gacha_info ปัจจุบัน — ข้ามเลย")
                                            banner_dead[0] = 2
                                            break
                                        if new_g != b_gacha:
                                            _job_log(jid, f"     gachaId เปลี่ยน: {b_gacha} → {new_g}")
                                            b_gacha = new_g
                                            banner_dead[0] = 0
                                            continue
                                        if want_ticket and b_pay != "ticket" and not is_event_ticket:
                                            _job_log(jid, f"     ตู้{role} ไม่รับตั๋ว ลอง ruby แทน")
                                            want_ticket = False
                                            ticket_exhausted = True
                                            banner_dead[0] = 0
                                            continue
                                    except Exception as exc:
                                        _job_log(jid, f"     อ่าน gacha_info ไม่ได้: {str(exc)[:70]}")
                                    banner_dead[0] = 2
                                    _job_log(jid, f"  [r{round_n}] ตู้{role} ยังตอบ {err_code}"
                                              f" — ตู้นี้ใช้กับไอดีนี้ไม่ได้ ข้าม")
                                    final_error = (f"{err_code}: banner {b_group}/{b_index} "
                                                   f"refused twice (gachaId {b_gacha})")
                                    break
                                _job_log(jid, f"  [r{round_n}] ตู้{role} ยังตอบ {err_code}"
                                              f" — ตู้นี้ใช้กับไอดีนี้ไม่ได้ ข้าม")
                                final_error = (f"{err_code}: banner {b_group}/{b_index} "
                                               f"refused twice (gachaId {b_gacha})")
                                break
                            final_error = msg
                            break

                    if out is None:
                        if funds_out:
                            _job_log(jid, f"  [r{round_n}] ทรัพย์หมด — ruby {bal_rb} (ต้อง {price_rb or '?'})"
                                          f" · ตั๋ว {bal_tk} (ต้อง {price_tk or '?'}) จบตู้{role}")
                            final_error = None
                            if b_idx + 1 >= len(guest_chain) or ((bal_tk or 0) <= 0 and (bal_rb or 0) <= 0):
                                stop_guest = True
                        elif banner_dead[0] >= 2:
                            # Banner refused this account twice — that says nothing
                            # about the wallet, so keep the guest and let the for-loop
                            # move on to the next banner in the chain.  Clear the
                            # error so a single-banner chain does not end up marked
                            # "error" with 0 pulls and untouched rubies.
                            final_error = None
                            _job_log(jid, f"     ข้ามตู้{role} — ไปตู้ถัดไป (ไอดีนี้ยังใช้ได้)")
                        else:
                            _job_log(jid, f"  [r{round_n}] pull failed: {(final_error or '')[:120]}")
                            stop_guest = True
                        break

                    pulls_done += 1
                    # The server does not always fill usedTickets/usedRubies, so a
                    # zero there means "not reported", not "free pull" — fall back
                    # to the banner price so the balance keeps tracking.
                    ut = int(out.get("used_tickets") or 0)
                    ur = int(out.get("used_rubies") or 0)
                    delta_tk = ut if ut else (price_tk if want_ticket else 0)
                    delta_rb = ur if ur else (0 if want_ticket else price_rb)
                    spent_tk += delta_tk
                    spent_rb += delta_rb
                    if bal_tk is not None:
                        bal_tk = max(0, bal_tk - delta_tk)
                    if tk_kind and tk_kind in bal_tk_map and delta_tk:
                        bal_tk_map[tk_kind] = max(0, bal_tk_map[tk_kind] - delta_tk)
                    if bal_rb is not None:
                        bal_rb = max(0, bal_rb - delta_rb)

                    # Only re-read the wallet if the active payment currency had
                    # unknown price (0) and the server reported 0 spent. Checking
                    # `price_rb == 0` on an EVENT_TICKET pull used to fire an extra
                    # /login + /player/item on every single event pull!
                    if ut == 0 and ur == 0 and ((want_ticket and price_tk == 0) or (not want_ticket and price_rb == 0)):
                        try:
                            st_now = runner.status(name, use_cached_login=True, proxy=g_proxy[0])
                            _r = st_now.get("ruby")
                            _tk_now = st_now.get("tickets") or {}
                            _t = _tk_now.get("total")
                            if isinstance(_r, int):
                                bal_rb = _r
                            for _k in ("premium", "classic", "event"):
                                if isinstance(_tk_now.get(_k), int):
                                    bal_tk_map[_k] = _tk_now[_k]
                            if isinstance(_t, int):
                                bal_tk = _t
                                if price_tk == 0 and want_ticket and prev_tk is not None and _t < prev_tk:
                                    price_tk = prev_tk - _t
                                    _job_log(jid, f"     (อนุมานราคาตั๋ว = {price_tk} จากยอดที่ลดลง)")
                                elif price_rb == 0 and not want_ticket and prev_rb is not None and _r is not None and _r < prev_rb:
                                    price_rb = prev_rb - _r
                        except Exception:
                            pass
                    spent_note = (f" · ใช้ไป ตั๋ว {spent_tk} ruby {spent_rb}"
                                  if (spent_tk or spent_rb) else "")
                    picked = out.get("pulled") or []
                    matched = out.get("matched") or []
                    keep = bool(out.get("keep"))
                    def _lab(p):
                        if isinstance(p, dict):
                            nm = p.get("name") or p.get("code") or ""
                            gr = p.get("grade")
                            return f"{nm}" + (f"(★{gr})" if gr else "")
                        return str(p)
                    pulled_txt = ", ".join(_lab(p) for p in picked) or "(?)"
                    tag = "★ HIT" if keep else "·"
                    _job_log(jid, f"  [r{round_n}] [{role}] {tag} สุ่มได้: {pulled_txt}{spent_note}")
                    if matched:
                        _job_log(jid, f"     ตรงเป้า: {matched}")
                    all_picked.extend(picked)
                    for m in matched:
                        if m not in all_matched: all_matched.append(m)
                    if keep:
                        final_keep = True
                        banner_hit_here = True
                        banner_hits += 1
                        stop_this_banner = False if keep_rolling else (
                            bool(banner["star"]) if ("star" in banner and banner["star"] is not None) else True
                        )
                        if stop_this_banner:
                            if b_idx + 1 < len(guest_chain):
                                _job_log(jid, f"     ★ ตู้{role} HIT! ติดดาวเก็บตัวไว้แล้ว → ไปต่อตู้ถัดไป")
                            else:
                                _job_log(jid, f"     ★ ตู้{role} HIT! ติดดาวเก็บตัวไว้เรียบร้อย")
                            break   # advance to next banner on same guest
                        _job_log(jid, f"     ★ ตู้{role} HIT! (โหมดสุ่มต่อจนหมด — ไปรอบถัดไปเพื่อครบตั๋ว/หาซ้ำ)")
                    if banner_per and banner_round_n >= banner_per:
                        if not banner.get("per_cap"):
                            _job_log(jid, f"  หยุดตู้{role}ที่เพดาน {banner_per} รอบ (ตั้ง 0 เพื่อสุ่มจนทรัพย์หมด)")
                        if b_idx + 1 >= len(guest_chain):
                            stop_guest = True
                        break
            if capped:
                _job_log(jid, f"  ⚠ ไอดีนี้หยุดที่เพดาน 300 รอบ — ยังเหลือทรัพย์ "
                              f"ruby {bal_rb} · ตั๋ว {bal_tk}")
            # Use tracked post-pull balances when known to save an extra /login + /player/item RTT.
            if bal_rb is not None and bal_tk is not None:
                left_ruby, left_tk = bal_rb, bal_tk
                used_ruby = max(0, pre_ruby - left_ruby) if pre_ruby is not None else spent_rb
                used_tk = max(0, pre_tk - left_tk) if pre_tk is not None else spent_tk
                _job_log(jid, f"  หลังสุ่ม: ruby={left_ruby} · ตั๋ว={left_tk}"
                              f" · ใช้ไป ruby={used_ruby} ตั๋ว={used_tk}")
            else:
                left_ruby = None; left_tk = None
                try:
                    st = runner.status(name, use_cached_login=True, proxy=g_proxy[0])
                    left_ruby = st.get("ruby")
                    left_tk = (st.get("tickets") or {}).get("total")
                    used_ruby = max(0, pre_ruby - left_ruby) if None not in (pre_ruby, left_ruby) else "?"
                    used_tk = max(0, pre_tk - left_tk) if None not in (pre_tk, left_tk) else "?"
                    _job_log(jid, f"  หลังสุ่ม: ruby={left_ruby} · ตั๋ว={left_tk}"
                                  f" · ใช้ไป ruby={used_ruby} ตั๋ว={used_tk}")
                except Exception: pass
            if final_keep or keep_miss:
                # Account will be saved & opened in MuMu: confirm Set Nickname +
                # all tutorial flags, and on HIT place ONLY the pulled HIT hero(es)
                # center-out on Team 1 (never auto-fill junk units via tutorial_units_save).
                _hit_codes = []
                if final_keep:
                    for _m in all_matched:
                        _c = (_m.get("code") or _m.get("id") or "") if isinstance(_m, dict) else str(_m or "")
                        _c = str(_c).strip()
                        if _c and _c not in _hit_codes:
                            _hit_codes.append(_c)
                _t_tut = time.time()
                ok_sk, sk_res = _retry_step(
                    "tutorial_skip",
                    lambda px: runner.finish_tutorial_skip(
                        name, proxy=px, showcase_codes=_hit_codes or None, natural_adb=bool(natural_adb),
                    ),
                )
                if ok_sk and isinstance(sk_res, dict):
                    _sh = sk_res.get("showcase_placed") or []
                    _sh_note = f" · โชว์ทีม={','.join(_sh)}" if _sh else ""
                    if natural_adb:
                        _job_log(jid, f"  ตั้งชื่อ + จัดทีม ({'เนียนเหมือน ADB รีมือ · ไม่ยิงข้าม tutorial'}{_sh_note}, {time.time()-_t_tut:.1f}s)")
                    else:
                        _job_log(jid, f"  ข้ามสอนเล่น + ตั้งชื่อ ({sk_res.get('confirmed', 0)}/{sk_res.get('attempted', 0)} steps{_sh_note}, {time.time()-_t_tut:.1f}s)")
                else:
                    _job_log(jid, f"  ⚠ จัดทีม/ตั้งชื่อไม่ครบ ({time.time()-_t_tut:.1f}s): {str(sk_res)[:100]}")
            _file_the_account(name, final_keep,
                              {"name": name, "matched": all_matched,
                               "pulled": all_picked,
                               "level": grind_level,
                               "rounds": pulls_done,
                               "rounds_attempted": round_n,
                               "pre_ruby": pre_ruby, "pre_tickets": pre_tk,
                               "ruby": left_ruby, "tickets": left_tk,
                               **({"error": final_error[:120]} if final_error and not all_picked else {})})
            with cond: counter["done"] += 1
            _bump_progress(hit=final_keep, miss=not final_keep)
            if final_keep:
                _hm = ",".join(str(m.get("name") or m.get("code") or m) if isinstance(m, dict) else str(m) for m in (all_matched or []))[:40]
                _job_wlog(jid, wid, f"[{i}] ★ HIT {_hm or 'target'} r={pulls_done}", ok_inc=1, hit_inc=1)
            else:
                _job_wlog(jid, wid, f"[{i}] OK miss r={pulls_done} rb={left_ruby if left_ruby is not None else '?'}", ok_inc=1)
            proxy_bal.release(g_proxy[0])
            g_proxy[0] = None

    try:
        try:
            threading.stack_size(128 * 1024)
        except Exception:
            try:
                threading.stack_size(256 * 1024)
            except Exception:
                pass
        n_threads = min(max(1, int(workers)), max(1, int(max_attempts)))
        ts = []
        for idx in range(n_threads):
            t = threading.Thread(target=_one_run, args=(idx,), daemon=True)
            try:
                t.start()
            except RuntimeError:
                _job_log(jid, f"[warn] OS thread limit reached at {len(ts)}/{n_threads} — running with {len(ts)} workers")
                break
            ts.append(t)
            if n_threads > 50 and (idx + 1) % 50 == 0:
                time.sleep(0.05)
        for t in ts: t.join()
        _job_done(jid, result={
            "attempts": max_attempts, "hits": hits, "misses": misses,
            "hit_count": len(hits), "miss_count": miss_total[0],
            "keep_miss": keep_miss,
            "hit_dir": HIT_DIR, "norandom_dir": NORAND_DIR})
    except Exception as exc:
        _job_done(jid, error=str(exc))


# ---------- Hero check (upload .xml -> login -> enumerate team/units -> match) ----------
# accepts both NoelAPI export (`_DEVICE_UUID_KEY` + encrypted `_ENC_LF_AC_KEY`)
# and raw/legacy exports (`_UDID` + plain `LF_AC`).
_XML_UDID_RE  = re.compile(r'<string\s+name="_UDID"[^>]*>([^<]+)</string>')
_XML_UDID2_RE = re.compile(r'<string\s+name="_DEVICE_UUID_KEY"[^>]*>([^<]+)</string>')
_XML_ENC_RE   = re.compile(r'<string\s+name="_ENC_LF_AC_KEY"[^>]*>([^<]+)</string>')
_XML_LF_RE    = re.compile(r'<string\s+name="LF_AC"[^>]*>([^<]+)</string>')
_XML_NAT_RE   = re.compile(r'<string\s+name="(?:_NATION_CODE|USER_NATION_CODE)"[^>]*>([^<]+)</string>')

def _parse_pref_xml(text: str):
    from xml.sax.saxutils import unescape
    udid = ""
    m = _XML_UDID_RE.search(text) or _XML_UDID2_RE.search(text)
    if m: udid = unescape(m.group(1)).strip()
    if not udid: return None
    lf = ""
    m_lf = _XML_LF_RE.search(text)
    if m_lf:
        lf = m_lf.group(1).replace("&#10;", "").replace("\n", "").replace("\r", "").strip()
    if not lf:
        m_enc = _XML_ENC_RE.search(text)
        if m_enc:
            enc = m_enc.group(1).replace("&#10;", "").replace("\n", "").replace("\r", "").strip()
            # NoelAPI stores LF_AC encrypted with the device uuid as key
            try:
                from lgrgs_api.client.guest import decrypt_pref
                lf = decrypt_pref(udid, enc).strip()
            except Exception:
                lf = enc  # fall through — treat as plaintext (legacy)
    nation = "TH"
    m_nat = _XML_NAT_RE.search(text)
    if m_nat: nation = m_nat.group(1).strip() or "TH"
    if len(udid) != 32 or not lf: return None
    return {"udid": udid, "LF_AC": lf, "nation": nation}

_CHECK_STOP_EV = threading.Event()
_ACTIVE_CHECK_JID = [""]
_CHECKED_CACHE: dict | None = None
_CHECKED_DIRTY = 0
_CHECKED_LAST_FLUSH = 0.0


def _checked_write_disk_locked(db: dict) -> None:
    global _CHECKED_DIRTY, _CHECKED_LAST_FLUSH
    os.makedirs(CHECKED_DIR, exist_ok=True)
    tmp = CHECKED_DB + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(db, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CHECKED_DB)
    _CHECKED_DIRTY = 0
    _CHECKED_LAST_FLUSH = time.monotonic()


def _checked_load_locked() -> dict:
    global _CHECKED_CACHE
    if _CHECKED_CACHE is not None:
        return _CHECKED_CACHE
    try:
        with open(CHECKED_DB, "r", encoding="utf-8") as f:
            data = json.load(f)
        _CHECKED_CACHE = data if isinstance(data, dict) else {}
    except Exception:
        _CHECKED_CACHE = {}
    return _CHECKED_CACHE


def _checked_db_load():
    with CHECKED_LOCK:
        return dict(_checked_load_locked())


def _checked_db_save(db):
    global _CHECKED_CACHE
    with CHECKED_LOCK:
        _CHECKED_CACHE = dict(db or {})
        _checked_write_disk_locked(_CHECKED_CACHE)


def _checked_db_update(cid: str, patch: dict, *, remove_keys=(), flush: bool = False) -> dict | None:
    global _CHECKED_DIRTY
    with CHECKED_LOCK:
        db = _checked_load_locked()
        rec = db.get(cid)
        if not rec:
            return None
        rec.update(patch)
        for rk in remove_keys:
            rec.pop(rk, None)
        _CHECKED_DIRTY += 1
        now = time.monotonic()
        if flush or _CHECKED_DIRTY >= 25 or (now - _CHECKED_LAST_FLUSH) >= 1.5:
            _checked_write_disk_locked(db)
        return dict(rec)


def _checked_db_flush() -> None:
    with CHECKED_LOCK:
        if _CHECKED_CACHE is not None and _CHECKED_DIRTY > 0:
            _checked_write_disk_locked(_CHECKED_CACHE)

def _combo_folder_parts(combo_codes: list[str]) -> tuple[str, str]:
    """Return ``('ranger(N)', '<Hero1>+<Hero2>')`` using readable catalog hero names."""
    codes = [str(c).strip() for c in (combo_codes or []) if str(c).strip()]
    if not codes:
        return ("ranger(1)", "HIT")
    try:
        from lgrgs_api.client import catalog as _cat
    except Exception:
        _cat = None
    names: list[str] = []
    for c in codes:
        nm = ""
        if _cat is not None:
            try:
                rn = _cat.resolve_name(c) or {}
                nm = str(rn.get("en") or rn.get("th") or "").strip()
            except Exception:
                nm = ""
        if not nm:
            nm = c
        clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", nm).strip(" .")
        if clean and clean not in names:
            names.append(clean)
    hero_dir = "+".join(names) or "HIT"
    if len(hero_dir) > 120:
        hero_dir = hero_dir[:120].rstrip(" +._")
    return (f"ranger({len(codes)})", hero_dir)


def _checked_tk_rb(rec: dict) -> tuple[int | None, int | None]:
    """Return ``(tickets_total, ruby)`` from a checked record's snapshot, or ``(None, None)`` if unchecked."""
    snap = (rec or {}).get("snapshot") or {}
    if not isinstance(snap, dict) or ("ruby" not in snap and "tickets" not in snap and (rec or {}).get("status") != "done"):
        return None, None
    try:
        rb = max(0, int(snap.get("ruby") or 0))
    except Exception:
        rb = 0
    tk_obj = snap.get("tickets")
    tk = 0
    if isinstance(tk_obj, dict):
        if tk_obj.get("total") is not None:
            try:
                tk = int(tk_obj.get("total") or 0)
            except Exception:
                tk = 0
        else:
            for k in ("premium", "classic", "event"):
                try:
                    tk += int(tk_obj.get(k) or 0)
                except Exception:
                    pass
    elif tk_obj is not None:
        try:
            tk = int(tk_obj or 0)
        except Exception:
            tk = 0
    return max(0, tk), rb


def _format_checked_xml_name(orig_name: str, tickets: int | None, ruby: int | None) -> str:
    """Format checked XML filename as ``{Tk}Tk_{Rb}Rb_{orig}.xml`` without duplicate prefixes."""
    return _format_login_xml_name(orig_name, tickets, ruby, rename=True)


def _format_checked_hit_xml_name(rec: dict, tag: str, uid: str) -> str:
    """Format HIT XML filename as ``{Tk}Tk_{Rb}Rb_{Hero}+[{uid}]+_LINE_COCOS_PREF_KEY.xml``."""
    safe_tag = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", str(tag or "HIT"))[:80]
    safe_uid = re.sub(r"[^A-Za-z0-9_\-]+", "", str(uid or ""))
    base = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", f"{safe_tag}+[{safe_uid}]+") or str((rec or {}).get("name") or "hit")
    fn = f"{base}_LINE_COCOS_PREF_KEY.xml"
    tk, rb = _checked_tk_rb(rec)
    if tk is not None or rb is not None:
        return f"{max(0, int(tk or 0))}Tk_{max(0, int(rb or 0))}Rb_{fn}"
    return fn


def _write_checked_hit_copy(rec: dict, dest_root: str, move: bool = False) -> str:
    """Copy (or move) a HIT record's XML into ``dest_root/ranger(N)/<HeroNames>/...xml`` cleanly."""
    xp = rec.get("xml_path") or ""
    if not xp or not os.path.isfile(xp):
        return ""
    cc = _rec_hit_combo_codes(rec)
    if not cc:
        return ""
    grp_dir, hero_dir = _combo_folder_parts(cc)
    target_dir = os.path.join(dest_root, grp_dir, hero_dir)
    os.makedirs(target_dir, exist_ok=True)
    snap = rec.get("snapshot") or {}
    uid = re.sub(r"[^A-Za-z0-9_\-]+", "", str(snap.get("user_key") or snap.get("rsn") or rec.get("id") or "")[-8:]) or "uid"
    fn = _format_checked_hit_xml_name(rec, hero_dir, uid)
    dest = os.path.join(target_dir, fn)
    if os.path.abspath(xp) != os.path.abspath(dest):
        if move:
            shutil.move(xp, dest)
        else:
            shutil.copyfile(xp, dest)
    return dest


def _export_checked_hits_folder(dest_root: str = "", combo_q: str = "", code_q: str = "", move: bool = False) -> tuple[int, str]:
    """Export all matching checked HIT records into hero-named subfolders under ``dest_root``."""
    root = str(dest_root or "").strip().strip('"').strip("'") or CHECKED_HIT_DIR
    wanted_combo = sorted({s.strip().lower() for s in combo_q.split(",") if s.strip()}) if combo_q else []
    hero_code = str(code_q or "").strip().lower()
    os.makedirs(root, exist_ok=True)
    db = _checked_db_load()
    cnt = 0
    for cid, rec in db.items():
        cc = _rec_hit_combo_codes(rec)
        if wanted_combo:
            if cc != wanted_combo:
                continue
        elif hero_code:
            if not any(str(c).lower() == hero_code for c in (rec.get("codes") or [])):
                continue
        elif not cc:
            continue
        dest = _write_checked_hit_copy(rec, root, move=move)
        if dest:
            cnt += 1
            if move:
                _checked_db_update(cid, {"xml_path": dest, "external": False})
    if move and cnt:
        _checked_db_flush()
    return cnt, root


def _rec_hit_combo_codes(rec: dict) -> list[str]:
    """Return sorted deduplicated lowercase hero codes hit by ``rec``."""
    return sorted({
        str(h.get("code") or "").strip().lower()
        for h in (rec.get("hits") or [])
        if h.get("code")
    })


def _match_hits(codes, targets):
    """targets: list[str] (substring-insensitive match on unit codes)."""
    hits = []
    low = [c.lower() for c in codes]
    for t in targets or []:
        t_clean = (t or "").lower().strip()
        if not t_clean: continue
        for c, cl in zip(codes, low):
            if t_clean in cl:
                hits.append({"target": t_clean, "code": c})
                break
    return hits

_ACTIVE_EV_TIX_LOCK = threading.Lock()
_ACTIVE_EV_TIX_CACHE = {"codes": set(), "ts": 0.0}


def _get_active_event_ticket_codes(api) -> set[str]:
    """Return active ``needEventTicketItemCode`` set from ``/gacha/info`` (cached 10m)."""
    now = time.monotonic()
    with _ACTIVE_EV_TIX_LOCK:
        if _ACTIVE_EV_TIX_CACHE["codes"] and (now - float(_ACTIVE_EV_TIX_CACHE["ts"])) < 600.0:
            return set(_ACTIVE_EV_TIX_CACHE["codes"])
    try:
        g = api.gacha_info()
        found: set[str] = set()
        for entry in (g.get("gachaGroupResponseList") or []):
            gg = (entry.get("gachaGroup") or {}) if isinstance(entry, dict) else {}
            for gi in (gg.get("gachaGroupInfos") or []):
                if not isinstance(gi, dict):
                    continue
                code = str(gi.get("needEventTicketItemCode") or gi.get("needTicketCode") or "").strip()
                if code:
                    found.add(code)
        if found:
            with _ACTIVE_EV_TIX_LOCK:
                _ACTIVE_EV_TIX_CACHE["codes"] = found
                _ACTIVE_EV_TIX_CACHE["ts"] = time.monotonic()
            return found
    except Exception:
        pass
    with _ACTIVE_EV_TIX_LOCK:
        return set(_ACTIVE_EV_TIX_CACHE["codes"])


def _account_units(
    name: str,
    directory: str = None,
    proxy: str | None = None,
    xml_path: str = "",
    nation: str = "TH",
    lock=None,
):
    """Login/revive (with Trident + cc+guestCookie fallback) + /home + /collection -> (codes_all, team_slots, snapshot)."""
    from lgrgs_api.client.api import LgrgsApi
    acc = store.load(name, directory or store.DEFAULT_DIR)
    if acc is None: raise FileNotFoundError(name)
    api = LgrgsApi(proxy=proxy, timeout=(15.0 if proxy else 30.0), retries=(0 if proxy else 2))
    api.load_cookies(acc.cookies)
    lr = None
    udid = str(acc.device_id or acc.cookies.get("udid") or "").strip()
    orig_lf = str(acc.cookies.get("LF_AC") or acc.cookies.get("guestCookie") or "").strip()
    home, new_lf = _login_or_revive_xml(
        api, udid, orig_lf, nation=nation or "TH", proxy=proxy, xml_path=xml_path, lock=lock
    )
    lr = api.login_result
    # refresh cookies (LF_AC rotated/revived on success)
    try:
        for k, v in api.dump_cookies().items():
            if k in store.KEEP_COOKIES: acc.cookies[k] = v
        if new_lf:
            acc.cookies["LF_AC"] = new_lf
            acc.cookies["guestCookie"] = new_lf
        store.save(acc, directory or store.DEFAULT_DIR)
    except Exception: pass
    seen = set(); codes = []; team = []
    teams = (home or {}).get("playerUnitTeams") or {}
    if isinstance(teams, dict):
        for tn in sorted(teams.keys()):
            for slot in (teams[tn] or []):
                if not isinstance(slot, dict): continue
                uc = slot.get("unitCode") or slot.get("dataCode") or slot.get("code")
                lv = slot.get("level")
                if uc:
                    if uc not in seen: seen.add(uc); codes.append(uc)
                    team.append({"team": tn, "code": uc, "level": lv})
    for u in (home.get("playerUnits") or home.get("units") or []):
        if isinstance(u, dict):
            uc = u.get("unitCode") or u.get("dataCode") or u.get("code")
            if uc and uc not in seen: seen.add(uc); codes.append(uc)
    try:
        col = api.call("GET", "/collection/user/list")
        for u in (col or {}).get("masterCollections") or []:
            uc = u.get("unitCode") if isinstance(u, dict) else None
            if uc and uc not in seen: seen.add(uc); codes.append(uc)
    except Exception as _col_exc:
        if _is_ipban(_col_exc) or _is_transient(_col_exc):
            raise
    tickets = {"premium": 0, "classic": 0, "event": 0, "total": 0}
    try:
        item = api.player_item(pGacha=True, clsGacha=True, etGacha=True)
        ev_codes = _get_active_event_ticket_codes(api)
        tot = runner._ticket_totals(item, active_event_codes=ev_codes or None)
        prem = int(tot.get("premium") or 0)
        clc = int(tot.get("classic") or 0)
        evt = int(tot.get("event") or 0)
        tickets = {"premium": prem, "classic": clc, "event": evt,
                   "total": prem + clc + evt}
    except Exception as _tk_exc:
        if _is_ipban(_tk_exc) or _is_transient(_tk_exc):
            raise
    def _n(v):
        if isinstance(v, dict):
            for k in ("amount", "value", "count", "total"):
                if k in v: v = v[k]; break
            else: v = 0
        try: return int(v or 0)
        except Exception: return 0
    def _s(v):
        return str(v) if (v is not None and not isinstance(v, (dict, list))) else ""
    rb_home = _extract_ruby_balance(home or {})
    if lr is not None:
        snap = {
            "user_key": _s(lr.user_key), "mid": _s(lr.mid), "rsn": _s(lr.rsn),
            "level": _n(lr.level), "ruby": max(_n(lr.ruby), _n(rb_home)), "coin": _n(lr.coin),
            "guild": _s(lr.guild_name), "last_stage": _s(lr.last_stage),
            "tickets": tickets,
        }
    else:
        player = (home or {}).get("player") or {}
        snap = {
            "user_key": _s(player.get("userKey")), "mid": _s(player.get("mid")),
            "rsn": _s(player.get("rsn")), "level": _n(player.get("level")),
            "ruby": max(_n(player.get("ruby")), _n(rb_home)),
            "coin": _n(player.get("coin")),
            "guild": "", "last_stage": _s(player.get("lastStageCode")),
            "tickets": tickets,
        }
    return codes, team, snap

def _stage_hero_xml(xml_text: str, filename: str):
    """Persist a raw XML to db as a pending row (no login yet)."""
    parsed = _parse_pref_xml(xml_text)
    if not parsed:
        raise ValueError("ไฟล์ XML ไม่ถูกต้อง (ไม่มี _UDID หรือ LF_AC)")
    os.makedirs(CHECKED_DIR, exist_ok=True)
    orig_fn = os.path.basename((filename or "upload.xml").replace("\\", "/")).strip() or "upload.xml"
    short = re.sub(r"[^A-Za-z0-9_\-]+", "_", os.path.splitext(orig_fn)[0]) or "acct"
    cid = f"chk_{int(time.time()*1000)}_{uuid.uuid4().hex[:6]}"
    name = f"chk_{short[:40]}_{cid[-6:]}"
    xml_path = os.path.join(CHECKED_DIR, f"{name}.xml")
    with open(xml_path, "w", encoding="utf-8") as f:
        f.write(xml_text)
    rec = {
        "id": cid, "name": name, "filename": orig_fn, "out_filename": orig_fn,
        "udid": parsed["udid"], "nation": parsed["nation"],
        "xml_path": xml_path, "saved_at": int(time.time()),
        "codes": [], "team": [], "snapshot": {}, "targets": [],
        "hits": [], "status": "pending",
        "_lf_ac": parsed["LF_AC"],   # held so run can create Account without re-parsing
    }
    db = _checked_db_load(); db[cid] = rec; _checked_db_save(db)
    return rec

def _run_pending_check(cid: str, targets, proxy_bal=None, stop_ev=None, wid: int = 0, jid: str = ""):
    """Process one pending db row: login/revive + enumerate + match. Updates db."""
    db = _checked_db_load(); rec = db.get(cid)
    if not rec: raise ValueError("no such id")
    fn_short = os.path.basename(rec.get("filename") or rec.get("name") or cid)[:22]
    if jid and wid:
        _job_wlog(jid, wid, f"RUN {fn_short}")
    # build & save Account (only if not already present)
    from lgrgs_api.flows.session import Account
    name = rec["name"]
    acc_path = store._path(CHECKED_DIR, name)
    if not os.path.exists(acc_path):
        lf = rec.get("_lf_ac") or ""
        if not lf:
            # re-parse the stored XML
            try:
                with open(rec["xml_path"], encoding="utf-8") as f:
                    parsed = _parse_pref_xml(f.read())
                lf = (parsed or {}).get("LF_AC") or ""
            except Exception: pass
        acc = Account(name=name,
                      cookies={"LF_AC": lf, "guestCookie": lf, "udid": rec["udid"]},
                      device_id=rec["udid"], user_type="GUEST")
        store.save(acc, CHECKED_DIR)

    px = proxy_bal.acquire() if proxy_bal is not None else None
    pool_size = len(proxy_bal) if proxy_bal is not None else 0
    if px is None and proxy_bal is None:
        try:
            _ps, _pk = _resolve_proxy_source()
            if _pk != "none":
                _pool = runner.load_proxy_pool(_ps)
                if _pool:
                    px = _pool[hash(cid) % len(_pool)]
        except Exception:
            px = None
    # Aggressive retry budget on limit/IP-ban/transient errors: keep rotating proxies instead of giving up at 4 tries.
    max_attempts = max(20, min(80, pool_size + 12)) if pool_size > 0 else 6
    try:
        for attempt in range(max_attempts):
            if stop_ev is not None and stop_ev.is_set():
                raise RuntimeError("หยุดโดยผู้ใช้")
            try:
                codes, team, snap = _account_units(
                    name, CHECKED_DIR, proxy=px,
                    xml_path=rec.get("xml_path") or "",
                    nation=rec.get("nation") or "TH",
                )
                if proxy_bal is not None and px:
                    proxy_bal.report_ok(px)
                break
            except Exception as exc:
                is_limit = _is_ipban(exc)
                is_net = _is_transient(exc)
                if attempt < (max_attempts - 1) and (is_limit or is_net):
                    if proxy_bal is not None and pool_size > 0:
                        px = proxy_bal.swap(px, failed=True)
                        if jid and wid:
                            kind_tag = "LIMIT" if is_limit else "NET"
                            _job_wlog(jid, wid, f"🔄 {kind_tag} swap #{attempt+1} ({fn_short[:14]})")
                            _job_log(jid, f"  [W{wid}] 🔄 {fn_short}: ติด {kind_tag} สลับ proxy #{attempt+1}")
                        if is_limit and attempt >= 6:
                            time.sleep(min(2.0, 0.25 * (attempt - 5)))
                        continue
                    if is_limit:
                        if jid and wid:
                            _job_wlog(jid, wid, f"🔄 VPN rotate #{attempt+1}")
                        _rotate_ip(f"hero-check:{name}")
                        time.sleep(1.5)
                        continue
                    if is_net:
                        if jid and wid:
                            _job_wlog(jid, wid, f"🔄 net retry #{attempt+1}")
                        time.sleep(1.0)
                        continue
                _checked_db_update(cid, {
                    "status": "error",
                    "err": str(exc)[:300],
                    "snapshot": {"err": str(exc)[:120]},
                })
                if jid and wid:
                    _job_wlog(jid, wid, f"FAIL {fn_short[:14]}: {str(exc)[:28]}", fail_inc=1)
                raise
    finally:
        if proxy_bal is not None and px:
            proxy_bal.release(px)
    hits = _match_hits(codes, list(targets or []))
    tk_val, rb_val = _checked_tk_rb({"snapshot": snap, "status": "done"})
    out_fn = _format_checked_xml_name(rec.get("filename") or rec.get("name") or "", tk_val, rb_val)
    updated = _checked_db_update(
        cid,
        {"codes": codes, "team": team, "snapshot": snap, "out_filename": out_fn,
         "targets": list(targets or []), "hits": hits, "status": "done"},
        remove_keys=("err",),
    )
    if hits:
        try:
            _write_checked_hit_copy(updated or rec, CHECKED_HIT_DIR)
        except Exception:
            pass
    if jid and wid:
        if hits:
            hc = ",".join(h.get("code") or "" for h in hits[:3])
            _job_wlog(jid, wid, f"★ HIT {fn_short[:12]} 💎{rb_val} 🎫{tk_val} [{hc}]", ok_inc=1, hit_inc=1)
        else:
            _job_wlog(jid, wid, f"OK {fn_short[:14]} 💎{rb_val} 🎫{tk_val} ({len(codes)}u)", ok_inc=1)
    return updated or rec

def _run_hero_check(xml_text: str, filename: str, targets):
    """Parse XML -> make Account -> login/revive+enumerate -> match. Proxy/VPN rotate retry."""
    parsed = _parse_pref_xml(xml_text)
    if not parsed:
        raise ValueError("ไฟล์ XML ไม่ถูกต้อง (ไม่มี _UDID หรือ LF_AC)")
    os.makedirs(CHECKED_DIR, exist_ok=True)
    short = re.sub(r"[^A-Za-z0-9_\-]+", "_", os.path.splitext(os.path.basename(filename or ""))[0]) or "acct"
    cid = f"chk_{int(time.time()*1000)}_{uuid.uuid4().hex[:6]}"
    name = f"chk_{short[:40]}_{cid[-6:]}"
    xml_path = os.path.join(CHECKED_DIR, f"{name}.xml")
    with open(xml_path, "w", encoding="utf-8") as f:
        f.write(xml_text)
    from lgrgs_api.flows.session import Account
    acc = Account(
        name=name,
        cookies={
            "LF_AC": parsed["LF_AC"],
            "guestCookie": parsed["LF_AC"],
            "udid": parsed["udid"],
        },
        device_id=parsed["udid"],
        user_type="GUEST",
    )
    store.save(acc, CHECKED_DIR)
    px_pool = []
    try:
        _ps, _pk = _resolve_proxy_source()
        if _pk != "none":
            px_pool = runner.load_proxy_pool(_ps)
    except Exception:
        px_pool = []
    for attempt in range(4):
        px = px_pool[(attempt + hash(cid)) % len(px_pool)] if px_pool else None
        try:
            codes, team, snap = _account_units(
                name, CHECKED_DIR, proxy=px, xml_path=xml_path, nation=parsed["nation"]
            )
            break
        except Exception as exc:
            if px_pool and attempt < 3 and (_is_ipban(exc) or _is_transient(exc)):
                continue
            if _is_ipban(exc) and attempt < 3:
                _rotate_ip(f"hero-check:{short}")
                continue
            raise
    hits = _match_hits(codes, targets)
    tk_val, rb_val = _checked_tk_rb({"snapshot": snap, "status": "done"})
    out_fn = _format_checked_xml_name(filename or name, tk_val, rb_val)
    rec = {
        "id": cid, "name": name, "filename": filename, "out_filename": out_fn,
        "udid": parsed["udid"], "nation": parsed["nation"],
        "xml_path": xml_path, "saved_at": int(time.time()),
        "codes": codes, "team": team, "snapshot": snap,
        "targets": list(targets or []), "hits": hits, "status": "done",
    }
    db = _checked_db_load(); db[cid] = rec; _checked_db_save(db)
    if hits:
        try:
            _write_checked_hit_copy(rec, CHECKED_HIT_DIR)
        except Exception:
            pass
    return rec

def _purge_stray_chk_accounts():
    """Earlier builds saved hero-check accounts into ACCOUNTS_DIR by mistake,
    flooding the main account list. Move stray ``chk_*.json`` under CHECKED_DIR."""
    if not os.path.isdir(ACCOUNTS_DIR): return 0
    moved = 0
    os.makedirs(CHECKED_DIR, exist_ok=True)
    for entry in list(os.listdir(ACCOUNTS_DIR)):
        if not entry.startswith("chk_") or not entry.endswith(".json"): continue
        src = os.path.join(ACCOUNTS_DIR, entry)
        dst = os.path.join(CHECKED_DIR, entry)
        try:
            if os.path.exists(dst): os.remove(src)
            else: shutil.move(src, dst)
            moved += 1
        except Exception: pass
    return moved

def _stage_hero_xml_many(items, on_step=None) -> tuple[int, int]:
    """Batch-stage ``(xml_text, filename, ext_path, external)`` into CHECKED_DB in one atomic save."""
    os.makedirs(CHECKED_DIR, exist_ok=True)
    db = _checked_db_load()
    existing_paths = {r.get("xml_path") for r in db.values() if isinstance(r, dict) and r.get("external") and r.get("xml_path")}
    now_ts = int(time.time())
    new_recs: dict[str, dict] = {}
    ok_cnt = 0
    fail_cnt = 0
    skip_cnt = 0
    for idx, (xml_text, filename, ext_path, is_ext) in enumerate(items, 1):
        if is_ext and ext_path and ext_path in existing_paths:
            skip_cnt += 1
            if on_step and (idx % 200 == 0):
                on_step(idx, ok_cnt, fail_cnt, skip_cnt, filename)
            continue
        parsed = _parse_pref_xml(xml_text)
        if not parsed:
            fail_cnt += 1
            if on_step and (idx % 200 == 0):
                on_step(idx, ok_cnt, fail_cnt, skip_cnt, filename)
            continue
        short = re.sub(r"[^A-Za-z0-9_\-]+", "_", os.path.splitext(os.path.basename(filename or ""))[0]) or "acct"
        cid = f"chk_{now_ts*1000}_{uuid.uuid4().hex[:6]}"
        name = f"chk_{short[:40]}_{cid[-6:]}"
        if is_ext and ext_path and os.path.isfile(ext_path):
            xml_path = ext_path
            existing_paths.add(ext_path)
        else:
            xml_path = os.path.join(CHECKED_DIR, f"{name}.xml")
            with open(xml_path, "w", encoding="utf-8") as f:
                f.write(xml_text)
            is_ext = False
        orig_fn = os.path.basename((filename or "upload.xml").replace("\\", "/")).strip() or "upload.xml"
        new_recs[cid] = {
            "id": cid, "name": name, "filename": orig_fn, "out_filename": orig_fn,
            "udid": parsed["udid"], "nation": parsed["nation"],
            "xml_path": xml_path, "external": bool(is_ext), "saved_at": now_ts,
            "codes": [], "team": [], "snapshot": {}, "targets": [],
            "hits": [], "status": "pending",
            "_lf_ac": parsed["LF_AC"],
        }
        ok_cnt += 1
        if on_step and (idx % 200 == 0):
            on_step(idx, ok_cnt, fail_cnt, skip_cnt, filename)
    if new_recs:
        db.update(new_recs)
        _checked_db_save(db)
    if on_step:
        on_step(ok_cnt + fail_cnt + skip_cnt, ok_cnt, fail_cnt, skip_cnt, "")
    return ok_cnt, fail_cnt


def _checked_delete(cid: str):
    db = _checked_db_load()
    rec = db.pop(cid, None)
    if not rec: return False
    if not rec.get("external"):
        try:
            if os.path.exists(rec.get("xml_path", "")): os.remove(rec["xml_path"])
        except Exception: pass
    for _d in (CHECKED_DIR, ACCOUNTS_DIR):
        try:
            p = store._path(_d, rec.get("name", ""))
            if os.path.exists(p): os.remove(p)
        except Exception: pass
    _checked_db_save(db)
    return True


# ---------- Login Batch (fast XML/ZIP login + auto-revive + 100k/day worker engine) ----------
LOGIN_LOCK = threading.Lock()
_LOGIN_CACHE: dict | None = None
_LOGIN_CACHE_PATH: str = ""
_LOGIN_DIRTY = 0
_LOGIN_LAST_FLUSH = 0.0
_LOGIN_STOP_EV = threading.Event()
_ACTIVE_LOGIN_JID = [""]
DEFAULT_LOGIN_POPUP_CODES = (8240, 8241, 8242, 8243, 8255, 8256, 8264, 8297)
_TK_RB_PREFIX_RE = re.compile(r"^\d+Tk_\d+Rb_", re.IGNORECASE)


def _swap_api_proxy(cur_api, new_px: str | None, fast_fail: bool = False):
    """Rebuild LgrgsApi on a rotated proxy while keeping rotated cookies, login_result, resource_timestamp, and throttle clock."""
    from lgrgs_api.client.api import LgrgsApi
    saved_cookies = cur_api.dump_cookies()
    saved_lr = cur_api.login_result
    saved_rt = cur_api.resource_timestamp
    saved_last_call = getattr(cur_api, "_last_call", 0.0)
    saved_min_iv = getattr(cur_api, "min_interval", None)
    try:
        cur_api.session.close()
    except Exception:
        pass
    nxt = LgrgsApi(proxy=new_px)
    if fast_fail:
        nxt.retries = 0
        nxt.timeout = (6.0, 12.0)
    if saved_min_iv is not None:
        nxt.min_interval = saved_min_iv
    nxt._last_call = saved_last_call
    if saved_cookies:
        nxt.load_cookies(saved_cookies)
    nxt.login_result = saved_lr
    nxt.resource_timestamp = saved_rt
    return nxt


def _login_write_disk_locked(db: dict) -> None:
    global _LOGIN_DIRTY, _LOGIN_LAST_FLUSH
    os.makedirs(LOGIN_DIR, exist_ok=True)
    tmp = LOGIN_DB + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        if len(db) > 2000:
            json.dump(db, fh, ensure_ascii=False, separators=(",", ":"))
        else:
            json.dump(db, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, LOGIN_DB)
    _LOGIN_DIRTY = 0
    _LOGIN_LAST_FLUSH = time.monotonic()


def _login_load_locked() -> dict:
    global _LOGIN_CACHE, _LOGIN_CACHE_PATH
    if _LOGIN_CACHE is not None and _LOGIN_CACHE_PATH == LOGIN_DB:
        return _LOGIN_CACHE
    try:
        with open(LOGIN_DB, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        _LOGIN_CACHE = data if isinstance(data, dict) else {}
    except Exception:
        _LOGIN_CACHE = {}
    _LOGIN_CACHE_PATH = LOGIN_DB
    return _LOGIN_CACHE


def _login_db_load() -> dict:
    with LOGIN_LOCK:
        return dict(_login_load_locked())


def _login_db_save(db: dict) -> None:
    global _LOGIN_CACHE, _LOGIN_CACHE_PATH
    with LOGIN_LOCK:
        _LOGIN_CACHE = dict(db or {})
        _LOGIN_CACHE_PATH = LOGIN_DB
        _login_write_disk_locked(_LOGIN_CACHE)


def _login_db_update(lid: str, patch: dict, flush: bool = False) -> dict | None:
    global _LOGIN_DIRTY
    with LOGIN_LOCK:
        db = _login_load_locked()
        rec = db.get(lid)
        if not rec:
            return None
        rec.update(patch)
        _LOGIN_DIRTY += 1
        now = time.monotonic()
        if flush or _LOGIN_DIRTY >= 25 or (now - _LOGIN_LAST_FLUSH) >= 1.5:
            _login_write_disk_locked(db)
        return dict(rec)


def _login_db_flush() -> None:
    with LOGIN_LOCK:
        if _LOGIN_CACHE is not None and _LOGIN_CACHE_PATH == LOGIN_DB and _LOGIN_DIRTY > 0:
            _login_write_disk_locked(_LOGIN_CACHE)


def _format_login_xml_name(orig_name: str, tickets: int | None, ruby: int | None,
                           rename: bool = True) -> str:
    """Format output XML filename as ``{Tk}Tk_{Rb}Rb_{orig}.xml`` without stacking
    duplicate ``Tk_Rb_`` prefixes when re-running an already-renamed file.
    """
    base = os.path.basename((orig_name or "account.xml").replace("\\", "/")).strip() or "account.xml"
    if not base.lower().endswith(".xml"):
        base += ".xml"
    if not rename or (tickets is None and ruby is None):
        return base
    clean = _TK_RB_PREFIX_RE.sub("", base)
    tk = max(0, int(tickets or 0))
    rb = max(0, int(ruby or 0))
    return f"{tk}Tk_{rb}Rb_{clean}"


def _login_stage_xml(
    xml_text: str,
    filename: str,
    ext_path: str = "",
    external: bool = False,
    persist: bool = True,
) -> dict:
    parsed = _parse_pref_xml(xml_text)
    if not parsed:
        raise ValueError("ไฟล์ XML ไม่ถูกต้อง (ไม่พบ _DEVICE_UUID_KEY/_UDID หรือ _ENC_LF_AC_KEY/LF_AC)")
    orig = os.path.basename((filename or "upload.xml").replace("\\", "/")).strip() or "upload.xml"
    lid = f"lg_{int(time.time()*1000)}_{uuid.uuid4().hex[:6]}"
    if external and ext_path and os.path.isfile(ext_path):
        xml_path = ext_path
        is_ext = True
    else:
        os.makedirs(LOGIN_DIR, exist_ok=True)
        xml_path = os.path.join(LOGIN_DIR, f"{lid}.xml")
        with open(xml_path, "w", encoding="utf-8") as fh:
            fh.write(xml_text)
        is_ext = False
    rec = {
        "id": lid,
        "filename": orig,
        "out_filename": orig,
        "udid": parsed["udid"],
        "nation": parsed["nation"],
        "xml_path": xml_path,
        "external": is_ext,
        "out_path": "",
        "saved_at": int(time.time()),
        "status": "pending",
        "entered_game": False,
        "revived": False,
        "rsn": "",
        "mid": "",
        "level": 0,
        "ruby": None,
        "tickets": None,
        "tickets_detail": {},
        "popups_ok": 0,
        "sevendays_ok": 0,
        "missions_ok": 0,
        "giftbox_ok": 0,
        "elapsed_ms": 0,
        "error": "",
    }
    if not persist:
        return rec
    with LOGIN_LOCK:
        db = _login_load_locked()
        db[lid] = rec
        _login_write_disk_locked(db)
    return rec


def _login_extract_zip(raw_bytes: bytes, _depth: int = 0) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    if _depth > 5:
        return out
    with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            fn = info.filename.replace("\\", "/")
            if "/__MACOSX/" in f"/{fn}" or os.path.basename(fn).startswith("._"):
                continue
            low = fn.lower()
            if low.endswith(".zip"):
                try:
                    out.extend(_login_extract_zip(zf.read(info), _depth + 1))
                except Exception:
                    continue
            elif low.endswith(".xml"):
                try:
                    text = zf.read(info).decode("utf-8", errors="replace")
                except Exception:
                    continue
                out.append((os.path.basename(fn), text))
    return out


def _iter_xmls_from_path(raw_path: str):
    """Yield ``(xml_text, filename, ext_path, is_external)`` recursively across folders/symlinks/nested zips."""
    from urllib.parse import unquote
    parts = [p.strip().strip('"').strip("'") for p in re.split(r"[\r\n;]+", str(raw_path or "")) if p.strip()]
    resolved: list[str] = []
    for p in parts:
        if p.lower().startswith("file:///"):
            p = unquote(p[8:]).replace("/", os.sep)
        if not p or not os.path.exists(p):
            raise FileNotFoundError(f"ไม่พบ Path: {p}")
        resolved.append(p)
    if not resolved:
        raise FileNotFoundError("กรุณาระบุ Path โฟลเดอร์หรือไฟล์ .zip / .xml")

    seen_dirs: set[str] = set()
    for fp in resolved:
        if os.path.isdir(fp):
            for dp, dns, fns in os.walk(fp, followlinks=True):
                real_dp = os.path.realpath(dp)
                if real_dp in seen_dirs:
                    dns[:] = []
                    continue
                seen_dirs.add(real_dp)
                dns[:] = sorted(d for d in dns if d not in ("__MACOSX", ".git"))
                for fn in sorted(fns):
                    if fn.startswith("._"):
                        continue
                    full = os.path.join(dp, fn)
                    low = fn.lower()
                    if low.endswith(".xml"):
                        try:
                            txt = open(full, "r", encoding="utf-8", errors="replace").read()
                            yield (txt, fn, full, True)
                        except Exception:
                            pass
                    elif low.endswith(".zip"):
                        try:
                            for zfn, ztxt in _login_extract_zip(open(full, "rb").read()):
                                yield (ztxt, zfn, "", False)
                        except Exception:
                            pass
        elif fp.lower().endswith(".zip"):
            for zfn, ztxt in _login_extract_zip(open(fp, "rb").read()):
                yield (ztxt, zfn, "", False)
        elif fp.lower().endswith(".xml"):
            yield (open(fp, "r", encoding="utf-8", errors="replace").read(), os.path.basename(fp), fp, True)


def _collect_xmls_from_path(raw_path: str) -> list[tuple[str, str, str, bool]]:
    """Recursively drill through folders (following symlinks) and nested .zip files."""
    return list(_iter_xmls_from_path(raw_path))


def _pick_folder_dialog(initial_dir: str = "") -> str:
    """Open native OS directory chooser on Windows/desktop and return selected path or ''."""
    try:
        import tkinter as tk
        from tkinter import filedialog
    except Exception as exc:
        raise RuntimeError(f"ไม่รองรับหน้าต่างเลือกโฟลเดอร์ ({exc})")
    root = tk.Tk()
    try:
        root.withdraw()
        try:
            root.attributes("-topmost", True)
        except Exception:
            pass
        kw = {"title": "เลือกโฟลเดอร์ .xml / .zip (เจาะทะลุทุกโฟลเดอร์ย่อย)"}
        if initial_dir and os.path.isdir(initial_dir):
            kw["initialdir"] = initial_dir
        chosen = filedialog.askdirectory(**kw)
        return str(chosen or "").replace("/", os.sep).strip()
    finally:
        try:
            root.destroy()
        except Exception:
            pass


def _stage_json_batch(items: list[tuple[str, str, str, bool]], stage_fn, db_path: str, lock) -> tuple[int, int]:
    """Batch-stage many XML items into a JSON-dict DB in a single atomic write."""
    new_recs: dict[str, dict] = {}
    ok_n, fail_n = 0, 0
    for xml_text, filename, _, _ in items:
        try:
            rec = stage_fn(xml_text, filename, persist=False)
            new_recs[rec["id"]] = rec
            ok_n += 1
        except Exception:
            fail_n += 1
    if new_recs:
        with lock:
            try:
                with open(db_path, "r", encoding="utf-8") as fh:
                    db = json.load(fh)
                if not isinstance(db, dict):
                    db = {}
            except Exception:
                db = {}
            db.update(new_recs)
            os.makedirs(os.path.dirname(db_path), exist_ok=True)
            tmp = db_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                if len(db) > 2000:
                    json.dump(db, fh, ensure_ascii=False, separators=(",", ":"))
                else:
                    json.dump(db, fh, ensure_ascii=False, indent=2)
            os.replace(tmp, db_path)
    return ok_n, fail_n


_IMPORT_LOCKS: dict[str, threading.Lock] = {}
_IMPORT_LOCKS_GUARD = threading.Lock()
_IMPORT_PROG: dict[str, dict] = {}


def _import_lock_for(kind: str) -> threading.Lock:
    with _IMPORT_LOCKS_GUARD:
        lk = _IMPORT_LOCKS.get(kind)
        if lk is None:
            lk = threading.Lock()
            _IMPORT_LOCKS[kind] = lk
        return lk


def _import_path_for_kind(kind: str, raw_path: str) -> tuple[int, int]:
    """Drill into ``raw_path`` and batch-stage all XMLs for the requested tab queue."""
    lk = _import_lock_for(kind)
    if not lk.acquire(blocking=False):
        raise RuntimeError("กำลังนำเข้าไฟล์อยู่แล้ว กรุณารอสักครู่...")
    t0 = time.time()
    _IMPORT_PROG[kind] = {"active": True, "phase": "scanning", "scanned": 0, "added": 0, "failed": 0, "skipped": 0, "started_at": t0}

    def _upd(scanned: int, added: int, failed: int, skipped: int, cur: str = "", phase: str = "scanning"):
        _IMPORT_PROG[kind] = {
            "active": True, "phase": phase, "scanned": scanned, "added": added,
            "failed": failed, "skipped": skipped, "file": cur, "started_at": t0,
        }

    try:
        if kind == "check":
            ok_n, fail_n = _stage_hero_xml_many(_iter_xmls_from_path(raw_path), on_step=_upd)
            prev = _IMPORT_PROG.get(kind) or {}
            _IMPORT_PROG[kind] = {"active": False, "phase": "done", "scanned": prev.get("scanned", ok_n + fail_n), "added": ok_n, "failed": fail_n, "skipped": prev.get("skipped", 0), "started_at": t0}
            return ok_n, fail_n
        if kind in ("xml_gacha", "login_batch"):
            is_xg = (kind == "xml_gacha")
            db_lock = XML_GACHA_LOCK if is_xg else LOGIN_LOCK
            load_fn = _xg_load_locked if is_xg else _login_load_locked
            write_fn = _xg_write_disk_locked if is_xg else _login_write_disk_locked
            stage_fn = _xg_stage_xml if is_xg else _login_stage_xml
            with db_lock:
                cur_db = load_fn()
                existing_paths = {
                    r.get("xml_path") for r in cur_db.values()
                    if isinstance(r, dict) and r.get("external") and r.get("xml_path")
                }
            new_recs: dict[str, dict] = {}
            ok_n, fail_n, dup_n, scanned = 0, 0, 0, 0
            for xml_text, filename, ext_path, is_ext in _iter_xmls_from_path(raw_path):
                scanned += 1
                if is_ext and ext_path and ext_path in existing_paths:
                    dup_n += 1
                else:
                    try:
                        rec = stage_fn(xml_text, filename, ext_path=ext_path, external=is_ext, persist=False)
                        new_recs[rec["id"]] = rec
                        if is_ext and ext_path:
                            existing_paths.add(ext_path)
                        ok_n += 1
                    except Exception:
                        fail_n += 1
                if scanned % 200 == 0:
                    _upd(scanned, ok_n, fail_n, dup_n, filename)
            if new_recs:
                _upd(scanned, ok_n, fail_n, dup_n, "", phase="saving")
                with db_lock:
                    db = load_fn()
                    db.update(new_recs)
                    write_fn(db)
            _IMPORT_PROG[kind] = {"active": False, "phase": "done", "scanned": scanned, "added": ok_n, "failed": fail_n, "skipped": dup_n, "started_at": t0}
            return ok_n, fail_n

        items = _collect_xmls_from_path(raw_path)
        _upd(len(items), 0, 0, 0, "", phase="saving")
        if kind == "farm":
            new_recs: dict[str, dict] = {}
            ok_n, fail_n = 0, 0
            for idx, (xml_text, filename, _, _) in enumerate(items, 1):
                try:
                    rec = _farm_stage_xml(xml_text, filename, persist=False)
                    new_recs[rec["id"]] = rec
                    ok_n += 1
                except Exception:
                    fail_n += 1
                if idx % 200 == 0:
                    _upd(idx, ok_n, fail_n, 0, filename, phase="saving")
            if new_recs:
                with FARM_LOCK:
                    db = _farm_load_locked()
                    db.update(new_recs)
                    _farm_write_disk_locked(db)
            _IMPORT_PROG[kind] = {"active": False, "phase": "done", "scanned": len(items), "added": ok_n, "failed": fail_n, "skipped": 0, "started_at": t0}
            return ok_n, fail_n
        table = {
            "pvp": (_pvp_stage_xml, PVP_DB, PVP_LOCK),
            "revive": (_rv_stage_xml, REVIVE_DB, REVIVE_LOCK),
            "team_show": (_team_stage_xml, TEAM_DB, TEAM_LOCK),
            "frog_sell": (_fs_stage_xml, FROG_DB, FROG_LOCK),
        }
        if kind not in table:
            raise ValueError(f"unknown queue kind: {kind}")
        st_fn, db_p, lk_db = table[kind]
        ok_n, fail_n = _stage_json_batch(items, st_fn, db_p, lk_db)
        _IMPORT_PROG[kind] = {"active": False, "phase": "done", "scanned": len(items), "added": ok_n, "failed": fail_n, "skipped": 0, "started_at": t0}
        return ok_n, fail_n
    except Exception as exc:
        _IMPORT_PROG[kind] = {"active": False, "phase": "error", "error": str(exc)[:200], "started_at": t0}
        raise
    finally:
        lk.release()


def _find_tuto_classic_banner(overview_rows, chain, targets):
    """Return the starter 4-Ruby CLASSIC gacha banner (``grp_gacha_tuto_12.4`` idx=1).

    Pulled once per guest (4 Rubies, no tickets) when ``tuto_classic`` is enabled
    so newly rerolled guests match manual ADB rerolls. Returns ``None`` if the
    caller's chain already includes that banner.
    """
    existing = {(str(b.get("group") or ""), int(b.get("index") or 1)) for b in (chain or [])}
    picked = None
    for row in overview_rows or []:
        grp = str(row.get("group") or "")
        gid = str(row.get("gacha_id") or "")
        idx = int(row.get("index") or 1)
        disp = str(row.get("display") or "").upper()
        ruby = int(row.get("ruby") or 0)
        if not grp or not gid or idx != 1:
            continue
        if grp == "grp_gacha_tuto_12.4" or ("tuto" in grp.lower() and disp == "CLASSIC" and ruby == 4):
            picked = (grp, gid, idx, ruby or 4)
            break
    if picked is None:
        picked = ("grp_gacha_tuto_12.4", "gacha_grp_tuto_12.4", 1, 4)
    grp, gid, idx, ruby = picked
    if (grp, idx) in existing:
        return None
    return {
        "group": grp,
        "gacha": gid,
        "index": idx,
        "targets": targets,
        "pay": "ruby",
        "per_cap": 1,
        "min_ruby": ruby,
        "auto": True,
        "role_label": f"Classic เริ่มต้น ({ruby} ruby)",
    }


def _extract_ruby_balance(home_payload: dict | None) -> int | None:
    if not isinstance(home_payload, dict):
        return None
    rb = home_payload.get("rubyBalance")
    if isinstance(rb, dict):
        for k in ("total", "amount", "free"):
            if rb.get(k) is not None:
                try:
                    return int(rb[k])
                except Exception:
                    pass
    elif isinstance(rb, (int, float)):
        return int(rb)
    player = home_payload.get("player")
    if isinstance(player, dict) and player.get("ruby") is not None:
        try:
            return int(player["ruby"])
        except Exception:
            pass
    return None


def _collect_claimable_missions(obj) -> list[str]:
    """Walk /mission/list/new/ payload and return missionNo values that are
    completed and not yet claimed.
    """
    nos: list[str] = []
    seen = set()

    def _walk(x):
        if isinstance(x, list):
            for it in x:
                _walk(it)
        elif isinstance(x, dict):
            mno = x.get("missionNo") or x.get("missionId")
            comp = x.get("missionComplete") or x.get("complete") or x.get("isComplete") or x.get("canReceive")
            recv = x.get("receiveReward") or x.get("received") or x.get("isReceived") or x.get("rewardReceived")
            if mno is not None and comp and not recv:
                s = str(mno).strip()
                if s and s not in seen:
                    seen.add(s)
                    nos.append(s)
            for v in x.values():
                if isinstance(v, (dict, list)):
                    _walk(v)

    _walk(obj)
    return nos


def _login_run_one(lid: str, opts: dict, proxy_fn=None, proxy_bal=None,
                   jid: str = "", stop_ev: threading.Event | None = None, wid: int = 0,
                   sticky_px: list | None = None) -> dict:
    """Log into one staged XML account, auto-revive expired 401 sessions (Trident + cc/guestCookie),
    fire popup rewards, optionally claim 7-day / missions / giftbox, and persist refreshed XML.
    """
    from lgrgs_api.client.api import LgrgsApi, ApiError

    t0 = time.time()
    db = _login_db_load()
    rec = db.get(lid)
    if not rec:
        raise ValueError("no such login record")

    xml_path = rec.get("out_path") if (rec.get("out_path") and os.path.isfile(rec.get("out_path") or "")) else (rec.get("xml_path") or "")
    if not os.path.isfile(xml_path):
        xml_path = rec.get("xml_path") or ""
    if not os.path.isfile(xml_path):
        raise FileNotFoundError("ไม่พบไฟล์ XML ต้นฉบับ")
    with open(xml_path, "r", encoding="utf-8", errors="replace") as fh:
        parsed = _parse_pref_xml(fh.read())
    if not parsed:
        raise ValueError("อ่าน _UDID / LF_AC จากไฟล์ XML ไม่ได้")

    lf = parsed["LF_AC"]
    udid = parsed["udid"]
    nation = parsed.get("nation") or "TH"
    orig_fn = rec.get("filename") or "account.xml"

    claim_popup = bool(opts.get("claim_popup", True))
    auto_popups = bool(opts.get("auto_popups", True))
    auto_revive = bool(opts.get("auto_revive", True))
    claim_7day = bool(opts.get("claim_7day", False))
    claim_missions = bool(opts.get("claim_missions", False))
    claim_giftbox = bool(opts.get("claim_giftbox", False))
    check_balance = bool(opts.get("check_balance", True))
    raw_codes = opts.get("popup_codes") or []
    extra_codes: list[int] = []
    for c in raw_codes:
        try:
            ci = int(str(c).strip())
            if ci > 0 and ci not in extra_codes:
                extra_codes.append(ci)
        except Exception:
            pass

    def _wline(line: str):
        if jid and wid:
            _job_wlog(jid, wid, line)

    max_px_swaps = max(25, min(80, len(proxy_bal) + 10)) if proxy_bal else 12

    def _is_acct_429(exc) -> bool:
        if isinstance(exc, ApiError) and str(exc.code) == "429":
            return True
        s = str(exc).lower()
        return ("errorcode=429" in s) or ("http 429" in s) or ("too many requests" in s)

    def _short_err_tag(exc) -> str:
        if isinstance(exc, ApiError):
            return f"err{exc.code}"
        s = str(exc).lower()
        if "403" in s: return "403"
        if "429" in s: return "429"
        if "407" in s: return "407"
        if "timeout" in s or "timed out" in s: return "timeout"
        if "502" in s or "503" in s or "504" in s: return "5xx"
        return "net"

    def _exec_once(px_ref: list) -> dict:
        api = LgrgsApi(proxy=px_ref[0])
        # Keep >= 0.35s per-account throttle so sequential calls (/home/raw -> /home -> /attendance -> /popup)
        # look natural and don't trip LINE's per-account errorCode=429 / anti-abuse rate-limiter!
        api.min_interval = max(float(getattr(api, "min_interval", 0.35) or 0.35), 0.35)
        if proxy_bal:
            api.retries = 0
            api.timeout = (6.0, 12.0)
        api.load_cookies({"LF_AC": lf, "guestCookie": lf, "udid": udid})
        api_box = [api]
        swaps = [0]
        revived_flag = False
        refreshed_lf = ""

        def _call_px(fn):
            rl_hits = 0
            seen_403_ips = set()
            pace_gap = 0.35 if (not proxy_bal or len(proxy_bal) <= 5) else 0.15
            while True:
                if stop_ev and stop_ev.is_set():
                    raise RuntimeError("หยุดงานโดยผู้ใช้")
                try:
                    _ip_pace(px_ref[0], pace_gap)
                    return fn(api_box[0], px_ref[0])
                except Exception as exc:
                    # 1) Account-level 429 rate limit: back off first WITHOUT poisoning healthy proxies!
                    if _is_acct_429(exc):
                        rl_hits += 1
                        if rl_hits <= 2:
                            wait_s = 1.0 * rl_hits
                            _wline(f"⏳ 429 พัก {wait_s:.1f}s (#{rl_hits})")
                            time.sleep(wait_s)
                            continue
                        if rl_hits > 6:
                            raise
                        time.sleep(1.2)
                    # 2) JSON ApiError(403): only mark account banned if 3 DISTINCT IPs all return 403.
                    elif isinstance(exc, ApiError) and str(exc.code) == "403":
                        seen_403_ips.add(px_ref[0] or f"direct:{len(seen_403_ips)}")
                        if proxy_bal and len(proxy_bal) >= 3 and len(seen_403_ips) >= 3:
                            raise RuntimeError(f"403: บัญชีถูกแบน/จำกัดสิทธิ์ ({str(exc)[:100]})") from exc
                    elif not (_is_ipban(exc) or (proxy_bal and _is_transient(exc)) or (proxy_fn and _is_transient(exc))):
                        raise
                    swaps[0] += 1
                    if swaps[0] > max_px_swaps:
                        raise
                    tag = _short_err_tag(exc)
                    if proxy_bal:
                        # Quarantine 403/451 IPs (90s for WAF HTTP 403, 45s for API 403) so workers move to clean IPs.
                        is_http_waf_403 = (not isinstance(exc, ApiError)) and ("403" in tag or "451" in tag)
                        ban_cd = 90.0 if is_http_waf_403 else (45.0 if "403" in tag else None)
                        px_ref[0] = proxy_bal.swap(px_ref[0], failed=True, cooldown_sec=ban_cd)
                        if sticky_px is not None:
                            sticky_px[0] = px_ref[0]
                            sticky_px[1] = 0
                        api_box[0] = _swap_api_proxy(api_box[0], px_ref[0], fast_fail=True)
                        if swaps[0] <= 3 or swaps[0] % 10 == 0:
                            _wline(f"🔄 {tag} -> สลับ IP (#{swaps[0]})")
                        continue
                    if proxy_fn:
                        px_ref[0] = proxy_fn()
                        api_box[0] = _swap_api_proxy(api_box[0], px_ref[0], fast_fail=True)
                        continue
                    if _is_ipban(exc):
                        _wline("🔄 403/429 -> พัก & สลับ IP")
                        rotated = _rotate_ip(f"login-batch:{lid}")
                        if not rotated:
                            time.sleep(3.0)
                    else:
                        time.sleep(1.5)
                    continue

        _wline(f"▶ {orig_fn[:18]}")
        def _make_home_ep():
            return f"/home/raw?isFirst=true&Timestamp={int(time.time() * 1000)}&marketLocale={nation}"

        home_raw = None
        try:
            home_raw = _call_px(lambda a, _: a.call("GET", _make_home_ep()))
        except ApiError as exc:
            if str(exc.code) != "401":
                raise
            # 1) Try /login rotation with existing cookie
            try:
                _call_px(lambda a, _: a.login())
                _c = api_box[0].dump_cookies().get("LF_AC") or ""
                if _c and _c != lf:
                    refreshed_lf = _c
                    revived_flag = True
                home_raw = _call_px(lambda a, _: a.call("GET", _make_home_ep()))
            except ApiError as exc2:
                if str(exc2.code) != "401":
                    raise
                if not auto_revive:
                    raise RuntimeError("401: LF_AC หมดอายุ (ปิดชุบชีวิตอัตโนมัติไว้)")
                _wline(f"♻ ชุบ 401 {orig_fn[:16]}...")
                _rev = _call_px(lambda a, px: _revive_guest_session(
                    a, udid, nation=nation, proxy=px, xml_path="", orig_lf=lf
                ))
                if not _rev:
                    raise RuntimeError("401: กู้ไม่ได้ทั้ง Trident check/GUEST และ cc+guestCookie (บัญชีอาจถูกขาย/ลบ)")
                refreshed_lf = _rev
                revived_flag = True
                # Preserve cc if _revive_guest_session loaded it; never let stale cookies linger.
                _rev_cc = api_box[0].dump_cookies().get("cc") or ""
                try:
                    api_box[0].session.cookies.clear()
                except Exception:
                    pass
                _ck_rev = {"LF_AC": _rev, "guestCookie": _rev, "udid": udid}
                if _rev_cc:
                    _ck_rev["cc"] = _rev_cc
                api_box[0].load_cookies(_ck_rev)
                try:
                    home_raw = _call_px(lambda a, _: a.call("GET", _make_home_ep()))
                except ApiError as exc3:
                    if str(exc3.code) == "401":
                        try:
                            home_raw = _call_px(lambda a, _: a.call("GET", "/home"))
                        except ApiError as exc4:
                            if str(exc4.code) == "401":
                                raise RuntimeError(
                                    "401: ชุบแล้วเข้าเกมไม่ได้ (บัญชีอาจถูกแบน / ย้ายเครื่อง / ขายแล้ว)"
                                ) from exc4
                            raise
                    else:
                        raise

        if not isinstance(home_raw, dict):
            raise RuntimeError("เซิร์ฟเวอร์ไม่ส่งข้อมูลหน้าหลัก (/home/raw)")
        player = home_raw.get("player") or {}
        rsn = str(player.get("rsn") or "").strip()
        mid = str(player.get("mid") or "").strip()
        uid = str(player.get("uid") or "").strip()
        user_key = str(player.get("userKey") or "").strip()
        level = int(player.get("level") or 0)
        if not (rsn or mid or user_key or uid):
            raise RuntimeError("เข้าเกมไม่สำเร็จ (ไม่พบข้อมูลผู้เล่นใน /home/raw)")

        # Capture any rotated LF_AC
        _cur_lf = api_box[0].dump_cookies().get("LF_AC") or ""
        if _cur_lf and _cur_lf != lf:
            refreshed_lf = _cur_lf

        # Confirm full lobby entry + daily login attendance trigger
        home_lobby = None
        try:
            home_lobby = _call_px(lambda a, _: a.call("GET", "/home"))
        except ApiError as e_hl:
            if str(e_hl.code) == "401":
                try:
                    _call_px(lambda a, _: a.login())
                    _c2 = api_box[0].dump_cookies().get("LF_AC") or ""
                    if _c2 and _c2 != lf:
                        refreshed_lf = _c2
                        revived_flag = True
                    home_lobby = _call_px(lambda a, _: a.call("GET", "/home"))
                except ApiError as e_hl2:
                    if str(e_hl2.code) == "401":
                        # /home/raw already succeeded with valid player data; continue using home_raw.
                        home_lobby = home_raw
                    else:
                        raise
            else:
                raise
        if isinstance(home_lobby, dict):
            p2 = home_lobby.get("player") or {}
            rsn = rsn or str(p2.get("rsn") or "").strip()
            mid = mid or str(p2.get("mid") or "").strip()
            uid = uid or str(p2.get("uid") or "").strip()
            user_key = user_key or str(p2.get("userKey") or "").strip()
            level = int(p2.get("level") or level or 0)

        # Seed uid header BEFORE any write endpoints (popup / 7day / missions / giftbox)
        if api_box[0].login_result is None and (uid or user_key or mid or rsn):
            import types as _t
            api_box[0].login_result = _t.SimpleNamespace(
                uid=uid or user_key or mid or rsn,
                mid=mid,
                rsn=rsn,
                level=level,
            )

        try:
            _call_px(lambda a, _: a.call("GET", "/attendance/cbu"))
        except ApiError:
            pass
        except Exception as _ae:
            if _is_ipban(_ae):
                raise

        ruby = _extract_ruby_balance(home_lobby)
        if ruby is None:
            ruby = _extract_ruby_balance(home_raw)

        # Step 2: Popup rewards
        auto_codes, has_pop_field = runner.extract_rewardable_popup_codes(home_raw)
        if auto_codes:
            runner.record_live_popup_codes(auto_codes)

        codes_to_claim: list[int] = []
        if claim_popup:
            if auto_popups:
                if has_pop_field:
                    codes_to_claim = list(auto_codes)
                else:
                    codes_to_claim = runner.get_cached_popup_codes(include_fallback=True)
                for c in extra_codes:
                    if c not in codes_to_claim:
                        codes_to_claim.append(c)
            else:
                codes_to_claim = list(extra_codes) if extra_codes else runner.get_cached_popup_codes(include_fallback=True)

        popups_claimed: list[int] = []
        if claim_popup:
            for code in codes_to_claim:
                try:
                    _call_px(lambda a, _, _c=code: a.popup_reward(_c))
                    popups_claimed.append(code)
                except ApiError:
                    pass
        popups_ok = len(popups_claimed)

        # Step 3: Optional 7-day rewards
        sevendays_ok = 0
        if claim_7day:
            try:
                raw_sd = _call_px(lambda a, _: a.sevendays_list())
                events = raw_sd if isinstance(raw_sd, list) else ([raw_sd] if isinstance(raw_sd, dict) else [])
                for ev in events:
                    if not isinstance(ev, dict):
                        continue
                    seq = int(ev.get("seq") or 0)
                    if seq <= 0:
                        continue
                    for att in (ev.get("playerAttendanceMissions") or []):
                        if not isinstance(att, dict):
                            continue
                        if att.get("receiveReward") or not att.get("missionComplete"):
                            continue
                        day_no = int(att.get("missionCondition") or 0)
                        if day_no > 0:
                            try:
                                _call_px(lambda a, _, _s=seq, _d=day_no: a.sevendays_claim_attendance(_s, _d))
                                sevendays_ok += 1
                            except ApiError:
                                pass
                    for daily in (ev.get("playerDailyMissions") or []):
                        if not isinstance(daily, dict):
                            continue
                        mday = int(daily.get("day") or 0)
                        for det in (daily.get("detail") or []):
                            if not isinstance(det, dict):
                                continue
                            if det.get("receiveReward") or not det.get("missionComplete"):
                                continue
                            mtype = str(det.get("missionType") or "")
                            sn = str(det.get("missionObject") or "0")
                            if mtype:
                                try:
                                    _call_px(lambda a, _, _s=seq, _md=mday, _mt=mtype, _sn=sn: a.sevendays_claim_daily(_s, _md, _mt, _sn))
                                    sevendays_ok += 1
                                except ApiError:
                                    pass
                    if ev.get("finalMissionComplete") and not ev.get("receiveFinalReward"):
                        try:
                            _call_px(lambda a, _, _s=seq: a.sevendays_claim_final(_s))
                            sevendays_ok += 1
                        except ApiError:
                            pass
            except ApiError:
                pass

        # Step 4: Optional Missions
        missions_ok = 0
        if claim_missions:
            try:
                ml = _call_px(lambda a, _: a.mission_list())
                for mno in _collect_claimable_missions(ml):
                    try:
                        _call_px(lambda a, _, _m=mno: a.mission_receive(_m))
                        missions_ok += 1
                    except ApiError:
                        pass
            except ApiError:
                pass

        # Step 5: Optional Giftbox receive all
        giftbox_ok = 0
        if claim_giftbox:
            for box in ("gift", "friendship"):
                try:
                    res = _call_px(lambda a, _, _b=box: a.giftbox_receive_all(_b))
                    giftbox_ok += len((res or {}).get("received") or {})
                except ApiError:
                    pass
            if giftbox_ok > 0 and check_balance:
                try:
                    h_after = _call_px(lambda a, _: a.call("GET", "/home"))
                    rb2 = _extract_ruby_balance(h_after)
                    if rb2 is not None:
                        ruby = rb2
                except ApiError:
                    pass

        # Step 6: Optional Ticket balance check
        tickets_total = None
        tickets_detail = {}
        if check_balance:
            try:
                item = _call_px(lambda a, _: a.player_item(pGacha=True, clsGacha=True, etGacha=True))
                ev_codes = _get_active_event_ticket_codes(api_box[0])
                tickets_detail = runner._ticket_totals(item, active_event_codes=ev_codes or None) or {}
                tickets_total = sum(int(tickets_detail.get(k) or 0) for k in ("premium", "classic", "event"))
            except ApiError:
                pass

        # Persist revived / rotated LF_AC cleanly without corrupting external source folders
        _end_lf = api_box[0].dump_cookies().get("LF_AC") or refreshed_lf or ""
        out_path = rec.get("out_path") or ""
        if _end_lf and _end_lf != lf:
            revived_flag = True
            try:
                from lgrgs_api.client import guest as _guest
                new_bytes = _guest.build_pref_xml(udid, _end_lf, nation_code=nation).encode("utf-8")
                target_fp = rec.get("xml_path") if not rec.get("external") else os.path.join(LOGIN_DIR, f"{lid}.xml")
                os.makedirs(os.path.dirname(target_fp), exist_ok=True)
                tmp_fp = target_fp + ".tmp"
                with open(tmp_fp, "wb") as _fw:
                    _fw.write(new_bytes)
                os.replace(tmp_fp, target_fp)
                out_path = target_fp
            except Exception:
                pass

        out_fn = _format_login_xml_name(
            orig_fn,
            tickets_total,
            ruby,
            rename=check_balance,
        )
        try:
            api_box[0].session.close()
        except Exception:
            pass
        _wline(f"{'♻ ' if revived_flag else ''}OK {rsn or orig_fn[:14]} 🎫{tickets_total if tickets_total is not None else '-'} 💎{ruby if ruby is not None else '-'}")
        return {
            "status": "done",
            "entered_game": True,
            "revived": bool(revived_flag),
            "rsn": rsn,
            "mid": mid,
            "level": level,
            "ruby": ruby,
            "tickets": tickets_total,
            "tickets_detail": tickets_detail,
            "popups_ok": popups_ok,
            "popups_found": codes_to_claim,
            "popups_claimed": popups_claimed,
            "sevendays_ok": sevendays_ok,
            "missions_ok": missions_ok,
            "giftbox_ok": giftbox_ok,
            "out_path": out_path,
            "out_filename": out_fn,
            "elapsed_ms": int((time.time() - t0) * 1000),
            "last_run_at": int(time.time()),
            "error": "",
        }

    # Fresh IP per account (1 IP = 1 account): rotate to a different healthy IP on every new account
    # so LINE's per-IP WAF/ban detector never sees multiple accounts stacked on the same IP!
    _owns_px = True
    if proxy_bal and sticky_px is not None:
        _owns_px = False
        _prev_px = sticky_px[0]
        if _prev_px is not None:
            proxy_bal.release(_prev_px)
        sticky_px[0] = proxy_bal.acquire(exclude=_prev_px)
        sticky_px[1] = 0
        px_ref = [sticky_px[0]]
    else:
        px_ref = [proxy_bal.acquire() if proxy_bal else (proxy_fn() if proxy_fn else None)]
    last_exc = None
    outer_tries = max(16, min(60, len(proxy_bal) + 8)) if proxy_bal else 6
    try:
        for attempt in range(outer_tries):
            if stop_ev and stop_ev.is_set():
                raise RuntimeError("หยุดงานโดยผู้ใช้")
            try:
                patch = _exec_once(px_ref)
                if proxy_bal and px_ref[0]:
                    proxy_bal.report_ok(px_ref[0])
                    if sticky_px is not None:
                        sticky_px[0] = px_ref[0]
                        sticky_px[1] = int(sticky_px[1]) + 1
                return _login_db_update(lid, patch) or {**rec, **patch}
            except Exception as exc:
                last_exc = exc
                if (attempt < (outer_tries - 1)
                        and ("บัญชีถูกแบน" not in str(exc))
                        and (_is_ipban(exc) or _is_transient(exc))):
                    if proxy_bal:
                        _ocd = 300.0 if _is_ipban(exc) else None
                        px_ref[0] = proxy_bal.swap(px_ref[0], failed=True, cooldown_sec=_ocd)
                        if sticky_px is not None:
                            sticky_px[0] = px_ref[0]
                            sticky_px[1] = 0
                        _wline(f"🔄 retry swap IP ({attempt + 1})")
                    elif proxy_fn:
                        px_ref[0] = proxy_fn()
                    elif _is_ipban(exc):
                        _rotate_ip(f"login-batch:{lid}")
                    else:
                        time.sleep(1.5)
                    continue
                break

        err_msg = str(last_exc or "unknown error")[:240]
        _wline(f"FAIL {_short_err_tag(last_exc) if last_exc else 'err'} {orig_fn[:12]}: {err_msg[:22]}")
        fail_patch = {
            "status": "error",
            "entered_game": False,
            "elapsed_ms": int((time.time() - t0) * 1000),
            "last_run_at": int(time.time()),
            "error": err_msg,
        }
        _login_db_update(lid, fail_patch)
        raise RuntimeError(err_msg)
    finally:
        if _owns_px and proxy_bal and px_ref[0]:
            proxy_bal.release(px_ref[0])


# ---------- Showcase Team (จัดทีมโชว์ — Team 1 center-out layout) ----------
TEAM_LOCK = threading.Lock()
_SHOWCASE_SLOT_ORDER = (2, 1, 3, 0, 4)  # 1st=center(2), then 1, 3, 0, 4


def _team_db_load() -> dict:
    with TEAM_LOCK:
        try:
            with open(TEAM_DB, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}


def _team_db_save(db: dict) -> None:
    with TEAM_LOCK:
        os.makedirs(TEAM_DIR, exist_ok=True)
        tmp = TEAM_DB + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(db, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, TEAM_DB)


def _team_db_update(tid: str, patch: dict) -> dict | None:
    with TEAM_LOCK:
        try:
            with open(TEAM_DB, "r", encoding="utf-8") as fh:
                db = json.load(fh)
            if not isinstance(db, dict):
                db = {}
        except Exception:
            db = {}
        rec = db.get(tid)
        if not rec:
            return None
        rec.update(patch)
        db[tid] = rec
        os.makedirs(TEAM_DIR, exist_ok=True)
        tmp = TEAM_DB + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(db, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, TEAM_DB)
        return dict(rec)


def _team_stage_xml(xml_text: str, filename: str, persist: bool = True) -> dict:
    parsed = _parse_pref_xml(xml_text)
    if not parsed:
        raise ValueError("ไฟล์ XML ไม่ถูกต้อง (ไม่พบ _DEVICE_UUID_KEY/_UDID หรือ _ENC_LF_AC_KEY/LF_AC)")
    os.makedirs(TEAM_DIR, exist_ok=True)
    orig = os.path.basename((filename or "upload.xml").replace("\\", "/")).strip() or "upload.xml"
    tid = f"tm_{int(time.time()*1000)}_{uuid.uuid4().hex[:6]}"
    xml_path = os.path.join(TEAM_DIR, f"{tid}.xml")
    with open(xml_path, "w", encoding="utf-8") as fh:
        fh.write(xml_text)
    rec = {
        "id": tid,
        "filename": orig,
        "udid": parsed["udid"],
        "nation": parsed["nation"],
        "xml_path": xml_path,
        "saved_at": int(time.time()),
        "status": "pending",
        "rsn": "",
        "level": 0,
        "placed": [],
        "skipped_targets": [],
        "elapsed_ms": 0,
        "error": "",
    }
    if not persist:
        return rec
    with TEAM_LOCK:
        try:
            with open(TEAM_DB, "r", encoding="utf-8") as fh:
                db = json.load(fh)
            if not isinstance(db, dict):
                db = {}
        except Exception:
            db = {}
        db[tid] = rec
        tmp = TEAM_DB + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(db, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, TEAM_DB)
    return rec


def _team_plan_slots(owned_units: list[dict], targets: list[str],
                     resolve_name_fn=None) -> tuple[dict[int, str], list[dict], list[str]]:
    """Match up to 5 showcase targets against an account's owned units.

    Returns ``(deck_slots, placed_list, skipped_targets)`` where ``deck_slots``
    maps Team 1 slot index (2 -> 1 -> 3 -> 0 -> 4) to ``invenId`` string.
    Missing heroes are skipped cleanly; duplicate invenIds are never reused.
    """
    clean_targets = [str(t or "").strip() for t in (targets or []) if str(t or "").strip()][:5]
    # Deduplicate owned units by invenId, preferring higher unitLevel first
    by_id: dict[str, dict] = {}
    for u in owned_units or []:
        if not isinstance(u, dict):
            continue
        inv = str(u.get("invenId") or "").strip()
        code = str(u.get("unitCode") or u.get("code") or "").strip()
        if not (inv and code):
            continue
        cur = by_id.get(inv)
        lv = int(u.get("unitLevel") or u.get("level") or 0)
        if cur is None or lv > int(cur.get("unitLevel") or 0):
            by_id[inv] = {"invenId": inv, "unitCode": code, "unitLevel": lv}

    pool = sorted(by_id.values(), key=lambda x: (-x["unitLevel"], x["invenId"]))
    # Precompute lowercase names for name-based target matching
    name_cache: dict[str, str] = {}
    for u in pool:
        c = u["unitCode"]
        if c not in name_cache:
            nm = ""
            if resolve_name_fn:
                try:
                    rn = resolve_name_fn(c) or {}
                    nm = " ".join(str(v) for v in (rn.get("en"), rn.get("th")) if v)
                except Exception:
                    pass
            name_cache[c] = nm.lower()

    used_inv = set()
    matched_units: list[dict] = []
    skipped_targets: list[str] = []

    def _find_match(tgt: str) -> dict | None:
        tl = tgt.lower().strip()
        t_alnum = re.sub(r"[^a-z0-9ก-๙]+", "", tl)
        # Pass 1: exact unitCode match
        for u in pool:
            if u["invenId"] in used_inv:
                continue
            if u["unitCode"].lower() == tl:
                return u
        # Pass 2: prefix/substring match on unitCode or resolved name
        for u in pool:
            if u["invenId"] in used_inv:
                continue
            cl = u["unitCode"].lower()
            nl = name_cache.get(u["unitCode"], "")
            nl_alnum = re.sub(r"[^a-z0-9ก-๙]+", "", nl)
            if tl in cl or (nl and tl in nl) or (t_alnum and nl_alnum and t_alnum in nl_alnum):
                return u
        return None

    for tgt in clean_targets:
        hit = _find_match(tgt)
        if hit is not None:
            used_inv.add(hit["invenId"])
            matched_units.append(hit)
        else:
            skipped_targets.append(tgt)

    deck_slots: dict[int, str] = {}
    placed: list[dict] = []
    for idx, unit in enumerate(matched_units[:5]):
        slot = _SHOWCASE_SLOT_ORDER[idx]
        deck_slots[slot] = unit["invenId"]
        disp = unit["unitCode"]
        if resolve_name_fn:
            try:
                rn = resolve_name_fn(unit["unitCode"]) or {}
                disp = str(rn.get("en") or rn.get("th") or disp).strip() or disp
            except Exception:
                pass
        placed.append({
            "slot": slot,
            "code": unit["unitCode"],
            "name": disp,
            "invenId": unit["invenId"],
            "level": unit["unitLevel"],
        })
    placed.sort(key=lambda x: x["slot"])
    return deck_slots, placed, skipped_targets


def _team_extract_team1_slots(u_res: dict) -> list[dict]:
    """Return current Team 1 slot assignments sorted by slot index."""
    tmap = ((u_res or {}).get("playerUnitTeamGroupMap") or {}).get("team1") or {}
    rows: list[dict] = []
    seen_slots: set[int] = set()
    if isinstance(tmap, dict):
        for tlist in tmap.values():
            if not isinstance(tlist, list):
                continue
            for idx, u in enumerate(tlist):
                if not isinstance(u, dict):
                    continue
                inv = str(u.get("invenId") or "").strip()
                uc = str(u.get("unitCode") or u.get("code") or "").strip()
                if not (inv and uc):
                    continue
                try:
                    slot = int(u.get("slot") if u.get("slot") is not None else idx)
                except Exception:
                    slot = idx
                if slot in seen_slots:
                    continue
                seen_slots.add(slot)
                rows.append({
                    "slot": slot,
                    "invenId": inv,
                    "unitCode": uc,
                    "unitLevel": int(u.get("unitLevel") or u.get("level") or 0),
                })
    rows.sort(key=lambda x: x["slot"])
    return rows


def _team_matches_target(unit_code: str, targets: list[str], name_lookup: dict[str, str]) -> bool:
    cl = (unit_code or "").lower()
    nl = name_lookup.get(unit_code, "")
    nl_alnum = re.sub(r"[^a-z0-9ก-๙]+", "", nl)
    for tgt in targets:
        tl = (tgt or "").lower().strip()
        if not tl:
            continue
        t_alnum = re.sub(r"[^a-z0-9ก-๙]+", "", tl)
        if tl == cl or tl in cl or (nl and tl in nl) or (t_alnum and nl_alnum and t_alnum in nl_alnum):
            return True
    return False


def _team_run_one(tid: str, targets: list[str], proxy_fn=None, mode: str = "set") -> dict:
    from lgrgs_api.client.api import LgrgsApi, ApiError
    from lgrgs_api.client import catalog as _cat

    t0 = time.time()
    db = _team_db_load()
    rec = db.get(tid)
    if not rec:
        raise ValueError("no such team record")

    xml_path = rec.get("xml_path") or ""
    if not os.path.isfile(xml_path):
        raise FileNotFoundError("ไม่พบไฟล์ XML ต้นฉบับ")
    with open(xml_path, "r", encoding="utf-8", errors="replace") as fh:
        parsed = _parse_pref_xml(fh.read())
    if not parsed:
        raise ValueError("อ่าน _UDID / LF_AC จากไฟล์ XML ไม่ได้")

    lf = parsed["LF_AC"]
    udid = parsed["udid"]
    nation = parsed.get("nation") or "TH"

    def _exec_once(px: str | None) -> dict:
        api = LgrgsApi(proxy=px)
        api.load_cookies({"LF_AC": lf, "guestCookie": lf, "udid": udid})
        try:
            u_res = api.player_units_equip(inven=True, team=True, deck=True)
        except ApiError as exc:
            if str(exc.code) == "401":
                api.login()
                u_res = api.player_units_equip(inven=True, team=True, deck=True)
            else:
                raise
        if not isinstance(u_res, dict):
            raise RuntimeError("อ่านข้อมูลตัวละครไม่สำเร็จ (/player/units/equip)")

        player = u_res.get("player") or {}
        rsn = str(player.get("rsn") or "").strip()
        level = int(player.get("level") or 0)

        owned = list(u_res.get("playerUnits") or [])
        tmap = (u_res.get("playerUnitTeamGroupMap") or {}).get("team1") or {}
        if isinstance(tmap, dict):
            for tlist in tmap.values():
                if isinstance(tlist, list):
                    owned.extend(tlist)

        mode_clean = str(mode or "set").strip().lower()
        if mode_clean == "clear_all":
            try:
                api.save_unit_team({}, team_type="team1", represental_team_no=1, allow_empty=True)
            except ApiError as exc:
                raise RuntimeError(f"เซิร์ฟเวอร์ไม่อนุญาตให้ล้างทีม 1 เป็น 0 ตัว ({exc}) — ใช้โหมด 'เหลือตัวเก่ง 1 ตัว' แทนได้")
            return {
                "status": "done", "rsn": rsn, "level": level,
                "placed": [], "skipped_targets": [],
                "elapsed_ms": int((time.time() - t0) * 1000), "error": "",
            }

        if mode_clean == "keep_best_1":
            # Keep matched target if specified, otherwise pick #1 best unit in slot 2
            deck_slots, placed, skipped_targets = ({}, [], [])
            if targets:
                deck_slots, placed, skipped_targets = _team_plan_slots(
                    owned, targets[:1], resolve_name_fn=_cat.resolve_name
                )
            if not deck_slots:
                d_high, _ = _farm_pick_team5(owned, mode="high_first")
                # _farm_pick_team5 puts the #1 highest-tier unit at index 0; place it in center slot 2
                best_inv = d_high.get(0) or next(iter(d_high.values()), "")
                best = next((u for u in owned if isinstance(u, dict) and str(u.get("invenId") or "") == str(best_inv)), None)
                if not best:
                    return {
                        "status": "skipped", "rsn": rsn, "level": level,
                        "placed": [], "skipped_targets": ["(ไม่พบตัวละครในไอดี)"],
                        "elapsed_ms": int((time.time() - t0) * 1000), "error": "",
                    }
                uc = str(best.get("unitCode") or "")
                rn = (_cat.resolve_name(uc) or {}) if uc else {}
                disp = str(rn.get("en") or rn.get("th") or uc).strip() or uc
                deck_slots = {2: str(best["invenId"])}
                placed = [{"slot": 2, "code": uc, "name": disp, "invenId": str(best["invenId"]), "level": int(best.get("unitLevel") or best.get("level") or 0)}]
                skipped_targets = []
            api.save_unit_team(deck_slots, team_type="team1", represental_team_no=1)
            return {
                "status": "done", "rsn": rsn, "level": level,
                "placed": placed, "skipped_targets": skipped_targets,
                "elapsed_ms": int((time.time() - t0) * 1000), "error": "",
            }

        if mode_clean == "remove":
            cur_slots = _team_extract_team1_slots(u_res)
            name_lookup: dict[str, str] = {}
            for s in cur_slots:
                uc = s["unitCode"]
                if uc not in name_lookup:
                    try:
                        rn = _cat.resolve_name(uc) or {}
                        name_lookup[uc] = " ".join(str(v) for v in (rn.get("en"), rn.get("th")) if v).lower()
                    except Exception:
                        name_lookup[uc] = ""
            kept = [s for s in cur_slots if not _team_matches_target(s["unitCode"], targets, name_lookup)]
            if len(kept) == len(cur_slots):
                return {
                    "status": "skipped", "rsn": rsn, "level": level,
                    "placed": [{"slot": s["slot"], "code": s["unitCode"], "name": s["unitCode"], "invenId": s["invenId"], "level": s["unitLevel"]} for s in cur_slots],
                    "skipped_targets": ["(ไม่พบตัวที่ต้องการถอดบนทีม 1)"],
                    "elapsed_ms": int((time.time() - t0) * 1000), "error": "",
                }
            new_deck = {s["slot"]: s["invenId"] for s in kept}
            try:
                api.save_unit_team(new_deck, team_type="team1", represental_team_no=1, allow_empty=True)
            except ApiError as exc:
                raise RuntimeError(f"ถอดหมด 0 ตัวไม่ผ่าน ({exc}) — ใช้โหมด 'เหลือตัวเก่ง 1 ตัว' แทนได้")
            placed_kept = []
            for s in kept:
                try:
                    rn = _cat.resolve_name(s["unitCode"]) or {}
                    disp = str(rn.get("en") or rn.get("th") or s["unitCode"]).strip() or s["unitCode"]
                except Exception:
                    disp = s["unitCode"]
                placed_kept.append({"slot": s["slot"], "code": s["unitCode"], "name": disp, "invenId": s["invenId"], "level": s["unitLevel"]})
            return {
                "status": "done", "rsn": rsn, "level": level,
                "placed": placed_kept, "skipped_targets": [],
                "elapsed_ms": int((time.time() - t0) * 1000), "error": "",
            }

        deck_slots, placed, skipped_targets = _team_plan_slots(
            owned, targets, resolve_name_fn=_cat.resolve_name
        )
        if not deck_slots:
            return {
                "status": "skipped",
                "rsn": rsn,
                "level": level,
                "placed": [],
                "skipped_targets": skipped_targets,
                "elapsed_ms": int((time.time() - t0) * 1000),
                "error": "",
            }

        api.save_unit_team(deck_slots, team_type="team1", represental_team_no=1)
        return {
            "status": "done",
            "rsn": rsn,
            "level": level,
            "placed": placed,
            "skipped_targets": skipped_targets,
            "elapsed_ms": int((time.time() - t0) * 1000),
            "error": "",
        }

    cur_proxy = proxy_fn() if proxy_fn else None
    last_exc = None
    for attempt in range(4):
        try:
            patch = _exec_once(cur_proxy)
            return _team_db_update(tid, patch) or {**rec, **patch}
        except Exception as exc:
            last_exc = exc
            if attempt < 3 and (_is_ipban(exc) or _is_transient(exc)):
                if proxy_fn:
                    cur_proxy = proxy_fn()
                elif _is_ipban(exc):
                    _rotate_ip(f"team-show:{tid}")
                else:
                    time.sleep(2)
                continue
            break

    err_msg = str(last_exc or "unknown error")[:240]
    _team_db_update(tid, {
        "status": "error",
        "elapsed_ms": int((time.time() - t0) * 1000),
        "error": err_msg,
    })
    raise RuntimeError(err_msg)


# ---------- XML Gacha (สุ่มจากไฟล์ .xml/.zip — แยก HIT และ NORANDOM) ----------
XML_GACHA_LOCK = threading.Lock()
_XG_CACHE: dict | None = None
_XG_CACHE_PATH = ""
_XG_DIRTY = 0
_XG_LAST_FLUSH = 0.0


def _xg_write_disk_locked(db: dict) -> None:
    global _XG_DIRTY, _XG_LAST_FLUSH
    os.makedirs(XML_GACHA_DIR, exist_ok=True)
    tmp = XML_GACHA_DB + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        if len(db) > 2000:
            json.dump(db, fh, ensure_ascii=False, separators=(",", ":"))
        else:
            json.dump(db, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, XML_GACHA_DB)
    _XG_DIRTY = 0
    _XG_LAST_FLUSH = time.monotonic()


def _xg_load_locked() -> dict:
    global _XG_CACHE, _XG_CACHE_PATH
    if _XG_CACHE is not None and _XG_CACHE_PATH == XML_GACHA_DB:
        return _XG_CACHE
    try:
        with open(XML_GACHA_DB, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        _XG_CACHE = data if isinstance(data, dict) else {}
    except Exception:
        _XG_CACHE = {}
    _XG_CACHE_PATH = XML_GACHA_DB
    return _XG_CACHE


def _xg_db_load() -> dict:
    with XML_GACHA_LOCK:
        return dict(_xg_load_locked())


def _xg_db_save(db: dict) -> None:
    global _XG_CACHE, _XG_CACHE_PATH
    with XML_GACHA_LOCK:
        _XG_CACHE = dict(db or {})
        _XG_CACHE_PATH = XML_GACHA_DB
        _xg_write_disk_locked(_XG_CACHE)


def _xg_db_update(xid: str, patch: dict, flush: bool = False) -> dict | None:
    global _XG_DIRTY
    with XML_GACHA_LOCK:
        db = _xg_load_locked()
        rec = db.get(xid)
        if not rec:
            return None
        rec.update(patch)
        _XG_DIRTY += 1
        now = time.monotonic()
        if flush or _XG_DIRTY >= 25 or (now - _XG_LAST_FLUSH) >= 1.5:
            _xg_write_disk_locked(db)
        return dict(rec)


def _xg_db_flush() -> None:
    with XML_GACHA_LOCK:
        if _XG_CACHE is not None and _XG_CACHE_PATH == XML_GACHA_DB and _XG_DIRTY > 0:
            _xg_write_disk_locked(_XG_CACHE)


def _xg_stage_xml(
    xml_text: str,
    filename: str,
    ext_path: str = "",
    external: bool = False,
    persist: bool = True,
) -> dict:
    parsed = _parse_pref_xml(xml_text)
    if not parsed:
        raise ValueError("ไฟล์ XML ไม่ถูกต้อง (ไม่พบ _DEVICE_UUID_KEY/_UDID หรือ _ENC_LF_AC_KEY/LF_AC)")
    orig = os.path.basename((filename or "upload.xml").replace("\\", "/")).strip() or "upload.xml"
    if not orig.lower().endswith(".xml"):
        orig += ".xml"
    xid = f"xg_{int(time.time()*1000)}_{uuid.uuid4().hex[:6]}"
    if external and ext_path and os.path.isfile(ext_path):
        xml_path = ext_path
        is_ext = True
    else:
        os.makedirs(XML_GACHA_DIR, exist_ok=True)
        xml_path = os.path.join(XML_GACHA_DIR, f"{xid}.xml")
        with open(xml_path, "w", encoding="utf-8") as fh:
            fh.write(xml_text)
        is_ext = False
    rec = {
        "id": xid,
        "filename": orig,
        "out_filename": orig,
        "udid": parsed["udid"],
        "nation": parsed["nation"],
        "xml_path": xml_path,
        "external": is_ext,
        "out_path": "",
        "bucket": "",
        "saved_at": int(time.time()),
        "status": "pending",
        "hit": False,
        "rsn": "",
        "mid": "",
        "level": 0,
        "rounds": 0,
        "pre_ruby": None,
        "ruby": None,
        "pre_tickets": None,
        "tickets": None,
        "matched": [],
        "pulled": [],
        "elapsed_ms": 0,
        "error": "",
    }
    if not persist:
        return rec
    with XML_GACHA_LOCK:
        db = _xg_load_locked()
        db[xid] = rec
        _xg_write_disk_locked(db)
    return rec


def _xg_overview_from_api(api, force: bool = False, ttl: float = 300.0) -> list[dict]:
    """Fetch & flatten /gacha/info using an existing XML-authenticated LgrgsApi
    with the shared 5-minute _GACHA_OVERVIEW_CACHE.
    """
    now = time.time()
    if not force:
        with _GACHA_OVERVIEW_LOCK:
            cached = _GACHA_OVERVIEW_CACHE.get("rows")
            if cached and (now - float(_GACHA_OVERVIEW_CACHE.get("at") or 0.0)) < ttl:
                return list(cached)
    payload = api.gacha_info()
    rows: list[dict] = []
    for entry in (payload or {}).get("gachaGroupResponseList") or []:
        group = entry.get("gachaGroup") or {}
        for info in group.get("gachaGroupInfos") or []:
            cost = runner._gacha_info_prices(info)
            rows.append({
                "group": group.get("groupId"),
                "name": group.get("gachaName"),
                "display": group.get("gachaDisplayType"),
                "title_rewards": group.get("titleRewardCodes") or [],
                "gacha_id": info.get("gachaId"),
                "index": info.get("gachaIndex"),
                "count": info.get("gachaCount"),
                "type": info.get("gachaType"),
                "gacha_type": cost["gacha_type"],
                "ruby": cost["ruby"],
                "ticket": cost["ticket"],
                "ticket_kind": cost["ticket_kind"],
                "coin": info.get("displayCoinPrice") or info.get("needCoin") or 0,
                "friendship": info.get("displayFriendshipPrice") or info.get("needFriendship") or 0,
            })
    if rows:
        with _GACHA_OVERVIEW_LOCK:
            _GACHA_OVERVIEW_CACHE["rows"] = list(rows)
            _GACHA_OVERVIEW_CACHE["at"] = time.time()
    return rows


_XG_STOP_EV = threading.Event()
_ACTIVE_XG_JID = [""]


def _xg_run_one(xid: str, opts: dict, proxy_bal=None, jid: str = "", stop_ev: threading.Event | None = None, wid: int = 0) -> dict:
    """Pull gacha on one uploaded .xml account (no minting) using the exact same
    pull/chaining/retry/claim/keep_miss/auto_event engine as Auto Reroll, and
    file the untouched original XML into XML_GACHA/HIT or XML_GACHA/NORANDOM.
    """
    from lgrgs_api.client.api import LgrgsApi, ApiError
    from lgrgs_api.client import catalog as _cat

    t0 = time.time()
    db = _xg_db_load()
    rec = db.get(xid)
    if not rec:
        raise ValueError("no such xml_gacha record")

    xml_path = rec.get("xml_path") or ""
    if not os.path.isfile(xml_path):
        raise FileNotFoundError("ไม่พบไฟล์ XML ต้นฉบับ")
    with open(xml_path, "r", encoding="utf-8", errors="replace") as fh:
        parsed = _parse_pref_xml(fh.read())
    if not parsed:
        raise ValueError("อ่าน _UDID / LF_AC จากไฟล์ XML ไม่ได้")

    lf = parsed["LF_AC"]
    udid = parsed["udid"]
    nation = parsed.get("nation") or "TH"

    banners_chain = list(opts.get("banners") or [])
    base_targets = list(opts.get("targets") or [])
    presets = list(opts.get("presets") or [])
    min_grade = int(opts.get("min_grade") or 0)
    pay_mode = str(opts.get("pay") or "all").lower()
    if pay_mode not in ("ticket", "ruby", "all"):
        pay_mode = "all"
    per_guest = int(opts.get("per_guest") or 0)  # 0 = all-in
    keep_rolling = bool(opts.get("keep_rolling", False))
    claim_first = bool(opts.get("claim_first", False))
    keep_miss = bool(opts.get("keep_miss", True))
    auto_event_banner = bool(opts.get("auto_event_banner", False))

    def _safe_slug(s: str) -> str:
        return re.sub(r"[^A-Za-z0-9ก-๙_\-]+", "", (s or "")).strip() or "_"

    def _log(msg: str):
        if jid:
            _job_log(jid, msg)

    def _wline(line: str, ok_inc: int = 0, fail_inc: int = 0, hit_inc: int = 0):
        if jid and wid:
            _job_wlog(jid, wid, line, ok_inc=ok_inc, fail_inc=fail_inc, hit_inc=hit_inc)

    def _exec_once(px_ref: list) -> dict:
        def _make_api(px):
            a = LgrgsApi(proxy=px)
            a.load_cookies({"LF_AC": lf, "guestCookie": lf, "udid": udid})
            return a

        def _swap_api_proxy(cur_api, new_px):
            """Rebuild LgrgsApi on a rotated proxy while keeping rotated cookies, login_result, and resource_timestamp."""
            saved_cookies = cur_api.dump_cookies()
            saved_lr = cur_api.login_result
            saved_rt = cur_api.resource_timestamp
            try:
                cur_api.session.close()
            except Exception:
                pass
            nxt = LgrgsApi(proxy=new_px)
            if saved_cookies:
                nxt.load_cookies(saved_cookies)
            else:
                nxt.load_cookies({"LF_AC": refreshed_lf or lf, "guestCookie": refreshed_lf or lf, "udid": udid})
            nxt.login_result = saved_lr
            nxt.resource_timestamp = saved_rt
            return nxt

        api = _make_api(px_ref[0])

        # Step 1: Verify session + read ruby & UID (auto-refresh LF_AC on 401)
        nation = parsed.get("nation") or "TH"
        home_ep = f"/home/raw?isFirst=true&Timestamp={int(time.time()*1000)}&marketLocale={nation}" if claim_first else "/home"
        refreshed_lf = ""

        def _try_auto_get_lf_ac():
            """Fast HTTP-only auto-refresh of expired LF_AC:
            1) GET /login (rotates LF_AC if guestCookie still accepted)
            2) Trident check/GUEST(udid) -> cc -> /login
            3) cc + guestCookie fallback (revives pre-Trident XMLs like 808ccc62)
            """
            from lgrgs_api.client import guest as _guest
            # 1) Direct /login
            try:
                api.login()
                _c = api.dump_cookies().get("LF_AC") or ""
                if _c:
                    return _c, ""
            except Exception as _e1:
                if _is_ipban(_e1) or _is_transient(_e1):
                    raise
            # 2) Trident check/GUEST by udid + 3) cc+guestCookie combo via _revive_guest_session
            try:
                _rev = _revive_guest_session(
                    api, udid, nation=nation, proxy=px_ref[0], xml_path="", orig_lf=lf
                )
                if _rev:
                    _cc = api.dump_cookies().get("cc") or ""
                    return _rev, _cc
            except Exception as _e2:
                if _is_ipban(_e2) or _is_transient(_e2):
                    raise
            return "", ""

        try:
            home = api.call("GET", home_ep)
        except ApiError as exc:
            if str(exc.code) == "401":
                _new_lf, _new_cc = _try_auto_get_lf_ac()
                if _new_lf:
                    refreshed_lf = _new_lf
                    _jar = {"LF_AC": _new_lf, "guestCookie": _new_lf, "udid": udid}
                    if _new_cc:
                        _jar["cc"] = _new_cc
                    api.load_cookies(_jar)
                    home = api.call("GET", home_ep)
                else:
                    raise RuntimeError("401: LF_AC หมดอายุและกู้ไม่ได้ทั้ง Trident check/GUEST และ cc+guestCookie (บัญชีถูกขาย/ลบแล้ว)")
            else:
                raise
        if not isinstance(home, dict):
            raise RuntimeError("เข้าเกมไม่สำเร็จ (/home)")
        # If /home or /login rotated LF_AC, capture the newest token to write back into output XML
        _cur_lf = api.dump_cookies().get("LF_AC") or ""
        if _cur_lf and _cur_lf != lf:
            refreshed_lf = _cur_lf
        player = home.get("player") or {}
        rsn = str(player.get("rsn") or "").strip()
        mid = str(player.get("mid") or "").strip()
        uid = str(player.get("uid") or "").strip()
        level = int(player.get("level") or 0)
        pre_ruby = _extract_ruby_balance(home)

        # Seed api.login_result so write-headers (uid) work on gacha_pull / giftbox / save_unit_team
        if api.login_result is None and (uid or mid or rsn):
            import types as _t
            api.login_result = _t.SimpleNamespace(
                uid=uid or mid or rsn,
                mid=mid,
                rsn=rsn,
                level=level,
            )

        # Optional pre-pull claim (auto-discovered popup + 7day + giftbox, matching Auto Reroll)
        if claim_first:
            auto_codes, has_pop_field = runner.extract_rewardable_popup_codes(home)
            if auto_codes:
                runner.record_live_popup_codes(auto_codes)
            pop_list = list(auto_codes) if has_pop_field else runner.get_cached_popup_codes(include_fallback=True)
            for code in pop_list:
                try:
                    api.popup_reward(code)
                except Exception:
                    pass
            try:
                raw_sd = api.sevendays_list()
                events = raw_sd if isinstance(raw_sd, list) else ([raw_sd] if isinstance(raw_sd, dict) else [])
                for ev in events:
                    if not isinstance(ev, dict):
                        continue
                    seq = int(ev.get("seq") or 0)
                    if seq <= 0:
                        continue
                    for att in (ev.get("playerAttendanceMissions") or []):
                        if isinstance(att, dict) and att.get("missionComplete") and not att.get("receiveReward"):
                            dn = int(att.get("missionCondition") or 0)
                            if dn > 0:
                                try:
                                    api.sevendays_claim_attendance(seq, dn)
                                except Exception:
                                    pass
            except Exception:
                pass
            try:
                api.giftbox_receive_all("gift")
            except Exception:
                pass
            try:
                h2 = api.call("GET", "/home")
                rb2 = _extract_ruby_balance(h2)
                if rb2 is not None:
                    pre_ruby = rb2
            except Exception:
                pass

        # Step 2: Read tickets before pull
        bal_tk_map = {"premium": 0, "classic": 0, "event": 0}
        pre_tk = 0
        try:
            item = api.player_item(pGacha=True, clsGacha=True, etGacha=True)
            ev_codes = _get_active_event_ticket_codes(api)
            tk_info = runner._ticket_totals(item, active_event_codes=ev_codes or None) or {}
            for k in ("premium", "classic", "event"):
                bal_tk_map[k] = int(tk_info.get(k) or 0)
            pre_tk = sum(bal_tk_map.values())
        except Exception:
            pass

        bal_rb = pre_ruby if isinstance(pre_ruby, int) else None
        bal_tk = pre_tk
        _wline(f"▶ {rsn or xid[-8:]} · 💎{bal_rb if bal_rb is not None else '?'} 🎫{bal_tk}")

        # Step 3: Load cached /gacha/info prices & optionally auto-append EVENT_TICKET banners
        overview_rows = _xg_overview_from_api(api)

        def _build_prices(rows_list):
            return {
                (row.get("group"), int(row.get("index") or 0)): {
                    "gacha_id": str(row.get("gacha_id") or ""),
                    "ruby": int(row.get("ruby") or 0),
                    "ticket": int(row.get("ticket") or 0),
                    "ticket_kind": str(row.get("ticket_kind") or ""),
                    "gacha_type": str(row.get("gacha_type") or row.get("type") or "").upper(),
                }
                for row in (rows_list or [])
            }

        prices = _build_prices(overview_rows)

        guest_chain = list(banners_chain)
        if auto_event_banner:
            extra_event = _auto_event_banners(overview_rows, guest_chain, bal_tk_map, pay_mode, base_targets)
            if extra_event:
                guest_chain.extend(extra_event)

        all_picked: list = []
        all_matched: list = []
        final_keep = False
        pulls_done = 0
        round_n = 0
        stop_guest = False
        final_error = ""
        dead_banners: list[str] = []

        # Exact Auto Reroll multi-banner chaining loop (ตู้หลัก -> ตู้รอง -> ...)
        for b_idx, b_cfg in enumerate(guest_chain):
            if stop_guest or (stop_ev and stop_ev.is_set()):
                break
            b_group = b_cfg["group"]
            b_gacha = b_cfg["gacha"]
            b_index = int(b_cfg.get("index") or 1)
            b_targets = b_cfg.get("targets") or base_targets
            b_pay = str(b_cfg.get("pay") or pay_mode).lower()
            if b_pay not in ("ticket", "ruby", "all"):
                b_pay = pay_mode

            # Skip expired/closed banners before burning reserve/confirm (104206/104404).
            if prices and (b_group, b_index) not in prices:
                with _GACHA_OVERVIEW_LOCK:
                    _ov_age = time.time() - float(_GACHA_OVERVIEW_CACHE.get("at") or 0.0)
                if _ov_age > 30.0:
                    try:
                        overview_rows = _xg_overview_from_api(api, force=True)
                        prices = _build_prices(overview_rows)
                    except Exception:
                        pass
                if prices and (b_group, b_index) not in prices:
                    dead_banners.append(b_group)
                    _wline(f"⏭ ข้ามตู้หมดอายุ {b_group}")
                    continue

            pinfo = prices.get((b_group, b_index)) or {}
            if pinfo.get("gacha_id") and pinfo["gacha_id"] != b_gacha:
                b_gacha = pinfo["gacha_id"]
            price_rb = int(pinfo.get("ruby") or 0)
            price_tk = int(pinfo.get("ticket") or 0)
            tk_kind = str(pinfo.get("ticket_kind") or "")
            g_type = str(pinfo.get("gacha_type") or "")
            is_event_ticket = (g_type == "EVENT_TICKET") or (tk_kind == "event" and price_rb == 0)

            ticket_exhausted = False
            ticket_strikes = 0
            banner_dead = 0
            force_no_ticket_flag = is_event_ticket
            banner_per = 0 if (b_pay == "all" and per_guest) else per_guest
            banner_round_n = 0

            while True:
                if stop_ev and stop_ev.is_set():
                    stop_guest = True
                    break
                if round_n >= 300:
                    stop_guest = True
                    break

                avail_tk = bal_tk_map.get(tk_kind) if (tk_kind and tk_kind in bal_tk_map) else bal_tk
                if ticket_exhausted or bal_tk is None or bal_tk <= 0:
                    can_ticket = False
                elif avail_tk is not None and avail_tk <= 0:
                    can_ticket = False
                elif price_tk:
                    can_ticket = (avail_tk if avail_tk is not None else bal_tk) >= price_tk
                else:
                    can_ticket = True
                can_ruby = (price_rb == 0 or bal_rb is None or bal_rb >= price_rb)
                if is_event_ticket:
                    can_ruby = False

                if b_pay == "ruby":
                    want_ticket, affordable = False, can_ruby
                elif b_pay == "ticket":
                    want_ticket, affordable = True, can_ticket
                else:
                    want_ticket = can_ticket
                    affordable = can_ticket or can_ruby

                if not affordable:
                    if b_idx + 1 >= len(guest_chain) or ((bal_tk or 0) <= 0 and (bal_rb or 0) <= 0):
                        stop_guest = True
                    break

                round_n += 1
                banner_round_n += 1
                pull = None
                funds_out = False
                pull_403 = 0

                while True:
                    api_use_ticket = False if force_no_ticket_flag else want_ticket
                    try:
                        pull = api.gacha_pull(
                            b_gacha, b_group, gacha_index=b_index,
                            use_discount=False, use_ticket=api_use_ticket,
                        )
                        break
                    except Exception as exc:
                        msg = str(exc)
                        if _is_ipban(exc) or (proxy_bal and _is_transient(exc)):
                            pull_403 += 1
                            if pull_403 > 8:
                                final_error = msg[:180]
                                break
                            if proxy_bal:
                                px_ref[0] = proxy_bal.swap(px_ref[0], failed=True)
                                api = _swap_api_proxy(api, px_ref[0])
                                time.sleep(0.1)
                                continue
                            rotated = _rotate_ip(f"xml-gacha:{xid}")
                            if not rotated:
                                time.sleep(10)
                            continue
                        # 104207 = native-ticket banner rejects useTicket=true
                        if api_use_ticket and "104207" in msg:
                            force_no_ticket_flag = True
                            continue
                        # 104203 / 104107 while paying by ticket -> fall back to ruby (2 strikes)
                        if want_ticket and ("104203" in msg or "104107" in msg):
                            ticket_strikes += 1
                            if ticket_strikes >= 2:
                                ticket_exhausted = True
                            if is_event_ticket or b_pay == "ticket":
                                funds_out = True
                                break
                            want_ticket = False
                            continue
                        if "104107" in msg:
                            funds_out = True
                            break
                        if "104404" in msg or "104206" in msg:
                            banner_dead += 1
                            if banner_dead == 1:
                                try:
                                    fresh_rows = _xg_overview_from_api(api, force=True)
                                    overview_rows = fresh_rows
                                    prices = _build_prices(fresh_rows)
                                    new_g = _resolve_gacha_id(fresh_rows, b_group, b_index)
                                    if not new_g:
                                        banner_dead = 2
                                        break
                                    if new_g != b_gacha:
                                        b_gacha = new_g
                                        banner_dead = 0
                                        continue
                                    if want_ticket and b_pay != "ticket" and not is_event_ticket:
                                        want_ticket = False
                                        ticket_exhausted = True
                                        banner_dead = 0
                                        continue
                                except Exception:
                                    pass
                                banner_dead = 2
                            break
                        final_error = msg[:180]
                        break

                if pull is None:
                    if funds_out:
                        final_error = ""
                        if b_idx + 1 >= len(guest_chain) or ((bal_tk or 0) <= 0 and (bal_rb or 0) <= 0):
                            stop_guest = True
                    elif banner_dead >= 2:
                        final_error = ""
                        dead_banners.append(b_group)
                        _wline(f"⏭ ตู้ {b_group} ปิด/104206 ข้ามไปตู้ถัดไป")
                    else:
                        stop_guest = True
                    break

                pulls_done += 1
                ut = int(pull.used_tickets or 0)
                ur = int(pull.used_rubies or 0)
                delta_tk = ut if ut else (price_tk if want_ticket else 0)
                delta_rb = ur if ur else (0 if want_ticket else price_rb)
                if bal_tk is not None:
                    bal_tk = max(0, bal_tk - delta_tk)
                if tk_kind and tk_kind in bal_tk_map and delta_tk:
                    bal_tk_map[tk_kind] = max(0, bal_tk_map[tk_kind] - delta_tk)
                if bal_rb is not None:
                    bal_rb = max(0, bal_rb - delta_rb)

                verdict = _cat.match_items(
                    pull.units, targets=b_targets or None,
                    presets=presets or None, min_grade=min_grade,
                )
                picked = verdict.get("checked") or []
                matched = verdict.get("matched") or []
                all_picked.extend(picked)
                if matched:
                    _wline(f"r{round_n} {b_group} ★ HIT ({','.join(str(m.get('code') or m) if isinstance(m,dict) else str(m) for m in matched[:2])})")
                elif round_n == 1 or round_n % 5 == 0:
                    _wline(f"r{round_n} {b_group} · 💎{bal_rb if bal_rb is not None else '?'} 🎫{bal_tk}")
                for m in matched:
                    if m not in all_matched:
                        all_matched.append(m)
                if verdict.get("keep"):
                    final_keep = True
                    stop_this_banner = False if keep_rolling else (
                        bool(b_cfg["star"])
                        if ("star" in b_cfg and b_cfg["star"] is not None)
                        else True
                    )
                    if stop_this_banner:
                        # Advance to NEXT banner in guest_chain (ตู้หลัก -> ตู้รอง), same as Auto Reroll!
                        break
                if banner_per and banner_round_n >= banner_per:
                    if b_idx + 1 >= len(guest_chain):
                        stop_guest = True
                    break

        if pulls_done == 0 and not final_error and dead_banners:
            final_error = f"ตู้ที่เลือกหมดอายุ/ปิดแล้ว ({', '.join(dict.fromkeys(dead_banners))})"

        # Step 3b: On HIT, place ONLY the pulled HIT hero(es) center-out on Team 1
        if final_keep and all_matched:
            try:
                _xg_hit_codes = []
                for _m in all_matched:
                    _c = str((_m.get("code") or _m.get("id") or "") if isinstance(_m, dict) else (_m or "")).strip()
                    if _c and _c not in _xg_hit_codes:
                        _xg_hit_codes.append(_c)
                if _xg_hit_codes:
                    u_res = api.player_units_equip(inven=True, team=True, deck=True)
                    owned = list((u_res or {}).get("playerUnits") or [])
                    tmap = ((u_res or {}).get("playerUnitTeamGroupMap") or {}).get("team1") or {}
                    if isinstance(tmap, dict):
                        for tlist in tmap.values():
                            if isinstance(tlist, list):
                                owned.extend(tlist)
                    d_slots, _, _ = _team_plan_slots(owned, _xg_hit_codes[:5], resolve_name_fn=_cat.resolve_name)
                    if d_slots:
                        api.save_unit_team(d_slots, team_type="team1", represental_team_no=1)
            except Exception:
                pass

        # Step 4: Copy untouched original XML into HIT/ or NORANDOM/ (respecting keep_miss like Auto Reroll)
        os.makedirs(XML_GACHA_HIT_DIR, exist_ok=True)
        if keep_miss:
            os.makedirs(XML_GACHA_NORAND_DIR, exist_ok=True)

        hero_names: list[str] = []
        matched_clean: list[dict] = []
        for m in all_matched:
            code = str(m.get("code") or "") if isinstance(m, dict) else str(m)
            nm = str(m.get("name") or "").strip() if isinstance(m, dict) else ""
            if (not nm or nm == code) and code:
                try:
                    rn = _cat.resolve_name(code) or {}
                    nm = str(rn.get("en") or rn.get("th") or code).strip()
                except Exception:
                    nm = code
            if nm and nm not in hero_names:
                hero_names.append(nm)
            matched_clean.append({"code": code, "name": nm or code})

        orig_fn = rec.get("filename") or f"{xid}.xml"
        is_err = bool(final_error and not final_keep and not pulls_done)
        dest_fp = ""
        if final_keep:
            hero_slug = "+".join(_safe_slug(h) for h in hero_names) or "HIT"
            uid_part = _safe_slug(rsn or mid or xid[-6:])
            out_fn = f"{hero_slug}+[{uid_part}]+_LINE_COCOS_PREF_KEY.xml"
            _grp_n = len(hero_names) or 1
            out_dir = os.path.join(XML_GACHA_HIT_DIR, f"ranger({_grp_n})", hero_slug[:80])
            os.makedirs(out_dir, exist_ok=True)
            bucket = "HIT"
        elif is_err:
            out_fn = orig_fn
            out_dir = ""
            bucket = "ERROR"
        else:
            out_fn = orig_fn
            out_dir = XML_GACHA_NORAND_DIR
            bucket = "NORANDOM" if keep_miss else "DISCARDED"

        # Capture any rotated LF_AC from the session so saved XML always carries the freshest token
        _end_lf = api.dump_cookies().get("LF_AC") or refreshed_lf or ""
        _xml_updated_bytes = None
        if _end_lf and _end_lf != lf:
            try:
                from lgrgs_api.client import guest as _guest
                _xml_updated_bytes = _guest.build_pref_xml(udid, _end_lf, nation_code=nation).encode("utf-8")
            except Exception:
                _xml_updated_bytes = None

        # Clean old output file & place atomically under XML_GACHA_LOCK
        with XML_GACHA_LOCK:
            if _xml_updated_bytes and not rec.get("external"):
                try:
                    with open(xml_path, "wb") as _fw:
                        _fw.write(_xml_updated_bytes)
                except OSError:
                    pass
            old_out = rec.get("out_path") or ""
            if old_out and os.path.isfile(old_out):
                try:
                    os.remove(old_out)
                except OSError:
                    pass
            if not is_err and (final_keep or keep_miss):
                dest_fp = os.path.join(out_dir, out_fn)
                if os.path.exists(dest_fp):
                    base, ext = os.path.splitext(out_fn)
                    dest_fp = os.path.join(out_dir, f"{base}_{xid[-4:]}{ext}")
                    out_fn = os.path.basename(dest_fp)
                if _xml_updated_bytes:
                    with open(dest_fp, "wb") as _fw:
                        _fw.write(_xml_updated_bytes)
                else:
                    shutil.copyfile(xml_path, dest_fp)
        if final_keep and dest_fp:
            try:
                sync_enqueue_hit(dest_fp, hero_slug=hero_slug, bucket="XML_GACHA", source="xml_gacha")
            except Exception:
                pass

        if final_keep:
            _wline(f"★ HIT {rsn or orig_fn[:16]} r={pulls_done} ({','.join(hero_names[:2])})")
        elif is_err:
            _wline(f"FAIL {rsn or orig_fn[:16]}: {final_error[:32]}")
        else:
            _wline(f"OK miss {rsn or orig_fn[:16]} r={pulls_done}")

        return {
            "status": "hit" if final_keep else ("error" if is_err else "miss"),
            "hit": bool(final_keep),
            "bucket": bucket,
            "out_filename": out_fn,
            "out_path": dest_fp,
            "rsn": rsn,
            "mid": mid,
            "level": level,
            "rounds": pulls_done,
            "pre_ruby": pre_ruby,
            "ruby": bal_rb,
            "pre_tickets": pre_tk,
            "tickets": bal_tk,
            "matched": matched_clean,
            "pulled": all_picked,
            "elapsed_ms": int((time.time() - t0) * 1000),
            "error": final_error if is_err else "",
        }

    px_ref = [proxy_bal.acquire() if proxy_bal else None]
    last_exc = None
    max_tries = max(16, min(60, len(proxy_bal) + 8)) if proxy_bal else 8
    try:
        for attempt in range(max_tries):
            if stop_ev and stop_ev.is_set():
                raise RuntimeError("หยุดงานโดยผู้ใช้")
            try:
                patch = _exec_once(px_ref)
                return _xg_db_update(xid, patch) or {**rec, **patch}
            except Exception as exc:
                last_exc = exc
                if attempt < (max_tries - 1) and (_is_ipban(exc) or _is_transient(exc)):
                    if proxy_bal:
                        px_ref[0] = proxy_bal.swap(px_ref[0], failed=True)
                        time.sleep(0.1)
                    elif _is_ipban(exc):
                        _rotate_ip(f"xml-gacha:{xid}")
                    else:
                        time.sleep(1.5)
                    continue
                break
    finally:
        if proxy_bal and px_ref[0] is not None:
            proxy_bal.release(px_ref[0])

    err_msg = str(last_exc or "unknown error")[:240]
    _xg_db_update(xid, {
        "status": "error",
        "elapsed_ms": int((time.time() - t0) * 1000),
        "error": err_msg,
    })
    raise RuntimeError(err_msg)


# ---------- Farm Ruby / ไก่บี้ (เล่นด่าน st01-st150 ปั๊มบี้จากไฟล์ .xml/.zip) ----------
FARM_LOCK = threading.Lock()
_FARM_STOP_EV = threading.Event()
_FARM_ACTIVE = [False]
_FARM_DB_MEM: dict | None = None
_FARM_DB_PATH_CACHE = [""]
_FARM_LAST_FLUSH = [0.0]
_FARM_LOGS: list[str] = []
_FARM_LOG_LOCK = threading.Lock()
_LV_RB_PREFIX_RE = re.compile(r"^\d+Lv_\d+Rb_", re.IGNORECASE)
_ST_NUM_RE = re.compile(r"^st(\d+)$", re.IGNORECASE)
_UNIT_NUM_RE = re.compile(r"^u(\d+)", re.IGNORECASE)


def _farm_log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    with _FARM_LOG_LOCK:
        _FARM_LOGS.append(line)
        if len(_FARM_LOGS) > 250:
            del _FARM_LOGS[:-200]


def _farm_logs_tail(limit: int = 120) -> list[str]:
    with _FARM_LOG_LOCK:
        return list(_FARM_LOGS[-limit:])


def _farm_write_disk_locked(db: dict) -> None:
    os.makedirs(FARM_DIR, exist_ok=True)
    tmp = f"{FARM_DB}.{threading.get_ident()}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(db, fh, ensure_ascii=False, separators=(",", ":"))
    for attempt in range(4):
        try:
            os.replace(tmp, FARM_DB)
            _FARM_LAST_FLUSH[0] = time.monotonic()
            return
        except PermissionError:
            if attempt < 3:
                time.sleep(0.03 * (attempt + 1))
            else:
                try:
                    os.remove(tmp)
                except OSError:
                    pass


def _farm_load_locked() -> dict:
    global _FARM_DB_MEM
    if _FARM_DB_MEM is not None and _FARM_DB_PATH_CACHE[0] == FARM_DB:
        return _FARM_DB_MEM
    try:
        with open(FARM_DB, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        db = data if isinstance(data, dict) else {}
    except Exception:
        db = {}
    _FARM_DB_MEM = db
    _FARM_DB_PATH_CACHE[0] = FARM_DB
    return db


def _farm_db_load() -> dict:
    with FARM_LOCK:
        db = _farm_load_locked()
        return {k: dict(v) for k, v in db.items()}


def _farm_db_save(db: dict) -> None:
    global _FARM_DB_MEM
    with FARM_LOCK:
        _FARM_DB_MEM = {k: dict(v) for k, v in (db or {}).items()}
        _FARM_DB_PATH_CACHE[0] = FARM_DB
        _farm_write_disk_locked(_FARM_DB_MEM)


def _farm_db_update(fid: str, patch: dict, flush: bool = False) -> dict | None:
    with FARM_LOCK:
        db = _farm_load_locked()
        rec = db.get(fid)
        if not rec:
            return None
        rec.update(patch)
        db[fid] = rec
        if flush or (time.monotonic() - _FARM_LAST_FLUSH[0]) >= 2.5:
            _farm_write_disk_locked(db)
        return dict(rec)


def _farm_stage_num(stage_code: str) -> int:
    m = _ST_NUM_RE.match(str(stage_code or "").strip())
    return int(m.group(1)) if m else 0


def _format_farm_xml_name(orig_name: str, level: int | None, ruby: int | None,
                          rename: bool = True) -> str:
    base = os.path.basename((orig_name or "account.xml").replace("\\", "/")).strip() or "account.xml"
    if not base.lower().endswith(".xml"):
        base += ".xml"
    if not rename or (level is None and ruby is None):
        return base
    clean = _LV_RB_PREFIX_RE.sub("", base)
    lv = max(0, int(level or 0))
    rb = max(0, int(ruby or 0))
    return f"{lv}Lv_{rb}Rb_{clean}"


def _is_material_leonard(unit_code: str) -> bool:
    uc = str(unit_code or "").lower().strip()
    return bool(re.match(r"^u0+\d+[shut]-leonard(?:_(?:agi|int|str))?$", uc))


def _infer_unit_grade(u: dict) -> int:
    """Return numeric star grade (1..8+) from unit dict or its unitCode."""
    g = int((u or {}).get("grade") or (u or {}).get("unitGrade") or 0)
    if g > 0:
        return g
    uc = str((u or {}).get("unitCode") or (u or {}).get("code") or "").lower()
    m = re.match(r"^u\d+([ehus])-", uc)
    if not m:
        return 3
    ch = m.group(1)
    return 8 if ch in ("u", "h") else (7 if ch == "s" else 6)


def _farm_pick_team5(owned_units: list[dict], mode: str = "low_first") -> tuple[dict[int, str], list[str]]:
    """Select up to 5 unique-unitCode units from inventory to fill Team 1 (slots 0..4).

    mode='high_first': prioritizes 8* ('u'/'h') and 7* ('s') real units first for a
    legit-looking team, then fills remaining slots with 6*/5*/starters if needed.
    mode='low_first': prioritizes low-mineral / starter / non-evolved units first.
    """
    by_inv: dict[str, dict] = {}
    for u in owned_units or []:
        if not isinstance(u, dict):
            continue
        inv = str(u.get("invenId") or "").strip()
        uc = str(u.get("unitCode") or u.get("code") or "").strip()
        if not (inv and uc):
            continue
        lv = int(u.get("unitLevel") or u.get("level") or 0)
        grade = _infer_unit_grade(u)
        cur = by_inv.get(inv)
        if cur is None or lv > cur["unitLevel"]:
            by_inv[inv] = {"invenId": inv, "unitCode": uc, "unitLevel": lv, "grade": grade}

    def _sort_key_low(item: dict):
        uc = item["unitCode"].lower()
        m = _UNIT_NUM_RE.match(uc)
        num = int(m.group(1)) if m else 99999
        has_tier = re.match(r"^u\d+([ehu])-", uc)
        tier_ch = has_tier.group(1) if has_tier else ""
        bucket = 0 if tier_ch == "" else (1 if tier_ch == "e" else 2)
        g = item["grade"] if item["grade"] > 0 else (6 if bucket <= 1 else 8)
        return (bucket, g, num, -item["unitLevel"], item["invenId"])

    def _sort_key_high(item: dict):
        uc = item["unitCode"].lower()
        mat_pen = 1 if _is_material_leonard(uc) else 0
        g = item["grade"]
        # Prefer 8* and 7* first, then 6*, 5*, starters
        tier_rank = 0 if g >= 8 else (1 if g == 7 else (2 if g >= 5 else 3))
        return (mat_pen, tier_rank, -g, -item["unitLevel"], item["invenId"])

    sort_fn = _sort_key_high if mode == "high_first" else _sort_key_low
    picked: list[dict] = []
    seen_codes: set[str] = set()
    for u in sorted(by_inv.values(), key=sort_fn):
        cl = u["unitCode"].lower()
        if cl in seen_codes:
            continue
        if mode == "high_first" and _is_material_leonard(cl):
            continue
        seen_codes.add(cl)
        picked.append(u)
        if len(picked) >= 5:
            break

    deck_slots = {idx: u["invenId"] for idx, u in enumerate(picked)}
    codes = [u["unitCode"] for u in picked]
    return deck_slots, codes


def _farm_stage_xml(xml_text: str, filename: str, persist: bool = True) -> dict:
    parsed = _parse_pref_xml(xml_text)
    if not parsed:
        raise ValueError("ไฟล์ XML ไม่ถูกต้อง (ไม่พบ _DEVICE_UUID_KEY/_UDID หรือ _ENC_LF_AC_KEY/LF_AC)")
    os.makedirs(FARM_DIR, exist_ok=True)
    orig = os.path.basename((filename or "upload.xml").replace("\\", "/")).strip() or "upload.xml"
    if not orig.lower().endswith(".xml"):
        orig += ".xml"
    fid = f"fm_{int(time.time()*1000)}_{uuid.uuid4().hex[:6]}"
    xml_path = os.path.join(FARM_DIR, f"{fid}.xml")
    with open(xml_path, "w", encoding="utf-8") as fh:
        fh.write(xml_text)
    rec = {
        "id": fid,
        "filename": orig,
        "out_filename": orig,
        "udid": parsed["udid"],
        "nation": parsed["nation"],
        "xml_path": xml_path,
        "saved_at": int(time.time()),
        "status": "pending",
        "rsn": "",
        "pre_level": 0,
        "level": 0,
        "pre_ruby": None,
        "ruby": None,
        "hearts": None,
        "last_stage": "",
        "current_stage": "",
        "stages_done": 0,
        "stages_total": 0,
        "team_codes": [],
        "elapsed_ms": 0,
        "error": "",
    }
    if not persist:
        return rec
    with FARM_LOCK:
        db = _farm_load_locked()
        db[fid] = rec
        _farm_write_disk_locked(db)
    return rec


def _infer_equip_type(eq: dict) -> str:
    et = str(eq.get("equipType") or eq.get("type") or "").strip().upper()
    if et in ("WEAPON", "ARMOR", "ACCESSORY"):
        return et
    code = str(eq.get("equipItemCode") or eq.get("equipCode") or eq.get("code") or "").lower()
    if "_amr_" in code or "armor" in code:
        return "ARMOR"
    if "_acc_" in code or "acc" in code:
        return "ACCESSORY"
    return "WEAPON"


def _farm_ensure_exp_boost(api, player_obj: dict | None = None, exp_until_ms: int = 0, short_tag: str = "") -> tuple[bool, int]:
    """Ensure EXP x2 booster (exp-01) is active without duplicate purchases."""
    now_ms = int(time.time() * 1000)
    if exp_until_ms > now_ms + 60_000:
        return True, exp_until_ms
    if isinstance(player_obj, dict):
        rem = int(player_obj.get("remaingExpBoost") or player_obj.get("remainingExpBoost") or 0)
        end_t = int(player_obj.get("expBoostEndTime") or 0)
        if rem > 60_000:
            return True, now_ms + rem
        if end_t > now_ms + 60_000:
            return True, end_t
    try:
        res = api.call("POST", "/player/item/purchase", json_body={"gameItemCodes": ["exp-01"]})
        until_ms = now_ms + 55 * 60 * 1000
        if isinstance(res, dict):
            rp = res.get("player") if isinstance(res.get("player"), dict) else res
            rem2 = int(rp.get("remaingExpBoost") or rp.get("remainingExpBoost") or 0)
            end2 = int(rp.get("expBoostEndTime") or 0)
            if rem2 > 60_000:
                until_ms = now_ms + rem2
            elif end2 > now_ms + 60_000:
                until_ms = end2
        if short_tag:
            _farm_log(f"⚡ [{short_tag}] ซื้อ & เปิดกระป๋อง EXP x2 (exp-01) แล้ว")
        return True, until_ms
    except Exception:
        return False, 0


_FARM_UPGRADE_SPECS = (
    ("ENERGY_PRODUCTION", "energyProductionLevel", 1),
    ("ENERGY_MAX_LIMIT", "energyLimitLevel", 1),
)


def _farm_upgrade_minerals(api, target_lv: int = 99, player_level: int = 0) -> int:
    """Upgrade base/unlocked UPGRADE stats evenly up to ``target_lv`` while coins allow."""
    gained = 0
    try:
        st = api.call("GET", "/player/upgrade/status")
        levels = ((st or {}).get("playerUpgradeLevelStatus") or {})
        active = []
        for idx, (rtype, skey, min_lv) in enumerate(_FARM_UPGRADE_SPECS):
            if player_level > 0 and player_level < min_lv:
                continue
            cur_lv = int(levels.get(skey) or 1)
            if cur_lv < target_lv:
                active.append([cur_lv, idx, rtype])
        max_steps = len(_FARM_UPGRADE_SPECS) * max(1, int(target_lv))
        for _ in range(max_steps):
            if not active:
                break
            active.sort()
            cur_lv, idx, rtype = active[0]
            if cur_lv >= target_lv:
                active.pop(0)
                continue
            try:
                api.call("POST", "/player/upgrade/", json_body={
                    "reinforceType": rtype,
                    "reinforceLevel": cur_lv + 1,
                })
                gained += 1
                active[0][0] = cur_lv + 1
                if active[0][0] >= target_lv:
                    active.pop(0)
            except Exception:
                # Out of coins for this level, maxed, or level-gated: drop and keep trying cheaper stats.
                active.pop(0)
    except Exception:
        pass
    return gained


def _farm_fort_upgrade_lowest(api, target_lv: int = 99) -> bool:
    """Upgrade whichever Lv.1 base stat is currently lowest (cheapest for fort_upgrade_times)."""
    try:
        st = api.call("GET", "/player/upgrade/status")
        levels = ((st or {}).get("playerUpgradeLevelStatus") or {})
        cands = []
        for idx, (rtype, skey, min_lv) in enumerate(_FARM_UPGRADE_SPECS):
            if min_lv > 1:
                continue
            cur_lv = int(levels.get(skey) or 1)
            if cur_lv < target_lv:
                cands.append((cur_lv, idx, rtype))
        cands.sort()
        for cur_lv, _idx, rtype in cands:
            try:
                api.call("POST", "/player/upgrade/", json_body={
                    "reinforceType": rtype,
                    "reinforceLevel": cur_lv + 1,
                })
                return True
            except Exception:
                continue
    except Exception:
        pass
    return False


def _farm_collect_units_and_team(ur: dict) -> tuple[list[dict], list[dict], set[str]]:
    """Return ``(team1_units, all_units, protected_ids)`` deduplicated by invenId."""
    tgroup = (ur or {}).get("playerUnitTeamGroupMap") or {}
    team1_raw = list(((tgroup.get("team1") or {}).get("1") or [])) if isinstance(tgroup.get("team1"), dict) else []
    pvp_raw = list(((tgroup.get("pvpteam") or {}).get("1") or [])) if isinstance(tgroup.get("pvpteam"), dict) else []
    protected_ids: set[str] = set()
    team1_ids: set[str] = set()
    for u in team1_raw:
        if isinstance(u, dict) and u.get("invenId"):
            tid = str(u["invenId"])
            team1_ids.add(tid)
            protected_ids.add(tid)
    for u in pvp_raw:
        if isinstance(u, dict) and u.get("invenId"):
            protected_ids.add(str(u["invenId"]))

    by_inv: dict[str, dict] = {}
    for u in list((ur or {}).get("playerUnits") or []) + team1_raw + pvp_raw:
        if not isinstance(u, dict) or not u.get("invenId"):
            continue
        inv = str(u["invenId"])
        lv = int(u.get("unitLevel") or u.get("level") or 0)
        if u.get("lockYn") or u.get("useLab"):
            protected_ids.add(inv)
        prev = by_inv.get(inv)
        if prev is None or lv >= int(prev.get("unitLevel") or prev.get("level") or 0):
            by_inv[inv] = u

    all_units = list(by_inv.values())
    team1_units = [u for u in all_units if str(u["invenId"]) in team1_ids]
    team1_units.sort(
        key=lambda u: (_infer_unit_grade(u), int(u.get("unitLevel") or u.get("level") or 0)),
        reverse=True,
    )
    return team1_units, all_units, protected_ids


def _farm_reinforce_units(api, max_ops: int = 1, allow_fallback: bool = True, quest_mode: bool = False) -> int:
    """Safely level up fighters using low-tier unlocked fodder outside teams.

    When ``quest_mode=True`` (for Special Quest ``unit_reinforce``), prioritizes the
    cheapest target and feeds 1 material at a time so coin-tight accounts still clear
    the quest instead of failing on an expensive 5-material Team 1 upgrade.
    """
    ops = 0
    for _ in range(max(1, int(max_ops))):
        try:
            ur = api.player_units_equip(inven=True, team=True, deck=True)
        except Exception:
            break
        team1_units, all_units, protected_ids = _farm_collect_units_and_team(ur)
        not_max = lambda u: (
            not _is_material_leonard(u.get("unitCode") or "")
            and int(u.get("unitLevel") or u.get("level") or 1) < int(u.get("maxLevel") or u.get("playerUnitMaxLevel") or 140)
        )
        t1_cands = [u for u in team1_units if not_max(u)]
        other_cands = [u for u in all_units if not_max(u)]
        if quest_mode:
            t1_cands.sort(key=lambda u: (_infer_unit_grade(u), int(u.get("unitLevel") or u.get("level") or 0)))
            other_cands.sort(key=lambda u: (_infer_unit_grade(u), int(u.get("unitLevel") or u.get("level") or 0)))
            seen_t: set[str] = set()
            targets = []
            for u in t1_cands + other_cands:
                iid = str(u["invenId"])
                if iid not in seen_t:
                    seen_t.add(iid)
                    targets.append(u)
        else:
            other_cands.sort(
                key=lambda x: (_infer_unit_grade(x), int(x.get("unitLevel") or x.get("level") or 0)),
                reverse=True,
            )
            targets = t1_cands or other_cands
        if not targets:
            break

        reinforced = False
        for tgt in targets[: (6 if quest_mode else 1)]:
            tgt_id = str(tgt["invenId"])
            safe_fodder = [
                u for u in all_units
                if str(u["invenId"]) != tgt_id
                and str(u["invenId"]) not in protected_ids
                and _infer_unit_grade(u) <= 4
            ]
            if not safe_fodder and allow_fallback:
                safe_fodder = [
                    u for u in all_units
                    if str(u["invenId"]) != tgt_id
                    and str(u["invenId"]) not in protected_ids
                    and _infer_unit_grade(u) <= 6
                ]
            if not safe_fodder:
                continue
            safe_fodder.sort(key=lambda u: (_infer_unit_grade(u), int(u.get("unitLevel") or u.get("level") or 0)))
            batch_sizes = (1,) if quest_mode else (5, 1)
            for bsz in batch_sizes:
                mat_ids = [str(u["invenId"]) for u in safe_fodder[:bsz]]
                if not mat_ids:
                    continue
                try:
                    api.call("POST", f"/player/units/reinforce?reqId={int(time.time()*1000)}", json_body={
                        "invenId": tgt_id,
                        "materialInvenIds": mat_ids,
                    })
                    ops += 1
                    reinforced = True
                    break
                except Exception:
                    continue
            if reinforced:
                break
        if not reinforced:
            break
    return ops


def _farm_auto_equip_team(api, max_attach: int = 15) -> int:
    """Attach highest-grade unequipped gears into empty slots on Team 1 heroes."""
    attached = 0
    try:
        ur = api.player_units_equip(inven=True, team=True, deck=True)
        pi = api.player_item(equip=True)
    except Exception:
        return 0
    team1_units, all_units, _ = _farm_collect_units_and_team(ur)
    if not team1_units:
        team1_units = [
            u for u in sorted(
                all_units,
                key=lambda x: (_infer_unit_grade(x), int(x.get("unitLevel") or x.get("level") or 0)),
                reverse=True,
            )
            if not _is_material_leonard(u.get("unitCode") or "")
        ][:5]

    used_gear_ids: set[str] = set()
    for u in all_units:
        emap = u.get("equipMap")
        if isinstance(emap, dict):
            for gv in emap.values():
                if isinstance(gv, dict) and gv.get("invenId"):
                    used_gear_ids.add(str(gv["invenId"]))

    raw_gears = (
        list((pi or {}).get("playerEquipItems") or [])
        + list((ur or {}).get("playerEquipItems") or [])
        + list((ur or {}).get("playerEquips") or [])
    )
    free_by_type: dict[str, list[dict]] = {"WEAPON": [], "ARMOR": [], "ACCESSORY": []}
    seen_gears: set[str] = set()
    for eq in raw_gears:
        if not isinstance(eq, dict) or not eq.get("invenId"):
            continue
        eid = str(eq["invenId"])
        if eid in seen_gears or eid in used_gear_ids:
            continue
        if eq.get("unitInvenId") or eq.get("equipUnitInvenId") or eq.get("useUnitInvenId"):
            continue
        seen_gears.add(eid)
        et = _infer_equip_type(eq)
        free_by_type.setdefault(et, []).append(eq)

    for glist in free_by_type.values():
        glist.sort(
            key=lambda g: (int(g.get("grade") or 0), int(g.get("equipLevel") or g.get("level") or 0), int(g.get("invenId") or 0)),
            reverse=True,
        )

    for u in team1_units:
        if attached >= max_attach or _is_material_leonard(u.get("unitCode") or ""):
            continue
        emap = u.get("equipMap") if isinstance(u.get("equipMap"), dict) else {}
        filled_types = {str(k).upper() for k, v in emap.items() if v}
        for gv in emap.values():
            if isinstance(gv, dict):
                filled_types.add(_infer_equip_type(gv))
        for et in ("WEAPON", "ARMOR", "ACCESSORY"):
            if attached >= max_attach:
                break
            if et in filled_types or not free_by_type.get(et):
                continue
            eq = free_by_type[et].pop(0)
            try:
                api.call("POST", "/player/units/equip/attach", json_body={
                    "unitInvenId": str(u["invenId"]),
                    "equipType": et,
                    "equipInvenId": str(eq["invenId"]),
                })
                attached += 1
                filled_types.add(et)
            except Exception:
                free_by_type[et].insert(0, eq)
                break
    return attached


def _farm_run_special_quests(
    api, rsn: str, uid: str, short_tag: str, fid: str,
    wait_sec: int = 0, stop_ev=None, max_level: int = 0,
) -> dict:
    """Execute Special Quest #1 -> #30 via live game APIs.

    Returns summary dict ``{quests_claimed, ruby_bonus, last_stage, level, stopped}``.
    """
    from lgrgs_api.client.api import ApiError, StageEntry
    from lgrgs_api.client.battle_crypto import build_battle_log

    def _get_dq():
        return (api.call("GET", "/dailyquest") or {}).get("playerDailyQuest") or {}

    def _active_q(dq):
        for c in (dq.get("contents") or []):
            if c.get("availableProgress") and not c.get("receiveReward"):
                return c
        return None

    def _claim_ready():
        claimed_n = 0
        dq = {}
        while True:
            dq = _get_dq()
            qtype = dq.get("questType") or "NEWBI"
            got = 0
            for c in (dq.get("contents") or []):
                if c.get("missionComplete") and not c.get("receiveReward"):
                    idx = int(c.get("index"))
                    api.call("POST", f"/dailyquest/receive/reward/{qtype}/{idx}", json_body={})
                    claimed_n += 1
                    got += 1
                    rw = c.get("missionRewards") or []
                    rb_msg = next((f"+{r.get('amount')} Rb" for r in rw if r.get("rewardType") == "RUBY"), "")
                    _farm_log(f"📜 [{short_tag}] เควส #{idx+1} ({c.get('missionType')}) ✔ {rb_msg}".strip())
            if not got:
                break
        if claimed_n:
            try:
                api.giftbox_receive_all("gift")
            except Exception:
                pass
        return claimed_n, dq

    def _cleared_num():
        sl = api.stage_last()
        ls = (sl or {}).get("lastStage") or {}
        cl = _farm_stage_num(ls.get("stageCode") or "")
        if int(ls.get("clearCount") or 0) == 0:
            cl = max(0, cl - 1)
        return cl

    def _stage_win_safe(sc):
        try:
            return api.stage_win(sc, team_type="team1", wait_sec=wait_sec, rsn=rsn, uid=uid)
        except ApiError as e:
            if str(e.code) == "102201" and sc == "st01":
                api.stage_win("st01", tutorial_type="START", wait_sec=0, rsn=rsn, uid=uid)
                return api.stage_win("st01", team_type="team1", wait_sec=wait_sec, rsn=rsn, uid=uid)
            if str(e.code) in ("102101", "102102", "102003", "100501"):
                for box in ("gift", "friendship"):
                    try:
                        api.giftbox_receive_all(box)
                    except Exception:
                        pass
                return api.stage_win(sc, team_type="team1", wait_sec=wait_sec, rsn=rsn, uid=uid)
            raise

    total_claimed = 0
    last_stage = ""
    cur_level = 0
    cl_cache = None
    stopped = False

    aq = None
    last_dq = {}
    for _step in range(60):
        if stop_ev is not None and stop_ev.is_set():
            stopped = True
            break
        claimed_step, dq = _claim_ready()
        last_dq = dq or last_dq
        total_claimed += claimed_step
        aq = _active_q(dq)
        if not aq:
            break
        idx = int(aq.get("index") or 0) + 1
        mtype = str(aq.get("missionType") or "")
        if idx > 30:
            break

        if max_level > 0 and mtype in ("stage_main", "treasure", "stage_special"):
            if cur_level <= 0:
                try:
                    cur_level = int(((api.call("GET", "/home") or {}).get("player") or {}).get("level") or cur_level or 0)
                except Exception:
                    pass
            if cur_level >= max_level:
                _farm_log(f"🛑 [{short_tag}] ถึงเพดาน LV {cur_level}/{max_level} แล้ว — หยุดเควสที่ต้องลงด่าน")
                break

        if mtype == "stage_main":
            need = max(1, int(aq.get("completionCount") or 1) - int(aq.get("currentCount") or 0))
            cl = cl_cache if cl_cache is not None else _cleared_num()
            for _ in range(need):
                if stop_ev is not None and stop_ev.is_set():
                    stopped = True
                    break
                cl += 1
                sc = f"st{cl:02d}"
                out = _stage_win_safe(sc)
                sm = runner._summarize_stage_win(out)
                last_stage = sm.get("last_stage") or sc
                if isinstance(sm.get("level"), int):
                    cur_level = sm["level"]
            cl_cache = cl
        elif mtype == "unit_reinforce":
            done_rf = _farm_reinforce_units(api, max_ops=1, allow_fallback=True, quest_mode=True)
            if not done_rf:
                try:
                    api.giftbox_receive_all("gift")
                    done_rf = _farm_reinforce_units(api, max_ops=1, allow_fallback=True, quest_mode=True)
                except Exception:
                    pass
            if not done_rf:
                _farm_log(f"⏸ [{short_tag}] เควส #{idx} (Combine Rangers) ทำต่อไม่ได้ชั่วคราว (รอตัววัตถุดิบ/เหรียญเพิ่ม)")
                break
        elif mtype == "fort_upgrade_times":
            ok_fu = _farm_fort_upgrade_lowest(api, target_lv=99)
            if not ok_fu:
                try:
                    api.giftbox_receive_all("gift")
                    ok_fu = _farm_fort_upgrade_lowest(api, target_lv=99)
                except Exception:
                    pass
            if not ok_fu:
                _farm_log(f"⏸ [{short_tag}] เควส #{idx} (Upgrade Mineral) เหรียญยังไม่พอ")
                break
        elif mtype == "treasure":
            ar = str(aq.get("missionObject") or "ar01")
            anum = int(ar[2:])
            st_start, st_end = (anum - 1) * 12 + 1, anum * 12
            cl = cl_cache if cl_cache is not None else _cleared_num()
            for n in range(max(1, cl + 1), st_end + 1):
                if stop_ev is not None and stop_ev.is_set():
                    stopped = True
                    break
                sc = f"st{n:02d}"
                out = _stage_win_safe(sc)
                sm = runner._summarize_stage_win(out)
                last_stage = sm.get("last_stage") or sc
                if isinstance(sm.get("level"), int):
                    cur_level = sm["level"]
                cl = max(cl, n)
                _farm_db_update(fid, {"status": "running", "current_stage": sc, "last_stage": last_stage, "level": cur_level})
            cl_cache = cl
            tries = 0
            while not stopped and tries < 36:
                ki = api.call("GET", "/area/player/keyitem")
                ar_info = next((x for x in (ki.get("areaKeyItems") or []) if x.get("areaCode") == ar), {})
                missing_slots = [
                    slot_i for slot_i, skey in enumerate(("1", "2", "3"))
                    if not isinstance(ar_info.get(skey), dict) or int(ar_info.get(skey).get("grade") or 0) < 3
                ]
                if not missing_slots:
                    break
                for slot_i in missing_slots:
                    if stop_ev is not None and stop_ev.is_set():
                        stopped = True
                        break
                    pick = st_start + slot_i * 4 + (tries % 4)
                    out = _stage_win_safe(f"st{pick:02d}")
                    sm = runner._summarize_stage_win(out)
                    if isinstance(sm.get("level"), int):
                        cur_level = sm["level"]
                    tries += 1
                    if tries >= 36:
                        break
                aq2 = _active_q(_get_dq())
                if not aq2 or aq2.get("missionType") != "treasure" or aq2.get("missionComplete"):
                    break
        elif mtype == "gear_equip":
            eq_cnt = _farm_auto_equip_team(api, max_attach=3)
            if not eq_cnt:
                try:
                    api.giftbox_receive_all("gift")
                    eq_cnt = _farm_auto_equip_team(api, max_attach=3)
                except Exception:
                    pass
            if not eq_cnt:
                aq2 = _active_q(_get_dq())
                if not aq2 or aq2.get("missionComplete") or int(aq2.get("index") or 0) + 1 != idx:
                    continue
                _farm_log(f"⏸ [{short_tag}] เควส #{idx} (Equip Gear) ยังไม่มีเกียร์ว่างให้ใส่")
                break
        elif mtype == "stage_special":
            need = max(1, int(aq.get("completionCount") or 3) - int(aq.get("currentCount") or 0))
            sa = api.call("GET", "/special/area", params={"admission": "true"})
            adm_map = (sa or {}).get("playerSpecialStageAdmissionMap") or {}
            lv_now = int(((api.call("GET", "/home") or {}).get("player") or {}).get("level") or cur_level or 1)
            cands_sp = []
            for ar in ((sa or {}).get("areas") or []):
                if not isinstance(ar, dict) or not ar.get("useable", True):
                    continue
                for s in (ar.get("specialStages") or []):
                    sc = s.get("stageCode") or ""
                    r_lv = int(s.get("restrictionLevel") or 0)
                    max_a = int(s.get("admissionRestrictionCount") or 0)
                    used = int((adm_map.get(sc) or {}).get("admissionCount") or 0) if isinstance(adm_map.get(sc), dict) else int(adm_map.get(sc) or 0)
                    rem = (max_a - used) if max_a > 0 else 5
                    if sc and r_lv <= lv_now and rem > 0:
                        cands_sp.append((r_lv, int(s.get("needHeart") or 99), sc, rem))
            cands_sp.sort()
            sc_list = []
            for _, _, sc, rem in cands_sp:
                sc_list.extend([sc] * rem)
                if len(sc_list) >= need:
                    break
            if not sc_list:
                _farm_log(f"⏸ [{short_tag}] เควส #{idx} (Special Stage) ยังไม่มีด่านพิเศษที่ลงได้ (LV {lv_now})")
                break
            sp_failed = False
            for sc in sc_list[:need]:
                try:
                    ent_raw = api.call("POST", f"/special/stage/enter/{sc}", json_body={
                        "friendUid": "", "guildMemberUid": "", "itemCodes": [], "mercenaryUid": "",
                        "stageCode": sc, "teamType": "team1",
                    })
                    ent = StageEntry.from_payload(ent_raw, sc)
                    blog = build_battle_log(sc, ent.battle_sn, ent, rsn=rsn, uid=uid, win=True, duration_sec=0, team_type="team1")
                    api.call("POST", f"/special/stage/save/{ent.battle_sn}/{sc}", json_body=blog)
                except Exception:
                    sp_failed = True
                    break
            if sp_failed:
                break
        elif mtype in ("battle_pvp", "pvp_victory"):
            need = max(1, int(aq.get("completionCount") or 1) - int(aq.get("currentCount") or 0))
            ur = api.player_units_equip(inven=True, team=True, deck=True)
            if not (((ur or {}).get("playerUnitTeamGroupMap") or {}).get("pvpteam") or {}).get("1"):
                good = [x for x in ((ur or {}).get("playerUnits") or []) if not _is_material_leonard(x.get("unitCode") or "")]
                if good:
                    api.save_unit_team({i: str(good[i]["invenId"]) for i in range(min(5, len(good)))}, team_type="pvpteam", represental_team_no=1)
            api.call("GET", "/pvp/main")
            pvp_failed = False
            for _ in range(need):
                try:
                    opp = api.call("GET", "/pvp/battle/pick/opponent", params={"pickAgain": "false"})
                    info = (opp or {}).get("playerPvPOpponentInfo") or {}
                    ou, bt = info.get("opponentUid") or "", info.get("pvpBattleType") or "NORMAL"
                    ent_raw = api.call("POST", f"/pvp/battle/enter/{bt}", json_body={
                        "opponentUid": ou, "pvpBattleType": bt, "itemCodes": [], "teamType": "pvpteam",
                    })
                    opp_hp = int(((ent_raw.get("opponentBattleInfo") or {}).get("machine") or {}).get("hp") or 300000)
                    ent = StageEntry.from_payload(ent_raw, bt)
                    blog = build_battle_log(ou, ent.battle_sn, ent, rsn=rsn, uid=uid, win=True, duration_sec=0, team_type="pvpteam", enemy_tower_hp=opp_hp)
                    blog["opponentUid"] = ou
                    api.call("POST", f"/pvp/battle/save/{ent.battle_sn}/{bt}", json_body=blog)
                except Exception:
                    pvp_failed = True
                    break
            if pvp_failed:
                break
        elif mtype == "exp_booster":
            try:
                api.call("POST", "/player/item/purchase", json_body={"gameItemCodes": ["exp-01"]})
            except Exception:
                _farm_log(f"⏸ [{short_tag}] เควส #{idx} (EXP Booster) ซื้อไม่สำเร็จ (เหรียญอาจไม่พอ)")
                break
        elif mtype == "guild_join":
            joined = False
            for _ in range(6):
                gl = api.call("POST", "/guild/list", json_body={})
                for g in ((gl or {}).get("guildList") or []):
                    if g.get("gid") and g.get("guildAdmissionType") == "FREE_JOIN" and int(g.get("currentMemberCount") or 50) < 49:
                        try:
                            api.call("POST", f"/guild/{g['gid']}/admission", json_body={})
                            joined = True
                            break
                        except Exception:
                            pass
                if joined:
                    break
            if not joined:
                break
        elif mtype == "guild_help":
            gm = api.call("GET", "/guild", params={"isReload": "true"})
            gid = ((gm or {}).get("guild") or {}).get("gid") or (gm or {}).get("gid") or ""
            sent_help = False
            if gid:
                ml = api.call("GET", f"/guild/{gid}/member/list")
                other_uids = [m.get("uid") for m in ((ml or {}).get("guildMemberList") or []) if isinstance(m, dict) and m.get("uid") and m.get("uid") != uid]
                if other_uids:
                    api.call("POST", f"/guild/member/{gid}/help/all", json_body={"receiverUids": other_uids[:5]})
                    sent_help = True
            if not sent_help:
                break
        else:
            break

    if not stopped:
        claimed_end, dq_end = _claim_ready()
        last_dq = dq_end or last_dq
        total_claimed += claimed_end
    rem_q = _active_q(last_dq)
    rem_idx = (int(rem_q.get("index") or 0) + 1) if rem_q else 0
    rem_type = str(rem_q.get("missionType") or "") if rem_q else ""
    all_cleared = (rem_q is None)
    actionable_cleared = (rem_q is None) or (rem_idx >= 25)
    return {
        "quests_claimed": total_claimed,
        "last_stage": last_stage,
        "level": cur_level,
        "stopped": stopped,
        "all_cleared": all_cleared,
        "actionable_cleared": actionable_cleared,
        "remaining_index": rem_idx,
        "remaining_type": rem_type,
    }


_ACTIVE_FARM_BALANCER = [None]


class _FarmRetryingApi:
    """Routes helper API calls through ``call_fn`` and tracks swapped underlying ``api``."""

    def __init__(self, getter, call_fn):
        self._get = getter
        self._call_fn = call_fn

    def __getattr__(self, name: str):
        attr = getattr(self._get(), name)
        if not callable(attr) or name in ("load_cookies",):
            return attr
        def _wrapped(*args, **kwargs):
            return self._call_fn(lambda: getattr(self._get(), name)(*args, **kwargs), name)
        return _wrapped

    @property
    def login_result(self):
        return self._get().login_result

    @login_result.setter
    def login_result(self, val):
        self._get().login_result = val

    @property
    def session(self):
        return self._get().session


def _write_pref_xml_atomic(xml_path: str, udid: str, lf_ac: str, nation: str = "TH", lock=None) -> bool:
    """Persist rotated/revived ``LF_AC`` back into a ``_LINE_COCOS_PREF_KEY.xml`` file."""
    if not xml_path or not udid or not lf_ac:
        return False
    try:
        from lgrgs_api.client import guest as _guest
        data = _guest.build_pref_xml(udid, lf_ac, nation_code=nation or "TH").encode("utf-8")
        if lock is not None:
            with lock:
                with open(xml_path, "wb") as fw:
                    fw.write(data)
        else:
            with open(xml_path, "wb") as fw:
                fw.write(data)
        return True
    except Exception:
        return False


def _save_help_xml_copy(xml_path: str, orig_filename: str, udid: str, xid: str = "") -> str:
    """Save a revived XML into ``help-xml/<original_filename>`` keeping its original name."""
    if not xml_path or not os.path.isfile(xml_path):
        return ""
    os.makedirs(HELP_XML_DIR, exist_ok=True)
    base_name = os.path.basename((orig_filename or "revived.xml").replace("\\", "/")).strip() or "revived.xml"
    if not base_name.lower().endswith(".xml"):
        base_name += ".xml"
    dest = os.path.join(HELP_XML_DIR, base_name)
    if os.path.isfile(dest) and udid:
        try:
            with open(dest, "r", encoding="utf-8", errors="replace") as fh:
                existing = _parse_pref_xml(fh.read())
            if existing and existing.get("udid") and existing["udid"] != udid:
                stem, ext = os.path.splitext(base_name)
                suffix = (xid or uuid.uuid4().hex)[-4:]
                dest = os.path.join(HELP_XML_DIR, f"{stem}_{suffix}{ext}")
        except Exception:
            pass
    with open(xml_path, "rb") as rf:
        raw = rf.read()
    tmp = f"{dest}.{threading.get_ident()}.tmp"
    with open(tmp, "wb") as wf:
        wf.write(raw)
    os.replace(tmp, dest)
    return dest


def _revive_guest_session(api, udid: str, nation: str = "TH", proxy: str | None = None,
                          xml_path: str = "", lock=None, orig_lf: str = "") -> str:
    """Revive an expired GUEST XML via Trident `check/GUEST` OR `cc + guestCookie` without MuMu."""
    from lgrgs_api.client import guest as _guest
    auth = None
    try:
        auth = _guest.guest_check(udid, timeout=15.0, proxy=proxy)
    except Exception as exc:
        if "404" not in str(exc) and "AUTH_404" not in str(exc):
            raise
    if auth and auth.cc:
        lres = _guest.guest_login_cc(auth.cc, nation_code=nation or "TH", timeout=15.0, proxy=proxy)
        new_lf = str((lres or {}).get("lf_ac") or "").strip()
        if new_lf:
            api.load_cookies({"LF_AC": new_lf, "guestCookie": new_lf, "cc": auth.cc, "udid": udid})
            _write_pref_xml_atomic(xml_path, udid, new_lf, nation=nation, lock=lock)
            return new_lf

    # Legacy fallback: Trident cc + existing guestCookie (handles pre-Trident XMLs like 808ccc62 / 208aae08)
    ck = api.dump_cookies()
    gc = str(orig_lf or ck.get("guestCookie") or ck.get("LF_AC") or "").strip()
    if not gc:
        return ""
    try:
        lres = _guest.guest_login_cookie_combo(gc, udid, nation_code=nation or "TH", timeout=15.0, proxy=proxy)
    except Exception as c_exc:
        cs = str(c_exc)
        if "401" in cs:
            # Cached helper_cc may have expired -> force-refresh helper_cc once before giving up
            try:
                fresh_cc = _guest.get_helper_cc(proxy=proxy, force_refresh=True, timeout=15.0)
                lres = _guest.guest_login_cookie_combo(
                    gc, udid, nation_code=nation or "TH", helper_cc=fresh_cc, timeout=15.0, proxy=proxy
                )
            except Exception as c_exc2:
                cs2 = str(c_exc2)
                if "401" in cs2 or "AUTH_404" in cs2:
                    return ""
                raise
        elif "AUTH_404" in cs:
            return ""
        else:
            raise
    new_lf = str((lres or {}).get("lf_ac") or "").strip()
    combo_cc = str((lres or {}).get("cc") or "").strip()
    if not new_lf:
        return ""
    api.load_cookies({"LF_AC": new_lf, "guestCookie": new_lf, "cc": combo_cc, "udid": udid})
    _write_pref_xml_atomic(xml_path, udid, new_lf, nation=nation, lock=lock)
    return new_lf


def _login_or_revive_xml(api, udid: str, orig_lf: str, nation: str = "TH",
                         proxy: str | None = None, xml_path: str = "", lock=None) -> tuple[dict, str]:
    """Try existing ``LF_AC`` -> ``/login`` -> Trident ``check/GUEST`` and return ``(home, new_lf)``."""
    from lgrgs_api.client.api import ApiError

    api.load_cookies({"LF_AC": orig_lf, "guestCookie": orig_lf, "udid": udid})
    try:
        home = api.call("GET", "/home")
        new_lf = api.dump_cookies().get("LF_AC") or orig_lf
    except ApiError as e_home:
        if str(e_home.code) != "401":
            raise
        try:
            api.login()
            home = api.call("GET", "/home")
            new_lf = api.dump_cookies().get("LF_AC") or orig_lf
        except ApiError as e_log:
            if str(e_log.code) != "401":
                raise
            new_lf = _revive_guest_session(api, udid, nation=nation, proxy=proxy, xml_path=xml_path, lock=lock, orig_lf=orig_lf)
            if not new_lf:
                raise RuntimeError("กู้ไม่ได้: 401 ทั้ง Trident check/GUEST และ cc+guestCookie (บัญชีถูกขาย/ลบแล้ว)")
            home = api.call("GET", "/home")
    if new_lf and new_lf != orig_lf:
        _write_pref_xml_atomic(xml_path, udid, new_lf, nation=nation, lock=lock)
    return dict(home or {}), str(new_lf or orig_lf)


def _farm_run_one(fid: str, opts: dict, proxy_fn=None, stop_ev=None, proxy_bal=None) -> dict:
    """Farm normal stages (e.g. st01..st150) and/or Special Quests (#1..#30) on one .xml account."""
    from lgrgs_api.client.api import LgrgsApi, ApiError

    t0 = time.time()
    db = _farm_db_load()
    rec = db.get(fid)
    if not rec:
        raise ValueError("no such farm record")

    xml_path = rec.get("xml_path") or ""
    if not os.path.isfile(xml_path):
        raise FileNotFoundError("ไม่พบไฟล์ XML ต้นฉบับ")
    with open(xml_path, "r", encoding="utf-8", errors="replace") as fh:
        parsed = _parse_pref_xml(fh.read())
    if not parsed:
        raise ValueError("อ่าน _UDID / LF_AC จากไฟล์ XML ไม่ได้")

    lf = parsed["LF_AC"]
    udid = parsed["udid"]
    nation = parsed.get("nation") or "TH"
    start_stage = max(1, min(999, int(opts.get("start_stage") or 1)))
    raw_end = int(opts.get("end_stage") if opts.get("end_stage") is not None else 150)
    end_stage = 999 if raw_end <= 0 else max(start_stage, min(999, raw_end))
    repeat_max_stage = bool(opts.get("repeat_max_stage", False))
    skip_cleared = bool(opts.get("skip_cleared", True))
    fill_team5 = bool(opts.get("fill_team5", True))
    team_mode = str(opts.get("team_mode") or "low_first")
    do_special_quest = bool(opts.get("do_special_quest", False))
    upgrade_mineral = bool(opts.get("upgrade_mineral", False))
    buy_exp_boost = bool(opts.get("buy_exp_boost", False))
    max_level = max(0, int(opts.get("max_level") or 0))
    auto_giftbox = bool(opts.get("auto_giftbox", True))
    rename_xml = bool(opts.get("rename_xml", True))
    wait_sec = max(0, min(10, int(opts.get("wait_sec") or 0)))

    cur_proxy = proxy_bal.acquire() if proxy_bal is not None else (proxy_fn() if proxy_fn else None)
    short_fid = (rec.get("rsn") or rec.get("filename") or fid)[:18]
    _use_fast_pool = (proxy_bal is not None and len(proxy_bal) > 0) or (proxy_fn is not None)

    def _make_api(px: str | None, cookies: dict | None = None, lr=None, res_ts: int = 0) -> LgrgsApi:
        a = LgrgsApi(
            proxy=px,
            resource_timestamp=res_ts,
            timeout=(12.0 if _use_fast_pool else 30.0),
            retries=(0 if _use_fast_pool else 1),
        )
        a.load_cookies(cookies or {"LF_AC": lf, "guestCookie": lf, "udid": udid})
        if lr is not None:
            a.login_result = lr
        return a

    _raw_api = _make_api(cur_proxy)

    def _proxy_label(px: str | None) -> str:
        if not px:
            return "direct"
        at = px.rfind("@")
        return px[at + 1:] if at >= 0 else px.split("://", 1)[-1]

    def _swap_api_proxy(reason: str, exc=None) -> bool:
        nonlocal cur_proxy, _raw_api
        old_px = cur_proxy
        if proxy_bal is not None:
            cur_proxy = proxy_bal.swap(old_px, failed=True)
        elif proxy_fn is not None:
            nxt = proxy_fn()
            if nxt == old_px:
                nxt = proxy_fn()
            cur_proxy = nxt
        elif exc is not None and _is_ipban(exc):
            return _rotate_ip(f"farm:{fid}:{reason}")
        else:
            return False
        try:
            old_cookies = {c.name: c.value for c in _raw_api.session.cookies}
        except Exception:
            old_cookies = {}
        old_lr = _raw_api.login_result
        old_ts = int(getattr(_raw_api, "resource_timestamp", 0) or 0)
        _raw_api = _make_api(cur_proxy, cookies=old_cookies or None, lr=old_lr, res_ts=old_ts)
        _farm_log(f"🔄 [{short_fid}] {reason} — สลับ proxy {_proxy_label(old_px)} → {_proxy_label(cur_proxy)}")
        return True

    def _call_with_retry(fn, label: str):
        last_e = None
        pool_n = len(proxy_bal) if proxy_bal is not None else 0
        has_pool = (proxy_bal is not None and pool_n > 0) or (proxy_fn is not None)
        max_tries = max(6, min(12, pool_n + 3)) if has_pool else 4
        tried_401_login = False
        tried_401_revive = False
        tried_401_swap = False
        for attempt in range(max_tries):
            try:
                res = fn()
                if proxy_bal is not None and cur_proxy:
                    proxy_bal.report_ok(cur_proxy)
                return res
            except Exception as exc:
                last_e = exc
                is_last = attempt >= max_tries - 1
                if isinstance(exc, ApiError) and str(exc.code) == "401" and not is_last:
                    if not tried_401_login:
                        tried_401_login = True
                        try:
                            _raw_api.login()
                            _nlf = _raw_api.dump_cookies().get("LF_AC") or ""
                            if _nlf and _nlf != lf:
                                _write_pref_xml_atomic(xml_path, udid, _nlf, nation=nation, lock=FARM_LOCK)
                            continue
                        except Exception as login_exc:
                            if has_pool and (_is_ipban(login_exc) or _is_transient(login_exc)):
                                _swap_api_proxy(f"{label}:401-login", login_exc)
                                continue
                    if not tried_401_revive:
                        tried_401_revive = True
                        try:
                            _rev_lf = _revive_guest_session(
                                _raw_api, udid, nation=nation, proxy=cur_proxy, xml_path=xml_path, lock=FARM_LOCK, orig_lf=lf
                            )
                            if _rev_lf:
                                _farm_log(f"🩺 [{short_fid}] ชุบ session 401 จาก UDID สำเร็จ (ไม่ต้องเปิด MuMu)")
                                continue
                        except Exception as rev_exc:
                            if has_pool and (_is_ipban(rev_exc) or _is_transient(rev_exc)):
                                _swap_api_proxy(f"{label}:401-revive", rev_exc)
                                continue
                    if has_pool and not tried_401_swap:
                        tried_401_swap = True
                        _swap_api_proxy(f"{label}:401", exc)
                        continue
                if not is_last and (_is_ipban(exc) or _is_transient(exc)):
                    if has_pool:
                        _swap_api_proxy(f"{label}:{str(exc)[:36]}", exc)
                    elif _is_ipban(exc):
                        _rotate_ip(f"farm:{fid}:{label}")
                    else:
                        time.sleep(2)
                    continue
                raise last_e
        raise last_e

    api = _FarmRetryingApi(lambda: _raw_api, _call_with_retry)
    try:
        home = _call_with_retry(lambda: _raw_api.call("GET", "/home"), "home")
        if not isinstance(home, dict):
            raise RuntimeError("เข้าเกมไม่สำเร็จ (/home)")
        player = home.get("player") or {}
        rsn = str(player.get("rsn") or "").strip()
        uid = str(player.get("uid") or "").strip()
        pre_level = int(player.get("level") or 0)
        cur_level = pre_level
        pre_ruby = _extract_ruby_balance(home)
        cur_ruby = pre_ruby
        cur_last = str(player.get("lastStageCode") or "").strip()
        hearts_obj = player.get("hearts") or {}
        cur_hearts = int(hearts_obj.get("total") or 0) if isinstance(hearts_obj, dict) else None

        # Step 1: Fill Team 1 to 5 units (starter / low-cost / mixed) before farming
        team_codes: list[str] = []
        if api.login_result is None and uid:
            import types as _t
            api.login_result = _t.SimpleNamespace(uid=uid, rsn=rsn)
        if fill_team5:
            try:
                u_res = _call_with_retry(
                    lambda: _raw_api.player_units_equip(inven=True, team=True, deck=True),
                    "equip",
                )
                owned = list((u_res or {}).get("playerUnits") or [])
                tmap = ((u_res or {}).get("playerUnitTeamGroupMap") or {}).get("team1") or {}
                if isinstance(tmap, dict):
                    for tlist in tmap.values():
                        if isinstance(tlist, list):
                            owned.extend(tlist)
                deck_slots, team_codes = _farm_pick_team5(owned, mode=team_mode)
                if deck_slots:
                    _call_with_retry(
                        lambda: _raw_api.save_unit_team(deck_slots, team_type="team1", represental_team_no=1),
                        "save_team",
                    )
            except Exception:
                pass

        short_tag = rsn or (rec.get("filename") or fid)[:18]
        applied_nick = ""
        _cname = str(opts.get("custom_name") or "").strip()
        if _cname:
            applied_nick = runner.apply_custom_nickname(
                api,
                _cname,
                rsn=rsn,
                uid=uid,
                seq=int(opts.get("_seq") or 1),
                filename=str(rec.get("filename") or ""),
                on_log=lambda m: _farm_log(f"[{short_tag}] {m}"),
            )
        exp_boost_until_ms = 0
        if buy_exp_boost:
            _ok_exp, exp_boost_until_ms = _farm_ensure_exp_boost(api, player_obj=player, exp_until_ms=0, short_tag=short_tag)

        sq_claimed = 0
        sq_actionable_done = not do_special_quest
        sq_rem_idx = 0
        sq_rem_type = ""
        if do_special_quest:
            _farm_log(f"📜 [{short_tag}] เริ่มทำ Special Quest #1→#30...")
            _farm_db_update(fid, {
                "status": "running", "rsn": rsn, "pre_level": pre_level, "level": cur_level,
                "pre_ruby": pre_ruby, "ruby": cur_ruby, "team_codes": team_codes,
                "current_stage": "quest", "error": "",
            })
            try:
                sq_res = _farm_run_special_quests(
                    api, rsn, uid, short_tag, fid,
                    wait_sec=wait_sec, stop_ev=stop_ev, max_level=max_level,
                )
                sq_claimed = int(sq_res.get("quests_claimed") or 0)
                sq_actionable_done = bool(sq_res.get("actionable_cleared"))
                sq_rem_idx = int(sq_res.get("remaining_index") or 0)
                sq_rem_type = str(sq_res.get("remaining_type") or "")
                if sq_res.get("last_stage"):
                    cur_last = str(sq_res["last_stage"])
                if sq_res.get("level"):
                    cur_level = int(sq_res["level"])
                if sq_res.get("stopped"):
                    stop_reason = "stopped"
            except Exception as sq_exc:
                _farm_log(f"⚠️ [{short_tag}] Special Quest หยุดกลางคัน: {str(sq_exc)[:90]}")
            if buy_exp_boost and exp_boost_until_ms <= int(time.time() * 1000) + 60_000:
                _ok_exp, exp_boost_until_ms = _farm_ensure_exp_boost(api, player_obj=None, exp_until_ms=exp_boost_until_ms, short_tag=short_tag)

        # Prime /dailyquest before stage farming even when do_special_quest=False so
        # Newbie Quest #0 ("Clear Main Stage 0/3") tracks progress instead of staying 0/3.
        if not do_special_quest:
            try:
                api.call("GET", "/dailyquest")
            except Exception:
                pass

        # Step 2: Auto-detect exact latest stage via GET /stage/last (clearCount tells us
        # whether lastStage was actually cleared or only entered before an interruption)
        last_num = _farm_stage_num(cur_last)
        if last_num == 1 and cur_level <= 1:
            effective_cleared = 0
        else:
            effective_cleared = last_num
        try:
            sl = _call_with_retry(lambda: _raw_api.stage_last(), "stage_last")
            ls = (sl or {}).get("lastStage") if isinstance(sl, dict) else None
            if isinstance(ls, dict):
                ls_code = str(ls.get("stageCode") or "").strip()
                ls_num = _farm_stage_num(ls_code)
                ls_clear_cnt = int(ls.get("clearCount") or 0)
                if ls_num > 0:
                    cur_last = ls_code
                    if ls_clear_cnt > 0:
                        effective_cleared = ls_num
                    else:
                        # Entered but not yet cleared -> resume RIGHT on ls_num!
                        effective_cleared = max(0, ls_num - 1)
        except Exception:
            pass

        cur_n = max(start_stage, effective_cleared + 1) if skip_cleared else start_stage
        total_to_run = max(0, end_stage - cur_n + 1)
        stages_done = 0
        if not locals().get("stop_reason"):
            stop_reason = ""

        if total_to_run == 0 or (max_level > 0 and cur_level >= max_level):
            _farm_log(f"🎯 [{short_tag}] ผ่านถึง {cur_last or f'st{effective_cleared:02d}'} (LV {cur_level}) แล้ว — ข้ามลงด่านไปรับของเลย")
        else:
            _farm_log(f"▶ [{short_tag}] ดักจับด่านล่าสุด: {cur_last or 'เริ่มต้น'} → วิ่ง st{cur_n:02d}→st{end_stage:02d} (ทีม {len(team_codes)} ตัว · LV {pre_level} · {pre_ruby if pre_ruby is not None else '?'} Rb)")

        _farm_db_update(fid, {
            "status": "running",
            "rsn": rsn,
            "pre_level": pre_level,
            "level": cur_level,
            "pre_ruby": pre_ruby,
            "ruby": cur_ruby,
            "hearts": cur_hearts,
            "last_stage": cur_last,
            "current_stage": f"st{cur_n:02d}" if total_to_run else cur_last,
            "stages_done": 0,
            "stages_total": total_to_run,
            "team_codes": team_codes,
            "error": "",
        })

        # Step 3: Farm stages sequentially up to end_stage (auto-stopping cleanly at server max stage)
        n = cur_n
        giftbox_refilled = False
        cleared_this_run: set[int] = set()
        stepped_back: set[int] = set()

        def _play_stage_once(stage_no: int, is_progression: bool) -> str:
            nonlocal cur_level, cur_ruby, cur_last, effective_cleared, stages_done, giftbox_refilled, exp_boost_until_ms
            if buy_exp_boost:
                now_ms = int(time.time() * 1000)
                if exp_boost_until_ms <= now_ms + 60_000 and (exp_boost_until_ms > 0 or stages_done % 10 == 0):
                    _ok_exp, new_until = _farm_ensure_exp_boost(api, player_obj=None, exp_until_ms=exp_boost_until_ms, short_tag=short_tag)
                    if _ok_exp:
                        exp_boost_until_ms = new_until
            sc_code = f"st{stage_no:02d}"
            t_st = time.time()
            while True:
                try:
                    out = _call_with_retry(
                        lambda _sc=sc_code: _raw_api.stage_win(
                            _sc, team_type="team1", wait_sec=wait_sec, rsn=rsn, uid=uid,
                        ),
                        sc_code,
                    )
                    break
                except ApiError as exc:
                    ecode = str(exc.code)
                    emsg = str(exc).lower()
                    if stage_no == 1 and ecode in ("102201", "102001", "102100", "100400"):
                        api.stage_win("st01", tutorial_type="START", wait_sec=0, rsn=rsn, uid=uid)
                        out = _call_with_retry(
                            lambda: _raw_api.stage_win("st01", team_type="team1", wait_sec=wait_sec, rsn=rsn, uid=uid),
                            "st01_retry",
                        )
                        break
                    if ecode in ("102101", "102102", "102003", "100501") or "heart" in emsg:
                        if auto_giftbox and not giftbox_refilled:
                            giftbox_refilled = True
                            _farm_log(f"🪶 [{short_tag}] ขนนกหมดที่ {sc_code} — เติมจากกล่องจดหมาย...")
                            for box in ("gift", "friendship"):
                                try:
                                    api.giftbox_receive_all(box)
                                except Exception:
                                    pass
                            continue
                        return "no_hearts"
                    if ecode == "102201" and is_progression and stage_no > 1:
                        if (stage_no - 1) not in cleared_this_run and stage_no not in stepped_back and effective_cleared < (stage_no - 1):
                            return "step_back"
                        return "server_max"
                    if is_progression and stage_no > 1 and (
                        ecode in ("102001", "100400", "102202", "404", "400")
                        or any(k in emsg for k in ("not found", "invalid", "not exist", "stage"))
                    ):
                        return "server_max"
                    raise

            sm = runner._summarize_stage_win(out)
            cleared_this_run.add(stage_no)
            stages_done += 1
            if isinstance(sm.get("level"), int):
                cur_level = sm["level"]
                if pre_ruby is not None and cur_level >= pre_level:
                    cur_ruby = pre_ruby + 3 * (cur_level - pre_level)
            if sm.get("last_stage"):
                cur_last = str(sm["last_stage"])
                effective_cleared = max(effective_cleared, _farm_stage_num(cur_last))
            else:
                cur_last = sc_code
                effective_cleared = max(effective_cleared, stage_no)
            giftbox_refilled = False

            tag_ico = "🐔" if is_progression else "🔥"
            tot_disp = total_to_run if (is_progression and end_stage < 999) else stages_done
            _farm_log(f"{tag_ico} [{short_tag}] {sc_code} ✔ ({stages_done}/{tot_disp}) · LV {cur_level} · ~{cur_ruby if cur_ruby is not None else '?'} Rb ({time.time()-t_st:.1f}s)")
            _farm_db_update(fid, {
                "status": "running",
                "level": cur_level,
                "ruby": cur_ruby,
                "last_stage": cur_last,
                "current_stage": sc_code,
                "stages_done": stages_done,
                "stages_total": max(stages_done, total_to_run if end_stage < 999 else stages_done),
                "elapsed_ms": int((time.time() - t0) * 1000),
            })
            return "ok"

        while n <= end_stage and not stop_reason:
            if stop_ev is not None and stop_ev.is_set():
                stop_reason = "stopped"
                break
            if max_level > 0 and cur_level >= max_level:
                _farm_log(f"🛑 [{short_tag}] ถึงเพดาน LV {cur_level}/{max_level} แล้ว — หยุดลงด่านเพื่อไม่ให้เวลเกิน")
                break
            res_st = _play_stage_once(n, is_progression=True)
            if res_st == "step_back":
                stepped_back.add(n)
                if (effective_cleared + 1) < n:
                    n = max(1, effective_cleared + 1)
                else:
                    n = n - 1
                    effective_cleared = min(effective_cleared, n - 1)
                total_to_run = max(stages_done, stages_done + (end_stage - n + 1))
                _farm_log(f"↩ [{short_tag}] st{n:02d} ยังไม่ปลดล็อก (102201) — ถอยไปเคลียร์ก่อน")
                continue
            if res_st == "server_max":
                total_to_run = stages_done
                _farm_log(f"🏁 [{short_tag}] ถึงด่านล่าสุด/ตันสุดของเกมแล้วที่ {cur_last or f'st{effective_cleared:02d}'}")
                break
            if res_st == "no_hearts":
                stop_reason = f"ขนนกหมดที่ st{n:02d}"
                _farm_log(f"⏸ [{short_tag}] {stop_reason}")
                break
            n += 1

        if repeat_max_stage and not stop_reason and effective_cleared >= 1 and (max_level == 0 or cur_level < max_level):
            rep_no = effective_cleared
            _farm_log(f"🔥 [{short_tag}] วนบี้ด่านสูงสุด st{rep_no:02d} ต่อเพื่อดัน LV (ปัจจุบัน {cur_level}/{max_level or '∞'})...")
            for _rep in range(5000):
                if stop_ev is not None and stop_ev.is_set():
                    stop_reason = "stopped"
                    break
                if max_level > 0 and cur_level >= max_level:
                    _farm_log(f"🛑 [{short_tag}] ถึงเพดาน LV {cur_level}/{max_level} แล้ว — จบการวนบี้")
                    break
                res_rep = _play_stage_once(rep_no, is_progression=False)
                if res_rep == "no_hearts":
                    stop_reason = f"ขนนกหมดขณะวนบี้ st{rep_no:02d}"
                    _farm_log(f"⏸ [{short_tag}] {stop_reason}")
                    break
            total_to_run = stages_done
        elif end_stage >= 999 and not stop_reason:
            total_to_run = stages_done

        # Step 4: Claim ALL rewards after reaching target stage
        # (Popup -> Missions [up to 3 chained passes] -> 7-Day -> Giftbox)
        claims = {"missions": 0, "sevendays": 0, "popups": 0, "giftbox": 0}
        if auto_giftbox and stop_reason != "stopped":
            _farm_log(f"🎁 [{short_tag}] ถึง {cur_last or f'st{end_stage:02d}'} — กำลังรับของครบ (ภารกิจ + 7วัน + Popup + กล่อง)...")
            # (a) Auto-discovered Popup rewards
            try:
                nation = parsed.get("nation") or "TH"
                h_raw = api.call("GET", f"/home/raw?isFirst=true&Timestamp={int(time.time()*1000)}&marketLocale={nation}")
                auto_codes, has_pop_field = runner.extract_rewardable_popup_codes(h_raw)
                if auto_codes:
                    runner.record_live_popup_codes(auto_codes)
                pop_list = list(auto_codes) if has_pop_field else runner.get_cached_popup_codes(include_fallback=True)
                for pcode in pop_list:
                    try:
                        api.popup_reward(pcode)
                        claims["popups"] += 1
                    except Exception:
                        pass
            except Exception:
                pass

            # (b) Missions (up to 3 passes so chained stage/level-up tiers are also collected)
            for _mpass in range(3):
                try:
                    ml = api.mission_list()
                    mnos = _collect_claimable_missions(ml)
                    if not mnos:
                        break
                    claimed_pass = 0
                    for mno in mnos:
                        try:
                            api.mission_receive(mno)
                            claims["missions"] += 1
                            claimed_pass += 1
                        except Exception:
                            pass
                    if claimed_pass == 0:
                        break
                except Exception:
                    break

            # (c) 7-day rewards (attendance + daily + final)
            try:
                raw_sd = api.sevendays_list()
                events = raw_sd if isinstance(raw_sd, list) else ([raw_sd] if isinstance(raw_sd, dict) else [])
                for ev in events:
                    if not isinstance(ev, dict):
                        continue
                    seq = int(ev.get("seq") or 0)
                    if seq <= 0:
                        continue
                    for att in (ev.get("playerAttendanceMissions") or []):
                        if isinstance(att, dict) and att.get("missionComplete") and not att.get("receiveReward"):
                            day_no = int(att.get("missionCondition") or 0)
                            if day_no > 0:
                                try:
                                    api.sevendays_claim_attendance(seq, day_no)
                                    claims["sevendays"] += 1
                                except Exception:
                                    pass
                    for daily in (ev.get("playerDailyMissions") or []):
                        if not isinstance(daily, dict):
                            continue
                        mday = int(daily.get("day") or 0)
                        for det in (daily.get("detail") or []):
                            if isinstance(det, dict) and det.get("missionComplete") and not det.get("receiveReward"):
                                mtype = str(det.get("missionType") or "")
                                sn = str(det.get("missionObject") or "0")
                                if mtype:
                                    try:
                                        api.sevendays_claim_daily(seq, mday, mtype, sn)
                                        claims["sevendays"] += 1
                                    except Exception:
                                        pass
                    if ev.get("finalMissionComplete") and not ev.get("receiveFinalReward"):
                        try:
                            api.sevendays_claim_final(seq)
                            claims["sevendays"] += 1
                        except Exception:
                            pass
            except Exception:
                pass

            # (d) Giftbox receive all LAST so rewards dropped by missions/7-day/popup are claimed too
            for box in ("gift", "friendship"):
                try:
                    gres = api.giftbox_receive_all(box)
                    claims["giftbox"] += len((gres or {}).get("received") or {})
                except Exception:
                    pass

            _farm_log(
                f"🎁 [{short_tag}] รับของครบ: ภารกิจ {claims['missions']} · 7วัน {claims['sevendays']} · Popup {claims['popups']} · กล่อง {claims['giftbox']}"
            )

        try:
            h_end = _call_with_retry(lambda: _raw_api.call("GET", "/home"), "home_end")
            if isinstance(h_end, dict):
                pe = h_end.get("player") or {}
                cur_level = int(pe.get("level") or cur_level or 0)
                cur_last = str(pe.get("lastStageCode") or cur_last or "")
                rb_end = _extract_ruby_balance(h_end)
                if rb_end is not None:
                    cur_ruby = rb_end
                he = pe.get("hearts") or {}
                if isinstance(he, dict) and he.get("total") is not None:
                    cur_hearts = int(he["total"])
        except Exception:
            pass

        # Post-farm polish: finish any remaining Special Quests AFTER stages/rewards first,
        # then spend remaining coins on mineral upgrades only after quests are cleared.
        if stop_reason != "stopped":
            if do_special_quest and not sq_actionable_done:
                _farm_log(f"📜 [{short_tag}] เก็บตก Special Quest รอบหลังรับของ/ตีด่าน (ค้างที่ #{sq_rem_idx or '?'} {sq_rem_type})...")
                try:
                    sq_res2 = _farm_run_special_quests(
                        api, rsn, uid, short_tag, fid,
                        wait_sec=wait_sec, stop_ev=stop_ev, max_level=max_level,
                    )
                    sq_claimed += int(sq_res2.get("quests_claimed") or 0)
                    sq_actionable_done = bool(sq_res2.get("actionable_cleared"))
                    sq_rem_idx = int(sq_res2.get("remaining_index") or 0)
                    sq_rem_type = str(sq_res2.get("remaining_type") or "")
                    if sq_res2.get("last_stage"):
                        cur_last = str(sq_res2["last_stage"])
                    if sq_res2.get("level"):
                        cur_level = int(sq_res2["level"])
                    if sq_res2.get("stopped"):
                        stop_reason = "stopped"
                    h_sq = _call_with_retry(lambda: _raw_api.call("GET", "/home"), "home_post_sq")
                    if isinstance(h_sq, dict):
                        pe2 = h_sq.get("player") or {}
                        cur_level = int(pe2.get("level") or cur_level or 0)
                        cur_last = str(pe2.get("lastStageCode") or cur_last or "")
                        rb_sq = _extract_ruby_balance(h_sq)
                        if rb_sq is not None:
                            cur_ruby = rb_sq
                except Exception as sq2_exc:
                    _farm_log(f"⚠️ [{short_tag}] เก็บตก Special Quest หยุด: {str(sq2_exc)[:90]}")
            if do_special_quest and stop_reason != "stopped":
                try:
                    eq_n = _farm_auto_equip_team(api, max_attach=15)
                    rf_n = _farm_reinforce_units(api, max_ops=2, allow_fallback=False) if sq_actionable_done else 0
                    if eq_n or rf_n:
                        _farm_log(f"🛡 [{short_tag}] ติดเกียร์ทีม 1 (+{eq_n}) · อัปเวลตัว (+{rf_n})")
                except Exception:
                    pass
            if upgrade_mineral and stop_reason != "stopped":
                if do_special_quest and not sq_actionable_done:
                    _farm_log(f"⏸ [{short_tag}] ยังเคลียร์ Special Quest ไม่ครบ (#{sq_rem_idx or '?'} {sq_rem_type}) — เก็บเหรียญไว้ทำเควสก่อน ยังไม่อัปแร่")
                else:
                    try:
                        up_n = _farm_upgrade_minerals(api, target_lv=99, player_level=cur_level)
                        if up_n:
                            _farm_log(f"⛏ [{short_tag}] เคลียร์เควสครบแล้ว → ใช้เหรียญที่เหลืออัปแร่ + Max Limit (+{up_n} ระดับ · LV {cur_level})")
                    except Exception:
                        pass

        # Confirm nickname cleanly without blasting bulk tutorial_confirm skip APIs.
        if stop_reason != "stopped":
            try:
                runner.confirm_tutorials_for_session(
                    api, level=cur_level, last_stage_num=effective_cleared,
                    parallel=8, skip_confirms=bool(opts.get("natural_adb", True)),
                    skip_name=bool(applied_nick),
                )
            except Exception:
                pass

        out_fn = _format_farm_xml_name(
            rec.get("filename") or "account.xml",
            cur_level,
            cur_ruby,
            rename=rename_xml,
        )
        final_status = "stopped" if stop_reason == "stopped" else ("partial" if stop_reason else "done")
        _farm_log(f"{'✅' if final_status == 'done' else '⏸'} [{short_tag}] จบ {cur_last} · LV {pre_level}→{cur_level} · 💎 {pre_ruby}→{cur_ruby} Rb ({time.time()-t0:.1f}s)")
        patch = {
            "status": final_status,
            "rsn": rsn,
            "pre_level": pre_level,
            "level": cur_level,
            "pre_ruby": pre_ruby,
            "ruby": cur_ruby,
            "hearts": cur_hearts,
            "last_stage": cur_last,
            "current_stage": cur_last,
            "stages_done": stages_done,
            "stages_total": total_to_run,
            "team_codes": team_codes,
            "claims": claims,
            "out_filename": out_fn,
            "elapsed_ms": int((time.time() - t0) * 1000),
            "error": "" if final_status == "done" else stop_reason,
        }
        return _farm_db_update(fid, patch, flush=True) or {**rec, **patch}
    except Exception as exc:
        err_msg = str(exc)[:240]
        _farm_log(f"❌ [{(rec.get('rsn') or rec.get('filename') or fid)[:18]}] พลาด: {err_msg[:120]}")
        _farm_db_update(fid, {
            "status": "error",
            "elapsed_ms": int((time.time() - t0) * 1000),
            "error": err_msg,
        }, flush=True)
        raise RuntimeError(err_msg)
    finally:
        try:
            _end_lf = _raw_api.dump_cookies().get("LF_AC") or ""
            if _end_lf and _end_lf != lf:
                _write_pref_xml_atomic(xml_path, udid, _end_lf, nation=nation, lock=FARM_LOCK)
        except Exception:
            pass
        if proxy_bal is not None and cur_proxy:
            proxy_bal.release(cur_proxy)


# ---------- Frog Sell (ขายกบเพิ่มเหรียญ + ชุบ 401) ----------
FROG_LOCK = threading.Lock()
_FROG_DB_MEM: dict | None = None
_FROG_DB_PATH_CACHE = [""]
_FROG_STOP_EV = threading.Event()
_FROG_ACTIVE = [False]
_FROG_LOGS: list[str] = []
_FROG_LOG_LOCK = threading.Lock()
_ACTIVE_FROG_BALANCER = [None]
_LV_COIN_PREFIX_RE = re.compile(r"^\d+Lv_\d+Coin_", re.IGNORECASE)

_FROG_INFO_MAP: dict[str, tuple[int, str]] = {
    # Dr. Leonard (EXP - กบเขียว)
    "u001s-leonard": (1, "dr"),
    "u002s-leonard": (2, "dr"),
    "u003s-leonard": (3, "dr"),
    "u004s-leonard": (4, "dr"),
    "u005s-leonard": (5, "dr"),
    "u011s-leonard": (6, "dr"),
    "u012s-leonard": (7, "dr"),
    "u013s-leonard": (8, "dr"),
    "u018s-leonard": (9, "dr"),
    # Super Leonard (MAX - กบแดง)
    "u014s-leonard": (1, "super"),
    "u015s-leonard": (2, "super"),
    "u006s-leonard": (3, "super"),
    "u007s-leonard": (4, "super"),
    "u008s-leonard": (5, "super"),
    "u009s-leonard": (6, "super"),
    "u010s-leonard": (7, "super"),
    "u016s-leonard": (8, "super"),
    "u016s-leonard_agi": (8, "super"),
    "u016s-leonard_int": (8, "super"),
    "u016s-leonard_str": (8, "super"),
    "u019s-leonard": (9, "super"),
    "u019s-leonard_agi": (9, "super"),
    "u019s-leonard_int": (9, "super"),
    "u019s-leonard_str": (9, "super"),
    # Ultra Leonard
    "u0004u-leonard": (4, "ultra"),
    "u0005u-leonard": (5, "ultra"),
    "u0006u-leonard": (6, "ultra"),
    "u0007u-leonard": (7, "ultra"),
    "u0008u-leonard": (8, "ultra"),
    "u0008u-leonard_agi": (8, "ultra"),
    "u0008u-leonard_int": (8, "ultra"),
    "u0008u-leonard_str": (8, "ultra"),
    # Hyper Leonard
    "u0007h-leonard": (7, "hyper"),
    "u0008h-leonard": (8, "hyper"),
    "u0008h-leonard_agi": (8, "hyper"),
    "u0008h-leonard_int": (8, "hyper"),
    "u0008h-leonard_str": (8, "hyper"),
    # Talent Leonard
    "u0009t-leonard": (9, "talent"),
}


def _classify_frog_unit(unit_code: str, unit_dict: dict | None = None) -> tuple[int, str] | None:
    """Return ``(star_grade, kind)`` if ``unit_code`` is a material Leonard frog, else ``None``.

    ``kind`` is one of ``dr``, ``super``, ``ultra``, ``hyper``, ``talent``.
    """
    uc = str(unit_code or "").lower().strip()
    if uc in _FROG_INFO_MAP:
        return _FROG_INFO_MAP[uc]
    m = re.match(r"^u0*(\d+)([shut])-leonard(?:_(?:agi|int|str))?$", uc)
    if not m:
        return None
    num = int(m.group(1))
    ch = m.group(2)
    kind = {"u": "ultra", "h": "hyper", "t": "talent"}.get(ch, "super")
    g = int((unit_dict or {}).get("grade") or (unit_dict or {}).get("unitGrade") or 0)
    if g <= 0:
        g = num if 1 <= num <= 9 else (9 if ch == "t" else 8)
    return (g, kind)


def _classify_sell_unit(unit_code: str, unit_dict: dict | None = None) -> tuple[int, str]:
    """Return ``(star_grade, kind)`` for any unit (material frog or regular ranger).

    ``kind`` is ``dr`` / ``super`` / ``ultra`` / ``hyper`` / ``talent`` for material
    Leonards, or ``ranger`` for regular units. Uses ``maxLevel`` when present on
    regular units (20=1★, 30=2★, 40=3★, 50=4★, 60=5★, 80=6★, 100=7★, 120/140=8★, 160=9★)
    so 8★ ``e``-form units (maxLevel=120) are never confused with 6★/7★ units.
    """
    frog = _classify_frog_unit(unit_code, unit_dict)
    if frog is not None:
        return frog
    u = unit_dict or {}
    g = int(u.get("grade") or u.get("unitGrade") or 0)
    uc = str(unit_code or u.get("unitCode") or u.get("code") or "").lower().strip()
    m = re.match(r"^u\d+([a-z]?)-", uc)
    ch = m.group(1) if m else ""
    if g <= 0:
        max_lv = int(u.get("maxLevel") or u.get("playerUnitMaxLevel") or 0)
        if max_lv > 0:
            if max_lv <= 20:
                g = 1
            elif max_lv <= 30:
                g = 2
            elif max_lv <= 40:
                g = 3
            elif max_lv <= 50:
                g = 4
            elif max_lv <= 60:
                g = 5
            elif max_lv <= 80:
                g = 6
            elif max_lv <= 100:
                g = 7
            elif max_lv <= 140:
                g = 8
            else:
                g = 9
        else:
            g = _infer_unit_grade(u)
    if ch in ("u", "h") and g < 8:
        g = 8
    elif ch == "t" and g < 9:
        g = 9
    return (g, "ranger")


def _fs_log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    with _FROG_LOG_LOCK:
        _FROG_LOGS.append(line)
        if len(_FROG_LOGS) > 250:
            del _FROG_LOGS[: len(_FROG_LOGS) - 250]


def _fs_logs_tail(limit: int = 120) -> list[str]:
    with _FROG_LOG_LOCK:
        return list(_FROG_LOGS[-limit:])


def _fs_write_disk_locked(db: dict) -> None:
    os.makedirs(FROG_DIR, exist_ok=True)
    tmp = f"{FROG_DB}.{threading.get_ident()}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        if len(db) > 1000:
            json.dump(db, fh, ensure_ascii=False, separators=(",", ":"))
        else:
            json.dump(db, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, FROG_DB)


def _fs_load_locked() -> dict:
    global _FROG_DB_MEM
    if _FROG_DB_MEM is not None and _FROG_DB_PATH_CACHE[0] == FROG_DB:
        return _FROG_DB_MEM
    try:
        with open(FROG_DB, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        _FROG_DB_MEM = data if isinstance(data, dict) else {}
    except Exception:
        _FROG_DB_MEM = {}
    _FROG_DB_PATH_CACHE[0] = FROG_DB
    return _FROG_DB_MEM


def _fs_db_load() -> dict:
    with FROG_LOCK:
        return {k: dict(v) for k, v in _fs_load_locked().items()}


def _fs_db_save(db: dict) -> None:
    global _FROG_DB_MEM
    with FROG_LOCK:
        _FROG_DB_MEM = {k: dict(v) for k, v in (db or {}).items()}
        _FROG_DB_PATH_CACHE[0] = FROG_DB
        _fs_write_disk_locked(_FROG_DB_MEM)


def _fs_int(v, default: int = 0) -> int:
    if isinstance(v, dict):
        for k in ("total", "amount", "value", "count", "free"):
            if v.get(k) is not None:
                v = v[k]
                break
        else:
            return default
    try:
        return int(v) if v is not None else default
    except Exception:
        return default


def _extract_coin_balance(payload: dict | None) -> int | None:
    """Extract numeric coin balance whether ``coin`` / ``coinBalance`` is a dict or int."""
    if not isinstance(payload, dict):
        return None
    for top_k in ("coinBalance", "coin"):
        cb = payload.get(top_k)
        if isinstance(cb, dict):
            for k in ("total", "amount", "free", "value", "count"):
                if cb.get(k) is not None:
                    try:
                        return int(cb[k])
                    except Exception:
                        pass
        elif cb is not None and not isinstance(cb, (list, dict)):
            try:
                return int(cb)
            except Exception:
                pass
    for p_k in ("player", "afterRewardPlayer"):
        pl = payload.get(p_k)
        if isinstance(pl, dict) and pl.get("coin") is not None:
            cv = pl["coin"]
            if isinstance(cv, dict):
                for k in ("total", "amount", "free", "value", "count"):
                    if cv.get(k) is not None:
                        try:
                            return int(cv[k])
                        except Exception:
                            pass
            elif not isinstance(cv, (list, dict)):
                try:
                    return int(cv)
                except Exception:
                    pass
    save = payload.get("save")
    if isinstance(save, dict):
        return _extract_coin_balance(save)
    return None


def _fs_db_update(fid: str, patch: dict, flush: bool = False) -> dict | None:
    with FROG_LOCK:
        db = _fs_load_locked()
        rec = db.get(fid)
        if not rec:
            return None
        rec.update(patch)
        if flush:
            _fs_write_disk_locked(db)
        return dict(rec)


def _format_frog_xml_name(orig_name: str, level: int | None, coin: int | None,
                          rename: bool = True) -> str:
    base = os.path.basename((orig_name or "account.xml").replace("\\", "/")).strip() or "account.xml"
    if not base.lower().endswith(".xml"):
        base += ".xml"
    if not rename or (level is None and coin is None):
        return base
    clean = _LV_COIN_PREFIX_RE.sub("", base)
    lv = max(0, int(level or 0))
    cn = max(0, int(coin or 0))
    return f"{lv}Lv_{cn}Coin_{clean}"


def _fs_stage_xml(xml_text: str, filename: str, persist: bool = True) -> dict:
    parsed = _parse_pref_xml(xml_text)
    if not parsed:
        raise ValueError("ไฟล์ XML ไม่ถูกต้อง (ไม่พบ _DEVICE_UUID_KEY/_UDID หรือ _ENC_LF_AC_KEY/LF_AC)")
    orig = os.path.basename((filename or "upload.xml").replace("\\", "/")).strip() or "upload.xml"
    fid = f"fs_{int(time.time()*1000)}_{uuid.uuid4().hex[:6]}"
    os.makedirs(FROG_DIR, exist_ok=True)
    xml_path = os.path.join(FROG_DIR, f"{fid}.xml")
    with open(xml_path, "w", encoding="utf-8") as fh:
        fh.write(xml_text)
    rec = {
        "id": fid,
        "filename": orig,
        "out_filename": orig,
        "udid": parsed["udid"],
        "nation": parsed["nation"],
        "xml_path": xml_path,
        "saved_at": int(time.time()),
        "status": "pending",
        "revived": False,
        "rsn": "",
        "level": 0,
        "ruby": None,
        "pre_coin": None,
        "coin": None,
        "coin_gained": 0,
        "sold_count": 0,
        "sold_by_grade": {},
        "frogs_left": 0,
        "error": "",
    }
    if persist:
        with FROG_LOCK:
            db = _fs_load_locked()
            db[fid] = rec
            _fs_write_disk_locked(db)
    return rec


def _fs_pick_frogs_to_sell(
    ur: dict,
    sell_grades: set[int],
    sell_kinds: set[str],
) -> tuple[list[dict], dict[int, int], int]:
    """Select unlocked, non-team, unequipped units (frogs and/or regular rangers) matching ``sell_grades`` & ``sell_kinds``.

    Returns ``(to_sell_units, total_matching_kind_by_grade, skipped_protected_cnt)``.
    """
    _, all_units, protected_ids = _farm_collect_units_and_team(ur)
    tgroup = (ur or {}).get("playerUnitTeamGroupMap") or {}
    if isinstance(tgroup, dict):
        for team_map in tgroup.values():
            if isinstance(team_map, dict):
                for slot_list in team_map.values():
                    if isinstance(slot_list, list):
                        for tu in slot_list:
                            if isinstance(tu, dict) and tu.get("invenId"):
                                protected_ids.add(str(tu["invenId"]))
    for u in all_units:
        emap = u.get("equipMap")
        if isinstance(emap, dict) and any(emap.values()):
            protected_ids.add(str(u["invenId"]))

    to_sell: list[dict] = []
    frogs_by_grade: dict[int, int] = {}
    skipped_protected = 0
    for u in all_units:
        uc = u.get("unitCode") or u.get("code") or ""
        grade, kind = _classify_sell_unit(uc, u)
        if kind != "ranger":
            frogs_by_grade[grade] = frogs_by_grade.get(grade, 0) + 1
        elif "ranger" not in sell_kinds:
            continue
        iid = str(u.get("invenId") or "")
        if not iid or iid in protected_ids:
            if kind != "ranger" or grade in sell_grades:
                skipped_protected += 1
            continue
        if grade in sell_grades and kind in sell_kinds:
            to_sell.append({"invenId": iid, "unitCode": uc, "grade": grade, "kind": kind})

    # Safety: server forbids selling the very last remaining unit in inventory.
    if to_sell and len(to_sell) >= len(all_units):
        to_sell = to_sell[:-1]
    return to_sell, frogs_by_grade, skipped_protected


def _fs_run_one(fid: str, opts: dict, proxy_fn=None, stop_ev=None, proxy_bal=None) -> dict:
    """Login (with optional Trident 401 auto-revive), inspect inventory, and sell selected Leonard frogs."""
    from lgrgs_api.client.api import LgrgsApi, ApiError

    t0 = time.time()
    rec = _fs_db_load().get(fid)
    if not rec:
        raise ValueError("no such frog_sell record")

    xml_path = rec.get("xml_path") or ""
    if not os.path.isfile(xml_path):
        raise FileNotFoundError("ไม่พบไฟล์ XML ต้นฉบับ")
    with open(xml_path, "r", encoding="utf-8", errors="replace") as fh:
        parsed = _parse_pref_xml(fh.read())
    if not parsed:
        raise ValueError("อ่าน _UDID / LF_AC จากไฟล์ XML ไม่ได้")

    lf = parsed["LF_AC"]
    udid = parsed["udid"]
    nation = parsed.get("nation") or "TH"
    raw_grades = opts.get("grades")
    sell_grades = {int(g) for g in raw_grades if 1 <= int(g) <= 9} if raw_grades is not None else {1, 2, 3, 4, 5, 6, 7}
    raw_kinds = opts.get("kinds")
    sell_kinds = {str(k).lower().strip() for k in raw_kinds if str(k).strip()} if raw_kinds is not None else {"dr", "super", "ranger"}
    auto_revive = bool(opts.get("auto_revive", True))
    auto_giftbox = bool(opts.get("auto_giftbox", False))
    rename_xml = bool(opts.get("rename_xml", True))

    cur_proxy = proxy_bal.acquire() if proxy_bal is not None else (proxy_fn() if proxy_fn else None)
    short_fid = (rec.get("rsn") or rec.get("filename") or fid)[:18]
    _use_fast_pool = (proxy_bal is not None and len(proxy_bal) > 0) or (proxy_fn is not None)

    def _make_api(px: str | None, cookies: dict | None = None, lr=None, res_ts: int = 0) -> LgrgsApi:
        a = LgrgsApi(
            proxy=px,
            resource_timestamp=res_ts,
            timeout=(12.0 if _use_fast_pool else 30.0),
            retries=(0 if _use_fast_pool else 1),
        )
        a.load_cookies(cookies or {"LF_AC": lf, "guestCookie": lf, "udid": udid})
        if lr is not None:
            a.login_result = lr
        return a

    _raw_api = _make_api(cur_proxy)
    revived_flag = [False]

    def _proxy_label(px: str | None) -> str:
        if not px:
            return "direct"
        at = px.rfind("@")
        return px[at + 1:] if at >= 0 else px.split("://", 1)[-1]

    def _swap_api_proxy(reason: str, exc=None) -> bool:
        nonlocal cur_proxy, _raw_api
        old_px = cur_proxy
        if proxy_bal is not None:
            cur_proxy = proxy_bal.swap(old_px, failed=True)
        elif proxy_fn is not None:
            nxt = proxy_fn()
            if nxt == old_px:
                nxt = proxy_fn()
            cur_proxy = nxt
        elif exc is not None and _is_ipban(exc):
            return _rotate_ip(f"frog_sell:{fid}:{reason}")
        else:
            return False
        try:
            old_cookies = {c.name: c.value for c in _raw_api.session.cookies}
        except Exception:
            old_cookies = {}
        old_lr = _raw_api.login_result
        old_ts = int(getattr(_raw_api, "resource_timestamp", 0) or 0)
        _raw_api = _make_api(cur_proxy, cookies=old_cookies or None, lr=old_lr, res_ts=old_ts)
        _fs_log(f"🔄 [{short_fid}] {reason} — สลับ proxy {_proxy_label(old_px)} → {_proxy_label(cur_proxy)}")
        return True

    def _call_with_retry(fn, label: str):
        last_e = None
        pool_n = len(proxy_bal) if proxy_bal is not None else 0
        has_pool = (proxy_bal is not None and pool_n > 0) or (proxy_fn is not None)
        max_tries = max(6, min(12, pool_n + 3)) if has_pool else 4
        tried_401_login = False
        tried_401_revive = False
        tried_401_swap = False
        for attempt in range(max_tries):
            if stop_ev is not None and stop_ev.is_set():
                raise RuntimeError("หยุดโดยผู้ใช้")
            try:
                res = fn()
                if proxy_bal is not None and cur_proxy:
                    proxy_bal.report_ok(cur_proxy)
                return res
            except Exception as exc:
                last_e = exc
                is_last = attempt >= max_tries - 1
                if isinstance(exc, ApiError) and str(exc.code) == "401" and not is_last:
                    if not tried_401_login:
                        tried_401_login = True
                        try:
                            _raw_api.login()
                            _nlf = _raw_api.dump_cookies().get("LF_AC") or ""
                            if _nlf and _nlf != lf:
                                _write_pref_xml_atomic(xml_path, udid, _nlf, nation=nation, lock=FROG_LOCK)
                            continue
                        except Exception as login_exc:
                            if has_pool and (_is_ipban(login_exc) or _is_transient(login_exc)):
                                _swap_api_proxy(f"{label}:401-login", login_exc)
                                continue
                    if auto_revive and not tried_401_revive:
                        tried_401_revive = True
                        try:
                            _rev_lf = _revive_guest_session(
                                _raw_api, udid, nation=nation, proxy=cur_proxy, xml_path=xml_path, lock=FROG_LOCK, orig_lf=lf
                            )
                            if _rev_lf:
                                revived_flag[0] = True
                                _fs_log(f"🩺 [{short_fid}] ชุบ session 401 สำเร็จ")
                                continue
                        except Exception as rev_exc:
                            if has_pool and (_is_ipban(rev_exc) or _is_transient(rev_exc)):
                                _swap_api_proxy(f"{label}:401-revive", rev_exc)
                                continue
                    if has_pool and not tried_401_swap:
                        tried_401_swap = True
                        _swap_api_proxy(f"{label}:401", exc)
                        continue
                if not is_last and (_is_ipban(exc) or _is_transient(exc)):
                    if has_pool:
                        _swap_api_proxy(f"{label}:{str(exc)[:36]}", exc)
                    elif _is_ipban(exc):
                        _rotate_ip(f"frog_sell:{fid}:{label}")
                    else:
                        time.sleep(2)
                    continue
                raise last_e
        raise last_e

    try:
        home = _call_with_retry(lambda: _raw_api.call("GET", "/home"), "home")
        if not isinstance(home, dict):
            raise RuntimeError("เข้าเกมไม่สำเร็จ (/home)")
        player = home.get("player") or {}
        rsn = str(player.get("rsn") or "").strip()
        uid = str(player.get("uid") or "").strip()
        level = _fs_int(player.get("level"), 0)
        ruby = _extract_ruby_balance(home)
        c_home = _extract_coin_balance(home)
        pre_coin = c_home if c_home is not None else 0
        short_tag = rsn or (rec.get("filename") or fid)[:18]

        if _raw_api.login_result is None and uid:
            import types as _t
            _raw_api.login_result = _t.SimpleNamespace(uid=uid, rsn=rsn)

        if auto_giftbox:
            try:
                _call_with_retry(lambda: _raw_api.giftbox_receive_all("gift"), "giftbox")
            except Exception:
                pass

        ur = _call_with_retry(
            lambda: _raw_api.player_units_equip(inven=True, team=True, deck=True),
            "units",
        )
        c_ur = _extract_coin_balance(ur)
        if c_ur is not None:
            pre_coin = max(pre_coin, c_ur)

        to_sell, frogs_by_grade, _ = _fs_pick_frogs_to_sell(ur or {}, sell_grades, sell_kinds)
        total_frogs_before = sum(frogs_by_grade.values())
        sold_count = 0
        sold_by_grade: dict[str, int] = {}
        cur_coin = pre_coin

        if to_sell:
            batch_size = 50
            for start_i in range(0, len(to_sell), batch_size):
                if stop_ev is not None and stop_ev.is_set():
                    break
                chunk = to_sell[start_i: start_i + batch_size]
                inv_ids = [u["invenId"] for u in chunk]
                sell_res = _call_with_retry(
                    lambda _ids=inv_ids: _raw_api.call("POST", "/player/units/sell", json_body={"invenIds": _ids}),
                    "sell_frogs",
                )
                sold_count += len(chunk)
                for u in chunk:
                    gk = str(u["grade"])
                    sold_by_grade[gk] = sold_by_grade.get(gk, 0) + 1
                c_sell = _extract_coin_balance(sell_res)
                if c_sell is not None:
                    cur_coin = c_sell

        if sold_count > 0:
            try:
                h_after = _call_with_retry(lambda: _raw_api.call("GET", "/home"), "home_after")
                pa = (h_after or {}).get("player") or {}
                c_after = _extract_coin_balance(h_after)
                if c_after is not None:
                    cur_coin = c_after
                if pa.get("level") is not None:
                    level = _fs_int(pa.get("level"), level)
                rb2 = _extract_ruby_balance(h_after or {})
                if rb2 is not None:
                    ruby = rb2
            except Exception:
                pass

        sold_frogs = sum(1 for u in to_sell[:sold_count] if u["kind"] != "ranger")
        sold_rangers = sold_count - sold_frogs
        coin_gained = max(0, cur_coin - pre_coin)
        frogs_left = max(0, total_frogs_before - sold_frogs)
        out_fn = _format_frog_xml_name(
            rec.get("filename") or "account.xml",
            level,
            cur_coin,
            rename=rename_xml,
        )
        rev_s = "♻ " if revived_flag[0] else ""
        if sold_count > 0:
            g_str = " ".join(f"{k}★×{v}" for k, v in sorted(sold_by_grade.items()))
            kind_note = f"กบ {sold_frogs} · ตัวปกติ {sold_rangers}" if sold_rangers else f"กบ {sold_frogs}"
            _fs_log(f"🐸 {rev_s}[{short_tag}] ขาย {sold_count} ตัว ({kind_note} | {g_str}) · เหรียญ {pre_coin:,}→{cur_coin:,} (+{coin_gained:,})")
        else:
            _fs_log(f"🐸 {rev_s}[{short_tag}] ไม่มีกบตรงดาว/ประเภทที่เลือก (มีทั้งหมด {total_frogs_before} ตัว · {cur_coin:,} เหรียญ)")

        patch = {
            "status": "done",
            "revived": bool(revived_flag[0]),
            "rsn": rsn,
            "level": level,
            "ruby": ruby,
            "pre_coin": pre_coin,
            "coin": cur_coin,
            "coin_gained": coin_gained,
            "sold_count": sold_count,
            "sold_by_grade": sold_by_grade,
            "frogs_left": frogs_left,
            "out_filename": out_fn,
            "elapsed_ms": int((time.time() - t0) * 1000),
            "error": "",
        }
        return _fs_db_update(fid, patch, flush=bool(opts.get("flush", True))) or {**rec, **patch}
    except Exception as exc:
        err_msg = str(exc)[:240]
        _fs_log(f"❌ [{(rec.get('rsn') or rec.get('filename') or fid)[:18]}] พลาด: {err_msg[:120]}")
        _fs_db_update(fid, {
            "status": "error",
            "elapsed_ms": int((time.time() - t0) * 1000),
            "error": err_msg,
        }, flush=bool(opts.get("flush", True)))
        raise RuntimeError(err_msg)
    finally:
        try:
            _end_lf = _raw_api.dump_cookies().get("LF_AC") or ""
            if _end_lf and _end_lf != lf:
                _write_pref_xml_atomic(xml_path, udid, _end_lf, nation=nation, lock=FROG_LOCK)
        except Exception:
            pass
        if proxy_bal is not None and cur_proxy:
            proxy_bal.release(cur_proxy)


_CATALOG_SYNC_LOCK = threading.Lock()


def _sync_catalog_from_api(account_name: str = "") -> dict:
    """Download latest lang_unit.ndb from game CDN and merge into web/_catalog.json."""
    from lgrgs_api.client import catalog as _cat
    from lgrgs_api.client.api import LgrgsApi

    fp = os.path.join(WEB_DIR, "_catalog.json")
    with _CATALOG_SYNC_LOCK:
        name = _resolve_name(account_name) if account_name else ""
        acc = store.load(name) if name else None
        if acc is None:
            pool = store.list_accounts()
            if pool:
                acc = pool[0]
        if acc is not None:
            api = runner.open_session(acc)
            api.login()
        else:
            api = LgrgsApi()
        return _cat.sync_catalog(api, fp)


# ---------- HIT Sync Hub (Central Receiver & Auto-Sender) ----------
import hashlib as _hashlib
import hmac as _hmac
import socket as _socket

SYNC_CONFIG_FILE = os.path.join(HERE, "bin", "sync_config.json")
SYNC_QUEUE_DIR   = os.path.join(HERE, "bin", "sync_queue")
_SYNC_LOCK       = threading.RLock()
_SYNC_WAKE_EV    = threading.Event()
_SYNC_STOP_EV    = threading.Event()
_SYNC_FLUSHER_STARTED = [False]
_SYNC_HASH_INDEX: set[str] | None = None
_SYNC_RECV_STATE: dict = {
    "running": False,
    "host": "0.0.0.0",
    "port": 8788,
    "error": "",
    "srv": None,
    "thread": None,
}
_SYNC_STATS: dict = {
    "received": 0,
    "received_dup": 0,
    "sent": 0,
    "sent_dup": 0,
    "failed": 0,
    "last_recv_at": "",
    "last_send_at": "",
    "last_error": "",
}
_SYNC_RECENT: list[dict] = []


def _sync_default_cfg() -> dict:
    try:
        host_name = _socket.gethostname() or "worker"
    except Exception:
        host_name = "worker"
    return {
        "mode": "off",  # "off" | "receiver" | "sender" | "both"
        "recv_port": 8788,
        "recv_token": "",
        "recv_subbucket": "hit",  # "hit" (merge into HIT/<hero>/) | "by_bucket"
        "target_url": "",
        "target_token": "",
        "auto_send": True,
        "delete_after_send": False,
        "worker_name": host_name[:32],
    }


def _sync_sanitize_cfg(raw: dict | None) -> dict:
    d = _sync_default_cfg()
    if not isinstance(raw, dict):
        return d
    mode = str(raw.get("mode") or d["mode"]).strip().lower()
    if mode not in ("off", "receiver", "sender", "both"):
        mode = "off"
    d["mode"] = mode
    try:
        p = int(raw.get("recv_port") or 8788)
        d["recv_port"] = p if 1 <= p <= 65535 else 8788
    except Exception:
        d["recv_port"] = 8788
    d["recv_token"] = str(raw.get("recv_token") or "").strip()[:128]
    subb = str(raw.get("recv_subbucket") or "hit").strip().lower()
    d["recv_subbucket"] = subb if subb in ("hit", "by_bucket") else "hit"
    d["target_url"] = _sync_normalize_url(str(raw.get("target_url") or ""))
    d["target_token"] = str(raw.get("target_token") or "").strip()[:128]
    d["auto_send"] = bool(raw.get("auto_send", True))
    d["delete_after_send"] = bool(raw.get("delete_after_send", False))
    wn = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", str(raw.get("worker_name") or d["worker_name"]).strip())
    d["worker_name"] = (wn or d["worker_name"])[:32]
    return d


def _sync_load_cfg() -> dict:
    with _SYNC_LOCK:
        try:
            with open(SYNC_CONFIG_FILE, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            return _sync_sanitize_cfg(data)
        except Exception:
            return _sync_default_cfg()


def _sync_save_cfg(patch: dict) -> dict:
    with _SYNC_LOCK:
        try:
            with open(SYNC_CONFIG_FILE, "r", encoding="utf-8") as fh:
                cur = json.load(fh)
            if not isinstance(cur, dict):
                cur = {}
        except Exception:
            cur = {}
        merged = {**_sync_default_cfg(), **cur, **(patch or {})}
        clean = _sync_sanitize_cfg(merged)
        os.makedirs(os.path.dirname(SYNC_CONFIG_FILE), exist_ok=True)
        tmp = SYNC_CONFIG_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(clean, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, SYNC_CONFIG_FILE)
        return clean


def _sync_normalize_url(url: str) -> str:
    u = (url or "").strip().rstrip("/")
    if not u:
        return ""
    if not re.match(r"^https?://", u, re.IGNORECASE):
        u = "http://" + u
    return u[:256]


def _sync_sanitize_part(s: str, fallback: str = "HIT", max_len: int = 100) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", (s or "").strip())
    cleaned = cleaned.replace("..", "_").strip(" .")
    return (cleaned or fallback)[:max_len]


def _sync_sanitize_filename(fn: str, hero_slug: str, udid: str = "", sha_short: str = "") -> str:
    base = os.path.basename((fn or "").replace("\\", "/")).strip()
    if not base or not base.lower().endswith(".xml"):
        uid_tag = _sync_sanitize_part(udid[:8] or sha_short[:8] or str(int(time.time())), "id", 16)
        base = f"{hero_slug}+[{uid_tag}]+_LINE_COCOS_PREF_KEY.xml"
    base = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", base).replace("..", "_").strip(" .")
    if not base.lower().endswith(".xml"):
        base += ".xml"
    return base[:180]


def _sync_record_event(direction: str, hero: str, filename: str, status: str,
                       peer: str = "", detail: str = "") -> None:
    item = {
        "ts": time.strftime("%H:%M:%S"),
        "dir": direction,
        "hero": hero,
        "filename": filename,
        "status": status,
        "peer": peer,
        "detail": detail[:160],
    }
    with _SYNC_LOCK:
        _SYNC_RECENT.append(item)
        if len(_SYNC_RECENT) > 80:
            del _SYNC_RECENT[: len(_SYNC_RECENT) - 80]


def _sync_invalidate_accounts_cache() -> None:
    _ACCOUNTS_SNAP_CACHE["ts"] = 0.0
    _ACCOUNTS_SNAP_CACHE["sig"] = None


def _sync_classify_ip(ip: str) -> str:
    if ip.startswith("26."):
        return "Radmin VPN"
    if ip.startswith("100."):
        return "Tailscale"
    if ip.startswith(("192.168.", "10.")) or re.match(r"^172\.(?:1[6-9]|2\d|3[01])\.", ip):
        return "LAN / VPN"
    return "IP"


def _sync_list_local_urls(port: int) -> list[dict]:
    ips: list[str] = []
    seen: set[str] = set()

    def _add(ip: str):
        ip = (ip or "").strip()
        if not ip or ip in seen:
            return
        if ip.startswith("127.") or ip.startswith("169.254.") or ":" in ip:
            return
        seen.add(ip)
        ips.append(ip)

    try:
        for info in _socket.getaddrinfo(_socket.gethostname(), None, _socket.AF_INET):
            _add(info[4][0])
    except Exception:
        pass
    try:
        with _socket.socket(_socket.AF_INET, _socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            _add(s.getsockname()[0])
    except Exception:
        pass
    try:
        r = _sp.run(["ipconfig"], capture_output=True, text=True, timeout=3,
                    creationflags=getattr(_sp, "CREATE_NO_WINDOW", 0))
        for m in re.finditer(r"IPv4[^:\r\n]*:\s*(\d+\.\d+\.\d+\.\d+)", r.stdout or ""):
            _add(m.group(1))
    except Exception:
        pass

    # Prefer Radmin VPN (26.x) & LAN (192.168.x / 10.x) first
    def _rank(ip: str) -> tuple[int, str]:
        if ip.startswith("26."):
            return (0, ip)
        if ip.startswith("192.168."):
            return (1, ip)
        if ip.startswith("10."):
            return (2, ip)
        return (3, ip)

    ips.sort(key=_rank)
    return [{"ip": ip, "label": _sync_classify_ip(ip), "url": f"http://{ip}:{int(port)}"} for ip in ips]


def _sync_check_token(headers, body_token: str, expected_token: str) -> bool:
    exp = (expected_token or "").strip()
    if not exp:
        return True
    tok = (headers.get("x-leo-token") or headers.get("X-Leo-Token") or "").strip()
    if not tok:
        auth = (headers.get("authorization") or headers.get("Authorization") or "").strip()
        if auth.lower().startswith("bearer "):
            tok = auth[7:].strip()
    if not tok:
        tok = (body_token or "").strip()
    if not tok:
        return False
    return _hmac.compare_digest(tok.encode("utf-8"), exp.encode("utf-8"))


def _sync_ensure_hash_index_locked() -> set[str]:
    global _SYNC_HASH_INDEX
    if _SYNC_HASH_INDEX is not None:
        return _SYNC_HASH_INDEX
    idx: set[str] = set()
    for root_dir in (HIT_DIR, XML_GACHA_HIT_DIR):
        if not os.path.isdir(root_dir):
            continue
        for cur_root, _, files in os.walk(root_dir):
            for fn in files:
                if not fn.lower().endswith(".xml"):
                    continue
                fp = os.path.join(cur_root, fn)
                try:
                    with open(fp, "rb") as fh:
                        idx.add(_hashlib.sha256(fh.read()).hexdigest())
                except Exception:
                    pass
    _SYNC_HASH_INDEX = idx
    return idx


def _sync_save_incoming_hit(payload: dict, remote_ip: str = "") -> tuple[int, dict]:
    xml_text = payload.get("xml")
    if not isinstance(xml_text, str) or not xml_text.strip():
        return 400, {"ok": False, "err": "missing xml"}
    parsed = _parse_pref_xml(xml_text)
    if not parsed:
        return 400, {"ok": False, "err": "invalid COCOS XML (_DEVICE_UUID_KEY/_ENC_LF_AC_KEY missing)"}

    xml_bytes = xml_text.encode("utf-8")
    digest = _hashlib.sha256(xml_bytes).hexdigest()
    req_sha = str(payload.get("sha256") or "").strip().lower()
    if req_sha and req_sha != digest:
        return 400, {"ok": False, "err": "sha256 mismatch"}

    raw_fn = str(payload.get("filename") or "")
    raw_hero = str(payload.get("hero_slug") or "")
    if not raw_hero and raw_fn:
        stem = os.path.basename(raw_fn)
        if "+[" in stem:
            raw_hero = stem.split("+[", 1)[0]
        else:
            raw_hero = stem.replace("_LINE_COCOS_PREF_KEY.xml", "").replace(".xml", "")
    hero_slug = _sync_sanitize_part(raw_hero, "HIT", 100)
    filename = _sync_sanitize_filename(raw_fn, hero_slug, udid=parsed["udid"], sha_short=digest)
    worker = _sync_sanitize_part(str(payload.get("worker") or remote_ip or "worker"), "worker", 40)
    bucket = str(payload.get("bucket") or "HIT").strip().upper()

    cfg = _sync_load_cfg()
    if cfg.get("recv_subbucket") == "by_bucket" and bucket == "XML_GACHA":
        base_root = XML_GACHA_HIT_DIR
        dest_dir = XML_GACHA_HIT_DIR
    else:
        base_root = HIT_DIR
        dest_dir = os.path.join(HIT_DIR, hero_slug)

    with _SYNC_LOCK:
        hash_idx = _sync_ensure_hash_index_locked()
        if digest in hash_idx:
            _SYNC_STATS["received_dup"] += 1
            _SYNC_STATS["last_recv_at"] = time.strftime("%H:%M:%S")
            dup_hit = True
        else:
            dup_hit = False
    if dup_hit:
        _sync_record_event("in", hero_slug, filename, "duplicate", peer=worker, detail="ซ้ำกับไฟล์ที่มีอยู่แล้ว")
        return 200, {"ok": True, "duplicate": True, "sha256": digest, "hero_slug": hero_slug}

    with _SYNC_LOCK:

        os.makedirs(dest_dir, exist_ok=True)
        dest_fp = os.path.join(dest_dir, filename)
        base_abs = os.path.abspath(base_root)
        if not os.path.abspath(dest_fp).startswith(base_abs + os.sep):
            return 400, {"ok": False, "err": "unsafe path"}

        if os.path.exists(dest_fp):
            try:
                with open(dest_fp, "rb") as fh:
                    if _hashlib.sha256(fh.read()).hexdigest() == digest:
                        hash_idx.add(digest)
                        _SYNC_STATS["received_dup"] += 1
                        _SYNC_STATS["last_recv_at"] = time.strftime("%H:%M:%S")
                        return 200, {"ok": True, "duplicate": True, "sha256": digest, "hero_slug": hero_slug}
            except Exception:
                pass
            stem, ext = os.path.splitext(filename)
            dest_fp = os.path.join(dest_dir, f"{stem}_{parsed['udid'][:6]}_{digest[:4]}{ext}")
            filename = os.path.basename(dest_fp)

        tmp_fp = dest_fp + ".tmp"
        with open(tmp_fp, "wb") as fh:
            fh.write(xml_bytes)
        os.replace(tmp_fp, dest_fp)
        hash_idx.add(digest)
        _SYNC_STATS["received"] += 1
        _SYNC_STATS["last_recv_at"] = time.strftime("%H:%M:%S")

    _sync_invalidate_accounts_cache()
    rel = os.path.relpath(dest_fp, ACCOUNTS_DIR).replace("\\", "/")
    _sync_record_event("in", hero_slug, filename, "saved", peer=worker, detail=rel)
    return 200, {"ok": True, "duplicate": False, "sha256": digest, "hero_slug": hero_slug, "path": rel}


class _ReusableHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class _SyncHubHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def handle_one_request(self):
        try:
            return super().handle_one_request()
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            self.close_connection = True
            return

    def _send_json(self, code: int, obj: dict):
        body = _json(obj)
        self.send_response(code)
        self.send_header("content-type", "application/json; charset=utf-8")
        self.send_header("content-length", str(len(body)))
        self.send_header("cache-control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlparse(self.path).path
        if path != "/ping":
            self._send_json(404, {"ok": False, "err": "not found"})
            return
        cfg = _sync_load_cfg()
        if not _sync_check_token(self.headers, "", cfg.get("recv_token", "")):
            self._send_json(401, {"ok": False, "err": "invalid token"})
            return
        self._send_json(200, {
            "ok": True,
            "role": "receiver",
            "host": cfg.get("worker_name") or _socket.gethostname(),
            "version": "1.4.0",
        })

    def do_POST(self):
        path = urlparse(self.path).path
        if path != "/upload-hit":
            self._send_json(404, {"ok": False, "err": "not found"})
            return
        try:
            n = int(self.headers.get("content-length") or 0)
        except Exception:
            n = 0
        if n <= 0 or n > 2 * 1024 * 1024:
            self._send_json(400, {"ok": False, "err": "invalid content-length"})
            return
        try:
            raw = self.rfile.read(n)
            body = json.loads(raw.decode("utf-8"))
            if not isinstance(body, dict):
                raise ValueError("json object expected")
        except Exception as exc:
            self._send_json(400, {"ok": False, "err": f"bad json: {exc}"})
            return

        cfg = _sync_load_cfg()
        if not _sync_check_token(self.headers, str(body.get("token") or ""), cfg.get("recv_token", "")):
            self._send_json(401, {"ok": False, "err": "invalid token"})
            return

        try:
            peer_ip = self.client_address[0] if self.client_address else ""
            code, out = _sync_save_incoming_hit(body, remote_ip=peer_ip)
            self._send_json(code, out)
        except Exception as exc:
            self._send_json(500, {"ok": False, "err": str(exc)[:180]})


def sync_stop_receiver() -> None:
    with _SYNC_LOCK:
        srv = _SYNC_RECV_STATE.get("srv")
        _SYNC_RECV_STATE["srv"] = None
        _SYNC_RECV_STATE["thread"] = None
        _SYNC_RECV_STATE["running"] = False
    if srv is not None:
        try:
            srv.shutdown()
        except Exception:
            pass
        try:
            srv.server_close()
        except Exception:
            pass


def sync_start_or_reload_receiver(cfg: dict | None = None) -> dict:
    cfg = cfg or _sync_load_cfg()
    want = cfg.get("mode") in ("receiver", "both")
    want_port = int(cfg.get("recv_port") or 8788)

    with _SYNC_LOCK:
        cur_running = bool(_SYNC_RECV_STATE.get("running"))
        cur_port = int(_SYNC_RECV_STATE.get("port") or 0)
        if want and cur_running and cur_port == want_port:
            return dict(_SYNC_RECV_STATE, srv=None, thread=None)

    sync_stop_receiver()
    if not want:
        with _SYNC_LOCK:
            _SYNC_RECV_STATE["error"] = ""
            _SYNC_RECV_STATE["port"] = want_port
            return dict(_SYNC_RECV_STATE, srv=None, thread=None)

    try:
        srv = _ReusableHTTPServer(("0.0.0.0", want_port), _SyncHubHandler)
        t = threading.Thread(target=srv.serve_forever, name=f"sync-recv-{want_port}", daemon=True)
        t.start()
        with _SYNC_LOCK:
            _SYNC_RECV_STATE.update({
                "running": True,
                "host": "0.0.0.0",
                "port": want_port,
                "error": "",
                "srv": srv,
                "thread": t,
            })
            return dict(_SYNC_RECV_STATE, srv=None, thread=None)
    except Exception as exc:
        with _SYNC_LOCK:
            _SYNC_RECV_STATE.update({
                "running": False,
                "port": want_port,
                "error": str(exc)[:180],
                "srv": None,
                "thread": None,
            })
            return dict(_SYNC_RECV_STATE, srv=None, thread=None)


def _sync_queue_files() -> list[str]:
    if not os.path.isdir(SYNC_QUEUE_DIR):
        return []
    try:
        files = [
            os.path.join(SYNC_QUEUE_DIR, fn)
            for fn in sorted(os.listdir(SYNC_QUEUE_DIR))
            if fn.endswith(".json")
        ]
        return files
    except Exception:
        return []


def sync_enqueue_hit(xml_path: str, hero_slug: str = "", bucket: str = "HIT",
                     source: str = "reroll", force: bool = False) -> bool:
    cfg = _sync_load_cfg()
    if not force:
        if cfg.get("mode") not in ("sender", "both") or not cfg.get("auto_send", True):
            return False
    if not cfg.get("target_url"):
        return False
    if not xml_path or not os.path.isfile(xml_path):
        return False

    try:
        with open(xml_path, "r", encoding="utf-8") as fh:
            xml_text = fh.read()
    except Exception:
        return False
    if not _parse_pref_xml(xml_text):
        return False

    digest = _hashlib.sha256(xml_text.encode("utf-8")).hexdigest()
    fn = os.path.basename(xml_path)
    if not hero_slug:
        hero_slug = fn.split("+[", 1)[0] if "+[" in fn else fn.replace("_LINE_COCOS_PREF_KEY.xml", "").replace(".xml", "")
    hero_slug = _sync_sanitize_part(hero_slug, "HIT", 100)

    os.makedirs(SYNC_QUEUE_DIR, exist_ok=True)
    # Deduplicate same payload already waiting in queue
    for qfp in _sync_queue_files():
        if digest[:16] in os.path.basename(qfp):
            _SYNC_WAKE_EV.set()
            _sync_ensure_flusher()
            return False

    q_id = f"{int(time.time() * 1000)}_{digest[:16]}"
    q_path = os.path.join(SYNC_QUEUE_DIR, f"{q_id}.json")
    item = {
        "id": q_id,
        "created_at": time.time(),
        "filename": fn,
        "hero_slug": hero_slug,
        "bucket": bucket,
        "source": source,
        "xml_path": os.path.abspath(xml_path),
        "xml": xml_text,
        "sha256": digest,
        "delete_after_send": bool(cfg.get("delete_after_send", False)),
        "attempts": 0,
        "last_error": "",
    }
    tmp = q_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(item, fh, ensure_ascii=False)
    os.replace(tmp, q_path)
    _sync_ensure_flusher()
    _SYNC_WAKE_EV.set()
    return True


def _sync_post_item(sess, target_url: str, token: str, item: dict, worker_name: str) -> tuple[bool, dict]:
    headers = {"content-type": "application/json; charset=utf-8"}
    if token:
        headers["X-Leo-Token"] = token
    payload = {
        "filename": item.get("filename", ""),
        "hero_slug": item.get("hero_slug", "HIT"),
        "bucket": item.get("bucket", "HIT"),
        "xml": item.get("xml", ""),
        "sha256": item.get("sha256", ""),
        "worker": worker_name,
        "token": token,
    }
    r = sess.post(
        f"{target_url}/upload-hit",
        json=payload,
        headers=headers,
        timeout=12,
        proxies={"http": None, "https": None},
    )
    try:
        data = r.json()
    except Exception:
        data = {"ok": False, "err": f"HTTP {r.status_code}"}
    if r.status_code == 200 and isinstance(data, dict) and data.get("ok"):
        return True, data
    return False, {"ok": False, "err": (data or {}).get("err") or f"HTTP {r.status_code}"}


def _sync_flusher_loop() -> None:
    import requests as _req
    sess = _req.Session()
    sess.trust_env = False
    while not _SYNC_STOP_EV.is_set():
        cfg = _sync_load_cfg()
        qfiles = _sync_queue_files()
        target_url = cfg.get("target_url") or ""
        if not qfiles or not target_url:
            _SYNC_WAKE_EV.wait(6.0)
            _SYNC_WAKE_EV.clear()
            continue

        any_sent = False
        had_err = False
        for qfp in qfiles:
            if _SYNC_STOP_EV.is_set():
                break
            cfg = _sync_load_cfg()
            target_url = cfg.get("target_url") or ""
            if not target_url:
                break
            try:
                with open(qfp, "r", encoding="utf-8") as fh:
                    item = json.load(fh)
            except Exception:
                try:
                    os.remove(qfp)
                except OSError:
                    pass
                continue

            fn = str(item.get("filename") or "hit.xml")
            hero = str(item.get("hero_slug") or "HIT")
            try:
                ok, res = _sync_post_item(
                    sess,
                    target_url,
                    cfg.get("target_token", ""),
                    item,
                    cfg.get("worker_name", "worker"),
                )
            except Exception as exc:
                ok, res = False, {"ok": False, "err": _format_net_err(exc)}

            if ok:
                any_sent = True
                try:
                    os.remove(qfp)
                except OSError:
                    pass
                if bool(cfg.get("delete_after_send", False)) or bool(item.get("delete_after_send", False)):
                    src_xp = str(item.get("xml_path") or "")
                    if src_xp and os.path.isfile(src_xp):
                        abs_xp = os.path.abspath(src_xp)
                        abs_hit = os.path.abspath(HIT_DIR)
                        abs_xg = os.path.abspath(XML_GACHA_HIT_DIR)
                        if abs_xp.startswith(abs_hit + os.sep) or abs_xp.startswith(abs_xg + os.sep):
                            try:
                                os.remove(abs_xp)
                            except OSError:
                                pass
                dup = bool(res.get("duplicate"))
                with _SYNC_LOCK:
                    if dup:
                        _SYNC_STATS["sent_dup"] += 1
                    else:
                        _SYNC_STATS["sent"] += 1
                    _SYNC_STATS["last_send_at"] = time.strftime("%H:%M:%S")
                    _SYNC_STATS["last_error"] = ""
                _sync_record_event(
                    "out", hero, fn,
                    "duplicate" if dup else "sent",
                    peer=target_url,
                    detail="ซ้ำ (เครื่องหลักมีอยู่แล้ว)" if dup else "ส่งถึงเครื่องหลักแล้ว",
                )
            else:
                had_err = True
                err = str(res.get("err") or "send failed")[:180]
                item["attempts"] = int(item.get("attempts") or 0) + 1
                item["last_error"] = err
                try:
                    tmp = qfp + ".tmp"
                    with open(tmp, "w", encoding="utf-8") as fh:
                        json.dump(item, fh, ensure_ascii=False)
                    os.replace(tmp, qfp)
                except Exception:
                    pass
                with _SYNC_LOCK:
                    _SYNC_STATS["failed"] += 1
                    _SYNC_STATS["last_error"] = err
                _sync_record_event("err", hero, fn, "retry", peer=target_url, detail=err)
                break  # back off before hammering unreachable host

        wait_s = 8.0 if had_err else (0.5 if any_sent and _sync_queue_files() else 6.0)
        _SYNC_WAKE_EV.wait(wait_s)
        _SYNC_WAKE_EV.clear()


def _sync_ensure_flusher() -> None:
    with _SYNC_LOCK:
        if _SYNC_FLUSHER_STARTED[0]:
            return
        _SYNC_FLUSHER_STARTED[0] = True
    threading.Thread(target=_sync_flusher_loop, name="sync-flusher", daemon=True).start()


def sync_push_existing_hits() -> dict:
    cfg = _sync_load_cfg()
    if not cfg.get("target_url"):
        return {"ok": False, "err": "ยังไม่ได้กรอก Target URL เครื่องหลัก"}
    queued = 0
    seen_files = 0
    for root_dir, bucket in ((HIT_DIR, "HIT"), (XML_GACHA_HIT_DIR, "XML_GACHA")):
        if not os.path.isdir(root_dir):
            continue
        for cur_root, _, files in os.walk(root_dir):
            for fn in files:
                if not fn.lower().endswith(".xml"):
                    continue
                fp = os.path.join(cur_root, fn)
                seen_files += 1
                rel_dir = os.path.relpath(cur_root, root_dir)
                h_slug = "" if rel_dir == "." else rel_dir.replace("\\", "/").split("/")[0]
                if sync_enqueue_hit(fp, hero_slug=h_slug, bucket=bucket, source="manual", force=True):
                    queued += 1
    _sync_ensure_flusher()
    _SYNC_WAKE_EV.set()
    return {"ok": True, "scanned": seen_files, "queued": queued, "pending": len(_sync_queue_files())}


def sync_test_connection(url: str = "", token: str = "") -> dict:
    import requests as _req
    cfg = _sync_load_cfg()
    tgt = _sync_normalize_url(url or cfg.get("target_url", ""))
    tok = token if url else (token or cfg.get("target_token", ""))
    if not tgt:
        return {"ok": False, "err": "กรุณากรอก URL เครื่องหลักก่อน เช่น http://26.x.x.x:8788"}
    t0 = time.time()
    try:
        sess = _req.Session()
        sess.trust_env = False
        headers = {"X-Leo-Token": tok} if tok else {}
        r = sess.get(f"{tgt}/ping", headers=headers, timeout=6, proxies={"http": None, "https": None})
        ms = int((time.time() - t0) * 1000)
        try:
            data = r.json()
        except Exception:
            data = {}
        if r.status_code == 200 and data.get("ok"):
            return {
                "ok": True,
                "ms": ms,
                "host": data.get("host") or tgt,
                "version": data.get("version") or "",
                "url": tgt,
            }
        return {"ok": False, "ms": ms, "err": data.get("err") or f"HTTP {r.status_code}"}
    except Exception as exc:
        return {"ok": False, "err": _format_net_err(exc)}


def sync_open_firewall(port: int = 0) -> dict:
    cfg = _sync_load_cfg()
    p = int(port or cfg.get("recv_port") or 8788)
    rule_name = f"LeonardAPI HIT Hub ({p})"
    cf = getattr(_sp, "CREATE_NO_WINDOW", 0)
    try:
        _sp.run(
            ["netsh", "advfirewall", "firewall", "delete", "rule", f"name={rule_name}"],
            capture_output=True, text=True, timeout=6, creationflags=cf,
        )
        r = _sp.run(
            [
                "netsh", "advfirewall", "firewall", "add", "rule",
                f"name={rule_name}", "dir=in", "action=allow", "protocol=TCP", f"localport={p}",
            ],
            capture_output=True, text=True, timeout=6, creationflags=cf,
        )
        if r.returncode == 0:
            return {"ok": True, "port": p, "msg": f"เปิด Windows Firewall พอร์ต TCP {p} เรียบร้อย"}
        err = (r.stderr or r.stdout or "ต้องรันโปรแกรมแบบ Run as Administrator").strip()
        return {"ok": False, "err": err[:220]}
    except Exception as exc:
        return {"ok": False, "err": str(exc)[:180]}


def sync_status_payload() -> dict:
    cfg = _sync_load_cfg()
    with _SYNC_LOCK:
        recv = {
            "running": bool(_SYNC_RECV_STATE.get("running")),
            "port": int(_SYNC_RECV_STATE.get("port") or cfg.get("recv_port") or 8788),
            "error": _SYNC_RECV_STATE.get("error") or "",
        }
        stats = dict(_SYNC_STATS)
        recent = list(reversed(_SYNC_RECENT[-40:]))
    return {
        "ok": True,
        "config": cfg,
        "receiver": recv,
        "urls": _sync_list_local_urls(recv["port"] or cfg["recv_port"]),
        "queue_count": len(_sync_queue_files()),
        "stats": stats,
        "recent": recent,
    }


def sync_bootstrap() -> None:
    cfg = _sync_load_cfg()
    if cfg.get("mode") in ("receiver", "both"):
        st = sync_start_or_reload_receiver(cfg)
        if st.get("running"):
            print(f"[sync-hub] receiver listening on 0.0.0.0:{st['port']}")
        elif st.get("error"):
            print(f"[sync-hub] receiver failed on port {st.get('port')}: {st['error']}")
    if cfg.get("mode") in ("sender", "both") or _sync_queue_files():
        _sync_ensure_flusher()
        if _sync_queue_files() and cfg.get("target_url"):
            _SYNC_WAKE_EV.set()


# ---------- HTTP ----------
class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args): pass

    def handle_one_request(self):
        try:
            return super().handle_one_request()
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            # ordinary client-disconnect on SSE long-poll — not an error
            self.close_connection = True
            return

    def _send(self, code, body, ctype="application/json; charset=utf-8",
              headers=None):
        self.send_response(code)
        self.send_header("content-type", ctype)
        self.send_header("content-length", str(len(body)))
        self.send_header("cache-control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self):
        n = int(self.headers.get("content-length") or 0)
        if n <= 0: return {}
        raw = self.rfile.read(n)
        try: return json.loads(raw.decode("utf-8")) if raw else {}
        except Exception: return {}

    def _serve_static(self, rel):
        fp = os.path.join(WEB_DIR, rel)
        if not os.path.exists(fp):
            self._send(404, b"not found", "text/plain"); return
        if fp.endswith(".html"): ct = "text/html; charset=utf-8"
        elif fp.endswith(".json"): ct = "application/json; charset=utf-8"
        elif fp.endswith(".js"): ct = "text/javascript; charset=utf-8"
        elif fp.endswith(".css"): ct = "text/css; charset=utf-8"
        else: ct = "application/octet-stream"
        with open(fp, "rb") as fh:
            body = fh.read()
        if fp.endswith(".html"):
            # inject a BUILD_ID the client can check against to force reload on mismatch
            try: mt = int(os.path.getmtime(fp))
            except Exception: mt = int(time.time())
            tag = (f"<script>window.__BUILD_ID__='{mt}';"
                   f"(function(){{var k='__bld_'+location.pathname;var p=sessionStorage.getItem(k);"
                   f"if(p && p!==String({mt})){{sessionStorage.setItem(k,String({mt}));"
                   f"location.reload(true);return;}}sessionStorage.setItem(k,String({mt}));}})();</script>").encode()
            # drop immediately after <head>
            body = body.replace(b"<head>", b"<head>" + tag, 1)
        self._send(200, body, ct, headers={
            "cache-control": "no-store, no-cache, must-revalidate, max-age=0",
            "pragma": "no-cache",
            "expires": "0",
        })

    def do_GET(self):
        u = urlparse(self.path)
        path, qs = u.path, parse_qs(u.query)
        q = lambda k, d="": (qs.get(k) or [d])[0]

        if path in ("/", "/index.html"):
            self._serve_static("index.html"); return
        if path.startswith("/web/") or path.startswith("/static/"):
            self._serve_static(path.split("/", 2)[-1]); return

        if path == "/api/accounts":
            rows, stats, heroes = _list_accounts_snapshot()
            if q("all") == "1":
                self._send(200, _json({"accounts": rows, "total": len(rows),
                                       "filtered_total": len(rows),
                                       "stats": stats, "heroes": heroes,
                                       "dir": ACCOUNTS_DIR,
                                       "hit_dir": HIT_DIR,
                                       "norand_dir": NORAND_DIR})); return
            limit = max(1, min(10000, int(q("limit") or 1000)))
            hit_only = q("hit_only")
            q_str = q("q").lower().strip()
            hero_q = q("hero").lower().strip()
            min_hit = int(q("min_hit") or 0)
            filt = rows
            if hit_only in ("1", "true", "0", "false"):
                want_hit = hit_only in ("1", "true")
                filt = [r for r in filt if bool(r.get("hit")) == want_hit]
            if min_hit > 0:
                filt = [r for r in filt if int(r.get("hit_count") or len(r.get("matched_heroes") or []) or (1 if r.get("hit") else 0)) >= min_hit]
            if hero_q:
                filt = [r for r in filt if any(
                    hero_q in str((h.get("name") if isinstance(h, dict) else h) or "").lower()
                    or hero_q in str((h.get("code") if isinstance(h, dict) else "") or "").lower()
                    for h in (r.get("matched_heroes") or [])
                )]
            if q_str:
                filt = [r for r in filt if (
                    q_str in str(r.get("display_name") or "").lower()
                    or q_str in str(r.get("uid") or "").lower()
                    or q_str in str(r.get("name") or "").lower()
                    or q_str in str(r.get("file_stem") or "").lower()
                    or q_str in str(r.get("mid") or "").lower()
                    or any(q_str in str((h.get("name") if isinstance(h, dict) else h) or "").lower()
                           or q_str in str((h.get("code") if isinstance(h, dict) else "") or "").lower()
                           for h in (r.get("matched_heroes") or []))
                )]
            self._send(200, _json({
                "accounts": filt[:limit],
                "total": len(rows),
                "filtered_total": len(filt),
                "stats": stats,
                "heroes": heroes,
                "dir": ACCOUNTS_DIR,
                "hit_dir": HIT_DIR,
                "norand_dir": NORAND_DIR,
            })); return

        if path == "/api/catalog":
            fp = os.path.join(WEB_DIR, "_catalog.json")
            if q("sync") in ("1", "true"):
                try:
                    out = _sync_catalog_from_api(q("id") or q("name"))
                    self._send(200, _json(out)); return
                except Exception as exc:
                    self._send(200, _json({"ok": False, "err": str(exc)})); return
            try:
                from lgrgs_api.client import catalog as _cat
                ndb_fp = _cat._find_ndb_path("lang_unit.ndb")
                if ndb_fp and (not os.path.exists(fp) or os.path.getmtime(ndb_fp) > os.path.getmtime(fp)):
                    with _CATALOG_SYNC_LOCK:
                        _cat.merge_catalog_from_ndb(fp)
            except Exception:
                pass
            if os.path.exists(fp):
                with open(fp, "rb") as fh:
                    self._send(200, fh.read(), "application/json; charset=utf-8")
            else:
                self._send(200, _json({"units": [], "err": "no catalog"}))
            return

        if path == "/api/status":
            name = _resolve_name(q("id") or q("name"))
            if not name:
                self._send(400, _json({"err": "need id"})); return
            try: self._send(200, _json(runner.status(name)))
            except Exception as exc:
                self._send(200, _json({"ok": False, "err": str(exc)}))
            return

        if path == "/api/check":
            name = _resolve_name(q("id"))
            if not name:
                self._send(400, _json({"err": "unknown id"})); return
            targets = [t.strip() for t in q("targets").split(",") if t.strip()]
            presets = [t.strip() for t in q("presets").split(",") if t.strip()]
            min_grade = int(q("min_grade") or 0)
            try:
                out = runner.check_account(
                    name, targets=targets or None,
                    presets=presets or None, min_grade=min_grade)
                self._send(200, _json(out))
            except Exception as exc:
                self._send(200, _json({"ok": False, "err": str(exc)}))
            return

        if path == "/api/gifts":
            name = _resolve_name(q("id"))
            if not name:
                self._send(400, _json({"err": "unknown id"})); return
            do_missions = str(q("missions") or "1") not in ("0", "false", "")
            jid = _job_new("gifts", {"name": name, "missions": do_missions})
            threading.Thread(target=_run_single_claim,
                             args=(jid, name, do_missions), daemon=True).start()
            self._send(202, _json({"job_id": jid, "ok": True})); return

        if path == "/api/missions":
            name = _resolve_name(q("id"))
            if not name:
                self._send(400, _json({"err": "unknown id"})); return
            do_claim = str(q("claim") or "1") not in ("0", "false", "")
            try:
                out = runner.sevendays(name, claim=do_claim)
                self._send(200, _json({"ok": True, "result": out}))
            except Exception as exc:
                self._send(200, _json({"ok": False, "err": str(exc)}))
            return

        if path == "/api/gacha/info":
            try:
                license_client.assert_runtime_ok()
            except Exception as exc:
                self._send(200, _json({"ok": False, "err": str(exc)})); return
            force_refresh = q("force") in ("1", "true")
            with _UI_GACHA_INFO_LOCK:
                if (not force_refresh
                        and _UI_GACHA_INFO_CACHE["groups"] is not None
                        and (time.time() - _UI_GACHA_INFO_CACHE["ts"]) < 120.0):
                    self._send(200, _json({"ok": True, "key": q("id"),
                                           "groups": _UI_GACHA_INFO_CACHE["groups"]})); return

            raw_id = q("id") or q("name")
            acc = None
            name = raw_id
            # O(1) direct load across all 4 buckets before scanning 68k+ files.
            if raw_id:
                for sub in (ACCOUNTS_DIR, NORAND_DIR, HIT_DIR, CHECKED_DIR):
                    a = store.load(raw_id, sub)
                    if a is not None and a.has_session:
                        acc = a
                        name = a.name
                        break
            if acc is None and raw_id:
                resolved = _resolve_name(raw_id)
                if resolved and resolved != raw_id:
                    for sub in (ACCOUNTS_DIR, NORAND_DIR, HIT_DIR, CHECKED_DIR):
                        a = store.load(resolved, sub)
                        if a is not None and a.has_session:
                            acc = a
                            name = a.name
                            break
            if acc is None:
                # Pick first valid account via O(1) scandir instead of scanning 68k+ files.
                for sub in (ACCOUNTS_DIR, NORAND_DIR, HIT_DIR):
                    if not os.path.isdir(sub):
                        continue
                    try:
                        with os.scandir(sub) as it:
                            for de in it:
                                if de.name.endswith(".json") and not de.name.startswith("_"):
                                    try:
                                        a = store.load(de.name[:-5], sub)
                                    except Exception:
                                        a = None
                                    if a is not None and a.has_session:
                                        acc = a
                                        name = a.name
                                        break
                    except OSError:
                        pass
                    if acc is not None:
                        break
            px_pool = []
            if _chan_proxy_has_content():
                px_path, _ = _resolve_proxy_source()
                px_pool = runner.load_proxy_pool(px_path) or []
            def _mint_probe():
                last_m = None
                for m_att in range(3 if px_pool else 1):
                    m_px = px_pool[m_att % len(px_pool)] if px_pool else None
                    try:
                        runner.create_guest_account(
                            name="_banner_probe", auto_claim=False,
                            fast_fail_429=bool(px_pool), verify=False, proxy=m_px,
                        )
                        a = store.load("_banner_probe")
                        if a is not None and a.has_session:
                            return a, None
                    except Exception as exc:
                        last_m = exc
                return None, last_m

            if acc is None:
                # Brand-new EXE install with 0 accounts: auto-mint 1 probe guest so
                # "โหลดตู้" works out-of-the-box without making the user create one manually.
                acc, last_mint_exc = _mint_probe()
                if acc is not None:
                    name = acc.name
                else:
                    err_hint = f" ({str(last_mint_exc)[:100]})" if last_mint_exc else ""
                    self._send(200, _json({"ok": False, "err": f"ยังไม่มีบัญชีและสร้าง guest อัตโนมัติไม่สำเร็จ{err_hint}"})); return
            try:
                payload = None
                last_exc = None
                minted_fallback = False
                tries = min(max(len(px_pool), 3), 4) if px_pool else 1
                attempt = 0
                while attempt < tries:
                    px = px_pool[attempt % len(px_pool)] if px_pool else None
                    try:
                        api = runner.open_session(acc, proxy=px, fresh=(attempt > 0))
                        api.timeout = (6.0, 12.0) if px else 12.0
                        api.retries = 1
                        try:
                            api.login()
                            payload = api.gacha_info()
                        except Exception as call_exc:
                            if "401" in str(call_exc) and getattr(acc, "refresh_user_token", ""):
                                acc = runner.renew_session(acc, proxy=px)
                                store.save(acc)
                                api = runner.open_session(acc, proxy=px, fresh=True)
                                api.timeout = (6.0, 12.0) if px else 12.0
                                api.retries = 1
                                api.login()
                                payload = api.gacha_info()
                            else:
                                raise
                        last_exc = None
                        break
                    except Exception as exc:
                        last_exc = exc
                        if "401" in str(exc) and not minted_fallback:
                            minted_fallback = True
                            runner.drop_session(name)
                            probe_acc, _ = _mint_probe()
                            if probe_acc is not None:
                                acc = probe_acc
                                name = acc.name
                                continue
                        if attempt < tries - 1 and (_is_ipban(exc) or _is_transient(exc)):
                            runner.drop_session(name)
                            attempt += 1
                            continue
                        break
                if last_exc is not None:
                    raise last_exc
                groups = []
                for entry in payload.get("gachaGroupResponseList") or []:
                    gg = entry.get("gachaGroup") or {}
                    featured = gg.get("titleRewardCodes") or []
                    bg = gg.get("bgUrl") or {}
                    lbg = gg.get("listBgUrl") or {}
                    for gi in gg.get("gachaGroupInfos") or []:
                        groups.append({
                            "name": gg.get("gachaName") or gg.get("groupId"),
                            "display": gg.get("gachaDisplayType", ""),
                            "featured": featured,
                            "listBg": lbg.get("th") or lbg.get("en") or (next(iter(lbg.values()), "") if lbg else ""),
                            "bg": bg.get("th") or bg.get("en") or (next(iter(bg.values()), "") if bg else ""),
                            "start": gg.get("exposureStartDate"),
                            "end": gg.get("exposureEndDate"),
                            "groupId": gi.get("groupId"),
                            "gachaId": gi.get("gachaId"),
                            "index": gi.get("gachaIndex", 1),
                            "count": gi.get("gachaCount", 1),
                            "payType": gi.get("gachaPlayType") or gi.get("gachaType"),
                            "needRuby": gi.get("displayRubyPrice") or gi.get("needRuby", 0),
                            "needTicket": gi.get("displayTicketPrice") or gi.get("needTicket") or (gi.get("ticketPayableCost") if gi.get("ticketPayableType") == "TICKET" else 0) or 0,
                            "needClassicTicket": gi.get("displayClassicTicketPrice") or gi.get("needClassicTicket") or (gi.get("ticketPayableCost") if gi.get("ticketPayableType") == "CLASSIC_TICKET" else 0) or 0,
                            "needFriendship": gi.get("displayFriendshipPrice") or gi.get("needFriendship", 0),
                            "needEventTicket": gi.get("displayEventTicketPrice") or gi.get("needEventTicket", 0),
                            "ticketPayableType": gi.get("ticketPayableType") or "",
                        })
                with _UI_GACHA_INFO_LOCK:
                    _UI_GACHA_INFO_CACHE["ts"] = time.time()
                    _UI_GACHA_INFO_CACHE["groups"] = groups
                self._send(200, _json({"ok": True, "key": q("id"),
                                       "groups": groups}))
            except Exception as exc:
                self._send(200, _json({"ok": False, "err": str(exc)}))
            return

        if path == "/api/gacha/pull":
            name = _resolve_name(q("id"))
            if not name:
                self._send(400, _json({"err": "unknown id"})); return
            group = q("group"); gacha = q("gacha")
            index = int(q("index") or 1)
            pay = (q("pay") or "ticket").lower()
            use_ticket = pay in ("ticket", "1", "true", "yes")
            targets = [t.strip() for t in q("targets").split(",") if t.strip()]
            presets = [t.strip() for t in q("presets").split(",") if t.strip()]
            min_grade = int(q("min_grade") or 0)
            try:
                out = runner.gacha_pull_and_check(
                    name, group_id=group, gacha_id=gacha,
                    gacha_index=index, use_ticket=use_ticket,
                    targets=targets or None, presets=presets or None,
                    min_grade=min_grade)
                out["ok"] = True
                self._send(200, _json(out))
            except Exception as exc:
                self._send(200, _json({"ok": False, "err": str(exc)}))
            return

        if path == "/api/xml":
            # path=<rel> → serve the file directly from ACCOUNTS_DIR (sandboxed)
            rel = q("path")
            if rel:
                rel_norm = os.path.normpath(rel).replace("\\", "/")
                if ".." in rel_norm.split("/"):
                    self._send(400, b"bad path", "text/plain"); return
                fp = os.path.join(ACCOUNTS_DIR, rel_norm)
                if not os.path.exists(fp):
                    self._send(404, b"not found", "text/plain"); return
                with open(fp, "rb") as fh:
                    self._send(200, fh.read(), "application/xml; charset=utf-8",
                               headers={"content-disposition":
                                        f'attachment; filename="{os.path.basename(fp)}"'})
                return
            key = q("id") or q("name")
            ids = [k for k in key.split(",") if k.strip()]
            if len(ids) > 1 or q("zip"):
                return self._zip_xml(ids or [key])
            raw_key = ids[0] if ids else key
            # try HIT (including per-hero subfolders) / NORANDOM / accounts
            for sub in (HIT_DIR, NORAND_DIR, ACCOUNTS_DIR):
                fp = os.path.join(sub, f"{raw_key}_LINE_COCOS_PREF_KEY.xml")
                if not os.path.exists(fp) and sub == HIT_DIR and os.path.isdir(sub):
                    target_fn = f"{raw_key}_LINE_COCOS_PREF_KEY.xml"
                    for rdir, _, fns in os.walk(sub):
                        if target_fn in fns:
                            fp = os.path.join(rdir, target_fn)
                            break
                if os.path.exists(fp):
                    with open(fp, "rb") as fh:
                        self._send(200, fh.read(),
                                   "application/xml; charset=utf-8",
                                   headers={"content-disposition":
                                            f'attachment; filename="{raw_key}_LINE_COCOS_PREF_KEY.xml"'})
                    return
            # fall back to store lookup + fresh export (only works for live accounts)
            name = _resolve_name(raw_key)
            if not name:
                self._send(404, b"not found (searched HIT/NORANDOM/accounts)", "text/plain"); return
            fp = _xml_path(name)
            if not os.path.exists(fp):
                try: runner.export_xml(name, out_path=fp)
                except Exception as exc:
                    self._send(500, f"export failed: {exc}".encode(), "text/plain"); return
            with open(fp, "rb") as fh:
                data = fh.read()
            self._send(200, data, "application/xml; charset=utf-8", headers={
                "content-disposition":
                    f'attachment; filename="{name}_LINE_COCOS_PREF_KEY.xml"'})
            return

        if path == "/api/xml_zip":
            key = q("id") or ""
            ids = [k for k in key.split(",") if k.strip()]
            return self._zip_xml(ids)

        if path == "/api/zip_hit":
            # zip every XML in HIT/ (or NORANDOM/ with ?src=norandom, or all with ?src=all)
            src = (q("src") or "hit").lower()
            if src == "all":
                dirs = (HIT_DIR, NORAND_DIR, ACCOUNTS_DIR)
                label = "all"
            elif src == "norandom":
                dirs = (NORAND_DIR,)
                label = "norandom"
            else:
                dirs = (HIT_DIR,)
                label = "hit"
            buf = io.BytesIO()
            count = 0
            used_names = set()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                for src_dir in dirs:
                    if not os.path.isdir(src_dir):
                        continue
                    for rdir, _, fns in os.walk(src_dir):
                        for fn in sorted(fns):
                            if not fn.lower().endswith(".xml"):
                                continue
                            rel = os.path.relpath(os.path.join(rdir, fn), src_dir).replace("\\", "/")
                            arc = rel
                            if arc in used_names:
                                base, ext = os.path.splitext(rel)
                                n = 2
                                while f"{base}_{n}{ext}" in used_names:
                                    n += 1
                                arc = f"{base}_{n}{ext}"
                            used_names.add(arc)
                            zf.write(os.path.join(rdir, fn), arcname=arc)
                            count += 1
            self._send(200, buf.getvalue(), "application/zip", headers={
                "content-disposition":
                    f'attachment; filename="{label}_xml_{count}.zip"'})
            return

        if path == "/api/auto_export":
            key = q("id") or ""
            ids = [k for k in key.split(",") if k.strip()]
            if q("zip"):
                return self._zip_xml(ids)
            out_dir = q("dir") or ""
            built = []
            for k in ids:
                name = _resolve_name(k)
                if not name: continue
                try:
                    dest = os.path.join(out_dir, f"{name}_LINE_COCOS_PREF_KEY.xml") \
                        if out_dir else _xml_path(name)
                    if out_dir: os.makedirs(out_dir, exist_ok=True)
                    xml = runner.export_xml(name, out_path=dest)
                    built.append({"name": name, "xml": xml})
                except Exception as exc:
                    built.append({"name": name, "err": str(exc)[:120]})
            self._send(200, _json({"ok": True, "built": built})); return

        if path == "/api/daily":
            run = q("run") == "1"
            msg = "ok" if run else "idle"
            self._send(200, _json({"ok": True, "msg": msg, "ran": run})); return

        if path == "/api/recapture":
            self._send(200, _json({"ok": True, "msg": "ไม่มี capture pipeline"})); return

        if path == "/api/proxy-status":
            self._send(200, _json(_proxy_status())); return

        if path == "/api/ui-state":
            self._send(200, _json(_load_ui_state())); return

        if path == "/api/sync/status":
            self._send(200, _json(sync_status_payload())); return

        if path == "/api/license-info":
            self._send(200, _json(license_client.get_active_license())); return

        if path == "/api/proxy":
            txt, tgt = _read_proxy_text()
            st = _proxy_status()
            st["ok"] = True
            st["text"] = txt
            st["target"] = tgt
            st.update(_read_webshare_cfg())
            self._send(200, _json(st)); return

        if path == "/api/jobs":
            with JOBS_LOCK:
                rows = sorted(JOBS.values(), key=lambda j: j["started_at"],
                              reverse=True)[:20]
            self._send(200, _json({"jobs": rows})); return

        if path == "/api/job":
            jid = q("id")
            try:
                woffset = max(0, int(q("woffset") or 0))
            except Exception:
                woffset = 0
            try:
                wlimit = max(1, min(100, int(q("wlimit") or 25)))
            except Exception:
                wlimit = 25
            with JOBS_LOCK:
                j = JOBS.get(jid)
                if not j:
                    self._send(404, _json({"err": "no such job"})); return
                # Snapshot mutable fields inside JOBS_LOCK so concurrent
                # _job_log / _bump_progress mutations never crash json.dumps.
                prog = j.get("progress")
                wmap = j.get("workers") or {}
                w_keys = sorted(wmap.keys())
                w_ok_total = sum(int(wmap[k].get("ok") or 0) for k in w_keys)
                w_fail_total = sum(int(wmap[k].get("fail") or 0) for k in w_keys)
                w_hit_total = sum(int(wmap[k].get("hit") or 0) for k in w_keys)
                w_slice = [
                    {
                        "id": wmap[k]["id"],
                        "ok": wmap[k]["ok"],
                        "fail": wmap[k]["fail"],
                        "hit": wmap[k]["hit"],
                        "lines": list(wmap[k]["lines"]),
                    }
                    for k in w_keys[woffset:woffset + wlimit]
                ]
                snap = {
                    "id": j.get("id"),
                    "kind": j.get("kind"),
                    "state": j.get("state"),
                    "payload": j.get("payload"),
                    "started_at": j.get("started_at"),
                    "finished_at": j.get("finished_at"),
                    "error": j.get("error"),
                    "result": j.get("result"),
                    "log": list(j.get("log") or []),
                    "worker_total": len(w_keys),
                    "worker_ok": w_ok_total,
                    "worker_fail": w_fail_total,
                    "worker_hit": w_hit_total,
                    "workers": w_slice,
                }
                if isinstance(prog, dict):
                    snap["progress"] = {
                        **prog,
                        "rows": list(prog.get("rows") or []),
                    }
            self._send(200, _json(snap)); return

        if path == "/api/livereload":
            # Server-Sent Events: emits "reload" when any watched file changes.
            try:
                self.send_response(200)
                self.send_header("content-type", "text/event-stream; charset=utf-8")
                self.send_header("cache-control", "no-cache")
                self.send_header("connection", "keep-alive")
                self.end_headers()
                start = LIVERELOAD_TICK[0]
                self.wfile.write(f"event: boot\ndata: {BOOT_ID}\n\n".encode()); self.wfile.flush()
                deadline = time.time() + 300  # 5-min long-poll, then client reconnects
                while time.time() < deadline:
                    time.sleep(1.0)
                    if LIVERELOAD_TICK[0] != start:
                        self.wfile.write(b"event: reload\ndata: 1\n\n")
                        self.wfile.flush()
                        return
                    # heartbeat so proxies/browsers don't drop
                    self.wfile.write(b": tick\n\n"); self.wfile.flush()
            except Exception:
                pass
            return

        if path == "/api/import_progress":
            k = q("kind").strip()
            snap = dict(_IMPORT_PROG.get(k) or {"active": False})
            self._send(200, _json({"ok": True, **snap})); return

        if path == "/api/check/active_job":
            self._send(200, _json({"ok": True, "job_id": _ACTIVE_CHECK_JID[0]})); return

        if path == "/api/check/list":
            db = _checked_db_load()
            vals = sorted(db.values(), key=lambda r: r.get("saved_at", 0), reverse=True)
            slim = len(vals) > 2500
            stock_counts: dict[str, int] = {}
            combo_map: dict[str, dict] = {}
            rows = []
            for r in vals:
                row = {k: v for k, v in r.items() if k != "_lf_ac"}
                if not row.get("out_filename"):
                    tk_v, rb_v = _checked_tk_rb(row)
                    if tk_v is not None or rb_v is not None:
                        row["out_filename"] = _format_checked_xml_name(
                            row.get("filename") or row.get("name") or "", tk_v, rb_v
                        )
                c_list = r.get("codes") or []
                for c in set(c_list):
                    stock_counts[c] = stock_counts.get(c, 0) + 1
                cc = _rec_hit_combo_codes(r)
                if cc:
                    ckey = ",".join(cc)
                    if ckey not in combo_map:
                        combo_map[ckey] = {"key": ckey, "codes": cc, "count": 0}
                    combo_map[ckey]["count"] += 1
                row["codes_count"] = len(c_list)
                if slim:
                    row["codes"] = []
                rows.append(row)
            stock = [{"code": c, "count": cnt} for c, cnt in sorted(stock_counts.items(), key=lambda kv: (-kv[1], kv[0]))]
            hit_combos = sorted(combo_map.values(), key=lambda x: (-len(x["codes"]), -x["count"], x["key"]))
            self._send(200, _json({"rows": rows, "slim": slim, "stock": stock, "hit_combos": hit_combos})); return

        if path == "/api/check/hero_ids":
            code_q = q("code").strip().lower()
            db = _checked_db_load()
            ids = []
            if code_q:
                for cid, r in db.items():
                    if any(str(c).lower() == code_q for c in (r.get("codes") or [])):
                        ids.append(cid)
            self._send(200, _json({"ok": True, "code": q("code"), "ids": ids})); return

        if path == "/api/check/detail":
            cid = q("id")
            db = _checked_db_load(); rec = db.get(cid)
            if not rec:
                self._send(404, _json({"ok": False, "err": "no such id"})); return
            safe = {k: v for k, v in rec.items() if k != "_lf_ac"}
            self._send(200, _json({"ok": True, "rec": safe})); return

        if path == "/api/check/xml":
            cid = q("id")
            db = _checked_db_load(); rec = db.get(cid)
            if not rec or not os.path.exists(rec.get("xml_path", "")):
                self._send(404, b"not found", "text/plain"); return
            with open(rec["xml_path"], "rb") as fh:
                fn = rec.get("out_filename") or ""
                if not fn:
                    tk_v, rb_v = _checked_tk_rb(rec)
                    fn = _format_checked_xml_name(rec.get("filename") or rec.get("xml_path"), tk_v, rb_v)
                fn = os.path.basename(fn)
                self._send(200, fh.read(), "application/xml; charset=utf-8",
                           headers={"content-disposition": f'attachment; filename="{fn}"'})
            return

        if path == "/api/check/zip_hits":
            combo_q = q("combo").strip().lower()
            hero_code = q("code").strip().lower()
            wanted_combo = sorted({s.strip().lower() for s in combo_q.split(",") if s.strip()}) if combo_q else []
            db = _checked_db_load()
            buf = io.BytesIO()
            n = 0
            used_names: set[str] = set()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                for rec in db.values():
                    cc = _rec_hit_combo_codes(rec)
                    if wanted_combo:
                        if cc != wanted_combo:
                            continue
                    elif hero_code:
                        if not any(str(c).lower() == hero_code for c in (rec.get("codes") or [])):
                            continue
                    elif not cc:
                        continue
                    xp = rec.get("xml_path") or ""
                    if not os.path.exists(xp): continue
                    uid = (rec.get("snapshot", {}).get("user_key") or "")[-8:]
                    grp_dir, hero_dir = _combo_folder_parts(cc) if cc else ("ranger(1)", hero_code or "HIT")
                    tag = hero_dir if (wanted_combo or (not hero_code and cc)) else (hero_code or "HIT")
                    fn_xml = _format_checked_hit_xml_name(rec, tag, uid)
                    if not wanted_combo and not hero_code and cc:
                        arc = f"{grp_dir}/{hero_dir}/{fn_xml}"
                    else:
                        arc = fn_xml
                    if arc in used_names:
                        arc = f"{arc[:-4]}_{n+1}.xml"
                    used_names.add(arc)
                    zf.write(xp, arcname=arc)
                    n += 1
            if not n:
                msg = f"ยังไม่เจอไอดีชุด {combo_q}" if wanted_combo else (f"ยังไม่เจอไอดีที่มี {hero_code}" if hero_code else "ยังไม่เจอ HIT")
                self._send(404, _json({"ok": False, "err": msg})); return
            if wanted_combo:
                dl_name = f"hit_{re.sub(r'[^A-Za-z0-9_+-]+', '_', '+'.join(wanted_combo))}.zip"
            elif hero_code:
                dl_name = f"hero_{re.sub(r'[^A-Za-z0-9_-]+', '_', hero_code)}.zip"
            else:
                dl_name = "hero_check_hits.zip"
            self._send(200, buf.getvalue(), "application/zip",
                       headers={"content-disposition": f'attachment; filename="{dl_name}"'})
            return

        if path == "/api/check/zip_all":
            db = _checked_db_load()
            buf = io.BytesIO()
            ok_n, fail_n = 0, 0
            used_names: set[str] = set()
            report_lines = []
            z_comp = zipfile.ZIP_STORED if len(db) > 5000 else zipfile.ZIP_DEFLATED
            with zipfile.ZipFile(buf, "w", z_comp) as zf:
                for rec in sorted(db.values(), key=lambda r: r.get("saved_at", 0)):
                    xp = rec.get("xml_path") or ""
                    if not xp or not os.path.isfile(xp):
                        continue
                    st = rec.get("status") or ("error" if rec.get("err") else "done")
                    if st == "pending":
                        continue
                    is_err = (st == "error" or bool(rec.get("err")))
                    if is_err:
                        arc = "failed/" + os.path.basename(rec.get("filename") or os.path.basename(xp))
                        fail_n += 1
                    else:
                        fn = rec.get("out_filename") or ""
                        if not fn:
                            tk_v, rb_v = _checked_tk_rb(rec)
                            fn = _format_checked_xml_name(rec.get("filename") or os.path.basename(xp), tk_v, rb_v)
                        arc = os.path.basename(fn)
                        ok_n += 1
                    if arc in used_names:
                        base, ext = os.path.splitext(arc)
                        k = 2
                        while f"{base}_{k}{ext}" in used_names:
                            k += 1
                        arc = f"{base}_{k}{ext}"
                    used_names.add(arc)
                    zf.write(xp, arcname=arc)
                    snap = rec.get("snapshot") or {}
                    tk_obj = snap.get("tickets") or {}
                    tk_tot = tk_obj.get("total") if isinstance(tk_obj, dict) else 0
                    if not is_err:
                        hits_str = ",".join(h.get("code") or "" for h in (rec.get("hits") or []))
                        report_lines.append(
                            f"[OK] {arc} | rsn={snap.get('rsn','')} | lv={snap.get('level',0)} | "
                            f"Tk={tk_tot} (G={tk_obj.get('premium',0)} Ev={tk_obj.get('event',0)} Cls={tk_obj.get('classic',0)}) "
                            f"Rb={snap.get('ruby',0)} | units={len(rec.get('codes') or [])}"
                            + (f" | HIT={hits_str}" if hits_str else "")
                        )
                    else:
                        report_lines.append(f"[FAIL] {rec.get('filename','?')} | {rec.get('err','')}")
                if report_lines:
                    header = f"Hero Check Report: OK={ok_n}, FAIL={fail_n}, TOTAL={ok_n + fail_n}\n" + ("=" * 60) + "\n"
                    zf.writestr("report.txt", (header + "\n".join(report_lines) + "\n").encode("utf-8"))
            if not (ok_n + fail_n):
                self._send(404, _json({"ok": False, "err": "ยังไม่มีรายการที่เช็คเสร็จ"})); return
            self._send(200, buf.getvalue(), "application/zip",
                       headers={"content-disposition": 'attachment; filename="hero_check_all.zip"'})
            return

        if path == "/api/login_batch/list":
            db = _login_db_load()
            vals = list(db.values())
            tot = len(vals)
            ok_n = sum(1 for r in vals if r.get("status") == "done" and r.get("entered_game"))
            rev_n = sum(1 for r in vals if r.get("status") == "done" and r.get("entered_game") and r.get("revived"))
            fail_n = sum(1 for r in vals if r.get("status") == "error")
            pend_n = tot - ok_n - fail_n
            flt_st = q("status").strip().lower()
            q_txt = q("q").strip().lower()
            if flt_st or q_txt:
                filtered = []
                for r in vals:
                    is_ok = r.get("status") == "done" and r.get("entered_game")
                    if flt_st == "ok" and not is_ok:
                        continue
                    elif flt_st == "revived" and not (is_ok and r.get("revived")):
                        continue
                    elif flt_st == "error" and r.get("status") != "error":
                        continue
                    elif flt_st == "pending" and (is_ok or r.get("status") == "error"):
                        continue
                    if q_txt:
                        hay = " ".join([
                            str(r.get("out_filename") or ""), str(r.get("filename") or ""),
                            str(r.get("rsn") or ""), str(r.get("mid") or ""),
                            str(r.get("status") or ""), str(r.get("error") or ""),
                        ]).lower()
                        if q_txt not in hay:
                            continue
                    filtered.append(r)
            else:
                filtered = vals
            filtered.sort(key=lambda r: r.get("saved_at", 0), reverse=True)
            f_tot = len(filtered)
            raw_pg = q("page").strip()
            raw_lim = q("limit").strip()
            limit = max(1, min(500, int(raw_lim or 100)))
            pages = max(1, (f_tot + limit - 1) // limit)
            page = max(1, min(pages, int(raw_pg or 1)))
            start = (page - 1) * limit
            page_rows = filtered[start:start + limit]
            self._send(200, _json({
                "rows": page_rows,
                "total": tot,
                "filtered_total": f_tot,
                "page": page,
                "pages": pages,
                "limit": limit,
                "stats": {"total": tot, "ok": ok_n, "revived": rev_n, "error": fail_n, "pending": pend_n},
                "active_job_id": _ACTIVE_LOGIN_JID[0],
                "detected_popups": runner.get_cached_popup_codes(include_fallback=False),
            })); return

        if path == "/api/login_batch/xml":
            lid = q("id")
            db = _login_db_load()
            rec = db.get(lid)
            xp = ""
            if rec:
                op = rec.get("out_path") or ""
                xp = op if (op and os.path.isfile(op)) else (rec.get("xml_path") or "")
            if not rec or not os.path.isfile(xp):
                self._send(404, b"not found", "text/plain"); return
            fn = rec.get("out_filename") or rec.get("filename") or f"{lid}.xml"
            with open(xp, "rb") as fh:
                self._send(200, fh.read(), "application/xml; charset=utf-8",
                           headers={"content-disposition": f'attachment; filename="{fn}"'})
            return

        if path == "/api/login_batch/zip":
            db = _login_db_load()
            buf = io.BytesIO()
            ok_n, fail_n = 0, 0
            used_names = set()
            report_lines = []
            z_comp = zipfile.ZIP_STORED if len(db) > 5000 else zipfile.ZIP_DEFLATED
            with zipfile.ZipFile(buf, "w", z_comp) as zf:
                for rec in sorted(db.values(), key=lambda r: r.get("saved_at", 0)):
                    op = rec.get("out_path") or ""
                    xp = op if (op and os.path.isfile(op)) else (rec.get("xml_path") or "")
                    if not os.path.isfile(xp):
                        continue
                    is_ok = rec.get("status") == "done" and rec.get("entered_game")
                    if is_ok:
                        arc = rec.get("out_filename") or rec.get("filename") or os.path.basename(xp)
                        ok_n += 1
                    else:
                        arc = "failed/" + (rec.get("filename") or os.path.basename(xp))
                        fail_n += 1
                    if arc in used_names:
                        base, ext = os.path.splitext(arc)
                        k = 2
                        while f"{base}_{k}{ext}" in used_names:
                            k += 1
                        arc = f"{base}_{k}{ext}"
                    used_names.add(arc)
                    zf.write(xp, arcname=arc)
                    if is_ok:
                        rev_tag = " [REVIVED]" if rec.get("revived") else ""
                        report_lines.append(
                            f"[OK]{rev_tag} {arc} | rsn={rec.get('rsn','')} | lv={rec.get('level',0)} | "
                            f"Tk={rec.get('tickets','?')} Rb={rec.get('ruby','?')} | "
                            f"popup={rec.get('popups_ok',0)} 7d={rec.get('sevendays_ok',0)} "
                            f"mission={rec.get('missions_ok',0)} box={rec.get('giftbox_ok',0)}"
                        )
                    else:
                        report_lines.append(f"[FAIL] {rec.get('filename','?')} | {rec.get('error','') or rec.get('status','')}")
                if report_lines:
                    header = f"Login Batch Report: OK={ok_n}, FAIL={fail_n}, TOTAL={ok_n + fail_n}\n" + ("=" * 60) + "\n"
                    zf.writestr("report.txt", (header + "\n".join(report_lines) + "\n").encode("utf-8"))
            if not (ok_n or fail_n):
                self._send(404, _json({"ok": False, "err": "ยังไม่มีไฟล์ XML ในคิว"})); return
            self._send(200, buf.getvalue(), "application/zip",
                       headers={"content-disposition": f'attachment; filename="login_batch_{ok_n}ok_{fail_n}fail.zip"'})
            return

        if path == "/api/team_show/list":
            db = _team_db_load()
            rows = sorted(db.values(), key=lambda r: r.get("saved_at", 0), reverse=True)
            self._send(200, _json({"rows": rows})); return

        if path == "/api/team_show/xml":
            tid = q("id")
            db = _team_db_load()
            rec = db.get(tid)
            if not rec or not os.path.isfile(rec.get("xml_path", "")):
                self._send(404, b"not found", "text/plain"); return
            fn = rec.get("filename") or f"{tid}.xml"
            with open(rec["xml_path"], "rb") as fh:
                self._send(200, fh.read(), "application/xml; charset=utf-8",
                           headers={"content-disposition": f'attachment; filename="{fn}"'})
            return

        if path == "/api/team_show/zip":
            db = _team_db_load()
            buf = io.BytesIO()
            ok_n, skip_n, fail_n = 0, 0, 0
            used_names = set()
            report_lines = []
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                for rec in sorted(db.values(), key=lambda r: r.get("saved_at", 0)):
                    xp = rec.get("xml_path") or ""
                    if not os.path.isfile(xp):
                        continue
                    st = rec.get("status") or "pending"
                    orig = rec.get("filename") or os.path.basename(xp)
                    if st == "done":
                        arc = orig
                        ok_n += 1
                    elif st == "skipped":
                        arc = "skipped/" + orig
                        skip_n += 1
                    else:
                        arc = "failed/" + orig
                        fail_n += 1
                    if arc in used_names:
                        base, ext = os.path.splitext(arc)
                        k = 2
                        while f"{base}_{k}{ext}" in used_names:
                            k += 1
                        arc = f"{base}_{k}{ext}"
                    used_names.add(arc)
                    zf.write(xp, arcname=arc)
                    if st == "done":
                        pl = ", ".join(f"slot{p['slot']+1}:{p.get('name') or p.get('code')}" for p in (rec.get("placed") or []))
                        report_lines.append(f"[OK] {orig} | rsn={rec.get('rsn','')} | {pl}")
                    elif st == "skipped":
                        report_lines.append(f"[SKIP] {orig} | rsn={rec.get('rsn','')} | ไม่มีตัวที่เลือกในไอดี")
                    else:
                        report_lines.append(f"[FAIL] {orig} | {rec.get('error','') or st}")
                if report_lines:
                    header = f"Showcase Team Report: OK={ok_n}, SKIP={skip_n}, FAIL={fail_n}\n" + ("=" * 60) + "\n"
                    zf.writestr("report.txt", (header + "\n".join(report_lines) + "\n").encode("utf-8"))
            if not (ok_n or skip_n or fail_n):
                self._send(404, _json({"ok": False, "err": "ยังไม่มีไฟล์ XML ในคิว"})); return
            self._send(200, buf.getvalue(), "application/zip",
                       headers={"content-disposition": f'attachment; filename="team_show_{ok_n}ok_{skip_n}skip.zip"'})
            return

        if path == "/api/xml_gacha/list":
            db = _xg_db_load()
            vals = list(db.values())
            tot = len(vals)
            hit_n = sum(1 for r in vals if r.get("status") == "hit" or r.get("hit"))
            miss_n = sum(1 for r in vals if r.get("status") == "miss" and not r.get("hit"))
            fail_n = sum(1 for r in vals if r.get("status") == "error")
            pend_n = tot - hit_n - miss_n - fail_n
            hit_only = q("hit_only").strip() in ("1", "true", "yes")
            q_txt = q("q").strip().lower()
            if hit_only or q_txt:
                filtered = []
                for r in vals:
                    if hit_only and not (r.get("status") == "hit" or r.get("hit")):
                        continue
                    if q_txt:
                        hay = " ".join([
                            str(r.get("out_filename") or ""), str(r.get("filename") or ""),
                            str(r.get("rsn") or ""), str(r.get("status") or ""), str(r.get("error") or ""),
                            " ".join(str((m.get("name") or m.get("code") or "") if isinstance(m, dict) else m) for m in (r.get("matched") or [])),
                        ]).lower()
                        if q_txt not in hay:
                            continue
                    filtered.append(r)
            else:
                filtered = vals
            filtered.sort(key=lambda r: (1 if (r.get("status") == "hit" or r.get("hit")) else 0, r.get("saved_at", 0)), reverse=True)
            f_tot = len(filtered)
            raw_pg = q("page").strip()
            raw_lim = q("limit").strip()
            if raw_pg or raw_lim:
                limit = max(1, min(500, int(raw_lim or 100)))
                pages = max(1, (f_tot + limit - 1) // limit)
                page = max(1, min(pages, int(raw_pg or 1)))
                start = (page - 1) * limit
                page_rows = filtered[start:start + limit]
            else:
                limit = 2500
                pages = max(1, (f_tot + limit - 1) // limit)
                page = 1
                page_rows = filtered[:limit]
            self._send(200, _json({
                "rows": page_rows,
                "total": tot,
                "filtered_total": f_tot,
                "page": page,
                "pages": pages,
                "limit": limit,
                "stats": {"total": tot, "hit": hit_n, "miss": miss_n, "error": fail_n, "pending": pend_n},
                "active_job_id": _ACTIVE_XG_JID[0],
                "hit_dir": XML_GACHA_HIT_DIR,
                "norand_dir": XML_GACHA_NORAND_DIR,
            }))
            return

        if path == "/api/xml_gacha/xml":
            xid = q("id")
            db = _xg_db_load()
            rec = db.get(xid)
            if not rec:
                self._send(404, b"not found", "text/plain"); return
            xp = rec.get("out_path") if (rec.get("out_path") and os.path.isfile(rec["out_path"])) else (rec.get("xml_path") or "")
            if not os.path.isfile(xp):
                self._send(404, b"not found", "text/plain"); return
            fn = rec.get("out_filename") or rec.get("filename") or f"{xid}.xml"
            with open(xp, "rb") as fh:
                self._send(200, fh.read(), "application/xml; charset=utf-8",
                           headers={"content-disposition": f'attachment; filename="{fn}"'})
            return

        if path == "/api/xml_gacha/zip":
            src = (q("src") or "hit").lower()
            db = _xg_db_load()
            buf = io.BytesIO()
            hit_n, miss_n, fail_n = 0, 0, 0
            used_names = set()
            report_lines = []
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                for rec in sorted(db.values(), key=lambda r: r.get("saved_at", 0)):
                    xp = rec.get("out_path") if (rec.get("out_path") and os.path.isfile(rec["out_path"])) else (rec.get("xml_path") or "")
                    if not os.path.isfile(xp):
                        continue
                    st = rec.get("status") or "pending"
                    is_hit = (st == "hit" or bool(rec.get("hit")))
                    is_miss = (st == "miss" and not is_hit)
                    if src == "hit" and not is_hit:
                        continue
                    if src == "norandom" and not is_miss:
                        continue
                    fn = rec.get("out_filename") or rec.get("filename") or os.path.basename(xp)
                    if src == "all":
                        if is_hit:
                            arc = "HIT/" + fn; hit_n += 1
                        elif is_miss:
                            arc = "NORANDOM/" + fn; miss_n += 1
                        else:
                            arc = "failed/" + (rec.get("filename") or fn); fail_n += 1
                    else:
                        arc = fn
                        if is_hit: hit_n += 1
                        elif is_miss: miss_n += 1
                        else: fail_n += 1
                    if arc in used_names:
                        base, ext = os.path.splitext(arc)
                        k = 2
                        while f"{base}_{k}{ext}" in used_names:
                            k += 1
                        arc = f"{base}_{k}{ext}"
                    used_names.add(arc)
                    zf.write(xp, arcname=arc)
                    if is_hit:
                        mh = ", ".join(m.get("name") or m.get("code") or "" for m in (rec.get("matched") or []) if isinstance(m, dict))
                        report_lines.append(f"[HIT] {arc} | rsn={rec.get('rsn','')} | rounds={rec.get('rounds',0)} | {mh}")
                    elif is_miss:
                        report_lines.append(f"[NORANDOM] {arc} | rsn={rec.get('rsn','')} | rounds={rec.get('rounds',0)}")
                    else:
                        report_lines.append(f"[FAIL] {arc} | {rec.get('error','') or st}")
                if report_lines:
                    header = f"XML Gacha Report ({src}): HIT={hit_n}, NORANDOM={miss_n}, FAIL={fail_n}\n" + ("=" * 60) + "\n"
                    zf.writestr("report.txt", (header + "\n".join(report_lines) + "\n").encode("utf-8"))
            total_n = hit_n + miss_n + fail_n
            if not total_n:
                self._send(404, _json({"ok": False, "err": f"ยังไม่มีไฟล์ XML ในกลุ่ม {src.upper()}"})); return
            label = "HIT" if src == "hit" else ("NORANDOM" if src == "norandom" else f"{hit_n}hit_{miss_n}norandom")
            self._send(200, buf.getvalue(), "application/zip",
                       headers={"content-disposition": f'attachment; filename="xml_gacha_{label}_{total_n}.zip"'})
            return

        if path == "/api/revive/list":
            db = _rv_db_load()
            rows = sorted(db.values(), key=lambda r: r.get("saved_at", 0), reverse=True)
            self._send(200, _json({
                "rows": rows,
                "active": bool(_REVIVE_ACTIVE[0]),
                "logs": _rv_logs_tail(120),
                "help_dir": HELP_XML_DIR,
            })); return

        if path == "/api/revive/xml":
            rid = q("id")
            rec = _rv_db_load().get(rid)
            xp = (rec.get("help_xml_path") or rec.get("xml_path") or "") if rec else ""
            if not rec or not os.path.isfile(xp):
                self._send(404, b"not found", "text/plain"); return
            fn = os.path.basename(xp) if rec.get("help_xml_path") else (rec.get("filename") or f"{rid}.xml")
            with open(xp, "rb") as fh:
                self._send(200, fh.read(), "application/xml; charset=utf-8",
                           headers={"content-disposition": f'attachment; filename="{fn}"'})
            return

        if path == "/api/revive/zip":
            db = _rv_db_load()
            buf = io.BytesIO()
            ok_n, fail_n = 0, 0
            used, report = set(), []
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                for rec in sorted(db.values(), key=lambda r: r.get("saved_at", 0)):
                    xp = rec.get("help_xml_path") or rec.get("xml_path") or ""
                    if not os.path.isfile(xp):
                        continue
                    st = rec.get("status") or "pending"
                    orig = rec.get("filename") or os.path.basename(xp)
                    if st == "done":
                        arc = orig
                        ok_n += 1
                    else:
                        arc = f"{st}/{orig}"
                        fail_n += 1
                    if arc in used:
                        base, ext = os.path.splitext(arc)
                        k = 2
                        while f"{base}_{k}{ext}" in used:
                            k += 1
                        arc = f"{base}_{k}{ext}"
                    used.add(arc)
                    zf.write(xp, arcname=arc)
                    report.append(f"[{st.upper()}] {orig} | rsn={rec.get('rsn','')} | LV={rec.get('level',0)} | ruby={rec.get('ruby',0)}"
                                  + (f" | {rec['error']}" if rec.get("error") else ""))
                if report:
                    zf.writestr("report.txt", (f"XML Revive Report: OK={ok_n}, FAIL={fail_n}\n" + ("=" * 60) + "\n" + "\n".join(report) + "\n").encode("utf-8"))
            if not (ok_n or fail_n):
                self._send(404, _json({"ok": False, "err": "ยังไม่มีไฟล์ XML ในคิว"})); return
            self._send(200, buf.getvalue(), "application/zip",
                       headers={"content-disposition": f'attachment; filename="revived_{ok_n}ok_{fail_n}fail.zip"'})
            return

        if path == "/api/pvp/list":
            db = _pvp_db_load()
            rows = sorted(db.values(), key=lambda r: r.get("saved_at", 0), reverse=True)
            self._send(200, _json({
                "rows": rows,
                "active": bool(_PVP_ACTIVE[0]),
                "logs": _pvp_logs_tail(120),
            })); return

        if path == "/api/pvp/logs":
            self._send(200, _json({"logs": _pvp_logs_tail(int(q("n") or 120)),
                                   "active": bool(_PVP_ACTIVE[0])})); return

        if path == "/api/pvp/xml":
            pid = q("id")
            db = _pvp_db_load()
            rec = db.get(pid)
            if not rec or not os.path.isfile(rec.get("xml_path", "")):
                self._send(404, b"not found", "text/plain"); return
            fn = rec.get("filename") or f"{pid}.xml"
            with open(rec["xml_path"], "rb") as fh:
                self._send(200, fh.read(), "application/xml; charset=utf-8",
                           headers={"content-disposition": f'attachment; filename="{fn}"'})
            return

        if path == "/api/pvp/zip":
            db = _pvp_db_load()
            buf = io.BytesIO()
            ok_n, fail_n = 0, 0
            used = set()
            report = []
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                for rec in sorted(db.values(), key=lambda r: r.get("saved_at", 0)):
                    xp = rec.get("xml_path") or ""
                    if not os.path.isfile(xp):
                        continue
                    st = rec.get("status") or "pending"
                    orig = rec.get("filename") or os.path.basename(xp)
                    if st == "done":
                        arc = orig
                        ok_n += 1
                    else:
                        arc = f"{st}/{orig}"
                        fail_n += 1
                    if arc in used:
                        base, ext = os.path.splitext(arc)
                        k = 2
                        while f"{base}_{k}{ext}" in used:
                            k += 1
                        arc = f"{base}_{k}{ext}"
                    used.add(arc)
                    zf.write(xp, arcname=arc)
                    report.append(
                        f"[{st.upper()}] {orig} | rsn={rec.get('rsn','')} "
                        f"| trophy {rec.get('trophy_start',0)}→{rec.get('trophy_end',0)} "
                        f"| ruby {rec.get('ruby_start',0)}→{rec.get('ruby_end',0)} "
                        f"| battles={rec.get('battles_run',0)} won={rec.get('battles_won',0)} "
                        f"| feather_left={rec.get('feather_end',0)}"
                    )
                if report:
                    header = (f"PVP Grind Report: OK={ok_n}, FAIL={fail_n}\n"
                              + ("=" * 60) + "\n")
                    zf.writestr("report.txt", (header + "\n".join(report) + "\n").encode("utf-8"))
            if not (ok_n or fail_n):
                self._send(404, _json({"ok": False, "err": "ยังไม่มีไฟล์ XML ในคิว"})); return
            self._send(200, buf.getvalue(), "application/zip",
                       headers={"content-disposition": f'attachment; filename="pvp_{ok_n}ok_{fail_n}fail.zip"'})
            return

        if path == "/api/frog_sell/list":
            db = _fs_db_load()
            rows = sorted(db.values(), key=lambda r: r.get("saved_at", 0), reverse=True)
            self._send(200, _json({
                "rows": rows,
                "logs": _fs_logs_tail(120),
                "active": bool(_FROG_ACTIVE[0]),
                "frog_dir": FROG_DIR,
            }))
            return

        if path == "/api/frog_sell/xml":
            fid = q("id")
            rec = _fs_db_load().get(fid)
            if not rec or not os.path.isfile(rec.get("xml_path", "")):
                self._send(404, b"not found", "text/plain"); return
            fn = rec.get("out_filename") or rec.get("filename") or f"{fid}.xml"
            with open(rec["xml_path"], "rb") as fh:
                self._send(200, fh.read(), "application/xml; charset=utf-8",
                           headers={"content-disposition": f'attachment; filename="{fn}"'})
            return

        if path == "/api/frog_sell/zip":
            db = _fs_db_load()
            buf = io.BytesIO()
            ok_n, fail_n = 0, 0
            used_names = set()
            report_lines = []
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                for rec in sorted(db.values(), key=lambda r: r.get("saved_at", 0)):
                    xp = rec.get("xml_path") or ""
                    if not os.path.isfile(xp):
                        continue
                    st = rec.get("status") or "pending"
                    fn = rec.get("out_filename") or rec.get("filename") or os.path.basename(xp)
                    if st == "done":
                        arc = fn; ok_n += 1
                    else:
                        arc = "failed/" + (rec.get("filename") or fn); fail_n += 1
                    if arc in used_names:
                        base, ext = os.path.splitext(arc)
                        k = 2
                        while f"{base}_{k}{ext}" in used_names:
                            k += 1
                        arc = f"{base}_{k}{ext}"
                    used_names.add(arc)
                    zf.write(xp, arcname=arc)
                    report_lines.append(
                        f"[{st.upper()}] {arc} | rsn={rec.get('rsn','')} | lv={rec.get('level',0)} | "
                        f"sold={rec.get('sold_count',0)} | coin={rec.get('pre_coin','?')}->{rec.get('coin','?')} "
                        f"(+{rec.get('coin_gained',0)})"
                        + (f" | {rec.get('error','')}" if rec.get("error") else "")
                    )
                if report_lines:
                    header = f"Frog Sell Report: DONE={ok_n}, FAIL={fail_n}\n" + ("=" * 60) + "\n"
                    zf.writestr("report.txt", (header + "\n".join(report_lines) + "\n").encode("utf-8"))
            total_n = ok_n + fail_n
            if not total_n:
                self._send(404, _json({"ok": False, "err": "ยังไม่มีไฟล์ XML ในคิวขายกบ"})); return
            self._send(200, buf.getvalue(), "application/zip",
                       headers={"content-disposition": f'attachment; filename="frog_sell_{ok_n}ok_{total_n}total.zip"'})
            return

        if path == "/api/farm/list":
            db = _farm_db_load()
            _st_pri = {"running": 0, "done": 1, "partial": 2, "stopped": 2, "error": 2, "pending": 3}
            rows = sorted(
                db.values(),
                key=lambda r: (
                    _st_pri.get(r.get("status") or "pending", 3),
                    -(int(r.get("stages_done") or 0)),
                    -(int(r.get("saved_at") or 0)),
                ),
            )
            self._send(200, _json({
                "rows": rows,
                "logs": _farm_logs_tail(120),
                "active": bool(_FARM_ACTIVE[0]),
                "farm_dir": FARM_DIR,
            }))
            return

        if path == "/api/farm/xml":
            fid = q("id")
            db = _farm_db_load()
            rec = db.get(fid)
            if not rec or not os.path.isfile(rec.get("xml_path", "")):
                self._send(404, b"not found", "text/plain"); return
            fn = rec.get("out_filename") or rec.get("filename") or f"{fid}.xml"
            with open(rec["xml_path"], "rb") as fh:
                self._send(200, fh.read(), "application/xml; charset=utf-8",
                           headers={"content-disposition": f'attachment; filename="{fn}"'})
            return

        if path == "/api/farm/zip":
            db = _farm_db_load()
            buf = io.BytesIO()
            ok_n, part_n, fail_n = 0, 0, 0
            used_names = set()
            report_lines = []
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                for rec in sorted(db.values(), key=lambda r: r.get("saved_at", 0)):
                    xp = rec.get("xml_path") or ""
                    if not os.path.isfile(xp):
                        continue
                    st = rec.get("status") or "pending"
                    fn = rec.get("out_filename") or rec.get("filename") or os.path.basename(xp)
                    if st == "done":
                        arc = fn; ok_n += 1
                    elif st in ("partial", "stopped"):
                        arc = "partial/" + fn; part_n += 1
                    else:
                        arc = "failed/" + (rec.get("filename") or fn); fail_n += 1
                    if arc in used_names:
                        base, ext = os.path.splitext(arc)
                        k = 2
                        while f"{base}_{k}{ext}" in used_names:
                            k += 1
                        arc = f"{base}_{k}{ext}"
                    used_names.add(arc)
                    zf.write(xp, arcname=arc)
                    report_lines.append(
                        f"[{st.upper()}] {arc} | rsn={rec.get('rsn','')} | "
                        f"stage={rec.get('last_stage','')} | lv={rec.get('level',0)} | "
                        f"ruby={rec.get('pre_ruby','?')}->{rec.get('ruby','?')} | "
                        f"done={rec.get('stages_done',0)}/{rec.get('stages_total',0)}"
                        + (f" | {rec.get('error','')}" if rec.get("error") else "")
                    )
                if report_lines:
                    header = f"Farm Ruby (ไก่บี้) Report: DONE={ok_n}, PARTIAL={part_n}, FAIL={fail_n}\n" + ("=" * 60) + "\n"
                    zf.writestr("report.txt", (header + "\n".join(report_lines) + "\n").encode("utf-8"))
            total_n = ok_n + part_n + fail_n
            if not total_n:
                self._send(404, _json({"ok": False, "err": "ยังไม่มีไฟล์ XML ในคิวไก่บี้"})); return
            self._send(200, buf.getvalue(), "application/zip",
                       headers={"content-disposition": f'attachment; filename="farm_ruby_{ok_n}ok_{total_n}total.zip"'})
            return

        if path == "/api/proxy":
            try:
                self._send(200, _json(_handle_proxy_post(body)))
            except Exception as exc:
                self._send(200, _json({"ok": False, "err": str(exc)}))
            return

        if path == "/api/proxy/test":
            try:
                self._send(200, _json(_handle_proxy_test_post(body)))
            except Exception as exc:
                self._send(200, _json({"ok": False, "err": str(exc)}))
            return

        if path == "/api/ui-state":
            try:
                out = _save_ui_state(body if isinstance(body, dict) else {})
                self._send(200, _json({"ok": True, "updated_at": out.get("updated_at", 0)}))
            except Exception as exc:
                self._send(200, _json({"ok": False, "err": str(exc)}))
            return

        if path == "/api/catalog/sync":
            try:
                out = _sync_catalog_from_api(str(body.get("id") or body.get("name") or ""))
                self._send(200, _json(out))
            except Exception as exc:
                self._send(200, _json({"ok": False, "err": str(exc)}))
            return

        if path == "/api/sync/config":
            try:
                cfg = _sync_save_cfg(body if isinstance(body, dict) else {})
                sync_start_or_reload_receiver(cfg)
                if cfg.get("mode") in ("sender", "both") or _sync_queue_files():
                    _sync_ensure_flusher()
                    _SYNC_WAKE_EV.set()
                self._send(200, _json(sync_status_payload()))
            except Exception as exc:
                self._send(200, _json({"ok": False, "err": str(exc)}))
            return

        if path == "/api/sync/test":
            try:
                out = sync_test_connection(
                    url=str(body.get("url") or ""),
                    token=str(body.get("token") or ""),
                )
                self._send(200, _json(out))
            except Exception as exc:
                self._send(200, _json({"ok": False, "err": str(exc)}))
            return

        if path == "/api/sync/push-all":
            try:
                self._send(200, _json(sync_push_existing_hits()))
            except Exception as exc:
                self._send(200, _json({"ok": False, "err": str(exc)}))
            return

        if path == "/api/sync/firewall":
            try:
                p = int(body.get("port") or 0)
            except Exception:
                p = 0
            self._send(200, _json(sync_open_firewall(p)))
            return

        if path == "/api/sync/clear-queue":
            removed = 0
            for qfp in _sync_queue_files():
                try:
                    os.remove(qfp)
                    removed += 1
                except OSError:
                    pass
            self._send(200, _json({"ok": True, "removed": removed}))
            return

        self._send(404, _json({"err": f"no route {path}"}))

    def _zip_xml(self, keys):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for k in keys:
                name = _resolve_name(k)
                if not name: continue
                fp = _xml_path(name)
                if not os.path.exists(fp):
                    try: runner.export_xml(name, out_path=fp)
                    except Exception: continue
                if os.path.exists(fp):
                    zf.write(fp, arcname=f"{name}_LINE_COCOS_PREF_KEY.xml")
        self._send(200, buf.getvalue(), "application/zip", headers={
            "content-disposition": 'attachment; filename="xml_bundle.zip"'})

    def do_POST(self):
        u = urlparse(self.path)
        path = u.path
        body = self._read_body()

        if path == "/api/login_batch/stage":
            # Accept single XML text OR a base64-encoded ZIP containing many XMLs
            zip_b64 = str(body.get("zip_b64") or "").strip()
            if zip_b64:
                import base64 as _b64
                try:
                    raw = _b64.b64decode(zip_b64)
                    items = _login_extract_zip(raw)
                except Exception as exc:
                    self._send(200, _json({"ok": False, "err": f"แตกไฟล์ ZIP ไม่ได้: {str(exc)[:180]}"})); return
                added, failed = 0, []
                for fn, txt in items:
                    try:
                        _login_stage_xml(txt, fn)
                        added += 1
                    except Exception as exc:
                        failed.append({"filename": fn, "err": str(exc)[:120]})
                self._send(200, _json({"ok": True, "added": added, "failed": failed, "total_in_zip": len(items)}))
                return
            xml_text = str(body.get("xml") or "")
            filename = str(body.get("filename") or "upload.xml")
            try:
                rec = _login_stage_xml(xml_text, filename)
                self._send(200, _json({"ok": True, "added": 1, "rec": rec}))
            except Exception as exc:
                self._send(200, _json({"ok": False, "err": str(exc)[:240], "filename": filename}))
            return

        if path == "/api/login_batch/run":
            workers = max(1, min(10000, int(body.get("workers") or 10)))
            use_proxy_pool = bool(body.get("use_proxy_pool", False))
            rerun_all = bool(body.get("rerun_all", False))
            auto_popups = bool(body.get("auto_popups", True))
            auto_revive = bool(body.get("auto_revive", True))
            raw_codes = body.get("popup_codes")
            if isinstance(raw_codes, str):
                popup_codes = [c.strip() for c in raw_codes.split(",") if c.strip()]
            elif isinstance(raw_codes, list):
                popup_codes = raw_codes
            else:
                popup_codes = []
            opts = {
                "claim_popup": bool(body.get("claim_popup", True)),
                "auto_popups": auto_popups,
                "auto_revive": auto_revive,
                "claim_7day": bool(body.get("claim_7day", False)),
                "claim_missions": bool(body.get("claim_missions", False)),
                "claim_giftbox": bool(body.get("claim_giftbox", False)),
                "check_balance": bool(body.get("check_balance", True)),
                "popup_codes": popup_codes,
            }
            with LOGIN_LOCK:
                db = _login_load_locked()
                if rerun_all:
                    target_ids = list(db.keys())
                    for lid in target_ids:
                        if isinstance(db.get(lid), dict):
                            db[lid]["status"] = "pending"
                            db[lid]["error"] = ""
                    _login_write_disk_locked(db)
                else:
                    # Run fresh pending accounts FIRST, retry previously failed error accounts AFTER
                    _pend = [lid for lid, r in db.items() if (r.get("status") or "pending") == "pending"]
                    _errs = [lid for lid, r in db.items() if (r.get("status") or "") == "error"]
                    target_ids = _pend + _errs
            if not target_ids:
                self._send(200, _json({"ok": True, "started": 0, "msg": "ไม่มีรายการที่ต้องรัน"})); return

            proxy_pool = runner.load_proxy_pool(_resolve_proxy_source()[0]) if (use_proxy_pool or _chan_proxy_has_content()) else []
            proxy_bal = _ProxyBalancer(proxy_pool, cooldown_sec=10.0) if proxy_pool else None

            _LOGIN_STOP_EV.clear()
            jid = _job_new("login_batch", {"count": len(target_ids), "workers": workers, "opts": opts})
            _ACTIVE_LOGIN_JID[0] = jid
            _job_log(jid, f"▶ เริ่ม Login เข้าเกม: {len(target_ids):,} ไอดี · {min(workers, len(target_ids))} workers · auto_revive={auto_revive} · proxy={len(proxy_pool)}")
            def _run_batch():
                import queue as _q
                q = _q.Queue()
                for lid in target_ids:
                    q.put(lid)
                done = {"n": 0, "ok": 0, "revived": 0, "fail": 0}
                lk = threading.Lock()
                def _w(wid: int):
                    if wid > 1:
                        time.sleep(min(3.0, 0.2 * (wid - 1)))
                    sticky_px = [None, 0]
                    try:
                        while not _LOGIN_STOP_EV.is_set():
                            try:
                                lid = q.get_nowait()
                            except Exception:
                                return
                            try:
                                rec = _login_run_one(lid, opts, proxy_bal=proxy_bal, jid=jid, stop_ev=_LOGIN_STOP_EV, wid=wid, sticky_px=sticky_px)
                                is_rev = bool(rec.get("revived"))
                                _job_wlog(jid, wid, ok_inc=1, hit_inc=(1 if is_rev else 0))
                                with lk:
                                    done["n"] += 1
                                    done["ok"] += 1
                                    if is_rev:
                                        done["revived"] += 1
                                rev_s = "♻ ชุบ+" if is_rev else "✓"
                                _job_log(jid, f"  {rev_s} [W{wid}] {rec.get('out_filename','?')} · rsn={rec.get('rsn','')} · Tk={rec.get('tickets','?')} Rb={rec.get('ruby','?')} ({rec.get('elapsed_ms',0)}ms)")
                            except Exception as exc:
                                _job_wlog(jid, wid, fail_inc=1)
                                with lk:
                                    done["n"] += 1
                                    done["fail"] += 1
                                _job_log(jid, f"  ✗ [W{wid}] {lid}: {str(exc)[:120]}")
                            with JOBS_LOCK:
                                j = JOBS.get(jid)
                                if j:
                                    j["progress"] = {"total": len(target_ids), "done": done["n"],
                                                     "hits": done["ok"], "revived": done["revived"], "misses": done["fail"]}
                    finally:
                        if proxy_bal and sticky_px[0] is not None:
                            proxy_bal.release(sticky_px[0])
                            sticky_px[0] = None
                ts = []
                for wi in range(1, min(workers, len(target_ids)) + 1):
                    t = threading.Thread(target=_w, args=(wi,), daemon=True)
                    t.start()
                    ts.append(t)
                for t in ts:
                    t.join()
                _login_db_flush()
                if _LOGIN_STOP_EV.is_set():
                    _job_log(jid, "⏹ หยุดงาน Login เข้าเกมแล้ว")
                else:
                    _job_log(jid, f"✅ เสร็จสิ้น: เข้าเกมสำเร็จ {done['ok']:,} (♻ ชุบ {done['revived']:,}) · ล้มเหลว {done['fail']:,}")
                if _ACTIVE_LOGIN_JID[0] == jid:
                    _ACTIVE_LOGIN_JID[0] = ""
                _job_done(jid, result=done)
            threading.Thread(target=_run_batch, daemon=True).start()
            self._send(202, _json({"ok": True, "job_id": jid, "started": len(target_ids),
                                   "proxy_count": len(proxy_pool)}))
            return

        if path == "/api/login_batch/stop":
            _LOGIN_STOP_EV.set()
            self._send(200, _json({"ok": True}))
            return

        if path == "/api/login_batch/delete":
            lid = str(body.get("id") or "").strip()
            db = _login_db_load()
            rec = db.pop(lid, None)
            if rec:
                for pkey in ("out_path", "xml_path"):
                    xp = rec.get(pkey, "")
                    if xp and (pkey == "out_path" or not rec.get("external")) and os.path.isfile(xp):
                        try:
                            os.remove(xp)
                        except Exception:
                            pass
                _login_db_save(db)
            self._send(200, _json({"ok": bool(rec)})); return

        if path == "/api/login_batch/clear":
            db = _login_db_load()
            n = 0
            for rec in db.values():
                for pkey in ("out_path", "xml_path"):
                    xp = rec.get(pkey, "")
                    if xp and (pkey == "out_path" or not rec.get("external")) and os.path.isfile(xp):
                        try:
                            os.remove(xp)
                            n += 1
                        except Exception:
                            pass
            _login_db_save({})
            self._send(200, _json({"ok": True, "removed": n})); return

        if path == "/api/team_show/stage":
            zip_b64 = str(body.get("zip_b64") or "").strip()
            if zip_b64:
                import base64 as _b64
                try:
                    raw = _b64.b64decode(zip_b64)
                    items = _login_extract_zip(raw)
                except Exception as exc:
                    self._send(200, _json({"ok": False, "err": f"แตกไฟล์ ZIP ไม่ได้: {str(exc)[:180]}"})); return
                added, failed = 0, []
                for fn, txt in items:
                    try:
                        _team_stage_xml(txt, fn)
                        added += 1
                    except Exception as exc:
                        failed.append({"filename": fn, "err": str(exc)[:120]})
                self._send(200, _json({"ok": True, "added": added, "failed": failed, "total_in_zip": len(items)}))
                return
            xml_text = str(body.get("xml") or "")
            filename = str(body.get("filename") or "upload.xml")
            try:
                rec = _team_stage_xml(xml_text, filename)
                self._send(200, _json({"ok": True, "added": 1, "rec": rec}))
            except Exception as exc:
                self._send(200, _json({"ok": False, "err": str(exc)[:240], "filename": filename}))
            return

        if path == "/api/team_show/run":
            mode = str(body.get("mode") or "set").strip().lower()
            if mode not in ("set", "remove", "keep_best_1", "clear_all"):
                mode = "set"
            raw_t = body.get("targets") or []
            if isinstance(raw_t, str):
                targets = [s.strip() for s in raw_t.split(",") if s.strip()][:5]
            elif isinstance(raw_t, list):
                targets = [str(s.strip()) for s in raw_t if str(s).strip()][:5]
            else:
                targets = []
            if not targets and mode in ("set", "remove"):
                self._send(200, _json({"ok": False, "err": "กรุณาเลือกตัวละครอย่างน้อย 1 ตัว (หรือเปลี่ยนโหมดเป็นล้างทีม)"})); return
            workers = max(1, min(128, int(body.get("workers") or 10)))
            use_proxy_pool = bool(body.get("use_proxy_pool", False))
            rerun_all = bool(body.get("rerun_all", False))
            db = _team_db_load()
            if rerun_all:
                target_ids = list(db.keys())
                for tid in target_ids:
                    _team_db_update(tid, {"status": "pending", "error": ""})
            else:
                target_ids = [tid for tid, r in db.items() if (r.get("status") or "pending") in ("pending", "error")]
            if not target_ids:
                self._send(200, _json({"ok": True, "started": 0, "msg": "ไม่มีรายการที่ต้องจัดทีม"})); return

            proxy_pool = runner.load_proxy_pool(_resolve_proxy_source()[0]) if (use_proxy_pool or _chan_proxy_has_content()) else []
            px_cur = [0]
            px_lock = threading.Lock()
            def _next_px():
                if not proxy_pool:
                    return None
                with px_lock:
                    p = proxy_pool[px_cur[0] % len(proxy_pool)]
                    px_cur[0] += 1
                    return p

            jid = _job_new("team_show", {"count": len(target_ids), "workers": workers, "targets": targets})
            def _run_team_batch():
                import queue as _q
                q = _q.Queue()
                for tid in target_ids:
                    q.put(tid)
                done = {"n": 0, "ok": 0, "skip": 0, "fail": 0}
                lk = threading.Lock()
                def _w():
                    while True:
                        try:
                            tid = q.get_nowait()
                        except Exception:
                            return
                        try:
                            rec = _team_run_one(tid, list(targets), proxy_fn=_next_px if proxy_pool else None, mode=mode)
                            st = rec.get("status")
                            with lk:
                                done["n"] += 1
                                if st == "done":
                                    done["ok"] += 1
                                else:
                                    done["skip"] += 1
                            _job_log(jid, f"  {'✓' if st=='done' else '⏭'} {rec.get('filename','?')} · placed={len(rec.get('placed') or [])}")
                        except Exception as exc:
                            with lk:
                                done["n"] += 1
                                done["fail"] += 1
                            _job_log(jid, f"  ✗ {tid}: {str(exc)[:120]}")
                        with JOBS_LOCK:
                            j = JOBS.get(jid)
                            if j:
                                j["progress"] = {"total": len(target_ids), "done": done["n"],
                                                 "hits": done["ok"], "misses": done["skip"] + done["fail"]}
                ts = []
                for _ in range(min(workers, len(target_ids))):
                    t = threading.Thread(target=_w, daemon=True)
                    t.start()
                    ts.append(t)
                for t in ts:
                    t.join()
                _job_done(jid, result=done)
            threading.Thread(target=_run_team_batch, daemon=True).start()
            self._send(202, _json({"ok": True, "job_id": jid, "started": len(target_ids),
                                   "proxy_count": len(proxy_pool)}))
            return

        if path == "/api/team_show/delete":
            tid = str(body.get("id") or "").strip()
            db = _team_db_load()
            rec = db.pop(tid, None)
            if rec:
                try:
                    if os.path.isfile(rec.get("xml_path", "")):
                        os.remove(rec["xml_path"])
                except Exception:
                    pass
                _team_db_save(db)
            self._send(200, _json({"ok": bool(rec)})); return

        if path == "/api/team_show/clear":
            db = _team_db_load()
            n = 0
            for rec in db.values():
                try:
                    if os.path.isfile(rec.get("xml_path", "")):
                        os.remove(rec["xml_path"])
                        n += 1
                except Exception:
                    pass
            _team_db_save({})
            self._send(200, _json({"ok": True, "removed": n})); return

        if path == "/api/xml_gacha/stage":
            zip_b64 = str(body.get("zip_b64") or "").strip()
            if zip_b64:
                import base64 as _b64
                try:
                    raw = _b64.b64decode(zip_b64)
                    items = _login_extract_zip(raw)
                except Exception as exc:
                    self._send(200, _json({"ok": False, "err": f"แตกไฟล์ ZIP ไม่ได้: {str(exc)[:180]}"})); return
                added, failed = 0, []
                for fn, txt in items:
                    try:
                        _xg_stage_xml(txt, fn)
                        added += 1
                    except Exception as exc:
                        failed.append({"filename": fn, "err": str(exc)[:120]})
                self._send(200, _json({"ok": True, "added": added, "failed": failed, "total_in_zip": len(items)}))
                return
            xml_text = str(body.get("xml") or "")
            filename = str(body.get("filename") or "upload.xml")
            try:
                rec = _xg_stage_xml(xml_text, filename)
                self._send(200, _json({"ok": True, "added": 1, "rec": rec}))
            except Exception as exc:
                self._send(200, _json({"ok": False, "err": str(exc)[:240], "filename": filename}))
            return

        if path == "/api/xml_gacha/run":
            group = str(body.get("group") or "").strip()
            gacha = str(body.get("gacha") or "").strip()
            index = int(body.get("index") or 1)
            pay_mode = str(body.get("pay") or "all").lower()
            if pay_mode not in ("ticket", "ruby", "all"):
                pay_mode = "all"
            raw_t = body.get("targets") or []
            if isinstance(raw_t, str):
                targets = [s.strip() for s in raw_t.split(",") if s.strip()]
            elif isinstance(raw_t, list):
                targets = [str(s).strip() for s in raw_t if str(s).strip()]
            else:
                targets = []
            presets = [t.strip() for t in str(body.get("presets") or "").split(",") if t.strip()]
            min_grade = int(body.get("min_grade") or 0)
            banners_raw = body.get("banners") or []
            banners_list = []
            for b in (banners_raw if isinstance(banners_raw, list) else []):
                if not isinstance(b, dict):
                    continue
                bg = str(b.get("group") or "").strip()
                bgc = str(b.get("gacha") or "").strip()
                if not (bg and bgc):
                    continue
                bt_raw = b.get("targets")
                if isinstance(bt_raw, list):
                    bt = [str(x).strip() for x in bt_raw if str(x).strip()] or targets
                else:
                    bt = [t.strip() for t in str(bt_raw or "").split(",") if t.strip()] or targets
                bp = str(b.get("pay") or pay_mode).lower()
                if bp not in ("ticket", "ruby", "all"):
                    bp = pay_mode
                banners_list.append({
                    "group": bg, "gacha": bgc,
                    "index": int(b.get("index") or 1),
                    "targets": bt, "pay": bp,
                    **({"star": bool(b["star"])} if "star" in b else {}),
                })
            if not banners_list and group and gacha:
                banners_list.append({"group": group, "gacha": gacha, "index": index,
                                     "targets": targets, "pay": pay_mode})
            if not banners_list:
                self._send(200, _json({"ok": False, "err": "กรุณาเลือกตู้อย่างน้อย 1 ตู้ก่อนเริ่มสุ่ม"})); return
            has_banner_tgt = any(b["targets"] for b in banners_list)
            if not (targets or presets or min_grade or has_banner_tgt):
                self._send(200, _json({"ok": False, "err": "กรุณาเลือกเป้าหมาย (targets / presets / min_grade) อย่างน้อย 1 อย่าง"})); return

            workers = max(1, min(10000, int(body.get("workers") or 10)))
            use_proxy_pool = bool(body.get("use_proxy_pool", False))
            rerun_all = bool(body.get("rerun_all", False))
            _pg = body.get("per_guest")
            per_guest = int(_pg) if _pg is not None else 0
            keep_rolling = bool(body.get("keep_rolling", False))
            claim_first = bool(body.get("claim_first", False))
            keep_miss = bool(body.get("keep_miss", True))
            auto_event_banner = bool(body.get("auto_event_banner", False))

            db = _xg_db_load()
            if rerun_all:
                target_ids = list(db.keys())
                for xid in target_ids:
                    _xg_db_update(xid, {"status": "pending", "error": ""})
            else:
                target_ids = [xid for xid, r in db.items() if (r.get("status") or "pending") in ("pending", "error")]
            if not target_ids:
                self._send(200, _json({"ok": True, "started": 0, "msg": "ไม่มีรายการที่ต้องสุ่ม"})); return

            opts = {
                "banners": banners_list,
                "targets": targets,
                "presets": presets,
                "min_grade": min_grade,
                "pay": pay_mode,
                "per_guest": per_guest,
                "keep_rolling": keep_rolling,
                "claim_first": claim_first,
                "keep_miss": keep_miss,
                "auto_event_banner": auto_event_banner,
            }
            proxy_pool = runner.load_proxy_pool(_resolve_proxy_source()[0]) if (use_proxy_pool or _chan_proxy_has_content()) else []
            proxy_bal = _ProxyBalancer(proxy_pool, cooldown_sec=10.0) if proxy_pool else None

            _XG_STOP_EV.clear()
            jid = _job_new("xml_gacha", {"count": len(target_ids), "workers": workers, "pay": pay_mode})
            _ACTIVE_XG_JID[0] = jid
            _job_log(jid, f"▶ เริ่มสุ่มจาก XML: {len(target_ids):,} ไอดี · {min(workers, len(target_ids))} workers · pay={pay_mode} · proxy={len(proxy_pool)}")
            def _run_xg_batch():
                import queue as _q
                q = _q.Queue()
                for xid in target_ids:
                    q.put(xid)
                done = {"n": 0, "hit": 0, "miss": 0, "fail": 0}
                lk = threading.Lock()
                def _w(wid: int):
                    while not _XG_STOP_EV.is_set():
                        try:
                            xid = q.get_nowait()
                        except Exception:
                            return
                        try:
                            rec = _xg_run_one(xid, opts, proxy_bal=proxy_bal, jid=jid, stop_ev=_XG_STOP_EV, wid=wid)
                            is_h = bool(rec.get("hit"))
                            is_e = (rec.get("status") == "error")
                            _job_wlog(jid, wid, ok_inc=(0 if is_e else 1), fail_inc=(1 if is_e else 0), hit_inc=(1 if is_h else 0))
                            with lk:
                                done["n"] += 1
                                if is_h:
                                    done["hit"] += 1
                                elif is_e:
                                    done["fail"] += 1
                                else:
                                    done["miss"] += 1
                            if is_e:
                                _job_log(jid, f"  ✗ [W{wid}] {rec.get('out_filename','?')}: {(rec.get('error') or 'error')[:120]}")
                            elif is_h:
                                hnames = ",".join(str(m.get("name") or m.get("code") or "") for m in (rec.get("matched") or [])[:3])
                                _job_log(jid, f"  ★ [W{wid}] HIT {rec.get('out_filename','?')} | r={rec.get('rounds',0)} | {hnames}")
                            else:
                                _job_log(jid, f"  · [W{wid}] miss {rec.get('out_filename','?')} | r={rec.get('rounds',0)} | 💎{rec.get('pre_ruby')}->{rec.get('ruby')} 🎫{rec.get('pre_tickets')}->{rec.get('tickets')}")
                        except Exception as exc:
                            _job_wlog(jid, wid, line=f"FAIL {xid[-12:]}: {str(exc)[:30]}", fail_inc=1)
                            with lk:
                                done["n"] += 1
                                done["fail"] += 1
                            _job_log(jid, f"  ✗ [W{wid}] {xid}: {str(exc)[:120]}")
                        with JOBS_LOCK:
                            j = JOBS.get(jid)
                            if j:
                                j["progress"] = {"total": len(target_ids), "done": done["n"],
                                                 "hits": done["hit"], "misses": done["miss"] + done["fail"]}
                ts = []
                for wi in range(1, min(workers, len(target_ids)) + 1):
                    t = threading.Thread(target=_w, args=(wi,), daemon=True)
                    t.start()
                    ts.append(t)
                for t in ts:
                    t.join()
                _xg_db_flush()
                if _XG_STOP_EV.is_set():
                    _job_log(jid, "⏹ หยุดงานสุ่มจาก XML แล้ว")
                else:
                    _job_log(jid, f"✅ จบงานสุ่มจาก XML: HIT {done['hit']} · NORANDOM {done['miss']} · ล้มเหลว {done['fail']}")
                if _ACTIVE_XG_JID[0] == jid:
                    _ACTIVE_XG_JID[0] = ""
                _job_done(jid, result=done)
            threading.Thread(target=_run_xg_batch, daemon=True).start()
            self._send(202, _json({"ok": True, "job_id": jid, "started": len(target_ids),
                                   "proxy_count": len(proxy_pool)}))
            return

        if path == "/api/xml_gacha/stop":
            _XG_STOP_EV.set()
            self._send(200, _json({"ok": True}))
            return

        if path == "/api/xml_gacha/delete":
            xid = str(body.get("id") or "").strip()
            db = _xg_db_load()
            rec = db.pop(xid, None)
            if rec:
                rm_paths = [rec.get("out_path", "")]
                if not rec.get("external"):
                    rm_paths.append(rec.get("xml_path", ""))
                for p in rm_paths:
                    if p and os.path.isfile(p):
                        try:
                            os.remove(p)
                        except OSError:
                            pass
                _xg_db_save(db)
            self._send(200, _json({"ok": bool(rec)})); return

        if path == "/api/xml_gacha/clear":
            db = _xg_db_load()
            n = 0
            for rec in db.values():
                rm_paths = [rec.get("out_path", "")]
                if not rec.get("external"):
                    rm_paths.append(rec.get("xml_path", ""))
                for p in rm_paths:
                    if p and os.path.isfile(p):
                        try:
                            os.remove(p)
                            n += 1
                        except OSError:
                            pass
            _xg_db_save({})
            self._send(200, _json({"ok": True, "removed": n})); return

        if path == "/api/browse_folder":
            init_d = str(body.get("initial") or "").strip().strip('"')
            try:
                chosen = _pick_folder_dialog(init_d)
                if chosen:
                    self._send(200, _json({"ok": True, "path": chosen}))
                else:
                    self._send(200, _json({"ok": False, "cancelled": True}))
            except Exception as exc:
                self._send(200, _json({"ok": False, "err": str(exc)[:240]}))
            return

        if path == "/api/pvp/stage":
            zip_b64 = body.get("zip_b64")
            if zip_b64:
                import base64 as _b64
                try:
                    raw = _b64.b64decode(zip_b64)
                    items = _login_extract_zip(raw)
                except Exception as exc:
                    self._send(200, _json({"ok": False, "err": f"แตกไฟล์ ZIP ไม่ได้: {exc}"})); return
                added, failed = 0, []
                for fn, txt in items:
                    try:
                        _pvp_stage_xml(txt, fn); added += 1
                    except Exception as exc:
                        failed.append({"filename": fn, "err": str(exc)[:180]})
                self._send(200, _json({"ok": True, "added": added, "failed": failed}))
                return
            xml_text = str(body.get("xml") or "")
            filename = str(body.get("filename") or "upload.xml")
            try:
                rec = _pvp_stage_xml(xml_text, filename)
                self._send(200, _json({"ok": True, "added": 1, "rec": rec}))
            except Exception as exc:
                self._send(200, _json({"ok": False, "err": str(exc)[:240], "filename": filename}))
            return

        if path == "/api/pvp/stop":
            _PVP_STOP_EV.set()
            _pvp_log("⏹ รับคำสั่งหยุด — รอไอดีปัจจุบันจบแล้วจะบันทึก")
            self._send(200, _json({"ok": True})); return

        if path == "/api/pvp/delete":
            pid = str(body.get("id") or "").strip()
            db = _pvp_db_load()
            rec = db.pop(pid, None)
            if rec:
                xp = rec.get("xml_path") or ""
                if xp and os.path.isfile(xp):
                    try: os.remove(xp)
                    except OSError: pass
                _pvp_db_save(db)
            self._send(200, _json({"ok": bool(rec)})); return

        if path == "/api/pvp/clear":
            _PVP_STOP_EV.set()
            db = _pvp_db_load()
            n = 0
            for rec in db.values():
                xp = rec.get("xml_path") or ""
                if xp and os.path.isfile(xp):
                    try: os.remove(xp); n += 1
                    except OSError: pass
            _pvp_db_save({})
            with _PVP_LOG_LOCK:
                _PVP_LOGS.clear()
            self._send(200, _json({"ok": True, "removed": n})); return

        if path == "/api/revive/stage":
            zip_b64 = body.get("zip_b64")
            if zip_b64:
                import base64 as _b64
                try:
                    items = _login_extract_zip(_b64.b64decode(zip_b64))
                except Exception as exc:
                    self._send(200, _json({"ok": False, "err": f"แตกไฟล์ ZIP ไม่ได้: {exc}"})); return
                added, failed = 0, []
                for fn, txt in items:
                    try:
                        _rv_stage_xml(txt, fn); added += 1
                    except Exception as exc:
                        failed.append({"filename": fn, "err": str(exc)[:180]})
                self._send(200, _json({"ok": True, "added": added, "failed": failed}))
                return
            xml_text = str(body.get("xml") or "")
            filename = str(body.get("filename") or "upload.xml")
            try:
                rec = _rv_stage_xml(xml_text, filename)
                self._send(200, _json({"ok": True, "added": 1, "rec": rec}))
            except Exception as exc:
                self._send(200, _json({"ok": False, "err": str(exc)[:240], "filename": filename}))
            return

        if path == "/api/revive/delete":
            rid = str(body.get("id") or "").strip()
            db = _rv_db_load()
            rec = db.pop(rid, None)
            if rec:
                xp = rec.get("xml_path") or ""
                if xp and os.path.isfile(xp):
                    try: os.remove(xp)
                    except OSError: pass
                _rv_db_save(db)
            self._send(200, _json({"ok": bool(rec)})); return

        if path == "/api/revive/clear":
            db = _rv_db_load()
            n = 0
            for rec in db.values():
                xp = rec.get("xml_path") or ""
                if xp and os.path.isfile(xp):
                    try: os.remove(xp); n += 1
                    except OSError: pass
            _rv_db_save({})
            with _REVIVE_LOG_LOCK:
                _REVIVE_LOGS.clear()
            self._send(200, _json({"ok": True, "removed": n})); return

        if path in ("/api/pvp/revive", "/api/farm/revive", "/api/frog_sell/revive", "/api/revive/run"):
            kind = (
                "revive" if path == "/api/revive/run"
                else ("pvp" if path == "/api/pvp/revive"
                      else ("frog_sell" if path == "/api/frog_sell/revive" else "farm"))
            )
            if kind == "revive" and _REVIVE_ACTIVE[0]:
                self._send(200, _json({"ok": False, "err": "กำลังชุบ .xml อยู่แล้ว"})); return
            if kind == "pvp" and _PVP_ACTIVE[0]:
                self._send(200, _json({"ok": False, "err": "กำลังรัน PvP อยู่ — กดหยุดก่อนชุบ XML"})); return
            if kind == "frog_sell" and _FROG_ACTIVE[0]:
                self._send(200, _json({"ok": False, "err": "กำลังขายกบอยู่ — กดหยุดก่อนชุบ XML"})); return
            if kind == "farm" and _FARM_ACTIVE[0]:
                self._send(200, _json({"ok": False, "err": "กำลังรันไก่บี้อยู่ — กดหยุดก่อนชุบ XML"})); return
            workers = max(1, min(64, int(body.get("workers") or 10)))
            use_proxy_pool = bool(body.get("use_proxy_pool", True))
            revive_all = bool(body.get("all", False))
            load_fn = (
                _rv_db_load if kind == "revive"
                else (_pvp_db_load if kind == "pvp"
                      else (_fs_db_load if kind == "frog_sell" else _farm_db_load))
            )
            upd_fn = (
                _rv_db_update if kind == "revive"
                else (_pvp_db_update if kind == "pvp"
                      else (_fs_db_update if kind == "frog_sell" else _farm_db_update))
            )
            log_fn = (
                _rv_log if kind == "revive"
                else (_pvp_log if kind == "pvp"
                      else (_fs_log if kind == "frog_sell" else _farm_log))
            )
            db_lock = (
                REVIVE_LOCK if kind == "revive"
                else (PVP_LOCK if kind == "pvp"
                      else (FROG_LOCK if kind == "frog_sell" else FARM_LOCK))
            )
            active_flag = (
                _REVIVE_ACTIVE if kind == "revive"
                else (_PVP_ACTIVE if kind == "pvp"
                      else (_FROG_ACTIVE if kind == "frog_sell" else _FARM_ACTIVE))
            )
            db = load_fn()
            if revive_all:
                target_ids = list(db.keys())
            else:
                target_ids = [pid for pid, r in db.items()
                              if (r.get("status") or "pending") in ("error", "stopped", "pending", "partial")]
            if not target_ids:
                target_ids = list(db.keys())
            if not target_ids:
                self._send(200, _json({"ok": True, "started": 0, "msg": "ไม่มีไฟล์ .xml ในคิว"})); return

            active_flag[0] = True
            proxy_pool = runner.load_proxy_pool(_resolve_proxy_source()[0]) if (use_proxy_pool or _chan_proxy_has_content()) else []
            proxy_bal = _ProxyBalancer(proxy_pool, cooldown_sec=10.0, mint_per_gateway=max(10, workers)) if proxy_pool else None
            jid = _job_new(f"{kind}_revive", {"count": len(target_ids), "workers": workers})
            px_txt = f" · Proxy Pool {len(proxy_pool)} IP" if proxy_pool else ""
            log_fn(f"🩺 เริ่มชุบ .xml ผ่าน Trident {len(target_ids)} ไฟล์ · {workers} workers{px_txt}")

            def _run_revive_batch():
                import queue as _q
                from lgrgs_api.client.api import LgrgsApi, ApiError
                qu = _q.Queue()
                for xid in target_ids:
                    qu.put(xid)
                done = {"n": 0, "ok": 0, "fail": 0}
                lk = threading.Lock()

                def _rw():
                    while True:
                        try:
                            xid = qu.get_nowait()
                        except Exception:
                            return
                        rec = load_fn().get(xid)
                        if not rec:
                            continue
                        xp = rec.get("xml_path") or ""
                        tag = (rec.get("rsn") or rec.get("filename") or xid)[:22]
                        px = proxy_bal.acquire() if proxy_bal is not None else None
                        try:
                            if not os.path.isfile(xp):
                                raise FileNotFoundError("ไม่พบไฟล์ XML ต้นฉบับ")
                            with open(xp, "r", encoding="utf-8", errors="replace") as fh:
                                parsed = _parse_pref_xml(fh.read())
                            if not parsed:
                                raise ValueError("อ่าน UDID/LF_AC จาก XML ไม่ได้")
                            udid = parsed["udid"]
                            orig_lf = parsed["LF_AC"]
                            nation = parsed.get("nation") or "TH"
                            new_lf = ""
                            last_err = None
                            max_try = max(3, min(8, len(proxy_pool) + 2)) if proxy_pool else 2
                            api = None
                            home = None
                            for _att in range(max_try):
                                try:
                                    api = LgrgsApi(proxy=px, timeout=(12.0 if proxy_pool else 20.0), retries=0 if proxy_pool else 1)
                                    home, new_lf = _login_or_revive_xml(
                                        api, udid, orig_lf, nation=nation, proxy=px, xml_path=xp, lock=db_lock
                                    )
                                    if proxy_bal is not None and px:
                                        proxy_bal.report_ok(px)
                                    break
                                except Exception as ex:
                                    last_err = ex
                                    if proxy_bal is not None and _att < max_try - 1 and (_is_ipban(ex) or _is_transient(ex)):
                                        px = proxy_bal.swap(px, failed=True)
                                        continue
                                    raise
                            if api is None or not new_lf:
                                raise RuntimeError(str(last_err or "revive failed"))
                            pl = (home or {}).get("player") or {}
                            rsn = str(pl.get("rsn") or rec.get("rsn") or "")
                            lv = int(pl.get("level") or rec.get("level") or 0)
                            rb = _extract_ruby_balance(home or {})
                            help_dest = ""
                            try:
                                with db_lock:
                                    help_dest = _save_help_xml_copy(xp, rec.get("filename") or "", udid, xid=xid)
                            except Exception:
                                help_dest = ""
                            patch = {"status": ("done" if kind == "revive" else "pending"), "error": "", "rsn": rsn, "level": lv}
                            if help_dest:
                                patch["help_xml_path"] = help_dest
                                patch["help_filename"] = os.path.basename(help_dest)
                            if kind == "pvp":
                                patch["ruby_start"] = rb
                                patch["ruby_end"] = rb
                                patch["feather_end"] = runner._extract_feather_count(home or {})
                                try:
                                    pm = api.pvp_main()
                                    ppi = (pm or {}).get("playerPvPInfo") or {}
                                    if isinstance(ppi, dict):
                                        if ppi.get("trophy") is not None:
                                            patch["trophy_start"] = int(ppi["trophy"])
                                            patch["trophy_end"] = int(ppi["trophy"])
                                        if ppi.get("pvpLeaguePhase"):
                                            patch["pvp_league_start"] = str(ppi["pvpLeaguePhase"])
                                            patch["pvp_league"] = str(ppi["pvpLeaguePhase"])
                                    rk = ((pm or {}).get("league") or {}).get("myRanking") or {}
                                    if isinstance(rk, dict) and rk.get("rank") is not None:
                                        patch["rank_pos"] = int(rk["rank"])
                                except Exception:
                                    pass
                            else:
                                patch["ruby"] = rb
                            upd_fn(xid, patch, flush=True)
                            with lk:
                                done["n"] += 1
                                done["ok"] += 1
                            help_note = f" → help-xml/{os.path.basename(help_dest)}" if help_dest else ""
                            log_fn(f"🩺 [{tag}] ชุบสำเร็จ! · {rsn} LV{lv} · 💎 {rb} Rb{help_note}")
                        except Exception as ex:
                            em = str(ex)[:200]
                            upd_fn(xid, {"status": "error", "error": em}, flush=True)
                            with lk:
                                done["n"] += 1
                                done["fail"] += 1
                            log_fn(f"❌ [{tag}] ชุบไม่สำเร็จ: {em[:120]}")
                        finally:
                            if proxy_bal is not None and px:
                                proxy_bal.release(px)
                        with JOBS_LOCK:
                            j = JOBS.get(jid)
                            if j:
                                j["progress"] = {"total": len(target_ids), "done": done["n"],
                                                 "hits": done["ok"], "misses": done["fail"]}
                try:
                    ts = []
                    for _ in range(min(workers, len(target_ids))):
                        t = threading.Thread(target=_rw, daemon=True)
                        t.start()
                        ts.append(t)
                    for t in ts:
                        t.join()
                    log_fn(f"🏁 ชุบ .xml เสร็จ: สำเร็จ {done['ok']} · ไม่ผ่าน {done['fail']}")
                    _job_done(jid, result=done)
                finally:
                    active_flag[0] = False

            threading.Thread(target=_run_revive_batch, daemon=True).start()
            self._send(202, _json({"ok": True, "job_id": jid, "started": len(target_ids),
                                   "proxy_count": len(proxy_pool)}))
            return

        if path == "/api/pvp/run":
            if _PVP_ACTIVE[0]:
                self._send(200, _json({"ok": False, "err": "กำลังรัน PvP อยู่แล้ว — รอให้จบหรือกดหยุดก่อน"})); return
            workers = max(1, min(128, int(body.get("workers") or 10)))
            use_proxy_pool = bool(body.get("use_proxy_pool", False))
            rerun_all = bool(body.get("rerun_all", False))
            _raw_mb = body.get("max_battles")
            _raw_ms = body.get("max_swaps")
            opts = {
                "max_battles": max(0, min(5000, int(_raw_mb) if _raw_mb is not None else 0)),
                "max_swaps":   max(0, min(1000, int(_raw_ms) if _raw_ms is not None else 0)),
                "stop_ruby":   max(0, int(body.get("stop_ruby") or 0)),
                "wait_sec":    max(0, min(10, int(body.get("wait_sec") or 0))),
                "custom_name": str(body.get("custom_name") or "").strip(),
            }
            db = _pvp_db_load()
            if rerun_all:
                target_ids = list(db.keys())
                for pid in target_ids:
                    _pvp_db_update(pid, {"status": "pending", "error": ""})
            else:
                target_ids = [pid for pid, r in db.items()
                              if (r.get("status") or "pending") in ("pending", "error", "stopped", "running")]
            if not target_ids:
                self._send(200, _json({"ok": True, "started": 0, "msg": "ไม่มีไอดีที่ต้องรัน"})); return

            _PVP_STOP_EV.clear()
            _PVP_ACTIVE[0] = True
            proxy_pool = runner.load_proxy_pool(_resolve_proxy_source()[0]) if (use_proxy_pool or _chan_proxy_has_content()) else []
            proxy_bal = _ProxyBalancer(proxy_pool, cooldown_sec=10.0, mint_per_gateway=max(10, workers)) if proxy_pool else None
            _ACTIVE_PVP_BALANCER[0] = proxy_bal

            jid = _job_new("pvp_grind", {"count": len(target_ids), "workers": workers,
                                          "max_battles": opts["max_battles"],
                                          "max_swaps": opts["max_swaps"]})
            px_txt = f" · Proxy Pool {len(proxy_pool)} IP" if proxy_pool else ""
            nm_txt = f" · ตั้งชื่อ='{opts['custom_name']}'" if opts.get("custom_name") else ""
            lim_b = opts['max_battles'] or "∞"
            lim_s = opts['max_swaps'] or "∞"
            _pvp_log(f"🚀 เริ่มเรื้อน PvP {len(target_ids)} ไอดี · {workers} workers{px_txt}"
                     f" · แลกขน≤{lim_s} · ตี≤{lim_b} · เหลือรูบี้={opts['stop_ruby']}{nm_txt}")
            def _run_pvp_batch():
                import queue as _q
                qu = _q.Queue()
                for idx, pid in enumerate(target_ids, 1): qu.put((idx, pid))
                done = {"n": 0, "ok": 0, "part": 0, "fail": 0}
                lk = threading.Lock()
                def _w():
                    while not _PVP_STOP_EV.is_set():
                        try: idx, pid = qu.get_nowait()
                        except Exception: return
                        try:
                            rec = _pvp_run_one(pid, {**opts, "_seq": idx},
                                               proxy_bal=proxy_bal,
                                               stop_ev=_PVP_STOP_EV)
                            st = rec.get("status")
                            with lk:
                                done["n"] += 1
                                if st == "done": done["ok"] += 1
                                else: done["part"] += 1
                            _job_log(jid, f"  {'✔' if st=='done' else '⏸'} {rec.get('filename','?')} "
                                          f"· trophy {rec.get('trophy_start',0)}→{rec.get('trophy_end',0)} "
                                          f"· battles={rec.get('battles_run',0)} "
                                          f"· swaps={rec.get('swaps_done',0)} "
                                          f"· Rb {rec.get('ruby_start',0)}→{rec.get('ruby_end',0)}")
                        except Exception as exc:
                            with lk:
                                done["n"] += 1; done["fail"] += 1
                            _job_log(jid, f"  ✗ {pid}: {str(exc)[:160]}")
                        with JOBS_LOCK:
                            j = JOBS.get(jid)
                            if j:
                                j["progress"] = {"total": len(target_ids), "done": done["n"],
                                                 "hits": done["ok"], "misses": done["fail"] + done["part"]}
                try:
                    ts = []
                    for _ in range(min(workers, len(target_ids))):
                        t = threading.Thread(target=_w, daemon=True); t.start(); ts.append(t)
                    for t in ts: t.join()
                    _pvp_log(f"🏁 จบงาน PvP: ครบ {done['ok']} · หยุด/ค้าง {done['part']} · พลาด {done['fail']}")
                    _job_done(jid, result=done)
                finally:
                    with PVP_LOCK:
                        _pvp_write_disk_locked(_pvp_load_locked())
                    _ACTIVE_PVP_BALANCER[0] = None
                    _PVP_ACTIVE[0] = False
            threading.Thread(target=_run_pvp_batch, daemon=True).start()
            self._send(202, _json({"ok": True, "job_id": jid, "started": len(target_ids),
                                   "proxy_count": len(proxy_pool)}))
            return

        if path == "/api/frog_sell/stage":
            zip_b64 = body.get("zip_b64")
            if zip_b64:
                try:
                    raw = base64.b64decode(zip_b64)
                    items = _login_extract_zip(raw)
                except Exception as exc:
                    self._send(200, _json({"ok": False, "err": f"อ่านไฟล์ ZIP ไม่ได้: {exc}"})); return
                added, failed = [], []
                for fn, txt in items:
                    try:
                        added.append(_fs_stage_xml(txt, fn))
                    except Exception as exc:
                        failed.append({"filename": fn, "err": str(exc)[:180]})
                self._send(200, _json({"ok": True, "added": len(added), "failed": failed}))
                return
            xml_text = str(body.get("xml") or "")
            filename = str(body.get("filename") or "upload.xml")
            try:
                rec = _fs_stage_xml(xml_text, filename)
                self._send(200, _json({"ok": True, "added": 1, "rec": rec}))
            except Exception as exc:
                self._send(200, _json({"ok": False, "err": str(exc)[:240], "filename": filename}))
            return

        if path == "/api/frog_sell/stop":
            _FROG_STOP_EV.set()
            _fs_log("⏹ รับคำสั่งหยุด — รอไอดีปัจจุบันจบแล้วจะบันทึกทันที")
            self._send(200, _json({"ok": True}))
            return

        if path == "/api/frog_sell/run":
            if _FROG_ACTIVE[0]:
                self._send(200, _json({"ok": False, "err": "กำลังขายกบอยู่แล้ว — รอให้จบหรือกดหยุดก่อน"})); return
            workers = max(1, min(1000, int(body.get("workers") or 10)))
            use_proxy_pool = bool(body.get("use_proxy_pool", False))
            rerun_all = bool(body.get("rerun_all", False))
            raw_grades = body.get("grades")
            grades = [int(g) for g in raw_grades if 1 <= int(g) <= 9] if isinstance(raw_grades, list) else [1, 2, 3, 4, 5, 6, 7]
            raw_kinds = body.get("kinds")
            kinds = [str(k).lower().strip() for k in raw_kinds if str(k).strip()] if isinstance(raw_kinds, list) else ["dr", "super", "ranger"]
            if not grades:
                self._send(200, _json({"ok": False, "err": "กรุณาเลือกอย่างน้อย 1 ดาวกบที่ต้องการขาย"})); return
            if not kinds:
                self._send(200, _json({"ok": False, "err": "กรุณาเลือกอย่างน้อย 1 ประเภทกบที่ต้องการขาย"})); return
            opts = {
                "grades": grades,
                "kinds": kinds,
                "auto_revive": bool(body.get("auto_revive", True)),
                "auto_giftbox": bool(body.get("auto_giftbox", False)),
                "rename_xml": bool(body.get("rename_xml", True)),
                "flush": False,
            }
            db = _fs_db_load()
            if rerun_all:
                target_ids = list(db.keys())
                for fid in target_ids:
                    _fs_db_update(fid, {"status": "pending", "error": ""})
            else:
                target_ids = [
                    fid for fid, r in db.items()
                    if (r.get("status") or "pending") in ("pending", "error", "stopped", "running")
                ]
            if not target_ids:
                self._send(200, _json({"ok": True, "started": 0, "msg": "ไม่มีรายการที่ต้องขายกบ"})); return

            _FROG_STOP_EV.clear()
            _FROG_ACTIVE[0] = True
            proxy_pool = runner.load_proxy_pool(_resolve_proxy_source()[0]) if (use_proxy_pool or _chan_proxy_has_content()) else []
            proxy_bal = _ProxyBalancer(proxy_pool, cooldown_sec=10.0, mint_per_gateway=max(10, workers)) if proxy_pool else None
            _ACTIVE_FROG_BALANCER[0] = proxy_bal

            jid = _job_new("frog_sell", {"count": len(target_ids), "workers": workers, "grades": grades, "kinds": kinds})
            px_txt = f" · Proxy Pool {len(proxy_pool)} IP" if proxy_pool else ""
            g_lbl = ",".join(f"{g}★" for g in sorted(grades))
            _fs_log(f"🐸 เริ่มขายกบ {len(target_ids)} ไอดี · ดาว [{g_lbl}] · ประเภท [{','.join(kinds)}] · {workers}w{px_txt}")

            def _run_frog_batch():
                import queue as _q
                qu = _q.Queue()
                for fid in target_ids:
                    qu.put(fid)
                done = {"n": 0, "ok": 0, "fail": 0, "sold": 0, "coins": 0}
                lk = threading.Lock()

                def _w():
                    while not _FROG_STOP_EV.is_set():
                        try:
                            fid = qu.get_nowait()
                        except Exception:
                            return
                        try:
                            rec = _fs_run_one(fid, opts, proxy_bal=proxy_bal, stop_ev=_FROG_STOP_EV)
                            with lk:
                                done["n"] += 1
                                done["ok"] += 1
                                done["sold"] += int(rec.get("sold_count") or 0)
                                done["coins"] += int(rec.get("coin_gained") or 0)
                            _job_log(jid, f"  ✔ {rec.get('out_filename','?')} · sold={rec.get('sold_count',0)} · +{rec.get('coin_gained',0):,} Coin")
                        except Exception as exc:
                            with lk:
                                done["n"] += 1
                                done["fail"] += 1
                            _job_log(jid, f"  ✗ {fid}: {str(exc)[:120]}")
                        with JOBS_LOCK:
                            j = JOBS.get(jid)
                            if j:
                                j["progress"] = {"total": len(target_ids), "done": done["n"],
                                                 "hits": done["ok"], "misses": done["fail"]}

                try:
                    ts = []
                    for _ in range(min(workers, len(target_ids))):
                        t = threading.Thread(target=_w, daemon=True)
                        t.start()
                        ts.append(t)
                    for t in ts:
                        t.join()
                    _fs_log(f"🏁 จบงานขายกบ: สำเร็จ {done['ok']} · ขายรวม {done['sold']:,} ตัว · ได้เหรียญ +{done['coins']:,} · พลาด {done['fail']}")
                    _job_done(jid, result=done)
                finally:
                    with FROG_LOCK:
                        _fs_write_disk_locked(_fs_load_locked())
                    _ACTIVE_FROG_BALANCER[0] = None
                    _FROG_ACTIVE[0] = False

            threading.Thread(target=_run_frog_batch, daemon=True).start()
            self._send(202, _json({"ok": True, "job_id": jid, "started": len(target_ids),
                                   "proxy_count": len(proxy_pool)}))
            return

        if path == "/api/frog_sell/delete":
            fid = str(body.get("id") or "").strip()
            db = _fs_db_load()
            rec = db.pop(fid, None)
            if rec:
                xp = rec.get("xml_path") or ""
                if xp and os.path.isfile(xp):
                    try:
                        os.remove(xp)
                    except OSError:
                        pass
                _fs_db_save(db)
            self._send(200, _json({"ok": bool(rec)})); return

        if path == "/api/frog_sell/clear":
            _FROG_STOP_EV.set()
            db = _fs_db_load()
            n = 0
            for rec in db.values():
                xp = rec.get("xml_path") or ""
                if xp and os.path.isfile(xp):
                    try:
                        os.remove(xp)
                        n += 1
                    except OSError:
                        pass
            _fs_db_save({})
            with _FROG_LOG_LOCK:
                _FROG_LOGS.clear()
            self._send(200, _json({"ok": True, "removed": n})); return

        if path == "/api/farm/stage":
            zip_b64 = body.get("zip_b64")
            if zip_b64:
                try:
                    raw = base64.b64decode(zip_b64)
                    items = _login_extract_zip(raw)
                except Exception as exc:
                    self._send(200, _json({"ok": False, "err": f"อ่านไฟล์ ZIP ไม่ได้: {exc}"})); return
                added, failed = [], []
                for fn, txt in items:
                    try:
                        added.append(_farm_stage_xml(txt, fn))
                    except Exception as exc:
                        failed.append({"filename": fn, "err": str(exc)[:180]})
                self._send(200, _json({"ok": True, "added": len(added), "failed": failed}))
                return
            xml_text = str(body.get("xml") or "")
            filename = str(body.get("filename") or "upload.xml")
            try:
                rec = _farm_stage_xml(xml_text, filename)
                self._send(200, _json({"ok": True, "added": 1, "rec": rec}))
            except Exception as exc:
                self._send(200, _json({"ok": False, "err": str(exc)[:240], "filename": filename}))
            return

        if path == "/api/farm/stop":
            _FARM_STOP_EV.set()
            _farm_log("⏹ รับคำสั่งหยุด — รอด่านปัจจุบันจบแล้วจะบันทึกทันที")
            self._send(200, _json({"ok": True}))
            return

        if path == "/api/farm/run":
            if _FARM_ACTIVE[0]:
                self._send(200, _json({"ok": False, "err": "กำลังรันไก่บี้อยู่แล้ว — รอให้จบหรือกดหยุดก่อน"})); return
            workers = max(1, min(128, int(body.get("workers") or 5)))
            use_proxy_pool = bool(body.get("use_proxy_pool", False))
            rerun_all = bool(body.get("rerun_all", False))
            start_stage = max(1, min(999, int(body.get("start_stage") or 1)))
            raw_end = int(body.get("end_stage") if body.get("end_stage") is not None else 150)
            end_stage = 999 if raw_end <= 0 else max(start_stage, min(999, raw_end))
            opts = {
                "start_stage": start_stage,
                "end_stage": end_stage,
                "repeat_max_stage": bool(body.get("repeat_max_stage", False)),
                "skip_cleared": bool(body.get("skip_cleared", True)),
                "fill_team5": bool(body.get("fill_team5", True)),
                "team_mode": str(body.get("team_mode") or "high_first"),
                "do_special_quest": bool(body.get("do_special_quest", True)),
                "upgrade_mineral": bool(body.get("upgrade_mineral", True)),
                "buy_exp_boost": bool(body.get("buy_exp_boost", False)),
                "max_level": max(0, min(999, int(body.get("max_level") or 0))),
                "auto_giftbox": bool(body.get("auto_giftbox", True)),
                "rename_xml": bool(body.get("rename_xml", True)),
                "wait_sec": max(0, min(10, int(body.get("wait_sec") or 0))),
                "custom_name": str(body.get("custom_name") or "").strip(),
            }
            db = _farm_db_load()
            if rerun_all:
                target_ids = list(db.keys())
                for fid in target_ids:
                    _farm_db_update(fid, {"status": "pending", "error": ""})
            else:
                # Since _FARM_ACTIVE[0] is False, any leftover "running" rows came from an
                # interrupted server restart and should resume cleanly from their last cleared stage.
                target_ids = [
                    fid for fid, r in db.items()
                    if (r.get("status") or "pending") in ("pending", "error", "stopped", "partial", "running")
                ]
            if not target_ids:
                self._send(200, _json({"ok": True, "started": 0, "msg": "ไม่มีรายการที่ต้องฟาร์ม"})); return

            _FARM_STOP_EV.clear()
            _FARM_ACTIVE[0] = True
            proxy_pool = runner.load_proxy_pool(_resolve_proxy_source()[0]) if (use_proxy_pool or _chan_proxy_has_content()) else []
            proxy_bal = _ProxyBalancer(proxy_pool, cooldown_sec=10.0, mint_per_gateway=max(10, workers)) if proxy_pool else None
            _ACTIVE_FARM_BALANCER[0] = proxy_bal

            jid = _job_new("farm_ruby", {"count": len(target_ids), "workers": workers,
                                         "start_stage": start_stage, "end_stage": end_stage})
            px_txt = f" · Proxy Pool {len(proxy_pool)} IP" if proxy_pool else ""
            nm_txt = f" · ตั้งชื่อ='{opts['custom_name']}'" if opts.get("custom_name") else ""
            _farm_log(f"🚀 เริ่มไก่บี้ {len(target_ids)} ไอดี · {workers} workers{px_txt} · st{start_stage:02d}→st{end_stage:02d}{nm_txt}")
            def _run_farm_batch():
                import queue as _q
                q = _q.Queue()
                for idx, fid in enumerate(target_ids, 1):
                    q.put((idx, fid))
                done = {"n": 0, "ok": 0, "part": 0, "fail": 0}
                lk = threading.Lock()
                def _w():
                    while not _FARM_STOP_EV.is_set():
                        try:
                            idx, fid = q.get_nowait()
                        except Exception:
                            return
                        try:
                            rec = _farm_run_one(
                                fid, {**opts, "_seq": idx},
                                proxy_bal=proxy_bal,
                                stop_ev=_FARM_STOP_EV,
                            )
                            st = rec.get("status")
                            with lk:
                                done["n"] += 1
                                if st == "done":
                                    done["ok"] += 1
                                else:
                                    done["part"] += 1
                            _job_log(jid, f"  {'✔' if st=='done' else '⏸'} {rec.get('out_filename','?')} · {rec.get('last_stage','')} · lv={rec.get('level',0)} · Rb={rec.get('ruby','?')}")
                        except Exception as exc:
                            with lk:
                                done["n"] += 1
                                done["fail"] += 1
                            _job_log(jid, f"  ✗ {fid}: {str(exc)[:120]}")
                        with JOBS_LOCK:
                            j = JOBS.get(jid)
                            if j:
                                j["progress"] = {"total": len(target_ids), "done": done["n"],
                                                 "hits": done["ok"], "misses": done["fail"] + done["part"]}
                try:
                    ts = []
                    for _ in range(min(workers, len(target_ids))):
                        t = threading.Thread(target=_w, daemon=True)
                        t.start()
                        ts.append(t)
                    for t in ts:
                        t.join()
                    _farm_log(f"🏁 จบงานไก่บี้: ครบด่าน {done['ok']} · หยุด/ค้าง {done['part']} · พลาด {done['fail']}")
                    _job_done(jid, result=done)
                finally:
                    with FARM_LOCK:
                        _farm_write_disk_locked(_farm_load_locked())
                    _ACTIVE_FARM_BALANCER[0] = None
                    _FARM_ACTIVE[0] = False
            threading.Thread(target=_run_farm_batch, daemon=True).start()
            self._send(202, _json({"ok": True, "job_id": jid, "started": len(target_ids),
                                   "proxy_count": len(proxy_pool)}))
            return

        if path == "/api/farm/delete":
            fid = str(body.get("id") or "").strip()
            db = _farm_db_load()
            rec = db.pop(fid, None)
            if rec:
                xp = rec.get("xml_path") or ""
                if xp and os.path.isfile(xp):
                    try:
                        os.remove(xp)
                    except OSError:
                        pass
                _farm_db_save(db)
            self._send(200, _json({"ok": bool(rec)})); return

        if path == "/api/farm/clear":
            _FARM_STOP_EV.set()
            db = _farm_db_load()
            n = 0
            for rec in db.values():
                xp = rec.get("xml_path") or ""
                if xp and os.path.isfile(xp):
                    try:
                        os.remove(xp)
                        n += 1
                    except OSError:
                        pass
            _farm_db_save({})
            with _FARM_LOG_LOCK:
                _FARM_LOGS.clear()
            self._send(200, _json({"ok": True, "removed": n})); return

        if path == "/api/check/stage":
            # just persist raw xml / zip to db as pending (no login)
            zip_b64 = body.get("zip_b64")
            if zip_b64:
                try:
                    raw_items = _login_extract_zip(base64.b64decode(zip_b64))
                    ok_n, fail_n = _stage_hero_xml_many([(txt, fn, "", False) for fn, txt in raw_items])
                    self._send(200, _json({"ok": True, "added": ok_n, "failed": fail_n}))
                except Exception as exc:
                    self._send(200, _json({"ok": False, "err": str(exc)[:300]}))
                return
            xml_text = str(body.get("xml") or "")
            filename = str(body.get("filename") or "upload.xml")
            try:
                rec = _stage_hero_xml(xml_text, filename)
                safe = {k: v for k, v in rec.items() if k != "_lf_ac"}
                self._send(200, _json({"ok": True, "rec": safe}))
            except Exception as exc:
                self._send(200, _json({"ok": False, "err": str(exc)[:300], "filename": filename}))
            return

        _IMPORT_PATH_ROUTES = {
            "/api/check/import_path": "check",
            "/api/farm/import_path": "farm",
            "/api/frog_sell/import_path": "frog_sell",
            "/api/pvp/import_path": "pvp",
            "/api/revive/import_path": "revive",
            "/api/xml_gacha/import_path": "xml_gacha",
            "/api/login_batch/import_path": "login_batch",
            "/api/team_show/import_path": "team_show",
        }
        if path in _IMPORT_PATH_ROUTES:
            fp = str(body.get("path") or "")
            try:
                k = _IMPORT_PATH_ROUTES[path]
                ok_n, fail_n = _import_path_for_kind(k, fp)
                sk_n = int((_IMPORT_PROG.get(k) or {}).get("skipped") or 0)
                self._send(200, _json({"ok": True, "added": ok_n, "failed": fail_n, "skipped": sk_n}))
            except FileNotFoundError as exc:
                self._send(200, _json({"ok": False, "err": str(exc)}))
            except Exception as exc:
                self._send(200, _json({"ok": False, "err": str(exc)[:300]}))
            return

        if path == "/api/check/run":
            # run one staged row through login + match
            cid = str(body.get("id") or "").strip()
            raw_t = body.get("targets") or []
            if isinstance(raw_t, str):
                raw_t = [s.strip() for s in raw_t.split(",") if s.strip()]
            if not cid:
                self._send(400, _json({"err": "need id"})); return
            try:
                rec = _run_pending_check(cid, raw_t)
                safe = {k: v for k, v in rec.items() if k != "_lf_ac"}
                self._send(200, _json({"ok": True, "rec": safe}))
            except Exception as exc:
                self._send(200, _json({"ok": False, "id": cid, "err": str(exc)[:300]}))
            return

        if path == "/api/check/stop":
            _CHECK_STOP_EV.set()
            self._send(200, _json({"ok": True})); return

        if path == "/api/check/export_hits":
            dest_p = str(body.get("path") or "").strip()
            combo_q = str(body.get("combo") or "").strip()
            code_q = str(body.get("code") or "").strip()
            move_src = bool(body.get("move", False))
            try:
                cnt, out_root = _export_checked_hits_folder(dest_p, combo_q=combo_q, code_q=code_q, move=move_src)
                self._send(200, _json({"ok": True, "exported": cnt, "path": out_root, "moved": move_src}))
            except Exception as exc:
                self._send(200, _json({"ok": False, "err": str(exc)[:240]}))
            return

        if path == "/api/check/run_all":
            # start all pending/error rows in background, return job id
            raw_t = body.get("targets") or []
            if isinstance(raw_t, str):
                raw_t = [s.strip() for s in raw_t.split(",") if s.strip()]
            workers = max(1, min(1000, int(body.get("workers") or 32)))
            db = _checked_db_load()
            pending_ids = [cid for cid, r in db.items() if (r.get("status") or "pending") in ("pending", "error")]
            if not pending_ids:
                self._send(200, _json({"ok": True, "started": 0, "msg": "ไม่มีรายการที่ต้องเช็ค"})); return
            _CHECK_STOP_EV.clear()
            jid = _job_new("hero_check", {"count": len(pending_ids), "workers": workers})
            _ACTIVE_CHECK_JID[0] = jid
            _chk_pool = []
            try:
                _ps, _pk = _resolve_proxy_source()
                if _pk != "none":
                    _chk_pool = runner.load_proxy_pool(_ps)
            except Exception:
                _chk_pool = []
            _chk_bal = _ProxyBalancer(_chk_pool, cooldown_sec=8.0, mint_per_gateway=max(16, workers)) if _chk_pool else None
            n_w = min(workers, len(pending_ids))
            _job_log(jid, f"🚀 เริ่มเช็ค {len(pending_ids)} ไอดี · {n_w} workers · Proxy {len(_chk_pool)} IP")
            for _wi in range(1, n_w + 1):
                _job_wlog(jid, _wi, "พร้อมเริ่ม...")

            def _run_all():
                import queue as _q
                q = _q.Queue()
                for cid in pending_ids: q.put(cid)
                done = {"n": 0, "ok": 0, "fail": 0, "hit": 0}
                lk = threading.Lock()
                def _w(wid: int):
                    while not _CHECK_STOP_EV.is_set():
                        try: cid = q.get_nowait()
                        except Exception: return
                        try:
                            rec = _run_pending_check(cid, list(raw_t), proxy_bal=_chk_bal, stop_ev=_CHECK_STOP_EV, wid=wid, jid=jid)
                            hits_r = rec.get("hits") or []
                            with lk:
                                done["n"] += 1; done["ok"] += 1
                                if hits_r: done["hit"] += 1
                            snap_r = rec.get("snapshot") or {}
                            tk_r = (snap_r.get("tickets") or {}).get("total", 0)
                            rb_r = snap_r.get("ruby", 0)
                            disp_fn = rec.get("out_filename") or rec.get("filename") or "?"
                            if hits_r:
                                hcodes = ",".join(h.get("code") or "" for h in hits_r[:4])
                                _job_log(jid, f"  [W{wid}] ★ HIT {disp_fn} · 💎{rb_r} 🎫{tk_r} · {hcodes}")
                            else:
                                _job_log(jid, f"  [W{wid}] ✓ {disp_fn} · 💎{rb_r} 🎫{tk_r} · {len(rec.get('codes') or [])} ตัว")
                        except Exception as exc:
                            with lk:
                                done["n"] += 1; done["fail"] += 1
                            _job_log(jid, f"  [W{wid}] ✗ {cid}: {str(exc)[:120]}")
                        with JOBS_LOCK:
                            j = JOBS.get(jid)
                            if j:
                                j["progress"] = {"total": len(pending_ids),
                                                 "done": done["n"], "hits": done["hit"],
                                                 "misses": done["n"] - done["hit"]}
                ts = []
                for wi in range(1, n_w + 1):
                    t = threading.Thread(target=_w, args=(wi,), daemon=True); t.start(); ts.append(t)
                for t in ts: t.join()
                _checked_db_flush()
                _job_log(jid, f"🏁 เสร็จสิ้น: ตรวจแล้ว {done['n']}/{len(pending_ids)} · ★ HIT {done['hit']} · พลาด {done['fail']}")
                _job_done(jid, result=done)
            threading.Thread(target=_run_all, daemon=True).start()
            self._send(202, _json({"ok": True, "job_id": jid, "started": len(pending_ids), "workers": workers, "proxy_count": len(_chk_pool)}))
            return

        if path == "/api/check/upload":
            xml_text = str(body.get("xml") or "")
            filename = str(body.get("filename") or "upload.xml")
            raw_t = body.get("targets") or []
            if isinstance(raw_t, str):
                raw_t = [s.strip() for s in raw_t.split(",") if s.strip()]
            try:
                rec = _run_hero_check(xml_text, filename, list(raw_t))
                self._send(200, _json({"ok": True, "rec": rec}))
            except Exception as exc:
                # save a stub row so the UI can show WHY the file failed
                stub = {
                    "id": f"err_{int(time.time()*1000)}_{uuid.uuid4().hex[:6]}",
                    "filename": filename, "err": str(exc)[:300],
                    "saved_at": int(time.time()),
                    "codes": [], "team": [], "hits": [],
                    "snapshot": {"err": str(exc)[:120]},
                }
                db = _checked_db_load(); db[stub["id"]] = stub; _checked_db_save(db)
                self._send(200, _json({"ok": False, "err": str(exc)[:300], "rec": stub}))
            return

        if path == "/api/check/delete":
            cid = str(body.get("id") or "").strip()
            if not cid:
                self._send(400, _json({"err": "need id"})); return
            ok = _checked_delete(cid)
            self._send(200, _json({"ok": ok})); return

        if path == "/api/check/clear":
            db = _checked_db_load()
            n = len(db)
            for rec in db.values():
                if not rec.get("external"):
                    try:
                        xp = rec.get("xml_path") or ""
                        if xp and os.path.exists(xp): os.remove(xp)
                    except Exception: pass
                for _d in (CHECKED_DIR, ACCOUNTS_DIR):
                    try:
                        p = store._path(_d, rec.get("name", ""))
                        if os.path.exists(p): os.remove(p)
                    except Exception: pass
            _checked_db_save({})
            self._send(200, _json({"ok": True, "removed": n})); return

        if path == "/api/check/match_all":
            raw_t = body.get("targets") or []
            if isinstance(raw_t, str):
                raw_t = [s.strip() for s in raw_t.split(",") if s.strip()]
            raw_t = list(raw_t)
            db = _checked_db_load()
            hit_cnt = 0
            for rec in db.values():
                rec["targets"] = raw_t
                hits = _match_hits(rec.get("codes") or [], raw_t)
                rec["hits"] = hits
                if hits:
                    hit_cnt += 1
            _checked_db_save(db)
            self._send(200, _json({"ok": True, "total": len(db), "hits": hit_cnt})); return

        if path == "/api/check/match":
            cid = str(body.get("id") or "").strip()
            raw_t = body.get("targets") or []
            if isinstance(raw_t, str):
                raw_t = [s.strip() for s in raw_t.split(",") if s.strip()]
            db = _checked_db_load(); rec = db.get(cid)
            if not rec:
                self._send(404, _json({"ok": False, "err": "no such id"})); return
            rec["targets"] = list(raw_t)
            rec["hits"] = _match_hits(rec.get("codes") or [], raw_t)
            db[cid] = rec; _checked_db_save(db)
            self._send(200, _json({"ok": True, "rec": rec})); return

        if path in ("/api/delete", "/api/delete_batch"):
            items = body.get("items") if path == "/api/delete_batch" else [body]
            if not isinstance(items, list) or not items:
                self._send(400, _json({"err": "need name or items"})); return
            acc_root = os.path.realpath(ACCOUNTS_DIR)
            removed = []
            for it in items:
                if isinstance(it, str):
                    it = {"name": it}
                if not isinstance(it, dict):
                    continue
                stems = []
                for k in ("name", "file_stem"):
                    v = str(it.get(k) or "").strip()
                    if v and v not in stems:
                        stems.append(v)
                for sub in (ACCOUNTS_DIR, HIT_DIR, NORAND_DIR, CHECKED_DIR):
                    for st in stems:
                        for fn in (f"{st}.json", f"{st}_LINE_COCOS_PREF_KEY.xml",
                                   f"{st}_Cocos2dxPrefsFile.xml"):
                            fp = os.path.join(sub, fn)
                            if os.path.exists(fp):
                                try:
                                    os.remove(fp)
                                    removed.append(os.path.relpath(fp, ACCOUNTS_DIR))
                                except Exception:
                                    pass
                xrel = str(it.get("xml_rel") or "").strip()
                if xrel:
                    cand = os.path.realpath(os.path.join(ACCOUNTS_DIR, xrel))
                    if cand.startswith(acc_root + os.sep) and os.path.exists(cand):
                        try:
                            os.remove(cand)
                            removed.append(os.path.relpath(cand, ACCOUNTS_DIR))
                        except Exception:
                            pass
            self._send(200, _json({"ok": True, "removed": removed})); return

        if path == "/api/zip_accounts":
            items = body.get("items") or []
            if not isinstance(items, list):
                self._send(400, _json({"err": "need items list"})); return
            raw_fn = str(body.get("filename") or "accounts_xml").strip()
            safe_fn = re.sub(r"[^A-Za-z0-9ก-๙_\-\.]+", "_", raw_fn).strip("._") or "accounts_xml"
            if not safe_fn.lower().endswith(".zip"):
                safe_fn += ".zip"
            acc_root = os.path.realpath(ACCOUNTS_DIR)
            buf = io.BytesIO()
            count = 0
            used_names = set()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                for it in items:
                    if isinstance(it, str):
                        it = {"xml_rel": it, "name": it}
                    if not isinstance(it, dict):
                        continue
                    fp = ""
                    xrel = str(it.get("xml_rel") or "").strip()
                    if xrel:
                        cand = os.path.realpath(os.path.join(ACCOUNTS_DIR, xrel))
                        if cand.startswith(acc_root + os.sep) and os.path.isfile(cand):
                            fp = cand
                    if not fp:
                        for st in (str(it.get("file_stem") or "").strip(), str(it.get("name") or "").strip()):
                            if not st:
                                continue
                            for sub in (HIT_DIR, NORAND_DIR, ACCOUNTS_DIR, CHECKED_DIR):
                                cand = os.path.join(sub, f"{st}_LINE_COCOS_PREF_KEY.xml")
                                if os.path.isfile(cand):
                                    fp = cand
                                    break
                            if fp:
                                break
                    if not fp:
                        continue
                    fn = os.path.basename(fp)
                    arc = fn
                    if arc in used_names:
                        base, ext = os.path.splitext(fn)
                        n = 2
                        while f"{base}_{n}{ext}" in used_names:
                            n += 1
                        arc = f"{base}_{n}{ext}"
                    used_names.add(arc)
                    zf.write(fp, arcname=arc)
                    count += 1
            if not count:
                self._send(404, _json({"ok": False, "err": "ไม่พบไฟล์ XML ในรายการที่เลือก"})); return
            self._send(200, buf.getvalue(), "application/zip", headers={
                "content-disposition": f'attachment; filename="{safe_fn}"'})
            return

        if path == "/api/open_dir":
            bucket = str(body.get("bucket") or "").strip().upper()
            xrel = str(body.get("xml_rel") or "").strip()
            acc_root = os.path.realpath(ACCOUNTS_DIR)
            select_file = ""
            if xrel:
                cand = os.path.realpath(os.path.join(ACCOUNTS_DIR, xrel))
                if cand.startswith(acc_root + os.sep) and os.path.exists(cand):
                    select_file = cand
            if select_file:
                target = select_file
            else:
                bucket_map = {
                    "HIT": HIT_DIR,
                    "NORANDOM": NORAND_DIR,
                    "MISS": NORAND_DIR,
                    "CHECKED": CHECKED_DIR,
                    "CHECKED_HIT": CHECKED_HIT_DIR,
                    "XML_GACHA": XML_GACHA_DIR,
                    "XML_GACHA_HIT": XML_GACHA_HIT_DIR,
                    "XML_GACHA_NORANDOM": XML_GACHA_NORAND_DIR,
                    "FARM_RUBY": FARM_DIR,
                    "FROG_SELL": FROG_DIR,
                    "PVP_GRIND": PVP_DIR,
                    "REVIVED_XML": REVIVE_DIR,
                    "HELP_XML": HELP_XML_DIR,
                }
                target = bucket_map.get(bucket, ACCOUNTS_DIR)
                os.makedirs(target, exist_ok=True)
            try:
                if os.name == "nt":
                    if select_file:
                        _sp.Popen(["explorer.exe", f"/select,{select_file}"])
                    else:
                        os.startfile(target)
                elif sys.platform == "darwin":
                    _sp.Popen(["open", "-R", select_file] if select_file else ["open", target])
                else:
                    _sp.Popen(["xdg-open", os.path.dirname(select_file) if select_file else target])
                self._send(200, _json({"ok": True, "path": target}))
            except Exception as exc:
                self._send(500, _json({"ok": False, "err": str(exc), "path": target}))
            return

        if path == "/api/create":
            count = max(1, int(body.get("count") or 1))
            prefix = str(body.get("prefix") or "guest")
            level = int(body.get("level") or 1)
            do_claim = bool(body.get("claim", True))
            w = max(1, min(10000, int(body.get("workers") or 1)))
            use_px = bool(body.get("use_proxy_pool", False))
            jid = _job_new("create", {"count": count, "prefix": prefix,
                                      "level": level, "claim": do_claim,
                                      "workers": w, "use_proxy_pool": use_px})
            threading.Thread(target=_run_batch_create,
                             args=(jid, count, prefix, level, do_claim, w, use_px),
                             daemon=True).start()
            self._send(202, _json({"job_id": jid})); return

        if path == "/api/claim":
            name = _resolve_name(str(body.get("id") or body.get("name") or ""))
            if not name:
                self._send(400, _json({"err": "unknown id"})); return
            jid = _job_new("claim", {"name": name})
            threading.Thread(target=_run_single_claim,
                             args=(jid, name, True), daemon=True).start()
            self._send(202, _json({"job_id": jid})); return

        if path == "/api/reroll":
            group = str(body.get("group") or "").strip()
            gacha = str(body.get("gacha") or "").strip()
            index = int(body.get("index") or 1)
            prefix = str(body.get("prefix") or "rr").strip() or "rr"
            attempts = int(body.get("attempts") or body.get("max") or 10)
            workers = max(1, min(10000, int(body.get("workers") or 1)))
            min_grade = int(body.get("min_grade") or 0)
            pay_mode = str(body.get("pay") or "all").lower()
            if pay_mode not in ("ticket", "ruby", "all"): pay_mode = "all"
            use_ticket = pay_mode != "ruby"
            targets = [t.strip() for t in str(body.get("targets") or "").split(",") if t.strip()]
            presets = [t.strip() for t in str(body.get("presets") or "").split(",") if t.strip()]
            # optional multi-banner chain: [{group, gacha, index, targets, pay}]
            banners_raw = body.get("banners") or []
            banners_list = []
            for b in banners_raw if isinstance(banners_raw, list) else []:
                if not isinstance(b, dict): continue
                bg = str(b.get("group") or "").strip()
                bgc = str(b.get("gacha") or "").strip()
                if not (bg and bgc): continue
                bt = [t.strip() for t in str(b.get("targets") or "").split(",") if t.strip()] or targets
                bp = str(b.get("pay") or pay_mode).lower()
                if bp not in ("ticket","ruby","all"): bp = pay_mode
                banners_list.append({
                    "group": bg, "gacha": bgc,
                    "index": int(b.get("index") or 1),
                    "targets": bt, "pay": bp,
                    **({"star": bool(b["star"])} if "star" in b else {}),
                })
            if not (group and gacha):
                self._send(400, _json({"err": "need group + gacha"})); return
            has_banner_tgt = any(b["targets"] for b in banners_list)
            if not (targets or presets or min_grade or has_banner_tgt):
                self._send(400, _json({"err": "need targets/presets/min_grade"})); return
            jid = _job_new("reroll", {"group": group, "gacha": gacha,
                                      "index": index, "attempts": attempts,
                                      "workers": workers, "pay": pay_mode,
                                      "targets": targets,
                                      "banners": banners_list})
            claim_first = bool(body.get("claim_first", True))
            # NOTE: 0 is a valid value ("all-in"), so don't use `or 1`
            _pg = body.get("per_guest")
            per_guest = int(_pg) if _pg is not None else 1
            # Surface it in the job payload: this is the value that silently
            # ends a guest early, so it should be inspectable from the panel.
            with JOBS_LOCK:
                if jid in JOBS:
                    JOBS[jid]["payload"]["per_guest"] = per_guest
            keep_rolling = bool(body.get("keep_rolling", False))
            keep_miss = bool(body.get("keep_miss", False))
            use_proxy_pool = bool(body.get("use_proxy_pool", False))
            auto_event_banner = bool(body.get("auto_event_banner", False))
            natural_adb = bool(body.get("natural_adb", True))
            tuto_classic = bool(body.get("tuto_classic", True))
            threading.Thread(target=_run_reroll_worker,
                             args=(jid, group, gacha, index, targets, presets,
                                   min_grade, attempts, prefix, use_ticket, workers,
                                   pay_mode, claim_first, per_guest, keep_rolling,
                                   banners_list, keep_miss, use_proxy_pool,
                                   auto_event_banner),
                             kwargs={"natural_adb": natural_adb, "tuto_classic": tuto_classic},
                             daemon=True).start()
            self._send(202, _json({"job_id": jid})); return

        if path == "/api/gacha/pull":
            name = _resolve_name(str(body.get("id") or body.get("name") or ""))
            if not name:
                self._send(400, _json({"err": "unknown id"})); return
            group = str(body.get("group") or "")
            gacha = str(body.get("gacha") or "")
            index = int(body.get("index") or 1)
            use_ticket = bool(body.get("use_ticket", True))
            try:
                out = runner.gacha_pull_and_check(
                    name, group_id=group, gacha_id=gacha,
                    gacha_index=index, use_ticket=use_ticket,
                    targets=body.get("targets") or None,
                    presets=body.get("presets") or None,
                    min_grade=int(body.get("min_grade") or 0))
                out["ok"] = True
                self._send(200, _json(out))
            except Exception as exc:
                self._send(200, _json({"ok": False, "err": str(exc)}))
            return

        if path == "/api/proxy":
            try:
                self._send(200, _json(_handle_proxy_post(body)))
            except Exception as exc:
                self._send(200, _json({"ok": False, "err": str(exc)}))
            return

        if path == "/api/proxy/test":
            try:
                self._send(200, _json(_handle_proxy_test_post(body)))
            except Exception as exc:
                self._send(200, _json({"ok": False, "err": str(exc)}))
            return

        if path == "/api/ui-state":
            try:
                out = _save_ui_state(body if isinstance(body, dict) else {})
                self._send(200, _json({"ok": True, "updated_at": out.get("updated_at", 0)}))
            except Exception as exc:
                self._send(200, _json({"ok": False, "err": str(exc)}))
            return

        if path == "/api/catalog/sync":
            try:
                out = _sync_catalog_from_api(str(body.get("id") or body.get("name") or ""))
                self._send(200, _json(out))
            except Exception as exc:
                self._send(200, _json({"ok": False, "err": str(exc)}))
            return

        if path == "/api/sync/config":
            try:
                cfg = _sync_save_cfg(body if isinstance(body, dict) else {})
                sync_start_or_reload_receiver(cfg)
                if cfg.get("mode") in ("sender", "both") or _sync_queue_files():
                    _sync_ensure_flusher()
                    _SYNC_WAKE_EV.set()
                self._send(200, _json(sync_status_payload()))
            except Exception as exc:
                self._send(200, _json({"ok": False, "err": str(exc)}))
            return

        if path == "/api/sync/test":
            try:
                out = sync_test_connection(
                    url=str(body.get("url") or ""),
                    token=str(body.get("token") or ""),
                )
                self._send(200, _json(out))
            except Exception as exc:
                self._send(200, _json({"ok": False, "err": str(exc)}))
            return

        if path == "/api/sync/push-all":
            try:
                self._send(200, _json(sync_push_existing_hits()))
            except Exception as exc:
                self._send(200, _json({"ok": False, "err": str(exc)}))
            return

        if path == "/api/sync/firewall":
            try:
                p = int(body.get("port") or 0)
            except Exception:
                p = 0
            self._send(200, _json(sync_open_firewall(p)))
            return

        if path == "/api/sync/clear-queue":
            removed = 0
            for qfp in _sync_queue_files():
                try:
                    os.remove(qfp)
                    removed += 1
                except OSError:
                    pass
            self._send(200, _json({"ok": True, "removed": removed}))
            return

        self._send(404, _json({"err": f"no route {path}"}))


REVIVE_LOCK = threading.Lock()
_REVIVE_ACTIVE = [False]
_REVIVE_LOG_LOCK = threading.Lock()
_REVIVE_LOGS: list[str] = []
_REVIVE_DB_MEM: dict | None = None


def _rv_log(msg: str) -> None:
    line = time.strftime("%H:%M:%S") + " " + str(msg)
    with _REVIVE_LOG_LOCK:
        _REVIVE_LOGS.append(line)
        if len(_REVIVE_LOGS) > 400:
            del _REVIVE_LOGS[: len(_REVIVE_LOGS) - 400]


def _rv_logs_tail(limit: int = 120) -> list[str]:
    with _REVIVE_LOG_LOCK:
        return list(_REVIVE_LOGS[-max(1, int(limit)):])


def _rv_db_load() -> dict:
    global _REVIVE_DB_MEM
    with REVIVE_LOCK:
        if _REVIVE_DB_MEM is None:
            try:
                with open(REVIVE_DB, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                _REVIVE_DB_MEM = data if isinstance(data, dict) else {}
            except Exception:
                _REVIVE_DB_MEM = {}
        return {k: dict(v) for k, v in _REVIVE_DB_MEM.items()}


def _rv_db_save(db: dict) -> None:
    global _REVIVE_DB_MEM
    with REVIVE_LOCK:
        _REVIVE_DB_MEM = {k: dict(v) for k, v in (db or {}).items()}
        os.makedirs(REVIVE_DIR, exist_ok=True)
        tmp = f"{REVIVE_DB}.{threading.get_ident()}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(_REVIVE_DB_MEM, fh, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, REVIVE_DB)


def _rv_db_update(rid: str, patch: dict, flush: bool = False) -> dict | None:
    with REVIVE_LOCK:
        if _REVIVE_DB_MEM is None:
            try:
                with open(REVIVE_DB, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                globals()["_REVIVE_DB_MEM"] = data if isinstance(data, dict) else {}
            except Exception:
                globals()["_REVIVE_DB_MEM"] = {}
        rec = _REVIVE_DB_MEM.get(rid)
        if not rec:
            return None
        rec.update(patch)
        _REVIVE_DB_MEM[rid] = rec
        if flush:
            os.makedirs(REVIVE_DIR, exist_ok=True)
            tmp = f"{REVIVE_DB}.{threading.get_ident()}.tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(_REVIVE_DB_MEM, fh, ensure_ascii=False, separators=(",", ":"))
            os.replace(tmp, REVIVE_DB)
        return dict(rec)


def _rv_stage_xml(xml_text: str, filename: str, persist: bool = True) -> dict:
    parsed = _parse_pref_xml(xml_text)
    if not parsed:
        raise ValueError("ไฟล์ XML ไม่ถูกต้อง (ไม่พบ _DEVICE_UUID_KEY/_UDID หรือ _ENC_LF_AC_KEY/LF_AC)")
    os.makedirs(REVIVE_DIR, exist_ok=True)
    orig = os.path.basename((filename or "upload.xml").replace("\\", "/")).strip() or "upload.xml"
    rid = f"rv_{int(time.time()*1000)}_{uuid.uuid4().hex[:6]}"
    xml_path = os.path.join(REVIVE_DIR, f"{rid}.xml")
    with open(xml_path, "w", encoding="utf-8") as fh:
        fh.write(xml_text)
    rec = {
        "id": rid,
        "filename": orig,
        "udid": parsed["udid"],
        "nation": parsed.get("nation") or "TH",
        "xml_path": xml_path,
        "saved_at": int(time.time()),
        "status": "pending",
        "rsn": "",
        "level": 0,
        "ruby": 0,
        "error": "",
    }
    if not persist:
        return rec
    db = _rv_db_load()
    db[rid] = rec
    _rv_db_save(db)
    return rec


# ────────────────────────────────────────────────────────────────────────────
# PVP grind (upload XML → spend ruby on rainbow feathers → run PvP to zero)
# ────────────────────────────────────────────────────────────────────────────
PVP_LOCK = threading.Lock()
_PVP_STOP_EV = threading.Event()
_PVP_ACTIVE = [False]
_PVP_LOG_LOCK = threading.Lock()
_PVP_LOGS: list[str] = []


def _pvp_log(msg: str) -> None:
    line = time.strftime("%H:%M:%S") + " " + str(msg)
    with _PVP_LOG_LOCK:
        _PVP_LOGS.append(line)
        if len(_PVP_LOGS) > 400:
            del _PVP_LOGS[: len(_PVP_LOGS) - 400]


def _pvp_logs_tail(limit: int = 120) -> list[str]:
    with _PVP_LOG_LOCK:
        return list(_PVP_LOGS[-max(1, int(limit)):])


_ACTIVE_PVP_BALANCER = [None]
_PVP_DB_MEM: dict | None = None
_PVP_DB_PATH_CACHE = [""]
_PVP_LAST_FLUSH = [0.0]


def _pvp_write_disk_locked(db: dict) -> None:
    os.makedirs(PVP_DIR, exist_ok=True)
    tmp = f"{PVP_DB}.{threading.get_ident()}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(db, fh, ensure_ascii=False, separators=(",", ":"))
    for attempt in range(4):
        try:
            os.replace(tmp, PVP_DB)
            _PVP_LAST_FLUSH[0] = time.monotonic()
            return
        except PermissionError:
            if attempt < 3:
                time.sleep(0.03 * (attempt + 1))
            else:
                try:
                    os.remove(tmp)
                except OSError:
                    pass


def _pvp_load_locked() -> dict:
    global _PVP_DB_MEM
    if _PVP_DB_MEM is not None and _PVP_DB_PATH_CACHE[0] == PVP_DB:
        return _PVP_DB_MEM
    try:
        with open(PVP_DB, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        db = data if isinstance(data, dict) else {}
    except Exception:
        db = {}
    if not _PVP_ACTIVE[0]:
        changed = False
        for _rec in db.values():
            if isinstance(_rec, dict) and _rec.get("status") == "running":
                _rec["status"] = "stopped"
                if not _rec.get("error"):
                    _rec["error"] = "หยุดจากรอบก่อน (กด ▶ เพื่อวิ่งต่อ)"
                changed = True
        if changed:
            _pvp_write_disk_locked(db)
    _PVP_DB_MEM = db
    _PVP_DB_PATH_CACHE[0] = PVP_DB
    return db


def _pvp_db_load() -> dict:
    with PVP_LOCK:
        return {k: dict(v) for k, v in _pvp_load_locked().items()}


def _pvp_db_save(db: dict) -> None:
    global _PVP_DB_MEM
    with PVP_LOCK:
        _PVP_DB_MEM = {k: dict(v) for k, v in (db or {}).items()}
        _PVP_DB_PATH_CACHE[0] = PVP_DB
        _pvp_write_disk_locked(_PVP_DB_MEM)


def _pvp_db_update(pid: str, patch: dict, flush: bool = False) -> dict | None:
    with PVP_LOCK:
        db = _pvp_load_locked()
        rec = db.get(pid)
        if not rec:
            return None
        rec.update(patch)
        db[pid] = rec
        if flush or (time.monotonic() - _PVP_LAST_FLUSH[0]) >= 2.5:
            _pvp_write_disk_locked(db)
        return dict(rec)


def _pvp_stage_xml(xml_text: str, filename: str, persist: bool = True) -> dict:
    """Store an uploaded _LINE_COCOS_PREF_KEY.xml and queue it for pvp grind."""
    parsed = _parse_pref_xml(xml_text)
    if not parsed:
        raise ValueError("ไฟล์ XML ไม่ถูกต้อง (ไม่พบ _DEVICE_UUID_KEY/_UDID หรือ _ENC_LF_AC_KEY/LF_AC)")
    os.makedirs(PVP_DIR, exist_ok=True)
    orig = os.path.basename((filename or "upload.xml").replace("\\", "/")).strip() or "upload.xml"
    pid = f"pv_{int(time.time()*1000)}_{uuid.uuid4().hex[:6]}"
    xml_path = os.path.join(PVP_DIR, f"{pid}.xml")
    with open(xml_path, "w", encoding="utf-8") as fh:
        fh.write(xml_text)
    rec = {
        "id": pid,
        "filename": orig,
        "udid": parsed["udid"],
        "nation": parsed["nation"],
        "xml_path": xml_path,
        "saved_at": int(time.time()),
        "status": "pending",
        "rsn": "",
        "level": 0,
        "ruby_start": 0,
        "ruby_end": 0,
        "trophy_start": 0,
        "trophy_end": 0,
        "pvp_league_start": "",
        "pvp_league": "",
        "rank_pos": 0,
        "feather_start": 0,
        "feather_end": 0,
        "swaps_done": 0,
        "battles_run": 0,
        "battles_won": 0,
        "elapsed_ms": 0,
        "error": "",
    }
    if not persist:
        return rec
    db = _pvp_db_load()
    db[pid] = rec
    _pvp_db_save(db)
    return rec


def _pvp_run_one(pid: str, opts: dict, proxy_fn=None, stop_ev=None, proxy_bal=None) -> dict:
    """Run one account through Ruby → Rainbow Feathers (`SCND_HEART`) → PvP battle loop."""
    from lgrgs_api.client.api import LgrgsApi, ApiError

    t0 = time.time()
    db = _pvp_db_load()
    rec = db.get(pid)
    if not rec:
        raise ValueError("no such pvp record")
    xml_path = rec.get("xml_path") or ""
    if not os.path.isfile(xml_path):
        raise FileNotFoundError("ไม่พบไฟล์ XML ต้นฉบับ")
    with open(xml_path, "r", encoding="utf-8", errors="replace") as fh:
        parsed = _parse_pref_xml(fh.read())
    if not parsed:
        raise ValueError("อ่าน _UDID / LF_AC จากไฟล์ XML ไม่ได้")
    lf = parsed["LF_AC"]
    udid = parsed["udid"]
    nation = parsed.get("nation") or "TH"
    tag = (rec.get("rsn") or rec.get("filename") or pid)[:24]

    def _save_fresh_lf_ac() -> None:
        _end_lf = ""
        try:
            _end_lf = _raw_api.dump_cookies().get("LF_AC") or ""
        except Exception:
            pass
        if _end_lf and _end_lf != lf:
            _write_pref_xml_atomic(xml_path, udid, _end_lf, nation=nation, lock=PVP_LOCK)

    _pvp_db_update(pid, {"status": "running", "error": ""})

    cur_proxy = proxy_bal.acquire() if proxy_bal is not None else (proxy_fn() if proxy_fn else None)
    use_fast_pool = (proxy_bal is not None and len(proxy_bal) > 0) or (proxy_fn is not None)

    def _make_api(px: str | None, cookies: dict | None = None, lr=None, res_ts: int = 0) -> LgrgsApi:
        a = LgrgsApi(
            proxy=px,
            resource_timestamp=res_ts,
            timeout=(12.0 if use_fast_pool else 30.0),
            retries=(0 if use_fast_pool else 1),
        )
        a.load_cookies(cookies or {"LF_AC": lf, "guestCookie": lf, "udid": udid})
        if lr is not None:
            a.login_result = lr
        return a

    _raw_api = _make_api(cur_proxy)

    def _proxy_label(px: str | None) -> str:
        if not px:
            return "direct"
        at = px.rfind("@")
        return px[at + 1:] if at >= 0 else px.split("://", 1)[-1]

    def _swap_api_proxy(reason: str, exc=None) -> bool:
        nonlocal cur_proxy, _raw_api
        old_px = cur_proxy
        if proxy_bal is not None:
            cur_proxy = proxy_bal.swap(old_px, failed=True)
        elif proxy_fn is not None:
            nxt = proxy_fn()
            if nxt == old_px:
                nxt = proxy_fn()
            cur_proxy = nxt
        elif exc is not None and _is_ipban(exc):
            return _rotate_ip(f"pvp:{pid}:{reason}")
        else:
            return False
        try:
            old_cookies = {c.name: c.value for c in _raw_api.session.cookies}
        except Exception:
            old_cookies = {}
        old_lr = _raw_api.login_result
        old_ts = int(getattr(_raw_api, "resource_timestamp", 0) or 0)
        _raw_api = _make_api(cur_proxy, cookies=old_cookies or None, lr=old_lr, res_ts=old_ts)
        _pvp_log(f"[{tag}] 🔄 {reason} — สลับ proxy {_proxy_label(old_px)} → {_proxy_label(cur_proxy)}")
        return True

    def _call_with_retry(fn, label: str):
        last_e = None
        pool_n = len(proxy_bal) if proxy_bal is not None else 0
        has_pool = (proxy_bal is not None and pool_n > 0) or (proxy_fn is not None)
        max_tries = max(6, min(12, pool_n + 3)) if has_pool else 4
        tried_401_login = False
        tried_401_revive = False
        tried_401_swap = False
        for attempt in range(max_tries):
            if stop_ev is not None and stop_ev.is_set():
                raise RuntimeError("ยกเลิกระหว่างทำงาน")
            try:
                res = fn()
                if proxy_bal is not None and cur_proxy:
                    proxy_bal.report_ok(cur_proxy)
                return res
            except Exception as exc:
                last_e = exc
                is_last = attempt >= max_tries - 1
                if isinstance(exc, ApiError) and str(exc.code) == "401" and not is_last:
                    if not tried_401_login:
                        tried_401_login = True
                        try:
                            _raw_api.login()
                            _nlf = _raw_api.dump_cookies().get("LF_AC") or ""
                            if _nlf and _nlf != lf:
                                _write_pref_xml_atomic(xml_path, udid, _nlf, nation=nation, lock=PVP_LOCK)
                            continue
                        except Exception as login_exc:
                            if has_pool and (_is_ipban(login_exc) or _is_transient(login_exc)):
                                _swap_api_proxy(f"{label}:401-login", login_exc)
                                continue
                    if not tried_401_revive:
                        tried_401_revive = True
                        try:
                            _rev_lf = _revive_guest_session(
                                _raw_api, udid, nation=nation, proxy=cur_proxy, xml_path=xml_path, lock=PVP_LOCK, orig_lf=lf
                            )
                            if _rev_lf:
                                _pvp_log(f"[{tag}] 🩺 ชุบ session 401 จาก UDID สำเร็จ (ไม่ต้องเปิด MuMu)")
                                continue
                        except Exception as rev_exc:
                            if has_pool and (_is_ipban(rev_exc) or _is_transient(rev_exc)):
                                _swap_api_proxy(f"{label}:401-revive", rev_exc)
                                continue
                    if has_pool and not tried_401_swap:
                        tried_401_swap = True
                        _swap_api_proxy(f"{label}:401", exc)
                        continue
                if not is_last and (_is_ipban(exc) or _is_transient(exc)):
                    if has_pool:
                        _swap_api_proxy(f"{label}:{str(exc)[:36]}", exc)
                    elif _is_ipban(exc):
                        _rotate_ip(f"pvp:{pid}:{label}")
                    else:
                        time.sleep(2)
                    continue
                raise last_e
        raise last_e  # type: ignore[misc]

    api = _FarmRetryingApi(lambda: _raw_api, _call_with_retry)
    try:
        home = _call_with_retry(lambda: _raw_api.call("GET", "/home"), "home")
        if not isinstance(home, dict):
            raise RuntimeError("เข้าเกมไม่สำเร็จ (/home)")

        def _on_log(msg: str) -> None:
            _pvp_log(f"[{tag}] {msg}")

        def _on_progress(prog: dict) -> None:
            _pvp_db_update(pid, {
                "status": "running",
                **prog,
                "elapsed_ms": int((time.time() - t0) * 1000),
            })

        res = runner.pvp_grind_session(
            api,
            max_battles=int(opts.get("max_battles") or 0),
            max_swaps=int(opts.get("max_swaps") or 0),
            stop_ruby=int(opts.get("stop_ruby") or 0),
            team_fn=lambda owned: _farm_pick_team5(owned, mode="high_first"),
            wait_sec=int(opts.get("wait_sec") or 0),
            stop_ev=stop_ev,
            on_log=_on_log,
            on_progress=_on_progress,
            home_payload=home,
            custom_name=str(opts.get("custom_name") or ""),
            seq=int(opts.get("_seq") or 1),
            filename=str(rec.get("filename") or ""),
        )
        status = "stopped" if (stop_ev is not None and stop_ev.is_set()) else "done"
        patch = {
            **res,
            "status": status,
            "elapsed_ms": int((time.time() - t0) * 1000),
            "error": "",
        }
        _pvp_log(
            f"[{tag}] ✅ จบ · LV{patch.get('level',0)} · รูบี้ {patch.get('ruby_start',0)}→{patch.get('ruby_end',0)} "
            f"· แลก {patch.get('swaps_done',0)} ครั้ง · ตี {patch.get('battles_run',0)} นัด "
            f"· ถ้วย {patch.get('trophy_start',0)}→{patch.get('trophy_end',0)} · ขนเหลือ {patch.get('feather_end',0)}"
        )
        return _pvp_db_update(pid, patch, flush=True) or {**rec, **patch}
    except Exception as exc:
        err = str(exc or "unknown error")[:240]
        if "errorCode=401" in err:
            err = "401: กู้ผ่าน Trident ไม่ได้ (บัญชีนี้อาจไม่ใช่ GUEST หรือถูกผูก/ลบบนเซิร์ฟเวอร์)"
        _pvp_log(f"[{tag}] ❌ พลาด: {err[:140]}")
        _pvp_db_update(pid, {
            "status": "error",
            "elapsed_ms": int((time.time() - t0) * 1000),
            "error": err,
        }, flush=True)
        raise RuntimeError(err)
    finally:
        _save_fresh_lf_ac()
        if proxy_bal is not None and cur_proxy:
            proxy_bal.release(cur_proxy)


def main():
    try:
        threading.stack_size(256 * 1024)
    except Exception:
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8770)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()

    # Enforce online HWID + expiry license check when compiled/enabled
    license_client.require_license()

    sync_bootstrap()
    os.makedirs(HELP_XML_DIR, exist_ok=True)
    _ensure_swap_bot_running()
    _moved = _purge_stray_chk_accounts()
    if _moved: print(f"[web_app] moved {_moved} stray chk_* accounts -> CHECKED/")
    if not _IS_COMPILED:
        threading.Thread(target=_lr_watcher, daemon=True).start()
        print("[web_app] live-reload watcher on (web assets + .py)")
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    url = f"http://{args.host}:{args.port}"
    print(f"[web_app] serving {url} (panel v1.4.0)")
    print(f"[web_app] accounts dir: {ACCOUNTS_DIR}")
    print(f"[web_app] vpn cli: {VPN_CLI or '(none)'}")
    print(f"[web_app] vpn regions: {len(VPN_LOCATIONS)} loaded")
    if _IS_COMPILED and not args.no_browser:
        try:
            import webbrowser
            threading.Timer(1.0, lambda: webbrowser.open(url)).start()
        except Exception:
            pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n[web_app] bye.")


if __name__ == "__main__":
    main()
