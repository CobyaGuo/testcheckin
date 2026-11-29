# -*- coding: utf-8 -*-
"""SSHMap 启动入口：本地 SSH 控制台，按标签管理主机与快捷命令。

纯本地：无 server、无网络服务端、无鉴权、无远程/多人能力。
配置与日志均在 desk-tools/app/ 下，与当前工作目录无关。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "app" / "lib"))
from sshmap.main import main

if __name__ == "__main__":
    main()
