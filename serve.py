#!/usr/bin/env python3
"""Local server for the offline Danbooru wiki.

Serves the static site out of ./site and adds a few JSON endpoints backed by
the SQLite FTS5 index (data/wiki.db).  Everything binds to 127.0.0.1 only.
"""
import argparse
import html
import json
import os
import re
import socket
import sqlite3
import sys
import threading
import urllib.parse
import webbrowser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.abspath(__file__))
SITE = os.path.join(ROOT, "site")
DB_PATH = os.path.join(SITE, "data", "wiki.db")

CJK_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af]")
MARK_OPEN = "\x01"
MARK_CLOSE = "\x02"


def fts_query(text):
    """Turn user input into a safe FTS5 MATCH expression (prefix match per token)."""
    tokens = re.findall(r"[^\s\"'()*:^\-]+", text)
    parts = []
    for token in tokens[:8]:
        token = token.replace('"', "")
        if token:
            parts.append('"%s"*' % token)
    return " ".join(parts)


class Handler(SimpleHTTPRequestHandler):
    server_version = "DanbooruWikiOffline/1.0"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=SITE, **kwargs)

    def log_message(self, fmt, *args):
        if os.environ.get("DB_WIKI_VERBOSE"):
            super().log_message(fmt, *args)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path.startswith("/api/"):
            self.handle_api(parsed)
            return
        super().do_GET()

    def send_json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def handle_api(self, parsed):
        qs = urllib.parse.parse_qs(parsed.query)
        try:
            if parsed.path == "/api/health":
                self.api_health()
            elif parsed.path == "/api/search":
                self.api_search(qs)
            elif parsed.path == "/api/random":
                self.api_random()
            else:
                self.send_json({"error": "not found"}, 404)
        except BrokenPipeError:
            pass
        except Exception as exc:  # noqa: BLE001
            self.send_json({"error": str(exc)}, 500)

    def api_health(self):
        ok = os.path.exists(DB_PATH)
        count = 0
        if ok:
            conn = sqlite3.connect(DB_PATH)
            try:
                count = conn.execute("SELECT COUNT(*) FROM pages").fetchone()[0]
            finally:
                conn.close()
        self.send_json({"ok": ok, "count": count})

    def api_random(self):
        if not os.path.exists(DB_PATH):
            self.send_json({"error": "no full-text index"}, 501)
            return
        conn = sqlite3.connect(DB_PATH)
        try:
            row = conn.execute("SELECT id, title FROM pages ORDER BY RANDOM() LIMIT 1").fetchone()
        finally:
            conn.close()
        self.send_json({"id": row[0], "title": row[1]} if row else {})

    def api_search(self, qs):
        query = (qs.get("q") or [""])[0].strip()
        limit = min(int((qs.get("limit") or ["40"])[0] or 40), 100)
        if not query:
            self.send_json({"results": [], "mode": "empty"})
            return
        if not os.path.exists(DB_PATH):
            self.send_json({"results": [], "mode": "unavailable", "error": "no full-text index"}, 200)
            return

        results = []
        mode = "fts"
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        try:
            if CJK_RE.search(query):
                mode = "like"
                like = "%" + query.replace("%", "\\%").replace("_", "\\_") + "%"
                rows = conn.execute(
                    """
                    SELECT id, title, updated_at, aliases, body
                    FROM pages
                    WHERE title LIKE ? ESCAPE '\\' OR aliases LIKE ? ESCAPE '\\' OR body LIKE ? ESCAPE '\\'
                    ORDER BY CASE WHEN title LIKE ? ESCAPE '\\' THEN 0 ELSE 1 END, length(title)
                    LIMIT ?
                    """,
                    (like, like, like, like, limit),
                ).fetchall()
                for row in rows:
                    title, aliases, body = row["title"], row["aliases"] or "", row["body"] or ""
                    low = query.lower()
                    if low in title.lower():
                        snippet = ""
                    elif low in aliases.lower():
                        snippet = highlight(aliases.replace("\n", " · ")[:240], query)
                    else:
                        snippet = highlight(clean_dtext(extract_around(body, query)), query)
                    results.append(
                        {
                            "id": row["id"],
                            "title": title,
                            "updated_at": row["updated_at"],
                            "snippet": snippet,
                        }
                    )
            else:
                match = fts_query(query)
                if not match:
                    self.send_json({"results": [], "mode": "empty"})
                    return
                rows = conn.execute(
                    """
                    SELECT p.id, p.title, p.updated_at,
                           snippet(pages_fts, -1, ?, ?, '…', 22) AS snip
                    FROM pages_fts JOIN pages p ON p.id = pages_fts.rowid
                    WHERE pages_fts MATCH ?
                    ORDER BY rank
                    LIMIT ?
                    """,
                    (MARK_OPEN, MARK_CLOSE, match, limit),
                ).fetchall()
                for row in rows:
                    results.append(
                        {
                            "id": row["id"],
                            "title": row["title"],
                            "updated_at": row["updated_at"],
                            "snippet": render_snippet(clean_dtext(row["snip"] or "")),
                        }
                    )
        finally:
            conn.close()
        self.send_json({"results": results, "mode": mode, "query": query})


DTEXT_LINK_RE = re.compile(r"\[\[([^\[\]|]+)\|([^\]]+)\]\]")
DTEXT_LINK2_RE = re.compile(r"\[\[([^\[\]]+)\]\]")
DTEXT_EXT_RE = re.compile(r'"[^"\n]+":(?:https?://|/)[^\s<]*')
DTEXT_TAG_RE = re.compile(r"\[\/?(?:b|i|u|s|spoiler|tn|math|code|quote)\]", re.I)
DTEXT_EXPAND_RE = re.compile(r"\[\/?expand(?:=[^\]]*)?\]", re.I)
DTEXT_HEAD_RE = re.compile(r"(?m)^\s*h[1-6]\.\s*")
DTEXT_POST_RE = re.compile(r"!post #\d+|!asset #\d+")
DTEXT_TEMPLATE_RE = re.compile(r"\{\{[^{}\n]+\}\}")


def clean_dtext(text):
    text = DTEXT_LINK_RE.sub(r"\2", text)
    text = DTEXT_LINK2_RE.sub(r"\1", text)
    text = DTEXT_EXT_RE.sub("", text)
    text = DTEXT_TAG_RE.sub("", text)
    text = DTEXT_EXPAND_RE.sub("", text)
    text = DTEXT_HEAD_RE.sub("", text)
    text = DTEXT_POST_RE.sub("", text)
    text = DTEXT_TEMPLATE_RE.sub("", text)
    text = re.sub(r"(?m)^\s*[*#]+\s*", "", text)
    text = re.sub(r"\[\[|\]\]", "", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def extract_around(body, needle, width=180):
    pos = body.lower().find(needle.lower())
    if pos < 0:
        return body[: width * 2]
    start = max(0, pos - width)
    end = min(len(body), pos + len(needle) + width)
    return ("…" if start else "") + body[start:end] + ("…" if end < len(body) else "")


def render_snippet(raw):
    """Escape snippet text, then turn the sentinel markers into <mark> tags."""
    parts = raw.split(MARK_OPEN)
    out = [html.escape(parts[0])]
    for part in parts[1:]:
        if MARK_CLOSE in part:
            hit, rest = part.split(MARK_CLOSE, 1)
            out.append("<mark>" + html.escape(hit) + "</mark>" + html.escape(rest))
        else:
            out.append(html.escape(part))
    return "".join(out)


def highlight(text, needle):
    escaped = html.escape(text)
    escaped_needle = html.escape(needle)
    if not escaped_needle:
        return escaped
    return re.sub(re.escape(escaped_needle), lambda m: "<mark>" + m.group(0) + "</mark>", escaped, flags=re.IGNORECASE)


def free_port(preferred):
    for port in range(preferred, preferred + 30):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise SystemExit("no free port found")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()

    if not os.path.isdir(SITE):
        raise SystemExit(f"site directory missing: {SITE}")
    port = free_port(args.port)
    url = f"http://127.0.0.1:{port}/"
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    print(f"Danbooru Wiki (offline) -> {url}")
    print("Ctrl+C to stop.")
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    sys.exit(main())
