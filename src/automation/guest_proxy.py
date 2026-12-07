# -*- coding: utf-8 -*-
"""
Guest-proxy service (LINE Rangers) integrated into the main bot.

What it does
------------
A tiny MITM TLS proxy that intercepts the game's initial country/region request
(``rangers-api.line-apps.com .../exapi/nation.nhn``) and always answers ``US`` so
the GUEST-login flow unlocks. Every other request to that host is relayed
verbatim to the real server over real TLS.

Design (matches the answers given for this integration)
------------------------------------------------------
* ONE shared proxy for every emulator screen. The proxy server is a per-process
  singleton and is started as a background thread inside the **main GUI process**
  (see ``src/main.py`` -> ``start_guest_proxy_watchdog``). Every rooted MuMu
  instance is pointed at it via ``adb reverse`` + an ``iptables`` NAT redirect.
* Certificates live in ``bin/certs/`` and are created automatically the first
  time this module runs (seeded from ``guest_proxy_service_bundle/certs/`` when
  that folder is present, otherwise freshly minted). The same fake Root CA is
  installed into every emulator's system trust store.
* A watchdog thread keeps the proxy alive and re-applies the per-device config
  for every screen reported by the internal ADB server, forever.

Only depends on :mod:`src.config` + stdlib + ``cryptography`` + ``requests``
(all already used by the project); the bundled ``bin/adb/adb.exe`` is driven via
subprocess so no new dependency (``adbutils``) is introduced.
"""
from __future__ import annotations

import os
import ssl
import time
import errno
import shutil
import select
import socket
import hashlib
import datetime
import threading
import subprocess
import configparser
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit
from typing import Dict, List, Optional, Set, Tuple

import requests
from colorama import Fore, Style

import src.config as config

try:
    from cryptography import x509
    from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    _HAS_CRYPTO = True
except ImportError:                                                    # pragma: no cover
    _HAS_CRYPTO = False


# --------------------------------------------------------------------------
# Configuration  (all overridable via bin/config.ini [SETTINGS] or env vars)
# --------------------------------------------------------------------------
_cfg_cache: Tuple[float, Optional[configparser.ConfigParser]] = (0.0, None)
_cfg_cache_lock = threading.Lock()


def _cfg() -> configparser.ConfigParser:
    """bin/config.ini, re-read only when the file's mtime changes (is_enabled()
    is called per connection, so this must be cheap)."""
    global _cfg_cache
    try:
        mt = os.path.getmtime(config.CONFIG_PATH)
    except OSError:
        mt = 0.0
    with _cfg_cache_lock:
        ts, cp = _cfg_cache
        if cp is not None and mt == ts:
            return cp
        cp = configparser.ConfigParser()
        try:
            cp.read(config.CONFIG_PATH, encoding="utf-8")
        except Exception:
            pass
        _cfg_cache = (mt, cp)
        return cp


def _cfg_int(key: str, default: int) -> int:
    env = os.environ.get("GUEST_PROXY_" + key.upper())
    if env:
        try:
            return int(env)
        except ValueError:
            pass
    try:
        return _cfg().getint("SETTINGS", key, fallback=default)
    except Exception:
        return default


def _cfg_str(key: str, default: str) -> str:
    env = os.environ.get("GUEST_PROXY_" + key.upper())
    if env:
        return env
    try:
        return (_cfg().get("SETTINGS", key, fallback=default) or default).strip()
    except Exception:
        return default


def is_enabled() -> bool:
    """
    ``[SETTINGS] bypassguest`` in bin/config.ini — 1 = on (default), 0 = off.
    Picked up live (config is mtime-cached), so toggling it in the GUI takes
    effect within one watchdog cycle. Env ``GUEST_PROXY_DISABLE=1`` forces off.
    """
    if os.environ.get("GUEST_PROXY_DISABLE", "").strip() in ("1", "true", "yes"):
        return False
    return _cfg_int("bypassguest", 1) == 1


def _mode() -> str:
    """
    How far the per-device setup goes. Always ``full`` (route + CA + iptables).
    Overridable only via env ``GUEST_PROXY_MODE`` = proxyonly|reverse|ca|full
    (debugging aid; not read from config.ini).
    """
    m = os.environ.get("GUEST_PROXY_MODE", "full").strip().lower()
    return m if m in ("proxyonly", "reverse", "ca", "full") else "full"


def _route() -> str:
    """
    How the emulator's redirected traffic reaches the host proxy:
      dnat    : iptables DNAT straight to the host IP  (default; no adb involved,
                built for sustained all-day traffic)
      reverse : REDIRECT to device:PORT + `adb reverse` tunnel  (fallback; the
                adb server multiplexes every screen's traffic and is a poor bulk
                pipe → drops → in-game "Unstable network connection")
    Override with env ``GUEST_PROXY_ROUTE``.
    """
    r = os.environ.get("GUEST_PROXY_ROUTE", "dnat").strip().lower()
    return r if r in ("dnat", "reverse") else "dnat"


# Host IP as seen from inside the emulator. Auto-detected per device (default
# gateway, then well-known values); override with env GUEST_PROXY_HOST_IP.
_HOST_IP_ENV = os.environ.get("GUEST_PROXY_HOST_IP", "").strip()
_host_ip_cache: Dict[str, str] = {}

_GP_DEBUG = os.environ.get("GUEST_PROXY_DEBUG", "").strip() in ("1", "true", "yes")


TARGET_HOST      = _cfg_str("guest_proxy_host", "rangers-api.line-apps.com")
INTERCEPT_SUFFIX = _cfg_str("guest_proxy_intercept_suffix", "/exapi/nation.nhn")
MOCK_NATION_CODE = _cfg_str("guest_proxy_nation", "US")
PROXY_PORT       = _cfg_int("guest_proxy_port", 8899)
FALLBACK_IP      = _cfg_str("guest_proxy_fallback_ip", "147.92.243.243")
# Seconds to wait before the watchdog does the device-side setup (iptables/CA).
# The host proxy itself is already listening by now, so this only delays when
# the game's traffic starts being *redirected* through it. Short is fine.
STARTUP_SETTLE_SEC = _cfg_int("guest_proxy_settle", 3)

DNS_CACHE_TTL     = 60
UPSTREAM_TIMEOUT  = 15
IDLE_TIMEOUT      = 60
MAX_CONNECTIONS   = 2048     # many screens × keep-alive connections
MAX_REQUEST_BYTES = 1024 * 1024

ANDROID_CACERTS      = "/system/etc/security/cacerts/"
ANDROID_APEX_CACERTS = "/apex/com.android.conscrypt/cacerts/"

CERT_DIR     = os.path.join(config.BASE_DIR, "bin", "certs")
_BUNDLE_CERTS = os.path.join(config.BASE_DIR, "guest_proxy_service_bundle", "certs")
os.makedirs(CERT_DIR, exist_ok=True)

CA_KEY_FILE      = os.path.join(CERT_DIR, "ca_key.pem")
CA_CERT_FILE     = os.path.join(CERT_DIR, "ca_cert.pem")
DOMAIN_CERT_FILE = os.path.join(CERT_DIR, TARGET_HOST + ".crt")
DOMAIN_KEY_FILE  = os.path.join(CERT_DIR, TARGET_HOST + ".key")

_ADB = config._ADB_PATH if os.path.exists(config._ADB_PATH) else "adb"


def _log(msg: str, color: str = Fore.CYAN) -> None:
    try:
        print(f"{color}[GUEST PROXY] {msg}{Style.RESET_ALL}")
    except Exception:
        pass


def _safe(fn, *args) -> None:
    try:
        fn(*args)
    except Exception:
        pass


# --------------------------------------------------------------------------
# module state
# --------------------------------------------------------------------------
_ca_key  = None
_ca_cert = None
_ca_lock = threading.Lock()

_dns_lock  = threading.Lock()
_dns_cache: Tuple[float, List[str]] = (0.0, [])

_server_lock  = threading.Lock()
_proxy_server = None
_proxy_thread = None
_is_running   = threading.Event()
_conn_slots   = threading.BoundedSemaphore(MAX_CONNECTIONS)

_configured_devices: Set[str] = set()
_device_lock = threading.Lock()

# One device-root operation (su / iptables / mount / push) at a time *per device*
# — different emulators have independent su daemons so they can run in parallel,
# but a bot on the same screen also hammers `su -c` (bot_re_gen clears the game's
# shared_prefs that way) so we still serialise our own calls to one screen.
_root_locks: Dict[str, threading.Lock] = {}
_root_locks_guard = threading.Lock()


def _root_lock(serial: str) -> threading.Lock:
    with _root_locks_guard:
        lk = _root_locks.get(serial)
        if lk is None:
            lk = _root_locks[serial] = threading.Lock()
        return lk

_watchdog_started = threading.Event()

_stats_lock = threading.Lock()
_stats = {"connections": 0, "nation_checks": 0, "passthrough": 0,
          "tls_errors": 0, "upstream_errors": 0}


def _bump(key: str, n: int = 1) -> None:
    with _stats_lock:
        _stats[key] += n


def get_stats() -> Dict[str, int]:
    with _stats_lock:
        return dict(_stats)


# --------------------------------------------------------------------------
# fake CA + per-domain leaf certificate (all cached under bin/certs/)
# --------------------------------------------------------------------------
def _atomic_write(path: str, data: bytes) -> None:
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def _seed_certs_from_bundle() -> None:
    """Copy pre-made certs from the bundle into bin/certs/ on first run."""
    if os.path.exists(CA_CERT_FILE) and os.path.exists(CA_KEY_FILE):
        return
    if not os.path.isdir(_BUNDLE_CERTS):
        return
    try:
        for fn in os.listdir(_BUNDLE_CERTS):
            src = os.path.join(_BUNDLE_CERTS, fn)
            dst = os.path.join(CERT_DIR, fn)
            if os.path.isfile(src) and not os.path.exists(dst):
                shutil.copy2(src, dst)
        _log(f"seeded certificates from bundle -> {CERT_DIR}")
    except Exception as e:
        _log(f"cert seed skipped: {e}", Fore.YELLOW)


def _get_or_create_ca():
    global _ca_key, _ca_cert
    with _ca_lock:
        if _ca_key is not None and _ca_cert is not None:
            return _ca_key, _ca_cert

        _seed_certs_from_bundle()

        if os.path.exists(CA_KEY_FILE) and os.path.exists(CA_CERT_FILE):
            with open(CA_KEY_FILE, "rb") as f:
                _ca_key = serialization.load_pem_private_key(f.read(), password=None)
            with open(CA_CERT_FILE, "rb") as f:
                _ca_cert = x509.load_pem_x509_certificate(f.read())
            return _ca_key, _ca_cert

        _log("creating Root CA certificate...")
        _ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([
            x509.NameAttribute(NameOID.COMMON_NAME,       "FastGuest Root CA"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "FastGuest Proxy"),
        ])
        now = datetime.datetime.now(datetime.timezone.utc)
        ski = x509.SubjectKeyIdentifier.from_public_key(_ca_key.public_key())
        _ca_cert = (
            x509.CertificateBuilder()
            .subject_name(name).issuer_name(name)
            .public_key(_ca_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=3650))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .add_extension(x509.KeyUsage(
                digital_signature=True, content_commitment=False,
                key_encipherment=False, data_encipherment=False,
                key_agreement=False, key_cert_sign=True, crl_sign=True,
                encipher_only=False, decipher_only=False), critical=True)
            .add_extension(ski, critical=False)
            .sign(_ca_key, hashes.SHA256())
        )
        _atomic_write(CA_KEY_FILE, _ca_key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption()))
        _atomic_write(CA_CERT_FILE, _ca_cert.public_bytes(serialization.Encoding.PEM))
        return _ca_key, _ca_cert


def _android_ca_hash_filename(ca_cert) -> str:
    """Android trust-store filename: subject_hash_old + '.0'."""
    subject_der = ca_cert.subject.public_bytes()
    digest = hashlib.md5(subject_der).digest()
    value = int.from_bytes(digest[:4], "little")
    return f"{value:08x}.0"


def _create_domain_cert(domain: str) -> Tuple[str, str]:
    cert_path = os.path.join(CERT_DIR, domain + ".crt")
    key_path  = os.path.join(CERT_DIR, domain + ".key")
    if os.path.exists(cert_path) and os.path.exists(key_path):
        return cert_path, key_path

    ca_key, ca_cert = _get_or_create_ca()
    domain_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, domain)])
    now = datetime.datetime.now(datetime.timezone.utc)
    domain_cert = (
        x509.CertificateBuilder()
        .subject_name(subject).issuer_name(ca_cert.subject)
        .public_key(domain_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=397))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(domain)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.KeyUsage(
            digital_signature=True, content_commitment=False,
            key_encipherment=True, data_encipherment=False,
            key_agreement=False, key_cert_sign=False, crl_sign=False,
            encipher_only=False, decipher_only=False), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(domain_key.public_key()),
                       critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
                       critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    _atomic_write(key_path, domain_key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()))
    _atomic_write(cert_path, domain_cert.public_bytes(serialization.Encoding.PEM))
    return cert_path, key_path


def regenerate_certs() -> None:
    """Delete cached CA + leaf certs so they are re-minted."""
    global _ca_key, _ca_cert
    with _ca_lock:
        for p in (CA_KEY_FILE, CA_CERT_FILE, DOMAIN_CERT_FILE, DOMAIN_KEY_FILE):
            try:
                os.remove(p)
            except FileNotFoundError:
                pass
        _ca_key = _ca_cert = None
    _get_or_create_ca()
    _create_domain_cert(TARGET_HOST)
    with _device_lock:
        _configured_devices.clear()
    _log("certificates regenerated")


def ca_hash_filename() -> str:
    _, ca_cert = _get_or_create_ca()
    return _android_ca_hash_filename(ca_cert)


# --------------------------------------------------------------------------
# the MITM proxy
# --------------------------------------------------------------------------
def _resolve_target_ips() -> List[str]:
    global _dns_cache
    now = time.monotonic()
    with _dns_lock:
        ts, ips = _dns_cache
        if ips and now - ts < DNS_CACHE_TTL:
            return ips
    try:
        _, _, resolved = socket.gethostbyname_ex(TARGET_HOST)
        ips = resolved or [FALLBACK_IP]
    except OSError:
        ips = [FALLBACK_IP]
    with _dns_lock:
        _dns_cache = (now, ips)
    return ips


def _gp_errlog(text: str) -> None:
    """Append a passthrough failure to outputID/error/guest_proxy.log (best effort)."""
    try:
        os.makedirs(config.ERROR_DIR, exist_ok=True)
        with open(os.path.join(config.ERROR_DIR, "guest_proxy.log"), "a",
                  encoding="utf-8") as f:
            f.write(f"[{datetime.datetime.now():%Y-%m-%d %H:%M:%S}] {text}\n")
    except Exception:
        pass


def _tune_sock(s: socket.socket) -> None:
    """Long-haul TCP: keepalive + nodelay so all-day connections stay healthy."""
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except OSError:
        pass


def _recv_http_request(sock: ssl.SSLSocket) -> bytes:
    """Read one HTTP/1.1 request (headers + Content-Length body). Never raises —
    returns whatever was received so the caller can still forward it."""
    buf = b""
    try:
        while b"\r\n\r\n" not in buf:
            chunk = sock.recv(65536)
            if not chunk:
                return buf
            buf += chunk
            if len(buf) > MAX_REQUEST_BYTES:
                return buf
    except (ssl.SSLError, OSError):
        return buf

    head, _, rest = buf.partition(b"\r\n\r\n")
    content_length = 0
    for line in head.split(b"\r\n")[1:]:
        if line.lower().startswith(b"content-length:"):
            try:
                content_length = int(line.split(b":", 1)[1].strip())
            except ValueError:
                content_length = 0
            break

    try:
        while len(rest) < content_length and len(buf) <= MAX_REQUEST_BYTES:
            chunk = sock.recv(65536)
            if not chunk:
                break
            rest += chunk
            buf += chunk
    except (ssl.SSLError, OSError):
        pass
    return buf


def _send_all(sock: socket.socket, data: bytes) -> None:
    view = memoryview(data)
    while view:
        try:
            sent = sock.send(view)
            view = view[sent:]
        except (ssl.SSLWantReadError, ssl.SSLWantWriteError, BlockingIOError):
            select.select([], [sock], [], 5)
        except OSError as e:
            if e.errno in (errno.EPIPE, errno.ECONNRESET):
                return
            raise


def _pump(a: socket.socket, b: socket.socket) -> None:
    """
    Relay bytes both ways until a side actually closes or errors. A plain idle
    period is NOT a reason to close - the game keeps persistent (keep-alive)
    connections open between requests, and tearing one down mid-session is
    exactly what surfaces as "Unstable network connection" in-game. Only a very
    long silence (15 min) trips the safety valve.
    """
    HARD_IDLE = 900
    socks = [a, b]
    for s in socks:
        s.setblocking(False)
    try:
        while True:
            readable, _, errored = select.select(socks, [], socks, HARD_IDLE)
            if errored:
                return
            if not readable:
                return          # 15 min of total silence -> give up
            for src in readable:
                dst = b if src is a else a
                try:
                    data = src.recv(65536)
                except (ssl.SSLWantReadError, ssl.SSLWantWriteError, BlockingIOError):
                    continue
                except OSError:
                    return
                if not data:
                    return
                try:
                    _send_all(dst, data)
                    if isinstance(src, ssl.SSLSocket):
                        while src.pending():
                            extra = src.recv(65536)
                            if not extra:
                                return
                            _send_all(dst, extra)
                except OSError:
                    return
    finally:
        for s in socks:
            try:
                s.setblocking(True)
            except OSError:
                pass


_firewall_done = threading.Event()


def _ensure_firewall_open() -> None:
    """Best-effort inbound allow rule for the proxy port (dnat route). Needs admin;
    silently no-ops otherwise (user can add it by hand or use GUEST_PROXY_ROUTE=reverse)."""
    if _firewall_done.is_set() or os.name != "nt":
        return
    _firewall_done.set()
    try:
        subprocess.run(
            ["netsh", "advfirewall", "firewall", "add", "rule",
             f"name=GuestProxy{PROXY_PORT}", "dir=in", "action=allow",
             "protocol=TCP", f"localport={PROXY_PORT}"],
            capture_output=True, timeout=10, startupinfo=config._no_window())
    except Exception:
        pass


_UPSTREAM_CTX = ssl.create_default_context() if _HAS_CRYPTO else None
if _UPSTREAM_CTX is not None:
    _UPSTREAM_CTX_INSECURE = ssl.create_default_context()
    _UPSTREAM_CTX_INSECURE.check_hostname = False
    _UPSTREAM_CTX_INSECURE.verify_mode = ssl.CERT_NONE
else:
    _UPSTREAM_CTX_INSECURE = None


def _connect_upstream(upstream_dialer=None) -> Optional[ssl.SSLSocket]:
    """
    Real TLS connection to rangers-api. Tries every resolved IP; if the host's
    CA store can't verify the real cert (outdated bundle, corp MITM, …) it falls
    back to an unverified connection rather than failing the game's request.
    """
    ips = _resolve_target_ips()
    last = None
    for ctx, tag in ((_UPSTREAM_CTX, "verify"), (_UPSTREAM_CTX_INSECURE, "noverify")):
        if upstream_dialer is not None:
            try:
                raw = upstream_dialer(ips, TARGET_HOST)
                if raw is None:
                    raise OSError("upstream dialer returned None")
                _tune_sock(raw)
                raw.settimeout(30)
                return ctx.wrap_socket(raw, server_hostname=TARGET_HOST)
            except ssl.SSLCertVerificationError as e:
                last = e
                continue
            except (ssl.SSLError, OSError) as e:
                last = e
                continue
        for ip in ips:
            try:
                raw = socket.create_connection((ip, 443), timeout=UPSTREAM_TIMEOUT)
                _tune_sock(raw)
                raw.settimeout(30)
                return ctx.wrap_socket(raw, server_hostname=TARGET_HOST)
            except ssl.SSLCertVerificationError as e:
                last = e
                continue          # try next IP, then the noverify context
            except (ssl.SSLError, OSError) as e:
                last = e
                continue
        if tag == "verify" and not isinstance(last, ssl.SSLCertVerificationError):
            break                 # non-cert failure → noverify won't help
    global _dns_cache
    with _dns_lock:               # force a fresh DNS lookup next time
        _dns_cache = (0.0, [])
    _gp_errlog(f"upstream connect failed (ips={ips}): {last!r}")
    return None


def _tls_mode() -> str:
    """
    mitm : terminate every TLS connection (breaks the game — its LINE Trident
           SDK pins to GlobalSign Root CA R3 and rejects our cert)
    raw  : never terminate — pure TCP splice to the real server (nation-check
           NOT spoofed; for testing)
    auto : (default) raw-passthrough everything, but MITM the first connection(s)
           of each fresh burst to catch the (unpinned) nation-check
    """
    m = os.environ.get("GUEST_PROXY_TLS", "auto").strip().lower()
    return m if m in ("mitm", "raw", "auto") else "auto"


_hunt_lock      = threading.Lock()
_pin_fail_until = 0.0      # back off MITM until this monotonic time (a client just rejected our cert)
_PIN_BACKOFF    = 8.0


def _looks_pinned(ch: dict) -> bool:
    """
    True for LINE Rangers' pinned API calls (LINE Trident SDK — pins to
    GlobalSign Root CA R3, rejects our cert with TLSV1_ALERT_UNKNOWN_CA).

    Observed on this game (v12.x): every pinned connection offers HTTP/2 in
    ALPN (`h2`); the unpinned calls we must MITM — the `/exapi/nation.nhn`
    region check and `/push/register` — never offer `h2`. That single bit is
    the reliable discriminator (both pinned and nation use the same 79-cipher
    BoringSSL hello otherwise).
    """
    return "h2" in ch.get("alpn", [])


def _should_mitm(ch: dict) -> bool:
    """
    Decide whether to terminate TLS. Default (`auto`): MITM only connections
    that don't look pinned (no `h2` ALPN) — that's the nation-check + a couple
    of other harmless Conscrypt calls; everything pinned is spliced raw. A
    recent pin rejection (our heuristic was wrong for some call) forces raw for
    a short back-off so the game's retry succeeds.
    """
    mode = _tls_mode()
    if mode == "raw":
        return False
    if mode == "mitm":
        return True
    if _looks_pinned(ch):
        return False
    if time.monotonic() < _pin_fail_until:
        return False
    return True


def _note_pin_failure() -> bool:
    """Extend the raw-passthrough back-off. Returns True if this starts a new
    back-off window (so the caller logs only once per burst)."""
    with _hunt_lock:
        global _pin_fail_until
        now = time.monotonic()
        first = now >= _pin_fail_until
        _pin_fail_until = now + _PIN_BACKOFF
        return first


def _parse_client_hello(data: bytes) -> dict:
    """Minimal TLS ClientHello parser -> {sni, ciphers, exts, alpn} for fingerprinting."""
    out = {"sni": "", "ciphers": [], "exts": [], "alpn": []}
    try:
        if len(data) < 43 or data[0] != 0x16:
            return out
        # record header 5, handshake header 4, version 2, random 32
        p = 5 + 4 + 2 + 32
        sid_len = data[p]; p += 1 + sid_len
        cs_len = int.from_bytes(data[p:p+2], "big"); p += 2
        out["ciphers"] = [int.from_bytes(data[p+i:p+i+2], "big") for i in range(0, cs_len, 2)]
        p += cs_len
        comp_len = data[p]; p += 1 + comp_len
        if p + 2 > len(data):
            return out
        ext_total = int.from_bytes(data[p:p+2], "big"); p += 2
        end = p + ext_total
        while p + 4 <= end and p + 4 <= len(data):
            et = int.from_bytes(data[p:p+2], "big")
            el = int.from_bytes(data[p+2:p+4], "big")
            body = data[p+4:p+4+el]
            out["exts"].append(et)
            if et == 0 and len(body) >= 5:                      # SNI
                out["sni"] = body[5:5+int.from_bytes(body[3:5], "big")].decode("latin-1", "ignore")
            elif et == 16 and len(body) >= 2:                    # ALPN
                q = 2
                while q + 1 <= len(body):
                    ln = body[q]; q += 1
                    out["alpn"].append(body[q:q+ln].decode("latin-1", "ignore")); q += ln
            p += 4 + el
    except Exception:
        pass
    return out


def _raw_tunnel(raw_sock: socket.socket, prefix: bytes, upstream_dialer=None) -> None:
    """Pure TCP relay client <-> real server. TLS is end-to-end, untouched, so
    the game's certificate pinning is satisfied normally."""
    upstream = None
    try:
        if upstream_dialer is not None:
            upstream = upstream_dialer(_resolve_target_ips(), TARGET_HOST)
        else:
            for ip in _resolve_target_ips():
                try:
                    upstream = socket.create_connection((ip, 443), timeout=UPSTREAM_TIMEOUT)
                    break
                except OSError:
                    upstream = None
        if upstream is None:
            _bump("upstream_errors")
            return
        _tune_sock(upstream)
        if prefix:
            upstream.sendall(prefix)
        _bump("passthrough")
        _pump(raw_sock, upstream)
    except OSError:
        pass
    finally:
        for s in (upstream, raw_sock):
            try:
                if s is not None:
                    s.close()
            except OSError:
                pass


def _handle_raw_client(raw_sock: socket.socket, server_ctx,
                       upstream_dialer=None, release_slot: bool = True) -> None:
    """
    One intercepted connection on its own thread. Default is a transparent TCP
    tunnel (pinning-safe); we only terminate TLS to answer the nation-check,
    which we hunt for on the first connections of each burst.
    """
    ssl_client: Optional[ssl.SSLSocket] = None
    ssl_remote: Optional[ssl.SSLSocket] = None
    try:
        _tune_sock(raw_sock)
        raw_sock.settimeout(20)

        # peek the ClientHello so raw mode can forward it verbatim
        try:
            hello = raw_sock.recv(4096, socket.MSG_PEEK)
        except OSError:
            return
        if not hello:
            return

        ch = _parse_client_hello(hello)
        do_mitm = _should_mitm(ch)
        if _GP_DEBUG:
            _gp_errlog(f"ClientHello sni={ch['sni']!r} alpn={ch['alpn']} "
                       f"nciph={len(ch['ciphers'])} exts={ch['exts']} "
                       f"-> {'MITM' if do_mitm else 'raw'}")

        if not do_mitm:
            raw_sock.settimeout(None)
            _raw_tunnel(raw_sock, b"", upstream_dialer=upstream_dialer)  # ClientHello still queued on the socket
            return

        try:
            ssl_client = server_ctx.wrap_socket(raw_sock, server_side=True)
        except ssl.SSLEOFError:
            return
        except (ssl.SSLError, OSError) as e:
            # a pinned client rejected our cert — back off so its retry goes raw
            first = _note_pin_failure()
            _bump("tls_errors")
            if first:
                _gp_errlog(f"client handshake rejected (pinned), raw-passthrough "
                           f"for {int(_PIN_BACKOFF)}s: {type(e).__name__}: {e}")
            return

        ssl_client.settimeout(180)

        req_bytes = _recv_http_request(ssl_client)
        while req_bytes:
            first_line = req_bytes.split(b"\r\n", 1)[0].decode("latin-1", "ignore")
            parts = first_line.split(" ")
            method = parts[0].upper() if parts else ""
            path   = urlsplit(parts[1]).path if len(parts) > 1 else ""
            if _GP_DEBUG:
                _gp_errlog(f"MITM request: {method} {path}")

            if method in ("GET", "POST", "HEAD") and path.endswith(INTERCEPT_SUFFIX):
                body = MOCK_NATION_CODE.encode()
                resp = (
                    b"HTTP/1.1 200 OK\r\n"
                    b"Server: nginx\r\n"
                    b"Content-Type: text/plain;charset=ISO-8859-1\r\n"
                    b"Content-Length: " + str(len(body)).encode() + b"\r\n"
                    b"Connection: keep-alive\r\n"
                    b"\r\n" + body
                )
                try:
                    ssl_client.sendall(resp)
                except OSError:
                    return
                _bump("nation_checks")
                _log(f"nation-check intercepted -> {MOCK_NATION_CODE}", Fore.GREEN)
                try:
                    req_bytes = _recv_http_request(ssl_client)
                except (ssl.SSLError, OSError):
                    return
                continue
            break                       # non-nation request -> passthrough below

        if not req_bytes:
            return

        ssl_remote = _connect_upstream(upstream_dialer=upstream_dialer)
        if ssl_remote is None:
            _bump("upstream_errors")
            # tell the game explicitly instead of dropping silently → clean retry
            try:
                ssl_client.sendall(
                    b"HTTP/1.1 503 Service Unavailable\r\n"
                    b"Content-Length: 0\r\nConnection: close\r\n\r\n")
            except OSError:
                pass
            return

        try:
            ssl_remote.sendall(req_bytes)
        except (ssl.SSLError, OSError) as e:
            _bump("upstream_errors")
            _gp_errlog(f"upstream send failed: {e!r}")
            return
        _bump("passthrough")
        _pump(ssl_client, ssl_remote)
    except (ssl.SSLError, ValueError, OSError):
        _bump("tls_errors")
    except Exception as e:
        _bump("tls_errors")
        _gp_errlog(f"handler error: {e!r}")
    finally:
        for s in (ssl_remote, ssl_client, raw_sock):
            try:
                if s is not None:
                    s.close()
            except OSError:
                pass
        if release_slot:
            _conn_slots.release()


_cached_server_ctx = None


def _get_or_build_server_ctx():
    global _cached_server_ctx
    if _cached_server_ctx is not None:
        return _cached_server_ctx
    if not _HAS_CRYPTO:
        return None
    cert_file, key_file = _create_domain_cert(TARGET_HOST)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(certfile=cert_file, keyfile=key_file)
    try:
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.set_ciphers("DEFAULT:@SECLEVEL=1")
        ctx.set_alpn_protocols(["http/1.1"])
    except (ssl.SSLError, ValueError, AttributeError):
        pass
    _cached_server_ctx = ctx
    return ctx


def handle_bridged_client(raw_sock: socket.socket, upstream_dialer=None) -> None:
    """Handle a TARGET_HOST TLS stream forwarded from proxy_bridge with upstream proxy dialer."""
    ctx = _get_or_build_server_ctx()
    if ctx is None:
        try:
            raw_sock.close()
        except OSError:
            pass
        return
    _handle_raw_client(raw_sock, ctx, upstream_dialer=upstream_dialer, release_slot=False)


def ensure_proxy_running() -> bool:
    """
    Start the background MITM server (idempotent per-process singleton).

    Only the main GUI process ever binds the port. Bot worker processes
    (``config.IN_BOT_PROCESS``) must never bind it — on Windows ``SO_REUSEADDR``
    would let a second bind succeed and silently hijack the listener.
    """
    global _proxy_server, _proxy_thread
    if getattr(config, "IN_BOT_PROCESS", False):
        return False
    if not _HAS_CRYPTO:
        _log("`cryptography` not installed - proxy disabled "
             "(pip install cryptography)", Fore.RED)
        return False
    with _server_lock:
        if _is_running.is_set() and _proxy_thread is not None and _proxy_thread.is_alive():
            return True
        # stale thread: fall through and rebuild
        _is_running.clear()

        try:
            cert_file, key_file = _create_domain_cert(TARGET_HOST)
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(certfile=cert_file, keyfile=key_file)
            # Be maximally permissive to the game's TLS client: allow TLS 1.2
            # (some native/BoringSSL clients don't do 1.3 through a proxy),
            # every cipher, and both HTTP protocols.
            try:
                ctx.minimum_version = ssl.TLSVersion.TLSv1_2
                ctx.set_ciphers("DEFAULT:@SECLEVEL=1")
                ctx.set_alpn_protocols(["http/1.1"])
            except (ssl.SSLError, ValueError, AttributeError):
                pass

            # dnat route: the emulator connects to the host's LAN/gateway IP, so
            # the proxy must listen on all interfaces. reverse route: the adb
            # tunnel terminates on host loopback, so 127.0.0.1 is enough.
            bind_host = "0.0.0.0" if _route() == "dnat" else "127.0.0.1"
            if bind_host == "0.0.0.0":
                _ensure_firewall_open()
            server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server.bind((bind_host, PROXY_PORT))
            server.listen(256)
            # blocking accept — no 1 s poll wakeups; stop_proxy() closes the
            # socket which makes accept() raise straight away
            server.settimeout(None)
        except OSError as e:
            _log(f"cannot bind {bind_host}:{PROXY_PORT}: {e}", Fore.RED)
            return False

        def accept_loop():
            while _is_running.is_set():
                try:
                    raw_sock, _addr = server.accept()
                except (OSError, socket.timeout):
                    break
                if not _is_running.is_set():
                    try:
                        raw_sock.close()
                    except OSError:
                        pass
                    break
                if not _conn_slots.acquire(blocking=False):
                    try:
                        raw_sock.close()
                    except OSError:
                        pass
                    continue
                _bump("connections")
                # Hand off IMMEDIATELY — the TLS handshake happens on the worker
                # thread, never here, so one slow client can't stall the rest.
                threading.Thread(target=_handle_raw_client, args=(raw_sock, ctx),
                                 daemon=True).start()
            try:
                server.close()
            except OSError:
                pass

        _proxy_server = server
        _is_running.set()
        _proxy_thread = threading.Thread(target=accept_loop, daemon=True,
                                         name="GuestProxyServer")
        _proxy_thread.start()
        _log(f"listening on {bind_host}:{PROXY_PORT}  (route={_route()} "
             f"nation -> {MOCK_NATION_CODE}, CA {ca_hash_filename()})", Fore.GREEN)
        return True


def stop_proxy() -> None:
    global _proxy_server, _proxy_thread
    with _server_lock:
        if not _is_running.is_set():
            return
        _is_running.clear()
        srv, thread = _proxy_server, _proxy_thread
        _proxy_server = _proxy_thread = None
    if srv is not None:
        try:
            srv.close()
        except OSError:
            pass
    if thread is not None:
        thread.join(timeout=3)
    _log("stopped")


def is_running() -> bool:
    return _is_running.is_set() and _proxy_thread is not None and _proxy_thread.is_alive()


def proxy_status() -> Dict[str, object]:
    with _device_lock:
        devices = sorted(_configured_devices)
    return {
        "enabled": is_enabled(),
        "running": is_running(),
        "port": PROXY_PORT,
        "nation": MOCK_NATION_CODE,
        "target_host": TARGET_HOST,
        "target_ips": _resolve_target_ips(),
        "ca_hash": ca_hash_filename(),
        "configured_devices": devices,
        "stats": get_stats(),
    }


# --------------------------------------------------------------------------
# emulator (device) setup / teardown
#
# Needs root on the emulator, obtained via `su` (MuMu's built-in). We
# deliberately never run `adb root` here: on MuMu it restarts adbd, which drops
# every live ADB connection (each bot's ppadb client + all `adb reverse`
# tunnels) and makes the running bots crash. `su -c` / `su 0` do the same job
# without touching adbd.
# --------------------------------------------------------------------------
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


# serial -> "adb" (adbd already root) | "su -c" | "su 0" | "none"
_root_mode: Dict[str, str] = {}
_root_mode_lock = threading.Lock()


def _detect_root(serial: str, recheck: bool = False) -> str:
    with _root_mode_lock:
        cached = _root_mode.get(serial)
    if cached and cached != "none" and not recheck:
        return cached

    mode = "none"
    with _root_lock(serial):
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
    """Run `cmd` as root via whichever `su` form this device accepts.
    Serialised per-device (bots also drive that screen's `su`)."""
    mode = _detect_root(serial)
    if mode == "none":
        return ""
    with _root_lock(serial):
        if mode == "adb":
            return _shell(serial, cmd, timeout)
        escaped = cmd.replace("'", r"'\''")
        if mode == "su -c":
            return _shell(serial, f"su -c '{escaped}'", timeout)
        return _shell(serial, f"su 0 sh -c '{escaped}'", timeout)


def _run_root_script(serial: str, script_text: str) -> str:
    """Push a shell script and run it as root (robust vs. long inline `su -c`)."""
    import tempfile
    remote = "/data/local/tmp/gp_setup.sh"
    fd, local = tempfile.mkstemp(suffix=".sh")
    try:
        with os.fdopen(fd, "w", newline="\n") as f:
            f.write(script_text)
        _adb(serial, "push", local, remote, timeout=20)
    finally:
        try:
            os.remove(local)
        except OSError:
            pass
    return _su(serial, f"sh {remote}", timeout=40)


def _reverse_active(serial: str) -> bool:
    try:
        out = _adb(serial, "reverse", "--list", timeout=8).stdout
    except Exception:
        return False
    return f"tcp:{PROXY_PORT} tcp:{PROXY_PORT}" in out


def ensure_reverse(serial: str) -> bool:
    """`adb reverse` tunnel (only used by the `reverse` route)."""
    if not is_enabled() or not serial or _route() != "reverse":
        return False
    try:
        _adb(serial, "reverse", f"tcp:{PROXY_PORT}", f"tcp:{PROXY_PORT}", timeout=10)
        return True
    except Exception:
        return False


# --------------------------------------------------------------------------
# routing: how the redirected :443 traffic reaches the host proxy
# --------------------------------------------------------------------------
def _host_lan_ips() -> List[str]:
    ips = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in ips and not ip.startswith("127."):
                ips.append(ip)
    except OSError:
        pass
    return ips


def _probe_from_device(serial: str, ip: str) -> bool:
    """True if the emulator can open a TCP connection to ip:PROXY_PORT."""
    cmd = (f"(toybox nc -w 3 {ip} {PROXY_PORT} </dev/null >/dev/null 2>&1 && echo OPEN) "
           f"|| (nc -w 3 {ip} {PROXY_PORT} </dev/null >/dev/null 2>&1 && echo OPEN) "
           f"|| echo SHUT")
    return "OPEN" in _shell(serial, cmd, timeout=10)


def _detect_host_ip(serial: str) -> str:
    """
    The host address the emulator can actually reach the proxy on. `10.0.2.2`
    (the AOSP/MuMu host alias) works on essentially every MuMu, so it's tried
    first; the default gateway and the host's LAN IPs are fallbacks. Each is
    probed with a real TCP connect from the device. Cached per serial.
    """
    if _HOST_IP_ENV:
        return _HOST_IP_ENV
    cached = _host_ip_cache.get(serial)
    if cached:
        return cached

    candidates: List[str] = ["10.0.2.2"]
    if _probe_from_device(serial, "10.0.2.2"):
        _host_ip_cache[serial] = "10.0.2.2"
        _log(f"{serial}: host reachable at 10.0.2.2:{PROXY_PORT}", Fore.GREEN)
        return "10.0.2.2"

    try:
        for line in _shell(serial, "ip route", timeout=8).splitlines():
            if line.startswith("default via "):
                gw = line.split()[2].strip()
                if _valid_ipv4(gw):
                    candidates.append(gw)
                break
    except Exception:
        pass
    candidates.extend(_host_lan_ips())

    chosen = candidates[0]
    for ip in candidates[1:]:
        if _probe_from_device(serial, ip):
            chosen = ip
            _log(f"{serial}: host reachable at {ip}:{PROXY_PORT}", Fore.GREEN)
            break
    else:
        _log(f"{serial}: no candidate host IP answered on :{PROXY_PORT} "
             f"(tried {candidates}) - dnat may not work, try GUEST_PROXY_ROUTE=reverse",
             Fore.YELLOW)

    _host_ip_cache[serial] = chosen
    return chosen


def _valid_ipv4(s: str) -> bool:
    try:
        parts = s.split(".")
        return len(parts) == 4 and all(0 <= int(p) <= 255 for p in parts)
    except (ValueError, AttributeError):
        return False


def _dnat_rules(host_ip: str) -> List[str]:
    rules = []
    for ip in _resolve_target_ips():
        rules.append(f"-p tcp -d {ip} --dport 443 -j DNAT --to-destination {host_ip}:{PROXY_PORT}")
    return rules


def _redirect_rules() -> List[str]:
    return [f"-p tcp -d {ip} --dport 443 -j REDIRECT --to-ports {PROXY_PORT}"
            for ip in _resolve_target_ips()]


def _apply_route(serial: str) -> bool:
    """Install the NAT rule for the active route. Idempotent (-C before -A)."""
    if _route() == "dnat":
        host_ip = _detect_host_ip(serial)
        rules = _dnat_rules(host_ip)
        # DNAT to another host needs the NAT POSTROUTING masquerade too
        masq = f"-p tcp -d {host_ip} --dport {PROXY_PORT} -j MASQUERADE"
        chk = _su(serial, f"iptables -t nat -C POSTROUTING {masq} 2>/dev/null && echo Y || echo N", 12)
        if "Y" not in chk:
            _su(serial, f"iptables -t nat -A POSTROUTING {masq} 2>/dev/null || true", 12)
    else:
        rules = _redirect_rules()

    ok_any = False
    for rule in rules:
        chk = _su(serial, f"iptables -t nat -C OUTPUT {rule} 2>/dev/null && echo Y || echo N", 12)
        if "Y" in chk:
            ok_any = True
            continue
        res = _su(serial, f"iptables -t nat -A OUTPUT {rule} 2>/dev/null && echo OK || echo FAIL", 12)
        if "OK" in res:
            ok_any = True
        else:
            _log(f"iptables {_route()} rule failed on {serial}: {rule}", Fore.YELLOW)
    return ok_any


def _route_rule_present(serial: str) -> bool:
    rules = (_dnat_rules(_detect_host_ip(serial)) if _route() == "dnat"
             else _redirect_rules())
    for rule in rules:
        res = _su(serial, f"iptables -t nat -C OUTPUT {rule} 2>/dev/null && echo Y || echo N", 12)
        if "Y" in res:
            return True
    return False


def _remove_route(serial: str) -> None:
    """Strip BOTH rule styles so a route switch / stale rule never strands a screen."""
    host_ip = _detect_host_ip(serial)
    allrules = _dnat_rules(host_ip) + _redirect_rules()
    for rule in allrules:
        _su(serial, f"iptables -t nat -D OUTPUT {rule} 2>/dev/null || true", 12)
    _su(serial, f"iptables -t nat -D POSTROUTING -p tcp -d {host_ip} --dport {PROXY_PORT} "
                f"-j MASQUERADE 2>/dev/null || true", 12)


def _local_ca_sha256() -> str:
    try:
        with open(CA_CERT_FILE, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return ""


_ca_ok_cache: Set[str] = set()   # serials whose CA we've verified this session


def _ca_installed(serial: str) -> bool:
    """
    True if our current CA is in the device trust store. Once verified for a
    serial it's cached — the tmpfs CA survives until the emulator reboots, and a
    reboot re-triggers full config via rediscovery — so a later `su` hiccup
    (the bot hammering `su -c` on the same screen) can't make us think the CA
    vanished and tear the routing down.
    """
    if serial in _ca_ok_cache:
        return True
    name = ca_hash_filename()
    out = _su(serial, f"sha256sum {ANDROID_CACERTS}{name} 2>/dev/null", timeout=12).strip()
    if out:
        want = _local_ca_sha256()
        if want and out.split()[0] == want:
            _ca_ok_cache.add(serial)
            return True
        return False                          # wrong cert on device -> must reinstall
    # sha256sum unavailable / su busy -> fall back to existence
    ls = _su(serial, f"ls {ANDROID_CACERTS}{name} 2>/dev/null", timeout=12)
    if name in ls:
        _ca_ok_cache.add(serial)
        return True
    return False


def _install_ca(serial: str) -> bool:
    name = ca_hash_filename()
    if _ca_installed(serial):
        return True

    _adb(serial, "push", CA_CERT_FILE, "/data/local/tmp/fastguest_ca.crt", timeout=20)
    script = (
        "#!/system/bin/sh\n"
        "mkdir -p /data/local/tmp/cacerts-tmp\n"
        "cp /system/etc/security/cacerts/* /data/local/tmp/cacerts-tmp/ 2>/dev/null\n"
        f"cp /data/local/tmp/fastguest_ca.crt /data/local/tmp/cacerts-tmp/{name}\n"
        "chmod 644 /data/local/tmp/cacerts-tmp/*\n"
        "mount -t tmpfs tmpfs /system/etc/security/cacerts 2>/dev/null\n"
        "cp /data/local/tmp/cacerts-tmp/* /system/etc/security/cacerts/\n"
        "chmod 644 /system/etc/security/cacerts/*\n"
        "chown root:root /system/etc/security/cacerts/* 2>/dev/null\n"
        "chcon u:object_r:system_file:s0 /system/etc/security/cacerts/* 2>/dev/null\n"
        f"if [ -d {ANDROID_APEX_CACERTS} ]; then\n"
        f"  mount -t tmpfs tmpfs {ANDROID_APEX_CACERTS} 2>/dev/null\n"
        f"  cp /data/local/tmp/cacerts-tmp/* {ANDROID_APEX_CACERTS} 2>/dev/null\n"
        f"  chmod 644 {ANDROID_APEX_CACERTS}* 2>/dev/null\n"
        f"  chcon u:object_r:system_file:s0 {ANDROID_APEX_CACERTS}* 2>/dev/null\n"
        "fi\n"
        f"ls {ANDROID_CACERTS}{name}\n"
    )
    _ca_ok_cache.discard(serial)
    _run_root_script(serial, script)
    ok = _ca_installed(serial)
    if not ok:
        _log(f"CA install could not be verified on {serial}", Fore.YELLOW)
    return ok


# back-compat aliases (call sites elsewhere) -> route-aware implementations
_apply_iptables       = _apply_route
_remove_iptables      = _remove_route
_iptables_rule_present = _route_rule_present


def _tunnel_ok(serial: str) -> bool:
    """Is the path to the host proxy in place? dnat needs nothing; reverse needs the tunnel."""
    if _route() != "reverse":
        return True
    ensure_reverse(serial)
    return _reverse_active(serial)


def setup_device(serial: str, force: bool = False) -> bool:
    """
    Point one emulator at the shared proxy (watchdog only):
      1. route TARGET_HOST:443 to the host proxy — `dnat` straight to the host IP
         (default, no adb involved) or `reverse` via an `adb reverse` tunnel
      2. install the fake Root CA into the system trust store  (root, once)
      3. the iptables NAT rule for the chosen route             (root)

    FAIL-OPEN: the NAT rule is applied only when the path is up AND the CA
    verifies; otherwise it is removed so the screen keeps reaching the real API.
    """
    if not is_enabled() or not serial:
        return False

    stage = _mode()
    rev_ok = _tunnel_ok(serial)

    if stage == "reverse":
        _remove_route(serial)
        with _device_lock:
            (_configured_devices.add if rev_ok else _configured_devices.discard)(serial)
        _log(f"device {serial}: reverse-only mode ({'ok' if rev_ok else 'no tunnel'})",
             Fore.GREEN if rev_ok else Fore.YELLOW)
        return rev_ok

    root = _detect_root(serial, recheck=force)
    if root == "none":
        _log(f"{serial}: no root (su unavailable) - guest proxy skipped for this screen",
             Fore.YELLOW)
        _remove_route(serial)
        with _device_lock:
            _configured_devices.discard(serial)
        return False

    ca_ok = _install_ca(serial) if rev_ok else False

    if stage == "ca":
        _remove_route(serial)
        ok = rev_ok and ca_ok
        with _device_lock:
            (_configured_devices.add if ok else _configured_devices.discard)(serial)
        _log(f"device {serial}: ca mode (reverse={rev_ok} ca={ca_ok})",
             Fore.GREEN if ok else Fore.YELLOW)
        return ok

    # stage == "full". The NAT rule is STICKY — always (re)applied, never torn
    # down here on a transient CA miss. Removing it mid-run while the bot is
    # restarting the game is what made a later loop fail to see GUEST Login:
    # the game hit the DNAT-less window, reached the real server, got its true
    # region. A stuck rule is harmless; a missing one loses the spoof.
    redirect_ok = _apply_route(serial)

    ok = rev_ok and ca_ok and redirect_ok
    with _device_lock:
        if redirect_ok:
            _configured_devices.add(serial)     # route is up = "configured enough"
        elif not ok:
            _configured_devices.discard(serial)

    if ok:
        _log(f"device {serial} configured", Fore.GREEN)
    elif redirect_ok:
        _log(f"device {serial}: route up, CA not yet verified (ca={ca_ok}) - "
             f"will retry", Fore.YELLOW)
    else:
        _log(f"device {serial} not configured (reverse={rev_ok} redirect={redirect_ok})",
             Fore.YELLOW)
    return ok


def _cleanup_all_devices(reason: str = "") -> None:
    """
    Best-effort: strip every guest-proxy iptables redirect + reverse tunnel from
    every visible screen. Run when the feature is turned OFF (so a stale rule
    from a previous session can't strand a screen) and on shutdown.
    """
    serials = _discover_serials()
    if not serials:
        return
    _log(f"cleaning up {len(serials)} screen(s){(' - ' + reason) if reason else ''}",
         Fore.YELLOW)
    for serial in serials:
        try:
            cleanup_device(serial)
        except Exception:
            pass


def _is_fully_configured(serial: str) -> bool:
    stage = _mode()
    if stage == "proxyonly":
        return True
    if not _tunnel_ok(serial):
        return False
    if stage == "reverse":
        return True
    if not _ca_installed(serial):
        return False
    if stage == "ca":
        return True
    return _route_rule_present(serial)


def ensure_device(serial: str) -> bool:
    """Full (re)configure of one screen. Never raises."""
    if not is_enabled():
        return False
    try:
        if _is_fully_configured(serial):
            with _device_lock:
                _configured_devices.add(serial)
            return True
        return setup_device(serial)
    except Exception as e:
        _log(f"ensure_device({serial}) error: {e}", Fore.YELLOW)
        return False


def cleanup_device(serial: str) -> None:
    """Restore one emulator's network state (both route styles + the tunnel)."""
    try:
        _remove_route(serial)
        try:
            _adb(serial, "reverse", "--remove", f"tcp:{PROXY_PORT}", timeout=8)
        except Exception:
            pass
    except Exception as e:
        _log(f"cleanup warning for {serial}: {e}", Fore.YELLOW)
    finally:
        with _device_lock:
            _configured_devices.discard(serial)


# --------------------------------------------------------------------------
# device discovery  +  watchdog
# --------------------------------------------------------------------------
def _discover_serials() -> List[str]:
    """Serials of every screen, from the internal ADB server (fallback: `adb devices`)."""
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
    if serials:
        return serials
    try:
        out = subprocess.run([_ADB, "devices"], capture_output=True, text=True,
                             timeout=8, startupinfo=config._no_window()).stdout
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[1] == "device" and "127.0.0.1" in parts[0]:
                if "7555" not in parts[0]:
                    serials.append(parts[0])
    except Exception:
        pass
    return serials


_deep_check_at: Dict[str, float] = {}   # serial -> last full verify (CA sha256 + route)
_route_check_at: Dict[str, float] = {}  # serial -> last cheap route -C check
_DEEP_CHECK_EVERY  = 600.0
_ROUTE_CHECK_EVERY = 180.0              # 1 `su iptables -C` per screen — catches a silent reboot


def _watchdog_sync_one(serial: str, force_deep: bool = False) -> None:
    """
    Called per screen per watchdog cycle. CPU-frugal:
      * A KNOWN-configured screen does NOTHING here on most cycles — the DNAT
        rule is sticky (we never remove it) and nothing but an emulator reboot
        or a manual flush takes it away, and a reboot drops the serial from
        discovery (handled in the loop). Only every `_DEEP_CHECK_EVERY` s (or
        `force_deep`, i.e. the screen just (re)appeared) does it spend `su` on
        an `iptables -C` + CA sha256 re-verify.
      * `reverse` route keeps re-establishing the tunnel (it really does die).
    """
    if _mode() == "proxyonly":
        return

    if _route() == "reverse" and not _tunnel_ok(serial):
        _remove_route(serial)
        with _device_lock:
            _configured_devices.discard(serial)
        _deep_check_at.pop(serial, None)
        return

    with _device_lock:
        known = serial in _configured_devices

    now = time.monotonic()
    deep_due = force_deep or now - _deep_check_at.get(serial, 0.0) >= _DEEP_CHECK_EVERY

    if known and not deep_due:
        # cheap path: one `su iptables -C` every _ROUTE_CHECK_EVERY s to catch a
        # silent emulator reboot (which flushes iptables). Re-add if gone.
        if (_mode() == "full"
                and now - _route_check_at.get(serial, 0.0) >= _ROUTE_CHECK_EVERY):
            _route_check_at[serial] = now
            if not _route_rule_present(serial) and _detect_root(serial) != "none":
                _log(f"{serial}: NAT rule vanished (reboot?) - re-applying", Fore.YELLOW)
                _apply_route(serial)
        return

    if _is_fully_configured(serial):
        with _device_lock:
            _configured_devices.add(serial)
    else:
        setup_device(serial)
    _deep_check_at[serial] = now
    _route_check_at[serial] = now


def _watchdog_loop(interval: int) -> None:
    _log(f"watchdog started (interval {interval}s)", Fore.GREEN)
    last_report = 0.0
    _last_bad = 0
    was_enabled = is_enabled()
    while True:
        try:
            if not is_enabled():
                if was_enabled:
                    was_enabled = False
                    _log("บายพาสเกรซ: ปิด — ถอด redirect ออกจากทุกจอ", Fore.YELLOW)
                    stop_proxy()
                    _cleanup_all_devices("bypassguest = 0")
                time.sleep(interval)
                continue
            if not was_enabled:
                was_enabled = True
                _log("บายพาสเกรซ: เปิด — เริ่ม proxy + ตั้งค่าจอ", Fore.GREEN)
                _cleanup_all_devices("re-enable: clear any stale rule first")

            if not ensure_proxy_running():
                time.sleep(interval)
                continue

            serials = _discover_serials()
            with _device_lock:
                fresh = [s for s in serials if s not in _configured_devices]

            # Only spawn a worker (which does adb/`su`) for a device that's new,
            # due for its cheap route re-check, or due for its deep verify.
            _now = time.monotonic()
            todo = [s for s in serials
                    if s in fresh
                    or _now - _route_check_at.get(s, 0.0) >= _ROUTE_CHECK_EVERY
                    or _now - _deep_check_at.get(s, 0.0) >= _DEEP_CHECK_EVERY]
            if todo:
                with ThreadPoolExecutor(max_workers=min(8, len(todo))) as ex:
                    futs = {ex.submit(_watchdog_sync_one, s, s in fresh): s for s in todo}
                    for fut in futs:
                        try:
                            fut.result()
                        except Exception as e:
                            _log(f"watchdog: {futs[fut]}: {e}", Fore.YELLOW)

            # drop devices that disappeared (emulator closed / rebooted)
            _seen = set(serials)
            with _device_lock:
                for gone in list(_configured_devices - _seen):
                    _configured_devices.discard(gone)
            for gone in [s for s in _deep_check_at if s not in _seen]:
                _deep_check_at.pop(gone, None)
            for gone in [s for s in _route_check_at if s not in _seen]:
                _route_check_at.pop(gone, None)

            now = time.monotonic()
            s = get_stats()
            bad = s['tls_errors'] + s['upstream_errors']
            # log only on a real change or every 10 min, and shout if errors pile up
            if (bad > _last_bad and bad > 5) or now - last_report >= 600:
                last_report = now
                _last_bad = bad
                with _device_lock:
                    n = len(_configured_devices)
                col = Fore.RED if bad > s['passthrough'] and bad > 5 else Fore.CYAN
                _log(f"status: devices={n} conns={s['connections']} nation={s['nation_checks']} "
                     f"passthrough={s['passthrough']} tls_err={s['tls_errors']} "
                     f"upstream_err={s['upstream_errors']}", col)
        except Exception as e:
            _log(f"watchdog loop error: {e}", Fore.YELLOW)
        time.sleep(interval)


def _startup_and_run(interval: int) -> None:
    """
    Runs in the watchdog thread. When enabled the proxy is already listening
    (bound synchronously before this thread started). Here we do the device-side
    work: wait a short settle for ADB discovery, clear any redirect a previous
    session left behind, then run the polling loop (which also handles a later
    on/off toggle of ``bypassguest``).
    """
    if not is_enabled():
        _watchdog_loop(interval)     # loop polls the toggle and configures when turned on
        return

    ensure_proxy_running()   # idempotent; already up, this is just a safety net

    if _mode() == "proxyonly":
        _log("mode=proxyonly - host proxy only, no adb/su on any screen", Fore.YELLOW)
        _watchdog_loop(interval)
        return

    time.sleep(STARTUP_SETTLE_SEC)

    serials: List[str] = []
    for _ in range(15):
        serials = _discover_serials()
        if serials:
            break
        time.sleep(1)

    if serials:
        _log(f"startup cleanup on {len(serials)} screen(s) - removing any stale redirect",
             Fore.YELLOW)
        with ThreadPoolExecutor(max_workers=min(8, len(serials))) as ex:
            list(ex.map(lambda s: _safe(cleanup_device, s), serials))

    _watchdog_loop(interval)


def start_guest_proxy_watchdog(interval: int = 0) -> None:
    """
    Start the watchdog thread. If enabled ([SETTINGS] bypassguest = 1) the proxy
    port is bound NOW (a ~ms main-thread socket bind) so the country check is
    intercepted from t=0. The watchdog thread also honours a later toggle: flip
    `bypassguest` in the GUI and it starts/stops within one cycle. Call once.
    """
    if _watchdog_started.is_set():
        return
    _watchdog_started.set()
    if interval <= 0:
        interval = max(10, _cfg_int("guest_proxy_interval", 30))

    if is_enabled():
        try:
            ensure_proxy_running()
        except Exception as e:
            _log(f"immediate proxy start failed ({e}) - watchdog will retry", Fore.YELLOW)
    else:
        _log("บายพาสเกรซ ปิดอยู่ ([SETTINGS] bypassguest = 0) - watchdog standing by",
             Fore.YELLOW)

    threading.Thread(target=_startup_and_run, args=(interval,), daemon=True,
                     name="GuestProxyWatchdog").start()
