# -*- coding: utf-8 -*-
"""filemap 统一数据层：层级标签、虚拟链接、收藏集、智能文件夹、最近文档、
路径迁移、体检、导入导出。纯 Python 无 Qt 依赖，可离线测试。

数据存于 config.cfg（app/cfg/filemap.json），结构与旧版 lib/filemap 对齐：
  tagDefs     {名称: {color, created, note, noteAt}}   "/" 表示层级
  fileTags    {规范路径: [{"t": 名称, "at": 时间戳}]}
  links       [{id, name, url, note, tags:[], group, created}]
  favorites   [{name, path}]
  favSets     {集合名: [路径]}    "/" 表示嵌套
  smarts      [{id, name, scope, query}]
  recentFiles [{path, at}]  最多 50
"""
import datetime
import json
import os
import re
import time

from . import config


# ---------------- 标签命名工具 ----------------

def clean_name(name):
    return str(name or "").strip().strip("/") or ""


def norm_path(path):
    """规范路径键。虚拟链接（filemap://link/<id>）不是文件系统路径，
    不能走 abspath（否则会被拼上当前工作目录），统一小写斜杠形式。"""
    s = str(path or "")
    if s.lower().startswith("filemap://"):
        return s.replace("\\", "/").lower().rstrip("/")
    return os.path.normcase(os.path.abspath(os.path.expanduser(s)))


def prefix_match(tag, name):
    """层级前缀匹配：tag='用例' 命中 name='用例' 与 '用例/接口'，反之不成立。"""
    t, n = str(tag or "").casefold(), str(name or "").casefold()
    return bool(t) and (n == t or n.startswith(t + "/"))


def _today():
    return datetime.date.today().isoformat()


TAG_COLORS = ("#0a84ff", "#5e5ce6", "#ff453a", "#ff9f0a",
              "#30d158", "#bf5af2", "#ff375f", "#64d2ff")
FAVICON_COLORS = TAG_COLORS


def next_color(defs):
    used = {}
    for info in (defs or {}).values():
        c = str((info or {}).get("color", "")).lower()
        used[c] = used.get(c, 0) + 1
    return min(TAG_COLORS, key=lambda c: (used.get(c, 0), TAG_COLORS.index(c)))


# ---------------- 标签定义 CRUD ----------------

def create_tag(cfg, name, color=None, note=""):
    name = clean_name(name)
    if not name:
        return {"ok": False, "error": "标签名无效"}
    defs = cfg.setdefault("tagDefs", {})
    if name in defs:
        return {"ok": False, "error": "标签已存在"}
    info = {"color": str(color or next_color(defs)).lower(),
            "created": _today(), "note": str(note or ""), "noteAt": ""}
    defs[name] = info
    config.save(cfg)
    return {"ok": True, "tag": {"name": name, **info}}


def rename_tag(cfg, old, new):
    """重命名标签：改 tagDefs 键 + 所有挂载/链接中的引用，层级一并迁移。"""
    old, new = clean_name(old), clean_name(new)
    defs = cfg.setdefault("tagDefs", {})
    if not old or old not in defs:
        return {"ok": False, "error": "标签不存在"}
    # 支持层级标签重命名/改父级：允许 "/"，但每段都要有效，且不能撞到已存在的其它标签。
    if not new or any(not seg.strip() for seg in new.split("/")):
        return {"ok": False, "error": "新名称无效"}
    changes = {}
    for name in list(defs):
        if name == old or name.startswith(old + "/"):
            changes[name] = new + name[len(old):]
    for target in changes.values():
        if target in defs and target not in changes:
            return {"ok": False, "error": "新名称已存在"}
    for name in list(changes):
        defs[changes[name]] = defs.pop(name)
    _apply_marks(cfg.get("fileTags", {}), changes)
    _apply_link_tags(cfg.get("links", []), changes)
    config.save(cfg)
    return {"ok": True, "changes": changes}


def set_tag_color(cfg, name, color):
    info = cfg.get("tagDefs", {}).get(clean_name(name))
    if not info:
        return {"ok": False, "error": "标签不存在"}
    if not isinstance(color, str) or not re.match(r"^#[0-9a-fA-F]{6}$", color):
        return {"ok": False, "error": "颜色格式无效"}
    info["color"] = color.lower()
    config.save(cfg)
    return {"ok": True, "color": info["color"]}


def set_tag_note(cfg, name, note):
    info = cfg.get("tagDefs", {}).get(clean_name(name))
    if not info:
        return {"ok": False, "error": "标签不存在"}
    info["note"] = str(note or "")
    info["noteAt"] = _today()
    config.save(cfg)
    return {"ok": True, "note": info["note"]}


def delete_tag(cfg, name):
    """删除标签（含子层级），返回影响范围；不删任何真实文件。"""
    name = clean_name(name)
    defs = cfg.get("tagDefs", {})
    if name not in defs:
        return {"ok": False, "error": "标签不存在"}
    affected = [n for n in defs if n == name or n.startswith(name + "/")]
    file_hits = sum(1 for marks in cfg.get("fileTags", {}).values()
                    if any(prefix_match(a, m.get("t", "")) for m in marks for a in affected))
    for n in affected:
        defs.pop(n, None)
    _untag_by_prefix(cfg, affected)
    config.save(cfg)
    return {"ok": True, "removed": affected, "fileHits": file_hits}


def list_tags(cfg):
    """返回 [{name, color, note, count, valid}]，count 为命中文件数。"""
    out = []
    for name, info in cfg.get("tagDefs", {}).items():
        count = sum(1 for marks in cfg.get("fileTags", {}).values()
                    if any(prefix_match(name, m.get("t", "")) for m in marks))
        out.append({"name": name, "color": info.get("color", TAG_COLORS[0]),
                    "note": info.get("note", ""), "count": count})
    out.sort(key=lambda x: x["name"].lower())
    return out


def _apply_marks(file_tags, changes):
    for marks in file_tags.values():
        for m in marks:
            t = m.get("t", "")
            if t in changes and changes[t] != t:
                m["t"] = changes[t]


def _apply_link_tags(links, changes):
    for link in links:
        link["tags"] = [changes.get(t, t) for t in link.get("tags", [])]


def _untag_by_prefix(cfg, names):
    for path, marks in list(cfg.get("fileTags", {}).items()):
        out = [m for m in marks if not any(prefix_match(n, m.get("t", "")) for n in names)]
        if out:
            cfg["fileTags"][path] = out
        else:
            cfg["fileTags"].pop(path, None)
    for link in cfg.get("links", []):
        link["tags"] = [t for t in link.get("tags", [])
                        if not any(prefix_match(n, t) for n in names)]


# ---------------- 打标签 ----------------

def names_for(cfg, path):
    return [m.get("t", "") for m in cfg.get("fileTags", {}).get(norm_path(path), [])
            if m.get("t")]


def add_tag(cfg, path, name):
    """给单个真实路径（或虚拟链接路径）打标签。"""
    name = clean_name(name)
    if not name:
        return {"ok": False, "error": "标签名无效"}
    if name not in cfg.get("tagDefs", {}):
        create_tag(cfg, name)
    key = norm_path(path)
    marks = cfg.setdefault("fileTags", {}).setdefault(key, [])
    if any(m.get("t") == name for m in marks):
        return {"ok": True, "changed": False}
    marks.append({"t": name, "at": time.time()})
    config.save(cfg)
    return {"ok": True, "changed": True}


def toggle_tag(cfg, paths, name):
    """多选打标：全部已有则统一取消，否则统一补挂（绝不反向删部分已有项）。"""
    name = clean_name(name)
    if not name or not paths:
        return {"ok": False, "error": "参数无效"}
    keys = [norm_path(p) for p in paths]
    have_all = all(any(m.get("t") == name for m in cfg.get("fileTags", {}).get(k, []))
                   for k in keys)
    for k in keys:
        marks = cfg.setdefault("fileTags", {}).setdefault(k, [])
        if have_all:
            cfg["fileTags"][k] = [m for m in marks if m.get("t") != name]
            if not cfg["fileTags"][k]:
                cfg["fileTags"].pop(k, None)
        elif not any(m.get("t") == name for m in marks):
            marks.append({"t": name, "at": time.time()})
    if name not in cfg.get("tagDefs", {}):
        create_tag(cfg, name)
    config.save(cfg)
    return {"ok": True, "action": "removed" if have_all else "added", "count": len(keys)}


def tagged_paths(cfg, name, exists=None):
    """标签聚合视图：跨目录，只查内存表；失效项标记。
    虚拟链接按 links 表判定存在性，不查文件系统。"""
    if exists is None:
        link_ids = {str(l.get("id", "")).lower() for l in cfg.get("links", [])}
        def exists(p):
            s = str(p or "")
            if s.lower().startswith("filemap://link/"):
                return s.rsplit("/", 1)[-1].lower() in link_ids
            return os.path.exists(s)
    out = []
    for path, marks in cfg.get("fileTags", {}).items():
        if any(prefix_match(name, m.get("t", "")) for m in marks):
            out.append({"path": path, "exists": bool(exists(path))})
    out.sort(key=lambda x: (not x["exists"], x["path"].lower()))
    return out


# ---------------- 虚拟链接 ----------------

def valid_url(url):
    return bool(re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", str(url or "").strip()))


def link_default_name(url):
    m = re.match(r"^[A-Za-z][\w+.-]*://([^/?#]+)", str(url or "").strip())
    return m.group(1) if m else ""


def add_link(cfg, url, name=None, note="", tags=None, group=""):
    url = str(url or "").strip()
    if not valid_url(url):
        return {"ok": False, "error": "URL 必须包含协议（如 https://）"}
    nums = [int(x[2:]) for x in [l.get("id", "") for l in cfg.get("links", [])]
            if str(x).startswith("ln") and str(x)[2:].isdigit()]
    lid = "ln%d" % (max(nums or [0]) + 1)
    item = {"id": lid, "name": str(name or link_default_name(url) or url), "url": url,
            "note": str(note or ""), "tags": list(tags or []), "group": str(group or ""),
            "created": _today()}
    cfg.setdefault("links", []).append(item)
    config.save(cfg)
    return {"ok": True, "link": item}


def update_link(cfg, lid, **fields):
    for link in cfg.get("links", []):
        if link.get("id") == lid:
            if "url" in fields and not valid_url(fields["url"]):
                return {"ok": False, "error": "URL 必须包含协议"}
            for k in ("name", "url", "note", "tags", "group"):
                if k in fields:
                    link[k] = fields[k]
            config.save(cfg)
            return {"ok": True, "link": link}
    return {"ok": False, "error": "链接不存在"}


def delete_link(cfg, lid):
    links = cfg.get("links", [])
    kept = [l for l in links if l.get("id") != lid]
    if len(kept) == len(links):
        return {"ok": False, "error": "链接不存在"}
    cfg["links"] = kept
    config.save(cfg)
    return {"ok": True}


def all_links(cfg):
    return [dict(l) for l in cfg.get("links", [])]


# ---------------- 收藏 ----------------

def add_favorite(cfg, name, path):
    name, path = str(name or "").strip(), str(path or "").strip()
    if not name or not path:
        return {"ok": False, "error": "名称和路径不能为空"}
    favs = cfg.setdefault("favorites", [])
    key = norm_path(path)
    if any(norm_path(f.get("path", "")) == key for f in favs):
        return {"ok": False, "error": "该路径已收藏"}
    favs.append({"name": name, "path": path})
    config.save(cfg)
    return {"ok": True}


def remove_favorite(cfg, path):
    key = norm_path(path)
    cfg["favorites"] = [f for f in cfg.get("favorites", [])
                        if norm_path(f.get("path", "")) != key]
    config.save(cfg)
    return {"ok": True}


def rename_favorite(cfg, path, name):
    name = str(name or "").strip()
    if not name:
        return {"ok": False, "error": "名称不能为空"}
    key = norm_path(path)
    for fav in cfg.get("favorites", []):
        if norm_path(fav.get("path", "")) == key:
            fav["name"] = name
            config.save(cfg)
            return {"ok": True}
    return {"ok": False, "error": "未找到该收藏"}


def rename_fav_set(cfg, old, new):
    old, new = str(old or "").strip().strip("/"), str(new or "").strip().strip("/")
    if not new:
        return {"ok": False, "error": "名称不能为空"}
    if not old or old not in cfg.get("favSets", {}):
        return {"ok": False, "error": "未找到该收藏集"}
    if old != new and new in cfg.get("favSets", {}):
        return {"ok": False, "error": "同名收藏集已存在"}
    sets = cfg.setdefault("favSets", {})
    paths = sets.pop(old)
    # 更新嵌套子集合的前缀
    migrated = {}
    for name, items in list(sets.items()):
        if name.startswith(old + "/"):
            migrated[new + name[len(old):]] = sets.pop(name)
    sets[new] = paths
    sets.update(migrated)
    config.save(cfg)
    return {"ok": True}


def delete_fav_set(cfg, name):
    name = str(name or "").strip().strip("/")
    sets = cfg.setdefault("favSets", {})
    if name not in sets:
        return {"ok": False, "error": "未找到该收藏集"}
    for key in [k for k in sets if k == name or k.startswith(name + "/")]:
        sets.pop(key, None)
    config.save(cfg)
    return {"ok": True}


def remove_from_set(cfg, set_name, path):
    set_name = str(set_name or "").strip().strip("/")
    key = norm_path(path)
    sets = cfg.setdefault("favSets", {})
    if set_name not in sets:
        return {"ok": False, "error": "未找到该收藏集"}
    sets[set_name] = [p for p in sets[set_name] if norm_path(p) != key]
    config.save(cfg)
    return {"ok": True}


def set_fav_set(cfg, name, paths):
    name = str(name or "").strip().strip("/")
    if not name:
        return {"ok": False, "error": "集合名无效"}
    cfg.setdefault("favSets", {})[name] = [str(p) for p in paths]
    config.save(cfg)
    return {"ok": True}


def add_to_set(cfg, set_name, path):
    set_name = str(set_name or "").strip().strip("/")
    if not set_name:
        return {"ok": False, "error": "集合名无效"}
    paths = cfg.setdefault("favSets", {}).setdefault(set_name, [])
    key = norm_path(path)
    if not any(norm_path(p) == key for p in paths):
        paths.append(path)
        config.save(cfg)
    return {"ok": True}


# ---------------- 智能文件夹查询解析 ----------------

def _cmp(value, op, target):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return False
    return {">": v > target, "<": v < target, ">=": v >= target,
            "<=": v <= target, "=": v == target}.get(op, False)


def _date_cmp(ts, op, day):
    import datetime as _dt
    try:
        d = _dt.datetime.fromtimestamp(float(ts)).date()
    except (OSError, OverflowError, ValueError, TypeError):
        return False
    return _cmp(d.toordinal(), op, day.toordinal())


def _glob_regex(glob):
    out = "^"
    for ch in glob:
        out += ".*" if ch == "*" else ("." if ch == "?" else re.escape(ch))
    return out + "$"


def _parse_ext_list(raw):
    """从 ext: 值解析扩展名集合；逗号/空格分隔均支持，返回 None 表示无效。"""
    parts = [x.strip().lstrip(".").lower() for x in re.split(r"[,，\s]+", str(raw or ""))]
    parts = [p for p in parts if p]
    if not parts or any("/" in p or "\\" in p for p in parts):
        return None
    return [p for p in dict.fromkeys(parts)]


def set_item_meta(cfg, key, meta):
    """写入侧栏条目扩展元数据。key = 'favSets:<name>' / 'smart:<id>' / 'link:<id>' / 'tag:<name>'。
    meta 为空字典时删除该键。返回 {ok}。"""
    key = str(key or "").strip()
    if not key or ":" not in key:
        return {"ok": False, "error": "元数据键无效"}
    if not isinstance(meta, dict):
        return {"ok": False, "error": "元数据格式无效"}
    bag = cfg.setdefault("itemMeta", {})
    if meta:
        # 仅保留可 JSON 序列化的值，避免污染配置
        try:
            json.dumps(meta)
        except (TypeError, ValueError):
            return {"ok": False, "error": "元数据含不可保存的值"}
        bag[key] = meta
    else:
        bag.pop(key, None)
    config.save(cfg)
    return {"ok": True}


def remove_item_meta(cfg, key):
    bag = cfg.setdefault("itemMeta", {})
    if bag.pop(str(key), None) is None:
        return {"ok": False, "error": "元数据不存在"}
    config.save(cfg)
    return {"ok": True}


def parse_query(text):
    """-> (predicate, info)。支持子串/通配/ext:/extnot:/size:/type:/tag:/tagnot:/re:/date:/path:/pathstart:。
    逻辑：token 间空格=AND，`OR`/`||`=OR，`(...)`=分组（支持嵌套），用于智能文件夹条件组。
    无效条件 -> 恒假谓词(is_never=True)，匹配空集，绝不退化成全匹配。"""
    state = {"has_test": False, "invalid": False}

    def never(_info):
        return False

    def atom(tok):
        """编译单个条件 token -> predicate；无效条件返回恒假。"""
        low = tok.lower()
        if low in ("or", "||", "(", ")"):
            return None
        state["has_test"] = True
        if low.startswith("extnot:"):
            exts = _parse_ext_list(tok[7:])
            if exts is None:
                state["invalid"] = True
                return never
            return lambda info, e=tuple(exts): info.get("ext", "").lower() not in e
        if low.startswith("ext:"):
            exts = _parse_ext_list(tok[4:])
            if exts is None:
                state["invalid"] = True
                return never
            return lambda info, e=tuple(exts): info.get("ext", "").lower() in e
        if low.startswith("size:"):
            m = re.match(r"^(>=|<=|>|<|=)(\d+(?:\.\d+)?)\s*(b|kb|mb|gb|tb)?$", low[5:])
            if not m:
                state["invalid"] = True; return never
            op, num, unit = m.group(1), float(m.group(2)), (m.group(3) or "b")
            size = num * {"b": 1, "kb": 1024, "mb": 1024**2, "gb": 1024**3, "tb": 1024**4}[unit]
            return lambda info, o=op, s=size: _cmp(info.get("size", 0), o, s)
        if low.startswith("type:"):
            t = low[5:]
            if t not in ("file", "dir", "文件", "目录", "文件夹"):
                state["invalid"] = True; return never
            want = t in ("dir", "目录", "文件夹")
            return lambda info, d=want: bool(info.get("isDir")) == d
        if low.startswith("tagnot:"):
            tag = tok[7:]
            if not tag:
                state["invalid"] = True; return never
            return lambda info, t=tag: not any(prefix_match(t, x) for x in info.get("tags", []))
        if low.startswith("tag:"):
            tag = tok[4:]
            if not tag:
                state["invalid"] = True; return never
            return lambda info, t=tag: any(prefix_match(t, x) for x in info.get("tags", []))
        if low.startswith("pathstart:"):
            val = low[10:]
            if not val:
                state["invalid"] = True; return never
            return lambda info, s=val: str(info.get("path", "")).lower().startswith(s)
        if low.startswith("path:"):
            val = low[5:]
            if not val:
                state["invalid"] = True; return never
            return lambda info, s=val: s in str(info.get("path", "")).lower()
        if low.startswith("re:"):
            pat = tok[3:]
            if not pat:
                state["invalid"] = True; return never
            try:
                rx = re.compile(pat, re.I)
            except re.error:
                state["invalid"] = True; return never
            return lambda info, r=rx: bool(r.search(info.get("name", "")))
        if low.startswith("date:"):
            m = re.match(r"^(>=|<=|>|<|=)(\d{4}-\d{2}-\d{2})$", low[5:])
            if not m:
                state["invalid"] = True; return never
            try:
                day = datetime.date.fromisoformat(m.group(2))
            except ValueError:
                state["invalid"] = True; return never
            return lambda info, o=m.group(1), d=day: _date_cmp(info.get("mtime", 0), o, d)
        if any(c in tok for c in "*?"):
            try:
                rx = re.compile(_glob_regex(tok), re.I)
            except re.error:
                state["invalid"] = True; return never
            return lambda info, r=rx: bool(r.match(info.get("name", "")))
        q = low
        return lambda info, s=q: s in info.get("name", "").lower()

    # 分词：把 ( ) OR || 作为独立逻辑 token；其余按空白切（条件值本身不含空格）
    toks = []
    for piece in str(text or "").split():
        buf = re.split(r"([()])", piece)
        for b in buf:
            if not b:
                continue
            if b == "OR" or b == "||" or b in ("(", ")"):
                toks.append(b)
            else:
                toks.append(b)

    pos = [0]

    def parse_or():
        parts = [parse_and()]
        while pos[0] < len(toks) and toks[pos[0]] in ("OR", "||"):
            pos[0] += 1
            parts.append(parse_and())
        if len(parts) == 1:
            return parts[0]
        return lambda info, ps=parts: any(p(info) for p in ps)

    def parse_and():
        parts = []
        while pos[0] < len(toks) and toks[pos[0]] not in ("OR", "||", ")"):
            if toks[pos[0]] == "(":
                pos[0] += 1
                inner = parse_or()
                if pos[0] < len(toks) and toks[pos[0]] == ")":
                    pos[0] += 1
                parts.append(inner)
            else:
                p = atom(toks[pos[0]])
                pos[0] += 1
                if p is not None:
                    parts.append(p)
        if not parts:
            return lambda _info: True
        if len(parts) == 1:
            return parts[0]
        return lambda info, ps=parts: all(p(info) for p in ps)

    predicate = parse_or() if toks else (lambda _info: True)
    info = {"is_never": state["invalid"], "empty": not state["has_test"]}
    return predicate, info


def save_smart(cfg, name, scope, query, sid=None, group=""):
    name = str(name or "").strip()
    if not name:
        return {"ok": False, "error": "名称不能为空"}
    smarts = cfg.setdefault("smarts", [])
    item = {"id": sid or ("sm%d" % (len(smarts) + 1)), "name": name,
            "scope": str(scope or ""), "query": str(query or ""),
            "group": str(group or "")}
    if sid:
        for i, s in enumerate(smarts):
            if s.get("id") == sid:
                smarts[i] = item
                break
    else:
        smarts.append(item)
    config.save(cfg)
    return {"ok": True, "smart": item}


def delete_smart(cfg, sid):
    cfg["smarts"] = [s for s in cfg.get("smarts", []) if s.get("id") != sid]
    config.save(cfg)
    return {"ok": True}


# ---------------- 路径迁移 ----------------

def apply_path_changes(cfg, mapping):
    """mapping: {旧规范路径: 新路径 或 None(删除)}。链式两遍迁移，每条最多用一次。"""
    changes = {norm_path(k): v for k, v in mapping.items()}

    def resolve_chain(start):
        cur, seen, steps = start, {start}, 0
        while cur in changes and changes[cur] is not None and steps < 32:
            nxt = norm_path(changes[cur])
            if nxt in seen:
                break
            seen.add(nxt)
            cur = nxt
            steps += 1
        return cur

    for old, marks in list(cfg.get("fileTags", {}).items()):
        key = norm_path(old)
        if key in changes:
            cfg["fileTags"].pop(old, None)
            if changes[key] is not None:
                cfg["fileTags"][resolve_chain(key)] = marks

    def migrate(items, get, setv):
        for item in list(items):
            key = norm_path(get(item))
            if key in changes:
                if changes[key] is None:
                    items.remove(item)
                else:
                    setv(item, resolve_chain(key))

    migrate(cfg.get("favorites", []), lambda f: f.get("path", ""),
            lambda f, v: f.__setitem__("path", v))
    for paths in cfg.get("favSets", {}).values():
        for i in list(range(len(paths)))[::-1]:
            key = norm_path(paths[i])
            if key in changes:
                if changes[key] is None:
                    paths.pop(i)
                else:
                    paths[i] = resolve_chain(key)
    migrate(cfg.get("recentFiles", []), lambda f: f.get("path", ""),
            lambda f, v: f.__setitem__("path", v))
    config.save(cfg)
    return {"ok": True}


# ---------------- 体检 ----------------

def health_check(cfg, exists=None):
    """扫描失效标签记录与收藏（含收藏集）路径，只报告不删。"""
    exists = exists or (lambda p: os.path.exists(p))
    issues = []
    for path, marks in cfg.get("fileTags", {}).items():
        if not exists(path):
            issues.append({"type": "标签", "path": path,
                           "owner": ", ".join(sorted({m.get("t", "") for m in marks}))})
    for fav in cfg.get("favorites", []):
        if not exists(fav.get("path", "")):
            issues.append({"type": "收藏", "path": fav.get("path", ""), "owner": fav.get("name", "")})
    for name, paths in cfg.get("favSets", {}).items():
        for p in paths:
            if not exists(p):
                issues.append({"type": "收藏集", "path": p, "owner": name})
    return issues


def clean_health(cfg, selections):
    """按勾选清理记录，不删文件。"""
    targets = {(s.get("type"), norm_path(s.get("path", ""))) for s in selections}
    for path in list(cfg.get("fileTags", {})):
        if ("标签", norm_path(path)) in targets:
            cfg["fileTags"].pop(path, None)
    cfg["favorites"] = [f for f in cfg.get("favorites", [])
                        if ("收藏", norm_path(f.get("path", ""))) not in targets]
    for name, paths in list(cfg.get("favSets", {}).items()):
        cfg["favSets"][name] = [p for p in paths
                                if ("收藏集", norm_path(p)) not in targets]
    config.save(cfg)
    return {"ok": True}


# ---------------- 导入导出 ----------------

EXPORT_KEYS = ("tagDefs", "fileTags", "links", "favorites", "favSets", "smarts", "recentFiles")


def export_snapshot(cfg):
    return {"app": "filemap", "version": 1, "exportedAt": _today(),
            "data": {k: cfg.get(k) for k in EXPORT_KEYS}}


def import_snapshot(cfg, payload, mode="merge"):
    """导入快照；格式不符拒绝；失败回滚；merge 合并 / replace 替换。"""
    if not isinstance(payload, dict) or payload.get("app") != "filemap":
        return {"ok": False, "error": "不是 filemap 快照"}
    data = payload.get("data")
    if not isinstance(data, dict):
        return {"ok": False, "error": "快照缺少 data 字段"}
    # 导入前校验：每个字段类型必须与默认值一致，坏快照整体拒绝（不半套写入）。
    ref = config.DEFAULTS
    for k in EXPORT_KEYS:
        if k not in data:
            continue
        expect = ref.get(k)
        val = data[k]
        if isinstance(expect, dict) and not isinstance(val, dict):
            return {"ok": False, "error": "快照字段 %s 格式错误" % k}
        if isinstance(expect, list) and not isinstance(val, list):
            return {"ok": False, "error": "快照字段 %s 格式错误" % k}
    backup = {k: json.loads(json.dumps(cfg.get(k))) for k in EXPORT_KEYS}
    try:
        for k in EXPORT_KEYS:
            if k not in data:
                continue
            val = data[k]
            if mode == "replace":
                cfg[k] = json.loads(json.dumps(val))
            elif isinstance(val, dict) and isinstance(cfg.get(k), dict):
                merged = json.loads(json.dumps(cfg[k])); merged.update(val); cfg[k] = merged
            elif isinstance(val, list) and isinstance(cfg.get(k), list):
                cfg[k] = _merge_list(cfg[k], val)
        config.save(cfg)
        return {"ok": True, "mode": mode}
    except Exception as exc:
        for k, v in backup.items():
            cfg[k] = v
        config.save(cfg)
        return {"ok": False, "error": "导入失败已回滚：%s" % exc}


def _merge_list(old, new):
    out = json.loads(json.dumps(old))
    seen = {json.dumps(x, sort_keys=True, ensure_ascii=False) for x in out}
    for x in new:
        key = json.dumps(x, sort_keys=True, ensure_ascii=False)
        if key not in seen:
            out.append(x)
            seen.add(key)
    return out
