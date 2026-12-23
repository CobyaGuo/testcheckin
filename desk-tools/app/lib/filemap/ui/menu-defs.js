/* FileMap 顶栏菜单定义（纯数据）
   - 重组原则：每个功能只在一个菜单出现；文件=新建/导入导出，编辑=选中项操作，
     视图=浏览与外观，收藏=标签/智能/收藏，工具=跨栏实用工具，帮助=文档。
   - 从 app.js 拆出，动作 act 仍由 app.js 的 runAction 分发。 */
(function () {
  'use strict';
  window.FMMenuDefs = {
    file: [
      { ico: 'folder', label: '新建文件夹', key: 'F7', act: 'newfolder' },
      { ico: 'doc', label: '新建文件…', act: 'newfile' },
      { sep: true },
      { ico: 'import', label: '导入快照 JSON…', act: 'import' },
      { ico: 'export', label: '导出快照 JSON…', act: 'export' },
      { sep: true },
      { ico: 'file', label: '导出目录手册 (MD)…', act: 'handbook_md' },
      { ico: 'globe', label: '导出目录手册 (HTML)…', act: 'handbook_html' },
    ],
    edit: [
      { ico: 'copy', label: '复制', key: 'Ctrl+C', act: 'copy' },
      { ico: 'cut', label: '移动', key: 'Ctrl+X', act: 'cut' },
      { ico: 'file', label: '粘贴', key: 'Ctrl+V', act: 'paste' },
      { ico: 'check', label: '全选', key: 'Ctrl+A', act: 'selectall' },
      { sep: true },
      { ico: 'edit', label: '重命名', key: 'F2', act: 'rename' },
      { ico: 'trash', label: '删除到回收站', key: 'Delete', act: 'trash' },
      { sep: true },
      { ico: 'undo', label: '撤销', key: 'Ctrl+Z', act: 'undo' },
      { ico: 'redo', label: '重做', key: 'Ctrl+Y', act: 'redo' },
    ],
    view: [
      { ico: 'refresh', label: '刷新', key: 'F5', act: 'refresh' },
      { ico: 'search', label: '搜索…', key: 'F9', act: 'search' },
      { ico: 'eye', label: '快速查看', key: '空格', act: 'preview' },
      { sep: true },
      { ico: 'list', label: '详细列表', key: 'Alt+1', act: 'view-list', check: 'viewList' },
      { ico: 'grid', label: '大图标', key: 'Alt+2', act: 'view-grid', check: 'viewGrid' },
      { ico: 'grid', label: '画廊（Cover Flow）', key: 'Alt+3', act: 'view-gallery', check: 'viewGallery' },
      { sep: true },
      { ico: 'eye', label: '显示隐藏文件', key: 'Ctrl+.', act: 'hidden', check: 'showHidden' },
      { sep: true },
      { ico: 'sparkle', label: '苹果风格', act: 'appleskin', check: 'appleSkin' },
      { ico: 'smarts', label: 'Emoji 图标风格', act: 'emoji', check: 'emojiIcons' },
      { ico: 'theme', label: '深色', act: 'theme-dark', check: 'themeDark' },
      { ico: 'theme', label: '浅色（米灰）', act: 'theme-light', check: 'themeLight' },
      { sep: true },
      { ico: 'plus', label: '字号 ＋', act: 'fontplus' },
      { ico: 'minus', label: '字号 −', act: 'fontminus' },
      { ico: 'refresh', label: '字号复位', act: 'fontreset' },
    ],
    fav: [
      { ico: 'tag', label: '打标签…', key: 'Ctrl+T', act: 'tagmenu' },
      { ico: 'explorer', label: '标签管理…', act: 'tagmgr' },
      { sep: true },
      { ico: 'sparkle', label: '保存为智能文件夹…', act: 'savesmart' },
      { ico: 'star', label: '添加当前位置到收藏', act: 'addfav' },
    ],
    tools: [
      { ico: 'terminal', label: '在此处打开终端', act: 'terminal' },
      { ico: 'text', label: '批量重命名…', act: 'batchrename' },
      { sep: true },
      { ico: 'health', label: '体检（失效记录）…', act: 'health' },
    ],
    help: [
      { ico: 'help', label: '帮助与快捷键', act: 'help' },
    ],
  };
})();
