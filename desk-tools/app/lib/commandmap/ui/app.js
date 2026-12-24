/* CommandMap pywebview 前端
   - 通过 window.pywebview.api 调用后端；后端推送走 window.__cmEmit
   - 三栏：导航树 / 命令列表 / 统计与详情；命令执行输出实时推送
   - 所有数据本地文件加载，无网络、无鉴权 */
(function () {
  'use strict';
  const FMUI = window.FMUI;

  const $ = (sel, root) => (root || document).querySelector(sel);
  const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));
  const vpW = () => window.innerWidth || document.documentElement.clientWidth;
  const vpH = () => window.innerHeight || document.documentElement.clientHeight;
  const UNTAGGED_KEY = '\x00untagged';
  const UNTAGGED_LABEL = '未分类（无标签）';
  const SEARCH_FIELDS = [
    ['all', '全部'], ['alias', '名称'], ['note', '描述'], ['tags', '标签'],
    ['set', '收藏集'], ['body', '命令内容'], ['type', '类型'],
  ];
  const SMART_FIELDS = {
    parallel: ['eq'], type: ['eq'], tag: ['has'], count: ['eq', 'gte'],
  };
  const DEFAULT_SMARTS = [
    { name: '互斥命令', field: 'parallel', op: 'eq', value: '互斥' },
    { name: 'shell 命令', field: 'type', op: 'eq', value: 'shell' },
    { name: '高频命令', field: 'count', op: 'gte', value: 5 },
  ];

  /* ---------- 图标 ---------- */
  const SVG = FMUI.SVG_PATHS;
  const ico = FMUI.ico;
  function hydrateIcons() {
    $$('[data-ico]').forEach((el) => { el.innerHTML = ico(el.getAttribute('data-ico')); });
    if (window.CMEmoji) window.CMEmoji.paint(document.documentElement);
  }
  const esc = FMUI.esc;

  /* ---------- 桥 ---------- */
  let api = null;
  const handlers = {};
  function connect() {
    return new Promise((resolve) => {
      const ready = () => {
        api = window.pywebview.api;
        window.__cmEmit = (name, args) => {
          const h = handlers[name];
          if (typeof h === 'function') {
            try { h.apply(null, Array.isArray(args) ? args : []); }
            catch (e) { console.error('__cmEmit ' + name, e); }
          }
        };
        wireSignals();
        resolve();
      };
      if (window.pywebview && window.pywebview.api) ready();
      else window.addEventListener('pywebviewready', ready, { once: true });
    });
  }
  async function call(name, ...args) {
    if (!api || typeof api[name] !== 'function') return null;
    try {
      const r = await api[name](...args);
      if (r == null) return null;
      try { return typeof r === 'string' ? JSON.parse(r) : r; }
      catch (_) { return r; }
    } catch (e) { console.error('api ' + name, e); return null; }
  }
  function fire(name, ...args) {
    if (api && typeof api[name] === 'function') {
      try { api[name](...args); } catch (e) { console.error('fire ' + name, e); }
    }
  }

  /* ---------- 状态 ---------- */
  const state = {
    commands: [], settings: {}, usage: {}, warnings: [], migrationNote: '',
    ui: { theme: 'dark', fontScale: 0, nav: {} },
    nav: { expanded: {}, filter: { kind: 'all', key: 'freq', path: 'freq' }, selected_id: null },
    searchText: '', searchField: 'all', localSearch: false, skipTimeout: false,
    tagExpanded: false,
    selectedId: null,
    activeTag: null,
    running: new Set(),       // rid 集合
    records: [],              // { rid, cid, alias, seq, output:[], ... }
    recordSeq: 0,
    view: 'stats',            // stats | detail
    split: null,
  };
  const findCmd = (cid) => state.commands.find((c) => c && c.id === cid) || null;
  const isLink = (body) => {
    const t = String(body || '').trim().toLowerCase();
    return t.startsWith('http://') || t.startsWith('https://') || t.startsWith('file://') ||
      t.startsWith('www.') || (t.length > 2 && t.slice(1, 3) === ':\\') || t.startsWith('\\\\');
  };

  /* ---------- 工具：标签/集合/智能 ---------- */
  function tagChain(name) {
    const parts = String(name || '').split('/').map((p) => p.trim()).filter(Boolean);
    return parts.map((_, i) => parts.slice(0, i + 1).join('/'));
  }
  function allTags() {
    const tags = new Set();
    const defs = state.settings.tag_defs || {};
    Object.keys(defs).forEach((n) => tagChain(n).forEach((t) => tags.add(t)));
    state.commands.forEach((c) => (c.tags || []).forEach((t) => tagChain(t).forEach((x) => tags.add(x))));
    return Array.from(tags).filter(Boolean).sort();
  }
  function tagCounts() {
    const counts = {};
    state.commands.forEach((c) => {
      const names = new Set();
      (c.tags || []).forEach((t) => tagChain(t).forEach((n) => names.add(n)));
      names.forEach((n) => { counts[n] = (counts[n] || 0) + 1; });
    });
    return counts;
  }
  function tagStats() {
    const counts = tagCounts();
    allTags().forEach((t) => { if (counts[t] == null) counts[t] = 0; });
    return Object.entries(counts).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  }
  function tagChainMatch(tag, name) { return tag === name || String(tag || '').startsWith(name + '/'); }
  // 显式标签 = 真正被打到命令上或在 tag_defs 里登记过的路径；
  // allTags() 会把 "父/子/孙" 展开出每层前缀，那些前缀只是分组，不应显示成标签图标。
  function explicitTags() {
    const s = new Set();
    Object.keys(state.settings.tag_defs || {}).forEach((n) => { if (n) s.add(n); });
    state.commands.forEach((c) => (c.tags || []).forEach((t) => { if (t) s.add(t); }));
    return s;
  }
  // 多层标签：把 "父/子/孙" 平铺表还原成层级树，供左侧树与编辑对话框共用。
  // 中间层（没有命令直接打这个标签）用 folder 图标，可点击筛选其下全部子标签。
  function tagHierarchy() {
    const root = { children: {} };
    const explicit = explicitTags();
    allTags().forEach((t) => {
      const parts = String(t).split('/').filter(Boolean);
      let cur = root;
      parts.forEach((seg, i) => {
        const full = parts.slice(0, i + 1).join('/');
        cur.children[seg] = cur.children[seg] || { key: full, children: {}, isTag: false };
        cur = cur.children[seg];
        if (explicit.has(full)) cur.isTag = true;
      });
    });
    return root;
  }
  // 标签路径规范化：允许 " 项目 / 脚本 / 构建 "，拒绝连续斜杠等非法输入。
  function normalizeTagPath(name) {
    const parts = String(name || '').split('/').map((p) => p.trim()).filter(Boolean);
    if (!parts.length || parts.some((p) => !p || p.length > 40)) return '';
    return parts.slice(0, 8).join('/');
  }
  // 收藏集分组名（settings.setGroups）：允许用户把收藏集归入「项目 / 工具」等分组。
  function setGroups() {
    const g = state.settings.setGroups;
    return Array.isArray(g) ? g.filter((x) => typeof x === 'string' && x.trim()) : [];
  }
  function ensureSetGroups() {
    if (!Array.isArray(state.settings.setGroups)) state.settings.setGroups = [];
    return state.settings.setGroups;
  }
  // 重命名标签/分组时同步迁移展开态与当前筛选，避免树「点了没反应」。
  function remapNavPath(oldPath, newPath) {
    const expanded = {};
    Object.entries(state.nav.expanded || {}).forEach(([k, v]) => {
      expanded[k === oldPath ? newPath : (k.startsWith(oldPath + '.') ? newPath + k.slice(oldPath.length) : k)] = v;
    });
    state.nav.expanded = expanded;
    const f = state.nav.filter;
    if (f && f.path && (f.path === oldPath || f.path.startsWith(oldPath + '.'))) {
      f.path = newPath + f.path.slice(oldPath.length);
    }
  }
  function remapTagKey(old, now) {
    const f = state.nav.filter;
    if (f && f.kind === 'tag' && f.key && tagChainMatch(f.key, old)) {
      f.key = now + String(f.key).slice(old.length);
    }
    if (state.activeTag && tagChainMatch(state.activeTag, old)) {
      state.activeTag = now + String(state.activeTag).slice(old.length);
    }
  }
  function retag(tag, old, now) {
    if (tag === old) return now;
    if (String(tag || '').startsWith(old + '/')) return now + tag.slice(old.length);
    return tag;
  }
  let _derivedCache = null;
  function setsFingerprint() {
    return state.commands.length + ':' + state.commands.reduce((n, c) => n + (c.tags || []).length, 0);
  }
  function allSets() {
    const sets = state.settings.sets;
    if (Array.isArray(sets) && sets.length) return sets;
    if (state.settings.setsCustomized) return [];
    const fp = setsFingerprint();
    if (_derivedCache && _derivedCache.fp === fp) return _derivedCache.sets;
    const members = {};
    state.commands.forEach((c) => {
      const seen = new Set(c.tags || []);
      seen.forEach((tag) => { (members[tag] = members[tag] || []).push(c.id); });
    });
    const derived = Object.keys(members).sort().filter((t) => members[t].length >= 2)
      .map((t) => ({ name: t, ids: members[t], children: [] }));
    _derivedCache = { fp, sets: derived };
    return derived;
  }
  function ensureSetSids(nodes, prefix) {
    prefix = prefix || '';
    (nodes || []).forEach((node, i) => {
      if (!node.sid) node.sid = prefix ? prefix + '.' + i : String(i);
      ensureSetSids(node.children, node.sid);
    });
  }
  function findSetNode(sid, nodes) {
    nodes = nodes || allSets();
    for (const n of nodes) {
      if (n.sid === sid) return n;
      const hit = findSetNode(sid, n.children || []);
      if (hit) return hit;
    }
    return null;
  }
  function setMemberIds(node, seen) {
    seen = seen || new Set();
    if (!node || seen.has(node)) return [];
    seen.add(node);
    const out = [];
    (node.ids || []).forEach((cid) => { if (!out.includes(cid)) out.push(cid); });
    (node.children || []).forEach((c) => setMemberIds(c, seen).forEach((cid) => {
      if (!out.includes(cid)) out.push(cid);
    }));
    return out;
  }
  let _groupMap = null;
  function groupMap() {
    const fp = setsFingerprint();
    if (_groupMap && _groupMap.fp === fp) return _groupMap.map;
    const map = {};
    const walk = (nodes, seen) => {
      (nodes || []).forEach((node) => {
        if (!node || !node.name || seen.has(node)) return;
        seen.add(node);
        setMemberIds(node).forEach((cid) => { (map[cid] = map[cid] || []).push(node.name); });
        walk(node.children, seen);
      });
    };
    walk(allSets(), new Set());
    _groupMap = { fp, map };
    return map;
  }
  function groupsOf(cid) { return (groupMap()[cid] || []).slice().sort(); }
  function allSmarts() {
    const rules = (state.settings.smarts || []).filter((s) => s && s.name);
    return rules.length ? rules : DEFAULT_SMARTS;
  }
  function smartIsBuiltin(name) {
    const configured = (state.settings.smarts || []).filter((s) => s && s.name);
    return !configured.length && DEFAULT_SMARTS.some((r) => r.name === name);
  }
  function smartMatch(cmd, rule) {
    const field = rule.field, op = rule.op, want = rule.value;
    let got;
    if (field === 'count') got = (state.usage[cmd.id] || {}).count || 0;
    else if (field === 'parallel') got = cmd.parallel || '';
    else if (field === 'type') got = cmd.type || '';
    else if (field === 'tag') return op === 'has' ? String(want) in (cmd.tags || []) : false;
    else return false;
    if (op === 'eq') return String(got) === String(want);
    if (op === 'gte') { const n = parseFloat(got), w = parseFloat(want); return !isNaN(n) && !isNaN(w) && n >= w; }
    return false;
  }
  let _smartCache = null;
  function smartHits() {
    const fp = setsFingerprint() + '|' + JSON.stringify(allSmarts()) + '|' + JSON.stringify(state.usage);
    if (_smartCache && _smartCache.fp === fp) return _smartCache;
    const byRule = {}, byCmd = {};
    allSmarts().forEach((rule) => {
      const ids = state.commands.filter((c) => smartMatch(c, rule)).map((c) => c.id);
      byRule[rule.name] = ids;
      ids.forEach((cid) => { (byCmd[cid] = byCmd[cid] || []).push(rule.name); });
    });
    _smartCache = { fp, byRule, byCmd };
    return _smartCache;
  }
  function frequentIds() {
    let items = Object.entries(state.usage).filter(([cid, e]) => e.count > 0 && findCmd(cid))
      .sort((a, b) => (b[1].count - a[1].count) || ((b[1].last_ts || 0) - (a[1].last_ts || 0)));
    let ids = items.slice(0, 8).map(([cid]) => cid);
    if (!ids.length) ids = state.commands.slice(0, 8).map((c) => c.id);
    return ids;
  }
  function recentIds() {
    let items = Object.entries(state.usage).filter(([cid, e]) => (e.last_ts || 0) > 0 && findCmd(cid))
      .sort((a, b) => (b[1].last_ts || 0) - (a[1].last_ts || 0));
    let ids = items.slice(0, 5).map(([cid]) => cid);
    if (!ids.length) ids = state.commands.slice(0, 5).map((c) => c.id);
    return ids;
  }
  function navScopeIds() {
    const f = state.nav.filter, kind = f.kind, key = f.key;
    if (kind === 'cmd' || kind === 'link') return key ? new Set([key]) : new Set();
    if (kind === 'tag') {
      if (key === UNTAGGED_KEY) return new Set(state.commands.filter((c) => !(c.tags || []).length).map((c) => c.id));
      return new Set(state.commands.filter((c) => (c.tags || []).some((t) => tagChainMatch(t, key))).map((c) => c.id));
    }
    if (kind === 'set') {
      const node = findSetNode(f.sid) || (typeof key === 'string' ? findSetNodeByName(key) : null);
      return new Set(node ? setMemberIds(node) : []);
    }
    if (kind === 'setgroup') {
      if (!setGroups().includes(key)) return new Set();
      return new Set(allSets().filter((s) => (s.group || '').trim() === key)
        .flatMap((s) => setMemberIds(s)));
    }
    if (kind === 'smart') return new Set(smartHits().byRule[key] || []);
    if (kind !== 'all' || !key) return null;
    if (key === 'freq') return new Set(frequentIds());
    if (key === 'recent') return new Set(recentIds());
    if (key === 'sets') return new Set(allSets().flatMap((n) => setMemberIds(n)));
    if (key === 'smart') return new Set(Object.values(smartHits().byRule).flat());
    if (key === 'link') return new Set(state.commands.filter((c) => isLink(c.body)).map((c) => c.id));
    if (key === 'tags') return new Set(state.commands.filter((c) => (c.tags || []).length).map((c) => c.id));
    return null;
  }
  function findSetNodeByName(name, nodes) {
    nodes = nodes || allSets();
    for (const n of nodes) {
      if (n.name === name) return n;
      const hit = findSetNodeByName(name, n.children || []);
      if (hit) return hit;
    }
    return null;
  }
  function searchWords() { return state.searchText.split(/\s+/).filter(Boolean).map((w) => w.toLowerCase()); }
  function searchValues(cmd) {
    return {
      alias: cmd.alias || '', note: cmd.note || '', tags: (cmd.tags || []).join(' '),
      set: groupsOf(cmd.id).join(' '), body: cmd.body || '', type: cmd.type || '',
    };
  }
  function hitFields(cmd, words) {
    words = words || searchWords();
    if (!words.length) return [];
    const vals = searchValues(cmd), hits = [];
    SEARCH_FIELDS.forEach(([code, name]) => {
      if (code === 'all' || (state.searchField !== 'all' && code !== state.searchField)) return;
      const text = String(vals[code] || '').toLowerCase();
      if (words.some((w) => text.includes(w))) hits.push(name);
    });
    return hits;
  }
  function matchesSearch(cmd, words) {
    if (!words.length) return true;
    let vals = searchValues(cmd);
    if (state.searchField !== 'all') vals = { [state.searchField]: vals[state.searchField] || '' };
    const hay = Object.values(vals).map((v) => String(v)).join(' ').toLowerCase();
    return words.every((w) => hay.includes(w));
  }
  function filteredCommands() {
    const words = searchWords();
    const allowed = navScopeIds();
    const scoped = allowed == null ? state.commands : state.commands.filter((c) => allowed.has(c.id));
    if (!words.length) return scoped;
    const pool = state.localSearch ? scoped : state.commands;
    return pool.filter((c) => matchesSearch(c, words));
  }
  function typeLabel(cmd) {
    if (cmd.type === 'open') return '链接';
    return { shell: 'Shell', cmd: '命令行', python: 'Python' }[cmd.type] || cmd.type || '';
  }
  function timeBadge(ts) {
    if (!ts) return '';
    const d = new Date(ts * 1000), now = new Date();
    const pad = (n) => String(n).padStart(2, '0');
    return d.toDateString() === now.toDateString()
      ? pad(d.getHours()) + ':' + pad(d.getMinutes())
      : pad(d.getMonth() + 1) + '-' + pad(d.getDate()) + ' ' + pad(d.getHours()) + ':' + pad(d.getMinutes());
  }
  function entryInfo(cmd, badge) {
    const usage = state.usage[cmd.id] || {};
    const parts = [typeLabel(cmd), (cmd.tags || []).join('/') || '—'];
    if (badge) parts.push(badge);
    else if (usage.count) parts.push('×' + usage.count);
    else parts.push('未运行');
    if (cmd.parallel === '互斥') parts.push('互斥');
    // 运行中标志统一放在卡片右上角固定槽位，不再在名字/副标题里重复出现。
    return parts.join(' · ');
  }
  function isRunningCmd(cid) {
    for (const rid of state.running) {
      const rec = state.records.find((r) => r.rid === rid);
      if (rec && rec.cid === cid && !rec.done) return true;
    }
    return false;
  }

  /* ---------- 提示 / 状态 ---------- */
  let statusTimer = 0;
  function setStatus(text, ms) {
    const el = $('#statusText'); if (!el) return;
    clearTimeout(statusTimer);
    el.textContent = text || '';
    if (text && ms) statusTimer = setTimeout(() => { el.textContent = ''; }, ms);
  }
  function toast(msg, level) {
    const el = document.createElement('div');
    el.className = 'toast' + (level ? ' ' + level : '');
    el.textContent = msg;
    $('#toastHost').appendChild(el);
    setTimeout(() => { el.classList.add('out'); setTimeout(() => el.remove(), 260); }, 2600);
  }
  // 运行中指示：图标 + 数字，不再显示「运行中」三个字；title 保留可访问文本。
  function runningIcon() {
    return '<span class="run-ind" title="运行中">' + ico('refresh', 'run-spin') + '</span>';
  }
  function syncRunningBadge() {
    const n = state.running.size;
    const el = $('#runningBadge');
    if (n > 0) { el.innerHTML = runningIcon() + '<span class="run-n">' + n + '</span>'; el.title = '运行中 ' + n + ' 项'; el.hidden = false; }
    else { el.hidden = true; }
    renderStatusInfo();
  }
  // 状态栏常驻信息：命令 / 标签 / 运行中 / 当前筛选
  function renderStatusInfo() {
    const el = $('#statusInfo'); if (!el) return;
    const running = state.running.size;
    const parts = [
      '命令 ' + state.commands.length,
      '标签 ' + allTags().length,
    ];
    if (running) parts.push(runningIcon() + ' ' + running);
    const f = state.nav && state.nav.filter;
    if (f && f.kind !== 'all') parts.push('范围 · ' + ((findSetNode(f.sid) || {}).name || f.key || f.kind));
    el.innerHTML = parts.map((p) => '<span class="si-item">' + p + '</span>').join('<span class="si-sep">·</span>');
  }

  /* ---------- 持久化 ---------- */
  let persistTimer = 0;
  function persistNow() {
    clearTimeout(persistTimer);
    const settings = Object.assign({}, state.settings);
    // 选中态是导航状态的一部分：总览统计(selectedId=null)与各命令详情都要落盘，
    // 否则重启后回到详情页，与「尊重存档」的口径不一致。
    settings.nav = Object.assign({}, state.nav, { selected_id: state.selectedId });
    settings.ui = Object.assign({}, state.ui, {
      tagExpanded: state.tagExpanded,
      splitter: state.split ? [state.split[0], state.split[1]] : settings.ui && settings.ui.splitter,
      splitterRatio: state.split && state.split[2] ? state.split[2] : settings.ui && settings.ui.splitterRatio,
    });
    fire('persistState', JSON.stringify(state.commands), JSON.stringify(settings), JSON.stringify(state.usage));
  }
  function persistSoon() { clearTimeout(persistTimer); persistTimer = setTimeout(persistNow, 600); }
  function invalidateCaches() { _derivedCache = null; _groupMap = null; _smartCache = null; }

  /* ---------- 菜单 ---------- */
  const placeMenu = FMUI.placeMenu;
  let menuHideTimer = 0;
  function closeMenus() {
    clearTimeout(menuHideTimer); menuHideTimer = 0;
    $('#dropdown').hidden = true;
    $('#contextMenu').hidden = true;
    const tm = $('#toolsDropdown'); if (tm) tm.hidden = true;
    $$('.menu-top').forEach((b) => b.classList.remove('open'));
  }
  function menuHtml(items) {
    return items.map((it) => {
      if (it.sep) return '<div class="menu-sep"></div>';
      const checked = it.checked ? '<span class="mi-check" aria-hidden="true">✓</span>' : '';
      return '<div class="menu-item' + (it.checked ? ' is-checked' : '') + '" data-act="' + esc(it.act) + '"' +
        (it.checked ? ' aria-checked="true"' : '') + '>' +
        (it.ico ? ico(it.ico, 'mi-ic') : '<span class="mi-ic"></span>') +
        '<span>' + esc(it.label) + '</span>' +
        (it.shortcut ? '<span class="shortcut">' + esc(it.shortcut) + '</span>' : '') +
        checked + '</div>';
    }).join('');
  }
  function bindMenu(el, items, onAct) {
    el.querySelectorAll('.menu-item').forEach((node) => {
      node.addEventListener('click', (e) => {
        e.stopPropagation();
        const item = items.find((x) => x.act === node.dataset.act);
        closeMenus();
        if (item && onAct) onAct(item.act, item);
      });
    });
  }
  function openDropdown(menuTop, items, onAct, x, y) {
    const dd = $('#dropdown');
    dd.innerHTML = menuHtml(items);
    bindMenu(dd, items, onAct);
    // index.html 里菜单宿主带 hidden；placeMenu 只改 display，不清 hidden 的话
    // 右键/下拉菜单永远不显示（测试只查 DOM 曾漏掉这一点）。
    dd.hidden = false;
    placeMenu(dd, x, y);
  }
  function openContext(items, onAct, x, y) {
    const cm = $('#contextMenu');
    cm.innerHTML = menuHtml(items);
    bindMenu(cm, items, onAct);
    cm.hidden = false;
    placeMenu(cm, x, y);
  }

  /* ---------- 悬停信息：命令卡片 / 树节点 / 标签 pill 统一用原生 title ----------
     title 里走 esc 后的文本，直接拼进属性即可，不会破坏 HTML。 */
  function tipText(title, lines) {
    return esc(title || '') + (lines.length ? '\n' + lines.map((l) => esc(l)).join('\n') : '');
  }
  function cmdTooltip(cmd) {
    if (!cmd) return '';
    const lines = [];
    if (cmd.note) lines.push('描述：' + cmd.note);
    if ((cmd.tags || []).length) lines.push('标签：' + cmd.tags.join('、'));
    const sets = groupsOf(cmd.id);
    if (sets.length) lines.push('收藏集：' + sets.join('、'));
    lines.push('命令：' + String(cmd.body || '').slice(0, 180));
    return tipText(cmd.alias || '未命名命令', lines);
  }
  function nodeTooltip(n) {
    const lines = [];
    if (n.kind === 'tag') {
      const def = (state.settings.tag_defs || {})[n.key] || {};
      if (def.note) lines.push('描述：' + def.note);
      lines.push('命令：' + (tagCounts()[n.key] || 0) + ' 条');
    } else if (n.kind === 'set') {
      const node = findSetNode(n.sid) || findSetNodeByName(n.key);
      if (node) {
        if (node.note) lines.push('描述：' + node.note);
        lines.push('条目：' + setMemberIds(node).length + ' 条');
      }
    } else if (n.kind === 'cmd' || n.kind === 'link') {
      const cmd = findCmd(n.key);
      if (cmd) return cmdTooltip(cmd);
    } else if (n.kind === 'smart') {
      const rule = allSmarts().find((s) => s.name === n.key);
      if (rule && rule.note) lines.push('描述：' + rule.note);
    } else if (n.kind === 'all') {
      const desc = { freq: '按使用频率排列的常用命令', recent: '最近运行过的命令',
        sets: '自定义收藏集', smart: '按规则自动归类的智能文件夹',
        tags: '用 / 组成多级标签分类', link: '网址或路径形式的命令' };
      if (desc[n.key]) lines.push(desc[n.key]);
    }
    return tipText(n.label, lines);
  }

  /* ---------- 点击式选择器（打标签 / 添加到收藏，与 FileMap 同款） ----------
     标题栏 + 关闭按钮 + 搜索 + 分层列表 + 底栏；点选即操作、保持打开，Esc/点外部关闭。
     挂在独立的 #pickerMenu 宿主上，避免与右键菜单 #contextMenu 互相覆盖。 */
  let _pickerOpen = false, _pickerAnchor = null, _suppressDocClick = false;
  function resetPicker() {
    const p = $('#pickerMenu'); if (!p) return null;
    p.className = 'context-menu submenu picker-menu';
    p.innerHTML = '';
    return p;
  }
  function hidePicker() {
    const p = $('#pickerMenu'); if (p) { p.hidden = true; p.innerHTML = ''; }
    _pickerOpen = false;
    if (_pickerAnchor) {
      if (_pickerAnchor.classList) _pickerAnchor.classList.remove('picker-on');
      _pickerAnchor = null;
    }
  }
  function closePicker() { hidePicker(); }
  function togglePicker(anchorEl, build) {
    const p = $('#pickerMenu'); if (!p) return;
    if (_pickerOpen && _pickerAnchor === anchorEl) { closePicker(); return; }
    hidePicker(); resetPicker();
    _pickerOpen = true; _pickerAnchor = anchorEl;
    if (anchorEl.classList) anchorEl.classList.add('picker-on');
    build(p);
    const ar = anchorEl.getBoundingClientRect();
    p.hidden = false;
    const w = p.offsetWidth || 286, h = p.offsetHeight;
    let left = ar.right + 2;
    if (left + w > vpW() - 8) left = ar.left - w - 2;
    p.style.left = Math.max(6, Math.min(left, vpW() - w - 8)) + 'px';
    p.style.top = Math.max(6, Math.min(ar.top - 4, vpH() - h - 8)) + 'px';
    _suppressDocClick = true;
    setTimeout(() => { _suppressDocClick = false; }, 0);
  }
  function pickerHead(p, title, subtitle) {
    const head = document.createElement('div');
    head.className = 'picker-head';
    head.innerHTML = '<span class="picker-title">' + esc(title) + '</span>' +
      (subtitle ? '<span class="picker-sub">' + esc(subtitle) + '</span>' : '') +
      '<button class="picker-x" title="关闭 (Esc)">' + ico('close', 'sm') + '</button>';
    $('.picker-x', head).addEventListener('click', (e) => { e.stopPropagation(); closePicker(); });
    p.appendChild(head);
  }
  function pickerSearch(p, list, placeholder) {
    const wrap = document.createElement('div'); wrap.className = 'picker-search';
    wrap.innerHTML = ico('search', 'sm') + '<input type="text" placeholder="' + esc(placeholder) + '" />';
    p.appendChild(wrap);
    const input = $('input', wrap);
    input.addEventListener('input', () => {
      const q = input.value.trim().toLowerCase();
      $$('.picker-row', list).forEach((r) => {
        r.style.display = !q || (r.dataset.filter || '').toLowerCase().includes(q) ? '' : 'none';
      });
    });
    input.addEventListener('keydown', (e) => { e.stopPropagation(); if (e.key === 'Escape') closePicker(); });
    setTimeout(() => input.focus(), 0);
    return input;
  }
  function pickerGroup(list, text) {
    const h = document.createElement('div'); h.className = 'picker-group'; h.textContent = text; list.appendChild(h);
  }
  function pickerRow(list, opt) {
    const el = document.createElement('div');
    el.className = 'picker-row' + (opt.on ? ' on' : '') + (opt.cls ? ' ' + opt.cls : '');
    el.dataset.filter = opt.filter || opt.label;
    el.title = opt.title || opt.label;
    el.innerHTML = (opt.dot ? '<span class="tag-dot" style="background:' + esc(opt.dot) + '"></span>'
      : (opt.icon ? ico(opt.icon, 'sm') : '')) +
      '<span class="mi-label">' + esc(opt.label) + '</span>' +
      (opt.on ? '<span class="mk">✓</span>' : '');
    el.addEventListener('click', (e) => { e.stopPropagation(); if (opt.onClick) opt.onClick(el); });
    list.appendChild(el);
    return el;
  }
  function pickerFoot(p, text, action) {
    const foot = document.createElement('div'); foot.className = 'picker-foot';
    foot.innerHTML = '<span>' + esc(text) + '</span>';
    if (action) {
      const btn = document.createElement('button');
      btn.className = 'picker-done'; btn.textContent = action.label;
      btn.addEventListener('click', (e) => { e.stopPropagation(); action.onClick(); });
      foot.appendChild(btn);
    }
    p.appendChild(foot);
  }

  /* ---------- 模态对话框 ----------
     showModal(html, small, onReady)：onReady 在 DOM 挂好、Promise 尚未 resolve 时
     同步调用，供调用方绑定按钮/输入事件；closeModal(value) 才 resolve。 */
  let modalResolve = null;
  function showModal(html, small, onReady) {
    // 兼容 2 参调用 showModal(html, onReady)：旧调用点把回调放在 small 位，
    // 曾是「取消/保存/关闭按钮全部失效、只有 ESC 有效」的根因。
    // 这里统一归一化，调用点写 2 参或 3 参都能正确绑定按钮。
    if (typeof small === 'function') { onReady = small; small = false; }
    return new Promise((resolve) => {
      modalResolve = resolve;
      const modal = $('#modal');
      modal.className = 'modal' + (small ? ' small' : '');
      modal.innerHTML = html;
      $('#modalOverlay').hidden = false;
      if (typeof onReady === 'function') onReady();
      const first = modal.querySelector('input, textarea, button');
      if (first) setTimeout(() => first.focus(), 30);
    });
  }
  function closeModal(value) {
    $('#modalOverlay').hidden = true;
    $('#modal').innerHTML = '';
    const r = modalResolve; modalResolve = null;
    if (r) r(value);
  }
  function bindModalButtons(onAct) {
    $('#modal').querySelectorAll('[data-mact]').forEach((b) => {
      b.addEventListener('click', () => {
        const act = b.dataset.mact;
        if (onAct) onAct(act);
      });
    });
  }
  function confirmDialog(title, message) {
    return showModal('<h2>' + esc(title) + '</h2><div class="modal-msg">' + esc(message).replace(/\n/g, '<br>') +
      '</div><div class="modal-actions">' +
      '<button class="btn" data-mact="cancel">取消</button>' +
      '<button class="btn danger" data-mact="ok">确认</button></div>', true,
      () => bindModalButtons((a) => closeModal(a === 'ok' ? 'ok' : null)))
      .then((v) => v === 'ok');
  }
  function messageModal(title, lines) {
    return showModal('<h2>' + esc(title) + '</h2><div class="modal-msg">' +
      lines.map((l) => '<div class="warn-item">' + esc(l) + '</div>').join('') +
      '</div><div class="modal-actions"><button class="btn primary" data-mact="ok">知道了</button></div>', true,
      () => bindModalButtons((a) => { if (a === 'ok') closeModal('ok'); }));
  }
  function nameDescDialog(title, name, note, descOnly) {
    return showModal('<h2>' + esc(title) + '</h2>' +
      (descOnly ? '' : '<div class="form-row"><label>名称</label><div class="ctl"><input class="input" id="ndName" value="' + esc(name) + '"></div></div>') +
      '<div class="form-row"><label>描述</label><div class="ctl"><textarea class="textarea note" id="ndNote">' + esc(note) + '</textarea></div></div>' +
      '<div class="modal-actions"><button class="btn" data-mact="cancel">取消</button>' +
      '<button class="btn primary" data-mact="ok">保存</button></div>', true,
      () => bindModalButtons((a) => {
        if (a === 'cancel') return closeModal(null);
        const nv = descOnly ? name : ($('#ndName') || {}).value;
        closeModal({ name: nv, note: ($('#ndNote') || {}).value || '' });
      }));
  }

  /* ---------- 收藏集编辑器（与 FileMap 编辑标签同款：名称/描述/颜色/所属） ---------- */
  const EDITOR_COLORS = [
    ['蓝灰', '#6b7280'], ['青灰', '#5b7180'], ['绿', '#178a54'], ['黄', '#c98a0b'],
    ['橙', '#e06c28'], ['红', '#c23b3b'], ['紫', '#8b5cf6'], ['灰', '#7b8798'],
  ];
  // 列出所有收藏集作为「所属」候选（根级 + 各层级，排除节点自身及其子孙，避免环）
  function setParentOptions(excludeNode) {
    const blocked = new Set();
    const collect = (n) => { if (!n) return; blocked.add(n); (n.children || []).forEach(collect); };
    collect(excludeNode);
    const opts = [{ v: '', t: '（根级，不放在任何收藏集下）' }];
    const walk = (nodes, depth) => (nodes || []).forEach((n) => {
      if (!n || blocked.has(n) || !n.name) return;
      opts.push({ v: n.sid || n.name, t: (depth ? '　'.repeat(depth) + '└ ' : '') + n.name });
      walk(n.children, depth + 1);
    });
    walk(allSets(), 0);
    return opts;
  }
  // node: 现有收藏集节点（编辑）或 null（新建）；ctx: 右键上下文（用于新建子收藏集定位父级）
  function setEditorDialog(node, ctx) {
    const isNew = !node;
    const m = node || {};
    const name = m.name || '';
    const note = m.note || '';
    const color = (m.color && String(m.color).toLowerCase()) || '#6b7280';
    const curColor = EDITOR_COLORS.some((c) => c[1] === color) ? color : '';
    const defaultParent = (ctx && ctx.kind === 'set' && ctx.key) ? ctx.key : '';
    const curParent = isNew ? defaultParent : (m.parent || '');
    const parents = setParentOptions(node);
    if (curParent && !parents.some((p) => p.v === curParent)) parents.push({ v: curParent, t: curParent });
    return showModal(
      '<h2>' + (isNew ? '新建收藏集' : '编辑收藏集') + '</h2>' +
      '<p class="ed-desc">名称、描述与颜色会在侧栏列表、详情与悬停信息中统一呈现。</p>' +
      '<div class="field"><label>名称</label><input class="input f-name" id="seName" value="' + esc(name) + '" placeholder="输入名称"></div>' +
      '<div class="field"><label>描述</label><textarea class="textarea f-desc" id="seNote" placeholder="这个条目用于什么？">' + esc(note) + '</textarea></div>' +
      '<div class="field"><label>颜色</label><div class="swatches" id="seSw">' +
      EDITOR_COLORS.map((c) => '<button type="button" class="sw' + (curColor === c[1] ? ' on' : '') +
        '" data-color="' + c[1] + '" title="' + c[0] + '" style="background:' + c[1] + '"></button>').join('') +
      '<label class="custom-color">自定义 <input type="color" class="f-color-custom" id="seCustom" value="' + esc(color) + '"></label></div></div>' +
      '<div class="field"><label>所属收藏集</label>' +
      '<div class="parent-combo" id="seParent"><button type="button" class="pc-btn">' +
      esc((parents.find((p) => p.v === curParent) || {}).t || parents[0].t) + ' <span class="pc-caret">▾</span></button>' +
      '<div class="pc-list" hidden>' + parents.map((p) =>
        '<div class="pc-opt' + (p.v === curParent ? ' on' : '') + '" data-v="' + esc(p.v) + '">' + esc(p.t) + '</div>').join('') +
      '</div></div></div>' +
      '<div class="modal-actions">' + (isNew ? '' : '<button class="btn danger" data-mact="delete">删除</button>') +
      '<button class="btn" data-mact="cancel">取消</button>' +
      '<button class="btn primary" data-mact="ok">保存</button></div>',
      false, () => {
        // 颜色色板
        $$('#seSw .sw').forEach((b) => b.addEventListener('click', () => {
          $$('#seSw .sw').forEach((x) => x.classList.remove('on'));
          b.classList.add('on'); $('#seCustom').value = b.dataset.color;
        }));
        $('#seCustom').addEventListener('input', (e) => {
          $$('#seSw .sw').forEach((x) => x.classList.toggle('on', x.dataset.color.toLowerCase() === e.target.value.toLowerCase()));
        });
        // 自定义所属下拉
        const combo = $('#seParent'), btn = $('.pc-btn', combo), list = $('.pc-list', combo);
        let chosen = curParent;
        btn.addEventListener('click', (e) => { e.stopPropagation(); list.hidden = !list.hidden; });
        $$('.pc-opt', list).forEach((o) => o.addEventListener('click', (e) => {
          e.stopPropagation();
          chosen = o.dataset.v;
          btn.innerHTML = esc(o.textContent.trim()) + ' <span class="pc-caret">▾</span>';
          $$('.pc-opt', list).forEach((x) => x.classList.remove('on')); o.classList.add('on');
          list.hidden = true;
        }));
        bindModalButtons((a) => {
          if (a === 'cancel') return closeModal(null);
          if (a === 'delete') return closeModal({ action: 'delete', node });
          const nm = $('#seName').value.trim();
          if (!nm) { toast('请输入收藏集名称', 'warn'); $('#seName').focus(); return; }
          closeModal({ action: 'save', name: nm, note: $('#seNote').value,
            color: $('#seCustom').value, parent: chosen, node });
        });
      });
  }

  /* ---------- 渲染：范围 chip（苹果皮肤下用滑动蓝胶囊承载选中态） ---------- */
  function appleMotionEnabled() {
    return document.documentElement.getAttribute('data-skin') === 'apple' &&
           !window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  }
  function positionScopePill(instant) {
    const host = $('#scopeChips');
    if (!host) return;
    const apple = document.documentElement.getAttribute('data-skin') === 'apple';
    const pill = $('.chip-pill', host);
    const active = $('.chip.active', host);
    host.classList.toggle('has-pill', !!(apple && pill));
    if (!apple || !pill || !active) return;
    const h = host.getBoundingClientRect(), r = active.getBoundingClientRect();
    if (!r.width || !r.height) return;
    pill.style.transition = (instant || !appleMotionEnabled()) ? 'none' : '';
    pill.style.left = (r.left - h.left) + 'px';
    pill.style.top = (r.top - h.top) + 'px';
    pill.style.width = r.width + 'px';
    pill.style.height = r.height + 'px';
    pill.classList.add('ready');
    if (instant) {
      void pill.offsetWidth;                 // 强制回流后再恢复过渡，避免启动/切皮肤时误滑
      pill.style.transition = '';
    }
  }
  function renderScopeChips() {
    const host = $('#scopeChips');
    if (!host) return;
    const apple = document.documentElement.getAttribute('data-skin') === 'apple';
    // 只建一次 DOM 并绑定一次：renderAll 频繁重拉数据时保留滑块，避免重建导致闪断
    if (!host._chipsBound) {
      host.innerHTML = (apple ? '<span class="chip-pill" aria-hidden="true"></span>' : '') +
        SEARCH_FIELDS.map(([code, name]) =>
          '<button type="button" class="chip" data-field="' + code + '">' + esc(name) + '</button>'
        ).join('');
      host.querySelectorAll('.chip').forEach((b) => b.addEventListener('click', () => {
        if (state.searchField === b.dataset.field) return;
        state.searchField = b.dataset.field;
        $$('.chip', host).forEach((x) => x.classList.toggle('active', x === b));
        positionScopePill();
        renderCmdList(); renderDetail();
      }));
      host._chipsBound = true;
    }
    const pill = $('.chip-pill', host);
    if (apple && !pill) host.insertAdjacentHTML('afterbegin', '<span class="chip-pill" aria-hidden="true"></span>');
    if (!apple && pill) pill.remove();
    $$('.chip', host).forEach((x) => x.classList.toggle('active', x.dataset.field === state.searchField));
    positionScopePill(true);
  }

  /* ---------- 渲染：树 ---------- */
  function treeRow(kind, key, path, label, icoName, count, opts) {
    opts = opts || {};
    const expanded = state.nav.expanded[path] != null
      ? !!state.nav.expanded[path] : !!opts.defaultOpen;
    // 把默认展开态显式写回存档：首次点三角时才能据此取反折叠，不会变成空操作。
    state.nav.expanded[path] = expanded;
    return { kind, key, path, label, icoName, count, expanded,
             children: opts.children || [], sid: opts.sid, group: !!opts.group, color: opts.color };
  }
  // 多层标签树：中间层建可展开的 folder 节点，叶子是实际标签。
  // 两层的 key 都是完整路径（"父/子"），navScopeIds 的 tagChainMatch 天然支持前缀筛选。
  function tagTreeRows() {
    const counts = tagCounts();
    const root = tagHierarchy();
    const walk = (node, depth) => {
      const keys = Object.keys(node.children).sort((a, b) => a.localeCompare(b));
      return keys.map((seg) => {
        const c = node.children[seg];
        const hasKids = Object.keys(c.children).length > 0;
        return treeRow('tag', c.key, 'tags.' + c.key, seg,
          c.isTag ? 'tag' : 'folder', counts[c.key] || 0,
          { children: hasKids ? walk(c, depth + 1) : [],
            defaultOpen: false, group: !c.isTag });
      });
    };
    return walk(root, 0);
  }
  // 收藏集按 group 字段归入分组节点；未分组的收藏集留在根层。
  function setTreeRows() {
    ensureSetSids(allSets(), '');
    const groups = setGroups();
    const grouped = {};
    const loose = [];
    allSets().forEach((s) => {
      const g = (s.group || '').trim();
      if (g && groups.includes(g)) (grouped[g] = grouped[g] || []).push(s);
      else loose.push(s);
    });
    const rows = [];
    groups.forEach((g) => {
      const kids = (grouped[g] || []).map((s) => setTreeNode(s, 'sets.' + g, 1));
      rows.push(treeRow('setgroup', g, 'sets.group.' + g, g, 'folder',
        kids.reduce((n, k) => n + (k.count || 0), 0),
        { children: kids, defaultOpen: false, group: true }));
    });
    loose.forEach((s) => rows.push(setTreeNode(s, 'sets', 1)));
    return rows;
  }
  function buildTree() {
    ensureSetSids(allSets(), '');
    const nodes = [];
    const freq = frequentIds().map((cid) => {
      const c = findCmd(cid);
      return c ? treeRow('cmd', cid, 'freq.' + cid, c.alias, 'cmd', null) : null;
    }).filter(Boolean);
    nodes.push(treeRow('all', 'freq', 'freq', '常用', 'freq', freq.length,
      { children: freq, defaultOpen: true }));
    const recent = recentIds().map((cid) => {
      const c = findCmd(cid);
      return c ? treeRow('cmd', cid, 'recent.' + cid, c.alias, 'cmd', null) : null;
    }).filter(Boolean);
    nodes.push(treeRow('all', 'recent', 'recent', '最近', 'recent', recent.length,
      { children: recent, defaultOpen: false }));

    const setNodes = setTreeRows();
    const setIds = new Set(allSets().flatMap((n) => setMemberIds(n)));
    nodes.push(treeRow('all', 'sets', 'sets', '收藏集 · 工作区', 'sets', setIds.size,
      { children: setNodes, defaultOpen: false }));
    const hits = smartHits();
    const smartNodes = allSmarts().map((rule) => treeRow('smart', rule.name, 'smart.' + rule.name,
      rule.name, 'smarts', (hits.byRule[rule.name] || []).length));
    const smartIds = new Set(Object.values(hits.byRule).flat());
    nodes.push(treeRow('all', 'smart', 'smart', '智能文件夹', 'smarts', smartIds.size,
      { children: smartNodes, defaultOpen: false }));
    const links = state.commands.filter((c) => isLink(c.body));
    nodes.push(treeRow('all', 'link', 'link', '链接入口', 'link', links.length,
      { children: links.map((c) => treeRow('link', c.id, 'link.' + c.id, c.alias, 'link', null)),
        defaultOpen: true }));
    const tagNodes = tagTreeRows();
    const untagged = state.commands.filter((c) => !(c.tags || []).length);
    if (untagged.length) tagNodes.push(treeRow('tag', UNTAGGED_KEY, 'tags.' + UNTAGGED_KEY,
      UNTAGGED_LABEL, 'tag', untagged.length));
    const tagged = state.commands.filter((c) => (c.tags || []).length).length;
    nodes.push(treeRow('all', 'tags', 'tags', '标签 · 命令分类', 'tag', tagged,
      { children: tagNodes, defaultOpen: allTags().length > 0 }));
    return nodes;
  }
  function setTreeNode(node, parentPath, depth) {
    const path = parentPath + '.' + node.name;
    const own = (node.ids || []).map((cid) => {
      const c = findCmd(cid);
      return c ? treeRow('cmd', cid, path + '.' + cid, c.alias, 'cmd', null) : null;
    }).filter(Boolean);
    const children = (node.children || []).map((c) => setTreeNode(c, path, depth + 1));
    return treeRow('set', node.name, path, node.name, 'folder', setMemberIds(node).length,
      { children: children.concat(own), sid: node.sid, defaultOpen: false, color: setColor(node) });
  }
  // 树节点悬停铅笔的默认动作：与右键菜单共用 handleTreeAction，口径一致。
  function editActionFor(n) {
    if (n.kind === 'set') return 'set-rename';
    if (n.kind === 'setgroup') return 'group-rename';
    if (n.kind === 'smart') return smartIsBuiltin(n.key) ? 'smart-desc' : 'smart-edit';
    if (n.kind === 'tag') return 'tag-desc';
    if (n.kind === 'all' && n.key === 'sets') return 'group-new';
    if (n.kind === 'all' && n.key === 'tags') return 'tag-new';
    return 'noop';
  }
  function renderTree() {
    const host = $('#navTree');
    const sel = state.nav.filter;
    const selPath = sel.kind === 'set' && sel.sid ? 'set#' + sel.sid : sel.path;
    host.innerHTML = '';
    const draw = (nodes, parentKey, lastFlags, depth) => {
      nodes.forEach((n, i) => {
        const flags = lastFlags.concat([i === nodes.length - 1]);
        const key = n.path;
        const hasKids = !!(n.children && n.children.length);
        const isSel = (n.sid ? 'set#' + n.sid : n.path) === selPath;
        // 可编辑节点给出悬停铅笔；其余节点补等宽占位，保证右侧计数纵向对齐。
        const editable = (n.kind === 'set' || n.kind === 'setgroup' || n.kind === 'smart' ||
          n.kind === 'tag' && n.key !== UNTAGGED_KEY ||
          n.kind === 'all' && (n.key === 'sets' || n.key === 'tags'));
        const ctxRow = { kind: n.kind, key: n.key, path: n.path, sid: n.sid, group: n.group };
        const node = FMUI.mkTreeNode({
          label: n.label, icon: n.icoName, count: n.count, depth,
          color: n.color,
          className: 'tree-group' + (depth === 0 ? ' tree-group-root' : ''),
          guides: depth ? FMUI.guideGeom(depth, flags) : null,
          chevronSlot: true, tkey: key, tparent: parentKey,
          expanded: hasKids ? n.expanded : undefined,
          active: isSel,
          onEdit: editable ? () => handleTreeAction(editActionFor(n), ctxRow) : null,
          editSlot: !editable,
          onToggle: hasKids ? () => {
            state.nav.expanded[key] = !n.expanded;
            renderTree(); persistSoon();
          } : null,
          onClick: () => {
            state.nav.filter = { kind: n.kind, key: n.key == null ? null : n.key, path: n.path,
              ...(n.sid ? { sid: n.sid } : {}) };
            if (n.kind === 'cmd' || n.kind === 'link') state.selectedId = n.key;
            else state.selectedId = (filteredCommands()[0] || {}).id || null;
            renderTree(); renderCmdList(); renderDetail(); persistSoon();
          },
        });
        // 业务元数据：供右键菜单/动作分发表读取（共享树节点仅负责 DOM 与导轨）
        node.dataset.kind = n.kind;
        node.dataset.key = n.key == null ? '' : String(n.key);
        node.dataset.sid = n.sid || '';
        node.dataset.path = n.path;
        node.dataset.group = n.group ? '1' : '';
        node.title = nodeTooltip(n);
        node.addEventListener('contextmenu', (e) => onTreeContext(e, node));
        host.appendChild(node);
        if (hasKids && n.expanded) draw(n.children, key, flags, depth + 1);
      });
    };
    draw(buildTree(), '', [], 0);
  }
  function onTreeContext(e, row) {
    e.preventDefault(); e.stopPropagation();
    const kind = row.dataset.kind, key = row.dataset.key, path = row.dataset.path;
    const ctx = { kind, key, path, sid: row.dataset.sid, group: row.dataset.group === '1' };
    let items = [];
    if (kind === 'set') {
      items = [
        { act: 'set-new-child', label: '新建子收藏集', ico: 'plus' },
        { act: 'set-rename', label: '编辑收藏集…', ico: 'edit' },
        { act: 'set-move-group', label: '移动到分组…', ico: 'folder' },
        { act: 'set-desc', label: '编辑描述' },
        { act: 'set-delete', label: '删除收藏集', ico: 'trash' },
      ];
    } else if (kind === 'setgroup') {
      items = [
        { act: 'group-set-new', label: '在此分组新建收藏集', ico: 'plus' },
        { act: 'group-rename', label: '重命名分组', ico: 'edit' },
        { act: 'group-delete', label: '删除分组（收藏集保留）', ico: 'trash' },
      ];
    } else if (kind === 'smart') {
      items = smartIsBuiltin(key)
        ? [{ act: 'smart-desc', label: '编辑描述' }]
        : [{ act: 'smart-edit', label: '编辑条件', ico: 'edit' },
           { act: 'smart-desc', label: '编辑描述' },
           { act: 'smart-delete', label: '删除', ico: 'trash' }];
    } else if (kind === 'tag') {
      if (key !== UNTAGGED_KEY) items = [
        { act: 'tag-new-child', label: '新建子标签（路径 /）', ico: 'plus' },
        ...(ctx.group ? [] : [{ act: 'tag-rename', label: '重命名', ico: 'edit' }]),
        { act: 'tag-desc', label: ctx.group ? '编辑分组描述' : '编辑描述' },
        { act: 'tag-delete', label: ctx.group ? '删除该分支标签' : '删除标签', ico: 'trash' },
      ];
    } else if (kind === 'cmd' || kind === 'link') {
      items = [
        { act: 'cmd-run', label: '运行', ico: 'play' },
        { act: 'cmd-edit', label: '编辑命令', ico: 'edit' },
        { act: 'cmd-desc', label: '编辑描述' },
      ];
    } else if (kind === 'all') {
      const add = [];
      if (key === 'sets') add.push({ act: 'set-new', label: '新建收藏集', ico: 'plus' },
        { act: 'group-new', label: '新建收藏集分组', ico: 'folder' });
      if (key === 'smart') add.push({ act: 'smart-new', label: '新建智能文件夹', ico: 'plus' });
      if (key === 'tags') add.push({ act: 'tag-new', label: '新建标签（支持 / 多级）', ico: 'plus' });
      items = add;
    }
    if (!items.length) return;
    openContext(items, (act) => handleTreeAction(act, ctx), e.clientX, e.clientY);
  }
  async function handleTreeAction(act, ctx) {
    const key = ctx.key;
    if (act === 'noop') return;
    if (act === 'cmd-run') return runCommand(key);
    if (act === 'cmd-edit') return openCommandDialog(key);
    if (act === 'cmd-desc') {
      const cmd = findCmd(key); if (!cmd) return;
      const r = await nameDescDialog('编辑描述', cmd.alias, cmd.note || '', true);
      if (r) { cmd.note = r.note; invalidateCaches(); persistNow(); renderAll(); }
      return;
    }
    if (act === 'tag-new-child') return handleTagAction('tag-new', key ? key + '/' : '');
    if (act === 'tag-new') {
      // 从「标签 · 命令分类」根分组点新建时，ctx.key 是 'tags'（根节点 key），
      // 不能当成父标签路径，否则会误建出 tags/xxx。
      return handleTagAction('tag-new', ctx.kind === 'all' ? '' : key);
    }
    if (act === 'tag-rename' || act === 'tag-desc' || act === 'tag-delete') {
      return handleTagAction(act, key);
    }
    if (act.startsWith('group-')) return handleGroupAction(act, ctx);
    if (act.startsWith('set-')) return handleSetAction(act, ctx);
    if (act.startsWith('smart-')) return handleSmartAction(act, key);
  }
  // 标签对话框：路径可含 / 多层；prefix 用于「新建子标签」时锁定父路径。
  function tagDialog(title, name, note, descOnly, prefix) {
    prefix = prefix || '';
    const full = (v) => prefix + String(v || '').trim();
    return showModal('<h2>' + esc(title) + '</h2>' +
      (descOnly ? '' : '<div class="form-row"><label>标签路径</label><div class="ctl">' +
        (prefix ? '<div class="tag-path-prefix">' + esc(prefix) + '</div>' : '') +
        '<input class="input" id="tdName" value="' + esc(name || '') + '" placeholder="例如 项目/脚本/构建"></div></div>' +
        '<div class="tag-path-hint" id="tdPreview">完整路径：' + esc(full(name || '') || '（未填写）') + '</div>') +
      '<div class="form-row"><label>描述</label><div class="ctl"><textarea class="textarea note" id="tdNote">' +
      esc(note || '') + '</textarea></div></div>' +
      '<div class="modal-actions"><button class="btn" data-mact="cancel">取消</button>' +
      '<button class="btn primary" data-mact="ok">保存</button></div>', true, () => {
        const input = $('#tdName'), preview = $('#tdPreview');
        if (input && preview) input.addEventListener('input', () => {
          preview.textContent = '完整路径：' + (full(input.value) || '（未填写）');
        });
        bindModalButtons((a) => {
          if (a === 'cancel') return closeModal(null);
          const raw = input ? normalizeTagPath(full(input.value)) : '';
          if (input && !raw) { toast('请输入合法标签路径（用 / 分隔层级）', 'warn'); input.focus(); return; }
          closeModal({ name: raw, note: $('#tdNote').value });
        });
      });
  }
  async function handleTagAction(act, key) {
    const defs = state.settings.tag_defs || (state.settings.tag_defs = {});
    const noteOf = (n) => (defs[n] || {}).note || '';
    if (act === 'tag-new') {
      const prefix = key.endsWith('/') ? key : (key ? key + '/' : '');
      const r = await tagDialog('新建标签', '', '', false, prefix);
      if (!r || !r.name) return;
      if (defs[r.name]) { toast('标签已存在：' + r.name, 'warn'); return; }
      defs[r.name] = { note: r.note };
      tagChain(r.name).slice(0, -1).forEach((n) => {
        if (!defs[n]) defs[n] = { note: '' };   // 中间层登记为分组，保持层级稳定
      });
      invalidateCaches(); persistNow(); renderAll(); setStatus('已新建标签：' + r.name);
      return;
    }
    if (act === 'tag-rename') {
      const r = await tagDialog('重命名标签', key, noteOf(key), false, '');
      if (!r || !r.name || r.name === key) return;
      const now = r.name;
      state.commands.forEach((c) => { c.tags = (c.tags || []).map((t) => retag(t, key, now)); });
      const renamed = {};
      Object.entries(defs).forEach(([n, v]) => { renamed[retag(n, key, now)] = v; });
      // 清掉旧的孤立祖先（如把 父/子 改成 新/子 后的「父」）
      Object.keys(renamed).forEach((n) => {
        if (n !== key && tagChainMatch(key, n) && !tagChainMatch(now, n) &&
            !state.commands.some((c) => (c.tags || []).some((t) => tagChainMatch(t, n)))) {
          delete renamed[n];
        }
      });
      state.settings.tag_defs = renamed;
      remapNavPath('tags.' + key, 'tags.' + now);
      remapTagKey(key, now);
      invalidateCaches(); persistNow(); renderAll(); setStatus('已重命名：' + key + ' → ' + now);
      return;
    }
    if (act === 'tag-desc') {
      const r = await tagDialog('标签描述', key, noteOf(key), true, '');
      if (!r) return;
      defs[key] = Object.assign({}, defs[key], { note: r.note });
      persistNow(); renderAll(); return;
    }
    if (act === 'tag-delete') {
      const affected = state.commands.filter((c) => (c.tags || []).some((t) => tagChainMatch(t, key)));
      const ok = await confirmDialog('删除标签',
        '确认删除标签「' + key + '」' + (key.includes('/') ? '及其全部子标签' : '') + '？\n' +
        (affected.length ? '涉及 ' + affected.length + ' 条命令，会移除相关标签（命令本身保留）。' : '当前没有命令使用该标签。'));
      if (!ok) return;
      state.commands.forEach((c) => {
        c.tags = (c.tags || []).filter((t) => !tagChainMatch(t, key));
      });
      Object.keys(defs).forEach((n) => { if (tagChainMatch(n, key)) delete defs[n]; });
      Object.keys(state.nav.expanded || {}).forEach((p) => {
        if (p === 'tags.' + key || p.startsWith('tags.' + key + '.')) delete state.nav.expanded[p];
      });
      if (state.nav.filter.kind === 'tag' && tagChainMatch(state.nav.filter.key, key)) {
        state.nav.filter = { kind: 'all', key: 'freq', path: 'freq' };
      }
      if (state.activeTag && tagChainMatch(state.activeTag, key)) state.activeTag = null;
      invalidateCaches(); persistNow(); renderAll(); setStatus('已删除标签：' + key);
    }
  }
  // 收藏集分组：创建 / 重命名 / 删除 / 在分组内新建收藏集。
  async function handleGroupAction(act, ctx) {
    const key = ctx.key;
    if (act === 'group-new') {
      const r = await nameDescDialog('新建收藏集分组', '', '', false);
      if (!r || !(r.name || '').trim()) return;
      const name = r.name.trim();
      if (setGroups().includes(name)) { toast('分组已存在：' + name, 'warn'); return; }
      ensureSetGroups().push(name);
      invalidateCaches(); persistNow(); renderAll(); setStatus('已新建分组：' + name);
      return;
    }
    if (act === 'group-rename') {
      const r = await nameDescDialog('重命名分组', key, '', false);
      if (!r || !(r.name || '').trim() || r.name.trim() === key) return;
      const now = r.name.trim(), groups = ensureSetGroups();
      const i = groups.indexOf(key);
      if (i >= 0) groups[i] = now; else groups.push(now);
      allSets().forEach((s) => { if ((s.group || '').trim() === key) s.group = now; });
      remapNavPath('sets.group.' + key, 'sets.group.' + now);
      if (state.nav.filter.kind === 'setgroup' && state.nav.filter.key === key) {
        state.nav.filter.key = now;
      }
      invalidateCaches(); persistNow(); renderAll(); return;
    }
    if (act === 'group-delete') {
      const members = allSets().filter((s) => (s.group || '').trim() === key);
      const ok = await confirmDialog('删除分组', '确认删除分组「' + key + '」？\n' +
        (members.length ? '其中 ' + members.length + ' 个收藏集会变为未分组，收藏集本身保留。' : '该分组目前为空。'));
      if (!ok) return;
      state.settings.setGroups = setGroups().filter((g) => g !== key);
      allSets().forEach((s) => { if ((s.group || '').trim() === key) delete s.group; });
      Object.keys(state.nav.expanded || {}).forEach((p) => {
        if (p === 'sets.group.' + key || p.startsWith('sets.group.' + key + '.')) delete state.nav.expanded[p];
      });
      if (state.nav.filter.kind === 'setgroup' && state.nav.filter.key === key) {
        state.nav.filter = { kind: 'all', key: 'sets', path: 'sets' };
      }
      invalidateCaches(); persistNow(); renderAll(); return;
    }
    if (act === 'group-set-new') {
      const r = await setEditorDialog(null, ctx);
      if (!r || r.action !== 'save' || !(r.name || '').trim()) return;
      const fresh = { name: r.name.trim(), ids: [], children: [], note: r.note, group: key };
      if (r.color) fresh.color = r.color;
      const parentNode = r.parent ? findSetNode(r.parent) || findSetNodeByName(r.parent) : null;
      if (parentNode) { parentNode.children = parentNode.children || []; parentNode.children.push(fresh); }
      else materializeSets().push(fresh);
      state.nav.expanded['sets.group.' + key] = true;
      invalidateCaches(); persistNow(); renderAll();
    }
  }
  // 从「按标签派生」切到自定义集合：先把派生结果物化，避免新集合保存后消失。
  function materializeSets() {
    state.settings.sets = state.settings.sets || [];
    if (!state.settings.sets.length && !state.settings.setsCustomized) {
      allSets().forEach((s) => { if (!s.sid) s.sid = String(Math.random()).slice(2); });
      state.settings.sets = JSON.parse(JSON.stringify(allSets()));
    }
    state.settings.setsCustomized = true;
    return state.settings.sets;
  }
  function setGroupDialog(node) {
    const groups = setGroups(), cur = (node.group || '').trim();
    const opts = ['<option value="">（未分组）</option>'].concat(groups.map((g) =>
      '<option value="' + esc(g) + '"' + (g === cur ? ' selected' : '') + '>' + esc(g) + '</option>')).join('');
    return showModal('<h2>移动收藏集到分组</h2>' +
      '<div class="form-row"><label>收藏集</label><div class="ctl"><input class="input" value="' +
      esc(node.name) + '" disabled></div></div>' +
      '<div class="form-row"><label>分组</label><div class="ctl"><select class="select" id="sgGroup">' + opts + '</select></div></div>' +
      '<div class="form-row"><label>新分组</label><div class="ctl"><input class="input" id="sgNew" placeholder="留空则使用上方选择"></div></div>' +
      '<div class="modal-actions"><button class="btn" data-mact="cancel">取消</button>' +
      '<button class="btn primary" data-mact="ok">保存</button></div>', true, () => {
        bindModalButtons((a) => {
          if (a === 'cancel') return closeModal(null);
          const fresh = $('#sgNew').value.trim();
          const chosen = fresh || $('#sgGroup').value;
          if (fresh && !setGroups().includes(fresh)) ensureSetGroups().push(fresh);
          closeModal({ group: chosen });
        });
      });
  }
  async function handleSetAction(act, ctx) {
    const key = ctx.key, sid = ctx.sid;
    const node = sid ? findSetNode(sid) : findSetNodeByName(key);
    if (act === 'set-new' || act === 'set-new-child') {
      const r = await setEditorDialog(null, ctx);
      if (!r || r.action !== 'save' || !(r.name || '').trim()) return;
      const fresh = { name: r.name.trim(), ids: [], children: [], note: r.note };
      if (r.color) fresh.color = r.color;
      // 父级优先级：弹窗所选 > 右键新建子收藏集的上下文
      let parentNode = r.parent ? findSetNode(r.parent) || findSetNodeByName(r.parent) : null;
      if (!parentNode && act === 'set-new-child' && node) parentNode = node;
      if (parentNode) {
        if (parentNode.group) fresh.group = parentNode.group;
        parentNode.children = parentNode.children || []; parentNode.children.push(fresh);
        if (parentNode.sid) state.nav.expanded['sets.' + parentNode.sid] = true;
      } else {
        if (r.parent) fresh.parent = r.parent;
        materializeSets().push(fresh);
      }
      invalidateCaches(); persistNow(); renderAll(); return;
    }
    if (act === 'set-move-group') {
      if (!node) return;
      const r = await setGroupDialog(node);
      if (!r) return;
      if (r.group) node.group = r.group; else delete node.group;
      invalidateCaches(); persistNow(); renderAll();
      setStatus('已移动收藏集「' + node.name + '」到' + (r.group || '未分组'));
      return;
    }
    if (!node) return;
    if (act === 'set-rename' || act === 'set-desc') {
      const r = await setEditorDialog(node, ctx);
      if (!r) return;
      if (r.action === 'delete') return handleSetAction('set-delete', ctx);
      if (r.action !== 'save') return;
      const oldName = node.name;
      node.name = r.name.trim(); node.note = r.note;
      if (r.color) node.color = r.color;
      if (node.name !== oldName) {
        const newPath = ctx.path.slice(0, ctx.path.lastIndexOf('.') + 1) + node.name;
        remapNavPath(ctx.path, newPath);
        if (state.nav.filter.kind === 'set' && state.nav.filter.key === key) {
          state.nav.filter.key = node.name; state.nav.filter.path = newPath;
        }
      }
      // 移动所属：从原位置摘除，挂到目标父节点；目标为空则升到根级
      const parentNode = r.parent ? findSetNode(r.parent) || findSetNodeByName(r.parent) : null;
      const detach = (nodes) => {
        for (let i = 0; i < (nodes || []).length; i++) {
          if (nodes[i] === node) { nodes.splice(i, 1); return true; }
          if (detach(nodes[i].children)) return true;
        }
        return false;
      };
      const wantParent = r.parent || '';
      const curParent = node.parent || '';
      if (wantParent !== curParent && parentNode && parentNode !== node) {
        detach(state.settings.sets || []);
        parentNode.children = parentNode.children || []; parentNode.children.push(node);
        delete node.parent;
        if (parentNode.sid) state.nav.expanded['sets.' + parentNode.sid] = true;
      } else if (!wantParent && curParent) {
        detach(state.settings.sets || []);
        materializeSets().push(node);
        delete node.parent;
      } else if (wantParent && !parentNode) {
        node.parent = wantParent;
      }
      invalidateCaches(); persistNow(); renderAll(); return;
    }
    if (act === 'set-delete') {
      const ok = await confirmDialog('删除收藏集', '确认删除收藏集「' + node.name + '」？\n其命令本身不会被删除。');
      if (!ok) return;
      const remove = (nodes, target) => {
        const i = nodes.indexOf(target);
        if (i >= 0) { nodes.splice(i, 1); return true; }
        return (nodes || []).some((n) => remove(n.children || [], target));
      };
      remove(state.settings.sets || [], node);
      state.settings.setsCustomized = true;
      state.nav.filter = { kind: 'all', key: 'freq', path: 'freq' };
      invalidateCaches(); persistNow(); renderAll(); return;
    }
  }
  async function handleSmartAction(act, name) {
    const rules = state.settings.smarts || [];
    const rule = rules.find((r) => r && r.name === name);
    if (act === 'smart-desc') {
      if (!rule) return;
      const r = await nameDescDialog('编辑描述', name, rule.note || '', true);
      if (!r) return;
      rule.note = r.note; persistNow(); renderAll(); return;
    }
    if (act === 'smart-edit') {
      if (!rule) return;
      const r = await smartDialog(rule);
      if (!r) return;
      Object.assign(rule, r); invalidateCaches(); persistNow(); renderAll(); return;
    }
    if (act === 'smart-new') {
      const r = await smartDialog(null);
      if (!r) return;
      state.settings.smarts = state.settings.smarts || [];
      state.settings.smarts.push(r); invalidateCaches(); persistNow(); renderAll(); return;
    }
    if (act === 'smart-delete') {
      const ok = await confirmDialog('删除智能文件夹', '确认删除「' + name + '」？');
      if (!ok) return;
      state.settings.smarts = rules.filter((r) => !r || r.name !== name);
      state.nav.filter = { kind: 'all', key: 'freq', path: 'freq' };
      invalidateCaches(); persistNow(); renderAll(); return;
    }
  }
  function smartDialog(old) {
    const fieldOpts = Object.keys(SMART_FIELDS).map((f) =>
      '<option value="' + f + '"' + (old && old.field === f ? ' selected' : '') + '>' + f + '</option>').join('');
    const valueLabel = old && old.field === 'count' ? '数值' : '值';
    return showModal('<h2>' + (old ? '编辑' : '新建') + '智能文件夹</h2>' +
      '<div class="form-row"><label>名称</label><div class="ctl"><input class="input" id="smName" value="' + esc(old ? old.name : '') + '"></div></div>' +
      '<div class="form-row"><label>字段</label><div class="ctl"><select class="select" id="smField">' + fieldOpts + '</select></div></div>' +
      '<div class="form-row"><label>操作符</label><div class="ctl"><select class="select" id="smOp"></select></div></div>' +
      '<div class="form-row"><label>' + valueLabel + '</label><div class="ctl"><input class="input" id="smValue" value="' + esc(old ? old.value : '') + '"></div></div>' +
      '<div class="form-row"><label>描述</label><div class="ctl"><textarea class="textarea note" id="smNote">' + esc(old && old.note ? old.note : '') + '</textarea></div></div>' +
      '<div class="modal-actions"><button class="btn" data-mact="cancel">取消</button>' +
      '<button class="btn primary" data-mact="ok">保存</button></div>', false, () => {
        const fieldEl = $('#smField'), opEl = $('#smOp');
        function syncOps() {
          const ops = SMART_FIELDS[fieldEl.value] || [];
          opEl.innerHTML = ops.map((o) => '<option value="' + o + '"' +
            (old && old.op === o ? ' selected' : '') + '>' + o + '</option>').join('');
        }
        syncOps();
        fieldEl.addEventListener('change', syncOps);
        bindModalButtons((a) => {
          if (a === 'cancel') return closeModal(null);
          const name = $('#smName').value.trim();
          if (!name) { toast('名称不能为空', 'warn'); return; }
          closeModal({ name, field: fieldEl.value, op: opEl.value, value: $('#smValue').value,
                       note: $('#smNote').value });
        });
      });
  }

  /* ---------- 渲染：标签 pill ---------- */
  function renderTagPills() {
    const host = $('#tagPills');
    const counts = tagCounts();
    const tags = allTags();
    if (!tags.length) { host.innerHTML = ''; return; }
    host.innerHTML = tags.map((t) => {
      const def = (state.settings.tag_defs || {})[t] || {};
      const title = tipText(t, def.note ? ['描述：' + def.note] : []);
      return '<button class="tag-pill' + (state.activeTag === t ? ' active' : '') +
        '" data-tag="' + esc(t) + '" title="' + title + '">' +
        esc(t) + ' · ' + (counts[t] || 0) + '</button>';
    }).join('');
    host.querySelectorAll('.tag-pill').forEach((b) => b.addEventListener('click', () => {
      const t = b.dataset.tag;
      state.activeTag = state.activeTag === t ? null : t;
      state.nav.filter = state.activeTag
        ? { kind: 'tag', key: t, path: 'tags.' + t }
        : { kind: 'all', key: 'freq', path: 'freq' };
      renderTagPills(); renderTree(); renderCmdList(); renderDetail(); persistSoon();
    }));
  }

  /* ---------- 渲染：命令列表 ---------- */
  function renderCmdList() {
    const host = $('#cmdList');
    const rows = filteredCommands();
    const words = searchWords();
    const field = (SEARCH_FIELDS.find(([c]) => c === state.searchField) || [])[1] || '全部';
    if (words.length) {
      $('#midTitle').textContent = '搜索结果';
      $('#midSub').textContent = '关键词「' + state.searchText.trim() + '」· ' + field +
        ' · ' + (state.localSearch ? '当前集合内' : '全局');
    } else {
      const f = state.nav.filter;
      const titles = { freq: '常用', recent: '最近', sets: '收藏集', smart: '智能文件夹', link: '链接入口', tags: '标签' };
      $('#midTitle').textContent = f.kind === 'all' ? (titles[f.key] || '全部命令') :
        (f.kind === 'set' ? (findSetNode(f.sid) || {}).name || '收藏集' :
         f.kind === 'setgroup' ? String(f.key) + ' · 分组' :
         f.kind === 'smart' ? f.key : f.kind === 'tag' ? f.key :
         (findCmd(f.key) || {}).alias || '命令');
      $('#midSub').textContent = '选中集合下的条目';
    }
    $('#midCount').textContent = String(rows.length);
    if (!rows.length) {
      host.innerHTML = '<div class="empty-state"><div class="t">' +
        (state.commands.length ? '没有匹配的命令 · 筛过头了' : '还没有命令 · 暂无数据') +
        '</div><div>' + (state.commands.length ? '换个关键词，或清除当前筛选条件' : '在左侧「新建命令」添加第一条命令') +
        '</div>' + (state.commands.length ? '<button class="btn" id="clearFilters">清除筛选</button>' : '') + '</div>';
      const cf = $('#clearFilters');
      if (cf) cf.addEventListener('click', clearAllFilters);
      return;
    }
    host.innerHTML = rows.map((cmd) => {
      const hits = hitFields(cmd, words);
      const badge = timeBadge((state.usage[cmd.id] || {}).last_ts || 0);
      const running = isRunningCmd(cmd.id);
      // 运行标志固定在卡片右上角单一槽位（与 c-more 互斥占位）：所有卡片位置一致，
      // 不随命令名长短浮动；运行中时隐藏 c-more，避免两个图标右上打架。
      return '<div class="cmd-card' + (cmd.id === state.selectedId ? ' selected' : '') +
        (running ? ' running' : '') + '" data-id="' + esc(cmd.id) + '" title="' + cmdTooltip(cmd) + '">' +
        '<div class="c-name">' + esc(cmd.alias) + '</div>' +
        '<div class="c-info">' + esc(entryInfo(cmd, badge)) + '</div>' +
        (hits.length ? '<div class="c-hits">' + hits.map((h) => '<span class="hit">' + esc(h) + '</span>').join('') + '</div>' : '') +
        (running ? '<span class="c-run">' + runningIcon() + '</span>' : '') +
        '<button type="button" class="c-more" title="更多操作（与右键菜单相同）">' + ico('more', 'sm') + '</button>' +
        '</div>';
    }).join('');
    host.querySelectorAll('.cmd-card').forEach((card) => {
      const cid = card.dataset.id;
      card.addEventListener('click', () => selectCommand(cid));
      card.addEventListener('dblclick', () => { selectCommand(cid); runCommand(cid); });
      card.addEventListener('contextmenu', (e) => onCmdContext(e, card, cid));
      $('.c-more', card).addEventListener('click', (e) => {
        e.stopPropagation();
        const r = e.currentTarget.getBoundingClientRect();
        openCmdMenu(cid, r.left - 140, r.bottom + 2);
      });
    });
  }
  function onCmdContext(e, card, cid) {
    e.preventDefault(); e.stopPropagation();
    openCmdMenu(cid, e.clientX, e.clientY);
  }
  function openCmdMenu(cid, x, y) {
    selectCommand(cid);
    const rect = { x, y };
    const items = [
      { act: 'cmd-run', label: '运行', ico: 'play', shortcut: 'Enter' },
      { act: 'cmd-edit', label: '编辑命令', ico: 'edit' },
      { act: 'cmd-tag', label: '打标签…', ico: 'tag', shortcut: 'Ctrl+T' },
      { act: 'cmd-fav', label: '添加到收藏…', ico: 'star' },
      { act: 'cmd-desc', label: '编辑描述', ico: 'text' },
      { sep: true },
      { act: 'cmd-delete', label: '删除命令', ico: 'trash' },
    ];
    openContext(items, (act) => {
      if (act === 'cmd-run') return runCommand(cid);
      if (act === 'cmd-edit') return openCommandDialog(cid);
      if (act === 'cmd-tag') return showCmdTagPicker([cid], null, rect);
      if (act === 'cmd-fav') return showCmdFavPicker([cid], null, rect);
      if (act === 'cmd-desc') {
        const cmd = findCmd(cid); if (!cmd) return;
        return nameDescDialog('编辑描述', cmd.alias, cmd.note || '', true).then((r) => {
          if (!r) return; cmd.note = r.note; invalidateCaches(); persistNow(); renderAll();
        });
      }
      if (act === 'cmd-delete') {
        const cmd = findCmd(cid); if (!cmd) return;
        return confirmDialog('删除命令', '确认删除「' + cmd.alias + '」？\n已启动的运行任务不受影响。').then((ok) => {
          if (!ok) return;
          state.commands = state.commands.filter((c) => c.id !== cid);
          state.selectedId = null; state.view = 'stats';
          invalidateCaches(); persistNow(); renderAll(); setStatus('已删除：' + cmd.alias);
        });
      }
    }, x, y);
  }
  function clearAllFilters() {
    state.searchField = 'all'; state.localSearch = false;
    state.nav.filter = { kind: 'all', key: 'freq', path: 'freq' };
    state.searchText = ''; state.activeTag = null;
    $('#search').value = ''; $('#localSearch').checked = false;
    $('#search').parentElement.classList.remove('has-text');
    renderScopeChips(); renderTree(); renderTagPills(); renderCmdList(); renderDetail();
    setStatus('已清除全部筛选'); persistSoon();
  }
  function selectCommand(cid) {
    state.selectedId = cid;
    state.view = 'detail';
    renderCmdList(); renderDetail(); persistSoon();
  }

  /* ---------- 渲染：记录 ---------- */
  function recordHtml(r) {
    const stClass = 'st-' + (r.key || 'running');
    const stText = r.statusText || '运行中';
    const out = r.output.map((o) => o.sys
      ? '<span class="sys">' + esc(o.text) + '</span>'
      : (o.isError ? '<span class="err">' + esc(o.text) + '</span>' : esc(o.text))).join('');
    return '<div class="record" data-rid="' + esc(r.rid) + '">' +
      '<div class="record-head"><span class="r-alias">' + esc(r.alias) + '</span>' +
      '<span class="r-status ' + stClass + '">' + esc(stText) + '</span>' +
      (r.pid ? '<span class="r-time">PID ' + r.pid + '</span>' : '') +
      '<span class="r-time">' + esc(r.elapsed || '') + '</span></div>' +
      (out ? '<div class="record-out">' + out + '</div>' : '') +
      '<div class="record-actions">' +
      '<button class="mini-btn" data-ra="again" data-rid="' + esc(r.rid) + '">↻ 再运行</button>' +
      (!r.done ? '<button class="mini-btn" data-ra="stop" data-rid="' + esc(r.rid) + '">■ 中断</button>' : '') +
      '<button class="mini-btn" data-ra="log" data-rid="' + esc(r.rid) + '">查看日志</button>' +
      '</div></div>';
  }
  // 执行记录滚动跟随：贴底则跟随到新底部，上翻查看历史时保留距底偏移不抢位置。
  // 真正的滚动容器是 .page（statsPage/detailPage）与每条 .record-out，而非 #*Records。
  // 记录「距底距离」而非布尔值：重建 DOM 后 scrollTop 归零，按偏移恢复可同时满足两种意图。
  function captureScrollState() {
    const st = {};
    const dist = (el) => el.scrollHeight - el.scrollTop - el.clientHeight;
    ['statsPage', 'detailPage'].forEach((id) => {
      const el = $(id); if (el) st['page:' + id] = dist(el);
    });
    $$('.record-out').forEach((el) => {
      const rec = el.closest('.record');
      if (rec && rec.dataset.rid) st['out:' + rec.dataset.rid] = dist(el);
    });
    return st;
  }
  function restoreScrollState(st) {
    const apply = (el, key) => {
      if (!el) return;
      const d = (key in st) ? st[key] : 0;  // 新容器无记录，默认贴底
      el.scrollTop = Math.max(0, el.scrollHeight - el.clientHeight - d);
    };
    ['statsPage', 'detailPage'].forEach((id) => apply($(id), 'page:' + id));
    $$('.record-out').forEach((el) => {
      const rec = el.closest('.record');
      if (rec && rec.dataset.rid) apply(el, 'out:' + rec.dataset.rid);
    });
  }
  function renderRecords() {
    const scrollState = captureScrollState();
    const all = state.records.slice(0, 10);
    const detail = state.records.filter((r) => r.cid === state.selectedId).slice(0, 10);
    const hint = '<span class="muted">日志：app/logs/commandmap.log（点「查看日志」打开）</span>';
    $('#globalLogHint').innerHTML = hint;
    $('#detailLogHint').innerHTML = hint;
    $('#globalRecords').innerHTML = all.map(recordHtml).join('');
    $('#detailRecords').innerHTML = detail.map(recordHtml).join('') ||
      '<div class="muted">暂无执行记录</div>';
    restoreScrollState(scrollState);
    $$('[data-ra]').forEach((b) => b.addEventListener('click', () => {
      const rid = b.dataset.rid, act = b.dataset.ra;
      const r = state.records.find((x) => x.rid === rid);
      if (act === 'again' && r) runCommand(r.cid);
      else if (act === 'stop') fire('stopCommand', rid);
      else if (act === 'log') call('openLog');
    }));
  }
  let recordsRenderPending = false;
  function scheduleRecordsRender() {
    if (recordsRenderPending) return;
    recordsRenderPending = true;
    requestAnimationFrame(() => { recordsRenderPending = false; renderRecords(); });
  }
  function appendOutput(rid, text, isError, sys) {
    const r = state.records.find((x) => x.rid === rid);
    if (!r) return;
    r.output.push({ text, isError: !!isError, sys: !!sys });
    if (r.output.length > 4000) r.output.splice(0, 1000);
    scheduleRecordsRender();   // 高频输出按帧合并，避免每块都整表重绘
  }

  /* ---------- 渲染：右栏 ---------- */
  function renderStats() {
    $('#statCount').textContent = String(state.commands.length);
    $('#statRunning').textContent = String(state.running.size);
    $('#statSuccess').textContent = String(state.records.filter((r) => r.key === 'success').slice(0, 30).length);
    $('#statTags').textContent = String(allTags().length);
  }
  function renderDetail() {
    const isStats = state.view === 'stats' || !state.selectedId;
    $('#statsPage').hidden = !isStats;
    $('#detailPage').hidden = isStats;
    if (isStats) { renderStats(); renderRecords(); return; }
    const cmd = findCmd(state.selectedId);
    if (!cmd) { state.view = 'stats'; return renderDetail(); }
    $('#detailAlias').textContent = cmd.alias;
    const groups = groupsOf(cmd.id), smarts = smartHits().byCmd[cmd.id] || [];
    const badges = ['<span class="badge type">' + esc(typeLabel(cmd)) + '</span>'];
    (cmd.tags || []).forEach((t) => badges.push('<span class="badge tag">' + esc(t) + '</span>'));
    groups.forEach((g) => badges.push('<span class="badge set">' + esc(g) + '</span>'));
    smarts.forEach((s) => badges.push('<span class="badge smart">' + esc(s) + '</span>'));
    const runRec = state.records.find((r) => r.cid === cmd.id && !r.done);
    if (runRec) badges.push('<span class="badge status">已有实例</span>');
    $('#detailBadges').innerHTML = badges.join('');
    const usage = state.usage[cmd.id] || {};
    $('#detailMeta').textContent = '运行 ' + (usage.count || 0) + ' 次' +
      (usage.last_ts ? ' · 最近 ' + timeBadge(usage.last_ts) : '');
    const hits = hitFields(cmd);
    const hl = $('#hitLabel');
    if (hits.length) { hl.textContent = '搜索命中字段：' + hits.join(' / '); hl.hidden = false; }
    else hl.hidden = true;
    const note = $('#noteLabel');
    if (cmd.note) { note.textContent = cmd.note; note.hidden = false; } else note.hidden = true;
    $('#codePreview').innerHTML = highlightCode(cmd.body || '', cmd.type);
    const rows = [
      ['类型', '<span class="badge type">' + esc(typeLabel(cmd)) + '</span>'],
      ['标签', (cmd.tags || []).length
        ? (cmd.tags || []).map((t) => '<span class="badge tag">' + esc(t) + '</span>').join('') : '—'],
      ['所属集合', groups.length
        ? groups.map((g) => '<span class="badge set">' + esc(g) + '</span>').join('') : '—'],
      ['智能文件夹', smarts.length
        ? smarts.map((s) => '<span class="badge smart">' + esc(s) + '</span>').join('') : '—'],
      ['运行次数', String(usage.count || 0)],
      ['最近运行', timeBadge(usage.last_ts || 0) || '—'],
      ['并行策略', esc(cmd.parallel || '允许')],
      ['工作目录', esc(cmd.cwd || '—')],
    ];
    $('#metaGrid').innerHTML = rows.map(([k, v]) =>
      '<div class="k">' + esc(k) + '</div><div class="v">' + v + '</div>').join('');
    $('#runBtn').hidden = !!runRec;
    $('#blockedBtn').hidden = !runRec;
    $('#blockedBtn').title = '互斥：已有运行中的实例';
    renderRecords();
  }
  function highlightCode(text, type) {
    const escText = esc(text);
    if (type === 'python') {
      return escText.replace(/(^|\n)(\s*)(#.*$)/gm, '$1$2<span class="c">$3</span>')
        .replace(/\b(def|class|import|from|for|if|else|elif|return|with|as|in|not|and|or|while|try|except)\b/g,
          '<span class="k">$1</span>');
    }
    if (type === 'shell' || type === 'cmd') {
      return escText.replace(/(^|\n)(\s*)(#|rem\b).*$/gim, '$1$2<span class="c">$&</span>');
    }
    return escText;
  }
  function renderAll() {
    renderScopeChips(); renderTree(); renderTagPills(); renderCmdList(); renderDetail();
    renderStats(); syncRunningBadge(); renderStatusInfo();
  }

  /* ---------- 命令编辑对话框 + 命令级打标签 / 添加到收藏（同款点击式面板） ---------- */
  // 通用点击式面板：标题 / 搜索 / 已选 / 全部 / 内联新建 / 底栏。
  // 命令右键面板与命令编辑框共用同一实现，保证「同款」且支持大量条目、多选。
  // opts: { title, subtitle, searchPlaceholder, allLabel, emptyText, createLabel,
  //         createPlaceholder, rows, selected(Set), onToggle(key, add), onCreate(text) }
  function openPickerPanel(anchorEl, rect, opts) {
    const anchor = anchorEl && anchorEl.getBoundingClientRect ? anchorEl
      : { getBoundingClientRect: () => ({ right: rect ? rect.x : 0, left: rect ? rect.x : 0,
          top: rect ? rect.y : 0, bottom: rect ? rect.y : 0 }) };
    togglePicker(anchor, (p) => {
      pickerHead(p, opts.title, opts.subtitle);
      const list = document.createElement('div'); list.className = 'picker-list'; p.appendChild(list);
      const searchInput = pickerSearch(p, list, opts.searchPlaceholder);
      const selected = opts.selected || new Set();
      const rows = opts.rows || [];
      const applyFilter = () => {
        const q = searchInput.value.trim().toLowerCase();
        $$('.picker-row', list).forEach((r) => {
          r.style.display = !q || (r.dataset.filter || '').toLowerCase().includes(q) ? '' : 'none';
        });
      };
      // 每次勾选后重画分组：已选条目立刻归到「已选」，数量与勾选态不会残留。
      const drawList = () => {
        list.innerHTML = '';
        const addRow = (r) => {
          const el = pickerRow(list, { dot: r.color, icon: r.color ? null : (r.icon || null),
            label: r.label, title: r.title || r.label,
            filter: r.filter || (r.label + ' ' + (r.title || '')),
            on: selected.has(r.key), cls: r.depth ? 'child' : 'root',
            onClick: () => {
              const adding = !selected.has(r.key);
              if (opts.onToggle) opts.onToggle(r.key, adding);
              if (adding) selected.add(r.key); else selected.delete(r.key);
              drawList();
            } });
          if (r.depth) el.style.paddingLeft = (10 + r.depth * 14) + 'px';
        };
        const chosen = rows.filter((r) => selected.has(r.key));
        if (chosen.length) { pickerGroup(list, '已选 · ' + chosen.length); chosen.forEach(addRow); }
        const rest = rows.filter((r) => !selected.has(r.key));
        if (rest.length) { pickerGroup(list, opts.allLabel || '全部'); rest.forEach(addRow); }
        if (!rows.length) {
          const empty = document.createElement('div'); empty.className = 'picker-empty';
          empty.textContent = opts.emptyText || '暂无条目'; list.appendChild(empty);
        }
        if (opts.onCreate) {
          pickerRow(list, { icon: 'plus', label: opts.createLabel || '新建…', cls: 'create',
            onClick: () => {
              const old = $('.picker-create', p); if (old) { old.remove(); return; }
              const form = document.createElement('div'); form.className = 'picker-create';
              form.innerHTML = '<input class="input" placeholder="' + esc(opts.createPlaceholder || '输入名称') +
                '"><button type="button" class="btn primary">加入</button>';
              // 内联表单在模态框内：点击不能冒泡到 document，否则会被全局「点外部关面板」误关。
              form.addEventListener('click', (e) => e.stopPropagation());
              p.insertBefore(form, $('.picker-foot', p));
              const formInput = $('input', form);
              const submit = () => {
                const v = formInput.value.trim();
                if (!v) { formInput.focus(); return; }
                const key = opts.onCreate(v);
                if (key) {
                  selected.add(key);
                  drawList(); form.remove();
                }
              };
              $('button', form).addEventListener('click', submit);
              formInput.addEventListener('keydown', (e) => {
                e.stopPropagation();
                if (e.key === 'Enter') submit();
                if (e.key === 'Escape') closePicker();
              });
              setTimeout(() => formInput.focus(), 0);
            } });
        }
        applyFilter();
      };
      drawList();
      pickerFoot(p, opts.footText || '点选即可加入/取消，Esc 关闭', { label: '完成', onClick: closePicker });
    });
  }
  function addTagDef(tag) {
    const defs = state.settings.tag_defs || (state.settings.tag_defs = {});
    tagChain(tag).forEach((seg) => { if (!defs[seg]) defs[seg] = { color: '#6b7280', note: '' }; });
  }
  function tagRows() {
    const defs = state.settings.tag_defs || {};
    return allTags().filter((t) => explicitTags().has(t))
      .sort((a, b) => a.localeCompare(b, 'zh-CN'))
      .map((t) => ({
        key: t, label: t.split('/').pop(),
        title: t + ((defs[t] || {}).note ? ' · ' + defs[t].note : ''),
        filter: t, color: (defs[t] || {}).color || '#6b7280',
        depth: Math.max(0, t.split('/').length - 1),
      }));
  }
  function showCmdTagPicker(cids, anchorEl, rect) {
    const ids = (cids || []).filter((id) => findCmd(id));
    if (!ids.length) { toast('请先选择命令', 'warn'); return; }
    const selected = new Set((findCmd(ids[0]).tags || []).slice());
    ids.slice(1).forEach((id) => {
      const tags = new Set((findCmd(id).tags || []).slice());
      Array.from(selected).forEach((t) => { if (!tags.has(t)) selected.delete(t); });
    });
    openPickerPanel(anchorEl, rect, {
      title: '打标签', subtitle: ids.length + ' 项 · 可多选',
      searchPlaceholder: '搜索标签…', allLabel: '全部标签', emptyText: '暂无标签，点下方新建',
      createLabel: '新建标签…', createPlaceholder: '例如 项目/脚本/构建（/ 表示层级）',
      rows: tagRows(), selected,
      onToggle: (tag, add) => {
        ids.forEach((id) => {
          const cmd = findCmd(id); if (!cmd) return;
          cmd.tags = cmd.tags || [];
          if (add) {
            if (!cmd.tags.some((x) => x === tag || x.startsWith(tag + '/'))) cmd.tags.push(tag);
          } else cmd.tags = cmd.tags.filter((x) => x !== tag && !x.startsWith(tag + '/'));
        });
        invalidateCaches(); persistNow(); renderAll();
        toast((add ? '已打标签「' : '已取消标签「') + tag + '」');
      },
      onCreate: (value) => {
        const tag = normalizeTagPath(value);
        if (!tag) { toast('请输入合法标签路径（用 / 分隔）', 'warn'); return null; }
        addTagDef(tag); invalidateCaches(); persistNow();
        const ids2 = ids;
        ids2.forEach((id) => {
          const cmd = findCmd(id); if (!cmd) return;
          cmd.tags = cmd.tags || [];
          if (!cmd.tags.includes(tag)) cmd.tags.push(tag);
        });
        persistNow(); renderAll(); toast('已新建并打标签：' + tag);
        return tag;
      },
    });
  }
  // 收藏集颜色：优先节点自身 color，否则按名称稳定取色
  const SET_COLORS = ['#6b7280', '#5b7180', '#178a54', '#c98a0b', '#e06c28', '#c23b3b', '#8b5cf6', '#7b8798'];
  function setColor(node) {
    if (node && node.color) return node.color;
    const name = String((node && node.name) || '');
    let h = 0; for (let i = 0; i < name.length; i++) h = (h * 31 + name.charCodeAt(i)) >>> 0;
    return SET_COLORS[h % SET_COLORS.length];
  }
  function setNodeKey(n) { return n.sid || n.name; }
  function findSetByKey(key, nodes) {
    nodes = nodes || allSets();
    for (const n of nodes) {
      if (setNodeKey(n) === key) return n;
      const hit = findSetByKey(key, n.children || []);
      if (hit) return hit;
    }
    return null;
  }
  function setRows() {
    const out = [], walk = (node, depth) => {
      out.push({ key: setNodeKey(node), label: node.name,
        title: (node.note ? node.note + ' · ' : '') + '收藏集',
        filter: node.name + ' ' + (node.note || ''), color: setColor(node), depth });
      (node.children || []).forEach((c) => walk(c, depth + 1));
    };
    allSets().forEach((s) => walk(s, 0));
    return out;
  }
  function showCmdFavPicker(cids, anchorEl, rect) {
    const ids = (cids || []).filter((id) => findCmd(id));
    if (!ids.length) { toast('请先选择命令', 'warn'); return; }
    const rows = setRows();
    const selected = new Set();
    rows.forEach((r) => {
      const node = findSetByKey(r.key);
      if (node && ids.every((id) => setMemberIds(node).includes(id))) selected.add(r.key);
    });
    openPickerPanel(anchorEl, rect, {
      title: '添加到收藏', subtitle: ids.length + ' 项 · 可多选',
      searchPlaceholder: '搜索收藏集…', allLabel: '全部收藏集', emptyText: '暂无收藏集，点下方新建',
      createLabel: '新建收藏集…', createPlaceholder: '输入收藏集名称',
      rows, selected,
      onToggle: (key, add) => {
        materializeSets();
        const node = findSetByKey(key); if (!node) return;
        node.ids = node.ids || [];
        ids.forEach((id) => {
          const has = setMemberIds(node).includes(id);
          if (add && !has) node.ids.push(id);
          if (!add) node.ids = node.ids.filter((x) => x !== id);
        });
        invalidateCaches(); persistNow(); renderAll();
        toast((add ? '已加入收藏集「' : '已移出收藏集「') + node.name + '」');
      },
      onCreate: (value) => {
        const name = value.trim(); if (!name) return null;
        const fresh = { name, ids: ids.slice(), children: [], color: setColor({ name }), note: '' };
        materializeSets().push(fresh);
        invalidateCaches(); persistNow(); renderAll(); toast('已新建收藏集：' + name);
        return setNodeKey(fresh);
      },
    });
  }
  function openCommandDialog(cid) {
    const isNew = !cid;
    const cmd = isNew
      ? { id: '', alias: '', type: 'shell', body: '', tags: [], note: '', cwd: '', env: {}, timeoutSec: 30, parallel: '允许' }
      : Object.assign({}, findCmd(cid));
    let draftTags = Array.from(new Set(cmd.tags || []));
    const rowsT = tagRows(), rowsS = setRows();
    const draftSets = new Set();
    rowsS.forEach((r) => {
      const node = findSetByKey(r.key);
      if (node && (node.ids || []).includes(cmd.id)) draftSets.add(r.key);
    });
    // 对话框里新建标签/收藏集只改内存草稿；取消时整体回滚，避免留下脏配置。
    const defsBackup = JSON.parse(JSON.stringify(state.settings.tag_defs || {}));
    const setsBackup = JSON.parse(JSON.stringify(state.settings.sets || []));
    const customBackup = state.settings.setsCustomized;
    const rollbackDraft = () => {
      state.settings.tag_defs = defsBackup;
      state.settings.sets = setsBackup;
      state.settings.setsCustomized = customBackup;
      invalidateCaches();
    };
    return showModal('<h2>' + (isNew ? '新建命令' : '编辑命令 · ' + esc(cmd.alias)) + '</h2>' +
      '<div class="form-row"><label>别名 *</label><div class="ctl"><input class="input" id="edAlias" value="' + esc(cmd.alias) + '" placeholder="别名（必填）"></div></div>' +
      '<div class="form-row"><label>类型</label><div class="ctl radio-row">' +
      ['shell', 'cmd', 'python'].map((t) => '<label><input type="radio" name="edType" value="' + t + '"' +
        ((cmd.type === t) ? ' checked' : '') + '> ' + t + '</label>').join('') + '</div></div>' +
      '<div class="form-row"><label>命令体</label><div class="ctl"><textarea class="textarea" id="edBody" style="min-height:110px">' + esc(cmd.body) + '</textarea></div></div>' +
      '<div class="form-row"><label>工作目录</label><div class="ctl"><input class="input" id="edCwd" value="' + esc(cmd.cwd || '') + '" placeholder="留空则使用启动目录"></div></div>' +
      '<div class="form-row"><label>环境变量</label><div class="ctl"><textarea class="textarea" id="edEnv" placeholder="每行 KEY=VALUE">' + esc(envText(cmd.env)) + '</textarea></div></div>' +
      '<div class="form-row"><label>超时(秒)</label><div class="ctl"><input class="input" id="edTimeout" type="number" min="0" value="' + (cmd.timeoutSec || 0) + '"></div></div>' +
      '<div class="form-row"><label>并行</label><div class="ctl radio-row">' +
      ['允许', '互斥'].map((t) => '<label><input type="radio" name="edParallel" value="' + t + '"' +
        ((cmd.parallel === t) ? ' checked' : '') + '> ' + t + '</label>').join('') + '</div></div>' +
      '<fieldset class="fieldset"><legend>标签（可多选 · 支持多级 /）</legend>' +
      '<div class="pick-line"><button type="button" class="btn pick-open" id="edPickTags">' + ico('tag', 'sm') +
      '<span id="edTagBtnText">选择标签…</span><span class="pick-count" id="edTagCount">0</span></button></div>' +
      '<div class="pick-summary" id="edTagSummary"></div>' +
      '<div class="tag-picker-hint">点按钮打开与右键同款面板：搜索、多选多条标签；标签很多时输入关键词过滤，也可在面板内直接新建。</div></fieldset>' +
      '<fieldset class="fieldset"><legend>收藏集（可多选）</legend>' +
      '<div class="pick-line"><button type="button" class="btn pick-open" id="edPickSets">' + ico('star', 'sm') +
      '<span id="edSetBtnText">选择收藏集…</span><span class="pick-count" id="edSetCount">0</span></button></div>' +
      '<div class="pick-summary" id="edSetSummary"></div>' +
      '<div class="tag-picker-hint">一条命令可同时加入多个收藏集；条数很多时用面板内搜索定位，也可在面板内直接新建。</div></fieldset>' +
      '<div class="form-row"><label>描述</label><div class="ctl"><textarea class="textarea note" id="edNote">' + esc(cmd.note || '') + '</textarea></div></div>' +
      '<div class="modal-actions">' +
      (isNew ? '' : '<button class="btn danger" data-mact="delete">删除…</button>') +
      '<button class="btn" data-mact="cancel">取消</button>' +
      '<button class="btn" data-mact="run">▶ 运行（保存并执行）</button>' +
      '<button class="btn primary" data-mact="save">保存并关闭</button></div>', false, () => {
        const refreshPickers = () => {
          $('#edTagBtnText').textContent = draftTags.length ? '选择标签…（' + draftTags.length + ' 项）' : '选择标签…';
          $('#edTagCount').textContent = String(draftTags.length);
          $('#edTagSummary').textContent = draftTags.length ? draftTags.join('、') : '尚未选择标签';
          $('#edSetBtnText').textContent = draftSets.size ? '选择收藏集…（' + draftSets.size + ' 项）' : '选择收藏集…';
          $('#edSetCount').textContent = String(draftSets.size);
          $('#edSetSummary').textContent = draftSets.size
            ? Array.from(draftSets).map((k) => (findSetByKey(k) || {}).name || k).join('、')
            : '尚未加入收藏集';
        };
        refreshPickers();
        $('#edPickTags').addEventListener('click', (e) => {
          e.stopPropagation();
          openPickerPanel(e.currentTarget, null, {
            title: '选择标签', subtitle: draftTags.length + ' 项已选 · 可多选',
            searchPlaceholder: '搜索标签…', allLabel: '全部标签', emptyText: '暂无标签，点下方新建',
            createLabel: '新建标签…', createPlaceholder: '例如 项目/脚本/构建（/ 表示层级）',
            rows: rowsT, selected: new Set(draftTags),
            onToggle: (tag, add) => {
              draftTags = draftTags.filter((t) => t !== tag && !t.startsWith(tag + '/'));
              if (add) draftTags.push(tag);
              refreshPickers();
            },
            onCreate: (value) => {
              const tag = normalizeTagPath(value);
              if (!tag) { toast('请输入合法标签路径（用 / 分隔）', 'warn'); return null; }
              addTagDef(tag); invalidateCaches();
              rowsT.push({ key: tag, label: tag.split('/').pop(), title: tag, filter: tag,
                color: (state.settings.tag_defs[tag] || {}).color || '#6b7280',
                depth: Math.max(0, tag.split('/').length - 1) });
              draftTags = draftTags.filter((t) => t !== tag && !t.startsWith(tag + '/'));
              draftTags.push(tag); refreshPickers();
              return tag;
            },
          });
        });
        $('#edPickSets').addEventListener('click', (e) => {
          e.stopPropagation();
          openPickerPanel(e.currentTarget, null, {
            title: '选择收藏集', subtitle: draftSets.size + ' 项已选 · 可多选',
            searchPlaceholder: '搜索收藏集…', allLabel: '全部收藏集', emptyText: '暂无收藏集，点下方新建',
            createLabel: '新建收藏集…', createPlaceholder: '输入收藏集名称',
            rows: rowsS, selected: draftSets,
            onToggle: (key, add) => {
              if (add) draftSets.add(key); else draftSets.delete(key);
              refreshPickers();
            },
            onCreate: (value) => {
              const name = value.trim(); if (!name) return null;
              const fresh = { name, ids: [], children: [], color: setColor({ name }), note: '' };
              materializeSets().push(fresh); invalidateCaches();
              const key = setNodeKey(fresh);
              rowsS.push({ key, label: name, title: '新建收藏集：' + name,
                filter: name, color: fresh.color, depth: 0 });
              draftSets.add(key); refreshPickers();
              return key;
            },
          });
        });
        bindModalButtons(async (act) => {
          if (act === 'cancel') return closeModal(null);
          const alias = $('#edAlias').value.trim();
          if (!alias) { toast('别名不能为空', 'warn'); $('#edAlias').focus(); return; }
          const result = Object.assign({}, cmd, {
            alias,
            type: ($('input[name="edType"]:checked') || {}).value || 'shell',
            body: $('#edBody').value,
            cwd: $('#edCwd').value.trim(),
            env: parseEnvText($('#edEnv').value),
            timeoutSec: Math.max(0, Math.min(86400, parseInt($('#edTimeout').value, 10) || 0)),
            parallel: ($('input[name="edParallel"]:checked') || {}).value || '允许',
            tags: draftTags.slice(),
            note: $('#edNote').value,
          });
          // 删除确认放到对话框 resolve 之后再做：避免在 showModal 内部嵌套
          // confirmDialog 覆盖 modalResolve 造成 Promise 永不 resolve。
          closeModal({ action: act, cmd: result });
        });
      }).then(async (r) => {
        if (!r) { rollbackDraft(); return; }
        if (r.action === 'delete') {
          rollbackDraft();
          const ok = await confirmDialog('删除命令',
            '确认删除「' + r.cmd.alias + '」？\n已启动的运行任务不受影响。');
          if (!ok) return;
          state.commands = state.commands.filter((c) => c.id !== r.cmd.id);
          state.selectedId = null; state.view = 'stats';
          invalidateCaches(); persistNow(); renderAll(); setStatus('已删除：' + r.cmd.alias); return;
        }
        let id = r.cmd.id;
        if (!id) {
          const info = await call('newId');
          id = (info && info.id) || 'b' + Date.now();
          r.cmd.id = id;
          state.commands.push(r.cmd);
        } else {
          const idx = state.commands.findIndex((c) => c.id === id);
          if (idx >= 0) state.commands[idx] = r.cmd;
          else state.commands.push(r.cmd);
        }
        r.cmd.tags.forEach((t) => addTagDef(t));
        // 收藏集草稿按最终 id 一次性落库：一条命令可同时进多个收藏集。
        materializeSets();
        setRows().forEach((row) => {
          const node = findSetByKey(row.key); if (!node) return;
          node.ids = node.ids || [];
          const has = node.ids.includes(id);
          if (draftSets.has(row.key) && !has) node.ids.push(id);
          if (!draftSets.has(row.key) && has && !isNew) node.ids = node.ids.filter((x) => x !== id);
        });
        invalidateCaches(); persistNow(); renderAll();
        state.selectedId = id; state.view = 'detail'; renderCmdList(); renderDetail();
        setStatus('已保存：' + r.cmd.alias);
        if (r.action === 'run') runCommand(id);
      });
  }
  function envText(env) {
    return Object.keys(env || {}).sort().map((k) => k + '=' + env[k]).join('\n');
  }
  function parseEnvText(text) {
    const out = {};
    String(text || '').split(/\r?\n/).forEach((line) => {
      line = line.trim();
      if (!line || line.startsWith('#') || !line.includes('=')) return;
      const i = line.indexOf('=');
      const key = line.slice(0, i).trim();
      if (key && !key.includes('=') && !key.includes(' ')) out[key] = line.slice(i + 1).trim();
    });
    return out;
  }

  /* ---------- 运行 ---------- */
  // 后端在后台线程推信号，可能早于 runCommand 的 Promise resolve 建立记录；
  // 用 rid 缓冲这些事件，记录建立后再回放，避免快命令输出丢失。
  const signalBuffer = new Map();   // rid -> [{type, args}]
  function bufferSignal(type, args) {
    const rid = args[0];
    if (!rid) return false;
    if (!signalBuffer.has(rid)) signalBuffer.set(rid, []);
    signalBuffer.get(rid).push({ type, args });
    return true;
  }
  function flushSignals(rid) {
    const pending = signalBuffer.get(rid);
    if (!pending) return;
    signalBuffer.delete(rid);
    pending.forEach((e) => {
      const h = handlers['record' + e.type];
      if (h) h.apply(null, e.args);
    });
  }
  async function runCommand(cid) {
    const cmd = findCmd(cid);
    if (!cmd) { toast('命令不存在', 'error'); return; }
    const r = await call('runCommand', cid);
    if (!r || !r.ok) { toast((r && r.error) || '运行失败', 'error'); return; }
    if (r.link) { setStatus('已打开：' + r.target); return; }
    const rec = {
      rid: r.rid, cid, alias: cmd.alias, seq: ++state.recordSeq,
      key: 'running', statusText: '运行中', detail: '', elapsed: '',
      pid: 0, output: [], done: false, startedAt: Date.now(),
    };
    state.records.unshift(rec);
    state.running.add(r.rid);
    if (state.records.length > 60) state.records.length = 60;
    syncRunningBadge(); renderRecords(); renderCmdList(); renderDetail(); renderStats();
    setStatus(r.error || ('运行中：' + cmd.alias + (r.instanceNote || '')));
    flushSignals(r.rid);   // 回放 Promise resolve 之前到达的信号
  }
  function wireSignals() {
    handlers.recordStarted = (rid, cid, alias, pid) => {
      const r = state.records.find((x) => x.rid === rid);
      if (!r) { bufferSignal('Started', [rid, cid, alias, pid]); return; }
      if (pid) { r.pid = pid; renderRecords(); }
    };
    handlers.recordOutput = (rid, text, isError) => {
      if (!state.records.some((x) => x.rid === rid)) {
        bufferSignal('Output', [rid, text, isError]); return;
      }
      appendOutput(rid, text, isError);
    };
    handlers.recordStatus = (rid, key, text, detail, elapsed) => {
      const r = state.records.find((x) => x.rid === rid);
      if (!r) { bufferSignal('Status', [rid, key, text, detail, elapsed]); return; }
      r.key = key; r.statusText = text; r.detail = detail; r.elapsed = elapsed;
      renderRecords();
    };
    handlers.recordFinished = (rid, cid, key, usageJson) => {
      const r = state.records.find((x) => x.rid === rid);
      if (!r) { bufferSignal('Finished', [rid, cid, key, usageJson]); return; }
      r.done = true; r.key = key;
      state.running.delete(rid);
      if (usageJson) {
        try { state.usage = JSON.parse(usageJson); } catch (_) {}
      }
      syncRunningBadge(); renderRecords(); renderCmdList(); renderDetail(); renderStats(); renderTree();
    };
    handlers.statusChanged = (text, ms) => setStatus(text, ms || 4000);
    handlers.toast = (msg, level) => toast(msg, level);
    handlers.storeChanged = () => call('bootstrap').then((b) => { if (b) applyBoot(b); });
  }

  /* ---------- 导入 / 导出 ---------- */
  async function exportConfig() {
    const path = await call('browseFile', 'save', '');
    if (!path || !path.path) return;
    const r = await call('exportConfig', path.path);
    if (r && r.ok) { toast('配置已导出：' + path.path); setStatus('已导出：' + path.path); }
    else toast((r && r.error) || '导出失败', 'error');
  }
  async function importConfig() {
    const path = await call('browseFile', 'open', '');
    if (!path || !path.path) return;
    const r = await showModal('<h2>导入配置</h2><div class="modal-msg">选择导入方式：<br>' +
      '<b>合并</b>：保留本地命令，追加快照中的新项；<b>替换</b>：用快照覆盖全部配置。</div>' +
      '<div class="modal-actions"><button class="btn" data-mact="cancel">取消</button>' +
      '<button class="btn" data-mact="merge">合并</button>' +
      '<button class="btn primary" data-mact="replace">替换</button></div>', true,
      () => bindModalButtons((a) => closeModal(a)));
    if (!r || r === 'cancel') return;
    const res = await call('importConfig', path.path, r);
    if (!res || !res.ok) { toast((res && res.error) || '导入失败', 'error'); return; }
    if (res.bootstrap) applyBoot(res.bootstrap);
    toast('配置已导入'); setStatus('已导入配置（' + r + '）');
  }
  async function exportDocument(fmt) {
    const path = await call('browseFile', 'save', '');
    if (!path || !path.path) return;
    const r = await call('exportDocument', path.path, fmt);
    if (r && r.ok) setStatus('已导出文档：' + r.path);
    else toast((r && r.error) || '导出失败', 'error');
  }

  /* ---------- 主题 / 字体 ---------- */
  function applyTheme(name) {
    const t = name === 'light' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', t);
    // 同步写 localStorage 供下次首屏预置，避免 bootstrap 与首屏竞态
    try { localStorage.setItem('desktools-theme-commandmap', t); } catch (e) {}
    state.ui.theme = name;
    fire('setTheme', name);
  }
  // 苹果风格皮肤：默认开启，与明暗主题正交，只叠加视觉层，不改 DOM/布局/功能。
  // 唯一入口：同步写 html[data-skin] + localStorage；菜单勾选态由 data-skin 派生。
  function applySkin(on, persist) {
    const apple = !!on;
    document.documentElement.setAttribute('data-skin', apple ? 'apple' : 'standard');
    try { localStorage.setItem('desktools-skin-commandmap', apple ? 'apple' : 'standard'); } catch (e) {}
    state.ui.skin = apple ? 'apple' : 'standard';
    if (persist) persistSoon();
    renderScopeChips();
  }
  function isAppleSkin() {
    return document.documentElement.getAttribute('data-skin') !== 'standard';
  }
  // Emoji 图标风格：纯外观偏好，默认线性 SVG，不触碰任何业务/功能逻辑。
  function isEmoji() {
    return document.documentElement.getAttribute('data-emoji') === '1';
  }
  function applyEmoji(on, persist) {
    const enabled = window.CMEmoji ? window.CMEmoji.set(on) : !!on;
    state.ui.emojiIcons = enabled ? '1' : '0';
    if (persist) persistSoon();
    return enabled;
  }
  function applyFontScale(scale) {
    state.ui.fontScale = scale;
    document.documentElement.style.zoom = String(1 + scale * 0.06);
    fire('setFontScale', scale);
    setStatus('界面字体档位：' + (scale >= 0 ? '+' : '') + scale);
  }

  /* ---------- 帮助 ---------- */
  function showHelp() {
    const shortcuts = [
      ['F1', '帮助 / 关于'], ['Ctrl+F', '聚焦搜索'], ['Esc', '清空搜索'],
      ['Ctrl+= / Ctrl+- / Ctrl+0', '字体放大 / 缩小 / 恢复'], ['Ctrl+Shift+L', '切换主题'],
    ];
    showModal('<h2>CommandMap — 帮助 / 关于</h2>' +
      '<div class="help-grid">保存命令、按标签管理，一键运行并实时查看输出与执行日志。<br><br>' +
      '<b>快捷键</b><br>' + shortcuts.map(([k, v]) => esc(k) + ' — ' + esc(v)).join('<br>') +
      '<br><br><b>纯本地</b>：无网络、无鉴权、无远程能力；配置与日志全部在本机。</div>' +
      '<div class="modal-actions"><button class="btn primary" data-mact="ok">关闭</button></div>', true,
      () => bindModalButtons((a) => { if (a === 'ok') closeModal('ok'); }));
  }
  function showOnboarding() {
    showModal('<h2>CommandMap — 快速上手</h2><div class="modal-msg">' +
      '① 建命令：左侧「＋ 新建命令」或右键树节点，中栏双击执行命令；右侧看完整命令体、标签与运行记录。<br><br>' +
      '② 搜索：Ctrl+F 聚焦过滤框，范围 chip 限定字段；勾选「仅在当前集合内搜索」叠加左树范围。<br><br>' +
      '③ 智能文件夹：按字段 / 操作符 / 值保存条件，自动收拢命中命令。</div>' +
      '<div class="modal-actions"><button class="btn primary" data-mact="ok">知道了</button></div>', true,
      () => bindModalButtons((a) => { if (a === 'ok') closeModal('ok'); }));
  }
  function showWarnings() {
    const lines = (state.warnings || []).map((w, i) => (i + 1) + '. ' + w);
    if (state.migrationNote) lines.unshift(state.migrationNote);
    messageModal('配置加载告警', lines.length ? lines : ['无告警']);
  }

  /* ---------- 事件绑定 ---------- */
  function bindEvents() {
    // 菜单
    // 原生菜单栏交互：hover 展开 / 相邻菜单切换 / 离开按钮与菜单区后收起
    const cancelMenuHide = () => { clearTimeout(menuHideTimer); menuHideTimer = 0; };
    const hideMenuSoon = () => {
      cancelMenuHide();
      menuHideTimer = setTimeout(() => {
        const dd = $('#dropdown'), tm = $('#toolsDropdown');
        if ($('.menu-top:hover') || (dd && !dd.hidden && dd.matches(':hover')) ||
            (tm && !tm.hidden && tm.matches(':hover'))) return;
        closeMenus();
      }, 160);
    };
    const showMenuFor = (btn) => {
      cancelMenuHide();
      closeMenus();
      const menu = btn.dataset.menu;
      const rect = btn.getBoundingClientRect();
      if (menu === 'tools') {
        const tm = $('#toolsDropdown');
        tm.hidden = false;
        placeMenu(tm, rect.left, rect.bottom + 2);
        btn.classList.add('open');
        return;
      }
      const items = menu === 'view' ? [
        { act: 'stats', label: '全库总览', shortcut: 'F2', ico: 'stats' },
        { act: 'sep1', sep: true },
        { act: 'zoom-in', label: '放大', shortcut: 'Ctrl+=' },
        { act: 'zoom-out', label: '缩小', shortcut: 'Ctrl+-' },
        { act: 'zoom-reset', label: '恢复默认', shortcut: 'Ctrl+0' },
        { act: 'sep2', sep: true },
        { act: 'appleskin', label: '苹果风格', checked: isAppleSkin() },
        { act: 'emoji', label: 'Emoji 图标风格', checked: isEmoji() },
        { act: 'theme-dark', label: '深色', checked: state.ui.theme === 'dark' },
        { act: 'theme-light', label: '浅色（米灰）', checked: state.ui.theme === 'light' },
      ] : [
        { act: 'help', label: '帮助 / 关于', shortcut: 'F1', ico: 'help' },
        { act: 'about', label: '关于 CommandMap' },
        { act: 'sep1', sep: true },
        { act: 'onboarding', label: '快速上手（三个技巧）' },
      ];
      openDropdown(btn, items, (act) => {
        if (act === 'stats') { state.selectedId = null; state.view = 'stats'; renderCmdList(); renderDetail(); persistSoon(); }
        else if (act === 'zoom-in') applyFontScale(state.ui.fontScale + 1);
        else if (act === 'zoom-out') applyFontScale(state.ui.fontScale - 1);
        else if (act === 'zoom-reset') applyFontScale(0);
        else if (act === 'appleskin') applySkin(!isAppleSkin(), true);
        else if (act === 'emoji') applyEmoji(!isEmoji(), true);
        else if (act === 'theme-dark') applyTheme('dark');
        else if (act === 'theme-light') applyTheme('light');
        else if (act === 'help' || act === 'about') showHelp();
        else if (act === 'onboarding') showOnboarding();
      }, rect.left, rect.bottom + 2);
      btn.classList.add('open');
    };
    $$('.menu-top').forEach((btn) => {
      btn.addEventListener('mouseenter', () => {
        cancelMenuHide();
        if (!btn.classList.contains('open')) showMenuFor(btn);
      });
      btn.addEventListener('mouseleave', hideMenuSoon);
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        cancelMenuHide();
        if (btn.classList.contains('open')) closeMenus();
        else showMenuFor(btn);
      });
    });
    ['dropdown', 'toolsDropdown'].forEach((id) => {
      const el = $(id); if (!el) return;
      el.addEventListener('mouseenter', cancelMenuHide);
      el.addEventListener('mouseleave', hideMenuSoon);
    });
    // 主题入口统一在「视图」菜单（苹果风格 / 深色 / 浅色），右上角不再放切换按钮
    document.addEventListener('click', () => {
      closeMenus();
      if (_pickerOpen && !_suppressDocClick) closePicker();
    });

    // 搜索
    const search = $('#search');
    let searchTimer = 0;
    search.addEventListener('input', () => {
      state.searchText = search.value;
      search.parentElement.classList.toggle('has-text', !!search.value);
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => { renderCmdList(); renderDetail(); }, 60);
    });
    $('#searchClear').addEventListener('click', () => {
      search.value = ''; state.searchText = '';
      search.parentElement.classList.remove('has-text');
      renderCmdList(); renderDetail(); search.focus();
    });
    $('#localSearch').addEventListener('change', (e) => {
      state.localSearch = e.target.checked; renderCmdList(); renderDetail(); persistSoon();
    });
    $('#skipTimeout').addEventListener('change', (e) => {
      state.skipTimeout = e.target.checked;
      state.settings.skipTimeout = state.skipTimeout;
      fire('setSkipTimeout', JSON.stringify(state.skipTimeout));
      setStatus(state.skipTimeout ? '已开启全局跳过超时' : '已关闭全局跳过超时');
    });

    // 工具菜单（统计 / 导出导入 / 文档导出）
    const statsBtn = $('#statsBtn');
    if (statsBtn) statsBtn.addEventListener('click', () => {
      closeMenus();
      state.selectedId = null; state.view = 'stats'; renderCmdList(); renderDetail(); persistSoon();
    });
    $('#newCmdBtn').addEventListener('click', () => openCommandDialog(null));
    $('#exportBtn').addEventListener('click', () => { closeMenus(); exportConfig(); });
    $('#importBtn').addEventListener('click', () => { closeMenus(); importConfig(); });
    $('#toolsDropdown').querySelector('[data-act="export-md"]').addEventListener('click', () => { closeMenus(); exportDocument('md'); });
    $('#toolsDropdown').querySelector('[data-act="export-html"]').addEventListener('click', () => { closeMenus(); exportDocument('html'); });
    $('#warnBtn').addEventListener('click', showWarnings);

    // 右栏按钮
    $('#runBtn').addEventListener('click', () => runCommand(state.selectedId));
    $('#editBtn').addEventListener('click', () => openCommandDialog(state.selectedId));
    $('#blockedBtn').addEventListener('click', () => {
      const r = state.records.find((x) => x.cid === state.selectedId && !x.done);
      if (r) fire('stopCommand', r.rid);
    });

    // 模态遮罩点击外部关闭
    $('#modalOverlay').addEventListener('mousedown', (e) => {
      if (e.target === $('#modalOverlay')) closeModal(null);
    });

    // 快捷键
    document.addEventListener('keydown', (e) => {
      const tag = (e.target.tagName || '').toLowerCase();
      const typing = tag === 'input' || tag === 'textarea';
      if (e.key === 'F1') { e.preventDefault(); showHelp(); return; }
      if (e.key === 'F2') {
        e.preventDefault();
        state.selectedId = null; state.view = 'stats'; renderCmdList(); renderDetail(); persistSoon();
        return;
      }
      if (e.ctrlKey && (e.key === 'f' || e.key === 'F')) { e.preventDefault(); search.focus(); search.select(); return; }
      if (e.ctrlKey && (e.key === '=' || e.key === '+')) { e.preventDefault(); applyFontScale(state.ui.fontScale + 1); return; }
      if (e.ctrlKey && e.key === '-') { e.preventDefault(); applyFontScale(state.ui.fontScale - 1); return; }
      if (e.ctrlKey && e.key === '0') { e.preventDefault(); applyFontScale(0); return; }
      if (e.ctrlKey && e.shiftKey && (e.key === 'L' || e.key === 'l')) {
        e.preventDefault(); applyTheme(state.ui.theme === 'dark' ? 'light' : 'dark'); return;
      }
      if (e.key === 'Escape') {
        // 编辑框内打开面板时，Esc 先关面板；否则会误把整个编辑框关掉。
        if (_pickerOpen) { closePicker(); return; }
        if (!$('#modalOverlay').hidden) { closeModal(null); return; }
        if (!$('#contextMenu').hidden || !$('#dropdown').hidden) { closeMenus(); return; }
        if (search.value) { search.value = ''; state.searchText = ''; renderCmdList(); renderDetail(); }
        return;
      }
      if (typing) return;
      if (e.ctrlKey && (e.key === 't' || e.key === 'T')) {
        if (state.selectedId) {
          e.preventDefault();
          const card = $('#cmdList .cmd-card[data-id="' + (window.CSS && CSS.escape ? CSS.escape(state.selectedId) : state.selectedId) + '"]');
          showCmdTagPicker([state.selectedId], card || $('#editBtn'), null);
        }
        return;
      }
    });

    bindSplitters();
    window.addEventListener('resize', () => positionScopePill(true));
    window.addEventListener('beforeunload', () => { persistNow(); });
  }
  function bindSplitters() {
    $$('.splitter').forEach((sp) => {
      sp.addEventListener('mousedown', (e) => {
        e.preventDefault();
        const idx = Number(sp.dataset.split);
        const left = idx === 0 ? $('#sidebar') : $('#midcol');
        const x0 = e.clientX;
        const w0 = left.getBoundingClientRect().width;
        sp.classList.add('dragging');
        const move = (ev) => {
          const w = Math.max(idx === 0 ? 180 : 220, Math.min(560, w0 + ev.clientX - x0));
          left.style.width = w + 'px';
          left.style.flexBasis = w + 'px';
          if (idx === 0) positionScopePill(true);
        };
        const up = () => {
          sp.classList.remove('dragging');
          document.removeEventListener('mousemove', move);
          document.removeEventListener('mouseup', up);
          const sw = $('#sidebar').getBoundingClientRect().width;
          const mw = $('#midcol').getBoundingClientRect().width;
          const total = $('#workspace').getBoundingClientRect().width;
          state.split = [sw, mw, [sw / total, mw / total, 1 - (sw + mw) / total]];
          persistSoon();
        };
        document.addEventListener('mousemove', move);
        document.addEventListener('mouseup', up);
      });
    });
  }

  /* ---------- 引导 ---------- */
  function applySplit(boot) {
    const ui = boot.ui || {};
    const ratio = ui.splitterRatio;
    const sizes = ui.splitter;
    const ws = $('#workspace').getBoundingClientRect().width || 1060;
    let sw, mw;
    if (Array.isArray(ratio) && ratio.length === 3 && ratio.every((v) => v > 0)) {
      sw = Math.round(ws * ratio[0]); mw = Math.round(ws * ratio[1]);
    } else if (Array.isArray(sizes) && sizes.length === 3) {
      sw = sizes[0]; mw = sizes[1];
    } else { sw = 250; mw = 300; }
    $('#sidebar').style.width = sw + 'px';
    $('#sidebar').style.flexBasis = sw + 'px';
    $('#midcol').style.width = mw + 'px';
    $('#midcol').style.flexBasis = mw + 'px';
    state.split = [sw, mw, null];
  }
  function applyBoot(boot) {
    state.commands = Array.isArray(boot.commands) ? boot.commands : [];
    state.settings = boot.settings && typeof boot.settings === 'object' ? boot.settings : {};
    state.usage = boot.usage && typeof boot.usage === 'object' ? boot.usage : {};
    state.warnings = Array.isArray(boot.warnings) ? boot.warnings : [];
    state.migrationNote = boot.migrationNote || '';
    state.ui = boot.ui || state.ui;
    const ui = state.ui;
    document.documentElement.setAttribute('data-theme', ui.theme === 'light' ? 'light' : 'dark');
    // 苹果皮肤默认开启：仅后端显式存档 standard 才回退，尊重首屏脚本已应用的状态。
    if (ui.skin === 'standard') applySkin(false, false);
    // Emoji 图标风格：后端有记录时以后端为准，否则沿用首屏 localStorage 值。
    if (window.CMEmoji && ui.emojiIcons !== undefined) {
      window.CMEmoji.set(ui.emojiIcons === '1' || ui.emojiIcons === true);
    }
    state.ui.emojiIcons = isEmoji() ? '1' : '0';
    document.documentElement.style.zoom = String(1 + (ui.fontScale || 0) * 0.06);
    const nav = ui.nav || {};
    state.nav = {
      expanded: nav.expanded && typeof nav.expanded === 'object' ? nav.expanded : {},
      filter: nav.filter && nav.filter.kind ? nav.filter : { kind: 'all', key: 'freq', path: 'freq' },
      selected_id: nav.selected_id || null,
    };
    state.tagExpanded = !!ui.tagExpanded;
    state.skipTimeout = !!state.settings.skipTimeout;
    $('#skipTimeout').checked = state.skipTimeout;
    ensureSetSids(allSets(), '');
    // 尊重存档：有导航存档时 selected_id=null 表示用户主动停在总览统计页；
    // 首次启动（无存档）才自动选中第一条命令。
    const hadSavedNav = !!(nav.filter && nav.filter.kind);
    const saved = state.nav.selected_id;
    if (hadSavedNav) {
      state.selectedId = saved && findCmd(saved) ? saved : null;
    } else {
      state.selectedId = (state.commands[0] || {}).id || null;
    }
    state.view = state.selectedId ? 'detail' : 'stats';
    if (state.warnings.length) { $('#warnBtn').hidden = false; $('#warnBtn').textContent = '配置告警 ' + state.warnings.length; }
    applySplit(boot);
    invalidateCaches();
    renderAll();
    if (state.migrationNote) setStatus(state.migrationNote, 15000);
    else if (state.warnings.length) setStatus('配置容错加载：' + state.warnings.length + ' 处回退，点右下角查看', 15000);
  }
  async function init() {
    hydrateIcons();
    await connect();
    bindEvents();
    const boot = await call('bootstrap');
    if (!boot) { setStatus('初始化失败：无法加载配置', 0); return; }
    applyBoot(boot);
    setTimeout(() => { $('#search').focus(); }, 50);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
