"""从上游数据仓库生成本工具所需的运行数据。

为什么要生成而不是写死在代码里：
    副词条单次数值差 0.1，乘 6 次 roll 再归一化，最终可能偏好几个百分点，
    而这个数字是玩家拿来决定「留还是分」的。所以所有数值必须来自游戏数据表。

输入（两个本地克隆，需自行 git clone）：
    --starrailres  Mar-7th/StarRailRes 仓库根目录（读 index_new/cn/*.json）
    --srs          Mar-7th/StarRailScore 仓库根目录（读 score.json）

输出（写入 --out，默认 <repo>/data）：
    srs_score.json     全角色权重 + max（原样复制）
    stat_rolls.json    5 星副词条 {property: {base, step, max_hits}}
    main_affixes.json  5 星主词条 {slot: {property: {base, step}}}
    characters.json    角色 ID -> 中文名
    affix_names.json   词条键 -> {name, percent}（OCR 中文名反查）
    relic_sets.json    套装 ID -> 中文名（OCR 套装模糊匹配）
    meta.json          生成溯源：上游 commit、数量、校验结果

生成完会做一致性校验，SRS 用到的每个词条键、每个角色 ID 都必须在游戏数据里
找得到；缺一个就报错退出，不允许「部分可用」。
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

RARITY = "5"  # 只处理 5 星遗器
SUB_MAX_HITS = 5  # 单条副词条最多命中次数：初始 1 次 + +3/+6/+9/+12/+15 五次强化中的 4 次

SLOTS = ["1", "2", "3", "4", "5", "6"]


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def normalize_char_name(name: str) -> str:
    """把游戏数据表里的占位符名字换成可显示的称呼。

    开拓者（8001~8010，七种命途形态）在表里写作 {NICKNAME}，因为名字由玩家
    自定义。原样输出的话评分榜会出现「top1 = {NICKNAME}」，看不出是谁。
    """
    if not name or "{" in name:
        return "开拓者"
    return name


def git_head(repo: Path) -> str:
    try:
        out = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
        return out.stdout.strip()
    except Exception:  # noqa: BLE001 溯源信息拿不到不算失败
        return "unknown"


def build(data_cn: Path, srs_dir: Path) -> dict[str, object]:
    sub_cfg = read_json(data_cn / "relic_sub_affixes.json")
    main_cfg = read_json(data_cn / "relic_main_affixes.json")
    characters = read_json(data_cn / "characters.json")
    properties = read_json(data_cn / "properties.json")
    relic_sets = read_json(data_cn / "relic_sets.json")
    srs_score = read_json(srs_dir / "score.json")

    # --- 副词条单次数值（5 星） ---
    # step_num 是「每次命中最多取几个 step」：数值 = base × c + step × k，k ≤ c × step_num
    stat_rolls: dict[str, dict[str, float | int]] = {}
    for affix in sub_cfg[RARITY]["affixes"].values():
        stat_rolls[affix["property"]] = {
            "base": affix["base"],
            "step": affix["step"],
            "max_hits": SUB_MAX_HITS,
            "max_steps": int(affix["step_num"]),
        }

    # --- 主词条数值（5 星，键形如 "51" = 稀有度5 + 部位1） ---
    main_affixes: dict[str, dict[str, dict[str, float]]] = {}
    for slot in SLOTS:
        key = f"{RARITY}{slot}"
        if key not in main_cfg:
            raise KeyError(f"relic_main_affixes.json 中找不到 {key}")
        main_affixes[slot] = {
            affix["property"]: {"base": affix["base"], "step": affix["step"]}
            for affix in main_cfg[key]["affixes"].values()
        }

    # --- 角色 ID -> 名字 ---
    # 8001~8010 是开拓者的各个命途形态，游戏数据表里名字是占位符 {NICKNAME}
    # （玩家可以自定义主角名），直接用会出现「top1 = {NICKNAME}」这种输出。
    char_names = {str(c["id"]): normalize_char_name(c["name"])
                  for c in characters.values()}

    # --- 词条显示名（OCR 反查用） ---
    affix_keys = set(stat_rolls) | {p for s in main_affixes.values() for p in s}
    affix_names: dict[str, dict[str, object]] = {}
    for prop in sorted(affix_keys):
        info = properties.get(prop)
        if not info or not info.get("name"):
            raise KeyError(f"properties.json 中缺少 {prop} 的显示名")
        affix_names[prop] = {"name": info["name"], "percent": bool(info["percent"])}

    set_names = {str(s["id"]): s["name"] for s in relic_sets.values()}

    # --- 一致性校验 ---
    problems: list[str] = []
    for char_id, cfg in srs_score.items():
        if char_id not in char_names:
            problems.append(f"SRS 角色 {char_id} 在 characters.json 中不存在")
        for slot, weights in (cfg.get("main") or {}).items():
            if slot not in main_affixes:
                problems.append(f"角色 {char_id} 的部位 {slot} 非法")
                continue
            for prop in weights:
                if prop not in main_affixes[slot]:
                    problems.append(f"角色 {char_id} 部位 {slot} 主词条 {prop} 无对应数值")
        for prop in (cfg.get("weight") or {}):
            if prop not in stat_rolls:
                problems.append(f"角色 {char_id} 副词条 {prop} 无对应数值")
    for slot, props in main_affixes.items():
        if not props:
            problems.append(f"部位 {slot} 主词条为空")
    if problems:
        print("数据一致性校验失败：", file=sys.stderr)
        for p in dict.fromkeys(problems):
            print(f"  - {p}", file=sys.stderr)
        raise SystemExit(1)

    return {
        "srs_score.json": srs_score,
        "stat_rolls.json": stat_rolls,
        "main_affixes.json": main_affixes,
        "characters.json": char_names,
        "affix_names.json": affix_names,
        "relic_sets.json": set_names,
        "meta.json": {
            "generated_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
            "rarity": RARITY,
            "sub_max_hits": SUB_MAX_HITS,
            "sub_affix_count": len(stat_rolls),
            "main_affix_count": sum(len(v) for v in main_affixes.values()),
            "character_count": len(char_names),
            "srs_character_count": len(srs_score),
            "relic_set_count": len(set_names),
            "sources": {
                "StarRailRes": {"commit": git_head(data_cn.parent.parent)},
                "StarRailScore": {"commit": git_head(srs_dir)},
            },
        },
    }


def main(argv: list[str] | None = None) -> int:
    repo = Path(__file__).resolve().parents[1]
    ap = argparse.ArgumentParser(description="生成 data/ 下的运行数据")
    ap.add_argument("--starrailres", type=Path, required=True, help="StarRailRes 仓库根目录")
    ap.add_argument("--srs", type=Path, required=True, help="StarRailScore 仓库根目录")
    ap.add_argument("--out", type=Path, default=repo / "data")
    ap.add_argument("--lang", default="cn", help="StarRailRes 语言目录，默认 cn")
    args = ap.parse_args(argv)

    data_cn = args.starrailres / "index_new" / args.lang
    if not data_cn.is_dir():
        print(f"找不到语言数据目录: {data_cn}", file=sys.stderr)
        return 1
    if not (args.srs / "score.json").is_file():
        print(f"找不到 {args.srs / 'score.json'}", file=sys.stderr)
        return 1

    payload = build(data_cn, args.srs)

    args.out.mkdir(parents=True, exist_ok=True)
    for name, content in payload.items():
        path = args.out / name
        if name == "srs_score.json":
            path.write_text(
                json.dumps(content, ensure_ascii=False, indent=4), encoding="utf-8"
            )
        else:
            path.write_text(
                json.dumps(content, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        print(f"  写入 {name:<20} {path.stat().st_size / 1024:>7.1f} KB")

    meta = payload["meta.json"]
    print(
        f"\n角色 {meta['character_count']} / 副词条 {meta['sub_affix_count']} / "
        f"主词条 {meta['main_affix_count']} / 套装 {meta['relic_set_count']}"
    )
    print("一致性校验通过。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
