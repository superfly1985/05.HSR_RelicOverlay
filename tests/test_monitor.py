"""监控循环测试：用真实截图回放，验证去重与结果组装。

依赖实机截图（captures/ 不入库）和 OCR 引擎，缺任一项自动跳过。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hsr_overlay.capture import WindowInfo

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
FRAME = ROOT / "captures" / "frame_game.png"


def _ready() -> tuple[bool, str]:
    if not (DATA_DIR / "layout.json").is_file():
        return False, "缺少 data/，需先运行 scripts/bootstrap_data.py"
    if not FRAME.is_file():
        return False, "缺少实机截图 captures/frame_game.png"
    try:
        import rapidocr_onnxruntime  # noqa: F401
    except ImportError:
        return False, "未安装 OCR 引擎"
    try:
        import cv2  # noqa: F401
    except ImportError:
        return False, "未安装 opencv-python"
    return True, ""


_ok, _reason = _ready()
pytestmark = pytest.mark.skipif(not _ok, reason=_reason)


@pytest.fixture(scope="module")
def monitor():
    from hsr_overlay.game_data import load_game_data
    from hsr_overlay.locate import load_layout
    from hsr_overlay.monitor import Monitor

    data = load_game_data(DATA_DIR)
    win = WindowInfo(hwnd=0, title="test", left=0, top=0, width=2560, height=1440)
    return Monitor(data, _stub_chars(data), win, layout=load_layout(DATA_DIR), top_n=5)


def _stub_chars(data):
    """用真实权重表，避免测试依赖 characters.json 之外的东西。"""
    from hsr_overlay.cli import load_chars

    return load_chars(DATA_DIR).values()


def test_first_poll_returns_report(monitor):
    report = monitor.poll_file(FRAME)
    assert report is not None
    assert report.relic.slot == "2"
    assert report.relic.level == 0
    assert len(report.top) == 5
    assert report.top[0].total >= report.top[-1].total
    assert report.elapsed_ms > 0
    assert monitor.seen == 1


def test_same_relic_reported_once(monitor):
    """同一件遗器重复轮询不应重复上报（翻页时画面会连续变化好几帧）。"""
    assert monitor.poll_file(FRAME) is None
    assert monitor.seen == 1


def test_reset_allows_repeat(monitor):
    monitor.reset()
    assert monitor.poll_file(FRAME) is not None
    assert monitor.seen == 2


# ---------------------------------------------------------------- 掩膜与前台判断


def test_blank_mask_clears_exactly_the_card_rect(monitor):
    """浮层盖在画面上时，那块像素必须涂黑，其余像素一个都不能动。

    半透明窗口拿不到 WDA_EXCLUDEFROMCAPTURE（对 WS_EX_LAYERED 直接返回 FALSE），
    所以浮层一定会在截图里露出来；不涂黑的话 OCR 会把卡片上的「手部 +0」
    「攻击力 56」当成游戏面板读走，主词条校验必然失败。
    """
    import numpy as np

    frame = np.full((1440, 2560, 3), 200, dtype=np.uint8)
    rect = (1842, 864, 545, 368)  # 屏幕物理坐标
    original = monitor.mask_rect
    monitor.mask_rect = lambda: rect
    try:
        monitor._blank_mask(frame)
    finally:
        monitor.mask_rect = original

    assert frame[864:864 + 368, 1842:1842 + 545].max() == 0, "卡片区没被涂黑"
    # 边界外一格必须原样：少涂会漏字，多涂会把词条吃掉
    assert frame[863, 1842].tolist() == [200, 200, 200]
    assert frame[1232, 1842].tolist() == [200, 200, 200]
    assert frame[900, 1841].tolist() == [200, 200, 200]
    assert frame[900, 2387].tolist() == [200, 200, 200]


def test_blank_mask_clips_to_frame(monitor):
    """卡片贴在窗口边缘时矩形会伸出帧外，不能反向索引把数组搞乱。"""
    import numpy as np

    frame = np.full((720, 1280, 3), 200, dtype=np.uint8)
    original = monitor.mask_rect
    monitor.mask_rect = lambda: (1200, 600, 400, 400)  # 右下角外溢
    try:
        monitor._blank_mask(frame)
    finally:
        monitor.mask_rect = original

    assert frame[600:, 1200:].max() == 0
    assert frame[599, 1200].tolist() == [200, 200, 200]


def test_no_mask_means_frame_untouched(monitor):
    """没挂掩膜（亲和性生效，或纯离线回放）时不许改像素。"""
    import numpy as np

    frame = np.full((720, 1280, 3), 200, dtype=np.uint8)
    assert monitor.mask_rect is None
    monitor._blank_mask(frame)
    assert frame.min() == 200


def test_poll_skips_capture_when_game_not_foreground(monitor, monkeypatch):
    """游戏不在前台时抓到的是别的窗口，必然识别失败。

    之前这些帧还会被 --save-fail 存下来，fail/ 里一半是桌面截图，排查时反而
    更费劲。直接跳过：省一次 OCR，也不污染失败样本。
    """
    import hsr_overlay.monitor as m

    grabbed = []
    monkeypatch.setattr(m, "is_foreground", lambda win: False)
    monkeypatch.setattr(m, "grab", lambda rect: grabbed.append(rect))
    assert monitor.poll() is None
    assert grabbed == [], "不在前台还去抓帧"
