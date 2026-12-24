# -*- coding: utf-8 -*-
"""filemap 主窗口：pywebview (WebView2) 承载本地 HTML UI + js_api 桥接。

纯本地：无网络服务、无鉴权、无远程能力；界面资源全部本地 file:// 加载。

Windows 强制 WebView2：
- 启动前检测 Runtime（注册表 + 目录双保险），缺失则原生提示并退出；
- gui='edgechromium' 强制 WebView2，绝不回退 MSHTML/IE 内核。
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
                         "assets", "filemap.ico")

# 信号 → 前端全局回调名（前端 app.js 暴露 __fmEmit）
# 显式返回布尔值供后端判断推送是否送达（页面未就绪时返回 false，下轮重试）
_JS_EMIT = "(function(){ if (!window.__fmEmit) return false; window.__fmEmit(%s, %s); return true; })()"
# 共享前端底座入口：用于把 pywebview 内置 HTTP 服务的根目录撑到 app/lib。
_SHARED_CSS = os.path.join(os.path.dirname(os.path.dirname(_UI_DIR)), "ui-common", "theme.css")


def _start_local_server():
    """预启动 pywebview HTTP 服务，把服务根目录固定到 app/lib。

    pywebview 6.x 对本地路径会自动起 HTTP 服务；若只给 index.html，服务根
    目录会被压到 ui/，HTML 里的 ``../../ui-common/theme.css`` 就越界 404，
    页面退化成无样式裸 HTML。这里额外把 ui-common/theme.css 一并交给服务，
    让 commonpath 落在 app/lib。WebView2 的 js_api 桥仍走
    ``window.chrome.webview.postMessage``，不依赖 HTTP 端点。
    """
    if webview.http.global_server is not None:
        return
    webview.http.start_global_server(urls=[_INDEX, _SHARED_CSS])


def _index_url():
    """返回 index.html 的 HTTP URL（正斜杠）。

    pywebview ``_resolve_url()`` 用 ``os.path.relpath`` 拼 URL，Windows 上留下
    反斜杠，Chromium 会编码成 ``%5C``。此时浏览器把该 URL 当成服务根目录下
    的单个文件，HTML 里的相对路径 ``style.css`` 解析成 ``/style.css``（404），
    只有带有 ``../`` 的共享资源碰巧命中，于是页面 JS 正常、专属样式全丢。
    直接给出正斜杠 URL 可让所有相对路径按目录正确解析。
    """
    server = webview.http.global_server
    if server is None:
        return _INDEX
    rel = os.path.relpath(_INDEX, server.common_path).replace(os.sep, "/")
    return server.address + rel


def _enable_dpi_awareness():
    """声明进程为 Per-Monitor DPI Awareness V2，消除高分屏位图缩放导致的字体发虚。

    pywebview 的 edgechromium 后端基于 WinForms，默认不带 DPI 感知清单；在
    200% 等缩放下 Windows 会把整个窗口当位图放大，文字先按 96 DPI 栅格化再被
    拉伸，就会出现锯齿/断续/发虚。
    必须在任何窗口/WinForms 初始化之前调用；只调一次。
    """
    if os.name != "nt":
        return
    try:
        import ctypes
        user32 = ctypes.windll.user32
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)
        if hasattr(user32, "SetProcessDpiAwarenessContext"):
            if user32.SetProcessDpiAwarenessContext(PER_MONITOR_AWARE_V2):
                return
        # 老系统 fallback：SetProcessDpiAwareness(2)（shcore.dll）
        if hasattr(ctypes.windll.shcore, "SetProcessDpiAwareness"):
            ctypes.windll.shcore.SetProcessDpiAwareness(2)  # 2 = PER_MONITOR_AWARE
        else:
            ctypes.windll.user32.SetProcessDPIAware()       # 最后兜底：系统级感知
    except Exception:
        # 已设置过或 API 不可用都会走到这里，静默即可
        pass


# 任务栏 AppID：注册表 IconUri + 进程 AppID 双注册，与窗口 HICON 一起决定
# 启动时显示产品图标还是 pythonw.exe 通用图标。
_APP_ID = "cobyg.desktools.filemap.v1"
try:
    from ..winapp import (register_app_id, notify_shell_association_changed,
                          set_process_app_id, install_webview_window_icon,
                          capture_window_geometry)
except ImportError:  # 以脚本方式直接导入时
    from winapp import (register_app_id, notify_shell_association_changed,
                        set_process_app_id, install_webview_window_icon,
                        capture_window_geometry)


def _register_app_identity():
    """首个窗口创建前完成进程 AppID + 注册表 IconUri 注册（失败静默）。"""
    if os.name != "nt":
        return
    try:
        register_app_id(_APP_ID, _APP_ICON, "FileMap")
        set_process_app_id(_APP_ID)
        notify_shell_association_changed()
    except Exception:
        pass


def _set_window_icon(window, title, late=False):
    """窗口创建后注入产品 HICON 并补刷任务栏 AppID；多时机重试确保首次抓取命中。"""
    if os.name != "nt" or not os.path.isfile(_APP_ICON):
        return
    try:
        install_webview_window_icon(window, _APP_ID, _APP_ICON, title, "FileMap")
    except Exception:
        pass


def _make_front_emit(window, api):
    """构造后端 → 前端推送函数：调用前端 __fmEmit(signalName, argsJson)。

    termData 走非阻塞队列 + 前端 terminalPull 按帧拉取：evaluate_js 在 WebView2
    后端是同步等待 JS 完成的，若在 ConPTY 读线程逐块调用会拖慢读线程、造成输出与
    光标卡顿；其余低频信号保持原有推送方式。
    """
    def emit(name, args):
        if api.closing:
            return False
        if name == "termData":
            return api.push_term_data(args)
        try:
            script = _JS_EMIT % (json.dumps(name), json.dumps(list(args), ensure_ascii=False))
            res = window.evaluate_js(script)
            return res is not False and res is not None
        except Exception:
            # 页面尚未就绪 / 正在关闭时推送失败属正常，返回 False 让轮询下轮重试
            return False
    return emit


def _make_dialog(window):
    """构造原生文件夹选择对话框（pywebview create_file_dialog）。"""
    def dialog(kind, **kw):
        if kind == "folder":
            return window.create_file_dialog(
                webview.FileDialog.FOLDER, directory=kw.get("directory", ""))
        return None
    return dialog


def main():
    # 必须在首次窗口创建前声明 DPI 感知（高分屏字体清晰度）
    _enable_dpi_awareness()

    # 启动前检测：无 WebView2 则原生提示引导处理，绝不主动安装
    if not webview2.ensure_or_exit():
        return 2

    # 首个窗口创建前注册进程 AppID + 注册表 IconUri，任务栏才不会归属到 pythonw
    _register_app_identity()

    # 必须先固定 HTTP 服务根目录，再创建窗口，否则共享 ui-common 资源 404
    _start_local_server()

    api = Api()

    WINDOW_TITLE = "FileMap — 文件管理"
    boot = api.cfg.get("window", {})
    width, height = boot.get("w", 1360), boot.get("h", 860)
    maximized = bool(boot.get("maximized"))
    pos_x, pos_y = boot.get("x"), boot.get("y")
    if not isinstance(pos_x, int) or not isinstance(pos_y, int):
        pos_x = pos_y = None

    def on_closing():
        # 最先置位：closing 运行在 WinForms STA UI 线程，后续 api.close() 会
        # 关闭 PTY/取消在途命令并发出 termClosed/cmdStatus；若这些信号走
        # window.evaluate_js（同步等 JS 回调回到同一 UI 线程）会永久死锁，
        # 导致「点关闭无响应」。置位后所有前端推送跳过，只做本地资源清理。
        api.mark_closing()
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
        min_size=(760, 480),
        text_select=True,
        # 不传 icon：当前 pywebview 的 create_window 无此参数，传了会 TypeError
        # 导致 pythonw 静默退出。产品图标由下方 WM_SETICON + AppID 注入完成。
    )
    window.events.closing += on_closing

    def _bind_native_drag_invoker():
        """WinForms STA UI 线程就绪后注入 UI 线程调度器，供原生 CF_HDROP 拖出使用。

        OLE DoDragDrop 必须运行在拥有前台窗口的 STA 线程上才能 SetCapture 接管
        用户按住的鼠标；后台线程调用会立刻结束拖放，表现为「拖不动」。
        before_show 在 winforms.create_window 的 STA 线程内触发，此处拿到的
        BrowserForm 正是前台窗口，BeginInvoke 可把 DoDragDrop 排到该线程。
        """
        try:
            import clr  # noqa: F401
            clr.AddReference("System.Windows.Forms")
            from System import Action
            from webview.platforms import winforms
            form = winforms.BrowserView.instances.get(window.uid)
            if form is None:
                return
            _ = form.Handle  # 确保原生句柄已创建，BeginInvoke 可用
            api.set_ui_invoker(lambda fn: form.BeginInvoke(Action(fn)))
        except Exception:
            pass

    window.events.before_show += _bind_native_drag_invoker

    # 桥接注入不依赖 loaded/shown 事件（edgechromium 下 loaded 不保证触发）：
    # create_window 已返回 window 对象，此处同步装配回调；前端 app.js 在
    # pywebviewready 后才调用 api，注入必然早于第一次业务调用。
    api.set_front_emit(_make_front_emit(window, api))
    api.set_dialog(_make_dialog(window))

    # 窗口图标：WinForms 句柄要等 start() 建好 Form 才有；shown 事件 + 多个
    # 定时补刷覆盖事件不触发/Explorer 异步缓存的情况（全部幂等、失败静默）。
    try:
        window.events.shown += lambda: _set_window_icon(window, WINDOW_TITLE)
    except Exception:
        pass
    for delay in (0.4, 1.2, 3.0):
        t = threading.Timer(delay, lambda: _set_window_icon(window, WINDOW_TITLE,
                                                            late=True))
        t.daemon = True   # 关闭窗口时不让补刷图标的定时器拖住进程退出
        t.start()

    # 强制 WebView2：gui='edgechromium' 不回退 MSHTML/IE 内核
    webview.start(gui="edgechromium", debug=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
