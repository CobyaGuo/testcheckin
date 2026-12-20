# -*- coding: utf-8 -*-
"""CommandMap 的 pywebview 桥：前端 JS 调用 js_api 方法，后端用 Signal 推结果。

约定：所有返回给前端的数据都是 JSON 字符串；命令执行放到后台线程，
通过信号把输出/状态推回，前端不阻塞。

宿主为 pywebview（强制 WebView2）：
- 前端调用 window.pywebview.api.<method>(...)，返回 Promise；
- 后端推送走 window.evaluate_js 调前端全局回调 window.__cmEmit；
- 为兼容既有调用点，保留 @Slot 装饰器（no-op）与 Signal.emit/.connect 语义：
  connect 供本地测试订阅，emit 同时触发本地订阅 + 注入的前端回调。

数据层完全复用 Qt 版的纯 Python 模块：config / runner / common / exportdoc；
模块内不 import 任何 PySide6 / shiboken 符号。
"""
import base64
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

from . import config
from .runner import OutputDecoder, RUNNER_FLAG, prepare_script, python_exe
from .common import (
    ENTRY_SCRIPT, OUTPUT_LIMIT,
    _log_write, is_link_target, rotate_log_if_needed,
)
from .config import fmt_elapsed

# 注意：exportdoc / common.targets / common.fields 内部会触发 common/__init__.py
# 的 Qt 图标模块导入；这些能力只在对应方法用到时才惰性加载，避免 api 模块
# 在无 PySide6 的离线测试环境里被无关依赖拖垮（与 filemap 的惰性导入一致）。


def _open_target(target):
    try:
        from ..common.targets import open_target
    except ImportError:                   # 顶层 commandmap 导入路径
        from common.targets import open_target
    return open_target(target)


def _read_json_file(path):
    try:
        from ..common.fields import read_json_file
    except ImportError:
        from common.fields import read_json_file
    return read_json_file(path)


class Slot:
    """no-op 装饰器：保留 @Slot(...) 写法，pywebview 直接暴露公开方法。"""
    def __init__(self, *args, **kwargs):
        pass

    def __call__(self, func):
        return func


class Signal:
    """轻量信号：兼容 .connect(cb) 本地订阅与 .emit(*args) 推送。

    - .connect(cb)：本地回调列表（测试可用）；
    - .emit(*args)：先跑本地回调，再交给 Api._emit_to_front(name, args)
      由宿主注入到前端（未注入时静默，便于离线测试）。
    """
    _name = None

    def __set_name__(self, owner, name):
        self._name = name

    def __get__(self, obj, objtype=None):
        if obj is None:
            return self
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
            self._owner._emit_to_front(self._name, args)
        except Exception:
            pass


def _j(obj):
    return json.dumps(obj, ensure_ascii=False)


def _parse(value, default):
    """前端传入的 JSON 字符串 → Python 对象；已是对象则原样返回。"""
    if value is None:
        return default
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (ValueError, TypeError):
            return default
    return value


def _call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


class _Run:
    """一次命令执行的运行态（替代 Qt 版 RunState/QProcess）。"""

    def __init__(self, rid, cmd, skip_timeout):
        self.rid = rid
        self.cmd = dict(cmd)
        self.cid = cmd.get("id", "")
        self.alias = cmd.get("alias", "")
        self.proc = None
        self.pid = 0
        self.done = False
        self.stop_reason = None
        self.started = time.time()
        self.total_bytes = 0
        self.truncated = False
        self.decoders = {False: OutputDecoder(), True: OutputDecoder()}
        self.log_buffers = {False: "", True: ""}
        self.script_path = None
        self.using_runner = False
        self.timeout_sec = 0 if skip_timeout else int(cmd.get("timeoutSec") or 0)
        self.timeout_timer = None
        self.elapsed_timer = None
        self.threads = []
        self._lock = threading.Lock()

    def elapsed(self):
        return time.time() - self.started


class Api:
    # ---- 推给前端的信号 ----
    recordStarted = Signal()      # rid, cid, alias, pid
    recordOutput = Signal()       # rid, text, isError
    recordStatus = Signal()       # rid, key, text, detail, elapsed
    recordFinished = Signal()     # rid, cid, key, usage_json
    statusChanged = Signal()      # text, ms
    toast = Signal()              # message, level
    storeChanged = Signal()       # 数据中心变更

    def __init__(self, parent=None):
        self._front_emit = None
        self._dialog = None
        migration_note = config.migrate_config()
        self.commands, self.warnings, self.settings, self.usage = config.load_config(config.CONFIG_PATH)
        self.migration_note = migration_note or ""
        ui = self.settings.get("ui")
        self.ui_layout = dict(ui) if isinstance(ui, dict) else {}
        self._runs = {}             # rid -> _Run
        self._active_by_id = {}     # cid -> set(rid)
        self._lock = threading.RLock()

    # ---------------- 宿主注入 ----------------
    def set_front_emit(self, fn):
        self._front_emit = fn

    def set_dialog(self, fn):
        self._dialog = fn

    def _emit_to_front(self, name, args):
        if self._front_emit:
            self._front_emit(name, args)

    # ---------------- 配置 / 状态 ----------------
    @Slot(result=str)
    def bootstrap(self):
        theme = self.ui_layout.get("theme", "dark")
        if theme not in ("dark", "light"):
            theme = "dark"
        font_scale = self.ui_layout.get("fontScale", 0)
        try:
            font_scale = int(font_scale)
        except (TypeError, ValueError):
            font_scale = 0
        nav = self.settings.get("nav") if isinstance(self.settings.get("nav"), dict) else {}
        return _j({
            "commands": self.commands,
            "settings": self.settings,
            "usage": self.usage,
            "warnings": list(self.warnings),
            "migrationNote": self.migration_note,
            "ui": {
                "theme": theme,
                "fontScale": font_scale,
                "splitter": self.ui_layout.get("splitter", []),
                "splitterRatio": self.ui_layout.get("splitterRatio", []),
                "maximized": bool(self.ui_layout.get("maximized")),
                "nav": nav,
                "tagExpanded": bool(self.ui_layout.get("tagExpanded", False)),
                "treeExpanded": self.ui_layout.get("treeExpanded", {}),
            },
            "configPath": str(config.CONFIG_PATH),
        })

    @Slot(result=str)
    def newId(self):
        return _j({"id": config.unique_id(self.commands)})

    @Slot(str, str, str, result=str)
    def persistState(self, commands_json, settings_json, usage_json):
        """前端在任何内存变更后调用：整体原子落盘，后端同步内存态。"""
        commands = _parse(commands_json, None)
        settings = _parse(settings_json, {})
        usage = _parse(usage_json, {})
        if not isinstance(commands, list):
            return _j({"ok": False, "error": "commands 不是数组"})
        if not isinstance(settings, dict):
            settings = {}
        if not isinstance(usage, dict):
            usage = {}
        with self._lock:
            # 窗口几何（w/h/x/y/maximized）由原生窗口在关闭时落盘，前端提交的
            # ui 不能覆盖；这里把后端已存的真实几何强制并回本次 settings。
            ui = settings.get("ui")
            ui = dict(ui) if isinstance(ui, dict) else {}
            for key in ("w", "h", "x", "y", "maximized"):
                if key in self.ui_layout:
                    ui[key] = self.ui_layout[key]
            settings["ui"] = ui
            self.commands = commands
            self.settings = settings
            self.usage = usage
            self.ui_layout = dict(ui)
            err = config.save_config(config.CONFIG_PATH, commands, settings, usage)
        if err:
            return _j({"ok": False, "error": err})
        return _j({"ok": True})

    @Slot(str, result=str)
    def setTheme(self, theme):
        if theme not in ("dark", "light"):
            return _j({"ok": False, "error": "主题无效"})
        self.ui_layout["theme"] = theme
        self.settings["ui"] = self.ui_layout
        config.save_config(config.CONFIG_PATH, self.commands, self.settings, self.usage)
        return _j({"ok": True})

    @Slot(int, result=str)
    def setFontScale(self, value):
        # 档位范围与 lib.common.access.clamp_font_scale 一致（-4 ~ +8），
        # 但这里内联实现，避免为一次夹紧而触发 common/__init__ 的 Qt 图标导入。
        try:
            scale = int(value)
        except (TypeError, ValueError):
            scale = 0
        scale = max(-4, min(8, scale))
        self.ui_layout["fontScale"] = scale
        self.settings["ui"] = self.ui_layout
        config.save_config(config.CONFIG_PATH, self.commands, self.settings, self.usage)
        return _j({"ok": {"scale": scale}})

    @Slot(str, result=str)
    def setSkipTimeout(self, value_json):
        skip = bool(_parse(value_json, False))
        self.settings["skipTimeout"] = skip
        config.save_config(config.CONFIG_PATH, self.commands, self.settings, self.usage)
        # 正在运行的命令立即生效：停掉超时定时器
        for run in list(self._runs.values()):
            if skip and run.timeout_timer is not None:
                run.timeout_timer.cancel()
                run.timeout_timer = None
        return _j({"ok": True})

    @Slot(str, str, result=str)
    def setWindowState(self, geom_json, ui_json):
        """前端保存布局：splitter / 比例 / 最大化 / 导航展开 / 选中 / filter。"""
        ui = _parse(ui_json, {})
        if isinstance(ui, dict):
            for key in ("splitter", "splitterRatio", "maximized", "minimized",
                        "nav", "tagExpanded", "treeExpanded"):
                if key in ui:
                    self.ui_layout[key] = ui[key]
            self.settings["ui"] = self.ui_layout
            config.save_config(config.CONFIG_PATH, self.commands, self.settings, self.usage)
        return _j({"ok": True})

    @Slot(result=str)
    def getWarnings(self):
        return _j({"warnings": list(self.warnings), "migrationNote": self.migration_note})

    # ---------------- 原生对话框 / 系统操作 ----------------
    @Slot(str, result=str)
    def browseFolder(self, start_path=""):
        if not self._dialog:
            return _j({"ok": False, "error": "无原生对话框"})
        return _j({"path": self._dialog("folder", directory=start_path) or ""})

    @Slot(str, result=str)
    def browseFile(self, kind="open", start_path=""):
        if not self._dialog:
            return _j({"ok": False, "error": "无原生对话框"})
        return _j({"path": self._dialog(kind, directory=start_path) or ""})

    @Slot(str, result=str)
    def openTarget(self, target):
        err = _open_target(target)
        return _j({"ok": not err, "error": err or ""})

    @Slot(result=str)
    def openLog(self):
        from .common import open_log_file
        err = open_log_file()
        return _j({"ok": not err, "error": err or ""})

    @Slot(str, result=str)
    def copyToClipboard(self, text):
        try:
            if os.name == "nt":
                import ctypes
                CF_UNICODETEXT = 13
                GMEM_MOVEABLE = 0x0002
                user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
                user32.OpenClipboard.argtypes = [ctypes.c_void_p]
                user32.OpenClipboard(None)
                user32.EmptyClipboard()
                data = str(text).encode("utf-16-le") + b"\x00\x00"
                handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
                ptr = kernel32.GlobalLock(handle)
                ctypes.memmove(ptr, data, len(data))
                kernel32.GlobalUnlock(handle)
                user32.SetClipboardData(CF_UNICODETEXT, handle)
                user32.CloseClipboard()
            return _j({"ok": True})
        except Exception as exc:
            return _j({"ok": False, "error": str(exc)})

    # ---------------- 配置快照导入 / 导出 ----------------
    @Slot(str, result=str)
    def exportConfig(self, path):
        err = config.save_config(path, self.commands, self.settings, self.usage)
        return _j({"ok": not err, "error": err or ""})

    @Slot(str, result=str)
    def exportDocument(self, path, fmt):
        try:
            from .exportdoc import render as render_doc
            text = render_doc(self.commands, self.settings, self.usage,
                              fmt=str(fmt or "md"))
            # 导出路径缺失扩展名时补齐
            if fmt in ("md", "html") and not path.lower().endswith("." + str(fmt)):
                path = path + "." + str(fmt)
            with open(path, "w", encoding="utf-8", newline="") as fh:
                fh.write(text)
            return _j({"ok": True, "path": path})
        except Exception as exc:
            return _j({"ok": False, "error": str(exc)})

    @Slot(str, str, result=str)
    def importConfig(self, path, mode):
        raw, err = _read_json_file(path)
        if err is not None:
            return _j({"ok": False, "error": "读取失败：%s" % err})
        error, bundle = config.validate_import_bundle(raw)
        if error:
            return _j({"ok": False, "error": error})
        commands, settings, usage = config.merge_import_bundle(
            (self.commands, self.settings, self.usage), bundle, mode)
        self.commands, self.settings, self.usage = commands, settings, usage
        ui = settings.get("ui")
        self.ui_layout = dict(ui) if isinstance(ui, dict) else {}
        save_err = config.save_config(config.CONFIG_PATH, commands, settings, usage)
        if save_err:
            return _j({"ok": False, "error": save_err})
        self.storeChanged.emit()
        return _j({"ok": True, "bootstrap": json.loads(self.bootstrap())})

    # ---------------- 命令执行 ----------------
    @Slot(str, result=str)
    def runCommand(self, cid):
        cmd = None
        with self._lock:
            for item in self.commands:
                if item.get("id") == cid:
                    cmd = dict(item)
                    break
        if cmd is None:
            return _j({"ok": False, "error": "命令不存在：%s" % cid})
        active = self._active_by_id.get(cid, set())
        if active and cmd.get("parallel") == "互斥":
            return _j({"ok": False, "error": "「%s」互斥：已有运行中的实例，不能重复启动" % cmd["alias"]})
        if not (cmd.get("body") or "").strip():
            return _j({"ok": False, "error": "命令体为空：%s" % cmd["alias"]})
        if is_link_target(cmd.get("body")) or cmd.get("type") == "open":
            target = cmd["body"].strip()
            err = _open_target(target)
            return _j({"ok": not err, "error": err or "", "link": True, "target": target})

        rid = uuid.uuid4().hex[:12]
        run = _Run(rid, cmd, bool(self.settings.get("skipTimeout")))
        with self._lock:
            self._runs[rid] = run
            self._active_by_id.setdefault(cid, set()).add(rid)
        self._log_start(run)
        self.recordStarted.emit(rid, cid, cmd.get("alias", ""), 0)
        threading.Thread(target=self._execute, args=(run,), daemon=True).start()
        note = (" · 第 %d 个实例" % len(active)) if active else ""
        self.statusChanged.emit("运行中：%s（PID 启动中）%s" % (cmd["alias"], note), 4000)
        return _j({"ok": True, "rid": rid, "cid": cid, "alias": cmd.get("alias", ""),
                   "instanceNote": note})

    @Slot(str, result=str)
    def stopCommand(self, rid):
        run = self._runs.get(rid)
        if run is None or run.done:
            return _j({"ok": False, "error": "任务已结束"})
        self._stop(run, "interrupted")
        return _j({"ok": True})

    @Slot(result=str)
    def runningIds(self):
        return _j({"rids": [r for r, s in self._runs.items() if not s.done]})

    # ---- 执行内部 ----
    def _execute(self, run):
        cmd = run.cmd
        typ = cmd.get("type", "shell")
        cwd = (cmd.get("cwd") or "").strip()
        effective_cwd = cwd if cwd and Path(cwd).is_dir() else ""
        if cwd and not effective_cwd:
            self.statusChanged.emit("工作目录不存在，已忽略：%s" % cwd, 4000)
        cmd_env = cmd.get("env") or {}
        # 注意：payload 里只放「覆盖表」，不放整份 os.environ——后者本机约 30KB，
        # base64 后接近 40KB 会超过 Windows 命令行长度上限（WinError 206）。
        # runner_main 自己会继承父环境再 update 覆盖表，语义等价且命令短。
        spec_env = {"PYTHONUNBUFFERED": "1"}
        for key, value in cmd_env.items():
            spec_env[str(key)] = str(value)
        env = dict(os.environ)
        env.update(spec_env)

        run_as_shell = typ == "shell" or (typ == "cmd" and os.name != "nt")
        if typ == "cmd" and os.name != "nt":
            self._feed(run, "提示：当前系统没有 cmd.exe，cmd 类型命令按 shell 解释；"
                            "Windows 批处理语法不可用。\n".encode("utf-8"), True)
        if not run_as_shell:
            try:
                run.script_path = prepare_script(cmd)
            except Exception as exc:
                self._feed(run, ("写入临时脚本失败：%s\n" % exc).encode("utf-8"), True)
                self._finish(run, "fail", "写入脚本失败", str(exc))
                return

        spec = {"cwd": effective_cwd, "env": spec_env}
        if os.name == "nt":
            if typ == "cmd":
                spec["cmdline"] = 'cmd.exe /c "%s"' % run.script_path
            elif typ == "shell":
                spec["argv"] = [shutil.which("bash") or shutil.which("sh") or "sh",
                                "-c", cmd["body"]]
            else:
                spec["argv"] = [python_exe(), "-u", run.script_path]
        else:
            if typ == "python":
                spec["argv"] = [python_exe(), "-u", run.script_path]
            else:
                spec["argv"] = [shutil.which("bash") or shutil.which("sh") or "sh",
                                "-c", cmd["body"]]
        payload = base64.b64encode(
            json.dumps(spec, ensure_ascii=False).encode("utf-8")).decode("ascii")

        pythonw = Path(sys.executable).with_name("pythonw.exe")
        try:
            if os.name == "nt" and pythonw.exists():
                run.using_runner = True
                argv = [str(pythonw), str(ENTRY_SCRIPT), RUNNER_FLAG, payload]
            else:
                argv = spec.get("argv") or ["cmd.exe", "/c", spec.get("cmdline", "")]
            run.proc = subprocess.Popen(
                argv, cwd=effective_cwd or None, env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
                if os.name == "nt" else 0,
            )
            run.pid = run.proc.pid or 0
        except Exception as exc:
            self._feed(run, ("启动失败：%s\n" % exc).encode("utf-8"), True)
            self._finish(run, "fail", "启动失败", str(exc))
            return
        self.recordStarted.emit(run.rid, run.cid, run.alias, run.pid)

        # 超时定时器
        if run.timeout_sec > 0:
            run.timeout_timer = threading.Timer(run.timeout_sec, self._on_timeout, args=(run,))
            run.timeout_timer.daemon = True
            run.timeout_timer.start()
        # 耗时刷新
        run.elapsed_timer = threading.Timer(1.0, self._tick_elapsed, args=(run,))
        run.elapsed_timer.daemon = True
        run.elapsed_timer.start()

        # 输出泵：stdout / stderr 各一线程
        for is_error, stream in ((False, run.proc.stdout), (True, run.proc.stderr)):
            t = threading.Thread(target=self._pump, args=(run, stream, is_error), daemon=True)
            run.threads.append(t)
            t.start()
        code = run.proc.wait()
        for t in run.threads:
            t.join(2)
        if run.done:
            return
        self._drain(run)
        for is_error in (False, True):
            tail = run.decoders[is_error].flush()
            if tail:
                self._log_output(run, tail, is_error)
                if not run.truncated:
                    self.recordOutput.emit(run.rid, tail, is_error)
        self._flush_log(run)
        if run.stop_reason == "interrupted":
            self._finish(run, "warn", "已中断", fmt_elapsed(run.elapsed()))
        elif run.stop_reason == "timeout":
            self._finish(run, "warn", "已超时", fmt_elapsed(run.elapsed()))
        elif code != 0:
            self._finish(run, "fail", "失败（退出码 %d）" % code, "退出码 %d" % code)
        else:
            self._finish(run, "success", "成功", fmt_elapsed(run.elapsed()))

    def _pump(self, run, stream, is_error):
        try:
            while True:
                # 关键：用 read1 而非 read。BufferedReader.read(n) 会阻塞到读满 n
                # 字节或 EOF，短输出（如 ping 每行几十字节）会一直憋在缓冲区，
                # 直到进程退出才一次性吐出——表现为「结束前看不到任何输出」。
                # read1(n) 单次底层读即有数据就返回，实现真正的流式输出。
                chunk = stream.read1(8192)
                if not chunk:
                    break
                if run.done:
                    break
                self._feed(run, chunk, is_error)
        except AttributeError:
            # 非 BufferedReader 流（测试桩等）没有 read1，退回 os.read
            try:
                import os as _os
                while True:
                    chunk = _os.read(stream.fileno(), 8192)
                    if not chunk or run.done:
                        break
                    self._feed(run, chunk, is_error)
            except Exception:
                pass
        except Exception:
            pass

    def _drain(self, run):
        for is_error, stream in ((False, run.proc.stdout), (True, run.proc.stderr)):
            try:
                data = stream.read()
                if data:
                    self._feed(run, data, is_error)
            except Exception:
                pass

    def _feed(self, run, data, is_error):
        if run.done or not data:
            return
        if isinstance(data, str):
            data = data.encode("utf-8")
        decoder = run.decoders[is_error]
        text = decoder.decode(data)
        if text:
            self._log_output(run, text, is_error)
        if run.truncated:
            return
        with run._lock:
            size = len(data)
            if run.total_bytes + size > OUTPUT_LIMIT:
                room = max(0, OUTPUT_LIMIT - run.total_bytes)
                shown = decoder.decode(data[:room]) if room else ""
                if shown:
                    self.recordOutput.emit(run.rid, shown, is_error)
                run.total_bytes = OUTPUT_LIMIT
                run.truncated = True
                self.recordOutput.emit(run.rid,
                                       "⚠ 单次运行输出超过 1MB，后续内容已截断（日志仍完整）\n",
                                       True)
            else:
                run.total_bytes += size
                if text:
                    self.recordOutput.emit(run.rid, text, is_error)

    def _stop(self, run, reason):
        if run.done:
            return
        run.stop_reason = reason
        if run.timeout_timer is not None:
            run.timeout_timer.cancel()
            run.timeout_timer = None
        proc = run.proc
        if proc is not None:
            # 先给 runner 代理发中断字节，让它杀掉整个进程树
            if run.using_runner:
                try:
                    proc.stdin.write(b"K")
                    proc.stdin.flush()
                except Exception:
                    pass
            for fn in (proc.terminate,):
                try:
                    fn()
                except Exception:
                    pass
            def kill():
                try:
                    if proc.poll() is None:
                        proc.kill()
                except Exception:
                    pass
            t = threading.Timer(2.5, kill)
            t.daemon = True
            t.start()
        self.statusChanged.emit(
            ("已请求中断：%s" if reason == "interrupted" else "已超时，正在终止：%s") % run.alias,
            4000)

    def _on_timeout(self, run):
        if run.done:
            return
        self._stop(run, "timeout")

    def _tick_elapsed(self, run):
        if run.done:
            return
        self.recordStatus.emit(run.rid, "running", "运行中", "", fmt_elapsed(run.elapsed()))
        run.elapsed_timer = threading.Timer(1.0, self._tick_elapsed, args=(run,))
        run.elapsed_timer.daemon = True
        run.elapsed_timer.start()

    def _finish(self, run, key, text, detail):
        if run.done:
            return
        run.done = True
        for timer in (run.timeout_timer, run.elapsed_timer):
            if timer is not None:
                try:
                    timer.cancel()
                except Exception:
                    pass
        # 成功即删临时脚本；失败/超时/中断保留供手工复跑
        if run.script_path:
            if key == "success":
                try:
                    os.unlink(run.script_path)
                except OSError:
                    pass
            else:
                note = "脚本已保留：%s" % run.script_path
                self.recordOutput.emit(run.rid, note + "\n", True)
        self._log_finish(run, text, key)
        elapsed = fmt_elapsed(run.elapsed())
        self.recordStatus.emit(run.rid, key, text, detail, elapsed)

        # 正常结束/失败/中断都累计一次使用；超时不计
        usage_changed = False
        if run.stop_reason in (None, "interrupted"):
            old = self.usage.get(run.cid)
            count = old.get("count", 0) + 1 if isinstance(old, dict) else 1
            self.usage[run.cid] = {"count": count, "last_ts": datetime.now().timestamp()}
            config.save_config(config.CONFIG_PATH, self.commands, self.settings, self.usage)
            usage_changed = True
        with self._lock:
            group = self._active_by_id.get(run.cid)
            if group is not None:
                group.discard(run.rid)
                if not group:
                    self._active_by_id.pop(run.cid, None)
        self.recordFinished.emit(run.rid, run.cid, key, _j(self.usage) if usage_changed else "")
        self.statusChanged.emit("%s：%s" % (text, run.alias), 4000)

    # ---- 执行日志 ----
    @staticmethod
    def _log_alias(run):
        return run.alias.replace("\r", " ").replace("\n", " ")

    def _log_start(self, run):
        head = "━━━ %s · %s · %s · 启动 ━━━\n" % (
            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            self._log_alias(run), run.cmd.get("type", "shell"))
        _log_write(head)

    def _log_output(self, run, text, is_error):
        buf = run.log_buffers[is_error] + text
        parts = buf.split("\n")
        run.log_buffers[is_error] = parts.pop()
        for line in parts:
            _log_write("[%s] %s%s\n" % (
                datetime.now().strftime("%H:%M:%S"),
                "[err]  " if is_error else "", line.rstrip("\r")))

    def _flush_log(self, run):
        for is_error in (False, True):
            rest = run.log_buffers[is_error]
            if rest:
                _log_write("[%s] %s%s\n" % (
                    datetime.now().strftime("%H:%M:%S"),
                    "[err]  " if is_error else "", rest.rstrip("\r")))
                run.log_buffers[is_error] = ""

    def _log_finish(self, run, text, key):
        self._flush_log(run)
        label = "退出码 0" if key == "success" else text
        tail = "━━━ %s · 结束 · %s · 耗时 %s ━━━\n" % (
            datetime.now().strftime("%Y-%m-%d %H:%M:%S"), label,
            fmt_elapsed(run.elapsed()))
        _log_write(tail, flush=True)
        rotate_log_if_needed()

    # ---------------- 杂项 ----------------
    @Slot(str, result=str)
    def log(self, message):
        _log_write(str(message) + "\n")
        return _j({"ok": True})

    def save_window_geometry(self, geometry):
        """宿主关闭时落盘原生窗口几何（w/h/x/y/maximized）。

        与前端 setWindowState 分开：前端只写 splitter/比例/展开态，窗口真实
        尺寸与最大化状态由原生窗口在关闭时读取，避免被 JS 视口尺寸覆盖。
        """
        if not isinstance(geometry, dict) or not geometry:
            return _j({"ok": False})
        try:
            for key in ("w", "h", "x", "y", "maximized"):
                if key in geometry:
                    self.ui_layout[key] = geometry[key]
            self.settings["ui"] = self.ui_layout
            config.save_config(config.CONFIG_PATH, self.commands,
                               self.settings, self.usage)
            return _j({"ok": True})
        except Exception:
            return _j({"ok": False})

    def close(self):
        """关闭时终止全部在跑的任务，避免留下孤儿进程。"""
        for run in list(self._runs.values()):
            if not run.done:
                self._stop(run, "interrupted")
        try:
            from .common import close_log
            close_log()
        except Exception:
            pass
