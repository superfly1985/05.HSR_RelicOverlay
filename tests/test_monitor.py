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
