# -*- coding: utf-8 -*-
"""文件面板：路径栏 + 工具栏 + 目录树(可选) + 文件表/图标视图 + 驱动器栏。"""
import os
import stat
import string
import threading
import time
from datetime import datetime

from PySide6.QtCore import (QDir, QItemSelectionModel, QMetaObject, QModelIndex,
                            QPoint, QRect, Q_ARG, QByteArray, QMimeData, QUrl,
                            QRunnable, QSize, Qt, QThreadPool, QTimer, Signal, Slot)
from PySide6.QtGui import (QAction, QDrag, QGuiApplication, QColor, QPainter, QPen,
                           QStandardItem, QStandardItemModel)
from PySide6.QtWidgets import QListView
try:
    from ..common.qss import refresh_style
    from ..common.targets import open_target
except ImportError:
    from common.qss import refresh_style
    from common.targets import open_target
from . import icons, theme
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QComboBox, QCompleter, QFileDialog,
                               QFileSystemModel, QHBoxLayout, QHeaderView,
                               QLabel, QLineEdit,
                               QListView, QMenu, QMessageBox, QPushButton, QRubberBand,
                               QSizePolicy, QSplitter, QStackedWidget, QStyledItemDelegate,
                               QTableView, QToolButton, QTreeView, QVBoxLayout, QWidget)

from .fsmodel import (COL_NAME, COL_SIZE, COL_TYPE, COL_MTIME, Entry, FsModel,
                      FsProxy, _fmt_size, sys_icon)
from .operations import disk_capacity

VIEW_DETAIL, VIEW_ICONS = "detail", "icons"

# 内部拖放专用 MIME：外部程序（聊天窗口/资源管理器）只认 text/uri-list，
# 内部则靠这个自定义类型区分「从 filemap 拖出」与「从外部拖入」。
_DRAG_MIME = "application/x-filemap-paths"

# 系统文件夹式慢双击：两次单击间隔必须落在 [下限, 上限] 窗口内才进入重命名。
# 下限取 max(600ms, Qt 双击阈值)，保证快速双击仍走 doubleClicked「打开/进入目录」；
# 上限防止选中后隔很久（例如上午点一次、下午再点一次）仍被算作慢双击。
SLOW_RENAME_DELAY_MS = 600
SLOW_RENAME_MAX_MS = 3000


def _cf_hdrop_bytes(paths):
    """构造 Windows CF_HDROP(DROPFILES) 原始字节，供 Outlook 等程序识别为附件。

    Outlook 的拖放目标优先请求 CF_HDROP；Qt 虽能从 text/uri-list 自动转换，
    但同时携带 text/plain 时 Outlook 会退而取文本，表现为"粘贴路径"而非附件。
    这里显式提供 CF_HDROP（宽字符路径表），让附件识别不再依赖自动转换。
    """
    if os.name != "nt" or not paths:
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class DROPFILES(ctypes.Structure):
            _fields_ = [("pFiles", wintypes.DWORD),
                        ("pt", wintypes.POINT),
                        ("fNC", wintypes.BOOL),
                        ("fWide", wintypes.BOOL)]

        df = DROPFILES()
        df.pFiles = ctypes.sizeof(DROPFILES)
        df.fWide = 1
        chunks = [bytes(df)]
        for p in paths:
            chunks.append(os.path.abspath(p).encode("utf-16le") + b"\x00")
        chunks.append(b"\x00")
        return b"".join(chunks)
    except Exception:
        return None


def drag_mime_data(paths):
    """构造标准文件拖放数据 + 内部路径清单 + Windows 附件格式。"""
    md = QMimeData()
    md.setUrls([QUrl.fromLocalFile(p) for p in paths])
    text = "\n".join(paths)
    md.setText(text)
    md.setData(_DRAG_MIME, QByteArray(text.encode("utf-8")))
    # 显式 CF_HDROP：Outlook 请求该格式时直接拿到 DROPFILES，作为附件接收。
    hdrop = _cf_hdrop_bytes(paths)
    if hdrop is not None:
        md.setData('application/x-qt-windows-mime;value="CF_HDROP"',
                   QByteArray(hdrop))
    return md


def paths_from_mime(md):
    """从拖放数据还原本地路径；只接受真实存在的路径，避免把任意文本当文件。"""
    if md is None:
        return []
    if md.hasFormat(_DRAG_MIME):
        raw = bytes(md.data(_DRAG_MIME)).decode("utf-8", "replace")
        paths = [p for p in raw.split("\n") if p]
        if paths:
            return paths
    if md.hasUrls():
        # Windows 上 QUrl.toLocalFile() 返回正斜杠，统一成系统路径写法，
        # 否则后续 normcase/abspath 与界面路径对不上。
        paths = [os.path.normpath(u.toLocalFile()) for u in md.urls()
                 if u.isLocalFile() and u.toLocalFile()]
        if paths:
            return paths
    if md.hasText():
        paths = [line.strip() for line in md.text().splitlines() if line.strip()]
        if paths and all(os.path.exists(p) for p in paths):
            return paths
    return []


def url_from_mime(md):
    """从浏览器拖来的链接里提取 http(s) URL；本地文件不误判。"""
    if md is None:
        return ""
    for u in (md.urls() if md.hasUrls() else []):
        url = u.toString().strip()
        if url.lower().startswith(("http://", "https://", "ftp://")):
            return url
    if md.hasText():
        text = md.text().strip()
        if text.lower().startswith(("http://", "https://", "ftp://")) \
                and "\n" not in text:
            return text
    return ""


def entry_from_index(view, index):
    """从任意文件视图的索引取 Entry（兼容代理模型与结果模型）。

    结果视图有多列且 Entry 只挂在首列：无论当前点在哪一列，都先映射到
    第 0 列再取，否则点「大小 / 修改时间」列时打开、右键都会失效。
    """
    if not index.isValid():
        return None
    model = view.model()
    if hasattr(model, "mapToSource"):
        src = model.mapToSource(model.index(index.row(), 0))
        e = src.data(Qt.UserRole) if src.isValid() else None
    else:
        e = model.index(index.row(), 0).data(Qt.UserRole)
    return e if isinstance(e, Entry) else None


class _FileDragViewMixin:
    """文件视图的拖出/拖入：拖出用 uri-list，拖入落到面板或文件夹行。"""

    def init_drag_view(self, pane, accept_drop=True):
        self._drag_pane = pane
        self._drag_accept = accept_drop
        self.setDragEnabled(True)
        self.setAcceptDrops(accept_drop)
        self.setDragDropMode(QAbstractItemView.DragDrop if accept_drop
                             else QAbstractItemView.DragOnly)
        if accept_drop:
            self.setDropIndicatorShown(True)
            self.setDefaultDropAction(Qt.CopyAction)
        self._rubber_origin = None       # 空处按下点（viewport 坐标），None = 不在框选
        self._rubber_band = None         # QRubberBand 懒创建
        self._rubber_base = set()        # 框选前的选择集（Ctrl/Shift 增量用）
        self._drag_was_enabled = True    # 框选期间临时关掉的 dragEnabled 原值
        self._slow_rename_enabled = False  # 仅文件列表/图标视图开启
        self._last_click = None          # (row, monotonic)，判定慢双击的上一击
        self._slow_rename = None         # (row, press_pos)，本次单击待转重命名

    def _event_pos(self, event):
        try:
            return event.position().toPoint()
        except AttributeError:               # 旧版 PySide6
            return event.pos()

    @staticmethod
    def _event_button(event):
        button = getattr(event, "button", None)
        return button() if callable(button) else getattr(event, "button", Qt.LeftButton)

    @staticmethod
    def _event_modifiers(event):
        mods = getattr(event, "modifiers", None)
        return mods() if callable(mods) else (mods or Qt.NoModifier)

    def mousePressEvent(self, event):
        # 空处按下 = 自己画橡皮筋框选；文件行按下 = 交给 Qt 原生拖放。
        # 实测：Qt 在 dragEnabled=True 时把空处起拖也吃掉当 drag，且
        # mouseMove 阶段再关 dragEnabled 已来不及（状态机已在 press 定下），
        # 所以必须在 press 这一刻就接管。
        pos = self._event_pos(event)
        index = self.indexAt(pos)
        left = self._event_button(event) == Qt.LeftButton
        self._drag_press_on_selected = bool(
            index.isValid() and self.selectionModel() is not None
            and self.selectionModel().isSelected(index))
        self._slow_rename = None
        now = time.monotonic()
        if left and index.isValid() and getattr(self, "_slow_rename_enabled", False):
            prev = self._last_click
            app = QApplication.instance()
            delay = max(SLOW_RENAME_DELAY_MS,
                        app.doubleClickInterval() if app else 0) / 1000.0
            # 上限至少比下限宽 2 秒：用户把系统双击阈值调得极大时窗口也不会反向失效。
            window_max = max(SLOW_RENAME_MAX_MS / 1000.0, delay + 2.0)
            gap = now - prev[1] if prev is not None else None
            if (prev is not None and prev[0] == index.row()
                    and self._drag_press_on_selected
                    and gap is not None and delay <= gap <= window_max):
                self._slow_rename = (index.row(), pos)
            # 无论是否触发，本次都成为下一轮的第一击；超时的旧记录不再复用。
            self._last_click = (index.row(), now)
        elif left:
            self._last_click = None
        if left and not index.isValid():
            self._rubber_origin = pos
            self._drag_was_enabled = self.dragEnabled()
            self.setDragEnabled(False)   # press 瞬间关掉，Qt 才不会进 drag 状态机
            mods = self._event_modifiers(event)
            keep = bool(mods & (Qt.ControlModifier | Qt.ShiftModifier))
            self._rubber_base = (set(self._selected_cells()) if keep else set())
            if not keep:
                self.clearSelection()
            super().mousePressEvent(event)
            return
        self._rubber_origin = None
        super().mousePressEvent(event)

    def _selected_cells(self):
        sm = self.selectionModel()
        if sm is None:
            return []
        return [(i.row(), i.column()) for i in sm.selectedIndexes()]

    def mouseMoveEvent(self, event):
        buttons = getattr(event, "buttons", None)
        buttons = buttons() if callable(buttons) else (buttons or Qt.NoButton)
        if self._rubber_origin is not None and (buttons & Qt.LeftButton):
            pos = self._event_pos(event)
            rect = QRect(self._rubber_origin, pos).normalized()
            band = self._rubber_band
            if band is None:
                band = self._rubber_band = QRubberBand(QRubberBand.Rectangle,
                                                       self.viewport())
            band.setGeometry(rect)
            if not band.isVisible():
                band.show()
                band.raise_()
            self._apply_rubber_selection(rect)
            return                        # 不进 Qt 状态机：完全绕开 drag 分支
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        pending = getattr(self, "_slow_rename", None)
        self._slow_rename = None
        pos = self._event_pos(event)
        moved = pending is not None and (pos - pending[1]).manhattanLength() > 4
        if self._rubber_origin is not None:
            self._rubber_origin = None
            if self._rubber_band is not None:
                self._rubber_band.hide()
            self.setDragEnabled(self._drag_was_enabled)
        super().mouseReleaseEvent(event)
        if pending is not None and not moved and getattr(self, "_slow_rename_enabled", False):
            col = 0 if isinstance(self, QListView) else COL_NAME
            idx = self.model().index(pending[0], col)
            if idx.isValid() and idx.flags() & Qt.ItemIsEditable:
                self.edit(idx)

    def _apply_rubber_selection(self, rect):
        """虚线框碰到即选中；Ctrl/Shift 起拖时保留按下前的选择集。"""
        sm = self.selectionModel()
        model = self.model()
        if sm is None or model is None:
            return
        cols = max(1, model.columnCount())
        hit_rows = set()
        for row in range(model.rowCount()):
            first = self.visualRect(model.index(row, 0))
            if not first.isValid():
                continue
            if first.bottom() < rect.top() or first.top() > rect.bottom():
                continue                  # 垂直方向先粗筛，避免逐列测所有行
            if first.intersects(rect):
                hit_rows.add(row)
                continue
            if any(self.visualRect(model.index(row, col)).intersects(rect)
                   for col in range(1, cols)):
                hit_rows.add(row)
        want = set(self._rubber_base)
        want -= {(r, c) for r, c in want if r in hit_rows}
        want |= {(r, c) for r in hit_rows for c in range(cols)}
        have = set(self._selected_cells())
        for r, c in have - want:
            sm.select(model.index(r, c), QItemSelectionModel.Deselect)
        for r, c in want - have:
            sm.select(model.index(r, c), QItemSelectionModel.Select)

    def _drag_entries(self):
        out, seen = [], set()
        # selectedRows() 只在整行被选中时返回行（编程式 select(index) 不算），
        # 用 selectedIndexes() 兼容两列表格与单列图标视图。
        for idx in self.selectionModel().selectedIndexes():
            if not idx.isValid() or idx.row() in seen:
                continue
            seen.add(idx.row())
            e = entry_from_index(self, idx)
            if e is not None and os.path.exists(e.path):
                out.append(e)
        return out

    def startDrag(self, supportedActions):
        entries = self._drag_entries()
        if not entries:
            return
        md = drag_mime_data([e.path for e in entries])
        drag = QDrag(self)
        drag.setMimeData(md)
        pm = sys_icon(entries[0].path, entries[0].is_dir).pixmap(32, 32)
        if not pm.isNull():
            drag.setPixmap(pm)
            drag.setHotSpot(QPoint(16, 16))
        # 一律以复制为默认动作：内部拖到对侧是复制，拖到外部程序也不会
        # 让对方按 Move 处理而删掉来源文件（Ctrl 同样复制，规则统一）。
        drag.exec(Qt.CopyAction | Qt.MoveAction, Qt.CopyAction)

    def _drag_can_drop(self, ev):
        if not self._drag_accept or not getattr(self._drag_pane, "main", None):
            return False
        return bool(paths_from_mime(ev.mimeData()))

    def _drag_accept_event(self, ev):
        # 一律 copy：内部拖到对侧复制，外部拖入也不误删来源文件。
        ev.setDropAction(Qt.CopyAction)
        ev.accept()

    @staticmethod
    def _drag_web_url(ev):
        return url_from_mime(ev.mimeData()) if not paths_from_mime(ev.mimeData()) else ""

    def dragEnterEvent(self, ev):
        if self._drag_can_drop(ev) or self._drag_web_url(ev):
            self._drag_accept_event(ev)
        else:
            ev.ignore()

    def dragMoveEvent(self, ev):
        if self._drag_can_drop(ev) or self._drag_web_url(ev):
            self._drag_accept_event(ev)
        else:
            ev.ignore()

    def dropEvent(self, ev):
        md = ev.mimeData()
        paths = paths_from_mime(md)
        # 浏览器拖来的网页链接：不在本地路径管道里，单独走 .url 创建
        web_url = "" if paths else url_from_mime(md)
        if not self._drag_can_drop(ev) and not web_url:
            ev.ignore()
            return
        pos = ev.position() if hasattr(ev, "position") else ev.pos()
        idx = self.indexAt(QPoint(int(pos.x()), int(pos.y())))
        target = ""
        if idx.isValid():
            e = entry_from_index(self, idx)
            if e is not None and e.is_dir:
                target = e.path
        if not target:
            target = self._drag_pane.current_path()
        if not target or not os.path.isdir(target):
            ev.ignore()
            return
        if web_url:
            main = getattr(self._drag_pane, "main", None)
            if main is not None and hasattr(main, "create_link_from_drop"):
                main.create_link_from_drop(web_url, target)
            ev.acceptProposedAction()
            return
        self._drag_pane.main.drop_paths(paths, target, "copy")
        ev.acceptProposedAction()


class _RenameDelegate(QStyledItemDelegate):
    """行内重命名委托：保证编辑框高度足够显示完整字形（含下划线等下缘）。

    QLineEdit 通用样式 padding:5px 上下 + 边框 1px 占 12px，而表格行高仅 22px，
    编辑器被压到 20px 后文本区只剩 8px < 字体高 11px，下缘被裁。这里给编辑器
    打上 inlineRename 对象名（QSS 用 0 上下 padding），并把几何高度兜底到
    sizeHint()，双保险。
    """
    def createEditor(self, parent, option, index):
        editor = super().createEditor(parent, option, index)
        if isinstance(editor, QLineEdit):
            editor.setObjectName("inlineRename")
            # objectName 变化后需重 polish 才能套上专用 QSS
            editor.style().unpolish(editor)
            editor.style().polish(editor)
        return editor

    def updateEditorGeometry(self, editor, option, index):
        super().updateEditorGeometry(editor, option, index)
        if isinstance(editor, QLineEdit):
            rect = editor.geometry()
            need = max(editor.sizeHint().height(), editor.fontMetrics().height() + 4)
            if rect.height() < need:
                rect.setTop(rect.top() - (need - rect.height()) // 2)
                rect.setHeight(need)
                editor.setGeometry(rect)


class _FileTableView(_FileDragViewMixin, QTableView):
    pass


class _FileIconView(_FileDragViewMixin, QListView):
    pass


class _ResultItemModel(QStandardItemModel):
    """搜索/标签聚合结果模型：按表头排序，提示行（无 Entry）永远沉底。"""

    def sort(self, column, order=Qt.AscendingOrder):
        data_rows, tip_rows = [], []
        # 从下往上 takeRow，保证同 key 的原始先后顺序稳定
        for r in reversed(range(self.rowCount())):
            row = self.takeRow(r)
            e = row[0].data(Qt.UserRole) if row else None
            if isinstance(e, Entry):
                ghost = bool(row[0].data(Qt.UserRole + 5))
                data_rows.append((e, row, ghost))
            else:
                tip_rows.append(row)
        keys = {
            0: lambda e: (not e.is_dir, e.name.lower()),
            1: lambda e: (os.path.dirname(e.path).lower(), e.name.lower()),
            2: lambda e: (os.path.basename(e.path).lower(), e.name.lower()),
            3: lambda e: (e.is_dir, e.size, e.name.lower()),
            4: lambda e: (e.mtime, e.name.lower()),
        }
        key = keys.get(column, keys[3])
        data_rows.sort(key=lambda pair: key(pair[0]),
                       reverse=(order == Qt.DescendingOrder))
        # 失效项无论按哪一列、升序还是降序都沉在有效项之后
        ordered = ([pair for pair in data_rows if not pair[2]]
                   + [pair for pair in data_rows if pair[2]])
        for _e, row, _ghost in ordered:
            self.appendRow(row)
        for row in reversed(tip_rows):
            self.appendRow(row)


class _SmartResultView(_FileDragViewMixin, QTableView):
    """搜索/标签聚合结果：文件名 + 所在目录 + 大小 + 修改时间，共用拖出逻辑。"""
    pass


def drive_letters():
    """枚举驱动器：用 GetLogicalDrives 位掩码，零磁盘 IO（os.path.exists
    对断开的网络盘/软驱可能阻塞数秒，曾导致启动卡死）。"""
    if os.name != "nt":
        return ["/"]
    try:
        import ctypes
        mask = ctypes.windll.kernel32.GetLogicalDrives()
    except Exception:
        mask = 0
    return [ch + ":\\" for i, ch in enumerate(string.ascii_uppercase) if mask >> i & 1]


def _fill_drive_tips_async(buttons):
    """后台线程算各驱动器容量后回填 tooltip，避免启动/建面板时卡 UI。"""
    import threading as _th

    def work():
        for b, d in buttons:
            cap = disk_capacity(d)
            tip = ("%s  可用 %.1f GB / 共 %.1f GB" % (d, cap[1] / 1073741824.0,
                                                   cap[0] / 1073741824.0)) if cap else d
            QMetaObject.invokeMethod(b, "setToolTip",
                                     Qt.QueuedConnection, Q_ARG(str, tip))
    _th.Thread(target=work, daemon=True).start()


class CrumbBar(QWidget):
    """面包屑地址栏（FC UiAddressBar）：路径分段按钮，点击跳转；
    每段带 ▾ 下拉列出其子文件夹；点击空白区进入路径编辑。

    长路径保护：路径深/段名长时若按内容自然伸展，会把 QSplitter 的左右
    面板撑到窗口之外（实测 1280 窗口里 pane 被撑到 1989px），收藏树/文件树
    被压成窄条。这里 ① sizeHint 不参与宽度决策（Ignored + minimumWidth 0）；
    ② 超过 5 段折叠中间为「…」菜单；③ 每段按可用宽度 elide，超长段不再撑开。
    """
    crumb_clicked = Signal(str)
    edit_requested = Signal()
    virtual_return_clicked = Signal()   # 虚拟视图末段：返回进入前的真实目录

    MAX_SEGMENTS = 5          # 超过则折叠中间段（保留盘符 + 末 3 段）
    MAX_SEGMENT_PX = 132      # 单段按钮最大宽度，超出 elide

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("crumbBar")
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setMinimumWidth(0)
        self._path = ""
        self._virtual = None    # (kind, name, return_path)；虚拟态时接管整条面包屑
        self.h = QHBoxLayout(self)
        self.h.setContentsMargins(0, 0, 0, 0)
        self.h.setSpacing(1)

    def set_path(self, path):
        if path == self._path and self._virtual is None:
            return
        self._path = path
        if self._virtual is not None:
            self._virtual = None       # 真实路径写入即退出虚拟显示
        self._rebuild()

    def set_virtual(self, kind, name, return_path):
        """虚拟视图面包屑：⌕ / 搜索名 或 🏷 / 层级标签；末段可点击返回。"""
        self._virtual = (kind, name, return_path)
        self._rebuild_virtual()

    def clear_virtual(self):
        """退出虚拟态：按 _path 恢复普通目录面包屑。"""
        if self._virtual is None:
            return
        self._virtual = None
        self._rebuild()

    def _rebuild_virtual(self):
        while self.h.count():
            it = self.h.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        kind, name, return_path = self._virtual
        root = "⌕" if kind == "smart" else "🏷"
        parts = [root] + ([name] if kind == "smart"
                          else [p for p in str(name).split("/") if p])
        if len(parts) == 1:
            parts.append(name or "（未命名）")
        # 与普通目录面包屑同一套宽度预算：层级再多也不会把面板撑宽。
        budget = max(self.width(), 120)
        n = min(len(parts), self.MAX_SEGMENTS)
        while n > 2 and (budget - n * 4) // n < 28:
            n -= 1
        seg_px = max(24, min(self.MAX_SEGMENT_PX, (budget - n * 4) // n))
        shown = parts
        hidden = []
        if n < len(parts):
            tail = max(1, n - 2)           # 根标识 + … + 末 N 层
            hidden = parts[1:len(parts) - tail]
            shown = [parts[0], "…"] + parts[-tail:]
        fm = self.fontMetrics()
        for i, label in enumerate(shown):
            b = QToolButton()
            b.setText(fm.elidedText(label, Qt.ElideMiddle, seg_px))
            b.setAutoRaise(True)
            b.setFocusPolicy(Qt.NoFocus)
            b.setMinimumWidth(0)
            # 动态属性让主题 QSS 给虚拟段上区别色（不在此处 setStyleSheet）
            b.setProperty("virtual", True)
            refresh_style(b)
            if label == "…":
                b.setToolTip("折叠了 %d 级标签：%s"
                             % (len(hidden), " / ".join(hidden)))
                b.setEnabled(False)
            elif i == len(shown) - 1:
                b.setToolTip("返回原目录：" + return_path)
                b.clicked.connect(lambda _=False: self.virtual_return_clicked.emit())
            else:
                b.setEnabled(False)        # 层级标识段：纯展示，不导航
                b.setToolTip(label)
            self.h.addWidget(b, 0, Qt.AlignLeft)
        self.h.addStretch(1)

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        # 栏宽变化（拖动 splitter / 切换单双栏）后按新宽度重算可见段数与 elide。
        if abs(ev.size().width() - getattr(self, "_built_width", -1)) > 12:
            self._rebuild()

    def _rebuild(self):
        self._built_width = self.width()
        if self._virtual is not None:
            self._rebuild_virtual()     # 缩放/布局变化时保持虚拟标识
            return
        while self.h.count():
            it = self.h.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        path = self._path
        if not path:
            self.h.addStretch(1)
            return
        drive, rest = os.path.splitdrive(path)
        parts = []
        if drive:
            parts.append((drive + "\\", drive + "\\"))
        # 关键：必须以 "D:\\" 为起点，不能用 "D:"——os.path.join("D:", seg)
        # 得到的是盘符相对路径 "D:seg"（isdir/scandir 全部失败）。
        cur = drive + "\\" if drive else ""
        for seg in [s for s in rest.replace("/", "\\").split("\\") if s]:
            cur = os.path.normpath(os.path.join(cur, seg))
            parts.append((seg, cur))

        # 按当前宽度决定能放几段：每段成本 ≈ 文本宽 + ▾ 14px + spacing。
        budget = max(self.width(), 120)
        n = min(len(parts), self.MAX_SEGMENTS)
        while n > 2 and (budget - n * 16) // n < 34:
            n -= 1
        seg_px = max(28, min(self.MAX_SEGMENT_PX, (budget - n * 16) // n))

        hidden = []
        if n < len(parts):
            tail = max(1, n - 2)               # 盘符/首段 + … + 末 N
            hidden = parts[1:len(parts) - tail]
            shown = [(parts[0][0], parts[0][1], False),
                     ("…", "", True)] + \
                    [(l, t, False) for l, t in parts[-tail:]]
        else:
            shown = [(l, t, False) for l, t in parts]

        fm = self.fontMetrics()
        for label, target, collapsed in shown:
            if collapsed:
                b = QToolButton()
                b.setText("…")
                b.setAutoRaise(True)
                b.setFixedWidth(22)
                b.setFocusPolicy(Qt.NoFocus)
                m = QMenu(b)
                for hlabel, htarget in hidden:
                    act = m.addAction("📁 " + hlabel)
                    act.triggered.connect(
                        lambda _=False, pp=htarget: self.crumb_clicked.emit(pp))
                m.addSeparator()
                act = m.addAction("编辑完整路径…")
                act.triggered.connect(lambda _=False: self.edit_requested.emit())
                b.setMenu(m)
                b.setPopupMode(QToolButton.InstantPopup)
                b.setToolTip("折叠了 %d 级目录（点击展开）" % len(hidden))
                self.h.addWidget(b, 0, Qt.AlignLeft)
                continue
            elided = fm.elidedText(label, Qt.ElideMiddle, seg_px)
            b = QToolButton()
            b.setText(elided)
            b.setToolTip(target)
            b.setAutoRaise(True)
            b.setFocusPolicy(Qt.NoFocus)
            b.setMinimumWidth(0)                # 极端窄栏时允许被压缩，不溢出
            b.clicked.connect(lambda _=False, t=target: self.crumb_clicked.emit(t))
            self.h.addWidget(b, 0, Qt.AlignLeft)
            d = QToolButton()
            d.setText("▾")
            d.setAutoRaise(True)
            d.setFixedWidth(14)
            d.setFocusPolicy(Qt.NoFocus)
            d.setPopupMode(QToolButton.InstantPopup)
            m = QMenu(d)
            m.aboutToShow.connect(lambda mm=m, t=target: self._fill_menu(mm, t))
            d.setMenu(m)
            self.h.addWidget(d, 0, Qt.AlignLeft)
        self.h.addStretch(1)

    def _fill_menu(self, menu, target):
        menu.clear()
        try:
            with os.scandir(target) as it:
                dirs = sorted((d.name, d.path) for d in it if d.is_dir())
        except OSError:
            dirs = []
        for name, p in dirs[:200]:
            act = menu.addAction("📁 " + name)
            act.triggered.connect(lambda _=False, pp=p: self.crumb_clicked.emit(pp))
        if not dirs:
            menu.addAction("（无子文件夹）").setEnabled(False)

    def mousePressEvent(self, ev):
        self.edit_requested.emit()
        super().mousePressEvent(ev)


class EntryIconModel(FsProxy):
    """图标视图的数据装饰：DisplayRole 渲染成"图标 名称"。"""

    def data(self, index, role=Qt.DisplayRole):
        # 一旦图标代理启用排序/过滤，proxy 行号 != source 行号；必须先映射，
        # 否则图标视图显示/取到的是另一条目的名字与 Entry。
        e = None
        if index.isValid():
            src = self.mapToSource(index)
            e = self.sourceModel().entry_at(src.row()) if src.isValid() else None
        if role == Qt.DisplayRole and e is not None:
            return e.name
        if role == Qt.UserRole:
            return e
        return super().data(index, role)


class FilePane(QWidget):
    """单侧文件面板：可选目录树 + 详细/图标两种视图。"""
    path_changed = Signal(str)
    status_changed = Signal()
    activate = Signal(object)
    focus_requested = Signal(object)
    quick_searched = Signal(str)     # 快速搜索关键字变化（状态栏显示）
    smart_done = Signal(int, object, bool, bool)  # 智能搜索回传（线程→UI，流式分批；final 收尾；是否截断）
    virtual_changed = Signal()       # 虚拟视图进入/退出：通知 PaneTabs 重算标题

    filter_both = Signal(str)        # Ctrl+Enter：把过滤条件应用到所有面板

    def __init__(self, parent=None, strip_side="left"):
        super().__init__(parent)
        # 普通 QWidget 子类默认不绘制 QSS border/background，必须显式开启
        self.setAttribute(Qt.WA_StyledBackground, True)
        self._make_glow()
        self._history = []
        self.tab_lock = ""      # ""=未锁定 nav=允许导航 sub=仅子文件夹 hard=禁止导航
        self.lock_root = "" 
        self._hist_pos = -1
        self._view_mode = VIEW_DETAIL
        self._tree_visible = False
        self._strip_side = strip_side
        # 刷新前后的视图状态保存/恢复（选中单条目 + 顶部可见条目路径）
        self._nav_snapshot = None
        self._selection_touched = False

        # ---- 模型 ----
        self.model = FsModel(self)
        self.proxy = FsProxy(self)
        self.proxy.setSourceModel(self.model)
        self.model.loaded.connect(self._on_loaded)
        self.model.load_failed.connect(self._on_load_failed)
        self.model.rename_requested.connect(self._on_inline_rename)
        self.smart_done.connect(self._on_smart_results)
        # 区分「模型重置导致的选中清空」与「用户主动改选」
        self._model_resetting = False
        self.model.modelAboutToBeReset.connect(self._on_model_reset_begin)
        self.model.modelReset.connect(self._on_model_reset_end)

        # ---- 路径栏 ----
        self.path_edit = QComboBox()
        self.path_edit.setEditable(True)
        self.path_edit.setObjectName("pathBar")
        self.path_edit.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.path_edit.setMinimumContentsLength(30)
        # 30 字符的 minimumContentsLength 会作为 minimumSizeHint 参与 QSplitter
        # 分配：长路径编辑时把左右面板撑变形。设为 0，实际宽度由 layout stretch
        # 决定，超长文本靠 lineEdit 横向滚动。
        self.path_edit.setMinimumWidth(0)
        self.path_edit.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.path_edit.lineEdit().returnPressed.connect(self._path_submitted)
        # 地址栏自动完成（FC UiAddressBar）：输入时弹出路径建议。
        # 保留自动完成，但 activated 与 returnPressed 都统一走 _path_submitted：
        # 回车时 QComboBox 会连发 activated + returnPressed，且 setCurrentText 还
        # 会延迟派发带旧 index 的 activated；若 activated 读 itemText(i) 与
        # returnPressed 的输入框新值竞争，会触发多次 navigate 互相作废扫描 epoch。
        self._path_cmpl_model = QFileSystemModel(self)
        self._path_cmpl_model.setRootPath("")
        self._path_cmpl_model.setFilter(QDir.Dirs | QDir.Drives | QDir.NoDotAndDotDot)
        _c = QCompleter(self._path_cmpl_model, self)
        _c.setCompletionMode(QCompleter.PopupCompletion)
        _c.setCaseSensitivity(Qt.CaseInsensitive)
        self.path_edit.setCompleter(_c)
        self._path_submitting = False
        self.path_edit.activated.connect(lambda i: self._path_submitted())

        # 面包屑地址栏（UiAddressBar）：分段按钮 + 子文件夹下拉
        self.crumb = CrumbBar()
        self.crumb.crumb_clicked.connect(self.navigate)
        self.crumb.edit_requested.connect(self._edit_path)
        self.crumb.virtual_return_clicked.connect(self.return_to_origin)

        # 地址栏动作工具栏（Address bar - actions toolbar）
        def abar_btn(ic, tip, fn):
            b = QToolButton()
            b.setIcon(ic)
            b.setIconSize(QSize(16, 16))
            b.setAutoRaise(True)
            b.setToolTip(tip)
            b.clicked.connect(fn)
            return b
        self.addr_bar = QHBoxLayout()
        self.addr_bar.setSpacing(2)
        self.addr_bar.addStretch(1)
        from . import icons as _icons
        self.addr_bar.addWidget(abar_btn(_icons.icon("rename"), "编辑路径 (Alt+G)", self._edit_path))
        self.addr_bar.addWidget(abar_btn(_icons.icon("folder_new"), "浏览文件夹…", self._browse_path))
        self.addr_bar.addWidget(abar_btn(_icons.icon("explorer"),
                                         "用系统文件管理器打开当前目录",
                                         self.open_in_system_folder))
        self.addr_bar.addWidget(abar_btn(_icons.icon("copy"), "复制完整路径 (Ctrl+Alt+I)", self._copy_path))
        self.addr_bar.addWidget(abar_btn(_icons.icon("up"), "上级目录", self.go_up))
        # 虚拟视图专用的返回动作：只在搜索/标签聚合态显示
        self.btn_return = abar_btn(_icons.icon("back"), "返回原目录 (Esc)", self.return_to_origin)
        self.btn_return.setText("⏎ 返回")
        self.btn_return.setVisible(False)
        self.addr_bar.addWidget(self.btn_return)

        # ---- 工具栏 ----
        from . import icons as _icons
        self.btn_tree = QPushButton(_icons.icon("tree"), "树")
        self.btn_view = QPushButton(_icons.icon("view"), "视图")
        btn_up = QPushButton(_icons.icon("up"), "上级")
        btn_back = QPushButton(_icons.icon("back"), "后退")
        btn_fwd = QPushButton(_icons.icon("forward"), "前进")
        btn_refresh = QPushButton(_icons.icon("refresh"), "刷新")
        for b in (self.btn_tree, self.btn_view, btn_up, btn_back, btn_fwd, btn_refresh):
            b.setFlat(True)
            b.setIconSize(QSize(16, 16))
        btn_up.clicked.connect(self.go_up)
        btn_back.clicked.connect(self.go_back)
        btn_fwd.clicked.connect(self.go_forward)
        btn_refresh.clicked.connect(self.refresh)
        self.btn_tree.clicked.connect(self.toggle_tree)  # 转发主窗口共享树
        self.btn_view.clicked.connect(self._view_menu)

        # 终端按钮：在当前路径打开系统默认终端
        self.btn_term = QPushButton(icons.icon("terminal"), "终端")
        self.btn_term.setFlat(True)
        self.btn_term.setIconSize(QSize(16, 16))
        self.btn_term.setToolTip("在当前目录打开系统默认终端")
        self.btn_term.clicked.connect(self.open_terminal)

        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("🔍 过滤（a&b 与 / a;b 或 / ~x 排除）")
        self.filter_edit.setToolTip("支持 FreeCommander 运算符：\n"
                                    "a&b 同时包含\na;b 任一包含\n~x 排除\n"
                                    "Ctrl+Enter 应用到两个面板")
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.setMaximumWidth(220)
        self.filter_edit.textChanged.connect(self.set_filter)
        self.filter_edit.installEventFilter(self)

        tools = QHBoxLayout()
        tools.setContentsMargins(4, 4, 4, 0)
        tools.setSpacing(4)
        for w in (btn_back, btn_fwd, btn_up, btn_refresh, self.btn_tree, self.btn_view,
                  self.btn_term):
            tools.addWidget(w)
        tools.addStretch(1)
        tools.addWidget(self.filter_edit)

        # ---- 详细视图（文件表）----
        self.table = _FileTableView()
        self.table.init_drag_view(self)
        self.table._slow_rename_enabled = True
        self.table.setItemDelegate(_RenameDelegate(self.table))
        self.table.setModel(self.proxy)
        self.table.setSelectionBehavior(QTableView.SelectRows)
        self.table.setSelectionMode(QTableView.ExtendedSelection)
        self.table.setEditTriggers(QTableView.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(22)
        hh = self.table.horizontalHeader()
        # 性能关键：不用 ResizeToContents/resizeColumnsToContents——
        # 那会对全部行×列逐个测量，万级条目直接卡死；改固定宽度。
        hh.setSectionResizeMode(COL_NAME, QHeaderView.Stretch)
        for col, width in ((COL_SIZE, 100), (COL_TYPE, 110), (COL_MTIME, 150)):
            hh.setSectionResizeMode(col, QHeaderView.Interactive)
            hh.resizeSection(col, width)
        hh.setStretchLastSection(False)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(COL_NAME, Qt.AscendingOrder)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._context_menu)
        self.table.doubleClicked.connect(self._on_double)
        self.table.selectionModel().selectionChanged.connect(self._on_selection_changed)
        self.table.selectionModel().selectionChanged.connect(lambda *_: self.status_changed.emit())

        # ---- 图标视图 ----
        self.icon_proxy = EntryIconModel(self)
        self.icon_proxy.setSourceModel(self.model)
        self.icons = _FileIconView()
        self.icons.init_drag_view(self)
        self.icons._slow_rename_enabled = True
        self.icons.setItemDelegate(_RenameDelegate(self.icons))
        self.icons.setViewMode(QListView.IconMode)
        self.icons.setResizeMode(QListView.Adjust)
        self.icons.setGridSize(QSize(92, 72))
        self.icons.setSelectionMode(QListView.ExtendedSelection)
        self.icons.setEditTriggers(QListView.NoEditTriggers)
        self.icons.setContextMenuPolicy(Qt.CustomContextMenu)
        self.icons.customContextMenuRequested.connect(self._context_menu)
        self.icons.doubleClicked.connect(self._on_double)
        self.icons.setModel(self.icon_proxy)
        self.icons.selectionModel().selectionChanged.connect(self._on_selection_changed)
        self.icons.selectionModel().selectionChanged.connect(
            lambda *_: self.status_changed.emit())

        # 快速搜索（Quick search）：面板内直接打字即定位；Esc 取消
        self._qs_text = ""
        self.table.viewport().installEventFilter(self)
        self.icons.viewport().installEventFilter(self)
        self.table.installEventFilter(self)
        self.icons.installEventFilter(self)

        # 智能文件夹/标签聚合结果视图（页 2）：五列，标签列直接显示命中标签，
        # 大小与修改时间可直接比对新旧
        self.results_model = _ResultItemModel(0, 5, self)
        self.results_model.setHorizontalHeaderLabels(
            ["文件名", "所在目录", "标签", "大小", "修改时间"])
        self.results_list = _SmartResultView()
        self.results_list.init_drag_view(self, accept_drop=False)
        self.results_list.setModel(self.results_model)
        self.results_list.setFrameShape(QTableView.NoFrame)
        self.results_list.setEditTriggers(QTableView.NoEditTriggers)
        self.results_list.setSelectionBehavior(QTableView.SelectRows)
        self.results_list.setShowGrid(False)
        self.results_list.verticalHeader().setVisible(False)
        self.results_list.verticalHeader().setDefaultSectionSize(22)
        self._set_result_columns()
        # 表头可点击排序；默认由 show_tag / 搜索收尾时按修改时间倒序
        self.results_list.setSortingEnabled(True)
        self.results_list.doubleClicked.connect(self._result_activated)
        self.results_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.results_list.customContextMenuRequested.connect(self._results_menu)
        self._smart_epoch = 0
        self._smart_task = None
        self._smart_info = ("", "", "")
        self._result_mode = "smart"
        self._tag_name = ""
        # 虚拟视图状态：进入前真实目录 + 展示名，重启不持久化
        self._return_path = ""
        self._virtual_name = ""
        self._virtual_kind = ""     # "smart" / "tag"
        self._smart_return_path = ""
        # 最近文档视图记住传入的配置对象（主窗口原地改写），供刷新时重读
        self._recent_cfg = None
        self._filter_tip = self.filter_edit.toolTip()

        self.stack = QStackedWidget()
        self.stack.addWidget(self.table)   # 0 detail
        self.stack.addWidget(self.icons)   # 1 icons
        self.stack.addWidget(self.results_list)  # 2 smart results
        self.stack.currentChanged.connect(lambda *_: self.status_changed.emit())

        # ---- 目录树（每面板可选，QFileSystemModel 自带线程化 IO）----
        # 目录树全局唯一（主窗口左侧），面板内不再各带一棵

        # ---- 驱动器栏 ----
        self.drive_bar = QHBoxLayout()
        self.drive_bar.setContentsMargins(4, 4, 4, 0)
        self.drive_bar.setSpacing(3)
        self._drive_btns = []
        for d in drive_letters():
            b = QPushButton(d)
            b.setFlat(True)
            b.setIcon(sys_icon(d, is_dir=True))
            b.setToolTip(d)   # 容量提示由后台线程补充（disk_usage 可能很慢）
            b.clicked.connect(lambda _=False, dd=d: self.navigate(dd))
            b.setContextMenuPolicy(Qt.CustomContextMenu)
            b.customContextMenuRequested.connect(
                lambda pos, dd=d, bb=b: self._drive_menu(dd, bb))
            self._drive_btns.append((b, d))
            self.drive_bar.addWidget(b)
        _fill_drive_tips_async(self._drive_btns)
        self.drive_bar.addStretch(1)

        # 驱动器占用空间信息栏（Drive occupied space info）
        self.drive_info = QLabel("")
        self.drive_info.setObjectName("driveInfo")
        self.drive_info.setFixedHeight(16)

        # Go up strips：面板外沿的上级目录条带（点一次进一级）
        self.up_strip = QToolButton()
        self.up_strip.setObjectName("upStrip")
        self.up_strip.setText("▲\n上\n级")
        self.up_strip.setToolTip("打开上级文件夹")
        self.up_strip.setFixedWidth(14)
        self.up_strip.clicked.connect(self.go_up)

        list_row = QHBoxLayout()
        list_row.setContentsMargins(0, 0, 0, 0)
        list_row.setSpacing(0)
        if self._strip_side == "left":
            list_row.addWidget(self.up_strip)
        list_row.addWidget(self.stack, 1)
        if self._strip_side == "right":
            list_row.addWidget(self.up_strip)

        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        path_row = QHBoxLayout()
        path_row.setContentsMargins(4, 4, 4, 0)
        path_row.setSpacing(4)
        path_row.addWidget(self.crumb, 1)
        path_row.addWidget(self.path_edit, 1)
        self.path_edit.setVisible(False)   # 面包屑为主显示，✏/Alt+G 才出现编辑框
        path_row.addLayout(self.addr_bar)
        v.addLayout(path_row)
        v.addLayout(tools)
        v.addLayout(list_row, 1)
        v.addLayout(self.drive_bar)
        v.addWidget(self.drive_info)

    def _drive_menu(self, d, btn):
        """驱动器按钮右键菜单（FC Drivebar 上下文菜单精简版）。"""
        m = QMenu(self)
        a_open = m.addAction("打开 " + d)
        a_open.triggered.connect(lambda: self.navigate(d))
        a_exp = m.addAction("在资源管理器中打开")
        a_exp.triggered.connect(lambda target=d: self._prompt_open_target(target))
        m.exec(btn.mapToGlobal(btn.rect().bottomLeft()))

    def _prompt_open_target(self, target):
        """统一走公共 open_target；按返回值提示，不再内联平台分支。"""
        from PySide6.QtWidgets import QMessageBox
        err = open_target(target)
        if err:
            QMessageBox.warning(self, "打开失败", err)
            return False
        return True

    # ---- 地址栏动作 ----
    def _edit_path(self):
        if self._virtual_name:
            main = getattr(self, "main", None)
            if main is not None:
                main.st_label.setText(
                    "虚拟视图：按 Esc 或点击地址栏末段返回原目录（路径编辑暂不可用）")
            return
        self.path_edit.setVisible(True)
        self.path_edit.setFocus()
        self.path_edit.lineEdit().selectAll()

    def _browse_path(self):
        d = QFileDialog.getExistingDirectory(self, "浏览文件夹", self.model.path or "")
        if d:
            self.navigate(d)

    def _copy_path(self):
        QGuiApplication.clipboard().setText(self.model.path)

    def open_in_system_folder(self):
        """地址栏快捷按钮：用系统文件管理器（资源管理器）打开当前目录。"""
        path = self.model.path or ""
        if not path or not os.path.isdir(path):
            return ""
        return path if self._prompt_open_target(path) else ""

    # ---- 视图模式 --------------------------------------------------------
    def set_view_mode(self, mode):
        self._view_mode = mode
        # 切换视图时再同步一次：避免有调用方绕过过滤框直接改了某一个代理，
        # 造成详细列表与图标视图显示/计数不一致。
        self.set_filter(self.filter_edit.text())
        self.stack.setCurrentIndex(0 if mode == VIEW_DETAIL else 1)

    def set_filter(self, text):
        """两个视图代理共用同一份过滤条件（详细列表 + 大图标）。"""
        text = text or ""
        self.proxy.set_filter(text)
        self.icon_proxy.set_filter(text)

    def _view_menu(self):
        m = QMenu(self)
        a1 = m.addAction("详细列表")
        a2 = m.addAction("大图标")
        a1.triggered.connect(lambda: self.set_view_mode(VIEW_DETAIL))
        a2.triggered.connect(lambda: self.set_view_mode(VIEW_ICONS))
        m.exec(self.btn_view.mapToGlobal(self.btn_view.rect().bottomLeft()))

    # ---- 目录树 ----------------------------------------------------------
    def toggle_tree(self, on=None):
        # 树是共享的：转发给主窗口
        if hasattr(self, "main") and self.main:
            self.main.toggle_tree()

    # ---- 导航 ------------------------------------------------------------
    def navigate(self, path, push_history=True, bypass_lock=False):
        path = path.strip()
        if not path:
            return
        path = os.path.normpath(os.path.expandvars(os.path.expanduser(path)))
        if not os.path.isdir(path):
            self._set_path_text(self.model.path)
            return
        # 目录导航必须回到文件列表视图：否则从智能文件夹结果页（页 2）
        # 点收藏/树/面包屑后，model 已加载但界面还停在结果页，看起来"无响应"。
        if self.stack.currentIndex() == 2:
            self.stack.setCurrentIndex(0 if self._view_mode == VIEW_DETAIL else 1)
        if not bypass_lock:
            lock = getattr(self, "tab_lock", "")
            if lock == "hard":
                self._set_path_text(self.model.path)
                return
            if lock == "sub":
                root = os.path.normcase(getattr(self, "lock_root", "") or self.model.path)
                new = os.path.normcase(path)
                if new != root and not new.startswith(root.rstrip("\\") + "\\"):
                    self._set_path_text(self.model.path)
                    return
        # 真正提交导航后才退出虚拟态：同路径提前 return 也必须走这里。
        # 顺带 +1 epoch 作废尚未回传的旧搜索批次（异步导航期间 model.path 还没变，
        # 只比较 model.path 会在窗口期漏判）。
        self._exit_virtual()
        if push_history and self._hist_pos >= 0 and path == self._history[self._hist_pos]:
            # 不能用 model.refresh()：它读 model.path，而异步扫描可能还没完成，
            # model.path 仍是上一个目录，会把刚提交的导航"回退"到旧目录。
            # 直接按请求路径重新扫描，重复 navigate 同路径也是幂等的。
            self.model.load(path)
            return
        if push_history:
            self._history = self._history[:self._hist_pos + 1]
            self._history.append(path)
            if len(self._history) > 100:
                self._history.pop(0)
            self._hist_pos = len(self._history) - 1
        self._set_path_text(path)
        self._update_drive_info(path)
        self.model.load(path)

    def _set_path_text(self, path):
        self.path_edit.blockSignals(True)
        self.path_edit.setCurrentText(path)
        if self.path_edit.findText(path) < 0:
            self.path_edit.addItem(path)
            while self.path_edit.count() > 15:   # 历史封顶，下拉不无限膨胀
                self.path_edit.removeItem(0)
        self.path_edit.blockSignals(False)
        self.path_edit.setToolTip(path)
        # 虚拟态下 F5 / 切回标签会触发目录回写：path_edit 是隐藏的，
        # 但面包屑必须保持虚拟标识，不能被 model.path 覆盖。
        if not self._virtual_name:
            self.crumb.set_path(path)

    # ---- 虚拟视图（智能搜索 / 标签聚合）------------------------------
    def _enter_virtual(self, kind, name):
        """记录返回点并接管标题/面包屑；已在虚拟态时保留最初的返回点。"""
        if not self._virtual_name:
            self._return_path = self.model.path or os.path.expanduser("~")
        self._virtual_kind = kind
        self._virtual_name = name
        self.filter_edit.setEnabled(False)
        self.filter_edit.setToolTip(
            "虚拟视图下过滤不可用；按 Esc 或点击地址栏末段返回原目录")
        self.btn_return.setVisible(True)
        self.btn_return.setToolTip("返回原目录：" + self._return_path + " (Esc)")
        self.crumb.set_virtual(kind, name, self._return_path)
        self.virtual_changed.emit()
        self.status_changed.emit()

    def _exit_virtual(self):
        """清除虚拟态并恢复真实目录标识；返回 False 表示本来就不在虚拟态。"""
        if not self._virtual_name:
            return False
        self._virtual_name = ""
        self._virtual_kind = ""
        self._return_path = ""
        self._smart_return_path = ""
        self._result_mode = "smart"   # 防止 _refresh_tag_view 事后把本面板切回旧聚合
        self._tag_name = ""
        self._smart_info = ("", "", "")
        self._cancel_smart()          # 丢弃结果并让后台搜索真正停下
        self.filter_edit.setEnabled(True)
        self.filter_edit.setToolTip(self._filter_tip)
        self.btn_return.setVisible(False)
        self.crumb.clear_virtual()
        self.virtual_changed.emit()
        self.status_changed.emit()
        return True

    def return_to_origin(self):
        """面包屑末段 / 返回按钮：回到进入虚拟视图前的真实目录。"""
        main = getattr(self, "main", None)
        if main is not None and hasattr(main, "return_from_virtual"):
            return main.return_from_virtual(self)
        target = self._return_path or self.model.path
        if target:
            self.navigate(target, bypass_lock=True)

    def _path_submitted(self):
        # 同一次回车可能同时触发 activated / returnPressed / setCurrentText
        # 延迟派发的 activated；只认第一次，避免多次 navigate 互相作废扫描。
        if self._path_submitting:
            return
        self._path_submitting = True
        try:
            # 直接读输入框文本：currentText() 在下拉项含相同前缀时可能返回被
            # 自动匹配的历史项，而非用户刚粘贴/输入的内容。
            text = self.path_edit.lineEdit().text().strip()
            self.navigate(text)
            self.path_edit.setVisible(False)
        finally:
            # 延迟派发的 activated 可能在事件循环下一轮才到，延后解锁
            QTimer.singleShot(0, self._clear_path_submitting)

    def _clear_path_submitting(self):
        self._path_submitting = False

    def go_up(self):
        p = self.model.path
        parent = os.path.dirname(p) if p else None
        if parent and parent != p:
            self.navigate(parent)

    def go_back(self):
        if self._hist_pos > 0:
            self._hist_pos -= 1
            self.navigate(self._history[self._hist_pos], push_history=False)

    def go_forward(self):
        if self._hist_pos < len(self._history) - 1:
            self._hist_pos += 1
            self.navigate(self._history[self._hist_pos], push_history=False)

    def refresh(self):
        """刷新当前视图：最近文档重建列表，其余仍刷真实目录。

        最近文档是配置驱动的结果视图，model.refresh() 只会扫真实目录，
        所以 Ctrl+R / 切标签 / 目录监听触发的刷新必须在这里分流。
        """
        if getattr(self, "_result_mode", "") == "recent" and \
                self.stack.currentIndex() == 2:
            self.refresh_recent()
            return
        self._snapshot_nav_state()
        self.model.refresh()

    def current_path(self):
        return self.model.path

    # ---- 刷新前后的视图状态保持 ----------------------------------------
    def _snapshot_nav_state(self):
        """在刷新发起的瞬间记录状态；只有刷新完成仍是同一目录才会恢复。"""
        self._selection_touched = False
        path = self.model.path
        if not path or self.stack.currentIndex() == 2:
            self._nav_snapshot = None       # 智能搜索结果页不参与
            return
        view = self._cur_view()
        cur = self.current_entry()
        top = self._first_visible_entry(view)
        self._nav_snapshot = {
            "path": path,
            "view": 0 if view is self.table else 1,
            "current": cur.path if cur else None,
            "top": top.path if top else None,
        }

    def _first_visible_entry(self, view):
        """当前视图最上面可见行的条目（用于把滚动位置还原到同一条目）。"""
        try:
            idx = view.indexAt(QPoint(0, 0))
            if not idx.isValid():
                return None
            proxy = self.proxy if view is self.table else self.icon_proxy
            src = proxy.mapToSource(proxy.index(idx.row(), 0))
            return src.data(Qt.UserRole)
        except Exception:
            return None

    def _restore_nav_state(self, path):
        """加载完成后恢复选中与滚动；换目录/用户已改选/条目失效则相应跳过。"""
        snap = self._nav_snapshot
        self._nav_snapshot = None
        if not snap or snap.get("path") != path:
            return                          # 导航到新目录：不恢复旧目录的位置
        view = self.table if snap["view"] == 0 else self.icons
        proxy = self.proxy if snap["view"] == 0 else self.icon_proxy

        # 选中：快照里的 current 在用户改选时已被 _on_selection_changed 更新，
        # 因此这里恢复的始终是用户最新的选择。
        if snap.get("current"):
            target = None
            for i, e in enumerate(self.model.entries):
                if e.path == snap["current"]:
                    target = i
                    break
            if target is not None:
                pr = proxy.mapFromSource(self.model.index(target, 0)).row()
                if pr >= 0:
                    idx = proxy.index(pr, 0)
                    view.setCurrentIndex(idx)
                    if view is self.table:
                        view.selectRow(pr)

        # 滚动：按顶部可见条目的新行号定位（不保存像素偏移）
        if snap.get("top"):
            for i, e in enumerate(self.model.entries):
                if e.path == snap["top"]:
                    pr = proxy.mapFromSource(self.model.index(i, 0)).row()
                    if pr >= 0:
                        view.scrollTo(proxy.index(pr, 0),
                                      QAbstractItemView.PositionAtTop)
                    break

    def _on_loaded(self, path):
        self._set_path_text(path)
        self.path_changed.emit(path)
        # 等代理模型按新数据重排完成（layoutChanged）后再恢复位置
        QTimer.singleShot(0, lambda p=path: self._restore_nav_state(p))

    _drive_info_cache = {}   # 盘符 -> (时间戳, 文本, 百分比)，避免频繁 disk_usage
    _drive_pending = set()   # 同一盘符的后台取数只发一份

    def _update_drive_info(self, path):
        """刷新驱动器占用条（蓝色=已用，剩余=可用）。60 秒缓存。

        网络盘/休眠盘的 disk_usage 首访可能阻塞数秒，导航时绝不能在 UI 线程
        同步调用；缓存未命中改后台取数，先显示「计算中」，结果排队回主线程。
        """
        try:
            import shutil as _sh
            import time as _time
            drv = os.path.splitdrive(os.path.abspath(path or os.getcwd()))[0].upper()
            self._drive_requested = drv
            cached = self._drive_info_cache.get(drv)
            if cached and _time.time() - cached[0] < 60:
                _, text, pct = cached
                self.drive_info.setText(text)
                self._apply_drive_style(pct)
                return
            if drv in self._drive_pending:
                return
            self._drive_pending.add(drv)
            self.drive_info.setText("%s 计算中…" % (drv or "磁盘"))

            def work(p=path or os.getcwd(), d=drv):
                cap = disk_capacity(p)
                if cap is not None:
                    total, free, _used, pct = cap
                    text = "%s 已用 %d%%    可用 %.1f GB / 共 %.1f GB" % (
                        os.path.splitdrive(os.path.abspath(p))[0],
                        pct, free / 1073741824.0, total / 1073741824.0)
                    self._drive_info_cache[d] = (_time.time(), text, pct)
                    QMetaObject.invokeMethod(self, "_apply_drive_info_cached",
                                             Qt.QueuedConnection, Q_ARG(str, d))
                self._drive_pending.discard(d)

            threading.Thread(target=work, daemon=True).start()
        except OSError:
            self.drive_info.setText("")

    @Slot(str)
    def _apply_drive_info_cached(self, drv):
        """后台结果回主线程落地；已切到别的盘时丢弃旧结果。"""
        if getattr(self, "_drive_requested", None) != drv:
            return
        cached = self._drive_info_cache.get(drv)
        if not cached:
            return
        _, text, pct = cached
        self.drive_info.setText(text)
        self._apply_drive_style(pct)

    def _apply_drive_style(self, pct):
        """占用条配色随主题；色值与渐变模板集中于 theme.py 的令牌表。"""
        from PySide6.QtWidgets import QApplication
        light = QApplication.instance().property("theme") == "light"
        self.drive_info.setStyleSheet(
            theme.drive_info_qss(pct, "light" if light else "dark"))

    def _on_load_failed(self, path, err):
        self.path_changed.emit(path)
        self.status_changed.emit()

    # ---- 选择（两种视图通用）---------------------------------------------
    def _on_model_reset_begin(self):
        self._model_resetting = True

    def _on_model_reset_end(self):
        # 让本次 reset 连锁触发的 selectionChanged 全部走完再解除标记
        QTimer.singleShot(0, lambda: setattr(self, "_model_resetting", False))

    def _on_selection_changed(self, *_):
        if self._model_resetting or self._nav_snapshot is None:
            return
        # 刷新发起后用户若改选，记下新选择：刷新完成后按它恢复，
        # 而不是恢复发起瞬间保存的旧选择（模型 reset 会清空当前选中）。
        self._selection_touched = True
        cur = self.current_entry()
        self._nav_snapshot["current"] = cur.path if cur else None

    def _cur_view(self):
        idx = self.stack.currentIndex()
        if idx == 2:
            return self.results_list
        return self.table if idx == 0 else self.icons

    def selected_entries(self):
        # 图标视图用的是另一套代理，必须按当前视图自己的模型映射，
        # 否则拖放/复制会取到错误的文件。结果视图同理（聚合视图下 F2/F5 等
        # 主窗口操作应作用于选中的结果项，而不是背后目录里的文件）。
        view = self._cur_view()
        rows = sorted({i.row() for i in view.selectionModel().selectedIndexes()
                       if i.isValid()})
        out = []
        for r in rows:
            e = entry_from_index(view, view.model().index(r, 0))
            if e is not None:
                out.append(e)
        return out

    def current_entry(self):
        view = self._cur_view()
        return entry_from_index(view, view.currentIndex())

    def select_single(self, entry):
        if entry is None:
            return
        for r, e in enumerate(self.model.entries):
            if e.path == entry.path:
                pr = self.proxy.mapFromSource(self.model.index(r, 0)).row()
                self._cur_view().selectRow(pr) if hasattr(self._cur_view(), "selectRow") \
                    else self._cur_view().setCurrentIndex(self.proxy.index(pr, 0))
                return

    # ---- 交互 ------------------------------------------------------------
    def _on_inline_rename(self, entry, new_name):
        """模型 setData 收到的新名称：交给主窗口复用 F2 的同一条落盘链。"""
        main = getattr(self, "main", None)
        if main is not None and hasattr(main, "rename_entry"):
            main.rename_entry(entry, new_name, pane=self)

    def _on_double(self, index):
        # 详细列表与大图标共用本槽，但两者各有代理且排序方向可以不同：
        # 必须按发送者取对应视图的 Entry，否则降序后图标首行会打开主代理
        # 同行的另一个文件（如首行 aaa.txt 却打开 ccc.txt）。
        sender = self.sender()
        view = sender if sender in (self.table, self.icons) else self._cur_view()
        e = entry_from_index(view, index)
        if e:
            self.activate.emit(e)

    def build_context_menu(self, sel=None):
        """构建文件/目录右键菜单，返回 (menu, 查看目标)；不 exec，便于测试。"""
        # 菜单显示与动作执行必须同口径：主窗口的批量重命名/解压/压缩/MD5
        # 都作用于 selected_entries()。旧实现只看 current_entry()，右键多选
        # 时 current ≠ selection，会出现「显示解压 zip、实际处理别的条目」。
        sel = self.selected_entries() if sel is None else sel
        e = sel[0] if len(sel) == 1 else None
        view_e = None
        menu = QMenu(self)
        if sel:
            suffix = "（%d 项）" % len(sel) if len(sel) > 1 else ""
            if e is not None:
                a_open = menu.addAction("打开" if e.is_dir else "打开（系统默认程序）")
                a_open.triggered.connect(lambda: self.activate.emit(e))
                menu.addSeparator()
            # 「查看」与 F3 同义：文件进只读查看器，目录进快速查看面板。
            # 多选时跟随当前行，与 F3 的行为口径一致。
            view_e = e or self.current_entry()
            if view_e is not None and getattr(self, "main", None) is not None:
                a_view = menu.addAction("查看 (F3)" + suffix)
                # triggered 会带 checked(bool)，必须显式吞掉再传查看目标
                a_view.triggered.connect(
                    lambda _checked=False, v=view_e: self.main.view_entry(v))
                menu.addSeparator()
            if getattr(self, "main", None) is not None:
                a_copy = menu.addAction("复制 (Ctrl+C)" + suffix)
                a_copy.triggered.connect(self.main.clipboard_copy)
                a_cut = menu.addAction("剪切 (Ctrl+X)" + suffix)
                a_cut.triggered.connect(self.main.clipboard_cut)
            a_copy_name = menu.addAction("复制文件名" + suffix)
            a_copy_name.triggered.connect(
                lambda s=list(sel): QGuiApplication.clipboard().setText(
                    "\n".join(x.name for x in s)))
            a_copy_path = menu.addAction("复制完整路径" + suffix)
            a_copy_path.triggered.connect(
                lambda s=list(sel): QGuiApplication.clipboard().setText(
                    "\n".join(x.path for x in s)))
            if e is not None and e.ext.lower() == "url" and getattr(self, "main", None):
                a_link = menu.addAction("复制链接地址")
                a_link.triggered.connect(lambda: self.main.copy_link_url(e.path))
            if e is not None:
                a_rename = menu.addAction("重命名 (F2)")
                a_rename.triggered.connect(self.main.rename_selected)
            a_batch = menu.addAction("批量重命名…")
            a_batch.triggered.connect(self.main.batch_rename)
            menu.addSeparator()
            if any(not x.is_dir and x.ext.lower() == "zip" for x in sel):
                a_unzip = menu.addAction("解压到此处")
                a_unzip.triggered.connect(self.main.unpack_here)
            a_zip = menu.addAction("压缩为 ZIP…")
            a_zip.triggered.connect(self.main.zip_selected)
            a_md5 = menu.addAction("计算 MD5")
            a_md5.triggered.connect(self.main.calc_md5)
            # 标签：命名层级标签，勾选切换 / 底部新建（快捷键 T 复用同一菜单）
            if getattr(self, "main", None):
                menu.addMenu(self.main.build_tag_menu(self, menu))
                menu.addSeparator()
            a_del = menu.addAction("删除到回收站 (Delete / F8)")
            a_del.triggered.connect(self.main.delete_selected)
            a_purge = menu.addAction("永久删除 (Shift+Delete)")
            a_purge.triggered.connect(self.main.purge_selected)
        a_paste = menu.addAction("粘贴到此处 (Ctrl+V)")
        a_paste.triggered.connect(self.main.paste_into_pane)
        menu.addSeparator()
        # 文件夹独立成一级项；文件类型单独进「新建文件」子菜单，与顶部菜单
        # 结构一致。子菜单用 aboutToShow 每次弹出前重填，不是一次性快照：
        # 装了带 ShellNew 的软件或改了 filemap.json 后下一次展开即可见。
        main = getattr(self, "main", None)
        a_newdir = menu.addAction("新建文件夹 (F7)")
        if main is not None and callable(getattr(main, "new_folder", None)):
            a_newdir.triggered.connect(main.new_folder)
        else:
            a_newdir.setEnabled(False)
        if main is not None:
            m_new_file = menu.addMenu("新建文件")
            # 假主窗口（回归垫片）可能没有这个方法，用 getattr 兜底，
            # 避免右键菜单在离屏测试里抛 AttributeError。
            fill = getattr(main, "_fill_new_file_menu", None)
            if callable(fill):
                # 构建时先填一次：保证菜单项文字立即可读（也便于测试断言），
                # 真正弹出前 aboutToShow 再重填一次以反映最新的系统注册。
                fill(m_new_file)
                m_new_file.aboutToShow.connect(
                    lambda mm=m_new_file: fill(mm))
        a_open_shell = menu.addAction("在此处打开终端")
        a_open_shell.triggered.connect(self.open_terminal)
        a_props = menu.addAction("刷新")
        a_props.triggered.connect(self.refresh)
        return menu, view_e

    def _context_menu(self, pos: QPoint):
        menu, _view_e = self.build_context_menu()
        menu.exec(self._cur_view().viewport().mapToGlobal(pos))

    def open_terminal(self):
        """在当前活动面板路径打开系统默认终端（优先 Windows Terminal）。"""
        import shutil
        import subprocess
        import sys

        path = self.model.path or os.getcwd()
        if os.name == "nt":
            flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
            try:
                if shutil.which("wt"):
                    subprocess.Popen(["wt.exe", "-d", path or "."], creationflags=flags)
                else:
                    # cwd 已经把工作目录设好了，绝不再拼 'cd /d "{path}"'：
                    # 目录名含 " & 时会被 cmd 当成命令分隔符执行任意命令。
                    subprocess.Popen(["cmd", "/K"], cwd=path, creationflags=flags)
            except Exception:
                try:
                    subprocess.Popen(["powershell"], cwd=path, creationflags=flags)
                except Exception:
                    pass
            return

        # macOS / Linux：先探测可执行文件再启动，避免 Popen 找不到 cmd /
        # powershell 时被静默吞掉（旧实现在这两个平台上点了完全没反应）。
        if sys.platform == "darwin":
            candidates = [("open", ["-a", "Terminal", path])]
        else:
            candidates = [
                ("gnome-terminal", ["--working-directory", path]),
                ("konsole", ["--new-tab", "--workdir", path]),
                ("xfce4-terminal", ["--working-directory", path]),
                ("mate-terminal", ["--working-directory", path]),
                ("tilix", ["--working-directory", path]),
                ("xterm", ["-e", "sh"]),
                ("x-terminal-emulator", ["-e", "sh"]),
            ]
        for program, args in candidates:
            if not shutil.which(program):
                continue
            try:
                subprocess.Popen([program] + args, cwd=path)
                return
            except OSError:
                continue
        # 无图形终端（SSH / 服务器环境）：退回系统默认程序打开目录，至少
        # 让用户看到位置，而不是点按钮后毫无反馈。
        err = open_target(path)
        if err:
            QMessageBox.warning(self, "打开终端失败", "未找到可用的终端程序：%s" % err)

    # ---- 智能文件夹 / 标签聚合（四列结果视图）----------------------------
    def _append_result_row(self, e, ghost=False, lookup=None, time_text=None):
        """结果视图追加一行：文件名 + 所在目录 + 大小 + 时间；失效项灰显。

        time_text 供「最近文档」覆盖成访问时间；Entry.mtime 仍存访问时刻，
        排序键保持统一（第 4 列按时间倒序）。
        """
        from . import tags as _tags
        root = self.results_model.invisibleRootItem()
        it = QStandardItem(e.name)
        if not ghost:
            it.setIcon(sys_icon(e.path, e.is_dir))
        it.setData(e, Qt.UserRole)
        it.setData(ghost, Qt.UserRole + 5)   # 排序时失效项沉底
        loc_text = os.path.dirname(e.path) or e.path
        if ghost:
            loc_text = "%s — %s" % (_tags.GHOST_TEXT, loc_text)
        loc = QStandardItem(loc_text)
        cfg = getattr(getattr(self, "main", None), "cfg", None) or {}
        tag_names = _tags.names_for(cfg, e.path)
        tag_cell = QStandardItem("  ".join(tag_names))
        size = QStandardItem("—" if ghost else ("" if e.is_dir else _fmt_size(e.size)))
        mtime = QStandardItem(time_text or ("—" if ghost else e.mtime_text()))
        size.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
        size.setToolTip("已失效" if ghost else "%d 字节" % e.size)
        mtime.setToolTip(time_text or ("已失效" if ghost else (e.mtime_text() or "未知")))
        if getattr(self, "_result_mode", "") in ("tag", "links"):
            # 聚合/链接视图：完整路径 + 全部标签及各自描述 + 链接描述
            tip = _tags.file_tooltip(cfg, e.path, ghost=ghost, lookup=lookup)
        else:
            tip = e.path + (("\n" + _tags.GHOST_TEXT) if ghost else "")
        it.setToolTip(tip)
        loc.setToolTip(tip)
        tag_cell.setToolTip(_tags.file_tooltip(cfg, e.path, ghost=ghost,
                                               lookup=lookup)
                            if tag_names else "无标签")
        if ghost:
            light = QApplication.instance() is not None and \
                QApplication.instance().property("theme") == "light"
            gray = QColor("#8d94a0" if light else "#7b8496")
            for cell in (it, loc, tag_cell, size, mtime):
                cell.setForeground(gray)
        root.appendRow([it, loc, tag_cell, size, mtime])

    def _set_result_headers(self, last="修改时间"):
        """结果视图第 4 列随虚拟视图切换：最近文档显示「访问时间」。"""
        self.results_model.setHorizontalHeaderLabels(
            ["文件名", "所在目录", "标签", "大小", last])

    def _set_result_columns(self, stretch_col=0, widths=(240, 240, 130, 84, 140)):
        """统一设置结果视图列宽：只有一列吃剩余空间，其余给固定宽度。

        默认让文件名拉伸；最近文档改成让「所在目录」拉伸、文件名固定
        240px，避免路径列过宽时把最左的文件名列挤到只剩一个字。
        """
        h = self.results_list.horizontalHeader()
        h.setStretchLastSection(False)
        for i in range(5):
            h.setSectionResizeMode(i, QHeaderView.Stretch
                                   if i == stretch_col else QHeaderView.Interactive)
        for i, w in enumerate(widths):
            if i != stretch_col:
                h.resizeSection(i, w)

    def sort_results(self, column=4, order=Qt.DescendingOrder):
        """表头指示与模型排序同步；默认列 4（修改时间）倒序，最新在前。"""
        header = self.results_list.horizontalHeader()
        header.blockSignals(True)
        header.setSortIndicator(column, order)
        header.blockSignals(False)
        self.results_model.sort(column, order)

    def _placeholder_row(self, text):
        """提示行：占满五列，无 Entry 数据，排序时永远沉底。"""
        tip = QStandardItem(text)
        tip.setFlags(Qt.NoItemFlags)
        return [tip] + [QStandardItem("") for _ in range(4)]

    def _cancel_smart(self):
        """作废旧搜索：epoch 挡住迟到批次，Event 让后台 os.walk 立即停。"""
        self._smart_epoch += 1
        task = getattr(self, "_smart_task", None)
        if task is not None:
            task.cancel()
            self._smart_task = None

    def show_smart(self, name, scope, query):
        """打开智能文件夹：在 scope 内递归搜索 query，结果展示在当前面板。"""
        scope = os.path.abspath(os.path.expanduser(scope or "."))
        self._cancel_smart()
        self._result_mode = "smart"
        self._tag_name = ""
        self._smart_info = (name, scope, query)
        self._enter_virtual("smart", name or query or "搜索")
        self._smart_return_path = self._return_path   # 回传时校验用户是否已真实导航
        self._smart_truncated = False
        self.results_model.removeRows(0, self.results_model.rowCount())
        self._set_result_headers()
        self._set_result_columns()
        root = self.results_model.invisibleRootItem()
        if not os.path.isdir(scope):
            root.appendRow(self._placeholder_row(f"（无效的搜索范围：{scope}）"))
            self.stack.setCurrentWidget(self.results_list)
            return
        # 用户给了条件但全部无法解析（如 date:7、未知 tag:）：明确提示而非
        # 静默展出整棵目录，也不必白跑一遍后台 walk。
        groups = compile_query(query, getattr(getattr(self, "main", None), "cfg", None))
        if query_is_never(groups):
            root.appendRow(self._placeholder_row(
                "（查询条件无效，未匹配任何文件：请检查 date:/tag: 等写法）"))
            self.stack.setCurrentWidget(self.results_list)
            self.status_changed.emit()
            return
        root.appendRow(self._placeholder_row(
            f"⌛ 正在搜索：{query or '*'} （范围：{scope}）"))
        self.stack.setCurrentWidget(self.results_list)
        main = getattr(self, "main", None)
        task = _SmartSearch(self, self._smart_epoch, scope, query,
                            getattr(self.model, "show_hidden", False),
                            getattr(main, "cfg", None))
        self._smart_task = task
        QThreadPool.globalInstance().start(task)

    def show_tag(self, name, cfg):
        """标签聚合：纯内存字典遍历，零目录扫描；失效项灰显。"""
        from . import tags as _tags
        self._cancel_smart()            # 作废尚未完成的智能搜索
        self._result_mode = "tag"
        self._tag_name = name
        self._smart_info = (name, "", "")
        self._enter_virtual("tag", name)   # 标签被删/改名也不影响标题：只显示原名
        self._smart_truncated = False
        self.results_model.removeRows(0, self.results_model.rowCount())
        self._set_result_headers()
        self._set_result_columns()
        lookup = _tags.Lookup(cfg)     # 一次聚合只建一次哈希索引 / 每条路径只 stat 一次
        rows = _tags.aggregate(cfg, name, lookup=lookup)
        # 同一 lookup 下再算一次全标签聚合：零额外 stat，缓存给状态栏复用，
        # 避免 smart_status 每次刷新都重新 aggregate 一遍 file_tags。
        self._tag_stats = _tags.build_tag_stats(cfg, lookup=lookup)
        self._tag_stats_name = name
        for path, ok in rows:
            link = _tags.link_by_path(cfg, path, lookup=lookup)
            if link:
                # 虚拟链接磁盘上不存在：用配置里的名称与时间构造条目，恒不灰显
                e = Entry(str(link.get("name") or os.path.basename(path)),
                          path, False, 0, float(link.get("created") or 0), False)
                self._append_result_row(e, ghost=False, lookup=lookup)
                continue
            st = lookup.stat(path) if ok else None
            if ok and st is None:
                ok = False
            is_dir = bool(st) and stat.S_ISDIR(st.st_mode)
            e = Entry(os.path.basename(path), path, is_dir,
                      st.st_size if st else 0, st.st_mtime if st else 0, False)
            self._append_result_row(e, ghost=not ok, lookup=lookup)
        if not rows:
            self.results_model.appendRow(self._placeholder_row("（此标签下暂无文件）"))
        else:
            self.sort_results()          # 修改时间倒序：多个同名/同标签文件先看最新
        self.stack.setCurrentWidget(self.results_list)
        self.status_changed.emit()

    def show_links(self, cfg):
        """全部虚拟链接：纯配置遍历，零目录扫描、零文件创建。"""
        from . import tags as _tags
        self._cancel_smart()
        self._result_mode = "links"
        self._tag_name = ""
        self._smart_info = ("链接", "", "")
        self._enter_virtual("links", "链接")
        self._smart_truncated = False
        self.results_model.removeRows(0, self.results_model.rowCount())
        self._set_result_headers()
        self._set_result_columns()
        rows = _tags.links(cfg)
        lookup = _tags.Lookup(cfg)
        for link in rows:
            path = str(link.get("path") or "")
            e = Entry(str(link.get("name") or os.path.basename(path)),
                      path, False, 0, float(link.get("created") or 0), False)
            self._append_result_row(e, ghost=False, lookup=lookup)
        if not rows:
            self.results_model.appendRow(
                self._placeholder_row("（暂无虚拟链接，文件菜单 → 新建链接…）"))
        else:
            self.sort_results()
        self.stack.setCurrentWidget(self.results_list)
        self.status_changed.emit()

    def _recent_view_state(self):
        """重建最近文档前记住选中路径与首行；不在结果页时返回空状态。"""
        if self.stack.currentIndex() != 2:
            return [], 0
        selected = []
        for idx in self.results_list.selectedIndexes():
            if idx.column() != 0:
                continue
            e = idx.data(Qt.UserRole)
            if isinstance(e, Entry):
                selected.append(e.path)
        top = self.results_list.indexAt(
            self.results_list.viewport().rect().topLeft())
        return selected, top.row() if top.isValid() else 0

    def _restore_recent_view(self, selected, top_row):
        """按路径恢复选中项，再尽量回到原首行（列表可能因新记录变长）。"""
        if selected:
            want = set(os.path.normcase(os.path.abspath(p)) for p in selected)
            row = -1
            for r in range(self.results_model.rowCount()):
                it = self.results_model.item(r, 0)
                e = it.data(Qt.UserRole) if it is not None else None
                if e is not None and os.path.normcase(os.path.abspath(e.path)) in want:
                    row = r
                    break
            if row >= 0:
                self.results_list.setCurrentIndex(self.results_model.index(row, 0))
                self.results_list.selectRow(row)
        if 0 < top_row < self.results_model.rowCount():
            self.results_list.scrollTo(self.results_model.index(top_row, 0),
                                       QTableView.PositionAtTop)

    def refresh_recent(self):
        """用当前配置重建最近文档列表（主窗口原地改写同一份 cfg）。"""
        cfg = self._recent_cfg
        if cfg is None:
            main = getattr(self, "main", None)
            cfg = getattr(main, "cfg", None) if main is not None else None
        if cfg is None:
            return False
        self.show_recent(cfg)
        return True

    def show_recent(self, cfg):
        """最近文档：纯配置遍历 + 每条一次 stat，按访问时间倒序展示。

        与智能搜索/标签聚合共用结果视图与 Esc 返回；失效路径灰显保留，
        让用户能看清曾被访问过的位置，而不是静默消失。
        """
        from . import tags as _tags
        selected, top_row = self._recent_view_state()
        self._recent_cfg = cfg
        self._cancel_smart()
        self._result_mode = "recent"
        self._tag_name = ""
        self._smart_info = ("最近文档", "", "")
        self._enter_virtual("recent", "最近文档")
        self._smart_truncated = False
        self.results_model.removeRows(0, self.results_model.rowCount())
        self._set_result_headers("访问时间")
        # 最近文档：文件名固定 240px（不再被长长的目录列挤成一个字），
        # 让「所在目录」吃剩余空间；切回其它虚拟视图会恢复默认布局。
        self._set_result_columns(stretch_col=1,
                                 widths=(240, 240, 120, 80, 140))
        lookup = _tags.Lookup(cfg)
        rows = cfg.get("recent_files") if isinstance(cfg, dict) else None
        rows = rows if isinstance(rows, list) else []
        for rec in rows:
            if not isinstance(rec, dict):
                continue
            path = str(rec.get("path") or "").strip()
            if not path:
                continue
            try:
                at = float(rec.get("at") or 0)
            except (TypeError, ValueError):
                at = 0.0
            st = lookup.stat(path)
            ok = st is not None
            e = Entry(os.path.basename(path), path,
                      bool(st) and stat.S_ISDIR(st.st_mode),
                      st.st_size if st else 0, at, False)
            try:
                when = datetime.fromtimestamp(at).strftime("%Y-%m-%d %H:%M")
            except (OSError, OverflowError, ValueError):
                when = "—"
            self._append_result_row(e, ghost=not ok, lookup=lookup, time_text=when)
        if self.results_model.rowCount() == 0:
            self.results_model.appendRow(self._placeholder_row(
                "（暂无最近文档，打开或查看文件后自动记录）"))
        else:
            self.sort_results()          # Entry.mtime = 访问时刻，倒序即最近在前
        self.stack.setCurrentWidget(self.results_list)
        self._restore_recent_view(selected, top_row)
        self.status_changed.emit()

    @Slot(int, object, bool, bool)
    def _smart_results(self, epoch, batch, final, truncated):
        self._on_smart_results(epoch, batch, final, truncated)

    def _on_smart_results(self, epoch, batch, final, truncated=False):
        if epoch != self._smart_epoch or self._result_mode != "smart":
            return
        # 双重守卫：真实导航已发生但 model.path 还没更新（异步扫描窗口期）时，
        # epoch 已在 navigate 里作废；这里再按发起时的返回路径校验一次。
        launched_from = getattr(self, "_smart_return_path", None)
        if launched_from and os.path.normcase(self.model.path) != os.path.normcase(launched_from):
            self._cancel_smart()
            return
        if final:
            self._smart_task = None
            self._smart_truncated = bool(truncated)
        root = self.results_model.invisibleRootItem()
        # 第一批到达时清掉"⌛ 正在搜索"提示行（提示行无 UserRole 数据）
        for i in range(root.rowCount() - 1, -1, -1):
            if root.child(i).data(Qt.UserRole) is None:
                root.removeRow(i)
        for e in batch:
            self._append_result_row(e)
        self.status_changed.emit()
        if final:
            name, scope, query = self._smart_info
            count = sum(1 for r in range(root.rowCount())
                        if root.child(r).data(Qt.UserRole) is not None)
            if count == 0:
                root.appendRow(self._placeholder_row(
                    f"（无结果：{query or '*'} ／ {scope}）"))
            elif truncated:
                root.appendRow(self._placeholder_row(
                    "⚠ 结果已达上限 %d 条，仅显示前 %d 条；请缩小范围或细化条件"
                    % (_SmartSearch.MAX_RESULTS, count)))
            if count:
                self.sort_results()      # 搜索收尾后按修改时间倒序，最新在前

    def build_results_menu(self):
        """构建结果视图右键菜单，返回 (menu, acts)；不 exec，便于测试复用。"""
        m = QMenu(self)
        acts = {}
        e = self.current_entry()
        main = getattr(self, "main", None)
        from . import tags as _tags
        virtual = bool(e and main and _tags.is_virtual(getattr(main, "cfg", None), e.path))
        if e:
            acts["open"] = m.addAction(
                "打开链接（浏览器）" if virtual else
                ("打开" if e.is_dir else "打开（系统默认程序）"))
            acts["view"] = m.addAction("查看 (F3)")
            if not virtual:
                acts["reveal"] = m.addAction("在所在目录显示")
            acts["copy_name"] = m.addAction("复制文件名")
            acts["copy_path"] = m.addAction("复制完整路径")
            if (virtual or e.ext.lower() == "url") and main is not None:
                acts["copy_url"] = m.addAction("复制链接地址")
            m.addSeparator()
            if virtual:
                acts["edit_link"] = m.addAction("编辑链接…")
                acts["delete_link"] = m.addAction("删除虚拟链接")
            else:
                acts["rename"] = m.addAction("重命名 (F2)")
                acts["copy_sel"] = m.addAction("复制选中项（Ctrl+C）")
                acts["cut_sel"] = m.addAction("剪切选中项（Ctrl+X）")
                acts["delete"] = m.addAction("删除到回收站 (Delete)")
                acts["purge"] = m.addAction("永久删除 (Shift+Delete)")
                acts["md5"] = m.addAction("计算 MD5")
            m.addSeparator()
            # 智能搜索结果 / 标签聚合结果都能直接打标签（与文件视图同一菜单）
            if main is not None and hasattr(main, "build_tag_menu"):
                m.addMenu(main.build_tag_menu(self, m))
        acts["copy_all"] = m.addAction("复制全部结果路径")
        if self._result_mode == "tag":
            m.addSeparator()
            acts["manage"] = m.addAction("管理此标签…")
            acts["clean"] = m.addAction("清理失效标签记录…")
        elif self._result_mode != "recent":
            # 最近文档是固定列表，没有可保存的搜索条件
            acts["save"] = m.addAction("保存为智能文件夹…")
        return m, acts

    def handle_result_action(self, act, acts):
        """执行结果视图菜单动作（主窗口操作入口统一复用）。"""
        if act is None or not getattr(self, "main", None):
            return
        e = self.current_entry()
        name, scope, query = self._smart_info
        if act is acts.get("open") and e:
            self.activate.emit(e)
        elif act is acts.get("view") and e:
            self.main.view_entry(e)
        elif act is acts.get("reveal") and e:
            self.main._reveal(e.path)
        elif act is acts.get("copy_name") and e:
            QGuiApplication.clipboard().setText(e.name)
        elif act is acts.get("copy_path") and e:
            QGuiApplication.clipboard().setText(e.path)
        elif act is acts.get("copy_url") and e:
            self.main.copy_link_url(e.path)
        elif act is acts.get("edit_link") and e:
            self.main.edit_link_dialog(e.path)
        elif act is acts.get("delete_link") and e:
            self.main.delete_virtual_link(e.path)
        elif act is acts.get("rename"):
            self.main.rename_selected()
        elif act is acts.get("copy_sel"):
            self.main.clipboard_copy()
        elif act is acts.get("cut_sel"):
            self.main.clipboard_cut()
        elif act is acts.get("delete"):
            self.main.delete_selected()
        elif act is acts.get("purge"):
            self.main.purge_selected()
        elif act is acts.get("md5"):
            self.main.calc_md5()
        elif act is acts.get("copy_all"):
            paths = []
            for r in range(self.results_model.rowCount()):
                item = self.results_model.item(r, 0)
                entry = item.data(Qt.UserRole) if item else None
                if entry:
                    paths.append(entry.path)
            QGuiApplication.clipboard().setText("\n".join(paths))
        elif act is acts.get("save"):
            self.main.fav_tree._smart_dialog(
                prefill={"name": name, "scope": scope, "query": query})
        elif act is acts.get("manage"):
            self.main.manage_tag_dialog(self._tag_name)
        elif act is acts.get("clean"):
            self.main.clean_ghost_tags(self._tag_name)

    def _results_menu(self, pos):
        # 右键行即选中行：标签菜单依赖 selected_entries，避免点到未选行时
        # 菜单显示「未选中」状态或对新标签操作落到错误条目上。
        idx = self.results_list.indexAt(pos)
        if idx.isValid():
            self.results_list.setCurrentIndex(idx)
            self.results_list.selectRow(idx.row())
        m, acts = self.build_results_menu()
        self.handle_result_action(m.exec(self.results_list.viewport().mapToGlobal(pos)), acts)

    def _result_activated(self, index):
        e = entry_from_index(self.results_list, index)
        if e is not None:
            self.activate.emit(e)

    def smart_status(self):
        """结果视图下的状态栏文本。"""
        if getattr(self, "_result_mode", "smart") == "tag":
            from . import tags as _tags
            stats = getattr(self, "_tag_stats", None)
            if getattr(self, "_tag_stats_name", None) != self._tag_name:
                stats = None
            ghost = _tags.ghost_count(self.main.cfg, self._tag_name, stats=stats) \
                if getattr(self, "main", None) else 0
            suffix = "（⚠ %d 条记录已失效）" % ghost if ghost else ""
            text = f"标签 [{self._tag_name}]：{self.results_model.rowCount()} 个结果{suffix}"
        elif getattr(self, "_result_mode", "") == "links":
            text = f"虚拟链接：{self.results_model.rowCount()} 条（仅存配置，无实际文件）"
        elif getattr(self, "_result_mode", "") == "recent":
            text = f"最近文档：{self.results_model.rowCount()} 条访问记录"
        else:
            name, _scope, _query = self._smart_info
            suffix = "（已截断，仅前 %d 条）" % _SmartSearch.MAX_RESULTS \
                if getattr(self, "_smart_truncated", False) else ""
            text = f"智能文件夹 [{name}]：{self.results_model.rowCount()} 个结果{suffix}"
        if self._virtual_name:
            text += "　（虚拟视图 — Esc 返回）"
        return text

    def eventFilter(self, obj, ev):
        """快速搜索：可打印字符累积匹配，Backspace 回退，Esc/失焦清除。"""
        from PySide6.QtCore import QEvent
        if obj is self.filter_edit and ev.type() == QEvent.KeyPress \
                and ev.key() in (Qt.Key_Return, Qt.Key_Enter) \
                and ev.modifiers() & Qt.ControlModifier:
            self.filter_both.emit(self.filter_edit.text())
            return True
        if ev.type() == QEvent.KeyPress and obj in (self.table, self.icons,
                                                    self.table.viewport(),
                                                    self.icons.viewport()):
            if self._qs_text and ev.key() in (Qt.Key_Return, Qt.Key_Enter):
                view = self._cur_view()
                idx = view.currentIndex()
                if idx.isValid():
                    e = entry_from_index(view, idx)
                    if e is not None:
                        self.activate.emit(e)
                        self._qs_text = ""
                        self.quick_searched.emit("")
                return True
            if self._qs_text and ev.key() in (Qt.Key_Down, Qt.Key_Up):
                self._quick_search(backward=(ev.key() == Qt.Key_Up), step=True)
                self.quick_searched.emit(self._qs_text)
                return True
            t = ev.text()
            if t and t.isprintable() and not t.isspace() and not ev.modifiers() & ~Qt.ShiftModifier:
                self._qs_text += t
                if self._quick_search():
                    self.quick_searched.emit(self._qs_text)
                    return True
                self._qs_text = self._qs_text[:-1]
            elif ev.key() == Qt.Key_Backspace and self._qs_text:
                self._qs_text = self._qs_text[:-1]
                self._quick_search()
                self.quick_searched.emit(self._qs_text)
                return True
            elif ev.key() == Qt.Key_Escape and self._qs_text:
                self._qs_text = ""
                self.quick_searched.emit("")
                return True
        elif ev.type() == QEvent.FocusOut:
            self._qs_text = ""
            self.quick_searched.emit("")
        return super().eventFilter(obj, ev)

    def _quick_search(self, backward=False, step=False):
        """找匹配项；step=True 时 ↓/↑ 从下一/上一行开始循环。"""
        if not self._qs_text:
            return False
        low = self._qs_text.lower()
        view = self._cur_view()
        model = view.model()      # 图标视图是 icon_proxy，不能用 self.proxy 的索引
        n = model.rowCount()
        if not n:
            return False
        cur = view.currentIndex().row()
        if step:
            cur += -1 if backward else 1
        if backward:
            order = list(range(cur, -1, -1)) + list(range(n - 1, cur, -1))
        else:
            order = list(range(cur, n)) + list(range(0, cur))
        for r in order:
            if not 0 <= r < n:
                continue
            name = model.index(r, 0).data(Qt.DisplayRole) or ""
            if low in name.lower():
                view.setCurrentIndex(model.index(r, 0))
                return True
        return False

    def focusInEvent(self, ev):
        self.focus_requested.emit(self)
        super().focusInEvent(ev)

    def _make_glow(self):
        """活动高亮覆盖层：置顶绘制整圈描边，不被子控件遮挡。"""
        self._glow = _ActiveGlow(self)
        self._glow.hide()

    def set_active(self, on):
        """活动面板描边高亮（顶层覆盖层绘制，保证盖在子控件之上）。"""
        if self.property("active") == on:
            return
        self.setProperty("active", on)
        refresh_style(self)
        self._glow.setVisible(bool(on))
        if on:
            self._glow.raise_()
            self._glow.setGeometry(self.rect())
            self._glow.update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "_glow"):
            self._glow.setGeometry(self.rect())


class _ActiveGlow(QWidget):
    """活动面板高亮覆盖层（不拦截鼠标）。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)

    def paintEvent(self, event):
        dark = (QApplication.instance().property("theme") != "light")
        color = QColor("#46608c") if dark else QColor("#b9c6dc")
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(QPen(color, 2))
        p.drawRoundedRect(self.rect().adjusted(1, 1, -2, -2), 6, 6)
        p.end()


def _split_query_terms(text):
    """按空白/& 切词，但保留 /正则/ 与引号内部的空格。

    不能用 str.split()：/foo bar/ 会被拆成两个坏谓词；也不能用 shlex：
    posix 模式会把正则里的 \\d 反斜杠吃掉。这里只做最小分词，不改写内容。
    """
    out, buf, quote, in_rx, escaped = [], [], "", False, False
    for ch in text.replace("&", " "):
        if escaped:
            buf.append(ch)
            escaped = False
            continue
        if in_rx and ch == "\\":
            buf.append(ch)
            escaped = True
            continue
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = ""
            continue
        if ch in "\"'":
            quote = ch
            continue
        if ch == "/" and (in_rx or not buf):   # 词首 / 才开启正则，避开 C:/路径
            in_rx = not in_rx
            buf.append(ch)
            continue
        if ch.isspace() and not in_rx:
            if buf:
                out.append("".join(buf))
                buf = []
            continue
        buf.append(ch)
    if buf:
        out.append("".join(buf))
    return out


def compile_query(query, cfg=None):
    """把搜索条件编译为 OR 组：每组是 AND 谓词列表。

    独立搜索对话框与面板内智能搜索共用同一套语法：
      ext:py,js / size:>10mb / date:>2025-01-01 / type:dir|file
      tag:用例 / tag:红（兼容旧颜色） / /正则/ / 名称子串 / fnmatch 通配符
    空格与 & 为 AND，分号为 OR。

    空查询返回 [[None]]（匹配全部，与"输入了条件"语义不同）；
    有查询词但全部无法解析时返回恒假谓词，绝不再退化成匹配全部。
    """
    ors = [t.strip() for t in (query or "").split(";") if t.strip()]
    if not ors:
        return [[None]]
    groups = []
    for o in ors:
        preds = [p for p in (_SmartSearch._mk_pred(t, cfg)
                             for t in _split_query_terms(o)) if p]
        # 组里一个有效词都没有（如 "&"、未知 tag:、畸形 date:）→ 恒假，
        # 不能填 [None] 让整组变成"无条件匹配"。
        groups.append(preds or [_SmartSearch._never()])
    return groups


def query_is_never(ors):
    """是否为"给了条件但全部无效"的查询（区别于空查询的匹配全部）。"""
    return (bool(ors) and ors != [[None]]
            and all(any(getattr(p, "is_never", False) for p in grp)
                    for grp in ors))


class _SmartSearch(QRunnable):
    """智能文件夹后台递归搜索：空格 AND，分号 OR；结果流式回传。

    条件语法（可与名称子串混用）：
      ext:py,js          扩展名
      size:>10mb / <1k   大小（b/k/m/g）
      date:>2025-01-01   修改时间（YYYY[-MM[-DD]]）
      type:dir|file
      tag:用例 / tag:红   命名标签（含子层级前缀；旧颜色名/十六进制仍兼容）
      /正则/             文件名正则
    """
    SKIP_DIRS = {".git", "__pycache__", "$RECYCLE.BIN",
                 "System Volume Information", "node_modules", ".svn"}
    MAX_RESULTS = 2000
    BATCH = 200

    _UNITS = {"": 1, "b": 1, "k": 1024, "m": 1048576,
              "g": 1073741824, "t": 1099511627776}

    class _Sig:
        pass

    def __init__(self, pane, epoch, scope, query, show_hidden=False, cfg=None):
        super().__init__()
        self.pane, self.epoch, self.scope = pane, epoch, scope
        self.show_hidden = bool(show_hidden)
        self.cancelled = threading.Event()
        from . import tags as _tags
        self.or_groups = compile_query(query, cfg or _tags.get_registry())

    def cancel(self):
        """切目录/换查询时主动停下后台 walk，而不是只靠 epoch 丢弃结果。"""
        self.cancelled.set()

    def _is_cancelled(self):
        return self.cancelled.is_set() or getattr(self.pane, "_smart_epoch", self.epoch) != self.epoch

    # ---- 条件解析 --------------------------------------------------------
    @staticmethod
    def _never():
        """语法写错时的谓词：恒假。

        不能返回 None——compile_query 会丢掉假谓词，OR 组空了就退化成
        「匹配全部」；也不能落到名称子串分支把 `type:xyz` 当文件名搜。
        复用 tags.never_predicate，便于 query_is_never 统一识别。
        """
        from . import tags as _tags
        return _tags.never_predicate

    @staticmethod
    def _mk_pred(t, cfg=None):
        t = t.strip()
        if not t:
            return None
        low = t.lower()
        if low.startswith("/"):
            import re
            body = t[1:-1] if len(t) > 1 and t.endswith("/") else t[1:]
            if not body.strip():           # 单个 "/" 不能编译成匹配一切的空正则
                return _SmartSearch._never()
            try:
                rx = re.compile(body, re.I)
            except re.error:
                rx = re.compile(re.escape(body), re.I)
            return lambda n, p, st, d: rx.search(n) is not None
        if ":" in t:
            k, v = t.split(":", 1)
            k = k.lower()
            v = v.strip()
            if k == "ext":
                exts = {"." + x.lower().lstrip(".") for x in v.split(",") if x.strip()}
                if not exts:               # ext: 空集合，显式恒假，别退化成匹配全部
                    return _SmartSearch._never()
                return lambda n, p, st, d: (not d) and                     os.path.splitext(n)[1].lower() in exts
            if k == "size":
                return _SmartSearch._size_pred(v)
            if k == "date":
                return _SmartSearch._date_pred(v)
            if k == "type":
                if v.lower().startswith("d"):
                    return lambda n, p, st, d: d
                if v.lower().startswith("f"):
                    return lambda n, p, st, d: not d
                return _SmartSearch._never()   # type:xyz 不当成文件名子串搜
            elif k == "tag":
                from . import tags as _tags
                pred = _tags.make_pred(v, cfg)
                # 未知标签时 make_pred 返回恒假谓词；这里再兜一层，防止
                # 将来实现改动又把 None 放回组里导致"匹配全部"。
                return pred if callable(pred) else _SmartSearch._never()
        # fnmatch 通配符：*.py / report?.txt / [ab]*.log（旧对话框原生支持）
        if any(c in t for c in "*?["):
            import fnmatch
            return lambda n, p, st, d, _p=t.lower(): fnmatch.fnmatch(n.lower(), _p)
        return lambda n, p, st, d, _t=t.lower(): _t in n.lower()

    @staticmethod
    def _size_pred(v):
        import operator
        import re
        # 整段匹配：`1.2.3` / `10.5.2mb` 不能截成 `1.2` / `10.5` 后照常搜索；
        # 支持科学计数法，`size:1e5` 不再被截成 1 字节。
        m = re.match(
            r"(>=|<=|>|<)?\s*((?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*([kmgt]?b?)\s*$",
            str(v).lower())
        if not m:
            return _SmartSearch._never()
        try:
            unit = (m.group(3) or "")[:1] or "b"   # mb/kb 与 m/k 同义
            val = float(m.group(2)) * _SmartSearch._UNITS.get(unit, 1)
        except (ValueError, OverflowError):
            return _SmartSearch._never()
        if val != val or val in (float("inf"), float("-inf")):
            return _SmartSearch._never()
        f = {">": operator.gt, "<": operator.lt,
             ">=": operator.ge, "<=": operator.le}[m.group(1) or ">"]
        return lambda n, p, st, d: (not d) and st is not None and f(st.st_size, val)

    @staticmethod
    def _date_pred(v):
        import operator
        import re
        # 整段匹配：date:7 / date:2025abc 这类不支持的写法必须显式恒假，
        # 不能像旧实现那样返回 None 后被 compile_query 丢掉而匹配全部文件。
        m = re.match(r"(>=|<=|>|<)?\s*(\d{4})(?:-(\d{2}))?(?:-(\d{2}))?\s*$",
                     str(v))
        if not m:
            return _SmartSearch._never()
        try:
            ts = datetime(int(m.group(2)), int(m.group(3) or 1),
                          int(m.group(4) or 1)).timestamp()
        except ValueError:
            return _SmartSearch._never()
        # > 与 >=、< 与 <= 必须各自保留等号语义，不能只按方向分两类。
        cmp = {">": operator.gt, ">=": operator.ge,
               "<": operator.lt, "<=": operator.le}[m.group(1) or ">="]
        return lambda n, p, st, d: st is not None and cmp(st.st_mtime, ts)

    # ---- 执行 ------------------------------------------------------------
    def run(self):
        from .fsmodel import Entry, reparse_dirs
        total = 0
        batch = []
        done = False
        # os.walk 默认不跟随符号链接；reparse_dirs 再挡住 Windows junction，
        # 与 FsModel.ScanTask 的 is_dir(follow_symlinks=False) 同口径。
        for root, dirs, files in os.walk(os.path.abspath(self.scope)):
            if self._is_cancelled():
                return   # 旧查询已作废：立即退出，别继续把整盘扫完
            # 关闭"显示隐藏"时排除所有点开头目录（.venv/.idea 等），
            # 打开时仍跳过 SKIP_DIRS 里的体积黑洞（.git/node_modules 等）。
            skip = set(self.SKIP_DIRS)
            if not self.show_hidden:
                skip.update(d for d in dirs if d.startswith("."))
            dirs[:] = sorted(d for d in dirs if d not in skip)
            # 链接目录仍作为结果条目列出，但不作为下一层继续递归
            no_recurse = reparse_dirs(root, dirs)
            for n in dirs + files:
                if self._is_cancelled():
                    return
                p = os.path.join(root, n)
                is_dir = n in dirs
                try:
                    st = os.stat(p)
                except OSError:
                    continue   # 跳过无法访问的项，不产生无效条目
                if any(all(pred(n, p, st, is_dir) for pred in grp if pred)
                       for grp in self.or_groups):
                    batch.append(Entry(n, p, is_dir, st.st_size, st.st_mtime, False))
                    total += 1
                    if len(batch) >= self.BATCH:
                        self.pane.smart_done.emit(self.epoch, batch, False, False)
                        batch = []
                    if total >= self.MAX_RESULTS:
                        done = True
                        break
            dirs[:] = [d for d in dirs if d not in no_recurse]
            if done:
                break
        if self._is_cancelled():
            return
        if batch:
            self.pane.smart_done.emit(self.epoch, batch, False, False)
        self.pane.smart_done.emit(self.epoch, [], True, total >= self.MAX_RESULTS)

class FileSystemTree(QWidget):
    """全局唯一的文件系统树面板（FC 的 File system tree panel）。

    左右两栏共用：点击节点在"活动面板"中打开；活动面板路径变化时同步高亮。
    """
    navigate = Signal(str)
    new_tab_requested = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("fsTree")
        self.tree_model = QFileSystemModel(self)
        self.tree_model.setRootPath("")
        self.tree_model.setFilter(QDir.AllDirs | QDir.NoDotAndDotDot | QDir.Drives)
        self.tree = _FsTree()
        self.tree.setModel(self.tree_model)
        # 目录树也允许拖出到聊天窗口；QFileSystemModel 原生提供 uri-list。
        self.tree.setDragEnabled(True)
        self.tree.setDragDropMode(QAbstractItemView.DragOnly)
        self.tree.setDefaultDropAction(Qt.CopyAction)
        for c in range(1, 4):
            self.tree.hideColumn(c)
        self.tree.setHeaderHidden(True)
        self.tree.clicked.connect(self._clicked)
        self.tree.doubleClicked.connect(self._clicked)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._menu)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.addWidget(self.tree)

    def _clicked(self, index):
        path = self.tree_model.filePath(index)
        if path and os.path.isdir(path):
            self.navigate.emit(path)

    def sync(self, path):
        """面板切换目录后同步选中节点；重建/恢复期间不触发业务信号。"""
        if path:
            idx = self.tree_model.index(path)
            if idx.isValid():
                self.tree.blockSignals(True)
                try:
                    self.tree.setCurrentIndex(idx)
                finally:
                    self.tree.blockSignals(False)

    def _menu(self, pos):
        idx = self.tree.indexAt(pos)
        path = self.tree_model.filePath(idx) if idx.isValid() else ""
        m = QMenu(self)
        a_open = m.addAction("在活动面板打开")
        a_new = m.addAction("在新标签打开")
        m.addSeparator()
        a_copy = m.addAction("复制路径")
        act = m.exec(self.tree.viewport().mapToGlobal(pos))
        if act is a_open and path and os.path.isdir(path):
            self.navigate.emit(path)
        elif act is a_new and path and os.path.isdir(path):
            self.new_tab_requested.emit(path)
        elif act is a_copy and path:
            from PySide6.QtGui import QGuiApplication
            QGuiApplication.clipboard().setText(path)


class _FsTree(QTreeView):
    """文件系统树：支持 +/-/*（含小键盘）展开、折叠、递归展开。"""

    def keyPressEvent(self, ev):
        k = ev.key()
        if k in (Qt.Key_Plus, Qt.Key_Minus, Qt.Key_Asterisk):
            idx = self.currentIndex()
            if idx.isValid():
                if k == Qt.Key_Plus:
                    self.expand(idx)
                elif k == Qt.Key_Minus:
                    self.collapse(idx)
                else:
                    self.expandRecursively(idx)
                return
        super().keyPressEvent(ev)
