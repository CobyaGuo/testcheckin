# -*- coding: utf-8 -*-
"""SSHMap：主窗口与四栏界面、导航树、会话编排和启动入口。"""
try:
    from ..common.qss import refresh_style
except ImportError:
    from common.qss import refresh_style
try:
    from ..common.fields import read_json_file
except ImportError:
    from common.fields import read_json_file
from .common import *
from .common import _log_event
from .config import *
from .icons import nav_icon, make_app_icon, section_icon, type_icon
from .theme import QSS, LIGHT_QSS, apply_theme
from .terminal import TerminalView, Session
try:
    from ..common.access import (BASE_SHORTCUTS, HelpDialog, clamp_font_scale,
                                 install_base_shortcuts)
except ImportError:                       # 顶层 sshmap 导入路径
    from common.access import (BASE_SHORTCUTS, HelpDialog, clamp_font_scale,
                               install_base_shortcuts)
from .widgets import ElidedTreeDelegate, FlowLayout, HistoryEdit, HostCard, SessionTab
from .dialogs import (
    BatchDialog, CommandPalette, HostDialog, HostEditDialog,
    NameDescDialog, RiskDialog, SshCommandDialog, SmartDialog, TagManagerDialog,
)
try:
    from ..winapp import rebind_taskbar_icon as _winapp_rebind_icon
    from ..winapp import set_window_hicon as _winapp_set_hicon
except ImportError:                       # 顶层 sshmap 导入路径
    from winapp import rebind_taskbar_icon as _winapp_rebind_icon
    from winapp import set_window_hicon as _winapp_set_hicon

def _safe_set_enabled(edit, enabled):
    """确认期间开关输入入口；桩对象/无控件时静默跳过，不影响高危结算。"""
    setter = getattr(edit, "setEnabled", None)
    if callable(setter):
        setter(bool(enabled))


def _set_risk_entries_enabled(owner, enabled):
    """确认期间统一收口所有发送入口，只留确认条上的按钮可点。

    用模块函数而非实例方法：桩对象直接绑定 _safety_send 时无需额外实现它。
    """
    for name in ("input_edit", "send_btn", "batch_btn", "dock_send_btn"):
        _safe_set_enabled(getattr(owner, name, None), enabled)
    for entry in getattr(owner, "_pill_cache", {}).values():
        for widget in entry[1] + entry[2]:
            _safe_set_enabled(widget, enabled)


def _receipt_wrapper_safe(command):
    """回执包装是否安全：# 注释、行尾续行、未闭合引号都会吃掉 CPE 标记。"""
    text = str(command or "")
    if "\n" in text or "\r" in text or not text.strip():
        return False
    state, i = "out", 0
    while i < len(text):
        ch = text[i]
        if state == "out":
            if ch == "\\":
                i += 2                       # 转义字符不参与引号/注释判定
                continue
            if ch == "'":
                state = "sq"
            elif ch == '"':
                state = "dq"
            elif ch == "#" and (i == 0 or text[i - 1].isspace()):
                return False                 # 行尾注释会把 CPE 整段注释掉
        elif state == "sq":
            if ch == "'":
                state = "out"
        else:                                 # 双引号内只有 \" 与收尾引号有效
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                state = "out"
        i += 1
    if state != "out":
        return False                         # 奇数引号未闭合
    stripped = text.rstrip()
    trailing = len(stripped) - len(stripped.rstrip("\\"))
    return trailing % 2 == 0                 # 奇数个行尾反斜杠 = 续行


class SSHMap(QMainWindow):
    # 帮助对话框展示的产品专属快捷键（与 __init__ 中实际注册项一致）
    EXTRA_SHORTCUTS = (
        ("Ctrl+K", "命令面板"), ("Ctrl+N", "新建会话"),
        ("Ctrl+Shift+C", "新增命令"), ("Ctrl+Shift+T", "标签管理"),
        ("Ctrl+Shift+D", "抽屉开关"),
    )

    def __init__(self):
        super().__init__()
        self.setWindowTitle("SSHMap 控制台")
        # 与 CommandMap/FileMap 一致：窗口自身持有 HICON，不依赖 main() 的全局
        # app.setWindowIcon。绕过 main() 的启动路径也能拿到专用任务栏图标。
        self.setWindowIcon(make_app_icon())
        self.resize(1120, 760)
        self.setMinimumSize(840, 540)
        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)

        self.hosts, host_warnings = load_hosts()
        self.commands, cmd_warnings = load_commands()
        self.settings, setting_warnings = load_settings()
        self.sessions = []                 # 全部活动会话（跨 tab 共享命令）
        self.tabs = {}                     # id(session) -> SessionTab
        self.views = {}                    # id(session) -> TerminalView
        self.active_id = None
        self.search_text = ""
        self.recent_ids = list(self.settings["recent_ids"])  # 最近使用已持久化
        _ui = self.settings.get("ui") if isinstance(self.settings.get("ui"), dict) else {}
        self.ui_theme = _ui.get("theme", "dark") if _ui.get("theme") in ("dark", "light") else "dark"
        self.ui_font_scale = clamp_font_scale(_ui.get("fontScale", 0))
        self.receipt_enabled = bool(self.settings["ui"].get("receipt", False))
        self.pending_receipts = {}           # token -> {session, text, source, sent_at}
        self._batch_receipts = {}            # 批量回执 token -> 主机名（逐台汇总）
        self._status_until = 0.0             # 临时提示到期时间；_tick 不得提前覆盖
        self._nav_fp = None                  # 导航树内容指纹：无变化不重建
        self.pending_risk = None
        self.warnings = host_warnings + cmd_warnings + setting_warnings
        # 派生索引缓存：指纹不变时不重建，避免逐字搜索 O(n²)
        self._visible_cache = None
        self._tag_stats_cache = None
        self._risk_count_cache = None        # 全库高危条数按命令体指纹缓存，不再每秒重算
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.timeout.connect(self._apply_search)
        self._host_filter_timer = QTimer(self)
        self._host_filter_timer.setSingleShot(True)
        self._host_filter_timer.timeout.connect(self._refresh_host_browser)
        self._usage_persist_timer = None    # 命令统计的落盘防抖，按需创建
        self._pending_ratio = None           # 布局比例在 showEvent 后按最终几何应用
        self._nav_scope = {"kind": "all", "key": ""}   # 当前导航筛选范围
        self._host_filter = ""               # 主机列表本地筛选
        self.host_cards = {}                 # host_id -> HostCard（当前可见）
        self._host_card_all = {}             # host_id -> HostCard（全部缓存，过滤只切显隐）
        self._host_card_fp = {}              # host_id -> 内容指纹，主机字段变化才重建卡片
        self._pill_cache = {}                # session_id -> (指纹, 主 pill 列表, 抽屉列表, 文案)
        self._id_index_cache = None          # (命令/主机/会话) id -> 对象，供导航点击 O(1) 定位
        # paramiko 已改为懒加载，启动时不探测；连接失败时会给出明确原因。

        self._build_ui()
        self._build_access_menu()
        self._install_base_shortcuts()
        # 主题 QSS 只在 main() 启动路径应用一次；直接构造窗口不额外挂全局样式。
        self._restore_layout()
        self._refresh_pills()
        self._refresh_dock()
        self._rebuild_nav()
        self._refresh_host_browser()
        self._tick()

        self.clock = QTimer(self)
        self.clock.timeout.connect(self._tick)
        self.clock.start(1000)
        self.idle_check = QTimer(self)
        self.idle_check.timeout.connect(self._check_idle)
        self.idle_check.start(10000)
        # 本地兜底：远端不回 CPE 时也要结算 token，绝不让标记永久悬挂。
        self._receipt_timer = QTimer(self)
        self._receipt_timer.timeout.connect(self._check_receipt_timeouts)
        self._receipt_timer.start(1000)
        shortcuts = (
            # F1 / Ctrl+F / Ctrl+= / Ctrl+- / Ctrl+0 由 _install_base_shortcuts 统一注册
            ("Ctrl+K", self._open_palette),
            ("Ctrl+N", self._new_session_dialog), ("Ctrl+Shift+C", self._add_command),
            ("Ctrl+Shift+T", self._manage_tags),
            ("Ctrl+Shift+D", self._toggle_drawer), ("Esc", self._cancel_risk),
        )
        for key, slot in shortcuts:
            shortcut = QShortcut(QKeySequence(key), self)
            shortcut.activated.connect(slot)
        if self.warnings:
            preview = "；".join(self.warnings[:2]) + ("…" if len(self.warnings) > 2 else "")
            self._status("配置容错：%d 处（%s）" % (len(self.warnings), preview), 15000)

    RECEIPT_TIMEOUT = 120                  # 回执本地兜底超时（秒）

    def _status(self, text, ms=5000):
        """临时提示：存活 ms 毫秒，期间 _tick 的常驻状态不得覆盖。"""
        self.status_bar.showMessage(text, ms)
        self._status_until = time.monotonic() + max(0, ms) / 1000.0

    def _persistent_status(self, text):
        """常驻状态：仅在没有未到期临时提示时才写状态栏。"""
        if time.monotonic() < getattr(self, "_status_until", 0):
            return
        self.status_bar.showMessage(text)

    # ---------------- 产品内帮助 / 可访问性 ----------------
    def _build_access_menu(self):
        """三产品一致的「视图（字体/主题）」与「帮助 / 关于」入口。"""
        mb = self.menuBar()
        view = mb.addMenu("视图")
        font_menu = view.addMenu("字体缩放")
        font_menu.addAction("放大\tCtrl+=", self.zoom_in)
        font_menu.addAction("缩小\tCtrl+-", self.zoom_out)
        font_menu.addAction("恢复默认\tCtrl+0", self.reset_zoom)
        theme_menu = view.addMenu("主题")
        theme_menu.addAction("深色", lambda: self.set_theme("dark"))
        theme_menu.addAction("浅色（米灰）", lambda: self.set_theme("light"))
        help_menu = mb.addMenu("帮助")
        help_menu.addAction("帮助 / 关于（F1）", self.show_help)
        help_menu.addAction("快速上手（三个技巧）", self.show_onboarding)
        help_menu.addSeparator()
        help_menu.addAction("导出 Markdown…", lambda _checked=False: self._export_document(fmt="md"))
        help_menu.addAction("导出 HTML（单文件）…", lambda _checked=False: self._export_document(fmt="html"))
        help_menu.addSeparator()
        help_menu.addAction("关于 SSHMap", self.show_about)

    def _install_base_shortcuts(self):
        install_base_shortcuts(self, {
            "F1": self.show_help,
            "Ctrl+F": self._find_in_terminal,
            "Ctrl+=": self.zoom_in,
            "Ctrl+-": self.zoom_out,
            "Ctrl+0": self.reset_zoom,
        })

    def show_help(self):
        dialog = HelpDialog(self, "SSHMap", self.EXTRA_SHORTCUTS)
        dialog.exec()

    def show_onboarding(self):
        """随时可重看的三技巧提示（与 FileMap / CommandMap 帮助菜单对齐）。"""
        QMessageBox.information(
            self, "SSHMap — 快速上手",
            "① 建会话：左侧「新建会话」选主机，会话卡片点状态灯重连、× 关闭；"
            "右侧终端支持 SGR 颜色、\\r 覆盖与清屏。\n\n"
            "② 快捷命令：底部抽屉放常用命令，Ctrl+K 打开命令面板；"
            "高危命令会先弹闸门确认，回执标记自动结算。\n\n"
            "③ 搜索与范围：Ctrl+F 聚焦搜索框，左栏 chip / 导航树限定范围；"
            "收藏集、智能文件夹与标签统计都挂在左树，单击即可筛选。")

    def show_about(self):
        """菜单可见的「关于 SSHMap」入口（与另两款同款的别名式实现）。"""
        self.show_help()

    def set_theme(self, name):
        if name not in ("dark", "light"):
            return
        self.ui_theme = name
        self._persist_access_state()
        apply_theme(QApplication.instance(), name, self.ui_font_scale)
        self._refresh_theme_icons()

    def _refresh_theme_icons(self):
        """切主题后清公共类型图标缓存并重建左树，已 setIcon 的项不会自动换图。"""
        try:
            from ..common.icons import clear_type_icon_cache
        except ImportError:
            from common.icons import clear_type_icon_cache
        clear_type_icon_cache()
        if hasattr(self, "nav_tree"):
            self._rebuild_nav()

    def zoom_in(self):
        self._set_font_scale(self.ui_font_scale + 1)

    def zoom_out(self):
        self._set_font_scale(self.ui_font_scale - 1)

    def reset_zoom(self):
        self._set_font_scale(0)

    def _set_font_scale(self, value):
        """统一字体档位；同步作用到当前终端（与既有缩放行为一致）。"""
        old = self.ui_font_scale
        self.ui_font_scale = clamp_font_scale(value)
        delta = self.ui_font_scale - old
        session = self._active_session()
        if delta and session is not None and id(session) in self.views:
            self.views[id(session)].apply_zoom(delta)
        self._persist_access_state()
        apply_theme(QApplication.instance(), self.ui_theme, self.ui_font_scale)
        self._status("界面字体档位：%+d" % self.ui_font_scale)

    def _persist_access_state(self):
        ui = self.settings.get("ui") if isinstance(self.settings.get("ui"), dict) else {}
        ui["theme"] = self.ui_theme
        ui["fontScale"] = self.ui_font_scale
        self.settings["ui"] = ui
        self._persist_settings()

    # ---------------- 构建界面 ----------------
    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # 1) 顶部应用栏
        appbar = QFrame()
        appbar.setObjectName("appbar")
        app_row = QHBoxLayout(appbar)
        app_row.setContentsMargins(14, 8, 14, 8)
        app_row.setSpacing(10)
        self.app_dot = QLabel()
        self.app_dot.setObjectName("appDot")
        app_title = QLabel("SSHMap 控制台")
        app_title.setObjectName("appTitle")
        self.app_summary = QLabel("0 个会话 · 0 台已连接")
        self.app_summary.setObjectName("appSummary")
        self.overview_label = QLabel("0/0 在线")
        self.overview_label.setObjectName("field")
        batch = QPushButton("批量…")
        self.batch_btn = batch
        batch.setProperty("role", "pill")
        batch.setCursor(Qt.PointingHandCursor)
        batch.setToolTip("把只读命令扇出到多台已连接会话")
        batch.clicked.connect(self._open_batch)
        new_session = QPushButton("＋ 新连接")
        new_session.setProperty("role", "pill")
        new_session.setCursor(Qt.PointingHandCursor)
        new_session.setToolTip("从主机库选择主机（Ctrl+N）")
        new_session.clicked.connect(self._new_session_dialog)
        manage_btn = QPushButton("管理")
        manage_btn.setProperty("role", "pill")
        manage_btn.setCursor(Qt.PointingHandCursor)
        manage_btn.setIcon(nav_icon("hosts", 14))
        manage_btn.setToolTip("主机与快捷命令管理")
        manage_btn.clicked.connect(self._toggle_dock)
        self.host_pane_btn = QPushButton("主机栏")
        self.host_pane_btn.setProperty("role", "pill")
        self.host_pane_btn.setCheckable(True)
        self.host_pane_btn.setCursor(Qt.PointingHandCursor)
        self.host_pane_btn.setIcon(nav_icon("hosts", 14))
        self.host_pane_btn.setToolTip("显示/隐藏 SSH 主机列表栏")
        self.host_pane_btn.toggled.connect(self._on_host_pane)
        self.detail_pane_btn = QPushButton("详情栏")
        self.detail_pane_btn.setProperty("role", "pill")
        self.detail_pane_btn.setCheckable(True)
        self.detail_pane_btn.setCursor(Qt.PointingHandCursor)
        self.detail_pane_btn.setIcon(nav_icon("stats", 14))
        self.detail_pane_btn.setToolTip("显示/隐藏上下文详情栏（含全库总览）")
        self.detail_pane_btn.toggled.connect(self._on_detail_pane)
        app_row.addWidget(self.app_dot)
        app_row.addWidget(app_title)
        app_row.addWidget(self.app_summary)
        app_row.addStretch(1)
        app_row.addWidget(self.overview_label)
        app_row.addWidget(batch)
        app_row.addWidget(new_session)
        app_row.addWidget(self.host_pane_btn)
        app_row.addWidget(self.detail_pane_btn)
        app_row.addWidget(manage_btn)
        root.addWidget(appbar)

        # 2) 四栏主体：左导航树 / SSH 主机列表 / 终端工作区 / 右上下文详情
        self.main_split = QSplitter(Qt.Horizontal)
        self.main_split.setObjectName("mainSplit")
        self.main_split.setChildrenCollapsible(False)
        root.addWidget(self.main_split, 1)

        # ---- 左栏：搜索 + scope + 导航树 + 会话卡 + 底部动作 ----
        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setMinimumWidth(NAV_MIN_WIDTH)   # 长名字只省略，不把左栏顶宽
        self.main_split.addWidget(sidebar)
        side_col = QVBoxLayout(sidebar)
        side_col.setContentsMargins(10, 10, 10, 10)
        side_col.setSpacing(7)
        self.search_edit = QLineEdit()
        self.search_edit.setObjectName("search")
        self.search_edit.setPlaceholderText("搜索别名 / 命令体 / 主机 / 标签…")
        self.search_edit.setToolTip("多关键词空格分隔（AND）；匹配别名/命令体/备注/标签/主机")
        self.search_edit.textChanged.connect(self._on_search)
        side_col.addWidget(self.search_edit)
        scope_row = QHBoxLayout()
        scope_row.setSpacing(3)
        self.scope_buttons = {}
        for key, label, kind in (
            ("all", "全部", "commands"), ("frequent", "常用", "frequent"),
            ("recent", "最近", "recent"), ("sets", "收藏", "sets"),
            ("smarts", "智能", "smarts"), ("tags", "标签", "tags"),
            ("hosts", "主机", "hosts"),
        ):
            btn = QPushButton(label)
            btn.setObjectName("scopeChip")
            btn.setCheckable(True)
            btn.setChecked(key == "all")
            btn.setProperty("active", key == "all")
            btn.setCursor(Qt.PointingHandCursor)
            btn.setToolTip("按「%s」范围筛选命令" % label)
            btn.clicked.connect(lambda checked=False, k=key: self._on_scope(k))
            self.scope_buttons[key] = btn
            scope_row.addWidget(btn)
        side_col.addLayout(scope_row)

        nav_hint = QLabel("点节点筛选 · 三角形展开/折叠 · 中栏双击连接")
        nav_hint.setObjectName("muted")
        nav_hint.setWordWrap(True)
        side_col.addWidget(nav_hint)

        self.nav_tree = QTreeWidget()
        self.nav_tree.setObjectName("navTree")
        self.nav_tree.setHeaderHidden(True)
        self.nav_tree.setIndentation(NAV_INDENT)         # 原生 chevron + 层级缩进，同 CommandMap/FileMap
        self.nav_tree.setIconSize(QSize(16, 16))
        # 长命令名交给绘制委托省略：树自身的 sizeHint 不再参与 splitter 宽度分配
        self.nav_tree.setItemDelegate(ElidedTreeDelegate(self.nav_tree))
        self.nav_tree.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.nav_tree.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        self.nav_tree.setMouseTracking(True)
        self.nav_tree.setSelectionMode(QAbstractItemView.SingleSelection)
        self.nav_tree.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.nav_tree.setRootIsDecorated(True)
        self.nav_tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.nav_tree.customContextMenuRequested.connect(self._on_nav_menu)
        self.nav_tree.currentItemChanged.connect(self._on_nav_changed)
        self.nav_tree.itemExpanded.connect(self._on_nav_expanded)
        self.nav_tree.itemCollapsed.connect(self._on_nav_collapsed)
        side_col.addWidget(self.nav_tree, 1)

        # 会话卡列表（保留 tabs_layout 供测试与 session tab 使用）
        side_head = QLabel("活动会话")
        side_head.setObjectName("sideHeader")
        side_col.addWidget(side_head)
        card_scroll = QScrollArea()
        card_scroll.setWidgetResizable(True)
        card_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        card_scroll.setMaximumHeight(220)
        card_host = QWidget()
        card_host.setProperty("role", "transparent")
        refresh_style(card_host)
        self.tabs_layout = QVBoxLayout(card_host)
        self.tabs_layout.setContentsMargins(0, 0, 0, 0)
        self.tabs_layout.setSpacing(7)
        self.tabs_layout.addStretch(1)
        card_scroll.setWidget(card_host)
        side_col.addWidget(card_scroll)
        self.sidebar_tags_layout = QVBoxLayout()   # 兼容旧接口：标签筛选已并入导航树
        side_col.addLayout(self.sidebar_tags_layout)

        side_actions = QGridLayout()
        side_actions.setSpacing(5)
        for idx, (label, icon_kind, tip, slot) in enumerate((
            ("新建会话", "new", "Ctrl+N：从主机库新建连接", self._new_session_dialog),
            ("新建命令", "commands", "Ctrl+Shift+C：新增快捷命令", self._add_command),
            ("标签管理", "tags", "新建/编辑标签，所有编辑框共用同一标签库", self._manage_tags),
            ("总览", "stats", "全库总览统计（与选中项无关）", self._show_stats),
        )):
            btn = QPushButton(label)
            btn.setProperty("role", "pill")
            btn.setIcon(nav_icon(icon_kind, 14))
            btn.setCursor(Qt.PointingHandCursor)
            btn.setToolTip(tip)
            btn.clicked.connect(slot)
            side_actions.addWidget(btn, idx // 2, idx % 2)
        side_col.addLayout(side_actions)

        # ---- 第二栏：SSH 主机列表（CommandMap 中间栏同款卡片流） ----
        browser = QFrame()
        browser.setObjectName("hostBrowser")
        self.main_split.addWidget(browser)
        browser_col = QVBoxLayout(browser)
        browser_col.setContentsMargins(10, 10, 10, 10)
        browser_col.setSpacing(7)
        browser_head = QHBoxLayout()
        browser_title = QLabel("SSH 主机")
        browser_title.setObjectName("sideHeader")
        self.host_count_label = QLabel("0 台")
        self.host_count_label.setObjectName("muted")
        browser_head.addWidget(browser_title)
        browser_head.addWidget(self.host_count_label)
        browser_head.addStretch(1)
        add_host = QPushButton("＋ 新建")
        add_host.setProperty("role", "pill")
        add_host.setCursor(Qt.PointingHandCursor)
        add_host.setIcon(nav_icon("new", 13))
        add_host.setToolTip("新建主机配置")
        add_host.clicked.connect(self._new_host)
        browser_head.addWidget(add_host)
        browser_col.addLayout(browser_head)
        self.host_filter_edit = QLineEdit()
        self.host_filter_edit.setObjectName("search")
        self.host_filter_edit.setPlaceholderText("筛选：名称 / 地址 / 环境 / 标签")
        self.host_filter_edit.setToolTip("按名称、地址、用户名、环境或标签过滤主机（即时生效）")
        self.host_filter_edit.textChanged.connect(self._on_host_filter)
        browser_col.addWidget(self.host_filter_edit)
        self.host_scroll = QScrollArea()
        self.host_scroll.setWidgetResizable(True)
        self.host_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        host_host = QWidget()
        host_host.setProperty("role", "transparent")
        refresh_style(host_host)
        self.host_cards_layout = QVBoxLayout(host_host)
        self.host_cards_layout.setContentsMargins(0, 0, 0, 0)
        self.host_cards_layout.setSpacing(7)
        self.host_cards_layout.addStretch(1)
        self.host_scroll.setWidget(host_host)
        browser_col.addWidget(self.host_scroll, 1)

        # ---- 第三栏：终端工作区 ----
        right = QWidget()
        right_col = QVBoxLayout(right)
        right_col.setContentsMargins(0, 0, 0, 0)
        right_col.setSpacing(0)
        self.main_split.addWidget(right)

        header = QFrame()
        header.setObjectName("sessionHeader")
        head_row = QHBoxLayout(header)
        head_row.setContentsMargins(16, 8, 12, 8)
        head_row.setSpacing(10)
        self.header_dot = QLabel()
        self.header_dot.setObjectName("dot")
        self.header_name = QLabel("未连接")
        self.header_name.setObjectName("headerName")
        self.header_meta = QLabel("点击「＋ 新连接」开始")
        self.header_meta.setObjectName("headerMeta")
        head_row.addWidget(self.header_dot)
        head_row.addWidget(self.header_name)
        head_row.addWidget(self.header_meta)
        head_row.addStretch(1)
        vt_hint = QLabel("简化终端 · 全屏程序请用「外部终端」")
        vt_hint.setObjectName("muted")
        vt_hint.setToolTip(
            "内置终端是简化 VT：支持颜色与行覆盖，不支持光标定位/备用屏。\n"
            "vim、top、htop 等全屏程序可能花屏，请点「外部终端」用系统 ssh 打开完整终端。")
        head_row.addWidget(vt_hint)
        for label, icon_kind, tip, slot, tone in (
            ("查找", "tags", "Ctrl+F 在当前会话输出中查找", self._find_in_terminal, ""),
            ("导出", "fill", "导出当前会话输出（导出前提示脱敏）", self._export_terminal, ""),
            ("续期", "recent", "重置空闲计时，避免长任务被掐断", self._keep_alive, ""),
            ("外部终端", "hosts", "用系统 ssh 客户端打开完整终端", self._open_external_terminal, ""),
            ("断开", "risk", "断开当前会话（可点击状态灯重连）", self._disconnect_active, "danger"),
        ):
            btn = QPushButton(label)
            btn.setProperty("role", "link")
            if tone:
                btn.setProperty("tone", tone)
            btn.setIcon(nav_icon(icon_kind, 14))
            btn.setCursor(Qt.PointingHandCursor)
            btn.setToolTip(tip)
            btn.clicked.connect(slot)
            head_row.addWidget(btn)
        right_col.addWidget(header)

        # 多会话标签页：每个 SSH 连接一个 tab，点标签切换、× 关闭
        self.session_bar = QTabBar()
        self.session_bar.setObjectName("sessionBar")
        self.session_bar.setTabsClosable(True)
        self.session_bar.setExpanding(False)
        self.session_bar.setMovable(False)
        self.session_bar.setToolTip("每个 SSH 连接一个标签；点击切换，× 关闭")
        self.session_bar.currentChanged.connect(self._on_tab_changed)
        self.session_bar.tabCloseRequested.connect(self._on_tab_close_requested)
        self.session_bar.hide()
        right_col.addWidget(self.session_bar)
        self._tab_ids = []

        self.stack = QStackedWidget()
        right_col.addWidget(self.stack, 1)
        empty = QLabel("点击「＋ 新连接」连接远程主机\n快捷命令会自动发送到当前活动会话")
        empty.setAlignment(Qt.AlignCenter)
        empty.setObjectName("muted")
        self.empty_index = self.stack.addWidget(empty)
        self.stack.setCurrentIndex(self.empty_index)

        drawer = QFrame()
        drawer.setObjectName("drawer")
        drawer_row = QHBoxLayout(drawer)
        drawer_row.setContentsMargins(16, 6, 12, 6)
        drawer_row.setSpacing(8)
        drawer_label = QLabel("快捷命令")
        drawer_label.setObjectName("quickLabel")
        drawer_row.addWidget(drawer_label)
        # 折叠态也用 FlowLayout 自动换行：命令再多也不会挤成一条长横条
        self.drawer_pills_host = QWidget()
        self.drawer_pills_host.setProperty("role", "transparent")
        refresh_style(self.drawer_pills_host)
        self.drawer_pills_layout = FlowLayout(self.drawer_pills_host, spacing=5)
        drawer_strip = QScrollArea()
        drawer_strip.setObjectName("quickStrip")
        drawer_strip.setWidgetResizable(True)
        drawer_strip.setFixedHeight(54)
        drawer_strip.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        drawer_strip.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        drawer_strip.setWidget(self.drawer_pills_host)
        self.drawer_strip = drawer_strip
        drawer_row.addWidget(drawer_strip, 1)
        add_quick = QPushButton("＋ 快捷命令")
        add_quick.setProperty("role", "pill")
        add_quick.setCursor(Qt.PointingHandCursor)
        add_quick.setToolTip("新建快捷命令（Ctrl+Shift+C）")
        add_quick.clicked.connect(self._add_command)
        drawer_row.addWidget(add_quick)
        self.drawer_toggle = QPushButton("▾ 展开")
        self.drawer_toggle.setProperty("role", "link")
        self.drawer_toggle.setCursor(Qt.PointingHandCursor)
        self.drawer_toggle.setToolTip("展开全部命令（Ctrl+Shift+D）")
        self.drawer_toggle.clicked.connect(self._toggle_drawer)
        drawer_row.addWidget(self.drawer_toggle)
        right_col.addWidget(drawer)

        self.drawer_panel = QFrame()
        self.drawer_panel.setObjectName("drawerPanel")
        panel_col = QVBoxLayout(self.drawer_panel)
        panel_col.setContentsMargins(16, 8, 16, 10)
        panel_col.setSpacing(7)
        palette_btn = QPushButton("命令面板 Ctrl+K")
        palette_btn.setProperty("role", "pill")
        palette_btn.setCursor(Qt.PointingHandCursor)
        palette_btn.setToolTip("Ctrl+K：搜别名/命令体/最近使用/收藏")
        palette_btn.clicked.connect(self._open_palette)
        panel_col.addWidget(palette_btn, 0, Qt.AlignRight)
        pill_scroll = QScrollArea()
        pill_scroll.setWidgetResizable(True)
        pill_scroll.setMinimumHeight(110)
        pill_scroll.setMaximumHeight(220)
        pill_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)   # 由 FlowLayout 换行，杜绝横向长条
        pill_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.pill_scroll = pill_scroll
        self.pill_host = QWidget()
        self.pill_host.setProperty("role", "transparent")
        refresh_style(self.pill_host)
        self.pills_layout = FlowLayout(self.pill_host)
        pill_scroll.setWidget(self.pill_host)
        panel_col.addWidget(pill_scroll)
        self.drawer_panel.hide()
        right_col.addWidget(self.drawer_panel)

        input_bar = QFrame()
        input_bar.setObjectName("inputBar")
        input_col = QVBoxLayout(input_bar)
        input_col.setContentsMargins(16, 10, 16, 10)
        input_col.setSpacing(6)
        input_row = QHBoxLayout()
        input_row.setSpacing(10)
        self.prompt_label = QLabel("$ ")
        self.prompt_label.setObjectName("prompt")
        self.prompt_label.setFont(QFont("Consolas", 10))
        self.input_edit = HistoryEdit()
        self.input_edit.setObjectName("input")
        self.input_edit.setPlaceholderText("输入命令，回车发送 · Shift+Enter 换行编辑")
        self.input_edit.setToolTip("回车发送；Shift+Enter 换行；↑/↓ 翻历史（多行时 Ctrl+↑/↓）")
        self.input_edit.returnPressed.connect(self._send_typed)
        send_btn = QPushButton("发送")
        self.send_btn = send_btn
        send_btn.setProperty("role", "primary")
        send_btn.setIcon(nav_icon("send", 14))
        send_btn.clicked.connect(self._send_typed)
        input_row.addWidget(self.prompt_label)
        input_row.addWidget(self.input_edit, 1)
        input_row.addWidget(send_btn)
        input_col.addLayout(input_row)

        hint_row = QHBoxLayout()
        hint_row.setSpacing(8)
        self.risk_hint = QLabel("")
        self.risk_hint.setObjectName("riskHint")
        self.target_chip = QLabel("→ 未连接")
        self.target_chip.setObjectName("targetChip")
        self.target_chip.setToolTip("当前命令发送目标；未连接时请先点「＋ 新连接」")
        self.pin_btn = QPushButton("钉住")
        self.pin_btn.setCheckable(True)
        self.pin_btn.setProperty("role", "pin")
        self.pin_btn.setToolTip("钉住后该会话豁免空闲自动断开")
        self.pin_btn.setEnabled(False)
        self.pin_btn.toggled.connect(self._toggle_pin)
        self.receipt_cb = QCheckBox("执行回执")
        self.receipt_cb.setToolTip("开启后给单行命令加退出码/耗时标记")
        self.receipt_cb.setChecked(self.receipt_enabled)
        self.receipt_cb.toggled.connect(self._toggle_receipt)
        hint_row.addWidget(self.risk_hint)
        hint_row.addStretch(1)
        for label, tip, slot, tone in (
            ("⌃C 中断", "发送 \x03 终止远端前台进程", lambda: self._send_control("\x03", "Ctrl+C"), ""),
            ("Ctrl+D", "发送 \x04 会退出 shell，需确认", self._ctrl_d_clicked, "danger"),
            ("Tab 补全", "发送 \t 补全", lambda: self._send_control("\t", "Tab"), ""),
            ("清屏", "只清本地显示区", self._clear_display, ""),
        ):
            btn = QPushButton(label)
            btn.setProperty("role", "link")
            if tone:
                btn.setProperty("tone", tone)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setToolTip(tip)
            btn.clicked.connect(slot)
            hint_row.addWidget(btn)
        hint_row.addWidget(self.target_chip)
        hint_row.addWidget(self.pin_btn)
        hint_row.addWidget(self.receipt_cb)
        input_col.addLayout(hint_row)
        right_col.addWidget(input_bar)

        self.safety_bar = QFrame()
        self.safety_bar.setObjectName("safetyBar")
        safety_row = QHBoxLayout(self.safety_bar)
        safety_row.setContentsMargins(16, 6, 16, 6)
        self.safety_text = QLabel("")
        self.safety_text.setObjectName("safetyText")
        risk_fill = QPushButton("仅填入")
        risk_fill.clicked.connect(self._safety_fill)
        risk_send = QPushButton("确认执行")
        self.risk_send_btn = risk_send
        risk_send.setProperty("role", "danger")
        risk_send.clicked.connect(self._safety_send)
        risk_cancel = QPushButton("取消")
        risk_cancel.clicked.connect(self._safety_cancel)
        self.safety_confirm = QCheckBox("确认生产环境")
        self.safety_confirm.hide()
        self.safety_confirm.stateChanged.connect(
            lambda: risk_send.setEnabled(not self.safety_confirm.isVisible()
                                         or self.safety_confirm.isChecked()))
        safety_row.addWidget(self.safety_text, 1)
        safety_row.addWidget(self.safety_confirm)
        for btn in (risk_fill, risk_send, risk_cancel):
            btn.setCursor(Qt.PointingHandCursor)
            safety_row.addWidget(btn)
        self.safety_bar.hide()
        right_col.addWidget(self.safety_bar)

        # ---- 右栏：上下文详情（统计 / 会话 / 命令 / 主机） ----
        detail = QFrame()
        detail.setObjectName("detail")
        self.main_split.addWidget(detail)
        detail_col = QVBoxLayout(detail)
        detail_col.setContentsMargins(12, 10, 12, 10)
        detail_col.setSpacing(8)
        detail_head_row = QHBoxLayout()
        self.detail_head = QLabel("详情")
        self.detail_head.setObjectName("sideHeader")
        detail_close = QPushButton("×")
        detail_close.setProperty("role", "mini")
        detail_close.setCursor(Qt.PointingHandCursor)
        detail_close.setToolTip("隐藏详情栏（顶部「详情栏」可重新打开）")
        detail_close.clicked.connect(lambda: self._on_detail_pane(False))
        detail_head_row.addWidget(self.detail_head, 1)
        detail_head_row.addWidget(detail_close)
        detail_col.addLayout(detail_head_row)
        self.detail_stack = QStackedWidget()
        detail_col.addWidget(self.detail_stack, 1)
        self.detail_placeholder = QLabel("在左侧导航树中选择命令、主机或会话\n查看描述、元信息与快捷操作。")
        self.detail_placeholder.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.detail_placeholder.setObjectName("muted")
        self.detail_placeholder.setWordWrap(True)
        self.detail_index = {}
        self.detail_index["empty"] = self.detail_stack.addWidget(self.detail_placeholder)
        self.stats_page = self._build_stats_page()
        self.detail_index[VIEW_STATS] = self.detail_stack.addWidget(self.stats_page)
        self.detail_stack.setCurrentIndex(self.detail_index["empty"])

        self._build_dock()

    # ---------------- 总览统计 / 布局持久化 ----------------
    def _build_stats_page(self):
        """全库总览：每格 tooltip 明确口径，与选中项无关。"""
        page = QScrollArea()
        page.setWidgetResizable(True)
        host = QWidget()
        col = QVBoxLayout(host)
        col.setContentsMargins(4, 4, 4, 4)
        col.setSpacing(9)
        stats_head = QHBoxLayout()
        hint = QLabel("全库总览（统计所有主机/命令/会话，与选中项无关）")
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        stats_head.addWidget(hint, 1)
        close_btn = QPushButton("× 关闭")
        close_btn.setProperty("role", "pill")
        close_btn.setCursor(Qt.PointingHandCursor)
        close_btn.setToolTip("关闭全库总览，返回详情空页（左栏「总览」可再次打开）")
        close_btn.clicked.connect(self._close_stats)
        stats_head.addWidget(close_btn)
        col.addLayout(stats_head)
        self.stat_labels = {}
        specs = (
            ("commands", "快捷命令", "全库口径：命令库全部条目，不受搜索/导航筛选影响"),
            ("hosts", "主机配置", "全库口径：主机库全部条目（含未连接的）"),
            ("sessions", "活动会话", "全库口径：当前打开的全部会话 tab"),
            ("online", "在线会话", "全库口径：状态为 connected 的会话数"),
            ("tags", "标签种类", "全库口径：主机与命令标签的并集（含层级父标签）"),
            ("sets", "收藏集", "全库口径：全部收藏集（含子集合）"),
            ("smarts", "智能视图", "全库口径：全部智能视图规则"),
            ("risk", "高危命令", "全库口径：命令体命中高危词表的条目数"),
            ("usage", "累计发送", "全库口径：命令库中所有命令的累计使用次数"),
            ("recent", "最近使用", "全库口径：持久化的最近使用命令数"),
        )
        grid = QGridLayout()
        grid.setSpacing(8)
        for idx, (key, title, tip) in enumerate(specs):
            cell = QFrame()
            cell.setObjectName("card")
            cell.setToolTip(tip)
            ccol = QVBoxLayout(cell)
            ccol.setContentsMargins(12, 9, 12, 9)
            ccol.setSpacing(3)
            cap = QLabel(title)
            cap.setObjectName("muted")
            num = QLabel("0")
            num.setObjectName("statNum")
            ccol.addWidget(num)
            ccol.addWidget(cap)
            self.stat_labels[key] = num
            grid.addWidget(cell, idx // 2, idx % 2)
        col.addLayout(grid)
        col.addStretch(1)
        page.setWidget(host)
        return page

    def _risk_count(self):
        """全库高危条数只在命令体变化时重新解析；_tick 每秒直接读缓存。"""
        fp = tuple(str(c.get("body", "")) for c in self.commands)
        if self._risk_count_cache is None or self._risk_count_cache[0] != fp:
            self._risk_count_cache = (fp, sum(1 for c in self.commands
                                              if risk_labels(c.get("body", ""))))
        return self._risk_count_cache[1]

    def _refresh_stats(self):
        pairs = (
            ("commands", len(self.commands)), ("hosts", len(self.hosts)),
            ("sessions", len(self.sessions)),
            ("online", sum(1 for s in self.sessions if s.state == "connected")),
            ("tags", len(self._tag_stats())),
            ("sets", len(all_sets(self.settings))),
            ("smarts", len(self.settings["smarts"])),
            ("risk", self._risk_count()),
            ("usage", sum(int(v.get("count", 0)) for v in self.settings["usage"].values()
                          if isinstance(v, dict))),
            ("recent", len(self.recent_ids)),
        )
        for key, value in pairs:
            label = self.stat_labels.get(key)
            if label is not None:
                label.setText(str(value))

    def _show_stats(self):
        if not self.detail_pane_btn.isChecked():
            self.detail_pane_btn.setChecked(True)
        self._refresh_stats()
        self.detail_head.setText("全库总览")
        self.detail_stack.setCurrentIndex(self.detail_index[VIEW_STATS])

    def _close_stats(self):
        """关闭全库总览：回到详情空页；左栏「总览」/顶部详情栏可随时重新打开。"""
        if self.detail_stack.currentIndex() == self.detail_index.get(VIEW_STATS):
            self.detail_stack.setCurrentIndex(self.detail_index["empty"])
            self.detail_head.setText("详情")
            self._status("已关闭全库总览（左栏「总览」可重新打开）", 3000)

    # ---------------- SSH 主机列表栏 ----------------
    @staticmethod
    def _sync_toggle(btn, on):
        if btn.isChecked() != bool(on):
            btn.blockSignals(True)
            btn.setChecked(bool(on))
            btn.blockSignals(False)

    def _host_state(self, host):
        for session in self.sessions:
            if session.host.get("id") == host.get("id"):
                return session.state
        return "disconnected"

    def _on_host_filter(self, text):
        # 输入即时只做缓存卡片的显隐（不建卡、不重排），重活交给短防抖。
        self._host_filter = text.strip().lower()
        self._filter_cached_host_cards()
        self._host_filter_timer.start(SEARCH_DEBOUNCE_MS)

    def _host_matches_filter(self, host, words):
        hay = " ".join(str(v) for v in (
            host.get("name", ""), host.get("host", ""), host.get("user", ""),
            host.get("env", ""), " ".join(host.get("tags", [])),
            host.get("note", ""))).lower()
        return not words or all(w in hay for w in words)

    def _visible_host_ids(self):
        words = self._host_filter.split()
        return {h.get("id", "") for h in self._visible_hosts()
                if self._host_matches_filter(h, words)}

    def _filter_cached_host_cards(self):
        """过滤命中项只切显隐；卡片本体和信号连接保持复用。"""
        wanted = self._visible_host_ids()
        for hid, card in self._host_card_all.items():
            card.setVisible(hid in wanted)
        self.host_cards = {hid: card for hid, card in self._host_card_all.items()
                           if hid in wanted}
        self.host_count_label.setText("%d/%d 台" % (len(wanted), len(self.hosts)))

    @staticmethod
    def _host_card_fingerprint(host):
        return tuple(str(host.get(k, "")) for k in ("id", "name", "user", "host", "port", "env", "note")) + (
            tuple(host.get("tags", [])),)

    def _detach_host_card(self, card):
        layout = self.host_cards_layout
        for i in range(layout.count()):
            item = layout.itemAt(i)
            if item.widget() is card:
                layout.takeAt(i)
                break
        card.hide()
        card.setParent(None)
        card.deleteLater()

    def _visible_hosts(self):
        """主机列表与左树范围同口径：标签/收藏集/环境/单主机按成员过滤；
        命令类范围（常用、最近、智能视图、全部命令）不改动主机列表。"""
        kind, key = self._nav_scope.get("kind"), self._nav_scope.get("key")
        if kind == "tag":
            return [h for h in self.hosts
                    if any(tag_prefix_match(t, key) for t in h.get("tags", []))]
        if kind == "tags":
            return [h for h in self.hosts if h.get("tags")]
        if kind in ("set", "sets"):
            sets = all_sets(self.settings)
            targets = [key] if kind == "set" else [st.get("id", "") for st in sets]
            pairs = [p for sid in targets for p in set_member_ids(sets, sid)]
            ids = {hid for k, hid in pairs if k == "host"}
            return [h for h in self.hosts if h.get("id") in ids]
        if kind == "env":
            return [h for h in self.hosts if h.get("env", "") == key]
        if kind == "host":
            return [h for h in self.hosts if h.get("id") == key]
        if kind == "sessions":
            # 左树「活动会话」分区：只显示当前有会话的主机；没有会话就是空，
            # 不能回退到全库（与三模块「选中范围即列表口径」一致）。选中单个
            # 会话节点时 key 为该会话主机 id，只显示这一台。
            ids = {s.host.get("id") for s in self.sessions}
            if key:
                ids = {hid for hid in ids if hid == key}
            return [h for h in self.hosts if h.get("id") in ids]
        return list(self.hosts)

    def _refresh_host_browser(self):
        """主机列表增量刷新：范围/过滤只切显隐，卡片按 host_id 缓存复用。"""
        if not hasattr(self, "host_cards_layout"):
            return
        self._host_filter_timer.stop()
        wanted = self._visible_host_ids()
        host_ids = {h.get("id", "") for h in self.hosts}
        for hid in [k for k in self._host_card_all if k not in host_ids]:
            self._detach_host_card(self._host_card_all.pop(hid))
            self._host_card_fp.pop(hid, None)
            self.host_cards.pop(hid, None)
        for host in self.hosts:
            hid = host.get("id", "")
            fp = self._host_card_fingerprint(host)
            card = self._host_card_all.get(hid)
            if card is not None and self._host_card_fp.get(hid) != fp:
                self._detach_host_card(card)          # 主机字段变了才重建这一张
                self._host_card_all.pop(hid, None)
                card = None
            if card is None:
                card = HostCard(host, note=host.get("note", ""), tags=host.get("tags", []),
                                state=self._host_state(host), parent=self.host_scroll.widget())
                card.clicked.connect(self._on_host_card_clicked)
                card.connect_requested.connect(self._connect_host_card)
                card.edit_requested.connect(self._edit_host_card)
                self.host_cards_layout.insertWidget(self.host_cards_layout.count() - 1, card)
                self._host_card_all[hid] = card
                self._host_card_fp[hid] = fp
            if hid in wanted:
                state = self._host_state(host)
                if card.dot.property("state") != state:
                    card.set_state(state)
                card.show()
            else:
                card.hide()
        self.host_cards = {hid: self._host_card_all[hid] for hid in wanted
                           if hid in self._host_card_all}
        self.host_count_label.setText("%d/%d 台" % (len(wanted), len(self.hosts)))

    def _on_host_card_clicked(self, host):
        for card in self.host_cards.values():
            card.select(card.host.get("id") == host.get("id"))
        self._show_host_detail(host)

    def _connect_host_card(self, host):
        self._open_host_session(host)

    def _edit_host_card(self, host):
        self._edit_host(host.get("id", ""))

    def _on_host_pane(self, checked):
        ui = self.settings.setdefault("ui", {})
        if isinstance(ui, dict):
            ui["hostPaneVisible"] = bool(checked)
        self._apply_pane_visibility()
        self._persist_settings()

    def _on_detail_pane(self, checked):
        ui = self.settings.setdefault("ui", {})
        if isinstance(ui, dict):
            ui["detailPaneVisible"] = bool(checked)
        self._apply_pane_visibility()
        self._persist_settings()

    def _apply_pane_visibility(self):
        ui = self.settings.get("ui", {})
        host_on = ui.get("hostPaneVisible", True) if isinstance(ui, dict) else True
        detail_on = ui.get("detailPaneVisible", True) if isinstance(ui, dict) else True
        self._sync_toggle(self.host_pane_btn, host_on)
        self._sync_toggle(self.detail_pane_btn, detail_on)
        self.main_split.widget(1).setVisible(bool(host_on))
        self.main_split.widget(3).setVisible(bool(detail_on))
        self._apply_ratio()

    def _pane_visibility(self):
        return [True, self.host_pane_btn.isChecked(), True, self.detail_pane_btn.isChecked()]

    def _apply_ratio(self):
        ui = self.settings.get("ui", {})
        ratio = ui.get("splitterRatio") if isinstance(ui, dict) else None
        if not (isinstance(ratio, list) and len(ratio) == 4
                and all(isinstance(x, (int, float)) and not isinstance(x, bool) and x >= 0
                        for x in ratio)):
            return
        visible = self._pane_visibility()
        width = max(1, self.main_split.width())
        total = sum(r for r, vis in zip(ratio, visible) if vis) or 1
        sizes = [0 if not vis else max(PANE_MIN_WIDTH, int(width * r / total))
                 for r, vis in zip(ratio, visible)]
        self.main_split.setSizes(sizes)

    def _apply_pending_ratio(self):
        """showEvent 后等一轮事件循环再落地：最大化/还原时 splitter 宽度此时才稳定。"""
        ratio = self._pending_ratio
        if ratio is None:
            return
        self._pending_ratio = None
        visible = self._pane_visibility()
        width = max(1, self.main_split.width())
        total = sum(r for r, vis in zip(ratio, visible) if vis) or 1
        sizes = [0 if not vis else max(PANE_MIN_WIDTH, int(round(width * r / total)))
                 for r, vis in zip(ratio, visible)]
        over = sum(sizes) - width
        if over > 0:
            for i in reversed(range(4)):
                if sizes[i] <= 0:
                    continue
                cut = min(over, sizes[i] - PANE_MIN_WIDTH)
                sizes[i] -= cut
                over -= cut
                if over <= 0:
                    break
        self.main_split.setSizes(sizes)

    def _decode_qba(self, text):
        try:
            return QByteArray.fromBase64(bytes(text, "ascii"))
        except Exception:
            return QByteArray()

    def _restore_layout(self):
        ui = self.settings["ui"]
        if not isinstance(ui, dict):
            return
        geo = ui.get("geometry")
        if isinstance(geo, str) and geo:
            qba = self._decode_qba(geo)
            if not qba.isEmpty():
                self.restoreGeometry(qba)
        if ui.get("maximized"):
            self.showMaximized()
        sizes = ui.get("splitter")
        ratio = ui.get("splitterRatio")
        def numeric(seq, length):
            return (isinstance(seq, list) and len(seq) == length
                    and all(isinstance(x, (int, float)) and not isinstance(x, bool) and x >= 0
                            for x in seq))
        if numeric(ratio, 4):
            total = sum(ratio) or 1
            self._pending_ratio = [x / total for x in ratio]
        elif numeric(sizes, 4):
            total = sum(sizes) or 1
            self._pending_ratio = [x / total for x in sizes]
        elif numeric(ratio, 3):
            # 旧三栏配置：把中间工作区一分为二（主机列表 : 终端 = 1:2）
            self._pending_ratio = [ratio[0], ratio[1] / 3, ratio[1] * 2 / 3, ratio[2]]
        self._apply_pane_visibility()
        if ui.get("drawerExpanded") is True and not self.drawer_panel.isVisible():
            self._toggle_drawer()
        if ui.get("dockVisible") is True and not self.dock.isVisible():
            self.dock.setVisible(True)
            self._refresh_dock()

    def showEvent(self, event):
        """拿到最终几何后再排一轮事件应用比例；树展开态由 _rebuild_nav 按路径恢复。"""
        super().showEvent(event)
        if self._pending_ratio is not None:
            QTimer.singleShot(0, self._apply_pending_ratio)

    def _store_layout(self):
        ui = self.settings["ui"]
        if not isinstance(ui, dict):
            ui = self.settings["ui"] = {}
        ui["geometry"] = bytes(self.saveGeometry().toBase64()).decode("ascii")
        ui["maximized"] = bool(self.isMaximized())
        sizes = [int(x) for x in self.main_split.sizes()]
        ui["splitter"] = list(sizes)
        # 隐藏栏的当前尺寸是 0，直接拿去算比例会让下次打开时宽度仍是 0。
        # 单独记住每栏最后一次非零宽度，隐藏/重启后再显示也不丢宽度。
        remembered = ui.get("paneWidths")
        remembered = {str(k): int(v) for k, v in remembered.items()
                      if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0} \
            if isinstance(remembered, dict) else {}
        for i, width in enumerate(sizes):
            if width > 0:
                remembered[str(i)] = width
        ui["paneWidths"] = remembered
        base = [remembered.get(str(i)) or (sizes[i] if i < len(sizes) and sizes[i] > 0 else PANE_MIN_WIDTH)
                for i in range(4)]
        total = sum(base) or 1
        ui["splitterRatio"] = [round(x / total, 4) for x in base]
        ui["receipt"] = bool(self.receipt_enabled)
        ui["hostPaneVisible"] = bool(self.host_pane_btn.isChecked())
        ui["detailPaneVisible"] = bool(self.detail_pane_btn.isChecked())
        ui["drawerExpanded"] = bool(self.drawer_panel.isVisible())
        ui["dockVisible"] = bool(self.dock.isVisible())
        self._save_nav_expanded()

    def _persist(self):
        self._store_layout()
        err = save_settings(self.settings)
        if err:
            self._status("界面设置保存失败：%s" % err, 8000)

    def _nav_ui(self):
        ui = self.settings.get("ui")
        if not isinstance(ui, dict):
            ui = self.settings["ui"] = {}
        return ui

    def _reveal_nav_tag(self, name):
        """新建/改名后强制展开标签分区与父层级，保证新节点立即可见。"""
        ui = self._nav_ui()
        state = ui.get("navExpanded")
        if not isinstance(state, dict):
            state = ui["navExpanded"] = {}
        state["tags"] = True
        parts = norm_tag(name).split("/") if norm_tag(name) else []
        for i in range(1, len(parts)):
            state["tags." + "/".join(parts[:i])] = True

    def _save_nav_expanded(self):
        """按节点路径存开合态，和 CommandMap/FileMap 一致（旧列表为兼容读法）。"""
        if not hasattr(self, "nav_tree"):
            return
        ui = self._nav_ui()
        state = {}
        for item in self._iter_nav_items():
            data = self._nav_data(item)
            if data and data.get("path"):
                state[data["path"]] = bool(item.isExpanded())
        ui["navExpanded"] = state
        current = self._nav_data(self.nav_tree.currentItem())
        if current and current.get("path"):
            ui["navSelected"] = current["path"]

    def _set_nav_expanded(self, item, expanded):
        data = self._nav_data(item)
        if not data or not data.get("path"):
            return
        ui = self._nav_ui()
        state = ui.get("navExpanded")
        if not isinstance(state, dict):
            state = {}
            ui["navExpanded"] = state
        state[data["path"]] = bool(expanded)

    def _on_nav_expanded(self, item):
        self._set_nav_expanded(item, True)

    def _on_nav_collapsed(self, item):
        self._set_nav_expanded(item, False)

    # ---------------- 导航树（与 CommandMap 同款原生树） ----------------
    @staticmethod
    def _nav_key(kind, key="", path=""):
        return "\x1f".join((kind, key, path))

    @staticmethod
    def _nav_data(item):
        if item is None:
            return None
        raw = item.data(0, Qt.UserRole)
        if not isinstance(raw, str) or "\x1f" not in raw:
            return None
        parts = raw.split("\x1f", 2)
        return {"kind": parts[0], "key": parts[1] if len(parts) > 1 else "",
                "path": parts[2] if len(parts) > 2 else ""}

    @staticmethod
    def _desc_tip(name, note="", action="单击筛选 / 查看详情；右键可管理", prefix=""):
        lines = [(prefix + "：" if prefix else "") + name]
        if note:
            lines.append("描述：" + str(note).replace("\n", " "))
        lines.append(action)
        return "\n".join(lines)

    def _run_count(self, cid):
        info = self.settings["usage"].get(cid)
        return int(info.get("count", 0)) if isinstance(info, dict) else 0

    def _make_nav_item(self, label, kind, key="", path="", count=None, icon=None, note="",
                       action="单击筛选 / 查看详情；右键可管理", badge="", suffix="",
                       default_open=False, scope=None, tip_prefix=""):
        """原生树节点：小图标 + 名字 + 次数/派生签拼进文本（对齐 CommandMap 风格）。"""
        text = label
        if badge:
            text += "  [%s]" % badge
        if count is not None:
            text += "  %s%s" % (count, suffix)
        item = QTreeWidgetItem([text])
        item.setData(0, Qt.UserRole, self._nav_key(kind, key, path))
        item.setIcon(0, icon if icon is not None else section_icon(kind, 16))
        item.setToolTip(0, self._desc_tip(label, note, action, tip_prefix))
        item.setData(0, Qt.UserRole + 1, bool(default_open))
        item.setData(0, Qt.UserRole + 2, scope or {"kind": kind, "key": key})
        return item

    def _section(self, section_id, label, icon_kind, count, children, default_open=True):
        text = "%s  (%s)" % (label, count) if count is not None else label
        top = QTreeWidgetItem([text])
        top.setData(0, Qt.UserRole, self._nav_key(section_id, "", section_id))
        top.setIcon(0, section_icon(icon_kind, 16))
        top.setToolTip(0, "%s · 单击筛选；右键新建/管理" % label)
        top.setData(0, Qt.UserRole + 1, bool(default_open))
        top.setData(0, Qt.UserRole + 2, {"kind": section_id, "key": ""})
        for child in children:
            top.addChild(child)
        return top

    def _command_node(self, cmd, path, scope=None, derived=False):
        icon = nav_icon("risk", 16) if risk_labels(cmd["body"]) else type_icon("shell", 16)
        return self._make_nav_item(
            cmd["alias"], "cmd", cmd["id"], path, icon=icon,
            count=self._run_count(cmd["id"]) or None, suffix="×",
            badge="派生" if derived else "", note=cmd.get("note", ""),
            action="中栏单击选中，双击连接发送", scope=scope)

    def _rebuild_nav(self):
        """单遍构建导航树：统计先算好再分发，避免逐节点全表扫描。"""
        if not hasattr(self, "nav_tree"):
            return
        self._heal_set_orphans()
        current = self._nav_data(self.nav_tree.currentItem())
        ui = self._nav_ui()
        expanded_state = ui.get("navExpanded")
        if isinstance(expanded_state, list):       # 旧配置：按分区名展开
            expanded_state = {key: True for key in expanded_state}
        elif not isinstance(expanded_state, dict):
            expanded_state = {}
        selected_path = ui.get("navSelected")
        if not isinstance(selected_path, str):
            selected_path = current.get("path", "") if current else ""

        stats = self._tag_stats()
        sets = all_sets(self.settings)
        smarts = [s for s in self.settings["smarts"] if isinstance(s, dict)]
        frequent_ids = self._frequent_ids()
        tag_cmds = {}
        for cmd in self.commands:                  # 单遍建立「层级标签 → 命令」索引
            for tag in cmd.get("tags", []):
                parts = norm_tag(tag).split("/") if norm_tag(tag) else []
                for i in range(1, len(parts) + 1):
                    tag_cmds.setdefault("/".join(parts[:i]), []).append(cmd)
        cmd_by_id = {c.get("id", ""): c for c in self.commands}   # 哈希索引，替代逐项线性查找
        host_by_id = {h.get("id", ""): h for h in self.hosts}

        self.nav_tree.blockSignals(True)
        self.nav_tree.clear()

        def set_node(node, parent_path, seen):
            name = node.get("name") or "未命名"
            sid = node.get("id") or name
            path = parent_path + "." + sid
            scope = {"kind": "set", "key": sid}
            item = self._make_nav_item(
                name, "set", sid, path, icon=section_icon("sets", 16),
                count=len(set_member_ids(sets, sid)), suffix="",
                note=node.get("note", ""), action="单击筛选；右键可编辑描述",
                scope=scope)
            for child in set_children(sets, sid):
                if child.get("id") in seen:
                    continue
                seen.add(child.get("id"))
                item.addChild(set_node(child, path, seen))
            for member in node.get("members", []):
                if not isinstance(member, dict):
                    continue
                mid = member.get("id", "")
                if member.get("kind") == "cmd":
                    cmd = cmd_by_id.get(mid)
                    if cmd is not None:
                        item.addChild(self._command_node(cmd, path + "." + mid, scope=scope))
                elif member.get("kind") == "host":
                    host = host_by_id.get(mid)
                    if host is not None:
                        item.addChild(self._make_nav_item(
                            host["name"], "host", mid, path + "." + mid,
                            icon=section_icon("hosts", 16), note=host.get("note", ""),
                            scope=scope))
            return item

        set_nodes = []
        seen_sets = set()
        for node in sets:
            if node.get("parent") or node.get("id") in seen_sets:
                continue
            seen_sets.add(node.get("id"))
            set_nodes.append(set_node(node, "sets", seen_sets))

        smart_nodes = []
        for rule in smarts:
            sid = rule.get("id", "")
            smart_nodes.append(self._make_nav_item(
                rule.get("name", "未命名"), "smart", sid, "smart." + sid,
                icon=section_icon("smart", 16),
                count=sum(1 for c in self.commands if smart_match(c, rule.get("expr", ""))),
                note=rule.get("note", ""), action="单击筛选；右键可编辑描述",
                scope={"kind": "smart", "key": sid}))

        tag_nodes = []
        for tag in sorted(stats):
            row = stats[tag]
            tag_nodes.append(self._make_nav_item(
                tag.split("/")[-1] if "/" in tag else tag, "tag", tag, "tags." + tag,
                icon=section_icon("tags", 16), count=row["hosts"] + row["commands"],
                note=row["note"], action="单击筛选；右键可编辑描述",
                scope={"kind": "tag", "key": tag}, tip_prefix="标签",
                default_open=True))
        # 把扁平标签按层级挂成父子（CommandMap/FileMap 同款层级树）
        by_path = {}
        for node in tag_nodes:
            by_path[self._nav_data(node)["path"]] = node
        roots = []
        for node in tag_nodes:
            full = self._nav_data(node)["key"]
            if "/" in full:
                parent = by_path.get("tags." + full.rsplit("/", 1)[0])
                if parent is not None:
                    parent.addChild(node)
                    continue
            roots.append(node)

        env_nodes = []
        by_env = {}
        for host in self.hosts:
            by_env.setdefault(host.get("env", "未标注"), []).append(host)
        for env in ENV_CHOICES:
            if env not in by_env:
                continue
            group = self._make_nav_item(
                env, "env", env, "hosts." + env, icon=section_icon("env", 16),
                count=len(by_env[env]), default_open=True,
                scope={"kind": "env", "key": env},
                action="按环境查看主机；右键新建主机")
            for host in by_env[env]:
                group.addChild(self._make_nav_item(
                    host["name"], "host", host["id"], "hosts.%s.%s" % (env, host["id"]),
                    icon=section_icon("hosts", 16), note=host.get("note", ""),
                    action="单击看主机详情，双击建会话", scope={"kind": "host", "key": host["id"]}))
            env_nodes.append(group)

        session_nodes = []
        for session in self.sessions:
            sid = str(id(session))
            session_nodes.append(self._make_nav_item(
                session.host["name"], "session", sid, "sessions." + sid,
                icon=section_icon("sessions", 16), note=session.host.get("note", ""),
                action="单击切换并查看会话", scope={"kind": "sessions", "key": ""}))

        freq_nodes = [self._command_node(cmd, "freq." + cmd["id"],
                                        scope={"kind": "frequent", "key": ""}, derived=True)
                      for cid in frequent_ids if (cmd := cmd_by_id.get(cid)) is not None]
        recent_nodes = []
        for cid in self.recent_ids:
            cmd = cmd_by_id.get(cid)
            if cmd is not None:
                recent_nodes.append(self._command_node(
                    cmd, "recent." + cmd["id"], scope={"kind": "recent", "key": ""}, derived=True))

        group_nodes = []
        groups = {}
        for cmd in self.commands:
            groups.setdefault(cmd["tags"][0] if cmd.get("tags") else "其他", []).append(cmd)
        for tag in sorted(groups):
            scope = {"kind": "group", "key": tag}
            node = self._make_nav_item(
                tag, "group", tag, "all." + tag, icon=section_icon("group", 16),
                count=len(groups[tag]), action="按标签筛选命令", scope=scope,
                default_open=True)
            for cmd in groups[tag]:
                node.addChild(self._command_node(
                    cmd, "all.%s.%s" % (tag, cmd["id"]), scope=scope, derived=True))
            group_nodes.append(node)

        set_cmd_ids = {cid for st in sets
                       for k, cid in set_member_ids(sets, st.get("id", "")) if k == "cmd"}
        smart_cmd_ids = {c["id"] for c in self.commands for rule in smarts
                         if smart_match(c, rule.get("expr", ""))}
        sections = (
            ("frequent", "常用", "frequent", len(freq_nodes), freq_nodes, True),
            ("recent", "最近", "recent", len(recent_nodes), recent_nodes, False),
            ("sets", "收藏集 · 工作区", "sets", len(set_cmd_ids), set_nodes, True),
            ("smarts", "智能视图", "smarts", len(smart_cmd_ids), smart_nodes, False),
            ("tags", "标签 · 命令分类", "tags",
             sum(1 for c in self.commands if c.get("tags")), tag_nodes, bool(stats)),
            ("hosts", "主机 · 连接目标", "hosts", len(self.hosts), env_nodes, True),
            ("sessions", "活动会话", "sessions", len(session_nodes), session_nodes, False),
            ("all", "全部命令", "commands", len(self.commands), group_nodes, False),
            ("stats", "总览统计", "stats", None, [], False),
        )
        items = {}
        for key, label, icon_kind, count, children, default_open in sections:
            top = self._section(key, label, icon_kind, count, children, default_open)
            self.nav_tree.addTopLevelItem(top)

        def register(item):
            data = self._nav_data(item)
            if data and data.get("path"):
                items[data["path"]] = item
            for i in range(item.childCount()):
                register(item.child(i))

        for i in range(self.nav_tree.topLevelItemCount()):
            register(self.nav_tree.topLevelItem(i))
        for path, item in items.items():
            default = item.data(0, Qt.UserRole + 1)
            item.setExpanded(bool(expanded_state.get(
                path, default if default is not None else False)))
        target = items.get(selected_path)
        if target is None and current:
            for item in self._iter_nav_items():
                data = self._nav_data(item)
                if (data and data["kind"] == current["kind"]
                        and data["key"] == current["key"]):
                    target = item
                    break
        if target is not None:
            self.nav_tree.setCurrentItem(target)
        else:
            # 原选中节点被删（如常用里的命令被移除）且无同类节点可回退：
            # blockSignals 让 _on_nav_changed 不触发，_nav_scope 会停在旧
            # 节点上，与空选中态脱节。清成「全部」并写回存档，避免中栏
            # 继续按已不存在的范围筛选、出现「看不到但数据还在」的错觉。
            self._nav_scope = {"kind": "all", "key": ""}
            ui["navSelected"] = "all"
        self.nav_tree.blockSignals(False)
        self._nav_fp = self._nav_fingerprint()

    def _iter_nav_items(self):
        stack = [self.nav_tree.topLevelItem(i)
                 for i in range(self.nav_tree.topLevelItemCount())]
        while stack:
            item = stack.pop()
            yield item
            stack.extend(item.child(i) for i in range(item.childCount()))

    def _find_nav_root(self, kind):
        for i in range(self.nav_tree.topLevelItemCount()):
            item = self.nav_tree.topLevelItem(i)
            data = self._nav_data(item)
            if data and data.get("kind") == kind:
                return item
        return None

    def _add_set_children(self, parent, sets, parent_id, seen=None):
        """兼容旧调用：按 CommandMap 风格重建收藏集子树。"""
        seen = set() if seen is None else seen

        def add(node, host, prefix):
            sid = node.get("id") or node.get("name", "")
            if sid in seen:
                return
            seen.add(sid)
            path = prefix + "." + sid
            item = self._make_nav_item(
                node.get("name", "未命名"), "set", sid, path,
                icon=section_icon("sets", 16), count=len(set_member_ids(sets, sid)),
                note=node.get("note", ""), scope={"kind": "set", "key": sid})
            host.addChild(item)
            for child in set_children(sets, sid):
                add(child, item, path)

        for node in set_children(sets, parent_id):
            add(node, parent, "sets")

    def _add_tag_children(self, parent, stats, prefix):
        """兼容旧调用：层级标签节点（新树在 _rebuild_nav 内单遍构建）。"""
        for name in sorted(stats):
            if not name.startswith(prefix) or name == prefix:
                continue
            rest = name[len(prefix):]
            if "/" in rest:
                continue
            row = stats[name]
            parent.addChild(self._make_nav_item(
                rest, "tag", name, "tags." + name, icon=section_icon("tags", 16),
                count=row["hosts"] + row["commands"], note=row["note"],
                scope={"kind": "tag", "key": name}, tip_prefix="标签"))

    def _add_command_children(self, parent, commands):
        """兼容旧调用：命令按标签分组。"""
        groups = {}
        for cmd in commands:
            groups.setdefault(cmd["tags"][0] if cmd.get("tags") else "其他", []).append(cmd)
        for tag in sorted(groups):
            scope = {"kind": "group", "key": tag}
            node = self._make_nav_item(
                tag, "group", tag, "all." + tag, icon=section_icon("group", 16),
                count=len(groups[tag]), scope=scope)
            parent.addChild(node)
            for cmd in groups[tag]:
                node.addChild(self._command_node(
                    cmd, "all.%s.%s" % (tag, cmd["id"]), scope=scope, derived=True))

    def _tag_stats(self):
        fp = tag_stats_fingerprint(self.hosts, self.commands, self.settings)
        if self._tag_stats_cache is not None and self._tag_stats_cache[0] == fp:
            return self._tag_stats_cache[1]
        stats = build_tag_stats(self.hosts, self.commands, self.settings)
        self._tag_stats_cache = (fp, stats)
        return stats

    def _sync_scope_buttons(self, kind):
        target = {"group": "all", "stats": "all", "env": "hosts",
                  "host": "hosts", "session": "sessions"}.get(kind, kind)
        if target not in self.scope_buttons:
            target = "all"
        for name, btn in self.scope_buttons.items():
            on = (name == target)
            btn.setChecked(on)
            btn.setProperty("active", on)
            refresh_style(btn)

    def _on_nav_changed(self, current, previous):
        data = self._nav_data(current)
        if data is None:
            return
        kind, key = data["kind"], data["key"]
        cmd_by_id, host_by_id, session_by_id = self._id_indexes()
        ui = self._nav_ui()
        if data.get("path"):
            ui["navSelected"] = data["path"]
        scope = current.data(0, Qt.UserRole + 2)
        if kind == "stats":
            self._nav_scope = {"kind": "all", "key": ""}
            self._sync_scope_buttons("stats")
            self._show_stats()
            self._refresh_host_browser()
            return
        if kind in ("cmd", "command"):
            if isinstance(scope, dict):
                self._nav_scope = dict(scope)
            self._sync_scope_buttons(self._nav_scope.get("kind", "all"))
            cmd = cmd_by_id.get(key)
            if cmd is not None:
                self._show_command_detail(cmd)
            self._refresh_pills()
            self._refresh_host_browser()
            return
        if kind == "host":
            if isinstance(scope, dict):
                self._nav_scope = dict(scope)
            self._sync_scope_buttons("hosts")
            host = host_by_id.get(key)
            if host is not None:
                self._show_host_detail(host)
            self._refresh_pills()
            self._refresh_host_browser()
            return
        if kind == "session":
            session = session_by_id.get(key)
            # 单个会话节点：主机列表只显示该会话对应的主机；分区节点仍显示全部
            # 有会话的主机（由 _visible_hosts 的 sessions 分支处理）。
            self._nav_scope = {"kind": "sessions",
                               "key": session.host.get("id", "") if session else ""}
            self._sync_scope_buttons("sessions")
            if session is not None:
                self._activate(session)
                self._show_session_detail(session)
            self._refresh_pills()
            self._refresh_host_browser()
            return
        self._nav_scope = {"kind": kind, "key": key}
        self._sync_scope_buttons(kind)
        self._refresh_pills()
        self._refresh_host_browser()

    def _on_scope(self, key):
        self._nav_scope = {"kind": key, "key": ""}
        self._sync_scope_buttons(key)
        self._refresh_pills()
        self._refresh_host_browser()

    def _on_search(self, text):
        # 大量命令时防抖，小库即时响应
        if len(self.commands) > 1000:
            self._search_timer.start(SEARCH_DEBOUNCE_MS)
        else:
            self._apply_search()

    def _apply_search(self):
        self.search_text = self.search_edit.text().strip().lower()
        self._refresh_pills()

    def _cancel_risk(self):
        if self.pending_risk is not None:
            self._safety_cancel()

    # ---------------- 右键菜单（build / handle 分离，便于离屏测试） ----------------
    def _on_nav_menu(self, pos):
        item = self.nav_tree.itemAt(pos)
        menu, acts = self.build_nav_menu(item)
        if menu is None:
            return
        chosen = menu.exec(self.nav_tree.mapToGlobal(pos))
        if chosen is not None:
            self.handle_nav_action(chosen, acts, item)

    @staticmethod
    def _nav_act(menu, acts, key, text, icon_kind=None):
        act = QAction(text, menu)
        act.setObjectName("navact:" + key)
        if icon_kind:
            act.setIcon(nav_icon(icon_kind, 14))
        menu.addAction(act)
        acts[act.objectName()] = act
        return act

    def build_nav_menu(self, item):
        """返回 (menu, acts) 但不 exec；动作按 objectName 分派，测试可直接触发。"""
        menu = QMenu(self)
        acts = {}
        data = self._nav_data(item)
        kind = data["kind"] if data else ""
        if kind in ("", "all", "commands", "frequent", "recent", "tags", "sets",
                    "smarts", "hosts", "sessions", "group", "env"):
            self._nav_act(menu, acts, "newcmd", "新建命令…", "commands")
            self._nav_act(menu, acts, "newtag", "新建标签…", "tags")
            if kind in ("hosts", "env", ""):
                self._nav_act(menu, acts, "newhost", "新建主机…", "hosts")
            elif kind == "sets":
                self._nav_act(menu, acts, "newset", "新建收藏集…", "sets")
            elif kind == "smarts":
                self._nav_act(menu, acts, "newsmart", "新建智能视图…", "smarts")
            elif kind == "tags":
                self._nav_act(menu, acts, "managetags", "标签管理…", "tags")
            return menu, acts
        if kind in ("cmd", "command"):
            self._nav_act(menu, acts, "edit", "编辑此命令…", "commands")
            self._nav_act(menu, acts, "desc", "编辑描述…", "tags")
            self._nav_act(menu, acts, "send", "发送到当前会话", "send")
            self._nav_act(menu, acts, "fill", "填入输入区", "fill")
            menu.addSeparator()
            self._nav_act(menu, acts, "star", "收藏/取消收藏", "smarts")
            self._nav_act(menu, acts, "addset", "加入收藏集…", "sets")
            self._nav_act(menu, acts, "addtag", "打标签…", "tags")
            self._nav_act(menu, acts, "newtagcmd", "新建标签并打上…", "tags")
            menu.addSeparator()
            self._nav_act(menu, acts, "delete", "删除此命令…", "risk")
            return menu, acts
        if kind == "tag":
            self._nav_act(menu, acts, "filter", "按此标签筛选", "tags")
            self._nav_act(menu, acts, "managetags", "标签管理…", "tags")
            self._nav_act(menu, acts, "rename", "编辑名称与描述（同步）…", "tags")
            self._nav_act(menu, acts, "desc", "仅编辑描述…", "tags")
            self._nav_act(menu, acts, "delete", "删除标签（仅摘除）…", "risk")
            return menu, acts
        if kind == "set":
            self._nav_act(menu, acts, "filter", "查看集合成员", "sets")
            self._nav_act(menu, acts, "newset", "新建子收藏集…", "new")
            self._nav_act(menu, acts, "rename", "编辑名称与描述…", "sets")
            self._nav_act(menu, acts, "desc", "仅编辑描述…", "tags")
            self._nav_act(menu, acts, "delete", "删除此收藏集…", "risk")
            return menu, acts
        if kind == "smart":
            self._nav_act(menu, acts, "filter", "查看匹配命令", "smarts")
            self._nav_act(menu, acts, "newsmart", "新建智能视图…", "smarts")
            self._nav_act(menu, acts, "editsmart", "编辑此智能视图…", "smarts")
            self._nav_act(menu, acts, "desc", "仅编辑描述…", "tags")
            self._nav_act(menu, acts, "delete", "删除此智能视图…", "risk")
            return menu, acts
        if kind == "host":
            self._nav_act(menu, acts, "connect", "新建此主机的会话", "hosts")
            self._nav_act(menu, acts, "edithost", "编辑主机…", "hosts")
            self._nav_act(menu, acts, "copy", "复制地址", "commands")
            return menu, acts
        if kind == "session":
            self._nav_act(menu, acts, "activate", "切换到此会话", "sessions")
            self._nav_act(menu, acts, "reconnect", "重连", "hosts")
            self._nav_act(menu, acts, "close", "关闭会话…", "risk")
            return menu, acts
        if kind == "stats":
            self._nav_act(menu, acts, "stats", "刷新全库总览", "stats")
            return menu, acts
        return menu, acts

    def handle_nav_action(self, action, acts, item):
        key = action.objectName().split(":", 1)[-1] if action else ""
        data = self._nav_data(item)
        kind = data["kind"] if data else ""
        key_id = data["key"] if data else ""
        if key == "newcmd":
            self._add_command()
        elif key == "newhost":
            self._new_host()
        elif key == "newtag":
            self._new_tag()
        elif key == "newtagcmd":
            self._new_tag(cid=key_id)
        elif key == "managetags":
            self._manage_tags()
        elif key == "send":
            cmd = next((c for c in self.commands if c["id"] == key_id), None)
            if cmd:
                self._send_command(cmd)
        elif key == "fill":
            cmd = next((c for c in self.commands if c["id"] == key_id), None)
            if cmd:
                self._fill_command(cmd)
        elif key == "edit":
            cmd = next((c for c in self.commands if c["id"] == key_id), None)
            if cmd:
                self._command_dialog(cmd)
        elif key == "desc":
            self._edit_desc(kind, key_id)
        elif key == "star":
            self._toggle_star(key_id)
        elif key == "addset":
            self._add_to_set("cmd", key_id)
        elif key == "addtag":
            self._add_tag_to_command(key_id)
        elif key == "delete":
            self._delete_nav(kind, key_id)
        elif key == "filter":
            self._nav_scope = {"kind": kind, "key": key_id}
            self._refresh_pills()
        elif key == "rename":
            if kind == "tag":
                self._rename_tag(key_id)
            elif kind == "set":
                self._rename_set(key_id)
        elif key == "newset":
            self._new_set(parent=key_id)
        elif key == "newsmart":
            self._edit_smart(None)
        elif key == "editsmart":
            self._edit_smart(key_id)
        elif key == "connect":
            host = next((h for h in self.hosts if h["id"] == key_id), None)
            if host:
                self._open_host_session(host)
        elif key == "edithost":
            self._edit_host(key_id)
        elif key == "copy":
            host = next((h for h in self.hosts if h["id"] == key_id), None)
            if host:
                QApplication.clipboard().setText("%s@%s:%s" % (
                    host["user"], host["host"], host["port"]))
                self._status("已复制主机地址")
        elif key == "activate":
            session = next((s for s in self.sessions if str(id(s)) == key_id), None)
            if session:
                self._activate(session)
        elif key == "reconnect":
            session = next((s for s in self.sessions if str(id(s)) == key_id), None)
            if session:
                self._reconnect(session)
        elif key == "close":
            session = next((s for s in self.sessions if str(id(s)) == key_id), None)
            if session:
                self._close_session(session)
        elif key == "stats":
            self._show_stats()

    # ---------------- 详情面板 ----------------
    def _show_command_detail(self, cmd):
        page = QWidget()
        col = QVBoxLayout(page)
        col.setContentsMargins(4, 4, 4, 4)
        col.setSpacing(8)
        name = QLabel(cmd["alias"])
        name.setObjectName("alias")
        name.setWordWrap(True)
        col.addWidget(name)
        code = QPlainTextEdit(cmd["body"])
        code.setObjectName("codePreview")
        code.setReadOnly(True)
        code.setFixedHeight(110)
        col.addWidget(code)
        meta = QHBoxLayout()
        for tag in cmd.get("tags", []) or ["其他"]:
            chip = QLabel(tag)
            chip.setProperty("role", "tag")
            chip.setToolTip("标签：" + tag + ("\n" + tag_note(self.settings, tag) if tag_note(self.settings, tag) else ""))
            meta.addWidget(chip)
        if risk_labels(cmd["body"]):
            risk = QLabel("高危")
            risk.setProperty("role", "badge")
            risk.setProperty("status", "fail")
            meta.addWidget(risk)
        meta.addStretch(1)
        col.addLayout(meta)
        if cmd.get("note"):
            note = QLabel(cmd["note"])
            note.setObjectName("note")
            note.setWordWrap(True)
            col.addWidget(note)
        usage = self.settings["usage"].get(cmd["id"], {})
        stat = QLabel("使用 %d 次 · 最近 %s" % (
            int(usage.get("count", 0)) if isinstance(usage, dict) else 0,
            datetime.fromtimestamp(usage["last_ts"]).strftime("%Y-%m-%d %H:%M")
            if isinstance(usage, dict) and usage.get("last_ts") else "从未"))
        stat.setObjectName("muted")
        col.addWidget(stat)
        row = QHBoxLayout()
        for label, slot, role in (("发送", lambda: self._send_command(cmd), "primary"),
                                  ("填入", lambda: self._fill_command(cmd), "pill"),
                                  ("编辑", lambda: self._command_dialog(cmd), "pill")):
            btn = QPushButton(label)
            btn.setProperty("role", role)
            btn.clicked.connect(slot)
            row.addWidget(btn)
        col.addLayout(row)
        col.addStretch(1)
        self._set_detail_page(VIEW_COMMAND, "命令详情", page)

    def _show_host_detail(self, host):
        page = QWidget()
        col = QVBoxLayout(page)
        col.setContentsMargins(4, 4, 4, 4)
        col.setSpacing(8)
        name = QLabel(host["name"])
        name.setObjectName("alias")
        col.addWidget(name)
        meta = QLabel("%s@%s:%s" % (host["user"], host["host"], host["port"]))
        meta.setObjectName("cardHost")
        col.addWidget(meta)
        env = QLabel(host.get("env", "未标注"))
        env.setObjectName("envChip")
        env.setProperty("env", host.get("env", "未标注"))
        col.addWidget(env, 0, Qt.AlignLeft)
        if host.get("note"):
            note = QLabel(host["note"])
            note.setObjectName("note")
            note.setWordWrap(True)
            col.addWidget(note)
        if host.get("identityFile"):
            ident = QLabel("私钥：" + host["identityFile"])
            ident.setObjectName("muted")
            col.addWidget(ident)
        row = QHBoxLayout()
        for label, slot in (("连接", lambda: self._create_session(host)),
                            ("编辑", lambda: self._edit_host(host["id"]))):
            btn = QPushButton(label)
            btn.setProperty("role", "pill")
            btn.clicked.connect(slot)
            row.addWidget(btn)
        col.addLayout(row)
        col.addStretch(1)
        self._set_detail_page(VIEW_HOST, "主机详情", page)

    def _show_session_detail(self, session):
        page = QWidget()
        col = QVBoxLayout(page)
        col.setContentsMargins(4, 4, 4, 4)
        col.setSpacing(8)
        name = QLabel(session.host["name"])
        name.setObjectName("alias")
        col.addWidget(name)
        meta = QLabel(session.target)
        meta.setObjectName("cardHost")
        col.addWidget(meta)
        state = QLabel("状态：%s%s" % (session.state, " · " + session.reason if session.reason else ""))
        state.setObjectName("muted")
        state.setWordWrap(True)
        col.addWidget(state)
        extra = QLabel("连接耗时 %dms · 空闲 %ds" % (
            session.connect_ms, int(time.monotonic() - session.last_activity)))
        extra.setObjectName("muted")
        col.addWidget(extra)
        row = QHBoxLayout()
        for label, slot in (("续期", self._keep_alive), ("重连", lambda: self._reconnect(session)),
                            ("断开", lambda: self._disconnect_active())):
            btn = QPushButton(label)
            btn.setProperty("role", "pill")
            btn.clicked.connect(slot)
            row.addWidget(btn)
        col.addLayout(row)
        col.addStretch(1)
        self._set_detail_page(VIEW_SESSION, "会话详情", page)

    def _set_detail_page(self, key, title, widget):
        idx = self.detail_stack.indexOf(widget)
        if idx < 0:
            old = self.detail_index.get(key)
            if old is not None:
                old_widget = self.detail_stack.widget(old)
                if old_widget is not None:
                    self.detail_stack.removeWidget(old_widget)
                    old_widget.deleteLater()
            idx = self.detail_stack.addWidget(widget)
            self.detail_index[key] = idx
        self.detail_head.setText(title)
        self.detail_stack.setCurrentIndex(idx)

    # ---------------- 导航项 CRUD ----------------
    def _invalidate_derived(self):
        """所有写盘入口统一失效派生缓存，杜绝原地编辑后筛选/统计陈旧。"""
        self._visible_cache = None
        self._tag_stats_cache = None
        self._risk_count_cache = None
        self._id_index_cache = None

    def _id_indexes(self):
        """按 id 建哈希索引：导航定位 O(1)，规模数据不再逐项 next() 扫描。

        写盘入口经 _invalidate_derived 统一失效；集合身份/长度变化也自动重建。
        """
        sig = (id(self.commands), len(self.commands),
               id(self.hosts), len(self.hosts),
               id(self.sessions), len(self.sessions))
        cache = getattr(self, "_id_index_cache", None)
        if cache is None or cache[0] != sig:
            self._id_index_cache = (
                sig,
                {c.get("id", ""): c for c in self.commands},
                {h.get("id", ""): h for h in self.hosts},
                {str(id(s)): s for s in self.sessions},
            )
        return self._id_index_cache[1:]

    def _nav_fingerprint(self):
        """导航树内容指纹：标签/集合/智能规则/命令/主机任一变化才需要重建。"""
        return (command_fingerprint(self.commands, self.settings),
                tag_stats_fingerprint(self.hosts, self.commands, self.settings))

    def _refresh_nav_if_changed(self):
        """pill 刷新默认复用导航树；只有内容指纹变化时才全量重建。"""
        fp = self._nav_fingerprint()
        if fp != getattr(self, "_nav_fp", None):
            self._rebuild_nav()

    def _heal_set_orphans(self):
        """历史遗留孤儿（parent 指向已删集合）提升为根，保证可见可编辑。"""
        sets = [s for s in all_sets(self.settings) if isinstance(s, dict)]
        alive = {s.get("id") for s in sets}
        for st in sets:
            if st.get("parent") and st.get("parent") not in alive:
                st["parent"] = ""

    def _persist_settings(self):
        self._invalidate_derived()
        err = save_settings(self.settings)
        if err:
            self._status("设置保存失败：%s" % err, 8000)
            return False
        return True

    def _schedule_usage_persist(self):
        """命令统计合并落盘：连续执行只写一次，窗口关闭时由 _persist 兜底。

        每次执行命令都是一次全量 JSON 原子写，一天几百条命令就是几百次落盘。
        这里把「最近使用 + usage 计数」合并到 1 秒窗口，其他 21 处设置修改
        仍保持立即落盘语义。
        """
        if self._usage_persist_timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(self._flush_usage_persist)
            self._usage_persist_timer = timer
        self._usage_persist_timer.start(1000)

    def _flush_usage_persist(self):
        if self._usage_persist_timer is not None and self._usage_persist_timer.isActive():
            self._usage_persist_timer.stop()
        self._persist_settings()

    def _toggle_star(self, cid):
        cmd = next((c for c in self.commands if c["id"] == cid), None)
        if cmd is None:
            return
        cmd["starred"] = not cmd.get("starred")
        self._persist_commands()
        self._rebuild_nav()

    def _edit_desc(self, kind, key_id):
        if kind == "cmd":
            cmd = next((c for c in self.commands if c["id"] == key_id), None)
            if cmd is None:
                return
            dlg = NameDescDialog(self, "命令描述", cmd["alias"], cmd.get("note", ""), read_only_name=True)
            if dlg.exec() == QDialog.Accepted:
                cmd["note"] = dlg.value[1]
                self._persist_commands()
        elif kind == "tag":
            dlg = NameDescDialog(self, "标签描述", key_id, tag_note(self.settings, key_id), read_only_name=True)
            if dlg.exec() == QDialog.Accepted:
                set_tag_note(self.settings, key_id, dlg.value[1])
                self._persist_settings()
                self._tag_stats_cache = None
                self._rebuild_nav()
        elif kind == "set":
            st = next((s for s in all_sets(self.settings) if s.get("id") == key_id), None)
            if st is None:
                return
            dlg = NameDescDialog(self, "收藏集描述", st.get("name", ""), st.get("note", ""), read_only_name=True)
            if dlg.exec() == QDialog.Accepted:
                st["note"] = dlg.value[1]
                self._persist_settings()
                self._rebuild_nav()
        elif kind == "host":
            host = next((h for h in self.hosts if h["id"] == key_id), None)
            if host is None:
                return
            dlg = NameDescDialog(self, "主机描述", host["name"], host.get("note", ""), read_only_name=True)
            if dlg.exec() == QDialog.Accepted:
                host["note"] = dlg.value[1]
                self._persist_hosts()

    def _adopt_tags(self, names):
        """把新标签登记进标签库：只要定义过，任何编辑框都能立刻看到它。"""
        added = False
        for raw in names or []:
            name = norm_tag(raw)
            if not name or name in self.settings["tag_defs"]:
                continue
            self.settings["tag_defs"][name] = {"note": ""}
            added = True
        return added

    def _new_tag(self, cid=None):
        dlg = NameDescDialog(
            self, "新建标签", "", "", name_label="标签名称（可用 / 表示层级）",
            note_placeholder="说明这个标签的用途，例如：生产环境巡检")
        if dlg.exec() != QDialog.Accepted:
            return
        name, note = dlg.value
        name = norm_tag(name)
        if not name:
            QMessageBox.warning(self, "新建标签", "标签名不能为空。")
            return
        set_tag_note(self.settings, name, note)
        self._reveal_nav_tag(name)
        if cid:
            cmd = next((c for c in self.commands if c["id"] == cid), None)
            if cmd is not None and name not in cmd.get("tags", []):
                cmd.setdefault("tags", []).append(name)
                self._persist_commands()
        self._persist_settings()
        self._tag_stats_cache = None
        self._visible_cache = None
        self._rebuild_nav()
        self._refresh_pills()
        self._status("已新建标签：%s" % name)

    def _manage_tags(self):
        """标签管理入口：统一创建/改名+描述/删除，统计与编辑器同源。"""
        dlg = TagManagerDialog(self, self._tag_stats(), self.settings["tag_defs"])
        if dlg.exec() != QDialog.Accepted:
            return
        if dlg.action == "save":
            old = getattr(dlg, "old_name", None)
            new, note = norm_tag(dlg.name), dlg.note
            if not new:
                return
            if old and old != new:
                def convert(t):
                    return new + t[len(old):] if tag_prefix_match(t, old) else t
                for host in self.hosts:
                    host["tags"] = [convert(t) for t in host.get("tags", [])]
                for cmd in self.commands:
                    cmd["tags"] = [convert(t) for t in cmd.get("tags", [])]
                self.settings["tag_defs"] = {
                    (convert(k) if tag_prefix_match(k, old) else k): v
                    for k, v in self.settings["tag_defs"].items()}
                self._persist_hosts()
                self._persist_commands()
            set_tag_note(self.settings, new, note)
            self._reveal_nav_tag(new)
            self._persist_settings()
            self._status("已保存标签：%s" % new)
        elif dlg.action == "delete":
            old = dlg.name
            for host in self.hosts:
                host["tags"] = [t for t in host.get("tags", []) if not tag_prefix_match(t, old)]
            for cmd in self.commands:
                cmd["tags"] = [t for t in cmd.get("tags", []) if not tag_prefix_match(t, old)]
            self.settings["tag_defs"] = {k: v for k, v in self.settings["tag_defs"].items()
                                         if not tag_prefix_match(k, old)}
            self._persist_hosts()
            self._persist_commands()
            self._persist_settings()
            self._status("已删除标签：%s" % old)
        else:
            return
        self._tag_stats_cache = None
        self._visible_cache = None
        self._rebuild_nav()
        self._refresh_pills()

    def _rename_tag(self, old):
        dlg = NameDescDialog(
            self, "编辑标签 — %s" % old, old, tag_note(self.settings, old),
            name_label="标签名称（可用 / 表示层级）",
            note_placeholder="说明这个标签的用途，例如：生产环境巡检")
        if dlg.exec() != QDialog.Accepted:
            return
        new, note = norm_tag(dlg.value[0]), dlg.value[1]
        if not new:
            QMessageBox.warning(self, "标签", "标签名不能为空。")
            return
        if new != old:
            def convert(t):
                return new + t[len(old):] if tag_prefix_match(t, old) else t
            for host in self.hosts:
                host["tags"] = [convert(t) for t in host.get("tags", [])]
            for cmd in self.commands:
                cmd["tags"] = [convert(t) for t in cmd.get("tags", [])]
            self.settings["tag_defs"] = {
                (convert(k) if tag_prefix_match(k, old) else k): v
                for k, v in self.settings["tag_defs"].items()}
            self._persist_hosts()
            self._persist_commands()
        # 只改描述也要落盘（旧实现 new==old 直接 return，描述永远存不进去）
        set_tag_note(self.settings, new, note)
        self._reveal_nav_tag(new)
        self._persist_settings()
        self._tag_stats_cache = None
        self._visible_cache = None
        self._rebuild_nav()

    def _new_set(self, parent=""):
        dlg = NameDescDialog(self, "新建收藏集", "", "")
        if dlg.exec() != QDialog.Accepted:
            return
        name, note = dlg.value
        if not name:
            return
        st = {"id": unique_setting_id(all_sets(self.settings), "f"),
              "name": name, "note": note, "parent": parent, "members": []}
        self.settings["sets"].append(st)
        self._persist_settings()
        self._rebuild_nav()

    def _rename_set(self, sid):
        st = next((s for s in all_sets(self.settings) if s.get("id") == sid), None)
        if st is None:
            return
        dlg = NameDescDialog(self, "重命名收藏集", st.get("name", ""), st.get("note", ""))
        if dlg.exec() == QDialog.Accepted:
            name, note = dlg.value
            if name:
                st["name"] = name
            st["note"] = note
            self._persist_settings()
            self._rebuild_nav()

    def _edit_smart(self, sid):
        smart = next((s for s in self.settings["smarts"]
                      if isinstance(s, dict) and s.get("id") == sid), None) if sid else None
        dlg = SmartDialog(
            self,
            "编辑智能视图" if smart else "新建智能视图",
            smart.get("name", "") if smart else "",
            smart.get("expr", "") if smart else "",
            smart.get("note", "") if smart else "",
        )
        if dlg.exec() != QDialog.Accepted:
            return
        name, expr, note = dlg.value
        if not name:
            return
        if smart is None:
            self.settings["smarts"].append({
                "id": unique_setting_id(self.settings["smarts"], "m"),
                "name": name, "note": note, "expr": expr,
            })
        else:
            smart["name"] = name
            smart["note"] = note
            smart["expr"] = expr
        self._persist_settings()
        self._rebuild_nav()

    def _add_to_set(self, kind, item_id):
        sets = all_sets(self.settings)
        if not sets:
            QMessageBox.information(self, "收藏集", "请先新建一个收藏集。")
            return
        names = [s.get("name", "未命名") for s in sets]
        choice, ok = QInputDialog.getItem(self, "加入收藏集", "选择收藏集：", names, 0, False)
        if not ok:
            return
        st = next((s for s in sets if s.get("name") == choice), None)
        if st is None:
            return
        members = st.setdefault("members", [])
        if not any(isinstance(m, dict) and m.get("id") == item_id for m in members):
            members.append({"kind": kind, "id": item_id})
            self._persist_settings()
            self._rebuild_nav()
            self._status("已加入收藏集：%s" % choice)

    def _add_tag_to_command(self, cid):
        names = all_tag_names(self.hosts, self.commands, self.settings)
        name, ok = QInputDialog.getItem(
            self, "打标签", "选择标签（可直接输入新名称创建）：", names or ["其他"], 0, True)
        name = norm_tag(name)
        if not ok or not name:
            return
        self._adopt_tags([name])
        cmd = next((c for c in self.commands if c["id"] == cid), None)
        if cmd is not None and name not in cmd.get("tags", []):
            cmd.setdefault("tags", []).append(name)
            self._persist_commands()
            self._persist_settings()
            self._tag_stats_cache = None
            self._visible_cache = None
            self._rebuild_nav()

    def _delete_nav(self, kind, key_id):
        if kind == "cmd":
            cmd = next((c for c in self.commands if c["id"] == key_id), None)
            if cmd is not None:
                self._command_dialog(cmd)
        elif kind == "tag":
            if QMessageBox.question(self, "删除标签", "确认从所有主机/命令摘除标签「%s」？" % key_id,
                                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return
            for host in self.hosts:
                host["tags"] = [t for t in host.get("tags", []) if not tag_prefix_match(t, key_id)]
            for cmd in self.commands:
                cmd["tags"] = [t for t in cmd.get("tags", []) if not tag_prefix_match(t, key_id)]
            self.settings["tag_defs"] = {k: v for k, v in self.settings["tag_defs"].items()
                                         if not tag_prefix_match(k, key_id)}
            self._persist_hosts()
            self._persist_commands()
            self._persist_settings()
            self._visible_cache = None
            self._tag_stats_cache = None
            self._rebuild_nav()
        elif kind == "set":
            # 递归收集整棵子树：只删一层会让孙节点成为永远不可见的孤儿。
            sets = all_sets(self.settings)
            doomed = {key_id}
            while True:
                grown = {s.get("id") for s in sets
                         if isinstance(s, dict) and s.get("parent") in doomed
                         and s.get("id") not in doomed}
                if not grown:
                    break
                doomed |= grown
            self.settings["sets"] = [s for s in sets if s.get("id") not in doomed]
            self._heal_set_orphans()
            self._persist_settings()
            self._rebuild_nav()
        elif kind == "smart":
            self.settings["smarts"] = [s for s in self.settings["smarts"]
                                       if not (isinstance(s, dict) and s.get("id") == key_id)]
            self._persist_settings()
            self._rebuild_nav()

    # ---------------- 主机 CRUD ----------------
    def _persist_hosts(self):
        self._invalidate_derived()
        err = save_json(HOSTS_PATH, {"version": 1, "hosts": self.hosts})
        if err:
            self._status("主机库保存失败：%s" % err, 8000)
            return False
        return True

    def _host_dialog(self, host=None):
        names = all_tag_names(self.hosts, self.commands, self.settings)
        notes = {k: (v.get("note", "") if isinstance(v, dict) else "")
                 for k, v in self.settings["tag_defs"].items()}
        return HostEditDialog(self, host, all_tags=names, tag_notes=notes)

    def _new_host(self):
        dlg = self._host_dialog()
        if dlg.exec() != QDialog.Accepted:
            return
        host = dlg.result
        if dlg.action == "save":
            created = host.pop("new_tags", [])
            self._adopt_tags(created + host.get("tags", []))
            self._persist_settings()
            self._tag_stats_cache = None
            host["id"] = "h%02d" % (len(self.hosts) + 1)
            while any(h["id"] == host["id"] for h in self.hosts):
                host["id"] = "h%02d" % (int(host["id"][1:]) + 1)
            self.hosts.append(host)
            self._persist_hosts()
            self._rebuild_nav()
            self._refresh_host_browser()
            self._status("已新建主机：%s" % host["name"])

    def _edit_host(self, hid):
        host = next((h for h in self.hosts if h["id"] == hid), None)
        if host is None:
            return
        dlg = self._host_dialog(host)
        if dlg.exec() != QDialog.Accepted:
            return
        if dlg.action == "delete":
            self.hosts = [h for h in self.hosts if h["id"] != hid]
            self._persist_hosts()
            self._rebuild_nav()
            self._refresh_host_browser()
            self._status("已删除主机：%s" % host["name"])
            return
        data = dlg.result
        created = data.pop("new_tags", [])
        self._adopt_tags(created + data.get("tags", []))
        self._persist_settings()
        data["id"] = hid
        host.update(data)
        self._persist_hosts()
        self._invalidate_derived()
        self._rebuild_nav()
        self._refresh_host_browser()

    def _disconnect_active(self):
        session = self._active_session()
        if session is None or session.state not in ("connected", "connecting"):
            self._status("当前没有已连接的会话", 3000)
            return
        session.disconnect("手动断开", state="disconnected")
        self._status("已断开 %s（点状态灯重连）" % session.host["name"], 6000)

    def _toggle_drawer(self):
        expanded = not self.drawer_panel.isVisible()
        self.drawer_panel.setVisible(expanded)
        self.drawer_toggle.setText("▴ 收起" if expanded else "▾ 展开")

    def _refresh_sidebar_tags(self):
        """兼容旧接口：标签筛选已并入左侧导航树，内容变了才重建计数。"""
        self._refresh_nav_if_changed()

    def _filter_by_tag(self, tag, checked):
        if checked:
            self._nav_scope = {"kind": "tag", "key": tag}
            if not self.drawer_panel.isVisible():
                self._toggle_drawer()
        else:
            self._nav_scope = {"kind": "all", "key": ""}
        self._refresh_pills()
        self._refresh_host_browser()

    def _build_dock(self):
        self.dock = QDockWidget("快捷命令管理", self)
        self.dock.setObjectName("commandDock")
        content = QWidget()
        dock_root = QVBoxLayout(content)
        dock_root.setContentsMargins(8, 8, 8, 8)
        dock_root.setSpacing(6)
        tip = QLabel("本工具独立命令库：%s" % COMMANDS_PATH.name)
        tip.setObjectName("field")
        dock_root.addWidget(tip)
        self.dock_list = QListWidget()
        self.dock_list.itemDoubleClicked.connect(lambda: self._send_dock_item())
        dock_root.addWidget(self.dock_list, 1)
        row = QHBoxLayout()
        for label, slot in (
            ("新建", self._add_command), ("编辑", self._edit_command),
            ("删除", self._delete_command), ("发送", self._send_dock_item),
            ("填入", self._fill_dock_item),
        ):
            btn = QPushButton(label)
            if label == "发送":
                self.dock_send_btn = btn
            btn.setProperty("role", "pill")
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(slot)
            row.addWidget(btn)
        dock_root.addLayout(row)
        self.dock.setWidget(content)
        self.addDockWidget(Qt.RightDockWidgetArea, self.dock)
        self.dock.hide()

    def _toggle_dock(self):
        self.dock.setVisible(not self.dock.isVisible())
        if self.dock.isVisible():
            self._refresh_dock()

    # ---------------- pill / dock ----------------
    def _clear_layout(self, layout):
        # 两阶段清空：先把所有 QLayoutItem 一次性取出（此刻布局已空），再统一
        # 解绑销毁。若边取边 setParent，每次解绑都会让布局遍历剩余 N-1 个
        # item，命令多时累积 O(n²)（实测 800 万次 itemAt、点击卡死数秒）。
        taken = []
        while layout.count():
            taken.append(layout.takeAt(layout.count() - 1))
        for item in taken:
            widget = item.widget()
            if widget is not None:
                # 先隐藏再挂回父窗口：直接 setParent(None) 会短暂变成顶层窗口闪一下
                widget.hide()
                widget.setParent(self)
                widget.deleteLater()

    def _visible_commands(self):
        """单遍筛选 + 指纹缓存：范围/搜索/环境不变时直接复用上次结果。"""
        env = self._active_host().get("env", "")
        scope = self._nav_scope
        fp = (command_fingerprint(self.commands, self.settings), env,
              self.search_text, scope["kind"], scope["key"])
        if self._visible_cache is not None and self._visible_cache[0] == fp:
            return self._visible_cache[1]
        items = [c for c in self.commands if command_allowed(c, env)]
        kind, key = scope["kind"], scope["key"]
        if kind == "tag":
            items = [c for c in items if any(tag_prefix_match(t, key) for t in c.get("tags", []))]
        elif kind == "group":
            items = [c for c in items if key in (c.get("tags") or [])]
        elif kind == "frequent":
            ids = self._frequent_ids()
            items = [c for c in items if c["id"] in ids]
        elif kind == "recent":
            items = [c for c in items if c["id"] in self.recent_ids]
        elif kind == "set":
            pairs = set_member_ids(all_sets(self.settings), key)
            ids = {cid for k, cid in pairs if k == "cmd"}
            items = [c for c in items if c["id"] in ids]
        elif kind == "smart":
            smart = next((s for s in self.settings["smarts"]
                          if isinstance(s, dict) and s.get("id") == key), None)
            if smart is not None:
                items = [c for c in items if smart_match(c, smart.get("expr", ""))]
        elif kind == "sets":
            # 分区标题与单个集合同口径：只显示任一收藏集里的命令，空库即空。
            sets = all_sets(self.settings)
            pairs = [p for st in sets for p in set_member_ids(sets, st.get("id", ""))]
            ids = {cid for k, cid in pairs if k == "cmd"}
            items = [c for c in items if c["id"] in ids]
        elif kind == "smarts":
            rules = [s for s in self.settings["smarts"] if isinstance(s, dict)]
            items = [c for c in items
                     if any(smart_match(c, s.get("expr", "")) for s in rules)]
        elif kind == "tags":
            items = [c for c in items if c.get("tags")]
        if self.search_text:
            words = self.search_text.split()
            filtered = []
            for c in items:
                # 关键词命中任意字段即可；多词仍需全部命中（与主机搜索同口径）。
                hay = " ".join(str(v) for v in (
                    c.get("alias", ""), c.get("body", ""), c.get("note", ""),
                    " ".join(c.get("tags", [])))).lower()
                if all(w in hay for w in words):
                    filtered.append(c)
            items = filtered
        items = items[:MAX_COMMAND_RESULTS]
        self._visible_cache = (fp, items)
        return items

    def _frequent_ids(self):
        rows = []
        for cid, info in self.settings["usage"].items():
            if isinstance(info, dict):
                rows.append((int(info.get("count", 0)), cid))
        rows.sort(reverse=True)
        return [cid for _, cid in rows[:20]]

    def _make_pill(self, cmd):
        risky = bool(risk_labels(cmd["body"]))
        pill = QPushButton(cmd["alias"])
        pill.setProperty("role", "pill")
        pill.setProperty("tone", "risk" if risky else str(tag_tone(cmd["tags"][0] if cmd["tags"] else "其他")))
        pill.setIcon(nav_icon("risk" if risky else "commands", 13))
        pill.setCursor(Qt.PointingHandCursor)
        note_parts = ["点击直接发送", "命令：" + cmd["body"]]
        if cmd.get("note"):
            note_parts.append("描述：" + cmd["note"])
        if cmd.get("tags"):
            note_parts.append("标签：" + " / ".join(cmd["tags"]))
        if cmd.get("envs"):
            note_parts.append("适用环境：" + "、".join(cmd["envs"]))
        pill.setToolTip("\n".join(note_parts))
        pill.clicked.connect(lambda checked=False, c=cmd: self._send_command(c))
        return pill

    def _pill_signature(self):
        """影响 pill 展示的全部输入；命中缓存即可整组复用，切 tab 不再建按钮。"""
        env = self._active_host().get("env", "")
        return (command_fingerprint(self.commands, self.settings), env,
                self.search_text, self._nav_scope.get("kind"), self._nav_scope.get("key"))

    def _build_pill_widgets(self):
        """只创建控件、不碰布局；缓存后按会话 id 复用。"""
        main, drawer = [], []
        quick_label = QLabel("快捷命令")
        quick_label.setObjectName("quickLabel")
        main.append(quick_label)
        groups = {}
        for cmd in self._visible_commands():
            groups.setdefault(cmd["tags"][0] if cmd["tags"] else "其他", []).append(cmd)
        ordered = [cmd for tag in sorted(groups) for cmd in groups[tag]]
        for tag in sorted(groups):
            head = QLabel(tag if len(tag) <= 8 else tag[:7] + "…")
            head.setObjectName("pillGroup")
            head.setProperty("role", "pill")
            head.setProperty("tone", str(tag_tone(tag)))
            head.setToolTip("标签：%s（%d 条）" % (tag, len(groups[tag])))
            main.append(head)
            for cmd in groups[tag]:
                main.append(self._make_pill(cmd))
                # 每条命令配一个「填入」按钮：把 body 放进输入区，改完再发送
                fill = QPushButton("填入")
                fill.setProperty("role", "fill")
                fill.setCursor(Qt.PointingHandCursor)
                fill.setToolTip("填入输入区编辑后再发送：\n%s" % cmd["body"])
                fill.clicked.connect(lambda checked=False, c=cmd: self._fill_command(c))
                main.append(fill)
        add_btn = QPushButton("＋ 添加快捷命令")
        add_btn.setProperty("role", "pill")
        add_btn.setCursor(Qt.PointingHandCursor)
        add_btn.setToolTip("新增一条快捷命令（Ctrl+Shift+C）")
        add_btn.clicked.connect(self._add_command)
        main.append(add_btn)

        # 折叠态抽屉行：各标签组前几条，一眼可点；展开态走上方分组面板
        for cmd in ordered[:8]:
            drawer.append(self._make_pill(cmd))
        more = len(ordered) - 8
        if more > 0:
            tail = QPushButton("…+%d" % more)
            tail.setProperty("role", "pill")
            tail.setProperty("tone", "dim")
            tail.setCursor(Qt.PointingHandCursor)
            tail.clicked.connect(self._toggle_drawer)
            drawer.append(tail)
        return main, drawer, len(ordered)

    @staticmethod
    def _detach_pills(layout):
        widgets = []
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widgets.append(widget)
        return widgets

    def _install_pills(self, main, drawer, count):
        """批量换入控件；宿主隐藏 + FlowLayout batch 期间只重排一次。"""
        hosts = [self.pill_host, self.drawer_pills_host]
        visible = [not h.isHidden() for h in hosts]
        for host, shown in zip(hosts, visible):
            if shown:
                host.hide()
        self.pills_layout.setBatch(True)
        self.drawer_pills_layout.setBatch(True)
        try:
            detached = self._detach_pills(self.pills_layout) + self._detach_pills(self.drawer_pills_layout)
            owned = {id(w) for entry in self._pill_cache.values()
                     for w in (entry[1] + entry[2])}
            for widget in detached:            # 释放不属于任何缓存的旧控件
                if id(widget) not in owned:
                    widget.deleteLater()
            for widget in main:
                self.pills_layout.addWidget(widget)
            for widget in drawer:
                self.drawer_pills_layout.addWidget(widget)
            # detach 时显式 hide() 过，addWidget 不保证恢复可见；
            # 否则快捷命令区会出现「控件还在但看不到」。
            for widget in main + drawer:
                widget.show()
            if getattr(self, "pending_risk", None) is not None:
                for widget in main + drawer:
                    _safe_set_enabled(widget, False)
            self.drawer_toggle.setText(
                ("▴ 收起" if self.drawer_panel.isVisible() else "▾ 展开（%d 条，按标签分组）" % count)
                if count else "▾ 展开")
        finally:
            self.pills_layout.setBatch(False)
            self.drawer_pills_layout.setBatch(False)
            for host, shown in zip(hosts, visible):
                if shown:
                    host.show()
            self.pill_host.updateGeometry()
            self.drawer_pills_host.updateGeometry()

    def _refresh_pills(self):
        sig = self._pill_signature()
        sid = self.active_id or "none"
        cached = self._pill_cache.get(sid)
        if cached is None or cached[0] != sig:
            if cached is not None:                 # 命令/范围变了：只淘汰该会话这一组
                for widget in cached[1] + cached[2]:
                    widget.deleteLater()
            self._pill_cache[sid] = (sig,) + self._build_pill_widgets()
            # 会话很多时只保留最近若干组，避免长期驻留内存
            while len(self._pill_cache) > 8:
                old_sid = next(iter(self._pill_cache))
                if old_sid == sid:
                    break
                entry = self._pill_cache.pop(old_sid)
                for widget in entry[1] + entry[2]:
                    widget.deleteLater()
        entry = self._pill_cache[sid]
        self._install_pills(entry[1], entry[2], entry[3])
        # 切 tab / 搜索防抖不再全量重建导航树；只有内容指纹变化才重建。
        self._refresh_nav_if_changed()

    def _refresh_dock(self):
        self.dock_list.clear()
        for cmd in self.commands:
            item = QListWidgetItem("%s     %s" % (cmd["alias"], cmd["tags"][0] if cmd["tags"] else ""))
            item.setData(Qt.UserRole, cmd)
            self.dock_list.addItem(item)
        if self.commands and self.dock_list.currentRow() < 0:
            self.dock_list.setCurrentRow(0)

    def _current_dock_command(self):
        item = self.dock_list.currentItem()
        return item.data(Qt.UserRole) if item else None

    def _persist_commands(self):
        self._invalidate_derived()
        err = save_json(COMMANDS_PATH, {"version": 1, "commands": self.commands})
        if err:
            self._status("命令库保存失败：%s" % err, 10000)
            return False
        self._refresh_pills()
        self._refresh_dock()
        return True

    def _command_dialog(self, cmd=None, preset_tag=None):
        preset = cmd or {"id": unique_id(self.commands), "alias": "", "body": "",
                         "tags": [preset_tag] if preset_tag else [], "note": ""}
        all_tags = all_tag_names(self.hosts, self.commands, self.settings)
        stats = sorted(self._tag_stats().items(),
                       key=lambda item: (-(item[1]["hosts"] + item[1]["commands"]), item[0]))
        notes = {k: (v.get("note", "") if isinstance(v, dict) else "") for k, v in
                 self.settings["tag_defs"].items()}
        dlg = SshCommandDialog(self, preset, all_tags, is_new=cmd is None,
                               tag_stats=stats, tag_notes=notes)
        if dlg.exec() != QDialog.Accepted:
            return
        result = dlg.result_command
        if dlg.action == "delete":
            self.commands = [c for c in self.commands if c["id"] != result["id"]]
        else:
            created = list(getattr(dlg, "extra_tags", []))
            self._adopt_tags(created + result.get("tags", []))
            hit = next((c for c in self.commands if c["id"] == result["id"]), None)
            if hit is None:
                self.commands.append(result)
            else:
                hit.update(result)
            self._persist_settings()
            self._invalidate_derived()
        self._persist_commands()
        self._status("快捷命令已%s" % ("删除" if dlg.action == "delete" else "保存"))

    def _add_command(self):
        self._command_dialog()

    def _edit_command(self):
        cmd = self._current_dock_command()
        if cmd is None:
            QMessageBox.information(self, "编辑命令", "请先选中一条命令。")
            return
        self._command_dialog(cmd)

    def _delete_command(self):
        cmd = self._current_dock_command()
        if cmd is None:
            QMessageBox.information(self, "删除命令", "请先选中一条命令。")
            return
        self._command_dialog(cmd)

    def _send_dock_item(self):
        cmd = self._current_dock_command()
        if cmd:
            self._send_command(cmd)

    def _fill_dock_item(self):
        cmd = self._current_dock_command()
        if cmd:
            self._fill_command(cmd)

    def _fill_command(self, cmd):
        """把命令体放进主输入区（不发送），光标落末尾方便直接改参数。"""
        self._fill_text(expand_template(cmd["body"], self._active_host()), cmd["alias"])
        self._remember_command(cmd["id"])

    def _fill_text(self, text, source="命令"):
        self.input_edit.setText(text)
        self.input_edit.setCursorPosition(len(text))
        self.input_edit.setFocus()
        session = self._active_session()
        if session is not None:
            session.draft = text
        self._status("已填入「%s」到输入区，编辑后回车发送" % source)

    def _active_host(self):
        session = self._active_session()
        return session.host if session is not None else {}

    # ---------------- 会话 ----------------
    def _active_session(self):
        for s in self.sessions:
            if id(s) == self.active_id:
                return s
        return None

    def _open_host_session(self, host):
        """所有「连接此主机」入口共用：已有会话则激活，不再重复开 tab。"""
        existing = next((s for s in self.sessions if s.host["id"] == host["id"]), None)
        if existing is not None:
            pending = self.pending_risk
            if pending is not None and pending.get("session") is not existing:
                self._status("高危命令待确认，已阻止切换会话；请先确认或取消", 8000)
                self.risk_hint.setText("⚠ 高危命令待确认，禁止切换会话")
                return existing
            self._activate(existing)
            self._status("已切换到现有会话：%s" % host["name"])
            return existing
        return self._create_session(host)

    def _new_session_dialog(self):
        connected = {h["id"] for h in self.hosts for s in self.sessions
                     if s.host["id"] == h["id"] and s.state in ("connecting", "connected")}
        dlg = HostDialog(self, self.hosts, connected)
        if dlg.exec() != QDialog.Accepted or dlg.selected is None:
            return
        self._open_host_session(dlg.selected)

    @staticmethod
    def _session_label(session):
        return session.host["name"] + ("  ●" if session.state == "connected" else "")

    def _rebuild_session_bar(self):
        """每个连接一个可关闭 tab；测试直接改 sessions 时也能安全重建。"""
        if not hasattr(self, "session_bar"):
            return
        self.session_bar.blockSignals(True)
        while self.session_bar.count():
            self.session_bar.removeTab(0)
        self._tab_ids = []
        for session in self.sessions:
            idx = self.session_bar.addTab(self._session_label(session))
            self._tab_ids.append(id(session))
            self.session_bar.setTabData(idx, id(session))
        active = self._active_session()
        if active is not None and id(active) in self._tab_ids:
            self.session_bar.setCurrentIndex(self._tab_ids.index(id(active)))
        self.session_bar.blockSignals(False)
        self.session_bar.setVisible(bool(self.sessions))

    def _refresh_session_bar_states(self):
        if not hasattr(self, "session_bar"):
            return
        for idx, sid in enumerate(getattr(self, "_tab_ids", [])):
            session = next((s for s in self.sessions if id(s) == sid), None)
            if session is None:
                continue
            self.session_bar.setTabText(idx, self._session_label(session))
            color = "#34d399" if session.state == "connected" else (
                "#fbbf24" if session.state in ("connecting", "idle") else "#8b93a5")
            self.session_bar.setTabTextColor(idx, QColor(color))

    def _on_tab_changed(self, index):
        if not (0 <= index < len(getattr(self, "_tab_ids", []))):
            return
        sid = self._tab_ids[index]
        session = next((s for s in self.sessions if id(s) == sid), None)
        if session is not None and id(session) != self.active_id:
            self._activate(session)

    def _on_tab_close_requested(self, index):
        if not (0 <= index < len(getattr(self, "_tab_ids", []))):
            return
        sid = self._tab_ids[index]
        session = next((s for s in self.sessions if id(s) == sid), None)
        if session is not None:
            self._close_session(session)

    def _create_session(self, host):
        # 新建入口与 _activate/_open_host_session 共用单槽守卫：确认期间不许
        # 借「连接」按钮另开会话，否则 tab 出现而 active_id 仍指旧会话。
        if self._pending_risk_guard():
            return None
        session = Session(host, self)
        view = TerminalView()
        view.zoom = self.ui_font_scale       # 新会话沿用已持久化的字体档位
        view.setFont(QFont("Consolas", max(8, 10 + view.zoom)))
        view.setToolTip(
            "简化 VT：颜色 / \\r 行覆盖 / 清屏可用；vim、top 等全屏程序请用「外部终端」。")
        tab = SessionTab(session)
        self.sessions.append(session)
        self.views[id(session)] = view
        self.tabs[id(session)] = tab
        self.tabs_layout.insertWidget(self.tabs_layout.count() - 1, tab)  # 保持在 stretch 之前
        view_index = self.stack.addWidget(view)
        view.setProperty("view_index", view_index)
        session.data_received.connect(lambda s, data: self._on_data(s, data), Qt.QueuedConnection)
        view.receipt_ready.connect(
            lambda token, code, elapsed, s=session: self._on_receipt(s, token, code, elapsed),
            Qt.QueuedConnection)
        session.state_changed.connect(self._on_state, Qt.QueuedConnection)
        session.password_needed.connect(self._on_password, Qt.QueuedConnection)
        session.host_key_changed.connect(self._on_host_key_changed, Qt.QueuedConnection)
        tab.activated.connect(self._activate)
        tab.reconnect_clicked.connect(self._reconnect)
        tab.close_clicked.connect(self._close_session)
        self._rebuild_session_bar()
        self._activate(session)
        self._rebuild_nav()
        session.connect()
        self._status("正在连接 %s …" % session.target)

    def _restore_tab_selection(self):
        """切会话被拒时把 tab 栏拉回真正活动的会话，避免界面与 active_id 脱节。"""
        if not hasattr(self, "session_bar"):
            return
        active = self._active_session()
        if active is not None and id(active) in getattr(self, "_tab_ids", []):
            self.session_bar.blockSignals(True)
            self.session_bar.setCurrentIndex(self._tab_ids.index(id(active)))
            self.session_bar.blockSignals(False)

    def _activate(self, session):
        if session is None or id(session) not in self.tabs:
            return
        pending = self.pending_risk
        if pending is not None and pending.get("session") is not session:
            # 高危确认尚未结算：禁止切到别的会话，杜绝命令落到非预期目标。
            self._status("高危命令待确认，已阻止切换会话；请先确认或取消", 8000)
            self.risk_hint.setText("⚠ 高危命令待确认，禁止切换会话")
            self._restore_tab_selection()
            return
        previous = self._active_session()
        if previous is not None and previous is not session:
            previous.draft = self.input_edit.text()   # 草稿留在原会话，绝不跟人跑
        self.active_id = id(session)
        for sid, tab in self.tabs.items():
            tab.set_active(sid == self.active_id)
        if id(session) in getattr(self, "_tab_ids", []):
            self.session_bar.blockSignals(True)
            self.session_bar.setCurrentIndex(self._tab_ids.index(id(session)))
            self.session_bar.blockSignals(False)
        self._refresh_session_bar_states()
        self.stack.setCurrentIndex(self.views[self.active_id].property("view_index"))
        self.prompt_label.setText("%s@%s:~$ " % (session.host["user"], session.host["host"]))
        self.prompt_label.setProperty("state", "active")
        refresh_style(self.prompt_label)
        self.target_chip.setText("→ %s" % session.host["name"])
        self.header_dot.setProperty("state", session.state)
        refresh_style(self.header_dot)
        self.header_name.setText(session.host["name"])
        self.header_meta.setText("%s · %s · invoke_shell · 200×50" % (
            session.target, session.host.get("env", "未标注")))
        self.input_edit.bind(session.history, session.draft)
        self._sync_pin_button(session)
        self._refresh_pills()
        self._tick()

    def _cancel_auto_reconnect(self, session):
        """撤销尚未触发的自动重连：关闭会话后绝不允许再发起连接。"""
        timer = getattr(session, "auto_reconnect_timer", None)
        if timer is None:
            return
        timer.stop()
        try:
            timer.timeout.disconnect()
        except (TypeError, RuntimeError):
            pass
        session.auto_reconnect_timer = None

    def _schedule_auto_reconnect(self, session):
        """timer 挂在 session 上（随对象销毁），close 时可精确撤销。"""
        self._cancel_auto_reconnect(session)
        timer = QTimer(session)
        timer.setSingleShot(True)
        timer.timeout.connect(lambda: self._auto_reconnect_timeout(session))
        session.auto_reconnect_timer = timer
        timer.start(800)

    def _auto_reconnect_timeout(self, session):
        session.auto_reconnect_timer = None
        # 800ms 内会话可能已被关闭：必须确认仍归本窗口容器所有，杜绝幽灵连接。
        if session not in self.sessions or id(session) not in self.views:
            return
        self._reconnect(session, auto=True)

    def _reconnect(self, session, auto=False):
        if session.state in ("connecting", "connected"):
            self._status("%s 已在连接中" % session.host["name"])
            return
        if auto:
            # 断线后用内存里的密码自动重试一次；再失败才走密码框
            session.connect(password=session.password, auto_retry=True)
        else:
            session.auto_retry_used = False
            session.connect()
        self._status("正在重连 %s …" % session.target)

    def _close_session(self, session):
        if session is None:
            return
        if self.pending_risk is not None:
            self._cancel_pending_risk("会话已关闭，待确认的高危命令已取消（未发送）")
        self._cancel_session_receipts(session, "会话已关闭")
        self._cancel_auto_reconnect(session)
        session.close()
        self._pill_cache.pop(id(session), None)
        tab = self.tabs.pop(id(session), None)
        view = self.views.pop(id(session), None)
        if tab is not None:
            self.tabs_layout.removeWidget(tab)
            tab.hide()
            tab.setParent(self)
            tab.deleteLater()
        if view is not None:
            self.stack.removeWidget(view)
            view.hide()
            view.setParent(self)
            view.deleteLater()
        if session in self.sessions:
            self.sessions.remove(session)
        session.deleteLater()
        self._rebuild_session_bar()
        if self.active_id == id(session):
            self.active_id = None
            if self.sessions:
                self._activate(self.sessions[-1])
            else:
                self.stack.setCurrentIndex(self.empty_index)
                self.status_bar.clearMessage()
        self._rebuild_nav()
        if self.sessions:
            self._status("会话已关闭：%s" % session.host["name"])

    def _on_state(self, session, state, reason):
        tab = self.tabs.get(id(session))
        if tab is not None:
            tab.set_state(state)
        if session is self._active_session():
            self.header_dot.setProperty("state", state)
            refresh_style(self.header_dot)
        view = self.views.get(id(session))
        if session is self._active_session():
            self._sync_pin_button(session)
        if state == "connected":
            _log_event("会话建立 · %s · %s" % (session.host["name"], session.target))
            rotate_log_if_needed()
            self._status("已连接 %s · %s" % (session.host["name"], session.target))
        elif state in ("disconnected", "idle"):
            if view is not None and reason:
                view.append_system("%s · %s" % (state == "idle" and "空闲自动断开" or "连接断开", reason),
                                   "#f87171")
            _log_event("断开 · %s · %s · %s" % (
                session.host["name"], session.target, reason or "远端关闭"))
            self._cancel_session_receipts(session, "连接断开")
            rotate_log_if_needed()             # 收尾 flush 后静默轮转
            session.close_resources()
            # 密码型会话意外断线：静默重试一次，失败后 worker 会发密码框信号
            if (session.password and not session.auto_retry_used and state == "disconnected"
                    and ("连接中断" in reason or "远端关闭" in reason or "发送失败" in reason)):
                self._schedule_auto_reconnect(session)
            self._status("%s：%s" % (session.host["name"], reason or "已断开"), 8000)
        else:
            self._status("连接中 %s …" % session.target)
        self._refresh_session_bar_states()
        self._tick()

    def _on_password(self, session):
        pwd, ok = QInputDialog.getText(
            self, "SSH 密码", "%s@%s 的密码：" % (session.host["user"], session.host["host"]),
            QLineEdit.Password,
        )
        if ok and pwd:
            session.auto_retry_used = False
            session.connect(password=pwd)
        else:
            session._set_state("disconnected", "已取消密码输入")

    def _on_host_key_changed(self, session, hostname, old_fp, new_fp):
        """指纹变化弹确认；无论用户怎么选/弹窗异常都置 event，连接线程不悬挂。"""
        decision = getattr(session, "_host_key_decision", None)
        if decision is None:
            return
        try:
            text = ("主机 %s 的密钥指纹发生变化：\n旧：%s\n新：%s\n\n"
                    "可能是主机重装或中间人攻击。是否接受新密钥并继续连接？"
                    % (hostname, old_fp, new_fp))
            answer = QMessageBox.question(self, "主机密钥变更", text,
                                          QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            decision["accepted"] = (answer == QMessageBox.Yes)
        finally:
            decision["event"].set()

    def _on_data(self, session, data):
        view = self.views.get(id(session))
        if view is not None:
            view.append_bytes(data)

    # ---------------- 发送 ----------------
    def _pending_risk_guard(self):
        """高危确认单槽：有未处理命令时拒绝新命令，绝不静默覆盖前一条。"""
        # getattr 兼容桩对象：没有 pending_risk 的测试桩按「无待确认」处理。
        if getattr(self, "pending_risk", None) is None:
            return False
        self._status("已有高危命令待确认，请先确认或取消，再发送新命令", 8000)
        self.risk_hint.setText("⚠ 已有高危命令待确认，先确认/取消再发送")
        return True

    def _cancel_pending_risk(self, message="已取消高危命令"):
        """统一的强制取消入口：清状态、放开输入、给出明确提示。"""
        self.pending_risk = None
        self.safety_bar.hide()
        self.risk_hint.setText("")
        _set_risk_entries_enabled(self, True)
        self._status(message, 8000)

    def _send_command(self, cmd):
        if self._pending_risk_guard():
            return
        session = self._active_session()
        if session is None:
            self._status("没有活动会话，请先「＋ 会话」", 3000)
            return
        if session.state != "connected":
            self._status("当前会话未连接（%s）" % session.state, 3000)
            return
        body = expand_template(cmd["body"], session.host)
        if not self._risk_gate(session, body, cmd["alias"]):
            return
        self._remember_command(cmd["id"])
        lines = body.splitlines()
        if self.receipt_enabled and len(lines) == 1 and lines[0].strip():
            self._send_receipt(session, lines[0], "快捷命令 · %s" % cmd["alias"])
        else:
            _log_event("> 快捷命令 · %s" % cmd["alias"])
            for line in lines:
                if session.send_text(line + "\n"):
                    _log_event("> " + line)
        self.input_edit.setFocus()
        self._status("已发送「%s」→ %s" % (cmd["alias"], session.host["name"]))

    def _send_typed(self):
        if self._pending_risk_guard():
            return
        text = self.input_edit.text()
        session = self._active_session()
        if session is None or session.state != "connected":
            self._status("当前没有已连接的会话", 3000)
            return
        if not text:
            return
        text = expand_template(text, session.host)
        if not self._risk_gate(session, text, "输入区"):
            return
        self.input_edit.remember(text)
        lines = text.splitlines()
        if self.receipt_enabled and len(lines) == 1 and lines[0].strip():
            self._send_receipt(session, lines[0], "输入命令")
        elif session.send_text(text + "\n"):
            _log_event("> " + text.replace("\r", " ").replace("\n", " "))
        session.draft = ""
        self.input_edit.clear()
        self.input_edit.setFocus()

    # ---------------- 风险拦截与执行回执 ----------------
    def _remember_command(self, cid):
        if cid in self.recent_ids:
            self.recent_ids.remove(cid)
        self.recent_ids.insert(0, cid)
        self.recent_ids = self.recent_ids[:30]
        usage = self.settings["usage"]
        row = usage.get(cid) if isinstance(usage.get(cid), dict) else {}
        row["count"] = int(row.get("count", 0)) + 1
        row["last_ts"] = time.time()
        usage[cid] = row
        self.settings["recent_ids"] = list(self.recent_ids)
        self._visible_cache = None
        self._schedule_usage_persist()
        # 常用/最近的子节点由导航指纹决定：只写数据不刷 UI 时，
        # 用户要等切 tab / 点导航才看到更新。指纹未变时此调用是 O(1)。
        if hasattr(self, "_refresh_nav_if_changed"):
            self._refresh_nav_if_changed()

    def _risk_gate(self, session, text, source, cmd_id=None):
        """高危命令先拦截，返回 True 表示可以直接发送。"""
        if self._pending_risk_guard():
            return False
        hits = risk_hits(text)
        labels = [label for label, _line in hits]
        if not labels:
            return True
        self.pending_risk = {"session": session, "text": text, "source": source,
                             "labels": labels, "cmd_id": cmd_id}
        prod = session.host.get("env") == "生产"
        multiline = "\n" in text or "\r" in text
        shown = "、".join(("%s（第%d行）" % (label, line) if multiline else label)
                          for label, line in hits)
        self.safety_text.setText("高危命令（%s）· 目标 %s（%s）· 来源 %s" % (
            shown, session.host["name"], session.host.get("env", "未标注"), source))
        self.risk_hint.setText("⚠ 高危命令（%s）待确认" % shown)
        self.safety_confirm.setVisible(prod)
        self.safety_confirm.setChecked(False)
        self.risk_send_btn.setEnabled(not prod)   # 生产必须重新勾选，不能沿用上次状态
        _set_risk_entries_enabled(self, False)        # 确认期间关闭全部发送入口
        self.safety_bar.show()
        self._status("高危命令已拦截：确认后才会发送", 10000)
        return False

    def _safety_fill(self):
        pending = self.pending_risk
        if pending is None:
            return
        self.safety_bar.hide()
        self.risk_hint.setText("")
        self.pending_risk = None
        _set_risk_entries_enabled(self, True)
        self.input_edit.setText(pending["text"])
        self.input_edit.setFocus()
        session = pending["session"]
        session.draft = self.input_edit.text()
        self._status("已填入输入区，未发送")

    def _safety_send(self):
        pending = self.pending_risk
        if pending is None:
            return
        if self.safety_confirm.isVisible() and not self.safety_confirm.isChecked():
            return
        session, text = pending["session"], pending["text"]
        # 结算前再校验一次目标：直接读当前活动会话，这是发送前最后一道防误发校验。
        # 获取异常或目标不匹配一律按「取消发送」处理，绝不回落到 pending 里的 session。
        try:
            active = self._active_session()
        except Exception:
            active = None
        sessions = getattr(self, "sessions", None)
        if active is not session or not isinstance(sessions, (list, tuple)) or session not in sessions:
            self._cancel_pending_risk("目标会话已变更或无法校验，已取消高危命令（未发送）")
            return
        if session.state != "connected":
            self.pending_risk = None
            _set_risk_entries_enabled(self, True)
            self.safety_bar.hide()
            self.risk_hint.setText("")
            self._status("目标会话已断开，未发送", 5000)
            return
        self.safety_bar.hide()
        self.risk_hint.setText("")
        self.pending_risk = None
        _set_risk_entries_enabled(self, True)
        _log_event("> 高危命令已确认 · %s · %s" % (session.host["name"], text.replace("\n", " ")))
        lines = text.splitlines()
        if self.receipt_enabled and len(lines) == 1 and lines[0].strip():
            self._send_receipt(session, lines[0], "高危命令 · %s" % pending["source"])
        else:
            for line in lines:
                if session.send_text(line + "\n"):
                    _log_event("> " + line)
        if pending["cmd_id"]:
            self._remember_command(pending["cmd_id"])
        else:
            session.history.append(text)
            self.input_edit.clear()
        self._status("已确认发送 → %s" % session.host["name"])

    def _safety_cancel(self):
        self._cancel_pending_risk()
        self.input_edit.setFocus()

    def _cancel_session_receipts(self, session, reason):
        """断线/关闭/中断时清理该会话全部未结算回执，杜绝 token 泄漏。"""
        tokens = [t for t, info in self.pending_receipts.items()
                  if info.get("session") is session]
        if not tokens:
            return
        view = self.views.get(id(session))
        for token in tokens:
            self.pending_receipts.pop(token, None)
            if view is not None and token in view.receipts:
                view.cancel_receipt(token, reason)
        if view is not None:
            view.append_system("%s · %d 条未结算回执已清理" % (reason, len(tokens)), "#f87171")
        _log_event("━ 清理未结算回执 · %s · %d 条 · %s" % (
            session.host.get("name", "?"), len(tokens), reason))

    def _send_receipt(self, session, command, source):
        """单行命令的执行回执：包装命令的回显会被终端视图还原成原命令。"""
        token = uuid.uuid4().hex[:8]
        view = self.views.get(id(session))
        if view is None:
            return
        if session.receipt_supported is False:
            # cmd / PowerShell 主机不认 printf/$? 包装：整段会原样失败。
            # 退化成普通发送，只在首次提示一次，不产生假的退出码。
            if not session.receipt_degrade_notified:
                session.receipt_degrade_notified = True
                view.append_system("远端非 bash，已自动关闭执行回执；命令按原样发送", "#f5c04e")
            if session.send_text(command + "\n"):
                _log_event("━ 启动（无回执） · %s · %s · %s" % (
                    session.host["name"], source, command))
            return
        if not _receipt_wrapper_safe(command):
            # # 注释 / 续行 / 奇数引号会吞掉 CPE：宁可没有回执，也不留悬挂 token。
            if not getattr(session, "receipt_unsafe_notified", False):
                session.receipt_unsafe_notified = True
                view.append_system("命令含注释/续行/未闭合引号，已按无回执发送（避免悬挂标记）",
                                   "#f5c04e")
            if session.send_text(command + "\n"):
                _log_event("━ 启动（无回执） · %s · %s · %s" % (
                    session.host["name"], source, command))
            return None
        prompt = "%s@%s:~$ " % (session.host["user"], session.host["host"])
        view.register_receipt(token, prompt + command)
        # 显式换行而非分号：即便命令里有行尾结构，也不会把 CPE 接到同一行。
        wrapped = ("printf '\\001CPB %s\\002\\n'\n%s\n__cp_rc=$?\n"
                   "printf '\\001CPE %s %%d\\002\\n' \"$__cp_rc\"\n" % (token, command, token))
        if session.send_text(wrapped + "\n"):
            self.pending_receipts[token] = {"session": session, "text": command,
                                            "source": source, "sent_at": time.monotonic()}
            _log_event("━ 启动 · %s · %s · %s" % (session.host["name"], source, command))
            return token
        # 发送失败时包装命令根本没上线，回执永远不会回来：当场撤销登记。
        if token in view.receipts:
            view.cancel_receipt(token, "发送失败")
        return None

    def _check_receipt_timeouts(self):
        """本地兜底结算：远端没回 CPE 也要释放 token，不能挂到断线。"""
        now = time.monotonic()
        for token, info in list(self.pending_receipts.items()):
            if now - info.get("sent_at", now) < self.RECEIPT_TIMEOUT:
                continue
            session = info.get("session")
            view = self.views.get(id(session)) if session is not None else None
            self.pending_receipts.pop(token, None)
            if view is not None:
                view.cancel_receipt(token, "回执超时")
                view.append_system("回执超时（%ds）· 已本地兜底结算，退出码未知"
                                   % self.RECEIPT_TIMEOUT, "#f5c04e")
            _log_event("━ 超时 · %s · %s · 本地兜底结算" % (
                session.host.get("name", "?") if session is not None else "?", info.get("text", "")))

    def _on_receipt(self, session, token, code, elapsed):
        info = self.pending_receipts.pop(token, None)
        if info is None:
            return
        view = self.views.get(id(session))
        if view is not None:
            if code == 0:
                view.append_system("退出码 0 · 耗时 %.1fs" % elapsed, "#34d399")
            elif code == -1:
                view.append_system("已中断 · 无退出码 · 耗时 %.1fs" % elapsed, "#f87171")
            else:
                view.append_system("退出码 %d · 耗时 %.1fs" % (code, elapsed), "#f87171")
        _log_event("━ 结束 · %s · 退出码 %s · 耗时 %.1fs" % (
            session.host["name"], code if code >= 0 else "无", elapsed))
        if token in getattr(self, "_batch_receipts", {}):
            name = self._batch_receipts.pop(token)
            left = len(self._batch_receipts)
            self._status("批量回执：%s · 退出码 %s · 耗时 %.1fs（剩余 %d 台）" % (
                name, code if code >= 0 else "无", elapsed, left), 8000)

    def _toggle_receipt(self, checked):
        self.receipt_enabled = checked
        ui = self.settings.setdefault("ui", {})
        if isinstance(ui, dict):
            ui["receipt"] = bool(checked)
        self._persist_settings()
        self._status("执行回执已%s（仅影响单行命令发送）" % ("开启" if checked else "关闭"))

    def _send_control(self, raw, label):
        session = self._active_session()
        if session is None or session.state != "connected":
            self._status("当前没有已连接的会话", 3000)
            return
        if session.send_text(raw):
            if raw == "\x03":
                self._cancel_session_receipts(session, "已中断")
            _log_event("> " + label)
            self._status("已发送 %s → %s" % (label, session.host["name"]))

    def _clear_display(self):
        session = self._active_session()
        view = self.views.get(id(session)) if session else None
        if view is not None:
            view.clear_display()
            self._status("本地显示区已清屏（远端会话未中断）")

    # ---------------- 命令面板 / 查找 / 导出 / 批量 ----------------
    def _open_palette(self):
        env = self._active_host().get("env", "")
        dlg = CommandPalette(self, self.commands, env, self.recent_ids)
        if dlg.exec() != QDialog.Accepted or dlg.result is None:
            return
        cmd = dlg.result
        if dlg.action == "fill":
            self._fill_command(cmd)
        else:
            self._send_command(cmd)

    def _ctrl_d_clicked(self):
        session = self._active_session()
        if session is None or session.state != "connected":
            self._status("当前没有已连接的会话", 3000)
            return
        dlg = RiskDialog(self, session.host, "Ctrl+D（EOF）将退出远端 shell",
                         ["结束会话"], "控制条")
        if dlg.exec() != QDialog.Accepted:
            return
        if dlg.choice == "fill":
            self._fill_text("exit", "Ctrl+D 对应 exit")
            return
        self._send_control("\x04", "Ctrl+D")

    def _find_in_terminal(self):
        session = self._active_session()
        view = self.views.get(id(session)) if session else None
        if view is None:
            self._status("没有活动会话可查找", 3000)
            return
        term, ok = QInputDialog.getText(self, "查找输出", "关键词（留空清除高亮）：")
        if ok:
            view.set_find_term(term.strip())
            self._status("已高亮「%s」" % term.strip() if term.strip() else "已清除查找高亮")

    def _export_terminal(self):
        session = self._active_session()
        view = self.views.get(id(session)) if session else None
        if view is None:
            self._status("没有活动会话可导出", 3000)
            return
        answer = QMessageBox.question(
            self, "导出输出", "终端内容可能含密码、令牌等敏感信息。\n确认导出到本地文件？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        default = "%s_%s.txt" % (session.host["name"], datetime.now().strftime("%Y%m%d_%H%M%S"))
        path, _ = QFileDialog.getSaveFileName(self, "导出终端输出", default, "文本文件 (*.txt)")
        if not path:
            return
        try:
            Path(path).write_text(view.export_text(), encoding="utf-8")
            self._status("已导出：%s" % path)
        except Exception as exc:
            self._status("导出失败：%s" % exc, 8000)

    def _export_document(self, path=None, fmt=None):
        """导出所有主机/SSH 链接、快捷命令与标签集合的可读文档。"""
        try:
            try:
                from .exportdoc import build_document
            except ImportError:             # 顶层 sshmap 导入路径
                from exportdoc import build_document
            try:
                from ..common import docexport
            except ImportError:             # 顶层 sshmap 导入路径
                from common import docexport
            doc = build_document(self.hosts, self.commands, self.settings)
            ok, result = docexport.export_document(
                self, doc, CFG_DIR, "SSHMap-连接手册", path=path, fmt=fmt)
        except Exception as exc:
            QMessageBox.warning(self, "导出失败", str(exc))
            return False, ""
        if ok:
            self._status("已导出连接手册（%d 台主机）：%s" % (len(self.hosts), result))
        elif result:
            QMessageBox.warning(self, "导出失败", result)
        return ok, result

    def _zoom_view(self, delta):
        session = self._active_session()
        view = self.views.get(id(session)) if session is not None else None
        if view is None:
            self._status("当前没有可缩放的终端会话", 3000)
            return False
        view.apply_zoom(delta)
        return True

    def _zoom_in(self):
        # 兼容旧入口：统一档位缩放同时同步当前终端字号。
        self.zoom_in()

    def _zoom_out(self):
        self.zoom_out()

    def _open_batch(self):
        # 单槽守卫对批量入口同样生效：pending 未结算时连对话框都不打开，
        # 更不能发出任何命令，原 pending 保持不动等待确认/取消。
        guard = getattr(self, "_pending_risk_guard", None)
        if callable(guard) and guard():
            return
        connected = [s for s in self.sessions if s.state == "connected"]
        if not connected:
            self._status("没有已连接的会话可批量发送", 4000)
            return
        dlg = BatchDialog(self, connected, self.commands)
        if dlg.exec() != QDialog.Accepted:
            return
        # 环境白名单按「目标会话环境」逐台生效：生产专用只读命令仍可正常
        # 发到生产机，但不会被误扇出到测试机/跳板机。
        selected = getattr(dlg, "selected_command", None)
        targets = list(dlg.targets)
        if selected:
            targets = [s for s in targets if command_allowed(selected, s.host.get("env", ""))]
            skipped = len(dlg.targets) - len(targets)
            if skipped:
                self._status("已按环境白名单跳过 %d 台不适用会话" % skipped, 8000)
                _log_event("━ 批量环境过滤 · 跳过 %d 台" % skipped)
        if not targets:
            self._status("所选命令不适用于任何目标环境，未发送", 5000)
            return
        # 先逐台展开模板再过闸门：主机字段里注入的 ${HOST} 值只有展开后才
        # 决定真正的 argv[0]，检查模板原文会被绕过（单行路径本来就是这个顺序）。
        bodies = []
        risks, risky_text = [], dlg.body
        for session in targets:
            text = expand_template(dlg.body, session.host)
            bodies.append((session, text))
            hits = risk_labels(text)
            if hits and not risks:
                risks, risky_text = hits, text
        if risks:
            first = targets[0]
            # 生产确认看全体目标；只取第一台会让「测试机 + 生产机」绕过保护。
            confirm = RiskDialog(self, first, risky_text, risks,
                                 "批量发送（%d 台）" % len(targets),
                                 targets=[s.host for s in targets])
            if confirm.exec() != QDialog.Accepted:
                return
            if confirm.choice == "fill":
                # 「仅填入」：把第一台目标上展开后的完整命令放进输入区，不发送。
                target_text = bodies[0][1] if bodies else risky_text
                self._fill_text(target_text, "批量命令（仅填入，未发送）")
                return
            if confirm.choice != "send":
                return
        batch_tokens = {}
        for session, text in bodies:
            # 与全局「执行回执」开关一致：批量也走同一包装，逐台给退出码/耗时。
            if (getattr(self, "receipt_enabled", False) and len(text.splitlines()) == 1
                    and text.strip()):
                token = self._send_receipt(session, text, "批量命令 · %s" % session.host["name"])
                if token:
                    batch_tokens[token] = session.host["name"]
                else:
                    _log_event("> 批量发送（无回执） · %s · %s" % (
                        session.host["name"], text.replace("\n", " ")))
            elif session.send_text(text + "\n"):
                _log_event("> 批量发送 · %s · %s" % (session.host["name"], text.replace("\n", " ")))
        if batch_tokens:
            self._batch_receipts = batch_tokens
            self._status("已批量发送 %d 台；回执将逐台显示（剩余 %d）" % (
                len(bodies), len(batch_tokens)), 8000)
        else:
            self._status("已批量发送到 %d 台会话" % len(bodies))

    # ---------------- 兜底与计时 ----------------
    def _open_external_terminal(self):
        import shutil

        session = self._active_session()
        if session is None:
            self._status("没有活动会话", 3000)
            return
        host = session.host
        argv = ["ssh", "-p", str(host["port"])]
        if host.get("identityFile"):
            argv += ["-i", os.path.expanduser(host["identityFile"])]
        argv.append("%s@%s" % (host["user"], host["host"]))
        try:
            if os.name == "nt":
                # start 需要一个标题参数；CREATE_NEW_CONSOLE 给 ssh 独立真实终端
                subprocess.Popen(["cmd.exe", "/c", "start", "SSH %s" % host["name"]] + argv,
                                 creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
            elif sys.platform == "darwin":
                # open -a Terminal -- 只保证唤起窗口，不保证执行 ssh；
                # AppleScript 的 do script 才能真正在 Terminal.app 里跑命令。
                command = " ".join(shlex.quote(a) for a in argv)
                script = ('tell application "Terminal" to do script "%s"'
                          % command.replace("\\", "\\\\").replace('"', '\\"'))
                candidates = [("osascript", ["-e", script])]
            else:
                candidates = [
                    ("gnome-terminal", ["--"] + argv),
                    ("konsole", ["-e"] + argv),
                    ("xfce4-terminal", ["-e"] + argv),
                    ("mate-terminal", ["-e"] + argv),
                    ("tilix", ["-e"] + argv),
                    ("xterm", ["-e"] + argv),
                    ("x-terminal-emulator", ["-e"] + argv),
                ]
                last = None
                for program, extra in candidates:
                    if not shutil.which(program):
                        continue
                    try:
                        subprocess.Popen([program] + extra)
                        break
                    except OSError as exc:
                        last = exc
                else:
                    raise last or OSError("未找到可用终端")
            self._status("已在系统终端打开 %s" % session.target)
        except Exception as exc:
            self._status("打开系统终端失败：%s" % exc, 8000)

    def _tick(self):
        self._sync_pin_button()
        online = sum(1 for s in self.sessions if s.state == "connected")
        self.overview_label.setText("%d/%d 在线" % (online, len(self.sessions)))
        self.app_summary.setText("%d 个会话 · %d 台已连接" % (len(self.sessions), online))
        self.app_dot.setProperty("state", "online" if online else "offline")
        refresh_style(self.app_dot)
        for card in self.host_cards.values():
            state = self._host_state(card.host)
            if card.dot.property("state") != state:
                card.set_state(state)
        if self.detail_stack.currentIndex() == self.detail_index.get(VIEW_STATS):
            self._refresh_stats()
        # 每张侧栏卡片的状态行（含连接时长）逐秒刷新
        for session in self.sessions:
            tab = self.tabs.get(id(session))
            if tab is None:
                continue
            if session.state == "connected" and session.connected_at:
                minutes = int((time.time() - session.connected_at) / 60)
                tab.set_elapsed("%d 分钟" % minutes)
            else:
                tab.set_elapsed("")
        session = self._active_session()
        if session is None:
            self.prompt_label.setText("$ ")
            self.prompt_label.setProperty("state", "idle")
            refresh_style(self.prompt_label)
            self.target_chip.setText("→ 未连接")
            self.header_dot.setProperty("state", "disconnected")
            refresh_style(self.header_dot)
            self.header_name.setText("未连接")
            self.header_meta.setText("点击「＋ 新连接」开始")
            self._persistent_status("未连接会话 · 点击「＋ 新连接」开始")
            return
        idle = int(time.monotonic() - session.last_activity)
        if session.state == "connected" and session.connected_at:
            minutes = int((time.time() - session.connected_at) / 60)
            head = "已连 %dm" % minutes
        else:
            head = {"connecting": "连接中", "idle": "空闲已断开", "disconnected": "已断开"}.get(
                session.state, session.state)
        self._persistent_status("%s · %s · %s · invoke_shell · %s · 空闲 %02d:%02d · 全局 %d/%d 在线" % (
            session.host["name"], session.target, session.host.get("env", "未标注"),
            head, idle // 60, idle % 60, online, len(self.sessions)))

    def _check_idle(self):
        now = time.monotonic()
        warn_at = max(0, IDLE_SECONDS - IDLE_WARN_SECONDS)
        for session in list(self.sessions):
            if session.state != "connected" or session.pinned:
                continue
            elapsed = now - session.last_activity
            if elapsed >= IDLE_SECONDS:
                session.disconnect("空闲超过 %d 分钟，已自动断开" % (IDLE_SECONDS // 60), state="idle")
                self._status("%s 空闲超时，已断开（点状态灯重连）" % session.host["name"], 8000)
            elif IDLE_SECONDS > IDLE_WARN_SECONDS and elapsed >= warn_at and not session.idle_warned:
                session.idle_warned = True
                view = self.views.get(id(session))
                if view is not None:
                    view.append_system("空闲预警：1 分钟后自动断开，输入命令或点「保持连接」可续期",
                                       "#fbbf24")
                self._status("%s 即将因空闲断开" % session.host["name"], 15000)

    def _keep_alive(self):
        session = self._active_session()
        if session is None:
            self._status("没有活动会话", 3000)
            return
        if session.state != "connected":
            self._status("当前会话未连接，无法续期", 3000)
            return
        session.last_activity = time.monotonic()
        session.idle_warned = False
        self._status("已为 %s 重置空闲计时" % session.host["name"])

    def _sync_pin_button(self, session=None):
        """钉住按钮只描述当前活动会话：断连或无会话时必须禁用。"""
        session = session if session is not None else self._active_session()
        self.pin_btn.setEnabled(session is not None and session.state == "connected")
        self.pin_btn.setChecked(bool(session is not None and session.pinned))

    def _toggle_pin(self, checked):
        session = self._active_session()
        if session is None or session.state != "connected":
            return
        session.pinned = checked
        session.idle_warned = False
        self._status("%s 已%s空闲自动断开" % (
            session.host["name"], "豁免" if checked else "恢复"), 4000)

    def closeEvent(self, event):
        # 先让所有 reader 收到 stop，再共享一个短 deadline 收尾；
        # 旧实现逐个 join(0.5) 会让 N 个会话串行等 N×0.5 秒。
        deadline = time.monotonic() + 0.5
        for session in list(self.sessions):
            try:
                self._cancel_auto_reconnect(session)
                session.close(deadline=deadline)
            except Exception as exc:
                _log_event("关闭会话失败 · %s：%s" % (session.host.get("name", "?"), exc))
                # 单个会话清理失败不能吞掉布局/配置落盘
        if self._usage_persist_timer is not None:
            self._usage_persist_timer.stop()   # 统计已包含在紧接着的 _persist 中
        self.settings["recent_ids"] = list(self.recent_ids)
        try:
            self._persist()
        except Exception as exc:
            _log_event("关闭时保存配置失败：%s" % exc)
        finally:
            close_log()                       # 即使落盘失败也不能卡住窗口关闭
            super().closeEvent(event)


def _saved_access_state():
    """构造窗口前读主题/字体档位，避免类型图标按默认 dark 缓存首帧。"""
    try:
        raw, _err = read_json_file(SETTINGS_PATH)
        ui = raw.get("ui") if isinstance(raw, dict) else None
        ui = ui if isinstance(ui, dict) else {}
        theme = ui.get("theme", "dark")
        return (theme if theme in ("dark", "light") else "dark",
                clamp_font_scale(ui.get("fontScale", 0)))
    except Exception:
        return "dark", 0


def main():
    for message in ensure_configs():
        print(message, file=sys.stderr)
    rotate_log_if_needed()                 # 启动时检查一次
    atexit.register(close_log)
    if os.name == "nt":
        # 与 FileMap 同样：FreeConsole 与 AppUserModelID 分开 try，
        # 避免前者异常吞掉任务栏图标注册。
        try:
            import ctypes
            try:
                ctypes.windll.kernel32.FreeConsole()
            except Exception:
                pass
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                "cobyg.desktools.sshmap.v1")
        except Exception:
            pass
    app = QApplication(sys.argv)
    app.setFont(QFont(UI_FONT, 9))
    app.setWindowIcon(make_app_icon())
    # 主题必须早于窗口构造：图标工厂读 app.property("theme") 并按主题缓存。
    saved_theme, saved_scale = _saved_access_state()
    apply_theme(app, saved_theme, saved_scale)  # 唯一一次全局样式设置
    window = SSHMap()
    # 任务栏按钮在 show 那一刻抓窗口 HICON(ICON_BIG) 并缓存；Qt 在 winId 后
    # 尚未把 QIcon 转成原生 HICON（此刻 ICON_BIG=0），抓到空值就固化成 pythonw
    # 通用图标，移动窗口才重取。show 之前用产品 ico 同步注入原生 HICON，让按钮
    # 首次抓取即为专用图标；AppID 注册表只影响跳转列表，不改变按钮图标。
    try:
        _winapp_set_hicon(int(window.winId()), os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "assets", "sshmap.ico"))
    except Exception:
        pass
    window.show()
    # 任务栏图标首次加载不出/过一会回退通用图标的根因是 Explorer 异步处理
    # AppID 通知，任务栏按钮在窗口 show 时先固化成 pythonw 图标。显示后下一轮
    # 事件里重设窗口 HICON + 同步重写并通知 AppID 图标，稳定拿到产品图标。
    def _late_rebind_taskbar_icon():
        try:
            window.setWindowIcon(make_app_icon())
        except Exception:
            pass
        try:
            _ico = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "assets", "sshmap.ico")
            # Qt 首帧可能用 QIcon 重设 HICON，再同步注入产品图标兜底
            _winapp_set_hicon(int(window.winId()), _ico)
            _winapp_rebind_icon("cobyg.desktools.sshmap.v1", _ico, "SSHMap")
        except Exception:
            pass

    QTimer.singleShot(0, _late_rebind_taskbar_icon)
    sys.exit(app.exec())
