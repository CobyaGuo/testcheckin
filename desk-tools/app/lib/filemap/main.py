# -*- coding: utf-8 -*-
"""FileMap 主窗口：双栏文件管理器（FreeCommander 风格）。

- 双栏 + 每栏多标签页；
- F2 重命名 / F3 查看 / F4 编辑 / F5 复制 / F6 移动 / F7 新建 / F8 删除 / F9 搜索；
- Delete 删除到回收站 / Shift+Delete 永久删除（二次强确认，不可恢复）；
- Ctrl+C / X / V 剪贴板复制、剪切、粘贴；F10 切换单双栏；Ctrl+. 切换隐藏文件；
- Ctrl+F 聚焦过滤框；Ctrl+Shift+B 收藏树；Alt+T 打标签；Ctrl+D/M 复制/移动；
- 底部命令行：输入 cd、常用命令（以 ! 前缀直接执行任意命令）。
纯本地：无网络、无鉴权、无远程能力。
"""
import json
import os
import shutil
import subprocess
import sys
import threading
import time

from PySide6.QtCore import (QAbstractAnimation, QEasingCurve, QFileSystemWatcher,
                            QMetaObject, QPoint, QPropertyAnimation, QRect, QSize,
                            Qt, QThreadPool, QTimer, Signal, Slot)
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QDialog, QFileDialog, QGraphicsOpacityEffect,
                               QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMainWindow,
                               QMenu, QMessageBox, QPushButton, QSplitter, QStatusBar,
                               QTabBar, QTabWidget, QToolBar, QVBoxLayout, QWidget)
from PySide6.QtGui import QColor, QCursor, QGuiApplication, QIcon, QPen
try:
    from ..common.targets import open_target
except ImportError:                       # lib.filemap 顶层导入路径
    from common.targets import open_target
try:
    from ..common.fields import read_json_file
except ImportError:                       # lib.filemap 顶层导入路径
    from common.fields import read_json_file
from . import icons
try:
    from ..winapp import rebind_taskbar_icon as _winapp_rebind_icon
    from ..winapp import set_window_hicon as _winapp_set_hicon
except ImportError:                       # lib.filemap 顶层导入路径
    from winapp import rebind_taskbar_icon as _winapp_rebind_icon
    from winapp import set_window_hicon as _winapp_set_hicon

from . import config
from . import shellnew
from . import tags
from .dialogs import (BatchRenameDialog, Md5Dialog, ExportDialog,
                      HealthCheckDialog, ImportSnapshotDialog)
from .operations import (OpQueue, OpRunner, _cleanup_empty_unzip_dir,
                         disk_capacity, delete_to_recycle_bin)
from .undo import (UndoManager, UndoEntry, COPY, MOVE, RENAME, DELETE, MKDIR, TOUCH,
                   restore_from_recycle_bin)
from .pane import (VIEW_DETAIL, VIEW_ICONS, FilePane, FileSystemTree,
                   drag_mime_data, paths_from_mime)
from .queuebar import FavoritesTree, QueueBar
from .theme import apply_theme
try:
    from ..common.qss import refresh_style
    from ..common.access import HelpDialog, clamp_font_scale, install_base_shortcuts
except ImportError:
    from common.qss import refresh_style
    from common.access import HelpDialog, clamp_font_scale, install_base_shortcuts
from .viewer import QuickViewerPanel, SearchDialog, ViewerDialog


def _system_clipboard_paths():
    """读取系统剪贴板里的本地文件路径（外部程序复制的文件）。

    只认 text/uri-list：纯文本路径不作为文件来源，避免把任意文字当文件粘贴。
    假窗口/无剪贴板环境返回空列表，保持既有垫片行为。
    """
    try:
        cb = QGuiApplication.clipboard()
        md = cb.mimeData() if cb is not None else None
        if md is None or not md.hasFormat("text/uri-list"):
            return []
        paths = [os.path.abspath(p) for p in paths_from_mime(md)]
        return [p for p in paths if os.path.exists(p)]
    except Exception:
        return []


def _paths_signature(paths):
    """路径集合指纹：忽略顺序与大小写，用于判断系统剪贴板是否被外部覆盖。"""
    return frozenset(os.path.normcase(os.path.abspath(p)) for p in (paths or []))


def _write_system_clipboard(paths):
    """把文件清单写进系统剪贴板（uri-list + 内部 MIME），供外部程序粘贴。"""
    try:
        cb = QGuiApplication.clipboard()
        if cb is None or not paths:
            return False
        cb.setMimeData(drag_mime_data(list(paths)))
        return True
    except Exception:
        return False


def _cfg_fingerprint(cfg):
    """配置指纹：判断 _commit_tags 是否真的需要落盘/重建。

    只做内存序列化，不碰磁盘；JSON 化失败时退化为 repr 快照，绝不因脏数据抛错。
    """
    cfg = cfg if isinstance(cfg, dict) else {}
    try:
        return json.dumps(cfg, sort_keys=True, ensure_ascii=False, default=repr)
    except (TypeError, ValueError):
        return repr(sorted((str(k), repr(v)) for k, v in cfg.items()))


def _path_change_cb(win):
    """取批量路径变更回调；兼容用 SimpleNamespace 伪造主窗口的回归脚本。"""
    cb = getattr(win, "_queue_path_change", None)
    if callable(cb):
        return cb
    cb = getattr(win, "_on_paths_moved", None)
    return cb if callable(cb) else (lambda *_args: None)


def _flush_pending_tags(win):
    """任务结束时统一提交 tags；老 fake 主窗口没有该入口就跳过。"""
    cb = getattr(win, "_commit_pending_tags", None)
    if callable(cb):
        cb()


def _push_undo_safe(win, entry):
    """记录撤销条目；兼容无撤销栈的假主窗口（回归垫片）。"""
    cb = getattr(win, "_push_undo", None)
    if callable(cb):
        cb(entry)


_ASSETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")


_APP_ICON = None


def make_app_icon():
    """进程内唯一的 QIcon（单例），纯代码绘制，无外部文件解码。

    历史多次出现「任务栏图标有时是 pythonw 默认图标」，根因是旧实现：
    1) 依赖外部 filemap.ico，冷启动时 Qt 图像插件可能尚未就绪，
       首帧解码失败后 Windows 任务栏就固化成默认图标，之后不再刷新；
    2) 图标在 main() 与 MainWindow.__init__ 各构造一次（两份独立
       QIcon），窗口级那份可能拿到空图标而覆盖应用级设置。
    改为与另两个入口一致的 QPixmap 代码绘制路径，并用单例保证
    app / window 用的是同一个 QIcon 对象。图标外观：文件夹 + 双栏分隔。
    """
    global _APP_ICON
    if _APP_ICON is not None and not _APP_ICON.isNull():
        return _APP_ICON
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QPainter, QPixmap, QBrush
    # 多尺寸：Windows 任务栏/Alt+Tab/资源管理器在不同 DPI 取不同尺寸，
    # 单一 128px 在慢机器或高 DPI 下缩放失败会显示默认图标。
    icon = QIcon()
    for sz in (16, 32, 48, 64, 128):
        s = sz / 128.0
        pm = QPixmap(sz, sz)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        # 文件夹后片（浅色）
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(QColor("#3b82f6")))
        p.drawRoundedRect(QRectF(12 * s, 26 * s, 104 * s, 82 * s), 12 * s, 12 * s)
        p.setBrush(QBrush(QColor("#60a5fa")))
        p.drawRoundedRect(QRectF(12 * s, 20 * s, 56 * s, 26 * s), 10 * s, 10 * s)
        # 文件夹主体
        p.setBrush(QBrush(QColor("#1d4ed8")))
        p.drawRoundedRect(QRectF(8 * s, 40 * s, 112 * s, 72 * s), 12 * s, 12 * s)
        # 双栏分隔：竖线 + 两条内容线，呼应双栏文件管理器
        p.setPen(QPen(QColor("#dbeafe"), 4 * s, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(64 * s, 60 * s, 64 * s, 100 * s)
        p.setPen(QPen(QColor("#93c5fd"), 5 * s, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(22 * s, 62 * s, 50 * s, 62 * s)
        p.drawLine(22 * s, 80 * s, 50 * s, 80 * s)
        p.drawLine(78 * s, 62 * s, 106 * s, 62 * s)
        p.drawLine(78 * s, 80 * s, 106 * s, 80 * s)
        p.end()
        icon.addPixmap(pm)
    _APP_ICON = icon
    return _APP_ICON


TAB_COLORS = [("", "默认"), ("#3b82f6", "蓝"), ("#34d399", "绿"), ("#f59e0b", "橙"),
              ("#f87171", "红"), ("#a78bfa", "紫"), ("#22d3ee", "青")]


def _color_icon(color):
    from PySide6.QtGui import QPixmap
    pm = QPixmap(12, 12)
    pm.fill(QColor(color))
    return QIcon(pm)


class ColoredTabBar(QTabBar):
    """自绘标签条：彩色胶囊 + 精致关闭按钮（不再使用 Qt 原生 ×）。

    Qt 原生 close-button 的尺寸/位置在小号标签上不可控，着色标签的自绘
    还会把它盖住。这里统一绘制：× 只在选中/悬停时显示，16px 命中区、
    6px 内边距、悬停圆形底，明暗主题各用一套色板；颜色仍以面板对象为键，
    拖动换位后不错位。
    """

    CLOSE_SLOT = 22      # 右侧为关闭按钮预留的宽度
    CLOSE_SIZE = 16      # 命中 / 悬停区域
    CROSS_HALF = 3       # × 两条线各自的半长
    MAX_ROWS = 3         # 标签最多三行
    MIN_TAB_H = 20       # 关闭按钮 16px + 上下留白，保证命中区完整落在标签内
    MIN_TAB_W = 48       # 面板最小宽度口径，仍能放下关闭按钮
    TAB_W = 120          # 目标标签宽度；行内按可用宽等比例微调，右侧不留空
    CORNER_W = 28        # 左右角落按钮宽度，越窄标签区越接近整栏宽

    addTabRequested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.bg = {}             # pane -> QColor
        self._hover_idx = -1
        self._close_hover = False
        self.setTabsClosable(False)   # 关闭按钮完全自绘
        self.setMouseTracking(True)
        self.setUsesScrollButtons(False)  # 多行布局自行容纳，不靠滚动按钮
        self.setToolTip("双击标签栏新建标签")

    def _available_width(self):
        """QTabWidget 给标签栏的实际宽度：整栏宽减左右角落按钮。

        QTabWidget 不会自动把 tabBar 拉到整栏宽，角落按钮还默认各占 80px，
        所以既要缩小按钮，也要让 sizeHint 主动报告可用宽度。这里与
        sizeHint 用同一个口径，避免布局与绘制互相挤压。
        """
        parent = self.parentWidget()
        if isinstance(parent, QTabWidget):
            used = 0
            for corner in (Qt.TopLeftCorner, Qt.TopRightCorner):
                w = parent.cornerWidget(corner)
                if w is not None:
                    used += w.width() or w.sizeHint().width()
            return max(self.MIN_TAB_W, parent.width() - used)
        return max(self.MIN_TAB_W, self.width())

    @staticmethod
    def _ev_pos(ev):
        """Qt6 的 position() 是 QPointF，命中需要整数 QPoint。"""
        pos = ev.position() if hasattr(ev, "position") else ev.pos()
        return QPoint(int(pos.x()), int(pos.y()))

    def tabSizeHint(self, index):
        hint = super().tabSizeHint(index)
        # 目标宽度；实际固定宽度由 _cell_width 按「向上取整的每行数」算，
        # 比目标略小，保证起新行前上一行刚好排满。
        hint.setWidth(self.TAB_W)
        hint.setHeight(max(hint.height(), self.MIN_TAB_H))
        return hint

    # ---- 多行布局 ----------------------------------------------------------
    def _row_counts(self, rows=None):
        """前几行放满同一数量，余数放末行，配合 divmod 命中。"""
        n = self.count()
        if n <= 0:
            return []
        per_row, actual_rows = self._layout()
        if rows is not None:
            actual_rows = rows
        if actual_rows <= 0:
            return []
        return [per_row] * (actual_rows - 1) + [n - per_row * (actual_rows - 1)]

    def _cell_width(self, row=0):
        """所有行统一的固定宽度：整栏宽除以「向上取整的每行数」。"""
        per_row, _rows = self._layout()
        return self._available_width() / max(1, per_row)

    def _layout(self):
        """返回 (每行标签数, 行数)：固定宽度，起新行前上一行排满。

        每行数量按 TAB_W 向上取整：若按目标宽度放满后还剩半格，也把标签
        略缩小一格放到同一行，而不是把下一个标签挤到第二行留下空白。
        行数最多三行，超出时再按三行均分并同步缩小固定宽度。
        """
        n = self.count()
        if n <= 0:
            return 1, 1
        avail = max(1, self._available_width())
        per_row = max(1, (avail + self.TAB_W - 1) // self.TAB_W)
        rows = (n + per_row - 1) // per_row
        if rows > self.MAX_ROWS:
            per_row = (n + self.MAX_ROWS - 1) // self.MAX_ROWS
            rows = (n + per_row - 1) // per_row
        return per_row, min(self.MAX_ROWS, rows)

    def tabRect(self, index):
        if index < 0 or index >= self.count():
            return super().tabRect(index)
        per_row, _rows = self._layout()
        row, col = divmod(index, per_row)
        cw = self._cell_width()
        ch = self.tabSizeHint(index).height()
        # 每行从左边开始，按浮点边界取整：满行的最后一片正好贴到右边缘。
        x = int(round(col * cw))
        w = int(round((col + 1) * cw)) - x
        return QRect(x, row * ch, w, ch)

    def sizeHint(self):
        """起新行前当前行收缩排满；末行按统一固定宽度自然留白。"""
        _per_row, rows = self._layout()
        ch = max(self.MIN_TAB_H, self.tabSizeHint(0).height()) if self.count() \
            else self.MIN_TAB_H
        return QSize(self._available_width(), ch * rows)

    def minimumSizeHint(self):
        # 允许窗口收窄时标签栏跟着收缩，不把面板最小宽度撑到整栏宽。
        return QSize(self.MIN_TAB_W + 2 * self.CORNER_W, self.MIN_TAB_H)

    def _hit(self, pos):
        """自绘多行布局的命中测试；Qt 内建 tabAt 只认单行缓存，不能用。"""
        for i in range(self.count()):
            if self.tabRect(i).contains(pos):
                return i
        return -1

    def _apply_height(self):
        """QTabWidget 不总按 sizeHint 分配高度，直接固定到三行所需高度。"""
        h = self.sizeHint().height()
        if self.height() != h:
            self.setFixedHeight(h)

    def tabInserted(self, index):
        super().tabInserted(index)
        QTimer.singleShot(0, self._apply_height)

    def tabRemoved(self, index):
        super().tabRemoved(index)
        QTimer.singleShot(0, self._apply_height)

    def _close_rect(self, index):
        r = self.tabRect(index)
        s = self.CLOSE_SIZE
        return QRect(r.right() - s - 5, r.center().y() - s // 2, s, s)

    def _palette(self):
        app = QApplication.instance()
        light = app is not None and app.property("theme") == "light"
        if light:
            return dict(bg=QColor("#e6e9f0"), hover=QColor("#dce2ee"),
                        sel=QColor("#ffffff"), border=QColor("#d0d5e0"),
                        sel_border=QColor("#b9c6dc"), fg=QColor("#5a6272"),
                        sel_fg=QColor("#1f2430"), close_bg=QColor("#c9d0e0"),
                        close_fg=QColor("#6b7385"))
        return dict(bg=QColor("#242836"), hover=QColor("#2e3446"),
                    sel=QColor("#31486e"), border=QColor("#2c3040"),
                    sel_border=QColor("#3d5a8a"), fg=QColor("#aab1c2"),
                    sel_fg=QColor("#ffffff"), close_bg=QColor("#46527a"),
                    close_fg=QColor("#c6cfe4"))

    def paintEvent(self, ev):
        # 不能走 super()：Qt 内建按单行缓存绘制，多行时会留下错位残影。
        from PySide6.QtGui import QPainter, QPainterPath
        pal = self._palette()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        # 覆盖父控件在标签间隙画出的单行选中指示（多行下会错位成白色菱形）。
        p.fillRect(self.rect(), pal["bg"])
        fm = self.fontMetrics()
        current = self.currentIndex()
        for i in range(self.count()):
            r = self.tabRect(i).adjusted(0, 1, -1, 0)
            pane = self.parent().widget(i) if self.parent() is not None else None
            color = self.bg.get(pane)
            selected = i == current
            hovered = i == self._hover_idx
            if color is not None:
                fill = color.lighter(112) if hovered and not selected else QColor(color)
                border = color.darker(120)
                lum = 0.299 * color.red() + 0.587 * color.green() + 0.114 * color.blue()
                text = QColor("#1f2430") if lum > 150 else QColor("#ffffff")
            else:
                fill = pal["sel"] if selected else (pal["hover"] if hovered else pal["bg"])
                border = pal["sel_border"] if selected else pal["border"]
                text = pal["sel_fg"] if selected else pal["fg"]
            path = QPainterPath()
            path.addRoundedRect(r, 7, 7)
            p.fillPath(path, fill)
            p.setPen(QPen(border, 1))
            p.drawPath(path)
            if color is not None and selected:
                p.setPen(QPen(QColor("#7cb0ff"), 2))
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(r.adjusted(1, 1, -1, -1), 6, 6)
            p.setPen(text)
            label = fm.elidedText(self.tabText(i), Qt.ElideRight,
                                  max(r.width() - self.CLOSE_SLOT - 12, 24))
            p.drawText(r.adjusted(10, 0, -self.CLOSE_SLOT, 0),
                       Qt.AlignVCenter | Qt.AlignLeft, label)
            # 关闭按钮：选中/悬停才显示，悬停到按钮本身给圆形底色
            if selected or hovered:
                cr = self._close_rect(i)
                if hovered and self._close_hover:
                    p.setPen(Qt.NoPen)
                    p.setBrush(pal["close_bg"])
                    p.drawEllipse(cr)
                p.setPen(QPen(pal["close_fg"], 1.4, Qt.SolidLine, Qt.RoundCap))
                p.setBrush(Qt.NoBrush)
                cx, cy = cr.center().x(), cr.center().y()
                h = self.CROSS_HALF
                p.drawLine(cx - h, cy - h, cx + h, cy + h)
                p.drawLine(cx + h, cy - h, cx - h, cy + h)
        p.end()

    def mousePressEvent(self, ev):
        pos = self._ev_pos(ev)
        i = self._hit(pos)
        if i >= 0 and self._close_rect(i).contains(pos):
            self.tabCloseRequested.emit(i)
            ev.accept()
            return
        if i >= 0:
            self.setCurrentIndex(i)
            ev.accept()
            return
        ev.ignore()

    def mouseDoubleClickEvent(self, ev):
        # 满行已排满，末行可能留白；标签本体（关闭按钮除外）和空白处
        # 双击都新建标签，保留原有习惯。
        pos = self._ev_pos(ev)
        i = self._hit(pos)
        if i >= 0 and self._close_rect(i).contains(pos):
            ev.ignore()
            return
        self.addTabRequested.emit()
        ev.accept()

    def mouseMoveEvent(self, ev):
        pos = self._ev_pos(ev)
        i = self._hit(pos)
        over_close = i >= 0 and self._close_rect(i).contains(pos)
        if i != self._hover_idx or over_close != self._close_hover:
            self._hover_idx = i
            self._close_hover = over_close
            self.update()

    def leaveEvent(self, ev):
        if self._hover_idx != -1 or self._close_hover:
            self._hover_idx = -1
            self._close_hover = False
            self.update()
        super().leaveEvent(ev)


class _TabCornerButton(QPushButton):
    """角落按钮：QPushButton 默认 sizeHint 宽 80，会把标签栏白占两端。

    QTabWidget 按角落按钮的 sizeHint 预留空间，setFixedWidth 只改实际宽度，
    所以必须同时缩小 sizeHint，标签栏才能真正铺满整栏。
    """

    def __init__(self, text, tooltip, callback, parent=None):
        super().__init__(text, parent)
        self.setFlat(True)
        self.setFixedWidth(ColoredTabBar.CORNER_W)
        self.setToolTip(tooltip)
        self.clicked.connect(callback)

    def sizeHint(self):
        return QSize(ColoredTabBar.CORNER_W, 20)

    def minimumSizeHint(self):
        return self.sizeHint()


class PaneTabs(QTabWidget):
    """每侧独立的标签页容器：可新建 / 重命名 / 着色，全部持久化到 cfg。"""

    def __init__(self, main, parent=None, strip_side="left"):
        super().__init__(parent)
        self.main = main
        self._strip_side = strip_side
        self.setTabBar(ColoredTabBar(self))
        self.tabBar().addTabRequested.connect(self.new_tab)
        # 多行自绘标签不再用 documentMode：Qt 会按单行缓存画选中三角，错位到首行。
        self.setDocumentMode(False)
        # 关闭按钮由 ColoredTabBar 自绘：这里不能再打开 Qt 原生 ×，
        # 否则会和自绘按钮重叠，且着色标签的自绘会把它盖住。
        self.setTabsClosable(False)
        self.setMovable(True)
        self.tabCloseRequested.connect(self._close_tab)
        # 自绘关闭按钮时 tabsClosable=False，Qt 会断开 tabBar→tabWidget 的
        # 内建转发，所以这里直接接一次，保证点 × 仍走同一关闭逻辑。
        self.tabBar().tabCloseRequested.connect(self._close_tab)
        plus = _TabCornerButton("＋", "新建标签 (Ctrl+T)", self.new_tab, self)
        self.setCornerWidget(plus, Qt.TopRightCorner)
        # 左上角：列出本栏全部标签，点选即切换（标签多行时尤其有用）
        tab_list = _TabCornerButton("☰", "查看本栏所有标签", self._show_tab_list, self)
        self.setCornerWidget(tab_list, Qt.TopLeftCorner)
        self._tab_list_btn = tab_list
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._tab_menu)
        self.tabBar().setElideMode(Qt.ElideRight)
        # 多行自绘布局自行容纳所有标签，不再启用单行滚动按钮。
        self.tabBar().setUsesScrollButtons(False)
        self.currentChanged.connect(self._on_tab_switched)

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        # 宽度变化可能改变行数；由父容器调度，避免 tabBar 自身 resize↔高度循环。
        QTimer.singleShot(0, self.tabBar()._apply_height)

    def _build_tab_list_menu(self):
        """构建本栏标签清单：当前标签打勾，点选即切换。"""
        menu = QMenu(self)
        current = self.currentIndex()
        for i in range(self.count()):
            label = self.tabText(i) or os.path.basename(self.widget(i).current_path())
            act = menu.addAction(("✓ " if i == current else "   ") + label)
            act.triggered.connect(lambda _checked=False, idx=i: self.setCurrentIndex(idx))
        return menu

    def _show_tab_list(self):
        if not self.count():
            return
        menu = self._build_tab_list_menu()
        anchor = getattr(self, "_tab_list_btn", None) or self
        menu.exec(anchor.mapToGlobal(QPoint(0, anchor.height())))

    def other_tabs(self):
        return self.main.panes[1] if self.main.panes[0] is self else self.main.panes[0]

    def transfer_tab(self, idx, copy=False):
        """把标签移动/复制到对侧（FC Tab area 功能）。"""
        other = self.other_tabs()
        w = self.widget(idx)
        path = w.current_path()
        title = self.tabText(idx)
        if getattr(w, "_virtual_name", ""):
            title = ""      # 虚拟标题不写进对侧 pane 的 custom_title
        color = getattr(w, "tab_color", "")
        base = os.path.basename(path) or path
        custom = "" if title == base else title
        if not copy:
            if self.count() <= 1:
                return
            if getattr(w, "tab_lock", ""):
                self.window().statusBar().showMessage("标签已锁定，请先解锁再移动", 3000)
                return
            self.removeTab(idx)
            w.deleteLater()
        other.add_pane(path, custom, color)
        self.main._sync_dir_watch(w, path)   # 本侧少了前台 tab，重算监听
        self.main.save_tabs()

    def build_tab_menu(self, idx):
        """构建标签右键菜单，返回 (menu, acts)，与结果视图菜单同口径便于测试。"""
        menu = QMenu(self)
        acts = {"lock": {}}
        acts["new"] = menu.addAction("新建标签 (Ctrl+T)")
        acts["rename"] = menu.addAction("重命名标签…")
        m_lock = menu.addMenu("锁定标签")
        cur_lock = getattr(self.widget(idx), "tab_lock", "")
        for val, lname in (("", "不锁定"), ("nav", "锁定 - 允许导航"),
                           ("sub", "锁定 - 仅限子文件夹"), ("hard", "锁定 - 禁止导航")):
            la = m_lock.addAction(("● " if cur_lock == val else "　 ") + lname)
            la.triggered.connect(lambda _=False, v=val, i=idx: self.set_tab_lock(i, v))
            acts["lock"][val] = la
        m_col = menu.addMenu("标签颜色")
        for color, cname in TAB_COLORS:
            act = m_col.addAction("● " + cname)
            if color:
                act.setIcon(_color_icon(color))
            act.triggered.connect(lambda _=False, c=color, i=idx: self.set_tab_color(i, c))
        acts["close"] = menu.addAction("关闭标签 (Ctrl+W)")
        acts["close_others"] = menu.addAction("关闭其他标签")
        acts["close_left"] = menu.addAction("关闭左侧标签")
        acts["close_right"] = menu.addAction("关闭右侧标签")
        acts["close_others"].setEnabled(self.count() > 1)
        acts["close_left"].setEnabled(idx > 0)
        acts["close_right"].setEnabled(idx < self.count() - 1)
        m_move = menu.addMenu("移动 / 复制到对侧")
        acts["move"] = m_move.addAction("移动标签到对侧")
        acts["copy"] = m_move.addAction("复制标签到对侧")
        return menu, acts

    def handle_tab_action(self, chosen, acts, idx):
        """菜单动作分发；未知项（含子菜单标题）一律忽略。"""
        if chosen is acts.get("new"):
            self.new_tab()
        elif chosen is acts.get("rename"):
            self.rename_tab(idx)
        elif chosen is acts.get("close"):
            self._close_tab(idx)
        elif chosen is acts.get("close_others"):
            self._close_tabs([i for i in range(self.count()) if i != idx])
        elif chosen is acts.get("close_left"):
            self._close_tabs(range(idx))
        elif chosen is acts.get("close_right"):
            self._close_tabs(range(idx + 1, self.count()))
        elif chosen is acts.get("move"):
            self.transfer_tab(idx, copy=False)
        elif chosen is acts.get("copy"):
            self.transfer_tab(idx, copy=True)
        else:
            for v, la in acts["lock"].items():
                if chosen is la:
                    self.set_tab_lock(idx, v)
                    break

    def _tab_menu(self, pos):
        idx = self.tabBar()._hit(pos)
        if idx < 0:
            pane = self.currentWidget()
            if pane:
                pane._context_menu(pos)
            return
        menu, acts = self.build_tab_menu(idx)
        self.handle_tab_action(menu.exec(self.mapToGlobal(pos)), acts, idx)

    def _close_tabs(self, indices):
        """批量关闭：跳过锁定项、至少保留一个标签，且与单标签关闭同一收尾。"""
        closed, locked = 0, 0
        for i in sorted(set(indices), reverse=True):
            if self.count() <= 1:
                break
            if getattr(self.widget(i), "tab_lock", ""):
                locked += 1
                continue
            w = self.widget(i)
            self.removeTab(i)
            w.deleteLater()
            closed += 1
        if closed:
            QTimer.singleShot(0, self.main._sync_dir_watch)
            self.main.save_tabs()
        if locked:
            self.window().statusBar().showMessage(
                "有 %d 个标签已锁定，未关闭" % locked, 3000)
        return closed

    def rename_tab(self, idx):
        pane = self.widget(idx)
        if getattr(pane, "_virtual_name", ""):
            QMessageBox.information(
                self, "重命名标签", "虚拟视图中不能重命名标签，请先按 Esc 返回原目录。")
            return
        new, ok = QInputDialog.getText(self, "重命名标签", "标签名（留空恢复为目录名）：",
                                       text=self.tabText(idx))
        if not ok:
            return
        pane.custom_title = new.strip()
        self.setTabText(idx, new.strip() or os.path.basename(pane.current_path())
                        or pane.current_path())
        self.main.save_tabs()

    def set_tab_color(self, idx, color):
        self.widget(idx).tab_color = color
        bar = self.tabBar()
        if color:
            bar.bg[self.widget(idx)] = QColor(color)
        else:
            bar.bg.pop(self.widget(idx), None)
        bar.update()
        self.main.save_tabs()

    def set_tab_lock(self, idx, mode):
        pane = self.widget(idx)
        pane.tab_lock = mode
        pane.lock_root = pane.current_path()
        # 统一走 _retitle：虚拟态下不会把虚拟标题误当 custom_title 累积锁前缀
        self._retitle(pane, pane.current_path())
        self.main.save_tabs()

    def add_pane(self, path, title="", color="", lock="", lock_root=""):
        pane = FilePane(strip_side=self._strip_side)
        pane.main = self.main
        pane.custom_title = title
        pane.tab_color = color
        pane.tab_lock = lock
        pane.lock_root = lock_root
        pane.activate.connect(lambda e, tp=pane: self.main.on_activate(e, tp))
        pane.status_changed.connect(self.main.update_status)
        pane.quick_searched.connect(lambda t: self.main.quick_search_display(t))
        pane.path_changed.connect(lambda p, tp=pane: self._retitle(pane, p))
        pane.virtual_changed.connect(lambda tp=pane: self._retitle(tp, tp.current_path()))
        pane.path_changed.connect(lambda p, tp=pane: self.main._pane_path_changed(tp, p))
        pane.path_changed.connect(lambda p, tp=pane: self.main._sync_dir_watch(tp, p))
        pane.focus_requested.connect(lambda tp=pane: self.main._pane_focused(tp))
        pane.filter_both.connect(lambda t, tp=pane: self.main.apply_filter_both(t))
        pre = "\U0001f512" if lock else ""
        idx = self.addTab(pane, pre + (title or os.path.basename(path) or path))
        self.setTabToolTip(idx, path)
        if color:
            self.tabBar().bg[pane] = QColor(color)
        self.setCurrentIndex(idx)
        pane.navigate(path)
        return pane

    def new_tab(self):
        self.add_pane(os.path.expanduser("~"))
        self.main.save_tabs()

    def _retitle(self, pane, path):
        idx = self.indexOf(pane)
        if idx < 0:
            return
        pre = "\U0001f512" if getattr(pane, "tab_lock", "") else ""
        # 虚拟视图接管标题：🔍 搜索: xxx / 🏷 标签名；锁定前缀照常叠加，
        # 恢复真实目录时下面的原逻辑会完整还原（不动 custom_title）。
        vname = getattr(pane, "_virtual_name", "")
        if vname:
            mark = "🔍 " if getattr(pane, "_virtual_kind", "") == "smart" else "🏷 "
            self.setTabText(idx, pre + mark + vname)
            self.setTabToolTip(idx, "虚拟视图 — Esc 返回原目录：" +
                               getattr(pane, "_return_path", ""))
            return
        if getattr(pane, "custom_title", ""):
            self.setTabText(idx, pre + pane.custom_title)
            return
        self.setTabText(idx, pre + (os.path.basename(path) or path or "…"))
        self.setTabToolTip(idx, path)

    def _close_tab(self, idx):
        if self.count() <= 1:
            return
        w = self.widget(idx)
        if getattr(w, "tab_lock", ""):
            self.window().statusBar().showMessage("标签已锁定，请先解锁再关闭", 3000)
            return
        self.removeTab(idx)
        w.deleteLater()
        # 关闭的可能正是被监听的前台 tab：延迟到删除完成后重算
        QTimer.singleShot(0, self.main._sync_dir_watch)
        self.main.save_tabs()

    def current_pane(self):
        return self.currentWidget()

    def _on_tab_switched(self, idx):
        pane = self.widget(idx)
        if pane and self.main:
            # 切到前台的 tab：全量刷新一次，并重挂目录监听；
            # 刚 add_pane 时 path 尚未加载，此时 path 为空，两个动作都会自行跳过。
            self.main._pane_focused(pane)
            self.main._on_tab_foreground(pane)


def _elide_middle(text, limit=48):
    """文件名过长时中间省略，保留首尾特征，避免把 toast 撑满窗口。"""
    text = str(text or "")
    if len(text) <= limit:
        return text
    head = (limit - 1) // 2
    tail = limit - head - 1
    return text[:head] + "…" + text[-tail:]


class _OpenToast(QWidget):
    """「正在打开」即时反馈：贴双击位置的置顶屏幕浮层，不抢焦点、鼠标穿透。

    重型应用冷启动后会盖住 FileMap，子部件会跟着一起被遮住，所以这里用
    无父的 Tool 窗口 + WindowStaysOnTopHint + WA_ShowWithoutActivating：
    始终可见但不进任务栏、不改变输入焦点。淡入淡出动画
    QGraphicsOpacityEffect.opacity；颜色/圆角/描边全部由 theme 的 QSS 按
    objectName 与 state 动态属性决定，这里不出现任何字面色值。
    """
    def __init__(self):
        super().__init__(None)
        self.setObjectName("openToast")
        self.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint |
                            Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        if hasattr(Qt, "WindowDoesNotAcceptFocus"):
            self.setWindowFlag(Qt.WindowDoesNotAcceptFocus, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setFocusPolicy(Qt.NoFocus)
        self.setProperty("state", "busy")
        self._effect = QGraphicsOpacityEffect(self)
        self._effect.setOpacity(0.0)
        self.setGraphicsEffect(self._effect)
        self._dot = QLabel(self)
        self._dot.setObjectName("openToastDot")
        self._dot.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._dot.setFixedSize(8, 8)
        self._text = QLabel(self)
        self._text.setObjectName("openToastText")
        self._text.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 8, 14, 8)
        lay.setSpacing(8)
        lay.addWidget(self._dot)
        lay.addWidget(self._text, 1)

    def set_state(self, state):
        """busy / error：父与子都要重新 polish，子选择器才跟着换色。"""
        self.setProperty("state", state)
        for w in (self, self._dot, self._text):
            refresh_style(w)

    def set_message(self, text):
        self._text.setText(text)


class MainWindow(QMainWindow):
    # 帮助对话框展示的产品专属快捷键（与 _shortcuts / 菜单中实际注册项一致）
    EXTRA_SHORTCUTS = (
        ("F2", "重命名"), ("F3", "查看"), ("F5", "复制"), ("F6", "移动"),
        ("F7", "新建文件夹"), ("F8", "删除到回收站"), ("F9", "搜索"),
        ("Ctrl+D / Ctrl+M", "复制 / 移动"), ("Alt+T", "打标签"), ("F10", "单栏 / 双栏"),
    )

    def __init__(self):
        super().__init__()
        self.setWindowTitle("FileMap — 文件管理")
        self.cfg = config.load()
        self._cfg_sig = _cfg_fingerprint(self.cfg)   # 无变化的 commit 直接跳过
        self._tag_stats_cache = None                 # 收藏树/状态栏共用的一次聚合
        _ui = self.cfg.get("ui") if isinstance(self.cfg.get("ui"), dict) else {}
        self.ui_font_scale = clamp_font_scale(_ui.get("fontScale", 0))
        tags.set_registry(self.cfg)
        self._pending_tag_changes = []   # 一次文件操作内累积，结束时只提交一次
        self.undo_stack = UndoManager()  # 文件操作撤销/重做栈（Ctrl+Z / Ctrl+Y）
        self.clip = []        # 剪贴板路径
        self.clip_mode = None # "copy" | "cut"
        self.op_queue = OpQueue()
        self.op = OpRunner(self, self.op_queue)
        self.panes = []
        self._active_idx = self._norm_active_idx(self.cfg.get("active_pane", 0))

        # ---- 目录变更监听（只监听双栏前台目录）----
        # 后台 tab 完全不挂监听；只有被点开成为前台的 tab 才刷新。
        self._dir_watcher = QFileSystemWatcher(self)
        self._dir_watcher.directoryChanged.connect(self._on_dir_changed)
        self._watched_paths = {}      # path -> [pane]，含左右可能同目录
        self._dirty_paths = set()     # 待刷新的目录（防抖窗口内累积）
        self._watch_last = {}         # path -> 上次自动刷新时间（冷却）
        self._watch_timer = QTimer(self)
        self._watch_timer.setSingleShot(True)
        self._watch_timer.timeout.connect(self._flush_dir_changes)

        # 图标统一由 main() 在 QApplication 上设置一次（单例 QIcon），
        # 窗口继承应用图标；不要在 __init__ 里再构造第二份 QIcon。

        # ---- 收藏树面板（左，Ctrl+Shift+B 开关）----
        # 文件标签：启动时注入模型（命名标签→颜色数组，色点渲染不变）
        from .fsmodel import set_file_tags
        set_file_tags(tags.colors_map(self.cfg))

        self.fav_tree = FavoritesTree(self.cfg)
        self.fav_tree.navigate.connect(self.navigate_favorite)
        self.fav_tree.smart_requested.connect(self.smart_open)
        self.fav_tree.recent_requested.connect(self.open_recent)
        self.fav_tree.tag_requested.connect(self.open_tag)
        self.fav_tree.link_list_requested.connect(self.open_links_view)
        self.fav_tree.open_file.connect(self._shell_open)
        self.fav_tree.changed.connect(self._rebuild_fav_bar)
        self.fav_tree.changed.connect(self._sync_fav_menu)
        self.fav_tree.changed.connect(self._refresh_tag_view)
        self.fav_tree.changed.connect(self._queue_recent_refresh)
        # 最近文档记录变化后的统一刷新入口：单发定时器合并同一轮的多次写入
        self._recent_refresh_timer = QTimer(self)
        self._recent_refresh_timer.setSingleShot(True)
        self._recent_refresh_timer.timeout.connect(self._refresh_recent_views)

        # ---- 文件系统树：全局唯一，左右两栏共用，跟活动面板走 ----
        self.fs_tree = FileSystemTree()
        self.fs_tree.navigate.connect(self._tree_nav)
        self.fs_tree.new_tab_requested.connect(self._tree_new_tab)
        self.fs_tree.setMaximumWidth(300)   # 显隐统一延迟到布局装配完成后

        # ---- 中央：双栏标签页 ----
        self.pane_l = PaneTabs(self)
        self.pane_r = PaneTabs(self, strip_side="right")
        self.panes = [self.pane_l, self.pane_r]
        self.split = QSplitter(Qt.Horizontal)
        self.split.addWidget(self.pane_l)
        self.split.addWidget(self._build_mid_ops())
        self.split.addWidget(self.pane_r)
        self.split.setSizes([580, 44, 580])
        self.split.widget(1).setFixedWidth(44)
        self.split.setCollapsible(1, False)

        # ---- 快速查看面板（Ctrl+Q 开关，跟随活动面板选中项）----
        self.quick_viewer = QuickViewerPanel()
        self.quick_viewer.hide()
        self.quick_viewer.setMinimumHeight(180)

        # ---- 操作队列栏（底部，有后台任务时出现）----
        self.queue_bar = QueueBar(self.op_queue)

        # ---- 收藏栏 ----
        self.fav_bar = QHBoxLayout()
        self.fav_bar.setContentsMargins(6, 4, 6, 0)
        self.fav_bar.setSpacing(3)
        self._rebuild_fav_bar()

        # ---- F 键功能栏 + 命令行 ----（按钮保留，完整功能走主菜单）
        fbar = QHBoxLayout()
        fbar.setContentsMargins(6, 4, 6, 4)
        fbar.setSpacing(4)
        for key, text, ic, fn in (("F2", "重命名", "rename", self.rename_selected),
                                  ("F3", "查看", "view", self.view_selected),
                                  ("F4", "编辑", "edit", self.edit_selected),
                                  ("F5", "复制", "copy", self.copy_selected),
                                  ("F6", "移动", "move", self.move_selected),
                                  ("F7", "新建", "folder_new", self.new_folder),
                                  ("F8", "删除", "trash", self.delete_selected),
                                  ("F9", "搜索", "search", self.search_here),
                                  ("F10", "单/双栏", "columns", self.toggle_layout)):
            b = QPushButton(icons.icon(ic), text)
            b.setToolTip(key)
            b.setFlat(True)
            b.setIconSize(QSize(16, 16))
            b.clicked.connect(fn)
            fbar.addWidget(b)
        fbar.addStretch(1)
        self.cmd = QLineEdit()
        self.cmd.setPlaceholderText("命令行：cd … / !任意命令（如 !git status）")
        self.cmd.setMaximumWidth(520)
        self.cmd.returnPressed.connect(self._run_cmd)
        self.cmd.installEventFilter(self)
        self._cmd_history = []
        self._cmd_hpos = -1
        fbar.addWidget(self.cmd)

        self.func_bar = QWidget()
        self.func_bar.setLayout(fbar)
        bottom = QVBoxLayout()
        bottom.setContentsMargins(0, 0, 0, 0)
        bottom.setSpacing(0)
        bottom.addWidget(self.func_bar)

        self.center_split = QSplitter(Qt.Horizontal)
        self.fav_tree.setMaximumWidth(240)
        # 防止 QSplitter 在面板最小宽度约束下把收藏树压成 40px 窄条
        self.fav_tree.setMinimumWidth(180)
        self.center_split.addWidget(self.fav_tree)
        self.center_split.addWidget(self.fs_tree)
        self.center_split.addWidget(self.split)
        self.center_split.setStretchFactor(1, 1)

        center = QWidget()
        cv = QVBoxLayout(center)
        cv.setContentsMargins(0, 0, 0, 0)
        cv.setSpacing(0)
        cv.addLayout(self.fav_bar)
        cv.addWidget(self.center_split, 1)
        cv.addWidget(self.quick_viewer)
        cv.addWidget(self.queue_bar)
        cv.addLayout(bottom)
        self.setCentralWidget(center)

        self._build_actions_toolbar()
        # 延迟到布局装配完成后再按配置显隐子面板：
        # 无 parent 的 setVisible(True) 会把面板变成独立顶层窗口（即启动时闪出的多个空白窗）
        self.fav_tree.setVisible(self.cfg.get("fav_tree", True))
        self.fs_tree.setVisible(self.cfg.get("fs_tree", False))
        self.quick_viewer.setVisible(False)
        QApplication.instance().focusChanged.connect(self._on_focus_changed)

        # 应用级点击过滤：点在哪个面板内，该面板立即成为活动面板
        # （焦点事件在某些场景不触发，用点击兜底，保证"选中哪个操作哪个"）
        from PySide6.QtCore import QObject, QEvent

        class _ClickFocus(QObject):
            def eventFilter(selff, obj, ev):
                if ev.type() == QEvent.MouseButtonPress:
                    w = obj
                    while w is not None and not isinstance(w, FilePane):
                        w = w.parentWidget()
                    if w is not None:
                        self._pane_focused(w)
                return False
        self._click_focus = _ClickFocus(self)
        QApplication.instance().installEventFilter(self._click_focus)

        # ---- 状态栏（只在初始化时创建一次）----
        self.st_label = QLabel("就绪")
        self.st_count = QLabel("")
        sb = self.statusBar()
        sb.addWidget(self.st_label, 1)
        sb.addPermanentWidget(self.st_count)
        sb.setContextMenuPolicy(Qt.CustomContextMenu)
        sb.customContextMenuRequested.connect(self._status_menu)

        # ---- 打开反馈 toast 的生命周期状态（懒创建控件，不影响启动耗时）----
        self._open_toast = None
        self._toast_anchor = None        # 最近一次双击的屏幕坐标（QPoint）
        self._open_anim = None
        self._open_tokens = {}          # token -> name，仍在同步打开中的动作
        self._open_seq = 0
        self._open_batch = 0            # 1.5s 窗口内累计触发数（含当前）
        self._open_last_at = 0.0
        self._open_force_tokens = set()  # 已超时强制淡出的动作；迟到返回不再点亮 toast
        self._open_out_scheduled = False

        self._build_menus()
        self._shortcuts()
        self._restore()
        QTimer.singleShot(0, self._sync_dir_watch)  # 初始 tab 加载后挂监听
        self._show_config_warnings()
        self._maybe_onboarding()

    def _set_status(self, text, *, warning=False):
        """统一状态栏文案入口：警示色走动态属性，由主题 QSS 决定具体色值。"""
        self.st_label.setProperty("warning", bool(warning))
        QLabel.setText(self.st_label, text)
        refresh_style(self.st_label)

    # ---- 打开文件即时反馈 toast ------------------------------------------
    def _open_toast_widget(self):
        """懒创建：只有真正打开文件时才建浮层，启动路径零开销。"""
        if self._open_toast is None:
            self._open_toast = _OpenToast()
            self._place_open_toast()
        return self._open_toast

    def _place_open_toast(self):
        """贴最近一次双击位置（屏幕坐标），靠近边缘时翻转并夹取到可用区。

        浮层是顶层 Tool 窗口，不随 FileMap 窗口缩放/移动，因此新应用盖住
        主窗口后仍看得见；位置只由触发点决定。
        """
        t = self._open_toast
        if t is None:
            return
        anchor = self._toast_anchor
        screen = (QGuiApplication.screenAt(anchor) if anchor is not None
                  else None) or QGuiApplication.primaryScreen()
        hint = t.sizeHint()
        if screen is None:
            t.setFixedSize(max(hint.width(), 160), max(hint.height(), 24))
            return
        area = screen.availableGeometry()
        tw = min(max(hint.width(), 160), max(160, area.width() - 24))
        th = max(hint.height(), 24)
        t.setFixedSize(tw, th)
        if anchor is None or anchor.isNull():
            anchor = area.center()
        x, y = anchor.x() + 18, anchor.y() + 20
        if x + tw > area.right() - 12:
            x = anchor.x() - tw - 18
        if y + th > area.bottom() - 12:
            y = anchor.y() - th - 20
        x = max(area.left() + 12, min(x, area.right() - tw - 12))
        y = max(area.top() + 12, min(y, area.bottom() - th - 12))
        t.move(x, y)

    def _open_animate(self, end, duration, *, easing=None, mid=None):
        """动画 QGraphicsOpacityEffect.opacity；每次先停掉上一条，避免叠加。"""
        t = self._open_toast_widget()
        if self._open_anim is not None:
            try:
                self._open_anim.stop()
            except Exception:
                pass
        anim = QPropertyAnimation(t._effect, b"opacity", self)
        anim.setDuration(duration)
        cur = t._effect.opacity()
        if mid is None:
            anim.setStartValue(cur)
            anim.setEndValue(end)
        else:
            anim.setKeyValueAt(0.0, cur)
            anim.setKeyValueAt(0.5, mid)
            anim.setKeyValueAt(1.0, end)
        if easing is not None:
            anim.setEasingCurve(easing)
        anim.start()
        self._open_anim = anim
        return anim

    def _toast_begin(self, name, anchor=None):
        """触发一次打开：合并进同一条 toast，返回本次 token。

        anchor 是该次操作的屏幕坐标（双击点），合并时更新为最后一次触发点。
        """
        now = time.monotonic()
        if not self._open_tokens and now - self._open_last_at > 1.5:
            self._open_batch = 0
        if anchor is not None:
            self._toast_anchor = QPoint(anchor)
        self._open_last_at = now
        self._open_batch += 1
        self._open_seq += 1
        token = self._open_seq
        self._open_tokens[token] = name

        t = self._open_toast_widget()
        t.set_state("busy")
        short = _elide_middle(name)
        t.set_message("正在打开 %s…" % short if self._open_batch == 1
                      else "正在打开 %s（还有 %d 个）" % (short, self._open_batch - 1))
        self._place_open_toast()
        t.show()
        self._open_out_scheduled = False
        if t._effect.opacity() < 0.95:
            self._open_animate(1.0, 120, easing=QEasingCurve.OutQuad)
        QTimer.singleShot(3000, lambda: self._toast_force_fade(token))
        return token

    def _toast_finish(self, token, err, name):
        """一次打开返回：状态栏留痕；toast 原地切错误态或等最后一个完成后淡出。"""
        self._open_tokens.pop(token, None)
        if err:
            self._set_status("打开失败 " + name, warning=True)
        else:
            self._set_status("已打开 " + name)
        if token in self._open_force_tokens:
            self._open_force_tokens.discard(token)
            return
        t = self._open_toast
        if t is None:
            return
        if err:
            t.set_state("error")
            t.set_message("无法打开 %s：%s" % (_elide_middle(name),
                                               _elide_middle(str(err), 36)))
            self._place_open_toast()
            self._open_animate(1.0, 150, mid=0.5)
        if not self._open_tokens:
            self._schedule_toast_out()

    def _schedule_toast_out(self):
        """最短显示 700ms（从本批最后一次触发算起，合并时最后一条也够看），
        到点且无在途动作才淡出。"""
        if self._open_out_scheduled:
            return
        elapsed = (time.monotonic() - self._open_last_at) * 1000
        self._open_out_scheduled = True
        QTimer.singleShot(max(0, int(700 - elapsed)), self._toast_fade_out_if_idle)

    def _toast_fade_out_if_idle(self):
        self._open_out_scheduled = False
        if self._open_tokens or self._open_toast is None:
            return
        self._open_animate(0.0, 240)

    def _toast_force_fade(self, token):
        """3s 兜底：动作仍未返回就淡出；迟到返回只写状态栏，不再点亮 toast。"""
        if token not in self._open_tokens:
            return
        self._open_tokens.pop(token, None)
        self._open_force_tokens.add(token)
        self._open_out_scheduled = False
        if self._open_toast is not None:
            self._open_animate(0.0, 240)

    def _maybe_onboarding(self):
        """首次启动三技巧提示：不弹模态框，状态栏提示 + 可点的「?」按钮。"""
        if self.cfg.get("onboarding_seen"):
            return
        self.cfg["onboarding_seen"] = True
        config.save(self.cfg)
        self._cfg_sig = _cfg_fingerprint(self.cfg)   # 引导已落盘，避免首次 commit 重复 fsync
        self._set_status(
            "首次使用：① 右键文件→标签（或 Alt+T）分组 ② 点左侧标签分区聚合查看 "
            "③ 文件→新建链接… 收藏网页资源；点右侧 ? 看语法帮助")
        self.st_label.setToolTip(
            "tag: 搜索支持中文名与子层级；Ctrl+F 过滤；Ctrl+Shift+B 开关侧栏")

    def _show_config_warnings(self):
        """把配置读写/容错告警集中到状态栏，完整内容放 tooltip。"""
        warns = config.get_warnings()
        if not warns:
            return
        msg = "配置告警（%d）：%s" % (len(warns), "；".join(warns))
        self._set_status(msg, warning=True)
        self.st_label.setToolTip(msg)

    def _on_focus_changed(self, _old, now):
        """焦点落在哪个面板内，树/状态栏就跟随哪个面板。"""
        if now is None:
            return
        w = now
        while w is not None and not isinstance(w, FilePane):
            w = w.parentWidget()
        if w is not None:
            self._pane_focused(w)

    # ---- 主菜单（FreeCommander 界面总览里的 main menu）--------------------
    def _build_menus(self):
        mb = self.menuBar()

        m_file = mb.addMenu("文件")
        m_file.addAction("新建文件夹\tF7", self.new_folder)
        # 与右键「新建文件」子菜单同源。aboutToShow 每次弹出前重新枚举系统
        # 注册（ShellNew），而非窗口构造时读一次：用户在使用中装了 Office/WPS
        # 或改了 filemap.json 后，下一开菜单就能看到新类型。
        m_new_file = m_file.addMenu("新建文件")
        self._fill_new_file_menu(m_new_file)   # 先填一次，结构立即可读
        m_new_file.aboutToShow.connect(
            lambda mm=m_new_file: self._fill_new_file_menu(mm))
        m_file.addAction("新建链接…", self.new_link)
        m_file.addSeparator()
        m_file.addAction("新建智能文件夹…", self.add_smart_folder)
        m_file.addAction("压缩为 ZIP…", self.zip_selected)
        m_file.addAction("解压到此处", self.unpack_here)
        m_file.addSeparator()
        m_file.addAction("在此处打开终端", lambda: self.active_pane().open_terminal())
        m_file.addSeparator()
        m_file.addAction("退出\tAlt+F4", self.close)

        m_edit = mb.addMenu("编辑")
        self._act_undo = m_edit.addAction("撤销\tCtrl+Z", self.undo)
        self._act_redo = m_edit.addAction("重做\tCtrl+Y", self.redo)
        self._act_undo.setEnabled(False)
        self._act_redo.setEnabled(False)
        m_edit.addSeparator()
        m_edit.addAction("复制\tCtrl+C", self.clipboard_copy)
        m_edit.addAction("剪切\tCtrl+X", self.clipboard_cut)
        m_edit.addAction("粘贴\tCtrl+V", self.paste_active)
        m_edit.addSeparator()
        m_edit.addAction("重命名\tF2", self.rename_selected)
        m_edit.addAction("批量重命名…", self.batch_rename)
        m_edit.addAction("删除到回收站\tF8", self.delete_selected)
        m_edit.addSeparator()
        m_edit.addAction("全选\tCtrl+A", self.select_all)
        m_edit.addAction("反选\tCtrl+I", self.invert_selection)

        m_view = mb.addMenu("视图")
        g = m_view.addMenu("文件视图")
        g.addAction("详细列表", lambda: self.set_view_mode(VIEW_DETAIL))
        g.addAction("大图标", lambda: self.set_view_mode(VIEW_ICONS))
        m_view.addAction("目录树开关", self.toggle_tree)
        m_view.addAction("收藏树 (Ctrl+Shift+B)", self.toggle_fav_tree)
        m_view.addAction("快速查看 (Ctrl+Q)", self.toggle_quick_viewer)
        m_view.addAction("功能栏", self.toggle_functions_bar)
        m_view.addAction("命令行", self.toggle_command_line)
        m_view.addSeparator()
        m_theme = m_view.addMenu("主题")
        m_theme.addAction("深色", lambda: self.set_theme("dark"))
        m_theme.addAction("浅色（米灰）", lambda: self.set_theme("light"))
        m_font = m_view.addMenu("字体缩放")
        m_font.addAction("放大\tCtrl+=", self.zoom_in)
        m_font.addAction("缩小\tCtrl+-", self.zoom_out)
        m_font.addAction("恢复默认\tCtrl+0", self.reset_zoom)
        m_view.addSeparator()
        m_view.addAction("单栏 / 双栏\tF10", self.toggle_layout)
        m_view.addSeparator()
        m_view.addAction("对侧打开同一目录\tCtrl+E", self.same_folder)
        m_view.addAction("交换两侧目录\tCtrl+U", self.swap_panes)
        m_view.addAction("水平 / 垂直排列", self.toggle_orientation)
        m_view.addAction("显示隐藏文件\tCtrl+.", self.toggle_hidden)

        m_fav = mb.addMenu("收藏")
        m_fav.addAction("将当前目录加入收藏…", self.add_favorite)
        self.m_fav_list = m_fav

        m_tools = mb.addMenu("工具")
        m_tools.addAction("搜索\tF9", self.search_here)
        m_tools.addAction("计算 MD5", self.calc_md5)
        m_tools.addSeparator()
        m_tag_fav = m_tools.addMenu("标签与收藏")
        m_tag_fav.addAction("标签与收藏体检…", self.health_check)
        m_tag_fav.addAction("汇总导出…", self.export_summary)
        m_tag_fav.addAction("从备份导入…", self.import_summary)
        m_tools.addSeparator()
        m_tools.addAction("刷新\tCtrl+R", self.refresh_all)

        m_help = mb.addMenu("帮助")
        m_help.addAction("帮助 / 关于（F1）", self.show_help)
        m_help.addAction("快速上手（三个技巧）", self.show_onboarding)
        m_help.addSeparator()
        m_help.addAction("导出 Markdown…", lambda _checked=False: self._export_document(fmt="md"))
        m_help.addAction("导出 HTML（单文件）…", lambda _checked=False: self._export_document(fmt="html"))
        m_help.addSeparator()
        m_help.addAction("关于 FileMap", self.show_about)

    def show_onboarding(self):
        """随时可重看的三技巧提示（首启走状态栏，这里给完整说明）。"""
        QMessageBox.information(
            self, "FileMap — 快速上手",
            "① 命名标签：右键文件 → 标签（或 Alt+T），用 / 表示层级，如 用例/接口；"
            "点左侧「标签」分区即可聚合查看。\n\n"
            "② 搜索：F9 打开独立搜索框，支持 *.py、ext:py、tag:用例、size:>10mb；"
            "Ctrl+F 在面板内快速过滤。\n\n"
            "③ 链接资源：文件 → 新建链接…，或直接把浏览器地址拖进面板；"
            "描述随 .url 文件携带，也可在「标签与收藏」里导出备份。")

    def show_help(self):
        dialog = HelpDialog(self, "FileMap", self.EXTRA_SHORTCUTS)
        dialog.exec()

    def show_about(self):
        self.show_help()

    def _sync_fav_menu(self):
        if not hasattr(self, "m_fav_list"):
            return
        self.m_fav_list.clear()
        self.m_fav_list.addAction("将当前目录加入收藏…", self.add_favorite)
        self.m_fav_list.addSeparator()
        for fav in self.cfg.get("favorites", []):
            if not isinstance(fav, dict) or not fav.get("name") or not fav.get("path"):
                continue
            self.m_fav_list.addAction("★ " + fav["name"],
                                      lambda p=fav["path"], n=fav["name"]: self.navigate_favorite(p, n))

    # ---- 初始化辅助 ------------------------------------------------------
    def _rebuild_fav_bar(self):
        """工具栏只放常用目录与收藏集第一层目录；更深层用下拉展开。"""
        while self.fav_bar.count():
            it = self.fav_bar.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        from .fsmodel import fav_icon
        from . import favsets as _sets
        # 常用目录（桌面/下载/文档等）是特殊入口，独立于收藏集
        for fav in self.cfg.get("favorites", []):
            if not isinstance(fav, dict) or not fav.get("name") or not fav.get("path"):
                continue
            b = QPushButton(" " + fav["name"])
            b.setFlat(True)
            b.setIcon(fav_icon(fav["name"]))
            b.setToolTip(fav["path"] + "\n（右键可编辑 / 移动到收藏集）")
            b.clicked.connect(lambda _=False, p=fav["path"], n=fav["name"]: self.navigate_favorite(p, n))
            # 右键复用收藏树同一套菜单：编辑 / 移动到收藏集 / 删除 / 收藏集管理
            b.setContextMenuPolicy(Qt.CustomContextMenu)
            b.customContextMenuRequested.connect(
                lambda pos, btn=b, f=fav: self._fav_bar_menu(pos, btn, f))
            self.fav_bar.addWidget(b)
        # 收藏集第一层目录：点击后下拉显示子集与收藏项（浏览器书签行为）
        for key in _sets.top_sets(self.cfg):
            b = QPushButton(" " + _sets.short_label(key) + "  ▾")
            b.setFlat(True)
            b.setToolTip("收藏集「%s」：点击展开子集与收藏项" % _sets.short_label(key))
            b.clicked.connect(lambda _=False, k=key, btn=b: self._popup_set_menu(k, btn))
            self.fav_bar.addWidget(b)
        add = QPushButton("＋ 添加收藏")
        add.setFlat(True)
        add.setToolTip("选择要添加到的常用目录或收藏集")
        add.clicked.connect(lambda: self._add_fav_target_menu(add))
        self.fav_bar.addWidget(add)
        manage = QPushButton("收藏集")
        manage.setFlat(True)
        manage.setToolTip("管理收藏集：新建 / 重命名 / 删除 / 移动收藏项")
        manage.clicked.connect(self.open_fav_manager)
        self.fav_bar.addWidget(manage)
        self.fav_bar.addStretch(1)

    def _fav_bar_menu(self, pos, btn, fav):
        """工具栏收藏按钮右键 → 与收藏树共用同一套编辑/移动/删除菜单。"""
        self.fav_tree.popup_menu(fav, "", btn.mapToGlobal(pos), self)

    def _fill_set_menu(self, menu, key):
        """把收藏集的子集与收藏项填进下拉菜单；只需在根菜单接 triggered。"""
        from . import favsets as _sets
        for child in _sets.children(self.cfg, key):
            sub = menu.addMenu(_sets.short_label(child))
            self._fill_set_menu(sub, child)
        for fav in _sets.items(self.cfg, key):
            if not isinstance(fav, dict):
                continue
            path = str(fav.get("path") or "").strip()
            if not path:
                continue
            name = str(fav.get("name") or "").strip() or os.path.basename(path)
            act = menu.addAction(name)
            act.setData(path)
            act.setToolTip(path)
        if not menu.actions():
            act = menu.addAction("（空收藏集）")
            act.setEnabled(False)

    def _build_set_popup_menu(self, key):
        """构建收藏集下拉菜单；返回 (menu, on_pick)，测试与 exec 共用。"""
        from PySide6.QtWidgets import QMenu
        menu = QMenu(self)
        self._fill_set_menu(menu, key)

        def on_pick(act):
            if act is not None and act.data():
                self.navigate_favorite(act.data())

        return menu, on_pick

    def _popup_set_menu(self, key, btn):
        """收藏集第一层按钮：下拉展示该集合内容，点击条目导航。"""
        from PySide6.QtCore import QPoint
        menu, on_pick = self._build_set_popup_menu(key)
        on_pick(menu.exec(btn.mapToGlobal(QPoint(0, btn.height()))))

    def _build_add_target_menu(self):
        """添加收藏的目标菜单：常用目录 + 任意层级的收藏集。"""
        from PySide6.QtWidgets import QMenu
        from . import favsets as _sets
        menu = QMenu(self)
        act = menu.addAction("常用目录")
        act.setData("__common__")
        menu.addSeparator()
        for key, label in _sets.all_sets(self.cfg):
            act = menu.addAction(label)
            act.setData(key)
        return menu

    def _handle_add_target(self, act):
        if act is None:
            return
        key = act.data()
        if key == "__common__":
            self.add_favorite()
        else:
            self.fav_tree.add_current_dir(key)

    def _add_fav_target_menu(self, btn):
        from PySide6.QtCore import QPoint
        menu = self._build_add_target_menu()
        self._handle_add_target(menu.exec(btn.mapToGlobal(QPoint(0, btn.height()))))

    def open_fav_manager(self):
        """从工具栏打开收藏树并展开「收藏集」分区。"""
        if not self.fav_tree.isVisible():
            self.toggle_fav_tree()
        root = self.fav_tree._find_node(
            self.fav_tree.tree.invisibleRootItem(), "root:sets")
        if root is not None:
            root.setExpanded(True)

    def _shortcuts(self):
        sc = [
            ("F2", self.rename_selected), ("F3", self.view_selected),
            ("F4", self.edit_selected), ("F5", self.copy_selected),
            ("F6", self.move_selected), ("F7", self.new_folder),
            ("F8", self.delete_selected), ("F9", self.search_here),
            # Windows 通用约定：Delete 到回收站，Shift+Delete 永久删除。
            ("Delete", self.delete_selected),
            ("Shift+Delete", self.purge_selected),
            ("Ctrl+C", self.clipboard_copy), ("Ctrl+X", self.clipboard_cut),
            ("Ctrl+V", self.paste_active), ("Ctrl+R", self.refresh_all),
            ("Ctrl+.", self.toggle_hidden), ("Ctrl+T", self.new_tab),
            # 单键字母让给「输入即搜索」：打标签改组合键 Alt+T；
            # 工具栏复制/移动按钮改用 Ctrl+D / Ctrl+M（F5/F6 保留给老用户）。
            ("Alt+T", self.popup_tag_menu),
            ("Ctrl+D", self.copy_selected), ("Ctrl+M", self.move_selected),
            ("Ctrl+W", self.close_tab),
            ("Alt+1", lambda: self._focus_pane(0)), ("Alt+2", lambda: self._focus_pane(1)),
            ("Ctrl+Q", self.toggle_quick_viewer), ("Ctrl+Shift+B", self.toggle_fav_tree),
            # Ctrl+F 与 F1/Ctrl+=/-/0 统一由 install_base_shortcuts 注册；
            # Ctrl+Z 撤销 / Ctrl+Y 重做（系统文件管理器习惯）。
            ("Shift+Tab", self._cycle_focus),
            ("Ctrl+Z", self.undo), ("Ctrl+Y", self.redo),
            ("F10", self.toggle_layout), ("Ctrl+E", self.same_folder),
            ("Ctrl+U", self.swap_panes),
            ("Ctrl+Tab", lambda: self._cycle_tab(1)),
            ("Ctrl+Shift+Tab", lambda: self._cycle_tab(-1)),
        ]
        for key, fn in sc:
            s = QShortcut(QKeySequence(key), self)
            s.activated.connect(fn)
        # Esc：仅在虚拟视图态返回原目录；输入框/弹窗有焦点时让给它们
        esc = QShortcut(QKeySequence(Qt.Key_Escape), self)
        esc.activated.connect(self.exit_virtual_view)
        install_base_shortcuts(self, {
            "F1": self.show_help,
            "Ctrl+F": self._focus_filter,
            "Ctrl+=": self.zoom_in,
            "Ctrl+-": self.zoom_out,
            "Ctrl+0": self.reset_zoom,
        })

    def exit_virtual_view(self):
        """Esc 返回：复用「T 快捷键」的输入框检测模式，避免抢走输入字符。"""
        from PySide6.QtWidgets import QPlainTextEdit, QTextEdit
        w = QApplication.focusWidget()
        if isinstance(w, (QLineEdit, QPlainTextEdit, QTextEdit)):
            return
        if QApplication.activePopupWidget() or QApplication.activeModalWidget():
            return
        pane = self.active_pane()
        if pane is not None and getattr(pane, "_virtual_name", ""):
            self.return_from_virtual(pane)

    def return_from_virtual(self, pane):
        """统一返回入口：面包屑末段 / 返回按钮 / Esc 全部等效。返回豁免锁定。"""
        target = getattr(pane, "_return_path", "") or pane.current_path()
        if not target or not os.path.isdir(target):
            target = os.path.expanduser("~")
        pane.navigate(target, bypass_lock=True)

    def _restore(self):
        panes_cfg = self.cfg.get("panes", config.load()["panes"])
        for i, pc in enumerate(panes_cfg[:2]):
            for t in pc.get("tabs", [{}]):
                self.panes[i].add_pane(t.get("path", os.path.expanduser("~")),
                                       lock=t.get("lock", ""),
                                       lock_root=t.get("lock_root", ""))
        single = self.cfg.get("single_pane", False)
        self.pane_r.setVisible(not single)
        if self.cfg.get("view_mode", VIEW_DETAIL) == VIEW_ICONS:
            self.set_view_mode(VIEW_ICONS)
        # 全局 QSS 只在 main() 应用一次（与 CommandMap / SSHMap 同约定）：
        # 构造期不得抢占 app.styleSheet，否则同进程混构会覆盖另两款主题。
        # 恢复标签自定义名与颜色
        panes_cfg = self.cfg.get("panes", [])
        for pi, pc in enumerate(panes_cfg[:2]):
            pt = self.panes[pi]
            for i, t in enumerate(pc.get("tabs", [])):
                if i < pt.count():
                    wd = pt.widget(i)
                    wd.custom_title = t.get("title", "")
                    wd.tab_color = t.get("color", "")
                    if wd.custom_title:
                        pre = "\U0001f512" if t.get("lock") else ""
                        pt.setTabText(i, pre + wd.custom_title)
                    if wd.tab_color:
                        pt.tabBar().bg[wd] = QColor(wd.tab_color)
        self.fs_tree.setVisible(self.cfg.get("fs_tree", False))
        # 目录树选中态：优先按存档路径恢复，路径失效则回退当前面板路径
        ui = self.cfg.get("ui")
        ui = ui if isinstance(ui, dict) else {}
        saved_fs = ui.get("fsSelected") or self.active_pane().current_path()
        if isinstance(saved_fs, str) and saved_fs and os.path.isdir(saved_fs):
            self.fs_tree.sync(saved_fs)
        self._sync_fav_menu()
        w = self.cfg.get("window", {})
        self.resize(w.get("w", 1280), w.get("h", 800))
        if w.get("maximized"):
            self.showMaximized()
        # 恢复分割条比例（左右栏 / 收藏树-树-面板）
        # 隐藏的收藏树会存档为 0，这是合法尺寸；旧版要求全部 > 0 会整组丢弃，
        # 导致隐藏收藏树后中间的目录树/面板比例重启即丢。
        cs = self.cfg.get("split_sizes")
        if (isinstance(cs, list) and len(cs) == 3 and sum(cs) > 0
                and all(isinstance(x, int) and x >= 0 for x in cs)):
            try:
                self.center_split.setSizes(cs)
            except Exception:
                pass
        else:
            # 首次运行无历史尺寸：收藏树默认隐藏时 QSplitter 会把它压到极小，
            # 需在显示时重新应用，见 _ensure_fav_tree_width。
            total = max(self.center_split.width(), 900)
            self._default_center_sizes = [180, 220, total - 400]
        ps = self.cfg.get("pane_sizes")
        if ps and len(ps) == 3:
            try:
                self.split.setSizes(ps)
            except Exception:
                pass

    def nativeEvent(self, eventType, message):
        """处理单实例唤起消息：用单例图标重设窗口，修复任务栏残留默认图标。"""
        if os.name == "nt" and bytes(eventType) == b"wm_generic" and message:
            try:
                import ctypes

                class _MSG(ctypes.Structure):
                    _fields_ = [("hwnd", ctypes.c_void_p),
                                ("message", ctypes.c_uint),
                                ("wParam", ctypes.c_size_t),
                                ("lParam", ctypes.c_ssize_t),
                                ("time", ctypes.c_ulong),
                                ("pt", ctypes.c_long * 2)]

                msg = ctypes.cast(message, ctypes.POINTER(_MSG)).contents
                if msg.message == _WM_REFRESH_ICON:
                    # 第二实例广播唤起：先恢复/前置窗口，再重设图标。
                    self.showNormal()
                    self.raise_()
                    self.activateWindow()
                    self.setWindowIcon(make_app_icon())
                    return True, 0
            except Exception:
                pass
        return super().nativeEvent(eventType, message)

    def closeEvent(self, ev):
        # 先取消后台任务再落盘：否则复制/删除/压缩可能在配置写完后继续改动
        # 标签或留下 .part；覆盖/重试询问最多等 180 秒也会把关窗卡住。
        self.op.cancel_all()
        for pt in self.panes:
            for i in range(pt.count()):
                pt.widget(i)._cancel_smart()
        for dlg in self.findChildren(QDialog):
            task = getattr(dlg, "task", None)
            if task is not None and hasattr(task, "cancelled"):
                task.cancelled.set()
        self.save_tabs()
        # 左侧两棵树的选中/展开态写入共享 cfg，随后统一原子落盘
        self.fav_tree.store_state()
        ui = self.cfg.get("ui")
        if not isinstance(ui, dict):
            ui = {}
            self.cfg["ui"] = ui
        ui["fsSelected"] = self.active_pane().current_path()
        self.cfg["single_pane"] = not self.pane_r.isVisible()
        self.cfg["window"] = {"w": self.width(), "h": self.height(),
                              "maximized": self.isMaximized()}
        self.cfg["split_sizes"] = list(self.center_split.sizes())
        self.cfg["pane_sizes"] = list(self.split.sizes())
        config.save(self.cfg)
        self._watch_timer.stop()
        for p in list(self._dir_watcher.directories()):
            self._dir_watcher.removePath(p)
        if self._open_toast is not None:   # 顶层浮层无父，主窗口关闭时显式收掉
            self._open_toast.close()
        super().closeEvent(ev)

    # ---- 面板定位 --------------------------------------------------------
    def _pane_tabs(self, pane):
        """页面控件的 parent 是 QTabWidget 内部的堆栈，需向上遍历找所属标签容器。"""
        w = pane.parentWidget() if pane else None
        while w is not None and not isinstance(w, PaneTabs):
            w = w.parentWidget()
        return w

    @staticmethod
    def _norm_active_idx(value):
        """active_pane 的最后一道防线：非整数/越界一律回落到 0。"""
        try:
            idx = int(value)
        except (TypeError, ValueError):
            return 0
        return idx if isinstance(idx, int) and 0 <= idx < 2 else 0

    def active_pane(self):
        """活动面板：跟踪最后一次点选的面板（按钮/菜单操作也指向它）。"""
        pt = self.panes[self._norm_active_idx(self._active_idx)]
        if not pt.isVisible():
            pt = self.panes[0]
        return pt.current_pane()

    def inactive_pane(self):
        act = self.active_pane()
        for pt in self.panes:
            if pt.isVisible():
                pane = pt.current_pane()
                if pane is not act:
                    return pane
        return None

    def _focus_pane(self, i):
        pt = self.panes[i]
        if pt.isVisible():
            # 图标视图下当前视图是 icons，table 是隐藏控件；硬编码 .table
            # 会把焦点设到看不见的地方，Alt+1/2 表现为失效。
            pt.current_pane()._cur_view().setFocus()

    def _cycle_focus(self):
        """Shift+Tab：文件列表 → 目录树 → 命令行循环切焦点。"""
        pane = self.active_pane()
        if self.fs_tree.isVisible() and self.fs_tree.tree.hasFocus():
            self.cmd.setFocus()
        elif pane._cur_view().hasFocus() and self.fs_tree.isVisible():
            self.fs_tree.tree.setFocus()
        else:
            pane._cur_view().setFocus()

    def _focus_filter(self):
        pane = self.active_pane()
        if getattr(pane, "_virtual_name", ""):
            # 虚拟视图下 filter_edit 被禁用，硬聚焦没有任何反馈；改开搜索
            # 对话框，并明确告知返回目录后可继续用面板过滤。
            self.search_here()
            self._set_status("虚拟视图不支持面板过滤，已打开搜索对话框；按 Esc 返回目录后可过滤")
            return
        pane.filter_edit.setFocus()

    def _cycle_tab(self, delta):
        act = self.active_pane()
        pt = self._pane_tabs(act)
        if pt and pt.count() > 1:
            pt.setCurrentIndex((pt.currentIndex() + delta) % pt.count())

    def eventFilter(self, obj, ev):
        """命令行历史：↑/↓ 翻历史。"""
        from PySide6.QtCore import QEvent
        if obj is self.cmd and ev.type() == QEvent.KeyPress:
            if ev.key() == Qt.Key_Up and self._cmd_history:
                self._cmd_hpos = max(0, (self._cmd_hpos if self._cmd_hpos >= 0
                                         else len(self._cmd_history)) - 1)
                self.cmd.setText(self._cmd_history[self._cmd_hpos])
                return True
            if ev.key() == Qt.Key_Down and self._cmd_history:
                self._cmd_hpos = min(len(self._cmd_history), self._cmd_hpos + 1)
                self.cmd.setText(self._cmd_history[self._cmd_hpos]
                                 if self._cmd_hpos < len(self._cmd_history) else "")
                return True
        return super().eventFilter(obj, ev)

    # ---- 操作入口（F 键 / 菜单 / 右键共用）---------------------------------
    def on_activate(self, entry, pane=None):
        """打开条目：优先在【来源面板】导航（pane 由信号携带），
        避免双击瞬间焦点未切换时打开到对侧。"""
        pane = pane or self.active_pane()
        if entry.is_dir:
            pane.navigate(entry.path)
        else:
            self._shell_open(entry.path)

    def _shell_open(self, path):
        """双击/回车/右键「打开」的文件分支。

        先让出一帧显示 toast，再同步执行 open_target：ShellExecute/DDE 握手
        会堵住 Qt 事件循环 1~2s，不先绘制反馈就会像没点中。打开本身仍在
        主线程（本轮不改架构），返回值语义保持 None。
        """
        link = tags.link_by_path(self.cfg, path)
        if link:
            target = str(link.get("url") or "")
            name = str(link.get("name") or os.path.basename(path))
        else:
            target = path
            name = os.path.basename(path)
            if config.add_recent(self.cfg, path):   # 最近文档：只记真实文件
                self._queue_recent_refresh()
        token = self._toast_begin(name, QCursor.pos())

        def do_open():
            try:
                err = open_target(target)
            except Exception as exc:          # open_target 通常返回文本，这里兜底
                err = str(exc)
            self._toast_finish(token, err, name)
            if err:
                QMessageBox.warning(self, "打开失败", err)

        QTimer.singleShot(30, do_open)

    def copy_selected(self):
        pane = self.active_pane()
        dst = self.inactive_pane()
        sel = pane.selected_entries()
        if not sel or not dst or not dst.current_path():
            return
        srcs = [e.path for e in sel]
        task = self.op.run_copy(srcs, dst.current_path(), mode="copy",
                                moved_cb=_path_change_cb(self))
        if task is not None:
            task.sig.finished.connect(
                lambda *_: (_flush_pending_tags(self), pane.refresh(), dst.refresh()))

    def move_selected(self):
        pane = self.active_pane()
        dst = self.inactive_pane()
        sel = pane.selected_entries()
        if not sel or not dst or not dst.current_path():
            return
        srcs = [e.path for e in sel]
        task = self.op.run_copy(srcs, dst.current_path(), mode="move",
                                moved_cb=_path_change_cb(self))
        if task is not None:
            task.sig.finished.connect(
                lambda *_: (_flush_pending_tags(self), pane.refresh(), dst.refresh()))

    def _delete_focus_ok(self):
        """Delete/Shift+Delete 是窗口级快捷键：焦点在文本/富文本输入框时应让
        Delete 正常编辑文本，而不是弹文件删除确认。仅在文件视图有焦点时删除。"""
        from PySide6.QtWidgets import QPlainTextEdit, QTextEdit
        try:
            w = QApplication.focusWidget()
        except Exception:
            return True
        if w is None:
            return True
        # 命令行/过滤框/路径框/只读富文本预览里按 Delete 都属于文本编辑
        if isinstance(w, (QLineEdit, QTextEdit, QPlainTextEdit)):
            return False
        parent = w.parent() if hasattr(w, "parent") else None
        if parent is not None and isinstance(parent, (QLineEdit, QTextEdit, QPlainTextEdit)):
            return False
        return True

    def delete_selected(self):
        if not self._delete_focus_ok():
            return
        pane = self.active_pane()
        sel = pane.selected_entries()
        if not sel:
            return
        names = "、".join(e.name for e in sel[:5])
        more = "" if len(sel) <= 5 else " 等 %d 项" % len(sel)
        box = QMessageBox(self)
        box.setWindowTitle("删除确认")
        box.setText("把 %s%s 移入回收站？\n（Shift+Delete 可永久删除，不进回收站）" % (names, more))
        yes = box.addButton("移入回收站", QMessageBox.AcceptRole)
        box.addButton("取消", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is not yes:
            return
        # SHFileOperationW 可能长时间阻塞（十万文件的目录尤其明显），必须与
        # purge 一样走 DeleteTask 后台任务，不能占 UI 线程。进度/错误由
        # OpRunner 的非模态进度框统一呈现，成功后逐项清理标签/链接并刷新。
        task = self.op.run_delete([e.path for e in sel])
        _cb = _path_change_cb(self)
        deleted = []
        task.sig.file_done.connect(lambda p, cb=_cb, acc=deleted: (
            cb(p, None), acc.append(p)))
        def _delete_done(*_):
            _flush_pending_tags(self)
            pane.refresh()
            if deleted:
                _push_undo_safe(self, UndoEntry(
                    DELETE, "删除 %d 项" % len(deleted),
                    {"paths": list(deleted)}))
        task.sig.finished.connect(_delete_done)

    def purge_selected(self):
        """Shift+Delete：永久删除（不可恢复）。必须二次强确认。"""
        if not self._delete_focus_ok():
            return
        pane = self.active_pane()
        sel = pane.selected_entries()
        if not sel:
            return
        names = "、".join(e.name for e in sel[:5])
        more = "" if len(sel) <= 5 else " 等 %d 项" % len(sel)
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("永久删除（不可恢复）")
        box.setText("永久删除 %s%s？" % (names, more))
        box.setInformativeText("此操作不进回收站，无法撤销！确定要继续吗？")
        yes = box.addButton("永久删除", QMessageBox.AcceptRole)
        cancel = box.addButton("取消", QMessageBox.RejectRole)
        box.setDefaultButton(cancel)
        box.exec()
        if box.clickedButton() is not yes:
            return
        task = self.op.run_purge([e.path for e in sel])
        _cb = _path_change_cb(self)
        task.sig.file_done.connect(lambda p, cb=_cb: cb(p, None))
        task.sig.finished.connect(
            lambda *_: (_flush_pending_tags(self), pane.refresh()))

    def rename_selected(self):
        """F2 单文件改名：对话框入口，落盘统一走 rename_entry。"""
        pane = self.active_pane()
        e = pane.current_entry()
        if not e:
            return
        new, ok = QInputDialog.getText(self, "重命名", "新名称：", text=e.name)
        if not ok:
            return
        self.rename_entry(e, new, pane=pane)

    def rename_entry(self, e, new_name, pane=None):
        """单文件改名落盘：F2 对话框与内联慢双击共用同一校验/任务链。"""
        if e is None:
            return
        pane = pane or self.active_pane()
        name = (new_name or "").strip()
        if not name or name == e.name:
            return
        from .dialogs import _bad_rename
        from .operations import RenameTask
        from .progress import ProgressDialog
        if _bad_rename(name):
            QMessageBox.warning(self, "重命名失败",
                                "名称不能是 . / ..，也不能包含路径分隔符。")
            return
        dst = os.path.join(os.path.dirname(e.path), name)
        # Windows 大小写不敏感：仅改大小写视为同一路径，必须放行
        same_path = os.path.normcase(os.path.abspath(dst)) == \
            os.path.normcase(os.path.abspath(e.path))
        if os.path.lexists(dst) and not same_path:
            QMessageBox.warning(self, "重命名失败", "目标已存在：" + name)
            return
        task = RenameTask([(e.path, dst, e.name)])
        if hasattr(task, "set_interactive"):
            task.set_interactive(True)
        renamed = []
        task.sig.moved.connect(self._on_paths_moved)
        task.sig.moved.connect(
            lambda old, new, acc=renamed: acc.append((old, new)))
        dlg = ProgressDialog(self, task, title="重命名")
        task.sig.progress.connect(dlg.set_progress)
        task.sig.file_done.connect(dlg.add_log)
        if hasattr(task.sig, "error") and hasattr(dlg, "on_error"):
            task.sig.error.connect(dlg.on_error)
        if hasattr(task.sig, "status") and hasattr(dlg, "set_status"):
            task.sig.status.connect(dlg.set_status)
        task.sig.finished.connect(dlg.on_finished)
        task.sig.finished.connect(dlg.close)
        def _rename_done(*_):
            pane.refresh()
            if renamed:
                _push_undo_safe(self, UndoEntry(
                    RENAME, "重命名 %d 项" % len(renamed),
                    {"pairs": list(renamed)}))
        task.sig.finished.connect(_rename_done)
        dlg.show()
        QThreadPool.globalInstance().start(task)

    def new_folder(self):
        pane = self.active_pane()
        base = pane.current_path()
        if not base:
            return
        name, ok = QInputDialog.getText(self, "新建文件夹", "名称：", text="新建文件夹")
        if not ok or not name.strip():
            return
        created = os.path.join(base, name.strip())
        try:
            os.mkdir(created)
        except OSError as exc:
            QMessageBox.warning(self, "新建失败", str(exc))
            return
        _push_undo_safe(self, UndoEntry(
            MKDIR, "新建文件夹", {"paths": [created]}))
        pane.refresh()

    def _fill_new_file_menu(self, menu):
        """清空并重建「新建文件」子菜单：每次弹出都重新读取配置 + 系统注册。

        由 aboutToShow 驱动，保证不是窗口构造时一次性快照：用户在使用中
        装了带 ShellNew 的软件或改了 filemap.json，下一次展开即可见。
        """
        if menu is None:
            return
        menu.clear()
        for spec in self.new_file_types():
            menu.addAction(spec[0],
                           lambda _checked=False, s=tuple(spec): self.new_file(s))

    def new_file_types(self):
        """右键「新建」子菜单的文件类型：[(label, ext, template), ...]。

        配置类型在前；开启 sync_system_new 时追加 Windows 系统右键「新建」
        注册的类型（系统模板/空文件，跳过需要启动外部程序的 Command/Handler）。
        按小写扩展名去重，避免系统的 .md 与配置里的 Markdown 重复。
        """
        raw = getattr(self, "cfg", {}).get("new_file_types")
        if not isinstance(raw, list) or not raw:
            raw = config.DEFAULTS.get("new_file_types", [])
        out = []
        seen = set()
        for item in raw:
            if not isinstance(item, dict):
                continue
            label = str(item.get("label") or "").strip()
            if not label:
                continue
            ext = str(item.get("ext") or "").strip().lstrip(".")
            tpl = item.get("template", "")
            out.append((label, ext, tpl if isinstance(tpl, str) else ""))
            seen.add(ext.lower())
        if getattr(self, "cfg", {}).get("sync_system_new", True):
            try:
                for label, ext, tpl in shellnew.discover_types():
                    if ext.lower() in seen:
                        continue
                    seen.add(ext.lower())
                    out.append((label, ext, tpl))
            except Exception:
                pass
        return out

    def new_file(self, spec):
        """在活动面板当前目录新建指定类型文件：spec=(label, ext, template)。

        命名沿用系统习惯「新建<类型>.<ext>」，重名补 (2)/(3)；建完即选中并
        进入重命名，且记入撤销栈（撤销只删内容仍与创建时一致的文件）。
        """
        if not isinstance(spec, (tuple, list)) or len(spec) < 2:
            return
        label = str(spec[0] or "").strip()
        if not label:
            return
        ext = str(spec[1] or "").strip().lstrip(".")
        template = spec[2] if len(spec) > 2 else ""
        # 系统 ShellNew 模板是二进制（字节），自定义类型的模板是文本。
        if not isinstance(template, (str, bytes)):
            template = ""

        pane = self.active_pane()
        base = pane.current_path()
        if not base or not os.path.isdir(base):
            self._set_status("当前目录不可用，无法新建文件", warning=True)
            return
        stem = label if label.startswith("新建") else "新建" + label
        stem = stem.replace("/", "_").replace("\\", "_")
        fname = stem + ("." + ext if ext else "")
        created = os.path.join(base, fname)
        n = 2
        while os.path.lexists(created):
            fname = "%s (%d)%s" % (stem, n, "." + ext if ext else "")
            created = os.path.join(base, fname)
            n += 1
        try:
            # x 模式：独占创建，绝不覆盖已有文件（并发下也不会踩踏）。
            # 二进制系统模板走 xb，文本模板走 x（UTF-8、不转换换行）。
            if isinstance(template, bytes):
                with open(created, "xb") as f:
                    f.write(template)
            else:
                with open(created, "x", encoding="utf-8", newline="") as f:
                    f.write(template)
        except OSError as exc:
            QMessageBox.warning(self, "新建失败", str(exc))
            return

        _push_undo_safe(self, UndoEntry(
            TOUCH, "新建文件 " + fname,
            {"items": [{"path": created, "content": template}]}))
        pane.refresh()
        self._set_status("已新建：" + created)
        # 建完即选中并进入重命名；编辑器异常不影响文件已创建。
        try:
            entry = next((x for x in pane.model.entries if x.path == created), None)
            if entry is None:
                return
            pane.select_single(entry)
            idx = pane.proxy.mapFromSource(
                pane.model.index(pane.model.entries.index(entry), 0))
            if idx.isValid() and idx.flags() & Qt.ItemIsEditable:
                pane._cur_view().edit(idx)
        except Exception:
            pass

    def view_selected(self):
        self.view_entry(self.active_pane().current_entry())

    def view_entry(self, entry):
        """F3 / 右键「查看」统一入口：文件进只读查看器，目录进快速查看面板。

        两者都记入「最近文档」；目录沿用现有快速查看面板的只读信息展示，
        不另开顶层窗口，也不改双击/打开路由。
        """
        if entry is None:
            return
        if config.add_recent(self.cfg, entry.path):   # 内部只收真实文件，目录自动跳过
            self._queue_recent_refresh()
        if entry.is_dir:
            self.quick_viewer.setVisible(True)
            self.quick_viewer.show_entry(entry)
            self._set_status("查看文件夹：" + entry.path)
            return
        ViewerDialog(entry.path, self).show()
        self._set_status("查看：" + entry.path)

    def edit_selected(self):
        e = self.active_pane().current_entry()
        if e and not e.is_dir:
            self._shell_open(e.path)   # 用系统默认编辑器（记事本/VSCode 等关联）

    def _forget_search_dialog(self, dlg):
        """撤掉已关闭/已销毁搜索对话框的强引用（每次 F9 不再永久留一份）。"""
        dialogs = getattr(self, "_search_dialogs", None)
        if dialogs is not None:
            dialogs[:] = [d for d in dialogs if d is not dlg]
        if getattr(self, "_search_dialog", None) is dlg:
            self._search_dialog = None

    def search_here(self):
        """独立搜索窗口：搜索是临时操作，不占用活动面板，搜索期间照常浏览。

        支持名称子串、fnmatch 通配符（*.py）与 ext:/size:/date:/type:/tag:/正则/
        条件语法；有停止按钮、两列结果（文件 + 所在目录），并遵循"显示隐藏"。
        """
        pane = self.active_pane()
        root = pane.current_path()
        if not root:
            return
        old = getattr(self, "_search_dialog", None)
        if old is not None:
            try:
                old.close()
            except RuntimeError:
                pass
        dlg = SearchDialog(root, pane.model.show_hidden, self)
        dlg.cfg = self.cfg                # tag: 条件读取当前标签定义
        dlg.result_opened.connect(self._reveal)
        dlg.btn_smart.clicked.connect(
            lambda: self._save_search_as_smart(dlg))
        # 保活到搜索结束：后台线程可能仍在 emit，提前释放引用会有竞态
        if not hasattr(self, "_search_dialogs"):
            self._search_dialogs = []
        self._search_dialogs.append(dlg)
        self._search_dialog = dlg
        # 关闭(finished)/销毁时撤引用；搜索进行中仍由列表保活，closeEvent 负责
        # 取消后台任务并断信号，不会在销毁后回投到已删控件。
        dlg.finished.connect(lambda *_: self._forget_search_dialog(dlg))
        dlg.destroyed.connect(lambda *_: self._forget_search_dialog(dlg))
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _reveal(self, path):
        """在活动面板中定位到搜索结果：文件则进入其目录并选中。

        目录扫描是异步的，300ms 定时器在大目录下会静默失效；改为监听
        model.loaded，在扫描完成后按「当前视图自己的代理」映射并高亮，
        详细列表与大图标两种视图都能正确定位。
        """
        pane = self.active_pane()
        if os.path.isdir(path):
            pane.navigate(path)
            return

        def select():
            view = pane._cur_view()
            proxy = view.model()
            for r, e in enumerate(pane.model.entries):
                if e.path != path:
                    continue
                src = pane.model.index(r, 0)
                idx = proxy.mapFromSource(src) if hasattr(proxy, "mapFromSource") else src
                if hasattr(view, "selectRow"):
                    view.selectRow(idx.row())
                view.setCurrentIndex(idx)
                view.scrollTo(idx)
                return True
            return False

        def on_loaded(_loaded_path):
            try:
                pane.model.loaded.disconnect(on_loaded)
            except (RuntimeError, TypeError):
                pass
            select()

        pane.model.loaded.connect(on_loaded)
        pane.navigate(os.path.dirname(path))
        # 已经在目标目录且条目已加载时立即定位，避免等不到新的 loaded 信号。
        target = os.path.normcase(os.path.abspath(os.path.dirname(path)))
        if pane.model.path and os.path.normcase(os.path.abspath(pane.model.path)) == target:
            select()

    def _save_search_as_smart(self, dlg):
        """把独立搜索框的范围与条件保存为智能文件夹（不打断当前搜索）。"""
        sf = {"name": dlg.input.text().strip() or "搜索",
              "scope": dlg.root,
              "query": dlg.input.text().strip()}
        self.fav_tree._smart_dialog(prefill=sf)

    # ---- 剪贴板（内部 clip + 系统剪贴板双向同步）-----------------------------
    def clipboard_copy(self):
        sel = self.active_pane().selected_entries()
        if sel:
            self.clip = [e.path for e in sel]
            self.clip_mode = "copy"
            # 同时写系统剪贴板：外部程序（资源管理器/Outlook）可直接 Ctrl+V。
            # 剪切写到外部也是复制语义，绝不删源文件。
            _write_system_clipboard(self.clip)
            self._set_status("已复制 %d 项（Ctrl+V 可粘贴到 FileMap 或外部）" % len(self.clip))

    def clipboard_cut(self):
        sel = self.active_pane().selected_entries()
        if sel:
            self.clip = [e.path for e in sel]
            self.clip_mode = "cut"
            _write_system_clipboard(self.clip)
            self._set_status("已剪切 %d 项（Ctrl+V 粘贴到 FileMap 会移动，外部为复制）" % len(self.clip))

    def paste_active(self):
        self.paste_into_pane(self.active_pane())

    def paste_into_pane(self, pane=None):
        pane = pane or self.active_pane()
        # 系统剪贴板被外部程序覆盖时，以系统剪贴板的文件为准（外部 → FileMap）。
        # 只对完整初始化的真实窗口生效；回归垫片（SimpleNamespace）没有 undo_stack，
        # 保持原有内部 clip 行为，避免测试剪贴板串扰。
        if hasattr(self, "undo_stack"):
            sys_paths = _system_clipboard_paths()
            sys_sig = _paths_signature(sys_paths)
            if sys_paths and sys_sig != _paths_signature(getattr(self, "clip", None)):
                self.clip = sys_paths
                self.clip_mode = "copy"
        if not self.clip or not pane.current_path():
            return
        dst_dir = os.path.abspath(pane.current_path())
        dst = os.path.normcase(dst_dir)
        cutting = self.clip_mode == "cut"
        srcs = []
        for p in self.clip:
            src = os.path.abspath(p)
            if not os.path.exists(src):
                continue
            nsrc = os.path.normcase(src)
            # 剪切不能原地粘贴；复制允许粘回源目录，同名自动生成 copy N 备份。
            # 但复制/移动进源目录的子目录仍必须拒绝——os.walk 会追上新目录，
            # 形成无限递归。
            if nsrc == dst or (cutting and
                               os.path.normcase(os.path.dirname(src)) == dst):
                continue
            if dst.startswith(nsrc.rstrip(os.sep) + os.sep):
                continue
            srcs.append(src)
        if not srcs:
            self._set_status("粘贴：目标与源相同、位于源目录内或无有效项")
            return
        cut_paths = list(self.clip) if cutting else []
        moved_pairs = []          # (src, dst) 实际移动成功，撤销/重做用
        copied_pairs = []         # (src, dst) 实际复制成功（含 copy N 改名）
        task = self.op.run_copy(
            srcs, dst_dir,
            mode="move" if cutting else "copy",
            moved_cb=_path_change_cb(self),
            policy="ask" if cutting else "backup",
            copied_cb=(lambda s, d, acc=copied_pairs: acc.append((s, d)))
            if not cutting else None,
            moved_collect=moved_pairs)
        if task is not None:
            # 只清真正移动成功的路径：冲突跳过 / 预先过滤掉的项必须留在剪切板。
            moved = set()
            sig = getattr(task, "sig", None)
            has_moved = hasattr(sig, "moved")
            if has_moved:
                task.sig.moved.connect(
                    lambda old, _new, acc=moved: acc.add(
                        os.path.normcase(os.path.abspath(old))))

            def _done(had_error, cut=cut_paths, cp=copied_pairs,
                      mv=moved_pairs, cutting=cutting):
                _flush_pending_tags(self)
                pane.refresh()
                # 记录一条撤销：移动用 moved 对，复制用 copied 对。
                if cutting and mv:
                    _push_undo_safe(self, UndoEntry(
                        MOVE, "移动 %d 项" % len(mv), {"pairs": list(mv)}))
                elif not cutting and cp:
                    _push_undo_safe(self, UndoEntry(
                        COPY, "复制 %d 项" % len(cp), {"pairs": list(cp)}))
                if not cut:
                    return
                if had_error:
                    # 全跳过/失败时不能把剪切列表丢掉，否则用户无法重试。
                    self._set_status("移动有错误，已保留剪切列表便于重试")
                    return
                old_clip = list(self.clip)
                if has_moved:
                    left = [p for p in old_clip
                            if os.path.normcase(os.path.abspath(p)) not in moved]
                else:
                    # 兼容只有 finished 信号的假任务（回归垫片）
                    left = [p for p in old_clip if p not in cut]
                self.clip = left
                if len(left) == len(old_clip):
                    self._set_status("没有项目实际移动，剪切列表已保留")
                    return
                if not self.clip:
                    self.clip_mode = "copy"
            task.sig.finished.connect(_done)

    def drop_paths(self, paths, dst_dir, mode="move"):
        """文件拖放落点：复用复制/移动队列，拒绝自嵌套与无意义的同目录操作。"""
        if not paths or not dst_dir:
            return
        dst_dir = os.path.abspath(dst_dir)
        dst = os.path.normcase(dst_dir)
        srcs = []
        for p in paths:
            src = os.path.abspath(p)
            if not os.path.exists(src):
                continue
            nsrc = os.path.normcase(src)
            # 拖到自己所在目录没有意义；复制/移动进自己的子目录都会把目录套进
            # 自身——copy 模式 os.walk 会在惰性遍历中追上新目录，形成无限递归。
            if nsrc == dst or os.path.normcase(os.path.dirname(src)) == dst:
                continue
            if dst.startswith(nsrc.rstrip(os.sep) + os.sep):
                continue
            srcs.append(src)
        if not srcs:
            self._set_status("拖放：目标与源相同或无有效项")
            return
        moved_pairs = []
        copied_pairs = []
        task = self.op.run_copy(
            srcs, dst_dir, mode=mode,
            moved_cb=_path_change_cb(self),
            moved_collect=moved_pairs,
            copied_cb=(lambda s, d, acc=copied_pairs: acc.append((s, d)))
            if mode == "copy" else None)
        self._set_status("拖放%s %d 项 → %s"
                              % ("移动" if mode == "move" else "复制",
                                 len(srcs), dst_dir))
        if task is not None:
            def _refresh_all(*_):
                _flush_pending_tags(self)
                if mode == "move" and moved_pairs:
                    _push_undo_safe(self, UndoEntry(
                        MOVE, "移动 %d 项" % len(moved_pairs),
                        {"pairs": list(moved_pairs)}))
                elif mode == "copy" and copied_pairs:
                    _push_undo_safe(self, UndoEntry(
                        COPY, "复制 %d 项" % len(copied_pairs),
                        {"pairs": list(copied_pairs)}))
                for pt in self.panes:
                    if pt.isVisible():
                        p = pt.current_pane()
                        if p is not None:
                            p.refresh()
            task.sig.finished.connect(_refresh_all)

    # ---- 布局 / 视图 ------------------------------------------------------
    def _status_menu(self, pos):
        """状态栏右键：一站式视图开关（FC UiStatusBar）。"""
        m = QMenu(self)
        a_hid = m.addAction("显示隐藏文件")
        a_hid.setCheckable(True)
        a_hid.setChecked(self.cfg.get("show_hidden", False))
        a_hid.triggered.connect(self.toggle_hidden)
        a_dual = m.addAction("双面板模式")
        a_dual.setCheckable(True)
        a_dual.setChecked(not self.cfg.get("single_pane", False))
        a_dual.triggered.connect(self.toggle_layout)
        a_tree = m.addAction("文件系统树")
        a_tree.setCheckable(True)
        a_tree.setChecked(self.fs_tree.isVisible())
        a_tree.triggered.connect(self.toggle_tree)
        a_fav = m.addAction("收藏树")
        a_fav.setCheckable(True)
        a_fav.setChecked(self.fav_tree.isVisible())
        a_fav.triggered.connect(self.toggle_fav_tree)
        a_qv = m.addAction("快速查看面板")
        a_qv.setCheckable(True)
        a_qv.setChecked(self.quick_viewer.isVisible())
        a_qv.triggered.connect(self.toggle_quick_viewer)
        m.addSeparator()
        m.addAction("单面板/双面板切换 (F10)", self.toggle_layout)
        m.exec(self.statusBar().mapToGlobal(pos))

    def toggle_layout(self):
        vis = not self.pane_r.isVisible()
        self.pane_r.setVisible(vis)
        self.cfg["single_pane"] = not vis
        self._sync_dir_watch()           # 整栏隐藏/显示后重算前台监听

    def toggle_hidden(self):
        on = not self.cfg.get("show_hidden", False)
        self.cfg["show_hidden"] = on
        for pt in self.panes:
            for i in range(pt.count()):
                pt.widget(i).model.set_show_hidden(on)
        self._set_status("已%s显示隐藏文件" % ("" if on else "取消"))

    def refresh_all(self):
        for pt in self.panes:
            for i in range(pt.count()):
                pt.widget(i).refresh()

    def new_tab(self):
        act = self.active_pane()
        pt = self._pane_tabs(act)
        if pt:
            pt.new_tab()

    def close_tab(self):
        # QTabWidget.hasFocus() 只看自身；焦点实际在内部 QTableView/QListView
        # 上时恒为 False，Ctrl+W 因此永不生效。与 _cycle_tab 同口径按活动面板找。
        pt = self._pane_tabs(self.active_pane())
        if pt is not None:
            pt._close_tab(pt.currentIndex())

    def add_favorite(self):
        pane = self.active_pane()
        path = pane.current_path()
        if not path:
            return
        name, ok = QInputDialog.getText(self, "添加收藏", "名称：", text=os.path.basename(path))
        if not ok or not name.strip():
            return
        key = os.path.normcase(os.path.abspath(path))
        for fav in self.cfg.get("favorites", []):
            if isinstance(fav, dict) and fav.get("path") and \
                    os.path.normcase(os.path.abspath(str(fav["path"]))) == key:
                self._set_status("该目录已在收藏中，未重复添加")
                return
        self.cfg.setdefault("favorites", []).append({"name": name.strip(), "path": path})
        config.save(self.cfg)
        # 新增收藏必须同步刷新收藏树：fav_tree 内部维护自己的 QTreeWidgetItem，
        # 只重建收藏栏/菜单时树看不到新项（新增只在收藏栏出现，树里始终没有）。
        self.fav_tree.reload()
        self._rebuild_fav_bar()
        self._sync_fav_menu()

    # ---- 收藏导航统一入口 ---------------------------------------------------
    def navigate_favorite(self, path, name=None):
        """收藏栏/收藏树点击的统一导航：先激活目标面板（描边高亮），再切目录。

        原来直接 active_pane().navigate(path)：数据确实切了，但活动面板的
        「激活边框」只在点面板内部时才更新，从收藏点击进去时边框还停在旧面板，
        用户看着没边框的那一栏，以为"点了没反应"。
        """
        raw = str(path or "").strip()
        if not raw:
            return
        if not name:
            # 收藏树只发路径信号：按路径反查名称（含收藏集），供下面判定特殊目录兜底
            for fav in self.cfg.get("favorites", []):
                if isinstance(fav, dict) and fav.get("path") == raw:
                    name = fav.get("name")
                    break
            if not name:
                for items in self.cfg.get("fav_sets", {}).values():
                    for fav in items:
                        if isinstance(fav, dict) and fav.get("path") == raw:
                            name = fav.get("name")
                            break
        path = os.path.normpath(os.path.expandvars(os.path.expanduser(raw)))
        # 用户换机器/换账户后配置里的 home 路径可能失效：已知的特殊目录
        # 按收藏项名称用当前系统的真实位置兜底，避免"收藏点了完全没反应"。
        if not os.path.isdir(path) and name:
            for label, env in (("桌面", "Desktop"), ("下载", "Downloads"), ("文档", "Documents"),
                               ("图片", "Pictures"), ("音乐", "Music"), ("视频", "Videos")):
                if label in str(name):
                    alt = os.path.normpath(os.path.expanduser("~/" + env))
                    if os.path.isdir(alt):
                        path = alt
                        break
        pane = self.active_pane()
        if not os.path.isdir(path):
            self._set_status("收藏路径不存在：%s" % raw)
            self.st_label.setToolTip(raw)
            return
        self._pane_focused(pane)     # 描边高亮 + 共享树同步到目标面板
        pane.navigate(path)

    # ---- 动作工具栏（Actions toolbar）与面板开关 ----------------------------
    def _build_actions_toolbar(self):
        """高频动作栏：只放每天要点的操作，图标统一走 icons 工厂。

        早期版本用 emoji + 「视图切换」占位，真正高频的复制/移动/打标签
        反而要进右键菜单；这里把它们提到一级，视图切换留在菜单/面板内。
        """
        tb = QToolBar("动作")
        tb.setObjectName("actionsBar")
        tb.setMovable(False)
        for ic, tip, fn in (
                ("view", "查看/打开选中项 (F3)", self.on_activate_current),
                ("folder_new", "新建文件夹 (F7)", self.new_folder),
                ("copy", "复制 (F5 / Ctrl+D)", self.copy_selected),
                ("move", "移动到对侧 (F6 / Ctrl+M)", self.move_selected),
                ("tag", "打标签 (Alt+T)", self.popup_tag_menu),
                ("trash", "删除到回收站 (F8 / Delete)", self.delete_selected),
                ("search", "搜索 (F9)", self.search_here),
                ("refresh", "刷新 (Ctrl+R)", self.refresh_all)):
            b = QPushButton(icons.icon(ic), "")
            b.setObjectName("act:" + ic)
            b.setFlat(True)
            b.setToolTip(tip)
            b.setIconSize(QSize(18, 18))
            b.setFixedWidth(34)
            b.clicked.connect(fn)
            tb.addWidget(b)
        self.addToolBar(tb)

    def on_activate_current(self):
        e = self.active_pane().current_entry()
        if e:
            self.on_activate(e)

    def set_theme(self, name):
        if name not in ("dark", "light"):
            return
        self.cfg["theme"] = name
        self._persist_access_state()
        apply_theme(QApplication.instance(), name, self.ui_font_scale)
        self._refresh_theme_icons()

    def _refresh_theme_icons(self):
        """主题切换后重设已创建的 QIcon（清缓存不会自动刷新已 setIcon 的控件）。"""
        for btn in self.findChildren(QPushButton):
            name = btn.objectName() or ""
            if name.startswith("act:"):
                btn.setIcon(icons.icon(name[4:]))
        if hasattr(self, "fav_bar"):
            self._rebuild_fav_bar()
        self.update()

    def zoom_in(self):
        self._set_font_scale(self.ui_font_scale + 1)

    def zoom_out(self):
        self._set_font_scale(self.ui_font_scale - 1)

    def reset_zoom(self):
        self._set_font_scale(0)

    def _set_font_scale(self, value):
        self.ui_font_scale = clamp_font_scale(value)
        self._persist_access_state()
        apply_theme(QApplication.instance(), self.cfg.get("theme", "dark"),
                    self.ui_font_scale)

    def _persist_access_state(self):
        ui = self.cfg.get("ui") if isinstance(self.cfg.get("ui"), dict) else {}
        ui["fontScale"] = self.ui_font_scale
        self.cfg["ui"] = ui
        config.save(self.cfg)

    def _build_mid_ops(self):
        """双栏中间的操作栏（FreeCommander 需求：两栏间直接操作）。"""
        from .fsmodel import sys_icon
        w = QWidget()
        w.setObjectName("midOps")
        w.setContextMenuPolicy(Qt.CustomContextMenu)
        w.customContextMenuRequested.connect(lambda *_: self._splitter_menu())
        v = QVBoxLayout(w)
        v.setContentsMargins(2, 8, 2, 8)
        v.setSpacing(4)
        v.addStretch(1)
        # 只保留双边操作：复制到对侧 / 移动到对侧
        for tip, ic, fn in (("复制到对侧 (F5)", "copy", self.copy_selected),
                            ("移动到对侧 (F6)", "move", self.move_selected)):
            b = QPushButton(icons.icon(ic), "")
            b.setToolTip(tip)
            b.setFixedSize(36, 30)
            b.setIconSize(QSize(18, 18))
            b.clicked.connect(fn)
            v.addWidget(b)
        v.addStretch(1)
        return w

    # ---- 命名层级标签与智能文件夹 ----------------------------------------
    def _selected_tag_paths(self, pane=None):
        pane = pane or self.active_pane()
        return [e.path for e in pane.selected_entries()]

    def _tag_action(self, menu, name, text, mapping):
        """构造一个可勾选标签项：名称后接描述灰字，tooltip 仍是完整说明。"""
        note = tags.note_for(self.cfg, name)
        label = text + ("  —  " + note if note else "")
        color = ((self.cfg.get("tag_defs") or {}).get(name) or {}).get(
            "color", "#98a0ac")
        paths = getattr(menu, "_tag_paths", [])
        act = menu.addAction(icons.color_dot(color), label)
        act.setObjectName("tag:" + name)
        act.setCheckable(True)
        act.setChecked(bool(paths) and all(
            name in tags.names_for(self.cfg, p) for p in paths))
        act.setToolTip(tags.note_tooltip(self.cfg, name)
                       + "\n点击：标记选中项 / 取消标记（未全选则统一标记，已全选则统一取消）")
        mapping[act] = name
        return act

    def _fill_tag_menu(self, menu, prefix, paths, mapping):
        """按 "/" 层级递归填充可勾选标签菜单（与收藏树分组一致的思路）。"""
        defs = self.cfg.get("tag_defs") or {}
        for name in sorted(defs):
            if prefix and not name.startswith(prefix):
                continue
            rel = name[len(prefix):] if prefix else name
            info = defs.get(name) or {}
            color = info.get("color") or "#98a0ac"
            if "/" in rel:
                seg = rel.split("/", 1)[0]
                full = prefix + seg
                sub = menu.addMenu(seg)
                sub.setIcon(icons.color_dot(color) if full in defs else icons.mac_folder())
                self._fill_tag_menu(sub, full + "/", paths, mapping)
            else:
                self._tag_action(menu, name, rel, mapping)

    def build_tag_menu(self, pane=None, parent=None):
        """构建文件右键/T 快捷键共用的标签菜单；返回 QMenu（不 exec）。

        菜单自身连接 triggered：作为文件右键的子菜单（pane.py）或快捷键 T
        的独立菜单弹出时，点击统一走 handle_tag_menu_action，避免子菜单
        场景因缺少 exec 返回值处理而「点了没反应」。
        """
        menu = QMenu("标签", parent or self)
        menu.setIcon(icons.icon("tag"))
        paths = self._selected_tag_paths(pane)
        mapping = {}
        # 先挂 paths：_tag_action 要用它计算勾选态
        menu._tag_paths = paths
        # 常用标签（按打标次数）提到一级，省去逐层展开；层级区仍完整保留
        popular = tags.popularity(self.cfg, 5)
        if popular:
            top = menu.addMenu("★ 常用")
            top.setIcon(icons.color_dot("#ffd60a"))
            for name in popular:
                self._tag_action(top, name, name, mapping)
            menu.addSeparator()
        self._fill_tag_menu(menu, "", paths, mapping)
        menu.addSeparator()
        new_act = menu.addAction("新建标签…")
        new_act.setObjectName("tag:__new__")
        # QAction→标签名映射挂在菜单对象上，兼容既有测试与外部调用
        menu._tag_map = mapping
        menu._tag_new = new_act
        menu.triggered.connect(lambda act: self.handle_tag_menu_action(menu, act))
        return menu

    def handle_tag_menu_action(self, menu, act):
        """模拟菜单点击（triggered / 测试 / exec 后的统一入口）。"""
        if act is None or menu is None:
            return
        # 优先按 objectName 识别：exec 返回的 QAction 与 addAction 返回的
        # Python 包装对象身份可能不同，过去用 is 比较会漏掉「新建标签」。
        key = act.objectName() or ""
        if key == "tag:__new__" or act is getattr(menu, "_tag_new", None):
            return self.new_tag_for_paths(getattr(menu, "_tag_paths", []))
        name = key[4:] if key.startswith("tag:") else None
        if not name:
            name = getattr(menu, "_tag_map", {}).get(act)
        if name:
            return self.toggle_tag_paths(getattr(menu, "_tag_paths", []), name)

    def popup_tag_menu(self, pane=None, pos=None):
        """快捷键 T：在鼠标位置弹出与右键相同的标签菜单。"""
        from PySide6.QtGui import QCursor
        from PySide6.QtWidgets import QLineEdit, QPlainTextEdit, QTextEdit
        w = QApplication.focusWidget()
        if isinstance(w, (QLineEdit, QPlainTextEdit, QTextEdit)):
            return                     # 输入框里按 T 就是普通字符
        menu = self.build_tag_menu(pane, self)
        # triggered 已连接到统一入口，这里不能再按 exec 返回值处理一次，
        # 否则同一次点击会被执行两遍。
        menu.exec(pos or QCursor.pos())

    def toggle_tag_paths(self, paths, name):
        """批量标记/取消标记（只改配置，不碰文件）。

        混合选择（部分已有、部分没有）按「标记选中项」心智统一补挂；
        只有全部已有才统一移除。逐项 toggle 会把已有项反过来删掉，
        与批量打标心智相反。
        """
        if not paths or not tags.clean_name(name):
            return
        all_tagged = all(name in tags.names_for(self.cfg, p) for p in paths)
        for p in paths:
            if all_tagged:
                tags.toggle(self.cfg, p, name)     # 已全选 → 统一取消标记
            else:
                tags.add(self.cfg, p, name)        # 未全选 → 统一标记选中项
        self._commit_tags()
        self._set_status(("已取消标记：" if all_tagged else "已标记选中项：") + name)

    def new_tag_for_paths(self, paths):
        """新建标签：层级补全 + 父级下拉 + 描述一次填完，随后挂到选中文件。"""
        from .dialogs import TagCreateDialog
        dlg = TagCreateDialog(self.cfg, self)
        if not dlg.exec():
            return None
        values = dlg.values()
        name = values["name"]
        if not name:
            return None
        if name not in (self.cfg.get("tag_defs") or {}):
            tags.create_tag(self.cfg, name)
            if values["note"]:
                tags.set_note(self.cfg, name, values["note"])
        for p in paths:
            tags.add(self.cfg, p, name)
        self._commit_tags()
        return name

    def edit_tag_note(self, name):
        """描述编辑统一走标签属性对话框（改名/改色/描述/删除同屏）。"""
        return self.manage_tag_dialog(name)

    def new_link(self):
        """文件菜单：新建链接（标准 .url 文件 + link_notes 描述）。"""
        from .dialogs import NewLinkDialog
        dlg = NewLinkDialog(self, self.cfg)
        if not dlg.exec():
            return None
        values = dlg.values()
        if not values["name"] or not values["url"]:
            QMessageBox.warning(self, "新建链接", "名称和 URL 不能为空。")
            return None
        if "://" not in values["url"] and not values["url"].lower().startswith(
                ("mailto:", "tel:", "about:", "data:")):
            QMessageBox.warning(self, "新建链接", "URL 不完整，请包含协议（如 https://）。")
            return None
        path = self.create_link_file(values["name"], values["url"],
                                     values["note"], values.get("directory"),
                                     values["tags"])
        if path:
            self._set_status("已创建虚拟链接：%s（仅存配置，无实际文件）"
                                  % values["name"])
        return path

    def create_link_file(self, name, url, note="", directory=None, tag_names=None):
        """纯逻辑入口：只在配置里建虚拟链接、挂标签、落盘并刷新视图。

        磁盘上不会生成任何 .url 文件；图标由界面按虚拟链接类型渲染。
        """
        path = tags.add_link(self.cfg, name, url, note, tag_names or ())
        self._commit_tags()
        self._rebuild_link_view()
        return path

    def create_link_from_drop(self, url, directory=None):
        """浏览器拖入网页链接：直接建虚拟链接，不落任何文件。"""
        from urllib.parse import urlparse
        host = urlparse(url).netloc or "网页"
        name = host.replace("www.", "") or "网页"
        path = self.create_link_file(name, url, "", directory=directory)
        if path:
            self._set_status("已从拖放创建虚拟链接：%s（无实际文件）" % name)
        return path

    def copy_link_url(self, path=None):
        """复制 .url 的真实 URL 到系统剪贴板（不打开文件）。"""
        from PySide6.QtGui import QGuiApplication
        e = self.active_pane().current_entry()
        path = path or (e.path if e else "")
        if not path:
            return ""
        link = tags.link_by_path(self.cfg, path)
        url = str((link or {}).get("url") or "")
        if not url:
            url, _note = tags.read_link_file(path)
        if url:
            QGuiApplication.clipboard().setText(url)
            self._set_status("已复制链接地址：" + url)
        return url

    def open_tag(self, name):
        """点击收藏树标签：当前面板聚合展示全部命中项（零目录扫描）。"""
        self.active_pane().show_tag(name, self.cfg)
        self._set_status("虚拟视图：标签聚合 %s（Esc 返回原目录）" % name)

    def open_links_view(self):
        """点击「链接」分区：活动面板展示全部虚拟链接。"""
        self.active_pane().show_links(self.cfg)
        self._set_status("虚拟视图：全部链接（仅存配置，磁盘无实际文件；Esc 返回）")

    def _rebuild_link_view(self):
        """链接配置变更后同步收藏树与正在显示的虚拟视图。"""
        fav = getattr(self, "fav_tree", None)
        if fav is not None:
            fav.reload()
        for pt in self.panes:
            for i in range(pt.count()):
                pane = pt.widget(i)
                mode = getattr(pane, "_result_mode", "")
                if mode == "links":
                    pane.show_links(self.cfg)
                elif mode == "tag":
                    self._refresh_tag_view()

    def edit_link_dialog(self, path):
        """编辑虚拟链接：名称 / URL / 描述 / 标签，全部只改配置。"""
        from .dialogs import NewLinkDialog
        link = tags.link_by_path(self.cfg, path)
        if not link:
            return False
        dlg = NewLinkDialog(self, self.cfg, link)
        if not dlg.exec():
            return False
        values = dlg.values()
        if not values["name"] or not values["url"]:
            QMessageBox.warning(self, "编辑链接", "名称和 URL 不能为空。")
            return False
        before = set(tags.names_for(self.cfg, path))
        after = set(values["tags"])
        tags.update_link(self.cfg, path, values["name"], values["url"], values["note"])
        for name in before - after:
            tags.toggle(self.cfg, path, name)
        for name in after - before:
            tags.toggle(self.cfg, path, name)
        self._commit_tags()
        self._rebuild_link_view()
        self._set_status("已更新虚拟链接：%s" % values["name"])
        return True

    def delete_virtual_link(self, path):
        """删除虚拟链接：只摘配置项与标签记录，不碰磁盘。"""
        link = tags.link_by_path(self.cfg, path)
        if not link:
            return False
        if QMessageBox.question(
                self, "删除虚拟链接",
                "删除「%s」？\n只移除配置记录，不会删除任何磁盘文件。"
                % link.get("name", "")) != QMessageBox.Yes:
            return False
        tags.remove_link(self.cfg, path)
        self._commit_tags()
        self._rebuild_link_view()
        self._set_status("已删除虚拟链接：%s（磁盘文件未受影响）" % link.get("name"))
        return True

    def _refresh_tag_view(self):
        """标签配置变更后，重算所有正在显示的聚合视图。"""
        for pt in self.panes:
            for i in range(pt.count()):
                pane = pt.widget(i)
                if getattr(pane, "_result_mode", "") == "tag" and pane._tag_name:
                    pane.show_tag(pane._tag_name, self.cfg)

    def _tag_stats(self):
        """标签聚合一次算全，供收藏树与状态栏复用；结构未变直接命中缓存。"""
        sig = _cfg_fingerprint(self.cfg)
        cached = getattr(self, "_tag_stats_cache", None)
        if cached is not None and cached[0] == sig:
            return cached[1]
        stats = tags.build_tag_stats(self.cfg)
        self._tag_stats_cache = (sig, stats)
        return stats

    def _commit_tags(self):
        """标签改动统一落盘 + 刷新图标/收藏树计数/聚合视图。

        配置指纹与上次一致时直接返回：重复调用不再重复 fsync、不再重建整棵树。
        """
        from . import config, fsmodel
        sig = _cfg_fingerprint(self.cfg)
        if getattr(self, "_cfg_sig", None) == sig:
            return
        self._cfg_sig = sig
        self._tag_stats_cache = None
        config.save(self.cfg)
        fsmodel.set_file_tags(tags.colors_map(self.cfg))
        self.fav_tree._stats_override = self._tag_stats()
        self.fav_tree.reload()
        self._refresh_tag_view()
        for pt in self.panes:
            for i in range(pt.count()):
                pane = pt.widget(i)
                if getattr(pane, "stack", None) and pane.stack.currentIndex() != 2:
                    pane.refresh()

    def manage_tag_dialog(self, name):
        """改名 / 改色 / 删除标签；删除只摘标签，绝不动文件。"""
        from .dialogs import TagManagerDialog
        info = (self.cfg.get("tag_defs") or {}).get(name)
        if not info:
            return
        dlg = TagManagerDialog(name, info.get("color"), self,
                               note=tags.note_for(self.cfg, name))
        if not dlg.exec():
            return
        if dlg.result_action == "delete":
            if QMessageBox.question(self, "删除标签",
                                    "删除标签「%s」及其子标签？只摘除标签，不会删除文件。" % name
                                    ) == QMessageBox.Yes:
                tags.delete_tag(self.cfg, name)
                self._commit_tags()
            return
        new = tags.clean_name(dlg.name_edit.text())
        color = dlg.color_combo.currentData()
        if not new:
            return
        if new != name:
            if not tags.rename_tag(self.cfg, name, new):
                QMessageBox.warning(self, "改名失败", "标签名无效或已存在。")
                return
        tags.set_color(self.cfg, new, color)
        tags.set_note(self.cfg, new, dlg.note_edit.toPlainText())
        self._commit_tags()

    def clean_ghost_tags(self, name=None):
        """清理目标标签（或全部）下已不存在文件的标签记录。"""
        n = tags.clean_ghosts(self.cfg, name)
        if n:
            self._commit_tags()
        self._set_status("已清理 %d 条失效标签记录" % n)
        return n

    def health_check(self):
        """标签 + 收藏统一体检：勾选清理失效记录（不删真实文件）。"""
        from . import maintenance
        rows = maintenance.scan_invalid(self.cfg)
        stat = maintenance.summary(self.cfg, invalid=rows)
        dlg = HealthCheckDialog(self.cfg, rows, stat, self)
        if not dlg.exec():
            return 0
        picked = dlg.selected_rows()
        if not picked:
            self._set_status("体检完成：未勾选任何记录")
            return 0
        removed = maintenance.clean_selected(self.cfg, picked)
        self._commit_tags()
        self._rebuild_fav_bar()
        self._sync_fav_menu()
        n = removed["tag"] + removed["fav"] + removed.get("link", 0)
        extra = " / 链接描述 %d" % removed["link"] if removed.get("link") else ""
        self._set_status("已清理 %d 条记录（标签 %d / 收藏 %d%s）"
                              % (n, removed["tag"], removed["fav"], extra))
        return removed

    def _export_document(self, path=None, fmt=None):
        """导出目录结构/标签/链接/智能文件夹的可读文档；返回 (成功?, 路径)。"""
        try:
            try:
                from .exportdoc import build_document
            except ImportError:             # 顶层 filemap 导入路径
                from exportdoc import build_document
            try:
                from ..common import docexport
            except ImportError:             # 顶层 filemap 导入路径
                from common import docexport
            doc = build_document(self.cfg)
            ok, result = docexport.export_document(
                self, doc, config.CFG_DIR, "FileMap-目录手册", path=path, fmt=fmt)
        except Exception as exc:
            QMessageBox.warning(self, "导出失败", str(exc))
            return False, ""
        if ok:
            self._set_status("已导出目录手册：%s" % result)
        elif result:
            QMessageBox.warning(self, "导出失败", result)
        return ok, result

    def export_summary(self):
        """汇总导出：Markdown（人读）+ JSON（全量快照），带时间戳。"""
        from datetime import datetime
        from . import maintenance

        dlg = ExportDialog(self.cfg, self)
        if not dlg.exec():
            return []
        v = dlg.values()
        directory = v.get("dir") or tags.links_dir(self.cfg)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        written = []
        try:
            os.makedirs(directory, exist_ok=True)
            if v.get("markdown"):
                p = os.path.join(directory, "filemap汇总_%s.md" % stamp)
                with open(p, "w", encoding="utf-8", newline="") as fh:
                    fh.write(maintenance.export_markdown(self.cfg))
                written.append(p)
            if v.get("json"):
                p = os.path.join(directory, "filemap汇总_%s.json" % stamp)
                with open(p, "w", encoding="utf-8", newline="") as fh:
                    fh.write(maintenance.export_json(self.cfg))
                written.append(p)
        except OSError as e:
            QMessageBox.warning(self, "导出失败", str(e))
            return []
        self._set_status("已导出 %d 份：%s" % (
            len(written), "、".join(os.path.basename(p) for p in written)))
        return written

    def import_summary(self, path=None, mode=None):
        """从 JSON 备份恢复标签/收藏/链接描述；UI 可选合并或整体替换。"""
        from copy import deepcopy
        from . import maintenance
        from .fsmodel import set_file_tags
        if not path:
            dlg = ImportSnapshotDialog(self.cfg, self)
            if not dlg.exec():
                return []
            values = dlg.values()
            path, mode = values["path"], values["mode"]
        mode = mode or "merge"
        if mode not in ("merge", "replace"):
            QMessageBox.warning(self, "导入失败", "未知的导入方式：%s" % mode)
            return []
        if not path:
            return []
        try:
            with open(path, "r", encoding="utf-8-sig") as fh:
                data = json.load(fh)
        except (OSError, ValueError) as e:
            QMessageBox.warning(self, "导入失败", "备份文件无法读取：%s" % e)
            return []
        err = maintenance.validate_snapshot(data)
        if err:
            QMessageBox.warning(self, "导入失败", err)
            return []
        backup = deepcopy(self.cfg)
        applied = maintenance.import_snapshot(self.cfg, data, mode)
        if not applied:
            self.cfg.clear()
            self.cfg.update(backup)
            QMessageBox.warning(self, "导入失败", "文件不是 filemap 备份快照（无可用数据）。")
            return []
        try:
            tags.set_registry(self.cfg)
            set_file_tags(tags.colors_map(self.cfg))
            self._commit_tags()      # 统一在这里落盘一次，不再重复 fsync
        except Exception as exc:
            # 未落盘：内存配置回滚到导入前，失败绝不留下半套配置
            self.cfg.clear()
            self.cfg.update(backup)
            tags.set_registry(self.cfg)
            set_file_tags(tags.colors_map(self.cfg))
            QMessageBox.warning(self, "导入失败", "导入未落盘，已恢复原配置：%s" % exc)
            return []
        self._rebuild_fav_bar()
        self._sync_fav_menu()
        self._set_status("已从备份导入 %d 类数据（%s）：%s"
                         % (len(applied), mode, "、".join(applied)))
        return applied

    def _queue_path_change(self, old, new):
        """后台任务逐项回报的路径变更先入队，任务结束再统一落盘/重建。"""
        if old:
            self._pending_tag_changes.append((old, new))

    def _commit_pending_tags(self):
        """一次批量文件操作只做一次 tags 提交，避免每项都 fsync + 重建整棵树。"""
        pending = self._pending_tag_changes
        if not pending:
            return
        self._pending_tag_changes = []
        changes = {}
        for old, new in pending:
            changes[old] = new
        if tags.apply_path_changes(self.cfg, changes):
            self._commit_tags()

    def _on_paths_moved(self, old, new):
        """单条即时改动（如 F2 改名）的同步接口；批量走队列版。"""
        if not old:
            return
        if tags.apply_path_changes(self.cfg, {old: new}):
            self._commit_tags()

    # ---- 撤销 / 重做 ------------------------------------------------------
    def _undo_copy_fn(self, src, dst):
        """redo 复制用：单文件/目录复制到指定路径，成功返回 bool。"""
        from .undo import _move_path
        try:
            if os.path.isdir(src):
                import shutil
                shutil.copytree(src, dst, dirs_exist_ok=False)
            else:
                parent = os.path.dirname(dst)
                if parent:
                    os.makedirs(parent, exist_ok=True)
                import shutil
                shutil.copy2(src, dst)
            return os.path.lexists(dst)
        except Exception:
            return False

    def _apply_undo_entry(self, entry, reverse=True):
        """执行一条撤销/重做记录，返回 (ok, path_changes)。纯分派，可单测。"""
        from . import undo as U
        data = entry.data
        pairs = [(a, b) for a, b in data.get("pairs", []) if a and b]
        paths = [p for p in data.get("paths", []) if p]
        trash = delete_to_recycle_bin
        if entry.kind == COPY:
            return (U.undo_copy(pairs, trash) if reverse
                    else U.redo_copy(pairs, self._undo_copy_fn))
        if entry.kind == MOVE:
            return U.undo_pairs(pairs) if reverse else U.redo_pairs(pairs)
        if entry.kind == RENAME:
            return U.undo_renames(pairs) if reverse else U.redo_renames(pairs)
        if entry.kind == DELETE:
            return (U.undo_delete(paths) if reverse
                    else U.redo_delete(paths, trash))
        if entry.kind == MKDIR:
            return U.undo_mkdir(paths) if reverse else U.redo_mkdir(paths)
        if entry.kind == TOUCH:
            items = [x for x in data.get("items", []) if isinstance(x, dict) and x.get("path")]
            return (U.undo_touch(items) if reverse else U.redo_touch(items))
        return False, []

    def _push_undo(self, entry):
        """记录撤销条目；假主窗口（回归垫片无 undo_stack）安全跳过。"""
        stack = getattr(self, "undo_stack", None)
        if stack is None:
            return
        stack.push(entry)
        sync = getattr(self, "_sync_undo_actions", None)
        if callable(sync):
            sync()

    def _sync_undo_actions(self):
        """同步撤销/重做菜单项启用态与提示文字。"""
        a_u = getattr(self, "_act_undo", None)
        a_r = getattr(self, "_act_redo", None)
        if a_u is not None:
            a_u.setEnabled(self.undo_stack.can_undo())
            label = self.undo_stack.undo_label()
            a_u.setText(("撤销 %s\tCtrl+Z" % label) if label else "撤销\tCtrl+Z")
        if a_r is not None:
            a_r.setEnabled(self.undo_stack.can_redo())
            label = self.undo_stack.redo_label()
            a_r.setText(("重做 %s\tCtrl+Y" % label) if label else "重做\tCtrl+Y")

    def undo(self):
        entry = self.undo_stack.undo_entry()
        if entry is None:
            self._set_status("没有可撤销的操作")
            self._sync_undo_actions()
            return
        ok, changes = self._apply_undo_entry(entry, reverse=True)
        if not ok:
            self.undo_stack.push_undo_back(entry)
            self._set_status("撤销未完成：%s（部分文件可能已被改动）" % entry.label,
                             warning=True)
            self.refresh_all()
            self._sync_undo_actions()
            return
        self.undo_stack.push_redo(entry)
        for old, new in changes:
            self._queue_path_change(old, new)
        _flush_pending_tags(self)
        self.refresh_all()
        self._set_status("已撤销：%s" % entry.label)
        self._sync_undo_actions()

    def redo(self):
        entry = self.undo_stack.redo_entry()
        if entry is None:
            self._set_status("没有可重做的操作")
            self._sync_undo_actions()
            return
        ok, changes = self._apply_undo_entry(entry, reverse=False)
        if not ok:
            self.undo_stack.push_redo(entry)
            self._set_status("重做未完成：%s（目标可能已不存在）" % entry.label,
                             warning=True)
            self.refresh_all()
            self._sync_undo_actions()
            return
        self.undo_stack.push_undo_back(entry)
        for old, new in changes:
            self._queue_path_change(old, new)
        _flush_pending_tags(self)
        self.refresh_all()
        self._set_status("已重做：%s" % entry.label)
        self._sync_undo_actions()

    def smart_open(self, sf):
        """在活动面板打开智能文件夹（递归搜索结果）。"""
        name = sf.get("name", "")
        self.active_pane().show_smart(name, sf.get("scope", ""), sf.get("query", ""))
        self._set_status("虚拟视图：智能搜索 %s（Esc 返回原目录）" % name)

    def _queue_recent_refresh(self):
        """最近文档记录被改写：下一轮事件循环合并刷新所有已打开的视图。"""
        timer = getattr(self, "_recent_refresh_timer", None)
        if timer is not None:
            timer.start(0)
        else:
            self._refresh_recent_views()   # 兼容无定时器的假窗口

    def _refresh_recent_views(self):
        """左右两栏所有最近文档视图都按当前配置重建，不必关掉重开。"""
        for pt in getattr(self, "panes", []):
            for i in range(pt.count()):
                w = pt.widget(i)
                if getattr(w, "_result_mode", "") == "recent":
                    w.refresh_recent()

    def open_recent(self):
        """左栏「最近文档」：在活动面板以虚拟结果视图展示（Esc 返回）。"""
        self.active_pane().show_recent(self.cfg)
        self._set_status("最近文档：最近打开/查看的文件（Esc 返回原目录）")

    def add_smart_folder(self):
        self.fav_tree._smart_dialog()

    def _ensure_fav_tree_width(self):
        """收藏树从隐藏转为显示时，QSplitter 会把它压到极小，需要显式给宽。"""
        sizes = self.center_split.sizes()
        if sizes and sizes[0] >= 150:
            return
        total = max(sum(sizes), self.center_split.width(), 900)
        # 左树受 maximumWidth(240) 限制，按当前窗口宽度动态分配，
        # 不能用固定总和（窗口远宽于默认值时会被 QSplitter 重新拉伸）。
        self.center_split.setSizes([180, 220, max(400, total - 400)])

    def toggle_fav_tree(self):
        vis = not self.fav_tree.isVisible()
        self.fav_tree.setVisible(vis)
        self.cfg["fav_tree"] = vis
        if vis:
            # setVisible 后布局尚未刷新，此时 setSizes 会被 QSplitter 重算覆盖；
            # 延后到下一事件循环再应用默认宽度。
            QTimer.singleShot(0, self._ensure_fav_tree_width)

    def toggle_quick_viewer(self):
        vis = not self.quick_viewer.isVisible()
        self.quick_viewer.setVisible(vis)
        if vis:
            self.update_quick_viewer()

    def toggle_functions_bar(self):
        self.func_bar.setVisible(not self.func_bar.isVisible())

    def toggle_command_line(self):
        self.cmd.setVisible(not self.cmd.isVisible())

    def update_quick_viewer(self):
        if not self.quick_viewer.isVisible():
            return
        pane = self.active_pane()
        self.quick_viewer.show_entry(pane.current_entry())

    def _schedule_quick_viewer(self):
        """去抖 150ms：连续选中/翻行时不逐次读文件。"""
        if not self.quick_viewer.isVisible():
            return
        if not hasattr(self, "_qv_timer"):
            from PySide6.QtCore import QTimer
            self._qv_timer = QTimer(self)
            self._qv_timer.setSingleShot(True)
            self._qv_timer.setInterval(150)
            self._qv_timer.timeout.connect(self.update_quick_viewer)
        self._qv_timer.start()

    # ---- 新增工具动作 --------------------------------------------------
    def set_view_mode(self, mode):
        self.cfg["view_mode"] = mode
        for pt in self.panes:
            for i in range(pt.count()):
                pt.widget(i).set_view_mode(mode)

    def toggle_tree(self):
        vis = not self.fs_tree.isVisible()
        self.fs_tree.setVisible(vis)
        self.cfg["fs_tree"] = vis
        if vis:
            self.fs_tree.sync(self.active_pane().current_path())

    def _tree_nav(self, path):
        self.active_pane().navigate(path)

    def _tree_new_tab(self, path):
        act = self.active_pane()
        pt = self._pane_tabs(act)
        if pt:
            pt.add_pane(path)
            self.save_tabs()

    # ---- 主分隔条右键菜单（FC UiMainSplitter）----
    def _splitter_menu(self):
        from PySide6.QtWidgets import QMenu
        from PySide6.QtGui import QCursor
        m = QMenu(self)
        m.addAction("水平 / 垂直排列", self.toggle_orientation)
        m.addAction("单 / 双栏 (F10)", self.toggle_layout)
        m.addSeparator()
        m.addAction("对侧打开同一目录 (Ctrl+E)", self.same_folder)
        m.addAction("交换两侧目录 (Ctrl+U)", self.swap_panes)
        m.addSeparator()
        for label, ratio in (("比例 25 / 75%", 0.25), ("比例 50 / 50%", 0.5),
                             ("比例 75 / 25%", 0.75)):
            m.addAction(label, lambda rt=ratio: self._set_split_ratio(rt))
        m.exec(QCursor.pos())

    def _set_split_ratio(self, ratio):
        mid = self.split.widget(1).width()
        total = self.split.width() - mid
        self.split.setSizes([int(total * ratio), mid, int(total * (1 - ratio))])

    def same_folder(self):
        """Ctrl+E：非活动面板打开活动面板的目录。"""
        act, other = self.active_pane(), self.inactive_pane()
        if act and other and act.current_path():
            other.navigate(act.current_path())

    def swap_panes(self):
        """Ctrl+U：交换两侧面板当前标签的目录。"""
        act, other = self.active_pane(), self.inactive_pane()
        if act and other:
            a, b = act.current_path(), other.current_path()
            if a and b:
                act.navigate(b)
                other.navigate(a)

    def apply_filter_both(self, text):
        """Ctrl+Enter：把过滤条件应用到两侧全部标签（含图标视图代理）。"""
        for pt in self.panes:
            for i in range(pt.count()):
                pane = pt.widget(i)
                pane.filter_edit.setText(text)
                pane.set_filter(text)   # setText 同值时不会发信号，显式兜底同步

    def sync_fs_tree(self, path):
        """去抖后同步树：QFileSystemModel.index 会同步加载祖先目录链，
        焦点快速切换时不能每次都同步阻塞 UI。"""
        self._tree_sync_path = path
        if not hasattr(self, "_tree_timer"):
            from PySide6.QtCore import QTimer
            self._tree_timer = QTimer(self)
            self._tree_timer.setSingleShot(True)
            self._tree_timer.setInterval(200)
            self._tree_timer.timeout.connect(
                lambda: self.fs_tree.sync(getattr(self, "_tree_sync_path", "")))
        self._tree_timer.start()

    def _pane_path_changed(self, pane, path):
        # 只有活动侧的活动标签才联动共享树
        if pane is self.active_pane():
            self.sync_fs_tree(path)

    # ---- 前台目录监听（策略 A）-------------------------------------------
    def _foreground_panes(self):
        """双栏各自当前 tab 的面板集合（隐藏的整栏不计入前台）。"""
        out = []
        for pt in self.panes:
            if pt.isVisible():
                pane = pt.currentWidget()
                if pane is not None and pane not in out:
                    out.append(pane)
        return out

    def _is_foreground(self, pane):
        return pane in self._foreground_panes()

    def _sync_dir_watch(self, pane=None, path=None):
        """按当前前台面板重算监听路径；后台 tab 不挂监听。
        路径未变则完全不动，避免刷新完成后 path_changed 造成的无谓 remove/add。"""
        want = {}
        for p in self._foreground_panes():
            pp = p.current_path()
            if pp and p.stack.currentIndex() != 2:   # 智能搜索结果页不监听
                want.setdefault(pp, []).append(p)
        current = set(self._dir_watcher.directories())
        target = set(want)
        for old in current - target:
            self._dir_watcher.removePath(old)
        for new in target - current:
            self._dir_watcher.addPath(new)
        self._watched_paths = want

    def _on_tab_foreground(self, pane):
        """tab 成为前台：全量刷新一次 + 重挂监听。"""
        if pane is None:
            return
        path = pane.current_path()
        if path:
            pane.refresh()               # 刷新前会保存选中/滚动，完成后恢复
        self._sync_dir_watch(pane, path)

    def _on_dir_changed(self, path):
        """目录内容变化：先入队去重，防抖后统一处理。"""
        # 回调触发时二次校验：该路径仍被前台面板监听才认
        if path not in self._watched_paths:
            return
        self._dirty_paths.add(path)
        self._watch_timer.start(250)     # 防抖：批量写入合并为一次
        self._watch_last.setdefault(path, 0)

    def _flush_dir_changes(self):
        import time
        now = time.monotonic()
        delays = []
        for path in list(self._dirty_paths):
            last = self._watch_last.get(path, 0)
            # 冷却：高频写入目录 1 秒内只刷一次，避免事件风暴下反复全量扫描。
            # 但不能 discard——落在冷却窗口里的变更必须留在队列里，等窗口
            # 结束再刷；旧实现先丢再 continue，这些变更只能靠手动 F5 找回。
            if now - last < 1.0:
                delays.append(max(10, int((1.0 - (now - last)) * 1000)))
                continue
            self._dirty_paths.discard(path)
            self._watch_last[path] = now
            for pane in self._watched_paths.get(path, []):
                # 执行时再次校验前台身份：防抖窗口内可能已经切走
                if not self._is_foreground(pane):
                    continue
                if pane.current_path() != path:
                    continue
                pane.refresh()
        if delays:
            # 最早到期的那条决定下一次定时；_on_dir_changed 的 250ms 防抖
            # 会重置定时器，这里按剩余冷却时间再排一次，保证最终必刷。
            self._watch_timer.start(min(delays))

    def _pane_focused(self, pane):
        """点到某面板（即使不改路径）也把树同步到它 + 描边高亮。"""
        if pane is None:
            return
        self.update_status()
        self.sync_fs_tree(pane.current_path())
        pt = self._pane_tabs(pane)
        if pt is not None:
            i = self.panes.index(pt)
            self._active_idx = i
            self.cfg["active_pane"] = i
        # 活动面板描边
        for pt in self.panes:
            for i in range(pt.count()):
                pt.widget(i).set_active(pt.widget(i) is pane)

    def save_tabs(self):
        panes = []
        for pt in self.panes:
            tabs = []
            for i in range(pt.count()):
                w = pt.widget(i)
                tabs.append({"path": w.current_path(),
                             "title": getattr(w, "custom_title", ""),
                             "color": getattr(w, "tab_color", ""),
                             "lock": getattr(w, "tab_lock", ""),
                             "lock_root": getattr(w, "lock_root", "")})
            panes.append({"tabs": tabs})
        self.cfg["panes"] = panes
        config.save(self.cfg)

    def toggle_orientation(self):
        vertical = self.split.orientation() == Qt.Horizontal
        self.split.setOrientation(Qt.Vertical if vertical else Qt.Horizontal)

    def select_all(self):
        pane = self.active_pane()
        pane._cur_view().selectAll()

    def invert_selection(self):
        pane = self.active_pane()
        view = pane._cur_view()
        sel_model = view.selectionModel()
        from PySide6.QtCore import QItemSelection, QItemSelectionRange
        sel = QItemSelection()
        model = view.model()
        for r in range(model.rowCount()):
            if model.index(r, 0).data(Qt.UserRole) is not None:
                sel.append(QItemSelectionRange(model.index(r, 0)))
        sel_model.select(sel, sel_model.SelectionFlag.Toggle)

    def batch_rename(self):
        sel = self.active_pane().selected_entries()
        if not sel:
            return
        if BatchRenameDialog(self, sel).exec():
            self.active_pane().refresh()

    def calc_md5(self):
        sel = [e for e in self.active_pane().selected_entries() if not e.is_dir]
        if sel:
            Md5Dialog(self, [e.path for e in sel]).show()

    def zip_selected(self):
        pane = self.active_pane()
        sel = pane.selected_entries()
        if not sel:
            return
        default = os.path.join(pane.current_path(), "archive.zip")
        dst, _ = QFileDialog.getSaveFileName(self, "压缩为 ZIP", default, "ZIP (*.zip)")
        if not dst:
            return
        task = self.op.run_zip([e.path for e in sel], dst)
        if task is not None:
            task.sig.finished.connect(lambda *_: pane.refresh())

    def unpack_here(self):
        pane = self.active_pane()
        sel = [e for e in pane.selected_entries() if e.ext == "zip"]
        if not sel:
            return
        base_dir = pane.current_path()
        if not base_dir:
            return
        done, errs = [], []
        for e in sel:
            stem = os.path.splitext(e.name)[0] or "archive"
            dst = os.path.join(base_dir, stem)
            n = 2
            while os.path.lexists(dst):        # 同名目录不能静默合并覆盖
                dst = os.path.join(base_dir, "%s (%d)" % (stem, n))
                n += 1
            try:
                os.makedirs(dst)               # 不用 exist_ok：并发下也绝不并入旧目录
            except OSError as exc:
                errs.append("%s：%s" % (e.name, exc))
                continue
            task = self.op.run_unzip(e.path, dst)
            if task is not None:
                task.sig.finished.connect(lambda *_: pane.refresh())
                # 失败且仍为空才清：只可能是本函数刚 makedirs 出来的目录，
                # 用户原有目录（同名避让后从不复用）与已有内容一律不碰。
                task.sig.finished.connect(
                    lambda err, d=dst: _cleanup_empty_unzip_dir(d) if err else None)
            done.append(os.path.basename(dst))
        if done:
            self._set_status("已解压 %d 个 ZIP：%s" % (len(done), "、".join(done)))
        if errs:
            QMessageBox.warning(self, "部分解压未启动", "\n".join(errs[:10]))

    # ---- 命令行 -----------------------------------------------------------
    def _run_cmd(self):
        text = self.cmd.text().strip()
        self.cmd.clear()
        if not text:
            return
        pane = self.active_pane()
        cwd = pane.current_path() or os.path.expanduser("~")
        if text.lower().startswith("cd ") or text == "cd":
            target = text[2:].strip() or os.path.expanduser("~")
            if not os.path.isabs(target):
                target = os.path.join(cwd, target)
            if os.path.isdir(target):
                pane.navigate(target)
            else:
                self._set_status("目录不存在：" + target)
            return
        if text.startswith("!"):
            text = text[1:]
        if text not in self._cmd_history:
            self._cmd_history.append(text)
            if len(self._cmd_history) > 60:
                self._cmd_history.pop(0)
        self._cmd_hpos = -1
        try:
            subprocess.Popen(text, cwd=cwd, shell=True,
                             creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
            self._set_status("已执行：" + text)
        except OSError as exc:
            QMessageBox.warning(self, "执行失败", str(exc))

    # ---- 状态栏 -----------------------------------------------------------
    def quick_search_display(self, text):
        if text:
            self._set_status("快速搜索：%s   （↓ 不能用时可继续输入；Esc 取消）" % text)
        elif self.st_label.text().startswith("快速搜索"):
            self._set_status("就绪")

    _free_cache = {}   # 盘符 -> (时间戳, 文本)，disk_usage 对网络盘可能很慢，60s 缓存
    _free_pending = set()

    def _request_disk_usage(self, key, path):
        """缓存未命中时后台取磁盘余量，避免网络盘首次调用冻结 UI。"""
        if key in self._free_pending:
            return
        self._free_pending.add(key)

        def work():
            import time as _time
            cap = disk_capacity(path)
            if cap is not None:
                self._free_cache[key] = (_time.time(),
                                         "    磁盘剩余 %.1f GB" % (cap[1] / 1073741824.0))
                # 后台线程不能直接碰控件：排队回主线程刷新，首屏余量无需等下一次状态更新。
                QMetaObject.invokeMethod(self, "_refresh_free_label", Qt.QueuedConnection)
            self._free_pending.discard(key)

        threading.Thread(target=work, daemon=True).start()

    @Slot()
    def _refresh_free_label(self):
        """磁盘余量后台就绪后刷新状态栏（不改变数量/选中信息）。"""
        self.update_status()

    def update_status(self):
        pane = self.active_pane()
        if pane and pane.stack.currentWidget() is pane.results_list:
            self.st_count.setText(pane.smart_status())
            return
        if not pane or not pane.model.entries:
            self.st_count.setText("")
            return
        # 状态栏首数必须与当前视图一致：图标视图走 icon_proxy，有过滤时
        # 行数不同于详细列表，也不能拿未过滤的 model.entries 长度冒充。
        n_all = pane._cur_view().model().rowCount()
        n_total = len(pane.model.entries)
        sel = pane.selected_entries()
        n_sel = len(sel)
        size = sum(e.size for e in sel if not e.is_dir)
        free = ""
        try:
            import time as _time
            key = os.path.splitdrive(os.path.abspath(pane.model.path or os.getcwd()))[0].upper()
            cached = self._free_cache.get(key)
            if cached and _time.time() - cached[0] < 60:
                free = cached[1]
            else:
                self._request_disk_usage(key, pane.model.path or os.getcwd())
        except OSError:
            pass
        shown = ("%d 项（共 %d 项）" % (n_all, n_total)) \
            if n_all != n_total else ("%d 项" % n_all)
        self.st_count.setText("%s    选中 %d 项（%.1f MB）%s"
                              % (shown, n_sel, size / 1048576.0, free))
        self._schedule_quick_viewer()


# 单实例唤起时请求旧进程重设图标的自定义消息（WM_APP + 0x31）。
# 只传 0 参数，不跨进程传 HICON（句柄跨进程会失效），由旧进程自己用
# 单例 make_app_icon() 重设，避免任务栏残留默认图标。
_WM_REFRESH_ICON = 0x8000 + 0x31
# 用窗口属性 + 全局原子定位主窗口，不再依赖标题文本（改标题/多显示器/主题
# 都不该让单实例唤起失效）。属性只是标记，不跨进程传句柄。
_ACTIVATE_PROP = "DeskTools_FileMap_MainWindow"
_HWND_BROADCAST = 0xFFFF


def _register_window_handle(hwnd):
    """给主窗口打上可跨进程查找的属性标记。失败不影响主流程。"""
    if os.name != "nt":
        return
    import ctypes
    try:
        user32 = ctypes.windll.user32
        atom = user32.GlobalAddAtomW(_ACTIVATE_PROP)
        if atom:
            user32.SetPropW(ctypes.c_void_p(hwnd), ctypes.c_void_p(atom),
                            ctypes.c_void_p(hwnd))
    except Exception:
        pass


def _activate_existing_window():
    """唤起已运行的 FileMap 主窗口；不按标题查找，属性找不到就广播消息。"""
    if os.name != "nt":
        return False
    import ctypes
    user32 = ctypes.windll.user32
    found = []
    try:
        atom = user32.GlobalFindAtomW(_ACTIVATE_PROP)
        if atom:
            WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

            def _visit(hwnd, _lparam):
                if user32.GetPropW(hwnd, ctypes.c_void_p(atom)):
                    found.append(hwnd)
                    return False    # 找到即停止枚举
                return True

            user32.EnumWindows(WNDENUMPROC(_visit), 0)
    except Exception:
        pass
    if found:
        hwnd = found[0]
        try:
            user32.ShowWindow(hwnd, 9)   # SW_RESTORE
            user32.SetForegroundWindow(hwnd)
        except Exception:
            pass
    # 属性尚未注册（旧进程启动早期）时兜底：只有本程序处理这个 WM_APP 消息。
    try:
        user32.PostMessageW(_HWND_BROADCAST, _WM_REFRESH_ICON, 0, 0)
    except Exception:
        pass
    return bool(found)


def _try_single_instance():
    """单实例互斥：已有实例运行时唤起其主窗口并返回 False（本进程退出）。"""
    if os.name != "nt":
        return True
    import ctypes
    ERROR_ALREADY_EXISTS = 183
    ctypes.windll.kernel32.CreateMutexW(None, False, "DeskTools_FileMap_SingleInstance")
    if ctypes.windll.kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
        _activate_existing_window()
        return False
    return True


def _register_app_identity():
    """注册进程图标身份；幂等，供入口与直接运行 main.py 时兜底。

    FreeConsole 与 AppUserModelID 必须解耦：FreeConsole 在部分启动方式下
    会抛异常，若共用 try 会连带吞掉 ID 注册，导致任务栏退回默认图标。
    v3：换 ID 迫使 Windows 为任务栏按钮重建图标缓存。
    """
    if os.name != "nt":
        return
    try:
        import ctypes
        try:
            ctypes.windll.kernel32.FreeConsole()
        except Exception:
            pass
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "cobyg.desktools.filemap.v1")
    except Exception:
        pass


def _saved_access_state():
    """窗口构造前读主题/字体档位，避免图标工厂按默认 dark 缓存首帧。"""
    try:
        raw, _err = read_json_file(config.CONFIG_PATH)
        ui = raw.get("ui") if isinstance(raw, dict) else None
        ui = ui if isinstance(ui, dict) else {}
        theme = raw.get("theme", "dark") if isinstance(raw, dict) else "dark"
        return (theme if theme in ("dark", "light") else "dark",
                clamp_font_scale(ui.get("fontScale", 0)))
    except Exception:
        return "dark", 0


def main():
    # 尽早注册：早于 QApplication / 任何窗口创建，更理想是在 FileMap.pyw
    # 入口最顶部（那里已调用 _early_app_identity），此处为 -m/直接运行的兜底。
    _register_app_identity()
    if not _try_single_instance():
        sys.exit(0)
    app = QApplication(sys.argv)
    app.setApplicationName("filemap")
    # 唯一一次全局主题应用，早于窗口构造：图标工厂读 app.property("theme")
    # 并按主题缓存，构造后再设置会让浅色用户首屏拿到暗色/通用图标。
    saved_theme, saved_scale = _saved_access_state()
    apply_theme(app, saved_theme, saved_scale)
    # 图标只在 app 上设置一次（单例 QIcon），窗口继承应用图标；不要在
    # MainWindow.__init__ 里再构造第二份 QIcon，两份实例会导致窗口级图标
    # 可能为空而覆盖应用级设置。
    app_icon = make_app_icon()
    if not app_icon.isNull():
        app.setWindowIcon(app_icon)
    win = MainWindow()
    # 任务栏按钮在 show 那一刻抓窗口 HICON(ICON_BIG) 并缓存；Qt 在 winId 后
    # 尚未把 QIcon 转成原生 HICON（此刻 ICON_BIG=0），抓到空值就固化成 pythonw
    # 通用图标，移动窗口才重取。show 之前用产品 ico 同步注入原生 HICON，让按钮
    # 首次抓取即为专用图标；AppID 注册表只影响跳转列表，不改变按钮图标。
    try:
        _winapp_set_hicon(int(win.winId()), os.path.join(_ASSETS, "filemap.ico"))
    except Exception:
        pass
    win.show()
    _register_window_handle(int(win.winId()))
    # 任务栏图标首次加载不出/过一会回退通用图标的根因是 Explorer 异步处理
    # AppID 通知，任务栏按钮在窗口 show 时先固化成 pythonw 图标。显示后下一轮
    # 事件里重设窗口 HICON + 同步重写并通知 AppID 图标，稳定拿到产品图标。
    def _late_rebind_taskbar_icon():
        try:
            win.setWindowIcon(make_app_icon())
        except Exception:
            pass
        try:
            _ico = os.path.join(_ASSETS, "filemap.ico")
            # Qt 首帧可能用 QIcon 重设 HICON，再同步注入产品图标兜底
            _winapp_set_hicon(int(win.winId()), _ico)
            _winapp_rebind_icon("cobyg.desktools.filemap.v1", _ico, "FileMap")
        except Exception:
            pass

    QTimer.singleShot(0, _late_rebind_taskbar_icon)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
