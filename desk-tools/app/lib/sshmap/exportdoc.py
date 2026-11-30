# -*- coding: utf-8 -*-
"""SSHMap：把主机/命令/集合聚合成「可读文档」数据结构（纯数据层，不依赖 Qt）。

只做导出，不参与配置导入。文档列出所有 SSH 链接（主机）、快捷命令、标签
层级与集合/智能视图。含密码/令牌的字段不会进入文档，并在文档里注明脱敏边界。
"""
try:
    from ..common import docgen
except ImportError:                       # 顶层 sshmap 导入路径
    from common import docgen

try:
    from .config import build_tag_stats, split_smart_clauses
except ImportError:                       # 独立导入兜底：不依赖 config 也可渲染
    build_tag_stats = None
    split_smart_clauses = None


ENV_ORDER = ("生产", "跳板", "测试", "未标注")


def _host_line(host):
    user = str(host.get("user") or "")
    address = str(host.get("host") or "")
    port = host.get("port", 22)
    return "%s@%s:%s" % (user, address, port)


def build_document(hosts, commands, settings=None):
    """返回 docgen.Doc。hosts/commands/settings 均为内存结构，不修改。"""
    hosts = [h for h in (hosts or []) if isinstance(h, dict)]
    commands = [c for c in (commands or []) if isinstance(c, dict)]
    settings = settings if isinstance(settings, dict) else {}
    defs = settings.get("tag_defs", {})
    defs = defs if isinstance(defs, dict) else {}
    sets = [s for s in settings.get("sets", []) if isinstance(s, dict)]
    smarts = [s for s in settings.get("smarts", []) if isinstance(s, dict)]
    usage = settings.get("usage", {})
    usage = usage if isinstance(usage, dict) else {}

    by_id = {str(h.get("id", "")): h for h in hosts}

    doc = docgen.Doc("SSHMap 连接与命令手册", "全部主机、快捷命令、标签与集合的可读清单",
                     app="SSHMap")
    doc.meta_line("主机 %d 台" % len(hosts))
    doc.meta_line("生产主机 %d 台" % sum(1 for h in hosts if h.get("env") == "生产"))
    doc.meta_line("快捷命令 %d 条" % len(commands))
    doc.meta_line("标签 %d 个" % len(defs))
    doc.meta_line("集合 %d 个" % len(sets))
    doc.meta_line("智能视图 %d 个" % len(smarts))

    overview = doc.section("概览")
    overview.note("本文档只记录主机名、地址、端口、用户、标签与备注，不含密码、"
                  "私钥内容或会话输出。分享前请按公司规范确认地址与责任人信息是否需要脱敏。")

    sec = doc.section("主机 / SSH 链接")
    if not hosts:
        sec.p("（暂无主机）")
    for env in ENV_ORDER:
        group = [h for h in hosts if str(h.get("env") or "未标注") == env]
        if not group:
            continue
        doc.section("%s环境（%d 台）" % (env, len(group)), 3)
        for host in group:
            sub = doc.section(str(host.get("name") or "未命名主机"), 4)
            sub.kv([
                ("连接", _host_line(host)),
                ("环境", str(host.get("env") or "未标注")),
                ("标签", "、".join(str(t) for t in host.get("tags", ()) or ()) or "无"),
                ("身份文件", str(host.get("identityFile") or "默认密钥")),
                ("备注", str(host.get("note") or ""))])
            sub.code("ssh %s" % _host_line(host))

    sec = doc.section("快捷命令")
    if not commands:
        sec.p("（暂无快捷命令）")
    for idx, cmd in enumerate(commands, 1):
        sub = doc.section("%d. %s" % (idx, cmd.get("alias") or "未命名命令"), 3)
        pairs = [
            ("标签", "、".join(str(t) for t in cmd.get("tags", ()) or ()) or "无"),
            ("适用环境", "、".join(str(e) for e in cmd.get("envs", ()) or ()) or "全部"),
            ("收藏", "是" if cmd.get("starred") else "否"),
            ("只读模板", "是" if cmd.get("readonly") else "否"),
            ("说明", str(cmd.get("note") or ""))]
        entry = usage.get(str(cmd.get("id", "")))
        if isinstance(entry, dict):
            pairs.append(("执行次数", str(entry.get("count", 0))))
        sub.kv(pairs)
        if cmd.get("body"):
            sub.code(str(cmd["body"]))

    sec = doc.section("标签目录")
    stats = {}
    if build_tag_stats is not None:
        try:
            stats = build_tag_stats(hosts, commands, settings)
        except Exception:
            stats = {}
    names = sorted(set(list(defs) + list(stats)), key=lambda n: (n.count("/"), n))
    if not names:
        sec.p("（暂无标签）")
    for name in names:
        row = stats.get(name, {}) if isinstance(stats.get(name), dict) else {}
        note = str(defs.get(name, {}).get("note", "")) if isinstance(defs.get(name), dict) else ""
        sec.p("%s — 主机 %d 台 / 命令 %d 条%s" % (
            name, row.get("hosts", 0), row.get("commands", 0),
            "；%s" % note if note else ""))
        tagged_hosts = [str(h.get("name") or "") for h in hosts
                        if any(str(t) == name or str(t).startswith(name + "/")
                               for t in (h.get("tags", ()) or ()))]
        tagged_cmds = [str(c.get("alias") or "") for c in commands
                       if any(str(t) == name or str(t).startswith(name + "/")
                              for t in (c.get("tags", ()) or ()))]
        if tagged_hosts:
            sec.bullets(["主机：" + "、".join(tagged_hosts)])
        if tagged_cmds:
            sec.bullets(["命令：" + "、".join(tagged_cmds)])

    sec = doc.section("收藏集")
    if not sets:
        sec.p("（暂无收藏集）")
    for node in sets:
        members = []
        for m in node.get("members", ()) or ():
            if not isinstance(m, dict):
                continue
            mid = str(m.get("id", ""))
            if m.get("kind") == "host":
                h = by_id.get(mid)
                members.append(str(h.get("name") or mid) if h else "(已删除)")
            else:
                members.append(mid)
        sec.p("%s（%d 项）%s" % (str(node.get("name") or "未命名集合"), len(members),
                                " — %s" % node.get("note") if node.get("note") else ""))
        if members:
            sec.bullets(members)

    sec = doc.section("智能视图")
    if not smarts:
        sec.p("（暂无智能视图）")
    for node in smarts:
        expr = str(node.get("expr") or "")
        clauses = split_smart_clauses(expr) if split_smart_clauses is not None else []
        sec.kv([("名称", str(node.get("name") or "")),
                ("说明", str(node.get("note") or "")),
                ("条件", "；".join(clauses) if clauses else expr)])
    return doc


def render(hosts, commands, settings=None, fmt="html", template=None):
    """一步构建 + 渲染，返回字符串。"""
    doc = build_document(hosts, commands, settings)
    return docgen.render_html(doc, template=template) if fmt == "html" \
        else docgen.render_markdown(doc)
