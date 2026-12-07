# -*- coding: utf-8 -*-
"""Extract URLs, API paths and interesting tokens from an APK (no jadx needed).

Scans every .so and classes*.dex inside the archive for printable ASCII runs and
keeps the ones that look like endpoints. Used to build client/paths.py before any
traffic has been captured.

    python lgrgs_api/analysis/extract_strings.py lgrgs_api/_artifacts/split_arm64.apk
    python lgrgs_api/analysis/extract_strings.py lgrgs_api/_artifacts/base.apk --out lgrgs_api/_artifacts
"""
import argparse
import os
import re
import sys
import zipfile

PRINTABLE = re.compile(rb"[\x20-\x7e]{6,}")
URL = re.compile(r"^https?://[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]+$")
API_PATH = re.compile(r"^/[a-z0-9_]+(?:/[a-z0-9_]+)*$")
INTERESTING = re.compile(
    r"(?i)(encrypt|decrypt|cipher|hmac|signature|sign=|secret|api[_-]?key|"
    r"session|token|x-lgrgs|x-line|user-agent|aes|rsa)"
)


def scan(apk_path: str):
    urls, paths, tokens = set(), set(), set()
    with zipfile.ZipFile(apk_path) as zf:
        for info in zf.infolist():
            name = info.filename
            if not (name.endswith(".so") or name.endswith(".dex")):
                continue
            data = zf.read(info)
            for match in PRINTABLE.finditer(data):
                text = match.group().decode("ascii", "ignore").strip()
                if URL.match(text):
                    urls.add(text)
                elif API_PATH.match(text):
                    paths.add(text)
                elif INTERESTING.search(text) and len(text) < 120:
                    tokens.add(text)
    return urls, paths, tokens


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("apk")
    parser.add_argument("--out", default="", help="directory for urls.txt / api_paths.txt")
    args = parser.parse_args()

    if not os.path.exists(args.apk):
        raise SystemExit(f"not found: {args.apk}")

    urls, paths, tokens = scan(args.apk)
    print(f"urls   : {len(urls)}")
    print(f"paths  : {len(paths)}")
    print(f"tokens : {len(tokens)}")

    if args.out:
        os.makedirs(args.out, exist_ok=True)
        for filename, values in (("urls.txt", urls), ("api_paths.txt", paths),
                                 ("tokens.txt", tokens)):
            with open(os.path.join(args.out, filename), "w", encoding="utf-8") as fh:
                fh.write("\n".join(sorted(values)) + "\n")
        print(f"written to {os.path.abspath(args.out)}")
    else:
        for line in sorted(urls)[:40]:
            print(" ", line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
