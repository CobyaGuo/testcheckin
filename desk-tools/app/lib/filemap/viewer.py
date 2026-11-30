# -*- coding: utf-8 -*-
"""快速查看器（F3：文本/图片）与文件搜索对话框。"""
import locale
import os
import threading

import time

from PySide6.QtCore import QObject, Qt, QRunnable, QThreadPool, Signal
from PySide6.QtGui import QImage, QPixmap, QTextCursor
from PySide6.QtWidgets import (QCompleter, QDialog, QHBoxLayout, QLabel, QLineEdit,
                               QPlainTextEdit, QPushButton, QTreeWidget,
                               QStackedWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

TEXT_MAX = 4 * 1024 * 1024        # 文本预览上限 4MB
IMG_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".ico", ".svg"}


class ImageReadSignals(QObject):
    done = Signal(str, int, object)  # path, epoch, QImage（空图表示读取/解码失败）


class ImageReadTask(QRunnable):
    """后台读取+缩放图片预览：QImage 可在工作线程解码，UI 线程只转 QPixmap。

    大尺寸 TIFF/PSD 的解码与缩放都在线程池完成；epoch 与 cancelled 双重到期，
    关闭窗口/切换条目后排队信号不会打到已销毁的预览控件。
    """

    def __init__(self, path, epoch, max_side=780):
        super().__init__()
        self.path = path
        self.epoch = epoch
        self.max_side = max_side
        self.cancelled = threading.Event()
        self.sig = ImageReadSignals()

    def run(self):
        if self.cancelled.is_set():
            return
        img = QImage()
        try:
            img = QImage(self.path)
            if self.cancelled.is_set():
                return
            if not img.isNull() and max(img.width(), img.height()) > self.max_side:
                img = img.scaled(self.max_side, self.max_side, Qt.KeepAspectRatio,
                                 Qt.SmoothTransformation)
        except Exception:
            img = QImage()
        if not self.cancelled.is_set():
            self.sig.done.emit(self.path, self.epoch, img)


class TextReadSignals(QObject):
    done = Signal(str, str)          # path, text（错误文本也走这里）


class TextReadTask(QRunnable):
    """后台读取文本预览，避免 UI 线程被 256KB~4MB 读取阻塞。"""

    def __init__(self, path, limit):
        super().__init__()
        self.path = path
        self.limit = limit
        self.cancelled = threading.Event()
        self.sig = TextReadSignals()

    def run(self):
        try:
            with open(self.path, "rb") as f:
                data = f.read(self.limit + 1)
            if self.cancelled.is_set():
                return
            if len(data) > self.limit:
                text = (_decode_preview(data[:self.limit])
                        + "\n\n— 文件过大已截断（仅显示前 %s）—" % _fmt_size(self.limit))
            else:
                text = _decode_preview(data)
        except (OSError, ValueError) as exc:
            text = "无法读取：%s" % exc
        if not self.cancelled.is_set():
            self.sig.done.emit(self.path, text)


def _decode_preview(data):
    """文本预览解码：UTF-8 优先，失败回退本地编码/GBK（中文 Windows 常见）。"""
    for enc in ("utf-8-sig", locale.getpreferredencoding(False), "gbk"):
        if not enc:
            continue
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            pass
    return data.decode("utf-8", "replace")


def _fmt_size(n):
    return "%dMB" % (n // 1048576) if n >= 1048576 else "%dKB" % (n // 1024)


class ViewerDialog(QDialog):
    """只读快速查看：图片直接显示，文本截断提示。"""

    def __init__(self, path, parent=None):
        super().__init__(parent)
        self.setWindowTitle("查看 — " + os.path.basename(path))
        self.resize(820, 620)
        v = QVBoxLayout(self)
        v.setContentsMargins(8, 8, 8, 8)

        ext = os.path.splitext(path)[1].lower()
        if ext in IMG_EXTS:
            lab = QLabel("正在加载图片…")
            lab.setAlignment(Qt.AlignCenter)
            v.addWidget(lab)
            # 不在 UI 线程同步解码大尺寸 TIFF/PSD：读取+缩放走后台。
            self._image_task = ImageReadTask(path, 0, max_side=780)
            self._image_task.sig.done.connect(
                lambda p, _e, img, l=lab: self._on_image_done(l, p, img))
            QThreadPool.globalInstance().start(self._image_task)
        else:
            edit = QPlainTextEdit()
            edit.setObjectName("viewerText")
            edit.setReadOnly(True)
            edit.setLineWrapMode(QPlainTextEdit.NoWrap)
            edit.setPlainText("正在读取…")
            v.addWidget(edit)
            self._read_task = TextReadTask(path, TEXT_MAX)   # 持有引用防止被 GC
            self._read_task.sig.done.connect(lambda _p, text, e=edit: (
                e.setPlainText(text), e.moveCursor(QTextCursor.Start)))
            QThreadPool.globalInstance().start(self._read_task)

        btn = QPushButton("关闭 (Esc)")
        btn.clicked.connect(self.accept)
        h = QHBoxLayout()
        h.addStretch(1)
        h.addWidget(btn)
        v.addLayout(h)

    def _on_image_done(self, lab, path, img):
        """后台图片就绪：UI 线程只做 QPixmap 转换，不再同步解码。"""
        if img.isNull():
            lab.setText("无法加载图片：" + path)
        else:
            lab.setPixmap(QPixmap.fromImage(img))

    def closeEvent(self, event):
        # 关闭后后台任务若还在跑，排队的 done 信号会打到已销毁的预览控件；
        # 文本与图片两条读取路径都要取消并断信号。
        for name in ("_read_task", "_image_task"):
            task = getattr(self, name, None)
            if task is None:
                continue
            task.cancelled.set()
            try:
                task.sig.done.disconnect()
            except (RuntimeError, TypeError):
                pass
        super().closeEvent(event)


class SearchDialog(QDialog):
    """递归搜索当前目录：名称子串 / 通配符匹配，后台线程执行，双击结果跳转。

    搜索语法与面板智能搜索共用 compile_query；本对话框保持独立、不劫持面板，
    但把语法帮助、tag: 补全、扫描进度、结果内再搜索与排除目录都收进同一窗口。
    """

    item_found = Signal(str, str)     # 目录, 文件名
    search_done = Signal(int, bool)   # 找到数量, 是否被停止
    result_opened = Signal(str)       # 双击结果：交给主面板定位（对话框保持打开）
    scan_progress = Signal(int, float)  # 已扫描项数, 耗时秒

    def __init__(self, root, show_hidden=False, parent=None):
        super().__init__(parent)
        self.root = root
        self.show_hidden = show_hidden
        self.result_path = None
        self._stop = False
        self._searching = False
        self._rows = []               # [(name, dirpath)]，供结果内再搜索
        self.setWindowTitle("搜索 — " + root)
        self.resize(760, 580)

        h = QHBoxLayout()
        self.input = QLineEdit()
        self.input.setPlaceholderText(
            "名称 / *.py / ext:py / size:>10mb / tag:用例 / /正则/（空格与；分号或）")
        self.btn = QPushButton("搜索")
        self.btn.setObjectName("accent")
        # QDialog 默认按钮会在回车时同时发出 clicked，导致刚启动的搜索被立刻
        # 当成「停止」（结果 0）。关闭 autoDefault，两条输入路径彻底分开。
        self.btn.setAutoDefault(False)
        self.btn.setDefault(False)
        self.btn.clicked.connect(self.on_button_clicked)
        self.input.returnPressed.connect(self.start)
        # tag: 输入自动补全已有标签名（含层级），降低语法记忆成本
        from . import tags as _tags
        self._tag_names = []
        for name in _tags.name_suggestions(_tags.get_registry(), limit=200):
            self._tag_names.append("tag:" + name)
        cmpl = QCompleter(self._tag_names, self)
        # 内联补全：绝不弹浮层，否则会吞掉回车的「开始搜索」（历史回归）
        cmpl.setCompletionMode(QCompleter.InlineCompletion)
        cmpl.setCaseSensitivity(Qt.CaseInsensitive)
        self.input.setCompleter(cmpl)
        # 帮助浮层：语法提示不用背，点「?」即看
        self.btn_help = QPushButton("?")
        self.btn_help.setToolTip("搜索语法帮助")
        self.btn_help.setFixedWidth(26)
        self.btn_help.setAutoDefault(False)
        self.btn_help.setDefault(False)
        self.btn_help.clicked.connect(self._show_help)
        h.addWidget(self.input, 1)
        h.addWidget(self.btn_help)
        h.addWidget(self.btn)

        # 第二行：排除目录 + 结果内再搜索，都是高频筛选动作
        filt = QHBoxLayout()
        self.exclude_edit = QLineEdit()
        self.exclude_edit.setPlaceholderText("排除目录名，逗号分隔（如 node_modules,.git,dist）")
        self.exclude_edit.setToolTip("按目录名排除，多个用逗号分隔；对子目录递归生效")
        self.refine_edit = QLineEdit()
        self.refine_edit.setPlaceholderText("在结果中再筛选…")
        self.refine_edit.setClearButtonEnabled(True)
        self.refine_edit.setEnabled(False)
        self.refine_edit.textChanged.connect(self._refine)
        filt.addWidget(QLabel("排除："))
        filt.addWidget(self.exclude_edit, 1)
        filt.addWidget(QLabel("结果内："))
        filt.addWidget(self.refine_edit, 1)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["文件", "所在目录"])
        self.tree.setRootIsDecorated(False)
        self.tree.itemDoubleClicked.connect(self._open_item)
        self.lb = QLabel("搜索范围：" + root)
        self.lb.setObjectName("muted")
        self.btn_smart = QPushButton("存为智能文件夹…")
        self.btn_smart.setAutoDefault(False)
        self.btn_smart.setDefault(False)
        self.btn_smart.setToolTip("把当前范围与条件保存为可复用的智能文件夹")

        foot = QHBoxLayout()
        foot.addWidget(self.lb, 1)
        foot.addWidget(self.btn_smart)

        v = QVBoxLayout(self)
        v.setContentsMargins(10, 10, 10, 10)
        v.setSpacing(8)
        v.addLayout(h)
        v.addLayout(filt)
        v.addWidget(self.tree, 1)
        v.addLayout(foot)

        self.item_found.connect(self._add_ui)
        self.search_done.connect(self._finish_ui)
        self.scan_progress.connect(self._on_progress)

    def _show_help(self):
        """语法帮助浮层：把散落在 placeholder 里的规则集中展示。"""
        from PySide6.QtWidgets import QMenu, QWidgetAction
        m = QMenu(self)
        text = ("空格 / & ：同时满足（AND）\n"
                "分号 ; ：任一满足（OR）\n"
                "*.py / report?.txt ：通配符\n"
                "ext:py,js ：扩展名\n"
                "size:>10mb ：大小（b/k/m/g）\n"
                "date:>2025-01-01 ：修改时间（YYYY[-MM[-DD]]）\n"
                "type:dir|file ：类型\n"
                "tag:用例 ：标签（含子层级前缀）\n"
                "/正则/ ：正则匹配\n"
                "~关键字 ：结果内排除")
        w = QWidgetAction(m)
        lb = QLabel(text)
        lb.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lb.setContentsMargins(10, 8, 10, 8)
        w.setDefaultWidget(lb)
        m.addAction(w)
        m.exec(self.btn_help.mapToGlobal(self.btn_help.rect().bottomLeft()))

    def _refine(self, text=""):
        """在已找到的结果内即时筛选，不再触发磁盘扫描。"""
        needle = str(text or "").strip().casefold()
        for i in range(self.tree.topLevelItemCount()):
            it = self.tree.topLevelItem(i)
            name, dpath = it.text(0), it.text(1)
            it.setHidden(bool(needle) and needle not in name.casefold()
                         and needle not in dpath.casefold())

    def _on_progress(self, scanned, elapsed):
        if self._searching:
            self.lb.setText("搜索范围：%s    已扫描 %d 项 · %.1f 秒"
                            % (self.root, scanned, elapsed))

    def on_button_clicked(self):
        """按钮单击：搜索中则停止，否则开始；与回车路径共用状态判定。"""
        if self._searching:
            self.stop()
        else:
            self.start()

    def stop(self):
        if not self._searching:
            return
        self._stop = True
        self.lb.setText("搜索范围：%s    正在停止…" % self.root)

    def start(self):
        # 回车连按 / 重复触发不应把刚启动的搜索当成停止
        if self._searching:
            return
        pattern = self.input.text().strip()
        if not pattern:
            return
        # 与面板智能搜索共用条件解析：ext:/size:/date:/type:/tag:/正则/
        # + 名称子串 + fnmatch 通配符（*.py）。局部导入避免模块循环依赖。
        from .pane import compile_query
        groups = compile_query(pattern, getattr(self, "cfg", None))
        excludes = {s.strip().casefold() for s in
                    self.exclude_edit.text().split(",") if s.strip()}
        self.tree.clear()
        self._rows = []
        self._stop = False
        self._searching = True
        self.btn.setText("停止")
        self.refine_edit.setEnabled(False)
        self.refine_edit.clear()
        self.lb.setText("搜索范围：%s    搜索中…" % self.root)

        import threading

        def work():
            from .fsmodel import reparse_dirs
            found = 0
            scanned = 0
            begin = time.monotonic()
            for dirpath, dirs, files in os.walk(self.root):
                if self._stop:
                    break
                if not self.show_hidden:
                    dirs[:] = [d for d in dirs if not d.startswith(".")]
                if excludes:
                    dirs[:] = [d for d in dirs if d.casefold() not in excludes]
                no_recurse = reparse_dirs(dirpath, dirs)
                for n in dirs + files:
                    if self._stop:
                        break
                    scanned += 1
                    p = os.path.join(dirpath, n)
                    try:
                        st = os.stat(p)
                    except OSError:
                        continue
                    is_dir = n in dirs
                    if any(all(pred(n, p, st, is_dir) for pred in grp if pred)
                           for grp in groups):
                        found += 1
                        self.item_found.emit(dirpath, n)
                    if scanned % 200 == 0:
                        self.scan_progress.emit(scanned, time.monotonic() - begin)
                dirs[:] = [d for d in dirs if d not in no_recurse]
            self.scan_progress.emit(scanned, time.monotonic() - begin)
            self.search_done.emit(found, self._stop)

        threading.Thread(target=work, daemon=True).start()

    def _add_ui(self, dirpath, name):
        it = QTreeWidgetItem([name, dirpath])
        it.setData(0, Qt.UserRole, os.path.join(dirpath, name))
        self.tree.addTopLevelItem(it)
        self._rows.append((name, dirpath))
        if not self.refine_edit.isEnabled():
            self.refine_edit.setEnabled(True)

    def _finish_ui(self, found, stopped):
        self._searching = False
        self.btn.setText("搜索")
        self.lb.setText("搜索范围：%s    找到 %d 项%s"
                        % (self.root, found, "（已停止）" if stopped else ""))

    def _open_item(self, item, col):
        path = item.data(0, Qt.UserRole)
        if path and os.path.exists(path):
            self.result_path = path
            self.result_opened.emit(path)   # 非模态：主面板定位，对话框不关闭

    def closeEvent(self, event):
        # 用户中途关窗时让后台搜索尽快退出；已经排队但未派发的信号必须拆掉，
        # 否则会在窗口销毁后投递到 _add_ui 的已销毁 QTreeWidgetItem。
        self._stop = True
        for sig in (self.item_found, self.search_done, self.scan_progress):
            try:
                sig.disconnect()
            except (RuntimeError, TypeError):
                pass
        super().closeEvent(event)


class QuickViewerPanel(QWidget):
    """快速查看面板（Ctrl+Q）：常驻显示活动面板当前高亮文件的内容。

    文本（前 1MB）/图片/其他类型（提示）。随选择变化实时刷新。
    """
    TEXT_LIMIT = 256 * 1024          # 只读前 256KB，避免大文件卡 UI
    SKIP_SIZE = 8 * 1024 * 1024      # 超过 8MB 的文件不再读取

    def __init__(self, parent=None):
        super().__init__(parent)
        self._read_epoch = 0
        self._read_task = None
        self._image_task = None
        self.setObjectName("quickViewer")
        self.lb_cap = QLabel("快速查看")
        self.lb_cap.setObjectName("cap")
        self.lb_name = QLabel("—")
        self.lb_name.setObjectName("muted")
        self.text = QPlainTextEdit()
        self.text.setObjectName("viewerText")
        self.text.setReadOnly(True)
        self.text.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.image = QLabel()
        self.image.setAlignment(Qt.AlignCenter)
        self.stack = QStackedWidget()
        self.stack.addWidget(self.text)    # 0
        self.stack.addWidget(self.image)   # 1

        h = QHBoxLayout()
        h.setContentsMargins(8, 2, 8, 0)
        h.addWidget(self.lb_cap)
        h.addWidget(self.lb_name, 1)

        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        v.addLayout(h)
        v.addWidget(self.stack, 1)

    def _cancel_pending(self):
        """切换条目/关闭前取消在途读取，避免旧结果覆盖新预览。"""
        for task in (self._read_task, self._image_task):
            if task is not None:
                task.cancelled.set()

    def _on_read_done(self, epoch, text):
        if epoch != self._read_epoch:
            return
        if text == "正在读取…":
            return
        # 后台任务统一用「已截断（前 XXX）」文案，这里补成原面板口径
        text = text.replace("— 文件过大已截断", "— 已截断")
        self.text.setPlainText(text)

    def _on_image_done(self, epoch, path, img):
        if epoch != self._read_epoch:
            return
        self.image.clear()
        if img.isNull():
            self.stack.setCurrentIndex(0)
            self.text.setPlainText("无法加载图片：%s" % path)
        else:
            self.image.setPixmap(QPixmap.fromImage(img))
            self.stack.setCurrentIndex(1)

    def show_entry(self, entry):
        self._read_epoch += 1
        self._cancel_pending()
        self._read_task = None
        self._image_task = None
        epoch = self._read_epoch
        if entry is None:
            self.lb_name.setText("—")
            return
        self.lb_name.setText(entry.path)
        ext = os.path.splitext(entry.name)[1].lower()
        if entry.is_dir:
            self.stack.setCurrentIndex(0)
            self.text.setPlainText("〔文件夹〕%s" % entry.path)
        elif ext in IMG_EXTS:
            # 图片同样后台读取+缩放；UI 线程不解码大尺寸 TIFF/PSD。
            self.image.clear()
            self.image.setText("正在加载图片…")
            self.stack.setCurrentIndex(1)
            self._image_task = ImageReadTask(entry.path, epoch, max_side=560)
            self._image_task.sig.done.connect(
                lambda path, e, img: self._on_image_done(e, path, img))
            QThreadPool.globalInstance().start(self._image_task)
        else:
            self.stack.setCurrentIndex(0)
            if entry.size > self.SKIP_SIZE:
                self.text.setPlainText("〔%.1f MB 大文件〕%s\n（快速查看已跳过，F3 可完整查看）"
                                       % (entry.size / 1048576.0, entry.path))
                return
            self.text.setPlainText("正在读取…")
            self._read_task = TextReadTask(entry.path, self.TEXT_LIMIT)  # 持有引用防 GC
            self._read_task.sig.done.connect(
                lambda _p, text, e=epoch: self._on_read_done(e, text))
            QThreadPool.globalInstance().start(self._read_task)

    def closeEvent(self, event):
        self._cancel_pending()
        super().closeEvent(event)
