/* CommandMap Emoji 图标覆盖层（纯图标层，零业务/功能逻辑）
   原理：不改动任何现有 DOM 结构、事件与渲染函数，仅在 .ic 图标宿主内追加一枚
   .emoji-glyph；由 html[data-emoji="1"] 统一切换，与 data-skin / data-theme 正交。 */
(function () {
  'use strict';

  const NAMES = {
    copy:'📋', cut:'✂️', paste:'📌', new:'📂', rename:'✏️', trash:'🗑️',
    zip:'🗜️', unzip:'📤', tag:'🏷️', search:'🔍', more:'⋯', theme:'🌙',
    back:'⬅️', forward:'➡️', up:'⬆️', refresh:'⟳', swap:'🔁', close:'✖️',
    clear:'🚫', folder:'📁', folderSolid:'📁', file:'📄', link:'🔗',
    desktop:'🖥️', download:'⬇️', doc:'📝', image:'🖼️', music:'🎵',
    video:'🎬', drive:'💽', home:'🏠', star:'⭐', sparkle:'✨', clock:'🕘',
    chevron:'›', expand:'▾', lock:'🔒', unlock:'🔓', grid:'▦', list:'☰',
    edit:'✎', explorer:'🗂️', tree:'🌳', terminal:'⌨️', save:'💾',
    plus:'➕', newtab:'🗂️', minus:'➖', check:'✅', warn:'⚠️',
    import:'📥', export:'📤', eye:'👁️', health:'💓', undo:'↩️', redo:'↪️',
    text:'📝', globe:'🌐', help:'❓', lock2:'🔐', key:'🔑', freq:'📈',
    recent:'🕘', sets:'🗂️', favset:'🗃️', smarts:'✨', cmd:'💻',
    play:'▶', stop:'⏹️', stats:'📊',
  };
  // 文本类字形继承前景色，在蓝底/选中态上反白可读；
  // 运行按钮、编辑按钮与运行中旋转标志不用彩色 emoji 贴纸，避免方块/斜笔观感
  const TEXT_GLYPHS = new Set(['⋯', '›', '▾', '▦', '☰', '▶', '✎', '⟳']);
  const root = document.documentElement;

  function glyph(ch, cls) {
    const s = document.createElement('span');
    s.className = 'emoji-glyph' + (TEXT_GLYPHS.has(ch) ? ' e-text' : '') + ' ' + (cls || '');
    s.textContent = ch;
    s.setAttribute('aria-hidden', 'true');
    return s;
  }
  function normSvg(s) {
    return String(s || '').toLowerCase().replace(/<\/[^>]+>/g, '')
      .replace(/\s*\/?>/g, '>').replace(/\s+/g, '').trim();
  }
  function nameOfSvg(svg) {
    const paths = (window.FMUI && window.FMUI.SVG_PATHS) || {};
    const h = normSvg(svg.innerHTML);
    for (const k in paths) if (normSvg(paths[k]) === h) return k;
    return 'file';
  }

  function paintHost(el) {
    if (!el || el.nodeType !== 1) return;
    if (!el.classList || !el.classList.contains('ic')) return;
    if (el.classList.contains('e-keep-svg') || el.querySelector('.emoji-glyph')) return;
    const svg = el.querySelector('svg');
    const name = el.getAttribute('data-ico') ||
      (el.parentElement && el.parentElement.getAttribute('data-ico')) ||
      (svg ? nameOfSvg(svg) : 'file');
    el.appendChild(glyph(NAMES[name] || '📄', 'e-ic'));
  }

  function paint(scope) {
    const s = scope && scope.nodeType === 1 ? scope : document.documentElement;
    paintHost(s);
    s.querySelectorAll('.ic').forEach(paintHost);
  }

  // 仅监听 childList，且跳过本层自己追加的 emoji 节点，避免自旋
  const mo = new MutationObserver((muts) => {
    for (const m of muts) {
      if (m.type !== 'childList') continue;
      for (const n of m.addedNodes) {
        if (n.nodeType !== 1 || (n.classList && n.classList.contains('emoji-glyph'))) continue;
        paintHost(n);
        const par = n.parentElement;
        if (par && par.classList && par.classList.contains('ic')) paintHost(par);
        if (n.querySelectorAll) n.querySelectorAll('.ic').forEach(paintHost);
      }
    }
  });
  mo.observe(document.documentElement, { childList: true, subtree: true });

  // 编辑按钮是带文字的按钮，不带 data-ico；Emoji 模式下把裸字符 ✎
  // 换成与线性 SVG 同款的铅笔，关闭时还原，避免出现细黑斜笔的突兀观感。
  function syncEditButton(enabled) {
    const btn = document.getElementById('editBtn');
    if (!btn) return;
    if (enabled) {
      if (btn.querySelector('.e-keep-svg')) return;
      const paths = (window.FMUI && window.FMUI.SVG_PATHS) || {};
      if (!paths.edit) return;
      btn.innerHTML = '<span class="ic svg e-keep-svg" aria-hidden="true">' +
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" ' +
        'stroke-linecap="round" stroke-linejoin="round">' + paths.edit + '</svg></span> 编辑';
    } else if (btn.querySelector('.e-keep-svg')) {
      btn.textContent = '\u270E 编辑';
    }
  }

  function applyEmoji(on) {
    const enabled = !!on;
    root.setAttribute('data-emoji', enabled ? '1' : '0');
    try { localStorage.setItem('desktools-emoji-commandmap', enabled ? '1' : '0'); } catch (e) {}
    syncEditButton(enabled);
    if (enabled) paint(document.documentElement);
    return enabled;
  }
  function toggleEmoji() {
    return applyEmoji(root.getAttribute('data-emoji') !== '1');
  }

  window.CMEmoji = { set: applyEmoji, toggle: toggleEmoji, paint: paint };
  if (root.getAttribute('data-emoji') === '1') {
    syncEditButton(true);
    paint(document.documentElement);
  }
})();
