# -*- coding: utf-8 -*-
"""SSHMap：配置读写与标签/收藏集/智能视图数据层（逐字段容错 + 原子写）。"""
from .common import *

# ---------------------------------------------------------------------------
# 配置：逐字段容错 + 缺失时自动创建预置示例 + 原子写
# ---------------------------------------------------------------------------
def default_hosts():
    return [
        {"id": "h1", "name": "in-test-01", "user": "qa", "host": "10.2.1.11", "port": 22,
         "identityFile": "", "tags": ["测试"], "env": "测试", "note": "印度测试机"},
        {"id": "h2", "name": "us-jumpbox", "user": "ops", "host": "10.3.0.5", "port": 22,
         "identityFile": "", "tags": ["跳板"], "env": "跳板", "note": ""},
    ]


def default_commands():
    return [
        {"id": "s1", "alias": "看应用日志尾", "body": "tail -n 50 /var/log/app.log",
         "tags": ["日志"], "note": "", "starred": True, "readonly": True, "envs": []},
        {"id": "s2", "alias": "服务状态", "body": "systemctl status app",
         "tags": ["运维"], "note": "", "starred": False, "readonly": True, "envs": []},
        {"id": "s3", "alias": "磁盘占用", "body": "df -h /",
         "tags": ["运维"], "note": "", "starred": False, "readonly": True, "envs": []},
    ]


def _text(value, default=""):
    return value if isinstance(value, str) else default


def _tags(value, where, warnings):
    if not isinstance(value, list):
        warnings.append("%s.tags 无效→[]" % where)
        return []
    good = [t.strip() for t in value if isinstance(t, str) and t.strip()]
    if len(good) != len(value):
        warnings.append("%s.tags 含无效项→已过滤" % where)
    return list(dict.fromkeys(good))


def _bool(value, default=False):
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ("true", "1", "yes"):
        return True
    return default


def _env_of(item, tags, name, where, warnings):
    """旧配置缺 env 时按 tags/名字推断，绝不把未知主机误标成生产。"""
    raw = _text(item.get("env")).strip()
    if raw:
        if raw in ENV_CHOICES:
            return raw
        warnings.append("%s.env 未知→未标注" % where)
        return "未标注"
    text = " ".join(tags + [name]).lower()
    if any(k in text for k in ("prod", "生产", "正式", "online")):
        return "生产"
    if any(k in text for k in ("跳板", "jump")):
        return "跳板"
    if any(k in text for k in ("测试", "test", "dev", "开发")):
        return "测试"
    return "未标注"


def _envs_of(item, where, warnings):
    value = item.get("envs")
    if value is None:
        return []
    if not isinstance(value, list):
        warnings.append("%s.envs 无效→[]（适用全部环境）" % where)
        return []
    good = [v for v in value if isinstance(v, str) and v in ENV_CHOICES]
    if len(good) != len(value):
        warnings.append("%s.envs 含无效项→已过滤" % where)
    return list(dict.fromkeys(good))


def _ids(items, prefix, where, warnings):
    used, result = set(), []
    for i, item in enumerate(items):
        name = "%s[%d]" % (where, i)
        if not isinstance(item, dict):
            warnings.append("%s 不是对象→已忽略" % name)
            continue
        cid = item.get("id")
        if not isinstance(cid, str) or not cid.strip():
            cid = "%s%02d" % (prefix, i + 1)
            warnings.append("%s.id 缺失→%s" % (name, cid))
        if cid in used:
            n = 2
            while "%s_%d" % (cid, n) in used:
                n += 1
            warnings.append("%s.id 重复→%s_%d" % (name, cid, n))
            cid = "%s_%d" % (cid, n)
        used.add(cid)
        result.append((cid, item, name))
    return result


def _read_json(path, defaults, key):
    """返回 (条目列表, warnings)；文件不存在时由 ensure_configs 预置。"""
    warnings = []
    if not path.exists():
        return [dict(x) for x in defaults], warnings
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return [dict(x) for x in defaults], ["%s 解析失败：%s（已回退预置）" % (path.name, exc)]
    if not isinstance(raw, dict):
        return [dict(x) for x in defaults], ["%s 根节点不是对象（已回退预置）" % path.name]
    if not isinstance(raw.get("version", 1), int) or isinstance(raw.get("version"), bool):
        warnings.append("%s.version 无效→1" % path.name)
    src = raw.get(key)
    if not isinstance(src, list):
        warnings.append("%s.%s 不是数组→回退预置" % (path.name, key))
        return [dict(x) for x in defaults], warnings
    return src, warnings


def load_hosts():
    src, warnings = _read_json(HOSTS_PATH, default_hosts(), "hosts")
    out = []
    for cid, item, where in _ids(src, "h", "hosts", warnings):
        name = _text(item.get("name")).strip() or "未命名主机"
        if not name:
            warnings.append("%s.name 无效→未命名主机" % where)
        user = _text(item.get("user")).strip() or "root"
        host = _text(item.get("host")).strip() or "127.0.0.1"
        port = item.get("port", 22)
        try:
            if isinstance(port, bool):
                raise ValueError
            port = int(port)
            if not 1 <= port <= 65535:
                raise ValueError
        except (TypeError, ValueError):
            warnings.append("%s.port 无效→22" % where)
            port = 22
        tags = _tags(item.get("tags"), where, warnings)
        out.append({
            "id": cid, "name": name, "user": user, "host": host, "port": port,
            "identityFile": _text(item.get("identityFile")).strip(),
            "tags": tags, "env": _env_of(item, tags, name, where, warnings),
            "note": _text(item.get("note")),
        })
    return out, warnings


def load_commands():
    src, warnings = _read_json(COMMANDS_PATH, default_commands(), "commands")
    out = []
    for cid, item, where in _ids(src, "s", "commands", warnings):
        alias = _text(item.get("alias")).strip()
        if not alias:
            warnings.append("%s.alias 缺失→未命名命令" % where)
            alias = "未命名命令"
        out.append({
            "id": cid, "alias": alias, "body": _text(item.get("body")),
            "tags": _tags(item.get("tags"), where, warnings),
            "note": _text(item.get("note")),
            "starred": _bool(item.get("starred")),
            "readonly": _bool(item.get("readonly")),
            "envs": _envs_of(item, where, warnings),
        })
    return out, warnings


def default_settings():
    """导航树/界面状态的可选数据；旧配置缺字段时全部按空处理。"""
    return {
        "ui": {},                 # geometry / splitter / ratio / maximized / 展开态
        "tag_defs": {},           # {标签名: {"note": 描述}}
        "sets": [],               # 嵌套收藏集 [{id,name,note,parent,members:[...]}]
        "smarts": [],             # 智能视图 [{id,name,note,expr}]
        "usage": {},              # {命令id: {count,last_ts}}
        "recent_ids": [],         # 持久化「最近使用」
    }


def load_settings():
    """逐字段容错；损坏文件不阻断启动，返回 (settings, warnings)。"""
    warnings = []
    out = default_settings()
    if not SETTINGS_PATH.exists():
        return out, warnings
    try:
        raw = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
    except Exception as exc:
        return out, ["%s 解析失败：%s（已回退空设置）" % (SETTINGS_PATH.name, exc)]
    if not isinstance(raw, dict):
        return out, ["%s 根节点不是对象（已回退空设置）" % SETTINGS_PATH.name]
    for key, typ in (("ui", dict), ("tag_defs", dict), ("usage", dict),
                     ("sets", list), ("smarts", list), ("recent_ids", list)):
        val = raw.get(key)
        if isinstance(val, typ):
            out[key] = val
        elif key in raw:
            warnings.append("%s.%s 类型无效→已忽略" % (SETTINGS_PATH.name, key))
    # 逐项校验 tag_defs 的 note
    for name, meta in list(out["tag_defs"].items()):
        if not isinstance(name, str) or not isinstance(meta, dict):
            out["tag_defs"].pop(name, None)
            warnings.append("tag_defs 含无效项→已忽略")
    out["recent_ids"] = [x for x in out["recent_ids"] if isinstance(x, str)]
    return out, warnings


def save_settings(settings):
    """原子写：同目录临时文件 → fsync → os.replace，返回 None 表示成功。"""
    return save_json(SETTINGS_PATH, {"version": 1, **settings})


# ---------------------------------------------------------------------------
# 数据层：层级标签 / 嵌套收藏集 / 智能视图 / 命令索引（单遍 + 指纹缓存）
# ---------------------------------------------------------------------------
def norm_tag(tag):
    """层级标签：用 / 表示层级，逐段去空白；空段剔除。"""
    if not isinstance(tag, str):
        return ""
    parts = [p.strip() for p in tag.split("/") if p.strip()]
    return "/".join(parts)


def tag_prefix_match(tag, name):
    """标签归属：自身或任意子层级（t == name 或 t 以 name/ 开头）。"""
    return tag == name or tag.startswith(name + "/")


def build_tag_stats(hosts, commands, settings):
    """一次遍历算出全部标签（含父层级）的主机数/命令数；不再逐标签全表扫描。

    返回 {name: {"hosts": n, "commands": n, "note": str}}。
    """
    stats = {}
    def ensure(tag, key=None):
        tag = norm_tag(tag)
        if not tag:
            return
        parts = tag.split("/")
        for i in range(1, len(parts) + 1):
            name = "/".join(parts[:i])
            row = stats.setdefault(name, {"hosts": 0, "commands": 0, "note": ""})
            if key:
                row[key] += 1
    for host in hosts:
        for tag in host.get("tags", []):
            ensure(tag, "hosts")
    for cmd in commands:
        for tag in cmd.get("tags", []):
            ensure(tag, "commands")
    defs = settings.get("tag_defs", {}) if isinstance(settings.get("tag_defs"), dict) else {}
    # 只定义未使用的标签（含父层级）也要出现在树上，否则右键新建后看不到。
    for name in defs:
        ensure(name)
    for name, row in stats.items():
        meta = defs.get(name)
        if isinstance(meta, dict):
            row["note"] = meta.get("note", "") if isinstance(meta.get("note"), str) else ""
    return stats


def all_tag_names(hosts, commands, settings):
    """所有可挑选的标签：已定义（含未使用）+ 主机/命令实际用到 + 已用标签的父层级。

    这是「创建后编辑对话框里找不到」的根因修复：标签定义与实例统一成一个名字池。
    """
    names = set()
    defs = settings.get("tag_defs", {}) if isinstance(settings, dict) else {}
    if isinstance(defs, dict):
        names.update(k for k in defs if isinstance(k, str) and k.strip())
    for item in list(hosts or []) + list(commands or []):
        if not isinstance(item, dict):
            continue
        for raw in item.get("tags", []) or []:
            tag = norm_tag(raw)
            parts = tag.split("/") if tag else []
            for i in range(1, len(parts) + 1):
                names.add("/".join(parts[:i]))
    return sorted(names)


def tag_note(settings, name):
    defs = settings.get("tag_defs", {})
    meta = defs.get(name) if isinstance(defs, dict) else None
    return meta.get("note", "") if isinstance(meta, dict) and isinstance(meta.get("note"), str) else ""


def set_tag_note(settings, name, note):
    """登记标签定义（描述可为空）；只有显式删除标签才从名字池移除。"""
    defs = settings.setdefault("tag_defs", {})
    if not isinstance(defs, dict):
        defs = settings["tag_defs"] = {}
    name = norm_tag(name)
    if not name:
        return
    defs[name] = {"note": str(note or "").strip()}


def all_sets(settings):
    raw = settings.get("sets", [])
    return [x for x in raw if isinstance(x, dict) and isinstance(x.get("id"), str)] if isinstance(raw, list) else []


def set_children(sets, parent=""):
    return [x for x in sets if (x.get("parent") or "") == parent]


def set_member_ids(sets, sid, seen=None):
    """递归收集集合成员（含子集合）的 (kind, id)；环保护。"""
    seen = set() if seen is None else seen
    if sid in seen:
        return []
    seen.add(sid)
    out = []
    for st in sets:
        if st.get("id") != sid:
            continue
        for m in st.get("members", []):
            if isinstance(m, dict) and isinstance(m.get("id"), str):
                out.append((m.get("kind", "cmd"), m["id"]))
        for child in set_children(sets, sid):
            out.extend(set_member_ids(sets, child.get("id"), seen))
        break
    return out


def smart_match(cmd, expr):
    """智能视图条件：极简声明式表达式，如 env=生产 / tag=日志 / risk=yes /
    starred=yes / readonly=yes / text=关键字。多条件用 & 连接（AND）。"""
    if not isinstance(expr, str) or not expr.strip():
        return False
    body = cmd.get("body", "") or ""
    alias = cmd.get("alias", "") or ""
    note = cmd.get("note", "") or ""
    envs = cmd.get("envs", []) or []
    tags = cmd.get("tags", []) or []
    for clause in expr.split("&"):
        clause = clause.strip()
        if not clause or "=" not in clause:
            return False
        key, value = (x.strip() for x in clause.split("=", 1))
        value = value.strip()
        if key in ("tag", "tags"):
            if not any(tag_prefix_match(t, value) for t in tags):
                return False
        elif key == "env":
            if envs and value not in envs:
                return False
        elif key in ("starred", "readonly", "risk"):
            want = value.lower() in ("yes", "true", "1")
            got = (bool(cmd.get("starred")) if key == "starred"
                   else bool(cmd.get("readonly")) if key == "readonly"
                   else bool(risk_labels(body)))
            if got != want:
                return False
        elif key in ("text", "alias", "body", "note"):
            hay = {"text": " ".join([alias, body, note] + tags),
                   "alias": alias, "body": body, "note": note}[key]
            if value.lower() not in hay.lower():
                return False
        else:
            return False
    return True


def command_fingerprint(commands, settings):
    """命令/设置指纹：用于缓存派生索引与可见列表，避免逐字搜索时重复构建。"""
    return (id(commands), len(commands),
            tuple(c.get("id", "") for c in commands),
            len(settings.get("usage", {})),
            len(settings.get("recent_ids", [])))


def unique_setting_id(items, prefix):
    used = {x.get("id") for x in items if isinstance(x, dict)}
    i = 1
    while "%s%02d" % (prefix, i) in used:
        i += 1
    return "%s%02d" % (prefix, i)


def save_json(path, data):
    """原子写：同目录临时文件 → fsync → os.replace，返回 None 表示成功。"""
    tmp = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        import tempfile
        fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        return None
    except Exception as exc:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        return str(exc)


def ensure_configs():
    CFG_DIR.mkdir(parents=True, exist_ok=True)
    errors = []
    if not HOSTS_PATH.exists():
        err = save_json(HOSTS_PATH, {"version": 1, "hosts": default_hosts()})
        if err:
            errors.append("主机配置创建失败：%s" % err)
    if not COMMANDS_PATH.exists():
        err = save_json(COMMANDS_PATH, {"version": 1, "commands": default_commands()})
        if err:
            errors.append("命令库创建失败：%s" % err)
    if not SETTINGS_PATH.exists():
        err = save_settings(default_settings())
        if err:
            errors.append("界面设置创建失败：%s" % err)
    return errors


def unique_id(commands):
    used = {c["id"] for c in commands}
    i = 1
    while ("s%02d" % i) in used or ("s%d" % i) in used:  # 兼容预置的 s1 这种单数字 id
        i += 1
    return "s%02d" % i
