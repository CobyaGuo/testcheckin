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

# ---- 运行中指示图标：中栏卡片专用，绿色圆底 + 白色播放三角 ----
# 纯 QPainter 绘制，不依赖 emoji 字体；颜色固定，深浅主题都醒目且无需切主题清缓存。
_RUNNING_PIXMAP_CACHE = {}


def running_pixmap(size=16):
    """运行中图标；按尺寸缓存，返回非空 QPixmap。"""
    size = int(size)
    cached = _RUNNING_PIXMAP_CACHE.get(size)
    if cached is not None:
        return cached
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    s = float(size)
    p.setPen(QPen(QColor("#15803d"), max(1.0, s / 12.0)))
    p.setBrush(QColor("#22c55e"))
    p.drawEllipse(QRectF(0.8, 0.8, s - 1.6, s - 1.6))
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#ffffff"))
    tri = QPainterPath()
    tri.moveTo(s * 0.36, s * 0.27)
    tri.lineTo(s * 0.74, s * 0.50)
    tri.lineTo(s * 0.36, s * 0.73)
    tri.closeSubpath()
    p.drawPath(tri)
    p.end()
    _RUNNING_PIXMAP_CACHE[size] = pm
    return pm


_APP_ICON = None


def make_app_icon():
    """进程内唯一 QIcon（单例）：终端卡片 + 红黄绿圆点 + 提示符与光标。

    慢机器上任务栏图标偶发显示默认 python 图标的两个成因：
    1) 入口 AppUserModelID 注册晚于首个窗口创建（已在 CommandMap.pyw 顶部修复）；
    2) 单一 128px pixmap 在高 DPI / 小图标位缩放失败。这里按 16/32/48/64/128
       多尺寸绘制并单例复用，保证任务栏/Alt+Tab/资源管理器都取到可用尺寸。
    """
    global _APP_ICON
    if _APP_ICON is not None and not _APP_ICON.isNull():
        return _APP_ICON
    from PySide6.QtGui import QIcon, QPainter, QPixmap, QPen

    icon = QIcon()
    for sz in (16, 32, 48, 64, 128):
        s = sz / 128.0
        pm = QPixmap(sz, sz)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#111a2c"))
        p.drawRoundedRect(QRectF(6 * s, 6 * s, 116 * s, 116 * s), 26 * s, 26 * s)
        p.setBrush(QColor("#1d2b4a"))
        p.drawRoundedRect(QRectF(6 * s, 6 * s, 116 * s, 36 * s), 26 * s, 26 * s)
        p.drawRect(QRectF(6 * s, 26 * s, 116 * s, 16 * s))
        for idx, color in enumerate(("#ff6b6b", "#f5c04e", "#3ddc97")):
            p.setBrush(QColor(color))
            p.drawEllipse(QRectF((22 + idx * 16) * s, 19 * s, 10 * s, 10 * s))
        p.setPen(QPen(QColor("#e8eef9"), 9 * s, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawLine(32 * s, 62 * s, 54 * s, 80 * s)
        p.drawLine(54 * s, 80 * s, 32 * s, 98 * s)
        p.setPen(QPen(QColor("#4f8dff"), 9 * s, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(64 * s, 98 * s, 94 * s, 98 * s)
        p.end()
        icon.addPixmap(pm)
    _APP_ICON = icon
    return icon


