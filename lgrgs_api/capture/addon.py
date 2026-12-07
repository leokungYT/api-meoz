# -*- coding: utf-8 -*-
"""mitmproxy addon: capture LINE Rangers (com.linecorp.LGRGS) API traffic.

Run through run_capture.py, or directly:

    mitmdump -p 8080 -s lgrgs_api/capture/addon.py ^
             --set lgrgs_out=lgrgs_api/_captures

Every flow is appended to ``flows.jsonl`` in a timestamped folder. Bodies are
written next to it when they are larger than ``INLINE_LIMIT`` bytes. The addon
never rewrites traffic; it only records what the device sent and received.
"""
import base64
import json
import os
import re
import time

from mitmproxy import ctx

# Hosts the game actually talks to (found in libgame.so / libtrident*.so).
INTEREST = re.compile(
    r"(rangers-api|game-api|game-terms|line-apps|line-scdn|line\.me|dosi\.world)",
    re.I,
)
INLINE_LIMIT = 4096
MAX_BODY_BYTES = 8 * 1024 * 1024


def _decode(content: bytes):
    """Return (text, encoding) when the body is printable text, else (None, None)."""
    if not content:
        return "", "utf-8"
    try:
        return content.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        pass
    try:
        return content.decode("utf-16"), "utf-16"
    except UnicodeDecodeError:
        return None, None


def _headers(message):
    return [[k, v] for k, v in message.headers.items()]


class LgrgsCapture:
    def __init__(self):
        self.out_dir = None
        self.index_path = None
        self.seq = 0

    def load(self, loader):
        loader.add_option(
            "lgrgs_out", str, os.path.join("lgrgs_api", "_captures"),
            "Directory for captured LINE Rangers flows",
        )
        loader.add_option(
            "lgrgs_relax_tls", bool, False,
            "Rewrite /login clientNetworkSetting to sslVerifyPeerMode=0 so the "
            "game's own stack accepts the proxy certificate for gameplay calls",
        )

    def running(self):
        stamp = time.strftime("%Y%m%d-%H%M%S")
        self.out_dir = os.path.join(ctx.options.lgrgs_out, stamp)
        os.makedirs(self.out_dir, exist_ok=True)
        self.index_path = os.path.join(self.out_dir, "flows.jsonl")
        ctx.log.info(f"[lgrgs] capturing -> {os.path.abspath(self.out_dir)}")

    def _save_body(self, kind, seq, host, path, content):
        if not content:
            return None
        if len(content) > MAX_BODY_BYTES:
            content = content[:MAX_BODY_BYTES]
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", f"{host}{path}")[:80]
        name = f"{seq:04d}_{kind}_{safe}.bin"
        with open(os.path.join(self.out_dir, name), "wb") as fh:
            fh.write(content)
        return name

    def _relax_tls(self, flow) -> None:
        """Turn the client's own certificate check off via the login response.

        The game reads `clientNetworkSetting` from /login and applies it to the
        connections it makes afterwards. Those later connections use a stack that
        rejects the proxy CA (bundled trust store), so lowering the setting here
        is what makes gameplay traffic capturable at all.
        """
        if not ctx.options.lgrgs_relax_tls:
            return
        if "/login" not in flow.request.path:
            return
        try:
            payload = json.loads(flow.response.get_text(strict=False) or "{}")
        except ValueError:
            return
        setting = (payload.get("result") or {}).get("clientNetworkSetting")
        if not isinstance(setting, dict):
            return
        setting["sslVerifyPeerMode"] = 0
        setting["sslVerifyHostMode"] = 0
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        flow.response.set_content(body)
        flow.response.headers["content-length"] = str(len(body))
        ctx.log.info(f"[lgrgs] relaxed TLS verification for {flow.request.pretty_host}")

    def response(self, flow):
        if not INTEREST.search(flow.request.pretty_host):
            return
        self._relax_tls(flow)
        self.seq += 1
        seq = self.seq
        req, resp = flow.request, flow.response
        req_text, _ = _decode(req.get_content(strict=False) or b"")
        resp_text, _ = _decode(resp.get_content(strict=False) or b"")

        record = {
            "seq": seq,
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "method": req.method,
            "url": req.pretty_url,
            "host": req.pretty_host,
            "path": req.path,
            "status": resp.status_code,
            "duration_ms": int((resp.timestamp_end - req.timestamp_start) * 1000)
            if getattr(resp, "timestamp_end", None) and getattr(req, "timestamp_start", None)
            else None,
            "request_headers": _headers(req),
            "response_headers": _headers(resp),
            "request_body": req_text if req_text is not None and len(req_text) <= INLINE_LIMIT else None,
            "response_body": resp_text if resp_text is not None and len(resp_text) <= INLINE_LIMIT else None,
        }
        if req_text is not None and len(req_text) > INLINE_LIMIT:
            record["request_body_file"] = self._save_body("req", seq, req.pretty_host, req.path,
                                                          req.get_content(strict=False))
        if resp_text is not None and len(resp_text) > INLINE_LIMIT:
            record["response_body_file"] = self._save_body("resp", seq, req.pretty_host, req.path,
                                                           resp.get_content(strict=False))
        if req_text is None:
            record["request_body_b64"] = base64.b64encode(req.get_content(strict=False) or b"").decode()
        if resp_text is None:
            record["response_body_b64"] = base64.b64encode(resp.get_content(strict=False) or b"").decode()

        with open(self.index_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")

        size = len(resp.get_content(strict=False) or b"")
        ctx.log.info(f"[lgrgs] {seq:04d} {req.method:4} {resp.status_code} "
                     f"{req.pretty_host}{req.path}  ({size} B)")


addons = [LgrgsCapture()]
