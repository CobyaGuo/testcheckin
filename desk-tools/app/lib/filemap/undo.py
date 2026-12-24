# -*- coding: utf-8 -*-
"""filemap 撤销 / 重做栈：双栈数据结构 + 文件操作执行器。

与旧版 filemap.undo 语义一致：
- 一次批量操作合成一条记录，撤销一次整体回退；
- 上限 100，push 清空 redo；失败时记录原样保留、不破坏栈；
- 撤销/重做同步回滚路径类元数据（标签/收藏/最近文档），经 store.apply_path_changes。
纯逻辑，执行器方法可被测试桩替换，便于离屏验证。
"""
import os
import shutil
import time

MAX_HISTORY = 100

COPY = "copy"        # data={"pairs":[(src,dst),...], "mode":...}
MOVE = "move"        # data={"pairs":[(src,dst),...]}
RENAME = "rename"    # data={"pairs":[(old,new),...]}
MKDIR = "mkdir"      # data={"paths":[path,...]}
TOUCH = "touch"      # data={"items":[{"path":p,"content":bytes|str},...]}
DELETE = "delete"    # data={"entries":[{"orig":原路径,"recycled":回收站路径},...]}


class UndoEntry:
    __slots__ = ("kind", "label", "data")

    def __init__(self, kind, label, data=None):
        self.kind = kind
        self.label = str(label or "")
        self.data = dict(data or {})

    def to_dict(self):
        return {"kind": self.kind, "label": self.label, "data": self.data}


class UndoManager:
    def __init__(self, limit=MAX_HISTORY):
        self.limit = max(1, int(limit))
        self._undo = []
        self._redo = []
        self._log = []   # 操作流水：供底部「操作记录」Tab 展示，不修改 UndoEntry 结构

    def push(self, entry):
        if not isinstance(entry, UndoEntry):
            return
        self._undo.append(entry)
        if len(self._undo) > self.limit:
            del self._undo[0]
        self._redo.clear()
        self._log.append({"id": id(entry), "time": time.strftime("%H:%M:%S"),
                          "kind": entry.kind, "label": entry.label, "undone": False})
        if len(self._log) > self.limit:
            del self._log[0:len(self._log) - self.limit]

    def _mark(self, entry, undone):
        if entry is None:
            return
        for row in reversed(self._log):
            if row["id"] == id(entry):
                row["undone"] = undone
                break

    def can_undo(self):
        return bool(self._undo)

    def can_redo(self):
        return bool(self._redo)

    def undo_entry(self):
        entry = self._undo.pop() if self._undo else None
        self._mark(entry, True)
        return entry

    def redo_entry(self):
        entry = self._redo.pop() if self._redo else None
        self._mark(entry, False)
        return entry

    def push_undo_back(self, entry):
        self._undo.append(entry)

    def push_redo(self, entry):
        self._redo.append(entry)
        if len(self._redo) > self.limit:
            del self._redo[0]

    def undo_label(self):
        return self._undo[-1].label if self._undo else ""

    def redo_label(self):
        return self._redo[-1].label if self._redo else ""

    def clear(self):
        self._undo.clear()
        self._redo.clear()
        self._log.clear()

    def history(self, limit=50):
        """最近操作流水（新→旧），供底部面板展示。"""
        return [dict(row) for row in reversed(self._log[-max(1, int(limit)):])]

    def state(self):
        return {"canUndo": self.can_undo(), "canRedo": self.can_redo(),
                "undoLabel": self.undo_label(), "redoLabel": self.redo_label()}


class UndoExecutor:
    """实际逆转动作。注入 cfg 供元数据跟随；所有方法返回 (ok, message)。"""

    def __init__(self, cfg, store):
        self.cfg = cfg
        self.store = store

    def _sync(self, mapping):
        self.store.apply_path_changes(self.cfg, mapping)

    # ---- 撤销 ----
    def undo(self, entry):
        return getattr(self, "_undo_" + entry.kind, self._unsupported)(entry)

    def redo(self, entry):
        return getattr(self, "_redo_" + entry.kind, self._unsupported)(entry)

    def _unsupported(self, entry):
        return False, "该操作不支持撤销/重做"

    def _undo_rename(self, e):
        # pairs 存的是 (old, new)；撤销要把 new 改回 old
        errs = []
        mapping = {}
        for old, new in reversed(e.data.get("pairs", [])):
            try:
                if os.path.lexists(new) and not os.path.lexists(old):
                    os.rename(new, old)
                    mapping[new] = old
            except Exception as exc:
                errs.append(str(exc))
        if mapping:
            self._sync(mapping)
        return (not errs), ("；".join(errs) or "已撤销重命名")

    def _redo_rename(self, e):
        errs = []
        mapping = {}
        for old, new in e.data.get("pairs", []):
            try:
                if os.path.lexists(old) and not os.path.lexists(new):
                    os.rename(old, new)
                    mapping[old] = new
            except Exception as exc:
                errs.append(str(exc))
        if mapping:
            self._sync(mapping)
        return (not errs), ("；".join(errs) or "已重做重命名")

    def _undo_mkdir(self, e):
        errs = []
        for path in e.data.get("paths", []):
            try:
                if os.path.isdir(path) and not os.listdir(path):
                    os.rmdir(path)
            except Exception as exc:
                errs.append(str(exc))
        return (not errs), ("；".join(errs) or "已撤销新建文件夹")

    def _redo_mkdir(self, e):
        errs = []
        for path in e.data.get("paths", []):
            try:
                os.makedirs(path, exist_ok=True)
            except Exception as exc:
                errs.append(str(exc))
        return (not errs), ("；".join(errs) or "已重做新建文件夹")

    def _undo_touch(self, e):
        errs = []
        for item in e.data.get("items", []):
            path = item.get("path")
            try:
                if os.path.isfile(path):
                    # 仅当内容仍与创建时一致才删除（用户改过则保留）
                    content = item.get("content", b"")
                    if isinstance(content, str):
                        content = content.encode("utf-8")
                    with open(path, "rb") as fh:
                        same = fh.read() == content
                    if same:                      # 关句柄后再删，避开 Windows 文件占用
                        os.remove(path)
            except Exception as exc:
                errs.append(str(exc))
        return (not errs), ("；".join(errs) or "已撤销新建文件")

    def _redo_touch(self, e):
        errs = []
        for item in e.data.get("items", []):
            path = item.get("path")
            try:
                if not os.path.lexists(path):
                    content = item.get("content", b"")
                    mode = "wb" if isinstance(content, bytes) else "w"
                    with open(path, mode) as fh:
                        fh.write(content)
            except Exception as exc:
                errs.append(str(exc))
        return (not errs), ("；".join(errs) or "已重做新建文件")

    def _undo_copy(self, e):
        """撤销复制：删除目标（含目录递归）。"""
        errs = []
        for _src, dst in e.data.get("pairs", []):
            try:
                self._remove(dst)
            except Exception as exc:
                errs.append(str(exc))
        return (not errs), ("；".join(errs) or "已撤销复制")

    def _redo_copy(self, e):
        errs = []
        for src, dst in e.data.get("pairs", []):
            try:
                if os.path.isdir(src):
                    shutil.copytree(src, dst, symlinks=True, dirs_exist_ok=True)
                elif os.path.isfile(src):
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    shutil.copy2(src, dst, follow_symlinks=False)
            except Exception as exc:
                errs.append(str(exc))
        return (not errs), ("；".join(errs) or "已重做复制")

    def _undo_move(self, e):
        errs, mapping = [], {}
        for src, dst in reversed(e.data.get("pairs", [])):
            try:
                if os.path.lexists(dst) and not os.path.lexists(src):
                    parent = os.path.dirname(src)
                    if parent:
                        os.makedirs(parent, exist_ok=True)
                    os.rename(dst, src)
                    mapping[dst] = src
            except Exception as exc:
                errs.append(str(exc))
        if mapping:
            self._sync(mapping)
        return (not errs), ("；".join(errs) or "已撤销移动")

    def _redo_move(self, e):
        errs, mapping = [], {}
        for src, dst in e.data.get("pairs", []):
            try:
                if os.path.lexists(src) and not os.path.lexists(dst):
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    os.rename(src, dst)
                    mapping[src] = dst
            except Exception as exc:
                errs.append(str(exc))
        if mapping:
            self._sync(mapping)
        return (not errs), ("；".join(errs) or "已重做移动")

    def _undo_delete(self, e):
        """从回收站还原到原路径（Windows $I/$R 解析）。"""
        from . import restore
        errs, mapping = [], {}
        for ent in e.data.get("entries", []):
            orig, recycled = ent.get("orig"), ent.get("recycled")
            ok, msg = restore.restore_from_recycle_bin(orig, recycled)
            if ok:
                mapping[recycled] = orig
            else:
                errs.append(msg)
        if mapping:
            self._sync(mapping)
        return (not errs), ("；".join(errs) or "已还原删除")

    def _redo_delete(self, e):
        from . import restore
        from . import core
        paths = [ent.get("orig") for ent in e.data.get("entries", []) if os.path.lexists(ent.get("orig", ""))]
        ok = core.delete_to_recycle_bin(paths) if paths else True
        if ok:
            self._sync({p: None for p in paths})
        return ok, ("已重做删除" if ok else "重做删除失败")

    @staticmethod
    def _remove(path):
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path)
        elif os.path.lexists(path):
            os.remove(path)
