# data/

运行时数据。除本文件外，数据文件均不入库（体量大、随版本变化）。

| 文件 | 内容 | 来源 | 状态 |
|---|---|---|---|
| `srs_score.json` | 全角色权重 + max，结构 `{charId: {main, weight, max}}` | Mar-7th/StarRailScore | 结构已核实，待落地文件 |
| `stat_rolls.json` | 副词条单次数值 `{statKey: {base, step}}` | 游戏数据表 `RelicSubAffixConfig` | **待生成** |
| `characters.json` | 角色 ID → 名字 `{charId: "名字"}` | 游戏数据表 / StarRailRes | **待生成** |
| `relic_library.json` | 全背包遗器 | reliquary-archiver 抓包导出 | **待提供样本** |
| `field_map.json` | 可选：覆盖 `importer.DEFAULT_FIELD_MAP` 的字段候选键 | 手写 | 待 V2 核对字段后决定是否需要 |

## 硬性约束

**任何属性数值都必须来自数据表，禁止在代码或文档里手写估值。**

原因：副词条单次数值差 0.1，乘以 6 次 roll 再归一化，最终百分比可能偏几个点，
而玩家用这个数字决定"留还是分"。错的数据比没有数据更糟。

## 生成顺序建议

1. 先落 `srs_score.json`（结构已知，直接下载）
2. 从游戏数据表生成 `stat_rolls.json` 与 `characters.json`
3. 你抓一次包，产出 `relic_library.json`
4. 跑 `hsr-overlay doctor` 确认四项齐全
5. 跑 `hsr-overlay rank <relics.json>` 看首次真实输出
