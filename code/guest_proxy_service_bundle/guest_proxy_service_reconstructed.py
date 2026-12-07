
from __future__ import annotations

import os
import sys
import ssl
import time
import errno
import socket
import select
import hashlib
import logging
import datetime
import threading
import subprocess
from urllib.parse import urlsplit
from typing import Dict, List, Optional, Tuple, Set

# `config` first: it sets ADBUTILS_ADB_PATH before adbutils is imported.
import code.guest_proxy_service_bundle.config as config  # noqa

try:
    from adbutils import adb, AdbDevice
    from cryptography import x509
    from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
except ImportError:                                                  # pragma: no cover
    subprocess.check_call([sys.executable, "-m", "pip", "install",
                           "adbutils", "cryptography"])
    from adbutils import adb, AdbDevice
    from cryptography import x509
    from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

log = logging.getLogger(__name__)

# --------------------------------------------------------------------------
# Constants (mirrored from config so existing importers keep working)
# --------------------------------------------------------------------------
TARGET_HOST      = config.TARGET_HOST
INTERCEPT_PATH   = "/v12.2/exapi/nation.nhn"          # kept for reference
INTERCEPT_SUFFIX = config.INTERCEPT_SUFFIX
MOCK_NATION_CODE = config.MOCK_NATION_CODE
PROXY_PORT       = config.PROXY_PORT
_FALLBACK_IP     = config.FALLBACK_IP

DATA_BASE_PATH   = config.DATA_BASE_PATH
CERT_DIR         = config.CERT_DIR
os.makedirs(CERT_DIR, exist_ok=True)

CA_KEY_FILE      = os.path.join(CERT_DIR, "ca_key.pem")
CA_CERT_FILE     = os.path.join(CERT_DIR, "ca_cert.pem")
DOMAIN_CERT_FILE = os.path.join(CERT_DIR, TARGET_HOST + ".crt")
DOMAIN_KEY_FILE  = os.path.join(CERT_DIR, TARGET_HOST + ".key")

ANDROID_CACERTS      = config.ANDROID_CACERTS
ANDROID_APEX_CACERTS = config.ANDROID_APEX_CACERTS

# module-level singletons / state
_configured_devices: Set[str] = set()

_ca_key  = None   # RSAPrivateKey
_ca_cert = None   # x509.Certificate
_ca_lock = threading.Lock()

_dns_lock  = threading.Lock()
_dns_cache: Tuple[float, List[str]] = (0.0, [])

_server_lock            = threading.Lock()
_proxy_server           = None
_proxy_thread           = None
_is_running             = threading.Event()
_nation_check_completed = threading.Event()
_conn_slots             = threading.BoundedSemaphore(config.MAX_CONNECTIONS)

# lightweight runtime stats
_stats_lock = threading.Lock()
_stats = {
    "connections": 0,
    "nation_checks": 0,
    "passthrough": 0,
    "tls_errors": 0,
    "upstream_errors": 0,
}


def _bump(key: str, n: int = 1) -> None:
    with _stats_lock:
        _stats[key] += n


def get_stats() -> Dict[str, int]:
    with _stats_lock:
        return dict(_stats)


# --------------------------------------------------------------------------
# Fake CA + per-domain leaf certificates
# --------------------------------------------------------------------------
def _get_or_create_ca():
    """Load certs/ca_key.pem + ca_cert.pem, or mint a fresh self-signed CA."""
    global _ca_key, _ca_cert
    with _ca_lock:
        if _ca_key is not None and _ca_cert is not None:
            return _ca_key, _ca_cert

        if os.path.exists(CA_KEY_FILE) and os.path.exists(CA_CERT_FILE):
            with open(CA_KEY_FILE, "rb") as f:
                _ca_key = serialization.load_pem_private_key(f.read(), password=None)
            with open(CA_CERT_FILE, "rb") as f:
                _ca_cert = x509.load_pem_x509_certificate(f.read())
            return _ca_key, _ca_cert

        log.info("[GUEST PROXY]  Creating Root CA certificate...")
        _ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

        name = x509.Name([
            x509.NameAttribute(NameOID.COMMON_NAME,       "FastGuest Root CA"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "FastGuest Proxy"),
        ])
        now = datetime.datetime.now(datetime.timezone.utc)
        ski = x509.SubjectKeyIdentifier.from_public_key(_ca_key.public_key())
        _ca_cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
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
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption()))
        _atomic_write(CA_CERT_FILE, _ca_cert.public_bytes(serialization.Encoding.PEM))
        return _ca_key, _ca_cert


def _atomic_write(path: str, data: bytes) -> None:
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def _android_ca_hash_filename(ca_cert) -> str:
    """
    Android system trust-store filename: MD5 of the DER-encoded subject Name,
    first 4 bytes as a little-endian uint, hex, followed by ".0".
    (Equivalent to `openssl x509 -subject_hash_old`.)
    """
    subject_der = ca_cert.subject.public_bytes()
    digest = hashlib.md5(subject_der).digest()
    value = int.from_bytes(digest[:4], "little")
    return f"{value:08x}.0"


# computed once at import time
CA_KEY, CA_CERT = _get_or_create_ca()
CA_HASH_FILENAME = _android_ca_hash_filename(CA_CERT)


def _create_domain_cert(domain: str) -> Tuple[str, str]:
    """Issue (and cache to certs/<domain>.crt/.key) a leaf cert signed by the fake CA."""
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
        .subject_name(subject)
        .issuer_name(ca_cert.subject)
        .public_key(domain_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=397))     # < 398d: modern TLS limit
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
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()))
    _atomic_write(cert_path, domain_cert.public_bytes(serialization.Encoding.PEM))
    return cert_path, key_path


def regenerate_certs() -> None:
    """Delete cached CA + leaf certs so they are re-minted with current extensions."""
    global _ca_key, _ca_cert, CA_KEY, CA_CERT, CA_HASH_FILENAME
    with _ca_lock:
        for p in (CA_KEY_FILE, CA_CERT_FILE, DOMAIN_CERT_FILE, DOMAIN_KEY_FILE):
            try:
                os.remove(p)
            except FileNotFoundError:
                pass
        _ca_key = _ca_cert = None
    CA_KEY, CA_CERT = _get_or_create_ca()
    CA_HASH_FILENAME = _android_ca_hash_filename(CA_CERT)
    _create_domain_cert(TARGET_HOST)
    log.info("[GUEST PROXY]  certificates regenerated (CA hash %s)", CA_HASH_FILENAME)


# --------------------------------------------------------------------------
# The MITM proxy
# --------------------------------------------------------------------------
def _resolve_target_ips() -> List[str]:
    """Real IPs of the target host, cached for config.DNS_CACHE_TTL seconds."""
    global _dns_cache
    now = time.monotonic()
    with _dns_lock:
        ts, ips = _dns_cache
        if ips and now - ts < config.DNS_CACHE_TTL:
            return ips
    try:
        _, _, resolved = socket.gethostbyname_ex(TARGET_HOST)
        ips = resolved or [_FALLBACK_IP]
    except OSError:
        ips = [_FALLBACK_IP]
    with _dns_lock:
        _dns_cache = (now, ips)
    return ips


def _recv_http_request(sock: ssl.SSLSocket) -> bytes:
    """
    Read a full HTTP/1.1 request: headers up to CRLFCRLF, then a body of
    Content-Length bytes if present. Bounded by config.MAX_REQUEST_BYTES.
    """
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(65536)
        if not chunk:
            return buf
        buf += chunk
        if len(buf) > config.MAX_REQUEST_BYTES:
            raise ValueError("request headers too large")

    head, _, rest = buf.partition(b"\r\n\r\n")
    content_length = 0
    for line in head.split(b"\r\n")[1:]:
        if line.lower().startswith(b"content-length:"):
            try:
                content_length = int(line.split(b":", 1)[1].strip())
            except ValueError:
                content_length = 0
            break

    while len(rest) < content_length:
        if len(buf) > config.MAX_REQUEST_BYTES:
            raise ValueError("request body too large")
        chunk = sock.recv(65536)
        if not chunk:
            break
        rest += chunk
        buf += chunk
    return buf


def _pump(a: socket.socket, b: socket.socket) -> None:
    """Relay bytes both directions until either side closes or goes idle."""
    socks = [a, b]
    for s in socks:
        s.setblocking(False)
    try:
        while True:
            readable, _, errored = select.select(socks, [], socks, config.IDLE_TIMEOUT)
            if errored or not readable:
                return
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
                _send_all(dst, data)
                # drain any bytes buffered inside the TLS layer
                if isinstance(src, ssl.SSLSocket):
                    while src.pending():
                        extra = src.recv(65536)
                        if not extra:
                            return
                        _send_all(dst, extra)
    finally:
        for s in socks:
            try:
                s.setblocking(True)
            except OSError:
                pass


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


def _handle_ssl_client(ssl_client: ssl.SSLSocket) -> None:
    """
    Serve one intercepted TLS connection.
      - path ending in INTERCEPT_SUFFIX -> answer MOCK_NATION_CODE locally
      - anything else                   -> relay verbatim to the real server over real TLS
    """
    ssl_remote: Optional[ssl.SSLSocket] = None
    try:
        ssl_client.settimeout(config.IDLE_TIMEOUT)
        req_bytes = _recv_http_request(ssl_client)
        if not req_bytes:
            return

        first_line = req_bytes.split(b"\r\n", 1)[0].decode("latin-1", "ignore")
        parts = first_line.split(" ")
        method = parts[0].upper() if parts else ""
        path   = urlsplit(parts[1]).path if len(parts) > 1 else ""

        if method in ("GET", "POST") and path.endswith(INTERCEPT_SUFFIX):
            body = MOCK_NATION_CODE.encode()
            resp = (
                b"HTTP/1.1 200 OK\r\n"
                b"Server: nginx\r\n"
                b"Content-Type: text/plain;charset=ISO-8859-1\r\n"
                b"Content-Length: " + str(len(body)).encode() + b"\r\n"
                b"Connection: close\r\n"
                b"\r\n" + body
            )
            ssl_client.sendall(resp)
            _nation_check_completed.set()
            _bump("nation_checks")
            log.info("[GUEST PROXY]  nation-check intercepted -> %s", MOCK_NATION_CODE)
            return

        # passthrough to the real server
        last_err: Optional[Exception] = None
        for dest_ip in _resolve_target_ips():
            try:
                remote = socket.create_connection((dest_ip, 443),
                                                  timeout=config.UPSTREAM_TIMEOUT)
                ctx_out = ssl.create_default_context()
                ssl_remote = ctx_out.wrap_socket(remote, server_hostname=TARGET_HOST)
                break
            except OSError as e:
                last_err = e
                continue
        if ssl_remote is None:
            _bump("upstream_errors")
            log.warning("[GUEST PROXY]  upstream connect failed: %s", last_err)
            return

        ssl_remote.sendall(req_bytes)
        _bump("passthrough")
        _pump(ssl_client, ssl_remote)
    except (ssl.SSLError, ValueError, OSError) as e:
        _bump("tls_errors")
        log.debug("[GUEST PROXY]  client connection dropped: %s", e)
    except Exception:                                                   # noqa: BLE001
        log.exception("[GUEST PROXY]  unexpected error handling connection")
    finally:
        for s in (ssl_remote, ssl_client):
            try:
                if s is not None:
                    s.close()
            except OSError:
                pass
        _conn_slots.release()


def ensure_proxy_running() -> None:
    """Start the background MITM server (idempotent singleton)."""
    global _proxy_server, _proxy_thread
    with _server_lock:
        if _is_running.is_set():
            return

        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(("0.0.0.0", PROXY_PORT))
        server.listen(128)
        server.settimeout(1.0)   # so accept_loop can observe shutdown

        cert_file, key_file = _create_domain_cert(TARGET_HOST)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(certfile=cert_file, keyfile=key_file)

        def accept_loop():
            while _is_running.is_set():
                try:
                    raw_sock, _addr = server.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break

                if not _conn_slots.acquire(blocking=False):
                    log.warning("[GUEST PROXY]  connection limit reached, dropping client")
                    raw_sock.close()
                    continue

                _bump("connections")
                try:
                    ssl_client = ctx.wrap_socket(raw_sock, server_side=True)
                except (ssl.SSLError, OSError):
                    _bump("tls_errors")
                    raw_sock.close()
                    _conn_slots.release()
                    continue
                threading.Thread(target=_handle_ssl_client,
                                 args=(ssl_client,), daemon=True).start()
            try:
                server.close()
            except OSError:
                pass

        _proxy_server = server
        _is_running.set()
        _proxy_thread = threading.Thread(target=accept_loop, daemon=True)
        _proxy_thread.start()
        log.info("[GUEST PROXY]  guest proxy listening on 0.0.0.0:%d", PROXY_PORT)


def stop_proxy() -> None:
    """Stop the background server and wait for the accept loop to exit."""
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
    log.info("[GUEST PROXY]  guest proxy stopped")


def proxy_status() -> Dict[str, object]:
    return {
        "running": _is_running.is_set(),
        "port": PROXY_PORT,
        "target_ips": _resolve_target_ips(),
        "ca_hash": CA_HASH_FILENAME,
        "configured_devices": sorted(_configured_devices),
        "stats": get_stats(),
    }


def begin_nation_check() -> None:
    """Start a fresh wait window for the game's initial country request."""
    _nation_check_completed.clear()
    ensure_proxy_running()


def wait_for_nation_check(timeout: float) -> bool:
    """Return True once the proxy has answered the nation-check route."""
    return _nation_check_completed.wait(timeout)


# --------------------------------------------------------------------------
# Emulator (device) setup / teardown  --  needs an ADB-root emulator
# --------------------------------------------------------------------------
def list_devices() -> List[str]:
    """Serials of all attached devices/emulators that are in the `device` state."""
    out: List[str] = []
    for d in adb.device_list():
        try:
            if d.get_state() == "device":
                out.append(d.serial)
        except Exception:                                              # noqa: BLE001
            out.append(d.serial)
    return out


def _has_root(device: "AdbDevice") -> bool:
    try:
        return device.shell("id -u").strip() == "0"
    except Exception:                                                  # noqa: BLE001
        return False


def _su(device: "AdbDevice", cmd: str) -> str:
    """Run a shell command as root, transparently using `su` when adb is not root."""
    if _has_root(device):
        return device.shell(cmd)
    escaped = cmd.replace("'", r"'\''")
    return device.shell(f"su -c '{escaped}'")


def _install_ca(device: "AdbDevice") -> bool:
    """Install the fake Root CA into the device system trust store (tmpfs overlay)."""
    target = ANDROID_CACERTS + CA_HASH_FILENAME
    check = _su(device, f"ls {target} 2>/dev/null").strip()
    if CA_HASH_FILENAME in check:
        return True

    device.sync.push(CA_CERT_FILE, "/data/local/tmp/fastguest_ca.crt")
    script = (
        "set -e; "
        "mkdir -p /data/local/tmp/cacerts-tmp; "
        "cp /system/etc/security/cacerts/* /data/local/tmp/cacerts-tmp/ 2>/dev/null || true; "
        f"cp /data/local/tmp/fastguest_ca.crt /data/local/tmp/cacerts-tmp/{CA_HASH_FILENAME}; "
        "chmod 644 /data/local/tmp/cacerts-tmp/*; "
        "mount -t tmpfs tmpfs /system/etc/security/cacerts 2>/dev/null || true; "
        "cp /data/local/tmp/cacerts-tmp/* /system/etc/security/cacerts/; "
        "chmod 644 /system/etc/security/cacerts/*; "
        "chown root:root /system/etc/security/cacerts/* 2>/dev/null || true; "
        "chcon u:object_r:system_file:s0 /system/etc/security/cacerts/* 2>/dev/null || true; "
        # Android 14+: the runtime store lives in the conscrypt APEX
        f"if [ -d {ANDROID_APEX_CACERTS} ]; then "
        f"  mount -t tmpfs tmpfs {ANDROID_APEX_CACERTS} 2>/dev/null || true; "
        f"  cp /data/local/tmp/cacerts-tmp/* {ANDROID_APEX_CACERTS} 2>/dev/null || true; "
        f"  chmod 644 {ANDROID_APEX_CACERTS}* 2>/dev/null || true; "
        f"  chcon u:object_r:system_file:s0 {ANDROID_APEX_CACERTS}* 2>/dev/null || true; "
        "fi"
    )
    _su(device, script)
    verify = _su(device, f"ls {target} 2>/dev/null").strip()
    ok = CA_HASH_FILENAME in verify
    if not ok:
        log.warning("[GUEST PROXY]  CA install could not be verified on %s", device.serial)
    return ok


def setup_device(adb_serial: str) -> bool:
    """
    Configure an Android emulator to unlock GUEST login:
      1. Install the fake Root CA into the system trust store
      2. adb reverse tcp:<port> tcp:<port>  (device -> host proxy)
      3. iptables NAT redirect of TARGET_HOST:443 to the local proxy port
    Returns True only if every step verified.
    """
    device: AdbDevice = adb.device(serial=adb_serial)

    if not (_has_root(device) or _su(device, "id -u").strip() == "0"):
        log.error("[GUEST PROXY]  device %s has no root; cannot configure", adb_serial)
        return False

    ca_ok = _install_ca(device)

    # (2) reverse tunnel: device 127.0.0.1:<port> -> host proxy
    try:
        device.reverse(f"tcp:{PROXY_PORT}", f"tcp:{PROXY_PORT}")
    except Exception as e:                                             # noqa: BLE001
        log.error("[GUEST PROXY]  adb reverse failed on %s: %s", adb_serial, e)
        return False
    device.shell("settings put global http_proxy :0")   # no system proxy interference

    # (3) NAT redirect of the game's HTTPS to the local proxy
    redirect_ok = True
    for ip in _resolve_target_ips():
        rule = (f"-p tcp -d {ip} --dport 443 -j REDIRECT --to-ports {PROXY_PORT}")
        _su(device, f"iptables -t nat -D OUTPUT {rule} 2>/dev/null || true")   # drop stale
        res = _su(device, f"iptables -t nat -A OUTPUT {rule} && echo OK || echo FAIL")
        if "OK" not in res:
            redirect_ok = False
            log.warning("[GUEST PROXY]  iptables redirect failed for %s on %s", ip, adb_serial)

    if ca_ok and redirect_ok:
        _configured_devices.add(adb_serial)
        log.info("[GUEST PROXY]  guest device %s configured", adb_serial)
        return True

    log.warning("[GUEST PROXY]  device %s partially configured (ca=%s redirect=%s)",
                adb_serial, ca_ok, redirect_ok)
    return False


def cleanup_device(adb_serial: str) -> None:
    """Restore device network state on stop."""
    try:
        device: AdbDevice = adb.device(serial=adb_serial)
    except Exception as e:                                             # noqa: BLE001
        log.warning("[GUEST PROXY]  cleanup: device %s unavailable: %s", adb_serial, e)
        _configured_devices.discard(adb_serial)
        return
    try:
        for ip in _resolve_target_ips():
            rule = f"-p tcp -d {ip} --dport 443 -j REDIRECT --to-ports {PROXY_PORT}"
            _su(device, f"iptables -t nat -D OUTPUT {rule} 2>/dev/null || true")
        device.shell("settings put global http_proxy :0")
        try:
            device.reverse_remove(f"tcp:{PROXY_PORT}")
        except Exception:                                             # "Bad rule" / "No chain"
            pass
    except Exception as e:                                            # noqa: BLE001
        log.warning("[GUEST PROXY]  cleanup warning: %s", e)
    finally:
        _configured_devices.discard(adb_serial)
