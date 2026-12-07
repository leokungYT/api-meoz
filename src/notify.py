
# -*- coding: utf-8 -*-
import os
import json
import threading
import configparser
from datetime import datetime

import requests
from colorama import Fore, Style

from src.config import LINKURL_PATH, _queue_mod

# ─── Notify / Discord ───
_discord_webhook_cache      = {"url": None, "loaded": False}
_discord_webhook_cache_lock = threading.Lock()

def _get_discord_webhook():
    with _discord_webhook_cache_lock:
        if _discord_webhook_cache["loaded"]: return _discord_webhook_cache["url"]
        try:
            cfg = configparser.ConfigParser()
            cfg.read(LINKURL_PATH, encoding='utf-8')
            url = cfg.get('link', 'discord_webhook', fallback='0').strip()
            if url and url != '0': _discord_webhook_cache["url"] = url
        except: pass
        _discord_webhook_cache["loaded"] = True
        return _discord_webhook_cache["url"]

_notify_queue = _queue_mod.Queue(maxsize=200)

def _notify_worker():
    while True:
        try:
            full_msg = _notify_queue.get()
            webhook  = _get_discord_webhook()
            if webhook:
                try: requests.post(webhook, json={"username": "BOT NOTIFY", "content": full_msg}, timeout=5)
                except: pass
        except: pass

threading.Thread(target=_notify_worker, daemon=True, name="NotifyWorker").start()

def _notify(msg: str):
    now = datetime.now().strftime("%H:%M:%S")
    full_msg = f"[BOT {now}] {msg}"
    try: _notify_queue.put_nowait(full_msg)
    except _queue_mod.Full: pass
    try: print(f"{Fore.LIGHTMAGENTA_EX}[NOTIFY] {full_msg}{Style.RESET_ALL}")
    except: pass

def send_discord_webhook(webhook_url, message, image_path=None):
    try:
        lines = message.split('\n')
        title = lines[0].replace('**', '').strip() if lines else "Target Found!"
        desc  = '\n'.join(lines[1:]).strip() if len(lines) > 1 else message
        embed   = {"title": title, "description": desc, "color": 5763719}
        payload = {"username": "LOG_VIEWER",
                   "avatar_url": "https://img5.pic.in.th/file/secure-sv1/IMG_540421bc6d8bfe3727bb.png",
                   "embeds": [embed]}
        if image_path and os.path.exists(image_path):
            fn = os.path.basename(image_path)
            embed["image"] = {"url": f"attachment://{fn}"}
            with open(image_path, "rb") as f:
                resp = requests.post(webhook_url, files={"file": (fn, f), "payload_json": (None, json.dumps(payload))},
                                     timeout=(5, 15))
        else:
            resp = requests.post(webhook_url, json=payload, timeout=(5, 15))
        return resp.status_code in [200, 204]
    except Exception as e: print(f"Error sending Discord: {e}"); return False
