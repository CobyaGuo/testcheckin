// server/recorder/api.js — 录制桥 HTTP API
//
// 挂载在 /recorder/*（在 /api/ 鉴权之前处理）：Focus 免登录、server 只绑 loopback，
// 这是本机工具接口。会话只存内存，trace.zip / 单文件回放 HTML 存临时目录或内存，
// 不落业务库、不进审计、不上传。
//
// 两套录制方案共存，由 config.engine / start.options.engine 选择：
//   cdp-html（默认）       ：原生 CDP 录制桥（不依赖 Playwright），录制中即落盘，停止后导出单文件 HTML，离线可回放。
//   playwright-trace       ：Playwright 官方 trace，边操作边实时写盘，官方 Trace Viewer 回放。
// 回放统一使用打包进产物的官方 Trace Viewer 内核：CDP 录制数据先转成官方 contextEntries，
// 再由 offlineViewer.js 组装成单 HTML；自研回放器仅保留 /recorder/export-legacy/<id> 作为兼容入口。
// 录制与回放内核相互独立：默认录制不依赖本机 Playwright，回放也不需要外部 Viewer 服务。

import fs from 'node:fs'
import net from 'node:net'
import os from 'node:os'
import nodePath from 'node:path'
import { createSession, detectChannels, openTraceViewer } from './playwrightSession.js'
import { startSession } from './session.js'
import { DEFAULT_BROWSER_PATHS } from './cdp.js'
import { buildReplayHtml } from './exportHtml.js'
import { buildOfficialReplayHtml, buildOfficialHtmlFromZip } from './offlineViewer.js'
import { systemDefaultUserDataDir, effectiveUserDataDir } from './profileDir.js'
import { seedLoginState } from './profileClone.js'
import { COMMON_BLOCK_RULES } from './requestFilter.js'

const ENGINES = ['playwright-trace', 'cdp-html']
// 录制默认走原生 CDP；回放默认用随产物打包的官方 Trace Viewer 内核生成单 HTML，
// 不依赖本机安装的 Playwright 版本（公司禁装 / 版本错位环境友好）。
const DEFAULT_ENGINE = 'cdp-html'
// 前端据此识别旧进程：旧版服务没有 engines/cdp 字段，会「收下 cdp-html 配置却仍按 trace 录制」，
// 停止后前端按 CDP 生成 export 链接 → 404。版本号一并回显，便于长期兼容判断。
const API_VERSION = 2

function engineOf(value) {
  return value === 'cdp-html' ? 'cdp-html' : DEFAULT_ENGINE
}

/** CDP 方案没有 Playwright 的 channel 概念，这里把 UI 的通道选择映射成可执行文件路径。 */
function browserPathFor(channel) {
  const hit = (re) => DEFAULT_BROWSER_PATHS.find((p) => re.test(String(p)) && fs.existsSync(String(p))) || ''
  if (channel === 'msedge') return hit(/edge/i)
  if (channel === 'chrome') return hit(/chrome|chromium/i)
  return ''
}

function browserStatus() {
  const has = (re) => DEFAULT_BROWSER_PATHS.some((p) => re.test(String(p)) && fs.existsSync(String(p)))
  return { edge: has(/edge/i), chrome: has(/chrome|chromium/i) }
}

/** data 带 _resourcesContent（url->dataURI）与 _cssContent（占位->CSS）；传给模板后剔除，避免重复内联。 */
function renderExport(data) {
  const resources = data && data._resourcesContent || {}
  const css = data && data._cssContent || {}
  const clean = Object.assign({}, data)
  delete clean._resourcesContent
  delete clean._cssContent
  return buildReplayHtml(clean, resources, css)
}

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

const sessions = new Map() // sessionId -> { engine, session }
const officialExports = new Map() // 默认回放：官方 Trace Viewer 内核单文件（停止后即写盘）
const exports = new Map()  // 兼容回放：自研 renderer 单文件，仅 /recorder/export-legacy 使用
const exportDir = fs.mkdtempSync(nodePath.join(os.tmpdir(), 'ck-export-'))
const viewers = new Map()  // sessionId -> viewer child，避免重复启动

// show-trace 冷启动耗时不稳定：本机实测 view 固定 sleep(600ms) 返回时端口仍 ECONNREFUSED，
// 浏览器随即打开 → viewer 的 SW fetch trace 失败（Failed to fetch）→ 中间 DOM 渲染空白。
// 服务器刚重启时首次冷启动更慢。改为轮询探活到 viewer 真正监听再返回，超时才放弃（仍返回地址，
// 由前端提示）。HEAD 探测用 GET '/'：show-trace 起来后根路径必返回页面。
async function waitViewerReady(url, timeoutMs = 12000) {
  const started = Date.now()
  while (Date.now() - started < timeoutMs) {
    try {
      const ctrl = new AbortController()
      const timer = setTimeout(() => ctrl.abort(), 1200)
      let resp
      try { resp = await fetch(url, { signal: ctrl.signal }) } finally { clearTimeout(timer) }
      if (resp && (resp.ok || resp.status < 500)) return true
    } catch (_) { /* 还没起来，继续轮询 */ }
    await new Promise((r) => setTimeout(r, 250))
  }
  return false
}

let configStore = {
  engine: DEFAULT_ENGINE,
  executablePath: '', channel: 'msedge', headless: false, url: '', stealth: true,
  maximized: true, timeoutMs: 30000,
  // 持久化 user data dir：默认关闭（每次临时隔离、结束即删）。
  // 开启时用 userDataDir 指定的用户目录复用登录态，结束【绝不删除】。
  useUserDataDir: false, userDataDir: '',
  // 请求过滤（双引擎共用）：每行一条规则，支持子串 / * 通配符；默认空=不过滤。
  blockPatterns: '',
  maskSensitive: false, inlineMedia: true, inlineVideo: false, snapshotFull: true,
  excludePatterns: '', maxBytes: 2 * 1024 * 1024
}

function json(res, status, obj) {
  const body = JSON.stringify(obj)
  res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'Content-Length': Buffer.byteLength(body), 'Cache-Control': 'no-cache' })
  res.end(body)
}

function html(res, body, status = 200, headOnly = false) {
  res.writeHead(status, { 'Content-Type': 'text/html; charset=utf-8', 'Content-Length': Buffer.byteLength(body), 'Cache-Control': 'no-cache' })
  res.end(headOnly ? undefined : body)
}

/** 从磁盘流式返回已生成的单文件 HTML；HEAD 只回长度。 */
function sendFile(res, file, headOnly) {
  const stat = fs.statSync(file)
  res.writeHead(200, {
    'Content-Type': 'text/html; charset=utf-8',
    'Content-Length': stat.size,
    'Cache-Control': 'no-cache'
  })
  if (headOnly) { res.end(); return }
  fs.createReadStream(file).pipe(res)
}

/** 浏览器直接打开 export 链接失败时给可读页面，避免用户只看到裸 JSON「not found」。 */
function replayMissingHtml() {
  return '<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">' +
    '<meta name="viewport" content="width=device-width,initial-scale=1"><title>回放不可用</title>' +
    '<style>body{margin:0;min-height:100vh;display:grid;place-items:center;background:#1e1e1e;color:#d4d4d4;' +
    'font:14px/1.7 system-ui,sans-serif}main{max-width:560px;padding:32px}h1{margin:0 0 12px;font-size:18px;color:#fff}' +
    'a{color:#4fc1ff}p{color:#9cdcfe}</style></head><body><main><h1>回放不存在或已过期</h1>' +
    '<p>录制会话只保存在服务进程内存中。如果本地服务刚重启，之前的会话会清空，请重新录制一次。</p>' +
    '<p>如果这次用的是 Playwright 方案，请到录制页用「官方 trace」入口打开 trace.zip（不是单文件 HTML）。</p>' +
    '<p>如果刚更新过代码却仍在录制页面看到旧方案，请重启常驻 Node 服务：<code>npm run server:start</code>。</p>' +
    '<a href="/recorder.html">返回录制页</a></main></body></html>'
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

// 读原始二进制 body（zip 上传可达数十 MB，不能走 readJson 的 2MB 限制）
async function readBytes(req, maxBytes) {
  const chunks = []
  let size = 0
  const limit = maxBytes || 200 * 1024 * 1024
  for await (const c of req) {
    size += c.length
    if (size > limit) throw new Error('上传文件过大（上限 ' + Math.round(limit / 1024 / 1024) + 'MB）')
    chunks.push(c)
  }
  return Buffer.concat(chunks)
}

function withEngine(snapshot, engine) {
  return Object.assign({}, snapshot, { engine })
}

/** 路由；返回 true 表示已处理。 */
export async function handleRecorderApi(req, res, url) {
  const path = String(url.pathname || '')
  if (!path.startsWith('/recorder/')) return false
  const rel = path.slice('/recorder/'.length)
  const method = req.method || 'GET'

  // Trace Viewer 的 SW 跨域 fetch trace 时带 Range 头会先发 OPTIONS 预检；
  // 不响应预检会让 FetchEvent promise rejected → viewer 渲染空白。统一回带 CORS 头。
  if (method === 'OPTIONS') {
    res.writeHead(204, {
      'Access-Control-Allow-Origin': '*',
      'Access-Control-Allow-Methods': 'GET, POST, OPTIONS',
      'Access-Control-Allow-Headers': 'Content-Type, Range',
      'Access-Control-Max-Age': '600',
      'Content-Length': '0'
    })
    res.end()
    return true
  }

  try {
    if (rel === 'health' && method === 'GET') {
      const pw = detectChannels()
      return json(res, 200, {
        ok: true, service: 'recorder', engine: configStore.engine, engines: ENGINES,
        apiVersion: API_VERSION, cdp: true,
        browsers: Object.assign({}, pw, browserStatus()),
        // UI 据此预填 user data dir 输入框（默认系统 profile 路径，按当前 channel）。
        defaultUserDataDir: systemDefaultUserDataDir(configStore.channel || 'msedge'),
        // 双引擎都要用：前端切换 Edge/Chrome 时按当前通道重算预填值。
        userDataDirs: {
          msedge: systemDefaultUserDataDir('msedge'),
          chrome: systemDefaultUserDataDir('chrome')
        },
        // 请求过滤常见规则，前端「一键填入」用；单一真源在 requestFilter.js。
        commonBlockRules: COMMON_BLOCK_RULES
      })
    }
    if (rel === 'config' && method === 'GET') return json(res, 200, {
      ok: true, apiVersion: API_VERSION, engines: ENGINES, config: configStore,
      defaultUserDataDir: systemDefaultUserDataDir(configStore.channel || 'msedge'),
      userDataDirs: {
        msedge: systemDefaultUserDataDir('msedge'),
        chrome: systemDefaultUserDataDir('chrome')
      }
    })
    if (rel === 'config' && method === 'POST') {
      const body = await readJson(req)
      const patch = Object.assign({}, body.config || {})
      // 旧进程会「收下 cdp-html 却不实现」；新服务只接受自己真正支持的引擎，
      // 避免把非法值回写给前端造成界面与服务端再次错配。
      if (patch.engine !== undefined && !ENGINES.includes(patch.engine)) delete patch.engine
      configStore = Object.assign({}, configStore, patch)
      return json(res, 200, { ok: true, apiVersion: API_VERSION, engines: ENGINES, config: configStore })
    }
    if (rel === 'start' && method === 'POST') {
      const body = await readJson(req)
      const cfg = Object.assign({}, configStore, body.options || {})
      const engine = engineOf(cfg.engine)
      // 持久化 user dir：开启但路径为空时回退到系统默认 profile。
      // 新版 Chrome/Edge 禁止调试「默认数据目录」，所以默认路径会派生到同级的专用目录
      // 并尽力复制登录态；自定义目录原样使用。两个引擎统一在这里算最终目录。
      const useUserDataDir = cfg.useUserDataDir === true
      let userDataDir = ''
      let profileNote = ''
      if (useUserDataDir) {
        const requested = String(cfg.userDataDir || '').trim() || systemDefaultUserDataDir(cfg.channel || 'msedge')
        const eff = effectiveUserDataDir(requested, cfg.channel || 'msedge')
        userDataDir = eff.dir
        if (eff.derived) {
          const seed = seedLoginState(eff.source, eff.dir)
          profileNote = '检测到系统默认 profile，已改用专用目录（新版浏览器禁止调试默认目录）'
          if (seed.created) profileNote += '，已复制登录态 ' + seed.files + ' 项'
          if (seed.skipped.length) profileNote += '；' + seed.skipped.length + ' 项被占用/跳过'
          profileNote += '。若站点未登录，请在录制窗口登录一次，之后会复用本目录。'
        }
      }
      let session
      if (engine === 'cdp-html') {
        // 默认方案：原生 CDP 连本机 Edge/Chrome，全程不用 Playwright；事件/响应体边录边落盘。
        session = await startSession({
          url: body.url || cfg.url || 'about:blank',
          executablePath: cfg.executablePath || browserPathFor(cfg.channel),
          headless: cfg.headless === true,
          // 传空则 cdp.js 走临时隔离目录；传路径则用该目录且结束不删除。
          userDataDir,
          maskSensitive: !!cfg.maskSensitive,
          inlineMedia: cfg.inlineMedia !== false,
          inlineVideo: cfg.inlineVideo === true,
          snapshotFull: cfg.snapshotFull !== false,
          excludePatterns: String(cfg.excludePatterns || '').split(/[\n,]/).map((s) => s.trim()).filter(Boolean),
          maxBytes: Number(cfg.maxBytes) || 2 * 1024 * 1024,
          blockPatterns: cfg.blockPatterns || ''
        })
      } else {
        // 新方案：录制开始即在 context 上开 tracing，边操作边写盘；停止只封口。
        session = createSession({
          url: body.url || cfg.url || '',
          channel: cfg.channel || (cfg.executablePath ? '' : 'msedge'),
          executablePath: cfg.executablePath || '',
          headless: cfg.headless === true,
          stealth: cfg.stealth !== false,
          maximized: cfg.maximized !== false,
          timeoutMs: cfg.timeoutMs,
          // 持久化模式下 Playwright 改用 launchPersistentContext 复用该目录。
          useUserDataDir,
          userDataDir,
          blockPatterns: cfg.blockPatterns || ''
        })
        await session.start()
      }
      sessions.set(session.id, { engine, session })
      // profileNote 只在启动响应里回显一次：派生目录的登录态提示，便于前端状态栏展示。
      const startSnapshot = withEngine(session.snapshot(), engine)
      if (profileNote) startSnapshot.profileNote = profileNote
      return json(res, 200, {
        ok: true, id: session.id, engine, snapshot: startSnapshot
      })
    }
    const nm = rel.match(/^navigate\/(.+)$/)
    if (nm && method === 'POST') {
      const entry = sessions.get(decodeURIComponent(nm[1]))
      if (!entry) return json(res, 404, { ok: false, error: 'unknown session' })
      const body = await readJson(req)
      const r = await entry.session.navigate(body.url)
      return json(res, 200, { ok: true, engine: entry.engine, ...r })
    }
    const sm = rel.match(/^status\/(.+)$/)
    if (sm && method === 'GET') {
      const entry = sessions.get(decodeURIComponent(sm[1]))
      if (!entry) return json(res, 404, { ok: false, error: 'unknown session' })
      return json(res, 200, { ok: true, snapshot: withEngine(entry.session.snapshot(), entry.engine) })
    }
    const sp = rel.match(/^stop\/(.+)$/)
    if (sp && method === 'POST') {
      const id = decodeURIComponent(sp[1])
      const entry = sessions.get(id)
      if (!entry) return json(res, 404, { ok: false, error: 'unknown session' })
      const data = await entry.session.stop()
      if (entry.engine === 'cdp-html') {
        if (!data) return json(res, 500, { ok: false, error: '会话已停止，没有可导出的数据' })
        entry.lastExport = data // 官方回放与自研兼容回放都复用这份，避免重复 buildExport 造成数据漂移
        // 停止时就生成官方内核单文件并写盘：避免大 HTML 常驻内存，停止后点链接即可秒开。
        const file = nodePath.join(exportDir, id.replace(/[^a-zA-Z0-9_-]/g, '_') + '-official.html')
        fs.writeFileSync(file, await buildOfficialReplayHtml(data), 'utf8')
        officialExports.set(id, file)
        // 与 playwright-trace 保持一致：停止后会话仍留在表里，view 才能返回回放地址。
        const clean = Object.assign({}, data)
        delete clean._resourcesContent
        delete clean._cssContent
        return json(res, 200, {
          ok: true, engine: entry.engine, data: clean,
          snapshot: withEngine({ id, status: 'stopped' }, entry.engine)
        })
      }
      return json(res, 200, {
        ok: true, engine: entry.engine, data: data.result,
        snapshot: withEngine(data, entry.engine)
      })
    }
    const am = rel.match(/^abort\/(.+)$/)
    if (am && method === 'POST') {
      const entry = sessions.get(decodeURIComponent(am[1]))
      if (!entry) return json(res, 404, { ok: false, error: 'unknown session' })
      await entry.session.abort()
      sessions.delete(entry.session.id)
      return json(res, 200, { ok: true, engine: entry.engine })
    }
    // 下载 trace.zip（仅 playwright-trace 方案）。
    const dm = rel.match(/^trace\/(.+)$/)
    if (dm && method === 'GET') {
      const entry = sessions.get(decodeURIComponent(dm[1]))
      if (!entry || entry.engine !== 'playwright-trace' || entry.session.state !== 'done') {
        return json(res, 404, { ok: false, error: 'trace not ready（cdp-html 方案请用 export 接口）' })
      }
      const s = entry.session
      const p = s.tracePath()
      if (!fs.existsSync(p)) return json(res, 404, { ok: false, error: 'trace missing' })
      const stat = fs.statSync(p)
      const headers = {
        'Content-Type': 'application/zip',
        'Content-Length': stat.size,
        'Cache-Control': 'no-store'
      }
      // Playwright Trace Viewer 的 ServiceWorker 用 mode:'cors' 从 viewer 源（127.0.0.1:<viewer端口>）
      // 跨域 fetch 本机 recorder 服务的 trace.zip。缺 CORS 头会被浏览器拒绝，SW 的 FetchEvent
      // promise rejected → 报 "Failed to fetch"、viewer 中间 DOM 渲染空白。这里放行本机跨域读取。
      // 只服务 loopback 的本机工具接口，放行来源不会引入外部数据。
      headers['Access-Control-Allow-Origin'] = '*'
      headers['Access-Control-Allow-Methods'] = 'GET, OPTIONS'
      headers['Access-Control-Allow-Headers'] = 'Content-Type, Range'
      headers['Access-Control-Expose-Headers'] = 'Content-Range, Content-Length, Accept-Ranges'
      // viewer 经 fetch 加载 trace：带 inline=1 时不发 attachment，避免浏览器触发下载而非把 zip 交给 viewer。
      // 普通下载（用户点导出链接）仍保留 attachment 头。
      if (!url.searchParams.has('inline')) {
        headers['Content-Disposition'] = 'attachment; filename="recording-' + s.id + '.zip"'
      }
      // viewer 的 zip reader 可能按 Range 逐段取 trace.zip；不支持会抛 "HTTP Range not supported"
      // 同样让 SW fetch 失败。解析 Range（含 open-ended），返回 206 + Content-Range。
      headers['Accept-Ranges'] = 'bytes'
      const range = req.headers && req.headers.range && /^bytes=(\d*)-(\d*)$/.exec(String(req.headers.range))
      if (range) {
        let start = range[1] === '' ? 0 : Number(range[1])
        let end = range[2] === '' ? stat.size - 1 : Number(range[2])
        if (!Number.isFinite(start) || !Number.isFinite(end) || start < 0 || end < start || start >= stat.size) {
          res.writeHead(416, Object.assign({ 'Content-Range': 'bytes */' + stat.size }, headers))
          res.end()
          return true
        }
        end = Math.min(end, stat.size - 1)
        headers['Content-Range'] = 'bytes ' + start + '-' + end + '/' + stat.size
        headers['Content-Length'] = end - start + 1
        res.writeHead(206, headers)
        fs.createReadStream(p, { start, end }).pipe(res)
        return true
      }
      res.writeHead(200, headers)
      fs.createReadStream(p).pipe(res)
      return true
    }
    // 把 Playwright 原生 trace.zip 转成单文件离线 HTML。
    // POST body 是 zip 原始字节，响应直接是可双击打开的单 HTML（零外部依赖）。
    if (rel === 'import-zip' && method === 'POST') {
      let zipBytes
      try { zipBytes = await readBytes(req) } catch (e) { return json(res, 413, { ok: false, error: e.message }) }
      if (!zipBytes || zipBytes.length < 4) return json(res, 400, { ok: false, error: '上传内容为空' })
      // ZIP 本地文件头固定以 PK\x03\x04 开头（空归档为 PK\x05\x06）
      const sig = zipBytes.subarray(0, 2).toString('latin1')
      if (sig !== 'PK') return json(res, 400, { ok: false, error: '不是有效的 zip 文件（缺少 PK 头）' })
      let body
      try {
        const label = String((req.headers || {})['x-trace-name'] || 'trace.zip').slice(0, 120)
        body = buildOfficialHtmlFromZip(zipBytes, label)
      } catch (e) { return json(res, 400, { ok: false, error: '解析 trace.zip 失败：' + e.message }) }
      const id = 'zip-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 8)
      const file = nodePath.join(exportDir, id.replace(/[^a-zA-Z0-9_-]/g, '_') + '.html')
      fs.writeFileSync(file, body, 'utf8')
      officialExports.set(id, file)
      return json(res, 200, {
        ok: true, id,
        url: '/recorder/export-official/' + encodeURIComponent(id),
        size: Buffer.byteLength(body)
      })
    }
    // 下载 / 打开单文件离线回放 HTML：默认且唯一对外的入口，内核为官方 Trace Viewer。
    // /export 保留旧路径语义（历史书签继续可用），实际内容与 /export-official 完全一致。
    const om = rel.match(/^(?:export|export-official)\/(.+)$/)
    if (om && (method === 'GET' || method === 'HEAD')) {
      const key = decodeURIComponent(om[1])
      const headOnly = method === 'HEAD' // 链接预检只回头，不传整份 HTML
      const cached = officialExports.get(key)
      if (cached && fs.existsSync(cached)) return sendFile(res, cached, headOnly)
      const entry = sessions.get(key)
      if (entry && entry.engine === 'cdp-html') {
        const data = entry.lastExport || await entry.session.buildExport()
        entry.lastExport = data
        const body = await buildOfficialReplayHtml(data)
        const file = nodePath.join(exportDir, key.replace(/[^a-zA-Z0-9_-]/g, '_') + '-official.html')
        fs.writeFileSync(file, body, 'utf8')
        officialExports.set(key, file)
        return sendFile(res, file, headOnly)
      }
      const tip = '回放不存在或已过期（本地服务可能刚重启，内存会话已清空；playwright-trace 方案请用 trace 接口）'
      // 浏览器直接点「在新标签打开回放」时给可读页面，不再甩一坨裸 JSON。
      if (String((req.headers || {}).accept || '').includes('text/html')) {
        return html(res, replayMissingHtml(), 404)
      }
      return json(res, 404, { ok: false, error: tip })
    }
    // 自研回放器兼容入口：仅供排查对照，不再作为默认回放对外暴露。
    const lm = rel.match(/^export-legacy\/(.+)$/)
    if (lm && (method === 'GET' || method === 'HEAD')) {
      const key = decodeURIComponent(lm[1])
      const headOnly = method === 'HEAD'
      const cached = exports.get(key)
      if (cached && fs.existsSync(cached)) return sendFile(res, cached, headOnly)
      const entry = sessions.get(key)
      if (entry && entry.engine === 'cdp-html') {
        // 兜底：会话在但停止时未缓存（历史路径），此时才现算一次。
        const data = await entry.session.buildExport()
        const body = renderExport(data)
        const file = nodePath.join(exportDir, key.replace(/[^a-zA-Z0-9_-]/g, '_') + '.html')
        fs.writeFileSync(file, body, 'utf8')
        exports.set(key, file)
        return sendFile(res, file, headOnly)
      }
      return json(res, 404, { ok: false, error: '兼容回放不存在或会话已过期' })
    }
    // 启动/返回回放地址。
    // playwright-trace：官方 Trace Viewer 经本机 HTTP URL 加载 trace（而非本地文件绝对路径）。
    //   老的 `file?path=<绝对路径>` 方式依赖 service worker 读取本地文件，在部分浏览器/机器上会触发
    //   Local Network Access 限制而报 "Could not load trace from file?path=..."；HTTP 方式无此问题。
    // cdp-html：回放是打包了官方 Trace Viewer 内核的单文件 HTML，直接给浏览器地址即可，无需 Viewer 子进程。
    const vm = rel.match(/^view\/(.+)$/)
    if (vm && method === 'POST') {
      const entry = sessions.get(decodeURIComponent(vm[1]))
      if (!entry) return json(res, 404, { ok: false, error: 'unknown session' })
      if (entry.engine === 'cdp-html') {
        const base = 'http://127.0.0.1' + (url.port ? ':' + url.port : '')
        const officialUrl = base + '/recorder/export-official/' + encodeURIComponent(entry.session.id)
        const legacyUrl = base + '/recorder/export-legacy/' + encodeURIComponent(entry.session.id)
        return json(res, 200, {
          ok: true, engine: entry.engine, url: officialUrl, officialUrl, legacyUrl,
          kernel: 'playwright-official',
          hint: '默认回放已使用 Playwright 官方 Trace Viewer 内核；Action / Before / After / Console / Network 等界面与操作均为官方实现，单文件离线可打开'
        })
      }
      const s = entry.session
      if (s.state !== 'done') return json(res, 404, { ok: false, error: 'trace not ready' })
      let viewerEntry = viewers.get(s.id)
      // child.killed 只反映「主动 kill()」，进程自行退出（崩溃/端口占用）时仍是 false —— 必须同时
      // 看 exitCode/signalCode，否则会一直返回一个已死 viewer 的地址，浏览器打开即空白。
      const alive = viewerEntry && viewerEntry.child.exitCode === null &&
        viewerEntry.child.signalCode === null && !viewerEntry.child.killed
      if (!alive) {
        const port = await freePort()
        // 复用本 recorder 服务的端口拼出可供 viewer 跨域 fetch 的 trace URL。
        // server 只绑 loopback，固定用 127.0.0.1 必可达（避免 localhost→IPv6 ::1 的老问题）。
        const serverPort = url.port
        const traceUrl = 'http://127.0.0.1' + (serverPort ? ':' + serverPort : '') +
          '/recorder/trace/' + encodeURIComponent(s.id) + '?inline=1'
        const child = openTraceViewer(traceUrl, port)
        viewerEntry = { child, url: 'http://127.0.0.1:' + port, traceUrl }
        viewers.set(s.id, viewerEntry)
      }
      // 等到 viewer 真正监听再返回地址（冷启动实测 >600ms，固定 sleep 会让浏览器抢在前面打开）。
      const ready = await waitViewerReady(viewerEntry.url)
      return json(res, 200, {
        ok: true, engine: entry.engine, trace: s.tracePath(), url: viewerEntry.url,
        traceUrl: viewerEntry.traceUrl, ready,
        hint: ready
          ? '已启动官方 Trace Viewer（经本机 HTTP 加载 trace）；若浏览器未自动打开，请点下方链接'
          : 'Trace Viewer 启动超时，请重试或检查本机端口占用'
      })
    }
    return json(res, 404, { ok: false, error: 'not found', path })
  } catch (e) {
    return json(res, 500, { ok: false, error: e && e.message || String(e) })
  }
}

/** 进程退出时清理所有会话。 */
export function closeAllSessions() {
  for (const { engine, session } of sessions.values()) {
    try {
      if (engine === 'cdp-html') session.abort().catch(() => {})
      else session.dispose()
    } catch (e) {}
  }
  sessions.clear()
  for (const v of viewers.values()) { try { v.child.kill() } catch (e) {} }
  viewers.clear()
  exports.clear()
}
