# -*- coding: utf-8 -*-
"""CommandMap 本地命令面板：视觉样式：唯一 QSS 常量。"""
import os
UI_FONT = "Microsoft YaHei UI" if os.name == "nt" else "SF Pro Text"

QSS = r"""
QWidget {
    background: #1c1f27;
    color: #e8eaf0;
    font-family: "__UI_FONT__";
    font-size: 12px;
}
QLabel { background: transparent; }
QLabel#pillText { background: transparent; color: #aab1c2; font-size: 10px; }
QPushButton[role="pill"][active="true"] QLabel#pillText { color: #ffffff; }
QMainWindow { background: #1c1f27; }
QDialog { background: #20242e; border: 1px solid #353b4d; border-radius: 14px; }
QWidget#dialogViewport { background: #20242e; }
QStatusBar { background: #22252f; color: #8b93a5; border-top: 1px solid #2c3040; font-size: 10.5px; }
QStatusBar QLabel { color: #8b93a5; }
QSplitter::handle { background: #2c3040; width: 1px; }

/* macOS 质感：扁平底色 + 极细边框 + 统一圆角，避免厚重渐变 */
QFrame#sidebar {
    background: #1e222c;
    border: 0; border-right: 1px solid #2c3040;
}
QFrame#card {
    background: #242836;
    border: 1px solid #2c3040; border-radius: 16px;
}
QFrame#card:hover { background: #292e3d; border: 1px solid #394054; }
QFrame#card[selected="true"] { background: #263148; border: 1px solid #3b82f6; }
QFrame#card[selected="true"]:hover { background: #2b3752; }
#miniFrame, QWidget#metaChips { background: transparent; border: 0; }

QLabel#alias { color: #f2f4fa; font-size: 12px; font-weight: 600; }
QLabel#muted { color: #6f7788; font-size: 10px; }
QLabel#sh3 { color: #6f7788; font-size: 9.5px; font-weight: 700; }
QLabel#cap { color: #6f7788; font-size: 10px; font-weight: 600; }
/* 与 SSHMap 的 quickLabel 同一套小号灰色分组标题 */
QLabel#quickLabel { color: #7d8598; font-size: 10px; font-weight: 700; letter-spacing: 1px; }
/* 标签统计里只有一条命令使用的碎标签：弱化提示，不做任何编辑入口 */
QLabel#tagWeak { color: #5b6270; font-size: 9.5px; }
QLabel#field { color: #8b93a5; font-size: 10.5px; }
QLabel#statNum { color: #e8eaf0; font-size: 18px; font-weight: 600; }
QLabel#note {
    background: #2b2721; color: #d6c9a8; border-left: 3px solid #f59e0b;
    border-radius: 14px; padding: 7px 12px; font-size: 10.5px;
}
QLabel#noteTitle { color: #a3863c; font-size: 9px; font-weight: 700; }
QLabel[role="badge"] { border-radius: 10px; padding: 2px 9px; font-size: 9.5px; font-weight: 600; }
QLabel[role="badge"][status="running"] { background: #17305a; color: #7cb0ff; border: 1px solid #3b82f6; }
QLabel[role="badge"][status="success"] { background: #153a30; color: #34d399; border: 1px solid #34d399; }
QLabel[role="badge"][status="fail"] { background: #3a1f24; color: #f87171; border: 1px solid #f87171; }
QLabel[role="badge"][status="warn"] { background: #3a3018; color: #fbbf24; border: 1px solid #fbbf24; }
QLabel[role="type"] { background: #1f3050; color: #7cb0ff; border-radius: 10px; padding: 2px 9px; font-size: 9.5px; }
QLabel[role="tag"] { background: #282c38; color: #aab1c2; border-radius: 10px; padding: 2px 9px; font-size: 9.5px; }
/* 元信息 pill 语义色：类型=蓝 / 标签=黄 / 所属集合=橙 / 智能文件夹=绿 / 状态=金色描边。
   配色直接写在本地 QSS，不 import filemap 配置：两边标签数据仍物理隔离。 */
QLabel[role="metaType"] { background: #1f3050; color: #7cb0ff; border-radius: 10px; padding: 2px 9px; font-size: 9.5px; }
QLabel[role="metaTag"] { background: #2b2a1e; color: #fbbf24; border-radius: 10px; padding: 2px 9px; font-size: 9.5px; }
QLabel[role="metaSet"] { background: #2c2418; color: #f59e0b; border-radius: 10px; padding: 2px 9px; font-size: 9.5px; }
QLabel[role="metaSmart"] { background: #1e2b26; color: #34d399; border-radius: 10px; padding: 2px 9px; font-size: 9.5px; }
QLabel[role="metaStatus"] { background: transparent; color: #fbbf24; border: 1px solid #8a6d1f; border-radius: 10px; padding: 1px 8px; font-size: 9.5px; }
QLabel[role="dot"] {
    background: #34d399; border-radius: 4px; min-width: 7px; max-width: 7px;
    min-height: 7px; max-height: 7px;
}
QLabel[role="rundot"] { background: transparent; color: #34d399; font-size: 8px; }

/* 注意：Qt 仅在 border-radius ≤ 控件半高时绘制圆角。普通按钮高约 23px，
   所以这里用 11px；14px 在任何常见按钮上都会超半高，实际渲染成直角方形。 */
QPushButton {
    background: #2c3140; color: #aab1c2; border: 1px solid #3a3f4e;
    border-radius: 11px; padding: 5px 14px; font-size: 11px; font-weight: 600;
}
QPushButton:hover { background: #343a4b; color: #e8eaf0; }
QPushButton:pressed { background: #3b82f6; color: #ffffff; }
QPushButton:disabled { background: #242836; color: #5b6270; border-color: #2c3040; }
/* 胶囊 + 边框同用时压掉焦点方框，避免胶囊外面再套一个矩形 */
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
QPushButton[role="pill"][active="true"] {
    background: #3b82f6; color: #ffffff; border-color: #3b82f6;
}
QPushButton[role="ghost"] {
    background: transparent; border: 1px dashed #3a3f4e; color: #6f7788;
    border-radius: 12px; padding: 6px 14px; font-size: 11px; font-weight: 400;
}
QPushButton[role="ghost"]:hover { border-color: #3b82f6; color: #7cb0ff; }
QPushButton[role="mini"] {
    background: #2c3140; color: #aab1c2; border: 1px solid #3a3f4e;
    border-radius: 9px; padding: 0; min-width: 20px; max-width: 20px;
    min-height: 20px; max-height: 20px; font-size: 10px;
}
QPushButton[role="link"] {
    background: transparent; color: #7cb0ff; border: 0;
    border-radius: 10px; padding: 3px 10px; font-size: 10.5px; font-weight: 500;
}
QPushButton[role="link"]:hover { background: transparent; color: #a9cbff; }
QPushButton[role="link"]:disabled { background: transparent; color: #5b6270; border: 0; }

QLineEdit, QSpinBox, QPlainTextEdit, QTextEdit {
    background: #1b1e27; color: #e8eaf0; border: 1px solid #2c3040;
    border-radius: 9px; padding: 5px 9px; font-size: 11px; selection-background-color: #3b82f6;
}
QLineEdit:focus, QSpinBox:focus, QPlainTextEdit:focus, QTextEdit:focus { border: 1px solid #3b82f6; }
/* 下拉框与弹层同样胶囊化，避免对话框里出现棱角控件 */
QComboBox {
    background: #282c38; color: #e8eaf0; border: 1px solid #3a3f4e;
    border-radius: 12px; padding: 4px 12px; font-size: 11px;
}
QComboBox:focus { border-color: #3b82f6; }
QComboBox QAbstractItemView {
    background: #242836; color: #e8eaf0; border: 1px solid #3a3f4e;
    border-radius: 10px; padding: 4px;
}
QLineEdit#search {
    background: #282c38; border: 1px solid #313646; border-radius: 8px;
    padding: 6px 10px; color: #e8eaf0;
}
QLineEdit#search:focus { border: 1px solid #3b82f6; }
QPlainTextEdit#code, QTextEdit#output {
    background: #1a1d26; color: #c3c9d8; font-family: Consolas;
    font-size: 10.5px; border: 1px solid #2c3040; border-radius: 14px; padding: 9px 14px;
}
QTextEdit#output { min-height: 76px; }

QListWidget#cmdList { background: transparent; border: 0; padding: 0; }
QListWidget#cmdList::item { background: transparent; border: 0; }
QListWidget#cmdList::item:selected { background: transparent; }
/* 左树：与 filemap 收藏树逐项同款——原生 chevron、1px 边框、8px 圆角、
   11.5px 字号、2px/4px 行内边距、4px 选中圆角；不再隐藏分支箭头。 */
QTreeWidget#navTree {
    background: #1c1f27; border: 1px solid #2c3040; border-radius: 8px;
    outline: 0; font-size: 11.5px;
}
QTreeWidget#navTree::item { padding: 2px 4px; border-radius: 4px; }
QTreeWidget#navTree::item:selected { background: #263148; color: #e8eaf0; }
QTreeWidget#navTree::item:hover { background: #232838; }
/* 中栏：只放名字 + 关键信息，不放完整命令体 */
QFrame#midcol { background: #1b1f28; border: 0; border-right: 1px solid #2c3040; }
QListWidget#midList { background: transparent; border: 0; padding: 8px; }
QListWidget#midList::item { background: transparent; border: 0; }
QListWidget#midList::item:selected { background: transparent; }
QLabel#midTitle { color: #eef1f8; font-size: 12px; font-weight: 600; }
QLabel#midSub { color: #6f7788; font-size: 10px; }
QPushButton#scopeChip {
    background: #242834; color: #6f7788; border: 1px solid #2c3040;
    border-radius: 7px; padding: 2px 8px; font-size: 9.5px; font-weight: 400;
}
QPushButton#scopeChip:hover { color: #c3c9d8; border-color: #3a3f4e; }
QPushButton#scopeChip[active="true"] {
    background: #24406d; color: #ffffff; border-color: #3b82f6;
}
QLabel#hit { color: #7cb0ff; background: #1f3050; border-radius: 9px; padding: 2px 8px; font-size: 9px; }
QScrollArea { background: transparent; border: 0; }
QScrollBar:vertical { background: transparent; width: 7px; margin: 0; border: 0; }
QScrollBar::handle:vertical { background: #41485c; border-radius: 3px; min-height: 22px; }
QScrollBar::handle:vertical:hover { background: #58617a; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar:horizontal { background: transparent; height: 7px; }
QScrollBar::handle:horizontal { background: #41485c; border-radius: 3px; min-width: 22px; }
QScrollBar::handle:horizontal:hover { background: #58617a; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }

QRadioButton, QCheckBox { background: transparent; color: #c6ccda; spacing: 5px; font-size: 11px; }
QRadioButton::indicator, QCheckBox::indicator {
    width: 12px; height: 12px; border: 1px solid #3a3f4e; border-radius: 3px; background: #1b1e27;
}
QRadioButton::indicator { border-radius: 7px; }
QRadioButton::indicator:checked, QCheckBox::indicator:checked { background: #3b82f6; border: 1px solid #3b82f6; }
QGroupBox {
    background: #242836; border: 1px solid #2c3040; border-radius: 9px;
    margin-top: 10px; padding: 8px; color: #8b93a5;
}
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; }
QToolTip {
    background: #242836; color: #e8eaf0; border: 1px solid #3b82f6;
    border-radius: 7px; padding: 4px 7px; font-size: 11px;
}
QMessageBox { background: #20242e; border-radius: 11px; }
QMessageBox QPushButton { min-width: 72px; }
""".replace("__UI_FONT__", UI_FONT)
