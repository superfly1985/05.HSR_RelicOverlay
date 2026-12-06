"""命令行入口。

    hsr-overlay doctor                     检查数据文件齐备性
    hsr-overlay weights <score.json>       统计权重表
    hsr-overlay rank <relics.json>         单件遗器全角色 Top N
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .importer import load_relics
from .models import RollSpec
from .scoring import rank_relic
from .weights import load_name_map, load_srs_scores

DATA_DIR = Path(__file__).resolve().parents[2] / "data"

REQUIRED = {
    "srs_score.json": "全角色权重 + max，来源 Mar-7th/StarRailScore",
    "stat_rolls.json": "副词条单次数值 {key: {base, step}}，来源游戏数据表 RelicSubAffixConfig",
    "characters.json": "角色ID -> 名字 {charId: name}",
    "relic_library.json": "抓包导出的全背包遗器库",
}


def cmd_doctor(_: argparse.Namespace) -> int:
    print(f"数据目录: {DATA_DIR}\n")
    ok = True
    for name, desc in REQUIRED.items():
        p = DATA_DIR / name
        if p.exists():
            size = p.stat().st_size
            print(f"  [OK]   {name:<22} {size / 1024:>8.1f} KB  {desc}")
        else:
            ok = False
            print(f"  [MISS] {name:<22} {'':>8}      {desc}")
    print()
    if not ok:
        print("缺少数据文件。stat_rolls.json 与 characters.json 需从游戏数据表生成，")
        print("不接受手工估值——数值错误会直接导致全部分数失真。")
    return 0 if ok else 1


def cmd_weights(args: argparse.Namespace) -> int:
    chars = load_srs_scores(args.path)
    print(f"角色数: {len(chars)}")
    sample = next(iter(chars.values()))
    print(f"样例 角色 {sample.char_id}: 部位 {len(sample.main)} 个, "
          f"副词条权重 {len(sample.weight)} 项, max={sample.max_sub}")
    return 0


def cmd_rank(args: argparse.Namespace) -> int:
    chars = load_srs_scores(DATA_DIR / "srs_score.json")
    names_path = DATA_DIR / "characters.json"
    if names_path.exists():
        names = load_name_map(names_path)
        chars = {
            cid: type(c)(c.char_id, c.main, c.weight, c.max_sub, names.get(cid, cid))
            for cid, c in chars.items()
        }

    rolls: dict[str, RollSpec] = {}
    rolls_path = DATA_DIR / "stat_rolls.json"
    if rolls_path.exists():
        raw = json.loads(rolls_path.read_text(encoding="utf-8"))
        rolls = {k: RollSpec(float(v["base"]), float(v["step"])) for k, v in raw.items()}

    relics = load_relics(args.relics)
    print(f"遗器 {len(relics)} 件，角色 {len(chars)} 个\n")

    for relic in relics[: args.limit]:
        try:
            top = rank_relic(relic, chars.values(), rolls, top_n=args.top)
        except Exception as exc:  # noqa: BLE001 数据未齐时给出可读原因
            print(f"{relic.relic_id or relic.set_id} 部位{relic.slot}: 无法打分 — {exc}")
            continue
        print(f"[{relic.set_id} {relic.slot}] +{relic.level} "
              f"主 {relic.main_key} {relic.main_value:g}")
        for i, b in enumerate(top, 1):
            print(f"   {i}. {b.name:<10} {b.percent:>5.1f}%  "
                  f"(主 {b.main_part * 100:.0f} / 副 {b.sub_part * 100:.0f})")
        print()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hsr-overlay")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("doctor", help="检查数据文件").set_defaults(func=cmd_doctor)

    p_w = sub.add_parser("weights", help="统计权重表")
    p_w.add_argument("path", type=Path)
    p_w.set_defaults(func=cmd_weights)

    p_r = sub.add_parser("rank", help="单件遗器全角色评分")
    p_r.add_argument("relics", type=Path)
    p_r.add_argument("--top", type=int, default=5)
    p_r.add_argument("--limit", type=int, default=5, help="最多处理几件")
    p_r.set_defaults(func=cmd_rank)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
