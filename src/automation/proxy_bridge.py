# -*- coding: utf-8 -*-
"""
Upstream HTTP / HTTPS / SOCKS5 proxy bridge & rotation manager for MuMu emulators.

Why a host-side bridge?
-----------------------
* Android ``settings put global http_proxy`` does not support authentication
  (username/password) or SOCKS5, and native C++ / game sockets may ignore it.
* Binding one lightweight local bridge port on the Windows host per device
  gives every MuMu screen:
    1) Unified HTTP CONNECT + transparent SNI TLS (443) + HTTP Host (80)
       forwarding through HTTP, HTTPS, or SOCKS5/SOCKS5h upstream proxies.
    2) Per-reroll or per-device proxy rotation without restarting the emulator
       or dropping sibling screens' connections.
    3) Seamless cooperation with ``guest_proxy`` (when ``bypassguest=1``).
"""
from __future__ import annotations

import os
import re
import json
import time
import base64
import select
import socket
import ssl
import struct
import threading
import subprocess
import configparser
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import unquote, urlsplit
from typing import Callable, Dict, List, Optional, Tuple

import requests
from colorama import Fore, Style

import src.config as config

_ADB = config._ADB_PATH if os.path.exists(config._ADB_PATH) else "adb"

DEFAULT_PROXY_INI = (
    "[PROXY]\n"
    "enabled = 0\n"
    "rotation = per_reroll\n"
    "route = hybrid\n"
    "rotate_url = 0\n"
    "rotate_cooldown = 15\n"
    "base_port = 19001\n"
)

DEFAULT_PROXY_TXT = (
    "# วางรายการ Proxy ที่นี่ (1 บรรทัดต่อ 1 ตัว)\n"
    "# รูปแบบที่รองรับ:\n"
    "#   ip:port\n"
    "#   ip:port:user:pass\n"
    "#   http://user:pass@ip:port\n"
    "#   https://user:pass@ip:port\n"
    "#   socks5://ip:port\n"
    "#   socks5://user:pass@ip:port\n"
    "#   socks5://ip:port:user:pass\n"
)

_SUPPORTED_SCHEMES = ("http", "https", "socks5", "socks5h")
_ROTATION_MODES = ("per_reroll", "per_device", "fixed")
_ROUTE_MODES = ("hybrid", "http_proxy")

UPSTREAM_TIMEOUT = 15
IDLE_TIMEOUT = 90
MAX_BRIDGE_CONNS = 1024

_conn_slots = threading.Semaphore(MAX_BRIDGE_CONNS)
_cfg_lock = threading.Lock()
_cfg_cache: Tuple[float, Dict[str, str]] = (0.0, {})
_pool_lock = threading.Lock()
_pool_cache: Tuple[float, List["ProxySpec"]] = (0.0, [])

_root_mode: Dict[str, str] = {}
_root_mode_lock = threading.Lock()
_host_ip_cache: Dict[str, str] = {}
_firewall_opened: set = set()


@dataclass(frozen=True)
class ProxySpec:
    scheme: str
    host: str
    port: int
    user: str = ""
    password: str = ""
    raw: str = ""

    def display(self) -> str:
        auth = f"{self.user}:***@" if self.user else ""
        return f"{self.scheme}://{auth}{self.host}:{self.port}"

    def uid(self) -> str:
        return f"{self.scheme}://{self.user}:{self.password}@{self.host}:{self.port}"


def _log(msg: str, color: str = Fore.CYAN) -> None:
    try:
        print(f"{color}[PROXY] {msg}{Style.RESET_ALL}")
    except Exception:
        pass


def ensure_default_files() -> None:
    """Create bin/proxy.ini and bin/proxy.txt with defaults if missing."""
    try:
        if not os.path.exists(config.PROXY_CONFIG_PATH):
            with open(config.PROXY_CONFIG_PATH, "w", encoding="utf-8") as f:
                f.write(DEFAULT_PROXY_INI)
        if not os.path.exists(config.PROXY_LIST_PATH):
            with open(config.PROXY_LIST_PATH, "w", encoding="utf-8") as f:
                f.write(DEFAULT_PROXY_TXT)
    except OSError:
        pass


def parse_proxy_line(line: str) -> Optional[ProxySpec]:
    """Parse common proxy notations into ProxySpec, or return None for blanks/comments."""
    s = (line or "").strip()
    if not s or s.startswith("#") or s.startswith(";"):
        return None

    scheme = "http"
    body = s
    if "://" in s:
        raw_scheme, rest = s.split("://", 1)
        scheme = raw_scheme.strip().lower()
        if scheme not in _SUPPORTED_SCHEMES:
            return None
        if scheme == "socks5h":
            scheme = "socks5"
        body = rest.strip()

    # Strip optional trailing path if pasted from URL
    body = body.split("/", 1)[0].strip()
    if not body:
        return None

    user = ""
    password = ""
    host = ""
    port_str = ""

    if "@" in body:
        auth_part, addr_part = body.rsplit("@", 1)
        if ":" in auth_part:
            u, p = auth_part.split(":", 1)
            user, password = unquote(u), unquote(p)
        else:
            user = unquote(auth_part)
        if ":" not in addr_part:
            return None
        host, port_str = addr_part.rsplit(":", 1)
    else:
        parts = body.split(":", 3)
        if len(parts) == 2:
            host, port_str = parts
        elif len(parts) == 4 and parts[1].strip().isdigit():
            host, port_str, user, password = parts
        else:
            return None

    host = host.strip().strip("[]")
    try:
        port = int(port_str.strip())
    except ValueError:
        return None
    if not host or not (1 <= port <= 65535):
        return None

    return ProxySpec(
        scheme=scheme,
        host=host,
        port=port,
        user=user,
        password=password,
        raw=s,
    )


def parse_proxy_list(text: str) -> List[ProxySpec]:
    specs: List[ProxySpec] = []
    for line in (text or "").splitlines():
        spec = parse_proxy_line(line)
        if spec is not None:
            specs.append(spec)
    return specs


def load_proxy_settings() -> Dict[str, str]:
    """Read bin/proxy.ini with mtime caching."""
    global _cfg_cache
    defaults = {
        "enabled": "0",
        "rotation": "per_reroll",
        "route": "hybrid",
        "rotate_url": "0",
        "rotate_cooldown": "15",
        "base_port": "19001",
    }
    try:
        mt = os.path.getmtime(config.PROXY_CONFIG_PATH)
    except OSError:
        mt = 0.0
    with _cfg_lock:
        ts, cached = _cfg_cache
        if cached and mt == ts and mt != 0.0:
            return dict(cached)
        cp = configparser.ConfigParser()
        try:
            cp.read(config.PROXY_CONFIG_PATH, encoding="utf-8")
        except Exception:
            pass
        out = dict(defaults)
        if cp.has_section("PROXY"):
            for k in defaults:
                if cp.has_option("PROXY", k):
                    out[k] = cp.get("PROXY", k, fallback=defaults[k]).strip()
        if out["rotation"] not in _ROTATION_MODES:
            out["rotation"] = "per_reroll"
        if out["route"] not in _ROUTE_MODES:
            out["route"] = "hybrid"
        _cfg_cache = (mt, out)
        return dict(out)


def save_proxy_settings(settings: Dict[str, str], proxy_list_text: Optional[str] = None) -> None:
    """Persist bin/proxy.ini (and optionally bin/proxy.txt) cleanly."""
    global _cfg_cache, _pool_cache
    ensure_default_files()
    merged = load_proxy_settings()
    for k in ("enabled", "rotation", "route", "rotate_url", "rotate_cooldown", "base_port"):
        if k in settings:
            v = str(settings[k]).strip()
            merged[k] = v if v else ("0" if k in ("enabled", "rotate_url") else merged[k])
    lines = ["[PROXY]\n"]
    for k in ("enabled", "rotation", "route", "rotate_url", "rotate_cooldown", "base_port"):
        lines.append(f"{k} = {merged[k]}\n")
    with open(config.PROXY_CONFIG_PATH, "w", encoding="utf-8") as f:
        f.writelines(lines)
    if proxy_list_text is not None:
        with open(config.PROXY_LIST_PATH, "w", encoding="utf-8") as f:
            txt = proxy_list_text.rstrip()
            f.write((txt + "\n") if txt else "")
    with _cfg_lock:
        _cfg_cache = (0.0, {})
    with _pool_lock:
        _pool_cache = (0.0, [])


def load_proxy_pool() -> List[ProxySpec]:
    """Read bin/proxy.txt with mtime caching."""
    global _pool_cache
    try:
        mt = os.path.getmtime(config.PROXY_LIST_PATH)
    except OSError:
        return []
    with _pool_lock:
        ts, cached = _pool_cache
        if mt == ts and mt != 0.0:
            return list(cached)
        try:
            with open(config.PROXY_LIST_PATH, "r", encoding="utf-8") as f:
                specs = parse_proxy_list(f.read())
        except OSError:
            specs = []
        _pool_cache = (mt, specs)
        return list(specs)


def is_enabled() -> bool:
    if os.environ.get("PROXY_BRIDGE_DISABLE", "").strip() in ("1", "true", "yes"):
        return False
    return load_proxy_settings().get("enabled", "0") in ("1", "true", "yes")


# --------------------------------------------------------------------------
# Upstream TCP dialers (Direct / HTTP / HTTPS / SOCKS5)
# --------------------------------------------------------------------------
def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("unexpected EOF from proxy")
        buf.extend(chunk)
    return bytes(buf)


def _recv_until(sock: socket.socket, marker: bytes = b"\r\n\r\n", limit: int = 65536) -> Tuple[bytes, bytes]:
    buf = b""
    while marker not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            raise ConnectionError("EOF before proxy response header completed")
        buf += chunk
        if len(buf) > limit:
            raise ConnectionError("proxy header exceeded limit")
    idx = buf.index(marker) + len(marker)
    return buf[:idx], buf[idx:]


def dial_http_proxy(proxy: ProxySpec, dest_host: str, dest_port: int,
                    timeout: float = UPSTREAM_TIMEOUT) -> Tuple[socket.socket, bytes]:
    raw = socket.create_connection((proxy.host, proxy.port), timeout=timeout)
    sock: socket.socket = raw
    try:
        if proxy.scheme == "https":
            ctx = ssl.create_default_context()
            sock = ctx.wrap_socket(raw, server_hostname=proxy.host)
        target = f"{dest_host}:{int(dest_port)}"
        req = [
            f"CONNECT {target} HTTP/1.1",
            f"Host: {target}",
            "Proxy-Connection: keep-alive",
        ]
        if proxy.user or proxy.password:
            token = base64.b64encode(f"{proxy.user}:{proxy.password}".encode("utf-8")).decode("ascii")
            req.append(f"Proxy-Authorization: Basic {token}")
        payload = ("\r\n".join(req) + "\r\n\r\n").encode("latin-1")
        sock.sendall(payload)
        hdr, extra = _recv_until(sock)
        first_line = hdr.split(b"\r\n", 1)[0].decode("latin-1", "ignore")
        parts = first_line.split(" ", 2)
        code = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 0
        if code != 200:
            raise ConnectionError(f"HTTP proxy CONNECT rejected: {first_line.strip()}")
        return sock, extra
    except Exception:
        try:
            sock.close()
        except OSError:
            pass
        raise


def dial_socks5_proxy(proxy: ProxySpec, dest_host: str, dest_port: int,
                      timeout: float = UPSTREAM_TIMEOUT) -> Tuple[socket.socket, bytes]:
    sock = socket.create_connection((proxy.host, proxy.port), timeout=timeout)
    try:
        has_auth = bool(proxy.user or proxy.password)
        methods = b"\x00\x02" if has_auth else b"\x00"
        sock.sendall(b"\x05" + bytes([len(methods)]) + methods)
        ver, chosen = _recv_exact(sock, 2)
        if ver != 0x05 or chosen == 0xFF:
            raise ConnectionError(f"SOCKS5 auth negotiation failed (chosen={chosen})")
        if chosen == 0x02:
            ub = proxy.user.encode("utf-8")
            pb = proxy.password.encode("utf-8")
            if len(ub) > 255 or len(pb) > 255:
                raise ValueError("SOCKS5 credentials exceed 255 bytes")
            sock.sendall(b"\x01" + bytes([len(ub)]) + ub + bytes([len(pb)]) + pb)
            aver, status = _recv_exact(sock, 2)
            if aver != 0x01 or status != 0x00:
                raise ConnectionError(f"SOCKS5 username/password auth failed (status={status})")

        try:
            ip_bytes = socket.inet_aton(dest_host)
            addr_part = b"\x01" + ip_bytes
        except OSError:
            hb = dest_host.encode("idna")
            if len(hb) > 255:
                raise ValueError("SOCKS5 hostname too long")
            addr_part = b"\x03" + bytes([len(hb)]) + hb

        req = b"\x05\x01\x00" + addr_part + struct.pack("!H", int(dest_port))
        sock.sendall(req)

        rep_hdr = _recv_exact(sock, 4)
        if rep_hdr[0] != 0x05 or rep_hdr[1] != 0x00:
            raise ConnectionError(f"SOCKS5 CONNECT failed (rep={rep_hdr[1]})")
        atyp = rep_hdr[3]
        if atyp == 0x01:
            _recv_exact(sock, 4)
        elif atyp == 0x03:
            ln = _recv_exact(sock, 1)[0]
            _recv_exact(sock, ln)
        elif atyp == 0x04:
            _recv_exact(sock, 16)
        else:
            raise ConnectionError(f"SOCKS5 invalid ATYP ({atyp})")
        _recv_exact(sock, 2)  # bound port
        return sock, b""
    except Exception:
        try:
            sock.close()
        except OSError:
            pass
        raise


def open_upstream_tcp(proxy: Optional[ProxySpec], dest_host: str, dest_port: int,
                      timeout: float = UPSTREAM_TIMEOUT) -> Tuple[socket.socket, bytes]:
    """Open a TCP connection to (dest_host, dest_port) via proxy or directly."""
    if proxy is None:
        return socket.create_connection((dest_host, int(dest_port)), timeout=timeout), b""
    if proxy.scheme in ("http", "https"):
        return dial_http_proxy(proxy, dest_host, dest_port, timeout=timeout)
    if proxy.scheme == "socks5":
        return dial_socks5_proxy(proxy, dest_host, dest_port, timeout=timeout)
    raise ValueError(f"Unsupported proxy scheme: {proxy.scheme}")


def test_proxy(proxy: ProxySpec, timeout: float = 8.0) -> Dict[str, object]:
    """Probe a proxy end-to-end and resolve the observed exit IP."""
    t0 = time.monotonic()
    last_err = ""
    for check_host, check_path in (
        ("api.ipify.org", "/"),
        ("checkip.amazonaws.com", "/"),
    ):
        sock = None
        try:
            sock, extra = open_upstream_tcp(proxy, check_host, 80, timeout=timeout)
            sock.settimeout(timeout)
            req = (
                f"GET {check_path} HTTP/1.1\r\n"
                f"Host: {check_host}\r\n"
                f"User-Agent: curl/8.0\r\n"
                f"Connection: close\r\n\r\n"
            ).encode("ascii")
            sock.sendall(req)
            chunks = [extra] if extra else []
            while True:
                data = sock.recv(4096)
                if not data:
                    break
                chunks.append(data)
            raw_resp = b"".join(chunks).decode("latin-1", "ignore")
            body = raw_resp.split("\r\n\r\n", 1)[1].strip() if "\r\n\r\n" in raw_resp else ""
            ip = body.splitlines()[-1].strip() if body else ""
            if ip:
                ms = int((time.monotonic() - t0) * 1000)
                return {"ok": True, "ip": ip, "latency_ms": ms, "proxy": proxy.display()}
            last_err = "empty IP response"
        except Exception as e:
            last_err = str(e)
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
    return {"ok": False, "ip": "", "latency_ms": 0, "error": last_err, "proxy": proxy.display()}


# --------------------------------------------------------------------------
# TLS / HTTP peeking & bidirectional socket pump
# --------------------------------------------------------------------------
def _parse_tls_sni(data: bytes) -> str:
    try:
        if len(data) < 43 or data[0] != 0x16:
            return ""
        p = 5 + 4 + 2 + 32
        sid_len = data[p]
        p += 1 + sid_len
        if p + 2 > len(data):
            return ""
        cs_len = int.from_bytes(data[p:p + 2], "big")
        p += 2 + cs_len
        if p >= len(data):
            return ""
        comp_len = data[p]
        p += 1 + comp_len
        if p + 2 > len(data):
            return ""
        ext_total = int.from_bytes(data[p:p + 2], "big")
        p += 2
        end = min(len(data), p + ext_total)
        while p + 4 <= end:
            et = int.from_bytes(data[p:p + 2], "big")
            el = int.from_bytes(data[p + 2:p + 4], "big")
            body = data[p + 4:p + 4 + el]
            if et == 0 and len(body) >= 5:
                name_len = int.from_bytes(body[3:5], "big")
                return body[5:5 + name_len].decode("latin-1", "ignore").strip()
            p += 4 + el
    except Exception:
        pass
    return ""


def _tune_sock(s: socket.socket) -> None:
    try:
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except OSError:
        pass
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    except OSError:
        pass


def _pump(a: socket.socket, b: socket.socket) -> None:
    socks = [a, b]
    for s in socks:
        try:
            s.setblocking(False)
        except OSError:
            pass
    last_io = time.monotonic()
    while True:
        try:
            r, _, err = select.select(socks, [], socks, 5.0)
        except (OSError, ValueError):
            break
        if err:
            break
        if not r:
            if time.monotonic() - last_io > IDLE_TIMEOUT:
                break
            continue
        last_io = time.monotonic()
        for src in r:
            dst = b if src is a else a
            try:
                data = src.recv(32768)
            except (BlockingIOError, ssl.SSLWantReadError):
                continue
            except OSError:
                return
            if not data:
                return
            view = memoryview(data)
            sent = 0
            while sent < len(view):
                try:
                    n = dst.send(view[sent:])
                    if n <= 0:
                        return
                    sent += n
                except (BlockingIOError, ssl.SSLWantWriteError):
                    _, w, _ = select.select([], [dst], [], 5.0)
                    if not w:
                        return
                except OSError:
                    return


def _read_http_head(sock: socket.socket) -> Tuple[bytes, bytes]:
    buf = b""
    sock.settimeout(20)
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(8192)
        if not chunk:
            break
        buf += chunk
        if len(buf) > 131072:
            break
    if b"\r\n\r\n" not in buf:
        return buf, b""
    idx = buf.index(b"\r\n\r\n") + 4
    return buf[:idx], buf[idx:]


def _parse_host_port(target: str, default_port: int) -> Tuple[str, int]:
    t = target.strip()
    if t.startswith("[") and "]" in t:
        host, rest = t[1:].split("]", 1)
        if rest.startswith(":") and rest[1:].isdigit():
            return host, int(rest[1:])
        return host, default_port
    if ":" in t:
        host, p = t.rsplit(":", 1)
        if p.isdigit():
            return host.strip(), int(p)
    return t, default_port


def _rewrite_proxy_http_head(head_bytes: bytes, path_with_query: str) -> bytes:
    lines = head_bytes.split(b"\r\n")
    first = lines[0].decode("latin-1", "ignore").split(" ")
    if len(first) >= 3:
        lines[0] = f"{first[0]} {path_with_query} {first[2]}".encode("latin-1")
    filtered = []
    for i, ln in enumerate(lines):
        if i == 0:
            filtered.append(ln)
            continue
        low = ln.lower()
        if low.startswith(b"proxy-connection:") or low.startswith(b"proxy-authorization:"):
            continue
        filtered.append(ln)
    return b"\r\n".join(filtered)


# --------------------------------------------------------------------------
# Per-device bridge server
# --------------------------------------------------------------------------
class _DeviceBridge:
    def __init__(self, serial: str, port: int, get_proxy_fn: Callable[[], Optional[ProxySpec]]):
        self.serial = serial
        self.port = port
        self._get_proxy = get_proxy_fn
        self._running = threading.Event()
        self._server: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None

    def start(self) -> int:
        if self._running.is_set() and self._thread and self._thread.is_alive():
            return self.port
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            srv.bind(("0.0.0.0", self.port))
        except OSError:
            srv.bind(("0.0.0.0", 0))
        self.port = srv.getsockname()[1]
        srv.listen(128)
        srv.settimeout(None)
        _ensure_firewall_port(self.port)
        self._server = srv
        self._running.set()
        self._thread = threading.Thread(
            target=self._accept_loop, daemon=True, name=f"ProxyBridge-{self.port}"
        )
        self._thread.start()
        return self.port

    def stop(self) -> None:
        self._running.clear()
        srv = self._server
        self._server = None
        if srv is not None:
            try:
                srv.close()
            except OSError:
                pass

    def _accept_loop(self) -> None:
        while self._running.is_set() and self._server is not None:
            try:
                client, _ = self._server.accept()
            except OSError:
                break
            if not self._running.is_set():
                try:
                    client.close()
                except OSError:
                    pass
                break
            if not _conn_slots.acquire(blocking=False):
                try:
                    client.close()
                except OSError:
                    pass
                continue
            threading.Thread(
                target=self._handle_client, args=(client,), daemon=True
            ).start()

    def _make_guest_dialer(self, proxy: Optional[ProxySpec]):
        def _dial(host_ips: List[str], target_host: str) -> Optional[socket.socket]:
            if proxy is not None:
                try:
                    sock, _extra = open_upstream_tcp(proxy, target_host, 443, timeout=UPSTREAM_TIMEOUT)
                    return sock
                except Exception:
                    return None
            for ip in host_ips:
                try:
                    return socket.create_connection((ip, 443), timeout=UPSTREAM_TIMEOUT)
                except OSError:
                    pass
            return None
        return _dial

    def _maybe_handoff_guest_proxy(self, client: socket.socket, target_host: str,
                                   proxy: Optional[ProxySpec], send_200: bool) -> bool:
        try:
            import src.automation.guest_proxy as gp
        except Exception:
            return False
        if not gp.is_enabled() or target_host.lower() != gp.TARGET_HOST.lower():
            return False
        if send_200:
            client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        gp.handle_bridged_client(client, upstream_dialer=self._make_guest_dialer(proxy))
        return True

    def _handle_client(self, client: socket.socket) -> None:
        upstream: Optional[socket.socket] = None
        handed_off = False
        try:
            _tune_sock(client)
            client.settimeout(20)
            try:
                peek = client.recv(8192, socket.MSG_PEEK)
            except OSError:
                return
            if not peek:
                return

            proxy = self._get_proxy()

            # 1) Transparent TLS redirect (iptables DNAT -> ClientHello with SNI)
            if peek[0:1] == b"\x16":
                sni = _parse_tls_sni(peek)
                if not sni:
                    return
                if self._maybe_handoff_guest_proxy(client, sni, proxy, send_200=False):
                    handed_off = True
                    return
                upstream, extra = open_upstream_tcp(proxy, sni, 443, timeout=UPSTREAM_TIMEOUT)
                _tune_sock(upstream)
                if extra:
                    client.sendall(extra)
                _pump(client, upstream)
                return

            # 2) Explicit HTTP CONNECT or HTTP request (global http_proxy / port 80)
            head, body_prefix = _read_http_head(client)
            if not head:
                return
            first_line = head.split(b"\r\n", 1)[0].decode("latin-1", "ignore")
            parts = first_line.split(" ")
            if len(parts) < 2:
                return
            method = parts[0].upper()
            target = parts[1]

            if method == "CONNECT":
                host, port = _parse_host_port(target, 443)
                if port == 443 and self._maybe_handoff_guest_proxy(client, host, proxy, send_200=True):
                    handed_off = True
                    return
                try:
                    upstream, _ = open_upstream_tcp(proxy, host, port, timeout=UPSTREAM_TIMEOUT)
                except Exception:
                    try:
                        client.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                    except OSError:
                        pass
                    return
                _tune_sock(upstream)
                client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                if body_prefix:
                    upstream.sendall(body_prefix)
                _pump(client, upstream)
                return

            # Plain HTTP request (explicit http://... OR transparent port 80 with Host header)
            if target.lower().startswith("http://") or target.lower().startswith("https://"):
                sp = urlsplit(target)
                host = sp.hostname or ""
                port = sp.port or (443 if sp.scheme == "https" else 80)
                rel_path = (sp.path or "/") + (f"?{sp.query}" if sp.query else "")
                out_head = _rewrite_proxy_http_head(head, rel_path)
            else:
                host_hdr = ""
                for ln in head.split(b"\r\n")[1:]:
                    if ln.lower().startswith(b"host:"):
                        host_hdr = ln.split(b":", 1)[1].decode("latin-1", "ignore").strip()
                        break
                host, port = _parse_host_port(host_hdr, 80)
                out_head = _rewrite_proxy_http_head(head, target)

            if not host:
                return
            upstream, _ = open_upstream_tcp(proxy, host, port, timeout=UPSTREAM_TIMEOUT)
            _tune_sock(upstream)
            upstream.sendall(out_head)
            if body_prefix:
                upstream.sendall(body_prefix)
            _pump(client, upstream)
        except OSError:
            pass
        except Exception as e:
            _log(f"bridge error ({self.serial}): {e}", Fore.YELLOW)
        finally:
            if not handed_off:
                for s in (upstream, client):
                    if s is not None:
                        try:
                            s.close()
                        except OSError:
                            pass
            _conn_slots.release()


# --------------------------------------------------------------------------
# ADB / Android configuration (http_proxy + optional hybrid iptables NAT)
# --------------------------------------------------------------------------
def _ensure_firewall_port(port: int) -> None:
    if os.name != "nt" or port in _firewall_opened:
        return
    _firewall_opened.add(port)
    try:
        subprocess.run(
            ["netsh", "advfirewall", "firewall", "add", "rule",
             f"name=BotProxy{port}", "dir=in", "action=allow",
             "protocol=TCP", f"localport={port}"],
            capture_output=True, timeout=5, startupinfo=config._no_window(),
        )
    except Exception:
        pass


def _adb(serial: str, *args: str, timeout: int = 12) -> subprocess.CompletedProcess:
    return subprocess.run(
        [_ADB, "-s", serial, *args],
        capture_output=True, text=True, timeout=timeout,
        startupinfo=config._no_window(),
    )


def _shell(serial: str, cmd: str, timeout: int = 20) -> str:
    try:
        return _adb(serial, "shell", cmd, timeout=timeout).stdout
    except Exception:
        return ""


def _detect_root(serial: str) -> str:
    with _root_mode_lock:
        cached = _root_mode.get(serial)
    if cached and cached != "none":
        return cached
    mode = "none"
    if _shell(serial, "id -u", timeout=8).strip() == "0":
        mode = "adb"
    elif _shell(serial, "su -c 'id -u'", timeout=10).strip() == "0":
        mode = "su -c"
    elif _shell(serial, "su 0 id -u", timeout=10).strip() == "0":
        mode = "su 0"
    with _root_mode_lock:
        _root_mode[serial] = mode
    return mode


def _su(serial: str, cmd: str, timeout: int = 25) -> str:
    mode = _detect_root(serial)
    if mode == "none":
        return ""
    if mode == "adb":
        return _shell(serial, cmd, timeout)
    escaped = cmd.replace("'", r"'\''")
    if mode == "su -c":
        return _shell(serial, f"su -c '{escaped}'", timeout)
    return _shell(serial, f"su 0 sh -c '{escaped}'", timeout)


def _valid_ipv4(s: str) -> bool:
    try:
        parts = s.split(".")
        return len(parts) == 4 and all(0 <= int(p) <= 255 for p in parts)
    except (ValueError, AttributeError):
        return False


def _detect_host_endpoint(serial: str, local_port: int) -> Tuple[str, int, bool]:
    """Return (host_ip_in_android, port, used_adb_reverse)."""
    cached = _host_ip_cache.get(serial)
    candidates: List[str] = []
    if cached:
        candidates.append(cached)
    if "10.0.2.2" not in candidates:
        candidates.append("10.0.2.2")
    try:
        for line in _shell(serial, "ip route", timeout=8).splitlines():
            if line.startswith("default via "):
                gw = line.split()[2].strip()
                if _valid_ipv4(gw) and gw not in candidates:
                    candidates.append(gw)
                break
    except Exception:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127.") and ip not in candidates:
                candidates.append(ip)
    except OSError:
        pass

    for ip in candidates:
        cmd = (
            f"(toybox nc -w 2 {ip} {local_port} </dev/null >/dev/null 2>&1 && echo OPEN) "
            f"|| (nc -w 2 {ip} {local_port} </dev/null >/dev/null 2>&1 && echo OPEN) "
            f"|| echo SHUT"
        )
        if "OPEN" in _shell(serial, cmd, timeout=8):
            _host_ip_cache[serial] = ip
            return ip, local_port, False

    # Fallback: adb reverse tunnel when firewall blocks inbound host connections
    try:
        _adb(serial, "reverse", f"tcp:{local_port}", f"tcp:{local_port}", timeout=10)
        return "127.0.0.1", local_port, True
    except Exception:
        return candidates[0], local_port, False


def _apply_android_proxy(serial: str, host_ip: str, port: int, route_mode: str) -> bool:
    endpoint = f"{host_ip}:{port}"
    _shell(serial, f"settings put global http_proxy {endpoint}", timeout=10)

    if route_mode == "hybrid" and _detect_root(serial) != "none":
        target_act = (
            f"-j REDIRECT --to-ports {port}"
            if host_ip == "127.0.0.1"
            else f"-j DNAT --to-destination {endpoint}"
        )
        masq_cmd = (
            ""
            if host_ip == "127.0.0.1"
            else (
                f"iptables -t nat -C POSTROUTING -p tcp -d {host_ip} --dport {port} -j MASQUERADE 2>/dev/null "
                f"|| iptables -t nat -A POSTROUTING -p tcp -d {host_ip} --dport {port} -j MASQUERADE 2>/dev/null || true\n"
            )
        )
        script = (
            "iptables -t nat -D OUTPUT -j BOT_PROXY 2>/dev/null || true\n"
            "iptables -t nat -F BOT_PROXY 2>/dev/null || true\n"
            "iptables -t nat -X BOT_PROXY 2>/dev/null || true\n"
            "iptables -t nat -N BOT_PROXY\n"
            "iptables -t nat -A BOT_PROXY -d 127.0.0.0/8 -j RETURN\n"
            "iptables -t nat -A BOT_PROXY -d 10.0.0.0/8 -j RETURN\n"
            "iptables -t nat -A BOT_PROXY -d 172.16.0.0/12 -j RETURN\n"
            "iptables -t nat -A BOT_PROXY -d 192.168.0.0/16 -j RETURN\n"
            "iptables -t nat -A BOT_PROXY -d 169.254.0.0/16 -j RETURN\n"
            f"iptables -t nat -A BOT_PROXY -d {host_ip} -j RETURN\n"
            f"iptables -t nat -A BOT_PROXY -p tcp --dport 443 {target_act}\n"
            f"iptables -t nat -A BOT_PROXY -p tcp --dport 80 {target_act}\n"
            "iptables -t nat -I OUTPUT 1 -j BOT_PROXY\n"
            f"{masq_cmd}"
            "iptables -D OUTPUT -j BOT_PROXY_UDP 2>/dev/null || true\n"
            "iptables -F BOT_PROXY_UDP 2>/dev/null || true\n"
            "iptables -X BOT_PROXY_UDP 2>/dev/null || true\n"
            "iptables -N BOT_PROXY_UDP\n"
            "iptables -A BOT_PROXY_UDP -d 127.0.0.0/8 -j RETURN\n"
            "iptables -A BOT_PROXY_UDP -d 10.0.0.0/8 -j RETURN\n"
            "iptables -A BOT_PROXY_UDP -d 172.16.0.0/12 -j RETURN\n"
            "iptables -A BOT_PROXY_UDP -d 192.168.0.0/16 -j RETURN\n"
            "iptables -A BOT_PROXY_UDP -p udp --dport 443 -j DROP\n"
            "iptables -I OUTPUT 1 -j BOT_PROXY_UDP\n"
        )
        _su(serial, script, timeout=30)
    else:
        _clear_iptables_proxy(serial)

    cur = _shell(serial, "settings get global http_proxy", timeout=8).strip()
    return cur == endpoint


def _clear_iptables_proxy(serial: str) -> None:
    if _detect_root(serial) == "none":
        return
    script = (
        "iptables -t nat -D OUTPUT -j BOT_PROXY 2>/dev/null || true\n"
        "iptables -t nat -F BOT_PROXY 2>/dev/null || true\n"
        "iptables -t nat -X BOT_PROXY 2>/dev/null || true\n"
        "iptables -D OUTPUT -j BOT_PROXY_UDP 2>/dev/null || true\n"
        "iptables -F BOT_PROXY_UDP 2>/dev/null || true\n"
        "iptables -X BOT_PROXY_UDP 2>/dev/null || true\n"
    )
    _su(serial, script, timeout=20)


def clear_android_proxy(serial: str, local_port: Optional[int] = None) -> None:
    try:
        _shell(
            serial,
            "settings put global http_proxy :0; "
            "settings delete global http_proxy; "
            "settings delete global global_http_proxy_host; "
            "settings delete global global_http_proxy_port; "
            "settings delete global global_http_proxy_exclusion_list",
            timeout=12,
        )
        _clear_iptables_proxy(serial)
        if local_port:
            try:
                _adb(serial, "reverse", "--remove", f"tcp:{local_port}", timeout=8)
            except Exception:
                pass
    except Exception as e:
        _log(f"clear_android_proxy({serial}) warning: {e}", Fore.YELLOW)


def _serial_rank(serial: str) -> tuple:
    m = re.match(r"^127\.0\.0\.1:(\d+)$", serial)
    if m:
        p = int(m.group(1))
        if p >= 16384 and (p - 16384) % 32 == 0:
            return (0, p)
        return (1, p)
    if serial.startswith("127.0.0.1:"):
        return (2, 0)
    return (3, 0)


def _discover_serials() -> List[str]:
    serials: List[str] = []
    try:
        r = requests.get(config.INTERNAL_SERVER_URL, timeout=3.0)
        if r.status_code == 200:
            for d in r.json().get("devices", []):
                addr = d.get("address")
                if addr:
                    serials.append(addr)
    except Exception:
        pass
    if not serials:
        try:
            out = subprocess.run(
                [_ADB, "devices"], capture_output=True, text=True, timeout=8,
                startupinfo=config._no_window(),
            ).stdout
            for line in out.splitlines():
                parts = line.split()
                if len(parts) >= 2 and parts[1] == "device" and "7555" not in parts[0] and ":5555" not in parts[0]:
                    if "127.0.0.1" in parts[0] or parts[0].startswith("emulator-"):
                        serials.append(parts[0])
        except Exception:
            pass
    # Deduplicate MuMu ADB aliases (127.0.0.1:16416 + 127.0.0.1:5557 + emulator-5556)
    # by Android boot_id, preferring canonical 127.0.0.1:16384+ ports.
    seen_boots = set()
    unique: List[str] = []
    for serial in sorted(set(serials), key=_serial_rank):
        boot_id = _shell(serial, "cat /proc/sys/kernel/random/boot_id", timeout=4).strip()
        if boot_id:
            if boot_id in seen_boots:
                continue
            seen_boots.add(boot_id)
        unique.append(serial)
    return unique


# --------------------------------------------------------------------------
# Main manager & localhost control API
# --------------------------------------------------------------------------
class ProxyManager:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._bridges: Dict[str, _DeviceBridge] = {}
        self._assignments: Dict[str, int] = {}         # serial -> pool index
        self._configured_route: Dict[str, str] = {}    # serial -> route applied on Android
        self._next_port_offset = 0
        self._last_rotate_url_at = 0.0
        self._ctrl_server: Optional[ThreadingHTTPServer] = None
        self._ctrl_port: int = 0
        self._watchdog_started = False

    def _base_port(self) -> int:
        try:
            p = int(load_proxy_settings().get("base_port", "19001"))
            return p if 1024 <= p <= 60000 else 19001
        except ValueError:
            return 19001

    def get_active_proxy(self, serial: str) -> Optional[ProxySpec]:
        pool = load_proxy_pool()
        if not pool:
            return None
        settings = load_proxy_settings()
        rot = settings.get("rotation", "per_reroll")
        if rot == "fixed":
            return pool[0]
        with self._lock:
            if serial not in self._assignments:
                idx = len(self._assignments) % len(pool)
                self._assignments[serial] = idx
            idx = self._assignments[serial] % len(pool)
            return pool[idx]

    def _hit_rotate_url(self) -> bool:
        settings = load_proxy_settings()
        url = settings.get("rotate_url", "0").strip()
        if not url or url in ("0", "none", "off"):
            return False
        try:
            cooldown = max(1, int(settings.get("rotate_cooldown", "15")))
        except ValueError:
            cooldown = 15
        now = time.monotonic()
        with self._lock:
            if now - self._last_rotate_url_at < cooldown:
                return False
            self._last_rotate_url_at = now
        try:
            r = requests.get(url, timeout=8.0)
            ok = 200 <= r.status_code < 300
            _log(f"rotate_url -> HTTP {r.status_code}", Fore.GREEN if ok else Fore.YELLOW)
            return ok
        except Exception as e:
            _log(f"rotate_url error: {e}", Fore.YELLOW)
            return False

    def rotate_device(self, serial: str, reason: str = "reroll", force: bool = False) -> Optional[ProxySpec]:
        """Advance a device to the next proxy (and optionally call rotate_url)."""
        if not is_enabled():
            return None
        pool = load_proxy_pool()
        settings = load_proxy_settings()
        rot = settings.get("rotation", "per_reroll")

        if rot in ("per_reroll",) or force:
            self._hit_rotate_url()

        if not pool:
            return None

        with self._lock:
            if rot == "fixed" and not force:
                chosen = pool[0]
                self._assignments[serial] = 0
            elif rot == "per_device" and not force:
                idx = self._assignments.setdefault(serial, len(self._assignments) % len(pool))
                chosen = pool[idx % len(pool)]
            else:
                cur = self._assignments.get(serial, -1)
                nxt = (cur + 1) % len(pool)
                self._assignments[serial] = nxt
                chosen = pool[nxt]

        self._write_runtime_state()
        _log(f"{serial}: active proxy -> {chosen.display()} ({reason})", Fore.GREEN)
        return chosen

    def rotate_all(self, reason: str = "manual") -> Dict[str, str]:
        self._hit_rotate_url()
        pool = load_proxy_pool()
        if not pool:
            return {}
        out: Dict[str, str] = {}
        with self._lock:
            serials = list(self._bridges.keys()) or list(self._assignments.keys())
            for i, serial in enumerate(serials):
                nxt = (self._assignments.get(serial, i - 1) + 1) % len(pool)
                self._assignments[serial] = nxt
                out[serial] = pool[nxt].display()
        self._write_runtime_state()
        for serial, disp in out.items():
            _log(f"{serial}: rotated -> {disp} ({reason})", Fore.GREEN)
        return out

    def ensure_device(self, serial: str) -> bool:
        if not is_enabled() or not serial:
            return False
        pool = load_proxy_pool()
        if not pool:
            return False
        settings = load_proxy_settings()
        route_mode = settings.get("route", "hybrid")

        with self._lock:
            bridge = self._bridges.get(serial)
            if bridge is None:
                port = self._base_port() + self._next_port_offset
                self._next_port_offset += 1
                bridge = _DeviceBridge(serial, port, lambda s=serial: self.get_active_proxy(s))
                actual_port = bridge.start()
                self._bridges[serial] = bridge
                _log(f"bridge listening 0.0.0.0:{actual_port} for {serial}", Fore.CYAN)
            else:
                actual_port = bridge.start()

        self.get_active_proxy(serial)
        host_ip, target_port, used_rev = _detect_host_endpoint(serial, actual_port)
        android_endpoint = f"{host_ip}:{target_port}"

        cur_proxy = _shell(serial, "settings get global http_proxy", timeout=8).strip()
        need_route = (
            cur_proxy != android_endpoint
            or self._configured_route.get(serial) != route_mode
        )
        ok = True
        if need_route:
            ok = _apply_android_proxy(serial, host_ip, target_port, route_mode)
            if ok:
                self._configured_route[serial] = route_mode
                active = self.get_active_proxy(serial)
                _log(
                    f"{serial}: proxy ready via {android_endpoint}"
                    f"{' (adb reverse)' if used_rev else ''}"
                    f" -> {active.display() if active else 'direct'}",
                    Fore.GREEN,
                )
        self._write_runtime_state()
        return ok

    def disable_all(self, reason: str = "") -> None:
        with self._lock:
            bridges = list(self._bridges.items())
            self._bridges.clear()
            self._configured_route.clear()
        for serial, bridge in bridges:
            port = bridge.port
            bridge.stop()
            clear_android_proxy(serial, local_port=port)
        # Also sweep any visible screens even if bridge had not been created this session
        for serial in _discover_serials():
            if serial not in dict(bridges):
                clear_android_proxy(serial)
        self._write_runtime_state()
        if bridges:
            _log(f"disabled proxy on {len(bridges)} screen(s){(' - ' + reason) if reason else ''}", Fore.YELLOW)

    def sync_once(self) -> None:
        if not is_enabled():
            if self._bridges:
                self.disable_all("enabled=0")
            return
        pool = load_proxy_pool()
        if not pool:
            if self._bridges:
                self.disable_all("empty proxy list")
            return
        serials = _discover_serials()
        for serial in serials:
            try:
                self.ensure_device(serial)
            except Exception as e:
                _log(f"sync_once({serial}) error: {e}", Fore.YELLOW)
        seen = set(serials)
        with self._lock:
            gone = [s for s in self._bridges if s not in seen]
            for s in gone:
                b = self._bridges.pop(s)
                b.stop()
                self._configured_route.pop(s, None)

    def get_status_snapshot(self) -> Dict[str, object]:
        settings = load_proxy_settings()
        pool = load_proxy_pool()
        with self._lock:
            devices = []
            for serial, b in sorted(self._bridges.items()):
                idx = self._assignments.get(serial, 0) % len(pool) if pool else 0
                active = pool[idx].display() if pool else "-"
                devices.append({
                    "serial": serial,
                    "local_port": b.port,
                    "proxy": active,
                    "route": self._configured_route.get(serial, settings.get("route", "hybrid")),
                })
        return {
            "enabled": is_enabled(),
            "pool_size": len(pool),
            "rotation": settings.get("rotation", "per_reroll"),
            "route": settings.get("route", "hybrid"),
            "ctrl_port": self._ctrl_port,
            "devices": devices,
        }

    def _write_runtime_state(self) -> None:
        if getattr(config, "IN_BOT_PROCESS", False):
            return
        try:
            snap = self.get_status_snapshot()
            snap["pid"] = os.getpid()
            tmp = config.PROXY_RUNTIME_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(snap, f, ensure_ascii=False, indent=2)
            os.replace(tmp, config.PROXY_RUNTIME_PATH)
        except Exception:
            pass

    def _start_control_server(self) -> None:
        if self._ctrl_server is not None or getattr(config, "IN_BOT_PROCESS", False):
            return
        mgr = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def _send_json(self, code: int, data: dict):
                raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                if self.path.startswith("/status"):
                    self._send_json(200, mgr.get_status_snapshot())
                else:
                    self._send_json(404, {"error": "not found"})

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or "0")
                raw = self.rfile.read(length) if length > 0 else b"{}"
                try:
                    payload = json.loads(raw.decode("utf-8"))
                except Exception:
                    payload = {}
                if self.path.startswith("/rotate"):
                    serial = str(payload.get("serial") or "").strip()
                    reason = str(payload.get("reason") or "reroll")
                    force = bool(payload.get("force", False))
                    if serial:
                        mgr.ensure_device(serial)
                        spec = mgr.rotate_device(serial, reason=reason, force=force)
                        self._send_json(200, {"ok": True, "serial": serial,
                                              "proxy": spec.display() if spec else "-"})
                    else:
                        res = mgr.rotate_all(reason=reason)
                        self._send_json(200, {"ok": True, "devices": res})
                elif self.path.startswith("/sync"):
                    mgr.sync_once()
                    self._send_json(200, mgr.get_status_snapshot())
                else:
                    self._send_json(404, {"error": "not found"})

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._ctrl_server = srv
        self._ctrl_port = srv.server_port
        threading.Thread(target=srv.serve_forever, daemon=True, name="ProxyControlAPI").start()
        self._write_runtime_state()

    def start_watchdog(self, interval: int = 15) -> None:
        if self._watchdog_started or getattr(config, "IN_BOT_PROCESS", False):
            return
        self._watchdog_started = True
        ensure_default_files()
        self._start_control_server()

        def _loop():
            if is_enabled():
                _log(
                    f"watchdog active (pool={len(load_proxy_pool())}, "
                    f"rotation={load_proxy_settings().get('rotation')})",
                    Fore.GREEN,
                )
            while True:
                try:
                    self.sync_once()
                except Exception as e:
                    _log(f"watchdog error: {e}", Fore.YELLOW)
                time.sleep(max(5, interval))

        threading.Thread(target=_loop, daemon=True, name="ProxyWatchdog").start()


_manager = ProxyManager()


def get_proxy_manager() -> ProxyManager:
    return _manager


def start_proxy_watchdog(interval: int = 15) -> None:
    _manager.start_watchdog(interval=interval)


def request_sync_from_gui() -> None:
    threading.Thread(target=_manager.sync_once, daemon=True, name="ProxySyncNow").start()


def test_proxy_list(specs: List[ProxySpec], max_workers: int = 8) -> List[Dict[str, object]]:
    if not specs:
        return []
    with ThreadPoolExecutor(max_workers=min(max_workers, len(specs))) as ex:
        return list(ex.map(test_proxy, specs))


def rotate_for_device(serial: str, reason: str = "reroll", force: bool = False) -> Optional[str]:
    """
    Worker-safe proxy rotation call.
    Returns active proxy display string if proxy is enabled, else None.
    """
    if not serial or not is_enabled():
        return None
    if not getattr(config, "IN_BOT_PROCESS", False):
        _manager.ensure_device(serial)
        spec = _manager.rotate_device(serial, reason=reason, force=force)
        return spec.display() if spec else None

    try:
        with open(config.PROXY_RUNTIME_PATH, "r", encoding="utf-8") as f:
            rt = json.load(f)
        ctrl_port = int(rt.get("ctrl_port") or 0)
    except Exception:
        ctrl_port = 0
    if ctrl_port <= 0:
        return None
    try:
        r = requests.post(
            f"http://127.0.0.1:{ctrl_port}/rotate",
            json={"serial": serial, "reason": reason, "force": force},
            timeout=10.0,
        )
        if r.status_code == 200:
            data = r.json()
            return data.get("proxy")
    except Exception:
        pass
    return None
