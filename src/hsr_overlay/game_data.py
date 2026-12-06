"""游戏数据层：数值吸附 + 主词条查表。

三个用途：
1. 从遗器实际词条数值反推「命中次数」——SRS 的口径不是「值 / 基础值」，
   而是 (基础次数 c + 0.1 × 提升次数 k) × 权重。
2. 词条数值是**离散的**：只能是 base + k×step 这几种。所以 OCR 读出来的
   数字不必精确，吸附到最近的合法值即可——数字识别最怕的「差一点点」正好被吃掉。
3. 主词条数值随等级线性：value = base + level × step，用于校验 OCR 读到的值。

数据全部来自 data/，由 scripts/bootstrap_data.py 生成。代码内不写任何数值常量。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Mapping

from .models import AffixInfo, RollSpec, SetRecommend


class SnapError(ValueError):
    """数值无法吸附到任何合法词条档位。"""


@dataclass(frozen=True, slots=True)
class SnapResult:
    """一次词条数值吸附的结果。"""

    prop: str
    raw: float  # OCR 读到的原始值
    value: float  # 吸附后的合法值
    count: int  # 基础次数 c
    boost: int  # 提升次数 k
    error: float  # |raw - value|
    low_confidence: bool = False  # 偏差超过半个 step，可能看错了档位
    inferred: bool = False  # 数值没读到，按该词条的基础值反推
    pending: bool = False  # 面板上的「（+3 可激活）」第 4 条，当前尚未生效

    @property
    def rolls(self) -> float:
        """SRS 口径的等效次数：c + 0.1k。"""
        return self.count + 0.1 * self.boost


class GameData:
    """data/ 目录下的全部游戏数据。"""

    def __init__(
        self,
        rolls: Mapping[str, RollSpec],
        main_affixes: Mapping[str, Mapping[str, Mapping[str, float]]],
        affix_names: Mapping[str, AffixInfo],
        characters: Mapping[str, str],
        relic_sets: Mapping[str, str],
        meta: Mapping[str, object] | None = None,
        recommend: Mapping[str, SetRecommend] | None = None,
        recommend_meta: Mapping[str, object] | None = None,
    ) -> None:
        self.rolls = dict(rolls)
        self.main_affixes = {s: dict(v) for s, v in main_affixes.items()}
        self.affix_names = dict(affix_names)
        self.characters = dict(characters)
        self.relic_sets = dict(relic_sets)
        self.meta = dict(meta or {})
        # 角色推荐套装。缺失（老数据 / 单测手搓数据）时为空：全部不否决，
        # 行为与「没有这个功能」完全一致，不会因为没数据把榜清空。
        self.recommend = dict(recommend or {})
        self.recommend_meta = dict(recommend_meta or {})

    # --- 推荐套装 ---

    def set_recommended(self, char_id: str, slot: str, set_id: str | int) -> bool | None:
        """这件遗器的套装，对该角色是不是「推荐」。

        返回三态，因为「不推荐」和「判不了」必须分开：
            True   明确在推荐列表里
            False  明确不在推荐列表里 → 否决
            None   没有依据（新角色没数据 / 套装名没读到 / 套装比快照新）→
                   放行，但面板会标 `?` 说明这一道没校验

        「判不了」一律放行：误杀一件好遗器（用户会照着分丢掉它）比多显示一个
        不该出现的角色严重得多。

        外圈（1~4）比 cavern 列表，内圈（5~6）比 planar 列表，不能混。
        """
        rec = self.recommend.get(str(char_id))
        if rec is None:
            return None
        if not set_id:
            return None
        try:
            sid = int(set_id)
        except (TypeError, ValueError):
            return None
        if str(slot) in ("1", "2", "3", "4"):
            pool, ceiling = rec.cavern, int(self.recommend_meta.get("max_cavern_id", 0))
        else:
            pool, ceiling = rec.planar, int(self.recommend_meta.get("max_planar_id", 0))
        if sid > ceiling:
            # 快照之后新增的套装：表里不可能有，判不了，不能因此否决
            return None
        return sid in pool

    # --- 主词条 ---

    def main_value(self, slot: str, prop: str, level: int) -> float:
        """主词条在指定等级的实际数值。"""
        cfg = self.main_affixes.get(str(slot), {}).get(prop)
        if cfg is None:
            raise KeyError(f"部位 {slot} 没有主词条 {prop}")
        return cfg["base"] + level * cfg["step"]

    def main_props(self, slot: str) -> list[str]:
        return list(self.main_affixes.get(str(slot), {}))

    def match_main(self, slot: str, level: int, prop: str, value: float) -> float:
        """校验 OCR 读到的主词条数值，返回标准值。

        主词条档位由 (部位, 词条, 等级) 唯一确定，读到偏差只可能是识别误差。
        """
        expect = self.main_value(slot, prop, level)
        if expect <= 0:
            return value
        # 容差取「相邻档位间距」的一半：跨级误读会被拒，小数抖动会被吸收
        gap = abs(self.main_affixes[str(slot)][prop]["step"]) or expect
        tol = max(gap * 0.5, expect * 0.005)
        if abs(value - expect) <= tol:
            return expect
        raise SnapError(
            f"主词条 {prop} 在部位 {slot} +{level} 应为 {expect:g}，读到 {value:g}（容差 {tol:.3g}）"
        )

    # --- 副词条 ---

    def snap(self, prop: str, value: float) -> SnapResult:
        """把副词条数值吸附到 (基础次数, 提升次数)。

        相邻合法值只差一个 step，所以「最接近的合法值」几乎总是对的。
        歧义说明：当总步数很高时，同一个数值可以有两种解读，例如 40 步
        既可以是「4 次命中全满」也可以是「5 次命中全底」。枚举按 c 递增，
        取严格更小的误差，因此歧义时取**命中次数更少**的那个（偏保守）。
        """
        spec = self.rolls.get(prop)
        if spec is None:
            raise SnapError(f"缺少词条 {prop} 的单次数值，请先跑 scripts/bootstrap_data.py")

        best: tuple[float, int, int, float] | None = None
        # 从 c=1 起枚举：副词条既然出现在面板上，至少命中过一次。允许 c=0 会让
        # 一个读错的小数值（例如把速度 2.6 读成 0.026）安静地吸附成 0.0，
        # 表面上"有效"实则错得离谱。宁可报错让人复核。
        for count in range(1, spec.max_hits + 1):
            for boost in range(0, count * spec.max_steps + 1):
                candidate = spec.base * count + spec.step * boost
                err = abs(candidate - value)
                if best is None or err < best[0]:
                    best = (err, count, boost, candidate)
        assert best is not None
        err, count, boost, candidate = best

        # 容差取半个 base：相邻档位间距是 step，但跨 c 的间距是 base。
        # 偏差小于半个 base，说明档位判断不会错位；再大就可能读成了另一个数值。
        if err > spec.base * 0.5:
            raise SnapError(
                f"{prop} 读到的 {value:g} 距最近合法值 {candidate:g} 差 {err:.3g}，超出容差"
            )
        # 偏差超过半个 step：档位虽然定了，但很可能是识别误差，标出来给人复核
        return SnapResult(
            prop=prop,
            raw=value,
            value=candidate,
            count=count,
            boost=boost,
            error=err,
            low_confidence=err > spec.step * 0.5,
        )

    def legal_values(self, prop: str) -> list[float]:
        """该词条在 5 星遗器上的全部合法数值，供调试与吸附自检。"""
        spec = self.rolls.get(prop)
        if spec is None:
            return []
        out = {
            round(spec.base * c + spec.step * k, 6)
            for c in range(spec.max_hits + 1)
            for k in range(c * spec.max_steps + 1)
        }
        return sorted(out)

    def value_to_rolls(self, prop: str, value: float) -> float:
        """便捷方法：直接取 SRS 等效次数。"""
        return self.snap(prop, value).rolls

    # --- 中文名反查（OCR 用） ---

    @cached_property
    def name_index(self) -> dict[str, list[str]]:
        """中文显示名 -> 可能对应的词条键（同名可分 flat / percent 两种）。"""
        index: dict[str, list[str]] = {}
        for prop, info in self.affix_names.items():
            index.setdefault(info.name, []).append(prop)
        return index

    def resolve_affix(self, name: str, percent: bool) -> str | None:
        """按中文名 + 是否百分比，定位词条键。同名歧义时用 percent 区分。"""
        props = self.name_index.get(name)
        if not props:
            return None
        for prop in props:
            if self.affix_names[prop].percent == percent:
                return prop
        return None

    @cached_property
    def set_name_list(self) -> list[str]:
        return list(self.relic_sets.values())


def _load(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def load_game_data(data_dir: str | Path) -> GameData:
    """读取 data/ 下 bootstrap_data.py 生成的文件。"""
    d = Path(data_dir)
    missing = [
        n
        for n in (
            "stat_rolls.json",
            "main_affixes.json",
            "affix_names.json",
            "characters.json",
            "relic_sets.json",
        )
        if not (d / n).is_file()
    ]
    if missing:
        raise FileNotFoundError(
            f"{d} 缺少 {', '.join(missing)}；请先运行 scripts/bootstrap_data.py"
        )

    rolls = {
        k: RollSpec(
            base=float(v["base"]),
            step=float(v["step"]),
            max_hits=int(v.get("max_hits", 5)),
            max_steps=int(v.get("max_steps", 2)),
        )
        for k, v in _load(d / "stat_rolls.json").items()
    }
    affix_names = {
        k: AffixInfo(name=str(v["name"]), percent=bool(v["percent"]))
        for k, v in _load(d / "affix_names.json").items()
    }
    meta_path = d / "meta.json"
    meta = _load(meta_path) if meta_path.is_file() else {}

    # 推荐套装是可选文件：没有它也能跑（全部不否决），只是少了套装这一道。
    recommend: dict[str, SetRecommend] = {}
    recommend_meta: dict[str, object] = {}
    rec_path = d / "relic_recommend.json"
    if rec_path.is_file():
        raw = _load(rec_path)
        recommend_meta = dict(raw.get("meta", {}))
        for cid, row in raw.get("characters", {}).items():
            recommend[str(cid)] = SetRecommend(
                cavern=frozenset(int(x) for x in row.get("sets", [])),
                planar=frozenset(int(x) for x in row.get("planar", [])),
            )

    return GameData(
        rolls=rolls,
        main_affixes=_load(d / "main_affixes.json"),
        affix_names=affix_names,
        characters=_load(d / "characters.json"),
        relic_sets=_load(d / "relic_sets.json"),
        meta=meta,
        recommend=recommend,
        recommend_meta=recommend_meta,
    )
