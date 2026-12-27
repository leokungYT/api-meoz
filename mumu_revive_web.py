# -*- coding: utf-8 -*-
"""Standalone Lightweight Web UI for MuMu ADB XML Reviver (`MUMU_REVIVE_WEB.bat`).

Drag & drop `.zip` / `.xml` / folders, configure Proxy Pool / Bridge, launch
multiple MuMu emulators in parallel, and export revived XMLs with original
filenames into `help-xml/`.
"""
from __future__ import annotations

import argparse
import base64
import concurrent.futures
import io
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, List, Tuple
from urllib.parse import parse_qs, quote, urlparse

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import web_app
import revive_mumu_adb as mumu
from lgrgs_api.flows import runner
from src import config as src_cfg
from src.automation import proxy_bridge

_LOCK = threading.Lock()
_ROWS: Dict[str, dict] = {}
_LOGS: List[str] = []
_ACTIVE = [False]
_STOP_EV = threading.Event()
_SAVE_LOCK = threading.Lock()


def _log(msg: str) -> None:
    line = f"{time.strftime('%H:%M:%S')} {msg}"
    with _LOCK:
        _LOGS.append(line)
        if len(_LOGS) > 400:
            del _LOGS[: len(_LOGS) - 400]
    try:
        print(line, flush=True)
    except Exception:
        pass


_default_login_cfg = mumu.default_login_cfg
_load_login_cfg = mumu.load_mumu_login_config
_save_login_cfg = mumu.save_mumu_login_config
_build_proxy_pool_text = mumu.build_proxy_pool_text
_sync_backbone_on_boot = mumu.sync_backbone_proxy_file


def _read_proxy_state() -> dict:
    proxy_bridge.ensure_default_files()
    cfg = proxy_bridge.load_proxy_settings()
    lc = _load_login_cfg()
    txt = ""
    try:
        with open(src_cfg.PROXY_LIST_PATH, "r", encoding="utf-8", errors="replace") as fh:
            txt = fh.read()
    except OSError:
        pass
    specs = proxy_bridge.parse_proxy_list(txt)
    enabled = cfg.get("enabled", "0") in ("1", "true", "yes")
    if lc.get("direct_game_only"):
        enabled = False
    return {
        "enabled": enabled,
        "direct_game_only": not enabled,
        "rotation": cfg.get("rotation", "per_reroll"),
        "count": len(specs),
        "username": lc.get("username", ""),
        "password": lc.get("password", ""),
        "ip_start": int(lc.get("ip_start", 1) or 1),
        "ip_count": int(lc.get("ip_count", 1000) or 1000),
        "ws_port": int(lc.get("ws_port", 0) or 0),
        "api_key": lc.get("api_key", ""),
        "custom_text": lc.get("custom_text", ""),
        "black_screen_timeout": int(lc.get("black_screen_timeout", 8) or 8),
        "wait_sec": int(lc.get("wait_sec", 120) or 120),
        "max_net_swaps": int(lc.get("max_net_swaps", 5) or 5),
        "claim_7day": bool(lc.get("claim_7day", False)),
        "wait_manual": bool(lc.get("wait_manual", False)),
        "fast_pull_on_refresh": bool(lc.get("fast_pull_on_refresh", True)),
        "skip_auth404": bool(lc.get("skip_auth404", True)),
    }


def _stage_one(xml_text: str, filename: str) -> dict:
    os.makedirs(mumu.MUMU_IN_DIR, exist_ok=True)
    os.makedirs(web_app.HELP_XML_DIR, exist_ok=True)
    parsed = web_app._parse_pref_xml(xml_text)
    if not parsed:
        raise ValueError("ไฟล์ XML ไม่ถูกต้อง (ไม่พบ UDID หรือ LF_AC)")
    orig = os.path.basename((filename or "upload.xml").replace("\\", "/")).strip() or "upload.xml"
    if not orig.lower().endswith(".xml"):
        orig += ".xml"
    rid = f"mw_{int(time.time()*1000)}_{uuid.uuid4().hex[:6]}"
    staged = os.path.join(mumu.MUMU_IN_DIR, orig)
    if os.path.exists(staged):
        stem, ext = os.path.splitext(orig)
        staged = os.path.join(mumu.MUMU_IN_DIR, f"{stem}_{rid[-4:]}{ext}")
    with open(staged, "w", encoding="utf-8") as fh:
        fh.write(xml_text)
    rec = {
        "id": rid,
        "filename": orig,
        "src_path": staged,
        "help_path": "",
        "udid": parsed["udid"],
        "serial": "",
        "rsn": "",
        "level": 0,
        "ruby": 0,
        "status": "pending",
        "error": "",
        "saved_at": time.time(),
    }
    with _LOCK:
        _ROWS[rid] = rec
        _SEEN_PATHS.add(os.path.abspath(staged))
    return dict(rec)


_SYNC_LOCK = threading.Lock()
_SEEN_PATHS: set[str] = set()
_LAST_SYNC_TS = [0.0]


def _sync_from_mumu_in(force: bool = False) -> None:
    now = time.monotonic()
    if not force and (now - _LAST_SYNC_TS[0]) < 4.0:
        return
    if not _SYNC_LOCK.acquire(blocking=force):
        return
    try:
        if not force and (time.monotonic() - _LAST_SYNC_TS[0]) < 4.0:
            return
        os.makedirs(mumu.MUMU_IN_DIR, exist_ok=True)
        files = mumu.iter_mumu_in_xmls()
        new_rows: Dict[str, dict] = {}
        base_ts = time.time()
        for fp in files:
            absp = os.path.abspath(fp)
            if absp in _SEEN_PATHS:
                continue
            _SEEN_PATHS.add(absp)
            fn = os.path.basename(fp)
            try:
                with open(fp, "r", encoding="utf-8", errors="replace") as fh:
                    txt = fh.read(8192)
                m_u = web_app._XML_UDID_RE.search(txt) or web_app._XML_UDID2_RE.search(txt)
                if not m_u or ("_ENC_LF_AC_KEY" not in txt and "_LF_AC_KEY" not in txt and "LF_AC" not in txt):
                    continue
                udid = m_u.group(1).strip()
                if len(udid) != 32:
                    continue
                rid = f"mw_{int(base_ts*1000)}_{uuid.uuid4().hex[:6]}"
                new_rows[rid] = {
                    "id": rid, "filename": fn, "src_path": fp, "help_path": "",
                    "udid": udid, "serial": "", "rsn": "", "level": 0, "ruby": 0,
                    "status": "pending", "error": "", "saved_at": base_ts,
                }
            except Exception:
                pass
        if new_rows:
            with _LOCK:
                _ROWS.update(new_rows)
        _LAST_SYNC_TS[0] = time.monotonic()
    finally:
        _SYNC_LOCK.release()


_HTML = r"""<!doctype html>
<html lang="th">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>LEONARD MuMu Revive Web</title>
<style>
  :root{--bg:#f1f5f9;--card:#fff;--line:#e2e8f0;--ink:#0f172a;--mut:#64748b;--acc:#2563eb}
  *{box-sizing:border-box}
  body{margin:0;font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:var(--bg);color:var(--ink)}
  header{background:#0f172a;color:#fff;padding:10px 18px;display:flex;align-items:center;gap:10px;flex-wrap:wrap}
  header h1{margin:0;font-size:17px;letter-spacing:.02em}
  header button{white-space:nowrap;flex-shrink:0}
  .pill{display:inline-flex;align-items:center;gap:5px;padding:3px 10px;border-radius:999px;font-size:12px;font-weight:700;background:#e2e8f0;color:#1e293b}
  .pill.g{background:#dcfce7;color:#166534}.pill.b{background:#dbeafe;color:#1d4ed8}.pill.y{background:#fef3c7;color:#92400e}.pill.r{background:#fee2e2;color:#b91c1c}
  .wrap{max-width:1280px;margin:18px auto;padding:0 18px}
  .grid{display:grid;grid-template-columns:1.2fr 1fr;gap:16px;align-items:start}
  .grid > div{min-width:0}
  @media(max-width:900px){.grid{grid-template-columns:1fr}}
  .card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px;box-shadow:0 1px 3px rgba(15,23,42,.05)}
  h2{margin:0 0 10px;font-size:16px}
  #drop{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:7px;
        border:2px dashed #cbd5e1;border-radius:14px;padding:28px 16px;text-align:center;
        background:#f8fafc;cursor:pointer;transition:.15s}
  #drop:hover,#drop.drag{border-color:var(--acc);background:#eff6ff}
  textarea,input[type=number],input[type=text],input[type=password]{width:100%;border:1px solid #cbd5e1;border-radius:10px;padding:8px 10px;font-family:ui-monospace,Consolas,monospace;font-size:12.5px}
  button{border:0;border-radius:10px;padding:9px 14px;font-weight:700;font-size:13px;cursor:pointer;background:var(--acc);color:#fff;white-space:nowrap;transition:.12s}
  button:hover{filter:brightness(.95)}
  button.ghost{background:#f1f5f9;color:#0f172a;border:1px solid #cbd5e1}
  button.ok{background:#16a34a}button.warn{background:#b45309}button.danger{background:#dc2626}
  .row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
  .muted{color:var(--mut);font-size:12px}
  label.sw{display:inline-flex;align-items:center;gap:8px;font-size:13px;cursor:pointer;user-select:none}
  pre.log{margin:0;height:320px;overflow:auto;background:#0b1120;color:#e2e8f0;padding:12px;border-radius:10px;font-size:12px;line-height:1.48;font-family:ui-monospace,Consolas,monospace;white-space:pre-wrap;word-break:break-word}
  .tbl-wrap{max-height:460px;overflow:auto;border:1px solid var(--line);border-radius:10px}
  table{width:100%;border-collapse:collapse;font-size:13px}
  th{position:sticky;top:0;z-index:2;background:#f8fafc;text-align:left;padding:9px 10px;color:var(--mut);font-size:12px;border-bottom:1px solid var(--line)}
  td{padding:7px 10px;border-bottom:1px solid #f1f5f9;vertical-align:middle}
  tbody tr:hover{background:#f8fafc}
  .tab{padding:5px 11px;border-radius:999px;font-size:12px;font-weight:700;background:#f1f5f9;color:#334155;border:1px solid #cbd5e1;cursor:pointer}
  .tab.active{background:#0f172a;color:#fff;border-color:#0f172a}
  .prog{height:7px;background:#e2e8f0;border-radius:999px;overflow:hidden;margin:8px 0 10px}
  .prog > div{height:100%;background:linear-gradient(90deg,#16a34a,#2563eb);width:0%;transition:width .25s}
</style>
</head>
<body>
<header>
  <h1>📱 MuMu Revive Web</h1>
  <span class="pill y" id="dev-badge">กำลังสแกนจอ MuMu...</span>
  <span class="pill b" id="px-badge">Proxy: 0</span>
  <span style="flex:1"></span>
  <button class="ghost" onclick="openDir('HELP_XML')">📂 เปิด help-xml/</button>
  <button class="ghost" onclick="openDir('MUMU_IN')">📂 เปิด mumu-revive-in/</button>
</header>

<div class="wrap">
  <div class="grid">
    <div style="display:flex;flex-direction:column;gap:14px">
      <div class="card">
        <div class="row" style="justify-content:space-between;margin-bottom:10px">
          <h2 style="margin:0">1) ลากไฟล์ .zip / .xml ลงตรงนี้</h2>
          <span class="pill b" id="q-cnt">0 ไฟล์</span>
        </div>
        <label id="drop" for="f-in">
          <div style="font-size:28px">📦</div>
          <div style="font-weight:700;color:#1d4ed8">ลากไฟล์ .zip / .xml มาวาง หรือคลิกเลือก</div>
          <div class="muted">ชุบสำเร็จจะเก็บลง <code>help-xml/</code> ใช้ชื่อไฟล์เดิม 100%</div>
          <input id="f-in" type="file" accept=".xml,.zip" multiple style="display:none" onchange="handleFiles(this.files);this.value=''">
        </label>
        <input id="d-in" type="file" webkitdirectory directory multiple style="display:none" onchange="handleFiles(this.files);this.value=''">
        <div class="row" style="margin-top:8px">
          <button class="ghost" onclick="document.getElementById('f-in').click()">📄 เลือกไฟล์ (.xml / .zip)</button>
          <button class="ghost" onclick="document.getElementById('d-in').click()">📁 เลือกทั้งโฟลเดอร์</button>
        </div>
        <div class="row" style="margin-top:8px">
          <input type="text" id="in-path" placeholder="หรือวาง Path โฟลเดอร์ซ้อน เช่น C:\Users\...\Set 6 12-22" style="flex:1">
          <button class="ghost" onclick="importFolderPath()">📂 นำเข้าจาก Path</button>
        </div>
      </div>

      <div class="card">
        <div class="row" style="justify-content:space-between;margin-bottom:8px">
          <h2 style="margin:0">2) 🌐 Proxy (Webshare) — แบบ login.py</h2>
          <label class="sw"><input type="checkbox" id="px-direct" onchange="document.getElementById('ws-pane').style.opacity=this.checked?'.45':'1'"><span>🚫 ไม่ใช้ Proxy (Direct IP เครื่องตรง)</span></label>
        </div>
        <div id="ws-pane">
          <div class="row" style="margin-bottom:8px;gap:8px">
            <div style="flex:1;min-width:130px">
              <div class="muted" style="margin-bottom:3px">Username (ตัด -1/-rotate ให้อัตโนมัติ)</div>
              <input type="text" id="px-user" placeholder="เช่น leonardxz (ว่าง = ใช้ proxy.txt)">
            </div>
            <div style="flex:1;min-width:150px">
              <div class="muted" style="margin-bottom:3px">Password</div>
              <div class="row" style="gap:4px;flex-wrap:nowrap">
                <input type="password" id="px-pass" placeholder="password" style="flex:1">
                <button type="button" class="ghost" style="padding:7px 10px" onclick="var i=document.getElementById('px-pass');i.type=i.type==='password'?'text':'password'">👁</button>
              </div>
            </div>
          </div>
          <div class="row" style="margin-bottom:8px;gap:8px">
            <span class="muted">ช่วง IP: เริ่ม</span>
            <input type="number" id="ws-start" value="1" min="1" max="99999" style="width:74px">
            <span class="muted">จำนวน</span>
            <input type="number" id="ws-count" value="1000" min="1" max="5000" style="width:82px">
            <span class="muted">พอร์ต</span>
            <select id="ws-port" style="padding:6px 8px;border:1px solid #cbd5e1;border-radius:10px;font-size:12.5px">
              <option value="0" selected>Auto (3128 / 9999 / 80)</option>
              <option value="3128">3128 (เร็วสุด)</option>
              <option value="80">80</option>
              <option value="9999">9999</option>
            </select>
          </div>
          <div class="row" style="margin-bottom:8px;gap:6px">
            <input type="text" id="ws-key" style="flex:1" placeholder="(ไม่บังคับ) ลิงก์ Download Webshare หรือ API Token">
            <button class="ghost" onclick="syncWebshare()">☁ ดึง Webshare</button>
          </div>
          <textarea id="px-txt" rows="3" placeholder="(ไม่บังคับ) วาง Proxy เอง 1 บรรทัดต่อ 1 ตัว เช่น ip:port หรือ ip:port:user:pass — ถ้าปล่อยว่าง จะสร้าง Webshare Backbone 1..1000 จาก Username/Password ด้านบนอัตโนมัติ"></textarea>
        </div>
        <div class="row" style="margin-top:8px;justify-content:space-between">
          <span class="muted" id="px-msg">ใส่ Username + Password + ช่วง IP (แบบ LGR/login.py)</span>
          <div class="row" style="gap:6px">
            <button class="ghost" onclick="testProxy()">🔍 ทดสอบ Proxy</button>
            <button class="ghost" onclick="saveProxy()">💾 บันทึก Config</button>
          </div>
        </div>
      </div>

      <div class="card">
        <h2>3) ⚙ ตั้งค่า login.py (แบบ configmain) &amp; เริ่มเข้าเกม</h2>
        <div class="row" style="margin-bottom:8px;gap:10px">
          <div class="row" style="gap:5px"><span class="muted">Timeout จอดำ(วิ):</span><input id="cfg-black" type="number" value="8" min="0" max="60" style="width:66px"></div>
          <div class="row" style="gap:5px"><span class="muted">Timeout ต่อไอดี(วิ):</span><input id="wait-sec" type="number" value="120" min="30" max="600" style="width:72px"></div>
          <div class="row" style="gap:5px"><span class="muted">สลับเน็ตสูงสุด:</span><input id="cfg-swaps" type="number" value="5" min="1" max="20" style="width:62px"></div>
        </div>
        <div class="row" style="margin-bottom:10px;gap:14px">
          <label class="sw"><input type="checkbox" id="cfg-fast" checked><span>⚡ ดึงไฟล์ทันทีเมื่อได้ LF_AC ใหม่ (ไม่ต้องรอโหลด/เข้าหน้าหลัก)</span></label>
          <label class="sw"><input type="checkbox" id="cfg-skip404" checked><span>🧹 ข้ามไฟล์ตาย 401+AUTH_404 ก่อนเข้า MuMu (เก็บเข้า _dead_404/)</span></label>
          <label class="sw"><input type="checkbox" id="cfg-7day"><span>7-Day (กดรับ 7 วัน)</span></label>
          <label class="sw"><input type="checkbox" id="wait-manual"><span>เจอ 401/authfail หยุดรอเรากดล็อกอินเองบนจอ MuMu</span></label>
        </div>
        <div class="row" style="margin-bottom:8px">
          <button class="ok" style="flex:1.4" onclick="reviveApi()">⚡ ชุบผ่าน API ทันที (24 workers)</button>
          <button style="flex:1" onclick="startRun(false)">▶ เริ่มชุบเข้าเกม MuMu</button>
          <button class="warn" onclick="stopRun()">⏹ หยุด</button>
        </div>
        <div class="row">
          <button class="ghost" onclick="prefilter404()">🧹 คัดกรอง AUTH_404</button>
          <button class="ghost" onclick="startRun(true)">🔁 รันใหม่ทั้งหมด</button>
          <button class="ok" onclick="window.location='/api/zip'">⬇ โหลด ZIP</button>
          <button class="danger" onclick="clearAll()">🗑 ล้างคิว</button>
        </div>
        <div id="status" class="muted" style="margin-top:8px">พร้อมทำงาน</div>
      </div>
    </div>

    <div style="display:flex;flex-direction:column;gap:14px">
      <div class="card">
        <div class="row" style="justify-content:space-between;margin-bottom:8px">
          <h2 style="margin:0">จอ MuMu ที่เชื่อมต่ออยู่</h2>
          <button class="ghost" onclick="refreshDevices()">🔍 สแกนจอ MuMu</button>
        </div>
        <div class="row" style="margin-bottom:8px;gap:8px">
          <span class="muted">รูปแบบ ADB:</span>
          <select id="adb-mode" onchange="refreshDevices()" style="flex:1;padding:6px 10px;border:1px solid #cbd5e1;border-radius:10px;font-size:12.5px">
            <option value="auto" selected>อัตโนมัติ (แนะนำ · 1 จอ = 1 พอร์ต 16384+ ไม่ชนกัน)</option>
            <option value="16xxx">เฉพาะ 127.0.0.1:16384+ (พอร์ตหลัก MuMu)</option>
            <option value="555x">เฉพาะ 127.0.0.1:555x (พอร์ต ADB เสริม)</option>
            <option value="emulator">เฉพาะ emulator-* (ตัวจำลอง)</option>
          </select>
        </div>
        <div id="dev-list" class="muted">กำลังสแกน...</div>
      </div>

      <div class="card">
        <div class="row" style="justify-content:space-between;margin-bottom:8px">
          <h2 style="margin:0">📜 Log สด</h2>
          <span class="muted" id="log-cnt">0 บรรทัด</span>
        </div>
        <pre id="logs" class="log">พร้อมทำงาน — โยนไฟล์ .zip / .xml แล้วกด "▶ เริ่มชุบเข้าเกม MuMu"</pre>
      </div>
    </div>
  </div>

  <div class="card" style="margin-top:16px">
    <div class="row" style="justify-content:space-between;margin-bottom:6px">
      <h2 style="margin:0">รายการไฟล์ (<span id="tbl-cnt">0</span>) → เก็บที่ <code id="help-dir">help-xml/</code></h2>
      <div class="row" style="gap:6px">
        <span class="pill g" id="st-done">✔ 0</span>
        <span class="pill y" id="st-pend">⏸ 0</span>
        <span class="pill r" id="st-err">✗ 0</span>
        <button class="ghost" style="padding:5px 10px;font-size:12px" onclick="loadState(true)">↻ รีเฟรช</button>
      </div>
    </div>
    <div class="prog"><div id="prog-bar"></div></div>
    <div class="row" style="justify-content:space-between;margin-bottom:10px;gap:8px">
      <div class="row" style="gap:6px" id="flt-tabs">
        <button type="button" class="tab active" onclick="setFilter('all',this)">ทั้งหมด</button>
        <button type="button" class="tab" onclick="setFilter('done',this)">✔ สำเร็จ</button>
        <button type="button" class="tab" onclick="setFilter('pending',this)">⏸ รอคิว</button>
        <button type="button" class="tab" onclick="setFilter('error',this)">✗ ไม่ผ่าน</button>
      </div>
      <div class="row" style="gap:6px;flex:1;justify-content:flex-end;min-width:220px">
        <input type="text" id="q-search" placeholder="🔍 ค้นหาชื่อไฟล์ / RSN..." oninput="_page=1;renderTable()" style="max-width:230px;padding:6px 10px">
        <button type="button" class="ghost" style="padding:5px 10px;font-size:12px" onclick="chgPage(-1)">◀</button>
        <span class="muted" id="pg-info" style="min-width:68px;text-align:center">1 / 1</span>
        <button type="button" class="ghost" style="padding:5px 10px;font-size:12px" onclick="chgPage(1)">▶</button>
      </div>
    </div>
    <div class="tbl-wrap">
      <table>
        <thead><tr><th>ไฟล์ (ชื่อเดิม)</th><th>ช่องทาง</th><th>ข้อมูลไอดี</th><th>สถานะ</th><th>.xml</th><th></th></tr></thead>
        <tbody id="tbody"></tbody>
      </table>
    </div>
  </div>
</div>

<script>
const API = {
  async get(u){ const r = await fetch(u, {cache:'no-store'}); return r.json(); },
  async post(u, b){ const r = await fetch(u, {method:'POST', headers:{'content-type':'application/json'}, body:JSON.stringify(b||{})}); return r.json(); },
};
function readB64(f){ return new Promise((ok,err)=>{ const r = new FileReader(); r.onload=()=>ok(String(r.result).split(',')[1]||''); r.onerror=err; r.readAsDataURL(f); }); }

const dz = document.getElementById('drop');
['dragenter','dragover'].forEach(ev => dz.addEventListener(ev, e => { e.preventDefault(); dz.classList.add('drag'); }));
['dragleave','drop'].forEach(ev => dz.addEventListener(ev, e => { e.preventDefault(); dz.classList.remove('drag'); }));
dz.addEventListener('drop', async e => {
  const items = Array.from(e.dataTransfer?.items || []);
  const entries = items.map(it => it.webkitGetAsEntry && it.webkitGetAsEntry()).filter(Boolean);
  if (entries.length && entries.some(en => en.isDirectory)){
    const out = [];
    async function walkEntry(en){
      if (en.isFile){
        await new Promise(ok => en.file(f => { out.push(f); ok(); }, () => ok()));
      } else if (en.isDirectory){
        const rd = en.createReader();
        while (true){
          const batch = await new Promise(ok => rd.readEntries(ok, () => ok([])));
          if (!batch || !batch.length) break;
          for (const sub of batch) await walkEntry(sub);
        }
      }
    }
    for (const en of entries) await walkEntry(en);
    if (out.length) handleFiles(out);
    return;
  }
  if (e.dataTransfer?.files?.length) handleFiles(e.dataTransfer.files);
});
async function importFolderPath(){
  const p = (document.getElementById('in-path')?.value || '').trim();
  if (!p){ document.getElementById('status').textContent = 'กรุณาวาง Path โฟลเดอร์ก่อน'; return; }
  document.getElementById('status').textContent = '📂 กำลังเจาะสแกนโฟลเดอร์ย่อยและนำเข้าไฟล์...';
  const r = await API.post('/api/import_path', {path: p});
  document.getElementById('status').textContent = r.ok ? `✅ นำเข้าแล้ว ${r.added||0} ไฟล์เข้าคิว` : ('❌ ' + (r.err||'นำเข้าไม่สำเร็จ'));
  loadState(true);
}

async function handleFiles(files){
  const list = Array.from(files||[]).filter(f => /\.(xml|zip)$/i.test(f.name||''));
  if (!list.length){ document.getElementById('status').textContent = 'ไม่พบไฟล์ .xml หรือ .zip'; return; }
  let added = 0, failed = 0;
  for (let i=0;i<list.length;i++){
    const f = list[i];
    document.getElementById('status').textContent = `กำลังอัปโหลด ${i+1}/${list.length}: ${f.name}...`;
    try{
      if (/\.zip$/i.test(f.name)){
        const r = await API.post('/api/upload', {zip_b64: await readB64(f), filename: f.name});
        if (r.ok){ added += (r.added||0); failed += (r.failed?.length||0); } else failed++;
      } else {
        const r = await API.post('/api/upload', {xml: await f.text(), filename: f.name});
        if (r.ok) added++; else failed++;
      }
    }catch(e){ failed++; }
  }
  document.getElementById('status').textContent = `เพิ่มเข้าคิวแล้ว ${added} ไฟล์` + (failed?` (ข้าม ${failed})`:'');
  loadState();
}

async function loadProxy(){
  const p = await API.get('/api/proxy');
  document.getElementById('px-txt').value = p.custom_text || '';
  const dir = !!p.direct_game_only;
  document.getElementById('px-direct').checked = dir;
  document.getElementById('ws-pane').style.opacity = dir ? '.45' : '1';
  document.getElementById('px-user').value = p.username || '';
  document.getElementById('px-pass').value = p.password || '';
  document.getElementById('ws-start').value = p.ip_start || 1;
  document.getElementById('ws-count').value = p.ip_count || 1000;
  document.getElementById('ws-port').value = String(p.ws_port || 0);
  if (p.api_key) document.getElementById('ws-key').value = p.api_key;
  if (document.getElementById('cfg-black')) document.getElementById('cfg-black').value = p.black_screen_timeout ?? 8;
  if (document.getElementById('wait-sec')) document.getElementById('wait-sec').value = p.wait_sec || 120;
  if (document.getElementById('cfg-swaps')) document.getElementById('cfg-swaps').value = p.max_net_swaps || 5;
  if (document.getElementById('cfg-7day')) document.getElementById('cfg-7day').checked = !!p.claim_7day;
  if (document.getElementById('wait-manual')) document.getElementById('wait-manual').checked = !!p.wait_manual;
  if (document.getElementById('cfg-fast')) document.getElementById('cfg-fast').checked = p.fast_pull_on_refresh !== false;
  if (document.getElementById('cfg-skip404')) document.getElementById('cfg-skip404').checked = p.skip_auth404 !== false;
  const b = document.getElementById('px-badge');
  b.textContent = dir ? 'Direct IP (ไม่ใช้ Proxy)' : `Webshare: ${p.count||0} IP`;
  b.className = 'pill ' + (!dir && p.count ? 'g' : 'b');
}
function _pxPayload(){
  return {
    custom_text: document.getElementById('px-txt').value,
    username: document.getElementById('px-user').value,
    password: document.getElementById('px-pass').value,
    ip_start: parseInt(document.getElementById('ws-start').value||'1',10)||1,
    ip_count: parseInt(document.getElementById('ws-count').value||'1000',10)||1000,
    ws_port: parseInt(document.getElementById('ws-port').value||'0',10)||0,
    api_key: document.getElementById('ws-key').value,
    direct_game_only: !!document.getElementById('px-direct').checked,
    enabled: !document.getElementById('px-direct').checked,
    black_screen_timeout: parseInt(document.getElementById('cfg-black').value||'8',10)||0,
    wait_sec: parseInt(document.getElementById('wait-sec').value||'120',10)||120,
    max_net_swaps: parseInt(document.getElementById('cfg-swaps').value||'5',10)||5,
    claim_7day: !!document.getElementById('cfg-7day').checked,
    wait_manual: !!document.getElementById('wait-manual').checked,
    fast_pull_on_refresh: !!(document.getElementById('cfg-fast')?.checked ?? true),
    skip_auth404: !!(document.getElementById('cfg-skip404')?.checked ?? true),
  };
}
async function saveProxy(){
  const r = await API.post('/api/proxy', _pxPayload());
  document.getElementById('px-msg').textContent = r.ok
    ? (r.direct_game_only ? '💾 บันทึกแล้ว (โหมด Direct IP — ไม่ใช้ Proxy)' : `💾 บันทึกสำเร็จ (${r.count||0} IP Webshare/Pool พร้อมใช้งาน)`)
    : ('❌ ' + r.err);
  document.getElementById('px-msg').style.color = r.ok ? '' : '#dc2626';
  loadProxy();
}
async function testProxy(){
  document.getElementById('px-msg').textContent = '⏳ กำลังทดสอบ Webshare Backbone (3128 / 9999 / 80)...';
  document.getElementById('px-msg').style.color = '';
  const r = await API.post('/api/proxy/test', _pxPayload());
  if (!r.ok){ document.getElementById('px-msg').textContent = '❌ ' + (r.err||'ทดสอบไม่สำเร็จ'); document.getElementById('px-msg').style.color='#dc2626'; return; }
  const alive = r.alive||0, total = r.total||0;
  document.getElementById('px-msg').textContent = alive > 0
    ? `✓ สำเร็จ! IP: ${(r.ips||[]).join(', ')} (${r.best_ms||0}ms · พอร์ต ${r.best_port||'-'})`
    : (r.hint || `❌ ทดสอบไม่ผ่าน (0/${total}) — ตรวจสอบ Username/Password หรือช่วง IP`);
  document.getElementById('px-msg').style.color = alive > 0 ? '#16a34a' : '#dc2626';
}
async function syncWebshare(){
  const key = (document.getElementById('ws-key')?.value || '').trim();
  if (!key){ document.getElementById('px-msg').textContent = '❌ กรุณาใส่ลิงก์ Download หรือ Webshare API Token ก่อน'; return; }
  document.getElementById('px-msg').textContent = '☁ กำลังดึงรายการ Proxy จาก Webshare...';
  const r = await API.post('/api/proxy/webshare', {api_key: key, enabled: !document.getElementById('px-direct').checked});
  document.getElementById('px-msg').textContent = r.ok ? `✅ ดึงจาก Webshare สำเร็จ ${r.count||0} IP` : ('❌ ' + (r.err||'ดึงไม่สำเร็จ'));
  document.getElementById('px-msg').style.color = r.ok ? '#16a34a' : '#dc2626';
  if (r.ok) loadProxy();
}
async function refreshDevices(){
  const mode = (document.getElementById('adb-mode')?.value) || 'auto';
  const d = await API.get('/api/devices?mode=' + encodeURIComponent(mode));
  const devs = d.devices || [];
  const badge = document.getElementById('dev-badge');
  badge.textContent = devs.length ? `MuMu ออนไลน์ ${devs.length} จอ` : 'ไม่พบจอ MuMu (เปิด MuMu ก่อน)';
  badge.className = 'pill ' + (devs.length ? 'g' : 'r');
  document.getElementById('dev-list').innerHTML = devs.length
    ? devs.map(s => `<label class="pill g" style="margin:2px;cursor:pointer"><input type="checkbox" class="dev-chk" value="${esc(s)}" checked> ${esc(s)}</label>`).join(' ')
    : '<span style="color:#dc2626">ไม่พบจอ MuMu ในรูปแบบที่เลือก — กรุณาเปิด MuMu หรือเปลี่ยนรูปแบบ ADB</span>';
}
async function startRun(all){
  await saveProxy();
  const checked = Array.from(document.querySelectorAll('.dev-chk:checked')).map(el => el.value);
  const mode = (document.getElementById('adb-mode')?.value) || 'auto';
  const r = await API.post('/api/start', {
    all: !!all,
    adb_mode: mode,
    devices: checked,
    direct_game_only: !!document.getElementById('px-direct').checked,
    wait_manual: !!document.getElementById('wait-manual').checked,
    wait_sec: parseInt(document.getElementById('wait-sec').value||'120',10)||120,
    black_screen_timeout: parseInt(document.getElementById('cfg-black').value||'8',10)||0,
    max_net_swaps: parseInt(document.getElementById('cfg-swaps').value||'5',10)||5,
    claim_7day: !!document.getElementById('cfg-7day').checked,
    fast_pull_on_refresh: !!(document.getElementById('cfg-fast')?.checked ?? true),
    skip_auth404: !!(document.getElementById('cfg-skip404')?.checked ?? true),
  });
  document.getElementById('status').textContent = r.ok ? `🚀 กำลังรัน ${r.started} ไฟล์บน ${r.devices} จอ...` : ('❌ ' + (r.err||r.msg));
  loadState();
}
async function prefilter404(){
  await saveProxy();
  const r = await API.post('/api/prefilter_404', {});
  document.getElementById('status').textContent = r.ok
    ? `🧹 กำลังคัดกรอง ${r.total||0} ไฟล์ (เช็ก 401 + Trident + cc/guestCookie)...`
    : ('❌ ' + (r.err||r.msg));
  loadState();
}
async function reviveApi(){
  await saveProxy();
  const r = await API.post('/api/revive_api', {});
  document.getElementById('status').textContent = r.ok
    ? `⚡ กำลังชุบผ่าน API ${r.total||0} ไฟล์ (24 workers — ไม่ต้องเปิด MuMu)...`
    : ('❌ ' + (r.err||r.msg));
  loadState();
}
async function stopRun(){ await API.post('/api/stop',{}); document.getElementById('status').textContent='⏹ ส่งคำสั่งหยุดแล้ว'; }
async function clearAll(){ if(confirm('ล้างคิวทั้งหมด?')){ await API.post('/api/clear',{}); loadState(); } }
async function delOne(id){ await API.post('/api/delete',{id}); loadState(); }
async function openDir(k){ await API.post('/api/open_dir',{kind:k}); }

const esc = s => String(s==null?'':s).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
let _sig = '', _allRows = [], _flt = 'all', _page = 1;
const _PAGE_SIZE = 50;
function setFilter(f, btn){
  _flt = f; _page = 1;
  document.querySelectorAll('#flt-tabs .tab').forEach(b => b.classList.remove('active'));
  if (btn) btn.classList.add('active');
  renderTable();
}
function chgPage(d){ _page += d; renderTable(); }
function renderTable(){
  const rows = _allRows;
  let cDone=0, cPend=0, cErr=0, cRun=0;
  for (const r of rows){
    if (r.status==='done') cDone++;
    else if (r.status==='error') cErr++;
    else if (r.status==='running') cRun++;
    else cPend++;
  }
  document.getElementById('st-done').textContent = `✔ สำเร็จ ${cDone}`;
  document.getElementById('st-pend').textContent = cRun ? `⏳ ${cRun} · รอ ${cPend}` : `⏸ รอ ${cPend}`;
  document.getElementById('st-err').textContent = `✗ ไม่ผ่าน ${cErr}`;
  const pct = rows.length ? Math.round(((cDone + cErr) / rows.length) * 100) : 0;
  document.getElementById('prog-bar').style.width = pct + '%';

  const q = (document.getElementById('q-search')?.value || '').trim().toLowerCase();
  const filtered = rows.filter(r => {
    if (_flt === 'done' && r.status !== 'done') return false;
    if (_flt === 'error' && r.status !== 'error') return false;
    if (_flt === 'pending' && r.status !== 'pending' && r.status !== 'running') return false;
    if (q && !(String(r.filename||'').toLowerCase().includes(q) || String(r.rsn||'').toLowerCase().includes(q))) return false;
    return true;
  });
  const totalPages = Math.max(1, Math.ceil(filtered.length / _PAGE_SIZE));
  if (_page < 1) _page = 1;
  if (_page > totalPages) _page = totalPages;
  document.getElementById('pg-info').textContent = `${_page} / ${totalPages} (${filtered.length})`;
  const slice = filtered.slice((_page - 1) * _PAGE_SIZE, _page * _PAGE_SIZE);

  const stC = s => s==='done'?'g':(s==='running'?'b':(s==='error'?'r':'y'));
  const stL = s => ({done:'✔ สำเร็จ', running:'⏳ กำลังรัน', error:'✗ ไม่ผ่าน', pending:'⏸ รอคิว'}[s]||s);
  document.getElementById('tbody').innerHTML = slice.map(r => `<tr>
    <td><b>${esc(r.filename)}</b></td>
    <td><span class="muted">${esc(r.serial||'-')}</span></td>
    <td>${r.rsn ? `<b>${esc(r.rsn)}</b> <span class="muted">LV${r.level||0} · 💎 ${r.ruby||0}</span>` : '<span class="muted">-</span>'}</td>
    <td><span class="pill ${stC(r.status)}">${stL(r.status)}</span>${r.error?`<div class="muted" style="color:#dc2626">${esc(r.error)}</div>`:''}</td>
    <td>${r.help_path?`<a class="pill g" href="/api/xml?id=${encodeURIComponent(r.id)}">⬇</a>`:'-'}</td>
    <td><button class="danger" style="padding:3px 8px;font-size:11px" onclick="delOne('${encodeURIComponent(r.id)}')">🗑</button></td>
  </tr>`).join('') || '<tr><td colspan="6" class="muted" style="text-align:center;padding:18px">ไม่พบรายการตามตัวกรอง — ลองเปลี่ยนแท็บหรือลากไฟล์ .zip / .xml ลงด้านบน</td></tr>';
}
async function loadState(force){
  const d = await API.get('/api/state').catch(()=>null);
  if (!d) return;
  const rows = d.rows || [], logs = d.logs || [];
  document.getElementById('q-cnt').textContent = `${rows.length} ไฟล์`;
  document.getElementById('tbl-cnt').textContent = rows.length;
  if (d.help_dir) document.getElementById('help-dir').textContent = d.help_dir;
  const sig = [rows.length, d.active?1:0, logs.length, rows.map(r=>`${r.id}:${r.status}:${r.serial}:${r.rsn}:${r.level}:${r.ruby}:${r.error}`).join(',')].join('|');
  if (!force && sig === _sig) return;
  _sig = sig;
  _allRows = rows;
  renderTable();
  const le = document.getElementById('logs');
  le.textContent = logs.length ? logs.join('\n') : 'พร้อมทำงาน — โยนไฟล์ .zip / .xml แล้วกด "⚡ ชุบผ่าน API ทันที"';
  le.scrollTop = le.scrollHeight;
  document.getElementById('log-cnt').textContent = `${logs.length} บรรทัด`;
}
loadProxy(); refreshDevices(); loadState();
setInterval(loadState, 1000);
</script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *a):
        pass

    def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8", headers: dict | None = None):
        self.send_response(code)
        self.send_header("content-type", ctype)
        self.send_header("content-length", str(len(body)))
        self.send_header("cache-control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json_body(self) -> dict:
        n = int(self.headers.get("content-length") or 0)
        if n <= 0:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            return {}

    def do_GET(self):
        u = urlparse(self.path)
        p = u.path
        q = parse_qs(u.query)
        if p in ("/", "/index.html"):
            self._send(200, _HTML.encode("utf-8"), "text/html; charset=utf-8")
            return
        if p == "/api/state":
            _sync_from_mumu_in(force=False)
            with _LOCK:
                rows = sorted(_ROWS.values(), key=lambda r: r.get("saved_at", 0), reverse=True)
                logs = list(_LOGS[-150:])
                act = _ACTIVE[0]
            self._send(200, json.dumps({"rows": rows, "logs": logs, "active": act, "help_dir": web_app.HELP_XML_DIR}).encode("utf-8"))
            return
        if p == "/api/proxy":
            self._send(200, json.dumps(_read_proxy_state()).encode("utf-8"))
            return
        if p == "/api/devices":
            mode = (q.get("mode") or ["auto"])[0]
            devs = mumu.discover_mumu_devices(mode=mode)
            self._send(200, json.dumps({"devices": devs, "mode": mode}).encode("utf-8"))
            return
        if p == "/api/xml":
            rid = (q.get("id") or [""])[0]
            with _LOCK:
                rec = dict(_ROWS.get(rid) or {})
            xp = rec.get("help_path") or ""
            if not xp or not os.path.isfile(xp):
                self._send(404, b"not found", "text/plain")
                return
            fn = os.path.basename(xp)
            self._send(200, open(xp, "rb").read(), "application/xml; charset=utf-8",
                       headers={"content-disposition": f'attachment; filename="{fn}"'})
            return
        if p == "/api/zip":
            with _LOCK:
                recs = list(_ROWS.values())
            buf = io.BytesIO()
            cnt = 0
            used = set()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                for r in recs:
                    xp = r.get("help_path") or ""
                    if not xp or not os.path.isfile(xp):
                        continue
                    arc = os.path.basename(xp)
                    if arc in used:
                        s, e = os.path.splitext(arc)
                        arc = f"{s}_{r['id'][-4:]}{e}"
                    used.add(arc)
                    zf.write(xp, arcname=arc)
                    cnt += 1
            if not cnt:
                self._send(404, b"no revived files yet", "text/plain")
                return
            self._send(200, buf.getvalue(), "application/zip",
                       headers={"content-disposition": f'attachment; filename="help_xml_{cnt}.zip"'})
            return
        self._send(404, b"not found", "text/plain")

    def do_POST(self):
        p = urlparse(self.path).path
        body = self._json_body()
        if p == "/api/upload":
            zip_b64 = body.get("zip_b64")
            if zip_b64:
                try:
                    items = web_app._login_extract_zip(base64.b64decode(zip_b64))
                except Exception as exc:
                    self._send(200, json.dumps({"ok": False, "err": str(exc)}).encode("utf-8"))
                    return
                added, failed = 0, []
                for fn, txt in items:
                    try:
                        _stage_one(txt, fn)
                        added += 1
                    except Exception as exc:
                        failed.append({"filename": fn, "err": str(exc)[:120]})
                self._send(200, json.dumps({"ok": True, "added": added, "failed": failed}).encode("utf-8"))
                return
            try:
                rec = _stage_one(str(body.get("xml") or ""), str(body.get("filename") or "upload.xml"))
                self._send(200, json.dumps({"ok": True, "added": 1, "rec": rec}).encode("utf-8"))
            except Exception as exc:
                self._send(200, json.dumps({"ok": False, "err": str(exc)[:180]}).encode("utf-8"))
            return

        if p == "/api/proxy":
            custom_text = str(body.get("custom_text") if "custom_text" in body else (body.get("text") or ""))
            u = str(body.get("username") or "")
            pw = str(body.get("password") or "")
            ak = str(body.get("api_key") or "")
            ip_start = max(1, int(body.get("ip_start") or 1))
            ip_count = max(1, min(5000, int(body.get("ip_count") or 1000)))
            ws_port = int(body.get("ws_port") or 0)
            direct_only = bool(body.get("direct_game_only", False))
            enabled = (not direct_only) and bool(body.get("enabled", True))
            try:
                norm_text, nu, npw, _cnt = _build_proxy_pool_text(custom_text, u, pw, ip_start, ip_count, ws_port)
                _save_login_cfg({
                    "username": nu,
                    "password": npw,
                    "ip_start": ip_start,
                    "ip_count": ip_count,
                    "ws_port": ws_port,
                    "api_key": ak.strip(),
                    "custom_text": custom_text if any(proxy_bridge.parse_proxy_line(ln) for ln in custom_text.splitlines()) else "",
                    "direct_game_only": not enabled,
                    "black_screen_timeout": max(0, int(body.get("black_screen_timeout") or 8)),
                    "wait_sec": max(30, min(600, int(body.get("wait_sec") or 120))),
                    "max_net_swaps": max(1, min(20, int(body.get("max_net_swaps") or 5))),
                    "claim_7day": bool(body.get("claim_7day", False)),
                    "wait_manual": bool(body.get("wait_manual", False)),
                    "fast_pull_on_refresh": bool(body.get("fast_pull_on_refresh", True)),
                    "skip_auth404": bool(body.get("skip_auth404", True)),
                })
                proxy_bridge.save_proxy_settings({"enabled": "1" if enabled else "0"}, proxy_list_text=norm_text)
                if enabled and norm_text.strip():
                    proxy_bridge.start_proxy_watchdog(interval=15)
                else:
                    proxy_bridge.get_proxy_manager().disable_all("web ui disabled")
                    for s in mumu.discover_mumu_devices():
                        mumu._clear_mumu_proxy(s)
                st = _read_proxy_state()
                self._send(200, json.dumps({"ok": True, **st}).encode("utf-8"))
            except Exception as exc:
                self._send(200, json.dumps({"ok": False, "err": str(exc)}).encode("utf-8"))
            return

        if p == "/api/proxy/test":
            custom_text = str(body.get("custom_text") if "custom_text" in body else (body.get("text") or ""))
            u = mumu.clean_webshare_base_user(str(body.get("username") or ""))
            pw = str(body.get("password") or "").strip()
            ip_start = max(1, int(body.get("ip_start") or 1))
            ws_port = int(body.get("ws_port") or 0)
            try:
                # Test custom lines if supplied; otherwise probe Webshare Backbone ip_start (-1) cleanly
                valid_custom = [
                    ln.strip() for ln in custom_text.splitlines()
                    if ln.strip() and proxy_bridge.parse_proxy_line(ln.strip()) is not None
                ]
                best_port = ws_port
                if valid_custom:
                    norm_text, _, _, _ = _build_proxy_pool_text("\n".join(valid_custom[:6]), u, pw, ip_start, 6, ws_port)
                    specs = proxy_bridge.parse_proxy_list(norm_text)[:6]
                elif u and pw:
                    best_port = ws_port if ws_port > 0 else mumu.pick_best_webshare_port(u, pw, ip_index=ip_start)
                    sample_lines = mumu.build_webshare_backbone_lines(u, pw, ip_start=ip_start, ip_count=1, port=best_port)
                    specs = proxy_bridge.parse_proxy_list("\n".join(sample_lines))
                else:
                    self._send(200, json.dumps({"ok": False, "err": "กรุณากรอก Username และ Password หรือวาง IP:Port ก่อน"}).encode("utf-8"))
                    return
                results = proxy_bridge.test_proxy_list(specs, max_workers=min(6, len(specs)))
                ok_res = [r for r in results if r.get("ok")]
                ips = [str(r.get("ip") or "") for r in ok_res[:3] if r.get("ip")]
                best_ms = min([int(r.get("latency_ms") or 0) for r in ok_res], default=0)
                if not best_port and ok_res and specs:
                    best_port = specs[0].port
                hint = ""
                for r in results:
                    st_lbl = f"✓ {r.get('ip')} ({r.get('latency_ms')}ms)" if r.get("ok") else f"❌ {r.get('error') or 'fail'}"
                    _log(f"[ProxyTest] {r.get('proxy')}: {st_lbl}")
                    if not r.get("ok") and "407" in str(r.get("error") or "") and not hint:
                        hint = "❌ Webshare ปฏิเสธ (407): ตรวจสอบ Username/Password หรือเปิดใช้ช่วง IP (เช่น -1..1000)"
                self._send(200, json.dumps({
                    "ok": True, "alive": len(ok_res), "total": len(results),
                    "ips": ips, "best_ms": best_ms, "best_port": best_port, "hint": hint, "results": results,
                }).encode("utf-8"))
            except Exception as exc:
                self._send(200, json.dumps({"ok": False, "err": str(exc)}).encode("utf-8"))
            return

        if p == "/api/proxy/webshare":
            ak = str(body.get("api_key") or "").strip()
            enabled = bool(body.get("enabled", True))
            try:
                if ak.startswith("http://") or ak.startswith("https://"):
                    import requests as _req
                    resp = _req.get(ak, timeout=20)
                    if resp.status_code != 200:
                        raise RuntimeError(f"Download HTTP {resp.status_code}")
                    raw_dl = resp.text
                    lc = _load_login_cfg()
                    norm_text, _, _, cnt = _build_proxy_pool_text(raw_dl, lc.get("username", ""), lc.get("password", ""))
                else:
                    proxies = runner.sync_webshare_proxies(ak, out_path="")
                    norm_text = "\n".join(proxies) + ("\n" if proxies else "")
                    cnt = len(proxies)
                _save_login_cfg({"api_key": ak, "custom_text": norm_text, "direct_game_only": not enabled})
                proxy_bridge.save_proxy_settings({"enabled": "1" if enabled else "0"}, proxy_list_text=norm_text)
                if enabled and cnt:
                    proxy_bridge.start_proxy_watchdog(interval=15)
                st = _read_proxy_state()
                _log(f"[Webshare] ☁ ดึงสำเร็จ {cnt} IP")
                self._send(200, json.dumps({"ok": True, **st}).encode("utf-8"))
            except Exception as exc:
                self._send(200, json.dumps({"ok": False, "err": str(exc)}).encode("utf-8"))
            return

        if p == "/api/import_path":
            fp = str(body.get("path") or "").strip().strip('"')
            if not fp or not os.path.exists(fp):
                self._send(200, json.dumps({"ok": False, "err": f"ไม่พบ Path: {fp}"}).encode("utf-8"))
                return
            try:
                added = mumu._stage_into_in_dir([fp])
                _sync_from_mumu_in(force=True)
                self._send(200, json.dumps({"ok": True, "added": added}).encode("utf-8"))
            except Exception as exc:
                self._send(200, json.dumps({"ok": False, "err": str(exc)}).encode("utf-8"))
            return

        if p == "/api/stop":
            _STOP_EV.set()
            _log("⏹ รับคำสั่งหยุด — รอตานี้จบก่อน")
            self._send(200, b'{"ok":true}')
            return

        if p == "/api/clear":
            _STOP_EV.set()
            with _LOCK:
                recs = list(_ROWS.values())
                _ROWS.clear()
                _LOGS.clear()
                _SEEN_PATHS.clear()
            for r in recs:
                sp = r.get("src_path") or ""
                if sp and os.path.isfile(sp):
                    try:
                        os.remove(sp)
                    except OSError:
                        pass
            self._send(200, b'{"ok":true}')
            return

        if p == "/api/delete":
            rid = str(body.get("id") or "")
            with _LOCK:
                rec = _ROWS.pop(rid, None)
            if rec and rec.get("src_path") and os.path.isfile(rec["src_path"]):
                try:
                    os.remove(rec["src_path"])
                except OSError:
                    pass
            self._send(200, json.dumps({"ok": bool(rec)}).encode("utf-8"))
            return

        if p == "/api/open_dir":
            kind = str(body.get("kind") or "HELP_XML")
            tgt = web_app.HELP_XML_DIR if kind == "HELP_XML" else mumu.MUMU_IN_DIR
            os.makedirs(tgt, exist_ok=True)
            if os.name == "nt":
                os.startfile(tgt)
            self._send(200, b'{"ok":true}')
            return

        if p == "/api/prefilter_404":
            if _ACTIVE[0]:
                self._send(200, json.dumps({"ok": False, "err": "กำลังทำงานอยู่แล้ว"}).encode("utf-8"))
                return
            _sync_from_mumu_in()
            with _LOCK:
                targets = [
                    r["id"] for r in _ROWS.values()
                    if r.get("status") in ("pending", "error") and os.path.isfile(r.get("src_path") or "")
                ]
            if not targets:
                self._send(200, json.dumps({"ok": False, "err": "ไม่มีไฟล์ .xml ในคิว"}).encode("utf-8"))
                return
            _STOP_EV.clear()
            _ACTIVE[0] = True
            px_state = _read_proxy_state()
            px_pool = []
            if px_state["enabled"] and os.path.isfile(src_cfg.PROXY_LIST_PATH):
                px_pool = runner.load_proxy_pool(src_cfg.PROXY_LIST_PATH)
            px_bal = web_app._ProxyBalancer(px_pool, cooldown_sec=10.0) if px_pool else None
            _log(f"🧹 เริ่มคัดกรอง 401 + AUTH_404 ทั้งหมด {len(targets)} ไฟล์ (Proxy={len(px_pool)} IP · 24 workers)...")

            def _scan_batch():
                dead_cnt = 0
                alive_cnt = 0
                done_cnt = 0
                cnt_lock = threading.Lock()
                dead_dir = os.path.join(mumu.MUMU_IN_DIR, "_dead_404")

                def _check_one(rid: str):
                    nonlocal dead_cnt, alive_cnt, done_cnt
                    if _STOP_EV.is_set():
                        return
                    with _LOCK:
                        rec = dict(_ROWS.get(rid) or {})
                    sp = rec.get("src_path") or ""
                    if not sp or not os.path.isfile(sp):
                        return
                    dead, msg = mumu.check_xml_auth404(sp, px_bal)
                    if dead:
                        mumu._move_unique(sp, dead_dir)
                        with _LOCK:
                            if rid in _ROWS:
                                _ROWS[rid]["status"] = "error"
                                _ROWS[rid]["error"] = msg
                    else:
                        with _LOCK:
                            if rid in _ROWS:
                                _ROWS[rid]["status"] = "pending"
                                _ROWS[rid]["error"] = ""
                    with cnt_lock:
                        done_cnt += 1
                        if dead:
                            dead_cnt += 1
                        else:
                            alive_cnt += 1
                        if done_cnt % 100 == 0 or done_cnt == len(targets):
                            _log(f"🧹 คัดกรอง: {done_cnt}/{len(targets)} (ตาย AUTH_404: {dead_cnt} · เหลือเข้า MuMu: {alive_cnt})")

                try:
                    with concurrent.futures.ThreadPoolExecutor(max_workers=24) as pool:
                        futs = [pool.submit(_check_one, rid) for rid in targets]
                        for f in futs:
                            f.result()
                    _log(f"✅ คัดกรองเสร็จ: ตาย AUTH_404 {dead_cnt} ไฟล์ (ย้ายเข้า _dead_404/) · เหลือพร้อมเข้า MuMu {alive_cnt} ไฟล์")
                finally:
                    _ACTIVE[0] = False

            threading.Thread(target=_scan_batch, daemon=True).start()
            self._send(200, json.dumps({"ok": True, "total": len(targets)}).encode("utf-8"))
            return

        if p == "/api/revive_api":
            if _ACTIVE[0]:
                self._send(200, json.dumps({"ok": False, "err": "กำลังทำงานอยู่แล้ว"}).encode("utf-8"))
                return
            _sync_from_mumu_in()
            with _LOCK:
                targets = [
                    r["id"] for r in _ROWS.values()
                    if r.get("status") in ("pending", "error") and os.path.isfile(r.get("src_path") or "")
                ]
            if not targets:
                self._send(200, json.dumps({"ok": False, "err": "ไม่มีไฟล์ .xml ในคิว"}).encode("utf-8"))
                return
            _STOP_EV.clear()
            _ACTIVE[0] = True
            px_state = _read_proxy_state()
            px_pool = []
            if px_state["enabled"] and os.path.isfile(src_cfg.PROXY_LIST_PATH):
                px_pool = runner.load_proxy_pool(src_cfg.PROXY_LIST_PATH)
            px_bal = web_app._ProxyBalancer(px_pool, cooldown_sec=10.0) if px_pool else None
            _log(f"⚡ เริ่มชุบผ่าน API ทันที {len(targets)} ไฟล์ (Trident + cc/guestCookie · Proxy={len(px_pool)} IP · 24 workers)...")

            def _revive_batch():
                ok_cnt = 0
                dead_cnt = 0
                mumu_cnt = 0
                done_cnt = 0
                cnt_lock = threading.Lock()
                done_dir = os.path.join(mumu.MUMU_IN_DIR, "_done")
                dead_dir = os.path.join(mumu.MUMU_IN_DIR, "_dead_404")

                def _one(rid: str):
                    nonlocal ok_cnt, dead_cnt, mumu_cnt, done_cnt
                    if _STOP_EV.is_set():
                        return
                    with _LOCK:
                        rec = dict(_ROWS.get(rid) or {})
                    sp = rec.get("src_path") or ""
                    if not sp or not os.path.isfile(sp):
                        return
                    st_kind, msg, detail = mumu.revive_xml_via_api(sp, rec["filename"], px_bal)
                    if st_kind == "ok":
                        mumu._move_unique(sp, done_dir)
                        with _LOCK:
                            if rid in _ROWS:
                                _ROWS[rid]["status"] = "done"
                                _ROWS[rid]["serial"] = "API"
                                _ROWS[rid]["error"] = ""
                                if detail:
                                    _ROWS[rid]["rsn"] = detail.get("rsn", "")
                                    _ROWS[rid]["level"] = detail.get("level", 0)
                                    _ROWS[rid]["ruby"] = detail.get("ruby", 0)
                                    _ROWS[rid]["help_path"] = detail.get("help_path", "")
                    elif st_kind == "dead":
                        mumu._move_unique(sp, dead_dir)
                        with _LOCK:
                            if rid in _ROWS:
                                _ROWS[rid]["status"] = "error"
                                _ROWS[rid]["serial"] = "API"
                                _ROWS[rid]["error"] = msg
                    else:
                        with _LOCK:
                            if rid in _ROWS:
                                _ROWS[rid]["status"] = "pending"
                                _ROWS[rid]["error"] = ""
                    with cnt_lock:
                        done_cnt += 1
                        if st_kind == "ok":
                            ok_cnt += 1
                        elif st_kind == "dead":
                            dead_cnt += 1
                        else:
                            mumu_cnt += 1
                        if done_cnt % 50 == 0 or done_cnt == len(targets):
                            _log(f"⚡ ชุบ API: {done_cnt}/{len(targets)} (สำเร็จ: {ok_cnt} · ตาย 401: {dead_cnt} · เหลือเข้า MuMu: {mumu_cnt})")

                try:
                    with concurrent.futures.ThreadPoolExecutor(max_workers=24) as pool:
                        futs = [pool.submit(_one, rid) for rid in targets]
                        for f in futs:
                            f.result()
                    _log(f"🏁 ชุบ API เสร็จ: สำเร็จ {ok_cnt} ไฟล์ (-> help-xml/) · ตาย {dead_cnt} ไฟล์ (-> _dead_404/) · เหลือเข้า MuMu {mumu_cnt} ไฟล์")
                finally:
                    _ACTIVE[0] = False

            threading.Thread(target=_revive_batch, daemon=True).start()
            self._send(200, json.dumps({"ok": True, "total": len(targets)}).encode("utf-8"))
            return

        if p == "/api/start":
            if _ACTIVE[0]:
                self._send(200, json.dumps({"ok": False, "err": "กำลังทำงานอยู่แล้ว"}).encode("utf-8"))
                return
            adb_mode = str(body.get("adb_mode") or "auto")
            devs = mumu.discover_mumu_devices(mode=adb_mode)
            req_devs = body.get("devices")
            if isinstance(req_devs, list) and req_devs:
                allowed = set(str(x) for x in req_devs)
                picked = [d for d in devs if d in allowed]
                if picked:
                    devs = picked
            if not devs:
                self._send(200, json.dumps({"ok": False, "err": "ไม่พบจอ MuMu ADB — เปิด MuMu หรือเลือกจอที่ต้องการก่อน"}).encode("utf-8"))
                return
            run_all = bool(body.get("all", False))
            wait_manual = bool(body.get("wait_manual", False))
            wait_sec = max(30, min(600, int(body.get("wait_sec") or 120)))
            black_timeout = max(0, int(body.get("black_screen_timeout") if "black_screen_timeout" in body else 8))
            max_net_swaps = max(1, min(20, int(body.get("max_net_swaps") or 5)))
            claim_7day = bool(body.get("claim_7day", False))
            fast_pull = bool(body.get("fast_pull_on_refresh", True)) and not claim_7day
            skip_auth404 = bool(body.get("skip_auth404", True))
            direct_only = bool(body.get("direct_game_only", False))
            _sync_from_mumu_in()
            with _LOCK:
                targets = [
                    r["id"] for r in _ROWS.values()
                    if (run_all or r.get("status") in ("pending", "error")) and os.path.isfile(r.get("src_path") or "")
                ]
                for rid in targets:
                    _ROWS[rid]["status"] = "pending"
                    _ROWS[rid]["error"] = ""
            if not targets:
                self._send(200, json.dumps({"ok": False, "err": "ไม่มีไฟล์ .xml ในคิว"}).encode("utf-8"))
                return

            _STOP_EV.clear()
            _ACTIVE[0] = True
            px_state = _read_proxy_state()
            px_pool = []
            if px_state["enabled"] and not direct_only:
                if os.path.isfile(src_cfg.PROXY_LIST_PATH):
                    px_pool = runner.load_proxy_pool(src_cfg.PROXY_LIST_PATH)
                if not px_pool:
                    _log("⚠️ เปิดใช้ Proxy อยู่แต่ยังไม่มี Proxy ในรายการ — จะล้าง Proxy บน MuMu แล้วเข้าตรง")
            else:
                for s in devs:
                    mumu._clear_mumu_proxy(s)
            px_bal = web_app._ProxyBalancer(px_pool, cooldown_sec=10.0) if px_pool else None
            _log(f"🚀 เริ่มเข้าเกม MuMu {len(targets)} ไฟล์ บน {len(devs)} จอ ({', '.join(devs)}) | Direct={direct_only} | จอดำ={black_timeout}s | 7day={claim_7day}")

            def _batch():
                if px_state["enabled"] and not direct_only and px_pool:
                    try:
                        specs = proxy_bridge.parse_proxy_list(open(src_cfg.PROXY_LIST_PATH, "r", encoding="utf-8", errors="replace").read())
                        if specs:
                            chk = proxy_bridge.test_proxy_list(specs[:3], max_workers=min(3, len(specs)))
                            alive = sum(1 for r in chk if r.get("ok"))
                            if alive == 0:
                                _log("❌ คำเตือน: Proxy ทดสอบไม่ผ่าน (เช็ก Username/Password หรือเปิด Direct IP)")
                            else:
                                _log(f"🌐 Webshare/Proxy พร้อมใช้งาน ({alive}/{len(chk)} ตัวอย่างผ่าน · พูล {len(specs)} IP)")
                    except Exception:
                        pass
                q_ids: queue.Queue[str] = queue.Queue()
                for rid in targets:
                    q_ids.put(rid)
                px_idx = [0]

                def _w(serial: str):
                    while not _STOP_EV.is_set():
                        try:
                            rid = q_ids.get_nowait()
                        except queue.Empty:
                            return
                        with _LOCK:
                            rec = dict(_ROWS.get(rid) or {})
                            if not rec:
                                continue
                            _ROWS[rid]["status"] = "running"
                            _ROWS[rid]["serial"] = serial
                        detail: dict = {}
                        ok, msg = mumu._process_one_on_mumu(
                            serial, rec["src_path"], rec["filename"],
                            wait_sec=wait_sec, wait_manual=wait_manual,
                            proxy_pool=px_pool, proxy_bal=px_bal, proxy_idx=px_idx,
                            save_lock=_SAVE_LOCK, log_fn=_log, stop_ev=_STOP_EV, detail_out=detail,
                            black_screen_timeout=black_timeout, max_net_swaps=max_net_swaps,
                            claim_7day=claim_7day, direct_only=direct_only,
                            fast_pull_on_refresh=fast_pull, skip_auth404=skip_auth404,
                        )
                        with _LOCK:
                            if rid in _ROWS:
                                _ROWS[rid]["status"] = "done" if ok else "error"
                                _ROWS[rid]["error"] = "" if ok else msg
                                if detail:
                                    _ROWS[rid]["rsn"] = detail.get("rsn", "")
                                    _ROWS[rid]["level"] = detail.get("level", 0)
                                    _ROWS[rid]["ruby"] = detail.get("ruby", 0)
                                    _ROWS[rid]["help_path"] = detail.get("help_path", "")
                        if ok:
                            mumu._move_unique(rec["src_path"], os.path.join(mumu.MUMU_IN_DIR, "_done"))
                            _log(f"[{serial}] ✅ {rec['filename']}: {msg}")
                        elif "AUTH_404" in msg:
                            mumu._move_unique(rec["src_path"], os.path.join(mumu.MUMU_IN_DIR, "_dead_404"))
                            _log(f"[{serial}] 🧹 {rec['filename']}: {msg}")
                        else:
                            _log(f"[{serial}] ❌ {rec['filename']}: {msg}")

                try:
                    ts = [threading.Thread(target=_w, args=(s,), daemon=True) for s in devs]
                    for t in ts:
                        t.start()
                    for t in ts:
                        t.join()
                    _log("🏁 จบคิว MuMu Revive แล้ว")
                finally:
                    _ACTIVE[0] = False

            threading.Thread(target=_batch, daemon=True).start()
            self._send(200, json.dumps({"ok": True, "started": len(targets), "devices": len(devs)}).encode("utf-8"))
            return

        self._send(404, b"not found", "text/plain")


class _ReusableHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8775)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()
    os.makedirs(web_app.HELP_XML_DIR, exist_ok=True)
    os.makedirs(mumu.MUMU_IN_DIR, exist_ok=True)
    srv = _ReusableHTTPServer(("127.0.0.1", args.port), Handler)
    url = f"http://127.0.0.1:{args.port}"
    print(f"[MuMu Revive Web] {url}", flush=True)

    def _boot_bg():
        try:
            _sync_backbone_on_boot()
        except Exception:
            pass
        try:
            _sync_from_mumu_in(force=True)
        except Exception:
            pass

    threading.Thread(target=_boot_bg, daemon=True).start()
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
