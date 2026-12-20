# -*- coding: utf-8 -*-
"""filemap 日志：复用公共 RotatingLogFile，超过阈值转存 .old。

日志失败绝不影响业务；本模块只负责「记录了什么」，轮转/句柄由公共底座负责。
"""
import datetime
import threading

try:
    from ..common.logfile import RotatingLogFile
except ImportError:
    from common.logfile import RotatingLogFile

from . import config

_logger = None
_lock = threading.Lock()

LEVELS = ("INFO", "WARN", "ERROR")


class Logger:
    def __init__(self, path):
        self._file = RotatingLogFile(path, newline="\n")

    def log(self, level, message):
        stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self._file.write("[%s] %s %s\n" % (stamp, level, str(message)), flush=True)
        if level == "ERROR":
            self._file.rotate_if_needed()

    def info(self, message):
        self.log("INFO", message)

    def warn(self, message):
        self.log("WARN", message)

    def error(self, message):
        self.log("ERROR", message)


def get_logger():
    global _logger
    if _logger is None:
        with _lock:
            if _logger is None:
                try:
                    _logger = Logger(config.LOG_PATH)
                except Exception:
                    _logger = _NullLogger()
    return _logger


class _NullLogger:
    def log(self, *a): pass
    def info(self, *a): pass
    def warn(self, *a): pass
    def error(self, *a): pass


def log_action(action, **fields):
    """记录关键操作：action 名 + 键值字段。"""
    parts = ["%s=%s" % (k, v) for k, v in fields.items()]
    get_logger().info("%s %s" % (action, " ".join(parts)))
