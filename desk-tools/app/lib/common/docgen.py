# -*- coding: utf-8 -*-
"""三产品共用的「可读文档」渲染底座（纯数据层，不依赖 Qt）。

与配置快照的 JSON 导入/导出完全不同：这里生成给人看的文档（HTML / Markdown），
内容结构是统一的 Section + Block，三产品只负责把各自数据填进来。

硬约束：导出的 HTML 必须是**单文件**——CSS 内联、无外部 link/script/img、
无 @import / url(http)。用户可把模板放在 cfg/export_template.html，模板用
{{TITLE}} {{SUBTITLE}} {{META}} {{GENERATED}} {{TOC}} {{BODY}} {{CSS}} {{APP}}
占位符；缺少 {{BODY}} 或含外链资源时回退内置模板，保证离线可读可分享。
"""
import html
import os
import re
from datetime import datetime

try:
    from .atomic import atomic_write_text
except ImportError:                       # 顶层 common 导入路径
    from common.atomic import atomic_write_text

TEMPLATE_NAME = "export_template.html"

# 内置模板：浅色纸张风格，打印友好；全部样式内联，零外部资源。
BUILTIN_CSS = """
:root { color-scheme: light; --ink:#1f2430; --muted:#687186; --line:#e3e6ee;
        --accent:#3d6bd8; --paper:#ffffff; --soft:#f6f7fb; --code:#f3f5fa; }
* { box-sizing: border-box; }
body { margin:0; padding:32px 20px 64px; background:#eef0f5; color:var(--ink);
       font-family:"Segoe UI","Microsoft YaHei",system-ui,sans-serif; font-size:14px; line-height:1.65; }
.sheet { max-width:960px; margin:0 auto; background:var(--paper); border:1px solid var(--line);
         border-radius:14px; padding:36px 44px 48px; box-shadow:0 8px 28px rgba(30,40,70,.08); }
h1 { font-size:27px; margin:0 0 6px; letter-spacing:.3px; }
h2 { font-size:20px; margin:32px 0 12px; padding-bottom:7px; border-bottom:2px solid var(--line); }
h3 { font-size:16px; margin:22px 0 8px; }
.subtitle { color:var(--muted); margin:0 0 14px; }
.meta { color:var(--muted); font-size:12.5px; margin:0 0 6px; }
.generated { color:var(--muted); font-size:12px; margin:0; }
.toc { background:var(--soft); border:1px solid var(--line); border-radius:9px;
       padding:12px 18px; margin:22px 0 28px; }
.toc-title { font-weight:600; margin-bottom:6px; }
.toc ol { margin:0; padding-left:20px; }
.toc a { color:var(--accent); text-decoration:none; }
.toc a:hover { text-decoration:underline; }
p { margin:8px 0; }
ul { margin:8px 0; padding-left:22px; }
li { margin:3px 0; }
.note { background:#fff8e8; border-left:3px solid #e5a93a; border-radius:6px;
        padding:8px 12px; margin:10px 0; color:#5a4a25; }
pre { background:var(--code); border:1px solid var(--line); border-radius:8px;
      padding:11px 14px; overflow:auto; white-space:pre-wrap; word-break:break-all;
      font-family:Consolas,"Cascadia Mono",monospace; font-size:12.5px; margin:8px 0; }
code { font-family:Consolas,"Cascadia Mono",monospace; }
table { width:100%; border-collapse:collapse; margin:10px 0 16px; font-size:13px; }
th, td { border:1px solid var(--line); padding:7px 10px; text-align:left; vertical-align:top; }
th { background:var(--soft); font-weight:600; white-space:nowrap; }
tr:nth-child(even) td { background:#fbfcfe; }
footer { color:var(--muted); font-size:11.5px; margin-top:34px; text-align:center; }
@media print { body{background:#fff;padding:0;} .sheet{border:0;box-shadow:none;padding:0;} .toc{display:none;} }
"""

BUILTIN_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{TITLE}}</title>
<style>
{{CSS}}
</style>
</head>
<body>
<div class="sheet">
<h1 id="doc-title">{{TITLE}}</h1>
<p class="subtitle">{{SUBTITLE}}</p>
<p class="meta">{{META}}</p>
<p class="generated">生成时间：{{GENERATED}}</p>
{{TOC}}
<main>
{{BODY}}
</main>
<footer>{{APP}} · 单文件离线文档，可直接分享</footer>
</div>
</body>
</html>
"""

_PLACEHOLDERS = ("TITLE", "SUBTITLE", "META", "GENERATED", "TOC", "BODY", "CSS", "APP")


def _as_text(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "是" if value else "否"
    return str(value)


class Section:
    """文档的一节：标题 + 若干块。"""

    def __init__(self, title, level=2):
        self.title = _as_text(title)
        self.level = max(1, min(6, int(level)))
        self.blocks = []

    def p(self, text):
        self.blocks.append(("p", _as_text(text)))
        return self

    def bullets(self, items):
        self.blocks.append(("ul", [_as_text(x) for x in (items or [])]))
        return self

    def table(self, headers, rows):
        self.blocks.append(("table", [_as_text(h) for h in (headers or [])],
                            [[_as_text(c) for c in row] for row in (rows or [])]))
        return self

    def kv(self, pairs):
        self.blocks.append(("kv", [( _as_text(k), _as_text(v)) for k, v in (pairs or [])]))
        return self

    def code(self, text):
        self.blocks.append(("code", _as_text(text)))
        return self

    def note(self, text):
        self.blocks.append(("note", _as_text(text)))
        return self


class Doc:
    """一份文档：元信息 + 有序章节。"""

    def __init__(self, title, subtitle="", app="", generated=None):
        self.title = _as_text(title)
        self.subtitle = _as_text(subtitle)
        self.app = _as_text(app)
        self.generated = _as_text(generated) or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.meta = []
        self.sections = []

    def meta_line(self, text):
        self.meta.append(_as_text(text))
        return self

    def section(self, title, level=2):
        sec = Section(title, level)
        self.sections.append(sec)
        return sec

    @property
    def item_count(self):
        return len(self.sections)


# ---------------------------------------------------------------------------
# Markdown
# ---------------------------------------------------------------------------
def _md_cell(text):
    return _as_text(text).replace("\\", "\\\\").replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def _md_fence(text):
    longest = max([len(m) for m in re.findall(r"`+", text)] or [0])
    return "`" * max(3, longest + 1)


def render_markdown(doc):
    """渲染为 Markdown（UTF-8 字符串）。表格单元格与代码块都做转义。"""
    if not isinstance(doc, Doc):
        raise TypeError("doc 必须是 Doc 实例")
    lines = ["# " + doc.title, ""]
    if doc.subtitle:
        lines += ["> " + doc.subtitle, ""]
    for item in doc.meta:
        lines.append("> " + item)
    if doc.meta:
        lines.append("")
    lines += ["> 生成时间：%s" % doc.generated, ""]

    for sec in doc.sections:
        lines.append("%s %s" % ("#" * sec.level, sec.title))
        lines.append("")
        for block in sec.blocks:
            kind = block[0]
            if kind == "p":
                lines += [_as_text(block[1]).replace("\r", " "), ""]
            elif kind == "note":
                lines += ["> %s" % _as_text(block[1]).replace("\n", " "), ""]
            elif kind == "ul":
                lines += ["- " + item for item in block[1]] + [""]
            elif kind == "kv":
                lines += ["- **%s**：%s" % (k, v.replace("\n", " ")) for k, v in block[1]] + [""]
            elif kind == "code":
                fence = _md_fence(block[1])
                lines += [fence, _as_text(block[1]).rstrip("\n"), fence, ""]
            elif kind == "table":
                headers, rows = block[1], block[2]
                if headers:
                    lines.append("| " + " | ".join(_md_cell(h) for h in headers) + " |")
                    lines.append("| " + " | ".join("---" for _ in headers) + " |")
                for row in rows:
                    lines.append("| " + " | ".join(_md_cell(c) for c in row) + " |")
                lines.append("")
    return "\n".join(lines).rstrip() + "\n"


# ---------------------------------------------------------------------------
# HTML（单文件）
# ---------------------------------------------------------------------------
def _safe(text):
    return html.escape(_as_text(text), quote=True)


def _render_html_body(doc):
    parts = []
    for idx, sec in enumerate(doc.sections, 1):
        tag = "h%d" % sec.level
        parts.append('<%s id="s%d">%s</%s>' % (tag, idx, _safe(sec.title), tag))
        for block in sec.blocks:
            kind = block[0]
            if kind == "p":
                parts.append("<p>%s</p>" % _safe(block[1]).replace("\n", "<br>"))
            elif kind == "note":
                parts.append('<div class="note">%s</div>' % _safe(block[1]).replace("\n", "<br>"))
            elif kind == "ul":
                if block[1]:
                    parts.append("<ul>%s</ul>" % "".join("<li>%s</li>" % _safe(x) for x in block[1]))
            elif kind == "kv":
                if block[1]:
                    parts.append("<ul>%s</ul>" % "".join(
                        "<li><strong>%s</strong>：%s</li>" % (_safe(k), _safe(v).replace("\n", "<br>"))
                        for k, v in block[1]))
            elif kind == "code":
                parts.append("<pre><code>%s</code></pre>" % _safe(block[1]).rstrip("\n"))
            elif kind == "table":
                headers, rows = block[1], block[2]
                if headers:
                    parts.append("<table><thead><tr>%s</tr></thead><tbody>%s</tbody></table>" % (
                        "".join("<th>%s</th>" % _safe(h) for h in headers),
                        "".join("<tr>%s</tr>" % "".join("<td>%s</td>" % _safe(c).replace("\n", "<br>")
                                                        for c in row) for row in rows)))
    return "\n".join(parts)


def _render_toc(doc):
    if not doc.sections:
        return ""
    items = "".join('<li><a href="#s%d">%s</a></li>' % (i, _safe(sec.title))
                    for i, sec in enumerate(doc.sections, 1))
    return '<nav class="toc"><div class="toc-title">目录</div><ol>%s</ol></nav>' % items


def _strip_external(html_text):
    """移除模板里的外链资源，保证产物是真正的单 HTML 文件。返回 (文本, 移除项数)。"""
    removed = 0

    def drop_link(match):
        nonlocal removed
        removed += 1
        return ""

    # 外部样式 / 脚本 / 图片：只处理带 src/href 且指向网络或绝对路径的资源标签
    html_text = re.sub(r"<link\b[^>]*>", drop_link, html_text, flags=re.I)
    html_text = re.sub(r"<script\b[^>]*\bsrc\s*=[^>]*>\s*</script\s*>", drop_link,
                       html_text, flags=re.I)
    html_text = re.sub(r"<img\b[^>]*\bsrc\s*=\s*([\"']?)(?:https?:|//|file:)[^>]*>",
                       drop_link, html_text, flags=re.I)
    html_text, n = re.subn(r"@import\s+[^;]+;", "", html_text, flags=re.I)
    removed += n
    html_text, n = re.subn(r"url\(\s*([\"']?)(?:https?:|//)[^)]*\)", "", html_text, flags=re.I)
    removed += n
    return html_text, removed


def render_html(doc, template=None):
    """渲染为单文件 HTML 字符串。

    template 可为模板文本或模板文件路径；None 时用内置模板。模板缺 {{BODY}}
    或读取失败时回退内置模板；模板内的外链资源会被剥离以守住单文件约束。
    """
    if not isinstance(doc, Doc):
        raise TypeError("doc 必须是 Doc 实例")
    tpl = BUILTIN_TEMPLATE
    if template:
        try:
            if os.path.isfile(str(template)):
                with open(template, "r", encoding="utf-8-sig") as fh:
                    candidate = fh.read()
            else:
                candidate = str(template)
            if "{{BODY}}" in candidate:
                tpl = candidate
        except (OSError, ValueError):
            tpl = BUILTIN_TEMPLATE

    values = {
        "TITLE": _safe(doc.title),
        "SUBTITLE": _safe(doc.subtitle),
        "META": " · ".join(_safe(m) for m in doc.meta),
        "GENERATED": _safe(doc.generated),
        "TOC": _render_toc(doc),
        "BODY": _render_html_body(doc),
        "CSS": BUILTIN_CSS,
        "APP": _safe(doc.app) or "桌面工具集",
    }

    def repl(match):
        key = match.group(1)
        return values.get(key, match.group(0))

    out = re.sub(r"\{\{([A-Z]+)\}\}", repl, tpl)
    out, _removed = _strip_external(out)
    return out


def load_template(cfg_dir):
    """从配置目录读取 export_template.html；不存在/损坏返回 None（用内置模板）。"""
    if not cfg_dir:
        return None
    path = os.path.join(str(cfg_dir), TEMPLATE_NAME)
    try:
        if not os.path.isfile(path):
            return None
        with open(path, "r", encoding="utf-8-sig") as fh:
            text = fh.read()
        return text if "{{BODY}}" in text else None
    except (OSError, ValueError):
        return None


def write_document(path, doc, fmt="html", template=None):
    """渲染并原子写入目标文件；返回 None 表示成功，否则返回错误文本。"""
    fmt = (fmt or "html").lower()
    if fmt in ("md", "markdown"):
        text = render_markdown(doc)
    else:
        text = render_html(doc, template=template)
    return atomic_write_text(path, text)


__all__ = [
    "Doc", "Section", "TEMPLATE_NAME", "BUILTIN_CSS", "BUILTIN_TEMPLATE",
    "render_markdown", "render_html", "load_template", "write_document",
    "atomic_write_text",
]
