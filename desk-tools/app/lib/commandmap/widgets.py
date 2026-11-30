# -*- coding: utf-8 -*-
"""CommandMap 本地命令面板：展示控件：卡片、条目、徽章、运行记录、语法高亮。"""
import re
from datetime import datetime
from PySide6.QtCore import QRegularExpression, Qt, QTimer, Signal
from PySide6.QtGui import (QColor, QFont, QFontDatabase, QSyntaxHighlighter,
                           QTextCharFormat, QTextCursor)
from PySide6.QtWidgets import (QApplication, QFrame, QGraphicsDropShadowEffect,
                               QHBoxLayout, QLabel, QLayout, QPushButton,
                               QSpinBox, QTextEdit, QToolTip, QVBoxLayout,
                               QWidget)

try:
    from ..common.qss import UI_FONT, refresh_style
except ImportError:
    from common.qss import UI_FONT, refresh_style
from .common import TIMEOUT_MAX, is_link_target
from .config import fmt_elapsed
from .icons import running_pixmap, type_pixmap


def _cmd_type(cmd):
    """链接入口由命令体判定，即使保存后的 type 是 shell/open 也显示地球图标。

    判定统一走 common.is_link_target，与树筛选/执行分流共用同一谓词。
    """
    if is_link_target(cmd.get("body")):
        return "open"
    return (cmd.get("type") or "file").lower()


def _type_label(cmd):
    """卡片/列表统一的类型文案：链接入口由命令体判定，不能显示 shell/open。"""
    typ = _cmd_type(cmd)
    return "链接入口" if typ == "open" else typ


def _desc_tooltip(cmd):
    """命令卡片 tooltip：名称 + 描述（树/列表/卡片一致）。"""
    lines = [cmd.get("alias", "")]
    if cmd.get("note"):
        lines.append("描述：%s" % str(cmd["note"]).strip())
    lines.append("类型：%s" % _type_label(cmd))
    return "\n".join(lines)


def _type_icon_label(typ, size=16):
    """类型小图标：不用 emoji，各类型各有专用图形（shell 终端 / cmd / Python / 链接）。"""
    label = QLabel()
    label.setObjectName("typeIcon")
    label.setFixedSize(size, size)
    label.setPixmap(type_pixmap(typ, size))
    return label
def clear_layout(layout, reuse=False):
    """清空布局。必须先 hide 再摘除：可见控件被 setParent(None) 会短暂变成
    顶层窗口（标题默认为应用名 python），表现为点击运行时闪出两个 python 框。
    reuse=True 时只摘下保留（执行记录卡）；其余控件直接销毁。
    """
    if layout is None:
        return
    # 嵌套布局（QGridLayout/QHBoxLayout 挂进别的布局）的 parent() 是
    # QLayout 而非 QWidget，旧代码据此得到 holder=None，再 setParent(None)
    # 会把每个控件变成顶层原生窗口。反复点树节点会堆积大量隐藏窗口，
    # Windows 句柄耗尽后卡死崩溃。parentWidget() 沿布局链向上找到真正的
    # 宿主控件，嵌套布局同样适用。
    holder = layout.parentWidget()
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.hide()
            # 有宿主就挂回去复用/等待销毁；无宿主时保持原父对象，绝不
            # setParent(None)——那会让控件瞬间变成顶层窗口（标题 python）。
            if holder is not None:
                widget.setParent(holder)
            if not reuse:
                widget.deleteLater()


def add_shadow(widget):
    effect = QGraphicsDropShadowEffect(widget)
    effect.setBlurRadius(14)
    effect.setColor(QColor(0, 0, 0, 90))
    effect.setOffset(0, 2)
    widget.setGraphicsEffect(effect)


def system_font():
    """与 QSS 同一个字体族；Windows 下微软雅黑保证中文不是衬线体。"""
    families = QFontDatabase.families()
    name = next(
        (f for f in (UI_FONT, "Segoe UI Variable", "Segoe UI") if f in families),
        QFont().family(),
    )
    font = QFont(name)
    font.setPointSize(9)
    return font


# ---------------------------------------------------------------------------
# 左栏：命令卡片 / 标签 pill
# ---------------------------------------------------------------------------
class CommandCard(QFrame):
    clicked = Signal(str)
    edit_clicked = Signal(str)

    def __init__(self, cmd, parent=None):
        super().__init__(parent)
        self.setObjectName("card")
        self.cmd_id = cmd["id"]
        self.setCursor(Qt.PointingHandCursor)
        add_shadow(self)

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 7, 10, 7)
        root.setSpacing(1)
        head = QHBoxLayout()
        head.setSpacing(5)
        head.addWidget(_type_icon_label(_cmd_type(cmd), 16))
        self.alias_label = QLabel(cmd["alias"])
        self.alias_label.setObjectName("alias")
        self.alias_label.setWordWrap(True)
        self.dot = QLabel()
        self.dot.setProperty("role", "dot")
        self.dot.setVisible(False)
        holder = QWidget()
        holder.setObjectName("miniFrame")
        holder.setFixedSize(18, 18)
        hbox = QHBoxLayout(holder)
        hbox.setContentsMargins(0, 0, 0, 0)
        self.edit_btn = QPushButton("✎")
        self.edit_btn.setProperty("role", "mini")
        self.edit_btn.setToolTip("编辑命令")
        self.edit_btn.setVisible(False)
        self.edit_btn.clicked.connect(lambda: self.edit_clicked.emit(self.cmd_id))
        hbox.addWidget(self.edit_btn)
        self.run_badge = QLabel("")
        self.run_badge.setProperty("role", "tag")
        self.run_badge.setVisible(False)
        head.addWidget(self.alias_label, 1)
        head.addWidget(self.run_badge)
        head.addWidget(self.dot)
        head.addWidget(holder)
        self.summary = QLabel(_type_label(cmd))
        self.summary.setObjectName("muted")
        self.summary.setWordWrap(True)
        self.setToolTip(_desc_tooltip(cmd))
        root.addLayout(head)
        root.addWidget(self.summary)

    def enterEvent(self, event):
        self.edit_btn.setVisible(True)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.edit_btn.setVisible(False)
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        self.clicked.emit(self.cmd_id)
        super().mousePressEvent(event)

    def set_selected(self, selected):
        self.setProperty("selected", "true" if selected else "false")
        refresh_style(self)

    def set_badge(self, text):
        """虚拟分组的运行角标：常用显示次数，最近显示最后执行时间。"""
        self.run_badge.setText(text)
        self.run_badge.setVisible(bool(text))

    def update_content(self, cmd, summary, running):
        self.alias_label.setText(cmd["alias"])
        self.summary.setText("%s · %s" % (_type_label(cmd), summary))
        self.setToolTip(_desc_tooltip(cmd))
        self.dot.setVisible(running)


class MidEntry(QFrame):
    """中栏条目：只显示名字 + 关键信息 + 搜索命中小签，不展示命令体。"""
    clicked = Signal(str)
    double_clicked = Signal(str)

    def __init__(self, cmd, info, hits=(), running=False, parent=None):
        super().__init__(parent)
        self.setObjectName("card")
        self.cmd_id = cmd["id"]
        self.setCursor(Qt.PointingHandCursor)
        root = QVBoxLayout(self)
        root.setContentsMargins(9, 6, 9, 6)
        root.setSpacing(3)
        head = QHBoxLayout()
        head.setSpacing(5)
        icon = _type_icon_label(_cmd_type(cmd), 16)
        name = QLabel(cmd["alias"])
        name.setObjectName("alias")
        name.setWordWrap(True)          # 长别名换行展示，固定行高不再裁掉尾部
        name.setMinimumWidth(1)
        head.addWidget(icon)
        head.addWidget(name, 1)
        # 运行中图标懒创建：3000 条列表只挂载前 200 张卡片，若每张都预建
        # 一个隐藏 QLabel，批量布局实测多花约 100ms（3000 条点击从 0.95s
        # 涨到 1.1s）。只有真正运行中的命令才需要这个视觉锚点。
        self._head = head
        self.run_icon = None
        self._hits = []
        self._hits_box = QWidget()
        self._hits_box.setObjectName("hitBox")
        self._hits_layout = QHBoxLayout(self._hits_box)
        self._hits_layout.setContentsMargins(0, 0, 0, 0)
        self._hits_layout.setSpacing(4)
        head.addWidget(self._hits_box)
        for hit in hits:
            self._add_hit(hit)
        root.addLayout(head)
        info_label = QLabel(info)
        info_label.setObjectName("muted")
        info_label.setWordWrap(True)
        self.setToolTip(_desc_tooltip(cmd))
        root.addWidget(info_label)
        self._icon = icon
        self.alias_label = name
        self.info_label = info_label
        self.set_running(running)

    def _add_hit(self, hit):
        chip = QLabel(hit)
        chip.setObjectName("hit")
        chip.setToolTip("搜索命中字段：%s" % hit)
        self._hits_layout.addWidget(chip)
        self._hits.append(hit)

    def set_running(self, running):
        """运行中图标显隐；首次运行时才创建控件，避免大列表每张卡片都付布局代价。"""
        if running:
            if self.run_icon is None:
                icon = QLabel()
                icon.setFixedSize(16, 16)
                icon.setPixmap(running_pixmap(16))
                icon.setToolTip("运行中")
                # 别名(name, stretch)之后、命中小签之前，紧挨命令名最醒目
                self._head.insertWidget(2, icon)
                self.run_icon = icon
            self.run_icon.show()
        elif self.run_icon is not None:
            self.run_icon.hide()

    def update_entry(self, cmd, info, hits=(), running=False):
        """复用卡片时就地更新文本/图标/命中小签，避免销毁重建整棵控件树。"""
        if self.cmd_id != cmd["id"]:
            return False
        self.alias_label.setText(cmd["alias"])
        self.info_label.setText(info)
        self.setToolTip(_desc_tooltip(cmd))
        self._icon.setPixmap(type_pixmap(_cmd_type(cmd), 16))
        self.set_running(running)
        hits = list(hits)
        if hits != self._hits:
            clear_layout(self._hits_layout)
            self._hits = []
            for hit in hits:
                self._add_hit(hit)
        # 复用卡片文本变长（别名换行 / 摘要换行 / 新增命中小签）后必须同步
        # 重算布局：updateGeometry() 只异步发请求，_append_card 紧接着取
        # sizeHint() 时拿到的仍是旧值，QListWidget 会沿用旧行高把条目裁掉，
        # 表现为「执行后内容变化的那条被裁、看起来只剩一条」。
        layout = self.layout()
        if layout is not None:
            layout.invalidate()
            layout.activate()
        self.updateGeometry()
        return True

    def mousePressEvent(self, event):
        self.clicked.emit(self.cmd_id)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        self.double_clicked.emit(self.cmd_id)
        super().mouseDoubleClickEvent(event)

    def set_selected(self, selected):
        value = "true" if selected else "false"
        if self.property("selected") == value:
            return                       # 3000 条刷新时省掉大量无谓的 polish
        self.setProperty("selected", value)
        refresh_style(self)


# ---------------------------------------------------------------------------
# 执行记录卡片
# ---------------------------------------------------------------------------
class RunRecord(QFrame):
    again_clicked = Signal(str)
    interrupt_clicked = Signal()
    open_log_clicked = Signal()

    FLUSH_LINES = 50           # 攒够行数一次性布局，避免逐行 O(n²) 卡 UI
    FLUSH_INTERVAL_MS = 200    # 低频输出最多等 200ms 也要落地

    def __init__(self, cmd_id, alias, seq, parent=None):
        super().__init__(parent)
        self.setObjectName("card")
        self.cmd_id = cmd_id
        self.seq = seq
        self.alias = alias
        self.started_at = datetime.now()
        self.status_key = "running"
        self.buffers = {False: "", True: ""}   # stdout / stderr 分别缓冲，颜色不串
        self.interrupt_cb = None
        self._pending_lines = []              # (时间戳, 正文+换行, 颜色, 斜体)
        self._flush_timer = QTimer(self)
        self._flush_timer.setSingleShot(True)
        self._flush_timer.setInterval(self.FLUSH_INTERVAL_MS)
        self._flush_timer.timeout.connect(self._flush_display)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        head = QFrame()
        head.setObjectName("miniFrame")
        h = QHBoxLayout(head)
        h.setContentsMargins(10, 6, 10, 5)
        h.setSpacing(6)
        self.badge = QLabel("运行中")
        self.badge.setProperty("role", "badge")
        self.badge.setProperty("status", "running")
        title = QLabel("#%02d  %s" % (seq, alias))
        title.setObjectName("muted")
        self.dim = QLabel("0.0s")
        self.dim.setObjectName("muted")
        self.pid_label = QLabel("")
        self.pid_label.setObjectName("muted")
        self.kill_btn = QPushButton("■ 中断")
        self.kill_btn.setProperty("role", "danger")
        self.kill_btn.setCursor(Qt.PointingHandCursor)
        self.kill_btn.clicked.connect(self.interrupt_clicked.emit)
        self.again_btn = QPushButton("↻ 再次运行")
        self.again_btn.setProperty("role", "link")
        self.again_btn.setCursor(Qt.PointingHandCursor)
        self.again_btn.setEnabled(False)
        self.again_btn.clicked.connect(lambda: self.again_clicked.emit(self.cmd_id))
        self.log_btn = QPushButton("打开日志")
        self.log_btn.setProperty("role", "link")
        self.log_btn.setCursor(Qt.PointingHandCursor)
        self.log_btn.setVisible(False)      # 只有收尾后才出现
        self.log_btn.clicked.connect(self.open_log_clicked.emit)
        h.addWidget(self.badge)
        h.addWidget(title, 1)
        h.addWidget(self.pid_label)
        h.addWidget(self.dim)
        h.addWidget(self.kill_btn)
        h.addWidget(self.again_btn)
        h.addWidget(self.log_btn)
        self.output = QTextEdit()
        self.output.setObjectName("codePreview")
        self.output.setReadOnly(True)
        self.output.setLineWrapMode(QTextEdit.WidgetWidth)
        root.addWidget(head)
        root.addWidget(self.output)
        add_shadow(self)

    def elapsed(self):
        return (datetime.now() - self.started_at).total_seconds()

    def refresh_elapsed(self):
        if self.status_key == "running":
            self.dim.setText(fmt_elapsed(self.elapsed()))

    def set_pid(self, pid):
        """运行记录在进程运行期间显示 QProcess PID。"""
        self.pid_label.setText("PID %d" % pid if pid else "")

    def set_status(self, key, text, detail=None):
        self.status_key = key
        self.badge.setText(text)
        self.badge.setProperty("status", key)
        refresh_style(self.badge)
        self.kill_btn.setVisible(key == "running")
        self.again_btn.setEnabled(key != "running")
        if detail is not None:
            self.dim.setText(detail)

    def show_log_link(self):
        """收尾后显示“打开日志”，用系统默认编辑器查看落盘日志。"""
        self.log_btn.setVisible(True)

    def append(self, text, is_error):
        """按行切分并保留半行缓冲，逐行加时间戳；stdout/stderr 分色。"""
        buf = self.buffers[is_error] + text
        parts = buf.split("\n")
        self.buffers[is_error] = parts.pop()
        for line in parts:
            self._append_line(line, is_error)

    def append_system(self, text):
        self._append_line(text, None, "#fbbf24")

    def flush(self):
        """收尾时把半行缓冲和攒批输出全部落地，保证日志/回执顺序一致。"""
        for is_error in (False, True):
            rest = self.buffers[is_error]
            if rest:
                self._append_line(rest, is_error)
                self.buffers[is_error] = ""
        self._flush_display()

    # 输出内容级别关键词 → 语义色（按行检测，命中即整行着色；顺序即优先级）
    LEVEL_RULES = (
        (r"\b(?:ERROR|FATAL|CRITICAL)\b|Traceback|Exception|❌|✗|失败|错误", "error"),
        (r"\bWARN(?:ING)?\b|⚠|警告|已弃用|deprecat", "warn"),
        (r"\bINFO\b|退出码|已中断|已超时|已保留", "info"),
        (r"\bDEBUG\b|调试", "debug"),
        (r"\b(?:DONE|OK|Succeeded)\b|✓|成功|完成", "success"),
    )
    _LEVEL_RES = tuple((QRegularExpression(p), c) for p, c in LEVEL_RULES)

    TS_COLOR = "#55607a"        # 暗色时间戳（保留常量供既有引用）
    OUT_COLOR = "#c3c9d8"       # 暗色普通 stdout
    OUTPUT_COLORS = {
        "dark": {"ts": TS_COLOR, "out": OUT_COLOR, "error": "#f87171",
                 "warn": "#f5c04e", "info": "#6ea8fe", "debug": "#5f6b85",
                 "success": "#3ddc97", "system": "#fbbf24"},
        "light": {"ts": "#6a7080", "out": "#2a2e3a", "error": "#b91c1c",
                  "warn": "#a16207", "info": "#1d4ed8", "debug": "#596176",
                  "success": "#15803d", "system": "#b45309"},
    }
    # 调用方（append_system / append_receipt）仍传暗色语义色，统一在这里归类是哪个语义。
    _SEMANTIC_OF_COLOR = {
        "#fbbf24": "system", "#f87171": "error", "#f5c04e": "warn",
        "#6ea8fe": "info", "#5f6b85": "debug", "#3ddc97": "success",
        OUT_COLOR.lower(): "out",
    }

    def _output_palette(self):
        return self.OUTPUT_COLORS["light" if _theme_is_light() else "dark"]

    def _resolve_color(self, key):
        return self._output_palette().get(key, key)

    def _append_line(self, line, is_error, color=None):
        # 先只排队：高频输出时每行做一次 cursor/scrollbar 会退化成 O(n²)。
        self._pending_lines.append((
            datetime.now().strftime("%H:%M:%S"),
            "%s\n" % line,
            self._line_color(line, is_error, color),
            color is not None,
        ))
        if len(self._pending_lines) >= self.FLUSH_LINES:
            self._flush_display()
        elif not self._flush_timer.isActive():
            self._flush_timer.start()

    def _flush_display(self):
        """攒批一次插入；只在用户没上翻时才跟随到底部。"""
        pending, self._pending_lines = self._pending_lines, []
        if not pending:
            self._flush_timer.stop()
            return
        self._flush_timer.stop()
        bar = self.output.verticalScrollBar()
        old_value = bar.value()
        follow = old_value >= bar.maximum() - 2
        cursor = self.output.textCursor()
        cursor.beginEditBlock()
        cursor.movePosition(QTextCursor.End)
        # 时间戳：独立样式（比正文弱、缩小），与正文区分；颜色随主题取
        ts_fmt = QTextCharFormat()
        ts_fmt.setForeground(QColor(self._resolve_color("ts")))
        ts_fmt.setFontPointSize(max(8.0, self.output.fontPointSize() - 1.5))
        # 正文：按来源/级别着色；系统提示行用斜体区分
        body_fmt = QTextCharFormat()
        for ts, text, color, italic in pending:
            cursor.insertText("[%s] " % ts, ts_fmt)
            body_fmt.setForeground(QColor(self._resolve_color(color)))
            body_fmt.setFontItalic(italic)
            cursor.insertText(text, body_fmt)
        cursor.endEditBlock()
        if follow:
            self.output.setTextCursor(cursor)
            bar.setValue(bar.maximum())
        else:
            bar.setValue(old_value)     # 用户正在回看历史，不抢滚动位置

    def _line_color(self, line, is_error, color):
        """返回语义色键；真正色值到 flush 时按当前主题解析，切换主题也生效。"""
        if color is not None:
            return self._SEMANTIC_OF_COLOR.get(str(color).lower(), color)
        if is_error:
            return "error"
        for rx, key in self._LEVEL_RES:
            if rx.match(line).hasMatch():
                return key
        return "out"

    def append_receipt(self, text, color):
        """收尾回执行：✓/✗ + 结果 + 耗时，整行斜体着色，与脚本输出区分开。"""
        self.flush()
        self._append_line(text, None, color)
        self._flush_display()


class TimeoutSpinBox(QSpinBox):
    """超时输入框：0 = 不限时（特殊值文本「不限时」），允许清空输入表示不限时。

    Qt 私有层把「空文本」硬编码为保留当前值（validate/valueFromText 拦不到）。
    清空若立刻置 0，用户全选重写时会闪一下「不限时」；这里只记下中间态，
    等编辑结束（失焦/回车）或读取值时再统一提交为 0。
    """

    clamped = Signal(int, int)               # (越界原值, 夹取后的值)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setRange(0, TIMEOUT_MAX)        # 0 = 不限时
        self.setSuffix(" 秒")
        self.setSpecialValueText("不限时")
        self.setKeyboardTracking(False)      # 输完再提交，避免打字中途误写配置
        self._empty_pending = False
        self._typed = ""
        self.lineEdit().textEdited.connect(self._on_text_edited)
        self.lineEdit().editingFinished.connect(self.commit)

    def _on_text_edited(self, text):
        self._empty_pending = not text.strip()
        self._typed = text                   # Qt 会在 editingFinished 里改写文本，先留原文

    def commit(self):
        """把「清空」的中间态落为 0；越界输入提示并夹取，绝不静默截断。"""
        raw = self._typed.strip()
        match = re.match(r"^([+-]?\d+)", raw)
        if match:
            value = int(match.group(1))
            if value > self.maximum() or value < self.minimum():
                clamped = min(self.maximum(), max(self.minimum(), value))
                QToolTip.showText(
                    self.mapToGlobal(self.rect().topLeft()),
                    "超时 %d 秒越界，已夹取到 %d 秒（0 = 不限时）" % (value, clamped))
                self.clamped.emit(value, clamped)
                self._typed = ""
                self._empty_pending = False
                self.setValue(clamped)
                return clamped
        if self._empty_pending or not self.lineEdit().text().strip():
            self.setValue(0)                 # 显示随之变为「不限时」
        self._empty_pending = False
        self._typed = ""
        return self.value()


# ---------------------------------------------------------------------------
# 代码语法高亮（shell / cmd / python）
# 规则是轻量正则集，覆盖运维脚本常用写法即可，不追求编译器级精确；
# 字符串/注释互斥靠 covered 数组按优先级抢占（三引号 > 行内字符串 > 注释 > 其余）。
# ---------------------------------------------------------------------------
HL_DARK = {
    "keyword": "#c792ea",   # 关键字：紫
    "builtin": "#79c0ff",   # 内建命令/函数：蓝
    "string": "#98d8a0",    # 字符串：绿
    "comment": "#5f6b85",   # 注释：灰
    "number": "#f5c04e",    # 数字：琥珀
    "var": "#f78c6c",       # 变量/参数展开：橙
    "flag": "#56d4dd",      # 选项开关 -x / --xxx / /x：青
    "decor": "#ffd866",     # python 装饰器：亮黄
}
# 浅色底上的同语义色：暗色高亮里的亮黄/浅灰在白底上几乎看不见。
HL_LIGHT = {
    "keyword": "#7c3aed", "builtin": "#1d4ed8", "string": "#15803d",
    "comment": "#6a7080", "number": "#b45309", "var": "#c2410c",
    "flag": "#0e7490", "decor": "#a16207",
}


def _theme_is_light():
    app = QApplication.instance()
    return app is not None and app.property("theme") == "light"


def _hl_palette():
    return HL_LIGHT if _theme_is_light() else HL_DARK

_PY_KEYWORDS = (
    r"\b(?:False|None|True|and|as|assert|async|await|break|class|continue|def|del|"
    r"elif|else|except|finally|for|from|global|if|import|in|is|lambda|nonlocal|not|"
    r"or|pass|raise|return|try|while|with|yield)\b")
_PY_BUILTINS = (
    r"\b(?:print|len|range|open|int|str|float|list|dict|set|tuple|bool|sum|min|max|"
    r"abs|sorted|enumerate|zip|map|filter|isinstance|type|repr|round|any|all|format|"
    r"input|bytes|exit|sys|os|re|json|time|subprocess|pathlib|Path)\b")
_SH_KEYWORDS = (
    r"\b(?:if|then|elif|else|fi|for|while|until|do|done|case|esac|function|select|"
    r"in|return|exit|local|export|readonly|declare|source|trap|eval)\b")
_SH_BUILTINS = (
    r"\b(?:echo|printf|cd|pwd|ls|cat|grep|egrep|awk|sed|cut|sort|uniq|head|tail|wc|"
    r"tr|tee|find|xargs|curl|wget|ssh|scp|sftp|rsync|tar|gzip|zip|unzip|chmod|chown|"
    r"chgrp|ln|rm|cp|mv|mkdir|rmdir|touch|kill|killall|ps|top|df|du|free|mount|umount|"
    r"sudo|apt|apt-get|yum|dnf|systemctl|journalctl|git|docker|kubectl|make|python3?|"
    r"pip3?|node|npm|jq|sleep|date|basename|dirname|read|alias|which|env|history|clear|"
    r"test|set|unset|shift|nohup|watch)\b")
_CMD_KEYWORDS = (
    r"\b(?:if|else|for|goto|call|exit|pause|shift|setlocal|endlocal|"
    r"enabledelayedexpansion|exists|errorlevel|not|defined|equ|neq|lss|leq|gtr|geq|"
    r"do|in|on|off)\b")
_CMD_BUILTINS = (
    r"\b(?:echo|set|cd|chdir|dir|copy|xcopy|robocopy|del|erase|ren|rename|md|mkdir|"
    r"rd|rmdir|move|type|more|find|findstr|sort|attrib|icacls|start|tasklist|taskkill|"
    r"sc|net|reg|schtasks|wmic|curl|tar|powershell|where|fc|timeout|choice|clip|color|"
    r"title|ver|vol|pushd|popd|python3?|pip3?|git|docker)\b")

_RX_NUMBER = r"(?<![\w.])\d+(?:\.\d+)?\b"
_RX_FLAG_SH = r"(?<![\w-])(?:--?[\w][\w-]*)(?![\w-])"
_RX_FLAG_CMD = r"(?<![\w/])/\w+\b"
_RX_VAR_SH = r"\$\{[^}]*\}|\$[\w#?@*!$-]+"
_RX_VAR_CMD = r"%~?[\w][\w~]*%?|%[*~\d]"


def _fmt(color, bold=False, italic=False):
    f = QTextCharFormat()
    f.setForeground(QColor(color))
    if bold:
        f.setFontWeight(QFont.Bold)
    if italic:
        f.setFontItalic(True)
    return f


class CodeHighlighter(QSyntaxHighlighter):
    """给 QPlainTextEdit/QTextEdit 的文档按语言上色；set_language 可随时切换。"""

    def __init__(self, typ, doc):
        super().__init__(doc)
        self._strings = []       # 行内字符串规则 [(rx, fmt)]
        self._others = []        # 其余规则 [(rx, fmt, rx_comment)]
        self._comment = None     # (rx, fmt)
        self._triple = None      # python 三引号
        self.set_language(typ)

    # -------- 语言规则装配 --------
    def set_language(self, typ):
        self._language = typ
        pal = _hl_palette()
        kw, bi, cc = _fmt(pal["keyword"], bold=True), _fmt(pal["builtin"]), None
        self._strings = [(
            QRegularExpression(r'"(?:[^"\\\n]|\\.)*"'), _fmt(pal["string"])),
            (QRegularExpression(r"'(?:[^'\\\n]|\\.)*'"), _fmt(pal["string"]))]
        self._comment = None
        self._triple = None
        if typ == "python":
            self._triple = _fmt(pal["string"])
            self._comment = (QRegularExpression(r"#[^\n]*"), _fmt(pal["comment"]))
            self._others = [
                (QRegularExpression(_PY_KEYWORDS), kw, None),
                (QRegularExpression(_PY_BUILTINS), bi, None),
                (QRegularExpression(r"@[A-Za-z_][\w.]*"), _fmt(pal["decor"]), None),
                (QRegularExpression(_RX_VAR_SH), _fmt(pal["var"]), None),
                (QRegularExpression(_RX_FLAG_SH), _fmt(pal["flag"]), None),
                (QRegularExpression(_RX_NUMBER), _fmt(pal["number"]), None),
            ]
        elif typ == "cmd":
            ci = QRegularExpression.CaseInsensitiveOption
            self._comment = (QRegularExpression(
                r"^\s*(?:rem\b.*|::.*)$", ci), _fmt(pal["comment"], italic=True))
            kwc = QRegularExpression(_CMD_KEYWORDS); kwc.setPatternOptions(ci)
            bic = QRegularExpression(_CMD_BUILTINS); bic.setPatternOptions(ci)
            self._others = [
                (kwc, kw, None), (bic, bi, None),
                (QRegularExpression(_RX_VAR_CMD), _fmt(pal["var"]), None),
                (QRegularExpression(_RX_FLAG_CMD), _fmt(pal["flag"]), None),
                (QRegularExpression(_RX_NUMBER), _fmt(pal["number"]), None),
            ]
        else:  # shell
            self._comment = (QRegularExpression(r"#[^\n]*"), _fmt(pal["comment"]))
            self._others = [
                (QRegularExpression(_SH_KEYWORDS), kw, None),
                (QRegularExpression(_SH_BUILTINS), bi, None),
                (QRegularExpression(_RX_VAR_SH), _fmt(pal["var"]), None),
                (QRegularExpression(_RX_FLAG_SH), _fmt(pal["flag"]), None),
                (QRegularExpression(_RX_NUMBER), _fmt(pal["number"]), None),
            ]
        self.rehighlight()

    def refresh_theme(self):
        """主题切换后按新色板重建格式并整篇重绘（语言保持不变）。"""
        self.set_language(getattr(self, "_language", "shell"))

    # -------- 逐块上色 --------
    def highlightBlock(self, text):
        covered = [False] * len(text)
        self.setCurrentBlockState(0)

        # 1. python 三引号块（跨行，靠块状态记忆）
        if self._triple is not None:
            self._paint_triple(text, covered)

        # 2. 行内字符串（跳过已被三引号覆盖的区间）
        for rx, fmt in self._strings:
            it = rx.globalMatch(text)
            while it.hasNext():
                m = it.next()
                self._paint(text, covered, m.capturedStart(), m.capturedEnd(), fmt)

        # 3. 注释（字符串里的 # 不算注释）
        if self._comment is not None:
            rx, fmt = self._comment
            it = rx.globalMatch(text)
            while it.hasNext():
                m = it.next()
                self._paint(text, covered, m.capturedStart(), m.capturedEnd(), fmt)

        # 4. 关键字/内建/变量/选项/数字
        for rx, fmt, _ in self._others:
            it = rx.globalMatch(text)
            while it.hasNext():
                m = it.next()
                self._paint(text, covered, m.capturedStart(), m.capturedEnd(), fmt)

    def _paint_triple(self, text, covered):
        """三引号串：进入用块状态记录，直到找到闭合符才回到普通态。"""
        quote = '"""' if self.previousBlockState() == 1 else (
            "'''" if self.previousBlockState() == 2 else None)
        i = 0
        if quote is not None:
            end = text.find(quote)
            if end == -1:
                self._paint(text, covered, 0, len(text), self._triple)
                self.setCurrentBlockState(1 if quote == '"""' else 2)
                return
            self._paint(text, covered, 0, end + 3, self._triple)
            i = end + 3
        while i < len(text):
            d = text.find('"""', i)
            s = text.find("'''", i)
            if d == -1 and s == -1:
                break
            if d != -1 and (s == -1 or d < s):
                end = text.find('"""', d + 3)
                if end == -1:
                    self._paint(text, covered, d, len(text), self._triple)
                    self.setCurrentBlockState(1)
                    return
                self._paint(text, covered, d, end + 3, self._triple)
                i = end + 3
            else:
                end = text.find("'''", s + 3)
                if end == -1:
                    self._paint(text, covered, s, len(text), self._triple)
                    self.setCurrentBlockState(2)
                    return
                self._paint(text, covered, s, end + 3, self._triple)
                i = end + 3

    def _paint(self, text, covered, start, end, fmt):
        """逐字符上色；已被更高优先级规则覆盖的区间跳过。"""
        for i in range(start, min(end, len(text))):
            if not covered[i]:
                covered[i] = True
                self.setFormat(i, 1, fmt)


