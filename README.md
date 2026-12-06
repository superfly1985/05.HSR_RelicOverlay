# 05.HSR_RelicOverlay

《崩坏：星穹铁道》PC 端遗器实时评分悬浮工具。

## 一句话定位

玩家在游戏里查看遗器时，屏幕旁自动显示这件的评分，**并列出它最适合哪些角色**——
不受官方「仅展柜角色可见」的限制。

## 当前阶段

**M2.2 识别层完成，M2.3 端到端打通**（2026-12-06）

| 里程碑 | 状态 |
|---|---|
| M0 立项 | ✅ |
| M1 需求冻结 | ✅ D1–D5 已定，见 `docs/02-决策记录.md` |
| M2.1 数据层 | ✅ 真实游戏数据 + SRS-N 打分，36 项单测通过 |
| M2.2 识别层 | ✅ 截图 → OCR → 解析 → 吸附 → 打分，合成图验证通过 |
| M2.3 端到端 | 🟡 待实机截图校准与计时 |
| M3 浮层 | ⬜ |
| M3.5 F8/F9 | ⬜ 待抓包样本 |

合成面板实测：整帧 OCR **418ms**，裁到面板后 **242ms**，打分 2ms —— 在 500ms 预算内。

## 快速开始

```bash
# 1. 生成运行数据（仓库不保存衍生数据，见 data/README.md）
git clone git@github.com:Mar-7th/StarRailRes.git
git clone git@github.com:Mar-7th/StarRailScore.git
python scripts/bootstrap_data.py --starrailres ./StarRailRes --srs ./StarRailScore

# 2. 自检
PYTHONPATH=src python -m hsr_overlay.cli doctor

# 3. 拿一张截图试识别
PYTHONPATH=src python -m hsr_overlay.cli read captures/frame.png --slot 3
```

完整操作与校准方法见 [`docs/05-识别与校准.md`](docs/05-识别与校准.md)。

## 目录

```
05.HSR_RelicOverlay/
├── src/hsr_overlay/     models / game_data / scoring / parse / capture / recognize / locate / cli
├── scripts/             bootstrap_data.py（数据生成 + 一致性校验）
├── tests/               36 项单测
├── data/                运行时数据（不入库）
└── docs/
    ├── 01-需求说明.md
    ├── 02-决策记录.md
    ├── 03-调研与竞品.md
    ├── 04-技术方案.md
    └── 05-识别与校准.md
```

## 形态与红线

- 形态：外部程序 + 截图识别 + 置顶浮层，**不是**游戏内注入插件。
- 不读游戏内存、不注入进程、不修改游戏文件、不做任何代操作。
- 数据全部本地存储，不上传任何账号信息。
- 游戏需使用「无边框窗口」或「窗口」模式；独占全屏无法叠加浮层。

## 关键设计

| 决策 | 结论 |
|---|---|
| 数据来源 | OCR 主链路（零准备），抓包为可选增强 |
| 识别策略 | 不做全字段硬识别，靠「数值吸附 + 命中次数校验」容错 |
| 打分口径 | SRS-N：主词条 50% + 副词条 50%，`c + 0.1k` 精确反推 |
| 出错行为 | 宁可不出分，也不出错的分 |

## 相关项目

- `Mar-7th/StarRailScore`（SRS 权重表，评分口径来源）
- `Mar-7th/StarRailRes`（游戏数据表，数值来源）
- `IceDynamix/reliquary-archiver`（全背包抓包导出，可选增强）
- `fribbels/hsr-optimizer`（全角色适配理念参考）
- 本机同级项目：01~04 见上级目录
