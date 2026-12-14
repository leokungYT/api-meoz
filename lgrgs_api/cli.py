# -*- coding: utf-8 -*-
"""Command line entry point for the headless API bot.

    python -m lgrgs_api login    --account main
    python -m lgrgs_api status   --account main
    python -m lgrgs_api gacha    --account main
    python -m lgrgs_api giftbox  --account main
    python -m lgrgs_api stage    --account main
    python -m lgrgs_api import   --capture lgrgs_api/_captures/<run> --account main
    python -m lgrgs_api accounts
"""
from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from .client.api import ApiError
from .flows import runner
from .flows import session as store


def _print(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


CHAN_PROXY_DIR = "bin/chan-proxy"
DEFAULT_PROXY_FILE = "bin/proxy.txt"


def _chan_proxy_has_content() -> bool:
    import os

    if not os.path.isdir(CHAN_PROXY_DIR):
        return False
    try:
        for name in os.listdir(CHAN_PROXY_DIR):
            low = name.lower()
            if not low.endswith(".txt"):
                continue
            if low in ("readme.txt", "notes.txt") or low.startswith("readme."):
                continue
            full = os.path.join(CHAN_PROXY_DIR, name)
            try:
                if os.path.getsize(full) > 0:
                    return True
            except OSError:
                continue
    except OSError:
        pass
    return False


def _resolve_proxy_source() -> str:
    """Pick the active proxy source.

    Priority:
      1. ``bin/chan-proxy/`` when it holds any non-empty ``*.txt`` — override.
      2. ``bin/proxy.txt`` when it exists and is non-empty — the main pool.
      3. ``bin/chan-proxy/`` as a last resort when the main file is gone,
         even if the folder itself is empty (loader will just return []).

    So: delete the chan-proxy folder → main pool. Delete the main
    ``proxy.txt`` → chan-proxy folder takes over automatically.
    """
    import os

    if _chan_proxy_has_content():
        return CHAN_PROXY_DIR
    try:
        if os.path.isfile(DEFAULT_PROXY_FILE) and os.path.getsize(DEFAULT_PROXY_FILE) > 0:
            return DEFAULT_PROXY_FILE
    except OSError:
        pass
    if os.path.isdir(CHAN_PROXY_DIR):
        return CHAN_PROXY_DIR
    return DEFAULT_PROXY_FILE


def _pick_proxy(path: str) -> str:
    """Pick a random usable proxy from ``path`` (file OR directory), or '' when
    there is none. The auth host throttles new-account creation per IP, so the
    ReID loop wants a different egress address on every attempt. Format
    normalisation (webshare ``ip:port:user:pass`` → ``http://user:pass@ip:port``,
    nettify ``user:pass@host:port`` → ``http://user:pass@host:port``) is handled
    by :func:`runner.load_proxy_pool`, which also walks directories.
    """
    import random

    pool = runner.load_proxy_pool(path)
    if not pool:
        return ""
    return random.choice(pool)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="lgrgs_api", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)

    for name, help_text in (
        ("login", "resume the stored session and refresh it"),
        ("status", "account snapshot"),
        ("gacha", "gacha catalogue with costs"),
        ("giftbox", "gift box contents and claiming"),
        ("stage", "last stage and today's clears"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--account", default="main")
        p.add_argument("--proxy", default="", help="optional http proxy url")
        if name == "gacha":
            p.add_argument("--pull", action="store_true",
                           help="execute a gacha pull and filter against targets")
            p.add_argument("--group", default="", help="gacha groupId (for --pull)")
            p.add_argument("--index", type=int, default=1, help="gachaIndex (default: 1)")
            p.add_argument("--gacha-id", default="", help="optional explicit gachaId")
            p.add_argument("--ruby", action="store_true",
                           help="spend ruby instead of ticket when pulling")
            p.add_argument("--targets", default="",
                           help="comma-separated unit/equip codes, globs, or names")
            p.add_argument("--preset", default="",
                           help="comma-separated presets (e.g. mha,heros,mha_gear)")
            p.add_argument("--min-grade", type=int, default=0,
                           help="keep if any pulled unit grade >= this value")
            p.add_argument("--export-dir", default="",
                           help="export XMLs here when matched")
        if name == "giftbox":
            p.add_argument("--claim-all", action="store_true",
                           help="claim all items in selected box(es)")
            p.add_argument("--claim-sn", default=None,
                           help="claim a single giftSn from the box")
            p.add_argument("--box", default="all", choices=("all", "gift", "friendship"),
                           help="target box when claiming (default: all)")

    p_import = sub.add_parser("import", help="build an account from a capture run")
    p_import.add_argument("--capture", required=True)
    p_import.add_argument("--account", default="main")

    p_refresh = sub.add_parser(
        "refresh", help="re-sync a stored account with the newest captured cookie")
    p_refresh.add_argument("--capture", required=True)
    p_refresh.add_argument("--account", default="main")

    p_battle = sub.add_parser(
        "battle", help="enter a stage over the API, or clear it with --win")
    p_battle.add_argument("--account", default="main")
    p_battle.add_argument("--stage", default="", help="stage code, e.g. st150")
    p_battle.add_argument("--team", default="team1")
    p_battle.add_argument("--proxy", default="", help="optional http proxy url")
    p_battle.add_argument("--win", action="store_true",
                          help="submit encrypted battleLog win after --wait seconds")
    p_battle.add_argument("--wait", type=int, default=3,
                          help="battle duration seconds (default: 3)")
    p_battle.add_argument("--count", type=int, default=1,
                          help="repeat clear count when --win is set")
    p_battle.add_argument("--tutorial-type", default="",
                          help="optional tutorialType for /tutorial/stage/*")

    p_tut = sub.add_parser(
        "tutorial", help="run starter tutorial steps over the API")
    p_tut.add_argument("--account", default="main")
    p_tut.add_argument("--proxy", default="", help="optional http proxy url")
    p_tut.add_argument("--wait", type=int, default=2,
                       help="stage clear wait seconds for START step (default: 2)")
    p_tut.add_argument("--steps", default="",
                       help="comma-separated tutorial steps (default: full starter flow)")

    p_targets = sub.add_parser(
        "targets", help="show preset unit codes and live banner reward codes")
    p_targets.add_argument("--account", default="",
                           help="optional account to also inspect live /gacha/info")
    p_targets.add_argument("--proxy", default="", help="optional http proxy url")
    p_targets.add_argument("--sync-db", action="store_true",
                           help="download latest lang_unit/lang_equip DBs from CDN")

    p_chk = sub.add_parser(
        "check-account", help="inspect account inventory against targets (keep/discard)")
    p_chk.add_argument("--account", default="main")
    p_chk.add_argument("--proxy", default="", help="optional http proxy url")
    p_chk.add_argument("--targets", default="",
                       help="comma-separated unit/equip codes, globs, or names")
    p_chk.add_argument("--preset", default="",
                       help="comma-separated presets (e.g. mha,heros,mha_gear)")
    p_chk.add_argument("--min-grade", type=int, default=0,
                       help="keep if any non-starter unit grade >= this value")
    p_chk.add_argument("--export-dir", default="",
                       help="export XMLs here when matched")

    p_collect = sub.add_parser(
        "collect", help="fetch every read endpoint and write JSON to _data/")
    p_collect.add_argument("--account", default="main")
    p_collect.add_argument("--out", default="", help="output directory")
    p_collect.add_argument("--delay", type=float, default=0.0,
                           help="extra seconds between calls (default 0)")

    p_new = sub.add_parser(
        "newguest", help="create a brand-new guest account over the API (ReID)")
    p_new.add_argument("--account", default="guest",
                       help="name to store the account under")
    p_new.add_argument("--country", default="TH")
    p_new.add_argument("--device-id", default="",
                       help="reuse a specific device id (same id -> same account)")
    p_new.add_argument("--proxy", default="",
                       help="http://user:pass@host:port - the auth host throttles "
                            "per IP, so rotate this to keep making ids")
    p_new.add_argument("--proxy-file", default="",
                       help="file with one proxy per line; one is picked at random")
    p_new.add_argument("--claim", action="store_true",
                       help="right after creation, simulate first-launch and sweep every "
                            "welcome / maintenance / FTLE / compensation gift from the giftbox")

    p_xml = sub.add_parser(
        "export-xml", help="export a stored account as _LINE_COCOS_PREF_KEY.xml")
    p_xml.add_argument("--account", required=True)
    p_xml.add_argument("--out", default="", help="output XML path")
    p_xml.add_argument("--country", default="TH")

    p_sync = sub.add_parser(
        "sync-proxies", help="fetch valid direct proxies from Webshare API into a file")
    p_sync.add_argument("--api-key", default="", help="Webshare API key (or WEBSHARE_API_KEY env)")
    p_sync.add_argument("--out", default="bin/proxy.txt")
    p_sync.add_argument("--page-size", type=int, default=100)

    p_batch = sub.add_parser(
        "batch-newguest", help="create multiple guest accounts rotating a proxy pool")
    p_batch.add_argument("--count", type=int, required=True)
    p_batch.add_argument("--prefix", default="guest")
    p_batch.add_argument("--country", default="TH")
    p_batch.add_argument("--proxy-file", default="",
                         help="file OR directory; default picks bin/chan-proxy/ "
                              "when it has any *.txt, else bin/proxy.txt")
    p_batch.add_argument("--xml-dir", default="", help="optional directory to write XMLs")
    p_batch.add_argument("--delay", type=float, default=0.2)
    p_batch.add_argument("--start", type=int, default=None,
                         help="starting numeric suffix (default: auto after existing)")
    p_batch.add_argument("--workers", type=int, default=5,
                         help="parallel workers when using a proxy pool (default: 5)")

    p_fake = sub.add_parser(
        "first-login",
        help="simulate the game's first-launch calls so the server spawns "
             "welcome/maintenance/attendance gifts into the giftbox, then claim all")
    p_fake.add_argument("--account", default="main")
    p_fake.add_argument("--proxy", default="", help="optional http proxy url")

    p_grind = sub.add_parser(
        "grind", help="loop battle wins until a target account level is reached")
    p_grind.add_argument("--account", default="main")
    p_grind.add_argument("--proxy", default="", help="optional http proxy url")
    p_grind.add_argument("--level", type=int, required=True,
                         help="target account level (stops when reached)")
    p_grind.add_argument("--stage", default="", help="stage code (default: last_stage or st01)")
    p_grind.add_argument("--team", default="team1")
    p_grind.add_argument("--wait", type=int, default=2)
    p_grind.add_argument("--max-runs", type=int, default=40,
                         help="safety cap on battle rounds (default: 40)")

    p_sevendays = sub.add_parser(
        "sevendays", help="7-day quest list; use --claim to receive all available rewards")
    p_sevendays.add_argument("--account", default="main")
    p_sevendays.add_argument("--proxy", default="", help="optional http proxy url")
    p_sevendays.add_argument("--claim", action="store_true",
                             help="claim every available reward (attendance + daily + final)")

    p_pvp = sub.add_parser(
        "pvp-grind", help="swap ruby→rainbow feathers then run PvP until feathers out")
    p_pvp.add_argument("--account", default="main")
    p_pvp.add_argument("--proxy", default="", help="optional http proxy url")
    p_pvp.add_argument("--max-battles", type=int, default=200,
                       help="safety cap on pvp challenges (default: 200)")
    p_pvp.add_argument("--max-swaps", type=int, default=50,
                       help="safety cap on ruby→feather purchases (default: 50)")
    p_pvp.add_argument("--stop-ruby", type=int, default=0,
                       help="stop buying feathers when ruby drops to this value")
    p_pvp.add_argument("--shop-type", default="",
                       help="override exchange shop type (default: auto-probe)")
    p_pvp.add_argument("--shop-seq", default="",
                       help="override exchange shop seq (default: 1)")

    sub.add_parser("accounts", help="list stored accounts")

    args = parser.parse_args(argv)

    try:
        if args.cmd == "accounts":
            rows = [{"name": a.name, "mid": a.mid, "level": a.level,
                     "type": a.user_type, "saved_at": a.saved_at}
                    for a in store.list_accounts()]
            _print(rows)
            return 0

        if args.cmd == "import":
            account = runner.import_from_capture(args.capture, args.account)
            _print({"imported": account.name, "mid": account.mid,
                    "level": account.level, "stage": account.last_stage})
            return 0

        if args.cmd == "refresh":
            account = runner.refresh_from_capture(args.capture, args.account)
            _print({"refreshed": account.name, "mid": account.mid,
                    "level": account.level, "stage": account.last_stage,
                    "saved_at": account.saved_at})
            return 0

        if args.cmd == "newguest":
            proxy = args.proxy or ""
            if not proxy:
                proxy = _pick_proxy(args.proxy_file or _resolve_proxy_source())
            account = runner.create_guest_account(
                name=args.account, country=args.country,
                device_id=args.device_id or None, proxy=proxy or None,
                auto_claim=args.claim)
            _print({"created": account.name, "user_key": account.user_key,
                    "mid": account.mid, "level": account.level,
                    "type": account.user_type,
                    "device_id": account.device_id,
                    "proxy": proxy or "direct"})
            return 0

        if args.cmd == "export-xml":
            out = runner.export_xml(args.account, out_path=args.out,
                                    nation_code=args.country)
            _print({"exported": out, "account": args.account})
            return 0

        if args.cmd == "sync-proxies":
            import os
            key = args.api_key or os.environ.get("WEBSHARE_API_KEY", "")
            proxies = runner.sync_webshare_proxies(
                key, out_path=args.out, page_size=args.page_size)
            _print({"synced": len(proxies), "out": args.out})
            return 0

        if args.cmd == "batch-newguest":
            src = args.proxy_file or _resolve_proxy_source()
            pool = runner.load_proxy_pool(src)
            rows = runner.batch_create_guests(
                count=args.count, prefix=args.prefix, country=args.country,
                proxies=pool, xml_dir=args.xml_dir, delay=args.delay,
                start=args.start, workers=args.workers)
            ok = sum(1 for r in rows if r.get("ok"))
            _print({"total": len(rows), "ok": ok, "failed": len(rows) - ok, "results": rows})
            return 0

        if args.cmd == "battle":
            proxy = args.proxy or None
            if args.win:
                _print(runner.stage_clear(
                    args.account, stage_code=args.stage, team_type=args.team,
                    wait_sec=args.wait, tutorial_type=args.tutorial_type,
                    count=args.count, proxy=proxy,
                ))
            else:
                _print(runner.battle_setup(
                    args.account, args.stage, args.team, proxy=proxy))
            return 0

        if args.cmd == "tutorial":
            steps = [s.strip() for s in args.steps.split(",") if s.strip()] if args.steps else None
            _print(runner.run_tutorial(
                args.account, steps=steps, wait_sec=args.wait,
                proxy=args.proxy or None,
            ))
            return 0

        if args.cmd == "collect":
            from .flows.collect import collect
            result = collect(args.account, out_dir=args.out, delay=args.delay)
            meta = result["meta"]
            print()
            print(f"collected {meta['ok']} ok / {meta['failed']} failed")
            print(f"  full    -> {result['full']}")
            print(f"  summary -> {result['summary']}")
            return 0

        proxy = getattr(args, "proxy", "") or None
        if args.cmd == "login":
            result = runner.login(args.account, proxy=proxy)
            _print({"user_key": result.user_key, "mid": result.mid,
                    "type": result.user_type, "level": result.level,
                    "ruby": result.ruby, "coin": result.coin})
            return 0

        if args.cmd == "targets":
            _print(runner.target_catalog(
                name=args.account, sync_db=args.sync_db,
                proxy=args.proxy or None,
            ))
            return 0

        if args.cmd == "check-account":
            tgts = [s.strip() for s in args.targets.split(",") if s.strip()] if args.targets else None
            prts = [s.strip() for s in args.preset.split(",") if s.strip()] if args.preset else None
            _print(runner.check_account(
                args.account, targets=tgts, presets=prts,
                min_grade=args.min_grade, export_dir=args.export_dir,
                proxy=args.proxy or None,
            ))
            return 0

        if args.cmd == "status":
            _print(runner.status(args.account, proxy=proxy))
        elif args.cmd == "gacha":
            if args.pull:
                if not args.group:
                    raise ValueError("--group is required with --pull")
                tgts = [s.strip() for s in args.targets.split(",") if s.strip()] if args.targets else None
                prts = [s.strip() for s in args.preset.split(",") if s.strip()] if args.preset else None
                _print(runner.gacha_pull_and_check(
                    args.account, group_id=args.group, gacha_index=args.index,
                    gacha_id=args.gacha_id, use_ticket=not args.ruby,
                    targets=tgts, presets=prts, min_grade=args.min_grade,
                    export_dir=args.export_dir, proxy=proxy,
                ))
            else:
                _print(runner.gacha_overview(args.account, proxy=proxy))
        elif args.cmd == "giftbox":
            if args.claim_all or args.claim_sn is not None:
                _print(runner.claim_giftbox(
                    args.account, box_type=args.box,
                    gift_sn=args.claim_sn, proxy=proxy,
                ))
            else:
                data = runner.giftbox(args.account, proxy=proxy)
                _print({
                    "promo": data["promo"],
                    "gift_count": data["gift_count"],
                    "friendship_count": data["friendship_count"],
                    "ad": data["ad"],
                    "keys": data["raw_keys"],
                })
        elif args.cmd == "stage":
            _print(runner.stage_info(args.account, proxy=proxy))
        elif args.cmd == "sevendays":
            _print(runner.sevendays(args.account, claim=args.claim, proxy=proxy))
        elif args.cmd == "first-login":
            _print(runner.trigger_first_login(args.account, proxy=proxy))
        elif args.cmd == "grind":
            _print(runner.grind_to_level(
                args.account, target_level=args.level, stage_code=args.stage,
                team_type=args.team, wait_sec=args.wait, max_runs=args.max_runs,
                proxy=proxy,
            ))
        elif args.cmd == "pvp-grind":
            _print(runner.pvp_grind(
                args.account, max_battles=args.max_battles, max_swaps=args.max_swaps,
                stop_ruby=args.stop_ruby, shop_type=args.shop_type,
                shop_seq=args.shop_seq, proxy=proxy,
            ))
        return 0
    except ApiError as exc:
        print(f"API error on {exc.path}: code={exc.code} extras={exc.payload.get('extras')}",
              file=sys.stderr)
        return 1
    except (FileNotFoundError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
