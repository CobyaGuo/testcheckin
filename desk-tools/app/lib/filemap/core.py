# -*- coding: utf-8 -*-
"""filemap 纯 Python 文件操作核心：目录扫描与文件动作，不含任何 Qt 依赖。

设计要点（沿用现有 filemap 的成熟口径，独立实现、互不引用）：
- 目录扫描跳过 junction / 符号链接，绝不跟随；
- 删除走系统回收站（Windows SHFileOperationW / Qt / gio），永久删除处理只读；
- 复制/移动/压缩在线程里跑，逐项回报进度，可取消；
- 所有返回值都是可 JSON 序列化的 dict，供 js_api 桥传给前端。
"""
import datetime
import json
import os
import shutil
import stat as stat_mod
import threading
import zipfile

# Windows 文件属性位
_HIDDEN_ATTR = 0x02 | 0x04          # HIDDEN | SYSTEM
_REPARSE_ATTR = 0x400               # REPARSE_POINT


class Cancelled(Exception):
    """用户取消：已完成的动作保留，剩余动作停止。"""


def fmt_size(n):
    if n is None:
        return ""
    if n < 1024:
        return "%d B" % n
    for unit in ("KB", "MB", "GB", "TB"):
        n /= 1024.0
        if n < 1024:
            return "%.1f %s" % (n, unit)
    return "%.1f PB" % n


def mtime_text(ts):
    try:
        return datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
    except (OSError, OverflowError, ValueError):
        return ""


def _is_hidden(path, name):
    if name.startswith(".") and os.name != "nt":
        return True
    if os.name == "nt":
        try:
            attrs = os.stat(path, follow_symlinks=False).st_file_attributes
            if attrs & _HIDDEN_ATTR:
                return True
        except (OSError, AttributeError):
            pass
    return False


def _is_shell_junction(st):
    """Windows 为每个用户文件夹自动生成的 shell junction（My Music /
    My Pictures / My Videos 等）：HIDDEN + SYSTEM + REPARSE 三者同时置位。
    它们不是真实目录、通常不可访问（listdir 会 WinError 5），从用户视角
    等同于「不存在」。无条件过滤，避免展示后被误点开报错。普通隐藏目录
    （仅 HIDDEN）和用户自建的有效 junction（一般不带 H+S）不受影响。
    """
    if os.name != "nt":
        return False
    attrs = getattr(st, "st_file_attributes", 0)
    return (attrs & _HIDDEN_ATTR) == _HIDDEN_ATTR and bool(attrs & _REPARSE_ATTR)


def list_dir(path, show_hidden=False):
    """扫描单层目录 -> dict(ok, path, parent, entries, error)。"""
    path = os.path.abspath(os.path.expanduser(path or "~"))
    result = {"ok": False, "path": path, "parent": os.path.dirname(path),
              "entries": [], "error": ""}
    if not os.path.isdir(path):
        result["error"] = "目录不存在或不可访问：%s" % path
        return result
    entries = []
    try:
        names = os.listdir(path)
    except OSError as exc:
        result["error"] = str(exc)
        return result
    for name in names:
        full = os.path.join(path, name)
        try:
            st = os.stat(full, follow_symlinks=False)
            # Windows shell junction（My Music/Pictures/Videos）本质是打不开的
            # 虚拟链接，用户视为「不存在」，任何开关下都不展示。
            if _is_shell_junction(st):
                continue
            is_dir = stat_mod.S_ISDIR(st.st_mode)
            is_link = stat_mod.S_ISLNK(st.st_mode) or (
                os.name == "nt" and bool(getattr(st, "st_file_attributes", 0) & _REPARSE_ATTR))
            hidden = _is_hidden(full, name)
            if hidden and not show_hidden:
                continue
            ext = "" if is_dir else os.path.splitext(name)[1].lower().lstrip(".")
            entries.append({
                "name": name,
                "path": full,
                "isDir": is_dir,
                "isLink": bool(is_link),
                "hidden": hidden,
                "size": 0 if is_dir else st.st_size,
                "sizeText": "" if is_dir else fmt_size(st.st_size),
                "mtime": st.st_mtime,
                "mtimeText": mtime_text(st.st_mtime),
                "ext": ext,
                "typeText": "文件夹" if is_dir else (ext.upper() + " 文件" if ext else "文件"),
            })
        except OSError:
            continue
    entries.sort(key=lambda e: (not e["isDir"], e["name"].lower()))
    result["ok"] = True
    result["entries"] = entries
    return result


def _volume_label(drive):
    """Windows 下读卷标；失败返回空串。供快捷入口把 C: 显示成「C盘 本地磁盘」。"""
    if os.name != "nt":
        return ""
    try:
        import ctypes
        from ctypes import wintypes
        buf = ctypes.create_unicode_buffer(1024)
        fs = ctypes.create_unicode_buffer(1024)
        flags = wintypes.DWORD()
        maxlen = wintypes.DWORD()
        serial = wintypes.DWORD()
        ok = ctypes.windll.kernel32.GetVolumeInformationW(
            ctypes.c_wchar_p(drive), buf, 1024, ctypes.byref(serial),
            ctypes.byref(maxlen), ctypes.byref(flags), fs, 1024)
        return buf.value if ok else ""
    except Exception:
        return ""


def available_drives():
    """系统当前所有可用盘符：[{name, path, label, kind:'drive'}, ...]。"""
    out = []
    if os.name == "nt":
        import string
        for letter in string.ascii_uppercase:
            drive = letter + ":\\"
            if os.path.isdir(drive):
                out.append({"name": drive, "path": drive,
                            "label": _volume_label(drive), "kind": "drive"})
    return out


def common_places():
    """侧栏快捷位置：盘符 + 用户标准目录，全部按当前系统/用户动态关联。

    用户标准目录通过 expanduser 拼接（非硬编码盘符/用户名），盘符来自实际挂载
    枚举。每项带 kind：drive（磁盘）或 home（用户目录），前端据此给盘符更醒目的图标。
    """
    places = []
    home = os.path.expanduser("~")
    for name, sub in (("桌面", "Desktop"), ("下载", "Downloads"),
                      ("文档", "Documents"), ("图片", "Pictures"),
                      ("音乐", "Music"), ("视频", "Videos")):
        p = os.path.join(home, sub)
        if os.path.isdir(p):
            places.append({"name": name, "path": p, "kind": "home"})
    for d in available_drives():
        label = d["label"]
        # 名称用于 tooltip / aria，展示层会给 drive 加磁盘图标并高亮盘符字母
        d["name"] = (label + " (" + d["path"] + ")") if label else d["path"]
        places.append(d)
    places.append({"name": "主目录", "path": home, "kind": "home"})
    return places


def disk_capacity(path):
    try:
        total, used, free = shutil.disk_usage(path)
        return {"ok": True, "total": total, "used": used, "free": free,
                "totalText": fmt_size(total), "freeText": fmt_size(free)}
    except OSError as exc:
        return {"ok": False, "error": str(exc)}


def unique_dst(dst):
    if not os.path.lexists(dst):
        return dst
    base, ext = os.path.splitext(dst)
    n = 2
    while os.path.lexists("%s (%d)%s" % (base, n, ext)):
        n += 1
    return "%s (%d)%s" % (base, n, ext)


def _force_rmtree(path, is_cancelled=None):
    """处理只读后递归删除；junction / 符号链接只删链接本身，绝不跟随。"""
    def check():
        if is_cancelled is not None and is_cancelled():
            raise Cancelled()

    def remove(p, is_dir):
        try:
            os.chmod(p, stat_mod.S_IWRITE)
        except OSError:
            pass
        os.rmdir(p) if is_dir else os.remove(p)

    check()
    if os.path.isdir(path) and not os.path.islink(path):
        collected = []
        for root, dirs, files in os.walk(path):
            check()
            # 剪掉 junction / symlink
            keep = []
            for d in dirs:
                p = os.path.join(root, d)
                try:
                    st = os.stat(p, follow_symlinks=False)
                    if stat_mod.S_ISLNK(st.st_mode) or (
                            os.name == "nt" and getattr(st, "st_file_attributes", 0) & _REPARSE_ATTR):
                        remove(p, True)   # 只删链接本身
                        continue
                except OSError:
                    pass
                keep.append(d)
            dirs[:] = keep
            collected.append((root, list(dirs), list(files)))
        for root, dirs, files in reversed(collected):
            check()
            for f in files:
                check()
                remove(os.path.join(root, f), False)
            for d in dirs:
                check()
                try:
                    remove(os.path.join(root, d), True)
                except OSError:
                    pass
        check()
        try:
            remove(path, True)
        except OSError:
            pass
    else:
        remove(path, False)


def delete_to_recycle_bin(paths, is_cancelled=None):
    """送入系统回收站；全部成功返回 True。"""
    paths = [p for p in paths if os.path.lexists(p)]
    if not paths:
        return True
    if is_cancelled is not None and is_cancelled():
        return False
    if os.name != "nt":
        ok = True
        for p in paths:
            if is_cancelled is not None and is_cancelled():
                return False
            gio = shutil.which("gio")
            if gio:
                try:
                    rc = shutil_run([gio, "trash", "--", p])
                    if rc == 0:
                        continue
                except Exception:
                    pass
            ok = False
        return ok
    try:
        import ctypes
        from ctypes import wintypes

        class SHFILEOPSTRUCTW(ctypes.Structure):
            _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT),
                        ("pFrom", wintypes.LPCWSTR), ("pTo", wintypes.LPCWSTR),
                        ("fFlags", wintypes.WORD), ("fAnyOperationsAborted", wintypes.BOOL),
                        ("hNameMappings", wintypes.LPVOID), ("lpszProgressTitle", wintypes.LPCWSTR)]

        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        op = SHFILEOPSTRUCTW()
        op.hwnd = None
        op.wFunc = 3                       # FO_DELETE
        op.pFrom = "\0".join(p.replace("/", "\\") for p in paths) + "\0"
        op.pTo = None
        op.fFlags = 0x0064                 # ALLOWUNDO | NOCONFIRMATION | SILENT
        res = shell32.SHFileOperationW(ctypes.byref(op))
        return res == 0 and not op.fAnyOperationsAborted
    except Exception:
        return False


def shutil_run(cmd):
    import subprocess
    return subprocess.run(cmd, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, timeout=30).returncode


def purge_paths(paths, is_cancelled=None):
    """永久删除（不可恢复）。返回 (ok, error)。"""
    errors = []
    for p in paths:
        if is_cancelled is not None and is_cancelled():
            raise Cancelled()
        if not os.path.lexists(p):
            continue
        try:
            _force_rmtree(p, is_cancelled)
        except Cancelled:
            raise
        except Exception as exc:
            errors.append("%s: %s" % (os.path.basename(p), exc))
    return (not errors), "；".join(errors)


def count_items(paths):
    """统计待操作文件数/总字节，供进度条分母。"""
    files = dirs = 0
    total = 0

    def walk(p):
        nonlocal files, dirs, total
        if os.path.islink(p) or (os.name == "nt" and
                getattr(os.stat(p, follow_symlinks=False), "st_file_attributes", 0) & _REPARSE_ATTR):
            files += 1
            return
        if os.path.isdir(p):
            dirs += 1
            for root, dnames, fnames in os.walk(p):
                keep = []
                for d in dnames:
                    fp = os.path.join(root, d)
                    try:
                        st = os.stat(fp, follow_symlinks=False)
                        if stat_mod.S_ISLNK(st.st_mode) or (
                                os.name == "nt" and getattr(st, "st_file_attributes", 0) & _REPARSE_ATTR):
                            files += 1
                            continue
                    except OSError:
                        pass
                    keep.append(d)
                dnames[:] = keep
                dirs += len(keep)
                for f in fnames:
                    files += 1
                    try:
                        total += os.path.getsize(os.path.join(root, f))
                    except OSError:
                        pass
        else:
            files += 1
            try:
                total += os.path.getsize(p)
            except OSError:
                pass

    for p in paths:
        walk(p)
    return {"files": files, "dirs": dirs, "total": total}


def copy_move(paths, dst_dir, mode, progress=None, is_cancelled=None):
    """复制 / 移动到目标目录。progress(done, total, current_path)。"""
    def check():
        if is_cancelled is not None and is_cancelled():
            raise Cancelled()

    stat = count_items(paths)
    total = max(1, stat["files"] + stat["dirs"])
    done = 0
    errors = []
    dst_dir = os.path.abspath(os.path.expanduser(dst_dir))
    os.makedirs(dst_dir, exist_ok=True)
    dst_key = os.path.normcase(dst_dir)
    skipped = []  # 移动时原地放下：保持文件原名与原位置，不做任何改动

    for src in paths:
        check()
        name = os.path.basename(os.path.normpath(src))
        src_abs = os.path.abspath(src)
        src_key = os.path.normcase(src_abs)
        src_parent = os.path.normcase(os.path.dirname(src_abs))
        if src_key == dst_key or (mode == "cut" and src_parent == dst_key):
            # 拖起后放回原目录 = 无操作。若继续走 unique_dst，会先把源文件
            # 复制成 "名字 (2)" 再删源，表现为「原文件被重命名」，属数据损坏。
            skipped.append(name)
            continue
        target = unique_dst(os.path.join(dst_dir, name))
        try:
            if os.path.isdir(src) and not os.path.islink(src):
                shutil.copytree(src, target, symlinks=True, dirs_exist_ok=False)
            else:
                shutil.copy2(src, target, follow_symlinks=False)
            done += 1
            if progress:
                progress(done, total, name)
            if mode == "cut":
                try:
                    if os.path.isdir(src) and not os.path.islink(src):
                        _force_rmtree(src, is_cancelled)
                    else:
                        os.remove(src)
                except Cancelled:
                    raise
                except Exception as exc:
                    errors.append("删除源失败 %s: %s" % (name, exc))
        except Cancelled:
            raise
        except Exception as exc:
            errors.append("%s: %s" % (name, exc))
    return {"ok": not errors, "errors": errors, "skipped": skipped,
            "moved": [os.path.basename(os.path.normpath(p)) for p in paths if os.path.basename(os.path.normpath(p)) not in skipped]}


def md5_file(path, is_cancelled=None):
    import hashlib
    h = hashlib.md5()
    with open(path, "rb") as fh:
        while True:
            if is_cancelled is not None and is_cancelled():
                raise Cancelled()
            chunk = fh.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def zip_paths(paths, dst_zip, progress=None, is_cancelled=None):
    stat = count_items(paths)
    total = max(1, stat["files"] + stat["dirs"])
    done = 0
    with zipfile.ZipFile(dst_zip, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
        for src in paths:
            check = is_cancelled
            if check is not None and check():
                raise Cancelled()
            base = os.path.dirname(os.path.abspath(src)) if len(paths) > 1 else os.path.dirname(os.path.abspath(src))
            if os.path.isdir(src) and not os.path.islink(src):
                for root, dirs, files in os.walk(src):
                    if is_cancelled is not None and is_cancelled():
                        raise Cancelled()
                    for f in files:
                        fp = os.path.join(root, f)
                        arc = os.path.relpath(fp, base)
                        zf.write(fp, arc)
                        done += 1
                        if progress:
                            progress(done, total, f)
            else:
                zf.write(src, os.path.basename(src))
                done += 1
                if progress:
                    progress(done, total, os.path.basename(src))
    return {"ok": True, "path": dst_zip}


def unzip(zip_path, dst_dir, progress=None, is_cancelled=None):
    with zipfile.ZipFile(zip_path) as zf:
        infos = zf.infolist()
        total = max(1, len(infos))
        for i, info in enumerate(infos, 1):
            if is_cancelled is not None and is_cancelled():
                raise Cancelled()
            # 防目录穿越
            target = os.path.abspath(os.path.join(dst_dir, info.filename))
            if not target.startswith(os.path.abspath(dst_dir) + os.sep) and target != os.path.abspath(dst_dir):
                continue
            zf.extract(info, dst_dir)
            if progress:
                progress(i, total, info.filename)
    return {"ok": True, "path": dst_dir}


def open_path(path):
    """用系统默认程序打开（文件）或在资源管理器中定位（目录）。"""
    try:
        if os.name == "nt":
            os.startfile(path)  # noqa: S606
        elif os.name == "darwin":
            shutil_run(["open", path])
        else:
            shutil_run(["xdg-open", path])
        return {"ok": True}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
