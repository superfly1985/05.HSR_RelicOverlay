"""显示层格式化：词条短名。

「角色适配」一行只有 440px，要排 4 个「词条+1」，必须用两字短名。这里锁死
转换规则，避免以后加词条时悄悄出现「虚数属性伤害提高+1」把一行撑爆。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hsr_overlay.format import format_value, short_prop
from hsr_overlay.game_data import load_game_data

DATA_DIR = Path(__file__).resolve().parents[1] / "data"

if not (DATA_DIR / "affix_names.json").exists():  # pragma: no cover
    pytest.skip("缺少本地数据，先跑 scripts/bootstrap_data.py", allow_module_level=True)

DATA = load_game_data(DATA_DIR)


@pytest.mark.parametrize(
    ("prop", "expect"),
    [
        ("CriticalChanceBase", "暴率"),
        ("CriticalDamageBase", "暴伤"),
        ("SpeedDelta", "速度"),
        ("BreakDamageAddedRatioBase", "击破"),
        ("StatusProbabilityBase", "命中"),
        ("StatusResistanceBase", "抵抗"),
        ("SPRatioBase", "充能"),
        ("HealRatioBase", "治疗"),
        ("FireAddedRatio", "火伤"),
        ("QuantumAddedRatio", "量子"),
        ("ImaginaryAddedRatio", "虚数"),
        # 生命/攻击/防御分固定值与百分比：短名带 % 才不会一行出现两个「生命」
        ("HPDelta", "生命"),
        ("HPAddedRatio", "生命%"),
        ("AttackDelta", "攻击"),
        ("DefenceAddedRatio", "防御%"),
    ],
)
def test_short_prop(prop, expect):
    assert short_prop(DATA, prop) == expect


def test_value_display_truncates_like_game():
    """游戏面板对数值是截断不是四舍五入，显示规则必须一致。"""
    assert format_value(DATA, "CriticalChanceBase", 0.03456) == "3.4%"
    assert format_value(DATA, "AttackDelta", 56.9) == "56"
