/* ui-common/ui.js — FileMap / CommandMap 共享前端工具
   暴露 window.FMUI：线性 SVG 图标库、esc、树节点构建器（含导轨）、菜单定位。
   两个 app 的 index.html 在 app.js 之前加载；app.js 内部以 const 别名引用，
   旧调用点零改动。无网络、无外部依赖。 */
(function () {
  'use strict';

  const SVG_PATHS = {
    copy: '<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2"/>',
    cut: '<circle cx="6" cy="6" r="2.4"/><circle cx="6" cy="18" r="2.4"/><path d="M8 8l10 8M8 16L18 8"/>',
    paste: '<path d="M9 4h6M9 4V3h6v1"/><rect x="5" y="4" width="14" height="17" rx="2"/><path d="M9 10h6M9 14h6M9 18h4"/>',
    new: '<path d="M3 7h6l2 2h10v10H3z"/><path d="M12 12v5M9.5 14.5h5"/>',
    rename: '<path d="M4 20h4L19 9l-4-4L4 16z"/><path d="M14 6l4 4"/>',
    trash: '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v6M14 11v6"/>',
    zip: '<path d="M6 3h9l3 3v15H6z"/><path d="M9 3v3M12 3v3M15 6h3M10 12h4v6h-4z"/>',
    unzip: '<path d="M6 3h9l3 3v15H6z"/><path d="M9 3v3M12 3v3M15 6h3"/><path d="M10 11h4l-2 7z"/>',
    tag: '<path d="M3 12V4h8l9 9-8 8z"/><circle cx="7.5" cy="7.5" r="1.3"/>',
    search: '<circle cx="10.5" cy="10.5" r="6.5"/><path d="M15.5 15.5L21 21"/>',
    more: '<circle cx="5" cy="12" r="1.3"/><circle cx="12" cy="12" r="1.3"/><circle cx="19" cy="12" r="1.3"/>',
    theme: '<path d="M20 14.5A8.5 8.5 0 0 1 9.5 4 8.5 8.5 0 1 0 20 14.5z"/>',
    back: '<path d="M15 5l-7 7 7 7"/>',
    forward: '<path d="M9 5l7 7-7 7"/>',
    up: '<path d="M5 15l7-7 7 7"/>',
    refresh: '<path d="M20 11a8 8 0 1 0-2 6"/><path d="M20 5v6h-6"/>',
    swap: '<path d="M4 8h13M14 5l3 3-3 3M20 16H7M10 13l-3 3 3 3"/>',
    close: '<path d="M6 6l12 12M18 6L6 18"/>',
    clear: '<circle cx="12" cy="12" r="9"/><path d="M5.6 5.6l12.8 12.8"/>',
    folder: '<path d="M3 7h6l2 2h10v10H3z"/>',
    // OneDrive 式目录颜色：着色时用实心文件夹，颜色一眼可见
    folderSolid: '<path d="M3 7h6l2 2h10v10H3z" fill="currentColor" stroke="none"/>',
    file: '<path d="M6 3h8l4 4v14H6z"/><path d="M14 3v5h4"/>',
    link: '<path d="M9 15l6-6"/><path d="M8 12l-2 2a3 3 0 0 0 4 4l2-2M16 12l2-2a3 3 0 0 0-4-4l-2 2"/>',
    desktop: '<rect x="3" y="5" width="18" height="12" rx="2"/><path d="M9 20h6M12 17v3"/>',
    download: '<path d="M12 4v10m0 0 4-4m-4 4-4-4M5 18h14"/>',
    doc: '<path d="M7 3h7l4 4v14H7z"/><path d="M14 3v5h4M10 13h5"/>',
    image: '<rect x="3" y="5" width="18" height="14" rx="2"/><circle cx="8" cy="10" r="1.5"/><path d="m5 18 5-5 3 3 3-4 3 6"/>',
    music: '<path d="M9 18V6l10-2v12"/><circle cx="6" cy="18" r="3"/><circle cx="16" cy="16" r="3"/>',
    video: '<rect x="3" y="6" width="18" height="12" rx="2"/><path d="m10 9 5 3-5 3z"/>',
    drive: '<rect x="3" y="6" width="18" height="12" rx="2"/><circle cx="17" cy="12" r="1"/><path d="M7 12h6"/>',
    home: '<path d="m3 11 9-7 9 7v9H3z"/><path d="M9 20v-6h6v6"/>',
    star: '<path d="m12 3 2.8 5.7 6.2.9-4.5 4.4 1 6.2L12 17.4 6.5 20.2l1-6.2L3 9.6l6.2-.9z"/>',
    sparkle: '<path d="M12 3v6M9 6h6M6 15l1 2 2 1-2 1-1 2-1-2-2-1 2-1zM18 12l.6 1.4L20 14l-1.4.6L18 16l-.6-1.4L16 14l1.4-.6z"/>',
    clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    chevron: '<path d="M9 6l6 6-6 6"/>',
    expand: '<path d="M6 9l6 6 6-6"/>',
    lock: '<rect x="5" y="10" width="14" height="10" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3"/>',
    unlock: '<rect x="5" y="10" width="14" height="10" rx="2"/><path d="M8 10V7a4 4 0 0 1 7-2.5"/>',
    grid: '<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/>',
    list: '<path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01"/>',
    edit: '<path d="M4 20h4L19 9l-4-4L4 16z"/><path d="M14 6l4 4"/>',
    explorer: '<path d="M3 8h6l2 2h10v10H3z"/><path d="M3 8V6h6l2 2"/>',
    tree: '<rect x="3" y="4" width="6" height="5" rx="1"/><rect x="15" y="4" width="6" height="5" rx="1"/><rect x="9" y="15" width="6" height="5" rx="1"/><path d="M6 9v3h12V9M12 12v3"/>',
    terminal: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="m7 9 3 3-3 3M13 15h4"/>',
    // 底部抽屉/面板：窗口下沿分隔线 + 中央把手，区别于 terminal 的命令提示符图标
    panelBottom: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 15h18"/><path d="M10 18h4"/>',
    save: '<path d="M5 3h11l3 3v15H5z"/><path d="M8 3v6h8V3M8 21v-7h8v7"/>',
    plus: '<path d="M12 5v14M5 12h14"/>',
    // 新建标签：带 + 的标签页，区别于普通 plus（新建文件/文件夹）
    newtab: '<path d="M3 7h11l2 2h5v10H3z"/><path d="M11 12v5M8.5 14.5h5"/>',
    minus: '<path d="M5 12h14"/>',
    check: '<path d="m5 12 5 5L20 7"/>',
    warn: '<path d="M12 3 2 20h20z"/><path d="M12 9v5M12 17h.01"/>',
    import: '<path d="M12 3v12m0 0l4-4m-4 4l-4-4M4 20h16"/>',
    export: '<path d="M12 15V3m0 0l4 4m-4-4L8 7M4 20h16"/>',
    eye: '<path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7-10-7-10-7z"/><circle cx="12" cy="12" r="3"/>',
    eyeOff: '<path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19m-6.72-1.07a3 3 0 1 1-4.24-4.24"/><path d="M1 1l22 22"/>',
    health: '<path d="M3 12h4l2-6 4 12 2-6h6"/>',
    undo: '<path d="M9 7l-5 5 5 5"/><path d="M4 12h10a5 5 0 0 1 0 10"/>',
    redo: '<path d="M15 7l5 5-5 5"/><path d="M20 12H10a5 5 0 0 0 0 10"/>',
    text: '<path d="M5 5h14M12 5v14M9 19h6"/>',
    globe: '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c3 3 3 15 0 18M12 3c-3 3-3 15 0 18"/>',
    help: '<circle cx="12" cy="12" r="9"/><path d="M9.5 9a2.5 2.5 0 1 1 4 2c-1 .8-1.5 1.2-1.5 2.5M12 17h.01"/>',
    lock2: '<path d="M5 11h14v10H5zM8 11V8a4 4 0 0 1 8 0"/>',
    key: '<circle cx="8" cy="15" r="4"/><path d="m11 12 8-8 2 2-2 2 2 2-2 2-2-2-2 2"/>',
  
    freq: '<path d="M3 17l5-5 4 4 8-8"/><path d="M20 8v5h-5"/>',
    recent: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    sets: '<path d="M3 8h6l2 2h10v10H3z"/><path d="M3 8V6h6l2 2"/>',
    // FileMap 收藏集专属：层叠符号，避免与普通目录 folder 图标混淆
    favset: '<path d="M12 3 3 8l9 5 9-5-9-5Z"/><path d="m3 12 9 5 9-5"/>',
    smarts: '<path d="m12 3 2.2 5.2L20 9l-4 4 1 6-5-3-5 3 1-6-4-4 5.8-.8z"/>',
    cmd: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="m7 9 3 3-3 3M13 15h4"/>',
    play: '<path d="M8 5v14l11-7z"/>',
    stop: '<rect x="6" y="6" width="12" height="12" rx="1"/>',
    stats: '<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M7 15v3M12 11v7M17 7v11"/>',
  };

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, (c) =>
      ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }
  function ico(name, cls) {
    const body = SVG_PATHS[name] || SVG_PATHS.file;
    return '<span class="ic svg ' + (cls || '') + '" aria-hidden="true">' +
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" ' +
      'stroke-linecap="round" stroke-linejoin="round">' + body + '</svg></span>';
  }
  function vpW() { return window.innerWidth || document.documentElement.clientWidth || 1280; }
  function vpH() { return window.innerHeight || document.documentElement.clientHeight || 820; }
  // 菜单先显示再测量尺寸，避免 offsetHeight=0 导致贴底菜单被截断
  function placeMenu(el, x, y, fallbackW) {
    el.style.display = 'block';
    el.style.left = '0px'; el.style.top = '0px';
    const w = el.offsetWidth || fallbackW || 200, h = el.offsetHeight;
    el.style.left = Math.max(6, Math.min(x, vpW() - w - 8)) + 'px';
    el.style.top = Math.max(6, Math.min(y, vpH() - h - 8)) + 'px';
  }
  // 方案B 导轨几何：每层竖线的 x（对齐该层 chevron 中心），close 表示末子收口
  function guideGeom(depth, lastFlags) {
    const g = [], src = lastFlags || [];
    const off = src.length > depth ? 1 : 0;
    for (let i = 0; i < depth; i++) g.push({ x: 15 + i * 14, close: !!src[i + off] });
    return g;
  }
  // 高亮整条祖先路径：选中项 + 所有祖先一起点亮
  function lightTreePath(node) {
    const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));
    const all = $$('.tree-node[data-tkey]');
    const byKey = {};
    all.forEach((n) => { byKey[n.dataset.tkey] = n; });
    const chain = new Set();
    let key = node.dataset.tkey;
    while (key && byKey[key]) { chain.add(key); key = byKey[key].dataset.tparent || ''; }
    all.forEach((n) => n.classList.toggle('lit', chain.has(n.dataset.tkey)));
  }
  // 统一树节点：FileMap 收藏树 / CommandMap 左侧导航共用同一套 DOM 与导轨几何
  function mkTreeNode(o) {
    const b = document.createElement('button');
    b.className = 'tree-node' + (o.active ? ' active' : '') + (o.ghost ? ' ghost' : '') +
      (o.expanded ? ' expanded' : '') + (o.className ? ' ' + o.className : '');
    b.dataset.depth = String(o.depth || 0);
    b.style.setProperty('--indent', (8 + (o.depth || 0) * 14) + 'px');
    if (o.color) b.style.setProperty('--item-color', o.color);
    if (o.tkey) b.dataset.tkey = o.tkey;
    if (o.tparent) b.dataset.tparent = o.tparent;
    let inner = '';
    if (o.guides && o.guides.length) {
      inner += '<span class="tn-guides">';
      o.guides.forEach((g) => {
        inner += '<i class="tn-guide' + (g.close ? ' close' : '') + '" style="left:' + g.x + 'px"></i>';
      });
      const last = o.guides[o.guides.length - 1];
      inner += '<i class="tn-elbow" style="left:' + last.x + 'px"></i></span>';
    }
    if (o.onToggle !== undefined && o.onToggle !== null) inner += '<span class="tw">' + ico('expand') + '</span>';
    else if (o.chevronSlot || (o.expanded === undefined && o.depth === 0)) inner += '<span class="tw"></span>';
    if (o.dot) inner += '<span class="tag-dot" style="background:' + esc(o.dot) + '"></span>';
    else if (o.icon) {
      const solid = o.color && (o.icon === 'folder' || o.icon === 'drive') ? 'folderSolid' : null;
      inner += '<span class="tn-ic' + (o.icon === 'favset' ? ' is-favset' : '') + '"' +
        (solid ? ' data-solid="1" style="color:' + esc(o.color) + '"' : '') +
        '>' + ico(solid || o.icon, o.icon === 'favset' ? 'favset-ic' : '') + '</span>';
    } else if (o.color) inner += '<span class="tn-mark"></span>';
    // 描述统一只在 hover 信息卡（FileMap treeTip / CommandMap 原生 title）显示，
    // 列表节点一律单行；忽略 o.desc，避免任一 app 把描述塞回行内副标题。
    if (o.title) b.title = o.title;
    inner += '<span class="tn-label">' + esc(o.label) + '</span>';
    if (o.count != null) inner += '<span class="tn-count">' + o.count + '</span>';
    if (o.onEdit) inner += '<span class="tn-edit" title="编辑" data-edit="1">' + ico('edit', 'sm') + '</span>';
    else if (o.editSlot) inner += '<span class="tn-edit-space"></span>';
    b.innerHTML = inner;
    b.addEventListener('click', (e) => {
      if (e.target.closest('[data-edit]') && o.onEdit) { e.stopPropagation(); o.onEdit(); return; }
      if (e.target.closest('.tw') && o.onToggle) { o.onToggle(); return; }
      if (o.tkey) lightTreePath(b);
      if (o.onClick) o.onClick();
    });
    return b;
  }

  window.FMUI = {
    SVG_PATHS, ico, esc, placeMenu, guideGeom, lightTreePath, mkTreeNode,
    badgeIcon: (name, tone) => '<span class="pic' + (tone ? ' tone-' + tone : '') + '">' + ico(name) + '</span>',
  };
})();
