"""数据模型。

字段命名对齐 SRS / HSR-Scanner 导出格式（SRS 的 score.json 结构已核实）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping

# 部位键与游戏内名称的对应（SRS 的 main 用 "1"~"6" 作为键）
SLOT_NAMES: dict[str, str] = {
    "1": "头部",
    "2": "手部",
    "3": "躯干",
    "4": "脚部",
    "5": "位面球",
    "6": "连结绳",
}


@dataclass(frozen=True, slots=True)
class SubStat:
    """一条副词条。key 为 SRS 词条键，如 CriticalChanceBase。

    pending=True 表示面板上写着「（+3 可激活）」的第 4 条：它在 +0 时还没生效，
    当前分里不能算，但 +3 之后一定生效、之后还会跟着强化——所以满级区间必须算它。
    """

    key: str
    value: float
    pending: bool = False


@dataclass(slots=True)
class Relic:
    """一件遗器。"""

    relic_id: str
    slot: str  # "1"~"6"
    set_id: str
    level: int
    rarity: int
    main_key: str
    main_value: float
    substats: list[SubStat] = field(default_factory=list)
    equipped_by: str | None = None  # 装备者角色 ID，抓包数据可得


@dataclass(frozen=True, slots=True)
class CharacterScore:
    """一个角色的打分配置，对应 score.json 中的一个条目。"""

    char_id: str
    main: Mapping[str, Mapping[str, float]]  # slot -> {statKey: weight}
    weight: Mapping[str, float]  # statKey -> weight
    max_sub: float  # 副词条理论最大加权值，用于归一化
    name: str = ""


@dataclass(frozen=True, slots=True)
class RollSpec:
    """单个副词条的单次 roll 数值规格。必须来自游戏数据表。

    一条副词条的数值 = base × c + step × k
        c 为基础次数（即命中次数）
        k 为提升次数，每次命中最多取 max_steps 个 step（游戏数据表里的 StepNum）
    所以 k 的上限是 c × max_steps，不是 c。
    """

    base: float
    step: float
    max_hits: int = 5  # 单条副词条最多命中次数
    max_steps: int = 2  # 每次命中最多几个 step（StepNum）


@dataclass(frozen=True, slots=True)
class AffixInfo:
    """词条的显示信息，用于把 OCR 读到的中文名反查成词条键。"""

    name: str
    percent: bool


@dataclass(frozen=True, slots=True)
class SetRecommend:
    """一个角色的推荐套装（来自官方遗器推荐表）。

    外圈（洞窟套装，部位 1~4）与内圈（位面饰品，部位 5~6）是两份独立的列表：
    一件躯干的套装不可能拿内圈列表去比。合成一个集合会让「位面球套装名恰好
    等于某个洞窟套装」这种巧合通过检查，所以分开存。
    """

    cavern: frozenset[int] = frozenset()
    planar: frozenset[int] = frozenset()


@dataclass(frozen=True, slots=True)
class StatMark:
    """一条「该角色是否吃这条副词条」的标记，用于面板上的 +1 / +0 序列。"""

    key: str
    name: str  # 短名，如 暴伤 / 暴率 / 速度
    hit: bool  # 遗器上确实有这条副词条
    pending: bool = False  # 这条是「+3 可激活」的第 4 条，还没生效


@dataclass(frozen=True, slots=True)
class ScoreBreakdown:
    """一件遗器对某个角色的评分结果。"""

    char_id: str
    name: str
    total: float  # 0~1
    main_part: float
    sub_part: float

    # --- 适配视图（面板「角色适配」区用的字段） ---
    main_ok: bool = False  # 主词条是否适配（不适配则面板上不显示主属性）
    set_ok: bool = True  # 套装是否在该角色推荐列表里（False = 直接否决，不进榜）
    set_checked: bool = False  # 套装这一道到底判了没有（False = 推荐表没覆盖，面板标 ?）
    main_name: str = ""  # 主词条短名
    marks: tuple[StatMark, ...] = ()  # 按该角色优势顺序排列的副词条命中标记
    hits: int = 0  # 适配属性数 = 主(0/1) + 命中的副词条条数
    proj_low: float = 0.0  # 强化到 +15 后的得分下界（0~1）
    proj_high: float = 0.0  # 强化到 +15 后的得分上界（0~1）

    @property
    def percent(self) -> float:
        return round(self.total * 100, 1)

    @property
    def final(self) -> float:
        """已满级时就是确定值；未满级取上界（用于排序，见 rank_relic）。"""
        return self.proj_high

    @property
    def settled(self) -> bool:
        """满级遗器的得分是确定的，没有区间可讲。"""
        return abs(self.proj_high - self.proj_low) < 1e-9
