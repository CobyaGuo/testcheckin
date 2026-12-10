# -*- coding: utf-8 -*-
"""读取 Windows 系统右键「新建」菜单注册项，供 FileMap「新建」子菜单同步。

系统把「新建」项注册在 HKCR\\<类型键>\\ShellNew 下，创建方式由值决定：
- NullFile ：创建空文件
- FileName ：从指定模板文件复制
- Data     ：把注册表里的二进制数据写成文件内容
- Command / Handler / Directory ：调用外部程序或走系统特殊处理，FileMap 不接管

本模块只返回前三种可在 FileMap 内安全创建的类型。非 Windows、注册表不可读
或模板缺失时静默跳过，返回空列表，调用方无需特殊处理。
"""
import os

MAX_TYPES = 40   # 异常环境下菜单条目上限


def _default_reg():
    import winreg
    return winreg


def _values(reg, key):
    """枚举键的所有值到 dict。用 EnumValue 而非 QueryValue：部分系统键上
    QueryValue 读命名值会抛 FileNotFoundError，EnumValue 稳定可用。"""
    out = {}
    if key is None:
        return out
    i = 0
    while True:
        try:
            name, value, _typ = reg.EnumValue(key, i)
        except OSError:
            break
        except Exception:
            break
        out[name] = value
        i += 1
    return out


def _load_indirect(text):
    """把 @dll,-id / @path,-id 形式的间接字符串解析为可读文本。"""
    if not text or not isinstance(text, str) or not text.startswith("@"):
        return text
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(1024)
        hr = ctypes.windll.shlwapi.SHLoadIndirectString(
            ctypes.c_wchar_p(text), buf, 1024, None)
        if hr == 0 and buf.value:
            return buf.value
    except Exception:
        pass
    return text


def _progid_like(name):
    """ProgID 形态（YiYang.Suite.md 等）不适合做菜单名，回退到扩展名。"""
    if not name:
        return True
    bare = name.replace(".", "").replace("_", "")
    return bare.isascii() and bare.isalnum()


def _display_name(reg, root, key_name, ext, sn_values):
    """按系统右键的取名优先级解析菜单显示名。"""
    for name in ("MenuText", "ItemName"):
        text = _load_indirect(sn_values.get(name, ""))
        if text and not _progid_like(text):
            return text
    parent = None
    try:
        parent = reg.OpenKey(root, key_name)
    except Exception:
        pass
    if parent is not None:
        pv = _values(reg, parent)
        text = _load_indirect(pv.get("FriendlyTypeName", ""))
        if text and not _progid_like(text):
            return text
        progid = pv.get("", "") or pv.get("(Default)", "")
        if progid and isinstance(progid, str):
            try:
                pk = reg.OpenKey(root, progid)
            except Exception:
                pk = None
            if pk is not None:
                pf = _values(reg, pk)
                text = _load_indirect(pf.get("FriendlyTypeName", "") or pf.get("", ""))
                if text and not _progid_like(text):
                    return text
    return (ext.upper() + " 文件") if ext else key_name


def discover_types(reg=None):
    """返回 [(label, ext, template), ...]；template 为 str 或 bytes。

    reg: 可选的 winreg 兼容命名空间（需有 EnumKey/OpenKey/EnumValue/
    ConnectRegistry/HKEY_CLASSES_ROOT），供离屏测试注入伪注册表。
    """
    if reg is None:
        if os.name != "nt":
            return []
        try:
            reg = _default_reg()
            root = reg.ConnectRegistry(None, reg.HKEY_CLASSES_ROOT)
        except Exception:
            return []
    else:
        try:
            root = reg.ConnectRegistry(None, reg.HKEY_CLASSES_ROOT)
        except Exception:
            return []

    out = []
    try:
        i = 0
        while len(out) < MAX_TYPES:
            try:
                key_name = reg.EnumKey(root, i)
            except Exception:
                break
            i += 1
            if not key_name.startswith("."):
                continue
            ext = key_name[1:].strip()
            if not ext or not ext.isalnum():
                continue
            try:
                sn = reg.OpenKey(root, key_name + "\\ShellNew")
            except Exception:
                continue
            vals = _values(reg, sn)
            # 外部程序 / 系统特殊处理：不接管
            if vals.get("Command") or vals.get("Handler") or "Directory" in vals:
                continue
            if "FileName" in vals:
                path = os.path.expandvars(str(vals["FileName"]))
                if not os.path.isfile(path):
                    continue
                try:
                    with open(path, "rb") as f:
                        template = f.read()
                except OSError:
                    continue
            elif "Data" in vals:
                template = bytes(vals["Data"] or b"")
            elif "NullFile" in vals:
                template = b""
            else:
                continue
            label = _display_name(reg, root, key_name, ext, vals)
            out.append((label, ext, template))
    except Exception:
        pass
    return out
