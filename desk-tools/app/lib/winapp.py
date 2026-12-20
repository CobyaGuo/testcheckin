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
# SHCNF_FLUSH：让 SHChangeNotify 阻塞到关联变更被 Explorer 处理完再返回。
# 不带它时通知是异步的：任务栏按钮在窗口 show 那一刻按 AppID 查图标，Explorer
# 若还没处理完刚写的 IconUri，就把按钮固化成 pythonw 通用图标，关掉重开才命中
# 缓存；缓存重建时又回退。同步刷新 + 窗口显示后补刷才能稳定拿到产品图标。
_SHCNF_FLUSH = 0x1000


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


def notify_shell_association_changed(flush=False):
    """通知 Explorer 刷新关联；失败静默，不影响启动流程。

    flush=True 时带 SHCNF_FLUSH，阻塞到 Explorer 处理完再返回——窗口显示后
    补刷图标必须用同步模式，否则任务栏按钮先于通知处理创建，仍会固化通用图标。
    入口早期保持默认异步，避免拖慢启动。
    """
    if os.name != "nt":
        return False
    try:
        import ctypes
        flags = _SHCNF_IDLIST | (_SHCNF_FLUSH if flush else 0)
        ctypes.windll.shell32.SHChangeNotify(
            _SHCNE_ASSOCCHANGED, flags, None, None)
        return True
    except Exception:
        return False


def rebind_taskbar_icon(app_id, icon_path, display_name=None):
    """窗口显示后补刷任务栏图标：同步重写注册表并通知 Explorer。

    任务栏按钮在窗口 show 那一刻按 AppID 查图标；注册表 IconUri 虽已写好，但
    早期 SHChangeNotify 是异步的，Explorer 可能尚未处理，按钮就固化成 pythonw
    通用图标（关掉重开才命中缓存，缓存重建时又回退）。窗口显示后重写注册表并
    用 SHCNF_FLUSH 同步通知，促使 Explorer 重新解析该 AppID 的图标。
    窗口自身的 HICON 由调用方在事件循环下一轮重设 setWindowIcon 完成。
    任何一步失败都静默，绝不影响程序运行。返回是否全部完成。
    """
    if os.name != "nt":
        return False
    ok = True
    try:
        if not register_app_id(app_id, icon_path, display_name):
            ok = False
    except Exception:
        ok = False
    try:
        if not notify_shell_association_changed(flush=True):
            ok = False
    except Exception:
        ok = False
    return ok


# 窗口 HICON：任务栏按钮（以及 Alt+Tab）在窗口 show 那一刻通过
# WM_GETICON(ICON_BIG) 抓取窗口自己的 HICON 并缓存；那一刻窗口只有 Qt 的
# QIcon（Qt 要到窗口首次绘制/事件循环才把它转成原生 HICON），抓到的是空值或
# pythonw.exe 默认图标，之后被 Explorer 固化，移动/重开窗口才重取。AppID
# 注册表 IconUri（register_app_id）只影响跳转列表/右键分组名，不改变按钮图标。
# 因此必须在 show() 之前用原生 LoadImage + WM_SETICON 把 .ico 设成窗口 HICON。
_WM_SETICON = 0x0080
_ICON_BIG = 1
_ICON_SMALL = 0
_IMAGE_ICON = 1
_LR_LOADFROMFILE = 0x0010


def set_window_hicon(hwnd, icon_path):
    """用 .ico 给窗口句柄同步设置 ICON_BIG / ICON_SMALL。

    必须在 window.show() 之前调用：那时窗口原生句柄已由 winId() 创建，但事件
    循环尚未把 Qt 的 QIcon 转成 HICON，正是任务栏按钮抓取图标的时刻。直接从
    多尺寸 .ico 加载并 SendMessageW(WM_SETICON) 注入，同步完成，确保抓取时拿到
    产品图标。用 WINFUNCTYPE 显式声明签名——64 位 HWND/HICON 若按默认 c_int
    传参会被截断成无效句柄，静默失败。任何异常都吞掉，绝不影响程序启动。
    返回是否两项都设置成功（非 Windows / 文件不存在均返回 False）。
    """
    if os.name != "nt" or not hwnd or not icon_path:
        return False
    icon_path = os.path.abspath(str(icon_path))
    if not os.path.isfile(icon_path):
        return False
    try:
        import ctypes
        user32 = ctypes.windll.user32
        # 显式原型：HWND/HICON 都是指针宽（64 位），WPARAM/LPARAM 用 c_size_t
        # 才是指针宽；用 c_int 会在 64 位进程把句柄高位截掉。
        load_image = ctypes.WINFUNCTYPE(
            ctypes.c_void_p,                       # HICON 返回
            ctypes.c_void_p, ctypes.c_wchar_p,     # hInst, name
            ctypes.c_uint, ctypes.c_int, ctypes.c_int, ctypes.c_uint  # type,cx,cy,flags
        )(("LoadImageW", user32))
        send_message = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t,                      # LRESULT
            ctypes.c_void_p, ctypes.c_uint,        # HWND, Msg
            ctypes.c_size_t, ctypes.c_void_p       # wParam, lParam
        )(("SendMessageW", user32))
        ok = True
        for wparam, size in ((_ICON_BIG, 32), (_ICON_SMALL, 16)):
            hicon = load_image(None, icon_path, _IMAGE_ICON, size, size,
                               _LR_LOADFROMFILE)
            if not hicon:
                ok = False
                continue
            send_message(ctypes.c_void_p(int(hwnd)), _WM_SETICON,
                         ctypes.c_size_t(wparam), ctypes.c_void_p(int(hicon)))
        return ok
    except Exception:
        return False


def set_process_app_id(app_id):
    """进程级 AppUserModelID：必须早于首个窗口创建，否则任务栏归属固化为 pythonw。

    纯 ctypes、失败静默；与注册表 IconUri（register_app_id）缺一不可。
    """
    if os.name != "nt" or not app_id:
        return False
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_id)
        return True
    except Exception:
        return False


def _to_hwnd(handle):
    """把窗口句柄转换为 int。

    pywebview 的 edgechromium 后端在 Windows 上是 WinForms，``native.Handle``
    是 pythonnet 包装的 ``System.IntPtr``，**不是** Python int：``int(handle)``
    会抛 ``TypeError: int() argument must be ... not 'IntPtr'``。历史上这里被
    ``except Exception`` 吞掉，导致句柄恒为 0、窗口几何捕获整体失效。

    依次尝试：Python int、IntPtr.ToInt64()、str()。失败返回 0。
    """
    if handle is None:
        return 0
    if isinstance(handle, int):
        return int(handle)
    to_int64 = getattr(handle, "ToInt64", None)
    if callable(to_int64):
        try:
            return int(to_int64())
        except Exception:
            pass
    try:
        return int(str(handle))
    except (TypeError, ValueError):
        return 0


def resolve_window_handle(window=None, title=None):
    """取 pywebview 窗口的原生 HWND：优先 Form.Handle，标题查找仅作兜底。

    pywebview 的 edgechromium 后端在 Windows 上是 WinForms Form，``window.native``
    即该 Form，``native.Handle``（pythonnet System.IntPtr，需经 ``_to_hwnd``
    转换）才是最可靠的句柄来源；按标题 FindWindowW 会被多窗口/标题微调/时机
    问题坑到。任何异常都吞掉，返回 0 表示未取到。
    """
    hwnd = 0
    if window is not None:
        try:
            native = getattr(window, "native", None)
            handle = getattr(native, "Handle", None) if native is not None else None
            if handle is not None:
                hwnd = _to_hwnd(handle)
        except Exception:
            hwnd = 0
    if not hwnd and title and os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            user32 = ctypes.windll.user32
            user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
            user32.FindWindowW.restype = wintypes.HWND
            hwnd = int(user32.FindWindowW(None, title) or 0)
        except Exception:
            hwnd = 0
    return hwnd


# Win32 GetWindowPlacement.showCmd：SW_SHOWMAXIMIZED = 3
_SW_SHOWMAXIMIZED = 3


def geometry_from_placement(show_cmd, normal_left, normal_top,
                            normal_width, normal_height, dpi_scale=1.0):
    """把 Win32 还原态矩形换算成可落盘的窗口几何（纯函数，离线可测）。

    ``GetWindowPlacement`` 的 rcNormalPosition 是物理像素，除以 dpi_scale 转回
    pywebview ``create_window`` 使用的逻辑像素。maximized 取自 showCmd，而非
    width/height——最大化时窗口报告的是屏幕尺寸，不能据此还原用户布局。
    换算失败返回 {}，调用方据此保留上一次落盘的旧值，绝不写坏配置。
    """
    try:
        scale = float(dpi_scale)
    except (TypeError, ValueError):
        scale = 1.0
    if scale <= 0:
        scale = 1.0
    try:
        w = int(round(float(normal_width) / scale))
        h = int(round(float(normal_height) / scale))
    except (TypeError, ValueError):
        return {}
    if w <= 0 or h <= 0:
        return {}
    result = {"w": w, "h": h}
    # x/y 明显异常（未初始化/多屏负坐标极值）时视为未记录，交给居中策略
    try:
        x = int(round(float(normal_left) / scale))
        y = int(round(float(normal_top) / scale))
        if -30000 < x < 30000 and -30000 < y < 30000:
            result["x"] = x
            result["y"] = y
    except (TypeError, ValueError):
        pass
    result["maximized"] = int(show_cmd) == _SW_SHOWMAXIMIZED
    return result


def capture_window_geometry(window):
    """关闭时读取原生窗口真实几何，返回 {w,h,x,y,maximized}；失败返回 {}。

    用 Win32 GetWindowPlacement 而不是 pythonnet 的 native.WindowState：
    - 关窗回调里 native 对象可能已释放，HWND + Win32 调用更可靠；
    - 一次调用同时拿到最大化标记与还原态矩形（最大化时 Size 是屏幕尺寸，
      必须取 rcNormalPosition 才能记住用户手动调过的窗口大小）。
    dpi_scale 优先用 pywebview 自身的 window.native._scale，保证与
    create_window 的尺寸换算口径一致；取不到再退回 GetDpiForWindow/96。
    """
    if os.name != "nt":
        return {}
    hwnd = resolve_window_handle(window)
    if not hwnd:
        return {}
    try:
        import ctypes
        from ctypes import wintypes

        class _Point(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

        class _Rect(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                        ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

        class _WindowPlacement(ctypes.Structure):
            _fields_ = [("length", wintypes.UINT), ("flags", wintypes.UINT),
                        ("showCmd", wintypes.UINT),
                        ("ptMinPosition", _Point), ("ptMaxPosition", _Point),
                        ("rcNormalPosition", _Rect)]

        user32 = ctypes.windll.user32
        wp = _WindowPlacement()
        wp.length = ctypes.sizeof(_WindowPlacement)
        if not user32.GetWindowPlacement(hwnd, ctypes.byref(wp)):
            return {}
        scale = 0.0
        native = getattr(window, "native", None)
        raw_scale = getattr(native, "_scale", None) if native is not None else None
        if raw_scale:
            try:
                scale = float(raw_scale)
            except (TypeError, ValueError):
                scale = 0.0
        if scale <= 0:
            try:
                scale = (user32.GetDpiForWindow(hwnd) or 96) / 96.0
            except Exception:
                scale = 1.0
        r = wp.rcNormalPosition
        return geometry_from_placement(
            wp.showCmd, r.left, r.top,
            r.right - r.left, r.bottom - r.top, scale)
    except Exception:
        return {}


def install_webview_window_icon(window, app_id, icon_path, title=None, display_name=None):
    """pywebview 窗口创建后注入产品图标：原生 HICON + 任务栏 AppID 同步补刷。

    pywebview 的 ``create_window(icon=...)`` 在 Windows/edgechromium 下不写窗口
    HICON，任务栏/Alt+Tab 会回退到 pythonw.exe 通用图标。因此窗口一创建就用
    LoadImageW + WM_SETICON 同步注入，并重写注册表 IconUri + SHCNF_FLUSH 通知，
    避免 Explorer 异步缓存把按钮固化成通用图标。重复调用幂等、失败静默。
    """
    ok = False
    try:
        hwnd = resolve_window_handle(window, title)
        if hwnd:
            ok = set_window_hicon(hwnd, icon_path)
    except Exception:
        ok = False
    try:
        rebind_taskbar_icon(app_id, icon_path, display_name)
    except Exception:
        pass
    return ok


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
