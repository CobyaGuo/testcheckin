# desk-tools

三款纯本地桌面工具，共用 `app/lib/common/` 底座。无服务端、无网络服务、无账号鉴权；配置与日志都留在本机。

## 三款产品与入口

| 产品 | 入口 | 用途 |
| --- | --- | --- |
| CommandMap | `CommandMap.pyw` | 保存 shell / cmd / python 命令，按标签管理，一键运行并实时查看输出与执行日志 |
| FileMap | `FileMap.pyw` | 双栏文件管理器，支持复制 / 移动 / 压缩 / 解压 / 重命名与标签管理 |
| SSHMap | `SSHMap.pyw` | 本地 SSH 控制台，按标签管理主机与快捷命令 |

## 配置与日志

- 用户配置在 `app/cfg/`：`commandmap_commands.json`、`filemap.json`、`sshmap_hosts.json`、`sshmap_commands.json`、`sshmap_settings.json`、`sshmap_known_hosts`。
- 执行日志在 `app/logs/`（如 `commandmap.log`、`sshmap.log`，超过 10MB 转存为 `.old`）。
- `.gitignore` 忽略 `app/cfg/*` 与 `app/logs/`；仅 `sshmap_commands.json`、`sshmap_hosts.json` 两个示例配置入库，其余用户配置与日志不入库。

## 依赖与离线运行

- Python 3.10+；依赖见 `app/requirements.txt`：`PySide6>=6.6,<7`（三款界面）、`paramiko>=3.4,<4`（SSHMap）。
- 安装依赖后在本目录运行 `py -3.14 CommandMap.pyw`（用 `pythonw` 启动可无黑框）；另外两款把入口换成 `FileMap.pyw` / `SSHMap.pyw`。全部功能本机完成，无需联网。
- 公共底座在 `app/lib/common/`：原子写 JSON、日志轮转、JSON 逐字段容错、QSS 主题、图标绘制、链接打开。

## 回归

在仓库根目录运行：`py -3.14 .workbuddy/run_regression.py`。
入口会设置 `QT_QPA_PLATFORM=offscreen`，无需显示器；需先安装 Python 3.14 与上述依赖。
