"""系统托盘图标 + 右键设置菜单。

为什么必须有：
    浮层是 `Qt.Tool` 窗口，藏起来后**没有任何可见入口**——用户按 F9 收起、或者切出
    游戏让浮层自动隐藏，看起来就像「程序根本没在跑」，只能去任务管理器结束进程。
    托盘图标是这个程序唯一常驻的入口：左键显示/隐藏，右键进设置。

图标为什么是画出来的而不是一个 .ico：
    16px 的图标要能认出来，靠的是「形状 + 两三个色块」，而不是细节。用 QPainter
    按边长比例画，16/24/32/48px 都能各自对齐到整数像素，比缩放一张位图干净；
    而且换配色只改一行常量，不用重新导出资源。

    造型取卡片本身：深色圆角卡片 + 琥珀色描边（和浮层的琥珀主色一致）+ 三条词条
    色带（暴击橙 / 速度青 / 生命绿）。缩到 16px 时它就是「一张有三行字的深色牌」，
    和窗口里的卡片是同一个东西。
"""

from __future__ import annotations

from PySide6.QtCore import QObject, QRectF, Qt, Signal
from PySide6.QtGui import (QAction, QActionGroup, QColor, QIcon, QPainter, QPen,
                           QPixmap)
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from .settings import TOP_N_CHOICES

# 和 theme.py 同一套色：琥珀是浮层的主色（分数、标题），词条按大类分色。
INK = "#0C0E14"
AMBER = "#FBBF24"
BAR_COLORS = ("#FB923C", "#22D3EE", "#4ADE80")  # 暴击率 / 速度 / 生命
IDLE = "#667084"  # 隐藏或未在识别时的灰蓝，区别于正常状态的琥珀

ICON_SIZES = (16, 20, 24, 32, 48)


def draw_icon(active: bool = True, size: int = 64) -> QPixmap:
    """画一枚图标。`active=False` 时描边与色带一起转灰，表示浮层当前是收起的。

    小尺寸（≤24px）单独走一套**整数像素**布局：托盘在 100% 缩放下就是 16px，
    按比例算出来的 1.6px 条高、1.2px 间距全落在半像素上，抗锯齿一糊三条就粘成
    一块色斑。整数化之后 16px 是「1px 边 + 三条 2px 带 + 1px 缝」，每个像素都站得住。
    """
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    # 小尺寸关掉抗锯齿：1px 的琥珀描边一旦半像素落在两列上就会被稀释成暗褐色，
    # 看着像「没画完」。整数几何 + 不抗锯齿 = 边框实心、色带边界干脆。
    small = size <= 20
    p.setRenderHint(QPainter.Antialiasing, not small)

    s = float(size)
    if small:
        margin = 1
        stroke = 1
        radius = 2.0
        bar_h = 2 if size <= 16 else 3
        gap = 1 if size <= 16 else 2
        left = margin + stroke + 1
        right = size - margin - stroke - 1
        span = right - left
        top = (size - (bar_h * 3 + gap * 2)) // 2
    else:
        margin = s * 0.07
        stroke = s * 0.062
        radius = s * 0.17
        bar_h = max(1.0, s * 0.10)
        gap = max(1.0, s * 0.075)
        left = margin + stroke * 1.6
        right = s - margin - stroke * 1.6
        span = right - left
        top = (s - (bar_h * 3 + gap * 2)) / 2.0

    edge = QColor(AMBER if active else IDLE)
    p.setPen(QPen(edge, stroke))
    p.setBrush(QColor(INK))
    p.drawRoundedRect(
        QRectF(margin, margin, s - 2 * margin, s - 2 * margin), radius, radius
    )

    # 三条词条色带，宽度递减——像卡片的「名称 + 数值」两段，也在小尺寸下
    # 比等长的三条更容易看出是「有内容的卡」而不是三条横杠。
    widths = (1.0, 0.66, 0.44)
    for i, color in enumerate(BAR_COLORS):
        c = QColor(color)
        if not active:
            c.setAlpha(110)
        p.setPen(Qt.NoPen)
        p.setBrush(c)
        w = span * widths[i]
        rect = QRectF(left, top + i * (bar_h + gap), max(2, round(w)) if small else w, bar_h)
        if small:
            # 2px 高的圆角在视觉上等于方角，直接画矩形更干净
            p.drawRect(rect)
        else:
            p.drawRoundedRect(rect, bar_h / 2.0, bar_h / 2.0)
    p.end()
    return pm


def make_icon(active: bool = True) -> QIcon:
    icon = QIcon()
    for size in ICON_SIZES:
        icon.addPixmap(draw_icon(active, size))
    return icon


class Tray(QObject):
    """托盘图标与右键菜单。

    只发信号、不改状态：菜单点「显示条数 8」时，真正的改动是 `run()` 里改
    monitor.top_n 并落盘，这里只负责把用户意图喊出来。这样菜单逻辑可以脱离
    Monitor 单独测。
    """

    toggle = Signal()                 # 显示/隐藏浮层
    force = Signal()                  # 立即重读（等同 F8）
    top_n_changed = Signal(int)       # 显示几条角色
    click_through_changed = Signal(bool)
    page_gate_changed = Signal(bool)
    open_captures = Signal()
    reset_anchor = Signal()
    quit = Signal()

    def __init__(self, *, top_n: int = 5, click_through: bool = True,
                 page_gate: bool = True,
                 active: bool = True, parent=None) -> None:
        super().__init__(parent)
        self._icon_active = active

        self.item = QSystemTrayIcon(make_icon(active), self)
        self.item.setToolTip("星铁遗器评分 · F8 重读 / F9 显示隐藏")

        self.menu = QMenu()
        # 标签写成「显示浮层」而不是「隐藏浮层」：勾选框的语义是「这条开着」，
        # 如果标签是「隐藏」还打上勾，读起来就成了「隐藏功能已开启」，正好读反。
        self.act_toggle = QAction("显示浮层", self.menu)
        self.act_toggle.setCheckable(True)
        self.act_toggle.setChecked(True)
        # triggered 带着 checked 布尔值，而这里的信号不带参数，所以显式吞掉它
        self.act_toggle.triggered.connect(lambda _checked=False: self.toggle.emit())

        self.act_force = QAction("立即重读 (F8)", self.menu)
        self.act_force.triggered.connect(self.force.emit)

        # 「显示条数」用互斥组：多选毫无意义，而 QActionGroup 保证同一时刻
        # 只有一个带勾，用户点完立刻能看到自己的选择。
        self.menu_top = QMenu("显示条数", self.menu)
        group = QActionGroup(self.menu)
        group.setExclusive(True)
        self.act_top: dict[int, QAction] = {}
        for n in TOP_N_CHOICES:
            a = QAction(f"{n} 条", self.menu_top)
            a.setCheckable(True)
            a.setChecked(n == top_n)
            a.triggered.connect(lambda _checked=False, v=n: self.top_n_changed.emit(v))
            group.addAction(a)
            self.menu_top.addAction(a)
            self.act_top[n] = a

        self.act_click_through = QAction("鼠标穿透（不挡拖拽视角）", self.menu)
        self.act_click_through.setCheckable(True)
        self.act_click_through.setChecked(click_through)
        self.act_click_through.triggered.connect(
            # 勾选态就是目标态，直接把它转发出去（triggered 的 checked 可能不传，
            # 所以要给默认值，否则 PySide6 会因为「少一个参数」直接吞掉这次点击）
            lambda checked=False: self.click_through_changed.emit(bool(checked))
        )

        # 门控是双刃剑：判「不在」就一次都不识别，误判时用户必须能关掉它。
        self.act_page_gate = QAction("只在背包-遗器页识别", self.menu)
        self.act_page_gate.setCheckable(True)
        self.act_page_gate.setChecked(page_gate)
        self.act_page_gate.triggered.connect(
            lambda checked=False: self.page_gate_changed.emit(bool(checked))
        )

        self.act_reset_anchor = QAction("位置恢复默认", self.menu)
        self.act_reset_anchor.triggered.connect(self.reset_anchor.emit)

        self.act_open = QAction("打开截图目录", self.menu)
        self.act_open.triggered.connect(self.open_captures.emit)

        self.act_status = QAction("待机：打开游戏里的遗器详情", self.menu)
        self.act_status.setEnabled(False)  # 只用来显示状态，不可点

        self.act_quit = QAction("退出", self.menu)
        self.act_quit.triggered.connect(self.quit.emit)

        self.menu.addAction(self.act_toggle)
        self.menu.addAction(self.act_force)
        self.menu.addSeparator()
        self.menu.addMenu(self.menu_top)
        self.menu.addAction(self.act_click_through)
        self.menu.addAction(self.act_page_gate)
        self.menu.addAction(self.act_reset_anchor)
        self.menu.addSeparator()
        self.menu.addAction(self.act_status)
        self.menu.addAction(self.act_open)
        self.menu.addSeparator()
        self.menu.addAction(self.act_quit)

        self.item.setContextMenu(self.menu)
        self.item.activated.connect(self._on_activated)

    # --- 状态回写（由 run() 调用，保证菜单与实际状态一致） ---

    def _on_activated(self, reason) -> None:
        # Windows 上左键单击就是 Trigger；双击会先来一次 DoubleClick。
        # 只认 Trigger：双击时连发两次 toggle 会「藏了又显示」，看着像没反应。
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.toggle.emit()

    def set_visible(self, visible: bool) -> None:
        self.act_toggle.blockSignals(True)
        self.act_toggle.setChecked(visible)
        self.act_toggle.blockSignals(False)
        self.set_active(visible)

    def set_active(self, active: bool) -> None:
        """图标明暗：藏起来时转灰，一眼能看出「程序还在，只是收着」。"""
        if active == self._icon_active:
            return
        self._icon_active = active
        self.item.setIcon(make_icon(active))

    def set_top_n(self, n: int) -> None:
        action = self.act_top.get(n)
        if action is not None:
            action.setChecked(True)

    def set_click_through(self, on: bool) -> None:
        self.act_click_through.blockSignals(True)
        self.act_click_through.setChecked(on)
        self.act_click_through.blockSignals(False)

    def set_page_gate(self, on: bool) -> None:
        self.act_page_gate.blockSignals(True)
        self.act_page_gate.setChecked(on)
        self.act_page_gate.blockSignals(False)

    def set_status(self, text: str) -> None:
        self.act_status.setText(text)
        # 提示气泡跟着状态走：不用展开菜单也能知道刚才读到了什么。
        self.item.setToolTip(f"{text}\nF8 重读 · F9 显示/隐藏 · 右键设置")

    def show(self) -> bool:
        """挂上任务栏。系统没有托盘区时返回 False，交给调用方决定要不要提示。"""
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return False
        self.item.show()
        return True

    def notify(self, title: str, text: str, ms: int = 5000) -> None:
        """冒一次气泡。只用来做「第一次运行、图标藏进 ^ 里」这种一次性说明。

        不弹气泡的话用户根本不知道程序在哪：Windows 11 会把新图标默认收进
        溢出区（`^`），任务栏上什么都不显示，看起来就像没启动。
        """
        if not QSystemTrayIcon.supportsMessages():
            return
        self.item.showMessage(title, text, make_icon(True), ms)

    def hide(self) -> None:
        self.item.hide()


def tray_available() -> bool:
    return bool(QApplication.instance() and QSystemTrayIcon.isSystemTrayAvailable())
