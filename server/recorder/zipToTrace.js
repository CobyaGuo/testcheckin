// server/recorder/zipToTrace.js — 把 Playwright 原生 trace.zip 转成离线单文件所需的数据模型。
//
// 与 traceConverter.js（CDP 自建数据 → 官方模型）并列，这是另一条数据管线：
//   trace.zip → 解压 → NDJSON 事件聚合 → contextEntries + 每帧规范化 HTML + 内联资源
// 产物结构与 buildOfflineTrace() 一致，可直接交给 offlineViewer.js 组装成单 HTML。
//
// 快照还原复用同目录 snapshotRenderer.js（官方 SnapshotRenderer.render() 的忠实移植），
// 已在 playwright-core 1.64.1 的真实 trace 上逐字对照通过，不依赖浏览器 / Service Worker / Worker。

import { unzipSync } from '../vendor/fflate.mjs'
import { renderSnapshotNodes } from './snapshotRenderer.js'

const dec = new TextDecoder()

function readNdjson(bytes) {
  if (!bytes || !bytes.length) return []
  return dec.decode(bytes).split('\n').map((l) => l.trim()).filter(Boolean).map((l) => {
    try { return JSON.parse(l) } catch { return null }
  }).filter(Boolean)
}

function pickZip(files, name) {
  if (files[name]) return files[name]
  const found = Object.keys(files).find((k) => k.endsWith('/' + name) || k === name)
  return found ? files[found] : null
}

/**
 * 把 trace.zip 解压并转换成离线 viewer 数据模型。
 * @param {Buffer|Uint8Array|ArrayBuffer} input zip 字节
 * @returns {{contextEntries: object[], snapshots: object, files: object, themeDataUri: string, meta: object}}
 */
export function traceZipToTrace(input) {
  const bytes = input instanceof Uint8Array ? input : new Uint8Array(input)
  let files
  try { files = unzipSync(bytes) } catch (e) { throw new Error('无法解压 trace.zip：' + e.message) }

  const traceBytes = pickZip(files, 'trace.trace')
  if (!traceBytes) throw new Error('trace.zip 缺少 trace.trace')
  const events = readNdjson(traceBytes)
  const netEvents = readNdjson(pickZip(files, 'trace.network'))

  // ---- 1. context-options -> context 基础字段 ----
  const opt = events.find((e) => e.type === 'context-options') || {}
  const startTime = Number(opt.monotonicTime) || 0
  const context = {
    origin: opt.origin || 'library',
    startTime,
    wallTime: Number(opt.wallTime) || 0,
    monotonicTime: startTime,
    endTime: startTime,
    browserName: opt.browserName || 'chromium',
    options: opt.options || {},
    pages: [],
    resources: [],
    actions: [],
    screenshots: [],
    ariaSnapshots: [],
    domSnapshots: [],
    videos: [],
    events: [],
    errors: [],
    stdio: [],
    hasSource: false,
    channel: opt.channel || '',
    platform: opt.platform || '',
    playwrightVersion: opt.playwrightVersion || '',
    sdkLanguage: opt.sdkLanguage || 'javascript',
    testIdAttributeName: opt.testIdAttributeName || 'data-testid'
  }

  // 收集页面 id（event/page 事件）与 screencast 帧
  const pageIds = new Set()
  const screencastByPage = new Map()
  for (const e of events) {
    if (e.type === 'event' && e.method === 'page' && e.params && e.params.pageId) pageIds.add(e.params.pageId)
    if (e.type === 'screencast-frame' && e.pageId) {
      if (!screencastByPage.has(e.pageId)) screencastByPage.set(e.pageId, [])
      screencastByPage.get(e.pageId).push(e)
    }
  }
  // 官方 pages[].screencastFrames 必填（viewer 读 .length），即便为空数组
  for (const id of pageIds) {
    context.pages.push({
      pageId: id,
      screencastFrames: (screencastByPage.get(id) || []).map((f) => ({
        type: 'screencast-frame', pageId: f.pageId, file: f.file,
        width: f.width, height: f.height, timestamp: Number(f.timestamp) || 0,
        frameSwapWallTime: Number(f.frameSwapWallTime) || 0
      }))
    })
  }
  // 有些 trace 没有 page 事件，但 screencast 里带 pageId：补建 page 条目
  for (const [id, frames] of screencastByPage) {
    if (!pageIds.has(id)) {
      pageIds.add(id)
      context.pages.push({ pageId: id, screencastFrames: frames.map((f) => ({
        type: 'screencast-frame', pageId: f.pageId, file: f.file,
        width: f.width, height: f.height, timestamp: Number(f.timestamp) || 0,
        frameSwapWallTime: Number(f.frameSwapWallTime) || 0
      })) })
    }
  }

  // ---- 2. before/after/log/input -> actions ----
  const actionByCall = new Map()
  for (const e of events) {
    if (e.type === 'before') {
      const a = {
        type: 'action', callId: e.callId, startTime: Number(e.startTime) || 0,
        class: e.class || '', method: e.method || '', params: e.params || {},
        endTime: 0, log: [], result: {}, stack: []
      }
      actionByCall.set(e.callId, a)
      context.actions.push(a)
    } else if (e.type === 'after') {
      const a = actionByCall.get(e.callId)
      if (a) {
        a.endTime = Number(e.endTime) || a.startTime
        if (e.result != null) a.result = e.result
        if (e.error) a.error = e.error
      }
      context.endTime = Math.max(context.endTime, Number(e.endTime) || 0)
    } else if (e.type === 'log') {
      const a = actionByCall.get(e.callId)
      if (a) a.log.push({ time: Number(e.time) || 0, message: String(e.message || '') })
    } else if (e.type === 'input') {
      const a = actionByCall.get(e.callId)
      if (a) {
        if (e.point) a.point = e.point
        if (e.box) a.box = e.box
      }
    } else if (e.type === 'event') {
      context.events.push({
        type: 'event', time: Number(e.time) || 0, class: e.class || '', method: e.method || '',
        params: e.params || {}, pageId: (e.params && e.params.pageId) || undefined
      })
    }
  }
  // 未闭合的 action 用 startTime 兜底 endTime
  for (const a of context.actions) if (!a.endTime) a.endTime = a.startTime

  // ---- 3. resource-snapshot -> resources（HAR 格式，官方 model 读 n4.request.url）----
  for (const e of netEvents) {
    if (e.type !== 'resource-snapshot' || !e.snapshot) continue
    context.resources.push(e.snapshot)
  }
  for (const e of events) {
    if (e.type === 'resource-snapshot' && e.snapshot) context.resources.push(e.snapshot)
  }

  // ---- 4. frame-snapshot -> domSnapshots 索引 + 每帧规范化 HTML ----
  const framesByPage = new Map()
  for (const e of events) {
    if (e.type !== 'frame-snapshot' || !e.snapshot) continue
    const s = e.snapshot
    if (!framesByPage.has(s.pageId)) framesByPage.set(s.pageId, [])
    framesByPage.get(s.pageId).push(s)
  }

  const snapshots = {}
  for (const frames of framesByPage.values()) {
    frames.forEach((snap, idx) => {
      if (!snap.phase) return // 无 phase 的中间帧不进 domSnapshots
      const key = snap.callId + '|' + snap.phase
      if (snapshots[key]) return // 同 callId+phase 多帧只取首帧（官方也是取第一个匹配）
      const dom = renderSnapshotNodes(snap, frames, idx)
      const doctype = snap.doctype ? '<!DOCTYPE ' + String(snap.doctype).replace(/[^a-zA-Z0-9]/g, '') + '>' : ''
      snapshots[key] = {
        html: doctype + dom,
        info: {
          viewport: snap.viewport || { width: 1280, height: 720 },
          url: snap.frameUrl || '',
          timestamp: Number(snap.timestamp) || 0,
          wallTime: Number(snap.wallTime) || 0
        }
      }
      context.domSnapshots.push({ callId: snap.callId, phase: snap.phase })
    })
  }

  // ---- 5. screencast / 资源文件 -> 内联 files ----
  // shim 的 /file/<key> 用 base64 取字节；key 用 zip 内的相对路径（decodeURIComponent 后匹配）。
  const inlineFiles = {}
  for (const [name, data] of Object.entries(files)) {
    if (!/\.(png|jpe?g|gif|webp|svg|woff2?|ttf|json)$/i.test(name)) continue
    inlineFiles[name] = {
      b64: Buffer.from(data).toString('base64'),
      type: mimeOf(name)
    }
  }
  return {
    contextEntries: [context],
    snapshots,
    files: inlineFiles,
    themeDataUri: '',
    meta: {
      url: (context.pages[0] && context.pages[0].url) || (opt.options && opt.options.baseURL) || '',
      viewport: (opt.options && opt.options.viewport) || { width: 1280, height: 720 },
      wallTime: context.wallTime,
      durationMs: Math.max(0, context.endTime - startTime)
    }
  }
}

function mimeOf(name) {
  const ext = String(name).split('.').pop().toLowerCase()
  return ({ png: 'image/png', jpg: 'image/jpeg', jpeg: 'image/jpeg', gif: 'image/gif',
    webp: 'image/webp', svg: 'image/svg+xml', woff: 'font/woff', woff2: 'font/woff2',
    ttf: 'font/ttf', json: 'application/json' })[ext] || 'application/octet-stream'
}
