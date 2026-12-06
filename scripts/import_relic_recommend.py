"""把官方「遗器推荐」表整理成打分要用的 relic_recommend.json。

数据从哪来：
    游戏客户端里的 AvatarRelicRecommend 表（每个角色推荐的内外圈套装）。官方
    遗器界面的「推荐」角标就是它，不是社区攻略的估计值。上游原始转储在
    data/upstream/AvatarRelicRecommend.json，逐版本替换这一个文件即可重跑。

为什么要有覆盖范围（max_cavern / max_planar）：
    快照永远落后于游戏。2.5 之后新增的套装这张表里不可能有，如果拿它当
    「不在这张表 = 不推荐」，新套装会被整套误杀——而误杀比漏判严重得多
    （好遗器被判成废品）。所以记下快照认识的最大套装 ID，超过它的套装一律
    不否决，交给人工判断。新角色同理：没有推荐数据就不否决。

用法：
    python scripts/import_relic_recommend.py
    python scripts/import_relic_recommend.py --raw some/newer/AvatarRelicRecommend.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
DEFAULT_RAW = DATA / "upstream" / "AvatarRelicRecommend.json"

# 遗器部位 -> 该部位吃「内圈」还是「外圈」推荐列表。
# 1~4（头/手/躯干/脚）是外圈（洞窟），5~6（位面球/连结绳）是内圈（差分宇宙/位面）。
CAVERN_SLOTS = {"1", "2", "3", "4"}
PLANAR_SLOTS = {"5", "6"}


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def build(raw: list[dict], characters: dict[str, str], relic_sets: dict[str, str]) -> dict:
    """校验并压缩成 {角色: {sets, planar}}。

    上游字段：
        Set4IDList  推荐的 4 件套（外圈）套装 ID，通常 3 个备选
        Set2IDList  推荐的内圈套装 ID
    """
    out: dict[str, dict[str, list[int]]] = {}
    unknown_sets: set[int] = set()
    unknown_chars: list[int] = []
    cavern_ids: set[int] = set()
    planar_ids: set[int] = set()

    for row in raw:
        aid = str(row["AvatarID"])
        sets = [int(x) for x in row.get("Set4IDList") or []]
        planar = [int(x) for x in row.get("Set2IDList") or []]
        if not sets or not planar:
            raise ValueError(f"角色 {aid} 的推荐套装列表为空，不要带着残数据往下走")
        if aid not in characters:
            unknown_chars.append(int(aid))
            continue
        for sid in sets + planar:
            if str(sid) not in relic_sets:
                unknown_sets.add(sid)
        cavern_ids.update(sets)
        planar_ids.update(planar)
        out[aid] = {"sets": sorted(set(sets)), "planar": sorted(set(planar))}

    if unknown_sets:
        # 套装名对不上意味着 relic_sets.json 与推荐表不同源，否决判断会全错
        raise ValueError(f"推荐表里有 relic_sets.json 不存在套装 ID：{sorted(unknown_sets)}")

    missing = [f"{cid}:{name}" for cid, name in characters.items() if cid not in out]
    meta = {
        "source": "AvatarRelicRecommend（游戏客户端官方遗器推荐表）",
        "raw_file": str(DEFAULT_RAW.relative_to(ROOT)).replace("\\", "/"),
        "raw_sha256": hashlib.sha256(DEFAULT_RAW.read_bytes()).hexdigest()[:16],
        "generated_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "avatar_count": len(out),
        "character_count": len(characters),
        "missing_count": len(missing),
        "max_cavern_id": max(cavern_ids),
        "max_planar_id": max(planar_ids),
    }
    return {"meta": meta, "characters": out, "unknown_characters": unknown_chars}


def main() -> int:
    ap = argparse.ArgumentParser(description="生成 data/relic_recommend.json")
    ap.add_argument("--raw", type=Path, default=DEFAULT_RAW, help="上游推荐表 JSON")
    ap.add_argument("--out", type=Path, default=DATA / "relic_recommend.json")
    args = ap.parse_args()

    raw = load(args.raw)
    characters = load(DATA / "characters.json")
    relic_sets = load(DATA / "relic_sets.json")
    built = build(raw, characters, relic_sets)

    args.out.write_text(json.dumps(built, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    meta = built["meta"]
    print(f"已写入 {args.out}")
    print(f"覆盖 {meta['avatar_count']}/{meta['character_count']} 个角色，"
          f"外圈最大套装 ID {meta['max_cavern_id']}、内圈 {meta['max_planar_id']}")
    if meta["missing_count"]:
        names = [n for cid, n in characters.items() if cid not in built["characters"]]
        print(f"缺推荐数据 {meta['missing_count']} 个（这些角色不做套装否决）：")
        print("  " + "、".join(names))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
