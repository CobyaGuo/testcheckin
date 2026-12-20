# -*- coding: utf-8 -*-
"""FileMap 启动入口：pywebview (WebView2) 版双栏文件管理器。

用法：pythonw FileMap.pyw（无黑框）或 python FileMap.pyw

Windows 强制 WebView2 Runtime：启动前检测，缺失则原生提示并退出，
绝不回退 MSHTML/IE，也绝不主动安装。
"""
import os
import sys

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_APP_DIR = os.path.join(_SCRIPT_DIR, "app")
if _APP_DIR not in sys.path:
    sys.path.insert(0, _APP_DIR)


def _early_app_identity():
    """首个窗口创建前注册 AppID + 注册表 IconUri，任务栏才会用产品图标。"""
    if os.name != "nt":
        return
    _lib = os.path.join(_APP_DIR, "lib")
    if _lib not in sys.path:
        sys.path.insert(0, _lib)
    _app_id = "cobyg.desktools.filemap.v1"
    _ico = os.path.join(_lib, "filemap", "assets", "filemap.ico")
    try:
        from winapp import (register_app_id, notify_shell_association_changed,
                            set_process_app_id)
        register_app_id(_app_id, _ico, "FileMap")
        set_process_app_id(_app_id)
        notify_shell_association_changed()
    except Exception:
        pass


_early_app_identity()

from lib.filemap.main import main  # noqa: E402

if __name__ == "__main__":
    main()
