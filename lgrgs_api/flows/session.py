# -*- coding: utf-8 -*-
"""Persisted game sessions.

A session is just the cookie jar plus the identity fields from ``/login``. The
game API authenticates on the ``LF_AC`` cookie alone, so a saved jar is enough
to resume an account without the emulator, without the LINE SDK and without any
signing step.

Files live in ``lgrgs_api/accounts/<name>.json`` and are written atomically with
owner-only permissions on POSIX.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

if "__compiled__" in globals() or getattr(sys, "frozen", False):
    DEFAULT_DIR = os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), "bin", "accounts")
else:
    DEFAULT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "accounts")

#: Cookies the game API actually needs. `cc`/`guestCookie` are kept because the
#: client sends them and the server may rotate `LF_AC` from them.
KEEP_COOKIES = ("LF_AC", "cc", "guestCookie", "udid")


@dataclass
class Account:
    name: str
    cookies: Dict[str, str] = field(default_factory=dict)
    user_key: str = ""
    mid: str = ""
    rsn: str = ""
    user_type: str = ""
    level: int = 0
    last_stage: str = ""
    guild_name: str = ""
    token: str = ""
    saved_at: str = ""
    #: The Trident `refreshUserToken`. Exchanging it for a fresh `userToken`
    #: yields a new `cc`, which is what keeps a session alive - the server
    #: rotates `cc` on every login, so a stored one goes stale.
    refresh_user_token: str = ""
    #: The device id the account was created with. The auth host keys accounts
    #: on it, so it must be reused when refreshing.
    device_id: str = ""

    @property
    def has_session(self) -> bool:
        """Whether this account carries a usable credential.

        ``cc`` alone authenticates every game endpoint - a controlled test
        showed ``cc`` -> 200 and ``LF_AC`` alone -> 401 - so either cookie
        makes the account usable.
        """
        return bool(self.cookies.get("LF_AC") or self.cookies.get("cc"))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "cookies": self.cookies,
            "user_key": self.user_key,
            "mid": self.mid,
            "rsn": self.rsn,
            "user_type": self.user_type,
            "level": self.level,
            "last_stage": self.last_stage,
            "guild_name": self.guild_name,
            "token": self.token,
            "saved_at": self.saved_at,
            "refresh_user_token": self.refresh_user_token,
            "device_id": self.device_id,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Account":
        known = {f for f in cls.__dataclass_fields__ if f != "cookies"}
        kwargs = {k: v for k, v in data.items() if k in known}
        kwargs["cookies"] = dict(data.get("cookies") or {})
        return cls(**kwargs)


def _path(directory: str, name: str) -> str:
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in name)
    return os.path.join(directory, f"{safe}.json")


def save(account: Account, directory: str = DEFAULT_DIR) -> str:
    """Write the account atomically so a crash cannot truncate a live session."""
    os.makedirs(directory, exist_ok=True)
    path = _path(directory, account.name)
    fd, tmp = tempfile.mkstemp(dir=directory, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(account.to_dict(), fh, ensure_ascii=False, indent=2)
        if os.name == "posix":
            os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return path


def load(name: str, directory: str = DEFAULT_DIR) -> Optional[Account]:
    path = _path(directory, name)
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            return None
        return Account.from_dict(data)
    except (OSError, ValueError, TypeError):
        return None


def list_accounts(directory: str = DEFAULT_DIR) -> List[Account]:
    if not os.path.isdir(directory):
        return []
    out: List[Account] = []
    for entry in sorted(os.listdir(directory)):
        if entry.endswith(".json") and not entry.startswith("_"):
            acc = load(entry[:-5], directory)
            if acc is not None:
                out.append(acc)
    return out


def from_login(name: str, api, result) -> Account:
    """Build an :class:`Account` from a live :class:`LgrgsApi` + login result."""
    import datetime

    cookies = {k: v for k, v in api.dump_cookies().items() if k in KEEP_COOKIES}
    return Account(
        name=name,
        cookies=cookies,
        user_key=result.user_key,
        mid=result.mid,
        rsn=result.rsn,
        user_type=result.user_type,
        level=result.level,
        last_stage=result.last_stage,
        guild_name=result.guild_name,
        token=result.token,
        saved_at=datetime.datetime.now().isoformat(timespec="seconds"),
    )
