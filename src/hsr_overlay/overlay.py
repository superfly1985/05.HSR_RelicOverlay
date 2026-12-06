"""透明置顶浮层：贴在游戏窗口上，翻到哪件遗器就显示它的评分。

形态说明：
    星铁是 Unity IL2CPP + mhyprot 反作弊，进程内注入（ImGui/MelonLoader）会触发
    保护模块，属于明确封号行为。所以这里走外部浮层：不碰游戏进程、不读内存、
    不改游戏文件，只做「截图 + 识别 + 在屏幕上画一个窗口」。

一个必须处理的问题：
    浮层上的内容会被自己的截图抓进去——而浮层上写的正是「暴击率 32.4%」这种
    词条行，OCR 会把它当真的读进来。半透明圆角窗口是「分层窗口」，而
    SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE) 对分层窗口直接返回 FALSE。
    所以兜底方案是：截图后按自身矩形把卡片那块涂黑，再送 OCR。

UI 全部自绘而不是拼 QSS 控件：卡片小、元素少，自绘能精确控制排版和层级，
也避免透明窗口下子控件的重绘问题。
"""

from __future__ import annotations

import ctypes
import threading
from ctypes import wintypes
from pathlib import Path

from PySide6.QtCore import (QAbstractNativeEventFilter, QObject, QPoint, QRect,
                            Qt, QThread, QTimer, Signal)
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QApplication, QWidget

from .capture import WindowInfo, find_game_window, is_foreground
from .format import format_prop, format_value, slot_name
from .game_data import GameData
from .locate import DEFAULT_CARD_ANCHOR
from .monitor import Monitor, RelicReport
from .theme import stat_color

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


def capture_excluded(hwnd: int) -> bool:
    """回读实际生效的亲和性。

    不能只看 SetWindowDisplayAffinity 的返回值：改扩展样式（WS_EX_LAYERED 等）
    会让 DWM 重建合成表面，之前设的亲和性被**静默清掉**，调用过也是白调。
    实测就是这样——设置成功、读回来却是 0，于是浮层把自己画进了截图，
    OCR 把卡片上的「手部 +0」「攻击力 56」当成游戏面板读走，主词条校验全灭。
    """
    value = wintypes.DWORD(0)
    if not _user32.GetWindowDisplayAffinity(wintypes.HWND(hwnd), ctypes.byref(value)):
        return False
    return value.value == WDA_EXCLUDEFROMCAPTURE


def window_rect(win: WindowInfo) -> tuple[int, int, int, int]:
    rect = wintypes.RECT()
    if not _user32.GetWindowRect(wintypes.HWND(win.hwnd), ctypes.byref(rect)):
        return win.left, win.top, win.width, win.height
    return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top


# ---------------------------------------------------------------- 配色

# 不透明度：236 看着「够黑」，实际底下亮色文字还能透出 7%（灰字在近黑底上
# 反而更显眼），盖着套装描述时两段文字会糊在一起。250 之后透出量 2%，近乎全遮。
BG = QColor(12, 14, 20, 255)
BORDER = QColor(255, 255, 255, 26)
TEXT = QColor(232, 234, 240)
DIM = QColor(146, 152, 168)
FAINT = QColor(96, 102, 118)
GOLD = QColor(245, 196, 81)
CYAN = QColor(125, 211, 252)
SLATE = QColor(120, 128, 145)

# 卡片宽度：一行要排下「序号 名字 适配数 主属性 4~5 个词条标记 得分」。
# 宽度是量出来的，不是拍的：主属性列要放下 35px 的「生命%」，四个标记格各要
# 放下 42px 的「生命%+1」（7.5pt），得分列要放下 68px 的「62.0~67.1%」（9pt）。
CARD_W = 460
PAD = 14

# 行距与列位：paint 与 _plan 共用，避免两处各写一套导致内容被裁
TITLE_H = 22
SET_H = 18
MAIN_H = 26
SUB_ROW_H = 21
LEGEND_H = 18
CHAR_ROW_H = 22
EMPTY_H = 24  # 「无推荐角色」占位行的高度，与一行角色等高略高

COL_IDX = PAD
COL_NAME = PAD + 16
W_NAME = 64
W_HIT = 24
COL_HIT = COL_NAME + W_NAME + 8
COL_MAIN = COL_HIT + W_HIT
W_MAIN = 40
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


def _stat_color(data: GameData | None, prop: str) -> QColor:
    """词条颜色。数据还没加载时退回金色，不至于画成黑色看不见。"""
    if data is None:
        return GOLD
    return QColor(stat_color(data, prop))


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
        # 画面刚变、新结果还没读出来：此刻 report 里那件已经不是当前选中的了。
        self.pending = False
        self.setFixedWidth(CARD_W)
        self.setFixedHeight(84)

    def set_data(self, data: GameData) -> None:
        self.data = data

    def show_report(self, report: RelicReport) -> None:
        self.report = report
        self.pending = False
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

    def set_pending(self, on: bool) -> None:
        """把卡片标成「识别中」。不改变几何——翻页时高度来回跳比变灰还难读。"""
        if self.pending == on:
            return
        self.pending = on
        self.update()

    def show_absent(self, text: str) -> None:
        """面板不在了：清掉旧数据，别让上一件的分数留在屏幕上。"""
        if self.report is None and self.status == text:
            return
        self.report = None
        self.pending = False
        self.status = text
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
        # 一个角色都没剩下时不留空白：写一行「无推荐角色」，否则卡片底部像被裁掉了
        rows_h = len(rep.top) * CHAR_ROW_H if rep.top else EMPTY_H
        height = y + rows_h + (18 if rep.check else 0) + PAD
        plan.update(height=height, sub_rows=sub_rows, two_col=two_col, rows_h=rows_h)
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

        # 识别中：整张压暗，但保留几何。用户一眼能看出「这组数字不作数」，
        # 又不会因为卡片忽高忽低而挡住上面的词条。
        if self.pending:
            p.setOpacity(0.35)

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
        p.setPen(_stat_color(data, relic.main_key))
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
            # 词条名按大类上色，数值保持亮白：颜色编码挂在「是什么属性」上，
            # 数值本身只需要读得清。
            # 两种「不作数」的行要能一眼分开：
            #   pending  第 4 条「+3 可激活」，名字与数值都压暗，数值后标（+3）
            #   inferred 数值没读到、按基础值反推，数值加「~」并用青色提示复核
            name_color = _stat_color(data, snap.prop)
            if snap.pending:
                name_color = QColor(name_color)
                name_color.setAlpha(110)
            p.setPen(name_color)
            p.drawText(QRect(x, y + row * SUB_ROW_H, colw - 10, 20),
                       Qt.AlignLeft | Qt.AlignVCenter, format_prop(data, snap.prop))

            value = format_value(data, snap.prop, snap.value)
            # 两个标记可以同时成立：第 4 条「+3 可激活」的数值也可能没读到。
            # 写成 elif 会把 `~` 吃掉，用户就以为 2.0 是读到的确定值。
            if snap.inferred:
                value = "~" + value
            if snap.pending:
                value += "（+3）"
            if snap.pending:
                p.setPen(FAINT)
            elif snap.inferred or snap.low_confidence:
                p.setPen(CYAN)
            else:
                p.setPen(TEXT)
            p.drawText(QRect(x, y + row * SUB_ROW_H, colw, 20),
                       Qt.AlignRight | Qt.AlignVCenter, value)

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
        # 名单变短的原因要写在卡上：不说「排除了 12 个」，用户会以为漏识别了
        if report.vetoed:
            p.drawText(QRect(COL_MARK, y, W_MARK, LEGEND_H),
                       Qt.AlignRight | Qt.AlignVCenter,
                       f"已排除 {report.vetoed} 个不推荐角色")
        settled = all(b.settled for b in report.top) if report.top else False
        p.drawText(QRect(COL_SCORE, y, W_SCORE, LEGEND_H),
                   Qt.AlignRight | Qt.AlignVCenter,
                   "得分" if settled else "满级得分")

        # 角色行
        marks_font = QFont("Microsoft YaHei UI")
        marks_font.setPointSizeF(7.5)
        if not report.top:
            # 全部被否决：这张卡没有可给的人。说清楚是哪一道没过，
            # 不然用户只会看到「识别成功了但一个人都没有」，以为是 bug。
            p.setFont(QFont("Microsoft YaHei UI", 9))
            p.setPen(DIM)
            p.drawText(QRect(PAD, plan["rows"], inner, EMPTY_H),
                       Qt.AlignLeft | Qt.AlignVCenter,
                       "没有角色推荐这件（套装或主词条都不匹配）")
        for i, b in enumerate(report.top, 1):
            y = plan["rows"] + (i - 1) * CHAR_ROW_H
            p.setFont(QFont("Microsoft YaHei UI", 9))
            p.setPen(FAINT)
            p.drawText(QRect(COL_IDX, y, 14, 20), Qt.AlignLeft | Qt.AlignVCenter, str(i))

            # 名字：5 字以内大多数能用；超长就省略，避免压到适配数列
            p.setPen(TEXT)
            fm = QFontMetrics(p.font())
            room = W_NAME - (12 if not b.set_checked else 2)
            p.drawText(QRect(COL_NAME, y, W_NAME, 20), Qt.AlignLeft | Qt.AlignVCenter,
                       fm.elidedText(b.name, Qt.ElideRight, room))
            # 套装没校验（推荐表没覆盖这个角色，或套装比快照新）时标个 ?
            # 不标的话，用户没法区分「套装确认推荐」和「根本没查」
            if not b.set_checked:
                p.setFont(QFont("Microsoft YaHei UI", 7.5))
                p.setPen(FAINT)
                p.drawText(QRect(COL_NAME + room + 1, y, 10, 20),
                           Qt.AlignLeft | Qt.AlignVCenter, "?")
                p.setFont(QFont("Microsoft YaHei UI", 9))

            # 适配属性数：主 1 + 命中的副词条条数
            p.setFont(QFont("Microsoft YaHei UI", 8))
            p.setPen(GOLD if b.hits >= 5 else DIM)
            p.drawText(QRect(COL_HIT, y, W_HIT, 20), Qt.AlignLeft | Qt.AlignVCenter,
                       f"{b.hits}项")

            # 主属性：只显示适配的（不适配就留空，列位仍然对齐）
            if b.main_ok:
                # 颜色取的是遗器主词条本身的颜色，所以「主 红/绿/蓝」本身就带了
                # 属性信息，不用再读那两个字。
                p.setPen(_stat_color(data, relic.main_key))
                p.drawText(QRect(COL_MAIN, y, W_MAIN - 4, 20),
                           Qt.AlignLeft | Qt.AlignVCenter, b.main_name)

            # 副属性标记：按该角色的优势顺序，命中 +1，没有 +0
            # 「+3 可激活」的那条画暗：它到 +15 一定生效，但现在还没有
            p.setFont(marks_font)
            n = max(1, len(b.marks))
            cell = W_MARK / n
            for j, mark in enumerate(b.marks):
                if not mark.hit:
                    p.setPen(FAINT)
                elif mark.pending:
                    color = QColor(_stat_color(data, mark.key))
                    color.setAlpha(110)
                    p.setPen(color)
                else:
                    p.setPen(_stat_color(data, mark.key))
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
            p.drawText(QRect(PAD, plan["rows"] + plan["rows_h"] + 2,
                             inner, 16),
                       Qt.AlignLeft | Qt.AlignVCenter, "数值可能读错，谨慎参考")

        if self.pending:
            p.setOpacity(1.0)  # 徽标不跟着压暗，否则看不出在干什么
            p.setFont(QFont("Microsoft YaHei UI", 8, QFont.Weight.DemiBold))
            p.setPen(CYAN)
            p.drawText(QRect(PAD, plan["title"], inner, TITLE_H),
                       Qt.AlignRight | Qt.AlignVCenter, "识别中…")


# ---------------------------------------------------------------- 后台识别


class MonitorWorker(QThread):
    """在后台线程跑识别循环。OCR 一次 200ms 以上，放主线程会把界面拖住。"""

    report = Signal(object)
    status = Signal(str)
    pending = Signal()   # 画面变了、结果还没出来 → 卡片要立刻标成「识别中」
    settled = Signal()   # 这一轮读完了但没有新结果（指纹重复）→ 撤掉「识别中」
    absent = Signal(str)  # 连续读不出来 → 面板不在了，清掉旧数据
    # 门控判定翻转：True=不在背包-遗器页（浮层整个藏起来），False=回到页面。
    # 和 absent 分开：absent 还包括「在页面上但连续读不出来」，那种要显示提示，
    # 藏掉窗口只会让玩家以为程序挂了。
    page_hidden = Signal(bool)

    def __init__(self, monitor: Monitor, interval: float = 0.3,
                 slow_interval: float = 0.6, verbose: bool = False) -> None:
        super().__init__()
        self.monitor = monitor
        self.interval = interval
        # 面板不在（或画面在乱动）时降频：这时每轮 OCR 都是白跑。
        self.slow_interval = slow_interval
        self.verbose = verbose
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._force = threading.Event()
        self._paused = threading.Event()
        self._was_present: bool | None = None
        self._was_gated: bool | None = None  # 上一轮的门控判定，翻转才发 page_hidden

    def run(self) -> None:  # noqa: D102
        self.monitor.on_pending = self.pending.emit
        self.monitor.on_settled = self.settled.emit
        while not self._stop.is_set():
            if self._paused.is_set():
                self._wake.wait(0.3)
                self._wake.clear()
                continue
            force = self._force.is_set()
            self._force.clear()
            try:
                got = self.monitor.poll(force=force)
            except Exception as exc:  # noqa: BLE001 单帧失败不该终止整个监听
                self.monitor.abort_round(f"识别异常：{exc}")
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
            elif self.monitor.present is False:
                # 只在「在 → 不在」这一下上报一次。门控判「不在」后每轮都会
                # present=False，跟着每轮 emit 的话，站在地图里日志每 0.6 秒
                # 刷一行「[面板不在]」，把真正的换件记录冲没了。
                if self._was_present is not False:
                    if self.verbose:
                        print(f"  [面板不在] {self.monitor.last_note or '未检测到遗器面板'}",
                              flush=True)
                    self.absent.emit(self.monitor.last_note or "未检测到遗器面板")
                self.monitor.last_note = ""
            elif self.monitor.last_note:
                if self.verbose:
                    print(f"  [未读全] {self.monitor.last_note}", flush=True)
                self.status.emit(self.monitor.last_note)
                self.monitor.last_note = ""
            self._was_present = self.monitor.present
            self._emit_page_state()
            wait = self.interval if self.monitor.present is not False else self.slow_interval
            self._wake.wait(wait)
            self._wake.clear()

    def _emit_page_state(self) -> None:
        """门控判定翻转时发一次 page_hidden；状态没变就什么都不发。

        抽成方法不只是为了好看：run() 是个线程循环，不好直接测，
        测试里单轮调用这个方法就能验证「只在翻转那下发」的约定。
        """
        gated = bool(self.monitor.gate_blocked)
        if gated != self._was_gated:
            self._was_gated = gated
            self.page_hidden.emit(gated)

    def force_read(self) -> None:
        """F8：跳过帧差判断，立刻读一次（去抖与复核照旧）。"""
        self._force.set()
        self._wake.set()
        if self.verbose:
            print("  [F8] 手动重读", flush=True)

    def pause(self) -> None:
        self._paused.set()
        self._wake.set()

    def resume(self) -> None:
        self._paused.clear()
        self._wake.set()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        self.wait(4000)


# ---------------------------------------------------------------- 热键

WM_HOTKEY = 0x0312
MOD_NOREPEAT = 0x4000


class _HotKeyFilter(QAbstractNativeEventFilter):
    """WM_HOTKEY 由 Windows 投递到窗口消息队列，这里把它翻译成信号。"""

    def __init__(self, sink) -> None:
        super().__init__()
        self._sink = sink

    def nativeEventFilter(self, _event_type, message):  # noqa: N802 Qt 命名
        try:
            msg = wintypes.MSG.from_address(int(message))
        except (TypeError, ValueError):  # 不是 Win32 消息，交回 Qt
            return False, 0
        if msg.message == WM_HOTKEY:
            self._sink(int(msg.wParam))
            return True, 0
        return False, 0


class HotKeys(QObject):
    """F8 强制重读 / F9 显示隐藏。

    用 RegisterHotKey 而不是 GetAsyncKeyState 轮询：后者读的是**调用线程**的
    键盘状态，而浮层窗口从不抢焦点（WA_ShowWithoutActivating + 鼠标穿透），
    实测永远读不到按键——写出来好看、实际按了没反应。

    RegisterHotKey 是系统级注册，游戏在前台也一样收得到，而且不用每 30ms 醒一次。
    代价是 F8/F9 被别的程序占了就会注册失败，失败时如实报出来。
    """

    force = Signal()
    toggle = Signal()

    VK = {"force": 0x77, "toggle": 0x78}  # F8 / F9
    IDS = {1: "force", 2: "toggle"}

    def __init__(self, hwnd: int, parent=None):
        super().__init__(parent)
        self.hwnd = hwnd
        self.registered: set[int] = set()
        self._filter = _HotKeyFilter(self.handle)
        app = QApplication.instance()
        if app is not None:
            app.installNativeEventFilter(self._filter)
        for ident, name in self.IDS.items():
            if _user32.RegisterHotKey(wintypes.HWND(hwnd), ident,
                                      MOD_NOREPEAT, self.VK[name]):
                self.registered.add(ident)
        self._failed = [name for ident, name in self.IDS.items()
                        if ident not in self.registered]

    @property
    def failed(self) -> list[str]:
        """注册失败的键。被测/被占时如实告知，别让用户以为按了没反应是 bug。"""
        return list(self._failed)

    def handle(self, ident: int) -> None:
        name = self.IDS.get(ident)
        if name == "force":
            self.force.emit()
        elif name == "toggle":
            self.toggle.emit()

    def stop(self) -> None:
        app = QApplication.instance()
        if app is not None:
            app.removeNativeEventFilter(self._filter)
        for ident in self.registered:
            _user32.UnregisterHotKey(wintypes.HWND(self.hwnd), ident)
        self.registered.clear()


# ---------------------------------------------------------------- 浮层


class Overlay(QWidget):
    # 用户拖着卡片换了位置（逻辑像素下的窗口内相对比例），由 run() 落盘
    anchor_changed = Signal(float, float)

    def __init__(self, card: ReportCard, win: WindowInfo, click_through: bool = True,
                 visible: bool = True, anchor: tuple[float, float] | None = None):
        super().__init__()
        self.win = win
        self._click_through = click_through
        self._drag_from: QPoint | None = None
        # 用户按 F9 主动藏起来了：这时候 _track 不能因为「游戏在前台」又把它弹出来
        self._user_hidden = False
        # 门控判定不在背包-遗器页：整块浮层藏起来，而不是挂着一块
        # 「不在背包/遗器页」的空卡片占着屏幕。启动时先按 False 走——
        # 优化地显示，等第一轮门控判定（约 1s）不在页面再藏，避免「启动了但
        # 什么都没有」被当成程序没跑起来。
        self._page_hidden = False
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
        if click_through:
            self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            set_click_through(hwnd, True)
        # 顺序很要紧：必须最后设亲和性。上面的 set_click_through 改的是
        # WS_EX_LAYERED，会让 DWM 重建合成表面并把已设的亲和性清掉。
        exclude_from_capture(hwnd)
        self.capture_excluded = capture_excluded(hwnd)

        # 每 200ms 检查游戏窗口位置：只是一种极轻的 GetWindowRect，
        # 比 SetWinEventHook 简单可靠，空闲开销可忽略。
        self._follow = QTimer(self)
        self._follow.timeout.connect(self._track)
        self._follow.start(200)

    # --- 自身捕获 ---

    @property
    def click_through(self) -> bool:
        return self._click_through

    def showEvent(self, event) -> None:  # noqa: N802 Qt 命名
        """每次显示后再补一次亲和性。

        hide()/show() 不重建 HWND，但外部的窗口样式变更（游戏切全屏、DWM 切换
        合成模式）会顺手把亲和性清掉；补设一次的成本是一次 user32 调用。
        """
        super().showEvent(event)
        hwnd = int(self.winId())
        exclude_from_capture(hwnd)
        self.capture_excluded = capture_excluded(hwnd)

    def screen_rect(self) -> tuple[int, int, int, int]:
        """自己当前的屏幕物理像素矩形（left, top, width, height）。

        用 Win32 读而不是 geometry()：geometry 是 Qt 逻辑坐标，高 DPI 下和
        截图拿到物理像素对不上，掩膜会错位。
        """
        return window_rect(WindowInfo(int(self.winId()), "", 0, 0, 0, 0))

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
        # window_rect 返回的是**物理像素**（Win32），而 move()/resize() 吃的是
        # Qt 逻辑像素。系统缩放 125% 时两者差 1.24 倍，直接把物理值喂给 move()
        # 会让卡片整体往右下飘 24%，于是「锚在描述区」实际落在副词条上。
        dpr = self.devicePixelRatioF() or 1.0
        left, top = left / dpr, top / dpr
        width, height = width / dpr, height / dpr
        ax, ay = self.anchor
        # 锚点按「卡片左上角」解释，再夹住四边：窗口越小越可能顶出去，
        # 夹一下总比露出一半在屏幕外好。
        x = left + int(ax * width)
        y = top + int(ay * height)
        x = min(x, left + width - self.width() - 8)
        x = max(x, left + 8)
        y = min(y, top + height - self.height() - 8)
        y = max(y, top + 8)
        self.move(int(x), int(y))

    def set_click_through(self, on: bool) -> None:
        """切换鼠标穿透。关掉之后卡片才能被点住拖动。

        顺序和启动时一样有讲究：改 WS_EX_TRANSPARENT 会重建合成表面，把窗口的
        截图亲和性一起清掉，所以每次切换后必须补设一次亲和性——否则下一次截图
        就会把卡片上的字读成游戏面板。
        """
        self._click_through = on
        hwnd = int(self.winId())
        self.setAttribute(Qt.WA_TransparentForMouseEvents, on)
        set_click_through(hwnd, on)
        exclude_from_capture(hwnd)
        self.capture_excluded = capture_excluded(hwnd)

    def set_anchor(self, anchor: tuple[float, float]) -> None:
        self.anchor = anchor
        self._apply_position()

    def toggle_visible(self) -> bool:
        """F9：临时收起/放出浮层。返回当前是否可见。"""
        return self.set_visible_user(self._user_hidden)

    def set_visible_user(self, visible: bool) -> bool:
        """按「用户想要的状态」设可见性，而不是取反。

        托盘菜单勾的是「显示浮层」，传过来的是目标状态；如果内部再取反一次，
        菜单的勾选状态和窗口实际状态会各说各话，点两下就错位了。
        """
        self._user_hidden = not visible
        if not visible:
            self.hide()
        elif is_foreground(self.win) and not self._page_hidden:
            # 游戏不在前台 / 不在遗器页时先不弹：等 _track 发现条件满足再显示
            self.show()
        return visible

    def set_page_hidden(self, hidden: bool) -> None:
        """门控说不在背包-遗器页 → 整块浮层收起来；回到页面再放出来。

        以前不在页面时只把卡片内容换成一行「不在背包/遗器页」，结果站在地图、
        光锥页、角色详情页时屏幕上一直挂着一块空卡片——比没有浮层更碍事。
        """
        if hidden == self._page_hidden:
            return
        self._page_hidden = hidden
        if self._user_hidden:
            return  # 用户自己藏了，别抢着弹出来
        if hidden:
            if self.isVisible():
                self.hide()
        elif is_foreground(self.win) and not self.isVisible():
            self.show()

    def _track(self) -> None:
        if self._user_hidden:
            return
        want = is_foreground(self.win) and not self._page_hidden
        if want and not self.isVisible():
            self.show()
        elif not want and self.isVisible():
            self.hide()
        if not want:
            return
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
        if self._drag_from is None:
            return
        self._drag_from = None
        # 记下新位置：换算成「窗口内相对比例」，换分辨率/窗口大小都还落在同一块
        # 区域上；存绝对像素的话换个分辨率就飞到屏幕外了。
        left, top, width, height = window_rect(self.win)
        dpr = self.devicePixelRatioF() or 1.0
        left, top, width, height = left / dpr, top / dpr, width / dpr, height / dpr
        if width <= 0 or height <= 0:
            return
        ax = min(1.0, max(0.0, (self.x() - left) / width))
        ay = min(1.0, max(0.0, (self.y() - top) / height))
        self.anchor = (ax, ay)
        self.anchor_changed.emit(ax, ay)



# ---------------------------------------------------------------- 入口


def run(data_dir: Path, top_n: int | None = None, interval: float = 0.3,
        click_through: bool | None = None, duration: float = 0.0,
        verbose: bool = False, debug_dir: Path | None = None,
        anchor: tuple[float, float] | None = None,
        tray: bool = True) -> int:
    """启动浮层。返回退出码。

    `top_n` / `click_through` / `anchor` 传 None 表示「听设置文件的」：命令行显式
    给了值就以命令行为准，没给就沿用上次在托盘菜单里调好的，免得每次启动都要重设。
    """
    from .cli import load_chars
    from .game_data import load_game_data
    from .locate import load_layout
    from .settings import load_settings, save_settings, settings_path
    from .tray import Tray

    data = load_game_data(data_dir)
    chars = load_chars(data_dir)
    layout = load_layout(data_dir)

    first_run = not settings_path(data_dir).exists()
    settings = load_settings(data_dir)
    top_n = settings.top_n if top_n is None else top_n
    click_through = settings.click_through if click_through is None else click_through
    page_gate = settings.page_gate
    if anchor is None:
        anchor = settings.anchor

    try:
        win = find_game_window()
    except Exception as exc:  # noqa: BLE001
        print(f"找不到游戏窗口：{exc}")
        return 1

    app = QApplication.instance() or QApplication([])
    # 浮层是唯一窗口，而它会在切出游戏时自动隐藏；不关掉这个开关，Qt 有可能在
    # 「最后一个窗口不可见」时顺手把整个进程结束掉——后台常驻的东西不能这样死。
    app.setQuitOnLastWindowClosed(False)

    card = ReportCard()
    card.set_data(data)
    card.show_status("打开遗器详情，自动显示评分")

    overlay = Overlay(card, win, click_through=click_through, anchor=anchor or layout.card)
    # 亲和性没设上就只能退回涂黑：卡片会被自己的 OCR 读成游戏面板，
    # 症状是「部位 2 没有主词条 CriticalChanceBase」这类莫名其妙的校验失败。
    mask = None if overlay.capture_excluded else overlay.screen_rect
    monitor = Monitor(data, chars.values(), win, layout=layout, top_n=top_n,
                      debug_dir=debug_dir, mask_rect=mask, page_gate=page_gate,
                      gate_template=data_dir / "gate_tab.png")
    worker = MonitorWorker(monitor, interval=interval, verbose=verbose)
    worker.report.connect(card.show_report)
    worker.status.connect(card.show_status)
    worker.pending.connect(lambda: card.set_pending(True))
    worker.settled.connect(lambda: card.set_pending(False))
    worker.absent.connect(card.show_absent)
    worker.page_hidden.connect(overlay.set_page_hidden)
    worker.start()

    keys = HotKeys(int(overlay.winId()))
    keys.force.connect(worker.force_read)
    if keys.failed:
        print(f"热键注册失败：{', '.join(keys.failed)}（可能被其他程序占用）", flush=True)

    # --- 托盘 ---

    tray_icon: Tray | None = None
    if tray:
        tray_icon = Tray(top_n=top_n, click_through=click_through)
        if not tray_icon.show():
            print("系统托盘不可用，跳过小图标（其他功能照常）", flush=True)
            tray_icon = None
        elif first_run:
            # 第一次运行必弹：Win11 默认把新图标塞进 `^` 溢出区，不提示的话
            # 任务栏上看起来「什么都没发生」。顺手写一份默认设置，让气泡只
            # 出现这一次，用户也能在 data/settings.json 里看到可调项。
            save_settings(data_dir, settings)
            tray_icon.notify(
                "已缩到任务栏托盘",
                "左键显示/隐藏浮层，右键进设置。\n若只在 ^ 里看到图标，"
                "把它拖到任务栏上就能常驻。",
            )

    def remember() -> None:
        settings.top_n = monitor.top_n
        settings.click_through = overlay.click_through
        settings.page_gate = monitor.page_gate
        save_settings(data_dir, settings)

    def apply_visible(visible: bool) -> None:
        # 藏起来时顺手停掉识别：看不见的东西没必要每 0.3 秒抓一次屏
        if visible:
            worker.resume()
            print("浮层已显示", flush=True)
        else:
            worker.pause()
            print("浮层已隐藏（F9 或托盘菜单恢复）", flush=True)
        if tray_icon is not None:
            tray_icon.set_visible(visible)

    def toggle_overlay() -> None:
        apply_visible(overlay.toggle_visible())

    def set_top_n(n: int) -> None:
        monitor.top_n = n
        remember()
        if tray_icon is not None:
            tray_icon.set_top_n(n)
        print(f"显示条数改为 {n}", flush=True)
        worker.force_read()  # 立刻按新条数重算一遍，别让人等下一次翻页

    def set_click_through(on: bool) -> None:
        overlay.set_click_through(on)
        remember()
        if tray_icon is not None:
            tray_icon.set_click_through(on)
        print(f"鼠标穿透：{'开' if on else '关（可以拖动卡片了）'}", flush=True)

    def save_anchor(ax: float, ay: float) -> None:
        settings.anchor = (ax, ay)
        save_settings(data_dir, settings)
        print(f"卡片位置已记住：{ax:.3f},{ay:.3f}", flush=True)

    def reset_anchor() -> None:
        overlay.set_anchor(layout.card)
        settings.anchor = None
        save_settings(data_dir, settings)
        print(f"卡片位置恢复默认：{layout.card[0]:.3f},{layout.card[1]:.3f}", flush=True)

    def open_captures() -> None:
        from PySide6.QtCore import QUrl  # noqa: PLC0415
        from PySide6.QtGui import QDesktopServices  # noqa: PLC0415

        from .cli import CAPTURE_DIR  # noqa: PLC0415

        try:
            CAPTURE_DIR.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(CAPTURE_DIR)))

    def show_status(text: str) -> None:
        """状态也同步到托盘：不展开菜单、不看游戏画面也能知道它在干什么。"""
        if tray_icon is not None:
            tray_icon.set_status(text)

    keys.toggle.connect(toggle_overlay)
    overlay.anchor_changed.connect(save_anchor)
    worker.status.connect(show_status)
    worker.absent.connect(show_status)

    def set_page_gate(on: bool) -> None:
        monitor.page_gate = on
        # 关掉门控后当前那帧可能是别的页面，清掉签名让它重新判一次。
        monitor.reset()
        remember()
        if tray_icon is not None:
            tray_icon.set_page_gate(on)

    if tray_icon is not None:
        tray_icon.toggle.connect(toggle_overlay)
        tray_icon.force.connect(worker.force_read)
        tray_icon.top_n_changed.connect(set_top_n)
        tray_icon.click_through_changed.connect(set_click_through)
        tray_icon.page_gate_changed.connect(set_page_gate)
        tray_icon.reset_anchor.connect(reset_anchor)
        tray_icon.open_captures.connect(open_captures)
        tray_icon.quit.connect(app.quit)
        tray_icon.set_status("待机：打开游戏里的遗器详情")

        def report_status(report) -> None:
            top = report.top[0] if report.top else None
            name = report.panel.set_name or report.slot_name
            tray_icon.set_status(
                f"{name} · {top.name} {top.total * 100:.1f}%" if top else name
            )

        worker.report.connect(report_status)

    if duration > 0:
        QTimer.singleShot(int(duration * 1000), app.quit)

    ax, ay = overlay.anchor
    print(f"浮层已启动（{'鼠标穿透' if click_through else '可拖拽'}），"
          f"锚点 {ax:.3f},{ay:.3f}（窗口内相对位置，卡片左上角）。", flush=True)
    hint = " · 托盘图标右键进设置" if tray_icon is not None else ""
    print(f"F8 立即重读 · F9 显示/隐藏浮层{hint}", flush=True)
    if overlay.capture_excluded:
        print("自身捕获排除：生效（浮层不会出现在截图里）", flush=True)
    else:
        # 半透明窗口 = WS_EX_LAYERED，而 SetWindowDisplayAffinity 对分层窗口
        # 直接返回 FALSE（不是权限问题，是 API 限制），所以只能退回涂黑。
        print("自身捕获排除：分层窗口不支持隐身，已改为截图上涂黑卡片区域", flush=True)
    print("Ctrl+C 结束。" if duration == 0 else f"{duration:.0f} 秒后自动结束。", flush=True)
    try:
        app.exec()
    finally:
        keys.stop()
        worker.stop()
        if tray_icon is not None:
            tray_icon.hide()
        overlay.close()
    return 0
