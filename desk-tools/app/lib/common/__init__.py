# -*- coding: utf-8 -*-
"""desk-tools 三模块（CommandMap / FileMap / SSHMap）共享底座。

按需从子模块导入；这里只做一次性重导出，避免各模块继续复制同一实现。

三条导入路径（顶层 ``common`` / ``lib.common`` / ``app.lib.common``）在同一
进程内共享同一份模块对象：各入口把 ``app/lib`` 或 ``app`` 放进 sys.path，
同一个包会以不同名字被导入；不做别名注册会产生两份实例，缓存随之分裂。
"""
import importlib
import sys

_CANONICAL = __name__
_SELF = sys.modules[_CANONICAL]
_ALIASES = ("common", "lib.common", "app.lib.common")
for _alias in _ALIASES:
    if _alias == _CANONICAL:
        continue
    sys.modules.setdefault(_alias, _SELF)
    # 父包已可用时同步绑定属性，让 `from app.lib import common` / `import app.lib.common as x`
    # 也拿到同一对象；父包不在 sys.path（如 CommandMap 入口只含 app/lib）时安全跳过。
    _parent, _sep, _leaf = _alias.rpartition(".")
    if not _sep:
        continue
    try:
        _pkg = importlib.import_module(_parent)
    except Exception:
        continue
    if getattr(_pkg, _leaf, None) is None:
        setattr(_pkg, _leaf, _SELF)

from .atomic import atomic_write_json, atomic_write_text, atomic_write_bytes
from .logfile import RotatingLogFile, open_log_file
from .fields import (
    MISSING, read_json_file, as_str, as_bool, as_int, as_list, as_dict,
    str_list, dedupe_id,
)
from .qss import UI_FONT, QSS_SNIPPETS, expand_qss, refresh_style
from .icons import glyph_pixmap, glyph_icon, type_pixmap, type_icon
from .targets import is_url_target, open_target
from . import access
from . import docgen
from . import docexport

# 子模块别名必须在上述相对导入之后注册：此时它们已按规范名进入 sys.modules，
# 把另一条路径指向同一对象，避免 from common.X / from ..common.X 各加载一份。
for _sub in ("atomic", "logfile", "fields", "qss", "icons", "targets",
             "access", "docgen", "docexport"):
    _mod = sys.modules.get(_CANONICAL + "." + _sub)
    if _mod is None:
        continue
    for _alias in _ALIASES:
        if _alias != _CANONICAL:
            sys.modules.setdefault(_alias + "." + _sub, _mod)

__all__ = [
    "atomic_write_json", "atomic_write_text", "atomic_write_bytes",
    "docgen", "docexport", "RotatingLogFile", "open_log_file",
    "MISSING", "read_json_file", "as_str", "as_bool", "as_int", "as_list", "as_dict",
    "str_list", "dedupe_id",
    "UI_FONT", "QSS_SNIPPETS", "expand_qss", "refresh_style",
    "glyph_pixmap", "glyph_icon", "type_pixmap", "type_icon",
    "is_url_target", "open_target",
    "access",
]

del _alias, _mod, _sub, _CANONICAL, _SELF, _ALIASES
