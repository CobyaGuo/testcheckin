# -*- coding: utf-8 -*-
"""SSHMap：SSH 会话层（去 Qt 版）。

旧 Qt 版的简化 VT TerminalView（SGR 颜色 / \\r 覆盖 / 清屏）已删除：
pywebview 版由前端 xterm.js 原生处理全部终端转义序列，后端只负责收发字节。

Session 是纯 Python：读线程收到字节后通过注入的 emit 回调推给 Api → 前端。
known_hosts 采用进程内互斥 + 同目录临时文件原子替换，多会话并发不互相截断。
"""
import base64
import os
import tempfile
import threading
import time
from pathlib import Path

from .common import (
    KNOWN_HOSTS_PATH, CONNECT_TIMEOUT, KEEPALIVE_SECONDS, RECV_SIZE,
    _get_paramiko, _log_event,
)

# known_hosts 进程内互斥 + 同目录临时文件 replace：多会话并发保存不互相截断。
_HOST_KEYS_LOCK = threading.RLock()
HOST_KEY_CONFIRM_TIMEOUT = 15          # 无 UI 通道时最多等这么久，超时按拒绝处理


def emit_noop(name, args):
    """未注入宿主时的默认推送：静默（离线测试 / 无窗口场景）。"""
    pass


def save_host_keys_atomic(keys, path):
    """同目录临时文件 → fsync → os.replace，带进程内互斥。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _HOST_KEYS_LOCK:
        fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
        os.close(fd)
        try:
            keys.save(tmp)
            with open(tmp, "rb+") as fh:
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass


class Session:
    """单个 SSH 连接：连接状态机 + 收发线程 + 回执/探测元数据。

    信号通过 self.emit(name, args) 注入（Api 绑定为前端推送 + 本地状态更新）：
    - sessionState(sid, state, reason, meta)
    - sessionData(sid, b64_bytes)       base64 编码的原始字节，前端 xterm.write
    - passwordNeeded(sid)
    - hostKeyChanged(sid, hostname, old_fp, new_fp)
    """

    def __init__(self, host, sid, emit=None):
        self.host = dict(host)
        self.sid = sid
        self.emit = emit or emit_noop
        self.client = None
        self.channel = None
        self.state = "connecting"
        self.reason = ""
        self.password = None                     # 仅内存保存，不落盘
        self.auto_retry_used = False
        self.connected_at = None
        self.connect_ms = 0
        self.last_activity = time.monotonic()
        self.draft = ""                          # 每会话独立输入草稿
        self.history = []                        # 每会话独立输入历史（内存）
        self.pinned = False                      # 钉住豁免空闲自动断开
        self.idle_warned = False
        self.shell_is_bash = None
        self.receipt_supported = True
        self.receipt_degrade_notified = False
        self.receipt_unsafe_notified = False
        self._host_key_decision = None           # {"event": Event, "accepted": bool}
        self._stop = threading.Event()
        self._reader = None

    @property
    def target(self):
        return "%s@%s:%s" % (self.host["user"], self.host["host"], self.host["port"])

    def _emit(self, name, *args):
        try:
            self.emit(name, list(args))
        except Exception:
            pass

    def _meta(self):
        return {
            "target": self.target,
            "connectMs": self.connect_ms,
            "bash": bool(self.shell_is_bash),
            "pinned": bool(self.pinned),
        }

    def _set_state(self, state, reason=""):
        self.state = state
        self.reason = reason
        self._emit("sessionState", self.sid, state, reason, self._meta())

    def _auth_failure(self, exc):
        p = _get_paramiko()
        if p is not None:
            cls = getattr(p, "AuthenticationException", None)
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
        threading.Thread(target=self._connect_worker, args=(password, auto_retry),
                         daemon=True).start()

    def _make_host_key_policy(self, paramiko):
        """新密钥记日志后接收；已记录主机指纹变化必须确认，绝不静默接受。"""
        port = self.host.get("port", 22)
        session = self
        ssh_error = getattr(paramiko, "SSHException", RuntimeError)

        class _GuardedAutoAdd(paramiko.AutoAddPolicy):
            @staticmethod
            def _fingerprint(key):
                try:
                    return key.get_fingerprint().hex()
                except Exception:
                    return ""

            def _confirm_change(self, client, hostname, key, fp):
                old_fp = ""
                try:
                    known = client.get_host_keys().lookup(hostname, key.get_name())
                    if known is not None:
                        old_fp = self._fingerprint(known)
                except Exception:
                    old_fp = ""
                if not old_fp or old_fp == fp:
                    return
                decision = {"event": threading.Event(), "accepted": False}
                session._host_key_decision = decision
                session._emit("hostKeyChanged", session.sid, hostname, old_fp, fp)
                # 无 UI 通道/用户不响应时按拒绝处理，绝不回落到自动接受。
                decision["event"].wait(HOST_KEY_CONFIRM_TIMEOUT)
                if not decision["accepted"]:
                    _log_event("⚠ 主机 %s 密钥指纹由 %s 变为 %s，已拒绝连接（未自动接受）"
                               % (hostname, old_fp, fp))
                    raise ssh_error("主机密钥指纹变更，已拒绝自动接受：%s" % hostname)
                _log_event("⚠ 用户确认接受主机 %s 的密钥指纹变更 %s → %s"
                           % (hostname, old_fp, fp))

            def missing_host_key(self, client, hostname, key):
                fp = self._fingerprint(key)
                self._confirm_change(client, hostname, key, fp)
                _log_event("🔑 首次连接新主机 %s:%s，已自动接收密钥（指纹 %s）"
                           % (hostname, port, fp))
                return super().missing_host_key(client, hostname, key)

            def changed_host_key(self, client, hostname, key):
                fp = self._fingerprint(key)
                self._confirm_change(client, hostname, key, fp)
                return super().changed_host_key(client, hostname, key)

        return _GuardedAutoAdd()

    @staticmethod
    def _probe_bash(client):
        """连接时探测远端登录 shell，避免把 bash 回执包装发给 cmd/PowerShell。"""
        try:
            stdin, stdout, stderr = client.exec_command("echo $0", timeout=5)
            out = stdout.read(256).decode("utf-8", "replace").strip().lower()
            stdin.close()
            stdout.close()
            stderr.close()
            return ("bash" in out) or out.endswith("/sh") or out == "sh"
        except Exception:
            return False

    def _connect_worker(self, password, auto_retry):
        p = _get_paramiko()
        if p is None:
            self._set_state("disconnected", "未安装 paramiko（请 pip install paramiko）")
            return
        client = p.SSHClient()
        try:
            if KNOWN_HOSTS_PATH.exists():
                client.load_host_keys(str(KNOWN_HOSTS_PATH))  # 坏的 known_hosts 不阻断连接
        except Exception as exc:
            _log_event("known_hosts 读取失败，已忽略：%s" % exc)
        try:
            client.set_missing_host_key_policy(self._make_host_key_policy(p))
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
            self.shell_is_bash = self._probe_bash(client)
            self.receipt_supported = self.shell_is_bash
            _log_event("远端 shell 探测：%s；执行回执%s" % (
                "bash" if self.shell_is_bash else "非 bash",
                "可用" if self.receipt_supported else "已自动关闭"))
            channel = client.invoke_shell(term="xterm", width=200, height=50)
            try:
                save_host_keys_atomic(client.get_host_keys(), KNOWN_HOSTS_PATH)
            except Exception as exc:
                _log_event("known_hosts 保存失败：%s" % exc)
        except Exception as exc:
            try:
                client.close()
            except Exception:
                pass
            if self._auth_failure(exc) and not self.host.get("identityFile"):
                if password is not None and self.password and not auto_retry:
                    self._set_state("disconnected", "认证失败：%s" % exc)
                    self._emit("passwordNeeded", self.sid)
                elif self.password and not self.auto_retry_used and not auto_retry:
                    self.auto_retry_used = True
                    self._connect_worker(self.password, True)
                else:
                    self._set_state("disconnected", "需要密码：%s" % exc)
                    self._emit("passwordNeeded", self.sid)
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
            self._emit("sessionData", self.sid, base64.b64encode(data).decode("ascii"))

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
        except Exception as exc:
            _log_event("关闭通道失败 · %s：%s" % (self.host.get("name", "?"), exc))
        try:
            if self.client is not None:
                self.client.close()
        except Exception as exc:
            _log_event("关闭 SSH 客户端失败 · %s：%s" % (self.host.get("name", "?"), exc))

    def close(self, deadline=None):
        """收尾 reader；批量关闭时共享 deadline，避免 N×0.5s 串行等待。"""
        self._stop.set()
        self.close_resources()
        reader = self._reader
        if reader is not None and reader.is_alive() and reader is not threading.current_thread():
            timeout = 0.5 if deadline is None else max(0.0, deadline - time.monotonic())
            if timeout:
                reader.join(timeout)

    def accept_host_key_change(self, accepted):
        """前端对 hostKeyChanged 的应答：放行或拒绝等待中的连接线程。"""
        d = self._host_key_decision
        if d is not None:
            d["accepted"] = bool(accepted)
            d["event"].set()
