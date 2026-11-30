# -*- coding: utf-8 -*-
"""FileMap 图标工厂：纯 QPainter 矢量图标；色值集中在 _PAL，绘制不内联颜色。"""
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QApplication
try:
    from ..common.icons import (glyph_pixmap as _glyph_pixmap, glyph_icon as _glyph_icon,
                                emoji_font_available as _emoji_font_available)
except ImportError:
    from common.icons import (glyph_pixmap as _glyph_pixmap, glyph_icon as _glyph_icon,
                              emoji_font_available as _emoji_font_available)
_CACHE = {}

# 恢复 emoji 观感：同名优先用彩色字形；缺字体时回退下方 QPainter 矢量路径。
_GLYPH_EMOJI = {
    "rename": "✏️", "view": "👁️", "edit": "📝", "copy": "📋", "move": "📦",
    "folder_new": "📁", "folder": "📁", "explorer": "🗂️", "trash": "🗑️",
    "search": "🔍", "columns": "↔️", "tree": "🌳", "up": "⬆️",
    "back": "⬅️", "forward": "➡️", "refresh": "🔄", "terminal": "⌨️",
    "globe": "🌐", "tag": "🏷️", "monitor": "🖥️", "download": "⬇️",
    "photo": "🖼️", "music": "🎵", "film": "🎬", "list": "📜", "link": "🔗",
    "home": "🏠", "settings": "⚙️", "info": "ℹ️", "ok": "✅",
}
_MAC_CACHE = {}
_PAL = {
    "dark": {"stroke": "#8b93a5", "accent": "#7cb0ff", "danger": "#f87171", "edge": "#0000003c", "paper": "#e8eaf0"},
    "light": {"stroke": "#596176", "accent": "#1d4ed8", "danger": "#b91c1c", "edge": "#0000003c", "paper": "#1f2430"},
}
# 图标名 → 形状选择器（保留 _EMOJI 名称兼容既有回归；值不再是字形字符）
_EMOJI = {
    "rename": "pencil", "view": "eye", "edit": "pencil", "copy": "copy", "move": "move",
    "folder_new": "folder", "folder": "folder", "explorer": "folder", "trash": "trash",
    "search": "search", "columns": "columns", "tree": "tree", "up": "up",
    "back": "back", "forward": "forward", "refresh": "refresh", "terminal": "terminal",
    "globe": "globe", "tag": "tag", "monitor": "monitor", "download": "download",
    "photo": "photo", "music": "music", "film": "film", "list": "list", "link": "link",
    "home": "home", "settings": "settings", "info": "info", "ok": "ok",
}
# 形状原语在 0..12 网格上描述：L 线 / E 椭圆 / R 圆角框 / P 折线 / A 弧 / F,D 填充
_SHAPES = {
    "pencil": (("L",2,10,8,4),("L",7,3,10,6),("L",2,10,4,11),("F","accent",2,9,3,2)),
    "eye": (("E",1,3,10,6),("D","accent",4.5,5,3,3)),
    "copy": (("R",1,1,8,8),("R",3,3,8,8)),
    "move": (("R",2,2,8,8),("L",6,4,6,10),("P",4,6,6,4,8,6)),
    "folder": (("P",1,3,5,3,6,2,11,2,11,10,1,10,1,3),("L",1,6,11,6)),
    "trash": (("L",2,4,10,4),("L",4,4,4,2),("L",8,4,8,2),("P",3,4,4,11,9,11,10,4)),
    "search": (("E",2,2,7,7),("L",8,8,11,11)),
    "columns": (("R",1,2,4,8),("R",7,2,4,8)),
    "tree": (("L",2,2,2,10),("L",2,4,6,4),("L",2,8,6,8),("R",6,3,4,2),("R",6,7,4,2)),
    "up": (("L",6,11,6,3),("P",3,6,6,3,9,6)),
    "back": (("L",11,6,3,6),("P",6,3,3,6,6,9)),
    "forward": (("L",1,6,9,6),("P",6,3,9,6,6,9)),
    "download": (("L",6,2,6,8),("P",3,5,6,8,9,5),("L",2,10,10,10)),
    "refresh": (("A",2,2,8,8,45,300),("P",8,2,10,4,8,6)),
    "terminal": (("P",2,3,5,6,2,9),("L",6,9,10,9)),
    "globe": (("E",1,1,10,10),("E",4,1,4,10),("L",1,6,11,6)),
    "tag": (("P",1,3,7,3,11,6,7,10,1,10,1,3),("D","accent",3,5,2,2)),
    "monitor": (("R",1,2,10,7),("L",6,9,6,11),("L",3,11,9,11)),
    "photo": (("R",1,2,10,8),("D","accent",7,3,2,2),("P",1,9,4,5,7,9)),
    "music": (("D","accent",4,8,3,2),("L",7,9,7,2),("L",7,2,10,3)),
    "film": (("R",1,2,10,8),("L",4,2,4,10),("L",8,2,8,10)),
    "list": (("R",2,1,9,10),("L",4,4,9,4),("L",4,6,9,6),("L",4,8,9,8)),
    "link": (("L",4,8,8,4),("E",2,5,4,3),("E",6,4,4,3)),
    "home": (("P",1,6,6,1,11,6),("R",3,6,6,5)),
    "settings": (("E",3,3,6,6),("L",6,1,6,3),("L",6,9,6,11),("L",1,6,3,6),("L",9,6,11,6)),
    "info": (("E",1,1,10,10),("D","accent",5.4,3,1.2,1.2),("L",6,5,6,9)),
    "ok": (("P",2,6,5,9,10,3),),
    "dot": (("D","stroke",4,4,4,4),),
}
def _theme():
    try:
        app = QApplication.instance()
        return "light" if app is not None and app.property("theme") == "light" else "dark"
    except Exception:
        return "dark"
def _draw(p, ops, s, pal):
    pen = QPen(QColor(pal["stroke"]), max(1.0, s*0.13))
    pen.setCapStyle(Qt.RoundCap); pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen); p.setBrush(Qt.NoBrush)
    for op in ops:
        t = op[0]
        if t == "L": p.drawLine(*[v*s for v in op[1:]])
        elif t == "E": p.drawEllipse(QRectF(*[v*s for v in op[1:]]))
        elif t == "R": p.drawRoundedRect(QRectF(*[v*s for v in op[1:]]), s*0.8, s*0.8)
        elif t == "P":
            pts = [QPointF(op[i]*s, op[i+1]*s) for i in range(1, len(op), 2)]
            for a, b in zip(pts, pts[1:]): p.drawLine(a, b)
        elif t == "A": p.drawArc(QRectF(*[v*s for v in op[1:5]]), op[5]*16, op[6]*16)
        elif t in ("F", "D"):
            p.setPen(Qt.NoPen); p.setBrush(QColor(pal[op[1]]))
            r = QRectF(*[v*s for v in op[2:]])
            if t == "F": p.drawRoundedRect(r, s*0.8, s*0.8)
            else: p.drawEllipse(r)
            p.setBrush(Qt.NoBrush); p.setPen(pen)
def _vector_pixmap(shape, size):
    size = int(size); th = _theme()
    pm = QPixmap(size, size); pm.fill(Qt.transparent)
    p = QPainter(pm); p.setRenderHint(QPainter.Antialiasing, True)
    _draw(p, _SHAPES.get(shape, _SHAPES["dot"]), size/12.0, _PAL[th])
    p.end()
    return pm
def icon(name):
    name = str(name or "")
    glyph = _GLYPH_EMOJI.get(name, "")
    if glyph and _emoji_font_available():
        key = ("emoji", glyph)
        if key in _CACHE: return _CACHE[key]
        ic = QIcon()
        for sz in (16, 20, 32, 64):
            ic.addPixmap(_glyph_pixmap(glyph, sz, min_pixel=8))
        _CACHE[key] = ic
        return ic
    key = ("vec", name)
    if key in _CACHE: return _CACHE[key]
    ic = QIcon()
    for sz in (16, 20, 32, 64): ic.addPixmap(_vector_pixmap(_EMOJI.get(name, "dot"), sz))
    _CACHE[key] = ic
    return ic
def color_dot(color, size=16):
    key = ("dot", color, size)
    if key in _MAC_CACHE: return _MAC_CACHE[key]
    pal = _PAL[_theme()]; ic = QIcon()
    for sz in (size, size*2 if size <= 32 else size):
        pm = QPixmap(sz, sz); pm.fill(Qt.transparent)
        p = QPainter(pm); p.setRenderHint(QPainter.Antialiasing, True)
        r = sz/2.0-1.5
        p.setPen(QPen(QColor(pal["edge"]), 1)); p.setBrush(QColor(color))
        p.drawEllipse(sz/2.0-r, sz/2.0-r, r*2, r*2); p.end(); ic.addPixmap(pm)
    _MAC_CACHE[key] = ic
    return ic
def mac_folder(size=16):
    """文件夹矢量图标（保留函数名兼容既有调用）。"""
    return icon("folder")
def tagged_icon(base, colors, size=16):
    key = ("tagged", id(base), tuple(colors), size)
    if key in _MAC_CACHE: return _MAC_CACHE[key]
    pm = base.pixmap(size, size)
    p = QPainter(pm); p.setRenderHint(QPainter.Antialiasing, True)
    pal = _PAL[_theme()]
    x = size - 4.0
    for c in list(colors)[:3]:
        p.setPen(QPen(QColor(pal["paper"]), 1.0)); p.setBrush(QColor(c))
        p.drawEllipse(QPointF(x, size-3.2), 2.2, 2.2); x -= 4.6
    p.end(); ic = QIcon(pm)
    _MAC_CACHE[key] = ic
    return ic
