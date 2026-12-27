# -*- coding: utf-8 -*-
"""Bot routines that run over the HTTP API instead of tapping the screen.

Scope is deliberately honest: these cover everything the protocol currently
supports end to end (session, account snapshot, gacha catalogue, gift box,
stage list). The mutating gameplay calls are not here because their request
bodies are not recovered yet - see README "Open items".
"""
from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union
import os
import re
import threading
import time

from ..client.api import ApiError, LgrgsApi, LoginResult
from . import session as store

# Live clients keyed by (account name, proxy). A single guest is hammered by
# status → overview → pull → status → export; rebuilding the client each time
# throws away the cookies the server just rotated and re-runs /login, which
# dominated reroll wall-clock time.
_SESSIONS: Dict[Any, LgrgsApi] = {}
_SESSIONS_LOCK = threading.Lock()


def open_session(account: store.Account, proxy: Optional[str] = None,
                 fresh: bool = False) -> LgrgsApi:
    """Build a client from a stored account. Does not hit the network."""
    if not account.has_session:
        raise ValueError(f"account {account.name!r} has no LF_AC or cc cookie")
    use_proxy = proxy or getattr(account, "proxy", None) or None
    key = (account.name, use_proxy)
    # Reuse a live client instead of rebuilding one: a reroll pays for a fresh
    # cookie load and a /login round-trip on every status/pull/export call.
    with _SESSIONS_LOCK:
        if not fresh:
            cached = _SESSIONS.get(key)
            if cached is not None and cached.login_result is not None:
                return cached
        api = LgrgsApi(proxy=use_proxy)
        api.load_cookies(account.cookies)
        _SESSIONS[key] = api
        return api


def drop_session(name: str) -> None:
    """Forget the cached client for ``name`` and close its HTTP session."""
    with _SESSIONS_LOCK:
        for key in [k for k in _SESSIONS if k[0] == name]:
            api = _SESSIONS.pop(key, None)
            if api is not None:
                try:
                    api.session.close()
                except Exception:
                    pass
    _PERSISTED.pop(name, None)


def _cache_session(name: str, api: LgrgsApi) -> None:
    with _SESSIONS_LOCK:
        for key in [k for k in _SESSIONS if k[0] == name]:
            _SESSIONS[key] = api


def renew_session(account: store.Account, proxy: Optional[str] = None) -> store.Account:
    """Refresh a stored account's ``cc`` from its refresh token.

    The server rotates ``cc`` on every login, so a cookie saved earlier has
    usually gone stale and every call answers 401. A guest account's
    ``refreshUserToken`` does not expire for days, so exchanging it for a
    fresh ``userToken`` is the durable way to keep a session alive - and it
    needs no device, emulator or proxy.

    Returns the updated account; the caller persists it.
    """
    if not account.refresh_user_token:
        raise ValueError(
            f"account {account.name!r} has no refresh token - "
            "store one with `newguest` or `import`")
    from ..client import guest as G

    auth = G.GuestAuth(
        user_key=account.user_key,
        user_token=account.cookies.get("cc", ""),
        refresh_user_token=account.refresh_user_token,
        provider_id="GUEST",
    )
    device_id = account.device_id or account.cookies.get("udid") or G.new_device_id()
    use_proxy = proxy or getattr(account, "proxy", None) or None
    auth = G.guest_refresh(auth, device_id=device_id, proxy=use_proxy)

    account.cookies["cc"] = auth.user_token
    account.device_id = device_id
    return account


def _run(name: str, fn, directory: str = store.DEFAULT_DIR,
         proxy: Optional[str] = None):
    """Load an account, run ``fn(api)``, then persist any rotated cookies.

    The server hands back a new ``LF_AC`` on login, so a call that is not
    persisted leaves the next command holding a dead session (HTTP 401).
    """
    account = store.load(name, directory)
    if account is None:
        raise FileNotFoundError(f"no stored account named {name!r}")
    api = open_session(account, proxy=proxy)
    try:
        return fn(api)
    except ApiError as exc:
        # A rotated-away cookie looks exactly like a bad one: 401. First try
        # a re-login on non-/login calls; if that still 401s and we have a
        # refresh token, mint a fresh `cc` on a clean client and retry once.
        if exc.code == 401:
            if exc.path != "/login":
                try:
                    api.login()
                    return fn(api)
                except ApiError as retry_exc:
                    if retry_exc.code != 401:
                        raise
            if account.refresh_user_token:
                renewed = renew_session(account, proxy=proxy)
                api = open_session(renewed, proxy=proxy, fresh=True)
                api.login()
                result = fn(api)
                account = renewed
                _cache_session(name, api)
                return result
        raise
    finally:
        _cache_session(name, api)
        _persist(name, api, account, directory)


# A cached client only needs a disk write when it actually learned something.
# Re-saving on every call rewrote the JSON on each status/pull/export, which is
# pure I/O when the cookie has not rotated.
_PERSISTED: Dict[str, str] = {}


def _persist(name: str, api: LgrgsApi, account: store.Account,
             directory: str) -> None:
    try:
        if api.login_result is not None:
            fresh = store.from_login(name, api, api.login_result)
            # from_login() does not know the Trident refresh token or device id;
            # preserve them so future 401 recovery keeps working.
            if not fresh.refresh_user_token and account.refresh_user_token:
                fresh.refresh_user_token = account.refresh_user_token
            if not fresh.device_id and account.device_id:
                fresh.device_id = account.device_id
        else:
            account.cookies = {k: v for k, v in api.dump_cookies().items()
                               if k in store.KEEP_COOKIES}
            fresh = account
        key = (
            repr(sorted(fresh.cookies.items()))
            + "|" + fresh.refresh_user_token
            + "|" + fresh.device_id
            + f"|{fresh.level}|{fresh.last_stage}"
        )
        if _PERSISTED.get(name) == key:
            return
        store.save(fresh, directory)
        if len(_PERSISTED) > 2000:
            _PERSISTED.clear()
        _PERSISTED[name] = key
    except Exception:
        # Persisting is a durability nicety; never let it mask the real result.
        pass


def login(name: str, directory: str = store.DEFAULT_DIR,
          proxy: Optional[str] = None) -> LoginResult:
    """Resume a stored session and refresh the saved snapshot."""
    return _run(name, lambda api: api.login(), directory, proxy=proxy)


def import_from_capture(capture_path: str, name: str,
                        directory: str = store.DEFAULT_DIR) -> store.Account:
    """Rebuild a stored account from a ``flows.jsonl`` produced by capture/."""
    import glob
    import json
    import os

    path = capture_path
    if os.path.isdir(path):
        path = os.path.join(path, "flows.jsonl")
    if not os.path.exists(path):
        raise FileNotFoundError(path)

    login_flow = None
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            record = json.loads(line)
            if record.get("path", "").startswith("/v12.4/login"):
                login_flow = record
    if login_flow is None:
        raise ValueError(f"no /login flow in {path}")

    headers = {k.lower(): v for k, v in login_flow["request_headers"]}
    cookies: Dict[str, str] = {}
    for part in headers.get("cookie", "").split(";"):
        part = part.strip()
        if "=" in part:
            key, value = part.split("=", 1)
            cookies[key.strip()] = value
    # Prefer the cookie the login response handed back: it supersedes the request one.
    for key, value in login_flow["response_headers"]:
        if key.lower() == "set-cookie" and value.startswith("LF_AC="):
            rotated = value.split("LF_AC=", 1)[1].split(";", 1)[0]
            cookies["LF_AC"] = rotated
            cookies["guestCookie"] = rotated

    api = LgrgsApi()
    api.load_cookies(cookies)
    result = api.login()
    account = store.from_login(name, api, result)
    store.save(account, directory)
    return account


def refresh_from_capture(capture_path: str, name: str,
                         directory: str = store.DEFAULT_DIR) -> store.Account:
    """Re-sync a stored account with the newest cookie found in a capture.

    The game rotates ``LF_AC`` on every login and a second session on the same
    guest account invalidates the first, so a long-running bot may find its
    saved cookie dead (HTTP 401 on ``/login``). Running the emulator once and
    capturing it produces a fresh cookie; this function lifts it out and
    re-establishes the session without re-importing the whole account.

    Unlike :func:`import_from_capture` this keeps the existing account
    identity (name, mid) and only replaces the cookie jar.
    """
    import json
    import os

    path = capture_path
    if os.path.isdir(path):
        path = os.path.join(path, "flows.jsonl")
    if not os.path.exists(path):
        raise FileNotFoundError(path)

    cookies: Dict[str, str] = {}
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            record = json.loads(line)
            headers = {k.lower(): v for k, v in record.get("request_headers", [])}
            raw_cookie = headers.get("cookie")
            if not raw_cookie:
                continue
            for part in raw_cookie.split(";"):
                part = part.strip()
                if "=" in part:
                    key, value = part.split("=", 1)
                    cookies[key.strip()] = value
            # A login response may rotate the cookie again.
            for key, value in record.get("response_headers", []):
                if key.lower() == "set-cookie" and value.startswith("LF_AC="):
                    rotated = value.split("LF_AC=", 1)[1].split(";", 1)[0]
                    cookies["LF_AC"] = rotated
                    cookies["guestCookie"] = rotated

    if not cookies.get("LF_AC"):
        raise ValueError(f"no LF_AC cookie found in {path}")

    api = LgrgsApi()
    api.load_cookies(cookies)
    result = api.login()
    account = store.from_login(name, api, result)
    store.save(account, directory)
    return account


def create_guest_account(
    name: str = "guest",
    country: str = "TH",
    device_id: Optional[str] = None,
    directory: str = store.DEFAULT_DIR,
    proxy: Optional[str] = None,
    timeout: float = 20.0,
    fast_fail_429: bool = False,
    auto_claim: bool = False,
    verify: bool = True,
) -> store.Account:
    """Create (or re-open) a guest account over the API and store it.

    This is the ReID path: no emulator, no tapping. Three HTTP calls at most
    against the auth host and the game API:

    0. ``POST /auth/v3.5/check/GUEST`` - does this device id already own an
       account? If so the answer carries a ready-made ``cc`` and steps 1-2 are
       skipped entirely. This is what keeps repeated calls idempotent.
    1. ``POST /auth/v3.8/authentication/GUEST`` - create the account, get a
       ``userKey`` and a ``refreshUserToken``.
    2. ``POST /auth/v3.8/refresh`` - exchange the refresh token for a
       ``userToken`` (128 chars). That value *is* the ``cc`` cookie.
    3. ``GET /v12.4/login`` with the ``cc`` cookie alone - authenticate.

    The server keys accounts on the device id, so passing the same
    ``device_id`` twice returns the *same* account; use a fresh one to get a
    genuinely new id.

    ``proxy`` sends every call through an HTTP proxy. The auth host throttles
    per IP (``429``, and new-account creation is limited), so rotating proxies
    is the supported way to keep making ids.
    """
    from ..client import guest as G

    account = G.create_guest(country=country, device_id=device_id, verify=verify,
                             timeout=timeout, proxy=proxy,
                             fast_fail_429=fast_fail_429)

    stored = store.Account(
        name=name,
        cookies=account.cookies,
        user_key=account.user_key,
        mid=account.mid,
        rsn=account.rsn,
        user_type=account.user_type,
        level=account.level,
        last_stage=account.last_stage,
        refresh_user_token=getattr(account, "refresh_user_token", ""),
        device_id=account.device_id,
    )
    store.save(stored, directory)
    # Pre-warm _SESSIONS with the LoginResult already returned by guest_login_cc
    # so the next step does not pay for a second /login round-trip.
    try:
        raw_body = getattr(account, "raw_login", None) or {}
        raw_res = raw_body.get("result", raw_body) if isinstance(raw_body, Mapping) else {}
        if isinstance(raw_res, Mapping) and raw_res.get("id"):
            api = open_session(stored, proxy=proxy, fresh=True)
            api.login_result = LoginResult.from_payload(raw_res)
        if hasattr(account, "raw_login"):
            account.raw_login = {}
    except Exception:
        pass
    if auto_claim:
        try:
            trigger_first_login(name, directory=directory, proxy=proxy)
        except Exception:
            pass
    return stored


def export_xml(
    name: str,
    out_path: str = "",
    nation_code: str = "TH",
    language: str = "en",
    directory: str = store.DEFAULT_DIR,
) -> str:
    """Export a stored account to a game-compatible ``_LINE_COCOS_PREF_KEY.xml``."""
    import os
    from ..client import guest as G

    account = store.load(name, directory)
    if account is None:
        raise FileNotFoundError(f"no stored account named {name!r}")
    device_id = account.device_id or account.cookies.get("udid") or ""
    if not device_id:
        raise ValueError(f"account {name!r} has no device_id/udid")
    lf_ac = account.cookies.get("LF_AC", "")
    if not lf_ac:
        raise ValueError(f"account {name!r} has no LF_AC cookie")
    if not out_path:
        label = account.mid or account.name
        out_path = os.path.join(directory, f"{label}.xml")
    return G.export_pref_xml(
        path=out_path,
        device_id=device_id,
        lf_ac=lf_ac,
        nation_code=nation_code,
        language=language,
        user_type=account.user_type or "GUEST",
    )


def load_proxy_pool(path: str) -> List[str]:
    """Read non-empty, non-comment proxy lines and normalise to ``http://``.

    ``path`` may be a single file OR a directory. When it is a directory,
    every ``*.txt`` inside it is read and merged (sorted by name). That is
    how the ``bin/chan-proxy/`` override folder is consumed: drop any number
    of proxy lists in it and the whole pool is used; remove the folder and
    the callers fall back to ``bin/proxy.txt``.

    Accepts per line:
      - ``http://user:pass@ip:port`` / ``socks5://...``
      - ``user:pass@ip:port``
      - ``ip:port:user:pass`` (Webshare default download format)
      - ``ip:port``
    """
    import os

    lines: List[str] = []
    try:
        if os.path.isdir(path):
            for name in sorted(os.listdir(path)):
                low = name.lower()
                if not low.endswith(".txt"):
                    continue
                # Skip documentation files — only credential/pool *.txt count.
                if low in ("readme.txt", "readme", "notes.txt") or low.startswith("readme."):
                    continue
                full = os.path.join(path, name)
                try:
                    with open(full, "r", encoding="utf-8") as fh:
                        lines.extend(ln.strip() for ln in fh)
                except OSError:
                    continue
        else:
            with open(path, "r", encoding="utf-8") as fh:
                lines = [ln.strip() for ln in fh]
    except OSError:
        return []
    out: List[str] = []
    for ln in lines:
        if not ln or ln.startswith(("#", ";")):
            continue
        # A proxy line has no inline whitespace and holds at least one ':'
        # (host:port). This keeps prose out of the pool when a chan-proxy
        # folder accidentally picks up a note file.
        if " " in ln or "\t" in ln or ":" not in ln:
            continue
        if "://" in ln:
            out.append(ln)
            continue
        parts = ln.split(":")
        if "@" not in ln and len(parts) == 4 and parts[1].isdigit():
            host, port, user, pwd = parts
            out.append(f"http://{user}:{pwd}@{host}:{port}")
        else:
            out.append("http://" + ln)
    return out


def sync_webshare_proxies(
    api_key: str,
    out_path: str = "bin/proxy.txt",
    page_size: int = 100,
    timeout: float = 20.0,
) -> List[str]:
    """Fetch valid direct proxies from Webshare API v2 and save to ``out_path``."""
    import os
    import tempfile
    import requests

    if not api_key:
        raise ValueError("Webshare API key is required")

    proxies: List[str] = []
    url = f"https://proxy.webshare.io/api/v2/proxy/list/?mode=direct&page=1&page_size={int(page_size)}"
    headers = {"Authorization": f"Token {api_key}"}
    while url:
        resp = requests.get(url, headers=headers, timeout=timeout)
        if resp.status_code != 200:
            raise RuntimeError(f"Webshare API HTTP {resp.status_code}: {resp.text[:300]}")
        payload = resp.json()
        for row in payload.get("results") or []:
            if row.get("valid", True) is False:
                continue
            user = row.get("username") or ""
            pw = row.get("password") or ""
            addr = row.get("proxy_address") or ""
            port = row.get("port") or ""
            if not (addr and port):
                continue
            auth = f"{user}:{pw}@" if (user and pw) else ""
            proxies.append(f"http://{auth}{addr}:{port}")
        url = payload.get("next") or ""

    if out_path:
        parent = os.path.dirname(os.path.abspath(out_path))
        os.makedirs(parent, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fh.write("\n".join(proxies) + ("\n" if proxies else ""))
            os.replace(tmp, out_path)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise
    return proxies


def _next_batch_start(prefix: str, directory: str) -> int:
    """Return the next unused 1-based index for ``{prefix}_NNN`` accounts."""
    import re

    pat = re.compile(rf"^{re.escape(prefix)}_(\d+)$")
    highest = 0
    for acc in store.list_accounts(directory):
        m = pat.match(acc.name)
        if m:
            highest = max(highest, int(m.group(1)))
    return highest + 1


def batch_create_guests(
    count: int,
    prefix: str = "guest",
    country: str = "TH",
    proxies: Optional[List[str]] = None,
    xml_dir: str = "",
    delay: float = 0.2,
    directory: str = store.DEFAULT_DIR,
    start: Optional[int] = None,
    max_proxy_tries: int = 4,
    workers: int = 5,
    timeout: float = 12.0,
) -> List[Dict[str, Any]]:
    """Create ``count`` guest accounts rotating across ``proxies``, optionally exporting XMLs."""
    from concurrent.futures import ThreadPoolExecutor
    import os
    import sys
    import threading
    import time

    total = max(0, int(count))
    if total == 0:
        return []

    pool = list(proxies or [])
    base_index = _next_batch_start(prefix, directory) if start is None else max(1, int(start))
    cursor_lock = threading.Lock()
    proxy_cursor = 0

    def _next_proxy() -> Optional[str]:
        nonlocal proxy_cursor
        if not pool:
            return None
        with cursor_lock:
            p = pool[proxy_cursor % len(pool)]
            proxy_cursor += 1
            return p

    def _worker(idx: int) -> Dict[str, Any]:
        name = f"{prefix}_{base_index + idx:03d}"
        tries = min(len(pool), max(1, int(max_proxy_tries))) if pool else 1
        last_exc: Optional[Exception] = None
        used_proxy: Optional[str] = None
        created: Optional[store.Account] = None

        for _ in range(tries):
            used_proxy = _next_proxy()
            try:
                created = create_guest_account(
                    name=name,
                    country=country,
                    directory=directory,
                    proxy=used_proxy,
                    timeout=timeout,
                    fast_fail_429=bool(pool),
                )
                break
            except Exception as exc:
                last_exc = exc

        if created is not None:
            xml_path = ""
            if xml_dir:
                fname = f"{created.mid or created.name}_{created.rsn or created.device_id[:8]}.xml"
                xml_path = export_xml(
                    created.name,
                    out_path=os.path.join(xml_dir, fname),
                    nation_code=country,
                    directory=directory,
                )
            row = {
                "ok": True,
                "name": created.name,
                "mid": created.mid,
                "user_key": created.user_key,
                "device_id": created.device_id,
                "proxy": used_proxy or "direct",
                "xml": xml_path,
            }
            print(f"[batch {idx + 1}/{total}] OK {created.name} -> {created.mid}", file=sys.stderr, flush=True)
        else:
            row = {
                "ok": False,
                "name": name,
                "proxy": used_proxy or "direct",
                "error": str(last_exc) if last_exc else "unknown error",
            }
            print(f"[batch {idx + 1}/{total}] FAIL {name}: {row['error']}", file=sys.stderr, flush=True)

        if delay > 0:
            time.sleep(delay)
        return row

    n_workers = min(total, max(1, int(workers))) if len(pool) > 1 else 1
    if n_workers == 1:
        return [_worker(i) for i in range(total)]

    with ThreadPoolExecutor(max_workers=n_workers) as ex:
        return list(ex.map(_worker, range(total)))


def _sum_amount(items: Any) -> int:
    if not isinstance(items, list):
        return 0
    total = 0
    for it in items:
        if not isinstance(it, dict):
            continue
        total += int(it.get("amount") or it.get("freeAmount") or 0)
    return total


def _ticket_totals(item: Any, active_event_codes: Optional[Iterable[str]] = None) -> Dict[str, int]:
    """Sum gacha tickets by itemType so the key name the server uses does not matter.

    Live /player/item hides premiumGachaTicketItems unless ``pGacha=true`` and
    uses itemType ``P_GACHA``/``CLS_GACHA``/``ET_GACHA`` inside each list.
    Note: ``amount`` is already ``freeAmount + paidAmount`` on live payloads,
    so never add ``amount`` and ``freeAmount`` together.
    """
    totals: Dict[str, int] = {"premium": 0, "classic": 0, "event": 0}
    if not isinstance(item, dict):
        return totals
    ev_allow = {str(c).strip() for c in (active_event_codes or []) if str(c).strip()}
    for bucket in item.values():
        if not isinstance(bucket, list):
            continue
        for it in bucket:
            if not isinstance(it, dict):
                continue
            item_type = str(it.get("itemType") or "")
            if it.get("amount") is not None:
                amount = int(it.get("amount") or 0)
            else:
                amount = int(it.get("freeAmount") or 0) + int(it.get("paidAmount") or 0)
            if item_type == "P_GACHA":
                totals["premium"] += amount
            elif item_type == "CLS_GACHA":
                totals["classic"] += amount
            elif item_type == "ET_GACHA":
                if ev_allow:
                    ic = str(it.get("itemCode") or "").strip()
                    if ic and ic not in ev_allow:
                        continue
                totals["event"] += amount
    return totals


def status(name: str, directory: str = store.DEFAULT_DIR,
           proxy: Optional[str] = None,
           use_cached_login: bool = False) -> Dict[str, Any]:
    """One-line-ish account snapshot, with gacha ticket totals from /player/item."""
    def _inner(api: LgrgsApi) -> Dict[str, Any]:
        result = (api.login_result or api.login()) if use_cached_login else api.login()
        tickets = {"premium": 0, "classic": 0, "event": 0, "total": 0}
        try:
            item = api.player_item(pGacha=True, clsGacha=True, etGacha=True)
            totals = _ticket_totals(item)
            totals["total"] = totals["premium"] + totals["classic"] + totals["event"]
            tickets = totals
        except Exception:
            pass
        return {
            "user_key": result.user_key,
            "mid": result.mid,
            "type": result.user_type,
            "level": result.level,
            "ruby": result.ruby,
            "coin": result.coin,
            "guild": result.guild_name,
            "last_stage": result.last_stage,
            "tickets": tickets,
        }
    return _run(name, _inner, directory, proxy=proxy)


def _gacha_info_prices(info: Mapping[str, Any]) -> Dict[str, Any]:
    """Extract effective ruby/ticket cost and ticket kind from a gachaGroupInfo row.

    Live ``/gacha/info`` sets ``needTicket=0`` on ULTRA RARE / CLASSIC banners
    and instead puts the ticket cost in ``ticketPayableType``/``ticketPayableCost``
    and ``display*TicketPrice``; multi-pulls put the total ruby cost in
    ``displayRubyPrice`` while ``needRuby`` is only the per-unit base.
    """
    gacha_type = str(info.get("gachaType") or info.get("gachaPlayType") or "").upper()
    tk_pay = str(info.get("ticketPayableType") or "").upper()
    ruby = int(info.get("displayRubyPrice") or info.get("needRuby") or 0)
    ticket = 0
    ticket_kind = ""
    if gacha_type == "EVENT_TICKET" or info.get("displayEventTicketPrice") or info.get("needEventTicket"):
        ticket_kind = "event"
        ticket = int(info.get("displayEventTicketPrice") or info.get("needEventTicket") or 0)
    elif tk_pay == "CLASSIC_TICKET" or info.get("displayClassicTicketPrice") or info.get("needClassicTicket"):
        ticket_kind = "classic"
        ticket = int(info.get("displayClassicTicketPrice") or info.get("ticketPayableCost") or info.get("needClassicTicket") or 0)
    elif tk_pay == "TICKET" or info.get("displayTicketPrice") or info.get("needTicket"):
        ticket_kind = "premium"
        ticket = int(info.get("displayTicketPrice") or info.get("ticketPayableCost") or info.get("needTicket") or 0)
    return {
        "gacha_type": gacha_type,
        "ruby": ruby,
        "ticket": ticket,
        "ticket_kind": ticket_kind,
    }


def gacha_overview(name: str, directory: str = store.DEFAULT_DIR,
                   proxy: Optional[str] = None) -> List[Dict[str, Any]]:
    """Flatten ``/gacha/info`` into one row per purchasable pull option."""
    def _inner(api: LgrgsApi) -> List[Dict[str, Any]]:
        if api.login_result is None:
            api.login()
        payload = api.gacha_info()
        rows: List[Dict[str, Any]] = []
        for entry in payload.get("gachaGroupResponseList") or []:
            group = entry.get("gachaGroup") or {}
            for info in group.get("gachaGroupInfos") or []:
                cost = _gacha_info_prices(info)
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
        return rows
    return _run(name, _inner, directory, proxy=proxy)


def target_catalog(
    name: str = "",
    sync_db: bool = False,
    directory: str = store.DEFAULT_DIR,
    proxy: Optional[str] = None,
) -> Dict[str, Any]:
    """Return built-in target presets and (when ``name`` given) live banner reward codes."""
    from ..client import catalog

    result: Dict[str, Any] = {
        "presets": {k: list(v) for k, v in catalog.TARGET_PRESETS.items()},
        "banners": [],
    }
    if name:
        def _inner(api: LgrgsApi) -> Dict[str, Any]:
            api.login()
            if sync_db:
                result["synced_dbs"] = catalog.sync_lang_dbs(api)
            result["banners"] = catalog.list_banner_targets(api)
            return result
        return _run(name, _inner, directory, proxy=proxy)
    return result


def _export_matched_account(name: str, export_dir: str, country: str, directory: str) -> Dict[str, str]:
    import os

    os.makedirs(export_dir, exist_ok=True)
    xml_pref = export_xml(
        name,
        out_path=os.path.join(export_dir, f"{name}_LINE_COCOS_PREF_KEY.xml"),
        nation_code=country,
        directory=directory,
    )
    xml_cocos = export_cocos_prefs(
        name,
        out_path=os.path.join(export_dir, f"{name}_Cocos2dxPrefsFile.xml"),
        nation_code=country,
        directory=directory,
    )
    return {"pref_xml": xml_pref, "cocos_xml": xml_cocos}


def check_account(
    name: str,
    targets: Optional[Sequence[str]] = None,
    presets: Optional[Sequence[str]] = None,
    min_grade: int = 0,
    ignore_starters: bool = True,
    export_dir: str = "",
    country: str = "TH",
    directory: str = store.DEFAULT_DIR,
    proxy: Optional[str] = None,
) -> Dict[str, Any]:
    """Inspect account units/equips against target rules to decide keep vs discard."""
    from ..client import catalog

    def _inner(api: LgrgsApi) -> Dict[str, Any]:
        lr = api.login()
        ue = api.player_units_equip(inven=True, team=False, deck=False)
        items = list(ue.get("playerUnits") or []) + list(ue.get("playerEquips") or [])
        ignore = catalog.STARTER_UNIT_CODES if ignore_starters else ()
        verdict = catalog.match_items(
            items,
            targets=targets,
            presets=presets,
            min_grade=min_grade,
            ignore_codes=ignore,
        )
        return {
            "account": name,
            "mid": lr.mid,
            "level": lr.level,
            "ruby": lr.ruby,
            "keep": verdict["keep"],
            "matched": verdict["matched"],
            "checked_count": len(verdict["checked"]),
            "patterns": verdict["patterns"],
        }

    out = _run(name, _inner, directory, proxy=proxy)
    if out["keep"] and export_dir:
        out["exported"] = _export_matched_account(name, export_dir, country, directory)
    return out


def gacha_pull_and_check(
    name: str,
    group_id: str,
    gacha_index: int = 1,
    gacha_id: str = "",
    use_ticket: bool = True,
    use_discount: bool = False,
    targets: Optional[Sequence[str]] = None,
    presets: Optional[Sequence[str]] = None,
    min_grade: int = 0,
    export_dir: str = "",
    country: str = "TH",
    directory: str = store.DEFAULT_DIR,
    proxy: Optional[str] = None,
) -> Dict[str, Any]:
    """Pull a gacha banner headlessly, evaluate pulled units, and optionally export XMLs."""
    from ..client import catalog

    def _inner(api: LgrgsApi) -> Dict[str, Any]:
        lr = api.login_result or api.login()
        gid = gacha_id
        if not gid:
            info = api.gacha_info()
            for entry in info.get("gachaGroupResponseList") or []:
                grp = entry.get("gachaGroup") or {}
                if grp.get("groupId") == group_id:
                    for opt in grp.get("gachaGroupInfos") or []:
                        if int(opt.get("gachaIndex") or 0) == int(gacha_index):
                            gid = str(opt.get("gachaId") or "")
                            break
        if not gid:
            raise ValueError(f"could not resolve gachaId for group={group_id!r}, index={gacha_index}")

        pull = api.gacha_pull(
            gid, group_id, gacha_index=gacha_index,
            use_discount=use_discount, use_ticket=use_ticket,
        )
        verdict = catalog.match_items(
            pull.units, targets=targets, presets=presets, min_grade=min_grade,
        )
        return {
            "account": name,
            "mid": lr.mid,
            "group_id": group_id,
            "gacha_id": gid,
            "gacha_index": gacha_index,
            "used_tickets": pull.used_tickets,
            "used_rubies": pull.used_rubies,
            "keep": verdict["keep"],
            "matched": verdict["matched"],
            "pulled": verdict["checked"],
            "patterns": verdict["patterns"],
        }

    out = _run(name, _inner, directory, proxy=proxy)
    if out["keep"] and export_dir:
        out["exported"] = _export_matched_account(name, export_dir, country, directory)
    return out


def giftbox(name: str, directory: str = store.DEFAULT_DIR,
            proxy: Optional[str] = None) -> Dict[str, Any]:
    """Gift box contents as returned by the server."""
    def _inner(api: LgrgsApi) -> Dict[str, Any]:
        api.login()
        payload = api.giftbox_list()
        boxes = payload.get("giftBox") or {}
        gifts = list((boxes.get("gift") or {}).get("playerGifts") or [])
        friendship = list((boxes.get("friendship") or {}).get("playerGifts") or [])
        return {
            "promo": len(payload.get("promoList") or []),
            "gift_count": len(gifts),
            "friendship_count": len(friendship),
            "gifts": gifts,
            "friendship": friendship,
            "ad": payload.get("ad"),
            "raw_keys": sorted(payload.keys()),
            "payload": payload,
        }
    return _run(name, _inner, directory, proxy=proxy)


def claim_giftbox(
    name: str,
    box_type: str = "all",
    gift_sn: Optional[Union[int, str]] = None,
    directory: str = store.DEFAULT_DIR,
    proxy: Optional[str] = None,
) -> Dict[str, Any]:
    """Claim one or all items from the gift and/or friendship boxes."""
    def _inner(api: LgrgsApi) -> Dict[str, Any]:
        if getattr(api, "login_result", None) is None:
            api.login()
        if gift_sn is not None:
            box = "gift" if box_type == "all" else box_type
            res = api.giftbox_receive(box, gift_sn)
            return {
                "mode": "single",
                "box_type": box,
                "gift_sn": gift_sn,
                "received": res.get("received", res),
            }

        targets = ("gift", "friendship") if box_type == "all" else (box_type,)
        claimed: Dict[str, Any] = {}
        for box in targets:
            res = api.giftbox_receive_all(box)
            remaining = ((res.get("giftBox") or {}).get(box) or {}).get("playerGifts") or []
            claimed[box] = {
                "received": res.get("received") or {},
                "remaining": len(remaining),
            }
            # Keep cached login_result level/ruby fresh without another /login call.
            lr = getattr(api, "login_result", None)
            player = res.get("player")
            if lr is not None and isinstance(player, Mapping):
                if isinstance(player.get("level"), int):
                    lr.level = player["level"]
                rb = res.get("rubyBalance") or player.get("ruby")
                if isinstance(rb, Mapping) and rb.get("total") is not None:
                    lr.ruby = int(rb["total"])
        return {"mode": "all", "claimed": claimed}
    return _run(name, _inner, directory, proxy=proxy)


#: Fallback active ticket-granting popup codes when live /home/raw discovery has not run yet.
FAST_POPUP_CODES = (8240, 8241, 8243, 8297)

_LIVE_POPUP_LOCK = threading.Lock()
_LIVE_POPUP_CACHE: Dict[str, Any] = {"codes": [], "at": 0.0}
_LIVE_POPUP_TTL = 600.0


def extract_rewardable_popup_codes(home_raw: Any) -> Tuple[List[int], bool]:
    """Extract live rewardable popup ``seq`` codes from a ``/home/raw`` payload.

    LINE Rangers returns the account's active front-page popups in
    ``home_raw["popupsWOSales"]`` where every reward-granting popup carries
    ``"rewardable": true`` (or ``ableToReceive`` / ``ableToReceiveBonus``).

    Returns ``(codes, has_popup_list)`` where ``has_popup_list`` is ``True`` if
    the server actually included ``popupsWOSales`` in the response (tutorial-
    incomplete LV1 guests omit the key).
    """
    if not isinstance(home_raw, Mapping):
        return [], False
    has_list = "popupsWOSales" in home_raw
    candidates: List[Any] = []
    wo = home_raw.get("popupsWOSales")
    if isinstance(wo, list):
        candidates.extend(wo)
    sp = home_raw.get("salesPopupResponse")
    if isinstance(sp, Mapping) and isinstance(sp.get("salesPopups"), list):
        candidates.extend(sp["salesPopups"])
    extra = home_raw.get("popups")
    if isinstance(extra, list):
        candidates.extend(extra)

    codes: List[int] = []
    seen = set()
    for item in candidates:
        if not isinstance(item, Mapping):
            continue
        if not (item.get("rewardable") or item.get("ableToReceive") or item.get("ableToReceiveBonus")):
            continue
        raw_seq = item.get("seq")
        try:
            seq = int(raw_seq)
        except Exception:
            continue
        if seq > 0 and seq not in seen:
            seen.add(seq)
            codes.append(seq)
    return codes, has_list


def record_live_popup_codes(codes: Sequence[int]) -> List[int]:
    """Merge newly discovered live popup codes into the 10-minute shared cache."""
    clean = []
    for c in codes or ():
        try:
            ci = int(c)
            if ci > 0 and ci not in clean:
                clean.append(ci)
        except Exception:
            pass
    if not clean:
        return get_cached_popup_codes()
    with _LIVE_POPUP_LOCK:
        merged = list(clean)
        for c in _LIVE_POPUP_CACHE.get("codes") or ():
            if c not in merged:
                merged.append(c)
        _LIVE_POPUP_CACHE["codes"] = merged
        _LIVE_POPUP_CACHE["at"] = time.time()
        return list(merged)


def get_cached_popup_codes(include_fallback: bool = True) -> List[int]:
    """Return recently auto-discovered live popup codes (optionally merged with fallbacks)."""
    with _LIVE_POPUP_LOCK:
        cached = list(_LIVE_POPUP_CACHE.get("codes") or ())
    if not include_fallback:
        return cached
    out = list(cached)
    for c in FAST_POPUP_CODES:
        if c not in out:
            out.append(c)
    return out


def trigger_first_login(
    name: str,
    directory: str = store.DEFAULT_DIR,
    proxy: Optional[str] = None,
    claim_box: bool = True,
    fast: bool = False,
) -> Dict[str, Any]:
    """Replay the game client's first-launch call chain so the server spawns
    FTLE / maintenance / bug-compensation gifts into the giftbox, then optionally
    claim all.

    Auto-discovers active rewardable popup codes from ``/home/raw``
    (``popupsWOSales`` where ``rewardable=True``) so new game updates are picked
    up automatically without hardcoded code lists.

    When ``fast=True`` (used by reroll workers), refreshes the live popup cache
    at most once every 10 minutes and skips the slow priming calls on all
    subsequent guests.
    """
    import time as _time

    def _inner(api: LgrgsApi) -> Dict[str, Any]:
        if getattr(api, "login_result", None) is None:
            api.login()
        steps: List[Dict[str, Any]] = []
        home_raw: Any = None

        if not fast:
            def _do(method: str, path: str, **kw: Any) -> Any:
                try:
                    res = api.call(method, path, **kw)
                    steps.append({"path": path, "ok": True})
                    return res
                except Exception as exc:  # pragma: no cover - best effort
                    steps.append({"path": path, "ok": False, "error": str(exc)[:120]})
                    return None

            _do("POST", "/push/register", json_body={
                "deviceType": "ANDROID", "language": "en", "deviceToken": ""})
            _do("GET", "/new/resources/all")
            ts = int(_time.time() * 1000)
            home_raw = _do("GET", f"/home/raw?isFirst=true&Timestamp={ts}&marketLocale=TH")
            _do("GET", "/notice/news")
            _do("GET", "/attendance/cbu")
            _do("GET", "/package/reward/history")
            _do("GET", "/home")
        else:
            # Refresh live popup list from /home/raw at most once per _LIVE_POPUP_TTL
            with _LIVE_POPUP_LOCK:
                stale = (not _LIVE_POPUP_CACHE.get("codes")) or (
                    (_time.time() - float(_LIVE_POPUP_CACHE.get("at") or 0.0)) >= _LIVE_POPUP_TTL
                )
            if stale:
                try:
                    ts = int(_time.time() * 1000)
                    home_raw = api.call("GET", f"/home/raw?isFirst=true&Timestamp={ts}&marketLocale=TH")
                except Exception:
                    home_raw = None

        auto_codes, has_popup_list = extract_rewardable_popup_codes(home_raw)
        if auto_codes:
            record_live_popup_codes(auto_codes)

        if has_popup_list and not fast:
            popup_codes = list(auto_codes)
        elif has_popup_list and auto_codes:
            popup_codes = list(auto_codes)
        else:
            popup_codes = get_cached_popup_codes(include_fallback=True)
            if not fast:
                for c in (8240, 8241, 8242, 8243, 8255, 8256, 8264, 8297):
                    if c not in popup_codes:
                        popup_codes.append(c)

        popups_ok = 0
        for code in popup_codes:
            try:
                api.popup_reward(code)
                popups_ok += 1
            except Exception:
                pass
        steps.append({"popup_rewards_fired": popups_ok,
                      "popup_rewards_attempted": len(popup_codes),
                      "popup_codes": list(popup_codes)})

        before_n = 0
        if not fast or claim_box:
            before = api.giftbox_list()
            before_n = len(((before.get("giftBox") or {}).get("gift") or {}).get("playerGifts") or [])

        claimed: Dict[str, Any] = {}
        if claim_box:
            for box in ("gift", "friendship"):
                try:
                    res = api.giftbox_receive_all(box)
                    received = res.get("received") or {}
                    remaining = ((res.get("giftBox") or {}).get(box) or {}).get("playerGifts") or []
                    claimed[box] = {"count": len(received), "remaining": len(remaining)}
                except Exception as exc:  # pragma: no cover
                    claimed[box] = {"error": str(exc)[:120]}

        return {
            "primed": steps,
            "pre_claim_gifts": before_n,
            "claimed": claimed,
        }
    return _run(name, _inner, directory, proxy=proxy)


def grind_to_level(
    name: str,
    target_level: int,
    stage_code: str = "",
    stage_codes: Optional[Sequence[str]] = None,
    team_type: str = "team1",
    wait_sec: int = 0,
    max_runs: int = 40,
    directory: str = store.DEFAULT_DIR,
    proxy: Optional[str] = None,
    min_runs: int = 0,
    init_quest: bool = False,
    claim_completed_quest: bool = False,
) -> Dict[str, Any]:
    """Loop ``stage_win`` until ``level >= target_level`` (and ``runs >= min_runs``) or ``max_runs`` hit.

    When ``init_quest=True``, primes ``GET /dailyquest`` before the first stage so
    the server tracks Newbie Quest #0 (``Clear Main Stage 0/3``) accurately.
    """
    def _inner(api: LgrgsApi) -> Dict[str, Any]:
        login_res = getattr(api, "login_result", None) or api.login()
        seq = [str(s).strip() for s in (stage_codes or ()) if str(s).strip()]
        fallback_code = stage_code or (seq[0] if seq else "") or login_res.last_stage or "st01"
        if not seq:
            seq = [fallback_code]
        if init_quest:
            try:
                api.call("GET", "/dailyquest")
            except Exception:
                pass
        current_level = int(login_res.level or 0)
        start_level = current_level
        runs: List[Dict[str, Any]] = []
        stages_played: List[str] = []
        last_ok_code = fallback_code
        need_min = max(0, int(min_runs or 0))
        for run_idx in range(max(1, int(max_runs))):
            if current_level >= int(target_level) and len(runs) >= need_min:
                break
            code = seq[run_idx] if run_idx < len(seq) else last_ok_code
            try:
                out = api.stage_win(
                    code, team_type=team_type, wait_sec=wait_sec,
                    rsn=login_res.rsn, uid=login_res.uid,
                )
            except ApiError as exc:
                # 102201 = stage not unlocked yet -> fall back to previous cleared stage
                if str(exc.code) == "102201" and code != last_ok_code:
                    code = last_ok_code
                    out = api.stage_win(
                        code, team_type=team_type, wait_sec=wait_sec,
                        rsn=login_res.rsn, uid=login_res.uid,
                    )
                else:
                    raise
            last_ok_code = code
            stages_played.append(code)
            summary = _summarize_stage_win(out)
            runs.append(summary)
            lvl = summary.get("level")
            if isinstance(lvl, int):
                current_level = lvl
            ls = summary.get("last_stage")
            if ls:
                login_res.last_stage = str(ls)

        quests_claimed = 0
        if claim_completed_quest:
            try:
                dq = (api.call("GET", "/dailyquest") or {}).get("playerDailyQuest") or {}
                qtype = dq.get("questType") or "NEWBI"
                for c in (dq.get("contents") or []):
                    if isinstance(c, Mapping) and c.get("missionComplete") and not c.get("receiveReward"):
                        try:
                            api.call("POST", f"/dailyquest/receive/reward/{qtype}/{int(c.get('index'))}", json_body={})
                            quests_claimed += 1
                        except Exception:
                            pass
            except Exception:
                pass

        if current_level > start_level:
            login_res.level = current_level
            # Each level-up grants +3 rubies on fresh accounts; keep cached ruby in sync.
            login_res.ruby = int(login_res.ruby or 0) + 3 * (current_level - start_level)
        return {
            "stage_code": last_ok_code,
            "stages_played": stages_played,
            "target_level": int(target_level),
            "final_level": current_level,
            "runs": len(runs),
            "quests_claimed": quests_claimed,
            "reached": current_level >= int(target_level),
            "results": runs,
        }
    return _run(name, _inner, directory, proxy=proxy)


_SEVENDAYS_SEQ_CACHE = [0, 0.0]  # [seq, timestamp]


def sevendays(
    name: str,
    claim: bool = False,
    directory: str = store.DEFAULT_DIR,
    proxy: Optional[str] = None,
    fast_day1: bool = False,
) -> Dict[str, Any]:
    """List 7-day quest state; optionally claim every available reward."""
    def _inner(api: LgrgsApi) -> Dict[str, Any]:
        if getattr(api, "login_result", None) is None:
            api.login()

        # Fast path for freshly minted day-1 reroll guests: skip GET /list when
        # the active event seq is cached, and POST attendance/1 directly.
        if fast_day1 and claim:
            cached_seq, cached_at = _SEVENDAYS_SEQ_CACHE
            if cached_seq > 0 and (time.time() - cached_at) < 600:
                try:
                    res = api.sevendays_claim_attendance(cached_seq, 1)
                    att = [{"kind": "attendance", "seq": cached_seq, "day": 1,
                            "ok": True, "resp": res}]
                    return {
                        "events": [{"seq": cached_seq, "current_day": 1}],
                        "claimed": att,
                        "claimed_ok": 1,
                        "rewards": _sevendays_reward_list(att),
                    }
                except Exception:
                    # Event seq may have rotated; fall through to full list fetch.
                    _SEVENDAYS_SEQ_CACHE[0] = 0

        raw = api.sevendays_list()
        events = raw if isinstance(raw, list) else [raw] if isinstance(raw, Mapping) else []

        attempts: List[Dict[str, Any]] = []
        summary: List[Dict[str, Any]] = []

        for event in events:
            if not isinstance(event, Mapping):
                continue
            seq = int(event.get("seq") or 0)
            if seq > 0:
                _SEVENDAYS_SEQ_CACHE[0] = seq
                _SEVENDAYS_SEQ_CACHE[1] = time.time()
            cur_day = int(event.get("currentContinuousDay") or 0)
            final_done = bool(event.get("receiveFinalReward"))
            final_ready = bool(event.get("finalMissionComplete"))
            attendance = event.get("playerAttendanceMissions") or []
            dailies = event.get("playerDailyMissions") or []

            summary.append({
                "seq": seq,
                "current_day": cur_day,
                "final_complete": final_ready,
                "final_received": final_done,
                "all_received": bool(event.get("allMissionRewardReceived")),
                "attendance_total": len(attendance),
                "daily_days": len(dailies),
            })

            if not claim:
                continue

            # Attendance: the `{index}` in the URL is the DAY NUMBER
            # (missionCondition 1..7), not the list position. Sending the list
            # position (0-based) answers 120901 "condition 0" for every slot, so
            # nothing was ever claimed and the quest stayed empty forever.
            for att in attendance:
                if not isinstance(att, Mapping):
                    continue
                if att.get("receiveReward") or not att.get("missionComplete"):
                    continue
                day_no = int(att.get("missionCondition") or 0)
                if day_no <= 0:
                    continue
                try:
                    res = api.sevendays_claim_attendance(seq, day_no)
                    attempts.append({"kind": "attendance", "seq": seq, "day": day_no,
                                     "ok": True, "resp": res})
                except Exception as exc:  # pragma: no cover
                    attempts.append({"kind": "attendance", "seq": seq, "day": day_no,
                                     "ok": False, "error": str(exc)})

            # Daily missions: missionSn is `missionObject` (or "0" when the
            # mission has none) — the list position answers 120901 as well.
            # Only completed, unclaimed rows are worth a request; a fresh guest
            # completes none of them, so this loop normally sends nothing.
            for daily in dailies:
                if not isinstance(daily, Mapping):
                    continue
                mday = int(daily.get("day") or 0)
                for det in daily.get("detail") or []:
                    if not isinstance(det, Mapping):
                        continue
                    if det.get("receiveReward") or not det.get("missionComplete"):
                        continue
                    mtype = str(det.get("missionType") or "")
                    sn = str(det.get("missionObject") or "0")
                    if not mtype:
                        continue
                    try:
                        res = api.sevendays_claim_daily(seq, mday, mtype, sn)
                        attempts.append({"kind": "daily", "seq": seq, "day": mday,
                                         "mission_type": mtype, "mission_sn": sn,
                                         "ok": True, "resp": res})
                    except Exception as exc:  # pragma: no cover
                        attempts.append({"kind": "daily", "seq": seq, "day": mday,
                                         "mission_type": mtype, "mission_sn": sn,
                                         "ok": False, "error": str(exc)})

            # Final reward only exists once the 7 days are complete; posting
            # early answers 120902, which is noise, not a failure.
            if final_ready and not final_done:
                try:
                    res = api.sevendays_claim_final(seq)
                    attempts.append({"kind": "final", "seq": seq, "ok": True, "resp": res})
                except Exception as exc:  # pragma: no cover
                    attempts.append({"kind": "final", "seq": seq, "ok": False, "error": str(exc)})

        return {
            "events": summary,
            "claimed": attempts if claim else None,
            "claimed_ok": sum(1 for a in attempts if a.get("ok")),
            "rewards": _sevendays_reward_list(attempts),
        }
    return _run(name, _inner, directory, proxy=proxy)


def _sevendays_reward_list(attempts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Flatten the rewards actually received, for the job log.

    A claim that answers 200 carries the reward it paid out; summing those is
    the only way to tell "the quest gave nothing" apart from "we never asked
    the server correctly".
    """
    out: List[Dict[str, Any]] = []
    for att in attempts:
        if not att.get("ok"):
            continue
        resp = att.get("resp")
        rewards = resp.get("missionRewards") if isinstance(resp, Mapping) else None
        for r in rewards or []:
            if not isinstance(r, Mapping):
                continue
            out.append({
                "type": r.get("rewardType"),
                "code": r.get("code"),
                "amount": int(r.get("amount") or 0),
            })
    return out


def stage_info(name: str, directory: str = store.DEFAULT_DIR,
               proxy: Optional[str] = None) -> Dict[str, Any]:
    def _inner(api: LgrgsApi) -> Dict[str, Any]:
        last = api.stage_last()
        stage = last.get("lastStage") or {}
        return {
            "stage_code": stage.get("stageCode"),
            "area_code": stage.get("areaCode"),
            "cleared_hard": len(last.get("todayClearedHardStages") or []),
            "cleared_extreme": len(last.get("todayClearedExtremeStages") or []),
        }
    return _run(name, _inner, directory, proxy=proxy)


def battle_setup(name: str, stage_code: str = "", team_type: str = "team1",
                 directory: str = store.DEFAULT_DIR,
                 proxy: Optional[str] = None) -> Dict[str, Any]:
    """Enter a stage over the API and report the resulting battle setup.

    This is the headless equivalent of picking a stage, confirming the team and
    pressing START. The server answers with the enemy machine, the tower HP
    pool and the energy tables - everything the client needs to run the battle
    simulation locally, plus the ``battleSn`` that identifies this battle to
    ``/stage/save``.

    With no ``stage_code`` the account's last stage is used.
    """
    def _inner(api: LgrgsApi) -> Dict[str, Any]:
        login_res = api.login()
        code = stage_code or login_res.last_stage
        if not code:
            raise ValueError("no stage code given and the account has no last stage")
        entry = api.stage_enter(code, team_type=team_type)
        return {
            "stage_code": entry.stage_code,
            "battle_sn": entry.battle_sn,
            "enemy_tower_hp": entry.enemy_tower_hp,
            "is_enterable": entry.is_enterable,
            "machine": entry.machine,
            "need_energy": entry.need_energy,
            "charge_speed": entry.charge_speed,
            "max_energy": entry.max_energy,
            "battle_game_item": entry.battle_game_item,
            "team_slots": sorted(entry.teams.keys()),
            "player_upgrade_level_status": entry.player_upgrade_level_status,
        }
    return _run(name, _inner, directory, proxy=proxy)


def _summarize_stage_win(outcome: Dict[str, Any]) -> Dict[str, Any]:
    save = outcome.get("save") or {}
    br = save.get("battleResult") or save
    after_player = br.get("afterRewardPlayer") or {}
    after_stage = br.get("afterRewardStage") or {}
    return {
        "stage_code": outcome.get("stage_code"),
        "battle_sn": outcome.get("battle_sn"),
        "enemy_tower_hp": outcome.get("enemy_tower_hp"),
        "wait_sec": outcome.get("wait_sec"),
        "rewarded_coin": br.get("rewardedCoin"),
        "bonus_coin": br.get("bonusCoin"),
        "level": after_player.get("level"),
        "last_stage": after_player.get("lastStageCode"),
        "clear_count": after_stage.get("clearCount"),
        "complete": after_stage.get("complete"),
    }


def stage_clear(
    name: str,
    stage_code: str = "",
    team_type: str = "team1",
    wait_sec: int = 3,
    tutorial_type: str = "",
    count: int = 1,
    symmetric: bool = False,
    directory: str = store.DEFAULT_DIR,
    proxy: Optional[str] = None,
) -> Dict[str, Any]:
    """Enter and win a stage headlessly ``count`` times."""
    runs = max(1, int(count))

    def _inner(api: LgrgsApi) -> Dict[str, Any]:
        login_res = api.login()
        code = stage_code or login_res.last_stage or "st01"
        results = []
        for _ in range(runs):
            out = api.stage_win(
                code,
                team_type=team_type,
                wait_sec=wait_sec,
                tutorial_type=tutorial_type,
                rsn=login_res.rsn,
                uid=login_res.uid,
                symmetric=symmetric,
            )
            results.append(_summarize_stage_win(out))
        return {
            "stage_code": code,
            "clears": len(results),
            "results": results,
        }
    return _run(name, _inner, directory, proxy=proxy)


STARTER_TUTORIAL_CONFIRMS = (
    "HOME_INTRO",
    "TEAM",
    "GIFT",
    "UPGRADE",
    "UPGRADE_GET",
    "GACHA",
    "GACHA_PITY",
    "SPCL_QUEST_NEWBIE",
    "SEVENDAYS_QUEST",
    "FRIEND",
    "ITEM",
)

LV10_TUTORIAL_CONFIRMS = (
    "BATTLE_SPEED",
    "AUTO_BATTLE",
    "NRML_STG_AUTO_PLAY",
    "SPCL_STG_AUTO_PLAY",
    "UPGRADE_MAX",
    "UPGRADE_MAX_GET",
    "TEAM_CHANGE",
    "TEAM_CHANGE_SET",
    "EQIP_GACHA",
    "EQUIP_GET",
    "EQUIP_GET_MTRL",
    "EQUIP_REINF",
    "EQUIP_WEAR",
    "EQUIP_SWITCH",
    "TREASURE",
    "SALLY_WEAPON",
    "STAR_WISH",
    "ROULETTE",
    "BINGO",
    "RANDOMDICE",
    "RANGERS_PASS",
    "RANGERS_PASS_BUY",
    "SKILL_PLUS_MATCH",
    "EVOLVE",
    "EVENT_STAGE_MENU",
    "EVENT_STAGE_TEAM",
    "EVENT_STAGE_BATTLE",
)

MID_TUTORIAL_CONFIRMS = (
    "EQUIP_UNLIMIT",
    "EQUIP_SPECIALIZE",
    "EARN_DR_LEONARD",
    "EARN_SP_LEONARD",
    "ENDLESS",
    "ENDLESS_BOSS",
    "ENDLESS_TIME",
    "ENDLESS_V2",
    "ENDLESS_V2_BOSS",
    "ENDLESS_V2_SIEGE",
    "ENDLESS_V2_TIME",
    "EVENT_GUILD_RAID",
    "EXPEDITION_LAB",
    "EXTR_GRADE_SEVEN",
    "EXTR_LAB",
    "GUILD_WAR_MENU",
    "GUILD_WAR_TEAM",
    "LABYRINTH_MAIN",
    "LABYRINTH_BATTLE",
    "LABYRINTH_ARTIFACT",
    "PVP_ELEMENTAL",
    "SPACE_TRAIN_MAIN",
    "SPACE_TRAIN_BATTLE",
)

LATE_TUTORIAL_CONFIRMS = (
    "HARD_MODE_STAGE",
    "EXTREME_MODE_STAGE",
)

DEFAULT_TUTORIAL_CONFIRMS = (
    STARTER_TUTORIAL_CONFIRMS
    + ("GO_STAGE2",)
    + LV10_TUTORIAL_CONFIRMS
    + MID_TUTORIAL_CONFIRMS
    + LATE_TUTORIAL_CONFIRMS
)


def _stage_num_from_code(stage_code: str) -> int:
    s = str(stage_code or "").strip().lower()
    if s.startswith("st") and s[2:].isdigit():
        return int(s[2:])
    return 0


def tutorial_confirms_for_account(level: int = 1, last_stage_num: int = 0) -> Tuple[str, ...]:
    """Return tutorial confirm keys that genuinely unlock at ``level`` / ``last_stage_num`` on real ADB.

    Crucially keeps ``AUTO_BATTLE``, ``NRML_STG_AUTO_PLAY``, ``SPCL_STG_AUTO_PLAY`` and
    ``BATTLE_SPEED`` locked until player reaches LV 10+, matching the real Android client.
    """
    lv = max(1, int(level or 1))
    st = max(0, int(last_stage_num or 0))
    keys: List[str] = list(STARTER_TUTORIAL_CONFIRMS)
    if st >= 1:
        keys.append("GO_STAGE2")
    if lv >= 10:
        keys.extend(LV10_TUTORIAL_CONFIRMS)
    if lv >= 30:
        keys.extend(MID_TUTORIAL_CONFIRMS)
    if lv >= 99 or st >= 120:
        keys.extend(LATE_TUTORIAL_CONFIRMS)
    return tuple(keys)


def resolve_custom_nickname(
    template: str,
    *,
    rsn: str = "",
    uid: str = "",
    seq: int = 1,
    filename: str = "",
    max_len: int = 24,
) -> str:
    """Render a custom nickname template with optional ``{rand}``, ``{n}``, ``{rsn}``, ``{uid}``, ``{file}`` tokens."""
    raw = str(template or "").strip()
    if not raw:
        return ""
    import random as _rnd
    import string as _str

    alpha = _str.ascii_lowercase + _str.digits
    fstem = re.sub(r"[^0-9A-Za-z\u0E00-\u0E7F_\-]+", "", os.path.splitext(os.path.basename(filename or ""))[0])[:10]

    def _sub(m):
        tok = m.group(1).lower()
        if tok in ("rand", "rand4"):
            return "".join(_rnd.choice(alpha) for _ in range(4))
        if tok == "rand6":
            return "".join(_rnd.choice(alpha) for _ in range(6))
        if tok in ("n", "num", "idx"):
            return str(max(1, int(seq or 1)))
        if tok == "rsn":
            return str(rsn or "").strip()
        if tok == "uid":
            return str(uid or "")[-6:]
        if tok == "file":
            return fstem
        return m.group(0)

    rendered = re.sub(r"\{(rand|rand4|rand6|n|num|idx|rsn|uid|file)\}", _sub, raw, flags=re.I)
    rendered = re.sub(r"[\r\n\t]+", " ", rendered).strip()
    if max_len > 0 and len(rendered) > max_len:
        rendered = rendered[:max_len].strip()
    return rendered


def apply_custom_nickname(
    api: LgrgsApi,
    template: str,
    *,
    rsn: str = "",
    uid: str = "",
    seq: int = 1,
    filename: str = "",
    on_log=None,
) -> str:
    """Set player nickname via ``POST /player/name`` before battling; returns applied name or ``""``."""
    nick = resolve_custom_nickname(template, rsn=rsn, uid=uid, seq=seq, filename=filename)
    if not nick:
        return ""
    try:
        res = api.player_set_name(nick)
        final_name = nick
        if isinstance(res, Mapping):
            pl = res.get("player") if isinstance(res.get("player"), Mapping) else {}
            final_name = str(res.get("userName") or pl.get("userName") or nick).strip() or nick
        if on_log is not None:
            on_log(f"✏️ เปลี่ยนชื่อก่อนตี → {final_name}")
        return final_name
    except Exception as exc:
        if on_log is not None:
            on_log(f"⚠️ เปลี่ยนชื่อ '{nick}' ไม่สำเร็จ ({str(exc)[:80]})")
        return ""


def confirm_tutorials_for_session(
    api: LgrgsApi,
    *,
    level: Optional[int] = None,
    last_stage_num: Optional[int] = None,
    parallel: int = 12,
    include_all: bool = False,
    skip_confirms: bool = False,
    skip_name: bool = False,
    custom_name: str = "",
) -> Dict[str, Any]:
    """Confirm nickname + optional level-appropriate tutorial flags on a session.

    When ``skip_confirms=True``, ONLY sets nickname cleanly without firing any
    ``/tutorial/confirm/...`` API skip calls (matches manual ADB rerolling).
    """
    from concurrent.futures import ThreadPoolExecutor

    lr = getattr(api, "login_result", None) or api.login()
    tut_state = dict((getattr(lr, "raw", None) or {}).get("tutorialStep") or {})
    cur_lv = int(level if level is not None else (getattr(lr, "level", 1) or 1))
    cur_st = int(
        last_stage_num
        if last_stage_num is not None
        else _stage_num_from_code(getattr(lr, "last_stage", "") or "")
    )

    nick_set = False
    nick = ""
    if not skip_name:
        nick = str(custom_name or getattr(lr, "rsn", "") or (lr.uid[:8] if getattr(lr, "uid", "") else "")).strip()
        if nick:
            try:
                api.player_set_name(nick)
                nick_set = True
            except Exception:
                pass

    if skip_confirms:
        return {
            "nick_set": nick_set,
            "nick": nick,
            "level": cur_lv,
            "last_stage_num": cur_st,
            "confirmed": 0,
            "attempted": 0,
        }

    allowed = (
        list(DEFAULT_TUTORIAL_CONFIRMS)
        if include_all
        else list(tutorial_confirms_for_account(cur_lv, cur_st))
    )
    allowed_set = set(allowed)
    keys = [k for k in allowed if tut_state.get(k) is not True]
    if include_all:
        for k in sorted(tut_state):
            if k != "START" and k not in allowed_set and tut_state.get(k) is not True:
                keys.append(k)

    def _cf(k: str) -> bool:
        try:
            api.tutorial_confirm(k)
            return True
        except Exception:
            return False

    confirmed = 0
    if keys:
        workers = max(1, min(16, int(parallel or 12)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            confirmed = sum(1 for ok in pool.map(_cf, keys) if ok)

    return {
        "nick_set": nick_set,
        "nick": nick,
        "level": cur_lv,
        "last_stage_num": cur_st,
        "confirmed": confirmed,
        "attempted": len(keys),
    }


def export_cocos_prefs(
    name: str,
    out_path: str = "",
    nation_code: str = "TH",
    directory: str = store.DEFAULT_DIR,
) -> str:
    """Export minimal ``Cocos2dxPrefsFile.xml`` disabling local Season 3 home intro tutorial."""
    import hashlib
    import os
    from xml.sax.saxutils import escape

    account = store.load(name, directory)
    if account is None:
        raise FileNotFoundError(f"no stored account named {name!r}")
    if not account.user_key:
        raise ValueError(f"account {name!r} has no user_key")

    uid_hash = hashlib.md5(account.user_key.encode("utf-8")).hexdigest().upper()
    target = out_path or os.path.join(directory, f"{name}_Cocos2dxPrefsFile.xml")
    os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
    xml_body = "\n".join([
        "<?xml version='1.0' encoding='utf-8' standalone='yes' ?>",
        "<map>",
        f'    <boolean name="COMPLETE_SEASON3_HOME_TUTORIAL{uid_hash}" value="true" />',
        f'    <boolean name="UDK_NEED_HOME_FIRST_CALL{uid_hash}" value="false" />',
        f'    <boolean name="CHECK_GUILD_SWAPSHOP_CONTRIBUTION_TUTORIAL" value="true" />',
        f'    <boolean name="IS_SPECIAL_STAGE_INTRO_SCENE_FINISHED{uid_hash}" value="true" />',
        f'    <string name="USER_GAME_ID">{escape(account.rsn or "")}</string>',
        f'    <string name="USER_NATION_CODE">{escape(nation_code)}</string>',
        "</map>",
        "",
    ])
    with open(target, "w", encoding="utf-8") as fh:
        fh.write(xml_body)
    return target


def run_tutorial(
    name: str,
    steps: Optional[Sequence[str]] = None,
    wait_sec: int = 0,
    directory: str = store.DEFAULT_DIR,
    proxy: Optional[str] = None,
    fast: bool = False,
) -> Dict[str, Any]:
    """Execute starter tutorial steps and nickname confirmation over the HTTP API.

    When ``fast=True`` (used by reroll workers), only executes the required
    ``START`` tutorial stage win (~0.5s) and skips the 65 optional UI confirm
    GETs and trailing ``/login`` (~45-70s saved per guest).
    """
    def _inner(api: LgrgsApi) -> Dict[str, Any]:
        lr = (getattr(api, "login_result", None) or api.login()) if fast else api.login()
        tut_state = dict(lr.raw.get("tutorialStep") or {})
        actions: List[Dict[str, Any]] = []

        if fast and steps is None:
            if not tut_state.get("START"):
                win_out = api.stage_win(
                    "st01", tutorial_type="START", wait_sec=wait_sec,
                    rsn=lr.rsn, uid=lr.uid,
                )
                actions.append({"step": "START", "result": _summarize_stage_win(win_out)})
            return {
                "uid": lr.uid,
                "level": lr.level,
                "coin": lr.coin,
                "ruby": lr.ruby,
                "last_stage": lr.last_stage or "st01",
                "completed_steps": ["START"],
                "remaining_steps": [],
                "actions": actions,
            }

        if steps is None:
            ue = api.player_units_equip(inven=False, team=False, deck=False)
            player = ue.get("player") or {}
            if player.get("availableName") is False and (lr.rsn or player.get("userName")):
                nick = str(lr.rsn or player.get("userName"))
                res_name = api.player_set_name(nick)
                actions.append({
                    "step": "SET_NAME",
                    "name": nick,
                    "availableName": res_name.get("availableName"),
                })

            if not tut_state.get("START"):
                win_out = api.stage_win(
                    "st01", tutorial_type="START", wait_sec=wait_sec,
                    rsn=lr.rsn, uid=lr.uid,
                )
                actions.append({"step": "START", "result": _summarize_stage_win(win_out)})

            ordered_keys = list(tutorial_confirms_for_account(
                getattr(lr, "level", 1) or 1,
                _stage_num_from_code(getattr(lr, "last_stage", "") or ""),
            ))

            # The confirm list is ~65 keys and each is its own GET. Done in a row
            # that was 15-18s of the tutorial, all of it latency, none of it work
            # that depends on the previous key. Run them concurrently.
            tries = max(12, int(getattr(api, "parallel_hint", 0) or 12))
            refused = 0

            def _confirm(key):
                t0 = time.monotonic()
                try:
                    api.tutorial_confirm(key)
                    return (key, None, time.monotonic() - t0)
                except ApiError as exc:
                    return (key, exc.code, time.monotonic() - t0)
                except Exception as exc:  # network errors are per-key, not fatal
                    return (key, str(exc)[:40], time.monotonic() - t0)

            if tries > 1:
                from concurrent.futures import ThreadPoolExecutor
                with ThreadPoolExecutor(max_workers=tries) as pool:
                    results = list(pool.map(_confirm, ordered_keys))
            else:
                results = [_confirm(k) for k in ordered_keys]

            for key, err, dt in results:
                if tut_state.get(key) is True:
                    continue
                if err is None:
                    actions.append({"step": key, "confirmed": True, "sec": round(dt, 2)})
                    refused = 0
                else:
                    actions.append({"step": key, "error": err, "sec": round(dt, 2)})
                    refused += 1
            if refused:
                actions.append({"step": "CONFIRMS_REFUSED", "count": refused})
        else:
            for step in steps:
                key = step.strip().upper()
                if not key:
                    continue
                if key == "START":
                    win_out = api.stage_win(
                        "st01", tutorial_type="START", wait_sec=wait_sec,
                        rsn=lr.rsn, uid=lr.uid,
                    )
                    actions.append({"step": key, "result": _summarize_stage_win(win_out)})
                elif key == "SET_NAME":
                    nick = str(lr.rsn or lr.uid[:8])
                    res_name = api.player_set_name(nick)
                    actions.append({
                        "step": "SET_NAME",
                        "name": nick,
                        "availableName": res_name.get("availableName"),
                    })
                elif key == "UNITS_SAVE":
                    actions.append({"step": key, "ok": bool(api.tutorial_units_save())})
                else:
                    actions.append({"step": key, "confirmed": api.tutorial_confirm(key)})

        after = api.login()
        after_tut = after.raw.get("tutorialStep") or {}
        return {
            "uid": after.uid,
            "level": after.level,
            "coin": after.coin,
            "ruby": after.ruby,
            "last_stage": after.last_stage,
            "completed_steps": sorted(k for k, v in after_tut.items() if v),
            "remaining_steps": sorted(k for k, v in after_tut.items() if not v),
            "actions": actions,
        }
    return _run(name, _inner, directory, proxy=proxy)


def finish_tutorial_skip(
    name: str,
    directory: str = store.DEFAULT_DIR,
    proxy: Optional[str] = None,
    parallel: int = 12,
    showcase_codes: Optional[Sequence[str]] = None,
    include_all: bool = False,
    natural_adb: bool = True,
) -> Dict[str, Any]:
    """Prepare a kept account cleanly like manual ADB rerolling.

    When ``natural_adb=True`` (default):
    - Does NOT fire bulk ``/tutorial/confirm/...`` API skip calls (leaving tutorial
      state and LV-10 Auto locks 100% genuine as if played manually on Android/ADB).
    - Confirms nickname cleanly, touches ``/attendance/cbu``, and places ONLY the
      pulled HIT hero(es) center-out on Team 1 when ``showcase_codes`` is provided.
    """
    _SLOT_ORDER = (2, 1, 3, 0, 4)

    def _inner(api: LgrgsApi) -> Dict[str, Any]:
        # Touch lobby attendance cleanly on kept accounts like real Android launch
        try:
            api.call("GET", "/attendance/cbu")
        except Exception:
            pass
        tut_res = confirm_tutorials_for_session(
            api, parallel=parallel, include_all=include_all, skip_confirms=bool(natural_adb),
        )
        nick_set = tut_res["nick_set"]
        nick = tut_res["nick"]
        confirmed = tut_res["confirmed"]
        attempted = tut_res["attempted"]

        # Place ONLY the pulled HIT heroes onto Team 1 (never auto-fill junk)
        showcase_placed: List[str] = []
        want_codes: List[str] = []
        for raw_c in (showcase_codes or ()):
            cs = str(raw_c or "").strip()
            if cs and cs.lower() not in {x.lower() for x in want_codes}:
                want_codes.append(cs)
            if len(want_codes) >= 5:
                break

        if want_codes:
            try:
                u_res = api.player_units_equip(inven=True, team=True, deck=True)
                owned: List[Dict[str, Any]] = list((u_res or {}).get("playerUnits") or [])
                tmap = ((u_res or {}).get("playerUnitTeamGroupMap") or {}).get("team1") or {}
                if isinstance(tmap, Mapping):
                    for tlist in tmap.values():
                        if isinstance(tlist, list):
                            owned.extend(tlist)
                # Deduplicate by invenId, preferring higher level
                by_inv: Dict[str, Dict[str, Any]] = {}
                for u in owned:
                    if not isinstance(u, Mapping):
                        continue
                    inv = str(u.get("invenId") or "").strip()
                    uc = str(u.get("unitCode") or u.get("code") or "").strip()
                    if not (inv and uc):
                        continue
                    lv = int(u.get("unitLevel") or u.get("level") or 0)
                    cur = by_inv.get(inv)
                    if cur is None or lv > int(cur["unitLevel"]):
                        by_inv[inv] = {"invenId": inv, "unitCode": uc, "unitLevel": lv}
                pool_u = sorted(by_inv.values(), key=lambda x: (-x["unitLevel"], x["invenId"]))
                used_inv = set()
                deck_slots: Dict[int, str] = {}
                for wc in want_codes:
                    wl = wc.lower()
                    hit = next((u for u in pool_u if u["invenId"] not in used_inv and u["unitCode"].lower() == wl), None)
                    if hit is None:
                        hit = next((u for u in pool_u if u["invenId"] not in used_inv and wl in u["unitCode"].lower()), None)
                    if hit is not None:
                        used_inv.add(hit["invenId"])
                        slot = _SLOT_ORDER[len(showcase_placed)]
                        deck_slots[slot] = hit["invenId"]
                        showcase_placed.append(hit["unitCode"])
                if deck_slots:
                    api.save_unit_team(deck_slots, team_type="team1", represental_team_no=1)
            except Exception:
                pass

        return {
            "nick_set": nick_set,
            "nick": nick,
            "confirmed": confirmed,
            "attempted": attempted,
            "showcase_placed": showcase_placed,
        }
    return _run(name, _inner, directory, proxy=proxy)


# ── PVP grind ────────────────────────────────────────────────────────────────
# Rainbow feather = specialFeather in /pvp/main. One feather per challenge.
# Ruby → feather path is through the exchange shop:
#   GET  /exchange/shop/list/{shopType}?shopSeq={seq}
#   POST /exchange/shop/purchase/{shopType}/{productSeq}?reqId={ts}
# The pvp shop type and seq differ per build; the flow probes the main shop
# categories and picks the row that costs ruby and grants specialFeather.

#: Candidate shop types the pvp feather lives under. First one that lists a
#: feather-granting row wins. Order is cheapest-first based on captures.
PVP_FEATHER_SHOP_TYPES = ("pvp", "feather", "mileage", "ruby")

#: Keys in a purchased-product row that count specialFeather yield.
_FEATHER_KEYS = ("specialFeather", "rainbowFeather", "feather", "amount")


DEFAULT_SCND_HEART_PACKS: Tuple[Dict[str, Any], ...] = (
    {"productId": "rg_spfeather_06", "productVersion": "v2", "productType": "SCND_HEART", "needRuby": 100, "freeRewardAmount": 60, "paidRewardAmount": 100, "productName": "160 special feather"},
    {"productId": "rg_spfeather_05", "productVersion": "v2", "productType": "SCND_HEART", "needRuby": 50, "freeRewardAmount": 25, "paidRewardAmount": 50, "productName": "75 special feather"},
    {"productId": "rg_spfeather_04", "productVersion": "v2", "productType": "SCND_HEART", "needRuby": 30, "freeRewardAmount": 12, "paidRewardAmount": 30, "productName": "42 special feather"},
    {"productId": "rg_spfeather_03", "productVersion": "v2", "productType": "SCND_HEART", "needRuby": 15, "freeRewardAmount": 5, "paidRewardAmount": 15, "productName": "20 special feather"},
    {"productId": "rg_spfeather_02", "productVersion": "v2", "productType": "SCND_HEART", "needRuby": 10, "freeRewardAmount": 2, "paidRewardAmount": 10, "productName": "12 special feather"},
    {"productId": "rg_spfeather_01", "productVersion": "v2", "productType": "SCND_HEART", "needRuby": 5, "freeRewardAmount": 0, "paidRewardAmount": 5, "productName": "5 special feather"},
)


def _extract_feather_count(pvp_or_home: Mapping[str, Any]) -> int:
    """Read Rainbow Feather (`secondaryHearts`) balance from /home, /pvp/main, or /coin/purchase."""
    if not isinstance(pvp_or_home, Mapping):
        return 0
    for key in ("afterSecondaryHeartBlaance", "afterSecondaryHeartBalance", "secondaryHearts"):
        sh = pvp_or_home.get(key)
        if isinstance(sh, int):
            return sh
        if isinstance(sh, Mapping) and sh.get("total") is not None:
            return int(sh["total"])
    player = pvp_or_home.get("player") or pvp_or_home.get("playerPvPInfo") or pvp_or_home.get("pvpInfo") or {}
    if isinstance(player, Mapping):
        sh = player.get("secondaryHearts")
        if isinstance(sh, int):
            return sh
        if isinstance(sh, Mapping) and sh.get("total") is not None:
            return int(sh["total"])
        for k in ("specialFeather", "rainbowFeather", "feather"):
            if isinstance(player.get(k), int):
                return int(player[k])
    for k in ("specialFeather", "rainbowFeather", "feather", "specialFeatherCount", "rainbowFeatherCount"):
        v = pvp_or_home.get(k)
        if isinstance(v, int):
            return v
        if isinstance(v, Mapping):
            for sub in ("amount", "total", "count"):
                if isinstance(v.get(sub), int):
                    return int(v[sub])
    return 0


def _sorted_scnd_heart_packs(rows: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    packs: List[Dict[str, Any]] = []
    for r in rows or ():
        if not isinstance(r, Mapping):
            continue
        pid = str(r.get("productId") or "").strip()
        cost = int(r.get("needRuby") or 0)
        grant = int(r.get("freeRewardAmount") or 0) + int(r.get("paidRewardAmount") or 0)
        if pid and cost > 0 and grant > 0:
            packs.append({
                "productId": pid,
                "productVersion": str(r.get("productVersion") or "v2"),
                "productType": str(r.get("productType") or "SCND_HEART"),
                "needRuby": cost,
                "grant": grant,
                "productName": str(r.get("productName") or pid),
            })
    if not packs:
        packs = _sorted_scnd_heart_packs(DEFAULT_SCND_HEART_PACKS)
    else:
        packs.sort(key=lambda p: (p["grant"] / p["needRuby"], p["needRuby"]), reverse=True)
    return packs


def pvp_grind_session(
    api: LgrgsApi,
    *,
    max_battles: int = 0,
    max_swaps: int = 0,
    stop_ruby: int = 0,
    team_fn=None,
    wait_sec: int = 0,
    stop_ev=None,
    on_log=None,
    on_progress=None,
    home_payload: Optional[Mapping[str, Any]] = None,
    custom_name: str = "",
    seq: int = 1,
    filename: str = "",
) -> Dict[str, Any]:
    """Exchange rubies -> Rainbow Feathers (`SCND_HEART` via `/coin/purchase`) then run
    PvP battles (`pick` -> `enter` -> `save`) until feathers & rubies are spent.

    ``max_battles=0`` and ``max_swaps=0`` mean unlimited (drain all rubies & feathers).
    """
    from ..client.battle_crypto import build_battle_log
    from ..client.api import StageEntry

    def _log(msg: str) -> None:
        if on_log is not None:
            on_log(msg)

    home = dict(home_payload) if isinstance(home_payload, Mapping) else dict(api.call("GET", "/home") or {})
    player = home.get("player") or {}
    uid = str(player.get("uid") or getattr(getattr(api, "login_result", None), "uid", "") or "").strip()
    rsn = str(player.get("rsn") or getattr(getattr(api, "login_result", None), "rsn", "") or "").strip()
    level = int(player.get("level") or getattr(getattr(api, "login_result", None), "level", 0) or 0)
    rb_obj = home.get("rubyBalance") or {}
    ruby = int(rb_obj.get("total") if isinstance(rb_obj, Mapping) and rb_obj.get("total") is not None else (getattr(getattr(api, "login_result", None), "ruby", 0) or 0))
    start_ruby = ruby
    feather = _extract_feather_count(home)

    if getattr(api, "login_result", None) is None and uid:
        import types as _t
        api.login_result = _t.SimpleNamespace(
            uid=uid, rsn=rsn, ruby=ruby, level=level,
            last_stage=str(player.get("lastStageCode") or ""),
            user_key=uid, mid=str(player.get("mid") or ""), raw=home,
        )

    if 0 < level < 30:
        raise RuntimeError(f"ต้อง LV 30+ ถึงจะลง PvP ได้ (ไอดีนี้ LV {level} — ยังไม่ตัดรูบี้)")

    applied_nick = ""
    if custom_name:
        applied_nick = apply_custom_nickname(
            api, custom_name, rsn=rsn, uid=uid, seq=seq, filename=filename, on_log=_log
        )

    # Ensure pvpteam slot 1 has units before entering PvP.
    try:
        ur = api.player_units_equip(inven=True, team=True, deck=True)
        pvp_deck = (((ur or {}).get("playerUnitTeamGroupMap") or {}).get("pvpteam") or {}).get("1")
        if not pvp_deck:
            owned = list((ur or {}).get("playerUnits") or [])
            t1 = (((ur or {}).get("playerUnitTeamGroupMap") or {}).get("team1") or {}).get("1")
            if isinstance(t1, list):
                owned.extend(t1)
            if team_fn is not None:
                deck_slots, _ = team_fn(owned)
            else:
                seen_uc = set()
                deck_slots = {}
                for u in owned:
                    uc = str(u.get("unitCode") or "").lower()
                    if not uc or uc in seen_uc or ("-leonard" in uc and uc.startswith("u0")):
                        continue
                    seen_uc.add(uc)
                    deck_slots[len(deck_slots)] = str(u["invenId"])
                    if len(deck_slots) >= 5:
                        break
            if deck_slots:
                api.save_unit_team(deck_slots, team_type="pvpteam", represental_team_no=1)
    except Exception:
        pass

    # Fetch live scndHeart pack list (fallback to captured table).
    packs = _sorted_scnd_heart_packs(DEFAULT_SCND_HEART_PACKS)
    try:
        rlist = api.ruby_list(ruby="false", coin="false", heart="false", scndHeart="true", version="v2", scndHeartModified="0")
        live_rows = ((rlist or {}).get("scndHeart") or {}).get("list") or []
        if live_rows:
            packs = _sorted_scnd_heart_packs(live_rows)
    except Exception:
        pass
    min_pack_cost = min(p["needRuby"] for p in packs)

    trophy_start = 0
    pvp_league_start = ""
    pvp_league = ""
    rank_pos = 0
    try:
        pm0 = api.pvp_main()
        if isinstance(pm0, Mapping):
            ppi = pm0.get("playerPvPInfo") or pm0.get("pvpInfo") or {}
            if isinstance(ppi, Mapping):
                trophy_start = int(ppi.get("trophy") or 0)
                pvp_league_start = str(ppi.get("pvpLeaguePhase") or "").strip()
                pvp_league = pvp_league_start
            my_rk = ((pm0.get("league") or {}).get("myRanking") or {}) if isinstance(pm0.get("league"), Mapping) else {}
            if isinstance(my_rk, Mapping) and my_rk.get("rank") is not None:
                rank_pos = int(my_rk["rank"])
            f_pm = _extract_feather_count(pm0)
            if f_pm > feather:
                feather = f_pm
    except Exception:
        pass
    trophy_now = trophy_start
    feather_start = feather

    swaps: List[Dict[str, Any]] = []
    battles: List[Dict[str, Any]] = []
    pack_desc = ", ".join(f"{p['productId']}({p['needRuby']}rb→{p['grant']})" for p in packs[:3])
    notes: List[str] = [f"packs: {pack_desc}"]
    swaps_done = 0
    ran = 0
    wins = 0
    losses = 0
    buy_stopped_permanently = False
    stop_at = max(0, int(stop_ruby or 0))
    cap_swaps = max(0, int(max_swaps or 0))
    cap_battles = max(0, int(max_battles or 0))

    def _emit_progress() -> None:
        if on_progress is not None:
            on_progress({
                "rsn": rsn, "level": level,
                "ruby_start": start_ruby, "ruby_end": ruby,
                "trophy_start": trophy_start, "trophy_end": trophy_now,
                "pvp_league_start": pvp_league_start, "pvp_league": pvp_league,
                "rank_pos": rank_pos,
                "feather_start": feather_start, "feather_end": feather,
                "swaps_done": swaps_done,
                "battles_run": ran, "battles_won": wins, "battles_failed": losses,
            })

    def _refresh_pvp_rank() -> None:
        nonlocal trophy_now, pvp_league, pvp_league_start, rank_pos, feather
        try:
            pm_r = api.pvp_main()
            if isinstance(pm_r, Mapping):
                ppi = pm_r.get("playerPvPInfo") or pm_r.get("pvpInfo") or {}
                if isinstance(ppi, Mapping):
                    if ppi.get("trophy") is not None:
                        trophy_now = int(ppi["trophy"])
                    ph = str(ppi.get("pvpLeaguePhase") or "").strip()
                    if ph:
                        pvp_league = ph
                        if not pvp_league_start:
                            pvp_league_start = ph
                my_rk = ((pm_r.get("league") or {}).get("myRanking") or {}) if isinstance(pm_r.get("league"), Mapping) else {}
                if isinstance(my_rk, Mapping) and my_rk.get("rank") is not None:
                    rank_pos = int(my_rk["rank"])
                if isinstance((pm_r.get("player") or {}).get("secondaryHearts"), Mapping):
                    feather = _extract_feather_count(pm_r)
        except Exception:
            pass

    _emit_progress()
    _log(f"⚔️ เริ่ม PvP · LV {level} · รูบี้={ruby} · ขนนกรุ้ง={feather} · ถ้วย={trophy_start}")

    import random
    abusing_streak = 0
    force_pick_again = False
    prev_sim_dur = 0

    for _cycle in range(200):
        if stop_ev is not None and stop_ev.is_set():
            break

        # Phase 1: Exchange Rubies -> Rainbow Feathers (`SCND_HEART`)
        buy_blocked_now = False
        while not buy_stopped_permanently and (cap_swaps == 0 or swaps_done < cap_swaps) and (ruby - stop_at) >= min_pack_cost:
            if stop_ev is not None and stop_ev.is_set():
                break
            avail = ruby - stop_at
            pick = next((p for p in packs if p["needRuby"] <= avail), None)
            if pick is None:
                break
            try:
                pres = api.call("POST", "/coin/purchase", json_body={
                    "productId": pick["productId"],
                    "productVersion": pick["productVersion"],
                    "productType": pick["productType"],
                })
                swaps_done += 1
                swaps.append({"ok": True, "productId": pick["productId"], "ruby_before": ruby, "cost": pick["needRuby"], "grant": pick["grant"]})
                rb_after = (pres or {}).get("afterRubyUsedBalance") if isinstance(pres, Mapping) else None
                if isinstance(rb_after, Mapping) and rb_after.get("total") is not None:
                    ruby = int(rb_after["total"])
                else:
                    ruby -= pick["needRuby"]
                sh_after = _extract_feather_count(pres) if isinstance(pres, Mapping) else 0
                feather = sh_after if sh_after > 0 else (feather + pick["grant"])
                if getattr(api, "login_result", None) is not None:
                    api.login_result.ruby = ruby
                _log(f"🪽 แลก {pick['productId']} (-{pick['needRuby']} Rb → +{pick['grant']} ขน) · ขน={feather} · รูบี้={ruby}")
                _emit_progress()
            except ApiError as exc:
                swaps.append({"ok": False, "productId": pick["productId"], "code": exc.code, "extras": exc.payload.get("extras")})
                notes.append(f"purchase {pick['productId']} err={exc.code}")
                buy_blocked_now = True
                break

        # Phase 2: Battle PvP until Rainbow Feathers reach 0 (or battle cap reached)
        ran_this_cycle = 0
        while feather > 0 and (cap_battles == 0 or ran < cap_battles):
            if stop_ev is not None and stop_ev.is_set():
                break
            try:
                opp = api.pvp_pick_opponent(pick_again=force_pick_again)
                force_pick_again = False
            except ApiError as exc:
                battles.append({"ok": False, "step": "pick", "code": exc.code})
                notes.append(f"pick err={exc.code}")
                break
            if not isinstance(opp, Mapping):
                battles.append({"ok": False, "step": "pick", "err": "non-dict"})
                break
            info = opp.get("playerPvPOpponentInfo") or {}
            ou = str((info.get("opponentUid") if isinstance(info, Mapping) else "") or opp.get("opponentUid") or "").strip()
            bt = str((info.get("pvpBattleType") if isinstance(info, Mapping) else "") or opp.get("pvpBattleType") or "NORMAL").strip() or "NORMAL"
            if not ou:
                battles.append({"ok": False, "step": "pick", "err": "no opponentUid"})
                break

            try:
                ent_raw = api.call("POST", f"/pvp/battle/enter/{bt}", json_body={
                    "opponentUid": ou, "pvpBattleType": bt, "itemCodes": [], "teamType": "pvpteam",
                })
            except ApiError as exc:
                ec = str(exc.code)
                if ec == "113016":
                    raise RuntimeError(f"ต้อง LV 30+ ถึงจะลง PvP ได้ (113016)")
                if ec in ("102101", "102102", "102003", "100501"):
                    feather = 0
                    break
                losses += 1
                battles.append({"ok": False, "step": "enter", "code": exc.code, "opponent": ou})
                notes.append(f"enter err={exc.code}")
                break

            saw_enter_feather = isinstance(ent_raw, Mapping) and isinstance((ent_raw.get("player") or {}).get("secondaryHearts"), Mapping)
            f_ent = _extract_feather_count(ent_raw if isinstance(ent_raw, Mapping) else {})
            if saw_enter_feather:
                feather = f_ent
            opp_hp = int(((ent_raw.get("opponentBattleInfo") or {}).get("machine") or {}).get("hp") or ent_raw.get("enemyTowerHp") or 300000)

            # Wire playerBattleInfo.machine and playerBattleInfo.playerUnitTeams so tower stats + unit levels match the account
            patched_ent = dict(ent_raw) if isinstance(ent_raw, Mapping) else {}
            pbi = patched_ent.get("playerBattleInfo") or {}
            if isinstance(pbi, Mapping):
                if pbi.get("machine") and not patched_ent.get("machine"):
                    patched_ent["machine"] = pbi["machine"]
                pbi_teams = pbi.get("playerUnitTeams")
                if isinstance(pbi_teams, Mapping):
                    merged_teams = dict(pbi_teams)
                    if not merged_teams.get("pvpteam"):
                        merged_teams["pvpteam"] = merged_teams.get("1") or next(
                            (v for v in merged_teams.values() if isinstance(v, list) and v), []
                        )
                    patched_ent["playerUnitTeams"] = merged_teams

            base_dur = max(18, int(wait_sec or 0))
            sim_dur = (base_dur if int(wait_sec or 0) >= 18 else random.randint(18, 28))
            if abusing_streak > 0:
                sim_dur = max(sim_dur + abusing_streak * 8, prev_sim_dur + 8)
            prev_sim_dur = sim_dur
            ent = StageEntry.from_payload(patched_ent, bt)
            blog = build_battle_log(
                ou, ent.battle_sn, ent,
                rsn=rsn, uid=uid, win=True, duration_sec=sim_dur,
                team_type="pvpteam", enemy_tower_hp=opp_hp,
                battle_mode=2,
            )
            blog["opponentUid"] = ou
            blog["dun"] = str(random.randint(8, 16))
            blog["dtn"] = str(random.randint(4, 10))
            blog["utm"] = f"{sim_dur * random.uniform(1.6, 2.4):.2f}"
            blog["etm"] = f"{sim_dur * random.uniform(1.1, 1.8):.2f}"
            try:
                sres = api.call("POST", f"/pvp/battle/save/{ent.battle_sn}/{bt}", json_body=blog)
                ran += 1
                ran_this_cycle += 1
                br = (sres.get("battleResult") if isinstance(sres, Mapping) else None) or {}
                is_abusing = bool(isinstance(br, Mapping) and br.get("isSuspectAbusing"))
                if is_abusing:
                    losses += 1
                    abusing_streak += 1
                    force_pick_again = True
                    battles.append({"ok": False, "battle_sn": ent.battle_sn, "opponent": ou, "suspect_abusing": True})
                    notes.append(f"suspect_abusing dur={sim_dur}")
                    _log(f"⚠️ PvP #{ran} ถูกเซิร์ฟตีกลับ (isSuspectAbusing · pt={sim_dur}s) — ปรับเวลาแล้วสุ่มคู่ใหม่")
                else:
                    wins += 1
                    abusing_streak = 0
                    force_pick_again = False
                    battles.append({"ok": True, "battle_sn": ent.battle_sn, "opponent": ou})

                if isinstance(sres, Mapping):
                    br_map = br if isinstance(br, Mapping) else {}
                    ppi = sres.get("playerPvPInfo") or {}
                    tr = br_map.get("trophy") if br_map.get("trophy") is not None else (
                        ppi.get("trophy") if isinstance(ppi, Mapping) else sres.get("trophy")
                    )
                    if tr is not None:
                        trophy_now = int(tr)
                    ph = str(
                        br_map.get("pvpLeaguePhase")
                        or (ppi.get("pvpLeaguePhase") if isinstance(ppi, Mapping) else "")
                        or ""
                    ).strip()
                    if ph:
                        pvp_league = ph
                        if not pvp_league_start:
                            pvp_league_start = ph
                    arp = br_map.get("afterRewardPlayer")
                    if isinstance(arp, Mapping) and isinstance(arp.get("secondaryHearts"), Mapping):
                        feather = _extract_feather_count({"player": arp})
                    elif isinstance((sres.get("player") or {}).get("secondaryHearts"), Mapping):
                        feather = _extract_feather_count(sres)
                    elif not saw_enter_feather and not is_abusing:
                        feather = max(0, feather - 1)
                elif not saw_enter_feather:
                    feather = max(0, feather - 1)
                if ran == 1 or ran % 3 == 0 or feather == 0:
                    _refresh_pvp_rank()
                if is_abusing and abusing_streak >= 3:
                    notes.append("stopped after 3 suspect_abusing flags")
                    break
                if not is_abusing and (ran == 1 or ran % 5 == 0 or feather == 0):
                    rk_txt = f" [{pvp_league} #{rank_pos}]" if pvp_league else ""
                    _log(f"⚔️ PvP #{ran} ✔ vs {ou[:8]} · ถ้วย={trophy_now}{rk_txt} · ขนเหลือ={feather}")
                _emit_progress()
            except ApiError as exc:
                losses += 1
                battles.append({"ok": False, "step": "save", "code": exc.code, "battle_sn": ent.battle_sn, "opponent": ou})
                notes.append(f"save err={exc.code}")
                if str(exc.code) in ("400", "500"):
                    break

        if abusing_streak >= 3:
            break
        if buy_blocked_now and ran_this_cycle == 0:
            buy_stopped_permanently = True

        done_feathers = (feather <= 0) or (cap_battles > 0 and ran >= cap_battles)
        done_rubies = ((ruby - stop_at) < min_pack_cost) or (cap_swaps > 0 and swaps_done >= cap_swaps) or buy_stopped_permanently
        if done_feathers and done_rubies:
            break
        if feather > 0 and ran_this_cycle == 0:
            # Battling got stuck (e.g. opponent error); don't spin infinitely
            break

    # Final read of /pvp/main + /home
    _refresh_pvp_rank()
    try:
        h_end = api.call("GET", "/home")
        if isinstance(h_end, Mapping):
            rb_end = (h_end.get("rubyBalance") or {}).get("total")
            if rb_end is not None:
                ruby = int(rb_end)
            sh_end = _extract_feather_count(h_end)
            if isinstance((h_end.get("player") or {}).get("secondaryHearts"), Mapping):
                feather = sh_end
    except Exception:
        pass
    _emit_progress()

    return {
        "rsn": rsn,
        "nickname": applied_nick,
        "level": level,
        "trophy_start": trophy_start,
        "trophy_end": trophy_now,
        "pvp_league_start": pvp_league_start,
        "pvp_league": pvp_league,
        "rank_pos": rank_pos,
        "ruby_start": start_ruby,
        "ruby_end": ruby,
        "feather_start": feather_start,
        "feather_end": feather,
        "swaps_done": swaps_done,
        "swaps": swaps,
        "battles_run": ran,
        "battles_won": wins,
        "battles_failed": losses,
        "battles": battles,
        "notes": notes,
    }


def pvp_grind(
    name: str,
    max_battles: int = 0,
    max_swaps: int = 0,
    stop_ruby: int = 0,
    shop_type: str = "",
    shop_seq: Any = "",
    directory: str = store.DEFAULT_DIR,
    proxy: Optional[str] = None,
) -> Dict[str, Any]:
    """Spend rubies on Rainbow Feathers (`SCND_HEART`) then run PvP until feathers & rubies run out."""
    def _inner(api: LgrgsApi) -> Dict[str, Any]:
        if getattr(api, "login_result", None) is None:
            api.login()
        out = pvp_grind_session(
            api,
            max_battles=max_battles,
            max_swaps=max_swaps,
            stop_ruby=stop_ruby,
        )
        out["account"] = name
        return out

    return _run(name, _inner, directory, proxy=proxy)


__all__ = [
    "ApiError", "open_session", "login", "import_from_capture",
    "refresh_from_capture", "create_guest_account", "export_xml",
    "export_cocos_prefs", "load_proxy_pool", "sync_webshare_proxies",
    "batch_create_guests", "status", "gacha_overview", "target_catalog",
    "check_account", "gacha_pull_and_check", "giftbox",
    "claim_giftbox", "stage_info", "battle_setup", "stage_clear",
    "run_tutorial", "finish_tutorial_skip", "confirm_tutorials_for_session",
    "tutorial_confirms_for_account", "sevendays", "grind_to_level",
    "trigger_first_login", "pvp_grind",
]
