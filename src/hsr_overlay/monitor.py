"""识别监控循环：把「抓帧 → 判断变化 → 识别 → 打分」封装成一个可测试的对象。

为什么要单独抽出来：
    CLI 的 watch 命令和后面的悬浮窗，跑的是**完全相同**的一段逻辑，只有「结果怎么
    呈现」不一样。如果把它写在 UI 里，「换个花样看分数」就要重写一遍识别链路。
    所以这里只依赖 game_data / locate / recognize / scoring，不碰任何 UI。

两个防抖设计：
1. 帧差：OCR 一次 200ms 以上，不能每帧都跑。先比 48x48 灰度缩略图，画面真变了才识别。
2. 指纹：翻页时画面会连续变化好几帧，同一件遗器只上报一次。
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Iterable, Sequence

from .capture import WindowInfo, grab
from .game_data import GameData
from .locate import crop, frame_changed, frame_signature
from .models import CharacterScore, Relic, ScoreBreakdown
from .parse import ParsedPanel
from .recognize import read_panel
from .scoring import rank_relic, validate_hits


@dataclass(frozen=True, slots=True)
class RelicReport:
    """一次成功识别的完整结果，UI 只需要消费这个。"""

    relic: Relic
    panel: ParsedPanel
    top: tuple[ScoreBreakdown, ...]
    check: str | None  # 命中次数校验的告警，None 表示通过
    elapsed_ms: float
    at: float  # monotonic 时间戳

    @property
    def slot_name(self) -> str:
        return {
            "1": "头部", "2": "手部", "3": "躯干",
            "4": "脚部", "5": "位面球", "6": "连结绳",
        }[self.relic.slot]


def fingerprint(relic: Relic) -> tuple:
    """遗器指纹：判断「屏幕上还是不是同一件」。

    不用 relic_id——OCR 拿不到 id。用部位+等级+主词条+副词条组合，同屏两件
    完全相同的遗器概率极低，足够去重。
    """
    return (
        relic.slot,
        relic.level,
        relic.main_key,
        round(relic.main_value, 4),
        tuple((s.key, round(s.value, 5)) for s in relic.substats),
    )


class Monitor:
    """持续监视游戏窗口，产出一件件遗器的评分报告。"""

    def __init__(
        self,
        data: GameData,
        chars: Iterable[CharacterScore],
        win: WindowInfo,
        layout=None,
        *,
        top_n: int = 5,
        change_threshold: float = 1.5,
    ) -> None:
        self.data = data
        self.chars = list(chars)
        self.win = win
        self.layout = layout
        self.top_n = top_n
        self.change_threshold = change_threshold

        self._sig = None
        self._key = None
        self.seen = 0
        self.failures = 0
        self.last_note = ""

    # --- 内部 ---

    def _crop_box(self, frame=None):
        if self.layout is None:
            return None
        shape = frame.shape if frame is not None else (self.win.height, self.win.width)
        return self.layout.crop_box(shape)

    def _poll_frame(self, frame) -> RelicReport | None:
        cur = frame_signature(crop(frame, self._crop_box(frame)))
        if not frame_changed(self._sig, cur, self.change_threshold):
            return None
        self._sig = cur

        started = time.perf_counter()
        panel = read_panel(frame, self.data, layout=self.layout)
        if panel.relic is None:
            self.failures += 1
            self.last_note = "；".join(panel.warnings) or "未识别到完整遗器"
            return None

        key = fingerprint(panel.relic)
        if key == self._key:
            return None
        self._key = key
        self.seen += 1

        top = rank_relic(panel.relic, self.chars, self.data, top_n=self.top_n)
        return RelicReport(
            relic=panel.relic,
            panel=panel,
            top=tuple(top),
            check=validate_hits(panel.relic, self.data),
            elapsed_ms=(time.perf_counter() - started) * 1000,
            at=time.monotonic(),
        )

    # --- 对外 ---

    def poll(self, frame: Sequence | None = None) -> RelicReport | None:
        """抓一帧并处理。返回报告表示「发现了新的一件」；None 表示无变化/未读全。

        传入 frame 可用于离线回放与测试，不传则实时抓取游戏窗口。
        """
        if frame is None:
            frame = grab(self.win.to_rect())
        return self._poll_frame(frame)

    def poll_file(self, path) -> RelicReport | None:
        """从截图文件走同一条链路（测试与回归用）。"""
        import cv2  # noqa: PLC0415
        import numpy as np  # noqa: PLC0415

        buf = np.fromfile(str(path), dtype=np.uint8)  # 兼容中文路径
        image = cv2.imdecode(buf, cv2.IMREAD_COLOR)
        if image is None:
            raise ValueError(f"无法读取图片：{path}")
        return self._poll_frame(image)

    def reset(self) -> None:
        """清空去重状态，下一件同样的遗器也会重新上报。"""
        self._sig = None
        self._key = None
