"""版面配置：把「遗器详情面板」的相对位置做成可外部调整的 profile。

为什么默认不裁剪：
    面板的具体相对坐标随 UI 版本和分辨率变化，没拿到实机截图前不该写死。
    因此默认对整帧做 OCR（结果由 parse 层按词条行聚类筛出），只把裁剪
    当作性能优化——校准后填进 data/layout.json 即可，代码不用改。

校准方法：
    hsr-overlay capture --grid   # 存一张带坐标网格的截图到 captures/
    按图量出面板四边占整帧的比例，填进 data/layout.json 的 panel 字段。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence


# 浮层卡片左上角默认落点：游戏「套装效果描述」块。
# 1440p 实测（面板裁剪底边 = 0.10+0.50 = 0.60）：
#   副词条最后一行「防御力（+3可激活）」底边 ≈ 0.56，套装名 ≈ 0.56~0.59，
#   描述正文从 ≈ 0.61 起。取 0.60 —— 卡片顶边正好压在裁剪底边，
#   既不盖词条也不盖套装名，被涂黑的部分只有玩家不逐字读的描述长文。
DEFAULT_CARD_ANCHOR = (0.72, 0.60)


@dataclass(slots=True)
class Layout:
    name: str = "default"
    reference: tuple[int, int] = (1920, 1080)
    # (left, top, width, height)，均为整帧比例；None 表示不裁剪
    panel: tuple[float, float, float, float] | None = None
    # 浮层卡片左上角在窗口内的相对位置（0~1）。默认落在「套装效果描述」那块
    # 空白上：那里字少、不压词条数值，是唯一能放大卡片又不动原属性的位置。
    card: tuple[float, float] = DEFAULT_CARD_ANCHOR
    # 页面门控：左上角「背包」标签图标的框。图标在 = 处在背包界面，可以识别；
    # 不在 = 战斗/地图/对话，一次 OCR 都不用跑。None 表示不门控（老行为）。
    gate: tuple[float, float, float, float] | None = None
    # 变化侦测区：只取「文字列」，把图标列、遗器大图、关闭按钮排除在外。
    # 空表示退回整块 panel（老行为）。
    motion: tuple[tuple[float, float, float, float], ...] = ()
    notes: str = ""
    extra: dict[str, object] = field(default_factory=dict)

    @staticmethod
    def box_px(
        box: Sequence[float], frame_shape: Sequence[int]
    ) -> tuple[int, int, int, int] | None:
        """(left, top, width, height) 比例 → (x0, y0, x1, y1) 像素。"""
        height, width = int(frame_shape[0]), int(frame_shape[1])
        left, top, w, h = box
        x0 = max(0, int(round(left * width)))
        y0 = max(0, int(round(top * height)))
        x1 = min(width, int(round((left + w) * width)))
        y1 = min(height, int(round((top + h) * height)))
        if x1 - x0 < 8 or y1 - y0 < 8:
            return None
        return x0, y0, x1, y1

    def crop_box(self, frame_shape: Sequence[int]) -> tuple[int, int, int, int] | None:
        """返回 (x0, y0, x1, y1) 像素坐标；None 表示整帧。"""
        if self.panel is None:
            return None
        height, width = int(frame_shape[0]), int(frame_shape[1])
        left, top, w, h = self.panel
        x0 = max(0, int(round(left * width)))
        y0 = max(0, int(round(top * height)))
        x1 = min(width, int(round((left + w) * width)))
        y1 = min(height, int(round((top + h) * height)))
        if x1 - x0 < 40 or y1 - y0 < 40:
            return None
        return x0, y0, x1, y1

    def gate_box(self, frame_shape: Sequence[int]) -> tuple[int, int, int, int] | None:
        return self.box_px(self.gate, frame_shape) if self.gate else None

    def motion_boxes(self, frame_shape: Sequence[int]) -> list[tuple[int, int, int, int]]:
        boxes = [self.box_px(b, frame_shape) for b in self.motion]
        return [b for b in boxes if b is not None]

    def to_json(self) -> dict[str, object]:
        return {
            "name": self.name,
            "reference": list(self.reference),
            "panel": list(self.panel) if self.panel else None,
            "card": list(self.card),
            "gate": list(self.gate) if self.gate else None,
            "motion": [list(b) for b in self.motion] or None,
            "notes": self.notes,
            **self.extra,
        }


def load_layout(data_dir: str | Path) -> Layout:
    path = Path(data_dir) / "layout.json"
    if not path.is_file():
        return Layout(notes="未校准：对整帧 OCR。跑 capture --grid 后填 panel 可提速。")
    raw = json.loads(path.read_text(encoding="utf-8"))
    panel = raw.get("panel")
    card = raw.get("card") or DEFAULT_CARD_ANCHOR
    gate = raw.get("gate")
    motion = raw.get("motion") or ()
    return Layout(
        name=str(raw.get("name", "default")),
        reference=tuple(raw.get("reference") or (1920, 1080)),  # type: ignore[arg-type]
        panel=tuple(panel) if panel else None,  # type: ignore[arg-type]
        card=(float(card[0]), float(card[1])),  # type: ignore[arg-type]
        gate=tuple(float(v) for v in gate) if gate else None,  # type: ignore[arg-type]
        motion=tuple(tuple(float(v) for v in b) for b in motion),  # type: ignore[misc]
        notes=str(raw.get("notes", "")),
        extra={
            k: v
            for k, v in raw.items()
            if k not in {"name", "reference", "panel", "card", "gate", "motion", "notes"}
        },
    )


def save_layout(layout: Layout, data_dir: str | Path) -> Path:
    path = Path(data_dir) / "layout.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(layout.to_json(), ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def set_card_anchor(data_dir: str | Path, x: float, y: float) -> Path:
    """改浮层卡片锚点并落盘。x/y 为窗口内的相对比例（0~1）。"""
    if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
        raise ValueError(f"锚点应取 0~1 的比例，收到 ({x}, {y})")
    layout = load_layout(data_dir)
    layout.card = (round(x, 4), round(y, 4))
    return save_layout(layout, data_dir)


def crop(frame, box: tuple[int, int, int, int] | None):
    if box is None:
        return frame
    x0, y0, x1, y1 = box
    return frame[y0:y1, x0:x1]


def save_image(frame, path: str | Path) -> Path:
    """保存 ndarray 到图片文件。

    不用 cv2.imwrite：它在 Windows 下走 ANSI 路径，遇到中文目录或 UNC
    路径（\\\\server\\share\\...）会**静默返回 False 而不抛异常**，截图看起来
    "已保存"实际什么都没写。改用 imencode 在内存编码，再用 Python 的
    open 落盘，路径一律按 Unicode 处理。
    """
    import cv2  # noqa: PLC0415

    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    suffix = out.suffix.lower() or ".png"
    ok, buf = cv2.imencode(suffix, frame)
    if not ok:
        raise RuntimeError(f"图片编码失败（格式 {suffix}）")
    out.write_bytes(buf.tobytes())
    return out


def frame_signature(frame, size: int = 48):
    """把一帧压成小灰度图，用于判断「画面有没有变」。

    实时监听不能靠固定间隔硬 OCR：OCR 一次 200ms 以上，常驻轮询会让 CPU
    一直有负载（违反 N2 的空闲近零）。先比缩略图，画面真变了才走识别。
    """
    import cv2  # noqa: PLC0415
    import numpy as np  # noqa: PLC0415

    gray = frame if frame.ndim == 2 else cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    small = cv2.resize(gray, (size, size), interpolation=cv2.INTER_AREA)
    return small.astype(np.int16)


def frame_changed(a, b, threshold: float = 1.5) -> bool:
    """两帧缩略图平均灰度差超过阈值即认为画面变了。"""
    if a is None or b is None:
        return True
    if a.shape != b.shape:
        return True
    import numpy as np  # noqa: PLC0415

    return float(np.abs(a - b).mean()) > threshold


def annotate_grid(frame, step: int = 100, color: tuple[int, int, int] = (0, 0, 255)):
    """在帧上叠坐标网格，用于人工量取面板位置。纯 numpy，无需 cv2。"""
    out = frame.copy()
    height, width = out.shape[:2]
    for x in range(0, width, step):
        out[:, x : x + 1] = color
    for y in range(0, height, step):
        out[y : y + 1, :] = color
    # 每 200px 加粗一条，方便读数
    for x in range(0, width, step * 2):
        out[:, x : x + 2] = color
    for y in range(0, height, step * 2):
        out[y : y + 2, :] = color
    return out
