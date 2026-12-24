# คู่มือเปิด License Server ฟรีบน Cloudflare Workers (5 นาทีเสร็จ)

## 1. สมัคร Cloudflare ฟรี
- ไปที่ https://dash.cloudflare.com/ (แพ็กเกจฟรีได้ 100,000 request/วัน เหลือเฟือมาก)

## 2. สร้าง KV + Deploy Worker
เปิด PowerShell ในโฟลเดอร์ `license_server`:

```powershell
cd license_server
npx wrangler login
npx wrangler kv namespace create KEYS_KV
```
- ก๊อป `id` ที่ได้จากคำสั่งด้านบน ไปวางแทนที่ `REPLACE_WITH_YOUR_KV_NAMESPACE_ID` ในไฟล์ `wrangler.toml`

## 3. ตั้งรหัสลับ 2 ตัว (เก็บไว้เฉพาะคุณ ห้ามแจก!)
```powershell
npx wrangler secret put ADMIN_SECRET
npx wrangler secret put SIGNING_SECRET
```
- `ADMIN_SECRET` = รหัสผ่านสำหรับเข้าหน้าเว็บแอดมินสร้างคีย์ (ตั้งเองยาวๆ เช่น `LeoAdmin@2026!`)
- `SIGNING_SECRET` = รหัสลับเซ็นลายเซ็น HMAC (ตั้งเองยาวๆ เช่น `LeoSign#987654321!`) — **ต้องเอาตัวเดียวกันไปใส่ใน `license_config.env` ตอน Build `.exe`**

## 4. Deploy ขึ้นออนไลน์
```powershell
npx wrangler deploy
```
จะได้ URL เช่น:
`https://leonard-license-server.<ชื่อของคุณ>.workers.dev`

## 5. เข้าหน้าแอดมินสร้างคีย์ `LEONARD-...`
- เปิดเบราว์เซอร์ไปที่ `https://leonard-license-server.<ชื่อของคุณ>.workers.dev/admin`
- ใส่ `ADMIN_SECRET` → ตั้งจำนวนชั่วโมง (เช่น `1`, `24`, `168`, `720`) → กด **+ สร้างคีย์ LEONARD**
- ลูกค้าเอาคีย์ไปกรอกครั้งแรก → ระบบจะ **ล็อก HWID เครื่องนั้นอัตโนมัติ** และเริ่มนับถอยหลังชั่วโมง
- สั่ง **แบน / ปลดแบน / รีเซ็ต HWID / เพิ่มชั่วโมง** ได้ตลอดเวลาจากหน้า `/admin`
