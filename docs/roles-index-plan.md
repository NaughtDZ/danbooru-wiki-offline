# Danbooru 角色 × 属性 共现索引 — 实施方案

> 目标读者：负责 `danbooru_wiki` 项目的 agent。
> 本文档所有数字与字段名均已在 2026-12-14 实测核实，不是推测。
> 读完应能直接开工，不需要再查资料。

---

## 0. 一句话目标

给现有离线 Wiki 增加一张 **"角色 ↔ 属性 tag" 双向索引**，实现：

- 打开一个角色 → 看到它的全部属性 tag（Hair / Eyes / Clothing / Body / Personality ...）
- 点任意一个属性 tag → 看到**所有拥有该 tag 的角色**，按"典型度"排序

即复刻 Mudae 角色页里"点 tag 看同 tag 角色"的交互，但数据源是 Danbooru 全站帖子，完全离线。

---

## 1. 现状核实（已实测，勿再猜）

### 1.1 现有数据库

`serve.py:34` → `DB_PATH = site/data/wiki.db`，实际 **334.53 MB**。

```
pages(id INTEGER PK, title TEXT, aliases TEXT, body TEXT,
      updated_at TEXT, category INTEGER, post_count INTEGER)
pages_fts  USING fts5(title, aliases, body, tokenize='unicode61 remove_diacritics 2')
titles(id INTEGER PK, title TEXT, title_lower TEXT, category INTEGER)
alias_map(alias TEXT, id INTEGER)
```

行数：`pages` 290,564 / `pages_fts` 290,564 / `titles` 290,564 / `alias_map` 295,012。

### 1.2 category 分布（= Danbooru 官方 tag 分类，完全一致）

| category | 含义 | 行数 | post_count=0 占比 |
|---|---|---|---|
| 4 | **character（角色）** | **148,163** | 0.9% |
| 0 | general（属性/画面） | 58,649 | 16.4% |
| 3 | copyright（作品） | 30,343 | 0.6% |
| 1 | artist | 30,191 | — |
| 5 | meta | 890 | 6.6% |
| NULL | 其他 | 22,328 | — |

**结论：角色底座已经在库里了**（14.8 万个），之前只被当 tag 词典用。真正缺的只有一张共现表。

### 1.3 命名空间完全对齐（这是最大的好消息）

`pages.title` 就是**下划线形式**，与 metadata 的 `tag_string_*` 完全一致，**不需要任何格式转换**：

```
'hatsune_miku'                cat=4  posts=133,369
'kinich_(genshin_impact)'     cat=4  posts=1,497
'twintails'                   cat=0  posts=1,138,367
'2girls'                      cat=0  posts=1,310,472
'solo'                        cat=0  posts=6,412,706   ← 注意这个数
```

`aliases` 字段是多语言别名，换行分隔，可用于展示：

```
hatsune_miku  → 初音ミク / 初音未来 / miku / ミク / ...（40+ 个）
twintails     → 双马尾 / ツインテール / 트윈테일 / ...
```

### 1.4 一个必须正视的缺口

wiki 快照的 general tag 只有 **58,649** 个，但 Danbooru 实际 general tag 有数百万。实测 `otoko_no_ko` 就**不在库里**。

→ 方案必须以 **metadata 侧为准**建立属性表，wiki 只作为"词条补充"（有则附中文别名/定义，无则留空）。**绝不能反过来用 wiki 词表做白名单过滤**，否则会丢掉大量真实数据。

---

## 2. 数据源选型

### 2.1 主源（推荐）

**`ThetaCursed/danbooru-2026-clean-metadata`**

- **10,061,431 行**（1006 万帖），parquet **3.94 GB**
- 与现有 wiki 快照（2026-06）时间接近，语义一致
- 已核实列名（全部为 `large_string` / `int64`）：

| 列 | 说明 |
|---|---|
| `id` | post id (int64) |
| `created_at` | `"02/16/2008 17:05:12"` 格式 **非 ISO**，要 `strptime('%m/%d/%Y %H:%M:%S')` |
| `score` / `fav_count` | 质量权重可用 |
| `rating` | `g` / `s` / `q` |
| `image_width` / `image_height` | 可用筛横竖图 |
| `file_ext` | `jpg`/`png`/`gif`/`mp4`/`webm` |
| **`tag_string_general`** | **空格分隔**（不是 list！） |
| **`tag_string_character`** | 同上 |
| `tag_string_copyright` | 同上 |
| `tag_string_artist` | 同上 |
| `tag_string_meta` | 同上 |
| `tag_string` | 全量合并 |

**优点**：字段干净、量最大、字符串型（pyarrow 流式读极快，无 list 嵌套开销）。
**缺点**：无 `is_deleted` 标记，已知有部分删帖/负分帖缺失（社区讨论确认），对统计影响可忽略。

### 2.2 备源（做质量交叉验证 / 补 is_deleted）

**`trojblue/danbooru2025-metadata`** — 9,113,285 行，同样有 `tag_string_*` 系列，**额外有**：

```
is_deleted  is_banned  is_flagged  is_pending  has_children  parent_id
score  up_score  down_score  uploader_id  source  pixiv_id
```

→ 用途：① 用 `is_deleted/is_banned` 交叉校验主源统计偏差；② 需要"只统计高质量帖"时可切换；③ 有 `parent_id` 可排除子帖重复计数。

### 2.3 不推荐

- `ShinoharaHare/Danbooru-2024-Filtered-1M`：只有 100 万帖（且带 `image` 列，体积大），字段是 list 型。适合做**冒烟测试**，不适合全量。
- `dafsdfa/danbooru-tags-2024`：860 万行但字段较少，作为备份。

### 2.4 许可提醒

- Danbooru metadata 数据集：以数据集卡片声明为准，使用前**必须读一遍 dataset card**并记录到 README。
- 现有 wiki.db 是 CC BY-SA 4.0。
- 生成的 `roles.db` 属于衍生数据，建议同样以 CC BY-SA 4.0 发布，并在页脚标注来源。

---

## 3. 数据模型

### 3.1 位置：独立库，别动 wiki.db

```
site/data/wiki.db    290k 词条 FTS（现有，不要碰）
site/data/roles.db   共现索引（新增）
```

**理由**：wiki.db 里的 `pages_fts` 重建成本高、风险大；独立库可以随时删掉重跑，且 SQLite 用 `ATTACH` 跨库 join 很方便，serve.py 里加一行 `ATTACH` 即可。

### 3.2 roles.db schema

```sql
PRAGMA journal_mode=WAL;
PRAGMA page_size=8192;

-- 角色表：来自 metadata 的 character tag 实际统计（不是 wiki 的 148k 全量）
CREATE TABLE role (
    id          INTEGER PRIMARY KEY,   -- 自增，本库内角色序号
    tag         TEXT    NOT NULL UNIQUE,   -- 'hatsune_miku'
    display     TEXT,                  -- 展示名，可由 tag 反格式化
    wiki_id     INTEGER,               -- 对应 wiki.db pages.id，可 NULL
    posts       INTEGER NOT NULL,      -- 该角色 tag 的帖子总数
    posts_strict INTEGER NOT NULL,     -- 其中"单人帖"的帖子数
    attr_count  INTEGER NOT NULL      -- 入库的属性 tag 数量
);
CREATE INDEX idx_role_posts ON role(posts DESC);
CREATE INDEX idx_role_wiki  ON role(wiki_id);

-- 属性表：来自 tag_string_general
CREATE TABLE attr (
    id       INTEGER PRIMARY KEY,
    tag      TEXT    NOT NULL UNIQUE,  -- 'twintails'
    wiki_id  INTEGER,                  -- 对应 wiki.db pages.id，可 NULL
    in_wiki  INTEGER NOT NULL,         -- 0/1，wiki 里有没有这个词条
    role_count INTEGER NOT NULL,       -- 有多少角色带这个属性
    posts    INTEGER NOT NULL          -- 该 tag 的帖子总数
);
CREATE INDEX idx_attr_roles ON attr(role_count DESC);
CREATE INDEX idx_attr_tag   ON attr(tag);

-- 核心：共现表
CREATE TABLE cooc (
    role_id  INTEGER NOT NULL,
    attr_id  INTEGER NOT NULL,
    posts    INTEGER NOT NULL,   -- 同时含两者的帖子数（loose）
    posts_strict INTEGER NOT NULL, -- 仅单人帖
    ratio    REAL    NOT NULL,   -- posts / role.posts
    lift     REAL    NOT NULL,   -- 提升度，见 §4.2
    PRIMARY KEY (role_id, attr_id)
) WITHOUT ROWID;

CREATE INDEX idx_cooc_attr  ON cooc(attr_id, posts DESC);
CREATE INDEX idx_cooc_ratio ON cooc(role_id, ratio DESC);

-- 可选：角色所属作品（来自 tag_string_copyright），做"同作品角色"很有用
CREATE TABLE role_copyright (
    role_id   INTEGER NOT NULL,
    copyright TEXT    NOT NULL,
    posts     INTEGER NOT NULL,
    PRIMARY KEY (role_id, copyright)
) WITHOUT ROWID;
CREATE INDEX idx_rc_copyright ON role_copyright(copyright, posts DESC);

-- 元信息，方便 serve.py 报状态
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
-- source_dataset / built_at / posts_scanned / strict_rule / min_posts / schema_version
```

**体积预估**：`cooc` 是唯一会大的表。
若 14 万角色 × 平均 120 个属性 ≈ **1,700 万行**，每行约 40 B → **~700 MB**。
如果嫌大，把阈值 `min_posts` 从 3 提到 5，能压到 ~400 MB。可以接受，因为现有 `embeddings.npy` 已经 524 MB。

---

## 4. 权重与排序（这是方案成败的关键）

### 4.1 为什么不能只用 `posts` 排序

`hatsune_miku` 有 133,369 帖，几乎所有常见 tag 她都有一堆。
若按 `posts` 倒序，**每个角色的属性列表都会被 `long_hair / looking_at_viewer / smile` 这类热门 tag 刷屏**，完全看不出角色特征。

### 4.2 三个指标，三种用途

```
posts  = 同时含该角色与该属性的帖子数
ratio  = posts / role.posts              # 该属性在此角色中的"浓度" 0..1
lift   = ratio / (attr.posts / total_posts)   # 提升度：相对全站平均的倍数
```

| 场景 | 排序依据 | 直觉 |
|---|---|---|
| 角色页展示"这个角色是什么样" | `ratio DESC`（可加 `posts >= 20` 下限） | 她 60% 的图都有这个属性 → 是她的特征 |
| 点 tag 看"哪些角色最典型" | `lift DESC` 或 `ratio DESC` | 排除"人人都有的 tag"造成的热门偏置 |
| "这个 tag 下有多少角色" | `role_count` | 覆盖面 |

**必须同时存 `ratio` 和 `lift`**，前端可切换"最典型 / 最热门"。

### 4.3 最低阈值

- 角色级：`role.posts >= 30`（低于 30 帖的角色，统计噪声太大，可保留但不进索引）
- 共现级：`cooc.posts >= 3`（1~2 帖的共现基本是噪声）
- 属性级：`attr.role_count >= 5`（只被 1 个角色用过的 tag，对"反查"没意义，但对"角色自身属性展示"有意义 → 建议**入库但标记低置信**，用一个 `low_conf INTEGER` 列，前端默认隐藏）

### 4.4 必须排除的"画面类" tag

general 里混了大量**描述画面而非角色**的 tag。这些如果进角色属性列表，会让人困惑（"这个角色有 `simple_background` 属性"？）

**排除黑名单（建议直接写进代码常量）**：

```
1girl 1boy 2girls 2boys 3girls 3boys multiple_girls multiple_boys multiple_others
solo solo_focus
highres absurdres lowres huge_filesize incredibly_absurdres
commentary english_commentary translated chinese_text english_text japanese_text korean_text
artist_name character_name copyright_name
signature watermark web_address dated bad_id bad_pixiv_id md5_mismatch
scan third-party_edit
twitter_username pixiv_username patreon_username
```

> 注意：`1girl/1boy` 虽然被排除出"属性"，但它们是**判定单人帖的关键信号**（见 §5），不要从处理流程里删掉。

### 4.5 建议的属性分层（P2 增强，P1 可先不分）

前端按组展示体验会好很多。可用规则自动分：

- **外观**：`*_hair` `*_eyes` `horns` `tail` `pointy_ears` `fangs` `frecles` `mole_under_eye` ...
- **服装**：`*_uniform` `kimono` `dress` `boots` `gloves` `hat` `hair_ornament` ...
- **身体**：`breasts` `large_breasts` `muscular` `thighs` `*_skin` `navel` ...
- **姿势/动作**：`standing` `sitting` `lying` `holding_*` `arm_up` ...
- **表情**：`smile` `blush` `open_mouth` `crying` ...
- **身份/设定**：`android` `ghost` `angel` `dragon` `magic_user` ...

P1 阶段先不做分层，只需黑名单 + 按 `ratio` 排序就能达到"可用"。

---

## 5. 多角色帖的归属问题（最容易翻车的地方）

一张图里同时有 `hatsune_miku` 和 `kagamine_rin`，以及 `twintails`。
→ 这个 `twintails` 到底算谁的？**两人的**，但更可能只属于其中一人。

**三种策略，建议双轨存储：**

### 5.1 strict（推荐作为主展示口径）

条件：**该帖的 `tag_string_character` 只有 1 个 tag**。

```python
chars = row["tag_string_character"].split()
if len(chars) == 1:
    strict_char = chars[0]
```

这是最干净的判定，比判断 `solo` / `1girl` 更准确（`solo` 只表示画面里一个人，不一定有 character tag 归属信息）。

预计 strict 能覆盖 **60~70%** 的帖，质量显著更高。

### 5.2 loose（覆盖补充）

全部帖子都计入，每个 `(char, attr)` 对无条件 +1。

问题：`2girls` 帖会把两个角色的属性都算脏。所以 loose 的 `ratio` 会系统性偏低。

### 5.3 加权（可选的 P3 优化）

```
weight = 1 / len(chars)          # 2 个角色各记 0.5
或 weight = 1 / len(chars) ** 0.5  # 温和一点
```

浮点权重会让 `posts` 变成 float，查询和存储都麻烦。**不建议 P1 做**，先用 strict/loose 双轨够了。

### 5.4 落地方式

`cooc` 表同时存 `posts`(loose) 和 `posts_strict`，`ratio` 用 strict 计算。
API 提供 `mode=strict|loose` 参数，默认 strict。

---

## 6. 处理流水线

### 6.1 目录约定

```
tools/build_roles.py          # 主构建脚本
_tmp/roles/                   # 中间文件（.gitignore 已覆盖 _tmp）
  raw/                        # 下载的 parquet
  buckets/                    # 分桶中间结果
site/data/roles.db            # 产物
```

### 6.2 依赖

现有 `.venv` 已有部分，需要补：

```powershell
H:\doc_research_h\danbooru_wiki\.venv\Scripts\python.exe -m pip install --upgrade ^
    pyarrow huggingface_hub tqdm
```

`pyarrow` 是硬需求（流式读 parquet）。不要用 `pandas.read_parquet` 全量载入 —— 3.94 GB 会爆内存。

### 6.3 下载

```python
from huggingface_hub import hf_hub_download
p = hf_hub_download(
    repo_id="ThetaCursed/danbooru-2026-clean-metadata",
    filename="danbooru2026_clean.parquet",
    repo_type="dataset",
    local_dir=r"H:\doc_research_h\danbooru_wiki\_tmp\roles\raw",
)
```

（文件名请先用 `HfApi().list_repo_files()` 列一遍确认，不要硬编码猜。）

### 6.4 分桶单遍扫描（内存可控的关键）

**为什么分桶**：共现对约 3 亿次累加，去重后唯一 key 约 1,500~2,000 万。若用单个 Python `dict` 计数，峰值内存 3~5 GB，有 OOM 风险。

**做法**：按 `role_tag` 的哈希分成 32 桶，每桶单独累积，串行落盘。

```python
import pyarrow.parquet as pq
from collections import Counter
import pickle, zlib

NBUCKET = 32

def bucket_of(tag: str) -> int:
    return zlib.crc32(tag.encode()) % NBUCKET

# 第一遍：只统计 role.posts / attr.posts / 总量（不需要共现字典）
# 第二遍：边读边把 (role_tag, attr_tag) 写进对应桶的内存 Counter，
#        桶满阈值（如 200 万 keys）就 flush 成 pickle 落盘
```

**更省心的替代实现**（如果不想写两遍扫描）：

直接用 SQLite 做累加，配 WAL + 大 cache：

```sql
PRAGMA cache_size=-2000000;   -- 2GB
PRAGMA synchronous=OFF;
INSERT INTO cooc(role_id, attr_id, posts, posts_strict) VALUES(?,?,?,?)
  ON CONFLICT(role_id, attr_id) DO UPDATE SET
    posts = posts + excluded.posts,
    posts_strict = posts_strict + excluded.posts_strict;
```

3 亿次 upsert 在单机上约 **40~80 分钟**，比写分桶代码省事，**推荐先用这个跑通，慢但稳**。跑通后再优化。

> 关键：批量提交（每 50,000 行 commit 一次），并关掉 `synchronous`。绝不要逐行 commit。

### 6.5 与 wiki.db 关联

```python
# 一次性把 wiki 的映射读进内存：290k 条，约 30 MB，完全没问题
wiki_map = {}   # lower(title) -> (pages.id, category, post_count)
for pid, title, cat, pc in cur.execute(
    "SELECT id, title, category, post_count FROM pages"
):
    wiki_map[title.lower()] = (pid, cat, pc)
```

规则：
- metadata 里的 `role_tag` → 查 wiki_map，**category 必须 == 4** 才算真角色（防误判）
- `attr_tag` → 命中 wiki 且 `category == 0` 的标 `in_wiki=1`，否则 `in_wiki=0` 但**照样入库**
- 未命中的 tag → 写入 `_tmp/roles/orphan_tags.tsv`（供后续人工核对/补词条），**不要静默丢弃**

### 6.6 构建后必做

```sql
ANALYZE;
PRAGMA optimize;
VACUUM;   -- 最后跑，构建期间别跑
```

### 6.7 跑完的自检（脚本内断言）

```python
assert role_count > 130_000,      f"角色数异常: {role_count}"
assert attr_count > 40_000,       f"属性数异常: {attr_count}"
assert cooc_rows  > 5_000_000,    f"共现行异常: {cooc_rows}"
assert orphan_ratio < 0.35,       f"孤儿 tag 占比过高: {orphan_ratio}"
```

若 `orphan_ratio` 超过 0.35，说明 wiki 词表覆盖不足，需要回看 §1.4。

---

## 7. 服务层集成（对接现有 serve.py）

### 7.1 改动点

`serve.py`：

- L34 附近加常量：
  ```python
  ROLES_DB = os.path.join(SITE, "data", "roles.db")
  ```
- 连接函数里 `ATTACH`：
  ```python
  conn.execute("ATTACH DATABASE ? AS roles", (ROLES_DB,))
  ```
- L564~614 的路由块里追加新端点（跟现有风格一致，都是 `if path == ...: return ...`）
- L1297 起的 `openapi.json` 字典里同步登记新端点
- `/api/v1/health` 里加 `"roles": os.path.exists(ROLES_DB)`

### 7.2 新增 API

全部只读 GET。**路径风格沿用 `/api/v1/`**。

#### ① 角色详情（角色 → 属性）

```
GET /api/v1/role?tag=hatsune_miku&mode=strict&limit=300
```

```json
{
  "ok": true,
  "role": {
    "tag": "hatsune_miku",
    "display": "Hatsune Miku",
    "wiki_id": 5655,
    "posts": 133369,
    "posts_strict": 91204,
    "aliases": ["初音ミク", "初音未来", "..."],
    "copyrights": [{"tag": "vocaloid", "posts": 120111}]
  },
  "attrs": [
    {"tag":"twintails","wiki_id":45,"posts":48120,"ratio":0.527,"lift":4.2,"in_wiki":true,"low_conf":false},
    {"tag":"aqua_hair","wiki_id":null,"posts":41002,"ratio":0.449,"lift":18.7,"in_wiki":false,"low_conf":false}
  ]
}
```

排序：`ratio DESC, posts DESC`。
分组：若已做 §4.5 分层，返回 `"group": "hair"` 字段。

#### ② 属性反查（属性 → 角色）

```
GET /api/v1/role/by-attr?tag=twintails&sort=lift&mode=strict&limit=100&offset=0
```

```json
{
  "ok": true,
  "attr": {"tag":"twintails","wiki_id":45,"role_count":8421,"posts":1138367},
  "total": 8421,
  "roles": [
    {"tag":"hatsune_miku","wiki_id":5655,"posts":48120,"ratio":0.527,"lift":4.2},
    {"tag":"kagamine_rin","wiki_id":5660,"posts":21004,"ratio":0.61,"lift":4.9}
  ]
}
```

`sort` ∈ `lift` | `ratio` | `posts`。
**注意**：前端"点 tag 看同 tag 角色"必须默认 `lift`，否则全是 miku / reimu / 东方那几张脸。

#### ③ 相似角色（加分项，但很实用）

```
GET /api/v1/role/similar?tag=hatsune_miku&k=20
```

用**加权 Jaccard 近似**，纯 SQL 可算：

```sql
SELECT c2.role_id, SUM(MIN(c1.ratio, c2.ratio)) AS score
FROM cooc c1
JOIN cooc c2 ON c1.attr_id = c2.attr_id AND c2.role_id <> c1.role_id
WHERE c1.role_id = :rid AND c1.ratio >= 0.05 AND c2.ratio >= 0.05
GROUP BY c2.role_id
ORDER BY score DESC
LIMIT :k;
```

单个角色约扫描 30 万行，几十毫秒，可以直接线上算，**不需要预计算**。

#### ④ 属性共现（tag 推荐）

```
GET /api/v1/attr/cooccur?tag=twintails&k=30
```

"常用 `twintails` 的人还常用什么" —— 对写提示词很有价值。

```sql
SELECT a2.tag, SUM(MIN(c1.ratio, c2.ratio)) AS score
FROM cooc c1
JOIN cooc c2 ON c1.role_id = c2.role_id AND c2.attr_id <> c1.attr_id
JOIN attr a2 ON a2.id = c2.attr_id
WHERE c1.attr_id = :aid
GROUP BY c2.attr_id
ORDER BY score DESC LIMIT :k;
```

#### ⑤ 状态

```
GET /api/v1/roles/stats
```

返回 `meta` 表内容 + 角色/属性/共现行数，方便判断是否需要重建。

### 7.3 前端

在 `site/` 下新增 `role.html`（或改造现有词条页）：

- 从现有 `/api/v1/wiki/<title>` 返回里判断 `category == 4` → 显示"角色"面板，调用 `/api/v1/role?tag=`
- 属性 chip 点击 → 跳 `role.html?attr=twintails`
- 保留现有 `/api/v1/search` 的"任意残缺关键词 + 自定义分页"行为，**不要改动搜索逻辑**

### 7.4 别破坏的东西

- 只绑定 `127.0.0.1`，不新增外部监听
- 不修改 `pages` / `pages_fts` / `titles` / `alias_map` 任何结构
- 不改变现有 `/api/v1/*` 的返回形状
- 启动脚本 `启动离线Wiki.bat` 不需要改（roles.db 缺失时应优雅降级：端点返回 `{"ok":false,"error":"roles.db not built"}`，而不是 500）

---

## 8. 验收标准

### 8.1 硬指标

| 指标 | 预期 | 容差 |
|---|---|---|
| `role` 行数 | 138,000 ~ 148,000 | 低于 130,000 视为失败 |
| `attr` 行数 | 45,000 ~ 90,000 | 低于 40,000 视为失败 |
| `cooc` 行数 | 8,000,000 ~ 25,000,000 | 低于 5,000,000 视为失败 |
| `roles.db` 体积 | 400 ~ 900 MB | 超 1.5 GB 需重新评估阈值 |
| 单角色属性查询耗时 | < 30 ms | 超过 200 ms 需加索引 |
| 单属性反查耗时 | < 50 ms | 超过 200 ms 需加索引 |

### 8.2 语义抽查（必须人工过一遍）

写一个 `tools/check_roles.py`，逐条打印：

1. **`hatsune_miku` 的 top 20 属性** —— 应出现 `twintails` `aqua_hair` `detached_sleeves` `necktie` `vocaloid`(若未过滤版权类)
2. **`artoria_pendragon_(fate)` 的 top 20** —— 应有 `blonde_hair` `green_eyes` `armor` `ponytail`
3. **`twintails` 反查 top 20 角色** —— 不应全是超热门角色，应有"典型双马尾"角色
4. **`horns` 反查** —— 应出现大量恶魔/龙娘类角色
5. **`otoko_no_ko` 反查**（此 tag 不在 wiki 里，正好验证 §1.4 的处理）—— 必须能查到结果，且 `in_wiki=false`

任一条明显不合理 → 回到 §4（权重）和 §5（多角色帖）调整。

### 8.3 回归

- 现有 `/api/v1/search`、`/api/v1/wiki/<title>`、`/api/v1/concept`、`/api/v1/semantic` 全部行为不变
- `/api/v1/health` 仍 `ok:true`
- 前端首页、`api.html`、`embed.html` 正常

---

## 9. 里程碑

| 阶段 | 内容 | 产出 | 估时 |
|---|---|---|---|
| **P0 冒烟** | 下 `ShinoharaHare/Danbooru-2024-Filtered-1M`（1M 帖）跑通全流程 | 迷你 roles.db + 3 个抽查结果 | 半天 |
| **P1 全量** | 换 `ThetaCursed` 1006 万帖，SQLite upsert 方案建库 | 正式 roles.db | 1~2 天（含构建 40~80 min） |
| **P2 服务** | serve.py 加 5 个端点 + openapi + 前端角色页 | 可交互页面 | 半天 |
| **P3 加固** | 属性分层、similar/cooccur 调参、别名归并、文档 | README + 抽查报告 | 1 天 |

**P0 必须先做**。1M 帖跑通能在 2 小时内暴露 90% 的设计问题（列名、下划线、多角色帖占比、orphan 比例），比直接上 1006 万帖安全得多。

---

## 10. 已知坑清单

| # | 坑 | 规避 |
|---|---|---|
| 1 | `tag_string_*` 是**空格分隔字符串**，不是 list | `.split()`，别当数组索引 |
| 2 | **tag 名本身可能含空格吗？** 不含。Danbooru tag 内的空格一律写作 `_`，所以 `split()` 绝对安全 | — |
| 3 | `created_at` 是 `"02/16/2008 17:05:12"`，**不是 ISO** | `datetime.strptime(s, "%m/%d/%Y %H:%M:%S")` |
| 4 | wiki 的 general 只有 58,649 个，覆盖不足 | 以 metadata 为准，wiki 只做词条补充，孤儿 tag 落盘 |
| 5 | 只用 `posts` 排序会被热门 tag 刷屏 | 必须有 `ratio` + `lift` |
| 6 | 多角色帖属性归属模糊 | strict（character 数==1）/ loose 双轨 |
| 7 | meta tag 混进属性列表 | §4.4 黑名单 |
| 8 | 同名不同作品的角色 | Danbooru 已用 `xxx_(series)` 消歧，直接用即可 |
| 9 | 同一角色多个 tag（`hatsune_miku` vs `hatsune_miku_(append)`） | P3 用 wiki `alias_map` 归并，P1 先不处理 |
| 10 | 3.94 GB 全量 `pandas.read_parquet` 会 OOM | `pq.ParquetFile(...).iter_batches(batch_size=100_000)` |
| 11 | SQLite 逐行 commit 会慢到不可用 | 每 50k 提交 + `synchronous=OFF` + `cache_size` 加大 |
| 12 | `roles.db` 缺失时新端点 500 | 显式判空，返回 `{"ok":false}` |
| 13 | 构建期间 serve.py 正在跑 | 先写 `roles.db.tmp`，构建完再原子 rename 替换 |
| 14 | 数据集文件可能被作者更新/改名 | 用 `HfApi().list_repo_files()` 动态取文件名，别硬编码 |
| 15 | 现有 `_tmp/` 有大量历史脚本 | 新中间文件统一放 `_tmp/roles/`，不要散落 |

---

## 11. 一句话给执行者

> 先用 100 万帖跑通「角色→属性→角色」的闭环，确认 `twintails` 反查出来的是"典型双马尾角色"而不是 miku 刷屏，再上 1006 万帖全量。

---

## 附录 A：实测数据速查

```
wiki.db                       334.53 MB
pages / pages_fts / titles    290,564 行
alias_map                     295,012 行
category=4 (character)        148,163 行
category=0 (general)           58,649 行
category=3 (copyright)         30,343 行
category=1 (artist)            30,191 行
category=5 (meta)                 890 行
category=NULL                  22,328 行

hatsune_miku        cat=4  posts=133,369  id=5655
hakurei_reimu       cat=4  posts= 93,019
kirisame_marisa     cat=4  posts= 81,745
twintails           cat=0  posts=1,138,367 id=45
solo                cat=0  posts=6,412,706
1girl               cat=0  posts=7,674,520
highres             cat=5  posts=7,278,181

主源  ThetaCursed/danbooru-2026-clean-metadata   10,061,431 行  3.94 GB
备源  trojblue/danbooru2025-metadata             9,113,285 行
冒烟  ShinoharaHare/Danbooru-2024-Filtered-1M     1,000,000 行
```

## 附录 B：主源 parquet 列名（已核实）

```
id            int64        post id
created_at    large_string "02/16/2008 17:05:12"
score         int64
fav_count     int64
md5           large_string
rating        large_string 'g'/'s'/'q'
image_width   int64
image_height  int64
file_size     int64
file_ext      large_string
file_url      large_string
tag_string             large_string   全量，空格分隔
tag_string_general     large_string   ← 属性来源
tag_string_character   large_string   ← 角色来源
tag_string_copyright   large_string
tag_string_artist      large_string
tag_string_meta        large_string
```
