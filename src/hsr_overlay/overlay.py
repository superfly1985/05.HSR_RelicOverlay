"""透明置顶浮层：贴在游戏窗口上，翻到哪件遗器就显示它的评分。

形态说明：
    星铁是 Unity IL2CPP + mhyprot 反作弊，进程内注入（ImGui/MelonLoader）会触发
    保护模块，属于明确封号行为。所以这里走外部浮层：不碰游戏进程、不读内存、
    不改游戏文件，只做「截图 + 识别 + 在屏幕上画一个窗口」。

一个必须处理的问题：
    浮层上的内容会被自己的截图抓进去——而浮层上写的正是「暴击率 32.4%」这种
    词条行，OCR 会把它当真的读进来。解法是 SetWindowDisplayAffinity(
    WDA_EXCLUDEFROMCAPTURE)：让这个窗口对屏幕捕获 API 不可见。已实测生效。

UI 全部自绘而不是拼 QSS 控件：卡片小、元素少，自绘能精确控制排版和层级，
也避免透明窗口下子控件的重绘问题。
"""

from __future__ import annotations

import ctypes
import threading
from ctypes import wintypes
from pathlib import Path

from PySide6.QtCore import QPoint, QRect, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QApplication, QWidget

from .capture import WindowInfo, find_game_window, is_foreground
from .format import format_prop, format_value, slot_name
from .game_data import GameData
from .locate import DEFAULT_CARD_ANCHOR
from .monitor import Monitor, RelicReport

# ---------------------------------------------------------------- Win32

_user32 = ctypes.WinDLL("user32", use_last_error=True)

GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WDA_EXCLUDEFROMCAPTURE = 0x11


def set_click_through(hwnd: int, enabled: bool = True) -> bool:
    """鼠标穿透：点击直接落到下面的游戏窗口。"""
    style = _user32.GetWindowLongW(wintypes.HWND(hwnd), GWL_EXSTYLE)
    new = (style | WS_EX_LAYERED | WS_EX_TRANSPARENT) if enabled else (
        style & ~WS_EX_TRANSPARENT
    )
    _user32.SetWindowLongW(wintypes.HWND(hwnd), GWL_EXSTYLE, new)
    return bool(new & WS_EX_TRANSPARENT)


def exclude_from_capture(hwnd: int) -> bool:
    """让窗口对截图 API 不可见，避免浮层内容被自己的 OCR 读到。"""
    return bool(
        _user32.SetWindowDisplayAffinity(wintypes.HWND(hwnd), WDA_EXCLUDEFROMCAPTURE)
    )


def window_rect(win: WindowInfo) -> tuple[int, int, int, int]:
    rect = wintypes.RECT()
    if not _user32.GetWindowRect(wintypes.HWND(win.hwnd), ctypes.byref(rect)):
        return win.left, win.top, win.width, win.height
    return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top


# ---------------------------------------------------------------- 配色

BG = QColor(14, 16, 22, 236)
BORDER = QColor(255, 255, 255, 26)
TEXT = QColor(232, 234, 240)
DIM = QColor(146, 152, 168)
FAINT = QColor(96, 102, 118)
GOLD = QColor(245, 196, 81)
CYAN = QColor(125, 211, 252)
SLATE = QColor(120, 128, 145)

# 卡片宽度：一行要排下「序号 名字 适配数 主属性 4~5 个词条标记 得分」。
# 320px 级放不下，实测 424px 是 1440p 下既不挤、也不越出面板右缘的折中值。
CARD_W = 440
PAD = 14

# 行距与列位：paint 与 _plan 共用，避免两处各写一套导致内容被裁
TITLE_H = 22
SET_H = 18
MAIN_H = 26
SUB_ROW_H = 21
LEGEND_H = 18
CHAR_ROW_H = 22

COL_IDX = PAD
COL_NAME = PAD + 16
W_NAME = 62
COL_HIT = COL_NAME + W_NAME + 8
COL_MAIN = COL_HIT + 26
W_MAIN = 30
COL_MARK = COL_MAIN + W_MAIN
W_SCORE = 72
COL_SCORE = CARD_W - PAD - W_SCORE
W_MARK = COL_SCORE - COL_MARK - 6


def _tier_color(ratio: float) -> QColor:
    if ratio >= 0.80:
        return GOLD
    if ratio >= 0.60:
        return CYAN
    return SLATE


# ---------------------------------------------------------------- 卡片


class ReportCard(QWidget):
    """自绘卡片。没有数据时显示等待状态，而不是空白窗口。"""

    # 内容高度随数据变化（副词条条数、Top N 行数），外层窗口必须跟着改尺寸，
    # 否则超出部分会被窗口边界裁掉。
    size_changed = Signal(int)

    def __init__(self) -> None:
        super().__init__()
        self.report: RelicReport | None = None
        self.data: GameData | None = None
        self.status = "打开遗器详情，自动显示评分"
        self.setFixedWidth(CARD_W)
        self.setFixedHeight(84)

    def set_data(self, data: GameData) -> None:
        self.data = data

    def show_report(self, report: RelicReport) -> None:
        self.report = report
        self.status = ""
        self.setFixedHeight(self._measure())
        self.size_changed.emit(self.height())
        self.update()

    def show_status(self, text: str) -> None:
        was_idle = self.report is None
        self.status = text
        if was_idle:
            self.setFixedHeight(84)
            self.size_changed.emit(self.height())
        self.update()

    def _plan(self) -> dict:
        """算出各段起点与总高度。paint 与 measure 必须共用这一份，否则两处
        各写一套纵向累加，迟早对不上（表现就是内容被窗口底边裁掉）。"""
        rep = self.report
        if rep is None:
            return {"height": 84}
        subs = rep.panel.subs
        two_col = len(subs) == 4
        sub_rows = (len(subs) + 1) // 2 if two_col else len(subs)
        y = PAD
        plan: dict = {"title": y}
        y += TITLE_H
        plan["set"] = y
        y += SET_H
        plan["main"] = y
        y += MAIN_H
        plan["subs"] = y
        y += sub_rows * SUB_ROW_H
        plan["divider"] = y + 5
        y += 12
        plan["legend"] = y
        y += LEGEND_H
        plan["rows"] = y
        height = y + len(rep.top) * CHAR_ROW_H + (18 if rep.check else 0) + PAD
        plan.update(height=height, sub_rows=sub_rows, two_col=two_col)
        return plan

    def _measure(self) -> int:
        return self._plan()["height"]

    # --- 绘制 ---

    def paintEvent(self, _event) -> None:  # noqa: N802 Qt 命名
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)
        rect = self.rect().adjusted(0, 0, -1, -1)
        path = QPainterPath()
        path.addRoundedRect(rect.toRectF(), 14, 14)
        p.fillPath(path, BG)
        p.setPen(QPen(BORDER, 1))
        p.drawPath(path)

        if self.report is None or self.data is None:
            self._paint_idle(p)
            return
        self._paint_report(p)

    def _paint_idle(self, p: QPainter) -> None:
        p.setPen(TEXT)
        p.setFont(QFont("Microsoft YaHei UI", 11, QFont.Weight.DemiBold))
        p.drawText(QRect(PAD, PAD - 4, CARD_W - PAD * 2, 22),
                   Qt.AlignLeft | Qt.AlignVCenter, "遗器评分")
        p.setPen(DIM)
        p.setFont(QFont("Microsoft YaHei UI", 9))
        text = self.status or "打开遗器详情，自动显示评分"
        p.drawText(QRect(PAD, PAD + 24, CARD_W - PAD * 2, 20),
                   Qt.AlignLeft | Qt.AlignVCenter, text)

    def _paint_report(self, p: QPainter) -> None:
        report = self.report
        assert report is not None and self.data is not None
        relic = report.relic
        data = self.data
        plan = self._plan()
        inner = CARD_W - PAD * 2

        # 抬头两行：部位等级，套装名
        p.setFont(QFont("Microsoft YaHei UI", 11, QFont.Weight.DemiBold))
        p.setPen(TEXT)
        p.drawText(QRect(PAD, plan["title"], inner, TITLE_H),
                   Qt.AlignLeft | Qt.AlignVCenter,
                   f"{slot_name(relic.slot)} +{relic.level}")
        p.setFont(QFont("Microsoft YaHei UI", 8))
        p.setPen(FAINT)
        p.drawText(QRect(PAD, plan["set"] + 3, inner, 14),
                   Qt.AlignLeft | Qt.AlignVCenter,
                   report.panel.set_name or "未知套装")

        # 主词条
        y = plan["main"]
        p.setFont(QFont("Microsoft YaHei UI", 9))
        p.setPen(DIM)
        p.drawText(QRect(PAD, y, 22, 24), Qt.AlignLeft | Qt.AlignVCenter, "主")
        p.setFont(QFont("Microsoft YaHei UI", 11, QFont.Weight.DemiBold))
        p.setPen(GOLD)
        p.drawText(QRect(PAD + 24, y, inner - 24, 24), Qt.AlignLeft | Qt.AlignVCenter,
                   f"{format_prop(data, relic.main_key)} "
                   f"{format_value(data, relic.main_key, relic.main_value)}")

        # 副词条：4 条两列，3 条单列
        p.setFont(QFont("Microsoft YaHei UI", 9))
        subs = report.panel.subs
        y = plan["subs"]
        gap = 14
        colw = (inner - gap) // 2 if plan["two_col"] else inner
        for i, snap in enumerate(subs):
            if plan["two_col"]:
                col, row = (0, i) if i < 2 else (1, i - 2)
            else:
                col, row = 0, i
            x = PAD + col * (colw + gap)
            p.setPen(FAINT)
            p.drawText(QRect(x, y + row * SUB_ROW_H, colw - 10, 20),
                       Qt.AlignLeft | Qt.AlignVCenter, format_prop(data, snap.prop))
            p.setPen(CYAN if snap.low_confidence else TEXT)
            p.drawText(QRect(x, y + row * SUB_ROW_H, colw, 20),
                       Qt.AlignRight | Qt.AlignVCenter,
                       format_value(data, snap.prop, snap.value))

        # 分隔线
        p.setPen(QPen(QColor(255, 255, 255, 22), 1))
        p.drawLine(PAD, plan["divider"], CARD_W - PAD, plan["divider"])

        # 「角色适配」列头
        y = plan["legend"]
        p.setFont(QFont("Microsoft YaHei UI", 8, QFont.Weight.DemiBold))
        p.setPen(DIM)
        p.drawText(QRect(PAD, y, 90, LEGEND_H), Qt.AlignLeft | Qt.AlignVCenter, "角色适配")
        p.setFont(QFont("Microsoft YaHei UI", 7))
        p.setPen(FAINT)
        p.drawText(QRect(COL_MAIN, y, W_MAIN, LEGEND_H),
                   Qt.AlignLeft | Qt.AlignVCenter, "主")
        settled = all(b.settled for b in report.top) if report.top else False
        p.drawText(QRect(COL_SCORE, y, W_SCORE, LEGEND_H),
                   Qt.AlignRight | Qt.AlignVCenter,
                   "得分" if settled else "满级得分")

        # 角色行
        marks_font = QFont("Microsoft YaHei UI")
        marks_font.setPointSizeF(7.5)
        for i, b in enumerate(report.top, 1):
            y = plan["rows"] + (i - 1) * CHAR_ROW_H
            p.setFont(QFont("Microsoft YaHei UI", 9))
            p.setPen(FAINT)
            p.drawText(QRect(COL_IDX, y, 14, 20), Qt.AlignLeft | Qt.AlignVCenter, str(i))

            # 名字：5 字以内大多数能用；超长就省略，避免压到适配数列
            p.setPen(TEXT)
            fm = QFontMetrics(p.font())
            p.drawText(QRect(COL_NAME, y, W_NAME, 20), Qt.AlignLeft | Qt.AlignVCenter,
                       fm.elidedText(b.name, Qt.ElideRight, W_NAME - 2))

            # 适配属性数：主 1 + 命中的副词条条数
            p.setFont(QFont("Microsoft YaHei UI", 8))
            p.setPen(GOLD if b.hits >= 5 else DIM)
            p.drawText(QRect(COL_HIT, y, 26, 20), Qt.AlignLeft | Qt.AlignVCenter,
                       f"{b.hits}项")

            # 主属性：只显示适配的（不适配就留空，列位仍然对齐）
            if b.main_ok:
                p.setPen(GOLD)
                p.drawText(QRect(COL_MAIN, y, W_MAIN, 20),
                           Qt.AlignLeft | Qt.AlignVCenter, b.main_name)

            # 副属性标记：按该角色的优势顺序，命中 +1，没有 +0
            p.setFont(marks_font)
            n = max(1, len(b.marks))
            cell = W_MARK / n
            for j, mark in enumerate(b.marks):
                p.setPen(CYAN if mark.hit else FAINT)
                p.drawText(QRect(int(COL_MARK + j * cell), y, int(cell) - 4, 20),
                           Qt.AlignLeft | Qt.AlignVCenter,
                           f"{mark.name}+{1 if mark.hit else 0}")

            # 得分：满级是确定值；未满级给强化到 +15 的区间
            p.setPen(_tier_color(b.final))
            p.setFont(QFont("Microsoft YaHei UI", 9, QFont.Weight.DemiBold))
            text = (f"{b.total * 100:.1f}%" if b.settled else
                    f"{b.proj_low * 100:.1f}~{b.proj_high * 100:.1f}%")
            p.drawText(QRect(COL_SCORE, y, W_SCORE, 20),
                       Qt.AlignRight | Qt.AlignVCenter, text)

        if report.check:
            p.setFont(QFont("Microsoft YaHei UI", 8))
            p.setPen(QColor(248, 113, 113))
            p.drawText(QRect(PAD, plan["rows"] + len(report.top) * CHAR_ROW_H + 2,
                             inner, 16),
                       Qt.AlignLeft | Qt.AlignVCenter, "数值可能读错，谨慎参考")


# ---------------------------------------------------------------- 后台识别


class MonitorWorker(QThread):
    """在后台线程跑识别循环。OCR 一次 200ms 以上，放主线程会把界面拖住。"""

    report = Signal(object)
    status = Signal(str)

    def __init__(self, monitor: Monitor, interval: float = 0.3,
                 verbose: bool = False) -> None:
        super().__init__()
        self.monitor = monitor
        self.interval = interval
        self.verbose = verbose
        self._stop = threading.Event()

    def run(self) -> None:  # noqa: D102
        while not self._stop.is_set():
            try:
                got = self.monitor.poll()
            except Exception as exc:  # noqa: BLE001 单帧失败不该终止整个监听
                self.status.emit(f"识别异常：{exc}")
                got = None
            if got is not None:
                if self.verbose:
                    relic = got.relic
                    print(f"  [识别] {slot_name(relic.slot)} +{relic.level} "
                          f"{got.panel.set_name or '?'} {got.elapsed_ms:.0f}ms "
                          f"top1={got.top[0].name} {got.top[0].total * 100:.1f}%",
                          flush=True)
                self.report.emit(got)
            elif self.monitor.last_note:
                if self.verbose:
                    print(f"  [未读全] {self.monitor.last_note}", flush=True)
                self.status.emit(self.monitor.last_note)
                self.monitor.last_note = ""
            self._stop.wait(self.interval)

    def stop(self) -> None:
        self._stop.set()
        self.wait(4000)


# ---------------------------------------------------------------- 浮层


class Overlay(QWidget):
    def __init__(self, card: ReportCard, win: WindowInfo, click_through: bool = True,
                 visible: bool = True, anchor: tuple[float, float] | None = None):
        super().__init__()
        self.win = win
        self._click_through = click_through
        self._drag_from: QPoint | None = None
        # 锚点是窗口内的相对比例，默认落在「套装描述」那块空白上：
        # 之前贴右缘顶部会压住副词条数值和角色列表，那是玩家真正要读的内容。
        self.anchor = anchor or DEFAULT_CARD_ANCHOR

        self.setWindowFlags(
            Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setWindowTitle("HSR Relic Overlay")

        card.setParent(self)
        card.setFixedWidth(CARD_W)
        card.move(0, 0)
        self.card = card
        # 尺寸必须跟卡片对齐，不能写死：卡片高度由数据决定
        self.resize(CARD_W, card.height())
        card.size_changed.connect(self._sync_height)

        self._apply_position()
        if visible:
            self.show()

        hwnd = int(self.winId())
        exclude_from_capture(hwnd)
        if click_through:
            self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            set_click_through(hwnd, True)

        # 每 200ms 检查游戏窗口位置：只是一种极轻的 GetWindowRect，
        # 比 SetWinEventHook 简单可靠，空闲开销可忽略。
        self._follow = QTimer(self)
        self._follow.timeout.connect(self._track)
        self._follow.start(200)

    # --- 尺寸 ---

    def _sync_height(self, height: int) -> None:
        """卡片内容变高/变矮时同步外层窗口。

        自绘控件的高度由数据决定，而父窗口尺寸不会自动跟随子控件，
        不同步的话多出来的内容会被窗口边界直接裁掉（表现为卡片下半截消失）。
        """
        self.card.move(0, 0)
        self.card.resize(CARD_W, height)
        self.resize(CARD_W, height)
        # 变高后可能顶破窗口底边，重算一次位置（_apply_position 会夹在窗口内）
        self._apply_position()

    # --- 位置 ---

    def _apply_position(self) -> None:
        left, top, width, height = window_rect(self.win)
        ax, ay = self.anchor
        # 锚点按「卡片左上角」解释，再夹住四边：窗口越小越可能顶出去，
        # 夹一下总比露出一半在屏幕外好。
        x = left + int(ax * width)
        y = top + int(ay * height)
        x = min(x, left + width - self.width() - 8)
        x = max(x, left + 8)
        y = min(y, top + height - self.height() - 8)
        y = max(y, top + 8)
        self.move(x, y)

    def _track(self) -> None:
        if not is_foreground(self.win):
            if self.isVisible():
                self.hide()
            return
        if not self.isVisible():
            self.show()
        left, top, width, height = window_rect(self.win)
        if (left, top, width, height) != (self.win.left, self.win.top,
                                          self.win.width, self.win.height):
            self.win = WindowInfo(self.win.hwnd, self.win.title, left, top, width, height)
            if self._drag_from is None:
                self._apply_position()

    # --- 拖拽（仅关闭穿透时可用） ---

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if not self._click_through and event.button() == Qt.LeftButton:
            self._drag_from = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag_from is not None:
            self.move(event.globalPosition().toPoint() - self._drag_from)

    def mouseReleaseEvent(self, _event) -> None:  # noqa: N802
        self._drag_from = None


# ---------------------------------------------------------------- 入口


def run(data_dir: Path, top_n: int = 5, interval: float = 0.3,
        click_through: bool = True, duration: float = 0.0,
        verbose: bool = False, debug_dir: Path | None = None,
        anchor: tuple[float, float] | None = None) -> int:
    """启动浮层。返回退出码。"""
    from .cli import load_chars
    from .game_data import load_game_data
    from .locate import load_layout

    data = load_game_data(data_dir)
    chars = load_chars(data_dir)
    layout = load_layout(data_dir)

    try:
        win = find_game_window()
    except Exception as exc:  # noqa: BLE001
        print(f"找不到游戏窗口：{exc}")
        return 1

    app = QApplication.instance() or QApplication([])
    card = ReportCard()
    card.set_data(data)
    card.show_status("打开遗器详情，自动显示评分")

    overlay = Overlay(card, win, click_through=click_through, anchor=anchor or layout.card)
    monitor = Monitor(data, chars.values(), win, layout=layout, top_n=top_n,
                      debug_dir=debug_dir)
    worker = MonitorWorker(monitor, interval=interval, verbose=verbose)
    worker.report.connect(card.show_report)
    worker.status.connect(card.show_status)
    worker.start()

    if duration > 0:
        QTimer.singleShot(int(duration * 1000), app.quit)

    ax, ay = overlay.anchor
    print(f"浮层已启动（{'鼠标穿透' if click_through else '可拖拽'}），"
          f"锚点 {ax:.3f},{ay:.3f}（窗口内相对位置，卡片左上角）。", flush=True)
    print("Ctrl+C 结束。" if duration == 0 else f"{duration:.0f} 秒后自动结束。", flush=True)
    try:
        app.exec()
    finally:
        worker.stop()
        overlay.close()
    return 0
