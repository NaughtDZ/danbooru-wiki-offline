#!/usr/bin/env python3
"""Fetch wiki pages updated after the HF snapshot date via the Danbooru API.

Writes one JSON file per page of 1000 results into _tmp/inc/.
"""
import json
import os
import sys
import time
import urllib.parse
import urllib.request

PROXY = os.environ.get("DB_PROXY", "http://127.0.0.1:2333")
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "_tmp", "inc")
SINCE = "2026-06-01"
FIELDS = "id,title,created_at,updated_at,other_names,body,is_locked,is_deleted"


def build_opener():
    handler = urllib.request.ProxyHandler({"http": PROXY, "https": PROXY})
    return urllib.request.build_opener(handler)


def fetch_page(opener, page, retries=3):
    query = urllib.parse.urlencode(
        {
            "search[updated_at]": ">" + SINCE,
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
            rows = fetch_page(opener, page)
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
