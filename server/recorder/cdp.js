// server/recorder/cdp.js — 原生 CDP 客户端（不使用 Playwright）
//
// Node 22 内置 WebSocket + fetch 即可完成：浏览器探测、启动、WS 连接、
// 域事件订阅、requestId 状态机。所有无法捕获的项都生成 unreachable 记录。

import { spawn } from 'node:child_process'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { unreachableRecord } from './transform.js'

// Node 22 全局 fetch / WebSocket 可用；此处不引入任何 npm 依赖。
const httpFetch = globalThis.fetch
const WS = globalThis.WebSocket

/** 默认探测路径（Windows）；macOS / Linux 作为补充。 */
export const DEFAULT_BROWSER_PATHS = Object.freeze([
  'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe',
  'C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe',
  'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
  'C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe',
  '/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge',
  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  '/usr/bin/google-chrome', '/usr/bin/microsoft-edge', '/usr/bin/chromium'
])

/**
 * 跨标签页唯一 key：CDP 的 requestId 只在单个 target 内保证唯一，
 * 多个标签页同时录制时必须带 targetId 才能对账与取 body。
 */
export function requestKey(targetId, requestId) {
  return String(targetId || 'main') + '|' + String(requestId || '')
}

/** 探测第一个存在的浏览器可执行文件；configured 优先。 */
export function detectBrowser(configured) {
  const candidates = [configured, ...DEFAULT_BROWSER_PATHS].filter(Boolean)
  for (const p of candidates) {
    try {
      if (fs.existsSync(String(p)) && fs.statSync(String(p)).isFile()) return String(p)
    } catch (e) { /* 忽略不可读路径 */ }
  }
  return null
}

/** 查找可用端口：从 start 起找 20 个，返回第一个能 bind 的。 */
export function findFreePort(start) {
  return new Promise((resolve, reject) => {
    // 延迟 import 保持纯 ESM：用动态 import
    import('node:net').then(({ createServer }) => {
      let candidate = Number(start) > 0 ? Number(start) : 9222
      let tried = 0
      const tryBind = () => {
        const srv = createServer()
        srv.once('error', () => {
          srv.close()
          candidate++
          if (++tried >= 20) return reject(new Error('未找到可用调试端口'))
          tryBind()
        })
        srv.listen(candidate, '127.0.0.1', () => srv.close(() => resolve(candidate)))
      }
      tryBind()
    }).catch(reject)
  })
}

/**
 * 启动浏览器：--remote-debugging-port + user-data-dir。
 * 默认用临时隔离目录（结束即删）；opts.userDataDir 指定时用该目录并【绝不删除】
 * ——用于复用登录态 / Cookie 的持久化录制。
 * 返回 { child, port, wsUrl, userDataDir, ownsUserDataDir, close() }。
 */
export async function launchBrowser(options) {
  const opts = options || {}
  const executablePath = detectBrowser(opts.executablePath)
  if (!executablePath) throw new Error('未找到 Edge/Chrome，请在录制器界面手动指定路径')
  const port = await findFreePort(opts.debugPort || 9222)
  // own=true 仅当目录由本程序创建——只有此时 close()/失败分支才允许删除。
  // 用户指定的持久化目录 own=false，任何路径都不走进 fs.rmSync。
  const ownUserDataDir = !opts.userDataDir
  const userDataDir = ownUserDataDir
    ? fs.mkdtempSync(path.join(os.tmpdir(), 'ck-recorder-'))
    : String(opts.userDataDir)
  const args = [
    // 无头模式此前只影响「是否加 --new-window」，实际总会弹窗；显式传 headless 时补上。
    ...(opts.headless === true ? ['--headless=new'] : []),
    '--remote-debugging-port=' + port,
    '--user-data-dir=' + userDataDir,
    '--no-first-run', '--no-default-browser-check',
    '--disable-background-networking',
    '--remote-allow-origins=*'
  ]
  if (opts.headless === false) args.push('--new-window')
  // 与 Playwright 方案一致：录制窗口默认最大化（无头模式下该参数无实际效果）。
  args.push('--start-maximized')
  // 以空白页启动，避免 Edge/Chrome 自动加载新标签页内容（MSN 等）污染录制。
  // 免网址录制时尤其重要：否则还没开始操作就录进几百条无关请求。
  args.push('about:blank')
  const child = spawn(executablePath, args, { stdio: 'ignore', windowsHide: false })
  child.on('error', () => {})

  // 轮询 /json/version 确认端口就绪，再取「页面 target」的 WS。
  // 注意：浏览器级 WS 不支持 Page/Runtime 域，必须连具体页面 target。
  let pageWs = null
  let browserWs = null
  for (let i = 0; i < 50; i++) {
    try {
      const ver = await httpFetch('http://127.0.0.1:' + port + '/json/version')
      if (ver.ok) {
        try { browserWs = (await ver.json()).webSocketDebuggerUrl || null } catch (e) { /* 主流程不依赖它 */ }
        // 关闭浏览器启动时自动打开的其它页面（如 Chrome 的 about:blank 兜底页），
        // 只保留一个目标页，避免录制期间混入无关标签的导航与请求。
        try {
          const all = await httpFetch('http://127.0.0.1:' + port + '/json/list')
          if (all.ok) {
            const pages = (await all.json()).filter((t) => t.type === 'page' && t.webSocketDebuggerUrl)
            for (const extra of pages.slice(1)) {
              await httpFetch('http://127.0.0.1:' + port + '/json/close/' + encodeURIComponent(extra.id))
            }
          }
        } catch (e) { /* 关闭失败不影响主流程 */ }
        const list = await httpFetch('http://127.0.0.1:' + port + '/json/list')
        const targets = list.ok ? await list.json() : []
        const page = targets.find((t) => t.type === 'page' && t.webSocketDebuggerUrl)
        if (page) { pageWs = page.webSocketDebuggerUrl; break }
        // 没有页面时创建一个（新版 Chrome 要求 PUT）
        const created = await httpFetch('http://127.0.0.1:' + port + '/json/new?about:blank', { method: 'PUT' })
        if (created.ok) {
          const t = await created.json()
          if (t.webSocketDebuggerUrl) { pageWs = t.webSocketDebuggerUrl; break }
        }
      }
    } catch (e) { /* 启动中 */ }
    await new Promise((r) => setTimeout(r, 200))
  }
  if (!pageWs) {
    try { child.kill() } catch (e) {}
    if (ownUserDataDir) { try { fs.rmSync(userDataDir, { recursive: true, force: true }) } catch (e) {} }
    throw new Error('浏览器已启动但无法获取页面调试端点')
  }
  const wsUrl = pageWs

  return {
    child, port, wsUrl, browserWsUrl: browserWs, userDataDir, ownsUserDataDir: ownUserDataDir,
    close() {
      try { child.kill() } catch (e) {}
      // 持久化目录（用户自己的 profile）绝不删除；只清理本程序自建的临时目录。
      if (ownUserDataDir) { try { fs.rmSync(userDataDir, { recursive: true, force: true }) } catch (e) {} }
    }
  }
}

/** 极简 CDP 连接：id 递增、请求/响应匹配、事件订阅。 */
export class CdpClient {
  constructor(wsUrl) {
    this.wsUrl = wsUrl
    this.ws = null
    this.seq = 0
    this.pending = new Map()
    this.handlers = new Map()
    this.closed = false
  }

  connect() {
    return new Promise((resolve, reject) => {
      const ws = new WS(this.wsUrl)
      this.ws = ws
      ws.onopen = () => resolve()
      ws.onerror = (e) => { if (!this.closed) reject(new Error('CDP WebSocket 错误')) }
      ws.onmessage = (ev) => {
        let msg
        try { msg = JSON.parse(ev.data) } catch (e) { return }
        if (msg.id && this.pending.has(msg.id)) {
          const { resolve: res, reject: rej } = this.pending.get(msg.id)
          this.pending.delete(msg.id)
          if (msg.error) rej(new Error(msg.error.message || 'CDP error'))
          else res(msg.result)
          return
        }
        if (msg.method) {
          const list = this.handlers.get(msg.method) || []
          for (const fn of list) {
            try { fn(msg.params) } catch (e) { /* 单个订阅者异常不影响其他 */ }
          }
        }
      }
    })
  }

  send(method, params) {
    if (!this.ws || this.closed) return Promise.reject(new Error('CDP 未连接'))
    const id = ++this.seq
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject })
      try { this.ws.send(JSON.stringify({ id, method, params: params || {} })) }
      catch (e) { this.pending.delete(id); reject(e) }
    })
  }

  on(method, fn) {
    if (!this.handlers.has(method)) this.handlers.set(method, [])
    this.handlers.get(method).push(fn)
    return () => {
      const list = this.handlers.get(method) || []
      const i = list.indexOf(fn)
      if (i >= 0) list.splice(i, 1)
    }
  }

  close() {
    this.closed = true
    try { this.ws && this.ws.close() } catch (e) {}
  }
}

/**
 * requestId 状态机：处理 ExtraInfo 时序、重定向、body 捕获时机。
 * 关键：ExtraInfo 可能先于 requestWillBeSent；重定向会复用 requestId。
 */
export class NetworkTracker {
  constructor() {
    this.records = new Map()
    this.extra = new Map()
  }

  onRequestWillBeSent(p, meta) {
    if (!p || !p.requestId) return
    const key = requestKey(meta && meta.targetId, p.requestId)
    const rec = this.records.get(key) || {
      requestId: key, rawRequestId: p.requestId,
      targetId: (meta && meta.targetId) || 'main', client: (meta && meta.client) || null,
      url: p.request && p.request.url || '',
      method: p.request && p.request.method || '',
      redirects: [], headers: {}, status: 0, timing: null,
      postData: (p.request && p.request.postData) || '',
      type: p.type || '',
      initiator: p.initiator || null,
      documentURL: p.documentURL || '',
      t: p.wallTime ? Math.round(p.wallTime * 1000) : Date.now()
    }
    // 重定向链：同一 id 再次 requestWillBeSent 且带 redirectResponse
    if (rec.url && p.redirectResponse) {
      rec.redirects.push({ url: rec.url, status: p.redirectResponse.status || 0 })
      rec.url = p.request && p.request.url || rec.url
      rec.method = p.request && p.request.method || rec.method
    }
    rec.headers = (p.request && p.request.headers) || rec.headers
    if (p.request && p.request.postData != null) rec.postData = p.request.postData
    if (p.type) rec.type = p.type
    if (p.initiator) rec.initiator = p.initiator
    if (p.documentURL) rec.documentURL = p.documentURL
    const ex = this.extra.get(key)
    if (ex) { rec.extra = ex; this.extra.delete(key) }
    this.records.set(key, rec)
  }

  onExtraInfo(p, meta) {
    if (!p || !p.requestId) return
    const key = requestKey(meta && meta.targetId, p.requestId)
    const rec = this.records.get(key)
    if (rec) rec.extra = p
    else this.extra.set(key, p)
  }

  onResponseReceived(p, meta) {
    if (!p || !p.requestId) return
    const key = requestKey(meta && meta.targetId, p.requestId)
    const rec = this.records.get(key) || {
      requestId: key, rawRequestId: p.requestId,
      targetId: (meta && meta.targetId) || 'main', client: (meta && meta.client) || null,
      url: p.response && p.response.url || '',
      method: '', redirects: [], headers: {}, timing: null
    }
    rec.status = p.response && p.response.status || 0
    rec.responseHeaders = p.response && p.response.headers || {}
    rec.mimeType = p.response && p.response.mimeType || ''
    if (p.type) rec.type = p.type
    if (p.response && p.response.timing) rec.timing = p.response.timing
    if (p.response && p.response.encodedDataLength != null) rec.encodedDataLength = p.response.encodedDataLength
    if (p.response) rec.fromDiskCache = !!p.response.fromDiskCache
    if (p.response) rec.fromPrefetchCache = !!p.response.fromPrefetchCache
    this.records.set(key, rec)
  }

  onLoadingFinished(p, meta) {
    if (!p || !p.requestId) return
    const rec = this.records.get(requestKey(meta && meta.targetId, p.requestId))
    if (!rec) return
    rec.finished = true
    rec.finishedAt = Date.now()
    if (p.encodedDataLength != null) rec.encodedDataLength = p.encodedDataLength
    if (p.timing) rec.timing = p.timing
  }

  onLoadingFailed(p, meta) {
    if (!p || !p.requestId) return
    const key = requestKey(meta && meta.targetId, p.requestId)
    const rec = this.records.get(key) || {
      requestId: key, rawRequestId: p.requestId,
      targetId: (meta && meta.targetId) || 'main', client: (meta && meta.client) || null,
      url: '', redirects: []
    }
    rec.failed = true
    rec.failedAt = Date.now()
    rec.failureText = p.errorText || 'loading failed'
    rec.unreachable = true
    rec.reason = '加载失败：' + rec.failureText
    this.records.set(key, rec)
  }

  /** 输出所有记录，未 finished 且未 failed 的也标注原因，绝不静默丢弃。 */
  snapshot() {
    const out = []
    for (const rec of this.records.values()) {
      const r = Object.assign({}, rec)
      if (!r.finished && !r.failed && !r.unreachable) {
        r.unreachable = true
        r.reason = '未在超时前完成（body 未捕获）'
      }
      out.push(r)
    }
    return out
  }

  /** 需要尝试取 body 的 requestId（请求已响应且成功完成）。 */
  bodyCandidates() {
    return [...this.records.values()].filter((r) => r.finished && !r.failed).map((r) => r.requestId)
  }
}

export { unreachableRecord }
