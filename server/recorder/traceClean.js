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
  const hadHidden = /(?:visibility\s*:\s*(?:hidden|collapse)|opacity\s*:\s*0(?:\.0*)?(?!\d))/i.test(style)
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
  for (let i = 2; i < node.length; i++) walkSnapshot(node[i], stats)
}

/** 改写 CSS 资源里 html/body 的隐藏规则；只动明确的 visibility/opacity 隐藏。 */
function cleanCssResource(text) {
  if (typeof text !== 'string' || !/(?:visibility|opacity)/i.test(text)) return { text, changed: false }
  const next = text.replace(/([^{}]*\b(?:html|body)\b[^{}]*\{)([^}]*)(\})/gi, (all, head, body, tail) => {
    const fixed = body
      .replace(/\bvisibility\s*:\s*(?:hidden|collapse)\b(?:\s*!important)?/gi, 'visibility:visible!important')
      .replace(/\bopacity\s*:\s*0(?:\.0*)?\b(?:\s*!important)?/gi, 'opacity:1!important')
    return head + fixed + tail
  })
  return { text: next, changed: next !== text }
}

/**
 * 清理 trace.zip 中所有 frame-snapshot 的隐藏样式与 CSS 资源隐藏规则。
 * @returns {{changed:boolean, bodyFixed:number, frames:number, cssFixed:number, error?:string}}
 */
export function cleanTraceVisibility(tracePath) {
  const stats = { changed: false, bodyFixed: 0, frames: 0, cssFixed: 0 }
  try {
    const entries = unzipSync(new Uint8Array(fs.readFileSync(tracePath)))
    const raw = entries['trace.trace']
    if (!raw) return stats
    const text = strFromU8(raw)
    const lines = text.split('\n')
    let dirty = false
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i]
      if (!line || line.indexOf('frame-snapshot') < 0) continue
      let evt
      try { evt = JSON.parse(line) } catch (e) { continue }
      if (!evt || evt.type !== 'frame-snapshot' || !evt.snapshot || !evt.snapshot.html) continue
      stats.frames++
      walkSnapshot(evt.snapshot.html, stats)
      lines[i] = JSON.stringify(evt)
      dirty = true
    }
    if (dirty) entries['trace.trace'] = strToU8(lines.join('\n'))
    // CSS 资源改写（多个快照共用同一份，按条目去重处理一次）。
    for (const name of Object.keys(entries)) {
      if (!/^resources\/.*\.css$/i.test(name)) continue
      const r = cleanCssResource(strFromU8(entries[name]))
      if (r.changed) {
        entries[name] = strToU8(r.text)
        stats.cssFixed++
        dirty = true
      }
    }
    if (!dirty || (stats.bodyFixed === 0 && stats.cssFixed === 0)) return stats
    fs.writeFileSync(tracePath, Buffer.from(zipSync(entries, { level: 4 })))
    stats.changed = true
    return stats
  } catch (e) {
    stats.error = String(e && e.message || e)
    return stats
  }
}
