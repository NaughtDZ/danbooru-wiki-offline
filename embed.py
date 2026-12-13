"""Optional semantic search for the offline Danbooru wiki.

Uses any OpenAI-compatible /v1/embeddings endpoint (LM Studio, Ollama, etc.).
The index is built manually from the web UI and stored under site/data/.

Nothing here runs at import time; the rest of the wiki works without numpy or
an embedding server.
"""
import json
import gc
import hashlib
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request

from concept_lexicon import CONCEPT_STOP, CONCEPT_SYNONYMS

try:
    import numpy as np
except Exception:  # noqa: BLE001
    np = None

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "site", "data")
DB_PATH = os.path.join(DATA, "wiki.db")
CONFIG_PATH = os.path.join(ROOT, "config.json")
VEC_PATH = os.path.join(DATA, "embeddings.npy")
IDS_PATH = os.path.join(DATA, "embeddings_ids.npy")
HASH_PATH = os.path.join(DATA, "embeddings_hashes.npy")
META_PATH = os.path.join(DATA, "embeddings_meta.json")
PART_PATH = os.path.join(DATA, "embeddings_part.npz")

CATEGORY_IDS = {"general": 0, "artist": 1, "copyright": 3, "character": 4, "meta": 5}

DEFAULT_CONFIG = {
    "base_url": "http://127.0.0.1:1234/v1",
    "api_key": "lm-studio",
    "model": "text-embedding-qwen3-embedding-0.6b",
    "batch_size": 32,
    "scope": "character,copyright",
    "max_chars": 400,
    "timeout": 180,
    "rerank_enabled": False,
    "rerank_base_url": "",
    "rerank_model": "qwen3-reranker-0.6b",
    "rerank_path": "/rerank",
    "rerank_top_n": 50,
    "hybrid_enabled": True,
    "hybrid_top_n": 200,
    "hybrid_bonus": 0.15,
}

_lock = threading.Lock()
_cancel = threading.Event()
_thread = None
_state = {
    "state": "idle",
    "total": 0,
    "done": 0,
    "failed": 0,
    "model": "",
    "scope": "",
    "dim": 0,
    "started_at": None,
    "finished_at": None,
    "error": None,
}
_cache = {"mtime": 0, "vectors": None, "ids": None, "meta": None}


def _release_cache():
    """Drop the mmap'd index so Windows can replace embeddings.npy."""
    _cache["vectors"] = None
    _cache["ids"] = None
    _cache["meta"] = None
    _cache["mtime"] = 0
    gc.collect()


def _replace_retry(src, dst, tries=6, delay=0.8):
    last = None
    for attempt in range(tries):
        try:
            os.replace(src, dst)
            return
        except PermissionError as exc:  # WinError 32: file in use
            last = exc
            time.sleep(delay)
    raise last


# --------------------------------------------------------------------------
# config
# --------------------------------------------------------------------------

def load_config():
    cfg = dict(DEFAULT_CONFIG)
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                cfg.update({k: v for k, v in data.items() if k in DEFAULT_CONFIG})
        except Exception:  # noqa: BLE001
            pass
    for env_key, cfg_key in (
        ("DB_WIKI_EMBED_BASE", "base_url"),
        ("DB_WIKI_EMBED_KEY", "api_key"),
        ("DB_WIKI_EMBED_MODEL", "model"),
    ):
        if os.environ.get(env_key):
            cfg[cfg_key] = os.environ[env_key]
    return cfg


def save_config(data):
    cfg = load_config()
    for key in DEFAULT_CONFIG:
        if key in data and data[key] not in (None, ""):
            cfg[key] = data[key]
    cfg["batch_size"] = max(1, min(int(cfg.get("batch_size") or 32), 256))
    cfg["max_chars"] = max(100, min(int(cfg.get("max_chars") or 400), 2000))
    cfg["timeout"] = max(10, min(int(cfg.get("timeout") or 180), 600))
    cfg["rerank_top_n"] = max(5, min(int(cfg.get("rerank_top_n") or 50), 200))
    cfg["hybrid_top_n"] = max(20, min(int(cfg.get("hybrid_top_n") or 200), 1000))
    cfg["hybrid_bonus"] = max(0.0, min(float(cfg.get("hybrid_bonus") or 0.15), 0.5))
    if not str(cfg.get("base_url") or "").startswith(("http://", "https://")):
        raise ValueError("base_url must start with http:// or https://")
    if cfg.get("rerank_base_url") and not str(cfg["rerank_base_url"]).startswith(("http://", "https://")):
        raise ValueError("rerank_base_url must start with http:// or https://")
    with open(CONFIG_PATH, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, ensure_ascii=False, indent=2)
    return cfg


def public_config():
    cfg = load_config()
    return {
        "base_url": cfg["base_url"],
        "api_key": "***" if cfg.get("api_key") else "",
        "model": cfg["model"],
        "batch_size": cfg["batch_size"],
        "scope": cfg["scope"],
        "max_chars": cfg["max_chars"],
        "timeout": cfg["timeout"],
        "rerank_enabled": bool(cfg.get("rerank_enabled")),
        "rerank_base_url": cfg.get("rerank_base_url") or "",
        "rerank_model": cfg.get("rerank_model") or "",
        "rerank_path": cfg.get("rerank_path") or "/rerank",
        "rerank_top_n": int(cfg.get("rerank_top_n") or 50),
        "hybrid_enabled": bool(cfg.get("hybrid_enabled", True)),
        "hybrid_top_n": int(cfg.get("hybrid_top_n") or 200),
        "hybrid_bonus": float(cfg.get("hybrid_bonus") or 0.15),
        "has_key": bool(cfg.get("api_key")),
    }


# --------------------------------------------------------------------------
# OpenAI-compatible client
# --------------------------------------------------------------------------

def _request(cfg, path="", payload=None, timeout=None, url=None):
    url = url or (cfg["base_url"].rstrip("/") + path)
    data = None
    headers = {"Accept": "application/json", "User-Agent": "danbooru-wiki-offline"}
    if cfg.get("api_key"):
        headers["Authorization"] = "Bearer " + str(cfg["api_key"])
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout or cfg.get("timeout", 180)) as resp:
        return json.loads(resp.read().decode("utf-8"))


def list_models(cfg=None):
    cfg = cfg or load_config()
    data = _request(cfg, "/models", timeout=20)
    return [m.get("id") for m in data.get("data", []) if m.get("id")]


def embed_texts(cfg, texts):
    if np is None:
        raise RuntimeError("numpy is not installed in this environment")
    data = _request(cfg, "/embeddings", {"model": cfg["model"], "input": texts})
    items = data.get("data") or []
    if len(items) != len(texts):
        raise RuntimeError("embedding server returned %d vectors for %d inputs" % (len(items), len(texts)))
    items.sort(key=lambda x: x.get("index", 0))
    return [np.asarray(x["embedding"], dtype=np.float32) for x in items]


def rerank_texts(cfg, query, documents, top_n=None):
    """Call an OpenAI/Cohere/Jina-style /rerank endpoint.

    Returns [(document_index, relevance_score)] sorted by score desc.
    """
    if not documents:
        return []
    base = (cfg.get("rerank_base_url") or cfg.get("base_url") or "").rstrip("/")
    path = cfg.get("rerank_path") or "/rerank"
    if not path.startswith("/"):
        path = "/" + path
    payload = {
        "model": cfg.get("rerank_model") or "",
        "query": query,
        "documents": documents,
    }
    if top_n:
        payload["top_n"] = int(top_n)
    data = _request(cfg, payload=payload, url=base + path)
    if isinstance(data, dict) and data.get("error"):
        raise RuntimeError(str(data["error"]))
    items = data.get("results")
    if items is None:
        items = data.get("data") or []
    out = []
    for item in items:
        idx = item.get("index")
        score = item.get("relevance_score", item.get("score"))
        if idx is None or score is None:
            continue
        out.append((int(idx), float(score)))
    out.sort(key=lambda x: x[1], reverse=True)
    return out[: int(top_n or len(out))]


# --------------------------------------------------------------------------
# index build
# --------------------------------------------------------------------------

def _body_text(body, limit):
    text = re.sub(r"\[\[([^\[\]|]+)\|([^\]]+)\]\]", r"\2", body or "")
    text = re.sub(r"\[\[([^\[\]]+)\]\]", r"\1", text)
    text = re.sub(r'"[^"\n]+":(?:https?://|/)[^\s<]*', "", text)
    text = re.sub(r"!post #\d+|!asset #\d+", "", text)
    text = re.sub(r"\{\{[^{}]+\}\}", "", text)
    text = re.sub(r"\[[^\]]*\]", "", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()[:limit]


def _scope_ids(scope):
    scope = (scope or "").strip().lower()
    if not scope or scope == "all":
        return None
    ids = []
    for part in scope.split(","):
        part = part.strip()
        if part in CATEGORY_IDS:
            ids.append(CATEGORY_IDS[part])
    return ids or None


def _text_hash(text):
    return int.from_bytes(
        hashlib.blake2b(text.encode("utf-8"), digest_size=8).digest(), "big", signed=False
    )


def _row_text(title, aliases, body, cfg):
    aliases = (aliases or "").replace("\n", ", ")
    summary = _body_text(body, cfg.get("max_chars", 400))
    return " | ".join(x for x in (title, aliases, summary) if x)


def _load_rows(scope, limit=None):
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        sql = "SELECT id,title,aliases,body,category FROM pages"
        params = []
        ids = _scope_ids(scope)
        if ids:
            sql += " WHERE category IN (%s)" % ",".join("?" for _ in ids)
            params.extend(ids)
        sql += " ORDER BY id"
        if limit:
            sql += " LIMIT ?"
            params.append(int(limit))
        rows = conn.execute(sql, params).fetchall()
    finally:
        conn.close()
    out = []
    cfg = load_config()
    for r in rows:
        text = _row_text(r["title"], r["aliases"], r["body"], cfg)
        out.append((r["id"], text, _text_hash(text)))
    return out


def _normalize_vec(vec):
    arr = np.asarray(vec, dtype=np.float32)
    norm = float(np.linalg.norm(arr))
    if norm > 0:
        arr = arr / norm
    return arr.astype(np.float16)


def _save_part(new_map):
    ids = np.asarray(list(new_map.keys()), dtype=np.int64)
    vecs = np.asarray(list(new_map.values()), dtype=np.float16)
    tmp = PART_PATH + ".tmp.npz"
    np.savez(tmp, ids=ids, vectors=vecs)
    _replace_retry(tmp, PART_PATH)


def _save_final(rows, mat16, cfg, diff=None):
    _release_cache()
    ids = np.asarray([pid for pid, _t, _h in rows], dtype=np.int64)
    hashes = np.asarray([h for _pid, _t, h in rows], dtype=np.uint64)
    for path, arr in ((VEC_PATH, mat16), (IDS_PATH, ids), (HASH_PATH, hashes)):
        tmp = path + ".tmp.npy"
        np.save(tmp, arr)
        _replace_retry(tmp, path)
    meta = {
        "model": cfg["model"],
        "base_url": cfg["base_url"],
        "dim": int(mat16.shape[1]),
        "count": int(mat16.shape[0]),
        "scope": cfg.get("scope", ""),
        "max_chars": int(cfg.get("max_chars") or 400),
        "normalized": True,
        "has_hashes": True,
        "diff": diff or {},
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    tmp = META_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(meta, fh, ensure_ascii=False, indent=2)
    _replace_retry(tmp, META_PATH)
    if os.path.exists(PART_PATH):
        os.remove(PART_PATH)
    return meta


def _diff(rows, cfg):
    """Compare current rows with the on-disk index; returns (reuse, diff)."""
    if not (os.path.exists(VEC_PATH) and os.path.exists(IDS_PATH) and os.path.exists(HASH_PATH)):
        return {}, {"requires_full": True, "reason": "旧索引没有 hash 基线"}
    try:
        with open(META_PATH, encoding="utf-8") as fh:
            meta = json.load(fh)
    except Exception:  # noqa: BLE001
        return {}, {"requires_full": True, "reason": "索引 meta 读取失败"}
    if meta.get("model") != cfg["model"]:
        return {}, {"requires_full": True, "reason": "索引模型与当前配置不一致"}
    if int(meta.get("max_chars", 400)) != int(cfg.get("max_chars") or 400):
        return {}, {"requires_full": True, "reason": "摘要长度变化，需要全量重建"}
    old_ids = np.load(IDS_PATH)
    old_hashes = np.load(HASH_PATH)
    old_map = {int(pid): i for i, pid in enumerate(old_ids)}
    old_hash = {int(pid): int(h) for pid, h in zip(old_ids, old_hashes)}
    reuse = {}
    diff = {"new": 0, "changed": 0, "same": 0, "removed": 0, "requires_full": False}
    current = set()
    for pid, _text, h in rows:
        current.add(pid)
        if pid not in old_map:
            diff["new"] += 1
        elif old_hash.get(pid) != h:
            diff["changed"] += 1
        else:
            diff["same"] += 1
            reuse[pid] = old_map[pid]
    diff["removed"] = sum(1 for pid in old_map if pid not in current)
    return reuse, diff


def scan(scope=None, limit=None):
    if np is None:
        raise RuntimeError("numpy is not installed")
    cfg = load_config()
    if scope:
        cfg["scope"] = scope
    if not os.path.exists(HASH_PATH) and os.path.exists(VEC_PATH) and os.path.exists(IDS_PATH):
        try:
            bootstrap_hashes()
        except Exception:  # noqa: BLE001
            pass
    rows = _load_rows(cfg.get("scope", ""), limit)
    _reuse, diff = _diff(rows, cfg)
    return {
        "scope": cfg.get("scope", ""),
        "current": len(rows),
        "baseline": not diff.get("requires_full"),
        "requires_full": bool(diff.get("requires_full")),
        "reason": diff.get("reason", ""),
        "new": diff.get("new", 0),
        "changed": diff.get("changed", 0),
        "same": diff.get("same", 0),
        "removed": diff.get("removed", 0),
    }


def bootstrap_hashes():
    """Build a hash baseline for an index created before hashes existed."""
    if np is None:
        raise RuntimeError("numpy is not installed")
    if not (os.path.exists(VEC_PATH) and os.path.exists(IDS_PATH)):
        raise RuntimeError("no index to bootstrap")
    ids = np.load(IDS_PATH)
    if os.path.exists(HASH_PATH):
        return {"ok": True, "bootstrapped": False, "count": int(len(ids))}
    cfg = load_config()
    conn = sqlite3.connect(DB_PATH)
    try:
        rows = conn.execute("SELECT id,title,aliases,body FROM pages").fetchall()
    finally:
        conn.close()
    by_id = {int(r[0]): (r[1], r[2], r[3]) for r in rows}
    hashes = np.empty(len(ids), dtype=np.uint64)
    missing = 0
    for i, pid in enumerate(ids):
        data = by_id.get(int(pid))
        if data is None:
            hashes[i] = 0
            missing += 1
            continue
        hashes[i] = _text_hash(_row_text(data[0], data[1], data[2], cfg))
    tmp = HASH_PATH + ".tmp.npy"
    np.save(tmp, hashes)
    _replace_retry(tmp, HASH_PATH)
    try:
        with open(META_PATH, encoding="utf-8") as fh:
            meta = json.load(fh)
        meta["has_hashes"] = True
        with open(META_PATH + ".tmp", "w", encoding="utf-8") as fh:
            json.dump(meta, fh, ensure_ascii=False, indent=2)
        _replace_retry(META_PATH + ".tmp", META_PATH)
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, "bootstrapped": True, "count": int(len(ids)), "missing": missing}


def _set_state(**kw):
    with _lock:
        _state.update(kw)


def _run_build(cfg, scope, limit, mode="incremental"):
    try:
        rows = _load_rows(scope, limit)
        model = cfg["model"]
        reuse = {}
        diff = {}
        if mode == "incremental":
            reuse, diff = _diff(rows, cfg)
            if diff.get("requires_full"):
                reuse = {}
                mode = "full"
        todo = [r for r in rows if r[0] not in reuse]
        total = len(todo)
        _set_state(state="running", total=total, done=0, failed=0, model=model,
                   scope=scope, started_at=time.strftime("%Y-%m-%dT%H:%M:%S"),
                   error=None, mode=mode, diff=diff)
        new_map = {}
        todo_ids = {pid for pid, _t, _h in todo}
        if os.path.exists(PART_PATH):
            try:
                part = np.load(PART_PATH)
                if "ids" in part:
                    for pid, vec in zip(part["ids"], part["vectors"]):
                        pid = int(pid)
                        if pid in todo_ids:
                            new_map[pid] = np.asarray(vec, dtype=np.float16)
            except Exception:  # noqa: BLE001
                new_map = {}
        pending = [r for r in todo if r[0] not in new_map]
        _set_state(done=len(new_map))
        batch_size = max(1, int(cfg.get("batch_size") or 32))
        dim = len(next(iter(new_map.values()))) if new_map else 0
        for start in range(0, len(pending), batch_size):
            if _cancel.is_set():
                _save_part(new_map)
                _set_state(state="cancelled", finished_at=time.strftime("%Y-%m-%dT%H:%M:%S"))
                return
            batch = pending[start:start + batch_size]
            texts = [t for _, t, _ in batch]
            vecs = None
            last_err = None
            for attempt in range(3):
                try:
                    vecs = embed_texts(cfg, texts)
                    break
                except Exception as exc:  # noqa: BLE001
                    last_err = str(exc)
                    time.sleep(1 + attempt)
            if vecs is None:
                _save_part(new_map)
                _set_state(state="error", error=last_err or "embedding failed")
                return
            for (pid, _t, _h), vec in zip(batch, vecs):
                normalized = _normalize_vec(vec)
                new_map[pid] = normalized
                dim = normalized.shape[0]
            _set_state(done=len(new_map), dim=dim)
            if (start // batch_size) % 20 == 0:
                _save_part(new_map)
        if not new_map and not reuse:
            _set_state(state="error", error="no rows selected")
            return
        old_vectors = np.load(VEC_PATH, mmap_mode="r") if reuse else None
        if dim == 0 and old_vectors is not None:
            dim = int(old_vectors.shape[1])
        mat = np.empty((len(rows), dim), dtype=np.float16)
        for i, (pid, _t, _h) in enumerate(rows):
            if pid in reuse:
                mat[i] = old_vectors[reuse[pid]]
            else:
                mat[i] = new_map[pid]
        if old_vectors is not None:
            del old_vectors
            gc.collect()
        meta = _save_final(rows, mat, cfg, diff)
        _set_state(state="done", done=meta["count"], total=meta["count"], dim=meta["dim"],
                   finished_at=time.strftime("%Y-%m-%dT%H:%M:%S"))
    except Exception as exc:  # noqa: BLE001
        _set_state(state="error", error=str(exc))


def start_build(scope=None, limit=None, mode="incremental"):
    global _thread
    if np is None:
        raise RuntimeError("numpy is not installed; run: uv pip install numpy")
    with _lock:
        if _state["state"] == "running":
            raise ValueError("an embedding build is already running")
    cfg = load_config()
    if scope:
        cfg["scope"] = scope
    _cancel.clear()
    _thread = threading.Thread(
        target=_run_build, args=(cfg, cfg.get("scope", ""), limit, mode), daemon=True
    )
    _thread.start()
    return status()


def cancel_build():
    _cancel.set()
    return status()


def status():
    with _lock:
        data = dict(_state)
    data["has_index"] = os.path.exists(VEC_PATH) and os.path.exists(IDS_PATH)
    data["has_hashes"] = os.path.exists(HASH_PATH)
    data["numpy"] = np is not None
    if data["has_index"]:
        try:
            with open(META_PATH, encoding="utf-8") as fh:
                meta = json.load(fh)
            data["index"] = meta
            data["index_size_mb"] = round(
                (os.path.getsize(VEC_PATH) + os.path.getsize(IDS_PATH)) / 1e6, 1
            )
        except Exception:  # noqa: BLE001
            data["index"] = None
    else:
        data["index"] = None
    return data


# --------------------------------------------------------------------------
# search
# --------------------------------------------------------------------------

def _load_index():
    if not (os.path.exists(VEC_PATH) and os.path.exists(IDS_PATH) and os.path.exists(META_PATH)):
        raise RuntimeError("semantic index not built yet")
    mtime = os.path.getmtime(VEC_PATH)
    if _cache["mtime"] != mtime or _cache["vectors"] is None:
        _cache["vectors"] = np.load(VEC_PATH, mmap_mode="r")
        _cache["ids"] = np.load(IDS_PATH)
        with open(META_PATH, encoding="utf-8") as fh:
            _cache["meta"] = json.load(fh)
        _cache["mtime"] = mtime
    return _cache["vectors"], _cache["ids"], _cache["meta"]


_id_cache = {"ids": None, "map": None}


def _id_to_row(ids):
    if _id_cache["ids"] is not ids:
        _id_cache["map"] = {int(pid): i for i, pid in enumerate(ids)}
        _id_cache["ids"] = ids
    return _id_cache["map"]


def _fts_candidates(query, limit=200):
    """Staged FTS lookup sharing the concept lexicon; returns [(page_id, rank)]."""
    tokens = re.findall(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]+", query or "")
    hard, soft = [], []
    for token in tokens:
        if token.isascii():
            hard.append(token.lower())
        else:
            if token in CONCEPT_STOP:
                continue
            for cn, syns in CONCEPT_SYNONYMS.items():
                if not cn.isascii() and cn in token:
                    soft.extend(syns)
    hard = list(dict.fromkeys(hard))
    soft = [s for s in dict.fromkeys(soft) if s not in hard]
    stages = []
    if hard and soft:
        stages.append(
            " AND ".join('"%s"*' % t for t in hard)
            + " AND (" + " OR ".join('"%s"*' % t for t in soft) + ")"
        )
    if hard:
        stages.append(" AND ".join('"%s"*' % t for t in hard))
    if soft:
        stages.append(" OR ".join('"%s"*' % t for t in soft))
    if not stages:
        return []
    conn = sqlite3.connect(DB_PATH)
    try:
        for fts in stages:
            try:
                rows = conn.execute(
                    "SELECT rowid FROM pages_fts WHERE pages_fts MATCH ? ORDER BY rank LIMIT ?",
                    (fts, limit),
                ).fetchall()
            except sqlite3.OperationalError:
                continue
            if rows:
                return [(int(r[0]), rank) for rank, r in enumerate(rows)]
    finally:
        conn.close()
    return []


def semantic_search(query, limit=10, category=None, rerank=None, hybrid=None):
    if np is None:
        raise RuntimeError("numpy is not installed")
    cfg = load_config()
    if rerank is None:
        rerank = bool(cfg.get("rerank_enabled"))
    if hybrid is None:
        hybrid = bool(cfg.get("hybrid_enabled", True))
    vectors, ids, meta = _load_index()
    if meta.get("model") and meta["model"] != cfg["model"]:
        raise RuntimeError(
            "index was built with model %r, current config is %r; rebuild or switch model back"
            % (meta["model"], cfg["model"])
        )
    qv = embed_texts(cfg, [query])[0]
    norm = float(np.linalg.norm(qv))
    if norm == 0:
        raise RuntimeError("query embedding is empty")
    qv = qv / norm
    scores = np.empty(len(ids), dtype=np.float32)
    chunk = 20000
    for start in range(0, len(ids), chunk):
        block = np.asarray(vectors[start:start + chunk], dtype=np.float32)
        scores[start:start + chunk] = block @ qv

    hybrid_top = int(cfg.get("hybrid_top_n") or 200)
    pool = max(limit * 5, 50)
    if rerank:
        pool = max(pool, int(cfg.get("rerank_top_n") or 50))
    if hybrid:
        pool = max(pool, hybrid_top)
    pool = min(pool, len(ids))
    top = np.argpartition(-scores, pool - 1)[:pool]
    top = top[np.argsort(-scores[top])]

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    candidates = []
    seen = set()
    hybrid_meta = {"enabled": bool(hybrid), "applied": False, "fts_hits": 0}
    try:
        def add_candidate(row, score_value, bonus=None):
            text = " | ".join(
                x for x in (
                    row["title"],
                    (row["aliases"] or "").replace("\n", ", "),
                    _body_text(row["body"], cfg.get("max_chars", 400)),
                ) if x
            )
            item = {
                "id": row["id"],
                "title": row["title"],
                "category": row["category"],
                "post_count": row["post_count"],
                "score": round(float(score_value), 4),
                "text": text,
            }
            if bonus is not None:
                item["_hybrid"] = round(float(bonus), 4)
            candidates.append(item)
            seen.add(row["id"])

        for i in top:
            pid = int(ids[i])
            row = conn.execute(
                "SELECT id,title,aliases,body,category,post_count FROM pages WHERE id=?", (pid,)
            ).fetchone()
            if not row:
                continue
            if category is not None and row["category"] != category:
                continue
            add_candidate(row, scores[i])

        if hybrid:
            fts_rows = _fts_candidates(query, hybrid_top)
            if fts_rows:
                id_map = _id_to_row(ids)
                base_bonus = float(cfg.get("hybrid_bonus") or 0.15)
                fts_rank = {pid: rank for pid, rank in fts_rows}
                total = max(1, len(fts_rows))
                rank_bonus = {}
                for pid, rank in fts_rows:
                    rank_bonus[pid] = base_bonus * (0.3 + 0.7 * (1.0 - rank / total))
                for item in candidates:
                    bonus = rank_bonus.get(item["id"])
                    if bonus is not None:
                        item["_hybrid"] = round(bonus, 4)
                for pid, rank in fts_rows:
                    if pid in seen:
                        continue
                    i = id_map.get(pid)
                    if i is None:
                        continue
                    row = conn.execute(
                        "SELECT id,title,aliases,body,category,post_count FROM pages WHERE id=?", (pid,)
                    ).fetchone()
                    if not row:
                        continue
                    if category is not None and row["category"] != category:
                        continue
                    add_candidate(row, scores[i], rank_bonus[pid])
                hybrid_meta = {"enabled": True, "applied": True, "fts_hits": len(fts_rows)}
    finally:
        conn.close()

    candidates.sort(key=lambda c: c["score"] + c.get("_hybrid", 0.0), reverse=True)

    rerank_meta = {"enabled": bool(rerank), "applied": False, "model": cfg.get("rerank_model") or ""}
    if rerank and candidates:
        try:
            ranked = rerank_texts(cfg, query, [c["text"] for c in candidates], top_n=limit)
            ordered = []
            for idx, score in ranked:
                if 0 <= idx < len(candidates):
                    item = dict(candidates[idx])
                    item["rerank_score"] = round(score, 4)
                    ordered.append(item)
            if ordered:
                candidates = ordered
                rerank_meta["applied"] = True
        except Exception as exc:  # noqa: BLE001
            rerank_meta["error"] = str(exc)

    results = candidates[:limit]
    for item in results:
        item.pop("text", None)
        bonus = item.pop("_hybrid", None)
        if bonus:
            item["hybrid_score"] = round(item["score"] + bonus, 4)
    return {
        "query": query,
        "count": len(results),
        "results": results,
        "model": meta.get("model"),
        "hybrid": hybrid_meta,
        "rerank": rerank_meta,
    }
