# lgrgs_api — headless LINE Rangers protocol client

This folder drives a LINE Rangers account over the game's own HTTPS API instead of
tapping the screen. It sits next to `src/` and does not modify it: the existing
Tkinter bot keeps owning account creation, the emulator and everything that
needs a real client.

```
lgrgs_api/
  client/     transport + endpoint wrappers (api.py), recovered path list (paths.py)
  flows/      session storage (session.py), bot routines (runner.py)
  capture/    mitmproxy addon + CA/route orchestration
  analysis/   string extraction and .so disassembly
  accounts/   saved sessions (cookies), created at runtime
  _artifacts/ APKs, extracted libs, disassembly dumps
  _captures/  raw capture runs
```

---

## 1. Why there is no frida here

The requested frida-server route does not work on this device, and the reason is
architectural rather than a configuration mistake:

| what | value |
|---|---|
| MuMu guest ABI (`ro.product.cpu.abi`) | `x86_64` |
| guest kernel arch (`uname -m`) | `aarch64` via native bridge (`libnb.so`) |
| game native code | **arm64 only** — `split_config.arm64_v8a.apk`, `lib/arm64-v8a/libgame.so` (30.8 MB) |

There is no x86_64 copy of the game's native code to hook, and no arm64
frida-server that runs on an x86_64 guest. Frida would have to attach to
translated code, which it cannot do reliably. So the work moved to
(a) TLS capture and (b) static analysis, which is what the second half of the
request asked for anyway.

`GHIDRA_INSTALL_DIR` is already set (`C:\Users\Noel\ghidra\ghidra_12.1.4_PUBLIC`).
`REA_JADX_MCP_JAR` was not found on disk, so the REA-driven decompilation step was
replaced with `jadx` plus a small capstone-based disassembler
(`analysis/disasm_so.py`), which is enough for the 10 KB shim below.

---

## 2. What the capture actually proved

A guest account was already signed in on the emulator, so no UI driving was
needed to reach the login call. Captured with `capture/run_capture.py`
(`proxy` route, system CA installed as root).

### Login — the whole auth model in one request

```
GET https://rangers-api.line-apps.com/v12.4/login
  app-version: LGRGS/12.4.4;android/12
  cookie: cc=<trident userToken>; udid=<device uuid>; guestCookie=<LF_AC>; LF_AC=<LF_AC>
  uselgc: true
  nation-code: TH
  x-linegame-mcc: 000
  x-linegame-mnc: 00
  x-linegame-timestamp: <epoch ms>
  user-agent: LGRGS/12.4.4 (Linux; U; Android 12; en-US; SM-S9260 Build/V417IR)
```

Response (`200`):

```json
{"result": {
  "id": "<userKey>", "mid": "T0FF000D8HP6", "rsn": "40916bf7",
  "userType": "GUEST", "level": 87,
  "ruby": {"total": 2875}, "coin": {"total": 15441890},
  "guildName": "LRG314352", "lastStageCode": "st150",
  "token": "r0fT1PbBCBrwSQV9RAKDbA==",
  "clientNetworkSetting": {"apiProtocol": 3, "apiReadTimeout": 40, ...}
}, "version": "12.4.0"}
```

Three things follow, and all three were verified by replaying the call from the
desktop:

1. **Authentication is a cookie.** `LF_AC` alone is enough. No `Authorization`
   header, no request signature, no body encryption, no `token` header — sending
   `uid: <token>` actually makes the server answer `errorCode 429`.
2. **The session survives outside the emulator.** A saved `LF_AC` was used from
   Windows to read the same account (level 87, 2875 rubies) with no emulator
   attached.
3. **`LF_AC` rotates on every login.** Each `POST /login` returns a new
   `set-cookie: LF_AC=...`; the previous value stops working. `flows/session.py`
   persists the rotated cookie after every call for this reason.

### The second layer (not needed, but present)

`game-api.line.me` is the LINE "Trident" SDK: `application/x-msgpack` bodies and a
signed header

```
X-Linegame-Authorization: ts="1796487448000", si="fu1XyAbKo1jaou121A1%2Fn05Qh17qvgJXasbouzbaO8w%3D"
```

`si` is a base64 20-byte HMAC over the timestamp. Trident only *issues* the token
that becomes `LF_AC`; once a cookie exists the game API never touches it again.
Reproducing the HMAC is therefore unnecessary for this bot.

### Captured hosts

| host | role |
|---|---|
| `lg-config.line-apps.com` | GSLB/publishing config (`/v3.2/config/LGRGS/android`) |
| `rangers-api.line-apps.com` | **the game API** (`/v12.4/...`) |
| `game-api.line.me` | Trident: auth, ads, analytics, tracking |
| `lan3rd.line.me` | notices |
| `game-promotion-obs.line-scdn.net` | assets |

---

## 3. The key derivation in `libline-sdk-encryption.so`

This is the "ถอดรหัสคีย์" half of the request. The library is a 10 KB shim that
exports two functions and nothing else:

```
0x0c84  Java_jp_line_android_sdk_util_Lspg_gk   (420 bytes)
0x08c4  getSignature
0x0b4c  getAndroidId
```

`Lspg.gk(context, int mode)` returns `byte[32]`:

```
src   = ANDROID_ID + sprintf("%010d", mode)     # 16 hex chars + 10 digits
out[i] = ~src[i % len(src)]   if i % 5 == mode % 5
         src[i % len(src)]    otherwise
```

The loop is compiled as a `i % 5` comparison against a precomputed `mode % 5`
(`sdiv`/`msub` pair at `0xccc`–`0xce8`), the complement is the `mvn` at `0xdfc` /
`0xe0c`, and the result is handed back through `NewByteArray` + `SetByteArrayRegion`
(JNI slots `0x580` / `0x680`). The `%010d` format string sits at `.rodata+0x1130`.

Two warnings about reading this shim:

* `!kc8a` and `4!kc8` look like key material in `strings` output but are **not** —
  they are `ldrb w1, [x25, x3]` instructions that happen to be printable ASCII.
  The real constants are the two long salts in `.rodata` (`0xe28`, `0xe98`), used
  by `getSignature`.
* The plaintext access token is not stored anywhere. `_ENC_LF_AC_KEY` in
  `shared_prefs/_LINE_COCOS_PREF_KEY.xml` is this key's ciphertext form; the bot
  never needs it because the capture yields the plaintext `LF_AC` cookie directly.

---

## 4. What runs headlessly today

Verified against the live server with a real guest account:

```bash
python -m lgrgs_api import --capture lgrgs_api/_captures/<run> --account main
python -m lgrgs_api status   --account main
python -m lgrgs_api gacha    --account main
python -m lgrgs_api giftbox  --account main
python -m lgrgs_api stage    --account main
```

| endpoint | state |
|---|---|
| `GET /v12.4/login` | works — full account snapshot + rotated cookie |
| `POST /v12.4/push/register` | works |
| `GET /v12.4/gacha/info` | works — 22 groups, 37 pull options with costs |
| `GET /v12.4/giftbox/list` | works |
| `GET /v12.4/stage/main`, `/stage/last` | works |
| `GET /v12.4/exapi/nation.nhn` | works |

`gacha` output includes the concrete purchasable id per option, e.g.
`grp_gacha_3 idx1 x1 RUBY ruby=50 id=gacha_grp_1521`.

---

## 5. Open items (and why they are open)

**Mutating gameplay calls are not solved.** `POST /gacha/group/confirm` is a real
handler — `GET` on it answers *"Request method 'GET' not supported"*, which only a
mapped controller produces — but every body shape tried returns HTTP 500 with no
`errorMessage`:

```
{}                                                    -> 500
{"gachaGroupId": "__x__"}                             -> 500
{"gachaId": "gacha_grp_1521"}                         -> 500
{"gachaList": [{"gachaId": "gacha_grp_1521"}]}        -> 500
{"groupId": "grp_gacha_3", "gachaIndex": 1}           -> 500
```

Adding `x-linegame-userkey`, `uid` and `usertype` headers changes nothing.
`POST /gacha/group/adPlay` behaves differently — it parses the body and answers
business code `118000` — which shows the JSON pipeline itself is fine.

The most likely explanation is a **game-server session**: the client opens a second,
separate TLS connection for gameplay and exchanges the login `token` for a session
before actions are accepted. That connection is the one that rejects our CA:

```
Client TLS handshake failed. The client does not trust the proxy's certificate
for rangers-api.line-apps.com (tlsv1 alert unknown ca)
```

Note that `/login` on the *same host* was intercepted successfully seconds earlier,
so this is not a missing system CA — `libgame.so` statically links BoringSSL (its
strings are full of `EVP_*`) and validates against its own trust store. Reads that
need no session go through the normal stack; gameplay does not.

Consequences:

* reads: fully headless, done;
* writes: need either a patched `libgame.so` (arm64, running under the native
  bridge — risky) or a real arm64 device/emulator where frida can attach.

**`REA_JADX_MCP_JAR` is not installed.** Static dex analysis used `jadx` directly.

---

## 6. Re-running a capture

```bash
# installs the project Root CA as root, routes the device, runs mitmdump, restores on exit
python lgrgs_api/capture/run_capture.py --launch --duration 120

# transparent mode (kernel redirect; use when a stack ignores the system proxy)
python lgrgs_api/capture/run_capture.py --route iptables --launch --duration 120
```

Both routes restore the device in a `finally` block. If the process is killed
instead, restore by hand:

```bash
adb -s 127.0.0.1:16416 shell settings put global http_proxy :0
adb -s 127.0.0.1:16416 reverse --remove-all
adb -s 127.0.0.1:16416 shell "su -c 'iptables -t nat -F OUTPUT'"
```

The addon writes one `flows.jsonl` per run plus body files for anything over 4 KB.
It only records; it never rewrites traffic.

---

## 7. Analysis helpers

```bash
# endpoint / token recovery from an APK
python lgrgs_api/analysis/extract_strings.py lgrgs_api/_artifacts/base.apk

# disassemble a function out of an arm64 .so (no Ghidra needed)
python lgrgs_api/analysis/disasm_so.py lgrgs_api/_artifacts/libs/libline-sdk-encryption.so \
       --sym Java_jp_line_android_sdk_util_Lspg_gk
```

`client/paths.py` is generated from `_artifacts/api_paths_merged.txt` (241 paths).
Paths in it are the *unversioned* form; `client/api.py` adds the `/v12.4` prefix.
