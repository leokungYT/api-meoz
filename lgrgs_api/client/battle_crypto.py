# -*- coding: utf-8 -*-
"""Battle payload encryption recovered from ``libgame.so``.

The shipping ARM64 client encrypts ``win_e`` (and related save fields such as
``as_e``, ``es_e``, ``eb_e``, ``tb_e``, ``et_e``) before submitting
``/stage/save`` or ``/tutorial/stage/save``.

Algorithm (exact match to ``libgame.so`` offsets ``0x183c648..0x183d374``):

1. Seed a custom signed-32-bit MT19937 PRNG with ``seed = int(battle_sn) % 0x7fffffff``:
   * ``mt[0] = s32(seed)``
   * ``mt[i] = s32(0x6c078965 * (prev ^ (prev >> 30)) + 0x6c078965)``
     (note the custom ``+ 0x6c078965`` instead of ``+ i``, and signed
     arithmetic right shift ``prev >> 30``).
   * Twist and tempering also use signed 32-bit arithmetic right shifts.
2. Key derivation from ``uid`` (the player's ``user_key`` / ``id``):
   * Advance the PRNG ``n = seed % 624`` times (if ``n >= 1``) and let
     ``mask = abs(last_s32)`` (or ``0`` if ``n <= 0``).
   * For each byte ``b`` in ``uid.encode("utf-8")``, draw ``r = abs(next_s32())``
     and compute ``((mask & r) ^ b) & 0xff``.
   * Truncate or right-zero-pad the derived bytes to 16 bytes (AES-128 key).
3. Encrypt the UTF-8 plaintext using AES-128-CBC with PKCS#7 padding and a
   random 16-byte IV, prepend the IV to the ciphertext, and Base64-encode.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import zlib
from typing import Any, Dict, Mapping, Optional, Sequence, Union

from Crypto.Cipher import AES
from Crypto.Util.Padding import pad, unpad

_N = 624
_M = 397
_MATRIX_A = -0x66F74F21  # signed int32 representation of 0x9908b0df
_MULT = 0x6C078965
_TEMPER_B = -0x62D3A980  # signed int32 of 0x9d2c5680
_TEMPER_C = -0x103A0000  # signed int32 of 0xefc60000


def _s32(x: int) -> int:
    x &= 0xFFFFFFFF
    return x - 0x100000000 if (x & 0x80000000) else x


def _c_mod(a: int, m: int) -> int:
    """C/C++ signed remainder ``a % m`` (sign follows dividend ``a``)."""
    r = abs(int(a)) % m
    return -r if int(a) < 0 else r


class BattleCipher:
    """Stateful custom MT19937 + AES-128-CBC encryptor matching ``libgame.so``."""

    def __init__(self, seed: Union[int, str] = 0) -> None:
        self.seed_val: int = 0
        self.mt = [0] * _N
        self.mti: int = 0
        if seed:
            self.seed(seed)

    def seed(self, seed: Union[int, str]) -> None:
        """Initialize the MT19937 state from ``battleSn``."""
        s = _s32(_c_mod(int(seed), 0x7FFFFFFF))
        self.seed_val = s
        self.mti = 0
        self.mt[0] = s
        prev = s
        for i in range(1, _N):
            x = prev ^ (prev >> 30)  # arithmetic shift on signed int32
            prev = _s32(_MULT * x + _MULT)
            self.mt[i] = prev

    def next_int32(self) -> int:
        """Return the next signed 32-bit PRNG output."""
        if self.mti == 0:
            self._twist()
        y = self.mt[self.mti]
        self.mti = (self.mti + 1) % _N

        y = _s32(y ^ (y >> 11))
        y = _s32(y ^ ((y << 7) & _TEMPER_B))
        y = _s32(y ^ ((y << 15) & _TEMPER_C))
        y = _s32(y ^ (y >> 18))
        return y

    def _twist(self) -> None:
        mt = self.mt
        for i in range(_N):
            y = _s32((mt[i] & -0x80000000) | (mt[(i + 1) % _N] & 0x7FFFFFFF))
            mag = _MATRIX_A if (y & 1) else 0
            mt[i] = _s32(mt[(i + _M) % _N] ^ (y >> 1) ^ mag)

    def derive_key(self, uid: str) -> bytes:
        """Derive the 16-byte AES-128 key from ``uid``."""
        if not uid:
            raise ValueError("uid must not be empty")
        n = _c_mod(self.seed_val, _N)
        mask = 0
        if n >= 1:
            last = 0
            for _ in range(n):
                last = self.next_int32()
            mask = abs(last)

        raw = bytearray()
        for b in uid.encode("utf-8"):
            r = abs(self.next_int32())
            raw.append(((mask & r) ^ b) & 0xFF)

        if len(raw) >= 16:
            return bytes(raw[:16])
        return bytes(raw) + b"\x00" * (16 - len(raw))

    def encrypt(self, plaintext: str, uid: str, *, iv: bytes | None = None) -> str:
        """Encrypt ``plaintext`` with derived key -> Base64(IV || AES-128-CBC)."""
        if not plaintext or not uid:
            return ""
        key = self.derive_key(uid)
        iv_bytes = os.urandom(16) if iv is None else bytes(iv)
        if len(iv_bytes) != 16:
            raise ValueError(f"IV must be 16 bytes, got {len(iv_bytes)}")
        ct = AES.new(key, AES.MODE_CBC, iv_bytes).encrypt(
            pad(plaintext.encode("utf-8"), AES.block_size)
        )
        return base64.b64encode(iv_bytes + ct).decode("ascii")


def encrypt_battle_value(
    plaintext: str,
    uid: str,
    battle_sn: Union[int, str],
    *,
    iv: bytes | None = None,
) -> str:
    """One-shot encryptor for ``win_e`` and single-field encrypted values."""
    cipher = BattleCipher(battle_sn)
    return cipher.encrypt(plaintext, uid, iv=iv)


def decrypt_battle_value(
    b64_payload: str,
    uid: str,
    battle_sn: Union[int, str],
) -> str:
    """Inverse of :func:`encrypt_battle_value` (useful for verification/debugging)."""
    raw = base64.b64decode(b64_payload)
    if len(raw) < 32 or (len(raw) - 16) % 16 != 0:
        raise ValueError(f"invalid encrypted payload length: {len(raw)}")
    iv_bytes, ct = raw[:16], raw[16:]
    key = BattleCipher(battle_sn).derive_key(uid)
    pt = unpad(AES.new(key, AES.MODE_CBC, iv_bytes).decrypt(ct), AES.block_size)
    return pt.decode("utf-8")


def rsa_encrypt_value(
    plaintext: str,
    modulus: Union[int, str],
    exponent: Union[int, str],
    *,
    strip_last_char: bool = True,
) -> str:
    """Encrypt a battle field with ``RSA_NO_PADDING`` matching ``libgame.so`` ``0x1933de0``.

    The native client right-pads UTF-8 plaintext with ASCII spaces (``0x20``)
    to ``RSA_size`` (64 bytes for the server's 512-bit ``rsaKeyBase``), applies
    raw modular exponentiation, Base64-encodes, and slices ``len - 1`` chars
    (87 chars) to match ``0x1933fec``.
    """
    n = int(modulus)
    e = int(exponent)
    mod_len = (n.bit_length() + 7) // 8
    if mod_len <= 0:
        raise ValueError("invalid RSA modulus")
    raw = plaintext.encode("utf-8")
    if len(raw) > mod_len:
        raise ValueError(f"plaintext length {len(raw)} exceeds RSA block size {mod_len}")
    padded = raw + b" " * (mod_len - len(raw))
    ct_bytes = pow(int.from_bytes(padded, "big"), e, n).to_bytes(mod_len, "big")
    b64 = base64.b64encode(ct_bytes).decode("ascii")
    return b64[:-1] if strip_last_char and b64 else b64


def _md5_16_upper(value: str) -> str:
    return hashlib.md5(value.encode("utf-8")).hexdigest()[:16].upper()


def compute_icu(
    rsn: str,
    battle_sn: Union[int, str],
    modulus: Union[int, str],
    *,
    iv: bytes | None = None,
) -> str:
    """Compute the ``icu`` anti-abuse checksum matching ``libgame.so`` ``0xb89cb4``."""
    if not rsn:
        raise ValueError("rsn must not be empty")
    key = _md5_16_upper(
        _md5_16_upper(rsn) + _md5_16_upper(str(battle_sn))
    ).encode("ascii")
    pt = _md5_16_upper(str(modulus)).encode("ascii")
    iv_bytes = os.urandom(16) if iv is None else bytes(iv)
    if len(iv_bytes) != 16:
        raise ValueError(f"IV must be 16 bytes, got {len(iv_bytes)}")
    ct = AES.new(key, AES.MODE_CBC, iv_bytes).encrypt(pad(pt, AES.block_size))
    return base64.b64encode(iv_bytes + ct).decode("ascii")


def encode_bt(slots: Optional[Sequence[str]] = None) -> str:
    """Encode the zlib-compressed 16-slot ``bt`` bitmask array."""
    row = list(slots) if slots is not None else ["0" * 26] * 16
    raw = (json.dumps(row, separators=(",", ":")) + "\n").encode("utf-8")
    return base64.b64encode(zlib.compress(raw)).decode("ascii")


def _extract_unit_levels(entry_raw: Mapping[str, Any], team_type: str) -> list[int]:
    teams = entry_raw.get("playerUnitTeams") or {}
    slots = teams.get(team_type)
    if isinstance(slots, list) and slots:
        levels = [int(u.get("unitLevel") or 1) for u in slots if isinstance(u, Mapping)]
        if levels:
            return levels
    return [1]


def build_battle_log(
    stage_code: str,
    battle_sn: Union[int, str],
    entry: Any,
    *,
    rsn: str = "",
    uid: str = "",
    win: bool = True,
    duration_sec: int = 3,
    team_type: str = "team1",
    battle_mode: int = 0,
    enemy_tower_hp: Optional[int] = None,
    unit_levels: Optional[Sequence[int]] = None,
    symmetric: bool = False,
    friend_uid: str = "",
) -> Dict[str, Any]:
    """Build a server-accepted ``/stage/save`` or ``/tutorial/stage/save`` payload.

    Live servers currently use ``rsaKeyBase`` (``RSA_NO_PADDING``) + ``icu``
    anti-abuse checksum; pass ``symmetric=True`` to encrypt fields with
    :func:`encrypt_battle_value` (``USE_SYMMETRIC_ENCRYPT`` mode).
    """
    raw: Mapping[str, Any] = entry.raw if hasattr(entry, "raw") else dict(entry or {})
    ethp = int(
        enemy_tower_hp
        if enemy_tower_hp is not None
        else (raw.get("enemyTowerHp") or 1000)
    )
    machine = raw.get("machine") or {}
    machine_code = str(machine.get("machineCode") or "twr01")
    t_atk = int(machine.get("attack") or 600)
    t_hp = int(machine.get("hp") or 15000)
    uls = list(unit_levels) if unit_levels is not None else _extract_unit_levels(raw, team_type)

    dur = max(1, int(duration_sec))
    t_mid_val = 0.62 if dur <= 1 else max(0.50, dur * 0.64)
    t_mid = f"{t_mid_val:.2f}"
    t_end = f"{dur:.2f}"
    events = (
        [
            {"cen": 0, "en": 0, "et": "TOWER_DMG_HP", "t": t_mid, "v": f"{ethp}/{ethp // 2}"},
            {"cen": 0, "en": 0, "et": "TOWER_DMG_HP", "t": t_end, "v": f"{ethp}/0"},
            {"cen": 0, "en": 0, "et": "END", "t": t_end, "v": ""},
        ]
        if win
        else [{"cen": 0, "en": 0, "et": "END", "t": t_end, "v": ""}]
    )

    rsa = raw.get("rsaKeyBase") or {}
    win_str = "true" if win else "false"
    ei_str = '{"h":0,"sp":0,"s":0,"at":0}'
    if symmetric:
        if not uid:
            raise ValueError("uid is required for symmetric battle encryption")
        sn_e = encrypt_battle_value(str(battle_sn), uid, battle_sn)
        ei_e = encrypt_battle_value(ei_str, uid, battle_sn)
        win_e = encrypt_battle_value(win_str, uid, battle_sn)
    else:
        modulus = rsa.get("modulus")
        exponent = rsa.get("exponent")
        if not modulus or not exponent:
            raise ValueError("rsaKeyBase modulus/exponent missing from stage entry")
        sn_e = rsa_encrypt_value(str(battle_sn), modulus, exponent)
        ei_e = rsa_encrypt_value(ei_str, modulus, exponent)
        win_e = rsa_encrypt_value(win_str, modulus, exponent)

    payload: Dict[str, Any] = {
        "bm": int(battle_mode),
        "bt": encode_bt(),
        "e": events,
        "enemies": [],
        "pt": dur,
        "sn_e": sn_e,
        "stc": stage_code,
        "tt": team_type,
        "win_e": win_e,
        "atw": str(ethp if win else 0),
        "etm": "0.00",
        "utm": "0.00",
        "dtn": "0",
        "dun": "0",
        "ei_e": ei_e,
        "us": {
            "tC": machine_code,
            "tAtk": t_atk,
            "tHp": t_hp,
            "tcs": 0,
            "fUid": friend_uid,
            "uls": uls,
        },
    }
    if rsn and rsa.get("modulus"):
        payload["icu"] = compute_icu(rsn, battle_sn, rsa["modulus"])
    return payload
