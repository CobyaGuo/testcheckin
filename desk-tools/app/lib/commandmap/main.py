# -*- coding: utf-8 -*-
"""CommandMap 主窗口与启动入口。"""
import atexit
import base64
import json
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import (QByteArray, QProcess, QProcessEnvironment,
                            QSize, Qt, QTimer)
try:
    from ..winapp import rebind_taskbar_icon as _winapp_rebind_icon
    from ..winapp import set_window_hicon as _winapp_set_hicon
except ImportError:                       # 顶层 commandmap 导入路径
    from winapp import rebind_taskbar_icon as _winapp_rebind_icon
    from winapp import set_window_hicon as _winapp_set_hicon
from PySide6.QtGui import (QColor, QKeySequence, QShortcut)
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame,
    QGridLayout, QHBoxLayout, QInputDialog,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox,
    QPlainTextEdit, QPushButton, QScrollArea, QSplitter,
    QStackedWidget, QStatusBar, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)
from shiboken6 import isValid as _shiboken_valid


def _widget_alive(obj):
    """PySide6 包装器还在但 C++ 对象已被 deleteLater 销毁时返回 False。

    中栏卡片池用 deleteLater() 异步销毁旧卡；事件循环处理前 Python 包装器
    仍留在 all_cards/_card_pool 里，若被误复用/遍历就会抛
    "Internal C++ object already deleted" 或挂出空白框（itemWidget=None）。
    所有从池取卡、挂载、遍历处统一先过这道关卡。
    """
    if obj is None:
        return False
    try:
        return _shiboken_valid(obj)
    except Exception:
        return False


from .common import *  # noqa: F403 - 常量/路径/日志集中管理
try:
    from ..common.atomic import atomic_write_json
except ImportError:                       # 顶层 commandmap 导入路径
    from common.atomic import atomic_write_json
try:
    from ..common.targets import open_target
except ImportError:                       # 顶层 commandmap 导入路径
    from common.targets import open_target
try:
    from ..common.fields import read_json_file
except ImportError:                       # 顶层 commandmap 导入路径
    from common.fields import read_json_file
from .config import (load_config, save_config, migrate_config,
                     unique_id, fmt_elapsed, export_bundle, validate_import_bundle,
                     merge_import_bundle, clean_smart_rule)
from .runner import (python_exe, prepare_script, OutputDecoder, RUNNER_FLAG)
from .icons import nav_icon, make_app_icon, type_icon, section_icon  # noqa: F401 - nav_icon 兼容旧测试符号
from .widgets import (MidEntry, RunRecord,
                      CodeHighlighter, refresh_style, clear_layout, add_shadow,
                      system_font, _type_label)
from .dialogs import TagStatsDialog, CommandDialog, NameDescDialog
from .theme import QSS, LIGHT_QSS, apply_theme

# 无标签命令在「标签」分区下的只读伪节点。用控制字符做 key，避免与用户
# 可能建的普通标签（含「未分类」）撞名；显示名单独写，不把哨兵写进标签池。
UNTAGGED_KEY = "\x00untagged"
UNTAGGED_LABEL = "未分类（无标签）"
try:
    from ..common.access import (BASE_SHORTCUTS, HelpDialog, clamp_font_scale,
                                 install_base_shortcuts)
except ImportError:                       # 顶层 commandmap 导入路径
    from common.access import (BASE_SHORTCUTS, HelpDialog, clamp_font_scale,
                               install_base_shortcuts)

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
        # stdout/stderr 各持一个解码器：否则一条流的半截多字节会被另一条流的
        # 字节拼成假字符（串台），错色且日志错标 [err]。_pending 仍逐流保留。
        self.decoders = {False: OutputDecoder(), True: OutputDecoder()}
        self.decoder = self.decoders[False]   # 旧入口的只读兼容别名
        # UI 1MB 截断预览专用解码器（与日志解码器解耦）：逐块同步 pending，
        # 截断时只消费前缀，跨块多字节的引导字节已在它自己的 pending 里，
        # 不会因 room 切在字符中间而显示替换符。按流分开，避免 stdout/stderr 串台。
        self.ui_decoders = {False: OutputDecoder(), True: OutputDecoder()}
        self.ui_decoder = self.ui_decoders[False]   # 旧入口的只读兼容别名
        self.log_buffers = {False: "", True: ""}   # 日志也按行切分，收尾时补齐末行
        self.using_runner = False
        self.timeout_timer = None
        self.kill_timer = None
        self.elapsed_timer = None


# ---------------------------------------------------------------------------
def _unbuffered_env(overrides=None):
    """QProcess 环境副本 + PYTHONUNBUFFERED=1，再叠加命令级 env 覆盖。

    覆盖是「命令自带」的，显式值优先于默认 PYTHONUNBUFFERED=1；这样 PowerShell
    之类的类型进来时也能按命令注入专用环境变量（如 PSModulePath、NO_COLOR）。
    """
    env = QProcessEnvironment.systemEnvironment()
    env.insert("PYTHONUNBUFFERED", "1")
    for key, value in (overrides or {}).items():
        env.insert(key, value)
    return env

class CommandPanel(QMainWindow):
    # 帮助对话框展示的产品专属快捷键（与 _build_ui / _shortcuts 中实际注册项一致）
    EXTRA_SHORTCUTS = (("Esc", "清空搜索"),)

    def __init__(self):
        super().__init__()
        self.setWindowTitle("CommandMap — 命令地图")
        # 任务栏按钮图标取窗口自身 HICON，不保证继承 QApplication.windowIcon：
        # 单实例二次唤起、runner、-m 直接运行等路径可能绕过 main() 的全局设置，
        # 窗口一旦没有 HICON，Explorer 就回退通用应用图标。这里让窗口自己持有
        # 图标，任何构造路径都能拿到专用图标（app.setWindowIcon 仍保留作双保险）。
        self.setWindowIcon(make_app_icon())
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
        # 互斥命令占用态常驻徽标：运行中右栏只留「■ 中断」一个动作按钮，
        # 「已有实例」放状态栏，避免禁用「▶ 运行」并显造成语义歧义（C-08）。
        self.running_badge = QLabel("")
        self.running_badge.setProperty("role", "metaStatus")
        self.running_badge.setToolTip("")
        self.running_badge.setVisible(False)
        self.status_bar.addPermanentWidget(self.running_badge)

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
        self.ui_theme = self.ui_layout.get("theme", "dark") if (
            self.ui_layout.get("theme") in ("dark", "light")) else "dark"
        self.ui_font_scale = clamp_font_scale(self.ui_layout.get("fontScale", 0))
        saved_defs = settings.get("tag_defs")
        self.tag_defs = saved_defs if isinstance(saved_defs, dict) else {}
        saved_nav = settings.get("nav") if isinstance(settings.get("nav"), dict) else {}
        self.nav = dict(saved_nav)
        self.nav_filter = {"kind": "all", "key": None, "path": "freq"}
        self.search_field = "all"
        self.local_search = False
        self.all_cards = []         # 当前列表里的全部卡片（含虚拟分组，可能重复引用同一命令）
        self._card_pool = {}        # cmd_id -> MidEntry：刷新中栏时复用，避免逐键全量重建
        self._lazy_rows = set()     # 惰性挂载的行：列表里先显示纯文本，点中后换真实卡片
        self._lazy_cutoff = -1      # <0 表示全部真实挂载；否则超过该序号的行惰性挂载
        self.active_by_id = {}      # cmd_id -> set(RunState)，同一命令允许多实例（允许模式）
        self.records = []           # 最新在前
        self.record_seq = 0
        self.last_result = {}
        self.selected_id = None
        # 恢复上次导航状态：展开过的树节点、当前节点、当前显示的命令
        saved_filter = self.nav.get("filter")
        had_saved_nav = self._nav_filter_valid(saved_filter)
        if had_saved_nav:
            self.nav_filter = {"kind": saved_filter["kind"],
                               "key": saved_filter.get("key"),
                               "path": saved_filter.get("path", "")}
            sid = saved_filter.get("sid")
            if isinstance(sid, str) and sid:
                self.nav_filter["sid"] = sid
        elif "filter" in self.nav:
            self.nav.pop("filter", None)   # 非法存档只在内存里丢弃，不写回用户文件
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
        self.tag_expanded = False   # 标签区展开/收起（仅影响显示高度，不改变筛选）
        self._tag_entries = []      # 标签 pill 的纯数据，供宽度变化时重排
        self._scope_chips = []      # 范围 chip 对象池：键入/缩放只更新状态与网格，不销毁重建
        self._scope_chip_keys = ()  # 当前 chip 对应的字段序列，字段集合变化时才重建
        self._scope_chip_cols = None
        # 导航/选中态防抖落盘：大配置点一次树原本要全量序列化 + fsync 约 0.68s。
        self._nav_save_timer = QTimer(self)
        self._nav_save_timer.setSingleShot(True)
        self._nav_save_timer.setInterval(1000)
        self._nav_save_timer.timeout.connect(self._persist)

        self._build_ui()
        self._build_access_menu()
        self._install_base_shortcuts()
        # 主题 QSS 只在 main() 启动路径应用一次：测试/嵌入方直接构造窗口时
        # 不额外挂全局样式（保持原有构造开销与 QSS 唯一设置点约定）。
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
        help_menu.addAction("关于 CommandMap", self.show_about)

    def _install_base_shortcuts(self):
        install_base_shortcuts(self, {
            "F1": self.show_help,
            "Ctrl+F": self._focus_search,
            "Ctrl+=": self.zoom_in,
            "Ctrl+-": self.zoom_out,
            "Ctrl+0": self.reset_zoom,
        })

    def show_help(self):
        dialog = HelpDialog(self, "CommandMap", self.EXTRA_SHORTCUTS)
        dialog.exec()

    def show_onboarding(self):
        """随时可重看的三技巧提示（与 FileMap 帮助菜单结构对齐）。"""
        QMessageBox.information(
            self, "CommandMap — 快速上手",
            "① 建命令：左侧「新建命令 / 新建链接」，中栏双击执行命令；"
            "右侧看完整命令体、标签与运行记录。\n\n"
            "② 搜索：Ctrl+F 聚焦过滤框，左侧 chip 限定搜索字段；"
            "勾选「仅在当前集合内搜索」可叠加左树范围。\n\n"
            "③ 智能文件夹：按字段 / 操作符 / 值保存条件，自动收拢命中命令；"
            "字段切换时操作符会按 SMART_FIELDS 自动收窄。")

    def show_about(self):
        self.show_help()

    def set_theme(self, name):
        if name not in ("dark", "light"):
            return
        self.ui_theme = name
        self._persist_access_state()
        apply_theme(QApplication.instance(), name, self.ui_font_scale)
        self._refresh_theme_icons()

    def _refresh_theme_icons(self):
        """主题切换后清缓存并重建图标：已 setIcon 的控件不会随缓存失效自动换图。"""
        try:
            from .icons import clear_section_icon_cache
            clear_section_icon_cache()
        except ImportError:
            pass
        try:
            from ..common.icons import clear_type_icon_cache
        except ImportError:
            from common.icons import clear_type_icon_cache
        clear_type_icon_cache()
        if hasattr(self, "nav_tree"):
            self._build_tree()
        if hasattr(self, "cmd_list"):
            self._refresh_left()
        # 语法高亮的颜色在格式对象里，不随 QSS 刷新；主题切换必须重建。
        if getattr(self, "_code_hl", None) is not None:
            self._code_hl.refresh_theme()

    def zoom_in(self):
        self._set_font_scale(self.ui_font_scale + 1)

    def zoom_out(self):
        self._set_font_scale(self.ui_font_scale - 1)

    def reset_zoom(self):
        self._set_font_scale(0)

    def _set_font_scale(self, value):
        self.ui_font_scale = clamp_font_scale(value)
        self._persist_access_state()
        apply_theme(QApplication.instance(), self.ui_theme, self.ui_font_scale)
        self._status("界面字体档位：%+d" % self.ui_font_scale)

    def _persist_access_state(self):
        self.ui_layout["theme"] = self.ui_theme
        self.ui_layout["fontScale"] = self.ui_font_scale
        self._persist()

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
    def _nav_filter_valid(value):
        """导航 filter 的二次防线：配置层漏过的非法 key/path 也绝不解包。"""
        if not isinstance(value, dict) or value.get("kind") not in NAV_KINDS:
            return False
        key = value.get("key")
        if key is not None and not isinstance(key, str):
            return False
        path = value.get("path", "")
        if path is not None and not isinstance(path, str):
            return False
        return True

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
        """退出前先回收运行中的子进程，再保存布局，避免留下孤儿进程。"""
        # _stop → finished 信号会在 waitForFinished 的嵌套事件循环里把 state
        # 从 active_by_id 移除，所以先取快照，不能边遍历边改。
        states = [state for group in list(self.active_by_id.values())
                  for state in list(group)]
        for state in states:
            self._stop(state, "interrupted")
        for state in states:
            proc = getattr(state, "proc", None)
            if state.done or proc is None:
                continue
            try:
                if proc.state() != QProcess.NotRunning:
                    if not proc.waitForFinished(2000):
                        proc.kill()
                        proc.waitForFinished(1000)
            except RuntimeError:
                pass
            if not state.done:
                # 极端情况下 finished 信号没送达到：仍要清计时器/卡片/日志收尾。
                self._finish(state, "warn", "已中断", fmt_elapsed(state.record.elapsed()))
        timer = getattr(self, "_nav_save_timer", None)
        if timer is not None:
            timer.stop()               # 退出时统一落盘，不重复触发防抖写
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
        # Ctrl+F 与 F1/Ctrl+=/-/0 由 _install_base_shortcuts 统一注册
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
        self.stats_btn = QPushButton("总览统计")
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
        # 配置快照导入/导出：必须上下排列；并排两个按钮会撑宽侧栏最小宽度，
        # 导致 splitter 按比例恢复失效（与"总览统计/新建命令"同一约束）。
        io_row = QVBoxLayout()
        io_row.setSpacing(6)
        export_btn = QPushButton("导出配置")
        export_btn.setProperty("role", "ghost")
        export_btn.setCursor(Qt.PointingHandCursor)
        export_btn.setToolTip("把命令 / 收藏集 / 智能条件 / 标签描述导出为 JSON 快照")
        export_btn.clicked.connect(self._export_config)
        import_btn = QPushButton("导入配置")
        import_btn.setProperty("role", "ghost")
        import_btn.setCursor(Qt.PointingHandCursor)
        import_btn.setToolTip("从 JSON 快照导入，可选合并(merge)或替换(replace)")
        import_btn.clicked.connect(self._import_config)
        io_row.addWidget(export_btn)
        io_row.addWidget(import_btn)
        side_actions.addLayout(io_row)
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
        self.mid_title = QLabel("全部命令")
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
        self.cmd_list.itemDoubleClicked.connect(self._on_item_double_clicked)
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
        self.code_view.setObjectName("codePreview")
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

    @staticmethod
    def _tag_is_or_child(tag, name):
        """标签自身或其任意层级子标签（运维/日志 命中 运维/日志/系统）。"""
        return tag == name or (isinstance(tag, str)
                               and tag.startswith("%s/" % name))

    @classmethod
    def _retag_name(cls, tag, old, new):
        """层级标签改名：精确命中改本名，子标签换前缀，无关标签原样返回。"""
        if tag == old:
            return new
        if isinstance(tag, str) and tag.startswith("%s/" % old):
            return new + tag[len(old):]
        return tag

    def _all_tags(self):
        """标签名字池 = 已定义（含未使用）+ 命令实际用到 + 已用标签的父层级。"""
        tags = set()
        for name in self.tag_defs:
            tags.update(self._tag_chain(name))
        for cmd in self.commands:
            for tag in cmd.get("tags", ()):
                tags.update(self._tag_chain(tag))
        return {tag for tag in tags if tag}

    def _tag_counts(self):
        """标签 → 命令数，单遍聚合且按层级前缀展开（运维/日志 同时计入 运维）。

        旧树构建对每个标签都全表扫描命令，O(命令数×标签数) 且与层级深度相乘；
        这里和统计弹层共用一次遍历，命令数线性增长。
        """
        counts = {}
        for cmd in self.commands:
            # 同一命令挂了父子两个标签时，父标签只能计一次（与旧树里
            # any(_tag_is_or_child(...)) 的口径一致，不能重复累加）。
            names = set()
            for tag in cmd.get("tags", ()) or ():
                names.update(name for name in self._tag_chain(tag) if name)
            for name in names:
                counts[name] = counts.get(name, 0) + 1
        return counts

    def _tag_stats(self):
        """标签 → 命令数，按数量降序（同数按名称），供编辑弹层纯展示。"""
        counts = self._tag_counts()
        for tag in self._all_tags():
            counts.setdefault(tag, 0)
        return sorted(counts.items(), key=lambda item: (-item[1], item[0]))

    def _show_tag_stats(self):
        TagStatsDialog(self, self._tag_stats()).exec()

    def _bump_usage(self, cid):
        """每次实际启动过的执行都累计次数并刷新时间戳（含主动中断）；与 HISTORY_LIMIT 内存窗口互不混用。"""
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

    def _smart_is_builtin(self, name):
        """配置未定义有效智能文件夹时，派生出的三个条件只读，不能改也不能删。"""
        configured = [s for s in self.smarts if isinstance(s, dict) and s.get("name")]
        return (not configured and isinstance(name, str)
                and name in {r.get("name") for r in self._default_smarts()})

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

    @staticmethod
    def _smart_clean(rule, where="智能文件夹"):
        """保存/加载智能条件时统一校验字段与操作符，返回 (规则, 告警列表)。"""
        warnings = []
        return clean_smart_rule(rule, where, warnings), warnings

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
        """配置里有 sets（或已被用户物化过）就用它；否则按多成员标签派生一层。

        旧实现对每个标签都全表 sum() 一遍，3000 条命令时一次搜索会退化到
        O(命令数²)（实测 40+ 秒）。这里改成单遍分组 + 缓存，命令变更后失效。

        setsCustomized 标记用户已对派生集合做过删除/改名：此后即使 sets 被删空，
        也不能再按标签派生回来，否则"删除收藏集"看起来永远无效。
        """
        if self.sets or self.settings.get("setsCustomized"):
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

    def _is_derived_set(self, node):
        """节点是否来自标签派生（不在用户 sets 配置里，改动会随缓存清空丢失）。"""
        if not isinstance(node, dict) or self.sets or self.settings.get("setsCustomized"):
            return False
        cached = getattr(self, "_derived_sets_cache", None)
        return cached is not None and any(n is node for n in cached[1])

    def _materialize_set(self, node):
        """编辑/删除派生集合前先落成真实集合，让操作能真正持久化。"""
        if not self._is_derived_set(node):
            return node
        fresh = {"name": node.get("name", ""), "ids": list(node.get("ids") or []),
                 "children": [], "note": node.get("note", "")}
        self.sets.append(fresh)
        self.settings["setsCustomized"] = True
        self._derived_sets_cache = None
        return fresh

    def _set_member_ids(self, node, seen=None):
        """收藏集成员 = 显式 ids + 所有子集合成员（递归，按节点身份带环保护）。

        优先直接传配置节点对象：同名集合不会串到第一个同名节点。字符串入参
        仅供旧调用兼容，走 _nav_member_node 的名字查找。
        """
        if isinstance(node, str):
            node = self._nav_member_node(node)
        seen = seen if seen is not None else set()
        if node is None or id(node) in seen:
            return []
        seen.add(id(node))
        ids = []
        for cid in (node.get("ids") or []):
            if cid not in ids:
                ids.append(cid)
        for child in (node.get("children") or []):
            if isinstance(child, dict) and child.get("name"):
                for cid in self._set_member_ids(child, seen):
                    if cid not in ids:
                        ids.append(cid)
        return ids

    @staticmethod
    def _is_link_command(cmd):
        """兼容旧调用名；判定统一由 common.is_link_target 承担。"""
        return is_link_target(cmd.get("body"))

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
                if not isinstance(node, dict) or not node.get("name"):
                    continue
                if id(node) in seen:
                    continue
                seen.add(id(node))
                for cid in self._set_member_ids(node):
                    result.setdefault(cid, set()).add(node["name"])
                children = node.get("children")
                if isinstance(children, list) and children:
                    walk(children, seen)

        walk(self._all_sets(), set())
        self._group_map_cache = (fp, result)
        return result

    def _groups_of(self, cid):
        return sorted(self._group_map().get(cid, ()))

    def _smart_hits(self):
        """规则名 → 命中命令 id、命令 id → 命中规则名；按数据指纹失效缓存。

        树构建 / 范围筛选 / 详情徽标原先各自做 N 条命令 × S 条规则的全表匹配，
        标签或命令切细后每次编辑都要重排。这里一次遍历建双向索引，指纹覆盖
        命令、规则与 usage（count 条件依赖运行次数）；_persist / _refresh_all
        显式失效，外部原地改数据则由指纹自动失效。
        """
        rules = self._all_smarts()
        fp = (
            self._sets_fingerprint(),
            tuple((r.get("name"), r.get("field"), r.get("op"), str(r.get("value")))
                  for r in rules if isinstance(r, dict)),
            tuple(sorted((cid, entry.get("count", 0)) for cid, entry in self.usage.items()
                         if isinstance(entry, dict))),
        )
        cached = getattr(self, "_smart_hits_cache", None)
        if cached is not None and cached[0] == fp:
            return cached[1], cached[2]
        by_rule, by_cmd = {}, {}
        for rule in rules:
            ids = [c["id"] for c in self.commands if self._smart_match(c, rule)]
            by_rule[rule["name"]] = ids
            for cid in ids:
                by_cmd.setdefault(cid, []).append(rule["name"])
        self._smart_hits_cache = (fp, by_rule, by_cmd)
        return by_rule, by_cmd

    def _smarts_of(self, cmd):
        _, by_cmd = self._smart_hits()
        return by_cmd.get(cmd.get("id"), [])

    def _nav_scope_ids(self):
        """当前树范围允许的命令 id 集合；None 表示不限制（全部）。

        分区标题此前一律写成 kind="all"，导致「常用/最近/空收藏集/链接入口」
        等分区被当成全部命令放行。这里按分区 path 计算真实成员，单遍构建后
        供中栏和计数共用；空集合自然得到空集合，而不是回退到全库。
        """
        kind, key = self.nav_filter.get("kind"), self.nav_filter.get("key")
        # 链接入口子节点与命令子节点同口径：point 到具体命令 id 时只放行该命令。
        if kind in ("cmd", "link"):
            return {key} if key else set()
        if kind == "tag":
            # 「未分类」伪节点放行所有没打标签的命令；否则新建时没选标签的命令
            # 在常用/最近/标签/收藏集/智能都找不到，只剩全局搜索一条路。
            if key == UNTAGGED_KEY:
                return {c["id"] for c in self.commands if not c.get("tags")}
            # 父标签必须命中所有子孙标签的命令，与 _tag_stats/_build_tree 同口径。
            return {c["id"] for c in self.commands
                    if isinstance(key, str) and any(
                        self._tag_is_or_child(tag, key) for tag in c.get("tags", ()))}
        if kind == "set":
            node = self._nav_set_node_by_token(self.nav_filter.get("sid"))
            if node is None and isinstance(key, str):
                node = self._nav_member_node(key)
            return set(self._set_member_ids(node)) if node is not None else set()
        if kind == "smart":
            by_rule, _ = self._smart_hits()
            return set(by_rule.get(key, ()))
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
                    for cid in self._set_member_ids(node)}
        if key == "smart":
            by_rule, _ = self._smart_hits()
            return {cid for ids in by_rule.values() for cid in ids}
        if key == "link":
            return {c["id"] for c in self.commands if is_link_target(c.get("body"))}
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

    def _materialize_row(self, item):
        """惰性行被点中时才挂真实卡片；其余大结果集行保持纯文本，省下 3000 次控件构建。"""
        if item is None:
            return
        cid = item.data(Qt.UserRole)
        if cid not in self._lazy_rows:
            return
        card = self._card_pool.pop(cid, None)
        # 池里可能留着上一轮 deleteLater() 已销毁、但包装器还在的僵尸卡；
        # 直接复用会抛 "Internal C++ object already deleted" 或挂出空框。
        if not _widget_alive(card):
            card = None
        cmd = self._find_command(cid)
        if cmd is None:
            return
        info = self._entry_info(cmd)
        if card is None:
            card = MidEntry(cmd, info, running=self.is_running(cid))
            card.clicked.connect(self.select_command)
            card.double_clicked.connect(self._on_mid_double_clicked)
        else:
            # 复用池里的卡片可能停留在上次筛选时的文本/命中标签；物化前
            # 一律刷新，避免「点开惰性行显示的是旧内容/旧运行图标」。
            card.update_entry(cmd, info, self._hit_fields(cmd),
                              running=self.is_running(cid))
        self.cmd_list.setItemWidget(item, card)
        # 惰性行原本是固定 54px 的纯文本占位；挂上真实卡片后必须按卡片
        # 实际 sizeHint 重设行高，否则长别名/长摘要被裁，看起来「显示不全」。
        item.setSizeHint(QSize(10, max(54, card.sizeHint().height())))
        self._lazy_rows.discard(cid)

    def _on_item_pressed(self, item):
        # 不能用 id(item)：PySide6 每次 item(i)/itemWidget 返回的都是新包装
        # 对象，Python id 与写入时不同，单击卡片会选不中命令。
        self._materialize_row(item)
        cid = item.data(Qt.UserRole) if item is not None else None
        if cid:
            self.select_command(cid)

    def _on_item_double_clicked(self, item):
        # 真实卡片的 double_clicked 信号已处理执行；这里只兜底惰性行。
        if item is not None and item.data(Qt.UserRole) in self._lazy_rows:
            self._materialize_row(item)
            self.run_command(item.data(Qt.UserRole))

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
        self._smart_hits_cache = None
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
        gap_x = self.tag_layout.horizontalSpacing()
        gap_y = self.tag_layout.verticalSpacing()
        keys = tuple(key for key, _name in self._tag_entries)
        # 字段集合不变就复用对象：逐字搜索/缩放只更新选中态与列数，绝不
        # 每次 clear+new 7 个 QPushButton（旧实现每键入一个字销毁重建 7 个）。
        need_build = keys != self._scope_chip_keys
        if need_build:
            clear_layout(self.tag_layout)
            chips = []
            for key, name in self._tag_entries:
                chip = QPushButton(name)
                chip.setObjectName("scopeChip")
                chip.setCursor(Qt.PointingHandCursor)
                chip.setCheckable(True)
                chip.setToolTip("限定搜索字段：%s" % name)
                chip.clicked.connect(lambda checked=False, k=key: self._on_scope_clicked(k))
                chips.append(chip)
            self._scope_chips = chips
            self._scope_chip_keys = keys
            self._scope_chip_cols = None
        chips = self._scope_chips
        for (key, _name), chip in zip(self._tag_entries, chips):
            active = self.search_field == key
            if chip.isChecked() != active:
                chip.blockSignals(True)
                chip.setChecked(active)
                chip.blockSignals(False)
            prop = "true" if active else "false"
            if chip.property("active") != prop:
                chip.setProperty("active", prop)
                refresh_style(chip)
        chip_w = max(c.sizeHint().width() for c in chips)
        cols = max(1, min(len(chips), (avail + gap_x) // (chip_w + gap_x)))
        if cols != self._scope_chip_cols:
            clear_layout(self.tag_layout, reuse=True)
            for idx, chip in enumerate(chips):
                self.tag_layout.addWidget(chip, idx // cols, idx % cols)
                chip.show()   # clear_layout(reuse) 先 hide 过，重挂后必须显式恢复
            self._scope_chip_cols = cols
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
        # 唯一 showEvent：先按最终几何恢复三栏比例（旧实现被本方法重复定义
        # 覆盖，导致 splitterRatio 永远不生效），再排布标签 chips。
        self._apply_pending_ratio()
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

    def _reveal_untagged_command(self, cid):
        """新建无标签命令后直接把它所在的「未分类」分区选中并落盘。"""
        state = self.nav.get("expanded")
        if not isinstance(state, dict):
            state = self.nav["expanded"] = {}
        state["tags"] = True
        self.nav_filter = {"kind": "tag", "key": UNTAGGED_KEY,
                           "path": "tags." + UNTAGGED_KEY}
        self.selected_id = cid
        self._build_tree()
        self._refresh_left()
        self._refresh_detail()
        self._save_nav()

    def _make_nav_item(self, label, kind, key, path, emoji="", count=None, color=None,
                       depth=1, badge="", suffix="", icon=None, tip=None):
        """原生树节点：小 QIcon + 名字 + 次数/派生签拼进文本（对齐 filemap 风格）。"""
        text = label
        if badge:
            text += "  [%s]" % badge
        if count is not None:
            # count 恒为标量：历史调用曾把成员 id 列表直接传进来，
            # 节点文本变成「收藏集  ['b01', 'b02']」且无法编辑/删除。
            if isinstance(count, (list, tuple, set)):
                count = len(count)
            text += "  %s%s" % (count, suffix)
        item = QTreeWidgetItem([text])
        item.setData(0, Qt.UserRole, self._nav_key(kind, key, path))
        item.setIcon(0, icon if icon is not None else section_icon(emoji))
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
        self._ensure_set_sids()
        state = self.nav.get("expanded")
        expanded_state = state if isinstance(state, dict) else {}
        selected_path = self.nav_filter.get("path", "")
        sid = self.nav_filter.get("sid")
        if isinstance(sid, str) and sid:
            # 旧存档里的兄弟序号 token 迁移到稳定 sid，避免删除后选中态串台。
            node = self._nav_set_node_by_token(sid)
            token = self._nav_set_token(node) if node is not None else sid
            selected_path = "set#" + token
            if token != sid:
                self.nav_filter["sid"] = token
        items = {}
        self.nav_tree.blockSignals(True)
        self.nav_tree.clear()

        def section(section_id, emoji, label, color, children, count, default_open=True):
            top = QTreeWidgetItem(["%s  (%s)" % (label, count)])
            # key 必须是分区 id：中栏按分区成员过滤，空集合才不会回退到全库。
            top.setData(0, Qt.UserRole, self._nav_key("all", section_id, section_id))
            top.setIcon(0, section_icon(emoji))
            top.setToolTip(0, "%s · 单击筛选；右键新建/管理" % label)
            for child in children:
                top.addChild(child)
            self.nav_tree.addTopLevelItem(top)
            items[section_id] = top
            top.setData(0, Qt.UserRole + 1, default_open)
            return top

        freq = self._frequent_commands()
        section("freq", "freq", "常用", "#fbbf24", [
            self._cmd_node(c, "cmd", "freq." + c["id"], derived=True) for c in freq], len(freq))

        recent = self._recent_commands()
        section("recent", "recent", "最近", "#a78bfa", [
            self._cmd_node(c, "cmd", "recent." + c["id"], derived=True)
            for c in recent], len(recent), default_open=False)

        def set_node(node, parent_path, depth=1, token=""):
            name = node.get("name", "")
            path = parent_path + "." + name
            own = node.get("ids") or []
            item = self._make_nav_item(
                name, "set", name, path, "folder", len(self._set_member_ids(node)), depth=depth,
                tip=self._desc_tip(name, node.get("note", ""),
                                   "单击筛选；右键可编辑描述"))
            item.setData(0, Qt.UserRole + 2, token)
            children = [c for c in (node.get("children") or [])
                        if isinstance(c, dict) and c.get("name")]
            for idx, child in enumerate(children):
                child_token = self._nav_set_token(child) or (
                    ("%s.%d" % (token, idx)) if token else str(idx))
                item.addChild(set_node(child, path, depth + 1, child_token))
                items[path + "." + child["name"]] = item.child(item.childCount() - 1)
                items["set#" + child_token] = item.child(item.childCount() - 1)
            for cid in own:
                cmd = self._find_command(cid)
                if cmd:
                    item.addChild(self._cmd_node(cmd, "cmd", path + "." + cid, depth + 1))
            return item

        set_nodes = []
        for idx, node in enumerate(self._all_sets()):
            if not isinstance(node, dict) or not node.get("name"):
                continue
            token = self._nav_set_token(node) or str(idx)
            child = set_node(node, "sets", 1, token)
            set_nodes.append(child)
            items["sets." + node["name"]] = child
            items["set#" + token] = child
        set_ids = {cid for n in self._all_sets() if isinstance(n, dict)
                   for cid in self._set_member_ids(n)}
        section("sets", "sets", "收藏集 · 工作区", "#3b82f6", set_nodes, len(set_ids))

        smart_nodes = []
        smart_ids = set()
        by_rule, _ = self._smart_hits()
        for rule in self._all_smarts():
            name = rule.get("name", "")
            hits = by_rule.get(name, ())
            smart_ids.update(hits)
            smart_nodes.append(self._make_nav_item(
                name, "smart", name, "smart." + name, "smart", len(hits),
                tip=self._desc_tip(name, rule.get("note", ""),
                                   "单击筛选；右键可编辑描述")))
        section("smart", "smarts", "智能文件夹", "#34d399", smart_nodes, len(smart_ids))

        link_cmds = [c for c in self.commands if is_link_target(c.get("body"))]
        link_nodes = [self._cmd_node(c, "link", "link." + c["id"]) for c in link_cmds]
        if not link_nodes:
            hint = QTreeWidgetItem(["（命令体填 URL 或路径后自动出现）"])
            hint.setIcon(0, type_icon("open", 16))
            hint.setFlags(hint.flags() & ~Qt.ItemIsEnabled)
            link_nodes.append(hint)
        section("link", "link", "链接入口", "#f472b6", link_nodes, len(link_cmds),
                default_open=True)   # filemap 的「链接」分区默认展开

        tags = sorted(self._all_tags())
        tag_counts = self._tag_counts()   # 单遍聚合，父标签已按前缀展开计入
        tag_nodes = []
        for tag in tags:
            # 与 _nav_scope_ids 共用层级谓词：父节点计数包含子标签命令。
            count = tag_counts.get(tag, 0)
            tag_nodes.append(self._make_nav_item(
                tag, "tag", tag, "tags." + tag, "tag", count,
                tip=self._desc_tip(tag, self._tag_note(tag),
                                   "单击筛选；右键可编辑描述", prefix="标签")))
        # 没有任何标签的命令也必须有一个稳定入口，否则新建时忘打标签就会
        # 「在任何地方都找不到」；只读伪节点不进入标签池/配置，打标签后自动消失。
        untagged = [c for c in self.commands if not c.get("tags")]
        if untagged:
            tag_nodes.append(self._make_nav_item(
                UNTAGGED_LABEL, "tag", UNTAGGED_KEY,
                "tags." + UNTAGGED_KEY, "tag", len(untagged),
                tip="未打标签的命令 · 单击查看（给命令打标签后自动移出）"))
        tagged = sum(1 for c in self.commands if c.get("tags"))
        section("tags", "tag", "标签 · 命令分类", "#60a5fa", tag_nodes, tagged,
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

        # 恢复展开状态：有存档按存档，没有则按分区默认。
        # set#token 只是同名集合的选中索引，不能当作展开态键再覆盖一次。
        for path, item in items.items():
            if path.startswith("set#"):
                continue
            default = item.data(0, Qt.UserRole + 1)
            item.setExpanded(bool(expanded_state.get(
                path, default if default is not None else False)))
        target = items.get(selected_path)
        fallback = target is None
        if fallback:
            # 原选中节点在重建后已不存在（派生常用/最近节点因 usage 变化消失、
            # 集合被删、命令被移除等）。此前无条件回退「常用」，但 blockSignals
            # 让 _on_nav_changed 不会触发，nav_filter 仍指向旧 cmd/set：左树看着
            # 选中「常用」、中栏却按旧范围只显示一条，正是「执行后只剩一条」的
            # 脱节来源。回退时同步 nav_filter/selected_id 到新节点，两边口径一致。
            target = items.get("freq")
        if target is not None:
            self.nav_tree.setCurrentItem(target)
            if fallback:
                kind2, key2, path2 = self._nav_data(target)
                self.nav_filter = {"kind": kind2, "key": key2, "path": path2}
                if kind2 == "set":
                    token2 = target.data(0, Qt.UserRole + 2)
                    if isinstance(token2, str) and token2:
                        self.nav_filter["sid"] = token2
                if kind2 in ("cmd", "link") and key2:
                    self.selected_id = key2
                else:
                    ids = [c["id"] for c in self._filtered_commands()]
                    self.selected_id = ids[0] if ids else None
        self.nav_tree.blockSignals(False)

    def _on_nav_changed(self, current, previous):
        if current is None:
            return
        kind, key, path = self._nav_data(current)
        self.nav_filter = {"kind": kind, "key": key, "path": path}
        if kind == "set":
            token = current.data(0, Qt.UserRole + 2)
            if isinstance(token, str) and token:
                self.nav_filter["sid"] = token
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

    def _sync_nav_settings(self):
        """导航/选中态先只同步到内存 settings，不触发磁盘 I/O。"""
        self.nav["filter"] = self.nav_filter
        self.nav["selected_id"] = self.selected_id
        self.settings["nav"] = self.nav
        self.settings["sets"] = self.sets
        self.settings["smarts"] = self.smarts

    def _save_nav(self):
        """大配置 1 秒防抖落盘，退出时 closeEvent 再统一写一次。

        小配置（<=1000 条）沿用即时写：既有导航存档语义不变，序列化成本可忽略；
        问题场景的 3000 条则完全避开「每点一次全量 fsync」。
        """
        self._sync_nav_settings()
        timer = getattr(self, "_nav_save_timer", None)
        if len(self.commands) > 1000 and timer is not None:
            timer.start()               # 连续点击只保留最后一次的 1 秒窗口
        else:
            if timer is not None:
                timer.stop()
            self._persist()
        return True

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
            self._nav_act(menu, acts, "edit", "编辑此命令…")
            self._nav_act(menu, acts, "editdesc", "编辑描述…")
            self._nav_act(menu, acts, "run", "▶ 运行此命令")
            m_set = menu.addMenu("加入收藏集")
            for node, token in self._walk_set_nodes():
                target = "#" + token       # token 精确定位，名字相同的集合互不串台
                a = m_set.addAction(node["name"])
                a.setObjectName("navact:set:" + target)
                acts["set:" + target] = a
            if not any(k.startswith("set:") for k in acts):
                m_set.setEnabled(False)
            m_tag = menu.addMenu("打标签")
            for tag in sorted(self._all_tags()):
                a = m_tag.addAction(("✓ " if tag in (self._find_command(key) or {}).get("tags", ())
                                     else "") + tag)
                a.setObjectName("navact:tag:" + tag)
                acts["tag:" + tag] = a
            if not sorted(self._all_tags()):
                m_tag.setEnabled(False)
            menu.addSeparator()
            self._nav_act(menu, acts, "newtag", "＋ 新建标签并打上…")
            self._nav_act(menu, acts, "delcmd", "删除此命令…")
            return menu, acts
        if kind == "set":
            # 旧版「把当前选中命令加入此收藏集」依赖 selected_id，而右键收藏集时
            # 焦点本就在这个集合上、selected_id 往往为空或无关命令，选项实际无效。
            # 改为列出全部命令的可勾选子菜单：已在本集合的打勾，点一下即加入/移除。
            node = self._nav_set_node(item)
            own_ids = set(self._set_member_ids(node)) if node is not None else set()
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
            self._nav_act(menu, acts, "rename", "编辑名称与描述…")
            self._nav_act(menu, acts, "editdesc", "仅编辑描述…")
            self._nav_act(menu, acts, "delset", "删除此收藏集…")
            return menu, acts
        if kind == "smart":
            self._nav_act(menu, acts, "newsmart", "＋ 新建智能文件夹…")
            if not self._smart_is_builtin(key):
                self._nav_act(menu, acts, "editsmart", "编辑此智能文件夹…")
                self._nav_act(menu, acts, "editdesc", "仅编辑描述…")
                self._nav_act(menu, acts, "delsmart", "删除此智能文件夹…")
            else:
                hint = menu.addAction("内置条件（只读，不可编辑/删除）")
                hint.setEnabled(False)
            return menu, acts
        if kind == "tag" and key == UNTAGGED_KEY:
            hint = menu.addAction("只读分区：无标签命令（给命令打标签后自动移出）")
            hint.setEnabled(False)
            return menu, acts
        if kind == "tag":
            self._nav_act(menu, acts, "renametag", "编辑名称与描述（同步所有命令）…")
            self._nav_act(menu, acts, "editdesc", "仅编辑描述…")
            self._nav_act(menu, acts, "deltag", "删除此标签（只摘标签，不删命令）…")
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
            if domain == "set" and value.startswith("#"):
                node = self._nav_set_node_by_token(value[1:])
                if node is not None:
                    return self._nav_toggle_member(node, "set", key)
            return self._nav_toggle_member(value, domain, key)
        if name.startswith("addcmd:"):
            # 从收藏集右键发起：按树项 token 精确取节点，key 仅是展示用名字
            node = self._nav_set_node(item) or self._nav_member_node(key)
            return self._nav_toggle_member(node, "set", name.split(":", 1)[1])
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
        set_node = self._nav_set_node(item) if kind == "set" else None
        if name == "newsub":
            return self._nav_new_set(parent=set_node or key)
        if name == "rename":
            return self._nav_rename_set(set_node or key)
        if name == "delset":
            return self._nav_delete_set(key, path, set_node)
        if name == "newsmart":
            return self._nav_edit_smart(None)
        if name in ("editsmart", "delsmart") and self._smart_is_builtin(key):
            self._status("内置条件不可删除" if name == "delsmart" else "内置条件不可编辑")
            return
        if name == "editsmart":
            return self._nav_edit_smart(key)
        if name == "delsmart":
            return self._nav_delete_smart(key)
        if name == "editdesc":
            if kind in ("cmd", "link"):
                return self._nav_edit_command_desc(key)
            if kind == "set":
                return self._nav_edit_set_desc(set_node or key, desc_only=True)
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
        """树数据变更后立即落盘 + 重建树 + 中右栏同步（数据变更不走防抖）。"""
        self._sync_nav_settings()
        if not self._persist():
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

    def _nav_set_node_by_item(self, item):
        """用树节点的兄弟序号定位配置节点：同名集合也能精确命中右键项。"""
        if item is None:
            return None
        indexes = []
        cur = item
        found = False
        while cur.parent() is not None:
            parent = cur.parent()
            kind, key, _ = self._nav_data(parent)
            if kind == "all" and key == "sets":
                found = True
                break
            indexes.append(parent.indexOfChild(cur))
            cur = parent
        if not found:
            return None
        indexes.reverse()
        nodes = self.sets
        node = None
        for idx in indexes:
            if not isinstance(nodes, list) or idx < 0 or idx >= len(nodes):
                return None
            node = nodes[idx]
            nodes = (node.get("children") or []) if isinstance(node, dict) else []
        return node if isinstance(node, dict) else None

    def _nav_set_node_by_path(self, path, name=None):
        """按树路径定位收藏集节点：同名集合只命中该路径上的一个。"""
        if isinstance(path, str) and path.startswith("sets."):
            nodes = self.sets
            node = None
            for part in path.split(".")[1:]:
                node = next((n for n in nodes if isinstance(n, dict)
                             and n.get("name") == part), None)
                if node is None:
                    break
                nodes = node.get("children") or []
            if node is not None:
                return node
        return self._nav_member_node(name) if name else None

    def _ensure_set_sids(self):
        """给配置内收藏集分配稳定 sid，并随配置持久化。

        旧实现用兄弟序号当 token：删除排序在前的集合后，幸存集合的 sid 会变，
        nav_filter 里的旧 sid 随即命中另一个集合（筛选/改名/移成员/删除全串台）。
        这里给每个配置节点分配一次唯一 sid，删除后保持不变；派生集合不在配置
        内、也不会被删除，继续用兄弟序号即可。
        """
        used, missing = set(), []

        def walk(nodes):
            for node in nodes:
                if not isinstance(node, dict) or not node.get("name"):
                    continue
                sid = node.get("sid")
                if isinstance(sid, str) and sid and sid not in used:
                    used.add(sid)
                else:
                    missing.append(node)
                walk(node.get("children") or [])

        walk(self.sets)
        next_id = 1
        for node in missing:
            while ("s%d" % next_id) in used:
                next_id += 1
            node["sid"] = "s%d" % next_id
            used.add(node["sid"])
            next_id += 1
        return bool(missing)

    def _walk_set_nodes(self, nodes=None, prefix=""):
        """遍历全部收藏集节点并给出兄弟序号 token（同名也能稳定区分）。"""
        source = self._all_sets() if nodes is None else nodes
        for idx, node in enumerate(source):
            if not isinstance(node, dict) or not node.get("name"):
                continue
            token = ("%s.%d" % (prefix, idx)) if prefix else str(idx)
            yield node, token
            yield from self._walk_set_nodes(node.get("children") or [], token)

    def _nav_set_token(self, node):
        # 配置内集合优先用稳定 sid；派生集合没有配置节点，沿用兄弟序号。
        if isinstance(node, dict):
            sid = node.get("sid")
            if isinstance(sid, str) and sid:
                return sid
        for candidate, token in self._walk_set_nodes():
            if candidate is node:
                return token
        return None

    def _nav_set_node_by_token(self, token):
        if not isinstance(token, str) or not token:
            return None
        self._ensure_set_sids()
        # 稳定 sid 优先：全树按 sid 精确命中（同名集合也不串台）。
        for node, _ in self._walk_set_nodes():
            if node.get("sid") == token:
                return node
        # 兼容旧存档的兄弟序号 token 与派生集合的数字 token。
        nodes = self._all_sets()
        node = None
        for part in token.split("."):
            try:
                idx = int(part)
            except ValueError:
                return None
            if not isinstance(nodes, list) or idx < 0 or idx >= len(nodes):
                return None
            node = nodes[idx]
            nodes = node.get("children") if isinstance(node, dict) else None
        return node if isinstance(node, dict) else None

    def _nav_set_node(self, item):
        """树项 → 配置节点：token 精确命中，退路才是兄弟序号路径。"""
        token = item.data(0, Qt.UserRole + 2) if item is not None else None
        node = self._nav_set_node_by_token(token)
        return node if node is not None else self._nav_set_node_by_item(item)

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
            p = parent if isinstance(parent, dict) else self._nav_member_node(parent)
            if p is None:
                return
            p.setdefault("children", []).append(node)
        else:
            self.sets.append(node)
        self._nav_commit("已新建收藏集：%s" % name)

    def _nav_rename_set(self, old):
        node = old if isinstance(old, dict) else self._nav_member_node(old)
        if node is None:
            return
        node = self._materialize_set(node)
        label = node.get("name", "")
        dlg = NameDescDialog(
            self, title="编辑收藏集 — %s" % label, name=label,
            name_label="收藏集名称：", note=node.get("note", ""),
            note_placeholder="说明这个收藏集的用途，例如：每周巡检用的一组命令")
        if dlg.exec() != QDialog.Accepted:
            return
        name, note = dlg.values()
        if not name:
            return
        existing = self._nav_member_node(name) if name != label else None
        if existing is not None and existing is not node:
            self._status("收藏集「%s」已存在" % name)
            return
        node["name"] = name
        node["note"] = note
        token = self._nav_set_token(node)
        if (self.nav_filter.get("kind") == "set"
                and (self.nav_filter.get("key") == label
                     or self._nav_set_node_by_token(self.nav_filter.get("sid")) is node)):
            self.nav_filter = {"kind": "set", "key": name, "path": "sets." + name}
            if token:
                self.nav_filter["sid"] = token
        self._nav_commit("已保存收藏集：%s" % name)

    def _nav_edit_set_desc(self, name, desc_only=True):
        node = name if isinstance(name, dict) else self._nav_member_node(name)
        if node is None:
            return
        node = self._materialize_set(node)
        label = node.get("name", "")
        dlg = NameDescDialog(self, title="编辑描述 — %s" % label, name=label,
                             note=node.get("note", ""), read_only=True,
                             note_placeholder="说明这个收藏集的用途，例如：每周巡检用的一组命令")
        if dlg.exec() != QDialog.Accepted:
            return
        node["note"] = dlg.values()[1]
        self._nav_commit("已更新收藏集描述：%s" % label)

    def _nav_delete_set(self, name, path=None, node=None):
        if not isinstance(node, dict):
            node = self._nav_set_node_by_path(path, name)
        if node is None:
            return
        node = self._materialize_set(node)
        label = node.get("name", name)
        if QMessageBox.question(self, "删除收藏集",
                                "删除收藏集「%s」？（不会删除其中的命令本体）" % label) != QMessageBox.Yes:
            return
        # 按节点对象身份删除：同名集合（含同名子集合）只删右键选中的这一个。
        target = id(node)
        token = self._nav_set_token(node)
        removed_names, removed_tokens = set(), set()

        def collect(n):
            if not isinstance(n, dict):
                return
            removed_names.add(n.get("name"))
            removed_tokens.add(self._nav_set_token(n))
            for child in (n.get("children") or []):
                collect(child)

        collect(node)

        def drop(nodes):
            for idx, n in enumerate(list(nodes)):
                if id(n) == target:
                    nodes.pop(idx)
                    return True
                children = n.get("children") if isinstance(n, dict) else None
                if isinstance(children, list) and drop(children):
                    return True
            return False

        drop(self.sets)
        # 当前正筛选被删集合时清理导航，否则中栏停留在已不存在的范围。
        if (self.nav_filter.get("kind") == "set"
                and (self.nav_filter.get("key") in removed_names
                     or (token and self.nav_filter.get("sid") in removed_tokens))):
            self.nav_filter = {"kind": "all", "key": None, "path": "freq"}
        self._nav_commit("已删除收藏集：%s" % name)

    def _nav_toggle_member(self, value, domain, cid):
        """命令 ↔ 收藏集/标签的多归属切换（右键子菜单点击即切换）。"""
        cmd = self._find_command(cid)
        if cmd is None:
            return
        if domain == "set":
            node = value if isinstance(value, dict) else self._nav_member_node(value)
            if node is None:
                return
            node = self._materialize_set(node)
            label = node.get("name", value)
            ids = node.setdefault("ids", [])
            if cid in ids:
                ids.remove(cid)
                note = "已从收藏集移除：%s" % label
            else:
                ids.append(cid)
                note = "已加入收藏集：%s" % label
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
        if name in self._all_tags():
            if cid:
                self._status("标签「%s」已存在，已直接打标签（未覆盖原描述）" % name)
                return self._nav_toggle_member(name, "tag", cid)
            QMessageBox.warning(self, "新建标签",
                                "标签「%s」已存在；请用右键编辑描述，原描述未被覆盖。" % name)
            self._status("标签「%s」已存在，未新建" % name)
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
            # 重名检查：迁移后任何两个标签都不能落到同一名字（含层级子标签）。
            existing = self._all_tags()
            if len({self._retag_name(tag, old, new) for tag in existing}) < len(existing):
                QMessageBox.warning(self, "标签重名",
                                    "改名后的标签与其他标签重名，未修改。请换一个名字。")
                self._status("标签「%s」改名失败：与其他标签重名" % old)
                return
            # 标签描述与命令标签都要按前缀迁移：运维/日志 → 运维/日志2 时，
            # 已挂的 运维/日志/系统 必须变成 运维/日志2/系统，不能留旧前缀。
            defs = {}
            for key, info in self.tag_defs.items():
                defs[self._retag_name(key, old, new)] = info
            self.tag_defs.clear()
            self.tag_defs.update(defs)
            for cmd in self.commands:
                tags = cmd.get("tags", [])
                if isinstance(tags, list):
                    cmd["tags"] = [self._retag_name(tag, old, new) for tag in tags]
            # 智能文件夹中以该标签为值的条件同步迁移，避免改名后筛选悬空。
            for rule in self.smarts:
                if isinstance(rule, dict) and rule.get("field") == "tag":
                    rule["value"] = self._retag_name(rule.get("value"), old, new)
            key = self.nav_filter.get("key")
            if (self.nav_filter.get("kind") == "tag"
                    and self._tag_is_or_child(key, old)):
                new_key = self._retag_name(key, old, new)
                self.nav_filter = {"kind": "tag", "key": new_key,
                                   "path": "tags." + new_key}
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
            tags = cmd.get("tags", ())
            if isinstance(tags, list):
                cmd["tags"] = [tag for tag in tags
                               if not self._tag_is_or_child(tag, name)]
        for key in [key for key in self.tag_defs
                    if self._tag_is_or_child(key, name)]:
            self.tag_defs.pop(key, None)
        # 与改名对称：智能条件里指向被删标签（含其子标签）的项一并清理，
        # 否则保存的 field=tag 条件会在配置里留成永远命不中的幽灵条件。
        def hits_deleted(rule):
            return (isinstance(rule, dict) and rule.get("field") == "tag"
                    and self._tag_is_or_child(rule.get("value"), name))

        removed_smarts = {r.get("name") for r in self.smarts
                          if isinstance(r, dict) and hits_deleted(r)}
        self.smarts = [r for r in self.smarts
                       if not isinstance(r, dict) or not hits_deleted(r)]
        key = self.nav_filter.get("key")
        if (self.nav_filter.get("kind") == "tag"
                and self._tag_is_or_child(key, name)):
            self.nav_filter = {"kind": "all", "key": None, "path": "freq"}
        elif (self.nav_filter.get("kind") == "smart"
              and key in removed_smarts):
            self.nav_filter = {"kind": "all", "key": None, "path": "freq"}
        note = "已删除标签：%s" % name
        if removed_smarts:
            note += "（已清理 %d 条智能条件）" % len(removed_smarts)
        self._nav_commit(note)

    @staticmethod
    def _smart_field_label(field):
        return {"parallel": "并行策略", "type": "命令类型",
                "tag": "标签", "count": "运行次数"}.get(field, field)

    @staticmethod
    def _smart_pair_warning(field, op):
        """字段/操作符组合的即时校验文案，合法返回空串。"""
        allowed = SMART_FIELDS.get(field)
        if not allowed:
            return "字段「%s」不支持条件筛选" % field
        if op not in allowed:
            return "「%s」仅支持 %s；当前 %s 无效，保存将被拒绝" % (
                CommandPanel._smart_field_label(field), " / ".join(allowed), op)
        return ""

    @staticmethod
    def _sync_smart_dialog_ops(field_combo, op_combo, warn_lbl, old_op=None):
        """字段变更时从 SMART_FIELDS 刷新操作符；旧配置里的非法 op 保留以便改正。

        返回当前字段允许的操作符元组；警告标签即时更新，不等到保存。
        """
        field = field_combo.currentData()
        allowed = tuple(SMART_FIELDS.get(field, ()))
        prev = op_combo.currentData() or op_combo.currentText()
        op_combo.blockSignals(True)
        try:
            op_combo.clear()
            for op in allowed:
                op_combo.addItem(op, op)
            if old_op and old_op not in allowed:
                op_combo.addItem("%s（无效）" % old_op, old_op)
            target = prev if prev in allowed else (old_op if old_op else None)
            if target is not None:
                idx = op_combo.findData(target)
                if idx < 0:
                    idx = op_combo.findText(target)
                if idx >= 0:
                    op_combo.setCurrentIndex(idx)
        finally:
            op_combo.blockSignals(False)
        op = op_combo.currentData() or op_combo.currentText()
        if warn_lbl is not None:
            warning = CommandPanel._smart_pair_warning(field, op)
            warn_lbl.setText(warning)
            warn_lbl.setVisible(bool(warning))
        return allowed

    def _build_smart_dialog(self, old=None, name=None):
        """构造智能条件对话框（不 exec），返回 (dialog, parts) 供测试直接检查。"""
        fields = [(key, self._smart_field_label(key)) for key in SMART_FIELDS]
        dialog = QDialog(self)
        dialog.setWindowTitle("编辑智能文件夹" if old else "新建智能文件夹")
        dialog.setModal(True)
        form = QGridLayout(dialog)
        name_edit = QLineEdit(old.get("name", "") if old else "")
        field_combo = QComboBox()
        for value, label in fields:
            field_combo.addItem(label, value)
        op_combo = QComboBox()
        val_edit = QLineEdit(str(old.get("value", "")) if old else "")
        note_edit = QPlainTextEdit(old.get("note", "") if old else "")
        note_edit.setMaximumHeight(80)
        note_edit.setPlaceholderText("说明这个智能文件夹的用途（tooltip 中展示）")
        warn_lbl = QLabel("")
        warn_lbl.setObjectName("smartOpWarn")
        warn_lbl.setWordWrap(True)
        if old:
            idx = field_combo.findData(old.get("field"))
            if idx >= 0:
                field_combo.setCurrentIndex(idx)
        elif name:
            name_edit.setText("")

        def sync_ops():
            # 仅在仍编辑原字段时保留旧 op：主动换字段后旧组合不再算数。
            stale = (old.get("op") if old and field_combo.currentData() == old.get("field")
                     else None)
            return self._sync_smart_dialog_ops(field_combo, op_combo, warn_lbl, stale)

        sync_ops()
        field_combo.currentIndexChanged.connect(lambda _idx: sync_ops())
        def refresh_warn():
            warning = self._smart_pair_warning(
                field_combo.currentData(),
                op_combo.currentData() or op_combo.currentText())
            warn_lbl.setText(warning)
            warn_lbl.setVisible(bool(warning))

        op_combo.currentIndexChanged.connect(lambda _idx: refresh_warn())
        for row, (label, widget) in enumerate([
                ("名称", name_edit), ("字段", field_combo),
                ("条件", op_combo), ("值", val_edit), ("描述", note_edit)]):
            form.addWidget(QLabel(label), row, 0)
            form.addWidget(widget, row, 1)
        form.addWidget(warn_lbl, len(fields) + 1, 0, 1, 2)
        buttons = QHBoxLayout()
        ok_btn = QPushButton("保存")
        ok_btn.clicked.connect(dialog.accept)
        cancel_btn = QPushButton("取消")
        cancel_btn.clicked.connect(dialog.reject)
        buttons.addStretch(1)
        buttons.addWidget(ok_btn)
        buttons.addWidget(cancel_btn)
        form.addLayout(buttons, len(fields) + 2, 0, 1, 2)
        parts = {"name": name_edit, "field": field_combo, "op": op_combo,
                 "value": val_edit, "note": note_edit, "warn": warn_lbl,
                 "ok": ok_btn}
        return dialog, parts

    def _nav_edit_smart(self, name, desc_only=False):
        if name and self._smart_is_builtin(name):
            self._status("内置条件不可编辑")
            return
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
        dialog, parts = self._build_smart_dialog(old, name)
        if dialog.exec() != QDialog.Accepted or not parts["name"].text().strip():
            return
        candidate = {"name": parts["name"].text().strip(), "field": parts["field"].currentData(),
                     "op": parts["op"].currentData() or parts["op"].currentText(),
                     "value": parts["value"].text().strip(),
                     "note": parts["note"].toPlainText().strip()}
        item, warnings = self._smart_clean(candidate)
        if item is None:
            QMessageBox.warning(self, "条件无效",
                                "；".join(warnings) or "字段/操作符/值不合法，未保存。")
            return
        if any(r is not old and r.get("name") == item["name"] for r in self.smarts):
            QMessageBox.warning(self, "名称重复", "智能文件夹「%s」已存在，未保存。" % item["name"])
            return
        if old:
            self.smarts[self.smarts.index(old)] = item
            if (item["name"] != name and self.nav_filter.get("kind") == "smart"
                    and self.nav_filter.get("key") == name):
                self.nav_filter = {"kind": "smart", "key": item["name"],
                                   "path": "smart." + item["name"]}
        else:
            self.smarts.append(item)
        self._nav_commit("已保存智能文件夹：%s" % item["name"])

    def _nav_delete_smart(self, name):
        if self._smart_is_builtin(name):
            self._status("内置条件不可删除")   # 内置项只读：绝不弹确认后假装删除成功
            return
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

    def _entry_info(self, cmd, badge_text=""):
        """中栏卡片摘要：类型 / 标签 / 运行次数与运行状态。"""
        pieces = [_type_label(cmd), "/".join(cmd.get("tags", ())) or "—"]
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
        return " · ".join(pieces)

    def _append_hint(self, text):
        item = QListWidgetItem()
        item.setFlags(item.flags() & ~Qt.ItemIsSelectable)
        item.setSizeHint(QSize(10, 20))
        label = QLabel(text)
        label.setObjectName("muted")
        self.cmd_list.addItem(item)
        self.cmd_list.setItemWidget(item, label)

    def _clear_all_filters(self):
        """空态入口：一次性清掉搜索词 / 字段 / 树范围 / 本地开关，回到全部命令。"""
        self.search_field = "all"
        self.local_search = False
        self.nav_filter = {"kind": "all", "key": None, "path": "freq"}
        blocked = self.search.blockSignals(True)
        try:
            self.search.clear()
        finally:
            self.search.blockSignals(blocked)
        blocked = self.local_cb.blockSignals(True)
        try:
            self.local_cb.setChecked(False)
        finally:
            self.local_cb.blockSignals(blocked)
        self.search_text = ""
        self._refresh_all()
        self._status("已清除全部筛选")

    def _append_empty_state(self, filtered):
        """0 条结果的不可选中提示行：区分「筛过头」与「无数据」，前者给清除入口。

        整行只占一条 QListWidgetItem，package 在一个 QWidget 里；按钮保持可点
        （行本身不可选），点「清除筛选」走 _clear_all_filters 回到全库。
        """
        host = QWidget()
        host.setObjectName("emptyState")
        row = QVBoxLayout(host)
        row.setContentsMargins(12, 10, 12, 10)
        row.setSpacing(4)
        if filtered:
            title = QLabel("没有匹配的命令 · 筛过头了")
            tip = QLabel("换个关键词，或清除当前筛选条件")
            clear = QPushButton("清除筛选")
            clear.setObjectName("clearFilters")
            clear.setCursor(Qt.PointingHandCursor)
            clear.clicked.connect(self._clear_all_filters)
        else:
            title = QLabel("还没有命令 · 暂无数据")
            tip = QLabel("在左侧「新建命令」添加第一条命令")
        title.setObjectName("emptyTitle")
        tip.setObjectName("muted")
        row.addWidget(title)
        row.addWidget(tip)
        if filtered:
            row.addWidget(clear)
        row.addStretch(1)
        host.setLayout(row)
        item = QListWidgetItem()
        item.setFlags(item.flags() & ~Qt.ItemIsSelectable)
        item.setSizeHint(host.sizeHint())
        self.cmd_list.addItem(item)
        self.cmd_list.setItemWidget(item, host)

    def _append_card(self, cmd, badge_text=""):
        """中栏条目：名字 + 关键信息 + 搜索命中小签；完整命令体只在右栏。

        大结果集惰性挂载：卡片对象照常建好并计入 all_cards，但列表里先放
        纯文本行，点中时再 setItemWidget（3000 条点击 <800ms）。阈值由
        _refresh_left 写入 _lazy_cutoff，保持本方法签名不变（兼容既有 spy）。
        """
        attach = self._lazy_cutoff < 0 or len(self.all_cards) < self._lazy_cutoff
        info = self._entry_info(cmd, badge_text)
        hits = self._hit_fields(cmd)
        card = (self._card_pool.get(cmd["id"]) if not attach
                else self._card_pool.pop(cmd["id"], None))
        # 僵尸卡（已被 deleteLater 销毁但包装器仍留在池中）不可复用，否则
        # setItemWidget 挂上无效 C++ 对象 → 空框 / 点不中 / 遍历时崩溃。
        if not _widget_alive(card):
            card = None
        if card is not None and not card.update_entry(
                cmd, info, hits, running=self.is_running(cmd["id"])):
            self._card_pool.pop(cmd["id"], None)
            card.hide()
            card.deleteLater()
            card = None
        if card is None:
            card = MidEntry(cmd, info, hits, running=self.is_running(cmd["id"]))
            card.clicked.connect(self.select_command)
            card.double_clicked.connect(self._on_mid_double_clicked)
            if not attach:
                self._card_pool[cmd["id"]] = card
        card.set_selected(cmd["id"] == self.selected_id)
        item = QListWidgetItem()
        # 长别名/长摘要按实际内容撑高，避免固定 54px 把文本裁掉。
        row_h = card.sizeHint().height() if attach else 54
        item.setSizeHint(QSize(10, max(54, row_h)))
        item.setData(Qt.UserRole, cmd["id"])
        self.cmd_list.addItem(item)
        if attach:
            self.cmd_list.setItemWidget(item, card)
            # setItemWidget 会给挂上的控件自动 show()；不要再逐个 show()，
            # 3000 条时那是一次 O(n) 的布局/样式重排，实测省下约 0.6s。
        else:
            item.setText(cmd["alias"])
            item.setToolTip("%s\n%s" % (cmd["alias"], info))
            self._lazy_rows.add(cmd["id"])
        self.all_cards.append(card)
        if cmd["id"] == self.selected_id and attach:
            self.cmd_list.setCurrentItem(item)

    def _refresh_left(self, words=None):
        """刷新中栏：当前节点/搜索命中的全部条目，只显示名字与关键信息。

        可见 QListWidget 每 addItem/setItemWidget 一个都会触发全表布局重排，
        万级命令时单次点击左树会卡死（实测 3000 条约 9 秒）。填充期间临时
        隐藏列表，让 Qt 走无布局的批量路径，结束再恢复（实测降到约 0.2 秒）。
        """
        if words is None:
            words = self._search_words()
        pos = self.cmd_list.verticalScrollBar().value()
        was_visible = not self.cmd_list.isHidden()
        if was_visible:
            self.cmd_list.hide()
        try:
            rows = list(self._filtered_commands(words))
            kept = {cmd["id"] for cmd in rows}
            for i in range(self.cmd_list.count()):
                item = self.cmd_list.item(i)
                widget = self.cmd_list.itemWidget(item)
                if widget is None or not _widget_alive(widget):
                    # itemWidget 可能是已被 deleteLater 销毁的僵尸（dump 里
                    # 大量 widget=None 即此）。先解绑，绝不让僵尸回到池里。
                    self.cmd_list.setItemWidget(item, None)
                    continue
                self.cmd_list.setItemWidget(item, None)
                # setItemWidget(item, None) 只解绑、不隐藏：控件仍挂在 viewport
                # 上且 visible，会以旧 geometry 盖住列表形成空框幽灵卡。先 hide()
                # 再 setParent(None) 立刻从控件树摘除，deleteLater 处理前也不会
                # 被 findChildren 找到（否则类型图标数会残留旧卡）。
                widget.hide()
                widget.setParent(None)
                cid = item.data(Qt.UserRole)
                # 关键：解绑过的 QWidget 绝不能再挂回 _card_pool 复用。
                # PySide6 的 setItemWidget(item, None) 会在事件循环里异步销毁
                # 这个 C++ 对象；当下立刻 setItemWidget(item, 同一对象) 虽然
                # itemWidget() 暂时还能取到，但一次事件循环后该 C++ 对象被销毁，
                # 行就变成「有选中框、widget=None」的空白卡/点不中（现场 dump
                # 与最小复现都验证了这一点）。这里直接销毁，下一轮由
                # _append_card 新建卡片；只在池中复用从未挂载过的惰性卡。
                previous = self._card_pool.get(cid) if cid is not None else None
                if previous is widget:
                    self._card_pool.pop(cid, None)
                widget.deleteLater()
            # 不能用 QListWidget.clear()：PySide6/Windows 下，item 的
            # itemWidget 已解绑并 deleteLater 后，clear() 的批量销毁路径会
            # 访问悬空的索引控件指针，实测点第二个节点就 access violation
            # 崩溃（offscreen 平台不触发）。逐个 takeItem 走单条移除路径，
            # 不碰那条批量逻辑，实测连续点击稳定。
            while self.cmd_list.count():
                self.cmd_list.takeItem(0)
            self.all_cards = []
            # 已从结果集消失的命令不留卡片；否则万级命令逐键搜索会堆出成千控件。
            for cid, widget in list(self._card_pool.items()):
                if cid not in kept or not _widget_alive(widget):
                    # deleteLater 是异步的：事件循环处理前它仍挂在 viewport 上
                    # 且 visible，会显示成空框盖住正常卡片。先 hide 再销毁；
                    # 僵尸先从池移除，避免被后续 _append_card 再取出复用。
                    self._card_pool.pop(cid, None)
                    if _widget_alive(widget):
                        widget.hide()
                        widget.deleteLater()
            kind = self.nav_filter.get("kind")
            key = self.nav_filter.get("key")
            if words:
                field = next((name for code, name in SEARCH_FIELDS if code == self.search_field), "全部")
                self.mid_title.setText("搜索结果")
                self.mid_sub.setText("关键词「%s」· %s · %s" % (
                    self.search_text.strip(), field,
                    "当前集合内" if self.local_search else "全局"))
            else:
                label = {"stats": "总览", "all": "全部命令", "cmd": "单条命令",
                         "tag": "标签", "set": "收藏集", "smart": "智能文件夹",
                         "link": "链接入口"}.get(kind, "全部命令")
                self.mid_title.setText("%s · %s" % (label, key) if key else label)
                subs = {"tag": "命令分类标签下的全部条目",
                        "set": "收藏集及其子集合的全部条目",
                        "smart": "满足保存条件的命令", "link": "命令体为 URL / 路径",
                        "cmd": "单条命令", "all": "所有命令", "stats": "所有命令（右栏显示统计）"}
                self.mid_sub.setText(subs.get(kind, "选中集合下的条目"))
            self.mid_count.setText("%d 条" % len(rows))
            lazy = len(rows) > CARD_LAZY_LIMIT
            self._lazy_cutoff = CARD_LAZY_LIMIT if lazy else -1
            self._lazy_rows.clear()
            for cmd in rows:
                self._append_card(cmd)
            if not rows:
                # 0 条时给不可选中的引导行，区分「筛过头」与「无数据」。
                self._append_empty_state(bool(self.commands))
        finally:
            if was_visible:
                self.cmd_list.show()
            self.cmd_list.verticalScrollBar().setValue(pos)

    def select_command(self, cid):
        if self.selected_id == cid:
            return
        self.selected_id = cid
        for card in self.all_cards:
            # all_cards 可能混进已被 deleteLater 销毁的僵尸卡，直接调
            # set_selected 会抛 "Internal C++ object already deleted"。
            if _widget_alive(card):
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
        type_badge = QLabel(_type_label(cmd))   # 链接入口统一显示「链接入口」，不显示 shell/open
        type_badge.setProperty("role", "metaType")
        self.detail_badges.addWidget(type_badge)
        for tag in cmd["tags"]:
            badge = QLabel(tag)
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
        parallel_text = ("互斥（拒绝重复启动）" if cmd.get("parallel") == "互斥"
                         else "允许（可多实例并行）")
        self.detail_meta.setText("工作目录：%s    ·    超时：%s    ·    并行：%s" %
                                 (cwd, timeout_text, parallel_text))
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
                # 固定高度 + 居中，避免长标签与短标签的 pill 高低不齐
                chip.setFixedHeight(22)
                chip.setAlignment(Qt.AlignCenter)
                flow.addWidget(chip)
            flow.addStretch(1)
            self.meta_grid.addWidget(host, row, 1, Qt.AlignTop)

        add_chips(0, "类型", [_type_label(cmd)], role="metaType")
        add_chips(1, "标签", cmd["tags"], role="metaTag")
        add_chips(2, "所属集合", self._groups_of(cmd["id"]), role="metaSet")
        add_chips(3, "智能文件夹", self._smarts_of(cmd), role="metaSmart")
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
            self.blocked_btn.setVisible(False)
            self.running_badge.setVisible(False)
            return
        running = self.is_running(cmd["id"])
        self.run_btn.setText("■ 中断" if running else "▶ 运行")
        self.run_btn.setProperty("role", "danger" if running else "primary")
        refresh_style(self.run_btn)
        self.run_btn.setEnabled(True)
        # 运行中只有一个动作按钮：互斥占用不再显示禁用的「▶ 运行」。
        self.blocked_btn.setVisible(False)
        badge = self.running_badge
        mutual_running = bool(running and cmd.get("parallel") == "互斥")
        badge.setVisible(mutual_running)
        if mutual_running:
            badge.setText("已有实例 · 互斥中")
            badge.setToolTip("「%s」已有实例正在运行；点「■ 中断」结束当前实例后再运行"
                             % cmd["alias"])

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
        self._smart_hits_cache = None
        self.settings["skipTimeout"] = self.skip_timeout
        self.settings["ui"] = self.ui_layout
        self.settings["tag_defs"] = self.tag_defs
        error = save_config(CONFIG_PATH, self.commands, self.settings, self.usage)
        if error:
            self._status("写回 commands.json 失败：%s" % error, 8000)
            return False
        return True

    # ---------------- 可读文档导出（非配置快照） ----------------
    def _export_document(self, path=None, fmt=None):
        """导出所有命令/标签/集合/智能条件的可读文档；返回 (成功?, 路径)。

        两条导入路径必须分别 try：入口按 commandmap.main 顶层包导入时，
        .exportdoc 可用而 ..common 越界；若放在同一个 try 里，第二步失败会
        整体退回裸 exportdoc 导入并抛 ModuleNotFoundError，被 Qt 吞成「点击
        导出没反应」。任何异常都要显式提示，不能静默失败。
        """
        try:
            try:
                from .exportdoc import build_document
            except ImportError:             # 顶层 commandmap 导入路径
                from exportdoc import build_document
            try:
                from ..common import docexport
            except ImportError:             # 顶层 commandmap 导入路径
                from common import docexport
            self.settings["tag_defs"] = self.tag_defs
            doc = build_document(self.commands, self.settings, self.usage, self.tag_defs)
            ok, result = docexport.export_document(
                self, doc, CFG_DIR, "CommandMap-命令手册", path=path, fmt=fmt)
        except Exception as exc:
            QMessageBox.warning(self, "导出失败", str(exc))
            return False, ""
        if ok:
            self._status("已导出命令手册（%d 条命令）：%s" % (len(self.commands), result))
        elif result:
            QMessageBox.warning(self, "导出失败", result)
        return ok, result

    # ---------------- 配置快照导入 / 导出 ----------------
    def _current_bundle(self):
        """当前内存配置的普通 dict 快照（深拷贝由 export_bundle 负责）。"""
        # tag_defs 单一真源是 self.tag_defs：导出/合并前先同步回 settings，
        # 否则导入替换 settings 后旧描述会被 _persist 写回磁盘覆盖。
        self.settings["tag_defs"] = self.tag_defs
        return export_bundle(self.commands, self.settings, self.usage)

    def _export_config(self, path=None):
        """导出 JSON 快照；path 为空时弹保存对话框。返回是否为成功导出。"""
        if not path:
            path, _ = QFileDialog.getSaveFileName(
                self, "导出命令配置", "commandmap_config.json", "JSON 文件 (*.json)")
        if not path:
            return False
        try:
            bundle = self._current_bundle()
            # 复用公共原子写：临时文件 + fsync + os.replace，失败时原快照不受损。
            error = atomic_write_json(path, bundle)
            if error:
                raise OSError(error)
        except Exception as exc:
            QMessageBox.warning(self, "导出失败", str(exc))
            return False
        self._status("已导出 %d 条命令到：%s" % (len(bundle["commands"]), path))
        return True

    def _do_import(self, path, mode="merge"):
        """可测试的导入内核：先严格校验，成功后整体替换内存状态并原子落盘。

        任何校验/读文件/合并/落盘失败都保留原有 commands / settings / usage /
        tag_defs 不变（内存与磁盘哈希均不变），并把失败原因返回给用户。
        返回 (成功?, 提示文本)。
        """
        try:
            with open(path, "r", encoding="utf-8-sig") as fh:
                data = json.load(fh)
        except Exception as exc:
            return False, "读取导入文件失败：%s" % exc
        try:
            error, incoming = validate_import_bundle(data)
        except (ValueError, KeyError, TypeError) as exc:
            return False, "导入校验失败：%s（原配置未改动）" % exc
        if error:
            return False, "导入校验失败：%s（原配置未改动）" % error
        # 替换前保存全部会被改到的内存状态；失败时整组回滚，不留半份导入。
        old = {
            "commands": self.commands, "settings": self.settings, "usage": self.usage,
            "skip_timeout": self.skip_timeout, "sets": self.sets, "smarts": self.smarts,
            "ui_layout": self.ui_layout, "tag_defs": self.tag_defs,
            "selected_id": self.selected_id, "nav_filter": self.nav_filter,
        }
        disk_written = False
        try:
            commands, settings, usage = merge_import_bundle(
                self._current_bundle(), incoming, mode)
            self.commands = commands
            self.settings = settings
            self.usage = usage
            self.skip_timeout = bool(settings.get("skipTimeout"))
            self.sets = settings.get("sets", [])
            self.smarts = settings.get("smarts", [])
            imported_defs = settings.get("tag_defs", {})
            self.tag_defs = imported_defs if isinstance(imported_defs, dict) else {}
            self.ui_layout = dict(old["ui_layout"]) if isinstance(
                old["ui_layout"], dict) else {}
            if not self._persist():
                raise RuntimeError("写回配置失败")
            disk_written = True
            if self.selected_id not in {c["id"] for c in self.commands}:
                self.selected_id = None
            self.nav_filter = {"kind": "all", "key": None, "path": "freq"}
            self._refresh_all()
        except (ValueError, KeyError, TypeError, OSError, RuntimeError) as exc:
            self.commands = old["commands"]
            self.settings = old["settings"]
            self.usage = old["usage"]
            self.skip_timeout = old["skip_timeout"]
            self.sets = old["sets"]
            self.smarts = old["smarts"]
            self.ui_layout = old["ui_layout"]
            self.tag_defs = old["tag_defs"]
            self.selected_id = old["selected_id"]
            self.nav_filter = old["nav_filter"]
            if disk_written:
                # 已落盘但后续步骤失败：用旧状态原子写回，磁盘哈希也回到原值。
                save_config(CONFIG_PATH, old["commands"], old["settings"], old["usage"])
            return False, "导入失败：%s（已回滚，原配置未改动）" % exc
        return True, "导入成功（%s）：%d 条命令" % (
            "替换" if mode == "replace" else "合并", len(self.commands))

    def _import_config(self, path=None, mode=None):
        """产品内入口：选文件 → 选模式 → 调 _do_import；结果写状态栏。"""
        if not path:
            path, _ = QFileDialog.getOpenFileName(
                self, "导入命令配置", "", "JSON 文件 (*.json)")
        if not path:
            return False
        if mode is None:
            box = QMessageBox(self)
            box.setWindowTitle("导入模式")
            box.setText("合并(merge)：保留本地并追加新项；替换(replace)：整包覆盖本地配置。")
            merge_btn = box.addButton("合并 (merge)", QMessageBox.AcceptRole)
            replace_btn = box.addButton("替换 (replace)", QMessageBox.DestructiveRole)
            box.addButton("取消", QMessageBox.RejectRole)
            box.exec()
            clicked = box.clickedButton()
            if clicked is merge_btn:
                mode = "merge"
            elif clicked is replace_btn:
                mode = "replace"
            else:
                return False
        ok, message = self._do_import(path, mode)
        self._status(message, 8000)
        if not ok:
            QMessageBox.warning(self, "导入失败", message)
        return ok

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
                       "tags": [preset_tag] if preset_tag else [], "note": "", "cwd": "", "env": {},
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
        if is_new and not new_command.get("tags"):
            # 没打标签的新建命令不会被任何真实标签/收藏集命中，直接切到
            # 「未分类」分区，保证保存后立刻看得见、选得中。
            self._reveal_untagged_command(new_command["id"])
        self._status("已保存：%s" % new_command["alias"])
        if dialog.action == "run":
            self.run_command(new_command["id"])

    # ---------------- 进程执行 ----------------
    def run_command(self, cid):
        cmd = self._find_command(cid)
        if cmd is None:
            self._status("命令不存在：%s" % cid)
            return
        running = list(self.active_by_id.get(cid, ()))
        if running and cmd.get("parallel") == "互斥":
            # 互斥：拒绝并发，按钮置灰 + 状态提示（唯一 observable 的拒绝行为）。
            self._status("「%s」互斥：已有运行中的实例，不能重复启动" % cmd["alias"])
            return
        if running:
            # 允许：同一命令可并行多个实例（active_by_id 本就是实例集合）。
            self._status("「%s」已并行启动第 %d 个实例" %
                         (cmd["alias"], len(running) + 1))
        if not cmd["body"].strip():
            self._status("命令体为空：%s" % cmd["alias"])
            return
        # 链接入口不是可执行脚本：交给系统默认程序打开，不能起 QProcess。
        # 按 body 判定优先，覆盖「type=open 被编辑框降成 shell」的旧配置。
        if is_link_target(cmd.get("body")) or cmd.get("type") == "open":
            target = cmd["body"].strip()
            err = open_target(target)
            if err:
                self._status("打开失败：%s（%s）" % (target, err), 8000)
                QMessageBox.warning(self, "打开失败", "%s\n%s" % (target, err))
            else:
                self._status("已打开：%s" % target)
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
        instance_note = (" · 第 %d 个实例" % len(running)
                         if running and cmd.get("parallel") != "互斥" else "")
        self._status("运行中：%s（PID %s）%s" %
                     (cmd["alias"], state.proc.processId() or "启动中", instance_note))
        if cmd["parallel"] == "互斥":
            self._status("「%s」互斥运行中：状态栏显示「已有实例」徽标，点「■ 中断」可结束"
                         % cmd["alias"], 6000)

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
        # macOS/Linux 没有 cmd.exe：cmd 类型退化为按 shell 解释 body，不落 .bat，
        # 并在输出里给出一次提示，避免用户把 sh 的报错当成命令本身出错。
        # PYTHONUNBUFFERED=1：子进程 stdout 不做块缓冲，print 一行就实时转发一行；
        # python 再叠加 -u 双保险；shell/cmd 脚本里内嵌的 python 也因此实时输出。
        run_as_shell = typ == "shell" or (typ == "cmd" and os.name != "nt")
        if typ == "cmd" and os.name != "nt":
            self._feed(state, (
                "提示：当前系统没有 cmd.exe，cmd 类型命令按 shell 解释；"
                "Windows 批处理语法不可用。\n").encode("utf-8"), True)
        cmd_env = state.cmd.get("env") or {}
        proc.setProcessEnvironment(_unbuffered_env(cmd_env))
        if not run_as_shell:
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
            # runner 在隐藏窗口里用 subprocess 启动真实子进程，环境不继承 QProcess
            # 的设置，必须把同一份覆盖序列化进 payload。
            spec_env = {"PYTHONUNBUFFERED": "1"}
            spec_env.update(cmd_env)
            spec = {"cwd": effective_cwd, "env": spec_env}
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
        if typ == "cmd" and os.name == "nt":
            proc.setProgram("cmd.exe")
            proc.setNativeArguments('/c "%s"' % script)
            proc.start()
        elif typ in ("cmd", "shell"):
            # 非 Windows 的 cmd 类型在 _start_line 里已决定按 shell 解释原文，
            # 这里不能再执行 prepare_script 写出的 .bat（sh 无法解析 CRLF 批处理）。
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
        decoders = getattr(state, "decoders", None)
        decoder = (decoders[is_error] if decoders is not None
                   else getattr(state, "decoder", None))
        if decoder is None:
            return
        if decoders is None:
            state.last_decoder_is_error = is_error   # 旧单流状态的收尾归因
        # 日志是完整事实：先按原始字节全量解码落盘，UI 1MB 截断只作用于展示层。
        text = decoder.decode(data)
        if text:
            self._log_output(state, text, is_error)
        if state.truncated:
            return
        # 取 UI 专用解码器（兼容尚未带 ui_decoders 的旧 RunState/桩）。
        ui_decoders = getattr(state, "ui_decoders", None)
        ui_dec = (ui_decoders[is_error] if ui_decoders is not None
                  else getattr(state, "ui_decoder", None))
        if ui_dec is None:
            ui_dec = OutputDecoder()
            if ui_decoders is not None:
                ui_decoders[is_error] = ui_dec
            else:
                state.ui_decoder = ui_dec
        size = len(data)
        if state.total_bytes + size > OUTPUT_LIMIT:
            room = max(0, OUTPUT_LIMIT - state.total_bytes)
            # 复用独立解码器只消费 UI 前缀：它逐块同步过 pending（含跨块多字节
            # 的引导字节），room 切在字符中间时只留尾部 pending、立即返回已
            # 解码前缀，不会出现替换符，也不污染日志解码器的字节缓冲。
            ui_text = ui_dec.decode(data[:room]) if room else ""
            if ui_text:
                state.record.append(ui_text, is_error)
            state.total_bytes = OUTPUT_LIMIT
            state.truncated = True
            state.record.append_system("⚠ 单次运行输出超过 1MB，后续内容已截断（日志仍完整）")
        else:
            # 非截断块：让 UI 解码器同步同一字节流（只维护 pending/编码，
            # 输出不重复落 UI——正式展示仍走上面日志解码器的 text）。
            ui_dec.decode(data)
            state.total_bytes += size
            if text:
                state.record.append(text, is_error)

    def _on_finished(self, state, code):
        if state.done:
            return
        # 快速退出的进程可能在事件循环处理 readyRead 前结束：收尾时再抽干管道。
        # 窗口关闭/解释器退出时 C++ 对象可能已析构，那只放弃「补读」，绝不能
        # 提前 return：否则状态停在「运行中」、计时器不清理，留下幽灵卡。
        stdout_data = stderr_data = b""
        try:
            stdout_data = state.proc.readAllStandardOutput().data()
            stderr_data = state.proc.readAllStandardError().data()
        except RuntimeError:
            pass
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
        # 最后一块若正好停在 UTF-8/GBK 多字节中间，解码器会把它暂存到下一块；
        # 进程已退出不会再有下一块，收尾时必须按替换符落地，不能静默吞字。
        decoders = getattr(state, "decoders", None)
        if decoders is None:
            legacy = getattr(state, "decoder", None)
            decoders = ({getattr(state, "last_decoder_is_error", False): legacy}
                        if legacy is not None else {})
        for is_error, decoder in decoders.items():
            if decoder is None:
                continue
            tail = decoder.flush()
            if tail:
                self._log_output(state, tail, is_error)
                if not getattr(state, "truncated", False):
                    state.record.append(tail, is_error)
        self._flush_log_lines(state)     # 先补齐末行，再写脚本路径与收尾行
        self._settle_script(state, key == "success")
        state.done = True
        for timer in (state.timeout_timer, state.kill_timer, state.elapsed_timer):
            if timer is not None:
                timer.stop()
        # QProcess 显式排队回收：即使 _on_finished 的补读路径遇到 C++ 对象已
        # 析构，也不会把 proc 挂在主窗口上一直留到程序退出。
        proc = getattr(state, "proc", None)
        if proc is not None and hasattr(proc, "deleteLater"):
            try:
                proc.deleteLater()
            except RuntimeError:
                pass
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
        # 正常结束、失败退出、用户主动中断都算执行过一次；只有超时（自动兜底
        # 终止）不计，避免把「没真正跑起来/跑飞了」算成用户的一次主动使用。
        # 中断也必须落盘并重建左树，否则「最近/常用」看不到刚跑过的命令。
        persisted = True
        if state.stop_reason in (None, "interrupted"):
            self._bump_usage(state.cmd["id"])
            persisted = self._persist()
            # 执行次数/最近使用已变：左树「常用 / 最近」的子节点与计数
            # 只在 _build_tree 里生成，必须在此主动重建，否则要等下次点导航。
            # 桩对象/嵌入方可能没有完整树，缺失时跳过而不影响收尾。
            if hasattr(self, "_build_tree"):
                self._build_tree()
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
            # 记录卡跨详情/统计页复用：可能挂在任一布局，也可能已被摘下只留在
            # 宿主控件（clear_layout(reuse=True)）；按布局内容查找，找不到就直接销毁。
            for layout in (self.detail_records_layout, self.global_records_layout):
                if layout.indexOf(rec) >= 0:
                    layout.removeWidget(rec)
                    break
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


def _saved_access_state():
    """构造窗口前读取主题/字体档位，让首屏图标按真实主题绘制而非默认 dark。"""
    try:
        raw, _err = read_json_file(CONFIG_PATH)
        ui = raw.get("ui") if isinstance(raw, dict) else None
        ui = ui if isinstance(ui, dict) else {}
        theme = ui.get("theme", "dark")
        return (theme if theme in ("dark", "light") else "dark",
                clamp_font_scale(ui.get("fontScale", 0)))
    except Exception:
        return "dark", 0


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
    # 主题/字体档位必须在构造窗口前落地：图标工厂读 app.property("theme")，
    # 构造期创建的 QIcon 会按主题缓存，晚一步设置会让浅色用户首屏拿到暗色图标。
    saved_theme, saved_scale = _saved_access_state()
    apply_theme(app, saved_theme, saved_scale)   # 唯一一次全局样式设置
    window = CommandPanel()
    # 关键：任务栏按钮在 show 那一刻抓窗口 HICON(ICON_BIG) 并缓存，那一刻
    # Qt 还没把 QIcon 转成原生 HICON（winId 后 ICON_BIG 仍为 0），抓到空值就
    # 固化成 pythonw 通用图标，移动窗口才重取。必须在 show 之前用产品 .ico
    # 同步注入原生 HICON，让按钮首次抓取就是专用图标。AppID 注册表只影响
    # 跳转列表，管不到按钮本身。失败静默，不影响启动。
    try:
        _winapp_set_hicon(int(window.winId()), os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "assets", "commandmap.ico"))
    except Exception:
        pass
    window.show()
    # 任务栏图标在窗口 show 那一刻按 AppID 查 Explorer 缓存：早期通知异步，
    # 首次启动可能还没处理完就固化成 pythonw 通用图标。显示后下一轮事件里
    # 重设窗口 HICON + 同步重写并通知 AppID 图标，规避首次加载不出/缓存回退。
    def _late_rebind_taskbar_icon():
        try:
            window.setWindowIcon(make_app_icon())
        except Exception:
            pass
        try:
            _ico = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "assets", "commandmap.ico")
            # Qt 首帧可能用 QIcon 重设 HICON，这里再同步注入一次产品图标兜底
            _winapp_set_hicon(int(window.winId()), _ico)
            _winapp_rebind_icon("cobyg.desktools.commandmap", _ico, "CommandMap")
        except Exception:
            pass

    QTimer.singleShot(0, _late_rebind_taskbar_icon)
    sys.exit(app.exec())
