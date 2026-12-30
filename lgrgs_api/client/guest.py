# -*- coding: utf-8 -*-
"""Programmatic guest-account creation ("ReID").

This module reproduces the three-step guest bootstrap that the shipping
Android client performs, using nothing but plain HTTP:

1. ``POST https://game-api.line.me/auth/v3.8/authentication/GUEST``
   msgpack body ``{"uuid": <deviceId>, "termsResult": <urlencoded json>,
   "country": "TH"}``. Returns ``userKey`` / ``userToken`` /
   ``refreshUserToken``.

2. ``POST https://game-api.line.me/auth/v3.8/refresh``
   msgpack body ``{"country": "TH", "providerId": "GUEST",
   "refreshUserToken": <from step 1>}``. Returns a fresh ``userToken``, which
   is exactly the value the client puts in its ``cc`` cookie.

3. ``GET https://rangers-api.line-apps.com/v12.4/login`` with
   ``cc`` / ``udid`` / (optional) ``guestCookie`` cookies. The response
   ``Set-Cookie`` carries ``LF_AC``, which is the only credential the game API
   actually needs from that point on.

Everything here was verified against a live capture (``_captures/``), and the
resulting accounts have been confirmed to reach the tutorial cutscene in-game.

No device, no emulator, no Frida, and no request signing are required:
``X-Linegame-Authorization`` is sent by the real client but is not enforced by
the server (verified: omitted header, bogus ``si``, and correct ``si`` all
return 200).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional

import msgpack
import requests

AUTH_BASE = "https://game-api.line.me"
AUTH_VERSION = "v3.8"
GAME_BASE = "https://rangers-api.line-apps.com"
GAME_VERSION = "v12.4"

GUEST_SIGNUP_VERSION = "guest-signup-v1"
GUEST_SIGNUP_KEY_ID = "rangers-guest-key-IhwMfdYXNn2tg0"
GUEST_SIGNUP_HMAC_KEY = b"rangers-guest-key-IhwMfdYXNn2tg0"

APP_ID = "LGRGS"
SDK_VERSION = "3.13.1.460"
TRIDENT_UA = "android;12;V417IR;GOOGLEPLAY;en"

GAME_UA = "LGRGS/12.4.6 (Linux; U; Android 12; en-US; SM-S9260 Build/V417IR)"
GAME_HEADERS = {
    "app-version": "LGRGS/12.4.6;android/12",
    "uselgc": "true",
    "accept-language": "en",
    "user-agent": GAME_UA,
    "x-linegame-mcc": "000",
    "x-linegame-mnc": "00",
    "accept": "*/*",
}

#: The four agreement ids the client reports on first launch, transcribed from
#: the captured ``authentication/GUEST`` body (_captures/20261206-004946).
#: Every ``revisionDate`` must match the server's current revision or the call
#: is rejected with ``AUTH_400_0005`` "Invalid terms agreements."
TERMS = [
    {
        "termsId": "LGRGS_AgreementRegardingUseofInformation",
        "country": "TH",
        "language": "en",
        "revisionDate": "20241105",
        "agree": True,
    },
    {
        "termsId": "LGRGS_privacy",
        "country": "TH",
        "language": "en",
        "revisionDate": "20231130",
        "agree": True,
    },
    {
        "termsId": "LGRGS_term",
        "country": "TH",
        "language": "en",
        "revisionDate": "20231001",
        "agree": True,
    },
    {
        "termsId": "LGRGS_TH_PDPA",
        "country": "TH",
        "language": "en",
        "revisionDate": "20250818",
        "agree": True,
    },
]


# --------------------------------------------------------------------------- #
# device identity
# --------------------------------------------------------------------------- #
def new_device_id() -> str:
    """A 32-hex device id, matching ``DeviceUUIDUtil.getDeviceUUID()``.

    The real client does ``md5(randomUUID().toString())`` rendered as a bare
    hex ``BigInteger`` (no zero padding, so 31 chars is legal). Any random
    32-hex string is accepted by the server, so this simply emits one.
    """
    return secrets.token_hex(16)


def udid_from_device_id(device_id: str) -> str:
    """The ``udid`` cookie is the device id verbatim."""
    return device_id


def _md5_hex(text: str) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- #
# results
# --------------------------------------------------------------------------- #
@dataclass
class GuestAuth:
    """Raw output of the Trident guest signup + refresh pair."""

    user_key: str
    user_token: str
    refresh_user_token: str
    provider_id: str = "GUEST"
    created_time: Optional[int] = None
    raw_signup: Mapping[str, Any] = field(default_factory=dict)
    raw_refresh: Mapping[str, Any] = field(default_factory=dict)

    @property
    def cc(self) -> str:
        """The ``cc`` cookie value (the refreshed ``userToken``)."""
        return self.user_token


@dataclass
class GuestAccount:
    """A freshly minted, logged-in guest account."""

    device_id: str
    udid: str
    user_key: str
    mid: str
    rsn: str
    user_type: str
    lf_ac: str
    cc: str
    guest_cookie: str = ""
    level: Optional[int] = None
    last_stage: str = ""
    nation_code: str = "TH"
    raw_login: Mapping[str, Any] = field(default_factory=dict)
    #: The Trident ``refreshUserToken``. Exchanging it for a fresh
    #: ``userToken`` yields a new ``cc``, which is how a session stays alive -
    #: the server rotates ``cc`` on every login.
    refresh_user_token: str = ""

    @property
    def cookies(self) -> Dict[str, str]:
        """The cookie jar the game API expects."""
        jar = {"LF_AC": self.lf_ac, "udid": self.udid, "cc": self.cc}
        if self.guest_cookie:
            jar["guestCookie"] = self.guest_cookie
        return jar

    def to_account(self, name: str) -> Dict[str, Any]:
        """Serialise into the shape ``flows.session.Account`` understands."""
        return {
            "name": name,
            "user_key": self.user_key,
            "mid": self.mid,
            "rsn": self.rsn,
            "user_type": self.user_type,
            "level": self.level,
            "last_stage": self.last_stage,
            "cookies": self.cookies,
            "device_id": self.device_id,
            "udid": self.udid,
            "nation_code": self.nation_code,
            "refresh_user_token": self.refresh_user_token,
            "created": int(time.time()),
        }


class GuestError(RuntimeError):
    """Raised when a step of the guest bootstrap fails."""


# --------------------------------------------------------------------------- #
# step 1 - signup
# --------------------------------------------------------------------------- #
def _proxies(proxy: Optional[str]) -> Optional[Dict[str, str]]:
    """Normalise a proxy argument into a ``requests`` proxies mapping."""
    if not proxy:
        return None
    return {"http": proxy, "https": proxy}


def _guest_session(proxy: Optional[str] = None) -> requests.Session:
    """Short-lived Session sharing the pre-loaded SSLContext (avoids ~350ms
    cacert.pem re-parsing per request that pins CPU to 100% at high workers)."""
    from .api import SharedSSLAdapter
    sess = requests.Session()
    adapter = SharedSSLAdapter(pool_connections=2, pool_maxsize=4)
    sess.mount("https://", adapter)
    sess.mount("http://", adapter)
    if proxy:
        sess.trust_env = False
        sess.proxies = {"http": proxy, "https": proxy}
    return sess


def _msgpack_post(
    path: str,
    body: Mapping[str, Any],
    device_id: str,
    timeout: float = 20.0,
    retries: int = 4,
    proxy: Optional[str] = None,
) -> Dict[str, Any]:
    url = f"{AUTH_BASE}/{path}"
    payload = msgpack.packb(body, use_bin_type=False)
    headers = {
        "Content-Type": "application/x-msgpack",
        "X-Linegame-DeviceId": device_id,
        "X-Linegame-AppId": APP_ID,
        "X-Linegame-SdkVersion": SDK_VERSION,
        "User-Agent": TRIDENT_UA,
        "Accept-Encoding": "gzip",
    }
    px = _proxies(proxy)
    with _guest_session(proxy) as sess:
        resp = sess.post(url, data=payload, headers=headers, timeout=timeout,
                         proxies=px)
        # The auth host rate-limits hard: a burst answers 429 with an HTML page.
        # Back off and try again rather than failing the whole bootstrap.
        for attempt in range(retries):
            if resp.status_code != 429:
                break
            wait = 15.0 * (attempt + 1)
            print(f"[guest] {path}: 429, waiting {wait:.0f}s", flush=True)
            time.sleep(wait)
            resp = sess.post(url, data=payload, headers=headers, timeout=timeout,
                             proxies=px)
    if resp.status_code != 200:
        raise GuestError(
            f"{path}: HTTP {resp.status_code} {resp.text[:300]}"
        )
    try:
        return resp.json()
    except ValueError as exc:  # pragma: no cover - defensive
        raise GuestError(f"{path}: non-JSON response {resp.text[:300]}") from exc


# --------------------------------------------------------------------------- #
# step 0 - does this device already own an account?
# --------------------------------------------------------------------------- #
#: The lookup endpoint lives on a *different* API version from the rest of the
#: auth host. Every other version answers ``COMMON_404_5000 "unsupported
#: procedure called"``; only ``v3.5`` serves it.
CHECK_VERSION = "v3.5"


def guest_check(
    device_id: str,
    timeout: float = 20.0,
    proxy: Optional[str] = None,
) -> Optional[GuestAuth]:
    """Ask the auth host whether ``device_id`` already owns an account.

    ``POST /auth/v3.5/check/GUEST`` with ``msgpack({"uuid": device_id})``
    (41 bytes on the wire) answers one of two things:

    * ``200`` - the account exists. The body carries ``userKey``, ``userToken``
      (128 chars - this *is* the ``cc`` cookie), ``providerId``,
      ``providerKey`` and ``createdTime``. No signup, no refresh needed.
    * ``404`` ``AUTH_404_0201 "Not exists user."`` - no account for this
      device id, so :func:`guest_signup` is the next step.

    This is the canonical lookup the shipping client performs on every launch,
    and it is strictly cheaper than the signup+refresh pair: one call instead
    of two, and it never mints a duplicate account.

    Returns ``None`` when the device has no account.
    """
    data = _msgpack_post(
        f"auth/{CHECK_VERSION}/check/GUEST",
        {"uuid": device_id},
        device_id,
        timeout,
        proxy=proxy,
    )
    return GuestAuth(
        user_key=data["userKey"],
        user_token=data.get("userToken", ""),
        refresh_user_token="",
        provider_id=data.get("providerId", "GUEST"),
        created_time=data.get("createdTime"),
        raw_signup=data,
    )


def guest_exists(
    device_id: str,
    timeout: float = 20.0,
    proxy: Optional[str] = None,
) -> bool:
    """``True`` when ``device_id`` already owns an account."""
    try:
        guest_check(device_id, timeout=timeout, proxy=proxy)
    except GuestError as exc:
        if "404" in str(exc) or "AUTH_404" in str(exc):
            return False
        raise
    return True


def guest_signup(
    device_id: Optional[str] = None,
    country: str = "TH",
    terms: Optional[List[Mapping[str, Any]]] = None,
    timeout: float = 20.0,
    proxy: Optional[str] = None,
    retries: int = 4,
) -> GuestAuth:
    """Create a brand-new guest account. Returns the Trident tokens."""
    device_id = device_id or new_device_id()
    terms = terms or TERMS

    terms_blob = urllib.parse.quote(
        json.dumps({"agreements": terms}, separators=(",", ":")),
        safe="",
    )
    body = {
        "uuid": device_id,
        "termsResult": terms_blob,
        "country": country,
    }
    data = _msgpack_post(
        f"auth/{AUTH_VERSION}/authentication/GUEST", body, device_id, timeout,
        retries=retries, proxy=proxy,
    )
    if "userKey" not in data:
        raise GuestError(f"signup: unexpected response {data}")
    return GuestAuth(
        user_key=data["userKey"],
        user_token=data.get("userToken", ""),
        refresh_user_token=data.get("refreshUserToken", ""),
        provider_id=data.get("providerId", "GUEST"),
        created_time=data.get("createdTime"),
        raw_signup=data,
    )


# --------------------------------------------------------------------------- #
# step 2 - refresh (mints the ``cc`` cookie)
# --------------------------------------------------------------------------- #
def guest_refresh(
    auth: GuestAuth,
    device_id: Optional[str] = None,
    country: str = "TH",
    timeout: float = 20.0,
    proxy: Optional[str] = None,
    retries: int = 4,
) -> GuestAuth:
    """Exchange the refresh token for a fresh ``userToken`` (the ``cc`` cookie)."""
    device_id = device_id or new_device_id()
    body = {
        "country": country,
        "providerId": "GUEST",
        "refreshUserToken": auth.refresh_user_token,
    }
    data = _msgpack_post(f"auth/{AUTH_VERSION}/refresh", body, device_id, timeout,
                         retries=retries, proxy=proxy)
    token = data.get("userToken")
    if not token:
        raise GuestError(f"refresh: no userToken in {data}")
    auth.user_token = token
    auth.raw_refresh = data
    return auth


# --------------------------------------------------------------------------- #
# step 2b - game-server guest provisioning (signed GET /v12.4/signup/guest)
# --------------------------------------------------------------------------- #
def _sha256_hex(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def sign_guest_signup(
    path: str,
    access_token: str,
    device_uuid: str,
    app_version: str = GAME_HEADERS["app-version"],
    country: str = "TH",
    language: str = GAME_HEADERS["accept-language"],
    timestamp: Optional[int] = None,
    nonce: Optional[str] = None,
) -> Dict[str, str]:
    """Compute ``x-guest-*`` headers matching ``GuestSignupRequestSigner``."""
    ts = str(int(time.time()) if timestamp is None else int(timestamp))
    if nonce is None:
        nonce = base64.urlsafe_b64encode(secrets.token_bytes(16)).decode("ascii").rstrip("=")
    canonical = "\n".join([
        GUEST_SIGNUP_VERSION,
        GUEST_SIGNUP_KEY_ID,
        "GET",
        path,
        "-",
        ts,
        nonce,
        _sha256_hex(""),
        _sha256_hex(access_token),
        _sha256_hex(device_uuid),
        _sha256_hex(app_version),
        _sha256_hex(country),
        _sha256_hex(language),
    ])
    digest = hmac.new(
        GUEST_SIGNUP_HMAC_KEY,
        canonical.encode("utf-8"),
        hashlib.sha256,
    ).digest()
    sig = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return {
        "x-guest-timestamp": ts,
        "x-guest-nonce": nonce,
        "x-guest-signature": sig,
    }


def guest_game_signup(
    cc: str,
    udid: str,
    nation_code: str = "TH",
    language: str = GAME_HEADERS["accept-language"],
    timeout: float = 20.0,
    proxy: Optional[str] = None,
) -> Dict[str, Any]:
    """Provision the guest profile on ``rangers-api.line-apps.com``."""
    path = f"/{GAME_VERSION}/signup/guest"
    url = f"{GAME_BASE}{path}"
    sig_headers = sign_guest_signup(
        path=path,
        access_token=cc,
        device_uuid=udid,
        app_version=GAME_HEADERS["app-version"],
        country=nation_code,
        language=language,
    )
    headers = dict(GAME_HEADERS)
    headers["accept-language"] = language
    headers["cookie"] = f"cc={cc}; udid={udid}"
    headers["usertype"] = ""
    headers["nation-code"] = nation_code
    headers["marketid"] = ""
    headers.update(sig_headers)

    with _guest_session(proxy) as sess:
        resp = sess.get(url, headers=headers, timeout=timeout,
                        proxies=_proxies(proxy))
    if resp.status_code != 200:
        raise GuestError(f"signup/guest: HTTP {resp.status_code} {resp.text[:300]}")

    lf_ac = ""
    for cookie in resp.cookies:
        if cookie.name == "LF_AC":
            lf_ac = cookie.value
            break
    if not lf_ac:
        for raw in resp.headers.get("Set-Cookie", "").split(","):
            if "LF_AC=" in raw:
                lf_ac = raw.split("LF_AC=", 1)[1].split(";", 1)[0].strip()
                break

    try:
        body = resp.json()
    except ValueError as exc:
        raise GuestError(f"signup/guest: non-JSON {resp.text[:300]}") from exc
    result = body.get("result") or body
    return {
        "lf_ac": lf_ac,
        "body": body,
        "result": result,
        "user_key": result.get("id") or "",
        "mid": result.get("mid") or "",
        "rsn": result.get("rsn") or "",
        "user_type": result.get("userType") or "GUEST",
        "level": result.get("level") or 0,
        "nation_code": nation_code,
    }


# --------------------------------------------------------------------------- #
# step 3 - game login (mints ``LF_AC``)
# --------------------------------------------------------------------------- #
def guest_login_cc(
    cc: str,
    nation_code: str = "TH",
    timeout: float = 20.0,
    proxy: Optional[str] = None,
) -> Dict[str, Any]:
    """``GET /v12.4/login`` with **only** the ``cc`` cookie.

    This is the proven path. The captured client sends four cookies
    (``cc``, ``udid``, ``guestCookie``, ``LF_AC``), but a controlled test
    against a live account showed:

    ==================  ======
    cookies sent        result
    ==================  ======
    ``cc`` only         **200**
    ``LF_AC`` only      401
    ==================  ======

    ``cc`` is byte-for-byte the ``userToken`` that
    :func:`guest_refresh` returns, so a refresh token alone is enough to
    drive the whole game API - no device, no emulator, no ``udid``.

    The server rotates the token on every login, so keep the returned
    ``cc``/``LF_AC`` and refresh before the next use.
    """
    url = f"{GAME_BASE}/{GAME_VERSION}/login"
    headers = dict(GAME_HEADERS)
    headers["cookie"] = f"cc={cc}"
    headers["usertype"] = ""
    headers["nation-code"] = nation_code
    headers["marketid"] = ""
    headers["x-linegame-timestamp"] = str(int(time.time() * 1000))

    with _guest_session(proxy) as sess:
        resp = sess.get(url, headers=headers, timeout=timeout,
                        proxies=_proxies(proxy))
    if resp.status_code != 200:
        raise GuestError(f"login: HTTP {resp.status_code} {resp.text[:300]}")

    lf_ac = ""
    for cookie in resp.cookies:
        if cookie.name == "LF_AC":
            lf_ac = cookie.value
            break
    if not lf_ac:
        for raw in resp.headers.get("Set-Cookie", "").split(","):
            if "LF_AC=" in raw:
                lf_ac = raw.split("LF_AC=", 1)[1].split(";", 1)[0].strip()
                break

    try:
        body = resp.json()
    except ValueError as exc:
        raise GuestError(f"login: non-JSON {resp.text[:300]}") from exc

    result = body.get("result") or body
    return {
        "lf_ac": lf_ac,
        "body": body,
        "result": result,
        "user_key": result.get("id") or "",
        "mid": result.get("mid") or "",
        "rsn": result.get("rsn") or "",
        "user_type": result.get("userType") or "GUEST",
        "level": result.get("level") or 0,
        "nation_code": nation_code,
    }


_HELPER_TL = threading.local()


def _get_thread_helper(
    proxy: Optional[str] = None,
    force_refresh: bool = False,
    timeout: float = 15.0,
) -> Dict[str, str]:
    """Return a per-thread Trident helper ``{cc, user_key}`` so concurrent workers never collide."""
    st = getattr(_HELPER_TL, "state", None)
    if st is None:
        st = {"dev": "", "refresh": "", "cc": "", "user_key": "", "ts": 0.0}
        _HELPER_TL.state = st
    now = time.monotonic()
    if not force_refresh and st["cc"] and (now - float(st["ts"])) < 600.0:
        return {"cc": str(st["cc"]), "user_key": str(st["user_key"])}
    dev = str(st["dev"] or "")
    rtok = str(st["refresh"] or "")
    if dev and rtok and not force_refresh:
        try:
            tmp = GuestAuth(
                user_key=str(st["user_key"] or ""), user_token="",
                refresh_user_token=rtok, provider_id="GUEST", created_time=None,
            )
            ref = guest_refresh(tmp, device_id=dev, country="TH", timeout=timeout, proxy=proxy, retries=1)
            if ref.cc:
                st["cc"] = ref.cc
                st["ts"] = now
                return {"cc": ref.cc, "user_key": str(st["user_key"] or ref.user_key or "")}
        except Exception:
            pass
    dev = new_device_id()
    auth = guest_signup(device_id=dev, country="TH", timeout=timeout, proxy=proxy, retries=1)
    auth = guest_refresh(auth, device_id=dev, country="TH", timeout=timeout, proxy=proxy, retries=1)
    st.update({
        "dev": dev,
        "refresh": auth.refresh_user_token,
        "cc": auth.cc,
        "user_key": str(auth.user_key or ""),
        "ts": time.monotonic(),
    })
    return {"cc": auth.cc, "user_key": str(auth.user_key or "")}


def get_helper_cc(
    proxy: Optional[str] = None,
    force_refresh: bool = False,
    timeout: float = 15.0,
) -> str:
    """Return a per-thread Trident ``cc`` token for ``cc + guestCookie`` revival."""
    return _get_thread_helper(proxy=proxy, force_refresh=force_refresh, timeout=timeout)["cc"]


def guest_login_cookie_combo(
    guest_cookie: str,
    udid: str,
    nation_code: str = "TH",
    helper_cc: Optional[str] = None,
    timeout: float = 15.0,
    proxy: Optional[str] = None,
) -> Dict[str, Any]:
    """``GET /v12.4/login`` with ``cc=<helper_cc>; guestCookie=<guest_cookie>; udid=<udid>``.

    Matches Android ``LineCocosCookie.getSignupCookieStr`` so pre-Trident/legacy guest
    XMLs whose ``udid`` answers 404 on ``check/GUEST`` still authenticate via ``guestCookie``.
    """
    helper_ukey = ""
    if helper_cc:
        cc = helper_cc
    else:
        info = _get_thread_helper(proxy=proxy, timeout=timeout)
        cc = info["cc"]
        helper_ukey = info["user_key"]
    url = f"{GAME_BASE}/{GAME_VERSION}/login"
    headers = dict(GAME_HEADERS)
    headers["cookie"] = f"udid={udid}; guestCookie={guest_cookie}; cc={cc}"
    headers["usertype"] = ""
    headers["nation-code"] = nation_code or "TH"
    headers["marketid"] = ""
    headers["x-linegame-timestamp"] = str(int(time.time() * 1000))

    with _guest_session(proxy) as sess:
        resp = sess.get(url, headers=headers, timeout=timeout, proxies=_proxies(proxy))
    if resp.status_code != 200:
        raise GuestError(f"login_combo: HTTP {resp.status_code} {resp.text[:300]}")

    lf_ac = ""
    for cookie in resp.cookies:
        if cookie.name == "LF_AC":
            lf_ac = cookie.value
            break
    if not lf_ac:
        for raw in resp.headers.get("Set-Cookie", "").split(","):
            if "LF_AC=" in raw:
                lf_ac = raw.split("LF_AC=", 1)[1].split(";", 1)[0].strip()
                break
    try:
        body = resp.json()
    except ValueError as exc:
        raise GuestError(f"login_combo: non-JSON {resp.text[:300]}") from exc
    if isinstance(body, dict) and "errorCode" in body:
        raise GuestError(f"login_combo: errorCode={body.get('errorCode')} {body}")
    result = body.get("result") or body
    ret_id = str(result.get("id") or "")
    if not lf_ac or not ret_id:
        raise GuestError(f"login_combo: missing LF_AC/id {body}")
    if helper_ukey and ret_id == helper_ukey:
        raise GuestError("login_combo: AUTH_404 target guestCookie expired/transferred (fell back to helper)")
    return {
        "lf_ac": lf_ac,
        "cc": cc,
        "body": body,
        "result": result,
        "user_key": result.get("id") or "",
        "mid": result.get("mid") or "",
        "rsn": result.get("rsn") or "",
        "user_type": result.get("userType") or "GUEST",
        "level": result.get("level") or 0,
        "nation_code": nation_code or "TH",
    }


def guest_login(
    cc: str,
    udid: str,
    guest_cookie: str = "",
    nation_code: str = "TH",
    timeout: float = 20.0,
) -> Dict[str, Any]:
    """``GET /v12.4/login`` -> the parsed body plus the issued ``LF_AC``."""
    url = f"{GAME_BASE}/{GAME_VERSION}/login"
    jar = {"cc": cc, "udid": udid}
    if guest_cookie:
        jar["guestCookie"] = guest_cookie
    cookie_header = "; ".join(f"{k}={v}" for k, v in jar.items())

    headers = dict(GAME_HEADERS)
    headers["cookie"] = cookie_header
    headers["usertype"] = ""
    headers["nation-code"] = nation_code
    headers["marketid"] = ""
    headers["x-linegame-timestamp"] = str(int(time.time() * 1000))

    with _guest_session(None) as sess:
        resp = sess.get(url, headers=headers, timeout=timeout)
    if resp.status_code != 200:
        raise GuestError(f"login: HTTP {resp.status_code} {resp.text[:300]}")

    lf_ac = ""
    for cookie in resp.cookies:
        if cookie.name == "LF_AC":
            lf_ac = cookie.value
            break
    if not lf_ac:
        # some responses only expose it via the raw header
        for raw in resp.headers.get("Set-Cookie", "").split(","):
            if "LF_AC=" in raw:
                lf_ac = raw.split("LF_AC=", 1)[1].split(";", 1)[0].strip()
                break
    if not lf_ac:
        raise GuestError("login: no LF_AC issued")

    try:
        body = resp.json()
    except ValueError as exc:
        raise GuestError(f"login: non-JSON {resp.text[:300]}") from exc

    return {"lf_ac": lf_ac, "body": body, "nation_code": nation_code}


# --------------------------------------------------------------------------- #
# one-shot
# --------------------------------------------------------------------------- #
def create_guest(
    country: str = "TH",
    device_id: Optional[str] = None,
    timeout: float = 20.0,
    verify: bool = True,
    retries: int = 3,
    proxy: Optional[str] = None,
    fast_fail_429: bool = False,
) -> GuestAccount:
    """Run the whole bootstrap and return a usable account.

    ``check_first`` behaviour: when an explicit ``device_id`` is supplied, the
    bootstrap asks the auth host whether it already owns an account before
    creating one. That keeps repeated calls idempotent instead of piling up
    duplicate accounts.

    ``verify=True`` performs an extra ``/login``-authenticated read so that a
    half-created account is caught here rather than at first use.

    ``proxy`` routes every call through an HTTP proxy (``http://user:pass@h:p``).
    The auth host rate-limits by IP, so rotating the proxy between attempts is
    the way past ``429`` and past per-IP throttling of new-account creation.
    """
    explicit_device = device_id is not None
    device_id = device_id or new_device_id()
    udid = udid_from_device_id(device_id)
    auth_retries = 0 if fast_fail_429 else 4

    # step 0 - reuse an existing account when caller supplied a device id
    auth: Optional[GuestAuth] = None
    created_new = False
    if explicit_device:
        try:
            auth = guest_check(device_id, timeout=timeout, proxy=proxy)
        except GuestError as exc:
            if "404" not in str(exc) and "AUTH_404" not in str(exc):
                raise
    if auth is None:
        auth = guest_signup(device_id=device_id, country=country,
                            timeout=timeout, proxy=proxy,
                            retries=auth_retries)
        created_new = True

    # step 2b - provision the game profile via signed GET /v12.4/signup/guest
    # (idempotent: safe both for fresh Trident accounts and half-created ones)
    if created_new:
        guest_game_signup(auth.cc, udid=udid, nation_code=country,
                          timeout=timeout, proxy=proxy)

    login: Dict[str, Any] = {}
    last_error = ""
    for attempt in range(max(1, retries)):
        if attempt:
            if auth.refresh_user_token:
                auth = guest_refresh(auth, device_id=device_id, country=country,
                                     timeout=timeout, proxy=proxy,
                                     retries=auth_retries)
            if not created_new:
                guest_game_signup(auth.cc, udid=udid, nation_code=country,
                                  timeout=timeout, proxy=proxy)
        # ``cc`` alone authenticates - the ``udid`` / ``guestCookie`` / ``LF_AC``
        # the real client sends are not required by the server.
        try:
            login = guest_login_cc(auth.cc, nation_code=country, timeout=timeout,
                                   proxy=proxy)
            break
        except GuestError as exc:
            last_error = str(exc)
            if "401" not in str(exc):
                raise
            if attempt + 1 < max(1, retries):
                time.sleep(2.0 * (attempt + 1))
    if not login:
        raise GuestError(
            f"login failed after {retries} attempts: {last_error}")

    account = GuestAccount(
        device_id=device_id,
        udid=udid,
        user_key=login["user_key"] or auth.user_key,
        mid=login["mid"],
        rsn=login["rsn"],
        user_type=login["user_type"],
        lf_ac=login["lf_ac"],
        cc=auth.cc,
        guest_cookie="",
        level=login["level"],
        last_stage="",
        nation_code=login["nation_code"],
        raw_login=login["body"],
        refresh_user_token=auth.refresh_user_token,
    )

    if verify:
        # a cheap authenticated read proves the cookie really works
        from .api import LgrgsApi  # local import to avoid a cycle

        api = LgrgsApi(headers={"nation-code": country}, proxy=proxy)
        api.load_cookies(account.cookies)
        try:
            api.stage_last()
        except Exception as exc:  # pragma: no cover - network dependent
            raise GuestError(f"verify failed: {exc}") from exc

    return account


# --------------------------------------------------------------------------- #
# crypto helpers recovered from the client (classes6.dex -> SimpleCrypto)
# --------------------------------------------------------------------------- #
def _b64d(value: str) -> bytes:
    value = value.strip().replace("-", "+").replace("_", "/")
    value += "=" * (-len(value) % 4)
    return base64.b64decode(value)


def decrypt_pref(udid: str, blob_b64: str) -> str:
    """Decrypt a value stored by ``SimpleCrypto.encrypt(deviceUUID, plain)``.

    ``decrypt2`` does ``SecretKeySpec(Base64.decode(key), "AES")`` - so the
    32-character udid, read as Base64, yields a 24-byte **AES-192** key. The
    stored blob is ``Base64(iv[16] || ciphertext)``. Verified against real
    ``_LINE_COCOS_PREF_KEY.xml`` samples: the plaintext is the 280-char
    ``LF_AC``.
    """
    from Crypto.Cipher import AES  # pycryptodome

    key = _b64d(udid)
    if len(key) not in (16, 24, 32):
        raise ValueError(f"udid does not decode to an AES key ({len(key)} bytes)")
    blob = _b64d(blob_b64)
    if len(blob) <= 16 or (len(blob) - 16) % 16:
        raise ValueError(f"bad blob length {len(blob)}")
    iv, ct = blob[:16], blob[16:]
    plain = AES.new(key, AES.MODE_CBC, iv).decrypt(ct)
    pad = plain[-1]
    if 1 <= pad <= 16 and plain[-pad:] == bytes([pad]) * pad:
        plain = plain[:-pad]
    return plain.decode("utf-8", "backslashreplace")


def encrypt_pref(udid: str, plain: str) -> str:
    """Inverse of :func:`decrypt_pref` (``SimpleCrypto.encrypt``)."""
    from Crypto.Cipher import AES

    key = _b64d(udid)
    if len(key) not in (16, 24, 32):
        raise ValueError(f"udid does not decode to an AES key ({len(key)} bytes)")
    iv = secrets.token_bytes(16)
    ct = AES.new(key, AES.MODE_CBC, iv).encrypt(
        _pkcs5_pad(plain.encode("utf-8"))
    )
    return base64.b64encode(iv + ct).decode("ascii")


def _pkcs5_pad(data: bytes, block: int = 16) -> bytes:
    pad = block - (len(data) % block)
    return data + bytes([pad]) * pad


def build_pref_xml(
    device_id: str,
    lf_ac: str,
    nation_code: str = "TH",
    language: str = "en",
    user_type: str = "GUEST",
) -> str:
    """Render a ``_LINE_COCOS_PREF_KEY.xml`` matching Android SharedPreferences."""
    from xml.sax.saxutils import escape

    enc = encrypt_pref(device_id, lf_ac)
    # Android Base64.DEFAULT wraps lines every 76 chars with '\n' and ends with '\n'.
    wrapped = "&#10;".join(enc[i:i + 76] for i in range(0, len(enc), 76))
    enc_xml = f"{wrapped}&#10;    "
    return (
        "<?xml version='1.0' encoding='utf-8' standalone='yes' ?>\n"
        "<map>\n"
        f'    <string name="_ENC_LF_AC_KEY">{enc_xml}</string>\n'
        f'    <string name="_LF_UT_KEY">{escape(user_type)}</string>\n'
        f'    <string name="USER_NATION_CODE">{escape(nation_code)}</string>\n'
        f'    <string name="LANGUAGE_TYPE_SETTING_KEY">{escape(language)}</string>\n'
        f'    <string name="_DEVICE_UUID_KEY">{escape(device_id)}</string>\n'
        "</map>\n"
    )


def export_pref_xml(
    path: str,
    device_id: str,
    lf_ac: str,
    nation_code: str = "TH",
    language: str = "en",
    user_type: str = "GUEST",
) -> str:
    """Write ``_LINE_COCOS_PREF_KEY.xml`` atomically and return its path."""
    import tempfile

    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    xml_text = build_pref_xml(
        device_id=device_id,
        lf_ac=lf_ac,
        nation_code=nation_code,
        language=language,
        user_type=user_type,
    )
    fd, tmp = tempfile.mkstemp(dir=parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(xml_text)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return path


def load_pref_xml(path: str) -> Dict[str, str]:
    """Read a ``_LINE_COCOS_PREF_KEY.xml`` and decrypt ``_ENC_LF_AC_KEY``."""
    import xml.etree.ElementTree as ET

    tree = ET.parse(path)
    kv = {
        elem.attrib.get("name", ""): (elem.text or "").strip()
        for elem in tree.getroot()
        if elem.attrib.get("name")
    }
    device_id = kv.get("_DEVICE_UUID_KEY", "")
    enc_lf_ac = kv.get("_ENC_LF_AC_KEY", "")
    lf_ac = decrypt_pref(device_id, enc_lf_ac) if (device_id and enc_lf_ac) else ""
    return {
        "device_id": device_id,
        "lf_ac": lf_ac,
        "user_type": kv.get("_LF_UT_KEY", "GUEST"),
        "nation_code": kv.get("USER_NATION_CODE", "TH"),
        "language": kv.get("LANGUAGE_TYPE_SETTING_KEY", "en"),
    }


__all__ = [
    "GuestAuth",
    "GuestAccount",
    "GuestError",
    "TERMS",
    "CHECK_VERSION",
    "GUEST_SIGNUP_VERSION",
    "GUEST_SIGNUP_KEY_ID",
    "create_guest",
    "guest_check",
    "guest_exists",
    "guest_signup",
    "guest_refresh",
    "sign_guest_signup",
    "guest_game_signup",
    "guest_login",
    "guest_login_cc",
    "guest_login_cookie_combo",
    "get_helper_cc",
    "new_device_id",
    "decrypt_pref",
    "encrypt_pref",
    "build_pref_xml",
    "export_pref_xml",
    "load_pref_xml",
]
