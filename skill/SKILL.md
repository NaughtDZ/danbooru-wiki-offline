---
name: danbooru-wiki-prompt
description: "用本地离线 Danbooru Wiki（290k 词条）查询标签含义、别名、规范名，并据此写 / 扩写 / 改写 / 优化 / 自由发挥 AI 绘图提示词。当用户要求 Danbooru、NovelAI、SD 风格提示词，booru tag，查询 tag 含义，扩写或改写现有提示词，或“随便写一张图”时使用。Query the local Danbooru Wiki to write, expand, rewrite, optimize or freeform image-generation prompts."
---

# Danbooru Wiki 提示词助手

用本地离线 Danbooru Wiki（290,564 词条 / 295,012 别名）作为**事实依据**，完成提示词的查询、扩写、改写、优化和自由创作。核心原则：**每个 tag 都要有 wiki 依据，不编造标签**。

## 0. 先检查服务（每次任务开始）

```powershell
$WIKI = "H:\doc_research_h\danbooru_wiki"
$PY   = "$WIKI\.venv\Scripts\python.exe"
$CLI  = "$WIKI\tools\wiki_client.py"

& $PY $CLI health
```

- 返回 `{"ok": true, "count": 290564}` → 继续。
- 连接失败 → 提示用户启动：双击 `启动离线Wiki.bat`，或 `& $PY "$WIKI\serve.py"`。不要在没有 wiki 的情况下硬写。
- 也可直接调 API：`http://127.0.0.1:8765/api/v1/...`（文档 `/api.html`）。

## 1. 工具箱（CLI，优先用这个）

```powershell
& $PY $CLI wiki twintails                 # 词条摘要 + 别名 + 相关标签
& $PY $CLI wiki twintails --format text   # 全文纯文本
& $PY $CLI resolve 双马尾                  # 别名/拼写 -> 规范 tag
& $PY $CLI analyze "1girl, solo, twin_tail"   # 逐 tag 分析，未知给建议
& $PY $CLI analyze "..." --related        # 附带相关标签
& $PY $CLI check "1girl, blie_eyes"       # 轻量校验
& $PY $CLI context "1girl, twintails" --max 3000   # 生成 LLM 上下文
& $PY $CLI search "blue eyes" --limit 5   # 搜索
& $PY $CLI batch 1girl solo blue_eyes     # 批量查
& $PY $CLI concept "Fate/Apocrypha 少年 femboy 角色" --category character
& $PY $CLI semantic "Fate/Apocrypha 少年 femboy 角色" --limit 5
& $PY $CLI semantic "Fate/Apocrypha 少年 femboy 角色" --limit 5 --rerank
& $PY $CLI semantic "Fate/Apocrypha 少年 femboy 角色" --limit 5 --no-hybrid
```

`analyze` / `check` 支持 `(tag:1.2)`、`{tag}`、`[tag]`、`<lora:...>` 语法；`<...>` 会被标为 control，不查 wiki。

`analyze` / `check` / `resolve` 的结果还会带 **Danbooru 分类**（`category` / `category_id` / `is_quality` / `post_count`），见下一节。

## 2. 五类任务的标准流程

### A. 查询 / 解释标签
1. `resolve "<词>"`（中文、日文、别名都行）。
2. 命中 → 输出规范名、别名、wiki 摘要；需要细节再 `wiki <name> --format text`。
3. 未命中 → 用返回的 `suggestions` 给出候选，不要猜。

### A2. 概念检索（用户只给描述，不知道 tag 名）

例：「Fate/Apocrypha 里的少年 femboy 角色」→ 应找到 `astolfo_(fate)`。

1. 先 `concept "<用户原话>" --category character`（找角色时务必带 `--category character`）。
2. 如果 `/api/v1/embed/status` 显示 `has_index=true`，再试 `semantic "<原话>"` 拿语义候选：
   - 默认已带 **hybrid**（向量候选 + concept FTS 融合），返回里看 `hybrid.fts_hits`；
   - 只有配了外部 `/rerank` 端点时才加 `--rerank`（LM Studio 没有 rerank API，加了会回退）；
   - 想对比纯向量时加 `--no-hybrid`。
3. 两路结果互相核对：都出现的优先；只在一路出现的，`wiki <title>` 核对后再用。
4. 看 concept 返回的 `hard` / `soft` / `stages`：
   - `strict`：字面词和同义词都命中，最可信，直接用 top 结果；
   - `hard`：只命中字面词，较可信；
   - `soft`：只命中同义词，噪声大，**每个候选都要 `wiki` 核对**。
5. 对 top 3 候选 `wiki <title>` 看摘要，确认作品、属性、外观与用户描述一致。
6. 确认后 `check`，命中的 tag 才能写进最终提示词。
7. 返回空时：拆小概念（先 `search fate` 找作品，再在该作品角色里找），或让用户补作品名/外观词。

### B. 扩写（给一个短提示词，要求更丰富）
1. `analyze "<原串>" --related` 拿到每个 tag 的摘要和相关标签。
2. 从 wiki 摘要里提取**可视特征**：发型、眼睛、表情、服装、姿势、场景、道具、光照。
3. 按第 3 节的顺序补全维度，目标 30–80 个 tag（视模型）。
4. 所有新增 tag 必须 `check` 命中；未命中的换 `suggestions` 或删除。

### C. 优化 / 改写（保留原意，提升质量）
1. `analyze "<原串>"`：
   - `canonical != tag` → 换成规范名（如 `twin tail` → `twintails`）。
   - `found:false` → 换 `suggestions` 或删除。
2. 删除重复、近义重复（`long_hair` + `very_long_hair` 二选一）、互相冲突的 tag（第 4 节）。
3. 按分类整理：`meta` 里非质量标签删除；`artist` 移到末尾；有 `character` 就补 `copyright`；`quality` 置顶。
4. 按第 3 节重排顺序；给核心特征加权重 `(tag:1.1~1.3)`，不要超过 1.4。
5. 输出前 `check` 一遍，并说明改了什么（规范名 / 删除 / 补充 / 分类调整）。

### D. 按要求扩写（用户给主题、角色、场景、风格）
1. 从需求中抽**锚点**：角色/作品、服装、动作、场景、镜头、风格、画幅。
2. 每个锚点 `resolve` 成规范 tag；角色用 `character_(series)` 形式（如 `hatsune_miku`）。
3. 用 `wiki <角色>` 或 `wiki <服装>` 读摘要，提取该角色/服装的标志性特征，避免 OOC。
4. 按第 3 节补全其余维度；不确定的 tag 用 `search` 找近义。
5. 输出 2 个方案（保守 / 大胆）供用户选。

### E. 自由发挥（用户说“随便写/来一张/自由发挥”）
1. 定主题：`& $PY $CLI random` 抽 1–2 个词条找灵感，或按用户偏好（可爱、赛博、奇幻、日常）自定。
2. 组合：主体（1girl/1boy/2girls…）+ 外观 + 服装 + 动作 + 场景 + 构图 + 光照 + 风格。
3. 每个 tag `check`；给出 3 个不同方向的短方案（各 20–40 tag），让用户挑一个再扩写。

## 2.5 标签分类（重要）

wiki 已收录 Danbooru 官方 tag 分类，写提示词时按分类处理：

| category | 含义 | 提示词里的用法 |
|---|---|---|
| `general`（0） | 外观、服装、动作、场景、构图 | 主体内容，占大多数 |
| `artist`（1） | 画师 | 放末尾，或按模型语法写成 `by <artist>`；只留 1–2 个 |
| `copyright`（3） | 作品 / 系列 | 和角色成对出现（如 `hatsune_miku, vocaloid`） |
| `character`（4） | 角色 | 角色名 + 作品名；同名角色用 `character_(series)` 消歧 |
| `meta`（5） | 元数据、质量、评级 | 质量标签置顶；`commentary` / `translation_request` / `bad_id` 等**不要**放进生图提示词 |
| `quality`（金） | meta 中的质量子集（`is_quality=true`） | `highres` / `masterpiece` / `best_quality` 选 1–2 个放开头 |

规则：

- `category=meta` 且 `is_quality=false` 的 tag 默认**不写入**最终提示词。
- 有 `character` 时尽量补一个 `copyright` 作品 tag，避免模型混淆。
- `artist` 标签不要和通用风格标签（`watercolor_(medium)` 等）堆在一起，二选一。
- 质量标签不要超过 2–3 个，`absurdres` 和 `highres` 通常二选一。

## 3. 提示词结构（Danbooru tag 串的推荐顺序）

```
质量/评级  →  数量与构图  →  角色/作品  →  外观  →  服装/配饰  →  动作/表情  →  场景/背景  →  镜头/光照  →  风格
```

- 质量：`masterpiece, best_quality, highres`（按模型习惯，不要堆太多）。
- 数量：`1girl, solo` / `2girls` / `1boy`；`solo` 只允许单人。
- 角色：`hatsune_miku, vocaloid`（角色 + 作品）。
- 外观：`long_hair, twintails, blue_eyes, pale_skin, choker`。
- 服装：`serafuku, pleated_skirt, thighhighs, hair_ornament`。
- 动作：`standing, looking_at_viewer, hand_up, holding_sword`。
- 场景：`beach, ocean, sunset, city_lights, classroom`。
- 镜头/光照：`from_side, cowboy_shot, depth_of_field, backlighting`。
- 风格：`watercolor_(medium), monochrome, sketch` 或画师 tag（按模型语法）。

## 4. 质量规则（必须遵守）

- **不编造**：最终 tag 必须 `check` 命中；`concept` / `semantic` / `search` / `related` 返回的只是候选，
  必须再 `check` 或 `wiki` 核对；unknown 用 `suggestions` 替换。
- **不冲突**：`solo` 与 `2girls/1boy` 互斥；`nude` 与 `fully_clothed` 互斥；`day` 与 `night` 互斥；`looking_at_viewer` 与 `from_behind` 通常冲突。
- **不重复**：`long_hair` 与 `very_long_hair`、`blue_eyes` 与 `light_blue_eyes` 只留一个更精确的。
- **权重克制**：`(tag:1.2)` 只给 1–3 个核心特征；`(tag:1.4+)` 容易炸图。
- **角色一致性**：写角色时用 `wiki <角色>` 核对发色/瞳色/服装标志，不要凭印象。
- **顺序稳定**：同一类 tag 放一起，不要散落。
- **语言**：booru tag 用下划线英文；自然语言正文按用户语言（默认简体中文全角标点）。

## 5. 输出格式（按用户要的模型）

- **Danbooru / SD / NovelAI**：一行英文 tag 串（逗号分隔），按第 3 节顺序；需要时附“每个 tag 的中文解释”表。
- **自然语言模型（Krea / Qwen-Image 等）**：简体中文全角标点的画面描述，可分“主体 / 服装 / 动作 / 场景 / 光线 / 风格”几段；需要时附英文对照。
- **双语**：先给 tag 串，再给中文自然语言版本。
- 最后附：`wiki 依据`（用到的关键 tag 的规范名/摘要一句）和 `未采用`（被替换或删除的 tag 及原因）。

## 6. 两个完整示例

### 示例 1：扩写
用户：“把 `1girl, solo` 扩成夏日海边图”

```powershell
& $PY $CLI analyze "1girl, solo" --related
& $PY $CLI check "1girl, solo, long_hair, bikini, beach, ocean, sunset, smile, looking_at_viewer"
```

输出（节选）：
`1girl, solo, long_hair, blue_eyes, bikini, barefoot, beach, ocean, sunset, standing, smile, looking_at_viewer, wind_lift, backlighting, highres`
并说明：`bikini`/`beach` 的 wiki 摘要、`solo` 与人数约束。

### 示例 2：优化改写
用户：“优化 `1girl, long hair, blue eyes, sword, night`”

```powershell
& $PY $CLI analyze "1girl, long hair, blue eyes, sword, night"
& $PY $CLI check "1girl, solo, long_hair, blue_eyes, holding_sword, night, moon, depth_of_field"
```

输出：`1girl, solo, long_hair, blue_eyes, holding_sword, night, moon, depth_of_field, highres`
说明改动：`long hair`→`long_hair`、`blue eyes`→`blue_eyes`、`sword`→`holding_sword`（更符合画面语义）、补 `solo` 避免人数歧义、补 `moon`/`depth_of_field` 增强夜景。

## 7. 失败与降级

- 服务未启动：提示用户启动，不要凭记忆写 tag。
- `resolve` 未命中：用 `search` 找近义，仍无则告诉用户“wiki 里没有这个 tag”，不要硬造。
- wiki 摘要与用户描述冲突：以用户需求为准，但提示“wiki 里这个 tag 的定义是……，可能不是你要的”。
- 长任务：可以把 `context` 的输出直接作为 LLM 上下文，再让模型改写，最后 `check` 校验。

## 7.5 索引维护（改 embedding 配置后才需要）

- **改「摘要长度」或 embedding 模型后必须全量重建**：两者都会改变每条文本，
  `/api/v1/embed/scan` 会返回 `requires_full`（"摘要长度变化" / "模型不一致"），
  在 `/embed.html` 点「全量重建」。
- 只更新了 wiki 数据（词条增删改）时走增量：
  `POST /api/v1/embed/scan` 看 `new/changed/same/removed` → 点「增量构建」，只重嵌差异。
- 索引文件：`site/data/embeddings.npy`（向量）、`embeddings_ids.npy`（id）、
  `embeddings_hashes.npy`（文本指纹）、`embeddings_meta.json`；不要单独删其中一个。
- 重建后 `semantic` 的 `score` 不能和旧索引直接比较（文本/模型变了）。
