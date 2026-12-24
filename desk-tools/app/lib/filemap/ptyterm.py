# -*- coding: utf-8 -*-
"""FileMap 底部 Console 的本地交互终端（方案 C）。

设计要点：
- 架构：Windows 用 ctypes 直调 ConPTY（无第三方依赖，兼容 py3.14），
  macOS/Linux 用标准库 pty；前端 xterm.js 5.3 解析 VT/ANSI。
- 单会话、按 Tab 懒启动：只有明确进入 Console Tab 才创建本对象并 spawn shell；
  关闭会话时 exit\\r + 进程树终止 + 句柄释放，内存归零。
- shell 选择：Windows 默认 Git Bash（支持常规安装与 PortableGit），可切 cmd.exe /
  pwsh -> powershell.exe；Git Bash 缺失时降级 cmd.exe。
  Git Bash 通过 MSYS2_PS1 注入单行提示符，避免默认 PS1 末尾换行把光标推到下一行。
  其他系统 $SHELL -> zsh -> bash -> sh。PowerShell 统一 -NoLogo -NoProfile 并切 UTF-8。
- 流式输出：原始字节读到即推（不再 80ms 节流，避免最后一段 prompt/光标位置滞留），
  emit_fn 在宿主侧入非阻塞队列，由前端按帧拉取合并写入 xterm（xterm 自带 UTF-8 解码，
  多字节中文跨块不乱码）；**每个 chunk 立即写完整流日志**。
- 日志：独立 filemap_cmd.log，只给人读、工具不读取；会话头 -> ANSI 清洗后的完整输出流
  -> 会话尾；复用 RotatingLogFile 加锁追加 + 10MB 轮转，按累计字节检查轮转，
  避免每个 chunk 都 close/open 句柄拖慢读线程。
"""
import base64
import codecs
import os
import re
import shutil
import signal
import struct
import subprocess
import threading
import time
import uuid

try:
    from ..common.logfile import RotatingLogFile
except ImportError:
    from common.logfile import RotatingLogFile

from . import config

FLUSH_INTERVAL = 0.0            # 读到即推：杜绝尾部输出滞留在缓冲区导致光标停在错误位置
FLUSH_BYTES = 16384
EXIT_WAIT = 0.45
READ_SIZE = 16384
LOG_ROTATE_CHECK_BYTES = 65536  # 日志累计写入到该阈值才检查轮转，避免每 chunk 开关文件

# Git Bash 默认 PS1 末尾自带 \n，提示符占一行、光标落在下一行。
# /etc/bash.bashrc 支持 MSYS2_PS1 覆盖：保留原有配色，仅去掉换行，光标直接跟在 "$ " 后。
_GIT_BASH_PS1 = (r"\[\e]0;\w\a\]\[\e[32m\]\u@\h \[\e[35m\]$MSYSTEM"
                 r"\[\e[0m\] \[\e[33m\]\w\[\e[0m\] \$ ")

# ANSI / VT 清洗：CSI / OSC / 单字符 ESC
_CSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_ESC1_RE = re.compile(r"\x1b[@-Z\\-_]")
_INCOMPLETE_ESC_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*|\][^\x07\x1b]*)?$")
_LOG_NEWLINE_RE = re.compile(r"\r\n|\r")


class _AnsiCleaner:
    """增量清洗 ANSI/VT 序列，跨 chunk 的 ESC 序列留到下一块，不写半截控制码。"""

    def __init__(self):
        self._tail = ""
        self._blank_run = 0
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")

    def feed(self, data, final=False):
        if not data and not final:
            return ""
        text = self._decoder.decode(data or b"", final=final) + self._tail
        self._tail = ""
        if text:
            m = _INCOMPLETE_ESC_RE.search(text)
            if m:
                self._tail = m.group(0)
                text = text[:m.start()]
        text = _CSI_RE.sub("", text)
        text = _OSC_RE.sub("", text)
        text = _ESC1_RE.sub("", text)
        text = _LOG_NEWLINE_RE.sub("\n", text)
        # ConPTY 初始化清屏会产生几十行纯空行，折叠连续空行（跨 chunk 状态）
        out = []
        run = self._blank_run
        for ch in text:
            if ch == "\n":
                run += 1
                if run <= 2:
                    out.append(ch)
            else:
                run = 0
                out.append(ch)
        self._blank_run = run
        return "".join(out)


def _which(name):
    return shutil.which(name)


def _find_git_bash():
    """定位 Git for Windows 的 bash.exe（含 PortableGit），优先 bin/bash.exe 启动器。"""
    candidates = []

    def _add(path):
        if path and os.path.isfile(path) and os.access(path, os.X_OK):
            candidates.append(os.path.normpath(path))

    # 1) 常规安装目录与注册表 InstallPath
    bases = [os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        bases.append(os.path.join(local, "Programs"))
    drive = os.environ.get("SystemDrive")
    if drive:
        bases.append(drive + os.sep)
    for base in bases:
        if base:
            _add(os.path.join(base, "Git", "bin", "bash.exe"))
    try:
        import winreg
        for root, sub in ((winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\GitForWindows"),
                          (winreg.HKEY_CURRENT_USER, r"SOFTWARE\GitForWindows")):
            with winreg.OpenKey(root, sub) as key:
                install = winreg.QueryValueEx(key, "InstallPath")[0]
                _add(os.path.join(install, "bin", "bash.exe"))
    except Exception:
        pass

    # 2) PortableGit（用户级与 WorkBuddy 内置，按版本号倒序取最新）
    import glob
    home = os.path.expanduser("~")
    patterns = [
        os.path.join(home, ".workbuddy", "binaries", "PortableGit", "versions", "*", "bin", "bash.exe"),
        os.path.join(os.environ.get("ProgramFiles") or r"C:\Program Files",
                     "WorkBuddy", "versions", "*", "resources", "vendor", "PortableGit", "bin", "bash.exe"),
    ]
    for pat in patterns:
        for path in sorted(glob.glob(pat), reverse=True):
            _add(path)

    # 3) 从 PATH 中的 git.exe 反推 PortableGit 根目录
    git = _which("git.exe")
    if git:
        d = os.path.dirname(os.path.abspath(git))
        for _ in range(4):
            _add(os.path.join(d, "bin", "bash.exe"))
            _add(os.path.join(d, "usr", "bin", "bash.exe"))
            parent = os.path.dirname(d)
            if parent == d:
                break
            d = parent

    # 4) PATH 中含 git 的 bash.exe（如 PortableGit\usr\bin）
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        entry = entry.strip().strip('"')
        if not entry or "git" not in entry.lower():
            continue
        _add(os.path.join(entry, "bash.exe"))
        low = entry.lower().rstrip("\\/")
        if low.endswith("usr\\bin") or low.endswith("usr/bin"):
            _add(os.path.join(os.path.dirname(os.path.dirname(entry)), "bin", "bash.exe"))
        elif low.endswith("\\bin") or low.endswith("/bin"):
            _add(os.path.join(os.path.dirname(entry), "bin", "bash.exe"))

    # bin/bash.exe 是 Git Bash 官方启动器（会初始化 MSYS 环境），优先于 usr/bin/bash.exe
    for path in candidates:
        if path.lower().split(os.sep)[-2:] == ["bin", "bash.exe"]:
            return path
    return candidates[0] if candidates else None


def available_shells():
    """返回当前平台可切换的交互终端 shell 可用性（供前端下拉框禁用不可用项）。"""
    if os.name != "nt":
        return {}
    return {
        "gitbash": bool(_find_git_bash()),
        "cmd": bool(_which("cmd.exe") or os.environ.get("COMSPEC")),
        "powershell": bool(_which("pwsh.exe") or _which("powershell.exe")),
    }


def resolve_shell(preference=None):
    """按平台与偏好解析 shell，返回 (argv, label)。"""
    pref = str(preference or "gitbash").strip().lower()
    if os.name == "nt":
        if pref in ("gitbash", "git-bash", "bash", "auto", ""):
            found = _find_git_bash()
            if found:
                # 外层 login shell 完成 profile 后导出 MSYS2_PS1（/etc/bash.bashrc 原生支持），
                # 再 exec 交互式 bash：提示符保持原配色但去掉末尾换行，光标与提示符同行
                init = "export MSYS2_PS1='" + _GIT_BASH_PS1 + "'; exec bash -i"
                return [found, "--login", "-i", "-c", init], "Git Bash"
        elif pref == "powershell":
            for exe in ("pwsh.exe", "powershell.exe"):
                found = _which(exe)
                if found:
                    init = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
                            "$OutputEncoding=[Text.Encoding]::UTF8")
                    return [found, "-NoLogo", "-NoProfile", "-NoExit", "-Command", init], exe
        # cmd 或 Git Bash 未安装时的降级
        found = _which("cmd.exe") or os.environ.get("COMSPEC") or "cmd.exe"
        return [found, "/K", "chcp 65001>NUL"], "cmd.exe"
    # macOS / Linux：系统默认 shell
    env_shell = os.environ.get("SHELL") or ""
    candidates = [env_shell, "/bin/zsh", "/bin/bash", "/bin/sh"]
    for exe in candidates:
        if exe and os.path.isfile(exe) and os.access(exe, os.X_OK):
            return [exe, "-i"], os.path.basename(exe)
    return ["/bin/sh", "-i"], "sh"


# ---------------- Windows ConPTY（ctypes，零第三方依赖） ----------------

def _win32_api():
    import ctypes
    from ctypes import wintypes

    class COORD(ctypes.Structure):
        _fields_ = [("X", ctypes.c_short), ("Y", ctypes.c_short)]

    class SECURITY_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("nLength", wintypes.DWORD),
                    ("lpSecurityDescriptor", ctypes.c_void_p),
                    ("bInheritHandle", wintypes.BOOL)]

    class STARTUPINFOW(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR),
            ("lpDesktop", wintypes.LPWSTR), ("lpTitle", wintypes.LPWSTR),
            ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
            ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD),
            ("dwXCountChars", wintypes.DWORD), ("dwYCountChars", wintypes.DWORD),
            ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
            ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
            ("lpReserved2", ctypes.c_void_p),
            ("hStdInput", wintypes.HANDLE), ("hStdOutput", wintypes.HANDLE),
            ("hStdError", wintypes.HANDLE),
        ]

    class STARTUPINFOEXW(ctypes.Structure):
        _fields_ = [("StartupInfo", STARTUPINFOW), ("lpAttributeList", ctypes.c_void_p)]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
                    ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreatePseudoConsole.argtypes = [COORD, wintypes.HANDLE, wintypes.HANDLE,
                                        wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    k32.CreatePseudoConsole.restype = ctypes.c_long          # HRESULT
    k32.ResizePseudoConsole.argtypes = [wintypes.HANDLE, COORD]
    k32.ResizePseudoConsole.restype = ctypes.c_long          # HRESULT
    k32.ClosePseudoConsole.argtypes = [wintypes.HANDLE]
    k32.ClosePseudoConsole.restype = None
    k32.CreatePipe.argtypes = [ctypes.POINTER(wintypes.HANDLE), ctypes.POINTER(wintypes.HANDLE),
                               ctypes.POINTER(SECURITY_ATTRIBUTES), wintypes.DWORD]
    k32.CreatePipe.restype = wintypes.BOOL
    k32.InitializeProcThreadAttributeList.argtypes = [ctypes.c_void_p, wintypes.DWORD,
                                                      wintypes.DWORD, ctypes.POINTER(ctypes.c_size_t)]
    k32.InitializeProcThreadAttributeList.restype = wintypes.BOOL
    k32.UpdateProcThreadAttribute.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.c_size_t,
                                              ctypes.c_void_p, ctypes.c_size_t,
                                              ctypes.c_void_p, ctypes.POINTER(ctypes.c_size_t)]
    k32.UpdateProcThreadAttribute.restype = wintypes.BOOL
    k32.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
    k32.DeleteProcThreadAttributeList.restype = None
    k32.CreateProcessW.argtypes = [
        wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p,
        wintypes.BOOL, wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR,
        ctypes.POINTER(STARTUPINFOW), ctypes.POINTER(PROCESS_INFORMATION),
    ]
    k32.CreateProcessW.restype = wintypes.BOOL
    k32.ReadFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                             ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    k32.ReadFile.restype = wintypes.BOOL
    k32.WriteFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                              ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    k32.WriteFile.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k32.TerminateProcess.restype = wintypes.BOOL
    k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k32.GetExitCodeProcess.restype = wintypes.BOOL
    k32.PeekNamedPipe.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                                  ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
                                  ctypes.POINTER(wintypes.DWORD)]
    k32.PeekNamedPipe.restype = wintypes.BOOL
    k32.GetStdHandle.argtypes = [wintypes.DWORD]
    k32.GetStdHandle.restype = wintypes.HANDLE
    k32.SetStdHandle.argtypes = [wintypes.DWORD, wintypes.HANDLE]
    k32.SetStdHandle.restype = wintypes.BOOL
    return ctypes, wintypes, k32, COORD, STARTUPINFOW, STARTUPINFOEXW, PROCESS_INFORMATION


class _WinPty:
    """ConPTY 句柄集合；异常时逐一释放，避免句柄/进程泄漏。"""

    PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE = 0x00020016
    EXTENDED_STARTUPINFO_PRESENT = 0x00080000

    def __init__(self, argv, cwd, cols, rows):
        (ctypes, wintypes, k32, COORD, STARTUPINFOW,
         STARTUPINFOEXW, PROCESS_INFORMATION) = _win32_api()
        self.ctypes = ctypes
        self.wintypes = wintypes
        self.k32 = k32
        self.COORD = COORD
        self.h_pc = None
        self.h_in_r = self.h_in_w = self.h_out_r = self.h_out_w = None
        self.h_proc = None
        self.pid = 0
        self._attr = None

        def _pipe():
            r, w = wintypes.HANDLE(), wintypes.HANDLE()
            if not k32.CreatePipe(ctypes.byref(r), ctypes.byref(w), None, 0):
                raise OSError("CreatePipe 失败: %d" % ctypes.get_last_error())
            return r, w

        try:
            self.h_in_r, self.h_in_w = _pipe()
            self.h_out_r, self.h_out_w = _pipe()
            self.h_pc = wintypes.HANDLE()
            hr = k32.CreatePseudoConsole(COORD(cols, rows), self.h_in_r,
                                         self.h_out_w, 0, ctypes.byref(self.h_pc))
            if hr != 0 or not self.h_pc:
                raise OSError("CreatePseudoConsole 失败: HRESULT 0x%08x" % (hr & 0xffffffff))
            size = ctypes.c_size_t(0)
            if k32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size)):
                raise OSError("InitializeProcThreadAttributeList 探测失败")
            self._attr = ctypes.create_string_buffer(size.value)
            if not k32.InitializeProcThreadAttributeList(self._attr, 1, 0, ctypes.byref(size)):
                raise OSError("InitializeProcThreadAttributeList 失败: %d" % ctypes.get_last_error())
            # 官方约定：lpValue 直接传 HPCON 指针值（不是 &HPCON），cbSize=sizeof(HPCON)
            hpc_ptr = ctypes.c_void_p(self.h_pc.value)
            if not k32.UpdateProcThreadAttribute(
                    self._attr, 0, self.PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE,
                    hpc_ptr, ctypes.sizeof(hpc_ptr), None, None):
                raise OSError("UpdateProcThreadAttribute 失败: %d" % ctypes.get_last_error())

            si = STARTUPINFOEXW()
            si.StartupInfo.cb = ctypes.sizeof(STARTUPINFOEXW)
            si.lpAttributeList = ctypes.addressof(self._attr)
            pi = PROCESS_INFORMATION()
            cmdline = ctypes.create_unicode_buffer(" ".join(
                '"%s"' % a if " " in a else a for a in argv))
            # CreateProcess 默认把父进程 stdio 复制给子进程，若本进程从终端/IDE 启动，
            # 会盖掉 ConPTY 附加的控制台句柄；创建期间临时清空再恢复。
            std_ids = (-10, -11, -12)   # STD_INPUT / OUTPUT / ERROR_HANDLE
            saved = [k32.GetStdHandle(sid) for sid in std_ids]
            for sid in std_ids:
                k32.SetStdHandle(sid, None)
            try:
                ok = k32.CreateProcessW(
                    None, cmdline, None, None, False,
                    self.EXTENDED_STARTUPINFO_PRESENT, None, cwd,
                    ctypes.byref(si.StartupInfo), ctypes.byref(pi))
                err = ctypes.get_last_error()
            finally:
                for sid, old in zip(std_ids, saved):
                    k32.SetStdHandle(sid, old)
            if not ok:
                raise OSError("CreateProcessW 失败: %d" % err)
            self.h_proc, self.pid = pi.hProcess, pi.dwProcessId
            k32.CloseHandle(pi.hThread)
            # 官方约定：CreateProcess 完成后释放传入 CreatePseudoConsole 的两个句柄
            # 与属性列表，降低引用计数，ConPTY 仍持有自己的副本。
            k32.CloseHandle(self.h_in_r); self.h_in_r = None
            k32.CloseHandle(self.h_out_w); self.h_out_w = None
            k32.DeleteProcThreadAttributeList(self._attr); self._attr = None
        except Exception:
            self.close()
            raise

    def read(self, size=READ_SIZE):
        """非阻塞读取：ConPTY 管道必须同步，用 PeekNamedPipe 避免读线程卡死在 ReadFile。"""
        if not self.h_out_r:
            return b""
        avail = self.wintypes.DWORD(0)
        if not self.k32.PeekNamedPipe(self.h_out_r, None, 0, None,
                                      self.ctypes.byref(avail), None):
            return b""          # 管道已断
        if not avail.value:
            time.sleep(0.005)
            return None         # 暂未就绪，非 EOF
        buf = self.ctypes.create_string_buffer(min(size, max(1, avail.value)))
        got = self.wintypes.DWORD(0)
        if not self.k32.ReadFile(self.h_out_r, buf, len(buf), self.ctypes.byref(got), None):
            return b""
        return buf.raw[:got.value]

    def write(self, data):
        if not data or not self.h_in_w:
            return False
        buf = self.ctypes.create_string_buffer(data)
        got = self.wintypes.DWORD(0)
        return bool(self.k32.WriteFile(self.h_in_w, buf, len(data),
                                       self.ctypes.byref(got), None))

    def resize(self, cols, rows):
        if not self.h_pc:
            return False
        return self.k32.ResizePseudoConsole(self.h_pc, self.COORD(cols, rows)) == 0

    def poll(self):
        """返回 None 表示仍在运行，否则为退出码（与 subprocess.Popen.poll 一致）。"""
        if not self.h_proc:
            return -1
        code = self.wintypes.DWORD(0)
        if self.k32.GetExitCodeProcess(self.h_proc, self.ctypes.byref(code)):
            return None if code.value == 0x103 else code.value  # STILL_ACTIVE
        return -1

    def close(self):
        # 先关闭 ConPTY，再释放它持有的 pipe 句柄，最后释放属性列表
        for attr, fn in (("h_pc", "ClosePseudoConsole"),
                         ("h_in_r", "CloseHandle"), ("h_in_w", "CloseHandle"),
                         ("h_out_r", "CloseHandle"), ("h_out_w", "CloseHandle"),
                         ("h_proc", "CloseHandle"),
                         ("_attr", "DeleteProcThreadAttributeList")):
            h = getattr(self, attr, None)
            if h:
                try:
                    getattr(self.k32, fn)(h)
                except Exception:
                    pass
                setattr(self, attr, None)


class _PosixPty:
    """标准库 pty 后端。"""

    def __init__(self, argv, cwd, cols, rows):
        import fcntl
        import termios
        self.fcntl = fcntl
        self.termios = termios
        self.master, slave = os.openpty()
        try:
            self._resize_raw(slave, cols, rows)
            env = dict(os.environ)
            env.setdefault("TERM", "xterm-256color")
            self.proc = subprocess.Popen(
                argv, stdin=slave, stdout=slave, stderr=slave,
                cwd=cwd, env=env, start_new_session=True,
            )
            self.pid = self.proc.pid
        finally:
            os.close(slave)
        self.resize(cols, rows)

    def _resize_raw(self, fd, cols, rows):
        self.fcntl.ioctl(fd, self.termios.TIOCSWINSZ,
                         struct.pack("HHHH", max(1, rows), max(1, cols), 0, 0))

    def read(self, size=READ_SIZE):
        try:
            return os.read(self.master, size)
        except OSError:
            return b""

    def write(self, data):
        if not data:
            return False
        try:
            os.write(self.master, data if isinstance(data, bytes) else data.encode("utf-8"))
            return True
        except OSError:
            return False

    def resize(self, cols, rows):
        try:
            self._resize_raw(self.master, cols, rows)
            return True
        except OSError:
            return False

    def poll(self):
        return self.proc.poll()

    def close(self):
        try:
            os.close(self.master)
        except OSError:
            pass
        self.master = -1


class PtySession:
    """单个本地交互终端会话，通过 emit_fn(name, args) 推前端信号。

    信号：termState(sid, state, shell, cwd, pid)、termData(sid, b64)、termClosed(sid, reason)
    """

    def __init__(self, emit_fn, log_path=None, shell_preference=None):
        self.emit_fn = emit_fn
        self.shell_preference = shell_preference or "gitbash"
        self.log_path = str(log_path or (config.LOG_DIR / "filemap_cmd.log"))
        self.log_file = RotatingLogFile(self.log_path, newline="\n")
        self.sid = ""
        self.state = "idle"
        self.shell = ""
        self.cwd = ""
        self.pid = 0
        self._pty = None
        self._cleaner = None
        self._lock = threading.Lock()
        # 串行化 start/close/send/resize：pywebview 每个 js_api 调用独立线程，
        # 快速切换 Shell 时若并发改 _pty/_state/_closing，会出现旧会话杀掉新句柄、
        # 或新会话还没起来就被 _teardown 误判，表现为「切换卡住、要切走再切回」。
        self._op_lock = threading.RLock()
        self._pending = bytearray()
        self._last_emit = time.monotonic()
        self._log_bytes = 0
        self._stop = threading.Event()
        self._reader = None
        self._waiter = None
        self._closing = False
        # 后台读/等待线程必须绑定到启动时的会话身份：旧线程迟到收尾绝不能
        # 设置新会话的 stop 或拆掉新会话（切换 Shell 时偶发「终端未启动」根因）。

    def _emit(self, name, *args):
        try:
            return self.emit_fn(name, args)
        except Exception:
            return False

    def _log(self, text):
        if not text:
            return
        try:
            self.log_file.write(text, flush=True)
            # 完整流可能很大：按累计字节周期检查轮转（RotatingLogFile.rotate_if_needed
            # 每次都会 close 句柄，不能每 chunk 调，否则密集输出时读线程被文件开关拖卡）。
            self._log_bytes += len(text)
            check_at = min(LOG_ROTATE_CHECK_BYTES,
                           max(256, int(self.log_file.max_bytes) // 4))
            if self._log_bytes >= check_at:
                self._log_bytes = 0
                self.log_file.rotate_if_needed()
        except Exception:
            pass

    def start(self, cwd=None, cols=120, rows=30, shell=None):
        """启动会话；已有会话先关闭。返回结构化结果。"""
        with self._op_lock:
            if self.state == "running" and self._pty is not None:
                self.close("restart")
            cwd = os.path.abspath(os.path.expanduser(cwd or os.path.expanduser("~")))
            if not os.path.isdir(cwd):
                return {"ok": False, "error": "目录不存在：" + cwd}
            try:
                argv, label = resolve_shell(shell or self.shell_preference)
            except Exception as exc:
                return {"ok": False, "error": str(exc)}
            self.sid = uuid.uuid4().hex
            my_sid = self.sid
            stop = threading.Event()
            self._stop = stop
            self.cwd = cwd
            self.shell = label
            self._closing = False
            cleaner = _AnsiCleaner()
            self._cleaner = cleaner
            with self._lock:
                self._pending = bytearray()
            self._last_emit = time.monotonic()
            self._log_bytes = 0
            try:
                pty_impl = _WinPty if os.name == "nt" else _PosixPty
                self._pty = pty_impl(argv, cwd, cols, rows)
            except Exception as exc:
                self._pty = None
                self.state = "idle"
                return {"ok": False, "error": str(exc)}
            pty = self._pty
            self.pid = pty.pid
            self.state = "running"
            self._log("==== session start · %s · shell=%s · cwd=%s · pid=%s "
                      "(stdout/stderr merged, ANSI stripped for readability) ====\n"
                      % (time.strftime("%Y-%m-%d %H:%M:%S"), label, cwd, self.pid))
            self._emit("termState", my_sid, "running", label, cwd, self.pid)
            self._reader = threading.Thread(target=self._read_loop,
                                            args=(stop, my_sid, pty, cleaner), daemon=True)
            self._reader.start()
            self._waiter = threading.Thread(target=self._wait_loop,
                                            args=(stop, my_sid, pty), daemon=True)
            self._waiter.start()
            return {"ok": True, "sid": my_sid, "shell": label,
                    "cwd": cwd, "pid": self.pid}

    def send(self, data):
        """前端 xterm.onData 的输入（UTF-8 字符串）写入 pty。"""
        with self._op_lock:
            if self.state != "running" or self._pty is None:
                return {"ok": False, "error": "终端未运行"}
            raw = data if isinstance(data, bytes) else str(data or "").encode("utf-8")
            try:
                ok = self._pty.write(raw)
            except Exception:
                ok = False
            return {"ok": ok}

    def resize(self, cols, rows):
        with self._op_lock:
            if self.state != "running" or self._pty is None:
                return {"ok": False}
            try:
                return {"ok": bool(self._pty.resize(max(1, int(cols)), max(1, int(rows))))}
            except Exception:
                return {"ok": False}

    def interrupt(self):
        """Ctrl+C：中断当前命令，不退出 shell。"""
        return self.send(b"\x03")

    def _flush_pending(self, force=False, sid=None):
        with self._lock:
            if not self._pending:
                return
            now = time.monotonic()
            if not force and len(self._pending) < FLUSH_BYTES and now - self._last_emit < FLUSH_INTERVAL:
                return
            chunk = bytes(self._pending)
            self._pending.clear()
            self._last_emit = now
        self._emit("termData", sid or self.sid, base64.b64encode(chunk).decode("ascii"))

    def _read_loop(self, stop, my_sid, pty, cleaner):
        try:
            while not stop.is_set() and self.sid == my_sid and self._pty is pty:
                chunk = pty.read(READ_SIZE)
                if chunk is None:
                    continue
                if not chunk:
                    break
                self._log(cleaner.feed(chunk))
                if self.sid != my_sid or self._pty is not pty:
                    break
                with self._lock:
                    self._pending.extend(chunk)
                self._flush_pending(sid=my_sid)
            if self.sid == my_sid and self._pty is pty:
                self._flush_pending(force=True, sid=my_sid)
                tail = cleaner.feed(b"", final=True)
                if tail:
                    self._log(tail)
        except Exception as exc:
            self._log("[pty reader error: %s]\n" % exc)
        finally:
            # 只结束本会话自己的 stop：旧读线程迟到收尾不得影响新会话
            stop.set()

    def _wait_loop(self, stop, my_sid, pty):
        try:
            if pty is None:
                return
            while (pty.poll() is None and not stop.is_set()
                   and self.sid == my_sid and self._pty is pty):
                time.sleep(0.1)
        finally:
            # 只拆启动时的那个会话：新 start 已重置 _closing，若不限定 sid/pty，
            # 旧等待线程的迟到收尾会把刚切过去的 cmd/PowerShell 会话直接杀掉。
            if (not self._closing and self.sid == my_sid and self._pty is pty):
                self._teardown("exited", sid=my_sid, pty=pty)

    def _kill_tree(self):
        pid, proc = self.pid, self._pty
        if not pid and proc is None:
            return
        from .cmdjob import kill_process_tree
        win_proc = getattr(proc, "proc", None) if isinstance(proc, _PosixPty) else None
        try:
            kill_process_tree(pid, win_proc)
        except Exception:
            pass
        if isinstance(proc, _PosixPty) and proc.proc.poll() is None:
            try:
                os.killpg(os.getpgid(proc.proc.pid), signal.SIGTERM)
                time.sleep(0.2)
                if proc.proc.poll() is None:
                    os.killpg(os.getpgid(proc.proc.pid), signal.SIGKILL)
            except Exception:
                pass

    def _teardown(self, reason, sid=None, pty=None):
        with self._op_lock:
            if self._closing:
                return
            # 后台线程迟到触发的收尾必须核对会话身份，避免误杀新会话
            if sid is not None and sid != self.sid:
                return
            if pty is not None and pty is not self._pty:
                return
            self._closing = True
            self.state = "exited"
            self._stop.set()
            pty = self._pty
            self._pty = None
            if pty is not None:
                try:
                    pty.write(b"exit\r")
                except Exception:
                    pass
                deadline = time.monotonic() + EXIT_WAIT
                while pty.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.05)
                if pty.poll() is None:
                    self._kill_tree()
                pty.close()
            self._log("==== session end · %s · %s ====\n"
                      % (time.strftime("%Y-%m-%d %H:%M:%S"), reason))
            try:
                self.log_file.rotate_if_needed()   # 会话收尾补一次轮转，避免尾部日志漏检
            except Exception:
                pass
            self._emit("termClosed", self.sid, reason)

    def close(self, reason="closed"):
        """关闭终端并释放进程/句柄/缓冲内存；窗口关闭与「关闭终端」按钮共用。"""
        with self._op_lock:
            if self.state == "idle":
                return {"ok": True}
            self._teardown(reason)
            self.pid = 0
            return {"ok": True}

    def state_info(self):
        with self._op_lock:
            return {"ok": True, "sid": self.sid, "state": self.state,
                    "shell": self.shell, "cwd": self.cwd, "pid": self.pid}
