# data/

运行时数据。**除本文件外全部不入库**——不是嫌大，是许可原因。

## 为什么不入库

| 上游 | 许可 | 结论 |
|---|---|---|
| `Mar-7th/StarRailRes` | AGPL-3.0 | 衍生数据若入库，会把本仓库的许可状态一起拖进 AGPL |
| `Mar-7th/StarRailScore` | 无许可证声明（默认保留所有权利） | 不宜原样分发 |

所以仓库只保存**生成脚本**与校验逻辑，数据在你本机生成。

## 生成方式

```bash
git clone git@github.com:Mar-7th/StarRailRes.git
git clone git@github.com:Mar-7th/StarRailScore.git

python scripts/bootstrap_data.py --starrailres ./StarRailRes --srs ./StarRailScore
```

脚本会做一致性校验：SRS 用到的每个词条键、每个角色 ID 都必须在游戏数据里找得到，
缺一个就报错退出，**不产生「部分可用」的数据**。

> GitHub 直连（HTTPS/raw）在国内不通，SSH 通道可用，所以用 `git clone` 而不是 `curl`。

## 文件清单

| 文件 | 内容 | 来源 |
|---|---|---|
| `srs_score.json` | `{charId: {main, weight, max}}` 全角色权重 | StarRailScore `score.json` |
| `stat_rolls.json` | `{prop: {base, step, max_hits, max_steps}}` | StarRailRes `relic_sub_affixes.json` |
| `main_affixes.json` | `{slot: {prop: {base, step}}}` | StarRailRes `relic_main_affixes.json` |
| `characters.json` | `{charId: "中文名"}` | StarRailRes `characters.json` |
| `affix_names.json` | `{prop: {name, percent}}`，OCR 反查用 | StarRailRes `properties.json` |
| `relic_sets.json` | `{setId: "套装名"}` | StarRailRes `relic_sets.json` |
| `relic_recommend.json` | `{charId: {sets, planar}}` + 快照上限 | 游戏客户端 `AvatarRelicRecommend` 表 |
| `layout.json` | 版面校准：`panel` 裁剪框、`card` 浮层锚点、`gate` 门控区、`motion` 变化侦测区 | 实机量取（`capture --grid`） |
| `meta.json` | 生成溯源：上游 commit、各表条目数 | 生成时写入 |
| `upstream/AvatarRelicRecommend.json` | 官方遗器推荐表原始转储（未加工） | 见下节 |
| `layout.json` | 可选：面板裁剪比例（手工校准生成） | [`05-识别与校准.md`](../docs/05-识别与校准.md) |
| `relic_library.json` | 可选：抓包导出的全背包遗器 | reliquary-archiver |
| `settings.json` | 可选：界面偏好（显示条数、鼠标穿透、拖过的位置） | 程序自动写入，删掉即恢复默认 |

## 推荐套装表（可选但强烈建议）

「角色适配」的套装否决靠这张表。没有它也能跑，只是套装不参与筛选。

```bash
# 1) 放上游原始表（游戏客户端的 AvatarRelicRecommend 表）
#    公开镜像（2.5 版快照）：
#    https://raw.githubusercontent.com/iam-akuzihs/StarRailData/master/ExcelOutput/AvatarRelicRecommend.json
#    存成 data/upstream/AvatarRelicRecommend.json
#
# 2) 生成
python scripts/import_relic_recommend.py
```

脚本会校验套装 ID 都能在 `relic_sets.json` 里找到，并记下 `max_cavern_id` /
`max_planar_id`（快照收录的最大套装 ID）。**这两个上限很重要**：超过它们的套装是快照
之后才出的新套装，表里不可能有，程序一律不否决，否则每出一个新套装就会误杀一批角色。

覆盖率会打在 `doctor` 里。当前快照 62/99 个角色，缺的是 3.x/4.x 新角色——这些角色
只做单词条筛选，卡片上名字后标 `?`，提示「套装这一道没校验」。拿到更新版本的转储后
重跑一次即可补齐。

## 版面校准（layout.json）

| 字段 | 含义 | 怎么量 |
|---|---|---|
| `panel` | 右侧详情面板裁剪框 `[left, top, w, h]`（整帧比例） | `capture --grid` 打网格量四边 |
| `card` | 浮层卡片左上角落点 | 拖到合适位置后托盘「位置恢复默认」写回 |
| `gate` | 左上角「背包」标签图标所在小方块 | 量图标本体四边，**不要外扩**（外扩会把背景算进去，稀释米黄占比） |
| `motion` | 变化侦测的三块纯文字区 | 必须避开图标列、遗器大图、关闭按钮 |

`gate` 判定「这个页面要不要识别」，`motion` 判定「这件遗器换了没有」。
两者的取舍方向相反：`gate` 宁可放过（漏判只多一次 OCR），`motion` 宁可敏感
（漏判会把上一件的分数显示成这一件的）。

## 硬性约束

**任何属性数值都必须来自数据表，禁止在代码或文档里手写估值。**

原因：副词条单次数值差 0.1，乘 6 次 roll 再归一化，最终百分比可能偏几个点，
而玩家用这个数字决定「留还是分」。错的数据比没有数据更糟。

已用游戏内公认值反向校验：

| 校验点 | 期望 | 来源 |
|---|---|---|
| 5 星头部 +15 生命 | 705.6 | 游戏内显示 |
| 5 星躯干 +15 暴击率 | 32.4% | 游戏内显示 |
| 5 星脚部 +15 速度 | 25.032 | 游戏内显示 |
| 单次命中最值 暴击率 / 暴击伤害 | 3.24% / 6.48% | 社区通行表 |

## 刷新时机

游戏版本更新后重新跑一次 `bootstrap_data.py` 即可；`meta.json` 会记录新的上游 commit，
方便回溯「某个分数是哪版权重算出来的」。
