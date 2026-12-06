"""打分引擎测试：口径必须与 SRS 原始实现一致。

用贴近真实的数值比例（step/base ≈ 0.125，而不是 SRS 的 0.1），这样
「数值 / base」的近似算法会明显算错，能真正验证枚举 (c, k) 的实现。
真实游戏数值的校验在 test_game_data.py。
"""

from __future__ import annotations

import pytest

from hsr_overlay.game_data import GameData, SnapError
from hsr_overlay.models import AffixInfo, CharacterScore, Relic, RollSpec, SubStat
from hsr_overlay.scoring import MissingRollSpec, rank_relic, score_relic, validate_hits

CR = "CriticalChanceBase"
CD = "CriticalDamageBase"

ROLLS = {
    CR: RollSpec(base=0.02592, step=0.00324, max_hits=5),
    CD: RollSpec(base=0.05184, step=0.00648, max_hits=5),
}
AFFIX_NAMES = {CR: AffixInfo("暴击率", True), CD: AffixInfo("暴击伤害", True)}

DATA = GameData(
    rolls=ROLLS,
    main_affixes={
        "3": {
            CR: {"base": 0.05184, "step": 0.018144},
            CD: {"base": 0.10368, "step": 0.036288},
        }
    },
    affix_names=AFFIX_NAMES,
    characters={"1001": "测试角色"},
    relic_sets={"101": "测试套装"},
)

# 常用合法值
CR_C1 = 0.02592  # c=1, k=0
CR_C2K2 = 0.02592 * 2 + 0.00324 * 2  # c=2, k=2 → 等效 2.2
CD_C2 = 0.05184 * 2
CD_C3 = 0.05184 * 3


def make_relic(subs, main_key=CR, level=15) -> Relic:
    return Relic(
        relic_id="r1",
        slot="3",
        set_id="101",
        level=level,
        rarity=5,
        main_key=main_key,
        main_value=DATA.main_value("3", main_key, level),
        substats=[SubStat(k, v) for k, v in subs],
    )


CRIT_CHAR = CharacterScore(
    char_id="1001",
    main={"3": {CR: 1.0}},
    weight={CR: 1.0, CD: 1.0},
    max_sub=10.0,
    name="暴击角色",
)


def test_main_part_uses_level_over_16():
    """main = (15+1)/16 × 1.0 = 1.0"""
    result = score_relic(make_relic([]), CRIT_CHAR, DATA)
    assert result.main_part == pytest.approx(1.0)
    assert result.total == pytest.approx(0.5)


def test_sub_part_uses_count_plus_tenth_boost():
    """c=2, k=2 → SRS 等效 2 + 0.1×2 = 2.2。

    近似算法会给 2.25（= 0.05832 / 0.02592），差 0.05 —— 这就是修口径的原因。
    """
    result = score_relic(make_relic([(CR, CR_C2K2)]), CRIT_CHAR, DATA)
    assert result.sub_part == pytest.approx(2.2 / 10.0)


def test_multiple_subs_accumulate():
    """CD c=2 → 2.0；CR c=1,k=1 → 1.1；合计 3.1"""
    relic = make_relic([(CD, CD_C2), (CR, CR_C1 + 0.00324)])
    result = score_relic(relic, CRIT_CHAR, DATA)
    assert result.sub_part == pytest.approx(3.1 / 10.0)


def test_unwanted_stat_skipped_without_roll_spec():
    """角色不吃某词条时，缺该词条数值表不应影响打分。"""
    cd_only = CharacterScore(
        char_id="1002", main={"3": {CD: 1.0}}, weight={CD: 1.0}, max_sub=10.0
    )
    relic = make_relic([(CR, CR_C1 * 3), (CD, CD_C2)])
    result = score_relic(relic, cd_only, DATA)
    assert result.sub_part == pytest.approx(2.0 / 10.0)


def test_missing_roll_spec_raises():
    with pytest.raises(MissingRollSpec):
        score_relic(make_relic([(CR, CR_C1)]), CRIT_CHAR, GameData({}, {}, {}, {}, {}))


def test_rank_orders_descending():
    weak = CharacterScore(
        char_id="1003", main={"3": {CD: 0.5}}, weight={CD: 1.0}, max_sub=10.0, name="弱适配"
    )
    relic = make_relic([(CR, CR_C2K2), (CD, CD_C3)])
    ranked = rank_relic(relic, [weak, CRIT_CHAR], DATA, top_n=5)
    assert ranked[0].char_id == "1001"
    assert ranked[0].total > ranked[1].total
    _, cd_weight = max(weak.weight.items(), key=lambda kv: kv[1])
    assert cd_weight == 1.0


# ---------------------------------------------------------------- 数值吸附


@pytest.mark.parametrize("prop", sorted(ROLLS))
def test_low_roll_values_round_trip(prop):
    """3 次命中之内的数值可以被唯一还原。"""
    spec = ROLLS[prop]
    for count in range(1, 4):
        for boost in range(count * spec.max_steps + 1):
            value = spec.base * count + spec.step * boost
            snap = DATA.snap(prop, value)
            assert (snap.count, snap.boost) == (count, boost)
            assert snap.rolls == pytest.approx(count + 0.1 * boost)
            assert snap.error == pytest.approx(0.0)


@pytest.mark.parametrize("prop", sorted(ROLLS))
def test_high_roll_values_are_idempotent(prop):
    """高步数存在「多命中少提升 / 少命中多提升」的歧义，但吸附必须稳定。

    例如 40 步既可是 4 次命中全满，也可是 5 次命中全底。这里只要求
    吸附后的合法值不变（幂等），不要求还原出唯一组合。
    """
    spec = ROLLS[prop]
    for count in range(1, spec.max_hits + 1):
        for boost in range(count * spec.max_steps + 1):
            value = spec.base * count + spec.step * boost
            first = DATA.snap(prop, value)
            assert first.value == pytest.approx(value, abs=1e-9)
            again = DATA.snap(prop, first.value)
            assert (again.count, again.boost) == (first.count, first.boost)


def test_single_roll_tier_max_matches_game():
    """单次命中的最高档 = base + 2×step：暴击率 3.24%、暴击伤害 6.48%。

    这两个数是社区通用的单次词条上限，能验证 step_num=2 的建模是对的。
    """
    assert ROLLS[CR].base + 2 * ROLLS[CR].step == pytest.approx(0.0324)
    assert ROLLS[CD].base + 2 * ROLLS[CD].step == pytest.approx(0.0648)


def test_ocr_noise_snaps_back():
    """真实值 3.24% 被 OCR 读成 3.1%，应回到 c=1,k=2 而不是 2.916%。"""
    snap = DATA.snap(CR, 0.031)
    assert snap.value == pytest.approx(0.0324)
    assert (snap.count, snap.boost) == (1, 2)
    assert not snap.low_confidence  # 偏差 0.14pp < step/2，可接受


def test_rounded_read_still_lands_on_legal_value():
    """25.9% 被读成 26.0%，仍应落到合法值 25.92%（偏保守地解为 4 次全满）。"""
    snap = DATA.snap(CD, 0.260)
    assert snap.value == pytest.approx(0.2592)
    assert snap.rolls == pytest.approx(4 + 0.1 * 8)


def test_out_of_range_value_rejected():
    """20% 暴击率不可能存在，必须拒绝而不是硬套一个档位。"""
    with pytest.raises(SnapError):
        DATA.snap(CR, 0.20)


# ---------------------------------------------------------------- 命中次数校验


def test_validate_hits_passes_for_consistent_relic():
    """4 条副词条、+15：期望 4 + 15//3 = 9 次命中。"""
    relic = make_relic(
        [
            (CR, CR_C2K2),  # c=2
            (CD, CD_C3),  # c=3
            (CR, CR_C2K2 - 0.00324 * 2),  # c=2
            (CD, CD_C2),  # c=2
        ]
    )
    assert validate_hits(relic, DATA) is None


def test_validate_hits_accepts_eight_for_three_initial_subs():
    """初始 3 条的 5 星遗器 +15：总命中是 8（+3 那次用于新增第 4 条，不是强化）。"""
    relic = make_relic(
        [
            (CR, CR_C2K2),  # c=2
            (CD, CD_C3),  # c=3
            (CR, CR_C2K2 - 0.00324 * 2),  # c=2
            (CD, 0.05184),  # c=1 → 合计 8
        ]
    )
    assert validate_hits(relic, DATA) is None


def test_validate_hits_flags_out_of_range_total():
    """4 条副词条 +15 却只有 4 次命中，明显不符合强化规律。"""
    relic = make_relic(
        [
            (CR, CR_C1),  # c=1
            (CD, CD_C2),  # c=2
            (CR, CR_C1),  # c=1
            (CD, CD_C2),  # c=2 → 合计 6，低于下界 8
        ]
    )
    msg = validate_hits(relic, DATA)
    assert msg is not None and "6" in msg and "8" in msg


def test_zero_hits_is_rejected():
    """副词条必然至少命中一次。读到的值小到只能解成 c=0，说明读数错了，
    必须报错而不是安静地给出 0.0（例如速度 2.6 被读成 0.026）。"""
    with pytest.raises(SnapError):
        DATA.snap(CR, 0.0)
    with pytest.raises(SnapError):
        DATA.snap(CR, 0.004)
