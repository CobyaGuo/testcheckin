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
CLSID_DRAG_DROP_HELPER = "{4657278A-411B-11D2-839A-00C04FD918D0}"
IID_IDRAG_SOURCE_HELPER = "{DE5BF786-477A-11D2-839D-00C04FD918D0}"

CLSCTX_INPROC_SERVER = 1
CLR_NONE = 0xFFFFFFFF
CLR_MAGENTA = 0x00FF00FF
SHGFI_ICON = 0x000000100
SHGFI_DISPLAYNAME = 0x000000200
SHGFI_LARGEICON = 0x000000000
SHGFI_USEFILEATTRIBUTES = 0x000000010
SPI_GETICONTITLELOGFONT = 0x001F
DIB_RGB_COLORS = 0
TRANSPARENT = 1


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
_SET_DATA = ctypes.WINFUNCTYPE(HRESULT, PVOID, PVOID, PVOID, wt.BOOL)
_QUERY_CONTINUE = ctypes.WINFUNCTYPE(HRESULT, PVOID, wt.BOOL, wt.DWORD)
_GIVE_FEEDBACK = ctypes.WINFUNCTYPE(HRESULT, PVOID, wt.DWORD)
_INIT_FROM_BITMAP = ctypes.WINFUNCTYPE(HRESULT, PVOID, PVOID, PVOID)


class _SIZE(ctypes.Structure):
    _fields_ = [("cx", wt.LONG), ("cy", wt.LONG)]


class _SHDRAGIMAGE(ctypes.Structure):
    _fields_ = [("sizeDragImage", _SIZE), ("ptOffset", wt.POINT),
                ("hbmpDragImage", wt.HANDLE), ("crColorKey", wt.DWORD)]


class _SHFILEINFOW(ctypes.Structure):
    _fields_ = [("hIcon", wt.HICON), ("iIcon", ctypes.c_int),
                ("dwAttributes", wt.DWORD), ("szDisplayName", wt.WCHAR * 260),
                ("szTypeName", wt.WCHAR * 80)]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
                ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", wt.LONG),
                ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
                ("biClrImportant", wt.DWORD)]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", wt.DWORD * 3)]


class _ICONINFO(ctypes.Structure):
    _fields_ = [("fIcon", wt.BOOL), ("xHotspot", wt.DWORD), ("yHotspot", wt.DWORD),
                ("hbmMask", wt.HBITMAP), ("hbmColor", wt.HBITMAP)]


class _BITMAP(ctypes.Structure):
    _fields_ = [("bmType", wt.LONG), ("bmWidth", wt.LONG), ("bmHeight", wt.LONG),
                ("bmWidthBytes", wt.LONG), ("bmPlanes", wt.WORD),
                ("bmBitsPixel", wt.WORD), ("bmBits", ctypes.c_void_p)]


class _LOGFONTW(ctypes.Structure):
    _fields_ = [("lfHeight", wt.LONG), ("lfWidth", wt.LONG), ("lfEscapement", wt.LONG),
                ("lfOrientation", wt.LONG), ("lfWeight", wt.LONG), ("lfItalic", wt.BYTE),
                ("lfUnderline", wt.BYTE), ("lfStrikeOut", wt.BYTE), ("lfCharSet", wt.BYTE),
                ("lfOutPrecision", wt.BYTE), ("lfClipPrecision", wt.BYTE),
                ("lfQuality", wt.BYTE), ("lfPitchAndFamily", wt.BYTE),
                ("lfFaceName", wt.WCHAR * 32)]

# 存活的 COM 实例：this 地址 -> 实例。回调通过 this 反查，防止对象被 GC。
_INSTANCES = {}
_LOCK = threading.Lock()
_STATE = {"active": False}


def _guid(s):
    g = GUID()
    ole32 = ctypes.windll.ole32
    ole32.IIDFromString.argtypes = [wt.LPCWSTR, ctypes.POINTER(GUID)]
    ole32.IIDFromString.restype = HRESULT
    ole32.IIDFromString(s, ctypes.byref(g))
    return bytes(g)


_IID_UNKNOWN_B = _guid(IID_IUNKNOWN)
_IID_DATA_B = _guid(IID_IDATAOBJECT)
_IID_SOURCE_B = _guid(IID_IDROPSOURCE)
_IID_ENUM_B = _guid(IID_IENUMFORMATETC)
_CLSID_HELPER_B = _guid(CLSID_DRAG_DROP_HELPER)
_IID_HELPER_B = _guid(IID_IDRAG_SOURCE_HELPER)
_CLSID_HELPER = (ctypes.c_ubyte * 16).from_buffer_copy(_CLSID_HELPER_B)
_IID_HELPER = (ctypes.c_ubyte * 16).from_buffer_copy(_IID_HELPER_B)
_IID_DATA_C = (ctypes.c_ubyte * 16).from_buffer_copy(_IID_DATA_B)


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


class _DataObject:
    """标准 Shell IDataObject（SHCreateDataObject），仅写入 CF_HDROP。

    由 Shell 实现 IDataObject 的全部格式管理：DragDropHelper 注入拖影像私有格式
    需要 SetData/GetData 支持任意格式，手写 IDataObject 会导致
    InitializeFromBitmap 返回 E_INVALIDARG 而只剩默认小方框光标。
    这里只放 CF_HDROP，不提供 text/uri-list，避免 Outlook/Teams 的 about:blank#blocked。
    """

    def __init__(self, paths):
        self.paths = list(paths)
        s32 = ctypes.windll.shell32
        s32.SHCreateDataObject.argtypes = [PVOID, wt.UINT, PVOID, PVOID,
                                           PVOID, ctypes.POINTER(PVOID)]
        s32.SHCreateDataObject.restype = HRESULT
        dto = ctypes.c_void_p()
        hr = s32.SHCreateDataObject(None, 0, None, None,
                                    ctypes.byref(_IID_DATA_C), ctypes.byref(dto))
        if hr != S_OK or not dto.value:
            raise OSError("SHCreateDataObject failed")
        self._dto = dto
        vptr = ctypes.cast(
            ctypes.cast(dto, ctypes.POINTER(ctypes.c_void_p))[0],
            ctypes.POINTER(ctypes.c_void_p))
        h = _build_hglobal(self.paths)
        if not h:
            self.release()
            raise OSError("CF_HDROP GlobalAlloc failed")
        fmt = FORMATETC(CF_HDROP, None, DVASPECT_CONTENT, -1, TYMED_HGLOBAL)
        med = STGMEDIUM(TYMED_HGLOBAL, h, None)
        hr = _SET_DATA(vptr[7])(dto, ctypes.byref(fmt), ctypes.byref(med), 1)
        if hr != S_OK:
            _kernel32().GlobalFree(h)
            self.release()
            raise OSError("IDataObject::SetData(CF_HDROP) failed")

    def ptr(self):
        return self._dto

    def com_ptr(self):
        return self._dto

    def release(self):
        if self._dto.value:
            vptr = ctypes.cast(
                ctypes.cast(self._dto, ctypes.POINTER(ctypes.c_void_p))[0],
                ctypes.POINTER(ctypes.c_void_p))
            ctypes.WINFUNCTYPE(wt.ULONG, PVOID)(vptr[2])(self._dto)
            self._dto.value = None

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
    # IDropSource：Esc 取消、左键抬起落放，拖拽影像由 IDragSourceHelper 提供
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


def _win_gdi():
    """统一声明 GDI/Shell 原型，避免 64 位下 HANDLE/HICON 被 c_int 截断。"""
    u32, g32, s32 = ctypes.windll.user32, ctypes.windll.gdi32, ctypes.windll.shell32
    g32.GetObjectW.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p]
    g32.GetDIBits.argtypes = [wt.HDC, wt.HBITMAP, wt.UINT, wt.UINT,
                              ctypes.c_void_p, ctypes.c_void_p, wt.UINT]
    g32.DeleteObject.argtypes = [wt.HANDLE]
    g32.CreateCompatibleDC.argtypes = [wt.HDC]
    g32.CreateCompatibleDC.restype = wt.HDC
    g32.DeleteDC.argtypes = [wt.HDC]
    g32.CreateFontIndirectW.argtypes = [ctypes.c_void_p]
    g32.CreateFontIndirectW.restype = wt.HFONT
    g32.CreateDIBSection.argtypes = [wt.HDC, ctypes.c_void_p, wt.UINT,
                                     ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD]
    g32.CreateDIBSection.restype = wt.HBITMAP
    g32.SelectObject.argtypes = [wt.HDC, wt.HANDLE]
    g32.SelectObject.restype = wt.HANDLE
    g32.GetTextExtentPoint32W.argtypes = [wt.HDC, wt.LPCWSTR, ctypes.c_int, ctypes.c_void_p]
    g32.SetBkMode.argtypes = [wt.HDC, ctypes.c_int]
    g32.SetTextColor.argtypes = [wt.HDC, wt.COLORREF]
    g32.TextOutW.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int, wt.LPCWSTR, ctypes.c_int]
    u32.GetIconInfo.argtypes = [wt.HICON, ctypes.c_void_p]
    u32.GetDC.argtypes = [wt.HWND]
    u32.GetDC.restype = wt.HDC
    u32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
    u32.DestroyIcon.argtypes = [wt.HICON]
    u32.SystemParametersInfoW.argtypes = [wt.UINT, wt.UINT, ctypes.c_void_p, wt.UINT]
    s32.SHGetFileInfoW.argtypes = [wt.LPCWSTR, wt.DWORD, ctypes.c_void_p, wt.UINT, wt.UINT]
    return u32, g32, s32


def _file_icon_bgra(path):
    """取文件/文件夹的系统大图标（32 位 top-down BGRA），返回 ((w, h, bytes), 显示名)。"""
    u32, g32, s32 = _win_gdi()
    sh = _SHFILEINFOW()
    flags = SHGFI_ICON | SHGFI_DISPLAYNAME | SHGFI_LARGEICON
    if not s32.SHGetFileInfoW(path, 0, ctypes.byref(sh), ctypes.sizeof(sh), flags) or not sh.hIcon:
        # 图标不可用时按扩展名取通用文件图标；SHGetFileInfoW 不认正斜杠
        ext = os.path.normpath(os.path.splitext(path)[1] or ".txt")
        flags = SHGFI_ICON | SHGFI_USEFILEATTRIBUTES | SHGFI_LARGEICON
        if not s32.SHGetFileInfoW(ext, 0, ctypes.byref(sh), ctypes.sizeof(sh), flags) or not sh.hIcon:
            return None, ""
    label = sh.szDisplayName or os.path.basename(path)
    ii = _ICONINFO()
    if not u32.GetIconInfo(sh.hIcon, ctypes.byref(ii)):
        u32.DestroyIcon(sh.hIcon)
        return None, label
    try:
        if not ii.hbmColor:
            return None, label
        bm = _BITMAP()
        g32.GetObjectW(ii.hbmColor, ctypes.sizeof(bm), ctypes.byref(bm))
        w, h = bm.bmWidth, bm.bmHeight
        if not (1 <= w <= 128 and 1 <= h <= 128):
            return None, label
        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth, bmi.bmiHeader.biHeight = w, -h
        bmi.bmiHeader.biPlanes, bmi.bmiHeader.biBitCount = 1, 32
        buf = (ctypes.c_ubyte * (w * h * 4))()
        hdc = u32.GetDC(0)
        try:
            got = g32.GetDIBits(hdc, ii.hbmColor, 0, h, buf, ctypes.byref(bmi), 0)
        finally:
            u32.ReleaseDC(0, hdc)
        if got != h:
            return None, label
        return (w, h, bytes(buf)), label
    finally:
        u32.DestroyIcon(sh.hIcon)
        g32.DeleteObject(ii.hbmMask)
        g32.DeleteObject(ii.hbmColor)


def _text_mask(text, font):
    """用系统 UI 字体把文字渲染成灰度 alpha 掩码（无 GDI alpha 歧义）。"""
    u32, g32, _ = _win_gdi()
    hdc = g32.CreateCompatibleDC(None)
    if not hdc:
        return None
    old_font = g32.SelectObject(hdc, font)
    sz = _SIZE()
    if not g32.GetTextExtentPoint32W(hdc, text, len(text), ctypes.byref(sz)):
        g32.SelectObject(hdc, old_font)
        g32.DeleteDC(hdc)
        return None
    w, h = max(1, sz.cx + 2), max(1, sz.cy + 2)
    bmi = _BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth, bmi.bmiHeader.biHeight = w, -h
    bmi.bmiHeader.biPlanes, bmi.bmiHeader.biBitCount = 1, 32
    bits = ctypes.c_void_p()
    hbm = g32.CreateDIBSection(hdc, ctypes.byref(bmi), DIB_RGB_COLORS,
                               ctypes.byref(bits), None, 0)
    if not hbm or not bits.value:
        if hbm:
            g32.DeleteObject(hbm)
        g32.SelectObject(hdc, old_font)
        g32.DeleteDC(hdc)
        return None
    old_bmp = g32.SelectObject(hdc, hbm)
    ctypes.memset(bits, 0xFF, w * h * 4)  # 白底黑字，取反亮度即抗锯齿 alpha
    g32.SetBkMode(hdc, TRANSPARENT)
    g32.SetTextColor(hdc, 0)
    g32.TextOutW(hdc, 1, 1, text, len(text))
    raw = ctypes.string_at(bits, w * h * 4)
    g32.SelectObject(hdc, old_bmp)
    g32.DeleteObject(hbm)
    g32.SelectObject(hdc, old_font)
    g32.DeleteDC(hdc)
    mask = bytearray(w * h)
    for i in range(w * h):
        o = i * 4
        mask[i] = 255 - min(raw[o], raw[o + 1], raw[o + 2])
    return w, h, mask


def _build_drag_image(paths):
    """合成「文件图标 + 名称」拖影像，返回 (hbitmap, w, h, (hotspot_x, hotspot_y))。"""
    if not paths:
        return None
    icon, label = _file_icon_bgra(paths[0])
    if not icon:
        icon, label = _file_icon_bgra(os.path.splitext(paths[0])[1] or ".txt")
    if not icon:
        return None
    if len(paths) > 1:
        label = "%d 个项目" % len(paths)
    else:
        label = label or os.path.basename(paths[0])
        if len(label) > 40:
            label = label[:39] + "…"
    u32, g32, _ = _win_gdi()
    lf = _LOGFONTW()
    if not u32.SystemParametersInfoW(SPI_GETICONTITLELOGFONT, 0, ctypes.byref(lf), 0):
        return None
    font = g32.CreateFontIndirectW(ctypes.byref(lf))
    if not font:
        return None
    try:
        txt = _text_mask(label, font)
    finally:
        g32.DeleteObject(font)
    if not txt:
        return None
    iw, ih, ibgra = icon
    tw, th, tmask = txt
    pad, gap, radius = 8, 8, 7
    w, h = pad * 2 + iw + gap + tw, max(ih, th) + pad * 2
    # 圆角外填洋红作为 color key，内部全不透明：兼容各版本 shell 的掩码生成
    buf = bytearray(b"\xff\x00\xff\xff" * (w * h))

    def in_round(x, y, x0, y0, x1, y1, r):
        if x < x0 or x >= x1 or y < y0 or y >= y1:
            return False
        cx = min(max(x, x0 + r), x1 - r - 1)
        cy = min(max(y, y0 + r), y1 - r - 1)
        return (x - cx) ** 2 + (y - cy) ** 2 <= r * r

    for y in range(h):
        for x in range(w):
            if in_round(x, y, 0, 0, w, h, radius):
                o = (y * w + x) * 4
                border = not in_round(x, y, 1, 1, w - 1, h - 1, max(1, radius - 1))
                buf[o:o + 4] = b"\xbe\xc6\xd1\xff" if border else b"\xf9\xf9\xfb\xff"

    ix, iy = pad, (h - ih) // 2
    for y in range(ih):
        for x in range(iw):
            so = (y * iw + x) * 4
            sa = ibgra[so + 3]
            if not sa:
                continue
            do = ((iy + y) * w + (ix + x)) * 4
            if sa == 255:
                buf[do:do + 4] = ibgra[so:so + 4]
            else:
                a = sa / 255.0
                for c in range(3):
                    buf[do + c] = int(ibgra[so + c] * a + buf[do + c] * (1 - a))
                buf[do + 3] = 255

    tx, ty = pad + iw + gap, (h - th) // 2
    for y in range(th):
        for x in range(tw):
            a = tmask[y * tw + x]
            if not a:
                continue
            do = ((ty + y) * w + (tx + x)) * 4
            if a == 255:
                buf[do:do + 4] = b"\x22\x1e\x1c\xff"
            else:
                k = a / 255.0
                for c, fg in enumerate((0x22, 0x1e, 0x1c)):
                    buf[do + c] = int(fg * k + buf[do + c] * (1 - k))
                buf[do + 3] = 255

    hdc = u32.GetDC(0)
    if not hdc:
        return None
    bmi = _BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth, bmi.bmiHeader.biHeight = w, -h
    bmi.bmiHeader.biPlanes, bmi.bmiHeader.biBitCount = 1, 32
    bits = ctypes.c_void_p()
    try:
        hbmp = g32.CreateDIBSection(hdc, ctypes.byref(bmi), DIB_RGB_COLORS,
                                    ctypes.byref(bits), None, 0)
    finally:
        u32.ReleaseDC(0, hdc)
    if not hbmp or not bits.value:
        if hbmp:
            g32.DeleteObject(hbmp)
        return None
    ctypes.memmove(bits, bytes(buf), len(buf))
    return hbmp, w, h, (pad + iw // 2, h // 2)


def _apply_drag_image(paths, data_ptr):
    """通过 CLSID_DragDropHelper 注册拖影像；失败静默回退，不影响 CF_HDROP 拖放。"""
    try:
        built = _build_drag_image(paths)
        if not built:
            return False
        hbmp, w, h, offset = built
        u32, g32, _ = _win_gdi()
        ole32 = ctypes.windll.ole32
        ole32.CoCreateInstance.argtypes = [PVOID, PVOID, wt.DWORD, PVOID, ctypes.POINTER(PVOID)]
        ole32.CoCreateInstance.restype = HRESULT
        helper = ctypes.c_void_p()
        hr = ole32.CoCreateInstance(ctypes.byref(_CLSID_HELPER), None,
                                    CLSCTX_INPROC_SERVER, ctypes.byref(_IID_HELPER),
                                    ctypes.byref(helper))
        if hr < 0 or not helper.value:
            g32.DeleteObject(hbmp)
            return False
        try:
            vptr = ctypes.cast(ctypes.cast(helper, ctypes.POINTER(ctypes.c_void_p))[0],
                               ctypes.POINTER(ctypes.c_void_p))
            sdi = _SHDRAGIMAGE()
            sdi.sizeDragImage.cx, sdi.sizeDragImage.cy = w, h
            sdi.ptOffset.x, sdi.ptOffset.y = offset
            sdi.hbmpDragImage = hbmp
            sdi.crColorKey = CLR_MAGENTA
            init_bmp = _INIT_FROM_BITMAP(vptr[3])
            return init_bmp(helper, ctypes.byref(sdi), data_ptr) == S_OK
        finally:
            release = ctypes.WINFUNCTYPE(wt.ULONG, PVOID)(vptr[2])
            release(helper)
            g32.DeleteObject(hbmp)
    except Exception:
        return False


def _drag_worker(paths, on_done, on_ui_thread=False):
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
    data = None
    try:
        hr = ole32.OleInitialize(None)
        if hr < 0:  # RPC_E_CHANGED_MODE 等：线程已是 MTA，放弃原生拖放
            return
        try:
            data = _DataObject(paths)
            source = _DropSource()
            # 注册真实文件图标拖影像，否则 Windows 只显示默认小方框光标
            _apply_drag_image(paths, data.com_ptr())
            out = wt.DWORD(0)
            # 后台 STA 线程没有真实鼠标消息流，OLE 拖放循环在首次鼠标消息前
            # 不会推进，需补一条唤醒消息；UI 线程本身就在 WinForms 消息循环中，
            # 不补（lParam=0 的假 WM_MOUSEMOVE 反而会干扰光标位置）。
            if not on_ui_thread:
                ctypes.windll.user32.PostThreadMessageW(
                    kernel32.GetCurrentThreadId(), 0x0200, 0, 0)
            ole32.DoDragDrop(data.ptr(), source.ptr(),
                             DROPEFFECT_COPY | DROPEFFECT_MOVE, ctypes.byref(out))
            effect = out.value
        finally:
            if data is not None:
                data.release()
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


def begin_native_drag(paths, on_done=None, ui_invoke=None):
    """启动原生 CF_HDROP 拖放；同一时刻只允许一个拖拽。

    ui_invoke 为宿主注入的 WinForms UI 线程调度器（form.BeginInvoke）。
    OLE 的 DoDragDrop 必须运行在拥有前台窗口的 STA 线程上：只有该线程能
    SetCapture 接管用户按住的鼠标并把拖动交给外部目标（Outlook/Teams 等）。
    后台线程无法捕获鼠标，拖放会立即结束，因此有 ui_invoke 时务必走 UI 线程；
    离线探针等无 UI 宿主场景退回后台 STA 线程。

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
    try:
        if ui_invoke is not None:
            # 在 WinForms STA UI 线程执行 DoDragDrop，确保能 SetCapture 并接管鼠标
            ui_invoke(lambda: _drag_worker(valid, on_done, on_ui_thread=True))
        else:
            t = threading.Thread(target=_drag_worker, args=(valid, on_done, False), daemon=True)
            t.start()
    except Exception:
        with _LOCK:
            _STATE["active"] = False
        return False
    return True
