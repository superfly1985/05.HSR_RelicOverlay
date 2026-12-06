"""命令行入口。

    hsr-overlay doctor                     数据与依赖自检
    hsr-overlay snap <词条> <数值>          短语料吸附自检（不打游戏也能验算）
    hsr-overlay values <词条>              列出该词条的全部合法数值
    hsr-overlay parse <txt> [--slot 3]     从 OCR 文本行解析（离线调试/回归）
    hsr-overlay read <png> [--slot 3]      从截图识别并出分
    hsr-overlay live [--slot 3]            截当前游戏窗口 → 识别 → 出分（演示 M2.3）
    hsr-overlay watch                      实时监听，翻遗器就出分（悬浮窗前身）
    hsr-overlay overlay                    悬浮窗：贴在游戏画面上显示评分
    hsr-overlay anchor [x y]               查看/修改卡片在窗口里的落点
    hsr-overlay capture [--grid]           存一张游戏窗口截图，用于版面校准
    hsr-overlay rank <relics.json>         抓包库模式：批量评分
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import scoring
from .format import format_prop, format_value, slot_name
from .game_data import GameData, load_game_data
from .importer import load_relics
from .models import Relic
from .scoring import rank_relic
from .weights import load_srs_scores

DATA_DIR = Path(__file__).resolve().parents[2] / "data"
CAPTURE_DIR = Path(__file__).resolve().parents[2] / "captures"

REQUIRED = {
    "srs_score.json": "全角色权重 + max（Mar-7th/StarRailScore）",
    "stat_rolls.json": "5 星副词条单次数值（RelicSubAffixConfig）",
    "main_affixes.json": "5 星主词条数值（RelicMainAffixConfig）",
    "affix_names.json": "词条键 -> 中文显示名",
    "characters.json": "角色 ID -> 中文名",
    "relic_sets.json": "套装 ID -> 中文名",
    "meta.json": "数据生成溯源",
}


def load_chars(data_dir: Path):
    chars = load_srs_scores(data_dir / "srs_score.json")
    names_path = data_dir / "characters.json"
    if names_path.is_file():
        names = json.loads(names_path.read_text(encoding="utf-8"))
        chars = {
            cid: type(c)(c.char_id, c.main, c.weight, c.max_sub, names.get(cid, c.name))
            for cid, c in chars.items()
        }
    return chars


# ---------------------------------------------------------------- 输出渲染


def fit_line(b) -> str:
    """「角色适配」一行：适配数 · 主词条（只显示适配的）· 副词条命中序列 · 得分。

    副词条按该角色的优势顺序排（暴伤 → 暴率 → 速度 …），遗器上有的写 +1、
    没有的写 +0。未满级的遗器给的是强化到 +15 的区间，满级就是确定值。
    打了 * 的 +1 是面板上「（+3 可激活）」的第 4 条：到 +15 一定生效，现在还没有。
    """
    marks = " ".join(
        f"{m.name}+{1 if m.hit else 0}{'*' if m.hit and m.pending else ''}"
        for m in b.marks
    )
    main = b.main_name if b.main_ok else "--"
    score = (f"{b.total * 100:.1f}%" if b.settled
             else f"{b.proj_low * 100:.1f}~{b.proj_high * 100:.1f}%")
    return f"{b.hits}项 主{main}  {marks}  {score}"


def print_result(panel, data: GameData, top: list, checks: str | None,
                 vetoed: list | None = None) -> None:
    relic = panel.relic
    assert relic is not None
    title = f"{slot_name(relic.slot)} · {panel.set_name or '未知套装'} · +{relic.level}"
    print(f"\n── {title} " + "─" * max(0, 46 - len(title) * 2))
    main_txt = format_value(data, relic.main_key, relic.main_value)
    print(f"  主  {format_prop(data, relic.main_key):<8} {main_txt:>8}")
    for snap in panel.subs:
        tags = []
        if snap.pending:
            tags.append("+3 可激活，未计入当前分")
        if snap.inferred:
            tags.append("数值没读到，按最低档反推")
        elif snap.low_confidence:
            tags.append(f"读数 {format_value(data, snap.prop, snap.raw)}，偏差偏大待复核")
        mark = f"  ← {'；'.join(tags)}" if tags else ""
        value = format_value(data, snap.prop, snap.value)
        print(
            f"  副  {format_prop(data, snap.prop):<8} "
            f"{('~' if snap.inferred else '') + value:>8}   "
            f"(c={snap.count} k={snap.boost}){mark}"
        )
    print(f"  校验 {checks or '副词条命中次数与等级一致 ✓'}")
    if panel.locked:
        print(f"  未激活 {panel.locked[0]}（+3 后生效）")
    for w in panel.warnings:
        print(f"  ! {w}")

    note = f"（已排除 {len(vetoed)} 个不推荐角色）" if vetoed else ""
    print(f"\n  角色适配（按满级上界排序）{note}")
    if not top:
        print("  — 没有角色推荐这件（套装或主词条都不匹配）")
    for i, b in enumerate(top, 1):
        # ? = 套装这一道没校验（推荐表没覆盖这个角色，或套装比表新）
        flag = "" if b.set_checked else " ?"
        print(f"  {i}. {b.name:<10}{flag} {fit_line(b)}")


# ---------------------------------------------------------------- 子命令


def cmd_doctor(_: argparse.Namespace) -> int:
    print(f"数据目录: {DATA_DIR}\n")
    ok = True
    for name, desc in REQUIRED.items():
        p = DATA_DIR / name
        if p.is_file():
            print(f"  [OK]   {name:<20} {p.stat().st_size / 1024:>7.1f} KB  {desc}")
        else:
            ok = False
            print(f"  [MISS] {name:<20} {'':>7}      {desc}")

    meta_path = DATA_DIR / "meta.json"
    if meta_path.is_file():
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        src = meta.get("sources", {})
        print(
            f"\n数据版本: 角色 {meta.get('character_count')} / 副词条 "
            f"{meta.get('sub_affix_count')} / 套装 {meta.get('relic_set_count')} / "
            f"生成于 {meta.get('generated_at')}"
        )
        for name, info in src.items():
            print(f"  {name} @ {info.get('commit')}")

    print("\n依赖：")
    for mod, hint in (
        ("numpy", "截图与图像处理"),
        ("mss", "屏幕截图"),
        ("cv2", "读取截图文件"),
        ("rapidocr_onnxruntime", "OCR 引擎"),
    ):
        try:
            __import__(mod)
            print(f"  [OK]   {mod:<22} {hint}")
        except ImportError:
            print(f"  [WARN] {mod:<22} {hint}（pip install {mod.replace('_', '-')}）")

    layout = DATA_DIR / "layout.json"
    print(
        "\n版面: " + ("已校准 " + str(layout) if layout.is_file()
                     else "未校准，对整帧 OCR（可用 capture --grid 量取后写入 layout.json）")
    )

    # 推荐表决定「角色适配」里谁该被否决。缺了不会报错（全部放行），
    # 但覆盖率直接决定筛选效果，所以要把它当成一项体检指标打出来。
    rec_path = DATA_DIR / "relic_recommend.json"
    if rec_path.is_file():
        rec = json.loads(rec_path.read_text(encoding="utf-8"))
        rm = rec.get("meta", {})
        chars = json.loads((DATA_DIR / "characters.json").read_text(encoding="utf-8"))
        covered = len(rec.get("characters", {}))
        print(f"推荐表: 覆盖 {covered}/{len(chars)} 个角色"
              f"（外圈≤{rm.get('max_cavern_id')} 内圈≤{rm.get('max_planar_id')}）；"
              f"未覆盖的角色只做单词条筛选，卡片上标 ?")
    else:
        print("推荐表: 缺失，套装不参与否决（运行 scripts/import_relic_recommend.py）")

    if not ok:
        print("\n数据缺失。请在克隆 StarRailRes 与 StarRailScore 后运行：")
        print("  python scripts/bootstrap_data.py --starrailres <路径> --srs <路径>")
    return 0 if ok else 1


def cmd_snap(args: argparse.Namespace) -> int:
    data = load_game_data(DATA_DIR)
    prop = args.prop
    if prop not in data.rolls:
        close = [p for p in data.rolls if args.prop.lower() in p.lower()]
        print(f"未知词条 {prop}。可选：{', '.join(sorted(data.rolls))}")
        if close:
            print(f"你是不是想找：{', '.join(close)}")
        return 1
    try:
        snap = data.snap(prop, args.value)
    except Exception as exc:  # noqa: BLE001
        print(f"吸附失败：{exc}")
        return 1
    print(
        f"{format_prop(data, prop)} {args.value:g} -> {snap.value:g}"
        f"  (c={snap.count}, k={snap.boost}, 等效 {snap.rolls:g} 次, 误差 {snap.error:.3g})"
    )
    return 0


def cmd_values(args: argparse.Namespace) -> int:
    data = load_game_data(DATA_DIR)
    if args.prop not in data.rolls:
        print(f"未知词条 {args.prop}。可选：{', '.join(sorted(data.rolls))}")
        return 1
    spec = data.rolls[args.prop]
    print(f"{format_prop(data, args.prop)}  base={spec.base:g} step={spec.step:g}")
    for count in range(spec.max_hits + 1):
        row = [
            format_value(data, args.prop, spec.base * count + spec.step * boost)
            for boost in range(count + 1)
        ]
        print(f"  c={count}: " + "  ".join(row))
    return 0


def cmd_parse(args: argparse.Namespace) -> int:
    from .parse import OcrLine, build_relic  # noqa: PLC0415

    data = load_game_data(DATA_DIR)
    text = Path(args.txt).read_text(encoding="utf-8")
    lines: list[OcrLine] = []
    # 支持三种格式：
    #   1) 每行一句纯文本
    #   2) x\ty\tw\th\t文本              （带坐标，无置信度）
    #   3) x\ty\tw\th\tscore\t文本       （tests/fixtures 里 OCR 原始输出的格式）
    # 3) 必须一并支持，否则「从夹具复现问题」这条路自己先走不通。
    for i, raw in enumerate(text.splitlines()):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue  # 夹具带表头注释
        parts = raw.split("\t")
        if len(parts) >= 6 and _is_number(parts[4]):
            lines.append(
                OcrLine(text=parts[5], x=float(parts[0]), y=float(parts[1]),
                        w=float(parts[2]), h=float(parts[3]),
                        score=float(parts[4]))
            )
        elif len(parts) >= 5 and _is_number(parts[3]):
            lines.append(
                OcrLine(text=parts[4], x=float(parts[0]), y=float(parts[1]),
                        w=float(parts[2]), h=float(parts[3]))
            )
        else:
            lines.append(OcrLine(text=raw.strip(), x=0.1, y=0.1 + i * 0.06, w=0.3, h=0.03))
    panel = build_relic(lines, data, slot=args.slot)
    if panel.relic is None:
        print("解析失败：")
        for w in panel.warnings:
            print(f"  ! {w}")
        return 1
    chars = load_chars(DATA_DIR)
    vetoed: list = []
    top = rank_relic(panel.relic, chars.values(), data, top_n=args.top, vetoed=vetoed)
    print_result(panel, data, top, scoring.validate_hits(panel.relic, data),
                 vetoed=vetoed)
    return 0


def cmd_read(args: argparse.Namespace) -> int:
    from .locate import load_layout  # noqa: PLC0415
    from .recognize import read_file  # noqa: PLC0415

    data = load_game_data(DATA_DIR)
    layout = None if args.full_frame else load_layout(DATA_DIR)
    panel = read_file(args.image, data, slot=args.slot, layout=layout)
    if panel.relic is None:
        print("识别失败：")
        for w in panel.warnings:
            print(f"  ! {w}")
        print(f"\nOCR 原文（{len(panel.raw)} 行）：")
        for ln in panel.raw:
            print(f"  {ln.x:.3f},{ln.y:.3f} h={ln.h:.3f}  {ln.text}")
        return 1
    chars = load_chars(DATA_DIR)
    vetoed: list = []
    top = rank_relic(panel.relic, chars.values(), data, top_n=args.top, vetoed=vetoed)
    print_result(panel, data, top, scoring.validate_hits(panel.relic, data),
                 vetoed=vetoed)
    return 0


def cmd_live(args: argparse.Namespace) -> int:
    from .capture import bring_to_front, find_game_window, grab, is_foreground  # noqa: PLC0415
    from .locate import load_layout  # noqa: PLC0415
    from .recognize import read_panel  # noqa: PLC0415

    data = load_game_data(DATA_DIR)
    win = find_game_window()
    print(f"窗口: {win.title}  {win.width}x{win.height} @ ({win.left},{win.top})")
    if not is_foreground(win):
        if bring_to_front(win):
            print("已切到前台")
        else:
            print(
                "游戏不在前台，截到的是压在上面的窗口。\n"
                "  外部截图只能抓屏幕上真实显示的内容，请把游戏切到前台后重试。"
            )
            return 1
    frame = grab(win.to_rect())
    panel = read_panel(frame, data, layout=load_layout(DATA_DIR), slot=args.slot)
    if panel.relic is None:
        print("识别失败：")
        for w in panel.warnings:
            print(f"  ! {w}")
        if panel.raw:
            print(f"\nOCR 原文（{len(panel.raw)} 行，取前 12）：")
            for ln in panel.raw[:12]:
                print(f"  {ln.x:.3f},{ln.y:.3f}  {ln.text}")
        return 1
    chars = load_chars(DATA_DIR)
    vetoed: list = []
    top = rank_relic(panel.relic, chars.values(), data, top_n=args.top, vetoed=vetoed)
    print_result(panel, data, top, scoring.validate_hits(panel.relic, data),
                 vetoed=vetoed)
    return 0


def cmd_watch(args: argparse.Namespace) -> int:
    """实时监听：画面一变就识别，翻到新遗器就打印它的分数。

    这是悬浮窗之前的最小可用形态，也是验证识别准确率的唯一办法——
    挨个截图测不如在游戏里翻一遍背包。
    """
    import time  # noqa: PLC0415

    from .capture import bring_to_front, find_game_window, is_foreground  # noqa: PLC0415
    from .locate import load_layout  # noqa: PLC0415
    from .monitor import Monitor  # noqa: PLC0415

    data = load_game_data(DATA_DIR)
    chars = load_chars(DATA_DIR)
    win = find_game_window()
    print(f"窗口: {win.title}  {win.width}x{win.height}")
    if not is_foreground(win) and not bring_to_front(win):
        print("游戏不在前台，截到的是遮挡窗口。请把游戏切到前台后重试。")
        return 1

    monitor = Monitor(
        data, chars.values(), win, layout=load_layout(DATA_DIR), top_n=args.top,
        debug_dir=(CAPTURE_DIR / "fail") if getattr(args, "save_fail", False) else None,
        gate_template=DATA_DIR / "gate_tab.png",
    )
    print("监听中：在游戏里翻遗器，每识别到新的一件就打印分数。Ctrl+C 结束。")
    print("-" * 60)
    deadline = time.monotonic() + args.duration if args.duration > 0 else None
    try:
        while True:
            if deadline is not None and time.monotonic() >= deadline:
                print("-" * 60)
                print(f"到时间结束：识别到 {monitor.seen} 件，"
                      f"另有 {monitor.failures} 次画面变化没读全。")
                return 0
            report = monitor.poll()
            if report is None:
                if args.verbose and monitor.last_note:
                    print(f"  · 没读全：{monitor.last_note}")
                    monitor.last_note = ""
                time.sleep(args.interval)
                continue
            relic = report.relic
            subs = " ".join(
                f"{format_prop(data, s.prop)}{format_value(data, s.prop, s.value)}"
                for s in report.panel.subs
            )
            print(
                f"[{monitor.seen:>3}] {report.slot_name} +{relic.level} "
                f"{report.panel.set_name or '未知套装'} | "
                f"主 {format_prop(data, relic.main_key)}"
                f"{format_value(data, relic.main_key, relic.main_value)} | {subs}"
            )
            if report.check:
                print(f"      ! {report.check}")
            for i, b in enumerate(report.top, 1):
                print(f"      {i}. {b.name:<10} {fit_line(b)}")
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print("-" * 60)
        print(f"结束：识别到 {monitor.seen} 件，另有 {monitor.failures} 次画面变化没读全。")
    return 0


def _is_number(text: str) -> bool:
    try:
        float(text)
    except ValueError:
        return False
    return True


def parse_anchor(text: str) -> tuple[float, float]:
    """解析 "0.72,0.50" 形式的锚点。"""
    try:
        ax, ay = (float(v) for v in text.replace("，", ",").split(","))
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"锚点格式应为 x,y（0~1），收到 {text!r}") from exc
    if not (0.0 <= ax <= 1.0 and 0.0 <= ay <= 1.0):
        raise ValueError(f"锚点应取 0~1 的比例，收到 {text!r}")
    return ax, ay


def cmd_anchor(args: argparse.Namespace) -> int:
    """查看/修改浮层卡片在游戏窗口里的落点（窗口内相对比例）。"""
    from .locate import load_layout, set_card_anchor  # noqa: PLC0415
    from .settings import load_settings, save_settings  # noqa: PLC0415

    if args.x is None or args.y is None:
        layout = load_layout(DATA_DIR)
        print(f"当前锚点: card = [{layout.card[0]}, {layout.card[1]}]  （data/layout.json）")
        override = load_settings(DATA_DIR).anchor
        if override is not None:
            print(f"注意：托盘里拖过卡片，实际用的是 [{override[0]}, {override[1]}]"
                  "  （data/settings.json 覆盖了校准值）")
        print("修改：hsr-overlay anchor 0.72 0.50   # 卡片左上角占窗口宽/高的比例")
        return 0
    path = set_card_anchor(DATA_DIR, args.x, args.y)
    # 校准值和「拖出来的位置」是两回事：手动校准就该让校准值生效，所以把
    # 用户拖出来的覆盖值清掉，否则改了 layout.json 却发现浮层纹丝不动。
    settings = load_settings(DATA_DIR)
    if settings.anchor is not None:
        settings.anchor = None
        save_settings(DATA_DIR, settings)
        print("已清除 data/settings.json 里拖拽留下的位置覆盖")
    print(f"已写入 data/layout.json: card = [{args.x}, {args.y}]   ({path.stat().st_size} 字节)")
    return 0


def cmd_overlay(args: argparse.Namespace) -> int:
    from .overlay import run  # noqa: PLC0415 延迟导入：无 UI 需求时不依赖 PySide6

    anchor = parse_anchor(args.anchor) if args.anchor else None
    return run(
        DATA_DIR,
        top_n=args.top,
        interval=args.interval,
        # 只有显式 --draggable 才覆盖设置；不填就让 run() 读上次的选择
        click_through=False if args.draggable else None,
        duration=args.duration,
        verbose=args.verbose,
        debug_dir=(CAPTURE_DIR / "fail") if args.save_fail else None,
        anchor=anchor,
        tray=not args.no_tray,
    )


def cmd_capture(args: argparse.Namespace) -> int:
    from .capture import find_game_window, grab  # noqa: PLC0415
    from .locate import annotate_grid, save_image  # noqa: PLC0415

    win = find_game_window()
    frame = grab(win.to_rect())
    out = Path(args.out) if args.out else CAPTURE_DIR / "frame.png"
    saved = save_image(frame, out)
    print(f"窗口: {win.title}  {win.width}x{win.height} @ ({win.left},{win.top})")
    print(f"已保存 {saved}  ({frame.shape[1]}x{frame.shape[0]})")
    if args.grid:
        grid_out = saved.with_name(saved.stem + "_grid" + saved.suffix)
        save_image(annotate_grid(frame), grid_out)
        print(f"网格版 {grid_out}")
        print("网格间距 100px，每 200px 加粗；据此量出面板四边占比写入 data/layout.json")
    return 0


def cmd_weights(args: argparse.Namespace) -> int:
    chars = load_srs_scores(args.path)
    print(f"角色数: {len(chars)}")
    sample = next(iter(chars.values()))
    print(
        f"样例 角色 {sample.char_id}: 部位 {len(sample.main)} 个, "
        f"副词条权重 {len(sample.weight)} 项, max={sample.max_sub}"
    )
    return 0


def cmd_rank(args: argparse.Namespace) -> int:
    data = load_game_data(DATA_DIR)
    chars = load_chars(DATA_DIR)
    relics: list[Relic] = load_relics(args.relics)
    print(f"遗器 {len(relics)} 件，角色 {len(chars)} 个\n")
    for relic in relics[: args.limit]:
        try:
            vetoed = []
            top = rank_relic(relic, chars.values(), data, top_n=args.top, vetoed=vetoed)
        except Exception as exc:  # noqa: BLE001 数据不齐时给出可读原因
            print(f"{relic.relic_id or relic.set_id} 部位{relic.slot}: 无法打分 — {exc}")
            continue
        print(f"[{relic.set_id} 部位{relic.slot}] +{relic.level} "
              f"主 {relic.main_key} {relic.main_value:g}")
        for i, b in enumerate(top, 1):
            flag = "" if b.set_checked else " ?"
            print(f"   {i}. {b.name:<10}{flag} {fit_line(b)}")
        print()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hsr-overlay", description="星铁遗器实时评分")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("doctor", help="数据与依赖自检").set_defaults(func=cmd_doctor)

    p = sub.add_parser("snap", help="词条数值吸附自检")
    p.add_argument("prop")
    p.add_argument("value", type=float)
    p.set_defaults(func=cmd_snap)

    p = sub.add_parser("values", help="列出词条合法数值")
    p.add_argument("prop")
    p.set_defaults(func=cmd_values)

    p = sub.add_parser("parse", help="从 OCR 文本行解析")
    p.add_argument("txt", type=Path)
    p.add_argument("--slot", default=None, choices=list("123456"))
    p.add_argument("--top", type=int, default=5)
    p.set_defaults(func=cmd_parse)

    p = sub.add_parser("read", help="从截图识别并出分")
    p.add_argument("image", type=Path)
    p.add_argument("--slot", default=None, choices=list("123456"))
    p.add_argument("--top", type=int, default=5)
    p.add_argument("--full-frame", action="store_true",
                   help="忽略 layout.json 的裁剪，对整帧 OCR（版面变了时用来排查）")
    p.set_defaults(func=cmd_read)

    p = sub.add_parser("live", help="截当前游戏窗口识别并出分")
    p.add_argument("--slot", default=None, choices=list("123456"))
    p.add_argument("--top", type=int, default=5)
    p.set_defaults(func=cmd_live)

    p = sub.add_parser("watch", help="实时监听：翻遗器就出分（悬浮窗前身）")
    p.add_argument("--top", type=int, default=5)
    p.add_argument("--interval", type=float, default=0.35,
                   help="两次检测的最小间隔秒数（默认 0.35）")
    p.add_argument("--verbose", action="store_true", help="打印识别未完成的提示")
    p.add_argument("--duration", type=float, default=0.0,
                   help="运行秒数，0 表示一直跑到 Ctrl+C")
    p.add_argument("--save-fail", action="store_true",
                   help="识别失败时把画面存到 captures/fail/（排查版面问题用）")
    p.set_defaults(func=cmd_watch)

    p = sub.add_parser("overlay", help="悬浮窗：贴在游戏画面上显示评分")
    p.add_argument("--top", type=int, default=None,
                   help="显示前几名角色（不填则沿用托盘菜单里上次的设置）")
    p.add_argument("--interval", type=float, default=0.3,
                   help="两次检测的最小间隔秒数（默认 0.3）")
    p.add_argument("--draggable", action="store_true",
                   help="可拖拽（不填则沿用设置；托盘菜单里也能随时切换）")
    p.add_argument("--no-tray", action="store_true",
                   help="不挂任务栏小图标（默认挂上，右键有设置菜单）")
    p.add_argument("--duration", type=float, default=0.0, help="运行秒数，0 表示常驻")
    p.add_argument("--verbose", action="store_true", help="在控制台打印每次识别结果")
    p.add_argument("--save-fail", action="store_true",
                   help="识别失败时把画面存到 captures/fail/（排查版面问题用）")
    p.add_argument("--anchor", default=None,
                   help='卡片左上角在窗口内的相对位置，如 0.72,0.50（默认读设置/layout.json）')
    p.set_defaults(func=cmd_overlay)

    p = sub.add_parser("anchor", help="查看/修改浮层卡片的落点")
    p.add_argument("x", type=float, nargs="?", default=None)
    p.add_argument("y", type=float, nargs="?", default=None)
    p.set_defaults(func=cmd_anchor)

    p = sub.add_parser("capture", help="保存游戏窗口截图（版面校准用）")
    p.add_argument("--grid", action="store_true", help="叠加坐标网格")
    p.add_argument("--out", type=Path, default=None)
    p.set_defaults(func=cmd_capture)

    p = sub.add_parser("weights", help="统计权重表")
    p.add_argument("path", type=Path)
    p.set_defaults(func=cmd_weights)

    p = sub.add_parser("rank", help="抓包库批量评分")
    p.add_argument("relics", type=Path)
    p.add_argument("--top", type=int, default=5)
    p.add_argument("--limit", type=int, default=5)
    p.set_defaults(func=cmd_rank)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
