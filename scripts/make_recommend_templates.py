"""生成两张「人工补数据」的待填表（CSV，UTF-8 BOM，Excel 双击可直接开）。

为什么要这两张表：
    官方 AvatarRelicRecommend 快照只覆盖到「62 个角色 / 外圈套装 ≤120 / 内圈 ≤316」，
    游戏一更新，新角色（1501 火花、1505 绯英、1506 银狼LV.999、1513 砂金•戏浪…）
    和 28 个新套装就整块落在快照外面。快照里没有的东西，程序只能「判不了」→
    放行 + 标 `?`，于是打分榜看起来像是「乱推荐」（实测把 129 号套装排给了忘归人）。

    既然补数据这件事要人工来做，就不要让人从空白开始填：**已知的先填好**，
    只留真正缺的格子。上游有多新，这两张表就多新——重跑一次就有新缺口清单。

两张表的分工（方向不同，因为来源不同）：

    sets_to_chars.csv   套装 → 推荐角色。对应游戏/wiki 里「这套装谁用」的视角，
                        也是这次 129 号套装出错的直接缺口（14+14 个新套装）。
    chars_to_mains.csv  角色 → 推荐主词条 / 推荐套装。对应「这个角色带什么」的视角，
                        缺的是 37 个新角色；已经有的 62 个从官方 PropertyList 填好。

用法：
    python scripts/make_recommend_templates.py            # 写到 data/manual/
    python scripts/make_recommend_templates.py --out xxx  # 换个目录
"""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
RAW = DATA / "upstream" / "AvatarRelicRecommend.json"

# 官方 PropertyList 里的部位代号 → 面板上的部位
SLOT_BY_TYPE = {"BODY": "躯干", "FOOT": "脚部", "NECK": "位面球", "OBJECT": "连结绳"}
SLOT_ORDER = ["躯干", "脚部", "位面球", "连结绳"]


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def affix_label(key: str, names: dict[str, dict]) -> str:
    info = names.get(key) or {}
    label = str(info.get("name") or key)
    return f"{label}%" if info.get("percent") else label


def write_csv(path: Path, header: list[str], rows: list[list[str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # utf-8-sig：不加 BOM 的话 Excel 会按本地代码页读，中文全变成问号
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(rows)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=str(DATA / "manual"))
    args = parser.parse_args()
    out = Path(args.out)

    chars = load(DATA / "characters.json")            # {id: 名字}
    sets = load(DATA / "relic_sets.json")             # {id: 名字}
    names = load(DATA / "affix_names.json")           # {key: {name, percent}}
    raw = load(RAW)                                   # 官方推荐表（含 PropertyList）
    rec = load(DATA / "relic_recommend.json")         # 已导入的 {角色: {sets, planar}}
    meta = rec.get("meta", {})
    max_cavern = int(meta.get("max_cavern_id") or 0)
    max_planar = int(meta.get("max_planar_id") or 0)
    avatar_by_id = {str(row["AvatarID"]): row for row in raw}

    # --- 表 1：套装 → 推荐角色 ---------------------------------------------
    set_rows: list[list[str]] = []
    for sid, sname in sorted(sets.items(), key=lambda kv: int(kv[0])):
        kind = "外圈" if int(sid) < 300 else "内圈"
        limit, field = (max_cavern, "sets") if kind == "外圈" else (max_planar, "planar")
        covered = int(sid) <= limit
        holders = [
            chars.get(cid, cid)
            for cid, info in rec.get("characters", {}).items()
            if int(sid) in (info.get(field) or [])
        ]
        set_rows.append([sid, sname, kind, "有" if covered else "无（请补）", "、".join(holders)])
    write_csv(out / "sets_to_chars.csv",
              ["套装ID", "套装名", "类型", "官方快照是否覆盖", "推荐角色（顿号分隔，可留空）"],
              set_rows)

    # --- 表 2：角色 → 推荐主词条 / 推荐套装 ---------------------------------
    char_rows: list[list[str]] = []
    for cid, cname in sorted(chars.items(), key=lambda kv: int(kv[0])):
        row = avatar_by_id.get(str(cid))
        mains = {v: "" for v in SLOT_ORDER}
        subs = ""
        if row:
            for item in row.get("PropertyList") or []:
                slot = SLOT_BY_TYPE.get(str(item.get("RelicType") or ""))
                if slot:
                    mains[slot] = affix_label(str(item.get("PropertyType") or ""), names)
            subs = "、".join(affix_label(k, names) for k in row.get("SubAffixPropertyList") or [])
        info = rec.get("characters", {}).get(cid) or {}
        set_names = "、".join(sets.get(str(s), str(s)) for s in info.get("sets") or [])
        planar_names = "、".join(sets.get(str(p), str(p)) for p in info.get("planar") or [])
        char_rows.append([
            cid, cname, "有" if row else "无（请补）",
            set_names, planar_names,
            mains["躯干"], mains["脚部"], mains["位面球"], mains["连结绳"], subs,
        ])
    write_csv(out / "chars_to_mains.csv",
              ["角色ID", "角色名", "官方快照是否覆盖",
               "外圈套装（4件，顿号分隔）", "内圈套装（2件，顿号分隔）",
               "躯干主词条", "脚部主词条", "位面球主词条", "连结绳主词条",
               "推荐副词条（可选，顿号分隔）"],
              char_rows)

    missing_sets = [r for r in set_rows if r[3].startswith("无")]
    missing_chars = [r for r in char_rows if r[2].startswith("无")]
    print(f"已写出：{out}")
    print(f"  sets_to_chars.csv   {len(set_rows)} 行，其中 {len(missing_sets)} 个套装无官方数据")
    print(f"  chars_to_mains.csv  {len(char_rows)} 行，其中 {len(missing_chars)} 个角色无官方数据")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
