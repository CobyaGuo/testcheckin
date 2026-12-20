# -*- coding: utf-8 -*-
"""SSHMap：高危闸门与执行回执的纯逻辑层（无 UI 依赖，可离线测试）。

- receipt_wrapper_safe：判断命令能否安全套回执包装（# 注释 / 续行 / 奇数引号会吞标记）；
- build_receipt_wrapper：构造 bash 回执包装命令（CPB 开始 / CPE 结算标记）；
- ReceiptScanner：逐块喂入终端原始字节，剥离包装回显、识别 CPB/CPE 标记，
  输出干净文本与结算事件；支持标记跨 chunk 的部分前缀。
"""
import re

from .common import risk_hits

_CPB = "\x01CPB "       # 开始标记前缀（后跟 token + \x02）
_CPE = "\x01CPE "       # 结算标记前缀（后跟 token + 空格 + code + \x02）
_ENDB = "\x02"


def receipt_wrapper_safe(command):
    """回执包装是否安全：# 注释、行尾续行、未闭合引号都会吃掉 CPE 标记。"""
    text = str(command or "")
    if "\n" in text or "\r" in text or not text.strip():
        return False
    state, i = "out", 0
    while i < len(text):
        ch = text[i]
        if state == "out":
            if ch == "\\":
                i += 2
                continue
            if ch == "'":
                state = "sq"
            elif ch == '"':
                state = "dq"
            elif ch == "#" and (i == 0 or text[i - 1].isspace()):
                return False
        elif state == "sq":
            if ch == "'":
                state = "out"
        else:
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                state = "out"
        i += 1
    if state != "out":
        return False
    stripped = text.rstrip()
    trailing = len(stripped) - len(stripped.rstrip("\\"))
    return trailing % 2 == 0


def build_receipt_wrapper(token, command):
    """返回要发给远端的包装命令串（调用方再补一个换行）。"""
    return ("printf '\\001CPB %s\\002\\n'\n%s\n__cp_rc=$?\n"
            "printf '\\001CPE %s %%d\\002\\n' \"$__cp_rc\"\n" % (token, command, token))


def risk_gate_info(text):
    """返回高危命中 [(label, line_no)]；空列表表示可安全发送。"""
    return risk_hits(text)


class ReceiptScanner:
    """终端输出回执解析器。

    feed(text) -> (clean_text, settled)
    - clean_text：剥离回执标记与包装回显后、应显示给用户的文本；
    - settled：[(token, code, elapsed)]，本块内结算完成的回执。
    """

    def __init__(self):
        self._buf = ""               # 尚未凑成整行的输出
        self._tokens = {}            # token -> sent_at（由 register 填入）
        self._echoes = set()         # 需要隐藏的包装回显行（prompt+command 等）
        self._skip_until_cpe = set()  # 已见 CPB、等待 CPE 之间的回显行

    def register(self, token, echo_line, sent_at=0.0):
        self._tokens[token] = sent_at
        if echo_line:
            self._echoes.add(echo_line)

    def cancel(self, token):
        self._tokens.pop(token, None)

    def clear(self):
        self._buf = ""
        self._tokens.clear()
        self._echoes.clear()
        self._skip_until_cpe.clear()

    def feed(self, text):
        """喂入一段已 decode 的文本，返回 (clean, settled)。

        关键点：末尾可能是半个标记（\\x01CPE t2 12）或半条回显行，必须留在
        缓冲等下一块，绝不能当作普通输出吐出或吞掉——否则跨 TCP 分包的
        CPE 结算标记会永久丢失，回执悬挂到断线。
        """
        if not text:
            return "", []
        self._buf += text
        # 末尾若有未闭合的 CPx 标记，从标记起点起全部留到下一块
        cut = self._incomplete_marker_cut(self._buf)
        safe, self._buf = self._buf[:cut], self._buf[cut:]
        out, settled = [], []
        while "\n" in safe:
            line, safe = safe.split("\n", 1)
            self._handle_line(line, out, settled)
        if safe:
            if self._maybe_echo_prefix(safe):
                self._buf = safe + self._buf   # 半条回显行，继续等
            else:
                self._handle_line(safe, out, settled)
        return "".join(out), settled

    def _incomplete_marker_cut(self, s):
        """返回末尾未闭合标记起点；无未闭合标记则返回 len(s)。"""
        best = -1
        for marker in (_CPB, _CPE):
            idx = s.rfind(marker)
            if idx >= 0 and _ENDB not in s[idx:]:
                best = max(best, idx)
        return best if best >= 0 else len(s)

    def flush(self):
        """会话结束时把残留缓冲吐出（不再期待标记）。"""
        if not self._buf:
            return "", []
        line, self._buf = self._buf, ""
        out, settled = [], []
        self._handle_line(line, out, settled)
        return "".join(out), settled

    def _is_marker_prefix(self, s):
        return (_CPB.startswith(s) or _CPE.startswith(s) or
                s.startswith(_CPB) or s.startswith(_CPE))

    def _maybe_echo_prefix(self, s):
        # 回显行缓冲：仅当它是某条已登记回显行的前缀时继续等
        return any(e.startswith(s) for e in self._echoes)

    def _handle_line(self, line, out, settled):
        stripped = line.strip("\r")
        # 隐藏包装命令回显（prompt+command / printf 行 / __cp_rc 行）
        if stripped in self._echoes:
            self._echoes.discard(stripped)
            return
        if stripped.startswith("__cp_rc="):
            return
        # CPx 标记可能嵌在行中（printf 输出独占一行，但回显可能粘连）
        clean_line = stripped
        for marker, is_end in ((_CPB, False), (_CPE, True)):
            idx = clean_line.find(marker)
            if idx < 0:
                continue
            rest = clean_line[idx + len(marker):]
            end = rest.find(_ENDB)
            if end < 0:
                # 标记未闭合：吃掉到行尾，等待后续（极少见）
                clean_line = clean_line[:idx]
                break
            payload = rest[:end]
            if is_end:
                parts = payload.split()
                if len(parts) >= 2 and parts[0] in self._tokens:
                    try:
                        code = int(parts[1])
                    except ValueError:
                        code = -1
                    settled.append((parts[0], code))
                    self._tokens.pop(parts[0], None)
                    self._skip_until_cpe.discard(parts[0])
            else:
                if payload in self._tokens:
                    self._skip_until_cpe.add(payload)
            clean_line = clean_line[:idx] + clean_line[idx + len(marker) + end + 1:]
        # 标记行清空后不再显示；其余按原样输出（保留换行）
        if clean_line.strip():
            out.append(line + "\n")
