# -*- coding: utf-8 -*-
"""CommandMap 本地命令面板：配置读写：逐字段容错 + 原子写。"""
import copy
import json
import os

try:
    from ..common.atomic import atomic_write_json
    from ..common.fields import MISSING, read_json_file, str_list, dedupe_id
except ImportError:
    from common.atomic import atomic_write_json
    from common.fields import MISSING, read_json_file, str_list, dedupe_id
from .common import *  # noqa: F403 - 常量/日志函数集中管理


def _valid_nav_filter(value):
    """导航存档的内部 filter 校验：kind/key/path 非法就整段丢弃。"""
    if not isinstance(value, dict) or value.get("kind") not in NAV_KINDS:
        return False
    key = value.get("key")
    if key is not None and not isinstance(key, str):
        return False
    path = value.get("path", "")
    if path is not None and not isinstance(path, str):
        return False
    return True


def clean_smart_rule(rule, where="smart", warnings=None):
    """校验单条智能条件：字段/操作符不在白名单就整条丢弃（改名后不留悬空条件）。

    返回规范化后的规则或 None；warnings 为可选的告警收集列表。
    """
    warn = warnings.append if warnings is not None else (lambda _msg: None)
    if not isinstance(rule, dict):
        warn("%s 不是对象→忽略" % where)
        return None
    name = rule.get("name")
    if not isinstance(name, str) or not name.strip():
        warn("%s.name 无效→忽略" % where)
        return None
    field, op = rule.get("field"), rule.get("op")
    allowed = SMART_FIELDS.get(field)
    if not allowed:
        warn("%s.field 无效(%s)→忽略" % (where, field))
        return None
    if op not in allowed:
        warn("%s.op 无效(%s/%s)→忽略" % (where, field, op))
        return None
    value = rule.get("value")
    if field == "count":
        try:
            if isinstance(value, bool):
                raise ValueError
            value = int(value)
            if value < 0:
                raise ValueError
        except (TypeError, ValueError):
            warn("%s.count 值无效→忽略" % where)
            return None
    elif not isinstance(value, str):
        warn("%s.value 无效→忽略" % where)
        return None
    note = rule.get("note", "")
    return {"name": name.strip(), "field": field, "op": op, "value": value,
            "note": note if isinstance(note, str) else ""}


def _clean_smart_list(raw, warnings):
    if not isinstance(raw, list):
        return []
    out = []
    for idx, rule in enumerate(raw):
        cleaned = clean_smart_rule(rule, "smarts[%d]" % idx, warnings)
        if cleaned is not None:
            out.append(cleaned)
    return out


def export_bundle(commands, settings, usage):
    """导出为稳定的 JSON 数据（不写文件）：命令 + 可选设置 + 执行统计。"""
    extra = settings if isinstance(settings, dict) else {}
    return {
        "format": "commandmap-config",
        "version": 1,
        "commands": copy.deepcopy(list(commands or [])),
        "skipTimeout": bool(extra.get("skipTimeout")),
        "sets": copy.deepcopy(extra.get("sets", [])),
        "smarts": copy.deepcopy(extra.get("smarts", [])),
        "tag_defs": copy.deepcopy(extra.get("tag_defs", {})),
        "usage": copy.deepcopy(usage if isinstance(usage, dict) else {}),
    }


def _valid_import_command(item):
    if not isinstance(item, dict):
        return False
    # 导入是整包严格校验：id 必须存在且非空，否则 merge 阶段 cmd["id"] 会抛
    # KeyError 到 Qt 槽；唯一性在 validate_import_bundle 里跨命令检查。
    if not isinstance(item.get("id"), str) or not item["id"].strip():
        return False
    if not isinstance(item.get("alias"), str) or not item["alias"].strip():
        return False
    if item.get("type") not in TYPES and item.get("type") != "open":
        return False
    if not isinstance(item.get("body"), str):
        return False
    if not isinstance(item.get("tags"), list) or not all(isinstance(t, str) for t in item["tags"]):
        return False
    timeout = item.get("timeoutSec")
    if isinstance(timeout, bool) or not isinstance(timeout, int) or not 0 <= timeout <= TIMEOUT_MAX:
        return False
    if item.get("parallel") not in PARALLEL_MODES:
        return False
    # env 必须是 {str: str}：字符串/列表等形式进入内存后会在运行命令时
    # 因 .items() 抛 AttributeError，命令永不执行。缺失/None 按空覆盖表容错。
    env = item.get("env", {})
    if env is None:
        env = {}
    if not isinstance(env, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in env.items()):
        return False
    return all(isinstance(item.get(key), str) for key in ("note", "cwd"))


def validate_import_bundle(data):
    """导入前严格校验：返回 (错误信息, 规范化 bundle)；结构错误时 bundle 为 None。

    与 load_config 的逐字段容错不同，导入必须整包通过校验，失败时调用方
    不改动任何现有配置（磁盘与内存都不动）。
    """
    if not isinstance(data, dict):
        return "根节点不是对象", None
    if data.get("format", "commandmap-config") != "commandmap-config":
        return "不是 CommandMap 配置快照（format 不匹配）", None
    commands = data.get("commands")
    if not isinstance(commands, list):
        return "commands 不是合法命令数组", None
    for idx, cmd in enumerate(commands):
        if not _valid_import_command(cmd):
            return "commands[%d] 字段/类型/超时越界或 id/env 非法" % idx, None
    seen_ids = set()
    for cmd in commands:
        if cmd["id"] in seen_ids:
            return "commands.id 重复：%s" % cmd["id"], None
        seen_ids.add(cmd["id"])
    # 规范化后进入内存：旧快照缺 env 时补空覆盖表，保证运行路径的 dict 契约。
    normalized_commands = []
    for cmd in commands:
        item = copy.deepcopy(cmd)
        if not isinstance(item.get("env"), dict):
            item["env"] = {}
        normalized_commands.append(item)
    skip = data.get("skipTimeout", False)
    if not isinstance(skip, bool):
        return "skipTimeout 不是布尔值", None
    sets = data.get("sets", [])
    if not isinstance(sets, list) or not all(
            isinstance(s, dict) and isinstance(s.get("name"), str) and s["name"].strip()
            for s in sets):
        return "sets 不是合法收藏集数组", None
    smarts_raw = data.get("smarts", [])
    if not isinstance(smarts_raw, list):
        return "smarts 不是数组", None
    smarts = []
    for idx, rule in enumerate(smarts_raw):
        cleaned = clean_smart_rule(rule, "smarts[%d]" % idx)
        if cleaned is None:
            return "smarts[%d] 字段/操作符/值非法" % idx, None
        smarts.append(cleaned)
    tag_defs = data.get("tag_defs", {})
    if not isinstance(tag_defs, dict) or not all(
            isinstance(k, str) and isinstance(v, dict) for k, v in tag_defs.items()):
        return "tag_defs 不是合法对象", None
    usage_raw = data.get("usage", {})
    if not isinstance(usage_raw, dict):
        return "usage 不是对象", None
    usage = {}
    for cid, entry in usage_raw.items():
        if not isinstance(cid, str) or not isinstance(entry, dict):
            return "usage 条目非法", None
        count, ts = entry.get("count"), entry.get("last_ts")
        if isinstance(count, bool) or isinstance(ts, bool) or not isinstance(count, int) \
                or not isinstance(ts, (int, float)) or count <= 0 or ts < 0:
            return "usage 条目非法", None
        usage[cid] = {"count": count, "last_ts": float(ts)}
    bundle = {
        "commands": normalized_commands,
        "settings": {"skipTimeout": skip, "sets": copy.deepcopy(sets),
                     "smarts": smarts, "tag_defs": copy.deepcopy(tag_defs)},
        "usage": usage,
    }
    return None, bundle


def merge_import_bundle(current_bundle, incoming_bundle, mode):
    """按 merge/replace 合并校验过的 bundle；返回新的 (commands, settings, usage)。

    merge：保留本地命令/集合/条件/统计，追加对端新增项（按 id/name 去重）；
    replace：整体替换。两种模式都不修改入参对象。当前配置既接受导出的
    扁平快照格式，也接受 validate_import_bundle 的内部格式。
    """
    if mode not in ("merge", "replace"):
        raise ValueError("未知导入模式：%s" % mode)
    if "settings" not in current_bundle:
        current_bundle = {
            "commands": current_bundle.get("commands", []),
            "settings": {"skipTimeout": current_bundle.get("skipTimeout", False),
                         "sets": current_bundle.get("sets", []),
                         "smarts": current_bundle.get("smarts", []),
                         "tag_defs": current_bundle.get("tag_defs", {})},
            "usage": current_bundle.get("usage", {}),
        }
    incoming = copy.deepcopy(incoming_bundle)
    if mode == "replace":
        return incoming["commands"], incoming["settings"], incoming["usage"]
    commands = copy.deepcopy(current_bundle["commands"])
    used = {c.get("id") for c in commands}
    for cmd in incoming["commands"]:
        if cmd["id"] in used:
            continue
        commands.append(cmd)
        used.add(cmd["id"])
    cur_settings = copy.deepcopy(current_bundle["settings"])
    sets = cur_settings.get("sets", [])
    known_sets = {s.get("name") for s in sets if isinstance(s, dict)}
    for node in incoming["settings"].get("sets", []):
        if node["name"] not in known_sets:
            sets.append(node)
            known_sets.add(node["name"])
    smarts = cur_settings.get("smarts", [])
    known_smarts = {r.get("name") for r in smarts if isinstance(r, dict)}
    for rule in incoming["settings"].get("smarts", []):
        if rule["name"] not in known_smarts:
            smarts.append(rule)
            known_smarts.add(rule["name"])
    tag_defs = dict(cur_settings.get("tag_defs", {}))
    tag_defs.update(incoming["settings"].get("tag_defs", {}))
    settings = {"skipTimeout": bool(cur_settings.get("skipTimeout")),
                "sets": sets, "smarts": smarts, "tag_defs": tag_defs}
    usage = copy.deepcopy(current_bundle["usage"])
    for cid, entry in incoming["usage"].items():
        old = usage.get(cid)
        if not isinstance(old, dict):
            usage[cid] = dict(entry)
        else:
            usage[cid] = {"count": max(old.get("count", 0), entry["count"]),
                          "last_ts": max(old.get("last_ts", 0), entry["last_ts"])}
    return commands, settings, usage


def default_commands():
    """内置 3 条示例命令，与 commands.json 内容一致；仅在文件缺失/损坏时回退。"""
    return [
        {"id": "b01", "alias": "磁盘占用", "type": "shell", "body": "df -h /",
         "tags": ["系统"], "note": "查看根分区占用", "cwd": "", "timeoutSec": 30, "parallel": "允许"},
        {"id": "b02", "alias": "VACUUM auto.db", "type": "cmd", "body": "node vacuum.js /auto.db",
         "tags": ["备份"], "note": "回收空闲页，压缩库体积", "cwd": "", "timeoutSec": 60, "parallel": "互斥"},
        {"id": "b03", "alias": "SSH·印度测试机", "type": "shell",
         "body": 'ssh qa@in-test-01 "tail -n 50 /var/log/app.log"',
         "tags": ["远程"], "note": "看测试机日志最后 50 行", "cwd": "", "timeoutSec": 30, "parallel": "允许"},
    ]


def clean_env_map(value):
    """把任意输入刮成 {str: str} 环境变量覆盖表；非法键/值直接丢弃。"""
    if not isinstance(value, dict):
        return {}
    out = {}
    for key, val in value.items():
        if not isinstance(key, str) or not isinstance(val, (str, int, float, bool)):
            continue
        key = key.strip()
        if not key or "=" in key or "\x00" in key or "\n" in key or "\r" in key:
            continue
        out[key] = str(val)
    return out


def parse_env_text(text):
    """UI 的 KEY=VALUE 多行输入 → 覆盖表；# 开头为注释，无等号的行忽略。"""
    if not isinstance(text, str):
        return {}
    raw = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        raw[key.strip()] = value.strip()
    return clean_env_map(raw)


def format_env_text(env):
    """覆盖表 → UI 多行文本，排序后便于阅读与核对。"""
    return "\n".join("%s=%s" % (key, value)
                     for key, value in sorted((env or {}).items()))


def load_config(path):
    """返回 (commands, warnings, settings, usage)。字段缺失/损坏逐字段回退默认值，绝不抛异常给界面。

    settings 为全局设置：skipTimeout=True 时所有命令忽略各自超时，不限时运行。
    usage 为持久化的执行统计 {cmd_id: {count, last_ts}}；旧配置无此字段时按空处理。
    """
    warnings = []
    fallback = default_commands()
    default_settings = {"skipTimeout": False}
    raw, err = read_json_file(path)
    if raw is MISSING:
        return fallback, warnings, dict(default_settings), {}
    if err is not None:
        return fallback, ["JSON 解析失败：%s（已回退默认配置）" % err], dict(default_settings), {}
    if not isinstance(raw, dict):
        return fallback, ["根节点不是对象（已回退默认配置）"], dict(default_settings), {}

    settings = dict(default_settings)
    skip_raw = raw.get("skipTimeout", False)
    if not isinstance(skip_raw, bool):
        warnings.append("skipTimeout 非 bool→false")
        skip_raw = False
    settings["skipTimeout"] = skip_raw

    # 三栏导航的可选数据：收藏集树 / 智能文件夹条件 / 界面导航状态。
    # 旧配置没有这些字段时保持 settings 只有 skipTimeout，避免改变既有断言与语义。
    for key in ("sets", "smarts", "nav", "ui", "tag_defs"):
        val = raw.get(key)
        if key == "smarts":
            # 智能条件字段/操作符必须在白名单内，否则改名/改字段后筛选会悬空。
            if isinstance(val, list):
                settings[key] = _clean_smart_list(val, warnings)
            elif key in raw:
                warnings.append("%s 无效→忽略" % key)
        elif isinstance(val, (list, dict)):
            settings[key] = val
        elif key in raw:
            warnings.append("%s 无效→忽略" % key)

    # nav.filter 是窗口构造时直接解包的内部状态：key 非字符串会让启动抛
    # TypeError，必须在配置边界就挡住，绝不让非法值流进界面层。
    nav = settings.get("nav")
    if isinstance(nav, dict) and "filter" in nav and not _valid_nav_filter(nav["filter"]):
        warnings.append("nav.filter 无效→丢弃")
        cleaned = dict(nav)
        cleaned.pop("filter", None)
        settings["nav"] = cleaned

    version = raw.get("version", 1)
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        warnings.append("version 无效→1")

    src = raw.get("commands")
    if src is None:
        warnings.append("commands 缺失→预置 3 条示例")
        src = fallback
    elif not isinstance(src, list):
        warnings.append("commands 不是数组→预置 3 条示例")
        src = fallback

    out, used = [], set()
    for i, item in enumerate(src):
        where = "commands[%d]" % i
        if not isinstance(item, dict):
            warnings.append("%s 不是对象→默认命令" % where)
            item = {}
        cmd = {}

        cmd["id"] = dedupe_id(item.get("id"), used, "b", i, where, warnings)

        alias = item.get("alias")
        if not isinstance(alias, str) or not alias.strip():
            warnings.append("%s.alias 缺失→未命名命令" % where)
            alias = "未命名命令"
        cmd["alias"] = alias.strip()

        typ = item.get("type")
        # open 是链接入口的内部类型（不出现在三选一编辑 UI 里），按合法值保留。
        if typ != "open" and typ not in TYPES:
            warnings.append("%s.type 无效→shell" % where)
            typ = "shell"
        cmd["type"] = typ

        body = item.get("body")
        if not isinstance(body, str):
            warnings.append("%s.body 无效→空" % where)
            body = ""
        cmd["body"] = body

        cmd["tags"] = str_list(item.get("tags"), where, warnings)

        note = item.get("note")
        if not isinstance(note, str):
            warnings.append("%s.note 无效→空" % where)
            note = ""
        cmd["note"] = note

        cwd = item.get("cwd")
        if not isinstance(cwd, str):
            warnings.append("%s.cwd 无效→空" % where)
            cwd = ""
        cmd["cwd"] = cwd

        # 命令级环境变量覆盖：旧配置没有该字段时按空字典处理，兼容 UI 的
        # KEY=VALUE 多行字符串（调试时手改配置更方便）。
        env_raw = item.get("env")
        if isinstance(env_raw, str):
            cmd["env"] = parse_env_text(env_raw)
        else:
            env = clean_env_map(env_raw)
            if env_raw not in (None, {}, "") and not env:
                warnings.append("%s.env 无效或全非法→{}" % where)
            cmd["env"] = env

        # 0 或留空 = 不限时（ssh tail -f、长备份这类命令只能手动中断）；
        # 只有 >0 才在运行时启动超时定时器。缺失/非法值仍回退 30 并提示。
        if "timeoutSec" not in item:
            warnings.append("%s.timeoutSec 缺失→30（0/留空为不限时）" % where)
            timeout = 30
        else:
            timeout_raw = item["timeoutSec"]
            if timeout_raw is None or (isinstance(timeout_raw, str) and not timeout_raw.strip()):
                timeout = 0
            else:
                try:
                    if isinstance(timeout_raw, bool):
                        raise ValueError
                    timeout = int(timeout_raw)
                    if timeout < 0:
                        raise ValueError
                except (TypeError, ValueError):
                    warnings.append("%s.timeoutSec 无效→30（0/留空为不限时）" % where)
                    timeout = 30
            if timeout > TIMEOUT_MAX:
                warnings.append("%s.timeoutSec 越界(%s)→夹取到 %s" %
                                (where, timeout, TIMEOUT_MAX))
                timeout = TIMEOUT_MAX
        cmd["timeoutSec"] = timeout

        parallel = item.get("parallel")
        if parallel not in PARALLEL_MODES:
            warnings.append("%s.parallel 无效→允许" % where)
            parallel = "允许"
        cmd["parallel"] = parallel

        out.append(cmd)

    # usage 向后兼容：旧配置没有该字段时按空字典处理；单条损坏只跳过该条。
    usage = {}
    usage_raw = raw.get("usage", {})
    if isinstance(usage_raw, dict):
        for cid, entry in usage_raw.items():
            if not isinstance(cid, str) or not isinstance(entry, dict):
                continue
            try:
                count_raw, ts_raw = entry.get("count", 0), entry.get("last_ts", 0)
                if isinstance(count_raw, bool) or isinstance(ts_raw, bool):
                    raise ValueError
                count, last_ts = int(count_raw), float(ts_raw)
            except (TypeError, ValueError):
                continue
            if count <= 0 or last_ts < 0:
                continue
            usage[cid] = {"count": count, "last_ts": last_ts}
    elif "usage" in raw:
        warnings.append("usage 无效→{}")
    return out, warnings, settings, usage


def save_config(path, commands, settings=None, usage=None):
    """原子写：同目录临时文件 → fsync → os.replace，返回 None 表示成功。"""
    extra = settings if isinstance(settings, dict) else {}
    skip = bool(extra.get("skipTimeout"))
    data = {"version": 1, "skipTimeout": skip, "commands": commands,
            "usage": usage if isinstance(usage, dict) else {},
            "sets": extra.get("sets", []), "smarts": extra.get("smarts", []),
            "nav": extra.get("nav", {}),
            "ui": extra.get("ui", {}),
            "tag_defs": extra.get("tag_defs", {})}
    return atomic_write_json(path, data)


def migrate_config():
    """首次运行把根目录的 commands.json 一次性搬进 cfg/；返回给状态栏的提示（或空串）。

    只在「旧文件存在且新文件不存在」时搬移，绝不覆盖用户已经编辑过的新配置；
    两者并存时保留旧文件不动，避免误删。新位置缺失时也顺手建好预置示例文件。
    """
    note = ""
    try:
        CFG_DIR.mkdir(parents=True, exist_ok=True)
        if LEGACY_CONFIG_PATH.exists() and not CONFIG_PATH.exists():
            os.replace(LEGACY_CONFIG_PATH, CONFIG_PATH)   # move：同盘符原子搬移
            note = "配置已迁移到 cfg/"
        if not CONFIG_PATH.exists():
            err = save_config(CONFIG_PATH, default_commands())
            if err:
                return "预置配置创建失败：%s" % err
    except Exception as exc:
        return "配置迁移失败：%s" % exc
    return note


def unique_id(commands):
    used = {c["id"] for c in commands}
    i = 1
    while "b%02d" % i in used:
        i += 1
    return "b%02d" % i


def fmt_elapsed(seconds):
    if seconds < 60:
        return "%.1fs" % seconds
    return "%02d:%02d" % (int(seconds) // 60, int(seconds) % 60)


# ---------------------------------------------------------------------------
# 执行日志：单文件追加，UTF-8；行级不 flush，收尾统一 flush。
# 崩溃时最多丢最后几行、无收尾块的残缺记录如实留痕，不做事后修补。
