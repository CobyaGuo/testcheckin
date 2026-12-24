/* FileMap Emoji 图标覆盖层（纯图标层，零业务/功能逻辑）
   原理：不改动任何现有 DOM 结构、事件与渲染函数，仅在 .ic / .fico / .ql-ico /
   .nb-ic 等图标宿主内追加一枚 .emoji-glyph；由 html[data-emoji="1"] 统一切换。
   右侧信息栏 #infoPane 内的图标保持原样，不参与 emoji 替换。 */
(function () {
  'use strict';

  const NAMES = {
    copy:'📋', cut:'✂️', paste:'📌', new:'📂', rename:'✏️', trash:'🗑️',
    zip:'🗜️', unzip:'📤', tag:'🏷️', search:'🔍', more:'⋯', theme:'🌙',
    back:'⬅️', forward:'➡️', up:'⬆️', refresh:'🔄', swap:'🔁', close:'✖️',
    clear:'🚫', folder:'📁', folderSolid:'📁', file:'📄', link:'🔗',
    desktop:'🖥️', download:'⬇️', doc:'📝', image:'🖼️', music:'🎵',
    video:'🎬', drive:'💽', home:'🏠', star:'⭐', sparkle:'✨', clock:'🕘',
    chevron:'›', expand:'▾', lock:'🔒', unlock:'🔓', grid:'▦', list:'☰',
    edit:'✏️', explorer:'🗂️', tree:'🌳', terminal:'⌨️', panelBottom:'🗄️', save:'💾',
    plus:'➕', newtab:'🗂️', minus:'➖', check:'✅', warn:'⚠️',
    import:'📥', export:'📤', eye:'👁️', eyeOff:'🙈', health:'💓', undo:'↩️', redo:'↪️',
    text:'📝', globe:'🌐', help:'❓', lock2:'🔐', key:'🔑', freq:'📈',
    recent:'🕘', sets:'🗂️', favset:'🗃️', smarts:'✨', cmd:'💻',
    play:'▶️', stop:'⏹️', stats:'📊',
  };
  const EXT = {
    py:'🐍', pyw:'🐍', js:'🟨', jsx:'🟨', ts:'🟦', tsx:'🟦', css:'🎨', scss:'🎨',
    html:'🌐', htm:'🌐', xml:'🧩', json:'🧩', yaml:'🧩', yml:'🧩', toml:'🧩',
    md:'📝', txt:'📃', rst:'📃', log:'📃', csv:'📊',
    doc:'📘', docx:'📘', pdf:'📕', xls:'📗', xlsx:'📗', ppt:'📙', pptx:'📙',
    png:'🖼️', jpg:'🖼️', jpeg:'🖼️', gif:'🖼️', webp:'🖼️', svg:'🖼️', bmp:'🖼️', ico:'🖼️',
    mp3:'🎵', wav:'🎵', flac:'🎵', mp4:'🎬', mkv:'🎬', avi:'🎬', mov:'🎬',
    zip:'📦', rar:'📦', '7z':'📦', gz:'📦', tar:'📦',
    pyc:'🐍', sh:'⌨️', bat:'⌨️', ps1:'⌨️', exe:'⚙️', msi:'⚙️', dll:'⚙️',
    url:'🔗', lnk:'🔗',
  };
  // 文本类字形继承前景色，蓝底反白
  const TEXT_GLYPHS = new Set(['⋯', '›', '▾', '▦', '☰', '↕️']);
  const EMOJI_FONT = '"Segoe UI Emoji", "Apple Color Emoji", "Noto Color Emoji", sans-serif';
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
    const p = svg.parentElement;
    if (p && p.classList.contains('filter-adv')) return 'search';
    if (p && p.classList.contains('sb-sort-ic')) return 'list';
    if (p && (p.classList.contains('nb-ic') || p.matches('[data-nav="tree"]'))) return 'tree';
    return 'file';
  }
  function extGlyph(name) {
    const ext = String(name || '').split('.').pop().toLowerCase();
    return EXT[ext] || '📄';
  }

  function paintHost(el) {
    if (!el || el.nodeType !== 1) return;
    // 右侧信息栏图标保持原样（含 .ip-hero 折角文档与栏内小图标）
    if (el.closest && el.closest('#infoPane')) return;
    // 1) 所有线性 SVG 图标宿主
    if (el.classList.contains('ic') && !el.querySelector('.emoji-glyph')) {
      const svg = el.querySelector('svg');
      const name = el.getAttribute('data-ico') ||
        (el.parentElement && el.parentElement.getAttribute('data-ico')) ||
        (svg ? nameOfSvg(svg) : 'file');
      el.appendChild(glyph(NAMES[name] || '📄', 'e-ic'));
    }
    // 2) 文件行图标（文件夹 / 链接 / 后缀）
    if (el.classList.contains('fico') && !el.querySelector('.emoji-file')) {
      let ch = '📄';
      if (el.classList.contains('dir')) ch = '📁';
      else if (el.classList.contains('link')) ch = '🔗';
      else {
        const badge = el.querySelector('.type-badge');
        const label = badge ? String(badge.textContent || '').trim().toLowerCase() : '';
        ch = EXT[label] || '📄';
      }
      el.appendChild(glyph(ch, 'emoji-file'));
    }
    // 3) 工具栏少数裸 <svg>（无 .ic 包裹）
    if ((el.classList.contains('nb-ic') || el.classList.contains('filter-adv') ||
         el.classList.contains('sb-sort-ic')) && !el.querySelector('.emoji-glyph')) {
      const ch = el.classList.contains('filter-adv') ? '🔽'
        : (el.parentElement && el.parentElement.getAttribute('data-nav') === 'tree') ? '📑' : '↕️';
      el.appendChild(glyph(ch, 'e-ic'));
    }
    // 4) Quick Look 图标
    if (el.classList.contains('ql-ico') && !el.querySelector('.emoji-glyph')) {
      el.appendChild(glyph('📄', 'e-ic'));
    }
  }

  function paint(scope) {
    const s = scope && scope.nodeType === 1 ? scope : document.documentElement;
    if (s.closest && s.closest('#infoPane')) return;
    paintHost(s);
    s.querySelectorAll('.ic, .fico, .nb-ic, .filter-adv, .sb-sort-ic, .ql-ico')
      .forEach(paintHost);
  }

  // 仅监听 childList，且跳过本层自己追加的 emoji 节点，避免自旋
  const mo = new MutationObserver((muts) => {
    for (const m of muts) {
      if (m.type !== 'childList') continue;
      for (const n of m.addedNodes) {
        if (n.nodeType !== 1 || (n.classList && n.classList.contains('emoji-glyph'))) continue;
        paintHost(n);
        const par = n.parentElement;
        if (par && par.closest && par.closest('.ic, .fico, .nb-ic, .filter-adv, .sb-sort-ic, .ql-ico')) {
          paintHost(par);
        }
        if (n.querySelectorAll) {
          n.querySelectorAll('.ic, .fico, .nb-ic, .filter-adv, .sb-sort-ic, .ql-ico')
            .forEach(paintHost);
        }
      }
    }
  });
  mo.observe(document.documentElement, { childList: true, subtree: true });

  function applyEmoji(on) {
    const enabled = !!on;
    root.setAttribute('data-emoji', enabled ? '1' : '0');
    try { localStorage.setItem('desktools-emoji-filemap', enabled ? '1' : '0'); } catch (e) {}
    if (enabled) paint(document.documentElement);
    return enabled;
  }
  function toggleEmoji() {
    return applyEmoji(root.getAttribute('data-emoji') !== '1');
  }

  window.FMEmoji = { set: applyEmoji, toggle: toggleEmoji, paint: paint };
  if (root.getAttribute('data-emoji') === '1') paint(document.documentElement);
})();
