# -*- coding: utf-8 -*-
"""SSHMap 启动入口：本地 SSH 控制台，按标签管理主机与快捷命令。

纯本地：无 server、无网络服务端、无鉴权、无远程/多人能力。
配置与日志均在 desk-tools/app/ 下，与当前工作目录无关。
"""
import os
import sys
from pathlib import Path


def _early_app_identity():
    """在导入 Qt / 创建任何窗口之前完成 AppUserModelID 全流程注册。

    除进程侧注册（早于首个窗口）外，还要把 IconUri 写进
    HKCU\\Software\\Classes\\AppUserModelId\\<AppID>：任务栏按这个键取图标，
    只设进程 AppID 会回退通用图标。三步各自 try，互不连带吞异常。
    """
    if os.name != "nt":
        return
    _here = os.path.dirname(os.path.abspath(__file__))
    _lib = os.path.join(_here, "app", "lib")
    if _lib not in sys.path:
        sys.path.insert(0, _lib)
    _app_id = "cobyg.desktools.sshmap.v1"
    _ico = os.path.join(_lib, "sshmap", "assets", "sshmap.ico")
    try:
        from winapp import register_app_id, notify_shell_association_changed
        register_app_id(_app_id, _ico, "SSHMap")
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

sys.path.insert(0, str(Path(__file__).resolve().parent / "app" / "lib"))
from sshmap.main import main

if __name__ == "__main__":
    main()
