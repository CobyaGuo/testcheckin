# -*- coding: utf-8 -*-
"""CommandMap 本地命令面板：图标工厂：类型图标 / emoji 树图标 / 窗口图标。"""
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPixmap, QPen
from PySide6.QtWidgets import QApplication

try:
    from ..common.icons import (glyph_pixmap as _glyph_pixmap, glyph_icon, type_pixmap,
                                type_icon, emoji_font_available)
except ImportError:
    from common.icons import (glyph_pixmap as _glyph_pixmap, glyph_icon, type_pixmap,
                              type_icon, emoji_font_available)

# ---- 左树图标：emoji 渲染成 16px 小 QIcon（对齐 filemap 原生树风格）----
# 原生 QTreeWidget 用 setIcon 显示，不再自绘大 emoji / 虚线大括号 / 彩色分区框。
_NAV_ICON_CACHE = {}


def nav_icon(glyph):
    """把 emoji 字形缓存成 16px QIcon；空字形返回空 QIcon（不占位）。"""
    glyph = glyph or ""
    if glyph in _NAV_ICON_CACHE:
        return _NAV_ICON_CACHE[glyph]
    ic = QIcon()
    if glyph:
        # 16px QPixmap(16, 16) 由公共 glyph_pixmap 绘制并缓存，字号下限 13 与旧版一致。
        ic.addPixmap(_glyph_pixmap(glyph, 16, min_pixel=13))
    _NAV_ICON_CACHE[glyph] = ic
    return ic


# ---- 左树分区矢量图标：QPainter 纯路径，不再用 emoji（缺字体渲染成方框）----
# 色值集中在深/浅两套调色板（与公共 type_pixmap 同一约定），不在绘制函数里内联。
_SECTION_PALETTES = {
    "dark": {"stroke": "#8b93a5", "accent": "#7cb0ff", "fill": "#1f3050"},
    "light": {"stroke": "#596176", "accent": "#1d4ed8", "fill": "#e2e8f0"},
}
_SECTION_ICON_CACHE = {}

# 左树分区恢复 emoji 观感；缺字体时自动走下方 QPainter 矢量路径。
_SECTION_EMOJI = {
    "freq": "🔥", "recent": "🕒", "sets": "📁", "set": "📁", "folder": "📁",
    "smart": "⭐", "smarts": "⭐", "tags": "🏷️", "tag": "🏷️",
    "link": "🌐", "links": "🌐", "all": "📊", "stats": "📊",
    "cmd": "📄", "command": "⌨️", "new": "➕", "send": "➤",
}


def _section_theme():
    try:
        app = QApplication.instance()
        if app is not None and app.property("theme") == "light":
            return "light"
    except Exception:
        pass
    return "dark"


def clear_section_icon_cache(theme=None):
    """主题切换时清缓存（与公共 clear_type_icon_cache 同款语义）。"""
    if theme is None:
        _SECTION_ICON_CACHE.clear()
    else:
        for key in [k for k in _SECTION_ICON_CACHE if k[2] == theme]:
            _SECTION_ICON_CACHE.pop(key, None)


def section_icon(kind, size=16):
    """按分区/节点语义返回图标：emoji 优先，缺字体时回退 QPainter 矢量。"""
    kind = kind or ""
    size = int(size)
    glyph = _SECTION_EMOJI.get(kind, "")
    if glyph and emoji_font_available():
        return glyph_icon(glyph, size, min_pixel=13)
    theme = _section_theme()
    key = (kind, size, theme)
    icon = _SECTION_ICON_CACHE.get(key)
    if icon is not None:
        return icon
    pal = _SECTION_PALETTES[theme]
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    pen = QPen(QColor(pal["stroke"]), max(1.2, size / 12.0))
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    s = float(size)
    if kind == "freq":                       # 上升柱：常用
        p.setBrush(QColor(pal["accent"]))
        p.setPen(Qt.NoPen)
        for idx, height in enumerate((0.34, 0.6, 0.86)):
            p.drawRoundedRect(QRectF(2 + idx * (s - 4) / 3, s - 2 - height * (s - 4),
                                     (s - 7) / 3, height * (s - 4)), 1.2, 1.2)
    elif kind == "recent":                   # 时钟：最近
        p.drawEllipse(QRectF(2, 2, s - 4, s - 4))
        p.drawLine(s / 2, s / 2, s / 2, 4)
        p.drawLine(s / 2, s / 2, s - 5, s / 2)
    elif kind in ("sets", "set", "folder"):  # 层叠文件夹：收藏集
        p.drawRoundedRect(QRectF(3, 4, s - 8, s - 8), 1.6, 1.6)
        p.drawLine(4, s - 3, s - 4, s - 3)
        if kind == "sets":
            p.drawRoundedRect(QRectF(2, 2, s - 7, s - 8), 1.6, 1.6)
    elif kind in ("smart", "smarts"):        # 星形：智能视图/文件夹
        import math
        pts = []
        for idx in range(10):
            angle = math.pi / 2 + idx * math.pi / 5
            radius = (s - 4) / 2 if idx % 2 == 0 else (s - 4) / 5
            pts.append((s / 2 + radius * math.cos(angle),
                        s / 2 - radius * math.sin(angle)))
        for idx in range(10):
            p.drawLine(pts[idx][0], pts[idx][1],
                       pts[(idx + 1) % 10][0], pts[(idx + 1) % 10][1])
    elif kind == "link":                     # 链环：链接入口
        for cx, cy in (s * 0.38, s * 0.54), (s * 0.62, s * 0.46):
            p.save()
            p.translate(cx, cy)
            p.rotate(-45)
            p.drawEllipse(QRectF(-s * 0.22, -s * 0.13, s * 0.44, s * 0.26))
            p.restore()
    elif kind == "tag":                      # 标签牌：命令分类
        path = QPainterPath()
        path.moveTo(2, 4)
        path.lineTo(s * 0.62, 4)
        path.lineTo(s - 2, s / 2)
        path.lineTo(s * 0.62, s - 3)
        path.lineTo(2, s - 3)
        path.closeSubpath()
        p.drawPath(path)
        p.drawEllipse(QRectF(4.5, s / 2 - 1.5, 3, 3))
    else:                                    # 兜底圆点
        p.setBrush(QColor(pal["stroke"]))
        p.drawEllipse(QRectF(4, 4, s - 8, s - 8))
    p.end()
    icon = QIcon(pm)
    _SECTION_ICON_CACHE[key] = icon
    return icon


# ---- 命令类型图标：shell / cmd / python / open 各自一眼可辨，不再用 emoji ----
# QPainter 代码绘制，无外部资产依赖；按 (类型, 像素尺寸) 缓存 QPixmap。
_TYPE_PIXMAP_CACHE = {}


# type_pixmap / type_icon 已迁至 lib.common.icons；保留符号供现有导入使用。

def make_app_icon():
    """代码绘制窗口/任务栏图标（无外部资产文件）：终端卡片 + 红黄绿圆点 + 提示符与光标。"""
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QIcon, QPainter, QPixmap, QPen

    pm = QPixmap(128, 128)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    # 圆角终端卡片
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#111a2c"))
    p.drawRoundedRect(QRectF(6, 6, 116, 116), 26, 26)
    # 顶部标题条（上圆角，下补直角）
    p.setBrush(QColor("#1d2b4a"))
    p.drawRoundedRect(QRectF(6, 6, 116, 36), 26, 26)
    p.drawRect(QRectF(6, 26, 116, 16))
    for idx, color in enumerate(("#ff6b6b", "#f5c04e", "#3ddc97")):
        p.setBrush(QColor(color))
        p.drawEllipse(QRectF(22 + idx * 16, 19, 10, 10))
    # 提示符 ">"
    p.setPen(QPen(QColor("#e8eef9"), 9, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.drawLine(32, 62, 54, 80)
    p.drawLine(54, 80, 32, 98)
    # 光标 "_"
    p.setPen(QPen(QColor("#4f8dff"), 9, Qt.SolidLine, Qt.RoundCap))
    p.drawLine(64, 98, 94, 98)
    p.end()
    return QIcon(pm)


