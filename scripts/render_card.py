"""把一份识别结果渲染成 PNG，用来核对浮层版面。

为什么要这个脚本：
    浮层是自绘的透明窗口，只有真机跑起来才能看到排版；调一次卡片要先进游戏、
    翻到目标遗器、再截图，反馈太慢。这里把「识别 → 打分 → 绘制」整条链路搬到
    离线，用一张已有截图或一份构造好的遗器数据直接出图，改一行排版就能看效果。

用法：
    python scripts/render_card.py                     # 用内置样例（手部 +0，3 条副词条）
    python scripts/render_card.py captures/x.png      # 用截图的识别结果
    python scripts/render_card.py --level 15          # 满级样例（得分是确定值）
"""

from __future__ import annotations

import argparse
import os
import sys
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("QT_QPA_PLATFORM", "windows")

from PySide6.QtWidgets import QApplication  # noqa: E402

from hsr_overlay.cli import load_chars  # noqa: E402
from hsr_overlay.game_data import load_game_data  # noqa: E402
from hsr_overlay.locate import load_layout  # noqa: E402
from hsr_overlay.models import Relic, SubStat  # noqa: E402
from hsr_overlay.monitor import RelicReport  # noqa: E402
from hsr_overlay.overlay import ReportCard  # noqa: E402
from hsr_overlay.parse import ParsedPanel  # noqa: E402
from hsr_overlay.scoring import rank_relic  # noqa: E402

DATA_DIR = ROOT / "data"

# 与实机截图一致的一件：手部 +0，主词条攻击力，三条副词条（第 4 条 +3 才激活）
SAMPLE = {
    "slot": "2",
    "level": 0,
    "set_name": "毁烬焚骨的大公",
    "main_key": "AttackDelta",
    "subs": [
        ("HPAddedRatio", 0.034),
        ("DefenceAddedRatio", 0.043),
        ("StatusResistanceBase", 0.038),
        ("DefenceDelta", 0.0),
    ],
}

# 常见对照：躯干暴伤 +0，四条副词条（双暴 + 攻击 + 速度）
CRIT_SAMPLE = {
    "slot": "3",
    "level": 0,
    "set_name": "毁烬焚骨的大公",
    "main_key": "CriticalDamageBase",
    "subs": [
        ("CriticalChanceBase", 0.0324),
        ("CriticalDamageBase", 0.1296),
        ("AttackAddedRatio", 0.0864),
        ("SpeedDelta", 2.6),
    ],
}


def build_report(data, chars, spec: dict):
    main_key = spec["main_key"]
    level = spec["level"]
    main_value = data.main_value(spec["slot"], main_key, level)
    subs, snaps = [], []
    for item in spec["subs"]:
        prop, value = item[0], item[1]
        pending = bool(len(item) > 2 and item[2])
        if value <= 0:
            # 面板上「（+3 可激活）」的第 4 条：显示的是它激活后的基础值
            value = data.rolls[prop].base
            pending = True
        snap = data.snap(prop, value)
        if pending:
            snap = replace(snap, pending=True)
        snaps.append(snap)
        subs.append(SubStat(key=snap.prop, value=snap.value, pending=pending))
    relic = Relic(
        relic_id="preview", slot=spec["slot"], set_id="0", level=level,
        rarity=5, main_key=main_key, main_value=main_value, substats=subs,
    )
    panel = ParsedPanel(
        relic=relic, slot=spec["slot"], set_name=spec["set_name"], level=level,
        subs=snaps,
    )
    top = rank_relic(relic, chars.values(), data, top_n=5)
    return RelicReport(relic=relic, panel=panel, top=tuple(top), check=None,
                       elapsed_ms=0.0, at=0.0)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("image", nargs="?", type=Path, default=None)
    parser.add_argument("--level", type=int, default=None, help="覆盖等级")
    parser.add_argument("--crit", action="store_true", help="用「躯干暴伤 +0」样例")
    parser.add_argument("--out", type=Path, default=ROOT / "captures" / "card.png")
    args = parser.parse_args()

    data = load_game_data(DATA_DIR)
    chars = load_chars(DATA_DIR)
    app = QApplication.instance() or QApplication(sys.argv[:1])

    if args.image:
        # 从截图走一遍真实识别链路，顺便验证 OCR 结果
        from hsr_overlay.capture import WindowInfo  # noqa: PLC0415
        from hsr_overlay.monitor import Monitor  # noqa: PLC0415

        layout = load_layout(DATA_DIR)
        monitor = Monitor(data, chars.values(), WindowInfo(0, "offline", 0, 0,
                                                         2560, 1440), layout=layout)
        report = monitor.poll_file(args.image)
        if report is None:
            print(f"没能从 {args.image} 识别出遗器")
            return 2
    else:
        spec = dict(CRIT_SAMPLE if args.crit else SAMPLE)
        if args.level is not None:
            spec["level"] = args.level
        report = build_report(data, chars, spec)

    card = ReportCard()
    card.set_data(data)
    card.show_report(report)
    app.processEvents()

    pixmap = card.grab()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    if not pixmap.save(str(args.out)):
        print(f"保存失败：{args.out}")
        return 1
    print(f"已渲染 {args.out}  ({card.width()}x{card.height()})")
    for i, b in enumerate(report.top, 1):
        marks = " ".join(f"{m.name}+{1 if m.hit else 0}" for m in b.marks)
        score = (f"{b.total * 100:.1f}%" if b.settled
                 else f"{b.proj_low * 100:.1f}~{b.proj_high * 100:.1f}%")
        hand = "主" + b.main_name if b.main_ok else "主--"
        print(f"  {i}. {b.name}  适配{b.hits}项  {hand}  {marks}  {score}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
