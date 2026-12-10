// Playwright trace 回放空白修复：清理快照里 body 的 visibility:hidden。
//
// 根因：tracing 在页面导航完成瞬间就采集 after 快照，而不少页面在
// DOMContentLoaded 之后才由脚本解除 body 的隐藏（首屏防闪）。录制窗口里
// 人眼看到的是已恢复的页面，但 trace 的第一个快照仍带着 visibility:hidden，
// Trace Viewer 默认选中第一个 action，中间渲染区因此整片空白。
//
// 这里在 tracing.stop() 封口后重写 trace.zip：只改 frame-snapshot 的 body
// 内联 style，其余条目（screencast / resources / network / stacks）原样保留。
import fs from 'node:fs'
import { unzipSync, zipSync, strFromU8, strToU8 } from '../vendor/fflate.mjs'

const VIS_HIDDEN = /(?:^|;)\s*visibility\s*:\s*(?:hidden|collapse)\s*(?:!important)?\s*(?=;|$)/gi

function stripHidden(style) {
  if (typeof style !== 'string' || !/visibility/i.test(style)) return { style, changed: false }
  const next = style
    .replace(VIS_HIDDEN, '')
    .replace(/^\s*;+/, '')
    .replace(/;\s*;/g, ';')
    .replace(/;\s*$/, '')
    .trim()
  return { style: next, changed: next !== style }
}

function walkSnapshot(node, stats) {
  if (!Array.isArray(node) || !node.length || typeof node[0] !== 'string') return
  if (node[0] === 'BODY') {
    const attrs = node[1]
    if (attrs && typeof attrs === 'object' && !Array.isArray(attrs) && typeof attrs.style === 'string') {
      const r = stripHidden(attrs.style)
      if (r.changed) {
        attrs.style = r.style
        stats.bodyFixed++
      }
    }
  }
  for (let i = 2; i < node.length; i++) walkSnapshot(node[i], stats)
}

/**
 * 清理 trace.zip 中所有 frame-snapshot 的 body visibility:hidden。
 * 任何异常都只告警、不让录制失败——这只是回放可读性增强。
 * @returns {{changed:boolean, bodyFixed:number, frames:number, error?:string}}
 */
export function cleanTraceVisibility(tracePath) {
  const stats = { changed: false, bodyFixed: 0, frames: 0 }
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
    if (!dirty || stats.bodyFixed === 0) return stats
    entries['trace.trace'] = strToU8(lines.join('\n'))
    fs.writeFileSync(tracePath, Buffer.from(zipSync(entries, { level: 4 })))
    stats.changed = true
    return stats
  } catch (e) {
    stats.error = String(e && e.message || e)
    return stats
  }
}
