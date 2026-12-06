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
    """一条副词条。key 为 SRS 词条键，如 CriticalChanceBase。"""

    key: str
    value: float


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
    """单个副词条的单次 roll 数值规格。必须来自游戏数据表。"""

    base: float
    step: float


@dataclass(frozen=True, slots=True)
class ScoreBreakdown:
    """一件遗器对某个角色的评分结果。"""

    char_id: str
    name: str
    total: float  # 0~1
    main_part: float
    sub_part: float

    @property
    def percent(self) -> float:
        return round(self.total * 100, 1)
