// server/recorder/traceConverter.js — 把 CDP 录制数据转换成 Playwright Trace Viewer 的数据模型
//
// 官方 viewer 在浏览器里读两类数据：
//   1. /contexts        -> contextEntries（actions / domSnapshots / resources / events ...）
//   2. /snapshot/<id>?phase=<p> -> 「固定重建脚本 + 规范化 HTML」
// 本文件只做纯数据转换，不碰 DOM、不发请求；生成的 snapshots 由 offlineViewer.js
// 通过 fetch shim 喂给官方 bundle。这样能复用官方 UI 而不改其混淆代码。

const KIND_METHOD = {
  click: 'click',
  input: 'fill',
  change: 'selectOption',
  submit: 'click'
}

function relTime(t, startedAt) {
  const n = Number(t) || 0
  return n > 1e12 ? Math.max(0, n - (Number(startedAt) || 0)) : n
}

function selectorFromPath(path) {
  const p = String(path || '').trim()
  return p || 'body'
}

// 把录制到的完整 HTML 规范化成官方 snapshot 端点尾部的 DOM 片段：
// 标签大写、注入 BASE、输入框值改 __playwright_value_、剥离 inline 事件与站点 script。
// 官方重建脚本会读取这些属性恢复表单状态，并隐藏自身样式区。
export function normalizeSnapshotHtml(html, url, viewport) {
  let out = String(html || '')
  // 去站点 <script>（回放不执行第三方脚本，官方 snapshot 自身脚本在 shim 前缀里）
  out = out.replace(/<script\b[^>]*>[\s\S]*?<\/script\s*>/gi, '')
  // 剥离 inline 事件属性
  out = out.replace(/\son[a-z]+\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)/gi, '')
  // 标签名大写（保留属性原样）：DOCTYPE / 注释 / 闭合标签都处理
  out = out.replace(/<\/?([a-zA-Z][a-zA-Z0-9-]*)/g, (m) => m.replace(/[a-z]/gi, (c) => c.toUpperCase()))
  // input/textarea 当前值 -> __playwright_value_（官方脚本据此回填）
  out = out.replace(/<(INPUT|TEXTAREA)\b([^>]*)>/gi, (m, tag, attrs) => {
    if (/\b__playwright_value_=/.test(attrs)) return m
    const vm = attrs.match(/\bvalue\s*=\s*(?:"([^"]*)"|'([^']*)')/i)
    if (vm) {
      const val = vm[1] != null ? vm[1] : vm[2] || ''
      return `<${tag} __playwright_value_="${escapeAttr(val)}"${attrs}>`
    }
    return m
  })
  // checkbox/radio checked 状态
  out = out.replace(/<(INPUT)\b([^>]*)>/gi, (m, tag, attrs) => {
    if (/\b__playwright_checked_=/.test(attrs)) return m
    if (/\bchecked\b/i.test(attrs)) return `<${tag} __playwright_checked_="true"${attrs}>`
    return m
  })
  // 注入 BASE（官方 snapshot 都有 <BASE href="...">）
  if (!/\<BASE\b/i.test(out)) {
    const base = String(url || 'about:blank')
    if (/<HEAD[^>]*>/i.test(out)) out = out.replace(/(<HEAD[^>]*>)/i, `$1<BASE href="${escapeAttr(base)}">`)
    else out = `<HTML><HEAD><BASE href="${escapeAttr(base)}"></HEAD><BODY>${out}</BODY></HTML>`
  }
  return out
}

function escapeAttr(s) {
  return String(s).replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
}

// 按时刻把 actions 与 snapshots 对齐：每个 action 关联 before / action / after 三帧 HTML。
// 录制端快照有 kind 字段（auto/click/input/...），操作帧 kind 与 action.kind 一致时优先。
function attachFrames(actions, snapshots, startedAt) {
  const snaps = snapshots
    .map((s) => ({ ...s, _t: relTime(s.t, startedAt) }))
    .sort((a, b) => a._t - b._t)
  const valid = snaps.filter((s) => s && s.html)
  return actions.map((a) => {
    const t = relTime(a.t, startedAt)
    const dur = Math.max(0, Number(a.durationMs) || 0)
    const end = t + dur
    let before = valid.filter((s) => s._t <= t).pop() || valid[0] || null
    let actionFrame = valid.find((s) => s.kind === a.kind && Math.abs(s._t - t) <= 200)
      || valid.find((s) => s._t >= t && s._t <= end + 50)
      || null
    let after = valid.find((s) => s._t > end && s.kind === 'auto')
      || valid.filter((s) => s._t > end).pop()
      || actionFrame
      || before
    return { ...a, _t: t, _end: end, _before: before, _action: actionFrame, _after: after }
  })
}

/**
 * 把录制数据转换成官方 viewer 需要的离线数据包。
 * @param {object} data 录制器导出数据（meta/actions/snapshots/network...）
 * @returns {{contextEntries:Array, snapshots:Object, files:Object, themeDataUri:string}}
 */
export function buildOfflineTrace(data) {
  const startedAt = Number(data && data.meta && data.meta.startedAt) || 0
  const actions = Array.isArray(data && data.actions) ? data.actions : []
  const snapshots = Array.isArray(data && data.snapshots) ? data.snapshots : []
  const network = Array.isArray(data && data.network) ? data.network : []
  const navigation = Array.isArray(data && data.navigations) ? data.navigations : []
  const consoleEvents = Array.isArray(data && data.console) ? data.console : []
  const viewport = (data && data.meta && data.meta.viewport) || { width: 1280, height: 720 }
  const baseUrl = (data && data.meta && data.meta.url) || 'about:blank'
  const durationMs = Number(data && data.meta && data.meta.durationMs) || 0
  const screencasts = Array.isArray(data && data.screencast) ? data.screencast : []

  const framed = attachFrames(actions, snapshots, startedAt)
  const pageId = 'page@ck-offline'
  const contextEntries = []
  const snapshotsOut = {}
  const filesOut = {}

  const officialActions = []
  const domSnapshots = []

  // 时间轴缩略图：官方 model 从 pages[].screencastFrames 读图片地址，
  // 再由 /file/<path> 取字节。这里把 CDP 录制的 JPEG 帧映射成同一结构并内联。
  const screencastFrames = screencasts.filter((f) => f && f.data).map((f, i) => {
    const t = relTime(f.t, startedAt)
    const file = 'screencast/ck-' + String(i).padStart(4, '0') + '-' + Math.round(t) + '.jpeg'
    filesOut[file] = { b64: String(f.data), type: 'image/jpeg' }
    return {
      type: 'screencast-frame',
      pageId,
      file,
      width: Math.max(1, Number(f.width) || viewport.width || 1280),
      height: Math.max(1, Number(f.height) || viewport.height || 720),
      timestamp: t,
      frameSwapWallTime: Number(f.wallTime) || (Number(startedAt) || 0) + t
    }
  })

  // 起始导航动作，让 Actions 列表与截图对齐；关联首帧快照，
  // 这样即使整段录制没有交互操作，回放也有画面可看。
  const navStart = framed.length ? Math.min(...framed.map((a) => a._t)) : 0
  if (navigation.length || snapshots.length) {
    officialActions.push({
      type: 'action', callId: 'ck@nav', startTime: 0, endTime: Math.max(1, navStart),
      class: 'Page', method: 'goto', params: { url: baseUrl }, log: [], result: {}, stack: []
    })
    if (snapshots.length) {
      const firstSnap = snapshots.reduce((best, s) => (Number(s.t) || 0) < (Number(best.t) || 0) ? s : best, snapshots[0])
      domSnapshots.push({ callId: 'ck@nav', phase: 'after' })
      snapshotsOut['ck@nav|after'] = {
        html: normalizeSnapshotHtml(firstSnap.html, firstSnap.url || baseUrl, viewport),
        info: { viewport, url: firstSnap.url || baseUrl, timestamp: 0, wallTime: startedAt }
      }
    }
  }

  framed.forEach((a, i) => {
    const callId = 'ck@' + (i + 1)
    const method = KIND_METHOD[a.kind] || 'evaluate'
    const params = { selector: selectorFromPath(a.path) }
    if (a.value != null && a.kind !== 'click') params.value = String(a.value)
    const point = (a.point || a.box) ? { x: Number(a.point?.x || a.box?.x) || 0, y: Number(a.point?.y || a.box?.y) || 0 } : undefined
    const action = {
      type: 'action', callId, startTime: a._t, endTime: a._end || a._t + 1,
      class: 'Frame', method, params, log: [], result: {}, stack: []
    }
    if (point) action.point = point
    if (a.box) action.box = a.box
    officialActions.push(action)

    const phases = [['before', a._before], ['action', a._action], ['after', a._after]]
    for (const [phase, frame] of phases) {
      if (!frame) continue
      const key = callId + '|' + phase
      domSnapshots.push({ callId, phase })
      snapshotsOut[key] = {
        html: normalizeSnapshotHtml(frame.html, frame.url || baseUrl, viewport),
        info: {
          viewport,
          url: frame.url || baseUrl,
          timestamp: frame._t,
          wallTime: (Number(startedAt) || 0) + frame._t
        }
      }
    }
  })

  // 兜底：若整个录制没有 action，用首个快照造一个 after 帧，保证有画面
  if (!officialActions.length && snapshots.length) {
    const first = snapshots[0]
    const callId = 'ck@1'
    officialActions.push({
      type: 'action', callId, startTime: 0, endTime: Math.max(1, durationMs),
      class: 'Frame', method: 'goto', params: { url: baseUrl }, log: [], result: {}, stack: []
    })
    domSnapshots.push({ callId, phase: 'after' })
    snapshotsOut[callId + '|after'] = {
      html: normalizeSnapshotHtml(first.html, first.url || baseUrl, viewport),
      info: { viewport, url: first.url || baseUrl, timestamp: 0, wallTime: startedAt }
    }
  }

  // 官方 resource 是 HAR 风格：request / response / timings 嵌套，
  // 且 model 构造时会访问 n4.startedDateTime 与 n4.request.url，缺一即抛错。
  const headersOf = (obj) => {
    const src = obj || {}
    return Object.keys(src).map((k) => ({ name: k, value: String(src[k]) }))
  }
  const resources = network.map((n, i) => {
    const rel = relTime(n && n.t, startedAt)
    const dur = Number(n && n.durationMs) || 0
    const iso = new Date((Number(startedAt) || 0) + rel).toISOString()
    return {
      pageref: pageId,
      startedDateTime: iso,
      time: dur,
      request: {
        method: (n && n.method) || 'GET',
        url: (n && n.url) || '',
        httpVersion: 'HTTP/1.1',
        cookies: [], headers: headersOf(n && n.requestHeaders),
        queryString: [], headersSize: -1, bodySize: -1
      },
      response: {
        status: (n && n.status) || 0,
        statusText: '',
        httpVersion: 'HTTP/1.1',
        cookies: [], headers: headersOf(n && n.responseHeaders),
        content: { size: (n && n.size) || 0, mimeType: (n && n.mimeType) || '' },
        headersSize: -1, bodySize: (n && n.size) || 0, redirectURL: '', _transferSize: (n && n.size) || 0
      },
      cache: {},
      timings: { dns: -1, connect: -1, ssl: -1, send: 0, wait: Math.max(0, dur), receive: 0, _blocked: -1 },
      _monotonicTime: rel,
      _resourceType: (n && n.mimeType) || '',
      _body: (n && n.responseBody) || ''
    }
  })

  const events = []
  for (const c of consoleEvents) {
    events.push({
      type: 'event', time: relTime(c && c.t, startedAt),
      class: 'Console', method: (c && c.level) || 'log',
      params: { text: String((c && c.text) || '') }
    })
  }

  const context = {
    origin: 'library',
    startTime: 0,
    wallTime: startedAt,
    monotonicTime: 0,
    endTime: durationMs,
    browserName: 'chromium',
    options: { noDefaultViewport: false, viewport, selectorEngines: [], acceptDownloads: false },
    pages: [{ pageId, screencastFrames }],
    resources,
    actions: officialActions,
    screenshots: [],
    ariaSnapshots: [],
    domSnapshots,
    videos: [],
    events,
    errors: [],
    stdio: [],
    hasSource: false,
    channel: '',
    platform: 'win32',
    playwrightVersion: '1.64.1',
    sdkLanguage: 'javascript',
    testIdAttributeName: 'data-testid'
  }
  contextEntries.push(context)

  return {
    contextEntries,
    snapshots: snapshotsOut,
    files: filesOut,
    themeDataUri: 'data:text/html;base64,'
  }
}
