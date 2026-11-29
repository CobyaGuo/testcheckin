# -*- coding: utf-8 -*-
"""SSHMap：视觉样式，唯一 QSS 常量（与 CommandMap / FileMap 同一语言）。"""
from .common import *

# ---------------------------------------------------------------------------
# 视觉：所有样式集中在此唯一 QSS 常量，其余代码不再调用 setStyleSheet。
# ---------------------------------------------------------------------------
QSS = r"""
/* ============================================================
   SSHMap 唯一 QSS —— 与 CommandMap / FileMap 同一视觉语言。
   注意：Qt 只在 border-radius <= 控件半高时绘制圆角（普通按钮高约 23px → 11px）。
   ============================================================ */
QWidget {
    background: #1c1f27; color: #e8eaf0;
    font-family: "__UI_FONT__"; font-size: 12px;
}
QLabel { background: transparent; }
QMainWindow, QDialog { background: #1c1f27; }
QDialog { border: 1px solid #353b4d; border-radius: 14px; }
QStatusBar { background: #22252f; color: #8b93a5; border-top: 1px solid #2c3040; font-size: 10.5px; }
QStatusBar QLabel { color: #8b93a5; }
QSplitter::handle { background: #2c3040; width: 1px; height: 1px; }
QToolTip {
    background: #242836; color: #e8eaf0; border: 1px solid #3b82f6;
    border-radius: 7px; padding: 4px 7px; font-size: 11px;
}
QMessageBox { background: #20242e; }
QMessageBox QPushButton { min-width: 72px; }

/* -- 顶部应用栏 -- */
QFrame#appbar { background: #1e222c; border: 0; border-bottom: 1px solid #2c3040; }
QLabel#appTitle { color: #f2f4fa; font-size: 13px; font-weight: 700; }
QLabel#appSummary { color: #8b93a5; font-size: 11px; }
QLabel#appDot {
    min-width: 9px; max-width: 9px; min-height: 9px; max-height: 9px;
    border-radius: 4px; background: #34d399;
}
QLabel#field, QLabel[role="field"] { color: #8b93a5; font-size: 10.5px; }
QLabel#muted { color: #6f7788; font-size: 10px; }
QLabel#sh3 { color: #6f7788; font-size: 9.5px; font-weight: 700; }
QLabel#quickLabel { color: #7d8598; font-size: 10px; font-weight: 700; letter-spacing: 1px; }
QLabel#pillGroup { font-size: 9.5px; font-weight: 700; }
QLabel#hint { color: #6f7788; font-size: 9.5px; }

/* -- 左侧导航树：与 CommandMap / FileMap 逐项同款——原生 chevron、1px 边框、
   8px 圆角、11.5px 字号、2px/4px 行内边距、4px 选中圆角。 -- */
QFrame#sidebar { background: #1e222c; border: 0; border-right: 1px solid #2c3040; }
QTreeWidget#navTree, QTreeWidget#dockTree {
    background: #1c1f27; border: 1px solid #2c3040; border-radius: 8px;
    outline: 0; font-size: 11.5px;
}
QTreeWidget#navTree::item, QTreeWidget#dockTree::item { padding: 2px 4px; border-radius: 4px; }
QTreeWidget#navTree::item:selected, QTreeWidget#dockTree::item:selected {
    background: #263148; color: #e8eaf0;
}
QTreeWidget#navTree::item:hover, QTreeWidget#dockTree::item:hover { background: #232838; }
/* 不定义树的分枝子控件样式：Qt 一旦接管它就会隐藏原生三角开合标记 */
QTreeWidget#navTree QHeaderView, QTreeWidget#dockTree QHeaderView { border: 0; }
QLabel#sideHeader { color: #6f7788; font-size: 10px; font-weight: 700; letter-spacing: 1px; }

/* -- 会话卡片 / 导航内容卡片 -- */
QFrame#sessionCard, QFrame#card {
    background: #242836; border: 1px solid #2c3040; border-radius: 16px;
}
QFrame#sessionCard:hover, QFrame#card:hover { background: #292e3d; border: 1px solid #394054; }
QFrame#sessionCard[active="true"], QFrame#sessionCard[selected="true"], QFrame#card[selected="true"] {
    background: #263148; border: 1px solid #3b82f6;
}
QFrame#hostBrowser { background: #1e222c; border: 0; border-right: 1px solid #2c3040; }
QLabel#cardName, QLabel#alias { color: #f2f4fa; font-size: 12px; font-weight: 600; }
QLabel#cardName[dim="true"] { color: #8b93a5; }
QLabel#cardHost { color: #8b93a5; font-size: 10.5px; font-family: Consolas; }
QLabel#cardState { font-size: 10px; color: #8b93a5; }
QLabel#cardState[state="connected"] { color: #34d399; }
QLabel#cardState[state="idle"] { color: #fbbf24; }
QLabel#cardState[state="disconnected"] { color: #8b93a5; }
QLabel#dot { min-width: 9px; max-width: 9px; min-height: 9px; max-height: 9px; border-radius: 4px; background: #6f7788; }
QLabel#dot[state="connected"] { background: #34d399; }
QLabel#dot[state="connecting"] { background: #7cb0ff; }
QLabel#dot[state="idle"] { background: #fbbf24; }

/* -- 环境 / 目标 / 徽章 -- */
QLabel#envChip, QLabel[role="tag"], QLabel[role="metaType"], QLabel[role="metaTag"],
QLabel[role="metaSet"], QLabel[role="metaSmart"], QLabel[role="badge"] {
    border-radius: 10px; padding: 2px 9px; font-size: 9.5px; font-weight: 600;
}
QLabel#envChip { color: #8b93a5; background: #282c38; border: 1px solid #2c3040; }
QLabel#envChip[env="生产"] { color: #f87171; background: #3a1f24; border-color: #8b3540; }
QLabel#envChip[env="测试"] { color: #7cb0ff; background: #1f3050; border-color: #3b5b8f; }
QLabel#envChip[env="跳板"] { color: #a78bfa; background: #2a2545; border-color: #5b4a8f; }
QLabel[role="tag"] { background: #2b2a1e; color: #fbbf24; }
QLabel[role="metaTag"] { background: #2b2a1e; color: #fbbf24; }
QLabel[role="metaSet"] { background: #2c2418; color: #f59e0b; }
QLabel[role="metaSmart"] { background: #1e2b26; color: #34d399; }
QLabel[role="metaType"] { background: #1f3050; color: #7cb0ff; }
QLabel[role="badge"][status="running"] { background: #17305a; color: #7cb0ff; border: 1px solid #3b82f6; }
QLabel[role="badge"][status="success"] { background: #153a30; color: #34d399; border: 1px solid #34d399; }
QLabel[role="badge"][status="fail"] { background: #3a1f24; color: #f87171; border: 1px solid #f87171; }
QLabel[role="badge"][status="warn"] { background: #3a3018; color: #fbbf24; border: 1px solid #fbbf24; }
QLabel[role="pill"][tone="0"] { color: #9cc3ff; }
QLabel[role="pill"][tone="1"] { color: #6ee7b7; }
QLabel[role="pill"][tone="2"] { color: #fcd34d; }
QLabel[role="pill"][tone="3"] { color: #c4b5fd; }
QLabel[role="pill"][tone="4"] { color: #f9a8d4; }
QLabel[role="pill"][tone="5"] { color: #67e8f9; }
QLabel#targetChip { color: #7cb0ff; border: 1px solid #3b5b8f; border-radius: 10px; padding: 2px 9px; font-size: 10px; }
QLabel#receiptOk { color: #34d399; font-size: 10.5px; }
QLabel#receiptFail { color: #f87171; font-size: 10.5px; }
QLabel#safetyText { color: #fbbf24; font-size: 11px; }
QLabel#riskHint { color: #fbbf24; font-size: 10px; }
QLabel#note {
    background: #2b2721; color: #d6c9a8; border-left: 3px solid #f59e0b;
    border-radius: 14px; padding: 7px 12px; font-size: 10.5px;
}
QLabel#noteTitle { color: #a3863c; font-size: 9px; font-weight: 700; }
QLabel#statNum { color: #e8eaf0; font-size: 18px; font-weight: 600; }

/* -- 会话头 / 工作区 -- */
/* 多会话标签页：圆角 <= 半高（tab 高 26px → 8px），选中蓝底下划线 */
QTabBar#sessionBar { background: #1e222c; border: 0; border-bottom: 1px solid #2c3040; }
QTabBar#sessionBar::tab {
    background: #242834; color: #8b93a5; border: 1px solid #2c3040;
    border-bottom: 0; border-radius: 8px; padding: 4px 10px;
    margin: 4px 2px 0 2px; min-width: 88px; max-width: 180px; font-size: 10.5px;
}
QTabBar#sessionBar::tab:hover { background: #2e3443; color: #c3c9d8; }
QTabBar#sessionBar::tab:selected { background: #263148; color: #ffffff; border-color: #3b82f6; }
QTabBar#sessionBar::close-button {
    border: 0; background: transparent; width: 12px; height: 12px;
    border-radius: 6px; image: none;
}
QTabBar#sessionBar::close-button:hover { background: #6b2830; }
QFrame#sessionHeader { background: #1e222c; border: 0; border-bottom: 1px solid #2c3040; }
QLabel#headerName { color: #f2f4fa; font-size: 12.5px; font-weight: 700; }
QLabel#headerMeta { color: #8b93a5; font-size: 10.5px; font-family: Consolas; }
QFrame#detail { background: #1e222c; border: 0; border-left: 1px solid #2c3040; }
QFrame#drawer { background: #20242e; border: 0; border-top: 1px solid #2c3040; }
QFrame#drawerPanel { background: #1c1f27; border: 0; border-top: 1px solid #2c3040; }
QFrame#safetyBar { background: #332318; border: 1px solid #854f0b; border-radius: 8px; }
QFrame#inputBar { background: #1e222c; border: 0; border-top: 1px solid #2c3040; }

/* -- 按钮：半径 <= 半高，避免渲染成方形 -- */
QPushButton {
    background: #2c3140; color: #aab1c2; border: 1px solid #3a3f4e;
    border-radius: 11px; padding: 5px 14px; font-size: 11px; font-weight: 600;
}
QPushButton:hover { background: #343a4b; color: #e8eaf0; }
QPushButton:pressed { background: #3b82f6; color: #ffffff; }
QPushButton:disabled { background: #242836; color: #5b6270; border-color: #2c3040; }
QPushButton:focus, QComboBox:focus { outline: none; }
QPushButton[role="primary"] { background: #3b82f6; border: 1px solid #3b82f6; color: #ffffff; }
QPushButton[role="primary"]:hover { background: #5094ff; border-color: #5094ff; }
QPushButton[role="danger"] { background: #6b2830; border: 1px solid #8b3540; color: #fecaca; }
QPushButton[role="danger"]:hover { background: #84323c; }
QPushButton[role="pill"] {
    background: #282c38; color: #aab1c2; border: 1px solid #2c3040;
    border-radius: 8px; padding: 3px 11px; font-size: 10px; font-weight: 500;
}
QPushButton[role="pill"]:hover { background: #323749; }
QPushButton[role="pill"][tone="0"] { color: #9cc3ff; border-color: #33507e; }
QPushButton[role="pill"][tone="1"] { color: #6ee7b7; border-color: #2f6b59; }
QPushButton[role="pill"][tone="2"] { color: #fcd34d; border-color: #786336; }
QPushButton[role="pill"][tone="3"] { color: #c4b5fd; border-color: #5d5291; }
QPushButton[role="pill"][tone="4"] { color: #f9a8d4; border-color: #84506d; }
QPushButton[role="pill"][tone="5"] { color: #67e8f9; border-color: #31727d; }
QPushButton[role="pill"][tone="risk"] { color: #f87171; background: #3a1f24; border-color: #8b3540; }
QPushButton[role="pill"][tone="dim"] { color: #6f7788; }
QPushButton[role="fill"] {
    background: transparent; color: #7cb0ff; border: 1px dashed #33476b;
    border-radius: 8px; padding: 3px 7px; font-size: 9px; font-weight: 500;
}
QPushButton[role="fill"]:hover { color: #cfe2f7; border-color: #3b82f6; background: #1d2536; }
QPushButton[role="mini"] {
    background: transparent; color: #8b93a5; border: 0; border-radius: 9px;
    padding: 0; min-width: 20px; max-width: 20px; min-height: 20px; max-height: 20px; font-size: 11px;
}
QPushButton[role="mini"]:hover { background: #343a4b; color: #ffffff; }
QPushButton[role="link"] {
    background: transparent; color: #7cb0ff; border: 0;
    border-radius: 10px; padding: 3px 10px; font-size: 10.5px; font-weight: 500;
}
QPushButton[role="link"]:hover { background: transparent; color: #a9cbff; }
QPushButton[role="link"]:disabled { background: transparent; color: #5b6270; border: 0; }
QPushButton[role="link"][tone="danger"] { color: #f87171; }
QPushButton[role="link"][tone="dim"] { color: #8b93a5; }
QPushButton[role="pin"]:checked { background: #1f3050; border-color: #3b82f6; color: #7cb0ff; }
/* 与 CommandMap 的 scopeChip 同款：默认弱化、hover 提亮、active 蓝色填充 */
QPushButton#scopeChip {
    background: #242834; color: #6f7788; border: 1px solid #2c3040;
    border-radius: 7px; padding: 2px 8px; font-size: 9.5px; font-weight: 400;
}
QPushButton#scopeChip:hover { color: #c3c9d8; border-color: #3a3f4e; }
QPushButton#scopeChip[active="true"] {
    background: #24406d; color: #ffffff; border-color: #3b82f6;
}

/* -- 输入与终端 -- */
QLineEdit, QSpinBox, QPlainTextEdit, QTextEdit {
    background: #1b1e27; color: #e8eaf0; border: 1px solid #2c3040;
    border-radius: 9px; padding: 5px 9px; font-size: 11px; selection-background-color: #3b82f6;
}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus { border: 1px solid #3b82f6; }
QLineEdit#search {
    background: #282c38; border: 1px solid #313646; border-radius: 8px;
    padding: 6px 10px; color: #e8eaf0;
}
QPlainTextEdit#input {
    background: #141824; color: #e8eaf0; border: 1px solid #2c3040;
    border-radius: 9px; padding: 6px 11px; font-family: Consolas; font-size: 12px;
}
QPlainTextEdit#input:focus { border: 1px solid #3b5b8f; }
QPlainTextEdit#code {
    background: #141824; color: #b6bdcb; font-family: Consolas; font-size: 11px;
    border: 1px solid #2c3040; border-radius: 8px; padding: 7px 10px;
}
QTextEdit#terminal {
    background: #141824; color: #b6bdcb; font-family: Consolas; font-size: 11.5px;
    border: 0; border-radius: 0; padding: 12px 16px;
}
QStackedWidget { background: #141824; }
QScrollArea { background: transparent; border: 0; }
QScrollBar:vertical { background: transparent; width: 7px; margin: 0; border: 0; }
QScrollBar::handle:vertical { background: #343a4b; border-radius: 3px; min-height: 22px; }
QScrollBar::handle:vertical:hover { background: #46506a; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar:horizontal { background: transparent; height: 7px; }
QScrollBar::handle:horizontal { background: #343a4b; border-radius: 3px; min-width: 22px; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }

QListWidget { background: #1b1e27; border: 1px solid #2c3040; border-radius: 8px; padding: 4px; }
QListWidget::item { padding: 7px 8px; border-radius: 6px; color: #c6ccda; }
QListWidget::item:selected { background: #263148; color: #ffffff; }
QCheckBox { background: transparent; color: #aab1c2; spacing: 5px; font-size: 10.5px; }
QCheckBox::indicator {
    width: 12px; height: 12px; border: 1px solid #3a3f4e;
    border-radius: 3px; background: #1b1e27;
}
QCheckBox::indicator:checked { background: #3b82f6; border-color: #3b82f6; }
QGroupBox {
    background: #1e222c; border: 1px solid #2c3040; border-radius: 9px;
    margin-top: 9px; padding: 8px; color: #8b93a5;
}
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; }
QComboBox {
    background: #282c38; color: #e8eaf0; border: 1px solid #3a3f4e;
    border-radius: 12px; padding: 4px 12px; font-size: 11px;
}
QComboBox QAbstractItemView {
    background: #242836; color: #e8eaf0; border: 1px solid #3a3f4e;
    border-radius: 10px; padding: 4px;
}
QDockWidget { background: #1e222c; titlebar-close-icon: none; }
QDockWidget::title { background: #1e222c; color: #aab1c2; padding: 7px 10px; }
""".replace("__UI_FONT__", UI_FONT)
