# -*- coding: utf-8 -*-
"""SSHMap：共享常量、路径、事件日志与小工具（模块拆分后的公共底座）。"""
import atexit
import codecs
import json
import os
import re
from functools import lru_cache
import shlex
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

try:
    from ..common.logfile import DEFAULT_LOG_MAX_BYTES, RotatingLogFile
except ImportError:                       # 顶层 sshmap 包（app/lib 直接入 sys.path）
    from common.logfile import DEFAULT_LOG_MAX_BYTES, RotatingLogFile

# 模块位于 desk-tools/app/lib/sshmap/，上溯三级回到 desk-tools/
_SCRIPT_PATH = Path(__file__).resolve().parents[3]


def _writable_dir(subdir):
    """返回可写的数据目录；安装目录只读时回退到当前用户目录。

    Windows 上保持 app/<subdir> 原位置不动（用户约定：配置随程序走）。
    macOS / Linux 上若把程序放进 /Applications 或 /usr/share 等只读目录，
    原路径 mkdir 会抛 PermissionError 导致启动即崩；此时回退到
    ``XDG_CONFIG_HOME/desktools``（Linux）或 ``~/Library/Application Support/desktools``
    （macOS），不依赖外部库。目录存在且可写时仍用安装目录，兼容既有部署。
    """
    install = _SCRIPT_PATH / "app" / subdir
    if os.name == "nt":
        return install
    try:
        if install.is_dir() and os.access(install, os.W_OK):
            return install
    except OSError:
        pass
    if sys.platform == "darwin":
        user_dir = Path.home() / "Library" / "Application Support" / "desktools"
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
        user_dir = Path(base) / "desktools"
    return user_dir / subdir


CFG_DIR = _writable_dir("cfg")
HOSTS_PATH = CFG_DIR / "sshmap_hosts.json"
COMMANDS_PATH = CFG_DIR / "sshmap_commands.json"
SETTINGS_PATH = CFG_DIR / "sshmap_settings.json"   # ui / tag_defs / sets / smarts / usage
KNOWN_HOSTS_PATH = CFG_DIR / "sshmap_known_hosts"
LOG_DIR = _writable_dir("logs")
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


LOG_MAX_BYTES = DEFAULT_LOG_MAX_BYTES    # 超过 10MB 轮转为 .log.old（覆盖旧文件）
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
TRIM_BATCH = 500              # 每攒够 500 行再裁一次，避免 tail -f 每来一行删一行
MAX_HIGHLIGHTS = 300           # 单次 ExtraSelection 上限，避免高频输出 O(N) 抖动
SEARCH_DEBOUNCE_MS = 60        # 命令搜索防抖
MAX_COMMAND_RESULTS = 2000     # 中栏命令列表最多渲染条数
NAV_INDENT = 30                # 树缩进，与 CommandMap/FileMap 一致
NAV_ROW_HEIGHT = 24
NAV_MIN_WIDTH = 190            # 左栏最小宽度：长命令名由委托省略号处理，不撑宽面板
PANE_MIN_WIDTH = 110           # 四栏 splitter 每栏最小宽度
# 高危命令闸门：结构识别优先——shlex 拆词 → 跳过 sudo/env 等前缀 → 用真正的
# argv[0] basename 匹配；sh -c / bash -c 的引号负载递归检查。正则只兜底
# shlex 无法解析（引号未闭合）与管道式远程脚本。宁可多问一次，不可漏拦一次。
# 保留 DANGEROUS_PATTERNS 名称作为文本兜底词表（历史调用方/测试兼容）。
DANGEROUS_PATTERNS = (
    (r"\b(curl|wget)\b.{0,160}\|\s*(?:sudo\s+)?(?:\S*/)?(ba|z|k|da)?sh\b", "远程脚本执行"),
)
_FALLBACK_PATTERNS = (
    (r"\brm\s+(?:-[a-zA-Z]*[rfF][a-zA-Z]*\s+)+", "删除文件"),
    (r"\b(shred|truncate)\b", "删除文件"),
    (r"\b(reboot|shutdown|halt|poweroff)\b", "重启/关机"),
    (r"\b(systemctl|service)\s+(stop|restart|disable|mask)\b", "服务变更"),
    (r"\b(pkill|killall|kill\s+-9)\b", "终止进程"),
    (r"\b(mkfs(\.[\w-]+)?|fdisk|parted|dd\s+(if|of)=)", "磁盘破坏"),
    (r"\b(chmod|chown)\s+[^;\s]+\s+-[a-zA-Z]*R", "递归权限变更"),
    (r"\bgit\s+(push|reset\s+--hard|clean\s+-[a-zA-Z]*f)", "代码库变更"),
)

_PREFIX_CMDS = {"sudo", "env", "nice", "nohup", "ionice", "timeout",
                "command", "exec", "time", "doas"}
_SHELL_CMDS = {"sh", "bash", "dash", "zsh", "ksh", "fish", "csh", "tcsh", "ash"}
# python -c / perl -e 等：选项后的代码串不是 shell argv，但同样是远端可执行负载。
_INTERPRETER_CMDS = frozenset({"python", "python2", "python3", "perl", "ruby",
                               "node", "php", "lua"})
_INTERPRETER_CODE_OPTS = frozenset({"-c", "-e", "-E"})
_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_OPTS_WITH_VALUE = {"-u", "-g", "-p", "-C", "-t", "-T", "-n", "-c", "-k", "-s", "-e"}
_XARGS_OPTS_VALUE = {"-I", "-J", "-L", "-n", "-P", "-s", "-E", "-e", "-S"}
# 命令替换 / 反引号里的负载不是 argv[0]，必须先抽出来再递归检查。
_SUBST_RE = re.compile(r"\$\(([^()]*)\)|`([^`]*)`")
# 进程替换 <(cmd) / >(cmd) 生成的是可执行的 fd/文件，负载同样要先抽出来。
_PROCSUB_RE = re.compile(r"[<>](\(([^()]*)\))")
_EVAL_CMDS = frozenset({"eval", "source", "."})
_REDIRECT_OPS = (">", ">>", ">|")
_SCRIPT_EXEC_LABEL = "远程脚本执行"
_MAX_SHELL_DEPTH = 4
# shell 的分组括号与控制关键字不会被 shlex 当作分隔符：若不先归一化，
# `(rm -rf /)` 的 argv[0] 是 `(rm`，`then rm -rf /` 的 argv[0] 是 `then`，
# 整条高危命令就会绕过按 argv[0] 匹配的结构识别。
_SHELL_GROUP_RE = re.compile(r"[(){}]")
_SHELL_CONTROL_WORDS = frozenset({
    "if", "then", "elif", "else", "fi", "for", "while", "until", "do",
    "done", "case", "esac", "select", "function", "in", "!",
})

# Qt 样式表的 font-family 不支持逗号回退链，按平台选一个同时覆盖中西文的单一字体。
# Windows 用微软雅黑（Segoe UI 的中文覆盖依赖系统替换，QSS 里写回退链会退化）。
try:
    from ..common.qss import UI_FONT      # 与 CommandMap / FileMap 同一字体宏
except ImportError:
    from common.qss import UI_FONT

def tag_tone(tag):
    """标签→固定色调序号，QSS 里定义 0..5 六种颜色；同一标签每次启动颜色一致。"""
    return sum(ord(c) for c in tag) % 6


def _split_segments(text):
    """按 shell 分隔符拆成词序列；返回 (segments, ok)，引号未闭合时 ok=False。"""
    lexer = shlex.shlex(text.replace("\r", " "), posix=True,
                        punctuation_chars=";&|<>")
    lexer.whitespace_split = True
    lexer.commenters = ""
    segments, cur = [], []
    try:
        for tok in lexer:
            if tok[0] in ";&|<>" or tok.endswith(">"):
                if cur:
                    segments.append(cur)
                    cur = []
            else:
                cur.append(tok)
    except ValueError:
        return [], False
    if cur:
        segments.append(cur)
    return segments, True


def _lex_tokens(text):
    """与 _split_segments 同一套 shlex 规则，供 here-doc / 重定向抽取复用。"""
    lexer = shlex.shlex(str(text).replace("\r", " "), posix=True,
                        punctuation_chars=";&|<>")
    lexer.whitespace_split = True
    lexer.commenters = ""
    return list(lexer)


def _join_tokens(tokens):
    """递归复查时把 argv 还原成可再次 shlex 拆词的文本。"""
    return " ".join(shlex.quote(str(t)) for t in tokens)


def _strip_shell_control(tokens):
    """剥掉段首的 shell 控制关键字，让真正要执行的命令成为 argv[0]。"""
    toks = list(tokens)
    while toks and str(toks[0]).lower() in _SHELL_CONTROL_WORDS:
        toks = toks[1:]
    return toks


def _effective_argv(tokens):
    """跳过 sudo/env/nice 等前缀与赋值，取真正要执行的 argv。"""
    toks = list(tokens)
    while toks:
        head = toks[0]
        if _ASSIGN_RE.match(head):
            toks = toks[1:]
            continue
        name = os.path.basename(head).lower()
        if name not in _PREFIX_CMDS:
            return toks
        toks = toks[1:]
        i = 0
        while i < len(toks):
            tok = toks[i]
            if _ASSIGN_RE.match(tok):
                i += 1
            elif tok.startswith("-"):
                i += 1
                if tok in _OPTS_WITH_VALUE and i < len(toks):
                    i += 1                       # -u root / -n 5 / -c 3 ...
            elif name == "timeout" and re.fullmatch(r"\d+(?:\.\d+)?[smhd]?", tok):
                i += 1
            else:
                break
        toks = toks[i:]
    return toks


def _shell_payload(tokens):
    """sh/bash -c '...' 的引号负载（含 -lc / -ec 组合选项）。"""
    argv = _effective_argv(tokens)
    if len(argv) < 2 or os.path.basename(argv[0]).lower() not in _SHELL_CMDS:
        return None
    for i, tok in enumerate(argv[1:], 1):
        if tok.startswith("-") and "c" in tok[1:]:
            return argv[i + 1] if i + 1 < len(argv) else None
    return None


def _eval_payload(tokens):
    """eval / source / . 的参数本身就是待执行的命令行。"""
    argv = _effective_argv(tokens)
    if len(argv) >= 2 and os.path.basename(str(argv[0])).lower() in _EVAL_CMDS:
        return " ".join(str(t) for t in argv[1:])
    return None


def _interpreter_payload(tokens):
    """python -c / perl -e 等选项后的代码串：按负载递归，而非当成普通参数。"""
    argv = _effective_argv(tokens)
    if len(argv) < 3:
        return None
    if os.path.basename(str(argv[0])).lower() not in _INTERPRETER_CMDS:
        return None
    for i, tok in enumerate(argv[1:], 1):
        if str(tok) in _INTERPRETER_CODE_OPTS and i + 1 < len(argv):
            return " ".join(str(t) for t in argv[i + 1:])
    return None


def _conservative_labels(text):
    """代码串不是 shell argv：用词表兜底识别内嵌的破坏命令（宁可多问一次）。"""
    return [label for pattern, label in _FALLBACK_PATTERNS
            if re.search(pattern, str(text), re.IGNORECASE)]


def _redirect_targets(source):
    """[(重定向目标, 写入该目标的段 argv)]：落盘脚本再由 sh 执行时用它追溯负载。"""
    try:
        toks = _lex_tokens(source)
    except ValueError:
        return []
    writes = []
    for i, tok in enumerate(toks[:-1]):
        if tok not in _REDIRECT_OPS:
            continue
        start = i - 1
        while start >= 0 and toks[start] not in (";", "&", "|", "<", ">"):
            start -= 1
        producer = [t for t in toks[start + 1:i] if t not in (";", "&", "|", "<", ">")]
        if producer:
            writes.append((toks[i + 1], producer))
    return writes


def _procsub_shell(source):
    """进程替换的参数由 shell 直接执行：拆词后用 argv[0] 判断是否 shell 段。"""
    stripped = _PROCSUB_RE.sub(" __PROCSUB__ ", source)
    segments, ok = _split_segments(_SHELL_GROUP_RE.sub(" ", stripped))
    if not ok:
        return False
    for tokens in segments:
        argv = _effective_argv(_strip_shell_control(tokens))
        if argv and os.path.basename(str(argv[0])).lower() in _SHELL_CMDS | _EVAL_CMDS:
            return True
    return False


def _heredoc_payloads(lines):
    """从 here-doc 分隔符之后取正文（含单行写法），再递归走结构识别。"""
    payloads = []
    for i, line in enumerate(lines):
        try:
            toks = _lex_tokens(line)
        except ValueError:
            continue
        for j, tok in enumerate(toks):
            if tok not in ("<<", "<<-") or j + 1 >= len(toks):
                continue
            delim = toks[j + 1].strip("'\"")
            body = []
            for follow in lines[i + 1:]:
                if follow.strip() == delim:
                    break
                body.append(follow)
            if body:
                payloads.append("\n".join(body))
                for line in body:
                    try:
                        argv = _effective_argv(_lex_tokens(line))
                    except ValueError:
                        continue
                    if argv and os.path.basename(str(argv[0])).lower() in ("echo", "printf"):
                        payloads.append(_join_tokens(argv[1:]))
            inline = list(toks[j + 2:])
            if inline and inline[-1] == delim:
                inline.pop()
            if inline:
                payloads.append(" ".join(inline))
                inline_argv = _effective_argv(inline)
                if inline_argv and os.path.basename(str(inline_argv[0])).lower() in ("echo", "printf"):
                    payloads.append(_join_tokens(inline_argv[1:]))
            break
    return payloads


def _rf_flag(tok, *, recursive_only=False):
    if tok.startswith("--"):
        return tok in (("--recursive",) if recursive_only
                       else ("--recursive", "--force"))
    if not tok.startswith("-"):
        return False
    return ("R" in tok[1:]) if recursive_only else any(c in "rRfF" for c in tok[1:])


def _nested_labels(argv, depth):
    """find -exec / xargs 后面跟的是另一条命令：重新走一遍结构识别。"""
    if depth >= _MAX_SHELL_DEPTH or not argv:
        return []
    return _labels_for_text(" ".join(shlex.quote(str(t)) for t in argv), depth + 1)


def _xargs_argv(args):
    """跳过 xargs 自身的选项，取真正要执行的命令与参数。"""
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == "--":
            return args[i + 1:]
        if tok.startswith("-") and tok != "-":
            i += 2 if (tok in _XARGS_OPTS_VALUE and i + 1 < len(args)) else 1
            continue
        break
    return args[i:]


def _rule_labels(tokens, depth=0):
    """对单段 argv 做命令名/参数匹配，不依赖命令词出现的位置。"""
    argv = _effective_argv(tokens)
    if not argv:
        return []
    name = os.path.basename(argv[0]).lower()
    args = argv[1:]
    labels = []
    if name in ("find", "xargs"):
        if name == "xargs":
            nested = _xargs_argv(args)
            # xargs/find -exec 后的 rm 不需要 -rf 也是实打实的删除：
            # 目标由前置管道或 find 的结果决定，破坏力不靠参数开关体现。
            cmd = _effective_argv(nested)
            if cmd and os.path.basename(str(cmd[0])).lower() == "rm":
                labels.append("删除文件")
            labels.extend(_nested_labels(nested, depth))
        for i, tok in enumerate(args):
            if tok in ("-exec", "-execdir"):
                tail = args[i + 1:]
                end = next((j for j, t in enumerate(tail) if t in (";", "+")), len(tail))
                cmd = _effective_argv(tail[:end])
                if cmd and os.path.basename(str(cmd[0])).lower() == "rm":
                    labels.append("删除文件")
                labels.extend(_nested_labels(tail[:end], depth))
        # find -delete 与 find -exec rm 破坏力等价：删除的是匹配到的文件本身，
        # 不能因为没起子进程就漏过二次确认（sudo find / -delete 同样命中）。
        if name == "find" and any(str(t).lower() == "-delete" for t in args):
            labels.append("删除文件")
    if name == "rm" and any(_rf_flag(t) for t in args):
        labels.append("删除文件")
    if name == "shred":
        labels.append("删除文件")
    if name == "truncate":
        labels.append("磁盘破坏")
    if name in ("reboot", "shutdown", "halt", "poweroff"):
        labels.append("重启/关机")
    if name in ("systemctl", "service") and any(
            t in ("stop", "restart", "disable", "mask") for t in args):
        labels.append("服务变更")
    if name in ("pkill", "killall") or (
            name == "kill" and any(t in ("-9", "-SIGKILL", "--kill") for t in args)):
        labels.append("终止进程")
    if name.startswith("mkfs") or name in ("fdisk", "parted") or (
            name == "dd" and (any(t.startswith("if=") for t in args) or
                              any(t.startswith("of=") and t[3:].startswith("/dev/")
                                  for t in args))):
        labels.append("磁盘破坏")
    if name in ("chmod", "chown") and any(_rf_flag(t, recursive_only=True) for t in args):
        labels.append("递归权限变更")          # chmod 777 -R / 也算
    if name == "git" and ("push" in args or
                          ("reset" in args and any("--hard" in t for t in args)) or
                          ("clean" in args and any(t.startswith("-f") or t == "--force"
                                                   for t in args))):
        labels.append("代码库变更")
    return labels


def _labels_for_text(text, depth=0):
    labels = []

    def add(label):
        if label not in labels:
            labels.append(label)

    # shell 把换行当命令分隔符，但 shlex 会把 \n 当普通空白吞掉：
    # 必须逐行做结构识别，否则「echo hi\nrm -rf /」第二行起整段漏检。
    lines = re.split(r"\r\n|\r|\n", str(text or ""))
    sources = lines if len(lines) > 1 else [str(text or "")]
    if len(lines) > 1:
        # 归一化整段再查一遍，兜住 curl ... |\nsh 这类跨行管道/命令替换。
        sources.append(" ".join(lines))
    if depth < _MAX_SHELL_DEPTH:
        # here-doc 正文是独立脚本：分隔符之后的内容不能按 cat 的参数看待。
        for payload in _heredoc_payloads(lines):
            for label in _labels_for_text(payload, depth + 1):
                add(label)
    for source in sources:
        if not source.strip():
            continue
        if depth < _MAX_SHELL_DEPTH:
            # $(...) / `...` 里的命令不是外层 argv[0]，抽出负载递归检查。
            # 必须在括号归一化之前从原文提取，否则 $(rm -rf /) 会被拆散漏检。
            for m in _SUBST_RE.finditer(source):
                payload = m.group(1) if m.group(1) is not None else m.group(2)
                if payload:
                    for label in _labels_for_text(payload, depth + 1):
                        add(label)
            for m in _PROCSUB_RE.finditer(source):
                payload = m.group(2)
                if payload:
                    for label in _labels_for_text(payload, depth + 1):
                        add(label)
                if _procsub_shell(source):
                    add(_SCRIPT_EXEC_LABEL)     # shell 直接执行进程替换产生的 fd

        # ()/{} 在 shell 里是分组语法，交给 shlex 会粘到命令名上；先换成空白。
        normalized = _SHELL_GROUP_RE.sub(" ", source)
        segments, ok = _split_segments(normalized)
        if not ok:
            # 引号未闭合：无法可靠拆词，退回保守文本匹配，宁可多问一次。
            for pattern, label in _FALLBACK_PATTERNS:
                if re.search(pattern, source, re.IGNORECASE):
                    add(label)
        else:
            redirects = _redirect_targets(normalized)
            for idx, tokens in enumerate(segments):
                # if/then/for/do/! 等只是控制结构，命令本体从下一段/下一词开始。
                tokens = _strip_shell_control(tokens)
                if not tokens:
                    continue
                can_recurse = depth < _MAX_SHELL_DEPTH
                shell_payload = _shell_payload(tokens) if can_recurse else None
                eval_payload = None if shell_payload is not None else (
                    _eval_payload(tokens) if can_recurse else None)
                interp_payload = _interpreter_payload(tokens) if can_recurse else None
                argv = _effective_argv(tokens)
                name = os.path.basename(str(argv[0])).lower() if argv else ""
                if eval_payload is not None and name in _EVAL_CMDS:
                    # source / . / eval：参数本身就是待执行代码，按远程脚本执行标注。
                    add(_SCRIPT_EXEC_LABEL)
                    for label in _labels_for_text(eval_payload, depth + 1):
                        add(label)
                    for label in _conservative_labels(eval_payload):
                        add(label)
                    continue
                if interp_payload is not None:
                    # python -c / perl -e：代码串非 shell argv，递归 + 词表兜底。
                    for label in _labels_for_text(interp_payload, depth + 1):
                        add(label)
                    for label in _conservative_labels(interp_payload):
                        add(label)
                    continue
                if shell_payload is not None:
                    for label in _labels_for_text(shell_payload, depth + 1):
                        add(label)
                    continue
                if name in _SHELL_CMDS and (idx > 0 or any(
                        str(t) for t in argv[1:] if not str(t).startswith("-"))):
                    # shell 出现在任意段（含首位）：脚本路径/进程替换/管道输入
                    # 都是交给 shell 执行的负载，无 -c 时按远程脚本执行标注。
                    add(_SCRIPT_EXEC_LABEL)
                    if can_recurse:
                        for prev in segments[:idx]:
                            if not prev:
                                continue
                            # echo/printf 等只是把脚本文本送到管道：argv[0] 之外的
                            # 参数才是真正交给 shell 执行的负载，两段都要查。
                            prev_argv = _effective_argv(prev)
                            for payload in (_join_tokens(prev),
                                            _join_tokens(prev_argv[1:]) if prev_argv else ""):
                                if payload:
                                    for label in _labels_for_text(payload, depth + 1):
                                        add(label)
                        # curl ... > x.sh; sh x.sh：重定向目标把两段串起来。
                        for target, producer in redirects:
                            if any(str(t) == target for t in argv[1:]):
                                for label in _labels_for_text(_join_tokens(producer), depth + 1):
                                    add(label)
                    continue
                for label in _rule_labels(tokens, depth):
                    add(label)
        for pattern, label in DANGEROUS_PATTERNS:  # 管道式远程脚本等文本语义
            if re.search(pattern, source, re.IGNORECASE):
                add(label)
    return labels


def risk_hits(text):
    """返回 [(高危类型, 首次命中行号)]，供闸门提示具体第几行。"""
    lines = re.split(r"\r\n|\r|\n", str(text or ""))
    sources = [(line, i) for i, line in enumerate(lines, 1)]
    if len(lines) > 1:
        sources.append((" ".join(lines), 1))       # 跨行管道：行号记在起点
    hits, seen = [], set()
    for source, line_no in sources:
        for label in _labels_for_text(source):
            if label not in seen:
                seen.add(label)
                hits.append((label, line_no))
    return hits


@lru_cache(maxsize=4096)
def _risk_labels_cached(text):
    """同一命令体的解析结果只算一次；规则表固定，结果与时间无关。"""
    return tuple(label for label, _line in risk_hits(text))


def clear_risk_cache():
    """规则/命令体批量替换后可由测试或调用方主动失效。"""
    _risk_labels_cached.cache_clear()


def risk_labels(text):
    """返回命中的高危类型列表；结构识别 + 文本兜底，宁可多问一次。"""
    if not text:
        return []
    return list(_risk_labels_cached(str(text)))


def command_allowed(cmd, env):
    """命令是否在当前环境可见：envs 为空表示全环境适用。

    未标注主机（env 为空）不能命中只限「生产」等具体环境的白名单；
    过去 `not env` 恒真会让生产专用命令出现在未标注主机上。
    """
    envs = cmd.get("envs") or []
    if not envs:
        return True
    return (env or "未标注") in envs


def expand_template(text, host):
    """${HOST}/${USER}/${TODAY}/${ENV} 逐主机渲染，未定义变量原样保留。

    单次替换：主机字段本身含 ${...} 时不再二次展开，避免注入额外模板变量。
    """
    if not text or "${" not in text:
        return text
    values = {
        "HOST": str(host.get("host", "")),
        "NAME": str(host.get("name", "")),
        "USER": str(host.get("user", "")),
        "ENV": str(host.get("env", "")),
        "TODAY": datetime.now().strftime("%Y-%m-%d"),
    }
    return re.sub(r"\$\{([A-Z_]+)\}",
                  lambda m: values.get(m.group(1), m.group(0)), text)

# ---------------------------------------------------------------------------
# 事件日志：只记事件，不记输出流；单文件追加，10MB 轮转
# ---------------------------------------------------------------------------
# 日志实现统一放在 lib.common.logfile；wrapper 保留模块常量以便测试隔离路径。
_LOG = RotatingLogFile(LOG_PATH, max_bytes=LOG_MAX_BYTES)


def _sync_log():
    _LOG.path = LOG_PATH
    _LOG.max_bytes = LOG_MAX_BYTES


def _log_write(text, flush=False):
    _sync_log()
    _LOG.write(text, flush=flush)


def _log_event(text):
    # 事件日志量很小，逐条 flush：外部编辑器/搜索随时能看到最新事件
    _log_write("[%s] %s\n" % (datetime.now().strftime("%H:%M:%S"), text), flush=True)


def rotate_log_if_needed():
    """启动与每次会话结束时各查一次；公共实现负责 flush / 轮转 / 重建空文件。"""
    _sync_log()
    _LOG.rotate_if_needed()


def close_log():
    _sync_log()
    _LOG.close()
