# -*- coding: utf-8 -*-
"""Bulk read-only collector.

Walks every GET endpoint the protocol exposes for one account and writes the
raw payloads to a single JSON file. This is the "get the actual data" step -
the client and CLI only ever surface a handful of curated fields, but the
server returns far more than that, and most of it is useful for a bot
(inventory, unit stats, upgrade levels, event schedules, guild state).

Nothing here writes to the account: every call is a GET, and the few paths
that exist as POST-only are skipped rather than probed. A path that 404s or
401s is recorded with its error so the next capture knows what to look for.
"""
from __future__ import annotations

import datetime
import json
import os
import time
from typing import Any, Dict, List, Tuple

from ..client.api import ApiError, LgrgsApi
from . import session as store

#: Endpoints worth collecting, grouped so a partial failure is readable.
#: Every entry is a GET - see the module docstring.
READ_ENDPOINTS: List[Tuple[str, str]] = [
    # ── account ──────────────────────────────────────────────────────────────
    ("login", "/login"),
    ("player_setting", "/player/setting"),
    ("player_profile_images", "/player/profile/images"),
    ("player_upgrade_status", "/player/upgrade/status"),
    ("ruby_balance", "/ruby/balance"),
    ("ruby_list", "/ruby/list"),
    ("ruby_list_all", "/ruby/list/all?ruby=true&coin=true&heart=true&scndHeart=true"
                      "&version=v2&marketLocale=TH&coinModified=0&rubyModified=0"
                      "&heartModified=0&scndHeartModified=0"),
    # ── roster / inventory ───────────────────────────────────────────────────
    ("player_item", "/player/item?pGacha=false&clsGacha=true&etGacha=true"
                    "&battleAuto=false&battleManual=false&exp=false&evolve=true"
                    "&equip=true"),
    ("player_units_equip", "/player/units/equip?inven=true&team=true&deck=true"),
    ("player_units_potential", "/player/units/potential/main"),
    # ── stage progression ────────────────────────────────────────────────────
    ("stage_main", "/stage/main"),
    ("stage_last", "/stage/last"),
    ("area_keyitem", "/area/player/keyitem"),
    # ── gacha ────────────────────────────────────────────────────────────────
    ("gacha_info", "/gacha/info"),
    ("gacha_history", "/gacha/history"),
    # ── rewards / boxes ──────────────────────────────────────────────────────
    ("giftbox_list", "/giftbox/list"),
    ("package_reward_history", "/package/reward/history"),
    ("pass_main", "/pass/main"),
    ("pass_reward_history", "/pass/reward/history"),
    ("mission_sevendays", "/mission/sevendays/list"),
    ("dailyquest", "/dailyquest"),
    ("attendance", "/attendance/cbu"),
    # ── social ───────────────────────────────────────────────────────────────
    ("friend_main", "/friend/main"),
    ("friend_mercenary", "/friend/mercenary"),
    ("friend_request_received", "/friend/request/received"),
    ("guild_list", "/guild/list"),
    ("guild_attendance", "/guild/attendance"),
    ("guild_setting_member", "/guild/setting/member/list"),
    ("guild_raid_main", "/guild/raid/main"),
    ("guild_raid_schedule", "/guild/raid/schedule"),
    ("guild_raid_reward_list", "/guild/raid/reward/list"),
    ("guildwar_main", "/guildwar/main"),
    ("guildwar_defencedeck", "/guildwar/defencedeck"),
    # ── side content ─────────────────────────────────────────────────────────
    ("laboratory", "/laboratory"),
    ("laboratory_production", "/laboratory/production"),
    ("laboratory_expedition", "/laboratory/expedition"),
    ("laboratory_secret", "/laboratory/secret/main"),
    ("labyrinth_point_info", "/labyrinth/point/info"),
    ("labyrinth_ranking_total", "/labyrinth/ranking/total"),
    ("pvp_main", "/pvp/main"),
    ("pvp_flag_list", "/pvp/flag/list"),
    ("pvp_guardianlist", "/pvp/battle/guardianlist"),
    ("eventstage_main", "/eventstage/main"),
    ("eventstage_rank_player", "/eventstage/rank/player"),
    ("bingo_main", "/bingo/main"),
    ("roulette_main", "/roulette/main"),
    ("puzzle_main", "/puzzle/main"),
    ("randomdice_main", "/randomdice/main"),
    ("advent_area_schedule", "/advent/area/schedule"),
    ("collection_user_list", "/collection/user/list"),
    ("cgp_list", "/cgp/list"),
    # ── misc ─────────────────────────────────────────────────────────────────
    ("notice_news", "/notice/news"),
    ("crosspromotion", "/crosspromotion"),
    ("package_personal_newly_exposed", "/package/personal/newly/exposed"),
]

#: Response bodies above this size are stored truncated in the summary but
#: always written in full to the per-endpoint file.
SUMMARY_LIMIT = 900


def _summarise(payload: Any) -> Any:
    """A small, readable stand-in for a payload (keys + sizes)."""
    if isinstance(payload, dict):
        out: Dict[str, Any] = {}
        for key, value in payload.items():
            if isinstance(value, list):
                out[key] = f"[list x{len(value)}]"
            elif isinstance(value, dict):
                out[key] = f"{{dict x{len(value)}}}"
            else:
                out[key] = value
        return out
    if isinstance(payload, list):
        return f"[list x{len(payload)}]"
    return payload


def collect(name: str, directory: str = store.DEFAULT_DIR,
            out_dir: str = "", delay: float = 0.0,
            endpoints: List[Tuple[str, str]] = None) -> Dict[str, Any]:
    """Fetch every read endpoint for one account.

    Writes:
      * ``<out_dir>/collect.json``      - everything, full payloads
      * ``<out_dir>/collect_summary.json`` - key shapes only, for a quick look

    Returns the summary so the CLI can print it.
    """
    account = store.load(name, directory)
    if account is None:
        raise FileNotFoundError(f"no stored account named {name!r}")

    api = LgrgsApi()
    api.load_cookies(account.cookies)
    login = api.login()

    if not out_dir:
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        out_dir = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "_data", f"{name}-{stamp}")
    os.makedirs(out_dir, exist_ok=True)

    rows: Dict[str, Any] = {}
    summary: Dict[str, Any] = {}
    ok_count = 0
    fail_count = 0

    for label, path in (endpoints or READ_ENDPOINTS):
        try:
            payload = api.call("GET", path)
            rows[label] = {"ok": True, "path": path, "result": payload}
            summary[label] = {"ok": True, "path": path, "shape": _summarise(payload)}
            ok_count += 1
            print(f"  [ok]   {label:<32} {path}")
        except ApiError as exc:
            rows[label] = {"ok": False, "path": path, "code": exc.code,
                           "payload": exc.payload}
            summary[label] = {"ok": False, "path": path, "code": exc.code}
            fail_count += 1
            print(f"  [fail] {label:<32} {path}  code={exc.code}")
        except Exception as exc:  # noqa: BLE001 - a collector should not abort
            rows[label] = {"ok": False, "path": path, "error": str(exc)}
            summary[label] = {"ok": False, "path": path, "error": str(exc)}
            fail_count += 1
            print(f"  [err]  {label:<32} {path}  {exc}")
        if delay:
            time.sleep(delay)

    # Persist any rotated cookie so the next run keeps working.
    store.save(store.from_login(name, api, login), directory)

    full_path = os.path.join(out_dir, "collect.json")
    summary_path = os.path.join(out_dir, "collect_summary.json")
    meta = {
        "account": name,
        "mid": login.mid,
        "level": login.level,
        "collected_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "ok": ok_count,
        "failed": fail_count,
    }
    with open(full_path, "w", encoding="utf-8") as fh:
        json.dump({"meta": meta, "endpoints": rows}, fh,
                  ensure_ascii=False, indent=2)
    with open(summary_path, "w", encoding="utf-8") as fh:
        json.dump({"meta": meta, "endpoints": summary}, fh,
                  ensure_ascii=False, indent=2)

    return {"meta": meta, "out_dir": out_dir,
            "full": full_path, "summary": summary_path,
            "endpoints": summary}


__all__ = ["READ_ENDPOINTS", "collect"]
