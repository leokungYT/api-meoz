# -*- coding: utf-8 -*-
"""CLI / Batch XML Reviver (`REVIVE_XML.bat`) — login to game & save fresh XMLs into `help-xml/`."""
from __future__ import annotations

import argparse
import os
import queue
import sys
import tempfile
import threading
import time
from typing import List, Tuple

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import web_app
from lgrgs_api.client.api import ApiError, LgrgsApi
from lgrgs_api.flows import runner


def _collect_inputs(paths: List[str]) -> List[Tuple[str, str]]:
    """Collect ``(display_filename, xml_text)`` from files, folders, and ZIPs."""
    items: List[Tuple[str, str]] = []
    for raw_p in paths:
        p = os.path.abspath(raw_p.strip().strip('"'))
        if not os.path.exists(p):
            print(f"[SKIP] ไม่พบ path: {p}", flush=True)
            continue
        if os.path.isdir(p):
            for dirpath, _dirnames, filenames in os.walk(p):
                for fn in sorted(filenames):
                    fp = os.path.join(dirpath, fn)
                    low = fn.lower()
                    if low.endswith(".xml"):
                        try:
                            with open(fp, "r", encoding="utf-8", errors="replace") as fh:
                                items.append((fn, fh.read()))
                        except OSError as exc:
                            print(f"[SKIP] อ่านไม่ได้ {fn}: {exc}", flush=True)
                    elif low.endswith(".zip"):
                        try:
                            with open(fp, "rb") as fh:
                                items.extend(web_app._login_extract_zip(fh.read()))
                        except Exception as exc:
                            print(f"[SKIP] แตก ZIP ไม่ได้ {fn}: {exc}", flush=True)
        elif p.lower().endswith(".zip"):
            try:
                with open(p, "rb") as fh:
                    items.extend(web_app._login_extract_zip(fh.read()))
            except Exception as exc:
                print(f"[SKIP] แตก ZIP ไม่ได้ {os.path.basename(p)}: {exc}", flush=True)
        elif p.lower().endswith(".xml"):
            try:
                with open(p, "r", encoding="utf-8", errors="replace") as fh:
                    items.append((os.path.basename(p), fh.read()))
            except OSError as exc:
                print(f"[SKIP] อ่านไม่ได้ {os.path.basename(p)}: {exc}", flush=True)
    return items


def revive_batch(
    paths: List[str],
    *,
    workers: int = 10,
    use_proxy: bool = True,
    extra_proxy: str = "",
) -> Tuple[int, int]:
    """Revive all collected XMLs in parallel, auto-swapping healthy proxies on network errors."""
    items = _collect_inputs(paths)
    os.makedirs(web_app.HELP_XML_DIR, exist_ok=True)
    if not items:
        print("[!] ไม่พบไฟล์ .xml หรือ .zip ในที่ระบุ", flush=True)
        return 0, 0

    proxy_pool: List[str] = []
    if use_proxy:
        src_path, _kind = web_app._resolve_proxy_source()
        if src_path and os.path.isfile(src_path):
            proxy_pool = runner.load_proxy_pool(src_path)
    if extra_proxy.strip():
        px_norm = runner._normalize_proxy_url(extra_proxy.strip())
        if px_norm and px_norm not in proxy_pool:
            proxy_pool.insert(0, px_norm)

    has_pool = bool(proxy_pool)
    proxy_bal = web_app._ProxyBalancer(proxy_pool, cooldown_sec=10.0, mint_per_gateway=max(10, workers)) if has_pool else None

    print(
        f"=== REVIVE XML: {len(items)} ไฟล์ | {workers} workers | "
        f"Proxy: {len(proxy_pool)} IP | Output: {web_app.HELP_XML_DIR} ===",
        flush=True,
    )

    q: queue.Queue[Tuple[int, str, str]] = queue.Queue()
    for idx, (fn, txt) in enumerate(items, 1):
        q.put((idx, fn, txt))

    save_lock = threading.Lock()
    stats_lock = threading.Lock()
    ok_list: List[str] = []
    fail_list: List[str] = []
    t0 = time.time()

    def _worker() -> None:
        while True:
            try:
                idx, fn, xml_text = q.get_nowait()
            except queue.Empty:
                return
            parsed = web_app._parse_pref_xml(xml_text)
            short = fn[:32]
            if not parsed:
                msg = f"[FAIL] {fn} | อ่าน UDID/LF_AC ไม่ได้"
                with stats_lock:
                    fail_list.append(msg)
                print(f"[{idx}/{len(items)}] ❌ {short}: อ่าน UDID/LF_AC ไม่ได้", flush=True)
                continue

            udid = parsed["udid"]
            orig_lf = parsed["LF_AC"]
            nation = parsed.get("nation") or "TH"
            px = proxy_bal.acquire() if proxy_bal is not None else None
            tmp_xml = ""
            try:
                fd, tmp_xml = tempfile.mkstemp(prefix="rv_", suffix=".xml")
                with os.fdopen(fd, "w", encoding="utf-8") as tf:
                    tf.write(xml_text)

                max_try = max(4, min(10, len(proxy_pool) + 2)) if has_pool else 3
                home = None
                new_lf = ""
                for att in range(max_try):
                    try:
                        api = LgrgsApi(proxy=px, timeout=(12.0 if has_pool else 20.0), retries=(0 if has_pool else 1))
                        home, new_lf = web_app._login_or_revive_xml(
                            api, udid, orig_lf, nation=nation, proxy=px, xml_path=tmp_xml, lock=save_lock
                        )
                        if proxy_bal is not None and px:
                            proxy_bal.report_ok(px)
                        break
                    except Exception as exc:
                        if has_pool and att < max_try - 1 and (web_app._is_ipban(exc) or web_app._is_transient(exc)):
                            old_px = px
                            px = proxy_bal.swap(old_px, failed=True)  # type: ignore[union-attr]
                            print(f"[{idx}/{len(items)}] 🔄 {short}: เน็ต/IP บล็อก -> สลับ proxy แล้วลองใหม่", flush=True)
                            continue
                        if not has_pool and att < max_try - 1 and web_app._is_transient(exc):
                            time.sleep(1.5)
                            continue
                        raise

                pl = (home or {}).get("player") or {}
                rsn = str(pl.get("rsn") or "-")
                lv = int(pl.get("level") or 0)
                rb = web_app._extract_ruby_balance(home or {})
                with save_lock:
                    dest = web_app._save_help_xml_copy(tmp_xml, fn, udid, xid=f"bat_{idx}")
                with stats_lock:
                    ok_list.append(f"[OK] {os.path.basename(dest)} | rsn={rsn} | LV={lv} | ruby={rb}")
                print(f"[{idx}/{len(items)}] ✔ {os.path.basename(dest)} · {rsn} LV{lv} · 💎 {rb} Rb", flush=True)
            except Exception as exc:
                em = str(exc)[:180]
                with stats_lock:
                    fail_list.append(f"[FAIL] {fn} | {em}")
                print(f"[{idx}/{len(items)}] ❌ {short}: {em[:120]}", flush=True)
            finally:
                if proxy_bal is not None and px:
                    proxy_bal.release(px)
                if tmp_xml and os.path.isfile(tmp_xml):
                    try:
                        os.remove(tmp_xml)
                    except OSError:
                        pass

    threads = [threading.Thread(target=_worker, daemon=True) for _ in range(min(max(1, workers), len(items)))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    report_path = os.path.join(web_app.HELP_XML_DIR, "_revive_report.txt")
    with open(report_path, "w", encoding="utf-8") as rf:
        rf.write(f"Revive Report: OK={len(ok_list)}, FAIL={len(fail_list)} ({time.time()-t0:.1f}s)\n")
        rf.write("=" * 64 + "\n")
        for line in ok_list + fail_list:
            rf.write(line + "\n")

    print("", flush=True)
    print(f"=== เสร็จแล้ว: สำเร็จ {len(ok_list)} | ไม่ผ่าน {len(fail_list)} | ใช้เวลา {time.time()-t0:.1f}s ===", flush=True)
    print(f"📁 เก็บไฟล์ชื่อเดิมไว้ที่: {web_app.HELP_XML_DIR}", flush=True)
    print(f"📄 รายงานผล: {report_path}", flush=True)
    return len(ok_list), len(fail_list)


def main() -> int:
    ap = argparse.ArgumentParser(description="Revive expired XMLs via game login/Trident and save into help-xml/")
    ap.add_argument("inputs", nargs="*", help="Files, folders, or ZIP paths")
    ap.add_argument("--workers", type=int, default=10)
    ap.add_argument("--no-proxy", action="store_true")
    ap.add_argument("--proxy", default="")
    args = ap.parse_args()
    inputs = list(args.inputs)
    if not inputs:
        default_in = os.path.join(ROOT, "help-xml-in")
        os.makedirs(default_in, exist_ok=True)
        inputs = [default_in]
    ok_n, _fail_n = revive_batch(inputs, workers=args.workers, use_proxy=not args.no_proxy, extra_proxy=args.proxy)
    return 0 if ok_n >= 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
