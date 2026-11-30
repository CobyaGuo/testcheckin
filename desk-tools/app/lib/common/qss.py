# -*- coding: utf-8 -*-
"""公共 QSS 基线片段与样式刷新工具。

三个模块不是整块复制样式，而是「同一视觉语言下的规则级重复」。这里只收
完全同值的规则；模块仍保留自己的对象选择器和独有控件样式。模块 QSS 中
写 ``__COMMON_XXX__`` 占位符，expand_qss() 在末尾统一展开，顺序不变。
"""
import os
import re

UI_FONT = "Microsoft YaHei UI" if os.name == "nt" else "SF Pro Text"

QSS_SNIPPETS = {
    "WIDGET_BASE": """QWidget {
    background: #1c1f27;
    color: #e8eaf0;
    font-family: "__UI_FONT__";
    font-size: 12px;
}""",
    "WIDGET_BASE_COMPACT": """QWidget {
    background: #1c1f27; color: #e8eaf0;
    font-family: "__UI_FONT__"; font-size: 12px;
}""",
    "WIDGET_BASE_LIGHT": """QWidget {
    background: #eef0f4;
    color: #2a2e3a;
    font-family: "__UI_FONT__";
    font-size: 12px;
}""",
    "LABEL_MUTED": "QLabel#muted { color: #6f7788; font-size: 10px; }",
    "STATUS_BAR": """QStatusBar { background: #22252f; color: #8b93a5; border-top: 1px solid #2c3040; font-size: 10.5px; }
QStatusBar QLabel { color: #8b93a5; }""",
    "TOOLTIP": """QToolTip {
    background: #242836; color: #e8eaf0; border: 1px solid #3b82f6;
    border-radius: 7px; padding: 4px 7px; font-size: 11px;
}""",
    "BUTTON_CORE": """QPushButton {
    background: #2c3140; color: #aab1c2; border: 1px solid #3a3f4e;
    border-radius: 11px; padding: 5px 14px; font-size: 11px; font-weight: 600;
}
QPushButton:hover { background: #343a4b; color: #e8eaf0; }
QPushButton:pressed { background: #3b82f6; color: #ffffff; }
QPushButton:disabled { background: #242836; color: #5b6270; border-color: #2c3040; }""",
    "BUTTON_FOCUS": "QPushButton:focus, QComboBox:focus { outline: none; }",
    "BUTTON_PRIMARY_DANGER": """QPushButton[role="primary"] { background: #3b82f6; border: 1px solid #3b82f6; color: #ffffff; }
QPushButton[role="primary"]:hover { background: #5094ff; border-color: #5094ff; }
QPushButton[role="danger"] { background: #6b2830; border: 1px solid #8b3540; color: #fecaca; }
QPushButton[role="danger"]:hover { background: #84323c; }""",
    "BUTTON_PILL": """QPushButton[role="pill"] {
    background: #282c38; color: #aab1c2; border: 1px solid #2c3040;
    border-radius: 8px; padding: 3px 11px; font-size: 10px; font-weight: 500;
}
QPushButton[role="pill"]:hover { background: #323749; }""",
    "BUTTON_LINK": """QPushButton[role="link"] {
    background: transparent; color: #7cb0ff; border: 0;
    border-radius: 10px; padding: 3px 10px; font-size: 10.5px; font-weight: 500;
}
QPushButton[role="link"]:hover { background: transparent; color: #a9cbff; }
QPushButton[role="link"]:disabled { background: transparent; color: #5b6270; border: 0; }""",
    "SCOPE_CHIP": """QPushButton#scopeChip {
    background: #242834; color: #6f7788; border: 1px solid #2c3040;
    border-radius: 7px; padding: 2px 8px; font-size: 9.5px; font-weight: 400;
}
QPushButton#scopeChip:hover { color: #c3c9d8; border-color: #3a3f4e; }
QPushButton#scopeChip[active="true"] {
    background: #24406d; color: #ffffff; border-color: #3b82f6;
}""",
    "INPUT_BASE": """QLineEdit, QSpinBox, QPlainTextEdit, QTextEdit {
    background: #1b1e27; color: #e8eaf0; border: 1px solid #2c3040;
    border-radius: 9px; padding: 5px 9px; font-size: 11px; selection-background-color: #3b82f6;
}""",
    "COMBO": """QComboBox {
    background: #282c38; color: #e8eaf0; border: 1px solid #3a3f4e;
    border-radius: 12px; padding: 4px 12px; font-size: 11px;
}""",
    "COMBO_POPUP": """QComboBox QAbstractItemView {
    background: #242836; color: #e8eaf0; border: 1px solid #3a3f4e;
    border-radius: 10px; padding: 4px;
}""",
    "SEARCH": """QLineEdit#search {
    background: #282c38; border: 1px solid #313646; border-radius: 8px;
    padding: 6px 10px; color: #e8eaf0;
}""",
    "NOTE": """QLabel#note {
    background: #2b2721; color: #d6c9a8; border-left: 3px solid #f59e0b;
    border-radius: 14px; padding: 7px 12px; font-size: 10.5px;
}
QLabel#noteTitle { color: #a3863c; font-size: 9px; font-weight: 700; }""",
    "BADGE_STATUS": """QLabel[role="badge"][status="running"] { background: #17305a; color: #7cb0ff; border: 1px solid #3b82f6; }
QLabel[role="badge"][status="success"] { background: #153a30; color: #34d399; border: 1px solid #34d399; }
QLabel[role="badge"][status="fail"] { background: #3a1f24; color: #f87171; border: 1px solid #f87171; }
QLabel[role="badge"][status="warn"] { background: #3a3018; color: #fbbf24; border: 1px solid #fbbf24; }""",
    "MENU_BAR": """QMenuBar { background: #1e222c; color: #aab1c2; border-bottom: 1px solid #2c3040; font-size: 11.5px; }
QMenuBar::item { background: transparent; padding: 4px 9px; border-radius: 5px; }
QMenuBar::item:selected { background: #263148; color: #ffffff; }
QMenu { background: #242836; border: 1px solid #353b4d; border-radius: 8px; padding: 4px; }
QMenu::item { padding: 5px 22px 5px 12px; border-radius: 5px; font-size: 11.5px; }
QMenu::item:selected { background: #263148; color: #ffffff; }
QMenu::item:disabled { color: #4c5262; }
QMenu::separator { height: 1px; background: #2c3040; margin: 4px 6px; }""",
}

# 浅色令牌：与暗色逐项对应，圆角/内距/字号完全一致，只换配色。
# expand_qss(..., light=True) 优先取这里的片段；没有对应项才回退暗色片段。
LIGHT_SNIPPETS = {
    "WIDGET_BASE": """QWidget {
    background: #eef0f4;
    color: #2a2e3a;
    font-family: "__UI_FONT__";
    font-size: 12px;
}""",
    "WIDGET_BASE_COMPACT": """QWidget {
    background: #eef0f4; color: #2a2e3a;
    font-family: "__UI_FONT__"; font-size: 12px;
}""",
    "WIDGET_BASE_LIGHT": """QWidget {
    background: #eef0f4;
    color: #2a2e3a;
    font-family: "__UI_FONT__";
    font-size: 12px;
}""",
    "LABEL_MUTED": "QLabel#muted { color: #7a8091; font-size: 10px; }",
    "STATUS_BAR": """QStatusBar { background: #e3e6ee; color: #6a7080; border-top: 1px solid #d5d9e2; font-size: 10.5px; }
QStatusBar QLabel { color: #6a7080; }""",
    "TOOLTIP": """QToolTip {
    background: #ffffff; color: #3a3f4d; border: 1px solid #c9cdd8;
    border-radius: 7px; padding: 4px 7px; font-size: 11px;
}""",
    "BUTTON_CORE": """QPushButton {
    background: #e4e7ef; color: #3a3f4d; border: 1px solid #c9cdd8;
    border-radius: 11px; padding: 5px 14px; font-size: 11px; font-weight: 600;
}
QPushButton:hover { background: #dbe0ea; color: #1f2430; }
QPushButton:pressed { background: #d0d6e2; color: #1f2430; }
QPushButton:disabled { background: #e8eaf0; color: #a8aebc; border-color: #dcdee6; }""",
    "BUTTON_FOCUS": "QPushButton:focus, QComboBox:focus { outline: none; }",
    "BUTTON_PRIMARY_DANGER": """QPushButton[role="primary"] { background: #3b82f6; border: 1px solid #3b82f6; color: #ffffff; }
QPushButton[role="primary"]:hover { background: #2f6fe0; border-color: #2f6fe0; }
QPushButton[role="danger"] { background: #b91c1c; border: 1px solid #b91c1c; color: #ffffff; }
QPushButton[role="danger"]:hover { background: #991b1b; }""",
    "BUTTON_PILL": """QPushButton[role="pill"] {
    background: #e4e7ef; color: #4a4f5e; border: 1px solid #c9cdd8;
    border-radius: 8px; padding: 3px 11px; font-size: 10px; font-weight: 500;
}
QPushButton[role="pill"]:hover { background: #dbe0ea; }""",
    "BUTTON_LINK": """QPushButton[role="link"] {
    background: transparent; color: #1d4ed8; border: 0;
    border-radius: 10px; padding: 3px 10px; font-size: 10.5px; font-weight: 500;
}
QPushButton[role="link"]:hover { background: transparent; color: #143b9c; }
QPushButton[role="link"]:disabled { background: transparent; color: #a8aebc; border: 0; }""",
    "SCOPE_CHIP": """QPushButton#scopeChip {
    background: #e4e7ef; color: #6a7080; border: 1px solid #c9cdd8;
    border-radius: 7px; padding: 2px 8px; font-size: 9.5px; font-weight: 400;
}
QPushButton#scopeChip:hover { color: #1f2430; border-color: #aeb6c8; }
QPushButton#scopeChip[active="true"] {
    background: #d6e4fc; color: #1f2430; border-color: #3b82f6;
}""",
    "INPUT_BASE": """QLineEdit, QSpinBox, QPlainTextEdit, QTextEdit {
    background: #ffffff; color: #2a2e3a; border: 1px solid #c9cdd8;
    border-radius: 9px; padding: 5px 9px; font-size: 11px; selection-background-color: #3b82f6;
}""",
    "COMBO": """QComboBox {
    background: #ffffff; color: #2a2e3a; border: 1px solid #c9cdd8;
    border-radius: 12px; padding: 4px 12px; font-size: 11px;
}""",
    "COMBO_POPUP": """QComboBox QAbstractItemView {
    background: #ffffff; color: #2a2e3a; border: 1px solid #c9cdd8;
    border-radius: 10px; padding: 4px;
}""",
    "SEARCH": """QLineEdit#search {
    background: #ffffff; border: 1px solid #c9cdd8; border-radius: 8px;
    padding: 6px 10px; color: #2a2e3a;
}""",
    "NOTE": """QLabel#note {
    background: #fff8e6; color: #7a5b16; border-left: 3px solid #f59e0b;
    border-radius: 14px; padding: 7px 12px; font-size: 10.5px;
}
QLabel#noteTitle { color: #a16207; font-size: 9px; font-weight: 700; }""",
    "BADGE_STATUS": """QLabel[role="badge"][status="running"] { background: #dbeafe; color: #1d4ed8; border: 1px solid #3b82f6; }
QLabel[role="badge"][status="success"] { background: #dcfce7; color: #15803d; border: 1px solid #34d399; }
QLabel[role="badge"][status="fail"] { background: #fee2e2; color: #b91c1c; border: 1px solid #f87171; }
QLabel[role="badge"][status="warn"] { background: #fef3c7; color: #a16207; border: 1px solid #fbbf24; }""",
    "MENU_BAR": """QMenuBar { background: #e9ebf2; color: #4a4f5e; border-bottom: 1px solid #d5d9e2; font-size: 11.5px; }
QMenuBar::item { background: transparent; padding: 4px 9px; border-radius: 5px; }
QMenuBar::item:selected { background: #d6e4fc; color: #1f2430; }
QMenu { background: #ffffff; border: 1px solid #c9cdd8; border-radius: 8px; padding: 4px; }
QMenu::item { padding: 5px 22px 5px 12px; border-radius: 5px; font-size: 11.5px; }
QMenu::item:selected { background: #d6e4fc; color: #1f2430; }
QMenu::item:disabled { color: #a8aebc; }
QMenu::separator { height: 1px; background: #d5d9e2; margin: 4px 6px; }""",
    # 模块本地 QSS 里有大量同值硬编码暗色规则；浅色主题把通用控件按同一
    # 令牌整体覆盖一遍（追加在模块 QSS 末尾），产品差异仍用自己的 id 规则覆盖。
    "LIGHT_BASE": """QMainWindow, QDialog { background: #eef0f4; color: #2a2e3a; }
QDialog { border: 1px solid #c9cdd8; border-radius: 14px; }
QFrame { background: #f4f5f9; color: #2a2e3a; }
QFrame#sidebar, QFrame#appbar, QFrame#sessionHeader, QFrame#inputBar,
QFrame#detail, QFrame#drawer, QFrame#drawerPanel, QFrame#hostBrowser, QFrame#midcol,
QFrame#safetyBar, QFrame#midOps, QFrame#actionsBar, QFrame#miniFrame,
QGroupBox { background: #e9ebf2; color: #2a2e3a; border-color: #c9cdd8; }
QFrame#card, QFrame#sessionCard { background: #e9ebf2; border: 1px solid #c9cdd8; border-radius: 16px; }
QFrame#card:hover, QFrame#sessionCard:hover { background: #dde2ec; }
QFrame#card[selected="true"], QFrame#sessionCard[selected="true"] { background: #d6e4fc; border-color: #3b82f6; }
QLabel { color: #2a2e3a; background: transparent; }
QLabel#midTitle, QLabel#headerName, QLabel#alias, QLabel#cardName, QLabel#appTitle,
QLabel#statNum { color: #1f2430; }
QLabel#midSub, QLabel#sh3, QLabel#cap, QLabel#hint, QLabel#sideHeader, QLabel#field,
QLabel[role="field"], QLabel#quickLabel, QLabel#appSummary, QLabel#cardHost,
QLabel#cardState, QLabel#headerMeta, QLabel#driveInfo, QLabel#pillText,
QLabel#tagWeak, QLabel#prompt, QLabel#cardName[dim="true"] { color: #6a7080; }
QLabel#hit, QLabel#targetChip { color: #1d4ed8; background: #dbeafe; }
QLabel[role="tag"], QLabel[role="metaTag"] { background: #fef3c7; color: #a16207; }
QLabel[role="metaSet"] { background: #fef3c7; color: #b45309; }
QLabel[role="metaSmart"] { background: #dcfce7; color: #15803d; }
QLabel[role="metaType"] { background: #dbeafe; color: #1d4ed8; }
QLabel#receiptOk, QLabel[role="rundot"] { color: #15803d; }
QLabel#receiptFail, QLabel#safetyText, QLabel#riskHint { color: #b91c1c; }
QPushButton:flat, QPushButton[flat="true"] { background: transparent; border: 0; color: #6a7080; }
QPushButton:flat:hover { color: #1f2430; background: #dde2ec; }
QLineEdit, QSpinBox, QPlainTextEdit, QTextEdit, QComboBox {
    background: #ffffff; color: #2a2e3a; border: 1px solid #c9cdd8;
    border-radius: 9px; padding: 5px 9px; font-size: 11px; selection-background-color: #3b82f6;
}
QLineEdit:focus, QSpinBox:focus, QPlainTextEdit:focus, QTextEdit:focus,
QComboBox:focus { border: 1px solid #3b82f6; }
QPlainTextEdit#codePreview, QTextEdit#codePreview { font-family: Consolas, monospace; }
QTreeWidget, QTreeView, QListWidget, QTableView {
    background: #f7f8fb; color: #2a2e3a; border: 1px solid #d5d9e2;
    border-radius: 8px; outline: 0; font-size: 11.5px;
}
QTreeView::item, QListWidget::item, QTreeWidget::item { padding: 2px 4px; border-radius: 4px; }
QTreeView::item:selected, QListWidget::item:selected, QTreeWidget::item:selected {
    background: #d6e4fc; color: #1f2430;
}
QTreeView::item:hover, QListWidget::item:hover, QTreeWidget::item:hover { background: #eceff5; }
QHeaderView::section { background: #e9ebf2; color: #6a7080; border: 0;
    border-right: 1px solid #d5d9e2; border-bottom: 1px solid #d5d9e2;
    padding: 4px 6px; font-size: 10.5px; font-weight: 600; }
QTableView { gridline-color: #e6e8ef; selection-background-color: #d6e4fc; selection-color: #1f2430; }
QTabBar::tab { background: #e6e9f0; color: #4a4f5e; border: 1px solid #d0d5e0;
    border-top-left-radius: 8px; border-top-right-radius: 8px;
    border-bottom-left-radius: 6px; border-bottom-right-radius: 6px;
    padding: 4px 12px; font-size: 11px; }
QTabBar::tab:selected { background: #ffffff; color: #1f2430; border-color: #b9c6dc; }
QTabBar#sessionBar::tab { background: #e6e9f0; color: #4a4f5e; border: 1px solid #d0d5e0; }
QTabBar#sessionBar::tab:selected { background: #d6e4fc; color: #1f2430; border-color: #3b82f6; }
QDockWidget, QDockWidget::title { background: #e9ebf2; color: #4a4f5e; }
QStackedWidget { background: #f7f8fb; }
QScrollBar::handle:vertical, QScrollBar::handle:horizontal { background: #c3c9d6; border-radius: 3px; }
QScrollBar::handle:vertical:hover, QScrollBar::handle:horizontal:hover { background: #a9b1c2; }
QProgressBar { background: #e4e7ef; border: 1px solid #c9cdd8; color: #6a7080; }
QProgressBar::chunk { background: #3b82f6; }
QMessageBox { background: #f4f5f9; }
QRadioButton, QCheckBox { background: transparent; color: #3a3f4d; }
QSplitter::handle { background: #d5d9e2; }
QGroupBox::title { color: #6a7080; }""",
}


# 模块本地 QSS 里有大量带 ID 选择器的硬编码暗色（如 QTreeWidget#navTree），
# 它们的具体度高于 LIGHT_BASE 的通用规则：只靠末尾追加浅色覆盖压不住。
# 这里把模块本地暗色令牌逐项换成浅色对应值，规则顺序与结构保持不变。
LIGHT_LOCAL_COLOR_MAP = {
    # 背景 / 面板
    "#141824": "#ffffff", "#1a1d26": "#ffffff", "#1b1e27": "#ffffff",
    "#1b1f28": "#e9ebf2", "#1c1f27": "#eef0f4", "#1d2536": "#dbeafe",
    "#1e222c": "#e9ebf2", "#1e2b26": "#dcfce7", "#1f3050": "#dbeafe",
    "#20242e": "#f4f5f9", "#232838": "#eceff5", "#242834": "#e6e9f0",
    "#242836": "#e9ebf2", "#263148": "#d6e4fc", "#282c38": "#f1f3f7",
    "#292e3d": "#dde2ec", "#2a2545": "#ede9fe", "#2b2a1e": "#fef3c7",
    "#2b3752": "#c7d8f6", "#2c2418": "#fff7ed", "#2c3040": "#d5d9e2",
    "#2c3140": "#e4e7ef", "#2e3443": "#dde2ec", "#332318": "#fef3c7",
    "#3a1f24": "#fee2e2", "#6b2830": "#fee2e2",
    # 边框 / 描边
    "#2f6b59": "#86c5a8", "#31727d": "#67c7d4", "#33476b": "#9db8e8",
    "#33507e": "#9db8e8", "#343a4b": "#c3c9d6", "#353b4d": "#c9cdd8",
    "#394054": "#b9c1d0", "#3a3f4e": "#c9cdd8", "#3b5b8f": "#93b4e6",
    "#41485c": "#c3c9d6", "#46506a": "#a9b1c2", "#58617a": "#a9b1c2",
    "#5b4a8f": "#c4b5fd", "#5d5291": "#c4b5fd", "#786336": "#d2a934",
    "#84506d": "#f0a8c9", "#854f0b": "#f59e0b", "#8a6d1f": "#f59e0b",
    "#8b3540": "#f87171",
    # 文字 / 语义色
    "#34d399": "#15803d", "#3ddc97": "#15803d", "#5b6270": "#6a7080",
    "#67e8f9": "#0e7490", "#6ee7b7": "#15803d", "#6f7788": "#6a7080",
    "#7cb0ff": "#1d4ed8", "#7d8598": "#596176", "#8b93a5": "#5b6270",
    "#9cc3ff": "#1d4ed8", "#a78bfa": "#7c3aed", "#aab1c2": "#4a4f5e",
    "#b6bdcb": "#3a3f4d", "#c3c9d8": "#3a3f4d", "#c4b5fd": "#7c3aed",
    "#c6ccda": "#3a3f4d", "#cfe2f7": "#1d4ed8", "#e8eaf0": "#2a2e3a",
    "#eef1f8": "#1f2430", "#f2f4fa": "#1f2430", "#f59e0b": "#b45309",
    "#f87171": "#b91c1c", "#f9a8d4": "#be185d", "#fbbf24": "#a16207",
    "#fcd34d": "#b45309",
}


def lighten_local_qss(text):
    """把模块本地 QSS 的暗色令牌换成浅色值；主键 #3b82f6/#ffffff 保持不变。

    #3b82f6 是两主题共用的主色；#ffffff 是主色填充上的文字色，个别选中态
    的白色文字由产品 LIGHT_QSS 末尾的同具体度规则单独覆盖。
    """
    for old, new in LIGHT_LOCAL_COLOR_MAP.items():
        text = re.sub(re.escape(old), new, text, flags=re.IGNORECASE)
    return text


def expand_qss(text, *, font_macro=True, light=False):
    """展开公共占位符；不改规则顺序，模块仍可覆盖基线。

    FileMap 历史上在 apply_theme() 里替换字体宏，传 font_macro=False 保留该时序。
    light=True 时优先使用 LIGHT_SNIPPETS 的同名浅色令牌（缺省回退暗色）。
    """
    pool = LIGHT_SNIPPETS if light else {}
    keys = list(QSS_SNIPPETS) + [k for k in LIGHT_SNIPPETS if k not in QSS_SNIPPETS]
    for key in keys:
        text = text.replace("__COMMON_%s__" % key, pool.get(key, QSS_SNIPPETS.get(key, "")))
    return text.replace("__UI_FONT__", UI_FONT) if font_macro else text


def refresh_style(widget):
    """动态属性变更后强制 QSS 重新计算（不调用 setStyleSheet）。"""
    widget.style().unpolish(widget)
    widget.style().polish(widget)
