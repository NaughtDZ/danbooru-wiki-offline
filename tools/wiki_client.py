#!/usr/bin/env python3
"""Tiny CLI for the local Danbooru Wiki HTTP API.

Zero dependencies (stdlib only).  Defaults to http://127.0.0.1:8765/api/v1
and can be pointed elsewhere with DB_WIKI_API.

Examples:
    python tools/wiki_client.py health
    python tools/wiki_client.py wiki twintails
    python tools/wiki_client.py wiki twintails --format text
    python tools/wiki_client.py resolve 双马尾
    python tools/wiki_client.py analyze "1girl, solo, blue_eyes, twin_tail"
    python tools/wiki_client.py check "1girl, blie_eyes"
    python tools/wiki_client.py context "1girl, twintails" --max 2000
    python tools/wiki_client.py search twintails --limit 5
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

API = os.environ.get("DB_WIKI_API", "http://127.0.0.1:8765/api/v1").rstrip("/")


def request(path, payload=None, timeout=30):
    url = API + path
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8"), resp.headers.get("Content-Type", "")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise SystemExit(f"HTTP {exc.code}: {body}")
    except urllib.error.URLError as exc:
        raise SystemExit(
            f"无法连接 {API}（{exc.reason}）。\n"
            "请先启动离线 Wiki：双击 启动离线Wiki.bat，或运行 .venv\\Scripts\\python.exe serve.py"
        )


def get_json(path):
    body, _ = request(path)
    return json.loads(body)


def post_json(path, payload):
    body, _ = request(path, payload)
    return json.loads(body)


def print_json(obj):
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def cmd_health(args):
    print_json(get_json("/health"))


def cmd_search(args):
    q = urllib.parse.quote(args.query)
    data = get_json(f"/search?q={q}&limit={args.limit}&mode={args.mode}")
    if args.json:
        print_json(data)
        return
    print(f"搜索 {args.query!r}：{data['count']} 条")
    for r in data["results"]:
        aliases = ("  aliases: " + ", ".join(r["aliases"][:5])) if r.get("aliases") else ""
        print(f"- {r['title']} (#{r['id']}){aliases}")
        if r.get("snippet"):
            print("    " + r["snippet"].replace("<mark>", "[").replace("</mark>", "]")[:160])


def cmd_wiki(args):
    q = urllib.parse.quote(args.title)
    if args.format in ("text", "markdown"):
        body, ctype = request(f"/wiki/{q}?format={args.format}")
        print(body)
        return
    include = args.include or ""
    path = f"/wiki/{q}"
    if include:
        path += "?include=" + urllib.parse.quote(include)
    data = get_json(path)
    if args.json:
        print_json(data)
        return
    print(f"# {data['title']}  (#{data['id']})")
    if data.get("aliases"):
        print("aliases: " + ", ".join(data["aliases"][:12]))
    print("updated: " + (data.get("updated_at") or ""))
    if data.get("summary"):
        print("\n" + data["summary"])
    if data.get("related"):
        print("\nrelated: " + ", ".join(r["title"] for r in data["related"]))
    print("\nsource: " + data.get("source_url", ""))


def cmd_resolve(args):
    q = urllib.parse.quote(args.name)
    data = get_json(f"/resolve?name={q}")
    if args.json:
        print_json(data)
        return
    if data["found"]:
        print(
            f"{data['input']} -> {data['canonical']} (#{data['id']}, "
            f"category={data.get('category', 'unknown')}, matched_by={data['matched_by']})"
        )
        print("aliases: " + ", ".join(data.get("aliases", [])[:12]))
        if data.get("summary"):
            print("summary: " + data["summary"][:300])
    else:
        print(f"{data['input']} -> 未找到")
        for s in data.get("suggestions", []):
            print(f"  ? {s['title']} (#{s['id']})")


def cmd_related(args):
    q = urllib.parse.quote(args.title)
    data = get_json(f"/related/{q}")
    if args.json:
        print_json(data)
        return
    print(f"{data['title']} 的相关标签（{data['count']}）：")
    print(", ".join(r["title"] for r in data["related"]))


def cmd_analyze(args):
    data = post_json("/prompt/analyze", {
        "text": args.text,
        "include_related": args.related,
    })
    if args.json:
        print_json(data)
        return
    print(f"共 {data['count']} 项，命中 {data['found']}，未知 {data['unknown']}\n")
    for t in data["tags"]:
        if t.get("type") == "control":
            print(f"· {t['raw']}  (control, 不查 wiki)")
        elif t["found"]:
            mark = "✓"
            extra = ""
            if t.get("canonical") and t["canonical"] != t["tag"]:
                extra = f" -> {t['canonical']}"
            cat = t.get("category", "unknown")
            quality = " quality" if t.get("is_quality") else ""
            print(f"{mark} {t['tag']}{extra}  ({cat}{quality})  [{t['summary'][:110]}]")
            if args.related and t.get("related"):
                print("    related: " + ", ".join(r["title"] for r in t["related"][:12]))
        else:
            sugg = ", ".join(s["title"] for s in t.get("suggestions", [])) or "（无建议）"
            print(f"✗ {t['tag']}  建议: {sugg}")


def cmd_check(args):
    tags = args.tags if args.tags else [t.strip() for t in args.text.split(",") if t.strip()]
    data = post_json("/prompt/check", {"tags": tags})
    if args.json:
        print_json(data)
        return
    print(f"共 {data['count']} 个，存在 {data['found']}，未知 {data['unknown']}\n")
    for t in data["tags"]:
        if t["found"]:
            print(f"✓ {t['tag']} -> {t['canonical']}  ({t.get('category', 'unknown')})")
        else:
            sugg = ", ".join(s["title"] for s in t.get("suggestions", [])) or "（无建议）"
            print(f"✗ {t['tag']}  建议: {sugg}")


def cmd_context(args):
    data = post_json("/prompt/context", {"text": args.text, "max_chars": args.max})
    if args.json:
        print_json(data)
        return
    print(data["context"])


def cmd_concept(args):
    q = urllib.parse.quote(args.query)
    path = f"/concept?q={q}&limit={args.limit}"
    if args.category:
        path += "&category=" + urllib.parse.quote(args.category)
    data = get_json(path)
    if args.json:
        print_json(data)
        return
    print(f"概念检索: {data['query']}")
    print(f"  hard: {', '.join(data.get('hard', [])) or '-'}")
    print(f"  soft: {', '.join(data.get('soft', [])) or '-'}")
    print(f"  stage: {', '.join(data.get('stages', [])) or '-'}\n")
    for i, r in enumerate(data.get("results", []), 1):
        print(f"{i}. {r['title']}  ({r['category']}, {r['post_count']} posts, score {r['score']})")
        if r.get("snippet"):
            print("   " + r["snippet"][:160].replace("«", "[").replace("»", "]"))


def cmd_semantic(args):
    q = urllib.parse.quote(args.query)
    path = f"/semantic?q={q}&limit={args.limit}"
    if args.category:
        path += "&category=" + urllib.parse.quote(args.category)
    if args.rerank:
        path += "&rerank=1"
    if args.no_hybrid:
        path += "&hybrid=0"
    data = get_json(path)
    if args.json:
        print_json(data)
        return
    print(f"语义搜索: {data.get('query')}  (model {data.get('model', '?')})")
    for i, r in enumerate(data.get("results", []), 1):
        print(f"{i}. {r['title']}  (score {r['score']}, {r['post_count']} posts)")


def cmd_batch(args):
    data = post_json("/wiki/batch", {"titles": args.titles, "include": "summary,aliases,related"})
    if args.json:
        print_json(data)
        return
    for r in data["results"]:
        print(f"# {r['title']} (#{r['id']})")
        if r.get("summary"):
            print("  " + r["summary"][:300])
        if r.get("related"):
            print("  related: " + ", ".join(x["title"] for x in r["related"][:10]))
        print()
    if data["missing"]:
        print("未找到: " + ", ".join(data["missing"]))


def main():
    ap = argparse.ArgumentParser(description="Danbooru Wiki API CLI")
    sub = ap.add_subparsers(dest="command", required=True)

    sub.add_parser("health", help="健康检查").set_defaults(func=cmd_health)

    p = sub.add_parser("search", help="搜索词条")
    p.add_argument("query")
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--mode", default="auto", choices=["auto", "title", "fulltext"])
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_search)

    p = sub.add_parser("wiki", help="查看词条")
    p.add_argument("title")
    p.add_argument("--format", default="json", choices=["json", "text", "markdown"])
    p.add_argument("--include", default="")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_wiki)

    p = sub.add_parser("resolve", help="别名/拼写 -> 规范 tag")
    p.add_argument("name")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_resolve)

    p = sub.add_parser("related", help="相关标签")
    p.add_argument("title")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_related)

    p = sub.add_parser("analyze", help="逐 tag 分析提示词")
    p.add_argument("text")
    p.add_argument("--related", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_analyze)

    p = sub.add_parser("check", help="校验 tag 是否存在")
    p.add_argument("text", nargs="?", default="")
    p.add_argument("tags", nargs="*")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("context", help="生成 LLM 上下文")
    p.add_argument("text")
    p.add_argument("--max", type=int, default=4000)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_context)

    p = sub.add_parser("concept", help="自然语言概念 -> 候选 tag")
    p.add_argument("query")
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--category", default="")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_concept)

    p = sub.add_parser("semantic", help="语义搜索（需要先建向量索引）")
    p.add_argument("query")
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--category", default="")
    p.add_argument("--rerank", action="store_true", help="启用重排（需配置 /rerank 端点）")
    p.add_argument("--no-hybrid", action="store_true", help="关闭 hybrid（默认按配置开启）")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_semantic)

    p = sub.add_parser("batch", help="批量查词条")
    p.add_argument("titles", nargs="+")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_batch)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
