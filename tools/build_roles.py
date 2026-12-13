"""Build the character x attribute co-occurrence index (P0 smoke run).

Reads a subset of Danbooru metadata parquet (row-group sampling, so only the
needed byte ranges are fetched over HTTP), accumulates role/attr/cooc counters,
and writes site/data/roles.db. The existing wiki.db (pages/pages_fts) is only
read for tag -> id/category mapping and is never modified.
"""
import argparse
import os
import sqlite3
import sys
import time
from collections import defaultdict

import fsspec
import pyarrow.parquet as pq

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WIKI_DB = os.path.join(ROOT, "site", "data", "wiki.db")
OUT_DB = os.path.join(ROOT, "site", "data", "roles.db")
TMP_DIR = os.path.join(ROOT, "_tmp", "roles")
SOURCE_URL = (
    "https://huggingface.co/datasets/ThetaCursed/danbooru-2026-clean-metadata"
    "/resolve/main/danbooru2026_clean.parquet"
)

ROLE_CATEGORY = 4
ATTR_CATEGORY = 0

# Tags that describe the picture rather than the character (plan 4.4).
BLACKLIST = {
    "1girl", "1boy", "2girls", "2boys", "3girls", "3boys",
    "multiple_girls", "multiple_boys", "multiple_others",
    "solo", "solo_focus",
    "highres", "absurdres", "lowres", "huge_filesize", "incredibly_absurdres",
    "commentary", "english_commentary", "translated",
    "chinese_text", "english_text", "japanese_text", "korean_text",
    "artist_name", "character_name", "copyright_name",
    "signature", "watermark", "web_address", "dated",
    "bad_id", "bad_pixiv_id", "md5_mismatch", "scan", "third-party_edit",
    "twitter_username", "pixiv_username", "patreon_username",
}

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA page_size=8192;

CREATE TABLE role (
    id          INTEGER PRIMARY KEY,
    tag         TEXT NOT NULL UNIQUE,
    display     TEXT,
    wiki_id     INTEGER,
    posts       INTEGER NOT NULL,
    posts_strict INTEGER NOT NULL,
    attr_count  INTEGER NOT NULL
);
CREATE INDEX idx_role_posts ON role(posts DESC);
CREATE INDEX idx_role_wiki  ON role(wiki_id);

CREATE TABLE attr (
    id         INTEGER PRIMARY KEY,
    tag        TEXT NOT NULL UNIQUE,
    wiki_id    INTEGER,
    in_wiki    INTEGER NOT NULL,
    role_count INTEGER NOT NULL,
    posts      INTEGER NOT NULL,
    low_conf   INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX idx_attr_roles ON attr(role_count DESC);
CREATE INDEX idx_attr_tag   ON attr(tag);

CREATE TABLE cooc (
    role_id    INTEGER NOT NULL,
    attr_id    INTEGER NOT NULL,
    posts      INTEGER NOT NULL,
    posts_strict INTEGER NOT NULL,
    ratio      REAL NOT NULL,
    lift       REAL NOT NULL,
    PRIMARY KEY (role_id, attr_id)
) WITHOUT ROWID;
CREATE INDEX idx_cooc_attr  ON cooc(attr_id, posts DESC);
CREATE INDEX idx_cooc_ratio ON cooc(role_id, ratio DESC);

CREATE TABLE role_copyright (
    role_id   INTEGER NOT NULL,
    copyright TEXT NOT NULL,
    posts     INTEGER NOT NULL,
    PRIMARY KEY (role_id, copyright)
) WITHOUT ROWID;
CREATE INDEX idx_rc_copyright ON role_copyright(copyright, posts DESC);

CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
"""


def load_wiki_map():
    if not os.path.exists(WIKI_DB):
        sys.exit("wiki.db not found: " + WIKI_DB)
    conn = sqlite3.connect(WIKI_DB)
    try:
        rows = conn.execute("SELECT id, title, category FROM pages").fetchall()
    finally:
        conn.close()
    m = {}
    for pid, title, cat in rows:
        m[title.lower()] = (pid, cat)
    return m


def pick_row_groups(pf, target_rows, max_groups):
    n = pf.metadata.num_row_groups
    if n <= 0:
        return [0]
    per = max(1.0, pf.metadata.num_rows / n)
    want = max(1, min(max_groups, int(target_rows / per) or 1))
    if want >= n:
        return list(range(n))
    if want == 1:
        return [n // 2]
    return sorted({int(i * (n - 1) / (want - 1)) for i in range(want)})


def run(args):
    os.makedirs(TMP_DIR, exist_ok=True)
    out_tmp = args.out + ".tmp"
    if os.path.exists(out_tmp):
        os.remove(out_tmp)

    print("[1/5] loading wiki tag map ...")
    wiki = load_wiki_map()
    print("      wiki tags:", len(wiki))

    print("[2/5] opening remote parquet:", args.source)
    fs = fsspec.filesystem("https", client_kwargs={"trust_env": True})
    f = fs.open(args.source, "rb", block_size=32 * 1024 * 1024, cache_type="none")
    pf = pq.ParquetFile(f)
    groups = pick_row_groups(pf, args.rows, args.max_groups)
    print("      file rows:", pf.metadata.num_rows, "row groups:", pf.metadata.num_row_groups)
    print("      sampling row groups:", groups)

    role_posts = defaultdict(int)
    role_strict = defaultdict(int)
    attr_posts = defaultdict(int)
    cooc = defaultdict(lambda: [0, 0])
    role_copy = defaultdict(lambda: defaultdict(int))
    total = 0
    started = time.time()
    cols = ["tag_string_character", "tag_string_general", "tag_string_copyright"]
    for gi, g in enumerate(groups):
        table = pf.read_row_group(g, columns=cols)
        chars_col = table.column(0).to_pylist()
        gen_col = table.column(1).to_pylist()
        copy_col = table.column(2).to_pylist()
        for chars_s, gen_s, copy_s in zip(chars_col, gen_col, copy_col):
            chars = []
            for c in (chars_s or "").split():
                w = wiki.get(c)
                if w is not None and w[1] != ROLE_CATEGORY:
                    continue
                chars.append(c)
            if not chars:
                continue
            gen_tags = (gen_s or "").split()
            attrs = [a for a in gen_tags if a and a not in BLACKLIST]
            if not attrs:
                continue
            total += 1
            # Danbooru stacks variant character tags (saber + artoria_pendragon_(fate)),
            # so len(chars)==1 is too strict. "solo" means a single visible person.
            strict = "solo" in gen_tags
            for c in chars:
                role_posts[c] += 1
                if strict:
                    role_strict[c] += 1
                for a in attrs:
                    cell = cooc[(c, a)]
                    cell[0] += 1
                    if strict:
                        cell[1] += 1
            for a in attrs:
                attr_posts[a] += 1
            for cop in (copy_s or "").split():
                for c in chars:
                    role_copy[c][cop] += 1
        print(
            "      group %d/%d rows_used=%d cooc_keys=%d (%.1fs)"
            % (gi + 1, len(groups), total, len(cooc), time.time() - started),
            flush=True,
        )

    if total == 0:
        sys.exit("no usable posts")
    print("[3/5] writing roles.db.tmp ... total_posts=%d cooc_keys=%d" % (total, len(cooc)))

    conn = sqlite3.connect(out_tmp)
    try:
        conn.executescript(SCHEMA)
        conn.execute("PRAGMA synchronous=OFF")
        conn.execute("PRAGMA cache_size=-1000000")

        role_rows = []
        role_id = {}
        next_id = 1
        for tag, posts in sorted(role_posts.items(), key=lambda kv: (-kv[1], kv[0])):
            if posts < args.min_role_posts:
                continue
            w = wiki.get(tag)
            wiki_id = w[0] if w else None
            display = tag.replace("_", " ").title()
            role_id[tag] = next_id
            role_rows.append((next_id, tag, display, wiki_id, posts, role_strict.get(tag, 0), 0))
            next_id += 1

        attr_role_count = defaultdict(int)
        for (r, a), (loose, strict) in cooc.items():
            if r in role_id:
                attr_role_count[a] += 1

        attr_rows = []
        attr_id = {}
        aid = 1
        for tag, posts in sorted(attr_posts.items(), key=lambda kv: (-attr_role_count.get(kv[0], 0), kv[0])):
            rc = attr_role_count.get(tag, 0)
            w = wiki.get(tag)
            in_wiki = 1 if (w is not None and w[1] == ATTR_CATEGORY) else 0
            wiki_id = w[0] if w else None
            attr_id[tag] = aid
            attr_rows.append((aid, tag, wiki_id, in_wiki, rc, posts, 1 if rc < 5 else 0))
            aid += 1

        conn.executemany(
            "INSERT INTO role(id,tag,display,wiki_id,posts,posts_strict,attr_count) VALUES(?,?,?,?,?,?,?)",
            role_rows,
        )
        conn.executemany(
            "INSERT INTO attr(id,tag,wiki_id,in_wiki,role_count,posts,low_conf) VALUES(?,?,?,?,?,?,?)",
            attr_rows,
        )

        cooc_rows = []
        for (r, a), (loose, strict) in cooc.items():
            rid = role_id.get(r)
            aid_val = attr_id.get(a)
            if rid is None or aid_val is None or loose < args.min_cooc_posts:
                continue
            strict_posts = role_strict.get(r, 0)
            base = strict_posts if strict_posts else role_posts[r]
            ratio = strict / base if base else 0.0
            attr_rate = attr_posts[a] / total if total else 0.0
            lift = ratio / attr_rate if attr_rate > 0 else 0.0
            cooc_rows.append((rid, aid_val, loose, strict, round(ratio, 6), round(lift, 4)))
        conn.executemany(
            "INSERT INTO cooc(role_id,attr_id,posts,posts_strict,ratio,lift) VALUES(?,?,?,?,?,?)",
            cooc_rows,
        )
        conn.execute(
            "UPDATE role SET attr_count=(SELECT COUNT(*) FROM cooc c WHERE c.role_id=role.id)"
        )

        rc_rows = []
        for tag, cop_map in role_copy.items():
            rid = role_id.get(tag)
            if rid is None:
                continue
            for cop, posts in cop_map.items():
                rc_rows.append((rid, cop, posts))
        conn.executemany(
            "INSERT INTO role_copyright(role_id,copyright,posts) VALUES(?,?,?)", rc_rows
        )

        orphan_roles = sum(1 for r in role_rows if r[3] is None)
        orphan_attrs = sum(1 for a in attr_rows if a[3] == 0)
        meta = {
            "source_dataset": "ThetaCursed/danbooru-2026-clean-metadata (row-group sample)",
            "source_url": args.source,
            "built_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "posts_scanned": str(total),
            "row_groups": ",".join(str(g) for g in groups),
            "strict_rule": "len(tag_string_character)==1",
            "min_role_posts": str(args.min_role_posts),
            "min_cooc_posts": str(args.min_cooc_posts),
            "schema_version": "1",
            "roles": str(len(role_rows)),
            "attrs": str(len(attr_rows)),
            "cooc_rows": str(len(cooc_rows)),
            "orphan_roles": str(orphan_roles),
            "orphan_attrs": str(orphan_attrs),
        }
        conn.executemany("INSERT INTO meta(key,value) VALUES(?,?)", sorted(meta.items()))
        conn.commit()
        conn.execute("ANALYZE")
        conn.execute("PRAGMA optimize")
        conn.commit()
    finally:
        conn.close()

    size = os.path.getsize(out_tmp)
    os.replace(out_tmp, args.out)
    print(
        "[4/5] wrote %s  %.1f MB  roles=%d attrs=%d cooc=%d posts=%d"
        % (args.out, size / 1e6, len(role_rows), len(attr_rows), len(cooc_rows), total)
    )
    print(
        "[5/5] orphan roles=%d (%.1f%%) orphan attrs=%d (%.1f%%)"
        % (
            orphan_roles,
            100.0 * orphan_roles / max(1, len(role_rows)),
            orphan_attrs,
            100.0 * orphan_attrs / max(1, len(attr_rows)),
        )
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rows", type=int, default=1_000_000)
    ap.add_argument("--max-groups", type=int, default=10)
    ap.add_argument("--out", default=OUT_DB)
    ap.add_argument("--source", default=SOURCE_URL)
    ap.add_argument("--min-role-posts", type=int, default=3)
    ap.add_argument("--min-cooc-posts", type=int, default=2)
    run(ap.parse_args())


if __name__ == "__main__":
    main()
