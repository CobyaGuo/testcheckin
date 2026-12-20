# -*- coding: utf-8 -*-
"""Api 的会话编排 mixin：连接/切换/关闭/发送/高危闸门/回执/批量。

与 Api 主类组合，共享 self.sessions / self.active_sid / self.recent_ids 等。
所有面向前端的状态变化通过 self.<signal>.emit(...) 推送（Signal 兼容层）。
会话对象来自 terminal.Session（纯 Python），emit 回调绑定到 self._session_emit。
"""
import base64
import time
import uuid

from .common import _log_event, expand_template, rotate_log_if_needed
from .risk import (ReceiptScanner, build_receipt_wrapper, receipt_wrapper_safe,
                   risk_gate_info)
from .terminal import Session


class SessionMixin:
    RECEIPT_TIMEOUT = 120
    MAX_SCROLLBACK = 4000

    def _init_sessions(self):
        self.sessions = []                 # Session 列表
        self._session_index = {}           # sid -> Session
        self._scanners = {}                # sid -> ReceiptScanner
        self.active_sid = None
        self.pending_risk = None           # {sid, text, source, labels, cmd_id}
        self.pending_receipts = {}         # token -> {sid, text, source, sent_at}
        self._batch_receipts = {}          # token -> 主机名
        self.recent_ids = list(self.settings.get("recent_ids", [])) \
            if isinstance(self.settings.get("recent_ids"), list) else []
        self.ui = dict(self.ui_layout)

    # ---------------- emit 适配：Session → Api 信号 ----------------
    def _session_emit(self, name, args):
        """terminal.Session 的 emit 回调：分发到 Api 的 Signal（推前端）。"""
        handler = getattr(self, "_on_se_" + name, None)
        if handler is not None:
            try:
                handler(*args)
            except Exception as exc:
                _log_event("会话事件 %s 处理失败：%s" % (name, exc))

    def _on_se_sessionState(self, sid, state, reason, meta):
        self.sessionState.emit(sid, state, reason, meta)
        session = self._session_index.get(sid)
        if state in ("disconnected", "idle"):
            self._cancel_session_receipts(session, "连接断开")
            rotate_log_if_needed()
            if session is not None:
                # 密码型会话意外断线：静默自动重试一次（失败 worker 再发密码信号）
                if (session.password and not session.auto_retry_used and state == "disconnected"
                        and any(k in reason for k in ("连接中断", "远端关闭", "发送失败"))):
                    self._schedule_reconnect(sid)
        elif state == "connected":
            rotate_log_if_needed()
        self._emit_sessions()

    def _on_se_sessionData(self, sid, b64):
        """端面字节 → 回执扫描 → 干净文本推前端（base64，前端 xterm.write）。"""
        try:
            data = base64.b64decode(b64)
        except Exception:
            return
        scanner = self._scanners.get(sid)
        text = data.decode("utf-8", "replace")
        clean, settled = (scanner.feed(text) if scanner is not None else (text, []))
        if clean:
            # 再编码回 base64，避免 UTF-8 在 JS 字符串与字节间失真
            self.sessionData.emit(sid, base64.b64encode(clean.encode("utf-8")).decode("ascii"))
        for token, code in settled:
            self._settle_receipt(sid, token, code)

    def _on_se_passwordNeeded(self, sid):
        self.passwordNeeded.emit(sid)

    def _on_se_hostKeyChanged(self, sid, hostname, old_fp, new_fp):
        self.hostKeyChanged.emit(sid, hostname, old_fp, new_fp)

    # ---------------- 会话列表 / 活动会话 ----------------
    def _emit_sessions(self):
        payload = [{
            "sid": s.sid, "hostId": s.host.get("id", ""), "name": s.host.get("name", ""),
            "target": s.target, "state": s.state, "reason": s.reason,
            "env": s.host.get("env", ""), "pinned": bool(s.pinned),
            "connectMs": s.connect_ms,
        } for s in self.sessions]
        self.sessionsChanged.emit(payload)

    def _active_session(self):
        return self._session_index.get(self.active_sid)

    def _host_by_id(self, hid):
        return next((h for h in self.hosts if h.get("id") == hid), None)

    # ---------------- 连接 / 关闭 / 切换 ----------------
    def open_host(self, host_id):
        """所有「连接此主机」入口共用：已有会话则激活，不重复开 tab。"""
        host = self._host_by_id(host_id)
        if host is None:
            return {"ok": False, "error": "主机不存在"}
        if self.pending_risk is not None:
            return {"ok": False, "error": "高危命令待确认，已阻止新建会话"}
        existing = next((s for s in self.sessions if s.host.get("id") == host_id), None)
        if existing is not None:
            self.activate_session(existing.sid)
            return {"ok": True, "sid": existing.sid, "activated": True}
        return self._create_session(host)

    def _create_session(self, host):
        sid = uuid.uuid4().hex[:10]
        session = Session(host, sid, emit=self._session_emit)
        scanner = ReceiptScanner()
        self.sessions.append(session)
        self._session_index[sid] = session
        self._scanners[sid] = scanner
        self.activate_session(sid)
        self._emit_sessions()
        session.connect()
        self._status("正在连接 %s …" % session.target)
        _log_event("新建会话 · %s · %s" % (host.get("name", "?"), session.target))
        return {"ok": True, "sid": sid}

    def activate_session(self, sid):
        session = self._session_index.get(sid)
        if session is None:
            return {"ok": False, "error": "会话不存在"}
        if self.pending_risk is not None and self.pending_risk.get("sid") != sid:
            return {"ok": False, "error": "高危命令待确认，已阻止切换会话"}
        # 切走前把输入草稿留在原会话
        previous = self._active_session()
        if previous is not None and previous is not session:
            pass  # 草稿由前端按 sid 缓存，后端不存文本
        self.active_sid = sid
        self.activeChanged.emit(sid, self._active_meta())
        return {"ok": True, "sid": sid}

    def _active_meta(self):
        session = self._active_session()
        if session is None:
            return {"connected": False, "target": "", "name": "未连接",
                    "env": "", "prompt": "$ ", "receiptSupported": False,
                    "pinned": False, "bash": False}
        return {
            "connected": session.state == "connected",
            "state": session.state,
            "target": session.target,
            "name": session.host.get("name", ""),
            "env": session.host.get("env", ""),
            "prompt": "%s@%s:~$ " % (session.host.get("user", ""), session.host.get("host", "")),
            "receiptSupported": bool(session.receipt_supported),
            "pinned": bool(session.pinned),
            "bash": bool(session.shell_is_bash),
        }

    def close_session(self, sid):
        session = self._session_index.get(sid)
        if session is None:
            return {"ok": False}
        if self.pending_risk is not None and self.pending_risk.get("sid") == sid:
            self._cancel_pending_risk("会话已关闭，待确认的高危命令已取消")
        self._cancel_session_receipts(session, "会话已关闭")
        self._cancel_reconnect(sid)
        scanner = self._scanners.pop(sid, None)
        if scanner is not None:
            tail, _ = scanner.flush()
            if tail:
                self.sessionData.emit(sid, base64.b64encode(tail.encode("utf-8")).decode("ascii"))
        session.close()
        self.sessions = [s for s in self.sessions if s is not session]
        self._session_index.pop(sid, None)
        if self.active_sid == sid:
            self.active_sid = self.sessions[-1].sid if self.sessions else None
            self.activeChanged.emit(self.active_sid or "", self._active_meta())
        self._emit_sessions()
        return {"ok": True}

    def reconnect_session(self, sid, auto=False):
        session = self._session_index.get(sid)
        if session is None:
            return {"ok": False}
        if session.state in ("connecting", "connected"):
            return {"ok": False, "error": "已在连接中"}
        if auto:
            session.connect(password=session.password, auto_retry=True)
        else:
            session.auto_retry_used = False
            session.connect()
        return {"ok": True}

    def _schedule_reconnect(self, sid):
        import threading
        def run():
            time.sleep(0.8)
            if sid in self._session_index:
                self.reconnect_session(sid, auto=True)
        threading.Thread(target=run, daemon=True).start()

    def _cancel_reconnect(self, sid):
        # 自动重连是一次性定时器线程，关闭会话后由 sid 存在性校验拦截
        pass

    def provide_password(self, sid, password):
        session = self._session_index.get(sid)
        if session is None:
            return {"ok": False}
        if not password:
            session._set_state("disconnected", "已取消密码输入")
            return {"ok": True}
        session.auto_retry_used = False
        session.connect(password=password)
        return {"ok": True}

    def resolve_host_key(self, sid, accepted):
        session = self._session_index.get(sid)
        if session is not None:
            session.accept_host_key_change(accepted)
        return {"ok": True}

    def set_pinned(self, sid, pinned):
        session = self._session_index.get(sid)
        if session is not None:
            session.pinned = bool(pinned)
            self._emit_sessions()
        return {"ok": True}

    def open_external_terminal(self, sid=None):
        """用系统 ssh 客户端打开完整终端（vim/top 等全屏程序走这里）。"""
        import shlex
        import shutil
        import subprocess
        session = self._session_index.get(sid or self.active_sid)
        if session is None:
            return {"ok": False, "error": "没有活动会话"}
        host = session.host
        argv = ["ssh", "-p", str(host.get("port", 22))]
        if host.get("identityFile"):
            import os
            argv += ["-i", os.path.expanduser(host["identityFile"])]
        argv.append("%s@%s" % (host.get("user", ""), host.get("host", "")))
        try:
            import os
            if os.name == "nt":
                subprocess.Popen(["cmd.exe", "/c", "start", "SSH %s" % host.get("name", "")] + argv,
                                 creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
            elif __import__("sys").platform == "darwin":
                command = " ".join(shlex.quote(a) for a in argv)
                script = ('tell application "Terminal" to do script "%s"'
                          % command.replace("\\", "\\\\").replace('"', '\\"'))
                subprocess.Popen(["osascript", "-e", script])
            else:
                candidates = [
                    ("gnome-terminal", ["--"] + argv), ("konsole", ["-e"] + argv),
                    ("xfce4-terminal", ["-e"] + argv), ("mate-terminal", ["-e"] + argv),
                    ("tilix", ["-e"] + argv), ("xterm", ["-e"] + argv),
                    ("x-terminal-emulator", ["-e"] + argv),
                ]
                last = None
                for program, extra in candidates:
                    if not shutil.which(program):
                        continue
                    try:
                        subprocess.Popen([program] + extra)
                        break
                    except OSError as exc:
                        last = exc
                else:
                    raise last or OSError("未找到可用终端")
            self._status("已在系统终端打开 %s" % session.target)
            return {"ok": True}
        except Exception as exc:
            _log_event("打开系统终端失败：%s" % exc)
            return {"ok": False, "error": str(exc)}

    def keep_alive(self, sid=None):
        session = self._session_index.get(sid or self.active_sid)
        if session is not None:
            session.last_activity = time.monotonic()
            session.idle_warned = False
        return {"ok": True}

    # ---------------- 发送：输入 / 快捷命令 / 控制字符 ----------------
    def _send_precheck(self):
        if self.pending_risk is not None:
            self._status("高危命令待确认，请先确认或取消", 5000)
            return None
        session = self._active_session()
        if session is None or session.state != "connected":
            self._status("没有已连接的会话", 3000)
            return None
        return session

    def send_input(self, raw_text):
        session = self._send_precheck()
        if session is None:
            return {"ok": False}
        text = expand_template(str(raw_text or ""), session.host)
        if not text.strip():
            return {"ok": False}
        gate = self._risk_gate(session, text, "输入区")
        if gate is not None:
            return gate
        session.history.append(text)
        self._dispatch_text(session, text, "输入命令", strip_draft=True)
        return {"ok": True}

    def send_command(self, cid):
        session = self._send_precheck()
        if session is None:
            return {"ok": False}
        cmd = next((c for c in self.commands if c.get("id") == cid), None)
        if cmd is None:
            return {"ok": False, "error": "命令不存在"}
        body = expand_template(cmd.get("body", ""), session.host)
        gate = self._risk_gate(session, body, "快捷命令 · %s" % cmd.get("alias", ""),
                               cmd_id=cid)
        if gate is not None:
            return gate
        self.remember_command(cid)
        self._dispatch_text(session, body, "快捷命令 · %s" % cmd.get("alias", ""))
        return {"ok": True}

    def _dispatch_text(self, session, text, source, strip_draft=False):
        lines = text.splitlines()
        receipt = bool(self.ui.get("receipt", False))
        if receipt and len(lines) == 1 and lines[0].strip():
            self._send_receipt(session, lines[0], source)
        else:
            for line in lines:
                if session.send_text(line + "\n"):
                    _log_event("> %s · %s" % (source, line.replace("\r", " ")))

    def send_control(self, raw, label):
        session = self._active_session()
        if session is None or session.state != "connected":
            return {"ok": False}
        ok = session.send_text(str(raw or ""))
        if ok:
            _log_event("⌁ %s · %s" % (label, session.host.get("name", "?")))
        return {"ok": bool(ok)}

    def clear_display(self):
        self.displayCleared.emit()
        return {"ok": True}

    # ---------------- 高危闸门 ----------------
    def _risk_gate(self, session, text, source, cmd_id=None):
        """返回 None 表示可发送；否则返回给前端的拦截结果（高危确认条数据）。"""
        hits = risk_gate_info(text)
        if not hits:
            return None
        labels = [label for label, _line in hits]
        prod = session.host.get("env") == "生产"
        multiline = "\n" in text or "\r" in text
        shown = "、".join(("%s（第%d行）" % (label, line) if multiline else label)
                          for label, line in hits)
        payload = {
            "text": text, "source": source, "labels": labels, "shown": shown,
            "target": session.host.get("name", ""), "env": session.host.get("env", "未标注"),
            "requireProdConfirm": prod,
        }
        self.pending_risk = {"sid": session.sid, "text": text, "source": source,
                             "labels": labels, "cmd_id": cmd_id,
                             "requireProdConfirm": prod}
        self.riskGate.emit(payload)
        self._status("高危命令已拦截：确认后才会发送", 10000)
        return {"ok": False, "risk": True, "gate": payload}

    def cancel_risk(self):
        if self.pending_risk is not None:
            self.pending_risk = None
            self.riskClosed.emit("已取消高危命令")
            self._status("已取消高危命令")
        return {"ok": True}

    def fill_risk(self):
        """仅填入输入区，不发送；前端负责把文本放回输入框。"""
        pending = self.pending_risk
        if pending is None:
            return {"ok": False}
        text = pending["text"]
        self.pending_risk = None
        self.riskClosed.emit("已填入输入区，未发送")
        return {"ok": True, "text": text}

    def confirm_risk(self, prod_confirmed=False):
        pending = self.pending_risk
        if pending is None:
            return {"ok": False}
        if pending.get("requireProdConfirm") and not prod_confirmed:
            return {"ok": False, "error": "生产环境需勾选确认"}
        session = self._session_index.get(pending["sid"])
        # 最后一道防误发校验：活动会话必须仍是待确认目标
        if session is None or self.active_sid != pending["sid"] or session.state != "connected":
            self.pending_risk = None
            self.riskClosed.emit("目标会话已变更或断开，已取消（未发送）")
            return {"ok": False, "error": "目标会话已变更或断开"}
        text, source = pending["text"], pending["source"]
        cmd_id = pending.get("cmd_id")
        self.pending_risk = None
        _log_event("> 高危命令已确认 · %s · %s" % (session.host.get("name", "?"), text.replace("\n", " ")))
        self._dispatch_text(session, text, "高危命令 · %s" % source)
        if cmd_id:
            self.remember_command(cmd_id)
        self.riskClosed.emit("")
        return {"ok": True}

    # ---------------- 执行回执 ----------------
    def _send_receipt(self, session, command, source):
        token = uuid.uuid4().hex[:8]
        scanner = self._scanners.get(session.sid)
        if scanner is None:
            return None
        if session.receipt_supported is False:
            if not session.receipt_degrade_notified:
                session.receipt_degrade_notified = True
                self.systemMessage.emit(session.sid, "远端非 bash，已自动关闭执行回执；命令按原样发送")
            session.send_text(command + "\n")
            return None
        if not receipt_wrapper_safe(command):
            if not session.receipt_unsafe_notified:
                session.receipt_unsafe_notified = True
                self.systemMessage.emit(session.sid,
                                        "命令含注释/续行/未闭合引号，已按无回执发送")
            session.send_text(command + "\n")
            return None
        prompt = "%s@%s:~$ " % (session.host.get("user", ""), session.host.get("host", ""))
        scanner.register(token, prompt + command, time.monotonic())
        wrapped = build_receipt_wrapper(token, command)
        if session.send_text(wrapped + "\n"):
            self.pending_receipts[token] = {"sid": session.sid, "text": command,
                                            "source": source, "sent_at": time.monotonic()}
            _log_event("━ 启动 · %s · %s · %s" % (
                session.host.get("name", "?"), source, command))
            return token
        scanner.cancel(token)
        return None

    def _settle_receipt(self, sid, token, code):
        info = self.pending_receipts.pop(token, None)
        if info is None:
            return
        elapsed = time.monotonic() - info.get("sent_at", time.monotonic())
        self.receiptSettled.emit(sid, token, code, elapsed)
        _log_event("━ 结束 · %s · 退出码 %s · 耗时 %.1fs" % (
            info.get("text", ""), code if code >= 0 else "无", elapsed))
        if token in self._batch_receipts:
            name = self._batch_receipts.pop(token)
            self._status("批量回执：%s · 退出码 %s（剩余 %d 台）" % (
                name, code if code >= 0 else "无", len(self._batch_receipts)), 8000)

    def check_receipt_timeouts(self):
        """本地兜底：远端没回标记也要释放 token，不挂到断线。"""
        now = time.monotonic()
        for token, info in list(self.pending_receipts.items()):
            if now - info.get("sent_at", now) < self.RECEIPT_TIMEOUT:
                continue
            self.pending_receipts.pop(token, None)
            scanner = self._scanners.get(info.get("sid"))
            if scanner is not None:
                scanner.cancel(token)
            self.receiptSettled.emit(info.get("sid", ""), token, -1, self.RECEIPT_TIMEOUT)
            _log_event("━ 超时 · %s · 本地兜底结算" % info.get("text", ""))

    def _cancel_session_receipts(self, session, reason):
        if session is None:
            return
        for token in [t for t, i in self.pending_receipts.items() if i.get("sid") == session.sid]:
            self.pending_receipts.pop(token, None)
            scanner = self._scanners.get(session.sid)
            if scanner is not None:
                scanner.cancel(token)
            self.receiptSettled.emit(session.sid, token, -1, 0)

    def set_receipt_enabled(self, enabled):
        self.ui["receipt"] = bool(enabled)
        ui = self.settings.setdefault("ui", {})
        if isinstance(ui, dict):
            ui["receipt"] = bool(enabled)
        self._persist_settings()
        self._status("执行回执已%s" % ("开启" if enabled else "关闭"))
        return {"ok": True}

    # ---------------- 批量扇出（只读命令） ----------------
    def batch_send(self, cid, sids):
        cmd = next((c for c in self.commands if c.get("id") == cid), None)
        if cmd is None:
            return {"ok": False, "error": "命令不存在"}
        if risk_gate_info(cmd.get("body", "")):
            return {"ok": False, "error": "高危命令不允许批量执行"}
        sent = []
        for sid in sids or []:
            session = self._session_index.get(sid)
            if session is None or session.state != "connected":
                continue
            body = expand_template(cmd.get("body", ""), session.host)
            self._dispatch_text(session, body, "批量 · %s" % cmd.get("alias", ""))
            sent.append(sid)
        return {"ok": True, "sent": sent}

    def batch_targets(self):
        """返回已连接的会话列表，供前端批量选择。"""
        return [{"sid": s.sid, "name": s.host.get("name", ""), "env": s.host.get("env", "")}
                for s in self.sessions if s.state == "connected"]
