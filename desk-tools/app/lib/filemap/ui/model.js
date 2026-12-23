/* FileMap 纯数据 / 路径 / 格式化助手
   - 无 DOM 状态、不读写 api，只依赖共享 FMUI 的 ico/esc
   - 从 app.js 拆出，供 app.js 通过 window.FMModel 直接解构使用 */
(function () {
  'use strict';
  const FMUI = window.FMUI;
  const esc = FMUI.esc;
  const ico = FMUI.ico;

  const norm = (p) => String(p || '').replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase();
  function fileName(p) { return p.replace(/\\/g, '/').split('/').filter(Boolean).pop() || p; }
  // 虚拟链接路径 filemap://link/<id> 对应的 link 对象；普通路径返回 null
  function linkFromPath(p, links) {
    const m = /^filemap:\/\/link\/([^/]+)$/i.exec(String(p || ''));
    if (!m) return null;
    const id = m[1].toLowerCase();
    return (links || []).find(l => String(l.id || '').toLowerCase() === id) || null;
  }
  // 收藏/标签/收藏集里展示的名称：虚拟链接用链接名，普通路径用文件名
  function displayName(p, links) {
    const l = linkFromPath(p, links);
    return l ? (l.name || l.url || p) : fileName(p);
  }
  function parentOf(p) {
    const parts = p.replace(/\\/g, '/').split('/');
    parts.pop();
    let out = parts.join('/');
    if (/^[A-Za-z]:\/?$/.test(out) || out === '') {
      out = /^([A-Za-z]:)/.exec(p) ? RegExp.$1 + '\\' : '/';
    }
    return out;
  }
  function pathRoot(p) {
    const s = String(p || '').replace(/\\/g, '/');
    const m = /^([A-Za-z]:)/.exec(s);
    if (m) return m[1] + '\\';
    return '/';
  }
  function pathParts(p) {
    return String(p || '').replace(/\\/g, '/').split('/').filter(Boolean);
  }
  function joinPath(base, name) {
    const s = String(base || '').replace(/\\/g, '/').replace(/\/$/, '');
    if (/^[A-Za-z]:$/.test(s)) return s + '\\' + name;
    if (!s) return '/' + name;
    return s + '/' + name;
  }
  function dirKey(p) { return norm(p); }

  const TYPE_LABEL = {
    py: 'PY', js: 'JS', jsx: 'JS', ts: 'TS', tsx: 'TS', css: 'CSS', scss: 'CSS', less: 'CSS',
    html: 'HTML', htm: 'HTML', xml: 'XML', json: '{}', yaml: 'YML', yml: 'YML', toml: 'TOML',
    md: 'MD', txt: 'TXT', rst: 'TXT', log: 'TXT', csv: 'CSV',
    doc: 'DOC', docx: 'DOC', pdf: 'PDF', xls: 'XLS', xlsx: 'XLS', ppt: 'PPT', pptx: 'PPT',
    png: 'PNG', jpg: 'JPG', jpeg: 'JPG', gif: 'GIF', webp: 'WEBP', svg: 'SVG', bmp: 'BMP', ico: 'ICO',
    mp3: 'MP3', wav: 'WAV', flac: 'FLAC', mp4: 'MP4', mkv: 'MKV', avi: 'AVI', mov: 'MOV',
    zip: 'ZIP', rar: 'RAR', '7z': '7Z', gz: 'GZ', tar: 'TAR',
    pyw: 'PY', bat: 'BAT', sh: 'SH', exe: 'EXE', msi: 'EXE', dll: 'DLL',
  };
  function typeLabel(name) {
    const ext = String(name || '').split('.').pop().toLowerCase();
    const label = TYPE_LABEL[ext] || (ext && /^[a-z0-9]{1,8}$/.test(ext) ? ext.toUpperCase() : 'FILE');
    // 图标砖仅 23×23，最多显示前 4 个字母，避免 4 字母后缀溢出
    return label.slice(0, 4);
  }
  function treeFileIconName(name) {
    const ext = String(name || '').split('.').pop().toLowerCase();
    if (ext === 'lnk' || ext === 'url') return 'link';
    if (['png', 'jpg', 'jpeg', 'gif', 'webp', 'svg', 'bmp', 'ico'].includes(ext)) return 'image';
    if (['mp3', 'wav', 'flac'].includes(ext)) return 'music';
    if (['mp4', 'mkv', 'avi', 'mov'].includes(ext)) return 'video';
    if (['zip', 'rar', '7z', 'gz', 'tar'].includes(ext)) return 'zip';
    if (['py', 'pyw', 'bat', 'sh', 'exe', 'msi', 'js', 'ts', 'ps1'].includes(ext)) return 'terminal';
    if (['doc', 'docx', 'pdf', 'txt', 'md', 'log', 'csv', 'xls', 'xlsx', 'ppt', 'pptx',
         'json', 'yaml', 'yml', 'xml', 'toml', 'rst', 'html', 'htm'].includes(ext)) return 'doc';
    return 'file';
  }
  function humanSize(n) {
    n = Number(n) || 0;
    if (n < 1024) return n + ' B';
    if (n < 1048576) return (n / 1024).toFixed(1) + ' KB';
    if (n < 1073741824) return (n / 1048576).toFixed(1) + ' MB';
    return (n / 1073741824).toFixed(2) + ' GB';
  }

  function hexRgba(hex, alpha) {
    const m = /^#?([0-9a-f]{6})$/i.exec(String(hex || ''));
    if (!m) return '';
    const n = parseInt(m[1], 16);
    return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${alpha})`;
  }
  function placeGlyph(pl) {
    if (pl.kind === 'drive') return { name: 'drive', tone: 'gray' };
    return ({ '桌面': { name: 'desktop', tone: 'gray' },
              '下载': { name: 'download', tone: 'gray' },
              '文档': { name: 'doc', tone: 'orange' },
              '图片': { name: 'image', tone: 'pink' },
              '音乐': { name: 'music', tone: 'red' },
              '视频': { name: 'video', tone: 'purple' },
              '主目录': { name: 'home', tone: 'gray' } })[pl.name] || { name: 'folder', tone: 'gray' };
  }
  function menuLabelHtml(it) {
    const name = it && it.ico;
    return (name ? ico(name, 'mi-ic') : '<span class="mi-ic-space"></span>') + `<span>${esc(it && it.label != null ? it.label : '')}</span>`;
  }
  function emptyHint(text) { return `<div class="tree-empty">${esc(text)}</div>`; }

  function treeMatch(q, ...vals) {
    if (!q) return true;
    return vals.some(v => String(v == null ? '' : v).toLowerCase().indexOf(q) >= 0);
  }
  function parseBoolMap(v) {
    if (typeof v === 'string') { try { v = JSON.parse(v); } catch (_) { return {}; } }
    return v && typeof v === 'object' ? v : {};
  }

  // 历史条目（支持聚合视图快照）
  function entryPath(e) { return e && typeof e === 'object' ? (e.p || '') : (e || ''); }
  function entryVirtual(e) { return e && typeof e === 'object' ? (e.v || null) : null; }
  function snapVirtual(v) {
    if (!v) return null;
    return { kind: v.kind, name: v.name || '', id: v.id || '', color: v.color || '',
             group: v.group || '', parent: v.parent || '', scope: v.scope || '',
             query: v.query || '', _returnPath: v._returnPath || '' };
  }
  function mkEntry(path, virtual) { return { p: path || '', v: snapVirtual(virtual) }; }
  function entryKey(e) {
    const v = entryVirtual(e);
    return v ? 'v:' + (v.kind || '') + ':' + (v.id || v.name || '') : 'p:' + norm(entryPath(e));
  }
  function sameEntry(a, b) { return entryKey(a) === entryKey(b); }
  function pushHistory(t, path, virtual) {
    const target = mkEntry(path, virtual);
    if (t.history.length && sameEntry(t.history[t.hpos], target)) return;
    t.history = t.history.slice(0, t.hpos + 1);
    t.history.push(target);
    t.hpos = t.history.length - 1;
  }
  function pushAggregate(t, path, view) {
    t.history = [mkEntry(path || t.path || view._returnPath || '', view)];
    t.hpos = 0;
  }

  window.FMModel = {
    norm, fileName, linkFromPath, displayName, parentOf, pathRoot, pathParts, joinPath, dirKey,
    TYPE_LABEL, typeLabel, treeFileIconName, humanSize,
    hexRgba, placeGlyph, menuLabelHtml, emptyHint, treeMatch, parseBoolMap,
    entryPath, entryVirtual, snapVirtual, mkEntry, entryKey, sameEntry,
    pushHistory, pushAggregate,
  };
})();
