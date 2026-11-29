# -*- coding: utf-8 -*-
"""CommandMap 主窗口与启动入口。"""
import atexit
import base64
import json
import os
import shutil
import sys
import tempfile
import threading
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import (QByteArray, QEvent, QProcess, QProcessEnvironment, QRect,
                            QRegularExpression, QSize, Qt, QTimer, Signal)
from PySide6.QtGui import (QColor, QFont, QFontDatabase, QFontMetrics, QKeySequence,
                           QPainter, QPainterPath, QPen, QShortcut)
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QButtonGroup, QCheckBox, QComboBox, QDialog, QFrame,
    QGraphicsDropShadowEffect, QGridLayout, QGroupBox, QHBoxLayout, QInputDialog,
    QLabel, QLayout, QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox,
    QPlainTextEdit, QPushButton, QRadioButton, QScrollArea, QSpinBox, QSplitter,
    QStackedWidget, QStatusBar, QTextEdit, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from .common import *  # noqa: F403 - 常量/路径/日志集中管理
from .config import (default_commands, load_config, save_config, migrate_config,
                     unique_id, fmt_elapsed)
from .runner import (python_exe, prepare_script, OutputDecoder)
from .icons import nav_icon, make_app_icon, type_icon
from .widgets import (CommandCard, MidEntry, TagPill, RunRecord, TimeoutSpinBox,
                      CodeHighlighter, refresh_style, clear_layout, add_shadow,
                      system_font, _fmt)
from .dialogs import TagStatsDialog, CommandDialog, NameDescDialog
from .theme import QSS

class RunState:
    def __init__(self, cmd, record, parent):
        self.cmd = dict(cmd)                 # 快照：删除命令不影响已运行任务
        self.record = record
        self.script_path = None              # cmd/python 临时脚本；shell 为 None
        self.proc = QProcess(parent)
        self.done = False
        self.stop_reason = None              # interrupted / timeout
        self.total_bytes = 0
        self.truncated = False
        self.decoder = OutputDecoder()
        self.log_buffers = {False: "", True: ""}   # 日志也按行切分，收尾时补齐末行
        self.using_runner = False
        self.timeout_timer = None
        self.kill_timer = None
        self.elapsed_timer = None


# ---------------------------------------------------------------------------
def _unbuffered_env():
    """QProcess 环境副本 + PYTHONUNBUFFERED=1：子进程 stdout 不做块缓冲，print 一行实时一行。"""
    env = QProcessEnvironment.systemEnvironment()
    env.insert("PYTHONUNBUFFERED", "1")
    return env

class CommandPanel(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("CommandMap — 命令地图")
        self.resize(1060, 720)
        self.setMinimumSize(800, 540)

        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)
        self.warn_btn = QPushButton("配置告警")
        self.warn_btn.setObjectName("link")
        self.warn_btn.setToolTip("查看配置加载时的全部容错回退明细")
        self.warn_btn.clicked.connect(self._show_config_warnings)
        self.warn_btn.hide()
        self.status_bar.addPermanentWidget(self.warn_btn)

        migration_note = migrate_config()
        self.commands, warnings, settings, self.usage = load_config(CONFIG_PATH)
        self.settings = settings    # 整体回写用：skipTimeout / sets / smarts / nav / ui
        self.skip_timeout = settings["skipTimeout"]   # 全局跳过超时开关（侧栏可切换）
        # 三栏导航数据：收藏集树与智能文件夹来自配置，缺省时按标签/内置条件派生
        self.sets = settings.get("sets") if isinstance(settings.get("sets"), list) else []
        self.smarts = settings.get("smarts") if isinstance(settings.get("smarts"), list) else []
        # 界面布局存档（几何/最大化/三栏尺寸）与标签描述；旧配置缺省即空，不污染用户数据
        saved_ui = settings.get("ui")
        self.ui_layout = dict(saved_ui) if isinstance(saved_ui, dict) else {}
        saved_defs = settings.get("tag_defs")
        self.tag_defs = saved_defs if isinstance(saved_defs, dict) else {}
        saved_nav = settings.get("nav") if isinstance(settings.get("nav"), dict) else {}
        self.nav = dict(saved_nav)
        self.nav_filter = {"kind": "all", "key": None, "path": "freq"}
        self.search_field = "all"
        self.local_search = False
        self.all_cards = []         # 当前列表里的全部卡片（含虚拟分组，可能重复引用同一命令）
        self.active_by_id = {}      # cmd_id -> set(RunState)，同一命令允许多实例（允许模式）
        self.records = []           # 最新在前
        self.record_seq = 0
        self.last_result = {}
        self.selected_id = None
        # 恢复上次导航状态：展开过的树节点、当前节点、当前显示的命令
        had_saved_nav = isinstance(self.nav.get("filter"), dict)
        saved_filter = self.nav.get("filter")
        if isinstance(saved_filter, dict) and saved_filter.get("kind") in NAV_KINDS:
            self.nav_filter = {"kind": saved_filter["kind"],
                               "key": saved_filter.get("key"),
                               "path": saved_filter.get("path", "")}
        # 旧配置把分区标题存成 kind=all/key=None；按 path 补回分区 id，
        # 否则重启后中栏又会退回全库（与左侧显示的分区计数不符）。
        if (self.nav_filter.get("kind") in (None, "all")
                and not self.nav_filter.get("key")
                and self.nav_filter.get("path") in
                ("freq", "recent", "sets", "smart", "link", "tags")):
            self.nav_filter["key"] = self.nav_filter["path"]
        saved_selected = self.nav.get("selected_id")
        if isinstance(saved_selected, str) and self._find_command(saved_selected) is not None:
            self.selected_id = saved_selected
        self.active_tag = None
        self.search_text = ""
        self.item_ids = {}
        self.tag_expanded = False   # 标签区展开/收起（仅影响显示高度，不改变筛选）
        self._tag_entries = []      # 标签 pill 的纯数据，供宽度变化时重排

        self._build_ui()
        self._restore_window_layout()
        self._refresh_all()
        # 首次启动（无导航存档）自动展示第一条命令，右栏始终是一份完整视图；
        # 用户主动切到「总览」后重启仍尊重存档，显示统计页。
        if not had_saved_nav and self.selected_id is None and self.commands:
            self.select_command(self.commands[0]["id"])
        QTimer.singleShot(0, self._focus_search)   # 启动即聚焦搜索框
        self._config_warnings = list(warnings)
        if warnings:
            self.warn_btn.setText("配置告警 %d" % len(warnings))
            self.warn_btn.show()
            preview = "；".join(warnings[:2]) + ("…" if len(warnings) > 2 else "")
            self._status("配置容错加载：%d 处回退（%s），点右下角查看全部" % (len(warnings), preview), 15000)
        if migration_note:
            self._status(migration_note, 15000)   # 迁移提示优先级更高，覆盖容错提示

    def _show_config_warnings(self):
        warns = getattr(self, "_config_warnings", [])
        if not warns:
            return
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Information)
        box.setWindowTitle("配置加载告警")
        box.setText("配置加载时有 %d 处回退，已按默认值继续运行：" % len(warns))
        box.setDetailedText("\n".join("%d. %s" % (i, w) for i, w in enumerate(warns, 1)))
        box.exec()

    def _status(self, text, ms=4000):
        self.status_bar.showMessage(text, ms)

    # ---------------- 执行日志 ----------------
    @staticmethod
    def _log_alias(state):
        return state.cmd["alias"].replace("\r", " ").replace("\n", " ")

    def _log_start(self, state):
        head = "━━━ %s · %s · %s · 启动 ━━━\n" % (
            state.record.started_at.strftime("%Y-%m-%d %H:%M:%S"),
            self._log_alias(state), state.cmd["type"],
        )
        _log_write(head)

    def _log_line(self, state, line, is_error=False):
        # 单文件无颜色，stderr 用文字标记；时间戳与界面同风格。
        _log_write("[%s] %s%s\n" % (
            datetime.now().strftime("%H:%M:%S"),
            "[err]  " if is_error else "", line.rstrip("\r"),
        ))

    def _log_output(self, state, text, is_error):
        buf = state.log_buffers[is_error] + text
        parts = buf.split("\n")
        state.log_buffers[is_error] = parts.pop()
        for line in parts:
            self._log_line(state, line, is_error)

    def _flush_log_lines(self, state):
        for is_error in (False, True):
            rest = state.log_buffers[is_error]
            if rest:
                self._log_line(state, rest, is_error)
                state.log_buffers[is_error] = ""

    def _log_note(self, state, text):
        self._log_line(state, text)

    def _log_finish(self, state, text, key, elapsed):
        label = "退出码 0" if key == "success" else text
        tail = "━━━ %s · 结束 · %s · 耗时 %s ━━━\n" % (
            datetime.now().strftime("%Y-%m-%d %H:%M:%S"), label, fmt_elapsed(elapsed),
        )
        _log_write(tail, flush=True)
        rotate_log_if_needed()   # 不打断输出流：flush 后才静默轮转

    def _open_log(self):
        error = open_log_file()
        self._status(error or ("已打开日志：%s" % LOG_PATH))

    def _show_stats(self):
        """右栏统计入口：命令总览与最近运行记录；点中栏任一命令即回到完整视图。"""
        self.selected_id = None
        self._refresh_detail()
        self._refresh_records_view()
        self._save_nav()

    # ---------------- 界面布局持久化：窗口几何 / 最大化 / 三栏尺寸 ----------------
    @staticmethod
    def _decode_qba(text):
        """配置里存 base64 文本 → QByteArray；空串/损坏按空处理，绝不影响启动。"""
        try:
            return QByteArray.fromBase64(str(text or "").encode("ascii"))
        except Exception:
            return QByteArray()

    def _restore_window_layout(self):
        """构造末尾调用：恢复上次窗口尺寸与最大化态（geometry 含 Qt 的窗口状态）。"""
        geometry = self.ui_layout.get("geometry")
        if isinstance(geometry, str) and geometry:
            ba = self._decode_qba(geometry)
            if not ba.isEmpty():
                self.restoreGeometry(ba)
        sizes = self.ui_layout.get("splitter")
        if (isinstance(sizes, list) and len(sizes) == 3
                and all(isinstance(v, (int, float)) and not isinstance(v, bool)
                        and v > 0 for v in sizes)):
            # 隐藏窗口下 setSizes 会把像素缩放到默认 642 总宽，再由各栏最小宽度
            # 二次挤偏；这里只按存档绝对尺寸设一次，真正的比例在 showEvent 落地。
            self.splitter.setSizes([int(v) for v in sizes])
        # 比例优先：换屏幕/缩放或最小化关闭后，绝对像素会被 Qt 截断，
        # 按比例重建三栏才能保持用户熟悉的相对宽度。
        # 隐藏窗口下 splitter 只有默认尺寸，setSizes 会被各栏最小宽度挤偏；
        # 比例恢复统一挂起，等 showEvent 拿到最终几何后再应用。
        self._pending_ratio = self.ui_layout.get("splitterRatio")
        # 最小化状态不主动恢复（否则启动后窗口不可见），仅按正常几何显示。
        if self.ui_layout.get("maximized") is True:
            self.showMaximized()

    def showEvent(self, event):
        super().showEvent(event)
        # showNormal/showMaximized 之后 splitter 才有真实可用宽度；此时按存档
        # 比例重建三栏，避免隐藏窗口期的错误分配被固定下来。
        self._apply_pending_ratio()

    def _pending_ratio_valid(self):
        r = getattr(self, "_pending_ratio", None)
        return (isinstance(r, list) and len(r) == 3
                and all(isinstance(v, (int, float)) and not isinstance(v, bool)
                        and v > 0 for v in r))

    def _apply_pending_ratio(self):
        """窗口首次 show 后按最终可用宽度重算三栏比例。"""
        if not self._pending_ratio_valid():
            return
        archived = self.ui_layout.get("splitter")
        total = (sum(archived) if isinstance(archived, list) and len(archived) == 3
                 else sum(self.splitter.sizes()))
        self.splitter.setSizes([max(1, int(round(v * total))) for v in self._pending_ratio])
        self._pending_ratio = None

    def _store_layout(self):
        """把当前窗口/三栏状态写入 settings['ui']，随任意一次配置落盘。"""
        if not hasattr(self, "splitter"):
            return
        sizes = [int(v) for v in self.splitter.sizes()]
        self.ui_layout["splitter"] = sizes
        total = sum(sizes)
        self.ui_layout["splitterRatio"] = [round(v / total, 4) for v in sizes] if total else []
        self.ui_layout["geometry"] = bytes(self.saveGeometry().toBase64()).decode("ascii")
        self.ui_layout["maximized"] = bool(self.isMaximized())
        self.ui_layout["minimized"] = bool(self.isMinimized())
        self.settings["ui"] = self.ui_layout

    def closeEvent(self, event):
        """正常退出时保存布局，避免只改窗口/拖拽分隔条造成的状态丢失。"""
        self._store_layout()
        self._persist()
        super().closeEvent(event)

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # 保留系统标题栏，不再画任何假窗控圆点或 mockup 文案，避免双层标题栏
        splitter = QSplitter(Qt.Horizontal)
        splitter.setObjectName("mainSplitter")
        splitter.setChildrenCollapsible(False)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 0)
        splitter.setStretchFactor(2, 1)
        splitter.splitterMoved.connect(self._on_splitter_moved)
        self.splitter = splitter
        outer.addWidget(splitter, 1)

        # ---- 左栏：搜索 + 搜索范围 + 分区树 ----
        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        side_layout = QVBoxLayout(sidebar)
        side_layout.setContentsMargins(10, 10, 8, 10)
        side_layout.setSpacing(6)

        self.search = QLineEdit()
        self.search.setObjectName("search")
        self.search.setPlaceholderText("搜索命令…  Ctrl+F / Esc")
        self.search.setToolTip(
            "可搜名称 / 描述 / 标签 / 收藏集 / 命令内容 / 类型；空格分隔多个关键词需全部命中\n"
            "Ctrl+F 聚焦，Esc 清空")
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(60)     # 数万条时避免每次键入都全量刷新
        self._search_timer.timeout.connect(self._on_search)
        self.search.textChanged.connect(self._on_search_changed)
        self.find_shortcut = QShortcut(QKeySequence("Ctrl+F"), self)
        self.find_shortcut.activated.connect(self._focus_search)
        self.clear_shortcut = QShortcut(QKeySequence("Esc"), self)
        self.clear_shortcut.activated.connect(self._clear_search)
        side_layout.addWidget(self.search)

        scope_head = QHBoxLayout()
        scope_caption = QLabel("搜索范围")
        scope_caption.setObjectName("sh3")
        scope_head.addWidget(scope_caption)
        scope_head.addStretch(1)
        side_layout.addLayout(scope_head)
        self.tag_scroll = QScrollArea()
        self.tag_scroll.setObjectName("tagScroll")
        self.tag_scroll.setFrameShape(QFrame.NoFrame)
        self.tag_scroll.setWidgetResizable(True)
        self.tag_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.tag_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        tag_host = QWidget()
        self.tag_host = tag_host
        self.tag_layout = QGridLayout(tag_host)
        self.tag_layout.setContentsMargins(0, 0, 0, 0)
        self.tag_layout.setHorizontalSpacing(4)
        self.tag_layout.setVerticalSpacing(4)
        self.tag_scroll.setWidget(tag_host)
        side_layout.addWidget(self.tag_scroll)

        self.local_cb = QCheckBox("仅在当前集合内搜索")
        self.local_cb.setToolTip("默认全局搜索；勾选后搜索叠加左侧树的当前筛选")
        self.local_cb.toggled.connect(self._on_local_search)
        side_layout.addWidget(self.local_cb)

        nav_hint = QLabel("点节点筛选 · 三角形展开/折叠 · 中栏双击运行")
        nav_hint.setObjectName("muted")
        nav_hint.setWordWrap(True)
        side_layout.addWidget(nav_hint)

        self.nav_tree = QTreeWidget()
        self.nav_tree.setObjectName("navTree")
        self.nav_tree.setHeaderHidden(True)
        self.nav_tree.setIndentation(30)         # 原生 chevron + 层级缩进，同 filemap 树
        self.nav_tree.setIconSize(QSize(16, 16))
        self.nav_tree.setMouseTracking(True)
        self.nav_tree.setSelectionMode(QAbstractItemView.SingleSelection)
        self.nav_tree.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.nav_tree.currentItemChanged.connect(self._on_nav_changed)
        self.nav_tree.itemExpanded.connect(self._on_nav_expanded)
        self.nav_tree.itemCollapsed.connect(self._on_nav_collapsed)
        self.nav_tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.nav_tree.customContextMenuRequested.connect(self._on_nav_menu)
        side_layout.addWidget(self.nav_tree, 1)

        self.skip_timeout_cb = QCheckBox("全局跳过超时")
        self.skip_timeout_cb.setChecked(self.skip_timeout)
        self.skip_timeout_cb.setToolTip(
            "勾选后所有命令忽略各自的超时设置，不限时运行；\n"
            "对正在运行的命令立即生效，超时定时器会被停掉")
        self.skip_timeout_cb.toggled.connect(self._on_skip_timeout)
        side_layout.addWidget(self.skip_timeout_cb)

        # 全局操作区：总览统计作用于全部命令，不属于某条命令的运行区，
        # 因此与「新建命令」并列放在左栏底部，避免误读为当前命令的统计。
        side_actions = QVBoxLayout()
        side_actions.setSpacing(6)
        self.stats_btn = QPushButton("📊 总览统计")
        self.stats_btn.setProperty("role", "ghost")
        self.stats_btn.setCursor(Qt.PointingHandCursor)
        self.stats_btn.setToolTip(
            "全库统计：命令总数 / 运行中 / 近期成功 / 标签数 / 最近运行记录\n"
            "与当前选中命令无关；点中栏任一命令可回到详情")
        self.stats_btn.clicked.connect(self._show_stats)
        side_actions.addWidget(self.stats_btn, 1)
        new_btn = QPushButton("＋ 新建命令")
        new_btn.setProperty("role", "ghost")
        new_btn.setCursor(Qt.PointingHandCursor)
        new_btn.clicked.connect(lambda: self.open_edit_dialog(None))
        side_actions.addWidget(new_btn, 1)
        side_layout.addLayout(side_actions)
        splitter.addWidget(sidebar)

        # ---- 中栏：当前集合下的全部条目（仅名字 + 关键信息）----
        midcol = QFrame()
        midcol.setObjectName("midcol")
        mid_layout = QVBoxLayout(midcol)
        mid_layout.setContentsMargins(0, 0, 0, 0)
        mid_layout.setSpacing(0)
        mid_head = QWidget()
        mid_head.setObjectName("miniFrame")
        mh = QVBoxLayout(mid_head)
        mh.setContentsMargins(12, 10, 12, 9)
        mh.setSpacing(3)
        self.mid_title = QLabel("📋 全部命令")
        self.mid_title.setObjectName("midTitle")
        self.mid_count = QLabel("—")
        self.mid_count.setProperty("role", "tag")
        title_row = QHBoxLayout()
        title_row.addWidget(self.mid_title)
        title_row.addStretch(1)
        title_row.addWidget(self.mid_count)
        mh.addLayout(title_row)
        self.mid_sub = QLabel("选中集合下的条目")
        self.mid_sub.setObjectName("midSub")
        mh.addWidget(self.mid_sub)
        mid_layout.addWidget(mid_head)
        self.cmd_list = QListWidget()
        self.cmd_list.setObjectName("midList")
        self.cmd_list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.cmd_list.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.cmd_list.itemPressed.connect(self._on_item_pressed)
        mid_layout.addWidget(self.cmd_list, 1)
        splitter.addWidget(midcol)

        # ---- 右栏：统计页 ----
        self.stats_page = QWidget()
        stats_layout = QVBoxLayout(self.stats_page)
        stats_layout.setContentsMargins(12, 12, 12, 12)
        stats_layout.setSpacing(8)
        empty_tip = QLabel("全库总览（统计所有命令，与选中项无关）\n"
                           "← 点中栏任一命令查看详情与运行；Ctrl+F 聚焦、Esc 清空")
        empty_tip.setObjectName("muted")
        empty_tip.setWordWrap(True)
        stats_layout.addWidget(empty_tip)
        stats_card = QFrame()
        stats_card.setObjectName("card")
        stat_grid = QGridLayout(stats_card)
        stat_grid.setContentsMargins(14, 11, 14, 11)
        self.stat_labels = {}
        stat_tips = {
            "count": "全部命令条数（不受当前筛选影响）",
            "running": "当前正在运行的命令数（全库）",
            "success": "最近 30 条运行记录中成功的次数（全库，非历史累计）",
            "tags": "全部命令用到的标签种类数（全库）",
        }
        for idx, (key, label) in enumerate((("count", "命令数"), ("running", "运行中"),
                                            ("success", "近期成功"), ("tags", "标签数"))):
            num = QLabel("0")
            num.setObjectName("statNum")
            cap = QLabel(label)
            cap.setObjectName("muted")
            cap.setToolTip(stat_tips[key])
            stat_grid.addWidget(num, 0, idx)
            stat_grid.addWidget(cap, 1, idx)
            self.stat_labels[key] = num
        stats_layout.addWidget(stats_card)
        stats_cap = QLabel("最近运行")
        stats_cap.setObjectName("cap")
        stats_layout.addWidget(stats_cap)
        self.global_log_hint = self._make_log_hint_label()
        stats_layout.addWidget(self.global_log_hint)
        self.global_records_host = QWidget()
        self.global_records_layout = QVBoxLayout(self.global_records_host)
        self.global_records_layout.setContentsMargins(0, 0, 0, 0)
        self.global_records_layout.setSpacing(8)
        self.global_records_layout.addStretch(1)
        stats_layout.addWidget(self.global_records_host, 1)
        add_shadow(stats_card)

        self.stats_scroll = QScrollArea()
        self.stats_scroll.setWidgetResizable(True)
        self.stats_scroll.setWidget(self.stats_page)

        # ---- 右栏：详情页 ----
        self.detail_page = QWidget()
        detail_layout = QVBoxLayout(self.detail_page)
        detail_layout.setContentsMargins(12, 12, 12, 12)
        detail_layout.setSpacing(8)

        self.detail_card = QFrame()
        self.detail_card.setObjectName("card")
        add_shadow(self.detail_card)
        dc = QVBoxLayout(self.detail_card)
        dc.setContentsMargins(12, 10, 12, 6)
        dc.setSpacing(6)
        header = QHBoxLayout()
        header.setSpacing(8)
        self.detail_alias = QLabel("")
        self.detail_alias.setObjectName("alias")
        self.detail_badges = QHBoxLayout()
        self.detail_badges.setSpacing(6)
        header.addWidget(self.detail_alias)
        header.addLayout(self.detail_badges)
        header.addStretch(1)
        self.run_btn = QPushButton("▶ 运行")
        self.run_btn.setProperty("role", "primary")
        self.run_btn.setCursor(Qt.PointingHandCursor)
        self.run_btn.clicked.connect(self._on_primary)
        self.blocked_btn = QPushButton("▶ 运行")
        self.blocked_btn.setProperty("role", "ghost")
        self.blocked_btn.setEnabled(False)
        self.blocked_btn.setToolTip("互斥：已有运行中的实例")
        self.blocked_btn.setVisible(False)
        self.edit_btn = QPushButton("✎ 编辑")
        self.edit_btn.setCursor(Qt.PointingHandCursor)
        self.edit_btn.clicked.connect(lambda: self.open_edit_dialog(self.selected_id))
        header.addWidget(self.run_btn)
        header.addWidget(self.blocked_btn)
        header.addWidget(self.edit_btn)
        dc.addLayout(header)
        self.detail_meta = QLabel("")
        self.detail_meta.setObjectName("muted")
        dc.addWidget(self.detail_meta)
        # 搜索命中字段提示：只读，不改动原有任何执行控件
        self.hit_label = QLabel("")
        self.hit_label.setObjectName("muted")
        self.hit_label.setWordWrap(True)
        self.hit_label.setVisible(False)
        dc.addWidget(self.hit_label)
        self.note_label = QLabel("")
        self.note_label.setObjectName("note")
        self.note_label.setWordWrap(True)
        self.note_label.setVisible(False)
        dc.addWidget(self.note_label)
        self.code_view = QPlainTextEdit()
        self.code_view.setObjectName("code")
        self.code_view.setReadOnly(True)
        self.code_view.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        self._code_hl = CodeHighlighter("shell", self.code_view.document())
        dc.addWidget(self.code_view)

        # 元信息表：与 demo 对齐（类型/标签/所属集合/智能文件夹/运行次数/最近运行/并行策略）
        meta_cap = QLabel("元信息")
        meta_cap.setObjectName("cap")
        dc.addWidget(meta_cap)
        self.meta_grid = QGridLayout()
        self.meta_grid.setContentsMargins(0, 0, 0, 0)
        self.meta_grid.setHorizontalSpacing(12)
        self.meta_grid.setVerticalSpacing(4)
        self.meta_grid.setColumnStretch(1, 1)
        dc.addLayout(self.meta_grid)
        detail_layout.addWidget(self.detail_card)

        records_cap = QLabel("执行记录")
        records_cap.setObjectName("cap")
        detail_layout.addWidget(records_cap)
        self.detail_log_hint = self._make_log_hint_label()
        detail_layout.addWidget(self.detail_log_hint)
        self.detail_records_host = QWidget()
        self.detail_records_layout = QVBoxLayout(self.detail_records_host)
        self.detail_records_layout.setContentsMargins(0, 0, 0, 0)
        self.detail_records_layout.setSpacing(8)
        self.detail_records_layout.addStretch(1)
        detail_layout.addWidget(self.detail_records_host, 1)

        self.detail_scroll = QScrollArea()
        self.detail_scroll.setWidgetResizable(True)
        self.detail_scroll.setWidget(self.detail_page)

        self.stack = QStackedWidget()
        self.stack.addWidget(self.stats_scroll)
        self.stack.addWidget(self.detail_scroll)
        splitter.addWidget(self.stack)
        splitter.setSizes([250, 300, 560])

    def _on_splitter_moved(self):
        """拖拽分隔条只更新内存存档，落盘交给 closeEvent/其他配置写入。"""
        if hasattr(self, "splitter"):
            self.ui_layout["splitter"] = [int(v) for v in self.splitter.sizes()]
            self.settings["ui"] = self.ui_layout

    # ---------------- 界面刷新 ----------------
    def _find_command(self, cid):
        for cmd in self.commands:
            if cmd["id"] == cid:
                return cmd
        return None

    @staticmethod
    def _tag_chain(name):
        """层级标签拆成「父/子」链；新建未使用的标签也要能出现在树上。"""
        parts = [p.strip() for p in str(name or "").split("/") if p.strip()]
        return ["/".join(parts[:i]) for i in range(1, len(parts) + 1)]

    def _all_tags(self):
        """标签名字池 = 已定义（含未使用）+ 命令实际用到 + 已用标签的父层级。"""
        tags = set()
        for name in self.tag_defs:
            tags.update(self._tag_chain(name))
        for cmd in self.commands:
            for tag in cmd.get("tags", ()):
                tags.update(self._tag_chain(tag))
        return {tag for tag in tags if tag}

    def _tag_stats(self):
        """标签 → 命令数，按数量降序（同数按名称），供编辑弹层纯展示。"""
        counts = {tag: 0 for tag in self._all_tags()}
        for cmd in self.commands:
            for tag in cmd.get("tags", ()):
                for name in self._tag_chain(tag):
                    counts[name] = counts.get(name, 0) + 1
        return sorted(counts.items(), key=lambda item: (-item[1], item[0]))

    def _show_tag_stats(self):
        TagStatsDialog(self, self._tag_stats()).exec()

    def _bump_usage(self, cid):
        """正常结束时累计次数并刷新时间戳；与 HISTORY_LIMIT 内存窗口互不混用。"""
        old = self.usage.get(cid)
        count = old.get("count", 0) + 1 if isinstance(old, dict) else 1
        self.usage[cid] = {"count": count, "last_ts": datetime.now().timestamp()}

    def is_running(self, cid):
        return bool(self.active_by_id.get(cid))

    def _running_count(self):
        return sum(len(states) for states in self.active_by_id.values())

    def _focus_search(self):
        self.search.setFocus()
        self.search.selectAll()

    def _clear_search(self):
        if self.search.text():
            self.search.clear()          # textChanged 会触发列表与标签行还原
        self.cmd_list.setFocus()

    @staticmethod
    def _search_keywords(text=""):
        return [word.lower() for word in text.split() if word]

    def _search_words(self):
        return self._search_keywords(self.search_text)

    def _search_values(self, cmd):
        """搜索覆盖的六个字段：名称 / 描述 / 标签 / 收藏集名 / 命令内容 / 类型。"""
        return {
            "alias": cmd.get("alias", ""),
            "note": cmd.get("note", ""),
            "tags": " ".join(cmd.get("tags", ())),
            "set": " ".join(self._groups_of(cmd.get("id"))),
            "body": cmd.get("body", ""),
            "type": cmd.get("type", ""),
        }

    def _hit_fields(self, cmd, words=None):
        """返回命中的字段中文名，供中栏小签与右栏提示标注。"""
        if words is None:
            words = self._search_words()
        if not words:
            return []
        vals = self._search_values(cmd)
        hits = []
        for key, name in SEARCH_FIELDS:
            if key == "all" or (self.search_field != "all" and key != self.search_field):
                continue
            text = str(vals.get(key, "")).lower()
            if any(word in text for word in words):
                hits.append(name)
        return hits

    def _matches_search(self, cmd, words):
        """多关键词 AND；按当前字段限定匹配，不区分大小写。"""
        if not words:
            return True
        vals = self._search_values(cmd)
        if self.search_field != "all":
            vals = {self.search_field: vals.get(self.search_field, "")}
        haystack = " ".join(str(value) for value in vals.values()).lower()
        return all(word in haystack for word in words)

    # ---------------- 树导航数据：收藏集 / 智能文件夹 / 链接 ----------------
    @staticmethod
    def _default_smarts():
        """配置未定义智能文件夹时的内置条件，只读派生，不写回用户配置。"""
        return [
            {"name": "互斥命令", "field": "parallel", "op": "eq", "value": "互斥"},
            {"name": "shell 命令", "field": "type", "op": "eq", "value": "shell"},
            {"name": "高频命令", "field": "count", "op": "gte", "value": 5},
        ]

    def _all_smarts(self):
        rules = [s for s in self.smarts if isinstance(s, dict) and s.get("name")]
        return rules or self._default_smarts()

    def _smart_match(self, cmd, rule):
        field, op, want = rule.get("field"), rule.get("op"), rule.get("value")
        if field == "count":
            got = (self.usage.get(cmd["id"]) or {}).get("count", 0)
        elif field == "parallel":
            got = cmd.get("parallel", "")
        elif field == "type":
            got = cmd.get("type", "")
        elif field == "tag":
            return str(want) in cmd.get("tags", ()) if op == "has" else False
        else:
            return False
        if op == "eq":
            return str(got) == str(want)
        if op == "gte":
            try:
                return float(got) >= float(want)
            except (TypeError, ValueError):
                return False
        return False

    def _smart_by_name(self, name):
        for rule in self._all_smarts():
            if rule.get("name") == name:
                return rule
        return None

    def _sets_fingerprint(self):
        """命令数量/标签数量的轻量指纹：外部原地改数据也能让缓存自动失效。"""
        return (id(self.commands), len(self.commands),
                sum(len(c.get("tags", ())) for c in self.commands
                    if isinstance(c, dict)))

    def _all_sets(self):
        """配置里有 sets 就用它；否则按多成员标签派生一层，零侵入用户配置。

        旧实现对每个标签都全表 sum() 一遍，3000 条命令时一次搜索会退化到
        O(命令数²)（实测 40+ 秒）。这里改成单遍分组 + 缓存，命令变更后失效。
        """
        if self.sets:
            return self.sets
        fp = self._sets_fingerprint()
        cached = getattr(self, "_derived_sets_cache", None)
        if cached is not None and cached[0] == fp:
            return cached[1]
        members = {}
        for cmd in self.commands:
            for tag in set(cmd.get("tags", ())):
                members.setdefault(tag, []).append(cmd["id"])
        derived = [{"name": tag, "ids": ids, "children": []}
                   for tag, ids in sorted(members.items()) if len(ids) >= 2]
        self._derived_sets_cache = (fp, derived)
        return derived

    def _set_member_ids(self, name, seen=None):
        """收藏集成员 = 显式 ids + 所有子集合成员（递归，带环保护）。

        子集合只在父节点的 children 里，_all_sets() 仅返回顶层，必须走
        _nav_member_node 的递归查找，否则点父集合时子集合成员会被漏掉。
        """
        seen = seen if seen is not None else set()
        if name in seen:
            return []
        seen.add(name)
        node = self._nav_member_node(name)
        if node is None:
            return []
        ids = []
        for cid in (node.get("ids") or []):
            if cid not in ids:
                ids.append(cid)
        for child in (node.get("children") or []):
            if isinstance(child, dict) and child.get("name"):
                for cid in self._set_member_ids(child["name"], seen):
                    if cid not in ids:
                        ids.append(cid)
        return ids

    @staticmethod
    def _is_link_command(cmd):
        """链接入口：命令体是 URL / 本地路径的命令，不新增执行类型。"""
        body = cmd.get("body", "").strip().lower()
        return (body.startswith("http://") or body.startswith("https://")
                or body.startswith("file://") or body.startswith("www.")
                or (len(body) > 2 and body[1:3] == ":\\")
                or body.startswith("\\\\"))

    def _group_map(self):
        """命令 id → 所属收藏集名集合；一次建索引，搜索时按 id O(1) 查。

        逐条命令遍历所有集合做成员判断会在 3000 条时产生 36000 次列表重建，
        单次搜索 7+ 秒；这里把成员关系反转一次后缓存。
        """
        fp = self._sets_fingerprint()
        cached = getattr(self, "_group_map_cache", None)
        if cached is not None and cached[0] == fp:
            return cached[1]
        result = {}

        def walk(nodes, seen):
            for node in nodes:
                if not isinstance(node, dict):
                    continue
                name = node.get("name")
                if not name or name in seen:
                    continue
                for cid in self._set_member_ids(name):
                    result.setdefault(cid, set()).add(name)
                children = node.get("children")
                if isinstance(children, list) and children:
                    walk(children, seen | {name})

        walk(self._all_sets(), set())
        self._group_map_cache = (fp, result)
        return result

    def _groups_of(self, cid):
        return sorted(self._group_map().get(cid, ()))

    def _smarts_of(self, cmd):
        return [r["name"] for r in self._all_smarts()
                if isinstance(r, dict) and self._smart_match(cmd, r)]

    def _nav_scope_ids(self):
        """当前树范围允许的命令 id 集合；None 表示不限制（全部）。

        分区标题此前一律写成 kind="all"，导致「常用/最近/空收藏集/链接入口」
        等分区被当成全部命令放行。这里按分区 path 计算真实成员，单遍构建后
        供中栏和计数共用；空集合自然得到空集合，而不是回退到全库。
        """
        kind, key = self.nav_filter.get("kind"), self.nav_filter.get("key")
        if kind == "cmd":
            return {key} if key else set()
        if kind == "tag":
            return {c["id"] for c in self.commands if key in c.get("tags", ())}
        if kind == "set":
            return set(self._set_member_ids(key)) if key else set()
        if kind == "smart":
            rule = self._smart_by_name(key)
            if rule is None:
                return set()
            return {c["id"] for c in self.commands if self._smart_match(c, rule)}
        if kind not in (None, "stats", "all"):
            return None
        if not key:
            return None
        if key == "freq":
            return set(self._frequent_ids())
        if key == "recent":
            return set(self._recent_ids())
        if key == "sets":
            return {cid for node in self._all_sets()
                    if isinstance(node, dict)
                    for cid in self._set_member_ids(node.get("name", ""))}
        if key == "smart":
            rules = self._all_smarts()
            return {c["id"] for c in self.commands
                    if any(self._smart_match(c, rule) for rule in rules)}
        if key == "link":
            return {c["id"] for c in self.commands if self._is_link_command(c)}
        if key == "tags":
            return {c["id"] for c in self.commands if c.get("tags")}
        return None

    def _nav_matches(self, cmd, allowed=None):
        if allowed is None:
            allowed = self._nav_scope_ids()
        return True if allowed is None else cmd["id"] in allowed

    def _filtered_commands(self, words=None):
        if words is None:
            words = self._search_words()
        # 范围只算一次：3000 条命令时不要在每条命令上重算常用/集合成员。
        allowed = self._nav_scope_ids()
        scoped = (self.commands if allowed is None else
                  [c for c in self.commands if c["id"] in allowed])
        if not words:
            return scoped
        # 搜索与树筛选叠加：默认全局搜，勾选"仅在当前集合内搜索"后限定在树筛选内。
        pool = scoped if self.local_search else self.commands
        return [c for c in pool if self._matches_search(c, words)]

    def _on_search_changed(self, text):
        """大配置才防抖；小配置保持逐字即时刷新。"""
        if len(self.commands) > 1000:
            self._search_timer.start()
        else:
            self._on_search(text)

    def _on_search(self, text=None):
        if text is None:
            text = self.search.text()
        self.search_text = text
        words = self._search_words()
        self._refresh_tag_pills(words)
        self._refresh_left(words)
        self._refresh_detail()   # 同步右栏"搜索命中字段"提示

    def _on_item_pressed(self, item):
        cid = self.item_ids.get(id(item))
        if cid:
            self.select_command(cid)

    def _on_mid_double_clicked(self, cid):
        """中栏双击才执行，避免误触运行破坏性命令。"""
        self.select_command(cid)
        self.run_command(cid)

    def _on_local_search(self, checked):
        self.local_search = bool(checked)
        self._on_search()

    def _refresh_all(self):
        self._derived_sets_cache = None
        self._group_map_cache = None
        words = self._search_words()
        self._refresh_tag_pills(words)
        self._build_tree()
        self._refresh_left(words)
        self._refresh_detail()
        self._refresh_stats()
        self._refresh_records_view()

    # ---------------- 左栏：搜索范围 chips ----------------
    def _refresh_tag_pills(self, words=None):
        """兼容旧入口：这里渲染的是搜索范围 chips，不再渲染标签 pill。"""
        self._tag_entries = list(SEARCH_FIELDS)
        self._layout_tag_pills()

    def _layout_tag_pills(self):
        if not self._tag_entries:
            return
        avail = max(self.tag_scroll.viewport().width(), 200)
        clear_layout(self.tag_layout)
        chips = []
        for key, name in self._tag_entries:
            chip = QPushButton(name)
            chip.setObjectName("scopeChip")
            chip.setCursor(Qt.PointingHandCursor)
            chip.setCheckable(True)
            chip.setChecked(self.search_field == key)
            chip.setProperty("active", "true" if self.search_field == key else "false")
            chip.setToolTip("限定搜索字段：%s" % name)
            chip.clicked.connect(lambda checked=False, k=key: self._on_scope_clicked(k))
            chips.append(chip)
        gap_x = self.tag_layout.horizontalSpacing()
        gap_y = self.tag_layout.verticalSpacing()
        chip_w = max(c.sizeHint().width() for c in chips)
        cols = max(1, min(len(chips), (avail + gap_x) // (chip_w + gap_x)))
        for idx, chip in enumerate(chips):
            self.tag_layout.addWidget(chip, idx // cols, idx % cols)
        rows = (len(chips) + cols - 1) // cols
        chip_h = max(c.sizeHint().height() for c in chips)
        h = rows * chip_h + (rows - 1) * gap_y + 2
        self.tag_host.setMinimumHeight(h)
        self.tag_scroll.setMinimumHeight(h)
        self.tag_scroll.setMaximumHeight(h)

    def _on_scope_clicked(self, key):
        self.search_field = key
        self._refresh_tag_pills()
        self._refresh_left()
        self._refresh_detail()

    def _toggle_tag_area(self):
        pass   # 旧入口保留：范围 chips 常驻，不再需要展开/收起

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if getattr(self, "tag_layout", None) is not None and self._tag_entries:
            self._layout_tag_pills()

    def showEvent(self, event):
        super().showEvent(event)
        if getattr(self, "tag_layout", None) is not None and self._tag_entries:
            self._layout_tag_pills()

    def _on_tag_clicked(self, key):
        """兼容旧入口：按标签筛选。"""
        self.nav_filter = {"kind": "tag", "key": key, "path": "tags." + key}
        self._refresh_left()
        self._refresh_detail()
        self._save_nav()

    def _on_new_tag(self):
        name, ok = QInputDialog.getText(self, "新建标签", "标签名称：")
        if not ok or not name.strip():
            return
        self.open_edit_dialog(None, preset_tag=name.strip())

    # ---------------- 左栏：分区树 ----------------
    @staticmethod
    def _nav_key(kind, key, path):
        # 用控制字符分隔，避免标签名/集合名里的冒号破坏解析
        return "%s\x1f%s\x1f%s" % (kind, key or "", path)

    def _nav_data(self, item):
        raw = item.data(0, Qt.UserRole)
        if not isinstance(raw, str) or "\x1f" not in raw:
            return "all", None, ""
        kind, key, path = raw.split("\x1f", 2)
        return kind, (key or None), path

    @staticmethod
    def _desc_tip(label, desc="", action="单击筛选，中栏双击执行", prefix=""):
        """filemap 同款 tooltip：名称 / 描述（支持多行）/ 操作提示。"""
        head = ("%s：%s" % (prefix, label)) if prefix else label
        lines = [head]
        if desc and str(desc).strip():
            lines.append("描述：%s" % str(desc).strip())
        lines.append(action)
        return "\n".join(lines)

    def _tag_note(self, name):
        info = self.tag_defs.get(name)
        if isinstance(info, dict):
            return str(info.get("note") or "")
        return str(info) if isinstance(info, str) else ""

    def _set_tag_note(self, name, note):
        info = self.tag_defs.get(name)
        if not isinstance(info, dict):
            info = {"note": ""}
        info["note"] = str(note or "")
        self.tag_defs[name] = info

    def _reveal_nav_tag(self, name):
        """新建/改名后强制展开标签分区与父层级，保证新节点立即可见。"""
        state = self.nav.get("expanded")
        if not isinstance(state, dict):
            state = self.nav["expanded"] = {}
        state["tags"] = True
        chain = self._tag_chain(name)
        for i in range(1, len(chain)):
            state["tags." + chain[i - 1]] = True

    def _make_nav_item(self, label, kind, key, path, emoji="", count=None, color=None,
                       depth=1, badge="", suffix="", icon=None, tip=None):
        """原生树节点：小 QIcon + 名字 + 次数/派生签拼进文本（对齐 filemap 风格）。"""
        text = label
        if badge:
            text += "  [%s]" % badge
        if count is not None:
            text += "  %s%s" % (count, suffix)
        item = QTreeWidgetItem([text])
        item.setData(0, Qt.UserRole, self._nav_key(kind, key, path))
        item.setIcon(0, icon if icon is not None else nav_icon(emoji))
        if color:
            item.setForeground(0, QColor(color))
        item.setToolTip(0, tip or self._desc_tip(label))
        return item

    def _run_count(self, cid):
        return (self.usage.get(cid) or {}).get("count", 0)

    def _cmd_node(self, cmd, kind, path, depth=1, derived=False):
        """命令节点：专用类型图标 + 执行次数 + 描述 tooltip（链接入口另用地球图标）。"""
        typ = "open" if kind == "link" else cmd.get("type", "file")
        return self._make_nav_item(
            cmd["alias"], kind, cmd["id"], path, depth=depth,
            icon=type_icon(typ, 16),
            tip=self._desc_tip(cmd["alias"], cmd.get("note", ""),
                               "中栏单击选中，双击执行"),
            count=self._run_count(cmd["id"]), suffix="×",
            badge="派生" if derived else "")

    def _frequent_commands(self):
        return [cmd for cid in self._frequent_ids() if (cmd := self._find_command(cid))]

    def _recent_commands(self):
        return [cmd for cid in self._recent_ids() if (cmd := self._find_command(cid))]

    def _build_tree(self):
        if not hasattr(self, "nav_tree"):
            return
        state = self.nav.get("expanded")
        expanded_state = state if isinstance(state, dict) else {}
        selected_path = self.nav_filter.get("path", "")
        items = {}
        self.nav_tree.blockSignals(True)
        self.nav_tree.clear()

        def section(section_id, emoji, label, color, children, count, default_open=True):
            top = QTreeWidgetItem(["%s  (%s)" % (label, count)])
            # key 必须是分区 id：中栏按分区成员过滤，空集合才不会回退到全库。
            top.setData(0, Qt.UserRole, self._nav_key("all", section_id, section_id))
            top.setIcon(0, nav_icon(emoji))
            top.setToolTip(0, "%s · 单击筛选；右键新建/管理" % label)
            for child in children:
                top.addChild(child)
            self.nav_tree.addTopLevelItem(top)
            items[section_id] = top
            top.setData(0, Qt.UserRole + 1, default_open)
            return top

        freq = self._frequent_commands()
        section("freq", "⚡", "常用", "#fbbf24", [
            self._cmd_node(c, "cmd", "freq." + c["id"], derived=True) for c in freq], len(freq))

        recent = self._recent_commands()
        section("recent", "🕒", "最近", "#a78bfa", [
            self._cmd_node(c, "cmd", "recent." + c["id"], derived=True)
            for c in recent], len(recent), default_open=False)

        def set_node(node, parent_path, depth=1):
            name = node.get("name", "")
            path = parent_path + "." + name
            own = node.get("ids") or []
            item = self._make_nav_item(
                name, "set", name, path, "📂", self._set_member_ids(name), depth=depth,
                tip=self._desc_tip(name, node.get("note", ""),
                                   "单击筛选；右键可编辑描述"))
            for child in (node.get("children") or []):
                if isinstance(child, dict) and child.get("name"):
                    item.addChild(set_node(child, path, depth + 1))
                    items[path + "." + child["name"]] = item.child(item.childCount() - 1)
            for cid in own:
                cmd = self._find_command(cid)
                if cmd:
                    item.addChild(self._cmd_node(cmd, "cmd", path + "." + cid, depth + 1))
            return item

        set_nodes = []
        for node in self._all_sets():
            if not isinstance(node, dict) or not node.get("name"):
                continue
            child = set_node(node, "sets")
            set_nodes.append(child)
            items["sets." + node["name"]] = child
        set_ids = {cid for n in self._all_sets() if isinstance(n, dict)
                   for cid in self._set_member_ids(n.get("name", ""))}
        section("sets", "📁", "收藏集 · 工作区", "#3b82f6", set_nodes, len(set_ids))

        smart_nodes = []
        smart_ids = set()
        for rule in self._all_smarts():
            name = rule.get("name", "")
            hits = [c["id"] for c in self.commands if self._smart_match(c, rule)]
            smart_ids.update(hits)
            smart_nodes.append(self._make_nav_item(
                name, "smart", name, "smart." + name, "🔍", len(hits),
                tip=self._desc_tip(name, rule.get("note", ""),
                                   "单击筛选；右键可编辑描述")))
        section("smart", "🧠", "智能文件夹", "#34d399", smart_nodes, len(smart_ids))

        link_cmds = [c for c in self.commands if self._is_link_command(c)]
        link_nodes = [self._cmd_node(c, "link", "link." + c["id"]) for c in link_cmds]
        if not link_nodes:
            hint = QTreeWidgetItem(["（命令体填 URL 或路径后自动出现）"])
            hint.setIcon(0, type_icon("open", 16))
            hint.setFlags(hint.flags() & ~Qt.ItemIsEnabled)
            link_nodes.append(hint)
        section("link", "🔗", "链接入口", "#f472b6", link_nodes, len(link_cmds),
                default_open=True)   # filemap 的「链接」分区默认展开

        tags = sorted(self._all_tags())
        tag_nodes = []
        for tag in tags:
            count = sum(1 for c in self.commands if tag in c.get("tags", ()))
            tag_nodes.append(self._make_nav_item(
                tag, "tag", tag, "tags." + tag, "🏷️", count,
                tip=self._desc_tip(tag, self._tag_note(tag),
                                   "单击筛选；右键可编辑描述", prefix="标签")))
        tagged = sum(1 for c in self.commands if c.get("tags"))
        section("tags", "🏷️", "标签 · 命令分类", "#60a5fa", tag_nodes, tagged,
                default_open=bool(tags))   # 同 filemap：有标签时分区展开，无标签时收起

        # 所有节点都按 path 注册（此前只注册分区与顶层集合，导致命令/标签/
        # 智能节点的存档路径找不到，重启后选中态回退「常用」、深层展开态丢失）。
        def register(item):
            _, _, path = self._nav_data(item)
            if path:
                items[path] = item
            for i in range(item.childCount()):
                register(item.child(i))

        for i in range(self.nav_tree.topLevelItemCount()):
            register(self.nav_tree.topLevelItem(i))

        # 恢复展开状态：有存档按存档，没有则按分区默认
        for path, item in items.items():
            default = item.data(0, Qt.UserRole + 1)
            item.setExpanded(bool(expanded_state.get(
                path, default if default is not None else False)))
        target = items.get(selected_path) or items.get("freq")
        self.nav_tree.setCurrentItem(target)
        self.nav_tree.blockSignals(False)

    def _on_nav_changed(self, current, previous):
        if current is None:
            return
        kind, key, path = self._nav_data(current)
        self.nav_filter = {"kind": kind, "key": key, "path": path}
        if kind in ("cmd", "link") and key:
            self.selected_id = key
        else:
            ids = [c["id"] for c in self._filtered_commands()]
            if self.selected_id not in ids:
                self.selected_id = ids[0] if ids else None
        self._refresh_left()
        self._refresh_detail()
        self._refresh_records_view()
        self._save_nav()

    def _set_nav_expanded(self, item, expanded):
        _, _, path = self._nav_data(item)
        if not path:
            return
        state = self.nav.get("expanded")
        if not isinstance(state, dict):
            state = {}
            self.nav["expanded"] = state
        state[path] = bool(expanded)
        self._save_nav()

    def _on_nav_expanded(self, item):
        self._set_nav_expanded(item, True)

    def _on_nav_collapsed(self, item):
        self._set_nav_expanded(item, False)

    def _save_nav(self):
        self.nav["filter"] = self.nav_filter
        self.nav["selected_id"] = self.selected_id
        self.settings["nav"] = self.nav
        self.settings["sets"] = self.sets
        self.settings["smarts"] = self.smarts
        return self._persist()

    # ---------------- 左树右键操作（与 FileMap 收藏树同款：build/handle + objectName） ----------------
    def _on_nav_menu(self, pos):
        item = self.nav_tree.itemAt(pos)
        menu, acts = self.build_nav_menu(item)
        menu.triggered.connect(
            lambda act: self.handle_nav_action(act, acts, item))
        menu.exec(self.nav_tree.mapToGlobal(pos))

    @staticmethod
    def _nav_act(menu, acts, key, text):
        act = menu.addAction(text)
        act.setObjectName("navact:" + key)
        acts[key] = act
        return act

    def build_nav_menu(self, item):
        """按节点类型构建右键菜单；返回 (menu, acts)，不 exec，便于测试。"""
        menu = QMenu(self.nav_tree)
        acts = {}
        kind, key, path = self._nav_data(item) if item is not None else ("all", None, "")
        if kind in ("all", ""):
            self._nav_act(menu, acts, "newcmd", "＋ 新建命令…")
            if path == "sets":
                self._nav_act(menu, acts, "newset", "＋ 新建收藏集…")
            elif path == "smart":
                self._nav_act(menu, acts, "newsmart", "＋ 新建智能文件夹…")
            elif path == "link":
                self._nav_act(menu, acts, "newlink", "＋ 新建链接命令…")
            elif path == "tags":
                self._nav_act(menu, acts, "newtag", "＋ 新建标签…")
            return menu, acts
        if kind in ("cmd", "link"):
            self._nav_act(menu, acts, "edit", "✏️ 编辑此命令…")
            self._nav_act(menu, acts, "editdesc", "📝 编辑描述…")
            self._nav_act(menu, acts, "run", "▶ 运行此命令")
            m_set = menu.addMenu("📂 加入收藏集")
            for node in self._all_sets():
                if isinstance(node, dict) and node.get("name"):
                    a = m_set.addAction(node["name"])
                    a.setObjectName("navact:set:" + node["name"])
                    acts["set:" + node["name"]] = a
            if not acts:
                m_set.setEnabled(False)
            m_tag = menu.addMenu("🏷️ 打标签")
            for tag in sorted(self._all_tags()):
                a = m_tag.addAction(("✓ " if tag in (self._find_command(key) or {}).get("tags", ())
                                     else "") + tag)
                a.setObjectName("navact:tag:" + tag)
                acts["tag:" + tag] = a
            if not sorted(self._all_tags()):
                m_tag.setEnabled(False)
            menu.addSeparator()
            self._nav_act(menu, acts, "newtag", "＋ 新建标签并打上…")
            self._nav_act(menu, acts, "delcmd", "🗑 删除此命令…")
            return menu, acts
        if kind == "set":
            # 旧版「把当前选中命令加入此收藏集」依赖 selected_id，而右键收藏集时
            # 焦点本就在这个集合上、selected_id 往往为空或无关命令，选项实际无效。
            # 改为列出全部命令的可勾选子菜单：已在本集合的打勾，点一下即加入/移除。
            node = self._nav_member_node(key)
            own_ids = (node.get("ids") or []) if node else []
            m_add = menu.addMenu("＋ 加入命令")
            for cmd in self.commands:
                a = m_add.addAction(cmd["alias"])
                a.setCheckable(True)
                a.setChecked(cmd["id"] in own_ids)
                a.setObjectName("navact:addcmd:" + cmd["id"])
                acts["addcmd:" + cmd["id"]] = a
            if not self.commands:
                m_add.setEnabled(False)
            self._nav_act(menu, acts, "newsub", "＋ 新建子收藏集…")
            self._nav_act(menu, acts, "rename", "✏️ 编辑名称与描述…")
            self._nav_act(menu, acts, "editdesc", "📝 仅编辑描述…")
            self._nav_act(menu, acts, "delset", "🗑 删除此收藏集…")
            return menu, acts
        if kind == "smart":
            self._nav_act(menu, acts, "newsmart", "＋ 新建智能文件夹…")
            self._nav_act(menu, acts, "editsmart", "✏️ 编辑此智能文件夹…")
            self._nav_act(menu, acts, "editdesc", "📝 仅编辑描述…")
            self._nav_act(menu, acts, "delsmart", "🗑 删除此智能文件夹…")
            return menu, acts
        if kind == "tag":
            self._nav_act(menu, acts, "renametag", "✏️ 编辑名称与描述（同步所有命令）…")
            self._nav_act(menu, acts, "editdesc", "📝 仅编辑描述…")
            self._nav_act(menu, acts, "deltag", "🗑 删除此标签（只摘标签，不删命令）…")
            return menu, acts
        return menu, acts

    def handle_nav_action(self, act, acts, item):
        """执行右键动作；按 objectName 识别，不依赖对象身份。"""
        if act is None:
            return
        name = (act.objectName() or "")[len("navact:"):] \
            if (act.objectName() or "").startswith("navact:") else ""
        kind, key, path = self._nav_data(item) if item is not None else ("all", None, "")
        if ":" in name and name.split(":", 1)[0] in ("set", "tag"):
            domain, value = name.split(":", 1)
            return self._nav_toggle_member(value, domain, key)
        if name.startswith("addcmd:"):
            # 从收藏集右键发起：key 是集合名，name 里带的是命令 id
            return self._nav_toggle_member(key, "set", name.split(":", 1)[1])
        if name == "newcmd":
            return self.open_edit_dialog(None)
        if name == "newlink":
            return self._new_link_command()
        if name == "edit":
            return self.open_edit_dialog(key)
        if name == "run":
            return self.run_command(key)
        if name == "delcmd":
            cmd = self._find_command(key)
            if cmd is None:
                return
            if QMessageBox.question(self, "删除命令",
                                    "删除命令「%s」？（已运行任务不受影响）" % cmd["alias"]) != QMessageBox.Yes:
                return
            self.commands = [c for c in self.commands if c["id"] != key]
            self.usage.pop(key, None)
            if self.selected_id == key:
                self.selected_id = None
            self._nav_commit("已删除命令：%s" % cmd["alias"])
        if name == "newset":
            return self._nav_new_set()
        if name == "newsub":
            return self._nav_new_set(parent=key)
        if name == "rename":
            return self._nav_rename_set(key)
        if name == "delset":
            return self._nav_delete_set(key)
        if name == "newsmart":
            return self._nav_edit_smart(None)
        if name == "editsmart":
            return self._nav_edit_smart(key)
        if name == "delsmart":
            return self._nav_delete_smart(key)
        if name == "editdesc":
            if kind in ("cmd", "link"):
                return self._nav_edit_command_desc(key)
            if kind == "set":
                return self._nav_edit_set_desc(key, desc_only=True)
            if kind == "tag":
                return self._nav_edit_tag_desc(key)
            if kind == "smart":
                return self._nav_edit_smart(key, desc_only=True)
            return
        if name == "newtag":
            return self._nav_new_tag(key if kind in ("cmd", "link") else None)
        if name == "renametag":
            return self._nav_rename_tag(key)
        if name == "deltag":
            return self._nav_delete_tag(key)

    def _nav_commit(self, note):
        """树数据变更后统一落盘 + 重建树 + 中右栏同步。"""
        if not self._save_nav():
            return
        self._build_tree()
        self._refresh_left()
        self._refresh_detail()
        if note:
            self._status(note, 5000)

    def _nav_member_node(self, name, parent=None, seen=None):
        """按名字在收藏集树中递归查找；parent 传入当前要遍历的层级。"""
        seen = seen if seen is not None else set()
        nodes = parent if parent is not None else self._all_sets()
        for node in nodes:
            if not isinstance(node, dict):
                continue
            node_name = node.get("name")
            if node_name == name:
                return node
            if node_name in seen:      # 环保护：同一节点不重复下钻
                continue
            children = node.get("children")
            if isinstance(children, list) and children:
                branch_seen = set(seen)
                if isinstance(node_name, str):
                    branch_seen.add(node_name)
                child = self._nav_member_node(name, children, branch_seen)
                if child is not None:
                    return child
        return None

    def _nav_new_set(self, parent=None):
        dlg = NameDescDialog(
            self, title="新建收藏集", name_label="收藏集名称：",
            name_placeholder="例如：日常巡检",
            note_placeholder="说明这个收藏集的用途，例如：每周巡检用的一组命令")
        if dlg.exec() != QDialog.Accepted:
            return
        name, note = dlg.values()
        if not name:
            return
        if self._nav_member_node(name):
            self._status("收藏集「%s」已存在" % name)
            return
        node = {"name": name, "ids": [], "children": [], "note": note}
        if parent:
            p = self._nav_member_node(parent)
            if p is None:
                return
            p.setdefault("children", []).append(node)
        else:
            self.sets.append(node)
        self._nav_commit("已新建收藏集：%s" % name)

    def _nav_rename_set(self, old):
        node = self._nav_member_node(old)
        if node is None:
            return
        dlg = NameDescDialog(
            self, title="编辑收藏集 — %s" % old, name=old,
            name_label="收藏集名称：", note=node.get("note", ""),
            note_placeholder="说明这个收藏集的用途，例如：每周巡检用的一组命令")
        if dlg.exec() != QDialog.Accepted:
            return
        name, note = dlg.values()
        if not name:
            return
        if name != old and self._nav_member_node(name):
            self._status("收藏集「%s」已存在" % name)
            return
        node["name"] = name
        node["note"] = note
        if self.nav_filter.get("key") == old and self.nav_filter.get("kind") == "set":
            self.nav_filter = {"kind": "set", "key": name, "path": "sets." + name}
        self._nav_commit("已保存收藏集：%s" % name)

    def _nav_edit_set_desc(self, name, desc_only=True):
        node = self._nav_member_node(name)
        if node is None:
            return
        dlg = NameDescDialog(self, title="编辑描述 — %s" % name, name=name,
                             note=node.get("note", ""), read_only=True,
                             note_placeholder="说明这个收藏集的用途，例如：每周巡检用的一组命令")
        if dlg.exec() != QDialog.Accepted:
            return
        node["note"] = dlg.values()[1]
        self._nav_commit("已更新收藏集描述：%s" % name)

    def _nav_delete_set(self, name):
        if QMessageBox.question(self, "删除收藏集",
                                "删除收藏集「%s」？（不会删除其中的命令本体）" % name) != QMessageBox.Yes:
            return
        def drop(nodes):
            nodes[:] = [n for n in nodes if n.get("name") != name]
            for n in nodes:
                if n.get("children"):
                    drop(n["children"])
        drop(self.sets)
        self._nav_commit("已删除收藏集：%s" % name)

    def _nav_toggle_member(self, value, domain, cid):
        """命令 ↔ 收藏集/标签的多归属切换（右键子菜单点击即切换）。"""
        cmd = self._find_command(cid)
        if cmd is None:
            return
        if domain == "set":
            node = self._nav_member_node(value)
            if node is None:
                return
            ids = node.setdefault("ids", [])
            if cid in ids:
                ids.remove(cid)
                note = "已从收藏集移除：%s" % value
            else:
                ids.append(cid)
                note = "已加入收藏集：%s" % value
        else:
            tags = cmd.setdefault("tags", [])
            if value in tags:
                tags.remove(value)
                note = "已摘除标签：%s" % value
            else:
                tags.append(value)
                note = "已打标签：%s" % value
        self._nav_commit(note)

    def _nav_new_tag(self, cid=None):
        dlg = NameDescDialog(
            self, title="新建标签", name_label="标签名称：",
            note_placeholder="说明这个标签的用途，例如：接口自动化回归用例")
        if dlg.exec() != QDialog.Accepted:
            return
        name, note = dlg.values()
        if not name:
            return
        self._set_tag_note(name, note)
        self._reveal_nav_tag(name)
        if cid:
            return self._nav_toggle_member(name, "tag", cid)  # 内部统一落盘
        self._nav_commit("已新建标签：%s" % name)

    def _nav_rename_tag(self, old):
        dlg = NameDescDialog(
            self, title="编辑标签 — %s" % old, name=old,
            name_label="标签名称：", note=self._tag_note(old),
            note_placeholder="说明这个标签的用途，例如：接口自动化回归用例")
        if dlg.exec() != QDialog.Accepted:
            return
        new, note = dlg.values()
        if not new:
            return
        if new != old:
            self.tag_defs.pop(old, None)
            for cmd in self.commands:
                tags = cmd.get("tags", [])
                if old in tags:
                    tags[tags.index(old)] = new
            if self.nav_filter.get("kind") == "tag" and self.nav_filter.get("key") == old:
                self.nav_filter = {"kind": "tag", "key": new, "path": "tags." + new}
        self._set_tag_note(new, note)
        self._reveal_nav_tag(new)
        self._nav_commit("已保存标签：%s" % new)

    def _nav_edit_tag_desc(self, name):
        dlg = NameDescDialog(self, title="编辑描述 — %s" % name, name=name,
                             note=self._tag_note(name), read_only=True,
                             note_placeholder="说明这个标签的用途，例如：接口自动化回归用例")
        if dlg.exec() != QDialog.Accepted:
            return
        self._set_tag_note(name, dlg.values()[1])
        self._nav_commit("已更新标签描述：%s" % name)

    def _nav_delete_tag(self, name):
        if QMessageBox.question(self, "删除标签",
                                "删除标签「%s」？只摘除标签，不会删除命令。" % name) != QMessageBox.Yes:
            return
        for cmd in self.commands:
            if name in cmd.get("tags", ()):
                cmd["tags"].remove(name)
        self.tag_defs.pop(name, None)
        if self.nav_filter.get("kind") == "tag" and self.nav_filter.get("key") == name:
            self.nav_filter = {"kind": "all", "key": None, "path": "freq"}
        self._nav_commit("已删除标签：%s" % name)

    def _nav_edit_smart(self, name, desc_only=False):
        old = next((r for r in self.smarts if r.get("name") == name), None) if name else None
        if desc_only:
            if old is None:
                return
            dlg = NameDescDialog(self, title="编辑描述 — %s" % name, name=name,
                                 note=old.get("note", ""), read_only=True)
            if dlg.exec() != QDialog.Accepted:
                return
            old["note"] = dlg.values()[1]
            self._nav_commit("已更新智能文件夹描述：%s" % name)
            return
        fields = [("parallel", "并行策略"), ("type", "命令类型"),
                  ("tag", "标签"), ("count", "运行次数")]
        dialog = QDialog(self)
        dialog.setWindowTitle("编辑智能文件夹" if old else "新建智能文件夹")
        dialog.setModal(True)
        form = QGridLayout(dialog)
        name_edit = QLineEdit(old.get("name", "") if old else "")
        field_combo = QComboBox()
        for value, label in fields:
            field_combo.addItem(label, value)
        op_combo = QComboBox()
        op_combo.addItems(["eq", "gte", "has"])
        val_edit = QLineEdit(str(old.get("value", "")) if old else "")
        note_edit = QPlainTextEdit(old.get("note", "") if old else "")
        note_edit.setMaximumHeight(80)
        note_edit.setPlaceholderText("说明这个智能文件夹的用途（tooltip 中展示）")
        if old:
            idx = field_combo.findData(old.get("field"))
            if idx >= 0:
                field_combo.setCurrentIndex(idx)
            op_combo.setCurrentText(old.get("op", "eq"))
        elif name:
            name_edit.setText("")
        for row, (label, widget) in enumerate([
                ("名称", name_edit), ("字段", field_combo),
                ("条件", op_combo), ("值", val_edit), ("描述", note_edit)]):
            form.addWidget(QLabel(label), row, 0)
            form.addWidget(widget, row, 1)
        buttons = QHBoxLayout()
        ok_btn = QPushButton("保存")
        ok_btn.clicked.connect(dialog.accept)
        cancel_btn = QPushButton("取消")
        cancel_btn.clicked.connect(dialog.reject)
        buttons.addStretch(1)
        buttons.addWidget(ok_btn)
        buttons.addWidget(cancel_btn)
        form.addLayout(buttons, len(fields) + 1, 0, 1, 2)
        if dialog.exec() != QDialog.Accepted or not name_edit.text().strip():
            return
        item = {"name": name_edit.text().strip(), "field": field_combo.currentData(),
                "op": op_combo.currentText(), "value": val_edit.text().strip(),
                "note": note_edit.toPlainText().strip()}
        if old:
            self.smarts[self.smarts.index(old)] = item
        else:
            self.smarts.append(item)
            item = None
        self._nav_commit("已保存智能文件夹：%s" % name_edit.text().strip())

    def _nav_delete_smart(self, name):
        if QMessageBox.question(self, "删除智能文件夹",
                                "删除智能文件夹「%s」？（不会删除命令）" % name) != QMessageBox.Yes:
            return
        self.smarts = [r for r in self.smarts if r.get("name") != name]
        if self.nav_filter.get("kind") == "smart" and self.nav_filter.get("key") == name:
            self.nav_filter = {"kind": "all", "key": None, "path": "freq"}
        self._nav_commit("已删除智能文件夹：%s" % name)

    def _new_link_command(self):
        dlg = NameDescDialog(
            self, title="新建链接命令", name_label="URL 或本地路径：",
            name_placeholder="https://... 或 D:\\path",
            note_placeholder="说明这个链接的用途，例如：测试环境后台")
        if dlg.exec() != QDialog.Accepted:
            return
        url, note = dlg.values()
        if not url:
            return
        cid = unique_id(self.commands)
        self.commands.append({"id": cid, "alias": url, "type": "open",
                              "body": url, "tags": [], "note": note, "cwd": "",
                              "timeoutSec": 0, "parallel": "允许"})
        self.selected_id = cid
        if not self._persist():
            return
        self._refresh_all()
        self._status("已新建链接命令：%s" % url)

    def _nav_edit_command_desc(self, cid):
        """命令/链接入口的快捷描述编辑；完整属性仍走「编辑此命令」。"""
        cmd = self._find_command(cid)
        if cmd is None:
            return
        dlg = NameDescDialog(self, title="编辑描述 — %s" % cmd["alias"],
                             name=cmd["alias"], note=cmd.get("note", ""),
                             read_only=True,
                             note_placeholder="说明这条命令的用途，支持多行")
        if dlg.exec() != QDialog.Accepted:
            return
        cmd["note"] = dlg.values()[1]
        self._nav_commit("已更新描述：%s" % cmd["alias"])

    # ---------------- 虚拟分组（基于持久化 usage，不写入命令配置） ----------------
    def _frequent_ids(self):
        """常用 = 执行过的命令按次数降序取前 8；并列时最近执行的在前。

        旧逻辑要求 count>1，导致只跑过一次的命令全被挡在门外，分区常年空着，
        用户看到的就是一个空壳。改为"跑过就算常用"；一条都没跑过时回退到前 8 条
        命令，保证这个分区始终展示具体命令而不是空白/标签位。
        """
        items = [(cid, e) for cid, e in self.usage.items()
                 if e.get("count", 0) > 0 and self._find_command(cid) is not None]
        items.sort(key=lambda pair: (-pair[1].get("count", 0), -pair[1].get("last_ts", 0)))
        ids = [cid for cid, _ in items[:8]]
        if not ids:                       # 尚无使用记录：展示前 8 条命令作为起点
            ids = [c["id"] for c in self.commands[:8]]
        return ids

    def _recent_ids(self):
        """最近 = 有执行时间的命令按 last_ts 降序取前 5；无记录时回退到前 5 条。"""
        items = [(cid, e) for cid, e in self.usage.items()
                 if e.get("last_ts", 0) > 0 and self._find_command(cid) is not None]
        items.sort(key=lambda pair: -pair[1].get("last_ts", 0))
        ids = [cid for cid, _ in items[:5]]
        if not ids:
            ids = [c["id"] for c in self.commands[:5]]
        return ids

    @staticmethod
    def _time_badge(ts):
        try:
            moment = datetime.fromtimestamp(ts)
        except (ValueError, OSError, OverflowError):
            return ""
        return (moment.strftime("%H:%M") if moment.date() == datetime.now().date()
                else moment.strftime("%m-%d %H:%M"))

    def _append_hint(self, text):
        item = QListWidgetItem()
        item.setFlags(item.flags() & ~Qt.ItemIsSelectable)
        item.setSizeHint(QSize(10, 20))
        label = QLabel(text)
        label.setObjectName("muted")
        self.cmd_list.addItem(item)
        self.cmd_list.setItemWidget(item, label)

    def _append_card(self, cmd, badge_text=""):
        """中栏条目：名字 + 关键信息 + 搜索命中小签；完整命令体只在右栏。"""
        pieces = [cmd["type"], "/".join(cmd.get("tags", ())) or "—"]
        usage = self.usage.get(cmd["id"]) or {}
        if badge_text:
            pieces.append(badge_text)
        elif usage.get("count", 0):
            pieces.append("×%d" % usage["count"])
        else:
            pieces.append("未运行")
        if cmd.get("parallel") == "互斥":
            pieces.append("互斥")
        if self.is_running(cmd["id"]):
            pieces.append("运行中")
        card = MidEntry(cmd, " · ".join(pieces), self._hit_fields(cmd))
        card.set_selected(cmd["id"] == self.selected_id)
        card.clicked.connect(self.select_command)
        card.double_clicked.connect(self._on_mid_double_clicked)
        item = QListWidgetItem()
        item.setSizeHint(QSize(10, 54))
        self.cmd_list.addItem(item)
        self.cmd_list.setItemWidget(item, card)
        self.all_cards.append(card)
        self.item_ids[id(item)] = cmd["id"]
        if cmd["id"] == self.selected_id:
            self.cmd_list.setCurrentItem(item)

    def _refresh_left(self, words=None):
        """刷新中栏：当前节点/搜索命中的全部条目，只显示名字与关键信息。"""
        if words is None:
            words = self._search_words()
        pos = self.cmd_list.verticalScrollBar().value()
        for i in range(self.cmd_list.count()):
            widget = self.cmd_list.itemWidget(self.cmd_list.item(i))
            if widget is not None:
                # 可见卡片直接 setParent(None) 会瞬间变成顶层窗口（标题 python），
                # 点击运行时会闪框；必须先隐藏再摘除。
                widget.hide()
                widget.setParent(self.cmd_list.viewport())
                widget.deleteLater()
        self.cmd_list.clear()
        self.item_ids.clear()
        self.all_cards = []
        rows = list(self._filtered_commands(words))
        kind = self.nav_filter.get("kind")
        key = self.nav_filter.get("key")
        if words:
            field = next((name for code, name in SEARCH_FIELDS if code == self.search_field), "全部")
            self.mid_title.setText("🔍 搜索结果")
            self.mid_sub.setText("关键词「%s」· %s · %s" % (
                self.search_text.strip(), field,
                "当前集合内" if self.local_search else "全局"))
        else:
            label = {"stats": "📊 总览", "all": "📋 全部命令", "cmd": "🧾 单条命令",
                     "tag": "🏷️ 标签", "set": "📂 收藏集", "smart": "🔍 智能文件夹",
                     "link": "🌐 链接入口"}.get(kind, "📋 全部命令")
            self.mid_title.setText("%s · %s" % (label, key) if key else label)
            subs = {"tag": "命令分类标签下的全部条目",
                    "set": "收藏集及其子集合的全部条目",
                    "smart": "满足保存条件的命令", "link": "命令体为 URL / 路径",
                    "cmd": "单条命令", "all": "所有命令", "stats": "所有命令（右栏显示统计）"}
            self.mid_sub.setText(subs.get(kind, "选中集合下的条目"))
        self.mid_count.setText("%d 条" % len(rows))
        for cmd in rows:
            self._append_card(cmd)
        self.cmd_list.verticalScrollBar().setValue(pos)

    def select_command(self, cid):
        if self.selected_id == cid:
            return
        self.selected_id = cid
        for card in self.all_cards:
            card.set_selected(card.cmd_id == cid)
        self._refresh_detail()
        self._refresh_records_view()
        self._save_nav()

    def _refresh_detail(self):
        cmd = self._find_command(self.selected_id)
        if cmd is None:
            self.selected_id = None
            self.stack.setCurrentWidget(self.stats_scroll)
            return
        self.stack.setCurrentWidget(self.detail_scroll)
        self.detail_alias.setText(cmd["alias"])
        clear_layout(self.detail_badges)
        type_badge = QLabel(cmd["type"])
        type_badge.setProperty("role", "metaType")
        self.detail_badges.addWidget(type_badge)
        for tag in cmd["tags"]:
            badge = QLabel("🏷️ " + tag)
            badge.setProperty("role", "metaTag")
            self.detail_badges.addWidget(badge)
        count = self._run_count(cmd["id"])
        if count > 1:
            run_badge = QLabel("×%d 次" % count)
            run_badge.setProperty("role", "metaStatus")
            self.detail_badges.addWidget(run_badge)
        if cmd.get("parallel") == "互斥":
            para_badge = QLabel("互斥")
            para_badge.setProperty("role", "metaStatus")
            self.detail_badges.addWidget(para_badge)
        self.detail_badges.addStretch(1)
        cwd = cmd["cwd"] or "—"
        if cmd["timeoutSec"] <= 0:
            timeout_text = "不限时"
        elif self.skip_timeout:
            timeout_text = "%ss（全局已跳过）" % cmd["timeoutSec"]
        else:
            timeout_text = "%ss" % cmd["timeoutSec"]
        self.detail_meta.setText("工作目录：%s    ·    超时：%s    ·    并行：%s" %
                                 (cwd, timeout_text, cmd["parallel"]))
        self._fill_meta_table(cmd, count)
        hits = self._hit_fields(cmd)
        self.hit_label.setVisible(bool(hits))
        self.hit_label.setText("搜索命中字段：%s" % " · ".join(hits) if hits else "")
        note = cmd["note"].strip()
        self.note_label.setVisible(bool(note))
        if note:
            self.note_label.setText("<b>备注</b><br>%s" % note.replace("&", "&amp;").replace("<", "&lt;")
                                    .replace(">", "&gt;").replace("\n", "<br>"))
        body = cmd["body"]
        self.code_view.setPlainText(body)
        # 命令内容按行数定高：短命令紧贴下一区块，不再被布局拉伸出大片空白；
        # 超长命令封顶后在本框内滚动，不撑破整页。
        lines = max(1, body.count("\n") + 1)
        self.code_view.setFixedHeight(min(200, max(52, lines * 20 + 18)))
        self._code_hl.set_language(cmd["type"])
        self._refresh_detail_buttons()

    def _fill_meta_table(self, cmd, count):
        """按 demo 填元信息表：类型/标签/所属集合/智能文件夹/运行次数/最近运行/并行策略。"""
        clear_layout(self.meta_grid)

        def add_chips(row, key, chips, icon="", role="metaTag"):
            name = QLabel(key)
            name.setObjectName("muted")
            self.meta_grid.addWidget(name, row, 0, Qt.AlignTop)
            host = QWidget()
            host.setObjectName("metaChips")
            flow = QHBoxLayout(host)
            flow.setContentsMargins(0, 0, 0, 0)
            flow.setSpacing(5)
            for text in chips or ["—"]:
                chip = QLabel(icon + text)
                chip.setProperty("role", role)
                # emoji 与中文行高不同，固定高度 + 居中才不会出现 pill 高低不齐
                chip.setFixedHeight(22)
                chip.setAlignment(Qt.AlignCenter)
                flow.addWidget(chip)
            flow.addStretch(1)
            self.meta_grid.addWidget(host, row, 1, Qt.AlignTop)

        add_chips(0, "类型", [cmd["type"]], role="metaType")
        add_chips(1, "标签", cmd["tags"], "🏷️ ", "metaTag")
        add_chips(2, "所属集合", self._groups_of(cmd["id"]), "📂 ", "metaSet")
        add_chips(3, "智能文件夹", self._smarts_of(cmd), "🔍 ", "metaSmart")
        last_ts = (self.usage.get(cmd["id"]) or {}).get("last_ts", 0)
        recent = ("第 %d 次 · %s" % (count, self._time_badge(last_ts))) if count else "未运行"
        for row, key, value in ((4, "运行次数", "%d 次" % count),
                                (5, "最近运行", recent),
                                (6, "并行策略", cmd["parallel"])):
            label = QLabel(key)
            label.setObjectName("muted")
            self.meta_grid.addWidget(label, row, 0)
            val = QLabel(value)
            self.meta_grid.addWidget(val, row, 1)

    def _refresh_detail_buttons(self):
        cmd = self._find_command(self.selected_id)
        if cmd is None:
            return
        running = self.is_running(cmd["id"])
        self.run_btn.setText("■ 中断" if running else "▶ 运行")
        self.run_btn.setProperty("role", "danger" if running else "primary")
        refresh_style(self.run_btn)
        self.run_btn.setEnabled(True)
        self.blocked_btn.setVisible(running and cmd["parallel"] == "互斥")

    def _refresh_stats(self):
        self.stat_labels["count"].setText(str(len(self.commands)))
        self.stat_labels["running"].setText(str(self._running_count()))
        self.stat_labels["success"].setText(str(sum(
            1 for r in self.records[:30] if r.status_key == "success"
        )))
        self.stat_labels["tags"].setText(str(len(self._all_tags())))

    def _make_log_hint_label(self):
        """记录溢出提示标签：超过界面显示上限时出现，点击链接打开日志文件。"""
        hint = QLabel()
        hint.setObjectName("muted")
        hint.setTextFormat(Qt.RichText)
        hint.setWordWrap(True)
        hint.setOpenExternalLinks(False)
        hint.linkActivated.connect(lambda _link: self._open_log())
        hint.setVisible(False)
        return hint

    def _refresh_records_view(self):
        # 记录控件跨“统计页 / 详情页”复用：只摘下、不销毁。
        # 界面最多展示最近 RECORD_UI_LIMIT 条；更早的只在日志里（含完整输出）。
        clear_layout(self.detail_records_layout, reuse=True)
        clear_layout(self.global_records_layout, reuse=True)
        detail = self._find_command(self.selected_id)
        layout = self.detail_records_layout if detail else self.global_records_layout
        if detail:
            all_source = [r for r in self.records if r.cmd_id == detail["id"]]
        else:
            all_source = self.records
        for rec in all_source[:RECORD_UI_LIMIT]:
            layout.addWidget(rec)
            rec.show()   # clear_layout 里显式 hide 过，重新挂回时要恢复显示
        layout.addStretch(1)
        # 溢出提示：给出日志完整路径，点链接直接打开
        hint_text = ('仅显示最近 %d 条 · 更早的执行记录（含完整输出）请查看日志：'
                     '<a href="open-log">%s</a>' % (RECORD_UI_LIMIT, str(LOG_PATH)))
        for hint in (self.global_log_hint, self.detail_log_hint):
            hint.setText(hint_text)
            hint.setVisible(False)
        (self.detail_log_hint if detail else self.global_log_hint).setVisible(
            len(all_source) > RECORD_UI_LIMIT)

    # ---------------- 编辑 / 保存 ----------------
    def _persist(self):
        self._derived_sets_cache = None   # 命令/标签可能已变，派生集合缓存失效
        self._group_map_cache = None
        self.settings["skipTimeout"] = self.skip_timeout
        self.settings["ui"] = self.ui_layout
        self.settings["tag_defs"] = self.tag_defs
        error = save_config(CONFIG_PATH, self.commands, self.settings, self.usage)
        if error:
            self._status("写回 commands.json 失败：%s" % error, 8000)
            return False
        return True

    def _on_skip_timeout(self, checked):
        """全局超时开关：即时持久化，并对运行中的实例立即生效（停掉超时定时器）。"""
        self.skip_timeout = checked
        if checked:
            for states in self.active_by_id.values():
                for state in states:
                    if state.timeout_timer is not None:
                        state.timeout_timer.stop()
                        state.timeout_timer = None
        if self._persist():
            self._refresh_detail()
            self._status("已开启全局跳过超时：所有命令不限时运行" if checked
                         else "已关闭全局跳过超时：按各命令超时设置执行", 6000)

    def open_edit_dialog(self, cid=None, preset_tag=None):
        is_new = cid is None
        if is_new:
            command = {"id": unique_id(self.commands), "alias": "", "type": "shell", "body": "",
                       "tags": [preset_tag] if preset_tag else [], "note": "", "cwd": "",
                       "timeoutSec": 30, "parallel": "允许"}
        else:
            command = self._find_command(cid)
            if command is None:
                self._status("命令已不存在")
                return
        dialog = CommandDialog(self, command, self._all_tags(), is_new, self._tag_stats())
        if dialog.exec() != QDialog.Accepted:
            return
        if dialog.action == "delete":
            alias = command["alias"]
            self.commands = [c for c in self.commands if c["id"] != command["id"]]
            self.usage.pop(command["id"], None)   # 删除命令时清空持久化统计，不留残留 id
            if self.selected_id == command["id"]:
                self.selected_id = None
            self._persist()
            self._refresh_all()
            self._status("已删除：%s（已运行任务不受影响）" % alias)
            return

        new_command = dialog.result_command
        if is_new:
            self.commands.append(new_command)
            self.selected_id = new_command["id"]
        else:
            for idx, existing in enumerate(self.commands):
                if existing["id"] == new_command["id"]:
                    self.commands[idx] = new_command
                    break
        if not self._persist():
            return
        self._refresh_all()
        self._status("已保存：%s" % new_command["alias"])
        if dialog.action == "run":
            self.run_command(new_command["id"])

    # ---------------- 进程执行 ----------------
    def run_command(self, cid):
        cmd = self._find_command(cid)
        if cmd is None:
            self._status("命令不存在：%s" % cid)
            return
        if self.is_running(cid):
            self._status("「%s」已有运行中的实例（%s），不能重复启动" %
                         (cmd["alias"], cmd["parallel"]))
            return
        if not cmd["body"].strip():
            self._status("命令体为空：%s" % cmd["alias"])
            return

        self.record_seq += 1
        rec = RunRecord(cid, cmd["alias"], self.record_seq, self)
        self.records.insert(0, rec)
        self._trim_records()
        state = RunState(cmd, rec, self)
        rec.again_clicked.connect(lambda target=cid: self.run_command(target))
        rec.interrupt_clicked.connect(lambda s=state: self._stop(s, "interrupted"))
        rec.open_log_clicked.connect(self._open_log)
        self.active_by_id.setdefault(cid, set()).add(state)

        state.proc.readyReadStandardOutput.connect(lambda s=state: self._read(s, False))
        state.proc.readyReadStandardError.connect(lambda s=state: self._read(s, True))
        state.proc.finished.connect(lambda code, status, s=state: self._on_finished(s, code))
        if hasattr(state.proc, "errorOccurred"):
            state.proc.errorOccurred.connect(lambda err, s=state: self._on_error(s, err))
        state.proc.started.connect(lambda s=state: s.record.set_pid(s.proc.processId()))

        elapsed_timer = QTimer(self)
        elapsed_timer.setInterval(1000)
        elapsed_timer.timeout.connect(rec.refresh_elapsed)
        elapsed_timer.start()
        state.elapsed_timer = elapsed_timer

        # 0（或配置里留空）= 不限时：不创建定时器，命令一直跑到完成或手动中断。
        # 全局「跳过超时」开启时同样不限时，优先级高于单条命令的设置。
        timeout_sec = cmd["timeoutSec"]
        if not self.skip_timeout and timeout_sec > 0:
            timeout_timer = QTimer(self)
            timeout_timer.setSingleShot(True)
            timeout_timer.setInterval(timeout_sec * 1000)
            timeout_timer.timeout.connect(lambda s=state: self._stop(s, "timeout"))
            timeout_timer.start()
            state.timeout_timer = timeout_timer

        self._log_start(state)   # 每次运行开头写块头，崩溃残留的残块不修补
        self._start_line(state)
        self._refresh_left()
        self._refresh_tag_pills()
        self._refresh_detail_buttons()
        self._refresh_stats()
        self._refresh_records_view()
        self._status("运行中：%s（PID %s）" % (cmd["alias"], state.proc.processId() or "启动中"))
        if cmd["parallel"] == "互斥":
            self._status("「%s」互斥运行中：重复运行按钮已置灰" % cmd["alias"], 6000)

    def _start_line(self, state):
        """一次性整段启动：三种类型都在真实解释器里跑完整脚本，行间状态保留。"""
        if state.done:
            return
        typ = state.cmd["type"]
        proc = state.proc
        cwd = state.cmd["cwd"].strip()
        effective_cwd = ""
        if cwd:
            if Path(cwd).is_dir():
                effective_cwd = cwd
                proc.setWorkingDirectory(cwd)
            else:
                self._status("工作目录不存在，已忽略：%s" % cwd)

        # 整段脚本语义：shell 直接把 body 原文交给 bash/sh -c；cmd/python 先落
        # 临时脚本再交给真实解释器。cd / 变量 / 缩进块因此与终端粘贴执行一致。
        # PYTHONUNBUFFERED=1：子进程 stdout 不做块缓冲，print 一行就实时转发一行；
        # python 再叠加 -u 双保险；shell/cmd 脚本里内嵌的 python 也因此实时输出。
        proc.setProcessEnvironment(_unbuffered_env())
        if typ != "shell":
            try:
                state.script_path = prepare_script(state.cmd)
            except Exception as exc:
                self._feed(state, ("写入临时脚本失败：%s\n" % exc).encode("utf-8"), True)
                state.record.flush()
                self._finish(state, "fail", "写入脚本失败", str(exc))
                return

        body = state.cmd["body"]
        script = state.script_path
        if os.name == "nt":
            spec = {"cwd": effective_cwd, "env": {"PYTHONUNBUFFERED": "1"}}
            if typ == "cmd":
                spec["cmdline"] = 'cmd.exe /c "%s"' % script   # 路径加引号，兼容空格
            elif typ == "shell":
                spec["argv"] = [shutil.which("bash") or shutil.which("sh") or "sh", "-c", body]
            else:
                spec["argv"] = [python_exe(), "-u", script]
            payload = base64.b64encode(
                json.dumps(spec, ensure_ascii=False).encode("utf-8")
            ).decode("ascii")
            pythonw = Path(sys.executable).with_name("pythonw.exe")
            if pythonw.exists():
                state.using_runner = True
                proc.start(str(pythonw), [str(ENTRY_SCRIPT), RUNNER_FLAG, payload])
            else:  # 没有 pythonw 时退回原方式，可能短暂显示控制台
                self._start_direct(state, typ)
        else:
            self._start_direct(state, typ)

    @staticmethod
    def _start_direct(state, typ):
        """无 pythonw 代理时的直接启动（非 Windows 或极端回退）。"""
        proc = state.proc
        script = state.script_path
        if typ == "cmd":
            if os.name == "nt":
                proc.setProgram("cmd.exe")
                proc.setNativeArguments('/c "%s"' % script)
                proc.start()
            else:
                proc.start("sh", [script])
        elif typ == "shell":
            proc.start(shutil.which("bash") or shutil.which("sh") or "sh",
                       ["-c", state.cmd["body"]])
        else:
            proc.start(python_exe(), ["-u", script])

    def _read(self, state, is_error):
        if state.done:
            return
        data = state.proc.readAllStandardError().data() if is_error else state.proc.readAllStandardOutput().data()
        if data:
            self._feed(state, data, is_error)

    def _feed(self, state, data, is_error):
        if state.done or not data:
            return
        # 日志是完整事实：先按原始字节全量解码落盘，UI 1MB 截断只作用于展示层。
        text = state.decoder.decode(data)
        if text:
            self._log_output(state, text, is_error)
        if state.truncated:
            return
        size = len(data)
        if state.total_bytes + size > OUTPUT_LIMIT:
            room = max(0, OUTPUT_LIMIT - state.total_bytes)
            # 独立解码器只消费 UI 前缀，避免污染日志解码器的跨段字节缓冲。
            ui_text = OutputDecoder().decode(data[:room]) if room else ""
            if ui_text:
                state.record.append(ui_text, is_error)
            state.total_bytes = OUTPUT_LIMIT
            state.truncated = True
            state.record.append_system("⚠ 单次运行输出超过 1MB，后续内容已截断（日志仍完整）")
        else:
            state.total_bytes += size
            if text:
                state.record.append(text, is_error)

    def _on_finished(self, state, code):
        if state.done:
            return
        # 快速退出的进程可能在事件循环处理 readyRead 前结束：收尾时再抽干管道
        # 窗口关闭/解释器退出时 C++ 对象可能已析构，这里静默跳过收尾读取
        try:
            stdout_data = state.proc.readAllStandardOutput().data()
            stderr_data = state.proc.readAllStandardError().data()
        except RuntimeError:
            return
        self._feed(state, stdout_data, False)
        self._feed(state, stderr_data, True)
        state.record.flush()
        if state.stop_reason == "interrupted":
            self._finish(state, "warn", "已中断", fmt_elapsed(state.record.elapsed()))
        elif state.stop_reason == "timeout":
            self._finish(state, "warn", "已超时", fmt_elapsed(state.record.elapsed()))
        elif code != 0:
            self._finish(state, "fail", "失败（退出码 %d）" % code, "退出码 %d" % code)
        else:
            # 整段一次执行，退出码 0 即成功；不再逐行续跑。
            self._finish(state, "success", "成功", fmt_elapsed(state.record.elapsed()))

    def _on_error(self, state, error):
        if state.done:
            return
        if error == QProcess.FailedToStart:
            self._feed(state, state.proc.readAllStandardError().data(), True)
            state.record.flush()
            self._finish(state, "fail", "启动失败", "启动失败")

    def _stop(self, state, reason):
        if state.done:
            return
        state.stop_reason = reason
        state.record.set_status("warn", "已中断" if reason == "interrupted" else "已超时")
        if state.timeout_timer:
            state.timeout_timer.stop()
        if state.using_runner:
            # 先让代理进程杀掉真实子进程，再终止代理本身，避免留下孤儿进程
            try:
                state.proc.write(b"K")
                state.proc.waitForBytesWritten(500)
            except Exception:
                pass
        state.proc.terminate()
        # terminate() 后最多 3 秒未退出则 kill()。Windows 控制台进程通常忽略
        # WM_CLOSE，因此兜底 kill 提前到 2.5 秒，留出事件循环/退出收盘的余量，
        # 保证「3 秒内终止」。
        kill_timer = QTimer(self)
        kill_timer.setSingleShot(True)
        kill_timer.setInterval(2500)
        kill_timer.timeout.connect(lambda p=state.proc: p.kill() if p.state() != QProcess.NotRunning else None)
        kill_timer.start()
        state.kill_timer = kill_timer
        self._status(("已请求中断：%s" if reason == "interrupted" else "已超时，正在终止：%s") % state.cmd["alias"])

    def _settle_script(self, state, succeeded):
        """临时脚本生命周期：成功即删；失败/超时/中断保留并给出完整路径供手工复跑。"""
        path = state.script_path
        if not path:
            return
        if succeeded:
            try:
                os.unlink(path)
            except OSError:
                pass
        else:
            state.record.append_system("脚本已保留：%s" % path)
            self._log_note(state, "脚本已保留：%s" % path)

    def _finish(self, state, key, text, detail=""):
        self._flush_log_lines(state)     # 先补齐末行，再写脚本路径与收尾行
        self._settle_script(state, key == "success")
        state.done = True
        for timer in (state.timeout_timer, state.kill_timer, state.elapsed_timer):
            if timer is not None:
                timer.stop()
        record = state.record
        record.set_status(key, text, detail)
        record.set_pid(0)
        record.show_log_link()
        elapsed = record.elapsed()
        mark, rcolor = {"success": ("✓", "#3ddc97"), "fail": ("✗", "#f87171")}.get(
            key, ("⚠", "#f5c04e"))
        record.append_receipt("%s %s · 耗时 %s" % (mark, text, fmt_elapsed(elapsed)), rcolor)
        self._log_finish(state, text, key, elapsed)
        self.last_result[state.cmd["id"]] = {"text": text, "elapsed": elapsed, "key": key}
        # 只有正常结束（非中断、非超时）才累计 usage；失败退出也计一次执行。
        persisted = True
        if state.stop_reason is None:
            self._bump_usage(state.cmd["id"])
            persisted = self._persist()
        states = self.active_by_id.get(state.cmd["id"])
        if states is not None:
            states.discard(state)
            if not states:
                self.active_by_id.pop(state.cmd["id"], None)
        self._refresh_left()
        self._refresh_tag_pills()
        self._refresh_detail_buttons()
        self._refresh_stats()
        if persisted:
            self._status("%s：%s" % (text, state.cmd["alias"]))

    def _trim_records(self):
        while len(self.records) > HISTORY_LIMIT:
            rec = self.records.pop()
            layout = rec.parent().layout() if rec.parent() else None
            if layout is not None:
                layout.removeWidget(rec)
            rec.hide()
            rec.setParent(self)
            rec.deleteLater()

    def _on_primary(self):
        cmd = self._find_command(self.selected_id)
        if cmd is None:
            return
        states = list(self.active_by_id.get(cmd["id"], ()))
        if states:
            for state in states:
                self._stop(state, "interrupted")
        else:
            self.run_command(cmd["id"])


def main():
    rotate_log_if_needed()   # 启动时检查一次；超限则旧文件转 .old，本次从空文件开始
    atexit.register(close_log)
    if os.name == "nt":
        # 从 cmd/终端启动时主动脱离控制台：否则每次子进程启停都会让
        # 那个终端窗口在任务栏/桌面上闪一下，看起来像弹出「python 框」。
        # 本程序是纯 GUI，输出只写到界面，不需要保留控制台。
        try:
            import ctypes
            ctypes.windll.kernel32.FreeConsole()
        except Exception:
            pass
        # 任务栏按钮默认显示 python.exe 自带图标；必须给进程显式注册
        # AppUserModelID，下方 setWindowIcon 设置的图标才会被任务栏采用。
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                "cobyg.desktools.commandmap")
        except Exception:
            pass
    app = QApplication(sys.argv)
    app.setFont(system_font())
    app.setWindowIcon(make_app_icon())
    app.setStyleSheet(QSS)          # 唯一一次全局样式设置
    window = CommandPanel()
    window.show()
    sys.exit(app.exec())
