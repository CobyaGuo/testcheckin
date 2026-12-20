# -*- coding: utf-8 -*-
"""CommandMap 本地命令面板：子进程执行代理：Job 对象、输出解码、解释器与脚本准备。"""
import base64
import json
import locale
import os
import sys
import subprocess
import tempfile
import threading
from datetime import datetime
from pathlib import Path

# 注意：本模块被入口脚本以「pythonw CommandMap.pyw --cmdpanel-runner」方式
# 作为全局 commandmap 包导入，顶层没有 ..common 可用。这里刻意不 import
# commandmap.common（其回退链会触发 lib.common 的 Qt 图标模块）；runner 的全部
# 逻辑只用标准库，去掉这条死导入后代理进程在无 PySide6 环境也能独立运行。

RUNNER_FLAG = "--cmdpanel-runner"   # 唯一定义：入口从本模块导入，避免多源握手常量

def _assign_job(child):
    """给子进程挂 KILL_ON_JOB_CLOSE 的 Job：代理无论怎么死（含崩溃）子进程都陪葬。"""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes, byref, sizeof

        class BasicLimit(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", wintypes.LARGE_INTEGER),
                ("PerJobUserTimeLimit", wintypes.LARGE_INTEGER),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class IoCounters(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

        class ExtendedLimit(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", BasicLimit),
                ("IoInfo", IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = ExtendedLimit()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        kernel32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
        if not kernel32.SetInformationJobObject(job, 9, byref(info), sizeof(info)):
            kernel32.CloseHandle(job)
            return None
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        if not kernel32.AssignProcessToJobObject(job, int(child._handle)):
            kernel32.CloseHandle(job)
            return None
        return job
    except Exception:
        return None


def _terminate_job(job):
    """显式终止 Job 内全部进程（含孙进程），而不是只杀直接子进程。"""
    if job is None:
        return
    try:
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        kernel32.TerminateJobObject(job, 1)
    except Exception:
        pass


def runner_main(payload):
    """隐藏窗口执行命令；收到中断字节或管道 EOF 都会杀掉整个进程树。"""
    import ctypes
    import subprocess

    try:
        spec = json.loads(base64.b64decode(payload).decode("utf-8"))
        env = None
        overrides = spec.get("env")
        if overrides:
            env = dict(os.environ)
            env.update(overrides)
        child = subprocess.Popen(
            spec.get("cmdline") or spec["argv"],
            cwd=spec.get("cwd") or None,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception as exc:
        sys.stderr.write("启动失败：%s\n" % exc)
        sys.stderr.flush()
        os._exit(1)

    job = _assign_job(child)

    def watch_stop():
        try:
            sys.stdin.buffer.read(1)   # 收到中断字节或管道 EOF 都继续往下走
        except Exception:
            pass
        _terminate_job(job)            # 杀掉 cmd.exe 及其孙进程（如 ping.exe）
        if child.poll() is None:       # Job 不可用时退回只杀直接子进程
            child.kill()

    threading.Thread(target=watch_stop, daemon=True).start()

    def pump(src, dst):
        try:
            while True:
                chunk = os.read(src.fileno(), 8192)
                if not chunk:
                    break
                dst.write(chunk)
                dst.flush()
        except Exception:
            pass

    out_thread = threading.Thread(target=pump, args=(child.stdout, sys.stdout.buffer), daemon=True)
    err_thread = threading.Thread(target=pump, args=(child.stderr, sys.stderr.buffer), daemon=True)
    out_thread.start()
    err_thread.start()
    code = child.wait()
    out_thread.join(1)
    err_thread.join(1)
    sys.stdout.flush()
    sys.stderr.flush()
    if job is not None:
        try:
            ctypes.WinDLL("kernel32").CloseHandle(job)
        except Exception:
            pass
    os._exit(code if 0 <= code < 256 else 1)


if __name__ == "__main__" and len(sys.argv) >= 3 and sys.argv[1] == RUNNER_FLAG:
    # 仅 direct/-m 启动路径自执行；被入口 import 时不能抢跑代理分支。
    runner_main(sys.argv[2])   # 不导入 Qt、不创建 QApplication
    sys.exit(0)
class OutputDecoder:
    """增量解码子进程输出：先试 UTF-8，失败回退系统本地编码（中文 Windows 为 GBK）。

    QProcess 按任意字节边界送达，多字节字符可能跨段；未解码的尾部暂存到
    下一块，避免一个「中」字被拆成两个替换字符。编码确定后优先复用，
    但每次仍先试 UTF-8，以兼容同一命令里混用两种编码的输出。
    """

    def __init__(self, preferred=None):
        self._pending = b""
        # preferred 允许显式指定编码（测试用它走真实 GBK/mbcs 路径，不靠
        # locale 打桩制造假通过）。显式指定时优先试它，否则沿用「先 UTF-8、
        # 再回退本地编码」的既有策略以兼容同一命令里混用编码的输出。
        self._forced = preferred.lower() if isinstance(preferred, str) else None
        self._preferred = self._forced

    @staticmethod
    def _decode_prefix(enc, raw):
        """返回 (可立即输出的前缀, 跨段尾部字节)；不是跨段截断则返回 None。

        判定完全不依赖异常 reason 文案，也不依赖 exc.start/exc.end：
        真实 mbcs 在半个字符处的 UnicodeDecodeError 是 (0,0) 且 reason 为
        "No mapping for the Unicode character exists in the target code page."，
        旧白名单必然漏判。这里只在末尾 4 字节（UTF-8 单字符上限）内寻找
        最长可严格解码的前缀；找不到就说明是非法字节序列，不当成截断缓存，
        防止坏字节跨块无限堆积。
        """
        try:
            return raw.decode(enc), b""      # 整块解码成功，无跨段尾部
        except UnicodeDecodeError:
            pass
        for cut in range(len(raw) - 1, max(-1, len(raw) - 4), -1):
            try:
                return raw[:cut].decode(enc), raw[cut:]
            except UnicodeDecodeError:
                continue
        return None

    def decode(self, data):
        raw = self._pending + data
        self._pending = b""
        candidates = []
        local = locale.getpreferredencoding(False)
        for enc in (self._forced, "utf-8", self._preferred, local,
                    "mbcs" if os.name == "nt" else None):
            if enc and enc.lower() not in [c.lower() for c in candidates]:
                candidates.append(enc)
        for enc in candidates:
            result = self._decode_prefix(enc, raw)
            if result is None:
                continue
            prefix, tail = result
            # 立即返回已解码前缀，只把拆散的多字节尾部留到下一块；
            # 即使 prefix 为空（整块就是一个字符的开头）也绝不延迟整块。
            self._pending = tail
            self._preferred = enc
            return prefix
        return raw.decode(self._preferred or "utf-8", "replace")

    def flush(self):
        """进程结束时落地最后一段残字节（真正的截断字符用替换符表示）。"""
        rest, self._pending = self._pending, b""
        if not rest:
            return ""
        return rest.decode(self._preferred or "utf-8", "replace")




def python_exe():
    """始终用带控制台的 python.exe 跑脚本，保证 stdout/stderr 管道可用。

    代理自身用 pythonw.exe 启动（GUI 子系统，无黑框），但真实脚本要能往管道
    写输出；若 sys.executable 恰为 pythonw.exe 则换回同目录的 python.exe。
    """
    exe = Path(sys.executable)
    return str(exe.with_name("python.exe") if exe.name.lower() == "pythonw.exe" else exe)


def prepare_script(cmd):
    """把命令体准备成整段脚本：shell 不落盘；cmd/python 写临时文件交给真实解释器。

    临时文件命名 %TEMP%/cmdpanel_<id>_<时间戳>.<bat|py>，UTF-8 无 BOM。
    实测 Windows cmd.exe 会把 bat 内的 UTF-8 中文字节原样透传到 stdout，
    面板 OutputDecoder 也优先按 UTF-8 解码，整条链路无乱码，因此 bat 保持
    UTF-8 而不转系统 ANSI（locale.getpreferredencoding 在 UTF-8 模式下会返回
    utf-8 而非 ANSI，更不能拿来当代码页）。
    崩溃残留不做守护清理：%TEMP% 目录自有清理机制。
    """
    typ = cmd["type"]
    if typ == "shell":
        return None
    ext = "bat" if typ == "cmd" else "py"
    safe_id = "".join(ch if (ch.isalnum() or ch in "-_") else "_" for ch in cmd["id"]) or "cmd"
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    path = os.path.join(tempfile.gettempdir(), "cmdpanel_%s_%s.%s" % (safe_id, stamp, ext))
    # 统一 CRLF：.bat 的标准行尾；同时避免 body 已含 CRLF 时被文本模式双重转换成 \r\r\n。
    text = cmd["body"].replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)
    return path

