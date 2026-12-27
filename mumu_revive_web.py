# -*- coding: utf-8 -*-
"""Standalone Lightweight Web UI for MuMu ADB XML Reviver (`MUMU_REVIVE_WEB.bat`).

Drag & drop `.zip` / `.xml` / folders, configure Proxy Pool / Bridge, launch
multiple MuMu emulators in parallel, and export revived XMLs with original
filenames into `help-xml/`.
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import os
import queue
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


def _webshare_auth_path() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(src_cfg.PROXY_LIST_PATH)), "webshare_auth.json")


def _load_webshare_auth() -> dict:
    try:
        with open(_webshare_auth_path(), "r", encoding="utf-8") as fh:
            d = json.load(fh)
            if isinstance(d, dict):
                return {
                    "username": str(d.get("username") or ""),
                    "password": str(d.get("password") or ""),
                    "api_key": str(d.get("api_key") or ""),
                }
    except Exception:
        pass
    return {"username": "", "password": "", "api_key": ""}


def _save_webshare_auth(username: str, password: str, api_key: str = "") -> None:
    p = _webshare_auth_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    cur = _load_webshare_auth()
    data = {
        "username": username.strip(),
        "password": password.strip(),
        "api_key": api_key.strip() if api_key is not None else cur.get("api_key", ""),
    }
    with open(p, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)


def _normalize_proxy_text(raw_text: str, username: str = "", password: str = "") -> Tuple[str, str, str]:
    """Normalize proxy lines and inject Webshare/default Username + Password cleanly."""
    u = (username or "").strip()
    pw = (password or "").strip()
    raw_lines = [
        ln.strip() for ln in (raw_text or "").splitlines()
        if ln.strip() and not ln.strip().startswith(("#", ";"))
    ]
    # Support pasting Webshare Username + Password as 2 plain lines in the proxy box
    if not u and not pw and len(raw_lines) == 2 and all((":" not in ln and "." not in ln and " " not in ln) for ln in raw_lines):
        u, pw = raw_lines[0], raw_lines[1]
        raw_lines = []

    parsed_pairs = [(ln, proxy_bridge.parse_proxy_line(ln)) for ln in raw_lines]
    # Drop leftover plain non-proxy lines (like old pasted username/password) if we have auth
    if u and pw and all(sp is None for _, sp in parsed_pairs):
        parsed_pairs = []

    if not parsed_pairs and u and pw:
        uq, pq = quote(u, safe="-._~"), quote(pw, safe="-._~")
        return f"http://{uq}:{pq}@p.webshare.io:80\n", u, pw

    out_lines: List[str] = []
    for ln, spec in parsed_pairs:
        if spec is None:
            continue
        if not spec.user and u and pw:
            uq, pq = quote(u, safe="-._~"), quote(pw, safe="-._~")
            out_lines.append(f"{spec.scheme}://{uq}:{pq}@{spec.host}:{spec.port}")
        else:
            out_lines.append(ln)
    return ("\n".join(out_lines) + ("\n" if out_lines else "")), u, pw


def _read_proxy_state() -> dict:
    proxy_bridge.ensure_default_files()
    cfg = proxy_bridge.load_proxy_settings()
    ws = _load_webshare_auth()
    txt = ""
    try:
        with open(src_cfg.PROXY_LIST_PATH, "r", encoding="utf-8", errors="replace") as fh:
            txt = fh.read()
    except OSError:
        pass
    specs = proxy_bridge.parse_proxy_list(txt)
    return {
        "enabled": cfg.get("enabled", "0") in ("1", "true", "yes"),
        "rotation": cfg.get("rotation", "per_reroll"),
        "text": txt,
        "count": len(specs),
        "username": ws.get("username", ""),
        "password": ws.get("password", ""),
        "api_key": ws.get("api_key", ""),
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
    return dict(rec)


def _sync_from_mumu_in() -> None:
    os.makedirs(mumu.MUMU_IN_DIR, exist_ok=True)
    with _LOCK:
        known = {os.path.abspath(r["src_path"]) for r in _ROWS.values() if r.get("src_path")}
    for fn in sorted(os.listdir(mumu.MUMU_IN_DIR)):
        fp = os.path.join(mumu.MUMU_IN_DIR, fn)
        if not os.path.isfile(fp) or not fn.lower().endswith(".xml"):
            continue
        if os.path.abspath(fp) in known:
            continue
        try:
            txt = open(fp, "r", encoding="utf-8", errors="replace").read()
            parsed = web_app._parse_pref_xml(txt)
            if not parsed:
                continue
            rid = f"mw_{int(time.time()*1000)}_{uuid.uuid4().hex[:6]}"
            with _LOCK:
                _ROWS[rid] = {
                    "id": rid, "filename": fn, "src_path": fp, "help_path": "",
                    "udid": parsed["udid"], "serial": "", "rsn": "", "level": 0, "ruby": 0,
                    "status": "pending", "error": "", "saved_at": os.path.getmtime(fp),
                }
        except Exception:
            pass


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
  button{border:0;border-radius:10px;padding:9px 14px;font-weight:700;font-size:13px;cursor:pointer;background:var(--acc);color:#fff}
  button.ghost{background:#f1f5f9;color:#0f172a;border:1px solid #cbd5e1}
  button.ok{background:#16a34a}button.warn{background:#b45309}button.danger{background:#dc2626}
  .row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
  .muted{color:var(--mut);font-size:12px}
  label.sw{display:inline-flex;align-items:center;gap:8px;font-size:13px;cursor:pointer;user-select:none}
  pre.log{margin:0;height:230px;overflow:auto;background:#0b1120;color:#e2e8f0;padding:12px;border-radius:10px;font-size:12px;line-height:1.45;font-family:ui-monospace,Consolas,monospace}
  table{width:100%;border-collapse:collapse;font-size:13px}
  th{text-align:left;padding:9px 8px;color:var(--mut);font-size:12px;border-bottom:1px solid var(--line)}
  td{padding:8px;border-bottom:1px solid #f1f5f9;vertical-align:middle}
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
      </div>

      <div class="card">
        <div class="row" style="justify-content:space-between;margin-bottom:8px">
          <h2 style="margin:0">2) ช่องใส่ Proxy / Webshare</h2>
          <label class="sw"><input type="checkbox" id="px-on"><span>เปิดใช้ Proxy บน MuMu</span></label>
        </div>
        <div class="row" style="margin-bottom:8px;gap:8px">
          <div style="flex:1;min-width:140px">
            <div class="muted" style="margin-bottom:3px">Username (Webshare)</div>
            <input type="text" id="px-user" placeholder="เช่น leonardxz หรือ leonardxz-rotate">
          </div>
          <div style="flex:1;min-width:140px">
            <div class="muted" style="margin-bottom:3px">Password (Webshare)</div>
            <input type="text" id="px-pass" placeholder="เช่น lwzsgbketexh">
          </div>
        </div>
        <div class="row" style="margin-bottom:8px;gap:6px">
          <input type="text" id="ws-key" style="flex:1" placeholder="วางลิงก์ Download ของ Webshare (https://proxy.webshare.io/...) หรือ API Token">
          <button class="ghost" onclick="syncWebshare()">☁ ดึง Webshare</button>
        </div>
        <textarea id="px-txt" rows="4" placeholder="วาง Proxy 1 บรรทัดต่อ 1 ตัว (หรือปล่อยว่างถ้าใส่แค่ Username/Password ด้านบน ระบบจะใช้ p.webshare.io:80 ให้อัตโนมัติ):&#10;198.23.239.134:6540&#10;123.45.67.89:8080:user:pass&#10;http://user:pass@ip:port&#10;socks5://user:pass@ip:port"></textarea>
        <div class="row" style="margin-top:8px;justify-content:space-between">
          <span class="muted" id="px-msg">ใส่ Username + Password + IP:Port (หรือปล่อยช่อง IP ว่างเพื่อใช้ Rotating p.webshare.io:80)</span>
          <div class="row" style="gap:6px">
            <button class="ghost" onclick="testProxy()">🧪 ทดสอบ Proxy</button>
            <button class="ghost" onclick="saveProxy()">💾 บันทึก Proxy</button>
          </div>
        </div>
      </div>

      <div class="card">
        <h2>3) เริ่มเข้าเกม MuMu</h2>
        <div class="row" style="margin-bottom:10px;justify-content:space-between">
          <label class="sw"><input type="checkbox" id="wait-manual"><span>ถ้ารหัส 401/authfail ให้หยุดรอเรากดล็อกอินเองบนจอ MuMu</span></label>
          <div class="row" style="gap:6px"><span class="muted">Timeout (วินาที):</span><input id="wait-sec" type="number" value="120" min="30" max="600" style="width:82px"></div>
        </div>
        <div class="row">
          <button style="flex:2" onclick="startRun(false)">▶ เริ่มชุบเข้าเกม MuMu</button>
          <button class="warn" onclick="stopRun()">⏹ หยุด</button>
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
    <div class="row" style="justify-content:space-between;margin-bottom:10px">
      <h2 style="margin:0">รายการไฟล์ (<span id="tbl-cnt">0</span>) → เก็บที่ <code id="help-dir">help-xml/</code></h2>
      <button class="ghost" onclick="loadState()">↻ รีเฟรช</button>
    </div>
    <div style="overflow:auto">
      <table>
        <thead><tr><th>ไฟล์ (ชื่อเดิม)</th><th>จอ MuMu</th><th>ข้อมูลไอดี</th><th>สถานะ</th><th>.xml</th><th></th></tr></thead>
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
dz.addEventListener('drop', e => { if (e.dataTransfer?.files?.length) handleFiles(e.dataTransfer.files); });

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
  document.getElementById('px-txt').value = p.text || '';
  document.getElementById('px-on').checked = !!p.enabled;
  if (document.getElementById('px-user')) document.getElementById('px-user').value = p.username || '';
  if (document.getElementById('px-pass')) document.getElementById('px-pass').value = p.password || '';
  if (document.getElementById('ws-key') && p.api_key) document.getElementById('ws-key').value = p.api_key;
  const b = document.getElementById('px-badge');
  b.textContent = `Proxy: ${p.count||0} (${p.enabled?'เปิด':'ปิด'})`;
  b.className = 'pill ' + (p.enabled && p.count ? 'g' : 'b');
}
function _pxPayload(){
  return {
    text: document.getElementById('px-txt').value,
    username: document.getElementById('px-user')?.value || '',
    password: document.getElementById('px-pass')?.value || '',
    api_key: document.getElementById('ws-key')?.value || '',
    enabled: document.getElementById('px-on').checked,
  };
}
async function saveProxy(){
  const r = await API.post('/api/proxy', _pxPayload());
  document.getElementById('px-msg').textContent = r.ok ? `💾 บันทึกแล้ว (${r.count||0} IP · ${r.enabled?'เปิด':'ปิด'})` : ('❌ ' + r.err);
  document.getElementById('px-msg').style.color = r.ok && r.count ? '' : '#dc2626';
  loadProxy();
}
async function testProxy(){
  document.getElementById('px-msg').textContent = '⏳ กำลังทดสอบ Proxy...';
  document.getElementById('px-msg').style.color = '';
  const r = await API.post('/api/proxy/test', _pxPayload());
  if (!r.ok){ document.getElementById('px-msg').textContent = '❌ ' + (r.err||'ทดสอบไม่สำเร็จ'); document.getElementById('px-msg').style.color='#dc2626'; return; }
  const alive = r.alive||0, total = r.total||0;
  document.getElementById('px-msg').textContent = alive > 0
    ? `✅ ใช้งานได้ ${alive}/${total} IP (${(r.ips||[]).join(', ')})`
    : (r.hint || `❌ Proxy ตาย/ปฏิเสธทั้งหมด (0/${total}) — วางรายการ IP:Port จาก Webshare หรือเช็ก Username/Password`);
  document.getElementById('px-msg').style.color = alive > 0 ? '#16a34a' : '#dc2626';
}
async function syncWebshare(){
  const key = (document.getElementById('ws-key')?.value || '').trim();
  if (!key){ document.getElementById('px-msg').textContent = '❌ กรุณาใส่ Webshare API Token ก่อน'; return; }
  document.getElementById('px-msg').textContent = '☁ กำลังดึงรายการ Proxy จาก Webshare...';
  const r = await API.post('/api/proxy/webshare', {api_key: key, enabled: document.getElementById('px-on').checked});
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
    wait_manual: !!document.getElementById('wait-manual').checked,
    wait_sec: parseInt(document.getElementById('wait-sec').value||'120',10)||120,
  });
  document.getElementById('status').textContent = r.ok ? `🚀 กำลังรัน ${r.started} ไฟล์บน ${r.devices} จอ...` : ('❌ ' + (r.err||r.msg));
  loadState();
}
async function stopRun(){ await API.post('/api/stop',{}); document.getElementById('status').textContent='⏹ ส่งคำสั่งหยุดแล้ว'; }
async function clearAll(){ if(confirm('ล้างคิวทั้งหมด?')){ await API.post('/api/clear',{}); loadState(); } }
async function delOne(id){ await API.post('/api/delete',{id}); loadState(); }
async function openDir(k){ await API.post('/api/open_dir',{kind:k}); }

const esc = s => String(s==null?'':s).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
let _sig = '';
async function loadState(){
  const d = await API.get('/api/state').catch(()=>null);
  if (!d) return;
  const rows = d.rows || [], logs = d.logs || [];
  document.getElementById('q-cnt').textContent = `${rows.length} ไฟล์`;
  document.getElementById('tbl-cnt').textContent = rows.length;
  if (d.help_dir) document.getElementById('help-dir').textContent = d.help_dir;
  const sig = [rows.length, d.active?1:0, logs.length, rows.map(r=>`${r.id}:${r.status}:${r.serial}:${r.rsn}:${r.level}:${r.ruby}:${r.error}`).join(',')].join('|');
  if (sig === _sig) return;
  _sig = sig;
  const stC = s => s==='done'?'g':(s==='running'?'b':(s==='error'?'r':'y'));
  const stL = s => ({done:'✔ สำเร็จ', running:'⏳ กำลังเข้าเกม', error:'✗ ไม่ผ่าน', pending:'⏸ รอคิว'}[s]||s);
  document.getElementById('tbody').innerHTML = rows.map(r => `<tr>
    <td><b>${esc(r.filename)}</b></td>
    <td><span class="muted">${esc(r.serial||'-')}</span></td>
    <td>${r.rsn ? `<b>${esc(r.rsn)}</b> <span class="muted">LV${r.level||0} · 💎 ${r.ruby||0}</span>` : '<span class="muted">-</span>'}</td>
    <td><span class="pill ${stC(r.status)}">${stL(r.status)}</span>${r.error?`<div class="muted" style="color:#dc2626">${esc(r.error)}</div>`:''}</td>
    <td>${r.help_path?`<a class="pill g" href="/api/xml?id=${encodeURIComponent(r.id)}">⬇</a>`:'-'}</td>
    <td><button class="danger" style="padding:3px 8px;font-size:11px" onclick="delOne('${encodeURIComponent(r.id)}')">🗑</button></td>
  </tr>`).join('') || '<tr><td colspan="6" class="muted" style="text-align:center;padding:18px">ยังไม่มีไฟล์ — ลาก .zip หรือ .xml ลงด้านบน</td></tr>';
  const le = document.getElementById('logs');
  le.textContent = logs.length ? logs.join('\n') : 'พร้อมทำงาน — โยนไฟล์ .zip / .xml แล้วกด "▶ เริ่มชุบเข้าเกม MuMu"';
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
            _sync_from_mumu_in()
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
            raw_text = str(body.get("text") or "")
            u = str(body.get("username") or "")
            pw = str(body.get("password") or "")
            ak = str(body.get("api_key") or "")
            enabled = bool(body.get("enabled", False))
            try:
                norm_text, nu, npw = _normalize_proxy_text(raw_text, u, pw)
                _save_webshare_auth(nu, npw, ak)
                proxy_bridge.save_proxy_settings({"enabled": "1" if enabled else "0"}, proxy_list_text=norm_text)
                if enabled:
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
            raw_text = str(body.get("text") or "")
            u = str(body.get("username") or "")
            pw = str(body.get("password") or "")
            try:
                norm_text, _, _ = _normalize_proxy_text(raw_text, u, pw)
                specs = proxy_bridge.parse_proxy_list(norm_text)
                if not specs:
                    self._send(200, json.dumps({"ok": False, "err": "ยังไม่มี Proxy ในช่อง (ใส่ IP:Port หรือ Username+Password ของ Webshare)"}).encode("utf-8"))
                    return
                results = proxy_bridge.test_proxy_list(specs, max_workers=min(8, len(specs)))
                ok_res = [r for r in results if r.get("ok")]
                ips = [str(r.get("ip") or "") for r in ok_res[:3] if r.get("ip")]
                hint = ""
                for r in results:
                    st_lbl = f"✅ {r.get('ip')} ({r.get('latency_ms')}ms)" if r.get("ok") else f"❌ {r.get('error') or 'fail'}"
                    _log(f"[ProxyTest] {r.get('proxy')}: {st_lbl}")
                    if not r.get("ok") and "407" in str(r.get("error") or "") and not hint:
                        hint = "❌ Webshare ปฏิเสธ (407): แพ็กเกจ Free/Static ต้องวางรายการ IP:Port จากหน้า Webshare -> Proxy List (หรือลิงก์ Download) ด้านล่างด้วย ใช้ p.webshare.io:80 อย่างเดียวไม่ได้"
                self._send(200, json.dumps({"ok": True, "alive": len(ok_res), "total": len(results), "ips": ips, "hint": hint, "results": results}).encode("utf-8"))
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
                    ws_cur = _load_webshare_auth()
                    norm_text, nu, npw = _normalize_proxy_text(raw_dl, ws_cur.get("username", ""), ws_cur.get("password", ""))
                    proxies = [ln for ln in norm_text.splitlines() if ln.strip()]
                else:
                    proxies = runner.sync_webshare_proxies(ak, out_path="")
                    ws_cur = _load_webshare_auth()
                    nu, npw = ws_cur.get("username", ""), ws_cur.get("password", "")
                    norm_text = "\n".join(proxies) + ("\n" if proxies else "")
                _save_webshare_auth(nu, npw, ak)
                proxy_bridge.save_proxy_settings({"enabled": "1" if enabled else "0"}, proxy_list_text=norm_text)
                if enabled and proxies:
                    proxy_bridge.start_proxy_watchdog(interval=15)
                st = _read_proxy_state()
                _log(f"[Webshare] ☁ ดึงสำเร็จ {len(proxies)} IP")
                self._send(200, json.dumps({"ok": True, **st}).encode("utf-8"))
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
            if px_state["enabled"]:
                src_p, _ = web_app._resolve_proxy_source()
                if src_p and os.path.isfile(src_p):
                    px_pool = runner.load_proxy_pool(src_p)
                if not px_pool:
                    _log("⚠️ เปิดใช้ Proxy อยู่แต่ยังไม่มี Proxy ในรายการ — จะล้าง Proxy บน MuMu แล้วเข้าตรง")
            else:
                for s in devs:
                    mumu._clear_mumu_proxy(s)
            px_bal = web_app._ProxyBalancer(px_pool, cooldown_sec=10.0) if px_pool else None
            _log(f"🚀 เริ่มเข้าเกม MuMu {len(targets)} ไฟล์ บน {len(devs)} จอ ({', '.join(devs)})")

            def _batch():
                if px_state["enabled"] and px_pool:
                    try:
                        specs = proxy_bridge.parse_proxy_list(px_state.get("text") or "")
                        if specs:
                            chk = proxy_bridge.test_proxy_list(specs[:6], max_workers=min(6, len(specs)))
                            alive = sum(1 for r in chk if r.get("ok"))
                            if alive == 0:
                                _log("❌ คำเตือน: Proxy ทุกตัวในช่องทดสอบไม่ผ่าน (อาจหมดโควต้า/ตาย) — เกมอาจขึ้น Unknown error (ปิด Proxy หรือเปลี่ยน IP ใหม่)")
                            else:
                                _log(f"🌐 ทดสอบ Proxy ผ่าน {alive}/{len(chk)} ตัว")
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


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8775)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()
    os.makedirs(web_app.HELP_XML_DIR, exist_ok=True)
    os.makedirs(mumu.MUMU_IN_DIR, exist_ok=True)
    _sync_from_mumu_in()
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    url = f"http://127.0.0.1:{args.port}"
    print(f"[MuMu Revive Web] {url}", flush=True)
    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
