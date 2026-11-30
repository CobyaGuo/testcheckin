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
import ctypes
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


class _Guid(ctypes.Structure):
    _fields_ = (("data1", ctypes.c_ulong),
                ("data2", ctypes.c_ushort),
                ("data3", ctypes.c_ushort),
                ("data4", ctypes.c_ubyte * 8))


def _guid(text):
    value = _Guid()
    ctypes.windll.ole32.IIDFromString(ctypes.c_wchar_p(text), ctypes.byref(value))
    return value


def _com_call(pointer, index, argtypes, *args):
    """按 vtable 序号调用 COM 方法；接口指针必须是 ctypes.c_void_p。

    接口指针的第一个字段才是 vtable 地址，必须先解引用一层再取方法槽，
    否则会把数据表当代码调用，直接触发 access violation。
    """
    vtable_addr = ctypes.cast(pointer, ctypes.POINTER(ctypes.c_void_p))[0]
    vtable = ctypes.cast(vtable_addr, ctypes.POINTER(ctypes.c_void_p))
    proto = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)
    return proto(vtable[index])(pointer, *args)


def ensure_desktop_shortcut(name, target, arguments="", icon_path=None,
                            desktop_dir=None):
    """幂等地创建/修正桌面快捷方式，并显式指定 .ico（不依赖 .pyw 关联）。

    AppID 注册表只决定任务栏/Alt+Tab 的图标；桌面快捷方式是另一条链路，
    它自己带 IconLocation。只调用 register_app_id 不会产生桌面图标，这也是
    「注册正常但桌面看不到专用图标」的原因。

    只用标准库 ctypes 调 IShellLinkW/IPersistFile，不装 pywin32、不用
    WScript.Shell；失败静默返回 False，绝不阻断程序启动。
    """
    if os.name != "nt":
        return False
    try:
        desktop = desktop_dir or os.path.join(os.path.expanduser("~"), "Desktop")
        if not os.path.isdir(desktop):
            return False
        lnk = os.path.join(desktop, name if str(name).lower().endswith(".lnk")
                           else str(name) + ".lnk")
        target = os.path.abspath(str(target))
        # SetIconLocation 的第二个参数才是索引；把 ",0" 拼进路径会让
        # Explorer 把整个串当文件名，图标照样显示为通用图标。
        if icon_path and os.path.isfile(str(icon_path)):
            icon_spec = os.path.abspath(str(icon_path))
        else:
            icon_spec = target

        ole32 = ctypes.windll.ole32
        ole32.CoInitialize(None)
        shell_link = ctypes.c_void_p()
        persist = ctypes.c_void_p()
        ok = False
        try:
            clsid = _guid("{00021401-0000-0000-C000-000000000046}")
            iid_link = _guid("{000214F9-0000-0000-C000-000000000046}")
            iid_persist = _guid("{0000010B-0000-0000-C000-000000000046}")
            hr = ole32.CoCreateInstance(ctypes.byref(clsid), None, 1,
                                        ctypes.byref(iid_link),
                                        ctypes.byref(shell_link))
            if hr < 0 or not shell_link.value:
                return False
            # IShellLinkW vtable（已在 Windows 用 GetPath/GetIconLocation 回读
            # 校准）：IUnknown 三条打头，GetWorkingDirectory(8)/SetWorkingDirectory(9)
            # 夹在描述与参数之间，所以 SetArguments=11、SetIconLocation=17、
            # SetPath=20。用错槽位会 S_OK 但 .lnk 里没有目标/图标。
            if (_com_call(shell_link, 7, (ctypes.c_wchar_p,), str(name)) < 0
                    or _com_call(shell_link, 11, (ctypes.c_wchar_p,),
                                 str(arguments)) < 0
                    or _com_call(shell_link, 17,
                                 (ctypes.c_wchar_p, ctypes.c_int),
                                 icon_spec, 0) < 0
                    or _com_call(shell_link, 20, (ctypes.c_wchar_p,),
                                 target) < 0):
                return False
            query = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p,
                ctypes.POINTER(_Guid), ctypes.POINTER(ctypes.c_void_p))
            vtable_addr = ctypes.cast(shell_link, ctypes.POINTER(ctypes.c_void_p))[0]
            vtable = ctypes.cast(vtable_addr, ctypes.POINTER(ctypes.c_void_p))
            hr = query(vtable[0])(shell_link, ctypes.byref(iid_persist),
                                  ctypes.byref(persist))
            if hr < 0 or not persist.value:
                return False
            # IPersistFile::Save(6)：fRemember=TRUE 立即写盘。
            if _com_call(persist, 6, (ctypes.c_wchar_p, ctypes.c_int), lnk, 1) < 0:
                return False
            ok = os.path.isfile(lnk)
        finally:
            for pointer in (persist, shell_link):
                if pointer.value:
                    try:
                        _com_call(pointer, 2, ())
                    except Exception:
                        pass
            ole32.CoUninitialize()
        if ok:
            notify_shell_association_changed()
        return ok
    except Exception:
        return False
