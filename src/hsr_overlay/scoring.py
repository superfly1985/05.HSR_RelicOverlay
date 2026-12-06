"""打分核心：SRS-N 口径（与 Mar-7th/StarRailScore 原始实现一致）。

     main_norm = (level + 1) / 16 × main_weight[slot][mainStat]
     sub_raw   = Σ (c_i + 0.1 × k_i) × weight_i        # c 基础次数，k 提升次数
     sub_norm  = sub_raw / max
     total     = 0.5 × main_norm + 0.5 × sub_norm      # 0~1

与 v0 的差别（重要）：
    v0 用「数值 / 单次基础值」当等效次数，等价于 c + k×(step/base)。
    而 step/base 通常是 0.125 或 0.15，不是 SRS 的 0.1 —— 每条被提升过的
    词条会多算 0.025 次，4 条副词条累加后能差出几个百分点。v1 改成枚举
    (c, k) 精确反推，结果与 SRS 官方口径逐位一致。

口径版本记录在 SCORING_VERSION，换口径不改结构。
"""

from __future__ import annotations

from typing import Iterable

from .game_data import GameData
from .models import CharacterScore, Relic, ScoreBreakdown


class MissingRollSpec(RuntimeError):
    """缺少某词条的单次数值，无法换算次数。"""


class ScoreError(RuntimeError):
    """遗器数据不足以打分。"""


def validate_hits(relic: Relic, data: GameData) -> str | None:
    """一致性校验：副词条命中次数之和应落在合理区间。

    强化机制决定了总次数：初始就有的每条副词条各 roll 过 1 次；每 3 级强化一次。
    若遗器初始是 3 条副词条，+3 那次用于**新增**第 4 条（也是一次 roll），
    之后 4 次才是强化——所以 +15 的总次数是 3+1+4=8，而不是 9。
    初始 4 条的则是 4+5=9。

    面板上无法区分初始条数，因此给区间而不是等式：下界按「+3 用于新增」算，
    上界按「+3 也是强化」算。这个区间仍然足够抓错——单条数值被 OCR 读错一位，
    总次数通常直接偏离区间。
    """
    leveled = min(relic.level, 15)
    rolls_from_level = leveled // 3
    lo = len(relic.substats) + max(0, rolls_from_level - 1)
    hi = len(relic.substats) + rolls_from_level
    total = 0
    for sub in relic.substats:
        try:
            total += data.snap(sub.key, sub.value).count
        except Exception:  # noqa: BLE001 吸附失败在打分时会报，这里只查总数
            return None
    if not lo <= total <= hi:
        expect = f"{lo}" if lo == hi else f"{lo}~{hi}"
        return (
            f"副词条命中次数合计 {total}，按 {len(relic.substats)} 条 + 等级 "
            f"{relic.level} 应为 {expect} —— 可能有数值读错"
        )
    return None


def score_relic(relic: Relic, char: CharacterScore, data: GameData) -> ScoreBreakdown:
    """单件遗器对单个角色的评分。"""
    main_weight = char.main.get(str(relic.slot), {}).get(relic.main_key, 0.0)
    main_part = (relic.level + 1) / 16.0 * main_weight

    raw = 0.0
    for sub in relic.substats:
        weight = char.weight.get(sub.key, 0.0)
        if weight <= 0:
            continue  # 该角色不吃的词条不参与，也不要求有数值表
        if sub.key not in data.rolls:
            raise MissingRollSpec(
                f"缺少词条 {sub.key} 的单次数值，请先跑 scripts/bootstrap_data.py"
            )
        raw += data.value_to_rolls(sub.key, sub.value) * weight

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
    data: GameData,
    top_n: int | None = 5,
) -> list[ScoreBreakdown]:
    """全角色打分并降序排列。top_n=None 返回全部。"""
    if not relic.main_key:
        raise ScoreError("遗器缺少主词条，无法打分")
    ranked = [score_relic(relic, c, data) for c in chars]
    ranked.sort(key=lambda b: b.total, reverse=True)
    return ranked if top_n is None else ranked[:top_n]
