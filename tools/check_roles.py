"""§8.2 semantic spot checks for roles.db (P0 smoke run)."""
import argparse
import os
import sqlite3
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "site", "data", "roles.db")


def one(conn, sql, params=()):
    return conn.execute(sql, params).fetchone()


def role_attrs(conn, tag, limit=20):
    r = one(conn, "SELECT id,posts,posts_strict,attr_count FROM role WHERE tag=?", (tag,))
    if not r:
        return None
    rows = conn.execute(
        "SELECT a.tag,c.posts,c.posts_strict,c.ratio,c.lift,a.in_wiki "
        "FROM cooc c JOIN attr a ON a.id=c.attr_id "
        "WHERE c.role_id=? ORDER BY c.ratio DESC, c.posts DESC LIMIT ?",
        (r[0], limit),
    ).fetchall()
    return r, rows


def attr_roles(conn, tag, limit=20, sort="lift"):
    a = one(conn, "SELECT id,role_count,posts,in_wiki FROM attr WHERE tag=?", (tag,))
    if not a:
        return None
    order = {"lift": "c.lift DESC, c.posts DESC", "ratio": "c.ratio DESC, c.posts DESC",
             "posts": "c.posts DESC"}.get(sort, "c.lift DESC")
    rows = conn.execute(
        "SELECT r.tag,c.posts,c.posts_strict,c.ratio,c.lift,r.wiki_id "
        "FROM cooc c JOIN role r ON r.id=c.role_id "
        "WHERE c.attr_id=? ORDER BY %s LIMIT ?" % order,
        (a[0], limit),
    ).fetchall()
    return a, rows


def show_role(conn, tag, limit=20):
    print("\n=== role: %s ===" % tag)
    res = role_attrs(conn, tag, limit)
    if not res:
        print("  (role not found)")
        return
    r, rows = res
    print("  posts=%d strict=%d attr_count=%d" % (r[1], r[2], r[3]))
    for i, (t, posts, strict, ratio, lift, in_wiki) in enumerate(rows, 1):
        print("  %2d. %-34s posts=%-6d strict=%-6d ratio=%.3f lift=%.2f wiki=%d"
              % (i, t, posts, strict, ratio, lift, in_wiki))


def show_attr(conn, tag, limit=20, sort="lift"):
    print("\n=== attr: %s (sort=%s) ===" % (tag, sort))
    res = attr_roles(conn, tag, limit, sort)
    if not res:
        print("  (attr not found - this tag does not exist in the 2026 dataset)")
        return
    a, rows = res
    print("  role_count=%d posts=%d in_wiki=%d" % (a[1], a[2], a[3]))
    for i, (t, posts, strict, ratio, lift, wiki_id) in enumerate(rows, 1):
        print("  %2d. %-40s posts=%-6d ratio=%.3f lift=%.2f wiki_id=%s"
              % (i, t, posts, ratio, lift, wiki_id))


def stats(conn):
    print("=== stats ===")
    for key in ("roles", "attrs", "cooc_rows", "posts_scanned", "built_at", "row_groups",
                "orphan_roles", "orphan_attrs"):
        row = one(conn, "SELECT value FROM meta WHERE key=?", (key,))
        print("  %-14s %s" % (key, row[0] if row else "-"))
    size = os.path.getsize(DB) / 1e6
    print("  db_size_mb     %.1f" % size)
    print("  attr_in_wiki   %d / %d" % (
        one(conn, "SELECT count(*) FROM attr WHERE in_wiki=1")[0],
        one(conn, "SELECT count(*) FROM attr")[0],
    ))
    t0 = time.time()
    one(conn, "SELECT count(*) FROM cooc WHERE role_id=1")
    print("  query_ms       %.1f" % ((time.time() - t0) * 1000))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=DB)
    ap.add_argument("--limit", type=int, default=20)
    args = ap.parse_args()
    if not os.path.exists(args.db):
        sys.exit("roles.db not found: " + args.db)
    conn = sqlite3.connect(args.db)
    try:
        stats(conn)
        show_role(conn, "hatsune_miku", args.limit)
        show_role(conn, "artoria_pendragon_(fate)", args.limit)
        show_attr(conn, "twintails", args.limit, "lift")
        show_attr(conn, "horns", args.limit, "lift")
        show_attr(conn, "otoko_no_ko", args.limit, "lift")
        show_attr(conn, "trap", args.limit, "lift")
        show_attr(conn, "china_dress", args.limit, "lift")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
