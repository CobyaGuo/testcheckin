# -*- coding: utf-8 -*-
"""SSHMap 的 pywebview 桥：前端 JS 调用 js_api 方法，后端用 Signal 推结果。

宿主为 pywebview（强制 WebView2）：
- 前端调用 window.pywebview.api.<method>(...)，返回 Promise；
- 后端推送走 window.evaluate_js 调前端全局回调 window.__smEmit；
- Signal 兼容层：.connect(cb) 本地订阅（测试可用），.emit(*args) 同时推前端。

数据层复用纯 Python 模块：common / config / exportdoc / terminal。
Api 由三个 mixin 组合：StoreMixin（配置 CRUD）、SessionMixin（会话编排），
本类负责宿主注入、bootstrap 与前端显式调用的方法（pywebview 只暴露公开方法，
故所有前端可调用方法均在此定义或由 mixin 继承）。

约定：返回给前端的数据是 JSON 字符串；推送参数是 Python 对象（宿主 json.dumps）。
"""
import time

from . import config
from .common import CFG_DIR, _log_event, rotate_log_if_needed, close_log
from .signals import Slot, Signal, _j, _parse
from .api_store import StoreMixin
from .api_sessions import SessionMixin
from .api_nav import NavMixin


def clamp_font_scale(value):
    try:
        value = int(value)
    except (TypeError, ValueError):
        return 0
    return max(-3, min(6, value))


class Api(SessionMixin, StoreMixin, NavMixin):
    # ---- 状态 / 数据 ----
    statusChanged = Signal()       # text, ms
    toast = Signal()               # message, level
    storeChanged = Signal()        # 配置落盘后
    scopeChanged = Signal()        # scope payload（导航/搜索变化）
    activeChanged = Signal()       # sid, meta
    displayCleared = Signal()      # 清屏（无参）

    # ---- 会话 / 终端 ----
    sessionsChanged = Signal()     # sessions payload
    sessionState = Signal()        # sid, state, reason, meta
    sessionData = Signal()         # sid, b64_text（xterm.write）
    systemMessage = Signal()       # sid, text
    passwordNeeded = Signal()      # sid
    hostKeyChanged = Signal()      # sid, hostname, old_fp, new_fp
    receiptSettled = Signal()      # sid, token, code, elapsed

    # ---- 高危闸门 ----
    riskGate = Signal()            # payload
    riskClosed = Signal()          # message

    def __init__(self, parent=None):
        self._front_emit = None
        self._dialog = None
        self.hosts, host_warnings = config.load_hosts()
        self.commands, cmd_warnings = config.load_commands()
        self.settings, setting_warnings = config.load_settings()
        self.warnings = list(host_warnings) + list(cmd_warnings) + list(setting_warnings)
        ui = self.settings.get("ui") if isinstance(self.settings.get("ui"), dict) else {}
        self.ui_layout = dict(ui)
        self._init_sessions()          # SessionMixin 初始化会话态
        self.nav_scope = {"kind": "all", "key": ""}
        self.search_text = ""
        self.host_filter = ""
        rotate_log_if_needed()
        _log_event("SSHMap(WebView2) 启动：%d 主机 / %d 命令" %
                   (len(self.hosts), len(self.commands)))

    # ---------------- 宿主注入 ----------------
    def set_front_emit(self, fn):
        self._front_emit = fn

    def set_dialog(self, fn):
        self._dialog = fn

    def _emit_to_front(self, name, args):
        if self._front_emit:
            self._front_emit(name, args)

    # ---------------- 引导 ----------------
    @Slot(result=str)
    def bootstrap(self):
        """一次性把配置、UI 状态、派生数据与会话态交给前端。"""
        theme = self.ui_layout.get("theme", "dark")
        if theme not in ("dark", "light"):
            theme = "dark"
        # 苹果皮肤默认开启；仅显式保存 standard 才回退经典皮肤
        skin = self.ui_layout.get("skin", "apple")
        if skin not in ("apple", "standard"):
            skin = "apple"
        return _j({
            "hosts": self.hosts,
            "commands": self.commands,
            "settings": self.settings,
            "warnings": list(self.warnings),
            "ui": {
                "theme": theme,
                "skin": skin,
                "emojiIcons": self.ui_layout.get("emojiIcons", ""),
                "fontScale": clamp_font_scale(self.ui_layout.get("fontScale", 0)),
                "splitterRatio": self.ui_layout.get("splitterRatio", []),
                "maximized": bool(self.ui_layout.get("maximized", False)),
                "navExpanded": self.ui_layout.get("navExpanded", {}),
                "navSelected": self.ui_layout.get("navSelected", ""),
                "hostPaneVisible": bool(self.ui_layout.get("hostPaneVisible", True)),
                "detailPaneVisible": bool(self.ui_layout.get("detailPaneVisible", True)),
                "drawerExpanded": bool(self.ui_layout.get("drawerExpanded", False)),
                "dockVisible": bool(self.ui_layout.get("dockVisible", False)),
                "receipt": bool(self.ui_layout.get("receipt", False)),
            },
            "configDir": str(CFG_DIR),
        })

    # ---------------- 前端显式调用方法（pywebview 只暴露公开方法） ----------------
    # 配置存储（StoreMixin）
    @Slot(result=str)
    def derivedData(self):
        return _j(self.derived_data())

    @Slot(result=str)
    def stats(self):
        return _j(self.build_stats())

    @Slot(result=str)
    def navTree(self):
        return _j(self.nav_tree())

    @Slot(str, str, result=str)
    def setScope(self, scope_json, search=""):
        """前端选中导航节点/输入搜索后调用：后端记住口径并回推过滤结果。"""
        scope = _parse(scope_json, {"kind": "all", "key": ""})
        if not isinstance(scope, dict):
            scope = {"kind": "all", "key": ""}
        self.nav_scope = scope
        self.search_text = str(search or "")
        self.scopeChanged.emit(self._scope_payload())
        return _j(self._scope_payload())

    def _scope_payload(self):
        return {
            "scope": dict(self.nav_scope),
            "hosts": self.visible_hosts(search=self.search_text),
            "commands": self.visible_commands(search=self.search_text),
        }

    @Slot(str, result=str)
    def setHostFilter(self, text):
        self.host_filter = str(text or "")
        hosts = self.visible_hosts()
        words = self.host_filter.lower().split()
        if words:
            hosts = [h for h in hosts if all(
                w in " ".join(str(v) for v in (
                    h.get("name", ""), h.get("host", ""), h.get("user", ""),
                    h.get("env", ""), " ".join(h.get("tags", [])), h.get("note", ""))).lower()
                for w in words)]
        return _j({"hosts": hosts, "total": len(self.hosts)})

    @Slot(str, result=str)
    def upsertHost(self, host_json):
        return _j(self.upsert_host(_parse(host_json, {})))

    @Slot(str, result=str)
    def deleteHost(self, hid):
        return _j(self.delete_host(hid))

    @Slot(str, result=str)
    def upsertCommand(self, cmd_json):
        return _j(self.upsert_command(_parse(cmd_json, {})))

    @Slot(str, result=str)
    def deleteCommand(self, cid):
        return _j(self.delete_command(cid))

    @Slot(str, str, result=str)
    def persistState(self, settings_json, ui_json):
        return _j(self.persist_state(settings_json, ui_json))

    @Slot(str, result=str)
    def rememberCommand(self, cid):
        return _j(self.remember_command(cid))

    @Slot(result=str)
    def exportDocument(self, fmt="md"):
        return _j(self.export_document(fmt))

    @Slot(result=str)
    def newHostId(self):
        return _j({"id": self.new_host_id()})

    @Slot(result=str)
    def newCommandId(self):
        return _j({"id": self.new_command_id()})

    # 会话编排（SessionMixin）
    @Slot(str, result=str)
    def openHost(self, host_id):
        return _j(self.open_host(host_id))

    @Slot(str, result=str)
    def activateSession(self, sid):
        return _j(self.activate_session(sid))

    @Slot(str, result=str)
    def closeSession(self, sid):
        return _j(self.close_session(sid))

    @Slot(str, bool, result=str)
    def reconnectSession(self, sid, auto=False):
        return _j(self.reconnect_session(sid, auto=auto))

    @Slot(str, str, result=str)
    def providePassword(self, sid, password):
        return _j(self.provide_password(sid, password))

    @Slot(str, bool, result=str)
    def resolveHostKey(self, sid, accepted):
        return _j(self.resolve_host_key(sid, accepted))

    @Slot(str, bool, result=str)
    def setPinned(self, sid, pinned):
        return _j(self.set_pinned(sid, pinned))

    @Slot(result=str)
    def keepAlive(self):
        return _j(self.keep_alive(self.active_sid))

    @Slot(result=str)
    def openExternalTerminal(self):
        return _j(self.open_external_terminal(self.active_sid))

    @Slot(str, result=str)
    def setUiState(self, ui_json):
        """主题/字体/布局/pane 可见性等 UI 状态整体落盘。"""
        ui = _parse(ui_json, None)
        if not isinstance(ui, dict):
            return _j({"ok": False})
        ui = self._merge_window_geometry(ui)
        self.ui_layout.update(ui)
        self.settings["ui"] = dict(self.ui_layout)
        self.ui = dict(self.ui_layout)
        ok = self._persist_settings()
        return _j({"ok": ok})

    @Slot(str, result=str)
    def sendInput(self, text):
        return _j(self.send_input(text))

    @Slot(str, result=str)
    def sendCommand(self, cid):
        return _j(self.send_command(cid))

    @Slot(str, str, result=str)
    def sendControl(self, raw, label):
        return _j(self.send_control(raw, label))

    @Slot(result=str)
    def clearDisplay(self):
        return _j(self.clear_display())

    @Slot(result=str)
    def cancelRisk(self):
        return _j(self.cancel_risk())

    @Slot(result=str)
    def fillRisk(self):
        return _j(self.fill_risk())

    @Slot(bool, result=str)
    def confirmRisk(self, prod_confirmed=False):
        return _j(self.confirm_risk(prod_confirmed))

    @Slot(result=str)
    def checkReceiptTimeouts(self):
        self.check_receipt_timeouts()
        return _j({"ok": True})

    @Slot(bool, result=str)
    def setReceiptEnabled(self, enabled):
        return _j(self.set_receipt_enabled(enabled))

    @Slot(str, str, result=str)
    def batchSend(self, cid, sids_json):
        return _j(self.batch_send(cid, _parse(sids_json, [])))

    @Slot(result=str)
    def batchTargets(self):
        return _j(self.batch_targets())

    def save_window_geometry(self, geometry):
        """宿主关闭时落盘原生窗口几何（w/h/x/y/maximized）。

        与前端 setUiState 分开：前端只写布局/pane 可见性，窗口真实尺寸与
        最大化状态由原生窗口在关闭时读取，避免被 JS 视口尺寸覆盖。
        """
        if not isinstance(geometry, dict) or not geometry:
            return _j({"ok": False})
        try:
            for key in ("w", "h", "x", "y", "maximized"):
                if key in geometry:
                    self.ui_layout[key] = geometry[key]
            self.settings["ui"] = dict(self.ui_layout)
            return _j({"ok": self._persist_settings()})
        except Exception:
            return _j({"ok": False})

    # ---------------- 内部工具 ----------------
    def _persist_settings(self):
        err = config.save_settings(self.settings)
        if err:
            _log_event("设置保存失败：%s" % err)
        return not err

    def _status(self, text, ms=5000):
        self.statusChanged.emit(text, ms)

    @Slot(result=str)
    def close(self):
        """窗口关闭：会话收尾 + UI 状态落盘 + 日志收尾。"""
        for sid in list(self._session_index):
            try:
                self.close_session(sid)
            except Exception as exc:
                _log_event("关闭会话 %s 失败：%s" % (sid, exc))
        try:
            self._persist_settings()
        except Exception as exc:
            _log_event("关闭时保存设置失败：%s" % exc)
        close_log()
        return _j({"ok": True})
