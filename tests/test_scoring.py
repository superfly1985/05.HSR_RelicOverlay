"""打分引擎测试：口径必须与 SRS 原始实现一致。

用贴近真实的数值比例（step/base ≈ 0.125，而不是 SRS 的 0.1），这样
「数值 / base」的近似算法会明显算错，能真正验证枚举 (c, k) 的实现。
真实游戏数值的校验在 test_game_data.py。
"""

from __future__ import annotations

import pytest

from hsr_overlay.game_data import GameData, SnapError
from hsr_overlay.models import (
    AffixInfo, CharacterScore, Relic, RollSpec, SetRecommend, SubStat,
)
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
        char_id="1003", main={"3": {CR: 0.4}}, weight={CR: 0.5, CD: 1.0},
        max_sub=10.0, name="弱适配",
    )
    relic = make_relic([(CR, CR_C2K2), (CD, CD_C3)])
    ranked = rank_relic(relic, [weak, CRIT_CHAR], DATA, top_n=5)
    assert [b.char_id for b in ranked] == ["1001", "1003"]
    assert ranked[0].total > ranked[1].total


# ---------------------------------------------------------------- 推荐否决

REC_DATA = GameData(
    rolls=ROLLS,
    main_affixes=DATA.main_affixes,
    affix_names=AFFIX_NAMES,
    characters={"1001": "推荐角色", "1002": "同套装角色", "1003": "无数据角色"},
    relic_sets={"101": "测试套装", "111": "别的套装", "199": "新套装", "301": "内圈甲"},
    recommend={
        "1001": SetRecommend(cavern=frozenset({101}), planar=frozenset({301})),
        "1002": SetRecommend(cavern=frozenset({111}), planar=frozenset({301})),
    },
    recommend_meta={"max_cavern_id": 120, "max_planar_id": 316},
)


def test_set_not_in_recommend_is_vetoed():
    """套装不在推荐列表里 → 直接否决，连榜都不进。"""
    char = CharacterScore(char_id="1002", main={"3": {CR: 1.0}},
                          weight={CR: 1.0}, max_sub=10.0, name="同套装角色")
    relic = make_relic([(CR, CR_C2K2)])  # set_id=101，1002 只推荐 111
    vetoed = []
    ranked = rank_relic(relic, [char], REC_DATA, vetoed=vetoed)
    assert ranked == []
    assert vetoed[0].set_ok is False
    assert vetoed[0].main_ok is True, "否决原因是套装，不是主词条"


def test_main_stat_not_adapted_is_vetoed():
    """主词条权重为 0 → 否决，哪怕套装推荐、副词条命中。"""
    char = CharacterScore(char_id="1001", main={"3": {CD: 1.0}},
                          weight={CR: 1.0}, max_sub=10.0, name="推荐角色")
    relic = make_relic([(CR, CR_C2K2)], main_key=CR)
    vetoed = []
    assert rank_relic(relic, [char], REC_DATA, vetoed=vetoed) == []
    assert vetoed[0].main_ok is False


def test_character_without_recommend_data_is_not_vetoed():
    """推荐表没覆盖的新角色：判不了就不否决，宁可漏放也不误杀。"""
    char = CharacterScore(char_id="1003", main={"3": {CR: 1.0}},
                          weight={CR: 1.0}, max_sub=10.0, name="无数据角色")
    assert rank_relic(make_relic([(CR, CR_C2K2)]), [char], REC_DATA)


def test_set_newer_than_snapshot_is_not_vetoed():
    """套装 ID 超过快照上限 = 快照之后才出的新套装，表里不可能有，不否决。"""
    char = CharacterScore(char_id="1001", main={"3": {CR: 1.0}},
                          weight={CR: 1.0}, max_sub=10.0, name="推荐角色")
    relic = make_relic([(CR, CR_C2K2)])
    relic.set_id = "199"  # 199 > max_cavern_id=120
    assert rank_relic(relic, [char], REC_DATA)


def test_planar_slots_use_planar_list():
    """位面球/连结绳比的是内圈列表，不能拿外圈列表去套。"""
    relic = make_relic([(CR, CR_C2K2)])
    relic.slot = "5"
    relic.set_id = "111"  # 在 1002 的外圈列表里，但不在内圈列表
    char = CharacterScore(char_id="1002", main={"5": {CR: 1.0}},
                          weight={CR: 1.0}, max_sub=10.0, name="同套装角色")
    assert rank_relic(relic, [char], REC_DATA) == []


def test_unknown_set_id_does_not_veto():
    """套装名没识别出来（set_id 为空）：没有依据，不能否决。"""
    char = CharacterScore(char_id="1002", main={"3": {CR: 1.0}},
                          weight={CR: 1.0}, max_sub=10.0, name="同套装角色")
    relic = make_relic([(CR, CR_C2K2)])
    relic.set_id = ""
    assert rank_relic(relic, [char], REC_DATA)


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


# ---------------------------------------------------------------- 适配视图 / 满级区间
#
# 这一组的关注点不是「分数准不准」（上面已经锁死了），而是面板上多出来的那几列：
# 主属性只显示适配的、副词条按优势顺序 +1/+0、适配属性数、满级得分区间。

SPD = "SpeedDelta"
DEF = "DefenceAddedRatio"

MULTI = GameData(
    rolls={
        CR: RollSpec(base=0.02592, step=0.00324),
        CD: RollSpec(base=0.05184, step=0.00648),
        SPD: RollSpec(base=2.0, step=0.2),
        DEF: RollSpec(base=0.0432, step=0.0054),
    },
    main_affixes={
        "3": {CR: {"base": 0.05184, "step": 0.018144},
              CD: {"base": 0.10368, "step": 0.036288}},
    },
    affix_names={
        CR: AffixInfo("暴击率", True),
        CD: AffixInfo("暴击伤害", True),
        SPD: AffixInfo("速度", False),
        DEF: AffixInfo("防御力", True),
    },
    characters={"1001": "测试角色"},
    relic_sets={"101": "测试套装"},
)

# 优势顺序：暴伤(1.0) > 暴率(0.8) > 速度(0.4)；防御不吃
FIT_CHAR = CharacterScore(
    char_id="1001",
    main={"3": {CR: 0.5, CD: 1.0}},
    weight={CD: 1.0, CR: 0.8, SPD: 0.4, DEF: 0.0},
    max_sub=10.0,
    name="适配角色",
)


def multi_relic(level: int, subs) -> Relic:
    return Relic(
        relic_id="r2", slot="3", set_id="101", level=level, rarity=5,
        main_key=CD, main_value=MULTI.main_value("3", CD, level),
        substats=[SubStat(k, v) for k, v in subs],
    )


# 暴率 c=1,k=2（等效 1.2 次）· 防御 c=1（角色不吃）· 速度 c=1
MIXED_SUBS = [(CR, 0.0324), (DEF, 0.0432), (SPD, 2.0)]


def test_rolls_left_by_level():
    from hsr_overlay.scoring import rolls_left

    assert rolls_left(0) == 5
    assert rolls_left(3) == 4
    assert rolls_left(12) == 1
    assert rolls_left(15) == 0
    assert rolls_left(15) == 0


def test_marks_order_by_character_priority():
    """暴伤没在遗器上也要显示 +0，但要按优势顺序排在暴率前面。"""
    result = score_relic(multi_relic(6, MIXED_SUBS), FIT_CHAR, MULTI)
    assert [m.name for m in result.marks] == ["暴伤", "暴率", "速度"]
    assert [m.hit for m in result.marks] == [False, True, True]


def test_unwanted_substat_never_gets_a_mark():
    """角色不吃的词条不占格子（防御权重 0），否则 4 格会被垃圾词条挤满。"""
    result = score_relic(multi_relic(6, MIXED_SUBS), FIT_CHAR, MULTI)
    assert all(m.key != DEF for m in result.marks)


def test_adaptation_count_is_main_plus_hits():
    result = score_relic(multi_relic(6, MIXED_SUBS), FIT_CHAR, MULTI)
    assert result.main_ok is True
    assert result.hits == 1 + sum(1 for m in result.marks if m.hit) == 3


def test_main_not_suited_is_flagged_and_hidden():
    """主词条不适配（这里是暴率主、角色只认暴伤）时不该显示主属性。"""
    hp_char = CharacterScore(
        char_id="1009", main={"3": {CR: 0.0}}, weight={CR: 1.0}, max_sub=10.0
    )
    result = score_relic(multi_relic(6, MIXED_SUBS), hp_char, MULTI)
    assert result.main_ok is False
    assert result.main_part == 0.0


def test_projection_bounds_for_unleveled_relic():
    """+6 还剩 3 次强化：下限按每次都落进最差副词条（防御，权重 0），
    上限按每次都落进最好的副词条并且吃满 2 step（+0.2 次）。"""
    result = score_relic(multi_relic(6, MIXED_SUBS), FIT_CHAR, MULTI)
    raw = 1.2 * 0.8 + 1.0 * 0.4  # 暴率 c=1,k=2 → 1.2 次；速度 1 次；防御权重 0
    assert result.total == pytest.approx(0.5 * 7 / 16 + 0.5 * raw / 10)
    assert result.proj_low == pytest.approx(0.5 + 0.5 * raw / 10)
    assert result.proj_high == pytest.approx(0.5 + 0.5 * (raw + 3 * 0.2 * 0.8) / 10)
    assert not result.settled


def test_projection_is_exact_at_max_level():
    """满级遗器没有「以后」可言，区间必须收敛成确定值。"""
    result = score_relic(multi_relic(15, MIXED_SUBS), FIT_CHAR, MULTI)
    assert result.settled
    assert result.proj_low == pytest.approx(result.total)
    assert result.proj_high == pytest.approx(result.total)


def test_projection_without_useful_substats_only_grows_main():
    """四条副词条全是角色不吃的：区间宽度为 0，涨幅只来自主词条随等级。"""
    junk = [(DEF, 0.0432), (DEF, 0.0864)]
    result = score_relic(multi_relic(0, junk), FIT_CHAR, MULTI)
    assert result.proj_low == pytest.approx(0.5)
    assert result.proj_high == pytest.approx(0.5)


def test_rank_sorts_by_projected_ceiling():
    relic = multi_relic(6, MIXED_SUBS)
    chars = [
        FIT_CHAR,
        CharacterScore(char_id="1002", main={"3": {CD: 0.2}},
                       weight={CD: 0.2}, max_sub=10.0, name="弱适配"),
    ]
    ranked = rank_relic(relic, chars, MULTI, top_n=5)
    assert ranked[0].char_id == "1001"
    assert [b.proj_high for b in ranked] == sorted(
        [b.proj_high for b in ranked], reverse=True
    )


# ---------------------------------------------------------------- 未激活的第 4 条


def with_pending(level: int, active, pending) -> Relic:
    """在 active 副词条后面挂一条「+3 可激活」的第 4 条。"""
    relic = multi_relic(level, active)
    relic.substats.append(SubStat(pending[0], pending[1], pending=True))
    return relic


def test_pending_substat_not_counted_in_current_score():
    """+0 时第 4 条还没生效，当前分不能因为它变高。"""
    active = [(CR, 0.0324), (DEF, 0.0432)]
    plain = score_relic(multi_relic(0, active), FIT_CHAR, MULTI)
    hung = score_relic(with_pending(0, active, (SPD, 2.0)), FIT_CHAR, MULTI)
    assert hung.total == pytest.approx(plain.total)
    assert hung.sub_part == pytest.approx(plain.sub_part)


def test_pending_substat_counted_in_projection():
    """到 +15 它一定生效，所以区间必须把它算进去。

    同时 +3 那次强化是用来**激活**它的，不再让已有词条增长——强化次数要减 1。
    """
    active = [(CR, 0.0324), (DEF, 0.0432)]
    plain = score_relic(multi_relic(0, active), FIT_CHAR, MULTI)
    hung = score_relic(with_pending(0, active, (SPD, 2.0)), FIT_CHAR, MULTI)
    assert hung.proj_low > plain.proj_low
    assert hung.proj_high > plain.proj_high
    # 手算：raw_full = 0.96 + 2.0→1 次 ×0.4 = 1.36；boosts = 5-1 = 4；max_w = 0.8
    assert hung.proj_high == pytest.approx(0.5 + 0.5 * (1.36 + 4 * 0.2 * 0.8) / 10)
    assert hung.proj_low == pytest.approx(0.5 + 0.5 * (1.36 + 4 * 0.1 * 0.0) / 10)


def test_pending_substat_gets_a_dim_mark_and_counts():
    """标记上要留位置（+1），但带 pending 标记，界面据此画暗。"""
    result = score_relic(with_pending(0, [(CR, 0.0324)], (SPD, 2.0)), FIT_CHAR, MULTI)
    marks = {m.name: m for m in result.marks}
    assert marks["速度"].hit is True and marks["速度"].pending is True
    assert result.hits == 1 + 2  # 主词条暴伤适配 + 暴率 + 速度


def test_validate_hits_ignores_pending():
    """未生效的那条既没有命中也没有强化，不该把次数和顶出区间。"""
    relic = with_pending(0, [(CR, 0.02592)], (SPD, 2.0))
    assert validate_hits(relic, MULTI) is None


def test_pending_merges_into_total_when_max_level():
    """满级的遗器上不该还剩「未激活」词条；真出现了就按已生效算，别丢数据。"""
    relic = with_pending(15, [(CR, 0.0324)], (SPD, 2.0))
    result = score_relic(relic, FIT_CHAR, MULTI)
    assert result.total > score_relic(multi_relic(15, [(CR, 0.0324)]), FIT_CHAR, MULTI).total


def test_set_checked_reports_whether_the_set_was_graded():
    """面板要能区分「确认推荐」和「压根没查」，所以三态要落到 set_checked 上。"""
    char = CharacterScore(char_id="1001", main={"3": {CR: 1.0}},
                          weight={CR: 1.0}, max_sub=10.0, name="推荐角色")
    assert score_relic(make_relic([(CR, CR_C2K2)]), char, REC_DATA).set_checked is True

    naked = CharacterScore(char_id="1003", main={"3": {CR: 1.0}},
                           weight={CR: 1.0}, max_sub=10.0, name="无数据角色")
    b = score_relic(make_relic([(CR, CR_C2K2)]), naked, REC_DATA)
    assert b.set_checked is False and b.set_ok is True

    relic = make_relic([(CR, CR_C2K2)])
    relic.set_id = "199"  # 快照之后的新套装：判不了，标 ?
    assert score_relic(relic, char, REC_DATA).set_checked is False
