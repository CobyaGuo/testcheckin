# -*- coding: utf-8 -*-
"""Win32 原生 CF_HDROP 拖出（纯 ctypes COM，无第三方依赖）。

背景：FileMap 的 UI 由 pywebview 本地 HTTP 服务承载（http://127.0.0.1），
JS dragstart 写入 text/uri-list 的 file:/// 路径会被 Chromium 系拖放目标
（新版 Outlook / Teams）按安全策略替换成 about:blank#blocked，表现为拖进去
变成一条被拦截的空白链接，而不是真实文件附件。

解决：由 Python 在 STA 线程调用 ole32.DoDragDrop，提供只含 CF_HDROP 的
IDataObject（真实磁盘路径的 DROPFILES 结构，不含 text/uri-list）。
Windows 资源管理器、新版 Outlook、Teams 等所有目标都按真实文件接收。
"""
import ctypes
import os
import threading
from ctypes import wintypes as wt

CF_HDROP = 15
TYMED_HGLOBAL = 1
DVASPECT_CONTENT = 1
DATADIR_GET = 1
GMEM_MOVEABLE = 0x0002
GMEM_ZEROINIT = 0x0040

DROPEFFECT_NONE = 0
DROPEFFECT_COPY = 1
DROPEFFECT_MOVE = 2
DROPEFFECT_LINK = 4

S_OK = 0
S_FALSE = 1
E_NOTIMPL = 0x80004001
E_INVALIDARG = 0x80070057
E_NOINTERFACE = 0x80004002
E_FAIL = 0x80004005
DV_E_FORMATETC = 0x80040064
DV_E_TYMED = 0x80040069
DRAGDROP_S_DROP = 0x00040100
DRAGDROP_S_CANCEL = 0x00040101
DRAGDROP_S_USEDEFAULTCURSORS = 0x00040102
MK_LBUTTON = 0x0001

IID_IUNKNOWN = "{00000000-0000-0000-C000-000000000046}"
IID_IDATAOBJECT = "{0000010E-0000-0000-C000-000000000046}"
IID_IDROPSOURCE = "{00000121-0000-0000-C000-000000000046}"
IID_IENUMFORMATETC = "{00000103-0000-0000-C000-000000000046}"


class FORMATETC(ctypes.Structure):
    _fields_ = [("cfFormat", wt.WORD), ("ptd", ctypes.c_void_p),
                ("dwAspect", wt.DWORD), ("lindex", ctypes.c_long),
                ("tymed", wt.DWORD)]


class STGMEDIUM(ctypes.Structure):
    _fields_ = [("tymed", wt.DWORD), ("unionMember", ctypes.c_void_p),
                ("pUnkForRelease", ctypes.c_void_p)]


class DROPFILES(ctypes.Structure):
    _fields_ = [("pFiles", wt.DWORD), ("pt", wt.POINT),
                ("fNC", wt.BOOL), ("fWide", wt.BOOL)]


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wt.DWORD), ("Data2", wt.WORD),
                ("Data3", wt.WORD), ("Data4", ctypes.c_ubyte * 8)]


class ComPtr(ctypes.Structure):
    """COM 对象内存布局：首字段是指向 vtable 的指针。"""
    _fields_ = [("lpVtbl", ctypes.c_void_p)]


HRESULT = ctypes.c_long
PVOID = ctypes.c_void_p
_QI = ctypes.WINFUNCTYPE(HRESULT, PVOID, PVOID, PVOID)
_ADDREF = ctypes.WINFUNCTYPE(wt.ULONG, PVOID)
_RELEASE = ctypes.WINFUNCTYPE(wt.ULONG, PVOID)
_GET_DATA = ctypes.WINFUNCTYPE(HRESULT, PVOID, PVOID, PVOID)
_GET_DATA_HERE = ctypes.WINFUNCTYPE(HRESULT, PVOID, PVOID, PVOID)
_QUERY_GET_DATA = ctypes.WINFUNCTYPE(HRESULT, PVOID, PVOID)
_GET_CANONICAL = ctypes.WINFUNCTYPE(HRESULT, PVOID, PVOID, PVOID)
_SET_DATA = ctypes.WINFUNCTYPE(HRESULT, PVOID, PVOID, PVOID, wt.BOOL)
_ENUM_FORMATETC = ctypes.WINFUNCTYPE(HRESULT, PVOID, wt.DWORD, PVOID)
_DADVISE = ctypes.WINFUNCTYPE(HRESULT, PVOID, PVOID, wt.DWORD, PVOID, PVOID)
_DUNADVISE = ctypes.WINFUNCTYPE(HRESULT, PVOID, wt.DWORD)
_ENUM_DADVISE = ctypes.WINFUNCTYPE(HRESULT, PVOID, PVOID)
_QUERY_CONTINUE = ctypes.WINFUNCTYPE(HRESULT, PVOID, wt.BOOL, wt.DWORD)
_GIVE_FEEDBACK = ctypes.WINFUNCTYPE(HRESULT, PVOID, wt.DWORD)
_ENUM_NEXT = ctypes.WINFUNCTYPE(HRESULT, PVOID, wt.ULONG, PVOID, PVOID)
_ENUM_SKIP = ctypes.WINFUNCTYPE(HRESULT, PVOID, wt.ULONG)
_ENUM_RESET = ctypes.WINFUNCTYPE(HRESULT, PVOID)
_ENUM_CLONE = ctypes.WINFUNCTYPE(HRESULT, PVOID, PVOID)

# 存活的 COM 实例：this 地址 -> 实例。回调通过 this 反查，防止对象被 GC。
_INSTANCES = {}
_LOCK = threading.Lock()
_STATE = {"active": False}


def _guid(s):
    g = GUID()
    ctypes.windll.ole32.IIDFromString(ctypes.c_wchar_p(s), ctypes.byref(g))
    return bytes(g)


_IID_UNKNOWN_B = _guid(IID_IUNKNOWN)
_IID_DATA_B = _guid(IID_IDATAOBJECT)
_IID_SOURCE_B = _guid(IID_IDROPSOURCE)
_IID_ENUM_B = _guid(IID_IENUMFORMATETC)


# 回调 trampoline 必须全程保活：虚表里只存裸地址，若 WINFUNCTYPE 对象被 GC 回收，
# 后续 COM 调用会跳到已释放内存并触发 access violation。
_CALLBACKS = []


def _vtable(*funcs):
    arr = (ctypes.c_void_p * len(funcs))()
    for i, fn in enumerate(funcs):
        _CALLBACKS.append(fn)
        arr[i] = ctypes.cast(fn, ctypes.c_void_p).value
    return arr


def _kernel32():
    k = ctypes.windll.kernel32
    k.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
    k.GlobalAlloc.restype = wt.HGLOBAL
    k.GlobalFree.argtypes = [wt.HGLOBAL]
    k.GlobalFree.restype = wt.HGLOBAL
    k.GlobalLock.argtypes = [wt.HGLOBAL]
    k.GlobalLock.restype = ctypes.c_void_p
    k.GlobalUnlock.argtypes = [wt.HGLOBAL]
    k.GlobalUnlock.restype = wt.BOOL
    return k


def _build_hglobal(paths):
    """构造 CF_HDROP 的 HGLOBAL（DROPFILES + UTF-16LE 双 \0 结尾路径表）。"""
    payload = ("\0".join(paths) + "\0\0").encode("utf-16-le")
    size = ctypes.sizeof(DROPFILES) + len(payload)
    k = _kernel32()
    h = k.GlobalAlloc(GMEM_MOVEABLE | GMEM_ZEROINIT, size)
    if not h:
        return None
    p = k.GlobalLock(h)
    if not p:
        k.GlobalFree(h)
        return None
    try:
        df = DROPFILES.from_address(p)
        df.pFiles = ctypes.sizeof(DROPFILES)
        df.fNC = 0
        df.fWide = 1
        ctypes.memmove(p + ctypes.sizeof(DROPFILES), payload, len(payload))
    finally:
        k.GlobalUnlock(h)
    return h


def _qi(this, riid, ppv):
    inst = _INSTANCES.get(this)
    if inst is None or not riid or not ppv:
        return E_INVALIDARG
    key = bytes(GUID.from_address(riid))
    ctypes.cast(ppv, ctypes.POINTER(ctypes.c_void_p))[0] = None
    if key in (_IID_UNKNOWN_B,) or key in inst.iids:
        ctypes.cast(ppv, ctypes.POINTER(ctypes.c_void_p))[0] = this
        inst.ref += 1
        return S_OK
    return E_NOINTERFACE


def _make_iunknown_vtbl(release_cb):
    def addref(this):
        inst = _INSTANCES.get(this)
        if inst is None:
            return 0
        inst.ref += 1
        return inst.ref

    def release(this):
        inst = _INSTANCES.get(this)
        if inst is None:
            return 0
        inst.ref -= 1
        if inst.ref <= 0:
            _INSTANCES.pop(this, None)
            release_cb(inst)
            return 0
        return inst.ref

    return _QI(_qi), _ADDREF(addref), _RELEASE(release)


class _ComBase:
    iids = ()
    _vtbl = None

    def __init__(self):
        self.ref = 1
        self.ptr_obj = ComPtr(ctypes.cast(ctypes.byref(self._vtbl), ctypes.c_void_p).value)
        _INSTANCES[ctypes.addressof(self.ptr_obj)] = self

    def ptr(self):
        return ctypes.byref(self.ptr_obj)


class _EnumFormatEtc(_ComBase):
    iids = (_IID_ENUM_B,)

    def __init__(self):
        self.done = False
        super().__init__()

    def _release(self, inst):
        pass


class _DataObject(_ComBase):
    iids = (_IID_DATA_B,)

    def __init__(self, paths):
        self.paths = list(paths)
        super().__init__()

    def _release(self, inst):
        pass


class _DropSource(_ComBase):
    iids = (_IID_SOURCE_B,)

    def __init__(self):
        self.escaped = False
        self.first = True
        self.last_keys = 0
        super().__init__()

    def _release(self, inst):
        pass


def _build_vtables():
    # IEnumFORMATETC：只暴露一个 CF_HDROP
    def enum_next(this, celt, rgelt, fetched):
        inst = _INSTANCES.get(this)
        if fetched:
            ctypes.cast(fetched, ctypes.POINTER(wt.ULONG))[0] = 0
        if inst is not None and not inst.done and celt >= 1 and rgelt:
            fmt = FORMATETC.from_address(rgelt)
            fmt.cfFormat = CF_HDROP
            fmt.ptd = None
            fmt.dwAspect = DVASPECT_CONTENT
            fmt.lindex = -1
            fmt.tymed = TYMED_HGLOBAL
            inst.done = True
            if fetched:
                ctypes.cast(fetched, ctypes.POINTER(wt.ULONG))[0] = 1
            return S_OK
        return S_FALSE

    def enum_skip(this, celt):
        inst = _INSTANCES.get(this)
        if inst is None or inst.done or celt < 1:
            return S_FALSE
        inst.done = True
        return S_OK

    def enum_reset(this):
        inst = _INSTANCES.get(this)
        if inst is not None:
            inst.done = False
        return S_OK

    def enum_clone(this, out):
        return E_NOTIMPL

    qi, addref, release = _make_iunknown_vtbl(lambda inst: None)
    _EnumFormatEtc._vtbl = _vtable(qi, addref, release,
                                  _ENUM_NEXT(enum_next), _ENUM_SKIP(enum_skip),
                                  _ENUM_RESET(enum_reset), _ENUM_CLONE(enum_clone))

    # IDataObject：GetData/QueryGetData/EnumFormatEtc 支持 CF_HDROP，
    # 刻意不提供 text/uri-list 或 CF_UNICODETEXT，避免 Chromium 目标走 URL 过滤。
    def get_data(this, fmt_ptr, med_ptr):
        fmt = FORMATETC.from_address(fmt_ptr)
        med = STGMEDIUM.from_address(med_ptr)
        if fmt.cfFormat != CF_HDROP:
            return DV_E_FORMATETC
        if not (fmt.tymed & TYMED_HGLOBAL):
            return DV_E_TYMED
        inst = _INSTANCES.get(this)
        h = _build_hglobal(inst.paths) if inst is not None else None
        if not h:
            return E_FAIL
        med.tymed = TYMED_HGLOBAL
        med.unionMember = h
        med.pUnkForRelease = None
        return S_OK

    def get_data_here(this, fmt_ptr, med_ptr):
        return E_NOTIMPL

    def query_get_data(this, fmt_ptr):
        fmt = FORMATETC.from_address(fmt_ptr)
        if fmt.cfFormat == CF_HDROP and (fmt.tymed & TYMED_HGLOBAL):
            return S_OK
        return DV_E_FORMATETC

    def get_canonical(this, in_ptr, out_ptr):
        return E_NOTIMPL

    def set_data(this, fmt_ptr, med_ptr, release):
        return E_NOTIMPL

    def enum_formatetc(this, direction, out):
        if not out:
            return E_INVALIDARG
        ptr = ctypes.cast(out, ctypes.POINTER(ctypes.c_void_p))
        if direction != DATADIR_GET:
            ptr[0] = None
            return E_NOTIMPL
        enum = _EnumFormatEtc()
        ptr[0] = ctypes.addressof(enum.ptr_obj)
        return S_OK

    def d_advise(this, fmt_ptr, advf, sink, cookie):
        return E_NOTIMPL

    def d_unadvise(this, cookie):
        return E_NOTIMPL

    def enum_d_advise(this, out):
        return E_NOTIMPL

    qi, addref, release = _make_iunknown_vtbl(lambda inst: None)
    _DataObject._vtbl = _vtable(qi, addref, release,
                                _GET_DATA(get_data), _GET_DATA_HERE(get_data_here),
                                _QUERY_GET_DATA(query_get_data), _GET_CANONICAL(get_canonical),
                                _SET_DATA(set_data), _ENUM_FORMATETC(enum_formatetc),
                                _DADVISE(d_advise), _DUNADVISE(d_unadvise),
                                _ENUM_DADVISE(enum_d_advise))

    # IDropSource：Esc 取消、左键抬起落放，使用系统默认文件拖放光标
    def query_continue(this, escape, keys):
        inst = _INSTANCES.get(this)
        if inst is not None:
            inst.last_keys = keys
            if escape:
                inst.escaped = True
            # OLE 启动时的首次查询 grfKeyState 为 0，不能据此判定「已松开鼠标」，
            # 否则拖拽会在真正开始前就被 DRAGDROP_S_DROP 终止。
            if inst.first:
                inst.first = False
                return S_OK
        if escape:
            return DRAGDROP_S_CANCEL
        if not (keys & MK_LBUTTON):
            return DRAGDROP_S_DROP
        return S_OK

    def give_feedback(this, effect):
        return DRAGDROP_S_USEDEFAULTCURSORS

    qi, addref, release = _make_iunknown_vtbl(lambda inst: None)
    _DropSource._vtbl = _vtable(qi, addref, release,
                                _QUERY_CONTINUE(query_continue),
                                _GIVE_FEEDBACK(give_feedback))


_build_vtables()


def _drag_worker(paths, on_done):
    ole32 = ctypes.windll.ole32
    kernel32 = ctypes.windll.kernel32
    kernel32.GetCurrentThreadId.restype = wt.DWORD
    ole32.OleInitialize.argtypes = [PVOID]
    ole32.OleInitialize.restype = HRESULT
    ole32.OleUninitialize.argtypes = []
    ole32.OleUninitialize.restype = None
    ole32.DoDragDrop.argtypes = [PVOID, PVOID, wt.DWORD, ctypes.POINTER(wt.DWORD)]
    ole32.DoDragDrop.restype = HRESULT
    effect = DROPEFFECT_NONE
    try:
        hr = ole32.OleInitialize(None)
        if hr < 0:  # RPC_E_CHANGED_MODE 等：线程已是 MTA，放弃原生拖放
            return
        try:
            data = _DataObject(paths)
            source = _DropSource()
            out = wt.DWORD(0)
            # OLE 拖放循环在首次鼠标消息前不会推进：给本线程队列补一条唤醒消息
            ctypes.windll.user32.PostThreadMessageW(kernel32.GetCurrentThreadId(), 0x0200, 0, 0)
            ole32.DoDragDrop(data.ptr(), source.ptr(),
                             DROPEFFECT_COPY | DROPEFFECT_MOVE, ctypes.byref(out))
            effect = out.value
        finally:
            ole32.OleUninitialize()
    except Exception:
        effect = DROPEFFECT_NONE
    finally:
        with _LOCK:
            _STATE["active"] = False
        if on_done:
            try:
                on_done(effect)
            except Exception:
                pass


def begin_native_drag(paths, on_done=None):
    """在非 UI 的 STA 线程启动原生 CF_HDROP 拖放；同一时刻只允许一个拖拽。

    返回 True 表示已启动；False 表示没有有效路径、非 Windows 或已有拖拽在进行。
    """
    if os.name != "nt":
        return False
    valid = []
    for p in (paths or []):
        try:
            ap = os.path.abspath(os.path.expanduser(str(p)))
            if ap and os.path.exists(ap) and ap not in valid:
                valid.append(ap)
        except Exception:
            continue
    if not valid:
        return False
    with _LOCK:
        if _STATE["active"]:
            return False
        _STATE["active"] = True
    t = threading.Thread(target=_drag_worker, args=(valid, on_done), daemon=True)
    t.start()
    return True
