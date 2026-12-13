# 角色 × 属性索引 — P0 冒烟报告

日期：2026-12-14
产物：`site/data/roles.db`（409.7 MB，独立库，未改动 `wiki.db` 的 `pages` / `pages_fts`）
脚本：`tools/build_roles.py`、`tools/check_roles.py`

## 1. 数据与抽样

- 源：`ThetaCursed/danbooru-2026-clean-metadata` / `danbooru2026_clean.parquet`（9,228,854 行 / 76 row groups / 3.94 GB）
- 方式：HTTP Range 按 row group 读取（fsspec + pyarrow），只下载需要的组
- 抽样：11 个均匀分布的 row groups `[0,7,15,22,30,37,45,52,60,67,75]`
- 实际扫描：**1,079,485 帖**（含角色 tag 且至少一个可用属性）
- wiki 映射：290,541 个 tag；角色 wiki 命中 43,855 / 53,993（81.2%）

## 2. 产物规模

| 指标 | 数值 |
|---|---|
| `role` | 53,993 |
| `attr` | 51,680（`in_wiki=1` 35,907 / `in_wiki=0` 15,673） |
| `cooc` | 6,306,771 |
| `role_copyright` | 已写入 |
| `roles.db` | 409.7 MB |
| 单角色属性查询 | < 1 ms（`idx_cooc_ratio`） |
| 单属性反查 | < 1 ms（`idx_cooc_attr`） |

## 3. §8.2 五条抽查

### ① `hatsune_miku` top 20

posts=15,224 / strict=11,243 / attr_count=7,121

```
long_hair, twintails, very_long_hair, aqua_hair, skirt, thighhighs,
aqua_eyes, detached_sleeves, necktie, looking_at_viewer, smile,
shirt, open_mouth, hair_ornament, blue_eyes, blush, blue_hair,
bare_shoulders, sleeveless, breasts
```

✅ `twintails`（第 2，ratio 0.883）、`aqua_hair`（0.529）、`detached_sleeves`（0.392）、`necktie`（0.389）都在。

### ② `artoria_pendragon_(fate)` top 20

posts=7,059 / strict=3,361 / attr_count=4,359

```
blonde_hair, ahoge, green_eyes, looking_at_viewer, breasts, dress,
ribbon, weapon, long_hair, sword, braid, hair_ribbon, blush, armor,
long_sleeves, yellow_eyes, hair_between_eyes, sidelocks, short_hair, ponytail
```

✅ `blonde_hair`、`green_eyes`（第 3）、`armor`（第 14）、`ponytail`（第 20）都在。

### ③ `twintails` 反查 top 20（sort=lift）

role_count=23,485 / posts=118,000

```
saitou_furoufushi, chibi_miku, ene_(kagerou_project), cranberry_spencer,
heiter, super_sailor_chibi_moon, eisen_(sousou_no_frieren), sakurakoji_kinako,
lissa_(fire_emblem), escha_malier, aisaki_emiru, kanae_(tsukiman),
luna_(shadowverse), racing_miku_(2011), white_rock_shooter, hatsune_miku_(nt),
shigure_kokoro, watanuki_banri, royal_penguin_(kemono_friends), houshou_kumarine
```

✅ 不是 miku 刷屏，出现了 `chibi_miku`、`racing_miku`、`hatsune_miku_(nt)`、`white_rock_shooter` 等典型双马尾角色。

⚠️ 但比例=1.0 的角色 lift 全部相同（9.15），排序退化成「同 lift 内按 posts」，miku 本体（ratio 0.883 / lift 8.08）进不了 top 20。P1 需要混合排序（`lift × log(posts)` 或 `min posts`）。

### ④ `horns` 反查 top 20

role_count=16,596 / posts=58,949

```
ryugasaki_rene, danua, ilulu_(maidragon), albedo_(overlord), talulah_(arknights),
yuzuki_choco_(1st_costume), ryugasaki_rene_(1st_costume), helltaker_(character),
satsuki_(blue_archive), ryugasaki_rene_(2nd_costume), battleship_water_oni,
megu_(blue_archive), surtr_(colorful_wonderland), ch'en_(ageless_afterglow),
sturm_(granblue_fantasy), linie_(sousou_no_frieren), laundry_dragonmaid,
hindenburg_(azur_lane), kitchen_dragonmaid, ch'en_(summer)
```

✅ 恶魔 / 龙娘类角色占绝大多数。

### ⑤ `otoko_no_ko` 反查

❌ **该 tag 不在 2026 数据集中**：`tags_dictionary.parquet` 的 832,577 个 tag 里没有 `otoko_no_ko`（也没有 `otokonoko`），说明它在 2026 快照里已被删除/合并。

替代验证：
- `trap`（in_wiki=1）：role_count=3,051，top 为 `reona_west`、`hacka_doll_3`、`roger_(guilty_gear)`、`shidou_mariya`、`felix_argyle` —— 全是伪娘类角色 ✅
- `china_dress`（in_wiki=0，验证 §1.4 缺口路径）：role_count=3,715，能正常反查并返回 `in_wiki=false` ✅

## 4. P0 暴露的问题（P1 必须处理）

1. **strict 口径失效**：`len(tag_string_character)==1` 在 Fate 这类多形态角色上几乎不成立（`artoria` 只有 0.2% 单人）。
   Danbooru 会同时给 `artoria_pendragon_(fate)`、`saber_(fate)`、`saber_alter` 等变体 tag。
   **改为 `solo` 判定**后：miku strict=74%、artoria strict=48%，`ratio` 才可用。
2. **`otoko_no_ko` 已不存在**：§8.2 第 5 条需改用 `trap`/`crossdressing` 或另一个 2026 数据集里真实存在的「wiki 缺失 tag」。
3. **lift 的 tie 问题**：ratio=1.0 的角色 lift 相同，反查需要 `posts` tie-breaker，且建议 `lift × log(posts)` 或 `posts >= N` 过滤，避免全被小角色占满。
4. **体积**：100 万帖就 410 MB，按比例 1006 万帖约 **3.5～4 GB**，远超文档预估的 400–900 MB。
   P1 需要：`min_cooc_posts` 从 2 提到 5–10、或只保留 `ratio >= 0.02` 的共现、或分表压缩。
5. **orphan 比例**：orphan roles 18.8%（10,138），`in_wiki=0` 属性 30.3%（15,673），符合 §1.4 的判断——wiki general 覆盖不足，metadata 必须作为主表。

## 5. 结论

P0 闭环已跑通：**角色 → 属性 → 角色**双向查询都能返回合理结果，§8.2 前四条通过，第五条因源数据缺 tag 而改用替代样本验证。
当前 `roles.db` 可以保留作为交互原型数据；P1 全量前先解决 strict 口径、lift 排序和体积三件事。
