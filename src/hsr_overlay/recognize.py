"""OCR 与识别主流程。

分工：
    recognize  只负责「图片 -> OcrLine 列表」，不解释文字含义
    parse      负责「OcrLine 列表 -> 遗器对象」，纯函数可单测
    scoring    负责「遗器对象 -> 全角色 Top N」

OCR 引擎：RapidOCR（onnxruntime 后端），不需要 PaddlePaddle 那套重依赖。
坐标为归一化值，换分辨率不影响解析逻辑。
"""

from __future__ import annotations

import re
from pathlib import Path

import cv2

from .game_data import GameData
from .locate import Layout, crop
from .models import SLOT_NAMES, Relic
from .parse import (
    UI_BADGES,
    OcrLine,
    ParsedPanel,
    build_relic,
    find_slot,
    split_locked,
)


class OcrUnavailable(RuntimeError):
    pass


_engine = None


def _load_engine():
    global _engine
    if _engine is not None:
        return _engine
    try:
        from rapidocr_onnxruntime import RapidOCR  # noqa: PLC0415
    except ImportError as exc:  # pragma: no cover - 环境相关
        raise OcrUnavailable(
            "未安装 OCR 引擎。请执行：\n"
            "    pip install rapidocr-onnxruntime\n"
            "安装后无需额外模型下载，首次运行会自动载入内置模型。"
        ) from exc
    _engine = RapidOCR()
    return _engine


def _iter_results(raw) -> list[tuple]:
    """兼容 RapidOCR 不同版本的返回结构。"""
    if raw is None:
        return []
    if isinstance(raw, tuple):  # (result, elapsed)
        raw = raw[0]
    if not raw:
        return []
    return list(raw)


def run_ocr(image) -> list[OcrLine]:
    """对 BGR/灰度图做 OCR，返回归一化坐标的文本行。"""
    engine = _load_engine()
    height, width = image.shape[:2]
    lines: list[OcrLine] = []
    for item in _iter_results(engine(image)):
        try:
            box, text, score = item[0], item[1], item[2]
        except (IndexError, TypeError):
            continue
        if not text:
            continue
        xs = [float(p[0]) for p in box]
        ys = [float(p[1]) for p in box]
        x0, x1 = min(xs), max(xs)
        y0, y1 = min(ys), max(ys)
        lines.append(
            OcrLine(
                text=str(text),
                x=x0 / width,
                y=y0 / height,
                w=(x1 - x0) / width,
                h=(y1 - y0) / height,
                score=float(score) if score is not None else 1.0,
            )
        )
    return lines


_VALUE_ONLY = re.compile(r"^[0-9]+(?:\.[0-9]+)?[%％]?$")


_rec_engine = None


def _load_rec_engine():
    """只带识别模型的引擎，专门用来补读单个数值。

    不能靠给主引擎传 `use_det=False`：这套版本把开关放在**构造参数**里
    （`Global.use_text_det`），`__call__` 只从 kwargs 里读 box_thresh 之类的阈值。
    传了没用的结果就是检测器照跑——实测单格 190ms，比它要补的那个字还贵。
    单独建一个不含检测模型的实例，同一格降到 10~20ms。
    """
    global _rec_engine
    if _rec_engine is not None:
        return _rec_engine
    try:
        from rapidocr_onnxruntime import RapidOCR  # noqa: PLC0415
    except ImportError as exc:  # pragma: no cover - 环境相关
        raise OcrUnavailable(
            "未安装 OCR 引擎。请执行：\n    pip install rapidocr-onnxruntime"
        ) from exc
    _rec_engine = RapidOCR(use_text_det=False, use_angle_cls=False)
    return _rec_engine


def _rec_only(engine, image) -> str | None:
    """只跑识别、不跑检测。用于「整幅图里没检出框」的单个数值。"""
    try:
        out = engine(image)
    except (TypeError, ValueError):  # 版本差异：不认构造参数就放弃
        return None
    if isinstance(out, tuple):
        out = out[0]
    if not out:
        return None
    item = out[0]
    text = item[1] if isinstance(item, (list, tuple)) and len(item) > 1 else None
    return str(text).replace(" ", "") if text else None


def _rows_missing_value(lines: list[OcrLine], data: GameData) -> list[OcrLine]:
    """挑出「词条名读到了、同一行右边却没有数值」的行。

    带「（+3 可激活）」的第 4 条也算在内——先把后缀剥掉再查词条名。不剥的话
    "防御力（+3可激活）" 在 name_index 里查不到，这一行就永远不会被补读，
    表现是实机上第 4 条整条消失（名字有、数值没有、最后连词条都丢了）。
    """
    nums = [l for l in lines if _VALUE_ONLY.match(l.text.replace(" ", ""))]
    missing: list[OcrLine] = []
    for line in lines:
        text = line.text.replace(" ", "")
        for badge in UI_BADGES:
            text = text.replace(badge, "")
        text, _pending = split_locked(text)
        if text not in data.name_index:
            continue
        if any(
            n.x > line.x and abs(n.cy - line.cy) <= max(n.h, line.h) * 0.7 for n in nums
        ):
            continue
        missing.append(line)
    return missing


def reread_missing_values(view, lines: list[OcrLine], data: GameData) -> list[OcrLine]:
    """对「只有名字」的词条行，单独把右侧数值格放大再识别一次。

    为什么需要单跑一遍识别：RapidOCR 的检测器对面板右侧那一列数字经常不给出
    检测框（「速度 2」「防御力 19」都实测漏过），而**只跑识别模型**、把那一格
    放大 3 倍并补白边，同一个字就读得出来。检测漏掉的，识别补回来。

    只在有行缺数值时才会执行，平时一次也不跑；一格约 20~40ms。
    """
    height, width = view.shape[:2]
    missing = _rows_missing_value(lines, data)
    if not missing:
        return lines
    engine = _load_rec_engine()

    # 数值列在哪：取本面板里已经读到的那些数值的横向范围。这样不依赖版面写死，
    # 也不会把面板右缘外面的侧边栏（最近/星穹/寻找/分组）一起框进来——那一列的
    # 文字恰好也在右侧，框宽了就会被识别成「寻找」这种东西。
    nums = [l for l in lines if _VALUE_ONLY.match(l.text.replace(" ", ""))]
    if nums:
        band_l = max(0.0, min(n.x for n in nums) - 0.015)
        band_r = min(1.0, max(n.x + n.w for n in nums) + 0.015)
    else:
        band_l, band_r = 0.55, 0.90

    extra: list[OcrLine] = []
    for line in missing:
        x0 = int(max(band_l, min(line.x + line.w + 0.01, band_r - 0.05)) * width)
        x1 = int(band_r * width)
        y0 = max(0, int((line.y - line.h * 0.35) * height))
        y1 = min(height, int((line.y + line.h * 1.35) * height))
        if x1 - x0 < 8 or y1 - y0 < 6:
            continue
        strip = view[y0:y1, x0:x1]
        gray = cv2.cvtColor(strip, cv2.COLOR_BGR2GRAY)
        big = cv2.resize(gray, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
        padded = cv2.copyMakeBorder(big, 16, 16, 16, 16, cv2.BORDER_CONSTANT, value=255)
        text = _rec_only(engine, padded)
        if not text or not _VALUE_ONLY.match(text):
            continue  # 认不出来就交给「按基础值反推」，不编数字
        extra.append(
            OcrLine(text=text, x=x0 / width, y=line.y, w=(x1 - x0) / width, h=line.h)
        )
    return lines + extra


def reread_missing_slot(view, lines: list[OcrLine]) -> list[OcrLine]:
    """部位那一行（躯干/头部/位面球…）漏检时单独补读一次。

    为什么单独补：部位名印在**浅褐色卡片背景**上，白字与底色的灰度差只有
    ~90，检测器在整幅图上经常整行不给框（实测「躯干」连续多帧漏检，
    表现为整张卡片报「未识别到部位」）。把那一小条裁出来放大 3 倍再跑一遍
    就稳定读得出（置信度 0.5~0.7）。

    代价：一次整段 OCR 约 330ms。只在「真的没读到部位」时才跑，读到就完全不
    进入这个函数，所以正常翻页不受影响。
    """
    if find_slot(lines) is not None:
        return lines
    level = next(
        (l for l in lines if re.match(r"^\+?\d{1,2}\+?$", l.text.replace(" ", ""))),
        None,
    )
    if level is None:
        return lines  # 连等级都没读到，裁哪一条都是猜，交给上层报错

    height, width = view.shape[:2]
    y0 = max(0, int((level.y - level.h * 1.6) * height))
    y1 = int((level.y - level.h * 0.15) * height)
    x0 = int(max(0.0, level.x - 0.02) * width)
    x1 = int((level.x + 0.22) * width)
    if x1 - x0 < 20 or y1 - y0 < 10:
        return lines

    strip = view[y0:y1, x0:x1]
    big = cv2.resize(strip, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
    found = find_slot(run_ocr(big))
    if found is None:
        return lines
    name = SLOT_NAMES[found]
    return lines + [
        OcrLine(
            text=name,
            x=level.x,
            y=(level.y - level.h * 1.05),
            w=0.18,
            h=level.h,
            score=0.5,
        )
    ]


def read_panel(
    frame,
    data: GameData,
    layout: Layout | None = None,
    slot: str | None = None,
) -> ParsedPanel:
    """从一帧画面里读出当前查看的遗器。"""
    box = layout.crop_box(frame.shape) if layout else None
    view = crop(frame, box)
    # 裁剪后坐标要换算回整帧，保证解析逻辑与尺寸无关
    x_off = (box[0] / frame.shape[1]) if box else 0.0
    y_off = (box[1] / frame.shape[0]) if box else 0.0
    x_scale = ((box[2] - box[0]) / frame.shape[1]) if box else 1.0
    y_scale = ((box[3] - box[1]) / frame.shape[0]) if box else 1.0

    lines = run_ocr(view)
    # 检测器漏掉的数值（典型是「速度 2」「防御力 19」）在这里补读一次；
    # 必须在坐标换算之前做，因为裁格子要用 view 的像素坐标。
    lines = reread_missing_values(view, lines, data)
    # 部位名印在浅色卡片背景上，检测器偶尔整行漏掉 —— 漏了就整张卡失效，单独补
    lines = reread_missing_slot(view, lines)
    if box:
        lines = [
            OcrLine(
                text=ln.text,
                x=ln.x * x_scale + x_off,
                y=ln.y * y_scale + y_off,
                w=ln.w * x_scale,
                h=ln.h * y_scale,
                score=ln.score,
            )
            for ln in lines
        ]
    return build_relic(lines, data, slot=slot)


def read_file(
    path: str | Path,
    data: GameData,
    slot: str | None = None,
    layout: Layout | None = None,
) -> ParsedPanel:
    """从截图文件识别，便于离线调试与回归测试。"""
    try:
        import cv2  # noqa: PLC0415
        import numpy as np  # noqa: PLC0415
    except ImportError as exc:  # pragma: no cover
        raise OcrUnavailable("读取图片文件需要 opencv-python：pip install opencv-python") from exc
    buf = np.fromfile(str(path), dtype=np.uint8)  # 兼容中文路径
    image = cv2.imdecode(buf, cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError(f"无法读取图片：{path}")
    return read_panel(image, data, layout=layout, slot=slot)


def score_lines(panel: ParsedPanel) -> Relic | None:
    return panel.relic
