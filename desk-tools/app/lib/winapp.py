# -*- coding: utf-8 -*-
"""Windows 任务栏 AppID 注册（只依赖标准库，导入 Qt 之前即可调用）。

Windows 的任务栏按钮 / Alt+Tab / 跳转列表都按 AppUserModelID 到
``HKCU\\Software\\Classes\\AppUserModelId\\<AppID>`` 查 ``IconUri``。只调用
``SetCurrentProcessExplicitAppUserModelID`` 而不写这个键，任务栏查不到图标，
会回退到 pythonw.exe / 通用应用图标；旧缓存碰巧命中时又「看起来正常」，
这正是拆分模块后换机器就暴露「通用图标」的真正原因。

本模块刻意不放进 ``common`` 包：``common/__init__.py`` 会连带导入 Qt，
而注册必须发生在首个 Qt 窗口创建之前。这里只用 os / winreg / ctypes，
由三个 .pyw 入口在最早阶段直接导入。
"""
import os

_APP_ID_ROOT = r"Software\Classes\AppUserModelId"

# SHCNE_ASSOCCHANGED / SHCNF_IDLIST：通知 Explorer 关联已变化，避免必须注销
_SHCNE_ASSOCCHANGED = 0x08000000
_SHCNF_IDLIST = 0x0000


def app_id_key_path(app_id):
    """返回 AppUserModelId 注册表子键路径（测试也用得到）。"""
    return _APP_ID_ROOT + "\\" + str(app_id)


def register_app_id(app_id, icon_path=None, display_name=None):
    """注册进程 AppID 的 IconUri / DisplayName 到当前用户注册表。

    icon_path 必须是已存在的 .ico 绝对路径；不存在时不写 IconUri，避免注册
    一个指向空文件的图标反而让任务栏缓存错误结果。非 Windows 或任何失败
    都静默返回 False——图标注册失败绝不能阻断程序启动。
    """
    if os.name != "nt" or not app_id:
        return False
    try:
        import winreg
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, app_id_key_path(app_id),
                                0, winreg.KEY_WRITE) as key:
            if icon_path:
                icon_path = os.path.abspath(str(icon_path))
                if os.path.isfile(icon_path):
                    winreg.SetValueEx(key, "IconUri", 0, winreg.REG_SZ, icon_path)
            if display_name:
                winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, str(display_name))
        return True
    except Exception:
        return False


def notify_shell_association_changed():
    """通知 Explorer 刷新关联；失败静默，不影响启动流程。"""
    if os.name != "nt":
        return False
    try:
        import ctypes
        ctypes.windll.shell32.SHChangeNotify(
            _SHCNE_ASSOCCHANGED, _SHCNF_IDLIST, None, None)
        return True
    except Exception:
        return False
