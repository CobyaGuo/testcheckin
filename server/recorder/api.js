// server/recorder/api.js — 录制桥 HTTP API
//
// 挂载在 /recorder/*（在 /api/ 鉴权之前处理）：Focus 免登录、server 只绑 loopback，
// 这是本机工具接口。会话只存内存，trace.zip 存临时目录，不落业务库、不进审计、不上传。
// 当前方案：录制开始即在 context 上开 tracing，边操作边写盘；停止只封口，毫秒级完成。

import fs from 'node:fs'
import net from 'node:net'
import { createSession, detectChannels, openTraceViewer } from './playwrightSession.js'

/** 取一个空闲端口，便于把 viewer 地址明确返回给前端。 */
function freePort() {
  return new Promise((resolve, reject) => {
    const s = net.createServer()
    s.once('error', reject)
    s.listen(0, '127.0.0.1', () => {
      const port = s.address().port
      s.close(() => resolve(port))
    })
  })
}

const sessions = new Map()
const viewers = new Map() // sessionId -> viewer child，避免重复启动
let configStore = {
  executablePath: '', channel: 'msedge', headless: false, url: '', stealth: true
}

function json(res, status, obj) {
  const body = JSON.stringify(obj)
  res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'Content-Length': Buffer.byteLength(body), 'Cache-Control': 'no-cache' })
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
      return json(res, 200, { ok: true, service: 'recorder', engine: 'playwright-trace', browsers: detectChannels() })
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
      const session = createSession({
        url: body.url || cfg.url || '',
        channel: cfg.channel || (cfg.executablePath ? '' : 'msedge'),
        executablePath: cfg.executablePath || '',
        headless: cfg.headless === true,
        stealth: cfg.stealth !== false,
        maximized: cfg.maximized !== false,
        timeoutMs: cfg.timeoutMs
      })
      await session.start()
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
    const sm = rel.match(/^status\/(.+)$/)
    if (sm && method === 'GET') {
      const s = sessions.get(decodeURIComponent(sm[1]))
      if (!s) return json(res, 404, { ok: false, error: 'unknown session' })
      return json(res, 200, { ok: true, snapshot: s.snapshot() })
    }
    const sp = rel.match(/^stop\/(.+)$/)
    if (sp && method === 'POST') {
      const s = sessions.get(decodeURIComponent(sp[1]))
      if (!s) return json(res, 404, { ok: false, error: 'unknown session' })
      const data = await s.stop()
      return json(res, 200, { ok: true, data: data.result, snapshot: data })
    }
    const am = rel.match(/^abort\/(.+)$/)
    if (am && method === 'POST') {
      const s = sessions.get(decodeURIComponent(am[1]))
      if (!s) return json(res, 404, { ok: false, error: 'unknown session' })
      await s.abort(); sessions.delete(s.id)
      return json(res, 200, { ok: true })
    }
    // 下载 trace.zip
    const dm = rel.match(/^trace\/(.+)$/)
    if (dm && method === 'GET') {
      const s = sessions.get(decodeURIComponent(dm[1]))
      if (!s || s.state !== 'done') return json(res, 404, { ok: false, error: 'trace not ready' })
      const p = s.tracePath()
      if (!fs.existsSync(p)) return json(res, 404, { ok: false, error: 'trace missing' })
      const stat = fs.statSync(p)
      res.writeHead(200, {
        'Content-Type': 'application/zip',
        'Content-Length': stat.size,
        'Content-Disposition': 'attachment; filename="recording-' + s.id + '.zip"',
        'Cache-Control': 'no-store'
      })
      fs.createReadStream(p).pipe(res)
      return true
    }
    // 启动/返回官方 trace viewer 地址。viewer 在浏览器新标签打开 zip（带 --port）。
    const vm = rel.match(/^view\/(.+)$/)
    if (vm && method === 'POST') {
      const s = sessions.get(decodeURIComponent(vm[1]))
      if (!s || s.state !== 'done') return json(res, 404, { ok: false, error: 'trace not ready' })
      let entry = viewers.get(s.id)
      if (!entry || entry.child.killed) {
        const port = await freePort()
        const child = openTraceViewer(s.tracePath(), port)
        entry = { child, url: 'http://127.0.0.1:' + port }
        viewers.set(s.id, entry)
        await new Promise((r) => setTimeout(r, 600))
      }
      return json(res, 200, {
        ok: true, trace: s.tracePath(), url: entry.url,
        hint: '已启动官方 Trace Viewer；若浏览器未自动打开，请点下方链接或手动打开下载的 zip'
      })
    }
    return json(res, 404, { ok: false, error: 'not found', path })
  } catch (e) {
    return json(res, 500, { ok: false, error: e && e.message || String(e) })
  }
}

/** 进程退出时清理所有会话。 */
export function closeAllSessions() {
  for (const s of sessions.values()) {
    try { s.dispose() } catch (e) {}
  }
  sessions.clear()
  for (const v of viewers.values()) { try { v.child.kill() } catch (e) {} }
  viewers.clear()
}
