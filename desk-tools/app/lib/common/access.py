# -*- coding: utf-8 -*-
"""跨产品可访问性与产品内帮助：主题应用、字体缩放、基础快捷键、关于对话框。

这里只放三产品完全一致的部分；产品各自的快捷键语义、配置落盘与专属 QSS
仍留在各自模块。所有帮助内容运行时从 desk-tools/README.md 与产品实际
源文件读取，不在代码里另写一份「产品说明」。
"""
import re
from pathlib import Path

from PySide6.QtGui import QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QPushButton, QTextBrowser, QVBoxLayout,
)

try:
    from .qss import UI_FONT
    from .targets import open_target
except ImportError:                       # 顶层 common 导入路径
    from common.qss import UI_FONT
    from common.targets import open_target

FONT_SCALE_MIN = -4
FONT_SCALE_MAX = 8
FONT_SCALE_DEFAULT = 0

# 三产品基础快捷键：注册处与各产品菜单文案共用同一份定义。
BASE_SHORTCUTS = (
    ("F1", "打开帮助 / 关于"),
    ("Ctrl+F", "搜索 / 聚焦查找"),
    ("Ctrl+=", "放大界面字体"),
    ("Ctrl+-", "缩小界面字体"),
    ("Ctrl+0", "恢复默认字体"),
)


def _tools_dir():
    """向上找到含 README.md 的 desk-tools 目录（兼容多种导入路径）。"""
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "README.md").is_file():
            return parent
    return here.parents[2]


TOOLS_DIR = _tools_dir()
README_PATH = TOOLS_DIR / "README.md"

_FONT_SIZE_RE = re.compile(r"(font-size:\s*)(\d+(?:\.\d+)?)px")
_VERSION_RE = re.compile(r"__version__\s*=\s*['\"]([^'\"]+)['\"]")
_PRODUCT_RE = re.compile(
    r"^\|\s*(CommandMap|FileMap|SSHMap)\s*\|\s*`([^`]+)`\s*\|\s*([^|]+?)\s*\|")
_CFG_PREFIX = {
    "CommandMap": ("commandmap_",),
    "FileMap": ("filemap",),
    "SSHMap": ("sshmap_",),
}


def readme_text():
    """README 原文；不存在时返回空串（帮助里的出处提示仍保持诚实）。"""
    try:
        return README_PATH.read_text(encoding="utf-8")
    except OSError:
        return ""


def product_info(product):
    """从 README 表格 / 配置段落解析产品用途、入口文件与配置文件名。"""
    text = readme_text()
    entry, purpose = "", ""
    line_cfg = ""
    for line in text.splitlines():
        m = _PRODUCT_RE.match(line)
        if m and m.group(1) == product:
            entry, purpose = m.group(2), m.group(3).strip()
        if "用户配置在" in line and "app/cfg" in line:
            line_cfg = line
    names = re.findall(r"`([^`]+)`", line_cfg)
    names = [n for n in names if "." in n and not n.startswith("app/")]
    prefixes = _CFG_PREFIX.get(product, ())
    own = [n for n in names if n.startswith(prefixes)] if prefixes else []
    version = "未标注"
    init_file = TOOLS_DIR / "app" / "lib" / product / "__init__.py"
    try:
        m = _VERSION_RE.search(init_file.read_text(encoding="utf-8"))
        if m:
            version = m.group(1)
    except OSError:
        pass
    return {
        "product": product,
        "entry": entry or ("%s.pyw" % product),
        "purpose": purpose,
        "configs": own or names,
        "version": version,
        "version_file": "app/lib/%s/__init__.py" % product,
    }


def clamp_font_scale(value):
    """与 SSHMap 既有终端缩放同一档位范围：-4 ~ +8。"""
    try:
        scale = int(value)
    except (TypeError, ValueError):
        return FONT_SCALE_DEFAULT
    return max(FONT_SCALE_MIN, min(FONT_SCALE_MAX, scale))


def scale_font_sizes(qss, scale):
    """只缩放 QSS 的 font-size 数值，规则顺序与其它声明一概不动。"""
    delta = clamp_font_scale(scale)
    if not delta:
        return qss

    def _bump(match):
        size = float(match.group(2))
        new = max(8.0, size + delta)
        text = ("%g" % new)
        return match.group(1) + text + "px"

    return _FONT_SIZE_RE.sub(_bump, qss)


def apply_theme(app, qss, *, scale=0, light_qss=None, theme="dark"):
    """把主题与字体档位落到 QApplication；返回实际应用的样式表。

    兼容 __UI_FONT__ 与 __COMMON_*__ 约定：调用方传入的 qss 已是
    expand_qss() 的产物；若仍残留字体宏，这里按同一常量替换。
    """
    scale = clamp_font_scale(scale)
    sheet = light_qss if theme == "light" and light_qss is not None else qss
    sheet = scale_font_sizes(sheet.replace("__UI_FONT__", UI_FONT), scale)
    app.setStyleSheet(sheet)
    app.setFont(QFont(UI_FONT, max(8, 9 + scale)))
    app.setProperty("theme", theme)
    app.setProperty("fontScale", scale)
    return sheet


def install_base_shortcuts(window, slots):
    """注册三产品统一基础快捷键；返回 QShortcut 列表并挂在 window 上。

    slots 为 {key: callable}，必须覆盖 BASE_SHORTCUTS 的每一项；产品原有
    Esc/F2 等专属快捷键与此互不干扰。
    """
    shortcuts = []
    keys = []
    for key, _desc in BASE_SHORTCUTS:
        slot = slots.get(key)
        if slot is None:
            continue
        shortcut = QShortcut(QKeySequence(key), window)
        shortcut.setObjectName("accessShortcut:" + key)
        shortcut.activated.connect(slot)
        shortcuts.append(shortcut)
        keys.append(key)
    window._access_shortcuts = shortcuts
    window._access_shortcut_keys = tuple(keys)
    return shortcuts


class HelpDialog(QDialog):
    """产品内帮助 / 关于：摘要来自 README，快捷键来自实际注册项。"""

    def __init__(self, parent, product, shortcuts=()):
        super().__init__(parent)
        self.setWindowTitle("%s — 帮助 / 关于" % product)
        self.resize(620, 460)
        info = product_info(product)
        rows = []
        rows.append("<b>%s — 帮助 / 关于</b>" % product)
        rows.append("<p>用途：%s</p>" % (info["purpose"] or "见 README"))
        rows.append("<p>入口文件：<code>%s</code>（desk-tools/ 下）</p>" % info["entry"])
        cfg = "、".join("<code>app/cfg/%s</code>" % n for n in info["configs"])
        rows.append("<p>配置位置：%s</p>" % (cfg or "app/cfg/"))
        rows.append("<p>版本：%s（%s）</p>" % (info["version"], info["version_file"]))
        rows.append("<p><b>常用快捷键</b></p><ul>")
        seen = set()
        for key, desc in list(BASE_SHORTCUTS) + list(shortcuts):
            if key in seen:
                continue
            seen.add(key)
            rows.append("<li><b>%s</b> — %s</li>" % (key, desc))
        rows.append("</ul>")
        rows.append("<p>完整说明见 <code>desk-tools/README.md</code>"
                    "（依赖、离线运行、配置与回归命令）。</p>")
        self._content = "".join(rows)

        layout = QVBoxLayout(self)
        title = QLabel("本地桌面工具 · 无网络服务 · 无账号鉴权")
        layout.addWidget(title)
        browser = QTextBrowser()
        browser.setObjectName("helpContent")
        browser.setHtml(self._content)
        layout.addWidget(browser, 1)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        open_readme = QPushButton("打开 README")
        open_readme.clicked.connect(self._open_readme)
        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(self.accept)
        buttons.addWidget(open_readme)
        buttons.addWidget(close_btn)
        layout.addLayout(buttons)

    def content(self):
        """供测试与调用方读取实际展示的文本。"""
        return self._content

    def _open_readme(self):
        err = open_target(str(README_PATH))
        if err:
            # 不弹二次错误框；README 路径本身已在帮助正文里显示。
            self.setWindowTitle("%s — 打开 README 失败" % self.windowTitle())
