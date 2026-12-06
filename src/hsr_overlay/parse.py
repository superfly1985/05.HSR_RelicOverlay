"""把 OCR 文本行解析成遗器对象。纯函数，不依赖 OCR 引擎，可单测。

设计原则：
- 不做全字段硬识别，而是「用词条中文名反查词条键 + 数值吸附到合法档位」，
  OCR 错一个数字也能纠正回来。
- 主词条数值由 (部位, 词条, 等级) 唯一确定，读到偏差直接判为识别误差并纠正。
- 相关词条行可能不止一处出现在屏幕上（角色面板也写「攻击力 1234」），
  所以先按 x 坐标聚类，再取词条行最多的那一簇。

部位、等级、套装名用宽松匹配；匹配不到的字段留空并在 warnings 里说明，
不猜。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from .game_data import GameData, SnapError, SnapResult
from .models import SLOT_NAMES, Relic, SubStat

SLOT_BY_NAME = {name: key for key, name in SLOT_NAMES.items()}

_NORMALIZE = str.maketrans(
    {"＋": "+", "％": "%", "﹪": "%", "．": ".", "０": "0", "１": "1", "２": "2",
     "３": "3", "４": "4", "５": "5", "６": "6", "７": "7", "８": "8", "９": "9"}
)

# 形如「暴击率 3.2%」「生命值 +38」「速度 2.0」
AFFIX_LINE = re.compile(
    r"^(?P<name>[\u4e00-\u9fa5]{2,8})\s*[+＋]?\s*"
    r"(?P<num>\d+(?:\.\d+)?)\s*(?P<pct>[%％]?)$"
)
# 遗器界面里「未激活词条」写成「防御力（+3可激活）」，不是真实数值，必须排除
LOCKED_MARK = ("可激活", "未激活", "锁定")
LEVEL_PATTERNS = [
    re.compile(r"[+＋]\s*(\d{1,2})\b"),
    re.compile(r"(\d{1,2})\s*[+＋]\s*$"),  # 详情面板写成「0+」而不是「+0」
    re.compile(r"等级[^\d]{0,6}(\d{1,2})"),
    re.compile(r"(\d{1,2})\s*/\s*15"),
]


@dataclass(frozen=True, slots=True)
class OcrLine:
    """一行 OCR 结果。坐标为归一化值（0~1，相对整帧）。"""

    text: str
    x: float
    y: float
    w: float = 0.0
    h: float = 0.0
    score: float = 1.0

    @property
    def cx(self) -> float:
        return self.x + self.w / 2

    @property
    def cy(self) -> float:
        return self.y + self.h / 2


@dataclass(slots=True)
class ParsedPanel:
    """一次面板解析的完整结果，含纠错轨迹。"""

    relic: Relic | None = None
    slot: str | None = None
    set_name: str | None = None
    level: int | None = None
    main: SnapResult | None = None
    subs: list[SnapResult] = field(default_factory=list)
    locked: list[str] = field(default_factory=list)  # 面板上「+3 可激活」的未生效词条
    warnings: list[str] = field(default_factory=list)
    raw: list[OcrLine] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.relic is not None and not self.fatal

    @property
    def fatal(self) -> bool:
        """致命问题：缺部位/等级/主词条，无法打分。"""
        return self.relic is None


def normalize(text: str) -> str:
    return text.translate(_NORMALIZE).replace(" ", "").replace("\u3000", "").strip()


_NAME_ONLY = re.compile(r"^[\u4e00-\u9fa5]{2,8}$")
_NUM_ONLY = re.compile(r"^[+＋]?\s*\d+(?:\.\d+)?\s*[%％]?$")


def _is_affix_pair(left: OcrLine, right: OcrLine) -> bool:
    """判断两块碎片是不是「词条名 + 数值」，必须拼成一行。

    真实 UI 里词条名左对齐、数值右对齐，中间隔着整个面板宽度（归一化约 0.17），
    远超普通碎片合并的间隙阈值。但它们语义上是同一行：左边纯中文名、右边纯数值，
    拼起来正好是一条完整的词条行。所以用「拼完能不能被词条正则匹配」来决定合并，
    而不是只看像素间隙——否则要么漏合并主词条，要么把左右两个面板的文本拼在一起。
    """
    head = normalize(left.text)
    tail = normalize(right.text)
    if not _NAME_ONLY.match(head) or not _NUM_ONLY.match(tail):
        return False
    return AFFIX_LINE.match(head + tail) is not None


def merge_fragments(
    lines: list[OcrLine], y_tol: float = 0.6, x_gap: float = 0.09, x_pair: float = 0.32
) -> list[OcrLine]:
    """把同一行被 OCR 切碎的文本块合并。

    OCR 常把「暴击率 32.4%」切成「暴击率」和「 32.4%」两个框——因为中间有留白。
    不合并的话词条行匹配不上，主词条会被错认成下面那条副词条。

    两种合并条件：
    1. 普通碎片：水平间隙 ≤ x_gap（同一个词的断裂）
    2. 词条名 + 数值：间隙 ≤ x_pair 且语义上正好是一条词条行（UI 左右对齐）
    """
    ordered = sorted(lines, key=lambda l: (l.cy, l.x))
    groups: list[list[OcrLine]] = []
    for line in ordered:
        target = None
        for group in groups:
            ref = group[-1]
            tol = max(y_tol * max(line.h, ref.h), 0.004)
            if abs(line.cy - ref.cy) <= tol:
                target = group
                break
        if target is None:
            groups.append([line])
        else:
            target.append(line)

    merged: list[OcrLine] = []
    for group in groups:
        group.sort(key=lambda l: l.x)
        cur = group[0]
        for nxt in group[1:]:
            gap = nxt.x - (cur.x + cur.w)
            if gap <= x_gap or (gap <= x_pair and _is_affix_pair(cur, nxt)):
                text = f"{cur.text.rstrip()} {nxt.text.strip()}".strip()
                right = max(cur.x + cur.w, nxt.x + nxt.w)
                cur = OcrLine(
                    text=text,
                    x=min(cur.x, nxt.x),
                    y=min(cur.y, nxt.y),
                    w=right - min(cur.x, nxt.x),
                    h=max(cur.h, nxt.h),
                    score=min(cur.score, nxt.score),
                )
            else:
                merged.append(cur)
                cur = nxt
        merged.append(cur)
    return merged


def find_slot(lines: list[OcrLine]) -> str | None:
    for line in lines:
        text = normalize(line.text)
        for name, key in SLOT_BY_NAME.items():
            if name in text:
                return key
    return None


def find_level(lines: list[OcrLine]) -> int | None:
    for line in lines:
        text = normalize(line.text)
        for pat in LEVEL_PATTERNS:
            m = pat.search(text)
            if m:
                level = int(m.group(1))
                if 0 <= level <= 15:
                    return level
    return None


def match_set_name(lines: list[OcrLine], data: GameData, threshold: float = 0.72) -> str | None:
    """套装名模糊匹配。OCR 对套装名基本是全对或全错，阈值不宜放太低。"""
    best: tuple[float, str] | None = None
    for line in lines:
        text = normalize(line.text)
        if len(text) < 3 or len(text) > 12:
            continue
        for name in data.set_name_list:
            ratio = SequenceMatcher(None, text, name).ratio()
            if ratio >= threshold and (best is None or ratio > best[0]):
                best = (ratio, name)
    return best[1] if best else None


@dataclass(frozen=True, slots=True)
class AffixHit:
    line: OcrLine
    name: str
    prop: str
    value: float
    percent: bool


def affix_hits(lines: list[OcrLine], data: GameData) -> list[AffixHit]:
    """抽出所有「中文名 + 数值」且能反查到词条键的行。"""
    hits: list[AffixHit] = []
    for line in lines:
        text = normalize(line.text)
        if any(mark in text for mark in LOCKED_MARK):
            continue  # 「防御力（+3可激活）」是未生效词条，不是真实数值
        m = AFFIX_LINE.match(text)
        if not m:
            continue
        percent = bool(m.group("pct"))
        prop = data.resolve_affix(m.group("name"), percent)
        if prop is None:
            continue
        # 界面上百分比词条写成「32.4%」，内部统一用小数（0.324）
        raw_value = float(m.group("num"))
        hits.append(
            AffixHit(
                line=line,
                name=m.group("name"),
                prop=prop,
                value=raw_value / 100 if percent else raw_value,
                percent=percent,
            )
        )
    return hits


def cluster_by_x(hits: list[AffixHit], tolerance: float = 0.08) -> list[list[AffixHit]]:
    """按 x 中心聚类。不同面板的词条行通常占据不同的横向区间。"""
    clusters: list[list[AffixHit]] = []
    for hit in sorted(hits, key=lambda h: h.line.cx):
        if clusters and abs(clusters[-1][-1].line.cx - hit.line.cx) <= tolerance:
            clusters[-1].append(hit)
        else:
            clusters.append([hit])
    return clusters


def pick_cluster(clusters: list[list[AffixHit]]) -> list[AffixHit]:
    """取词条行最多的簇；数量相同取位置更靠上的（遗器详情一般在左上）。"""
    if not clusters:
        return []
    return sorted(clusters, key=lambda c: (-len(c), min(h.line.y for h in c)))[0]


def split_main_sub(hits: list[AffixHit]) -> tuple[AffixHit | None, list[AffixHit]]:
    """按位置区分主副：最上面那一行视为主词条，其余按屏上顺序排列。

    仅作为**兜底判据**使用（见 choose_main）。真实 UI 里主词条字号只比副词条大
    0.004（归一化后），和 OCR 框高的噪声同量级，靠字号判会翻车；位置判据本身
    是对的，但它有个前提——主词条那一行必须被 OCR 认出来、并且框的位置在上方。
    实测这个前提经常不成立，所以真正的主词条是靠反校验选出来的。
    """
    if not hits:
        return None, []
    if len(hits) == 1:
        return hits[0], []
    ordered = sorted(hits, key=lambda h: (h.line.cy, h.line.x))
    return ordered[0], ordered[1:]


def choose_main(
    ordered: list[AffixHit],
    slot: str | None,
    level: int | None,
    data: GameData,
) -> tuple[AffixHit | None, float | None]:
    """从词条行中挑出真正的主词条，并用 (部位, 等级) 反校验其数值。

    为什么不能只认「最上面一行」：主词条行的 OCR 会失败或被拆成碎片（合并后
    匹配不上词条正则），也可能某个副词条框被判得更靠上。这时按位置取就会把
    副词条当主词条，`match_main` 随即报「部位 2 没有主词条 HPAddedRatio」，
    用户看到的是「这件没反应」。

    改为从上往下逐个试：主词条必须同时满足「是该部位的合法主词条键」和
    「数值等于该等级下的主词条值」两个条件，这比位置判据强得多。取第一个
    通过的，天然保留了「主词条在上」这个先验（最靠上的合格者优先）。
    """
    if not ordered or slot is None or level is None:
        return None, None
    for hit in ordered:
        try:
            value = data.match_main(slot, level, hit.prop, hit.value)
        except (SnapError, KeyError):
            continue
        return hit, value
    return None, None


def infer_panel_box(hits: list[AffixHit], margin: float = 0.06) -> tuple[float, float] | None:
    """由词条行的横向范围推断详情面板的 x 区间，用于限定其余字段的搜索范围。

    为什么必须限定：背包左侧的遗器格子每个都写着「+0」，而详情面板的等级也写成
    「+0」。不限定的话 find_level 会先撞上格子里那堆 +0，详情是 +15 也会读成 +0，
    主词条随即校验失败。词条行只出现在详情面板里，天然是面板的水平锚点。
    """
    if not hits:
        return None
    x0 = min(h.line.x for h in hits) - margin
    x1 = max(h.line.x + h.line.w for h in hits) + margin
    if x1 - x0 < 0.05:
        return None
    return max(0.0, x0), min(1.0, x1)


def _in_box(lines: list[OcrLine], box: tuple[float, float] | None) -> list[OcrLine]:
    if box is None:
        return lines
    x0, x1 = box
    return [l for l in lines if x0 <= l.x <= x1]


def build_relic(
    lines: list[OcrLine],
    data: GameData,
    slot: str | None = None,
    set_id: str = "",
) -> ParsedPanel:
    """从 OCR 文本行组装遗器对象。slot 可由调用方指定（界面已知部位时更可靠）。"""
    lines = merge_fragments(list(lines))
    panel = ParsedPanel(raw=list(lines))

    hits = affix_hits(lines, data)
    cluster = pick_cluster(cluster_by_x(hits))
    box = infer_panel_box(cluster)
    scope = _in_box(lines, box)

    panel.slot = slot or find_slot(scope)
    panel.level = find_level(scope)
    panel.set_name = match_set_name(scope, data)

    main_hit, sub_hits = split_main_sub(cluster)

    # 位置判据只是初值：真正的主词条用 (部位, 等级) 反校验从上往下选出来。
    # 位置判据在「主词条行 OCR 失败」或「某个副词条框被判得更靠上」时会指错行。
    ordered = sorted(cluster, key=lambda h: (h.line.cy, h.line.x))
    picked_hit, picked_value = choose_main(ordered, panel.slot, panel.level, data)
    if picked_hit is not None:
        main_hit = picked_hit
        sub_hits = [h for h in ordered if h is not picked_hit]
    main_value: float | None = picked_value

    for line in scope:
        text = normalize(line.text)
        if any(mark in text for mark in LOCKED_MARK):
            panel.locked.append(text)

    if panel.slot is None:
        panel.warnings.append("未识别到部位（头部/手部/躯干/脚部/位面球/连结绳）")
    if panel.level is None:
        panel.warnings.append("未识别到等级")
    if main_hit is None:
        panel.warnings.append("未识别到主词条")

    if panel.slot is None or panel.level is None or main_hit is None:
        return panel

    # 主词条：部位 1/2 固定，其余用 (部位, 词条, 等级) 反校验数值。
    # 若 choose_main 已经把值选出来了就直接用；否则说明没有任何候选通过反校验，
    # 此时用位置判据选出的那一行再算一次，只为给出可读的告警。
    if main_value is None:
        try:
            main_value = data.match_main(
                panel.slot, panel.level, main_hit.prop, main_hit.value
            )
        except (SnapError, KeyError) as exc:
            panel.warnings.append(f"主词条校验失败：{exc}")
            return panel
    panel.main = SnapResult(
        prop=main_hit.prop, raw=main_hit.value, value=main_value,
        count=0, boost=0, error=abs(main_hit.value - main_value),
    )

    subs: list[SubStat] = []
    for hit in sub_hits:
        try:
            snap = data.snap(hit.prop, hit.value)
        except SnapError as exc:
            panel.warnings.append(f"副词条吸附失败：{exc}")
            continue
        panel.subs.append(snap)
        subs.append(SubStat(key=snap.prop, value=snap.value))
        if snap.low_confidence:
            panel.warnings.append(
                f"{hit.name} 读到 {hit.value:g}，吸附到 {snap.value:g} 但偏差偏大，建议复核"
            )

    if len(subs) > 4:
        panel.warnings.append(f"副词条识别到 {len(subs)} 条，超过 4 条，可能存在误识别")

    set_id_value = set_id or (
        next((k for k, v in data.relic_sets.items() if v == panel.set_name), "")
        if panel.set_name
        else ""
    )
    panel.relic = Relic(
        relic_id="",
        slot=panel.slot,
        set_id=set_id_value,
        level=panel.level,
        rarity=5,
        main_key=main_hit.prop,
        main_value=main_value,
        substats=subs,
    )
    return panel
