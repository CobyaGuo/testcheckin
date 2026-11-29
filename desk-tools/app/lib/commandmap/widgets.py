# -*- coding: utf-8 -*-
"""CommandMap 本地命令面板：展示控件：卡片、条目、徽章、运行记录、语法高亮。"""
import re
from datetime import datetime
from PySide6.QtCore import QEvent, QRegularExpression, Qt, QSize, Signal
from PySide6.QtGui import (QColor, QFont, QFontDatabase, QFontMetrics, QSyntaxHighlighter,
                           QTextCharFormat, QTextCursor)
from PySide6.QtWidgets import (QCheckBox, QFrame, QGraphicsDropShadowEffect, QHBoxLayout,
                               QLabel, QLayout, QPushButton, QSpinBox, QTextEdit,
                               QVBoxLayout, QWidget)

UI_FONT = "Microsoft YaHei UI"  # 与 theme.QSS 一致，Windows 中文衬线回退
from .config import fmt_elapsed
from .icons import type_pixmap


def _cmd_type(cmd):
    """链接入口由命令体判定，即使保存后的 type 是 shell/open 也显示地球图标。"""
    body = (cmd.get("body") or "").strip().lower()
    if (body.startswith(("http://", "https://", "file://", "www."))
            or (len(body) > 2 and body[1:3] == ":\\")
            or body.startswith("\\\\")):
        return "open"
    return (cmd.get("type") or "file").lower()


def _desc_tooltip(cmd):
    """命令卡片 tooltip：名称 + 描述（树/列表/卡片一致）。"""
    lines = [cmd.get("alias", "")]
    if cmd.get("note"):
        lines.append("描述：%s" % str(cmd["note"]).strip())
    typ = _cmd_type(cmd)
    lines.append("类型：%s" % ("链接入口" if typ == "open" else typ))
    return "\n".join(lines)


def _type_icon_label(typ, size=16):
    """类型小图标：不用 emoji，各类型各有专用图形（shell 终端 / cmd / Python / 链接）。"""
    label = QLabel()
    label.setObjectName("typeIcon")
    label.setFixedSize(size, size)
    label.setPixmap(type_pixmap(typ, size))
    return label
def refresh_style(widget):
    """动态属性变更后强制 QSS 重新计算（不调用 setStyleSheet）。"""
    widget.style().unpolish(widget)
    widget.style().polish(widget)


def clear_layout(layout, reuse=False):
    """清空布局。必须先 hide 再摘除：可见控件被 setParent(None) 会短暂变成
    顶层窗口（标题默认为应用名 python），表现为点击运行时闪出两个 python 框。
    reuse=True 时只摘下保留（执行记录卡）；其余控件直接销毁。
    """
    if layout is None:
        return
    holder = layout.parent() if isinstance(layout.parent(), QWidget) else None
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.hide()
            # 不能摘成无父对象：可见控件会瞬间成为顶层窗口（标题 python），
            # 停在布局所属控件上等待复用或销毁即可。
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
        self.summary = QLabel(cmd["type"])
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
        self.summary.setText("%s · %s" % (cmd["type"], summary))
        self.setToolTip(_desc_tooltip(cmd))
        self.dot.setVisible(running)


class MidEntry(QFrame):
    """中栏条目：只显示名字 + 关键信息 + 搜索命中小签，不展示命令体。"""
    clicked = Signal(str)
    double_clicked = Signal(str)

    def __init__(self, cmd, info, hits=(), parent=None):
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
        head.addWidget(icon)
        head.addWidget(name, 1)
        for hit in hits:
            chip = QLabel(hit)
            chip.setObjectName("hit")
            chip.setToolTip("搜索命中字段：%s" % hit)
            head.addWidget(chip)
        root.addLayout(head)
        info_label = QLabel(info)
        info_label.setObjectName("muted")
        self.setToolTip(_desc_tooltip(cmd))
        root.addWidget(info_label)
        self.alias_label = name
        self.info_label = info_label

    def mousePressEvent(self, event):
        self.clicked.emit(self.cmd_id)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        self.double_clicked.emit(self.cmd_id)
        super().mouseDoubleClickEvent(event)

    def set_selected(self, selected):
        self.setProperty("selected", "true" if selected else "false")
        refresh_style(self)


# ---- 左树图标：emoji 渲染成 16px 小 QIcon（对齐 filemap 原生树风格）----
# 原生 QTreeWidget 用 setIcon 显示，不再自绘大 emoji / 虚线大括号 / 彩色分区框。
_NAV_ICON_CACHE = {}


class TagPill(QPushButton):
    def __init__(self, text, count=None, running=False, active=False, parent=None):
        super().__init__(parent)
        self.setProperty("role", "pill")
        self.setProperty("active", "true" if active else "false")
        self.tag = text
        layout = QHBoxLayout(self)
        layout.setContentsMargins(9, 3, 9, 3)
        layout.setSpacing(5)
        label = QLabel("%s  %s" % (text, count) if count is not None else text)
        label.setObjectName("pillText")
        layout.addWidget(label)
        if running:
            dot = QLabel("●")
            dot.setProperty("role", "rundot")
            layout.addWidget(dot)
        refresh_style(self)


# ---------------------------------------------------------------------------
# 执行记录卡片
# ---------------------------------------------------------------------------
class RunRecord(QFrame):
    again_clicked = Signal(str)
    interrupt_clicked = Signal()
    open_log_clicked = Signal()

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
        self.output.setObjectName("output")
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
        for is_error in (False, True):
            rest = self.buffers[is_error]
            if rest:
                self._append_line(rest, is_error)
                self.buffers[is_error] = ""

    # 输出内容级别关键词 → 颜色（按行检测，命中即整行着色；先后顺序即优先级）
    LEVEL_RULES = (
        (r"\b(?:ERROR|FATAL|CRITICAL)\b|Traceback|Exception|❌|✗|失败|错误", "#f87171"),
        (r"\bWARN(?:ING)?\b|⚠|警告|已弃用|deprecat", "#f5c04e"),
        (r"\bINFO\b|退出码|已中断|已超时|已保留", "#6ea8fe"),
        (r"\bDEBUG\b|调试", "#5f6b85"),
        (r"\b(?:DONE|OK|Succeeded)\b|✓|成功|完成", "#3ddc97"),
    )
    _LEVEL_RES = tuple((QRegularExpression(p), c) for p, c in LEVEL_RULES)

    TS_COLOR = "#55607a"        # 时间戳：暗灰蓝、小一号
    OUT_COLOR = "#c3c9d8"       # 普通 stdout

    def _append_line(self, line, is_error, color=None):
        ts = datetime.now().strftime("%H:%M:%S")
        cursor = self.output.textCursor()
        cursor.movePosition(QTextCursor.End)
        # 时间戳：独立样式（暗色、缩小），与正文区分
        ts_fmt = QTextCharFormat()
        ts_fmt.setForeground(QColor(self.TS_COLOR))
        ts_fmt.setFontPointSize(max(8.0, self.output.fontPointSize() - 1.5))
        cursor.insertText("[%s] " % ts, ts_fmt)
        # 正文：按来源/级别着色；系统提示行用斜体区分
        fmt = QTextCharFormat()
        fmt.setForeground(QColor(self._line_color(line, is_error, color)))
        if color is not None:
            fmt.setFontItalic(True)
        cursor.insertText("%s\n" % line, fmt)
        self.output.setTextCursor(cursor)
        self.output.verticalScrollBar().setValue(self.output.verticalScrollBar().maximum())

    def _line_color(self, line, is_error, color):
        """行级颜色：调用方指定 > stderr 红 > 级别关键词 > 普通 stdout。"""
        if color is not None:
            return color
        if is_error:
            return "#f87171"
        for rx, c in self._LEVEL_RES:
            if rx.match(line).hasMatch():
                return c
        return self.OUT_COLOR

    def append_receipt(self, text, color):
        """收尾回执行：✓/✗ + 结果 + 耗时，整行斜体着色，与脚本输出区分开。"""
        self.flush()
        self._append_line(text, None, color)


class TimeoutSpinBox(QSpinBox):
    """超时输入框：0 = 不限时（特殊值文本「不限时」），且允许直接清空输入（空 = 不限时）。

    Qt 私有层把「空文本」硬编码为保留当前值（validate/valueFromText 拦不到），
    这里用 textEdited 钩子兜底：用户把输入清空时立即落为 0，显示「不限时」。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setRange(0, 86400)              # 0 = 不限时
        self.setSuffix(" 秒")
        self.setSpecialValueText("不限时")
        self.setKeyboardTracking(False)      # 输完再提交，避免打字中途误写配置
        self.lineEdit().textEdited.connect(self._on_text_edited)

    def _on_text_edited(self, text):
        if text.strip() == "" and self.value() != 0:
            self.setValue(0)                 # 显示随之变为「不限时」


# ---------------------------------------------------------------------------
# 代码语法高亮（shell / cmd / python）
# 规则是轻量正则集，覆盖运维脚本常用写法即可，不追求编译器级精确；
# 字符串/注释互斥靠 covered 数组按优先级抢占（三引号 > 行内字符串 > 注释 > 其余）。
# ---------------------------------------------------------------------------
HL = {
    "keyword": "#c792ea",   # 关键字：紫
    "builtin": "#79c0ff",   # 内建命令/函数：蓝
    "string": "#98d8a0",    # 字符串：绿
    "comment": "#5f6b85",   # 注释：灰
    "number": "#f5c04e",    # 数字：琥珀
    "var": "#f78c6c",       # 变量/参数展开：橙
    "flag": "#56d4dd",      # 选项开关 -x / --xxx / /x：青
    "decor": "#ffd866",     # python 装饰器：亮黄
}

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
        kw, bi, cc = _fmt(HL["keyword"], bold=True), _fmt(HL["builtin"]), None
        self._strings = [(
            QRegularExpression(r'"(?:[^"\\\n]|\\.)*"'), _fmt(HL["string"])),
            (QRegularExpression(r"'(?:[^'\\\n]|\\.)*'"), _fmt(HL["string"]))]
        self._comment = None
        self._triple = None
        if typ == "python":
            self._triple = _fmt(HL["string"])
            self._comment = (QRegularExpression(r"#[^\n]*"), _fmt(HL["comment"]))
            self._others = [
                (QRegularExpression(_PY_KEYWORDS), kw, None),
                (QRegularExpression(_PY_BUILTINS), bi, None),
                (QRegularExpression(r"@[A-Za-z_][\w.]*"), _fmt(HL["decor"]), None),
                (QRegularExpression(_RX_VAR_SH), _fmt(HL["var"]), None),
                (QRegularExpression(_RX_FLAG_SH), _fmt(HL["flag"]), None),
                (QRegularExpression(_RX_NUMBER), _fmt(HL["number"]), None),
            ]
        elif typ == "cmd":
            ci = QRegularExpression.CaseInsensitiveOption
            self._comment = (QRegularExpression(
                r"^\s*(?:rem\b.*|::.*)$", ci), _fmt(HL["comment"], italic=True))
            kwc = QRegularExpression(_CMD_KEYWORDS); kwc.setPatternOptions(ci)
            bic = QRegularExpression(_CMD_BUILTINS); bic.setPatternOptions(ci)
            self._others = [
                (kwc, kw, None), (bic, bi, None),
                (QRegularExpression(_RX_VAR_CMD), _fmt(HL["var"]), None),
                (QRegularExpression(_RX_FLAG_CMD), _fmt(HL["flag"]), None),
                (QRegularExpression(_RX_NUMBER), _fmt(HL["number"]), None),
            ]
        else:  # shell
            self._comment = (QRegularExpression(r"#[^\n]*"), _fmt(HL["comment"]))
            self._others = [
                (QRegularExpression(_SH_KEYWORDS), kw, None),
                (QRegularExpression(_SH_BUILTINS), bi, None),
                (QRegularExpression(_RX_VAR_SH), _fmt(HL["var"]), None),
                (QRegularExpression(_RX_FLAG_SH), _fmt(HL["flag"]), None),
                (QRegularExpression(_RX_NUMBER), _fmt(HL["number"]), None),
            ]
        self.rehighlight()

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


