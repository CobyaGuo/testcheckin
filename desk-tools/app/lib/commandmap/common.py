# -*- coding: utf-8 -*-
"""CommandMap 本地命令面板：共享常量、路径与执行日志。"""
from pathlib import Path

try:
    from ..common.logfile import DEFAULT_LOG_MAX_BYTES, RotatingLogFile, open_log_file as _open_log_file
except ImportError:                       # 顶层 commandmap 包（app/lib 直接入 sys.path）
    from common.logfile import DEFAULT_LOG_MAX_BYTES, RotatingLogFile, open_log_file as _open_log_file

# 入口脚本在 desk-tools/，模块在 desk-tools/app/lib/commandmap/，上溯三级回到 desk-tools/
_ROOT = Path(__file__).resolve().parents[3]
ENTRY_SCRIPT = _ROOT / "CommandMap.pyw"       # 代理进程启动的入口（runner 分支在此）
CFG_DIR = _ROOT / "app" / "cfg"
CONFIG_PATH = CFG_DIR / "commandmap_commands.json"
LEGACY_CONFIG_PATH = _ROOT / "commands.json"
LOG_DIR = _ROOT / "app" / "logs"
LOG_PATH = LOG_DIR / "commandmap.log"
LOG_MAX_BYTES = DEFAULT_LOG_MAX_BYTES
TYPES = ("shell", "cmd", "python")
PARALLEL_MODES = ("允许", "互斥")
# 超时上限（秒）：UI 与配置解析共用，越界时提示并夹取，不能静默截断。
TIMEOUT_MAX = 86400
# 中栏惰性挂载阈值：超过该条数时只为首屏创建 QWidget 卡片，
# 其余条目先以纯文本占位，点中/滚动到时再挂真实卡片（3000 条点击 <800ms）。
CARD_LAZY_LIMIT = 200
# 智能文件夹支持的字段/操作符：保存条件与配置加载都按此校验，改名后不悬空。
SMART_FIELDS = {
    "parallel": ("eq",), "type": ("eq",), "tag": ("has",), "count": ("eq", "gte"),
}
OUTPUT_LIMIT = 1024 * 1024
HISTORY_LIMIT = 60
RECORD_UI_LIMIT = 10
TAG_ROWS_COLLAPSED = 3
TAG_ROWS_EXPANDED = 8
VIEW_FREQUENT = "\x00frequent"
VIEW_RECENT = "\x00recent"
VIEW_STATS = "\x00stats"
SEARCH_FIELDS = (("all", "全部"), ("alias", "名称"), ("note", "描述"), ("tags", "标签"),
                 ("set", "收藏集"), ("body", "命令内容"), ("type", "类型"))
NAV_KINDS = ("stats", "all", "cmd", "tag", "set", "smart", "link")

# 日志实现统一放在 lib.common.logfile；wrapper 保留模块常量以便测试隔离路径。
_LOG = RotatingLogFile(LOG_PATH, max_bytes=LOG_MAX_BYTES, newline="")


def _sync_log():
    _LOG.path = LOG_PATH
    _LOG.max_bytes = LOG_MAX_BYTES


def _log_write(text, flush=False):
    """加锁追加日志。日志失败绝不影响命令执行与界面。"""
    _sync_log()
    _LOG.write(text, flush=flush)


def rotate_log_if_needed():
    """启动时与每次收尾后各查一次；公共实现负责 flush / 轮转 / 重建空文件。"""
    _sync_log()
    _LOG.rotate_if_needed()


def close_log():
    """正常退出时落盘收尾；测试也可调用以释放句柄。"""
    _sync_log()
    _LOG.close()


def open_log_file():
    """用系统默认编辑器打开日志；返回 None 表示成功，否则返回错误文本。"""
    return _open_log_file(LOG_PATH)


def is_link_target(body):
    """链接入口的单一谓词：命令体是 URL / 本地盘符路径 / UNC 网络路径。

    树筛选、图标、文案与执行分流必须共用本函数；新增协议或路径变体只改这里。
    """
    text = (body or "").strip().lower()
    return (text.startswith(("http://", "https://", "file://", "www."))
            or (len(text) > 2 and text[1:3] == ":\\")
            or text.startswith("\\\\"))


__all__ = [n for n in dir() if not n.startswith("__")
           and n not in ("Path", "DEFAULT_LOG_MAX_BYTES", "RotatingLogFile", "_open_log_file")]
