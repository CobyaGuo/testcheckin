# -*- coding: utf-8 -*-
"""公共日志轮转：单文件追加，超限后转存 .old，下一次写入自动新建空文件。

日志失败绝不影响命令执行与界面；这里只负责文件与句柄，不负责日志内容格式。
"""
import os
import threading
from pathlib import Path

try:
    from .targets import open_target
except ImportError:                       # 顶层 common 导入路径
    from common.targets import open_target

DEFAULT_LOG_MAX_BYTES = 10 * 1024 * 1024


class RotatingLogFile:
    """加锁追加 + 10MB 轮转；path / max_bytes 可在运行时同步模块常量。"""

    def __init__(self, path, *, max_bytes=DEFAULT_LOG_MAX_BYTES, newline=None):
        self.path = Path(path)
        self.max_bytes = int(max_bytes)
        self.newline = newline
        self._lock = threading.RLock()
        self._handle = None
        self._identity = None          # 打开句柄时记录的 path 身份

    @staticmethod
    def _file_identity(path):
        """文件身份：优先 (st_dev, st_ino)；ino 不可用（网络盘/FAT）时用 size/mtime 兜底。"""
        try:
            st = os.stat(path)
            if st.st_ino:              # Windows 上 NTFS 也返回有效的文件索引
                return ("ino", st.st_dev, st.st_ino)
            return ("meta", st.st_size, st.st_mtime_ns)
        except OSError:
            return None

    def _ensure_handle(self, *, create=True):
        """调用方须持有 _lock。句柄与 path 身份不一致时关旧句柄、重开新文件。

        create=False 供 rotate_if_needed 使用：文件不存在时不擅自新建空文件。
        """
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        ident = self._file_identity(self.path)
        if self._handle is not None and ident is not None and ident == self._identity:
            return self._handle
        if self._handle is not None:
            try:
                self._handle.flush()
                self._handle.close()
            except Exception:
                pass
            self._handle = None
            self._identity = None
        if ident is None and not create:
            return None
        try:
            self._handle = open(self.path, "a", encoding="utf-8", newline=self.newline)
            self._identity = self._file_identity(self.path)
        except Exception:
            self._handle = None
            self._identity = None
        return self._handle

    def write(self, text, *, flush=False):
        with self._lock:
            try:
                fh = self._ensure_handle()
                if fh is not None:
                    fh.write(text)
                    if flush:
                        fh.flush()
                    # 写入会改变 size/mtime；同步身份，避免兜底模式下误判为「文件被替换」。
                    self._identity = self._file_identity(self.path)
            except Exception:
                pass

    def rotate_if_needed(self):
        with self._lock:
            try:
                # 先校验身份：若别的进程已轮转，应轮转/检查的是新文件，而不是旧 .old 句柄。
                fh = self._ensure_handle(create=False)
                if fh is not None:
                    fh.flush()
                    fh.close()
                    self._handle = None
                    self._identity = None
                if self.path.exists() and self.path.stat().st_size > self.max_bytes:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(self.path, self.path.parent / (self.path.name + ".old"))
                    with open(self.path, "a", encoding="utf-8", newline=self.newline):
                        pass                   # 立即建空文件，便于用户/脚本看到轮转结果
                    self._identity = self._file_identity(self.path)
            except OSError:
                pass

    def close(self):
        with self._lock:
            if self._handle is not None:
                try:
                    self._handle.flush()
                    self._handle.close()
                except Exception:
                    pass
                self._handle = None
                self._identity = None


def open_log_file(path):
    """用系统默认方式打开日志；委托公共 open_target，返回值语义与其一致。"""
    return open_target(path)
