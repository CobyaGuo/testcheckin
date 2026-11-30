# -*- coding: utf-8 -*-
"""SSHMap：左树矢量图标与窗口图标（纯 QPainter 绘制，不依赖字体）。"""
try:
    from ..common.icons import type_pixmap, type_icon, glyph_icon, emoji_font_available
except ImportError:
    from common.icons import type_pixmap, type_icon, glyph_icon, emoji_font_available
from .common import *

# ---------------------------------------------------------------------------
# 矢量图标：纯 QPainter 绘制，禁用 emoji（offscreen/缺字体环境会渲染成方框）
# ---------------------------------------------------------------------------
_ICON_CACHE = {}

# 导航分区恢复 emoji 观感；缺字体时自动走下方 QPainter 矢量路径。
_NAV_EMOJI = {
    "stats": "📊", "frequent": "🔥", "freq": "🔥", "recent": "🕒",
    "sets": "📁", "set": "📁", "smarts": "⭐", "smart": "⭐",
    "tags": "🏷️", "tag": "🏷️", "env": "📁", "group": "🏷️",
    "hosts": "🖥️", "host": "🖥️", "commands": "⌨️", "command": "⌨️",
    "sessions": "🔗", "session": "🔗", "new": "➕", "send": "➤",
    "fill": "⬇️", "risk": "⚠️",
}


def nav_icon(kind, size=16):
    """按导航分区返回 QIcon：emoji 优先，缺字体时回退 QPainter 矢量。"""
    glyph = _NAV_EMOJI.get(str(kind or ""), "")
    if glyph and emoji_font_available():
        return glyph_icon(glyph, size, min_pixel=13)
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
    elif kind == "smart":                     # 放大镜（智能视图）
        p.drawEllipse(QRectF(2, 2, s - 7, s - 7))
        p.drawLine(s - 6, s - 6, s - 2, s - 2)
    elif kind == "env":                       # 文件夹
        p.drawLine(2, 4, s / 2 - 1, 4)
        p.drawLine(s / 2 - 1, 4, s / 2 + 1, 6)
        p.drawRoundedRect(QRectF(2, 6, s - 4, s - 9), 1.5, 1.5)
    elif kind == "group":                     # 分组标签牌
        p.drawRoundedRect(QRectF(3, 3, s - 6, s - 6), 2, 2)
        p.drawLine(3, s / 2, s - 3, s / 2)
        p.drawLine(s / 2, 3, s / 2, s / 2)
    elif kind in ("hosts", "host"):           # 服务器
        p.drawRoundedRect(QRectF(2, 3, s - 4, 5), 1.5, 1.5)
        p.drawRoundedRect(QRectF(2, s - 8, s - 4, 5), 1.5, 1.5)
        p.drawEllipse(QRectF(3.5, 4.5, 2, 2))
        p.drawEllipse(QRectF(3.5, s - 6.5, 2, 2))
    elif kind in ("commands", "command"):     # 终端 >_
        p.drawLine(3, 5, s - 5, s / 2)
        p.drawLine(s - 5, s / 2, 3, s - 4)
        p.drawLine(s / 2, s - 4, s - 3, s - 4)
    elif kind in ("sessions", "session"):     # 链路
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
# 左树分区图标同样只用上面的 QPainter 矢量路径；不再用 emoji 字形，
# 与「禁用 emoji（offscreen/缺字体环境会渲染成方框）」的模块约定保持一致。
# ---------------------------------------------------------------------------
def section_icon(kind, size=16):
    """左树分区/分组图标：与按钮同一套矢量图标，缓存由 nav_icon 负责。"""
    return nav_icon(kind, size)


# ---- 命令类型图标：shell / cmd / python / open 与 CommandMap 同一套手绘风格 ----
# type_pixmap / type_icon 已迁至 lib.common.icons；保留符号供现有导入使用。

_APP_ICON = None


def make_app_icon():
    """进程内唯一 QIcon（单例）：终端卡片 + 提示符 + 绿色链路徽标（SSH）。

    多尺寸绘制避免慢机器/高 DPI 下单一 128px 缩放失败显示默认图标；
    入口 AppUserModelID 已在 SSHMap.pyw 顶部（导入 Qt 前）注册。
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
        p.drawLine(32 * s, 60 * s, 54 * s, 78 * s)
        p.drawLine(54 * s, 78 * s, 32 * s, 96 * s)
        p.setPen(QPen(QColor("#3ddc97"), 9 * s, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(64 * s, 96 * s, 90 * s, 96 * s)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#3ddc97"))
        p.drawEllipse(QRectF(88 * s, 84 * s, 32 * s, 32 * s))
        chain_pen = QPen(QColor("#0d1017"), 4.5 * s)
        p.setPen(chain_pen)
        p.setBrush(Qt.NoBrush)
        for cx, cy in ((99.5, 103.5), (108.5, 96.5)):
            p.save()
            p.translate(cx * s, cy * s)
            p.rotate(-45)
            p.drawEllipse(QRectF(-9 * s, -5.5 * s, 18 * s, 11 * s))
            p.restore()
        p.end()
        icon.addPixmap(pm)
    _APP_ICON = icon
    return icon
