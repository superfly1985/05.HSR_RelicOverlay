"""加载 SRS 权重表（Mar-7th/StarRailScore 的 score.json）。

已核实的结构：
    {
      "1001": {
        "main":   {"1": {"HPDelta": 1}, "3": {"CriticalChanceBase": 0.1, ...}, ...},
        "weight": {"CriticalChanceBase": 0.1, "SpeedDelta": 1, ...},
        "max":    9.76
      }
    }
键为角色 ID（字符串数字），不是角色名。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Mapping

from .models import CharacterScore


def load_srs_scores(
    path: str | Path,
    names: Mapping[str, str] | None = None,
) -> dict[str, CharacterScore]:
    """读取 SRS 权重表。names 为可选的 角色ID -> 角色名 映射。"""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"score.json 顶层应为对象，实际为 {type(raw).__name__}")

    names = names or {}
    out: dict[str, CharacterScore] = {}
    for char_id, cfg in raw.items():
        if not isinstance(cfg, dict):
            continue
        main = {
            str(slot): {str(k): float(v) for k, v in weights.items()}
            for slot, weights in (cfg.get("main") or {}).items()
            if isinstance(weights, dict)
        }
        weight = {
            str(k): float(v) for k, v in (cfg.get("weight") or {}).items()
        }
        out[str(char_id)] = CharacterScore(
            char_id=str(char_id),
            main=main,
            weight=weight,
            max_sub=float(cfg.get("max") or 0.0),
            name=names.get(str(char_id), str(char_id)),
        )
    return out


def load_name_map(path: str | Path) -> dict[str, str]:
    """读取 角色ID -> 名字 映射。文件格式：{"1001": "三月七", ...}"""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return {str(k): str(v) for k, v in data.items()}
