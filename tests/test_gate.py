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
GATE = (0.026, 0.039, 0.0192, 0.0456)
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


def test_monitor_never_reads_outside_the_bag_page(monkeypatch):
    """不在背包页 → 一次 OCR 都不跑，这是门控存在的全部意义。

    原来的行为是「读一遍再失败」，站在地图或战斗里每 0.3 秒一次 245ms 的 OCR，
    日志刷满「面板不在」。
    """
    import hsr_overlay.monitor as mon_mod

    mon = _bare_monitor(Layout(gate=GATE, motion=MOTION))
    reads: list[object] = []
    monkeypatch.setattr(mon_mod, "is_foreground", lambda w: True)
    monkeypatch.setattr(mon, "_capture", lambda: black_frame(with_icon=False))
    from hsr_overlay.parse import ParsedPanel

    monkeypatch.setattr(mon, "_read", lambda f: reads.append(f) or (ParsedPanel(), 0.0))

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
