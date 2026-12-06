"""解析层测试：OCR 文本行 -> 遗器对象。

不依赖 OCR 引擎，用人工构造的文本行验证：部位/等级识别、主副词条切分、
百分比与固定值的同名歧义、跨面板干扰行的筛选、套装名模糊匹配。
"""

from __future__ import annotations

import pytest

from hsr_overlay.game_data import GameData
from hsr_overlay.models import AffixInfo, RollSpec
from hsr_overlay.parse import OcrLine, build_relic, find_level, find_slot, normalize

DATA = GameData(
    rolls={
        "CriticalChanceBase": RollSpec(0.02592, 0.00324),
        "CriticalDamageBase": RollSpec(0.05184, 0.00648),
        "HPAddedRatio": RollSpec(0.03456, 0.00432),
        "HPDelta": RollSpec(33.87, 4.23376),
        "AttackDelta": RollSpec(16.935, 2.11688),
        "SpeedDelta": RollSpec(2.0, 0.3),
    },
    main_affixes={
        "2": {"AttackDelta": {"base": 56.448, "step": 5.2922}},
        "3": {
            "CriticalChanceBase": {"base": 0.05184, "step": 0.018144},
            "CriticalDamageBase": {"base": 0.10368, "step": 0.036288},
            "HPAddedRatio": {"base": 0.06912, "step": 0.024192},
        },
        "4": {"SpeedDelta": {"base": 4.032, "step": 1.4}},
    },
    affix_names={
        "CriticalChanceBase": AffixInfo("暴击率", True),
        "CriticalDamageBase": AffixInfo("暴击伤害", True),
        "HPAddedRatio": AffixInfo("生命值", True),
        "HPDelta": AffixInfo("生命值", False),
        "AttackDelta": AffixInfo("攻击力", False),
        "SpeedDelta": AffixInfo("速度", False),
    },
    characters={"1001": "测试角色"},
    relic_sets={"101": "沉眠之地", "102": "幽锁系囚"},
)


def line(text: str, x=0.10, y=0.10, h=0.02, w=0.15) -> OcrLine:
    return OcrLine(text=text, x=x, y=y, w=w, h=h)


def panel_lines() -> list[OcrLine]:
    return [
        line("躯干", y=0.03),
        line("沉眠之地", y=0.06),
        line("等级 +15", y=0.09),
        line("暴击率 32.4%", y=0.12, h=0.05),  # 主词条：字号最大
        line("暴击伤害 25.9%", y=0.20),
        line("生命值 4.3%", y=0.23),
        line("速度 2.0", y=0.26),
        line("攻击力 33.9", y=0.29),
    ]


def test_normalize_handles_fullwidth():
    assert normalize("暴击率　3.2％") == "暴击率3.2%"
    assert normalize("＋15") == "+15"


def test_find_slot_and_level():
    lines = panel_lines()
    assert find_slot(lines) == "3"
    assert find_level(lines) == 15


def test_build_relic_full_panel():
    panel = build_relic(panel_lines(), DATA)
    assert panel.relic is not None
    relic = panel.relic
    assert relic.slot == "3"
    assert relic.level == 15
    assert relic.main_key == "CriticalChanceBase"
    assert relic.main_value == pytest.approx(0.324)
    assert panel.set_name == "沉眠之地"
    assert {s.key for s in relic.substats} == {
        "CriticalDamageBase",
        "HPAddedRatio",
        "SpeedDelta",
        "AttackDelta",
    }


def test_percent_and_flat_share_display_name():
    """「生命值 4.3%」是百分比词条，「生命值 105.9」是固定值词条。"""
    base = [line("躯干", y=0.03), line("+15", y=0.06), line("暴击率 32.4%", y=0.09, h=0.05)]
    pct = build_relic(base + [line("生命值 4.3%", y=0.2)], DATA)
    flat = build_relic(base + [line("生命值 105.9", y=0.2)], DATA)
    assert pct.subs[0].prop == "HPAddedRatio"
    assert flat.subs[0].prop == "HPDelta"


def test_decoy_lines_on_other_panel_ignored():
    """屏幕另一侧的角色面板也有「攻击力 xxx」，不能混进来。"""
    lines = panel_lines() + [
        line("攻击力 1234", x=0.80, y=0.30),
        line("速度 134", x=0.80, y=0.33),
    ]
    panel = build_relic(lines, DATA)
    assert panel.relic is not None
    assert len(panel.relic.substats) == 4
    assert all(s.value < 200 for s in panel.relic.substats if s.key == "AttackDelta")


def test_missing_slot_returns_warning_not_guess():
    panel = build_relic([line("暴击率 32.4%", h=0.05), line("速度 2.0", y=0.2)], DATA)
    assert panel.relic is None
    assert any("部位" in w for w in panel.warnings)


def test_main_value_mismatch_rejected():
    """主词条数值与等级不符（读错了等级或词条），应拒绝而不是硬算。"""
    panel = build_relic(
        [line("躯干"), line("等级 +12"), line("暴击率 32.4%", h=0.05)], DATA
    )
    assert panel.relic is None
    assert any("主词条" in w for w in panel.warnings)


def test_set_name_fuzzy_match():
    lines = [line("沉眼之地", y=0.06)] + panel_lines()[2:]
    panel = build_relic(lines, DATA)
    assert panel.set_name == "沉眠之地"


def test_slot_override_wins():
    """界面已知部位时（比如从背包部位标签进入），以传入值为准。"""
    lines = [line("等级 +15", y=0.03), line("暴击率 32.4%", y=0.09, h=0.05),
             line("速度 2.0", y=0.2)]
    panel = build_relic(lines, DATA, slot="3")
    assert panel.relic is not None and panel.relic.slot == "3"


def test_level_without_plus_sign():
    assert find_level([line("等级 15")]) == 15
    assert find_level([line("15/15")]) == 15


def test_fragments_merged_into_one_line():
    """OCR 常把「暴击率 32.4%」拆成两个框，合并后主词条才能认出来。"""
    lines = [
        line("躯干", y=0.03),
        line("等级 +15", y=0.09),
        line("暴击率", x=0.10, y=0.12, h=0.05),
        line("32.4%", x=0.20, y=0.121, h=0.048),
        line("速度 2.6", y=0.20),
    ]
    panel = build_relic(lines, DATA)
    assert panel.relic is not None
    assert panel.relic.main_key == "CriticalChanceBase"
    assert panel.relic.main_value == pytest.approx(0.324)


def test_far_apart_fragments_not_merged():
    """同一行但水平距离很远（左右两个面板）不能合并。"""
    lines = [
        line("暴击率", x=0.05, y=0.12, h=0.05),
        line("32.4%", x=0.85, y=0.121, h=0.048),
    ]
    panel = build_relic(lines, DATA)
    assert panel.relic is None  # 没有拼成完整主词条


def test_subs_keep_screen_order():
    panel = build_relic(panel_lines(), DATA)
    assert panel.relic is not None
    names = [s.prop for s in panel.subs]
    assert names == [
        "CriticalDamageBase",
        "HPAddedRatio",
        "SpeedDelta",
        "AttackDelta",
    ]


def test_main_stat_chosen_by_validation_not_position():
    """主词条行被判得更靠下时，仍应按 (部位,等级) 反校验选出正确的主词条。

    实机日志里反复出现「部位 2 没有主词条 HPAddedRatio」：手部的主词条只能是
    攻击力，说明当时把上面那条生命值副词条当成了主词条。
    """
    lines = [
        line("手部", y=0.03),
        line("等级 +0", y=0.06),
        line("生命值 3.4%", y=0.10),
        line("攻击力 56", y=0.14, h=0.026),
    ]
    panel = build_relic(lines, DATA)
    assert panel.relic is not None
    assert panel.relic.main_key == "AttackDelta"
    assert panel.relic.main_value == pytest.approx(56.448)


def test_no_main_candidate_still_refuses():
    """没有任何一行能通过反校验时必须拒绝出分，不能硬凑一个。"""
    lines = [
        line("手部", y=0.03),
        line("等级 +0", y=0.06),
        line("生命值 3.4%", y=0.10),
        line("暴击率 6.5%", y=0.14),
    ]
    panel = build_relic(lines, DATA)
    assert panel.relic is None
    assert any("主词条" in w for w in panel.warnings)


# ---------------------------------------------------------------- 数值缺失与未激活词条


def test_value_not_read_inferred_from_base():
    """「速度 2」这种单字符数值 OCR 会整个漏掉，名字还在就不能丢这条词条。

    +0 的遗器上每条副词条都只有初始那一次 roll（c=1），反推得到的是下界。
    """
    lines = [
        line("躯干", y=0.03),
        line("等级 +0", y=0.06),
        line("暴击率 5.2%", y=0.10, h=0.05),
        line("速度", y=0.18),          # 数值「2」没被识别出来
        line("攻击力 16.9", y=0.21),
    ]
    panel = build_relic(lines, DATA)
    assert panel.relic is not None
    subs = {s.prop: s for s in panel.subs}
    assert "SpeedDelta" in subs, panel.warnings
    assert subs["SpeedDelta"].value == pytest.approx(2.0)
    assert subs["SpeedDelta"].inferred is True
    assert any("速度" in w and "最低档" in w for w in panel.warnings)


def test_inferred_value_not_read_is_not_low_confidence():
    """反推出来的值误差为 0，不该再打「读数偏差偏大」的牌子。"""
    lines = [
        line("躯干", y=0.03),
        line("等级 +0", y=0.06),
        line("暴击率 5.2%", y=0.10, h=0.05),
        line("速度", y=0.18),
    ]
    panel = build_relic(lines, DATA)
    snap = next(s for s in panel.subs if s.prop == "SpeedDelta")
    assert snap.low_confidence is False


def test_locked_substat_kept_as_pending():
    """「攻击力（+3可激活）」是真实的第 4 条，只是还没生效：要留下来并标 pending。

    它右边的数值离得远、名字又被括号撑长，merge_fragments 拼不上，靠
    _collect_rows 按 y 对齐把两者接起来。
    """
    lines = [
        line("手部", y=0.03),
        line("等级 +0", y=0.06),
        line("攻击力 56", y=0.10, h=0.05),
        line("生命值 3.4%", y=0.18),
        line("攻击力（+3可激活）", x=0.10, y=0.21),
        line("16.9", x=0.50, y=0.21, w=0.04),
    ]
    panel = build_relic(lines, DATA)
    assert panel.relic is not None
    pending = [s for s in panel.relic.substats if s.pending]
    assert len(pending) == 1 and pending[0].key == "AttackDelta"
    assert pending[0].value == pytest.approx(16.935)


def test_ambiguous_name_without_value_is_not_guessed():
    """「生命值」有百分比与固定值两版，只有名字时不能猜。"""
    lines = [
        line("手部", y=0.03),
        line("等级 +0", y=0.06),
        line("攻击力 56", y=0.10, h=0.05),
        line("生命值", y=0.18),   # 没有数值，无法判断是哪一版
    ]
    panel = build_relic(lines, DATA)
    assert panel.relic is not None
    keys = [s.key for s in panel.relic.substats]
    assert keys == []
    assert any("生命值" in w and "无法判断" in w for w in panel.warnings)


def test_main_line_with_recommend_badge():
    """主词条数值右边挂着「推荐」角标时，「攻击力 6.9% 推荐」也要认出来。

    实机就踩过：正则要求行尾是数值，角标把行尾顶掉了，主词条直接丢失，
    报出来的是「部位 5 没有主词条 CriticalDamageBase」。
    """
    lines = [
        line("躯干", y=0.03),
        line("等级 +0", y=0.06),
        line("暴击率 5.2% 推荐", y=0.10, h=0.05),
        line("暴击伤害 6.4%", y=0.18),
    ]
    panel = build_relic(lines, DATA)
    assert panel.relic is not None
    assert panel.relic.main_key == "CriticalChanceBase"
    assert panel.relic.main_value == pytest.approx(0.05184)


def test_pending_row_with_value_merged_in_same_line():
    """「击破特攻（+3可激活）5.1%」整行被 OCR 读成一行时，也要拆出名字和数值。"""
    lines = [
        line("手部", y=0.03),
        line("等级 +0", y=0.06),
        line("攻击力 56", y=0.10, h=0.05),
        line("暴击率（+3可激活）2.6%", y=0.18),
    ]
    panel = build_relic(lines, DATA)
    assert panel.relic is not None
    pending = [s for s in panel.relic.substats if s.pending]
    assert len(pending) == 1
    assert pending[0].key == "CriticalChanceBase"
    assert pending[0].value == pytest.approx(0.02592)


def test_single_digit_main_value_still_parses():
    """脚部速度 +0 的主词条数值是「4」——单位数太窄，检测框提不出来，只剩名字。

    实机表现：这一件永远识别不了。`choose_main` 只认有数值的候选，全部落空后
    退回「最上面一行」，把第 1 条副词条当主词条，于是报「应为 0.0864，读到 0.054」。

    主词条值由 (部位, 词条, 等级) 唯一确定，名字在就够——按标准值认定。
    """
    lines = [
        line("脚部", y=0.03),
        line("等级 +0", y=0.06),
        line("速度", y=0.10, h=0.05),  # 数值「4」整段丢失
        line("暴击率 3.2%", y=0.20),
        line("暴击伤害 6.5%", y=0.23),
        line("生命值 4.3%", y=0.26),
    ]
    panel = build_relic(lines, DATA)
    assert panel.relic is not None, panel.warnings
    assert panel.relic.main_key == "SpeedDelta"
    assert panel.relic.main_value == pytest.approx(4.032)
    assert any("没读到数值" in w for w in panel.warnings)
    # 三条副词条一条都不能被主词条顶掉
    assert [s.key for s in panel.relic.substats] == [
        "CriticalChanceBase", "CriticalDamageBase", "HPAddedRatio",
    ]


def test_missing_value_name_outside_slot_mains_is_not_taken_as_main():
    """缺值的行也必须属于**本部位**的主词条键，否则不能当主词条。

    没有这道限制，「击破特攻」「暴击率」这类副词条一旦漏读数值，就会被扶正成
    主词条，然后用标准值硬凑一件并不存在的遗器。
    """
    lines = [
        line("脚部", y=0.03),
        line("等级 +0", y=0.06),
        line("暴击率", y=0.10, h=0.05),  # 缺值，但脚部没有暴击率主词条
        line("暴击伤害 6.5%", y=0.23),
        line("生命值 4.3%", y=0.26),
    ]
    panel = build_relic(lines, DATA)
    assert panel.relic is None
    assert any("主词条" in w for w in panel.warnings)


def test_ambiguous_name_without_value_resolves_to_slot_flat_main():
    """「生命值」有百分比/固定值两版，缺数值时正常会被判「无法判断」而丢弃。

    但部位 1 的主词条只有固定值那一版（部位 2 同理），所以它其实是可以唯一确定的。
    不补这条，头部「生命值 38」缺数值时整件也会识别不了——和速度是同一个 bug 的
    第二个入口。
    """
    lines = [
        line("头部", y=0.03),
        line("等级 +0", y=0.06),
        line("生命值", y=0.10, h=0.05),  # 数值「38」丢失，且名字有两种版本
        line("暴击率 3.2%", y=0.20),
        line("暴击伤害 6.5%", y=0.23),
    ]
    # 夹具默认没给部位 1 的档位表（真实数据是有的），这里补齐
    head_data = GameData(
        rolls=dict(DATA.rolls),
        main_affixes={**DATA.main_affixes, "1": {"HPDelta": {"base": 112.896, "step": 9.72}}},
        affix_names=dict(DATA.affix_names),
        characters=dict(DATA.characters),
        relic_sets=dict(DATA.relic_sets),
    )
    panel = build_relic(lines, head_data)
    assert panel.relic is not None, panel.warnings
    assert panel.relic.main_key == "HPDelta"
    assert panel.relic.main_value == pytest.approx(112.896)
