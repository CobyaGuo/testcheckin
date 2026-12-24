/* SSHMap ui/app.js — pywebview 版前端（批次1：骨架 + 引导）
   全局：window.__smEmit(signalName, argsJson) 由后端注入；后端 API 走 window.pywebview.api。
   数据层在前端持有一份镜像（hosts/commands/settings/ui），配置落盘交由后端 api。 */
(function () {
  'use strict';
  const { ico, esc, placeMenu, mkTreeNode, guideGeom, lightTreePath, badgeIcon } = window.FMUI;
  const $ = (id) => document.getElementById(id);
  const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));
  const api = () => window.pywebview && window.pywebview.api;

  const S = {
    hosts: [], commands: [], settings: {}, warnings: [], ui: {},
    navScope: { kind: 'all', key: '' }, searchText: '', hostFilter: '',
    navTree: [], visibleHosts: [], visibleCommands: [],
    activeSid: null, activeHostId: null, sessions: [], views: {}, terms: {},
    booted: false,
  };

  // ---------------- boot ----------------
  function applyTheme(name) {
    const t = name === 'light' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', t);
    // 同步写 localStorage 供下次首屏预置，避免 bootstrap 与首屏竞态
    try { localStorage.setItem('desktools-theme-sshmap', t); } catch (e) {}
    S.ui.theme = t;
    refreshTermThemes();
  }
  // 苹果皮肤：与明暗主题正交，只叠加视觉层，不改 DOM / 布局 / 交互。
  // 默认开启；仅显式 'standard' 回退经典皮肤。唯一入口同步写 data-skin 与 localStorage。
  function applySkin(on, persist) {
    const apple = !!on;
    document.documentElement.setAttribute('data-skin', apple ? 'apple' : 'standard');
    try { localStorage.setItem('desktools-skin-sshmap', apple ? 'apple' : 'standard'); } catch (e) {}
    S.ui.skin = apple ? 'apple' : 'standard';
    positionScopePill(true);
    refreshTermThemes();
    if (persist) persistUi();
  }
  function isAppleSkin() {
    return document.documentElement.getAttribute('data-skin') !== 'standard';
  }
  function isEmoji() {
    return document.documentElement.getAttribute('data-emoji') === '1';
  }
  function applyEmoji(on, persist) {
    const enabled = window.SMEmoji ? window.SMEmoji.set(on) : !!on;
    S.ui.emojiIcons = enabled ? '1' : '0';
    if (persist) persistUi();
    return enabled;
  }
  function appleMotionEnabled() {
    return document.documentElement.getAttribute('data-skin') === 'apple' &&
           !window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  }
  // 搜索范围胶囊：单个 Apple 蓝滑块跨项平滑滑动，分隔条/字体/窗口变化时即时跟随
  function positionScopePill(instant) {
    const host = $('scopeChips');
    if (!host) return;
    const apple = document.documentElement.getAttribute('data-skin') === 'apple';
    let pill = host.querySelector('.chip-pill');
    if (apple && !pill) {
      pill = document.createElement('span');
      pill.className = 'chip-pill';
      pill.setAttribute('aria-hidden', 'true');
      host.insertBefore(pill, host.firstChild);
    }
    if (!apple && pill) { pill.remove(); pill = null; }
    const active = host.querySelector('.chip.active');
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

  async function boot() {
    if (boot._started) return;           // 防 pywebviewready 与 api 就绪双触发导致重复绑定
    if (!api()) { setTimeout(boot, 60); return; }
    boot._started = true;
    let data;
    try {
      const raw = await api().bootstrap();
      data = typeof raw === 'string' ? JSON.parse(raw) : raw;
    } catch (e) {
      $('statusText').textContent = '引导失败：' + e;
      return;
    }
    S.hosts = data.hosts || [];
    S.commands = data.commands || [];
    S.settings = data.settings || {};
    S.warnings = data.warnings || [];
    S.ui = data.ui || {};
    applyTheme(S.ui.theme || 'dark');
    // 苹果皮肤默认开启；仅后端显式保存 standard 才回退经典皮肤
    applySkin(S.ui.skin !== 'standard', false);
    // Emoji 图标风格：后端有记录时以后端为准，否则沿用首屏 localStorage 值
    if (window.SMEmoji && S.ui.emojiIcons !== undefined) {
      window.SMEmoji.set(S.ui.emojiIcons === '1' || S.ui.emojiIcons === true);
    }
    S.ui.emojiIcons = isEmoji() ? '1' : '0';
    applyFontScale(S.ui.fontScale || 0);
    // 先恢复栏位可见性，再按权重布局，避免隐藏栏仍占位导致右侧空白
    if (S.ui.hostPaneVisible === false) $('hostcol').hidden = true;
    if (S.ui.detailPaneVisible === false) $('detailcol').hidden = true;
    applySavedLayout();
    S.booted = true;

    // 把 HTML 里的 data-ico 占位替换成 SVG 图标（与 CommandMap 同款）
    $$('[data-ico]').forEach((el) => { el.innerHTML = ico(el.getAttribute('data-ico')); });
    if (window.SMEmoji) window.SMEmoji.paint(document.documentElement);

    buildScopeChips();
    renderNavTree();
    renderHostList();
    renderSessionCards();
    bindSplitters();
    bindTopBar();
    bindInputs();
    bindGlobals();

    // 向后端取导航树与默认范围数据
    await refreshNav();

    // 右栏默认显示全库总览，消除大空格（与 CommandMap 一致）；若用户已隐藏则保持隐藏
    await showStats(false);

    // 初始化会话态（新进程通常无会话）
    updateActiveHeader();

    if (S.warnings.length) {
      toastConfigWarnings(S.warnings);
    }
    $('statusText').textContent = '就绪 · ' + S.hosts.length + ' 台主机 / ' + S.commands.length + ' 条命令';
  }

  // ---------------- 导航数据（后端口径） ----------------
  async function refreshNav() {
    if (!api()) return;
    try {
      const treeRaw = await api().navTree();
      S.navTree = typeof treeRaw === 'string' ? JSON.parse(treeRaw) : treeRaw;
      const scopeRaw = await api().setScope(JSON.stringify(S.navScope), S.searchText);
      applyScopePayload(typeof scopeRaw === 'string' ? JSON.parse(scopeRaw) : scopeRaw);
    } catch (e) {
      console.error('nav refresh failed', e);
    }
  }

  function applyScopePayload(payload) {
    if (!payload) return;
    S.navScope = payload.scope || S.navScope;
    S.visibleHosts = payload.hosts || [];
    S.visibleCommands = payload.commands || [];
    renderNavTree();
    renderHostList();
    renderPills();
  }

  async function pushScope() {
    if (!api()) return;
    try {
      const raw = await api().setScope(JSON.stringify(S.navScope), S.searchText);
      applyScopePayload(typeof raw === 'string' ? JSON.parse(raw) : raw);
    } catch (e) { console.error(e); }
  }

  function applyFontScale(scale) {
    const base = 14;
    document.documentElement.style.fontSize = (base + (scale || 0)) + 'px';
    positionScopePill(true);
  }

  const layoutCols = () => [$('sidebar'), $('hostcol'), $('termcol'), $('detailcol')];
  const DEFAULT_RATIO = [0.18, 0.18, 0.46, 0.18];
  function syncSplitters() {
    const cols = layoutCols();
    document.querySelectorAll('.splitter').forEach((sp) => {
      const idx = parseInt(sp.dataset.split, 10);
      sp.hidden = !cols[idx] || !cols[idx + 1] || cols[idx].hidden || cols[idx + 1].hidden;
    });
  }
  // 用 flex-grow 权重而非固定像素：隐藏栏后其余栏自动填满，不再留下空白。
  // bases（可选）：每栏当前像素宽度。拖动结束回填时必须传入，以当前像素作为
  // flex-basis；若用 0px 作基准，浏览器会在 box-sizing:border-box + padding +
  // min-width 约束下重新分配（实测其它分割线漂移 25px），界面会“自己跳”。
  function applyFlexWeights(weights, bases) {
    const cols = layoutCols();
    const list = weights || DEFAULT_RATIO;
    const sum = cols.reduce((a, c, i) => a + (c && !c.hidden ? Math.max(0.01, list[i] || 0) : 0), 0) || 1;
    // 先统一读再统一写，避免边读边写触发同步重排
    const px = cols.map((c, i) => (c && !c.hidden
      ? (bases && bases[i] != null ? bases[i] : 0) : 0));
    cols.forEach((c, i) => {
      if (!c || c.hidden) return;
      c.style.flex = (Math.max(0.01, list[i] || 0) / sum) + ' 1 ' + px[i] + 'px';
    });
    syncSplitters();
  }
  function applySavedLayout() {
    const ratio = S.ui.splitterRatio;
    applyFlexWeights(Array.isArray(ratio) && ratio.length === 4 ? ratio : DEFAULT_RATIO);
    positionScopePill(true);
  }
  function layoutFromWidths() {
    const cols = layoutCols();
    const prev = Array.isArray(S.ui.splitterRatio) && S.ui.splitterRatio.length === 4
      ? S.ui.splitterRatio : DEFAULT_RATIO;
    const widths = cols.map((c, i) => (c && !c.hidden ? c.offsetWidth : (prev[i] || DEFAULT_RATIO[i])));
    const total = cols.reduce((a, c, i) => a + (c && !c.hidden ? widths[i] : 0), 0) || 1;
    const weights = cols.map((c, i) => (c && !c.hidden ? Math.max(0.01, widths[i] / total) : (prev[i] || DEFAULT_RATIO[i])));
    // 关键：把当前像素作为 flex-basis 回填，松手时其它栏与分割线保持原位
    applyFlexWeights(weights, widths);
    S.ui.splitterRatio = weights;
  }

  // ---------------- 顶栏 / 菜单（与 CommandMap 同款） ----------------
  let menuHideTimer = 0;
  function closeMenus() {
    clearTimeout(menuHideTimer); menuHideTimer = 0;
    const dd = $('dropdown'); if (dd) dd.hidden = true;
    const cm = $('contextMenu'); if (cm) cm.hidden = true;
    const pm = $('pickerMenu'); if (pm) pm.hidden = true;
    $$('.menu-top, .icon-btn').forEach((b) => b.classList.remove('open'));
  }
  function menuHtml(items) {
    return items.map((it) => {
      if (it.sep) return '<div class="menu-sep"></div>';
      // 勾选符统一放在条目末尾（与 CommandMap 一致）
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
  function openDropdown(btn, items, onAct, x, y) {
    const dd = $('dropdown');
    dd.innerHTML = menuHtml(items);
    dd.hidden = false;
    bindMenu(dd, items, onAct);
    placeMenu(dd, x, y);
    if (btn) btn.classList.add('open');
  }

  // 原生菜单栏交互：hover 展开 / 相邻菜单切换 / 离开按钮与菜单区后收起
  function cancelMenuHide() { clearTimeout(menuHideTimer); menuHideTimer = 0; }
  function hideMenuSoon() {
    cancelMenuHide();
    menuHideTimer = setTimeout(() => {
      if (document.querySelector('.menu-top:hover') || $('dropdown').matches(':hover')) return;
      closeMenus();
    }, 160);
  }
  function showMenuFor(btn) {
    cancelMenuHide();
    closeMenus();
    const menu = btn.dataset.menu;
    const rect = btn.getBoundingClientRect();
    let items = [];
    let onAct = () => {};
    if (menu === 'view') {
      items = [
        { act: 'pane-host', label: (S.ui.hostPaneVisible === false ? '显示' : '隐藏') + '主机栏' },
        { act: 'pane-detail', label: (S.ui.detailPaneVisible === false ? '显示' : '隐藏') + '详情栏' },
        { act: 'sep1', sep: true },
        { act: 'zoom-in', label: '放大', shortcut: 'Ctrl+=' },
        { act: 'zoom-out', label: '缩小', shortcut: 'Ctrl+-' },
        { act: 'zoom-reset', label: '恢复默认', shortcut: 'Ctrl+0' },
        { act: 'sep2', sep: true },
        { act: 'stats', label: '全库总览', shortcut: 'F2' },
        { act: 'sep3', sep: true },
        { act: 'emoji', label: 'Emoji 图标风格', checked: isEmoji() },
        { act: 'appleskin', label: '苹果风格', checked: isAppleSkin() },
        { act: 'theme-dark', label: '深色', checked: S.ui.theme === 'dark' },
        { act: 'theme-light', label: '浅色（米灰）', checked: S.ui.theme === 'light' },
      ];
      onAct = (act) => {
        if (act === 'pane-host') { togglePane('hostcol', 'hostPaneVisible'); persistUi(); }
        else if (act === 'pane-detail') { togglePane('detailcol', 'detailPaneVisible'); persistUi(); }
        else if (act === 'zoom-in') setFontScale(1);
        else if (act === 'zoom-out') setFontScale(-1);
        else if (act === 'zoom-reset') setFontScale(-(parseInt(S.ui.fontScale || 0, 10) || 0));
        else if (act === 'stats') showStats(true);
        else if (act === 'emoji') {
          applyEmoji(!isEmoji(), true);
        }
        else if (act === 'appleskin') {
          const on = !isAppleSkin();
          applySkin(on, true);
          toast(on ? '苹果风格已开启' : '已恢复经典风格');
        }
        else if (act === 'theme-dark' || act === 'theme-light') setTheme(act === 'theme-dark' ? 'dark' : 'light');
      };
    } else if (menu === 'tools') {
      items = [
        { act: 'new-session', label: '新建会话', ico: 'terminal', shortcut: 'Ctrl+N' },
        { act: 'new-host', label: '新建主机', ico: 'folder' },
        { act: 'new-cmd', label: '新建快捷命令', ico: 'cmd' },
        { act: 'sep1', sep: true },
        { act: 'batch', label: '批量执行…' },
        { act: 'ext-term', label: '外部终端打开' },
        { act: 'sep2', sep: true },
        { act: 'export-md', label: '导出连接手册 (Markdown)', ico: 'doc' },
        { act: 'export-html', label: '导出连接手册 (HTML)', ico: 'globe' },
      ];
      onAct = (act) => {
        if (act === 'new-session') openSessionDialog();
        else if (act === 'new-host') openHostDialog(null);
        else if (act === 'new-cmd') openCommandDialog(null);
        else if (act === 'batch') openBatchDialog();
        else if (act === 'ext-term') $('extTermBtn').onclick();
        else if (act === 'export-md') downloadDoc('md');
        else if (act === 'export-html') downloadDoc('html');
      };
    } else {
      // 帮助：快捷键表已并入「帮助 / 关于」弹窗，去掉重复的独立入口
      items = [
        { act: 'help', label: '帮助 / 关于', ico: 'help', shortcut: 'F1' },
      ];
      onAct = () => showHelp();
    }
    openDropdown(btn, items, onAct, rect.left, rect.bottom + 2);
  }

  function openCreateMenu(btn) {
    cancelMenuHide();
    closeMenus();
    const rect = btn.getBoundingClientRect();
    openDropdown(btn, [
      { act: 'new-host', label: '新建主机', ico: 'folder' },
      { act: 'new-cmd', label: '新建快捷命令', ico: 'cmd' },
      { act: 'sep', sep: true },
      { act: 'new-session', label: '新建会话', ico: 'terminal', shortcut: 'Ctrl+N' },
    ], (act) => {
      if (act === 'new-host') openHostDialog(null);
      else if (act === 'new-cmd') openCommandDialog(null);
      else if (act === 'new-session') openSessionDialog();
    }, rect.left, rect.bottom + 2);
  }

  function bindTopBar() {
    // 唯一的「添加」按钮：纯图标，点击后选择新建主机 / 命令 / 会话
    $('newSessionBtn').onclick = (e) => {
      const btn = e.currentTarget;
      if (btn.classList.contains('open')) closeMenus();
      else openCreateMenu(btn);
    };
    $('newSessionBtn').addEventListener('mouseleave', hideMenuSoon);
    $('newHostBtn').onclick = () => openHostDialog(null);
    $('addQuickBtn').onclick = () => openCommandDialog(null);
    $('paletteBtn').onclick = openCommandPalette;
    $('detailCloseBtn').onclick = () => {
      togglePane('detailcol', 'detailPaneVisible');
      persistUi();
    };
    // 主题入口统一在「视图」菜单（苹果风格 / 深色 / 浅色），右上角不再放切换按钮

    // 菜单栏：视图 / 工具 / 帮助（hover 展开，移出关闭，点击可切换）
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
    const dd = $('dropdown');
    dd.addEventListener('mouseenter', cancelMenuHide);
    dd.addEventListener('mouseleave', hideMenuSoon);

    $('drawerToggle').onclick = () => {
      const p = $('drawerPanel');
      p.hidden = !p.hidden;
      $('drawerToggle').textContent = p.hidden ? '▾ 展开' : '▴ 收起';
      S.ui.drawerExpanded = !p.hidden;
      persistUi();
    };
    if (S.ui.drawerExpanded) $('drawerToggle').click();
    syncSplitters();
  }

  function togglePane(colId, key) {
    const col = $(colId);
    col.hidden = !col.hidden;
    S.ui[key] = !col.hidden;
    syncSplitters();
    // 显式按可见栏重新归一：隐藏右栏后终端栏立即吸收剩余宽度
    applyFlexWeights(S.ui.splitterRatio || DEFAULT_RATIO);
  }

  // ---------------- 左栏 ----------------
  const SCOPES = [
    ['all', '全部'], ['frequent', '常用'], ['recent', '最近'], ['sets', '收藏'],
    ['smarts', '智能'], ['tags', '标签'], ['hosts', '主机'],
  ];
  function buildScopeChips() {
    const host = $('scopeChips');
    if (host._chipsBound) { positionScopePill(true); return; }
    // 只建一次 DOM 并绑定一次：刷新数据时保留滑块，避免重建导致闪断
    host.innerHTML = '';
    if (document.documentElement.getAttribute('data-skin') === 'apple') {
      const pill = document.createElement('span');
      pill.className = 'chip-pill';
      pill.setAttribute('aria-hidden', 'true');
      host.appendChild(pill);
    }
    SCOPES.forEach(([key, label]) => {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'chip' + (key === 'all' ? ' active' : '');
      b.textContent = label;
      b.dataset.scope = key;
      b.onclick = () => {
        if (S.navScope && S.navScope.kind === (key === 'all' ? 'all' : key)) return;
        S.navScope = { kind: key === 'all' ? 'all' : key, key: '' };
        host.querySelectorAll('.chip').forEach((x) => x.classList.toggle('active', x === b));
        positionScopePill();
        pushScope();
      };
      host.appendChild(b);
    });
    host._chipsBound = true;
    positionScopePill(true);
  }

  // ---------------- 导航树（后端数据 + 与 CommandMap 同款渲染） ----------------
  // 展开状态持久化：S.ui.navExpanded = { path: true/false }
  function navExpanded(path, def) {
    const store = S.ui.navExpanded || (S.ui.navExpanded = {});
    if (store[path] == null) store[path] = !!def;
    return !!store[path];
  }
  function persistNavSoon() {
    clearTimeout(persistNavSoon._t);
    persistNavSoon._t = setTimeout(() => { if (api()) api().setUiState(JSON.stringify(S.ui)); }, 250);
  }

  function renderNavTree() {
    const host = $('navTree');
    host.innerHTML = '';
    // 把分区拍平成一棵连续的树：分区是 depth0 的 group 节点，子节点递归展开。
    const top = S.navTree.map((sec) => ({
      kind: 'section', key: sec.id, path: 'sec.' + sec.id,
      label: sec.label, icon: sec.icon, count: sec.count,
      scope: sec.id === 'stats' ? null : { kind: sec.id === 'commands' ? 'all' : sec.id, key: '' },
      stats: sec.id === 'stats', children: sec.nodes || [],
      expanded: navExpanded('sec.' + sec.id, sec.defaultOpen !== false),
      group: true,
    }));
    const draw = (nodes, parentKey, lastFlags, depth) => {
      nodes.forEach((n, i) => {
        const flags = lastFlags.concat([i === nodes.length - 1]);
        const hasKids = !!(n.children && n.children.length);
        if (hasKids && n.expanded == null) n.expanded = navExpanded(n.path, false);
        const row = mkNavNode(n, depth, flags, parentKey, hasKids);
        row.dataset.kind = n.kind || '';
        row.dataset.key = n.key == null ? '' : String(n.key);
        row.dataset.path = n.path || '';
        host.appendChild(row);
        if (hasKids && n.expanded) draw(n.children, n.path || '', flags, depth + 1);
      });
    };
    draw(top, '', [], 0);
    // 高亮当前选中项的祖先路径
    const sel = $$('.tree-node.active', host);
    if (sel.length) lightTreePath(sel[0]);
  }

  function mkNavNode(n, depth, flags, parentKey, hasKids) {
    const editable = n.kind === 'tag' || n.kind === 'set' || n.kind === 'smart' ||
      (n.kind === 'section' && (n.key === 'sets' || n.key === 'tags'));
    const scopeKey = n.scope ? (n.scope.kind + ':' + (n.scope.key || '')) : '';
    const selKey = S.navScope ? (S.navScope.kind + ':' + (S.navScope.key || '')) : '';
    const active = !n.stats && scopeKey && scopeKey === selKey && n.kind !== 'section';
    const node = mkTreeNode({
      label: n.label, icon: n.icon || 'cmd', count: n.count, depth,
      className: 'tree-group' + (depth === 0 ? ' tree-group-root' : ''),
      guides: depth ? guideGeom(depth, flags) : null,
      chevronSlot: depth === 0, tkey: n.path, tparent: parentKey,
      expanded: hasKids ? (n.expanded != null ? n.expanded : false) : undefined,
      active: active,
      title: n.note || '',
      onEdit: editable ? () => onTreeEdit(n) : null,
      editSlot: !editable,
      onToggle: hasKids ? () => {
        n.expanded = !n.expanded;
        S.ui.navExpanded = S.ui.navExpanded || {};
        S.ui.navExpanded[n.path] = n.expanded;
        persistNavSoon();
        renderNavTree();
      } : undefined,
      onClick: () => {
        if (isStatsNode(n)) { showStats(true); return; }
        if (n.scope) { S.navScope = n.scope; pushScope(); }
        if (n.kind === 'cmd') showCommandDetailById(n.key);
        else if (n.kind === 'host') { const h = S.hosts.find(x => x.id === n.key); if (h) showHostDetail(h); }
      },
    });
    node.addEventListener('contextmenu', (e) => onTreeContext(e, n));
    return node;
  }

  function isStatsNode(n) {
    return !!n.stats || n.kind === 'section' && n.key === 'stats';
  }

  // ---------- 树的编辑 / 右键菜单（与 CommandMap 同款：标签、收藏集在树上管理） ----------
  function findSetNode(id) {
    return (S.settings.sets || []).find((s) => s.id === id) || null;
  }
  function onTreeEdit(n) {
    const act = n.kind === 'tag' ? 'tag-desc'
      : n.kind === 'set' ? 'set-rename'
      : n.kind === 'smart' ? 'smart-desc'
      : n.kind === 'section' && n.key === 'sets' ? 'set-new'
      : n.kind === 'section' && n.key === 'tags' ? 'tag-new' : 'noop';
    handleTreeAction(act, n);
  }

  function onTreeContext(e, n) {
    e.preventDefault(); e.stopPropagation();
    let items = [];
    if (n.kind === 'tag') {
      items = [
        { act: 'tag-new-child', label: '新建子标签（路径 /）', ico: 'plus' },
        { act: 'tag-rename', label: '重命名', ico: 'edit' },
        { act: 'tag-desc', label: '编辑描述' },
        { act: 'tag-delete', label: '删除标签', ico: 'trash' },
      ];
    } else if (n.kind === 'set') {
      items = [
        { act: 'set-new-child', label: '新建子收藏集', ico: 'plus' },
        { act: 'set-rename', label: '重命名', ico: 'edit' },
        { act: 'set-desc', label: '编辑描述' },
        { act: 'set-delete', label: '删除收藏集', ico: 'trash' },
      ];
    } else if (n.kind === 'smart') {
      items = [
        { act: 'smart-desc', label: '编辑描述' },
        { act: 'smart-delete', label: '删除', ico: 'trash' },
      ];
    } else if (n.kind === 'section' && n.key === 'sets') {
      items = [{ act: 'set-new', label: '新建收藏集', ico: 'plus' }];
    } else if (n.kind === 'section' && n.key === 'tags') {
      items = [{ act: 'tag-new', label: '新建标签（支持 / 多级）', ico: 'plus' }];
    } else if (n.kind === 'cmd') {
      items = [
        { act: 'cmd-send', label: '发送到当前会话', ico: 'play' },
        { act: 'cmd-edit', label: '编辑命令', ico: 'edit' },
      ];
    } else if (n.kind === 'host') {
      items = [
        { act: 'host-connect', label: '连接', ico: 'terminal' },
        { act: 'host-edit', label: '编辑主机', ico: 'edit' },
      ];
    }
    if (!items.length) return;
    const cm = $('contextMenu');
    cm.dataset.owner = 'tree';
    cm.innerHTML = menuHtml(items);
    bindMenu(cm, items, (act) => handleTreeAction(act, n));
    cm.hidden = false;
    placeMenu(cm, e.clientX, e.clientY);
  }

  async function handleTreeAction(act, n) {
    if (!act || act === 'noop') return;
    const key = n.key;
    // 命令 / 主机动作
    if (act === 'cmd-send') { if (api()) api().sendCommand(key); return; }
    if (act === 'cmd-edit') { const c = S.commands.find(x => x.id === key); if (c) openCommandDialog(c); return; }
    if (act === 'host-connect') { connectHost(key); return; }
    if (act === 'host-edit') { const h = S.hosts.find(x => x.id === key); if (h) openHostDialog(h); return; }

    // 描述类：轻量输入框
    if (act === 'tag-desc' || act === 'set-desc' || act === 'smart-desc') {
      const r = await nameDescDialog(act === 'tag-desc' ? '编辑标签描述' : act === 'set-desc' ? '编辑收藏集描述' : '编辑智能视图描述',
        n.label, treeNodeNote(n), true);
      if (!r) return;
      if (act === 'tag-desc') {
        S.settings.tag_defs = S.settings.tag_defs || {};
        S.settings.tag_defs[key] = { note: r.note };
      } else if (act === 'set-desc') {
        const st = findSetNode(key); if (!st) return; st.note = r.note;
      } else {
        const sm = (S.settings.smarts || []).find((s) => s.id === key);
        if (!sm) return; sm.note = r.note;
      }
      await persistSettings();
      return;
    }

    // 重命名：标签需迁移实例（两遍），收藏集改 name
    if (act === 'tag-rename' || act === 'set-rename') {
      const r = await nameDescDialog(act === 'tag-rename' ? '重命名标签' : '重命名收藏集', n.label, '', false);
      if (!r || !r.name || r.name === n.label) return;
      if (act === 'tag-rename') {
        migrateTag(n.key, r.name);
      } else {
        const st = findSetNode(key); if (!st) return; st.name = r.name;
      }
      await persistSettings();
      return;
    }

    // 新建标签 / 收藏集
    if (act === 'tag-new' || act === 'tag-new-child') {
      const r = await nameDescDialog('新建标签', '', '', true);
      if (!r || !r.name) return;
      const name = (act === 'tag-new-child' && n.key ? n.key + '/' : '') + r.name;
      S.settings.tag_defs = S.settings.tag_defs || {};
      S.settings.tag_defs[name] = { note: r.note || '' };
      await persistSettings();
      return;
    }
    if (act === 'set-new' || act === 'set-new-child') {
      const r = await nameDescDialog('新建收藏集', '', '', true);
      if (!r || !r.name) return;
      if (!api()) return;
      const id = 'set-' + Date.now().toString(36) + '-' + Math.floor(Math.random() * 1e4).toString(36);
      S.settings.sets = S.settings.sets || [];
      S.settings.sets.push({ id, name: r.name, note: r.note || '', parent: act === 'set-new-child' ? key : '', members: [] });
      await persistSettings();
      return;
    }

    // 删除
    if (act === 'tag-delete') {
      const r = await confirmDialog('删除标签「' + n.label + '」？', '会从所有主机与命令上移除该标签（含子层级）。');
      if (r) { removeTag(n.key); await persistSettings(); }
      return;
    }
    if (act === 'set-delete') {
      const r = await confirmDialog('删除收藏集「' + n.label + '」？', '子收藏集一并删除，成员不会丢失。');
      if (r) {
        const ids = new Set([key]);
        let changed = true;
        while (changed) {
          changed = false;
          (S.settings.sets || []).forEach((s) => {
            if (ids.has(s.parent) && !ids.has(s.id)) { ids.add(s.id); changed = true; }
          });
        }
        S.settings.sets = (S.settings.sets || []).filter((s) => !ids.has(s.id));
        S.navScope = { kind: 'all', key: '' };
        await persistSettings();
      }
      return;
    }
    if (act === 'smart-delete') {
      const r = await confirmDialog('删除智能视图「' + n.label + '」？', '');
      if (r) {
        S.settings.smarts = (S.settings.smarts || []).filter((s) => s.id !== key);
        await persistSettings();
      }
      return;
    }
  }

  function treeNodeNote(n) {
    if (n.kind === 'tag') return (S.settings.tag_defs || {})[n.key] ? ((S.settings.tag_defs[n.key] || {}).note || '') : '';
    if (n.kind === 'set') { const st = findSetNode(n.key); return st ? (st.note || '') : ''; }
    if (n.kind === 'smart') { const sm = (S.settings.smarts || []).find((s) => s.id === n.key); return sm ? (sm.note || '') : ''; }
    return '';
  }

  function migrateTag(oldName, newName) {
    const hit = (t) => t === oldName || t.indexOf(oldName + '/') === 0;
    const conv = (t) => newName + t.slice(oldName.length);
    const apply = (item) => {
      if (!item.tags) return;
      const out = [];
      item.tags.forEach((t) => { if (hit(t)) out.push(conv(t)); else out.push(t); });
      item.tags = Array.from(new Set(out));
    };
    S.hosts.forEach(apply); S.commands.forEach(apply);
    const defs = S.settings.tag_defs || {};
    Object.keys(defs).forEach((k) => { if (hit(k)) { defs[conv(k)] = defs[k]; delete defs[k]; } });
    S.settings.tag_defs = defs;
    if (S.navScope && S.navScope.kind === 'tag' && hit(S.navScope.key)) {
      S.navScope = { kind: 'tag', key: conv(S.navScope.key) };
    }
  }
  function removeTag(name) {
    const hit = (t) => t === name || t.indexOf(name + '/') === 0;
    const apply = (item) => { if (item.tags) item.tags = item.tags.filter((t) => !hit(t)); };
    S.hosts.forEach(apply); S.commands.forEach(apply);
    const defs = S.settings.tag_defs || {};
    Object.keys(defs).forEach((k) => { if (hit(k)) delete defs[k]; });
    S.settings.tag_defs = defs;
    if (S.navScope && S.navScope.kind === 'tag' && hit(S.navScope.key)) S.navScope = { kind: 'all', key: '' };
  }

  async function persistSettings() {
    if (!api()) return;
    await api().persistState(JSON.stringify(S.settings), JSON.stringify(S.ui));
    await refreshAll();
    await pushScope();
    toast('已保存');
  }

  function nameDescDialog(title, initialName, initialNote, showName) {
    return new Promise((resolve) => {
      const body = (showName ? '<label class="field"><span>名称（支持 / 多级）</span><input id="ndName" value="' + esc(initialName || '') + '"></label>' : '') +
        '<label class="field"><span>描述</span><input id="ndNote" value="' + esc(initialNote || '') + '" placeholder="可选，hover 时显示"></label>';
      openModal(title, body, [
        { label: '取消', act: () => { closeModal(); resolve(null); } },
        { label: '保存', primary: true, act: () => {
          const name = showName && $('ndName') ? $('ndName').value.trim() : (initialName || '');
          const note = $('ndNote') ? $('ndNote').value.trim() : '';
          closeModal();
          resolve({ name, note });
        } },
      ]);
    });
  }
  function confirmDialog(title, msg) {
    return new Promise((resolve) => {
      openModal(title, '<div class="muted wrap">' + esc(msg) + '</div>', [
        { label: '取消', act: () => { closeModal(); resolve(false); } },
        { label: '确认', primary: true, act: () => { closeModal(); resolve(true); } },
      ]);
    });
  }

  function showCommandDetailById(cid) {
    const c = S.commands.find(x => x.id === cid);
    if (!c) return;
    $('detailEmpty').hidden = true; $('statsPage').hidden = true; $('detailPage').hidden = false;
    $('detailHead').textContent = '命令 · ' + c.alias;
    $('detailCard').innerHTML =
      '<div class="detail-header"><span class="alias">' + esc(c.alias) + '</span>' +
      '<span class="grow"></span>' +
      '<button class="btn primary" id="dSendBtn">▶ 发送</button>' +
      '<button class="btn" id="dEditCmdBtn">编辑</button></div>' +
      '<div class="muted">标签：' + esc((c.tags || []).join(' / ') || '无') + ' · ' +
      (c.readonly ? '只读' : '可编辑') + ' · 收藏：' + (c.starred ? '★' : '☆') + '</div>' +
      (c.note ? '<div class="note">' + esc(c.note) + '</div>' : '') +
      '<pre class="code-preview">' + esc(c.body) + '</pre>';
    $('dSendBtn').onclick = () => { if (api()) api().sendCommand(c.id); };
    $('dEditCmdBtn').onclick = () => openCommandDialog(c);
  }

  // ---------------- 主机列表（后端口径 + 卡片流） ----------------
  function hostState(hid) {
    const s = S.sessions.find((x) => x.hostId === hid);
    return s ? s.state : 'disconnected';
  }
  function hostTooltip(h) {
    const lines = [];
    lines.push(h.user + '@' + h.host + ':' + (h.port || 22));
    if (h.env) lines.push('环境：' + h.env);
    if ((h.tags || []).length) lines.push('标签：' + h.tags.join('、'));
    if (h.note) lines.push('描述：' + h.note);
    return esc(h.name) + '\n' + lines.map(esc).join('\n');
  }
  function renderHostList() {
    const host = $('hostList');
    host.innerHTML = '';
    const list = S.visibleHosts;
    if (!list.length) {
      host.innerHTML = '<div class="host-empty"><div class="t">' +
        (S.hosts.length ? '当前范围暂无主机' : '还没有主机') +
        '</div><div>' + (S.hosts.length ? '换一个范围或清除筛选' : '点顶栏「＋」新建第一台主机') + '</div></div>';
      $('hostCount').textContent = '0/' + S.hosts.length + ' 台';
      return;
    }
    list.forEach((h) => {
      const card = document.createElement('div');
      card.className = 'host-card' + (h.id === S.activeHostId ? ' selected' : '');
      card.dataset.id = h.id;
      card.title = hostTooltip(h);
      const state = hostState(h.id);
      card.innerHTML =
        '<div class="hc-top"><span class="state-dot ' + esc(state) + '"></span>' +
        '<span class="hc-name">' + esc(h.name) + '</span></div>' +
        '<div class="hc-target">' + esc(h.user) + '@' + esc(h.host) + ':' + esc(h.port || 22) + '</div>' +
        '<div class="hc-meta">' + (h.tags || []).map((t) => badgeIcon('tag') + '<span class="muted">' + esc(t) + '</span>').join('') +
        (h.env ? '<span class="muted">' + esc(h.env) + '</span>' : '') + '</div>' +
        '<button type="button" class="c-more" title="更多操作（连接 / 编辑 / 详情）">' + ico('more', 'sm') + '</button>';
      card.onclick = () => showHostDetail(h);
      card.ondblclick = () => connectHost(h.id);
      card.addEventListener('contextmenu', (e) => {
        e.preventDefault(); e.stopPropagation();
        S.activeHostId = h.id;
        syncHostSelection();
        openHostMenu(h, e.clientX, e.clientY);
      });
      const moreBtn = card.querySelector('.c-more');
      if (moreBtn) moreBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        S.activeHostId = h.id;
        syncHostSelection();
        const r = e.currentTarget.getBoundingClientRect();
        openHostMenu(h, r.left - 140, r.bottom + 2);
      });
      host.appendChild(card);
    });
    $('hostCount').textContent = list.length + '/' + S.hosts.length + ' 台';
  }

  function syncHostSelection() {
    $$('#hostList .host-card').forEach((c) => {
      c.classList.toggle('selected', c.dataset.id === S.activeHostId);
    });
  }

  function openHostMenu(h, x, y) {
    const items = [
      { act: 'connect', label: '连接', ico: 'terminal' },
      { act: 'detail', label: '查看详情' },
      { act: 'edit', label: '编辑主机', ico: 'edit' },
      { act: 'sep', sep: true },
      { act: 'delete', label: '删除主机', ico: 'trash' },
    ];
    const cm = $('contextMenu');
    cm.dataset.owner = 'host';
    cm.dataset.hostId = h.id;
    cm.innerHTML = menuHtml(items);
    cm.hidden = false;
    placeMenu(cm, x, y);
  }

  function hostMenuAction(act, h) {
    if (!h) return;
    if (act === 'connect') connectHost(h.id);
    else if (act === 'detail') showHostDetail(h);
    else if (act === 'edit') openHostDialog(h);
    else if (act === 'delete') confirmDialog('删除主机「' + h.name + '」？', '此操作不可撤销，已建立的连接不会中断。').then(async (ok) => {
      if (!ok || !api()) return;
      await api().deleteHost(h.id);
      if (S.activeHostId === h.id) S.activeHostId = null;
      await refreshAll(); await pushScope(); toast('已删除');
    });
  }

  // ---------------- 会话卡 / tab ----------------
  function renderSessionCards() {
    const host = $('sessionCards');
    host.innerHTML = '';
    if (!S.sessions.length) {
      host.innerHTML = '<div class="muted">暂无活动会话</div>';
    } else {
      S.sessions.forEach((s) => {
        const card = document.createElement('div');
        card.className = 'session-card' + (s.sid === S.activeSid ? ' active' : '');
        const dot = '<span class="state-dot ' + esc(s.state) + '"></span>';
        card.innerHTML = dot + '<span class="sc-name" title="' + esc(s.target) + '">' + esc(s.name) + '</span>' +
          '<span class="mini-btn" data-act="reconnect" title="重连">⟳</span>' +
          '<span class="sc-x" data-act="close" title="关闭">×</span>';
        card.onclick = (e) => {
          const act = e.target.dataset && e.target.dataset.act;
          if (act === 'close') { closeSession(s.sid); return; }
          if (act === 'reconnect') { reconnectSession(s.sid); return; }
          activateSession(s.sid);
        };
        host.appendChild(card);
      });
    }
    renderSessionBar();
  }

  function renderSessionBar() {
    const bar = $('sessionBar');
    bar.innerHTML = '';
    if (!S.sessions.length) { bar.hidden = true; return; }
    bar.hidden = false;
    S.sessions.forEach((s) => {
      const tab = document.createElement('div');
      tab.className = 'session-tab' + (s.sid === S.activeSid ? ' active' : '');
      tab.innerHTML = '<span class="state-dot ' + esc(s.state) + '"></span>' +
        '<span>' + esc(s.name) + '</span><span class="st-x" title="关闭">×</span>';
      tab.onclick = (e) => {
        if (e.target.classList.contains('st-x')) { closeSession(s.sid); return; }
        activateSession(s.sid);
      };
      bar.appendChild(tab);
    });
  }

  // ---------------- 会话操作 / xterm 终端 ----------------
  async function connectHost(hostId) {
    if (!api()) return;
    try {
      const raw = await api().openHost(hostId);
      const r = typeof raw === 'string' ? JSON.parse(raw) : raw;
      if (!r.ok) { toast(r.error || '连接失败', 'error'); return; }
    } catch (e) { toast('连接失败：' + e, 'error'); }
  }

  function openSessionDialog() {
    // 主机选择列表（含已连接标记）：横向单选行，默认选中首个可用主机
    const isConnected = (h) => S.sessions.some(s => s.hostId === h.id &&
      (s.state === 'connected' || s.state === 'connecting'));
    let pickedFirst = false;
    const opts = S.hosts.map((h) => {
      const connected = isConnected(h);
      const checked = !pickedFirst && !connected;
      if (checked) pickedFirst = true;
      return '<label class="sess-pick' + (connected ? ' disabled' : '') + '">' +
        '<input type="radio" name="sessHost" value="' + esc(h.id) + '"' +
        (connected ? ' disabled' : '') + (checked ? ' checked' : '') + '>' +
        '<span class="sess-pick-text">' + esc(h.name) + ' · ' + esc(h.user) + '@' +
        esc(h.host) + ':' + esc(h.port || 22) + (connected ? '（已连接）' : '') +
        '</span></label>';
    }).join('');
    openModal('新建会话', opts || '<div class="muted">暂无主机，请先新建主机。</div>', [
      { label: '连接', primary: true, act: () => {
        const picked = document.querySelector('input[name=sessHost]:checked');
        if (!picked) { toast('请选择一台可连接的主机', 'warn'); return; }
        closeModal();
        connectHost(picked.value);
      } },
      { label: '取消', act: closeModal },
    ]);
    if (!pickedFirst) {
      const btn = $('#modalActions').querySelector('.btn.primary');
      if (btn) btn.disabled = true;
    }
  }

  function activateSession(sid) {
    S.activeSid = sid;
    renderSessionCards();
    updateActiveHeader();
    if (api()) api().activateSession(sid);
    const term = S.terms[sid];
    if (term) setTimeout(() => { try { term.focus(); term.fit(); } catch (e) {} }, 0);
  }

  async function closeSession(sid) {
    destroyTerm(sid);
    if (api()) await api().closeSession(sid);
  }

  async function reconnectSession(sid) {
    if (api()) await api().reconnectSession(sid, false);
  }

  function updateActiveHeader() {
    const s = S.sessions.find(x => x.sid === S.activeSid);
    if (!s) {
      $('headerName').textContent = '未连接';
      $('headerMeta').textContent = '点击「＋ 新连接」开始';
      $('headerDot').className = 'state-dot disconnected';
      $('targetChip').textContent = '→ 未连接';
      $('pinBtn').disabled = true;
      $('termEmpty').hidden = false;
      return;
    }
    $('termEmpty').hidden = true;
    $('headerName').textContent = s.name;
    $('headerMeta').textContent = s.target + ' · ' + (s.env || '') + ' · invoke_shell';
    $('headerDot').className = 'state-dot ' + s.state;
    $('targetChip').textContent = '→ ' + s.name;
    $('pinBtn').disabled = false;
    $('pinBtn').textContent = s.pinned ? '已钉住' : '钉住';
  }

  function ensureTerm(sid) {
    if (S.terms[sid]) return S.terms[sid];
    const holder = document.createElement('div');
    holder.className = 'term-view';
    holder.dataset.sid = sid;
    $('termStack').appendChild(holder);
    const term = new window.Terminal({
      fontFamily: 'Consolas, "Microsoft YaHei Mono", monospace',
      fontSize: 13, lineHeight: 1.2, cursorBlink: true,
      scrollback: 4000, allowTransparency: true,
      theme: termTheme(),
    });
    term.open(holder);
    let fitAddon = null;
    if (window.FitAddon && window.FitAddon.FitAddon) {
      fitAddon = new window.FitAddon.FitAddon();
      term.loadAddon(fitAddon);
      try { fitAddon.fit(); } catch (e) {}
    }
    term.fit = () => { try { if (fitAddon) fitAddon.fit(); } catch (e) {} };
    // 终端本地输入直接发给远端（键位映射）
    term.onData((data) => { if (api()) api().sendControl(data, '输入'); });
    S.terms[sid] = term;
    return term;
  }

  function destroyTerm(sid) {
    const term = S.terms[sid];
    if (term) { try { term.dispose(); } catch (e) {} delete S.terms[sid]; }
    const holder = $('termStack').querySelector('[data-sid="' + sid + '"]');
    if (holder) holder.remove();
  }

  function termTheme() {
    const light = document.documentElement.getAttribute('data-theme') === 'light';
    // 苹果皮肤下终端与 FileMap / CommandMap 同源 Apple 系统色，经典皮肤保持原配色。
    if (isAppleSkin()) {
      return light ? {
        background: '#ffffff', foreground: '#1d1d1f', cursor: '#007aff',
        black: '#4a4f57', red: '#d70015', green: '#248a3d', yellow: '#a85c00',
        blue: '#007aff', magenta: '#8944ab', cyan: '#2b8a9e', white: '#6e6e73',
        brightBlack: '#6e6e73', brightRed: '#ff3b30', brightGreen: '#248a3d',
        brightYellow: '#a85c00', brightBlue: '#007aff', brightMagenta: '#8944ab',
        brightCyan: '#2b8a9e', brightWhite: '#1d1d1f',
      } : {
        background: '#1c1c1e', foreground: '#f5f5f7', cursor: '#0a84ff',
        black: '#6e6e73', red: '#ff6961', green: '#30d158', yellow: '#ffb340',
        blue: '#0a84ff', magenta: '#bf5af2', cyan: '#40c8e0', white: '#b8b8bd',
        brightBlack: '#98989d', brightRed: '#ff6961', brightGreen: '#30d158',
        brightYellow: '#ffd60a', brightBlue: '#409cff', brightMagenta: '#bf5af2',
        brightCyan: '#40c8e0', brightWhite: '#ffffff',
      };
    }
    return light ? {
      background: '#ffffff', foreground: '#182234', cursor: '#182234',
      black: '#1e222c', red: '#b91c1c', green: '#15803d', yellow: '#a16207',
      blue: '#1d4ed8', magenta: '#7c3aed', cyan: '#0e7490', white: '#c9d1e0',
    } : {
      background: '#0c0f13', foreground: '#eef2f7', cursor: '#eef2f7',
      black: '#1e222c', red: '#ff6b6b', green: '#3ddc97', yellow: '#f5c04e',
      blue: '#7fb0ff', magenta: '#c084fc', cyan: '#22d3ee', white: '#dfe4ee',
    };
  }
  function refreshTermThemes() {
    Object.values(S.terms).forEach((t) => {
      try { t.setOption('theme', termTheme()); } catch (e) {}
    });
  }

  function writeTerm(sid, b64) {
    let term = S.terms[sid];
    if (!term) term = ensureTerm(sid);
    try {
      const bin = atob(b64);
      const bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
      term.write(bytes);
    } catch (e) { console.error('write term failed', e); }
  }

  function appendSystem(sid, text) {
    let term = S.terms[sid] || ensureTerm(sid);
    term.write('\r\n\x1b[33m' + text + '\x1b[0m\r\n');
  }

  async function doSend() {
    const input = $('cmdInput');
    const text = input.value;
    if (!text.trim()) return;
    if (!api()) return;
    try {
      const raw = await api().sendInput(text);
      const r = typeof raw === 'string' ? JSON.parse(raw) : raw;
      if (r.ok) { input.value = ''; input.style.height = 'auto'; }
      else if (!r.risk) toast(r.error || '发送失败', 'warn');
    } catch (e) { toast('发送失败：' + e, 'error'); }
  }

  function sendControl(raw, label) {
    if (!api()) return;
    api().sendControl(raw, label);
  }

  function showRiskGate(gate) {
    if (!gate) return;
    $('safetyBar').hidden = false;
    $('safetyText').textContent = '高危命令（' + gate.shown + '）· 目标 ' + gate.target +
      '（' + gate.env + '）· 来源 ' + gate.source;
    $('safetyConfirmWrap').hidden = !gate.requireProdConfirm;
    $('safetyConfirm').checked = false;
    $('riskHint').textContent = '⚠ 高危命令（' + gate.shown + '）待确认';
  }
  function hideRiskGate(msg) {
    $('safetyBar').hidden = true;
    $('riskHint').textContent = '';
    if (msg) toast(msg);
  }

  // ---------------- 快捷命令抽屉 / 面板 / 批量 ----------------
  function renderPills() {
    const strip = $('pillStrip');
    const grid = $('pillGrid');
    strip.innerHTML = '';
    grid.innerHTML = '';
    const list = S.visibleCommands.filter((c) => c.starred).slice(0, 20);
    const all = S.visibleCommands.slice(0, 60);
    if (!all.length) {
      strip.innerHTML = '<span class="muted">当前范围暂无命令</span>';
      grid.innerHTML = '<span class="muted">当前范围暂无命令</span>';
      return;
    }
    (list.length ? list : all.slice(0, 8)).forEach((c) => strip.appendChild(makePill(c)));
    all.forEach((c) => grid.appendChild(makePill(c)));
  }

  function makePill(c) {
    const b = document.createElement('button');
    const risky = /\brm\s+-rf\b|\bmkfs\b|shred|dd\s+if=/.test(c.body || '');
    b.className = 'pill' + (risky ? ' risk' : '');
    b.textContent = c.alias;
    b.title = c.body;
    b.onclick = () => { if (api()) api().sendCommand(c.id); };
    return b;
  }

  function openCommandPalette() {
    const body =
      '<label class="field"><span>搜索别名 / 命令体 / 标签</span>' +
      '<input id="palSearch" type="text" autocomplete="off" placeholder="输入关键词"></label>' +
      '<div id="palList" class="pal-list"></div>';
    openModal('命令面板 · Ctrl+K', body, [
      { label: '执行选中', primary: true, act: () => {
        const picked = document.querySelector('input[name=palCmd]:checked');
        closeModal();
        if (picked && api()) api().sendCommand(picked.value);
      } },
      { label: '取消', act: closeModal },
    ]);
    const render = () => {
      const kw = ($('palSearch').value || '').trim().toLowerCase();
      const matched = S.commands.filter((c) => !kw ||
        [c.alias, c.body, c.note, (c.tags || []).join(' ')].join(' ').toLowerCase().includes(kw));
      const list = $('palList');
      if (!list) return;
      list.innerHTML = matched.slice(0, 30).map((c, i) =>
        '<label class="field"><span>' + (i + 1) + '. ' + esc(c.alias) +
        ' — <span class="muted">' + esc((c.body || '').slice(0, 56)) + '</span></span>' +
        '<input type="radio" name="palCmd" value="' + esc(c.id) + '"' +
        (i === 0 ? ' checked' : '') + '></label>').join('') ||
        '<div class="muted">无匹配命令</div>';
    };
    $('palSearch').addEventListener('input', render);
    $('palSearch').addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        const picked = document.querySelector('input[name=palCmd]:checked');
        closeModal();
        if (picked && api()) api().sendCommand(picked.value);
      }
    });
    render();
    setTimeout(() => $('palSearch') && $('palSearch').focus(), 0);
  }

  // ---------------- 主题 / 字体 / 帮助 / 导出 / 布局 ----------------
  function setTheme(name) {
    const t = name === 'light' ? 'light' : 'dark';
    applyTheme(t);
    persistUi();
    toast('已切换到' + (t === 'light' ? '浅色' : '深色') + '主题');
  }
  function toggleTheme() {
    const next = document.documentElement.getAttribute('data-theme') === 'light' ? 'dark' : 'light';
    setTheme(next);
  }

  function setFontScale(delta) {
    const cur = parseInt(S.ui.fontScale || 0, 10) || 0;
    const next = Math.max(-3, Math.min(6, cur + delta));
    S.ui.fontScale = next;
    applyFontScale(next);
    Object.values(S.terms).forEach((t) => {
      try { t.setOption('fontSize', 13 + next); t.fit(); } catch (e) {}
    });
    persistUi();
    toast('界面字体档位：' + (next >= 0 ? '+' : '') + next);
  }

  function persistUi() {
    // 布局比例按可见栏归一；隐藏栏沿用上次比例，重新显示时不会塌成 0 宽
    const cols = layoutCols();
    const prev = Array.isArray(S.ui.splitterRatio) && S.ui.splitterRatio.length === 4
      ? S.ui.splitterRatio : DEFAULT_RATIO;
    const widths = cols.map((c, i) => (c && !c.hidden ? c.offsetWidth : (prev[i] || DEFAULT_RATIO[i])));
    const total = cols.reduce((a, c, i) => a + (c && !c.hidden ? widths[i] : 0), 0) || 1;
    S.ui.splitterRatio = cols.map((c, i) => (c && !c.hidden
      ? Math.round(widths[i] / total * 10000) / 10000
      : (prev[i] || DEFAULT_RATIO[i])));
    if (!api()) return;
    // 窗口几何（w/h/x/y/maximized）由原生窗口在关闭时落盘，前端不覆盖；
    // 后端 setUiState 也会保护这些字段，这里不再写 maximized=false。
    api().setUiState(JSON.stringify(S.ui));
  }

  function showHelp() {
    const body = '<div class="help-grid"><p><b>SSHMap</b> — 本地 SSH 控制台（WebView2 版）</p>' +
      '<p>按标签管理主机与快捷命令，一键连接并实时查看输出。</p>' +
      '<p class="muted">快捷键：Ctrl+K 命令面板 · Ctrl+N 新会话 · Ctrl+F 搜索 · ' +
      'Ctrl+Shift+D 抽屉 · Ctrl+Shift+L 主题 · Ctrl+= / Ctrl+- 字体 · F1 帮助</p>' +
      '<p class="muted">终端为 xterm.js 完整仿真，vim/top/htop 等全屏程序可用；' +
      '也可点「外部终端」用系统 ssh 打开。</p>' +
      '<p class="muted">高危命令先弹闸门确认，生产环境需额外勾选；' +
      '执行回执可显示退出码与耗时。</p></div>';
    openModal('帮助 / 关于 SSHMap', body, [
      { label: '导出 MD', act: () => downloadDoc('md') },
      { label: '导出 HTML', act: () => downloadDoc('html') },
      { label: '关闭', act: closeModal },
    ]);
  }

  async function downloadDoc(fmt) {
    if (!api()) return;
    const raw = await api().exportDocument(fmt);
    const r = typeof raw === 'string' ? JSON.parse(raw) : raw;
    if (!r.ok) { toast(r.error || '导出失败', 'error'); return; }
    const blob = new Blob([r.text], { type: fmt === 'html' ? 'text/html;charset=utf-8' : 'text/markdown;charset=utf-8' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'SSHMap-连接手册.' + (fmt === 'html' ? 'html' : 'md');
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    closeModal();
    toast('已导出连接手册');
  }

  function findInTerminal() {
    const term = S.terms[S.activeSid];
    if (!term) { toast('没有活动会话', 'warn'); return; }
    // xterm 5.x 内建搜索需 addon；这里用浏览器查找提示替代
    toast('终端查找：请使用 Ctrl+F 搜索命令库；终端内容可用「导出」后本地搜索', 'warn');
  }

  function exportTerminal() {
    const term = S.terms[S.activeSid];
    if (!term) { toast('没有活动会话可导出', 'warn'); return; }
    openModal('导出终端输出',
      '<p class="muted">终端内容可能含密码、令牌等敏感信息。确认导出到本地文件？</p>' +
      '<label class="field"><span>文件名</span><input id="exportName" value="' +
      esc('sshmap_' + (S.activeSid || 'session') + '.txt') + '"></label>', [
      { label: '取消', act: closeModal },
      { label: '导出', primary: true, act: () => {
        const name = $('exportName') ? $('exportName').value : '';
        if (!name) return;
        // 从 xterm buffer 取纯文本
        let text = '';
        const buf = term.buffer.active;
        for (let i = 0; i < buf.length; i++) {
          const line = buf.getLine(i);
          if (line) text += line.translateToString(true) + '\n';
        }
        const blob = new Blob([text], { type: 'text/plain;charset=utf-8' });
        const a = document.createElement('a');
        a.href = URL.createObjectURL(blob);
        a.download = name;
        a.click();
        setTimeout(() => URL.revokeObjectURL(a.href), 1000);
        closeModal();
        toast('已导出终端输出');
      } },
    ]);
  }

  // ---------------- 配置管理对话框 ----------------
  function openHostDialog(host) {
    const h = host || {};
    const envOpts = ['生产', '测试', '跳板', '未标注'].map((e) =>
      '<option value="' + e + '"' + ((h.env || '未标注') === e ? ' selected' : '') + '>' + e + '</option>').join('');
    const body =
      '<label class="field"><span>名称</span><input id="hName" value="' + esc(h.name || '') + '"></label>' +
      '<div class="form-row"><label class="field"><span>用户</span><input id="hUser" value="' + esc(h.user || 'root') + '"></label>' +
      '<label class="field"><span>地址</span><input id="hHost" value="' + esc(h.host || '') + '"></label></div>' +
      '<div class="form-row"><label class="field"><span>端口</span><input id="hPort" type="number" value="' + esc(h.port || 22) + '"></label>' +
      '<label class="field"><span>环境</span><select id="hEnv">' + envOpts + '</select></label></div>' +
      '<label class="field"><span>私钥文件（可选）</span><input id="hIdentity" value="' + esc(h.identityFile || '') + '"></label>' +
      '<label class="field"><span>标签（逗号分隔，/ 表层级）</span><input id="hTags" value="' + esc((h.tags || []).join(', ')) + '"></label>' +
      '<label class="field"><span>备注</span><textarea id="hNote" rows="2">' + esc(h.note || '') + '</textarea></label>';
    const buttons = [];
    if (host) buttons.push({ label: '删除', act: async () => {
      closeModal();
      if (!api()) return;
      await api().deleteHost(h.id);
      await refreshAll();
      toast('主机已删除');
    } });
    buttons.push({ label: '取消', act: closeModal });
    buttons.push({ label: '保存', primary: true, act: async () => {
      if (!api()) return;
      const data = {
        id: h.id || '', name: $('hName').value.trim(), user: $('hUser').value.trim(),
        host: $('hHost').value.trim(), port: parseInt($('hPort').value, 10) || 22,
        env: $('hEnv').value, identityFile: $('hIdentity').value.trim(),
        tags: $('hTags').value.split(',').map((x) => x.trim()).filter(Boolean),
        note: $('hNote').value,
      };
      if (!data.name || !data.host) { toast('名称与地址必填', 'warn'); return; }
      closeModal();
      await api().upsertHost(JSON.stringify(data));
      await refreshAll();
      toast('主机已保存');
    } });
    openModal(host ? '编辑主机' : '新建主机', body, buttons);
  }

  function openCommandDialog(cmd) {
    const c = cmd || {};
    const envOpts = ['生产', '测试', '跳板', '未标注'].map((e) =>
      '<option value="' + e + '"' + ((c.envs || []).includes(e) ? ' selected' : '') + '>' + e + '</option>').join('');
    const body =
      '<label class="field"><span>别名</span><input id="cAlias" value="' + esc(c.alias || '') + '"></label>' +
      '<label class="field"><span>命令体（支持 ${HOST}/${USER}/${ENV}/${TODAY} 模板）</span>' +
      '<textarea id="cBody" rows="3">' + esc(c.body || '') + '</textarea></label>' +
      '<label class="field"><span>标签（逗号分隔）</span><input id="cTags" value="' + esc((c.tags || []).join(', ')) + '"></label>' +
      '<label class="field"><span>适用环境（Ctrl 多选，空=全部）</span><select id="cEnvs" multiple size="4">' + envOpts + '</select></label>' +
      '<label class="field"><span>备注</span><textarea id="cNote" rows="2">' + esc(c.note || '') + '</textarea></label>' +
      '<label class="check-row"><input type="checkbox" id="cStarred"' + (c.starred ? ' checked' : '') + '><span>收藏（显示在快捷抽屉）</span></label>' +
      '<label class="check-row"><input type="checkbox" id="cReadonly"' + (c.readonly ? ' checked' : '') + '><span>只读（允许批量执行）</span></label>';
    const buttons = [];
    if (cmd) buttons.push({ label: '删除', act: async () => {
      closeModal(); if (!api()) return;
      await api().deleteCommand(c.id); await refreshAll(); toast('命令已删除');
    } });
    buttons.push({ label: '取消', act: closeModal });
    buttons.push({ label: '保存', primary: true, act: async () => {
      if (!api()) return;
      const envs = Array.from($('cEnvs').selectedOptions).map((o) => o.value);
      const data = {
        id: c.id || '', alias: $('cAlias').value.trim(), body: $('cBody').value,
        tags: $('cTags').value.split(',').map((x) => x.trim()).filter(Boolean),
        envs, note: $('cNote').value,
        starred: $('cStarred').checked, readonly: $('cReadonly').checked,
      };
      if (!data.alias) { toast('别名必填', 'warn'); return; }
      closeModal();
      await api().upsertCommand(JSON.stringify(data)); await refreshAll(); toast('命令已保存');
    } });
    openModal(cmd ? '编辑命令' : '新建命令', body, buttons);
  }

  function openTagManager() {
    const settings = S.settings || {};
    const defs = settings.tag_defs || {};
    const names = Array.from(new Set(Object.keys(defs)
      .concat((S.hosts || []).flatMap((h) => h.tags || []))
      .concat((S.commands || []).flatMap((c) => c.tags || [])))).sort();
    const body = '<div class="muted">标签用 / 表示层级（如 运维/日志）。描述在 hover 提示中显示。</div>' +
      names.map((n) => '<label class="field"><span>' + esc(n) + '</span>' +
        '<input data-tag="' + esc(n) + '" value="' + esc((defs[n] && defs[n].note) || '') + '" placeholder="描述"></label>').join('') +
      '<label class="field"><span>新建标签</span><input id="newTagName" placeholder="标签名"></label>';
    openModal('标签管理', body, [
      { label: '取消', act: closeModal },
      { label: '保存', primary: true, act: async () => {
        if (!api()) return;
        const newDefs = {};
        document.querySelectorAll('input[data-tag]').forEach((el) => {
          newDefs[el.dataset.tag] = { note: el.value };
        });
        const nt = $('newTagName') ? $('newTagName').value.trim() : '';
        if (nt) newDefs[nt] = { note: '' };
        S.settings.tag_defs = newDefs;
        closeModal();
        await api().persistState(JSON.stringify(S.settings), JSON.stringify(S.ui));
        await refreshAll(); toast('标签已保存');
      } },
    ]);
  }

  function openManageDialog() {
    // 管理入口：主机 / 命令 / 标签 三个快捷动作
    const body = '<div class="menu-list" style="display:flex;flex-direction:column;gap:8px">' +
      '<button class="btn" id="mgHost">主机管理（新增 / 编辑 / 删除）</button>' +
      '<button class="btn" id="mgCmd">命令管理（新增 / 编辑 / 删除）</button>' +
      '<button class="btn" id="mgTag">标签管理（描述 / 新建）</button></div>';
    openModal('管理', body, [{ label: '关闭', act: closeModal }]);
    $('mgHost').onclick = () => openHostListDialog();
    $('mgCmd').onclick = () => openCommandListDialog();
    $('mgTag').onclick = () => { closeModal(); openTagManager(); };
  }

  function openHostListDialog() {
    const body = (S.hosts || []).map((h) =>
      '<div class="pick-row"><span>' + esc(h.name) + ' · ' + esc(h.user) + '@' + esc(h.host) +
      '</span><button class="btn" data-edit-host="' + esc(h.id) + '">编辑</button></div>').join('') +
      '<div class="modal-actions"><button class="btn primary" id="mgNewHost">＋ 新建主机</button></div>';
    openModal('主机管理', body || '<div class="muted">暂无主机</div>', [{ label: '关闭', act: closeModal }]);
    document.querySelectorAll('[data-edit-host]').forEach((b) => b.onclick = () => {
      closeModal(); openHostDialog(S.hosts.find((h) => h.id === b.dataset.editHost));
    });
    $('mgNewHost').onclick = () => { closeModal(); openHostDialog(null); };
  }

  function openCommandListDialog() {
    const body = (S.commands || []).map((c) =>
      '<div class="pick-row"><span>' + esc(c.alias) + ' — <span class="muted">' + esc((c.body || '').slice(0, 50)) +
      '</span></span><button class="btn" data-edit-cmd="' + esc(c.id) + '">编辑</button></div>').join('') +
      '<div class="modal-actions"><button class="btn primary" id="mgNewCmd">＋ 新建命令</button></div>';
    openModal('命令管理', body || '<div class="muted">暂无命令</div>', [{ label: '关闭', act: closeModal }]);
    document.querySelectorAll('[data-edit-cmd]').forEach((b) => b.onclick = () => {
      closeModal(); openCommandDialog(S.commands.find((c) => c.id === b.dataset.editCmd));
    });
    $('mgNewCmd').onclick = () => { closeModal(); openCommandDialog(null); };
  }

  async function refreshAll() {
    if (!api()) return;
    const raw = await api().bootstrap();
    const data = typeof raw === 'string' ? JSON.parse(raw) : raw;
    S.hosts = data.hosts || [];
    S.commands = data.commands || [];
    S.settings = data.settings || {};
    await refreshNav();
  }

  async function openBatchDialog() {
    if (!api()) return;
    try {
      const raw = await api().batchTargets();
      const targets = typeof raw === 'string' ? JSON.parse(raw) : raw;
      if (!targets.length) { toast('没有已连接的会话', 'warn'); return; }
      const cmds = S.visibleCommands;
      const body =
        '<label class="field"><span>只读命令</span><select id="batchCmd">' +
        cmds.map((c) => '<option value="' + esc(c.id) + '">' + esc(c.alias) + '</option>').join('') +
        '</select></label>' +
        '<div class="muted">目标会话（已连接）：</div>' +
        targets.map((t) => '<label class="check-row"><input type="checkbox" name="batchSid" value="' +
          esc(t.sid) + '" checked><span>' + esc(t.name) + '（' + esc(t.env || '') + '）</span></label>').join('');
      openModal('批量执行（仅只读命令）', body, [
        { label: '执行', primary: true, act: async () => {
          const cid = $('batchCmd') ? $('batchCmd').value : '';
          const sids = Array.from(document.querySelectorAll('input[name=batchSid]:checked'))
            .map((x) => x.value);
          closeModal();
          if (!cid || !sids.length) return;
          const r0 = await api().batchSend(cid, JSON.stringify(sids));
          const r = typeof r0 === 'string' ? JSON.parse(r0) : r0;
          if (r.ok) toast('已向 ' + r.sent.length + ' 台会话发送');
          else toast(r.error || '批量失败', 'error');
        } },
        { label: '取消', act: closeModal },
      ]);
    } catch (e) { toast('批量失败：' + e, 'error'); }
  }

  // 模态对话框（批次4起供会话选择，批次6进一步复用）
  function openModal(title, bodyHtml, buttons) {
    $('modal').innerHTML =
      '<h3>' + esc(title) + '</h3><div class="modal-body">' + bodyHtml + '</div>' +
      '<div class="modal-actions" id="modalActions"></div>';
    const bar = $('modalActions');
    (buttons || []).forEach((b) => {
      const el = document.createElement('button');
      el.className = 'btn' + (b.primary ? ' primary' : '');
      el.textContent = b.label;
      el.onclick = b.act;
      bar.appendChild(el);
    });
    $('modalOverlay').hidden = false;
  }
  function closeModal() { $('modalOverlay').hidden = true; }

  function promptPassword(sid) {
    const s = S.sessions.find(x => x.sid === sid);
    const name = s ? s.name : '主机';
    openModal('SSH 密码', '<div class="modal-body"><p>' + esc(name) + ' 需要密码：</p>' +
      '<label class="field"><span>密码</span><input type="password" id="pwdInput"></label></div>', [
      { label: '连接', primary: true, act: async () => {
        const pwd = $('pwdInput') ? $('pwdInput').value : '';
        closeModal();
        if (api()) await api().providePassword(sid, pwd);
      } },
      { label: '取消', act: async () => { closeModal(); if (api()) await api().providePassword(sid, ''); } },
    ]);
    setTimeout(() => { if ($('pwdInput')) $('pwdInput').focus(); }, 0);
  }

  function promptHostKey(sid, hostname, oldFp, newFp) {
    openModal('主机密钥变更', '<div class="modal-body"><p>主机 <b>' + esc(hostname) + '</b> 的密钥指纹发生变化：</p>' +
      '<p class="muted">旧：' + esc(oldFp) + '<br>新：' + esc(newFp) + '</p>' +
      '<p>可能是主机重装或中间人攻击。是否接受新密钥并继续连接？</p></div>', [
      { label: '接受', primary: true, act: async () => { closeModal(); if (api()) await api().resolveHostKey(sid, true); } },
      { label: '拒绝', act: async () => { closeModal(); if (api()) await api().resolveHostKey(sid, false); } },
    ]);
  }

  function showReceipt(sid, token, code, elapsed) {
    const ansi = code === 0 ? '32' : '31';
    const label = code === 0 ? '退出码 0' : (code === -1 ? '已中断·无退出码' : '退出码 ' + code);
    const term = S.terms[sid] || ensureTerm(sid);
    term.write('\r\n\x1b[' + ansi + 'm' + label + ' · 耗时 ' + elapsed.toFixed(1) + 's\x1b[0m\r\n');
  }

  // ---------------- 详情栏 ----------------
  function renderDetailEmpty() {
    $('detailEmpty').hidden = false;
    $('statsPage').hidden = true;
    $('detailPage').hidden = true;
    $('detailHead').textContent = '详情';
  }
  function showHostDetail(h) {
    S.activeHostId = h.id;
    syncHostSelection();
    if ($('detailcol').hidden) { togglePane('detailcol', 'detailPaneVisible'); persistUi(); }
    $('detailEmpty').hidden = true; $('statsPage').hidden = true; $('detailPage').hidden = false;
    $('detailHead').textContent = '主机 · ' + h.name;
    $('detailCard').innerHTML =
      '<div class="detail-header"><span class="alias">' + esc(h.name) + '</span>' +
      '<span class="grow"></span>' +
      '<button class="btn primary" id="dConnectBtn">连接</button>' +
      '<button class="btn" id="dEditHostBtn">编辑</button></div>' +
      '<div class="muted">' + esc(h.user) + '@' + esc(h.host) + ':' + esc(h.port || 22) + '</div>' +
      (h.note ? '<div class="note">' + esc(h.note) + '</div>' : '') +
      '<div class="meta-grid muted">环境：' + esc(h.env || '未标注') + '<br>标签：' + esc((h.tags || []).join(' / ') || '无') + '</div>';
    $('dConnectBtn').onclick = () => connectHost(h.id);
    $('dEditHostBtn').onclick = () => openHostDialog(h);
  }
  const STAT_LABELS = {
    commands: '快捷命令', hosts: '主机配置', sessions: '活动会话', online: '在线会话',
    tags: '标签种类', sets: '收藏集', smarts: '智能视图', risk: '高危命令',
    usage: '累计发送', recent: '最近使用',
  };
  async function showStats(reveal) {
    if (reveal === true && $('detailcol').hidden) {
      togglePane('detailcol', 'detailPaneVisible');
      persistUi();
    }
    $('detailEmpty').hidden = true; $('statsPage').hidden = false; $('detailPage').hidden = true;
    $('detailHead').textContent = '全库总览';
    const grid = $('statGrid');
    grid.innerHTML = '<div class="muted">加载中…</div>';
    if (!api()) return;
    try {
      const raw = await api().stats();
      const data = typeof raw === 'string' ? JSON.parse(raw) : raw;
      grid.innerHTML = Object.keys(STAT_LABELS).map((k) => {
        const row = data[k] || { value: 0, tip: '' };
        return '<div class="stat" title="' + esc(row.tip || '') + '">' +
          '<div class="stat-num">' + (row.value != null ? row.value : 0) + '</div>' +
          '<div class="muted">' + esc(STAT_LABELS[k]) + '</div></div>';
      }).join('');
    } catch (e) { grid.innerHTML = '<div class="muted">统计加载失败：' + esc(e) + '</div>'; }
  }

  // ---------------- 输入栏 ----------------
  function bindInputs() {
    const input = $('cmdInput');
    input.addEventListener('input', () => {
      input.style.height = 'auto';
      input.style.height = Math.min(input.scrollHeight, 120) + 'px';
    });
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); doSend(); }
    });
    $('sendBtn').onclick = doSend;
    $('receiptCb').checked = !!S.ui.receipt;
    $('receiptCb').onchange = async () => {
      S.ui.receipt = $('receiptCb').checked;
      if (api()) await api().setReceiptEnabled(S.ui.receipt);
    };
    $('clearBtn').onclick = () => {
      if (S.terms[S.activeSid]) S.terms[S.activeSid].clear();
      if (api()) api().clearDisplay();
    };
    $('ctrlCBtn').onclick = () => sendControl('\x03', 'Ctrl+C');
    $('ctrlDBtn').onclick = () => sendControl('\x04', 'Ctrl+D');
    $('tabBtn').onclick = () => sendControl('\t', 'Tab');
    // 高危确认条
    $('safetyFillBtn').onclick = async () => {
      if (!api()) return;
      const raw = await api().fillRisk();
      const r = typeof raw === 'string' ? JSON.parse(raw) : raw;
      if (r.ok && r.text) { $('cmdInput').value = r.text; $('cmdInput').focus(); }
    };
    $('safetySendBtn').onclick = async () => {
      if (!api()) return;
      const raw = await api().confirmRisk($('safetyConfirm').checked);
      const r = typeof raw === 'string' ? JSON.parse(raw) : raw;
      if (r.ok) $('cmdInput').value = '';
      else if (r.error) toast(r.error, 'warn');
    };
    $('safetyCancelBtn').onclick = () => { if (api()) api().cancelRisk(); };
    $('keepAliveBtn').onclick = () => { if (api()) api().keepAlive(); };
    $('disconnectBtn').onclick = () => closeSession(S.activeSid);
    $('pinBtn').onclick = () => {
      const s = S.sessions.find(x => x.sid === S.activeSid);
      if (s && api()) api().setPinned(s.sid, !s.pinned);
    };
    $('findBtn').onclick = findInTerminal;
    $('exportTermBtn').onclick = exportTerminal;
    $('extTermBtn').onclick = async () => {
      if (!api()) return;
      const r = await api().openExternalTerminal();
      const d = typeof r === 'string' ? JSON.parse(r) : r;
      if (d.ok) toast('已在系统终端打开');
      else toast(d.error || '打开失败', 'error');
    };
    let searchTimer = null;
    $('search').addEventListener('input', (e) => {
      S.searchText = e.target.value.trim().toLowerCase();
      clearTimeout(searchTimer);
      searchTimer = setTimeout(pushScope, 120);
    });
    $('searchClear').onclick = () => { $('search').value = ''; S.searchText = ''; pushScope(); };
    let hostTimer = null;
    $('hostFilter').addEventListener('input', (e) => {
      const val = e.target.value.trim().toLowerCase();
      clearTimeout(hostTimer);
      hostTimer = setTimeout(async () => {
        if (!api()) return;
        try {
          const raw = await api().setHostFilter(val);
          const r = typeof raw === 'string' ? JSON.parse(raw) : raw;
          S.visibleHosts = r.hosts || [];
          renderHostList();
        } catch (err) { console.error(err); }
      }, 120);
    });
  }

  // ---------------- splitter 拖拽（基础） ----------------
  function bindSplitters() {
    document.querySelectorAll('.splitter').forEach((sp) => {
      sp.addEventListener('mousedown', (e) => {
        e.preventDefault();
        sp.classList.add('active');
        const idx = parseInt(sp.dataset.split, 10);
        const cols = [$('sidebar'), $('hostcol'), $('termcol'), $('detailcol')];
        const left = cols[idx], right = cols[idx + 1];
        if (!left || !right || left.hidden || right.hidden) return;
        const startX = e.clientX, lw = left.offsetWidth, rw = right.offsetWidth;
        // 先把所有可见栏冻结为当前像素宽度：否则拖动期间其余栏仍是 flex-grow，
        // 会吸收宽度变化，导致整个界面和其它分割线一起移动。
        // 必须一次性读完全部宽度再统一写入：边读边写会触发同步重排，
        // 后读到的就是已被重排后的宽度，冻结值会错乱。
        const frozenWidths = cols.map((c) => (c && !c.hidden ? c.offsetWidth : 0));
        cols.forEach((c, i) => {
          if (c && !c.hidden) c.style.flex = '0 0 ' + frozenWidths[i] + 'px';
        });
        // 下限取 CSS min-width，避免浏览器强制撑开后两栏之和不再恒定
        const MIN_L = Math.max(120, parseFloat(getComputedStyle(left).minWidth) || 0);
        const MIN_R = Math.max(160, parseFloat(getComputedStyle(right).minWidth) || 0);
        const move = (ev) => {
          // 夹住位移量，保证两栏之和恒定（nl + nr === lw + rw），
          // 总宽不变，其它栏与分割线自然保持原位。
          const d = Math.max(MIN_L - lw, Math.min(rw - MIN_R, ev.clientX - startX));
          left.style.flex = '0 0 ' + (lw + d) + 'px';
          right.style.flex = '0 0 ' + (rw - d) + 'px';
          if (idx === 0) positionScopePill(true);
        };
        const up = () => {
          sp.classList.remove('active');
          window.removeEventListener('mousemove', move);
          window.removeEventListener('mouseup', up);
          layoutFromWidths();   // 回到可回弹的权重布局
          positionScopePill(true);
          persistUi();
        };
        window.addEventListener('mousemove', move);
        window.addEventListener('mouseup', up);
      });
    });
  }

  // ---------------- 全局快捷键与回调 ----------------
  function bindGlobals() {
    // 主机右键菜单：稳定事件委托，避免每次弹出重绑监听被重绘/图标层替换打断
    const ctxMenu = $('contextMenu');
    ctxMenu.addEventListener('mousedown', (e) => e.stopPropagation());
    ctxMenu.addEventListener('click', (e) => {
      if (ctxMenu.dataset.owner !== 'host') return;
      const node = e.target.closest ? e.target.closest('.menu-item') : null;
      if (!node || !ctxMenu.contains(node)) return;
      e.stopPropagation();
      const act = node.dataset.act;
      const host = S.hosts.find((x) => x.id === ctxMenu.dataset.hostId);
      closeMenus();
      hostMenuAction(act, host);
    });
    // 点空白处关闭菜单
    document.addEventListener('click', (e) => {
      if (!e.target.closest('.menu-top') && !e.target.closest('#newSessionBtn') &&
          !e.target.closest('#dropdown')) closeMenus();
    });
    document.addEventListener('keydown', (e) => {
      const ctrl = e.ctrlKey || e.metaKey;
      if (e.key === 'F1') { e.preventDefault(); showHelp(); return; }
      if (ctrl && e.key.toLowerCase() === 'f') { e.preventDefault(); $('search').focus(); }
      if (ctrl && e.key.toLowerCase() === 'k') { e.preventDefault(); openCommandPalette(); }
      if (ctrl && e.key.toLowerCase() === 'n') { e.preventDefault(); openSessionDialog(); }
      if (ctrl && e.shiftKey && e.key.toLowerCase() === 'd') {
        e.preventDefault(); $('drawerToggle').click(); persistUi();
      }
      if (ctrl && e.shiftKey && e.key.toLowerCase() === 'l') { e.preventDefault(); toggleTheme(); }
      if (ctrl && (e.key === '=' || e.key === '+')) { e.preventDefault(); setFontScale(1); }
      if (ctrl && e.key === '-') { e.preventDefault(); setFontScale(-1); }
      if (ctrl && e.key === '0') { e.preventDefault(); setFontScale(-(parseInt(S.ui.fontScale || 0, 10) || 0)); }
      if (e.key === 'Escape') {
        if (!$('modalOverlay').hidden) { closeModal(); return; }
        if (document.activeElement === $('search')) {
          $('search').value = ''; S.searchText = ''; pushScope();
        }
      }
    });
    window.addEventListener('beforeunload', () => {
      if (api()) api().close();
    });
    // 窗口尺寸变化：fit 当前终端，避免 xterm 画布与容器脱节
    let resizeTimer = null;
    window.addEventListener('resize', () => {
      positionScopePill(true);
      clearTimeout(resizeTimer);
      resizeTimer = setTimeout(() => {
        const t = S.terms[S.activeSid];
        if (t) t.fit();
      }, 80);
    });
  }

  // 后端 → 前端信号入口
  window.__smEmit = function (name, args) {
    let a = args;
    if (typeof a === 'string') { try { a = JSON.parse(a); } catch (e) { a = []; } }
    switch (name) {
      case 'statusChanged': if (a[0]) $('statusText').textContent = a[0]; break;
      case 'toast': toast(a[0] || '', a[1] || ''); break;
      case 'scopeChanged': applyScopePayload(a[0]); break;
      case 'storeChanged':
        if (S.booted) refreshNav();
        break;
      case 'sessionsChanged':
        S.sessions = a[0] || [];
        renderSessionCards();
        // 为新会话按需创建终端容器
        S.sessions.forEach((s) => ensureTerm(s.sid));
        // 清理已关闭会话的终端
        Object.keys(S.terms).forEach((sid) => {
          if (!S.sessions.some(s => s.sid === sid)) destroyTerm(sid);
        });
        break;
      case 'sessionState': {
        const [sid, state, reason] = a;
        const s = S.sessions.find(x => x.sid === sid);
        if (s) { s.state = state; s.reason = reason || ''; }
        renderSessionCards();
        if (sid === S.activeSid) updateActiveHeader();
        if (state === 'disconnected' && reason) appendSystem(sid, reason);
        break;
      }
      case 'sessionData': writeTerm(a[0], a[1]); break;
      case 'systemMessage': appendSystem(a[0], a[1]); break;
      case 'activeChanged':
        S.activeSid = a[0] || null;
        renderSessionCards();
        updateActiveHeader();
        break;
      case 'displayCleared':
        if (S.terms[S.activeSid]) S.terms[S.activeSid].clear();
        break;
      case 'passwordNeeded': promptPassword(a[0]); break;
      case 'hostKeyChanged': promptHostKey(a[0], a[1], a[2], a[3]); break;
      case 'receiptSettled': showReceipt(a[0], a[1], a[2], a[3]); break;
      case 'riskGate': showRiskGate(a[0]); break;
      case 'riskClosed': hideRiskGate(a[0]); break;
      default: break;
    }
  };

  function toast(msg, level) {
    if (!msg) return;
    const host = $('toastHost');
    const t = document.createElement('div');
    t.className = 'toast' + (level ? ' ' + level : '');
    t.textContent = msg;
    host.appendChild(t);
    setTimeout(() => { t.style.opacity = '0'; setTimeout(() => t.remove(), 300); }, 3200);
  }
  function toastConfigWarnings(warnings) {
    toast('配置容错：' + warnings.length + ' 处（' + warnings.slice(0, 2).join('；') + '）', 'warn');
  }

  // pywebview 就绪后引导
  window.addEventListener('pywebviewready', boot);
  if (window.pywebview && window.pywebview.api) boot();
})();
