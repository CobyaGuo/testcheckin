# -*- coding: utf-8 -*-
"""Api 的配置存储 mixin：主机/命令 CRUD、设置落盘、派生索引、导出。

与 Api 主类组合（Api(StoreMixin, ...)），共享 self.hosts/commands/settings。
所有写操作经 config.save_json 原子落盘；路径常量取 config 模块（便于测试 patch）。
"""
import time

from . import config
from .common import _log_event, expand_template
from .signals import _parse


class StoreMixin:
    # ---------------- 配置落盘 ----------------
    def save_hosts(self):
        err = config.save_json(config.HOSTS_PATH,
                               {"version": 1, "hosts": self.hosts})
        if err:
            _log_event("主机配置保存失败：%s" % err)
        else:
            self.storeChanged.emit()
        return not err

    def save_commands(self):
        err = config.save_json(config.COMMANDS_PATH,
                               {"version": 1, "commands": self.commands})
        if err:
            _log_event("命令库保存失败：%s" % err)
        else:
            self.storeChanged.emit()
        return not err

    # ---------------- 新 ID ----------------
    def new_host_id(self):
        used = {h.get("id", "") for h in self.hosts}
        i = 1
        while ("h%02d" % i) in used or ("h%d" % i) in used:
            i += 1
        return "h%02d" % i

    def new_command_id(self):
        return config.unique_id(self.commands)

    def new_setting_id(self, kind):
        pool = self.settings.get(kind)
        pool = pool if isinstance(pool, list) else []
        return config.unique_setting_id(pool, kind[0])

    # ---------------- 主机 CRUD ----------------
    def upsert_host(self, host):
        """新增或更新主机（按 id），落盘并回写前端。"""
        host = dict(host or {})
        hid = str(host.get("id", "")).strip() or self.new_host_id()
        host["id"] = hid
        host.setdefault("port", 22)
        host.setdefault("tags", [])
        host.setdefault("env", "未标注")
        host.setdefault("note", "")
        host.setdefault("identityFile", "")
        for i, old in enumerate(self.hosts):
            if old.get("id") == hid:
                self.hosts[i] = host
                break
        else:
            self.hosts.append(host)
        ok = self.save_hosts()
        return {"ok": ok, "host": host}

    def delete_host(self, hid):
        before = len(self.hosts)
        self.hosts = [h for h in self.hosts if h.get("id") != hid]
        ok = self.save_hosts()
        return {"ok": ok, "deleted": before - len(self.hosts)}

    # ---------------- 命令 CRUD ----------------
    def upsert_command(self, cmd):
        cmd = dict(cmd or {})
        cid = str(cmd.get("id", "")).strip() or self.new_command_id()
        cmd["id"] = cid
        for key in ("body", "alias", "note"):
            cmd.setdefault(key, "")
        for key in ("tags", "envs"):
            cmd.setdefault(key, [])
        cmd.setdefault("starred", False)
        cmd.setdefault("readonly", False)
        for i, old in enumerate(self.commands):
            if old.get("id") == cid:
                self.commands[i] = cmd
                break
        else:
            self.commands.append(cmd)
        ok = self.save_commands()
        return {"ok": ok, "command": cmd}

    def delete_command(self, cid):
        before = len(self.commands)
        self.commands = [c for c in self.commands if c.get("id") != cid]
        # 同步清理最近使用与统计
        self.settings["recent_ids"] = [x for x in self.settings.get("recent_ids", [])
                                       if x != cid] if isinstance(self.settings.get("recent_ids"), list) else []
        usage = self.settings.get("usage")
        if isinstance(usage, dict):
            usage.pop(cid, None)
        self._persist_settings()
        ok = self.save_commands()
        return {"ok": ok, "deleted": before - len(self.commands)}

    # ---------------- 设置/使用统计 ----------------
    _WINDOW_GEOMETRY_KEYS = ("w", "h", "x", "y", "maximized")

    def _merge_window_geometry(self, ui):
        """前端提交 ui 时保留后端已落盘的窗口真实几何，防止被 JS 视口覆盖。

        窗口 w/h/x/y/maximized 由原生窗口在关闭时读取并写入 ui_layout；前端
        （bootstrap 持有的旧镜像）不能写回这些字段，否则会冲掉真实记忆。
        """
        if not isinstance(ui, dict):
            return ui
        for key in self._WINDOW_GEOMETRY_KEYS:
            if key in self.ui_layout:
                ui[key] = self.ui_layout[key]
        return ui

    def persist_state(self, settings_json=None, ui_json=None):
        """前端整体回写 settings / ui（前端持有内存态，落盘由后端负责）。"""
        if settings_json:
            parsed = _parse(settings_json, None)
            if isinstance(parsed, dict):
                self.settings = parsed
        if ui_json:
            ui = _parse(ui_json, None)
            if isinstance(ui, dict):
                ui = self._merge_window_geometry(ui)
                self.settings["ui"] = ui
                self.ui_layout = dict(ui)
        err = config.save_settings(self.settings)
        if err:
            _log_event("设置保存失败：%s" % err)
            return {"ok": False, "error": str(err)}
        self.storeChanged.emit()
        return {"ok": True}

    def remember_command(self, cid):
        """发送一条命令后累计 usage + 最近使用（30 条）。"""
        if cid in self.recent_ids:
            self.recent_ids.remove(cid)
        self.recent_ids.insert(0, cid)
        self.recent_ids = self.recent_ids[:30]
        usage = self.settings.setdefault("usage", {})
        row = usage.get(cid) if isinstance(usage.get(cid), dict) else {}
        row["count"] = int(row.get("count", 0)) + 1
        row["last_ts"] = time.time()
        usage[cid] = row
        self.settings["recent_ids"] = list(self.recent_ids)
        self._persist_settings()
        return {"ok": True, "count": row["count"]}

    # ---------------- 派生数据（供前端导航/统计渲染） ----------------
    def derived_data(self):
        settings = self.settings
        return {
            "tagStats": config.build_tag_stats(self.hosts, self.commands, settings),
            "sets": config.all_sets(settings),
            "smarts": settings.get("smarts", []) if isinstance(settings.get("smarts"), list) else [],
            "recentIds": list(self.recent_ids),
            "frequentIds": self._frequent_ids(),
        }

    def _frequent_ids(self):
        usage = self.settings.get("usage")
        if not isinstance(usage, dict):
            return []
        pairs = [(cid, int(row.get("count", 0))) for cid, row in usage.items()
                 if isinstance(row, dict)]
        pairs.sort(key=lambda x: (-x[1], x[0]))
        return [cid for cid, _ in pairs[:8]]

    # ---------------- 导出 ----------------
    def export_document(self, fmt="md"):
        try:
            from .exportdoc import render
            text = render(self.hosts, self.commands, self.settings,
                          fmt="html" if fmt == "html" else "md")
            return {"ok": True, "text": text}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
