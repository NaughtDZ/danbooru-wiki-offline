# 数据更新指南（wiki.db / embeddings / roles.db）

## 0. 三份数据的依赖关系

```
wiki.db         词条本体（pages / pages_fts / titles / alias_map）
embeddings.npy  词条向量（依赖 wiki.db 的文本）
roles.db        角色 × 属性共现（依赖 metadata parquet + wiki.db 的 tag→id 映射）
```

- 更新 wiki 之后，向量的文本会变化 → 需要增量/全量重嵌。
- roles.db 的**共现数字来自 metadata 快照**，wiki 更新不会改变它们，只会让 `tag→wiki_id` 映射过时。
- 向量更新与 roles.db **互不影响**。

## 1. 更新 wiki 基础数据

```powershell
$PY = "H:\doc_research_h\danbooru_wiki\.venv\Scripts\python.exe"

# 1) 抓 Danbooru wiki 增量（默认 since = wiki.db 的 max(updated_at)）
& $PY tools\fetch_incremental.py
# 或指定起始日期
& $PY tools\fetch_incremental.py --since 2026-12-09

# 2) 重建 wiki.db + 前端数据 + FTS
& $PY tools\build.py
```

- `fetch_incremental.py` 走 `DB_PROXY`（默认 `http://127.0.0.1:2333`），结果缓存在 `_tmp/inc/`，重复跑会复用。
- `build.py` 会重建约 350 MB 的 `wiki.db`，中途别停；完成后再 `Ctrl+F5`。

## 2. 增量向量（embeddings）

wiki 更新后：

1. 打开 `/embed.html`
2. 「扫描差异」→ 看 `新增 / 更新 / 复用 / 移除`
3. 「增量构建」→ 只重嵌变化词条

改 `max_chars` 或 embedding 模型时：直接「全量重建」（扫描会提示 `requires_full`）。

## 3. 更新 roles.db

### 3.1 只更新了 wiki 词条（没有新的 Danbooru 帖）

```powershell
& $PY tools\refresh_roles_wiki.py
```

- 只刷新 `role.wiki_id`、`attr.wiki_id`、`attr.in_wiki`
- 秒级完成，不动共现数据
- 适用：wiki 增量只改了词条正文/新增词条，metadata 快照没变

### 3.2 想纳入新的 Danbooru 帖（metadata 有新版本）

```powershell
& $PY tools\build_roles.py --full --buckets 32
```

- 约 20 分钟（HTTP Range 只读需要的列 + 两遍扫描 + 32 桶合并）
- 会原子替换 `site/data/roles.db`，建议先复制旧文件到 `_tmp/backup/`
- 参数：`min_role_posts=3`、`min_cooc_posts=5`、`ratio_floor=0.02`、`strict=solo`

### 3.3 注意

- 服务不需要重启：`roles.db` 每次请求新建连接；文件被原子替换后下一次查询就用新库。
- 如果 `roles.db` 被删/损坏，新端点返回 `{"ok": false, "error": "roles.db not built"}`，旧端点不受影响。

## 4. roles.db 分发（GitHub Release）

- Release：`roles-db-v1`，资产 `roles-db-v1.db.gz`（204 MB，解压后 542 MB）
- 下载后：

```powershell
gunzip roles-db-v1.db.gz
Copy-Item roles-db-v1.db site\data\roles.db -Force
```

- 校验：`Get-FileHash site\data\roles.db -Algorithm SHA256`

## 5. 回滚

- 代码：`git reset --hard p1-roles-full`（或 `p0-roles-smoke`）
- 数据：`_tmp/backup/` 下的 P0 / min30 / min3 三份 `roles.db`
- `wiki.db` 全程只读，未参与 roles 构建
