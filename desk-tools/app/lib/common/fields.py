# -*- coding: utf-8 -*-
"""公共 JSON 逐字段容错小工具。

模块差异（默认值、告警文案、枚举白名单）留在各模块；这里只收敛「读文件、
类型守卫、字符串列表过滤、id 去重」这些三处重复的机械动作。
"""
import json
from pathlib import Path

MISSING = object()          # 区分「文件不存在」与「文件内容是 null」


def read_json_file(path):
    """返回 (value, error)：文件不存在 → (MISSING, None)；读/解析失败 → (None, 文本)。

    用 utf-8-sig 读取：Windows 编辑器保存的带 BOM 文件与无 BOM 文件都能解析，
    避免 BOM 被当成 JSON 首字符导致三个模块的配置全部加载失败。
    """
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig")), None
    except FileNotFoundError:
        return MISSING, None
    except Exception as exc:
        return None, str(exc)


def as_str(value, default=""):
    return value if isinstance(value, str) else default


def as_bool(value, default=False, *, allow_strings=False):
    if isinstance(value, bool):
        return value
    if allow_strings and isinstance(value, str) and value.strip().lower() in ("true", "1", "yes"):
        return True
    return default


def as_int(value, default, *, low=None, high=None):
    """bool 一律拒绝；非法/越界值回退 default。"""
    try:
        if isinstance(value, bool):
            raise ValueError
        number = int(value)
        if (low is not None and number < low) or (high is not None and number > high):
            raise ValueError
        return number
    except (TypeError, ValueError, OverflowError):
        return default


def as_list(value, default=None):
    return value if isinstance(value, list) else ([] if default is None else default)


def as_dict(value, default=None):
    return value if isinstance(value, dict) else ({} if default is None else default)


def str_list(value, where, warnings, *, field="tags"):
    """过滤字符串列表并去重；告警文案与 CommandMap/SSHMap 原实现一致。"""
    if not isinstance(value, list):
        warnings.append("%s.%s 无效→[]" % (where, field))
        return []
    good = [item.strip() for item in value if isinstance(item, str) and item.strip()]
    if len(good) != len(value):
        warnings.append("%s.%s 含无效项→已过滤" % (where, field))
    return list(dict.fromkeys(good))


def dedupe_id(cid, used, prefix, index, where, warnings):
    """缺失时补 prefix+两位序号，重复时加 _2/_3 后缀；文案与原实现一致。"""
    if not isinstance(cid, str) or not cid.strip():
        cid = "%s%02d" % (prefix, index + 1)
        warnings.append("%s.id 缺失→%s" % (where, cid))
    if cid in used:
        n = 2
        while "%s_%d" % (cid, n) in used:
            n += 1
        warnings.append("%s.id 重复→%s_%d" % (where, cid, n))
        cid = "%s_%d" % (cid, n)
    used.add(cid)
    return cid
