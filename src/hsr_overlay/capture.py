"""定位并截取游戏窗口。

只用 Win32 API（ctypes）和 mss，不注入、不读游戏内存、不碰游戏文件。
窗口尺寸用 DWM 的扩展边框，否则无边框窗口模式会多算一圈透明边。
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass

GAME_TITLE_HINTS = ("星穹铁道", "Star Rail", "崩坏", "Honkai")

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_dwm = ctypes.WinDLL("dwmapi", use_last_error=True)

DWMWA_EXTENDED_FRAME_BOUNDS = 9


class WindowNotFound(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class WindowInfo:
    hwnd: int
    title: str
    left: int
    top: int
    width: int
    height: int

    def to_rect(self) -> dict[str, int]:
        return {"left": self.left, "top": self.top, "width": self.width, "height": self.height}


def _window_title(hwnd: int) -> str:
    length = _user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    _user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def _extended_frame(hwnd: int) -> tuple[int, int, int, int]:
    rect = wintypes.RECT()
    result = _dwm.DwmGetWindowAttribute(
        wintypes.HWND(hwnd),
        DWMWA_EXTENDED_FRAME_BOUNDS,
        ctypes.byref(rect),
        ctypes.sizeof(rect),
    )
    if result == 0:
        return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top
    rect = wintypes.RECT()
    if not _user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
        raise ctypes.WinError(ctypes.get_last_error())
    return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top


def list_windows() -> list[WindowInfo]:
    """列出所有可见窗口，按面积降序（游戏窗口通常最大）。"""
    found: list[WindowInfo] = []
    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def callback(hwnd: int, _lparam: int) -> bool:
        if not _user32.IsWindowVisible(hwnd):
            return True
        title = _window_title(hwnd)
        if not title.strip():
            return True
        try:
            left, top, width, height = _extended_frame(hwnd)
        except OSError:
            return True
        if width < 320 or height < 240:
            return True
        found.append(WindowInfo(hwnd, title, left, top, width, height))
        return True

    _user32.EnumWindows(enum_proc(callback), 0)
    found.sort(key=lambda w: w.width * w.height, reverse=True)
    return found


def find_game_window(hints: tuple[str, ...] = GAME_TITLE_HINTS) -> WindowInfo:
    """按标题关键词找游戏窗口。找不到时抛出，并附上可见窗口清单便于排查。"""
    windows = list_windows()
    for win in windows:
        if any(h.lower() in win.title.lower() for h in hints):
            return win
    listing = "\n".join(f"  {w.width}x{w.height}  {w.title}" for w in windows[:12])
    raise WindowNotFound(
        "没找到游戏窗口。当前可见窗口：\n" + (listing or "  （无）")
        + "\n可用 --title 指定标题关键词，或确认游戏不是最小化状态。"
    )


def grab(rect: dict[str, int]):
    """按矩形区域截图，返回 BGR ndarray（mss 给的是 BGRA）。"""
    import mss  # noqa: PLC0415 延迟导入：无截图需求时不依赖
    import numpy as np  # noqa: PLC0415

    with mss.mss() as sct:
        shot = sct.grab(rect)
        return np.array(shot)[:, :, :3]


def grab_window(win: WindowInfo | None = None, hints: tuple[str, ...] = GAME_TITLE_HINTS):
    win = win or find_game_window(hints)
    return grab(win.to_rect())
