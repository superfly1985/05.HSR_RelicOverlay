"""识别监控循环：把「抓帧 → 判断变化 → 识别 → 打分」封装成一个可测试的对象。

为什么要单独抽出来：
    CLI 的 watch 命令和后面的悬浮窗，跑的是**完全相同**的一段逻辑，只有「结果怎么
    呈现」不一样。如果把它写在 UI 里，「换个花样看分数」就要重写一遍识别链路。
    所以这里只依赖 game_data / locate / recognize / scoring，不碰任何 UI。

四层防抖，每一层都在回答同一个问题「我现在读到的这帧，是不是玩家当前选中的那件」：
1. 帧差：OCR 一次 200ms 以上，不能每帧都跑。先比 48x48 灰度缩略图，画面真变了才识别。
2. 稳定确认：翻页有 0.3~0.6s 的过渡动画，动画中间那帧会读成「部位是新的、副词条还是
   旧的」。检测到变化后等 settle 毫秒再看一眼，两次签名一致才 OCR。
3. 识别后复核：OCR 那 300ms 里玩家可能又翻了一页。读完再比一次签名，变了整份丢弃。
4. 指纹：同一件遗器只上报一次。

第五层是「丢弃」而不是「追上」：
    玩家连点翻页时，OCR 追不上是必然的——一轮 0.5s，一秒能翻三件。这里不试图
    补齐中间那几件，而是**只读最后停住的那一帧**。所以被丢弃的帧必须记住「这件
    还没读过」（`_dirty`），否则下一轮签名已经等于 `_sig`，会被当成「画面没动」，
    卡片就永远停在「识别中」——实机上「切换太快卡住」就是这个 bug。
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Sequence

from .capture import WindowInfo, grab, is_foreground
from .game_data import GameData
from .gate import (
    CHANGE_MIN_FULL,
    CHANGE_MIN_MOTION,
    SAME_TOLERANCE_FULL,
    SAME_TOLERANCE_MOTION,
    in_relic_bag,
    load_template,
    region_signatures,
    signature_diff,
)
from .locate import crop, frame_signature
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
    vetoed: int = 0  # 被「主词条/套装不推荐」否掉的角色数，面板用来提示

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
        tuple((s.key, round(s.value, 5), s.pending) for s in relic.substats),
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
        change_threshold: float | None = None,
        debug_dir=None,
        max_debug_frames: int = 12,
        mask_rect=None,
        settle: float = 0.14,
        recheck: bool = True,
        absent_after: int = 2,
        on_pending: Callable[[], None] | None = None,
        on_settled: Callable[[], None] | None = None,
        drop_after: int = 3,
        page_gate: bool = True,
        gate_template=None,
        gate_miss_after: int = 3,
    ) -> None:
        self.data = data
        self.chars = list(chars)
        self.win = win
        self.layout = layout
        self.top_n = top_n
        # 签名有两种标度（见 gate.signature_diff），阈值必须跟着签名来源走：
        # 配了 motion 区就用「显著变化面积占比」，退回整帧就用平均灰度差。
        self._motion_mode = bool(layout is not None and layout.motion)
        self.change_threshold = (
            change_threshold if change_threshold is not None
            else (CHANGE_MIN_MOTION if self._motion_mode else CHANGE_MIN_FULL)
        )
        # 「画面稳住了」的死区：文字区 ≤0.05% 算没动。比 change_threshold 更严，
        # 因为它要回答的是「这 140ms 里有没有动画在跑」。
        self.stable_tolerance = (
            SAME_TOLERANCE_MOTION if self._motion_mode else SAME_TOLERANCE_FULL
        )
        # 兜底掩膜：返回屏幕物理坐标 (left, top, w, h) 的回调。
        # 正常情况下浮层已经对截图 API 隐形（WDA_EXCLUDEFROMCAPTURE），根本不需要
        # 掩膜——那样反而会把卡片下面本来能读到的游戏文字涂掉。只有当亲和性设不上
        # （老版本 Windows 返回 FALSE）才退回涂黑，宁可少读几行，也不能把自己的
        # 卡片当游戏面板读进去。
        self.mask_rect = mask_rect
        # 识别失败时把「OCR 实际看到的画面」存下来，这是唯一能定位版面错位的证据。
        # 不存的话只能看到「未识别到部位」这种告警，没法判断是界面换了还是识别坏了。
        self.debug_dir = debug_dir
        self.max_debug_frames = max_debug_frames
        self.saved_frames = 0

        self._sig = None
        self._key = None
        self.seen = 0
        self.failures = 0
        self.last_note = ""

        # 稳定确认与复核。settle=0 会退化成「检测到变化立刻 OCR」的老行为，
        # 只有在帧率极低或需要极限延迟时才该这么做。
        self.settle = settle
        self.recheck = recheck
        self.absent_after = absent_after
        # 画面变了但还没读出结果时通知 UI：此刻卡片上的数字已经不代表当前选中的
        # 那件遗器了，必须先标成「识别中」，否则用户会把旧分数当成新的。
        self.on_pending = on_pending
        # 本轮读完了却没产出新报告（指纹重复）时通知 UI：可以把「识别中」撤掉了。
        # 没有这个回调，去重命中就等于把卡片永久钉在「识别中」。
        self.on_settled = on_settled
        # present: True=面板在，False=连续读不出来（视为不在场），None=还没判断
        self.present: bool | None = None
        self.fail_streak = 0
        self.unsettled = 0
        # 页面门控：左上角「背包」图标不在就直接返回，一次 OCR 都不跑。
        # 关掉它等于回到「靠识别失败来判断页面」的老行为，留作兜底开关。
        self.page_gate = page_gate
        # 门控的字形模板（data/gate_tab.png）。传路径就现取，传数组直接用（测试），
        # 都没有时只有颜色判据：更粗，但不会因为缺文件把玩家挡在门外。
        if gate_template is not None and not hasattr(gate_template, "shape"):
            gate_template = load_template(gate_template)
        self.gate_template = gate_template
        # 门控要连续「不在」这么多轮才算真的离开了页面。
        # 不防抖的话，鼠标滑过左上角把图标压暗一帧，就会被判成「离开」→ 清卡片 →
        # 光标移开又判「回来」→ 重读一次：一次没换件的鼠标移动换来一次重识别。
        self.gate_miss_after = max(1, gate_miss_after)
        self._gate_miss = 0
        # 门控当前的判定结果：True=不在背包-遗器页。浮层靠它决定整块窗口藏不藏，
        # 和 present 分开——present=False 还可能是「在页面上但读不出来」，
        # 那种情况该显示错误提示，而不是把浮层整个藏掉让玩家以为程序挂了。
        self.gate_blocked = False
        # 「画面变过、但这一件还没读过」。翻页太快被丢弃的帧全靠这个标记保住，
        # 否则下一轮帧差会说「没变化」而永远不读。
        self._dirty = False
        self.dropped = 0
        self.drop_after = max(1, drop_after)

    # --- 内部 ---

    def _save_fail(self, frame, panel: ParsedPanel) -> None:
        """留存识别失败的画面（裁剪到面板区域，即 OCR 真正读的那块）。"""
        if self.debug_dir is None or self.saved_frames >= self.max_debug_frames:
            return
        from .locate import save_image  # noqa: PLC0415

        self.saved_frames += 1
        stem = f"fail_{self.saved_frames:02d}"
        try:
            view = crop(frame, self._crop_box(frame))
            path = save_image(view, Path(self.debug_dir) / f"{stem}.png")
            note = "; ".join(panel.warnings) or "未识别到完整遗器"
            Path(self.debug_dir, f"{stem}.txt").write_text(note, encoding="utf-8")
        except Exception:  # noqa: BLE001 调试留存失败不能影响主流程
            return
        self.last_note += f"（已存 {path.name}）"


    def _crop_box(self, frame=None):
        if self.layout is None:
            return None
        shape = frame.shape if frame is not None else (self.win.height, self.win.width)
        return self.layout.crop_box(shape)

    def _signature(self, frame):
        boxes = self._motion_boxes(frame)
        if boxes:
            return region_signatures(frame, boxes)
        return frame_signature(crop(frame, self._crop_box(frame)))

    def _motion_boxes(self, frame) -> list[tuple[int, int, int, int]]:
        if self.layout is None:
            return []
        return self.layout.motion_boxes(frame.shape)

    def _diff(self, a, b) -> float:
        """两组签名的最大平均灰度差。0 = 一个像素都没动。"""
        return signature_diff(a, b)

    def _same(self, a, b) -> bool:
        """两帧签名是否算「没动」。容差取小死区而不是 0：文字区里图标列的悬停
        高亮、锁图标的呼吸微光都在框外，真正落在框内的只有极小面积抖动。"""
        return self._diff(a, b) <= self.stable_tolerance

    def _capture(self):
        frame = grab(self.win.to_rect())
        self._blank_mask(frame)
        return frame

    def _read(self, frame) -> tuple[ParsedPanel, float]:
        started = time.perf_counter()
        panel = read_panel(frame, self.data, layout=self.layout)
        return panel, (time.perf_counter() - started) * 1000

    def _finish(self, frame, panel: ParsedPanel, elapsed: float) -> RelicReport | None:
        if panel.relic is None:
            self.failures += 1
            self.fail_streak += 1
            self.last_note = "；".join(panel.warnings) or "未识别到完整遗器"
            # 连续读不出来才算「面板不在」。第一次失败可能只是翻页动画没稳住，
            # 这时候仍然值得留一张证据图，否则版面错位永远没人能复现。
            if self.fail_streak >= self.absent_after:
                self.present = False
                self.last_note = "未检测到遗器面板"
                # 关键：面板不在了就把去重指纹清掉。否则「关掉面板 → 再打开同一件」
                # 会因为指纹相同被判为「没有变化」，卡片永远停在空状态——这正是
                # 「浮窗和当前选中不一致」最隐蔽的一种。
                self._key = None
            else:
                self._save_fail(frame, panel)
            return None

        self.fail_streak = 0
        self.unsettled = 0
        self.present = True
        self.last_note = ""

        # 套装名也算进指纹：+0 的遗器经常「同部位、同主词条、无副词条」，两件
        # 不同套装的东西会撞成同一个指纹，翻页时卡片就会停在上一件的套装名上。
        key = fingerprint(panel.relic) + (panel.set_name or "",)
        if key == self._key:
            return None
        self._key = key
        self.seen += 1

        # 被否决的角色单独收着：面板要显示「排除了几个」，用户才知道名单为什么变短
        vetoed: list[ScoreBreakdown] = []
        top = rank_relic(panel.relic, self.chars, self.data, top_n=self.top_n,
                         vetoed=vetoed)
        return RelicReport(
            relic=panel.relic,
            panel=panel,
            top=tuple(top),
            check=validate_hits(panel.relic, self.data),
            elapsed_ms=elapsed,
            at=time.monotonic(),
            vetoed=len(vetoed),
        )

    def _poll_frame(self, frame, *, force: bool = False) -> RelicReport | None:
        """离线/回放路径：调用方给的帧视作「已经是稳定帧」，不等、不复核。"""
        cur = self._signature(frame)
        if not force and self._diff(self._sig, cur) <= self.change_threshold:
            return None
        self._sig = cur
        self._dirty = False
        panel, elapsed = self._read(frame)
        return self._finish(frame, panel, elapsed)

    def _drop(self, note: str) -> None:
        """整份丢弃本轮：画面还在动，读到的东西已经不代表当前选中。

        关键点是不动 `_dirty`——这一件仍然「还没读过」。下一次画面稳住时，
        帧差会说「没变化」，只有 `_dirty` 能提醒循环「还得读一次」。
        """
        self.unsettled += 1
        self.dropped += 1
        self.last_note = note
        if self.unsettled >= self.drop_after:
            # 连扔好几轮：不是「读不出来」，是玩家还在翻。停手，等画面静下来，
            # 顺便清掉 dirty——否则慢速轮询会一直重试同一件事。
            self.present = False
            self._dirty = False
            self.last_note = "画面持续变化，暂不识别"

    # --- 对外 ---

    def poll(self, frame: Sequence | None = None, *, force: bool = False) -> RelicReport | None:
        """抓一帧并处理。返回报告表示「发现了新的一件」；None 表示无变化/未读全/画面未稳。

        传入 frame 可用于离线回放与测试，不传则实时抓取游戏窗口。
        force=True 用于热键手动重读：跳过帧差判断，其余确认步骤照旧。
        """
        if frame is not None:
            return self._poll_frame(frame, force=force)

        # 游戏不在前台时抓到的是别的窗口（桌面、资源管理器…），必然识别失败。
        # 直接跳过，既不浪费一次 OCR，也不会往 fail/ 里灌无关截图。
        if not is_foreground(self.win):
            self.present = None
            return None

        first = self._capture()

        # 页面门控：不在背包/遗器页就到此为止。这一步比「读一遍再失败」便宜两个
        # 数量级（一次颜色统计 vs 一次 245ms 的 OCR），也是站在地图或战斗里时
        # 日志不再刷屏「面板不在」的原因。
        if not force and not self._in_page(first):
            self._gate_miss += 1
            if self._gate_miss < self.gate_miss_after:
                return None  # 抖一下不算离开：不清卡片、不动签名
            self.present = False
            self.gate_blocked = True
            self.last_note = "不在背包/遗器页"
            # 关键：**不清签名**。清掉的话，回到页面那一刻 `_sig is None` 会被
            # 当成「画面变了」，于是同一件遗器、光标刚从图标上挪开，也要重识别
            # 一遍——这就是「鼠标经过特征区域触发重新识别」的来源。
            # 只记一笔欠读：真离开过页面（卡片已被清空），回来时补读一次就够。
            self._dirty = True
            return None
        self._gate_miss = 0
        self.gate_blocked = False

        sig = self._signature(first)
        # 「画面变了」和「上次没读完」必须分开问。连点翻页时上一轮多半因为还在动
        # 被整份丢弃了，这一轮画面稳住、签名恰巧等于 `_sig`——只看帧差会判成
        # 「没变化」，那件东西一次都不会被读，卡片就卡在「识别中」。
        changed = force or self._sig is None or not self._same(sig, self._sig)
        if not changed and not self._dirty:
            return None
        if changed:
            self._sig = sig
            self._dirty = True
            # 已经判定「画面持续变化/面板不在」时不再反复标「识别中」：
            # 卡片刚被清成提示语，0.3 秒后再闪一次灰比一直灰着还难读。
            if self.on_pending is not None and self.present is not False:
                self.on_pending()  # UI 立刻把旧数据标成过期，别让它冒充当前选中

        frame_used, sig_stable = first, sig
        if self.settle > 0:
            time.sleep(self.settle)
            second = self._capture()
            sig2 = self._signature(second)
            if not self._same(sig, sig2):
                # 还在动（翻页动画、角色跑动）。这次不出结果，但记着欠一件没读。
                self._sig = sig2
                self._drop("画面仍在变化，丢弃本轮")
                return None
            frame_used, sig_stable = second, sig2

        panel, elapsed = self._read(frame_used)

        if self.recheck:
            sig3 = self._signature(self._capture())
            if not self._same(sig_stable, sig3):
                # 识别这 300ms 里画面又变了：读到的可能是过渡帧，
                # 也可能是玩家已经翻到下一件了——两种都不该显示。
                self._sig = sig3
                self._drop("识别期间画面又变了，已丢弃本次结果")
                return None
            self._sig = sig3

        report = self._finish(frame_used, panel, elapsed)
        if report is not None:
            self._dirty = False
            self.unsettled = 0
            return report
        if panel.relic is not None:
            # 读全了但指纹重复：这一轮到此为止，让 UI 把「识别中」撤回，
            # 卡片继续显示同一件的已有结果。
            self._dirty = False
            self.unsettled = 0
            if self.on_settled is not None:
                self.on_settled()
            return None
        # 没读全：保持待读，下一轮再试；连败到 absent_after 由 present=False 兜底。
        self._dirty = self.fail_streak < self.absent_after
        return None

    def _in_page(self, frame) -> bool:
        """当前画面是不是「背包 - 遗器」页。没配门控区时一律放行。"""
        if not self.page_gate or self.layout is None:
            return True
        box = self.layout.gate_box(frame.shape)
        return in_relic_bag(frame, box, self.gate_template)

    def _blank_mask(self, frame) -> None:
        """把浮层占的那块涂黑（只在亲和性没设上时才会挂上）。"""
        if self.mask_rect is None:
            return
        rect = self.mask_rect()
        if not rect:
            return
        left, top, width, height = rect
        # 屏幕坐标 → 帧内坐标；grab 的原点是游戏窗口左上角
        x0 = max(0, left - self.win.left)
        y0 = max(0, top - self.win.top)
        x1 = min(frame.shape[1], x0 + width)
        y1 = min(frame.shape[0], y0 + height)
        if x1 > x0 and y1 > y0:
            frame[y0:y1, x0:x1] = 0

    def poll_file(self, path) -> RelicReport | None:
        """从截图文件走同一条链路（测试与回归用）。"""
        import cv2  # noqa: PLC0415
        import numpy as np  # noqa: PLC0415

        buf = np.fromfile(str(path), dtype=np.uint8)  # 兼容中文路径
        image = cv2.imdecode(buf, cv2.IMREAD_COLOR)
        if image is None:
            raise ValueError(f"无法读取图片：{path}")
        return self._poll_frame(image)

    def abort_round(self, note: str) -> None:
        """本轮异常退出（抓帧失败、OCR 抛错）：结账，别让「识别中」挂死。

        异常多半是持续性的——游戏被关掉、截图接口失效。不清 `_dirty` 的话每轮都
        重试同一件失败的事，卡片也永远停在灰状态；清掉并计入丢弃，连着几次就退回
        「面板不在」的提示，用户至少知道出事了。
        """
        self._dirty = False
        self.last_note = note
        self.unsettled += 1
        if self.unsettled >= self.drop_after:
            self.present = False

    def reset(self) -> None:
        """清空去重状态，下一件同样的遗器也会重新上报。"""
        self._sig = None
        self._key = None
        self._dirty = False
        self.unsettled = 0
        self._gate_miss = 0
        self.gate_blocked = False
