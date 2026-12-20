# -*- coding: utf-8 -*-
"""WebView2 Runtime 检测与原生提示（Windows，纯标准库）。

设计约束（用户确立）：
1. Windows 端强制 WebView2，不回退 MSHTML：避免静默掉到 IE 内核白屏，
   宁可不启动也不给坏体验。
2. 启动前检测 Runtime；有则运行，无则原生提示引导 IT/用户处理。
3. 绝不主动安装：公司机器禁装是常态，弹提示、给指引、让人来处理，
   边界干净——本模块不含任何下载/安装/注册表写入行为。

检测逻辑（注册表 + 目录双保险）：
- 注册表 pv 是真实版本号（非空且非 0.0.0.0）→ 通过；
- 注册表查不到 → 扫 EdgeWebView Application 目录下是否有合法版本目录
  且 msedgewebview2.exe 存在 → 通过；
- 两者都不过 → 判定为未安装。
"""
import os
import re

# WebView2 Runtime (Evergreen) 的 EdgeUpdate Client GUID
_RUNTIME_GUID = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
# 合法版本目录：四段纯数字，如 160.0.4443.21
_VERSION_DIR_RE = re.compile(r"^\d+\.\d+\.\d+\.\d+$")
_ZERO_VERSION = "0.0.0.0"

# 提示文案：说清缺什么、给指引、联系 IT，不让用户猜
_MESSAGE_TITLE = "FileMap 无法启动 — 缺少 WebView2 Runtime"
_MESSAGE_BODY = (
    "FileMap 的界面需要 Microsoft WebView2 Runtime，但当前电脑未检测到它。\n\n"
    "为保证界面正常显示，FileMap 强制使用 WebView2，不会退回旧版 IE 内核。\n"
    "本程序不会自行安装任何软件。\n\n"
    "请按以下方式之一处理：\n"
    "  1. 联系公司 IT，申请安装 WebView2 Runtime（Evergreen 版）；\n"
    "  2. 若你有权限，可从微软官网下载安装：aka.ms/webview2\n\n"
    "安装后请重新启动 FileMap。\n\n"
    "（若你确认已安装仍看到此提示，可能是公司策略隐藏了检测信息，请联系 IT。）"
)


class DetectionResult:
    """检测结果：installed + 来源明细，便于日志与测试断言。"""

    def __init__(self, installed, registry_version=None, directory_version=None,
                 directory_path=None, sources=None):
        self.installed = bool(installed)
        self.registry_version = registry_version
        self.directory_version = directory_version
        self.directory_path = directory_path
        self.sources = sources or []

    def __repr__(self):
        return ("DetectionResult(installed=%r, registry=%r, directory=%r, sources=%r)"
                % (self.installed, self.registry_version, self.directory_version, self.sources))


def _valid_pv(value):
    """注册表 pv 是否为真实版本号：非空、非 0.0.0.0、形如 x.y.z.w。"""
    if not value or not isinstance(value, str):
        return False
    v = value.strip()
    if not v or v == _ZERO_VERSION:
        return False
    # 微软 pv 形如 160.0.4443.21；宽松匹配到「点分数字」即可，版本段数不强制 4 段
    return bool(re.match(r"^\d+(\.\d+){1,4}$", v))


def check_registry():
    """查注册表三处视图，返回首个合法 pv 版本号，或 None。

    公司策略可能导致注册表项缺失/被清，所以失败不能作为最终判定。
    """
    try:
        import winreg
    except ImportError:
        return None
    if os.name != "nt":
        return None

    keys = [
        (winreg.HKEY_LOCAL_MACHINE, "SOFTWARE\\WOW6432Node\\Microsoft\\EdgeUpdate\\Clients\\" + _RUNTIME_GUID),
        (winreg.HKEY_LOCAL_MACHINE, "SOFTWARE\\Microsoft\\EdgeUpdate\\Clients\\" + _RUNTIME_GUID),
        (winreg.HKEY_CURRENT_USER, "SOFTWARE\\Microsoft\\EdgeUpdate\\Clients\\" + _RUNTIME_GUID),
    ]
    for root, path in keys:
        try:
            with winreg.OpenKey(root, path) as k:
                value, _ = winreg.QueryValueEx(k, "pv")
            if _valid_pv(value):
                return value.strip()
        except OSError:
            continue
    return None


def check_directories(program_files_x86=None):
    """扫 EdgeWebView Application 目录，返回 (版本, 目录路径) 或 (None, None)。

    双保险的第二路：注册表异常但文件实际存在时仍判为已安装。
    """
    if os.name != "nt":
        return None, None
    pf86 = program_files_x86 or os.environ.get("ProgramFiles(x86)") or "C:\\Program Files (x86)"
    app_dir = os.path.join(pf86, "Microsoft", "EdgeWebView", "Application")
    if not os.path.isdir(app_dir):
        return None, None
    versions = []
    try:
        names = os.listdir(app_dir)
    except OSError:
        return None, None
    for name in names:
        if not _VERSION_DIR_RE.match(name):
            continue
        exe = os.path.join(app_dir, name, "msedgewebview2.exe")
        if os.path.isfile(exe):
            versions.append(name)
    if not versions:
        return None, None
    # 取版本号最大的目录（字符串按段数值比较）
    def _key(v):
        try:
            return tuple(int(x) for x in v.split("."))
        except ValueError:
            return (0,)
    best = max(versions, key=_key)
    return best, os.path.join(app_dir, best)


def detect(program_files_x86=None):
    """注册表 + 目录双保险检测。任一路径通过即判定已安装。"""
    sources = []
    reg = check_registry()
    if reg:
        sources.append("registry")
    directory, dir_path = check_directories(program_files_x86)
    if directory:
        sources.append("directory")
    installed = bool(reg or directory)
    return DetectionResult(
        installed=installed,
        registry_version=reg,
        directory_version=directory,
        directory_path=dir_path,
        sources=sources,
    )


def show_missing_dialog():
    """原生 MessageBox 提示（GUI 尚未启动，不能用 Web 界面报错）。

    用 ctypes 直接调 user32.MessageBoxW，纯标准库、无第三方依赖。
    返回用户点击结果（IDOK=1）。
    """
    if os.name != "nt":
        # 非 Windows 理论上不会走到（强制 WebView2 仅 Windows 有意义）
        try:
            print(_MESSAGE_TITLE + "\n" + _MESSAGE_BODY)
        except Exception:
            pass
        return 0
    try:
        import ctypes
        MB_OK = 0x00000000
        MB_ICONWARNING = 0x00000030
        MB_SETFOREGROUND = 0x00010000
        user32 = ctypes.windll.user32
        return user32.MessageBoxW(None, _MESSAGE_BODY, _MESSAGE_TITLE,
                                  MB_OK | MB_ICONWARNING | MB_SETFOREGROUND)
    except Exception:
        # 兜底：MessageBox 都失败就打印到 stderr，至少留痕
        try:
            import sys
            sys.stderr.write(_MESSAGE_TITLE + "\n" + _MESSAGE_BODY + "\n")
        except Exception:
            pass
        return 0


def ensure_or_exit(logger=None):
    """启动前检测；缺失则原生提示并返回 False（调用方据此退出）。

    不抛异常、不安装、不写注册表——边界干净。
    """
    result = detect()
    if logger:
        logger.info("WebView2 detection: %r" % result)
    if result.installed:
        return True
    show_missing_dialog()
    return False
