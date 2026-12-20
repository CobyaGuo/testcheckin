# -*- coding: utf-8 -*-
"""filemap 目录手册导出：Markdown / 单文件 HTML。

把常用目录、收藏集、标签、链接、智能文件夹整理成可读文档。纯字符串拼接，
无 Qt 依赖，便于离屏测试。HTML 走语义令牌配色，明暗自适应。
"""
import datetime
import html


def _esc(s):
    return html.escape(str(s or ""))


def build_markdown(cfg):
    lines = ["# FileMap 目录手册", ""]
    lines.append("> 导出时间：%s" % datetime.datetime.now().strftime("%Y-%m-%d %H:%M"))
    lines.append("")
    # 常用目录
    lines.append("## 常用目录")
    favs = cfg.get("favorites", [])
    if favs:
        for f in favs:
            lines.append("- **%s**：`%s`" % (f.get("name", ""), f.get("path", "")))
    else:
        lines.append("（无）")
    lines.append("")
    # 收藏集（层级用缩进）
    lines.append("## 收藏集")
    sets = cfg.get("favSets", {})
    if sets:
        for name in sorted(sets):
            depth = name.count("/")
            lines.append("%s- **%s**" % ("  " * depth, name.split("/")[-1]))
            for p in sets[name]:
                lines.append("%s  - `%s`" % ("  " * depth, p))
    else:
        lines.append("（无）")
    lines.append("")
    # 标签（层级转标题）
    lines.append("## 标签")
    defs = cfg.get("tagDefs", {})
    file_tags = cfg.get("fileTags", {})
    if defs:
        for name in sorted(defs):
            info = defs[name]
            count = sum(1 for marks in file_tags.values()
                        if any(m.get("t") == name or str(m.get("t", "")).startswith(name + "/") for m in marks))
            lines.append("### %s" % name)
            lines.append("%s- 颜色：%s ｜ 文件数：%d" % ("  " * name.count("/"), info.get("color", ""), count))
            if info.get("note"):
                lines.append("%s- 说明：%s" % ("  " * name.count("/"), info["note"]))
            # 失效项
            import os
            for path, marks in file_tags.items():
                if any(m.get("t") == name for m in marks) and not os.path.exists(path):
                    lines.append("%s- ⚠️ 已不存在：`%s`" % ("  " * name.count("/"), path))
    else:
        lines.append("（无）")
    lines.append("")
    # 链接
    lines.append("## 虚拟链接")
    links = cfg.get("links", [])
    if links:
        for l in links:
            lines.append("- **%s**：%s" % (l.get("name", ""), l.get("url", "")))
            if l.get("note"):
                lines.append("  - 说明：%s" % l["note"])
    else:
        lines.append("（无）")
    lines.append("")
    # 智能文件夹
    lines.append("## 智能文件夹")
    smarts = cfg.get("smarts", [])
    if smarts:
        for s in smarts:
            lines.append("- **%s**：范围 `%s` ｜ 查询 `%s`" %
                         (s.get("name", ""), s.get("scope", ""), s.get("query", "")))
    else:
        lines.append("（无）")
    return "\n".join(lines) + "\n"


def build_html(cfg, title="FileMap 目录手册"):
    md = build_markdown(cfg)
    # 极简 MD → HTML（标题/列表/粗体/代码/警示），够用且单文件
    import re
    out = []
    for line in md.split("\n"):
        if line.startswith("# "):
            out.append("<h1>%s</h1>" % _esc(line[2:]))
        elif line.startswith("## "):
            out.append("<h2>%s</h2>" % _esc(line[3:]))
        elif line.startswith("### "):
            out.append("<h3>%s</h3>" % _esc(line[4:]))
        elif line.startswith("> "):
            out.append("<blockquote>%s</blockquote>" % _esc(line[2:]))
        elif line.lstrip().startswith("- "):
            indent = len(line) - len(line.lstrip())
            text = line.lstrip()[2:]
            text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
            text = re.sub(r"`(.+?)`", r"<code>\1</code>", text)
            out.append('<div class="li" style="padding-left:%dpx">%s</div>' % (indent * 8, text))
        elif line.strip():
            out.append("<p>%s</p>" % _esc(line))
    body = "\n".join(out)
    return """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>%s</title><style>
:root{color-scheme:light dark;--bg:#fff;--fg:#1c1f26;--accent:#0a84ff;--muted:#6b7280;--code:#f2f3f7}
@media(prefers-color-scheme:dark){:root{--bg:#151821;--fg:#eef1f7;--accent:#0a84ff;--muted:#98a0ac;--code:#232836}}
body{font:14px/1.7 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;
max-width:860px;margin:0 auto;padding:32px 24px;background:var(--bg);color:var(--fg)}
h1{font-size:28px;margin:0 0 6px}h2{font-size:19px;margin:28px 0 10px;padding-bottom:6px;border-bottom:1px solid var(--muted)}
h3{font-size:15px;margin:16px 0 4px}blockquote{color:var(--muted);margin:0 0 16px}
.li{padding:2px 0}code{background:var(--code);padding:1px 5px;border-radius:4px;font-size:12px}
strong{color:var(--accent)}p{margin:4px 0}</style></head><body>
%s</body></html>
""" % (_esc(title), body)
