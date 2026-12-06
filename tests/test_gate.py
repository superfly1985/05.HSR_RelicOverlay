"""页面门控与文字区签名的测试。

两条判据的取舍方向相反，测试也要分开钉住：

- 门控挡的是「在别的页面白跑 OCR」，判错成「不在」会**永久不识别**，所以
  它的错误必须偏向「放行」。测试只保证：有图标 → 放行，明显没有 → 拦。
- 签名挡的是「没换件却重识别」与「换件了却不识别」，后者更严重。测试要同时
  钉住两边：框外的动画不能触发，框内一个数字的变化必须触发。
"""

from __future__ import annotations

import numpy as np
import pytest

from hsr_overlay.gate import (
    AMBER_HI,
    AMBER_LO,
    CHANGE_MIN_MOTION,
    SAME_TOLERANCE_MOTION,
    in_relic_bag,
    region_signatures,
    signature_diff,
)
from hsr_overlay.locate import Layout, load_layout

# 与 data/layout.json 同源的门控与侦测框（2560×1440 实测）
# 门控框 = 左上角「背包」图标 +「背包」「遗器」两行的合并区，不是只框图标：
# 只框图标时，光标压上去米黄占比就掉，一次没换件的鼠标移动会换来一次重识别。
GATE = (0.025, 0.0361, 0.0551, 0.0493)
MOTION = (
    (0.72, 0.098, 0.18, 0.057),     # 遗器名标题
    (0.735, 0.266, 0.068, 0.089),   # 部位 + 等级
    (0.75, 0.358, 0.21, 0.238),     # 词条 + 套装名
)
SHAPE = (1440, 2560)


def black_frame(with_icon: bool = True) -> np.ndarray:
    frame = np.zeros((*SHAPE, 3), np.uint8)
    if with_icon:
        x0, y0, x1, y1 = Layout.box_px(GATE, SHAPE)
        amber = np.array([163, 219, 232], np.uint8)  # BGR：米黄
        frame[y0:y1, x0:x1] = amber
    return frame


def glyph() -> np.ndarray:
    """合成一个「两字」字形模板：两块实心，中间留缝，其中一块带缺口。

    真机上的 data/gate_tab.png 是「遗器」两字的截屏，测试不能依赖它（截屏
    不入库），所以这里只要形状足够特殊、能验证「亮度无关 / 遮挡容忍 / 异字
    拒绝」这三件事即可。
    """
    t = np.zeros((28, 60), np.uint8)
    t[2:26, 2:26] = 235
    t[2:26, 34:58] = 235
    t[12:16, :] = 0
    t[5:9, 6:18] = 0
    return t


def page_frame(tpl: np.ndarray, glyph_gray: int = 235,
               cursor: tuple[int, int, int, int] | None = None) -> np.ndarray:
    """拼一张「背包-遗器页」左上角：左边米黄图标 + 右边白字。"""
    frame = np.zeros((*SHAPE, 3), np.uint8)
    frame[:] = 25
    x0, y0, x1, y1 = Layout.box_px(GATE, SHAPE)
    frame[y0 + 4 : y0 + 68, x0 + 2 : x0 + 48] = np.array([163, 219, 232], np.uint8)
    mask = np.zeros((y1 - y0, x1 - x0), bool)
    h, w = tpl.shape
    mask[30 : 30 + h, 70 : 70 + w] = tpl > 0
    frame[y0:y1, x0:x1][mask] = glyph_gray
    if cursor is not None:
        cy0, cy1, cx0, cx1 = cursor
        frame[cy0:cy1, cx0:cx1] = 250
    return frame


def test_gate_passes_when_bag_icon_is_there():
    layout = Layout(gate=GATE, motion=MOTION)
    assert in_relic_bag(black_frame(), layout.gate_box(SHAPE)) is True


def test_gate_blocks_when_icon_is_missing():
    """战斗/地图/对话界面，左上角是空的或纯背景。"""
    layout = Layout(gate=GATE, motion=MOTION)
    frame = black_frame(with_icon=False)
    assert in_relic_bag(frame, layout.gate_box(SHAPE)) is False


def test_gate_without_configured_box_never_blocks():
    """没配门控区 = 老行为，绝不能因为缺配置把玩家挡在门外。"""
    assert in_relic_bag(np.zeros((*SHAPE, 3), np.uint8), None) is True


def test_gate_accepts_the_real_page_palette():
    """图标是米黄实心块，配色的边界值也要算在「在」。"""
    layout = Layout(gate=GATE, motion=MOTION)
    frame = np.zeros((*SHAPE, 3), np.uint8)
    x0, y0, x1, y1 = Layout.box_px(GATE, SHAPE)
    for bgr in ([163, 219, 232], [140, 200, 230], [200, 235, 245]):
        frame[y0:y1, x0:x1] = np.array(bgr, np.uint8)
        assert in_relic_bag(frame, layout.gate_box(SHAPE)) is True, bgr


def test_gate_needs_the_glyph_not_just_the_amber_block():
    """米黄实心块在、字不在 → 不是遗器页（光锥/材料页的图标也是米黄）。

    这一条是「背包 + 遗器 文字材质特征」的底线：原来只数米黄像素，光锥页
    也会被放行，于是白跑一次 OCR，再靠「读不出来」把卡片清掉。
    """
    layout = Layout(gate=GATE, motion=MOTION)
    amber_only = black_frame()
    assert in_relic_bag(amber_only, layout.gate_box(SHAPE), glyph()) is False
    tpl = glyph()
    assert in_relic_bag(page_frame(tpl), layout.gate_box(SHAPE), tpl) is True


def test_gate_glyph_ignores_brightness_and_a_cursor_over_the_icon():
    """鼠标压住图标、悬停把标签提亮，都不能把门控判成「不在」。

    这就是实机反馈的「鼠标经过特征区域触发重新识别」：只数米黄像素时，光标
    压住图标 → 判不在 → 光标移开 → 判在 → `_sig` 已被清空 → 重识别一次。
    """
    layout = Layout(gate=GATE, motion=MOTION)
    tpl = glyph()
    x0, y0, x1, y1 = layout.gate_box(SHAPE)
    assert in_relic_bag(page_frame(tpl, glyph_gray=253), (x0, y0, x1, y1), tpl) is True
    assert in_relic_bag(page_frame(tpl, glyph_gray=217), (x0, y0, x1, y1), tpl) is True
    # 光标整块压在图标上（图标只占框的左上角）
    assert in_relic_bag(page_frame(tpl, cursor=(y0 + 6, y0 + 50, x0 + 4, x0 + 40)),
                        (x0, y0, x1, y1), tpl) is True


def test_gate_rejects_a_different_two_char_line():
    """换了别的两字分类名，字形相关度必须掉到阈值以下。"""
    layout = Layout(gate=GATE, motion=MOTION)
    tpl = glyph()
    other = np.zeros((28, 60), np.uint8)
    other[2:26, 2:40] = 235
    other[2:26, 44:47] = 235
    other[2:26, 50:53] = 235
    other[2:26, 56:59] = 235
    assert in_relic_bag(page_frame(other), layout.gate_box(SHAPE), tpl) is False


def test_gate_glyph_scale_follows_the_frame_width():
    """1080p / 4K 下字形像素尺寸跟着帧宽变，门控不能因此把玩家挡在门外。"""
    import cv2

    layout = Layout(gate=GATE, motion=MOTION)
    tpl = glyph()
    ref = page_frame(tpl)
    for width, height in ((1920, 1080), (3840, 2160)):
        scaled = cv2.resize(ref, (width, height), interpolation=cv2.INTER_AREA)
        box = layout.gate_box(scaled.shape)
        assert in_relic_bag(scaled, box, tpl) is True, (width, height)


def test_shipped_layout_has_gate_and_three_motion_boxes():
    """data/layout.json 是实机校准的结果，两个新字段不能悄悄丢掉。"""
    layout = load_layout("data")
    assert layout.gate is not None
    assert len(layout.motion) == 3
    boxes = layout.motion_boxes(SHAPE)
    assert len(boxes) == 3
    # 词条块必须避开左侧图标列（图标悬停会高亮）
    icon_column_right = int(SHAPE[1] * 0.750)
    assert boxes[2][0] >= icon_column_right


def test_unchanged_frame_gives_zero():
    layout = Layout(gate=GATE, motion=MOTION)
    frame = black_frame()
    sig = region_signatures(frame, layout.motion_boxes(SHAPE))
    assert signature_diff(sig, sig) == 0.0
    assert signature_diff(sig, sig) <= SAME_TOLERANCE_MOTION


def test_animation_outside_the_text_boxes_does_not_trigger():
    """图标列的悬停高亮、锁定/删除图标的微光都在框外，不能推动重识别。

    这是本轮改造的核心：原来整帧签名会被这些局部动画带偏，读好的结果被
    「识别期间画面又变了」丢掉。
    """
    layout = Layout(gate=GATE, motion=MOTION)
    boxes = layout.motion_boxes(SHAPE)
    base = black_frame()

    noisy = base.copy()
    # 图标列：紧贴词条文字左侧，常被鼠标悬停提亮
    noisy[int(SHAPE[0]*0.36):int(SHAPE[0]*0.55), int(SHAPE[1]*0.733):int(SHAPE[1]*0.749)] = 200
    # 锁定 / 删除图标：遗器大图右侧
    noisy[int(SHAPE[0]*0.16):int(SHAPE[0]*0.235), int(SHAPE[1]*0.93):int(SHAPE[1]*0.98)] = 230
    # 遗器大图本体
    noisy[int(SHAPE[0]*0.17):int(SHAPE[0]*0.25),
          int(SHAPE[1]*0.76):int(SHAPE[1]*0.92)] = 120

    diff = signature_diff(region_signatures(base, boxes), region_signatures(noisy, boxes))
    assert diff == 0.0


def test_one_digit_change_inside_the_text_boxes_triggers():
    """换件/强化时哪怕只有一位数字变了，也必须触发重识别。"""
    layout = Layout(gate=GATE, motion=MOTION)
    boxes = layout.motion_boxes(SHAPE)
    base = black_frame()
    changed = base.copy()
    # 词条数值列里一小块（约一个字大小）
    changed[int(SHAPE[0]*0.415):int(SHAPE[0]*0.435), int(SHAPE[1]*0.905):int(SHAPE[1]*0.925)] = 235
    diff = signature_diff(
        region_signatures(base, boxes), region_signatures(changed, boxes)
    )
    assert diff > CHANGE_MIN_MOTION


def test_set_name_change_triggers():
    layout = Layout(gate=GATE, motion=MOTION)
    boxes = layout.motion_boxes(SHAPE)
    base = black_frame()
    changed = base.copy()
    changed[int(SHAPE[0]*0.57):int(SHAPE[0]*0.59),
            int(SHAPE[1]*0.75):int(SHAPE[1]*0.94)] = 235
    assert signature_diff(region_signatures(base, boxes),
                          region_signatures(changed, boxes)) > CHANGE_MIN_MOTION


def test_whole_different_panel_is_far_above_threshold():
    layout = Layout(gate=GATE, motion=MOTION)
    boxes = layout.motion_boxes(SHAPE)
    a = black_frame()
    b = a.copy()
    for x0, y0, x1, y1 in boxes:
        b[y0:y1, x0:x1] = 190
    diff = signature_diff(region_signatures(a, boxes), region_signatures(b, boxes))
    assert diff > 10 * CHANGE_MIN_MOTION


def test_fallback_signature_keeps_the_old_mean_scale():
    """退回整帧签名时用的是平均灰度差，阈值仍是老口径（1.5）。

    两种签名标度不能混用：整帧被压到 48×48，局部变化会被平均成 1~2 个灰度，
    若用「显著变化占比」判会恒为 0，连「帧从 10 变 20」都判不出来。
    """
    from hsr_overlay.locate import frame_signature

    a = np.full((720, 1280, 3), 10, np.uint8)
    b = np.full((720, 1280, 3), 20, np.uint8)
    assert signature_diff(frame_signature(a), frame_signature(b)) == pytest.approx(10.0, abs=1.0)
    assert signature_diff(frame_signature(a), frame_signature(a)) == 0.0


def test_amber_range_actually_covers_the_icon():
    """门控的颜色范围必须落在图标本身的色相上，否则门控会把真页面判成「不在」。"""
    import cv2

    icon_bgr = np.uint8([[[163, 219, 232]]])
    h, s, v = cv2.cvtColor(icon_bgr, cv2.COLOR_BGR2HSV)[0][0]
    assert AMBER_LO[0] <= h <= AMBER_HI[0]
    assert AMBER_LO[1] <= s <= AMBER_HI[1]
    assert AMBER_LO[2] <= v <= AMBER_HI[2]


# ---------------------------------------------------------------- 接进主循环


def _bare_monitor(layout: Layout, **kwargs):
    from hsr_overlay.game_data import GameData
    from hsr_overlay.monitor import Monitor

    data = GameData(rolls={}, main_affixes={}, affix_names={},
                    characters={}, relic_sets={})
    win = __import__("hsr_overlay.capture", fromlist=["WindowInfo"]).WindowInfo(
        0, "test", 0, 0, SHAPE[1], SHAPE[0]
    )
    return Monitor(data, [], win, layout=layout, settle=0, recheck=False, **kwargs)


def _panel():
    """一件读得出来的遗器，用于走通「读成功 → 指纹去重」这条主路。"""
    from hsr_overlay.models import Relic
    from hsr_overlay.parse import ParsedPanel

    relic = Relic(relic_id="r1", slot="4", set_id="129", level=0, rarity=5,
                  main_key="SpeedDelta", main_value=2.0)
    return ParsedPanel(relic=relic, slot="4", set_name="闪耀功勋的魔法少女",
                       level=0, warnings=[])


def test_monitor_never_reads_outside_the_bag_page(monkeypatch):
    """不在背包页 → 一次 OCR 都不跑，这是门控存在的全部意义。

    原来的行为是「读一遍再失败」，站在地图或战斗里每 0.3 秒一次 245ms 的 OCR，
    日志刷满「面板不在」。判「离开」要连续几轮：一次抖动（光标扫过左上角）
    不该清卡片、更不该在光标移开后重读一遍。
    """
    import hsr_overlay.monitor as mon_mod

    mon = _bare_monitor(Layout(gate=GATE, motion=MOTION))
    reads: list[object] = []
    monkeypatch.setattr(mon_mod, "is_foreground", lambda w: True)
    monkeypatch.setattr(mon, "_capture", lambda: black_frame(with_icon=False))
    from hsr_overlay.parse import ParsedPanel

    monkeypatch.setattr(mon, "_read", lambda f: reads.append(f) or (ParsedPanel(), 0.0))

    for _ in range(mon.gate_miss_after):
        assert mon.poll() is None
    assert reads == [], "门控拦下了就不该读"
    assert mon.present is False
    assert "背包" in mon.last_note


def test_monitor_reads_on_the_bag_page(monkeypatch):
    """同一套代码，图标在就照常走识别——门控不能顺手把真页面也挡掉。"""
    import hsr_overlay.monitor as mon_mod

    mon = _bare_monitor(Layout(gate=GATE, motion=MOTION))
    reads: list[object] = []
    monkeypatch.setattr(mon_mod, "is_foreground", lambda w: True)
    monkeypatch.setattr(mon, "_capture", lambda: black_frame())
    from hsr_overlay.parse import ParsedPanel

    monkeypatch.setattr(mon, "_read", lambda f: reads.append(f) or (ParsedPanel(), 0.0))

    mon.poll()
    assert len(reads) == 1


def test_gate_can_be_turned_off_after_a_false_block(monkeypatch):
    """门控判错时的唯一出路：用户从托盘关掉它，立刻就恢复识别。"""
    import hsr_overlay.monitor as mon_mod

    mon = _bare_monitor(Layout(gate=GATE, motion=MOTION), page_gate=False)
    reads: list[object] = []
    monkeypatch.setattr(mon_mod, "is_foreground", lambda w: True)
    monkeypatch.setattr(mon, "_capture", lambda: black_frame(with_icon=False))
    from hsr_overlay.parse import ParsedPanel

    monkeypatch.setattr(mon, "_read", lambda f: reads.append(f) or (ParsedPanel(), 0.0))

    mon.poll()
    assert len(reads) == 1, "关掉门控后，即使没有图标也要读"


def test_gate_blip_does_not_cause_a_reread(monkeypatch):
    """光标扫过左上角：门控抖一下不算离开，同一件遗器一次都不重读。"""
    import hsr_overlay.monitor as mon_mod
    from hsr_overlay.parse import ParsedPanel

    tpl = glyph()
    mon = _bare_monitor(Layout(gate=GATE, motion=MOTION), gate_template=tpl)
    good = page_frame(tpl)
    reads: list[object] = []
    frames = {"now": good}
    monkeypatch.setattr(mon_mod, "is_foreground", lambda w: True)
    monkeypatch.setattr(mon, "_capture", lambda: frames["now"])
    monkeypatch.setattr(mon, "_read", lambda f: reads.append(f) or (_panel(), 0.0))

    assert mon.poll() is not None
    assert len(reads) == 1
    # 光标压住图标 → 门控抖两下（少于 gate_miss_after）
    frames["now"] = page_frame(tpl, cursor=(60, 100, 66, 106))
    mon.poll()
    assert mon.present is not False, "抖一下不该把卡片清成空态"
    frames["now"] = page_frame(tpl, cursor=(62, 102, 68, 108))
    mon.poll()
    # 光标移开，同一件遗器：没有新内容，不该再读
    frames["now"] = good
    mon.poll()
    assert len(reads) == 1, "没换件，重读了一次"


def test_leaving_the_page_and_coming_back_reads_once(monkeypatch):
    """真离开页面（卡片已被清空）后回来，补读一次就够，不能每轮都读。"""
    import hsr_overlay.monitor as mon_mod
    from hsr_overlay.parse import ParsedPanel

    tpl = glyph()
    mon = _bare_monitor(Layout(gate=GATE, motion=MOTION), gate_template=tpl)
    good = page_frame(tpl)
    away = black_frame(with_icon=False)
    reads: list[object] = []
    frames = {"now": good}
    monkeypatch.setattr(mon_mod, "is_foreground", lambda w: True)
    monkeypatch.setattr(mon, "_capture", lambda: frames["now"])
    monkeypatch.setattr(mon, "_read", lambda f: reads.append(f) or (_panel(), 0.0))

    assert mon.poll() is not None
    assert len(reads) == 1
    frames["now"] = away
    for _ in range(mon.gate_miss_after):
        mon.poll()
    assert mon.present is False
    frames["now"] = good
    mon.poll()
    assert len(reads) == 2, "回到页面要补读一次"
    mon.poll()
    assert len(reads) == 2, "同一件遗器不该反复读"
