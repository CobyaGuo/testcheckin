# -*- coding: utf-8 -*-
"""CommandMap 启动入口：pywebview (WebView2) 版命令面板。

保存 shell / cmd / python 命令，按标签管理，一键运行并实时查看输出。
纯本地：无 server、无网络、无鉴权、无远程/多人能力。

Windows 强制 WebView2 Runtime：启动前检测，缺失则原生提示并退出，
绝不回退 MSHTML/IE，也绝不主动安装。
"""
import os
import sys
from pathlib import Path


def _early_app_identity():
    """在创建任何窗口之前完成 AppUserModelID 全流程注册。

    任务栏图标有两道关卡，缺一不可：
    1) 进程侧：SetCurrentProcessExplicitAppUserModelID 必须早于首个窗口，
       否则任务栏按钮归属会被固化为 pythonw.exe；
    2) 注册表侧：Windows 按 AppID 到 HKCU\\Software\\Classes\\AppUserModelId
       查 IconUri，只设进程 AppID 而没写这个键，任务栏查不到图标就回退通用
       图标。旧缓存碰巧命中时又「看起来正常」，换机器/清缓存就暴露。
    FreeConsole 与两步注册必须解耦，前者异常不能吞掉后者。
    """
    if os.name != "nt":
        return
    _here = os.path.dirname(os.path.abspath(__file__))
    _lib = os.path.join(_here, "app", "lib")
    if _lib not in sys.path:
        sys.path.insert(0, _lib)
    _app_id = "cobyg.desktools.commandmap"
    _ico = os.path.join(_lib, "commandmap", "assets", "commandmap.ico")
    try:
        from winapp import register_app_id, notify_shell_association_changed
        register_app_id(_app_id, _ico, "CommandMap")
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

# ---------------------------------------------------------------------------
# Windows 无黑框执行代理：api.py 用 pythonw + 本入口 + RUNNER_FLAG 启动子进程，
# 在隐藏窗口里跑真实命令并用 Job Object 保证中断时杀掉整棵进程树。
# 握手常量只在 commandmap.runner 定义，本入口导入复用，避免多处漂移。
# sys.path 必须先指向 app/lib 才能导入包。
# ---------------------------------------------------------------------------
sys.path.insert(0, str(Path(__file__).resolve().parent / "app" / "lib"))
from commandmap.runner import RUNNER_FLAG

if len(sys.argv) >= 3 and sys.argv[1] == RUNNER_FLAG:
    from commandmap.runner import runner_main
    runner_main(sys.argv[2])
    sys.exit(0)

from commandmap.main import main

if __name__ == "__main__":
    main()
