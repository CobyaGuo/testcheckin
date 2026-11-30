# -*- coding: utf-8 -*-
"""CommandMap：把内存配置聚合成「可读文档」数据结构（纯数据层，不依赖 Qt）。

只做导出，不参与配置快照的导入/合并；文档展示所有命令、标签层级、集合、
智能条件与执行统计，供阅读、检索与分享。
"""
from datetime import datetime

try:
    from ..common import docgen
except ImportError:                       # 顶层 commandmap 导入路径
    from common import docgen


def _when(ts):
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OSError):
        return "-"


def _type_label(cmd):
    typ = str(cmd.get("type") or "shell")
    if typ == "open":
        return "链接入口"
    return {"shell": "Shell", "cmd": "命令行", "python": "Python"}.get(typ, typ)


def _tag_names(commands, tag_defs):
    """名字池 = 定义过的标签 + 父层级 + 命令实际用到（与界面口径一致）。"""
    names = set()
    for name in (tag_defs or {}):
        if isinstance(name, str) and name.strip():
            parts = [p.strip() for p in name.split("/") if p.strip()]
            for i in range(1, len(parts) + 1):
                names.add("/".join(parts[:i]))
    for cmd in commands or []:
        for tag in cmd.get("tags", ()) or ():
            tag = str(tag).strip()
            parts = [p for p in tag.split("/") if p]
            for i in range(1, len(parts) + 1):
                names.add("/".join(parts[:i]))
    return sorted(names, key=lambda n: (n.count("/"), n))


def build_document(commands, settings=None, usage=None, tag_defs=None):
    """返回 docgen.Doc。入参都是内存结构，函数不修改它们。"""
    commands = [c for c in (commands or []) if isinstance(c, dict)]
    settings = settings if isinstance(settings, dict) else {}
    usage = usage if isinstance(usage, dict) else {}
    defs = tag_defs if isinstance(tag_defs, dict) else settings.get("tag_defs", {})
    defs = defs if isinstance(defs, dict) else {}
    sets = [s for s in settings.get("sets", []) if isinstance(s, dict)]
    smarts = [r for r in settings.get("smarts", []) if isinstance(r, dict)]
    by_id = {str(c.get("id", "")): c for c in commands}
    links = [c for c in commands if str(c.get("type", "")) == "open"]

    doc = docgen.Doc("CommandMap 命令手册", "命令、标签、收藏集与智能条件的可读清单",
                     app="CommandMap")
    doc.meta_line("命令 %d 条" % len(commands))
    doc.meta_line("标签 %d 个" % len(_tag_names(commands, defs)))
    doc.meta_line("收藏集 %d 个" % len(sets))
    doc.meta_line("智能条件 %d 条" % len(smarts))
    doc.meta_line("链接入口 %d 个" % len(links))

    overview = doc.section("概览")
    overview.p("共 %d 条命令：Shell %d、命令行 %d、Python %d、链接入口 %d。" % (
        len(commands),
        sum(1 for c in commands if c.get("type") == "shell"),
        sum(1 for c in commands if c.get("type") == "cmd"),
        sum(1 for c in commands if c.get("type") == "python"),
        len(links)))
    if settings.get("skipTimeout"):
        overview.note("当前已开启「忽略超时」：运行时所有命令都不受单条超时限制。")

    section = doc.section("命令清单")
    if not commands:
        section.p("（暂无命令）")
    for idx, cmd in enumerate(commands, 1):
        cid = str(cmd.get("id", ""))
        sec = doc.section("%d. %s" % (idx, cmd.get("alias") or "未命名命令"), 3)
        entry = usage.get(cid)
        entry = entry if isinstance(entry, dict) else {}
        pairs = [
            ("类型", _type_label(cmd)),
            ("标签", "、".join(str(t) for t in cmd.get("tags", ()) or ()) or "无"),
            ("超时", ("不限时" if not cmd.get("timeoutSec") else "%s 秒" % cmd["timeoutSec"])),
            ("并行", str(cmd.get("parallel") or "允许")),
            ("工作目录", str(cmd.get("cwd") or "默认")),
            ("执行次数", str(entry.get("count", 0))),
            ("最后执行", _when(entry.get("last_ts"))),
        ]
        env = cmd.get("env")
        if isinstance(env, dict) and env:
            pairs.append(("环境变量", "; ".join("%s=%s" % (k, v) for k, v in sorted(env.items()))))
        if cmd.get("note"):
            pairs.insert(1, ("说明", str(cmd["note"])))
        sec.kv(pairs)
        if cmd.get("body"):
            sec.code(str(cmd["body"]))

    sec = doc.section("标签目录")
    tags = _tag_names(commands, defs)
    if not tags:
        sec.p("（暂无标签）")
    for name in tags:
        meta = defs.get(name)
        note = meta.get("note", "") if isinstance(meta, dict) else ""
        matched = [str(c.get("alias") or "未命名命令") for c in commands
                   if any(str(t) == name or str(t).startswith(name + "/")
                          for t in (c.get("tags", ()) or ()))]
        sec.p("%s（%d 条）%s" % (name, len(matched), " — %s" % note if note else ""))
        if matched:
            sec.bullets(matched)

    sec = doc.section("收藏集")
    if not sets:
        sec.p("（暂无收藏集）")

    def walk(nodes, depth, seen):
        for node in nodes:
            if not isinstance(node, dict) or id(node) in seen:
                continue
            seen.add(id(node))
            name = str(node.get("name") or "未命名集合")
            members = [by_id.get(str(i), "(已删除)") for i in (node.get("ids") or [])]
            titles = [str(m.get("alias") or m) for m in members if isinstance(m, dict)]
            sec.p("%s%s（%d 条）%s" % ("　" * depth, name, len(titles),
                                      " — %s" % node.get("note") if node.get("note") else ""))
            if titles:
                sec.bullets(titles)
            walk(node.get("children") or [], depth + 1, seen)

    walk(sets, 0, set())

    sec = doc.section("智能条件")
    if not smarts:
        sec.p("（暂无智能条件）")
    for rule in smarts:
        sec.kv([
            ("名称", str(rule.get("name") or "")),
            ("条件", "%s %s %s" % (rule.get("field", ""), rule.get("op", ""), rule.get("value", ""))),
            ("说明", str(rule.get("note") or "")),
        ])

    sec = doc.section("链接入口")
    if not links:
        sec.p("（暂无链接入口）")
    for cmd in links:
        sec.kv([("名称", str(cmd.get("alias") or "")),
                ("地址", str(cmd.get("body") or "")),
                ("说明", str(cmd.get("note") or ""))])
    return doc


def render(commands, settings=None, usage=None, tag_defs=None, fmt="html", template=None):
    """一步构建 + 渲染，返回字符串（供 UI 与测试共用）。"""
    doc = build_document(commands, settings, usage, tag_defs)
    return docgen.render_html(doc, template=template) if fmt == "html" \
        else docgen.render_markdown(doc)
