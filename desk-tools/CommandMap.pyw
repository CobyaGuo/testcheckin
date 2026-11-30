# -*- coding: utf-8 -*-
"""CommandMap 启动入口：保存 shell / cmd / python 命令，按标签管理，一键运行并实时查看输出。

纯本地：无 server、无网络、无鉴权、无远程/多人能力。
"""
import os
import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# Windows 无黑框代理：握手常量只在 commandmap.runner 定义，本入口导入复用，
# 避免新增协议/参数变体时多处漂移。sys.path 必须先指向 app/lib 才能导入包。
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
