"""解析抓包导出的遗器库。

抓包工具：IceDynamix/reliquary-archiver，输出格式基于 kel-z/HSR-Scanner。

注意：具体字段名尚未用真实样本核对（见 docs/04-技术方案.md 待验证 V1/V2）。
因此这里不做写死的字段假设，而是用 DEFAULT_FIELD_MAP 的候选键名做宽松匹配，
并允许 data/field_map.json 覆盖。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from .models import Relic, SubStat

# 候选键名（按优先级）。用真实样本核对后收敛为唯一键。
DEFAULT_FIELD_MAP: dict[str, list[str]] = {
    "relics_root": ["relics"],
    "id": ["id", "uid", "relic_id"],
    "slot": ["slot_id", "slot", "part"],
    "set_id": ["set_id", "setId"],
    "level": ["level"],
    "rarity": ["rarity"],
    "main_key": ["main_stat", "mainStat", "main"],
    "main_value": ["main_value", "mainValue", "main_amount"],
    "substats": ["substats", "sub_affix", "subs"],
    "sub_key": ["key", "stat", "affix"],
    "sub_value": ["value", "amount"],
    "equipped_by": ["equipped_by", "equippedBy", "location", "owner"],
}

# 部位别名 -> SRS 部位键。待 V2 用真实样本核对。
SLOT_ALIASES: dict[str, str] = {
    "head": "1", "头部": "1",
    "hands": "2", "手部": "2",
    "body": "3", "躯干": "3",
    "feet": "4", "脚部": "4",
    "planarsphere": "5", "位面球": "5",
    "linkrope": "6", "连结绳": "6",
}


def _pick(obj: Mapping[str, Any], keys: list[str]) -> Any:
    for k in keys:
        if k in obj and obj[k] is not None:
            return obj[k]
    return None


def _norm_slot(raw: Any) -> str:
    text = str(raw).strip()
    if text in {"1", "2", "3", "4", "5", "6"}:
        return text
    alias = SLOT_ALIASES.get(text.lower().replace("_", "").replace(" ", ""))
    if alias:
        return alias
    raise ValueError(f"无法识别部位: {raw!r}，请补 SLOT_ALIASES")


def load_relics(
    path: str | Path,
    field_map: Mapping[str, list[str]] | None = None,
) -> list[Relic]:
    """读取遗器库 JSON。"""
    fm = dict(DEFAULT_FIELD_MAP)
    if field_map:
        fm.update(field_map)

    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(payload, dict):
        items = _pick(payload, fm["relics_root"])
        if items is None:
            raise ValueError("JSON 中找不到 relics 数组，结构可能与预期不符")
    elif isinstance(payload, list):
        items = payload
    else:
        raise ValueError(f"不支持的顶层类型: {type(payload).__name__}")

    relics: list[Relic] = []
    for raw in items:
        subs = []
        for s in _pick(raw, fm["substats"]) or []:
            key = _pick(s, fm["sub_key"])
            val = _pick(s, fm["sub_value"])
            if key is None or val is None:
                continue
            subs.append(SubStat(key=str(key), value=float(val)))

        relics.append(
            Relic(
                relic_id=str(_pick(raw, fm["id"]) or ""),
                slot=_norm_slot(_pick(raw, fm["slot"])),
                set_id=str(_pick(raw, fm["set_id"]) or ""),
                level=int(_pick(raw, fm["level"]) or 0),
                rarity=int(_pick(raw, fm["rarity"]) or 0),
                main_key=str(_pick(raw, fm["main_key"]) or ""),
                main_value=float(_pick(raw, fm["main_value"]) or 0.0),
                substats=subs,
                equipped_by=(
                    str(_pick(raw, fm["equipped_by"]))
                    if _pick(raw, fm["equipped_by"]) is not None
                    else None
                ),
            )
        )
    return relics
