# -*- coding: utf-8 -*-
"""SSHMap：共享常量、路径、事件日志与小工具（模块拆分后的公共底座）。"""
import atexit
import codecs
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QByteArray, QObject, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction, QColor, QFont, QFontMetrics, QIcon, QKeySequence, QPainter, QPen, QPixmap,
    QShortcut, QTextCharFormat, QTextCursor, QTextDocument,
)
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QDockWidget, QFileDialog, QFrame, QGridLayout, QGroupBox,
    QHBoxLayout, QInputDialog, QLabel, QLayout, QLineEdit, QListWidget,
    QListWidgetItem, QMainWindow, QMenu, QMessageBox, QPlainTextEdit, QPushButton,
    QScrollArea, QSizePolicy, QSplitter, QStackedWidget, QStatusBar, QStyleOptionViewItem,
    QStyledItemDelegate, QTabBar, QTextEdit, QToolButton, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget,
)

# 模块位于 desk-tools/app/lib/sshmap/，上溯三级回到 desk-tools/
_SCRIPT_PATH = Path(__file__).resolve().parents[3]
CFG_DIR = _SCRIPT_PATH / "app" / "cfg"
HOSTS_PATH = CFG_DIR / "sshmap_hosts.json"
COMMANDS_PATH = CFG_DIR / "sshmap_commands.json"
SETTINGS_PATH = CFG_DIR / "sshmap_settings.json"   # ui / tag_defs / sets / smarts / usage
KNOWN_HOSTS_PATH = CFG_DIR / "sshmap_known_hosts"
LOG_DIR = _SCRIPT_PATH / "app" / "logs"
LOG_PATH = LOG_DIR / "sshmap.log"

# paramiko 懒加载：顶层 import 会拖慢冷启动；模块级变量保留供测试注入假实现。
paramiko = None


def _get_paramiko():
    global paramiko
    if paramiko is None:
        try:
            import paramiko as _p
            paramiko = _p
        except ImportError:
            return None
    return paramiko


LOG_MAX_BYTES = 10 * 1024 * 1024         # 超过 10MB 轮转为 .log.old（覆盖旧文件）
IDLE_SECONDS = 15 * 60                   # 最后 send/recv 超过此时长自动断开（验收可临时调小）
IDLE_WARN_SECONDS = 60                   # 到点前预警；调试把 IDLE_SECONDS 调小于此值时跳过预警
KEEPALIVE_SECONDS = 30
CONNECT_TIMEOUT = 10
RECV_SIZE = 4096
TAB_SPACES = 4

ENV_CHOICES = ("生产", "测试", "跳板", "未标注")

# 导航树分区（与 CommandMap NAV_KINDS 对齐）
NAV_KINDS = ("stats", "all", "frequent", "recent", "sets", "smarts", "tags", "hosts", "commands", "sessions")
VIEW_STATS, VIEW_SESSION, VIEW_COMMAND, VIEW_HOST = "stats", "session", "command", "host"

# 性能约束：回滚上限 / 高亮上限 / 搜索防抖 / 结果上限
MAX_SCROLLBACK = 4000          # 每会话最多保留的终端行数，超出从头部裁剪
MAX_HIGHLIGHTS = 300           # 单次 ExtraSelection 上限，避免高频输出 O(N) 抖动
SEARCH_DEBOUNCE_MS = 60        # 命令搜索防抖
MAX_COMMAND_RESULTS = 2000     # 中栏命令列表最多渲染条数
NAV_INDENT = 30                # 树缩进，与 CommandMap/FileMap 一致
NAV_ROW_HEIGHT = 24
NAV_MIN_WIDTH = 190            # 左栏最小宽度：长命令名由委托省略号处理，不撑宽面板
PANE_MIN_WIDTH = 110           # 四栏 splitter 每栏最小宽度
# 高危命令词表：命中即二次确认，生产环境还需额外勾选确认框。
# 只做文本匹配，不做 shell 语义解析——宁可多问一次，不可漏拦一次。
DANGEROUS_PATTERNS = (
    (r"(^|[;&|]\s*)rm\s+(-[a-zA-Z]*[rfF][a-zA-Z]*\s+)+", "删除文件"),
    (r"\b(reboot|shutdown|halt|poweroff)\b", "重启/关机"),
    (r"\b(systemctl|service)\s+(stop|restart|disable|mask)\b", "服务变更"),
    (r"\b(pkill|killall|kill\s+-9)\b", "终止进程"),
    (r"\b(mkfs(\.[\w-]+)?|fdisk|parted|dd\s+if=)", "磁盘破坏"),
    (r"\b(chmod|chown)\s+-[a-zA-Z]*R", "递归权限变更"),
    (r"\bgit\s+(push|reset\s+--hard|clean\s+-[a-zA-Z]*f)", "代码库变更"),
    (r"\bcurl\b.{0,120}\|\s*(ba)?sh\b", "远程脚本执行"),
)

# Qt 样式表的 font-family 不支持逗号回退链，按平台选一个同时覆盖中西文的单一字体。
# Windows 用微软雅黑（Segoe UI 的中文覆盖依赖系统替换，QSS 里写回退链会退化）。
UI_FONT = "Microsoft YaHei UI" if os.name == "nt" else "SF Pro Text"

def tag_tone(tag):
    """标签→固定色调序号，QSS 里定义 0..5 六种颜色；同一标签每次启动颜色一致。"""
    return sum(ord(c) for c in tag) % 6


def risk_labels(text):
    """返回命中的高危类型列表；只做保守的文本匹配，宁可多问一次。"""
    if not text:
        return []
    return [label for pattern, label in DANGEROUS_PATTERNS
            if re.search(pattern, text, re.IGNORECASE)]


def command_allowed(cmd, env):
    """命令是否在当前环境可见：envs 为空表示全环境适用。"""
    envs = cmd.get("envs") or []
    return not envs or not env or env in envs


def expand_template(text, host):
    """${HOST}/${USER}/${TODAY}/${ENV} 逐主机渲染，未定义变量原样保留。"""
    if not text or "${" not in text:
        return text
    values = {
        "HOST": str(host.get("host", "")),
        "NAME": str(host.get("name", "")),
        "USER": str(host.get("user", "")),
        "ENV": str(host.get("env", "")),
        "TODAY": datetime.now().strftime("%Y-%m-%d"),
    }
    out = text
    for key, value in values.items():
        out = out.replace("${%s}" % key, value)
    return out

# ---------------------------------------------------------------------------
# 事件日志：只记事件，不记输出流；单文件追加，10MB 轮转
# ---------------------------------------------------------------------------
_LOG_LOCK = threading.Lock()
_LOG_HANDLE = None


def _log_write(text, flush=False):
    global _LOG_HANDLE
    with _LOG_LOCK:
        try:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            if _LOG_HANDLE is None:
                _LOG_HANDLE = open(LOG_PATH, "a", encoding="utf-8")
            _LOG_HANDLE.write(text)
            if flush:
                _LOG_HANDLE.flush()
        except Exception:
            pass


def _log_event(text):
    # 事件日志量很小，逐条 flush：外部编辑器/搜索随时能看到最新事件
    _log_write("[%s] %s\n" % (datetime.now().strftime("%H:%M:%S"), text), flush=True)


def rotate_log_if_needed():
    """启动与每次会话结束时各查一次；超限则旧文件转 .old，下一次写入新建空文件。"""
    global _LOG_HANDLE
    with _LOG_LOCK:
        try:
            if _LOG_HANDLE is not None:
                _LOG_HANDLE.flush()
            if not LOG_PATH.exists() or LOG_PATH.stat().st_size <= LOG_MAX_BYTES:
                return
            if _LOG_HANDLE is not None:
                _LOG_HANDLE.close()
                _LOG_HANDLE = None
            os.replace(LOG_PATH, LOG_PATH.parent / (LOG_PATH.name + ".old"))
            with open(LOG_PATH, "w", encoding="utf-8"):   # 新文件立即建好，从空开始
                pass
        except Exception:
            pass


def close_log():
    global _LOG_HANDLE
    with _LOG_LOCK:
        if _LOG_HANDLE is not None:
            try:
                _LOG_HANDLE.flush()
                _LOG_HANDLE.close()
            except Exception:
                pass
            _LOG_HANDLE = None
