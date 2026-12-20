# FileMap（pywebview / WebView2 版）

双栏文件管理器（已取代旧版 Qt Widgets 实现），界面用 Web 技术（HTML/CSS/JS）实现，
宿主用 `pywebview` 承载，Windows 强制走 WebView2（Edge Chromium）内核。
配置统一存放于 `app/cfg/filemap.json`。

## 启动

```
py -3.14 FileMap.pyw      # 或 python FileMap.pyw
```

依赖：`pywebview>=5.0,<7` + `pythonnet>=3.0,<4`（WebView2 由系统 Runtime 提供），
无需打包、无需本地服务、无需联网。

**Windows 强制 WebView2 Runtime**：启动前检测（注册表 `pv` + EdgeWebView 目录双保险，
任一命中即可），缺失时用原生 MessageBox 提示并引导联系 IT / 官网下载
`aka.ms/webview2`，随后退出。`gui='edgechromium'` 锁定 WebView2，绝不回退
MSHTML/IE；程序绝不主动安装任何东西。

## 架构

```
FileMap.pyw              入口
app/lib/filemap/
  main.py                   pywebview 宿主 + WebView2 强制 + js_api 装配
  webview2.py               WebView2 Runtime 检测（注册表+目录双保险，原生提示，不安装）
  api.py                    Api：js_api 供 JS 调用，Signal 兼容层推结果/进度到前端
  core.py                   纯 Python 文件操作（扫描/复制/移动/删除/压缩/MD5）
  config.py                 独立配置（原子写 + 逐字段容错 + 告警）
  store.py                  统一数据层：标签/链接/收藏/智能文件夹/迁移/体检/导入导出
  undo.py / restore.py      撤销重做栈 + 回收站还原
  exportdoc.py              目录手册 MD/HTML 导出
  log.py                    日志轮转（复用 common.logfile）
  ui/index.html / style.css / app.js
```

- JS → Python：`window.pywebview.api.xxx(...)` 返回 Promise，解析后得到 JSON 字符串。
- Python → JS：后端信号经 `window.__fmEmit(name, args)` 分发到前端分发表
  （`directoryChanged` / `jobProgress` / `jobFinished` / `jobResult` /
  `toast` / `storeChanged` / `undoStateChanged`）。前端在 `pywebviewready` 后装配。
- 桥接装配在 `create_window` 后同步完成（不依赖 `loaded` 事件，edgechromium 下该事件不保证触发）。
- 耗时操作在后台线程跑，进度实时推前端，可取消。
- 原生文件夹对话框走 `window.create_file_dialog`；剪贴板走 ctypes；外部目录变更走纯 Python 轮询。

## 已实现功能（对照需求文档）

- **布局**：双栏 + 可拖动分隔条 + 明暗主题 + 字号缩放；每栏多标签（新建/关闭/
  切换/拖动换序/拖到另一栏/改名/改底色/导航锁三档），状态持久化。
- **导航**：面包屑、前进/后退/上级、筛选、隐藏文件开关。
- **文件操作**：复制/移动/粘贴、直接到对侧、重命名、批量重命名（预览+环检测）、
  新建文件夹、新建多类型文件、删除到回收站/永久删除、压缩 ZIP / 解压、MD5、
  系统默认程序打开、F3 只读预览。
- **撤销重做**：Ctrl+Z / Ctrl+Y，上限 100，批量合并一条，路径类元数据跟随回滚。
- **数据层**：命名层级标签（颜色/描述/挂载/聚合视图/体检）、虚拟链接（拖放建链/
  协议校验/链接视图）、常用目录 + 嵌套收藏集 + 收藏树、智能文件夹（子串/通配/
  ext/size/type/tag/re/date 查询，无效条件匹配空集）、最近文档（50 条去重）。
- **系统互操作**：系统剪贴板双向、文件拖放复制/移动、在此处打开终端、底部命令行
  （cd + 系统命令 + 历史）。
- **维护**：体检（失效标签/收藏）、快照 JSON 导入导出（merge/replace + 回滚）、
  目录手册 MD/HTML 导出、首次引导、帮助与快捷键。
- **底座**：配置原子写 + 逐字段容错 + 集中告警、日志按大小轮转、~ 路径重定位、
  后台任务代际作废、目录扫描剪枝 junction/符号链接。

## 快捷键

| 键 | 功能 |
|---|---|
| F2 | 重命名 |
| F3 | 快速查看（只读预览） |
| F5 / Ctrl+R | 刷新 |
| F7 | 新建文件夹 |
| F9 | 独立搜索窗 |
| Delete | 删除到回收站 |
| Ctrl+C / X / V | 复制 / 移动 / 粘贴 |
| Ctrl+Z / Y | 撤销 / 重做 |
| Ctrl+T / W | 新建 / 关闭标签 |
| Ctrl+. | 隐藏文件开关 |
| Ctrl+⇧+L | 切换主题 |
| Alt+← / → / ↑ | 后退 / 前进 / 上级 |
| ↑ / ↓ / Enter | 选择 / 打开 |
| T | 打标签 |
| Esc | 退出聚合视图 |

## 测试

```
py -3.14 test_filemap_store_batch.py    # 数据层（隔离真实配置）
py -3.14 test_filemap_api_batch.py      # API 接入
py -3.14 test_filemap_undo_batch.py     # 撤销栈 / 批量重命名
```
