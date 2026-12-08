# ย้ายไปเครื่องใหม่

repo นี้ไม่ใช่ "clone แล้วรันได้" — มีของที่ `.gitignore` กันไว้แต่ขาดไม่ได้
ถ้าไม่อยากให้พัง ให้ทำตามลำดับนี้

## 1. clone

```bash
git clone https://github.com/leokungYT/api-meoz.git
cd api-meoz
```

## 2. Python ที่ถูกต้อง (สำคัญที่สุด)

**ต้องใช้ Python 3.11** ที่มี `msgpack` — ไม่ใช่ Python 3.13 และไม่ใช่ `.venv` ในโปรเจกต์

```bash
python --version          # ต้องได้ 3.11.x
pip install -r requirements.txt
python -c "import msgpack; print('ok')"
```

ถ้า `msgpack` ขึ้น error ตอนสร้าง guest — นี่คือสาเหตุ

## 3. ไฟล์ที่ git ไม่ได้เก็บ (ต้องก็อปเอง)

ก็อปจากเครื่องเก่ามาวางในตำแหน่งเดิม:

| ไฟล์ | ขนาด | ถ้าไม่มีจะเป็นยังไง |
|---|---|---|
| `_tmp/lang_unit.ndb` | 12 MB | **ชื่อ hero ขึ้นเป็น code ดิบ** เช่น `u421e-daniel` แทน `Frozen Daniel` |
| `_tmp/lang_equip.ndb` | 712 KB | ชื่ออุปกรณ์ขึ้นเป็น code |
| `lgrgs_api/_artifacts/strings_libgame.txt` | ~1 MB | ไม่มีผลตอนรัน (ใช้แค่อ้างอิงตอน reverse) |
| `lgrgs_api/accounts/` | 19 MB | บัญชีที่สร้างไว้ (ข้ามได้ ถ้าเริ่มจากศูนย์) |
| `bin/proxy.txt` | 4 KB | proxy pool — ของเก่าตายหมดแล้ว ต้องหาใหม่ |
| `bin/settings.json` | — | ถ้าตั้งค่าไว้เอง |

สร้างโฟลเดอร์ `_tmp` ก่อนถ้ายังไม่มี:

```bash
mkdir _tmp
```

## 4. รัน

```bash
WEB.bat
```

หรือ `python web_app.py` แล้วเปิด http://127.0.0.1:8770/

## 5. หลังแก้ `web/index.html`

JS ฝังอยู่ในไฟล์เดียวและเบราว์เซอร์ cache หนักมาก — **กด `Ctrl+F5` ทุกครั้ง**

## สิ่งที่ git ไม่เก็บเลย (สร้างใหม่บนเครื่องใหม่)

- `.venv/` — สร้างใหม่ด้วย `python -m venv .venv`
- `_tmp/` ทั้งโฟลเดอร์ — ยกเว้น `*.ndb` สองไฟล์ที่ต้องก็อปมา
- `lgrgs_api/_artifacts/` — ไฟล์แกะ APK 538 MB ใช้ตอน reverse จบแล้ว
- `swap_bot/dist/` — exe build ไว้ ไม่ถูกเรียกตอนรัน
- `bin/adb/` — ADB ไม่ถูกใช้แล้ว (ถ้า pull มาจาก repo เก่าแล้วยังมี ให้ลบได้)

## ขนาด

- clone จาก git: ~40 MB
- ของที่ต้องก็อปเพิ่ม: ~32 MB (ไม่รวม accounts)
