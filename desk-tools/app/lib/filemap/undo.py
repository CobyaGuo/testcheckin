# -*- coding: utf-8 -*-
"""FileMap 撤销 / 重做栈。

只保存"可逆转的操作记录"，不含任何文件 I/O —— 实际撤销/重做动作由
MainWindow 注入的执行器完成，便于离屏单测与跨平台。

设计原则：
- 单条 UndoEntry(kind, label, data) 自描述；kind 决定执行器如何逆转。
- UndoManager 维护 undo/redo 两个栈：push 清空 redo；undo/redo 在两栈间搬运。
- 一次批量操作（如粘 3 个文件）合成一条记录，Ctrl+Z 一次整体回退。
- 历史条目有上限，超出丢弃最旧记录；执行失败时条目原样保留，不破坏栈。
"""
import os

MAX_HISTORY = 100

# 操作类型（执行器按此分派）
COPY = "copy"        # 复制粘贴：data = {"pairs": [(src, dst), ...]}
MOVE = "move"        # 移动 / 剪切粘贴：data = {"pairs": [(src, dst), ...]}
RENAME = "rename"    # 重命名：data = {"pairs": [(old, new), ...]}
DELETE = "delete"    # 删除到回收站：data = {"paths": [orig, ...]}
MKDIR = "mkdir"      # 新建文件夹：data = {"paths": [path, ...]}
TOUCH = "touch"      # 新建文件：data = {"items": [{"path": p, "content": text}, ...]}


class UndoEntry:
    __slots__ = ("kind", "label", "data")

    def __init__(self, kind, label, data=None):
        self.kind = kind
        self.label = label
        self.data = dict(data or {})

    def __repr__(self):
        return "UndoEntry(%s, %r)" % (self.kind, self.label)


class UndoManager:
    """纯数据结构：undo/redo 双栈，带条数上限。线程不安全，仅 UI 线程用。"""

    def __init__(self, limit=MAX_HISTORY):
        self.limit = max(1, int(limit))
        self._undo = []
        self._redo = []

    def push(self, entry):
        if not isinstance(entry, UndoEntry):
            return
        self._undo.append(entry)
        if len(self._undo) > self.limit:
            del self._undo[0]
        self._redo.clear()

    def can_undo(self):
        return bool(self._undo)

    def can_redo(self):
        return bool(self._redo)

    def undo_entry(self):
        """弹出待撤销条目（执行成功与否由调用方决定，失败时负责放回）。"""
        return self._undo.pop() if self._undo else None

    def redo_entry(self):
        return self._redo.pop() if self._redo else None

    def push_undo_back(self, entry):
        """撤销执行失败：把条目放回 undo 栈顶。"""
        self._undo.append(entry)

    def push_redo(self, entry):
        """撤销成功：条目进入 redo 栈；超上限丢弃最旧。"""
        self._redo.append(entry)
        if len(self._redo) > self.limit:
            del self._redo[0]

    def clear(self):
        self._undo.clear()
        self._redo.clear()

    def undo_label(self):
        return self._undo[-1].label if self._undo else ""

    def redo_label(self):
        return self._redo[-1].label if self._redo else ""


# ---- 回收站还原辅助 ------------------------------------------------------
def _recycle_roots():
    """列出可访问的回收站 SID 目录（本机当前用户目录通常可读）。"""
    roots = []
    for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
        base = os.path.join(letter + ":\\", "$Recycle.Bin")
        if not os.path.isdir(base):
            continue
        try:
            sids = os.listdir(base)
        except OSError:
            continue
        for sid in sids:
            p = os.path.join(base, sid)
            if os.path.isdir(p):
                roots.append(p)
    return roots


def _parse_recycle_info(path):
    """解析回收站 $I 元数据，返回原路径；失败返回 None。

    Vista+ 格式：8 字节版本(2) + 8 字节大小 + 8 字节删除时间 +
    4 字节路径字符数 + UTF-16LE 路径（含结尾 NUL）。旧格式从偏移 0 起即路径。
    """
    import struct
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return None
    if len(data) < 28:
        return None
    try:
        ver = struct.unpack_from("<Q", data, 0)[0]
        if ver == 2:
            count = struct.unpack_from("<I", data, 24)[0]
            raw = data[28:28 + count * 2]
            return raw.decode("utf-16-le", "replace").rstrip("\x00") or None
    except (struct.error, ValueError):
        pass
    try:
        return data.decode("utf-16-le", "replace").rstrip("\x00") or None
    except Exception:
        return None


def find_recycled_path(original):
    """在回收站中按原路径查找，返回对应的 $R 完整路径；未找到返回 None。

    精确匹配原路径（大小写不敏感）；同一路径多次删除时取最近修改的条目。
    """
    target = os.path.normcase(os.path.abspath(original))
    best = None
    best_mtime = -1
    for root in _recycle_roots():
        try:
            names = os.listdir(root)
        except OSError:
            continue
        for name in names:
            if not name.startswith("$I"):
                continue
            info = os.path.join(root, name)
            orig = _parse_recycle_info(info)
            if not orig or os.path.normcase(os.path.abspath(orig)) != target:
                continue
            rpath = os.path.join(root, "$R" + name[2:])
            if not os.path.lexists(rpath):
                continue
            try:
                mt = os.path.getmtime(info)
            except OSError:
                mt = 0
            if mt > best_mtime:
                best, best_mtime = rpath, mt
    return best


def restore_from_recycle_bin(original):
    """把指定原路径的文件从回收站移回原位；成功返回 True。

    仅当目标原路径当前不存在时才还原，避免覆盖用户后来新建的同名文件。
    """
    rpath = find_recycled_path(original)
    if not rpath:
        return False
    orig = os.path.abspath(original)
    if os.path.lexists(orig):
        return False
    try:
        parent = os.path.dirname(orig)
        if parent:
            os.makedirs(parent, exist_ok=True)
        os.rename(rpath, orig)
    except OSError:
        return False
    # 原路径还原成功，删除对应的 $I 元数据（失败不影响还原结果）
    info = os.path.join(os.path.dirname(rpath), "$I" + os.path.basename(rpath)[2:])
    try:
        if os.path.lexists(info):
            os.remove(info)
    except OSError:
        pass
    return True


# ---- 撤销 / 重做的底层文件动作（纯函数，可离屏单测）----------------------
# 每个函数返回 (ok, path_changes)：path_changes 为 [(old, new), ...] 供标签同步。
# 任一子项失败不回滚已成功项，但会体现在 ok=False 上由调用方提示。


def _move_path(src, dst):
    """同步移动单文件/目录，尽力保留属性；成功返回 True。"""
    import shutil
    src, dst = os.path.abspath(src), os.path.abspath(dst)
    if not os.path.lexists(src) or os.path.lexists(dst):
        return False
    try:
        parent = os.path.dirname(dst)
        if parent:
            os.makedirs(parent, exist_ok=True)
        os.rename(src, dst)
    except OSError:
        try:
            shutil.move(src, dst)
        except Exception:
            return False
    return True


def undo_pairs(pairs):
    """撤销移动/复制：把目标移回源。复制类目标可能被用户改动，缺失即跳过。"""
    changes = []
    ok = True
    for src, dst in pairs:
        if not os.path.lexists(dst):
            continue
        if os.path.lexists(src):
            ok = False           # 源仍存在，避免覆盖：交给用户手动处理
            continue
        if _move_path(dst, src):
            changes.append((dst, src))
        else:
            ok = False
    return ok, changes


def redo_pairs(pairs):
    """重做移动：把源再移到目标。"""
    changes = []
    ok = True
    for src, dst in pairs:
        if not os.path.lexists(src) or os.path.lexists(dst):
            ok = False
            continue
        if _move_path(src, dst):
            changes.append((src, dst))
        else:
            ok = False
    return ok, changes


def undo_copy(pairs, trash):
    """撤销复制：把本次生成的目标送回收站。trash 为可注入的删除函数。"""
    targets = [dst for _src, dst in pairs if os.path.lexists(dst)]
    if not targets:
        return True, []
    ok = bool(trash(targets))
    return ok, []


def redo_copy(pairs, copy_fn):
    """重做复制：对每个 (src, dst) 重新复制。copy_fn(src, dst) -> bool 可注入。"""
    ok = True
    for src, dst in pairs:
        if not os.path.lexists(src) or os.path.lexists(dst):
            ok = False
            continue
        if not copy_fn(src, dst):
            ok = False
    return ok, []


def undo_renames(pairs):
    """撤销重命名：把新名改回旧名。"""
    changes = []
    ok = True
    for old, new in pairs:
        if not os.path.lexists(new):
            continue
        if os.path.lexists(old):
            ok = False
            continue
        if _move_path(new, old):
            changes.append((new, old))
        else:
            ok = False
    return ok, changes


def redo_renames(pairs):
    """重做重命名：把旧名改成新名。"""
    changes = []
    ok = True
    for old, new in pairs:
        if not os.path.lexists(old):
            continue
        if os.path.lexists(new):
            ok = False
            continue
        if _move_path(old, new):
            changes.append((old, new))
        else:
            ok = False
    return ok, changes


def undo_delete(paths):
    """撤销删除到回收站：逐项从回收站还原。"""
    ok = True
    for p in paths:
        if os.path.lexists(p):
            continue
        if not restore_from_recycle_bin(p):
            ok = False
    return ok, []


def redo_delete(paths, trash):
    """重做删除：把路径再送回收站。"""
    existing = [p for p in paths if os.path.lexists(p)]
    if not existing:
        return True, []
    return bool(trash(existing)), []


def undo_mkdir(paths):
    """撤销新建文件夹：只删空的目录，非空则送回收站由调用方处理。"""
    ok = True
    for p in paths:
        if not os.path.isdir(p):
            continue
        try:
            os.rmdir(p)
        except OSError:
            ok = False
    return ok, []


def redo_mkdir(paths):
    """重做新建文件夹。"""
    ok = True
    for p in paths:
        if os.path.lexists(p):
            continue
        try:
            os.makedirs(p, exist_ok=True)
        except OSError:
            ok = False
    return ok, []


def _touch_bytes(item):
    """把记录里的初始内容统一成 bytes；字符串按 UTF-8 落盘。"""
    content = item.get("content", "")
    if isinstance(content, str):
        return content.encode("utf-8")
    return bytes(content or b"")


def undo_touch(items):
    """撤销新建文件：仅当内容仍与创建时一致才删除，用户改过就保留。"""
    ok = True
    for item in items:
        path = item.get("path")
        if not path or not os.path.lexists(path):
            continue
        if os.path.isdir(path):
            ok = False
            continue
        try:
            with open(path, "rb") as f:
                if f.read() != _touch_bytes(item):
                    ok = False          # 用户已编辑 -> 宁可不撤销，也不删数据
                    continue
            os.remove(path)
        except OSError:
            ok = False
    return ok, []


def redo_touch(items):
    """重做新建文件：目标若已被占用则跳过，绝不覆盖现有文件。"""
    ok = True
    for item in items:
        path = item.get("path")
        if not path or os.path.lexists(path):
            continue
        try:
            parent = os.path.dirname(path)
            if parent and not os.path.isdir(parent):
                os.makedirs(parent, exist_ok=True)
            with open(path, "wb") as f:
                f.write(_touch_bytes(item))
        except OSError:
            ok = False
    return ok, []
