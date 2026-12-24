# -*- coding: utf-8 -*-
"""LEONARD Local Key Manager Web Dashboard (http://127.0.0.1:8788).

Manages Offline Ed25519 LEONARD-... keys stored in `private_keygen/keys_db.json`:
  - Create new HWID-locked keys with quick hour presets or custom hours
  - Search & filter history with live status & remaining countdown
  - Edit customer note, re-issue/extend (+hours) for same HWID, copy key, delete record
  - Auto-imports legacy lines from `private_keygen/issued_keys.log`
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import sys
import threading
import time
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import make_key as mk

DB_PATH = os.path.join(mk.KEY_DIR, "keys_db.json")
DB_LOCK = threading.Lock()


def _db_load() -> list[dict]:
    mk.ensure_keypair()
    if os.path.isfile(DB_PATH):
        try:
            with open(DB_PATH, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, list):
                return data
        except Exception:
            pass
    # Auto-import from issued_keys.log on first run
    items: list[dict] = []
    if os.path.isfile(mk.LOG_PATH):
        pat = re.compile(
            r"^\[([^\]]+)\]\s+hwid=(\S+)\s+hours=([0-9.]+)\s+exp=(.+?)\s+note=(.*?)\s+key=(LEONARD-\S+)\s*$"
        )
        try:
            with open(mk.LOG_PATH, "r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    m = pat.match(line.strip())
                    if not m:
                        continue
                    created_s, hwid, hrs_s, exp_s, note_r, key = m.groups()
                    try:
                        created_ts = int(datetime.datetime.strptime(created_s, "%Y-%m-%d %H:%M:%S").timestamp())
                    except Exception:
                        created_ts = int(time.time())
                    try:
                        exp_ts = int(datetime.datetime.strptime(exp_s, "%Y-%m-%d %H:%M:%S").timestamp())
                    except Exception:
                        exp_ts = created_ts + int(float(hrs_s) * 3600)
                    note = note_r.strip().strip("'\"")
                    items.append({
                        "id": uuid.uuid4().hex[:10],
                        "key": key,
                        "hwid": hwid,
                        "hours": float(hrs_s),
                        "note": note,
                        "created_at": created_ts,
                        "expires_at": exp_ts,
                    })
        except Exception:
            pass
    if items:
        _db_save(items)
    return items


def _db_save(items: list[dict]) -> None:
    os.makedirs(mk.KEY_DIR, exist_ok=True)
    tmp = DB_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(items, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, DB_PATH)


HTML_PAGE = r"""<!doctype html>
<html lang="th">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>LEONARD Key Manager</title>
<style>
  :root{
    --bg:#0b0e14;--card:#111622;--card2:#0f131c;--line:#1e293b;--line2:#263246;
    --txt:#f1f5f9;--mut:#94a3b8;--acc:#3b82f6;--grn:#22c55e;--ylw:#facc15;--red:#ef4444;
  }
  *{box-sizing:border-box}
  body{margin:0;font-family:"Segoe UI",system-ui,-apple-system,sans-serif;background:var(--bg);color:var(--txt);padding:20px}
  .wrap{max-width:1200px;margin:0 auto}
  header{display:flex;justify-content:space-between;align-items:center;gap:12px;margin-bottom:18px;flex-wrap:wrap}
  .brand{display:flex;align-items:center;gap:10px}
  .logo{width:38px;height:38px;border-radius:10px;background:linear-gradient(135deg,#3b82f6,#8b5cf6);display:grid;place-items:center;font-size:20px;box-shadow:0 6px 20px rgba(59,130,246,.35)}
  h1{margin:0;font-size:20px;font-weight:800;letter-spacing:.01em}
  .sub{font-size:12px;color:var(--mut)}
  .stats{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin-bottom:16px}
  @media(max-width:760px){.stats{grid-template-columns:repeat(2,1fr)}}
  .stat{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px 14px}
  .stat .v{font-size:24px;font-weight:800;font-family:ui-monospace,Consolas,monospace}
  .stat .k{font-size:11.5px;color:var(--mut);margin-top:2px}
  .stat.ok .v{color:var(--grn)} .stat.exp .v{color:var(--red)} .stat.all .v{color:#60a5fa} .stat.pub .v{font-size:13px;color:var(--ylw);word-break:break-all;margin-top:4px}
  .card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px;margin-bottom:16px}
  .card h2{margin:0 0 12px;font-size:15px;font-weight:700;display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap}
  .grid{display:grid;grid-template-columns:1.4fr .8fr 1.2fr auto;gap:10px;align-items:end}
  @media(max-width:900px){.grid{grid-template-columns:1fr 1fr}}
  label{display:block;font-size:11.5px;color:var(--mut);margin-bottom:5px;font-weight:600}
  input{width:100%;background:#0b0e14;border:1px solid var(--line2);color:var(--txt);border-radius:9px;padding:9px 11px;font-size:13px;outline:none}
  input:focus{border-color:var(--acc);box-shadow:0 0 0 3px rgba(59,130,246,.2)}
  .mono{font-family:ui-monospace,Consolas,monospace}
  button{background:var(--acc);color:#fff;border:none;border-radius:9px;padding:9px 15px;font-size:13px;font-weight:700;cursor:pointer;transition:.15s}
  button:hover{filter:brightness(1.1)}
  button.sec{background:#1e293b;color:#cbd5e1;font-weight:600;padding:6px 10px;font-size:12px}
  button.grn{background:#16a34a}
  button.red{background:#dc2626;padding:6px 10px;font-size:12px}
  .presets{display:flex;gap:6px;flex-wrap:wrap;margin-top:10px}
  .presets button{background:#161e2e;border:1px solid var(--line2);color:#cbd5e1;padding:5px 10px;font-size:11.5px;font-weight:600;border-radius:999px}
  .presets button:hover{border-color:var(--acc);color:#fff}
  .newbox{margin-top:12px;padding:12px;border-radius:10px;background:#0a1912;border:1px solid #166534;display:none}
  .newbox .ktxt{font-family:ui-monospace,Consolas,monospace;font-size:12.5px;color:#4ade80;word-break:break-all;margin:6px 0}
  .toolbar{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
  .toolbar input{width:240px;padding:6px 10px;font-size:12.5px}
  table{width:100%;border-collapse:collapse;font-size:12.5px}
  th,td{padding:10px 8px;border-bottom:1px solid var(--line);text-align:left;vertical-align:middle}
  th{color:var(--mut);font-size:11.5px;font-weight:700;text-transform:uppercase;letter-spacing:.03em}
  tr:hover td{background:rgba(255,255,255,.02)}
  .pill{display:inline-block;padding:2px 9px;border-radius:999px;font-size:11px;font-weight:700}
  .pill.ok{background:#14532d;color:#4ade80}
  .pill.soon{background:#422006;color:#facc15}
  .pill.exp{background:#450a0a;color:#f87171}
  .key-short{max-width:210px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;display:inline-block;vertical-align:middle;color:#93c5fd}
  .acts{display:flex;gap:5px;flex-wrap:nowrap}
  .toast{position:fixed;bottom:20px;right:20px;background:#16a34a;color:#fff;padding:10px 16px;border-radius:10px;font-weight:700;font-size:13px;box-shadow:0 10px 30px rgba(0,0,0,.5);display:none;z-index:99}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="brand">
      <div class="logo">🔑</div>
      <div>
        <h1>LEONARD Key Manager</h1>
        <div class="sub">Offline Ed25519 Signed Keys · ล็อก HWID · กำหนดชั่วโมงหมดอายุ</div>
      </div>
    </div>
    <button class="sec" onclick="loadKeys()">↻ รีเฟรช</button>
  </header>

  <div class="stats">
    <div class="stat all"><div class="v" id="st-all">0</div><div class="k">คีย์ทั้งหมด</div></div>
    <div class="stat ok"><div class="v" id="st-ok">0</div><div class="k">ยังไม่หมดอายุ</div></div>
    <div class="stat exp"><div class="v" id="st-exp">0</div><div class="k">หมดอายุแล้ว</div></div>
    <div class="stat pub"><div class="k">Public Key (ใน LeonardAPI.exe)</div><div class="v mono" id="st-pub">...</div></div>
  </div>

  <div class="card">
    <h2>✨ สร้างคีย์ใหม่ (LEONARD-...)</h2>
    <div class="grid">
      <div>
        <label>HWID ของลูกค้า (16 ตัว เช่น 2220-1CF5-910C-6AE4)</label>
        <input id="in-hwid" class="mono" placeholder="2220-1CF5-910C-6AE4">
      </div>
      <div>
        <label>ระยะเวลา (ชั่วโมง)</label>
        <input id="in-hours" type="number" min="0.1" step="any" value="24">
      </div>
      <div>
        <label>ชื่อลูกค้า / หมายเหตุ</label>
        <input id="in-note" placeholder="เช่น คุณบีม (1 วัน)">
      </div>
      <button class="grn" onclick="createKey()">+ สร้างคีย์</button>
    </div>
    <div class="presets">
      <span style="font-size:11.5px;color:var(--mut);align-self:center;margin-right:4px">เลือกเวลาด่วน:</span>
      <button type="button" onclick="setH(1)">1 ชม.</button>
      <button type="button" onclick="setH(6)">6 ชม.</button>
      <button type="button" onclick="setH(12)">12 ชม.</button>
      <button type="button" onclick="setH(24)">1 วัน (24h)</button>
      <button type="button" onclick="setH(72)">3 วัน (72h)</button>
      <button type="button" onclick="setH(168)">7 วัน (168h)</button>
      <button type="button" onclick="setH(720)">30 วัน (720h)</button>
      <button type="button" onclick="setH(87600)">ถาวร (10 ปี)</button>
    </div>
    <div id="newbox" class="newbox">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
        <b style="color:#4ade80">✓ สร้างคีย์สำเร็จ!</b>
        <button class="grn" style="padding:5px 12px;font-size:12px" onclick="copyText(lastKey)">📋 คัดลอกคีย์</button>
      </div>
      <div id="newkey-txt" class="ktxt"></div>
      <div id="newkey-meta" style="font-size:11.5px;color:#86efac"></div>
    </div>
  </div>

  <div class="card">
    <h2>
      <span>📋 ประวัติคีย์ทั้งหมด</span>
      <div class="toolbar">
        <input id="search" placeholder="ค้นหาชื่อลูกค้า / HWID / คีย์..." oninput="renderTable()">
      </div>
    </h2>
    <div style="overflow-x:auto">
      <table>
        <thead>
          <tr>
            <th>ชื่อลูกค้า / หมายเหตุ</th>
            <th>HWID</th>
            <th>สถานะ</th>
            <th>เหลือเวลา</th>
            <th>หมดอายุ</th>
            <th>คีย์</th>
            <th>จัดการ</th>
          </tr>
        </thead>
        <tbody id="tb"></tbody>
      </table>
    </div>
  </div>
</div>
<div id="toast" class="toast"></div>

<script>
let ITEMS = [];
let lastKey = '';

function toast(msg, isErr){
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.style.background = isErr ? '#dc2626' : '#16a34a';
  el.style.display = 'block';
  clearTimeout(window._tt);
  window._tt = setTimeout(()=> el.style.display = 'none', 2200);
}
function setH(h){ document.getElementById('in-hours').value = h; }
async function copyText(t){
  try{ await navigator.clipboard.writeText(t); toast('คัดลอกลง Clipboard แล้ว!'); }
  catch(e){ prompt('ก๊อปปี้คีย์นี้:', t); }
}
function fmtDate(ts){
  if (!ts) return '-';
  const d = new Date(ts * 1000);
  return d.toLocaleString('th-TH', {year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'});
}
function fmtLeft(sec){
  if (sec <= 0) return 'หมดอายุแล้ว';
  const d = Math.floor(sec / 86400), h = Math.floor((sec % 86400) / 3600), m = Math.floor((sec % 3600) / 60);
  if (d > 365) return `${Math.floor(d/365)} ปี+`;
  return (d ? d + ' วัน ' : '') + h + ' ชม. ' + m + ' น.';
}
function esc(s){ return String(s||'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;'); }

async function loadKeys(){
  const r = await fetch('/api/keys', {cache:'no-store'});
  const j = await r.json();
  ITEMS = j.items || [];
  document.getElementById('st-pub').textContent = (j.pub_b64 || '').slice(0, 28) + '…';
  renderTable();
}

function renderTable(){
  const q = (document.getElementById('search').value || '').trim().toLowerCase();
  const now = Math.floor(Date.now() / 1000);
  let okCnt = 0, expCnt = 0;
  ITEMS.forEach(it => { if ((it.expires_at||0) > now) okCnt++; else expCnt++; });
  document.getElementById('st-all').textContent = ITEMS.length;
  document.getElementById('st-ok').textContent = okCnt;
  document.getElementById('st-exp').textContent = expCnt;

  const list = ITEMS.filter(it => {
    if (!q) return true;
    return (it.note||'').toLowerCase().includes(q)
        || (it.hwid||'').toLowerCase().includes(q)
        || (it.key||'').toLowerCase().includes(q);
  });

  const tb = document.getElementById('tb');
  if (!list.length){
    tb.innerHTML = '<tr><td colspan="7" style="text-align:center;color:var(--mut);padding:24px">ยังไม่มีคีย์ในระบบ</td></tr>';
    return;
  }
  tb.innerHTML = list.map(it => {
    const rem = (it.expires_at || 0) - now;
    let pill = '<span class="pill ok">ใช้งานได้</span>';
    if (rem <= 0) pill = '<span class="pill exp">หมดอายุ</span>';
    else if (rem < 3600 * 6) pill = '<span class="pill soon">ใกล้หมด</span>';
    return `<tr>
      <td><b>${esc(it.note || '(ไม่มีชื่อ)')}</b><div class="sub">${it.hours} ชม.</div></td>
      <td class="mono">${esc(it.hwid)}</td>
      <td>${pill}</td>
      <td class="mono">${fmtLeft(rem)}</td>
      <td class="mono" style="color:var(--mut)">${fmtDate(it.expires_at)}</td>
      <td><span class="mono key-short" title="${esc(it.key)}">${esc(it.key)}</span></td>
      <td>
        <div class="acts">
          <button class="sec" onclick="copyText('${esc(it.key)}')" title="คัดลอกคีย์">📋 ก๊อป</button>
          <button class="sec" onclick="editNote('${esc(it.id)}')" title="แก้ไขหมายเหตุ">✏️ แก้ชื่อ</button>
          <button class="sec" onclick="reissue('${esc(it.id)}')" title="ต่อเวลา/สร้างคีย์ใหม่ให้ HWID นี้">⏱ ต่อเวลา</button>
          <button class="red" onclick="delItem('${esc(it.id)}')" title="ลบออกจากประวัติ">🗑</button>
        </div>
      </td>
    </tr>`;
  }).join('');
}

async function createKey(){
  const hwid = document.getElementById('in-hwid').value.trim();
  const hours = Number(document.getElementById('in-hours').value || 0);
  const note = document.getElementById('in-note').value.trim();
  if (!hwid){ toast('กรุณากรอก HWID ของลูกค้า', true); return; }
  if (!hours || hours <= 0){ toast('จำนวนชั่วโมงต้องมากกว่า 0', true); return; }
  const r = await fetch('/api/keys/create', {
    method:'POST', headers:{'content-type':'application/json'},
    body: JSON.stringify({hwid, hours, note})
  });
  const j = await r.json();
  if (!j.ok){ toast(j.err || 'สร้างคีย์ไม่สำเร็จ', true); return; }
  lastKey = j.item.key;
  document.getElementById('newbox').style.display = 'block';
  document.getElementById('newkey-txt').textContent = lastKey;
  document.getElementById('newkey-meta').textContent = `HWID: ${j.item.hwid} · ระยะเวลา ${j.item.hours} ชม. · หมดอายุ ${fmtDate(j.item.expires_at)}`;
  await copyText(lastKey);
  loadKeys();
}

async function editNote(id){
  const it = ITEMS.find(x => x.id === id);
  if (!it) return;
  const note = prompt('แก้ไขชื่อลูกค้า / หมายเหตุ:', it.note || '');
  if (note === null) return;
  const r = await fetch('/api/keys/edit', {
    method:'POST', headers:{'content-type':'application/json'},
    body: JSON.stringify({id, note: note.trim()})
  });
  const j = await r.json();
  if (!j.ok){ toast(j.err || 'แก้ไขไม่สำเร็จ', true); return; }
  toast('บันทึกการแก้ไขแล้ว');
  loadKeys();
}

async function reissue(id){
  const it = ITEMS.find(x => x.id === id);
  if (!it) return;
  const raw = prompt(`สร้างคีย์ต่อเวลาใหม่ให้ ${it.note || it.hwid}\nใส่จำนวนชั่วโมงนับจากตอนนี้ (เช่น 24, 168, 720):`, String(it.hours || 24));
  if (!raw) return;
  const hours = Number(raw);
  if (!hours || hours <= 0){ toast('จำนวนชั่วโมงไม่ถูกต้อง', true); return; }
  const r = await fetch('/api/keys/reissue', {
    method:'POST', headers:{'content-type':'application/json'},
    body: JSON.stringify({id, hours})
  });
  const j = await r.json();
  if (!j.ok){ toast(j.err || 'ต่อเวลาไม่สำเร็จ', true); return; }
  lastKey = j.item.key;
  document.getElementById('newbox').style.display = 'block';
  document.getElementById('newkey-txt').textContent = lastKey;
  document.getElementById('newkey-meta').textContent = `คีย์ต่อเวลาใหม่สำหรับ HWID: ${j.item.hwid} · ${j.item.hours} ชม. · หมดอายุ ${fmtDate(j.item.expires_at)}`;
  await copyText(lastKey);
  toast('ออกคีย์ต่อเวลาใหม่ & คัดลอกแล้ว!');
  loadKeys();
}

async function delItem(id){
  const it = ITEMS.find(x => x.id === id);
  if (!it || !confirm(`ลบประวัติคีย์ของ "${it.note || it.hwid}" ?`)) return;
  const r = await fetch('/api/keys/delete', {
    method:'POST', headers:{'content-type':'application/json'},
    body: JSON.stringify({id})
  });
  const j = await r.json();
  if (!j.ok){ toast(j.err || 'ลบไม่สำเร็จ', true); return; }
  toast('ลบออกจากประวัติแล้ว');
  loadKeys();
}

loadKeys();
setInterval(renderTable, 30000);
</script>
</body>
</html>
"""


class KeyHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8"):
        self.send_response(code)
        self.send_header("content-type", ctype)
        self.send_header("content-length", str(len(body)))
        self.send_header("cache-control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    def _body(self) -> dict:
        n = int(self.headers.get("content-length") or 0)
        if n <= 0:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            return {}

    def do_GET(self):
        if self.path == "/" or self.path.startswith("/?"):
            self._send(200, HTML_PAGE.encode("utf-8"), "text/html; charset=utf-8")
            return
        if self.path.startswith("/api/keys"):
            with DB_LOCK:
                _, pub_b64 = mk.ensure_keypair()
                items = _db_load()
                items_sorted = sorted(items, key=lambda x: x.get("created_at", 0), reverse=True)
            self._json({"ok": True, "pub_b64": pub_b64, "items": items_sorted})
            return
        self._json({"ok": False, "err": "not found"}, 404)

    def do_POST(self):
        body = self._body()
        if self.path == "/api/keys/create":
            try:
                hwid_raw = str(body.get("hwid") or "").strip()
                hours = float(body.get("hours") or 0)
                note = str(body.get("note") or "").strip()[:120]
                fmt_hwid, _ = mk.normalize_hwid_bytes(hwid_raw)
                key, _, exp_ts = mk.issue_key(fmt_hwid, hours, note=note)
                rec = {
                    "id": uuid.uuid4().hex[:10],
                    "key": key,
                    "hwid": fmt_hwid,
                    "hours": hours,
                    "note": note,
                    "created_at": int(time.time()),
                    "expires_at": exp_ts,
                }
                with DB_LOCK:
                    items = _db_load()
                    items.insert(0, rec)
                    _db_save(items)
                self._json({"ok": True, "item": rec})
            except Exception as exc:
                self._json({"ok": False, "err": str(exc)}, 400)
            return

        if self.path == "/api/keys/edit":
            kid = str(body.get("id") or "")
            note = str(body.get("note") or "").strip()[:120]
            with DB_LOCK:
                items = _db_load()
                for it in items:
                    if it.get("id") == kid:
                        it["note"] = note
                        _db_save(items)
                        self._json({"ok": True, "item": it})
                        return
            self._json({"ok": False, "err": "not found"}, 404)
            return

        if self.path == "/api/keys/reissue":
            kid = str(body.get("id") or "")
            try:
                hours = float(body.get("hours") or 0)
                with DB_LOCK:
                    items = _db_load()
                    for it in items:
                        if it.get("id") == kid:
                            key, _, exp_ts = mk.issue_key(it["hwid"], hours, note=it.get("note", ""))
                            it["key"] = key
                            it["hours"] = hours
                            it["created_at"] = int(time.time())
                            it["expires_at"] = exp_ts
                            _db_save(items)
                            self._json({"ok": True, "item": it})
                            return
                self._json({"ok": False, "err": "not found"}, 404)
            except Exception as exc:
                self._json({"ok": False, "err": str(exc)}, 400)
            return

        if self.path == "/api/keys/delete":
            kid = str(body.get("id") or "")
            with DB_LOCK:
                items = _db_load()
                new_items = [it for it in items if it.get("id") != kid]
                if len(new_items) == len(items):
                    self._json({"ok": False, "err": "not found"}, 404)
                    return
                _db_save(new_items)
            self._json({"ok": True})
            return

        self._json({"ok": False, "err": "not found"}, 404)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8788)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()

    mk.ensure_keypair()
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), KeyHandler)
    url = f"http://127.0.0.1:{args.port}/"
    print(f"[LEONARD Key Manager] running at {url}")
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n[LEONARD Key Manager] stopped.")


if __name__ == "__main__":
    main()
