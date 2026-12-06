"""词条显示格式化。

CLI 和浮层都要用同一套显示规则，所以单独成模块，两边都依赖它而不是互相依赖。
"""

from __future__ import annotations

import math

from .game_data import GameData

SLOT_NAMES = {
    "1": "头部", "2": "手部", "3": "躯干",
    "4": "脚部", "5": "位面球", "6": "连结绳",
}


def format_prop(data: GameData, prop: str) -> str:
    info = data.affix_names.get(prop)
    return info.name if info else prop


def format_value(data: GameData, prop: str, value: float) -> str:
    """按**游戏 UI 的显示规则**格式化，不是按数学四舍五入。

    游戏对词条数值一律截断而非四舍五入：3.456% 显示 3.4%，3.888% 显示 3.8%。
    用 .1f 会得到 3.5% / 3.9%，跟屏幕上看到的不一致，会让人以为识别错了。
    flat 类同理：56.448 显示 56；只有速度这种小数值保留一位小数。
    """
    info = data.affix_names.get(prop)
    if info and info.percent:
        return f"{math.floor(value * 1000) / 10:.1f}%"
    if value >= 10:
        return str(math.floor(value))
    return f"{math.floor(value * 10) / 10:.1f}"


def slot_name(slot: str) -> str:
    return SLOT_NAMES.get(slot, f"部位{slot}")
