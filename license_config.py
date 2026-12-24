# -*- coding: utf-8 -*-
"""Build-time license configuration.

In local source/dev mode, ENABLED is False so `python web_app.py` runs freely.
`BUILD_EXE.bat` writes ENABLED=True, MODE="offline", and your Ed25519
PUBLIC_KEY_B64 into this file right before compiling with Nuitka, then restores
this clean template afterward.
"""

ENABLED = False
MODE = "offline"          # "offline" (Ed25519) or "online" (Cloudflare Worker)
PUBLIC_KEY_B64 = ""       # 32-byte raw Ed25519 public key (base64)
SERVER_URL = ""           # only used in "online" mode
SIGNING_SECRET = ""       # only used in "online" mode
HEARTBEAT_SEC = 60        # re-verify expiry every 60s while running
