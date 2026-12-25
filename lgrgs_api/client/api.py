# -*- coding: utf-8 -*-
"""HTTP client for the LINE Rangers game API.

Everything in this file was derived from a real capture of the shipping Android
client (see ``lgrgs_api/README.md`` and ``lgrgs_api/_captures/``), not guessed:

* base host is ``rangers-api.line-apps.com`` and every path is versioned,
  ``/v12.4/<path>``
* authentication is a **cookie**, not a header and not a signature. The game
  sends ``LF_AC`` (plus ``udid``/``cc``/``guestCookie`` on login) and the server
  accepts the session from ``LF_AC`` alone. No HMAC, no body encryption.
* **write** requests additionally carry ``uid: <login token>``. Reads do not
  need it; writes fail with a bare 500 without it.
* every request carries ``x-linegame-timestamp`` in milliseconds, plus
  ``timeid`` and ``uqstamp`` (a microsecond stamp) on the real client.
* responses are plain JSON; failures look like
  ``{"errorCode": 429, "extras": {...}, "version": "12.4.0"}``
* the server rate-limits aggressively - two calls less than ~100 ms apart get
  ``errorCode 429`` - so calls are throttled by default.

The Trident layer on ``game-api.line.me`` is *not* used here. It signs requests
with ``X-Linegame-Authorization: ts=..., si=<hmac>`` and speaks msgpack, but it
only issues the token that becomes ``LF_AC``; once a session cookie exists the
game API never touches it again.
"""
from __future__ import annotations

import json
import ssl
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Mapping, Optional, Sequence, Union

import requests

try:
    import certifi as _certifi
    _SHARED_SSL_CTX = ssl.create_default_context(cafile=_certifi.where())
except Exception:
    _SHARED_SSL_CTX = ssl.create_default_context()


class SharedSSLAdapter(requests.adapters.HTTPAdapter):
    """HTTPAdapter that reuses a single pre-loaded SSLContext across sessions.

    By default, requests/urllib3 calls ``load_verify_locations(cacert.pem)`` on
    every fresh session (~350ms of pure C CPU per call on Windows), which pegs
    even a 64-thread CPU to 100% under 1,000+ workers. Pre-loading the CA store
    once preserves full CERT_REQUIRED + hostname verification with ~0ms CPU.
    """

    def init_poolmanager(self, *args, **kwargs):
        kwargs["ssl_context"] = _SHARED_SSL_CTX
        return super().init_poolmanager(*args, **kwargs)

    def proxy_manager_for(self, proxy, **proxy_kwargs):
        proxy_kwargs["ssl_context"] = _SHARED_SSL_CTX
        return super().proxy_manager_for(proxy, **proxy_kwargs)

    def cert_verify(self, conn, url, verify, cert):
        if url.lower().startswith("https") and verify is True:
            conn.cert_reqs = "CERT_REQUIRED"
            conn.ca_certs = None
            conn.ca_cert_dir = None
            return
        return super().cert_verify(conn, url, verify, cert)

from .battle_crypto import build_battle_log

PROD = "https://rangers-api.line-apps.com"
API_VERSION = "v12.4"
APP_VERSION = "LGRGS/12.4.4;android/12"
USER_AGENT = "LGRGS/12.4.4 (Linux; U; Android 12; en-US; SM-S9260 Build/V417IR)"

DEFAULT_HEADERS = {
    "app-version": APP_VERSION,
    "uselgc": "true",
    "nation-code": "TH",
    "accept-language": "en",
    "user-agent": USER_AGENT,
    "x-linegame-mcc": "000",
    "x-linegame-mnc": "00",
    "accept": "*/*",
    "content-type": "application/json; charset=utf-8;",
}

#: Minimum spacing between requests. The server answers 429 below ~100 ms.
MIN_INTERVAL = 0.005

#: ``resource-timestamp`` from the captured client - the asset build stamp.
#: The server compares it against the client build; a stale value is rejected.
DEFAULT_RESOURCE_TIMESTAMP = 1796190534000


class ApiError(RuntimeError):
    """A structured error returned by the game API."""

    def __init__(self, code: Any, payload: Mapping[str, Any], path: str):
        self.code = code
        self.payload = dict(payload)
        self.path = path
        super().__init__(f"{path}: errorCode={code} extras={payload.get('extras')}")

    @property
    def is_rate_limited(self) -> bool:
        return self.code == 429


@dataclass
class LoginResult:
    """The subset of ``/login`` that a bot actually needs."""

    user_key: str
    mid: str
    rsn: str
    user_type: str
    level: int
    ruby: int
    coin: int
    token: str
    guild_name: str = ""
    last_stage: str = ""
    raw: Dict[str, Any] = field(default_factory=dict)

    @property
    def uid(self) -> str:
        """The account id that the ``uid`` request header carries.

        Note this is **not** :attr:`token`. ``/login`` returns both an ``id``
        (the 32-hex account uid, e.g. ``ryt176cpkj8dszgjctfsac0q5mz1a4o``) and
        a ``token`` (a different, base64-looking value). The captured client
        sends the **id** in the ``uid`` header on writes; sending the ``token``
        there answers ``errorCode 401``.
        """
        return self.user_key

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> "LoginResult":
        ts = payload.get("tutorialStep")
        slim_raw = {"tutorialStep": ts} if ts is not None else {}
        return cls(
            user_key=str(payload.get("id", "")),
            mid=str(payload.get("mid", "")),
            rsn=str(payload.get("rsn", "")),
            user_type=str(payload.get("userType", "")),
            level=int(payload.get("level") or 0),
            ruby=int((payload.get("ruby") or {}).get("total") or 0),
            coin=int((payload.get("coin") or {}).get("total") or 0),
            token=str(payload.get("token", "")),
            guild_name=str(payload.get("guildName", "")),
            last_stage=str(payload.get("lastStageCode", "")),
            raw=slim_raw,
        )


@dataclass
class GachaPull:
    """The result of one confirmed gacha pull."""

    group_id: str
    gacha_id: str
    gacha_index: int
    reserve_seq: int
    units: list = field(default_factory=list)
    used_tickets: int = 0
    used_rubies: int = 0
    raw: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any], group_id: str = "",
                     gacha_id: str = "", gacha_index: int = 0) -> "GachaPull":
        units: list = []
        for result in payload.get("gachaResults") or []:
            for reward in result.get("rewards") or []:
                unit = reward.get("rewardUnit") or {}
                equip = reward.get("rewardEquip") or reward.get("rewardPlayerEquip") or {}
                if unit:
                    units.append({
                        "type": "UNIT",
                        "code": unit.get("unitCode"),
                        "name": unit.get("unitName"),
                        "grade": unit.get("grade"),
                        "level": unit.get("unitLevel"),
                        "inven_id": unit.get("invenId"),
                        "rewarded": reward.get("rewarded"),
                    })
                elif equip:
                    units.append({
                        "type": "EQUIP",
                        "code": equip.get("equipCode"),
                        "name": equip.get("equipName"),
                        "grade": equip.get("grade"),
                        "level": equip.get("equipLevel"),
                        "inven_id": equip.get("invenId"),
                        "rewarded": reward.get("rewarded"),
                    })
        return cls(
            group_id=group_id,
            gacha_id=gacha_id,
            gacha_index=gacha_index,
            reserve_seq=int(payload.get("reserveSeq") or 0),
            units=units,
            used_tickets=int(payload.get("usedTickets") or 0),
            used_rubies=int(payload.get("usedRubies") or 0),
            raw={},
        )


@dataclass
class StageEntry:
    """The battle setup returned by ``POST /stage/enter/{stageCode}``.

    The response carries the enemy machine, the tower HP pool, the energy /
    charge tables and the player's upgrade levels. ``battle_sn`` is the id the
    client quotes back in ``/stage/save/{battleSn}/{stageCode}`` and
    ``/stage/resend/{battleSn}/{stageCode}``.
    """

    stage_code: str
    battle_sn: int
    enemy_tower_hp: int
    is_enterable: bool
    machine: Dict[str, Any] = field(default_factory=dict)
    need_energy: list = field(default_factory=list)
    charge_speed: list = field(default_factory=list)
    acquire_energy: list = field(default_factory=list)
    max_energy: list = field(default_factory=list)
    battle_game_item: list = field(default_factory=list)
    player_upgrade_stat: Dict[str, Any] = field(default_factory=dict)
    player_upgrade_level_status: Dict[str, Any] = field(default_factory=dict)
    teams: Dict[str, Any] = field(default_factory=dict)
    raw: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any],
                     stage_code: str = "") -> "StageEntry":
        return cls(
            stage_code=stage_code or str(payload.get("lastStageCode") or ""),
            battle_sn=int(payload.get("battleSn") or 0),
            enemy_tower_hp=int(payload.get("enemyTowerHp") or 0),
            is_enterable=bool(payload.get("isEnterable")),
            machine=dict(payload.get("machine") or {}),
            need_energy=list(payload.get("needEnergy") or []),
            charge_speed=list(payload.get("chargeSpeed") or []),
            acquire_energy=list(payload.get("acquireEnergy") or []),
            max_energy=list(payload.get("maxEnergy") or []),
            battle_game_item=list(payload.get("battleGameItem") or []),
            player_upgrade_stat=dict(payload.get("playerUpgradeStat") or {}),
            player_upgrade_level_status=dict(
                payload.get("playerUpgradeLevelStatus") or {}),
            teams=dict(payload.get("playerUnitTeams") or {}),
            raw=dict(payload),
        )


class LgrgsApi:
    """Cookie-authenticated client for one account."""

    def __init__(self, base_url: str = PROD, headers: Optional[Mapping[str, str]] = None,
                 timeout: float = 30.0, retries: int = 3,
                 min_interval: float = MIN_INTERVAL,
                 resource_timestamp: int = 0,
                 proxy: Optional[str] = None):
        self.base_url = base_url.rstrip("/")
        self.session = requests.Session()
        _adapter = SharedSSLAdapter(pool_connections=2, pool_maxsize=4)
        self.session.mount("https://", _adapter)
        self.session.mount("http://", _adapter)
        if proxy:
            self.session.trust_env = False
            self.session.proxies = {"http": proxy, "https": proxy}
        self.session.headers.update(DEFAULT_HEADERS)
        if headers:
            self.session.headers.update(dict(headers))
        self.timeout = timeout
        self.retries = retries
        self.min_interval = min_interval
        self._last_call = 0.0
        self._cookie_lock = threading.Lock()
        self.login_result: Optional[LoginResult] = None
        #: Client build stamp the game sends as ``resource-timestamp``. It is
        #: derived from the installed app version, so it is stable per install.
        #: Using a stale stamp fails writes with HTTP 513; default to current
        #: epoch ms (floored at DEFAULT_RESOURCE_TIMESTAMP) and advance whenever
        #: the server reports a newer timestamp.
        self._explicit_resource_timestamp = bool(resource_timestamp)
        self.resource_timestamp = (
            int(resource_timestamp)
            if resource_timestamp
            else max(DEFAULT_RESOURCE_TIMESTAMP, int(time.time() * 1000))
        )

    # ── session state ────────────────────────────────────────────────────────
    def load_cookies(self, cookies: Mapping[str, str]) -> None:
        """Seed the jar with a saved session.

        The domain is written as ``.line-apps.com`` (leading dot) because that
        is how the server's own ``Set-Cookie`` scopes the cookie - see
        :meth:`_collapse_cookies` for why that matters.
        """
        with self._cookie_lock:
            for name, value in cookies.items():
                self.session.cookies.set(name, value, domain=".line-apps.com", path="/")
            self._collapse_cookies_locked(force=True)

    def _collapse_cookies(self, force: bool = False) -> None:
        """Keep exactly one cookie per name, newest wins.

        The server rotates ``LF_AC`` on every login and returns it as
        ``Set-Cookie`` scoped to ``.line-apps.com``. If the jar also holds an
        older ``LF_AC`` scoped to ``line-apps.com`` (which is what
        :meth:`load_cookies` used to write), ``requests`` sends **both** on the
        wire and the server reads the stale one, answering ``errorCode 401``.

        Collapsing the jar after every response keeps a single value per name,
        so the rotated cookie is the one that goes out.
        """
        with self._cookie_lock:
            self._collapse_cookies_locked(force=force)

    def _collapse_cookies_locked(self, force: bool = False) -> None:
        cookies_list = list(self.session.cookies)
        best: Dict[str, str] = {}
        needs_rebuild = force
        for cookie in cookies_list:
            if cookie.name in best or cookie.domain != ".line-apps.com":
                needs_rebuild = True
            best[cookie.name] = cookie.value
        if not needs_rebuild:
            return
        self.session.cookies.clear()
        for name, value in best.items():
            self.session.cookies.set(name, value, domain=".line-apps.com", path="/")

    def dump_cookies(self) -> Dict[str, str]:
        with self._cookie_lock:
            return {c.name: c.value for c in self.session.cookies}

    def _write_headers(self) -> Dict[str, str]:
        """Headers a mutating request needs on top of the defaults.

        The captured client sends ``uid`` (the **account id** from ``/login``,
        *not* the ``token`` field) on every write, plus ``resource-timestamp``
        and ``resource-resolution`` which pin the client build. The server
        answers a bare 500 when ``uid`` is missing and ``errorCode 401`` when
        the wrong value is sent there.
        """
        headers = {
            "x-linegame-timestamp": str(int(time.time() * 1000)),
            "timeid": str(int(time.time() * 1000)),
            "uqstamp": f"{int(time.time() * 1_000_000)}",
            "resource-timestamp": str(self.resource_timestamp),
            "resource-resolution": "hd",
        }
        if self.login_result and self.login_result.uid:
            headers["uid"] = self.login_result.uid
        return headers

    # ── transport ────────────────────────────────────────────────────────────
    def _throttle(self) -> None:
        wait = self.min_interval - (time.monotonic() - self._last_call)
        if wait > 0:
            time.sleep(wait)

    def _url(self, path: str) -> str:
        if path.startswith("http"):
            return path
        if not path.startswith("/"):
            path = "/" + path
        # Already versioned (`/v12.4/login`) or a non-versioned helper path.
        if path.startswith(f"/{API_VERSION}/") or path.startswith("/v"):
            return self.base_url + path
        return f"{self.base_url}/{API_VERSION}{path}"

    def request(self, method: str, path: str, *, params: Optional[dict] = None,
                json_body: Any = None, data: Any = None,
                headers: Optional[Mapping[str, str]] = None) -> requests.Response:
        url = self._url(path)
        last_exc: Optional[Exception] = None
        for attempt in range(self.retries + 1):
            self._throttle()
            merged: Dict[str, str] = {}
            if method.upper() in ("POST", "PUT", "PATCH", "DELETE"):
                merged.update(self._write_headers())
            merged["x-linegame-timestamp"] = str(int(time.time() * 1000))
            if headers:
                merged.update(headers)
            try:
                resp = self.session.request(
                    method.upper(), url, params=params, json=json_body, data=data,
                    headers=merged, timeout=self.timeout,
                    proxies=self.session.proxies or None,
                )
            except requests.RequestException as exc:
                last_exc = exc
                if attempt < self.retries:
                    time.sleep(1.0 + attempt)
                    continue
                raise RuntimeError(f"{method} {url} failed: {exc}") from exc
            finally:
                self._last_call = time.monotonic()

            # The server rotates LF_AC on login; collapse the jar when cookies
            # changed so the new value is the one that goes out next without
            # clearing the jar needlessly during concurrent reads.
            if resp.headers.get("set-cookie"):
                self._collapse_cookies(force=True)
            else:
                self._collapse_cookies(force=False)

            # Track the server's clock so resource-timestamp stays ahead of
            # asset patches.
            server_ts = _response_timestamp(resp)
            if not self._explicit_resource_timestamp and server_ts > self.resource_timestamp:
                self.resource_timestamp = server_ts

            # HTTP 513 means resource-timestamp is older than the live resource
            # build. Advance to the server timestamp and retry immediately.
            if resp.status_code == 513 or _error_code(resp) == 513:
                self.resource_timestamp = max(
                    self.resource_timestamp, server_ts, int(time.time() * 1000)
                )
                if attempt < self.retries:
                    continue
                return resp

            # Retry the transient cases: 5xx and the API's own 429 envelope.
            if resp.status_code >= 500 or (resp.status_code == 400 and _error_code(resp) == 429):
                if attempt < self.retries:
                    time.sleep(1.0 + attempt * 1.5)
                    continue
            return resp
        raise RuntimeError(f"{method} {url} failed: {last_exc}")

    def get(self, path: str, **kwargs) -> requests.Response:
        return self.request("GET", path, **kwargs)

    def post(self, path: str, **kwargs) -> requests.Response:
        return self.request("POST", path, **kwargs)

    def call(self, method: str, path: str, **kwargs) -> Dict[str, Any]:
        """Perform a call and unwrap ``{"result": ...}`` or raise :class:`ApiError`."""
        resp = self.request(method, path, **kwargs)
        try:
            payload = resp.json()
        except ValueError as exc:
            raise ApiError(resp.status_code, {"body": resp.text[:400]}, path) from exc
        if isinstance(payload, dict) and "errorCode" in payload:
            raise ApiError(payload.get("errorCode"), payload, path)
        if resp.status_code >= 400:
            raise ApiError(resp.status_code, payload if isinstance(payload, dict) else {}, path)
        return payload.get("result", payload) if isinstance(payload, dict) else payload

    # ── session ──────────────────────────────────────────────────────────────
    def login(self) -> LoginResult:
        """`GET /login` - the account snapshot and a fresh session token.

        The server rotates ``LF_AC`` on every login, so persist the cookies
        that come back (see ``lgrgs_api/flows/session.py``).
        """
        result = self.call("GET", "/login")
        self.login_result = LoginResult.from_payload(result)
        return self.login_result

    def push_register(self, device_token: str, language: str = "en") -> Dict[str, Any]:
        return self.call("POST", "/push/register", json_body={
            "deviceType": "ANDROID", "language": language, "deviceToken": device_token,
        })

    # ── reads ────────────────────────────────────────────────────────────────
    # Each of these returned 200 with real data for a guest account.

    def gacha_info(self) -> Dict[str, Any]:
        """Every gacha group, with per-index cost and currency."""
        return self.call("GET", "/gacha/info")

    def giftbox_list(self) -> Dict[str, Any]:
        return self.call("GET", "/giftbox/list")

    def giftbox_receive(self, box_type: str, gift_sn: Union[int, str]) -> Dict[str, Any]:
        """`POST /giftbox/{boxType}/receive/{giftSn}` - claim one item."""
        box = _validate_box_type(box_type)
        return self.call("POST", f"/giftbox/{box}/receive/{gift_sn}", json_body=None)

    def giftbox_receive_all(self, box_type: str = "gift") -> Dict[str, Any]:
        """`POST /giftbox/{boxType}/receive/all` - claim all items in a box."""
        box = _validate_box_type(box_type)
        return self.call("POST", f"/giftbox/{box}/receive/all", json_body={})

    def giftbox_ad_receive(self, ad_id: Union[int, str], index: int) -> Dict[str, Any]:
        """`POST /giftbox/ad/receive/{adId}/{index}` - claim ad reward."""
        return self.call("POST", f"/giftbox/ad/receive/{ad_id}/{index}", data="null\n")

    def popup_reward(self, popup_code: Union[int, str]) -> Dict[str, Any]:
        """`POST /popup/reward/{code}` - fire the server-side popup reward hook.

        Each login-popup (FTLE, daily login, maintenance completion, bug
        compensation, surprise bonus, ...) has its own numeric ``sourceCode``.
        Posting to this endpoint tells the server the player "closed" that
        popup, which is the same action the game client performs to drop the
        reward into the giftbox for actual claiming.
        """
        return self.call("POST", f"/popup/reward/{int(popup_code)}", json_body={})

    def sevendays_list(self) -> Dict[str, Any]:
        """`GET /mission/sevendays/list` - 7-day quest progress and rewards."""
        return self.call("GET", "/mission/sevendays/list")

    def sevendays_claim_attendance(self, day: int, index: int) -> Dict[str, Any]:
        """`POST /mission/sevendays/receive/reward/{day}/attendance/{index}`."""
        return self.call(
            "POST",
            f"/mission/sevendays/receive/reward/{int(day)}/attendance/{int(index)}",
            json_body=None,
        )

    def sevendays_claim_daily(self, day: int, mission_day: int,
                              mission_type: str, mission_sn: Union[int, str]) -> Dict[str, Any]:
        """`POST /mission/sevendays/receive/reward/{day}/daily/{missionDay}/{missionType}/{missionSn}`."""
        return self.call(
            "POST",
            f"/mission/sevendays/receive/reward/{int(day)}/daily/"
            f"{int(mission_day)}/{mission_type}/{mission_sn}",
            json_body=None,
        )

    def sevendays_claim_final(self, day: int) -> Dict[str, Any]:
        """`POST /mission/sevendays/receive/reward/{day}/final`."""
        return self.call(
            "POST",
            f"/mission/sevendays/receive/reward/{int(day)}/final",
            json_body=None,
        )

    def sevendays_claim_all(self) -> Dict[str, Any]:
        """`POST /mission/sevendays/receive/all` - bulk claim every available reward."""
        return self.call("POST", "/mission/sevendays/receive/all", json_body={})

    def mission_list(self) -> Dict[str, Any]:
        """`GET /mission/list/new/` - daily/weekly/special mission tabs (trailing slash required)."""
        return self.call("GET", "/mission/list/new/")

    def mission_receive(self, mission_no: Union[int, str]) -> Dict[str, Any]:
        """`POST /mission/receive/reward/{missionNo}` - claim one mission's reward."""
        return self.call("POST", f"/mission/receive/reward/{mission_no}", json_body=None)

    def stage_main(self) -> Dict[str, Any]:
        return self.call("GET", "/stage/main")

    def stage_last(self) -> Dict[str, Any]:
        """Last played stage plus today's cleared hard/extreme stages."""
        return self.call("GET", "/stage/last")

    def stage_entry(self, stage_code: str) -> Dict[str, Any]:
        """`GET /stage/entry/{code}` - one stage's teams, enemies and rewards."""
        return self.call("GET", f"/stage/entry/{stage_code}")

    def player_item(self, **flags) -> Dict[str, Any]:
        """`GET /player/item` - inventory.

        The real client always sends every flag; the server uses them to decide
        which item categories to include in the (large) response.
        """
        query = {
            "pGacha": "true", "clsGacha": "true", "etGacha": "true",
            "battleAuto": "false", "battleManual": "false",
            "exp": "false", "evolve": "true", "equip": "true",
        }
        query.update({k: _flag(v) for k, v in flags.items()})
        return self.call("GET", "/player/item", params=query)

    def player_units_equip(self, inven: bool = True, team: bool = True,
                            deck: bool = True) -> Dict[str, Any]:
        return self.call("GET", "/player/units/equip", params={
            "inven": _flag(inven), "team": _flag(team), "deck": _flag(deck),
        })

    def save_unit_team(
        self,
        deck_slots: Mapping[int, Union[int, str]],
        team_type: str = "team1",
        represental_team_no: int = 1,
        allow_empty: bool = False,
    ) -> Dict[str, Any]:
        """`POST /player/units/save/{teamType}` - update team slots (0..4) and representative team.

        The shipping client sends ``{"deck1": {"2": "<invenId>", ...}, "representalTeamNo": 1}``
        (note the server-side spelling ``representalTeamNo``). Sparse slot dicts
        are accepted (e.g. putting a single showcase unit in center slot ``"2"``).
        """
        deck_key = f"deck{int(represental_team_no)}"
        deck_map = {
            str(int(slot)): str(inven_id)
            for slot, inven_id in deck_slots.items()
            if inven_id is not None and str(inven_id).strip()
        }
        if not deck_map and not allow_empty:
            raise ValueError("deck_slots must contain at least one unit")
        body = {
            deck_key: deck_map,
            "representalTeamNo": int(represental_team_no),
        }
        return self.call("POST", f"/player/units/save/{team_type}", json_body=body)

    def player_set_name(self, nickname: str) -> Dict[str, Any]:
        """`POST /player/name` - confirm/set nickname (raw text body) to flip ``availableName``."""
        raw = str(nickname).strip()
        if not raw:
            raise ValueError("nickname must not be empty")
        return self.call("POST", "/player/name", data=raw.encode("utf-8"))

    def nation(self) -> Dict[str, Any]:
        return self.call("GET", "/exapi/nation.nhn")

    def ruby_list(self, **params) -> Dict[str, Any]:
        """`GET /ruby/list/all` - currencies. The client sends v1 and v2."""
        query = {
            "ruby": "true", "coin": "true", "heart": "true", "scndHeart": "true",
            "version": "v1", "marketLocale": "TH",
        }
        query.update({k: v for k, v in params.items()})
        return self.call("GET", "/ruby/list/all", params=query)

    # ── writes (bodies captured from the shipping client) ────────────────────

    def gacha_inquiry(self, group_id: str, gacha_index: int = 1) -> Dict[str, Any]:
        """`GET /gacha/group/inquiry/{groupId}/{index}` - pull admission."""
        return self.call("GET", f"/gacha/group/inquiry/{group_id}/{gacha_index}")

    def gacha_reserve(self, gacha_id: str, group_id: str, gacha_index: int = 1,
                      use_discount: bool = False, use_ticket: bool = True) -> Dict[str, Any]:
        """`POST /gacha/group/reserve` - step 1 of a pull.

        Reserves the pull and returns the ``reserveSeq`` that ``confirm`` needs.
        """
        body = {
            "gachaId": gacha_id,
            "gachaIndex": gacha_index,
            "groupId": group_id,
            "useDiscount": use_discount,
            "useTicket": use_ticket,
        }
        return self.call("POST", "/gacha/group/reserve", json_body=body)

    def gacha_confirm(self, reserve_seq: int, gacha_id: str, group_id: str,
                      gacha_index: int = 1, use_discount: bool = False,
                      use_ticket: bool = True) -> GachaPull:
        """`POST /gacha/group/confirm` - step 2 of a pull.

        Returns the pulled units. ``reserve_seq`` comes from
        :meth:`gacha_reserve`; the server rejects the confirm without it.
        """
        body = {
            "gachaId": gacha_id,
            "gachaIndex": gacha_index,
            "groupId": group_id,
            "reserveSeq": reserve_seq,
            "useDiscount": use_discount,
            "useTicket": use_ticket,
        }
        result = self.call("POST", "/gacha/group/confirm", json_body=body)
        return GachaPull.from_payload(result, group_id, gacha_id, gacha_index)

    def gacha_pull(self, gacha_id: str, group_id: str, gacha_index: int = 1,
                   use_discount: bool = False, use_ticket: bool = True) -> GachaPull:
        """reserve + confirm in one call - the full pull."""
        reserved = self.gacha_reserve(gacha_id, group_id, gacha_index,
                                       use_discount, use_ticket)
        return self.gacha_confirm(int(reserved.get("reserveSeq") or 0),
                                   gacha_id, group_id, gacha_index,
                                   use_discount, use_ticket)

    def ad_gift_begin(self) -> Dict[str, Any]:
        """`POST /ad/gift/begin` - claim the free ad gift.

        The captured client sends an **empty body** and the server answers with
        a ``seqNo`` plus ``status: reserved``. The reward is credited by the
        following ``/ad/gift/end``.
        """
        return self.call("POST", "/ad/gift/begin", json_body=None)

    def ad_gift_end(self, seq_no: int, **extra) -> Dict[str, Any]:
        """`POST /ad/gift/end` - finish the ad-gift claim."""
        body = {"seqNo": seq_no}
        body.update(extra)
        return self.call("POST", "/ad/gift/end", json_body=body)

    def gacha_ad_play(self, body: Mapping[str, Any]) -> Dict[str, Any]:
        """`POST /gacha/group/adPlay` - free ad pull; answers errorCode 118000."""
        return self.call("POST", "/gacha/group/adPlay", json_body=dict(body))

    # ── stage / battle ───────────────────────────────────────────────────────
    # The URL table below is lifted verbatim out of ``libgame.so`` (see
    # ``lgrgs_api/_artifacts/strings_libgame.txt``), which is why the shapes
    # are exact rather than guessed:
    #
    #   ste = /stage/enter/%s          sts = /stage/save/%s/%s
    #   str = /stage/resend/%s/%s
    #
    # ``enter`` hands back a ``battleSn``; ``save`` submits the finished battle
    # and ``resend`` re-fetches a battle that is still in flight.

    def stage_enter(self, stage_code: str, team_type: str = "team1",
                    friend_uid: str = "", guild_member_uid: str = "",
                    mercenary_uid: str = "",
                    item_codes: Optional[list] = None) -> StageEntry:
        """`POST /stage/enter/{stageCode}` - start a battle.

        The captured body is exactly::

            {"friendUid":"","guildMemberUid":"","itemCodes":[],
             "mercenaryUid":"","stageCode":"st150","teamType":"team1"}

        The server answers with the enemy machine, the tower HP pool, the
        energy tables and the ``battleSn`` that identifies this battle.
        """
        body = _stage_enter_body(
            stage_code, team_type=team_type, friend_uid=friend_uid,
            guild_member_uid=guild_member_uid, mercenary_uid=mercenary_uid,
            item_codes=item_codes,
        )
        result = self.call("POST", f"/stage/enter/{stage_code}", json_body=body)
        return StageEntry.from_payload(result, stage_code)

    def stage_save(self, battle_sn: int, stage_code: str,
                   body: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
        """`POST /stage/save/{battleSn}/{stageCode}` - submit a finished battle."""
        payload = dict(body or {})
        return self.call("POST", f"/stage/save/{battle_sn}/{stage_code}",
                          json_body=payload)

    def tutorial_confirm(self, tutorial_type: str) -> Any:
        """`GET /tutorial/confirm/{tutorialType}` - mark a tutorial step complete."""
        return self.call("GET", f"/tutorial/confirm/{tutorial_type}")

    def tutorial_units_save(self) -> Dict[str, Any]:
        """`GET /tutorial/player/units/save` - claim starter unit unlock step."""
        return self.call("GET", "/tutorial/player/units/save")

    def tutorial_units_reinforce(
        self,
        inven_id: Union[int, str],
        material_inven_ids: Sequence[Union[int, str]],
        tutorial_type: str = "UPGRADE",
    ) -> Dict[str, Any]:
        """`POST /tutorial/player/units/reinforce` - reinforce a unit in tutorial."""
        params = {"tutorialType": tutorial_type} if tutorial_type else None
        body = {
            "invenId": str(inven_id),
            "materialInvenIds": [str(mid) for mid in material_inven_ids],
        }
        return self.call("POST", "/tutorial/player/units/reinforce",
                         params=params, json_body=body)

    def tutorial_gacha_play(
        self,
        group_id: str,
        gacha_index: int = 1,
        tutorial_type: str = "GACHA",
        amount: int = 1,
        use_ticket: bool = False,
    ) -> Any:
        """`POST /tutorial/gachagroup/play` - execute a tutorial gacha pull."""
        params = {"tutorialType": tutorial_type} if tutorial_type else None
        body = {
            "gachaGroupId": group_id,
            "gachaIndex": gacha_index,
            "amount": amount,
            "useTicket": use_ticket,
        }
        return self.call("POST", "/tutorial/gachagroup/play",
                         params=params, json_body=body)

    def tutorial_equip_get(self, body: Optional[Mapping[str, Any]] = None,
                           tutorial_type: str = "") -> Dict[str, Any]:
        """`POST /tutorial/player/equip/get` - tutorial equipment grant."""
        params = {"tutorialType": tutorial_type} if tutorial_type else None
        return self.call("POST", "/tutorial/player/equip/get",
                         params=params, json_body=dict(body or {}))

    def tutorial_equip_reinforce(self, body: Optional[Mapping[str, Any]] = None,
                                 tutorial_type: str = "") -> Dict[str, Any]:
        """`POST /tutorial/player/equip/reinforce` - tutorial equipment reinforce."""
        params = {"tutorialType": tutorial_type} if tutorial_type else None
        return self.call("POST", "/tutorial/player/equip/reinforce",
                         params=params, json_body=dict(body or {}))

    def tutorial_stage_enter(
        self,
        stage_code: str,
        tutorial_type: str = "START",
        team_type: str = "team1",
        friend_uid: str = "",
        guild_member_uid: str = "",
        mercenary_uid: str = "",
        item_codes: Optional[list] = None,
    ) -> StageEntry:
        """`POST /tutorial/stage/enter/{stageCode}?tutorialType=...`."""
        body = _stage_enter_body(
            stage_code, team_type=team_type, friend_uid=friend_uid,
            guild_member_uid=guild_member_uid, mercenary_uid=mercenary_uid,
            item_codes=item_codes,
        )
        result = self.call(
            "POST", f"/tutorial/stage/enter/{stage_code}",
            params={"tutorialType": tutorial_type} if tutorial_type else None,
            json_body=body,
        )
        return StageEntry.from_payload(result, stage_code)

    def tutorial_stage_save(
        self,
        battle_sn: int,
        stage_code: str,
        tutorial_type: str = "START",
        body: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        """`POST /tutorial/stage/save/{battleSn}/{stageCode}?tutorialType=...`."""
        return self.call(
            "POST", f"/tutorial/stage/save/{battle_sn}/{stage_code}",
            params={"tutorialType": tutorial_type} if tutorial_type else None,
            json_body=dict(body or {}),
        )

    def stage_win(
        self,
        stage_code: str,
        *,
        team_type: str = "team1",
        wait_sec: int = 3,
        tutorial_type: str = "",
        rsn: str = "",
        uid: str = "",
        symmetric: bool = False,
        friend_uid: str = "",
        guild_member_uid: str = "",
        mercenary_uid: str = "",
        item_codes: Optional[list] = None,
    ) -> Dict[str, Any]:
        """Enter a stage, wait ``wait_sec`` real seconds, and submit an encrypted win."""
        if not rsn or (symmetric and not uid):
            lr = self.login_result or self.login()
            rsn = rsn or lr.rsn
            uid = uid or lr.uid

        if tutorial_type:
            entry = self.tutorial_stage_enter(
                stage_code, tutorial_type=tutorial_type, team_type=team_type,
                friend_uid=friend_uid, guild_member_uid=guild_member_uid,
                mercenary_uid=mercenary_uid, item_codes=item_codes,
            )
        else:
            entry = self.stage_enter(
                stage_code, team_type=team_type,
                friend_uid=friend_uid, guild_member_uid=guild_member_uid,
                mercenary_uid=mercenary_uid, item_codes=item_codes,
            )

        dur = max(0, int(wait_sec))
        if dur > 0:
            time.sleep(dur)
        battle_log = build_battle_log(
            stage_code, entry.battle_sn, entry,
            rsn=rsn, uid=uid, win=True, duration_sec=dur,
            team_type=team_type, symmetric=symmetric, friend_uid=friend_uid,
        )
        if tutorial_type:
            save_resp = self.tutorial_stage_save(
                entry.battle_sn, stage_code, tutorial_type=tutorial_type, body=battle_log,
            )
        else:
            save_resp = self.stage_save(entry.battle_sn, stage_code, battle_log)
        return {
            "stage_code": stage_code,
            "battle_sn": entry.battle_sn,
            "enemy_tower_hp": entry.enemy_tower_hp,
            "wait_sec": dur,
            "save": save_resp,
        }

    # ── pvp ──────────────────────────────────────────────────────────────────
    # String table in libgame.so (strings_libgame.txt):
    #   /pvp/main
    #   /pvp/battle/guardianlist
    #   /pvp/flag/list
    #   /pvp/change/flag
    #   /pvp/battle/pick/opponent?pickAgain=false|true
    #   /pvp/battle/pick/revenge/%s?recordUniqueId=%s
    #   /pvp/battle/pick/friend/%s
    #   /pvp/battle/challenge/%s/%s
    #   /pvp/battle/cancel/%s/%s
    # Rainbow feather = `specialFeather` in /pvp/main. Each challenge costs 1.

    def pvp_main(self) -> Dict[str, Any]:
        return self.call("GET", "/pvp/main")

    def pvp_pick_opponent(self, pick_again: bool = False) -> Dict[str, Any]:
        flag = "true" if pick_again else "false"
        return self.call("POST", f"/pvp/battle/pick/opponent?pickAgain={flag}",
                         json_body={})

    def pvp_challenge(self, battle_sn: Any, opponent_uid: str,
                      body: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
        """`POST /pvp/battle/challenge/{battleSn}/{opponentUid}` - submit a win."""
        return self.call("POST", f"/pvp/battle/challenge/{battle_sn}/{opponent_uid}",
                         json_body=dict(body or {}))

    def pvp_cancel(self, battle_sn: Any, opponent_uid: str) -> Dict[str, Any]:
        return self.call("POST", f"/pvp/battle/cancel/{battle_sn}/{opponent_uid}",
                         json_body=None)

    # ── exchange shop (rainbow-feather purchase) ─────────────────────────────
    # /exchange/shop/list/%s?shopSeq=%s&exchangeModified=%s
    # /exchange/shop/purchase/%s/%d?reqId=%ld

    def exchange_shop_list(self, shop_type: str,
                           shop_seq: Any = "", modified: Any = 0) -> Dict[str, Any]:
        return self.call("GET", f"/exchange/shop/list/{shop_type}",
                         params={"shopSeq": str(shop_seq), "exchangeModified": str(modified)})

    def exchange_shop_purchase(self, shop_type: str, product_seq: Any,
                               body: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
        req_id = int(time.time() * 1000)
        return self.call("POST",
                         f"/exchange/shop/purchase/{shop_type}/{product_seq}",
                         params={"reqId": str(req_id)},
                         json_body=dict(body or {}))

    def stage_resend(self, battle_sn: int, stage_code: str) -> Dict[str, Any]:
        """`GET /stage/resend/{battleSn}/{stageCode}` - re-fetch a live battle.

        Used when the client loses the connection mid-battle and needs the
        server's current view of the encounter.
        """
        return self.call("GET", f"/stage/resend/{battle_sn}/{stage_code}")

    def stage_retry(self, battle_sn: int, stage_code: str,
                    attempt: int = 0) -> Dict[str, Any]:
        """`POST /stage/retry/{battleSn}/{stageCode}/{attempt}` - retry a battle."""
        return self.call("POST", f"/stage/retry/{battle_sn}/{stage_code}/{attempt}",
                         json_body=None)

    def battle_replay(self, uid: str, battle_type: str, battle_sn: int) -> Dict[str, Any]:
        """`GET /battle/replay/?uid=&battleType=&battleSn=` - a recorded battle."""
        return self.call("GET", "/battle/replay/", params={
            "uid": uid, "battleType": battle_type, "battleSn": battle_sn,
        })

    def probe(self, method: str, path: str, body: Any = None) -> Dict[str, Any]:
        """Call a path and return a dict describing the outcome, never raising.

        Used to map the remaining endpoints without guessing in code:

            {"ok": True, "result": ...}      handler ran
            {"ok": False, "code": 400, ...}  no such path (server echoes the path)
            {"ok": False, "code": 405, ...}  path exists, wrong method
        """
        try:
            return {"ok": True, "result": self.call(method, path, json_body=body)}
        except ApiError as exc:
            return {"ok": False, "code": exc.code, "payload": exc.payload}


def _validate_box_type(box_type: str) -> str:
    box = str(box_type).strip().lower()
    if box not in ("gift", "friendship"):
        raise ValueError(f"box_type must be 'gift' or 'friendship', got {box_type!r}")
    return box


def _stage_enter_body(
    stage_code: str,
    *,
    team_type: str = "team1",
    friend_uid: str = "",
    guild_member_uid: str = "",
    mercenary_uid: str = "",
    item_codes: Optional[list] = None,
) -> Dict[str, Any]:
    return {
        "friendUid": friend_uid,
        "guildMemberUid": guild_member_uid,
        "itemCodes": list(item_codes or []),
        "mercenaryUid": mercenary_uid,
        "stageCode": stage_code,
        "teamType": team_type,
    }


def _flag(value: Any) -> str:
    """Render a query flag the way the game client does."""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _error_code(resp: requests.Response) -> Optional[int]:
    """Read `errorCode` out of a 400 response without consuming the body twice."""
    try:
        return int(resp.json().get("errorCode"))
    except Exception:
        return None


def _response_timestamp(resp: requests.Response) -> int:
    """Extract the server's epoch-ms timestamp from response headers or JSON body."""
    hdr = resp.headers.get("timestamp") if getattr(resp, "headers", None) else None
    if hdr:
        try:
            val = int(hdr)
            if val > 0:
                return val
        except (TypeError, ValueError):
            pass
    try:
        data = resp.json()
        if isinstance(data, Mapping) and data.get("timestamp"):
            val = int(data["timestamp"])
            if val > 0:
                return val
    except Exception:
        pass
    return 0


def dump(payload: Any) -> str:
    """Compact helper for REPL use."""
    return json.dumps(payload, ensure_ascii=False, indent=2)
