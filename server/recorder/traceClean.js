// Playwright trace 回放空白修复：彻底清理快照与资源里的「首屏防闪」隐藏样式。
//
// 根因：tracing 在页面导航完成瞬间就采集快照，而很多页面在 DOMContentLoaded
// 之后才由脚本解除隐藏。人眼看到的是已恢复的页面，trace 里却留着
// HTML visibility:hidden / BODY opacity:0。更麻烦的是隐藏还可能来自：
//   · 非根节点的 inline style（首屏 wrapper / #app 等）；
//   · 快照关联的 CSS 资源规则（html{visibility:hidden} 等）；
// 这些在 Trace Viewer 里都会让中间渲染区整片空白。
//
// 在 tracing.stop() 封口后原地重写 trace.zip：
//   1. 所有快照节点：去掉 visibility:hidden / opacity:0（业务性的 display:none 保留）；
//   2. HTML/BODY：再注入 visibility:visible!important;opacity:1!important 兜底，
//      盖过资源 CSS 里任何后续规则；
//   3. resources/*.css：把 html/body 选择器的隐藏声明改写成可见。
// 异常只告警、不让录制失败；清理幂等。
import fs from 'node:fs'
import { unzipSync, zipSync, strFromU8, strToU8 } from '../vendor/fflate.mjs'

// visibility / opacity 的隐藏声明（display:none 是业务语义，不在这里清）。
const HIDE_DECL = /(?:^|;)\s*(?:visibility\s*:\s*(?:hidden|collapse)|opacity\s*:\s*(?:0(?:\.0*)?))\s*(?:!important)?\s*(?=;|$)/gi
// 根元素隐藏被清掉后注入兜底声明，盖过 CSS 资源里仍存在的隐藏规则。
const FORCE_VISIBLE = 'visibility:visible!important;opacity:1!important'

function stripHidden(style, forceVisible) {
  if (typeof style !== 'string') return { style, changed: false }
  // 同样不能把 opacity:0.5 当成隐藏：0.5 是正常业务值，误清会破坏页面呈现。
  const hadHidden = /(?:visibility\s*:\s*(?:hidden|collapse)|opacity\s*:\s*0(?:\.0+)?(?![\d.]))/i.test(style)
  if (!hadHidden) {
    // 没有隐藏声明就不动，保持干净快照原样（幂等且零扰动）。
    return { style, changed: false }
  }
  let next = style
    .replace(HIDE_DECL, '')
    .replace(/^\s*;+/, '')
    .replace(/;\s*;/g, ';')
    .replace(/;\s*$/, '')
    .trim()
  // 只在原本确实隐藏过的根元素上加兜底，盖过 CSS 资源里的隐藏规则；
  // 已带标记的跳过，保证幂等。
  if (forceVisible && hadHidden && next.indexOf('visibility:visible!important') < 0) {
    next = (next ? next + ';' : '') + FORCE_VISIBLE
  }
  return { style: next, changed: next !== style }
}

function walkSnapshot(node, stats) {
  if (!Array.isArray(node) || !node.length || typeof node[0] !== 'string') return
  const tag = String(node[0]).toUpperCase()
  const attrs = node[1]
  if (attrs && typeof attrs === 'object' && !Array.isArray(attrs)) {
    const isRoot = tag === 'HTML' || tag === 'BODY'
    // 根节点才注入 !important 兜底；其他节点只清隐藏声明，不改业务布局。
    if (typeof attrs.style === 'string') {
      const r = stripHidden(attrs.style, isRoot)
      if (r.changed) {
        attrs.style = r.style
        stats.bodyFixed++
      }
    }
  }
  // 关键：很多页面的「首屏防闪」隐藏写在快照内联的 <STYLE> 文本里（如
  // .shell{visibility:hidden}），业务内容整个装在该 class 下。只清 HTML/BODY
  // 的内联 style 不够——CSS 规则仍会让内容隐藏，Trace Viewer 中间渲染区依旧空白。
  // 这里清 STYLE 文本里的 visibility/opacity 隐藏（不限选择器），display:none 保留。
  if (tag === 'STYLE') {
    for (let i = 2; i < node.length; i++) {
      if (typeof node[i] === 'string') {
        const next = cleanAnyVisibility(node[i])
        if (next !== node[i]) {
          node[i] = next
          stats.inlineStyleFixed = (stats.inlineStyleFixed || 0) + 1
        }
      }
    }
  }
  for (let i = 2; i < node.length; i++) walkSnapshot(node[i], stats)
}

/**
 * 清理任意 CSS 文本里的 visibility / opacity 隐藏声明（不限选择器）。
 * 用于快照内联 <STYLE>：首屏防闪常写成 .shell{visibility:hidden} 之类，
 * 内容全装在该 class 下，不清就整片空白。display:none 属业务语义，保留。
 * opacity 只匹配纯 0（0 / 0.000），绝不动 0.5 等半透明业务值。
 */
function cleanAnyVisibility(text) {
  if (typeof text !== 'string' || !/(?:visibility|opacity)/i.test(text)) return text
  return text
    .replace(/\bvisibility\s*:\s*(?:hidden|collapse)\b(?:\s*!important)?/gi, 'visibility:visible!important')
    .replace(/\bopacity\s*:\s*0(?:\.0+)?(?=\s*(?:!important)?\s*(?:;|$}))/gi, 'opacity:1!important')
}

/**
 * 改写 CSS 资源里 html/body 的隐藏规则；只动明确的 visibility/opacity 隐藏。
 * 关键：opacity 只匹配「0 或 0.000…」这种纯零值，绝不能命中 0.5 / 0.8 等正常业务值。
 * 旧写法 `0(?:\.0*)?\b` 会把 `opacity:0.5` 改成 `opacity:1!important5`（语法损坏），
 * 这也是「DOM 里内容都没了」的元凶之一——业务元素的半透明样式被破坏。
 */
function cleanCssResource(text) {
  if (typeof text !== 'string' || !/(?:visibility|opacity)/i.test(text)) return { text, changed: false }
  const next = text.replace(/([^{}]*\b(?:html|body)\b[^{}]*\{)([^}]*)(\})/gi, (all, head, body, tail) => {
    const fixed = body
      .replace(/\bvisibility\s*:\s*(?:hidden|collapse)\b(?:\s*!important)?/gi, 'visibility:visible!important')
      // (?:\.0+)? 要求小数点后至少有一个 0；lookahead 确保后面是值结尾。
      .replace(/\bopacity\s*:\s*0(?:\.0+)?(?=\s*(?:!important)?\s*(?:;|$))/gi, 'opacity:1!important')
    return head + fixed + tail
  })
  return { text: next, changed: next !== text }
}

/**
 * 清理 trace.zip 中所有 frame-snapshot 的隐藏样式与 CSS 资源隐藏规则。
 * @returns {{changed:boolean, bodyFixed:number, frames:number, cssFixed:number, error?:string}}
 */
/** 找 BODY 节点（含引用帧则跳过——引用节点第 0 项是数字，不是字符串标签）。 */
function findBody(node) {
  if (!Array.isArray(node) || typeof node[0] !== 'string') return null
  if (String(node[0]).toUpperCase() === 'BODY') return node
  for (let i = 2; i < node.length; i++) {
    const r = findBody(node[i])
    if (r) return r
  }
  return null
}

/** 是否完整树（所有节点第 0 项都是字符串标签；差分帧含 [1,6] 这类数字引用）。 */
function isCompleteTree(node) {
  if (!Array.isArray(node)) return false
  if (typeof node[0] !== 'string') return false
  for (let i = 2; i < node.length; i++) {
    const child = node[i]
    if (child == null || typeof child === 'string') continue // 纯文本子节点合法
    if (!isCompleteTree(child)) return false
  }
  return true
}

/** BODY 是否有实质内容：任一子节点（文本或元素），排除纯空白文本。 */
function bodyHasContent(html) {
  const body = findBody(html)
  if (!Array.isArray(body)) return false
  for (let i = 2; i < body.length; i++) {
    const c = body[i]
    if (typeof c === 'string') { if (c.trim()) return true }
    else if (Array.isArray(c)) return true
  }
  return false
}

export function cleanTraceVisibility(tracePath) {
  const stats = { changed: false, bodyFixed: 0, frames: 0, cssFixed: 0, firstFrameFilled: 0 }
  try {
    const entries = unzipSync(new Uint8Array(fs.readFileSync(tracePath)))
    const raw = entries['trace.trace']
    if (!raw) return stats
    const lines = strFromU8(raw).split('\n')

    // 先收集所有 frame-snapshot 并逐个清理隐藏；再回填首帧（需要全局视角）。
    const snaps = []
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i]
      if (!line || line.indexOf('frame-snapshot') < 0) continue
      let evt
      try { evt = JSON.parse(line) } catch (e) { continue }
      if (!evt || evt.type !== 'frame-snapshot' || !evt.snapshot || !evt.snapshot.html) continue
      stats.frames++
      walkSnapshot(evt.snapshot.html, stats)
      snaps.push({ line: i, evt })
    }

    // 首帧空白修复：Trace Viewer 默认选中第一个 action（Create page），对应首个
    // frame-snapshot。若它是 about:blank 空 BODY，中间渲染区整片空白，用户就会
    // 觉得「trace 看不到网页渲染」。用第一个「完整且有内容」的快照副本填充它。
    // 只填充完整树（无 [n,m] 差分引用），避免破坏后续快照的引用链。
    if (snaps.length > 1) {
      const first = snaps[0]
      const firstBody = findBody(first.evt.snapshot.html)
      const firstEmpty = !bodyHasContent(first.evt.snapshot.html)
      const template = snaps.find((s) => s !== first && isCompleteTree(s.evt.snapshot.html) &&
        bodyHasContent(s.evt.snapshot.html))
      if (firstEmpty && Array.isArray(firstBody) && template) {
        try {
          first.evt.snapshot.html = JSON.parse(JSON.stringify(template.evt.snapshot.html))
          stats.firstFrameFilled = 1
        } catch (e) { /* 填充失败保留原样 */ }
      }
    }
    for (const s of snaps) lines[s.line] = JSON.stringify(s.evt)
    const dirty = snaps.length > 0
    if (dirty) entries['trace.trace'] = strToU8(lines.join('\n'))
    // CSS 资源改写（多个快照共用同一份，按条目去重处理一次）。
    for (const name of Object.keys(entries)) {
      if (!/^resources\/.*\.css$/i.test(name)) continue
      const r = cleanCssResource(strFromU8(entries[name]))
      if (r.changed) {
        entries[name] = strToU8(r.text)
        stats.cssFixed++
      }
    }
    const meaningful = stats.bodyFixed > 0 || stats.cssFixed > 0 ||
      stats.firstFrameFilled > 0 || (stats.inlineStyleFixed || 0) > 0
    if (!dirty || !meaningful) return stats
    fs.writeFileSync(tracePath, Buffer.from(zipSync(entries, { level: 4 })))
    stats.changed = true
    return stats
  } catch (e) {
    stats.error = String(e && e.message || e)
    return stats
  }
}
