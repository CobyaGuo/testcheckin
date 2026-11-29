# -*- coding: utf-8 -*-
"""CommandMap 启动入口：保存 shell / cmd / python 命令，按标签管理，一键运行并实时查看输出。

纯本地：无 server、无网络、无鉴权、无远程/多人能力。
"""
import os
import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# Windows 无黑框代理：必须在导入 PySide6 之前处理。代理进程若先加载 Qt，
# 启动/退出的延迟会表现为窗口一闪；这里只加载标准库，启动几乎瞬时。
# ---------------------------------------------------------------------------
_RUNNER_FLAG = "--cmdpanel-runner"   # 兼容既有代理参数，不写入配置

if len(sys.argv) >= 3 and sys.argv[1] == _RUNNER_FLAG:
    sys.path.insert(0, str(Path(__file__).resolve().parent / "app" / "lib"))
    from commandmap.runner import runner_main
    runner_main(sys.argv[2])
    sys.exit(0)

sys.path.insert(0, str(Path(__file__).resolve().parent / "app" / "lib"))
from commandmap.main import main

if __name__ == "__main__":
    main()
