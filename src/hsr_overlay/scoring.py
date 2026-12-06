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

v1.1 增加「适配视图」与「满级区间」：
    面板不只报一个总分，还要说明「这件遗器对谁有用、强到 +15 大概能到多少」。
    这部分不改变上面的打分口径，只是在同一份中间量上多派生出三个东西：
      - main_ok    主词条是否适配该角色（不适配则面板上不显示主属性）
      - marks      按该角色优势顺序排列的副词条命中标记（+1 / +0）
      - proj_low / proj_high   强化到 +15 后的得分区间

区间口径（只在遗器未满级时才有宽度）：
    每次强化（+3 一次）随机落在某条已有副词条上，并按 1~2 个 step 增长。
    换成 SRS 的等效次数就是 +0.1（1 step）或 +0.2（2 step）次。
      - 上界：剩下的每次强化都落在该角色权重最高的那条副词条，且取 2 step
      - 下界：剩下的每次强化都落在权重最低的那条（若面板上已有该角色不吃的
              词条，则落在它身上 → 增幅为 0，即「全歪」）
    主词条部分随等级线性，到 +15 时正好等于权重本身（(15+1)/16 = 1），
    所以区间只由副词条那一段撑开。

v1.2 增加「推荐过滤」（角色适配的否决，不改变分数本身）：
      - main_ok 从「权重 > 0」收紧成「本部位权重达到最高权重的半档」。SRS 给非推荐
        词条留了 0.1 的保底权重，用 >0 判等于不筛：给景元一件生命%躯干，他照样上榜。
      - set_ok 按官方推荐套装表否决（GameData.set_recommended），三态：明确在、
        明确不在、判不了（新角色/新套装）。只有「明确不在」才否决。
      - 两道任一不过就不进榜，所以榜单条数可能少于 top_n。

口径版本记录在 SCORING_VERSION，换口径不改结构。
"""

from __future__ import annotations

import math
from typing import Iterable

from .format import short_prop
from .game_data import GameData
from .models import CharacterScore, Relic, ScoreBreakdown, StatMark

SCORING_VERSION = "srs-n/1.2"

MAX_RELIC_LEVEL = 15

# 一行最多放几个副词条标记：遗器本身最多 4 条副词条，所以 4 个格子够用。
MARKS_SHOWN = 4

# 主词条「适配」的判定：该词条权重达到本部位最高权重的这一比例才算推荐。
# SRS 给每个部位的非推荐词条一个 0.1~0.2 的保底权重（谁都不至于完全吃不上），
# 所以「权重 > 0」几乎对所有人都成立——用它做筛选等于没筛。取半档可以把
# 「能用」和「推荐」分开：1.0 的暴击率 vs 0.1 的生命值。
MAIN_ADAPT_RATIO = 0.5


def main_adapted(char: CharacterScore, slot: str, main_key: str) -> bool:
    """该角色是否推荐这件遗器的主词条（本部位权重达到最高权重的半档以上）。"""
    weights = char.main.get(str(slot), {})
    best = max(weights.values(), default=0.0)
    if best <= 0:
        return False
    return weights.get(main_key, 0.0) >= best * MAIN_ADAPT_RATIO


class MissingRollSpec(RuntimeError):
    """缺少某词条的单次数值，无法换算次数。"""


class ScoreError(RuntimeError):
    """遗器数据不足以打分。"""


def rolls_left(level: int, max_level: int = MAX_RELIC_LEVEL) -> int:
    """还能强化几次。游戏每 +3 强化一次（0/3/…/15 共 5 次）。"""
    return max(0, math.ceil((max_level - min(level, max_level)) / 3))


def validate_hits(relic: Relic, data: GameData) -> str | None:
    """一致性校验：副词条命中次数之和应落在合理区间。

    强化机制决定了总次数：初始就有的每条副词条各 roll 过 1 次；每 3 级强化一次。
    若遗器初始是 3 条副词条，+3 那次用于**新增**第 4 条（也是一次 roll），
    之后 4 次才是强化——所以 +15 的总次数是 3+1+4=8，而不是 9。
    初始 4 条的则是 4+5=9。

    面板上无法区分初始条数，因此给区间而不是等式：下界按「+3 用于新增」算，
    上界按「+3 也是强化」算。这个区间仍然足够抓错——单条数值被 OCR 读错一位，
    总次数通常直接偏离区间。

    未生效的第 4 条（面板写「+3 可激活」）不参与：它此刻既没有命中也没有强化，
    算进来只会把和值顶出区间。
    """
    active = [s for s in relic.substats if not s.pending]
    leveled = min(relic.level, 15)
    rolls_from_level = leveled // 3
    lo = len(active) + max(0, rolls_from_level - 1)
    hi = len(active) + rolls_from_level
    total = 0
    for sub in active:
        try:
            total += data.snap(sub.key, sub.value).count
        except Exception:  # noqa: BLE001 吸附失败在打分时会报，这里只查总数
            return None
    if not lo <= total <= hi:
        expect = f"{lo}" if lo == hi else f"{lo}~{hi}"
        return (
            f"副词条命中次数合计 {total}，按 {len(active)} 条 + 等级 "
            f"{relic.level} 应为 {expect} —— 可能有数值读错"
        )
    return None


def priority_stats(char: CharacterScore) -> list[str]:
    """该角色的优势词条顺序：权重高的在前，权重 0（不吃）的排除。

    weight 是 SRS 的原始权重（不是归一化后的百分比），同类之间可比，
    所以直接按数值降序即可；同权重按词条键排序，保证顺序稳定可测。
    """
    useful = [(k, w) for k, w in char.weight.items() if w > 0]
    useful.sort(key=lambda kv: (-kv[1], kv[0]))
    return [k for k, _ in useful]


def _adapter_marks(
    relic: Relic, char: CharacterScore, data: GameData
) -> tuple[tuple[StatMark, ...], int]:
    """副词条命中标记 + 命中的副词条条数。

    序列按该角色的优势顺序排，而不是按遗器面板上的顺序——面板上那条
    「生命值 3.4%」对暴击角色毫无意义，排在第一位只会误导。

    选谁进这 4 个格子：先保证「遗器上真有的有用词条」全部入选（否则会出现
    适配数 4 项却只看到 3 个 +1，自相矛盾），再用该角色权重最高、但遗器上
    没有的词条补满，显示成 +0。

    「+3 可激活」的第 4 条也算「有」——它到 +15 一定生效，藏起来会让人以为
    这件遗器少一条词条。面板上用暗色画，区分「已生效」与「即将生效」。
    """
    present = {s.key for s in relic.substats}
    pending = {s.key for s in relic.substats if s.pending}
    order = priority_stats(char)
    have = [k for k in order if k in present]
    lack = [k for k in order if k not in present]
    shown = have + lack[: max(0, MARKS_SHOWN - len(have))]
    shown.sort(key=order.index)  # 补位后重新按优势顺序排

    # 生命/攻击/防御 有「百分比」和「固定值」两种词条。只有当两者同时出现在
    # 这一行里才需要用 % 区分，否则一律用两字短名（暴伤+1、速度+0 这种节奏），
    # 一行四格才排得开。
    names = [short_prop(data, key) for key in shown]
    bases = [n[:-1] if n.endswith("%") else n for n in names]
    dup = {b for b in bases if bases.count(b) > 1}
    marks = tuple(
        StatMark(
            key=key,
            name=(names[i] if bases[i] in dup else bases[i]),
            hit=key in present,
            pending=key in pending,
        )
        for i, key in enumerate(shown)
    )
    return marks, len(have)


def score_relic(
    relic: Relic,
    char: CharacterScore,
    data: GameData,
    max_level: int = MAX_RELIC_LEVEL,
) -> ScoreBreakdown:
    """单件遗器对单个角色的评分。

    未生效的第 4 条副词条（面板「+3 可激活」）分两处处理：
      - 当前分不算：+0 时它确实没有给角色任何数值
      - 满级区间要算：+3 那次强化是**用来激活它**的，之后 4 次才是强化。
        所以剩下的强化次数要减 1，同时把它激活后的基础值加进副词条那一段。
        不减这个 1，上界会凭空多出一次强化；不加它的基础值，下界会凭空少一条词条。
    """
    main_weight = char.main.get(str(relic.slot), {}).get(relic.main_key, 0.0)
    main_part = (relic.level + 1) / 16.0 * main_weight

    active = [s for s in relic.substats if not s.pending]
    pending = [s for s in relic.substats if s.pending]

    raw = 0.0
    for sub in active:
        weight = char.weight.get(sub.key, 0.0)
        if weight <= 0:
            continue  # 该角色不吃的词条不参与，也不要求有数值表
        if sub.key not in data.rolls:
            raise MissingRollSpec(
                f"缺少词条 {sub.key} 的单次数值，请先跑 scripts/bootstrap_data.py"
            )
        raw += data.value_to_rolls(sub.key, sub.value) * weight

    pending_raw = 0.0
    for sub in pending:
        weight = char.weight.get(sub.key, 0.0)
        if weight <= 0 or sub.key not in data.rolls:
            continue
        pending_raw += data.value_to_rolls(sub.key, sub.value) * weight

    left = rolls_left(relic.level, max_level)
    # 满级时未生效的词条必然已经生效，直接并进当前分
    raw_now = raw + pending_raw if left == 0 else raw
    sub_part = raw_now / char.max_sub if char.max_sub > 0 else 0.0
    total = 0.5 * main_part + 0.5 * sub_part

    # --- 满级区间 ---
    # 主词条到 max_level 时 (L+1)/16 = 1，直接就是权重；副词条按剩余强化次数撑开。
    main_full = main_weight * (max_level + 1) / 16.0
    if char.max_sub > 0 and left > 0 and relic.substats:
        weights = [char.weight.get(s.key, 0.0) for s in relic.substats]
        # 激活未生效词条的那一次强化不产生数值增长，只让一条词条从无到有
        boosts = max(0, left - len(pending))
        raw_full = raw + pending_raw
        low_raw = raw_full + boosts * 0.1 * min(weights)
        high_raw = raw_full + boosts * 0.2 * max(weights)
        proj_low = 0.5 * main_full + 0.5 * low_raw / char.max_sub
        proj_high = 0.5 * main_full + 0.5 * high_raw / char.max_sub
    else:
        proj_low = proj_high = 0.5 * main_full + 0.5 * sub_part

    # 已满级：区间收敛成当前值，避免浮点误差让面板显示 12.0~12.0 这种区间
    if left == 0:
        proj_low = proj_high = total

    marks, sub_hits = _adapter_marks(relic, char, data)
    main_ok = main_adapted(char, relic.slot, relic.main_key)
    # 套装判定是三态：False 才否决；None（表没覆盖/套装名没读到）算「没校验」
    verdict = data.set_recommended(char.char_id, relic.slot, relic.set_id)
    return ScoreBreakdown(
        char_id=char.char_id,
        name=char.name,
        total=total,
        main_part=main_part,
        sub_part=sub_part,
        main_ok=main_ok,
        set_ok=verdict is not False,
        set_checked=verdict is not None,
        main_name=short_prop(data, relic.main_key) if relic.main_key else "",
        marks=marks,
        hits=(1 if main_ok else 0) + sub_hits,
        proj_low=proj_low,
        proj_high=proj_high,
    )


def rank_relic(
    relic: Relic,
    chars: Iterable[CharacterScore],
    data: GameData,
    top_n: int | None = 5,
    vetoed: list[ScoreBreakdown] | None = None,
) -> list[ScoreBreakdown]:
    """全角色打分并降序排列，先否决再排名。top_n=None 返回全部。

    两道否决（任何一道不过就不进榜）：
        1. 主词条不适配：该角色对这件的主词条权重为 0。给速度角色一件防御%
           躯干，它排第几都没有意义。
        2. 套装不在该角色的推荐列表里（官方推荐表，见 GameData.set_allowed）。
    榜上只留「真的能穿」的角色，所以显示的条数可能少于 top_n。

    `vetoed` 传入一个列表，会把被否决的评分结果追加进去——面板用它显示
    「排除了几个」，测试用它断言否决原因。不传就只关心幸存者。

    排序用「满级上界」而不是当前得分：一件 +0 的遗器当前分普遍很低，
    光看当前分排出来的名次几乎只反映主词条，答不了「这件值得练给谁」。
    """
    if not relic.main_key:
        raise ScoreError("遗器缺少主词条，无法打分")
    ranked: list[ScoreBreakdown] = []
    for c in chars:
        b = score_relic(relic, c, data)
        if not b.main_ok or not b.set_ok:
            if vetoed is not None:
                vetoed.append(b)
            continue
        ranked.append(b)
    ranked.sort(key=lambda b: (b.proj_high, b.total), reverse=True)
    return ranked if top_n is None else ranked[:top_n]
