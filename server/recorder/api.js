// server/recorder/api.js — 录制桥 HTTP API
//
// 挂载在 /recorder/*（在 /api/ 鉴权之前处理）：Focus 免登录、server 只绑 loopback，
// 这是本机工具接口。会话只存内存，不落业务库、不进审计、不上传。

import { startSession } from './session.js'
import { detectBrowser } from './cdp.js'
import { buildReplayHtml } from './exportHtml.js'

/** data 带 _resourcesContent（url->dataURI）；传给模板后从 payload 剔除，避免重复内联。 */
function renderExport(data) {
  const resources = data && data._resourcesContent || {}
  const clean = Object.assign({}, data)
  delete clean._resourcesContent
  return buildReplayHtml(clean, resources)
}

const sessions = new Map()
const exports = new Map() // 停止后缓存导出 HTML，供下载
let configStore = {
  executablePath: '', headless: false, maskSensitive: false, inlineMedia: true,
  snapshotFull: true, excludePatterns: '', maxBytes: 2 * 1024 * 1024
}

function json(res, status, obj) {
  const body = JSON.stringify(obj)
  res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'Content-Length': Buffer.byteLength(body), 'Cache-Control': 'no-cache' })
  res.end(body)
}

function html(res, body) {
  res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8', 'Content-Length': Buffer.byteLength(body), 'Cache-Control': 'no-cache' })
  res.end(body)
}

async function readJson(req) {
  const chunks = []
  let size = 0
  for await (const c of req) {
    size += c.length
    if (size > 2 * 1024 * 1024) throw new Error('body too large')
    chunks.push(c)
  }
  if (!chunks.length) return {}
  return JSON.parse(Buffer.concat(chunks).toString('utf8'))
}

/** 路由；返回 true 表示已处理。 */
export async function handleRecorderApi(req, res, url) {
  const path = String(url.pathname || '')
  if (!path.startsWith('/recorder/')) return false
  const rel = path.slice('/recorder/'.length)
  const method = req.method || 'GET'

  try {
    if (rel === 'health' && method === 'GET') {
      return json(res, 200, { ok: true, service: 'recorder', browsers: {
        edge: !!detectBrowser('C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe'),
        chrome: !!detectBrowser('C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe')
      } })
    }
    if (rel === 'config' && method === 'GET') return json(res, 200, { ok: true, config: configStore })
    if (rel === 'config' && method === 'POST') {
      const body = await readJson(req)
      configStore = Object.assign({}, configStore, body.config || {})
      return json(res, 200, { ok: true, config: configStore })
    }
    if (rel === 'start' && method === 'POST') {
      const body = await readJson(req)
      const cfg = Object.assign({}, configStore, body.options || {})
      const session = await startSession({
        url: body.url || cfg.url || 'about:blank',
        executablePath: cfg.executablePath || '',
        headless: cfg.headless === true,
        maskSensitive: !!cfg.maskSensitive,
        inlineMedia: cfg.inlineMedia !== false,
        snapshotFull: cfg.snapshotFull !== false,
        excludePatterns: String(cfg.excludePatterns || '').split(/[\n,]/).map((s) => s.trim()).filter(Boolean),
        maxBytes: Number(cfg.maxBytes) || 2 * 1024 * 1024
      })
      sessions.set(session.id, session)
      return json(res, 200, { ok: true, id: session.id, snapshot: session.snapshot() })
    }
    const nm = rel.match(/^navigate\/(.+)$/)
    if (nm && method === 'POST') {
      const s = sessions.get(decodeURIComponent(nm[1]))
      if (!s) return json(res, 404, { ok: false, error: 'unknown session' })
      const body = await readJson(req)
      const r = await s.navigate(body.url)
      return json(res, 200, { ok: true, ...r })
    }
    const m = rel.match(/^status\/(.+)$/)
    if (m && method === 'GET') {
      const s = sessions.get(decodeURIComponent(m[1]))
      if (!s) return json(res, 404, { ok: false, error: 'unknown session' })
      return json(res, 200, { ok: true, snapshot: s.snapshot() })
    }
    const sm = rel.match(/^stop\/(.+)$/)
    if (sm && method === 'POST') {
      const s = sessions.get(decodeURIComponent(sm[1]))
      if (!s) return json(res, 404, { ok: false, error: 'unknown session' })
      const data = await s.stop()
      exports.set(s.id, renderExport(data))
      sessions.delete(s.id)
      const clientData = Object.assign({}, data)
      delete clientData._resourcesContent
      return json(res, 200, { ok: true, data: clientData })
    }
    const am = rel.match(/^abort\/(.+)$/)
    if (am && method === 'POST') {
      const s = sessions.get(decodeURIComponent(am[1]))
      if (!s) return json(res, 404, { ok: false, error: 'unknown session' })
      await s.abort(); sessions.delete(s.id)
      return json(res, 200, { ok: true })
    }
    const em = rel.match(/^export\/(.+)$/)
    if (em && method === 'GET') {
      const key = decodeURIComponent(em[1])
      const cached = exports.get(key)
      if (cached) return html(res, cached)
      const s = sessions.get(key)
      if (!s) return json(res, 404, { ok: false, error: 'unknown session' })
      const data = await s.buildExport()
      return html(res, renderExport(data))
    }
    return json(res, 404, { ok: false, error: 'not found', path })
  } catch (e) {
    return json(res, 500, { ok: false, error: e && e.message || String(e) })
  }
}

/** 进程退出时清理所有会话的浏览器。 */
export function closeAllSessions() {
  for (const s of sessions.values()) {
    try { s.abort() } catch (e) {}
  }
  sessions.clear()
}
