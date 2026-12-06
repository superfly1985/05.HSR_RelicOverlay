"""词条配色测试。

用户的要求是「按大类分色、同一大类里细分微调」。这里锁三件事：
1. 大类 → 颜色稳定（改了会被发现，因为浮层的可读性依赖这套色）
2. 同一大类的百分比比固定值更深（攻击力% 深红、攻击力 浅红）
3. 相邻易混的两对必须真的不同：暴击率/暴击伤害、防御蓝/冰蓝
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hsr_overlay.game_data import load_game_data
from hsr_overlay.theme import FALLBACK, luminance, stat_color

DATA_DIR = Path(__file__).resolve().parents[1] / "data"

if not (DATA_DIR / "affix_names.json").exists():  # pragma: no cover
    pytest.skip("缺少本地数据，先跑 scripts/bootstrap_data.py", allow_module_level=True)

DATA = load_game_data(DATA_DIR)


@pytest.mark.parametrize(
    ("prop", "expect"),
    [
        ("CriticalChanceBase", "#FB923C"),   # 暴击率 橙
        ("CriticalDamageBase", "#FBBF24"),   # 暴击伤害 橙黄
        ("AttackAddedRatio", "#F87171"),     # 攻击力% 红
        ("AttackDelta", "#FCA5A5"),          # 攻击力 浅红
        ("HPAddedRatio", "#4ADE80"),
        ("HPDelta", "#86EFAC"),
        ("DefenceAddedRatio", "#60A5FA"),
        ("DefenceDelta", "#93C5FD"),
        ("SpeedDelta", "#22D3EE"),
        ("BreakDamageAddedRatioBase", "#C084FC"),
        ("StatusProbabilityBase", "#F472B6"),
        ("StatusResistanceBase", "#818CF8"),
        ("SPRatioBase", "#A3E635"),
        ("HealRatioBase", "#2DD4BF"),
        ("FireAddedRatio", "#FF6B5A"),
        ("IceAddedRatio", "#7DD3FC"),
    ],
)
def test_stat_color_table(prop, expect):
    assert stat_color(DATA, prop) == expect


def test_percent_is_deeper_than_flat():
    """同一大类的百分比要比固定值暗一档：面板上「生命 3.4%」和「生命 56」
    只差一个 % 号，靠明度差才一眼分得开。"""
    for pct, flat in [
        ("AttackAddedRatio", "AttackDelta"),
        ("HPAddedRatio", "HPDelta"),
        ("DefenceAddedRatio", "DefenceDelta"),
    ]:
        assert luminance(stat_color(DATA, pct)) < luminance(stat_color(DATA, flat)), (
            f"{pct} 应该比 {flat} 更深"
        )


def test_crit_pair_is_close_but_distinct():
    """暴率橙 / 暴伤橙黄：同一暖色家族，但必须能分出两行。"""
    rate = stat_color(DATA, "CriticalChanceBase")
    dmg = stat_color(DATA, "CriticalDamageBase")
    assert rate != dmg
    assert abs(luminance(rate) - luminance(dmg)) < 0.12, "两色差太多就不是一个家族了"


def test_unknown_prop_falls_back_without_crash():
    """以后游戏加了新词条、数据没更新时，不能再画成纯黑看不见。"""
    assert stat_color(DATA, "NotARealProp") == FALLBACK
