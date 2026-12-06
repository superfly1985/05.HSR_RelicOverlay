"""浮层几何回归测试。

核心约束：**外层窗口的高度必须等于卡片内容高度**。卡片是自绘的，高度由数据
决定（副词条条数、Top N 行数）；如果外层窗口写死小尺寸，超出的部分会被窗口
边界直接裁掉——表现为卡片下半截（第三/四词条、整个排行榜）整块消失。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import numpy as np

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "windows")

from PySide6.QtCore import QPoint, Qt  # noqa: E402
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

    left, top, w, h = overlay.screen_rect()
    assert left >= win.left and top >= win.top
    assert left + w <= win.left + win.width
    assert top + h <= win.top + win.height


def test_default_anchor_clears_ocr_panel(app):
    """默认锚点必须落在 OCR 面板裁剪区**之外**。

    两层含义：
    1. 用户要的「别盖原属性」——面板里是主词条和副词条，卡片不能进去。
    2. 半透明窗口没法对截图隐身（WDA_EXCLUDEFROMCAPTURE 对分层窗口返回 FALSE），
       只能靠截图前涂黑；卡片一旦踏进裁剪区，被涂黑的就是游戏自己的词条。
    """
    from hsr_overlay.locate import load_layout  # noqa: PLC0415

    win = WindowInfo(0, "test", 0, 0, 2560, 1440)
    card = ReportCard()
    card.set_data(DATA)
    overlay = Overlay(card, win, visible=False)
    card.show_report(_report(4, top_n=5))
    app.processEvents()

    left, top, width, height = overlay.screen_rect()
    box = load_layout(DATA_DIR).crop_box((win.height, win.width))
    assert box is not None
    x0, y0, x1, y1 = box
    assert left >= x1 or top >= y1, (
        f"卡片 ({left},{top},{width},{height}) 压进了 OCR 裁剪区 {box}"
    )
    assert top + height <= win.top + win.height, "卡片不能越出窗口底边"


def test_position_is_converted_from_physical_to_logical_pixels(app):
    """锚点是相对比例，位置必须按物理像素算、按 Qt 逻辑像素摆。

    系统缩放 125%（这台机器 dpr 1.2396）时，把 Win32 给的物理坐标直接喂给
    move() 会让卡片往右下多飘 24%：标称「0.60 的竖直位置」实际落在 0.746，
    于是「落在套装描述区」变成「压在副词条上」。
    """
    win = WindowInfo(0, "test", 0, 0, 2560, 1440)
    card = ReportCard()
    card.set_data(DATA)
    overlay = Overlay(card, win, visible=False, anchor=(0.72, 0.60))
    card.show_report(_report(4, top_n=5))
    app.processEvents()

    left, top, _w, _h = overlay.screen_rect()
    ratio_x, ratio_y = left / win.width, top / win.height
    assert ratio_x == pytest.approx(0.72, abs=0.01), f"水平落点 {ratio_x:.3f} 偏了"
    assert ratio_y == pytest.approx(0.60, abs=0.01), f"竖直落点 {ratio_y:.3f} 偏了"


def test_layered_window_cannot_hide_from_capture(app):
    """半透明浮层拿不到截图隐身，所以必须挂兜底掩膜。

    这条不是「测试 API 行为」，是守住一个已经踩过的坑：改了设置顺序、以为
    亲和性生效，实际它被 WS_EX_LAYERED 挡掉，于是浮层把自己画进了截图，OCR
    把卡片上的「手部 +0」「攻击力 56」当成游戏面板，主词条校验全灭。
    """
    from hsr_overlay.overlay import capture_excluded  # noqa: PLC0415

    card = ReportCard()
    card.set_data(DATA)
    overlay = Overlay(card, WindowInfo(0, "test", 0, 0, 2560, 1440), visible=False)
    assert overlay.capture_excluded is capture_excluded(int(overlay.winId()))
    if not overlay.capture_excluded:
        left, top, w, h = overlay.screen_rect()
        assert w > 100 and h > 40, "拿不到隐身时必须能报出自身矩形给掩膜用"


def test_name_column_fits_widest_character_name(app):
    """名字列要放下「托帕&账账」这种 5 字带符号的，否则被省略成「托帕&…」。"""
    from PySide6.QtGui import QFont, QFontMetrics  # noqa: PLC0415

    from hsr_overlay.overlay import W_NAME  # noqa: PLC0415

    width = QFontMetrics(QFont("Microsoft YaHei UI", 9)).horizontalAdvance("托帕&账账")
    assert W_NAME >= width


def test_main_column_does_not_spill_into_marks(app):
    """主属性列要放下 8pt 的「生命%」（35px），不能糊到后面的标记列。"""
    from PySide6.QtGui import QFont, QFontMetrics  # noqa: PLC0415

    from hsr_overlay.overlay import COL_MAIN, COL_MARK  # noqa: PLC0415

    width = QFontMetrics(QFont("Microsoft YaHei UI", 8)).horizontalAdvance("生命%")
    assert COL_MARK - COL_MAIN >= width + 4, (
        f"主属性列只有 {COL_MARK - COL_MAIN}px，放不下 {width}px 的「生命%」"
    )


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


# ---------------------------------------------------------------- 识别中 / 面板不在


def test_pending_dims_without_changing_geometry(app):
    """「识别中」只压暗、不改高度。

    翻页时卡片忽高忽低会把上面本来能读的词条遮住，比变灰更烦人；所以
    pending 期间几何必须一动不动。
    """
    card = ReportCard()
    card.set_data(DATA)
    card.show_report(_report(4, top_n=5))
    app.processEvents()
    height = card.height()
    assert height > 84

    card.set_pending(True)
    app.processEvents()
    assert card.pending is True
    assert card.height() == height

    card.set_pending(False)
    assert card.height() == height


def test_absent_clears_the_stale_relic(app):
    """关掉面板后不能留着上一件的分数：那是「当前选中」的最坏形态。"""
    card = ReportCard()
    card.set_data(DATA)
    card.show_report(_report(4, top_n=5))
    app.processEvents()
    assert card.report is not None

    card.show_absent("未检测到遗器面板")
    app.processEvents()
    assert card.report is None
    assert card.height() == 84
    assert card.pending is False


def test_absent_is_idempotent(app):
    """识别循环每 0.9 秒会再报一次「面板不在」，重复调用不该反复改尺寸。"""
    card = ReportCard()
    card.set_data(DATA)
    card.show_absent("未检测到遗器面板")
    heights = []
    card.size_changed.connect(heights.append)
    card.show_absent("未检测到遗器面板")
    assert heights == []


# ---------------------------------------------------------------- 热键


def test_hotkey_ids_map_to_actions():
    """WM_HOTKEY 的 wParam 是注册时的 id，映射错了就是按 F8 反而藏浮层。"""
    from hsr_overlay.overlay import HotKeys

    keys = HotKeys(0)  # hwnd 0 注册不上，但不影响 id→动作的映射
    seen = []
    keys.force.connect(lambda: seen.append("force"))
    keys.toggle.connect(lambda: seen.append("toggle"))

    keys.handle(1)
    keys.handle(2)
    keys.handle(99)  # 陌生 id 静默忽略
    keys.stop()
    assert seen == ["force", "toggle"]


def test_wm_hotkey_message_reaches_the_window(app):
    """投一条 WM_HOTKEY 给窗口，整条链路（消息 → 过滤器 → 信号）必须走通。

    不用合成按键：系统级按键注入在多数机器上会被 UIPI 挡掉，测不出真伪。
    这里测的是「消息来了之后我们做对事」，消息投递本身是 RegisterHotKey 的
    职责，OS 已经保证。
    """
    import ctypes
    from ctypes import wintypes

    from PySide6.QtWidgets import QWidget

    from hsr_overlay.overlay import HotKeys, WM_HOTKEY

    holder = QWidget()
    holder.resize(20, 20)
    holder.show()
    app.processEvents()

    keys = HotKeys(int(holder.winId()))
    fired = []
    keys.toggle.connect(lambda: fired.append("toggle"))
    keys.force.connect(lambda: fired.append("force"))

    ctypes.windll.user32.PostMessageW(wintypes.HWND(int(holder.winId())),
                                      WM_HOTKEY, 2, 0)
    app.processEvents()

    keys.stop()
    holder.close()
    assert fired == ["toggle"], f"WM_HOTKEY 没被处理：{fired}"


def test_card_renders_pending_and_inferred(app):
    """未激活与反推数值都要画出来，且不改变几何（不能出现内容被裁）。"""
    from dataclasses import replace

    snaps = [DATA.snap("CriticalChanceBase", 0.0324)]
    snaps.append(replace(DATA.snap("SpeedDelta", 2.0), inferred=True))
    snaps.append(replace(DATA.snap("AttackDelta", 16.935), pending=True))
    relic = Relic(
        relic_id="test-002", slot="1", set_id="0", level=0, rarity=5,
        main_key="HPDelta", main_value=112.0,
        substats=[
            SubStat("CriticalChanceBase", 0.0324),
            SubStat("SpeedDelta", 2.0),
            SubStat("AttackDelta", 16.935, pending=True),
        ],
    )
    panel = ParsedPanel(slot="1", set_name="流星追迹的怪盗", level=0, subs=snaps)
    top = rank_relic(relic, CHARS.values(), DATA, top_n=3)
    report = RelicReport(relic=relic, panel=panel, top=tuple(top), check=None,
                         elapsed_ms=1.0, at=0.0)

    card = ReportCard()
    card.set_data(DATA)
    card.show_report(report)
    assert card.height() == card._measure()
    pixmap = card.grab()          # 真画一遍：绘制里抛异常会在这里直接炸
    # grab() 给的是设备像素（125% 缩放会放大 1.24 倍），换算回逻辑宽度才算
    assert pixmap.width() / pixmap.devicePixelRatio() == pytest.approx(CARD_W, abs=1)
    assert any(m.pending for b in report.top for m in b.marks)


def test_drag_reports_relative_anchor(app):
    """拖动结束后要报出「窗口内相对比例」，而不是像素。

    存像素的话：换分辨率或把游戏窗口化，卡片就落到屏幕外；存比例才能跟着
    面板一起缩放。这里用 hwnd=0 的假窗口（window_rect 会退回 WindowInfo 里的值），
    把卡片挪到一个已知位置，检查算出来的比例。
    """
    win = WindowInfo(0, "test", 0, 0, 2560, 1440)
    card = ReportCard()
    card.set_data(DATA)
    overlay = Overlay(card, win, click_through=False, visible=False, anchor=(0.72, 0.60))
    card.show_report(_report(4, top_n=5))
    app.processEvents()

    got: list[tuple[float, float]] = []
    overlay.anchor_changed.connect(lambda x, y: got.append((x, y)))

    dpr = overlay.devicePixelRatioF() or 1.0
    overlay.move(int(0.5 * win.width / dpr), int(0.25 * win.height / dpr))
    overlay._drag_from = QPoint(0, 0)      # 假装刚才按住拖过
    overlay.mouseReleaseEvent(None)

    assert len(got) == 1
    ax, ay = got[0]
    assert ax == pytest.approx(0.50, abs=0.01), f"水平比例 {ax:.3f}"
    assert ay == pytest.approx(0.25, abs=0.01), f"竖直比例 {ay:.3f}"
    assert overlay.anchor == got[0], "overlay 自己的锚点也要跟着更新"


def test_set_click_through_can_be_toggled_at_runtime(app):
    """托盘菜单里切换穿透后，窗口要真的能接鼠标事件。

    没关掉 WA_TransparentForMouseEvents 时窗口收不到点击，用户会以为「拖不动」；
    关掉之后也必须补设截图亲和性，否则下一次截图会把卡片读成游戏面板。
    """
    win = WindowInfo(0, "test", 0, 0, 2560, 1440)
    card = ReportCard()
    card.set_data(DATA)
    overlay = Overlay(card, win, click_through=True, visible=False)

    assert overlay.click_through is True
    overlay.set_click_through(False)
    assert overlay.click_through is False
    assert overlay.testAttribute(Qt.WA_TransparentForMouseEvents) is False
    overlay.set_click_through(True)
    assert overlay.click_through is True
    assert overlay.testAttribute(Qt.WA_TransparentForMouseEvents) is True


def test_set_visible_user_follows_requested_state(app):
    """按「目标状态」设可见性，而不是取反。托盘勾选与实际状态不能各说各话。"""
    win = WindowInfo(0, "test", 0, 0, 2560, 1440)
    card = ReportCard()
    card.set_data(DATA)
    overlay = Overlay(card, win, visible=False)

    assert overlay.set_visible_user(False) is False
    assert overlay.set_visible_user(False) is False   # 幂等，不会翻回来
    assert overlay.toggle_visible() is True           # 从「用户藏起」翻到显示


def test_card_draws_empty_state_when_everyone_is_vetoed(app):
    """全部角色被否决时不能留一块空白：要写一行「没有角色推荐这件」。

    空白最难解释——用户会以为识别失败或者卡片被裁掉了。
    """
    from dataclasses import replace

    from hsr_overlay.overlay import EMPTY_H

    report = replace(_report(3), top=(), vetoed=99)
    card = ReportCard()
    card.set_data(DATA)
    card.show_report(report)
    assert card.height() == card._measure()
    # 空态也要留出一行的位置，否则高度只差一行的「无内容」卡片看起来像被截断
    assert card.height() >= EMPTY_H
    card.grab()  # 真画一遍：空列表 + 「已排除」角标不能把绘制打崩


def test_page_hidden_hides_the_whole_overlay(app, monkeypatch):
    """不在背包-遗器页 → 整块浮层藏起来，而不是挂一块空卡片。

    以前的行为是把卡片内容换成一行「不在背包/遗器页」，窗口本身还在：
    站在地图、光锥页、角色详情页时屏幕上一直挂着一块占地方的空卡片。
    """
    import hsr_overlay.overlay as ov

    monkeypatch.setattr(ov, "is_foreground", lambda w: True)
    win = WindowInfo(0, "test", 0, 0, 2560, 1440)
    card = ReportCard()
    card.set_data(DATA)
    overlay = Overlay(card, win, visible=False)
    overlay.show()
    app.processEvents()
    assert overlay.isVisible()

    overlay.set_page_hidden(True)
    app.processEvents()
    assert overlay.isVisible() is False, "不在遗器页时浮层整个要藏起来"

    overlay.set_page_hidden(False)
    app.processEvents()
    assert overlay.isVisible() is True, "回到遗器页要自动放出来"

    # 幂等：重复同状态的调用不许翻来翻去
    overlay.set_page_hidden(False)
    app.processEvents()
    assert overlay.isVisible() is True


def test_page_hidden_respects_user_hidden(app, monkeypatch):
    """用户按 F9 自己藏了之后，门控不许抢着把浮层弹出来。"""
    import hsr_overlay.overlay as ov

    monkeypatch.setattr(ov, "is_foreground", lambda w: True)
    win = WindowInfo(0, "test", 0, 0, 2560, 1440)
    card = ReportCard()
    card.set_data(DATA)
    overlay = Overlay(card, win, visible=False)
    overlay.show()
    overlay.set_visible_user(False)
    app.processEvents()
    assert overlay.isVisible() is False

    overlay.set_page_hidden(True)
    overlay.set_page_hidden(False)
    app.processEvents()
    assert overlay.isVisible() is False, "用户藏起时门控不能抢着显示"

    overlay.set_visible_user(True)
    app.processEvents()
    assert overlay.isVisible() is True


def test_track_keeps_overlay_hidden_while_off_page(app, monkeypatch):
    """_track 轮询也要遵守页面状态：不在遗器页时不能每 200ms 弹回来。"""
    import hsr_overlay.overlay as ov

    monkeypatch.setattr(ov, "is_foreground", lambda w: True)
    win = WindowInfo(0, "test", 0, 0, 2560, 1440)
    card = ReportCard()
    card.set_data(DATA)
    overlay = Overlay(card, win, visible=False)
    overlay.show()
    overlay.set_page_hidden(True)
    overlay._track()
    app.processEvents()
    assert overlay.isVisible() is False

    overlay.set_page_hidden(False)
    overlay._track()
    app.processEvents()
    assert overlay.isVisible() is True


def test_worker_emits_page_hidden_on_gate_flip(app, monkeypatch):
    """门控判定翻转时 worker 要发 page_hidden，且只在翻转那下发一次。"""
    import hsr_overlay.monitor as mon_mod
    from hsr_overlay.monitor import Monitor
    from hsr_overlay.overlay import MonitorWorker
    from hsr_overlay.parse import ParsedPanel

    # 门控要配了 layout 才生效（没配 = 一律放行），这里给一条真实的门控框
    from hsr_overlay.locate import Layout

    mon = Monitor(DATA, CHARS.values(), WindowInfo(0, "test", 0, 0, 2560, 1440),
                  layout=Layout(gate=(0.025, 0.0361, 0.0551, 0.0493), motion=[]))
    monkeypatch.setattr(mon_mod, "is_foreground", lambda w: True)
    monkeypatch.setattr(mon, "_capture", lambda: np.zeros((1440, 2560, 3), np.uint8))
    monkeypatch.setattr(mon, "_read", lambda f: (ParsedPanel(), 0.0))

    worker = MonitorWorker(mon, interval=0.01)
    events: list[bool] = []
    worker.page_hidden.connect(events.append)

    for _ in range(mon.gate_miss_after):
        mon.poll()
    assert mon.gate_blocked is True
    worker._emit_page_state()
    worker._emit_page_state()          # 同状态再调一次不该重复发
    assert events == [True]

    mon._gate_miss = 0
    mon.gate_blocked = False
    worker._emit_page_state()
    assert events == [True, False]
    worker.stop()
