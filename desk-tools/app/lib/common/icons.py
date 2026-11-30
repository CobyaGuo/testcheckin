# -*- coding: utf-8 -*-
"""公共图标绘制：类型图标（纯 QPainter 路径）+ emoji 字形图标。

CommandMap 与 SSHMap 的 type_pixmap 原本逐行相同；三模块的 emoji 绘制也只
差字号下限。这里统一实现，模块入口只做缓存与别名，视觉输出保持不变。
"""
import os

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import (
    QBrush, QColor, QFont, QIcon, QPainter, QPainterPath, QPen, QPixmap,
)

_GLYPH_PIXMAP_CACHE = {}
_GLYPH_ICON_CACHE = {}
_TYPE_PIXMAP_CACHE = {}

_EMOJI_FAMILIES = ["Segoe UI Emoji", "Apple Color Emoji",
                   "Noto Color Emoji", "Segoe UI Symbol"]

# 产品决策：UI 图标恢复 emoji 字形；矢量绘制保留为缺字体环境的回退，
# 避免旧版缺字体时渲染成方框。类型 emoji 与矢量类型一一对应。
_TYPE_EMOJI = {
    "shell": "🖥️", "cmd": "💻", "python": "🐍",
    "open": "🌐", "file": "📄",
}
_EMOJI_FONT_OK = None


def emoji_font_available():
    """系统是否装了 emoji 字体；缺字体时调用方应回退到 QPainter 矢量图标。"""
    global _EMOJI_FONT_OK
    if _EMOJI_FONT_OK is None:
        try:
            from PySide6.QtGui import QFontDatabase  # noqa: F401
            from PySide6.QtWidgets import QApplication
            if QApplication.instance() is None:
                return False          # QFontDatabase 需要 app；不缓存，等 app 建好再判
            families = {str(f).lower() for f in QFontDatabase.families()}
            _EMOJI_FONT_OK = any(str(f).lower() in families for f in _EMOJI_FAMILIES)
        except Exception:
            return False              # 异常也不缓存，避免测试/嵌入方提前触发后永久降级
        if not _EMOJI_FONT_OK and os.name == "nt":
            # Windows 的 Segoe UI Emoji 有时不出现在 families() 里（fallback 字体），
            # 直接认字体文件，避免明明有 emoji 却退回矢量。
            windir = os.environ.get("WINDIR", r"C:\Windows")
            _EMOJI_FONT_OK = any(
                os.path.exists(os.path.join(windir, "Fonts", name))
                for name in ("seguiemj.ttf", "seguiemj.ttc"))
    return _EMOJI_FONT_OK

# 类型图标底色/描边按主题取色，缓存键必须带上主题；浅色主题沿用 FileMap 的
# 米灰纸感（#f3f6fb 底、#9aa6b8 边），不再把深色板 #111a2c 硬编码进去。
_TYPE_PALETTES = {
    "dark": {
        "border": "#3d4b63", "plate": "#111a2c",
        "prompt": "#4ade80", "caret": "#93c5fd",
        "cmd_bg": "#17408b", "cmd_fg": "#ffffff",
        "py_bg": "#1b2434", "py_blue": "#5aa9e6", "py_yellow": "#ffd43b",
        "globe": "#3b82f6", "globe_line": "#e8f0ff",
        "file_border": "#9fb3cc", "file_bg": "#243149",
    },
    "light": {
        "border": "#9aa6b8", "plate": "#f3f6fb",
        "prompt": "#15803d", "caret": "#1d4ed8",
        "cmd_bg": "#17408b", "cmd_fg": "#ffffff",
        "py_bg": "#e8eef8", "py_blue": "#1d6fb8", "py_yellow": "#b07d00",
        "globe": "#2563eb", "globe_line": "#e8f0ff",
        "file_border": "#64748b", "file_bg": "#e2e8f0",
    },
}


def _current_theme():
    try:
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance()
        if app is not None and app.property("theme") == "light":
            return "light"
    except Exception:
        pass
    return "dark"


def clear_type_icon_cache(theme=None):
    """主题切换时清类型图标缓存；theme=None 清全部。"""
    if theme is None:
        _TYPE_PIXMAP_CACHE.clear()
    else:
        for key in [k for k in _TYPE_PIXMAP_CACHE if k[2] == theme]:
            _TYPE_PIXMAP_CACHE.pop(key, None)


def glyph_pixmap(glyph, size=16, *, min_pixel=8):
    """把 emoji 字形画成透明底 pixmap；min_pixel 保留三模块原有字号下限。"""
    size = int(size)
    key = (glyph, size, int(min_pixel))
    if key in _GLYPH_PIXMAP_CACHE:
        return _GLYPH_PIXMAP_CACHE[key]
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.TextAntialiasing, True)
    font = QFont()
    try:
        font.setFamilies(_EMOJI_FAMILIES)
    except AttributeError:                       # 旧版 PySide6
        font.setFamily("Segoe UI Emoji")
    font.setPixelSize(max(int(min_pixel), int(size * 0.82)))
    p.setFont(font)
    p.drawText(QRectF(0, 0, size, size), Qt.AlignCenter, glyph)
    p.end()
    _GLYPH_PIXMAP_CACHE[key] = pm
    return pm


def glyph_icon(glyph, size=16, *, min_pixel=8):
    """glyph_pixmap 的 QIcon 形式；空字形返回空 QIcon，不占位。"""
    if not glyph:
        return QIcon()
    size = int(size)
    key = (glyph, size, int(min_pixel))
    if key in _GLYPH_ICON_CACHE:
        return _GLYPH_ICON_CACHE[key]
    icon = QIcon(glyph_pixmap(glyph, size, min_pixel=min_pixel))
    _GLYPH_ICON_CACHE[key] = icon
    return icon


def type_pixmap(typ, size=16):
    r"""返回 size×size 的类型图标：终端(shell) / CMD(C:\>) / Python(Py) / 地球(open)。"""
    typ = (typ or "").lower()
    if typ not in ("shell", "cmd", "python", "open", "file"):
        typ = "file"
    theme = _current_theme()
    key = (typ, int(size), theme)
    if key in _TYPE_PIXMAP_CACHE:
        return _TYPE_PIXMAP_CACHE[key]
    pal = _TYPE_PALETTES[theme]

    pm = QPixmap(int(size), int(size))
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setRenderHint(QPainter.TextAntialiasing, True)
    s = float(size)
    p.setPen(QPen(QColor(pal["border"]), max(1.0, s / 16.0)))
    p.setBrush(QBrush(QColor(pal["plate"])))
    p.drawRoundedRect(QRectF(0.6, 0.6, s - 1.2, s - 1.2), s * 0.18, s * 0.18)

    if typ == "shell":
        # 终端：绿色 >_ 提示符（一眼识别为 shell）
        w = max(1.3, s / 11.0)
        p.setPen(QPen(QColor(pal["prompt"]), w, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawLine(QRectF(s * 0.25, s * 0.31, s * 0.18, s * 0.17).center(),
                   QRectF(s * 0.47, s * 0.50, 0, 0).center())
        p.drawLine(QRectF(s * 0.47, s * 0.50, 0, 0).center(),
                   QRectF(s * 0.25, s * 0.69, s * 0.18, s * 0.17).center())
        p.setPen(QPen(QColor(pal["caret"]), w, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(s * 0.58, s * 0.70, s * 0.80, s * 0.70)
    elif typ == "cmd":
        # Windows CMD：蓝底 + 手绘 C:\>（不用字体，避免缺字渲染成方框）
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(pal["cmd_bg"]))
        p.drawRoundedRect(QRectF(1.0, 1.0, s - 2.0, s - 2.0), s * 0.14, s * 0.14)
        w = max(1.0, s / 13.0)
        p.setPen(QPen(QColor(pal["cmd_fg"]), w, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawArc(QRectF(s * 0.12, s * 0.27, s * 0.32, s * 0.46), 45 * 16, 290 * 16)
        for cy in (s * 0.43, s * 0.62):
            p.drawEllipse(QRectF(s * 0.47, cy, w * 0.9, w * 0.9))
        p.drawLine(s * 0.59, s * 0.34, s * 0.72, s * 0.70)
        p.drawLine(s * 0.77, s * 0.39, s * 0.90, s * 0.52)
        p.drawLine(s * 0.90, s * 0.52, s * 0.77, s * 0.65)
    elif typ == "python":
        # Python：官方蓝黄双蛇（纯路径，不依赖字体，小尺寸也一眼可认）
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(pal["py_bg"]))
        p.drawRoundedRect(QRectF(1.0, 1.0, s - 2.0, s - 2.0), s * 0.14, s * 0.14)
        upper = QPainterPath()
        upper.moveTo(s * 0.22, s * 0.55)
        upper.cubicTo(s * 0.22, s * 0.25, s * 0.52, s * 0.22, s * 0.62, s * 0.35)
        upper.cubicTo(s * 0.70, s * 0.45, s * 0.74, s * 0.47, s * 0.78, s * 0.40)
        p.setPen(QPen(QColor(pal["py_blue"]), max(1.4, s * 0.17),
                      Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPath(upper)
        lower = QPainterPath()
        lower.moveTo(s * 0.78, s * 0.45)
        lower.cubicTo(s * 0.78, s * 0.75, s * 0.48, s * 0.78, s * 0.38, s * 0.65)
        lower.cubicTo(s * 0.30, s * 0.55, s * 0.26, s * 0.53, s * 0.22, s * 0.60)
        p.setPen(QPen(QColor(pal["py_yellow"]), max(1.4, s * 0.17),
                      Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPath(lower)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#ffffff"))
        p.drawEllipse(QRectF(s * 0.70, s * 0.32, s * 0.12, s * 0.12))
        p.drawEllipse(QRectF(s * 0.18, s * 0.56, s * 0.12, s * 0.12))
    elif typ == "open":
        # 链接入口：蓝色地球 + 白色经纬线，区别于命令类型
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(pal["globe"]))
        p.drawEllipse(QRectF(s * 0.15, s * 0.15, s * 0.70, s * 0.70))
        p.setPen(QPen(QColor(pal["globe_line"]), max(1.0, s / 18.0)))
        p.drawEllipse(QRectF(s * 0.33, s * 0.15, s * 0.34, s * 0.70))
        p.drawLine(s * 0.16, s * 0.50, s * 0.84, s * 0.50)
    else:
        # 未知/普通命令：纸页折角
        p.setPen(QPen(QColor(pal["file_border"]), max(1.0, s / 16.0)))
        p.setBrush(QColor(pal["file_bg"]))
        path = QPainterPath()
        path.moveTo(s * 0.25, s * 0.12)
        path.lineTo(s * 0.65, s * 0.12)
        path.lineTo(s * 0.82, s * 0.30)
        path.lineTo(s * 0.82, s * 0.88)
        path.lineTo(s * 0.25, s * 0.88)
        path.closeSubpath()
        p.drawPath(path)
        p.drawLine(s * 0.65, s * 0.12, s * 0.65, s * 0.31)
        p.drawLine(s * 0.65, s * 0.31, s * 0.82, s * 0.31)
    p.end()
    _TYPE_PIXMAP_CACHE[key] = pm
    return pm


def type_icon(typ, size=16):
    """类型图标：优先 emoji 字形，缺字体时回退 QPainter 矢量绘制。"""
    typ = (typ or "").lower()
    if typ not in _TYPE_EMOJI:
        typ = "file"
    if emoji_font_available():
        return glyph_icon(_TYPE_EMOJI[typ], size)
    return QIcon(type_pixmap(typ, size))
