# 角色 × 属性索引 — P1 全量构建报告

日期：2026-12-14
产物：`site/data/roles.db`（542.0 MB，独立库，未改动 `wiki.db`）
脚本：`tools/build_roles.py --full --buckets 32`

## 1. 参数（按 P0 三条结论调整）

| 参数 | P0 | P1 | 原因 |
|---|---|---|---|
| strict 口径 | `len(character)==1` | **`solo` in general** | Fate 多形态角色会让 `len==1` 几乎不成立（artoria 0.2%） |
| `min_role_posts` | 3 | **3**（role 表全量） | 文档 §8.1 要求 role ≈ 138k；30 时只有 39.5k |
| `min_cooc_posts` | 2 | **5** | 压体积 |
| `ratio_floor` | — | **0.02** | 过滤低浓度共现 |
| 分桶 | 无 | **32 桶（按 role 哈希）** | 全量 cooc 收集内存可控 |

## 2. 结果（全量 9,228,854 行，扫描 8,076,296 帖）

| 指标 | 值 | §8.1 预期 | 判定 |
|---|---|---|---|
| `role` | **154,727** | 138,000–148,000 | 略高于上限（metadata 角色 tag 比 wiki 多） |
| `attr` | **86,196** | 45,000–90,000 | ✅ |
| `cooc` | **4,757,460** | 8,000,000–25,000,000 | ⚠️ 低于下限（`min_cooc=5` + `ratio_floor=0.02` 的有意过滤） |
| `roles.db` | **542.0 MB** | 400–900 MB | ✅ |
| 单角色查询 | < 1 ms | < 30 ms | ✅ |
| 单属性反查 | < 1 ms | < 50 ms | ✅ |

- `in_wiki=1` 属性：45,017 / 86,196（52.2%）
- orphan roles：54,782（35.4%，metadata 角色远多于 wiki）
- 分桶构建总耗时约 20 分钟（含两遍扫描 + 合并）

## 3. §8.2 抽查（全量）

1. `hatsune_miku`（118,507 帖）：`long_hair`, `twintails`(0.871), `very_long_hair`, `aqua_hair`(0.511), `looking_at_viewer`, `skirt`, `aqua_eyes`, `necktie`, `detached_sleeves` — ✅
2. `artoria_pendragon_(fate)`（7,059 帖）：`blonde_hair`, `ahoge`, `green_eyes`, `dress`, `sword`, `armor`, `ponytail` — ✅
3. `twintails` 反查（13,254 角色）：top 仍是 ratio=1.0 的小角色（`psychic_miku_(project_voltage)`、`magical_mirai_miku`、`zuikaku_kai`），miku 本体不在 top 20 — ⚠️ 需要查询端混合排序
4. `horns` 反查：`ryugasaki_rene`、`ilulu`、`albedo`、`laundry_dragonmaid` 等 — ✅
5. `otoko_no_ko`：2026 数据集不存在（字典 832,577 tag 无此 tag）；用 `trap`（in_wiki=1）和 `china_dress`（in_wiki=0）替代验证 — ✅

## 4. 服务端点（已实现并测试）

```
GET /api/v1/roles/stats
GET /api/v1/role?tag=hatsune_miku&limit=300
GET /api/v1/role/by-attr?tag=twintails&sort=lift&limit=100&offset=0
GET /api/v1/role/similar?tag=hatsune_miku&k=20
GET /api/v1/attr/cooccur?tag=twintails&k=30
```

- `health` 增加 `"roles": true`
- `roles.db` 缺失时返回 `{"ok": false, "error": "roles.db not built"}`，不影响现有端点
- 实测：`similar` 返回 `hatsune_miku_(vocaloid4)`、`magical_mirai_miku`；`cooccur` 返回 `long_hair`、`looking_at_viewer`

## 5. 备份与回滚

- Git tag：`p0-roles-smoke`（P0 提交 `b6c41fd`）、`p1-roles-full`（本次提交）
- 数据备份：
  - `_tmp/backup/<ts>/roles-p0.db`（P0，410 MB）
  - `_tmp/backup/roles-full-min30.db`（全量 min_role=30 对比版，411 MB）
  - 当前 `site/data/roles.db` 为全量 min_role=3 版本（542 MB）
- `wiki.db` 全程只读，`pages` / `pages_fts` 未改动
