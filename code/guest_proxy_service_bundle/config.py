# config.py
"""
Global settings for the guest-proxy service.

Every value can be overridden with an environment variable of the same name
(prefixed with GUEST_PROXY_ where noted) so the bundle can be dropped onto a new
machine without editing source.
"""
import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


# --------------------------------------------------------------------------
# Paths
# --------------------------------------------------------------------------
DATA_BASE_PATH = _env("GUEST_PROXY_DATA_DIR", os.path.join(BASE_DIR, "data"))
CERT_DIR       = _env("GUEST_PROXY_CERT_DIR", os.path.join(BASE_DIR, "certs"))
ADB_DIR        = os.path.join(BASE_DIR, "adb")

os.makedirs(DATA_BASE_PATH, exist_ok=True)
os.makedirs(CERT_DIR, exist_ok=True)

# Point adbutils at the bundled adb.exe (it otherwise looks only on PATH).
# Must be set before `adbutils` is first imported anywhere.
_bundled_adb = os.path.join(ADB_DIR, "adb.exe" if os.name == "nt" else "adb")
if os.path.exists(_bundled_adb):
    os.environ.setdefault("ADBUTILS_ADB_PATH", _bundled_adb)
ADB_PATH = os.environ.get("ADBUTILS_ADB_PATH", _bundled_adb)


# --------------------------------------------------------------------------
# Proxy / interception
# --------------------------------------------------------------------------
TARGET_HOST      = _env("GUEST_PROXY_TARGET_HOST", "rangers-api.line-apps.com")
# Path suffix that identifies the game's initial country/region request.
INTERCEPT_SUFFIX = _env("GUEST_PROXY_INTERCEPT_SUFFIX", "/exapi/nation.nhn")
MOCK_NATION_CODE = _env("GUEST_PROXY_NATION_CODE", "US")
PROXY_PORT       = _env_int("GUEST_PROXY_PORT", 8899)
# Hard-coded real-server IP, used only when DNS resolution fails.
FALLBACK_IP      = _env("GUEST_PROXY_FALLBACK_IP", "147.92.243.243")

# Networking tunables
DNS_CACHE_TTL      = _env_int("GUEST_PROXY_DNS_TTL", 300)       # seconds
UPSTREAM_TIMEOUT   = _env_int("GUEST_PROXY_UPSTREAM_TIMEOUT", 10)
IDLE_TIMEOUT       = _env_int("GUEST_PROXY_IDLE_TIMEOUT", 60)
MAX_CONNECTIONS    = _env_int("GUEST_PROXY_MAX_CONNECTIONS", 256)
MAX_REQUEST_BYTES  = _env_int("GUEST_PROXY_MAX_REQUEST_BYTES", 1024 * 1024)

# Android system trust-store locations (Android 14 moved the runtime copy to APEX)
ANDROID_CACERTS       = "/system/etc/security/cacerts/"
ANDROID_APEX_CACERTS  = "/apex/com.android.conscrypt/cacerts/"
