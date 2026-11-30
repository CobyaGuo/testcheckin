# -*- coding: utf-8 -*-
"""FileMap：把目录收藏/标签/链接/智能文件夹聚合成「可读文档」结构。

只做导出，不参与快照导入。「目录详细结构」按界面口径展开：常用目录 +
收藏集（含层级）、标签树（含每标签下的文件/链接）、虚拟链接、智能文件夹、
当前标签页路径。路径失效沿用 maintenance.GHOST_TEXT 标注。
"""
import os

try:
    from ..common import docgen
except ImportError:                       # 顶层 filemap 导入路径
    from common import docgen
from . import tags as _tags

try:
    from .maintenance import GHOST_TEXT, scan_invalid
except ImportError:                       # 独立导入兜底
    GHOST_TEXT = "⚠ 已不存在"
    scan_invalid = None


def _ghost(cfg, path, exists, cache):
    key = str(path or "")
    if key not in cache:
        try:
            cache[key] = not bool(_tags.alive(cfg, key, exists))
        except Exception:
            cache[key] = True
    return cache[key]


def _fav_collections(cfg):
    """返回 [(集合名, 条目列表)]；常用目录用空名表示。"""
    out = [("", cfg.get("favorites") or [])]
    sets = cfg.get("fav_sets") or {}
    if isinstance(sets, dict):
        out.extend((str(k), v) for k, v in sets.items())
    return [(name, items) for name, items in out if isinstance(items, list)]


def build_document(cfg, exists=None):
    """返回 docgen.Doc。exists 可注入（离屏测试用假函数，默认真实磁盘）。"""
    cfg = cfg if isinstance(cfg, dict) else {}
    exists = exists or os.path.exists
    defs = cfg.get("tag_defs") or {}
    defs = defs if isinstance(defs, dict) else {}
    ftags = cfg.get("file_tags") or {}
    ftags = ftags if isinstance(ftags, dict) else {}
    links = [x for x in (cfg.get("links") or []) if isinstance(x, dict)]
    smarts = [x for x in (cfg.get("smart_folders") or []) if isinstance(x, dict)]
    cache = {}
    ghost_rows = scan_invalid(cfg, exists) if scan_invalid is not None else []
    n_ghost = len(ghost_rows) if isinstance(ghost_rows, list) else 0

    doc = docgen.Doc("FileMap 目录与标签手册", "收藏目录、标签层级、虚拟链接与智能文件夹",
                     app="FileMap")
    doc.meta_line("收藏目录 %d 个" % sum(len(items) for _n, items in _fav_collections(cfg)))
    doc.meta_line("标签 %d 个" % len(defs))
    doc.meta_line("文件标签记录 %d 条" % len(ftags))
    doc.meta_line("虚拟链接 %d 个" % len(links))
    doc.meta_line("智能文件夹 %d 个" % len(smarts))
    doc.meta_line("失效项 %d 条" % n_ghost)

    doc.section("概览").note(
        "路径来自当前电脑的收藏与标签配置；%s 的条目在原位置已找不到，"
        "可能是文件被移动而非删除。文档仅作盘点与参考，不修改任何文件。" % GHOST_TEXT)

    sec = doc.section("目录结构 / 收藏")
    for name, items in _fav_collections(cfg):
        label = name or "常用目录"
        good = [f for f in items if isinstance(f, dict)]
        doc.section("%s（%d 个）" % (label, len(good)), 3)
        if not good:
            sec.p("（空）")
            continue
        rows = []
        for fav in good:
            path = str(fav.get("path") or "")
            rows.append([str(fav.get("name") or os.path.basename(path) or path),
                         path + (" " + GHOST_TEXT if _ghost(cfg, path, exists, cache) else "")])
        sec.table(["名称", "路径"], rows)

    sec = doc.section("标签层级")
    names = sorted(defs, key=lambda n: (n.count("/"), n))
    if not names:
        sec.p("（暂无标签）")
    for name in names:
        info = defs.get(name)
        note = info.get("note", "") if isinstance(info, dict) else ""
        sec.p("%s%s" % (name, " — %s" % note if note else ""))
        matched = [p for p, recs in ftags.items()
                   if isinstance(recs, (list, tuple))
                   and any(isinstance(r, dict) and str(r.get("t", "")) == name for r in recs)]
        if not matched:
            sec.p("（该标签下无直接文件）")
            continue
        rows = []
        for path in sorted(matched, key=lambda p: (_ghost(cfg, p, exists, cache), str(p).lower())):
            rec = next((r for r in ftags[path]
                        if isinstance(r, dict) and str(r.get("t", "")) == name), {})
            link_note = _tags.link_note(cfg, path)
            rows.append([os.path.basename(str(path)) or str(path), str(path),
                         str(link_note or ""),
                         GHOST_TEXT if _ghost(cfg, path, exists, cache) else "有效"])
        sec.table(["名称", "路径", "说明", "状态"], rows)

    sec = doc.section("虚拟链接")
    if not links:
        sec.p("（暂无虚拟链接）")
    sec.table(["名称", "地址", "说明", "标签"], [
        [str(link.get("name") or ""), str(link.get("url") or ""), str(link.get("note") or ""),
         "、".join(str(t) for t in (_tags.names_for(cfg, link.get("path")) or []))]
        for link in links])

    sec = doc.section("智能文件夹")
    if not smarts:
        sec.p("（暂无智能文件夹）")
    sec.table(["名称", "搜索范围", "条件"], [
        [str(s.get("name") or ""), str(s.get("scope") or ""), str(s.get("query") or "全部")]
        for s in smarts])

    sec = doc.section("当前打开的目录")
    panes = cfg.get("panes") or []
    for idx, pane in enumerate(panes if isinstance(panes, list) else []):
        tabs = pane.get("tabs", []) if isinstance(pane, dict) else []
        paths = [str(t.get("path") or "") for t in tabs if isinstance(t, dict)]
        if paths:
            sec.bullets(["第 %d 栏：%s" % (idx + 1, " | ".join(paths))])
    return doc


def render(cfg, fmt="html", template=None, exists=None):
    """一步构建 + 渲染，返回字符串。"""
    doc = build_document(cfg, exists=exists)
    return docgen.render_html(doc, template=template) if fmt == "html" \
        else docgen.render_markdown(doc)
