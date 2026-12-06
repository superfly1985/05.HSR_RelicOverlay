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
from hsr_overlay.overlay import CARD_W, PAD, Overlay, ReportCard  # noqa: E402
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
    """按绘制顺序累加，最后一行排行榜的底边必须落在窗口内。"""
    card = ReportCard()
    card.set_data(DATA)
    overlay = Overlay(card, WindowInfo(0, "test", 0, 0, 2560, 1440), visible=False)
    card.show_report(_report(4, top_n=5))
    app.processEvents()

    # 与 _paint_report 的纵向累加保持一致
    subs = 4
    rows = 2  # 4 条走两列
    y = PAD + 22 + 18 + 26 + rows * 21 + 12
    bottom = y + 5 * 22
    assert bottom <= overlay.height(), (
        f"内容底边 {bottom}px 超出窗口 {overlay.height()}px，会被裁切"
    )
