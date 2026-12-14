#!/usr/bin/env python3
"""Refresh role/attr wiki_id + in_wiki in roles.db after wiki.db changes.

The co-occurrence numbers come from the metadata snapshot and do NOT change when
wiki pages are updated; only the tag -> page id mapping needs a refresh.
"""
import os
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WIKI_DB = os.path.join(ROOT, "site", "data", "wiki.db")
ROLES_DB = os.path.join(ROOT, "site", "data", "roles.db")


def main():
    if not os.path.exists(WIKI_DB):
        sys.exit("wiki.db not found: " + WIKI_DB)
    if not os.path.exists(ROLES_DB):
        sys.exit("roles.db not found: " + ROLES_DB)

    wiki = {}
    w = sqlite3.connect(WIKI_DB)
    try:
        for pid, title, cat in w.execute("SELECT id, title, category FROM pages"):
            wiki[title.lower()] = (pid, cat)
    finally:
        w.close()

    r = sqlite3.connect(ROLES_DB)
    try:
        role_rows = r.execute("SELECT id, tag FROM role").fetchall()
        role_upd = []
        role_hit = 0
        for rid, tag in role_rows:
            hit = wiki.get(tag)
            if hit:
                role_hit += 1
            role_upd.append((hit[0] if hit else None, rid))
        r.executemany("UPDATE role SET wiki_id=? WHERE id=?", role_upd)

        attr_rows = r.execute("SELECT id, tag FROM attr").fetchall()
        attr_upd = []
        attr_hit = 0
        for aid, tag in attr_rows:
            hit = wiki.get(tag)
            in_wiki = 1 if (hit and hit[1] == 0) else 0
            if in_wiki:
                attr_hit += 1
            attr_upd.append((hit[0] if hit else None, in_wiki, aid))
        r.executemany("UPDATE attr SET wiki_id=?, in_wiki=? WHERE id=?", attr_upd)

        r.execute(
            "INSERT INTO meta(key,value) VALUES('wiki_refreshed_at',?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (__import__("time").strftime("%Y-%m-%dT%H:%M:%S"),),
        )
        r.commit()
    finally:
        r.close()
    print("roles: %d/%d have wiki pages" % (role_hit, len(role_rows)))
    print("attrs: %d/%d have wiki pages" % (attr_hit, len(attr_rows)))


if __name__ == "__main__":
    main()
