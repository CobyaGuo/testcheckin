# -*- coding: utf-8 -*-
"""CommandMap 本地命令面板：对话框：命令编辑、标签统计。"""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QDialog, QFrame,
                               QGridLayout, QGroupBox, QHBoxLayout, QLabel, QLayout,
                               QLineEdit, QMessageBox, QPlainTextEdit, QPushButton,
                               QScrollArea, QRadioButton, QVBoxLayout, QWidget)

from .common import *  # noqa: F403
from .config import format_env_text, parse_env_text
from .widgets import CodeHighlighter, TimeoutSpinBox

class NameDescDialog(QDialog):
    """通用「名称 + 描述」编辑：收藏集 / 标签 / 链接入口共用。

    描述按 filemap 的约定写进树节点 tooltip，支持多行；名称只读时用于纯改描述。
    只收集输入，不落盘；调用方确认后自行写配置并重建树。
    """

    def __init__(self, parent=None, title="", name="", note="",
                 name_label="名称：", name_placeholder="",
                 note_placeholder="说明用途，例如：接口自动化回归用例", read_only=False):
        super().__init__(parent)
        self.setModal(True)
        self.setWindowTitle(title or "编辑信息")
        self.resize(420, 260)
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(8)
        root.addWidget(QLabel(name_label))
        self.name_edit = QLineEdit(name)
        self.name_edit.setObjectName("nameEdit")
        self.name_edit.setReadOnly(read_only)
        if name_placeholder:
            self.name_edit.setPlaceholderText(name_placeholder)
        root.addWidget(self.name_edit)
        root.addWidget(QLabel("描述（tooltip 中展示，支持多行）："))
        self.note_edit = QPlainTextEdit(note or "")
        self.note_edit.setObjectName("noteEdit")
        self.note_edit.setMaximumHeight(110)
        self.note_edit.setPlaceholderText(note_placeholder)
        root.addWidget(self.note_edit)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        save = QPushButton("保存")
        save.setProperty("role", "primary")
        save.clicked.connect(self.accept)
        for btn in (cancel, save):
            btn.setCursor(Qt.PointingHandCursor)
            buttons.addWidget(btn)
        root.addLayout(buttons)
        (self.note_edit if read_only else self.name_edit).setFocus()

    def values(self):
        """返回 (名称, 描述)；两端空白按用户习惯裁掉。"""
        return self.name_edit.text().strip(), self.note_edit.toPlainText().strip()


class TagStatsDialog(QDialog):
    """侧栏「标签统计」入口：只读统计，不提供任何批量改标签操作。"""

    def __init__(self, parent, stats):
        super().__init__(parent)
        self.setModal(True)
        self.setWindowTitle("标签统计")
        self.resize(380, 340)
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(8)
        caption = QLabel("按命令数降序 · 弱化显示的是只有一条命令使用的标签")
        caption.setObjectName("muted")
        caption.setWordWrap(True)
        root.addWidget(caption)
        grid = QGridLayout()
        grid.setContentsMargins(4, 4, 4, 4)
        grid.setSpacing(6)
        if stats:
            for idx, (tag, count) in enumerate(stats):
                label = QLabel("%s · %d 条" % (tag, count))
                if count <= 1:
                    label.setObjectName("tagWeak")
                    label.setToolTip("仅 1 条命令使用，标签切得过碎")
                grid.addWidget(label, idx // 2, idx % 2)
        else:
            empty = QLabel("暂无标签")
            empty.setObjectName("muted")
            grid.addWidget(empty, 0, 0)
        root.addLayout(grid)
        root.addStretch(1)
        close_btn = QPushButton("关闭")
        close_btn.setProperty("role", "link")
        close_btn.setCursor(Qt.PointingHandCursor)
        close_btn.clicked.connect(self.accept)
        root.addWidget(close_btn, 0, Qt.AlignRight)


class CommandDialog(QDialog):
    def __init__(self, parent, command, all_tags, is_new=False, tag_stats=None):
        super().__init__(parent)
        self.command = dict(command)
        self.is_new = is_new
        self.action = None
        self.result_command = None
        self.extra_tags = []
        self.setModal(True)
        self.setWindowTitle("新建命令" if is_new else "编辑命令 · %s" % command["alias"])
        self.resize(580, 660)

        # 表单内容较长，放进可滚动区域，小屏也不会裁掉底部按钮
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.viewport().setObjectName("dialogViewport")
        content = QWidget()
        scroll.setWidget(content)
        outer.addWidget(scroll)

        root = QVBoxLayout(content)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(7)

        self.alias_edit = QLineEdit(command["alias"])
        self.alias_edit.setPlaceholderText("别名（必填）")
        root.addLayout(self._row("别名 *", self.alias_edit))

        type_row = QHBoxLayout()
        type_row.setSpacing(14)
        self.type_group = QButtonGroup(self)
        # open 是链接入口的内部类型，不在三选一 UI 中；编辑保存时回退 shell，
        # 链接身份由命令体（URL/路径）判定，不会丢。
        current_type = command["type"] if command["type"] in TYPES else "shell"
        for typ in TYPES:
            btn = QRadioButton(typ)
            btn.setChecked(typ == current_type)
            self.type_group.addButton(btn)
            type_row.addWidget(btn)
        type_row.addStretch(1)
        root.addLayout(self._row("类型", type_row))
        self.type_group.buttonClicked.connect(
            lambda btn: self.body_hl.set_language(btn.text()))

        self.body_edit = QPlainTextEdit(command["body"])
        self.body_edit.setObjectName("code")
        self.body_edit.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        self.body_edit.setMinimumHeight(120)
        self.body_hl = CodeHighlighter(command["type"], self.body_edit.document())
        root.addLayout(self._row("命令体", self.body_edit))

        self.cwd_edit = QLineEdit(command["cwd"])
        self.cwd_edit.setPlaceholderText("留空则使用启动目录")
        root.addLayout(self._row("工作目录", self.cwd_edit))

        # 命令级环境变量：每行 KEY=VALUE，显式值覆盖默认 PYTHONUNBUFFERED=1；
        # 留空则完全继承系统环境。PowerShell 类型接入时用它注入 PSModulePath 等。
        self.env_edit = QPlainTextEdit(format_env_text(command.get("env")))
        self.env_edit.setMinimumHeight(56)
        self.env_edit.setPlaceholderText("环境变量覆盖（可选），每行 KEY=VALUE\n例如：NO_COLOR=1")
        self.env_edit.setToolTip(
            "每行一个 KEY=VALUE；# 开头为注释。\n"
            "这里的值会覆盖系统同名环境变量（含默认 PYTHONUNBUFFERED=1）。")
        root.addLayout(self._row("环境变量", self.env_edit))

        self.timeout_spin = TimeoutSpinBox()
        self.timeout_spin.setValue(command["timeoutSec"])
        self.timeout_spin.setToolTip(
            "0、留空或选择「不限时」表示不限时，命令只能手动中断；\n"
            "若主界面勾选了「全局跳过超时」，此项不生效")
        root.addLayout(self._row("超时", self.timeout_spin))

        parallel_row = QHBoxLayout()
        parallel_row.setSpacing(14)
        self.parallel_group = QButtonGroup(self)
        for mode in PARALLEL_MODES:
            btn = QRadioButton(mode)
            btn.setChecked(mode == command["parallel"])
            self.parallel_group.addButton(btn)
            parallel_row.addWidget(btn)
        parallel_row.addStretch(1)
        root.addLayout(self._row("并行", parallel_row))

        tags_box = QGroupBox("标签")
        tags_layout = QVBoxLayout(tags_box)
        self.tags_grid = QGridLayout()
        self.tag_checkboxes = {}
        all_tags = sorted(set(all_tags) | set(command["tags"]))
        for idx, tag in enumerate(all_tags):
            cb = QCheckBox(tag)
            cb.setChecked(tag in command["tags"])
            self.tag_checkboxes[tag] = cb
            self.tags_grid.addWidget(cb, idx // 3, idx % 3)
        tags_layout.addLayout(self.tags_grid)
        new_tag_row = QHBoxLayout()
        self.new_tag_edit = QLineEdit()
        self.new_tag_edit.setPlaceholderText("新标签名")
        new_tag_btn = QPushButton("＋ 新建标签")
        new_tag_btn.setCursor(Qt.PointingHandCursor)
        new_tag_btn.clicked.connect(self._add_tag)
        new_tag_row.addWidget(self.new_tag_edit, 1)
        new_tag_row.addWidget(new_tag_btn)
        tags_layout.addLayout(new_tag_row)
        root.addWidget(tags_box)

        # 标签统计：纯展示，不提供批量改标签入口，避免误操作。
        stats_box = QGroupBox("标签统计")
        stats_box.setToolTip("按命令数降序；弱化显示的是只有一条命令使用的标签")
        stats_grid = QGridLayout(stats_box)
        stats_grid.setContentsMargins(8, 8, 8, 8)
        stats_grid.setSpacing(4)
        if tag_stats:
            for idx, (tag, count) in enumerate(tag_stats):
                label = QLabel("%s · %d 条" % (tag, count))
                if count <= 1:
                    label.setObjectName("tagWeak")
                    label.setToolTip("仅 1 条命令使用，标签切得过碎")
                stats_grid.addWidget(label, idx // 3, idx % 3)
        else:
            empty = QLabel("暂无标签")
            empty.setObjectName("muted")
            stats_grid.addWidget(empty, 0, 0)
        root.addWidget(stats_box)

        self.note_edit = QPlainTextEdit(command["note"])
        self.note_edit.setMinimumHeight(56)
        self.note_edit.setPlaceholderText("描述（ tooltip 中展示，支持多行）")
        root.addLayout(self._row("描述", self.note_edit))

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addStretch(1)
        run_btn = QPushButton("▶ 运行（保存并立即执行）")
        run_btn.setProperty("role", "primary")
        run_btn.clicked.connect(self._on_run)
        save_btn = QPushButton("保存并关闭")
        save_btn.clicked.connect(self._on_save)
        delete_btn = QPushButton("删除…")
        delete_btn.setProperty("role", "danger")
        delete_btn.setVisible(not is_new)
        delete_btn.clicked.connect(self._on_delete)
        cancel_btn = QPushButton("取消")
        cancel_btn.clicked.connect(self.reject)
        for btn in (run_btn, save_btn, delete_btn, cancel_btn):
            btn.setCursor(Qt.PointingHandCursor)
            buttons.addWidget(btn)
        root.addLayout(buttons)

    @staticmethod
    def _row(title, control):
        """表单行：右侧既可以是控件，也可以是单选按钮所在的 QHBoxLayout。"""
        row = QHBoxLayout()
        label = QLabel(title)
        label.setObjectName("field")
        label.setFixedWidth(74)
        label.setAlignment(Qt.AlignTop)
        row.addWidget(label)
        if isinstance(control, QLayout):
            row.addLayout(control, 1)
        else:
            row.addWidget(control, 1)
        return row

    def _add_tag(self):
        name = self.new_tag_edit.text().strip()
        if not name:
            QMessageBox.warning(self, "新建标签", "请输入标签名。")
            return
        if name not in self.tag_checkboxes:
            cb = QCheckBox(name)
            cb.setChecked(True)
            self.tag_checkboxes[name] = cb
            self.extra_tags.append(name)
            idx = len(self.tag_checkboxes) - 1
            self.tags_grid.addWidget(cb, idx // 3, idx % 3)
        else:
            self.tag_checkboxes[name].setChecked(True)
        self.new_tag_edit.clear()

    def _collect(self):
        type_btn = self.type_group.checkedButton()
        typ = type_btn.text() if type_btn is not None else "shell"
        parallel_btn = self.parallel_group.checkedButton()
        parallel = parallel_btn.text() if parallel_btn is not None else "允许"
        return {
            "id": self.command["id"],
            "alias": self.alias_edit.text().strip(),
            "type": typ,
            "body": self.body_edit.toPlainText(),
            "tags": [t for t, cb in self.tag_checkboxes.items() if cb.isChecked()],
            "note": self.note_edit.toPlainText(),
            "cwd": self.cwd_edit.text().strip(),
            "env": parse_env_text(self.env_edit.toPlainText()),
            "timeoutSec": self.timeout_spin.commit(),
            "parallel": parallel,
        }

    def _validate(self):
        if not self.alias_edit.text().strip():
            QMessageBox.warning(self, "缺少别名", "别名不能为空。")
            self.alias_edit.setFocus()
            return False
        return True

    def _on_run(self):
        if self._validate():
            self.result_command = self._collect()
            self.action = "run"
            self.accept()

    def _on_save(self):
        if self._validate():
            self.result_command = self._collect()
            self.action = "save"
            self.accept()

    def _on_delete(self):
        answer = QMessageBox.question(
            self, "删除命令",
            "确认删除「%s」？\n已启动的运行任务不受影响。" % self.command["alias"],
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer == QMessageBox.Yes:
            self.result_command = dict(self.command)
            self.action = "delete"
            self.accept()


# ---------------------------------------------------------------------------
# 主窗口
# ---------------------------------------------------------------------------
