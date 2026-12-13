# Danbooru Wiki 离线版

把 Danbooru 的整套 Wiki——标签定义、角色 / 作品 / 画师条目、术语、站务帮助——搬到本地，
用一个**零第三方依赖**的 Python 小服务 + 静态网页来浏览和全文检索，断网也能查。

- **290,564 条词条** / **295,012 个别名**（中 / 日 / 韩 / 英）
- SQLite FTS5 全文索引约 310 MB，正文命中带高亮摘要
- 数据截止 **2026-12-09**（2026-06 快照 + 官方 API 增量）

[**⬇ 下载数据包**](https://github.com/NaughtDZ/danbooru-wiki-offline/releases/latest) ·
[源码](https://github.com/NaughtDZ/danbooru-wiki-offline)

![首页](docs/screenshot.png)

## 功能

- **即时搜索**：标题 / 别名的精确、前缀、子串匹配，输入时实时下拉建议；按 `/` 聚焦搜索框
- **全文搜索**：FTS5 索引整篇正文；中文查询自动走 LIKE 兜底
- **DText 渲染**：`[[内链]]`、`"文字":URL`、`h4#anchor.` 标题、多层列表、引用、代码块、`[expand]` 折叠、
  `[b]/[i]/[u]/[spoiler]`、`{{模板}}`、`!post #id` 等；站内链接可直接跳转
- **词条页**：别名点选、自动目录、正文提及的相关标签、上一篇 / 下一篇、在线对照链接
- **标签分类**：每条词条带 Danbooru 官方分类（general / artist / copyright / character / meta）与
  `is_quality` 质量标记、`post_count`，搜索、API、Skill 都可用
- **关键词搜索**：标题/别名子串匹配，残缺词也能搜（`miku` → `hatsune_miku`、`twintail` → `twintails`）；
  `limit` / `offset` 分页，网页每页可选 50 / 100 / 200
- **概念检索**：`/api/v1/concept` 把「作品 + 属性 + 角色类型」的自然语言描述拆成字面词和同义词，
  用 FTS 组合检索并按分类/热度排序（如「Fate/Apocrypha 少年 femboy 角色」→ `astolfo_(fate)`）
- **可选语义搜索**：接任意 OpenAI 兼容的 embedding 服务（LM Studio / Ollama / vLLM），
  在 <http://127.0.0.1:8765/embed.html> 手动建索引，向量文件存本地 `site/data/`
- **入口**：按首字母浏览、最近更新、随机词条（`R` 键）、91 篇帮助文档
- 深色 / 浅色主题、移动端适配

![词条页](docs/screenshot-page.png)

## 快速开始

### 1. 获取代码

```bash
git clone https://github.com/NaughtDZ/danbooru-wiki-offline.git
cd danbooru-wiki-offline
```

### 2. 获取数据（二选一）

**A. 下载现成数据包**（推荐，[Releases](https://github.com/NaughtDZ/danbooru-wiki-offline/releases/latest)）

| 文件 | 大小 | 内容 |
|---|---|---|
| `danbooru-wiki-data-core.zip` | 45 MB | 标题/别名索引 + 全部词条正文，标题搜索与浏览完整可用 |
| `danbooru-wiki-data-full.zip` | 195 MB | 额外含 SQLite FTS5 全文索引 + API 查询表，支持正文搜索和 HTTP API |

解压后把 `data/` 目录放到 `site/data/`，即：

```
site/data/meta.json
site/data/index.json
site/data/pages/0000.json ...
site/data/wiki.db
```

**B. 从源头自行构建**

```bash
# HuggingFace 快照，约 137 MB；国内可先设置代理：set DB_PROXY=http://127.0.0.1:2333
python tools/download_dataset.py

# 可选：用 Danbooru API 补抓快照之后更新的词条（需要能访问 danbooru.donmai.us）
python tools/fetch_incremental.py

# 生成分片索引 + SQLite FTS5（约 40 秒，输出 400 MB 左右）
python tools/build.py
```

只想先跑起来、不要全文索引的话：`python tools/build.py --no-fts`。

> 项目零第三方依赖，用系统 Python 也能构建；想完全隔离的话，先按下一步建好 `.venv`，
> 再把上面的 `python` 换成 `.venv\Scripts\python.exe`。

### 3. 创建隔离环境并启动

项目零第三方依赖（只用 Python 标准库），但仍建议用项目内 `.venv` 运行，
避免用到全局 Python、也避免以后误装依赖污染系统环境：

```bash
uv venv --python 3.12 --seed .venv
# 没有 uv 的话：python -m venv .venv
```

Windows 双击 **`启动离线Wiki.bat`**（脚本会优先使用 `.venv\Scripts\python.exe`），
或者手动启动：

```bash
.venv\Scripts\python.exe serve.py      # Windows
.venv/bin/python serve.py              # macOS / Linux
```

默认地址 <http://127.0.0.1:8765/>（端口被占用时自动顺延），关闭命令行窗口即停止。

> 必须通过这个本地服务打开，不能直接双击 `site/index.html`：
> 浏览器在 `file://` 下会阻止页面读取本地 JSON 数据和全文搜索接口。

## 可选：语义搜索（向量索引）

项目基础功能零第三方依赖；语义搜索需要一个 OpenAI 兼容的 embedding 服务，
索引文件保存在 `site/data/`，不联网、不上传。

```bash
# 1. 只往项目 .venv 里装 numpy
uv pip install --python .venv\\Scripts\\python.exe numpy
```

2. 启动 Wiki，打开 <http://127.0.0.1:8765/embed.html>
3. 填 Base URL（LM Studio 默认 `http://127.0.0.1:1234/v1`）、选 embedding 模型
   （如 `text-embedding-qwen3-embedding-0.6b`）、选范围（默认 character + copyright，约 17.8 万）
4. 「测试连接」→「保存配置」→「开始向量化」
5. 构建完成后用页面里的「语义搜索测试」，或 `GET /api/v1/semantic?q=...`

- 配置文件 `config.json`（根目录，含 API key，已 gitignore）
- 向量文件 `site/data/embeddings.npy` / `embeddings_ids.npy` / `embeddings_meta.json`
- 中断后再次点「开始向量化」会从上次进度继续
- 全量 29 万条会很久；默认只索引 character + copyright
- **增量构建**：索引带 `site/data/embeddings_hashes.npy` 文本指纹。
  「扫描差异」显示新增 / 更新 / 复用 / 移除，「增量构建」只嵌入新增和变更的词条；
  「全量重建」从零开始。wiki 更新后通常只需重嵌变化的部分
- 旧索引没有 hash 基线时，首次「扫描差异」会自动按当前 DB 文本补算基线（之后增量生效）
- 「重排（可选）」：向量召回前 N 条后，调 Cohere / Jina 风格的 `POST /rerank`
  （`{model, query, documents, top_n}`）重排；LM Studio 若没有该端点会提示不可用并回退到向量排序
- **Hybrid 检索**（默认开启）：向量候选 + concept FTS 候选合并，FTS 命中按排名加 bonus，
  不依赖 rerank 模型；`?hybrid=0` 可关闭

### 主页搜索的语义开关

搜索框右侧有「语义」按钮，状态存在浏览器 `localStorage`（`dbw-semantic`）：

- 开启后**只有按 Enter** 才调用 embedding，输入过程仍然只做本地建议
- 字面结果和 FTS 都为空时，自动补一次语义结果（无结果 fallback）
- 没建向量索引时 fallback 静默跳过；显式语义模式会提示去 `/embed.html`

## 常用操作

| 操作 | 说明 |
|---|---|
| `/` | 聚焦搜索框 |
| `Enter` | 搜索（标题 / 别名优先，正文其次） |
| `R` | 随机词条 |
| `Esc` | 关闭搜索建议 |
| 右上角 ◐ | 切换深色 / 浅色主题 |

## HTTP API（给 Agent / 脚本用）

服务同时提供一套只读 HTTP API，适合 DSH 等 agent 直接查 wiki 来写提示词：

- 文档页：<http://127.0.0.1:8765/api.html>
- OpenAPI 3.0：<http://127.0.0.1:8765/api/v1/openapi.json>

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/health` | 健康检查 + 数据规模 |
| GET | `/api/v1/categories` | 分类统计 + 质量标签列表 |
| GET | `/api/v1/wiki/{title}` | 取词条（标题 / 别名 / 数字 id），`?format=text` 直接拿纯文本 |
| GET | `/api/v1/search?q=` | 标题 / 别名 / 全文搜索 |
| GET | `/api/v1/concept?q=` | 自然语言概念 → 候选 tag（同义词扩展 + 分类过滤） |
| GET | `/api/v1/semantic?q=` | 语义搜索（需先在 `/embed.html` 建索引） |
| POST | `/api/v1/embed/build` | 手动触发向量化 |
| GET | `/api/v1/embed/status` | 向量化进度 / 索引信息 |
| GET | `/api/v1/resolve?name=` | 别名 / 拼写 → 规范 tag，找不到给相似建议 |
| GET | `/api/v1/related/{title}` | 词条正文提到的相关标签 |
| POST | `/api/v1/wiki/batch` | 一次取最多 50 个词条 |
| POST | `/api/v1/prompt/analyze` | 逐 tag 分析提示词：规范名、wiki 摘要、别名、未知 tag 建议 |
| POST | `/api/v1/prompt/check` | 轻量校验 tag 是否存在 |
| POST | `/api/v1/prompt/context` | 生成可直接塞进 LLM 的 wiki 上下文 |

```bash
curl "http://127.0.0.1:8765/api/v1/wiki/1girl"

curl -X POST http://127.0.0.1:8765/api/v1/prompt/context \
  -H "Content-Type: application/json" \
  -d '{"text":"1girl, twintails, blue_eyes","max_chars":2000}'
```

所有端点无鉴权、仅监听 `127.0.0.1`、开放 CORS。

> API 依赖 `site/data/wiki.db`，请使用 **full 数据包**（或自行 `python tools/build.py`）；
> core 包只有静态浏览所需的索引和正文分片。

## 配套 Skill（给 Agent 用）

`skill/SKILL.md` 是一个可复用的 Agent Skill（本机 DSH 中已注册为 `danbooru-wiki-prompt`），
教 agent 用本 Wiki 完成：**查询标签、扩写、优化改写、按要求扩写、自由发挥写提示词**。

配套零依赖 CLI（只用标准库）：

```powershell
$PY = ".venv\Scripts\python.exe"
& $PY tools\wiki_client.py health
& $PY tools\wiki_client.py analyze "1girl, solo, twin_tail" --related
& $PY tools\wiki_client.py context "1girl, twintails" --max 2000
& $PY tools\wiki_client.py check "1girl, blie_eyes"
```

核心流程：`analyze` 找规范名 → `resolve` 补全未知/拼写 → `wiki` 读依据 →
`context` 组装 LLM 上下文 → `check` 终检。

## 目录结构

```
danbooru-wiki-offline/
├─ 启动离线Wiki.bat      # Windows 一键启动（GBK 编码）
├─ serve.py              # 静态站点 + 搜索 API，仅绑定 127.0.0.1
├─ tools/
│  ├─ download_dataset.py    # 从 HuggingFace 下载快照
│  ├─ fetch_incremental.py   # 从 Danbooru API 增量抓取
│  ├─ build.py               # 生成分片 + 索引 + FTS5 数据库
│  └─ wiki_client.py         # 查询 API 的命令行客户端
├─ skill/SKILL.md            # 配套 Agent Skill（提示词查询/扩写/改写）
├─ site/
│  ├─ index.html
│  ├─ api.html           # HTTP API 文档
│  ├─ assets/{app.js,style.css}
│  └─ data/              # 构建产物，不入库（.gitignore）
└─ docs/                 # 截图
```

## 数据来源与许可

- 词条内容来自 [Danbooru](https://danbooru.donmai.us/) wiki，由社区以
  [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) 发布，版权归原作者所有。
- 基础快照：[`patvessel/danbooru-wiki-2606`](https://huggingface.co/datasets/patvessel/danbooru-wiki-2606)（2026-06-01）。
- 增量：Danbooru 官方 `wiki_pages.json` API（`search[updated_at]=>2026-06-01`）。
- 标签分类 / 帖子数：[`hlibr/danbooru-tag-metadata-snapshot`](https://huggingface.co/datasets/hlibr/danbooru-tag-metadata-snapshot)
  （2026-04-08，171 万 tag，含 `category` / `post_count`）。
- 本项目**代码**以 MIT 许可发布；**数据**不包含在本仓库的 Git 历史中，
  通过 Release 数据包或自行构建获得，使用时请遵守 CC BY-SA 4.0 与 Danbooru 的站点政策。

> 内容提示：Wiki 正文是社区原文，包含成人向标签的解释性描述，请酌情使用。

## 说明

- `启动离线Wiki.bat` 以 **GBK/ANSI** 编码保存（cmd 默认按 936 代码页解析）。
  如果要编辑它，请保持 ANSI/GBK 另存；存成 UTF-8（无 BOM）会让 cmd 把中文拆成乱码命令。
- 搜索服务只监听 `127.0.0.1`，不对局域网开放。
- 重新构建后浏览器若显示旧数据，强制刷新一次即可（接口已带 `no-cache`）。
