// server/recorder/snapshotRenderer.js — 把 Playwright trace 的增量节点数组还原成规范化 HTML。
//
// Playwright 的 frame-snapshot.html 不是完整 HTML，而是「增量节点数组」：
//   [tag, attrs, ...children]              元素节点
//   "text"                                  文本节点
//   [[snapshotBackOffset, nodeIndex]]        跨帧引用：引用前面第 N 帧的节点
// 本文件是 playwright-core sw.bundle.js 里 SnapshotRenderer.render() 的忠实移植，
// 只保留「节点 → HTML 字符串」这部分（不含 gzip 资源解压，那部分只在解析 resource 时需要）。
// 未复用官方代码本身：sw.bundle.js 是浏览器 SW bundle，依赖 Worker，Node 侧无法直接加载。

const ESC = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }
const escapeText = (s) => String(s).replace(/[&<]/g, (c) => ESC[c])
const escapeAttr = (s) => String(s).replace(/[&<>"']/g, (c) => ESC[c])

const VOID_TAGS = new Set(['AREA', 'BASE', 'BR', 'COL', 'COMMAND', 'EMBED', 'HR', 'IMG', 'INPUT',
  'KEYGEN', 'LINK', 'MENUITEM', 'META', 'PARAM', 'SOURCE', 'TRACK', 'WBR'])

const isElement = (n) => Array.isArray(n) && typeof n[0] === 'string'
const isRef = (n) => Array.isArray(n) && Array.isArray(n[0])

// 官方 h()：把一帧的节点数组摊平成「按文档顺序的可引用节点表」。
// 引用 [[offset, index]] 的 index 指向的就是这张表里的位置。
function flattenNodes(snapshot) {
  if (snapshot._nodes) return snapshot._nodes
  const out = []
  const visit = (n) => {
    if (typeof n === 'string') { out.push(n); return }
    if (isElement(n)) {
      const children = n.slice(2)
      for (const child of children) visit(child)
      out.push(n)
    }
  }
  visit(snapshot.html)
  snapshot._nodes = out
  return out
}

// 官方 b()：把资源 URL 改写成 pw- 协议（javascript: 直接丢弃）。
// 回放离线单文件时不需要真实加载资源，这里只需与官方输出保持一致。
function rewriteUrl(url) {
  const s = String(url)
  try {
    const u = new URL(s)
    if (u.protocol === 'javascript:' || u.protocol === 'vbscript:') return 'javascript:void(0)'
    return s
  } catch { return s }
}

/**
 * 还原单帧节点数组为规范化 HTML 片段（对应官方 render() 的输出，不含重建脚本与 visibility style）。
 * @param {object} snapshot frame-snapshot 事件里的 snapshot 对象 {html, doctype?, ...}
 * @param {object[]} frames 同一 pageId 下按时间排序的 frame-snapshot 对象数组
 * @param {number} index 当前 snapshot 在 frames 里的下标（引用偏移基准）
 * @returns {string} 规范化 HTML 片段
 */
export function renderSnapshotNodes(snapshot, frames, index) {
  const parts = []
  const emit = (node, refBase, parentTag, siblings) => {
    if (typeof node === 'string') { parts.push(escapeText(node)); return }
    if (isRef(node)) {
      const backOffset = node[0][0]
      const nodeIndex = node[0][1]
      const targetIdx = refBase - backOffset
      if (targetIdx >= 0 && targetIdx <= refBase) {
        const targetFrame = frames[targetIdx]
        if (!targetFrame) return
        const nodes = flattenNodes(targetFrame)
        if (nodeIndex >= 0 && nodeIndex < nodes.length) {
          emit(nodes[nodeIndex], targetIdx, parentTag, siblings)
        }
      }
      return
    }
    if (isElement(node)) {
      const [tag, attrs = {}, ...children] = node
      const upper = String(tag).toUpperCase()
      // 官方直接跳过 script 标签以及含特殊字符的 tag 名
      if (upper === 'SCRIPT' || /[\s=<>/]/.test(tag)) return
      const tagOut = upper === 'NOSCRIPT' ? 'X-NOSCRIPT' : tag
      const pairs = Object.entries(attrs || {})
      parts.push('<', tagOut)
      for (let [name, value] of pairs) {
        if (name.toLowerCase().startsWith('on')) continue // 剥 inline 事件
        let outName = name
        // iframe/frame 的 src/srcdoc/sandbox 改名，避免加载外部资源
        if ((upper === 'IFRAME' || upper === 'FRAME') && name.toLowerCase() === 'src') outName = '__playwright_src__'
        if ((upper === 'IFRAME' || upper === 'FRAME') && ['srcdoc', 'sandbox'].includes(name.toLowerCase())) {
          outName = '__playwright_' + name.toLowerCase() + '__'
        }
        if (upper === 'OBJECT' && name.toLowerCase() === 'data') outName = '__playwright_data__'
        if (upper === 'EMBED' && name.toLowerCase() === 'src') outName = '__playwright_src__'
        // href/src 做协议重写（a 标签的 href 保留原样，与官方一致）
        if (upper !== 'A' && ['href', 'src'].includes(name.toLowerCase())) value = rewriteUrl(value)
        parts.push(' ', outName, '="', escapeAttr(value), '"')
      }
      if (upper === 'STYLE') {
        const css = typeof children[0] === 'string' ? children[0] : ''
        parts.push(' __playwright_style_content__="', escapeAttr(css), '"></', tagOut, '>')
        return
      }
      parts.push('>')
      for (const child of children) emit(child, refBase, upper, pairs)
      if (!VOID_TAGS.has(upper)) parts.push('</', tagOut, '>')
    }
  }
  emit(snapshot.html, index, undefined, undefined)
  return parts.join('')
}
