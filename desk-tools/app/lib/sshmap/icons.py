# -*- coding: utf-8 -*-
"""SSHMap：左树矢量图标与窗口图标（纯 QPainter 绘制，不依赖字体）。"""
from .common import *

# ---------------------------------------------------------------------------
# 矢量图标：纯 QPainter 绘制，禁用 emoji（offscreen/缺字体环境会渲染成方框）
# ---------------------------------------------------------------------------
_ICON_CACHE = {}


def nav_icon(kind, size=16):
    """按导航分区返回 QIcon；图形与 CommandMap 类型图标同一套手绘风格。"""
    key = (kind, size)
    icon = _ICON_CACHE.get(key)
    if icon is not None:
        return icon
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    c = "#8b93a5"
    pen = QPen(QColor(c), 1.6)
    pen.setCapStyle(Qt.RoundCap)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    s = float(size)
    if kind == "stats":                       # 四格统计
        p.drawRoundedRect(QRectF(2, 2, s - 4, s - 4), 3, 3)
        p.drawLine(s / 2, 2, s / 2, s - 2)
        p.drawLine(2, s / 2, s - 2, s / 2)
    elif kind == "frequent":                  # 上升柱
        for i, h in enumerate((0.35, 0.6, 0.85)):
            p.setBrush(QColor("#7cb0ff"))
            p.drawRoundedRect(QRectF(3 + i * (s - 6) / 3, s - 2 - h * (s - 5),
                                     (s - 8) / 3, h * (s - 5)), 1.2, 1.2)
    elif kind == "recent":                    # 时钟
        p.drawEllipse(QRectF(2, 2, s - 4, s - 4))
        p.drawLine(s / 2, s / 2, s / 2, 4)
        p.drawLine(s / 2, s / 2, s - 4, s / 2)
    elif kind == "sets":                      # 层叠收藏
        p.drawRoundedRect(QRectF(3, 4, s - 8, s - 9), 2, 2)
        p.drawLine(4, s - 3, s - 3, s - 3)
    elif kind == "smarts":                    # 星形智能
        import math
        pts = []
        for i in range(10):
            ang = math.pi / 2 + i * math.pi / 5
            r = (s - 4) / 2 if i % 2 == 0 else (s - 4) / 5
            pts.append((s / 2 + r * math.cos(ang), s / 2 - r * math.sin(ang)))
        for i in range(10):
            p.drawLine(pts[i][0], pts[i][1], pts[(i + 1) % 10][0], pts[(i + 1) % 10][1])
    elif kind == "tags":                      # 标签牌
        p.drawRoundedRect(QRectF(2, 4, s - 5, s - 7), 2, 2)
        p.drawEllipse(QRectF(4, 6, 3, 3))
    elif kind == "hosts":                     # 服务器
        p.drawRoundedRect(QRectF(2, 3, s - 4, 5), 1.5, 1.5)
        p.drawRoundedRect(QRectF(2, s - 8, s - 4, 5), 1.5, 1.5)
        p.drawEllipse(QRectF(3.5, 4.5, 2, 2))
        p.drawEllipse(QRectF(3.5, s - 6.5, 2, 2))
    elif kind == "commands":                  # 终端 >_
        p.drawLine(3, 5, s - 5, s / 2)
        p.drawLine(s - 5, s / 2, 3, s - 4)
        p.drawLine(s / 2, s - 4, s - 3, s - 4)
    elif kind == "sessions":                  # 链路
        p.drawEllipse(QRectF(2, s / 2 - 3, 6, 6))
        p.drawEllipse(QRectF(s - 8, s / 2 - 3, 6, 6))
        p.drawLine(8, s / 2, s - 8, s / 2)
    elif kind == "new":                       # 加号
        p.drawLine(s / 2, 3, s / 2, s - 3)
        p.drawLine(3, s / 2, s - 3, s / 2)
    elif kind == "send":                      # 发送箭头
        p.drawLine(3, s / 2, s - 4, s / 2)
        p.drawLine(s - 8, 3, s - 3, s / 2)
        p.drawLine(s - 8, s - 3, s - 3, s / 2)
    elif kind == "fill":                      # 填入（向下箭头）
        p.drawLine(s / 2, 3, s / 2, s - 5)
        p.drawLine(3, s - 9, s / 2, s - 4)
        p.drawLine(s - 3, s - 9, s / 2, s - 4)
    elif kind == "risk":                      # 警示三角
        p.drawLine(s / 2, 2, s - 2, s - 3)
        p.drawLine(s - 2, s - 3, 2, s - 3)
        p.drawLine(2, s - 3, s / 2, 2)
        p.drawLine(s / 2, 6, s / 2, s - 6)
        p.drawPoint(s / 2, s - 4)
    else:                                     # 默认圆点
        p.setBrush(QColor(c))
        p.drawEllipse(QRectF(4, 4, s - 8, s - 8))
    p.end()
    icon = QIcon(pm)
    _ICON_CACHE[key] = icon
    return icon


# ---------------------------------------------------------------------------
# 左树图标：与 CommandMap 同款 16px 字形图标；类别映射固定，配色由系统字体给出。
# 按钮/工具栏仍用上面的纯路径 nav_icon，避免在缺字体环境里出现方框。
# ---------------------------------------------------------------------------
_GLYPH_ICON_CACHE = {}
_NAV_GLYPH = {
    "stats": "📊", "frequent": "⚡", "recent": "🕒", "sets": "📁",
    "smarts": "🧠", "smart": "🔍", "tags": "🏷️", "hosts": "🖥️",
    "commands": "💻", "sessions": "🔗", "env": "📂", "group": "🏷️",
}


def glyph_icon(glyph, size=16):
    """把 emoji 字形缓存为 size×size QIcon（与 CommandMap nav_icon 同法）。"""
    key = (glyph, int(size))
    icon = _GLYPH_ICON_CACHE.get(key)
    if icon is not None:
        return icon
    pm = QPixmap(int(size), int(size))
    pm.fill(Qt.transparent)
    pa = QPainter(pm)
    pa.setRenderHint(QPainter.TextAntialiasing, True)
    font = QFont()
    try:
        font.setFamilies(["Segoe UI Emoji", "Apple Color Emoji",
                          "Noto Color Emoji", "Segoe UI Symbol"])
    except AttributeError:
        font.setFamily("Segoe UI Emoji")
    font.setPixelSize(max(9, int(size * 0.82)))
    pa.setFont(font)
    pa.drawText(QRect(0, 0, int(size), int(size)), Qt.AlignCenter, glyph)
    pa.end()
    icon = QIcon(pm)
    _GLYPH_ICON_CACHE[key] = icon
    return icon


def section_icon(kind, size=16):
    """左树分区/分组图标；未映射的类别回落纯路径图标。"""
    glyph = _NAV_GLYPH.get(kind)
    return glyph_icon(glyph, size) if glyph else nav_icon(kind, size)


# ---- 命令类型图标：shell / cmd / python / open 与 CommandMap 同一套手绘风格 ----
_TYPE_PIXMAP_CACHE = {}


def type_pixmap(typ, size=16):
    """返回 size×size 类型图标；纯 QPainter 路径绘制，不依赖字体。"""
    typ = (typ or "").lower()
    if typ not in ("shell", "cmd", "python", "open", "file"):
        typ = "file"
    key = (typ, int(size))
    if key in _TYPE_PIXMAP_CACHE:
        return _TYPE_PIXMAP_CACHE[key]
    from PySide6.QtGui import QPainterPath
    pm = QPixmap(int(size), int(size))
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setRenderHint(QPainter.TextAntialiasing, True)
    s = float(size)
    p.setPen(QPen(QColor("#3d4b63"), max(1.0, s / 16.0)))
    p.setBrush(QColor("#111a2c"))
    p.drawRoundedRect(QRectF(0.6, 0.6, s - 1.2, s - 1.2), s * 0.18, s * 0.18)
    if typ == "shell":
        w = max(1.3, s / 11.0)
        p.setPen(QPen(QColor("#4ade80"), w, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawLine(QRectF(s * 0.25, s * 0.31, s * 0.18, s * 0.17).center(),
                   QRectF(s * 0.47, s * 0.50, 0, 0).center())
        p.drawLine(QRectF(s * 0.47, s * 0.50, 0, 0).center(),
                   QRectF(s * 0.25, s * 0.69, s * 0.18, s * 0.17).center())
        p.setPen(QPen(QColor("#93c5fd"), w, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(s * 0.58, s * 0.70, s * 0.80, s * 0.70)
    elif typ == "cmd":
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#17408b"))
        p.drawRoundedRect(QRectF(1.0, 1.0, s - 2.0, s - 2.0), s * 0.14, s * 0.14)
        w = max(1.0, s / 13.0)
        p.setPen(QPen(QColor("#ffffff"), w, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawArc(QRectF(s * 0.12, s * 0.27, s * 0.32, s * 0.46), 45 * 16, 290 * 16)
        for cy in (s * 0.43, s * 0.62):
            p.drawEllipse(QRectF(s * 0.47, cy, w * 0.9, w * 0.9))
        p.drawLine(s * 0.59, s * 0.34, s * 0.72, s * 0.70)
        p.drawLine(s * 0.77, s * 0.39, s * 0.90, s * 0.52)
        p.drawLine(s * 0.90, s * 0.52, s * 0.77, s * 0.65)
    elif typ == "python":
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#1b2434"))
        p.drawRoundedRect(QRectF(1.0, 1.0, s - 2.0, s - 2.0), s * 0.14, s * 0.14)
        upper = QPainterPath()
        upper.moveTo(s * 0.22, s * 0.55)
        upper.cubicTo(s * 0.22, s * 0.25, s * 0.52, s * 0.22, s * 0.62, s * 0.35)
        upper.cubicTo(s * 0.70, s * 0.45, s * 0.74, s * 0.47, s * 0.78, s * 0.40)
        p.setPen(QPen(QColor("#5aa9e6"), max(1.4, s * 0.17),
                      Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPath(upper)
        lower = QPainterPath()
        lower.moveTo(s * 0.78, s * 0.45)
        lower.cubicTo(s * 0.78, s * 0.75, s * 0.48, s * 0.78, s * 0.38, s * 0.65)
        lower.cubicTo(s * 0.30, s * 0.55, s * 0.26, s * 0.53, s * 0.22, s * 0.60)
        p.setPen(QPen(QColor("#ffd43b"), max(1.4, s * 0.17),
                      Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPath(lower)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#ffffff"))
        p.drawEllipse(QRectF(s * 0.70, s * 0.32, s * 0.12, s * 0.12))
        p.drawEllipse(QRectF(s * 0.18, s * 0.56, s * 0.12, s * 0.12))
    elif typ == "open":
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#3b82f6"))
        p.drawEllipse(QRectF(s * 0.15, s * 0.15, s * 0.70, s * 0.70))
        p.setPen(QPen(QColor("#e8f0ff"), max(1.0, s / 18.0)))
        p.drawEllipse(QRectF(s * 0.33, s * 0.15, s * 0.34, s * 0.70))
        p.drawLine(s * 0.16, s * 0.50, s * 0.84, s * 0.50)
    else:
        p.setPen(QPen(QColor("#9fb3cc"), max(1.0, s / 16.0)))
        p.setBrush(QColor("#243149"))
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
    return QIcon(type_pixmap(typ, size))


def make_app_icon():
    """代码绘制窗口/任务栏图标（无外部资产文件）：终端卡片 + 提示符 + 绿色链路徽标（SSH 连接）。"""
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
    p.drawLine(32, 60, 54, 78)
    p.drawLine(54, 78, 32, 96)
    # 光标 "_"
    p.setPen(QPen(QColor("#3ddc97"), 9, Qt.SolidLine, Qt.RoundCap))
    p.drawLine(64, 96, 90, 96)
    # 右下角绿色圆徽 + 链环（连接/链路意象）
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#3ddc97"))
    p.drawEllipse(QRectF(88, 84, 32, 32))
    chain_pen = QPen(QColor("#0d1017"), 4.5)
    p.setPen(chain_pen)
    p.setBrush(Qt.NoBrush)
    for cx, cy in ((99.5, 103.5), (108.5, 96.5)):
        p.save()
        p.translate(cx, cy)
        p.rotate(-45)
        p.drawEllipse(QRectF(-9, -5.5, 18, 11))
        p.restore()
    p.end()
    return QIcon(pm)
