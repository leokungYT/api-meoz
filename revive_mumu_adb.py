# -*- coding: utf-8 -*-
"""MuMu ADB Auto-Reviver (`REVIVE_MUMU_ADB.bat`).

Watches `mumu-revive-in/` (or staged paths), pushes `_LINE_COCOS_PREF_KEY.xml` to
every online MuMu emulator in parallel, launches LINE Rangers until `mainstate.png`
appears (auto-dismissing popups & rotating proxy on network errors, or optionally
waiting for manual login), then pulls the refreshed `_LINE_COCOS_PREF_KEY.xml`
back out into `help-xml/<original_filename>.xml`.
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from typing import Dict, List, Optional, Tuple
from urllib.parse import quote

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import cv2
import numpy as np

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import web_app
from lgrgs_api.client import guest as _guest
from lgrgs_api.client.api import LgrgsApi
from lgrgs_api.flows import runner
from src import config as src_cfg
from src.automation import proxy_bridge as _pb
from src.automation.proxy_bridge import is_enabled as _pb_enabled, rotate_for_device as _pb_rotate
from src.imaging import ImgSearchADB, ImgSearchADB_multi

ADB_EXE = os.path.join(ROOT, "bin", "adb", "adb.exe")
if not os.path.isfile(ADB_EXE):
    ADB_EXE = "adb"

PKG = "com.linecorp.LGRGS"
ACT = "com.linecorp.LGRGS/.LineRangersAdr"
PREFS_REMOTE = f"/data/data/{PKG}/shared_prefs/_LINE_COCOS_PREF_KEY.xml"
MUMU_IN_DIR = os.path.join(ROOT, "mumu-revive-in")

PIC_MAINSTATE = os.path.join(ROOT, "bin", "pic", "mainstate.png")
PIC_AUTHFAIL = os.path.join(ROOT, "bin", "pic", "authfail.png")
PIC_APPLE4 = os.path.join(ROOT, "bin", "pic", "apple_th4.png")
PIC_SALE = os.path.join(ROOT, "bin", "pic", "sale.png")
PIC_CHECK = os.path.join(ROOT, "bin", "pic", "check.png")
PIC_REFRESH = os.path.join(ROOT, "bin", "pic", "refresh.png")
PIC_RETRY = os.path.join(ROOT, "bin", "pic", "retry.png")
PIC_UNKNOWN = os.path.join(ROOT, "bin", "pic", "unknow_error.png")

_DISMISS_PICS = (
    os.path.join(ROOT, "bin", "pic", "ok1.png"),
    os.path.join(ROOT, "bin", "pic", "ok2.png"),
    os.path.join(ROOT, "bin", "pic", "ok3.png"),
    os.path.join(ROOT, "bin", "pic", "ok4.png"),
    os.path.join(ROOT, "bin", "pic", "ok5.png"),
    os.path.join(ROOT, "bin", "pic", "ok7.png"),
    os.path.join(ROOT, "bin", "pic", "okbrown.png"),
    os.path.join(ROOT, "bin", "pic", "oklogin.png"),
    os.path.join(ROOT, "bin", "pic", "accept.png"),
    os.path.join(ROOT, "bin", "pic", "accept2.png"),
    os.path.join(ROOT, "bin", "pic", "acceptall.png"),
    os.path.join(ROOT, "bin", "pic", "agree.png"),
    os.path.join(ROOT, "bin", "pic", "allterm.png"),
    os.path.join(ROOT, "bin", "pic", "close_adv.png"),
    os.path.join(ROOT, "bin", "pic", "X.png"),
    os.path.join(ROOT, "bin", "pic", "X1.png"),
    os.path.join(ROOT, "bin", "pic", "X2.png"),
    os.path.join(ROOT, "bin", "pic", "Xdowload.png"),
    os.path.join(ROOT, "bin", "pic", "DSTD.png"),
    os.path.join(ROOT, "bin", "pic", "skip.png"),
    os.path.join(ROOT, "bin", "pic", "skip1.png"),
    os.path.join(ROOT, "bin", "pic", "pop1.png"),
    os.path.join(ROOT, "bin", "pic", "pop2.png"),
    os.path.join(ROOT, "bin", "pic", "pop3.png"),
    os.path.join(ROOT, "bin", "pic", "pop4.png"),
    os.path.join(ROOT, "bin", "pic", "pop5.png"),
    os.path.join(ROOT, "bin", "pic", "bonus_ok.png"),
    os.path.join(ROOT, "bin", "pic", "bonus_ok2.png"),
    os.path.join(ROOT, "bin", "pic", "exit_note.png"),
    os.path.join(ROOT, "bin", "pic", "retry.png"),
)

_POPUP_TAPS = (
    (os.path.join(ROOT, "bin", "pic", "apple_th2.png"), (892, 482)),
    (os.path.join(ROOT, "bin", "pic", "apple.png"), (892, 482)),
    (os.path.join(ROOT, "bin", "pic", "apple_th3.png"), (478, 406)),
    (os.path.join(ROOT, "bin", "pic", "endgame.png"), (407, 358)),
    (os.path.join(ROOT, "bin", "pic", "comeback.png"), (841, 47)),
    (os.path.join(ROOT, "bin", "pic", "exit_note.png"), (923, 35)),
    (os.path.join(ROOT, "bin", "pic", "Puzzleok.png"), (477, 431)),
)

_SEVEN_DAY_PICS = (
    os.path.join(ROOT, "bin", "pic", "7days.png"),
    os.path.join(ROOT, "bin", "pic", "7days1.png"),
    os.path.join(ROOT, "bin", "pic", "7days2.png"),
    os.path.join(ROOT, "bin", "pic", "7daystop.png"),
    os.path.join(ROOT, "bin", "pic", "7daystop2.png"),
)

_WEBSHARE_FALLBACK_IPS = (
    "23.81.42.155", "23.81.44.13", "72.46.86.41", "72.46.86.5",
    "23.106.231.9", "173.234.67.227", "23.81.44.12", "180.149.230.245",
)
_WEBSHARE_PORT_CACHE: Dict[Tuple[str, str], int] = {}


def clean_webshare_base_user(user: str) -> str:
    """Strip `-1..-99999` or `-rotate` suffix from a Webshare username (LGR/login.py style)."""
    u = str(user or "").strip()
    if not u:
        return ""
    return re.sub(r"-(?:rotate|\d+)$", "", u, flags=re.IGNORECASE).strip()


def resolve_webshare_backbone_ips() -> List[str]:
    """Resolve `p.webshare.io` A-records with hardcoded LGR fallback IPs."""
    import socket as _sock
    ips: List[str] = []
    try:
        for info in _sock.getaddrinfo("p.webshare.io", 80, _sock.AF_INET, _sock.SOCK_STREAM):
            ip = info[4][0]
            if ip and ip not in ips:
                ips.append(ip)
    except Exception:
        pass
    return ips if ips else list(_WEBSHARE_FALLBACK_IPS)


def pick_best_webshare_port(username: str, password: str, ip_index: int = 1, timeout_sec: float = 3.5) -> int:
    """Parallel-probe Webshare Backbone ports (3128, 9999, 80) via real CONNECT (LGR/login.py style)."""
    import base64 as _b64
    import concurrent.futures as _cf
    import socket as _sock

    u = clean_webshare_base_user(username)
    p = str(password or "").strip()
    if not u or not p:
        return 3128
    ck = (u, p)
    if ck in _WEBSHARE_PORT_CACHE:
        return _WEBSHARE_PORT_CACHE[ck]

    tok = _b64.b64encode(f"{u}-{max(1, int(ip_index))}:{p}".encode("utf-8")).decode("ascii")
    req = (
        "CONNECT rangers-api.line-apps.com:443 HTTP/1.1\r\n"
        "Host: rangers-api.line-apps.com:443\r\n"
        f"Proxy-Authorization: Basic {tok}\r\n\r\n"
    ).encode("ascii")

    def _probe(port: int):
        t0 = time.monotonic()
        s = None
        try:
            s = _sock.create_connection(("p.webshare.io", port), timeout=timeout_sec)
            s.settimeout(timeout_sec)
            s.sendall(req)
            first = s.recv(512).decode("latin-1", "replace").split("\r\n", 1)[0]
            if " 200 " in first:
                return port, int((time.monotonic() - t0) * 1000)
        except Exception:
            pass
        finally:
            if s is not None:
                try:
                    s.close()
                except OSError:
                    pass
        return None

    hits = {}
    with _cf.ThreadPoolExecutor(max_workers=3) as ex:
        for res in ex.map(_probe, (3128, 9999, 80)):
            if res:
                hits[res[0]] = res[1]
    for pref in (3128, 9999, 80):
        if pref in hits:
            _WEBSHARE_PORT_CACHE[ck] = pref
            return pref
    return 3128


def build_webshare_backbone_lines(
    username: str,
    password: str,
    *,
    ip_start: int = 1,
    ip_count: int = 1000,
    port: int = 0,
) -> List[str]:
    """Generate `http://<base_user>-<i>:<pass>@<resolved_ip>:<port>` lines (LGR/login.py Backbone style)."""
    from urllib.parse import quote as _q
    u = clean_webshare_base_user(username)
    p = str(password or "").strip()
    if not u or not p:
        return []
    st = max(1, int(ip_start or 1))
    cnt = max(1, min(5000, int(ip_count or 1000)))
    use_port = int(port) if int(port or 0) > 0 else pick_best_webshare_port(u, p, ip_index=st)
    ips = resolve_webshare_backbone_ips()
    uq, pq = _q(u, safe="-._~"), _q(p, safe="-._~")
    return [f"http://{uq}-{i}:{pq}@{ips[(i - st) % len(ips)]}:{use_port}" for i in range(st, st + cnt)]


def login_cfg_path() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(src_cfg.PROXY_LIST_PATH)), "mumu_login_config.json")


def default_login_cfg() -> dict:
    cfg = {
        "direct_game_only": False,
        "username": "",
        "password": "",
        "ip_start": 1,
        "ip_count": 1000,
        "ws_port": 0,
        "api_key": "",
        "custom_text": "",
        "black_screen_timeout": 8,
        "wait_sec": 120,
        "max_net_swaps": 5,
        "claim_7day": False,
        "wait_manual": False,
        "fast_pull_on_refresh": True,
        "skip_auth404": True,
    }
    lgr_cfg = os.path.join(os.path.dirname(ROOT), "LGR", "configmain.json")
    if os.path.isfile(lgr_cfg):
        try:
            with open(lgr_cfg, "r", encoding="utf-8", errors="replace") as fh:
                d = json.load(fh)
            if isinstance(d, dict):
                cfg["username"] = clean_webshare_base_user(d.get("webshare_username") or "")
                cfg["password"] = str(d.get("webshare_password") or "").strip()
                cfg["ip_start"] = max(1, int(d.get("webshare_ip_start") or 1))
                cfg["ip_count"] = max(1, min(5000, int(d.get("webshare_ip_count") or 1000)))
                cfg["black_screen_timeout"] = max(0, int(d.get("black_screen_timeout") or 8))
                cfg["claim_7day"] = bool(int(d.get("7day") or 0))
        except Exception:
            pass
    return cfg


def load_mumu_login_config() -> dict:
    p = login_cfg_path()
    base = default_login_cfg()
    if os.path.isfile(p):
        try:
            with open(p, "r", encoding="utf-8") as fh:
                d = json.load(fh)
            if isinstance(d, dict):
                base.update(d)
        except Exception:
            pass
    return base


def save_mumu_login_config(updates: dict) -> dict:
    cur = load_mumu_login_config()
    cur.update(updates)
    p = login_cfg_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as fh:
        json.dump(cur, fh, ensure_ascii=False, indent=2)
    return cur


def build_proxy_pool_text(
    custom_text: str,
    username: str,
    password: str,
    ip_start: int = 1,
    ip_count: int = 1000,
    ws_port: int = 0,
) -> Tuple[str, str, str, int]:
    """Build Webshare Backbone lines (`user-1..N`) or normalize user-supplied `custom_text`."""
    u = clean_webshare_base_user(username)
    pw = (password or "").strip()
    raw_lines = [
        ln.strip() for ln in (custom_text or "").splitlines()
        if ln.strip() and not ln.strip().startswith(("#", ";"))
    ]
    parsed_pairs = [(ln, _pb.parse_proxy_line(ln)) for ln in raw_lines]
    valid_pairs = [(ln, sp) for ln, sp in parsed_pairs if sp is not None]

    if valid_pairs:
        out_lines: List[str] = []
        uq, pq = quote(u, safe="-._~"), quote(pw, safe="-._~")
        for idx, (ln, spec) in enumerate(valid_pairs):
            if not spec.user and u and pw:
                user_part = f"{uq}-{max(1, int(ip_start or 1)) + idx}" if "webshare.io" in spec.host.lower() else uq
                out_lines.append(f"{spec.scheme}://{user_part}:{pq}@{spec.host}:{spec.port}")
            else:
                out_lines.append(ln)
        return ("\n".join(out_lines) + "\n"), u, pw, len(out_lines)

    if u and pw:
        bb_lines = build_webshare_backbone_lines(
            u, pw, ip_start=ip_start, ip_count=ip_count, port=ws_port
        )
        return ("\n".join(bb_lines) + ("\n" if bb_lines else "")), u, pw, len(bb_lines)

    return "", u, pw, 0


def sync_backbone_proxy_file() -> None:
    """Replace stale single `p.webshare.io:80` or empty `proxy.txt` with full Webshare Backbone pool."""
    try:
        lc = load_mumu_login_config()
        if lc.get("direct_game_only") or lc.get("custom_text") or not (lc.get("username") and lc.get("password")):
            return
        cur_txt = ""
        try:
            with open(src_cfg.PROXY_LIST_PATH, "r", encoding="utf-8", errors="replace") as fh:
                cur_txt = fh.read()
        except OSError:
            pass
        cur_specs = _pb.parse_proxy_list(cur_txt)
        is_stale_single = len(cur_specs) <= 1 and (
            not cur_specs or ("webshare.io" in cur_specs[0].host.lower() and not re.search(r"-\d+$", cur_specs[0].user))
        )
        if is_stale_single:
            norm_text, _, _, cnt = build_proxy_pool_text(
                "", lc["username"], lc["password"],
                int(lc.get("ip_start") or 1), int(lc.get("ip_count") or 1000), int(lc.get("ws_port") or 0),
            )
            if cnt > 0:
                _pb.save_proxy_settings({"enabled": "1"}, proxy_list_text=norm_text)
                print(f"[Webshare] Auto-built {cnt} Backbone proxies into proxy.txt", flush=True)
    except Exception:
        pass


def _nowin():
    if os.name == "nt":
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        return si
    return None


def _adb(serial: Optional[str], args: List[str], timeout: float = 20.0) -> subprocess.CompletedProcess:
    cmd = [ADB_EXE] + (["-s", serial] if serial else []) + args
    return subprocess.run(cmd, capture_output=True, timeout=timeout, startupinfo=_nowin())


def _serial_sort_key(serial: str) -> tuple:
    m = re.match(r"^127\.0\.0\.1:(\d+)$", serial)
    if m:
        p = int(m.group(1))
        if p >= 16384 and (p - 16384) % 32 == 0:
            return (0, p)
        return (1, p)
    if serial.startswith("127.0.0.1:"):
        return (2, 0)
    return (3, 0)


def _serial_matches_mode(serial: str, mode: str) -> bool:
    mode = (mode or "auto").strip().lower()
    if mode == "16xxx":
        m = re.match(r"^127\.0\.0\.1:(\d+)$", serial)
        return bool(m and int(m.group(1)) >= 16384 and (int(m.group(1)) - 16384) % 32 == 0)
    if mode == "555x":
        m = re.match(r"^127\.0\.0\.1:(\d+)$", serial)
        return bool(m and 5550 <= int(m.group(1)) < 16384)
    if mode == "emulator":
        return serial.startswith("emulator-")
    return True


def discover_mumu_devices(mode: str = "auto") -> List[str]:
    """Find and connect running MuMu 12 ADB devices (`127.0.0.1:16384+`).

    ``mode`` controls which ADB serial format to return:
    - ``auto`` (default): deduplicate by ``boot_id`` preferring ``127.0.0.1:16384+``
    - ``16xxx``: only ``127.0.0.1:16384+`` (deduped by ``boot_id``)
    - ``555x``: only ``127.0.0.1:555x`` aliases (deduped by ``boot_id``)
    - ``emulator``: only ``emulator-*`` aliases (deduped by ``boot_id``)
    - ``all``: return every online serial without deduplication
    """
    ports: List[int] = []
    try:
        out = subprocess.check_output("netstat -an -p tcp", shell=True, text=True, timeout=5, startupinfo=_nowin())
        for m in re.finditer(r"127\.0\.0\.1:(\d+)\s+\S+\s+LISTENING", out):
            p = int(m.group(1))
            if p >= 16384 and (p - 16384) % 32 == 0:
                ports.append(p)
    except Exception:
        pass
    for p in sorted(set(ports))[:16]:
        try:
            _adb(None, ["connect", f"127.0.0.1:{p}"], timeout=3.0)
        except Exception:
            pass

    candidates: List[str] = []
    try:
        res = _adb(None, ["devices"], timeout=5.0)
        txt = res.stdout.decode("utf-8", "replace")
        for line in txt.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[1] == "device" and "7555" not in parts[0] and ":5555" not in parts[0]:
                if _serial_matches_mode(parts[0], mode):
                    candidates.append(parts[0])
    except Exception:
        pass

    sorted_cands = sorted(set(candidates), key=_serial_sort_key)
    if (mode or "auto").strip().lower() == "all":
        return sorted_cands

    # MuMu exposes aliases like 127.0.0.1:16416 + 127.0.0.1:5557 + emulator-5556 for one VM.
    # Keep one canonical serial per Android boot_id.
    seen_boots: set = set()
    online: List[str] = []
    for serial in sorted_cands:
        boot_id = ""
        try:
            br = _adb(serial, ["shell", "cat /proc/sys/kernel/random/boot_id"], timeout=4.0)
            if br.returncode == 0:
                boot_id = br.stdout.decode("utf-8", "replace").strip()
        except Exception:
            boot_id = ""
        if boot_id:
            if boot_id in seen_boots:
                continue
            seen_boots.add(boot_id)
        online.append(serial)
    return online


def _screencap_bgr(serial: str) -> Optional[np.ndarray]:
    """Grab a fast PNG screencap over ADB stdout without writing temp files to sdcard."""
    try:
        r = _adb(serial, ["exec-out", "screencap", "-p"], timeout=10.0)
        if r.returncode != 0 or not r.stdout:
            return None
        arr = np.frombuffer(r.stdout, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        return img
    except Exception:
        return None


def _tap(serial: str, x: int, y: int) -> None:
    try:
        _adb(serial, ["shell", "input", "tap", str(int(x)), str(int(y))], timeout=5.0)
    except Exception:
        pass


def _swipe(serial: str, x1: int, y1: int, x2: int, y2: int, duration: int = 300) -> None:
    try:
        _adb(serial, ["shell", "input", "swipe", str(int(x1)), str(int(y1)), str(int(x2)), str(int(y2)), str(int(duration))], timeout=6.0)
    except Exception:
        pass


def _is_terms_checked(img: np.ndarray, cx: int, cy: int) -> bool:
    h, w = img.shape[:2]
    x1, x2 = max(0, cx - 12), min(w, cx + 12)
    y1, y2 = max(0, cy - 12), min(h, cy + 12)
    if x2 <= x1 or y2 <= y1:
        return False
    patch = img[y1:y2, x1:x2]
    b, g, r = patch[:, :, 0].astype(np.int32), patch[:, :, 1].astype(np.int32), patch[:, :, 2].astype(np.int32)
    return int(np.sum((g - r > 35) & (g - b > 40) & (g > 110) & (b < 120))) >= 12


def _is_terms_teal(img: np.ndarray, cx: int, cy: int) -> bool:
    h, w = img.shape[:2]
    x1, x2 = max(0, cx - 12), min(w, cx + 12)
    y1, y2 = max(0, cy - 12), min(h, cy + 12)
    if x2 <= x1 or y2 <= y1:
        return False
    patch = img[y1:y2, x1:x2]
    b, g, r = patch[:, :, 0].astype(np.int32), patch[:, :, 1].astype(np.int32), patch[:, :, 2].astype(np.int32)
    return int(np.sum((b > 110) & (g > 140) & (r < 110))) >= 20


def _find_unchecked_terms_boxes(img: np.ndarray, allow_fallback: bool = False) -> List[Tuple[int, int]]:
    h, w = img.shape[:2]
    x_min, y_min, y_max = int(w * 0.62), int(h * 0.14), h - 4
    cands: List[Tuple[int, int]] = []
    for fn, thr in (("check-l1.png", 0.80), ("Terms4.png", 0.75), ("Terms2.png", 0.76), ("Terms.png", 0.76)):
        tp = os.path.join(ROOT, "bin", "pic", fn)
        if not os.path.isfile(tp):
            continue
        for cx, cy in ImgSearchADB_multi(img, tp, thr):
            if not (x_min <= cx <= w and y_min <= cy <= y_max):
                continue
            if _is_terms_checked(img, cx, cy) or _is_terms_teal(img, cx, cy):
                continue
            if all(abs(cy - py) >= 20 for _, py in cands):
                cands.append((cx, cy))
    if not cands and allow_fallback:
        for fx, fy in ((925, 177), (925, 336), (925, 423), (925, 510)):
            cx, cy = int(round(fx * w / 960.0)), int(round(fy * h / 540.0))
            if _is_terms_checked(img, cx, cy) or _is_terms_teal(img, cx, cy):
                continue
            patch = img[max(0, cy - 12):min(h, cy + 12), max(0, cx - 12):min(w, cx + 12)]
            if patch.size and int(np.sum(np.min(patch, axis=2) < 220)) >= 20:
                cands.append((cx, cy))
    cands.sort(key=lambda p: p[1])
    return cands


def _find_agree_btn(img: np.ndarray) -> List[Tuple[int, int]]:
    for fn, thr in (("check-l4.png", 0.78), ("agree.png", 0.80)):
        tp = os.path.join(ROOT, "bin", "pic", fn)
        if os.path.isfile(tp):
            pos = ImgSearchADB(img, tp, thr)
            if pos:
                return pos
    return []


def _handle_terms_screen(serial: str, img: np.ndarray) -> bool:
    """Step order: refresh/check if popup, then tick all Terms boxes, Agree (`check-l4`/`agree`), then OK."""
    dismissed_fail = False
    cur = img
    for _ in range(2):
        fpos = ImgSearchADB(cur, os.path.join(ROOT, "bin", "pic", "failterm.png"), 0.85) or ImgSearchADB(
            cur, os.path.join(ROOT, "bin", "pic", "Mterm.png"), 0.85
        )
        if not fpos:
            break
        fx, fy = int(fpos[0][0]), int(fpos[0][1])
        h, w = cur.shape[:2]
        x1, x2 = max(0, fx + 250), min(w, fx + 450)
        y1, y2 = max(0, fy + 15), min(h, fy + 85)
        cx, cy = fx + 360, fy + 46
        if x2 > x1 and y2 > y1:
            sub = cur[y1:y2, x1:x2]
            b, g, r = sub[:, :, 0].astype(np.int32), sub[:, :, 1].astype(np.int32), sub[:, :, 2].astype(np.int32)
            ys, xs = np.where((g - r > 35) & (g - b > 40) & (g > 110) & (b < 120))
            if len(xs) >= 10:
                cx = x1 + (int(xs.min()) + int(xs.max())) // 2
                cy = y1 + (int(ys.min()) + int(ys.max())) // 2
        _tap(serial, cx, cy)
        time.sleep(0.6)
        dismissed_fail = True
        nxt = _screencap_bgr(serial)
        if nxt is not None:
            cur = nxt
        else:
            break

    p_line = os.path.join(ROOT, "bin", "pic", "Linegame.png")
    p_terms = os.path.join(ROOT, "bin", "pic", "Terms.png")
    p_l1 = os.path.join(ROOT, "bin", "pic", "check-l1.png")
    on_terms = bool(
        dismissed_fail
        or (os.path.isfile(p_line) and ImgSearchADB(cur, p_line, 0.85))
        or (os.path.isfile(p_terms) and ImgSearchADB(cur, p_terms, 0.80))
        or (os.path.isfile(p_l1) and ImgSearchADB(cur, p_l1, 0.82))
        or _find_agree_btn(cur)
    )
    if not on_terms:
        return False

    h, w = cur.shape[:2]
    sx1, sy_top, sy_bot = int(round(597 * w / 960.0)), int(round(150 * h / 540.0)), int(round(447 * h / 540.0))
    sx2 = int(round(588 * w / 960.0))
    if dismissed_fail:
        _swipe(serial, sx2, sy_top, sx1, sy_bot, 300)
        time.sleep(0.7)
        nxt = _screencap_bgr(serial)
        if nxt is not None:
            cur = nxt

    agree_pos = _find_agree_btn(cur)
    for _ in range(2):
        boxes = _find_unchecked_terms_boxes(cur, allow_fallback=not bool(agree_pos))
        if not boxes:
            break
        for cx, cy in boxes:
            _tap(serial, cx, cy)
            time.sleep(0.35)
        nxt = _screencap_bgr(serial)
        if nxt is not None:
            cur = nxt
        else:
            break

    agree_pos = _find_agree_btn(cur)
    if not agree_pos:
        _swipe(serial, sx1, sy_bot, sx2, sy_top, 300)
        time.sleep(0.8)
        nxt = _screencap_bgr(serial)
        if nxt is not None:
            cur = nxt
            for cx, cy in _find_unchecked_terms_boxes(cur, allow_fallback=False):
                _tap(serial, cx, cy)
                time.sleep(0.35)
            nxt2 = _screencap_bgr(serial)
            if nxt2 is not None:
                cur = nxt2
            agree_pos = _find_agree_btn(cur)

    if agree_pos:
        _tap(serial, agree_pos[0][0], agree_pos[0][1])
    else:
        _tap(serial, int(round(425 * w / 960.0)), int(round(430 * h / 540.0)))
    time.sleep(0.9)

    # Confirm post-Agree OK modal (`check-ok1` / `fikcheck` / `ok1`) if it appears
    nxt3 = _screencap_bgr(serial)
    if nxt3 is not None:
        for ok_fn in ("check-ok1.png", "fikcheck.png", "fixokk.png", "ok1.png"):
            ok_p = os.path.join(ROOT, "bin", "pic", ok_fn)
            if os.path.isfile(ok_p):
                ok_pos = ImgSearchADB(nxt3, ok_p, 0.80)
                if ok_pos:
                    _tap(serial, ok_pos[0][0], ok_pos[0][1])
                    time.sleep(0.6)
                    break
    return True


def _tap_check_and_confirm(serial: str, short: str, _emit, chk_pos) -> None:
    _emit(f"[{serial}] ✓ {short}: กด Check แล้วรอขั้นตอนถัดไป")
    _tap(serial, chk_pos[0][0], chk_pos[0][1])
    time.sleep(1.0)
    aft = _screencap_bgr(serial)
    if aft is not None:
        if os.path.isfile(PIC_AUTHFAIL) and ImgSearchADB(aft, PIC_AUTHFAIL, 0.85):
            return
        for ok_fn in ("fikcheck.png", "fixokk.png", "ok1.png"):
            p_ok = os.path.join(ROOT, "bin", "pic", ok_fn)
            if os.path.isfile(p_ok):
                fpos = ImgSearchADB(aft, p_ok, 0.80)
                if fpos:
                    _tap(serial, fpos[0][0], fpos[0][1])
                    time.sleep(0.5)
                    break


def _run_refresh_check_seq(serial: str, short: str, _emit) -> bool:
    """Click `check.png` directly if visible under authfail, else `refresh.png` -> `check.png`."""
    cur = _screencap_bgr(serial)
    if cur is None:
        return False
    direct_chk = (
        (ImgSearchADB(cur, PIC_CHECK, 0.82) if os.path.isfile(PIC_CHECK) else [])
        or (ImgSearchADB(cur, PIC_RETRY, 0.82) if os.path.isfile(PIC_RETRY) else [])
    )
    if direct_chk:
        _tap_check_and_confirm(serial, short, _emit, direct_chk)
        return True
    rpos = ImgSearchADB(cur, PIC_REFRESH, 0.80) if os.path.isfile(PIC_REFRESH) else []
    if not rpos:
        return False
    _emit(f"[{serial}] ↻ {short}: กด Refresh -> Check...")
    _tap(serial, rpos[0][0], rpos[0][1])
    time.sleep(1.5)
    chk_deadline = time.time() + 12.0
    while time.time() < chk_deadline:
        sub_img = _screencap_bgr(serial)
        if sub_img is None:
            time.sleep(0.6)
            continue
        if os.path.isfile(PIC_AUTHFAIL) and ImgSearchADB(sub_img, PIC_AUTHFAIL, 0.85):
            return True
        chk_pos = (
            (ImgSearchADB(sub_img, PIC_CHECK, 0.82) if os.path.isfile(PIC_CHECK) else [])
            or (ImgSearchADB(sub_img, PIC_RETRY, 0.82) if os.path.isfile(PIC_RETRY) else [])
        )
        if chk_pos:
            _tap_check_and_confirm(serial, short, _emit, chk_pos)
            return True
        time.sleep(0.7)
    return True


def _push_xml(serial: str, local_xml: str) -> bool:
    tmp_remote = "/sdcard/temp_revive_in.xml"
    r1 = _adb(serial, ["push", local_xml, tmp_remote], timeout=15.0)
    if r1.returncode != 0:
        return False
    r2 = _adb(
        serial,
        ["shell", f"su -c 'mkdir -p /data/data/{PKG}/shared_prefs && chmod 777 /data/data/{PKG}/shared_prefs && cp {tmp_remote} {PREFS_REMOTE} && chmod 660 {PREFS_REMOTE} && rm -f {tmp_remote}'"],
        timeout=10.0,
    )
    return r2.returncode == 0


def _read_remote_xml_text(serial: str) -> str:
    """Quickly read remote `_LINE_COCOS_PREF_KEY.xml` over `su -c cat` to detect rotated `LF_AC`."""
    try:
        r = _adb(serial, ["shell", f"su -c 'cat {PREFS_REMOTE}'"], timeout=4.0)
        if r.returncode == 0 and r.stdout:
            return r.stdout.decode("utf-8", "replace")
    except Exception:
        pass
    return ""


def _pull_xml(serial: str, local_dest: str) -> bool:
    tmp_remote = "/sdcard/temp_revive_out.xml"
    r1 = _adb(serial, ["shell", f"su -c 'cp {PREFS_REMOTE} {tmp_remote} && chmod 644 {tmp_remote}'"], timeout=10.0)
    if r1.returncode != 0:
        return False
    r2 = _adb(serial, ["pull", tmp_remote, local_dest], timeout=15.0)
    if r2.returncode != 0 or not os.path.isfile(local_dest):
        return False
    try:
        root = ET.parse(local_dest).getroot()
        return root.tag == "map" and len(root) > 0
    except Exception:
        return False


def _clear_mumu_proxy(serial: str) -> None:
    """Remove any stale Android http_proxy setting so direct connections work when proxy is off."""
    try:
        _adb(
            serial,
            ["shell", "settings put global http_proxy :0; settings delete global http_proxy; settings delete global global_http_proxy_host; settings delete global global_http_proxy_port"],
            timeout=5.0,
        )
    except Exception:
        pass


def _rotate_mumu_proxy(serial: str, reason: str, proxy_pool: List[str], idx_ref: List[int], log_fn=None) -> None:
    """Rotate MuMu proxy via proxy_bridge (if enabled), ExpressVPN, plain HTTP proxy, or clear when disabled."""
    def _emit(m: str) -> None:
        if log_fn is not None:
            log_fn(m)
        else:
            print(m, flush=True)

    if _pb_enabled():
        try:
            chosen = _pb_rotate(serial, reason=reason, force=True)
            if chosen:
                _emit(f"[{serial}] 🌐 ProxyBridge -> {chosen}")
                return
        except Exception:
            pass
    # Fallback: non-auth host:port proxy via Android global setting
    plain = [px for px in proxy_pool if "@" not in px and px.startswith("http://")]
    if plain:
        pick = plain[idx_ref[0] % len(plain)]
        idx_ref[0] += 1
        hp = pick.split("://", 1)[-1].strip("/")
        try:
            _adb(serial, ["shell", "settings", "put", "global", "http_proxy", hp], timeout=5.0)
            _emit(f"[{serial}] 🌐 ADB http_proxy -> {hp}")
            return
        except Exception:
            pass
    if web_app.VPN_CLI:
        web_app._rotate_ip(f"mumu_revive:{serial}:{reason}")
        return
    if not _pb_enabled():
        _clear_mumu_proxy(serial)


def _verify_api_snapshot(xml_path: str, proxy_bal) -> Tuple[str, int, int]:
    """Quick HTTP `/home` check after MuMu login to read rsn/level/ruby (auto-swapping proxies on net errors)."""
    with open(xml_path, "r", encoding="utf-8", errors="replace") as fh:
        parsed = web_app._parse_pref_xml(fh.read())
    if not parsed:
        return "", 0, 0
    px = proxy_bal.acquire() if proxy_bal is not None else None
    try:
        max_try = 4 if proxy_bal is not None else 1
        for att in range(max_try):
            try:
                api = LgrgsApi(proxy=px, timeout=12.0, retries=0 if proxy_bal else 1)
                api.load_cookies({"LF_AC": parsed["LF_AC"], "guestCookie": parsed["LF_AC"], "udid": parsed["udid"]})
                home = api.call("GET", "/home")
                pl = (home or {}).get("player") or {}
                if proxy_bal is not None and px:
                    proxy_bal.report_ok(px)
                return str(pl.get("rsn") or ""), int(pl.get("level") or 0), web_app._extract_ruby_balance(home or {})
            except Exception as exc:
                if proxy_bal is not None and att < max_try - 1 and (web_app._is_ipban(exc) or web_app._is_transient(exc)):
                    px = proxy_bal.swap(px, failed=True)
                    continue
                return "", 0, 0
    finally:
        if proxy_bal is not None and px:
            proxy_bal.release(px)
    return "", 0, 0


def check_xml_auth404(xml_path: str, proxy_bal=None) -> Tuple[bool, str]:
    """Return ``(True, reason)`` iff ``/home`` answers 401, Trident ``guest_check`` answers 404,
    AND ``cc + guestCookie`` ``/v12.4/login`` also answers 401.

    Conservative by design: legacy/pre-Trident XMLs that succeed via ``cc + guestCookie``
    (e.g. ``808ccc62``, ``208aae08``) are kept as alive, and transient errors never skip.
    """
    try:
        with open(xml_path, "r", encoding="utf-8", errors="replace") as fh:
            parsed = web_app._parse_pref_xml(fh.read())
    except OSError:
        return False, ""
    if not parsed or not parsed.get("udid"):
        return False, ""

    udid = str(parsed["udid"])
    lf_ac = str(parsed.get("LF_AC") or "")
    nation = str(parsed.get("nation") or "TH")
    px = proxy_bal.acquire() if proxy_bal is not None else None
    try:
        max_try = 4 if proxy_bal is not None else 1
        got_401 = False
        for att in range(max_try):
            try:
                api = LgrgsApi(proxy=px, timeout=10.0, retries=0 if proxy_bal else 1)
                api.load_cookies({"LF_AC": lf_ac, "guestCookie": lf_ac, "udid": udid})
                api.call("GET", "/home")
                if proxy_bal is not None and px:
                    proxy_bal.report_ok(px)
                return False, ""
            except Exception as exc:
                es = str(exc)
                if "401" in es:
                    if proxy_bal is not None and px:
                        proxy_bal.report_ok(px)
                    got_401 = True
                    break
                if proxy_bal is not None and att < max_try - 1 and (web_app._is_ipban(exc) or web_app._is_transient(exc)):
                    px = proxy_bal.swap(px, failed=True)
                    continue
                return False, ""
        if not got_401:
            return False, ""

        trident_404 = False
        for att in range(max_try):
            try:
                _guest.guest_check(udid, timeout=12.0, proxy=px)
                if proxy_bal is not None and px:
                    proxy_bal.report_ok(px)
                return False, ""
            except _guest.GuestError as gexc:
                gs = str(gexc)
                if "AUTH_404" in gs or "404" in gs or "Not exists user" in gs:
                    if proxy_bal is not None and px:
                        proxy_bal.report_ok(px)
                    trident_404 = True
                    break
                if proxy_bal is not None and att < max_try - 1:
                    px = proxy_bal.swap(px, failed=True)
                    continue
                return False, ""
            except Exception:
                if proxy_bal is not None and att < max_try - 1:
                    px = proxy_bal.swap(px, failed=True)
                    continue
                return False, ""
        if not trident_404 or not lf_ac:
            return False, ""

        # Verify cc + guestCookie path before concluding account is dead
        for att in range(max_try):
            try:
                _guest.guest_login_cookie_combo(lf_ac, udid, nation_code=nation, timeout=12.0, proxy=px)
                if proxy_bal is not None and px:
                    proxy_bal.report_ok(px)
                return False, ""
            except _guest.GuestError as cexc:
                cs = str(cexc)
                if "401" in cs:
                    if proxy_bal is not None and px:
                        proxy_bal.report_ok(px)
                    return True, "AUTH_404: 401 ทั้ง Trident และ cc+guestCookie (ถูกขาย/ลบแล้ว)"
                if proxy_bal is not None and att < max_try - 1:
                    px = proxy_bal.swap(px, failed=True)
                    continue
                return False, ""
            except Exception:
                if proxy_bal is not None and att < max_try - 1:
                    px = proxy_bal.swap(px, failed=True)
                    continue
                return False, ""
    finally:
        if proxy_bal is not None and px:
            proxy_bal.release(px)
    return False, ""


def revive_xml_via_api(
    xml_path: str,
    orig_name: str,
    proxy_bal=None,
) -> Tuple[str, str, Dict[str, object]]:
    """Try full HTTP revival without MuMu (`/home` -> `check/GUEST` -> `cc + guestCookie`).

    Returns ``(status, message, detail_dict)`` where ``status`` is ``"ok"``, ``"dead"``, or ``"need_mumu"``.
    """
    try:
        with open(xml_path, "r", encoding="utf-8", errors="replace") as fh:
            parsed = web_app._parse_pref_xml(fh.read())
    except OSError:
        return "need_mumu", "อ่านไฟล์ไม่สำเร็จ", {}
    if not parsed or not parsed.get("udid"):
        return "need_mumu", "ไม่มี UDID ในไฟล์ XML", {}

    udid = str(parsed["udid"])
    lf_ac = str(parsed.get("LF_AC") or "")
    nation = str(parsed.get("nation") or "TH")
    px = proxy_bal.acquire() if proxy_bal is not None else None
    try:
        max_try = 4 if proxy_bal is not None else 1
        got_401 = False
        for att in range(max_try):
            try:
                api = LgrgsApi(proxy=px, timeout=12.0, retries=0 if proxy_bal else 1)
                api.load_cookies({"LF_AC": lf_ac, "guestCookie": lf_ac, "udid": udid})
                home = api.call("GET", "/home")
                pl = (home or {}).get("player") or {}
                rsn = str(pl.get("rsn") or "")
                lv = int(pl.get("level") or 0)
                rb = web_app._extract_ruby_balance(home or {})
                if proxy_bal is not None and px:
                    proxy_bal.report_ok(px)
                dest = web_app._save_help_xml_copy(xml_path, orig_name, udid, xid=f"api_{int(time.time())}")
                return "ok", f"session เดิมใช้ได้ ({rsn or '-'} LV{lv} 💎{rb})", {
                    "rsn": rsn, "level": lv, "ruby": rb, "help_path": dest,
                }
            except Exception as exc:
                if "401" in str(exc):
                    if proxy_bal is not None and px:
                        proxy_bal.report_ok(px)
                    got_401 = True
                    break
                if proxy_bal is not None and att < max_try - 1 and (web_app._is_ipban(exc) or web_app._is_transient(exc)):
                    px = proxy_bal.swap(px, failed=True)
                    continue
                return "need_mumu", f"เน็ต/API: {str(exc)[:60]}", {}

        if not got_401:
            return "need_mumu", "ไม่ทราบสถานะ", {}

        new_lf = ""
        login_res: Optional[Dict[str, object]] = None
        trident_404 = False
        for att in range(max_try):
            try:
                auth = _guest.guest_check(udid, timeout=12.0, proxy=px)
                if auth and auth.cc:
                    login_res = _guest.guest_login_cc(auth.cc, nation_code=nation, timeout=12.0, proxy=px)
                    new_lf = str((login_res or {}).get("lf_ac") or "").strip()
                    if proxy_bal is not None and px:
                        proxy_bal.report_ok(px)
                    break
                trident_404 = True
                break
            except _guest.GuestError as gexc:
                gs = str(gexc)
                if "AUTH_404" in gs or "404" in gs or "Not exists user" in gs:
                    if proxy_bal is not None and px:
                        proxy_bal.report_ok(px)
                    trident_404 = True
                    break
                if proxy_bal is not None and att < max_try - 1:
                    px = proxy_bal.swap(px, failed=True)
                    continue
                return "need_mumu", f"Trident: {gs[:60]}", {}
            except Exception as exc:
                if proxy_bal is not None and att < max_try - 1:
                    px = proxy_bal.swap(px, failed=True)
                    continue
                return "need_mumu", f"Trident เน็ต: {str(exc)[:60]}", {}

        if not new_lf and trident_404 and lf_ac:
            for att in range(max_try):
                try:
                    login_res = _guest.guest_login_cookie_combo(
                        lf_ac, udid, nation_code=nation, timeout=12.0, proxy=px
                    )
                    new_lf = str((login_res or {}).get("lf_ac") or "").strip()
                    if proxy_bal is not None and px:
                        proxy_bal.report_ok(px)
                    break
                except _guest.GuestError as cexc:
                    cs = str(cexc)
                    if "401" in cs:
                        if proxy_bal is not None and px:
                            proxy_bal.report_ok(px)
                        return "dead", "AUTH_404: 401 ทั้ง Trident และ cc+guestCookie (ถูกขาย/ลบแล้ว)", {}
                    if proxy_bal is not None and att < max_try - 1:
                        px = proxy_bal.swap(px, failed=True)
                        continue
                    return "need_mumu", f"login_combo: {cs[:60]}", {}
                except Exception as exc:
                    if proxy_bal is not None and att < max_try - 1:
                        px = proxy_bal.swap(px, failed=True)
                        continue
                    return "need_mumu", f"login_combo เน็ต: {str(exc)[:60]}", {}

        if not new_lf:
            return "need_mumu", "ยังไม่ได้ LF_AC ใหม่", {}

        tmp_fd, tmp_xml = tempfile.mkstemp(prefix="lgr_api_", suffix=".xml")
        os.close(tmp_fd)
        try:
            web_app._write_pref_xml_atomic(tmp_xml, udid, new_lf, nation=nation)
            rsn, lv, rb = _verify_api_snapshot(tmp_xml, proxy_bal)
            if not rsn and isinstance(login_res, dict):
                rsn = str(login_res.get("rsn") or "")
                lv = int(login_res.get("level") or 0)
            dest = web_app._save_help_xml_copy(tmp_xml, orig_name, udid, xid=f"api_{int(time.time())}")
        finally:
            try:
                os.remove(tmp_xml)
            except OSError:
                pass
        return "ok", f"ชุบ API สำเร็จ ({rsn or '-'} LV{lv} 💎{rb})", {
            "rsn": rsn, "level": lv, "ruby": rb, "help_path": dest,
        }
    finally:
        if proxy_bal is not None and px:
            proxy_bal.release(px)


def _move_unique(src: str, dest_dir: str) -> None:
    os.makedirs(dest_dir, exist_ok=True)
    base = os.path.basename(src)
    dst = os.path.join(dest_dir, base)
    if os.path.exists(dst):
        stem, ext = os.path.splitext(base)
        dst = os.path.join(dest_dir, f"{stem}_{int(time.time())}{ext}")
    try:
        shutil.move(src, dst)
    except OSError:
        pass


def _process_one_on_mumu(
    serial: str,
    item_path: str,
    orig_name: str,
    *,
    wait_sec: int,
    wait_manual: bool,
    proxy_pool: List[str],
    proxy_bal,
    proxy_idx: List[int],
    save_lock: threading.Lock,
    log_fn=None,
    stop_ev=None,
    detail_out: Optional[Dict[str, object]] = None,
    black_screen_timeout: int = 8,
    max_net_swaps: int = 5,
    claim_7day: bool = False,
    direct_only: bool = False,
    fast_pull_on_refresh: bool = True,
    skip_auth404: bool = False,
) -> Tuple[bool, str]:
    """Push one XML to MuMu, enter game (or fast-pull once LF_AC rotates & passes `/home`), save to `help-xml/`."""
    def _emit(m: str) -> None:
        if log_fn is not None:
            log_fn(m)
        else:
            print(m, flush=True)

    orig_parsed = None
    try:
        with open(item_path, "r", encoding="utf-8", errors="replace") as fh:
            orig_parsed = web_app._parse_pref_xml(fh.read())
    except OSError:
        pass
    orig_lf = str((orig_parsed or {}).get("LF_AC") or "")
    orig_udid = str((orig_parsed or {}).get("udid") or "")
    fast_pull = bool(fast_pull_on_refresh) and not bool(claim_7day)

    short = orig_name[:34]
    if skip_auth404:
        dead, dead_msg = check_xml_auth404(item_path, proxy_bal)
        if dead:
            _emit(f"[{serial}] 🧹 {short}: ข้ามก่อนเข้า MuMu — {dead_msg}")
            return False, dead_msg
    _emit(f"[{serial}] ▶ เข้าเกม: {short}")
    _adb(serial, ["shell", f"am force-stop {PKG}"], timeout=8.0)
    if direct_only:
        _clear_mumu_proxy(serial)
    else:
        _rotate_mumu_proxy(serial, "next_account", proxy_pool, proxy_idx, log_fn=log_fn)

    if not _push_xml(serial, item_path):
        return False, "adb push/su shared_prefs ไม่สำเร็จ"

    _adb(serial, ["shell", f"am start -n {ACT}"], timeout=10.0)
    deadline = time.time() + max(30, int(wait_sec))
    net_swaps = 0
    max_swaps = max(1, int(max_net_swaps or 5))
    auth_fails = 0
    entered_lobby = False
    recheck_launched = False
    black_since: Optional[float] = None
    seven_day_taps = 0
    idle_stuck_since: Optional[float] = None
    title_checks = 0
    last_xml_poll = time.monotonic()

    while time.time() < deadline:
        if stop_ev is not None and stop_ev.is_set():
            _adb(serial, ["shell", f"am force-stop {PKG}"], timeout=6.0)
            return False, "หยุดโดยผู้ใช้"
        img = _screencap_bgr(serial)
        if img is None:
            time.sleep(1.5)
            continue

        # Black-screen watchdog (LGR/login.py black_screen_timeout)
        if int(black_screen_timeout or 0) > 0 and float(np.mean(img)) < 5.0:
            if black_since is None:
                black_since = time.monotonic()
            elif time.monotonic() - black_since >= int(black_screen_timeout):
                _emit(f"[{serial}] ⚫ {short}: จอดำเกิน {black_screen_timeout}s — รีเปิดเกมใหม่")
                black_since = None
                _adb(serial, ["shell", f"am force-stop {PKG}"], timeout=6.0)
                time.sleep(0.8)
                _adb(serial, ["shell", f"am start -n {ACT}"], timeout=10.0)
                time.sleep(2.0)
                continue
        else:
            black_since = None

        if os.path.isfile(PIC_MAINSTATE) and ImgSearchADB(img, PIC_MAINSTATE, 0.85):
            if claim_7day and seven_day_taps < 6:
                hit_7 = False
                for p7 in _SEVEN_DAY_PICS:
                    pos7 = ImgSearchADB(img, p7, 0.85) if os.path.isfile(p7) else []
                    if pos7:
                        _tap(serial, pos7[0][0], pos7[0][1])
                        seven_day_taps += 1
                        hit_7 = True
                        time.sleep(1.0)
                        break
                if hit_7:
                    continue
            entered_lobby = True
            break

        if os.path.isfile(PIC_SALE) and ImgSearchADB(img, PIC_SALE, 0.88):
            _adb(serial, ["shell", f"am force-stop {PKG}"], timeout=6.0)
            time.sleep(1.0)
            _adb(serial, ["shell", f"am start -n {ACT}"], timeout=10.0)
            continue

        # Network / auth error detection
        is_auth = (os.path.isfile(PIC_AUTHFAIL) and ImgSearchADB(img, PIC_AUTHFAIL, 0.85)) or (
            os.path.isfile(PIC_APPLE4) and ImgSearchADB(img, PIC_APPLE4, 0.85)
        )
        is_unknown = os.path.isfile(PIC_UNKNOWN) and ImgSearchADB(img, PIC_UNKNOWN, 0.85)
        is_check = (os.path.isfile(PIC_CHECK) and ImgSearchADB(img, PIC_CHECK, 0.82)) or (
            os.path.isfile(PIC_RETRY) and ImgSearchADB(img, PIC_RETRY, 0.82)
        )

        if is_auth:
            auth_fails += 1
            if wait_manual:
                if auth_fails == 1:
                    _emit(f"[{serial}] ⚠️ {short}: เจอ authfail/401 — กำลังรอให้กดล็อกอินเองบนจอ MuMu...")
                time.sleep(2.0)
                continue
            if auth_fails >= 3:
                return False, "MuMu แจ้ง authfail (401/AUTH_404 — ไอดีอาจถูกผูกขายหรือถูกลบแล้ว)"
            _emit(f"[{serial}] ⚠️ {short}: เจอ Authentication failed ({auth_fails}/3) — กด OK -> Refresh -> Check...")
            for ok_fn in ("fixokk.png", "ok1.png"):
                p_ok = os.path.join(ROOT, "bin", "pic", ok_fn)
                pos = ImgSearchADB(img, p_ok, 0.82) if os.path.isfile(p_ok) else []
                if pos:
                    _tap(serial, pos[0][0], pos[0][1])
                    break
            else:
                _tap(serial, 474, 358)
            time.sleep(0.8)
            if not direct_only and (proxy_pool or _pb_enabled()):
                _rotate_mumu_proxy(serial, "authfail_retry", proxy_pool, proxy_idx, log_fn=log_fn)
            _run_refresh_check_seq(serial, short, _emit)
            black_since = None
            idle_stuck_since = None
            time.sleep(1.5)
            continue

        if is_unknown:
            if net_swaps >= max_swaps:
                return False, f"เกมขึ้น Unknown error เกิน {max_swaps} ครั้ง (เช็กเน็ต/Proxy)"
            net_swaps += 1
            if not direct_only and (proxy_pool or _pb_enabled()):
                _emit(f"[{serial}] 🔄 {short}: เจอ Unknown error — สลับ Proxy แล้วรีเกม ({net_swaps}/{max_swaps})")
                _rotate_mumu_proxy(serial, "net_error", proxy_pool, proxy_idx, log_fn=log_fn)
            else:
                _emit(f"[{serial}] ⚠️ {short}: เจอ Unknown error — กด OK แล้วรีเกม ({net_swaps}/{max_swaps})")
            ok_pos = ImgSearchADB(img, os.path.join(ROOT, "bin", "pic", "ok1.png"), 0.83)
            if ok_pos:
                _tap(serial, ok_pos[0][0], ok_pos[0][1])
            else:
                _tap(serial, 476, 356)
            time.sleep(0.8)
            _adb(serial, ["shell", f"am force-stop {PKG}"], timeout=6.0)
            time.sleep(0.6)
            _adb(serial, ["shell", f"am start -n {ACT}"], timeout=10.0)
            black_since = None
            idle_stuck_since = None
            time.sleep(2.0)
            continue

        # Title GUEST Login + LINE GAME Terms of Use (checkboxes + scroll + Agree) + normal popups

        if is_check:
            # Never force-stop on CHECK/RETRY — swap proxy cleanly and tap CHECK directly
            if not direct_only and net_swaps < max_swaps and (proxy_pool or _pb_enabled()):
                net_swaps += 1
                _emit(f"[{serial}] 🔄 {short}: เจอ Check/เน็ต — สลับ Proxy แล้วกด Check ({net_swaps}/{max_swaps})")
                _rotate_mumu_proxy(serial, "net_error", proxy_pool, proxy_idx, log_fn=log_fn)
            else:
                _emit(f"[{serial}] ✓ {short}: กด Check ลองเชื่อมต่อใหม่")
            _tap(serial, is_check[0][0], is_check[0][1])
            time.sleep(1.2)
            aft = _screencap_bgr(serial)
            if aft is not None:
                p_fik = os.path.join(ROOT, "bin", "pic", "fikcheck.png")
                if os.path.isfile(p_fik):
                    fpos = ImgSearchADB(aft, p_fik, 0.80)
                    if fpos:
                        _tap(serial, fpos[0][0], fpos[0][1])
                        time.sleep(0.6)
            black_since = None
            idle_stuck_since = None
            continue

        clicked = False
        if _handle_terms_screen(serial, img):
            clicked = True
        if not clicked and title_checks < 3:
            p_gl = os.path.join(ROOT, "bin", "pic", "Glogin.png")
            if os.path.isfile(p_gl) and ImgSearchADB(img, p_gl, 0.82):
                # On Title screen: do NOT click GUEST Login (would create new guest) — run refresh -> check only
                if _run_refresh_check_seq(serial, short, _emit):
                    title_checks += 1
                    clicked = True
        if not clicked:
            p_a5 = os.path.join(ROOT, "bin", "pic", "apple_th5.png")
            if os.path.isfile(p_a5) and ImgSearchADB(img, p_a5, 0.85):
                _tap(serial, 583, 216)
                time.sleep(0.4)
                _tap(serial, 474, 423)
                clicked = True
        if not clicked:
            for sp_fn in ("special_stage.png", "special_stage1.png", "special_stage2.png"):
                sp_p = os.path.join(ROOT, "bin", "pic", sp_fn)
                if os.path.isfile(sp_p):
                    sp_pos = ImgSearchADB(img, sp_p, 0.85)
                    if sp_pos:
                        if sp_fn == "special_stage.png":
                            _tap(serial, sp_pos[0][0], sp_pos[0][1])
                            time.sleep(1.2)
                        _adb(serial, ["shell", "input", "keyevent", "KEYCODE_BACK"], timeout=5.0)
                        clicked = True
                        break
        if not clicked:
            for l_fn in ("leonard.png", "leonard2.png"):
                l_p = os.path.join(ROOT, "bin", "pic", l_fn)
                if os.path.isfile(l_p) and ImgSearchADB(img, l_p, 0.85):
                    _tap(serial, 871, 495)
                    clicked = True
                    break
        if not clicked:
            for pic_p, xy in _POPUP_TAPS:
                if os.path.isfile(pic_p) and ImgSearchADB(img, pic_p, 0.85):
                    _tap(serial, xy[0], xy[1])
                    clicked = True
                    break
        if not clicked:
            for pic_p in _DISMISS_PICS:
                if os.path.isfile(pic_p):
                    pos = ImgSearchADB(img, pic_p, 0.85)
                    if pos:
                        _tap(serial, pos[0][0], pos[0][1])
                        clicked = True
                        break

        if clicked:
            idle_stuck_since = None
        else:
            if idle_stuck_since is None:
                idle_stuck_since = time.monotonic()
            elif time.monotonic() - idle_stuck_since >= 28.0 and net_swaps < max_swaps:
                idle_stuck_since = time.monotonic()
                if not direct_only and (proxy_pool or _pb_enabled()):
                    net_swaps += 1
                    _emit(f"[{serial}] ⏱ {short}: ค้างหน้าโหลดนาน — สลับ Proxy + รีเปิดเกม ({net_swaps}/{max_swaps})")
                    _rotate_mumu_proxy(serial, "stuck_screen", proxy_pool, proxy_idx, log_fn=log_fn)
                else:
                    _emit(f"[{serial}] ⏱ {short}: ค้างหน้าโหลดนาน — รีเปิดเกมใหม่")
                _adb(serial, ["shell", f"am force-stop {PKG}"], timeout=6.0)
                time.sleep(0.6)
                _adb(serial, ["shell", f"am start -n {ACT}"], timeout=10.0)
                time.sleep(2.0)
                continue

        # Relaunch if app dropped to Android launcher
        if not clicked and not recheck_launched:
            try:
                f_res = _adb(serial, ["shell", "dumpsys window | grep mCurrentFocus"], timeout=5.0)
                ftxt = f_res.stdout.decode("utf-8", "replace").lower()
                if "launcher" in ftxt:
                    recheck_launched = True
                    _adb(serial, ["shell", f"am start -n {ACT}"], timeout=8.0)
            except Exception:
                pass

        if fast_pull and orig_lf and time.monotonic() - last_xml_poll >= 1.5:
            last_xml_poll = time.monotonic()
            rem_txt = _read_remote_xml_text(serial)
            rem_p = web_app._parse_pref_xml(rem_txt) if rem_txt else None
            if rem_p and rem_p.get("LF_AC") and rem_p["LF_AC"] != orig_lf and (not orig_udid or rem_p.get("udid") == orig_udid):
                fd_c, tmp_c = tempfile.mkstemp(prefix="mumu_fast_", suffix=".xml")
                os.close(fd_c)
                try:
                    with open(tmp_c, "w", encoding="utf-8") as cf:
                        cf.write(rem_txt)
                    rsn, lv, rb = _verify_api_snapshot(tmp_c, proxy_bal)
                    if rsn:
                        _emit(f"[{serial}] ⚡ {short}: ได้ LF_AC ใหม่แล้ว ({rsn} LV{lv}) — ดึงเก็บทันทีไม่ต้องรอเข้าหน้าหลัก!")
                        _adb(serial, ["shell", f"am force-stop {PKG}"], timeout=8.0)
                        with save_lock:
                            dest = web_app._save_help_xml_copy(tmp_c, orig_name, rem_p["udid"], xid=f"mumu_{int(time.time())}")
                        if detail_out is not None:
                            detail_out.update({"rsn": rsn, "level": lv, "ruby": rb, "help_path": dest})
                        return True, f"เก็บเข้า help-xml/{os.path.basename(dest)} · {rsn} LV{lv} · 💎 {rb} Rb (ไว)"
                finally:
                    if os.path.isfile(tmp_c):
                        try:
                            os.remove(tmp_c)
                        except OSError:
                            pass

        time.sleep(1.8)

    if not entered_lobby:
        _adb(serial, ["shell", f"am force-stop {PKG}"], timeout=6.0)
        return False, f"เข้าหน้าหลักไม่ทันภายใน {wait_sec}s"

    # Give game 1.5s to flush new LF_AC into SharedPreferences, then force-stop & pull
    time.sleep(1.5)
    _adb(serial, ["shell", f"am force-stop {PKG}"], timeout=8.0)
    time.sleep(0.5)

    fd, tmp_pulled = tempfile.mkstemp(prefix="mumu_out_", suffix=".xml")
    os.close(fd)
    try:
        if not _pull_xml(serial, tmp_pulled):
            return False, "adb pull _LINE_COCOS_PREF_KEY.xml หลังเข้าเกมไม่สำเร็จ"
        parsed = web_app._parse_pref_xml(open(tmp_pulled, encoding="utf-8", errors="replace").read())
        if not parsed:
            return False, "ไฟล์ที่ดึงออกมาอ่าน LF_AC / UDID ไม่ได้"
        rsn, lv, rb = _verify_api_snapshot(tmp_pulled, proxy_bal)
        with save_lock:
            dest = web_app._save_help_xml_copy(tmp_pulled, orig_name, parsed["udid"], xid=f"mumu_{int(time.time())}")
        if detail_out is not None:
            detail_out.update({"rsn": rsn, "level": lv, "ruby": rb, "help_path": dest})
        info_txt = f" · {rsn} LV{lv} · 💎 {rb} Rb" if rsn else ""
        return True, f"เก็บเข้า help-xml/{os.path.basename(dest)}{info_txt}"
    finally:
        if os.path.isfile(tmp_pulled):
            try:
                os.remove(tmp_pulled)
            except OSError:
                pass


_SKIP_IN_DIRS = {"_done", "_failed", "_dead_404", "bin", "__pycache__"}


def iter_mumu_in_xmls() -> List[str]:
    """Return sorted absolute paths to all ``.xml`` files inside ``MUMU_IN_DIR`` (including subfolders)."""
    if not os.path.isdir(MUMU_IN_DIR):
        return []
    found: List[str] = []
    for dp, dns, fns in os.walk(MUMU_IN_DIR):
        dns[:] = sorted(d for d in dns if d not in _SKIP_IN_DIRS and not d.startswith("."))
        for fn in sorted(fns):
            if fn.lower().endswith(".xml"):
                found.append(os.path.join(dp, fn))
    return found


def _stage_into_in_dir(paths: List[str]) -> int:
    """Copy or extract user-dropped `.xml`/`.zip`/folder items into `mumu-revive-in/` preserving names."""
    os.makedirs(MUMU_IN_DIR, exist_ok=True)
    added = 0
    for raw_p in paths:
        p = os.path.abspath(raw_p.strip().strip('"'))
        if not os.path.exists(p) or os.path.abspath(p) == os.path.abspath(MUMU_IN_DIR):
            continue
        if os.path.isdir(p):
            for dp, dns, fns in os.walk(p):
                dns[:] = [d for d in dns if d not in _SKIP_IN_DIRS and not d.startswith(".")]
                for fn in sorted(fns):
                    fp = os.path.join(dp, fn)
                    if fn.lower().endswith(".xml"):
                        dst = os.path.join(MUMU_IN_DIR, fn)
                        if os.path.exists(dst):
                            stem, ext = os.path.splitext(fn)
                            dst = os.path.join(MUMU_IN_DIR, f"{stem}_{added}{ext}")
                        shutil.copy2(fp, dst)
                        added += 1
                    elif fn.lower().endswith(".zip"):
                        added += _extract_zip_to_in(fp)
        elif p.lower().endswith(".zip"):
            added += _extract_zip_to_in(p)
        elif p.lower().endswith(".xml"):
            shutil.copy2(p, os.path.join(MUMU_IN_DIR, os.path.basename(p)))
            added += 1
    return added


def _extract_zip_to_in(zip_path: str) -> int:
    added = 0
    with open(zip_path, "rb") as fh:
        for fn, txt in web_app._login_extract_zip(fh.read()):
            dest = os.path.join(MUMU_IN_DIR, os.path.basename(fn))
            with open(dest, "w", encoding="utf-8") as out_f:
                out_f.write(txt)
            added += 1
    return added


def run_mumu_watch(
    inputs: List[str],
    *,
    watch: bool = True,
    wait_sec: int = 120,
    wait_manual: bool = False,
    use_proxy: bool = True,
) -> Tuple[int, int]:
    os.makedirs(MUMU_IN_DIR, exist_ok=True)
    os.makedirs(web_app.HELP_XML_DIR, exist_ok=True)
    if inputs:
        staged = _stage_into_in_dir(inputs)
        print(f"[STAGE] นำเข้า {staged} ไฟล์ลง {MUMU_IN_DIR}", flush=True)

    devices = discover_mumu_devices()
    if not devices:
        print("[!] ไม่พบจอ MuMu ADB ที่เปิดอยู่! กรุณาเปิด MuMu แล้วลองใหม่ (port 16384+)", flush=True)
        return 0, 0

    lc = load_mumu_login_config()
    sync_backbone_proxy_file()
    eff_wait_sec = max(30, int(wait_sec or lc.get("wait_sec") or 120))
    eff_wait_manual = bool(wait_manual or lc.get("wait_manual", False))
    black_timeout = max(0, int(lc.get("black_screen_timeout") if "black_screen_timeout" in lc else 8))
    max_swaps = max(1, int(lc.get("max_net_swaps") or 5))
    claim_7day = bool(lc.get("claim_7day", False))
    fast_pull = bool(lc.get("fast_pull_on_refresh", True)) and not claim_7day
    skip_auth404 = bool(lc.get("skip_auth404", True))
    direct_only = (not use_proxy) or bool(lc.get("direct_game_only", False))

    proxy_pool: List[str] = []
    if not direct_only:
        _pb.save_proxy_settings({"enabled": "1"})
        _pb.start_proxy_watchdog(interval=15)
        if os.path.isfile(src_cfg.PROXY_LIST_PATH):
            proxy_pool = runner.load_proxy_pool(src_cfg.PROXY_LIST_PATH)
    else:
        _pb.get_proxy_manager().disable_all("cli direct mode")
        for s in devices:
            _clear_mumu_proxy(s)
    proxy_bal = web_app._ProxyBalancer(proxy_pool, cooldown_sec=10.0, mint_per_gateway=max(10, len(devices))) if proxy_pool else None

    print(
        f"=== MuMu ADB REVIVER (Web Config): {len(devices)} จอ ({', '.join(devices)}) | "
        f"Proxy: {len(proxy_pool)} ({lc.get('username') or 'custom'}) | จอดำ: {black_timeout}s | 7day: {claim_7day} ===",
        flush=True,
    )

    q: queue.Queue[str] = queue.Queue()
    claimed: set[str] = set()
    claim_lock = threading.Lock()
    save_lock = threading.Lock()
    stop_ev = threading.Event()
    stats = {"ok": 0, "fail": 0}
    report_lines: List[str] = []
    proxy_idx = [0]

    def _scan_queue() -> int:
        n = 0
        for fp in iter_mumu_in_xmls():
            with claim_lock:
                if fp not in claimed:
                    claimed.add(fp)
                    q.put(fp)
                    n += 1
        return n

    _scan_queue()

    def _dev_worker(serial: str) -> None:
        while not stop_ev.is_set():
            try:
                fp = q.get(timeout=1.5)
            except queue.Empty:
                if not watch:
                    return
                continue
            orig_name = os.path.basename(fp)
            ok, msg = _process_one_on_mumu(
                serial, fp, orig_name,
                wait_sec=eff_wait_sec, wait_manual=eff_wait_manual,
                proxy_pool=proxy_pool, proxy_bal=proxy_bal, proxy_idx=proxy_idx,
                save_lock=save_lock,
                black_screen_timeout=black_timeout, max_net_swaps=max_swaps,
                claim_7day=claim_7day, direct_only=direct_only,
                fast_pull_on_refresh=fast_pull, skip_auth404=skip_auth404,
            )
            with save_lock:
                if ok:
                    stats["ok"] += 1
                    _move_unique(fp, os.path.join(MUMU_IN_DIR, "_done"))
                    report_lines.append(f"[OK] {orig_name} | {msg}")
                    print(f"[{serial}] ✅ {orig_name}: {msg}", flush=True)
                elif "AUTH_404" in msg:
                    stats["fail"] += 1
                    _move_unique(fp, os.path.join(MUMU_IN_DIR, "_dead_404"))
                    report_lines.append(f"[DEAD_404] {orig_name} | {msg}")
                    print(f"[{serial}] 🧹 {orig_name}: {msg}", flush=True)
                else:
                    stats["fail"] += 1
                    _move_unique(fp, os.path.join(MUMU_IN_DIR, "_failed"))
                    report_lines.append(f"[FAIL] {orig_name} | {msg}")
                    print(f"[{serial}] ❌ {orig_name}: {msg}", flush=True)
                rep_path = os.path.join(web_app.HELP_XML_DIR, "_mumu_revive_report.txt")
                with open(rep_path, "w", encoding="utf-8") as rf:
                    rf.write(f"MuMu Revive Report: OK={stats['ok']}, FAIL={stats['fail']}\n" + ("=" * 60) + "\n")
                    rf.write("\n".join(report_lines) + "\n")

    workers = [threading.Thread(target=_dev_worker, args=(d,), daemon=True) for d in devices]
    for w in workers:
        w.start()

    try:
        if watch:
            print(f"[WATCH] กำลังเฝ้าโฟลเดอร์ {MUMU_IN_DIR} (โยน .xml เพิ่มได้ตลอด · กด Ctrl+C เพื่อหยุด)", flush=True)
            while not stop_ev.is_set():
                added = _scan_queue()
                if added:
                    print(f"[WATCH] พบไฟล์ใหม่ +{added} ไฟล์ เข้าคิว MuMu แล้ว", flush=True)
                time.sleep(2.0)
        else:
            for w in workers:
                w.join()
    except KeyboardInterrupt:
        print("\n[STOP] หยุดเฝ้าโฟลเดอร์แล้ว", flush=True)
        stop_ev.set()

    return stats["ok"], stats["fail"]


def main() -> int:
    ap = argparse.ArgumentParser(description="Push XML to MuMu, enter LINE Rangers, pull fresh XML to help-xml/")
    ap.add_argument("inputs", nargs="*", help="Optional files/folders/ZIPs to copy into mumu-revive-in/")
    ap.add_argument("--once", action="store_true", help="Exit after current queue finishes instead of watching continuously")
    ap.add_argument("--wait-sec", type=int, default=120, help="Seconds to wait for mainstate per account")
    ap.add_argument("--wait-manual", action="store_true", help="On authfail/401 wait on MuMu screen so you can log in manually")
    ap.add_argument("--no-proxy", action="store_true", help="Disable proxy rotation")
    args = ap.parse_args()
    run_mumu_watch(
        list(args.inputs),
        watch=not args.once,
        wait_sec=args.wait_sec,
        wait_manual=args.wait_manual,
        use_proxy=not args.no_proxy,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
