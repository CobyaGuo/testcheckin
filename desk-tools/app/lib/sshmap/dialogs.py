# -*- coding: utf-8 -*-
"""SSHMap：主机 / 命令 / 风险 / 批量等对话框。"""
from .common import *
from .config import *
from .icons import nav_icon

class HostDialog(QDialog):
    """「＋ 会话」的主机选择框：name + user@host + 状态灯文字。"""

    def __init__(self, parent, hosts, connected_ids):
        super().__init__(parent)
        self.setWindowTitle("新建 SSH 会话")
        self.resize(430, 330)
        self.selected = None
        root = QVBoxLayout(self)
        tip = QLabel("选择主机（已在连接中的会话会直接切换）")
        tip.setObjectName("field")
        root.addWidget(tip)
        self.list = QListWidget()
        for host in hosts:
            state = "已连接" if host["id"] in connected_ids else "可连接"
            item = QListWidgetItem("%s     %s@%s:%s     [%s]" % (
                host["name"], host["user"], host["host"], host["port"], state))
            item.setData(Qt.UserRole, host)
            self.list.addItem(item)
        if hosts:
            self.list.setCurrentRow(0)
        self.list.itemDoubleClicked.connect(self._accept)
        root.addWidget(self.list, 1)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        ok = QPushButton("连接")
        ok.setProperty("role", "primary")
        ok.clicked.connect(self._accept)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        for btn in (ok, cancel):
            btn.setCursor(Qt.PointingHandCursor)
            buttons.addWidget(btn)
        root.addLayout(buttons)

    def _accept(self):
        item = self.list.currentItem()
        if item is None:
            QMessageBox.warning(self, "新建会话", "请先选择一台主机。")
            return
        self.selected = item.data(Qt.UserRole)
        self.accept()


class SshCommandDialog(QDialog):
    """精简命令编辑：别名*、命令体、标签（勾选 + 新建）、备注。"""

    def __init__(self, parent, command, all_tags, is_new=False, tag_stats=None, tag_notes=None):
        super().__init__(parent)
        self.command = dict(command)
        self.is_new = is_new
        self.extra_tags = []               # 对话框内新建、尚未落盘的标签
        self.tag_notes = tag_notes or {}
        self.result_command = None
        self.action = None
        self.setModal(True)
        self.setWindowTitle("新建快捷命令" if is_new else "编辑 · %s" % command["alias"])
        self.resize(560, 560)
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(8)

        self.alias_edit = QLineEdit(command["alias"])
        self.alias_edit.setPlaceholderText("别名（必填）")
        root.addLayout(self._row("别名 *", self.alias_edit))

        self.body_edit = QPlainTextEdit(command["body"])
        self.body_edit.setObjectName("code")
        self.body_edit.setPlaceholderText("发到远端 shell 的文本，多行逐行发送")
        self.body_edit.setMinimumHeight(150)
        root.addLayout(self._row("命令体", self.body_edit))

        tags_box = QGroupBox("标签")
        tags_layout = QVBoxLayout(tags_box)
        self.tags_grid = QGridLayout()
        self.tag_checkboxes = {}
        for idx, tag in enumerate(sorted(set(all_tags) | set(command["tags"]))):
            cb = QCheckBox(tag)
            cb.setChecked(tag in command["tags"])
            note = self.tag_notes.get(tag, "")
            cb.setToolTip(("描述：" + note + "\n") if note else "")
            self.tag_checkboxes[tag] = cb
            self.tags_grid.addWidget(cb, idx // 3, idx % 3)
        if not self.tag_checkboxes:
            empty = QLabel("暂无标签，可在下方直接新建")
            empty.setObjectName("muted")
            self.tags_grid.addWidget(empty, 0, 0)
        tags_layout.addLayout(self.tags_grid)
        new_row = QHBoxLayout()
        self.new_tag_edit = QLineEdit()
        self.new_tag_edit.setPlaceholderText("新标签名")
        add_btn = QPushButton("＋ 新建标签")
        add_btn.setCursor(Qt.PointingHandCursor)
        add_btn.clicked.connect(self._add_tag)
        new_row.addWidget(self.new_tag_edit, 1)
        new_row.addWidget(add_btn)
        tags_layout.addLayout(new_row)
        root.addWidget(tags_box)

        if tag_stats:
            stats_box = QGroupBox("标签统计（纯展示）")
            stats_box.setToolTip("按主机数 + 命令数统计；弱化的标签只有一处使用")
            stats_grid = QGridLayout(stats_box)
            for idx, (tag, row) in enumerate(tag_stats[:18]):
                total = int(row.get("hosts", 0)) + int(row.get("commands", 0))
                label = QLabel("%s · %d 处" % (tag, total))
                if total <= 1:
                    label.setObjectName("tagWeak")
                label.setToolTip("主机 %d · 命令 %d" % (row.get("hosts", 0), row.get("commands", 0)))
                stats_grid.addWidget(label, idx // 3, idx % 3)
            root.addWidget(stats_box)

        flags = QHBoxLayout()
        self.starred_cb = QCheckBox("收藏（面板置顶）")
        self.starred_cb.setChecked(bool(command.get("starred")))
        self.readonly_cb = QCheckBox("只读命令（允许批量发送）")
        self.readonly_cb.setChecked(bool(command.get("readonly")))
        flags.addWidget(self.starred_cb)
        flags.addWidget(self.readonly_cb)
        flags.addStretch(1)
        root.addLayout(flags)

        env_box = QGroupBox("适用环境（全不勾 = 所有环境）")
        env_grid = QGridLayout(env_box)
        self.env_checkboxes = {}
        current_envs = command.get("envs") or []
        for idx, env in enumerate(ENV_CHOICES):
            cb = QCheckBox(env)
            cb.setChecked(env in current_envs)
            self.env_checkboxes[env] = cb
            env_grid.addWidget(cb, idx // 4, idx % 4)
        root.addWidget(env_box)

        self.note_edit = QPlainTextEdit(command["note"])
        self.note_edit.setMinimumHeight(60)
        self.note_edit.setPlaceholderText("备注（可选）")
        root.addLayout(self._row("备注", self.note_edit))

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        save = QPushButton("保存并关闭")
        save.setProperty("role", "primary")
        save.clicked.connect(self._on_save)
        delete = QPushButton("删除…")
        delete.setProperty("role", "danger")
        delete.setVisible(not is_new)
        delete.clicked.connect(self._on_delete)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        for btn in (save, delete, cancel):
            btn.setCursor(Qt.PointingHandCursor)
            buttons.addWidget(btn)
        root.addLayout(buttons)

    @staticmethod
    def _row(title, control):
        row = QHBoxLayout()
        label = QLabel(title)
        label.setObjectName("field")
        label.setFixedWidth(58)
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
            cb.setToolTip("新标签：保存后会登记到标签库，其他命令/主机也能直接勾选")
            self.tag_checkboxes[name] = cb
            self.extra_tags.append(name)
            idx = len(self.tag_checkboxes) - 1
            self.tags_grid.addWidget(cb, idx // 3, idx % 3)
        else:
            self.tag_checkboxes[name].setChecked(True)
        self.new_tag_edit.clear()

    def _collect(self):
        return {
            "id": self.command["id"],
            "alias": self.alias_edit.text().strip(),
            "body": self.body_edit.toPlainText(),
            "tags": [t for t, cb in self.tag_checkboxes.items() if cb.isChecked()],
            "note": self.note_edit.toPlainText(),
            "starred": self.starred_cb.isChecked(),
            "readonly": self.readonly_cb.isChecked(),
            "envs": [env for env, cb in self.env_checkboxes.items() if cb.isChecked()],
        }

    def _on_save(self):
        alias = self.alias_edit.text().strip()
        if not alias:
            QMessageBox.warning(self, "缺少别名", "别名不能为空。")
            self.alias_edit.setFocus()
            return
        self.result_command = self._collect()
        self.action = "save"
        self.accept()

    def _on_delete(self):
        answer = QMessageBox.question(
            self, "删除命令", "确认删除「%s」？\n已发送的命令不受影响。" % self.command["alias"],
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer == QMessageBox.Yes:
            self.result_command = dict(self.command)
            self.action = "delete"
            self.accept()


class RiskDialog(QDialog):
    """高危命令二次确认：目标、完整命令、命中原因必须同时可见。"""

    def __init__(self, parent, host, text, labels, source="", targets=None):
        super().__init__(parent)
        self.setModal(True)
        self.setWindowTitle("高危命令确认")
        self.resize(560, 330)
        self.choice = None
        hosts = list(targets) if targets else [host]
        # 批量路径只要有一台生产机就必须走生产确认：不能只看 targets[0]。
        prod_count = sum(1 for h in hosts if h.get("env") == "生产")
        root = QVBoxLayout(self)
        if targets:
            names = "、".join("%s（%s）" % (h.get("name", "?"), h.get("env", "未标注"))
                              for h in hosts[:6])
            if len(hosts) > 6:
                names += " 等 %d 台" % len(hosts)
            title = QLabel("即将批量发送到 %d 台：%s" % (len(hosts), names))
        else:
            title = QLabel("即将发送到：%s  （%s@%s · %s）" % (
                host["name"], host["user"], host["host"], host.get("env", "未标注")))
        title.setObjectName("cardName")
        root.addWidget(title)
        why = QLabel("命中风险：%s%s" % ("、".join(labels) or "生产环境高危操作",
                                       "    来源：" + source if source else ""))
        why.setObjectName("field")
        root.addWidget(why)
        preview = QPlainTextEdit(text)
        preview.setObjectName("codePreview")
        preview.setReadOnly(True)
        preview.setMinimumHeight(120)
        root.addWidget(preview)
        self.confirm_cb = None
        if prod_count:
            self.confirm_cb = QCheckBox(
                "我确认在【生产】环境执行以上命令（目标含 %d 台生产机）" % prod_count)
            root.addWidget(self.confirm_cb)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        fill = QPushButton("仅填入")
        fill.clicked.connect(lambda: self._choose("fill"))
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        self.send_btn = QPushButton("确认执行")
        self.send_btn.setProperty("role", "danger")
        self.send_btn.clicked.connect(lambda: self._choose("send"))
        for btn in (fill, cancel, self.send_btn):
            btn.setCursor(Qt.PointingHandCursor)
            buttons.addWidget(btn)
        root.addLayout(buttons)
        if self.confirm_cb is not None:
            self.send_btn.setEnabled(False)
            self.confirm_cb.stateChanged.connect(
                lambda: self.send_btn.setEnabled(self.confirm_cb.isChecked()))
            fill.setDefault(True)
        else:
            self.send_btn.setDefault(True)

    def _choose(self, choice):
        self.choice = choice
        self.accept()


class CommandPalette(QDialog):
    """Ctrl+K 命令面板：搜别名/命令体/备注/标签，收藏置顶，最近使用优先。

    输入走短防抖，结果最多渲染 MAX_COMMAND_RESULTS 条，避免大命令库逐字卡死。
    """

    def __init__(self, parent, commands, env, recent_ids):
        super().__init__(parent)
        self.setWindowTitle("快捷命令")
        self.resize(660, 460)
        self.commands, self.env = list(commands), env
        self.recent = {cid: -i for i, cid in enumerate(recent_ids)}
        self.result = None
        self.action = None
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.timeout.connect(self._refresh)
        root = QVBoxLayout(self)
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索别名 / 命令体 / 备注 / 标签…")
        self.search.textChanged.connect(self._on_search_changed)
        root.addWidget(self.search)
        tag_row = QHBoxLayout()
        self.tag_checks = {}
        for tag in sorted({t for c in commands for t in c["tags"]}):
            cb = QCheckBox(tag)
            cb.stateChanged.connect(self._refresh)
            self.tag_checks[tag] = cb
            tag_row.addWidget(cb)
        tag_row.addStretch(1)
        root.addLayout(tag_row)
        self.list = QListWidget()
        self.list.itemDoubleClicked.connect(lambda: self._choose("send"))
        root.addWidget(self.list, 1)
        self.limit_label = QLabel("")
        self.limit_label.setObjectName("muted")
        root.addWidget(self.limit_label)
        buttons = QHBoxLayout()
        buttons.addWidget(QLabel("↑↓ 选择 · Enter 发送 · Shift+Enter 填入"))
        buttons.addStretch(1)
        fill = QPushButton("填入")
        fill.clicked.connect(lambda: self._choose("fill"))
        send = QPushButton("发送")
        send.setProperty("role", "primary")
        send.clicked.connect(lambda: self._choose("send"))
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        for btn in (fill, send, cancel):
            btn.setCursor(Qt.PointingHandCursor)
            buttons.addWidget(btn)
        root.addLayout(buttons)
        self._refresh()
        self.search.setFocus()

    def _on_search_changed(self, _text=""):
        """大命令库逐字输入走短防抖；小库即时筛选，保留原有手感。"""
        if len(self.commands) > 1000:
            self._refresh_timer.start(SEARCH_DEBOUNCE_MS)
        else:
            self._refresh()

    def _refresh(self):
        self._refresh_timer.stop()
        term = self.search.text().strip().lower()
        active_tags = {tag for tag, cb in self.tag_checks.items() if cb.isChecked()}
        items = []
        for cmd in self.commands:
            if not command_allowed(cmd, self.env):
                continue
            if active_tags and not active_tags.intersection(cmd["tags"]):
                continue
            haystack = " ".join([cmd["alias"], cmd["body"], cmd["note"]] + cmd["tags"]).lower()
            if term and term not in haystack:
                continue
            items.append(cmd)
        # 单次复合排序：收藏置顶 → 最近使用优先（recent 存的是 -序号，取负后升序）
        # → 别名兜底。多次 sort 会让后一次打破前一次的分组，recent 顺序全丢。
        total = len(items)
        items.sort(key=lambda c: (not c.get("starred"),
                                  -self.recent.get(c["id"], -999), c["alias"]))
        items = items[:MAX_COMMAND_RESULTS]
        self.limit_label.setText(
            "共 %d 条，显示前 %d 条" % (total, len(items)) if total > len(items) else "共 %d 条" % total)
        self.list.clear()
        for cmd in items:
            mark = "★ " if cmd.get("starred") else "  "
            row = "%s%s    %s    [%s]" % (
                mark, cmd["alias"], cmd["body"].replace("\n", " ⏎ ")[:70],
                " ".join(cmd["tags"]))
            item = QListWidgetItem(row)
            item.setData(Qt.UserRole, cmd)
            self.list.addItem(item)
        if self.list.count():
            self.list.setCurrentRow(0)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Down, Qt.Key_Up):
            row = self.list.currentRow()
            self.list.setCurrentRow(max(0, min(self.list.count() - 1,
                                               row + (1 if event.key() == Qt.Key_Down else -1))))
            return
        if event.key() == Qt.Key_Return:
            self._choose("fill" if event.modifiers() & Qt.ShiftModifier else "send")
            return
        super().keyPressEvent(event)

    def _choose(self, action):
        item = self.list.currentItem()
        if item is None:
            return
        self.result = item.data(Qt.UserRole)
        self.action = action
        self.accept()


class BatchDialog(QDialog):
    """批量扇出：只列只读命令（含生产专用），但按目标会话环境逐台收敛。

    只读性质由命令本身决定；env=["生产"] 的只读命令仍可选（生产确认闸门照常
    生效），但不适用于目标环境的会话会被禁用勾选，杜绝跨环境误扇出。
    """

    def __init__(self, parent, sessions, commands):
        super().__init__(parent)
        self.setWindowTitle("批量发送到多台会话")
        self.resize(480, 400)
        self.targets = []
        self.body = ""
        self.selected_command = None
        self.commands = list(commands or [])
        root = QVBoxLayout(self)
        root.addWidget(QLabel("勾选目标会话（仅已连接）"))
        self.checks = []
        for session in sessions:
            if session.state != "connected":
                continue
            cb = QCheckBox("%s  %s@%s · %s" % (
                session.host["name"], session.host["user"], session.host["host"],
                session.host.get("env", "未标注")))
            cb.setChecked(True)
            cb.setProperty("session_id", id(session))
            self.checks.append((session, cb))
            root.addWidget(cb)
        root.addWidget(QLabel("只读命令（含生产专用；仍受生产确认闸门约束）"))
        self.combo = QComboBox()
        self.combo.addItem("— 自定义命令 —", None)
        for cmd in commands:
            if not cmd.get("readonly"):
                continue
            envs = "/".join(cmd.get("envs") or []) or "全环境"
            self.combo.addItem("%s  ·  %s  ·  [%s]" % (
                cmd["alias"], cmd["body"][:40], envs), cmd)
        root.addWidget(self.combo)
        self.combo.currentIndexChanged.connect(self._sync_targets)
        self._sync_targets()
        self.custom = QPlainTextEdit()
        self.custom.setPlaceholderText("自定义命令（会走高危确认）")
        self.custom.setFixedHeight(70)
        root.addWidget(self.custom)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        send = QPushButton("发送到选中会话")
        send.setProperty("role", "primary")
        send.clicked.connect(self._accept)
        for btn in (cancel, send):
            btn.setCursor(Qt.PointingHandCursor)
            buttons.addWidget(btn)
        root.addLayout(buttons)

    def _sync_targets(self):
        """按所选命令的适用环境禁用不适用目标，并在 tooltip 里说明原因。"""
        cmd = self.combo.currentData()
        for session, cb in self.checks:
            env = session.host.get("env", "")
            ok = command_allowed(cmd, env) if cmd else True
            cb.setEnabled(bool(ok))
            cb.setToolTip("" if ok else "该命令不适用于环境「%s」，已禁用" % (env or "未标注"))

    def _accept(self):
        self.targets = [s for s, cb in self.checks if cb.isChecked() and cb.isEnabled()]
        cmd = self.combo.currentData()
        self.selected_command = cmd
        self.body = cmd["body"] if cmd else self.custom.toPlainText().strip()
        if not self.targets or not self.body:
            QMessageBox.warning(self, "批量发送", "请至少选择一台会话并输入命令。")
            return
        self.accept()


class NameDescDialog(QDialog):
    """通用「名称 + 描述」弹层，与 CommandMap/FileMap 的 NameDescDialog 一致。"""

    def __init__(self, parent, title, name="", desc="", name_label="名称 *",
                 read_only_name=False, note_placeholder="描述（tooltip 中展示，支持多行）"):
        super().__init__(parent)
        self.setModal(True)
        self.setWindowTitle(title)
        self.resize(440, 260)
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(8)
        self.name_edit = QLineEdit(name)
        self.name_edit.setPlaceholderText(name_label)
        self.name_edit.setReadOnly(read_only_name)
        root.addLayout(self._row(name_label.rstrip(" *"), self.name_edit))
        self.desc_edit = QPlainTextEdit(desc)
        self.desc_edit.setPlaceholderText(note_placeholder)
        self.desc_edit.setMinimumHeight(100)
        root.addLayout(self._row("描述", self.desc_edit))
        tip = QLabel("描述会显示在导航节点与卡片的 tooltip 中。")
        tip.setObjectName("muted")
        root.addWidget(tip)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        ok = QPushButton("保存")
        ok.setProperty("role", "primary")
        ok.clicked.connect(self.accept)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        for btn in (ok, cancel):
            btn.setCursor(Qt.PointingHandCursor)
            buttons.addWidget(btn)
        root.addLayout(buttons)

    @staticmethod
    def _row(title, control):
        row = QHBoxLayout()
        label = QLabel(title)
        label.setObjectName("field")
        label.setFixedWidth(48)
        label.setAlignment(Qt.AlignTop)
        row.addWidget(label)
        row.addWidget(control, 1)
        return row

    @property
    def value(self):
        return self.name_edit.text().strip(), self.desc_edit.toPlainText().strip()


class SmartDialog(QDialog):
    """智能视图条件编辑器：多行「字段 = 值」，拼成 smart_match 可解析的 expr。

    字段取自 config.smart_match 支持的键；布尔字段用 是/否 下拉，其余用文本框。
    多条件按 AND（&）连接，保存后写回 smarts[].expr。
    """

    # (expr 键, 显示名, 控件类型, 提示)  —— 与 smart_match 的关键字保持一致
    FIELDS = (
        ("tag", "标签", "text", "标签前缀，如 运维 或 运维/日志"),
        ("env", "环境", "text", "命令适用的环境，如 生产"),
        ("text", "关键字", "text", "别名/命令体/备注/标签中包含的文字"),
        ("alias", "别名", "text", "别名包含的文字"),
        ("body", "命令体", "text", "命令体包含的文字"),
        ("note", "备注", "text", "备注包含的文字"),
        ("starred", "已收藏", "bool", "是否为收藏命令"),
        ("readonly", "只读", "bool", "是否为只读命令"),
        ("risk", "高危", "bool", "命令体是否命中高危词表"),
    )

    def __init__(self, parent, title="新建智能视图", name="", expr="", note=""):
        super().__init__(parent)
        self.setModal(True)
        self.setWindowTitle(title)
        self.resize(520, 380)
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(8)

        form = QGridLayout()
        self.name_edit = QLineEdit(name)
        self.name_edit.setPlaceholderText("名称 *")
        self.note_edit = QPlainTextEdit(note)
        self.note_edit.setPlaceholderText("描述（tooltip 中展示，支持多行）")
        self.note_edit.setMaximumHeight(64)
        form.addWidget(QLabel("名称"), 0, 0)
        form.addWidget(self.name_edit, 0, 1)
        form.addWidget(QLabel("描述"), 1, 0)
        form.addWidget(self.note_edit, 1, 1)
        root.addLayout(form)

        hint = QLabel("满足以下全部条件的命令会进入此智能视图（AND 关系）")
        hint.setObjectName("muted")
        root.addWidget(hint)

        self.cond_layout = QVBoxLayout()
        root.addLayout(self.cond_layout)
        add_btn = QPushButton("＋ 添加条件")
        add_btn.setProperty("role", "pill")
        add_btn.setCursor(Qt.PointingHandCursor)
        add_btn.clicked.connect(lambda: self._add_row())
        root.addWidget(add_btn, 0, Qt.AlignLeft)

        # 解析已有 expr（a=b&c=d，值里的 & 以 \& 转义）回填
        rows = self._parse_expr(expr)
        for key, value in (rows or [("tag", "")]):
            self._add_row(key, value)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        ok = QPushButton("保存")
        ok.setProperty("role", "primary")
        ok.clicked.connect(self.accept)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        for btn in (ok, cancel):
            btn.setCursor(Qt.PointingHandCursor)
            buttons.addWidget(btn)
        root.addLayout(buttons)

    @classmethod
    def _parse_expr(cls, expr):
        rows = []
        if not isinstance(expr, str) or not expr.strip():
            return rows
        valid = {key for key, _kind, _t, _tip in cls.FIELDS}
        for clause in split_smart_clauses(expr):
            pair = parse_smart_clause(clause)
            if pair is None:
                continue
            key, value = pair
            if key in valid or key in ("tags",):
                rows.append(("tags" if key == "tags" else key, value))
        return rows

    def _add_row(self, key="tag", value=""):
        row = QHBoxLayout()
        combo = QComboBox()
        for expr_key, label, _kind, _tip in self.FIELDS:
            combo.addItem(label, expr_key)
        idx = combo.findData(key)
        if idx >= 0:
            combo.setCurrentIndex(idx)
        value_edit = QLineEdit(value)
        bool_combo = QComboBox()
        bool_combo.addItems(["是", "否"])
        bool_combo.setCurrentIndex(0 if str(value).lower() in ("yes", "true", "1") else 1)
        remove = QPushButton("移除")
        remove.setProperty("role", "link")
        remove.setCursor(Qt.PointingHandCursor)
        row.addWidget(combo, 1)
        row.addWidget(value_edit, 2)
        row.addWidget(bool_combo, 1)
        row.addWidget(remove)
        self.cond_layout.addLayout(row)

        def sync():
            kind = next((t for k, _l, t, _p in self.FIELDS if k == combo.currentData()), "text")
            is_bool = kind == "bool"
            value_edit.setVisible(not is_bool)
            bool_combo.setVisible(is_bool)

        combo.currentIndexChanged.connect(sync)
        remove.clicked.connect(lambda: self._remove_row(row))
        self._rows = getattr(self, "_rows", [])
        self._rows.append((row, combo, value_edit, bool_combo))
        sync()

    def _remove_row(self, row):
        for item in (self._rows or [])[:]:
            if item[0] is row:
                self._rows.remove(item)
                break
        while row.count():
            it = row.takeAt(0)
            w = it.widget()
            if w is not None:
                w.hide()
                w.deleteLater()

    @property
    def value(self):
        """返回 (name, expr, note)。"""
        name = self.name_edit.text().strip()
        clauses = []
        for row, combo, value_edit, bool_combo in (self._rows or []):
            key = combo.currentData()
            kind = next((t for k, _l, t, _p in self.FIELDS if k == key), "text")
            value = ("yes" if bool_combo.currentIndex() == 0 else "no") if kind == "bool" else value_edit.text().strip()
            if value:
                clauses.append("%s=%s" % (key, encode_smart_value(value)))
        return name, "&".join(clauses), self.note_edit.toPlainText().strip()


class HostEditDialog(QDialog):
    """主机增删改：name/user/host/port/identity/tags/env/note，字段逐项校验。"""

    def __init__(self, parent, host=None, all_tags=None, tag_notes=None):
        super().__init__(parent)
        self.setModal(True)
        self.all_tags = list(all_tags or [])
        self.tag_notes = tag_notes or {}
        self.new_tags = []
        self.is_new = host is None
        self.setWindowTitle("新建主机" if self.is_new else "编辑主机 · %s" % host["name"])
        self.resize(520, 560)
        h = dict(host) if host else {"id": "", "name": "", "user": "root", "host": "",
                                     "port": 22, "identityFile": "", "tags": [],
                                     "env": "未标注", "note": ""}
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(7)
        self.edits = {}
        for key, label in (("name", "名称 *"), ("user", "用户名 *"), ("host", "地址 *"),
                           ("port", "端口"), ("identityFile", "私钥文件")):
            edit = QLineEdit(str(h.get(key, "")))
            self.edits[key] = edit
            root.addLayout(self._row(label, edit))
        env_row = QHBoxLayout()
        env_row.addWidget(QLabel("环境"))
        self.env_combo = QComboBox()
        self.env_combo.addItems(ENV_CHOICES)
        self.env_combo.setCurrentText(h.get("env", "未标注"))
        env_row.addWidget(self.env_combo, 1)
        root.addLayout(env_row)
        self.tags_edit = QLineEdit(" / ".join(h.get("tags", [])))
        self.tags_edit.setPlaceholderText("标签，用 / 分隔层级，例如 运维/日志")
        root.addLayout(self._row("标签", self.tags_edit))
        if self.all_tags:
            tag_box = QGroupBox("标签库（双击追加；与命令编辑共用同一份）")
            tag_list = QListWidget()
            tag_list.setSelectionMode(QAbstractItemView.ExtendedSelection)
            for tag in self.all_tags:
                item = QListWidgetItem(tag)
                if self.tag_notes.get(tag):
                    item.setToolTip("描述：" + self.tag_notes[tag])
                tag_list.addItem(item)
            tag_list.itemDoubleClicked.connect(self._append_tag)
            tag_box_layout = QVBoxLayout(tag_box)
            tag_box_layout.addWidget(tag_list)
            new_tag_row = QHBoxLayout()
            new_tag_btn = QPushButton("＋ 新建标签…")
            new_tag_btn.setCursor(Qt.PointingHandCursor)
            new_tag_btn.setToolTip("新标签会登记到标签库，命令编辑对话框也能直接勾选")
            new_tag_btn.clicked.connect(self._new_tag)
            new_tag_row.addStretch(1)
            new_tag_row.addWidget(new_tag_btn)
            tag_box_layout.addLayout(new_tag_row)
            root.addWidget(tag_box)
        self.note_edit = QPlainTextEdit(h.get("note", ""))
        self.note_edit.setPlaceholderText("描述（tooltip 中展示）")
        self.note_edit.setMinimumHeight(80)
        root.addLayout(self._row("描述", self.note_edit))
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.delete_btn = QPushButton("删除…")
        self.delete_btn.setProperty("role", "danger")
        self.delete_btn.setVisible(not self.is_new)
        self.delete_btn.clicked.connect(self._on_delete)
        save = QPushButton("保存")
        save.setProperty("role", "primary")
        save.clicked.connect(self._on_save)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        for btn in (self.delete_btn, save, cancel):
            btn.setCursor(Qt.PointingHandCursor)
            buttons.addWidget(btn)
        root.addLayout(buttons)
        self.result = None
        self.action = None

    @staticmethod
    def _row(title, control):
        row = QHBoxLayout()
        label = QLabel(title)
        label.setObjectName("field")
        label.setFixedWidth(66)
        label.setAlignment(Qt.AlignTop)
        row.addWidget(label)
        row.addWidget(control, 1)
        return row

    def _append_tag(self, item):
        name = item.text() if hasattr(item, "text") else str(item)
        current = [t.strip() for t in self.tags_edit.text().split("/") if t.strip()]
        if name and name not in current:
            current.append(name)
            self.tags_edit.setText(" / ".join(current))

    def _new_tag(self):
        name, ok = QInputDialog.getText(self, "新建标签", "标签名称（可用 / 表示层级）：")
        name = str(name or "").strip()
        if not ok or not name:
            return
        self.new_tags.append(name)
        self._append_tag(name)

    def _collect(self):
        try:
            port = int(self.edits["port"].text().strip() or 22)
            if not 1 <= port <= 65535:
                raise ValueError
        except ValueError:
            QMessageBox.warning(self, "端口无效", "端口需为 1–65535 的整数。")
            return None
        return {
            "id": self.edits.get("id", "").text() if "id" in self.edits else "",
            "name": self.edits["name"].text().strip(),
            "user": self.edits["user"].text().strip() or "root",
            "host": self.edits["host"].text().strip() or "127.0.0.1",
            "port": port,
            "identityFile": self.edits["identityFile"].text().strip(),
            "env": self.env_combo.currentText(),
            "tags": [t.strip() for t in self.tags_edit.text().split("/") if t.strip()],
            "new_tags": list(self.new_tags),
            "note": self.note_edit.toPlainText().strip(),
        }

    def _on_save(self):
        data = self._collect()
        if data is None:
            return
        if not data["name"]:
            QMessageBox.warning(self, "缺少名称", "名称不能为空。")
            self.edits["name"].setFocus()
            return
        self.result = data
        self.action = "save"
        self.accept()

    def _on_delete(self):
        if QMessageBox.question(self, "删除主机", "确认删除该主机配置？\n不影响已建立的会话。",
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            self.action = "delete"
            self.accept()


class TagManagerDialog(QDialog):
    """标签统一管理：标签库与统计一屏可见，新建/重命名+描述/删除都在这里完成。"""

    def __init__(self, parent, stats, notes):
        super().__init__(parent)
        self.setModal(True)
        self.setWindowTitle("标签管理")
        self.resize(520, 460)
        self.stats = dict(stats or {})
        self.notes = dict(notes or {})
        self.action = None
        self.name = ""
        self.note = ""

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)
        tip = QLabel("标签库与命令编辑、主机编辑共用；新建后立即可在其他编辑框勾选。")
        tip.setObjectName("muted")
        tip.setWordWrap(True)
        root.addWidget(tip)
        self.list = QListWidget()
        self.list.itemDoubleClicked.connect(lambda: self._edit(False))
        for tag in sorted(set(self.stats) | set(self.notes)):
            count = self.stats.get(tag, {})
            total = int(count.get("hosts", 0)) + int(count.get("commands", 0))
            item = QListWidgetItem("%s     %d 处" % (tag, total))
            item.setData(Qt.UserRole, tag)
            note = self.notes.get(tag, "")
            item.setToolTip(("描述：" + note + "\n") if note else "")
            self.list.addItem(item)
        root.addWidget(self.list, 1)

        row = QHBoxLayout()
        for label, slot in (("＋ 新建", lambda: self._edit(True)),
                            ("编辑…", lambda: self._edit(False)),
                            ("删除…", self._delete),
                            ("关闭", self.reject)):
            btn = QPushButton(label)
            btn.setProperty("role", "danger" if label.startswith("删除") else "pill")
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(slot)
            row.addWidget(btn)
        root.addLayout(row)

    def _selected(self):
        item = self.list.currentItem()
        return item.data(Qt.UserRole) if item else None

    def _edit(self, is_new):
        old = self._selected()
        dlg = NameDescDialog(
            self, "新建标签" if is_new else ("编辑标签 — %s" % old),
            "" if is_new else (old or ""),
            "" if is_new else self.notes.get(old or "", ""),
            name_label="标签名称（可用 / 表示层级）",
            note_placeholder="说明这个标签的用途，例如：接口自动化回归用例",
        )
        if dlg.exec() != QDialog.Accepted:
            return
        name, note = dlg.value
        if not name:
            QMessageBox.warning(self, "标签", "标签名不能为空。")
            return
        self.name, self.note = name, note
        self.old_name = None if is_new else old
        self.action = "save"
        self.accept()

    def _delete(self):
        old = self._selected()
        if not old:
            QMessageBox.information(self, "标签", "请先选中一个标签。")
            return
        if QMessageBox.question(self, "删除标签",
                                "删除标签「%s」？只从主机/命令上摘除，不删除数据。" % old,
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        self.name, self.old_name = old, old
        self.action = "delete"
        self.accept()
