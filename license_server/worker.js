/**
 * LeonardAPI Online License Server (Cloudflare Worker + KV)
 *
 * Features:
 *  - Pre-generate LEONARD-XXXX-XXXX-XXXX keys with custom duration (hours)
 *  - Auto-lock HWID on first activation (prevents sharing across PCs)
 *  - HMAC-SHA256 signed responses (prevents local hosts-file spoofing)
 *  - Live heartbeat check (ban / expire takes effect mid-session)
 *  - Built-in Admin Web Panel at /admin (create, list, ban, unban, reset HWID, extend hours, delete)
 *
 * Required Cloudflare Worker bindings / secrets:
 *  - KV Namespace binding: KEYS_KV
 *  - Secret: ADMIN_SECRET    (password to log into /admin & call /api/admin/*)
 *  - Secret: SIGNING_SECRET  (shared HMAC secret baked into compiled LeonardAPI.exe)
 */

const enc = new TextEncoder();

function json(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: {
      "content-type": "application/json; charset=utf-8",
      "cache-control": "no-store",
      "access-control-allow-origin": "*",
      "access-control-allow-headers": "content-type, x-admin-key",
      "access-control-allow-methods": "GET, POST, OPTIONS",
    },
  });
}

async function hmacHex(secret, message) {
  const key = await crypto.subtle.importKey(
    "raw",
    enc.encode(secret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"]
  );
  const sig = await crypto.subtle.sign("HMAC", key, enc.encode(message));
  return [...new Uint8Array(sig)]
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
}

function genKey(prefix = "LEONARD") {
  const chars = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789";
  const bytes = new Uint8Array(12);
  crypto.getRandomValues(bytes);
  let raw = "";
  for (let i = 0; i < 12; i++) raw += chars[bytes[i] % chars.length];
  return `${prefix}-${raw.slice(0, 4)}-${raw.slice(4, 8)}-${raw.slice(8, 12)}`;
}

async function signClientPayload(env, obj) {
  const secret = env.SIGNING_SECRET || "";
  const canonical = `${obj.ok ? 1 : 0}|${obj.key}|${obj.hwid}|${obj.expires_at}|${obj.server_ts}|${obj.client_ts}`;
  const sig = await hmacHex(secret, canonical);
  return { ...obj, sig };
}

function isAdmin(request, env) {
  const got = request.headers.get("x-admin-key") || "";
  const expected = env.ADMIN_SECRET || "";
  if (!expected || got.length !== expected.length) return false;
  let diff = 0;
  for (let i = 0; i < expected.length; i++) {
    diff |= got.charCodeAt(i) ^ expected.charCodeAt(i);
  }
  return diff === 0;
}

const ADMIN_HTML = `<!doctype html>
<html lang="th">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>LEONARD License Admin</title>
<style>
  *{box-sizing:border-box}
  body{margin:0;font-family:system-ui,-apple-system,Segoe UI,sans-serif;background:#0b0e14;color:#e2e8f0;padding:20px}
  .wrap{max-width:1100px;margin:0 auto}
  h1{margin:0 0 16px;font-size:22px;display:flex;align-items:center;gap:10px}
  .card{background:#111622;border:1px solid #1e293b;border-radius:12px;padding:16px;margin-bottom:16px}
  .row{display:flex;gap:10px;flex-wrap:wrap;align-items:end}
  label{display:block;font-size:12px;color:#94a3b8;margin-bottom:4px}
  input,select{background:#0b0e14;border:1px solid #334155;color:#f8fafc;border-radius:8px;padding:8px 10px;font-size:13px}
  button{background:#2563eb;color:#fff;border:none;border-radius:8px;padding:8px 14px;font-size:13px;font-weight:600;cursor:pointer}
  button:hover{background:#1d4ed8}
  button.sec{background:#1e293b;color:#cbd5e1}
  button.sec:hover{background:#334155}
  button.red{background:#dc2626}
  button.red:hover{background:#b91c1c}
  button.grn{background:#16a34a}
  table{width:100%;border-collapse:collapse;font-size:12.5px}
  th,td{padding:9px 8px;border-bottom:1px solid #1e293b;text-align:left}
  th{color:#94a3b8;font-weight:600}
  .mono{font-family:ui-monospace,Consolas,monospace}
  .pill{display:inline-block;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:700}
  .pill.ok{background:#14532d;color:#4ade80}
  .pill.wait{background:#1e3a8a;color:#93c5fd}
  .pill.exp{background:#451a03;color:#fbbf24}
  .pill.ban{background:#450a0a;color:#f87171}
  #out{margin-top:10px;white-space:pre-wrap;background:#0b0e14;border:1px solid #1e293b;border-radius:8px;padding:10px;display:none}
</style>
</head>
<body>
<div class="wrap">
  <h1>🔑 LEONARD License Admin</h1>
  <div class="card">
    <div class="row">
      <div style="flex:1;min-width:220px">
        <label>Admin Secret (X-Admin-Key)</label>
        <input id="adm" type="password" style="width:100%" placeholder="ใส่รหัส ADMIN_SECRET">
      </div>
      <button onclick="saveAdm()">เข้าสู่ระบบ / รีเฟรช</button>
    </div>
  </div>

  <div class="card">
    <div class="row">
      <div><label>จำนวนชั่วโมง (Hours)</label><input id="hrs" type="number" value="24" min="1" style="width:120px"></div>
      <div><label>จำนวนคีย์ที่สร้าง</label><input id="cnt" type="number" value="1" min="1" max="50" style="width:100px"></div>
      <div style="flex:1;min-width:180px"><label>หมายเหตุ (ชื่อลูกค้า)</label><input id="note" type="text" style="width:100%" placeholder="เช่น คุณเอ 1 วัน"></div>
      <button class="grn" onclick="createKeys()">+ สร้างคีย์ LEONARD</button>
    </div>
    <pre id="out" class="mono"></pre>
  </div>

  <div class="card">
    <div class="row" style="justify-content:space-between;margin-bottom:10px">
      <b>รายการคีย์ทั้งหมด (<span id="total">0</span>)</b>
      <button class="sec" onclick="loadList()">↻ รีเฟรช</button>
    </div>
    <div style="overflow-x:auto">
      <table>
        <thead><tr>
          <th>Key</th><th>สถานะ</th><th>ชั่วโมง</th><th>เหลือเวลา</th><th>HWID</th><th>หมายเหตุ</th><th>จัดการ</th>
        </tr></thead>
        <tbody id="tb"></tbody>
      </table>
    </div>
  </div>
</div>
<script>
const admEl = document.getElementById('adm');
admEl.value = sessionStorage.getItem('leonard_adm') || '';
function hdr(){ return {'content-type':'application/json','x-admin-key':admEl.value.trim()}; }
function saveAdm(){ sessionStorage.setItem('leonard_adm', admEl.value.trim()); loadList(); }

async function api(path, body){
  const r = await fetch(path, body ? {method:'POST', headers:hdr(), body:JSON.stringify(body)} : {headers:hdr()});
  const j = await r.json();
  if (!r.ok || j.ok === false) throw new Error(j.err || ('HTTP ' + r.status));
  return j;
}

async function createKeys(){
  try{
    const j = await api('/api/admin/create', {
      hours: Number(document.getElementById('hrs').value || 24),
      count: Number(document.getElementById('cnt').value || 1),
      note: document.getElementById('note').value.trim(),
    });
    const out = document.getElementById('out');
    out.style.display = 'block';
    out.textContent = j.keys.join('\\n');
    loadList();
  }catch(e){ alert('Error: ' + e.message); }
}

function fmtLeft(sec){
  if (sec <= 0) return 'หมดอายุ';
  const d = Math.floor(sec/86400), h = Math.floor((sec%86400)/3600), m = Math.floor((sec%3600)/60);
  return (d ? d + 'd ' : '') + h + 'h ' + m + 'm';
}

async function loadList(){
  try{
    const j = await api('/api/admin/list');
    const now = Math.floor(Date.now()/1000);
    document.getElementById('total').textContent = j.items.length;
    const tb = document.getElementById('tb');
    tb.innerHTML = j.items.map(it=>{
      let st = '<span class="pill wait">ยังไม่ใช้</span>';
      let left = it.hours + ' ชม. (รอเริ่ม)';
      if (it.banned){ st = '<span class="pill ban">แบน</span>'; left = '-'; }
      else if (it.expires_at){
        const rem = it.expires_at - now;
        if (rem <= 0){ st = '<span class="pill exp">หมดอายุ</span>'; left = 'หมดอายุ'; }
        else { st = '<span class="pill ok">ใช้งานอยู่</span>'; left = fmtLeft(rem); }
      }
      const k = it.key;
      return '<tr>'
        + '<td class="mono">' + k + '</td>'
        + '<td>' + st + '</td>'
        + '<td>' + it.hours + 'h</td>'
        + '<td>' + left + '</td>'
        + '<td class="mono">' + (it.hwid || '-') + '</td>'
        + '<td>' + (it.note || '') + '</td>'
        + '<td style="white-space:nowrap">'
        + '<button class="sec" onclick="act(\\'reset-hwid\\',\\''+k+'\\')">รีเซ็ต HWID</button> '
        + '<button class="sec" onclick="ext(\\''+k+'\\')">+ชม.</button> '
        + '<button class="'+(it.banned?'grn':'red')+'" onclick="act(\\''+(it.banned?'unban':'ban')+'\\',\\''+k+'\\')">'+(it.banned?'ปลดแบน':'แบน')+'</button> '
        + '<button class="sec" onclick="delKey(\\''+k+'\\')">ลบ</button>'
        + '</td></tr>';
    }).join('');
  }catch(e){ alert('โหลดไม่สำเร็จ: ' + e.message); }
}

async function act(kind, key){
  try{ await api('/api/admin/' + kind, {key}); loadList(); }catch(e){ alert(e.message); }
}
async function ext(key){
  const h = Number(prompt('เพิ่มกี่ชั่วโมง?', '24') || 0);
  if (!h) return;
  try{ await api('/api/admin/extend', {key, add_hours: h}); loadList(); }catch(e){ alert(e.message); }
}
async function delKey(key){
  if (!confirm('ลบคีย์ ' + key + ' ?')) return;
  try{ await api('/api/admin/delete', {key}); loadList(); }catch(e){ alert(e.message); }
}
if (admEl.value) loadList();
</script>
</body>
</html>`;

export default {
  async fetch(request, env) {
    if (request.method === "OPTIONS") return json({ ok: true });
    const url = new URL(request.url);
    const path = url.pathname;

    if (path === "/" || path === "/admin") {
      return new Response(ADMIN_HTML, {
        headers: { "content-type": "text/html; charset=utf-8" },
      });
    }

    // ---- Client activation & heartbeat ----
    if (path === "/api/activate" || path === "/api/heartbeat") {
      if (request.method !== "POST") return json({ ok: false, err: "POST required" }, 405);
      let body = {};
      try { body = await request.json(); } catch { return json({ ok: false, err: "bad json" }, 400); }
      const key = String(body.key || "").trim().toUpperCase();
      const hwid = String(body.hwid || "").trim().toUpperCase();
      const client_ts = Number(body.ts || 0);
      const now = Math.floor(Date.now() / 1000);

      if (!key || !hwid) return json({ ok: false, err: "กรุณากรอก Key และ HWID" }, 400);

      const raw = await env.KEYS_KV.get("key:" + key);
      if (!raw) return json({ ok: false, err: "ไม่พบคีย์นี้ในระบบ" }, 403);
      const rec = JSON.parse(raw);

      if (rec.banned) return json({ ok: false, err: "คีย์นี้ถูกระงับการใช้งาน (Banned)" }, 403);

      // First activation: bind HWID & start countdown timer
      if (!rec.hwid) {
        rec.hwid = hwid;
        rec.activated_at = now;
        rec.expires_at = now + Math.round(Number(rec.hours || 24) * 3600);
        await env.KEYS_KV.put("key:" + key, JSON.stringify(rec));
      } else if (rec.hwid !== hwid) {
        return json({ ok: false, err: "คีย์นี้ถูกล็อกไว้กับเครื่องอื่นแล้ว (HWID mismatch)" }, 403);
      }

      if (now >= Number(rec.expires_at || 0)) {
        return json({ ok: false, err: "คีย์หมดอายุแล้ว (Expired)" }, 403);
      }

      const signed = await signClientPayload(env, {
        ok: true,
        key,
        hwid,
        expires_at: rec.expires_at,
        remaining_sec: rec.expires_at - now,
        server_ts: now,
        client_ts,
      });
      return json(signed);
    }

    // ---- Admin routes ----
    if (path.startsWith("/api/admin/")) {
      if (!isAdmin(request, env)) return json({ ok: false, err: "Unauthorized" }, 401);

      if (path === "/api/admin/list" && request.method === "GET") {
        const listed = await env.KEYS_KV.list({ prefix: "key:" });
        const items = [];
        for (const k of listed.keys) {
          const val = await env.KEYS_KV.get(k.name);
          if (val) items.push(JSON.parse(val));
        }
        items.sort((a, b) => (b.created_at || 0) - (a.created_at || 0));
        return json({ ok: true, items });
      }

      let body = {};
      try { body = await request.json(); } catch {}
      const now = Math.floor(Date.now() / 1000);

      if (path === "/api/admin/create") {
        const hours = Math.max(0.1, Number(body.hours || 24));
        const count = Math.max(1, Math.min(50, Number(body.count || 1)));
        const note = String(body.note || "").slice(0, 120);
        const prefix = String(body.prefix || "LEONARD").toUpperCase().replace(/[^A-Z0-9]/g, "") || "LEONARD";
        const keys = [];
        for (let i = 0; i < count; i++) {
          const k = genKey(prefix);
          const rec = {
            key: k,
            hours,
            note,
            hwid: "",
            banned: false,
            created_at: now,
            activated_at: 0,
            expires_at: 0,
          };
          await env.KEYS_KV.put("key:" + k, JSON.stringify(rec));
          keys.push(k);
        }
        return json({ ok: true, keys });
      }

      const key = String(body.key || "").trim().toUpperCase();
      if (!key) return json({ ok: false, err: "missing key" }, 400);

      if (path === "/api/admin/delete") {
        await env.KEYS_KV.delete("key:" + key);
        return json({ ok: true });
      }

      const raw = await env.KEYS_KV.get("key:" + key);
      if (!raw) return json({ ok: false, err: "key not found" }, 404);
      const rec = JSON.parse(raw);

      if (path === "/api/admin/ban") rec.banned = true;
      else if (path === "/api/admin/unban") rec.banned = false;
      else if (path === "/api/admin/reset-hwid") rec.hwid = "";
      else if (path === "/api/admin/extend") {
        const addH = Number(body.add_hours || 0);
        rec.hours = Number(rec.hours || 0) + addH;
        if (rec.expires_at) {
          const base = Math.max(now, Number(rec.expires_at));
          rec.expires_at = base + Math.round(addH * 3600);
        }
      } else {
        return json({ ok: false, err: "unknown admin route" }, 404);
      }

      await env.KEYS_KV.put("key:" + key, JSON.stringify(rec));
      return json({ ok: true, item: rec });
    }

    return json({ ok: false, err: "not found" }, 404);
  },
};
