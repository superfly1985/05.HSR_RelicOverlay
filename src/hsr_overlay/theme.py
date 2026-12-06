"""词条配色：按属性大类分色，同一大类内用明度区分百分比与固定值。

为什么单独成模块：
    CLI 和浮层都要按同一套规则上色，颜色表写在任一调用方里另一个就会漂。
    这里只产出 `#RRGGBB` 字符串，不依赖 Qt，可以直接单测。

取色原则（底色是 #0C0E14 的近黑）：
- 亮度用 300~400 档：再暗就糊在底上，再亮就刺眼、而且和白色数值抢注意力。
- 色相按大类铺开：攻击红 / 生命绿 / 防御蓝 / 暴击橙黄 / 速度青 / 击破紫 /
  命中粉 / 抵抗靛 / 充能黄绿 / 治疗青绿。
- 同一大类的「百分比」用深一档、「固定值」用浅一档（攻击力% 深红、攻击力 浅红），
  这样一眼能分出 `生命%` 和 `生命`，不用回去看那个 % 号。
"""

from __future__ import annotations

from .format import format_prop
from .game_data import GameData

# --- 三大基础属性：百分比深、固定值浅 ---
ATTACK_PCT = "#F87171"   # 红 400
ATTACK_FLAT = "#FCA5A5"  # 红 300
HP_PCT = "#4ADE80"       # 绿 400
HP_FLAT = "#86EFAC"      # 绿 300
DEF_PCT = "#60A5FA"      # 蓝 400
DEF_FLAT = "#93C5FD"     # 蓝 300

# --- 其余词条：一个词条一个色相 ---
CRIT_RATE = "#FB923C"   # 橙       暴击率
CRIT_DMG = "#FBBF24"    # 橙黄     暴击伤害（比暴率更黄，相邻两行不混）
SPEED = "#22D3EE"       # 青       速度
BREAK = "#C084FC"       # 紫       击破特攻
HIT_RATE = "#F472B6"    # 粉       效果命中
RESIST = "#818CF8"      # 靛       效果抵抗
ENERGY = "#A3E635"      # 黄绿     能量恢复效率
HEAL = "#2DD4BF"        # 青绿     治疗量加成

# --- 属性伤害：只出现在位面球主词条，按元素分色（和游戏里的图标观感一致）---
ELEMENTS = {
    "物理": "#CBD5E1",   # 近白
    "火": "#FF6B5A",     # 偏红的橙，和暴击率的橙分开
    "冰": "#7DD3FC",     # 浅蓝，比防御蓝更亮
    "雷": "#8B5CF6",     # 深紫，比击破紫更蓝
    "风": "#4ADE80",     # 与生命同绿，但只做位面球主词条，不会同框混淆
    "量子": "#D8B4FE",   # 浅紫，比雷亮
    "虚数": "#FDE68A",   # 浅金
}

# 没配到的词条（以后新增的）：宁可素一点，也不要用随机色误导
FALLBACK = "#F5C451"

ELEMENT_SUFFIX = "属性伤害提高"


def stat_color(data: GameData, prop: str) -> str:
    """词条 → 十六进制颜色。按**中文全名**判大类，因为数据里同一个大类会拆成
    HPAddedRatio / HPDelta 这类不同 key，靠 key 前缀匹配会漏。"""
    name = format_prop(data, prop)
    info = data.affix_names.get(prop)
    percent = bool(info and info.percent)

    if name.startswith("攻击力"):
        return ATTACK_PCT if percent else ATTACK_FLAT
    if name.startswith("生命值"):
        return HP_PCT if percent else HP_FLAT
    if name.startswith("防御力"):
        return DEF_PCT if percent else DEF_FLAT
    if name.startswith("暴击率"):
        return CRIT_RATE
    if name.startswith("暴击伤害"):
        return CRIT_DMG
    if name.startswith("速度"):
        return SPEED
    if name.startswith("击破特攻"):
        return BREAK
    if name.startswith("效果命中"):
        return HIT_RATE
    if name.startswith("效果抵抗"):
        return RESIST
    if name.startswith("能量恢复效率"):
        return ENERGY
    if name.startswith("治疗量加成"):
        return HEAL
    if name.endswith(ELEMENT_SUFFIX):
        return ELEMENTS.get(name[: -len(ELEMENT_SUFFIX)], FALLBACK)
    return FALLBACK


def luminance(color: str) -> float:
    """粗略感知亮度（0~1），仅供测试与选色时判断「深/浅」用。"""
    r, g, b = (int(color[i : i + 2], 16) for i in (1, 3, 5))
    return (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255
