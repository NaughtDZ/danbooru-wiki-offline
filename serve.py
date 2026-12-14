#!/usr/bin/env python3
"""Local server for the offline Danbooru wiki.

Serves the static site out of ./site and exposes a JSON HTTP API backed by
the SQLite FTS5 index (data/wiki.db).  Everything binds to 127.0.0.1 only.

API docs:   http://127.0.0.1:8765/api.html
OpenAPI:    http://127.0.0.1:8765/api/v1/openapi.json
"""
import argparse
import json
import html
import math
import os
import re
import socket
import sqlite3
import sys
import threading
import urllib.parse
import webbrowser
import difflib
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

try:
    import embed as embed_mod
except Exception:  # noqa: BLE001
    embed_mod = None

from concept_lexicon import CONCEPT_STOP, CONCEPT_SYNONYMS

ROOT = os.path.dirname(os.path.abspath(__file__))
SITE = os.path.join(ROOT, "site")
DB_PATH = os.path.join(SITE, "data", "wiki.db")
ROLES_DB = os.path.join(SITE, "data", "roles.db")
META_PATH = os.path.join(SITE, "data", "meta.json")

CJK_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af]")
MARK_OPEN = "\x01"
MARK_CLOSE = "\x02"
MAX_POST_BYTES = 2 * 1024 * 1024

CATEGORY_NAMES = {0: "general", 1: "artist", 3: "copyright", 4: "character", 5: "meta"}
CATEGORY_IDS = {name: cid for cid, name in CATEGORY_NAMES.items()}
QUALITY_TAGS = {
    "highres", "absurdres", "incredibly_absurdres", "very_highres", "lowres", "high_resolution", "4k", "8k",
    "masterpiece", "best_quality", "good_quality", "normal_quality", "low_quality", "worst_quality",
    "great_quality", "amazing_quality", "ultra_quality", "high_quality", "bad_quality",
    "wallpaper", "official_art", "game_cg", "promotional_art", "illustration",
    "screenshot", "scan", "upscaled", "ai-generated", "ai_assisted",
}

# --------------------------------------------------------------------------
# DText helpers
# --------------------------------------------------------------------------

DTEXT_LINK_RE = re.compile(r"\[\[([^\[\]|]+)\|([^\]]+)\]\]")
DTEXT_LINK2_RE = re.compile(r"\[\[([^\[\]]+)\]\]")
DTEXT_EXT_RE = re.compile(r'"[^"\n]+":(?:https?://|/)[^\s<]*')
DTEXT_TAG_RE = re.compile(r"\[\/?(?:b|i|u|s|spoiler|tn|math|code|quote)\]", re.I)
DTEXT_EXPAND_RE = re.compile(r"\[\/?expand(?:=[^\]]*)?\]", re.I)
DTEXT_HEAD_RE = re.compile(r"(?m)^\s*h[1-6]\.\s*")
DTEXT_POST_RE = re.compile(r"!post #\d+|!asset #\d+")
DTEXT_TEMPLATE_RE = re.compile(r"\{\{[^{}\n]+\}\}")


def clean_dtext(text):
    """One-line plain text, used for search snippets."""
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


def _inline_dtext(s, mode):
    s = DTEXT_LINK_RE.sub(lambda m: m.group(2), s)
    s = DTEXT_LINK2_RE.sub(lambda m: m.group(1), s)
    if mode == "markdown":
        s = re.sub(r'"([^"\n]+)":(https?://[^\s<]+)', r"[\1](\2)", s)
        s = re.sub(
            r'"([^"\n]+)":(/[^\s<]*)',
            lambda m: "[%s](https://danbooru.donmai.us%s)" % (m.group(1), m.group(2)),
            s,
        )
    else:
        s = re.sub(r'"([^"\n]+)":(https?://[^\s<]+|/[^\s<]*)', r"\1", s)
    s = re.sub(r"\[(b|i|u|s|spoiler|tn)\](.*?)\[/\1\]", r"\2", s, flags=re.I | re.S)
    s = re.sub(r"\[math\](.*?)\[/math\]", r"`\1`", s, flags=re.I | re.S)
    s = re.sub(r"\[code\](.*?)\[/code\]", lambda m: "`%s`" % m.group(1).strip(), s, flags=re.I | re.S)
    s = re.sub(r"\{\{[^{}\n]+\}\}", "", s)
    s = re.sub(r"!post #\d+|!asset #\d+", "", s)
    s = re.sub(r"\[\/?(?:expand|quote)(?:=[^\]]*)?\]", "", s, flags=re.I)
    return s.strip()


def dtext_to_markdown(body, mode="markdown"):
    """Convert Danbooru DText to Markdown, or to plain text when mode == 'text'."""
    lines = (body or "").replace("\r\n", "\n").split("\n")
    out = []
    in_code = False
    code = []
    for line in lines:
        stripped = line.strip()
        if not in_code and stripped.lower().startswith("[code]"):
            rest = stripped.split("[code]", 1)[1]
            if "[/code]" in rest:
                out.append("```\n" + rest.split("[/code]")[0] + "\n```")
            else:
                in_code = True
                code = [rest] if rest.strip() else []
            continue
        if in_code:
            if "[/code]" in line:
                code.append(line.split("[/code]")[0])
                out.append("```\n" + "\n".join(code).rstrip() + "\n```")
                in_code = False
            else:
                code.append(line)
            continue
        m = re.match(r"^\s*h([1-6])(?:#[\w:.-]+)?\.\s*(.*)$", line)
        if m:
            out.append("#" * min(6, int(m.group(1))) + " " + _inline_dtext(m.group(2), mode))
            continue
        m = re.match(r"^(\*+|#+)\s+(.*)$", line)
        if m:
            depth = len(m.group(1))
            prefix = "  " * (depth - 1)
            out.append(prefix + ("- " if m.group(1)[0] == "*" else "1. ") + _inline_dtext(m.group(2), mode))
            continue
        if re.match(r"^\s*\[quote\]", line):
            body_line = re.sub(r"^\s*\[quote\]\s*", "", line)
            out.append("> " + _inline_dtext(body_line, mode))
            continue
        if re.match(r"^\s*\[/quote\]", line):
            continue
        out.append(_inline_dtext(line, mode) if stripped else "")
    text = "\n".join(out)
    text = re.sub(r"\n{3,}", "\n\n", text)
    if mode == "text":
        text = re.sub(r"(?m)^#{1,6}\s*", "", text)
        text = re.sub(r"(?m)^\s*[-*]\s+", "  ", text)
        text = re.sub(r"(?m)^>\s*", "", text)
        text = text.replace("`", "")
    return text.strip()


def make_summary(body, limit=320):
    md = dtext_to_markdown(body, "text")
    for para in md.split("\n\n"):
        p = para.strip()
        if p and not p.startswith("#"):
            return p[:limit] + ("…" if len(p) > limit else "")
    return ""


def extract_headings(body):
    out = []
    for m in re.finditer(r"(?m)^\s*h([1-6])(?:#([\w:.-]+))?\.\s*(.*)$", body or ""):
        out.append({"level": int(m.group(1)), "anchor": m.group(2) or "", "text": clean_dtext(m.group(3))})
    return out


def extract_links(body):
    seen = []
    for m in re.finditer(r"\[\[([^\[\]|]+)(?:\|([^\]]+))?\]\]", body or ""):
        target = m.group(1).strip()
        if target and target not in seen:
            seen.append(target)
    return seen


def fts_query(text):
    """Turn user input into a safe FTS5 MATCH expression (prefix match per token)."""
    tokens = re.findall(r"[^\s\"'()*:^\-]+", text)
    parts = []
    for token in tokens[:8]:
        token = token.replace('"', "")
        if token:
            parts.append('"%s"*' % token)
    return " ".join(parts)


def highlight(text, needle):
    escaped = html.escape(text)
    escaped_needle = html.escape(needle)
    if not escaped_needle:
        return escaped
    return re.sub(re.escape(escaped_needle), lambda m: "<mark>" + m.group(0) + "</mark>", escaped, flags=re.IGNORECASE)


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


def extract_around(body, needle, width=180):
    pos = body.lower().find(needle.lower())
    if pos < 0:
        return body[: width * 2]
    start = max(0, pos - width)
    end = min(len(body), pos + len(needle) + width)
    return ("…" if start else "") + body[start:end] + ("…" if end < len(body) else "")


# --------------------------------------------------------------------------
# Prompt parsing
# --------------------------------------------------------------------------

TAG_SPLIT_RE = re.compile(r"[,;\n]+")


def parse_prompt(text):
    """Parse a Stable-Diffusion style prompt into tags with weights."""
    items = []
    for raw in TAG_SPLIT_RE.split(text or ""):
        raw = raw.strip()
        if not raw:
            continue
        if raw.startswith("<") and raw.endswith(">"):
            items.append({"raw": raw, "tag": raw, "type": "control", "weight": 1.0})
            continue
        weight = 1.0
        t = raw
        m = re.match(r"^\((.*):([0-9.]+)\)$", t)
        if m:
            t, weight = m.group(1).strip(), float(m.group(2))
        elif t.startswith("(") and t.endswith(")"):
            t = t[1:-1].strip()
        elif t.startswith("{") and t.endswith("}"):
            t = t[1:-1].strip()
            weight = 1.1
        elif t.startswith("[") and t.endswith("]"):
            t = t[1:-1].strip()
            weight = 0.9
        m = re.match(r"^(.*?):([0-9.]+)$", t)
        if m and not t.lower().startswith(("http", "help")):
            t, weight = m.group(1).strip(), float(m.group(2))
        t = re.sub(r"\s+", "_", t.strip().lower())
        items.append({"raw": raw, "tag": t, "type": "tag", "weight": round(weight, 3)})
    return items


def concept_terms(query):
    """Split a natural-language concept into hard (literal) and soft (synonym) terms."""
    tokens = re.findall(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]+", query or "")
    hard, soft = [], []
    for token in tokens:
        if token.isascii():
            hard.append(token.lower())
            continue
        if token in CONCEPT_STOP:
            continue
        for cn, syns in CONCEPT_SYNONYMS.items():
            if not cn.isascii() and cn in token:
                soft.extend(syns)
    hard = list(dict.fromkeys(hard))
    soft = [s for s in dict.fromkeys(soft) if s not in hard]
    return hard, soft


def concept_stages(hard, soft):
    """Query stages from strict to loose."""
    stages = []
    fts_hard = " AND ".join('"%s"*' % t for t in hard)
    fts_soft = " OR ".join('"%s"*' % t for t in soft)
    if hard and soft:
        stages.append(("strict", fts_hard + " AND (" + fts_soft + ")"))
    if hard:
        stages.append(("hard", fts_hard))
    if soft:
        stages.append(("soft", fts_soft))
    return stages


# --------------------------------------------------------------------------
# DB helpers
# --------------------------------------------------------------------------

def open_db():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def has_table(conn, name):
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def get_page(conn, pid):
    return conn.execute(
        "SELECT * FROM pages WHERE id=?", (pid,)
    ).fetchone()


def row_has(row, key):
    try:
        return key in row.keys()
    except Exception:  # noqa: BLE001
        return False


def category_payload(row):
    cid = row["category"] if row_has(row, "category") else None
    post_count = row["post_count"] if row_has(row, "post_count") else 0
    return {
        "category_id": cid,
        "category": CATEGORY_NAMES.get(cid, "unknown") if cid is not None else "unknown",
        "post_count": post_count or 0,
        "is_quality": (row["title"] or "").lower() in QUALITY_TAGS,
    }


def category_from_arg(value):
    value = (value or "").strip().lower()
    if not value:
        return None
    if value.isdigit():
        return int(value)
    cid = CATEGORY_IDS.get(value)
    if cid is None:
        raise ValueError("category must be general/artist/copyright/character/meta or 0/1/3/4/5")
    return cid


def lookup(conn, name):
    """Resolve a title or alias to a page row. Returns (row, how) or (None, None)."""
    name = (name or "").strip()
    if not name:
        return None, None
    if has_table(conn, "titles"):
        row = conn.execute("SELECT id FROM titles WHERE title_lower=? LIMIT 1", (name.lower(),)).fetchone()
        if row:
            return get_page(conn, row["id"]), "title"
        row = conn.execute("SELECT id FROM alias_map WHERE alias=? LIMIT 1", (name.lower(),)).fetchone()
        if row:
            return get_page(conn, row["id"]), "alias"
        return None, None
    row = conn.execute(
        "SELECT id,title,aliases,body,updated_at FROM pages WHERE lower(title)=lower(?) LIMIT 1", (name,)
    ).fetchone()
    if row:
        return row, "title"
    alias_like = "%\n" + name.lower() + "\n%"
    row = conn.execute(
        "SELECT id,title,aliases,body,updated_at FROM pages WHERE '\n' || lower(aliases) || '\n' LIKE ? LIMIT 1",
        (alias_like,),
    ).fetchone()
    if row:
        return row, "alias"
    return None, None


def resolve_links(conn, targets, limit=60, exclude_id=None):
    targets = targets[:limit]
    if not targets:
        return []
    placeholders = ",".join("?" for _ in targets)
    if has_table(conn, "titles"):
        rows = conn.execute(
            "SELECT id,title FROM titles WHERE title_lower IN (%s)" % placeholders,
            [t.lower() for t in targets],
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT id,title FROM pages WHERE lower(title) IN (%s)" % placeholders,
            [t.lower() for t in targets],
        ).fetchall()
    by_title = {r["title"].lower(): r for r in rows}
    out = []
    for t in targets:
        r = by_title.get(t.lower())
        if r and r["id"] != exclude_id:
            out.append({"id": r["id"], "title": r["title"]})
    return out


def suggest_titles(conn, tag, limit=3):
    variants = [tag, tag.replace("_", ""), tag.replace("_", " ")]
    seen = set()
    out = []
    fast = has_table(conn, "titles")
    for variant in variants:
        variant = variant.strip()
        if not variant:
            continue
        if fast:
            rows = conn.execute(
                "SELECT id,title FROM titles WHERE title_lower LIKE ? ORDER BY length(title) LIMIT ?",
                ("%" + variant.lower() + "%", limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id,title FROM pages WHERE lower(title) LIKE ? ORDER BY length(title) LIMIT ?",
                ("%" + variant.lower() + "%", limit),
            ).fetchall()
        for r in rows:
            if r["id"] not in seen:
                seen.add(r["id"])
                out.append({"id": r["id"], "title": r["title"]})
        if len(out) >= limit:
            break
    if len(out) >= limit:
        return out[:limit]

    # spelling fallback: rank a length-bounded candidate set by similarity
    q = tag.strip().lower()
    if not q:
        return out[:limit]
    candidates = {}
    token = max(q.replace("_", " ").split(), key=len) if q else ""
    lo, hi = max(1, len(q) - 4), len(q) + 4
    if len(token) >= 3:
        if fast:
            rows = conn.execute(
                "SELECT id,title FROM titles WHERE title_lower LIKE ? AND length(title) BETWEEN ? AND ? "
                "ORDER BY length(title) LIMIT 2000",
                ("%" + token + "%", lo, hi),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id,title FROM pages WHERE lower(title) LIKE ? AND length(title) BETWEEN ? AND ? "
                "ORDER BY length(title) LIMIT 2000",
                ("%" + token + "%", lo, hi),
            ).fetchall()
        for r in rows:
            candidates[r["title"]] = r
    if len(candidates) < 80:
        if fast:
            rows = conn.execute(
                "SELECT id,title FROM titles WHERE title_lower LIKE ? AND length(title) BETWEEN ? AND ? "
                "ORDER BY length(title) LIMIT 1500",
                (q[0] + "%", max(1, len(q) - 3), len(q) + 3),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id,title FROM pages WHERE lower(title) LIKE ? AND length(title) BETWEEN ? AND ? "
                "ORDER BY length(title) LIMIT 1500",
                (q[0] + "%", max(1, len(q) - 3), len(q) + 3),
            ).fetchall()
        for r in rows:
            candidates[r["title"]] = r
    close = difflib.get_close_matches(q, list(candidates.keys()), n=limit, cutoff=0.55)
    for name in close:
        r = candidates[name]
        if r["id"] not in seen:
            seen.add(r["id"])
            out.append({"id": r["id"], "title": r["title"]})
    return out[:limit]


def page_payload(conn, row, include=None, base_url="", how=None):
    include = set(include or ["summary", "aliases", "related", "headings"])
    aliases = [a for a in (row["aliases"] or "").split("\n") if a]
    payload = {
        "id": row["id"],
        "title": row["title"],
        "aliases": aliases,
        "updated_at": row["updated_at"],
        "url": base_url + "/#/p/" + str(row["id"]),
        "source_url": "https://danbooru.donmai.us/wiki_pages/" + urllib.parse.quote(row["title"]),
    }
    payload.update(category_payload(row))
    if how:
        payload["matched_by"] = how
    if "summary" in include:
        payload["summary"] = make_summary(row["body"])
    if "headings" in include:
        payload["headings"] = extract_headings(row["body"])
    if "body" in include:
        payload["body"] = row["body"]
    if "text" in include:
        payload["text"] = dtext_to_markdown(row["body"], "text")
    if "markdown" in include:
        payload["markdown"] = dtext_to_markdown(row["body"], "markdown")
    if "related" in include:
        payload["related"] = resolve_links(conn, extract_links(row["body"]), exclude_id=row["id"])
    return payload


class Handler(SimpleHTTPRequestHandler):
    server_version = "DanbooruWikiOffline/1.1"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=SITE, **kwargs)

    def log_message(self, fmt, *args):
        if os.environ.get("DB_WIKI_VERBOSE"):
            super().log_message(fmt, *args)

    # ---------------------------------------------------------------- HTTP

    def base_url(self):
        host = self.headers.get("Host") or "127.0.0.1"
        return "http://" + host

    def send_cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def send_json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_cors()
        self.end_headers()
        self.wfile.write(body)

    def send_text(self, text, content_type="text/plain; charset=utf-8", status=200):
        body = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_cors()
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_cors()
        self.send_header("Access-Control-Max-Age", "86400")
        self.end_headers()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path.startswith("/api/"):
            self.handle_api(parsed)
            return
        super().do_GET()

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        if not parsed.path.startswith("/api/"):
            self.send_json({"error": "not found"}, 404)
            return
        self.handle_api(parsed)

    # ------------------------------------------------------------- dispatch

    def handle_api(self, parsed):
        path = parsed.path.rstrip("/")
        qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        try:
            if path in ("/api/health", "/api/v1/health"):
                return self.api_health()
            if path in ("/api/search", "/api/v1/search"):
                return self.api_search(qs)
            if path in ("/api/random", "/api/v1/random"):
                return self.api_random()
            if path == "/api/v1/stats":
                return self.api_stats()
            if path == "/api/v1/categories":
                return self.api_categories()
            if path == "/api/v1/concept":
                return self.api_concept(qs)
            if path == "/api/v1/embed/status":
                return self.api_embed_status()
            if path == "/api/v1/embed/config":
                if self.command == "POST":
                    return self.api_embed_config_save()
                return self.api_embed_config()
            if path == "/api/v1/embed/test" and self.command == "POST":
                return self.api_embed_test()
            if path == "/api/v1/embed/models":
                return self.api_embed_models()
            if path == "/api/v1/embed/build" and self.command == "POST":
                return self.api_embed_build()
            if path == "/api/v1/embed/scan" and self.command == "POST":
                return self.api_embed_scan()
            if path == "/api/v1/embed/bootstrap" and self.command == "POST":
                return self.api_embed_bootstrap()
            if path == "/api/v1/embed/cancel" and self.command == "POST":
                return self.api_embed_cancel()
            if path == "/api/v1/semantic":
                return self.api_semantic(qs)
            if path == "/api/v1/roles/stats":
                return self.api_roles_stats()
            if path == "/api/v1/role/by-attr":
                return self.api_role_by_attr(qs)
            if path == "/api/v1/role/similar":
                return self.api_role_similar(qs)
            if path == "/api/v1/attr/cooccur":
                return self.api_attr_cooccur(qs)
            if path == "/api/v1/gacha":
                return self.api_gacha(qs)
            if path == "/api/v1/role":
                return self.api_role(qs)
            if path == "/api/v1/openapi.json":
                return self.send_json(openapi_spec(self.base_url()))
            if path == "/api/v1/wiki/batch" and self.command == "POST":
                return self.api_batch()
            if path == "/api/v1/wiki":
                return self.api_wiki(qs=qs)
            if path.startswith("/api/v1/wiki/"):
                return self.api_wiki(
                    title=urllib.parse.unquote(path[len("/api/v1/wiki/"):]), qs=qs
                )
            if path.startswith("/api/v1/related/"):
                return self.api_related(urllib.parse.unquote(path[len("/api/v1/related/"):]))
            if path == "/api/v1/resolve":
                return self.api_resolve(qs)
            if path == "/api/v1/prompt/analyze" and self.command == "POST":
                return self.api_prompt_analyze()
            if path == "/api/v1/prompt/check" and self.command == "POST":
                return self.api_prompt_check()
            if path == "/api/v1/prompt/context" and self.command == "POST":
                return self.api_prompt_context()
            self.send_json({"error": "not found", "path": parsed.path}, 404)
        except ValueError as exc:
            self.send_json({"error": str(exc), "status": 400}, 400)
        except BrokenPipeError:
            pass
        except Exception as exc:  # noqa: BLE001
            self.send_json({"error": str(exc), "status": 500}, 500)

    # --------------------------------------------------------------- read

    def read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_POST_BYTES:
            raise ValueError("request body too large (max %d bytes)" % MAX_POST_BYTES)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw.decode("utf-8") or "{}")
        except Exception as exc:  # noqa: BLE001
            raise ValueError("invalid JSON body: %s" % exc)
        if not isinstance(data, dict):
            raise ValueError("JSON body must be an object")
        return data

    def arg(self, qs, key, default=""):
        return (qs.get(key) or [default])[0]

    # -------------------------------------------------------------- endpoints

    def api_health(self):
        ok = os.path.exists(DB_PATH)
        count = 0
        snapshot = None
        if ok:
            try:
                meta = json.load(open(META_PATH, encoding="utf-8"))
                count = meta.get("count") or 0
                snapshot = meta.get("snapshot")
            except Exception:  # noqa: BLE001
                pass
        self.send_json(
            {
                "ok": ok,
                "count": count,
                "snapshot": snapshot,
                "fts": os.path.exists(DB_PATH),
                "roles": os.path.exists(ROLES_DB),
                "service": "danbooru-wiki-offline",
                "version": "1.1",
            }
        )

    def api_stats(self):
        if not os.path.exists(META_PATH):
            self.send_json({"error": "meta.json missing; run tools/build.py"}, 501)
            return
        meta = json.load(open(META_PATH, encoding="utf-8"))
        self.send_json(
            {
                "count": meta.get("count"),
                "aliases": meta.get("aliases"),
                "help_count": meta.get("help_count"),
                "snapshot": meta.get("snapshot"),
                "generated_at": meta.get("generated_at"),
                "shards": meta.get("shards"),
                "has_fts": meta.get("has_fts"),
            }
        )

    def api_categories(self):
        counts = {}
        try:
            meta = json.load(open(META_PATH, encoding="utf-8"))
            counts = meta.get("category_counts") or {}
        except Exception:  # noqa: BLE001
            pass
        if not counts and os.path.exists(DB_PATH):
            conn = open_db()
            try:
                rows = conn.execute(
                    "SELECT category, COUNT(*) FROM pages GROUP BY category"
                ).fetchall()
                counts = {CATEGORY_NAMES.get(r[0], str(r[0])): r[1] for r in rows if r[0] is not None}
            finally:
                conn.close()
        self.send_json(
            {
                "counts": counts,
                "ids": {name: cid for cid, name in CATEGORY_NAMES.items()},
                "quality_tags": sorted(QUALITY_TAGS),
                "note": "category follows Danbooru: 0=general, 1=artist, 3=copyright, 4=character, 5=meta; quality tags are a subset of general.",
            }
        )

    def concept_query(self, conn, fts, limit, category):
        where = "pages_fts MATCH ?"
        params = [fts]
        if category is not None:
            where += " AND p.category = ?"
            params.append(category)
        params.append(limit)
        return conn.execute(
            "SELECT p.id,p.title,p.aliases,p.category,p.post_count,bm25(pages_fts) AS r,"
            " snippet(pages_fts,-1,'«','»','…',18) AS snip"
            " FROM pages_fts JOIN pages p ON p.id=pages_fts.rowid"
            " WHERE " + where + " ORDER BY rank LIMIT ?",
            tuple(params),
        ).fetchall()

    def api_concept(self, qs):
        query = self.arg(qs, "q").strip()
        if not query:
            raise ValueError("missing q (the concept to search for, e.g. 'Fate/Apocrypha 少年 femboy 角色')")
        limit = max(1, min(int(self.arg(qs, "limit", "10") or 10), 50))
        category = category_from_arg(self.arg(qs, "category"))
        hard, soft = concept_terms(query)
        if not hard and not soft:
            self.send_json(
                {
                    "query": query,
                    "hard": [],
                    "soft": [],
                    "count": 0,
                    "results": [],
                    "hint": "没有可检索的词；补充作品名/属性词，或换用 /search",
                }
            )
            return
        conn = open_db()
        try:
            rows = []
            used = []
            for stage, fts in concept_stages(hard, soft):
                rows = self.concept_query(conn, fts, limit * 3, category)
                used.append(stage)
                if rows:
                    break
        finally:
            conn.close()

        scored = []
        for r in rows:
            score = -r["r"]
            if r["category"] == 4:
                score += 3
            elif r["category"] == 3:
                score += 1
            score += math.log10((r["post_count"] or 0) + 1) * 4
            title = (r["title"] or "").lower()
            if any(t in title for t in hard):
                score += 2
            scored.append((score, r))
        scored.sort(key=lambda x: x[0], reverse=True)

        results = []
        for score, r in scored[:limit]:
            results.append(
                {
                    "id": r["id"],
                    "title": r["title"],
                    "aliases": (r["aliases"] or "").split("\n")[:8],
                    "category": CATEGORY_NAMES.get(r["category"], "unknown"),
                    "category_id": r["category"],
                    "post_count": r["post_count"],
                    "score": round(score, 2),
                    "snippet": r["snip"] or "",
                }
            )
        self.send_json(
            {
                "query": query,
                "hard": hard,
                "soft": soft,
                "stages": used,
                "count": len(results),
                "results": results,
            }
        )

    def need_embed(self):
        if embed_mod is None:
            raise RuntimeError("embedding module unavailable; run: uv pip install numpy")
        return embed_mod

    def api_embed_status(self):
        self.send_json(self.need_embed().status())

    def api_embed_config(self):
        self.send_json(self.need_embed().public_config())

    def api_embed_config_save(self):
        data = self.read_json()
        self.need_embed().save_config(data)
        self.send_json({"ok": True, **self.need_embed().public_config()})

    def api_embed_models(self):
        self.send_json({"models": self.need_embed().list_models()})

    def api_embed_test(self):
        data = self.read_json()
        mod = self.need_embed()
        cfg = mod.load_config()
        for key in ("base_url", "api_key", "model"):
            if data.get(key):
                cfg[key] = data[key]
        models = mod.list_models(cfg)
        vec = mod.embed_texts(cfg, ["test"])
        self.send_json({"ok": True, "model": cfg["model"], "dim": len(vec[0]), "models": models})

    def api_embed_build(self):
        data = self.read_json()
        limit = data.get("limit")
        mode = (data.get("mode") or "incremental").strip().lower()
        status = self.need_embed().start_build(
            scope=data.get("scope"), limit=int(limit) if limit else None, mode=mode
        )
        self.send_json(status)

    def api_embed_scan(self):
        data = self.read_json()
        limit = data.get("limit")
        self.send_json(
            self.need_embed().scan(scope=data.get("scope"), limit=int(limit) if limit else None)
        )

    def api_embed_bootstrap(self):
        self.send_json(self.need_embed().bootstrap_hashes())

    def api_embed_cancel(self):
        self.send_json(self.need_embed().cancel_build())

    def api_semantic(self, qs):
        query = self.arg(qs, "q").strip()
        if not query:
            raise ValueError("missing q")
        limit = max(1, min(int(self.arg(qs, "limit", "10") or 10), 50))
        category = category_from_arg(self.arg(qs, "category"))
        rerank_raw = self.arg(qs, "rerank").strip().lower()
        rerank = None if not rerank_raw else rerank_raw in ("1", "true", "yes", "on")
        hybrid_raw = self.arg(qs, "hybrid").strip().lower()
        hybrid = None if not hybrid_raw else hybrid_raw in ("1", "true", "yes", "on")
        self.send_json(self.need_embed().semantic_search(query, limit, category, rerank, hybrid))

    def wiki_aliases(self, tag, limit=12):
        if not os.path.exists(DB_PATH):
            return []
        conn = open_db()
        try:
            row = conn.execute(
                "SELECT aliases FROM pages WHERE lower(title)=?", (tag.lower(),)
            ).fetchone()
        finally:
            conn.close()
        if not row or not row["aliases"]:
            return []
        return [a for a in row["aliases"].split("\n") if a][:limit]

    def open_roles(self):
        conn = sqlite3.connect(ROLES_DB)
        conn.row_factory = sqlite3.Row
        return conn

    def api_roles_stats(self):
        if not os.path.exists(ROLES_DB):
            self.send_json({"ok": False, "error": "roles.db not built"})
            return
        conn = self.open_roles()
        try:
            meta = {r["key"]: r["value"] for r in conn.execute("SELECT key,value FROM meta")}
            counts = {
                "roles": conn.execute("SELECT COUNT(*) FROM role").fetchone()[0],
                "attrs": conn.execute("SELECT COUNT(*) FROM attr").fetchone()[0],
                "cooc": conn.execute("SELECT COUNT(*) FROM cooc").fetchone()[0],
            }
        finally:
            conn.close()
        self.send_json({"ok": True, "built": True, "meta": meta, "counts": counts})

    def api_role(self, qs):
        tag = self.arg(qs, "tag").strip().lower()
        if not tag:
            raise ValueError("missing tag")
        limit = max(1, min(int(self.arg(qs, "limit", "300") or 300), 1000))
        if not os.path.exists(ROLES_DB):
            self.send_json({"ok": False, "error": "roles.db not built"})
            return
        conn = self.open_roles()
        try:
            r = conn.execute("SELECT * FROM role WHERE tag=?", (tag,)).fetchone()
            if not r:
                self.send_json({"ok": False, "error": "role not found", "tag": tag})
                return
            rows = conn.execute(
                "SELECT a.tag,a.wiki_id,a.in_wiki,c.posts,c.posts_strict,c.ratio,c.lift "
                "FROM cooc c JOIN attr a ON a.id=c.attr_id WHERE c.role_id=? "
                "ORDER BY c.ratio DESC, c.posts DESC LIMIT ?",
                (r["id"], limit),
            ).fetchall()
            cops = conn.execute(
                "SELECT copyright,posts FROM role_copyright WHERE role_id=? ORDER BY posts DESC LIMIT 8",
                (r["id"],),
            ).fetchall()
        finally:
            conn.close()
        self.send_json(
            {
                "ok": True,
                "role": {
                    "tag": r["tag"],
                    "display": r["display"],
                    "wiki_id": r["wiki_id"],
                    "posts": r["posts"],
                    "posts_strict": r["posts_strict"],
                    "aliases": self.wiki_aliases(r["tag"]),
                    "copyrights": [{"tag": x["copyright"], "posts": x["posts"]} for x in cops],
                },
                "attrs": [
                    {
                        "tag": x["tag"],
                        "wiki_id": x["wiki_id"],
                        "in_wiki": bool(x["in_wiki"]),
                        "posts": x["posts"],
                        "posts_strict": x["posts_strict"],
                        "ratio": x["ratio"],
                        "lift": x["lift"],
                    }
                    for x in rows
                ],
            }
        )

    def api_role_by_attr(self, qs):
        tag = self.arg(qs, "tag").strip().lower()
        if not tag:
            raise ValueError("missing tag")
        sort = (self.arg(qs, "sort", "hybrid") or "hybrid").lower()
        if sort not in ("hybrid", "lift", "ratio", "posts"):
            sort = "hybrid"
        min_posts = max(0, int(self.arg(qs, "min_posts", "0") or 0))
        limit = max(1, min(int(self.arg(qs, "limit", "100") or 100), 500))
        offset = max(0, int(self.arg(qs, "offset", "0") or 0))
        if not os.path.exists(ROLES_DB):
            self.send_json({"ok": False, "error": "roles.db not built"})
            return
        conn = self.open_roles()
        try:
            a = conn.execute("SELECT * FROM attr WHERE tag=?", (tag,)).fetchone()
            if not a:
                self.send_json({"ok": False, "error": "attr not found", "tag": tag})
                return
            order = {
                "hybrid": "(c.lift * LOG10(c.posts + 1)) DESC, c.posts DESC",
                "lift": "c.lift DESC, c.posts DESC",
                "ratio": "c.ratio DESC, c.posts DESC",
                "posts": "c.posts DESC",
            }[sort]
            where = "c.attr_id=?"
            params = [a["id"]]
            if min_posts:
                where += " AND c.posts >= ?"
                params.append(min_posts)
            rows = conn.execute(
                "SELECT r.tag,r.wiki_id,r.posts AS rposts,c.posts,c.posts_strict,c.ratio,c.lift "
                "FROM cooc c JOIN role r ON r.id=c.role_id WHERE " + where + " "
                "ORDER BY " + order + " LIMIT ? OFFSET ?",
                tuple(params) + (limit, offset),
            ).fetchall()
            total = conn.execute(
                "SELECT COUNT(*) FROM cooc c WHERE " + where, tuple(params)
            ).fetchone()[0]
        finally:
            conn.close()
        self.send_json(
            {
                "ok": True,
                "attr": {
                    "tag": a["tag"],
                    "wiki_id": a["wiki_id"],
                    "in_wiki": bool(a["in_wiki"]),
                    "role_count": a["role_count"],
                    "posts": a["posts"],
                },
                "total": total,
                "offset": offset,
                "limit": limit,
                "sort": sort,
                "min_posts": min_posts,
                "roles": [
                    {
                        "tag": x["tag"],
                        "wiki_id": x["wiki_id"],
                        "posts": x["posts"],
                        "role_posts": x["rposts"],
                        "ratio": x["ratio"],
                        "lift": x["lift"],
                    }
                    for x in rows
                ],
            }
        )

    def api_role_similar(self, qs):
        tag = self.arg(qs, "tag").strip().lower()
        if not tag:
            raise ValueError("missing tag")
        k = max(1, min(int(self.arg(qs, "k", "20") or 20), 100))
        if not os.path.exists(ROLES_DB):
            self.send_json({"ok": False, "error": "roles.db not built"})
            return
        conn = self.open_roles()
        try:
            r = conn.execute("SELECT id,tag FROM role WHERE tag=?", (tag,)).fetchone()
            if not r:
                self.send_json({"ok": False, "error": "role not found", "tag": tag})
                return
            rows = conn.execute(
                "SELECT r2.tag, r2.wiki_id, SUM(MIN(c1.ratio, c2.ratio)) AS score "
                "FROM cooc c1 "
                "JOIN cooc c2 ON c1.attr_id=c2.attr_id AND c2.role_id<>c1.role_id "
                "JOIN role r2 ON r2.id=c2.role_id "
                "WHERE c1.role_id=? AND c1.ratio>=0.05 AND c2.ratio>=0.05 "
                "GROUP BY c2.role_id ORDER BY score DESC LIMIT ?",
                (r["id"], k),
            ).fetchall()
        finally:
            conn.close()
        self.send_json(
            {
                "ok": True,
                "role": tag,
                "similar": [
                    {"tag": x["tag"], "wiki_id": x["wiki_id"], "score": round(x["score"], 4)}
                    for x in rows
                ],
            }
        )

    def api_attr_cooccur(self, qs):
        tag = self.arg(qs, "tag").strip().lower()
        if not tag:
            raise ValueError("missing tag")
        k = max(1, min(int(self.arg(qs, "k", "30") or 30), 100))
        if not os.path.exists(ROLES_DB):
            self.send_json({"ok": False, "error": "roles.db not built"})
            return
        conn = self.open_roles()
        try:
            a = conn.execute("SELECT id,tag FROM attr WHERE tag=?", (tag,)).fetchone()
            if not a:
                self.send_json({"ok": False, "error": "attr not found", "tag": tag})
                return
            rows = conn.execute(
                "SELECT a2.tag, SUM(MIN(c1.ratio, c2.ratio)) AS score "
                "FROM cooc c1 "
                "JOIN cooc c2 ON c1.role_id=c2.role_id AND c2.attr_id<>c1.attr_id "
                "JOIN attr a2 ON a2.id=c2.attr_id "
                "WHERE c1.attr_id=? GROUP BY c2.attr_id ORDER BY score DESC LIMIT ?",
                (a["id"], k),
            ).fetchall()
        finally:
            conn.close()
        self.send_json(
            {
                "ok": True,
                "attr": tag,
                "cooccur": [{"tag": x["tag"], "score": round(x["score"], 4)} for x in rows],
            }
        )

    def api_gacha(self, qs):
        import random

        caps = {"quality": 5, "character": 5, "copyright": 3, "general": 60, "artist": 3, "meta": 5}
        counts = {}
        for key, cap in caps.items():
            try:
                counts[key] = max(0, min(int(self.arg(qs, key, "0") or 0), cap))
            except ValueError:
                counts[key] = 0
        if not os.path.exists(DB_PATH):
            self.send_json({"ok": False, "error": "wiki.db missing"})
            return
        conn = open_db()
        try:
            def pick(category, n, extra=None):
                if n <= 0:
                    return []
                sql = "SELECT title FROM pages WHERE category=?"
                params = [category]
                if extra:
                    sql += " AND " + extra
                sql += " ORDER BY RANDOM() LIMIT ?"
                params.append(n)
                return [r["title"] for r in conn.execute(sql, params)]

            picked = {
                "quality": [],
                "character": pick(4, counts["character"], "post_count >= 20"),
                "copyright": pick(3, counts["copyright"], "post_count >= 20"),
                "general": pick(0, counts["general"], "post_count >= 100"),
                "artist": pick(1, counts["artist"], "post_count >= 100"),
                "meta": pick(5, counts["meta"], "post_count >= 100"),
            }
            if counts["quality"]:
                quality = [
                    "masterpiece", "best_quality", "good_quality", "great_quality",
                    "amazing_quality", "ultra_quality", "highres", "absurdres",
                    "incredibly_absurdres", "very_highres", "high_resolution", "4k", "8k",
                ]
                placeholders = ",".join("?" for _ in quality)
                rows = conn.execute(
                    "SELECT title FROM pages WHERE category=5 AND title IN (%s) "
                    "ORDER BY RANDOM() LIMIT ?" % placeholders,
                    tuple(quality) + (counts["quality"],),
                ).fetchall()
                picked["quality"] = [r["title"] for r in rows]
        finally:
            conn.close()

        tags = []
        seen = set()
        for key in ("quality", "character", "copyright", "general", "artist", "meta"):
            for tag in picked[key]:
                if tag not in seen:
                    seen.add(tag)
                    tags.append(tag)
        if "solo" in seen:
            drop = {"2girls", "3girls", "2boys", "3boys", "multiple_girls", "multiple_boys", "multiple_others"}
            tags = [t for t in tags if t not in drop]
        self.send_json(
            {
                "ok": True,
                "tags": tags,
                "by_category": picked,
                "counts": counts,
                "conflict_note": "solo 与 2girls/2boys 等互斥，已自动去重/过滤",
            }
        )

    def api_search(self, qs):
        query = self.arg(qs, "q").strip()
        limit = max(1, min(int(self.arg(qs, "limit", "50") or 50), 500))
        offset = max(0, int(self.arg(qs, "offset", "0") or 0))
        mode = (self.arg(qs, "mode", "auto") or "auto").lower()
        if mode not in ("auto", "fuzzy", "title", "fulltext"):
            raise ValueError("mode must be auto, fuzzy, title or fulltext")
        category = None
        cat_raw = self.arg(qs, "category").strip().lower()
        if cat_raw:
            if cat_raw.isdigit():
                category = int(cat_raw)
            else:
                category = CATEGORY_IDS.get(cat_raw)
                if category is None:
                    raise ValueError(
                        "category must be general/artist/copyright/character/meta or 0/1/3/4/5"
                    )
        if not query:
            self.send_json(
                {"query": "", "mode": "empty", "results": [], "total": 0, "offset": 0, "limit": limit}
            )
            return
        if not os.path.exists(DB_PATH):
            self.send_json({"query": query, "mode": "unavailable", "results": [], "error": "no index"}, 200)
            return

        conn = open_db()
        try:
            if mode == "fuzzy":
                total = self.count_titles(conn, query, category)
                results = self.search_titles(conn, query, limit, category, offset)
            else:
                results = []
                if mode in ("auto", "title"):
                    results.extend(self.search_titles(conn, query, limit, category, offset))
                if mode == "fulltext" or (mode == "auto" and len(results) < limit):
                    wanted = limit if mode == "fulltext" else limit - len(results)
                    seen = {r["id"] for r in results}
                    for r in self.search_fulltext(conn, query, wanted + len(seen), category):
                        if r["id"] not in seen:
                            results.append(r)
                        if len(results) >= limit:
                            break
                total = len(results) if offset == 0 else None
        finally:
            conn.close()
        self.send_json(
            {
                "query": query,
                "mode": mode,
                "count": len(results),
                "total": total,
                "offset": offset,
                "limit": limit,
                "results": results[:limit],
            }
        )

    def count_titles(self, conn, query, category=None):
        q = query.lower()
        like = "%" + q.replace("%", "\\%").replace("_", "\\_") + "%"
        where = "(lower(title) LIKE ? ESCAPE '\\' OR lower(aliases) LIKE ? ESCAPE '\\')"
        params = [like, like]
        if category is not None:
            where += " AND category = ?"
            params.append(category)
        return conn.execute("SELECT COUNT(*) FROM pages WHERE " + where, tuple(params)).fetchone()[0]

    def search_titles(self, conn, query, limit, category=None, offset=0):
        q = query.lower()
        like = "%" + q.replace("%", "\\%").replace("_", "\\_") + "%"
        prefix = q.replace("%", "\\%").replace("_", "\\_") + "%"
        where = "(lower(title) LIKE ? ESCAPE '\\' OR lower(aliases) LIKE ? ESCAPE '\\')"
        params = [like, like]
        if category is not None:
            where += " AND category = ?"
            params.append(category)
        params.extend([q, prefix, like, prefix, limit, offset])
        rows = conn.execute(
            "SELECT id,title,aliases,updated_at,category,post_count FROM pages WHERE " + where
            + " ORDER BY CASE WHEN lower(title)=? THEN 0"
            + " WHEN lower(title) LIKE ? ESCAPE '\\' THEN 1"
            + " WHEN lower(aliases) LIKE ? ESCAPE '\\' THEN 2 ELSE 3 END,"
            + " CASE WHEN lower(title) LIKE ? ESCAPE '\\' THEN length(title) ELSE 0 END,"
            + " post_count DESC LIMIT ? OFFSET ?",
            tuple(params),
        ).fetchall()
        out = []
        for r in rows:
            aliases = [a for a in (r["aliases"] or "").split("\n") if a]
            entry = {
                "id": r["id"],
                "title": r["title"],
                "aliases": aliases[:8],
                "updated_at": r["updated_at"],
                "snippet": "",
                "match": "title",
            }
            entry.update(category_payload(r))
            out.append(entry)
        return out

    def search_fulltext(self, conn, query, limit, category=None):
        out = []
        if CJK_RE.search(query):
            like = "%" + query.replace("%", "\\%").replace("_", "\\_") + "%"
            where = "(title LIKE ? ESCAPE '\\' OR aliases LIKE ? ESCAPE '\\' OR body LIKE ? ESCAPE '\\')"
            params = [like, like, like]
            if category is not None:
                where += " AND category = ?"
                params.append(category)
            params.extend([like, limit])
            rows = conn.execute(
                "SELECT id,title,aliases,updated_at,body,category,post_count FROM pages WHERE " + where
                + " ORDER BY CASE WHEN title LIKE ? ESCAPE '\\' THEN 0 ELSE 1 END, length(title) LIMIT ?",
                tuple(params),
            ).fetchall()
            for r in rows:
                body = r["body"] or ""
                low = query.lower()
                if low in r["title"].lower():
                    snippet = ""
                elif low in (r["aliases"] or "").lower():
                    snippet = highlight((r["aliases"] or "").replace("\n", " · ")[:240], query)
                else:
                    snippet = highlight(clean_dtext(extract_around(body, query)), query)
                entry = {
                    "id": r["id"],
                    "title": r["title"],
                    "aliases": (r["aliases"] or "").split("\n")[:5],
                    "updated_at": r["updated_at"],
                    "snippet": snippet,
                    "match": "fulltext",
                }
                entry.update(category_payload(r))
                out.append(entry)
            return out
        match = fts_query(query)
        if not match:
            return []
        where = "pages_fts MATCH ?"
        params = [MARK_OPEN, MARK_CLOSE, match]
        if category is not None:
            where += " AND p.category = ?"
            params.append(category)
        params.append(limit)
        rows = conn.execute(
            "SELECT p.id, p.title, p.aliases, p.updated_at, p.category, p.post_count,"
            " snippet(pages_fts, -1, ?, ?, '…', 22) AS snip"
            " FROM pages_fts JOIN pages p ON p.id = pages_fts.rowid"
            " WHERE " + where + " ORDER BY rank LIMIT ?",
            tuple(params),
        ).fetchall()
        for r in rows:
            entry = {
                "id": r["id"],
                "title": r["title"],
                "aliases": (r["aliases"] or "").split("\n")[:5],
                "updated_at": r["updated_at"],
                "snippet": render_snippet(clean_dtext(r["snip"] or "")),
                "match": "fulltext",
            }
            entry.update(category_payload(r))
            out.append(entry)
        return out

    def api_random(self):
        conn = open_db()
        try:
            row = conn.execute("SELECT id,title,category,post_count FROM pages ORDER BY RANDOM() LIMIT 1").fetchone()
        finally:
            conn.close()
        if not row:
            self.send_json({})
            return
        payload = {
            "id": row["id"],
            "title": row["title"],
            "url": self.base_url() + "/#/p/" + str(row["id"]),
        }
        payload.update(category_payload(row))
        self.send_json(payload)

    def api_wiki(self, title=None, qs=None):
        qs = qs or {}
        if not title:
            title = self.arg(qs, "title") or self.arg(qs, "id") or self.arg(qs, "name")
        title = (title or "").strip()
        if not title:
            raise ValueError("missing title (use /api/v1/wiki/<title> or ?title=)")
        include = self.arg(qs, "include")
        include_set = [x.strip() for x in include.split(",") if x.strip()] if include else None
        fmt = (self.arg(qs, "format", "json") or "json").lower()
        conn = open_db()
        try:
            if title.isdigit():
                row = conn.execute(
                    "SELECT id,title,aliases,body,updated_at FROM pages WHERE id=?", (int(title),)
                ).fetchone()
                how = "id" if row else None
            else:
                row, how = lookup(conn, title)
            if not row:
                self.send_json({"error": "wiki page not found", "query": title, "status": 404}, 404)
                return
            if fmt in ("text", "plain"):
                self.send_text(dtext_to_markdown(row["body"], "text"))
                return
            if fmt in ("md", "markdown"):
                self.send_text("# " + row["title"] + "\n\n" + dtext_to_markdown(row["body"], "markdown"), "text/markdown; charset=utf-8")
                return
            payload = page_payload(conn, row, include_set, self.base_url(), how)
        finally:
            conn.close()
        self.send_json(payload)

    def api_related(self, title):
        conn = open_db()
        try:
            row, how = lookup(conn, title)
            if not row:
                self.send_json({"error": "wiki page not found", "query": title, "status": 404}, 404)
                return
            related = resolve_links(conn, extract_links(row["body"]), exclude_id=row["id"])
        finally:
            conn.close()
        self.send_json({"title": row["title"], "id": row["id"], "count": len(related), "related": related})

    def api_resolve(self, qs):
        name = self.arg(qs, "name") or self.arg(qs, "q")
        name = name.strip()
        if not name:
            raise ValueError("missing name (?name=)")
        conn = open_db()
        try:
            row, how = lookup(conn, name)
            if not row:
                self.send_json(
                    {
                        "input": name,
                        "found": False,
                        "canonical": None,
                        "suggestions": suggest_titles(conn, name, 5),
                    }
                )
                return
            aliases = [a for a in (row["aliases"] or "").split("\n") if a]
            payload = {
                "input": name,
                "found": True,
                "canonical": row["title"],
                "id": row["id"],
                "matched_by": how,
                "aliases": aliases[:12],
                "summary": make_summary(row["body"]),
            }
            payload.update(category_payload(row))
            self.send_json(payload)
        finally:
            conn.close()

    def api_batch(self):
        data = self.read_json()
        titles = data.get("titles") or data.get("tags") or []
        if not isinstance(titles, list):
            raise ValueError("titles must be an array")
        titles = [str(t).strip() for t in titles if str(t).strip()][:50]
        include = data.get("include")
        include_set = [x.strip() for x in include.split(",")] if isinstance(include, str) and include else None
        results = []
        missing = []
        conn = open_db()
        try:
            for t in titles:
                row, how = lookup(conn, t)
                if row:
                    results.append(page_payload(conn, row, include_set, self.base_url(), how))
                else:
                    missing.append(t)
        finally:
            conn.close()
        self.send_json({"count": len(results), "results": results, "missing": missing})

    def api_prompt_analyze(self):
        data = self.read_json()
        text = data.get("text") or data.get("prompt") or ""
        if not text.strip():
            raise ValueError("missing text (the prompt to analyze)")
        include_related = bool(data.get("include_related", False))
        limit = max(1, min(int(data.get("limit", 200)), 500))
        items = parse_prompt(text)[:limit]
        conn = open_db()
        try:
            tags = []
            found = 0
            for item in items:
                if item["type"] == "control":
                    tags.append(
                        {"raw": item["raw"], "tag": item["tag"], "found": None, "type": "control", "weight": item["weight"]}
                    )
                    continue
                row, how = lookup(conn, item["tag"])
                if row:
                    found += 1
                    aliases = [a for a in (row["aliases"] or "").split("\n") if a]
                    entry = {
                        "raw": item["raw"],
                        "tag": item["tag"],
                        "found": True,
                        "type": "tag",
                        "weight": item["weight"],
                        "canonical": row["title"],
                        "id": row["id"],
                        "matched_by": how,
                        "aliases": aliases[:12],
                        "summary": make_summary(row["body"]),
                    }
                    entry.update(category_payload(row))
                    if include_related:
                        entry["related"] = resolve_links(conn, extract_links(row["body"]), exclude_id=row["id"])
                    tags.append(entry)
                else:
                    tags.append(
                        {
                            "raw": item["raw"],
                            "tag": item["tag"],
                            "found": False,
                            "type": "tag",
                            "weight": item["weight"],
                            "suggestions": suggest_titles(conn, item["tag"], 3),
                        }
                    )
        finally:
            conn.close()
        self.send_json(
            {
                "count": len(tags),
                "found": found,
                "unknown": sum(1 for t in tags if t.get("found") is False),
                "tags": tags,
            }
        )

    def api_prompt_check(self):
        data = self.read_json()
        raw_tags = data.get("tags")
        if isinstance(raw_tags, str):
            raw_tags = parse_prompt(raw_tags)
            raw_tags = [t["tag"] for t in raw_tags]
        if not isinstance(raw_tags, list):
            raise ValueError("tags must be an array or a prompt string")
        raw_tags = [str(t).strip() for t in raw_tags if str(t).strip()][:200]
        conn = open_db()
        try:
            out = []
            for t in raw_tags:
                row, how = lookup(conn, t)
                if row:
                    entry = {
                        "tag": t,
                        "found": True,
                        "canonical": row["title"],
                        "id": row["id"],
                        "matched_by": how,
                    }
                    entry.update(category_payload(row))
                    out.append(entry)
                else:
                    out.append({"tag": t, "found": False, "suggestions": suggest_titles(conn, t, 3)})
        finally:
            conn.close()
        found = sum(1 for x in out if x["found"])
        self.send_json({"count": len(out), "found": found, "unknown": len(out) - found, "tags": out})

    def api_prompt_context(self):
        data = self.read_json()
        text = data.get("text") or data.get("prompt") or ""
        if not text.strip():
            raise ValueError("missing text (the prompt to analyze)")
        max_chars = max(200, min(int(data.get("max_chars", 4000)), 20000))
        include_aliases = bool(data.get("include_aliases", True))
        items = [x for x in parse_prompt(text) if x["type"] == "tag"]
        blocks = []
        used = 0
        found = 0
        conn = open_db()
        try:
            for item in items:
                row, how = lookup(conn, item["tag"])
                if not row:
                    continue
                found += 1
                lines = ["## " + row["title"]]
                summary = make_summary(row["body"], 400)
                if summary:
                    lines.append(summary)
                if include_aliases:
                    aliases = [a for a in (row["aliases"] or "").split("\n") if a][:8]
                    if aliases:
                        lines.append("aliases: " + ", ".join(aliases))
                related = resolve_links(conn, extract_links(row["body"]), 12, exclude_id=row["id"])
                if related:
                    lines.append("related: " + ", ".join(r["title"] for r in related))
                block = "\n".join(lines)
                if used + len(block) > max_chars:
                    break
                blocks.append(block)
                used += len(block) + 2
        finally:
            conn.close()
        context = "\n\n".join(blocks)
        self.send_json(
            {
                "count": len(blocks),
                "found_in_prompt": found,
                "chars": len(context),
                "context": context,
                "note": "Paste 'context' into an LLM prompt; each block is a Danbooru wiki entry for a tag in the input.",
            }
        )


# --------------------------------------------------------------------------
# OpenAPI
# --------------------------------------------------------------------------

def openapi_spec(base_url):
    def ref(name):
        return {"$ref": "#/components/schemas/" + name}

    return {
        "openapi": "3.0.3",
        "info": {
            "title": "Danbooru Wiki Offline API",
            "version": "1.1.0",
            "description": "Local, offline Danbooru wiki lookup API. 290k entries, aliases and full-text search. No auth, localhost only.",
        },
        "servers": [{"url": base_url}],
        "paths": {
            "/api/v1/health": {
                "get": {
                    "summary": "Health check and dataset stats",
                    "responses": {"200": {"description": "OK", "content": {"application/json": {"schema": ref("Health")}}}},
                }
            },
            "/api/v1/stats": {
                "get": {"summary": "Dataset statistics", "responses": {"200": {"description": "OK"}}}
            },
            "/api/v1/categories": {
                "get": {
                    "summary": "Tag category counts (general/artist/copyright/character/meta) and quality tag list",
                    "responses": {"200": {"description": "OK"}},
                }
            },
            "/api/v1/search": {
                "get": {
                    "summary": "Search titles, aliases and full text",
                    "parameters": [
                        {"name": "q", "in": "query", "required": True, "schema": {"type": "string"}},
                        {"name": "limit", "in": "query", "schema": {"type": "integer", "default": 20, "maximum": 100}},
                        {"name": "mode", "in": "query", "schema": {"type": "string", "enum": ["auto", "title", "fulltext"]}},
                        {"name": "category", "in": "query", "description": "general|artist|copyright|character|meta or 0/1/3/4/5", "schema": {"type": "string"}},
                    ],
                    "responses": {"200": {"description": "Search results", "content": {"application/json": {"schema": ref("SearchResponse")}}}},
                }
            },
            "/api/v1/roles/stats": {
                "get": {
                    "summary": "roles.db build status and counts",
                    "responses": {"200": {"description": "meta + role/attr/cooc counts"}},
                }
            },
            "/api/v1/role": {
                "get": {
                    "summary": "role -> attributes (ratio ordered)",
                    "parameters": [
                        {"name": "tag", "in": "query", "required": True, "schema": {"type": "string"}},
                        {"name": "limit", "in": "query", "schema": {"type": "integer", "default": 300}},
                    ],
                    "responses": {"200": {"description": "role info with attribute list"}},
                }
            },
            "/api/v1/role/by-attr": {
                "get": {
                    "summary": "attribute -> roles (sort=lift|ratio|posts)",
                    "parameters": [
                        {"name": "tag", "in": "query", "required": True, "schema": {"type": "string"}},
                        {"name": "sort", "in": "query", "schema": {"type": "string", "default": "lift"}},
                        {"name": "limit", "in": "query", "schema": {"type": "integer", "default": 100}},
                        {"name": "offset", "in": "query", "schema": {"type": "integer", "default": 0}},
                    ],
                    "responses": {"200": {"description": "roles carrying the attribute"}},
                }
            },
            "/api/v1/role/similar": {
                "get": {
                    "summary": "similar roles (weighted Jaccard approximation)",
                    "parameters": [
                        {"name": "tag", "in": "query", "required": True, "schema": {"type": "string"}},
                        {"name": "k", "in": "query", "schema": {"type": "integer", "default": 20}},
                    ],
                    "responses": {"200": {"description": "similar roles"}},
                }
            },
            "/api/v1/attr/cooccur": {
                "get": {
                    "summary": "attributes that co-occur with a given attribute",
                    "parameters": [
                        {"name": "tag", "in": "query", "required": True, "schema": {"type": "string"}},
                        {"name": "k", "in": "query", "schema": {"type": "integer", "default": 30}},
                    ],
                    "responses": {"200": {"description": "co-occurring attributes"}},
                }
            },
            "/api/v1/concept": {
                "get": {
                    "summary": "Natural-language concept -> candidate tags (synonym expansion + FTS)",
                    "parameters": [
                        {"name": "q", "in": "query", "required": True,
                         "description": "e.g. 'Fate/Apocrypha 少年 femboy 角色'",
                         "schema": {"type": "string"}},
                        {"name": "limit", "in": "query", "schema": {"type": "integer", "default": 10, "maximum": 50}},
                        {"name": "category", "in": "query", "description": "general|artist|copyright|character|meta",
                         "schema": {"type": "string"}},
                    ],
                    "responses": {"200": {"description": "Candidate tags with hard/soft terms and snippet"}},
                }
            },
            "/api/v1/wiki/{title}": {
                "get": {
                    "summary": "Get a wiki entry by title or alias (or numeric id)",
                    "parameters": [
                        {"name": "title", "in": "path", "required": True, "schema": {"type": "string"}},
                        {"name": "format", "in": "query", "schema": {"type": "string", "enum": ["json", "text", "markdown"]}},
                        {"name": "include", "in": "query", "description": "comma list: summary,aliases,related,headings,body,text,markdown", "schema": {"type": "string"}},
                    ],
                    "responses": {
                        "200": {"description": "Wiki entry", "content": {"application/json": {"schema": ref("WikiPage")}}},
                        "404": {"description": "Not found"},
                    },
                }
            },
            "/api/v1/resolve": {
                "get": {
                    "summary": "Resolve an alias or fuzzy name to a canonical tag",
                    "parameters": [{"name": "name", "in": "query", "required": True, "schema": {"type": "string"}}],
                    "responses": {"200": {"description": "Resolution result"}},
                }
            },
            "/api/v1/related/{title}": {
                "get": {
                    "summary": "Tags mentioned inside a wiki entry",
                    "parameters": [{"name": "title", "in": "path", "required": True, "schema": {"type": "string"}}],
                    "responses": {"200": {"description": "Related tags"}},
                }
            },
            "/api/v1/random": {"get": {"summary": "Random wiki entry", "responses": {"200": {"description": "OK"}}}},
            "/api/v1/wiki/batch": {
                "post": {
                    "summary": "Get up to 50 wiki entries in one request",
                    "requestBody": {
                        "required": True,
                        "content": {"application/json": {"schema": ref("BatchRequest")}},
                    },
                    "responses": {"200": {"description": "Batch result"}},
                }
            },
            "/api/v1/prompt/analyze": {
                "post": {
                    "summary": "Analyze a Stable-Diffusion style prompt tag by tag",
                    "requestBody": {
                        "required": True,
                        "content": {"application/json": {"schema": ref("PromptRequest")}},
                    },
                    "responses": {"200": {"description": "Per-tag analysis", "content": {"application/json": {"schema": ref("PromptAnalysis")}}}},
                }
            },
            "/api/v1/prompt/check": {
                "post": {
                    "summary": "Lightweight tag existence check with suggestions",
                    "requestBody": {
                        "required": True,
                        "content": {"application/json": {"schema": {"type": "object", "properties": {"tags": {"type": "array", "items": {"type": "string"}}}}}},
                    },
                    "responses": {"200": {"description": "Check result"}},
                }
            },
            "/api/v1/prompt/context": {
                "post": {
                    "summary": "Build an LLM-ready context block from a prompt's tags",
                    "requestBody": {
                        "required": True,
                        "content": {"application/json": {"schema": ref("PromptRequest")}},
                    },
                    "responses": {"200": {"description": "Context block"}},
                }
            },
        },
        "components": {
            "schemas": {
                "Health": {
                    "type": "object",
                    "properties": {
                        "ok": {"type": "boolean"},
                        "count": {"type": "integer"},
                        "snapshot": {"type": "string"},
                        "fts": {"type": "boolean"},
                    },
                },
                "SearchHit": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "integer"},
                        "title": {"type": "string"},
                        "aliases": {"type": "array", "items": {"type": "string"}},
                        "category": {"type": "string", "enum": ["general", "artist", "copyright", "character", "meta", "unknown"]},
                        "category_id": {"type": "integer", "nullable": True},
                        "post_count": {"type": "integer"},
                        "is_quality": {"type": "boolean"},
                        "snippet": {"type": "string"},
                        "match": {"type": "string", "enum": ["title", "fulltext"]},
                    },
                },
                "SearchResponse": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "mode": {"type": "string"},
                        "count": {"type": "integer"},
                        "results": {"type": "array", "items": ref("SearchHit")},
                    },
                },
                "WikiPage": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "integer"},
                        "title": {"type": "string"},
                        "aliases": {"type": "array", "items": {"type": "string"}},
                        "category": {"type": "string", "description": "Danbooru tag category name"},
                        "category_id": {"type": "integer", "nullable": True, "description": "0 general, 1 artist, 3 copyright, 4 character, 5 meta"},
                        "post_count": {"type": "integer"},
                        "is_quality": {"type": "boolean", "description": "true for quality/rating tags such as highres/masterpiece"},
                        "summary": {"type": "string"},
                        "body": {"type": "string", "description": "Raw Danbooru DText (only with include=body)"},
                        "text": {"type": "string", "description": "Plain text (only with include=text)"},
                        "markdown": {"type": "string"},
                        "headings": {"type": "array", "items": {"type": "object"}},
                        "related": {"type": "array", "items": {"type": "object"}},
                        "url": {"type": "string"},
                        "source_url": {"type": "string"},
                    },
                },
                "BatchRequest": {
                    "type": "object",
                    "properties": {
                        "titles": {"type": "array", "items": {"type": "string"}, "maxItems": 50},
                        "include": {"type": "string"},
                    },
                    "required": ["titles"],
                },
                "PromptRequest": {
                    "type": "object",
                    "properties": {
                        "text": {"type": "string", "description": "Prompt text, tags separated by comma or newline"},
                        "include_related": {"type": "boolean"},
                        "max_chars": {"type": "integer", "description": "For /prompt/context"},
                    },
                    "required": ["text"],
                },
                "PromptAnalysis": {
                    "type": "object",
                    "properties": {
                        "count": {"type": "integer"},
                        "found": {"type": "integer"},
                        "unknown": {"type": "integer"},
                        "tags": {"type": "array", "items": {"type": "object"}},
                    },
                },
            }
        },
    }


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
    print(f"API docs -> {url}api.html")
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
