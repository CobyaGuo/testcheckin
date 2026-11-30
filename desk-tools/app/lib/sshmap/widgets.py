# -*- coding: utf-8 -*-
"""SSHMap：会话卡片、命令抽屉、主机卡片等可复用控件。"""
try:
    from ..common.qss import refresh_style
except ImportError:
    from common.qss import refresh_style
from .common import *
from .config import *
from .icons import nav_icon

class SessionTab(QFrame):
    """左侧会话卡片：状态灯 + 名称 + 环境徽章 / user@host / 状态行。"""
    activated = Signal(object)
    reconnect_clicked = Signal(object)
    close_clicked = Signal(object)

    _STATE_TEXT = {
        "connected": "已连接",
        "connecting": "连接中…",
        "idle": "空闲已断开 · 点击连接",
        "disconnected": "未连接 · 点击连接",
    }

    def __init__(self, session, parent=None):
        super().__init__(parent)
        self.session = session
        self.setObjectName("sessionCard")
        self.setProperty("active", "false")
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("单击切换到此会话；状态灯点击重连；× 关闭会话")
        col = QVBoxLayout(self)
        col.setContentsMargins(11, 9, 9, 8)
        col.setSpacing(4)
        row1 = QHBoxLayout()
        row1.setSpacing(7)
        self.dot = QLabel()
        self.dot.setObjectName("dot")
        self.dot.setProperty("state", session.state)
        self.dot.setCursor(Qt.PointingHandCursor)
        self.dot.mousePressEvent = self._on_dot_clicked   # 灯点击单独处理，不触发卡片切换
        self.name = QLabel(session.host["name"])
        self.name.setObjectName("cardName")
        self.meta = QLabel("%s@%s" % (session.host["user"], session.host["host"]))
        self.meta.setObjectName("cardHost")
        env = session.host.get("env", "未标注")
        self.env_chip = QLabel(env)
        self.env_chip.setObjectName("envChip")
        self.env_chip.setProperty("env", env)
        close = QPushButton("×")
        close.setProperty("role", "mini")
        close.setCursor(Qt.PointingHandCursor)
        close.clicked.connect(lambda: self.close_clicked.emit(session))
        row1.addWidget(self.dot)
        row1.addWidget(self.name)
        row1.addStretch(1)
        row1.addWidget(self.env_chip)
        row1.addWidget(close)
        self.state_label = QLabel(self._STATE_TEXT.get(session.state, session.state))
        self.state_label.setObjectName("cardState")
        self.state_label.setProperty("state", session.state)
        col.addLayout(row1)
        col.addWidget(self.meta)
        col.addWidget(self.state_label)

    def _on_dot_clicked(self, event):
        self.reconnect_clicked.emit(self.session)

    def set_active(self, active):
        self.setProperty("active", "true" if active else "false")
        refresh_style(self)

    def set_state(self, state):
        self.dot.setProperty("state", state)
        self.dot.setToolTip({"connected": "已连接", "connecting": "连接中",
                             "idle": "空闲已断开 · 点击重连",
                             "disconnected": "已断开 · 点击重连"}.get(state, state))
        refresh_style(self.dot)
        self.state_label.setText(self._STATE_TEXT.get(state, state))
        self.state_label.setProperty("state", state)
        refresh_style(self.state_label)
        self.name.setProperty("dim", "true" if state in ("idle", "disconnected") else "false")
        refresh_style(self.name)

    def set_elapsed(self, text):
        """连接时长后缀，由主窗口 _tick 每秒刷新。"""
        base = self._STATE_TEXT.get(self.session.state, self.session.state)
        if self.session.state == "connected":
            self.state_label.setText("已连接 %s" % text)
        else:
            self.state_label.setText(base)

    def mousePressEvent(self, event):
        self.activated.emit(self.session)
        super().mousePressEvent(event)


class ElidedTreeDelegate(QStyledItemDelegate):
    """长命令名只省略显示，不改变 item.text()，也不会把左栏撑宽。

    树的 sizeHint 会按完整文本计算，超长别名会让 QSplitter 左栏被顶开；
    这里在绘制阶段按可见宽度裁成省略号，并给 tooltip 保留完整信息。
    """

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        text = opt.text
        if text:
            decoration = opt.decorationSize.width() if opt.features & QStyleOptionViewItem.HasDecoration else 0
            avail = max(24, opt.rect.width() - int(decoration) - 16)
            fm = QFontMetrics(opt.font)
            opt.text = fm.elidedText(text, Qt.ElideRight, avail)
        painter.save()
        super().paint(painter, opt, index)
        painter.restore()


class FlowLayout(QLayout):
    """pill 横排自动换行，放进横向滚动区。"""

    def __init__(self, parent=None, spacing=6):
        super().__init__(parent)
        self._items = []
        self._spacing = spacing
        self._batch = False          # 批量重建期间跳过重排，避免 O(n²)

    def setBatch(self, on):
        """批量增删子项前后调用：on=True 暂停布局，False 恢复并做一次重排。

        Qt 在每次 setParent/addWidget 时都会触发布局失效，FlowLayout 的
        heightForWidth 随之遍历全部 item。命令多时逐个重建 pill 会引发
        数百万次 itemAt 调用（实测单次点击卡死数秒）。批量模式把重排
        压缩到结束时一次完成。
        """
        self._batch = bool(on)
        if not self._batch:
            self.invalidate()

    def addItem(self, item):
        self._items.append(item)
        if not self._batch:
            self.invalidate()

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index):
        result = self._items.pop(index) if 0 <= index < len(self._items) else None
        if not self._batch:
            self.invalidate()
        return result

    def expandingDirections(self):
        return Qt.Horizontal

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._layout(QRect(0, 0, width, 0), True)

    def sizeHint(self):
        return QSize(600, self._layout(QRect(0, 0, 600, 0), True))

    def minimumSize(self):
        return QSize(0, 0)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._layout(rect, False)

    def _layout(self, rect, test_only):
        if self._batch:
            return 0                 # 批量增删中：跳过逐个 sizeHint，避免 O(n²)
        xpos, ypos, line_h = rect.x(), rect.y(), 0
        for item in self._items:
            hint = item.sizeHint()
            need_w, need_h = hint.width(), hint.height()
            if xpos + need_w > rect.right() and xpos > rect.x():
                xpos = rect.x()
                ypos += line_h + self._spacing
                line_h = 0
            if not test_only:
                item.setGeometry(QRect(xpos, ypos, need_w, need_h))
            xpos += need_w + self._spacing
            line_h = max(line_h, need_h)
        return ypos - rect.y() + line_h


class HistoryEdit(QPlainTextEdit):
    """可编辑的多行输入区：Enter 发送、Shift+Enter 换行、↑/↓ 翻内存输入历史。

    快捷命令「填入」后 body 可能多行，因此必须用 QPlainTextEdit 承载；
    多行状态下方向键要留给文本编辑，历史改用 Ctrl+↑/↓。
    """

    returnPressed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.history = []
        self.index = 0
        self.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.textChanged.connect(self._resize_input)
        self._resize_input()

    def _resize_input(self):
        """单行时保持终端行高，填入多行命令时按需增高（上限 96px）。"""
        height = int(self.document().size().height()) + 14
        self.setFixedHeight(max(34, min(96, height)))

    # QLineEdit 风格的小接口，供主窗口与测试沿用
    def text(self):
        return self.toPlainText()

    def setText(self, value):
        self.setPlainText(value)
        self.setCursorPosition(len(value))

    def setCursorPosition(self, position):
        cursor = self.textCursor()
        cursor.setPosition(min(position, len(self.toPlainText())))
        self.setTextCursor(cursor)

    def keyPressEvent(self, event):
        modifiers = event.modifiers()
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and not (modifiers & Qt.ShiftModifier):
            self.returnPressed.emit()           # Enter 发送，不插入换行
            return
        if event.key() == Qt.Key_R and (modifiers & Qt.ControlModifier):
            self._search_history()
            return
        history_key = event.key() in (Qt.Key_Up, Qt.Key_Down)
        if history_key and self.history and ((modifiers & Qt.ControlModifier)
                                             or "\n" not in self.toPlainText()):
            if event.key() == Qt.Key_Up:
                self.index = max(0, self.index - 1)
            else:
                self.index = min(len(self.history), self.index + 1)
            self.setText(self.history[self.index] if self.index < len(self.history) else "")
            return
        super().keyPressEvent(event)

    def bind(self, history_list, draft):
        """切换会话时绑定到该会话的历史与草稿。"""
        self.history = history_list if history_list is not None else []
        self.index = len(self.history)
        self.setText(draft or "")

    def remember(self, text):
        if text and (not self.history or self.history[-1] != text):
            self.history.append(text)
        self.index = len(self.history)

    def _search_history(self):
        term, ok = QInputDialog.getText(self, "搜索输入历史", "关键词：")
        if not ok or not term.strip():
            return
        needle = term.strip().lower()
        for idx in range(len(self.history) - 1, -1, -1):
            if needle in self.history[idx].lower():
                self.index = idx
                self.setText(self.history[idx])
                return
        self.index = len(self.history)


class HostCard(QFrame):
    """主机列表卡片：单击看详情、双击直接连接；状态灯跟随会话实时变化。"""

    clicked = Signal(dict)
    connect_requested = Signal(dict)
    edit_requested = Signal(dict)

    def __init__(self, host, note="", tags=(), state="disconnected", parent=None):
        super().__init__(parent)
        self.host = host
        self.setObjectName("sessionCard")
        self.setCursor(Qt.PointingHandCursor)
        self.setProperty("selected", False)
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(5)

        head = QHBoxLayout()
        head.setSpacing(6)
        self.dot = QLabel()
        self.dot.setObjectName("dot")
        self.set_state(state)
        name = QLabel(host.get("name", "未命名"))
        name.setObjectName("alias")
        head.addWidget(self.dot)
        head.addWidget(name, 1)
        env = QLabel(host.get("env", "未标注"))
        env.setObjectName("envChip")
        env.setProperty("env", host.get("env", "未标注"))
        head.addWidget(env)
        root.addLayout(head)

        meta = QLabel("%s@%s:%s" % (host.get("user", ""), host.get("host", ""),
                                    host.get("port", 22)))
        meta.setObjectName("cardHost")
        meta.setWordWrap(True)
        root.addWidget(meta)

        if tags:
            tag_row = QHBoxLayout()
            for tag in list(tags)[:3]:
                chip = QLabel(tag)
                chip.setProperty("role", "metaTag")
                tag_row.addWidget(chip)
            tag_row.addStretch(1)
            root.addLayout(tag_row)
        if note:
            note_label = QLabel(note.replace("\n", " ")[:90])
            note_label.setObjectName("muted")
            note_label.setWordWrap(True)
            root.addWidget(note_label)

        row = QHBoxLayout()
        connect_btn = QPushButton("连接")
        connect_btn.setProperty("role", "pill")
        connect_btn.setCursor(Qt.PointingHandCursor)
        connect_btn.clicked.connect(lambda: self.connect_requested.emit(self.host))
        edit_btn = QPushButton("编辑")
        edit_btn.setProperty("role", "link")
        edit_btn.setCursor(Qt.PointingHandCursor)
        edit_btn.clicked.connect(lambda: self.edit_requested.emit(self.host))
        row.addWidget(connect_btn)
        row.addWidget(edit_btn)
        row.addStretch(1)
        root.addLayout(row)

        tip = "%s\n%s@%s:%s\n环境：%s" % (
            host.get("name", ""), host.get("user", ""), host.get("host", ""),
            host.get("port", 22), host.get("env", "未标注"))
        if note:
            tip += "\n描述：" + note
        if tags:
            tip += "\n标签：" + " / ".join(tags)
        self.setToolTip(tip)

    def set_state(self, state):
        self.dot.setProperty("state", state)
        refresh_style(self.dot)      # 动态属性 + QSS 重算，不再强制清空样式表

    def select(self, on):
        self.setProperty("selected", bool(on))
        refresh_style(self)
        self.update()

    def mousePressEvent(self, event):
        self.clicked.emit(self.host)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        self.connect_requested.emit(self.host)
