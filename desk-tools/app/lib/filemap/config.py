# -*- coding: utf-8 -*-
"""filemap 配置：纯本地 JSON，统一存于 desk-tools/app/cfg/filemap.json。

与便携工具集内其他程序一致：配置与源码同目录，换机器时整个 desk-tools
目录一起拷贝即可带走标签与链接资产，不引入 %APPDATA% 分流。
测试与嵌入方可直接覆盖 CFG_DIR / CONFIG_PATH（pathlib.Path）。
读写异常不再静默吞掉，而是通过 get_warnings() 暴露给 UI 提示。
"""
import json
import os
from pathlib import Path

_TOOLS_DIR = Path(__file__).resolve().parents[2]   # desk-tools/
CFG_DIR = _TOOLS_DIR / "cfg"
CONFIG_PATH = CFG_DIR / "filemap.json"
LEGACY_CONFIG_PATH = CFG_DIR / "commander.json"   # 品牌改名前的用户配置，首次运行自动接管

DEFAULTS = {
    "favorites": [
        {"name": "桌面", "path": os.path.expanduser("~/Desktop")},
        {"name": "下载", "path": os.path.expanduser("~/Downloads")},
        {"name": "文档", "path": os.path.expanduser("~/Documents")},
    ],
    "panes": [
        {"tabs": [{"path": os.path.expanduser("~")}]},
        {"tabs": [{"path": os.path.expanduser("~")}]},
    ],
    "active_pane": 0,
    "show_hidden": False,
    "single_pane": False,
    "window": {"w": 1280, "h": 800, "maximized": False},
    # 链接文件：标准 .url 不携带自定义描述，描述单独存这张表
    # 虚拟链接：只写本配置，不落真实 .url 文件；links_dir 仅用于生成稳定虚拟路径
    "links_dir": str(CFG_DIR / "links"),
    "links": [],
    "link_notes": {},   # 兼容历史真实 .url 描述
    # 首次启动引导：三句话讲清标签/搜索/链接这三个核心价值点
    "onboarding_seen": False,
    "fav_tree": True,          # 标签分区是核心价值，侧栏默认展开而非藏起来
}


_WARNINGS = []


def _warn(msg):
    if msg not in _WARNINGS:
        _WARNINGS.append(msg)


def get_warnings():
    """返回本会话累积的配置告警（去重），供 UI 集中提示。"""
    return list(_WARNINGS)


def clear_warnings():
    _WARNINGS.clear()


def _valid_favorite(fav):
    return (isinstance(fav, dict)
            and isinstance(fav.get("name"), str) and fav["name"].strip()
            and isinstance(fav.get("path"), str) and fav["path"].strip())


def load():
    cfg = {}
    # 品牌改名前的用户配置：新文件不存在而旧文件在时自动接管，标签/收藏/链接资产不丢
    try:
        if (Path(CONFIG_PATH) == CFG_DIR / "filemap.json"
                and not Path(CONFIG_PATH).exists()
                and Path(LEGACY_CONFIG_PATH).is_file()):
            cfg = json.loads(Path(LEGACY_CONFIG_PATH).read_text(encoding="utf-8"))
            if isinstance(cfg, dict):
                save(cfg)
                _warn("已自动接管改名前的配置 commander.json，后续使用 filemap.json")
    except Exception as e:
        _warn("旧配置接管失败：%s" % e)
        cfg = {}
    try:
        cfg = json.loads(Path(CONFIG_PATH).read_text(encoding="utf-8"))
        if not isinstance(cfg, dict):
            raise ValueError("根节点不是对象")
    except FileNotFoundError:
        pass                      # 首次运行，无配置属正常
    except Exception as e:
        _warn("配置读取失败，已按默认设置启动：%s" % e)
        cfg = {}
    merged = json.loads(json.dumps(DEFAULTS, ensure_ascii=False))
    for k, v in cfg.items():
        merged[k] = v             # 保留 theme/split_sizes/file_tags 等扩展字段

    # 逐字段容错：缺 name/path 的收藏会令树/菜单构建抛 KeyError 而启动崩溃
    favs = merged.get("favorites")
    if isinstance(favs, list):
        good = []
        for i, fav in enumerate(favs):
            if _valid_favorite(fav):
                good.append(fav)
            else:
                _warn("已忽略第 %d 条无效收藏（缺少名称或路径）" % (i + 1))
        if len(good) != len(favs):
            merged["favorites"] = good
    elif favs is not None:
        _warn("收藏配置格式错误，已按默认常用目录启动")
        merged["favorites"] = json.loads(json.dumps(DEFAULTS["favorites"]))

    # 收藏集格式损坏会让切换下拉/右键菜单构建时崩溃，逐项容错
    sets = merged.get("fav_sets")
    if sets is not None and not isinstance(sets, dict):
        _warn("收藏集配置格式错误，已忽略")
        merged["fav_sets"] = {}
    elif isinstance(sets, dict):
        merged["fav_sets"] = {k: v for k, v in sets.items() if isinstance(v, list)}

    # 链接描述表损坏时忽略，避免 tooltip 组装抛异常
    notes = merged.get("link_notes")
    if notes is not None and not isinstance(notes, dict):
        _warn("链接描述配置格式错误，已忽略")
        merged["link_notes"] = {}
    elif isinstance(notes, dict):
        merged["link_notes"] = {k: v for k, v in notes.items()
                                if isinstance(k, str) and isinstance(v, str)}
    # 虚拟链接表：只接受字段完整的条目，损坏时忽略，避免 UI 组装抛异常
    links = merged.get("links")
    if links is not None and not isinstance(links, list):
        _warn("虚拟链接配置格式错误，已忽略")
        merged["links"] = []
    elif isinstance(links, list):
        merged["links"] = [x for x in links
                           if isinstance(x, dict) and x.get("path") and x.get("url")]
    if not isinstance(merged.get("links_dir"), str):
        # DEFAULTS 可能被测试/嵌入方替换成最小字典，不能假设键一定存在
        merged["links_dir"] = DEFAULTS.get("links_dir") or os.path.join(
            os.path.expanduser("~"), "Links")

    # panes 结构损坏同样会导致主窗口构建失败
    panes = merged.get("panes")
    if (not isinstance(panes, list) or len(panes) != 2
            or any(not isinstance(p, dict) or not isinstance(p.get("tabs"), list)
                   for p in panes)):
        _warn("面板配置格式错误，已按默认布局启动")
        merged["panes"] = json.loads(json.dumps(DEFAULTS["panes"]))

    # 旧颜色标签 → 命名层级标签：启动时一次性迁移并落盘
    from . import tags
    if tags.migrate(merged):
        save(merged)
    return merged


def save(cfg):
    """原子写入；失败时记录告警并返回 False（不再静默丢弃用户改动）。"""
    try:
        path = Path(CONFIG_PATH)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
        return True
    except Exception as e:
        _warn("配置保存失败，本次改动未落盘：%s" % e)
        return False
