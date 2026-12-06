"""页面门控与「只盯文字列」的变化侦测。

为什么需要这两件事：
    OCR 一次 245~620ms，是全链路最贵的一步。原来的做法只有两道筛子——
    「游戏在前台」和「画面变了」，两道都是**整帧**粒度。于是出现两种浪费：

    1. 站在地图、战斗、对话里，画面每帧都在动，程序会一直判「画面变了」，
       然后一直 OCR，一直失败，一直往日志里写「面板不在」。
    2. 就算站在遗器背包里，整帧签名也会被无关的东西推动：角色立绘、背景光效、
       锁定图标和垃圾桶图标的悬停高亮、右上角关闭按钮。这些变一下就被判成
       「识别期间画面又变了」，把已经读好的结果丢掉。

对应两条判据：

    | 判据 | 看哪里 | 回答的问题 |
    |---|---|---|
    | `in_relic_bag` | 左上角「背包」图标 + 「背包」「遗器」两行字 | 现在这个页面值不值得识别 |
    | `region_signatures` | 只有文字列（词条名/数值/套装名/标题/部位） | 这件遗器换了没有 |

门控方向必须**宽松**：判「不在」是硬闸门（一次都不识别），判「在」只是多花
一次 OCR。所以阈值取低、只用极小的固定区域上取样，避免因为 UI 主题或亮度
差异把玩家挡在门外。真误判了还有托盘里的开关兜底。

为什么从「只数图标里的米黄像素」改成「图标 + 两行字」：
    图标是实心色块，**亮度一变占比就变**。鼠标滑过左上角、光标压住图标、
    悬停把标签提亮，都会让米黄占比掉下去 → 判「不在」→ 光标移开又判「在」。
    于是一次没换件的鼠标移动就换来一次重识别（实机反馈正是这个）。
    「遗器」两个字的**字形**跟亮度无关：实测整块 +18/−18 灰度相关度仍是
    1.000，光标准确压在图标上也是 1.000，压在字上 0.62，换成别的两字文案
    才掉到 0.44。所以真正的判据是有没有这个字形，米黄占比只当粗筛。
"""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

AMBER_LO = (10, 40, 120)   # 背包图标的米黄：色相偏橙、有一定饱和度、足够亮
AMBER_HI = (45, 255, 255)
# 合并区（图标 + 背包 + 遗器，141×71px @2560）里米黄的占比下限。
# 实测：正常页 0.242，光标压住图标 0.145，空白左角 0.000。
GATE_AMBER_MIN = 0.08
# 「遗器」两字的模板相关度下限。实测：同页 1.000（±18 灰度、光标压图标都不变），
# 光标压住文字 0.621，换成「详情」这种异字 0.439。
GATE_TEMPLATE_MIN = 0.55
# 相对参考分辨率的缩放档：UI 会随分辨率整体缩放，字形尺寸也跟着变。
GATE_SCALES = (0.88, 0.94, 1.0, 1.06, 1.12)
# 模板是在这个宽度下截的（data/gate_tab.png）。别的分辨率按比例缩放后再匹配。
TEMPLATE_REF_WIDTH = 2560.0

MOTION_HEIGHT = 56         # 每块签名的高度：词条行字高约 20px，56 能留住一行的起伏
SIG_DELTA = 30             # 单个像素算「显著变化」的灰度门槛；抗锯齿抖动到不了这里
# 「值得重新识别」的门槛，两套标度各一个：
CHANGE_MIN_MOTION = 0.2    # 文字区：显著变化像素占比 ≥0.2%
CHANGE_MIN_FULL = 1.5      # 整帧回退：平均灰度差 >1.5
SAME_TOLERANCE_MOTION = 0.05   # 「没动」的死区（占比 %）
SAME_TOLERANCE_FULL = 0.0      # 整帧路径沿用老的精确比较


def _hsv(frame):
    import cv2  # noqa: PLC0415

    return cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)


def load_template(path: str | Path | None):
    """读「遗器」两字的灰度模板。缺失或读不出来返回 None → 退回纯颜色判据。

    为什么要落盘成文件而不是代码里写字形：字形是实机截屏里截出来的，任何
    「用字体渲染再对比」的做法都要跟游戏的字体、字重、描边逐一对齐，反而更脆。
    """
    if path is None:
        return None
    try:
        import cv2  # noqa: PLC0415
        import numpy as np  # noqa: PLC0415

        p = Path(path)
        if not p.is_file():
            return None
        buf = np.fromfile(str(p), dtype=np.uint8)  # 兼容中文路径
        img = cv2.imdecode(buf, cv2.IMREAD_GRAYSCALE)
        return img if img is not None and img.size else None
    except Exception:  # noqa: BLE001 模板坏了不该让整个浮层起不来
        return None


def _amber_ratio(frame, box: tuple[int, int, int, int]) -> float:
    import cv2  # noqa: PLC0415

    x0, y0, x1, y1 = box
    patch = frame[y0:y1, x0:x1]
    if patch.size == 0:
        return 1.0  # 区域越界（窗口被缩得很小）→ 不要因此挡住识别
    return float(cv2.inRange(_hsv(patch), AMBER_LO, AMBER_HI).mean()) / 255.0


def _text_score(frame, box: tuple[int, int, int, int], template) -> float:
    """「遗器」字形在框内的最高相关度（多尺度，缩放从整帧宽度推出来）。"""
    import cv2  # noqa: PLC0415

    if template is None:
        return 1.0
    x0, y0, x1, y1 = box
    patch = frame[y0:y1, x0:x1]
    if patch.size == 0:
        return 1.0
    gray = patch if patch.ndim == 2 else cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
    # 缩放档按**整帧宽度**推：UI 随分辨率整体缩放，字形尺寸跟帧宽成比例，
    # 跟这个门控框的宽度无关（框宽只有 140px，用它算出来的比例没有意义）。
    base = frame.shape[1] / TEMPLATE_REF_WIDTH if TEMPLATE_REF_WIDTH else 1.0
    best = -1.0
    for factor in GATE_SCALES:
        scale = base * factor
        size = (max(8, int(round(template.shape[1] * scale))),
                max(8, int(round(template.shape[0] * scale))))
        if size[0] > gray.shape[1] or size[1] > gray.shape[0]:
            continue
        tpl = cv2.resize(template, size, interpolation=cv2.INTER_AREA)
        score = float(cv2.matchTemplate(gray, tpl, cv2.TM_CCOEFF_NORMED).max())
        best = max(best, score)
    return best


def in_relic_bag(frame: Sequence, box: tuple[int, int, int, int] | None, template=None) -> bool:
    """左上角那块「背包 + 遗器」是不是在。

    两道判据取「与」：

    1. 米黄占比 —— 粗筛。图标是实心米黄，战斗/地图/对话界面这里是空的或纯背景。
    2. 「遗器」字形相关度 —— 真正的判据。它回答的不是「有没有亮色」，而是
       「这一行字是不是遗器」：所以光锥/材料页会被挡在外面（异字 0.44），而
       光标压住图标、悬停把标签提亮都不会误判（0.62~1.00）。

    不做多尺度全图模板匹配：图标随 UI 缩放会变尺寸，在相似形状上 `TM_CCORR_NORMED`
    实测在所有截图上都给 1.000，没有区分度。字形模板只在固定的小框内、按整帧
    宽度推出来的几档尺度上匹配，既快又不会饱和。
    """
    if box is None:
        return True  # 没配门控区 = 不门控
    if _amber_ratio(frame, box) < GATE_AMBER_MIN:
        return False
    return _text_score(frame, box, template) >= GATE_TEMPLATE_MIN



def region_signatures(
    frame: Sequence, boxes: Sequence[tuple[int, int, int, int]]
) -> tuple:
    """把若干矩形各压成一张小灰度图，返回元组。

    为什么分块而不是「把整块 panel 压成 48x48」：panel 里九成面积是遗器大图和
    背景，词条文字只占一条。整块压缩后，一行数值从 3.8% 变成 4.3% 这种变化会被
    大面积静态像素平均掉，反而漏检。分成小块、每块按自身长宽比缩到固定高度，
    文字的起伏才留得住。
    """
    import cv2  # noqa: PLC0415

    sigs = []
    for x0, y0, x1, y1 in boxes:
        patch = frame[y0:y1, x0:x1]
        if patch.size == 0:
            continue
        gray = patch if patch.ndim == 2 else cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
        h, w = gray.shape[:2]
        nw = max(8, int(round(MOTION_HEIGHT * w / max(h, 1))))
        sigs.append(cv2.resize(gray, (nw, MOTION_HEIGHT), interpolation=cv2.INTER_AREA)
                    .astype("int16"))
    return tuple(sigs)


def _ratio_diff(a, b) -> float:
    """文字区签名专用：显著变化像素的占比 %。局部改动也能顶到阈值以上。"""
    import numpy as np  # noqa: PLC0415

    if a is None or b is None:
        return 1e9
    if a.shape != b.shape:
        return 1e9
    delta = np.abs(a.astype(np.int16) - b.astype(np.int16))
    return float((delta >= SIG_DELTA).mean() * 100.0)


def _mean_diff(a, b) -> float:
    """整帧回退签名专用：平均灰度差。整帧被压到 48×48，只能这么量。"""
    import numpy as np  # noqa: PLC0415

    if a is None or b is None:
        return 1e9
    if a.shape != b.shape:
        return 1e9
    return float(np.abs(a.astype(np.float32) - b.astype(np.float32)).mean())


def signature_diff(a, b) -> float:
    """两组签名的差异。**两种签名有两种标度**，返回值不能直接跨类型比较：

    | 签名来源 | 返回 | 合理阈值 |
    |---|---|---|
    | `region_signatures`（多块文字区） | 显著变化像素占比 % | 0.2 |
    | `frame_signature`（整帧缩略图，回退路径） | 平均灰度差 | 1.5 |

    为什么要分两种：整帧缩略图把 2000 万个像素压成 48×48，任何局部变化都被平均
    成 1~2 个灰度的差异，用「显著变化占比」判只会恒为 0——测试里纯色帧从 10 变
    20 都会被判成「没动」。反过来，文字区里一行数字变化只动十几个像素，用平均
    灰度差判又会被稀释到 1 以下。各用各的标度才对，阈值见 CHANGE_MIN_*。
    """
    if isinstance(a, tuple):
        if not isinstance(b, tuple) or len(a) != len(b):
            return 1e9
        return max((_ratio_diff(x, y) for x, y in zip(a, b)), default=1e9)
    return _mean_diff(a, b)
