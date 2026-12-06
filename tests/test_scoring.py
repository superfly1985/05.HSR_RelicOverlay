"""打分引擎的公式正确性测试。

用人工构造的假数据手算期望值，不依赖真实游戏数值——
这样公式对不对可以独立验证，真实数值的校准是另一件事。
"""

from __future__ import annotations

import pytest

from hsr_overlay.models import CharacterScore, Relic, RollSpec, SubStat
from hsr_overlay.scoring import score_relic, rank_relic, MissingRollSpec

ROLLS = {
    "CriticalChanceBase": RollSpec(base=1.5, step=0.1),
    "CriticalDamageBase": RollSpec(base=3.0, step=0.2),
}

RELIC = Relic(
    relic_id="r1",
    slot="3",
    set_id="test_set",
    level=15,
    rarity=5,
    main_key="CriticalChanceBase",
    main_value=32.4,
    substats=[
        SubStat("CriticalChanceBase", 3.0),
        SubStat("CriticalDamageBase", 6.0),
    ],
)

CRIT_CHAR = CharacterScore(
    char_id="1001",
    main={"3": {"CriticalChanceBase": 1.0}},
    weight={"CriticalChanceBase": 1.0, "CriticalDamageBase": 1.0},
    max_sub=10.0,
    name="暴击角色",
)


def test_full_score_hand_calculated():
    """main = 16/16 * 1 = 1.0；sub_raw = 3/1.5 + 6/3 = 4.0；
    sub = 4/10 = 0.4；total = 0.5*1.0 + 0.5*0.4 = 0.7"""
    result = score_relic(RELIC, CRIT_CHAR, ROLLS)
    assert result.main_part == pytest.approx(1.0)
    assert result.sub_part == pytest.approx(0.4)
    assert result.total == pytest.approx(0.7)
    assert result.percent == 70.0


def test_unwanted_stat_skipped_without_roll_spec():
    """角色不吃暴击率时，不应因缺少该词条的 roll 规格而报错。"""
    cd_only = CharacterScore(
        char_id="1002",
        main={"3": {"CriticalDamageBase": 1.0}},
        weight={"CriticalDamageBase": 1.0},
        max_sub=10.0,
    )
    result = score_relic(RELIC, cd_only, {"CriticalDamageBase": RollSpec(3.0, 0.2)})
    assert result.sub_part == pytest.approx(2.0 / 10.0)


def test_missing_roll_spec_raises():
    with pytest.raises(MissingRollSpec):
        score_relic(RELIC, CRIT_CHAR, {})


def test_rank_orders_descending():
    weak = CharacterScore(
        char_id="1003",
        main={"3": {"CriticalDamageBase": 0.5}},
        weight={"CriticalDamageBase": 1.0},
        max_sub=10.0,
        name="弱适配",
    )
    ranked = rank_relic(RELIC, [weak, CRIT_CHAR], ROLLS, top_n=5)
    assert ranked[0].char_id == "1001"
    assert ranked[0].total > ranked[1].total
