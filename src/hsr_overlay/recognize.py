"""OCR 与识别主流程。

分工：
    recognize  只负责「图片 -> OcrLine 列表」，不解释文字含义
    parse      负责「OcrLine 列表 -> 遗器对象」，纯函数可单测
    scoring    负责「遗器对象 -> 全角色 Top N」

OCR 引擎：RapidOCR（onnxruntime 后端），不需要 PaddlePaddle 那套重依赖。
坐标为归一化值，换分辨率不影响解析逻辑。
"""

from __future__ import annotations

from pathlib import Path

from .game_data import GameData
from .locate import Layout, crop
from .models import Relic
from .parse import OcrLine, ParsedPanel, build_relic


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
