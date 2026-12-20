# -*- coding: utf-8 -*-
"""SSHMap 主窗口：pywebview (WebView2) 承载本地 HTML UI + js_api 桥接。

纯本地：无网络服务、无鉴权、无远程能力；界面资源全部本地加载。

Windows 强制 WebView2：
- 启动前检测 Runtime（注册表 + 目录双保险），缺失则原生提示并退出；
- gui='edgechromium' 强制 WebView2，绝不回退 MSHTML/IE 内核。

旧 PySide6 版 UI 已备份到 pytool/backup/sshmap_qt_baseline/；后端纯数据层
（common/config/exportdoc）与会话层（terminal）逐步复用。
"""
import json
import os
import sys
import threading

import webview

from .api import Api
from . import webview2

_UI_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui")
_INDEX = os.path.join(_UI_DIR, "index.html")
_APP_ICON = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "assets", "sshmap.ico")

# 后端 → 前端推送：调用前端全局回调 window.__smEmit(signalName, argsJson)
_JS_EMIT = "window.__smEmit && window.__smEmit(%s, %s)"
# 共享前端底座入口：把 pywebview HTTP 服务根目录撑到 app/lib
_SHARED_CSS = os.path.join(os.path.dirname(os.path.dirname(_UI_DIR)), "ui-common", "theme.css")
_SHARED_JS = os.path.join(os.path.dirname(os.path.dirname(_UI_DIR)), "ui-common", "ui.js")

_APP_ID = "cobyg.desktools.sshmap.v1"
try:
    from ..winapp import (register_app_id, notify_shell_association_changed,
                          set_process_app_id, install_webview_window_icon,
                          capture_window_geometry)
except ImportError:  # 顶层 sshmap 导入路径
    from winapp import (register_app_id, notify_shell_association_changed,
                        set_process_app_id, install_webview_window_icon,
                        capture_window_geometry)


def _start_local_server():
    """预启动 pywebview HTTP 服务，把服务根目录固定到 app/lib。

    与 CommandMap / FileMap 同理：把 index.html 与两份共享资源一并交给服务，
    让 commonpath 落在 app/lib，HTML 里的 ../../ui-common/ 相对路径才不越界 404。
    """
    if webview.http.global_server is not None:
        return
    webview.http.start_global_server(urls=[_INDEX, _SHARED_CSS, _SHARED_JS])


def _index_url():
    """返回 index.html 的 HTTP URL（正斜杠），保证相对路径按目录正确解析。"""
    server = webview.http.global_server
    if server is None:
        return _INDEX
    rel = os.path.relpath(_INDEX, server.common_path).replace(os.sep, "/")
    return server.address + rel


def _enable_dpi_awareness():
    """Per-Monitor DPI Awareness V2，消除高分屏字体发虚（仅一次）。"""
    if os.name != "nt":
        return
    try:
        import ctypes
        user32 = ctypes.windll.user32
        PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)
        if hasattr(user32, "SetProcessDpiAwarenessContext"):
            if user32.SetProcessDpiAwarenessContext(PER_MONITOR_AWARE_V2):
                return
        if hasattr(ctypes.windll.shcore, "SetProcessDpiAwareness"):
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        else:
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def _register_app_identity():
    if os.name != "nt":
        return
    try:
        register_app_id(_APP_ID, _APP_ICON, "SSHMap")
        set_process_app_id(_APP_ID)
        notify_shell_association_changed()
    except Exception:
        pass


def _set_window_icon(window, title, late=False):
    if os.name != "nt" or not os.path.isfile(_APP_ICON):
        return
    try:
        install_webview_window_icon(window, _APP_ID, _APP_ICON, title, "SSHMap")
    except Exception:
        pass


def _make_front_emit(window):
    def emit(name, args):
        try:
            script = _JS_EMIT % (json.dumps(name), json.dumps(list(args), ensure_ascii=False))
            window.evaluate_js(script)
        except Exception:
            # 页面尚未就绪 / 正在关闭时推送失败属正常
            pass
    return emit


def _make_dialog(window):
    """原生文件/文件夹选择对话框（pywebview create_file_dialog）。"""
    def dialog(kind, **kw):
        directory = kw.get("directory", "") or None
        try:
            if kind == "folder":
                result = window.create_file_dialog(
                    webview.FileDialog.FOLDER, directory=directory)
            elif kind == "save":
                result = window.create_file_dialog(
                    webview.FileDialog.SAVE, directory=directory,
                    save_filename=kw.get("filename", "sshmap.json"))
            else:
                result = window.create_file_dialog(
                    webview.FileDialog.OPEN, directory=directory,
                    allow_multiple=False)
            if result:
                return result[0] if isinstance(result, (tuple, list)) else str(result)
        except Exception:
            pass
        return None
    return dialog


def main():
    _enable_dpi_awareness()
    if not webview2.ensure_or_exit():
        return 2
    _register_app_identity()
    _start_local_server()

    api = Api()
    WINDOW_TITLE = "SSHMap — SSH 控制台"
    boot = api.ui_layout
    width, height = boot.get("w", 1120), boot.get("h", 760)
    maximized = bool(boot.get("maximized", False))
    pos_x, pos_y = boot.get("x"), boot.get("y")
    if not isinstance(pos_x, int) or not isinstance(pos_y, int):
        pos_x = pos_y = None

    def on_closing():
        # 关闭时由原生窗口读取真实几何（含最大化/还原态尺寸/位置）落盘，
        # 下次启动用同一份状态恢复；失败时保留上次存档。
        try:
            api.save_window_geometry(capture_window_geometry(window))
        except Exception:
            pass
        api.close()

    window = webview.create_window(
        WINDOW_TITLE,
        url=_index_url(),
        js_api=api,
        width=width,
        height=height,
        x=pos_x,
        y=pos_y,
        maximized=maximized,
        min_size=(840, 540),
        text_select=True,
        # 不传 icon：create_window 无此参数，传了会 TypeError 导致静默退出；
        # 产品图标由 AppID + WM_SETICON 注入完成。
    )
    window.events.closing += on_closing

    # create_window 返回后同步装配桥，前端 pywebviewready 后才调用 api
    api.set_front_emit(_make_front_emit(window))
    api.set_dialog(_make_dialog(window))

    try:
        window.events.shown += lambda: _set_window_icon(window, WINDOW_TITLE)
    except Exception:
        pass
    for delay in (0.4, 1.2, 3.0):
        threading.Timer(delay, lambda: _set_window_icon(window, WINDOW_TITLE,
                                                        late=True)).start()

    webview.start(gui="edgechromium", debug=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
