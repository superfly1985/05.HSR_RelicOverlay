"""打分核心：SRS-N 口径。

     main_norm = (level + 1) / 16 * main_weight[slot][mainStat]
     sub_raw   = Σ equivalent_base_count(value_i) * weight_i
     sub_norm  = sub_raw / max_sub
     total     = 0.5 * main_norm + 0.5 * sub_norm      # 0~1

口径说明：
- 「等效基础次数」= 词条数值 / 该词条单次基础值。这是 v0 的简化建模，
  用于先打通链路；与 SRS 原始口径（base 次数 + 0.1 × boost 次数）的
  校准放在 M2.2，用已知样本对齐后再切换 SCORING_VERSION。
- 所有单次数值必须来自 data/stat_rolls.json（游戏数据表），代码内不硬编码。
"""

from __future__ import annotations

from typing import Iterable, Mapping

from .models import CharacterScore, Relic, RollSpec, ScoreBreakdown

SCORING_VERSION = "v0-equivalent-base"


class MissingRollSpec(RuntimeError):
    """缺少某词条的单次 roll 数值，无法换算等效次数。"""


def equivalent_base_count(value: float, spec: RollSpec) -> float:
    if spec.base <= 0:
        raise MissingRollSpec(f"非法 RollSpec.base={spec.base}")
    return value / spec.base


def sub_raw(
    relic: Relic,
    char: CharacterScore,
    rolls: Mapping[str, RollSpec],
) -> float:
    """副词条加权原始分。该角色不吃的词条直接跳过。"""
    total = 0.0
    for sub in relic.substats:
        weight = char.weight.get(sub.key, 0.0)
        if weight <= 0:
            continue
        spec = rolls.get(sub.key)
        if spec is None:
            raise MissingRollSpec(
                f"缺少词条 {sub.key} 的单次数值，请补 data/stat_rolls.json"
            )
        total += equivalent_base_count(sub.value, spec) * weight
    return total


def score_relic(
    relic: Relic,
    char: CharacterScore,
    rolls: Mapping[str, RollSpec],
) -> ScoreBreakdown:
    """单件遗器对单个角色的评分。"""
    main_weight = char.main.get(relic.slot, {}).get(relic.main_key, 0.0)
    main_part = (relic.level + 1) / 16.0 * main_weight

    raw = sub_raw(relic, char, rolls)
    sub_part = raw / char.max_sub if char.max_sub > 0 else 0.0

    total = 0.5 * main_part + 0.5 * sub_part
    return ScoreBreakdown(
        char_id=char.char_id,
        name=char.name,
        total=total,
        main_part=main_part,
        sub_part=sub_part,
    )


def rank_relic(
    relic: Relic,
    chars: Iterable[CharacterScore],
    rolls: Mapping[str, RollSpec],
    top_n: int = 5,
) -> list[ScoreBreakdown]:
    """全角色打分并降序取前 N。"""
    ranked = [score_relic(relic, c, rolls) for c in chars]
    ranked.sort(key=lambda b: b.total, reverse=True)
    return ranked[:top_n]
