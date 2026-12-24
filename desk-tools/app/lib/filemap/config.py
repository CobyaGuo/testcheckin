# -*- coding: utf-8 -*-
"""FileMap（新版）配置：直接沿用 app/cfg/filemap.json。

新版将来会直接改名为老版本、老版本文件被删除，因此配置必须与老版本共用
同一份文件与字段名：读取时兼容旧版 snake_case 并映射为新版 camelCase，
写入时同时落两套键名，老版本可直接读取，无需任何迁移步骤。
读取逐字段容错、集中告警；写入原子替换；日志按大小轮转。
测试与嵌入方可直接覆盖 CFG_DIR / CONFIG_PATH（pathlib.Path）。

数据口径与旧版 lib/filemap 对齐（便于需求逐条验收）：
  tagDefs   {名称: {color, created, note, noteAt}}   "/" 表示层级
  fileTags  {规范路径: [{"t": 名称, "at": 时间戳}]}
  links     [{id, name, url, note, tags:[], group, created}]  虚拟链接，不落真实文件
  favSets   {集合名: [路径, ...]}    "/" 表示嵌套层级
  smarts    [{id, name, scope, query}]  智能文件夹
  itemMeta  {"<kind>:<id>": {desc, color, created, ...}}  侧栏条目扩展元数据
             kind ∈ favSets/smart/link/tag；用于描述、颜色、智能条件组等
  recentFiles [{path, at}]  最近文档，最多 50
  ui        {fontScale, navExpanded, navSelected, treeVisible, ...}
"""
import json
import os
import threading
import time
from pathlib import Path

try:
    from ..common.atomic import atomic_write_json
    from ..common.fields import MISSING, as_bool, as_dict, as_int, as_list, as_str, read_json_file
except ImportError:                       # 顶层 filemap 包（app/lib 直接入 sys.path）
    from common.atomic import atomic_write_json
    from common.fields import MISSING, as_bool, as_dict, as_int, as_list, as_str, read_json_file

_TOOLS_DIR = Path(__file__).resolve().parents[2]
CFG_DIR = _TOOLS_DIR / "cfg"
LOG_DIR = _TOOLS_DIR / "logs"
# 配置路径在下方兼容层统一定义为 filemap.json（与旧版共用同一份）
LOG_PATH = LOG_DIR / "filemap.log"
_LOCK = threading.Lock()

RECENT_MAX = 50
FONT_MIN, FONT_MAX, FONT_DEFAULT = 80, 150, 100    # 字号百分比范围

DEFAULTS = {
    "theme": "dark",                      # dark | light
    "showHidden": False,
    # panes[i].tabs[j]: {path, history, hpos, name, color, lock}
    #   lock: none | child（仅子目录） | fixed（锁定目录，禁止离开）
    "panes": [
        {"tabs": [{"path": "~", "history": [], "hpos": 0, "name": "", "color": "", "lock": "none"}], "activeTab": 0},
        {"tabs": [{"path": "~", "history": [], "hpos": 0, "name": "", "color": "", "lock": "none"}], "activeTab": 0},
    ],
    "activePane": 0,
    "window": {"w": 1360, "h": 860, "maximized": False, "splitRatio": 0.5},
    "navWidth": 220,
    # ---- 数据中心 ----
    "tagDefs": {},                        # 层级标签定义
    "fileTags": {},                       # 路径 -> 标签挂载
    "links": [],                          # 虚拟链接
    "favorites": [                        # 常用目录（~ 占位，load 时重定位）
        {"name": "桌面", "path": "~/Desktop"},
        {"name": "下载", "path": "~/Downloads"},
        {"name": "文档", "path": "~/Documents"},
    ],
    "favSets": {},                        # 收藏集（嵌套用 /）
    "smarts": [],                         # 智能文件夹
    "itemMeta": {},                       # 侧栏条目扩展元数据 {kind:id -> {...}}
    "recentFiles": [],                    # 最近文档
    "ui": {
        "fontScale": FONT_DEFAULT,
        "navExpanded": {},
        "navSelected": "",
        "treeVisible": True,
        "singlePane": False,
        # 本轮新增：目录树/收藏树展开状态、分区收起状态、侧栏搜索条件
        "treeExpanded": {},
        "dirExpanded": {},
        "sectionCollapsed": {},
        "sidebarFilter": "",
        "sidebarView": "fav",                 # 侧栏默认打开收藏树（fav=收藏树 / dir=目录树）
        "consoleShell": "gitbash",            # Console 交互终端 shell：gitbash | cmd | powershell（其他系统用 $SHELL）
        "consoleCloseOnHide": False,          # 收起底部面板时是否自动关闭终端释放内存
    },
    "onboardingSeen": False,
    "syncSystemNew": True,                 # 新建文件菜单同步 Windows 系统右键 ShellNew 注册类型
    "newFileTypes": [
        {"label": "文本文档", "ext": "txt", "template": ""},
        {"label": "Markdown", "ext": "md", "template": ""},
        {"label": "JSON", "ext": "json", "template": "{}"},
        {"label": "YAML", "ext": "yml", "template": ""},
        {"label": "Python", "ext": "py", "template": ""},
        {"label": "HTML", "ext": "html", "template": ""},
        {"label": "CSS", "ext": "css", "template": ""},
        {"label": "JavaScript", "ext": "js", "template": ""},
        {"label": "CSV", "ext": "csv", "template": ""},
        {"label": "XML", "ext": "xml", "template": ""},
    ],
}

_WARNINGS = []


def warn(msg):
    """内部/外部记录一条配置告警（去重），供 UI 启动后集中提示。"""
    if msg and msg not in _WARNINGS:
        _WARNINGS.append(msg)


def get_warnings():
    return list(_WARNINGS)


def clear_warnings():
    _WARNINGS.clear()


def _log():
    from .log import get_logger
    return get_logger()


# ---------------- 路径与去重键 ----------------

def recent_key(path):
    """最近文档去重键：Windows 大小写不敏感，其他平台区分大小写。"""
    raw = str(path or "").strip()
    if not raw:
        return ""
    try:
        return os.path.normcase(os.path.abspath(os.path.expandvars(os.path.expanduser(raw))))
    except Exception:
        return raw


# ---------------- 新旧配置字段兼容 ----------------
# 新版将直接沿用旧版配置文件 app/cfg/filemap.json，并同时读写两套字段名，
# 这样改名替换后无需任何迁移：新旧版本都能直接读取同一份配置。
CONFIG_PATH = CFG_DIR / "filemap.json"

_LEGACY_ALIASES = (
    ("show_hidden", "showHidden"),
    ("active_pane", "activePane"),
    ("tag_defs", "tagDefs"),
    ("file_tags", "fileTags"),
    ("fav_sets", "favSets"),
    ("smart_folders", "smarts"),
    ("recent_files", "recentFiles"),
    ("new_file_types", "newFileTypes"),
    ("sync_system_new", "syncSystemNew"),
    ("onboarding_seen", "onboardingSeen"),
)
def _legacy_favsets(value):
    """旧版 fav_sets: {名:[{name,path}]} → 新版 favSets: {名:[path]}。"""
    if not isinstance(value, dict):
        return {}
    out = {}
    for name, arr in value.items():
        if isinstance(arr, list):
            out[str(name)] = [str(it.get("path", "")) for it in arr
                              if isinstance(it, dict) and it.get("path")]
    return out


def _legacy_favsets_write(sets):
    """新版 favSets → 旧版 fav_sets（值带 name/path，旧版直接认识）。"""
    if not isinstance(sets, dict):
        return {}
    out = {}
    for name, arr in sets.items():
        rows = []
        for p in (arr or []):
            if isinstance(p, dict) and p.get("path"):
                rows.append({"name": p.get("name") or os.path.basename(str(p["path"])),
                             "path": p["path"]})
            elif isinstance(p, str) and p:
                rows.append({"name": os.path.basename(p.replace("\\", "/")) or p, "path": p})
        out[str(name)] = rows
    return out


def _legacy_tagdefs(value):
    """旧版 tag_defs 的 note_at → 新版 noteAt。"""
    if not isinstance(value, dict):
        return {}
    out = {}
    for name, info in value.items():
        if isinstance(info, dict):
            row = dict(info)
            if "note_at" in row and "noteAt" not in row:
                row["noteAt"] = row.pop("note_at")
            out[str(name)] = row
    return out


def _tagdefs_write(defs):
    out = {}
    for name, info in (defs or {}).items():
        if isinstance(info, dict):
            row = dict(info)
            if "noteAt" in row and "note_at" not in row:
                row["note_at"] = row.pop("noteAt")
            out[str(name)] = row
    return out


def _legacy_smarts(value):
    """旧版 smart_folders 没有 id，补齐以便新版识别。"""
    if not isinstance(value, list):
        return []
    out = []
    for i, s in enumerate(value):
        if not isinstance(s, dict):
            continue
        row = dict(s)
        row.setdefault("id", "sm%d" % (i + 1))
        row.setdefault("group", "")
        out.append(row)
    return out


def _legacy_links(value):
    """旧版 links 带 path 字段，新版只需 id/url；兼容两边。"""
    if not isinstance(value, list):
        return []
    out = []
    for i, l in enumerate(value):
        if not isinstance(l, dict) or not l.get("url"):
            continue
        row = dict(l)
        row.setdefault("id", "ln%d" % (i + 1))
        row.setdefault("name", "")
        row.setdefault("tags", [])
        row.setdefault("group", "")
        row.setdefault("note", "")
        out.append(row)
    return out


def _links_write(links):
    """新版 links 写回旧版：保证 path 字段存在（旧版据此校验）。"""
    out = []
    for l in (links or []):
        if not isinstance(l, dict):
            continue
        row = dict(l)
        if not row.get("path"):
            row["path"] = "filemap://link/" + str(row.get("id", ""))
        out.append(row)
    return out


def _merge_legacy(raw):
    """把旧版 snake_case 字段映射成新版字段名（仅当新字段缺失）。"""
    merged = dict(raw)
    # 结构不同的字段要先转换，避免被上面的通用别名直接原样复制
    converted = {
        "tag_defs": ("tagDefs", _legacy_tagdefs),
        "fav_sets": ("favSets", _legacy_favsets),
        "smart_folders": ("smarts", _legacy_smarts),
    }
    for old, (new, fn) in converted.items():
        if old in merged and new not in merged:
            merged[new] = fn(merged[old])
    for old, new in _LEGACY_ALIASES:
        if old in converted:
            continue
        if old in merged and new not in merged:
            merged[new] = merged[old]
    if "links" in merged:
        merged["links"] = _legacy_links(merged["links"])
    return merged


def _with_legacy_keys(cfg):
    """返回同时包含新版与旧版字段名的字典，供 save 落盘，保证旧版可直接读取。"""
    out = dict(cfg)
    for old, new in _LEGACY_ALIASES:
        if new in out:
            out[old] = out[new]
    out["tag_defs"] = _tagdefs_write(out.get("tagDefs", {}))
    out["fav_sets"] = _legacy_favsets_write(out.get("favSets", {}))
    out["smart_folders"] = [dict(s) for s in (out.get("smarts") or []) if isinstance(s, dict)]
    out["links"] = _links_write(out.get("links", []))
    return out


_STANDARD = (
    ("桌面", "Desktop"), ("下载", "Downloads"), ("文档", "Documents"),
    ("图片", "Pictures"), ("音乐", "Music"), ("视频", "Videos"),
)


def resolve_path(path, name=None):
    """展开 ~ / 环境变量；失效时按收藏名回落到当前系统标准目录（换机/OneDrive 重定向）。"""
    raw = str(path or "").strip()
    if not raw:
        return raw
    resolved = os.path.expandvars(os.path.expanduser(raw))
    if os.path.isdir(resolved):
        return resolved
    text = str(name or "")
    for label, folder in _STANDARD:
        if label in text:
            alt = os.path.normpath(os.path.join(os.path.expanduser("~"), folder))
            if os.path.isdir(alt):
                return alt
    return resolved


# ---------------- 逐字段容错 ----------------

def _valid_tags(info):
    return (isinstance(info, dict) and isinstance(info.get("color"), str)
            and str(info.get("color", "")).startswith("#"))


def _bool_map(value):
    """UI 展开状态允许 dict 或 JSON 字符串（前端桥接侧统一传字符串）。"""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            return {}
    if not isinstance(value, dict):
        return {}
    return {str(k): bool(v) for k, v in value.items()}


def load(defaults=None):
    defaults = DEFAULTS if defaults is None else defaults
    cfg = json.loads(json.dumps(defaults, ensure_ascii=False))   # 深拷贝
    raw, err = read_json_file(CONFIG_PATH)
    if err is not None:
        warn("配置读取失败，已按默认启动：%s" % err)
    elif raw is MISSING:
        pass                                    # 首次运行，无配置正常
    elif isinstance(raw, dict):
        # 旧版 snake_case 字段 -> 新版 camelCase；同时保留旧字段不丢
        merged = _merge_legacy(raw)
        for k, v in merged.items():
            cfg[k] = v                           # 保留扩展到字段
    elif raw is not None:
        warn("配置根节点不是对象，已按默认启动")

    # theme / activePane
    if cfg.get("theme") not in ("dark", "light"):
        cfg["theme"] = "dark"
    cfg["showHidden"] = as_bool(cfg.get("showHidden"), False)
    cfg["navWidth"] = as_int(cfg.get("navWidth"), 220, low=120, high=520)
    ap = as_int(cfg.get("activePane"), 0, low=0, high=1)
    cfg["activePane"] = ap

    # window
    win = as_dict(cfg.get("window"))
    ratio = win.get("splitRatio", 0.5)
    try:
        ratio = float(ratio)
    except (TypeError, ValueError):
        ratio = 0.5
    cfg["window"] = {
        "w": as_int(win.get("w"), 1360, low=640, high=7680),
        "h": as_int(win.get("h"), 860, low=480, high=4320),
        "maximized": as_bool(win.get("maximized"), False),
        "splitRatio": max(0.22, min(0.78, ratio)),
    }

    # panes：兼容旧单 tab 格式（{path,history,hpos}）→ 多 tab（{tabs,activeTab}）
    panes = cfg.get("panes")
    if not isinstance(panes, list) or len(panes) < 2:
        warn("面板配置格式错误，已按默认双栏启动")
        panes = json.loads(json.dumps(defaults.get("panes") or DEFAULTS["panes"]))
        cfg["panes"] = panes
    for p in panes:
        if not isinstance(p, dict):
            continue
        if "tabs" not in p:                       # 旧格式：单 tab 直接升级
            old = {"path": p.get("path", "~"), "history": p.get("history", []),
                   "hpos": p.get("hpos", 0), "name": "", "color": "", "lock": "none"}
            p["tabs"] = [old]
        tabs = p.get("tabs")
        if not isinstance(tabs, list) or not tabs:
            tabs = [json.loads(json.dumps(DEFAULTS["panes"][0]["tabs"][0]))]
        good = []
        for t in tabs:
            if not isinstance(t, dict):
                continue
            t.setdefault("path", "~"); t.setdefault("history", [])
            t.setdefault("hpos", 0); t.setdefault("name", "")
            t.setdefault("color", ""); t.setdefault("lock", "none")
            t.setdefault("filter", ""); t.setdefault("filterRec", False)
            t["filter"] = as_str(t.get("filter"), "")
            t["filterRec"] = as_bool(t.get("filterRec"), False)
            if t.get("lock") not in ("none", "child", "fixed"):
                t["lock"] = "none"
            if t["color"] and not (isinstance(t["color"], str)
                                   and t["color"].startswith("#")):
                t["color"] = ""
            good.append(t)
        p["tabs"] = good or [json.loads(json.dumps(DEFAULTS["panes"][0]["tabs"][0]))]
        p["activeTab"] = as_int(p.get("activeTab"), 0, low=0, high=len(p["tabs"]) - 1)

    # ui 子字段：保留旧版扩展键（fsSelected 等），再覆盖新版标准键
    ui = as_dict(cfg.get("ui"))
    cfg["ui"] = dict(ui)
    shell_pref = as_str(ui.get("consoleShell"), "gitbash").strip().lower()
    if shell_pref not in ("gitbash", "cmd", "powershell"):
        shell_pref = "gitbash"
    cfg["ui"].update({
        "fontScale": as_int(ui.get("fontScale"), FONT_DEFAULT, low=FONT_MIN, high=FONT_MAX),
        "navExpanded": {k: bool(v) for k, v in as_dict(ui.get("navExpanded")).items()
                        if isinstance(k, str)},
        "navSelected": as_str(ui.get("navSelected"), ""),
        "treeVisible": as_bool(ui.get("treeVisible"), True),
        "singlePane": as_bool(ui.get("singlePane"), False),
        "treeExpanded": _bool_map(ui.get("treeExpanded")),
        "dirExpanded": _bool_map(ui.get("dirExpanded")),
        "sectionCollapsed": _bool_map(ui.get("sectionCollapsed")),
        "sidebarFilter": as_str(ui.get("sidebarFilter"), ""),
        "sidebarView": "dir" if as_str(ui.get("sidebarView"), "fav") == "dir" else "fav",
        "consoleShell": shell_pref,
        "consoleCloseOnHide": as_bool(ui.get("consoleCloseOnHide"), False),
    })

    # 标签定义：只接受名称合法 + 颜色合法
    tag_defs = cfg.get("tagDefs")
    if tag_defs is not None and not isinstance(tag_defs, dict):
        warn("标签定义格式错误，已忽略"); cfg["tagDefs"] = {}
    elif isinstance(tag_defs, dict):
        good = {}
        for name, info in tag_defs.items():
            nm = str(name or "").strip().strip("/")
            if nm and _valid_tags(info):
                good[nm] = {
                    "color": str(info["color"]).lower(),
                    "created": as_str(info.get("created"), ""),
                    "note": as_str(info.get("note"), ""),
                    "noteAt": as_str(info.get("noteAt"), ""),
                }
        cfg["tagDefs"] = good

    # 文件标签：路径 -> [{t,at}]
    file_tags = cfg.get("fileTags")
    if file_tags is not None and not isinstance(file_tags, dict):
        warn("文件标签格式错误，已忽略"); cfg["fileTags"] = {}
    elif isinstance(file_tags, dict):
        good = {}
        for path, arr in file_tags.items():
            if not isinstance(path, str) or not isinstance(arr, list):
                continue
            marks = [m for m in arr if isinstance(m, dict)
                     and isinstance(m.get("t"), str) and m.get("t").strip()]
            for m in marks:
                try:
                    m["at"] = float(m.get("at", time.time()))
                except (TypeError, ValueError):
                    m["at"] = time.time()
            if marks:
                good[os.path.normcase(os.path.abspath(os.path.expanduser(path)))] = marks
        cfg["fileTags"] = good

    # 虚拟链接：字段完整才保留
    links = cfg.get("links")
    if links is not None and not isinstance(links, list):
        warn("虚拟链接格式错误，已忽略"); cfg["links"] = []
    elif isinstance(links, list):
        good = []
        seen = set()
        for x in links:
            if not isinstance(x, dict) or not x.get("url") or not isinstance(x.get("url"), str):
                continue
            lid = as_str(x.get("id"), "") or ("ln%d" % (len(good) + 1))
            if lid in seen:
                lid = lid + "_%d" % (len(good) + 1)
            seen.add(lid)
            good.append({
                "id": lid, "name": as_str(x.get("name"), ""),
                "url": str(x["url"]), "note": as_str(x.get("note"), ""),
                "tags": [t for t in as_list(x.get("tags")) if isinstance(t, str)],
                "group": as_str(x.get("group"), ""),
                "created": as_str(x.get("created"), ""),
            })
        cfg["links"] = good

    # 收藏常用目录
    favs = cfg.get("favorites")
    if favs is not None and not isinstance(favs, list):
        warn("收藏配置格式错误，已按默认恢复")
        cfg["favorites"] = json.loads(json.dumps(DEFAULTS["favorites"]))
    elif isinstance(favs, list):
        cfg["favorites"] = [f for f in favs if isinstance(f, dict)
                            and isinstance(f.get("name"), str) and f["name"].strip()
                            and isinstance(f.get("path"), str) and f["path"].strip()]

    # 收藏集：{名称: [路径]}
    sets = cfg.get("favSets")
    if sets is not None and not isinstance(sets, dict):
        warn("收藏集格式错误，已忽略"); cfg["favSets"] = {}
    elif isinstance(sets, dict):
        cfg["favSets"] = {str(k): [p for p in as_list(v) if isinstance(p, str)]
                          for k, v in sets.items()}

    # 智能文件夹
    smarts = cfg.get("smarts")
    if smarts is not None and not isinstance(smarts, list):
        warn("智能文件夹格式错误，已忽略"); cfg["smarts"] = []
    elif isinstance(smarts, list):
        cfg["smarts"] = [s for s in smarts if isinstance(s, dict)
                         and isinstance(s.get("name"), str) and s["name"].strip()]

    # 侧栏条目扩展元数据：{"kind:id": {desc,color,created,...}}
    imeta = cfg.get("itemMeta")
    if imeta is not None and not isinstance(imeta, dict):
        warn("条目元数据格式错误，已忽略"); cfg["itemMeta"] = {}
    elif isinstance(imeta, dict):
        cfg["itemMeta"] = {str(k): v for k, v in imeta.items() if isinstance(v, dict)}
    else:
        cfg["itemMeta"] = {}

    # 最近文档：去重 + 截断 + 时限
    recent = cfg.get("recentFiles")
    if recent is not None and not isinstance(recent, list):
        warn("最近文档格式错误，已忽略"); cfg["recentFiles"] = []
    elif isinstance(recent, list):
        good, seen = [], set()
        for item in recent:
            if not isinstance(item, dict) or not isinstance(item.get("path"), str):
                continue
            try:
                at = float(item.get("at"))
            except (TypeError, ValueError):
                continue
            key = recent_key(item["path"])
            if not key or key in seen:
                continue
            seen.add(key)
            good.append({"path": item["path"], "at": at})
        good.sort(key=lambda x: x["at"], reverse=True)
        cfg["recentFiles"] = good[:RECENT_MAX]

    # 新建文件类型
    nft = cfg.get("newFileTypes")
    if not isinstance(nft, list) or not nft:
        cfg["newFileTypes"] = json.loads(json.dumps(DEFAULTS["newFileTypes"]))
    else:
        good = []
        for item in nft:
            if not isinstance(item, dict):
                continue
            label = as_str(item.get("label"), "")
            ext = as_str(item.get("ext"), "").strip().lstrip(".")
            if label and ext and "/" not in ext and "\\" not in ext:
                good.append({"label": label, "ext": ext, "template": as_str(item.get("template"), "")})
        cfg["newFileTypes"] = good or json.loads(json.dumps(DEFAULTS["newFileTypes"]))

    cfg["onboardingSeen"] = as_bool(cfg.get("onboardingSeen"), False)

    # 路径重定位：~ 展开 + 失效按名称回落
    for fav in cfg["favorites"]:
        fav["path"] = resolve_path(fav["path"], fav.get("name"))
    for pane in cfg["panes"][:2]:
        if not isinstance(pane, dict):
            continue
        for tab in pane.get("tabs", []):
            tab["path"] = resolve_path(tab.get("path", "~"))
            hist = [resolve_path(p) for p in as_list(tab.get("history")) if isinstance(p, str)]
            if not hist:
                hist = [tab["path"]]
            tab["history"] = hist
            tab["hpos"] = max(0, min(as_int(tab.get("hpos"), 0, low=0), len(hist) - 1))
            tab["path"] = hist[tab["hpos"]]

    return cfg


def save(cfg):
    """原子写：同时落新版 camelCase 与旧版 snake_case 键，两边版本都能直接用。"""
    payload = _with_legacy_keys(cfg)
    err = atomic_write_json(
        CONFIG_PATH, payload,
        on_error=lambda text: warn("配置保存失败，本次改动未落盘：%s" % text))
    return err is None


def add_recent(cfg, path, when=None, persist=True):
    """记录一次访问：仅真实文件、去重前置、上限 50、立即落盘。返回是否新增。"""
    raw = str(path or "").strip()
    if not raw:
        return False
    resolved = os.path.abspath(os.path.expandvars(os.path.expanduser(raw)))
    if not os.path.isfile(resolved):
        return False
    key = recent_key(resolved)
    if not key:
        return False
    files = cfg.setdefault("recentFiles", [])
    files[:] = [f for f in files if not (isinstance(f, dict) and recent_key(f.get("path")) == key)]
    files.insert(0, {"path": resolved, "at": float(when) if when is not None else time.time()})
    del files[RECENT_MAX:]
    if persist:
        save(cfg)
    return True


def clear_recent(cfg, persist=True):
    cfg["recentFiles"] = []
    if persist:
        save(cfg)


def remove_recent(cfg, path, persist=True):
    """从最近文档移除单条记录（不删除真实文件）。"""
    key = recent_key(path)
    files = cfg.get("recentFiles", [])
    kept = [f for f in files
            if not (isinstance(f, dict) and recent_key(f.get("path", "")) == key)]
    if len(kept) == len(files):
        return False
    cfg["recentFiles"] = kept
    if persist:
        save(cfg)
    return True


def set_font_scale(cfg, value, persist=True):
    scale = as_int(value, FONT_DEFAULT, low=FONT_MIN, high=FONT_MAX)
    cfg.setdefault("ui", {})["fontScale"] = scale
    if persist:
        save(cfg)
    return scale
