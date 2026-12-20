# -*- coding: utf-8 -*-
"""SSHMap 启动入口：pywebview (WebView2) 版本地 SSH 控制台。

按标签管理主机与快捷命令，一键连接并实时查看输出。
纯本地：无 server、无网络服务端、无鉴权、无远程/多人能力。

Windows 强制 WebView2 Runtime：启动前检测，缺失则原生提示并退出，
绝不回退 MSHTML/IE，也绝不主动安装。
"""
import os
import sys


def _early_app_identity():
    """首个窗口创建前注册 AppUserModelID + 注册表 IconUri，任务栏才用产品图标。"""
    if os.name != "nt":
        return
    _here = os.path.dirname(os.path.abspath(__file__))
    _lib = os.path.join(_here, "app", "lib")
    if _lib not in sys.path:
        sys.path.insert(0, _lib)
    _app_id = "cobyg.desktools.sshmap.v1"
    _ico = os.path.join(_lib, "sshmap", "assets", "sshmap.ico")
    try:
        from winapp import (register_app_id, set_process_app_id,
                            notify_shell_association_changed)
        register_app_id(_app_id, _ico, "SSHMap")
        set_process_app_id(_app_id)
        notify_shell_association_changed()
    except Exception:
        pass


_early_app_identity()

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "app", "lib"))
from sshmap.main import main  # noqa: E402

if __name__ == "__main__":
    main()
