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


# 「角色适配」一行里要塞 4~5 个词条标记，全名放不下（暴击伤害+1 一条就要 70px）。
# 这里只做显示用的压缩，不改任何数据：4 字 → 2 字，属性伤害 → X伤。
SHORT_NAMES = {
    "攻击力": "攻击",
    "生命值": "生命",
    "防御力": "防御",
    "暴击率": "暴率",
    "暴击伤害": "暴伤",
    "速度": "速度",
    "击破特攻": "击破",
    "效果命中": "命中",
    "效果抵抗": "抵抗",
    "能量恢复效率": "充能",
    "治疗量加成": "治疗",
}

ELEMENT_SHORT = {
    "物理": "物伤", "火": "火伤", "冰": "冰伤", "雷": "雷伤",
    "风": "风伤", "量子": "量子", "虚数": "虚数",
}


def short_prop(data: GameData, prop: str) -> str:
    """词条短名，供窄列排版使用。

    生命/攻击/防御 同时存在「百分比」和「固定值」两种（HPAddedRatio vs HPDelta），
    短名若都一样，「角色适配」一行里会出现两个 生命+1，分不清是哪个。这里给
    百分比版本加 % 后缀，和游戏面板的写法一致。
    """
    full = format_prop(data, prop)
    info = data.affix_names.get(prop)
    if full in SHORT_NAMES:
        short = SHORT_NAMES[full]
        if info is not None and info.percent and full in ("攻击力", "生命值", "防御力"):
            return short + "%"
        return short
    if full.endswith("属性伤害提高"):
        elem = full[: -len("属性伤害提高")]
        if elem in ELEMENT_SHORT:
            return ELEMENT_SHORT[elem]
        return elem + "伤"
    return full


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
