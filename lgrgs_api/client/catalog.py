# -*- coding: utf-8 -*-
"""Unit/equip code catalog and target-matching helpers for headless rerolling."""
from __future__ import annotations

from contextlib import closing
import datetime
import fnmatch
import json
import os
import re
import sqlite3
import sys
import time
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import requests

CDN_BASE = "https://game.line-scdn.net/inhouse/lgrangers/resources"
if "__compiled__" in globals() or getattr(sys, "frozen", False):
    DEFAULT_LANG_CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), "bin", "lang_cache")
else:
    DEFAULT_LANG_CACHE_DIR = os.path.join("lgrgs_api", "_data", "lang_cache")

#: Curated unit/equip name table extracted from CDN ``lang_unit.ndb`` / ``lang_equip.ndb``.
UNIT_CATALOG: Dict[str, Dict[str, str]] = {
    # MHA Collaboration (11/30 ~ 12/28)
    "u1649e-mi": {"en": "Izuku", "th": "มิโดริยะ"},
    "u1649h-mi": {"en": "Deku Izuku", "th": "เดกุ มิโดริยะ"},
    "u1649u-mi": {"en": "UA High 1-A Izuku", "th": "มัธยมยูเอห้อง 1-A มิโดริยะ"},
    "u1650e-mi": {"en": "One For All Izuku", "th": "วันฟอร์ออล มิโดริยะ"},
    "u1651e-al": {"en": "All Might", "th": "ออลไมท์"},
    "u1651h-al": {"en": "Symbol of Peace All Might", "th": "สัญลักษณ์แห่งสันติภาพ ออลไมท์"},
    "u1651u-al": {"en": "No.1 Hero All Might", "th": "ฮีโร่อันดับ 1 ออลไมท์"},
    "u1652e-al": {"en": "One For All All Might", "th": "วันฟอร์ออล ออลไมท์"},
    "u1653e-ba": {"en": "Katsuki", "th": "บาคุโก"},
    "u1653h-ba": {"en": "GEMG Dynamight Katsuki", "th": "ไดนาไมท์ บาคุโก"},
    "u1653u-ba": {"en": "UA High 1-A Katsuki", "th": "มัธยมยูเอห้อง 1-A บาคุโก"},
    "u1654e-ba": {"en": "Explosion Katsuki", "th": "เอ็กโพลชัน บาคุโก"},
    "u1655e-to": {"en": "Shoto", "th": "โทโดโรกิ"},
    "u1655h-to": {"en": "SHOTO Shoto", "th": "โชโตะ โทโดโรกิ"},
    "u1655u-to": {"en": "UA High 1-A Shoto", "th": "มัธยมยูเอห้อง 1-A โทโดโรกิ"},
    "u1656e-to": {"en": "Half-Cold Half-Hot Shoto", "th": "กึ่งร้อนกึ่งเย็น โทโดโรกิ"},
    "u1657e-sh": {"en": "Tomura", "th": "ชิการากิ"},
    "u1657h-sh": {"en": "Decay Tomura", "th": "ดีเคย์ ชิการากิ"},
    "u1657u-sh": {"en": "History's Greatest Villain Tomura", "th": "วิลเลินผู้ร้ายกาจที่สุด ชิการากิ"},
    "u1658e-ur": {"en": "Ochaco", "th": "อุราระกะ"},
    "u1658h-ur": {"en": "Uravity Ochaco", "th": "อุราวิตี้ อุราระกะ"},
    "u1658u-ur": {"en": "UA High 1-A Ochaco", "th": "มัธยมยูเอห้อง 1-A อุราระกะ"},
    "u1659e-ur": {"en": "Zero Gravity Ochaco", "th": "ซีโร่ กราวิตี้ อุราระกะ"},
    "u1660e-ur2": {"en": "Ochaco(Santa)", "th": "อุราระกะ(ซานต้า)"},
    "u1660h-ur2": {"en": "Uravity Ochaco(Santa)", "th": "อุราวิตี้ อุราระกะ(ซานต้า)"},
    "u1660u-ur2": {"en": "UA High 1-A Ochaco(Santa)", "th": "มัธยมยูเอห้อง 1-A อุราระกะ(ซานต้า)"},
    "u1661e-ur2": {"en": "Zero Gravity Ochaco(Santa)", "th": "ซีโร่ กราวิตี้ อุราระกะ(ซานต้า)"},
    # New Year / Year-End (12/28 ~ 1/29)
    "u1662e-brown": {"en": "Koi Fish Brown", "th": "Brown ปลาคาร์พ"},
    "u1662h-brown": {"en": "Big Harvest Koi Fish Brown", "th": "Brown ปลาคาร์พความอุดมสมบูรณ์"},
    "u1662u-brown": {"en": "Prosperous Koi Fish Brown", "th": "Brown ปลาคาร์พความรุ่งเรือง"},
    "u1663e-brown": {"en": "New Year Koi Fish Brown", "th": "Brown ปลาคาร์พปีใหม่"},
    "u1664e-beans": {"en": "Dango Beans", "th": "บีนส์ดังโงะ"},
    "u1664h-beans": {"en": "Super Sweet Dango Beans", "th": "บีนส์ดังโงะหวานอร่อย"},
    "u1664u-beans": {"en": "Salty Sauce Dango Beans", "th": "บีนส์ดังโงะซอสเค็ม"},
    "u1665e-beans": {"en": "New Year Dango Beans", "th": "บีนส์ดังโงะปีใหม่"},
    "u1666e-sally": {"en": "Yarn Sheep Sally", "th": "Sally แกะไหมพรม"},
    "u1666h-sally": {"en": "Red Yarn Sheep Sally", "th": "Sally แกะไหมพรมแดง"},
    "u1667e-sally": {"en": "Sparkly Yarn Sheep Sally", "th": "Sally แกะไหมพรมเรืองอร่าม"},
    "u1630e-sally": {"en": "Cancer Sally", "th": "Sally กลุ่มดาวปู"},
    "u1615e-brown": {"en": "Stag Beetle Brown", "th": "Brown ด้วงคีม"},
    "u1613u-moon": {"en": "Sharp Mantis Moon", "th": "Moon ตั๊กแตนตำข้าวคมกริบ"},
    "u1598u-clark": {"en": "Maintenance Genius Clark", "th": "คลาร์คช่างเครื่องอัจฉริยะ"},
    "u1579u-sally": {"en": "Blue Taeguk Sally", "th": "Sally พุมเซ่ฟ้า"},
    # bin/pic/HEROS mapped units
    "u1241e-brown": {"en": "Anubis Brown", "th": "Brown อนูบิส"},
    "u1241h-brown": {"en": "Guide Anubis Brown", "th": "Guide Anubis Brown"},
    "u1242e-brown": {"en": "Executor Anubis Brown", "th": "Executor Anubis Brown"},
    "u1482e-brown": {"en": "New Soldier Brown", "th": "Brown นักรบฝึกหัด"},
    "u1483e-brown": {"en": "Elephant Soldier Brown", "th": "Elephant Soldier Brown"},
    "u1534e-brown": {"en": "Radish Brown", "th": "Radish Brown"},
    "u1549e-moon": {"en": "Little Kappa Moon", "th": "Little Kappa Moon"},
    "u1549h-moon": {"en": "Smooth Kappa Moon", "th": "Smooth Kappa Moon"},
    "u1550e-moon": {"en": "Dewy Kappa Moon", "th": "Dewy Kappa Moon"},
    "u113-brown": {"en": "MuayThai BROWN", "th": "MuayThai BROWN"},
    "u1583e-moon": {"en": "Muay Thai Moon", "th": "Muay Thai Moon"},
    "u1587e-es": {"en": "Soji", "th": "Soji"},
    "u1587h-es": {"en": "Class 1-B Soji", "th": "Class 1-B Soji"},
    "u1587u-es": {"en": "Akari's Brother Soji", "th": "Akari's Brother Soji"},
    "u1588e-es": {"en": "Flamebaiter Soji", "th": "Flamebaiter Soji"},
    "u1591e-hr": {"en": "Renri", "th": "Renri"},
    "u1591h-hr": {"en": "Class 1-B Renri", "th": "Class 1-B Renri"},
    "u1591u-hr": {"en": "Sharp-Tongued Renri", "th": "Sharp-Tongued Renri"},
    "u1592e-hr": {"en": "Photographer Renri", "th": "Photographer Renri"},
    "u1593e-en": {"en": "Naruhiko", "th": "Naruhiko"},
    "u1593h-en": {"en": "Class 1-B Naruhiko", "th": "Class 1-B Naruhiko"},
    "u1593u-en": {"en": "Easily-Scared Naruhiko", "th": "Easily-Scared Naruhiko"},
    "u1594e-en": {"en": "Walled-In Naruhiko", "th": "Walled-In Naruhiko"},
    # Classic / Pity / Tutorial featured units
    "u1173e-brown": {"en": "Magician's Apprentice Brown", "th": "Brown นักมายากลฝึกหัด"},
    "u1174e-cony": {"en": "Chip Gambler Cony", "th": "Cony นักพนันชิพ"},
    "u1224e-brown": {"en": "Vocalist Brown", "th": "Brown นักร้อง"},
    "u1232e-sally": {"en": "Rabbit Sally", "th": "Sally กระต่ายนาฬิกา"},
    "u1444e-ksm": {"en": "Priest KSM", "th": "KSM บาทหลวง"},
    "u1349u-cony": {"en": "Suspicious Twins Cony", "th": "Cony ฝาแฝดประหลาด"},
    "u1350u-sally": {"en": "Cursed Hand & Sally", "th": "Sally กับมือต้องสาป"},
    "u1392u-moon": {"en": "Huge Musketeer Moon", "th": "Moon สามทหารเสือร่างยักษ์"},
    "u1446u-jessica": {"en": "Shape Shifter Sister Jessica", "th": "Jessica แม่ชีแปลงโฉม"},
    "u1448u-brown": {"en": "Nature Sorcerer Brown", "th": "Brown องเมียวจิพงไพร"},
    "u1480u-cony": {"en": "Hero Chinese Opera Cony", "th": "Cony นักแสดงงิ้ววีรสตรี"},
    "u1486u-moon": {"en": "Ninja Moon", "th": "Moon นินจา"},
    "u2030e-jessica": {"en": "Recruiter Jessica", "th": "Jessica เอเจนท์สำรอง"},
}

EQUIP_CATALOG: Dict[str, Dict[str, str]] = {
    "eq_2612_acc_09": {"en": "[MHA] Utility Belt", "th": "[MHA] เข็มขัดอเนกประสงค์"},
    "eq_2612_acc_19": {"en": "[MHA] Urara Headgear", "th": "[MHA] ที่คาดผมอุราระ"},
    "eq_2612_acc_29": {"en": "[MHA] Shigaraki Cape", "th": "[MHA] เสื้อคลุมของชิการากิ"},
    "eq_2612_amr_08": {"en": "[MHA] Iron Sole", "th": "[MHA] ไอรอนโซล"},
    "eq_2612_amr_18": {"en": "[MHA] Air Force Glove Beta", "th": "[MHA] ถุงมือแอร์ฟอร์ซรุ่นเบต้า"},
    "eq_2612_wpn_07": {"en": "[MHA] Grenade Bracer", "th": "[MHA] เกรเนด เบย์"},
    "eq_2701_amr_19": {"en": "NY Lucky Lamb Backpack", "th": "เป้รับโชคลูกแกะ ปีใหม่"},
    "eq_2701_wpn_09": {"en": "NY First Sunrise Fan", "th": "พัดอาทิตย์ขึ้นรับ ปีใหม่"},
    "eq_2701_acc_29": {"en": "NY Red Plum Blossom Lantern", "th": "โคมดอกบ๊วยแดง ปีใหม่"},
}

TARGET_PRESETS: Dict[str, Tuple[str, ...]] = {
    "newyear": (
        "u1662*", "u1663*", "u1664*", "u1665*", "u1666*", "u1667*",
    ),
    "yearend": (
        "u1630*", "u1615*", "u1613*", "u1598*", "u1579*",
    ),
    "mha": (
        "u1649*", "u1650*", "u1651*", "u1652*",
        "u1653*", "u1654*", "u1655*", "u1656*", "u1657*",
    ),
    "mha_ur": (
        "u1649u-mi", "u1651u-al", "u1653u-ba", "u1655u-to", "u1657u-sh",
    ),
    "mha_gear": ("eq_2612_*",),
    "heros": (
        "u1241*", "u1242*", "u1482*", "u1483*", "u1534*",
        "u1549*", "u1550*", "u1583*", "u113-brown",
        "u1587*", "u1588*", "u1591*", "u1592*", "u1593*", "u1594*",
    ),
    "classic": (
        "u1444*", "u1241*", "u1232*", "u1224*", "u1174*", "u1173*",
    ),
}

STARTER_UNIT_CODES = frozenset({
    "u32-brown", "u37-moon", "u38-cony", "u45-james",
    "u001s-leonard", "u021e-brown", "u321e-cony", "u395e-moon",
    "u2030e-jessica",
})


def _query_ndb_name(db_path: str, table: str, code: str) -> Dict[str, str]:
    if not os.path.exists(db_path):
        return {}
    out: Dict[str, str] = {}
    with closing(sqlite3.connect(db_path)) as con:
        for lang in ("en", "th"):
            row = con.execute(
                f"SELECT msg FROM {table} WHERE dataCode=? AND language=? LIMIT 1",
                (f"{code}_nm", lang),
            ).fetchone()
            if row and row[0]:
                out[lang] = str(row[0]).replace("\n", " ")
    return out


def resolve_name(code: str, cache_dir: Optional[str] = None) -> Dict[str, str]:
    """Return ``{'en': ..., 'th': ...}`` for a ``unitCode`` or ``equipCode``."""
    if not code:
        return {}
    if code in UNIT_CATALOG:
        return dict(UNIT_CATALOG[code])
    if code in EQUIP_CATALOG:
        return dict(EQUIP_CATALOG[code])

    search_dirs = [cache_dir] if cache_dir else [DEFAULT_LANG_CACHE_DIR, "_tmp"]
    is_equip = code.startswith("eq_")
    fname = "lang_equip.ndb" if is_equip else "lang_unit.ndb"
    table = "lang_equip" if is_equip else "lang_unit"
    for folder in search_dirs:
        if not folder:
            continue
        hit = _query_ndb_name(os.path.join(folder, fname), table, code)
        if hit:
            return hit
    return {}


def sync_lang_dbs(api: Any, cache_dir: str = DEFAULT_LANG_CACHE_DIR,
                  timeout: float = 30.0) -> Dict[str, str]:
    """Download ``lang_unit.ndb`` and ``lang_equip.ndb`` referenced by ``/resources/all``."""
    resources = api.call("GET", "/resources/all")
    wanted = {"lang_unit": "lang_unit.ndb", "lang_equip": "lang_equip.ndb"}
    saved: Dict[str, str] = {}
    os.makedirs(cache_dir, exist_ok=True)
    for entry in resources or []:
        rid = entry.get("resourceId")
        if rid not in wanted:
            continue
        rel = entry.get("resourcePath") or ""
        if not rel.startswith("/"):
            rel = "/" + rel
        resp = requests.get(CDN_BASE + rel, timeout=timeout)
        resp.raise_for_status()
        dest = os.path.join(cache_dir, wanted[rid])
        with open(dest, "wb") as fh:
            fh.write(resp.content)
        saved[rid] = dest
    return saved


def list_banner_targets(api: Any, cache_dir: Optional[str] = None) -> List[Dict[str, Any]]:
    """Return active gacha banners from ``/gacha/info`` with resolved reward names."""
    payload = api.gacha_info()
    banners: List[Dict[str, Any]] = []
    for entry in payload.get("gachaGroupResponseList") or []:
        group = entry.get("gachaGroup") or {}
        rewards = []
        for code in group.get("titleRewardCodes") or []:
            names = resolve_name(code, cache_dir=cache_dir)
            rewards.append({"code": code, **names})
        infos = [
            {
                "gacha_id": i.get("gachaId"),
                "index": i.get("gachaIndex"),
                "count": i.get("gachaCount"),
                "ruby": i.get("displayRubyPrice") or i.get("needRuby") or 0,
                "ticket": (
                    i.get("displayTicketPrice")
                    or i.get("displayEventTicketPrice")
                    or i.get("displayClassicTicketPrice")
                    or i.get("ticketPayableCost")
                    or i.get("needTicket")
                    or i.get("needEventTicket")
                    or i.get("needClassicTicket")
                    or 0
                ),
            }
            for i in (group.get("gachaGroupInfos") or [])
        ]
        banners.append({
            "group_id": group.get("groupId"),
            "name": group.get("gachaName"),
            "display": group.get("gachaDisplayType"),
            "rewards": rewards,
            "options": infos,
        })
    return banners


def expand_target_patterns(
    targets: Optional[Sequence[str]] = None,
    presets: Optional[Sequence[str]] = None,
) -> List[str]:
    """Expand preset names and raw target codes/globs/name substrings into a flat list."""
    out: List[str] = []
    for preset in presets or ():
        key = preset.strip().lower()
        if not key:
            continue
        if key not in TARGET_PRESETS:
            raise ValueError(f"unknown preset {preset!r}; choose from {sorted(TARGET_PRESETS)}")
        out.extend(TARGET_PRESETS[key])
    for item in targets or ():
        val = item.strip()
        if not val:
            continue
        if val.lower() in TARGET_PRESETS:
            out.extend(TARGET_PRESETS[val.lower()])
        else:
            out.append(val)
    # Deduplicate preserving order.
    seen = set()
    return [x for x in out if not (x in seen or seen.add(x))]


def _matches_pattern(code: str, names: Sequence[str], pattern: str) -> bool:
    pat_l = pattern.lower()
    if any(ch in pattern for ch in "*?[]"):
        if fnmatch.fnmatchcase(code.lower(), pat_l):
            return True
    elif code.lower() == pat_l:
        return True
    return any(pat_l in nm.lower() for nm in names if nm)


def match_items(
    items: Iterable[Mapping[str, Any]],
    *,
    targets: Optional[Sequence[str]] = None,
    presets: Optional[Sequence[str]] = None,
    min_grade: int = 0,
    ignore_codes: Iterable[str] = (),
    cache_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """Check pulled or owned units/equips against target codes/names/grade.

    Returns ``{"keep": bool, "matched": [...], "checked": [...], "patterns": [...]}``.
    """
    patterns = expand_target_patterns(targets, presets)
    ignored = {c.lower() for c in ignore_codes}
    checked: List[Dict[str, Any]] = []
    matched: List[Dict[str, Any]] = []

    for item in items:
        code = str(item.get("code") or item.get("unitCode") or item.get("equipCode") or "")
        if not code or code.lower() in ignored:
            continue
        grade = int(item.get("grade") or 0)
        resolved = resolve_name(code, cache_dir=cache_dir)
        item_name = str(item.get("name") or item.get("unitName") or item.get("equipName") or "")
        names = [item_name, resolved.get("en", ""), resolved.get("th", "")]

        reasons: List[str] = []
        for pat in patterns:
            if _matches_pattern(code, names, pat):
                reasons.append(f"target:{pat}")
        if min_grade > 0 and grade >= min_grade:
            reasons.append(f"grade>={min_grade}")

        row: Dict[str, Any] = {
            "code": code,
            "name": item_name or resolved.get("en") or resolved.get("th") or "",
            "th": resolved.get("th", ""),
            "grade": grade,
            "level": item.get("level") or item.get("unitLevel"),
            "inven_id": item.get("inven_id") or item.get("invenId"),
        }
        checked.append(row)
        if reasons:
            matched.append({**row, "reasons": reasons})

    return {
        "keep": bool(matched),
        "matched": matched,
        "checked": checked,
        "patterns": patterns,
    }


_UNIT_CODE_RE = re.compile(r"^(u\d+)([a-z])-(.+)$", re.I)


def _find_ndb_path(fname: str, cache_dir: Optional[str] = None) -> Optional[str]:
    search_dirs = [cache_dir] if cache_dir else [DEFAULT_LANG_CACHE_DIR, "_tmp"]
    for folder in search_dirs:
        if not folder:
            continue
        p = os.path.join(folder, fname)
        if os.path.exists(p):
            return p
    return None


def merge_catalog_from_ndb(
    catalog_path: str,
    cache_dir: Optional[str] = None,
    *,
    img_base: str = "https://rangers.lerico.net/res",
) -> Dict[str, Any]:
    """Merge unit names and newly added units from ``lang_unit.ndb`` into ``_catalog.json``.

    Enriches existing entries with ``en`` / ``th`` names from the official game
    database and appends any newly released ``u<num><form>-<slug>`` units that
    are not yet present in ``catalog_path``.
    """
    ndb_path = _find_ndb_path("lang_unit.ndb", cache_dir=cache_dir)
    if os.path.exists(catalog_path):
        with open(catalog_path, "r", encoding="utf-8") as fh:
            cat = json.load(fh)
    else:
        cat = {"ok": True, "updated": 0, "count": 0, "rangers": 0, "gears": 0,
               "img_base": img_base, "units": []}

    units: List[Dict[str, Any]] = list(cat.get("units") or [])
    if not ndb_path:
        return {"ok": True, "added": 0, "enriched": 0, "total": len(units),
                "updated": cat.get("updated", 0), "units": units}

    by_code: Dict[str, Dict[str, str]] = {}
    with closing(sqlite3.connect(ndb_path)) as con:
        rows = con.execute(
            "SELECT dataCode, language, msg FROM lang_unit "
            "WHERE dataCode LIKE '%_nm' AND language IN ('en', 'th')"
        ).fetchall()
    for dc, lang, msg in rows:
        if not dc or not msg:
            continue
        code = str(dc)[:-3]
        if code.endswith("_") or not _UNIT_CODE_RE.match(code):
            continue
        by_code.setdefault(code.lower(), {"_raw_code": code})[lang] = str(msg).replace("\n", " ").strip()

    # Track highest normal sequential unit number (e.g. u1657 -> 1657; skip u2030/u3001 special IDs).
    max_seq_n = 0
    existing_map: Dict[str, Dict[str, Any]] = {}
    for u in units:
        c = str(u.get("code") or "")
        if not c:
            continue
        existing_map[c.lower()] = u
        m = re.match(r"^u(\d+)", c, re.I)
        if m:
            num = int(m.group(1))
            if num < 2000 and num > max_seq_n:
                max_seq_n = num

    enriched = 0
    for c_low, u in existing_map.items():
        ndb_names = by_code.get(c_low)
        if not ndb_names:
            continue
        changed = False
        for lang in ("en", "th"):
            val = ndb_names.get(lang)
            if val and u.get(lang) != val:
                u[lang] = val
                changed = True
        if changed:
            enriched += 1

    today_str = datetime.date.today().isoformat()
    new_units: List[Dict[str, Any]] = []
    for c_low, ndb_names in by_code.items():
        if c_low in existing_map:
            continue
        raw_code = ndb_names.get("_raw_code") or c_low
        m = re.match(r"^u(\d+)", raw_code, re.I)
        num = int(m.group(1)) if m else 0
        # Newly released sequential units get today's date so they sort at the top.
        rel = today_str if (max_seq_n < num < 2000) else ""
        en_name = ndb_names.get("en") or ""
        th_name = ndb_names.get("th") or ""
        new_units.append({
            "name": en_name or th_name or raw_code,
            "en": en_name,
            "th": th_name,
            "code": raw_code,
            "kind": "ranger",
            "release": rel,
            "img": f"{img_base}/{raw_code}/{raw_code}-thum.png",
        })

    if new_units:
        # Sort new units newest-first by unit number descending, then prepend.
        new_units.sort(
            key=lambda x: int((re.match(r"^u(\d+)", x["code"], re.I) or [0, 0])[1]),
            reverse=True,
        )
        units = new_units + units

    now_ts = int(time.time())
    if new_units or enriched:
        cat["ok"] = True
        cat["updated"] = now_ts
        cat["count"] = len(units)
        cat["rangers"] = len(units)
        cat["units"] = units
        os.makedirs(os.path.dirname(os.path.abspath(catalog_path)), exist_ok=True)
        tmp_path = catalog_path + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(cat, fh, ensure_ascii=False)
        os.replace(tmp_path, catalog_path)

    return {
        "ok": True,
        "added": len(new_units),
        "enriched": enriched,
        "total": len(units),
        "updated": cat.get("updated", now_ts),
        "units": units,
    }


def sync_catalog(
    api: Any,
    catalog_path: str,
    cache_dir: str = DEFAULT_LANG_CACHE_DIR,
    timeout: float = 30.0,
) -> Dict[str, Any]:
    """Download latest ``lang_unit.ndb`` / ``lang_equip.ndb`` and merge into ``_catalog.json``."""
    saved = sync_lang_dbs(api, cache_dir=cache_dir, timeout=timeout)
    out = merge_catalog_from_ndb(catalog_path, cache_dir=cache_dir)
    out["saved"] = saved
    return out
