# -*- coding: utf-8 -*-
"""CommandMap 本地命令面板：配置读写：逐字段容错 + 原子写。"""
import json
import os
import tempfile
from .common import *  # noqa: F403 - 常量/日志函数集中管理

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


def load_config(path):
    """返回 (commands, warnings, settings, usage)。字段缺失/损坏逐字段回退默认值，绝不抛异常给界面。

    settings 为全局设置：skipTimeout=True 时所有命令忽略各自超时，不限时运行。
    usage 为持久化的执行统计 {cmd_id: {count, last_ts}}；旧配置无此字段时按空处理。
    """
    warnings = []
    fallback = default_commands()
    default_settings = {"skipTimeout": False}
    if not path.exists():
        return fallback, warnings, dict(default_settings), {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return fallback, ["JSON 解析失败：%s（已回退默认配置）" % exc], dict(default_settings), {}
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
        if isinstance(val, (list, dict)):
            settings[key] = val
        elif key in raw:
            warnings.append("%s 无效→忽略" % key)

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

        cid = item.get("id")
        if not isinstance(cid, str) or not cid.strip():
            cid = "b%02d" % (i + 1)
            warnings.append("%s.id 缺失→%s" % (where, cid))
        if cid in used:
            n = 2
            while "%s_%d" % (cid, n) in used:
                n += 1
            warnings.append("%s.id 重复→%s_%d" % (where, cid, n))
            cid = "%s_%d" % (cid, n)
        used.add(cid)
        cmd["id"] = cid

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

        tags = item.get("tags")
        if not isinstance(tags, list):
            warnings.append("%s.tags 无效→[]" % where)
            tags = []
        else:
            good = [t.strip() for t in tags if isinstance(t, str) and t.strip()]
            if len(good) != len(tags):
                warnings.append("%s.tags 含无效项→已过滤" % where)
            tags = good
        cmd["tags"] = list(dict.fromkeys(tags))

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
    tmp = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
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
