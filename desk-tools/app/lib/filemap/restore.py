# -*- coding: utf-8 -*-
"""回收站还原：把送进回收站的条目还原到原路径（撤销删除用）。

Windows 回收站：$I<id> 记录原路径元数据，$R<id> 是实际内容。
删除时我们记录 (orig, recycled=$R路径)；还原时直接把 $R 移回 orig。
找不到 $R 时尽力按 $I 元数据扫描定位。非 Windows 走 best-effort。
"""
import os
import shutil


def restore_from_recycle_bin(orig, recycled=None):
    """返回 (ok, message)。orig 为目标原路径，recycled 为记录下的回收站 $R 路径。"""
    if not orig:
        return False, "缺少原路径"
    src = recycled
    if not src or not os.path.lexists(src):
        # 尝试从回收站里按 $I 元数据找到与 orig 匹配的 $R
        found = _find_in_recycle_bin(orig)
        if found:
            src = found
    if not src or not os.path.lexists(src):
        return False, "回收站中找不到该条目"
    try:
        parent = os.path.dirname(orig)
        if parent:
            os.makedirs(parent, exist_ok=True)
        if os.path.lexists(orig):
            return False, "原路径已存在，未覆盖"
        shutil.move(src, orig)
        return True, "已还原"
    except Exception as exc:
        return False, str(exc)


def _find_in_recycle_bin(orig):
    """扫描各盘 $Recycle.Bin 的 $I 文件，解析出原路径匹配 orig 的 $R 路径。"""
    target = os.path.normcase(os.path.abspath(orig))
    for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
        base = os.path.join(letter + ":\\", "$Recycle.Bin")
        if not os.path.isdir(base):
            continue
        try:
            sids = os.listdir(base)
        except OSError:
            continue
        for sid in sids:
            folder = os.path.join(base, sid)
            if not os.path.isdir(folder):
                continue
            try:
                names = os.listdir(folder)
            except OSError:
                continue
            for name in names:
                if not name.startswith("$I"):
                    continue
                meta = os.path.join(folder, name)
                original = _parse_i(meta)
                if original and os.path.normcase(os.path.abspath(original)) == target:
                    r = os.path.join(folder, "$R" + name[2:])
                    if os.path.lexists(r):
                        return r
    return None


def _parse_i(path):
    """解析回收站 $I 元数据中的原始路径。Vista+ 格式见 undo.py 说明。"""
    import struct
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        return None
    try:
        if len(data) >= 28 and struct.unpack_from("<Q", data, 0)[0] == 2:
            char_count = struct.unpack_from("<I", data, 24)[0]
            raw = data[28:28 + char_count * 2]
            return raw.decode("utf-16-le", "ignore").rstrip("\x00")
        # 旧格式（Win2000/XP）：偏移 0 起即 UTF-16LE 路径
        return data.decode("utf-16-le", "ignore").rstrip("\x00")
    except Exception:
        return None
