# 05.HSR_RelicOverlay

《崩坏：星穹铁道》PC 端遗器实时评分悬浮工具。

## 一句话定位

玩家在游戏里查看遗器时，屏幕旁自动显示这件的评分，**并列出它最适合哪些角色**——
不受官方「仅展柜角色可见」的限制。

## 当前阶段

**M3.3 可用**（2026-12-06）：实机截图 → 浮层显示，识别一致性、词条配色、快捷键已到位。

| 里程碑 | 状态 |
|---|---|
| M0 立项 | ✅ |
| M1 需求冻结 | ✅ D1–D5 已定，见 `docs/02-决策记录.md` |
| M2.1 数据层 | ✅ 真实游戏数据 + SRS-N 打分 |
| M2.2 识别层 | ✅ 截图 → OCR → 解析 → 吸附 → 打分 |
| M2.3 实机验证 | ✅ 三个真实 UI 差异已修正 |
| M3.1 浮层 | ✅ 置顶跟随 + 鼠标穿透 + 截图时把自己的区域涂黑 |
| M3.2 版面与适配视图 | ✅ 卡片落在套装描述区，每角色给适配数/标记/满级区间 |
| M3.3 一致性与配色 | ✅ 四道确认防张冠李戴 + 词条按大类着色 + F8/F9 热键，123 项测试 |
| M3.5 抓包增强 | ⬜ 待抓包样本（F8「谁装备着」需要它） |
| M4 打包 | ⬜ |

实机实测（2560×1440，背包-遗器页）：

| 环节 | 耗时 |
|---|---|
| 整帧 OCR | 1397 ms |
| 裁到详情面板 | **301 ms** |
| 抓帧（mss 整窗） | 43 ms |
| 打分（99 角色） | 2 ms |
| 一轮识别（含稳定确认与复核） | 约 500 ms |
| 空闲时单轮 | 46 ms + 等待 300 ms（占单核 13%） |
| 面板不在时 | 降到 0.6s 一轮，不跑 OCR |

## 快速开始

```bash
# 1. 生成运行数据（仓库不保存衍生数据，见 data/README.md）
git clone git@github.com:Mar-7th/StarRailRes.git
git clone git@github.com:Mar-7th/StarRailScore.git
python scripts/bootstrap_data.py --starrailres ./StarRailRes --srs ./StarRailScore

# 2. 自检
PYTHONPATH=src python -m hsr_overlay.cli doctor

# 3. 开浮层（游戏用「无边框窗口」或「窗口」模式，并保持在前台）
PYTHONPATH=src python -m hsr_overlay.cli overlay
```

浮层默认**鼠标穿透**，点击会直接落到游戏，不影响操作。卡片默认落在游戏自己的
「套装效果描述」块上，不压主词条和副词条；位置不满意可以调：

```bash
PYTHONPATH=src python -m hsr_overlay.cli overlay --anchor 0.72,0.60   # 临时试
PYTHONPATH=src python -m hsr_overlay.cli anchor 0.72 0.62              # 改写 layout.json
PYTHONPATH=src python -m hsr_overlay.cli anchor                        # 看当前值
```

浮层运行时：

| 键 | 作用 |
|---|---|
| **F8** | 立即重读（识别失败、或想强制刷新时用） |
| **F9** | 显示 / 隐藏浮层（隐藏时同时暂停识别，不占 CPU） |

词条按大类着色：攻击红、生命绿、防御蓝、暴击率橙、暴击伤害橙黄、速度青、
击破紫、命中粉、抵抗靛、充能黄绿、治疗青绿；同一大类的**百分比深一档、固定值浅一档**，
一眼分开「生命 56」和「生命 3.4%」。属性伤害按元素分色。

不需要浮层时，命令行也能出同样的分数：

```bash
PYTHONPATH=src python -m hsr_overlay.cli read captures/frame.png   # 单张截图
PYTHONPATH=src python -m hsr_overlay.cli live                      # 截当前游戏窗口
PYTHONPATH=src python -m hsr_overlay.cli watch                     # 翻一件报一件
```

完整操作与校准方法见 [`docs/05-识别与校准.md`](docs/05-识别与校准.md)。

## 目录

```
05.HSR_RelicOverlay/
├── src/hsr_overlay/
│   ├── models.py      数据模型
│   ├── game_data.py   数值吸附 + 主词条查表 + 中文名反查
│   ├── scoring.py     SRS-N 打分 + 命中次数校验
│   ├── parse.py       OCR 文本 → 遗器对象（纯函数，可单测）
│   ├── capture.py     窗口定位、截图、切前台
│   ├── recognize.py   RapidOCR 封装
│   ├── locate.py      版面裁剪、帧差、图片保存
│   ├── monitor.py     识别循环（CLI 与浮层共用）
│   ├── overlay.py     透明置顶浮层 + 热键（PySide6）
│   ├── theme.py       词条配色（按大类分色）
│   └── cli.py         命令行
├── scripts/           bootstrap_data.py（数据生成 + 一致性校验）
│                     render_card.py（离线渲染卡片 PNG，调版面用）
├── tests/             123 项测试，含一致性时序、配色、字体度量
├── data/              运行时数据（除 layout.json 外不入库）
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
- 外部截图只能抓**前台**画面，游戏被其他窗口遮住时抓不到（这是所有屏幕截图方案的共同限制）。

## 关键设计

| 决策 | 结论 |
|---|---|
| 数据来源 | OCR 主链路（零准备），抓包为可选增强 |
| 识别策略 | 不做全字段硬识别，靠「数值吸附 + 命中次数校验」容错 |
| 打分口径 | SRS-N：主词条 50% + 副词条 50%，`c + 0.1k` 精确反推 |
| 出错行为 | 宁可不出分，也不出错的分 |
| 角色适配视图 | 主属性只显示适配的；副词条按角色优势顺序标 +1/+0，并给适配数 |
| 未满级遗器 | 给强化到 +15 的得分区间（全歪 ~ 全中优势属性）；满级给确定值 |
| 排序口径 | 按满级上界降序——答「值得练给谁」，而不是「现在多少分」 |
| 浮层自身干扰 | 半透明=分层窗口，`WDA_EXCLUDEFROMCAPTURE` 用不了 → 截图后把卡片区域涂黑 |
| 坐标单位 | 位置按物理像素算、按 Qt 逻辑像素摆（125% 缩放差 24%，别混用） |
| 一致性 | 出结果前过四道确认；画面一变先标「识别中」，旧数字不冒充当前选中 |
| 词条配色 | 一个大类一个色相，百分比深一档、固定值浅一档 |

## 相关项目

- `Mar-7th/StarRailScore`（SRS 权重表，评分口径来源）
- `Mar-7th/StarRailRes`（游戏数据表，数值来源）
- `IceDynamix/reliquary-archiver`（全背包抓包导出，可选增强）
- `fribbels/hsr-optimizer`（全角色适配理念参考）
- 本机同级项目：01~04 见上级目录
