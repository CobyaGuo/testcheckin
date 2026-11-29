# -*- coding: utf-8 -*-
"""SSHMap：简化 VT 终端视图与 SSH 会话（读线程 → Qt 信号 → 终端）。"""
from .common import *
from .common import _get_paramiko

# ---------------------------------------------------------------------------
# 简化 VT：SGR 颜色 + \r 覆盖 + \x1b[2J 清屏，其他控制序列静默吞掉
# ---------------------------------------------------------------------------
_SGR_FG = {
    30: "#1e222c", 31: "#ff6b6b", 32: "#3ddc97", 33: "#f5c04e",
    34: "#7fb0ff", 35: "#c084fc", 36: "#22d3ee", 37: "#dfe4ee",
    90: "#64748b", 91: "#ff9c9c", 92: "#6ee7b7", 93: "#fde68a",
    94: "#9cc3ff", 95: "#d8b4fe", 96: "#67e8f9", 97: "#ffffff",
}
_SGR_BG = {
    40: "#14161d", 41: "#5e2730", 42: "#175347", 43: "#5c4b1c",
    44: "#1e3a8a", 45: "#581c87", 46: "#164e63", 47: "#c3c9d8",
}


class TerminalView(QTextEdit):
    """每个会话一份只读终端视图，保留自己的历史；滚动上翻暂停自动滚底。"""

    receipt_ready = Signal(str, int, float)    # token, exit_code, elapsed

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("terminal")
        self.setReadOnly(True)
        self.setLineWrapMode(QTextEdit.WidgetWidth)
        self.setFont(QFont("Consolas", 10))
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._pending = ""                  # 跨 recv chunk 的半截 ANSI 序列
        self._attrs = {"fg": None, "bg": None, "bold": False}
        self._format_cache = {}
        self._auto_scroll = True
        self._overwrite = False             # \r 之后进入覆盖模式，模拟终端行尾刷新
        self.receipts = {}                  # token -> {display, started}
        self.find_term = ""
        self.highlight_enabled = True
        self.zoom = 0
        self._highlight_timer = QTimer(self)
        self._highlight_timer.setSingleShot(True)
        self._highlight_timer.timeout.connect(self._apply_highlights)  # 高频输出批量高亮
        self.verticalScrollBar().valueChanged.connect(self._on_scroll)

    # -- 对外 ---------------------------------------------------------------
    def append_bytes(self, data):
        if not data:
            return
        if isinstance(data, str):             # 方便手工注入文本（网络侧实际送来的是 bytes）
            text = data
        else:
            text = self._decoder.decode(data)
        if text:
            self._push(text)

    def flush_stream(self):
        text = self._decoder.decode(b"", True)
        if text:
            self._push(text)

    def append_system(self, text, color="#5eead4"):
        fmt = QTextCharFormat()
        fmt.setForeground(QColor(color))
        cursor = self.textCursor()
        cursor.movePosition(QTextCursor.End)
        cursor.setCharFormat(fmt)
        cursor.insertText(text + "\n")
        self.setTextCursor(cursor)
        if self._auto_scroll:
            self.ensureCursorVisible()

    def clear_display(self):
        self.clear()
        self._attrs = {"fg": None, "bg": None, "bold": False}
        self._overwrite = False
        for token in list(self.receipts):          # 清屏时结算挂起回执，避免永不结算
            self.cancel_receipt(token, "显示区已清屏")

    def scroll_to_bottom(self):
        cursor = self.textCursor()
        cursor.movePosition(QTextCursor.End)
        self.setTextCursor(cursor)
        self.ensureCursorVisible()
        self._auto_scroll = True

    # -- 回执标记 / 查找高亮 ------------------------------------------------
    def register_receipt(self, token, display):
        """登记一次待回执执行；回显的包装命令会被替换成用户原本的命令。"""
        self.receipts[token] = {"display": display, "started": time.monotonic()}

    def cancel_receipt(self, token, reason):
        info = self.receipts.pop(token, None)
        if info:
            self.receipt_ready.emit(token, -1, time.monotonic() - info["started"])

    def set_find_term(self, term, case_insensitive=True):
        self.find_term = term or ""
        self._find_ci = case_insensitive
        self._apply_highlights()

    def apply_zoom(self, delta):
        self.zoom = max(-4, min(8, self.zoom + delta))
        font = self.font()
        font.setPointSize(max(8, 10 + self.zoom))
        self.setFont(font)
        for fmt in self._format_cache.values():
            fmt.setFontPointSize(max(8, 10 + self.zoom))
        self._apply_highlights()

    def export_text(self):
        return self.toPlainText()

    def _apply_highlights(self):
        """给查找词与 ERROR/FAIL/WARN 加底色，不改文字内容、不覆盖 ANSI 前景色。"""
        self._highlight_timer.stop()
        selections = []
        terms = []
        if self.find_term:
            terms.append((self.find_term, "#3b5991"))
        if self.highlight_enabled:
            terms += [("ERROR", "#5e2730"), ("FAIL", "#5e2730"), ("WARN", "#3a2f1a")]
        # QTextDocument.find 默认即大小写不敏感；PySide6 无 FindCaseInsensitiveSensitive 枚举。
        flags = QTextDocument.FindFlag(0) if getattr(self, "_find_ci", True) \
            else QTextDocument.FindCaseSensitively
        for term, color in terms:
            cursor = QTextCursor(self.document())
            while True:
                found = self.document().find(term, cursor, flags)
                if found.isNull():
                    break
                fmt = QTextCharFormat()
                fmt.setBackground(QColor(color))
                sel = QTextEdit.ExtraSelection()
                sel.cursor, sel.format = found, fmt
                selections.append(sel)
                cursor = found
                cursor.movePosition(QTextCursor.Right)
                if len(selections) >= MAX_HIGHLIGHTS:
                    break
            if len(selections) >= MAX_HIGHLIGHTS:
                break
        self.setExtraSelections(selections)

    def _trim_scrollback(self):
        """回滚缓冲上限：超过 MAX_SCROLLBACK 行时从头部整块裁剪，避免长会话内存无限增长。"""
        doc = self.document()
        excess = doc.blockCount() - MAX_SCROLLBACK
        if excess <= 0:
            return
        cursor = QTextCursor(doc)
        cursor.movePosition(QTextCursor.Start)
        cursor.movePosition(QTextCursor.Down, QTextCursor.KeepAnchor, excess)
        cursor.movePosition(QTextCursor.StartOfBlock, QTextCursor.KeepAnchor)
        cursor.removeSelectedText()

    def _resolve_receipt_line(self):
        """在换行落盘前处理包装命令的回显与退出码标记，不在终端留 ^A/^B 残迹。"""
        if not self.receipts:
            return
        cursor = self.textCursor()
        cursor.movePosition(QTextCursor.End)
        end = cursor.position()
        cursor.movePosition(QTextCursor.StartOfBlock)
        start = cursor.position()
        if start == end:
            return
        cursor.setPosition(start)
        cursor.setPosition(end, QTextCursor.KeepAnchor)
        line = cursor.selectedText()
        for token, info in list(self.receipts.items()):
            if token not in line:
                continue
            # 真正的退出码标记以 \x01 开头；shell 回显里的 \001 是字面反斜杠，
            # 不能把回显误当成完成标记（否则标记输出行会漏解析、回显会被吞掉）。
            match = None
            if line.startswith("\x01"):
                match = re.search(r"CPE\s+" + re.escape(token) + r"\s+(\d+)", line)
            replacement = info["display"]         # 包装命令回显 → 还原成用户原命令
            if match:
                self.receipt_ready.emit(token, int(match.group(1)),
                                        time.monotonic() - info["started"])
                self.receipts.pop(token, None)
                replacement = ""                  # 标记行本身不进终端
            fmt = QTextCharFormat()
            fmt.setForeground(QColor("#5eead4" if replacement else "#8b93a5"))
            cursor.setPosition(start)
            cursor.setPosition(end, QTextCursor.KeepAnchor)
            cursor.setCharFormat(fmt)
            cursor.insertText(replacement)
            self.setTextCursor(cursor)
            break

    # -- ANSI 解析 ----------------------------------------------------------
    def _on_scroll(self, value):
        bar = self.verticalScrollBar()
        self._auto_scroll = value >= bar.maximum() - 4

    def _char_format(self):
        key = (self._attrs["fg"], self._attrs["bg"], self._attrs["bold"])
        fmt = self._format_cache.get(key)
        if fmt is None:
            fmt = QTextCharFormat()
            if key[0]:
                fmt.setForeground(QColor(key[0]))
            if key[1]:
                fmt.setBackground(QColor(key[1]))
            fmt.setFontWeight(QFont.Bold if key[2] else QFont.Normal)
            self._format_cache[key] = fmt
        return fmt

    def _insert(self, text):
        fmt = self._char_format()
        if self._overwrite and text:
            cursor = self.textCursor()
            end = self.textCursor()
            end.movePosition(QTextCursor.EndOfLine)
            room = max(0, end.position() - cursor.position())
            if room:
                take = min(len(text), room)
                cursor.movePosition(QTextCursor.Right, QTextCursor.KeepAnchor, take)
                cursor.setCharFormat(fmt)
                cursor.insertText(text[:take])   # 选中替换 = 覆盖写法，不是插入
                text = text[take:]
                if not text:
                    return
        cursor = self.textCursor()
        cursor.setCharFormat(fmt)
        cursor.insertText(text)
        if self._auto_scroll:
            self.ensureCursorVisible()
        if self.document().blockCount() > MAX_SCROLLBACK + 200:
            self._trim_scrollback()
        if (self.find_term or self.highlight_enabled) and not self._highlight_timer.isActive():
            self._highlight_timer.start(80)   # 批量：80ms 内的多次 insert 只重扫一次

    def _carriage_return(self):
        cursor = self.textCursor()
        cursor.movePosition(QTextCursor.StartOfBlock)
        self.setTextCursor(cursor)
        self._overwrite = True

    def _line_feed(self):
        # 流式终端的 \n 等价于换行到新行末尾；\r\n 不会破坏已有内容
        self._resolve_receipt_line()
        cursor = self.textCursor()
        cursor.movePosition(QTextCursor.End)
        cursor.setCharFormat(self._char_format())
        cursor.insertText("\n")
        self.setTextCursor(cursor)
        self._overwrite = False
        if self._auto_scroll:
            self.ensureCursorVisible()

    def _csi(self, params, final):
        if final == "m":
            codes = [int(p) if p.isdigit() else 0 for p in params.split(";")] if params else [0]
            for code in codes:
                if code == 0:
                    self._attrs = {"fg": None, "bg": None, "bold": False}
                elif code == 1:
                    self._attrs["bold"] = True
                elif code == 22:
                    self._attrs["bold"] = False
                elif code == 39:
                    self._attrs["fg"] = None
                elif code == 49:
                    self._attrs["bg"] = None
                elif code in _SGR_FG:
                    self._attrs["fg"] = _SGR_FG[code]
                elif code in _SGR_BG:
                    self._attrs["bg"] = _SGR_BG[code]
        elif final == "J" and params in ("", "2"):
            self.clear_display()                  # \x1b[2J 清屏后重绘
        elif final == "K":
            cursor = self.textCursor()
            cursor.movePosition(QTextCursor.EndOfBlock, QTextCursor.KeepAnchor)
            cursor.removeSelectedText()
        # 其他 CSI（光标隐藏、方向键应答等）静默忽略，绝不留 ^[[ 残迹

    def _push(self, text):
        buf = self._pending + text
        self._pending = ""
        i = 0
        n = len(buf)
        while i < n:
            ch = buf[i]
            if ch == "\x1b":
                if i + 1 >= n:
                    self._pending = buf[i:]
                    break
                nxt = buf[i + 1]
                if nxt == "[":                    # CSI
                    j = i + 2
                    while j < n and (buf[j].isdigit() or buf[j] in ";:?<> =!\"$'*+"):
                        j += 1
                    if j >= n:
                        self._pending = buf[i:]   # 序列未收全，等下一个 chunk
                        break
                    if buf[j].isalpha() or buf[j] in "@`~":
                        self._csi(buf[i + 2:j], buf[j])
                        i = j + 1
                    else:
                        i += 2                    # 非法序列：只吞掉 ESC[
                    continue
                if nxt == "]":                    # OSC：标题串等，吞到 BEL 或 ST
                    j = i + 2
                    while j < n:
                        if buf[j] == "\x07":
                            j += 1
                            break
                        if buf[j] == "\x1b" and j + 1 < n and buf[j + 1] == "\\":
                            j += 2
                            break
                        j += 1
                    else:
                        self._pending = buf[i:]
                        break
                    i = j
                    continue
                i += 2                            # ESC 加单字符（字符集切换等）
                continue
            if ch == "\r":
                self._carriage_return()
                i += 1
                continue
            if ch == "\n":
                self._line_feed()
                i += 1
                continue
            if ch == "\b":
                cursor = self.textCursor()
                cursor.movePosition(QTextCursor.Left, QTextCursor.KeepAnchor)
                cursor.removeSelectedText()
                i += 1
                continue
            if ch == "\t":
                self._insert(" " * TAB_SPACES)
                i += 1
                continue
            j = i + 1
            while j < n and buf[j] not in "\x1b\r\n\b\t":
                j += 1
            self._insert(buf[i:j])
            i = j


# ---------------------------------------------------------------------------
# 会话：每条独立 SSHClient + invoke_shell，读线程 → Qt 信号 → 终端
# ---------------------------------------------------------------------------
class Session(QObject):
    data_received = Signal(object, bytes)
    state_changed = Signal(object, str, str)     # session, state, reason
    password_needed = Signal(object)

    def __init__(self, host, parent=None):
        super().__init__(parent)
        self.host = dict(host)
        self.client = None
        self.channel = None
        self.state = "connecting"
        self.reason = ""
        self.password = None                     # 仅内存保存，不落盘
        self.auto_retry_used = False
        self.connected_at = None
        self.connect_ms = 0                      # TCP 握手耗时，tab 上展示
        self.last_activity = time.monotonic()
        self.draft = ""                          # 每会话独立输入草稿，切 tab 不互串
        self.history = []                        # 每会话独立输入历史（内存）
        self.pinned = False                      # 钉住后豁免空闲自动断开
        self.idle_warned = False
        self._stop = threading.Event()
        self._reader = None

    @property
    def target(self):
        return "%s@%s:%s" % (self.host["user"], self.host["host"], self.host["port"])

    def _set_state(self, state, reason=""):
        self.state = state
        self.reason = reason
        self.state_changed.emit(self, state, reason)

    def _auth_failure(self, exc):
        _p = _get_paramiko()
        if _p is not None:
            cls = getattr(_p, "AuthenticationException", None)
            if cls is not None and isinstance(exc, cls):
                return True
        text = str(exc).lower()
        return "authentication" in text or "password" in text or "no auth" in text

    def connect(self, password=None, auto_retry=False):
        if _get_paramiko() is None:
            self._set_state("disconnected", "未安装 paramiko（请 pip install paramiko）")
            return
        if password is not None:
            self.password = password
        self._stop.clear()
        self.last_activity = time.monotonic()
        self._set_state("connecting", "正在连接…")
        threading.Thread(target=self._connect_worker, args=(password, auto_retry), daemon=True).start()

    def _connect_worker(self, password, auto_retry):
        p = _get_paramiko()
        if p is None:
            self._set_state("disconnected", "未安装 paramiko（请 pip install paramiko）")
            return
        client = p.SSHClient()
        try:
            if KNOWN_HOSTS_PATH.exists():
                client.load_host_keys(str(KNOWN_HOSTS_PATH))  # 坏的 known_hosts 不阻断连接
        except Exception:
            pass
        try:
            client.set_missing_host_key_policy(p.AutoAddPolicy())
            kwargs = dict(
                hostname=self.host["host"], port=self.host["port"],
                username=self.host["user"], timeout=CONNECT_TIMEOUT,
                allow_agent=False, look_for_keys=False,
            )
            identity = self.host.get("identityFile", "")
            if identity:
                kwargs["key_filename"] = os.path.expanduser(identity)
            elif password:
                kwargs["password"] = password
            connect_started = time.monotonic()
            client.connect(**kwargs)
            self.connect_ms = int((time.monotonic() - connect_started) * 1000)
            transport = client.get_transport()
            if transport is not None:
                transport.set_keepalive(KEEPALIVE_SECONDS)
            channel = client.invoke_shell(term="xterm", width=200, height=50)
            try:                                   # known_hosts 副本存 cfg/
                client.get_host_keys().save(str(KNOWN_HOSTS_PATH))
            except Exception:
                pass
        except Exception as exc:
            try:
                client.close()
            except Exception:
                pass
            if self._auth_failure(exc) and not self.host.get("identityFile"):
                if password is not None and self.password and not auto_retry:
                    # 用户刚输入的密码错了：保留输入框结果，提示重输
                    self._set_state("disconnected", "认证失败：%s" % exc)
                    self.password_needed.emit(self)
                elif self.password and not self.auto_retry_used and not auto_retry:
                    # 断线后自动重试一次（用内存里的密码），失败才弹框
                    self.auto_retry_used = True
                    self._connect_worker(self.password, True)
                else:
                    self._set_state("disconnected", "需要密码：%s" % exc)
                    self.password_needed.emit(self)
            else:
                self._set_state("disconnected", "连接失败：%s" % exc)
            return

        self.client = client
        self.channel = channel
        self.connected_at = time.time()
        self.last_activity = time.monotonic()
        self.auto_retry_used = False
        self._set_state("connected", "")
        self._reader = threading.Thread(target=self._read_worker, daemon=True)
        self._reader.start()

    def _read_worker(self):
        while not self._stop.is_set():
            try:
                data = self.channel.recv(RECV_SIZE)
            except Exception as exc:
                if not self._stop.is_set():
                    self._set_state("disconnected", "连接中断：%s" % exc)
                break
            if not data:
                if not self._stop.is_set():
                    self._set_state("disconnected", "远端关闭连接")
                break
            self.last_activity = time.monotonic()
            self.idle_warned = False
            self.data_received.emit(self, data)

    def send_text(self, text):
        """主线程直接 send，不等回显；invoke_shell 自己回显，本地绝不重复画。"""
        if self.state != "connected" or self.channel is None:
            return False
        try:
            self.channel.send(text.encode("utf-8"))
            self.last_activity = time.monotonic()
            self.idle_warned = False
            return True
        except Exception as exc:
            self._set_state("disconnected", "发送失败：%s" % exc)
            return False

    def disconnect(self, reason="会话已断开", state="disconnected"):
        self._stop.set()
        self._set_state(state, reason)
        self.close_resources()

    def close_resources(self):
        try:
            if self.channel is not None:
                self.channel.close()
        except Exception:
            pass
        try:
            if self.client is not None:
                self.client.close()
        except Exception:
            pass

    def close(self):
        self._stop.set()
        self.close_resources()
        reader = self._reader
        if reader is not None and reader.is_alive() and reader is not threading.current_thread():
            reader.join(0.5)
