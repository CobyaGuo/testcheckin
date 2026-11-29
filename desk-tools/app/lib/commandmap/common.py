# -*- coding: utf-8 -*-
"""CommandMap 本地命令面板：共享常量、路径与执行日志。"""
import os
import sys
import threading
import atexit
import subprocess
from datetime import datetime
from pathlib import Path

# 入口脚本在 desk-tools/，模块在 desk-tools/app/lib/commandmap/，上溯三级回到 desk-tools/
_ROOT = Path(__file__).resolve().parents[3]
ENTRY_SCRIPT = _ROOT / "CommandMap.pyw"       # 代理进程启动的入口（runner 分支在此）
RUNNER_FLAG = "--cmdpanel-runner"              # 兼容既有代理参数
CFG_DIR = _ROOT / "app" / "cfg"
CONFIG_PATH = CFG_DIR / "commandmap_commands.json"
LEGACY_CONFIG_PATH = _ROOT / "commands.json"
LOG_DIR = _ROOT / "app" / "logs"
LOG_PATH = LOG_DIR / "commandmap.log"
LOG_MAX_BYTES = 10 * 1024 * 1024
TYPES = ("shell", "cmd", "python")
PARALLEL_MODES = ("允许", "互斥")
OUTPUT_LIMIT = 1024 * 1024
HISTORY_LIMIT = 60
RECORD_UI_LIMIT = 10
TAG_ROWS_COLLAPSED = 3
TAG_ROWS_EXPANDED = 8
VIEW_FREQUENT = "\x00frequent"
VIEW_RECENT = "\x00recent"
VIEW_STATS = "\x00stats"
SEARCH_FIELDS = (("all", "全部"), ("alias", "名称"), ("note", "描述"), ("tags", "标签"),
                 ("set", "收藏集"), ("body", "命令内容"), ("type", "类型"))
NAV_KINDS = ("stats", "all", "cmd", "tag", "set", "smart", "link")

_LOG_LOCK = threading.RLock()
_LOG_FH = None


def _log_write(text, flush=False):
    """加锁追加日志。日志失败绝不影响命令执行与界面。"""
    global _LOG_FH
    with _LOG_LOCK:
        try:
            if _LOG_FH is None:
                LOG_DIR.mkdir(parents=True, exist_ok=True)
                _LOG_FH = open(LOG_PATH, "a", encoding="utf-8", newline="")
            _LOG_FH.write(text)
            if flush:
                _LOG_FH.flush()
        except Exception:
            pass


def rotate_log_if_needed():
    """启动时与每次收尾后各查一次；超限时先关句柄再轮转，下一次写入自动开新文件。"""
    global _LOG_FH
    with _LOG_LOCK:
        if _LOG_FH is not None:
            try:
                _LOG_FH.flush()
                _LOG_FH.close()
            except Exception:
                pass
            _LOG_FH = None
        try:
            if LOG_PATH.exists() and LOG_PATH.stat().st_size > LOG_MAX_BYTES:
                LOG_DIR.mkdir(parents=True, exist_ok=True)
                os.replace(LOG_PATH, LOG_PATH.parent / (LOG_PATH.name + ".old"))
                with open(LOG_PATH, "a", encoding="utf-8"):
                    pass               # 立即开空文件，便于用户/脚本看到轮转结果
        except OSError:
            pass


def close_log():
    """正常退出时落盘收尾；测试也可调用以释放句柄。"""
    global _LOG_FH
    with _LOG_LOCK:
        if _LOG_FH is not None:
            try:
                _LOG_FH.flush()
                _LOG_FH.close()
            except Exception:
                pass
            _LOG_FH = None


def open_log_file():
    """用系统默认编辑器打开日志；返回 None 表示成功，否则返回错误文本。"""
    path = str(LOG_PATH)
    try:
        if os.name == "nt":
            os.startfile(path)          # noqa: S606 - 本地文件，非外部输入
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])
        return None
    except Exception as exc:
        return str(exc)


__all__ = [n for n in dir() if not n.startswith("__") and n not in
           ("os", "sys", "threading", "atexit", "subprocess", "datetime", "Path")]
