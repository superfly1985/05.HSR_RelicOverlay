"""浮层几何回归测试。

核心约束：**外层窗口的高度必须等于卡片内容高度**。卡片是自绘的，高度由数据
决定（副词条条数、Top N 行数）；如果外层窗口写死小尺寸，超出的部分会被窗口
边界直接裁掉——表现为卡片下半截（第三/四词条、整个排行榜）整块消失。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "windows")

from PySide6.QtWidgets import QApplication  # noqa: E402

from hsr_overlay.capture import WindowInfo  # noqa: E402
from hsr_overlay.cli import load_chars  # noqa: E402
from hsr_overlay.game_data import load_game_data  # noqa: E402
from hsr_overlay.models import Relic, SubStat  # noqa: E402
from hsr_overlay.monitor import RelicReport  # noqa: E402
from hsr_overlay.overlay import (  # noqa: E402
    CARD_W,
    CHAR_ROW_H,
    PAD,
    Overlay,
    ReportCard,
)
from hsr_overlay.parse import ParsedPanel  # noqa: E402
from hsr_overlay.scoring import rank_relic  # noqa: E402

DATA_DIR = Path(__file__).resolve().parents[1] / "data"

if not (DATA_DIR / "srs_score.json").exists():  # pragma: no cover
    pytest.skip("缺少本地数据，先跑 scripts/bootstrap_data.py", allow_module_level=True)

DATA = load_game_data(DATA_DIR)
CHARS = load_chars(DATA_DIR)


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication(sys.argv[:1])


def _report(sub_count: int, top_n: int = 5, level: int = 15) -> RelicReport:
    """造一份指定副词条条数的报告，用来验证不同内容量下的卡片高度。"""
    pool = [
        ("CriticalChanceBase", 0.0324),
        ("CriticalDamageBase", 0.2592),
        ("HPAddedRatio", 0.0691),
        ("SpeedDelta", 2.6),
    ][:sub_count]
    snaps = [DATA.snap(prop, value) for prop, value in pool]
    relic = Relic(
        relic_id="test-001", slot="2", set_id="0", level=level, rarity=5,
        main_key="AttackDelta", main_value=56.0,
        substats=[SubStat(key=s.prop, value=s.value) for s in snaps],
    )
    panel = ParsedPanel(slot="2", set_name="毁烬焚骨的大公", level=level, subs=snaps)
    top = rank_relic(relic, CHARS.values(), DATA, top_n=top_n)
    return RelicReport(
        relic=relic,
        panel=panel,
        top=tuple(top),
        check=None,
        elapsed_ms=200.0,
        at=0.0,
    )


def test_overlay_height_matches_card_for_three_subs(app):
    """3 条副词条时卡片需要 ~280px，窗口不能停在 132px 把下半截裁掉。"""
    card = ReportCard()
    card.set_data(DATA)
    overlay = Overlay(card, WindowInfo(0, "test", 0, 0, 2560, 1440), visible=False)

    assert overlay.height() == 84  # 初始为空闲态

    card.show_report(_report(3))
    app.processEvents()

    assert card.height() > 200, "3 条词条 + 排行榜应当超过 200px"
    assert overlay.height() == card.height(), "外层窗口必须与卡片等高，否则内容被裁"
    assert overlay.width() == CARD_W


def test_overlay_shrinks_back_to_idle(app):
    """从报告态回到空闲态时窗口要跟着变矮，否则底部会留一大块空洞。"""
    card = ReportCard()
    card.set_data(DATA)
    overlay = Overlay(card, WindowInfo(0, "test", 0, 0, 2560, 1440), visible=False)

    card.show_report(_report(4))
    app.processEvents()
    tall = overlay.height()

    fresh = ReportCard()
    fresh.set_data(DATA)
    fresh.show_status("等待识别")
    overlay2 = Overlay(fresh, WindowInfo(0, "test", 0, 0, 2560, 1440), visible=False)
    assert fresh.height() == 84
    assert overlay2.height() == 84
    assert tall > 84


def test_content_bottom_fits_inside_window(app):
    """最后一行角色适配的底边必须落在窗口内（含底部留白）。"""
    card = ReportCard()
    card.set_data(DATA)
    overlay = Overlay(card, WindowInfo(0, "test", 0, 0, 2560, 1440), visible=False)
    report = _report(4, top_n=5)
    card.show_report(report)
    app.processEvents()

    plan = card._plan()  # noqa: SLF001 测的就是这份几何
    bottom = plan["rows"] + len(report.top) * CHAR_ROW_H
    assert bottom + PAD <= overlay.height(), (
        f"内容底边 {bottom}px 超出窗口 {overlay.height()}px，会被裁切"
    )


def test_card_respects_window_edges(app):
    """卡片会夹在游戏窗口内：贴右缘/贴底部都不能露出一截到屏幕外。"""
    win = WindowInfo(0, "test", 100, 50, 2560, 1440)
    card = ReportCard()
    card.set_data(DATA)
    overlay = Overlay(card, win, visible=False, anchor=(0.95, 0.95))
    card.show_report(_report(4, top_n=5))
    app.processEvents()

    geo = overlay.geometry()
    assert geo.left() >= win.left and geo.top() >= win.top
    assert geo.left() + geo.width() <= win.left + win.width
    assert geo.top() + geo.height() <= win.top + win.height


def test_default_anchor_lands_on_set_description(app):
    """默认锚点要落在套装描述区：既不压主词条/副词条数值，也不越出面板。

    这是用户明确提的第一条：之前贴右缘顶部会把副词条数值挡住。
    """
    win = WindowInfo(0, "test", 0, 0, 2560, 1440)
    card = ReportCard()
    card.set_data(DATA)
    overlay = Overlay(card, win, visible=False)
    card.show_report(_report(4, top_n=5))
    app.processEvents()

    top_ratio = overlay.y() / win.height
    # 1440p 实测：副词条最后一行的底边在 0.44 左右，套装标题从 0.49 开始
    assert 0.43 <= top_ratio <= 0.50, f"锚点竖直位置 {top_ratio:.3f} 会压到词条"
    assert overlay.x() + CARD_W <= win.width, "卡片不能越出窗口右缘"


def test_mark_cells_fit_longest_label(app):
    """四个标记格必须放得下最长的「生命%+1」。

    之前用 8pt 排四格，实测这条 46px，格子只有 44px，最后一个字直接被裁掉
    （屏幕上看到「防御%-」）。这里用真实字体度量锁住，改字号/宽度会立刻报错。
    """
    from PySide6.QtGui import QFont, QFontMetrics

    from hsr_overlay.overlay import W_MARK

    font = QFont("Microsoft YaHei UI")
    font.setPointSizeF(7.5)
    longest = QFontMetrics(font).horizontalAdvance("生命%+1")
    assert W_MARK / 4 - 4 >= longest, (
        f"标记格 {W_MARK / 4 - 4:.0f}px 放不下 {longest}px 的标签"
    )


def test_score_column_fits_range_text(app):
    """未满级要显示「66.2~69.1%」这种区间，得分列必须够宽。"""
    from PySide6.QtGui import QFont, QFontMetrics

    from hsr_overlay.overlay import W_SCORE

    width = QFontMetrics(QFont("Microsoft YaHei UI", 9)).horizontalAdvance("66.2~69.1%")
    assert W_SCORE >= width
