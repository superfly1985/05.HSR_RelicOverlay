"""识别层的纯函数测试（不加载 OCR 引擎）。

`reread_missing_values` 的数据来自两块：一张图（裁格子）和一批文本行（判断谁缺数值）。
这里只测「谁缺数值」这一半——它决定了为哪些行去裁格子，判错了要么白跑识别，
要么把本来有数值的行再补一个假的进去。
"""

from __future__ import annotations

from hsr_overlay.game_data import GameData
from hsr_overlay.models import AffixInfo, RollSpec
from hsr_overlay.parse import OcrLine
from hsr_overlay.recognize import _rows_missing_value, _VALUE_ONLY

DATA = GameData(
    rolls={
        "CriticalChanceBase": RollSpec(0.02592, 0.00324),
        "HPAddedRatio": RollSpec(0.03456, 0.00432),
        "HPDelta": RollSpec(33.87, 4.23376),
        "SpeedDelta": RollSpec(2.0, 0.3),
    },
    main_affixes={"3": {"CriticalChanceBase": {"base": 0.05184, "step": 0.018144}}},
    affix_names={
        "CriticalChanceBase": AffixInfo("暴击率", True),
        "HPAddedRatio": AffixInfo("生命值", True),
        "HPDelta": AffixInfo("生命值", False),
        "SpeedDelta": AffixInfo("速度", False),
    },
    characters={"1001": "测试角色"},
    relic_sets={"101": "测试套装"},
)


def row(text: str, y: float, x: float = 0.10, w: float = 0.15) -> OcrLine:
    return OcrLine(text=text, x=x, y=y, w=w, h=0.02)


def test_value_line_regex():
    assert _VALUE_ONLY.match("6.9%")
    assert _VALUE_ONLY.match("19")
    assert not _VALUE_ONLY.match("推荐")
    assert not _VALUE_ONLY.match("攻击力")


def test_name_row_without_number_is_flagged():
    lines = [
        row("暴击率 5.2%", 0.05),
        row("速度", 0.10),
    ]
    missing = _rows_missing_value(lines, DATA)
    assert [m.text for m in missing] == ["速度"]


def test_name_row_with_number_on_the_right_is_not_flagged():
    """数值被读成独立一行、且在同一水平线上 → 不该再跑补读。"""
    lines = [
        row("速度", 0.10),
        row("2", 0.10, x=0.70, w=0.03),
    ]
    assert _rows_missing_value(lines, DATA) == []


def test_badge_suffix_does_not_hide_a_missing_value():
    """「攻击力 6.9% 推荐」是完整的词条行，不该被当成「缺数值」。"""
    lines = [row("攻击力 6.9% 推荐", 0.10)]
    assert _rows_missing_value(lines, DATA) == []


def test_non_affix_text_ignored():
    lines = [row("最近", 0.02), row("星穹", 0.04), row("寻找", 0.06)]
    assert _rows_missing_value(lines, DATA) == []
