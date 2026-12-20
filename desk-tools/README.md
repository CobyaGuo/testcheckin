# desk-tools

三款纯本地桌面工具，共用 `app/lib/common/` 底座。无服务端、无网络服务、无账号鉴权；配置与日志都留在本机。

## 三款产品与入口

| 产品 | 入口 | 用途 |
| --- | --- | --- |
| CommandMap | `CommandMap.pyw` | 保存 shell / cmd / python 命令，按标签管理，一键运行并实时查看输出与执行日志（WebView2 界面） |
| FileMap | `FileMap.pyw` | 双栏文件管理器，支持复制 / 移动 / 压缩 / 解压 / 重命名与标签管理（WebView2 界面） |
| SSHMap | `SSHMap.pyw` | 本地 SSH 控制台，按标签管理主机与快捷命令，xterm.js 完整终端 + 高危闸门 + 执行回执（WebView2 界面） |

## 配置与日志

- 用户配置在 `app/cfg/`：`commandmap_commands.json`、`filemap.json`、`sshmap_hosts.json`、`sshmap_commands.json`、`sshmap_settings.json`、`sshmap_known_hosts`。
- 执行日志在 `app/logs/`（如 `commandmap.log`、`filemap.log`、`sshmap.log`，超过 10MB 转存为 `.old`）。
- `.gitignore` 忽略 `app/cfg/*` 与 `app/logs/`；仅 `sshmap_commands.json`、`sshmap_hosts.json` 两个示例配置入库，其余用户配置与日志不入库。

## 依赖与离线运行

- **一键安装**：Windows 双击/运行 `install_deps.bat`；部署机运行 `bash install_deps.sh`。脚本会升级 pip、安装 `app/requirements.txt`、校验关键依赖，并检测 WebView2 Runtime。
- Python 3.10+；**唯一依赖清单**为 `app/requirements.txt`：`pywebview>=5.0,<7` + `pythonnet>=3.0,<4`（三款产品的 WebView2 宿主）、`PySide6>=6.6,<7`（公共底座 `common/icons.py` 图标绘制，三模块共用）、`paramiko>=3.4,<4`（SSHMap 的 SSH 连接）。测试与真机冒烟复用同一份清单，无第二套依赖。
- 三款产品均已迁移到 WebView2：**启动前检测 Runtime，缺失则原生提示并退出，绝不回退 MSHTML/IE，也绝不主动安装**；安装见 `aka.ms/webview2`。
- SSHMap 终端为前端 vendored 的 xterm.js 5.3（`app/lib/sshmap/ui/vendor/`，纯本地、不联网），支持 vim/top/htop 等全屏程序；后端只收发字节，SGR/光标/备用屏由 xterm 原生处理。旧 Qt 版 UI 备份在 `pytool/backup/sshmap_qt_baseline/`。
- 安装依赖后在本目录运行 `py -3.14 CommandMap.pyw`（用 `pythonw` 启动可无黑框）；另外两款把入口换成 `FileMap.pyw` / `SSHMap.pyw`。全部功能本机完成，无需联网。
- 公共底座在 `app/lib/common/`：原子写 JSON、日志轮转、JSON 逐字段容错、QSS 主题、图标绘制、链接打开。
- 三款产品的界面资源在各自 `app/lib/<product>/ui/`（本地 HTML/CSS/JS，经 pywebview 的 `js_api` 与 Python 桥接），无内嵌网页服务器。
- SSHMap 桥接层：`api.py`（宿主注入 + 前端方法）+ `api_store.py`（配置 CRUD）+ `api_sessions.py`（会话/高危/回执/批量）+ `api_nav.py`（导航/筛选/统计）+ `terminal.py`（SSH 会话）+ `risk.py`（高危/回执解析）+ `signals.py`（信号兼容层）。

## 回归

在仓库根目录运行：`py -3.14 .workbuddy/run_regression.py`（第二道防线；Python 3.10+ 亦可，把 `-3.14` 换成 `-3`）。入口会设置 `QT_QPA_PLATFORM=offscreen`，无需显示器；需先安装上述依赖。

统一入口分四类统计，不把缺依赖伪装成通过：
- `main`：`test/test_*.py`，当前架构主测试，始终运行；
- `active`：历史测试中仍有效的 4 套，始终运行；
- `conditional`：历史测试 57 套，依赖（`webview` / `paramiko`）可用则运行，缺失记 `SKIP` 并说明原因；
- `archived`：43 套 pywebview 重构前的旧 Qt 架构测试，移至 `.workbuddy/archived_tests/`（原因见其 README），仅计数不运行。

清单见 `.workbuddy/regression_manifest.json`；本次实测分类明细见 `.workbuddy/_test_classification.json`。真机端到端冒烟另见 `test/test_smoke_real_batch.py`（需装齐依赖并在带 WebView2 的 Windows 上运行；缺依赖时明确 SKIP，不伪装通过；SSH 实连需 `SMOKE_SSH_HOST` / `SMOKE_SSH_USER` 环境变量）。

FileMap 前端已拆为 `ui/model.js`（纯数据/路径/格式化助手）、`ui/menu-defs.js`（顶栏菜单数据）与 `ui/app.js`（状态与交互）；加载顺序固定为 ui.js → model.js → menu-defs.js → app.js。旧 PySide6 GUI 残留模块已归档至 `backup/qt_ui_residual_20261220/`。
