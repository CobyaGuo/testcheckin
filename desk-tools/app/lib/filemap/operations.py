# -*- coding: utf-8 -*-
"""文件操作：复制 / 移动 / 删除（回收站）/ 重命名 / 新建，全部本地执行。

大任务在后台线程执行，通过信号回报进度；UI 弹进度框可取消。
删除走系统回收站（Windows SHFileOperation / Qt 平台实现 / gio trash），可恢复。
"""
import os
import shutil
import stat as stat_mod
import string
import threading
import time

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal

try:
    from .fsmodel import reparse_dirs
except ImportError:                       # 顶层 filemap 包（lib 直接入 sys.path）
    from fsmodel import reparse_dirs

# UI 弹窗应能及时答复；应用级模态一旦改成非模态，无超时的 acquire 会永久挂住
# 后台线程（移动任务因此永远不敢删源）。超时一律按「跳过」处理并给出提示。
ASK_WAIT_SECONDS = 180


def disk_capacity(path):
    """统一磁盘容量取数：返回 (total, free, used, pct)；取数失败返回 None。
    光标提示 / 占用条 / 状态栏余量都走这里，不再各写一套 disk_usage 与文案。"""
    import shutil as _sh
    try:
        u = _sh.disk_usage(path)
    except OSError:
        return None
    return (u.total, u.free, u.used, int(u.used * 100 / u.total) if u.total else 0)


def _cleanup_empty_unzip_dir(path):
    """解压失败后只清本次新建且仍为空的目录；非空/用户原有目录一律保留。"""
    try:
        if os.path.isdir(path) and not os.listdir(path):
            os.rmdir(path)
            return True
    except OSError:
        pass
    return False


def _trash_posix(paths, cancelled=None):
    """macOS/Linux 送入回收站：Qt 平台实现优先，失败回退系统命令。

    QFile.moveToTrash 覆盖 macOS Finder 回收站与 freedesktop.org Trash 规范；
    个别 Qt 构建或沙箱下不可用时，Linux 回退 gio trash，macOS 回退移动到
    ~/.Trash。逐项处理，取消后剩余路径不再动。
    """
    import subprocess
    import sys

    from PySide6.QtCore import QFile

    def via_qt(path):
        try:
            return bool(QFile.moveToTrash(path))
        except Exception:
            return False

    def via_system(path):
        if sys.platform == "darwin":
            trash_dir = os.path.join(os.path.expanduser("~"), ".Trash")
            try:
                os.makedirs(trash_dir, exist_ok=True)
                name = os.path.basename(path.rstrip(os.sep))
                shutil.move(path, _unique_dst(os.path.join(trash_dir, name)))
                return True
            except OSError:
                return False
        gio = shutil.which("gio")
        if not gio:
            return False
        try:
            proc = subprocess.run([gio, "trash", "--", path],
                                  stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, timeout=30)
            return proc.returncode == 0
        except Exception:
            return False

    ok = True
    for path in paths:
        if cancelled is not None and cancelled():
            return False
        if not os.path.lexists(path):
            continue
        if not (via_qt(path) or via_system(path)):
            ok = False
    return ok


def delete_to_recycle_bin(paths, cancelled=None):
    """送入系统回收站；失败/取消返回 False。

    cancelled 是可选的"是否已取消"回调：DeleteTask 分批调用本函数，
    每批开始前都查一次，确保"取消"能阻止后续批次真正进入底层删除。
    """
    if not paths:
        return True
    if cancelled is not None and cancelled():
        return False
    if os.name != "nt":
        return _trash_posix(paths, cancelled)
    try:
        import ctypes
        from ctypes import wintypes

        class SHFILEOPSTRUCTW(ctypes.Structure):
            _fields_ = [
                ("hwnd", wintypes.HWND),
                ("wFunc", wintypes.UINT),
                ("pFrom", wintypes.LPCWSTR),
                ("pTo", wintypes.LPCWSTR),
                ("fFlags", wintypes.WORD),
                ("fAnyOperationsAborted", wintypes.BOOL),
                ("hNameMappings", wintypes.LPVOID),
                ("lpszProgressTitle", wintypes.LPCWSTR),
            ]

        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        op = SHFILEOPSTRUCTW()
        op.hwnd = None
        op.wFunc = 3  # FO_DELETE
        op.pFrom = "\0".join(p.replace("/", "\\") for p in paths) + "\0"
        op.pTo = None
        op.fFlags = 0x0064  # FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT
        res = shell32.SHFileOperationW(ctypes.byref(op))
        return res == 0 and not op.fAnyOperationsAborted
    except Exception:
        return False


class _Cancelled(Exception):
    """可取消的底层删除被用户中断（已删部分保留，剩余路径不再处理）。"""


def _force_rmtree(path, cancelled=None):
    """处理只读属性后递归删除（用于移动残留 / 失败兜底）。

    无论 cancelled 是否给定，都走同一套「自顶向下收集并剪枝、自底向上
    删除」实现：junction / 符号链接只删链接本身，绝不跟随。Python 3.14
    下 shutil.rmtree 遇到 junction 会抛错，被吞后顶层 rmdir 仍失败，
    导致移动目标已复制、源却残留且 moved 不发（标签滞留）。
    cancelled 给定时每个文件/目录前检查一次，可真正中止。
    """
    def check():
        if cancelled is not None and cancelled():
            raise _Cancelled()

    def remove(p, is_dir):
        try:
            os.chmod(p, stat_mod.S_IWRITE)
        except OSError:
            pass
        if is_dir:
            os.rmdir(p)
        else:
            os.remove(p)

    check()
    if os.path.isdir(path) and not os.path.islink(path):
        # 先自顶向下收集并剪枝，再自底向上删：junction/符号链接只删链接
        # 本身，绝不跟着走进目标目录删内容。取消时立即停手，剩余原样保留。
        collected = []
        for root, dirs, files in os.walk(path):
            check()
            all_dirs = list(dirs)
            skip = reparse_dirs(root, dirs)
            dirs[:] = [d for d in dirs if d not in skip]
            collected.append((root, all_dirs, list(files)))
        for root, dirs, files in reversed(collected):
            check()
            for f in files:
                check()
                remove(os.path.join(root, f), False)
            for d in dirs:
                check()
                remove(os.path.join(root, d), True)
        check()
        remove(path, True)
    else:
        remove(path, False)


def _same_volume(a, b):
    if os.name == "nt":
        try:
            da, db = os.path.splitdrive(os.path.abspath(a))[0].upper(), \
                os.path.splitdrive(os.path.abspath(b))[0].upper()
            return da == db
        except Exception:
            return False
    return os.stat(a).st_dev == os.stat(b).st_dev


def _unique_dst(dst):
    """目标重名时自动加 (2) (3) …后缀（兼容既有 rename 策略/测试）。"""
    if not os.path.lexists(dst):
        return dst
    base, ext = os.path.splitext(dst)
    n = 2
    while os.path.lexists("%s (%d)%s" % (base, n, ext)):
        n += 1
    return "%s (%d)%s" % (base, n, ext)


def _backup_dst(dst):
    """粘贴备份用：同名生成「名称 copy 1.ext」「名称 copy 2.ext」…

    原文件保留不动；扩展名放在编号后，目录名同样适用。
    """
    if not os.path.lexists(dst):
        return dst
    base, ext = os.path.splitext(dst)
    n = 1
    while os.path.lexists("%s copy %d%s" % (base, n, ext)):
        n += 1
    return "%s copy %d%s" % (base, n, ext)


class OpSignals(QObject):
    started = Signal(int)                 # 总字节数
    progress = Signal(int, int)           # 已完成字节, 总字节
    file_done = Signal(str)               # 单个文件完成
    moved = Signal(str, str)              # 移动/改名完成：旧路径, 新路径（标签路径同步钩子）
    copied = Signal(str, str)             # 复制完成：源, 实际目标（含 backup 改名，撤销用）
    conflict = Signal(str, str, object)   # src, dst, 回调(bool: 覆盖?)
    error = Signal(str, str, object)      # src, 错误文本, 回调(bool: 跳过?)
    status = Signal(str)                  # 阶段提示（如"正在统计文件大小"）
    finished = Signal(bool)               # 是否有错误


class OpTask(QRunnable):
    """后台执行 copy/move。

    mode: "copy" | "move"
    冲突策略: "ask"(信号回调，UI 默认) / "overwrite" / "skip" / "rename"
    / "backup"(粘贴复制同名自动生成 copy N，不弹窗)。
    后三种仅供脚本/测试直接调用（无 UI 弹窗时不能用 ask），保留兼容；
    overwrite_all 从未被任何调用方读取，已移除。
    """

    def __init__(self, srcs, dst_dir, mode, policy="ask"):
        super().__init__()
        self.srcs = srcs
        self.dst_dir = dst_dir
        self.mode = mode
        self.policy = policy
        self._item_sizes = {}
        self.sig = OpSignals()
        self.cancelled = threading.Event()
        self._sem = threading.Semaphore(0)
        self._answer = None
        self._waiting = False

    # ---- 由 UI 线程调用的答复入口 ---------------------------------------
    def answer(self, value):
        if not self._waiting:          # 超时后的迟到答复不能污染下一次询问
            return
        self._waiting = False
        self._answer = value
        self._sem.release()

    def _begin_wait(self):
        """必须在 emit 之前打开答复窗口：同线程直连槽会立即回调。"""
        self._answer = None
        self._waiting = True

    def _wait_answer(self):
        """带超时等待 UI 答复；无人应答时按跳过处理，绝不永久阻塞。"""
        if not self._sem.acquire(timeout=ASK_WAIT_SECONDS):
            self._waiting = False
            self.sig.status.emit("等待答复超时（%d 秒），已按跳过处理" % ASK_WAIT_SECONDS)
            return False
        return bool(self._answer)

    def _ask(self, src, dst):
        """UI 线程提问后阻塞等待；返回 UI 给的布尔值。"""
        self._begin_wait()
        self.sig.conflict.emit(src, dst, self._ask_reply)
        return self._wait_answer()

    def _ask_reply(self, value):
        self.answer(bool(value))

    # ---- 主流程 ----------------------------------------------------------
    def run(self):
        total = 0
        done = 0
        had_error = False
        items = []
        if len(self.srcs) > 1:
            self.sig.status.emit("正在统计文件大小（%d 项）…" % len(self.srcs))
        for s in self.srcs:
            if self.cancelled.is_set():
                break
            try:
                size = 0
                if os.path.isdir(s):
                    for root, dirs, files in os.walk(s):
                        # junction/符号链接必须剪枝：统计阶段同样可能无限递归，
                        # 且与 FsModel 扫描、智能搜索保持同一口径。
                        skip = reparse_dirs(root, dirs)
                        dirs[:] = [d for d in dirs if d not in skip]
                        if self.cancelled.is_set():
                            break
                        for f in files:
                            if self.cancelled.is_set():
                                break
                            try:
                                size += os.path.getsize(os.path.join(root, f))
                            except OSError:
                                pass
                        if self.cancelled.is_set():
                            break
                else:
                    size = os.path.getsize(s)
            except OSError:
                size = 0
            items.append((s, size))
            total += size

        self._item_sizes = dict(items)
        self.sig.started.emit(total)
        for s, size in items:
            if self.cancelled.is_set():
                break
            while True:
                try:
                    done = self._transfer_one(s, done, total)
                    break
                except self.SkipFile:
                    had_error = True
                    break
                except Exception as exc:
                    had_error = True
                    if not self._handle_error(s, str(exc)):
                        break
        self.sig.finished.emit(had_error)

    class _Skip(Exception):
        pass

    SkipFile = _Skip

    def _handle_error(self, src, msg):
        """错误弹窗：返回 True 重试 / False 跳过。"""
        self._begin_wait()
        self.sig.error.emit(src, msg, self._error_reply)
        return self._wait_answer() and not self.cancelled.is_set()

    def _error_reply(self, value):
        self.answer(bool(value))

    def _transfer_one(self, src, done, total):
        name = os.path.basename(src.rstrip("\\/"))
        dst = os.path.join(self.dst_dir, name)
        same_path = os.path.abspath(src) == os.path.abspath(dst)
        # 粘回源目录做备份时 src 与 dst 恰好同名同路径：以前这里直接 return，
        # 备份策略根本走不到下面的 copy N 分支。只有非备份策略才跳过自复制。
        if same_path and not (self.policy == "backup" and self.mode == "copy"):
            return done
        if os.path.lexists(dst):
            if self.policy == "ask":
                if not self._ask(src, dst):
                    self.sig.file_done.emit(src)
                    return done
            elif self.policy == "skip":
                self.sig.file_done.emit(src)
                return done
            elif self.policy == "rename":
                dst = _unique_dst(dst)
            elif self.policy == "backup" and self.mode == "copy":
                dst = _backup_dst(dst)
        # 同盘移动直接 rename，秒级完成；只有目标不存在时才走快路径，
        # 避免覆盖语义与冲突对话被打乱。跨盘/权限/占用失败则照旧复制+删源。
        if self.mode == "move" and not os.path.lexists(dst):
            try:
                # os.replace 不会自动建父目录；先确保目标目录存在，否则
                # 快路径会因 FileNotFoundError 悄悄退回复制整棵目录。
                os.makedirs(self.dst_dir, exist_ok=True)
                if _same_volume(src, dst):
                    os.replace(src, dst)
                    self.sig.moved.emit(src, dst)
                    return done + self._item_sizes.get(src, 0)
            except OSError:
                pass
        if os.path.isdir(src) and not os.path.islink(src):
            done = self._copy_tree(src, dst, done, total, delete_after=(self.mode == "move"))
            if self.mode == "move" and os.path.isdir(dst) and not os.path.exists(src):
                self.sig.moved.emit(src, dst)
            elif self.mode == "copy" and os.path.isdir(dst):
                # 目录落盘成功：记录实际目标（backup 改名后的 copy N 路径）
                self.sig.copied.emit(src, dst)
            return done
        # 单文件
        tmp = dst + ".part"
        if os.path.isdir(dst):
            dst = _unique_dst(os.path.join(dst, name))
            tmp = dst + ".part"
        try:
            self._copy_file(src, tmp, done, total)
        except Exception:
            # _copy_file 取消时会尝试自清；若 Windows 因句柄未释放而失败，
            # 这里在异常离开顶层路径前再兜底一次，绝不留 .part 垃圾。
            try:
                if os.path.lexists(tmp):
                    os.remove(tmp)
            except OSError:
                pass
            raise
        if os.path.lexists(dst):
            _force_rmtree(dst)
        os.replace(tmp, dst)
        if self.mode == "move":
            os.remove(src)
            self.sig.moved.emit(src, dst)
        else:
            # 单文件复制落盘成功：记录实际目标供撤销（backup 改名由 dst 携带）
            self.sig.copied.emit(src, dst)
        return done + os.path.getsize(dst) if os.path.isfile(dst) else done

    def _copy_tree(self, src, dst, done, total, delete_after=False):
        """两阶段移动：先完整复制并校验，全部成功才删源。

        旧实现在 os.walk(topdown=True) 的第一层就把 dirs 整表 _force_rmtree，
        子目录内容从未被复制、源却永久丢失（与是否跨盘无关）。现在复制阶段
        绝不碰源；仅在未取消、无失败、大小校验全部通过时一次性删源。
        """
        # 最后一道防线：目标落在源目录内部时，os.walk 的惰性生成器会把刚
        # makedirs 出来的目录继续遍历，形成 A/sub/A/sub/A/... 无限递归。
        # UI 的 drop_paths/paste_into_pane 已拦截 copy/move，这里防止其它调用方
        # （脚本/未来入口）绕过；拒绝时不创建任何目录，源树保持原样。
        src_real = os.path.realpath(src)
        dst_real = os.path.realpath(dst)
        if dst_real.startswith(src_real.rstrip(os.sep) + os.sep):
            self.sig.status.emit("已跳过：目标位于源目录内部，避免无限递归")
            return done
        os.makedirs(dst, exist_ok=True)
        failed = []

        def copy_one(s, t):
            nonlocal done
            tmp = t + ".part"
            try:
                done = self._copy_file(s, tmp, done, total)
                if os.path.lexists(t):
                    os.chmod(t, stat_mod.S_IWRITE)
                    os.remove(t)
                os.replace(tmp, t)
                # 与资源管理器行为一致：保留源文件的修改时间与权限位。
                # 某些网络盘不支持完整属性，保留失败不能让整次复制失败。
                try:
                    shutil.copystat(s, t)
                except OSError:
                    pass
                # 最低成本完整性校验：目标字节数必须与源一致。
                ok = False
                try:
                    ok = os.path.getsize(t) == os.path.getsize(s)
                except OSError:
                    pass
                if not ok:
                    try:
                        os.remove(t)          # 坏副本不留，源保持原样
                    except OSError:
                        pass
                    raise OSError("复制后大小校验失败")
            except Exception:
                try:
                    if os.path.lexists(tmp):
                        os.remove(tmp)
                except OSError:
                    pass
                raise

        for root, dirs, files in os.walk(src):
            if self.cancelled.is_set():
                return done
            # 与统计/搜索同口径：junction 不作为下一层递归，避免把链接目标
            # （可能是祖先目录）当成源内容复制进目标、甚至无限展开。
            skip = reparse_dirs(root, dirs)
            dirs[:] = [d for d in dirs if d not in skip]
            rel = os.path.relpath(root, src)
            troot = os.path.join(dst, rel) if rel != "." else dst
            for d in dirs:
                if self.cancelled.is_set():
                    return done
                os.makedirs(os.path.join(troot, d), exist_ok=True)
            for f in files:
                if self.cancelled.is_set():
                    return done
                s = os.path.join(root, f)
                t = os.path.join(troot, f)
                try:
                    copy_one(s, t)
                except self.SkipFile:
                    return done               # 用户取消：_copy_file 已清临时文件
                except Exception as exc:
                    failed.append(s)
                    if self._handle_error(s, str(exc)):
                        try:
                            copy_one(s, t)
                            failed.remove(s)
                        except self.SkipFile:
                            return done
                        except Exception as exc2:
                            # 用户点了「重试」却再失败：不能静默，否则只有末尾
                            # 汇总而不知道是哪个文件、为什么没复制过去。
                            self.sig.status.emit("重试仍失败，已跳过：%s（%s）" % (
                                os.path.basename(s), exc2))

        # 任何失败或取消都保留整棵源树，绝不进入删除阶段。
        if delete_after and failed:
            self.sig.status.emit("有 %d 个文件未复制成功，已保留源目录" % len(failed))
        if delete_after and not failed and not self.cancelled.is_set():
            try:
                # 与取消分支共用逐项收集+剪枝实现：junction 只删链接本身，
                # 否则 shutil.rmtree 抛错被吞、顶层 rmdir 失败，源目录残留
                # 且外层不发 moved，标签指向的旧路径永久滞留。
                _force_rmtree(src, cancelled=lambda: self.cancelled.is_set())
            except (_Cancelled, OSError) as exc:
                self.sig.status.emit("已复制完成，但源目录删除失败（请手动清理）：%s · %s" % (
                    src, exc))
        return done

    def _copy_file(self, src, dst, done, total):
        CHUNK = 1024 * 512
        fsrc = open(src, "rb")
        try:
            fdst = open(dst, "wb")
        except Exception:
            fsrc.close()
            raise
        try:
            while True:
                if self.cancelled.is_set():
                    raise self.SkipFile()
                buf = fsrc.read(CHUNK)
                if not buf:
                    break
                fdst.write(buf)
                done += len(buf)
                self.sig.progress.emit(done, total)
        finally:
            # 必须先关句柄再删临时文件：Windows 上开着句柄 remove 会失败，
            # 旧实现在 with 内 os.remove 正是 .part 残留的根因。
            try:
                fdst.close()
            finally:
                fsrc.close()
                if self.cancelled.is_set() and os.path.lexists(dst):
                    try:
                        os.remove(dst)
                    except OSError:
                        pass
        return done


class RenameTask(QRunnable):
    """后台批量重命名：大量文件时避免 UI 线程逐个 os.rename 卡死。

    出错时按 UI 答复决定「重试 / 跳过」；无人应答（脚本直跑）一律跳过，
    且最多重试 MAX_ATTEMPTS-1 次，避免连点重试形成死循环。
    """

    MAX_ATTEMPTS = 4

    def __init__(self, jobs):
        super().__init__()
        self.jobs = list(jobs)      # [(src, dst, display_name), ...]
        self.cancelled = threading.Event()
        self.sig = OpSignals()
        self._ask_enabled = False   # UI 接上 on_error 后才询问，避免无监听时久等
        self._reply = threading.Event()
        self._retry = False

    def set_interactive(self, enabled=True):
        """UI 接上错误回调后打开询问；脚本/测试直跑时保持默认跳过。"""
        self._ask_enabled = bool(enabled)

    def error_reply(self, retry):
        """UI 线程回调：True 重试本次改名，False 跳过。"""
        self._retry = bool(retry)
        self._reply.set()

    def _ask_error(self, name, msg):
        self._retry = False
        self._reply.clear()
        self.sig.error.emit(name, msg, self.error_reply)
        if self._reply.is_set():       # 同线程直连槽已给出答复（脚本/测试）
            return self._retry and not self.cancelled.is_set()
        if not self._ask_enabled:      # 无 UI 监听：按跳过处理，绝不空等
            self.sig.status.emit("跳过失败项：%s（%s）" % (name, msg))
            return False
        if not self._reply.wait(ASK_WAIT_SECONDS):
            self.sig.status.emit("等待答复超时（%d 秒），已按跳过处理：%s"
                                 % (ASK_WAIT_SECONDS, name))
            return False
        return self._retry and not self.cancelled.is_set()

    @staticmethod
    def _rename_one(src, dst, i):
        if os.name == "nt" and os.path.normcase(src) == os.path.normcase(dst):
            # Windows 大小写不敏感：直接 rename 到自身大小写变体
            # 可能被判为"目标已存在"。经临时名两步改名确保落盘。
            tmp = "%s.__case_%d__" % (dst, int(time.time() * 1000000) + i)
            os.rename(src, tmp)
            os.rename(tmp, dst)
        else:
            os.rename(src, dst)

    def run(self):
        had_error = False
        total = len(self.jobs)
        try:
            self.sig.started.emit(total)
            for i, (src, dst, name) in enumerate(self.jobs, 1):
                if self.cancelled.is_set():
                    break
                attempts = 0
                while True:
                    try:
                        self._rename_one(src, dst, i)
                        self.sig.file_done.emit(name)
                        self.sig.moved.emit(src, dst)
                        break
                    except OSError as exc:
                        had_error = True
                        attempts += 1
                        if attempts >= self.MAX_ATTEMPTS or not self._ask_error(name, str(exc)):
                            break
                self.sig.progress.emit(i, total)
        except Exception as exc:
            had_error = True
            self.sig.error.emit("", str(exc), self.error_reply)
        finally:
            self.sig.finished.emit(had_error)


class DeleteTask(QRunnable):
    """后台删除到回收站：SHFileOperationW 可能长时间阻塞，绝不能在 UI 线程调用。"""

    def __init__(self, paths):
        super().__init__()
        self.paths = list(paths)
        self.cancelled = threading.Event()
        self.sig = OpSignals()

    def run(self):
        had_error = False
        total = len(self.paths)
        try:
            self.sig.started.emit(total)
            if self.cancelled.is_set():
                self.sig.status.emit("已取消删除，未处理任何文件")
                self.sig.finished.emit(False)
                return
            # 分批：每批之间都能响应取消；旧实现把全部路径一次性交给
            # SHFileOperationW，取消 Event 置位后底层仍会把整批删完。
            batch = 16
            done = 0
            for start in range(0, total, batch):
                if self.cancelled.is_set():
                    break
                group = self.paths[start:start + batch]
                # 每批都把「是否已取消」交给底层逐项检查：分批检查只能挡住
                # 下一批，SHFileOperationW 阻塞期间用户取消必须能即时生效。
                ok = delete_to_recycle_bin(
                    group, cancelled=lambda: self.cancelled.is_set())
                if not ok:
                    if self.cancelled.is_set():
                        break
                    had_error = True
                    src = group[0] if group else ""
                    self.sig.error.emit(src, "回收站操作失败（非 Windows 或权限不足）",
                                        lambda _reply: None)
                    continue
                for p in group:
                    done += 1
                    self.sig.progress.emit(done, total)
                    self.sig.file_done.emit(p)
            if self.cancelled.is_set():
                self.sig.status.emit("已取消删除，剩余项目未处理")
        except Exception as exc:
            had_error = True
            self.sig.error.emit(self.paths[0] if self.paths else "", str(exc),
                                lambda _reply: None)
        finally:
            self.sig.finished.emit(had_error)


def purge_paths(paths, ok_paths=None, cancelled=None):
    """永久删除（不进回收站，不可恢复）。返回 (成功数, 错误列表)。

    ok_paths 为可选出参，按真实成功顺序回填路径；PurgeTask 用它报进度，
    否则中间项失败时「前 done 个」会与真正成功的路径错位。

    cancelled 为可选的"是否已取消"回调：逐项、逐文件检查，真正中止底层
    删除；取消时已经删掉的条目不回滚，剩余条目一律不再处理。

    危险路径守卫：拒绝删除盘符根/用户主目录，避免 Shift+Delete 误操作
    把整个工作目录抹掉。单个条目失败不影响其余项。
    """
    ok_count, errors = 0, []
    protected = {os.path.normcase(os.path.abspath(p))
                 for p in (os.path.expanduser("~"), os.path.abspath(os.sep))}
    if os.name == "nt":
        for letter in string.ascii_uppercase:
            protected.add(os.path.normcase(letter + ":\\"))
    for p in paths:
        if cancelled is not None and cancelled():
            break
        try:
            ap = os.path.normcase(os.path.abspath(p))
            if ap in protected:
                errors.append((p, "受保护的系统目录，拒绝永久删除"))
                continue
            if not os.path.lexists(p):
                errors.append((p, "路径不存在"))
                continue
            _force_rmtree(p, cancelled=cancelled)
            ok_count += 1
            if ok_paths is not None:
                ok_paths.append(p)
        except _Cancelled:
            break
        except Exception as exc:
            errors.append((p, str(exc)))
    return ok_count, errors


class PurgeTask(QRunnable):
    """后台永久删除：大目录 shutil.rmtree 可能耗时，绝不能占 UI 线程。"""

    def __init__(self, paths):
        super().__init__()
        self.paths = list(paths)
        self.cancelled = threading.Event()
        self.sig = OpSignals()

    def run(self):
        had_error = False
        total = len(self.paths)
        try:
            self.sig.started.emit(total)
            if self.cancelled.is_set():
                self.sig.finished.emit(False)
                return
            ok_paths = []
            done, errors = purge_paths(
                self.paths, ok_paths,
                cancelled=lambda: self.cancelled.is_set())
            if self.cancelled.is_set():
                self.sig.status.emit("已取消永久删除，剩余项目未处理")
            for src, msg in errors:
                had_error = True
                self.sig.error.emit(src, msg, lambda _reply: None)
            for i, p in enumerate(ok_paths, 1):
                self.sig.progress.emit(i, total)
                self.sig.file_done.emit(p)
        except Exception as exc:
            had_error = True
            self.sig.error.emit(self.paths[0] if self.paths else "", str(exc),
                                lambda _reply: None)
        finally:
            self.sig.finished.emit(had_error)


class OpQueue(QObject):
    """操作队列：跟踪全部后台任务，供操作队列栏显示（FC 的 Operations queue bar）。"""
    changed = Signal()

    def __init__(self):
        super().__init__()
        self.items = []   # {desc, task, status, percent, cur}

    def add(self, task, desc):
        it = {"desc": desc, "task": task, "status": "运行中", "percent": 0, "cur": ""}
        self.items.append(it)
        if len(self.items) > 50:
            self.items.pop(0)
        task.sig.progress.connect(
            lambda d, tot, it=it: self._upd(it, int(d * 100 / tot) if tot else 100))
        task.sig.file_done.connect(lambda p, it=it: self._setcur(it, p))
        task.sig.finished.connect(lambda e, it=it: self._fin(it, e))
        self.changed.emit()

    def _upd(self, it, percent):
        it["percent"] = percent
        self.changed.emit()

    def _setcur(self, it, cur):
        it["cur"] = cur
        self.changed.emit()

    def _fin(self, it, err):
        it["status"] = "完成（有错误）" if err else "完成"
        it["percent"] = 100
        self.changed.emit()


class OpRunner:
    """UI 侧封装：创建任务、连接进度弹窗、提交线程池。"""

    def __init__(self, widget, queue=None):
        self.widget = widget
        self.queue = queue
        self.tasks = []     # 存活的后台任务，窗口关闭时统一取消

    def _track(self, task):
        self.tasks.append(task)
        return task

    def cancel_all(self, budget=1.5):
        """关闭窗口：置取消、释放等待答复、有限等待任务收尾。

        覆盖/重试询问原本最多等 ASK_WAIT_SECONDS（180 秒），若不主动
        释放信号量，关窗就会长时间卡住；等待预算有上限，绝不为慢盘
        无限拖延退出。
        """
        tasks = list(self.tasks)
        self.tasks.clear()
        for task in tasks:
            task.cancelled.set()
            answer = getattr(task, "answer", None)
            if callable(answer):
                task._waiting = True     # 即使询问帧还没 emit 完也放行
                answer(False)
        waits = []
        for task in tasks:
            sig = getattr(task, "sig", None)
            if sig is None or not hasattr(sig, "finished"):
                continue
            done = threading.Event()
            sig.finished.connect(lambda *_: done.set())
            waits.append(done)
        if not waits:
            return
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance()
        deadline = time.monotonic() + budget
        while waits and time.monotonic() < deadline:
            if app is not None:
                app.processEvents()
            for done in list(waits):
                if done.is_set():
                    waits.remove(done)
            if waits:
                time.sleep(0.01)
        if app is not None:
            app.processEvents()

    def run_copy(self, srcs, dst_dir, mode="copy", moved_cb=None, policy=None,
                 copied_cb=None, moved_collect=None):
        task = self._track(OpTask(srcs, dst_dir, mode,
                                  policy=policy or "ask"))
        if moved_cb is not None:
            task.sig.moved.connect(moved_cb)
        # 撤销记录用的收集回调必须在任务启动前接好（run_copy 内部会 start）。
        if copied_cb is not None and hasattr(task.sig, "copied"):
            task.sig.copied.connect(copied_cb)
        if moved_collect is not None:
            task.sig.moved.connect(
                lambda old, new: moved_collect.append((old, new)))
        if self.queue is not None:
            self.queue.add(task, "%s %d 项 → %s"
                           % ("复制" if mode == "copy" else "移动", len(srcs), dst_dir))
        self._run_with_dialog(task, "复制文件" if mode == "copy" else "移动文件")
        return task

    def run_delete(self, paths):
        task = self._track(DeleteTask(paths))
        if self.queue is not None:
            self.queue.add(task, "删除到回收站 %d 项" % len(paths))
        self._run_with_dialog(task, "删除到回收站")
        return task

    def run_purge(self, paths):
        """永久删除（Shift+Delete）：不可恢复，UI 侧须先二次确认。"""
        task = self._track(PurgeTask(paths))
        if self.queue is not None:
            self.queue.add(task, "永久删除 %d 项" % len(paths))
        self._run_with_dialog(task, "永久删除")
        return task

    def run_zip(self, srcs, zip_path, allow_overwrite=None):
        """allow_overwrite: None 走 sig.conflict 二次确认；True/False 供脚本直接指定。"""
        task = self._track(ZipTask("compress", srcs, zip_path,
                                   allow_overwrite=allow_overwrite))
        if self.queue is not None:
            self.queue.add(task, "压缩 %d 项 → %s" % (len(srcs), zip_path))
        self._run_with_dialog(task, "压缩 ZIP")
        return task

    def run_unzip(self, zip_path, dst_dir):
        task = self._track(ZipTask("extract", [zip_path], dst_dir))
        if self.queue is not None:
            self.queue.add(task, "解压 %s → %s" % (zip_path, dst_dir))
        self._run_with_dialog(task, "解压 ZIP")
        return task

    def _run_with_dialog(self, task, title):
        """非模态进度对话框：后台执行期间可继续操作面板，队列栏同步显示。"""
        from .progress import ProgressDialog
        dlg = ProgressDialog(self.widget, task, title=title)
        task.sig.started.connect(dlg.set_total)
        task.sig.progress.connect(dlg.set_progress)
        task.sig.file_done.connect(dlg.add_log)
        task.sig.error.connect(dlg.on_error)
        task.sig.status.connect(dlg.set_status)
        task.sig.conflict.connect(dlg.on_conflict)
        task.sig.finished.connect(dlg.on_finished)
        task.sig.finished.connect(dlg.close)
        dlg.show()
        QThreadPool.globalInstance().start(task)


class ZipTask(QRunnable):
    """后台 ZIP 压缩（compress）或解压（extract），信号接口与 OpTask 一致。"""

    def __init__(self, mode, srcs, target, allow_overwrite=None):
        """compress: srcs 为待压缩路径列表, target 为目标 zip 路径。
        extract: srcs 为 [zip 路径], target 为解压目的目录。
        allow_overwrite: None 时通过 sig.conflict 问 UI（默认）；显式 bool 供脚本/测试使用。"""
        super().__init__()
        self.mode = mode
        self.srcs = srcs
        self.target = target
        self.allow_overwrite = allow_overwrite
        self.sig = OpSignals()
        self.cancelled = threading.Event()
        self._sem = threading.Semaphore(0)
        self._answer = None
        self._waiting = False

    # ---- 由 UI 线程调用的答复入口（与 OpTask 同约定） -------------------
    def answer(self, value):
        if not self._waiting:          # 超时后的迟到答复不能污染下一次询问
            return
        self._waiting = False
        self._answer = value
        self._sem.release()

    def _begin_wait(self):
        """必须在 emit 之前打开答复窗口：同线程直连槽会立即回调。"""
        self._answer = None
        self._waiting = True

    def _wait_answer(self):
        """带超时等待 UI 答复；无人应答按「不覆盖」处理，绝不永久阻塞。"""
        if not self._sem.acquire(timeout=ASK_WAIT_SECONDS):
            self._waiting = False
            self.sig.status.emit("等待答复超时（%d 秒），已按不覆盖处理" % ASK_WAIT_SECONDS)
            return False
        return bool(self._answer)

    def _ask_overwrite(self):
        """覆盖已存在 ZIP 前二次确认；信号签名与 OpTask._ask 一致。"""
        self._begin_wait()
        self.sig.conflict.emit("", self.target, self._ask_reply)
        return self._wait_answer() and not self.cancelled.is_set()

    def _ask_reply(self, value):
        self.answer(bool(value))

    def run(self):
        import zipfile
        had_error = False
        try:
            if self.mode == "compress":
                # 覆盖已存在 ZIP 是破坏性操作：默认发 sig.conflict 让 UI 二次确认，
                # 答复走 reply_cb(bool)（与 OpTask 一致）；无人应答按「不覆盖」。
                if os.path.lexists(self.target):
                    overwrite = (self._ask_overwrite() if self.allow_overwrite is None
                                 else bool(self.allow_overwrite))
                    if not overwrite:
                        self.sig.status.emit("已跳过压缩：目标已存在，未覆盖 %s" % self.target)
                        self.sig.finished.emit(False)
                        return
                items = []
                for s in self.srcs:
                    if self.cancelled.is_set():
                        break
                    if os.path.isdir(s):
                        for root, dirs, files in os.walk(s):
                            if self.cancelled.is_set():
                                break
                            skip = reparse_dirs(root, dirs)
                            dirs[:] = [d for d in dirs if d not in skip]
                            rel = os.path.relpath(root, os.path.dirname(s))
                            for f in files:
                                if self.cancelled.is_set():
                                    break
                                p = os.path.join(root, f)
                                try:
                                    items.append((p, os.path.join(rel, f)))
                                except OSError:
                                    pass
                    else:
                        items.append((s, os.path.basename(s)))
                total = sum((os.path.getsize(p) for p, _ in items
                             if os.path.isfile(p)), 0)
                # 残留 .part 只可能是上次崩溃/取消的半成品：先清掉再写，不在
                # 未知内容上续写；清理失败则整体失败，绝不触碰最终 target。
                part = self.target + ".part"
                if os.path.lexists(part):
                    try:
                        os.remove(part)
                    except OSError as exc:
                        had_error = True
                        self.sig.error.emit(part, "清理残留临时文件失败：%s" % exc,
                                            lambda _reply: None)
                        self.sig.finished.emit(True)
                        return
                self.sig.started.emit(total)
                done = 0
                committed = False
                try:
                    # 同目录临时文件 → os.replace 原子提交，与 common/atomic.py
                    # 的落盘约定一致；ZIP 是二进制流，临时路径由本任务显式给定
                    # 为 target + ".part"，不重复造 mkstemp/fsync 轮子。
                    with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as zf:
                        for p, arc in items:
                            if self.cancelled.is_set():
                                break
                            try:
                                zf.write(p, arc)
                                done += os.path.getsize(p) if os.path.isfile(p) else 0
                                self.sig.progress.emit(done, total)
                                self.sig.file_done.emit(p)
                            except OSError as exc:
                                had_error = True
                                self.sig.error.emit(p, str(exc), lambda _reply: None)
                    if not self.cancelled.is_set():
                        os.replace(part, self.target)   # 原子提交；失败时 target 原样保留
                        committed = True
                finally:
                    # 取消/失败只清理 .part；最终 target 仅由 os.replace 决定。
                    if not committed:
                        try:
                            if os.path.lexists(part):
                                os.remove(part)
                        except OSError:
                            pass
                if self.cancelled.is_set():
                    had_error = True
                    self.sig.status.emit("已取消压缩，未完成的临时文件已删除；原目标未改动")
            else:
                root = os.path.realpath(self.target)
                pre_existed = os.path.lexists(root)
                os.makedirs(root, exist_ok=True)
                created_root = not pre_existed
                failed = False
                try:
                    with zipfile.ZipFile(self.srcs[0]) as zf:
                        infos = zf.infolist()
                        total = sum(i.file_size for i in infos)
                        self.sig.started.emit(total)
                        done = 0
                        for info in infos:
                            if self.cancelled.is_set():
                                break
                            try:
                                name = info.filename
                                # Zip Slip：条目名可能是 ../../evil.txt 或绝对路径。
                                # realpath 展开后必须仍落在目标目录内；压缩包内的
                                # 符号链接同样拒绝，避免后续条目借链接越界写入。
                                dst = os.path.realpath(os.path.join(root, name))
                                try:
                                    inside = os.path.commonpath([root, dst]) == root
                                except ValueError:      # 不同盘符，commonpath 会抛
                                    inside = False
                                if not name or not inside:
                                    raise OSError("非法条目路径，已跳过：%s" % name)
                                if stat_mod.S_ISLNK(info.external_attr >> 16):
                                    raise OSError("不支持压缩包内的符号链接：%s" % name)
                                # 目录条目不能 open(dst, "wb")，否则每个 dir/ 都
                                # 报一次 PermissionError，把正常压缩包误判成有错。
                                if info.is_dir() or name.endswith("/"):
                                    os.makedirs(dst, exist_ok=True)
                                    continue
                                os.makedirs(os.path.dirname(dst) or root, exist_ok=True)
                                with zf.open(info) as fsrc, open(dst, "wb") as fdst:
                                    shutil.copyfileobj(fsrc, fdst)
                                done += info.file_size
                                self.sig.progress.emit(done, total)
                                self.sig.file_done.emit(info.filename)
                            except Exception as exc:
                                had_error = True
                                self.sig.error.emit(info.filename, str(exc), lambda _reply: None)
                    if self.cancelled.is_set():
                        had_error = True
                        self.sig.status.emit("已取消解压，目标目录可能只含部分文件")
                except Exception:
                    # 外层 except 还没来得及置 had_error，先标记失败再重抛，
                    # 保证 finally 里的清理能覆盖 zip 打不开等早期异常。
                    failed = True
                    raise
                finally:
                    # 失败/取消只清本任务新建且仍为空的目录；用户原有目录（同名
                    # 避让前就存在）与非空目录一律保留。清理责任在数据层，所有
                    # run_unzip 调用方（含 UI unpack_here）都受益。
                    if created_root and (failed or had_error):
                        _cleanup_empty_unzip_dir(root)
        except Exception as exc:
            had_error = True
            self.sig.error.emit(self.target, str(exc), lambda _reply: None)
        self.sig.finished.emit(had_error)


class Md5Task(QRunnable):
    """后台计算一组文件的 MD5，逐个回报。"""

    class Sig(QObject):
        one = Signal(str, str)      # path, md5 或 "错误: …"
        finished = Signal()

    def __init__(self, paths):
        super().__init__()
        self.paths = paths
        self.sig = self.Sig()
        self.cancelled = threading.Event()

    def run(self):
        for p in self.paths:
            if self.cancelled.is_set():
                break
            digest = md5_file(p, cancelled=lambda: self.cancelled.is_set())
            if digest is None:
                break                  # 读到一半取消：不回报半截哈希
            self.sig.one.emit(p, digest)
        self.sig.finished.emit()


def md5_file(path, cancelled=None):
    """逐块摘要；cancelled 为真时立即返回 None（不发半成品）。"""
    import hashlib
    try:
        h = hashlib.md5()
        with open(path, "rb") as f:
            while True:
                if cancelled is not None and cancelled():
                    return None
                chunk = f.read(1024 * 1024)
                if not chunk:
                    break
                h.update(chunk)
        if cancelled is not None and cancelled():
            return None
        return h.hexdigest()
    except OSError as exc:
        return "错误：%s" % exc
