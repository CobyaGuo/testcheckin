# -*- coding: utf-8 -*-
"""FileMap 启动入口：双栏文件管理器。

用法：pythonw FileMap.pyw（无黑框）或 python FileMap.pyw
"""
import os
import sys


def _early_app_identity():
    """在导入 Qt / 创建任何窗口之前完成 AppUserModelID 全流程注册。

    任务栏图标两道关卡：进程侧 SetCurrentProcessExplicitAppUserModelID 要
    早于首个窗口；注册表侧要在 HKCU\\Software\\Classes\\AppUserModelId\\<AppID>
    写 IconUri，否则任务栏查不到图标只会显示通用图标。旧实现只做前者，
    换机器/清缓存就暴露。三步各自 try，互不连带吞异常。
    """
    if os.name != "nt":
        return
    _here = os.path.dirname(os.path.abspath(__file__))
    _app_dir = os.path.join(_here, "app")
    if _app_dir not in sys.path:
        sys.path.insert(0, _app_dir)
    _app_id = "cobyg.desktools.filemap.v1"
    _ico = os.path.join(_app_dir, "lib", "filemap", "assets", "filemap.ico")
    try:
        from lib.winapp import register_app_id, notify_shell_association_changed
        register_app_id(_app_id, _ico, "FileMap")
        notify_shell_association_changed()
    except Exception:
        pass
    try:
        import ctypes
        try:
            ctypes.windll.kernel32.FreeConsole()
        except Exception:
            pass
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(_app_id)
    except Exception:
        pass


_early_app_identity()

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_TOOLS_DIR = os.path.join(_SCRIPT_DIR, "app")   # 程序主体都在 app/ 下
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)

from lib.filemap.main import main

if __name__ == "__main__":
    main()
