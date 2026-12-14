#!/usr/bin/env python3
"""Fetch wiki pages updated after the HF snapshot date via the Danbooru API.

Writes one JSON file per page of 1000 results into _tmp/inc/.
"""
import json
import os
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
from argparse import ArgumentParser

PROXY = os.environ.get("DB_PROXY", "http://127.0.0.1:2333")
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "_tmp", "inc")
WIKI_DB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "site", "data", "wiki.db")
DEFAULT_SINCE = "2026-06-01"
FIELDS = "id,title,created_at,updated_at,other_names,body,is_locked,is_deleted"


def build_opener():
    handler = urllib.request.ProxyHandler({"http": PROXY, "https": PROXY})
    return urllib.request.build_opener(handler)


def detect_since():
    try:
        conn = sqlite3.connect(WIKI_DB)
        try:
            row = conn.execute("SELECT MAX(updated_at) FROM pages").fetchone()
        finally:
            conn.close()
        if row and row[0]:
            return row[0][:10]
    except Exception:  # noqa: BLE001
        pass
    return DEFAULT_SINCE


def fetch_page(opener, page, since, retries=3):
    query = urllib.parse.urlencode(
        {
            "search[updated_at]": ">" + since,
            "limit": 1000,
            "only": FIELDS,
            "page": page,
        }
    )
    url = "https://danbooru.donmai.us/wiki_pages.json?" + query
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "danbooru-wiki-offline/1.0"})
            with opener.open(req, timeout=120) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            print(f"  page {page} attempt {attempt + 1} failed: {exc}", flush=True)
            time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"page {page} failed after {retries} attempts")


def main():
    ap = ArgumentParser(description="Fetch wiki pages updated after the local snapshot")
    ap.add_argument("--since", default="", help="YYYY-MM-DD; default = max(updated_at) in wiki.db")
    args = ap.parse_args()
    since = args.since or detect_since()
    print("since:", since, flush=True)
    os.makedirs(OUT, exist_ok=True)
    opener = build_opener()
    page = 1
    total = 0
    while True:
        path = os.path.join(OUT, f"page-{page:04d}.json")
        if os.path.exists(path):
            rows = json.load(open(path, encoding="utf-8"))
            print(f"page {page}: cached {len(rows)}", flush=True)
        else:
            rows = fetch_page(opener, page, since)
            json.dump(rows, open(path, "w", encoding="utf-8"), ensure_ascii=False)
            print(f"page {page}: {len(rows)} rows", flush=True)
        total += len(rows)
        if len(rows) < 1000:
            break
        page += 1
        time.sleep(0.4)
    print(f"done: {page} pages, {total} rows", flush=True)


if __name__ == "__main__":
    sys.exit(main())
