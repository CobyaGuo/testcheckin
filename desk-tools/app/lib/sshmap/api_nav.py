# -*- coding: utf-8 -*-
"""Api 的导航/筛选 mixin：构建九分区导航树 + 按 scope/搜索过滤主机与命令。

口径与原 Qt 版一致：
- 「选中范围即列表口径」：导航树选中的 kind/key 决定中栏命令与第二栏主机；
- 主机列表只按标签/集合/环境/单主机/会话过滤，命令类范围不改主机列表；
- 多关键词空格分隔 AND，命中别名/命令体/备注/标签/主机。
"""
from . import config
from .common import risk_labels, ENV_CHOICES
from .config import tag_prefix_match, command_allowed

MAX_COMMAND_RESULTS = 2000


class NavMixin:
    # ---------------- 全库总览统计 ----------------
    def build_stats(self):
        """全库口径统计（与选中项无关），每项附 tooltip 说明。"""
        settings = self.settings
        usage = settings.get("usage") if isinstance(settings.get("usage"), dict) else {}
        sets = config.all_sets(settings)
        smarts = settings.get("smarts") if isinstance(settings.get("smarts"), list) else []
        stats = config.build_tag_stats(self.hosts, self.commands, settings)
        risk_count = sum(1 for c in self.commands if len(self.risk_summary(c.get("body", ""))))
        return {
            "commands": {"value": len(self.commands), "tip": "命令库全部条目，不受筛选影响"},
            "hosts": {"value": len(self.hosts), "tip": "主机库全部条目（含未连接）"},
            "sessions": {"value": len(self.sessions), "tip": "当前打开的全部会话"},
            "online": {"value": sum(1 for s in self.sessions if s.state == "connected"),
                       "tip": "状态为 connected 的会话数"},
            "tags": {"value": len(stats), "tip": "主机与命令标签并集（含父层级）"},
            "sets": {"value": len(sets), "tip": "全部收藏集（含子集合）"},
            "smarts": {"value": len(smarts), "tip": "全部智能视图规则"},
            "risk": {"value": risk_count, "tip": "命令体命中高危词表的条目数"},
            "usage": {"value": sum(int(v.get("count", 0)) for v in usage.values()
                                   if isinstance(v, dict)), "tip": "命令库累计发送次数"},
            "recent": {"value": len(self.recent_ids), "tip": "持久化的最近使用命令数"},
        }

    def risk_summary(self, text):
        from .common import risk_labels
        return risk_labels(text)

    # ---------------- 导航树 ----------------
    def nav_tree(self):
        """返回九分区导航树（每分区 nodes 列表，节点含 kind/key/path/count/note）。"""
        stats = config.build_tag_stats(self.hosts, self.commands, self.settings)
        sets = config.all_sets(self.settings)
        smarts = [s for s in self.settings.get("smarts", [])
                  if isinstance(s, dict)] if isinstance(self.settings.get("smarts"), list) else []
        cmd_by_id = {c.get("id", ""): c for c in self.commands}
        host_by_id = {h.get("id", ""): h for h in self.hosts}
        freq = self._frequent_ids()

        def cmd_node(cmd, path, scope, derived=False):
            return {"label": cmd.get("alias", ""), "kind": "cmd", "key": cmd.get("id", ""),
                    "path": path, "icon": "risk" if risk_labels(cmd.get("body", "")) else "cmd",
                    "count": self._run_count(cmd["id"]) or None, "suffix": "×",
                    "derived": derived, "note": cmd.get("note", ""), "scope": scope}

        def host_node(host, path, scope):
            return {"label": host.get("name", ""), "kind": "host", "key": host.get("id", ""),
                    "path": path, "icon": "folder", "note": host.get("note", ""), "scope": scope}

        def set_node(node, parent_path, seen):
            sid = node.get("id") or node.get("name", "")
            path = parent_path + "." + sid
            scope = {"kind": "set", "key": sid}
            result = {"label": node.get("name", "未命名"), "kind": "set", "key": sid,
                      "path": path, "icon": "sets",
                      "count": len(config.set_member_ids(sets, sid)),
                      "note": node.get("note", ""), "scope": scope, "children": []}
            for child in config.set_children(sets, sid):
                if child.get("id") in seen:
                    continue
                seen.add(child.get("id"))
                result["children"].append(set_node(child, path, seen))
            for member in node.get("members", []):
                if not isinstance(member, dict):
                    continue
                mid = member.get("id", "")
                if member.get("kind") == "cmd" and mid in cmd_by_id:
                    result["children"].append(cmd_node(cmd_by_id[mid], path + "." + mid, scope))
                elif member.get("kind") == "host" and mid in host_by_id:
                    result["children"].append(host_node(host_by_id[mid], path + "." + mid, scope))
            return result

        seen_sets = set()
        set_nodes = [set_node(node, "sets", seen_sets) for node in sets
                     if not node.get("parent") and node.get("id") not in seen_sets
                     and not seen_sets.add(node.get("id"))]

        smart_nodes = [{
            "label": s.get("name", "未命名"), "kind": "smart", "key": s.get("id", ""),
            "path": "smart." + s.get("id", ""), "icon": "smarts",
            "count": sum(1 for c in self.commands if config.smart_match(c, s.get("expr", ""))),
            "note": s.get("note", ""), "scope": {"kind": "smart", "key": s.get("id", "")},
        } for s in smarts]

        # 标签：扁平→层级父子
        tag_nodes = []
        for name in sorted(stats):
            row = stats[name]
            tag_nodes.append({
                "label": name.rsplit("/", 1)[-1], "kind": "tag", "key": name,
                "path": "tags." + name, "icon": "tag",
                "count": row["hosts"] + row["commands"], "note": row.get("note", ""),
                "scope": {"kind": "tag", "key": name},
            })
        by_path = {n["path"]: n for n in tag_nodes}
        roots = []
        for node in tag_nodes:
            full = node["key"]
            if "/" in full:
                parent = by_path.get("tags." + full.rsplit("/", 1)[0])
                if parent is not None:
                    parent.setdefault("children", []).append(node)
                    continue
            roots.append(node)

        by_env = {}
        for h in self.hosts:
            by_env.setdefault(h.get("env", "未标注"), []).append(h)
        env_nodes = []
        for env in ENV_CHOICES:
            if env not in by_env:
                continue
            group = {"label": env, "kind": "env", "key": env, "path": "hosts." + env,
                     "icon": "folder", "count": len(by_env[env]),
                     "scope": {"kind": "env", "key": env},
                     "children": [host_node(h, "hosts.%s.%s" % (env, h["id"]),
                                            {"kind": "host", "key": h["id"]}) for h in by_env[env]]}
            env_nodes.append(group)

        session_nodes = [{
            "label": s.host.get("name", ""), "kind": "session", "key": s.sid,
            "path": "sessions." + s.sid, "icon": "terminal",
            "note": s.host.get("note", ""),
            "scope": {"kind": "sessions", "key": s.host.get("id", "")},
        } for s in self.sessions]

        freq_nodes = [cmd_node(cmd_by_id[cid], "freq." + cid,
                               {"kind": "frequent", "key": ""}, derived=True)
                      for cid in freq if cid in cmd_by_id]
        recent_nodes = [cmd_node(cmd_by_id[cid], "recent." + cid,
                                 {"kind": "recent", "key": ""}, derived=True)
                        for cid in self.recent_ids if cid in cmd_by_id]

        groups = {}
        for c in self.commands:
            groups.setdefault(c.get("tags", [c.get("tags", [""])[0]])[0]
                              if c.get("tags") else "其他", []).append(c)
        all_nodes = []
        for tag in sorted(groups):
            scope = {"kind": "group", "key": tag}
            all_nodes.append({
                "label": tag, "kind": "group", "key": tag, "path": "all." + tag,
                "icon": "tag", "count": len(groups[tag]), "scope": scope,
                "children": [cmd_node(c, "all.%s.%s" % (tag, c["id"]), scope, derived=True)
                             for c in groups[tag]],
            })

        def section(key, label, icon, count, nodes, default_open):
            return {"id": key, "label": label, "icon": icon, "count": count,
                    "defaultOpen": bool(default_open), "nodes": nodes}

        return [
            section("frequent", "常用", "freq", len(freq_nodes), freq_nodes, True),
            section("recent", "最近", "recent", len(recent_nodes), recent_nodes, False),
            section("sets", "收藏集 · 工作区", "sets",
                    sum(len(config.set_member_ids(sets, s.get("id", ""))) for s in sets),
                    set_nodes, True),
            section("smarts", "智能视图", "smarts",
                    sum(n["count"] or 0 for n in smart_nodes), smart_nodes, False),
            section("tags", "标签 · 命令分类", "tags",
                    sum(1 for c in self.commands if c.get("tags")), roots, bool(stats)),
            section("hosts", "主机 · 连接目标", "hosts", len(self.hosts), env_nodes, True),
            section("sessions", "活动会话", "sessions", len(session_nodes), session_nodes, False),
            section("all", "全部命令", "commands", len(self.commands), all_nodes, False),
            section("stats", "总览统计", "stats", None, [], False),
        ]

    def _run_count(self, cid):
        info = self.settings.get("usage", {}).get(cid) if isinstance(
            self.settings.get("usage"), dict) else None
        return int(info.get("count", 0)) if isinstance(info, dict) else 0

    # ---------------- scope 过滤 ----------------
    def visible_hosts(self, scope=None, search=""):
        scope = scope or self.nav_scope
        kind, key = scope.get("kind", "all"), scope.get("key", "")
        if kind == "tag":
            items = [h for h in self.hosts
                     if any(tag_prefix_match(t, key) for t in h.get("tags", []))]
        elif kind == "tags":
            items = [h for h in self.hosts if h.get("tags")]
        elif kind in ("set", "sets"):
            sets = config.all_sets(self.settings)
            targets = [key] if kind == "set" else [s.get("id", "") for s in sets]
            pairs = [p for sid in targets for p in config.set_member_ids(sets, sid)]
            ids = {hid for k, hid in pairs if k == "host"}
            items = [h for h in self.hosts if h.get("id") in ids]
        elif kind == "env":
            items = [h for h in self.hosts if h.get("env", "") == key]
        elif kind == "host":
            items = [h for h in self.hosts if h.get("id") == key]
        elif kind == "sessions":
            ids = {s.host.get("id") for s in self.sessions}
            if key:
                ids = {hid for hid in ids if hid == key}
            items = [h for h in self.hosts if h.get("id") in ids]
        else:
            items = list(self.hosts)   # 命令类范围不改主机列表
        words = (search or "").lower().split()
        if words:
            items = [h for h in items if all(
                w in " ".join(str(v) for v in (
                    h.get("name", ""), h.get("host", ""), h.get("user", ""),
                    h.get("env", ""), " ".join(h.get("tags", [])), h.get("note", ""))).lower()
                for w in words)]
        return items

    def visible_commands(self, scope=None, search=""):
        scope = scope or self.nav_scope
        kind, key = scope.get("kind", "all"), scope.get("key", "")
        active = self._active_session()
        env = active.host.get("env", "") if active is not None else ""
        items = [c for c in self.commands if command_allowed(c, env)]
        if kind == "tag":
            items = [c for c in items
                     if any(tag_prefix_match(t, key) for t in c.get("tags", []))]
        elif kind == "group":
            items = [c for c in items if key in (c.get("tags") or [])]
        elif kind == "frequent":
            ids = set(self._frequent_ids())
            items = [c for c in items if c["id"] in ids]
        elif kind == "recent":
            items = [c for c in items if c["id"] in self.recent_ids]
        elif kind == "set":
            pairs = config.set_member_ids(config.all_sets(self.settings), key)
            ids = {cid for k, cid in pairs if k == "cmd"}
            items = [c for c in items if c["id"] in ids]
        elif kind == "smart":
            smart = next((s for s in self.settings.get("smarts", [])
                          if isinstance(s, dict) and s.get("id") == key), None) \
                if isinstance(self.settings.get("smarts"), list) else None
            if smart is not None:
                items = [c for c in items if config.smart_match(c, smart.get("expr", ""))]
        elif kind == "sets":
            sets = config.all_sets(self.settings)
            pairs = [p for st in sets for p in config.set_member_ids(sets, st.get("id", ""))]
            ids = {cid for k, cid in pairs if k == "cmd"}
            items = [c for c in items if c["id"] in ids]
        elif kind == "smarts":
            rules = [s for s in self.settings.get("smarts", [])
                     if isinstance(s, dict)] if isinstance(self.settings.get("smarts"), list) else []
            items = [c for c in items
                     if any(config.smart_match(c, s.get("expr", "")) for s in rules)]
        elif kind == "tags":
            items = [c for c in items if c.get("tags")]
        words = (search or "").lower().split()
        if words:
            items = [c for c in items if all(
                w in " ".join(str(v) for v in (
                    c.get("alias", ""), c.get("body", ""), c.get("note", ""),
                    " ".join(c.get("tags", [])))).lower() for w in words)]
        return items[:MAX_COMMAND_RESULTS]
