# -*- coding: utf-8 -*-
"""filemap 的 pywebview 桥：前端 JS 调用 js_api 方法，后端用 Signal 推结果。

约定：所有返回给前端的数据都是 JSON 字符串；耗时操作放到后台线程，
通过信号把进度/结果推回，前端不阻塞。

宿主为 pywebview（强制 WebView2）：
- 前端调用 window.pywebview.api.<method>(...)，返回 Promise；
- 后端推送走 window.evaluate_js 调前端全局回调；
- 为兼容既有调用点，保留 @Slot 装饰器（no-op）与 Signal.emit/.connect 语义：
  connect 供本地测试订阅，emit 同时触发本地订阅 + 注入的前端回调。
"""
import base64
import collections
import ctypes
import json
import os
import shlex
import struct
import subprocess
import threading
import traceback
import uuid
import zlib

from . import config, core, store, log, undo, shellnew, nativedrag, cmdjob, ptyterm


class Slot:
    """no-op 装饰器：保留 @Slot(...) 写法，pywebview 直接暴露公开方法。"""
    def __init__(self, *args, **kwargs):
        pass

    def __call__(self, func):
        return func


class Signal:
    """轻量信号：兼容 .connect(cb) 本地订阅与 .emit(*args) 推送。

    - .connect(cb)：本地回调列表（测试与窗口层可用）；
    - .emit(*args)：先跑本地回调，再交给 Api._emit_to_front(name, args)
      由宿主注入到前端（未注入时静默，便于离线测试）。
    """
    _name = None
    _owner = None

    def __set_name__(self, owner, name):
        self._name = name

    def __get__(self, obj, objtype=None):
        if obj is None:
            return self
        # 每个实例独立维护回调列表
        key = "_sig_" + (self._name or "anon")
        if not hasattr(obj, key):
            setattr(obj, key, _BoundSignal(obj, self._name))
        return getattr(obj, key)


class _BoundSignal:
    def __init__(self, owner, name):
        self._owner = owner
        self._name = name
        self._callbacks = []

    def connect(self, cb):
        if cb not in self._callbacks:
            self._callbacks.append(cb)
        return cb

    def disconnect(self, cb=None):
        if cb is None:
            self._callbacks = []
        elif cb in self._callbacks:
            self._callbacks.remove(cb)

    def emit(self, *args):
        for cb in list(self._callbacks):
            try:
                cb(*args)
            except Exception:
                pass
        try:
            return self._owner._emit_to_front(self._name, args)
        except Exception:
            return False


def _j(obj):
    return json.dumps(obj, ensure_ascii=False)


def _exe_from_command(cmd):
    """从注册表 shell\\open\\command 值里提取可执行文件绝对路径。

    形如 `"C:\\Program Files\\X\\app.exe" "%1"` / `C:\\x\\app.exe %1`；
    只接受存在的 .exe，避免把参数当程序。
    """
    if not cmd or not isinstance(cmd, str):
        return ""
    try:
        parts = shlex.split(cmd, posix=False)
    except ValueError:
        parts = cmd.split()
    for part in parts:
        p = part.strip().strip('"')
        if not p or "%" in p:
            continue
        if not os.path.isabs(p):
            continue
        if os.path.splitext(p)[1].lower() != ".exe":
            continue
        return p if os.path.isfile(p) else ""
    return ""


def _decode_cmd_bytes(data):
    """命令输出字节解码（中文不乱麻）。

    关键：不能先按 utf-8 解码再 replace——GBK 字节常能「勉强」通过 utf-8 的
    严格校验变成错误的汉字/替换符，正是截图里 ♦ 的来源。改为：
      1) 探测 BOM / UTF-16；
      2) 严格 utf-8（结构化输出如 git/WT）；
      3) Windows 优先 mbcs=gbk（cmd / dir 的本地输出），再 gb18030/gbk/cp936；
      4) 打分选替换符最少、可打印字符最多的结果，避免固定顺序误判。
    """
    if not data:
        return ""
    if isinstance(data, str):
        return data
    if not isinstance(data, (bytes, bytearray)):
        return str(data)

    def score(text):
        # 替换符越少越好；中文汉字越多越好（GBK 误按 utf-8 解会得到散乱拉丁字符）；
        # 可打印/空白字符越多越好。
        bad = text.count("\ufffd") * 8
        cjk = sum(1 for c in text if "\u4e00" <= c <= "\u9fff")
        good = sum(1 for c in text if c.isprintable() or c in "\r\n\t")
        return -bad + cjk * 2 + min(good, len(text))

    try:
        if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
            return data.decode("utf-16")
        if data[:3] == b"\xef\xbb\xbf":
            return data.decode("utf-8-sig")
    except (UnicodeDecodeError, LookupError):
        pass

    # 严格 UTF-8 能整体解出且无替换符 -> 直接采用（git/WT/echo 中文等结构化输出）。
    # GBK 原始字节通常无法通过严格 UTF-8，自然落到下面的本地编码分支。
    try:
        text = data.decode("utf-8")
        if "\ufffd" not in text:
            return text
    except (UnicodeDecodeError, LookupError):
        pass

    import locale
    # 中文 cmd / dir 的输出是 OEM 代码页（本机 cp936）；mbcs= ANSI，gb18030 是超集。
    encodings = (["mbcs", "gb18030", "gbk", "cp936"] if os.name == "nt"
                 else ["gb18030", "gbk"])
    pref = locale.getpreferredencoding(False)
    if pref and pref.lower() not in [e.lower() for e in encodings]:
        encodings.append(pref)

    best_text, best_score = None, None
    for enc in encodings:
        try:
            text = data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
        s = score(text)
        if best_score is None or s > best_score:
            best_text, best_score = text, s
    if best_text is not None:
        return best_text
    # 所有严格解码都失败：用最宽的 gb18030 兜底，其次 utf-8 replace
    for enc in ("gb18030", "utf-8"):
        try:
            return data.decode(enc, errors="replace")
        except (UnicodeDecodeError, LookupError):
            continue
    return ""


def _call(fn, *args, **kwargs):
    """统一包裹数据层调用：异常不外泄，返回可 JSON 化的 dict。"""
    try:
        return fn(*args, **kwargs)
    except Exception as exc:
        log.get_logger().error("api error: %s" % exc)
        return {"ok": False, "error": str(exc)}


# ---- Windows 程序图标提取（纯标准库，供「打开方式」菜单显示各程序真实图标） ----
_EXE_ICON_CACHE = {}


def _bgra_to_png(width, height, bgra):
    """把 GetDIBits 的 32 位 top-down BGRA 缓冲编码为 PNG（无第三方依赖）。"""
    rows = bytearray()
    for y in range(height):
        rows.append(0)  # PNG filter type 0
        off = y * width * 4
        for x in range(width):
            b, g, r, a = bgra[off + x * 4: off + x * 4 + 4]
            rows.extend((r, g, b, a))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(rows), 6))
            + chunk(b"IEND", b""))


def _exe_icon_data_uri(exe):
    """提取 .exe 的 16×16 图标并返回 data:image/png;base64，失败返回空串。"""
    if os.name != "nt" or not exe or not os.path.isfile(exe):
        return ""
    # SHGetFileInfoW 不认正斜杠路径（注册表/前端可能传 C:/...），先规范化为反斜杠
    exe = os.path.normpath(exe)
    key = os.path.normcase(exe)
    if key in _EXE_ICON_CACHE:
        return _EXE_ICON_CACHE[key]
    result = ""
    try:
        import ctypes.wintypes as wt
        u32, g32, s32 = ctypes.windll.user32, ctypes.windll.gdi32, ctypes.windll.shell32
        # 64 位下 HANDLE/HICON 必须显式声明原型，默认 c_int 会截断句柄。
        g32.GetObjectW.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p]
        g32.GetDIBits.argtypes = [wt.HDC, wt.HBITMAP, wt.UINT, wt.UINT,
                                  ctypes.c_void_p, ctypes.c_void_p, wt.UINT]
        g32.DeleteObject.argtypes = [wt.HANDLE]
        u32.GetIconInfo.argtypes = [wt.HICON, ctypes.c_void_p]
        u32.GetDC.argtypes = [wt.HWND]
        u32.GetDC.restype = wt.HDC
        u32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
        u32.DestroyIcon.argtypes = [wt.HICON]
        s32.SHGetFileInfoW.argtypes = [wt.LPCWSTR, wt.DWORD, ctypes.c_void_p, wt.UINT, wt.UINT]

        class SHFILEINFOW(ctypes.Structure):
            _fields_ = [("hIcon", wt.HICON), ("iIcon", ctypes.c_int), ("dwAttributes", wt.DWORD),
                        ("szDisplayName", wt.WCHAR * 260), ("szTypeName", wt.WCHAR * 80)]

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
                        ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                        ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", wt.LONG),
                        ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD)]

        class BITMAPINFO(ctypes.Structure):
            _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wt.DWORD * 3)]

        class ICONINFO(ctypes.Structure):
            _fields_ = [("fIcon", wt.BOOL), ("xHotspot", wt.DWORD), ("yHotspot", wt.DWORD),
                        ("hbmMask", wt.HBITMAP), ("hbmColor", wt.HBITMAP)]

        class BITMAP(ctypes.Structure):
            _fields_ = [("bmType", wt.LONG), ("bmWidth", wt.LONG), ("bmHeight", wt.LONG),
                        ("bmWidthBytes", wt.LONG), ("bmPlanes", wt.WORD),
                        ("bmBitsPixel", wt.WORD), ("bmBits", ctypes.c_void_p)]

        sh = SHFILEINFOW()
        # SHGFI_ICON | SHGFI_SMALLICON：取系统为该程序登记的小图标（与桌面一致）
        if not s32.SHGetFileInfoW(exe, 0, ctypes.byref(sh), ctypes.sizeof(sh), 0x101) or not sh.hIcon:
            return ""
        ii = ICONINFO()
        if not u32.GetIconInfo(sh.hIcon, ctypes.byref(ii)):
            u32.DestroyIcon(sh.hIcon)
            return ""
        try:
            hbm = ii.hbmColor or ii.hbmMask
            bm = BITMAP()
            g32.GetObjectW(hbm, ctypes.sizeof(bm), ctypes.byref(bm))
            w, h = bm.bmWidth, bm.bmHeight
            if not ii.hbmColor:
                h //= 2  # 单色图标的 hbmMask 上下拼放 XOR / AND 两张位图
            if not (1 <= w <= 128 and 1 <= h <= 128):
                return ""
            bmi = BITMAPINFO()
            bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth, bmi.bmiHeader.biHeight = w, -h  # 负高度 = top-down
            bmi.bmiHeader.biPlanes, bmi.bmiHeader.biBitCount, bmi.bmiHeader.biCompression = 1, 32, 0
            buf = (ctypes.c_ubyte * (w * h * 4))()
            hdc = u32.GetDC(0)
            try:
                got = g32.GetDIBits(hdc, hbm, 0, h, buf, ctypes.byref(bmi), 0)
            finally:
                u32.ReleaseDC(0, hdc)
            if got != h:
                return ""
            bgra = bytearray(bytes(buf))
            if ii.hbmColor and ii.hbmMask:
                # 1 位 AND 蒙版：黑色像素保留，白色像素置透明
                mi = BITMAPINFO()
                mi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
                mi.bmiHeader.biWidth, mi.bmiHeader.biHeight = w, -h
                mi.bmiHeader.biPlanes, mi.bmiHeader.biBitCount, mi.bmiHeader.biCompression = 1, 1, 0
                stride = ((w + 31) // 32) * 4
                mb = (ctypes.c_ubyte * (stride * h))()
                hdc = u32.GetDC(0)
                try:
                    if g32.GetDIBits(hdc, ii.hbmMask, 0, h, mb, ctypes.byref(mi), 0) == h:
                        for y in range(h):
                            for x in range(w):
                                if (mb[y * stride + (x // 8)] >> (7 - (x % 8))) & 1:
                                    bgra[(y * w + x) * 4 + 3] = 0
                finally:
                    u32.ReleaseDC(0, hdc)
            result = "data:image/png;base64," + base64.b64encode(_bgra_to_png(w, h, bgra)).decode("ascii")
        finally:
            u32.DestroyIcon(sh.hIcon)
            g32.DeleteObject(ii.hbmMask)
            g32.DeleteObject(ii.hbmColor)
    except Exception:
        result = ""
    _EXE_ICON_CACHE[key] = result
    return result


class Api:
    # ---- 推给前端的信号 ----
    directoryChanged = Signal()                          # path
    jobProgress = Signal()                               # jobId, done, total, current
    jobFinished = Signal()                               # jobId, ok, message
    jobResult = Signal()                                 # jobId, result_json（承载 entries 等数据）
    toast = Signal()                                     # message, level(info/warn/error)
    themeApplied = Signal()
    storeChanged = Signal()                              # 数据中心变更，前端重拉
    undoStateChanged = Signal()                          # 撤销/重做可用状态 JSON
    cmdStatus = Signal()                                 # jobId, state, elapsed, pid, line
    cmdOutput = Signal()                                 # jobId, text, isError
    cmdFinished = Signal()                               # jobId, state, code, elapsed, stdout, stderr, truncated
    termState = Signal()                                 # sid, state, shell, cwd, pid
    termData = Signal()                                  # sid, b64_bytes
    termClosed = Signal()                                # sid, reason

    def __init__(self, parent=None):
        self.cfg = config.load()
        self._jobs = {}          # jobId -> {"cancel": Event, "thread": Thread}
        self.cmd_runner = cmdjob.CmdRunner(
            lambda name, args: getattr(self, name).emit(*args),
            timeout_sec=self.cfg.get("ui", {}).get("cmdTimeoutSec", cmdjob.DEFAULT_TIMEOUT))
        # 本地交互终端（方案 C）：仅构造对象、不 spawn shell，按 Tab 懒启动
        self.pty_term = ptyterm.PtySession(
            lambda name, args: getattr(self, name).emit(*args),
            shell_preference=self.cfg.get("ui", {}).get("consoleShell", "gitbash"))
        # 终端输出非阻塞队列：ConPTY 读线程只入队，前端按帧 terminalPull 合并写入 xterm，
        # 绝不在读线程同步 evaluate_js（WebView2 同步脚本会阻塞读线程造成卡点）。
        self._term_out = collections.deque()
        self._term_out_lock = threading.Lock()
        self._show_hidden = bool(self.cfg.get("showHidden", False))
        self.undo_mgr = undo.UndoManager()
        self.undo_exec = undo.UndoExecutor(self.cfg, store)
        # 前端推送注入点：由宿主 window 设置 callable(name, args)。
        self._front_emit = None
        # 窗口关闭中标记：closing 事件运行在 WebView2 的 WinForms STA UI 线程，
        # 此时任何 window.evaluate_js 都会自锁（EvaluateScriptAsync 的 continuation
        # 需派发回同一 UI 线程，而 UI 线程被 semaphore.acquire 阻塞）。
        # 置位后所有信号推送直接丢弃，close() 只做进程/资源清理。
        self.closing = False
        # 原生对话框注入点：由宿主设置 callable(kind, **kw) -> 结果。
        self._dialog = None
        # WinForms UI 线程调度器：原生 CF_HDROP 拖出必须在前台窗口所属 STA
        # 线程调用 DoDragDrop 才能捕获鼠标；由 main.py 在 before_show 注入。
        self._ui_invoker = None
        # 目录自动刷新：纯 Python 轮询当前可见目录的直接子项签名，
        # 变化后防抖推 directoryChanged（替代 QFileSystemWatcher + QTimer）。
        self._watch_lock = threading.Lock()
        self._watch_paths = []
        self._watch_sigs = {}
        self._dirty_dirs = set()
        self._watch_stop = threading.Event()
        self._watch_thread = threading.Thread(target=self._watch_loop, daemon=True)
        self._watch_thread.start()

    def set_front_emit(self, fn):
        """宿主注入：fn(signal_name, args_tuple) -> bool|None，用 evaluate_js 推前端。
        返回 False 表示页面尚未就绪或推送失败，调用方可据此重试。"""
        self._front_emit = fn

    def set_dialog(self, fn):
        """宿主注入：fn(kind, **kw)，kind 目前支持 folder。"""
        self._dialog = fn

    def set_ui_invoker(self, fn):
        """宿主注入：fn(callable) 在 WinForms STA UI 线程执行给定函数。"""
        self._ui_invoker = fn

    def mark_closing(self):
        """窗口开始关闭：禁止一切 evaluate_js 推送，防止 STA UI 线程自锁。"""
        self.closing = True

    def _emit_to_front(self, name, args):
        if self.closing:
            return False
        if self._front_emit:
            return self._front_emit(name, args) is not False
        return True  # 离线测试无前端桥接时视为已送达

    def push_term_data(self, args):
        """宿主 termData 入队（非阻塞）：由前端 terminalPull 按帧取走。"""
        try:
            sid, b64 = args[0], args[1]
            with self._term_out_lock:
                self._term_out.append((sid, b64))
            return True
        except Exception:
            return False

    # ---- 目录轮询（替代 QFileSystemWatcher）----
    @staticmethod
    def _dir_signature(path):
        """直接子项 (名称, mtime_ns, size, mode) + 目录自身签名。
        Windows 上目录 mtime / 子项数量在覆盖同名文件、异步写入完成时经常不变，
        只看这两项会漏刷；scandir 一次即可拿到真实子项元数据。"""
        try:
            st = os.stat(path)
            items = []
            count = 0
            with os.scandir(path) as it:
                for e in it:
                    count += 1
                    if count > 3000:
                        continue  # 超大目录只保留数量与目录自身 mtime 兜底
                    try:
                        est = e.stat(follow_symlinks=False)
                        items.append((e.name, est.st_mtime_ns, est.st_size, est.st_mode))
                    except OSError:
                        items.append((e.name, -1, -1, 0))
            items.sort()
            return (st.st_mtime_ns, st.st_size, count, tuple(items))
        except OSError:
            return None

    def _watch_loop(self):
        while not self._watch_stop.wait(0.25):
            try:
                with self._watch_lock:
                    paths = list(self._watch_paths)
                changed = []
                for p in paths:
                    sig = self._dir_signature(p)
                    with self._watch_lock:
                        if p not in self._watch_paths:
                            continue
                        old = self._watch_sigs.get(p)
                        self._watch_sigs[p] = sig
                    # old is None 且 sig 可用：目录刚恢复可访问，也补一次刷新
                    if (old is not None and sig != old) or (old is None and sig is not None):
                        changed.append(p)
                for p in changed:
                    self._on_watched_dir_changed(p)
            except Exception:
                pass

    def save_window_geometry(self, geometry):
        """宿主关闭时落盘原生窗口几何（w/h/x/y/maximized）。

        与前端 setWindowState 分开：前端只写 splitRatio，窗口真实尺寸与
        最大化状态由原生窗口在关闭时读取，避免被 JS 视口尺寸覆盖。
        """
        if not isinstance(geometry, dict) or not geometry:
            return False
        try:
            win = self.cfg.setdefault("window", dict(config.DEFAULTS["window"]))
            for key in ("w", "h", "x", "y", "maximized"):
                if key in geometry:
                    win[key] = geometry[key]
            config.save(self.cfg)
            return True
        except Exception:
            return False

    def close(self):
        """关闭时停止监控线程、取消在途任务与在途命令进程树，并释放交互终端。"""
        self._watch_stop.set()
        for state in list(self._jobs.values()):
            state["cancel"].set()
        self.cmd_runner.cancel_all()
        try:
            self.pty_term.close("window")
        except Exception:
            pass
        with self._term_out_lock:
            self._term_out.clear()

    # ---- 目录 / 配置 ----
    @Slot(result=str)
    def bootstrap(self):
        boot = {
            "theme": self.cfg.get("theme", "dark"),
            "showHidden": self._show_hidden,
            "panes": self.cfg.get("panes", config.DEFAULTS["panes"]),
            "activePane": self.cfg.get("activePane", 0),
            "window": self.cfg.get("window", config.DEFAULTS["window"]),
            "navWidth": self.cfg.get("navWidth", 220),
            "places": core.common_places(),
            "home": os.path.expanduser("~"),
            "osName": os.name,
            "consoleShells": ptyterm.available_shells(),
            "ui": self.cfg.get("ui", {}),
            "onboardingSeen": self.cfg.get("onboardingSeen", False),
        }
        boot.update(self._store_payload())
        boot["warnings"] = config.get_warnings()
        return _j(boot)

    def _store_payload(self):
        """前端一次拉全数据中心（标签/链接/收藏/智能文件夹/最近文档）。"""
        return {
            "tags": store.list_tags(self.cfg),
            "tagDefs": self.cfg.get("tagDefs", {}),
            "fileTags": self.cfg.get("fileTags", {}),
            "links": store.all_links(self.cfg),
            "favorites": self.cfg.get("favorites", []),
            "favSets": self.cfg.get("favSets", {}),
            "smarts": self.cfg.get("smarts", []),
            "itemMeta": self.cfg.get("itemMeta", {}),
            "recentFiles": self.cfg.get("recentFiles", []),
            "newFileTypes": self.cfg.get("newFileTypes", []),
        }

    @Slot(result=str)
    def storeSnapshot(self):
        """前端在 storeChanged 后增量重拉数据中心。"""
        return _j(self._store_payload())

    @Slot(str, result=str)
    def listDir(self, path):
        try:
            data = core.list_dir(path, self._show_hidden)
            return _j(data)
        except Exception:
            return _j({"ok": False, "error": traceback.format_exc()})

    @Slot(str, result=str)
    def diskCapacity(self, path):
        try:
            return _j(core.disk_capacity(path))
        except Exception:
            return _j({"ok": False, "error": traceback.format_exc()})

    # ---- 目录自动监视：外部改动也能即时反映到列表与目录树 ----
    @Slot(str)
    def watchPaths(self, paths_json):
        """前端在导航/切换标签后同步当前两栏可见目录。只监听存在的目录，
        路径未变则不动，避免刷新引发的 remove/add 抖动。"""
        try:
            paths = json.loads(paths_json) if isinstance(paths_json, str) else paths_json
        except Exception:
            paths = []
        want = []
        for p in (paths or []):
            try:
                ap = os.path.abspath(os.path.expanduser(str(p)))
                if ap and os.path.isdir(ap) and ap not in want:
                    want.append(ap)
            except Exception:
                pass
        # 初始化新目录签名，避免刚 add 就误判为变化
        with self._watch_lock:
            for p in want:
                if p not in self._watch_sigs:
                    self._watch_sigs[p] = self._dir_signature(p)
            gone = [p for p in self._watch_sigs if p not in want]
            for p in gone:
                self._watch_sigs.pop(p, None)
            self._watch_paths = want
            self._dirty_dirs.difference_update(gone)

    def _on_watched_dir_changed(self, path):
        # 防抖：批量写入合并为一次刷新（轮询周期 250ms 已天然合并）
        with self._watch_lock:
            self._dirty_dirs.add(path)
        self._flush_watch_changes()

    def _flush_watch_changes(self):
        with self._watch_lock:
            pending = list(self._dirty_dirs)
        failed = set()
        for p in pending:
            try:
                ok = self.directoryChanged.emit(p)
            except Exception:
                ok = False
            if ok is False:
                failed.add(p)
        with self._watch_lock:
            # 推送失败（页面未就绪/正关闭）的目录留在 dirty 中，下个周期重试，
            # 避免签名已更新但前端永远收不到通知而卡在旧列表。
            for p in pending:
                if p not in failed:
                    self._dirty_dirs.discard(p)

    @Slot(result=str)
    def availableDrives(self):
        """系统盘符列表（含卷标），供快捷入口与目录树突出显示 C:/D: 等。"""
        return _j(core.available_drives())

    @Slot(bool)
    def setShowHidden(self, value):
        self._show_hidden = bool(value)
        self.cfg["showHidden"] = self._show_hidden
        config.save(self.cfg)

    @Slot(str, str)
    def setPaneState(self, idx_json, state_json):
        """保存一栏状态。state 含 tabs 则整体替换（多标签），否则更新当前 tab（兼容旧调用）。"""
        try:
            idx = int(idx_json)
            state = json.loads(state_json)
            panes = self.cfg.setdefault("panes", config.DEFAULTS["panes"])
            if 0 <= idx < len(panes) and isinstance(state, dict):
                if "tabs" in state:
                    panes[idx]["tabs"] = state["tabs"]
                    if "activeTab" in state:
                        panes[idx]["activeTab"] = state["activeTab"]
                else:
                    tabs = panes[idx].setdefault("tabs", [{}])
                    at = as_int_local(panes[idx].get("activeTab"), 0, len(tabs) - 1)
                    if 0 <= at < len(tabs):
                        tabs[at].update(state)
            config.save(self.cfg)
        except Exception:
            pass

    @Slot(str)
    def setActivePane(self, idx_json):
        try:
            self.cfg["activePane"] = int(idx_json)
            config.save(self.cfg)
        except Exception:
            pass

    @Slot(str, str)
    def setWindowState(self, geom_json, nav_json):
        try:
            g = json.loads(geom_json)
            if isinstance(g, dict):
                # 合并而不是整体替换：前端只更新 splitRatio 时不能把 w/h/maximized 冲掉。
                win = self.cfg.setdefault("window", dict(config.DEFAULTS["window"]))
                win.update(g)
            self.cfg["navWidth"] = int(nav_json)
            config.save(self.cfg)
        except Exception:
            pass

    @Slot(str)
    def setTheme(self, theme):
        if theme not in ("dark", "light"):
            theme = "dark"
        self.cfg["theme"] = theme
        config.save(self.cfg)
        self.themeApplied.emit(theme)

    # ---- 同步小操作 ----
    @Slot(str, str, result=str)
    def renamePath(self, old, new_name):
        try:
            parent = os.path.dirname(os.path.abspath(old))
            target = os.path.join(parent, new_name)
            if not new_name or os.path.normcase(target) == os.path.normcase(old):
                return _j({"ok": False, "error": "名称无效"})
            if os.path.lexists(target):
                return _j({"ok": False, "error": "目标已存在"})
            os.rename(old, target)
            # 元数据跟随：标签/收藏/最近文档里的旧路径迁移到新路径
            store.apply_path_changes(self.cfg, {old: target})
            self.undo_mgr.push(undo.UndoEntry(undo.RENAME, "重命名",
                                              {"pairs": [(old, target)]}))
            log.log_action("rename", src=old, dst=target)
            self.directoryChanged.emit(parent)
            self.storeChanged.emit()
            self._emit_undo_state()
            return _j({"ok": True, "path": target})
        except Exception as exc:
            return _j({"ok": False, "error": str(exc)})

    @Slot(str, str, result=str)
    def mkdir(self, parent, name):
        try:
            target = os.path.join(os.path.abspath(parent), name)
            if not name:
                return _j({"ok": False, "error": "名称无效"})
            if os.path.lexists(target):
                return _j({"ok": False, "error": "已存在同名项"})
            os.mkdir(target)
            self.undo_mgr.push(undo.UndoEntry(undo.MKDIR, "新建文件夹", {"paths": [target]}))
            self.directoryChanged.emit(os.path.abspath(parent))
            self._emit_undo_state()
            return _j({"ok": True, "path": target})
        except Exception as exc:
            return _j({"ok": False, "error": str(exc)})

    @Slot(str, result=str)
    def trashPaths(self, paths_json):
        try:
            paths = json.loads(paths_json)
            ok = core.delete_to_recycle_bin(paths)
            for p in paths:
                self.directoryChanged.emit(os.path.dirname(os.path.abspath(p)))
            if ok:
                # 删除成功后同步清理僵尸记录（需求默认行为）
                store.apply_path_changes(self.cfg, {p: None for p in paths})
                self.undo_mgr.push(undo.UndoEntry(
                    undo.DELETE, "删除到回收站",
                    {"entries": [{"orig": p, "recycled": None} for p in paths]}))
                self.storeChanged.emit()
                self._emit_undo_state()
            log.log_action("trash", count=len(paths), ok=ok)
            return _j({"ok": ok, "error": "" if ok else "部分项目无法移入回收站"})
        except Exception:
            return _j({"ok": False, "error": traceback.format_exc()})

    @Slot(str, result=str)
    def purgePaths(self, paths_json):
        try:
            paths = json.loads(paths_json)
            ok, err = core.purge_paths(paths)
            for p in paths:
                self.directoryChanged.emit(os.path.dirname(os.path.abspath(p)))
            if ok:
                store.apply_path_changes(self.cfg, {p: None for p in paths})
                self.storeChanged.emit()
            log.log_action("purge", count=len(paths), ok=ok)
            return _j({"ok": ok, "error": err})
        except core.Cancelled:
            return _j({"ok": False, "error": "已取消"})
        except Exception:
            return _j({"ok": False, "error": traceback.format_exc()})

    @Slot(str, result=str)
    def openPath(self, path):
        result = core.open_path(path)
        # 最近文档：仅真实文件、打开成功才记
        if result.get("ok") and os.path.isfile(path):
            if config.add_recent(self.cfg, path, persist=True):
                self.storeChanged.emit()
        return _j(result)

    @Slot(str, result=str)
    def listOpenWithApps(self, path):
        """列出可以打开该文件的程序，供右键「打开方式」二级菜单使用。

        Windows 从注册表 FileAssociations / OpenWithProgids / App Paths 汇总，
        macOS 从 /Applications 归纳常见程序。只返回真实存在的可执行文件，
        去重后按名称排序；失败返回空列表而不是报错，菜单自动降级为「选择其他应用」。
        """
        try:
            target = os.path.abspath(os.path.expanduser(path or ""))
            if not os.path.isfile(target):
                return _j({"ok": False, "error": "文件不存在", "apps": []})
            apps, seen = [], set()

            def add(exe, name=None, source=""):
                if not exe or not os.path.isfile(exe):
                    return
                key = os.path.normcase(os.path.normpath(exe))
                if key in seen:
                    return
                seen.add(key)
                apps.append({
                    "id": exe,
                    "name": name or os.path.splitext(os.path.basename(exe))[0],
                    "exe": exe,
                    "source": source,
                    "icon": _exe_icon_data_uri(exe),
                })

            if os.name == "nt":
                try:
                    import winreg
                    ext = os.path.splitext(target)[1].lower()
                    roots = [(winreg.HKEY_CURRENT_USER, r"Software\Classes"),
                             (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Classes"),
                             (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Classes\WOW6432Node")]
                    # 1) 该扩展名已登记的 OpenWithProgids / FileAssociations
                    for root, base in roots:
                        for sub in ("OpenWithProgids", "FileAssociations"):
                            try:
                                with winreg.OpenKey(root, base + ext + "\\" + sub) as k:
                                    i = 0
                                    while True:
                                        try:
                                            prog, _ = winreg.EnumValue(k, i)
                                        except OSError:
                                            break
                                        i += 1
                                        for r2, b2 in roots:
                                            try:
                                                with winreg.OpenKey(r2, b2 + "\\" + prog +
                                                                    r"\shell\open\command") as ck:
                                                    cmd = winreg.QueryValueEx(ck, "")[0]
                                                    exe = _exe_from_command(cmd)
                                                    add(exe, prog.split(".")[0], "assoc")
                                                    break
                                            except OSError:
                                                continue
                            except OSError:
                                continue
                    # 2) App Paths：常见编辑器/浏览器即使未登记扩展名也允许临时打开
                    for root, base in ((winreg.HKEY_LOCAL_MACHINE,
                                        r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"),
                                       (winreg.HKEY_CURRENT_USER,
                                        r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths")):
                        try:
                            with winreg.OpenKey(root, base) as k:
                                i = 0
                                while True:
                                    try:
                                        name = winreg.EnumKey(k, i)
                                    except OSError:
                                        break
                                    i += 1
                                    if not name.lower().endswith(".exe"):
                                        continue
                                    try:
                                        with winreg.OpenKey(root, base + "\\" + name) as ck:
                                            try:
                                                exe = winreg.QueryValueEx(ck, "")[0]
                                            except OSError:
                                                exe = ""
                                            exe = exe.strip('"') if exe else ""
                                            if not exe or not os.path.isfile(exe):
                                                continue
                                            add(exe, os.path.splitext(name)[0], "apppaths")
                                    except OSError:
                                        continue
                        except OSError:
                            continue
                except Exception:
                    pass
                # 3) 系统自带兜底：记事本对文本文件总可用
                system32 = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "System32")
                add(os.path.join(system32, "notepad.exe"), "记事本", "builtin")
                add(os.path.join(system32, "mspaint.exe"), "画图", "builtin")
                add(os.path.join(system32, "write.exe"), "写字板", "builtin")
            elif os.name == "darwin":
                # macOS：Finder 的「打开方式」列出能处理该类型的 App；这里给常见候选，
                # 由 openWithSystem 调起系统选择器补齐其余应用。
                candidates = [
                    ("TextEdit", "/Applications/TextEdit.app"),
                    ("Preview", "/Applications/Preview.app"),
                    ("Safari", "/Applications/Safari.app"),
                    ("Visual Studio Code", "/Applications/Visual Studio Code.app"),
                    ("Google Chrome", "/Applications/Google Chrome.app"),
                ]
                for name, app in candidates:
                    if os.path.isdir(app):
                        add(app, name, "common")
            apps.sort(key=lambda a: (a["name"] or "").lower())
            return _j({"ok": True, "apps": apps[:40], "platform": os.name})
        except Exception as exc:
            return _j({"ok": False, "error": str(exc), "apps": []})

    @Slot(str, str, result=str)
    def openWithApp(self, path, appId):
        """用 listOpenWithApps 返回的 id（可执行文件路径）打开文件。"""
        try:
            target = os.path.abspath(os.path.expanduser(path or ""))
            if not os.path.isfile(target):
                return _j({"ok": False, "error": "文件不存在"})
            exe = os.path.abspath(os.path.expanduser(appId or ""))
            if not os.path.isfile(exe):
                return _j({"ok": False, "error": "程序不存在"})
            if os.name == "nt":
                subprocess.Popen([exe, target], shell=False)  # noqa: S603
            elif os.name == "darwin":
                subprocess.Popen(["open", "-a", exe, target], shell=False)  # noqa: S603
            else:
                subprocess.Popen([exe, target], shell=False)  # noqa: S603
            config.add_recent(self.cfg, target, persist=True)
            self.storeChanged.emit()
            return _j({"ok": True})
        except Exception as exc:
            return _j({"ok": False, "error": str(exc)})

    @Slot(str, result=str)
    def openWithSystem(self, path):
        """调起系统「打开方式」对话框，让用户选择未列出的其他程序。"""
        try:
            target = os.path.abspath(os.path.expanduser(path or ""))
            if not os.path.isfile(target):
                return _j({"ok": False, "error": "文件不存在"})
            if os.name == "nt":
                # ShellExecuteEx 的 openas 谓词会弹出系统「打开方式」对话框
                import ctypes
                from ctypes import wintypes
                SEE_MASK_NOCLOSEPROCESS = 0x00000040
                class SHELLEXECUTEINFO(ctypes.Structure):
                    _fields_ = [("cbSize", wintypes.DWORD), ("fMask", wintypes.ULONG),
                                ("hwnd", wintypes.HWND), ("lpVerb", wintypes.LPCWSTR),
                                ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR),
                                ("lpDirectory", wintypes.LPCWSTR), ("nShow", ctypes.c_int),
                                ("hInstApp", wintypes.HINSTANCE), ("lpIDList", ctypes.c_void_p),
                                ("lpClass", wintypes.LPCWSTR), ("hKeyClass", wintypes.HKEY),
                                ("dwHotKey", wintypes.DWORD), ("hIcon", wintypes.HANDLE),
                                ("hProcess", wintypes.HANDLE)]
                sei = SHELLEXECUTEINFO()
                sei.cbSize = ctypes.sizeof(SHELLEXECUTEINFO)
                sei.fMask = SEE_MASK_NOCLOSEPROCESS
                sei.lpVerb = "openas"
                sei.lpFile = target
                sei.nShow = 1
                ok = ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(sei))
                return _j({"ok": bool(ok), "error": "" if ok else "系统打开方式对话框调用失败"})
            elif os.name == "darwin":
                # macOS 无命令行等价的「打开方式」对话框；打开 Finder 让用户在访达里选
                subprocess.Popen(["open", "-R", target], shell=False)  # noqa: S603
                return _j({"ok": True, "hint": "macOS 请在访达中右键文件选择「打开方式」"})
            return _j({"ok": False, "error": "当前系统不支持打开方式对话框"})
        except Exception as exc:
            return _j({"ok": False, "error": str(exc)})

    @Slot(str, result=str)
    def copyFileDrop(self, paths):
        """把真实文件写入系统剪贴板的 CF_HDROP，供粘贴到 Outlook/编辑器作为附件。"""
        try:
            arr = json.loads(paths) if isinstance(paths, str) else paths
            if not isinstance(arr, list) or not arr:
                return _j({"ok": False, "error": "没有选中文件"})
            valid = [os.path.abspath(os.path.expanduser(p)) for p in arr]
            valid = [p for p in valid if os.path.exists(p)]
            if not valid:
                return _j({"ok": False, "error": "文件不存在"})
            if os.name != "nt":
                return _j({"ok": False, "error": "仅 Windows 支持复制文件本体"})
            import ctypes
            from ctypes import wintypes
            CF_HDROP = 15
            GMEM_MOVEABLE = 0x0002

            class DROPFILES(ctypes.Structure):
                _fields_ = [("pFiles", wintypes.DWORD), ("pt", wintypes.POINT),
                            ("fNC", wintypes.BOOL), ("fWide", wintypes.BOOL)]

            payload = "\0".join(valid) + "\0\0"
            data = payload.encode("utf-16-le")
            size = ctypes.sizeof(DROPFILES) + len(data)
            kernel32 = ctypes.windll.kernel32
            user32 = ctypes.windll.user32
            # 64 位下 DWORD 会截断 size，必须显式声明 size_t 参数类型
            kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
            kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
            kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
            kernel32.GlobalLock.restype = wintypes.LPVOID
            kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
            kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
            user32.OpenClipboard.argtypes = [wintypes.HWND]
            user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
            h = kernel32.GlobalAlloc(GMEM_MOVEABLE, size)
            if not h:
                return _j({"ok": False, "error": "内存分配失败"})
            p = kernel32.GlobalLock(h)
            df = DROPFILES.from_address(p)
            df.pFiles = ctypes.sizeof(DROPFILES)
            df.fNC = 0
            df.fWide = 1
            ctypes.memmove(p + ctypes.sizeof(DROPFILES), data, len(data))
            kernel32.GlobalUnlock(h)
            if not user32.OpenClipboard(None):
                kernel32.GlobalFree(h)
                return _j({"ok": False, "error": "无法打开剪贴板"})
            try:
                user32.EmptyClipboard()
                if not user32.SetClipboardData(CF_HDROP, h):
                    kernel32.GlobalFree(h)
                    return _j({"ok": False, "error": "写入剪贴板失败"})
                h = None  # 所有权移交系统，不能在这里释放
            finally:
                user32.CloseClipboard()
            return _j({"ok": True, "count": len(valid)})
        except Exception as exc:
            return _j({"ok": False, "error": str(exc)})

    @Slot(str, result=str)
    def beginNativeDrag(self, paths_json):
        """启动 Win32 原生 CF_HDROP 拖出，供拖到 Outlook/Teams 等程序作为真实文件。

        页面由本地 HTTP 提供，JS 的 text/uri-list(file:///) 会被 Chromium 系目标
        过滤成 about:blank#blocked；原生 CF_HDROP 只含真实磁盘路径，无此问题。
        异步启动，立刻返回，不阻塞 pywebview 的 JS 桥接线程。
        """
        try:
            arr = json.loads(paths_json) if isinstance(paths_json, str) else paths_json
            ok = nativedrag.begin_native_drag(
                arr or [], on_done=self._on_native_drag_done, ui_invoke=self._ui_invoker)
            return _j({"ok": bool(ok)})
        except Exception as exc:
            return _j({"ok": False, "error": str(exc)})

    def _on_native_drag_done(self, effect):
        # DoDragDrop 运行在 WinForms STA UI 线程，结束时绝不能在该线程同步
        # evaluate_js（会阻塞 UI 消息泵，WebView2 的脚本回调无法回来而死锁）。
        if not self._front_emit:
            return
        threading.Thread(
            target=lambda: self._front_emit("nativeDragEnd", [effect]),
            daemon=True,
        ).start()

    @Slot(str, result=str)
    def browseFolder(self, start_path):
        """原生「浏览文件夹」对话框：返回用户选中的目录。

        优先用宿主注入的 pywebview create_file_dialog（FOLDER_DIALOG）；
        未注入时（离线测试）返回失败，不弹任何窗。
        """
        try:
            start = os.path.abspath(os.path.expanduser(start_path or ""))
            if not os.path.isdir(start):
                start = os.path.expanduser("~")
            if not self._dialog:
                return _j({"ok": False, "error": "文件夹对话框不可用"})
            chosen = self._dialog("folder", directory=start)
            if isinstance(chosen, (list, tuple)):
                chosen = chosen[0] if chosen else ""
            return _j({"ok": bool(chosen), "path": chosen or ""})
        except Exception as exc:
            return _j({"ok": False, "error": str(exc)})

    @Slot(str, result=str)
    def copyToClipboard(self, text):
        """复制文本（完整路径）到系统剪贴板（ctypes 直调 user32，无第三方依赖）。"""
        try:
            if os.name != "nt":
                return _j({"ok": False, "error": "仅 Windows 支持"})
            import ctypes
            from ctypes import wintypes
            CF_UNICODETEXT = 13
            GMEM_MOVEABLE = 0x0002
            data = str(text or "")
            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
            kernel32.GlobalLock.restype = wintypes.LPVOID
            kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
            user32.OpenClipboard.argtypes = [wintypes.HWND]
            user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
            if not user32.OpenClipboard(None):
                return _j({"ok": False, "error": "无法打开剪贴板"})
            try:
                user32.EmptyClipboard()
                h = kernel32.GlobalAlloc(GMEM_MOVEABLE, (len(data) + 1) * 2)
                if not h:
                    return _j({"ok": False, "error": "内存分配失败"})
                p = kernel32.GlobalLock(h)
                ctypes.memmove(p, data.encode("utf-16-le"), len(data) * 2)
                ctypes.cast(p + len(data) * 2, ctypes.POINTER(ctypes.c_wchar))[0] = "\0"
                kernel32.GlobalUnlock(h)
                if not user32.SetClipboardData(CF_UNICODETEXT, h):
                    return _j({"ok": False, "error": "写入剪贴板失败"})
            finally:
                user32.CloseClipboard()
            return _j({"ok": True})
        except Exception as exc:
            return _j({"ok": False, "error": str(exc)})

    @Slot(str, result=str)
    def openInExplorer(self, path):
        """用系统文件管理器（资源管理器）打开目录。"""
        try:
            target = os.path.abspath(os.path.expanduser(path or ""))
            if not os.path.isdir(target):
                return _j({"ok": False, "error": "目录不存在：" + target})
            if os.name == "nt":
                os.startfile(target)  # noqa: S606
            elif os.name == "darwin":
                import subprocess
                subprocess.Popen(["open", target], shell=False)
            else:
                import subprocess
                subprocess.Popen(["xdg-open", target], shell=False)
            return _j({"ok": True})
        except Exception as exc:
            return _j({"ok": False, "error": str(exc)})

    @Slot(str, result=str)
    def locatePath(self, path):
        """定位到真实文件所在目录；返回目录与文件名供前端选中。"""
        target = os.path.abspath(os.path.expanduser(path))
        parent = os.path.dirname(target)
        if not os.path.isdir(parent):
            return _j({"ok": False, "error": "所在目录不存在"})
        return _j({"ok": True, "dir": parent, "select": os.path.basename(target)})

    @Slot(str, result=str)
    def previewPath(self, path, max_lines=500):
        """F3 / 空格 / 信息栏速览的只读预览入口。
        目录：返回目录详情（修改时间、子目录/文件数）与直接子项列表，最多 300 条；
        文件：文本文件默认只读前 500 行（确保查看速度），图片返回标记。
        逐行读取，超 4MB 或超行数即停，返回 truncated 标记。"""
        try:
            if os.path.isdir(path):
                listed = core.list_dir(path, self._show_hidden)
                if not listed.get("ok"):
                    return _j({"ok": False, "error": listed.get("error") or "目录不可访问"})
                entries = listed.get("entries") or []
                limit = 300
                try:
                    cap = int(max_lines)
                    if cap > 0:
                        limit = min(300, max(20, cap))
                except (TypeError, ValueError):
                    pass
                truncated = len(entries) > limit
                try:
                    st = os.stat(path)
                    mtime_text = core.mtime_text(st.st_mtime)
                except OSError:
                    mtime_text = ""
                dirs = sum(1 for e in entries if e.get("isDir"))
                return _j({
                    "ok": True, "kind": "dir", "path": path,
                    "name": os.path.basename(path.rstrip("\\/")) or path,
                    "mtimeText": mtime_text,
                    "dirCount": dirs,
                    "fileCount": len(entries) - dirs,
                    "total": len(entries),
                    "truncated": truncated,
                    "entries": entries[:limit],
                })
            if not os.path.isfile(path):
                return _j({"ok": False, "error": "文件不存在"})
            ext = os.path.splitext(path)[1].lower()
            image_exts = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".svg", ".ico"}
            if ext in image_exts:
                config.add_recent(self.cfg, path, persist=True)
                self.storeChanged.emit()
                return _j({"ok": True, "kind": "image", "path": path})
            try:
                limit = int(max_lines)
            except (TypeError, ValueError):
                limit = 500
            if limit < 1:
                limit = 500
            byte_cap = 4 * 1024 * 1024
            lines, used = [], 0
            truncated = False
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                for i, line in enumerate(fh):
                    if i >= limit or used + len(line) > byte_cap:
                        truncated = True
                        break
                    lines.append(line)
                    used += len(line)
            text = "".join(lines)
            config.add_recent(self.cfg, path, persist=True)
            self.storeChanged.emit()
            return _j({"ok": True, "kind": "text", "text": text,
                       "truncated": truncated, "max_lines": limit})
        except Exception as exc:
            return _j({"ok": False, "error": str(exc)})

    @Slot(str, result=str)
    def md5File(self, path):
        try:
            return _j({"ok": True, "md5": core.md5_file(path)})
        except Exception as exc:
            return _j({"ok": False, "error": str(exc)})

    # ---- 异步任务（复制/移动/压缩/解压）----
    def _start_job(self, fn):
        job_id = uuid.uuid4().hex
        cancel = threading.Event()
        state = {"cancel": cancel, "thread": None}

        def progress(done, total, current):
            self.jobProgress.emit(job_id, done, total, current)

        def runner():
            try:
                result = fn(cancel.is_set, progress)
                # 携带数据字段的结果走 jobResult（如查询 entries）
                if any(k in result for k in ("entries", "result", "data", "path")):
                    self.jobResult.emit(job_id, _j(result))
                self.jobFinished.emit(job_id, bool(result.get("ok", True)), result.get("message", ""))
            except core.Cancelled:
                self.jobFinished.emit(job_id, False, "已取消")
            except Exception as exc:
                self.jobFinished.emit(job_id, False, str(exc))
            finally:
                self._jobs.pop(job_id, None)

        t = threading.Thread(target=runner, daemon=True)
        state["thread"] = t
        self._jobs[job_id] = state
        t.start()
        return job_id

    @Slot(str, str, str, result=str)
    def copyMove(self, paths_json, dst_dir, mode):
        paths = json.loads(paths_json)

        def fn(is_cancelled, progress):
            r = core.copy_move(paths, dst_dir, mode, progress=progress, is_cancelled=is_cancelled)
            # 同一来源目录只推一次；去重后避免连续同步 evaluate_js 阻塞 UI 线程
            dirs = {os.path.dirname(os.path.abspath(p)) for p in paths}
            dirs.add(os.path.abspath(dst_dir))
            for d in dirs:
                self.directoryChanged.emit(d)
            skipped = len(r.get("skipped") or [])
            moved = len(r.get("moved") or [])
            if skipped and not moved:
                msg = "已在原位置，未作改动"
            else:
                msg = "%s %d 项" % ("移动" if mode == "cut" else "复制", moved or len(paths))
                if skipped:
                    msg += "，%d 项在原位置已跳过" % skipped
            if r.get("errors"):
                msg += "，%d 项失败" % len(r["errors"])
            return {"ok": r["ok"], "message": msg}

        return self._start_job(fn)

    @Slot(str, str, result=str)
    def zipPaths(self, paths_json, dst_zip):
        paths = json.loads(paths_json)

        def fn(is_cancelled, progress):
            r = core.zip_paths(paths, dst_zip, progress=progress, is_cancelled=is_cancelled)
            self.directoryChanged.emit(os.path.dirname(os.path.abspath(dst_zip)))
            return {"ok": r["ok"], "message": "已压缩到 " + os.path.basename(dst_zip)}

        return self._start_job(fn)

    @Slot(str, str, result=str)
    def unzipTo(self, zip_path, dst_dir):
        def fn(is_cancelled, progress):
            r = core.unzip(zip_path, dst_dir, progress=progress, is_cancelled=is_cancelled)
            self.directoryChanged.emit(os.path.abspath(dst_dir))
            return {"ok": r["ok"], "message": "已解压到 " + dst_dir}

        return self._start_job(fn)

    @Slot(str)
    def cancelJob(self, job_id):
        state = self._jobs.get(job_id)
        if state:
            state["cancel"].set()

    @Slot(str)
    def log(self, message):
        print("[filemap web]", message)

    # ============ 数据层：标签 ============
    def _changed(self, result):
        """数据变更后发信号，并把结果结构透传给前端。"""
        if isinstance(result, dict) and result.get("ok"):
            self.storeChanged.emit()
        return result

    @Slot(str, str, result=str)
    def createTag(self, name, color):
        return _j(self._changed(_call(store.create_tag, self.cfg, name, color or None)))

    @Slot(str, str, result=str)
    def renameTag(self, old, new):
        return _j(self._changed(_call(store.rename_tag, self.cfg, old, new)))

    @Slot(str, str, result=str)
    def setTagColor(self, name, color):
        return _j(self._changed(_call(store.set_tag_color, self.cfg, name, color)))

    @Slot(str, str, result=str)
    def setTagNote(self, name, note):
        return _j(self._changed(_call(store.set_tag_note, self.cfg, name, note)))

    @Slot(str, result=str)
    def deleteTag(self, name):
        return _j(self._changed(_call(store.delete_tag, self.cfg, name)))

    @Slot(result=str)
    def listTags(self):
        return _j(_call(store.list_tags, self.cfg))

    @Slot(str, str, result=str)
    def toggleTags(self, paths_json, name):
        paths = json.loads(paths_json) if paths_json else []
        return _j(self._changed(_call(store.toggle_tag, self.cfg, paths, name)))

    @Slot(str, result=str)
    def taggedPaths(self, name):
        """返回带 name/isDir 等展示字段的条目（层级标签按前缀聚合）。
        与真实目录列表一致带出大小/修改时间，聚合视图的这两列不再空白。"""
        hits = _call(store.tagged_paths, self.cfg, name) or []
        link_map = {str(l.get("id", "")).lower(): l
                    for l in (self.cfg.get("links") or [])}
        entries = []
        for h in hits:
            p = h.get("path", "")
            # 虚拟链接文件：从 links 表取名称/时间，不当作磁盘路径 stat
            if p.lower().startswith("filemap://link/"):
                l = link_map.get(p.rsplit("/", 1)[-1].lower(), {})
                entries.append({
                    "path": p, "name": l.get("name") or l.get("url") or p,
                    "isDir": False, "isLink": True, "link": l,
                    "exists": bool(h.get("exists", True)),
                    "size": 0, "sizeText": "", "mtimeText": l.get("created") or "",
                })
                continue
            is_dir = os.path.isdir(p)
            size_text, mtime_text = "", ""
            try:
                st = os.stat(p, follow_symlinks=False)
                if not is_dir:
                    size_text = core.fmt_size(st.st_size)
                mtime_text = core.mtime_text(st.st_mtime)
            except OSError:
                pass
            entries.append({
                "path": p, "name": os.path.basename(p.rstrip("\\/")) or p,
                "isDir": is_dir, "exists": bool(h.get("exists", True)),
                "size": 0 if is_dir else (os.path.getsize(p) if os.path.isfile(p) else 0),
                "sizeText": size_text, "mtimeText": mtime_text,
            })
        entries.sort(key=lambda e: (not e["exists"], not e["isDir"], e["name"].lower()))
        return _j(entries)

    @Slot(str, result=str)
    def statPaths(self, paths_json):
        """批量补大小/修改时间：收藏集、最近文档等前端构造的聚合条目用。
        入出均为 JSON 数组，顺序与输入一致；不存在/取不到的项返回空串。"""
        paths = json.loads(paths_json) if paths_json else []
        out = []
        for p in paths:
            info = {"path": p, "sizeText": "", "mtimeText": "", "isDir": False, "exists": False}
            try:
                st = os.stat(p, follow_symlinks=False)
                is_dir = os.path.isdir(p)
                info.update({
                    "exists": True, "isDir": is_dir,
                    "size": st.st_size, "sizeText": "" if is_dir else core.fmt_size(st.st_size),
                    "mtime": st.st_mtime, "mtimeText": core.mtime_text(st.st_mtime),
                })
            except OSError:
                pass
            out.append(info)
        return _j(out)

    @Slot(str, result=str)
    def tagsFor(self, path):
        return _j(_call(store.names_for, self.cfg, path))

    # ============ 数据层：虚拟链接 ============
    @Slot(str, str, str, str, str, result=str)
    def addLink(self, url, name, note, tags_json, group):
        tags = json.loads(tags_json) if tags_json else []
        return _j(self._changed(_call(store.add_link, self.cfg, url, name or None,
                                      note, tags, group)))

    @Slot(str, str, str, str, str, str, result=str)
    def updateLink(self, lid, name, url, note, tags_json, group):
        tags = json.loads(tags_json) if tags_json else []
        return _j(self._changed(_call(store.update_link, self.cfg, lid,
                                      name=name, url=url, note=note, tags=tags, group=group)))

    @Slot(str, result=str)
    def deleteLink(self, lid):
        return _j(self._changed(_call(store.delete_link, self.cfg, lid)))

    @Slot(result=str)
    def allLinks(self):
        return _j(_call(store.all_links, self.cfg))

    @Slot(str, result=str)
    def linkFromDrop(self, url):
        """拖放网页地址建链，用域名做默认名。"""
        return _j(self._changed(_call(store.add_link, self.cfg, url)))

    # ============ 数据层：收藏 ============
    @Slot(str, str, result=str)
    def addFavorite(self, name, path):
        return _j(self._changed(_call(store.add_favorite, self.cfg, name, path)))

    @Slot(str, result=str)
    def removeFavorite(self, path):
        return _j(self._changed(_call(store.remove_favorite, self.cfg, path)))

    @Slot(str, str, result=str)
    def renameFavorite(self, path, name):
        return _j(self._changed(_call(store.rename_favorite, self.cfg, path, name)))

    @Slot(str, str, result=str)
    def renameFavSet(self, old, new):
        return _j(self._changed(_call(store.rename_fav_set, self.cfg, old, new)))

    @Slot(str, result=str)
    def deleteFavSet(self, name):
        return _j(self._changed(_call(store.delete_fav_set, self.cfg, name)))

    @Slot(str, str, result=str)
    def removeFromSet(self, set_name, path):
        return _j(self._changed(_call(store.remove_from_set, self.cfg, set_name, path)))

    @Slot(str, str, result=str)
    def setFavSet(self, name, paths_json):
        paths = json.loads(paths_json) if paths_json else []
        return _j(self._changed(_call(store.set_fav_set, self.cfg, name, paths)))

    @Slot(str, str, result=str)
    def addToSet(self, set_name, path):
        return _j(self._changed(_call(store.add_to_set, self.cfg, set_name, path)))

    # ============ 数据层：智能文件夹 / 查询 ============
    @Slot(str, str, str, str, str, result=str)
    def saveSmart(self, name, scope, query, sid, group=""):
        return _j(self._changed(_call(store.save_smart, self.cfg, name, scope, query,
                                      sid or None, group)))

    @Slot(str, result=str)
    def deleteSmart(self, sid):
        return _j(self._changed(_call(store.delete_smart, self.cfg, sid)))

    # ============ 侧栏条目扩展元数据（描述/颜色/智能条件组） ============
    @Slot(str, str, result=str)
    def setItemMeta(self, key, meta_json):
        """写入一项元数据。meta_json 为 JSON 对象字符串，传 '{}' 表示删除该键。
        key 约定：favSets:<name> / smart:<id> / link:<id> / tag:<name>。"""
        try:
            meta = json.loads(meta_json) if meta_json else {}
        except Exception:
            return _j({"ok": False, "error": "元数据 JSON 无效"})
        return _j(self._changed(_call(store.set_item_meta, self.cfg, key, meta)))

    @Slot(str, result=str)
    def removeItemMeta(self, key):
        return _j(self._changed(_call(store.remove_item_meta, self.cfg, key)))

    @Slot(str, result=str)
    def parseQuery(self, text):
        """查询语法帮助：返回 {empty, is_never}，前端据此提示。"""
        try:
            _, info = store.parse_query(text)
            return _j({"ok": True, **info})
        except Exception as exc:
            return _j({"ok": False, "error": str(exc)})

    @Slot(str, str, str, result=str)
    def runQuery(self, query, scopes_json, tags_json):
        """执行智能查询：scopes 为目录列表，递归扫描（后台线程）。"""
        return self.runQueryEx(query, scopes_json, tags_json, '{"recursive":true,"dirs":false}')

    @Slot(str, str, str, str, result=str)
    def runQueryEx(self, query, scopes_json, tags_json, options_json):
        """强化查询：options={recursive,dirs,hidden,max}。
        recursive=false 时只扫描 scope 顶层；dirs=true 时目录也作为候选。"""
        scopes = json.loads(scopes_json) if scopes_json else []
        extra_tags = json.loads(tags_json) if tags_json else {}
        try:
            opt = json.loads(options_json) if options_json else {}
        except Exception:
            opt = {}
        if not isinstance(opt, dict):
            opt = {}
        recursive = opt.get("recursive", True) is not False
        include_dirs = opt.get("dirs", True) is not False
        show_hidden = bool(opt.get("hidden", False))
        try:
            MAX = max(1, min(20000, int(opt.get("max", 5000))))
        except Exception:
            MAX = 5000
        pred, info = store.parse_query(query)
        if info["empty"]:
            return _j({"ok": True, "entries": [], "truncated": False, "empty": True})

        def fn(is_cancelled, progress):
            found, truncated, done = [], False, 0

            def emit_entry(name, full, root, st, is_dir):
                nonlocal truncated
                ext = "" if is_dir else os.path.splitext(name)[1].lower().lstrip(".")
                info_obj = {"name": name, "path": full, "ext": ext,
                            "size": 0 if is_dir else st.st_size, "mtime": st.st_mtime,
                            "isDir": is_dir, "tags": extra_tags.get(full.lower(), [])}
                if pred(info_obj):
                    # 与 listDir 同口径：数值 size/mtime 供排序，sizeText/mtimeText 供展示
                    found.append({"name": name, "path": full, "dir": root,
                                  "isDir": is_dir, "ext": ext,
                                  "size": 0 if is_dir else st.st_size,
                                  "sizeText": "" if is_dir else core.fmt_size(st.st_size),
                                  "mtime": st.st_mtime,
                                  "mtimeText": core.mtime_text(st.st_mtime)})
                    if len(found) >= MAX:
                        truncated = True
                return len(found) < MAX

            for scope in scopes:
                if is_cancelled() or truncated:
                    break
                if not os.path.isdir(scope):
                    continue
                try:
                    entries = list(os.scandir(scope))
                except OSError:
                    continue
                # 顶层条目（可选是否递归）
                for ent in entries:
                    if is_cancelled() or truncated:
                        break
                    name = ent.name
                    if not show_hidden and name.startswith("."):
                        continue
                    try:
                        st = ent.stat(follow_symlinks=False)
                        is_dir = ent.is_dir(follow_symlinks=False)
                    except OSError:
                        continue
                    if is_dir and not include_dirs:
                        continue
                    if not emit_entry(name, ent.path, scope, st, is_dir):
                        break
                    done += 1
                if not recursive or truncated:
                    continue
                for root, dirs, files in os.walk(scope):
                    if is_cancelled() or truncated:
                        break
                    dirs[:] = [d for d in dirs
                               if not _is_reparse(os.path.join(root, d)) and (show_hidden or not d.startswith("."))]
                    for name in files:
                        if is_cancelled() or truncated:
                            break
                        if not show_hidden and name.startswith("."):
                            continue
                        full = os.path.join(root, name)
                        try:
                            st = os.stat(full, follow_symlinks=False)
                        except OSError:
                            continue
                        if not emit_entry(name, full, root, st, False):
                            break
                        done += 1
                        if done % 200 == 0:
                            progress(done, max(1, len(files)), name)
            return {"ok": True, "entries": found, "truncated": truncated}
        return _j({"ok": True, "jobId": self._start_job(fn), "async": True})

    # ============ 数据层：最近文档 ============
    @Slot(result=str)
    def recentDocs(self):
        return _j({"ok": True, "entries": list(reversed(self.cfg.get("recentFiles", [])))})

    @Slot(result=str)
    def clearRecent(self):
        config.clear_recent(self.cfg, persist=True)
        self.storeChanged.emit()
        return _j({"ok": True})

    @Slot(str, result=str)
    def removeRecent(self, path):
        changed = config.remove_recent(self.cfg, path, persist=True)
        if changed:
            self.storeChanged.emit()
        return _j({"ok": True, "changed": changed})

    # ============ 数据层：体检 / 导入导出 ============
    @Slot(result=str)
    def healthCheck(self):
        return _j({"ok": True, "issues": _call(store.health_check, self.cfg)})

    @Slot(str, result=str)
    def cleanHealth(self, selections_json):
        selections = json.loads(selections_json) if selections_json else []
        return _j(self._changed(_call(store.clean_health, self.cfg, selections)))

    @Slot(str, result=str)
    def exportSnapshot(self, path):
        err = _write_json(path, store.export_snapshot(self.cfg))
        return _j({"ok": err is None, "error": err or ""})

    @Slot(str, str, result=str)
    def exportHandbook(self, path, fmt):
        """导出目录手册：md / html 单文件。"""
        try:
            from . import exportdoc
            text = exportdoc.build_html(self.cfg) if fmt == "html" else exportdoc.build_markdown(self.cfg)
            err = _write_text(path, text)
            return _j({"ok": err is None, "error": err or ""})
        except Exception as exc:
            return _j({"ok": False, "error": str(exc)})

    @Slot(str, str, result=str)
    def importSnapshot(self, path, mode):
        try:
            raw, err = _read_json(path)
            if err is not None:
                return _j({"ok": False, "error": "读取失败：" + err})
            payload = raw
            if isinstance(payload, dict) and "data" not in payload and isinstance(payload.get("app"), str) is False:
                payload = {"app": "filemap", "data": payload}
            r = store.import_snapshot(self.cfg, payload, mode or "merge")
            if r.get("ok"):
                self.storeChanged.emit()
            return _j(r)
        except Exception as exc:
            return _j({"ok": False, "error": str(exc)})

    # ============ 数据层：配置扩展 ============
    @Slot(str, result=str)
    def setFontScale(self, value):
        scale = config.set_font_scale(self.cfg, value, persist=True)
        return _j({"ok": True, "scale": scale})

    @Slot(str, str)
    def setUiPref(self, key, value):
        """保存 UI 偏好（如 sidebarView=dir/fav）到 cfg['ui']。"""
        ui = self.cfg.setdefault("ui", {})
        ui[key] = value
        config.save(self.cfg)

    @Slot(result=str)
    def getWarnings(self):
        return _j({"ok": True, "warnings": config.get_warnings()})

    # ============ 撤销 / 重做 ============
    def _emit_undo_state(self):
        self.undoStateChanged.emit(_j(self.undo_mgr.state()))

    @Slot(result=str)
    def undoState(self):
        return _j(self.undo_mgr.state())

    @Slot(result=str)
    def operationHistory(self):
        """最近文件操作流水（供底部「操作记录」Tab）。"""
        return _j(self.undo_mgr.history())

    @Slot(result=str)
    def doUndo(self):
        entry = self.undo_mgr.undo_entry()
        if entry is None:
            return _j({"ok": False, "error": "没有可撤销的操作"})
        try:
            ok, msg = self.undo_exec.undo(entry)
        except Exception as exc:
            ok, msg = False, str(exc)
            self.undo_mgr.push_undo_back(entry)
        if ok:
            self.undo_mgr.push_redo(entry)
        else:
            self.undo_mgr.push_undo_back(entry)
        self.directoryChanged.emit("*")
        self.storeChanged.emit()
        self._emit_undo_state()
        return _j({"ok": ok, "message": msg, "partial": not ok})

    @Slot(result=str)
    def doRedo(self):
        entry = self.undo_mgr.redo_entry()
        if entry is None:
            return _j({"ok": False, "error": "没有可重做的操作"})
        try:
            ok, msg = self.undo_exec.redo(entry)
        except Exception as exc:
            ok, msg = False, str(exc)
            self.undo_mgr.push_redo(entry)
        if ok:
            self.undo_mgr.push(entry)
        else:
            self.undo_mgr.push_redo(entry)
        self.directoryChanged.emit("*")
        self.storeChanged.emit()
        self._emit_undo_state()
        return _j({"ok": ok, "message": msg, "partial": not ok})

    # ============ 新建多类型文件 ============
    @Slot(str, str, str, result=str)
    def newFile(self, parent, type_ext, spec_json=""):
        """在 parent 新建文件。type_ext 为扩展名；spec_json 可选，携带
        {label, ext, template}（template 为 base64 文本，来自系统 ShellNew 模板）。
        未传 spec 时退回配置里的 newFileTypes。命名沿用「新建<类型>.<ext>」，
        重名补 (2)/(3)，建完写入撤销栈并广播目录变化。"""
        import base64
        parent = os.path.abspath(os.path.expanduser(parent))
        spec = None
        if spec_json:
            try:
                spec = json.loads(spec_json)
            except Exception:
                spec = None
        tpl = ""
        label = ""
        ext = str(type_ext or "").lstrip(".")
        if isinstance(spec, dict):
            label = str(spec.get("label") or "").strip()
            ext = str(spec.get("ext") or ext).lstrip(".")
            tpl = spec.get("template", "")
            if isinstance(tpl, str):
                try:
                    tpl = base64.b64decode(tpl) if tpl else b""
                except Exception:
                    tpl = tpl.encode("utf-8")
        else:
            for ft in self.cfg.get("newFileTypes", []):
                if str(ft.get("ext", "")).lower().lstrip(".") == ext.lower():
                    tpl = ft.get("template", ""); label = ft.get("label", ""); break
        label = label or (ext.upper() + " 文件" if ext else "文件")
        stem = label if label.startswith("新建") else "新建" + label
        stem = stem.replace("/", "_").replace("\\", "_")
        base = stem + ("." + ext if ext else "")
        target = core.unique_dst(os.path.join(parent, base))
        try:
            content = tpl if isinstance(tpl, bytes) else str(tpl).encode("utf-8")
            # 内容统一写成字节：系统 ShellNew 模板是二进制，配置模板是 UTF-8 文本。
            # bytes 模式不接受 newline 参数，注意不要传。
            with open(target, "xb") as fh:
                fh.write(content)
            self.undo_mgr.push(undo.UndoEntry(
                undo.TOUCH, "新建文件", {"items": [{"path": target, "content": content}]}))
            self.directoryChanged.emit(parent)
            self._emit_undo_state()
            return _j({"ok": True, "path": target})
        except Exception as exc:
            return _j({"ok": False, "error": str(exc)})

    @Slot(result=str)
    def newFileTypes(self):
        """新建文件子菜单的数据源：配置类型在前，追加 Windows 系统右键 ShellNew
        注册类型（按小写扩展名去重）。模板统一 base64 编码，安全跨 js_api 桥传输。"""
        import base64
        out, seen = [], set()
        for ft in self.cfg.get("newFileTypes", []):
            if not isinstance(ft, dict):
                continue
            ext = str(ft.get("ext") or "").strip().lstrip(".")
            label = str(ft.get("label") or "").strip()
            if not ext or not label:
                continue
            tpl = ft.get("template", "")
            try:
                b64 = base64.b64encode(
                    tpl if isinstance(tpl, bytes) else str(tpl).encode("utf-8")
                ).decode("ascii")
            except Exception:
                b64 = ""
            out.append({"label": label, "ext": ext, "template": b64, "system": False})
            seen.add(ext.lower())
        if self.cfg.get("syncSystemNew", True):
            try:
                for label, ext, tpl in shellnew.discover_types():
                    ext = str(ext).strip().lstrip(".")
                    if not ext or ext.lower() in seen:
                        continue
                    seen.add(ext.lower())
                    try:
                        b64 = base64.b64encode(
                            tpl if isinstance(tpl, bytes) else str(tpl).encode("utf-8")
                        ).decode("ascii")
                    except Exception:
                        b64 = ""
                    out.append({"label": label, "ext": ext, "template": b64, "system": True})
            except Exception:
                pass
        return _j(out)

    # ============ 批量重命名（预览 + 环检测） ============
    @Slot(str, result=str)
    def previewBatchRename(self, pairs_json):
        """pairs: [[old_path, new_name], ...]。预览每条 old->new 及冲突/环检测。"""
        pairs = json.loads(pairs_json) if pairs_json else []
        plan, errors = [], []
        name_map = {}   # 原 basename(lower) -> 新 basename
        for old, new_name in pairs:
            parent = os.path.dirname(os.path.abspath(old))
            new_path = os.path.join(parent, str(new_name))
            plan.append({"old": old, "new": new_path,
                         "exists": os.path.lexists(new_path) and norm_lower(new_path) != norm_lower(old)})
            name_map[os.path.basename(old).lower()] = str(new_name).lower()
        # 大小写不敏感互撞
        seen = {}
        for item in plan:
            key = norm_lower(item["new"])
            if key in seen:
                errors.append("目标重名：%s" % os.path.basename(item["new"]))
            seen[key] = True
        # 环检测：A->B 且 B->C 形成环
        for old, new_name in pairs:
            chain, cur = set(), str(new_name).lower()
            steps = 0
            while cur in name_map and steps < 64:
                if cur in chain:
                    errors.append("改名形成环：%s" % new_name)
                    break
                chain.add(cur)
                cur = name_map[cur]
                steps += 1
        return _j({"ok": not errors, "plan": plan, "errors": errors})

    @Slot(str, result=str)
    def applyBatchRename(self, pairs_json):
        """按正确顺序执行批量重命名（依赖链逆序），形成环时拒绝。"""
        pairs = json.loads(pairs_json) if pairs_json else []
        pv = json.loads(self.previewBatchRename(pairs_json))
        if not pv.get("ok"):
            return _j({"ok": False, "error": "；".join(pv.get("errors", []))})
        # 临时名两段式，避免中间态碰撞
        applied, errors = [], []
        tmp_prefix = "__fmrename_%d__" % (os.getpid())
        staged = []
        for i, (old, new_name) in enumerate(pairs):
            parent = os.path.dirname(os.path.abspath(old))
            new_path = os.path.join(parent, str(new_name))
            tmp = os.path.join(parent, tmp_prefix + str(i))
            try:
                if not os.path.lexists(old):
                    errors.append("源不存在：%s" % os.path.basename(old)); continue
                os.rename(old, tmp)
                staged.append((tmp, new_path, old))
            except Exception as exc:
                errors.append(str(exc))
        undo_pairs = []
        for tmp, new_path, old in staged:
            try:
                if os.path.lexists(new_path):
                    # 预览已排除外部碰撞；此处仅处理自己人碰撞兜底
                    pass
                os.rename(tmp, new_path)
                undo_pairs.append((old, new_path))
            except Exception as exc:
                errors.append(str(exc))
                try: os.rename(tmp, old)
                except Exception: pass
        if undo_pairs:
            store.apply_path_changes(self.cfg, {o: n for o, n in undo_pairs})
            self.undo_mgr.push(undo.UndoEntry(undo.RENAME, "批量重命名",
                                              {"pairs": undo_pairs}))
            self.storeChanged.emit()
            self._emit_undo_state()
        parents = set(os.path.dirname(o) for o, _ in undo_pairs)
        for par in parents:
            self.directoryChanged.emit(par)
        return _j({"ok": not errors, "errors": errors, "count": len(undo_pairs)})

    @Slot()
    def setOnboardingSeen(self):
        self.cfg["onboardingSeen"] = True
        config.save(self.cfg)

    # ============ 底部命令行 ============
    def _cd_command(self, line, cur):
        """解析 cd 路径；返回结构化结果或 None（非 cd 命令）。"""
        m = __import__("re").match(r"(?i)^cd\s+(.+)$", line)
        if not m:
            return None
        arg = os.path.expandvars(os.path.expanduser(m.group(1).strip().strip('"')))
        target = arg if os.path.isabs(arg) else os.path.join(cur, arg)
        target = os.path.abspath(target)
        if not os.path.isdir(target):
            return {"ok": False, "error": "目录不存在：" + target}
        self._cmd_cwd_val = target
        return {"ok": True, "kind": "cd", "dir": target}

    @Slot(str, result=str)
    def startCommand(self, line):
        """异步提交命令：cd 同步切目录；其他命令立即返回 jobId，输出/状态经信号流式推送。"""
        line = str(line or "").strip()
        if not line:
            return _j({"ok": False, "error": "空命令"})
        cur = os.path.abspath(self._cmd_cwd())
        cd = self._cd_command(line, cur)
        if cd is not None:
            return _j(cd)
        return _j(self.cmd_runner.start(line, cur))

    @Slot(str, result=str)
    def cancelCommand(self, jobId):
        """终止在途命令及其进程树。"""
        return _j(self.cmd_runner.cancel(jobId))

    # ============ 底部 Console：本地交互终端（方案 C） ============
    @Slot(str, int, int, str, result=str)
    def startTerminal(self, cwd, cols, rows, shell):
        """按 Tab 懒启动：仅进入 Console Tab 时调用，启动常驻 shell 并立即返回。"""
        pref = shell or self.cfg.get("ui", {}).get("consoleShell", "gitbash")
        self.pty_term.shell_preference = pref
        return _j(self.pty_term.start(cwd, max(20, int(cols or 120)),
                                      max(5, int(rows or 30)), shell=pref))

    @Slot(str, result=str)
    def sendTerminal(self, data):
        return _j(self.pty_term.send(data))

    @Slot(int, int, result=str)
    def resizeTerminal(self, cols, rows):
        return _j(self.pty_term.resize(max(20, int(cols)), max(5, int(rows))))

    @Slot(result=str)
    def interruptTerminal(self):
        return _j(self.pty_term.interrupt())

    @Slot(result=str)
    def closeTerminal(self):
        """主动关闭终端并释放 shell 进程与会话内存。"""
        return _j(self.pty_term.close("closed"))

    @Slot(result=str)
    def terminalState(self):
        return _j(self.pty_term.state_info())

    @Slot(result=str)
    def terminalPull(self):
        """前端按帧拉取终端输出并合并；返回 JSON {"sid":..., "data": b64} 或 {}。"""
        with self._term_out_lock:
            items = list(self._term_out)
            self._term_out.clear()
        if not items:
            return _j({})
        sid = items[-1][0]
        raw = bytearray()
        for s, b64 in items:
            if s == sid:
                try:
                    raw.extend(base64.b64decode(b64))
                except Exception:
                    pass
        return _j({"sid": sid, "data": base64.b64encode(bytes(raw)).decode("ascii")})

    @Slot(str, result=str)
    def runCommand(self, line):
        """同步命令兼容入口（离线/脚本调用）；前端底部 Console 使用 startCommand。"""
        line = str(line or "").strip()
        if not line:
            return _j({"ok": False, "error": "空命令"})
        cur = os.path.abspath(self._cmd_cwd())
        cd = self._cd_command(line, cur)
        if cd is not None:
            return _j(cd)
        # 其他命令：subprocess 在命令行目录执行。
        # Windows 控制台默认按 GBK(cp936) 输出，不能强制 utf-8 解码，否则中文全变 replacement
        # 字符（弹窗里看到的一串菱形）。按原始字节捕获，依次尝试 utf-8 / gbk / 本地编码。
        try:
            import subprocess
            proc = subprocess.run(line, shell=True, cwd=cur, capture_output=True, timeout=120)
            return _j({"ok": proc.returncode == 0, "kind": "cmd",
                       "stdout": _decode_cmd_bytes(proc.stdout)[-4000:],
                       "stderr": _decode_cmd_bytes(proc.stderr)[-4000:],
                       "code": proc.returncode})
        except Exception as exc:
            return _j({"ok": False, "error": str(exc)})

    def _cmd_cwd(self):
        return getattr(self, "_cmd_cwd_val", os.path.expanduser("~"))

    @Slot(str)
    def setCmdCwd(self, path):
        p = os.path.abspath(os.path.expanduser(path))
        if os.path.isdir(p):
            self._cmd_cwd_val = p

    @Slot(str, result=str)
    def openTerminal(self, path):
        """在此处打开终端：优先 Windows Terminal，其次 cmd/PowerShell，工作目录直接设为 path。"""
        path = os.path.abspath(os.path.expanduser(path))
        if not os.path.isdir(path):
            return _j({"ok": False, "error": "目录不存在"})
        try:
            if os.name == "nt":
                wt = _which("wt.exe")
                if wt:
                    import subprocess
                    subprocess.Popen([wt, "-d", path], shell=False)
                    return _j({"ok": True})
                ps = _which("powershell.exe")
                if ps:
                    import subprocess
                    subprocess.Popen([ps, "-WorkingDirectory", path], shell=False)
                    return _j({"ok": True})
                import subprocess
                subprocess.Popen(["cmd.exe", "/K", "cd /D", path], shell=False)
                return _j({"ok": True})
            elif os.name == "darwin":
                import subprocess
                subprocess.Popen(["open", "-a", "Terminal", path], shell=False)
                return _j({"ok": True})
            else:
                for term in ("gnome-terminal", "xfce4-terminal", "konsole", "xterm"):
                    exe = _which(term)
                    if exe:
                        import subprocess
                        subprocess.Popen([exe, "--working-directory=" + path], shell=False)
                        return _j({"ok": True})
                os.startfile(path) if hasattr(os, "startfile") else None
                return _j({"ok": False, "error": "无可用终端，已打开目录"})
        except Exception as exc:
            return _j({"ok": False, "error": str(exc)})


def norm_lower(p):
    return os.path.normcase(os.path.normpath(os.path.abspath(str(p))))


def as_int_local(value, default, high=None):
    try:
        n = int(value)
        if high is not None:
            n = max(0, min(n, high))
        return n
    except (TypeError, ValueError):
        return default


def _which(name):
    import shutil
    return shutil.which(name)


def _is_reparse(path):
    try:
        st = os.stat(path, follow_symlinks=False)
        import stat
        if stat.S_ISLNK(st.st_mode):
            return True
        return bool(os.name == "nt" and getattr(st, "st_file_attributes", 0) & 0x400)
    except OSError:
        return False


def _write_json(path, payload):
    import tempfile
    from pathlib import Path
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=p.name + ".", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, p)
        return None
    except Exception as exc:
        return str(exc)


def _read_json(path):
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            return json.load(fh), None
    except Exception as exc:
        return None, str(exc)


def _write_text(path, text):
    try:
        from .common.atomic import atomic_write_text
    except ImportError:
        from common.atomic import atomic_write_text
    return atomic_write_text(path, text)
