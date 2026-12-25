/* FileMap 前端逻辑
   - 通过 window.pywebview.api 调用后端；后端经 __fmEmit 推结果
   - 双栏各自维护路径/历史/选择/筛选；拖放复制移动；键盘操作；右键菜单
   - 交互遵循 apple-design：spring 动效、pointer-down 反馈、可打断 */
(function () {
  'use strict';
  const FMUI = window.FMUI;
  // 纯数据/路径/格式化助手与菜单定义已拆到 model.js / menu-defs.js
  const {
    norm, fileName, linkFromPath, displayName, parentOf, pathRoot, pathParts, joinPath, dirKey,
    typeLabel, treeFileIconName, humanSize, hexRgba, placeGlyph, menuLabelHtml,
    emptyHint, treeMatch, parseBoolMap, entryPath, entryVirtual, snapVirtual,
    mkEntry, entryKey, sameEntry, pushHistory, pushAggregate,
  } = window.FMModel;
  const MENU_DEFS = window.FMMenuDefs;

  const $ = (sel, root) => (root || document).querySelector(sel);
  const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));
  const app = $('#app');

  let api = null;
  let boot = null;
  // 运行期 tab 状态含 selected(Set)/filter/entries，持久化时由 tabPayload 剔除
  function newTab(path) {
    return { path: path || '', history: [], hpos: 0, selected: new Set(), anchor: null,
             filter: '', filterRec: false, entries: [], name: '', color: '', lock: 'none', virtual: null,
             // 聚合来源标签：进入真实子目录后仍保留标签/智能文件夹名与图标
             aggLabel: null,
             // 列排序：每个 tab 独立，key 为空表示不排序（保持后端默认：文件夹在前、名称升序）
             sort: { key: '', dir: 1 },
             // 浏览视图：list=详细列表 / grid=大图标 / gallery=Cover Flow 画廊（每 tab 独立）
             view: 'list' };
  }
  function normalizeSort(s) {
    return s && (s.key === 'name' || s.key === 'size' || s.key === 'time')
      ? { key: s.key, dir: s.dir === -1 ? -1 : 1 }
      : { key: '', dir: 1 };
  }
  /* 导航历史条目：{ p: 路径, v: 聚合视图快照或 null }
     聚合视图（标签/收藏）作为历史中的「位置」参与后退/前进，
     和真实目录一样：点进聚合里的子目录后，后退会回到聚合。 */
  // 离屏/嵌入环境下 innerWidth 可能为 0，回退到文档/默认值
  function vpW() { return window.innerWidth || document.documentElement.clientWidth || 1280; }
  function vpH() { return window.innerHeight || document.documentElement.clientHeight || 820; }
  // 根元素 zoom 下：clientX/clientY 是视口 CSS px（不受 zoom 影响），
  // 而 position:fixed 浮层的 left/top 会被 zoom 放大（实测 1.25 倍时 left=400 渲染在 500）。
  // 所有由指针坐标写入 fixed 定位的地方先除以 z，边界用视口宽/高换算回布局坐标。
  function uiZoom() {
    const z = parseFloat(getComputedStyle(document.documentElement).zoom);
    return (z && z > 0) ? z : 1;
  }
  // 菜单先显示再测量尺寸，避免 offsetHeight=0 导致贴底菜单被截断。
  // FileMap 本地包装：把视口坐标归一化到 fixed 布局坐标，兼容 FMUI.placeMenu 的夹取逻辑。
  const placeMenu = (el, x, y, fallbackW) => {
    const z = uiZoom();
    FMUI.placeMenu(el, x / z, y / z, (fallbackW || 200) / z);
    // FMUI.placeMenu 内部按 vpW()（视口 px）夹取，zoom 下上界偏小；
    // 这里按放大后的布局坐标重新夹取，保证贴边菜单不被误裁、也不越界。
    const w = el.offsetWidth || fallbackW || 200, h = el.offsetHeight;
    const nl = Math.max(6, Math.min(x / z, vpW() / z - w - 8));
    const nt = Math.max(6, Math.min(y / z, vpH() / z - h - 8));
    el.style.left = nl + 'px'; el.style.top = nt + 'px';
  };
  // 菜单从触发点展开：placeMenu 会因贴边而夹取位置，这里按最终位置校正 transform-origin，
  // 让 materialize 动画从「触发的那一角」展开而不是固定左上角（interruption/spatial consistency）。
  function anchorMenuOrigin(menu, x, y) {
    if (!menu || document.documentElement.getAttribute('data-skin') !== 'apple') return;
    const z = uiZoom();
    // r.left/r.width 是视口渲染坐标，x/y 是 clientX/Y（同为视口坐标）；
    // transform-origin 落在元素自身布局坐标系，故差值除以 z 换算回布局 px。
    const r = menu.getBoundingClientRect();
    const ox = Math.max(0, Math.min(r.width / z, (x - r.left) / z));
    const oy = Math.max(0, Math.min(r.height / z, (y - r.top) / z));
    menu.style.transformOrigin = Math.round(ox) + 'px ' + Math.round(oy) + 'px';
  }
  function closeMenus() {
    const cm = $('#contextMenu'); if (cm) cm.style.display = 'none';
    hideSubMenu();
  }
  // 当前 tab 的聚合视图（每个 tab 独立，切换标签时各自恢复）
  function vcur(idx) {
    const t = cur(idx == null ? state.active : idx);
    return t ? t.virtual : null;
  }
  // 当前 tab
  function cur(idx) { const p = state.panes[idx == null ? state.active : idx]; return p.tabs[p.activeTab]; }
  const state = {
    panes: [
      { tabs: [newTab('')], activeTab: 0 },
      { tabs: [newTab('')], activeTab: 0 },
    ],
    active: 0,
    clip: null,          // { paths:[], mode:'copy'|'cut' }
    showHidden: false,
    layout: 'dual',       // 单栏 / 双栏，持久化到 cfg.ui.layout
    singleSide: 0,        // 单栏模式显示哪一栏：0=左 / 1=右（交换按钮切换）
    busy: false,
    // 数据中心（标签/链接/收藏/智能文件夹/最近文档）
    data: { tags: [], tagDefs: {}, fileTags: {}, links: [], favorites: [],
            favSets: {}, smarts: [], itemMeta: {}, recentFiles: [], newFileTypes: [] },
    places: [],          // 系统常用位置（桌面/下载/文档/盘符/主目录），只读快捷入口
    virtual: null,       // 当前虚拟视图: {kind, name, ...}
    treeExpanded: {},    // 收藏树/标签展开状态
    pathKinds: {},       // 路径类型缓存: norm(path) -> {isDir, exists}，用于收藏集子项图标
    dirExpanded: {},     // 目录树展开状态（持久化）
    sectionCollapsed: {},// 侧栏大类收起状态
    sidebarFilter: '',   // 侧栏搜索：按名称/描述过滤收藏树
    splitRatio: 0.5,     // 双栏分栏比例（持久化）
    sidebarView: 'fav',  // 侧栏视图：fav=收藏树 / dir=目录树（默认收藏树）
    dirExpanded: {},     // 目录树展开状态: path -> true
    dirCache: {},        // 目录树子目录缓存: path -> entries
    dirRoot: '',         // 目录树根路径
    dragPaths: null,     // 拖拽中的源路径（跨栏共享）
    dragLinkIds: null,   // 拖拽中的虚拟链接 id（拖到链接组改分组）
    dragFromPane: null,  // 拖拽源栏
    treeLitPath: '',     // 收藏树当前高亮的祖先路径（方案B：整条路径点亮）
    typeBuf: '',         // 字母快速定位缓冲区
    typeAt: 0,           // 上次按键时间（超时后清空缓冲）
    typeCycle: 0,        // 连续相同字母时循环下一个匹配
    typeTimer: null,
  };
  // state.virtual 兼容旧调用：实际存放在「当前 tab」上，切标签各自恢复。
  Object.defineProperty(state, 'virtual', {
    configurable: true,
    get() { const p = state.panes[state.active]; const t = p && p.tabs[p.activeTab]; return t ? (t.virtual || null) : null; },
    set(v) { const p = state.panes[state.active]; const t = p && p.tabs[p.activeTab]; if (t) t.virtual = v; },
  });

  /* ---------- 工具 ---------- */
  const esc = FMUI.esc;

  /* ---------- 统一线性 SVG 图标库（无 emoji） ----------
     全部为 24x24 描边路径，stroke=currentColor，随主题自动变色。
     ico(name) 为统一入口，旧调用点无需改动。 */
  const ico = FMUI.ico;
  // 快捷入口位置图标（线性 SVG，保留色调 class 供激活态使用）
  const badgeIcon = FMUI.badgeIcon;

  // 系统文件夹式慢双击：同一项在 600ms~3000ms 内再次单击（且已选中）才改名，
  // 快速双击仍走 dblclick「打开/进入」，和 FileMap 的判定口径一致。
  const SLOW_RENAME_MIN_MS = 600;
  const SLOW_RENAME_MAX_MS = 3000;
  let _lastRowClick = { path: null, at: 0 };

  /* ---------- 橡皮筋框选（空白处拖动） ---------- */
  let _rubber = null;          // { list, x0, y0, base:Set, idx, moved:bool }
  function ensureRubberBand() {
    let band = $('#rubberBand');
    if (!band) {
      band = document.createElement('div');
      band.id = 'rubberBand'; band.className = 'rubber-band';
      document.body.appendChild(band);
    }
    return band;
  }
  function applyRubberSelection(list, idx, rect, base) {
    const want = new Set(base);
    $$('.row', list).forEach((row) => {
      const r = row.getBoundingClientRect();
      const hit = !(r.right < rect.left || r.left > rect.right || r.bottom < rect.top || r.top > rect.bottom);
      if (hit) want.add(row.dataset.path);
      else want.delete(row.dataset.path);
    });
    const p = cur(idx);
    p.selected = want;
    syncSelection(idx);
  }

  function toast(msg, level) {
    const el = document.createElement('div');
    el.className = 'toast' + (level ? ' ' + level : '');
    el.textContent = msg;
    $('#toastHost').appendChild(el);
    setTimeout(() => { el.classList.add('out'); setTimeout(() => el.remove(), 260); }, 2600);
  }

  // 底部只展示临时操作状态（复制/移动/完成/错误），项目与选中信息由每栏状态条负责。
  let _statusTimer = 0;
  function setStatus(text) {
    const el = $('#statusText'); if (!el) return;
    clearTimeout(_statusTimer);
    if (!text || text === '就绪') { el.hidden = true; el.textContent = ''; return; }
    el.textContent = text;
    el.hidden = false;
    if (String(text).indexOf('初始化失败') !== 0) {
      _statusTimer = setTimeout(() => { el.hidden = true; el.textContent = ''; }, 2600);
    }
  }

  // 苹果风格文件图标分色：仅给普通文件加语义 class 钩子，不改 DOM 结构/布局/交互。
  // 分级参考 filemap_toolbar_consolidation.html demo（绿/橙/蓝/红/紫/灰）。
  function fileKindClass(name) {
    const ext = String(name || '').split('.').pop().toLowerCase();
    if (['md','png','jpg','jpeg','svg','gif','webp','bmp','xls','xlsx','csv'].includes(ext)) return 'k-green';
    if (['sh','bat','json','html','htm','xml','yaml','yml','toml','css','js','ts'].includes(ext)) return 'k-orange';
    if (['py','pyw'].includes(ext)) return 'k-blue';
    if (['doc','docx','pdf','ppt','pptx'].includes(ext)) return 'k-red';
    if (['zip','rar','7z','gz','tar','dmg','exe','msi','dll'].includes(ext)) return 'k-purple';
    return 'k-gray';
  }
  // 新建文件菜单 / 对话框共用的后缀徽章：与列表图标同一套语义色，固定宽度不随字符数变化。
  function extBadgeHtml(ext) {
    const label = String(ext || '').toUpperCase() || '·';
    return `<span class="nf-ext ${fileKindClass('.' + String(ext || ''))}">${esc(label)}</span>`;
  }
  function fileIcon(e) {
    if (e.isDir) {
      const c = getDirColor(e.path);
      // 统一为「渐变砖 + 白色文件夹图标」：有自定义色时用 --dirc 作为砖主色，
      // 无颜色用默认蓝色渐变。形态与 demo 的 .fico.folder 一致，不再出现实心/轮廓混用。
      return `<span class="fico dir"${c ? ` data-dirc="${esc(c)}" style="--dirc:${esc(c)}"` : ''}>${ico('folder')}</span>`;
    }
    if (e.isLink) return `<span class="fico link">${ico('link')}</span>`;
    return `<span class="fico file ${fileKindClass(e.name)}"><span class="type-badge">${esc(typeLabel(e.name))}</span></span>`;
  }

  /* ---------- pywebview js_api 桥 ----------
     前端调用 window.pywebview.api.<name>(...) 返回 Promise；
     后端推送走 window.__fmEmit(name, argsJson) 由 main.py 注入调用。 */
  // 后端推送分发表：由 wireSignals 注册，__fmEmit 按信号名分发
  const _signalHandlers = {};

  function connect() {
    return new Promise((resolve) => {
      const ready = () => {
        api = window.pywebview.api;
        // 暴露给后端的统一推送入口（main.py 通过 evaluate_js 调用）
        window.__fmEmit = (name, args) => {
          const h = _signalHandlers[name];
          if (typeof h === 'function') {
            try { h.apply(null, Array.isArray(args) ? args : []); }
            catch (e) { console.error('__fmEmit ' + name, e); }
          }
          return true;  // 送达确认：后端推送失败时会下轮重试
        };
        wireSignals();
        resolve();
      };
      if (window.pywebview && window.pywebview.api) ready();
      else window.addEventListener('pywebviewready', ready, { once: true });
    });
  }

  function wireSignals() {
    _signalHandlers.directoryChanged = (path) => {
      // 目录内容变了：清掉目录树缓存里受影响的分支，让树与列表一起刷新
      if (path === '*') state.dirCache = {};
      else {
        const np = norm(path);
        Object.keys(state.dirCache).forEach((k) => {
          if (k === np || k.indexOf(np + '/') === 0) delete state.dirCache[k];
        });
      }
      if (state.sidebarView === 'dir') renderDirTree();
      // 只刷两栏「当前可见」的 tab；隐藏 tab 打脏标记，切回时再刷。
      scheduleChange(path, false);
    };
    _signalHandlers.jobProgress = onJobProgress;
    _signalHandlers.jobFinished = onJobFinished;
    _signalHandlers.jobResult = onJobResult;
    _signalHandlers.cmdStatus = onCmdStatus;
    _signalHandlers.cmdOutput = onCmdOutput;
    _signalHandlers.cmdFinished = onCmdFinished;
    _signalHandlers.termState = onTermState;
    _signalHandlers.termData = onTermData;
    _signalHandlers.termClosed = onTermClosed;
    _signalHandlers.toast = (m, l) => toast(m, l);
    // 标签/收藏/链接等数据中心变化：聚合 tab 必须重建条目，不能只重拉数据。
    _signalHandlers.storeChanged = () => scheduleChange('*', true);
    _signalHandlers.undoStateChanged = syncUndoState;
    // OLE 拖放结束后 WebView2 的 drop 事件可能稍后才到，延后清理 state.dragPaths，
    // 避免拖回本窗内部移动/复制时路径被提前清掉。
    _signalHandlers.nativeDragEnd = () => setTimeout(clearNativeDrag, 300);
  }

  /* ---------- 变更刷新的可见性调度 ----------
     批量打标签/连续改收藏会产生一串 storeChanged；复制/移动会同批发出源目录与目标目录，
     70ms 合并必须保留「全部路径」，绝不能只留第一条，否则目标栏或另一栏永远不刷。
     聚合视图的查询（尤其 smart）比普通目录列表贵，绝不能对后台 tab 跑。 */
  let _changeTimer = null, _changePaths = new Set(), _changeStore = false;
  function scheduleChange(path, withStore) {
    if (path === '*') _changePaths = new Set(['*']);
    else if (!_changePaths.has('*') && path) _changePaths.add(norm(path));
    _changeStore = _changeStore || !!withStore;
    if (_changeTimer) return;
    _changeTimer = setTimeout(() => {
      _changeTimer = null;
      const paths = _changePaths, s = _changeStore;
      _changePaths = new Set(); _changeStore = false;
      refreshForChange(paths, s);
    }, 70);
  }
  function markStale(t) {
    if (!t) return;
    if (t.virtual) t.virtualStale = true;
    else t.dirStale = true;
  }
  async function refreshForChange(paths, withStore) {
    const set = paths === '*' ? new Set(['*'])
      : (paths instanceof Set ? paths : new Set([paths].filter(Boolean).map(norm)));
    const all = () => set.has('*');
    const has = (p) => all() || set.has(norm(p));
    if (withStore) {
      const d = await call('storeSnapshot');
      applyData(d);
      renderSidebarTrees();
    }
    for (let i = 0; i < state.panes.length; i++) {
      const t = cur(i);
      if (!t) continue;
      // 数据中心变化会影响所有聚合；目录变化只影响该目录与聚合结果。
      const relevant = all() || has(t.path) || !!t.virtual;
      if (!relevant) continue;
      if (t.virtual) {
        await hydrateViewEntries(t.virtual, t);
        t.virtualStale = false;
        t.dirStale = false;
        if (cur(i) === t) renderVirtual(i);
      } else {
        await refreshPane(i, true);
        t.dirStale = false;
      }
    }
    // 隐藏 tab 不查询、不重绘；仅标记过期，切回时由 switchTab 补刷。
    state.panes.forEach((pane, i) => pane.tabs.forEach((t) => {
      if (t === cur(i)) return;
      if (all() || !!t.virtual || has(t.path)) markStale(t);
    }));
    // 刷新后重新对齐后端监视列表：新增目录纳入、失效目录摘除
    syncWatch();
  }

  // 把当前可见栏的目录同步给后端轮询监视器；单栏时不监视隐藏的右栏
  function syncWatch() {
    const idxs = state.layout === 'single' ? [state.singleSide] : [0, 1];
    const paths = idxs.map((i) => {
      const p = state.panes[i], t = p && p.tabs[p.activeTab];
      return t ? t.path : '';
    }).filter(Boolean);
    fire('watchPaths', JSON.stringify(paths));
  }

  async function call(name, ...args) {
    if (!api || typeof api[name] !== 'function') return null;
    try {
      const r = await api[name](...args);
      if (r == null) return null;
      try { return typeof r === 'string' ? JSON.parse(r) : r; }
      catch (_) { return r; }
    } catch (e) {
      console.error('api ' + name, e);
      return null;
    }
  }
  // 无返回值的方法：调用但不等待结果
  function fire(name, ...args) {
    if (api && typeof api[name] === 'function') {
      try { api[name](...args); } catch (e) { console.error('fire ' + name, e); }
    }
  }

  /* ---------- 引导 ---------- */
  // 把 HTML 里所有 data-ico 占位元素填充为统一 SVG 图标
  function hydrateStaticIcons() {
    $$('[data-ico]').forEach((el) => { el.innerHTML = ico(el.getAttribute('data-ico')); });
  }

  async function init() {
    hydrateStaticIcons();
    await connect();
    boot = await call('bootstrap');
    if (!boot) {
      // 共享主题令牌靠 html[data-theme] 生效；index.html 已预置 dark 作为首屏兜底，
      // 这里只提示桥接失败，绝不能让页面停留在无主题的裸 HTML 状态。
      setStatus('初始化失败：无法加载配置', 0);
      return;
    }
    applyTheme(boot.theme || 'dark');
    document.documentElement.style.setProperty('--nav-w', (boot.navWidth || 220) + 'px');
    const uiCfg = boot.ui || {};
    // 苹果风格默认开启；仅当用户显式保存过 'standard' 才回退经典风格
    applySkin(uiCfg.appleSkin !== 'standard', false);
    // Emoji 图标风格：仅外观偏好；后端有记录时以后端为准，否则沿用首屏 localStorage 值
    if (window.FMEmoji && uiCfg.emojiIcons !== undefined) {
      window.FMEmoji.set(uiCfg.emojiIcons === '1');
    }
    applyFontScale(uiCfg.fontScale || 100);
    const bpHeight = Number(uiCfg.bpHeight);
    if (bpHeight >= 140 && bpHeight <= 460) {
      document.documentElement.style.setProperty('--bp-height', bpHeight + 'px');
    }
    state.sidebarView = uiCfg.sidebarView === 'dir' ? 'dir' : 'fav';
    state.treeExpanded = parseBoolMap(uiCfg.treeExpanded);
    state.dirExpanded = parseBoolMap(uiCfg.dirExpanded);
    state.sectionCollapsed = parseBoolMap(uiCfg.sectionCollapsed);
    state.sidebarFilter = String(uiCfg.sidebarFilter || '');
    state.osName = boot.osName || 'nt';
    bp.termShellPref = ['gitbash', 'cmd', 'powershell'].includes(uiCfg.consoleShell)
      ? uiCfg.consoleShell : 'gitbash';
    bp.termShells = boot.consoleShells || {};
    bp.termCloseOnHide = !!uiCfg.consoleCloseOnHide;
    updateTermBar();
    state.splitRatio = Number((boot.window || {}).splitRatio) || .5;
    state.layout = uiCfg.layout === 'single' ? 'single' : 'dual';
    state.singleSide = uiCfg.singleSide === 1 || uiCfg.singleSide === '1' ? 1 : 0;
    state.showHidden = !!boot.showHidden;
    syncHiddenLabel();
    applyData(boot);
    const panes = boot.panes || [];
    state.active = boot.activePane || 0;
    state.places = boot.places || [];
    renderPlaces(state.places);
    state.panes.forEach((pane, i) => {
      const saved = panes[i] || {};
      const tabs = Array.isArray(saved.tabs) && saved.tabs.length ? saved.tabs : [saved];
      pane.tabs = tabs.map((t) => {
        const nt = newTab(t.path || boot.home || '');
        // 兼容旧版纯字符串历史；统一转为 {p,v} 条目
        const hist = Array.isArray(t.history) && t.history.length ? t.history.slice() : [nt.path];
        nt.history = hist.map((h) => (h && typeof h === 'object') ?
          { p: h.p || '', v: h.v || null } : mkEntry(String(h || ''), null));
        nt.hpos = Math.min(t.hpos || 0, nt.history.length - 1);
        nt.path = entryPath(nt.history[nt.hpos]) || nt.path;
        nt.name = t.name || ''; nt.color = t.color || ''; nt.lock = t.lock || 'none';
        nt.aggLabel = t.aggLabel || null;
        nt.filter = String(t.filter || '');
        nt.filterRec = !!t.filterRec;
        nt.sort = normalizeSort(t.sort);
        if (t.virtual) {
          const v = t.virtual;
          nt.virtual = { kind: v.kind, name: v.name, id: v.id, color: v.color,
                         group: v.group, parent: v.parent, scope: v.scope, query: v.query,
                         _returnPath: v.returnPath || '', entries: [] };
        }
        return nt;
      });
      pane.activeTab = Math.min(saved.activeTab || 0, pane.tabs.length - 1);
    });
    state.panes.forEach((_, i) => enforceTabLimit(i));
    bindUI();
    applySplitRatio();
    await Promise.all([refreshPane(0), refreshPane(1)]);
    await hydrateVirtualTabs();
    applyLayout();
    setActive(state.active);
    updateDisk();
    renderSidebarTrees();
    applySectionCollapsed();
    bindTreeSwitch();
    setSidebarView(state.sidebarView);
    renderAllTabBars();
    syncWatch();
    if (api.undoState) call('undoState').then(syncUndoState);
    if (api.operationHistory) call('operationHistory').then(refreshOpLog);
    maybeOnboarding();
  }

  // 给前端构造的聚合条目（收藏集/最近文档）补大小与修改时间，和真实目录列表一致
  async function enrichStatTexts(entries) {
    const need = (entries || []).filter(e => e && e.path && e.path.indexOf('filemap://') !== 0 &&
      (e.sizeText === '' || e.mtimeText === ''));
    if (!need.length) return entries;
    const stats = await call('statPaths', JSON.stringify(need.map(e => e.path)));
    if (!Array.isArray(stats)) return entries;
    const map = {};
    stats.forEach(s => {
      if (!s || !s.path) return;
      map[s.path] = s;
      // 顺手缓存类型，侧栏收藏集子项图标直接复用，避免重复 stat
      state.pathKinds[norm(s.path)] = { isDir: !!s.isDir, exists: s.exists !== false };
    });
    need.forEach(e => {
      const s = map[e.path]; if (!s) return;
      if (s.exists === false) e.exists = false;
      if (typeof s.isDir === 'boolean') e.isDir = s.isDir;
      if (s.sizeText) e.sizeText = s.sizeText;
      if (s.mtimeText) e.mtimeText = s.mtimeText;
    });
    return entries;
  }
  // 只查询缓存里没有的路径（收藏集已展开的可见子项），结果写缓存；
  // 返回是否新增了数据，供渲染函数决定是否重绘一次。
  async function ensurePathKinds(paths) {
    const need = [], seen = new Set();
    (paths || []).forEach((p) => {
      if (!p || typeof p !== 'string' || /^filemap:\/\//i.test(p)) return;
      const k = norm(p);
      if (seen.has(k) || Object.prototype.hasOwnProperty.call(state.pathKinds, k)) return;
      seen.add(k); need.push(p);
    });
    if (!need.length) return false;
    const stats = await call('statPaths', JSON.stringify(need));
    if (!Array.isArray(stats)) return false;
    let changed = false;
    stats.forEach((s) => {
      if (!s || !s.path) return;
      state.pathKinds[norm(s.path)] = { isDir: !!s.isDir, exists: s.exists !== false };
      changed = true;
    });
    return changed;
  }
  // 重建聚合视图条目（查询类重新执行，静态类从快照还原）
  // 供重启恢复与「后退回到聚合」共用。
  async function hydrateViewEntries(v, tab) {
    if (!v) return;
    if (v.kind === 'smart') {
      const tags = collectTags();
      const r = await call('runQuery', v.query || '',
        JSON.stringify([v.scope || v._returnPath || (tab && tab.path) || '']), JSON.stringify(tags));
      v.jobId = r && r.jobId; v.entries = [];
    } else if (v.kind === 'tag') {
      v.entries = (await call('taggedPaths', v.id || v.name)) || [];
    } else if (v.kind === 'favset') {
      v.entries = favSetEntries(state.data.favSets[v.id || v.name] || []);
      await enrichStatTexts(v.entries);
    } else if (v.kind === 'links' || v.kind === 'linkgrp') {
      const pool = v.kind === 'linkgrp' ? linksInGroup(v.group) : (state.data.links || []);
      v.entries = pool.map((l) => ({ path: 'filemap://link/' + l.id,
        name: l.name || l.url, isLink: true, sizeText: '', mtimeText: l.created || '',
        url: l.url, link: l, exists: true }));
    } else if (v.kind === 'recent') {
      const r = await call('recentDocs');
      v.entries = ((r && r.entries) || state.data.recentFiles || []).map((f) => ({
        path: f.path, name: fileName(f.path), isDir: false, sizeText: '',
        mtimeText: new Date(f.at * 1000).toLocaleString('zh-CN'), exists: true }));
      await enrichStatTexts(v.entries);
    }
  }
  // 重启后重建持久化的聚合 tab 内容；隐藏 tab 只打脏标记，切回时再查。
  async function hydrateVirtualTabs() {
    for (let i = 0; i < state.panes.length; i++) {
      for (const t of state.panes[i].tabs) {
        if (t.virtual) {
          // 聚合目录是历史首站：旧配置里若带进入前的真实目录，恢复时收敛掉，
          // 保证「后退置灰」在重启后同样成立。
          const curEntry = t.history[t.hpos];
          if (entryVirtual(curEntry)) { t.history = [curEntry]; t.hpos = 0; }
          if (state.panes[i].tabs[state.panes[i].activeTab] === t) {
            await hydrateViewEntries(t.virtual, t);
          } else {
            t.virtualStale = true;
          }
        }
      }
    }
    renderAllTabBars();
    state.panes.forEach((_, i) => {
      const t = cur(i);
      if (t && t.virtual) renderVirtual(i);
    });
  }
  function collectTags() {
    const tags = {};
    Object.keys(state.data.fileTags || {}).forEach((k) => {
      const ms = state.data.fileTags[k];
      if (ms && ms.length) tags[k.toLowerCase()] = ms.map((m) => m.t);
    });
    return tags;
  }

  /* ---------- 数据中心 ---------- */
  function applyData(d) {
    if (!d) return;
    for (const k of ['tags', 'tagDefs', 'fileTags', 'links', 'favorites',
                     'favSets', 'smarts', 'itemMeta', 'recentFiles', 'newFileTypes']) {
      if (d[k] != null) state.data[k] = d[k];
    }
  }
  async function refreshData() {
    await refreshForChange('*', true);
  }
  function applyFontScale(scale) {
    // 根 font-size 百分比对 px 字号无效；改用 --ui-zoom 驱动根 zoom 实现真正的整体缩放。
    // 保留 fontSize 设置以兼容读取 document.documentElement.style.fontSize 的旧逻辑。
    const v = Number(scale) || 100;
    document.documentElement.style.fontSize = v + '%';
    document.documentElement.style.setProperty('--ui-zoom', String(v / 100));
  }

  /* ---------- 侧栏 ---------- */
  // 系统常用位置统一放在侧栏「快捷入口」只读分组：桌面/下载/文档/图片/音乐/视频 + 盘符 + 主目录。
  // 它们由后端按当前用户/系统动态生成，不属于用户收藏，不允许改名/删除/拖动。
  const BUILTIN_PLACE_NAMES = ['桌面', '下载', '文档', '图片', '音乐', '视频', '主目录'];

  function isDrivePlace(pl) {
    return !!(pl && (pl.kind === 'drive' || /^[A-Za-z]:\\?$/.test(String(pl.path || ''))));
  }
  function driveLetter(pl) {
    return String((pl && pl.path) || '').replace(/[:\\/].*$/, '').toUpperCase() || '?';
  }
  function normPlacePath(p) {
    return String(p || '').replace(/[\\/]+$/, '').replace(/\//g, '\\').toLowerCase();
  }
  // 系统内置位置按固定名称判定：桌面/下载/文档/图片/音乐/视频/主目录。
  // 收藏入口与收藏集子项里出现这些名称时一律只读：不改名/取消收藏/移除/拖动。
  function isBuiltinName(name) {
    return BUILTIN_PLACE_NAMES.indexOf(String(name || '')) >= 0;
  }
  // 收藏入口：名称命中内置即只读（放宽路径精确匹配——系统位置名称固定，路径写法会变）。
  function isBuiltinFavorite(f) {
    return !!f && isBuiltinName(f.name);
  }
  // 收藏集子项：按路径末段名判定内置（用户收藏到集合里的系统位置同样只读）。
  function isBuiltinPath(path) {
    if (!path) return false;
    return isBuiltinName(fileName(path));
  }
  // 已在「快捷入口」出现的系统位置不再在「收藏集」分区重复列出；
  // 路径斜杠/大小写写法可能不一致，因此同时按内置名称过滤；数据本身保留，仅做展示去重。
  function visibleFavorites() {
    const placePaths = new Set((state.places || []).map(p => normPlacePath(p.path)));
    return (state.data.favorites || []).filter(f =>
      !placePaths.has(normPlacePath(f.path)) && !isBuiltinFavorite(f));
  }

  function renderPlaces(places) {
    const host = $('#placesTree'); if (!host) return;
    state.places = places || [];
    host.innerHTML = '';
    const q = sidebarQuery();
    const list = state.places.filter(p => !q || treeMatch(q, p.name, p.path));
    list.forEach((pl) => {
      const drive = isDrivePlace(pl);
      const label = drive ? driveLetter(pl) + ':' : pl.name;
      const g = placeGlyph(pl);
      const node = mkTreeNode({
        label, icon: drive ? 'drive' : ((g && g.name) || 'folder'), path: pl.path, depth: 0,
        className: 'place-node' + (drive ? ' place-drive' : ''),
        onClick: () => navigate(state.active, pl.path),
      });
      node.dataset.path = pl.path;
      node.dataset.place = '1';
      node.title = pl.name + '（快捷入口，点击前往）';
      node.setAttribute('aria-label', node.title);
      host.appendChild(node);
    });
    syncQuickChips();
  }

  /* ---------- 侧栏视图切换：目录树 / 收藏树 ---------- */
  function setSidebarView(view) {
    state.sidebarView = view === 'fav' ? 'fav' : 'dir';
    const tw = $('.tree-switch'); if (tw) tw.dataset.active = state.sidebarView;
    $$('[data-tree-view]').forEach((b) => b.classList.toggle('active', b.getAttribute('data-tree-view') === state.sidebarView));
    const dirView = $('#dirView'), favView = $('#favView');
    if (dirView) dirView.hidden = state.sidebarView !== 'dir';
    if (favView) favView.hidden = state.sidebarView !== 'fav';
    const sidebar = $('#sidebar'); if (sidebar) sidebar.classList.remove('collapsed');
    if (state.sidebarView === 'dir') renderDirTree();
    fire('setUiPref', 'sidebarView', state.sidebarView);
  }
  function bindTreeSwitch() {
    $$('[data-tree-view]').forEach((b) => b.addEventListener('click', () => setSidebarView(b.getAttribute('data-tree-view'))));
  }

  /* ---------- 目录树（文件系统，懒加载） ---------- */
  async function loadDirChildren(path) {
    const key = dirKey(path);
    if (Object.prototype.hasOwnProperty.call(state.dirCache, key)) return state.dirCache[key];
    const r = await call('listDir', path);
    const dirs = ((r && r.entries) || []).filter(e => e.isDir)
      .sort((a, b) => a.name.localeCompare(b.name, 'zh-CN'));
    state.dirCache[key] = dirs;
    return dirs;
  }

  let _dirRenderToken = 0;   // 防止多次并发渲染互相清空 host
  // 把当前目录滚到树视口上方约 1/3 处（Finder / macOS 的 reveal 习惯：
  // 既不贴边，也保证后续子目录仍有可视空间），仅滚动容器，不抢键盘焦点。
  function revealTreeTarget(target) {
    if (!target) return;
    const scroller = $('#sidebar .sidebar-scroll');
    if (!scroller || typeof target.getBoundingClientRect !== 'function') return;
    const t = target.getBoundingClientRect();
    const s = scroller.getBoundingClientRect();
    const wantedTop = s.top + Math.max(0, s.height / 3 - t.height / 2);
    const delta = t.top - wantedTop;
    const limit = Math.max(0, scroller.scrollHeight - scroller.clientHeight);
    const next = Math.min(limit, Math.max(0, scroller.scrollTop + delta));
    if (Math.abs(next - scroller.scrollTop) < 1) return;
    try { scroller.scrollTo({ top: next, behavior: 'smooth' }); }
    catch (_) { scroller.scrollTop = next; }
  }
  async function renderDirTree() {
    const host = $('#dirTree'); if (!host) return;
    const token = ++_dirRenderToken;   // 本次渲染的令牌，过期即中止
    // 根节点：当前活动路径所在盘符（或 /）
    const current = cur(state.active).path || (boot && boot.home) || '';
    const root = pathRoot(current);
    state.dirRoot = root;
    host.innerHTML = '';
    const isRootCurrent = !!current && norm(current) === norm(root);
    const rootNode = mkTreeNode({
      label: root.replace(/\\$/, ''), icon: 'drive', depth: 0,
      color: getDirColor(root),
      active: isRootCurrent,
      expanded: !!state.dirExpanded[dirKey(root)],
      onToggle: () => {
        const k = dirKey(root); state.dirExpanded[k] = !state.dirExpanded[k];
        renderDirTree(); scheduleUiSave();
      },
      onClick: () => navigate(state.active, root),
    });
    bindTreeMenu(rootNode, (x, y) => showSimpleMenu(x, y, [
      { ico: 'sparkle', label: '目录颜色…', act: 'dircolor:' + root },
      { ico: 'refresh', label: '刷新', act: 'dirrefresh:' + root },
      { ico: 'explorer', label: '在文件管理器中打开', act: 'opendir:' + root },
    ], (act) => {
      if (act && act.indexOf('dirrefresh:') === 0) { delete state.dirCache[dirKey(root)]; renderDirTree(); }
      else if (act && act.indexOf('opendir:') === 0) call('openInExplorer', act.slice(8));
      else if (act && act.indexOf('dircolor:') === 0) showDirColorMenu(x, y, act.slice(9));
    }));
    if (isRootCurrent) rootNode.classList.add('reveal-current');
    host.appendChild(rootNode);

    if (state.dirExpanded[dirKey(root)]) {
      await drawDirChildren(host, root, 1, current, token);
    }
    if (token !== _dirRenderToken) return;   // 渲染已被更新的请求取代
    // 自动把「当前目录」滚到树视口上 1/3 附近，仅聚焦不抢键盘焦点
    revealTreeTarget($('.reveal-current', host));
  }

  async function drawDirChildren(host, parentPath, depth, revealPath, token) {
    const dirs = await loadDirChildren(parentPath);
    if (token !== undefined && token !== _dirRenderToken) return;
    const revealSeg = revealPath && norm(revealPath).indexOf(norm(parentPath) + '/') === 0
      ? pathParts(revealPath)[pathParts(parentPath).length] : '';
    for (const d of dirs) {
      const childPath = joinPath(parentPath, d.name);
      const ck = dirKey(childPath);
      const isReveal = revealSeg && norm(d.name) === norm(revealSeg);
      // 只有「当前目录的父级」展开；当前目录自身不展开，但要标记为选中并可聚焦
      const expanded = !!state.dirExpanded[ck] || !!isReveal;
      const isCurrent = revealPath && norm(childPath) === norm(revealPath);
      const node = mkTreeNode({
        label: d.name, icon: expanded ? 'explorer' : 'folder', depth,
        color: getDirColor(childPath),
        expanded, active: !!isCurrent,
        onToggle: () => {
          state.dirExpanded[ck] = !state.dirExpanded[ck];
          renderDirTree(); scheduleUiSave();
        },
        onClick: () => navigate(state.active, childPath),
      });
      if (isCurrent) node.classList.add('reveal-current');
      bindTreeMenu(node, (x, y) => showSimpleMenu(x, y, [
        { ico: 'explorer', label: '打开', act: 'nav:' + childPath },
        { ico: 'sparkle', label: '目录颜色…', act: 'dircolor:' + childPath },
        { ico: 'refresh', label: '刷新', act: 'dirrefresh:' + childPath },
        { ico: 'explorer', label: '在文件管理器中打开', act: 'opendir:' + childPath },
      ], (act) => {
        if (act && act.indexOf('dirrefresh:') === 0) { delete state.dirCache[dirKey(act.slice(11))]; renderDirTree(); }
        else if (act && act.indexOf('opendir:') === 0) call('openInExplorer', act.slice(8));
        else if (act && act.indexOf('dircolor:') === 0) showDirColorMenu(x, y, act.slice(9));
        else if (act && act.indexOf('nav:') === 0) navigate(state.active, act.slice(4));
      }));
      host.appendChild(node);
      if (token !== undefined && token !== _dirRenderToken) return;
      if (expanded && depth < 12) await drawDirChildren(host, childPath, depth + 1, revealPath, token);
    }
  }

  function refreshDirTreeForPath() {
    if (state.sidebarView !== 'dir') return;
    // 自动展开到当前路径：把从根到当前路径的祖先加入展开集
    const current = cur(state.active).path || '';
    const root = pathRoot(current);
    state.dirExpanded[dirKey(root)] = true;
    const nc = norm(current), nr = norm(root);
    if (nc !== nr && nc.indexOf(nr + '/') === 0) {
      const segs = current.replace(/\\/g, '/').slice(nr.length).split('/').filter(Boolean);
      let acc = root;
      // 只展开到当前目录的父级（当前目录自身不必展开）
      for (let i = 0; i < segs.length - 1 && i < 12; i++) {
        acc = joinPath(acc, segs[i]);
        state.dirExpanded[dirKey(acc)] = true;
      }
    }
    scheduleUiSave();
    renderDirTree();
  }

  /* ---------- 收藏树（收藏集/智能文件夹/最近文档/链接/标签） ---------- */
  // 统一色板：所有标签/目录/收藏/Tab 颜色入口共用，避免同一颜色在不同入口取到不同值。
  // 采用 Apple 系统色，默认灰与 --text-3 (#8e8e93) 等值。
  const APPLE_SWATCHES = [
    ['灰', '#8e8e93'], ['红', '#ff453a'], ['橙', '#ff9f0a'], ['黄', '#ffd60a'],
    ['绿', '#30d158'], ['青', '#40c8e0'], ['蓝', '#007aff'], ['紫', '#bf5af2'], ['粉', '#ff375f'],
  ];
  const APPLE_COLOR_VALUES = APPLE_SWATCHES.map(c => c[1]);
  // 条目扩展元数据：名称之外的 描述/颜色/智能条件组
  const META_COLORS = APPLE_SWATCHES;
  function itemMetaKey(kind, id) {
    const map = { favset: 'favSets', smart: 'smart', link: 'link', tag: 'tag', fav: 'favorite' };
    return (map[kind] || kind) + ':' + id;
  }
  function getMeta(kind, id) {
    return (state.data.itemMeta || {})[itemMetaKey(kind, id)] || {};
  }
  async function setMeta(kind, id, meta) {
    await call('setItemMeta', itemMetaKey(kind, id), JSON.stringify(meta || {}));
  }

  // hover 信息卡：描述/颜色/范围/网址/路径/条件摘要
  function metaRowsHtml(kind, data, meta) {
    const swatch = meta.color
      ? `<span class="tip-swatch" style="background:${esc(meta.color)}"></span>${esc(meta.color)}` : '默认';
    let rows = [];
    if (kind === 'favset') {
      rows = [['类型', '收藏集'], ['层级', data.parent ? esc(data.parent) + ' / ' + esc(data.name) : '根级'],
              ['颜色', swatch], ['包含', (data.count || 0) + ' 项']];
    } else if (kind === 'smart') {
      const g = meta.groups || [];
      const n = g.reduce((a, x) => a + ((x.rows || []).length), 0);
      rows = [['类型', '智能文件夹'], ['范围', esc(data.scope || '—')], ['颜色', swatch],
              ['条件', g.length + ' 组 / ' + n + ' 条']];
    } else if (kind === 'link') {
      rows = [['类型', '链接'], ['网址', esc(data.url || '')], ['分组', esc(data.group || '未分组')], ['颜色', swatch]];
    } else if (kind === 'tag') {
      rows = [['类型', '标签'], ['颜色', swatch], ['文件', (data.count || 0) + ' 项']];
    } else {
      rows = [['类型', '最近文档'], ['路径', esc(data.path || '')], ['打开', esc(data.at || '')]];
    }
    if (meta.created) rows.push(['创建', esc(meta.created)]);
    return rows;
  }
  function showTreeTip(kind, data, meta, e) {
    const tip = $('#treeTip'); if (!tip) return;
    const name = data.name || fileName(data.path || '');
    let html = `<div class="tt"><span class="tip-swatch" style="background:${esc(meta.color || 'var(--text-3)')}"></span>${esc(name)}</div>`;
    html += `<div class="td">${meta.desc ? esc(meta.desc) : '<span style="color:var(--text-3)">暂无描述</span>'}</div>`;
    html += '<div class="tm">' + metaRowsHtml(kind, data, meta).map(r =>
      `<span class="k">${r[0]}</span><span class="v">${r[1]}</span>`).join('') + '</div>';
    if (kind === 'smart') {
      const q = smartQuery(meta);
      if (q) html += `<div class="tq">${esc(q)}</div>`;
    }
    tip.innerHTML = html; tip.classList.add('show'); moveTreeTip(e);
  }
  function moveTreeTip(e) {
    const tip = $('#treeTip'); if (!tip || !tip.classList.contains('show')) return;
    const z = uiZoom();
    // 全部在视口坐标空间计算：clientX/Y 与 innerWidth/Height 同系，
    // 浮层渲染尺寸 = offsetWidth * z。最终写入 fixed 的 left/top 除以 z。
    let x = e.clientX + 16, y = e.clientY + 14;
    const w = tip.offsetWidth * z, h = tip.offsetHeight * z;
    if (x + w > window.innerWidth - 12) x = e.clientX - w - 14;
    if (y + h > window.innerHeight - 12) y = window.innerHeight - h - 12;
    if (y < 8) y = 8;
    tip.style.left = (x / z) + 'px'; tip.style.top = (y / z) + 'px';
  }
  function hideTreeTip() { const t = $('#treeTip'); if (t) t.classList.remove('show'); }
  function bindTreeTip(node, kind, data, meta) {
    node.addEventListener('mouseenter', (e) => showTreeTip(kind, data, meta, e));
    node.addEventListener('mousemove', moveTreeTip);
    node.addEventListener('mouseleave', hideTreeTip);
  }

  function updateSectionCounts() {
    const counts = {
      favsets: visibleFavorites().length + Object.keys(state.data.favSets || {}).length,
      smarts: (state.data.smarts || []).length,
      recent: (state.data.recentFiles || []).length,
      links: (state.data.links || []).length,
      tags: (state.data.tags || []).length,
    };
    Object.keys(counts).forEach((k) => {
      const el = $(`[data-sec-count="${k}"]`); if (el) el.textContent = counts[k] || '';
    });
  }

  // 侧栏过滤：名称/描述/路径/分组任一命中即显示；空查询返回全部。
  function sidebarQuery() {
    return String(state.sidebarFilter || '').trim().toLowerCase();
  }
  // 父节点默认展开；只有用户显式收起（false）时才折叠，搜索命中时强制展开。
  function treeExpanded(key, force) {
    return !!force || state.treeExpanded[key] !== false;
  }
  // 每个 tab 的过滤条件/递归开关也随 pane 一起落盘，重启后原样恢复。
  function saveUiState() {
    fire('setUiPref', 'treeExpanded', JSON.stringify(state.treeExpanded));
    fire('setUiPref', 'dirExpanded', JSON.stringify(state.dirExpanded));
    fire('setUiPref', 'sectionCollapsed', JSON.stringify(state.sectionCollapsed));
    fire('setUiPref', 'sidebarFilter', state.sidebarFilter || '');
    fire('setUiPref', 'layout', state.layout);
    fire('setUiPref', 'singleSide', state.singleSide);
  }
  let _uiSaveTimer = null;
  function scheduleUiSave() {
    clearTimeout(_uiSaveTimer);
    _uiSaveTimer = setTimeout(saveUiState, 180);
  }
  function collectSectionCollapsed() {
    const out = {};
    $$('[data-tree-label]').forEach((el) => {
      out[el.getAttribute('data-tree-label')] = el.classList.contains('collapsed');
    });
    state.sectionCollapsed = out;
  }
  function applySectionCollapsed() {
    $$('[data-tree-label]').forEach((el) => {
      const key = el.getAttribute('data-tree-label');
      const collapsed = !!state.sectionCollapsed[key];
      el.classList.toggle('collapsed', collapsed);
      const box = $(`[data-tree="${key}"] .tree-box`);
      if (box) box.classList.toggle('collapsed', collapsed);
      const sec = el.closest('.sidebar-section');
      if (sec) sec.classList.toggle('collapsed', collapsed);
    });
  }
  let splitTabRepaintQueued = false;
  function applySplitRatio() {
    const panes = $('#panes');
    const left = $('.pane[data-side="0"]'), right = $('.pane[data-side="1"]');
    if (!panes || !left || !right) return;
    const ratio = Math.max(.22, Math.min(.78, Number(state.splitRatio) || .5));
    left.style.flex = `0 0 ${ratio * 100}%`;
    right.style.flex = '1 1 0';
    // 标签宽度由 bar.clientWidth 计算；flex 改宽后必须重算，否则拖 splitter 后标签溢出/留白。
    // 用 rAF 等布局生效，并节流避免拖拽时重复排队。
    if (!splitTabRepaintQueued) {
      splitTabRepaintQueued = true;
      requestAnimationFrame(() => {
        splitTabRepaintQueued = false;
        // 宽度动画期间冻结窄栏列切换与标签栏重排，避免动画中途列/标签突然跳变；
        // 终态由 cancelLayoutWidthAnim(true) 一次提交。
        if (!isLayoutAnimating()) {
          [left, right].forEach(p => p.classList.toggle('narrow', p.clientWidth > 0 && p.clientWidth < 420));
          renderAllTabBars();
        }
      });
    }
  }
  // Apple 皮肤流体动效：仅 data-skin=apple 且未开启减弱动态时启用，可随时打断。
  function appleMotionEnabled() {
    return document.documentElement.getAttribute('data-skin') === 'apple' &&
           !window.matchMedia('(prefers-reduced-motion: reduce)').matches &&
           typeof Element.prototype.animate === 'function';
  }
  const LAYOUT_FLEX_ITEMS = ['.pane[data-side="0"]', '.splitter', '.pane[data-side="1"]', '#infoPane'];
  function captureLayoutWidths() {
    const out = {};
    LAYOUT_FLEX_ITEMS.forEach((sel) => {
      const el = $(sel);
      out[sel] = el ? el.getBoundingClientRect().width : 0;
    });
    return out;
  }
  let layoutAnim = null;
  function isLayoutAnimating() { return !!layoutAnim; }
  // 取消进行中的宽度动画并立刻提交终态；commit=true 时按终态重算标签栏与激活胶囊。
  function cancelLayoutWidthAnim(commit) {
    if (!layoutAnim) return;
    const anim = layoutAnim;
    clearTimeout(anim.timer);
    cancelAnimationFrame(anim.raf);
    layoutAnim = null;
    // 动画结束/打断：把 tab 的过渡像素宽还原为响应式百分比，窗口后续缩放仍自适应
    [0, 1].forEach((i) => {
      const bar = $('[data-role="tabbar"]', $(`.pane[data-side="${i}"]`));
      if (!bar) return;
      const { tabBasis } = tabBarMetrics(bar.clientWidth, $$('.tab', bar).length);
      $$('.tab', bar).forEach((el) => { el.style.flexBasis = tabBasis; });
    });
    LAYOUT_FLEX_ITEMS.forEach((sel) => {
      const el = $(sel);
      if (!el) return;
      ['flex', 'transition', 'overflow', 'opacity', 'display', 'margin-right'].forEach((k) => el.style.removeProperty(k));
    });
    // 恢复 applySplitRatio 的分栏比例：否则清除行内 flex 后两栏会弹回 CSS 默认等宽，
    // 单栏→双栏结束时出现「闪回初始」以及右栏 tab/胶囊二次跳变。
    const splitLeft = $('.pane[data-side="0"]'), splitRight = $('.pane[data-side="1"]');
    if (splitLeft && splitRight) {
      const ratio = Math.max(.22, Math.min(.78, Number(state.splitRatio) || .5));
      splitLeft.style.flex = `0 0 ${ratio * 100}%`;
      splitRight.style.flex = '1 1 0';
    }
    const panes = $('#panes');
    if (panes) panes.classList.remove('layout-animating');
    if (commit) {
      ['.pane[data-side="0"]', '.pane[data-side="1"]'].forEach((sel) => {
        const p = $(sel);
        if (p) p.classList.toggle('narrow', p.clientWidth > 0 && p.clientWidth < 420);
      });
      // 终态标签栏在动画起点已按终态宽度定好，这里只做亚像素几何对齐，不重建 DOM。
      positionTabIndicator(0);
      positionTabIndicator(1);
    }
  }
  // 单双栏切换的滑动收展：三栏片段按旧/新宽度插值，信息栏保持完整宽度以负 margin-right 滑出/滑入。
  // （若把信息栏 flex-basis 压到 0，其 16px 左右 padding + 1px 边框会卡出 33px 底宽，
  //   导致 #panes 少 33px、左右栏溢出并在动画结束时闪一下。）
  // 动画起点按终态栏宽一次定好 perRow / flexBasis，随后 tab 宽度随栏宽连续缩放；
  // 全程只做亚像素胶囊跟随，不逐帧重算换行，避免多 tab 时反复跳变闪动。
  function animateLayoutWidths(before) {
    if (!appleMotionEnabled() || !before) return;
    cancelLayoutWidthAnim(false); // 先清上一次残留行内样式，量到真实终态宽度再起新动画
    const panesEl = $('#panes');
    const infoEl = $('#infoPane');
    const items = [];
    LAYOUT_FLEX_ITEMS.forEach((sel) => {
      if (sel === '#infoPane') return;
      const el = $(sel);
      if (el) items.push({ el, from: before[sel] || 0, to: el.getBoundingClientRect().width });
    });
    const active = items.filter((it) => Math.abs(it.from - it.to) >= 1);
    const infoFrom = before['#infoPane'] || 0;
    const infoTo = infoEl ? infoEl.getBoundingClientRect().width : 0;
    const infoChanged = !!(infoEl && Math.abs(infoFrom - infoTo) >= 1);
    if (!active.length && !infoChanged) return;
    const anim = { timer: null, raf: 0 };
    layoutAnim = anim;
    if (panesEl) panesEl.classList.add('layout-animating');
    active.forEach((it) => {
      const wasVisible = it.from > 1, isVisible = it.to > 1;
      it.el.style.transition = 'none';
      it.el.style.display = it.el.classList.contains('pane') ? 'flex' : 'block';
      it.el.style.overflow = 'hidden';
      it.el.style.opacity = isVisible ? (wasVisible ? '1' : '0') : '1';
      it.el.style.setProperty('flex', `0 0 ${it.from}px`, 'important');
    });
    const infoFull = infoTo > 1 ? infoTo : (infoFrom > 1 ? infoFrom : 0);
    if (infoChanged) {
      infoEl.style.transition = 'none';
      infoEl.style.display = 'block';
      infoEl.style.overflow = 'hidden';
      infoEl.style.setProperty('flex', `0 0 ${infoFull}px`, 'important');
      infoEl.style.marginRight = `-${Math.max(0, infoFull - infoFrom)}px`;
      infoEl.style.opacity = infoFrom > 1 ? '1' : '0';
    }
    void panesEl.offsetWidth; // 强制起始宽度生效
    // 按终态栏宽一次定好 tab 行数与 flexBasis；动画中百分比随栏宽连续缩放，不再逐帧重排。
    [0, 1].forEach((i) => {
      const it = items.find((x) => x.el === $(`.pane[data-side="${i}"]`));
      if (it && it.to > 1) updateTabBarLayout(i, it.to);
    });
    active.forEach((it) => {
      it.el.style.transition = 'flex 300ms var(--spring), opacity 220ms var(--spring)';
      it.el.style.setProperty('flex', `0 0 ${it.to}px`, 'important');
      if (it.to <= 1) it.el.style.opacity = '0';
      else if (it.from <= 1) it.el.style.opacity = '1';
    });
    if (infoChanged) {
      infoEl.style.transition = 'margin-right 300ms var(--spring), opacity 220ms var(--spring)';
      infoEl.style.marginRight = `-${Math.max(0, infoFull - infoTo)}px`;
      infoEl.style.opacity = infoTo > 1 ? '1' : '0';
    }
    positionTabIndicator(0);
    positionTabIndicator(1);
    const track = () => {
      if (layoutAnim !== anim) return;
      positionTabIndicator(0);
      positionTabIndicator(1);
      anim.raf = requestAnimationFrame(track);
    };
    anim.raf = requestAnimationFrame(track);
    anim.timer = setTimeout(() => {
      if (layoutAnim !== anim) return;
      cancelLayoutWidthAnim(true);
    }, 320);
  }
  // 交换两栏：新内容从来源方向柔和滑入，消除瞬切顿挫。
  function pulseSwapMotion() {
    if (!appleMotionEnabled()) return;
    [0, 1].forEach((i) => {
      const pane = $(`.pane[data-side="${i}"]`);
      if (!pane) return;
      pane.classList.remove('apple-swap-left', 'apple-swap-right');
      void pane.offsetWidth;
      pane.classList.add(i === 0 ? 'apple-swap-right' : 'apple-swap-left');
    });
  }
  // 单双栏：只切可见性，非显示栏标签与状态完整保留；单栏时工具栏作用于当前显示的栏。
  function applyLayout() {
    const panes = $('#panes');
    if (panes) {
      panes.dataset.layout = state.layout;
      panes.dataset.singleSide = String(state.singleSide);
    }
    const ws = $('#workspace');
    if (ws) ws.classList.toggle('single-layout', state.layout === 'single');
    updateDisk();   // 单栏磁盘条为单行仪表，双栏恢复两行显示
    $$('.layout-seg-btn').forEach((b) => {
      const on = b.dataset.layout === state.layout;
      b.classList.toggle('active', on);
      b.setAttribute('aria-pressed', on ? 'true' : 'false');
    });
    const seg = $('.layout-seg');
    if (seg) seg.dataset.active = state.layout;
    if (state.layout === 'single' && state.active !== state.singleSide) state.active = state.singleSide;
    renderInfoPane();
  }
  function setLayout(mode) {
    const next = mode === 'single' ? 'single' : 'dual';
    if (state.layout === next) return;
    const before = captureLayoutWidths();
    state.layout = next;
    applyLayout();
    applySplitRatio();
    animateLayoutWidths(before);
    if (next === 'single') setActive(state.singleSide);
    else refreshPane(1, true);
    scheduleUiSave();
  }
  // 重绘一栏当前标签的内容：虚拟标签走聚合视图，普通目录走 refreshPane。
  // 交换两栏后两栏的 tab 都换了，必须逐栏按新 tab 重绘；只调 refreshPane 会在
  // 虚拟标签上提前 return（保留对方残留 DOM），表现为「交换后两边内容一样」。
  async function repaintPane(idx) {
    const t = cur(idx);
    if (!t) return;
    if (t.virtual) {
      if (t.virtualStale) {
        await hydrateViewEntries(t.virtual, t);
        t.virtualStale = false;
      }
      t.dirStale = false;
      renderVirtual(idx);
    } else {
      await refreshPane(idx);
      t.dirStale = false;
    }
  }
  // 交换两栏：单栏时切换显示的左/右栏；双栏时交换两栏的 tabs/activeTab（内容对调）。
  function swapPanes() {
    const before = captureLayoutWidths();
    let done;
    if (state.layout === 'single') {
      state.singleSide = state.singleSide === 0 ? 1 : 0;
      applyLayout();
      animateLayoutWidths(before);
      setActive(state.singleSide);
      done = repaintPane(state.singleSide);
    } else {
      const a = state.panes[0], b = state.panes[1];
      state.panes[0] = b; state.panes[1] = a;
      const idx = state.active;
      renderAllTabBars();
      done = Promise.all([repaintPane(0), repaintPane(1)]).then(() => setActive(idx));
    }
    Promise.resolve(done).catch(() => {}).then(() => pulseSwapMotion());
    scheduleUiSave();
    toast(state.layout === 'single'
      ? ('单栏显示' + (state.singleSide === 0 ? '左栏' : '右栏'))
      : '已交换两栏', 'info');
  }
  function renderSidebarTrees() {
    // 快捷入口是只读系统分组，同样跟随侧栏搜索过滤。
    renderPlaces(state.places);
    // 与 index.html 分区顺序一致：收藏集 / 智能文件夹 / 标签 / 链接 / 最近文档
    renderFavTree();
    renderSmartTree();
    renderTagTree();
    renderLinkTree();
    renderRecentTree();
    updateSectionCounts();
    bindTreeLabels();
  }

  function bindTreeLabels() {
    $$('[data-tree-label]').forEach((el) => {
      el.onclick = (e) => {
        if (e.target.closest('.sec-add')) return;
        const key = el.getAttribute('data-tree-label');
        // 最近文档已改为聚合文件夹入口：整行点击打开聚合视图 tab，不再折叠列表。
        if (key === 'recent') {
          $$('.recent-aggregate').forEach(x => x.classList.remove('active'));
          el.classList.add('active');
          openRecentView();
          return;
        }
        el.classList.toggle('collapsed');
        const box = $(`[data-tree="${key}"] .tree-box`);
        if (box) box.classList.toggle('collapsed');
        const sec = el.closest('.sidebar-section');
        if (sec) sec.classList.toggle('collapsed', el.classList.contains('collapsed'));
        collectSectionCollapsed(); scheduleUiSave();
      };
    });
    // 分区“＋/✕”按钮
    $$('[data-tree-add]').forEach((b) => {
      b.onclick = (e) => {
        e.stopPropagation();
        const kind = b.getAttribute('data-tree-add');
        const r = b.getBoundingClientRect();
        if (kind === 'favset') promptNewFavSet();
        else if (kind === 'smart') promptNewSmart();
        else if (kind === 'link') promptNewLink();
        else if (kind === 'tag') promptNewTag();
        else if (kind === 'recentclear') call('clearRecent').then(() => toast('已清空最近文档'));
      };
    });
  }

  function renderFavTree() {
    const host = $('#favTree'); if (!host) return;
    host.innerHTML = '';
    const q = sidebarQuery();
    const visiblePaths = []; // 已展开可见的收藏集子项，按需补查类型（缓存命中不再 stat）
    visibleFavorites().filter((f) => treeMatch(q, f.name, f.path)).forEach((f) => {
      const meta = getMeta('fav', f.path);
      // 系统内置入口（桌面/下载/文档/…）只读：不显示编辑按钮，右键只给「打开」。
      const builtin = isBuiltinFavorite(f);
      const n = mkTreeNode({ label: f.name, color: meta.color, icon: 'star', path: f.path, depth: 0,
        onEdit: builtin ? null : () => openItemEditor('fav', f.path, { path: f.path, name: f.name }, meta),
        editSlot: builtin,
        onClick: () => activateStoredPath(f.path, true) });
      if (builtin) n.classList.add('builtin-place');
      bindTreeTip(n, 'favset', { name: f.name, path: f.path, count: 1 }, meta);
      if (builtin) {
        bindTreeMenu(n, (x, y) => showSimpleMenu(x, y,
          [{ ico: 'folder', label: '打开', act: 'nav:' + f.path }],
          (act) => simpleMenuAction(act)));
      } else {
        bindTreeMenu(n, (x, y) => showFavNodeMenu(x, y, f));
      }
      host.appendChild(n);
    });
    // 收藏集：名称含 / 表示层级（如「收藏集1/coby1」是「收藏集1」的子节点）。
    // 按 / 拆成森林，父子同树；折叠 key 仍用完整集合名，兼容既有展开状态。
    // 图标：集合用专属 favset（层叠符号），目录子项用 folder，普通文件按扩展名取语义图标。
    const sets = state.data.favSets || {};
    const names = Object.keys(sets).sort((a, b) => a.localeCompare(b));
    const roots = {}, allNodes = {};
    names.forEach((name) => {
      const parts = String(name).split('/').map(s => s.trim()).filter(Boolean);
      let cur = roots, full = '';
      parts.forEach((seg) => {
        full = full ? full + '/' + seg : seg;
        if (!cur[seg]) {
          const nd = { _seg: seg, _full: full, _children: {}, _paths: [] };
          cur[seg] = nd; allNodes[full] = nd;
        }
        cur = cur[seg]._children;
      });
    });
    names.forEach((name) => { if (allNodes[name]) allNodes[name]._paths = sets[name] || []; });

    const subtreeMatches = (nd) => {
      if (!q) return true;
      if (treeMatch(q, nd._seg, getMeta('favset', nd._full).desc)) return true;
      if ((nd._paths || []).some(p => treeMatch(q, displayName(p, state.data.links), p))) return true;
      return Object.keys(nd._children).some(k => subtreeMatches(nd._children[k]));
    };
    // afterCount：同一兄弟层之后还有几个同级项，决定末子竖线是否收口。
    const drawSets = (map, depth, lastFlags, parentKey, afterCount) => {
      const segs = Object.keys(map).sort((a, b) => a.localeCompare(b))
        .filter(seg => subtreeMatches(map[seg]));
      segs.forEach((seg, si) => {
        const nd = map[seg], full = nd._full;
        const meta = getMeta('favset', full);
        const allPaths = nd._paths || [];
        const paths = q ? allPaths.filter(p => treeMatch(q, displayName(p, state.data.links), p)) : allPaths;
        const key = 'set:' + full;
        const flags = (lastFlags || []).concat([si === segs.length - 1 && !afterCount]);
        const hasKids = Object.keys(nd._children).length > 0;
        const hasPaths = paths.length > 0;
        const expanded = treeExpanded(key, q);
        const isReal = !!allNodes[full];
        const node = mkTreeNode({
          label: seg, color: meta.color, icon: 'favset', depth,
          className: 'tree-group' + (depth === 0 ? ' tree-group-root' : ''),
          count: allPaths.length || undefined,
          guides: depth ? guideGeom(depth, flags) : null,
          chevronSlot: true, tkey: key, tparent: parentKey || '',
          expanded: (hasKids || hasPaths) ? expanded : undefined,
          onToggle: (hasKids || hasPaths) ? () => { state.treeExpanded[key] = !expanded; renderFavTree(); scheduleUiSave(); } : null,
          onEdit: isReal ? () => openItemEditor('favset', full, { name: full, count: allPaths.length, parent: meta.parent || '' }, meta) : null,
          onClick: () => openFavSetView(full, allPaths),
        });
        bindTreeTip(node, 'favset', { name: full, parent: meta.parent || '', count: allPaths.length }, meta);
        bindTreeMenu(node, (x, y) => showFavSetMenu(x, y, full, allPaths));
        bindTreeDrop(node, (dropped) => {
          Promise.all(dropped.map(p => call('addToSet', full, p))).then(() => toast(`已加入收藏集「${full}」`));
        });
        host.appendChild(node);
        if (expanded) {
          const pathCount = hasPaths ? paths.length : 0;
          if (hasKids) drawSets(nd._children, depth + 1, flags, key, pathCount);
          if (hasPaths) paths.forEach((p, pi) => {
            const vLink = linkFromPath(p, state.data.links);
            const kind = state.pathKinds[norm(p)];
            const missing = kind && kind.exists === false;
            const icon = vLink || missing ? 'link' : (kind && kind.isDir ? 'folder' : treeFileIconName(fileName(p)));
            const child = mkTreeNode({ label: displayName(p, state.data.links), icon, path: p, depth: depth + 1,
              ghost: !!missing,
              chevronSlot: true, tkey: key + '/' + p, tparent: key,
              guides: guideGeom(depth + 1, flags.concat([pi === pathCount - 1])),
              onClick: () => activateStoredPath(p, false) });
            bindTreeMenu(child, (x, y) => showSetItemMenu(x, y, full, p));
            host.appendChild(child);
            visiblePaths.push(p);
          });
        }
      });
    };
    drawSets(roots, 0, [], '', 0);
    if (visiblePaths.length) {
      // 首次看到新路径时异步补一次 stat；拿到 isDir 后仅重绘一次，后续命中缓存不再查询。
      ensurePathKinds(visiblePaths).then((changed) => { if (changed) renderFavTree(); });
    }
    if (!host.children.length) host.innerHTML = emptyHint(q ? '没有匹配的收藏' : '右键或点 ＋ 新建收藏集');
  }

  function renderSmartTree() {
    const host = $('#smartTree'); if (!host) return;
    host.innerHTML = '';
    const q = sidebarQuery();
    const drawLeaf = (s, depth, lastFlags, parentKey) => {
      const meta = getMeta('smart', s.id);
      const key = 'smart:' + s.id;
      const n = mkTreeNode({ label: s.name, color: meta.color, icon: 'sparkle', depth,
        guides: depth ? guideGeom(depth, lastFlags || []) : null,
        chevronSlot: true, tkey: key, tparent: parentKey || '',
        onEdit: () => openItemEditor('smart', s.id, s, meta),
        onClick: () => openSmartView(s) });
      bindTreeTip(n, 'smart', { name: s.name, scope: s.scope }, meta);
      bindTreeMenu(n, (x, y) => showSmartMenu(x, y, s));
      host.appendChild(n);
    };
    const smarts = (state.data.smarts || []).filter((s) => {
      const meta = getMeta('smart', s.id);
      return treeMatch(q, s.name, s.query, s.scope, s.group, meta.group, meta.desc);
    });
    const grouped = smarts.filter(s => s.group || getMeta('smart', s.id).group);
    if (grouped.length) {
      drawGroupedItems(smarts.map(s => Object.assign({}, s, {
        group: s.group || getMeta('smart', s.id).group || '' })), s => s.group,
        drawLeaf, host, 'smartgrp');
    } else smarts.forEach(s => drawLeaf(s, 0));
    if (!host.children.length) host.innerHTML = emptyHint(q ? '没有匹配的智能文件夹' : '点 ＋ 新建智能文件夹');
  }

  function renderRecentTree() {
    const host = $('#recentTree'); if (!host) return;
    host.innerHTML = '';
    const q = sidebarQuery();
    const items = (state.data.recentFiles || []).slice().reverse()
      .filter((f) => treeMatch(q, f.path, fileName(f.path))).slice(0, 30);
    items.forEach((f) => {
      const n = mkTreeNode({ label: fileName(f.path), icon: 'clock', path: f.path, depth: 0,
        count: '', ghost: !fsExists(f.path), onClick: () => {
          if (state.data.recentFiles.some(x => norm(x.path) === norm(f.path))) openPathSmart(f.path);
        } });
      bindTreeTip(n, 'recent', { path: f.path, at: f.at ? new Date(f.at * 1000).toLocaleString('zh-CN') : '' }, {});
      bindTreeMenu(n, (x, y) => showRecentMenu(x, y, f));
      host.appendChild(n);
    });
    if (!host.children.length) host.innerHTML = emptyHint(q ? '没有匹配的记录' : '打开过的文件会出现在这里');
  }

  // 按 group 字段构建层级树（分组名用 / 表示层级）。
  // 分组节点只有子分组时也要能折叠：只要含直属条目或子分组，就显示展开箭头。
  function drawGroupedItems(items, getGroup, drawLeaf, host, keyPrefix, opts) {
    opts = opts || {};
    host.innerHTML = '';
    const q = sidebarQuery();
    const roots = {};
    items.forEach((item) => {
      const parts = String(getGroup(item) || '').split('/').map(s => s.trim()).filter(Boolean);
      let curMap = roots, node = null;
      parts.forEach((seg) => {
        curMap[seg] = curMap[seg] || { _children: {} };
        node = curMap[seg];
        curMap = node._children;
      });
      if (!node) node = roots['(未分组)'] = roots['(未分组)'] || { _children: {} };
      (node._items = node._items || []).push(item);
    });
    const countItems = (node) =>
      (node._items || []).length + Object.values(node._children || {}).reduce((a, x) => a + countItems(x), 0);
    const redraw = () => drawGroupedItems(items, getGroup, drawLeaf, host, keyPrefix, opts);
    const draw = (map, depth, prefix, lastFlags, parentKey) => {
      const segs = Object.keys(map).sort((a, b) => a.localeCompare(b));
      segs.forEach((seg, si) => {
        const node = map[seg];
        const full = prefix ? prefix + '/' + seg : seg;
        const key = keyPrefix + ':' + full;
        const flags = (lastFlags || []).concat([si === segs.length - 1]);
        const total = countItems(node);
        const hasKids = total > 0;
        const expanded = treeExpanded(key, q);
        const toggle = () => { state.treeExpanded[key] = !expanded; redraw(); scheduleUiSave(); };
        const n = mkTreeNode({
          label: seg, icon: 'folder', depth,
          className: 'tree-group' + (depth === 0 ? ' tree-group-root' : ''),
          count: total,
          // 末子收口按「当前节点是否是兄弟中的最后一个」判断（flags 含自身位），
          // 不能用父级 lastFlags，否则末子竖线会越过最后一个子项继续往下画。
          guides: depth ? guideGeom(depth, flags) : null,
          chevronSlot: true, tkey: key, tparent: parentKey || '',
          expanded: hasKids ? expanded : undefined,
          editSlot: true,   // 与其他树的 .tn-edit 占位对齐：分组计数右端一致
          onToggle: hasKids ? toggle : null,
          onClick: opts.groupClick ? (() => opts.groupClick(full, total)) : (hasKids ? toggle : null),
        });
        // 链接分区：组即「虚拟目录」，点击直接打开该组的链接文件列表
        if (opts.groupMenu) bindTreeMenu(n, (x, y) => opts.groupMenu(x, y, full, total));
        if (opts.groupDrop) bindLinkGroupDrop(n, full);
        host.appendChild(n);
        if (hasKids && expanded) {
          draw(node._children, depth + 1, full, flags, key);
          // linksOnly：最底层的链接不在侧栏列出，改在组对应的虚拟目录里显示
          if (!opts.linksOnly) {
            const leafArr = node._items || [];
            leafArr.forEach((item, li) => drawLeaf(item, depth + 1, flags.concat([li === leafArr.length - 1]), key));
          }
        }
      });
    };
    draw(roots, 0, '', [], '');
  }

  function renderLinkTree() {
    const host = $('#linkTree'); if (!host) return;
    host.innerHTML = '';
    const q = sidebarQuery();
    // 链接侧栏只显示组/目录层级；具体链接作为「虚拟链接文件」放在组的虚拟目录里。
    // 未分组的链接统一收进「未分组」虚拟目录，避免无处可点。
    const drawLeaf = () => {};
    const links = (state.data.links || []).filter((l) => {
      const meta = getMeta('link', l.id);
      return treeMatch(q, l.name, l.url, l.note, l.group, meta.group, meta.desc);
    });
    const items = links.map(l => Object.assign({}, l, { group: l.group || '未分组' }));
    if (items.length) {
      drawGroupedItems(items, l => l.group, drawLeaf, host, 'linkgrp', {
        linksOnly: true,
        groupClick: (full) => openLinkGroupView(full),
        groupMenu: (x, y, full, count) => showLinkGroupMenu(x, y, full, count),
        groupDrop: true,
      });
    }
    if (!host.children.length) host.innerHTML = emptyHint(q ? '没有匹配的链接' : '点 ＋ 新建链接，或拖网址到这里');
  }

  // 链接组 = 虚拟目录：里面是该组（含子组）的链接，以虚拟链接文件呈现
  function linksInGroup(group) {
    const g = String(group || '');
    return (state.data.links || []).filter(l => {
      const lg = String(l.group || '未分组');
      if (g === '未分组') return !l.group;
      return lg === g || lg.indexOf(g + '/') === 0;
    });
  }
  async function openLinkGroupView(group) {
    const meta = getMeta('linkgrp', group);
    const entries = linksInGroup(group).map(l => ({
      path: 'filemap://link/' + l.id, name: l.name || l.url,
      isLink: true, sizeText: '', mtimeText: l.created || '', url: l.url, link: l, exists: true,
    }));
    const view = { kind: 'linkgrp', name: group, id: 'group:' + group,
                   color: meta.color || '', group: group, entries };
    await openVirtualTab(view);
  }
  function showLinkGroupMenu(x, y, group, count) {
    showTreeMenu(x, y, [
      { label: `打开「${group}」虚拟目录`, act: `linkgroup:${group}` },
      { label: `在此组新建链接…`, act: `linkgroupnew:${group}` },
      { sep: true },
      { label: `打开组内全部链接（系统默认）`, act: `linkgroupall:${group}` },
    ]);
  }

  function renderTagTree() {
    const host = $('#tagTree'); if (!host) return;
    host.innerHTML = '';
    const q = sidebarQuery();
    const tags = (state.data.tags || []).filter((t) => {
      const meta = getMeta('tag', t.name);
      const def = state.data.tagDefs[t.name] || {};
      return treeMatch(q, t.name, meta.desc, def.note);
    });
    const roots = {};
    tags.forEach((t) => {
      const parts = t.name.split('/');
      let cur = roots;
      parts.forEach((seg, i) => {
        cur[seg] = cur[seg] || { _children: {}, _tag: i === parts.length - 1 ? t : null };
        cur = cur[seg]._children;
      });
    });
    const draw = (map, depth, prefix, lastFlags, parentKey) => {
      const segs = Object.keys(map).sort((a, b) => a.localeCompare(b));
      segs.forEach((seg, si) => {
        const item = map[seg];
        const tag = item._tag;
        const full = prefix ? prefix + '/' + seg : seg;
        const flags = (lastFlags || []).concat([si === segs.length - 1]);
        const hasKids = Object.keys(item._children).length > 0;
        const key = 'tag:' + full;
        const tmeta = tag ? getMeta('tag', tag.name) : {};
        const def = tag ? (state.data.tagDefs[tag.name] || {}) : {};
        const expanded = treeExpanded(key, q);
        const node = mkTreeNode({
          label: seg,   // 描述只在 hover 信息卡（bindTreeTip）展示，列表保持单行
          color: tmeta.color || def.color, depth,
          className: tag ? '' : ('tree-group' + (depth === 0 ? ' tree-group-root' : '')),
          icon: tag ? '' : 'folder',
          dot: tag ? (def.color || '#8e8e93') : null,
          count: tag ? tag.count : null,
          // flags 包含本节点在兄弟中的末子位；父级 lastFlags 会让末子导轨继续向下延伸
          guides: depth ? guideGeom(depth, flags) : null,
          chevronSlot: true, tkey: key, tparent: parentKey || '',
          expanded: hasKids ? expanded : undefined,
          onEdit: tag ? () => openItemEditor('tag', tag.name,
            { name: tag.name.split('/').pop(), count: tag.count, parent: tag.name.includes('/') ? tag.name.replace(/\/[^/]*$/, '') : '' },
            Object.assign({}, tmeta, { parent: tmeta.parent || (tag.name.includes('/') ? tag.name.replace(/\/[^/]*$/, '') : '') })) : null,
          onToggle: hasKids ? () => { state.treeExpanded[key] = !expanded; renderTagTree(); scheduleUiSave(); } : null,
          onClick: () => openTagView(tag ? tag.name : full),
        });
        bindTreeTip(node, 'tag', { name: tag ? tag.name : full, count: tag ? tag.count : 0 },
          Object.assign({ created: def.created }, tmeta,
            { desc: tmeta.desc || def.note, color: tmeta.color || def.color }));
        bindTreeMenu(node, (x, y) => showTagMenu2(x, y, full, !!tag));
        bindTreeDrop(node, (paths) => call('toggleTags', JSON.stringify(paths), full)
          .then(() => toast(`已打标签「${full}」`)));
        host.appendChild(node);
        if (hasKids && expanded) draw(item._children, depth + 1, full, flags, key);
      });
    };
    draw(roots, 0, '', [], '');
    if (!host.children.length) host.innerHTML = emptyHint(q ? '没有匹配的标签' : '点 ＋ 新建标签');
  }

  function fsExists(path) {
    // 最近文档仅做展示提示，存在性由后端 healthCheck 提供；此处保守返回 true
    return true;
  }
  function openPathSmart(path) {
    call('openPath', path).then((r) => {
      if (r && r.error) call('locatePath', path).then((loc) => {
        if (loc && loc.ok) navigate(state.active, loc.dir).then(() => selectOnly(state.active, path));
        else toast((loc && loc.error) || '文件不存在', 'error');
      });
    });
  }
  function bindTreeMenu(node, handler) {
    node.addEventListener('contextmenu', (e) => {
      e.preventDefault(); e.stopPropagation();
      setActive(state.active);
      handler(e.clientX, e.clientY);
    });
  }
  function bindTreeDrop(node, onDrop) {
    node.addEventListener('dragover', (e) => {
      const types = e.dataTransfer ? Array.from(e.dataTransfer.types || []) : [];
      if (types.indexOf(MIME_INTERNAL) < 0 && !state.dragPaths) return;
      e.preventDefault(); e.stopPropagation();
      e.dataTransfer.dropEffect = 'copy';
      node.classList.add('drop-target');
    });
    node.addEventListener('dragleave', () => node.classList.remove('drop-target'));
    node.addEventListener('drop', (e) => {
      e.preventDefault(); e.stopPropagation();
      node.classList.remove('drop-target');
      let paths = state.dragPaths;
      if (!paths) { try { paths = JSON.parse(e.dataTransfer.getData(MIME_INTERNAL)); } catch (_) {} }
      if (paths && paths.length) { state.dragPaths = null; onDrop(paths); }
    });
  }

  // 链接组节点：接收从聚合视图拖来的链接，移动其分组
  function bindLinkGroupDrop(node, group) {
    node.addEventListener('dragover', (e) => {
      const types = e.dataTransfer ? Array.from(e.dataTransfer.types || []) : [];
      const isLink = types.indexOf(MIME_LINK) >= 0 || !!(state.dragLinkIds && state.dragLinkIds.length);
      if (!isLink) return;
      e.preventDefault(); e.stopPropagation();
      e.dataTransfer.dropEffect = 'move';
      node.classList.add('drop-target');
    });
    node.addEventListener('dragleave', () => node.classList.remove('drop-target'));
    node.addEventListener('drop', (e) => {
      let ids = state.dragLinkIds;
      if (!ids) { try { ids = JSON.parse(e.dataTransfer.getData(MIME_LINK)); } catch (_) {} }
      if (!ids || !ids.length) return;
      e.preventDefault(); e.stopPropagation();
      node.classList.remove('drop-target');
      state.dragLinkIds = null;
      const targetGroup = group === '未分组' ? '' : group;
      Promise.all(ids.map((id) => {
        const l = (state.data.links || []).find((x) => x.id === id);
        if (!l) return Promise.resolve(null);
        return call('updateLink', id, l.name || l.url, l.url, l.note || '',
          l.tags ? JSON.stringify(l.tags) : '[]', targetGroup);
      })).then(() => {
        toast(`已移动 ${ids.length} 个链接到「${group}」`);
        if (vcur(state.active)) refreshVirtualView(state.active);
        refreshData();
      });
    });
  }

  // 方案B 导轨几何：每层竖线的 x（对齐该层父项 chevron 中心），close 表示末子收口
  const guideGeom = FMUI.guideGeom;
  // 方案B 高亮整条祖先路径：选中项 + 所有祖先一起点亮成主色
  const lightTreePath = FMUI.lightTreePath;
  const mkTreeNode = FMUI.mkTreeNode;

  async function updateDisk() {
    const r = await call('diskCapacity', cur(state.active).path || boot.home);
    if (!r || !r.ok) return;
    const pct = Math.round(r.used * 100 / r.total);
    const single = state.layout === 'single';
    $('#diskInfo').innerHTML = single
      ? `<span class="dk-free">${esc(r.freeText)} / ${esc(r.totalText)}</span>` +
        `<div class="disk-bar"><i style="width:${pct}%"></i></div>` +
        `<span class="disk-pct">${pct}%</span>`
      : `可用 ${esc(r.freeText)} / ${esc(r.totalText)}<div class="disk-bar"><i style="width:${pct}%"></i></div>`;
    $('#diskBadge').textContent = '已用 ' + pct + '%';
  }

  // 聚合视图改名/移动后必须重建条目：refreshPane 的聚合分支只同步数据层，
  // 不重新 hydrate 列表，旧 path 会作为幽灵条目留在聚合里。
  async function refreshVirtualView(idx) {
    const t = cur(idx);
    if (!t || !t.virtual) return refreshPane(idx, true);
    await hydrateViewEntries(t.virtual, t);
    t.virtualStale = false;
    renderVirtual(idx);
  }
  // 标签关闭/移动后只重绘每栏可见的活动 tab，后台 tab 保持原样。
  async function refreshVisibleAfterTabChange(idx) {
    const t = cur(idx);
    if (!t) return;
    if (t.virtual) {
      if (t.virtualStale) {
        await hydrateViewEntries(t.virtual, t);
        t.virtualStale = false;
      }
      renderVirtual(idx);
    } else await refreshPane(idx, true);
  }

  // 聚合条目可编辑性：幽灵条目（最近文档里已删除）与虚拟链接（filemap://）不是真实文件，
  // 不能改名/拖动/作为放置目标；其余（标签/收藏集/智能文件夹/真实子目录）都是真实路径。
  function virtualEntryEditable(idx, path) {
    const v = vcur(idx);
    if (!v) return true;                       // 真实目录：沿用原逻辑
    if (/^filemap:\/\//.test(path)) return false;
    const e = (v.entries || []).find((x) => x.path === path);
    return !(e && e.exists === false);
  }

  // 虚拟链接条目：path 形如 filemap://link/<id>，从当前 tab 的聚合条目里找 link 对象
  function virtualLinkAt(idx, path) {
    const v = vcur(idx);
    if (!v || path.indexOf('filemap://link/') !== 0) return null;
    const e = (v.entries || []).find((x) => x.path === path);
    return e && e.link ? e.link : null;
  }
  // 把持久化的虚拟链接路径还原成聚合条目（收藏集/标签视图共用）
  function linkEntryFromPath(p) {
    const l = linkFromPath(p, state.data.links);
    if (!l) return null;
    return { path: 'filemap://link/' + l.id, name: l.name || l.url,
      isLink: true, sizeText: '', mtimeText: l.created || '',
      url: l.url, link: l, exists: true };
  }
  function favSetEntries(paths) {
    return (paths || []).map((p) => linkEntryFromPath(p) || (
      /^filemap:\/\//i.test(p)
        ? { path: p, name: displayName(p, state.data.links), isDir: false, isLink: true,
            sizeText: '', mtimeText: '', exists: false }
        : { path: p, name: fileName(p), isDir: true, sizeText: '', mtimeText: '', exists: true }
    ));
  }
  // 从收藏/收藏集/标签等持久化路径打开：虚拟链接打开网址，普通路径导航
  async function activateStoredPath(p, sameTab) {
    const l = linkFromPath(p, state.data.links);
    if (l) { if (l.url) call('openPath', l.url); return; }
    if (sameTab) await navigate(state.active, p);
    else await newTabAt(state.active, p);
  }
  // fileTags 键与后端 store.norm_path 对齐：
  // 虚拟链接保留小写斜杠协议路径；Windows 文件系统的 normcase 产出小写反斜杠路径。
  function tagKey(p) {
    const s = String(p || '');
    if (/^filemap:\/\//i.test(s)) return s.replace(/\\/g, '/').toLowerCase().replace(/\/+$/, '');
    let flat = s.replace(/\\/g, '/').replace(/\/+$/, '');
    if (/^[A-Za-z]:$/.test(flat)) flat += '/';
    flat = flat.toLowerCase();
    const win = /^win/i.test(navigator.platform || navigator.userAgent || '') || /^[a-z]:/.test(flat);
    return win ? flat.replace(/\//g, '\\') : flat;
  }
  // 读取标签：优先精确键，兼容历史遗留的正/反斜杠键
  function fileTagsFor(p) {
    const ft = state.data.fileTags || {};
    const key = tagKey(p);
    return ft[key] || ft[key.replace(/\\/g, '/')] || ft[key.replace(/\//g, '\\')] || [];
  }
  // 汇总某个路径的收藏信息：收藏夹条目、所属收藏集、收藏备注
  function favoriteInfoFor(p) {
    const k = norm(p);
    const fav = (state.data.favorites || []).find(f => norm(f.path) === k) || null;
    const sets = Object.keys(state.data.favSets || {}).filter((n) =>
      (state.data.favSets[n] || []).some(x => norm(x) === k));
    return { fav, sets, desc: fav ? String(getMeta('fav', fav.path).desc || '').trim() : '' };
  }
  // 打标签后立刻刷新当前列表（含聚合视图），让标签圆点即时出现
  function renderCurrentList() {
    const t = cur(state.active);
    if (!t) return;
    if (t.virtual) renderVirtual(state.active);
    else renderList(state.active, t.entries || []);
  }

  // 向聚合视图写入统一拦截：粘贴/新建/压缩/解压缩等都会落到 cur().path
  // （进入聚合前的真实目录），必须显式禁止，否则用户以为写进聚合、实则写到别处。
  function denyVirtualWrite(what) {
    if (!vcur(state.active)) return false;
    toast('聚合视图中不能' + (what || '写入') + '，请返回真实目录后操作', 'warn');
    return true;
  }

  /* ---------- 目录导航 ---------- */
  // 并发刷新可能乱序返回（外部变更 + 主动刷新 + 轮询同时触发）：
  // 每栏递增序号，过期结果直接丢弃，避免旧内容覆盖刚刷出的新列表。
  const _paneRefreshSeq = [0, 0];
  async function refreshPane(idx, silent) {
    const seq = ++_paneRefreshSeq[idx];
    // 该标签处于聚合视图时只刷新数据，不覆盖聚合列表（nocache 场景）
    const vTab = cur(idx);
    if (vTab && vTab.virtual) {
      const d = await call('storeSnapshot'); applyData(d);
      return;
    }
    // 作废旧筛选作业：否则上一次递归查询结果晚到会覆盖新列表
    if (state.filterJobs) {
      Object.keys(state.filterJobs).forEach((j) => {
        const m = state.filterJobs[j];
        if ((m && typeof m === 'object' ? m.idx : m) === idx) delete state.filterJobs[j];
      });
    }
    const p = cur(idx);
    const paneEl = $(`.pane[data-side="${idx}"]`);
    const list = $('[data-role="filelist"]', paneEl);
    const vb = $('[data-role="vbanner"]', paneEl); if (vb) vb.remove();
    // 不显示「读取中…」占位：本地目录读取很快，闪一下空态比直接保留旧内容更打扰。

    const data = await call('listDir', p.path);
    if (seq !== _paneRefreshSeq[idx]) return;
    if (!data || !data.ok) {
      list.innerHTML = `<div class="empty-state"><div class="big">${ico('warn')}</div><div>${esc((data && data.error) || '无法读取目录')}</div></div>`;
      $('[data-role="status"]', paneEl).innerHTML = '';
      return;
    }
    p.entries = data.entries || [];
    p.filterResults = null;
    const q = (p.filter || '').trim().toLowerCase();
    const advanced = /[:()]|\bOR\b|\|\||[*?]/.test(q);
    // 递归/高级筛选命中可能来自子目录，不能冒充当前目录内容；结果统一进底部「搜索结果」Tab。
    renderList(idx, q && !advanced && !p.filterRec
      ? p.entries.filter(e => e.name.toLowerCase().includes(q)) : p.entries);
    if (q && (advanced || p.filterRec)) applyFilter(idx);
    renderPathbar(idx, data.path);
    p.path = data.path;
    updateStatusDetail(idx);
    // 过滤时补一句筛选提示（updateStatusDetail 已写基础信息）
    if (q) {
      const st = $('[data-role="status"]', paneEl);
      if (st) st.insertAdjacentHTML('beforeend', advanced || p.filterRec
        ? '<span class="ps-sub">· 递归/高级筛选结果见底部「搜索结果」</span>'
        : `<span class="ps-sub">· 筛选自 ${p.entries.length} 项</span>`);
    }
    updateNavButtons(idx);
  }

  // 统一过滤器：空查询用本地名字匹配；带条件/递归查询交给后端 runQueryEx。
  async function applyFilter(idx) {
    const p = cur(idx);
    const q = (p.filter || '').trim();
    const paneEl = $(`.pane[data-side="${idx}"]`);
    if (!q) { renderList(idx, p.entries); return; }
    const advanced = /[:()]|\bOR\b|\|\||[*?]/.test(q);
    if (!advanced && !(p.filterRec && q)) {
      const low = q.toLowerCase();
      renderList(idx, p.entries.filter(e => e.name.toLowerCase().includes(low)));
      return;
    }
    const options = JSON.stringify({ recursive: !!p.filterRec, dirs: true, hidden: !!state.showHidden, max: 5000 });
    const r = await trackJob(call('runQueryEx', q, JSON.stringify([p.path]), JSON.stringify(collectTags()), options),
      { op: '搜索', query: q, scope: p.path });
    if (r && r.empty) { renderSearchResults([], q, p.path, false); return; }
    if (!r || !r.jobId) return;
    // 结果回填到底部「搜索结果」Tab（记录 job -> 来源栏/条件），刷新或导航时自动作废
    state.filterJobs = state.filterJobs || {};
    state.filterJobs[r.jobId] = { idx, q, scope: p.path };
  }

  // 大目录窗口化：首屏只渲染 LIST_PAGE 行，滚动到底部再追加一页，避免万级
  // 目录一次性生成上万个 DOM 节点。选择/键盘/定位一律以完整 entries 为准，
  // 不受已渲染行数影响；"加载更多"按钮只是无滚动条环境下的兜底入口。
  const LIST_PAGE = 400;
  // 分批渲染步长：滚动到底自动追加下一批。完整虚拟滚动需重写选择/拖放/键盘导航，
  // 牵涉面大，留待后续专项评估；本轮审计仅确认分批机制健全，不改动步长契约。
  const LIST_STEP = 400;

  function listEntries(idx) {
    const p = cur(idx);
    return p._listEntries || p.entries || [];
  }

  // Mac Finder 风格分组头：文件夹与文件分开展示，计数为该组实际条数。
  // 用 data-role=grouphead 标记，选择器一律用 .row，避免分组头混进选择/键盘导航。
  function makeGroupHead(label, count, group, idx) {
    const h = document.createElement('div');
    const p = cur(idx);
    const collapsed = !!(p && p._collapsedGroups && p._collapsedGroups.has(group));
    h.className = 'grouphead' + (collapsed ? ' collapsed' : '');
    h.dataset.role = 'grouphead';
    h.dataset.group = group;
    h.setAttribute('role', 'button');
    h.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
    h.title = collapsed ? '点击展开' : '点击折叠';
    h.innerHTML = `<span class="gh-tw" aria-hidden="true">▾</span><span class="gh-label">${esc(label)}</span><span class="gh-count">${count}</span>`;
    const toggle = (ev) => {
      ev.stopPropagation();
      const pane = cur(idx);
      if (!pane) return;
      if (!pane._collapsedGroups) pane._collapsedGroups = new Set();
      if (pane._collapsedGroups.has(group)) pane._collapsedGroups.delete(group);
      else pane._collapsedGroups.add(group);
      if (pane.virtual && pane.virtual.entries) renderVirtualList(idx, pane.virtual.entries);
      else renderList(idx, pane._listEntries || pane.entries || []);
    };
    h.addEventListener('click', toggle);
    h.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); toggle(ev); }
    });
    return h;
  }
  // 在有序（文件夹在前）条目序列的指定区间插入分组头，返回要追加的节点数组。
  function rowsWithGroupHeads(idx, entries, from, to) {
    const out = [];
    const p = cur(idx);
    const collapsed = p && p._collapsedGroups;
    const dirCount = countDirs(entries);
    const fileCount = entries.length - dirCount;
    for (let i = from; i < to; i++) {
      if (dirCount && i === 0) out.push(makeGroupHead('文件夹', dirCount, 'folders', idx));
      if (fileCount && i === dirCount) out.push(makeGroupHead('文件', fileCount, 'files', idx));
      const group = i < dirCount ? 'folders' : 'files';
      if (collapsed && collapsed.has(group)) continue;
      out.push(makeListRow(idx, entries[i]));
    }
    return out;
  }
  function countDirs(entries) {
    let n = 0;
    for (const e of entries) if (e && e.isDir) n++;
    return n;
  }

  // demo 在名称列右缘显示文件标签圆点；数据来自后端 fileTags，没有标签则不渲染。
  function fileTagDots(e) {
    const marks = fileTagsFor(e.path);
    if (!marks.length) return '';
    const dots = marks.map((m) => {
      const name = typeof m === 'string' ? m : (m && m.t) || '';
      const color = (state.data.tagDefs[name] || {}).color || '#8e8e93';
      return `<i class="tag-dot" style="background:${esc(color)}" title="${esc(name)}"></i>`;
    }).join('');
    return `<span class="tags-mini">${dots}</span>`;
  }

  function makeListRow(idx, e) {
    const row = document.createElement('div');
    const chosen = cur(idx).selected.has(e.path);
    row.className = 'row' + (chosen ? ' selected' : '');
    row.setAttribute('role', 'option');
    row.setAttribute('aria-selected', chosen ? 'true' : 'false');
    row.dataset.path = e.path;
    row.dataset.idx = idx;
    row.dataset.isdir = e.isDir ? '1' : '';
    // 真实文件走指针手势 + 后端原生 CF_HDROP（避免 WebView2 的 file:// URI 被拦截）；
    // 仅虚拟链接保留 HTML5 DnD，用于拖到左侧链接分组改组。
    row.draggable = /^filemap:\/\/link\//.test(e.path);
    row.innerHTML =
      `<span class="r-name">${fileIcon(e)}<span class="hero-ico">${infoHeroIcon(e)}</span><span class="label">${esc(e.name)}</span>${fileTagDots(e)}</span>` +
      `<span class="r-size">${esc(e.sizeText)}</span>` +
      `<span class="r-time">${esc(e.mtimeText)}</span>`;
    return row;
  }

  function listMoreEl(list) {
    return list.querySelector('[data-role="more"]');
  }

  function updateListMore(idx) {
    const list = $('[data-role="filelist"]', $(`.pane[data-side="${idx}"]`));
    if (!list) return;
    const p = cur(idx);
    const all = listEntries(idx);
    const limit = p._listLimit || 0;
    let more = listMoreEl(list);
    if (limit >= all.length) {
      if (more) more.remove();
      return;
    }
    if (!more) {
      more = document.createElement('button');
      more.type = 'button';
      more.className = 'list-more';
      more.dataset.role = 'more';
      more.addEventListener('click', (ev) => { ev.stopPropagation(); appendListPage(idx); });
      list.appendChild(more);
    }
    more.textContent = `加载更多（还有 ${all.length - limit} 项）`;
  }

  function appendListPage(idx) {
    const p = cur(idx);
    const list = $('[data-role="filelist"]', $(`.pane[data-side="${idx}"]`));
    if (!list) return;
    const all = listEntries(idx);
    const from = p._listLimit || 0;
    if (from >= all.length) return;
    const to = Math.min(all.length, from + LIST_STEP);
    const frag = document.createDocumentFragment();
    rowsWithGroupHeads(idx, all, from, to).forEach((n) => frag.appendChild(n));
    const more = listMoreEl(list);
    if (more) list.insertBefore(frag, more); else list.appendChild(frag);
    p._listLimit = to;
    updateListMore(idx);
  }

  function ensureListPath(idx, path) {
    const all = listEntries(idx);
    const i = all.findIndex(e => e.path === path);
    if (i < 0) return null;
    const p = cur(idx);
    let guard = 0;
    while ((p._listLimit || 0) <= i && guard++ < 1000) appendListPage(idx);
    const list = $('[data-role="filelist"]', $(`.pane[data-side="${idx}"]`));
    const sel = CSS.escape ? CSS.escape(path) : path;
    return list ? list.querySelector(`.row[data-path="${sel}"]`) : null;
  }

  // 排序只作用于当前 tab 的列表快照；key 为空时保持后端默认顺序（不排序）。
  // 文件夹始终排在文件前面，方向只作用于所选列，避免文件夹被埋进文件里。
  function sortEntries(idx, entries) {
    const s = normalizeSort((cur(idx) || {}).sort);
    const all = entries || [];
    if (!s.key) return all;
    return all.slice().sort((a, b) => {
      const da = a.isDir ? 0 : 1, db = b.isDir ? 0 : 1;
      if (da !== db) return da - db;   // 文件夹始终在前，不受升降序影响
      let r = 0;
      if (s.key === 'size') r = (Number(a.size) || 0) - (Number(b.size) || 0);
      else if (s.key === 'time') r = (Number(a.mtime) || 0) - (Number(b.mtime) || 0);
      else r = String(a.name || '').localeCompare(String(b.name || ''), 'zh-CN', { numeric: true });
      if (r) return r * s.dir;
      return String(a.name || '').localeCompare(String(b.name || ''), 'zh-CN', { numeric: true });
    });
  }

  function updateSortHeads(idx) {
    const paneEl = $(`.pane[data-side="${idx}"]`);
    if (!paneEl) return;
    const s = normalizeSort((cur(idx) || {}).sort);
    $$('.list-head [data-sort-key]', paneEl).forEach((h) => {
      if (h.dataset.sortKey === s.key && s.key) {
        h.setAttribute('data-sort', s.dir === 1 ? 'asc' : 'desc');
        h.setAttribute('aria-sort', s.dir === 1 ? 'ascending' : 'descending');
      } else {
        h.removeAttribute('data-sort');
        h.setAttribute('aria-sort', 'none');
      }
    });
  }

  // 浏览视图模式：list / grid / gallery，每个 tab 独立保存，渲染时落到 file-list 的 class。
  // 与 Apple 皮肤无关：标准皮肤也能用三态切换（画廊的 3D 质感仅在 apple.css 增强）。
  const VIEW_MODES = ['list', 'grid', 'gallery'];
  function normalizeView(v) { return VIEW_MODES.indexOf(v) >= 0 ? v : 'list'; }
  function setViewMode(idx, mode, quiet) {
    const p = cur(idx);
    const next = normalizeView(mode);
    p.view = next;
    const list = $('[data-role="filelist"]', $(`.pane[data-side="${idx}"]`));
    if (list) {
      list.classList.toggle('grid-view', next === 'grid');
      list.classList.toggle('gallery-view', next === 'gallery');
      // 重新触发一次轻量上浮，让视图切换有连续反馈；不锁输入、可随时再次切换。
      list.classList.remove('view-in');
      void list.offsetWidth;
      list.classList.add('view-in');
    }
    // 视图按钮必须在点击当帧就跟着当前栏切换，不能等下一次导航才复原。
    if (idx === state.active) updateNavButtons(idx);
    if (!quiet) toast('已切换：' + ({ list: '详细列表', grid: '大图标视图', gallery: '画廊视图' })[next]);
  }
  function cycleViewMode(idx) {
    const order = VIEW_MODES;
    const i = order.indexOf(normalizeView(cur(idx).view));
    setViewMode(idx, order[(i + 1) % order.length]);
  }

  // 列表 FLIP：排序/刷新重绘时按路径记录旧位置，重建后让同一行从旧位置滑到新位置。
  // 新出现的行做一次极轻的上浮淡入；画廊视图已有 3D 变换，跳过 transform 位移。
  const APPLE_EASE = 'cubic-bezier(.2,.9,.25,1)';
  function captureListFlip(idx) {
    const list = $('[data-role="filelist"]', $(`.pane[data-side="${idx}"]`));
    if (!appleMotionEnabled() || !list) return null;
    const base = list.getBoundingClientRect().top - list.scrollTop;
    const map = Object.create(null);
    const rows = list.querySelectorAll('.row[data-path]');
    for (let i = 0; i < rows.length && i < 80; i++) {
      map[rows[i].dataset.path] = rows[i].getBoundingClientRect().top - base;
    }
    return { list, map, gallery: list.classList.contains('gallery-view') };
  }
  function playListFlip(snap) {
    if (!snap || !snap.list || !snap.list.isConnected) return;
    const base = snap.list.getBoundingClientRect().top - snap.list.scrollTop;
    const rows = snap.list.querySelectorAll('.row[data-path]');
    // 整栏换目录 / 切标签时新旧路径无一匹配：直接呈现新内容，不做逐行淡入，避免全屏闪一下。
    let matched = false;
    for (let i = 0; i < rows.length && i < 80; i++) {
      if (snap.map[rows[i].dataset.path] != null) { matched = true; break; }
    }
    if (!matched) return;
    let stagger = 0;
    for (let i = 0; i < rows.length && i < 80; i++) {
      const row = rows[i];
      const oldTop = snap.map[row.dataset.path];
      if (oldTop != null) {
        if (snap.gallery) continue;
        const dy = oldTop - (row.getBoundingClientRect().top - base);
        if (Math.abs(dy) > 1) {
          row.animate([{ transform: `translateY(${dy}px)` }, { transform: 'none' }],
                      { duration: 280, easing: APPLE_EASE });
        }
      } else if (stagger < 10) {
        row.animate([{ opacity: 0, transform: snap.gallery ? 'none' : 'translateY(6px)' },
                     { opacity: 1, transform: 'none' }],
                    { duration: 220, delay: stagger * 22, easing: APPLE_EASE });
        stagger++;
      }
    }
  }

  function renderList(idx, entries) {
    const flip = captureListFlip(idx);
    const paneEl = $(`.pane[data-side="${idx}"]`);
    const list = $('[data-role="filelist"]', paneEl);
    const p = cur(idx);
    // 应用每个 tab 保存的视图模式（刷新/导航后保持一致）
    const vm = normalizeView(p.view);
    list.classList.toggle('grid-view', vm === 'grid');
    list.classList.toggle('gallery-view', vm === 'gallery');
    p._listEntries = sortEntries(idx, entries);
    p._listLimit = 0;
    updateSortHeads(idx);
    if (!p._listEntries.length) {
      list.innerHTML = `<div class="empty-state"><div class="big">${ico('folder')}</div><div>${p.filter ? '没有匹配项' : '此文件夹为空'}</div></div>`;
      return;
    }
    list.innerHTML = '';
    const frag = document.createDocumentFragment();
    const limit = Math.min(p._listEntries.length, LIST_PAGE);
    rowsWithGroupHeads(idx, p._listEntries, 0, limit).forEach((n) => frag.appendChild(n));
    list.appendChild(frag);
    p._listLimit = limit;
    updateListMore(idx);
    playListFlip(flip);
  }

  function renderPathbar(idx, path) {
    const paneEl = $(`.pane[data-side="${idx}"]`);
    const bar = $('[data-role="pathbar"]', paneEl);
    if (bar.classList.contains('editing')) return;
    bar.innerHTML = '';
    const parts = path.replace(/\\/g, '/').split('/').filter(Boolean);
    const drive = parts.length && /^[A-Za-z]:$/.test(parts[0]) ? parts.shift() : '';
    const crumbs = [];
    let acc = drive ? drive + '\\' : '/';
    if (drive) crumbs.push({ label: drive, path: drive + '\\' });
    parts.forEach((seg) => {
      acc = acc.replace(/\/$/, '') + (drive || acc === '/' ? '' : '/') + seg;
      if (drive) acc = drive + '\\' + parts.slice(0, parts.indexOf(seg) + 1).join('\\');
      crumbs.push({ label: seg, path: acc });
    });
    if (!crumbs.length) crumbs.push({ label: path, path });
    crumbs.forEach((c, i) => {
      if (i) { const s = document.createElement('span'); s.className = 'crumb-sep'; s.innerHTML = ico('chevron'); bar.appendChild(s); }
      const el = document.createElement('span');
      el.className = 'crumb'; el.textContent = c.label; el.dataset.path = c.path;
      el.title = c.path;
      el.addEventListener('click', (ev) => { ev.stopPropagation(); navigate(idx, c.path); });
      bar.appendChild(el);
      // 每段右侧下拉：列出该目录的直接子文件夹（仿原软件 UiAddressBar）
      if (i < crumbs.length - 1 || norm(c.path) === norm(path)) {
        const caret = document.createElement('button');
        caret.className = 'crumb-caret'; caret.type = 'button';
        caret.title = '列出子文件夹'; caret.innerHTML = ico('expand');
        caret.addEventListener('click', async (ev) => {
          ev.stopPropagation();
          const r = await call('listDir', c.path);
          const dirs = (r && r.entries || []).filter(e => e.isDir)
            .sort((a, b) => a.name.localeCompare(b.name));
          const items = dirs.slice(0, 200).map(d => ({ label: d.name, act: 'nav:' + d.path }));
          if (!items.length) items.push({ label: '（无子文件夹）', disabled: true });
          const rect = caret.getBoundingClientRect();
          showSimpleMenu(rect.left, rect.bottom + 3, items);
        });
        bar.appendChild(caret);
      }
    });
    bar.title = path;
  }

  // 地址栏原位编辑：直接把面包屑替换成输入框，不弹窗
  function editPath(idx) {
    const paneEl = $(`.pane[data-side="${idx}"]`);
    const bar = $('[data-role="pathbar"]', paneEl);
    if (!bar || bar.classList.contains('editing')) return;
    const current = cur(idx).path || boot.home || '';
    bar.classList.add('editing');
    bar.innerHTML = `<span class="path-edit-ic">${ico('folder')}</span>` +
      `<input class="path-edit-input" spellcheck="false" value="${esc(current)}" aria-label="编辑路径">` +
      `<button class="path-edit-ok" title="前往（也可按回车）">${ico('check')} 前往</button>` +
      `<button class="path-edit-cancel" title="取消（Esc）">${ico('close')}</button>`;
    const input = $('.path-edit-input', bar);
    let done = false;
    const finish = async (commit) => {
      if (done) return; done = true;
      const v = (input.value || '').trim();
      let target = null;
      if (commit && v && norm(v) !== norm(current)) {
        const r = await call('listDir', v);
        if (r && r.ok) target = r.path || v;
        else toast((r && r.error) || '路径不存在', 'error');
      }
      // 关键：先退出编辑态再导航。否则 renderPathbar() 会因 .editing 直接
      // return，导航后地址栏永远停在输入框，后续后退/前进也看不到更新。
      bar.classList.remove('editing');
      renderPathbar(idx, cur(idx).path);
      if (target) await navigateHere(idx, target);
    };
    input.addEventListener('keydown', (e) => {
      e.stopPropagation();
      if (e.key === 'Enter') { e.preventDefault(); finish(true); }
      else if (e.key === 'Escape') { e.preventDefault(); finish(false); }
    });
    $('.path-edit-ok', bar).addEventListener('click', () => finish(true));
    $('.path-edit-cancel', bar).addEventListener('click', () => finish(false));
    input.focus(); input.select();
  }

  // 地址栏动作使用的真实路径：聚合视图下回落到进入前的目录，避免把
  // filemap:// 之类的虚拟标识传给系统文件管理器导致「打开失败」。
  function effectivePath(idx) {
    const p = cur(idx);
    const v = vcur(idx);
    if (v && v._returnPath) return v._returnPath;
    return p.path || (boot && boot.home) || '';
  }

  // 复制文本：pywebview 后端 + 浏览器 API 双写，任一成功即可；返回是否成功。
  // 只写系统剪贴板在某些 WebView2 环境下会被页面侧覆盖，故两侧都尝试。
  async function copyText(text) {
    let ok = false;
    try {
      const r = await call('copyToClipboard', text);
      if (r && r.ok) ok = true;
    } catch (_) {}
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
        ok = true;
      }
    } catch (_) {}
    if (!ok) {
      try {
        const ta = document.createElement('textarea');
        ta.value = text;
        ta.style.cssText = 'position:fixed;left:-9999px;top:0;opacity:0';
        document.body.appendChild(ta); ta.select();
        ok = !!document.execCommand('copy'); ta.remove();
      } catch (_) {}
    }
    return ok;
  }

  // 快捷入口高亮只跟随当前激活栏的真实路径。点击 / 后退 / 切标签 / 切栏后
  // 都会经 updateNavButtons() 重算，因此不会出现「点了之后一直白着不复原」。
  function syncQuickChips() {
    const activePath = norm(cur(state.active).path || '');
    $$('#placesTree .tree-node[data-path]').forEach((b) => {
      b.classList.toggle('active', !!activePath && norm(b.dataset.path || '') === activePath);
    });
  }

  // 共享工具栏只有一套，按钮状态跟随当前激活栏（idx 参数保留兼容旧调用）。
  function updateNavButtons(idx) {
    const p = cur(state.active);
    syncQuickChips();
    const sb = $('#sharedbar');
    if (!sb) return;
    const back = $('[data-nav="back"]', sb), forward = $('[data-nav="forward"]', sb), up = $('[data-nav="up"]', sb);
    if (back) back.disabled = p.hpos <= 0;
    if (forward) forward.disabled = p.hpos >= p.history.length - 1;
    if (up) up.disabled = norm(p.path) === norm(parentOf(p.path));
    // 视图三态高亮 = 当前栏的视图模式；滑动胶囊跟随 data-active
    const vm = normalizeView(p.view);
    $$('[data-view-mode]', sb).forEach(b => b.classList.toggle('on', b.dataset.viewMode === vm));
    const viewGrp = $('[data-sb="view"]', sb);
    if (viewGrp) viewGrp.dataset.active = vm;
  }

  /* ---------- 虚拟视图（每个 tab 独立） ---------- */
  function setAggLabel(t, view) {
    if (!t || !view || !view.name) return;
    // 记住聚合来源，进入其下真实子目录后 tab 仍显示标签/智能文件夹名。
    // id/returnPath 用于本栏去重：即使下钻到子目录也能再点同一聚合回到本栏这个 tab。
    const prev = t.aggLabel || {};
    t.aggLabel = { name: view.name, color: view.color || '', kind: view.kind || '',
                   id: view.id || view.name, returnPath: prev.returnPath || view._returnPath || '' };
  }
  function enterVirtual(view) {
    closeMenus();   // 点击侧栏标签/收藏目录后收起仍打开的选择器
    const idx = state.active;
    const t = cur(idx);
    if (!t.virtual) view._returnPath = t.path;
    t.virtual = view;
    t.virtualStale = false;
    // 虚拟 tab 名称与颜色跟随条目设置（收藏集/智能文件夹/标签统一）
    if (view.name) t.name = view.name;
    if (view.color) t.color = view.color;
    setAggLabel(t, view);
    // 聚合位置作为历史中的一站：后退/前进与真实目录一致
    pushAggregate(t, view._returnPath || t.path, view);
    renderVirtual(idx);
    renderAllTabBars(); savePane(idx);
  }
  function leaveVirtual() {
    const idx = state.active;
    const t = cur(idx);
    if (!t || !t.virtual) return;
    const back = t.virtual._returnPath;
    // 上一站是真实目录时沿历史后退，保留「前进」可回到聚合
    const prev = t.history[t.hpos - 1];
    if (prev && !entryVirtual(prev) && norm(entryPath(prev)) === norm(back || '')) {
      goHistory(idx, -1); return;
    }
    t.virtual = null; t.name = ''; t.color = ''; t.aggLabel = null;
    renderAllTabBars(); savePane(idx);
    if (back) navigate(idx, back, { keepFilter: true });
    else { refreshPane(idx); syncWatch(); }
  }
  // 历史跳转：聚合条目与真实目录统一处理
  async function goHistory(idx, delta) {
    const t = cur(idx);
    if (!t) return;
    const np = t.hpos + delta;
    if (np < 0 || np >= t.history.length) return;
    t.hpos = np;
    const e = t.history[np];
    const v = entryVirtual(e);
    const path = entryPath(e);
    t.path = path; t.selected.clear(); t.anchor = null;
    if (v) {
      t.virtual = Object.assign({}, v, { _returnPath: v._returnPath || path, entries: [] });
      t.name = t.virtual.name || ''; t.color = t.virtual.color || '';
      renderAllTabBars();
      await hydrateViewEntries(t.virtual, t);
      t.virtualStale = false;
      if (cur(idx) === t) renderVirtual(idx);
    } else {
      t.virtual = null;
      // 聚合来源 tab 即使沿历史回到真实目录，也继续显示标签/智能文件夹名
      if (!t.aggLabel) { t.name = ''; t.color = ''; }
      renderAllTabBars();
      await navigate(idx, path, { keepFilter: true, noHistory: true });
    }
    savePane(idx); updateNavButtons(idx); syncWatch();
  }
  // 虚拟视图身份：同一视图在每栏（左/右各自）只保留一个 tab。
  function virtualKey(v) {
    if (!v) return '';
    return (v.kind || '') + ':' + (v.id || v.name || '');
  }
  // tab 的聚合身份：正在显示聚合，或虽已下钻到其下真实目录但来源仍是该聚合。
  function tabAggKey(t) {
    if (!t) return '';
    if (t.virtual) return virtualKey(t.virtual);
    if (t.aggLabel) return (t.aggLabel.kind || '') + ':' + (t.aggLabel.id || t.aggLabel.name || '');
    return '';
  }
  // 打开聚合视图：同一栏（左或右各自）内只保留一个同名聚合 tab；
  // 左右两栏互不影响，可在左栏和右栏同时打开同一个标签/收藏聚合。
  async function openVirtualTab(view) {
    closeMenus();   // 点击侧栏标签/收藏目录后收起仍打开的选择器
    const idx = state.active;
    const pane = state.panes[idx];
    const key = virtualKey(view);
    if (key) {
      const found = pane.tabs.findIndex(t => tabAggKey(t) === key);
      if (found >= 0) {
        const t = pane.tabs[found];
        const wasVirtual = !!t.virtual;
        const returnPath = (t.virtual && t.virtual._returnPath) ||
          (t.aggLabel && t.aggLabel.returnPath) || t.path;
        pane.activeTab = found;
        // 已下钻到真实目录时重新进入聚合：仍用本栏这个 tab，不新建
        if (!wasVirtual) {
          t.virtual = Object.assign({}, view, { _returnPath: returnPath });
          t.path = returnPath;
          // 历史里若已有该聚合站则回到那一站，避免重复压栈
          const h = t.history.findIndex(e => entryVirtual(e) && entryKey(e) === 'v:' + key);
          if (h >= 0) t.hpos = h;
          else pushAggregate(t, returnPath, t.virtual);
        } else {
          // 数据可能已变化，刷新视图但保留返回路径与 tab 身份。
          t.virtual = Object.assign({}, view, { _returnPath: returnPath });
        }
        if (view.name) t.name = view.name;
        if (view.color) t.color = view.color;
        setAggLabel(t, view);
        if (t.aggLabel) t.aggLabel.returnPath = returnPath;
        renderAllTabBars(); savePane(idx); setActive(idx);
        // 再次点同一个标签/收藏集也取一次最新条目，避免沿用旧快照。
        await hydrateViewEntries(t.virtual, t);
        t.virtualStale = false;
        renderVirtual(idx);
        return found;
      }
    }
    await newTabAt(idx, null, { skipLimit: true });
    const t = cur(idx);
    view._returnPath = t.path;   // 聚合从当前目录进入
    t.virtual = view;
    if (view.name) t.name = view.name;
    if (view.color) t.color = view.color;
    setAggLabel(t, view);
    if (t.aggLabel) t.aggLabel.returnPath = view._returnPath;
    // 历史首站即聚合位置：后退回到进入前的目录，前进再回聚合
    pushAggregate(t, t.path, view);
    renderAllTabBars(); savePane(idx);
    t.virtualStale = false;
    renderVirtual(idx);
  }
  async function openTagView(name, opts) {
    const entries = await call('taggedPaths', name);
    const meta = Object.assign({}, getMeta('tag', name), state.data.tagDefs[name] || {});
    const view = { kind: 'tag', name, id: name, color: meta.color || '',
                   entries: entries || [] };
    if (opts && opts.sameTab) enterVirtual(view);
    else await openVirtualTab(view);
  }
  async function openLinksView() {
    const links = state.data.links || [];
    const entries = links.map((l) => ({ path: 'filemap://link/' + l.id, name: l.name,
      isLink: true, sizeText: '', mtimeText: l.created || '', url: l.url, link: l, exists: true }));
    enterVirtual({ kind: 'links', name: '全部链接', entries });
  }
  async function openRecentView() {
    const r = await call('recentDocs');
    const entries = ((r && r.entries) || state.data.recentFiles || []).map((f) => ({
      path: f.path, name: fileName(f.path), isDir: false,
      sizeText: '', mtimeText: new Date(f.at * 1000).toLocaleString('zh-CN'),
      exists: true,
    }));
    await enrichStatTexts(entries);
    enterVirtual({ kind: 'recent', name: '最近文档', entries });
  }
  async function openSmartView(smart, opts) {
    const scopes = [smart.scope || cur(state.active).path];
    const tags = {};
    Object.keys(state.data.fileTags || {}).forEach((k) => {
      const ms = state.data.fileTags[k];
      if (ms && ms.length) tags[k.toLowerCase()] = ms.map((m) => m.t);
    });
    const r = await call('runQuery', smart.query, JSON.stringify(scopes), JSON.stringify(tags));
    const meta = getMeta('smart', smart.id);
    const view = { kind: 'smart', name: smart.name, id: smart.id,
                   color: meta.color || '', group: smart.group || meta.group || '',
                   jobId: r && r.jobId, entries: [] };
    if (opts && opts.sameTab) enterVirtual(view);
    else await openVirtualTab(view);
  }
  // 收藏集：把集合内的路径作为聚合结果打开为虚拟 tab
  async function openFavSetView(name, paths, opts) {
    const meta = getMeta('favset', name);
    const entries = favSetEntries(paths || state.data.favSets[name] || []);
    await enrichStatTexts(entries);
    const view = { kind: 'favset', name, id: name, color: meta.color || '',
                   parent: meta.parent || '', entries };
    if (opts && opts.sameTab) enterVirtual(view);
    else await openVirtualTab(view);
  }
  function renderVirtual(idx) {
    idx = idx == null ? state.active : idx;
    const v = cur(idx) && cur(idx).virtual;
    if (!v) return;
    const paneEl = $(`.pane[data-side="${idx}"]`);
    const list = $('[data-role="filelist"]', paneEl);
    // 面包屑：聚合标识
    renderPathbar(idx, cur(idx).path);
    const bar = $('[data-role="pathbar"]', paneEl);
    bar.innerHTML = `<span class="crumb" style="color:var(--purple)">${esc(v.name)} · 聚合视图</span>`;
    // 顶部横幅
    let banner = $('[data-role="vbanner"]', paneEl);
    if (!banner) {
      banner = document.createElement('div');
      banner.setAttribute('data-role', 'vbanner');
      banner.className = 'virtual-banner';
      paneEl.insertBefore(banner, list);
    }
    banner.innerHTML = `<span>${virtualIcon(v)} 这是聚合结果，不是真实目录</span>` +
      `<button class="vb-back">返回真实目录</button>`;
    $('.vb-back', banner).onclick = leaveVirtual;
    renderVirtualList(idx, v.entries || []);
    $('[data-role="status"]', paneEl).textContent = `${(v.entries || []).length} 项（聚合）`;
    updateNavButtons(idx);
  }
  function renderVirtualList(idx, entries) {
    const flip = captureListFlip(idx);
    const paneEl = $(`.pane[data-side="${idx}"]`);
    const list = $('[data-role="filelist"]', paneEl);
    const p = cur(idx);
    const sorted = sortEntries(idx, entries);
    updateSortHeads(idx);
    if (!sorted.length) {
      list.innerHTML = `<div class="empty-state"><div class="big">${ico('search')}</div><div>搜索中或没有匹配项</div></div>`;
      return;
    }
    const frag = document.createDocumentFragment();
    const dirCount = countDirs(sorted);
    const fileCount = sorted.length - dirCount;
    sorted.forEach((e, i) => {
      if (dirCount && i === 0) frag.appendChild(makeGroupHead('文件夹', dirCount, 'folders', idx));
      if (fileCount && i === dirCount) frag.appendChild(makeGroupHead('文件', fileCount, 'files', idx));
      const group = i < dirCount ? 'folders' : 'files';
      if (p._collapsedGroups && p._collapsedGroups.has(group)) return;
      const row = document.createElement('div');
      const chosen = p.selected.has(e.path);
      row.className = 'row' + (e.exists === false ? ' ghost' : '') + (chosen ? ' selected' : '');
      row.setAttribute('role', 'option');
      row.setAttribute('aria-selected', chosen ? 'true' : 'false');
      row.dataset.path = e.path; row.dataset.idx = idx;
      // 聚合条目同样可拖动；isdir 仅标记真实目录（虚拟链接 filemap:// 不是放置目标）
      row.dataset.isdir = (e.isDir && !/^filemap:\/\//.test(e.path)) ? '1' : '';
      row.draggable = /^filemap:\/\/link\//.test(e.path);
      const icon = fileIcon(e);
      row.innerHTML = `<span class="r-name">${icon}<span class="hero-ico">${infoHeroIcon(e)}</span><span class="label">${esc(e.name)}</span>${fileTagDots(e)}</span>` +
        `<span class="r-size">${esc(e.sizeText || '')}</span>` +
        `<span class="r-time">${esc(e.mtimeText || '')}</span>`;
      frag.appendChild(row);
    });
    list.innerHTML = ''; list.appendChild(frag);
    playListFlip(flip);
  }
  function onJobResult(jobId, resultJson) {
    // 底部「搜索结果」Tab（含高级搜索窗提交的结果）
    if (bp.searchJobId === jobId) {
      bp.searchJobId = null;
      let res; try { res = JSON.parse(resultJson); } catch (_) { return; }
      renderSearchResults(res && res.entries ? res.entries : [], bp.searchQuery, bp.searchScope, !!(res && res.truncated));
      return;
    }
    // 统一过滤器结果回填：进底部「搜索结果」，不覆盖目录列表，并保留相对路径区分同名文件
    if (state.filterJobs && state.filterJobs[jobId] != null) {
      const meta = state.filterJobs[jobId]; delete state.filterJobs[jobId];
      let res; try { res = JSON.parse(resultJson); } catch (_) { return; }
      const fi = meta && typeof meta === 'object' ? meta.idx : meta;
      const ftp = cur(fi);
      if (ftp && ftp.filter) {
        ftp.filterResults = (res && res.entries) || [];
        renderSearchResults(ftp.filterResults,
          (meta && typeof meta === 'object' && meta.q) || ftp.filter,
          (meta && typeof meta === 'object' && meta.scope) || ftp.path,
          !!(res && res.truncated));
      }
      return;
    }
    // 找到持有该 job 的 tab（可能是非活动栏），避免切标签后结果丢失
    let owner = null, ownerIdx = -1;
    state.panes.forEach((pane, i) => pane.tabs.forEach((t) => {
      if (t.virtual && t.virtual.jobId === jobId) { owner = t; ownerIdx = i; }
    }));
    if (!owner) return;
    let r; try { r = JSON.parse(resultJson); } catch (_) { return; }
    if (r && r.entries) {
      owner.entries = undefined;
      owner.virtual.entries = r.entries;
      owner.virtual.truncated = r.truncated;
      if (ownerIdx === state.active && cur(ownerIdx) === owner) renderVirtual(ownerIdx);
      if (r.truncated) toast('结果过多，已截断显示', 'warn');
    }
  }

  async function navigate(idx, path, opts) {
    const p = cur(idx);
    const target = path;
    closeMenus();   // 进入真实目录时收起标签/收藏选择器
    // 校验在前：任何被拒绝的导航都不能破坏当前聚合视图/标题，否则界面会停在半切换状态
    // （地址栏还写着「XX · 聚合视图」，列表却没刷新）。
    // 同路径已是合法目标：当前标签原地导航即可，多个标签可指向同一目录且各自独立，不再拦截。
    if (p.lock && p.lock !== 'none' && !(opts && opts.unlock)) {
      const root = entryPath(p.history && p.history[0]) || p.path;
      const nr = norm(root), nt = norm(target);
      const inside = nt === nr || nt.startsWith(nr.endsWith('/') ? nr : nr + '/');
      if (p.lock === 'fixed' && !inside) { toast('标签已锁定，禁止离开该目录', 'warn'); return; }
      if (p.lock === 'child' && !inside) { toast('标签仅允许进入子目录', 'warn'); return; }
    }
    // 校验通过再离开聚合：内容切到真实目录，但保留聚合来源的标签/智能文件夹名与图标。
    if (p.virtual) {
      p.virtual = null;
      if (!p.aggLabel) { p.name = ''; p.color = ''; }
      renderAllTabBars(); savePane(idx);
    }
    if (!(opts && opts.noHistory)) pushHistory(p, target, null);
    p.path = target;
    p.selected.clear(); p.anchor = null;
    if (!(opts && opts.keepFilter)) {
      p.filter = '';
      const sbFilter = $('#sharedbar .filter-input');
      if (sbFilter && idx === state.active) sbFilter.value = '';
    }
    await refreshPane(idx);
    // refreshPane 可能把 p.path 规范成 data.path；tab 标题取自 path，必须再渲染一次
    renderTabBar(idx);
    savePane(idx);
    updateDisk();
    syncWatch();
    if (idx === state.active) refreshDirTreeForPath();
  }
  // 地址栏/浏览选择框始终在当前标签跳转：先退出原位编辑，再强制同 tab 导航
  // （force 跳过「同目录最多两个标签」限制，避免被误判为需要新开标签）
  async function navigateHere(idx, path) {
    const bar = $('[data-role="pathbar"]', $(`.pane[data-side="${idx}"]`));
    if (bar && bar.classList.contains('editing')) {
      bar.classList.remove('editing');
      renderPathbar(idx, cur(idx).path);
    }
    await navigate(idx, path, { force: true });
  }

  function tabPayload(t) {
    const v = t.virtual ? {
      kind: t.virtual.kind, name: t.virtual.name || '', id: t.virtual.id || '',
      color: t.virtual.color || '', group: t.virtual.group || '', parent: t.virtual.parent || '',
      scope: t.virtual.scope || '', query: t.virtual.query || '',
      returnPath: t.virtual._returnPath || '',
    } : null;
    return { path: t.path,
             history: t.history.map((e) => ({ p: entryPath(e), v: snapVirtual(entryVirtual(e)) })),
             hpos: t.hpos,
             name: t.name || '', color: t.color || '', lock: t.lock || 'none',
             aggLabel: t.aggLabel || null,
             filter: t.filter || '', filterRec: !!t.filterRec, virtual: v,
             sort: normalizeSort(t.sort) };
  }
  function savePane(idx) {
    const pane = state.panes[idx];
    fire('setPaneState', String(idx), JSON.stringify({
      tabs: pane.tabs.map(tabPayload), activeTab: pane.activeTab,
    }));
  }

  // 共享工具栏只有一个，切换激活栏/标签后把它的过滤框、子目录开关同步为该栏状态。
  function syncSharedBar() {
    const sb = $('#sharedbar'); if (!sb) return;
    const t = cur(state.active);
    const input = $('.filter-input', sb), scopeBtn = $('.filter-scope', sb);
    if (input && document.activeElement !== input) input.value = t.filter || '';
    if (scopeBtn) scopeBtn.classList.toggle('on', !!t.filterRec);
    const hiddenBtn = $('[data-sbquick="hidden"]', sb);
    if (hiddenBtn) hiddenBtn.classList.toggle('on', !!state.showHidden);
    updateNavButtons(state.active);
  }

  function setActive(idx) {
    state.active = idx;
    $('#panes').dataset.active = String(idx);
    $$('.pane').forEach((el, i) => el.classList.toggle('focused', i === idx));
    fire('setActivePane', String(idx));
    syncSharedBar();
    updateDisk();
    syncWatch();
    updateStatusDetail(idx);
    refreshDirTreeForPath();
  }

  /* ---------- 多标签页 ---------- */
  function tabTitle(t) {
    if (t.name) return t.name;
    return fileName(t.path) || '主页';
  }
  // 虚拟 tab 的图标跟随来源类型，不再统一用 sparkle
  function virtualIcon(v) {
    if (!v) return '';
    const kind = String(v.kind || '');
    const icon = {
      tag: 'tag', smart: 'sparkle', favset: 'star',
      links: 'link', linkgrp: 'folder', recent: 'clock',
    }[kind] || 'sparkle';
    return ico(icon);
  }
  // 标签行统一度量：目标宽 132px、留白 20px、间距 2px、最多 4 行
  // （比原先 120px / 3 行略宽，标签多时也不会压得太窄）。
  const TAB_TARGET = 132, TAB_PAD = 20, TAB_GAP = 2, TAB_MAX_ROWS = 4;
  function tabBarMetrics(barWidth, slots) {
    const avail = Math.max(120, (barWidth || 480) - TAB_PAD);
    let perRow = Math.max(1, Math.floor((avail + TAB_GAP) / (TAB_TARGET + TAB_GAP)));
    if (Math.ceil(slots / perRow) > TAB_MAX_ROWS) perRow = Math.ceil(slots / TAB_MAX_ROWS);
    return { perRow, tabBasis: `calc((100% - ${TAB_PAD}px - ${(perRow - 1) * TAB_GAP}px) / ${perRow})` };
  }
  function renderTabBar(idx) {
    const bar = $('[data-role="tabbar"]', $(`.pane[data-side="${idx}"]`));
    if (!bar) return;
    bar.innerHTML = '';
    const pane = state.panes[idx];
    // 多行标签条：按可用宽度排，最多四行；超出时压宽而不是继续加行。
    // 方案 A 的视觉（彩色图标块 / 融合激活态）由 CSS 负责，这里只恢复布局计算。
    const slots = Math.max(1, pane.tabs.length);
    const { perRow, tabBasis } = tabBarMetrics(bar.clientWidth || 480, slots);
    bar.style.setProperty('--tab-per-row', String(perRow));
    bar.dataset.perRow = String(perRow);
    pane.tabs.forEach((t, i) => {
      const el = document.createElement('div');
      el.className = 'tab' + (i === pane.activeTab ? ' active' : '');
      el.style.flexBasis = tabBasis;
      el.dataset.tab = String(i);
      // 标签自身给出 tooltip；否则悬停会继承父级 .tabbar 的「双击空白处新建标签」
      el.title = tabTitle(t);
      if (i % perRow === 0) el.setAttribute('data-row-first', '1'); // 行首不画共享分隔线
      if (t.color) {
        // 目录色用于彩色图标块（tab-fav），整枚标签保持中性底。
        el.style.setProperty('--tab-color', t.color);
      }
      const lockIc = t.lock === 'fixed' ? ico('lock') : (t.lock === 'child' ? ico('download') : '');
      const vIc = t.virtual ? virtualIcon(t.virtual) : (t.aggLabel ? virtualIcon(t.aggLabel) : '');
      // 标签 / 收藏 / 智能文件夹等虚拟视图不再叠加前置文件夹图标，只保留自身的语义图标
      const folderIc = vIc ? '' :
        `<span class="tab-fav"${t.color ? ` style="--fav-color:${esc(t.color)}"` : ''}>${ico('folder')}</span>`;
      el.innerHTML =
        folderIc +
        (t.color ? `<span class="tab-dot" style="background:${esc(t.color)}"></span>` : '') +
        (vIc ? `<span class="tab-virtual" title="聚合标签">${vIc}</span>` : '') +
        (lockIc ? `<span class="tab-lock">${lockIc}</span>` : '') +
        `<span class="tab-label">${esc(tabTitle(t))}</span>` +
        `<span class="tab-x" title="关闭">${ico('close')}</span>`;
      el.draggable = true;
      el.addEventListener('click', (e) => {
        if (e.target.closest('.tab-x')) { e.stopPropagation(); closeTab(idx, i); return; }
        if ($('.tab-rename-input', el) || e.detail > 1) return;
        switchTab(idx, i);
      });
      // 双击标签直接原地改名，和 FileMap 一样不弹对话框
      el.addEventListener('dblclick', (e) => {
        if (e.target.closest('.tab-x')) return;
        e.preventDefault(); inlineTabRename(idx, i);
      });
      el.addEventListener('contextmenu', (e) => { e.preventDefault(); showTabMenu(e.clientX, e.clientY, idx, i); });
      el.addEventListener('dragstart', (e) => {
        e.dataTransfer.setData('text/plain', JSON.stringify({ fromPane: idx, fromTab: i }));
        e.dataTransfer.effectAllowed = 'move';
      });
      el.addEventListener('dragover', (e) => e.preventDefault());
      el.addEventListener('drop', (e) => {
        e.preventDefault();
        let d; try { d = JSON.parse(e.dataTransfer.getData('text/plain')); } catch (_) { return; }
        if (d && typeof d.fromTab === 'number') moveTab(d.fromPane, d.fromTab, idx, i);
      });
      bar.appendChild(el);
    });
    // 新建标签入口已移到共享工具栏工具组（data-sbquick="newtab"）；本栏仍支持双击空白新建。
    // 滑动激活胶囊：与 iOS segmented 同一语言，切 tab 时只移动这一枚，不重建标签
    const indicator = document.createElement('div');
    indicator.className = 'tab-indicator';
    indicator.setAttribute('aria-hidden', 'true');
    bar.appendChild(indicator);
    // 双击空白处新建标签；标签自身的 dblclick 留给原地重命名，故在此排除。
    if (!bar.dataset.newBound) {
      bar.dataset.newBound = '1';
      bar.title = '双击空白处新建标签（Ctrl+T）';
      bar.addEventListener('dblclick', (e) => {
        if (e.target.closest('.tab')) return;
        e.preventDefault();
        newTabAt(idx);
      });
    }
    syncTabIndicator(idx, false);
  }
  // 只更新激活胶囊位置；animate=false 用于初始化/整条重建，避免入场滑行
  function syncTabIndicator(idx, animate) {
    const paneEl = $(`.pane[data-side="${idx}"]`);
    const bar = paneEl && $('[data-role="tabbar"]', paneEl);
    if (!bar) return;
    const ind = $('.tab-indicator', bar);
    const active = $('.tab.active', bar);
    if (!ind || !active) return;
    bar.classList.toggle('no-indicator-anim', !animate);
    ind.style.setProperty('--ind-x', active.offsetLeft + 'px');
    ind.style.setProperty('--ind-y', active.offsetTop + 'px');
    ind.style.setProperty('--ind-w', active.offsetWidth + 'px');
    ind.style.setProperty('--ind-h', active.offsetHeight + 'px');
    if (!animate) {
      // 强制布局提交后再恢复过渡，避免下一次切换被误判为无动画
      void ind.offsetWidth;
      bar.classList.remove('no-indicator-anim');
    }
  }
  function renderAllTabBars() { renderTabBar(0); renderTabBar(1); }
  // 只更新胶囊几何，用亚像素 rect 避免整数取整导致的逐帧 1px 阶梯抖动。
  function positionTabIndicator(idx) {
    const bar = $('[data-role="tabbar"]', $(`.pane[data-side="${idx}"]`));
    if (!bar) return;
    const ind = $('.tab-indicator', bar);
    const active = $('.tab.active', bar);
    if (!ind || !active) return;
    const br = bar.getBoundingClientRect(), ar = active.getBoundingClientRect();
    const x = (ar.left - br.left) + 'px', y = (ar.top - br.top) + 'px';
    const w = ar.width + 'px', h = ar.height + 'px';
    if (ind.style.getPropertyValue('--ind-x') !== x) ind.style.setProperty('--ind-x', x);
    if (ind.style.getPropertyValue('--ind-y') !== y) ind.style.setProperty('--ind-y', y);
    if (ind.style.getPropertyValue('--ind-w') !== w) ind.style.setProperty('--ind-w', w);
    if (ind.style.getPropertyValue('--ind-h') !== h) ind.style.setProperty('--ind-h', h);
  }
  // 与 renderTabBar 同公式；targetWidth 省略时取当前栏宽。
  // 动画起点按终态栏宽一次定好 perRow / flexBasis / 行首标记，随后百分比随栏宽连续缩放，不重建 DOM。
  function updateTabBarLayout(idx, targetWidth) {
    const bar = $('[data-role="tabbar"]', $(`.pane[data-side="${idx}"]`));
    if (!bar) return;
    const tabs = $$('.tab', bar);
    if (!tabs.length) return;
    const slots = tabs.length;
    const { perRow, tabBasis } = tabBarMetrics(targetWidth || bar.clientWidth || 480, slots);
    if (bar.dataset.perRow !== String(perRow)) {
      bar.dataset.perRow = String(perRow);
      bar.style.setProperty('--tab-per-row', String(perRow));
      tabs.forEach((el, i) => {
        el.style.flexBasis = tabBasis;
        if (i % perRow === 0) el.setAttribute('data-row-first', '1');
        else el.removeAttribute('data-row-first');
      });
    }
    positionTabIndicator(idx);
  }

  // 标签原地重命名：双击标签或右键菜单都走这里，不弹对话框
  function inlineTabRename(idx, i) {
    const paneEl = $(`.pane[data-side="${idx}"]`);
    const tabEl = $(`.tab[data-tab="${i}"]`, paneEl);
    if (!tabEl) return;
    const label = $('.tab-label', tabEl);
    if (!label || $('.tab-rename-input', tabEl)) return;
    const t = state.panes[idx].tabs[i];
    const input = document.createElement('input');
    input.className = 'tab-rename-input';
    input.value = t.name || tabTitle(t);
    label.replaceWith(input);
    input.focus(); input.select();
    let done = false;
    const finish = (commit) => {
      if (done) return; done = true;
      if (commit) t.name = input.value.trim();
      renderTabBar(idx); savePane(idx);
    };
    input.addEventListener('keydown', (e) => {
      e.stopPropagation();
      if (e.key === 'Enter') { e.preventDefault(); finish(true); }
      else if (e.key === 'Escape') { e.preventDefault(); finish(false); }
    });
    input.addEventListener('click', (e) => e.stopPropagation());
    input.addEventListener('blur', () => finish(true));
  }

  async function switchTab(idx, i) {
    const pane = state.panes[idx];
    if (i < 0 || i >= pane.tabs.length) return;
    pane.activeTab = i;
    // setActive 内会 syncWatch：后端轮询只跟着两栏「当前可见」目录走。
    setActive(idx);
    // 不重建标签 DOM：只切换 active 类并让滑动胶囊滑过去，
    // 另一侧完全不重绘，也不会出现「点这边、那边选中项跳一下」。
    const bar = $('[data-role="tabbar"]', $(`.pane[data-side="${idx}"]`));
    if (bar) {
      $$('.tab', bar).forEach((el) => {
        el.classList.toggle('active', Number(el.dataset.tab) === i);
      });
      syncTabIndicator(idx, true);
    }
    const t = pane.tabs[i];
    if (t && t.virtual) {
      // 隐藏期间的数据中心/目录变化只打了标记，切回来才真正重建聚合条目。
      if (t.virtualStale) {
        await hydrateViewEntries(t.virtual, t);
        t.virtualStale = false;
      }
      t.dirStale = false;
      renderVirtual(idx);
    } else {
      await refreshPane(idx);
      t.dirStale = false;
    }
    savePane(idx);
  }
  // 同一目录允许开多个标签：每个标签的筛选/排序/视图/选中项彼此独立（与 Finder 一致）。
  // 旧版限制「同目录最多 2 个」会把第三次新建改成切换已有标签，表现为「点 tab 没用 / 新建被禁止」，已移除。
  // 保留该函数仅用于兼容历史调用点，不再裁剪任何标签。
  function enforceTabLimit(idx) { return false; }
  async function newTabAt(idx, path, opts) {
    const pane = state.panes[idx];
    const target = path || cur(idx).path || boot.home;
    // 同路径重复标签也照常新建；靠各自的筛选/视图/排序与标签位置区分，不再静默改写用户意图。
    pane.tabs.splice(pane.activeTab + 1, 0, newTab(target));
    pane.activeTab += 1;
    renderAllTabBars();
    await refreshPane(idx);
    syncWatch();
    savePane(idx);
    return pane.activeTab;
  }
  async function closeTab(idx, i) {
    const pane = state.panes[idx];
    const t = pane.tabs[i];
    if (t && t.lock === 'fixed') {
      toast('该标签已锁定目录，无法关闭', 'warn'); return;
    }
    if (pane.tabs.length <= 1) { toast('至少保留一个标签', 'warn'); return; }
    pane.tabs.splice(i, 1);
    if (pane.activeTab >= pane.tabs.length) pane.activeTab = pane.tabs.length - 1;
    else if (i < pane.activeTab) pane.activeTab--;
    renderAllTabBars();
    if (idx === state.active) {
      const t = cur(idx);
      if (t && t.virtual) {
        if (t.virtualStale) {
          await hydrateViewEntries(t.virtual, t);
          t.virtualStale = false;
        }
        renderVirtual(idx);
      } else await refreshPane(idx);
    }
    syncWatch();
    savePane(idx);
  }
  // 批量关闭：shouldClose(j, n) 决定是否关闭第 j 个标签，跳过 fixed 锁定项，
  // 且始终至少保留一个标签。返回实际关闭数量，供 toast 提示。
  async function closeTabsMatching(idx, shouldClose) {
    const pane = state.panes[idx];
    const total = pane.tabs.length;
    const doomed = [];
    for (let j = 0; j < total; j++) {
      if (pane.tabs[j].lock === 'fixed') continue; // 锁定目录不可关
      if (shouldClose(j, total)) doomed.push(j);
    }
    // 至少保留一个：若会把所有标签关光，保留当前激活项
    if (doomed.length >= total) {
      const keepAct = pane.activeTab;
      doomed.length = 0;
      for (let j = 0; j < total; j++) if (j !== keepAct) doomed.push(j);
    }
    if (!doomed.length) { toast('没有可关闭的标签', 'warn'); return 0; }
    // 倒序删除，避免索引位移
    doomed.sort((a, b) => b - a).forEach((j) => pane.tabs.splice(j, 1));
    // 激活项若被关：落到仍存在的最近位置；否则按删除数前移
    const stillThere = doomed.filter((j) => j < pane.activeTab).length;
    pane.activeTab = Math.max(0, Math.min(pane.tabs.length - 1, pane.activeTab - stillThere));
    renderAllTabBars();
    if (idx === state.active) {
      const t = cur(idx);
      if (t && t.virtual) {
        if (t.virtualStale) { await hydrateViewEntries(t.virtual, t); t.virtualStale = false; }
        renderVirtual(idx);
      } else await refreshPane(idx);
    }
    syncWatch(); savePane(idx);
    return doomed.length;
  }
  async function moveTab(fromPane, fromIdx, toPane, toIdx) {
    if (fromPane === toPane) {
      const pane = state.panes[fromPane];
      const [t] = pane.tabs.splice(fromIdx, 1);
      pane.tabs.splice(toIdx, 0, t);
      if (pane.activeTab === fromIdx) pane.activeTab = toIdx;
      savePane(fromPane);
    } else {
      // 拖到另一栏
      const src = state.panes[fromPane], dst = state.panes[toPane];
      const [t] = src.tabs.splice(fromIdx, 1);
      dst.tabs.splice(Math.min(toIdx, dst.tabs.length), 0, t);
      if (src.activeTab >= src.tabs.length) src.activeTab = src.tabs.length - 1;
      dst.activeTab = Math.min(toIdx, dst.tabs.length - 1);
      enforceTabLimit(toPane);
      savePane(fromPane); savePane(toPane);
    }
    renderAllTabBars();
    await refreshVisibleAfterTabChange(fromPane);
    await refreshVisibleAfterTabChange(toPane);
    syncWatch();
  }
  let _tabMenuPos = { x: 200, y: 100 };
  function showTabMenu(x, y, idx, i) {
    _tabMenuPos = { x, y };
    const pane = state.panes[idx], t = pane.tabs[i];
    const menu = $('#contextMenu');
    menu.innerHTML = ''; menu.classList.remove('tag-menu', 'swatch-menu');
    const items = [
      { ico: 'edit', label: '重命名标签', act: 'rename' },
      { ico: 'tag', label: '标签颜色', act: 'color' },
      { sep: true },
      { ico: (t.lock === 'none' ? 'unlock' : 'lock'), label: (t.lock === 'none' ? '锁：仅子目录' : (t.lock === 'child' ? '锁：禁止离开' : '解锁')), act: 'lock' },
      { sep: true },
      { ico: 'plus', label: '新标签页', act: 'new' },
      { sep: true },
      { ico: 'close', label: '关闭标签', act: 'close' },
      { ico: 'close', label: '关闭左侧标签', act: 'close-left' },
      { ico: 'close', label: '关闭右侧标签', act: 'close-right' },
      { ico: 'close', label: '关闭其他标签', act: 'close-others' },
    ];
    items.forEach((it) => {
      if (it.sep) { const s = document.createElement('div'); s.className = 'msep'; menu.appendChild(s); return; }
      const el = document.createElement('div'); el.className = 'mi';
      el.innerHTML = menuLabelHtml(it);
      el.addEventListener('click', (ev) => {
        // 菜单项点击后会同步重建菜单；不阻止冒泡的话 document 的「点空白关闭」
        // 会把刚弹出的色板关掉，表现为「标签颜色无法修改」。
        ev.stopPropagation();
        menu.style.display = 'none'; tabAction(it.act, idx, i);
      });
      menu.appendChild(el);
    });
    placeMenu(menu, x, y, 180);
  }
  function tabAction(act, idx, i) {
    const pane = state.panes[idx], t = pane.tabs[i];
    switch (act) {
      case 'rename': inlineTabRename(idx, i); break;
      case 'color': showTabColorSwatches(idx, i); break;
      case 'lock':
        t.lock = t.lock === 'none' ? 'child' : (t.lock === 'child' ? 'fixed' : 'none');
        renderAllTabBars(); savePane(idx);
        toast('导航锁：' + ({ none: '不锁', child: '仅子目录', fixed: '禁止离开' }[t.lock]));
        break;
      case 'new': newTabAt(idx); break;
      case 'close': closeTab(idx, i); break;
      case 'close-left':
        closeTabsMatching(idx, (j) => j < i).then((n) => toast(n ? `已关闭左侧 ${n} 个标签` : '左侧无可关闭标签', n ? 'info' : 'warn'));
        break;
      case 'close-right':
        closeTabsMatching(idx, (j) => j > i).then((n) => toast(n ? `已关闭右侧 ${n} 个标签` : '右侧无可关闭标签', n ? 'info' : 'warn'));
        break;
      case 'close-others':
        closeTabsMatching(idx, (j) => j !== i).then((n) => toast(n ? `已关闭其他 ${n} 个标签` : '没有其他标签', n ? 'info' : 'warn'));
        break;
    }
  }

  // Tab 颜色：右键后直接点色块修改，无需弹输入框
  function showTabColorSwatches(idx, i) {
    const menu = $('#contextMenu');
    const colors = [...APPLE_COLOR_VALUES, ''];
    menu.innerHTML = ''; menu.classList.remove('tag-menu'); menu.classList.add('swatch-menu');
    // 用户要求：色板只显示色块，不要多余文字
    const row = document.createElement('div'); row.className = 'swatch-row';
    colors.forEach((c) => {
      const b = document.createElement('button');
      b.className = 'swatch' + (c === '' ? ' swatch-none' : '');
      if (c) b.style.background = c; else b.textContent = '✕';
      b.title = c || '无颜色';
      b.onclick = (ev) => {
        ev.stopPropagation();
        menu.style.display = 'none';
        state.panes[idx].tabs[i].color = c;
        renderAllTabBars(); savePane(idx);
        toast(c ? '已改标签颜色' : '已清除标签颜色');
      };
      row.appendChild(b);
    });
    menu.appendChild(row);
    const z = uiZoom();
    menu.style.left = (Math.min(_tabMenuPos.x, window.innerWidth - 250) / z) + 'px';
    menu.style.top = (Math.min(_tabMenuPos.y, window.innerHeight - 90) / z) + 'px';
    menu.style.display = 'block';
  }

  /* ---------- 选择 ---------- */
  function selectOnly(idx, path) {
    const p = cur(idx);
    p.selected.clear(); p.selected.add(path); p.anchor = path;
    syncSelection(idx);
  }
  function selectRange(idx, path) {
    const p = cur(idx);
    // 用完整数据而非已渲染的 DOM 行，窗口化后跨页范围选择仍然正确
    const paths = listEntries(idx).map(e => e.path);
    const a = p.anchor ? paths.indexOf(p.anchor) : -1;
    const b = paths.indexOf(path);
    p.selected.clear();
    if (a < 0 || b < 0) { p.selected.add(path); }
    else {
      const [s, e] = a < b ? [a, b] : [b, a];
      for (let i = s; i <= e; i++) p.selected.add(paths[i]);
    }
    syncSelection(idx);
  }
  function toggleSelect(idx, path) {
    const p = cur(idx);
    if (p.selected.has(path)) p.selected.delete(path);
    else { p.selected.add(path); p.anchor = path; }
    syncSelection(idx);
  }
  // Ctrl+A：全选当前栏（用完整数据而非已渲染行，窗口化大目录也能一次选全）
  function selectAllCurrent() {
    const idx = state.active;
    const paths = listEntries(idx).map(e => e.path);
    const p = cur(idx);
    p.selected.clear();
    paths.forEach(path => p.selected.add(path));
    if (paths.length) p.anchor = paths[paths.length - 1];
    syncSelection(idx);
    if (paths.length) toast('已全选 ' + paths.length + ' 项');
  }
  // 右侧信息栏头部图标：折角文档 + 类型胶囊（无外框），与列表图标共用同一套语义分色。
  // 文件夹 / 虚拟链接用专属图形；后缀最多 4 字母，胶囊宽度随字符收敛不溢出。
  function infoHeroIcon(e) {
    if (e.isDir) {
      const c = getDirColor(e.path) || 'var(--accent)';
      return `<svg class="ip-doc-ic k-blue" viewBox="0 0 54 54" aria-hidden="true">` +
        `<path d="M7 16.5a3 3 0 0 1 3-3h10.6a2.5 2.5 0 0 1 1.9.9l2.1 2.5H44a3 3 0 0 1 3 3v21a3 3 0 0 1-3 3H10a3 3 0 0 1-3-3Z" fill="${esc(c)}" opacity=".92"/>` +
        `<path d="M7 23.5a2 2 0 0 1 2-2h36a2 2 0 0 1 2 2v18a3 3 0 0 1-3 3H10a3 3 0 0 1-3-3Z" fill="${esc(c)}"/>` +
        `<path d="M7 25.5a2 2 0 0 1 2-2h36a2 2 0 0 1 2 2v1H7Z" fill="#fff" opacity=".26"/>` +
        `</svg>`;
    }
    if (e.isLink) {
      return `<svg class="ip-doc-ic k-blue" viewBox="0 0 54 54" aria-hidden="true">` +
        `<circle cx="27" cy="27" r="17" class="ip-ic-halo"/>` +
        `<circle cx="27" cy="27" r="13" class="ip-ic-ring"/>` +
        `<path d="M24.5 29.5 29.5 24.5M26 22.5l1.8-1.8a3.6 3.6 0 0 1 5.1 5.1l-1.8 1.8M28 31.5l-1.8 1.8a3.6 3.6 0 0 1-5.1-5.1l1.8-1.8" class="ip-ic-link"/>` +
        `</svg>`;
    }
    const label = typeLabel(e.name || '');
    const pillW = Math.max(16, label.length * 5.2 + 7);
    const pillX = 45 - pillW;
    return `<svg class="ip-doc-ic ${fileKindClass(e.name || '')}" viewBox="0 0 54 54" aria-hidden="true">` +
      `<path d="M14 8a2.5 2.5 0 0 1 2.5-2.5h12.2a2.5 2.5 0 0 1 1.77.73l7.3 7.3a2.5 2.5 0 0 1 .73 1.77V43.5A2.5 2.5 0 0 1 36 46H16.5A2.5 2.5 0 0 1 14 43.5Z" class="ip-ic-paper"/>` +
      `<path d="M29 5.2V12a2.2 2.2 0 0 0 2.2 2.2h7.1Z" class="ip-ic-fold"/>` +
      `<path d="M29 5.2V12a2.2 2.2 0 0 0 2.2 2.2h7.1" class="ip-ic-foldline"/>` +
      `<line x1="19" y1="22" x2="33" y2="22" class="ip-ic-rule-accent"/>` +
      `<line x1="19" y1="27" x2="30" y2="27" class="ip-ic-rule"/>` +
      `<line x1="19" y1="32" x2="26" y2="32" class="ip-ic-rule"/>` +
      `<rect x="${pillX.toFixed(1)}" y="34" width="${pillW.toFixed(1)}" height="11" rx="5.5" class="ip-ic-pill"/>` +
      `<text x="${(pillX + pillW / 2).toFixed(1)}" y="41.4" text-anchor="middle" class="ip-ic-pill-txt">${esc(label)}</text>` +
      `</svg>`;
  }
  // 单栏右侧信息栏：读取当前激活栏首个选中项，展示种类/大小/修改日期/标签/收藏与常用操作。
  // 双栏由 CSS 隐藏不占位，切回单栏自动出现；按钮全部复用 runAction 的真实文件操作。
  function infoEntry(idx) {
    const p = cur(idx);
    if (!p) return null;
    const paths = Array.from(p.selected || []);
    if (!paths.length) return null;
    const want = String(paths[0]).toLowerCase();
    const pools = [p.entries, p._listEntries, p.filterResults, vcur(idx) && vcur(idx).entries];
    for (const arr of pools) {
      if (!arr) continue;
      const e = arr.find(x => x && String(x.path || '').toLowerCase() === want);
      if (e) return e;
    }
    return { name: fileName(paths[0]), path: paths[0], sizeText: '', mtimeText: '', ext: '' };
  }
  function renderInfoFoot(e, sizeLabel) {
    const host = $('#infoPane');
    const foot = host && host.querySelector('.ip-foot');
    if (!foot) return;
    if (!e) {
      foot.innerHTML = `<span>选中文件以查看详情</span>` +
        `<span class="ipf-acts"><span class="ipf-sub">单栏信息</span></span>`;
      return;
    }
    const name = e.name || fileName(e.path || '');
    foot.innerHTML =
      `<span class="ipf-name" title="${esc(name)}">${esc(name)}</span>` +
      `<span class="ipf-sub">${esc(sizeLabel || '文件')}</span>` +
      `<span class="ipf-acts">` +
        `<button class="ipf-btn primary" type="button" data-ipact="open">打开</button>` +
        `<button class="ipf-btn" type="button" data-ipact="view">速览</button>` +
        `<button class="ipf-btn" type="button" data-ipact="rename">重命名</button>` +
      `</span>`;
  }
  function infoScrollHost() {
    const host = $('#infoPane');
    if (!host) return null;
    let scroll = host.querySelector('.ip-scroll');
    if (!scroll) {
      scroll = document.createElement('div');
      scroll.className = 'ip-scroll';
      host.appendChild(scroll);
      const foot = document.createElement('div');
      foot.className = 'ip-foot';
      host.appendChild(foot);
      host.dataset.foot = '1';
    }
    return scroll;
  }
  function renderInfoPane() {
    const host = $('#infoPane');
    if (!host || state.layout !== 'single') return;
    const scroll = infoScrollHost();
    const idx = state.active;
    const e = infoEntry(idx);
    const path = e && e.path;
    if (!e || !path) {
      scroll.innerHTML = `<div class="ip-empty">${ico('eye')}<div>选中文件后显示信息</div></div>`;
      renderInfoFoot(null, '');
      return;
    }
    const p = cur(idx);
    const marks = fileTagsFor(path);
    const tagNames = marks.map(m => typeof m === 'string' ? m : (m && m.t) || '').filter(Boolean);
    const favInfo = favoriteInfoFor(path);
    const dirDesc = String(getMeta('dir', norm(path)).desc || '').trim();
    const desc = favInfo.desc || dirDesc;
    const kind = e.isDir ? '文件夹' : (e.isLink ? '链接' : (e.ext ? typeLabel(e.name) : '文件'));
    const selCount = p && p.selected ? p.selected.size : 0;
    const tagHtml = tagNames.length
      ? tagNames.map((n) => {
          const color = (state.data.tagDefs[n] || {}).color || 'var(--accent)';
          return `<span class="ip-tag"><i class="ip-tag-dot" style="background:${esc(color)}"></i>${esc(n)}</span>`;
        }).join('')
      : '<span class="ip-none">无标签</span>';
    const favName = favInfo.fav ? (favInfo.fav.name || displayName(path, state.data.links)) : '';
    const favRows = (favInfo.fav ? `<dt>收藏名称</dt><dd>${esc(favName)}</dd>` : '') +
      (favInfo.sets.length
        ? `<dt>所属收藏集</dt><dd class="ip-sets">${favInfo.sets.map((n) =>
            `<button type="button" class="ip-set" data-ipset="${esc(n)}" title="打开收藏集：${esc(n)}">${esc(n)}</button>`
          ).join('')}</dd>`
        : '');
    const favBody = favRows ? `<dl class="ip-kv">${favRows}</dl>` : '<span class="ip-none">未收藏</span>';
    scroll.innerHTML =
      `<div class="ip-head">` +
        `<div class="ip-hero">${infoHeroIcon(e)}</div>` +
        `<div class="ip-head-txt">` +
          `<div class="ip-name" title="${esc(e.name)}">${esc(e.name)}</div>` +
          `<div class="ip-path" title="${esc(path)}">${esc(path)}</div>` +
          (favInfo.fav ? `<div class="ip-fav-badge">${ico('star')}已收藏</div>` : '') +
        `</div>` +
      `</div>` +
      `<div class="ip-card"><h5>信息</h5><dl class="ip-kv">` +
        `<dt>种类</dt><dd>${esc(kind)}</dd>` +
        `<dt>大小</dt><dd>${esc(e.isDir ? '—' : (e.sizeText || humanSize(Number(e.size) || 0)))}</dd>` +
        `<dt>修改日期</dt><dd>${esc(e.mtimeText || '—')}</dd>` +
      `</dl></div>` +
      `<div class="ip-card"><div class="ip-sec-hd"><h5>标签</h5>` +
        `<button class="ip-add" type="button" data-ipact="tag">＋ 打标签</button></div>` +
        `<div class="ip-tags">${tagHtml}</div></div>` +
      `<div class="ip-card"><div class="ip-sec-hd"><h5>收藏</h5>` +
        `<button class="ip-add" type="button" data-ipact="fav">＋ 收藏</button></div>` +
        `<div class="ip-fav-body">${favBody}</div>` +
        (favInfo.desc ? `<div class="ip-desc">${esc(favInfo.desc)}</div>` : '') +
      `</div>` +
      (!favInfo.desc && dirDesc ? `<div class="ip-card"><h5>备注</h5><div class="ip-desc">${esc(dirDesc)}</div></div>` : '') +
      (selCount > 1 ? `<div class="ip-multi">已选中 ${selCount} 项，以下操作仅作用于第一项</div>` : '') +
      `<div class="ip-actions">` +
        `<button class="ip-btn primary" type="button" data-ipact="open">打开</button>` +
        `<button class="ip-btn" type="button" data-ipact="view">速览</button>` +
        `<button class="ip-btn" type="button" data-ipact="rename">重命名</button>` +
        `<button class="ip-btn danger" type="button" data-ipact="trash">移到废纸篓</button>` +
      `</div>`;
    renderInfoFoot(e, e.isDir ? '文件夹' : (e.sizeText || humanSize(Number(e.size) || 0)));
    $$('[data-ipact], [data-ipset]', host).forEach((btn) => btn.addEventListener('click', () => {
      const act = btn.dataset.ipact;
      if (act === 'tag') { showTagMenu(btn, 0, [path]); return; }
      if (act === 'fav') { showFavTargetMenu(btn, [path]); return; }
      const setName = btn.dataset.ipset;
      if (setName) { openFavSetView(setName, state.data.favSets[setName] || []); return; }
      runAction(act, path);
    }));
  }

  // 人类可读体积
  // 每栏状态条独立展示项数/文件夹/文件/选中体积；底部单行只留临时状态与路径。
  function updateStatusDetail(idx) {
    const p = cur(idx);
    const sel = Array.from(p.selected);
    const entries = p.entries || [];
    const byPath = {};
    entries.forEach(e => { byPath[e.path.toLowerCase()] = e; });
    let selSize = 0, dirs = 0, files = 0;
    entries.forEach(e => {
      if (e.isDir) dirs++; else files++;
    });
    sel.forEach(sp => {
      const e = byPath[sp.toLowerCase()];
      if (e && !e.isDir) selSize += Number(e.size) || 0;
    });
    const nAll = entries.length, nSel = sel.length;
    const paneStatus = $(`.pane[data-side="${idx}"] [data-role="status"]`);
    if (paneStatus) {
      const left = `<span class="ps-count"><b>${nAll}</b> 项</span>` +
                   `<span class="ps-sep"></span>` +
                   `<span class="ps-sub">文件夹 <b>${dirs}</b></span>` +
                   `<span class="ps-sub">文件 <b>${files}</b></span>`;
      const right = nSel
        ? `<span class="ps-sel">选中 <b>${nSel}</b> 项 · <b>${humanSize(selSize)}</b></span>`
        : '';
      paneStatus.innerHTML = `<span class="ps-left">${left}</span>` +
                             (right ? `<span class="ps-right">${right}</span>` : '');
    }
    if (idx === state.active) {
      const pathBadge = $('#pathBadge');
      if (pathBadge) { pathBadge.textContent = p.path || ''; pathBadge.title = p.path || ''; }
      renderInfoPane();
    }
  }
  function syncSelection(idx) {
    const p = cur(idx);
    $$('.row', $('[data-role="filelist"]', $(`.pane[data-side="${idx}"]`))).forEach((row) => {
      const chosen = p.selected.has(row.dataset.path);
      row.classList.toggle('selected', chosen);
      row.setAttribute('aria-selected', chosen ? 'true' : 'false');
    });
    updateStatusDetail(idx);
  }
  function selectedPaths(idx) {
    return Array.from(cur(idx == null ? state.active : idx).selected);
  }

  /* ---------- 文件操作 ---------- */
  function needSelection() {
    const paths = selectedPaths();
    if (!paths.length) { toast('请先选择文件', 'warn'); return null; }
    return paths;
  }

  async function doPaste() {
    if (denyVirtualWrite('粘贴')) return;
    if (!state.clip) { toast('剪贴板为空', 'warn'); return; }
    const dst = cur(state.active).path;
    state.busy = true;
    setStatus('正在' + (state.clip.mode === 'cut' ? '移动' : '复制') + '…');
    await trackJob(call('copyMove', JSON.stringify(state.clip.paths), dst, state.clip.mode), {
      op: state.clip.mode === 'cut' ? '移动' : '复制', sources: state.clip.paths, dst,
    });
    if (state.clip.mode === 'cut') state.clip = null;
  }

  async function doRename(path) {
    const target = path || selectedPaths()[0];
    if (!target) { toast('请先选择一项', 'warn'); return; }
    const vLink = virtualLinkAt(state.active, target);
    if (vLink) { promptLink(vLink); return; }
    if (!virtualEntryEditable(state.active, target)) { toast('该项不能重命名', 'warn'); return; }
    openDialog({
      title: '重命名',
      desc: '输入新名称：',
      value: fileName(target),
      onOk: async (val) => {
        const r = await call('renamePath', target, val);
        if (r && r.ok) {
          toast('已重命名');
          if (vcur(state.active)) await refreshVirtualView(state.active);
        } else toast((r && r.error) || '重命名失败', 'error');
      },
    });
  }

  // 慢双击触发的行内改名（F2 仍保留对话框，与 FileMap 一致）
  function inlineRowRename(idx, path, row) {
    const vLink = virtualLinkAt(idx, path);
    if (vLink) { promptLink(vLink); return; }
    if (!virtualEntryEditable(idx, path)) { toast('该项不能重命名', 'warn'); return; }
    const label = $('.r-name .label', row);
    if (!label || $('.row-rename-input', row)) return;
    const input = document.createElement('input');
    input.className = 'row-rename-input';
    input.value = fileName(path);
    label.replaceWith(input);
    input.focus();
    const dot = input.value.lastIndexOf('.');
    input.setSelectionRange(0, dot > 0 ? dot : input.value.length);
    let done = false;
    // 聚合视图改名后需重建条目，否则聚合列表仍显示旧路径（幽灵行）
    const afterRename = () => (vcur(idx) ? refreshVirtualView(idx) : refreshPane(idx, true));
    const finish = async (commit) => {
      if (done) return; done = true;
      const v = (input.value || '').trim();
      if (commit && v && v !== fileName(path)) {
        const r = await call('renamePath', path, v);
        if (r && r.ok) { toast('已重命名'); await afterRename(); return; }
        toast((r && r.error) || '重命名失败', 'error');
      }
      await afterRename();
    };
    input.addEventListener('keydown', (e) => {
      e.stopPropagation();
      if (e.key === 'Enter') { e.preventDefault(); finish(true); }
      else if (e.key === 'Escape') { e.preventDefault(); finish(false); }
    });
    input.addEventListener('click', (e) => e.stopPropagation());
    input.addEventListener('dblclick', (e) => e.stopPropagation());
    input.addEventListener('blur', () => finish(true));
  }

  async function doMkdir() {
    if (denyVirtualWrite('新建文件夹')) return;
    const parent = cur(state.active).path;
    openDialog({
      title: '新建文件夹', desc: '文件夹名称：', value: '新建文件夹',
      onOk: async (val) => {
        const r = await call('mkdir', parent, val);
        if (r && r.ok) toast('已创建'); else toast((r && r.error) || '创建失败', 'error');
      },
    });
  }

  function doTrash(purge) {
    const paths = needSelection(); if (!paths) return;
    // 删除与永久删除一律点确认按钮才执行；确认框只有说明和按钮，
    // 不再提供输入框（永久删除旧的「输入确认」方式已去掉）。
    openDialog({
      title: purge ? '永久删除' : '删除到回收站',
      danger: !!purge,
      okText: purge ? '永久删除' : '删除',
      noField: true,
      desc: purge
        ? `确定永久删除 ${paths.length} 项？此操作不可恢复，也不会进入回收站。`
        : `确定将 ${paths.length} 项移入回收站？`,
      onOk: async () => {
        const r = purge
          ? await call('purgePaths', JSON.stringify(paths))
          : await call('trashPaths', JSON.stringify(paths));
        toast(r && r.ok ? (purge ? '已永久删除' : '已移入回收站')
                       : ((r && r.error) || '删除失败'), r && r.ok ? '' : 'error');
        cur(state.active).selected.clear();
        syncSelection(state.active);
      },
    });
  }

  function doZip() {
    if (denyVirtualWrite('压缩')) return;
    const paths = needSelection(); if (!paths) return;
    const parent = cur(state.active).path;
    openDialog({
      title: '压缩为 ZIP', desc: '压缩包文件名：', value: '归档.zip',
      onOk: async (val) => {
        const name = /\.zip$/i.test(val) ? val : val + '.zip';
        const zipDst = parent.replace(/\\$/, '') + '\\' + name;
        await trackJob(call('zipPaths', JSON.stringify(paths), zipDst), {
          op: '压缩', sources: paths, dst: zipDst,
        });
      },
    });
  }

  function doUnzip() {
    if (denyVirtualWrite('解压缩')) return;
    const paths = needSelection(); if (!paths) return;
    const zipPath = paths[0];
    const dst = cur(state.active).path;
    trackJob(call('unzipTo', zipPath, dst), { op: '解压缩', sources: [zipPath], dst });
  }

  async function doMd5() {
    const paths = needSelection(); if (!paths) return;
    const r = await call('md5File', paths[0]);
    if (r && r.ok) {
      openDialog({ title: 'MD5 校验', desc: fileName(paths[0]), value: r.md5, readonly: true, okText: '关闭' });
    } else toast('无法计算 MD5', 'error');
  }

  /* ---------- 进度：统一汇入底部「任务」Tab ---------- */
  const jobs = new Map();
  const jobMeta = new Map();  // jobId -> {op, sources, dst, query, scope, start}
  function namesDesc(paths, limit) {
    const names = (paths || []).map(fileName).filter(Boolean);
    const n = limit || 4;
    return names.length <= n ? names.join('、') : names.slice(0, n).join('、') + ` 等 ${names.length} 项`;
  }
  function jobText(m) {
    if (!m) return '';
    const parts = [];
    if (m.sources && m.sources.length) parts.push('来源 ' + namesDesc(m.sources));
    if (m.dst) parts.push('目标 ' + m.dst);
    if (m.query) parts.push('条件 ' + m.query);
    if (m.scope) parts.push('范围 ' + m.scope);
    return parts.join(' · ');
  }
  // 提交异步任务时登记来源/目标，进度与完成记录都展示明细而非「复制 3 项」
  function trackJob(promise, meta) {
    return promise.then((r) => {
      if (r && r.jobId) {
        jobMeta.set(r.jobId, Object.assign({ start: Date.now() }, meta));
        applyJobMeta(r.jobId);
      }
      return r;
    });
  }
  function applyJobMeta(jobId) {
    const m = jobMeta.get(jobId), row = jobs.get(jobId);
    if (!m || !row) return;
    const desc = jobText(m);
    $('.bp-op', row).textContent = m.op || '任务';
    $('.bp-name', row).textContent = desc || m.op || '处理中';
    row.title = [m.op, desc].filter(Boolean).join(' · ');
  }
  function syncJobBadge() {
    const b = $('#bpJobsBadge');
    if (b) { b.textContent = String(jobs.size); b.hidden = jobs.size === 0; }
    updateBpFoot();
  }
  function onJobProgress(jobId, done, total, current) {
    let row = jobs.get(jobId);
    if (!row) {
      row = document.createElement('div');
      row.className = 'bp-item';
      row.dataset.job = jobId;
      row.innerHTML = '<span>◌</span><span class="bp-op"></span><span class="bp-name"></span>' +
        '<span class="bp-track"><i></i></span><span class="bp-meta"></span>' +
        '<button class="bp-btn stop" data-cancel="1">取消</button>';
      const list = $('#jobList');
      if (list) list.prepend(row);
      jobs.set(jobId, row);
      syncJobBadge();
      applyJobMeta(jobId);
    }
    const m = jobMeta.get(jobId);
    const desc = jobText(m);
    const pct = total ? Math.round(done * 100 / total) : 0;
    $('.bp-name', row).textContent = desc || current || '处理中';
    row.title = [m && m.op, desc, current ? '当前 ' + current : ''].filter(Boolean).join(' · ');
    $('.bp-track i', row).style.width = pct + '%';
    $('.bp-meta', row).textContent = pct + '%';
  }
  function onJobFinished(jobId, ok, message) {
    const row = jobs.get(jobId);
    if (row) { row.remove(); jobs.delete(jobId); }
    const m = jobMeta.get(jobId) || {};
    jobMeta.delete(jobId);
    const elapsed = m.start ? ((Date.now() - m.start) / 1000).toFixed(1) + 's' : '';
    const desc = jobText(m);
    const rec = document.createElement('div');
    rec.className = 'bp-item done';
    rec.innerHTML = '<span>' + (ok ? '✓' : '✕') + '</span><span class="bp-op"></span>' +
      '<span class="bp-name"></span><span class="bp-meta"></span>';
    $('.bp-op', rec).textContent = m.op || (ok ? '任务完成' : '任务失败');
    $('.bp-name', rec).textContent = desc || message || (ok ? '任务完成' : '任务失败');
    $('.bp-meta', rec).textContent = [message || (ok ? '完成' : '失败'), elapsed].filter(Boolean).join(' · ');
    rec.title = [m.op, desc, message, elapsed].filter(Boolean).join(' · ');
    const list = $('#jobList');
    if (list) {
      list.appendChild(rec);
      while (list.children.length > 30) list.firstElementChild.remove();
    }
    syncJobBadge();
    if (message) toast(message, ok ? '' : 'warn');
    if (ok) setStatus(message || '完成');
    state.busy = false;
    // 文件操作完成后重新对齐监视列表，避免新目录脱离轮询或失效目录残留
    syncWatch();
  }

  /* ---------- 对话框 ---------- */
  let _dlgEsc = null;
  function clearModalEsc() {
    if (_dlgEsc) { document.removeEventListener('keydown', _dlgEsc, true); _dlgEsc = null; }
  }
  function openDialog(opts) {
    const host = $('#modalHost');
    clearModalEsc();
    host.innerHTML = '';
    const scrim = document.createElement('div'); scrim.className = 'scrim';
    const dlg = document.createElement('div'); dlg.className = 'dialog' + (opts.large ? ' dialog-large' : '');
    // multiline：命令输出等长文本用 textarea 多行展示（原来单行 input 会被挤成一行 + 乱码）
    // noField：纯确认框（删除类）只显示说明和按钮，不给输入框/无需键入确认
    const field = opts.noField ? ''
      : (opts.multiline
        ? `<textarea class="dlg-text" rows="${opts.rows || 12}" ${opts.readonly ? 'readonly' : ''}>${esc(opts.value || '')}</textarea>`
        : `<input type="text" ${opts.readonly ? 'readonly' : ''} value="${esc(opts.value || '')}">`);
    // select：统一「新建收藏/新建标签」这类需要先选类型或父级的场景。
    // 支持单个对象（旧调用）或数组（多个下拉），顺序与 options 一致。
    const selectDefs = opts.select
      ? (Array.isArray(opts.select) ? opts.select : [opts.select]) : [];
    const selectHtml = selectDefs.map((s) =>
      `<div class="dialog-field"><label>${esc(s.label || '类型')}</label>` +
      `<select class="dlg-select">${(s.options || []).map(o =>
        `<option value="${esc(o.v)}"${o.v === s.value ? ' selected' : ''}>${esc(o.t)}</option>`).join('')}</select></div>`
    ).join('');
    dlg.innerHTML = `<h3>${esc(opts.title || '')}</h3><p>${esc(opts.desc || '')}</p>` +
      selectHtml + field +
      `<div class="dialog-actions">` +
      `<button class="dbtn ghost">取消</button>` +
      `<button class="dbtn ${opts.danger ? 'danger' : 'primary'}">${esc(opts.okText || '确定')}</button></div>`;
    host.appendChild(scrim); host.appendChild(dlg); host.classList.add('show');
    const input = $('input, textarea', dlg);
    if (input && !opts.readonly) { input.focus(); input.select(); }
    const close = () => {
      host.classList.remove('show'); host.innerHTML = '';
      clearModalEsc();
    };
    // 纯确认框没有输入框，Esc 关闭兜底在文档层；同时阻止全局快捷键穿透
    _dlgEsc = (e) => {
      if (e.key !== 'Escape') return;
      e.preventDefault(); e.stopPropagation(); close();
    };
    document.addEventListener('keydown', _dlgEsc, true);
    if (!input) $('.dbtn.primary, .dbtn.danger', dlg).focus();
    $('.dbtn.ghost', dlg).addEventListener('click', close);
    scrim.addEventListener('click', close);
    const ok = () => {
      const v = input ? input.value : '';
      const sels = $$('.dlg-select', dlg);
      // 兼容：单个 select 仍回传字符串；多个 select 回传值数组
      const selVals = sels.map(s => s.value);
      const selArg = selectDefs.length <= 1 ? selVals[0] : selVals;
      close();
      if (opts.onOk) opts.onOk(v, selArg);
    };
    $('.dbtn.primary, .dbtn.danger', dlg).addEventListener('click', ok);
    if (input) input.addEventListener('keydown', (e) => {
      // 多行文本域保留换行，Ctrl+Enter 提交；单行 input 仍用回车提交
      if (e.key === 'Enter' && (!opts.multiline || e.ctrlKey || e.metaKey)) { e.preventDefault(); ok(); }
      if (e.key === 'Escape') close();
    });
  }

  /* ---------- 新建文件二级菜单（配置 + 系统 ShellNew） ---------- */
  async function showNewFileSubMenu(anchorEl) {
    const sub = $('#subMenu'); if (!sub) return;
    const types = await call('newFileTypes') || [];
    sub.innerHTML = '';
    if (!types.length) {
      const el = document.createElement('div'); el.className = 'mi disabled';
      el.textContent = '无可新建类型'; sub.appendChild(el);
    }
    types.forEach((t) => {
      const el = document.createElement('div');
      el.className = 'mi';
      const ext = String(t.ext || '');
      el.innerHTML = extBadgeHtml(ext) + `<span>${esc(t.label || ext)}</span>`;
      el.addEventListener('mouseenter', () => {
        $$('.mi', sub).forEach(m => m.classList.remove('active-hover'));
        el.classList.add('active-hover');
      });
      el.addEventListener('click', async () => {
        sub.style.display = 'none';
        if (denyVirtualWrite('新建文件')) return;
        const parent = cur(state.active).path;
        const spec = JSON.stringify({ label: t.label, ext: t.ext, template: t.template || '' });
        const r = await call('newFile', parent, t.ext, spec);
        if (r && r.ok) {
          toast('已新建：' + fileName(r.path));
          await refreshPane(state.active);
          // 建完即选中并进入重命名，沿用资源管理器习惯
          if (r.path && cur(state.active).selected) {
            selectOnly(state.active, r.path);
            const row = ensureListPath(state.active, r.path);
            if (row) inlineRowRename(state.active, r.path, row);
          }
        } else toast((r && r.error) || '新建失败', 'error');
      });
      sub.appendChild(el);
    });
    const ar = anchorEl.getBoundingClientRect();
    sub.style.minWidth = '190px';
    placeMenu(sub, ar.right + 2, ar.top - 4, 190);
  }

  /* ---------- 通用目标选择器：点击打开 / 显式关闭（收藏、标签共用） ----------
     旧版二级菜单仅靠 hover 展开，移到面板途中或点到别处都无法可靠关闭；
     这里改为点击切换 + 标题栏关闭按钮 + Esc / 点击外部关闭。 */
  let _pickerOpen = false, _pickerAnchor = null, _suppressDocClick = false, _hoverPicker = false;
  // 右键菜单关闭守卫：pointerdown 阶段已关菜单时，吞掉本次点击的选择清除，
  // 避免「先取消选择重渲染 → 再关菜单」的两段式卡顿（Finder 行为：点空白只关菜单）。
  let _menuDismissGuard = false;
  function resetSubMenu() {
    const sub = $('#subMenu'); if (!sub) return null;
    sub.className = 'context-menu submenu';
    sub.innerHTML = '';
    return sub;
  }
  function hideSubMenu() {
    const s = $('#subMenu'); if (s) s.style.display = 'none';
    _pickerOpen = false; _hoverPicker = false;
    if (_pickerAnchor) { _pickerAnchor.classList.remove('picker-on'); _pickerAnchor = null; }
  }
  function closePicker() { hideSubMenu(); }
  // hoverMode：右键二级菜单改为 hover 展开。同一锚点已打开时保持展开（绝不 toggle 关闭），
  // 避免鼠标在相邻菜单项间移动时面板闪断；hover 触发也不抑制 document click。
  function togglePicker(anchorEl, build, hoverMode) {
    const sub = $('#subMenu'); if (!sub) return;
    if (hoverMode) {
      if (_pickerOpen && _pickerAnchor === anchorEl) return;
    } else if (_pickerOpen && _pickerAnchor === anchorEl) { closePicker(); return; }
    hideSubMenu(); resetSubMenu();
    sub.classList.add('picker-menu');
    _pickerOpen = true; _hoverPicker = !!hoverMode; _pickerAnchor = anchorEl;
    anchorEl.classList.add('picker-on');
    build(sub);
    const ar = anchorEl.getBoundingClientRect();
    // picker 菜单是 flex 纵向容器（头/列表/脚），不能强行 display:block，
    // 否则 .picker-list 不会收缩而被 max-height 裁掉、没有滚动条。
    sub.style.display = sub.classList.contains('picker-menu') ? 'flex' : 'block';
    sub.style.left = '0px'; sub.style.top = '0px';
    const z = uiZoom();
    // getBoundingClientRect 返回视口坐标（受 zoom 影响），offsetWidth 是布局 px；
    // 边界换算：浮层渲染宽 = offsetWidth * z，视口宽用 vpW()。写入 left/top 除以 z。
    const w = sub.offsetWidth || 286, h = sub.offsetHeight;
    const wr = w * z, hr = h * z;
    let left = ar.right + 2;
    if (left + wr > vpW() - 8) left = ar.left - wr - 2;
    sub.style.left = (Math.max(6, Math.min(left, vpW() - wr - 8)) / z) + 'px';
    sub.style.top = (Math.max(6, Math.min(ar.top - 4, vpH() - hr - 8)) / z) + 'px';
    // 点击触发时抑制本次冒泡到 document 的关闭；hover 展开无点击，无需抑制。
    if (!hoverMode) {
      _suppressDocClick = true;
      setTimeout(() => { _suppressDocClick = false; }, 0);
    }
  }
  function pickerHead(sub, title, subtitle) {
    const head = document.createElement('div');
    head.className = 'picker-head';
    head.innerHTML = `<span class="picker-title">${esc(title)}</span>` +
      (subtitle ? `<span class="picker-sub">${esc(subtitle)}</span>` : '') +
      `<button class="picker-x" title="关闭 (Esc)">${ico('close', 'sm')}</button>`;
    $('.picker-x', head).addEventListener('click', (e) => { e.stopPropagation(); closePicker(); });
    sub.appendChild(head);
  }
  function pickerSearch(sub, list, placeholder) {
    const wrap = document.createElement('div'); wrap.className = 'picker-search';
    wrap.innerHTML = ico('search', 'sm') + `<input type="text" placeholder="${esc(placeholder)}" />`;
    sub.appendChild(wrap);
    const input = $('input', wrap);
    input.addEventListener('input', () => {
      const q = input.value.trim().toLowerCase();
      $$('.picker-row', list).forEach((r) => {
        r.style.display = !q || (r.dataset.filter || '').toLowerCase().includes(q) ? '' : 'none';
      });
    });
    input.addEventListener('keydown', (e) => { e.stopPropagation(); if (e.key === 'Escape') closePicker(); });
    setTimeout(() => input.focus(), 0);
  }
  function pickerGroup(list, text) {
    const h = document.createElement('div'); h.className = 'picker-group'; h.textContent = text; list.appendChild(h);
  }
  function pickerRow(list, opt) {
    const el = document.createElement('div');
    el.className = 'picker-row' + (opt.on ? ' on' : '') + (opt.cls ? ' ' + opt.cls : '');
    el.dataset.filter = opt.filter || opt.label;
    el.title = opt.title || opt.label;
    el.innerHTML = (opt.dot ? `<span class="tag-dot" style="background:${esc(opt.dot)}"></span>`
      : (opt.iconSrc ? `<img class="picker-icon" src="${esc(opt.iconSrc)}" alt="">`
        : (opt.icon ? ico(opt.icon, 'sm') : ''))) +
      `<span class="mi-label">${esc(opt.label)}</span>` +
      (opt.on ? '<span class="mk">✓</span>' : '');
    el.addEventListener('click', (e) => { e.stopPropagation(); if (opt.onClick) opt.onClick(el); });
    list.appendChild(el);
    return el;
  }
  function pickerFoot(sub, text, action) {
    const foot = document.createElement('div'); foot.className = 'picker-foot';
    foot.innerHTML = `<span>${esc(text)}</span>`;
    if (action) {
      const btn = document.createElement('button');
      btn.className = 'picker-done'; btn.textContent = action.label;
      btn.addEventListener('click', (e) => { e.stopPropagation(); action.onClick(); });
      foot.appendChild(btn);
    }
    sub.appendChild(foot);
  }
  // 父级下拉：新建收藏 / 新建标签共用，第一项为「根级」
  function setParentOptions() {
    const opts = [{ v: '', t: '（根级，不放在任何收藏集下）' }];
    Object.keys(state.data.favSets || {}).sort((a, b) => a.localeCompare(b, 'zh-CN'))
      .forEach((name) => {
        const depth = Math.max(0, String(name).split('/').length - 1);
        opts.push({ v: name, t: (depth ? '　'.repeat(depth) + '└ ' : '') + name });
      });
    return opts;
  }
  function tagParentOptions() {
    const opts = [{ v: '', t: '（根级，不放在任何标签下）' }];
    (state.data.tags || []).slice().sort((a, b) => a.name.localeCompare(b.name, 'zh-CN'))
      .forEach((t) => {
        const depth = Math.max(0, String(t.name).split('/').length - 1);
        opts.push({ v: t.name, t: (depth ? '　'.repeat(depth) + '└ ' : '') + t.name });
      });
    return opts;
  }
  // 收藏目标选择器：直接收藏为入口，或加入任意收藏集/新建收藏集。
  function showFavTargetMenu(anchorEl, paths, hoverMode) {
    const targets = (paths || []).filter(Boolean);
    if (!targets.length) { toast('请先选择目标', 'warn'); return; }
    togglePicker(anchorEl, (sub) => {
      pickerHead(sub, '添加到收藏', `${targets.length} 项`);
      const list = document.createElement('div'); list.className = 'picker-list'; sub.appendChild(list);
      pickerSearch(sub, list, '搜索收藏夹 / 收藏集…');
      const done = async (r, msg) => {
        if (r && r.ok) {
          closePicker(); // 先立即收起，再刷新数据（点击反馈更利落）
          applyData(await call('storeSnapshot'));
          renderSidebarTrees(); renderInfoPane(); toast(msg);
        } else toast((r && r.error) || '加入收藏失败', 'error');
      };
      pickerGroup(list, '收藏夹');
      (state.data.favorites || []).forEach((f) => {
        pickerRow(list, { icon: 'star', label: f.name, title: '加入收藏夹：' + f.name,
          onClick: async () => {
            const results = await Promise.all(targets.map(p => call('addFavorite', f.name, p)));
            const ok = results.filter((x) => x && x.ok).length;
            await done(ok ? { ok: true } : results.find((x) => x && !x.ok),
              ok ? `已加入收藏夹「${f.name}」 ${ok} 项` : '');
          } });
      });
      // 新建入口统一收敛为一个「新建收藏…」，与新建标签一致：可选类型 + 所属收藏集
      pickerRow(list, { icon: 'plus', label: '新建收藏…', cls: 'create',
        title: '新建收藏夹或收藏集，并选所属收藏集',
        onClick: () => { closePicker(); openDialog({
          title: '新建收藏', desc: '选择类型与所属收藏集，填写名称后即把所选项目加入：',
          value: targets.length === 1 ? displayName(targets[0], state.data.links) : '',
          select: [
            { label: '类型', value: 'set', options: [
              { v: 'set', t: '收藏集' }, { v: 'fav', t: '收藏夹' }] },
            { label: '所属收藏集', value: '', options: setParentOptions() },
          ],
          onOk: async (name, vals) => {
            const nm = String(name || '').trim(); if (!nm) return;
            const [kind = 'set', parent = ''] = Array.isArray(vals) ? vals : [vals, ''];
            // 收藏集用 / 表示层级；名称本身已含 / 时不重复加父级
            const full = parent && !nm.includes('/') ? parent + '/' + nm : nm;
            if (kind === 'fav') {
              const results = await Promise.all(targets.map(p => call('addFavorite', nm, p)));
              const ok = results.filter(x => x && x.ok).length;
              applyData(await call('storeSnapshot')); renderSidebarTrees(); renderInfoPane();
              toast(ok ? `已加入收藏夹「${nm}」 ${ok} 项` : ((results[0] && results[0].error) || '加入失败'), ok ? '' : 'error');
            } else {
              await Promise.all(targets.map(p => call('addToSet', full, p)));
              applyData(await call('storeSnapshot')); renderSidebarTrees(); renderInfoPane();
              toast(`已加入收藏集「${full}」`);
            }
          } }); } });
      pickerGroup(list, '收藏集');
      const setNames = Object.keys(state.data.favSets || {}).sort((a, b) => a.localeCompare(b, 'zh-CN'));
      setNames.forEach((name) => {
        const depth = Math.max(0, String(name).split('/').length - 1);
        const shown = depth ? String(name).split('/').pop() : name;
        pickerRow(list, { icon: 'folder', label: shown, title: '加入收藏集：' + name, cls: depth ? 'child' : 'root',
          onClick: async () => {
            const results = await Promise.all(targets.map(p => call('addToSet', name, p)));
            await done(results.find((x) => x && x.ok) || results[0], `已加入收藏集「${name}」 ${targets.length} 项`);
          } });
      });
      pickerFoot(sub, '点击目标即加入，Esc 关闭');
    }, hoverMode);
  }

  /* ---------- 右键菜单 ---------- */
  function showContextMenu(x, y, idx, path) {
    const menu = $('#contextMenu');
    hideSubMenu();
    menu.innerHTML = '';
    // 目录可用 OneDrive 式颜色标记；判断目标是否为目录（含聚合视图条目）
    const targetIsDir = !!path && (() => {
      const e = (cur(idx).entries || []).find(x => norm(x.path) === norm(path)) ||
                ((vcur(idx) && vcur(idx).entries) || []).find(x => norm(x.path) === norm(path));
      return !!(e && e.isDir);
    })();
    // 虚拟链接条目：用链接专属菜单（改名/改组/打开/删除），而不是真实文件的复制/压缩菜单
    const vLink = path ? virtualLinkAt(idx, path) : null;
    const items = vLink ? [
      { ico: 'globe', label: '打开链接', act: 'linkopen', key: 'Enter' },
      { ico: 'edit', label: '编辑（改名 / 网址 / 分组）…', act: 'linkedit', key: 'F2' },
      { ico: 'folder', label: '移动到链接组…', act: 'linkmove' },
      { sep: true },
      { ico: 'tag', label: '打标签…', act: 'tagmenu', key: 'Ctrl+T' },
      { ico: 'star', label: '添加到收藏…', sub: 'favmenu' },
      { sep: true },
      { ico: 'copy', label: '复制网址', act: 'linkcopyurl' },
      { sep: true },
      { ico: 'trash', label: '删除链接', act: 'linkdel', key: 'Del', danger: true },
    ] : path ? [
      { ico: 'explorer', label: '打开', act: 'open', key: 'Enter' },
      // 打开方式仅对真实文件有意义：目录/虚拟链接走系统默认或专属动作
      ...(!targetIsDir ? [{ ico: 'grid', label: '打开方式…', sub: 'openwith' }] : []),
      { ico: 'search', label: '查看（快速预览）', act: 'view', key: '空格' },
      { ico: 'copy', label: '复制完整路径', act: 'copypath', key: 'Ctrl+Alt+I' },
      { ico: 'copy', label: '复制文件本体（可粘贴到邮件/编辑器）', act: 'copyfiledrop' },
      { sep: true },
      { ico: 'copy', label: '复制', act: 'copy', key: 'Ctrl+C' },
      { ico: 'cut', label: '移动', act: 'cut', key: 'Ctrl+X' },
      { sep: true },
      { ico: 'edit', label: '重命名', act: 'rename', key: 'F2' },
      { ico: 'tag', label: '打标签…', act: 'tagmenu', key: 'Ctrl+T' },
      { ico: 'star', label: '添加到收藏…', sub: 'favmenu' },
      ...(targetIsDir ? [{ ico: 'sparkle', label: '目录颜色…', sub: 'dircolor' }] : []),
      { ico: 'text', label: '批量重命名…', act: 'batchrename' },
      { ico: 'zip', label: '压缩为 ZIP', act: 'zip' },
      { ico: 'key', label: 'MD5 校验', act: 'md5' },
      { sep: true },
      { ico: 'trash', label: '删除到回收站', act: 'trash', key: 'Del', danger: true },
      { ico: 'warn', label: '永久删除…', act: 'purge', key: 'Shift+Del', danger: true },
    ] : [
      { ico: 'check', label: '全选', act: 'selectall', key: 'Ctrl+A' },
      { ico: 'folder', label: '新建文件夹', act: 'newfolder', key: 'F7' },
      { ico: 'file', label: '新建文件', sub: 'newfile' },
      { ico: 'paste', label: '粘贴', act: 'paste', key: 'Ctrl+V' },
      { ico: 'star', label: '添加当前位置到收藏…', sub: 'favmenu-current' },
      { ico: 'sparkle', label: '当前目录颜色…', sub: 'dircolor-current' },
      { sep: true },
      { ico: 'refresh', label: '刷新', act: 'refresh', key: 'Ctrl+R' },
      { ico: 'terminal', label: '在此处打开终端', act: 'terminal' },
    ];
    items.forEach((it) => {
      if (it.sep) { const s = document.createElement('div'); s.className = 'msep'; menu.appendChild(s); return; }
      const el = document.createElement('div');
      el.className = 'mi' + (it.danger ? ' danger' : '') + (it.sub ? ' has-sub' : '');
      el.innerHTML = menuLabelHtml(it) + (it.key ? `<span class="mk">${esc(it.key)}</span>` : '');
      // 所有二级菜单统一 hover 展开：与「新建文件」一致，鼠标移入即展开子面板。
      // 选择器（收藏/目录颜色/打标签）同样 hover 展开，面板内仍可搜索、多选、Esc 关闭。
      // 同时绑定 click：键盘/自动化触发时也能可靠展开；已 hover 展开时点击保持展开不 toggle。
      const bindSub = (opener) => {
        el.addEventListener('mouseenter', opener);
        el.addEventListener('click', opener);
      };
      if (it.sub === 'newfile') {
        bindSub(() => showNewFileSubMenu(el));
      } else if (it.sub === 'openwith') {
        bindSub(() => showOpenWithMenu(el, path, true));
      } else if (it.sub === 'dircolor') {
        bindSub(() => showDirColorPicker(el, path, true));
      } else if (it.sub === 'dircolor-current') {
        bindSub(() => showDirColorPicker(el, cur(idx).path, true));
      } else if (it.sub === 'favmenu') {
        bindSub(() => showFavTargetMenu(el, path ? [path] : selectedPaths(), true));
      } else if (it.sub === 'favmenu-current') {
        bindSub(() => showFavTargetMenu(el, [cur(idx).path].filter(Boolean), true));
      } else if (it.act === 'tagmenu') {
        // 以可见菜单项为锚点定位（隐藏元素 rect 为 0 会跑到左上角）。
        bindSub(() => showTagMenu(el, 0, path ? [path] : null, true));
      } else {
        el.addEventListener('click', (ev) => {
          menu.style.display = 'none'; hideSubMenu();
          // 传坐标给色板等需要定位的动作（不依赖全局 event）
          runAction(it.act, path, ev && ev.clientX, ev && ev.clientY);
        });
      }
      menu.appendChild(el);
    });
    menu.classList.remove('tag-menu');
    placeMenu(menu, x, y, 200);
    anchorMenuOrigin(menu, x, y);
  }

  /* ---------- 打开方式选择器 ---------- */
  // 列出系统登记的候选程序（后端 listOpenWithApps），点选即用该程序打开；
  // 底部「选择其他应用…」调系统原生对话框补上未列出的程序（macOS 回退到访达）。
  function showOpenWithMenu(anchorEl, path, hoverMode) {
    if (!path) return;
    togglePicker(anchorEl, (sub) => {
      pickerHead(sub, '打开方式', fileName(path));
      const list = document.createElement('div'); list.className = 'picker-list'; sub.appendChild(list);
      const hint = document.createElement('div'); hint.className = 'picker-empty';
      hint.textContent = '正在读取可用程序…'; list.appendChild(hint);
      call('listOpenWithApps', path).then((r) => {
        if (!sub.isConnected) return;   // 菜单已关闭，避免异步回填
        list.innerHTML = '';
        const apps = (r && r.apps) || [];
        if (!apps.length) {
          const el = document.createElement('div'); el.className = 'picker-empty';
          el.textContent = '未检测到已登记程序，请用下方「选择其他应用」'; list.appendChild(el);
        }
        apps.forEach((app) => {
          pickerRow(list, {
            icon: 'grid', iconSrc: app.icon || '', label: app.name || fileName(app.exe), title: app.exe || '',
            filter: app.name || app.exe,
            onClick: async () => {
              const res = await call('openWithApp', path, app.id || app.exe);
              if (res && res.ok) { closePicker(); toast('已用 ' + (app.name || '所选程序') + ' 打开'); }
              else toast((res && res.error) || '打开失败', 'error');
            },
          });
        });
      });
      pickerFoot(sub, '未列出想要的程序？', {
        label: '选择其他应用…',
        onClick: async () => {
          const res = await call('openWithSystem', path);
          if (res && res.ok) {
            closePicker();
            if (res.hint) toast(res.hint);
          } else toast((res && res.error) || '无法打开系统选择框', 'error');
        },
      });
    }, hoverMode);
  }

  /* ---------- 打标签选择器（层级、多选同步、点选后保持打开） ---------- */
  // anchorEl 为触发它的菜单项；x/y 兼容旧调用（工具栏/快捷键）
  function showTagMenu(anchorEl, y, explicitPaths, hoverMode) {
    const paths = (explicitPaths && explicitPaths.length ? explicitPaths : selectedPaths()).slice();
    if (!paths.length) { toast('请先选择文件', 'warn'); return; }
    const anchor = anchorEl && anchorEl.getBoundingClientRect ? anchorEl
      : { getBoundingClientRect: () => ({ right: anchorEl, left: anchorEl, top: y, bottom: y }) };
    togglePicker(anchor, (sub) => {
      pickerHead(sub, '打标签', `${paths.length} 项 · 可多选`);
      const list = document.createElement('div'); list.className = 'picker-list'; sub.appendChild(list);
      pickerSearch(sub, list, '搜索标签…');
      const tags = (state.data.tags || []).slice().sort((a, b) => a.name.localeCompare(b.name, 'zh-CN'));
      if (!tags.length) {
        const el = document.createElement('div'); el.className = 'picker-empty';
        el.textContent = '暂无标签，点下方新建'; list.appendChild(el);
      }
      for (const t of tags) {
        const color = (state.data.tagDefs[t.name] || {}).color || '#8e8e93';
        let allHave = true;
        for (const p of paths) {
          const marks = fileTagsFor(p);
          if (!marks.some((m) => m.t === t.name)) { allHave = false; break; }
        }
        const depth = Math.max(0, t.name.split('/').length - 1);
        const label = depth ? t.name.split('/').pop() : t.name;
        const row = pickerRow(list, { dot: color, label, title: t.name, on: allHave,
          filter: t.name, cls: depth ? 'child' : 'root',
          onClick: async (el) => {
            const r = await call('toggleTags', JSON.stringify(paths), t.name);
            if (r && r.ok) {
              applyData(await call('storeSnapshot'));
              renderSidebarTrees();
              renderCurrentList();
              renderInfoPane();
              // 就地点选状态反馈，不关闭选择器，便于连续多打
              const has = !!r.action && r.action === 'added';
              el.classList.toggle('on', has);
              const mk = $('.mk', el);
              if (has && !mk) el.insertAdjacentHTML('beforeend', '<span class="mk">✓</span>');
              if (!has && mk) mk.remove();
              toast(has ? ('已打标签「' + t.name + '」') : ('已取消标签「' + t.name + '」'));
            } else toast((r && r.error) || '打标签失败', 'error');
          } });
        if (depth) row.style.paddingLeft = (10 + depth * 14) + 'px';
      }
      pickerRow(list, { icon: 'plus', label: '新建标签…', cls: 'create',
        title: '用 A/B 形式可指定所属层级',
        onClick: () => { closePicker(); promptNewTagOnPaths(paths); } });
      pickerFoot(sub, '点选即可加入/取消，Esc 关闭', { label: '完成', onClick: closePicker });
    }, hoverMode);
  }
  function promptNewTagOnPaths(paths) {
    openDialog({ title: '新建标签并加入', desc: '选择所属标签并填写名称，所选项目将打上该标签：', value: '',
      select: { label: '所属标签', value: '', options: tagParentOptions() },
      onOk: async (val, parent) => {
        const name = String(val || '').trim();
        if (!name) return;
        // 与新建收藏一致：父级 + 名称组成层级标签；名称本身已含 / 时不重复加父级
        const full = parent && !name.includes('/') ? parent + '/' + name : name;
        const r = await call('toggleTags', JSON.stringify(paths), full);
        if (r && r.ok) {
          applyData(await call('storeSnapshot'));
          renderSidebarTrees();
          renderCurrentList();
          renderInfoPane();
          toast('已新建并打标签：' + full);
        } else toast((r && r.error) || '失败', 'error');
      } });
  }

  /* ---------- 动作分发 ---------- */
  function runAction(act, path, ax, ay) {
    setActive(state.active);
    switch (act) {
      case 'selectall': selectAllCurrent(); break;
      case 'copypath':
        if (path) copyText(path).then((ok) => toast(ok ? ('已复制完整路径：' + path) : '复制失败', ok ? '' : 'error'));
        break;
      case 'copyfiledrop': {
        // 复制文件本体（CF_HDROP）：粘贴到 Outlook/编辑器是真实附件，不是路径文本
        const paths = path ? [path] : needSelection(); if (!paths) return;
        call('copyFileDrop', JSON.stringify(paths)).then((r) => {
          if (r && r.ok) toast('已复制 ' + (r.count || paths.length) + ' 个文件，可直接粘贴到邮件/编辑器');
          else toast((r && r.error) || '复制文件失败', 'error');
        });
        break;
      }
      case 'copy': {
        const p = needSelection(); if (!p) return;
        state.clip = { paths: p, mode: 'copy' }; toast('已复制 ' + p.length + ' 项'); break;
      }
      case 'cut': {
        const p = path ? [path] : needSelection(); if (!p) return;
        state.clip = { paths: p, mode: 'cut' }; toast('已剪切 ' + p.length + ' 项'); break;
      }
      case 'paste': doPaste(); break;
      case 'newfolder': doMkdir(); break;
      case 'rename': doRename(path); break;
      case 'trash': {
        if (path) { cur(state.active).selected = new Set([path]); }
        doTrash(false); break;
      }
      case 'purge': {
        if (path) { cur(state.active).selected = new Set([path]); }
        doTrash(true); break;
      }
      case 'zip': doZip(); break;
      case 'unzip': doUnzip(); break;
      case 'md5': {
        if (path) { cur(state.active).selected = new Set([path]); }
        doMd5(); break;
      }
      case 'linkopen': {
        const l = virtualLinkAt(state.active, path) ||
          (state.data.links || []).find((x) => x.id === path);
        if (l && l.url) call('openPath', l.url);
        break;
      }
      case 'linkedit': {
        const l = virtualLinkAt(state.active, path) ||
          (state.data.links || []).find((x) => x.id === path);
        if (l) promptLink(l);
        break;
      }
      case 'linkcopyurl': {
        const l = virtualLinkAt(state.active, path) ||
          (state.data.links || []).find((x) => x.id === path);
        if (l && l.url) copyText(l.url).then((ok) => toast(ok ? '已复制网址' : '复制失败', ok ? '' : 'error'));
        break;
      }
      case 'linkmove': {
        const l = virtualLinkAt(state.active, path) ||
          (state.data.links || []).find((x) => x.id === path);
        if (!l) break;
        showLinkMoveMenu(l);
        break;
      }
      case 'linkdel': {
        const l = virtualLinkAt(state.active, path) ||
          (state.data.links || []).find((x) => x.id === path);
        if (!l) break;
        call('deleteLink', l.id).then(() => {
          toast('已删除链接');
          if (vcur(state.active)) refreshVirtualView(state.active);
        });
        break;
      }
      case 'open': {
        if (path) call('openPath', path); break;
      }
      case 'view': {
        if (path) quickPreview(path); else quickPreview(); break;
      }
      case 'tagmenu': {
        // 第二行工具条已移除：优先锚定菜单栏「更多」，其次用文件列表左上角
        const btn = $('#moreBtn') || $('.tbtn[data-act="tagmenu"]');
        const anchor = btn || { getBoundingClientRect: () => {
          const r = $('.pane[data-side="' + state.active + '"]').getBoundingClientRect();
          return { left: r.left + 16, right: r.left + 16, top: r.top + 34, bottom: r.top + 34 };
        } };
        showTagMenu(anchor, 0); break;
      }
      case 'dircolor': {
        if (path) showDirColorMenu(ax || 200, ay || 120, path);
        break;
      }
      case 'dircolor-current': {
        showDirColorMenu(ax || 200, ay || 120, cur(state.active).path);
        break;
      }
      case 'search': openSearchWindow(); break;
      case 'refresh': refreshPane(state.active); break;
    }
  }

  // 目录颜色（OneDrive 风格）：把颜色写进 itemMeta 的 dir:<规范路径>，
  // 列表/目录树读取该颜色给文件夹图标上色；清除选「无颜色」。
  const DIR_COLORS = [...APPLE_COLOR_VALUES, ''];
  function dirColorKey(path) { return 'dir:' + norm(path); }
  function getDirColor(path) { return (getMeta('dir', norm(path)) || {}).color || ''; }
  // 构造色板内容（供一级菜单选择器与树菜单共用）
  function buildSwatchRow(sub, path) {
    const row = document.createElement('div'); row.className = 'swatch-row';
    const current = getDirColor(path);
    DIR_COLORS.forEach((c) => {
      const b = document.createElement('button');
      b.className = 'swatch' + (c === '' ? ' swatch-none' : '') + (c && c === current ? ' on' : '');
      if (c) b.style.background = c;
      b.title = c || '无颜色';
      b.onclick = async (ev) => {
        ev.stopPropagation();
        const meta = Object.assign({}, getMeta('dir', norm(path)));
        if (c) meta.color = c; else delete meta.color;
        await setMeta('dir', norm(path), meta);
        applyData(await call('storeSnapshot'));
        // 实心文件夹：重绘列表与目录树；一级菜单与色板保持打开，便于连续改色
        if (cur(state.active) && cur(state.active).virtual) renderVirtual(state.active);
        else renderList(state.active, cur(state.active).entries || []);
        renderDirTree(); renderSidebarTrees();
        $$('.swatch', row).forEach(x => x.classList.remove('on'));
        b.classList.add('on');
        toast(c ? '已设置目录颜色' : '已清除目录颜色');
      };
      row.appendChild(b);
    });
    return row;
  }
  // 一级菜单里的「目录颜色…」：用选择器承载色板，一级菜单不关闭
  function showDirColorPicker(anchorEl, path, hoverMode) {
    togglePicker(anchorEl, (sub) => {
      pickerHead(sub, '目录颜色', fileName(path));
      sub.appendChild(buildSwatchRow(sub, path));
    }, hoverMode);
  }
  // 目录树右键菜单：仍用独立菜单展示，但不再销毁一级菜单节点（改用抑制关闭）
  function showDirColorMenu(x, y, path) {
    const menu = $('#contextMenu');
    menu.innerHTML = ''; menu.classList.remove('tag-menu'); menu.classList.add('swatch-menu');
    const head = document.createElement('div'); head.className = 'msep';
    head.textContent = '目录颜色 · ' + fileName(path); menu.appendChild(head);
    menu.appendChild(buildSwatchRow(menu, path));
    placeMenu(menu, x, y, 190);
    _suppressDocClick = true;
    setTimeout(() => { _suppressDocClick = false; }, 0);
  }

  /* ---------- 共享工具栏 ＋ / ··· 下拉 ----------
     低频操作收进下拉，全部作用于当前激活栏；内容与顶栏菜单一致，不重复建功能。 */
  function bindSharedDropdowns() {
    const sb = $('#sharedbar');
    if (!sb) return;
    const defs = {
      new: [
        { ico: 'folder', label: '新建文件夹', key: 'F7', act: 'newfolder' },
        { ico: 'doc', label: '新建文件…', act: 'newfile' },
        { sep: true },
        { ico: 'folder', label: '浏览文件夹并跳转…', act: 'browse' },
      ],
      sort: [
        { ico: 'text', label: '按名称', act: 'sort:name' },
        { ico: 'text', label: '按大小', act: 'sort:size' },
        { ico: 'clock', label: '按修改时间', act: 'sort:time' },
        { sep: true },
        { ico: 'refresh', label: '默认顺序', act: 'sort:none' },
      ],
      // 「更多」三点已移除：隐藏文件→状态栏眼睛，文件管理器/复制路径→工具栏常驻按钮，
      // 终端→工具栏，目录树→侧栏开关。此处不再保留 misc 下拉。
    };
    // 排序菜单的勾选：跟随当前栏 tab 的 sort.key；「默认顺序」在 key 为空时勾选。
    const sortChecked = (act) => {
      const s = normalizeSort((cur(state.active) || {}).sort);
      if (act === 'sort:none') return !s.key;
      return act === 'sort:' + s.key;
    };
    const doAction = (act) => {
      const idx = state.active, p = cur(idx), target = effectivePath(idx);
      if (act.indexOf('sort:') === 0) {
        const key = act.slice(5);
        const s = normalizeSort(key === 'none' ? {} : { key: key, dir: 1 });
        p.sort = s;
        renderList(idx, p.entries || []);
        updateSortHeads(idx);
        savePane(idx);
        toast('排序：' + (key === 'none' ? '默认顺序' : ({ name: '按名称', size: '按大小', time: '按修改时间' })[key]));
        return;
      }
      switch (act) {
        case 'hidden': toggleHidden(); return;
        case 'newtab': newTabAt(state.active); return;
        case 'term': call('openTerminal', effectivePath(idx)).then(r => { if (r && r.error) toast(r.error, 'error'); }); return;
        case 'tree': { const s = $('#sidebar'); if (s) s.classList.toggle('collapsed'); return; }
        case 'browse':
          toast('请选择要前往的文件夹…', 'info');
          call('browseFolder', target).then(r => {
            if (r && r.ok && r.path) { toast('已选择：' + r.path, 'info'); newTabAt(idx, r.path); }
            else if (r && r.error) toast('浏览失败：' + r.error, 'error');
          });
          return;
        case 'explorer':
          call('openInExplorer', target).then(r => {
            if (r && r.ok) { toast('已在系统文件管理器中打开', 'info'); return; }
            const why = (r && r.error) || '未知错误';
            call('openPath', target).then(r2 => {
              if (r2 && r2.ok) toast('已在系统文件管理器中打开', 'info');
              else toast('打开失败：' + ((r2 && r2.error) || why), 'error');
            });
          });
          return;
        case 'copypath':
          if (!target) { toast('当前没有可复制的路径', 'warn'); return; }
          copyText(target).then(ok => toast(ok ? ('已复制完整路径：' + target) : '复制失败', ok ? '' : 'error'));
          return;
        default: menuAction(act); return;
      }
    };
    $$('[data-sbmore]', sb).forEach(btn => {
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        const kind = btn.dataset.sbmore;
        const holder = btn.parentElement.querySelector('.sb-dropdown');
        if (!holder) return;
        const wasHidden = holder.hidden;
        $$('.sb-dropdown', sb).forEach(d => { d.hidden = true; });
        if (!wasHidden) return;
        holder.innerHTML = '';
        (defs[kind] || []).forEach(it => {
          if (it.sep) { const s = document.createElement('div'); s.className = 'msep'; holder.appendChild(s); return; }
          const el = document.createElement('div'); el.className = 'mi';
          const checked = it.check === 'showHidden' ? !!state.showHidden
            : (kind === 'sort' ? sortChecked(it.act) : false);
          el.innerHTML = menuLabelHtml(it) + (it.key ? `<span class="mk">${esc(it.key)}</span>` : '') +
            (it.check || kind === 'sort' ? `<span class="mi-check${checked ? ' on' : ''}">${checked ? '✓' : ''}</span>` : '');
          el.addEventListener('click', (ev) => { ev.stopPropagation(); holder.hidden = true; doAction(it.act); });
          holder.appendChild(el);
        });
        holder.hidden = false;
      });
    });
    // 常驻快捷按钮：终端 / 系统文件管理器 / 复制完整路径，直接复用 doAction 分发
    $$('[data-sbquick]', sb).forEach(btn => {
      btn.addEventListener('click', () => doAction(btn.dataset.sbquick));
    });
    // 交换两栏按钮
    const swapBtn = $('[data-swap-panes]', sb);
    if (swapBtn) swapBtn.addEventListener('click', swapPanes);
    // 高级过滤：重新接回 F9 搜索窗口（工具栏收敛时曾丢失入口）
    const advBtn = $('[data-filter-adv]', sb);
    if (advBtn) advBtn.addEventListener('click', () => openSearchWindow());
    document.addEventListener('click', (e) => {
      if (!e.target.closest('.sb-menu-anchor')) $$('.sb-dropdown', sb).forEach(d => { d.hidden = true; });
    });
  }

  /* ---------- 事件绑定 ---------- */
  function bindUI() {
    // 顶栏按钮
    $$('.tbtn').forEach(b => b.addEventListener('click', () => runAction(b.dataset.act)));
    // 苹果风格与明暗主题都移入「视图」菜单（act=appleskin / theme-dark / theme-light），
    // 由 menuAction 分发；右上角不再保留主题切换按钮。

    // 侧栏搜索：常驻搜索框，过滤收藏树各分区；输入时切到收藏树方便看到命中结果
    const sbInput = $('#sidebarSearchInput'), sbClear = $('#sidebarSearchClear');
    if (sbInput) {
      const clearSidebarSearch = () => {
        sbInput.value = ''; state.sidebarFilter = '';
        renderSidebarTrees(); scheduleUiSave();
      };
      sbInput.addEventListener('input', () => {
        state.sidebarFilter = sbInput.value;
        if (state.sidebarFilter && state.sidebarView !== 'fav') setSidebarView('fav');
        renderSidebarTrees(); scheduleUiSave();
      });
      sbInput.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') { e.preventDefault(); sbInput.blur(); clearSidebarSearch(); }
      });
      if (sbClear) sbClear.addEventListener('click', () => {
        state.sidebarFilter = ''; sbInput.value = ''; renderSidebarTrees(); scheduleUiSave(); sbInput.focus();
      });
      if (state.sidebarFilter) {
        sbInput.value = state.sidebarFilter;
        if (state.sidebarView !== 'fav') setSidebarView('fav');
      }
    }

    // 菜单栏：hover 展开 / 相邻菜单切换 / 离开按钮与菜单区后收起
    $$('.menu-top').forEach((m) => {
      m.addEventListener('click', (e) => {
        e.stopPropagation();
        cancelMenuBarHide();
        const r = m.getBoundingClientRect();
        const wasOpen = m.classList.contains('open');
        closeMenuBar();
        if (!wasOpen) { m.classList.add('open'); showMenuBar(m.dataset.menu, r.left, r.bottom + 2); }
      });
      m.addEventListener('mouseenter', () => {
        cancelMenuBarHide();
        if (m.classList.contains('open')) return;
        const r = m.getBoundingClientRect();
        closeMenuBar();
        m.classList.add('open'); showMenuBar(m.dataset.menu, r.left, r.bottom + 2);
      });
      m.addEventListener('mouseleave', hideMenuBarSoon);
    });
    document.addEventListener('click', (e) => {
      if (!e.target.closest('.menu-top') && !e.target.closest('#contextMenu')) closeMenuBar();
    });

    // 快捷入口行
    $$('.quick-chip[data-act]').forEach(b => b.addEventListener('click', () => {
      const act = b.dataset.act;
      if (act === 'search') openSearchWindow();
      else if (act === 'favsets') {
        const r = b.getBoundingClientRect();
        const favs = (state.data.favorites || []).map(f => ({ label: f.name, act: 'nav:' + f.path }));
        const sets = Object.keys(state.data.favSets || {}).map(n => ({ label: n, act: 'navset:' + n }));
        showSimpleMenu(r.left, r.bottom + 4, favs.concat([{ sep: true }], sets));
      } else if (act === 'addfav') addCurrentToFavorites();
    }));

    // ---- 共享工具栏：全窗口唯一一套，自动作用于当前激活栏 ----
    const sb = $('#sharedbar');
    if (sb) {
      // 导航按钮 → 当前栏
      $$('[data-nav]', sb).forEach(b => b.addEventListener('click', () => {
        const idx = state.active, p = cur(idx);
        switch (b.dataset.nav) {
          case 'back': if (p.hpos > 0) goHistory(idx, -1); break;
          case 'forward': if (p.hpos < p.history.length - 1) goHistory(idx, 1); break;
          case 'up': {
            if (p.virtual) { if (p.hpos > 0) goHistory(idx, -1); else leaveVirtual(); }
            else navigate(idx, parentOf(p.path));
            break;
          }
          case 'refresh':
            b.classList.remove('spin'); void b.offsetWidth; b.classList.add('spin');
            refreshPane(idx); break;
          case 'tree': {
            const sidebar = $('#sidebar');
            if (sidebar) sidebar.classList.toggle('collapsed');
            break;
          }
        }
      }));
      // 收藏按钮：先选「当前位置 / 选中文件」，收藏目标复用右键收藏选择器。
      const favBtn = $('[data-sbfav]', sb);
      if (favBtn) favBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        closeMenus();
        const sel = selectedPaths() || [];
        const r = favBtn.getBoundingClientRect();
        showSimpleMenu(r.left, r.bottom + 6, [
          { ico: 'star', label: '收藏当前位置', act: 'favbar-current' },
          { ico: 'star', label: '收藏选中文件', act: 'favbar-selection', disabled: !sel.length },
        ], (act) => {
          const paths = act === 'favbar-current'
            ? [cur(state.active).path].filter(Boolean)
            : (selectedPaths() || []);
          if (!paths.length) { toast('没有可收藏的项目', 'warn'); return; }
          showFavTargetMenu(favBtn, paths);
        });
      });
      // 视图三态 → 当前栏
      $$('[data-view-mode]', sb).forEach(b => b.addEventListener('click', () => {
        setViewMode(state.active, b.dataset.viewMode);
      }));
      // 单双栏切换：最右组，和侧栏开关同一组
      $$('.layout-seg-btn', sb).forEach(b => b.addEventListener('click', () => setLayout(b.dataset.layout)));
      // 统一过滤 → 当前栏
      const filter = $('.filter-input', sb);
      let filterTimer = null;
      if (filter) filter.addEventListener('input', () => {
        const idx = state.active;
        cur(idx).filter = filter.value;
        clearTimeout(filterTimer);
        filterTimer = setTimeout(() => { applyFilter(idx); savePane(idx); }, 180);
      });
      const clearBtn = $('.clear-filter', sb);
      if (clearBtn) clearBtn.addEventListener('click', () => {
        const idx = state.active;
        filter.value = ''; cur(idx).filter = '';
        const st = $(`.pane[data-side="${idx}"] [data-role="status"]`); if (st) st.innerHTML = '';
        renderList(idx, cur(idx).entries); filter.focus(); savePane(idx);
      });
      const scopeBtn = $('.filter-scope', sb);
      if (scopeBtn) scopeBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        const idx = state.active;
        const on = !scopeBtn.classList.contains('on');
        scopeBtn.classList.toggle('on', on);
        scopeBtn.title = '包含子目录：' + (on ? '开' : '关') + '（点击切换）';
        cur(idx).filterRec = on;
        if (cur(idx).filter && cur(idx).filter.trim()) applyFilter(idx);
        savePane(idx);
      });
      // ＋ / ··· 下拉
      bindSharedDropdowns();
    }

    // 每栏：点击激活 + 面包屑编辑 + 列头排序（导航/视图/过滤/低频操作已上移共享栏）
    $$('.pane').forEach((paneEl, idx) => {
      paneEl.addEventListener('pointerdown', () => setActive(idx), true);
      // 地址栏按钮（仅保留 edit）
      $$('[data-addr]', paneEl).forEach(b => b.addEventListener('click', () => {
        if (b.dataset.addr === 'edit') editPath(idx);
      }));
      // 地址栏空白处点击 = 编辑完整路径
      const pathbar = $('[data-role="pathbar"]', paneEl);
      if (pathbar) pathbar.addEventListener('click', (e) => {
        if (e.target === pathbar) editPath(idx);
      });

      // 列头排序：只改当前 tab 的 sort 状态，切到别的 tab 各自保留；落盘随 tab 一起保存
      $$('.list-head [data-sort-key]', paneEl).forEach((h) => {
        const sortBy = () => {
          const key = h.dataset.sortKey;
          const t = cur(idx);
          const s = normalizeSort(t.sort);
          if (s.key === key) s.dir = s.dir === 1 ? -1 : 1;
          else { s.key = key; s.dir = 1; }
          t.sort = s;
          if (t.virtual) renderVirtualList(idx, t.virtual.entries || []);
          else renderList(idx, t._listEntries || t.entries || []);
          savePane(idx);
        };
        h.addEventListener('click', sortBy);
        h.addEventListener('keydown', (e) => {
          if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); sortBy(); }
        });
      });

      // 文件列表：点击 / 双击 / 右键 / 拖放
      const list = $('[data-role="filelist"]', paneEl);
      // 窗口化：滚到接近底部自动追加下一页；"加载更多"按钮为无滚动场景兜底
      list.addEventListener('scroll', () => {
        if (!listMoreEl(list)) return;
        if (list.scrollTop + list.clientHeight >= list.scrollHeight - 240) appendListPage(idx);
      });
      list.addEventListener('pointerdown', (e) => {
        setActive(idx);
        // 本次按下用于关闭右键菜单：不清选择、不开始框选（消除两段式卡顿）
        if (_menuDismissGuard) return;
        // 空白处（非文件行）左键按下 = 开始橡皮筋框选；文件行按下交给原生拖放
        if (e.button !== 0 || e.target.closest('.row')) return;
        const lrect = list.getBoundingClientRect();
        _rubber = {
          list, idx, x0: e.clientX, y0: e.clientY, moved: false,
          base: (e.ctrlKey || e.metaKey || e.shiftKey) ? new Set(cur(idx).selected) : new Set(),
        };
        if (!_rubber.base.size && !(e.ctrlKey || e.metaKey || e.shiftKey)) {
          cur(idx).selected.clear(); syncSelection(idx);
        }
      });
      list.addEventListener('click', (e) => {
        const row = e.target.closest('.row'); if (!row) return;
        if ($('.row-rename-input', row)) return;
        const path = row.dataset.path;
        const now = Date.now();
        const wasSelected = cur(idx).selected.has(path);
        const gap = now - _lastRowClick.at;
        const slow = wasSelected && _lastRowClick.path === path &&
          gap >= SLOW_RENAME_MIN_MS && gap <= SLOW_RENAME_MAX_MS &&
          !e.ctrlKey && !e.metaKey && !e.shiftKey;
        _lastRowClick = { path, at: now };
        if (slow) { inlineRowRename(idx, path, row); return; }
        if (e.ctrlKey || e.metaKey) toggleSelect(idx, path);
        else if (e.shiftKey) selectRange(idx, path);
        else selectOnly(idx, path);
      });
      list.addEventListener('dblclick', (e) => {
        const row = e.target.closest('.row'); if (!row) return;
        // 虚拟视图条目：目录直接进入（与原目录双击一致，tab 变为真实目录名），
        // 链接用系统浏览器，文件定位到所在目录并选中。
        if (vcur(idx)) {
          const ve = (vcur(idx).entries || []).find(x => x.path === row.dataset.path);
          if (ve && ve.isLink && ve.url) { call('openPath', ve.url); return; }
          if (ve && ve.isDir) { navigate(idx, ve.path); return; }
          if (ve) {
            call('locatePath', ve.path).then((r) => {
              if (r && r.ok) { navigate(idx, r.dir).then(() => selectOnly(idx, ve.path)); }
              else toast((r && r.error) || '无法定位', 'error');
            });
            return;
          }
        }
        const entry = cur(idx).entries.find(x => x.path === row.dataset.path);
        if (entry && entry.isDir) { navigate(idx, entry.path); return; }
        // 双击打开：即时 toast 反馈（对齐旧版「正在打开」提示），失败再单独报错
        toast('正在打开 ' + fileName(row.dataset.path) + '…', 'info');
        call('openPath', row.dataset.path).then((r) => {
          if (r && r.error) toast('打开失败：' + r.error, 'error');
        });
      });
      list.addEventListener('contextmenu', (e) => {
        e.preventDefault();
        const row = e.target.closest('.row');
        if (row && !cur(idx).selected.has(row.dataset.path)) selectOnly(idx, row.dataset.path);
        setActive(idx);
        _treeMenuPos = { x: e.clientX, y: e.clientY };
        showContextMenu(e.clientX, e.clientY, idx, row ? row.dataset.path : null);
      });
      bindDragDrop(list, idx);
    });

    // 快速查看：点击卡片外的遮罩关闭（卡片内按钮各自绑定）
    const qlHost = $('#quickLookHost');
    if (qlHost) qlHost.addEventListener('click', (e) => {
      if (e.target === qlHost) closeQuickLook();
    });

    // 隐藏文件
    $('#hiddenToggle').addEventListener('click', toggleHidden);

    // 命令行
    bindCmdline();

    // 侧栏虚拟入口（最近文档 / 链接）
    $$('.virtual-place').forEach((b) => {
      b.addEventListener('click', () => {
        $$('.virtual-place').forEach(x => x.classList.remove('active'));
        b.classList.add('active');
        if (b.dataset.virtual === 'links') openLinksView();
        else if (b.dataset.virtual === 'recent') openRecentView();
      });
    });
    // 更多菜单
    const moreBtn = $('#moreBtn');
    if (moreBtn) moreBtn.addEventListener('click', (e) => {
      const r = moreBtn.getBoundingClientRect();
      showMoreMenu(r.left - 120, r.bottom + 6);
    });

    // 键盘
    document.addEventListener('keydown', onKey);
    // pointerdown 捕获阶段：右键菜单打开时，点菜单外立即同步收起，并置守卫吞掉
    // 本次点击的"清选择"副作用。原先是 pointerdown 先 clear 选择重渲染、click 才关菜单，
    // 两段式处理带来卡顿/延时感；现在一次按下即关菜单，选择保留（Finder 行为）。
    document.addEventListener('pointerdown', (e) => {
      const cm = $('#contextMenu');
      if (!cm || cm.style.display !== 'block') return;
      if (e.target.closest('#contextMenu') || e.target.closest('#subMenu')) return;
      cm.style.display = 'none';
      hideSubMenu();
      _menuDismissGuard = true;
      setTimeout(() => { _menuDismissGuard = false; }, 0);
    }, true);
    // 点空白处关闭菜单 / 取消选择（选择器用点击切换，打开当次点击不处理）
    document.addEventListener('click', (e) => {
      if (_suppressDocClick) return;
      const inCm = e.target.closest('#contextMenu');
      const inSub = e.target.closest('#subMenu');
      if (!inCm && !inSub) {
        if ($('#contextMenu').style.display === 'block') $('#contextMenu').style.display = 'none';
        if (_pickerOpen) hideSubMenu();
      }
    });
    // 二级菜单统一 hover 展开/收起：点击式选择器（_pickerOpen && !_hoverPicker）保持展开；
    // 新建文件菜单与 hover 展开的选择器在鼠标离开菜单且不在面板上时自动收起。
    $('#contextMenu').addEventListener('mouseenter', () => { if (menuBarOpen) cancelMenuBarHide(); });
    $('#contextMenu').addEventListener('mouseleave', () => {
      if (menuBarOpen) hideMenuBarSoon();
      setTimeout(() => {
        const s = $('#subMenu');
        if ((!_pickerOpen || _hoverPicker) && s && !s.matches(':hover')) hideSubMenu();
      }, 120);
    });

    // 橡皮筋框选：全局跟踪移动与松手
    document.addEventListener('mousemove', (e) => {
      if (!_rubber) return;
      const dx = e.clientX - _rubber.x0, dy = e.clientY - _rubber.y0;
      if (!_rubber.moved && Math.abs(dx) + Math.abs(dy) < 4) return;
      _rubber.moved = true;
      const band = ensureRubberBand();
      const z = uiZoom();
      const left = Math.min(e.clientX, _rubber.x0), top = Math.min(e.clientY, _rubber.y0);
      // 判定 rect 用视口坐标（与 getBoundingClientRect 同系），但 fixed 渲染尺寸需除以 z。
      band.style.left = (left / z) + 'px'; band.style.top = (top / z) + 'px';
      band.style.width = (Math.abs(dx) / z) + 'px'; band.style.height = (Math.abs(dy) / z) + 'px';
      band.style.display = 'block';
      applyRubberSelection(_rubber.list, _rubber.idx,
        { left, top, right: left + Math.abs(dx), bottom: top + Math.abs(dy) }, _rubber.base);
    });
    document.addEventListener('mouseup', () => {
      if (!_rubber) return;
      const band = $('#rubberBand'); if (band) band.style.display = 'none';
      _rubber = null;
    });

    // 分隔条拖动
    bindSplitter();
    window.addEventListener('resize', () => { saveWindow(); renderAllTabBars(); });
  }

  // WebView2 内部拖拽用的自定义 MIME（仅虚拟链接改组仍走 HTML5 DnD）
  const MIME_INTERNAL = 'application/x-filemap-paths';
  const MIME_LINK = 'application/x-filemap-link';

  /* ---------- 真实文件指针拖拽 → 后端原生 CF_HDROP ----------
     页面由本地 HTTP 提供，JS 写 text/uri-list 的 file:/// 路径会被 Chromium 系目标
     （新版 Outlook / Teams）按安全策略替换成 about:blank#blocked。改为：
     真实文件禁用 HTML5 draggable，用指针手势识别拖拽并调用 api.beginNativeDrag，
     由 Win32 DoDragDrop 提供纯 CF_HDROP；拖回本窗口时 WebView2 仍会派发
     HTML5 drop(files)，此时用 state.dragPaths 还原真实路径完成内部移动/复制。 */
  let nativeDrag = null;
  function clearNativeDrag() {
    if (nativeDrag && nativeDrag.ghost) nativeDrag.ghost.remove();
    nativeDrag = null;
    state.dragPaths = null;
    state.dragLinkIds = null;
    $$('.row.drop-target, .row.dragging').forEach(r => r.classList.remove('drop-target', 'dragging'));
  }
  function startNativeDragGesture(e, row, idx) {
    if (e.button !== 0 || nativeDrag) return;
    const p = row.dataset.path;
    if (!p || /^filemap:\/\/link\//.test(p) || !virtualEntryEditable(idx, p)) return;
    const sel = selectedPaths(idx);
    const paths = (sel.length ? sel : [p]).filter(x => x && virtualEntryEditable(idx, x));
    if (!paths.length) return;
    nativeDrag = { startX: e.clientX, startY: e.clientY, paths, fromPane: idx, fired: false, ghost: null };
  }
  function fireNativeDrag(e) {
    if (!nativeDrag || nativeDrag.fired) return;
    nativeDrag.fired = true;
    state.dragPaths = nativeDrag.paths;
    state.dragFromPane = nativeDrag.fromPane;
    // 拖拽影像由 Windows OLE 的 IDragSourceHelper 提供（真实文件图标 + 名称），
    // 不再显示前端静止小方框，避免与原生影像重叠。
    if (api && typeof api.beginNativeDrag === 'function') {
      api.beginNativeDrag(JSON.stringify(nativeDrag.paths)).then((r) => {
        if (r && r.ok === false) toast('原生文件拖放不可用，可用右键「复制文件本体」', 'warn');
      }).catch(() => {});
    }
  }
  function onNativeDragMove(e) {
    if (!nativeDrag || nativeDrag.fired) return;
    if (Math.abs(e.clientX - nativeDrag.startX) < 3 && Math.abs(e.clientY - nativeDrag.startY) < 3) return;
    fireNativeDrag(e);
  }
  document.addEventListener('mousemove', onNativeDragMove);
  // 快速把鼠标拖出窗口时可能来不及收到 mousemove，离开文档时兜底启动
  document.addEventListener('mouseleave', (e) => {
    if (nativeDrag && !nativeDrag.fired) fireNativeDrag(e);
  });
  document.addEventListener('mouseup', () => { if (nativeDrag && !nativeDrag.fired) nativeDrag = null; });
  // 原生拖放回本窗口时，阻止 WebView2 把落放文件当导航打开
  document.addEventListener('dragover', (e) => {
    if (state.dragPaths) e.preventDefault();
  });
  document.addEventListener('drop', (e) => {
    if (state.dragPaths) e.preventDefault();
  });

  function bindDragDrop(list, idx) {
    list.addEventListener('mousedown', (e) => {
      const row = e.target.closest('.row');
      if (row) startNativeDragGesture(e, row, idx);
    });
    // 用模块级变量而非闭包：跨栏拖拽时，源栏 dragstart 与目标栏 drop 是两个不同的 list 实例
    list.addEventListener('dragstart', (e) => {
      const row = e.target.closest('.row'); if (!row) return;
      const sel = selectedPaths(idx);
      let paths = sel.length ? sel : [row.dataset.path];
      // 虚拟链接条目：拖到左侧链接组节点上可改分组（不写真实文件系统）
      const linkIds = [];
      paths.forEach((p) => {
        const l = virtualLinkAt(idx, p);
        if (l && l.id && linkIds.indexOf(l.id) < 0) linkIds.push(l.id);
      });
      if (linkIds.length && linkIds.length === paths.length) {
        state.dragLinkIds = linkIds;
        state.dragFromPane = idx;
        const dtl = e.dataTransfer;
        dtl.effectAllowed = 'move';
        try {
          dtl.setData(MIME_LINK, JSON.stringify(linkIds));
          dtl.setData('text/plain', linkIds.join('\n'));
        } catch (_) {}
        row.classList.add('dragging');
        return;
      }
      // 真实文件已改走原生 CF_HDROP，绝不向 text/uri-list 写 file:/// 路径
      e.preventDefault();
    });

    list.addEventListener('dragover', (e) => {
      // 仅接受我们自己的内部拖拽，避免误接收外部无关内容
      const types = e.dataTransfer ? Array.from(e.dataTransfer.types || []) : [];
      if (types.indexOf(MIME_INTERNAL) < 0 && !state.dragPaths) return;
      const row = e.target.closest('.row');
      const isDirRow = !!(row && row.dataset.isdir === '1');
      // 聚合视图禁止写入：只有落在真实子目录行上才接受，其余显示禁止光标且不接收 drop
      if (vcur(idx) && !isDirRow) {
        e.dataTransfer.dropEffect = 'none';
        $$('.row.drop-target', list).forEach(r => r.classList.remove('drop-target'));
        return;
      }
      e.preventDefault();                       // 必须，否则 drop 不触发
      e.dataTransfer.dropEffect = e.ctrlKey ? 'copy' : 'move';
      $$('.row.drop-target', list).forEach(r => { if (r !== row) r.classList.remove('drop-target'); });
      if (isDirRow) row.classList.add('drop-target');
    });

    list.addEventListener('dragleave', (e) => {
      // 移出列表边界才清理，避免在同一 row 子元素间移动时闪烁
      if (!list.contains(e.relatedTarget)) {
        $$('.row.drop-target', list).forEach(r => r.classList.remove('drop-target'));
      }
    });

    list.addEventListener('drop', (e) => {
      e.preventDefault();
      let paths = state.dragPaths;
      if (!paths) {
        try { paths = JSON.parse(e.dataTransfer.getData(MIME_INTERNAL)); } catch (_) {}
      }
      clearNativeDrag();
      if (!paths || !paths.length) return;
      const row = e.target.closest('.row');
      const isDirRow = !!(row && row.dataset.isdir === '1');
      // 聚合视图禁止写入：只有真实子目录行可作落点，空白处/文件行一律拒绝
      const virtual = vcur(idx);
      if (virtual && !isDirRow) {
        toast('聚合视图不能接收文件，请放到其中的真实子目录', 'warn');
        return;
      }
      // 落点为目录行则进入该目录，否则进入当前目录
      const dst = isDirRow ? row.dataset.path : cur(idx).path;
      // 后端 core.copy_move 以 mode=='cut' 判定移动；此处必须用 'cut' 而非 'move'
      const mode = e.ctrlKey ? 'copy' : 'cut';
      // 原地放下 = 完全无操作。后端已有同样保护，这里提前拦截并给出明确提示，
      // 避免走到 unique_dst 生成「名字 (2)」而表现为文件被重命名。
      const inPlace = (p) => norm(p) === norm(dst) || norm(parentOf(p)) === norm(dst);
      if (mode === 'cut' && paths.every(inPlace)) {
        toast('已在原位置，文件未作改动', 'info');
        return;
      }
      const rest = mode === 'cut' ? paths.filter(p => !inPlace(p)) : paths;
      if (!rest.length) return;
      // 防止把目录拖进自身/子目录（后端也会再校验，这里减少无效请求）
      const bad = rest.some(p => norm(dst).startsWith(norm(p) + '/'));
      if (bad && mode === 'cut') { toast('不能把文件夹移动到它自己内部', 'warn'); return; }
      const fromPane = state.dragFromPane;
      trackJob(call('copyMove', JSON.stringify(rest), dst, mode), {
        op: mode === 'cut' ? '移动' : '复制', sources: rest, dst,
      }).then((r) => {
        if (r && r.ok) {
          // 目标栏聚合时 drop 只落到其中真实子目录，聚合列表本身不变；
          // 源栏若是聚合则必须重建条目，清掉被移走的旧路径（refreshPane 的聚合分支不重建）。
          refreshPane(idx);
          if (typeof fromPane === 'number' && fromPane !== idx) {
            if (vcur(fromPane)) refreshVirtualView(fromPane);
            else refreshPane(fromPane);
          }
          // 进度/toast 由 jobFinished 统一给出，这里不重复弹「已移动」
        } else if (r && r.error) {
          toast(r.error, 'error');
        }
      });
    });

    list.addEventListener('dragend', () => clearNativeDrag());
  }

  function bindSplitter() {
    const sp = $('#splitter');
    let dragging = false;
    sp.addEventListener('pointerdown', (e) => {
      cancelLayoutWidthAnim(true);
      dragging = true; sp.setPointerCapture(e.pointerId); sp.classList.add('dragging');
      e.preventDefault();
    });
    sp.addEventListener('pointermove', (e) => {
      if (!dragging) return;
      const panes = $('#panes');
      const rect = panes.getBoundingClientRect();
      let ratio = (e.clientX - rect.left) / rect.width;
      ratio = Math.max(.22, Math.min(.78, ratio));
      state.splitRatio = ratio;
      applySplitRatio();
    });
    sp.addEventListener('pointerup', (e) => {
      if (!dragging) return;
      dragging = false; sp.classList.remove('dragging');
      try { sp.releasePointerCapture(e.pointerId); } catch (_) {}
      saveWindow();
    });
  }

  function saveWindow() {
    if (!api) return;
    const panes = $('#panes'), left = $('.pane[data-side="0"]');
    if (panes && left) {
      const pw = panes.getBoundingClientRect().width || 1;
      const ratio = left.getBoundingClientRect().width / pw;
      if (ratio > 0) state.splitRatio = Math.max(.22, Math.min(.78, ratio));
    }
    // 只提交分栏比例；w/h/maximized 由原生窗口在关闭时落盘，避免被 JS 视口尺寸覆盖。
    fire('setWindowState', JSON.stringify({ splitRatio: state.splitRatio }),
      String(parseInt(getComputedStyle(document.documentElement).getPropertyValue('--nav-w')) || 220));
  }

  // 主题唯一入口：同步写 localStorage 供下次首屏预置，避免 bootstrap 与首屏竞态
  function applyTheme(name) {
    const t = name === 'light' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', t);
    try { localStorage.setItem('desktools-theme-filemap', t); } catch (e) {}
    refreshTermTheme();
  }
  function setTheme(name) {
    applyTheme(name);
    fire('setTheme', name === 'light' ? 'light' : 'dark');
  }
  function toggleTheme() {
    const cur = document.documentElement.getAttribute('data-theme') || 'dark';
    setTheme(cur === 'dark' ? 'light' : 'dark');
  }
  // 苹果风格皮肤：与明暗主题正交，只叠加视觉层，不改 DOM/布局/功能。
  // 默认开启。唯一入口：同步写 html[data-skin] + localStorage + 后端 UI 偏好；
  // 开关已移入「视图」菜单的勾选项（act=appleskin），由菜单勾选态反映当前值。
  function applySkin(on, persist) {
    const apple = !!on;
    document.documentElement.setAttribute('data-skin', apple ? 'apple' : 'standard');
    // 切回经典皮肤时清掉苹果菜单的动态展开原点，避免残留内联 transform-origin
    if (!apple) $$('#contextMenu, #subMenu').forEach(m => { if (m) m.style.transformOrigin = ''; });
    try { localStorage.setItem('desktools-skin-filemap', apple ? 'apple' : 'standard'); } catch (e) {}
    if (persist) fire('setUiPref', 'appleSkin', apple ? 'apple' : 'standard');
    refreshTermTheme();
  }
  function toggleSkin() {
    const on = document.documentElement.getAttribute('data-skin') !== 'apple';
    applySkin(on, true);
    toast(on ? '苹果风格已开启' : '已恢复经典风格');
  }
  function syncHiddenLabel() {
    // 隐藏文件入口已移到右下角状态栏：开/关用不同眼睛图标 + 激活底，避免看不出状态。
    const b = $('#hiddenToggle');
    if (b) {
      const name = state.showHidden ? 'eyeOff' : 'eye';
      b.classList.toggle('on', state.showHidden);
      b.title = (state.showHidden ? '隐藏隐藏文件' : '显示隐藏文件') + ' (Ctrl+.)';
      b.setAttribute('aria-label', state.showHidden ? '隐藏隐藏文件' : '显示隐藏文件');
      b.setAttribute('aria-pressed', state.showHidden ? 'true' : 'false');
      const holder = b.querySelector('[data-ico]');
      if (holder) {
        holder.setAttribute('data-ico', name);
        holder.innerHTML = ico(name);
      }
    }
  }
  async function toggleHidden() {
    state.showHidden = !state.showHidden;
    syncHiddenLabel();
    // 必须先等后端 _show_hidden 落定，再刷新列表：pywebview 桥接是异步的，
    // 若 setShowHidden 与 listDir 并发，listDir 会读到旧的隐藏开关，导致关掉隐藏后仍显示隐藏项。
    if (api && typeof api.setShowHidden === 'function') {
      try { await api.setShowHidden(!!state.showHidden); } catch (e) { console.error('setShowHidden', e); }
    }
    await Promise.all([refreshPane(0), refreshPane(1)]);
  }

  /* ---------- 底部多 Tab 面板：命令 Console / 搜索结果 / 任务 / 操作记录 ---------- */
  const BP_ACTS = {
    console: '',
    search: '<button class="bp-btn" data-bp="locate">定位选中</button>',
    jobs: '<button class="bp-btn stop" data-bp="cancelall">全部取消</button>',
    history: '<button class="bp-btn" data-bp="undo">↶ 撤销</button><button class="bp-btn" data-bp="redo">↷ 重做</button>',
  };
  const bp = {
    // 默认落在搜索结果，命令 Console 排在最右且需显式进入才启动终端（避免打开面板就占内存）
    tab: 'search', open: false, cmdJob: null, cmdTimer: null, delayedOpen: null,
    cmdHistory: [], lines: 0, autoFollow: true,
    term: null, fit: null, termSid: '', termPid: 0, termShell: '',
    termPending: [], termStarting: false, termResizeObs: null,
    termGen: 0, termStartPromise: null, termSwitchChain: null, termSwitching: false,
    termPullTimer: null, termResizeTimer: null, termLastCols: 0, termLastRows: 0,
    termShellPref: 'gitbash', termShells: {}, termCloseOnHide: false,
  };

  function updateBpFoot() {
    const el = $('#bpFootInfo'); if (!el) return;
    const info = {
      console: bp.termSid ? ('终端 · ' + (bp.termShell || 'shell') + ' · 滚动缓冲 2000 行')
        : '终端未启动（完整历史见 logs/filemap_cmd.log）',
      search: $('#searchResults').children.length + ' 条命中',
      jobs: $('#jobList').children.length + ' 个任务',
      history: $('#opLogList').children.length + ' 条可撤销操作',
    };
    el.textContent = info[bp.tab] || '';
  }
  function selectBottomTab(name) {
    bp.tab = name;
    $$('.bp-tab').forEach(b => b.classList.toggle('on', b.dataset.tab === name));
    $$('.bp-body').forEach(b => b.classList.toggle('on', b.dataset.body === name));
    const acts = $('#bpActs');
    if (acts) acts.innerHTML = BP_ACTS[name] || '';
    if (name === 'console' && bp.open) ensureTerminal();
    updateBpFoot();
  }
  function syncBottomToggle() {
    const b = $('#bpToggle'); if (!b) return;
    b.classList.toggle('on', bp.open);
    b.title = (bp.open ? '收起底部面板' : '打开底部面板') + ' (Ctrl+`)';
    b.setAttribute('aria-label', bp.open ? '收起底部面板' : '打开底部面板');
    b.setAttribute('aria-pressed', bp.open ? 'true' : 'false');
  }
  function openBottomPanel(tab) {
    const el = $('#bottomPanel'); if (!el) return;
    el.hidden = false; bp.open = true;
    // 主动开关面板时绝不隐式启动终端：仅显式点 Console Tab / 输入命令 / 输出按钮才激活
    const target = tab || (bp.tab === 'console' ? 'search' : bp.tab);
    selectBottomTab(target || 'search');
    syncBottomToggle();
    updateBpFoot();
  }
  function closeBottomPanel() {
    const el = $('#bottomPanel'); if (!el) return;
    el.hidden = true; bp.open = false;
    syncBottomToggle();
    if (bp.termCloseOnHide && bp.termSid) closeTerminal();
  }
  function toggleBottomPanel() {
    if (bp.open) closeBottomPanel(); else openBottomPanel();
  }
  function renderSearchResults(entries, query, scope, truncated) {
    const list = $('#searchResults'); if (!list) return;
    list.innerHTML = '';
    const rows = entries || [];
    const badge = $('#bpSearchBadge');
    if (badge) { badge.textContent = String(rows.length); badge.hidden = rows.length === 0; }
    bp.searchQuery = query || ''; bp.searchScope = scope || '';
    rows.forEach((en) => {
      const row = document.createElement('div');
      row.className = 'bp-item bp-result';
      row.title = en.path || en.name;
      // 与文件栏同构：图标 + 名称 + 标签点、大小、修改时间
      row.innerHTML = '<span class="r-name">' + fileIcon(en) +
        '<span class="hero-ico">' + infoHeroIcon(en) + '</span>' +
        '<span class="label bp-name"></span>' + fileTagDots(en) + '</span>' +
        '<span class="r-size"></span><span class="r-time"></span>';
      $('.bp-name', row).textContent = en.name;
      $('.r-size', row).textContent = en.sizeText || (en.isDir ? '' : (en.size != null ? humanSize(Number(en.size)) : ''));
      $('.r-time', row).textContent = en.mtimeText || '';
      row.addEventListener('click', () => {
        call('locatePath', en.path).then((res) => {
          if (res && res.ok) navigate(state.active, res.dir).then(() => selectOnly(state.active, en.path));
        });
      });
      list.appendChild(row);
    });
    if (!rows.length) list.innerHTML = '<div class="bp-item"><span class="bp-meta" style="margin-left:0">未匹配</span></div>';
    if (truncated) toast('结果过多，已截断', 'warn');
    updateBpFoot();
    const modal = $('#modalHost');
    if (modal && modal.classList.contains('show')) { modal.classList.remove('show'); modal.innerHTML = ''; }
    openBottomPanel('search');
  }
  function initSearchBar() {
    const bar = $('#bpSearchBar'); if (!bar || bar.dataset.ready) return;
    bar.dataset.ready = '1';
    bar.innerHTML = '<input type="text" id="bpSearchQ" placeholder="关键词 / ext:py / size:&gt;10mb / tag:重要（Enter 搜索）" aria-label="搜索条件">' +
      '<input type="text" id="bpSearchScope" placeholder="范围目录" aria-label="搜索范围" style="max-width:180px">' +
      '<button class="bp-btn" data-bp="search">搜索</button>' +
      '<button class="bp-btn" data-bp="advSearch" title="高级搜索 (F9)">高级搜索</button>' +
      '<button class="bp-btn" data-bp="saveSmart">存为智能文件夹</button>';
  }
  async function runBottomSearch(query, scope) {
    const q = String(query || '').trim();
    if (!q) return;
    const sc = String(scope || '').trim() || cur(state.active).path;
    const tags = {};
    Object.keys(state.data.fileTags || {}).forEach((k) => {
      const marks = state.data.fileTags[k];
      if (marks && marks.length) tags[k.toLowerCase()] = marks.map((m) => m.t);
    });
    const options = JSON.stringify({ recursive: true, dirs: true, hidden: !!state.showHidden, max: 5000 });
    const r = await trackJob(call('runQueryEx', q, JSON.stringify([sc]), JSON.stringify(tags), options),
      { op: '搜索', query: q, scope: sc });
    if (r && r.empty) { renderSearchResults([], q, sc, false); return; }
    if (r && r.jobId) { bp.searchJobId = r.jobId; bp.searchQuery = q; bp.searchScope = sc; }
  }
  /* ---------- 交互终端（ConPTY / pty + xterm.js 5.3） ----------
     按 Tab 懒启动：仅进入 Console Tab 才创建 xterm 与常驻 shell；
     搜索/任务/操作记录 Tab 零内存增量。关闭终端即 dispose 并杀进程树。 */
  function termTheme() {
    const cs = getComputedStyle(document.documentElement);
    const v = (k, d) => (cs.getPropertyValue(k) || '').trim() || d;
    return {
      background: v('--bg', '#ffffff'), foreground: v('--text', '#1d1d1f'),
      cursor: v('--accent', '#007aff'), cursorAccent: v('--accent-text', '#ffffff'),
      selectionBackground: v('--accent-soft', 'rgba(0,122,255,.18)'),
      black: v('--text', '#1d1d1f'), red: v('--red', '#c23b3b'),
      green: v('--green', '#14784a'), yellow: v('--amber', '#93560a'),
      blue: v('--accent', '#007aff'), magenta: '#af52de', cyan: '#32ade6',
      white: v('--text-3', '#6e6e73'), brightBlack: v('--text-3', '#8e8e93'),
      brightRed: v('--red', '#ff453a'), brightGreen: v('--green', '#4f9c76'),
      brightYellow: v('--amber', '#ffd60a'), brightBlue: v('--accent', '#0a84ff'),
      brightMagenta: '#bf5af2', brightCyan: '#64d2ff', brightWhite: v('--text', '#ffffff'),
    };
  }
  function refreshTermTheme() {
    if (bp.term) bp.term.options.theme = termTheme();
  }
  function updateTermBar() {
    const label = $('#termShellLabel');
    if (label) label.textContent = bp.termSid
      ? (bp.termShell + (bp.termPid ? ' · pid ' + bp.termPid : '') + ' · 运行中')
      : '终端未启动';
    ['#termCloseBtn', '#termIntBtn', '[data-bp="syncCwd"]'].forEach((sel) => {
      const b = $(sel); if (b) b.disabled = !bp.termSid;
    });
    const sel = $('#termShellSelect');
    if (sel) {
      sel.hidden = state.osName !== 'nt';
      sel.value = bp.termShellPref;
      [...sel.options].forEach((opt) => {
        const av = bp.termShells[opt.value];
        opt.disabled = av === false;
        opt.title = opt.disabled
          ? (opt.value === 'gitbash' ? '未检测到 Git Bash 安装' : '当前系统未安装')
          : '';
      });
    }
    updateBpFoot();
  }
  function writeTermBytes(b64) {
    try {
      const bin = atob(b64);
      const arr = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
      if (bp.term) bp.term.write(arr);
    } catch (e) {}
  }
  function disposeTerminal() {
    // 代际号自增：作废所有在途 startTerminal，旧启动返回后不得写回新终端状态
    bp.termGen++;
    bp.termStartPromise = null;
    bp.termStarting = false;
    if (bp.termPullTimer) { clearTimeout(bp.termPullTimer); bp.termPullTimer = null; }
    if (bp.termResizeTimer) { clearTimeout(bp.termResizeTimer); bp.termResizeTimer = null; }
    if (bp.termResizeObs) { try { bp.termResizeObs.disconnect(); } catch (e) {} bp.termResizeObs = null; }
    const oldFit = bp.fit, oldTerm = bp.term;
    bp.fit = null; bp.term = null;
    bp.termSid = ''; bp.termPid = 0; bp.termShell = ''; bp.termPending = [];
    bp.termLastCols = 0; bp.termLastRows = 0;
    const host = $('#consoleOutput');
    if (host) host.innerHTML = '';
    // xterm 5.3 的 _innerRefresh 由短定时器调度，dispose 后仍可能跑一次并访问
    // 已释放的 renderService.dimensions；延后释放实例，等内部刷新排空再销毁。
    if (oldFit || oldTerm) {
      setTimeout(() => {
        try { if (oldFit) oldFit.dispose(); } catch (e) {}
        try { if (oldTerm) oldTerm.dispose(); } catch (e) {}
      }, 40);
    }
  }
  // 切换 Shell：复用 xterm 实例，仅清屏并作废旧会话，避免反复 dispose/create
  // 带来的 xterm 异步刷新竞态与额外开销（完整历史仍保留在 filemap_cmd.log）。
  function resetTerminalView() {
    bp.termGen++;
    bp.termStartPromise = null;
    bp.termStarting = false;
    if (bp.termPullTimer) { clearTimeout(bp.termPullTimer); bp.termPullTimer = null; }
    if (bp.termResizeTimer) { clearTimeout(bp.termResizeTimer); bp.termResizeTimer = null; }
    if (bp.term) { try { bp.term.reset(); } catch (e) {} }
    bp.termSid = ''; bp.termPid = 0; bp.termShell = ''; bp.termPending = [];
    bp.termLastCols = 0; bp.termLastRows = 0;
    updateTermBar();
  }
  // 尺寸同步：ConPTY 用绝对光标定位（CSI H），若其行列与 xterm 不一致，光标会跳错行
  function syncTermSize(force) {
    if (!bp.term || !bp.fit) return;
    try { bp.fit.fit(); } catch (e) {}
    const c = bp.term.cols, r = bp.term.rows;
    if (c && r && (force || c !== bp.termLastCols || r !== bp.termLastRows)) {
      bp.termLastCols = c; bp.termLastRows = r;
      if (bp.termSid) fire('resizeTerminal', c, r);
    }
  }
  // 前端按帧拉取终端输出：后端读线程只入队、不阻塞推 JS，拉取时自然合批
  function startTermPull() {
    if (bp.termPullTimer) return;
    const tick = async () => {
      bp.termPullTimer = null;
      if (!bp.term || !bp.termSid) return;
      let idle = true;
      try {
        const r = await call('terminalPull');
        if (r && r.data && bp.term) {
          if (!bp.termSid || (r.sid && r.sid !== bp.termSid)) return;
          writeTermBytes(r.data);
          idle = false;
        }
      } catch (e) {}
      if (bp.term && bp.termSid) bp.termPullTimer = setTimeout(tick, idle ? 30 : 8);
    };
    bp.termPullTimer = setTimeout(tick, 0);
  }
  // 单飞启动：多次触发（点 Tab / 输入命令 / 切 Shell）只会有一次 startTerminal；
  // 代际号防止旧启动的迟到返回覆盖新会话；返回值直接兜底激活，不依赖可能丢失的 termState 信号。
  function ensureTerminal(fromSwitch) {
    if (!fromSwitch && bp.termSwitching && bp.termSwitchChain) {
      return bp.termSwitchChain.then(() => bp.termSid ? bp.term : null);
    }
    if (bp.term && bp.termSid) return Promise.resolve(bp.term);
    if (bp.termStartPromise) return bp.termStartPromise;
    const host = $('#consoleOutput');
    if (!host || !window.Terminal) { toast('终端组件未加载', 'error'); return Promise.resolve(null); }
    const myGen = bp.termGen;
    const wanted = bp.termShellPref;
    bp.termStarting = true;
    bp.termStartPromise = (async () => {
      try {
        let term = bp.term;
        if (!term) {
          term = new window.Terminal({
            scrollback: 2000, allowTransparency: true,
            cursorBlink: true, cursorStyle: 'bar',
            fontFamily: 'ui-monospace, "SF Mono", Consolas, "Microsoft YaHei", monospace',
            fontSize: 12, lineHeight: 1.35, theme: termTheme(),
          });
          bp.term = term;
          bp.termPending = [];
          term.open(host);
          if (window.FitAddon && window.FitAddon.FitAddon) {
            bp.fit = new window.FitAddon.FitAddon();
            term.loadAddon(bp.fit);
          }
          term.onData((d) => fire('sendTerminal', d));
          if (window.ResizeObserver) {
            bp.termResizeObs = new ResizeObserver(() => {
              if (!bp.term || !bp.open) return;
              if (bp.termResizeTimer) clearTimeout(bp.termResizeTimer);
              bp.termResizeTimer = setTimeout(() => { bp.termResizeTimer = null; syncTermSize(false); }, 80);
            });
            bp.termResizeObs.observe(host);
          }
        }
        // 立即 fit 启动，不额外等待：避免后台标签页 timer 节流拖慢启动；
        // 面板展开稳定后由下方 180ms 与 ResizeObserver 再对齐一次行列。
        syncTermSize(true);
        const active = cur(state.active);
        const r = await call('startTerminal', active ? active.path : '',
                             term.cols || 120, term.rows || 30, wanted);
        if (myGen !== bp.termGen) {
          // 期间已切换 Shell 或关闭终端：后端可能已经起了会话，补关一次避免残留
          fire('closeTerminal');
          return null;
        }
        if (!r || !r.ok) {
          toast((r && r.error) || '终端启动失败', 'error');
          disposeTerminal();
          updateTermBar();
          return null;
        }
        // 关键：startTerminal 已成功返回 sid，直接激活；termState 是同步 evaluate_js
        // 一次性推送，偶发失败时若只依赖信号会导致终端「未激活、必须切走再切回」。
        onTermState(r.sid, 'running', r.shell, r.cwd, r.pid);
        setTimeout(() => { if (myGen === bp.termGen) syncTermSize(true); }, 180);
        const pending = bp.termPending; bp.termPending = [];
        pending.forEach(writeTermBytes);
        startTermPull();
        updateTermBar();
        return term;
      } catch (e) {
        console.error('ensureTerminal', e);
        if (myGen === bp.termGen) disposeTerminal();
        return null;
      } finally {
        if (myGen === bp.termGen) {
          bp.termStarting = false;
          bp.termStartPromise = null;
        }
      }
    })();
    return bp.termStartPromise;
  }
  function onTermState(sid, st, shell, cwd, pid) {
    if (st === 'running') {
      // xterm 已被 dispose：忽略迟到信号，防止状态栏显示假「运行中」
      if (!bp.term) { updateTermBar(); return; }
      // 已有会话且 sid 不同：旧会话迟到的 running 不得覆盖新会话
      if (bp.termSid && bp.termSid !== sid) { updateTermBar(); return; }
      bp.termSid = sid; bp.termShell = shell || ''; bp.termPid = pid || 0;
      const pending = bp.termPending; bp.termPending = [];
      pending.forEach(writeTermBytes);
      setTimeout(() => { if (bp.termSid === sid) syncTermSize(true); }, 60);
      startTermPull();
    }
    updateTermBar();
  }
  function onTermData(sid, b64) {
    // 严格按 sid 匹配：切换 Shell 时旧会话的迟到数据不能写进新 xterm
    if (bp.termSid && (!sid || sid !== bp.termSid)) return;
    if (!bp.term) { if (bp.termStarting && bp.termPending.length < 64) bp.termPending.push(b64); return; }
    writeTermBytes(b64);
  }
  function onTermClosed(sid, reason) {
    // 严格按 sid 匹配：切换 Shell 时旧会话的 termClosed 不能 dispose 刚建好的新 xterm
    // （否则要等用户在命令行输入一次才重新激活，表现为「切到 PowerShell 终端没起来」）
    if (!bp.termSid || !sid || sid !== bp.termSid) return;
    disposeTerminal();
    updateTermBar();
  }
  async function closeTerminal() {
    if (!bp.termSid && !bp.term) return;
    const myGen = bp.termGen;
    await call('closeTerminal');
    if (myGen !== bp.termGen) return;  // 期间已切换或重开
    disposeTerminal();
    updateTermBar();
    toast('终端已关闭，内存已释放');
  }
  function syncTermCwd() {
    if (!bp.termSid) { toast('终端未启动', 'warn'); return; }
    const p = cur(state.active).path;
    let line;
    if (/git bash/i.test(bp.termShell)) {
      const msys = p.replace(/\\/g, '/').replace(/^([A-Za-z]):/, (_, d) => '/' + d.toLowerCase());
      line = "cd '" + msys.replace(/'/g, "'\\''") + "'";
    } else if (bp.termShell === 'cmd.exe') line = 'cd /d "' + p + '"';
    else if (/powershell|pwsh/i.test(bp.termShell)) line = "Set-Location -LiteralPath '" + p.replace(/'/g, "''") + "'";
    else line = "cd '" + p.replace(/'/g, "'\\''") + "'";
    fire('sendTerminal', line + '\r');
  }
  const TERM_SHELL_NAMES = { gitbash: 'Git Bash', cmd: 'CMD', powershell: 'PowerShell' };
  function switchTermShell(next) {
    const wanted = String(next || '').toLowerCase();
    if (!TERM_SHELL_NAMES[wanted] || wanted === bp.termShellPref) return Promise.resolve();
    if (bp.termShells[wanted] === false) { toast(TERM_SHELL_NAMES[wanted] + ' 未安装', 'warn'); return Promise.resolve(); }
    bp.termShellPref = wanted;
    fire('setUiPref', 'consoleShell', wanted);
    const sel = $('#termShellSelect');
    if (sel) sel.value = wanted;  // 立即反馈选择，避免下拉框看起来「没切换成功」
    // 串行化：连续快速切换时后一次目标覆盖前一次，绝不并发两次 startTerminal
    const prev = bp.termSwitchChain || Promise.resolve();
    bp.termSwitchChain = prev.catch(() => {}).then(async () => {
      if (bp.termShellPref !== wanted) return;
      bp.termSwitching = true;
      try {
        const hadSession = !!(bp.termSid || bp.term || bp.termStartPromise);
        const willReopen = !!(bp.open && bp.tab === 'console');
        // 先作废旧会话与在途启动，再关后端旧会话；即使 closeTerminal 慢/超时，
        // 后端 start() 也会在 _op_lock 内原子关闭旧会话，不会漏掉两次切换卡死。
        // 马上要在 Console Tab 重开时复用 xterm（reset），避免反复 dispose/create 的竞态；
        // 不在 Console Tab 则彻底释放。
        if (willReopen) resetTerminalView(); else disposeTerminal();
        updateTermBar();
        if (hadSession) {
          await Promise.race([
            call('closeTerminal'),
            new Promise((r) => setTimeout(r, 2500)),
          ]);
        }
        if (bp.termShellPref !== wanted) return;
        toast('已切换为 ' + TERM_SHELL_NAMES[wanted] + '，正在重开终端');
        if (bp.open && bp.tab === 'console') await ensureTerminal(true);
      } finally {
        bp.termSwitching = false;
        const s = $('#termShellSelect');
        if (s) s.value = bp.termShellPref;
      }
    });
    return bp.termSwitchChain;
  }
  async function copyTermOutput() {
    if (!bp.term) { toast('终端未启动', 'warn'); return; }
    const buf = bp.term.buffer.active;
    const lines = [];
    for (let i = 0; i < buf.length; i++) lines.push(buf.getLine(i).translateToString(true));
    try { await navigator.clipboard.writeText(lines.join('\n')); toast('已复制终端输出'); }
    catch (e) { toast('复制失败', 'warn'); }
  }
  function appendConsole(text, cls) {
    const out = $('#consoleOutput');
    if (!out || !text) return;
    const span = document.createElement('span');
    if (cls) span.className = cls;
    span.textContent = text;
    out.appendChild(span);
    bp.lines += text.split('\n').length - 1;
    if (bp.autoFollow) out.scrollTop = out.scrollHeight;
    updateBpFoot();
  }
  function showRunPill(line) {
    const el = $('#runPill'); if (!el) return;
    $('#rpName').textContent = line;
    $('#rpTime').textContent = '0.0s';
    el.hidden = false;
    const dot = $('#bpCmdDot'); if (dot) dot.hidden = false;
    const stop = $('#bpStopBtn'); if (stop) stop.disabled = false;
    clearInterval(bp.cmdTimer);
    bp.cmdTimer = setInterval(() => {
      if (!bp.cmdJob) return;
      const t = $('#rpTime');
      if (t) t.textContent = ((Date.now() - bp.cmdJob.start) / 1000).toFixed(1) + 's';
    }, 100);
  }
  function hideRunPill() {
    clearInterval(bp.cmdTimer); bp.cmdTimer = null;
    const el = $('#runPill'); if (el) el.hidden = true;
    const dot = $('#bpCmdDot'); if (dot) dot.hidden = true;
    const stop = $('#bpStopBtn'); if (stop) stop.disabled = true;
  }
  function onCmdStatus(jobId, state, elapsed, pid, line) {
    if (!bp.cmdJob || bp.cmdJob.id !== jobId) return;
    if (state === 'stopping') {
      const t = $('#rpTime'); if (t) t.textContent = '终止中…';
      const stop = $('#rpStop'); if (stop) stop.disabled = true;
    } else if (state === 'running') {
      const t = $('#rpTime'); if (t) t.textContent = Number(elapsed || 0).toFixed(1) + 's';
    }
  }
  function onCmdOutput(jobId, text, isError) {
    const j = bp.cmdJob || bp.pending;
    if (!j || (j.id && j.id !== jobId) || !text) return;
    // 后端输出泵可能早于 startCommand 的返回值到达，先缓存再按顺序回放
    if (!bp.cmdJob) { j.outs.push([text, isError]); return; }
    appendConsole(text, isError ? 'out-err' : '');
    if (isError) j.seenErr += text.length; else j.seenOut += text.length;
    if (Date.now() - j.start >= 350 && !bp.open) openBottomPanel('console');
  }
  function finishCmdJob(jobId, state, code, elapsed, stdout, stderr, truncated) {
    const j = bp.cmdJob;
    if (!j || j.id !== jobId) return;
    clearInterval(bp.cmdTimer);
    clearTimeout(bp.delayedOpen);
    const so = stdout || '', se = stderr || '';
    if (so.length > j.seenOut) appendConsole(so.slice(j.seenOut));
    if (se.length > j.seenErr) appendConsole(se.slice(j.seenErr), 'out-err');
    const slow = Date.now() - j.start >= 350;
    const label = { ok: '已完成', fail: '失败', timeout: '已超时', cancelled: '已取消' }[state] || '结束';
    let note = '\n[' + label + ' · ' + Number(elapsed || 0).toFixed(1) + 's';
    if (code != null) note += ' · 退出码 ' + code;
    if (state === 'timeout' || state === 'cancelled') note += ' · 进程树已终止';
    if (truncated) note += ' · 输出已截断';
    appendConsole(note + ']\n', state === 'ok' ? 'out-sys' : 'out-err');
    bp.cmdJob = null;
    hideRunPill();
    const rpStop = $('#rpStop'); if (rpStop) rpStop.disabled = false;
    // 快命令不弹面板不打断：输出留在 Console 中，状态栏「输出」可随时展开查看
    if (slow || state !== 'ok') {
      if (!bp.open) openBottomPanel('console');
    } else {
      setStatus('命令完成 ' + Number(elapsed || 0).toFixed(1) + 's');
    }
  }
  function onCmdFinished(jobId, state, code, elapsed, stdout, stderr, truncated) {
    const j = bp.cmdJob || bp.pending;
    if (!j || (j.id && j.id !== jobId)) return;
    if (!bp.cmdJob) {
      j.finished = [jobId, state, code, elapsed, stdout, stderr, truncated];
      return;
    }
    finishCmdJob(jobId, state, code, elapsed, stdout, stderr, truncated);
  }
  async function submitCommand(line) {
    line = String(line || '').trim();
    if (!line) return;
    bp.cmdHistory.push(line);
    if (bp.cmdHistory.length > 100) bp.cmdHistory.shift();
    // cd 同步切当前栏，并同步到已启动的交互终端
    if (/^cd\s+(.+)$/i.test(line)) {
      fire('setCmdCwd', cur(state.active).path);
      const r = await call('startCommand', line);
      if (r && r.ok && r.kind === 'cd') {
        await navigate(state.active, r.dir);
        setStatus('已切换：' + r.dir);
        if (bp.termSid) syncTermCwd();
        return;
      }
      toast((r && r.error) || '目录不存在', 'error');
      return;
    }
    // 其余命令统一交给交互终端（懒启动），不再走短命 cmdjob 主链路
    openBottomPanel('console');
    const term = await ensureTerminal();
    if (term) fire('sendTerminal', line + '\r');
  }
  function cancelRunningCommand() {
    if (!bp.cmdJob) return;
    fire('cancelCommand', bp.cmdJob.id);
    const stop = $('#rpStop'); if (stop) stop.disabled = true;
  }
  function bindBottomPanel() {
    initSearchBar();
    const toggle = $('#bpToggle');
    if (toggle) toggle.addEventListener('click', toggleBottomPanel);
    syncBottomToggle();
    const tabbar = $('#bpTabbar');
    if (tabbar) tabbar.addEventListener('click', (e) => {
      const b = e.target.closest('.bp-tab');
      if (b) openBottomPanel(b.dataset.tab);
    });
    const acts = $('#bpActs');
    if (acts) acts.addEventListener('click', (e) => {
      const b = e.target.closest('[data-bp]'); if (!b) return;
      const act = b.dataset.bp;
      if (act === 'undo') doUndo();
      else if (act === 'redo') doRedo();
      else if (act === 'locate') {
        const first = $('#searchResults .bp-item[title]');
        if (first) first.click(); else toast('暂无搜索结果', 'warn');
      } else if (act === 'cancelall') {
        if (!jobs.size) { toast('暂无可取消的任务', 'warn'); return; }
        jobs.forEach((_, id) => fire('cancelJob', id));
      }
    });
    const tbar = $('#termBar');
    if (tbar) tbar.addEventListener('click', (e) => {
      const b = e.target.closest('[data-bp]'); if (!b) return;
      const act = b.dataset.bp;
      if (act === 'syncCwd') syncTermCwd();
      else if (act === 'switchShell') switchTermShell(b.dataset.shell);
      else if (act === 'interruptTerm') fire('interruptTerminal');
      else if (act === 'copyTerm') copyTermOutput();
      else if (act === 'closeTerm') closeTerminal();
    });
    const sel = $('#termShellSelect');
    if (sel) sel.addEventListener('change', (e) => switchTermShell(e.target.value));
    const sbar = $('#bpSearchBar');
    if (sbar) {
      sbar.addEventListener('click', (e) => {
        const b = e.target.closest('[data-bp]'); if (!b) return;
        const q = $('#bpSearchQ'), sc = $('#bpSearchScope');
        if (b.dataset.bp === 'search') runBottomSearch(q ? q.value : '', sc ? sc.value : '');
        else if (b.dataset.bp === 'advSearch') openSearchWindow(sc && sc.value.trim());
        else if (b.dataset.bp === 'saveSmart') {
          const name = (q && q.value.trim()) || '智能文件夹';
          openDialog({ title: '存为智能文件夹', desc: '名称：', value: name,
            onOk: async (nm) => {
              await call('saveSmart', nm, (sc && sc.value.trim()) || cur(state.active).path,
                         (q && q.value.trim()) || bp.searchQuery || '', '', '');
              await refreshData(); toast('已保存');
            } });
        }
      });
      const q = $('#bpSearchQ');
      if (q) q.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') {
          e.preventDefault();
          const sc = $('#bpSearchScope');
          runBottomSearch(q.value, sc ? sc.value : '');
        }
      });
    }
    const jlist = $('#jobList');
    if (jlist) jlist.addEventListener('click', (e) => {
      const b = e.target.closest('[data-cancel]'); if (!b) return;
      const row = b.closest('[data-job]');
      if (row) fire('cancelJob', row.dataset.job);
    });
    const rpStop = $('#rpStop'); if (rpStop) rpStop.addEventListener('click', cancelRunningCommand);
    const rpShow = $('#rpShow'); if (rpShow) rpShow.addEventListener('click', () => {
      if (bp.open && bp.tab === 'console') closeBottomPanel();
      else openBottomPanel('console');
    });
    const resizer = $('#bpResizer');
    if (resizer) resizer.addEventListener('pointerdown', (e) => {
      e.preventDefault();
      const panelEl = $('#bottomPanel');
      const startY = e.clientY, startH = panelEl.getBoundingClientRect().height;
      const move = (ev) => {
        const h = Math.max(140, Math.min(460, Math.round(startH + startY - ev.clientY)));
        document.documentElement.style.setProperty('--bp-height', h + 'px');
      };
      const up = () => {
        window.removeEventListener('pointermove', move);
        window.removeEventListener('pointerup', up);
        const h = parseInt(getComputedStyle(document.documentElement).getPropertyValue('--bp-height'), 10) || 260;
        fire('setUiPref', 'bpHeight', h);
      };
      window.addEventListener('pointermove', move);
      window.addEventListener('pointerup', up);
    });
    document.addEventListener('keydown', (e) => {
      if (e.ctrlKey && e.key === '`') { e.preventDefault(); toggleBottomPanel(); }
      else if (e.key === 'Escape' && bp.open
               && !$('#modalHost').classList.contains('show')
               && !$('#quickLookHost').classList.contains('show')
               && !(bp.term && bp.term.buffer && bp.term.buffer.active
                    && bp.term.buffer.active.type === 'alternate')
               && (!e.target.closest || !e.target.closest('#modalHost, .quicklook-host'))) closeBottomPanel();
    });
    updateBpFoot();
  }

  /* ---------- 命令行 ---------- */
  function bindCmdline() {
    bindBottomPanel();
    const input = $('#cmdInput');
    if (!input) return;
    let hpos = -1;
    input.addEventListener('keydown', (e) => {
      if (e.key === 'ArrowUp') {
        e.preventDefault();
        if (hpos < bp.cmdHistory.length - 1) { hpos++; input.value = bp.cmdHistory[hpos] || ''; }
      } else if (e.key === 'ArrowDown') {
        e.preventDefault();
        if (hpos > 0) { hpos--; input.value = bp.cmdHistory[hpos] || ''; }
        else { hpos = -1; input.value = ''; }
      } else if (e.key === 'Enter') {
        e.preventDefault();
        const line = input.value.trim();
        if (!line) return;
        hpos = -1; input.value = '';
        submitCommand(line);
      } else if (e.key === 'Escape') {
        input.value = ''; input.blur();
      }
    });

    // 从后台切回前台：强制对齐当前可见栏，兜底覆盖轮询被系统节流或单次推送丢失的情形
    let _lastFocusSync = 0;
    const resyncOnFocus = () => {
      const now = Date.now();
      if (now - _lastFocusSync < 1000) return;
      _lastFocusSync = now;
      scheduleChange('*', false);
      syncWatch();
    };
    window.addEventListener('focus', resyncOnFocus);
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'visible') resyncOnFocus();
    });
  }

  /* ---------- 撤销 / 重做 ---------- */
  async function doUndo() {
    const r = await call('doUndo');
    if (r && r.ok) toast('已撤销：' + (r.message || ''), r.partial ? 'warn' : '');
    else toast((r && r.error) || '无法撤销', 'warn');
  }
  async function doRedo() {
    const r = await call('doRedo');
    if (r && r.ok) toast('已重做：' + (r.message || ''), r.partial ? 'warn' : '');
    else toast((r && r.error) || '无法重做', 'warn');
  }
  let opLogLoading = false;
  async function refreshOpLog() {
    if (opLogLoading) return;
    opLogLoading = true;
    const r = await call('operationHistory');
    opLogLoading = false;
    if (!Array.isArray(r)) return;
    const list = $('#opLogList'); if (!list) return;
    list.innerHTML = '';
    r.forEach((row) => {
      const el = document.createElement('div');
      el.className = 'bp-item bp-log';
      el.innerHTML = '<span class="bp-meta" style="margin-left:0"></span><span class="bp-op"></span>' +
        '<span class="bp-log-fields"></span><span class="bp-meta"></span>';
      el.children[0].textContent = row.time || '';
      $('.bp-op', el).textContent = row.op || row.label || String(row.kind || '').slice(0, 4).toUpperCase();
      const fieldsEl = $('.bp-log-fields', el);
      // 后端结构化字段（原名/新名/位置等）；旧格式流水回退到 label/detail
      const pairs = (Array.isArray(row.fields) && row.fields.length)
        ? row.fields : [['详情', row.detail || row.label || '']];
      pairs.forEach((pair) => {
        const chip = document.createElement('span');
        chip.className = 'bp-field';
        const k = document.createElement('b'), v = document.createElement('span');
        k.textContent = pair[0] || '';
        v.textContent = pair[1] == null ? '' : String(pair[1]);
        chip.appendChild(k); chip.appendChild(v);
        fieldsEl.appendChild(chip);
      });
      el.children[3].textContent = row.undone ? '已撤销' : '可撤销';
      el.title = row.detail || row.label || '';
      list.appendChild(el);
    });
    const badge = $('#bpHistoryBadge');
    if (badge) { badge.textContent = String(r.length); badge.hidden = r.length === 0; }
    updateBpFoot();
  }
  function syncUndoState(s) {
    if (!s) return;
    state.undoState = s;
    // 更多菜单里的撤销/重做置灰由菜单构建时读取 state.undoState
    refreshOpLog();
  }

  // 字母快速定位：连续输入字母按名称前缀跳转，重复同一字母在命中项间循环。
  let _locateBadge = null;
  function showLocateBadge(text) {
    if (!_locateBadge) {
      _locateBadge = document.createElement('div');
      _locateBadge.className = 'locate-badge';
      document.body.appendChild(_locateBadge);
    }
    _locateBadge.textContent = text;
    _locateBadge.classList.add('show');
    clearTimeout(state.typeTimer);
    state.typeTimer = setTimeout(() => _locateBadge && _locateBadge.classList.remove('show'), 1100);
  }
  function quickLocate(ch) {
    ch = ch.toLowerCase();
    const now = Date.now();
    if (now - state.typeAt > 1000) { state.typeBuf = ''; state.typeCycle = 0; }
    state.typeAt = now;
    if (state.typeBuf.slice(-1) === ch) state.typeCycle += 1;
    else { state.typeBuf += ch; state.typeCycle = 0; }
    const idx = state.active;
    const all = listEntries(idx);
    if (!all.length) { showLocateBadge(state.typeBuf + ' · 无匹配'); return; }
    // 用完整数据做键入定位，命中尚未渲染的条目时自动补页
    const matches = all.filter((e) => (e.name || fileName(e.path)).toLowerCase().startsWith(state.typeBuf));
    if (!matches.length) { showLocateBadge(state.typeBuf + ' · 无匹配'); return; }
    const sel = selectedPaths()[0];
    const selIdx = matches.findIndex((e) => e.path === sel);
    let pos = (selIdx + 1 + state.typeCycle) % matches.length;
    if (selIdx < 0) pos = state.typeCycle % matches.length;
    const target = ensureListPath(idx, matches[pos].path);
    selectOnly(idx, matches[pos].path);
    if (target) target.scrollIntoView({ block: 'nearest' });
    showLocateBadge(state.typeBuf + ` · ${pos + 1}/${matches.length}`);
  }
  function onKey(e) {
    const typing = /^(INPUT|TEXTAREA)$/.test(document.activeElement.tagName);
    if (typing) {
      if (e.key === 'Escape') document.activeElement.blur();
      return;
    }
    // 对话框打开时全局快捷键不穿透：尤其避免确认框里再按 Delete 叠开第二个确认框
    const modalEl = $('#modalHost');
    if (modalEl && modalEl.classList.contains('show')) return;
    const mod = e.ctrlKey || e.metaKey;
    // 字母快速定位：单字母/数字且无修饰键（打标签快捷键改为 Alt+T）
    if (!mod && !e.altKey && /^[a-zA-Z0-9]$/.test(e.key)) {
      quickLocate(e.key);
      return;
    }
    if (mod && e.shiftKey && e.key.toLowerCase() === 'l') { e.preventDefault(); toggleTheme(); return; }
    if (mod) {
      switch (e.key.toLowerCase()) {
        case 'a': e.preventDefault(); selectAllCurrent(); return;
        case 'c': e.preventDefault(); runAction('copy'); return;
        case 'x': e.preventDefault(); runAction('cut'); return;
        case 'v': e.preventDefault(); runAction('paste'); return;
        case 'r': e.preventDefault(); refreshPane(state.active); return;
        case 't': e.preventDefault(); newTabAt(state.active); return;
        case 'w': e.preventDefault(); closeTab(state.active, state.panes[state.active].activeTab); return;
        case 'z': e.preventDefault(); doUndo(); return;
        case 'y': e.preventDefault(); doRedo(); return;
        case 'l': e.preventDefault(); editPath(state.active); return;
        // Ctrl+1/2 切换激活栏（共享工具栏自动作用于该栏）
        case '1': e.preventDefault(); setActive(0); return;
        case '2': e.preventDefault(); setActive(1); return;
        case '.': e.preventDefault(); toggleHidden(); return;
      }
    }
    switch (e.key) {
      case ' ': {
        // 空格 Quick Look 切换：再次空格关闭；对话框打开时不重复触发
        const mh = $('#modalHost');
        if (quickLookOpen) { e.preventDefault(); closeQuickLook(); break; }
        if (mh && mh.classList.contains('show')) break;
        if (selectedPaths().length) { e.preventDefault(); openQuickLook(); }
        break;
      }
      case 'F2': e.preventDefault(); runAction('rename'); break;
      case 'F3': e.preventDefault(); quickPreview(); break;
      case 'F5': e.preventDefault(); refreshPane(state.active); break;
      case 'F7': e.preventDefault(); runAction('newfolder'); break;
      case 'F9': e.preventDefault(); openSearchWindow(); break;
      case 'Escape': {
        if (quickLookOpen) { e.preventDefault(); closeQuickLook(); break; }
        const cm = $('#contextMenu'), sm = $('#subMenu');
        if (sm && sm.style.display === 'block') { hideSubMenu(); e.preventDefault(); break; }
        if (cm && cm.style.display === 'block') { cm.style.display = 'none'; e.preventDefault(); break; }
        if (vcur(state.active)) { e.preventDefault(); leaveVirtual(); }
        break;
      }
      case 'Delete': e.preventDefault(); runAction(e.shiftKey ? 'purge' : 'trash'); break;
      case 'Enter': {
        const p = selectedPaths()[0];
        if (p) {
          const v = vcur(state.active);
          const ve = v && (v.entries || []).find(x => x.path === p);
          const e2 = ve || cur(state.active).entries.find(x => x.path === p);
          if (e2 && e2.isDir) navigate(state.active, p);
          else if (ve) {
            call('locatePath', p).then((r) => {
              if (r && r.ok) navigate(state.active, r.dir).then(() => selectOnly(state.active, p));
              else toast((r && r.error) || '无法定位', 'error');
            });
          }
          else { toast('正在打开 ' + fileName(p) + '…', 'info'); call('openPath', p).then((r) => { if (r && r.error) toast('打开失败：' + r.error, 'error'); }); }
        }
        break;
      }
      case 'ArrowDown': case 'ArrowUp': {
        e.preventDefault();
        const paths = listEntries(state.active).map(x => x.path);
        if (!paths.length) break;
        const sel = selectedPaths()[0];
        let i = sel ? paths.indexOf(sel) : -1;
        i = e.key === 'ArrowDown' ? Math.min(paths.length - 1, i + 1) : Math.max(0, i <= 0 ? 0 : i - 1);
        const path = paths[i];
        selectOnly(state.active, path);
        const row = ensureListPath(state.active, path);
        if (row) row.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
        break;
      }
      case 'Alt': break;
    }
    if (e.altKey) {
      // Alt+1/2/3 切视图（Ctrl+1/2 已用于切栏）
      if (e.key === '1') { e.preventDefault(); setViewMode(state.active, 'list'); return; }
      if (e.key === '2') { e.preventDefault(); setViewMode(state.active, 'grid'); return; }
      if (e.key === '3') { e.preventDefault(); setViewMode(state.active, 'gallery'); return; }
      if (e.key === 'ArrowLeft') { const p = cur(state.active); if (p && p.hpos > 0) goHistory(state.active, -1); }
      if (e.key === 'ArrowRight') { const p = cur(state.active); if (p && p.hpos < p.history.length - 1) goHistory(state.active, 1); }
      if (e.key === 'ArrowUp') navigate(state.active, parentOf(cur(state.active).path));
      if (e.key.toLowerCase() === 'g') { e.preventDefault(); editPath(state.active); }
      if (e.key.toLowerCase() === 't') {
        e.preventDefault();
        const sel = selectedPaths();
        if (sel.length) { const list = $('[data-role="filelist"]', $(`.pane[data-side="${state.active}"]`)); const r = list.getBoundingClientRect(); showTagMenu(r.left + 40, r.top + 40); }
      }
    }
  }

  /* ---------- 菜单栏（仿原生下拉） ---------- */
  let menuBarHideTimer = 0, menuBarOpen = false;
  function cancelMenuBarHide() { clearTimeout(menuBarHideTimer); menuBarHideTimer = 0; }
  function hideMenuBarSoon() {
    cancelMenuBarHide();
    menuBarHideTimer = setTimeout(() => {
      if ($('.menu-top:hover') || $('#contextMenu').matches(':hover')) return;
      closeMenuBar();
    }, 160);
  }
  function closeMenuBar() {
    cancelMenuBarHide();
    menuBarOpen = false;
    $$('.menu-top.open').forEach(x => x.classList.remove('open'));
    const cm = $('#contextMenu'); if (cm) cm.style.display = 'none';
  }

  function showMenuBar(name, x, y) {
    cancelMenuBarHide();
    menuBarOpen = true;
    showSimpleMenu(x, y, MENU_DEFS[name] || [], (act, it) => {
      closeMenuBar();
      menuAction(act);
    });
  }

  // 通用下拉菜单：items = [{label,key,act,sep,disabled}，或 {label,act:'nav:路径'}]
  function showSimpleMenu(x, y, items, onAction) {
    const menu = $('#contextMenu');
    menu.innerHTML = ''; menu.classList.remove('tag-menu');
    (items || []).forEach((it) => {
      if (it.sep) { const s = document.createElement('div'); s.className = 'msep'; menu.appendChild(s); return; }
      const el = document.createElement('div');
      el.className = 'mi' + (it.disabled ? ' disabled' : '') + (it.danger ? ' danger' : '');
      // 勾选项：appleSkin 跟随 data-skin，明暗主题跟随 data-theme，showHidden 跟随 state；
      // 勾选符统一放在条目末尾（与 CommandMap 一致），与 macOS 菜单勾选态一致。
      const root = document.documentElement;
      const checked = it.check === 'appleSkin'
        ? (root.getAttribute('data-skin') === 'apple')
        : it.check === 'emojiIcons' ? (root.getAttribute('data-emoji') === '1')
        : it.check === 'themeDark' ? (root.getAttribute('data-theme') === 'dark')
        : it.check === 'themeLight' ? (root.getAttribute('data-theme') === 'light')
        : it.check === 'showHidden' ? !!state.showHidden
        : (it.check === 'viewList' || it.check === 'viewGrid' || it.check === 'viewGallery')
          ? (normalizeView(cur(state.active).view) ===
             (it.check === 'viewList' ? 'list' : it.check === 'viewGrid' ? 'grid' : 'gallery'))
          : false;
      const checkHtml = it.check ? `<span class="mi-check${checked ? ' on' : ''}">${checked ? '✓' : ''}</span>` : '';
      el.innerHTML = menuLabelHtml(it) + (it.key ? `<span class="mk">${esc(it.key)}</span>` : '') + checkHtml;
      if (!it.disabled) el.addEventListener('click', () => {
        menu.style.display = 'none';
        if (onAction) onAction(it.act, it);
        else simpleMenuAction(it.act);
      });
      menu.appendChild(el);
    });
    placeMenu(menu, x, y, 190);
    anchorMenuOrigin(menu, x, y);
  }

  function simpleMenuAction(act) {
    if (act && act.indexOf('nav:') === 0) { activateStoredPath(act.slice(4), true); return; }
    if (act && act.indexOf('navset:') === 0) {
      const name = act.slice(7); const paths = (state.data.favSets || {})[name] || [];
      if (paths.length) activateStoredPath(paths[0], true);
      else toast('收藏集「' + name + '」为空', 'warn');
      return;
    }
  }

  // 菜单栏动作分发：复用 runAction / moreAction，并补齐专属动作
  function menuAction(act) {
    switch (act) {
      case 'refresh': refreshPane(state.active); return;
      case 'hidden': toggleHidden(); return;
      case 'appleskin': toggleSkin(); return;
      case 'emoji': {
        const on = window.FMEmoji ? window.FMEmoji.toggle() : false;
        fire('setUiPref', 'emojiIcons', on ? '1' : '0');
        toast(on ? 'Emoji 图标风格已开启' : '已恢复线性图标风格');
        return;
      }
      case 'theme-dark': setTheme('dark'); return;
      case 'theme-light': setTheme('light'); return;
      case 'preview': quickPreview(); return;
      case 'view-list': setViewMode(state.active, 'list'); return;
      case 'view-grid': setViewMode(state.active, 'grid'); return;
      case 'view-gallery': setViewMode(state.active, 'gallery'); return;
      case 'search': openSearchWindow(); return;
      case 'addfav': addCurrentToFavorites(); return;
      case 'newfolder': case 'copy': case 'cut': case 'paste': case 'rename':
      case 'trash': case 'purge': case 'selectall': case 'tagmenu':
        runAction(act); return;
      default:
        // moreAction 覆盖 undo/redo/newfile/batchrename/terminal/tagmgr/savesmart/import/export/health/font/help 等
        if (typeof moreAction === 'function') moreAction(act);
    }
  }

  function addCurrentToFavorites() {
    const path = cur(state.active).path;
    if (!path) { toast('当前没有可用目录', 'warn'); return; }
    const name = fileName(path) || path;
    call('addFavorite', name, path).then((r) => {
      toast(r && r.ok ? ('已收藏「' + name + '」') : ((r && r.error) || '收藏失败'), r && r.ok ? 'info' : 'error');
    });
  }

  /* ---------- 更多菜单 ---------- */
  function showMoreMenu(x, y) {
    const menu = $('#contextMenu');
    menu.innerHTML = ''; menu.classList.remove('tag-menu');
    const items = [
      { label: '撤销 (Ctrl+Z)', act: 'undo', disabled: state.undoState && !state.undoState.canUndo },
      { label: '重做 (Ctrl+Y)', act: 'redo', disabled: state.undoState && !state.undoState.canRedo },
      { sep: true },
      { label: '新建文件…', act: 'newfile' },
      { label: '批量重命名…', act: 'batchrename' },
      { sep: true },
      { label: '在此处打开终端', act: 'terminal' },
      { label: '标签管理…', act: 'tagmgr' },
      { label: '保存为智能文件夹…', act: 'savesmart' },
      { sep: true },
      { label: '体检（失效记录）…', act: 'health' },
      { label: '导出快照 JSON…', act: 'export' },
      { label: '导出目录手册 (MD)…', act: 'handbook_md' },
      { label: '导出目录手册 (HTML)…', act: 'handbook_html' },
      { label: '导入快照 JSON…', act: 'import' },
      { sep: true },
      { label: '字号 −', act: 'fontminus' },
      { label: '字号 ＋', act: 'fontplus' },
      { label: '字号复位', act: 'fontreset' },
      { sep: true },
      { label: '帮助与快捷键', act: 'help' },
    ];
    items.forEach((it) => {
      if (it.sep) { const s = document.createElement('div'); s.className = 'msep'; menu.appendChild(s); return; }
      const el = document.createElement('div'); el.className = 'mi' + (it.disabled ? ' disabled' : '');
      el.innerHTML = menuLabelHtml(it);
      if (!it.disabled) el.addEventListener('click', () => { menu.style.display = 'none'; moreAction(it.act); });
      menu.appendChild(el);
    });
    placeMenu(menu, x, y, 190);
  }

  function moreAction(act) {
    switch (act) {
      case 'undo': doUndo(); break;
      case 'redo': doRedo(); break;
      case 'newfile': openNewFile(); break;
      case 'batchrename': openBatchRename(); break;
      case 'terminal': call('openTerminal', cur(state.active).path); break;
      case 'tagmgr': openTagManager(); break;
      case 'savesmart': saveCurrentAsSmart(); break;
      case 'health': openHealth(); break;
      case 'export': openExport(); break;
      case 'handbook_md': openHandbook('md'); break;
      case 'handbook_html': openHandbook('html'); break;
      case 'import': openImport(); break;
      case 'fontminus': bumpFont(-10); break;
      case 'fontplus': bumpFont(10); break;
      case 'fontreset': setFont(100); break;
      case 'help': openHelp(); break;
    }
  }
  function bumpFont(d) {
    const cur = parseFloat(document.documentElement.style.fontSize) || 100;
    setFont(Math.max(80, Math.min(150, cur + d)));
  }
  function setFont(scale) {
    applyFontScale(scale); fire('setFontScale', String(scale));
  }

  /* ---------- 搜索窗口 ---------- */
  function openSearchWindow(scopeHint) {
    const host = $('#modalHost');
    clearModalEsc();
    host.innerHTML = '';
    const scrim = document.createElement('div'); scrim.className = 'scrim';
    const dlg = document.createElement('div');
    dlg.className = 'dialog search-win';
    dlg.innerHTML =
      '<h3>搜索</h3>' +
      '<div class="search-bar"><input type="text" class="q" placeholder="关键词 / ext:py / size:&gt;10mb / tag:重要 / re:正则" aria-label="查询">' +
      '<input type="text" class="scope" placeholder="范围目录" value="' + esc(scopeHint || cur(state.active).path) + '">' +
      '<select class="rec-depth" aria-label="搜索范围">' +
      '<option value="1">包含子目录</option><option value="0">仅当前目录</option></select>' +
      '<button class="dbtn primary go">搜索</button><button class="dbtn ghost stop">停止</button></div>' +
      '<div class="search-conditions" id="searchCond"></div>' +
      '<div class="search-cond-actions"><button type="button" class="ghost-btn" id="searchAddCond">＋ 添加条件</button>' +
      '<span class="hint">字段 / 运算符 / 值；条件间为「且」，可用上方查询串写 OR 与括号</span></div>' +
      '<div style="font-size:11px;color:var(--text-3);margin:6px 0 8px">' +
      '语法：子串 · 通配符 *.py · ext:py,js · extnot:js · size:&gt;10mb · type:file/dir · tag: · tagnot: · re: · date:&gt;2024-01-01 · path: · pathstart:</div>' +
      '<div class="search-results"><div style="padding:14px;color:var(--text-3)">输入条件后点搜索</div></div>' +
      '<div class="dialog-actions"><button class="dbtn ghost close">关闭</button>' +
      '<button class="dbtn save-smart">存为智能文件夹</button></div>';
    host.appendChild(scrim); host.appendChild(dlg); host.classList.add('show');
    const qEl = $('.q', dlg), scopeEl = $('.scope', dlg), resultsEl = $('.search-results', dlg);
    const depthEl = $('.rec-depth', dlg), condHost = $('#searchCond', dlg);
    const draft = { rows: [{ field: 'name', op: 'contains', value: '' }] };
    const drawCond = () => {
      condHost.innerHTML = '';
      draft.rows.forEach((r, i) => {
        const row = document.createElement('div'); row.className = 'crow';
        const fieldSel = '<select data-sf="' + i + '">' + Object.keys(FIELDS).map(k =>
          '<option value="' + k + '"' + (r.field === k ? ' selected' : '') + '>' + FIELDS[k].label + '</option>').join('') + '</select>';
        const ops = (FIELDS[r.field] || FIELDS.name).ops;
        const opSel = '<select data-so="' + i + '">' + ops.map(op =>
          '<option value="' + op[0] + '"' + (r.op === op[0] ? ' selected' : '') + '>' + op[1] + '</option>').join('') + '</select>';
        const val = r.field === 'type' ? '<input value="—" disabled>'
          : '<input data-sv="' + i + '" value="' + esc(r.value) + '" placeholder="值">';
        row.innerHTML = fieldSel + opSel + val +
          '<button type="button" class="del" data-sdel="' + i + '" title="删除条件">' + ico('close', 'sm') + '</button>';
        condHost.appendChild(row);
      });
      $$('[data-sf]', condHost).forEach(sel => sel.onchange = () => {
        const i = +sel.dataset.sf;
        draft.rows[i] = { field: sel.value, op: FIELDS[sel.value].ops[0][0], value: '' }; drawCond();
      });
      $$('[data-so]', condHost).forEach(sel => sel.onchange = () => { draft.rows[+sel.dataset.so].op = sel.value; });
      $$('[data-sv]', condHost).forEach(inp => inp.oninput = () => { draft.rows[+inp.dataset.sv].value = inp.value; });
      $$('[data-sdel]', condHost).forEach(btn => btn.onclick = () => { draft.rows.splice(+btn.dataset.sdel, 1); drawCond(); });
    };
    $('#searchAddCond', dlg).onclick = () => {
      draft.rows.push({ field: 'name', op: 'contains', value: '' }); drawCond();
    };
    drawCond();
    const combinedQuery = () => {
      const part = draft.rows.map(rowQuery).filter(Boolean).join(' ');
      const free = qEl.value.trim();
      return [free, part].filter(Boolean).join(' ');
    };
    let lastJob = null;
    const close = () => {
      document.removeEventListener('keydown', onEsc, true);
      if (lastJob) fire('cancelJob', lastJob);
      host.classList.remove('show'); host.innerHTML = '';
    };
    // ESC 关闭搜索窗：捕获阶段优先于全局 onKey，避免被虚拟视图/上下文菜单分支抢先消费。
    // 结果已转入底部面板后窗口会隐藏，此时首个 Esc 只摘除捕获监听，不吞掉面板的 Esc。
    const onEsc = (e) => { if (e.key === 'Escape') { if (!host.classList.contains('show')) { document.removeEventListener('keydown', onEsc, true); return; } e.preventDefault(); e.stopPropagation(); close(); } };
    document.addEventListener('keydown', onEsc, true);
    $('.close', dlg).addEventListener('click', close);
    scrim.addEventListener('click', close);
    const doSearch = async () => {
      resultsEl.innerHTML = '<div style="padding:14px;color:var(--text-3)">搜索中…</div>';
      const tags = {};
      Object.keys(state.data.fileTags || {}).forEach((k) => {
        const marks = state.data.fileTags[k];
        if (marks && marks.length) tags[k.toLowerCase()] = marks.map((m) => m.t);
      });
      const options = JSON.stringify({ recursive: depthEl.value === '1', dirs: true,
                                       hidden: !!state.showHidden, max: 5000 });
      const r = await trackJob(call('runQueryEx', combinedQuery(), JSON.stringify([scopeEl.value]),
                                    JSON.stringify(tags), options),
        { op: '高级搜索', query: combinedQuery(), scope: scopeEl.value });
      if (r && r.empty) { renderSearchResults([], combinedQuery(), scopeEl.value, false); return; }
      if (r && r.jobId) {
        lastJob = r.jobId;
        bp.searchJobId = r.jobId;
        bp.searchQuery = combinedQuery();
        bp.searchScope = scopeEl.value;
      }
    };
    $('.go', dlg).addEventListener('click', doSearch);
    $('.stop', dlg).addEventListener('click', () => { if (lastJob) fire('cancelJob', lastJob); });
    qEl.addEventListener('keydown', (e) => { if (e.key === 'Enter') doSearch(); });
    $('.save-smart', dlg).addEventListener('click', () => {
      openDialog({ title: '存为智能文件夹', desc: '名称：', value: qEl.value || '智能文件夹',
        onOk: async (name) => {
          await call('saveSmart', name, scopeEl.value, combinedQuery(), '', '');
          await refreshData(); toast('已保存');
        } });
    });
    // 结果由全局 onJobResult 统一回填到底部「搜索结果」Tab，不再在模态窗内劫持信号
  }

  /* ---------- 目录速览：目录信息 + 直接子项列表（文件/文件夹各自大小与修改时间） ---------- */
  function dirPreviewHtml(r) {
    const entries = Array.isArray(r.entries) ? r.entries : [];
    const rows = entries.map((e) =>
      `<div class="dv-row" title="${esc(e.path || e.name)}">` +
        `<span class="dv-ico${e.isDir ? ' dir' : ''}">${e.isDir ? ico('folder') : esc(String(e.ext || 'FILE').slice(0, 4).toUpperCase())}</span>` +
        `<span class="dv-name">${esc(e.name)}</span>` +
        `<span class="dv-size">${esc(e.isDir ? '文件夹' : (e.sizeText || humanSize(Number(e.size) || 0)))}</span>` +
        `<span class="dv-time">${esc(e.mtimeText || '')}</span>` +
      `</div>`).join('');
    return `<div class="dir-view">` +
      `<div class="dv-meta"><span>子文件夹 <b>${Number(r.dirCount) || 0}</b></span>` +
        `<span>文件 <b>${Number(r.fileCount) || 0}</b></span>` +
        (r.mtimeText ? `<span>修改日期 <b>${esc(r.mtimeText)}</b></span>` : '') +
        `<span class="dv-path" title="${esc(r.path || '')}">${esc(r.path || '')}</span></div>` +
      `<div class="dv-list">${rows || '<div class="dv-empty">此文件夹为空</div>'}</div>` +
      (r.truncated ? `<div class="dv-more">仅显示前 ${entries.length} 项，共 ${Number(r.total) || entries.length} 项</div>` : '') +
      `</div>`;
  }

  /* ---------- 快速查看 F3 ---------- */
  async function quickPreview(path) {
    const paths = path ? [path] : selectedPaths();
    if (!paths.length) { toast('请先选择文件', 'warn'); return; }
    const r = await call('previewPath', paths[0], 500);
    if (!r || !r.ok) { toast((r && r.error) || '无法预览', 'error'); return; }
    const host = $('#modalHost'); clearModalEsc(); host.innerHTML = '';
    const scrim = document.createElement('div'); scrim.className = 'scrim';
    const dlg = document.createElement('div'); dlg.className = 'dialog dialog-large viewer-dialog';
    const body = r.kind === 'dir' ? dirPreviewHtml(r)
      : r.kind === 'image' ? `<img class="viewer-img" src="file:///${esc(r.path.replace(/\\/g, '/'))}">`
      : `<pre class="viewer-text">${esc(r.text || '')}${r.truncated ? '\n\n… 仅显示前 500 行（内容已截断）' : ''}</pre>`;
    dlg.innerHTML = `<h3>${esc(r.name || fileName(paths[0]))}</h3>` + body +
      `<div class="dialog-actions"><button class="dbtn ghost close">关闭</button>` +
      `<button class="dbtn edit">用外部编辑器打开</button></div>`;
    host.appendChild(scrim); host.appendChild(dlg); host.classList.add('show');
    const close = () => { host.classList.remove('show'); host.innerHTML = ''; clearModalEsc(); };
    // 速览弹窗无输入焦点，onKey 会因 modalHost.show 提前返回；用捕获层 Esc 兜底关闭
    _dlgEsc = (e) => {
      if (e.key !== 'Escape') return;
      e.preventDefault(); e.stopPropagation(); close();
    };
    document.addEventListener('keydown', _dlgEsc, true);
    $('.close', dlg).addEventListener('click', close);
    scrim.addEventListener('click', close);
    $('.edit', dlg).addEventListener('click', () => call('openPath', paths[0]));
  }

  /* ---------- 空格 Quick Look：全屏速览（macOS 风格，材质化弹出 / Esc 关闭） ----------
     与 F3 的对话框预览共存：F3 偏文本/图片查看，空格偏即时速览卡片。
     数据同样走 previewPath；选中项来自当前栏。 */
  let quickLookOpen = false;
  async function openQuickLook() {
    const paths = selectedPaths();
    if (!paths.length) { toast('请先选择文件', 'warn'); return; }
    const path = paths[0];
    const host = $('#quickLookHost'), card = $('#quickLookCard');
    if (!host || !card) return;
    const name = fileName(path);
    const entry = (cur(state.active).entries || []).find(x => x.path === path);
    const isDir = entry ? !!entry.isDir : false;
    const sizeText = entry ? (entry.sizeText || humanSize(Number(entry.size) || 0)) : '—';
    const timeText = entry ? (entry.mtimeText || '') : '';
    const iconHtml = isDir
      ? `<span class="ql-ico dir">${ico('folder')}</span>`
      : `<span class="ql-ico">${esc(typeLabel(name))}</span>`;
    // 内容区：目录展示目录详情与子项，图片直接显示，其余展示文本预览；保持当前选择
    const r = await previewForQuickLook(path);
    const bodyHtml = r && r.kind === 'dir' ? dirPreviewHtml(r)
      : r && r.kind === 'image'
      ? `<img class="ql-image" src="file:///${esc(String(r.path || path).replace(/\\/g, '/'))}" alt="">`
      : `<pre class="ql-text">${esc((r && r.text) || '（此文件没有可预览的文本内容）')}${r && r.truncated ? '\n\n… 仅显示前 500 行（内容已截断）' : ''}</pre>`;
    card.innerHTML =
      `<button class="ql-close" data-ql="close" title="关闭 (Esc)" aria-label="关闭">${ico('close')}</button>` +
      `<div class="ql-head">${iconHtml}<h3>${esc(name)}</h3><p>${esc(path)}</p></div>` +
      `<div class="ql-meta"><span>种类 <b>${isDir ? '文件夹' : esc(typeLabel(name))}</b></span>` +
      (r && r.kind === 'dir'
        ? `<span>内容 <b>${Number(r.dirCount) || 0} 个文件夹 · ${Number(r.fileCount) || 0} 个文件</b></span>`
        : `<span>大小 <b>${esc(sizeText)}</b></span>`) +
      `${timeText ? `<span>修改 <b>${esc(timeText)}</b></span>` : ''}</div>` +
      `<div class="ql-body">${bodyHtml}</div>` +
      `<div class="ql-actions"><button class="dbtn" data-ql="open">用外部程序打开</button>` +
      `<button class="dbtn ghost" data-ql="close">关闭</button></div>`;
    host.classList.add('show');
    quickLookOpen = true;
    card.querySelector('[data-ql="open"]').addEventListener('click', () => call('openPath', path));
    card.querySelectorAll('[data-ql="close"]').forEach(b => b.addEventListener('click', closeQuickLook));
  }
  function previewForQuickLook(path) {
    if (!api || typeof api.previewPath !== 'function') return Promise.resolve(null);
    try { return Promise.resolve(api.previewPath(path, 500)).then(r => {
      if (typeof r === 'string') { try { return JSON.parse(r); } catch (_) { return null; } }
      return r;
    }).catch(() => null); }
    catch (_) { return Promise.resolve(null); }
  }
  function closeQuickLook() {
    const host = $('#quickLookHost');
    if (host) host.classList.remove('show');
    quickLookOpen = false;
  }

  /* ---------- 侧栏树右键菜单与新增 ---------- */
  function showTreeMenu(x, y, items) {
    const menu = $('#contextMenu');
    showSimpleMenu(x, y, items, (act) => treeMenuAction(act));
  }

  function showFavNodeMenu(x, y, fav) {
    showTreeMenu(x, y, [
      { label: `打开 ${fav.name}`, act: `treenav:${fav.path}` },
      { label: '编辑…', act: `favedit:${fav.path}` },
      { sep: true },
      { label: '取消收藏', act: `favdel:${fav.path}`, danger: true },
    ]);
  }
  function showFavSetMenu(x, y, name, paths) {
    showTreeMenu(x, y, [
      { label: '把当前选中加入此收藏集', act: `setadd:${name}` },
      { label: '把当前目录加入此收藏集', act: `setaddcur:${name}` },
      { sep: true },
      { label: '在新标签打开此收藏集', act: `setopen:${name}` },
      { label: '编辑名称/描述/颜色…', act: `setedit:${name}` },
      { label: '删除收藏集', act: `setdel:${name}`, danger: true },
    ]);
  }
  function showSetItemMenu(x, y, name, path) {
    // 系统内置位置（桌面/下载/文档…）只读：右键只给「打开」，不给移除。
    if (isBuiltinPath(path)) {
      showTreeMenu(x, y, [{ label: '打开', act: `treenav:${path}` }]);
      return;
    }
    showTreeMenu(x, y, [
      { label: '打开', act: `treenav:${path}` },
      { sep: true },
      { label: '从此收藏集移除', act: `setitemdel:${name}|${path}`, danger: true },
    ]);
  }
  function showSmartMenu(x, y, s) {
    showTreeMenu(x, y, [
      { label: '打开智能文件夹', act: `smartopen:${s.id}` },
      { label: '编辑…', act: `smartedit:${s.id}` },
      { sep: true },
      { label: '删除', act: `smartdel:${s.id}`, danger: true },
    ]);
  }
  function showRecentMenu(x, y, f) {
    showTreeMenu(x, y, [
      { label: '打开', act: `treenav:${f.path}` },
      { label: '在所在目录定位', act: `locate:${f.path}` },
      { sep: true },
      { label: '从最近文档移除', act: `recentdel:${f.path}`, danger: true },
    ]);
  }
  function showLinkMenu(x, y, l) {
    showTreeMenu(x, y, [
      { label: '打开链接', act: `linkopen:${l.id}` },
      { label: '编辑…', act: `linkedit:${l.id}` },
      { sep: true },
      { label: '删除', act: `linkdel:${l.id}`, danger: true },
    ]);
  }
  let _treeMenuPos = { x: 200, y: 120 };
  function showTagMenu2(x, y, name, isTag) {
    _treeMenuPos = { x, y };
    const items = [
      { label: `查看「${name}」`, act: `treenavtag:${name}` },
      { label: '给选中文件打此标签', act: `tagapply:${name}` },
      { sep: true },
      { label: '编辑名称/描述/颜色…', act: `tagedit:${name}` },
      { label: '改颜色…', act: `tagcolor:${name}` },
    ];
    if (isTag) items.push({ label: '删除标签', act: `tagdel:${name}`, danger: true });
    showTreeMenu(x, y, items);
  }

  // 移动到链接组：列出侧栏已有的组 + 未分组 + 新建组
  function showLinkMoveMenu(l) {
    const groups = [];
    (state.data.links || []).forEach((x) => {
      const g = x.group || '未分组';
      if (groups.indexOf(g) < 0) groups.push(g);
    });
    groups.sort((a, b) => a.localeCompare(b));
    const items = groups.map((g) => ({
      label: (g === (l.group || '未分组') ? '✓ ' : '') + g,
      act: 'linkmove:' + g,
    }));
    items.push({ sep: true });
    items.push({ label: '新建分组…', act: 'linkmove:__new__' });
    showSimpleMenu(_treeMenuPos.x, _treeMenuPos.y, items, (act) => {
      const g = act.slice('linkmove:'.length);
      if (g === '__new__') {
        openDialog({ title: '新建链接分组', desc: '输入分组名（用 / 表示层级）：', value: '',
          onOk: async (name) => {
            if (!name.trim()) { toast('分组名不能为空', 'warn'); return; }
            await moveLinkToGroup(l, name.trim());
          } });
      } else {
        moveLinkToGroup(l, g === '未分组' ? '' : g);
      }
    });
  }
  async function moveLinkToGroup(l, group) {
    const r = await call('updateLink', l.id, l.name || l.url, l.url, l.note || '',
      l.tags ? JSON.stringify(l.tags) : '[]', group || '');
    if (r && r.ok) {
      toast('已移动到' + (group || '未分组'));
      if (vcur(state.active)) refreshVirtualView(state.active);
      refreshData();
    } else toast((r && r.error) || '移动失败', 'error');
  }

  function parseAct(act, n) {
    const i = act.indexOf(':');
    return i < 0 ? '' : act.slice(i + 1);
  }
  function treeMenuAction(act) {
    if (!act) return;
    const cmd = act.split(':')[0];
    const v = parseAct(act);
    switch (cmd) {
      case 'treenav': activateStoredPath(v, true); break;
      case 'locate':
        call('locatePath', v).then((r) => {
          if (r && r.ok) navigate(state.active, r.dir).then(() => selectOnly(state.active, v));
          else toast((r && r.error) || '无法定位', 'error');
        });
        break;
      case 'treenavtag': openTagView(v); break;
      case 'favedit': {
        const f = (state.data.favorites || []).find(x => norm(x.path) === norm(v)) || { path: v, name: displayName(v, state.data.links) };
        openItemEditor('fav', f.path, f, getMeta('fav', f.path)); break;
      }
      case 'favrename': {
        const f = (state.data.favorites || []).find(x => norm(x.path) === norm(v)) || { path: v, name: displayName(v, state.data.links) };
        openItemEditor('fav', f.path, f, getMeta('fav', f.path)); break;
      }
      case 'favdel': call('removeFavorite', v).then(() => toast('已取消收藏')); break;
      case 'setadd': {
        const paths = selectedPaths();
        if (!paths.length) { toast('请先选择文件', 'warn'); break; }
        Promise.all(paths.map(p => call('addToSet', v, p))).then(() => toast(`已加入「${v}」`));
        break;
      }
      case 'setaddcur': call('addToSet', v, cur(state.active).path).then(() => toast(`已加入「${v}」`)); break;
      case 'setopen': openFavSetView(v, state.data.favSets[v] || []); break;
      case 'setedit': {
        const paths = state.data.favSets[v] || [];
        openItemEditor('favset', v, { name: v, count: paths.length, parent: getMeta('favset', v).parent || '' }, getMeta('favset', v)); break;
      }
      case 'setrename': openDialog({ title: '重命名收藏集', value: v,
        onOk: async (name) => { const r = await call('renameFavSet', v, name); toast(r && r.ok ? '已重命名' : ((r && r.error) || '失败'), r && r.ok ? '' : 'error'); } }); break;
      case 'setdel': call('deleteFavSet', v).then((r) => toast(r && r.ok ? '已删除收藏集' : '失败')); break;
      case 'setitemdel': {
        const parts = v.split('|'); const name = parts.shift(); const path = parts.join('|');
        call('removeFromSet', name, path).then(() => toast('已移除'));
        break;
      }
      case 'smartopen': {
        const s = (state.data.smarts || []).find(x => x.id === v); if (s) openSmartView(s); break;
      }
      case 'smartedit': {
        const s = (state.data.smarts || []).find(x => x.id === v);
        if (s) promptSmart(s); break;
      }
      case 'smartdel': call('deleteSmart', v).then(() => toast('已删除')); break;
      case 'recentdel': call('removeRecent', v).then(() => toast('已移除记录')); break;
      case 'linkopen': {
        const l = (state.data.links || []).find(x => x.id === v); if (l) call('openPath', l.url); break;
      }
      case 'linkedit': {
        const l = (state.data.links || []).find(x => x.id === v); if (l) promptLink(l); break;
      }
      case 'linkdel': call('deleteLink', v).then(() => toast('已删除链接')); break;
      case 'linkgroup': openLinkGroupView(v); break;
      case 'linkgroupnew': {
        const draft = { name: '', url: '', group: v };
        openItemEditor('link', null, draft, {}); break;
      }
      case 'linkgroupall': {
        linksInGroup(v).forEach(l => { if (l.url) call('openPath', l.url); });
        toast(`已打开「${v}」组内 ${linksInGroup(v).length} 个链接`); break;
      }
      case 'tagapply': {
        const paths = selectedPaths(); if (!paths.length) { toast('请先选择文件', 'warn'); break; }
        call('toggleTags', JSON.stringify(paths), v).then(() => toast(`已打标签「${v}」`)); break;
      }
      case 'tagedit': {
        const t = (state.data.tags || []).find(x => x.name === v) || { name: v, count: 0 };
        openItemEditor('tag', v, { name: v.split('/').pop(), count: t.count,
          parent: v.includes('/') ? v.replace(/\/[^/]*$/, '') : '' }, getMeta('tag', v)); break;
      }
      case 'tagrename': openDialog({ title: '重命名标签', value: v,
        onOk: async (name) => { const r = await call('renameTag', v, name); toast(r && r.ok ? '已重命名' : ((r && r.error) || '失败'), r && r.ok ? '' : 'error'); } }); break;
      case 'tagcolor': promptTagColor(v); break;
      case 'tagdel': call('deleteTag', v).then(() => toast('已删除标签')); break;
    }
  }

  /* ---------- 智能文件夹条件构建器 ---------- */
  const FIELDS = {
    name: { label: '名称', ops: [['contains', '包含'], ['eq', '等于'], ['starts', '开头是'], ['regex', '正则']] },
    ext: { label: '扩展名', ops: [['in', '是其一'], ['not', '不是']] },
    size: { label: '大小', ops: [['>=', '至少'], ['>', '大于'], ['<=', '至多'], ['<', '小于'], ['=', '等于']] },
    type: { label: '类型', ops: [['file', '是文件'], ['dir', '是文件夹']] },
    tag: { label: '标签', ops: [['has', '包含标签'], ['not', '不含标签']] },
    date: { label: '修改日期', ops: [['>=', '不早于'], ['<=', '不晚于'], ['=', '当天']] },
    path: { label: '路径', ops: [['contains', '包含'], ['starts', '以…开头']] },
  };
  function rowQuery(r) {
    const v = String(r.value || '').trim();
    if (!v && r.field !== 'type') return '';
    switch (r.field) {
      case 'name':
        if (r.op === 'contains') return v;
        if (r.op === 'regex') return 're:' + v;
        return 're:' + (r.op === 'starts' ? '^' : '^') + v.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + (r.op === 'eq' ? '$' : '');
      case 'ext': {
        const list = v.split(/[,，\s]+/).map(x => x.trim().replace(/^\./, '')).filter(Boolean).join(',');
        return (r.op === 'not' ? 'extnot:' : 'ext:') + list;
      }
      case 'size': return 'size:' + r.op + v.replace(/\s/g, '').toLowerCase();
      case 'type': return 'type:' + (r.op === 'dir' ? 'dir' : 'file');
      case 'tag': return (r.op === 'not' ? 'tagnot:' : 'tag:') + v;
      case 'date': return 'date:' + r.op + v;
      case 'path': return (r.op === 'starts' ? 'pathstart:' : 'path:') + v;
      default: return v;
    }
  }
  function groupQuery(g) {
    const rows = (g.rows || []).map(rowQuery).filter(Boolean);
    if (!rows.length) return '';
    if (g.logic === 'or' && rows.length > 1) return '(' + rows.join(' OR ') + ')';
    return rows.join(' ');
  }
  function smartQuery(meta) {
    const groups = meta && meta.groups || [];
    const parts = groups.map(groupQuery).filter(Boolean);
    if (!parts.length) return '';
    return parts.join(meta.logic === 'any' ? ' OR ' : ' ');
  }

  /* ---------- 统一元数据编辑器 ----------
     kind: fav | favset | smart | link | tag；id 为后端 id 或名称/路径；data 为当前条目；meta 为扩展元数据 */
  function openItemEditor(kind, id, data, meta) {
    const isNew = !id;
    const d = Object.assign({}, data || {});
    const m = Object.assign({ desc: '', color: '#8e8e93', created: '', parent: '', logic: 'all',
                              groups: [{ logic: 'and', rows: [{ field: 'name', op: 'contains', value: '' }] }] }, meta || {});
    // 标签描述以 tagDefs[name].note 为准：侧栏副标题、标签管理、悬停信息卡都读它。
    // 编辑框若只读 itemMeta.desc，旧 note 会显示为空；一点「保存」又会用空 desc 调
    // setTagNote，把原有 note 抹掉。这里把同一来源回填到编辑框，避免双字段互相覆盖。
    if (kind === 'tag' && !m.desc) m.desc = (state.data.tagDefs[id] || {}).note || '';
    if (!m.created) m.created = new Date().toISOString().slice(0, 10);
    const kindTitle = { fav: '收藏', favset: '收藏集', smart: '智能文件夹', link: '链接', tag: '标签' }[kind] || '条目';
    const host = $('#modalHost'); host.innerHTML = '';
    const scrim = document.createElement('div'); scrim.className = 'scrim';
    const box = document.createElement('div'); box.className = 'dialog editor-dialog';

    let extra = '';
    if (kind === 'favset' || kind === 'tag') {
      // 与右键「新建收藏/新建标签」一致：父级用下拉选择，不手输路径
      const parents = kind === 'tag' ? tagParentOptions() : setParentOptions();
      const current = m.parent || (String(d.name || '').includes('/')
        ? String(d.name).replace(/\/[^/]*$/, '') : '');
      if (current && !parents.some(p => p.v === current)) parents.push({ v: current, t: current });
      extra = '<div class="field"><label>所属' + (kind === 'tag' ? '标签' : '收藏集') + '</label>' +
        '<select class="f-parent">' + parents.map(p =>
          `<option value="${esc(p.v)}"${p.v === current ? ' selected' : ''}>${esc(p.t)}</option>`).join('') +
        '</select></div>';
    } else if (kind === 'smart') {
      extra = '<div class="field"><label>分组（用 / 表示层级，可留空）</label><input class="f-group" value="' + esc(d.group || m.group || '') + '" placeholder="例如 工作/交付"></div>' +
        '<div class="field"><label>范围目录</label><input class="f-scope" value="' + esc(d.scope || cur(state.active).path) + '" placeholder="例如 D:/work"></div>' +
        '<div class="field"><label>筛选条件</label>' +
        '<div class="ed-outer"><span>组间逻辑</span><span class="seg" id="outerLogic">' +
        '<button type="button" data-logic="all" class="' + (m.logic === 'all' ? 'on' : '') + '">全部满足</button>' +
        '<button type="button" data-logic="any" class="' + (m.logic === 'any' ? 'on' : '') + '">任一满足</button></span></div>' +
        '<div class="builder" id="builder"></div>' +
        '<div class="builder-actions"><button type="button" class="ghost-btn" id="addRow">＋ 添加条件</button>' +
        '<button type="button" class="ghost-btn" id="addGroup">＋ 添加条件组</button></div>' +
        '<div class="preview-q" id="previewQ"></div></div>';
    } else if (kind === 'link') {
      extra = '<div class="field"><label>网址</label><input class="f-url" value="' + esc(d.url || '') + '" placeholder="https://…"></div>' +
        '<div class="field"><label>分组</label><input class="f-group" value="' + esc(d.group || '') + '" placeholder="可选"></div>';
    }

    box.innerHTML = '<h3>' + (isNew ? '新建' : '编辑') + kindTitle + '</h3>' +
      '<p class="ed-desc">名称、描述与颜色会在侧栏列表、详情与悬停信息中统一呈现。</p>' +
      '<div class="field"><label>名称</label><input class="f-name" value="' + esc(d.name || '') + '" placeholder="输入名称"></div>' +
      '<div class="field"><label>描述</label><textarea class="f-desc" placeholder="这个条目用于什么？">' + esc(m.desc || '') + '</textarea></div>' +
      '<div class="field"><label>颜色</label><div class="swatches" id="swatches">' +
      META_COLORS.map(c => '<button type="button" class="sw' + (String(m.color).toLowerCase() === c[1] ? ' on' : '') +
        '" data-color="' + c[1] + '" title="' + c[0] + '" style="background:' + c[1] + '"></button>').join('') +
      '<label class="custom-color">自定义 <input type="color" class="f-color-custom" value="' + esc(m.color || '#8e8e93') + '"></label></div></div>' +
      extra +
      '<div class="dialog-actions">' + (isNew ? '' : '<button type="button" class="dbtn danger" id="delBtn">删除</button>') +
      '<button type="button" class="dbtn" id="cancelBtn">取消</button>' +
      '<button type="button" class="dbtn primary" id="okBtn">保存</button></div>';
    host.appendChild(scrim); host.appendChild(box); host.classList.add('show');
    const close = () => { host.classList.remove('show'); host.innerHTML = ''; };

    scrim.onclick = close;
    $('#cancelBtn', box).onclick = close;
    $('#delBtn', box) && ($('#delBtn', box).onclick = async () => {
      let r = { ok: true };
      if (kind === 'favset') r = await call('deleteFavSet', id);
      else if (kind === 'smart') r = await call('deleteSmart', id);
      else if (kind === 'link') r = await call('deleteLink', id);
      else if (kind === 'tag') r = await call('deleteTag', id);
      else if (kind === 'fav') r = await call('removeFavorite', d.path || id);
      if (r && r.ok) { await call('removeItemMeta', itemMetaKey(kind, id)); await refreshData(); toast('已删除'); close(); }
      else toast((r && r.error) || '删除失败', 'error');
    });

    $$('.sw', box).forEach(btn => btn.onclick = () => {
      $$('.sw', box).forEach(x => x.classList.remove('on'));
      btn.classList.add('on');
      $('.f-color-custom', box).value = btn.dataset.color;
    });
    $('.f-color-custom', box).oninput = (e) => {
      $$('.sw', box).forEach(x => x.classList.toggle('on', x.dataset.color.toLowerCase() === e.target.value.toLowerCase()));
    };

    if (kind === 'smart') {
      const draft = { scope: d.scope || '', logic: m.logic, groups: JSON.parse(JSON.stringify(m.groups || [])) };
      const draw = () => {
        const b = $('#builder', box); b.innerHTML = '';
        draft.groups.forEach((g, gi) => {
          const gd = document.createElement('div'); gd.className = 'cgroup';
          gd.innerHTML = '<div class="cg-head"><span class="lb">条件组 ' + (gi + 1) + '</span>' +
            '<span class="seg"><button type="button" data-glogic="and" class="' + (g.logic === 'and' ? 'on' : '') + '">AND</button>' +
            '<button type="button" data-glogic="or" class="' + (g.logic === 'or' ? 'on' : '') + '">OR</button></span>' +
            '<span class="spacer"></span><button type="button" class="mini" data-delgroup="' + gi + '">删除组</button></div>';
          (g.rows || []).forEach((r, ri) => {
            const fieldSel = '<select data-f="' + gi + '-' + ri + '">' + Object.keys(FIELDS).map(k =>
              '<option value="' + k + '"' + (r.field === k ? ' selected' : '') + '>' + FIELDS[k].label + '</option>').join('') + '</select>';
            const ops = (FIELDS[r.field] || FIELDS.name).ops;
            const opSel = '<select data-o="' + gi + '-' + ri + '">' + ops.map(op =>
              '<option value="' + op[0] + '"' + (r.op === op[0] ? ' selected' : '') + '>' + op[1] + '</option>').join('') + '</select>';
            const val = r.field === 'type'
              ? '<input value="—" disabled>'
              : '<input data-v="' + gi + '-' + ri + '" value="' + esc(r.value) + '" placeholder="值">';
            const row = document.createElement('div'); row.className = 'crow';
            row.innerHTML = fieldSel + opSel + val +
              '<button type="button" class="del" data-delrow="' + gi + '-' + ri + '" title="删除条件">' + ico('close', 'sm') + '</button>';
            gd.appendChild(row);
          });
          b.appendChild(gd);
        });
        $$('[data-glogic]', b).forEach(btn => btn.onclick = () => {
          const idx = $$('.cgroup', b).indexOf(btn.closest('.cgroup'));
          draft.groups[idx].logic = btn.dataset.glogic; draw();
        });
        $$('[data-delgroup]', b).forEach(btn => btn.onclick = () => { draft.groups.splice(+btn.dataset.delgroup, 1); draw(); });
        $$('[data-delrow]', b).forEach(btn => btn.onclick = () => {
          const parts = btn.dataset.delrow.split('-').map(Number);
          draft.groups[parts[0]].rows.splice(parts[1], 1); draw();
        });
        $$('[data-f]', b).forEach(sel => sel.onchange = () => {
          const parts = sel.dataset.f.split('-').map(Number);
          draft.groups[parts[0]].rows[parts[1]] = { field: sel.value, op: FIELDS[sel.value].ops[0][0], value: '' };
          draw();
        });
        $$('[data-o]', b).forEach(sel => sel.onchange = () => {
          const parts = sel.dataset.o.split('-').map(Number);
          draft.groups[parts[0]].rows[parts[1]].op = sel.value;
        });
        $$('[data-v]', b).forEach(inp => inp.oninput = () => {
          const parts = inp.dataset.v.split('-').map(Number);
          draft.groups[parts[0]].rows[parts[1]].value = inp.value;
          updatePreview();
        });
        updatePreview();
      };
      const updatePreview = () => {
        const q = smartQuery({ logic: draft.logic, groups: draft.groups });
        $('#previewQ', box).textContent = q || '（无条件，匹配全部）';
      };
      $$('#outerLogic button', box).forEach(btn => btn.onclick = () => {
        draft.logic = btn.dataset.logic;
        $$('#outerLogic button', box).forEach(x => x.classList.toggle('on', x === btn));
        updatePreview();
      });
      $('#addRow', box).onclick = () => {
        if (!draft.groups.length) draft.groups.push({ logic: 'and', rows: [] });
        draft.groups[0].rows.push({ field: 'name', op: 'contains', value: '' }); draw();
      };
      $('#addGroup', box).onclick = () => {
        draft.groups.push({ logic: 'and', rows: [{ field: 'name', op: 'contains', value: '' }] }); draw();
      };
      draw();
      box._smartDraft = () => draft;
    }

    $('#okBtn', box).onclick = async () => {
      const name = $('.f-name', box).value.trim();
      if (!name) { $('.f-name', box).focus(); return; }
      const desc = $('.f-desc', box).value.trim();
      const color = $('.f-color-custom', box).value;
      const parent = $('.f-parent', box) ? $('.f-parent', box).value.trim() : '';
      const metaOut = Object.assign({}, m, { desc, color, parent, created: m.created });
      let savedId = id, ok = true, err = '';

      if (kind === 'favset') {
        let finalName = name;
        if (parent && !name.includes('/')) finalName = parent + '/' + name;
        if (!isNew && finalName !== id) {
          const r = await call('renameFavSet', id, finalName);
          ok = r && r.ok; err = r && r.error;
        } else if (isNew || finalName !== id) {
          const r = await call('setFavSet', finalName, isNew ? '[]' : JSON.stringify(state.data.favSets[id] || []));
          ok = r && r.ok; err = r && r.error;
        }
        savedId = finalName;
      } else if (kind === 'fav') {
        if (!isNew && name !== (d.name || '')) {
          const r = await call('renameFavorite', d.path || id, name);
          ok = r && r.ok; err = r && r.error;
        }
      } else if (kind === 'tag') {
        let finalName = name;
        if (parent && !name.includes('/')) finalName = parent + '/' + name;
        if (isNew) {
          const r = await call('createTag', finalName, color);
          ok = r && r.ok; err = r && r.error;
        } else {
          if (finalName !== id) {
            const r = await call('renameTag', id, finalName);
            ok = r && r.ok; err = r && r.error;
          }
          if (ok) { const r = await call('setTagColor', finalName, color); ok = r && r.ok; err = r && r.error; }
        }
        if (ok) { const r = await call('setTagNote', finalName, desc); ok = r && r.ok; err = r && r.error; }
        savedId = finalName;
      } else if (kind === 'smart') {
        const draft = box._smartDraft ? box._smartDraft() : { logic: m.logic, groups: m.groups };
        const q = smartQuery(draft);
        metaOut.groups = draft.groups; metaOut.logic = draft.logic;
        const scope = $('.f-scope', box).value.trim();
        const group = $('.f-group', box) ? $('.f-group', box).value.trim() : '';
        metaOut.group = group;
        const r = await call('saveSmart', name, scope, q, isNew ? '' : id, group);
        ok = r && r.ok; err = r && r.error;
        if (r && r.smart && r.smart.id) savedId = r.smart.id;
      } else if (kind === 'link') {
        const url = $('.f-url', box).value.trim();
        const group = $('.f-group', box).value.trim();
        const r = isNew
          ? await call('addLink', url, name, desc, '[]', group)
          : await call('updateLink', id, name, url, desc, '[]', group);
        ok = r && r.ok; err = r && r.error;
        if (r && r.link && r.link.id) savedId = r.link.id;
      }

      if (!ok) { toast(err || '保存失败', 'error'); return; }
      if (!isNew && savedId !== id) await call('removeItemMeta', itemMetaKey(kind, id));
      if (kind !== 'tag') await setMeta(kind, savedId, metaOut);
      else await setMeta(kind, savedId, Object.assign({}, metaOut, { desc: '', color: '' }));
      await refreshData();
      toast('已保存');
      close();
    };
  }

  function promptNewFavSet() { openItemEditor('favset', null, { name: '' }, {}); }
  function promptNewTag() { openItemEditor('tag', null, { name: '' }, {}); }
  function promptNewSmart() { openItemEditor('smart', null, { name: '', scope: cur(state.active).path }, {}); }
  function promptSmart(s) { openItemEditor('smart', s.id, s, getMeta('smart', s.id)); }
  function promptNewLink() { openItemEditor('link', null, { name: '', url: '' }, {}); }
  function promptLink(l) { openItemEditor('link', l.id, l, getMeta('link', l.id)); }
  function promptTagColor(name) {
    const swatches = APPLE_COLOR_VALUES;
    const menu = $('#contextMenu');
    menu.innerHTML = ''; menu.classList.add('swatch-menu');
    // 纯色块，无标题文字
    const row = document.createElement('div'); row.className = 'swatch-row';
    swatches.forEach((c) => {
      const b = document.createElement('button'); b.className = 'swatch'; b.style.background = c; b.title = c;
      b.onclick = () => { menu.style.display = 'none'; call('setTagColor', name, c).then(() => toast('已改颜色')); };
      row.appendChild(b);
    });
    menu.appendChild(row);
    placeMenu(menu, _treeMenuPos.x, _treeMenuPos.y, 220);
    // 与目录色板同理：菜单项节点已被清空，抑制本次点击的自动关闭
    _suppressDocClick = true;
    setTimeout(() => { _suppressDocClick = false; }, 0);
  }

  /* ---------- 标签管理 ---------- */
  function openTagManager() {
    const host = $('#modalHost'); host.innerHTML = '';
    const scrim = document.createElement('div'); scrim.className = 'scrim';
    const dlg = document.createElement('div'); dlg.className = 'dialog';
    const tags = state.data.tags || [];
    dlg.innerHTML = '<h3>标签管理</h3>' +
      '<div class="tagmgr-list">' + (tags.length ? tags.map(t => {
        const color = (state.data.tagDefs[t.name] || {}).color || '#8e8e93';
        const note = (state.data.tagDefs[t.name] || {}).note || '';
        return `<div class="tagmgr-item" data-name="${esc(t.name)}">` +
          `<span class="tag-dot" style="background:${esc(color)}"></span>` +
          `<span class="tn-label">${esc(t.name)} · ${t.count} 项</span>` +
          `<span style="font-size:11px;color:var(--text-3)">${esc(note)}</span></div>`;
      }).join('') : '<div style="color:var(--text-3);font-size:12px">暂无标签</div>') + '</div>' +
      '<div class="dialog-actions"><button class="dbtn ghost close">关闭</button>' +
      '<button class="dbtn primary newtag">新建标签</button></div>';
    host.appendChild(scrim); host.appendChild(dlg); host.classList.add('show');
    const close = () => { host.classList.remove('show'); host.innerHTML = ''; };
    $('.close', dlg).addEventListener('click', close); scrim.addEventListener('click', close);
    $$('.tagmgr-item', dlg).forEach((it) => it.addEventListener('click', () => openTagEditor(it.dataset.name, close)));
    $('.newtag', dlg).addEventListener('click', () => openTagEditor(null, close));
  }
  function openTagEditor(name, back) {
    const tag = name ? (state.data.tagDefs[name] || {}) : {};
    openDialog({ title: name ? '编辑标签' : '新建标签', desc: '名称（/ 表示层级）：',
      value: name || '',
      onOk: async (val) => {
        if (!val.trim()) { toast('名称不能为空', 'warn'); return; }
        if (!name) { const r = await call('createTag', val, ''); if (r && r.ok) toast('已创建'); else toast((r && r.error) || '失败', 'error'); }
        else if (val !== name) { const r = await call('renameTag', name, val); if (r && r.ok) toast('已重命名'); else toast((r && r.error) || '失败', 'error'); }
      } });
  }

  /* ---------- 智能/体检/导入导出/帮助 ---------- */
  function saveCurrentAsSmart() {
    openDialog({ title: '存为智能文件夹', desc: '名称：', value: '智能文件夹',
      onOk: async (name) => {
        await call('saveSmart', name, cur(state.active).path, '', '');
        toast('已保存智能文件夹');
      } });
  }
  function openHealth() {
    call('healthCheck').then((r) => {
      const issues = (r && r.issues) || [];
      const host = $('#modalHost'); host.innerHTML = '';
      const scrim = document.createElement('div'); scrim.className = 'scrim';
      const dlg = document.createElement('div'); dlg.className = 'dialog';
      dlg.innerHTML = '<h3>体检：失效记录</h3>' +
        (issues.length ? '<div class="tagmgr-list">' + issues.map((it, i) =>
          `<label class="tagmgr-item"><input type="checkbox" class="hk" data-i="${i}" checked>` +
          `<span>[${esc(it.type)}] ${esc(it.path)}</span><span style="margin-left:auto;font-size:11px">${esc(it.owner)}</span></label>`
        ).join('') + '</div>' : '<div style="color:var(--text-3);font-size:12px">未发现失效记录</div>') +
        '<div class="dialog-actions"><button class="dbtn ghost close">关闭</button>' +
        '<button class="dbtn danger clean">清理所选记录</button></div>';
      host.appendChild(scrim); host.appendChild(dlg); host.classList.add('show');
      const close = () => { host.classList.remove('show'); host.innerHTML = ''; };
      $('.close', dlg).addEventListener('click', close); scrim.addEventListener('click', close);
      $('.clean', dlg).addEventListener('click', async () => {
        const sel = $$('.hk:checked', dlg).map((c) => issues[+c.dataset.i]);
        if (!sel.length) { toast('未选择', 'warn'); return; }
        const res = await call('cleanHealth', JSON.stringify(sel));
        toast(res && res.ok ? '已清理记录（未删文件）' : '清理失败', res && res.ok ? '' : 'error');
        close();
      });
      window._fm_health_issues = issues;
    });
  }
  function openExport() {
    openDialog({ title: '导出快照', desc: '保存路径（JSON，可留空用默认名）：', value: '',
      onOk: async (val) => {
        const path = val.trim() || (boot.home + '/filemap_snapshot.json');
        const r = await call('exportSnapshot', path);
        toast(r && r.ok ? '已导出：' + path : ((r && r.error) || '导出失败'), r && r.ok ? '' : 'error');
      } });
  }
  function openHandbook(fmt) {
    const ext = fmt === 'html' ? 'html' : 'md';
    openDialog({ title: '导出目录手册', desc: '保存路径（' + ext + '，可留空用默认名）：', value: '',
      onOk: async (val) => {
        const path = val.trim() || (boot.home + '/filemap_handbook.' + ext);
        const r = await call('exportHandbook', path, ext);
        toast(r && r.ok ? '已导出：' + path : ((r && r.error) || '导出失败'), r && r.ok ? '' : 'error');
      } });
  }
  function openImport() {
    openDialog({ title: '导入快照', desc: '快照文件路径：', value: '',
      onOk: async (val) => {
        if (!val.trim()) { toast('请输入路径', 'warn'); return; }
        openDialog({ title: '导入方式', desc: '输入 merge（合并）或 replace（整体替换）：', value: 'merge',
          onOk: async (mode) => {
            const r = await call('importSnapshot', val.trim(), (mode || 'merge').trim());
            toast(r && r.ok ? '导入成功' : ((r && r.error) || '导入失败'), r && r.ok ? '' : 'error');
          } });
      } });
  }
  /* ---------- 新建文件 / 批量重命名 ---------- */
  function openNewFile() {
    const types = state.data.newFileTypes || [];
    const host = $('#modalHost'); host.innerHTML = '';
    const scrim = document.createElement('div'); scrim.className = 'scrim';
    const dlg = document.createElement('div'); dlg.className = 'dialog';
    dlg.innerHTML = '<h3>新建文件</h3><p>选择类型：</p>' +
      '<div class="newfile-grid">' + types.map((t, i) =>
        `<button class="dbtn ghost nf-type" data-ext="${esc(t.ext)}">` +
        extBadgeHtml(t.ext) + `<span>${esc(t.label)}</span></button>`
      ).join('') + '</div>' +
      '<div class="dialog-actions"><button class="dbtn ghost close">取消</button></div>';
    host.appendChild(scrim); host.appendChild(dlg); host.classList.add('show');
    const close = () => { host.classList.remove('show'); host.innerHTML = ''; };
    $('.close', dlg).addEventListener('click', close); scrim.addEventListener('click', close);
    $$('.nf-type', dlg).forEach((b) => b.addEventListener('click', async () => {
      if (denyVirtualWrite('新建文件')) { close(); return; }
      const r = await call('newFile', cur(state.active).path, b.dataset.ext, '');
      toast(r && r.ok ? '已新建' : ((r && r.error) || '失败'), r && r.ok ? '' : 'error');
      close();
    }));
  }
  function openBatchRename() {
    const paths = selectedPaths();
    if (paths.length < 1) { toast('请先选择要重命名的文件', 'warn'); return; }
    const host = $('#modalHost'); host.innerHTML = '';
    const scrim = document.createElement('div'); scrim.className = 'scrim';
    const dlg = document.createElement('div'); dlg.className = 'dialog';
    dlg.innerHTML = '<h3>批量重命名</h3><p>每行一个新名称（按当前顺序一一对应）：</p>' +
      '<textarea class="bn-names" rows="' + Math.min(12, paths.length + 1) + '" style="width:100%;font:inherit;padding:8px">' +
      paths.map((p) => fileName(p)).join('\n') + '</textarea>' +
      '<div class="bn-preview" style="font-size:11px;color:var(--text-3);margin-top:8px;max-height:120px;overflow:auto"></div>' +
      '<div class="dialog-actions"><button class="dbtn ghost close">取消</button>' +
      '<button class="dbtn ghost preview">预览</button>' +
      '<button class="dbtn primary apply">应用</button></div>';
    host.appendChild(scrim); host.appendChild(dlg); host.classList.add('show');
    const close = () => { host.classList.remove('show'); host.innerHTML = ''; };
    $('.close', dlg).addEventListener('click', close); scrim.addEventListener('click', close);
    const buildPairs = () => {
      const names = $('.bn-names', dlg).value.split('\n').map(s => s.trim());
      return paths.map((p, i) => [p, names[i] || '']);
    };
    $('.preview', dlg).addEventListener('click', async () => {
      const r = await call('previewBatchRename', JSON.stringify(buildPairs()));
      const pv = $('.bn-preview', dlg);
      if (!r) return;
      pv.innerHTML = (r.errors || []).length
        ? '<span style="color:var(--red)">' + esc(r.errors.join('；')) + '</span>'
        : '✓ ' + (r.plan || []).length + ' 项无冲突';
    });
    $('.apply', dlg).addEventListener('click', async () => {
      const r = await call('applyBatchRename', JSON.stringify(buildPairs()));
      toast(r && r.ok ? ('已重命名 ' + r.count + ' 项') : ((r && r.error) || '重命名失败'),
            r && r.ok ? '' : 'error');
      if (r && r.ok) close();
    });
  }
  function openHelp() {
    const host = $('#modalHost'); host.innerHTML = '';
    const scrim = document.createElement('div'); scrim.className = 'scrim';
    const dlg = document.createElement('div'); dlg.className = 'dialog';
    dlg.innerHTML = '<h3>FileMap · 帮助与快捷键</h3>' +
      '<pre class="viewer-text">' + [
        '核心价值：命名层级标签 · 智能搜索 · 虚拟链接',
        '',
        'F2 重命名   空格 快速查看   F5 刷新   F7 新建文件夹   F9 搜索',
        'Delete 删除到回收站（需确认）   Shift+Delete 永久删除（需确认）   Enter 打开/进入（带提示）',
        'Ctrl+C/X/V 复制/移动/粘贴   Ctrl+A 全选   Ctrl+. 隐藏文件   Ctrl+Shift+L 切换主题',
        'Alt+G 地址栏原位编辑路径   Alt+←/→/↑ 后退/前进/上级   ↑/↓ 选择   T 打标签   Esc 退出聚合视图',
        '地址栏：点路径文字跳转，点每段右侧箭头列出子文件夹；点编辑图标或空白处原地改路径，点「前往」或回车前往。',
        '地址栏按钮：编辑路径 · 浏览选择文件夹 · 系统文件管理器打开 · 复制完整路径 · 上级（上级请用导航栏按钮）。',
        '文件右键「复制完整路径」可复制选中项全路径（Ctrl+Alt+I）。',
        '过滤语法：a&b 同时含 / a;b 任一含 / ~x 排除（Ctrl+Enter 可作用于两栏）。',
        '',
        '侧栏：收藏集 / 智能文件夹 / 最近文档 / 链接 / 标签五区；右键可新增/改名/删除，文件拖到收藏集或标签节点可归类。',
        '多标签页：右键 → 标签颜色 → 直接点色块改色（无需弹框）。',
        '更多菜单（⋯）：标签管理、体检、导入导出、字号、终端。',
        '查询语法：子串 · *.py · ext:py · size:>10mb · type:file · tag:用例 · re:正则 · date:>2024-01-01',
      ].join('\n') + '</pre>' +
      '<div class="dialog-actions"><button class="dbtn primary close">知道了</button></div>';
    host.appendChild(scrim); host.appendChild(dlg); host.classList.add('show');
    const close = () => { host.classList.remove('show'); host.innerHTML = ''; };
    $('.close', dlg).addEventListener('click', close); scrim.addEventListener('click', close);
  }
  function maybeOnboarding() {
    if (boot && boot.onboardingSeen) return;
    setTimeout(() => {
      toast('① 给文件打命名层级标签，跨目录一秒找齐');
      setTimeout(() => toast('② 智能搜索：ext / size / tag / 正则组合'), 700);
      setTimeout(() => toast('③ 把网页拖进来变成虚拟链接，不落磁盘'), 1400);
      fire('setOnboardingSeen');
    }, 500);
  }

  // setShowHidden 无 result，fire 传的是布尔键（api 端按 truthy 处理 boolean）——修正为显式布尔
  const _fire = fire;
  fire = function (name, ...args) {
    if (name === 'setShowHidden') {
      if (api && typeof api.setShowHidden === 'function') api.setShowHidden(!!args[0]);
      return;
    }
    if (name === 'setTheme' || name === 'setActivePane') {
      if (api && typeof api[name] === 'function') api[name](args[0]);
      return;
    }
    return _fire(name, ...args);
  };

  document.addEventListener('DOMContentLoaded', () => {
    init().catch((err) => { setStatus('初始化失败：' + err); console.error(err); });
  });
})();
