#!/usr/bin/env python3
"""Download the HuggingFace Danbooru wiki snapshot into _tmp/wiki.jsonl.

Optional proxy: set DB_PROXY (or HTTPS_PROXY) to e.g. http://127.0.0.1:2333.
"""
import os
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEST = os.path.join(ROOT, "_tmp", "wiki.jsonl")
URL = (
    "https://huggingface.co/datasets/patvessel/danbooru-wiki-2606/"
    "resolve/main/danbooru-wiki-2606.jsonl"
)


def main():
    os.makedirs(os.path.dirname(DEST), exist_ok=True)
    if os.path.exists(DEST) and os.path.getsize(DEST) > 100_000_000:
        print(f"already present: {DEST} ({os.path.getsize(DEST) / 1e6:.1f} MB)")
        return 0
    proxy = os.environ.get("DB_PROXY") or os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    handlers = []
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        print(f"using proxy {proxy}")
    opener = urllib.request.build_opener(*handlers)
    print(f"downloading {URL}")
    req = urllib.request.Request(URL, headers={"User-Agent": "danbooru-wiki-offline/1.0"})
    with opener.open(req, timeout=120) as resp, open(DEST, "wb") as fh:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = resp.read(1024 * 1024)
            if not chunk:
                break
            fh.write(chunk)
            done += len(chunk)
            if total:
                pct = done * 100 / total
                sys.stdout.write(f"\r  {done / 1e6:6.1f} / {total / 1e6:.1f} MB ({pct:5.1f}%)")
                sys.stdout.flush()
    print(f"\nsaved {DEST} ({os.path.getsize(DEST) / 1e6:.1f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
