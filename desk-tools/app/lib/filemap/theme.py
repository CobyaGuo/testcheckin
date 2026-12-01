# -*- coding: utf-8 -*-
"""FileMap 视觉主题：与 command_panel.py 同套暗色配色 + 浅色（米灰）主题。

配色：底 #1c1f27 / 面板 #1e222c / 卡片 #242836 / 边框 #2c3040 /
主色 #3b82f6 / 成功 #34d399 / 失败 #f87171 / 警示 #fbbf24。
所有视觉样式集中在此唯一 QSS 常量，其余代码不调用 setStyleSheet。
"""
try:
    from ..common.qss import UI_FONT, expand_qss
    from ..common.access import apply_theme as _apply_access_theme, clamp_font_scale
except ImportError:
    from common.qss import UI_FONT, expand_qss
    from common.access import apply_theme as _apply_access_theme, clamp_font_scale

QSS = expand_qss(r"""
__COMMON_WIDGET_BASE__
QMainWindow { background: #1c1f27; }
QDialog { background: #20242e; border: 1px solid #353b4d; border-radius: 12px; }
QLabel { background: transparent; }
__COMMON_LABEL_MUTED__
QLabel#cap { color: #7d8598; font-size: 10px; font-weight: 700; letter-spacing: 1px; }

QSplitter::handle { background: #2c3040; }
QSplitter::handle:horizontal { width: 1px; }
QSplitter::handle:vertical { height: 1px; }

#midOps { background: #1e222c; border-left: 1px solid #2c3040; border-right: 1px solid #2c3040; }
#actionsBar { background: #1e222c; border-bottom: 1px solid #2c3040; spacing: 2px; padding: 2px 6px; }
#actionsBar QPushButton { background: transparent; border: 0; color: #aab1c2; font-size: 14px; }
#actionsBar QPushButton:hover { background: #262b38; border-radius: 6px; }
__COMMON_STATUS_BAR__
QStatusBar QLabel { font-size: 10.5px; }   /* 差异：FileMap 状态栏小字 */
QStatusBar QLabel[warning="true"] { color: #e6a23c; }

/* 打开文件即时反馈 toast：置顶浮层，颜色只由主题 + state 属性决定 */
QWidget#openToast {
    background: rgba(31,36,48,0.92);
    border: 1px solid #3a4152;
    border-radius: 8px;
}
QWidget#openToast QLabel#openToastDot { background: #34d399; border-radius: 4px; }
QWidget#openToast QLabel#openToastText {
    background: transparent; color: #e8eaf0; font-size: 13px;
}
QWidget#openToast[state="error"] {
    background: rgba(63,29,33,0.94);
    border: 1px solid #f87171;
}
QWidget#openToast[state="error"] QLabel#openToastDot { background: #f87171; }
QWidget#openToast[state="error"] QLabel#openToastText { color: #fecaca; }

__COMMON_BUTTON_CORE__
/* 差异用更选择性规则覆盖：强调按钮走 setObjectName("accent")，不是 role 属性 */
QPushButton#accent { background: #3b82f6; border-color: #3b82f6; color: #ffffff; font-weight: 600; }
QPushButton#accent:hover { background: #4b8ef8; }
QPushButton:flat, QPushButton[flat="true"] { background: transparent; border: 0; color: #8b93a5; padding: 3px 7px; }
QPushButton:flat:hover { color: #e8eaf0; background: #262b38; border-radius: 6px; }

__COMMON_INPUT_BASE__
/* 行内重命名：22px 行高内必须完整显示字形，去掉通用输入框的上下大 padding */
QLineEdit#inlineRename { padding: 0 3px; border-radius: 3px; }
__COMMON_COMBO__
QLineEdit:focus, QComboBox:focus, QSpinBox:focus { border-color: #3b82f6; }
QPlainTextEdit#codePreview { font-family: Consolas, monospace; }
QComboBox::drop-down { border: 0; width: 18px; }
QComboBox QAbstractItemView {
    background: #242836; border: 1px solid #2c3040;
    selection-background-color: #263148; selection-color: #e8eaf0;
    outline: 0; font-size: 11px;
}

QTreeWidget, QTreeView, QListWidget {
    background: #1c1f27; border: 1px solid #2c3040; border-radius: 8px;
    outline: 0; font-size: 11.5px;
}
QTreeView::item, QListWidget::item { padding: 2px 4px; border-radius: 4px; }
QTreeView::item:selected, QListWidget::item:selected {
    background: #263148; color: #e8eaf0;
}
QTreeView::item:hover, QListWidget::item:hover { background: #232838; }
QHeaderView::section {
    background: #20242e; color: #8b93a5; border: 0;
    border-right: 1px solid #2c3040; border-bottom: 1px solid #2c3040;
    padding: 4px 6px; font-size: 10.5px; font-weight: 600;
}
QTableView {
    background: #1c1f27; border: 0; gridline-color: #232735;
    outline: 0; font-size: 11.5px;
    selection-background-color: #263148; selection-color: #e8eaf0;
}
QTableView::item { padding: 1px 4px; }
QTableView::item:selected { background: #263148; color: #e8eaf0; }
QTableView QTableCornerButton::section { background: #20242e; border: 0; }

/* 标签：圆角胶囊，统一宽度，长名省略号；文字色不写死，保留每标签自定义颜色 */
QTabBar::tab {
    background: #242836;
    border: 1px solid #2c3040;
    border-top-left-radius: 8px; border-top-right-radius: 8px;
    border-bottom-left-radius: 6px; border-bottom-right-radius: 6px;
    padding: 4px 12px; font-size: 11px; margin-right: 4px; margin-top: 2px;
    min-width: 120px; max-width: 150px; text-align: left;
}
QTabBar::tab:hover { background: #2b3044; border-color: #3a4152; }
QTabBar::tab:selected { background: #31486e; border-color: #3d5a8a; color: #ffffff; }
QTabWidget::pane { border: 0; border-top: 1px solid #2c3040; }

QMenuBar { background: #1e222c; color: #aab1c2; border-bottom: 1px solid #2c3040; font-size: 11.5px; }
QMenuBar::item { background: transparent; padding: 4px 9px; border-radius: 5px; }
QMenuBar::item:selected { background: #263148; color: #ffffff; }
QMenu { background: #242836; border: 1px solid #353b4d; border-radius: 8px; padding: 4px; }
QMenu::item { padding: 5px 22px 5px 12px; border-radius: 5px; font-size: 11.5px; }
QMenu::item:selected { background: #263148; color: #ffffff; }
QMenu::item:disabled { color: #4c5262; }
QMenu::separator { height: 1px; background: #2c3040; margin: 4px 6px; }

QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: #2c3040; border-radius: 4px; min-height: 24px; }
QScrollBar::handle:vertical:hover { background: #394054; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }
QScrollBar::handle:horizontal { background: #2c3040; border-radius: 4px; min-width: 24px; }
QScrollBar::handle:horizontal:hover { background: #394054; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }

QProgressBar {
    background: #1a1d26; border: 1px solid #2c3040; border-radius: 6px;
    text-align: center; color: #aab1c2; font-size: 10px; height: 14px;
}
QProgressBar::chunk { background: #3b82f6; border-radius: 5px; }

__COMMON_TOOLTIP__
FilePane { border: 1px solid transparent; }
FilePane[active="true"] { border: 2px solid #46608c; border-radius: 6px; background: rgba(90,130,190,0.06); }
QMessageBox { background: #20242e; }
QCheckBox, QRadioButton { background: transparent; color: #c6ccda; spacing: 5px; font-size: 11px; }
QToolButton#upStrip { background: #20242e; border: 0; color: #6f7788; font-size: 10px; padding: 0; }
QToolButton#upStrip:hover { background: #263148; color: #7cb0ff; }
/* 虚拟视图（智能搜索 / 标签聚合）：地址栏用低调的区别色，不抢目录标识 */
QToolButton[virtual="true"] { color: #7cb0ff; background: rgba(59,130,246,0.10); border-radius: 4px; }
QToolButton[virtual="true"]:disabled { color: #5f86bd; background: transparent; }
QToolButton[virtual="true"]:hover { color: #a9ccff; background: rgba(59,130,246,0.18); }
QPlainTextEdit#viewerText {
    background: #181b22; border: 0; color: #c6ccda;
    font-family: Consolas, monospace; font-size: 11px;
}
QLabel#driveInfo { color: #aab1c2; font-size: 9.5px; padding: 0 6px; }
""", font_macro=False)


THEMES = ("dark", "light")


def apply_theme(app, name="dark", scale=0):
    """给 QApplication 挂主题（dark / light）与字体档位；可重复调用以切换。

    同时把主题名/字体档位存到 app 属性上，供动态样式（如驱动器占用条）读取。
    """
    # 幂等：同一主题与档位重复调用时跳过全量 setStyleSheet（大样式表约 30ms/次），
    # 避免启动阶段与运行时切换主题的无谓开销；图标缓存也不必重复清空。
    scale = clamp_font_scale(scale)
    if (app.property("theme") == name and app.property("fontScale") == scale
            and app.styleSheet()):
        return
    _apply_access_theme(app, QSS, scale=scale, light_qss=LIGHT_QSS, theme=name)
    # 图标随主题着色：emoji 叠加缓存与公共类型图标缓存都要清空重绘。
    # 公共 type_pixmap 的缓存键含主题维度，但已绘制的 pixmap 仍需失效。
    try:
        from . import icons
        icons._CACHE.clear()
        icons._MAC_CACHE.clear()       # dot / tagged 图标同样按主题着色
    except Exception:
        pass
    try:
        from . import fsmodel
        fsmodel._ICON_CACHE.clear()    # 目录/扩展名图标缓存里也存着主题相关 QIcon
    except Exception:
        pass
    try:
        from ..common import icons as _common_icons
    except ImportError:
        from common import icons as _common_icons
    _common_icons.clear_type_icon_cache()

# ---------------------------------------------------------------------------
# 浅色主题：米灰纸感，非纯白，与暗色同一套组件命名。
# ---------------------------------------------------------------------------
LIGHT_QSS = expand_qss(r"""
__COMMON_WIDGET_BASE_LIGHT__
QMainWindow { background: #eef0f4; }
QDialog { background: #f4f5f9; border: 1px solid #c9cdd8; border-radius: 12px; }
QLabel { background: transparent; }
__COMMON_LABEL_MUTED__
QLabel#cap { color: #6a7080; font-size: 10px; font-weight: 700; letter-spacing: 1px; }

QSplitter::handle { background: #d5d9e2; }
QSplitter::handle:horizontal { width: 1px; }
QSplitter::handle:vertical { height: 1px; }

#midOps { background: #e3e6ee; border-left: 1px solid #c9cdd8; border-right: 1px solid #c9cdd8; }
#actionsBar { background: #e9ebf2; border-bottom: 1px solid #d5d9e2; spacing: 2px; padding: 2px 6px; }
#actionsBar QPushButton { background: transparent; border: 0; color: #4a4f5e; font-size: 14px; }
#actionsBar QPushButton:hover { background: #dde2ec; border-radius: 6px; }
__COMMON_STATUS_BAR__
QStatusBar QLabel { font-size: 10.5px; }   /* 差异：FileMap 状态栏小字 */
QStatusBar QLabel[warning="true"] { color: #a16207; }

/* 浅色主题下的打开反馈 toast：同一组 objectName / state 属性 */
QWidget#openToast {
    background: rgba(246,247,250,0.94);
    border: 1px solid #c9cdd8;
    border-radius: 8px;
}
QWidget#openToast QLabel#openToastDot { background: #16a34a; border-radius: 4px; }
QWidget#openToast QLabel#openToastText {
    background: transparent; color: #1f2430; font-size: 13px;
}
QWidget#openToast[state="error"] {
    background: rgba(254,242,242,0.96);
    border: 1px solid #dc2626;
}
QWidget#openToast[state="error"] QLabel#openToastDot { background: #dc2626; }
QWidget#openToast[state="error"] QLabel#openToastText { color: #991b1b; }

__COMMON_BUTTON_CORE__
/* 差异用更选择性规则覆盖：强调按钮走 setObjectName("accent")，不是 role 属性 */
QPushButton#accent { background: #3b82f6; border-color: #3b82f6; color: #ffffff; font-weight: 600; }
QPushButton#accent:hover { background: #4b8ef8; }
QPushButton:flat, QPushButton[flat="true"] { background: transparent; border: 0; color: #6a7080; padding: 3px 7px; }
QPushButton:flat:hover { color: #1f2430; background: #dde1ea; border-radius: 6px; }

__COMMON_INPUT_BASE__
/* 行内重命名：22px 行高内必须完整显示字形，去掉通用输入框的上下大 padding */
QLineEdit#inlineRename { padding: 0 3px; border-radius: 3px; }
__COMMON_COMBO__
QLineEdit:focus, QComboBox:focus, QSpinBox:focus { border-color: #3b82f6; }
QPlainTextEdit#codePreview { font-family: Consolas, monospace; }
QComboBox::drop-down { border: 0; width: 18px; }
QComboBox QAbstractItemView {
    background: #ffffff; border: 1px solid #c9cdd8;
    selection-background-color: #e3ecfd; selection-color: #1f2430;
    outline: 0; font-size: 11px;
}

QTreeWidget, QTreeView, QListWidget {
    background: #f7f8fb; border: 1px solid #d5d9e2; border-radius: 8px;
    outline: 0; font-size: 11.5px;
}
QTreeView::item, QListWidget::item { padding: 2px 4px; border-radius: 4px; }
QTreeView::item:selected, QListWidget::item:selected { background: #d6e4fc; color: #1f2430; }
QTreeView::item:hover, QListWidget::item:hover { background: #eceff5; }
QHeaderView::section {
    background: #e9ebf2; color: #6a7080; border: 0;
    border-right: 1px solid #d5d9e2; border-bottom: 1px solid #d5d9e2;
    padding: 4px 6px; font-size: 10.5px; font-weight: 600;
}
QTableView {
    background: #f7f8fb; border: 0; gridline-color: #e6e8ef;
    outline: 0; font-size: 11.5px;
    selection-background-color: #d6e4fc; selection-color: #1f2430;
}
QTableView::item { padding: 1px 4px; }
QTableView QTableCornerButton::section { background: #e9ebf2; border: 0; }

QTabBar::tab {
    background: #e6e9f0;
    border: 1px solid #d0d5e0;
    border-top-left-radius: 8px; border-top-right-radius: 8px;
    border-bottom-left-radius: 6px; border-bottom-right-radius: 6px;
    padding: 4px 12px; font-size: 11px; margin-right: 4px; margin-top: 2px;
    min-width: 120px; max-width: 150px; text-align: left;
}
QTabBar::tab:hover { background: #dde2ec; border-color: #b6bdd0; }
QTabBar::tab:selected { background: #ffffff; border-color: #b9c6dc; color: #1f2430; }
QTabWidget::pane { border: 0; border-top: 1px solid #d5d9e2; }

__COMMON_MENU_BAR__

QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: #c3c9d6; border-radius: 4px; min-height: 24px; }
QScrollBar::handle:vertical:hover { background: #a9b1c2; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }
QScrollBar::handle:horizontal { background: #c3c9d6; border-radius: 4px; min-width: 24px; }
QScrollBar::handle:horizontal:hover { background: #a9b1c2; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }

QProgressBar {
    background: #e4e7ef; border: 1px solid #c9cdd8; border-radius: 6px;
    text-align: center; color: #6a7080; font-size: 10px; height: 14px;
}
QProgressBar::chunk { background: #3b82f6; border-radius: 5px; }

__COMMON_TOOLTIP__
FilePane { border: 1px solid transparent; }
FilePane[active="true"] { border: 2px solid #b9c6dc; border-radius: 6px; background: rgba(150,170,205,0.08); }
QMessageBox { background: #f4f5f9; }
QCheckBox, QRadioButton { background: transparent; color: #3a3f4d; spacing: 5px; font-size: 11px; }
QToolButton#upStrip { background: #dde2ec; border: 0; color: #6a7080; font-size: 10px; padding: 0; }
QToolButton#upStrip:hover { background: #d6e4fc; color: #1f2430; }
/* 虚拟视图（智能搜索 / 标签聚合）：浅色下用低饱和蓝，和目录段明确区分 */
QToolButton[virtual="true"] { color: #1d4ed8; background: #e3ecfd; border-radius: 4px; }
QToolButton[virtual="true"]:disabled { color: #4569a8; background: transparent; }
QToolButton[virtual="true"]:hover { color: #143b9c; background: #d6e4fc; }
QPlainTextEdit#viewerText {
    background: #ffffff; border: 0; color: #2a2e3a;
    font-family: Consolas, monospace; font-size: 11px;
}
QLabel#driveInfo { color: #3a3f4d; font-size: 9.5px; padding: 0 6px; }
QTableView::item:selected { background: #d6e4fc; color: #1f2430; }
""", font_macro=False, light=True) + "\n" + expand_qss(
    "__COMMON_LIGHT_BASE__", light=True)


# ---- 驱动器占用条：渐变色值集中令牌 -------------------------------------
# 占用条按百分比动态生成 QSS，无法用静态属性表达；色值与模板统一收在这里，
# pane.py 只调用 drive_info_qss()，不再内联 qlineargradient 与硬编码颜色。
DRIVE_USAGE_TOKENS = {
    "dark": {"ok": "#3b82f6", "warn": "#a17c26", "danger": "#a8483c",
             "bg": "#242836", "fg": "#aab1c2"},
    "light": {"ok": "#2563eb", "warn": "#b45309", "danger": "#b91c1c",
              "bg": "#dde2ec", "fg": "#3a3f4d"},
}
_DRIVE_GRADIENT_QSS = (
    "QLabel#driveInfo{{background:qlineargradient(x1:0,y1:0,x2:1,y2:0,"
    "stop:0 {color}, stop:{p:.3f} {color}, stop:{p2:.3f} {bg});"
    "border-radius:4px;color:{fg};font-size:9.5px;padding:0 6px;}}"
)


def drive_info_qss(pct, theme="dark"):
    """按占用率生成驱动器信息条 QSS；色值只取自 DRIVE_USAGE_TOKENS。"""
    tok = DRIVE_USAGE_TOKENS.get(theme) or DRIVE_USAGE_TOKENS["dark"]
    color = tok["ok"] if pct < 80 else (tok["warn"] if pct < 92 else tok["danger"])
    p = min(max(pct, 0), 99) / 100.0
    return _DRIVE_GRADIENT_QSS.format(color=color, p=p, p2=p + 0.001,
                                      bg=tok["bg"], fg=tok["fg"])
