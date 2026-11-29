# -*- coding: utf-8 -*-
"""CommandMap 本地命令面板：图标工厂：类型图标 / emoji 树图标 / 窗口图标。"""
from PySide6.QtCore import QRect, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QIcon, QPainter, QPainterPath, QPixmap, QPen
from PySide6.QtWidgets import QApplication

# ---- 左树图标：emoji 渲染成 16px 小 QIcon（对齐 filemap 原生树风格）----
# 原生 QTreeWidget 用 setIcon 显示，不再自绘大 emoji / 虚线大括号 / 彩色分区框。
_NAV_ICON_CACHE = {}


def nav_icon(glyph):
    """把 emoji 字形缓存成 16px QIcon；空字形返回空 QIcon（不占位）。"""
    glyph = glyph or ""
    if glyph in _NAV_ICON_CACHE:
        return _NAV_ICON_CACHE[glyph]
    from PySide6.QtGui import QIcon, QPainter, QPixmap
    ic = QIcon()
    if glyph:
        pm = QPixmap(16, 16)
        pm.fill(Qt.transparent)
        pa = QPainter(pm)
        pa.setRenderHint(QPainter.TextAntialiasing, True)
        font = QFont()
        try:
            font.setFamilies(["Segoe UI Emoji", "Apple Color Emoji",
                              "Noto Color Emoji", "Segoe UI Symbol"])
        except AttributeError:
            font.setFamily("Segoe UI Emoji")
        font.setPixelSize(13)
        pa.setFont(font)
        pa.drawText(QRect(0, 0, 16, 16), Qt.AlignCenter, glyph)
        pa.end()
        ic.addPixmap(pm)
    _NAV_ICON_CACHE[glyph] = ic
    return ic


# ---- 命令类型图标：shell / cmd / python / open 各自一眼可辨，不再用 emoji ----
# QPainter 代码绘制，无外部资产依赖；按 (类型, 像素尺寸) 缓存 QPixmap。
_TYPE_PIXMAP_CACHE = {}


def type_pixmap(typ, size=16):
    r"""返回 size×size 的类型图标：终端(shell) / CMD(C:\>) / Python(Py) / 地球(open)。"""
    typ = (typ or "").lower()
    if typ not in ("shell", "cmd", "python", "open", "file"):
        typ = "file"
    key = (typ, int(size))
    if key in _TYPE_PIXMAP_CACHE:
        return _TYPE_PIXMAP_CACHE[key]

    pm = QPixmap(int(size), int(size))
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setRenderHint(QPainter.TextAntialiasing, True)
    s = float(size)
    p.setPen(QPen(QColor("#3d4b63"), max(1.0, s / 16.0)))
    p.setBrush(QBrush(QColor("#111a2c")))
    p.drawRoundedRect(QRectF(0.6, 0.6, s - 1.2, s - 1.2), s * 0.18, s * 0.18)

    if typ == "shell":
        # 终端：绿色 >_ 提示符（一眼识别为 shell）
        w = max(1.3, s / 11.0)
        p.setPen(QPen(QColor("#4ade80"), w, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawLine(QRectF(s * 0.25, s * 0.31, s * 0.18, s * 0.17).center(),
                   QRectF(s * 0.47, s * 0.50, 0, 0).center())
        p.drawLine(QRectF(s * 0.47, s * 0.50, 0, 0).center(),
                   QRectF(s * 0.25, s * 0.69, s * 0.18, s * 0.17).center())
        p.setPen(QPen(QColor("#93c5fd"), w, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(s * 0.58, s * 0.70, s * 0.80, s * 0.70)
    elif typ == "cmd":
        # Windows CMD：蓝底 + 手绘 C:\>（不用字体，避免缺字渲染成方框）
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
        # Python：官方蓝黄双蛇（纯路径，不依赖字体，小尺寸也一眼可认）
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
        # 链接入口：蓝色地球 + 白色经纬线，区别于命令类型
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#3b82f6"))
        p.drawEllipse(QRectF(s * 0.15, s * 0.15, s * 0.70, s * 0.70))
        p.setPen(QPen(QColor("#e8f0ff"), max(1.0, s / 18.0)))
        p.drawEllipse(QRectF(s * 0.33, s * 0.15, s * 0.34, s * 0.70))
        p.drawLine(s * 0.16, s * 0.50, s * 0.84, s * 0.50)
    else:
        # 未知/普通命令：纸页折角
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
    """类型图标的 QIcon 形式（树节点/工具栏用）。"""
    return QIcon(type_pixmap(typ, size))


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


