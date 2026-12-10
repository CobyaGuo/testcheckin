# -*- coding: utf-8 -*-
"""filemap 配置：纯本地 JSON，统一存于 desk-tools/app/cfg/filemap.json。

与便携工具集内其他程序一致：配置与源码同目录，换机器时整个 desk-tools
目录一起拷贝即可带走标签与链接资产，不引入 %APPDATA% 分流。
测试与嵌入方可直接覆盖 CFG_DIR / CONFIG_PATH（pathlib.Path）。
读写异常不再静默吞掉，而是通过 get_warnings() 暴露给 UI 提示。
"""
import json
import os
import time
from pathlib import Path

try:
    from ..common.atomic import atomic_write_json
    from ..common.fields import MISSING, as_dict, as_list, as_str, read_json_file
except ImportError:                       # 顶层 filemap 包（app/lib 直接入 sys.path）
    from common.atomic import atomic_write_json
    from common.fields import MISSING, as_dict, as_list, as_str, read_json_file

_TOOLS_DIR = Path(__file__).resolve().parents[2]   # desk-tools/
CFG_DIR = _TOOLS_DIR / "cfg"
CONFIG_PATH = CFG_DIR / "filemap.json"
LEGACY_CONFIG_PATH = CFG_DIR / "commander.json"   # 品牌改名前的用户配置，首次运行自动接管

# 默认值只存 ~ 占位符：模块导入期就 expanduser 会把当前电脑的用户名固化进
# 配置，换电脑/换账户后这些绝对路径全部失效。真正的解析放在 load() 里按
# 当前运行环境完成，必要时按名称回退到系统标准目录。
DEFAULTS = {
    "favorites": [
        {"name": "桌面", "path": "~/Desktop"},
        {"name": "下载", "path": "~/Downloads"},
        {"name": "文档", "path": "~/Documents"},
    ],
    "panes": [
        {"tabs": [{"path": "~"}]},
        {"tabs": [{"path": "~"}]},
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
    # 「最近文档」：最近打开/查看的文件，每条 {path, at}，最多 RECENT_MAX 条
    "recent_files": [],
    "fav_tree": True,          # 标签分区是核心价值，侧栏默认展开而非藏起来
    # 左侧树状态：收藏树按稳定 key 记录选中/展开，目录树按绝对路径记录选中
    "ui": {"navSelected": "", "navExpanded": {}, "fsSelected": ""},
    # 右键「新建」子菜单的文件类型：label 显示名、ext 扩展名（不含点）、
    # template 初始内容。用户可在 filemap.json 里增删条目或调整顺序。
    "new_file_types": [
        {"label": "文本文档", "ext": "txt", "template": ""},
        {"label": "Markdown 文档", "ext": "md", "template": ""},
        {"label": "JSON 文件", "ext": "json", "template": ""},
        {"label": "YAML 文件", "ext": "yml", "template": ""},
        {"label": "Python 脚本", "ext": "py", "template": ""},
        {"label": "HTML 文件", "ext": "html", "template": ""},
        {"label": "CSS 样式表", "ext": "css", "template": ""},
        {"label": "JavaScript 文件", "ext": "js", "template": ""},
        {"label": "CSV 表格", "ext": "csv", "template": ""},
        {"label": "XML 文件", "ext": "xml", "template": ""},
    ],
    # 是否同步 Windows 系统右键「新建」注册的类型：NullFile 建空文件、
    # FileName 从系统模板复制、Data 写注册表内数据；Command/Handler 不接管。
    # 本机装了 Office/WPS 并注册 ShellNew 后会自动多出对应类型；关掉则只显示上面自定义类型。
    "sync_system_new": True,
}


RECENT_MAX = 50       # 「最近文档」保留条数上限


def recent_key(path):
    """最近文档去重键：Windows 大小写不敏感，Unix 保持大小写敏感。"""
    raw = str(path or "").strip()
    if not raw:
        return ""
    try:
        p = os.path.abspath(os.path.expandvars(os.path.expanduser(raw)))
        return os.path.normcase(p)
    except Exception:
        return raw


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


_STANDARD_FOLDERS = (
    ("桌面", "DesktopLocation"), ("下载", "DownloadLocation"),
    ("文档", "DocumentsLocation"), ("图片", "PicturesLocation"),
    ("音乐", "MusicLocation"), ("视频", "VideosLocation"),
)


def _standard_folder(name):
    """按中文收藏名取当前系统的真实位置（覆盖 OneDrive/重定向目录）。"""
    text = str(name or "")
    if not text:
        return ""
    try:
        from PySide6.QtCore import QStandardPaths
        for label, attr in _STANDARD_FOLDERS:
            if label in text:
                loc = QStandardPaths.writableLocation(getattr(QStandardPaths, attr))
                if loc:
                    return os.path.normpath(loc)
    except Exception:
        pass
    for label, folder in (("桌面", "Desktop"), ("下载", "Downloads"),
                          ("文档", "Documents"), ("图片", "Pictures"),
                          ("音乐", "Music"), ("视频", "Videos")):
        if label in text:
            return os.path.normpath(os.path.join(os.path.expanduser("~"), folder))
    return ""


def _resolve_favorite_path(path, name=None):
    """解析收藏路径：先展开 ~ / 环境变量，失效时按名称重定位到当前电脑。"""
    raw = str(path or "").strip()
    if not raw:
        return raw
    resolved = os.path.expandvars(os.path.expanduser(raw))
    if os.path.isdir(resolved):
        return resolved
    alt = _standard_folder(name)
    if alt and os.path.isdir(alt):
        return alt
    return resolved


def _resolve_pane_path(path):
    """解析标签页路径；旧机器的 C:\\Users\\<别人> 映射到当前用户同名子目录。"""
    raw = str(path or "").strip()
    if not raw:
        return raw
    resolved = os.path.expandvars(os.path.expanduser(raw))
    if os.path.isdir(resolved):
        return resolved
    home = os.path.normpath(os.path.expanduser("~"))
    parent = os.path.dirname(home)
    try:
        rel = os.path.relpath(resolved, parent)
    except ValueError:                       # 跨盘符，无法相对
        return resolved
    if rel == ".." or rel.startswith(".." + os.sep):
        return resolved
    parts = rel.split(os.sep)
    if parts and os.path.normcase(parts[0]) != os.path.normcase(os.path.basename(home)):
        candidate = os.path.normpath(os.path.join(home, *parts[1:]))
        if os.path.isdir(candidate):
            return candidate
    return resolved


def load(defaults=None):
    """加载配置。defaults=None 哨兵：在调用时读取当前 DEFAULTS，
    避免把可变字典写进默认参数而在模块导入时就被求值/共享。"""
    defaults = DEFAULTS if defaults is None else defaults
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
    raw, err = read_json_file(CONFIG_PATH)
    if raw is MISSING:
        pass                      # 首次运行，无配置属正常
    elif err is not None:
        _warn("配置读取失败，已按默认设置启动：%s" % err)
        cfg = {}
    elif not isinstance(raw, dict):
        _warn("配置读取失败，已按默认设置启动：根节点不是对象")
        cfg = {}
    else:
        cfg = raw
    merged = json.loads(json.dumps(defaults, ensure_ascii=False))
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
        merged["favorites"] = good
    elif favs is not None:
        _warn("收藏配置格式错误，已按默认常用目录启动")
        merged["favorites"] = json.loads(json.dumps(
            defaults.get("favorites") or DEFAULTS.get("favorites", [])))

    # 收藏集格式损坏会让切换下拉/右键菜单构建时崩溃，逐项容错
    sets = merged.get("fav_sets")
    if sets is not None and not isinstance(sets, dict):
        _warn("收藏集配置格式错误，已忽略")
        merged["fav_sets"] = {}
    elif isinstance(sets, dict):
        merged["fav_sets"] = {k: v for k, v in as_dict(sets).items() if isinstance(v, list)}

    # 链接描述表损坏时忽略，避免 tooltip 组装抛异常
    notes = merged.get("link_notes")
    if notes is not None and not isinstance(notes, dict):
        _warn("链接描述配置格式错误，已忽略")
        merged["link_notes"] = {}
    elif isinstance(notes, dict):
        merged["link_notes"] = {k: v for k, v in as_dict(notes).items()
                                if isinstance(k, str) and isinstance(v, str)}
    # 虚拟链接表：只接受字段完整的条目，损坏时忽略，避免 UI 组装抛异常
    links = merged.get("links")
    if links is not None and not isinstance(links, list):
        _warn("虚拟链接配置格式错误，已忽略")
        merged["links"] = []
    elif isinstance(links, list):
        merged["links"] = [x for x in as_list(links)
                           if isinstance(x, dict) and x.get("path") and x.get("url")]
    # 最近文档：只接受路径+时间完整的记录，去重并截断到 50 条；
    # 坏数据若留到 UI 会在构造虚拟视图时抛异常。
    recent = merged.get("recent_files")
    if recent is not None and not isinstance(recent, list):
        _warn("最近文档配置格式错误，已忽略")
        merged["recent_files"] = []
    elif isinstance(recent, list):
        good, seen = [], set()
        for item in recent:
            if not isinstance(item, dict):
                continue
            path = item.get("path")
            if not isinstance(path, str) or not path.strip():
                continue
            try:
                at = float(item.get("at"))
            except (TypeError, ValueError):
                continue
            key = recent_key(path)
            if not key or key in seen:
                continue
            seen.add(key)
            good.append({"path": path, "at": at})
        merged["recent_files"] = good[:RECENT_MAX]

    if as_str(merged.get("links_dir"), None) is None:
        # DEFAULTS 可能被测试/嵌入方替换成最小字典，不能假设键一定存在
        merged["links_dir"] = defaults.get("links_dir") or os.path.join(
            os.path.expanduser("~"), "Links")

    # 右键「新建」文件类型：缺字段/格式坏的通通剔除，别让菜单构建时抛异常。
    nft = merged.get("new_file_types")
    default_nft = defaults.get("new_file_types") or DEFAULTS.get("new_file_types", [])
    if nft is None:
        merged["new_file_types"] = json.loads(json.dumps(default_nft))
    elif not isinstance(nft, list):
        _warn("新建文件类型配置格式错误，已按默认列表启动")
        merged["new_file_types"] = json.loads(json.dumps(default_nft))
    else:
        good = []
        for i, item in enumerate(nft):
            if not isinstance(item, dict):
                _warn("已忽略第 %d 条新建文件类型（格式错误）" % (i + 1))
                continue
            label = as_str(item.get("label"), "")
            ext = as_str(item.get("ext"), "").strip().lstrip(".")
            tpl = as_str(item.get("template"), "")
            if not label or "/" in ext or "\\" in ext or ".." in ext:
                _warn("已忽略第 %d 条新建文件类型（缺少名称或扩展名非法）" % (i + 1))
                continue
            good.append({"label": label, "ext": ext, "template": tpl})
        merged["new_file_types"] = good

    # panes 结构损坏同样会导致主窗口构建失败
    panes = merged.get("panes")
    if (not isinstance(panes, list) or len(panes) != 2
            or any(not isinstance(p, dict) or not isinstance(p.get("tabs"), list)
                   for p in panes)):
        _warn("面板配置格式错误，已按默认布局启动")
        merged["panes"] = json.loads(json.dumps(
            defaults.get("panes") or DEFAULTS.get("panes", [])))

    # active_pane 越界会让 MainWindow.active_pane() 直接 IndexError 启动失败。
    # 统一在 load 阶段归一到 [0, 1]（双栏布局），main 侧再做一次防御。
    active = merged.get("active_pane", 0)
    try:
        idx = int(active)
    except (TypeError, ValueError):
        idx = 0
    if idx != active or idx not in (0, 1):
        _warn("活动面板配置无效（%r），已归一到 %d" % (active, max(0, min(1, idx))))
    merged["active_pane"] = max(0, min(1, idx))

    # 路径统一在此解析一次（覆盖用户配置与兜底默认值）：~ 占位符展开，
    # 旧电脑的绝对路径按收藏名/用户目录重定位到当前电脑，避免换机后点不动。
    for fav in merged.get("favorites", []):
        if isinstance(fav, dict) and isinstance(fav.get("path"), str):
            fav["path"] = _resolve_favorite_path(fav["path"], fav.get("name"))
    for pane in merged.get("panes", []):
        if not isinstance(pane, dict):
            continue
        for tab in pane.get("tabs", []):
            if isinstance(tab, dict) and isinstance(tab.get("path"), str):
                tab["path"] = _resolve_pane_path(tab["path"])

    # 旧颜色标签 → 命名层级标签：启动时一次性迁移并落盘
    from . import tags
    if tags.migrate(merged):
        save(merged)
    return merged


def save(cfg):
    """原子写入：同目录临时文件 → flush → fsync → os.replace。

    filemap.json 存的是标签/链接/面板等用户资产，掉电时不能以「已替换但内容
    未落盘」的状态损坏；与 commandmap / sshmap 的原子写保持同一强度。
    失败时记录告警并返回 False（不再静默丢弃用户改动）。
    """
    err = atomic_write_json(
        Path(CONFIG_PATH), cfg,
        on_error=lambda text: _warn("配置保存失败，本次改动未落盘：%s" % text))
    return err is None


def clear_recent(cfg, persist=True):
    """清空最近文档记录（不动任何文件）。"""
    if isinstance(cfg, dict):
        cfg["recent_files"] = []
    if persist:
        save(cfg)


def add_recent(cfg, path, when=None, persist=True):
    """记录一次文件访问：去重前置、最多 50 条、立即落盘。

    只收真实文件（目录/虚拟链接不进「最近文档」）；路径不存在时静默跳过，
    避免删除后的文件反复污染列表。返回是否真的记了一条。
    """
    raw = str(path or "").strip()
    if not raw:
        return False
    resolved = os.path.abspath(os.path.expandvars(os.path.expanduser(raw)))
    if not os.path.isfile(resolved):
        return False
    key = recent_key(resolved)
    if not key:
        return False
    try:
        at = float(when) if when is not None else time.time()
    except (TypeError, ValueError):
        at = time.time()
    items = cfg.get("recent_files") if isinstance(cfg, dict) else None
    items = items if isinstance(items, list) else []
    out = []
    for item in items:
        if not isinstance(item, dict):
            continue
        old = str(item.get("path") or "")
        if old and recent_key(old) == key:
            continue                       # 同名路径只留最新一次
        out.append(item)
    out.insert(0, {"path": resolved, "at": at})
    if isinstance(cfg, dict):
        cfg["recent_files"] = out[:RECENT_MAX]
    if persist:
        save(cfg)
    return True
