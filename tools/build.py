#!/usr/bin/env python3
"""Build the offline Danbooru wiki site.

Reads the HuggingFace snapshot (_tmp/wiki.jsonl) plus incremental API dumps
(_tmp/inc/*.json) and emits:

  site/data/meta.json          site statistics + letter index
  site/data/index.json         compact [id, title, aliases] index
  site/data/recent.json        recently updated pages
  site/data/pages/NNNN.json    page shards (SHARD_SIZE pages each)
  site/data/wiki.db            SQLite FTS5 full-text index (optional)
"""
import argparse
import glob
import json
import os
import re
import sqlite3
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "_tmp", "wiki.jsonl")
INC_DIR = os.path.join(ROOT, "_tmp", "inc")
TAG_META_PATH = os.path.join(ROOT, "_tmp", "tag_meta.json")
SITE = os.path.join(ROOT, "site")
DATA = os.path.join(SITE, "data")

SHARD_SIZE = 1000
SNAPSHOT = "2026-06-01"
CATEGORY_NAMES = {0: "general", 1: "artist", 3: "copyright", 4: "character", 5: "meta"}


def load_tag_meta():
    if not os.path.exists(TAG_META_PATH):
        print(f"note: {TAG_META_PATH} not found, categories will be empty", flush=True)
        return {}
    with open(TAG_META_PATH, encoding="utf-8") as fh:
        data = json.load(fh)
    print(f"loaded tag metadata for {len(data)} tags", flush=True)
    return data


def load_pages(skip_inc=False):
    pages = {}
    if os.path.exists(SRC):
        print(f"reading {SRC} ...", flush=True)
        with open(SRC, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                d = json.loads(line)
                if d.get("is_deleted"):
                    continue
                pages[d["id"]] = d
    inc_files = [] if skip_inc else sorted(glob.glob(os.path.join(INC_DIR, "page-*.json")))
    print(f"merging {len(inc_files)} incremental files ...", flush=True)
    for path in inc_files:
        with open(path, encoding="utf-8") as fh:
            for d in json.load(fh):
                if d.get("is_deleted"):
                    continue
                cur = pages.get(d["id"])
                if cur is None:
                    pages[d["id"]] = d
                else:
                    for key in ("title", "body", "other_names", "updated_at", "created_at", "is_locked"):
                        if key in d:
                            cur[key] = d[key]
    return list(pages.values())


def clean_text(text):
    if not text:
        return ""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def write_json(path, obj, indent=None, ensure_ascii=False):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=ensure_ascii, separators=(",", ":") if indent is None else None, indent=indent)
    os.replace(tmp, path)


def build_site(pages, with_fts=True):
    os.makedirs(DATA, exist_ok=True)
    pages_dir = os.path.join(DATA, "pages")
    os.makedirs(pages_dir, exist_ok=True)
    for old in glob.glob(os.path.join(pages_dir, "*.json")):
        os.remove(old)

    pages.sort(key=lambda p: (p.get("title") or "").casefold())
    count = len(pages)
    tag_meta = load_tag_meta()
    category_counts = {}

    print(f"writing {count} entries in shards of {SHARD_SIZE} ...", flush=True)
    index = []
    for start in range(0, count, SHARD_SIZE):
        chunk = pages[start : start + SHARD_SIZE]
        rows = []
        for p in chunk:
            title = p.get("title") or ""
            aliases = [a for a in (p.get("other_names") or []) if a]
            body = clean_text(p.get("body"))
            cat, post_count, deprecated = tag_meta.get(title, [None, 0, 0])
            rows.append([p["id"], title, body, aliases, p.get("updated_at") or "", cat, post_count])
            index.append([p["id"], title, "\n".join(aliases), cat])
            if cat is not None:
                category_counts[cat] = category_counts.get(cat, 0) + 1
        write_json(os.path.join(pages_dir, f"{start // SHARD_SIZE:04d}.json"), rows)

    print("writing index.json ...", flush=True)
    write_json(os.path.join(DATA, "index.json"), index)

    # letter buckets for the browse view
    letters = {}
    for pos, (pid, title, aliases, category) in enumerate(index):
        ch = title[0].upper() if title else "#"
        key = ch if ch.isascii() and ch.isalnum() else "#"
        bucket = letters.setdefault(key, {"first": pos, "count": 0})
        bucket["count"] += 1
    letter_list = [{"key": k, **v} for k, v in sorted(letters.items())]

    recent = sorted(pages, key=lambda p: p.get("updated_at") or "", reverse=True)[:500]
    recent_rows = [[p["id"], p.get("title") or "", p.get("updated_at") or ""] for p in recent]
    write_json(os.path.join(DATA, "recent.json"), recent_rows)

    alias_count = sum(len([a for a in (p.get("other_names") or []) if a]) for p in pages)
    help_count = sum(1 for p in pages if (p.get("title") or "").startswith("help:"))
    meta = {
        "count": count,
        "aliases": alias_count,
        "help_count": help_count,
        "shard_size": SHARD_SIZE,
        "shards": (count + SHARD_SIZE - 1) // SHARD_SIZE,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "snapshot": SNAPSHOT,
        "letters": letter_list,
        "has_fts": with_fts,
        "category_counts": {
            CATEGORY_NAMES.get(k, str(k)): v for k, v in sorted(category_counts.items())
        },
    }
    write_json(os.path.join(DATA, "meta.json"), meta, indent=2)
    write_json(os.path.join(DATA, "help.json"), [[p["id"], p["title"]] for p in pages if (p.get("title") or "").startswith("help:")])

    if with_fts:
        build_fts(pages, tag_meta)


def build_fts(pages, tag_meta=None):
    tag_meta = tag_meta or {}
    db_path = os.path.join(DATA, "wiki.db")
    if os.path.exists(db_path):
        os.remove(db_path)
    print(f"building SQLite FTS5 index ({len(pages)} rows) ...", flush=True)
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        PRAGMA journal_mode=OFF;
        PRAGMA synchronous=OFF;
        PRAGMA temp_store=MEMORY;
        CREATE TABLE pages(
            id INTEGER PRIMARY KEY,
            title TEXT NOT NULL,
            aliases TEXT NOT NULL DEFAULT '',
            body TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT '',
            category INTEGER,
            post_count INTEGER NOT NULL DEFAULT 0
        );
        CREATE VIRTUAL TABLE pages_fts USING fts5(
            title, aliases, body,
            tokenize='unicode61 remove_diacritics 2'
        );
        CREATE TABLE titles(id INTEGER PRIMARY KEY, title TEXT NOT NULL, title_lower TEXT NOT NULL, category INTEGER);
        CREATE TABLE alias_map(alias TEXT NOT NULL, id INTEGER NOT NULL);
        """
    )
    rows = []
    fts_rows = []
    title_rows = []
    for p in pages:
        title = p.get("title") or ""
        aliases = "\n".join(a for a in (p.get("other_names") or []) if a)
        body = clean_text(p.get("body"))
        cat, post_count, _deprecated = tag_meta.get(title, [None, 0, 0])
        rows.append((p["id"], title, aliases, body, p.get("updated_at") or "", cat, post_count))
        fts_rows.append((p["id"], title, aliases, body))
        title_rows.append((p["id"], title, title.lower(), cat))
    conn.executemany(
        "INSERT INTO pages(id,title,aliases,body,updated_at,category,post_count) VALUES(?,?,?,?,?,?,?)",
        rows,
    )
    conn.executemany("INSERT INTO pages_fts(rowid,title,aliases,body) VALUES(?,?,?,?)", fts_rows)
    alias_rows = []
    for p in pages:
        for alias in p.get("other_names") or []:
            if alias:
                alias_rows.append((alias.lower(), p["id"]))
    conn.executemany("INSERT INTO titles(id,title,title_lower,category) VALUES(?,?,?,?)", title_rows)
    conn.executemany("INSERT INTO alias_map(alias,id) VALUES(?,?)", alias_rows)
    conn.execute("CREATE INDEX idx_titles_lower ON titles(title_lower)")
    conn.execute("CREATE INDEX idx_alias_map ON alias_map(alias)")
    conn.commit()
    conn.execute("INSERT INTO pages_fts(pages_fts) VALUES('optimize')")
    conn.commit()
    conn.close()
    print(f"  wrote {db_path} ({os.path.getsize(db_path) / 1e6:.1f} MB)", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-fts", action="store_true", help="skip the SQLite full-text index")
    ap.add_argument("--no-inc", action="store_true", help="ignore _tmp/inc incremental dumps")
    args = ap.parse_args()
    t0 = time.time()
    pages = load_pages(skip_inc=args.no_inc)
    print(f"loaded {len(pages)} pages in {time.time() - t0:.1f}s", flush=True)
    build_site(pages, with_fts=not args.no_fts)
    print(f"done in {time.time() - t0:.1f}s", flush=True)


if __name__ == "__main__":
    main()
