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
from dataclasses import dataclass, field, replace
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
# 主词条数值右侧有时会挂一个「推荐」角标，被 OCR 一起读进同一行，
# 于是「攻击力 6.9% 推荐」匹配不上词条正则——主词条直接丢失。
UI_BADGES = ("推荐", "已装备", "新")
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


def clean(text: str) -> str:
    """归一化 + 去掉 OCR 顺手读进来的 UI 角标（「攻击力 6.9% 推荐」）。"""
    text = normalize(text)
    for badge in UI_BADGES:
        text = text.replace(badge, "")
    return text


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
    value: float | None = None  # None 表示名字读到了、数值没读到
    percent: bool = False
    pending: bool = False  # 面板上标着「（+3 可激活）」，当前未生效
    inferred: bool = False  # 数值是按该词条基础值反推出来的，不是读到的


_BRACKETS = re.compile(r"[（(][^）)]*[）)]")


def split_locked(text: str) -> tuple[str, bool]:
    """「防御力（+3可激活）」→ ("防御力", True)。

    公开给 recognize 用：判断「这行是不是缺了数值」时，必须先把这个后缀剥掉，
    否则 "防御力（+3可激活）" 查不到词条名，就永远不会被补读。
    """
    pending = any(mark in text for mark in LOCKED_MARK)
    if pending:
        text = _BRACKETS.sub("", text)
    return text.strip(), pending


def _numeric_partner(line: OcrLine, nums: list[OcrLine], used: set[int]) -> OcrLine | None:
    """找同一行右侧那个「只有数字」的碎片。

    为什么需要这一步：merge_fragments 只在水平间隙 ≤ x_pair 时才把「词条名」和
    「数值」拼起来。详情面板右侧的数值列离名字有半个面板宽，词条名还会被
    「（+3可激活）」这类后缀撑长，间隙一旦超过阈值就拼不上——于是名字和数值
    各自成行，谁也用不上。这里按 y 对齐、取右侧最近的那个数字碎片补上。
    """
    best: OcrLine | None = None
    for num in nums:
        if id(num) in used or num.x <= line.x:
            continue
        if abs(num.cy - line.cy) > max(line.h, num.h) * 0.7:
            continue
        if best is None or num.x < best.x:
            best = num
    return best


def _collect_rows(
    scope: list[OcrLine], cluster: list[AffixHit], data: GameData
) -> tuple[list[AffixHit], list[str]]:
    """把「词条行」和「只有名字的行」统一成 AffixRow 列表。

    两种真实缺失：
    1. **数值没读出来**：单个字符（典型是「速度 2」）根本提不出检测框，
       RapidOCR 直接漏掉。名字还在，就不能把整条词条丢掉——用该词条的
       最低档数值反推（+0 时 c 一定为 1，得到的是下界，最多差一个 step）。
    2. **第 4 条副词条带「（+3 可激活）」后缀**：它和数值的间隙更大，
       同样拼不上。它是真实的第 4 条，只是尚未生效，标成 pending 保留。

    名字对不上唯一词条时不猜（攻击力/生命值/防御力 各有 flat 与 percent 两版），
    交给 warnings，宁可少一条也不编。
    """
    rows: list[AffixHit] = list(cluster)
    used = {id(h.line) for h in rows}
    nums = [l for l in scope if _NUM_ONLY.match(normalize(l.text)) and id(l) not in used]
    warnings: list[str] = []

    for line in scope:
        if id(line) in used:
            continue
        text, pending = split_locked(clean(line.text))
        partner = _numeric_partner(line, nums, used)
        percent = bool(partner and "%" in normalize(partner.text))
        if partner is None:
            # 「击破特攻（+3可激活）5.1%」这种：括号被去掉后名字和数值就在一行里了
            matched = AFFIX_LINE.match(text)
            if matched:
                percent = bool(matched.group("pct"))
                value = float(matched.group("num")) / (100 if percent else 1)
                text = matched.group("name")
                props = data.name_index.get(text, [])
                prop = next(
                    (p for p in props if data.affix_names[p].percent == percent), None
                )
                if prop is not None:
                    rows.append(
                        AffixHit(line=line, name=text, prop=prop, value=value,
                                 percent=percent, pending=pending)
                    )
                continue
        if not (2 <= len(text) <= 8):
            continue
        props = data.name_index.get(text)
        if not props:
            continue
        if partner is None and len(props) > 1:
            # 「攻击力」「生命值」「防御力」各有百分比与固定值两版，只有名字时
            # 无法判断是哪一版（数值本身才是判据）。宁可少一条，也不编。
            warnings.append(f"{text} 只读到名字、没读到数值，同名有百分比与固定值两版，无法判断")
            continue
        prop = next(
            (p for p in props if data.affix_names[p].percent == percent), None
        )
        if prop is None:
            warnings.append(f"{text} 的百分比/固定值判断与数据表不一致")
            continue
        if partner is not None:
            used.add(id(partner))
        value = None
        if partner is not None:
            raw = normalize(partner.text).lstrip("+")
            value = float(raw.rstrip("%")) / (100 if percent else 1)
        rows.append(
            AffixHit(
                line=OcrLine(
                    text=(f"{text} {normalize(partner.text)}" if partner else text),
                    x=line.x,
                    y=line.y,
                    w=line.w,
                    h=line.h,
                    score=line.score,
                ),
                name=text,
                prop=prop,
                value=value,
                percent=percent,
                pending=pending,
            )
        )
    return rows, warnings


def affix_hits(lines: list[OcrLine], data: GameData) -> list[AffixHit]:
    """抽出所有「中文名 + 数值」且能反查到词条键的行。"""
    hits: list[AffixHit] = []
    for line in lines:
        text = clean(line.text)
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


def main_from_name(
    lines: list[OcrLine],
    slot: str | None,
    level: int | None,
    data: GameData,
    above: float | None = None,
) -> tuple[AffixHit, float] | None:
    """名字读到了、数值没读到时，按 (部位, 词条, 等级) 直接取主词条的标准值。

    为什么需要这条兜底：主词条的数值如果是**单位数**（脚部速度 +0 = 「4」），
    RapidOCR 的检测框根本提不出来，整行只剩「速度」两个字。而 `choose_main`
    只认有数值的候选，于是全部落空，只能退回「最上面一行」——那正好是第 1 条
    副词条，`match_main` 随即报「应为 0.0864，读到 0.054」，用户看到的是这件
    遗器一直识别不了（实机表现为卡片停在「识别期间画面又变了」）。

    这条路径在原理上是安全的：主词条值由 (部位, 词条, 等级) 唯一确定，读不读得到
    那一位数字都不影响结论。但必须守住四个前提，否则会把副词条误当主词条：

    | 前提 | 挡住什么 |
    |---|---|
    | 该词条必须是**本部位**的合法主词条键，且只有唯一一版 | 「击破特攻」永远不会成为主词条；「生命值」在部位 1 自动落到固定值那一版 |
    | 只在 `choose_main` 完全落空时启用 | 主词条有数值时优先走反校验，走不到这里 |
    | 行里没有数值（有数值的走反校验） | 不跟 `choose_main` 抢活儿 |
    | 位置必须在副词条区**上方**（`above`） | 部位 4 的「防御力」既是主词条名也是常见副词条名，靠位置分开 |

    残余风险：主词条名字 OCR 失败、而刚好有一条缺值的副词条名也是本部位主词条键、
    且位置在上方。概率极低（要先缺名字、再缺数值、还要位置靠上），且它比现状
    （整件识别失败）好。
    """
    if slot is None or level is None:
        return None
    legal = data.main_affixes.get(str(slot), {})
    for line in sorted(lines, key=lambda l: (l.cy, l.x)):
        if above is not None and line.cy > above:
            continue
        text, pending = split_locked(clean(line.text))
        if AFFIX_LINE.match(text):
            continue  # 有数值的行归 choose_main 管
        if not (2 <= len(text) <= 8):
            continue
        props = [p for p in data.name_index.get(text, []) if p in legal]
        if len(props) != 1:
            continue
        prop = props[0]
        try:
            value = data.main_value(slot, prop, level)
        except (SnapError, KeyError):
            continue
        if value <= 0:
            continue
        return (
            AffixHit(
                line=line,
                name=text,
                prop=prop,
                value=None,
                percent=data.affix_names[prop].percent,
                pending=pending,
            ),
            value,
        )
    return None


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


def _extend_box_for_values(
    box: tuple[float, float], lines: list[OcrLine], rows: list[AffixHit]
) -> tuple[float, float]:
    """把框向右扩到「数值列」，否则右边那一列数字会被 _in_box 切掉。

    infer_panel_box 是按词条行（名字+数值已合并的那种）的横向范围推的。一旦
    某几行的名字与数值没能合并（间隙超过阈值），框就只覆盖到名字列——后面的
    「数值没读到/未激活」补偿逻辑于是连数字都看不见了。这里把与词条行同一水平线
    的纯数字碎片一并纳入。
    """
    x0, x1 = box
    right = x1
    for line in lines:
        if not _NUM_ONLY.match(normalize(line.text)):
            continue
        if not (x1 + 0.02 < line.x < x1 + 0.45):
            continue
        if any(
            abs(line.cy - h.line.cy) <= max(line.h, h.line.h) * 0.7 for h in rows
        ):
            right = max(right, line.x + line.w)
    return x0, min(1.0, max(x1, right + 0.01))


def _in_box(lines: list[OcrLine], box: tuple[float, float] | None) -> list[OcrLine]:
    if box is None:
        return lines
    x0, x1 = box
    return [l for l in lines if x0 <= l.x <= x1]


def _snap_sub(
    hit: AffixHit, level: int | None, data: GameData
) -> tuple[SnapResult | None, str]:
    """副词条取值：读到数值就吸附，没读到就按基础值反推。

    为什么敢反推：副词条数值 = base × c + step × k，+0 的遗器上 c 一定是 1
    （只有初始那一次），k 只能是 0 或 1（初始 roll 也分低档/高档）。所以按
    c=1、k=0 反推得到的是**下界**，真实值最多再高一个 step——显示时打 `~`
    就是提醒这一点。+3 以上连 c 都可能大于 1，反推的偏差会更大，必须复核。
    """
    if hit.value is not None:
        try:
            snap = data.snap(hit.prop, hit.value)
        except SnapError as exc:
            return None, f"副词条吸附失败：{exc}"
        return (replace(snap, pending=True) if hit.pending else snap), ""

    spec = data.rolls.get(hit.prop)
    if spec is None:
        return None, f"缺少词条 {hit.prop} 的单次数值，无法按基础值反推"
    base = spec.base
    snap = SnapResult(
        prop=hit.prop, raw=base, value=base, count=1, boost=0, error=0.0,
        inferred=True, pending=hit.pending,
    )
    if level:
        note = (f"{hit.name} 数值没读到，按 1 次最低档 {base:g} 估算；"
                f"+{level} 说明它已被强化过，真实值只会更高，需复核")
    else:
        note = (f"{hit.name} 数值没读到，按 1 次最低档 {base:g} 反推"
                f"（+0 时至少是这个值，可能高一个 step，卡片上打 ~ 标出）")
    return snap, note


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
    if box is not None:
        box = _extend_box_for_values(box, lines, cluster)
    scope = _in_box(lines, box)

    panel.slot = slot or find_slot(scope)
    panel.level = find_level(scope)
    panel.set_name = match_set_name(scope, data)

    # 「读到了名字但没读到数值」和「（+3 可激活）」的行都在这一步补回来：
    # 前者按基础值反推，后者标 pending 保留。只在面板水平范围内找，
    # 否则左侧格子里的文字会被当成本面板的词条。
    rows, row_warnings = _collect_rows(scope, cluster, data) if box else (cluster, [])
    panel.warnings.extend(row_warnings)

    ordered = sorted(rows, key=lambda h: (h.line.cy, h.line.x))
    valued = [h for h in ordered if h.value is not None]

    # 位置判据只是初值：真正的主词条用 (部位, 等级) 反校验从上往下选出来。
    # 位置判据在「主词条行 OCR 失败」或「某个副词条框被判得更靠上」时会指错行。
    picked_hit, picked_value = choose_main(valued, panel.slot, panel.level, data)
    if picked_hit is None:
        # 反校验全部落空：典型是主词条数值是单位数（速度 4），检测框提不出来。
        # 名字还在就够了——主词条值由 (部位, 词条, 等级) 唯一确定。
        # above 是副词条区的最上沿：主词条一定在它上面。
        above = min((h.line.cy for h in cluster), default=None)
        by_name = main_from_name(scope, panel.slot, panel.level, data, above=above)
        if by_name is not None:
            picked_hit, picked_value = by_name
            panel.warnings.append(
                f"主词条 {picked_hit.name} 没读到数值，按 +{panel.level} 的标准值 "
                f"{picked_value:g} 认定"
            )
    if picked_hit is not None:
        main_hit = picked_hit
        # 按行位置排除，不能用 `is`：main_from_name 是从原始 OCR 行重建的 AffixHit，
        # 和 `ordered` 里那条（同名同位置、value=None）不是同一个对象，用对象比较
        # 会把它漏在副词条里，于是同一行既当主词条又当副词条。
        main_cy, main_x = picked_hit.line.cy, picked_hit.line.x
        sub_hits = [
            h for h in ordered
            if not (abs(h.line.cy - main_cy) <= max(h.line.h, picked_hit.line.h) * 0.7
                    and abs(h.line.x - main_x) <= 0.03)
        ]
    else:
        main_hit, sub_hits = split_main_sub(valued)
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
    # 走 main_from_name 时这一行本来就没有数值，raw 用标准值填——它已经是被
    # (部位, 词条, 等级) 定死的那个数，偏差恒为 0。
    raw = main_hit.value if main_hit.value is not None else main_value
    panel.main = SnapResult(
        prop=main_hit.prop, raw=raw, value=main_value,
        count=0, boost=0, error=abs(raw - main_value),
    )

    subs: list[SubStat] = []
    for hit in sub_hits:
        snap, note = _snap_sub(hit, panel.level, data)
        if snap is None:
            if note:
                panel.warnings.append(note)
            continue
        if note:
            panel.warnings.append(note)
        panel.subs.append(snap)
        subs.append(SubStat(key=snap.prop, value=snap.value, pending=snap.pending))
        if snap.low_confidence and not snap.inferred and not snap.pending:
            panel.warnings.append(
                f"{hit.name} 读到 {hit.value:g}，吸附到 {snap.value:g} 但偏差偏大，建议复核"
            )

    active = sum(1 for s in subs if not s.pending)
    if active > 4:
        panel.warnings.append(f"副词条识别到 {active} 条，超过 4 条，可能存在误识别")

    # 「（+3可激活）」那行如果已经作为 pending 副词条进了 subs，就不该再在
    # panel.locked 里报一次——否则界面上同一件事说两遍，第二遍还带着原始括号文本。
    if panel.locked:
        pending_names = {
            data.affix_names[s.prop].name for s in panel.subs if s.pending
        }
        panel.locked = [
            text for text in panel.locked
            if not any(text.startswith(name) for name in pending_names)
        ]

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
