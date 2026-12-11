// server/recorder/session.js — 一次录制会话的完整生命周期
//
// 负责：启动浏览器 → 连 CDP → 订阅事件 → 注入采集脚本 → 汇总数据 → 关闭清理。
// 采集脚本通过 Runtime binding 回传用户操作 / DOM 变化 / console 对象展开。

import { CdpClient, NetworkTracker, launchBrowser, requestKey } from './cdp.js'
import { parseBlockRules, toCdpBlockedUrls } from './requestFilter.js'
import { createLiveStore } from './liveStore.js'
import {
  absolutizeCssUrls, absolutizeHtmlUrls, absolutizeUrl, decodeResponseBody, guardHtmlSize,
  inlineStylesheets, isInlineableResource, isVideoMediaResource, maskBody, maskConsoleText, maskHeaders,
  networkType, normalizeTargetUrl, planResources, reconcileEvents, SNAPSHOT_MAX_BYTES,
  SNAPSHOT_FALLBACK_MAX_BYTES, slimResponseBody, toDataUri, unreachableRecord
} from './transform.js'

/** 单场录制最多保留的 DOM 快照帧数；超出后丢最早的，避免单文件 HTML 膨胀。 */
const MAX_SNAPSHOTS = 120
// 官方 Trace Viewer 的时间轴缩略图（filmstrip）读 pages[].screencastFrames，
// CDP 原生录制改用 Page.startScreencast 补采：限帧率/限尺寸/限总数，避免单 HTML 膨胀。
const SCREENCAST_MIN_INTERVAL_MS = 200
const SCREENCAST_MAX_FRAMES = 180
const SCREENCAST_QUALITY = 45
const SCREENCAST_MAX_WIDTH = 800
const SCREENCAST_MAX_HEIGHT = 450

/** 注入页面的采集脚本：操作、DOM 变化、console 对象展开。 */
const INJECT_SCRIPT = `
(function () {
  if (window.__ckRecorderInjected) return
  window.__ckRecorderInjected = true
  var send = function (type, data) {
    try { window.__ckRecorderPush(JSON.stringify({ type: type, data: data, t: Date.now() })) } catch (e) {}
  }
  var t0 = Date.now()
  var describe = function (el) {
    if (!el || el.nodeType !== 1) return ''
    var s = el.tagName.toLowerCase()
    if (el.id) s += '#' + el.id
    if (el.className && typeof el.className === 'string') s += '.' + el.className.trim().split(/\\s+/).slice(0, 2).join('.')
    return s
  }
  var pathOf = function (el) {
    var parts = []
    while (el && el.nodeType === 1 && parts.length < 6) { parts.unshift(describe(el)); el = el.parentElement }
    return parts.join(' > ')
  }
  ;['click', 'input', 'change', 'submit'].forEach(function (evt) {
    document.addEventListener(evt, function (e) {
      var el = e.target
      send('action', {
        kind: evt, path: pathOf(el), tag: el && el.tagName,
        value: (evt === 'input' || evt === 'change') ? String(el.value || '').slice(0, 200) : undefined,
        href: el && el.getAttribute && el.getAttribute('href') || ''
      })
    }, true)
  })
  var mo = new MutationObserver(function (muts) {
    var changes = muts.slice(0, 30).map(function (m) {
      return { type: m.type, target: pathOf(m.target),
        added: m.addedNodes && m.addedNodes.length, removed: m.removedNodes && m.removedNodes.length }
    })
    send('dom', { changes: changes, t: Date.now() - t0 })
    // 内容变化后立即尝试采集；captureSnapshot 内部按 HTML 比对去重。
    // 不再用定时防抖：定时采样会漏掉「操作后立刻停止录制」的帧，
    // 也会因防抖窗口内的多次变化刷出重复帧。
    captureSnapshot('auto')
  })
  mo.observe(document.documentElement || document, { childList: true, subtree: true, attributes: true, characterData: true })

  // DOM 快照：序列化当前文档结构（非位图截图），清理 script / 事件属性 / 危险标签，
  // 让回放端在只读容器里还原结构。改为「变化驱动 + 内容比对」：只在内容真正变化时
  // 才新增一帧；内容一致的时刻回放时间轴会复用同一帧，不再按固定间隔刷重复帧。
  var lastHtml = ''
  // 保留 STYLE（回放端只读容器里样式安全且必要）；object/embed 无法序列化，显式剔除。
  // 同源 iframe 可以序列化：把 contentDocument 写进克隆节点的 srcdoc，回放端 srcdoc 天然支持嵌套。
  // 跨域 iframe 访问 contentDocument 抛 SecurityError → 保持占位（现状）。
  var STRIP = { SCRIPT:1, NOSCRIPT:1, TEMPLATE:1 }
  var UNSUPPORTED = { OBJECT:1, EMBED:1 }
  var ON_ATTR = /^on/i
  var snapStats = { scripts: 0, unsupported: 0, images: 0, frames: 0, shadows: 0 }
  // 用户键入的是 value property，cloneNode 只复制属性 → 输入前后 outerHTML 一样。
  // 从原节点读当前值写回克隆节点，Before/After 才能真的看到输入差异；密码框跳过，避免泄露。
  function syncFormValues(src, dst) {
    var a = src.querySelectorAll('input,textarea,select')
    var b = dst.querySelectorAll('input,textarea,select')
    for (var i = 0; i < a.length && i < b.length; i++) {
      var o = a[i], c = b[i]
      var tag = o.tagName.toUpperCase()
      if (tag === 'TEXTAREA') { c.textContent = o.value; continue }
      if (tag === 'SELECT') {
        var os = o.options, cs = c.options
        for (var j = 0; j < os.length && j < cs.length; j++) {
          if (os[j].selected) cs[j].setAttribute('selected', '')
          else cs[j].removeAttribute('selected')
        }
        continue
      }
      if (String(o.type || '').toLowerCase() === 'password') continue
      c.setAttribute('value', o.value == null ? '' : String(o.value))
      if (o.type === 'checkbox' || o.type === 'radio') {
        if (o.checked) c.setAttribute('checked', '')
        else c.removeAttribute('checked')
      }
    }
  }
  // 把同源 iframe 的文档序列化进 srcdoc 前先做安全清理：清 script / on* / object / embed，
  // 避免回放 sandbox（allow-scripts）执行被录站点的脚本。srcdoc 内的嵌套 iframe 无标记 → 占位。
  function sanitizeFrameHtml(html) {
    try {
      var doc = new DOMParser().parseFromString(html, 'text/html')
      var rootNode = doc && doc.documentElement
      if (!rootNode) return ''
      cleanNode(rootNode)
      return '<!DOCTYPE html>' + rootNode.outerHTML
    } catch (e) { return '' }
  }
  // 在 clone 之后、cleanNode 之前配对原始/克隆 iframe：同源把 contentDocument 写进克隆节点 srcdoc
  // 并打标记；跨域访问抛 SecurityError → 无标记，cleanNode 会替换为占位。
  function injectFrames(srcRoot, dstRoot) {
    var a = srcRoot.querySelectorAll('iframe')
    var b = dstRoot.querySelectorAll('iframe')
    for (var i = 0; i < a.length && i < b.length; i++) {
      var doc = null
      try { doc = a[i].contentDocument } catch (e) { doc = null }
      if (!doc || !doc.documentElement) continue
      var safe = sanitizeFrameHtml('<!DOCTYPE html>' + doc.documentElement.outerHTML)
      if (!safe) continue
      b[i].setAttribute('srcdoc', safe)
      b[i].setAttribute('data-ck-frame', '1')
    }
  }
  // Shadow DOM：组件内容挂在 shadowRoot 里，outerHTML 只剩一个空标签，回放就会是一片空白。
  // 序列化成带 data-ck-shadow 标记的子节点塞进克隆体，回放端按普通 DOM 渲染。
  // 只处理一层（嵌套 shadow 的内层不再展开），避免递归把整页结构放大。
  function injectShadows(srcRoot, dstRoot) {
    var a = srcRoot.querySelectorAll('*')
    var b = dstRoot.querySelectorAll('*')
    for (var i = 0; i < a.length && i < b.length; i++) {
      var sr = a[i].shadowRoot
      if (!sr) continue
      try {
        var inner = document.createElement('div')
        inner.innerHTML = sr.innerHTML
        cleanNode(inner)
        var mark = document.createElement('div')
        mark.setAttribute('data-ck-shadow', String(a[i].tagName || '').toLowerCase())
        var label = document.createElement('div')
        label.setAttribute('data-ck-shadow-label', '')
        label.textContent = '[Shadow DOM] ' + String(a[i].tagName || '').toLowerCase()
        mark.appendChild(label)
        while (inner.firstChild) mark.appendChild(inner.firstChild)
        b[i].appendChild(mark)
        snapStats.shadows = (snapStats.shadows || 0) + 1
      } catch (e) { /* 闭式 shadowRoot 无法访问，保持空壳并计入未捕获 */ }
    }
  }
  function cleanNode(node) {
    if (!node || node.nodeType !== 1) return
    var tag = node.tagName.toUpperCase()
    if (tag === 'SCRIPT') snapStats.scripts++
    if (tag === 'IMG') snapStats.images++
    if (tag === 'IFRAME') {
      if (node.getAttribute && node.getAttribute('data-ck-frame') === '1') {
        snapStats.frames++
        // 保留 srcdoc，删 src（避免回放端重发真实请求）与 on* 属性；srcdoc 已在注入时清理。
        var fa = node.attributes || []
        for (var q = fa.length - 1; q >= 0; q--) {
          var fn = fa[q].name
          if (ON_ATTR.test(fn) || fn === 'src') node.removeAttribute(fn)
        }
        return
      }
      // 跨域 iframe：保持占位（与旧版一致）。
      snapStats.unsupported++
      var isrc = node.getAttribute && (node.getAttribute('src') || '') || ''
      var imark = document.createElement('div')
      imark.setAttribute('data-ck-unsupported', '')
      imark.textContent = '[未捕获] iframe · 跨域' + (isrc ? ' · ' + isrc : '')
      node.parentNode && node.parentNode.replaceChild(imark, node)
      return
    }
    if (UNSUPPORTED[tag]) {
      snapStats.unsupported++
      var src = node.getAttribute && (node.getAttribute('src') || node.getAttribute('data')) || ''
      var mark = document.createElement('div')
      mark.setAttribute('data-ck-unsupported', '')
      mark.textContent = '[未捕获] ' + tag.toLowerCase() + (src ? ' · ' + src : '')
      node.parentNode && node.parentNode.replaceChild(mark, node)
      return
    }
    if (STRIP[tag]) { node.parentNode && node.parentNode.removeChild(node); return }
    var attrs = node.attributes || []
    for (var i = attrs.length - 1; i >= 0; i--) {
      var n = attrs[i].name
      if (ON_ATTR.test(n) || n === 'srcdoc') node.removeAttribute(n)
    }
    var kids = Array.prototype.slice.call(node.children || [])
    for (var j = 0; j < kids.length; j++) cleanNode(kids[j])
  }
  // 所有帧统一按内容比对：与上一帧完全一致就不新增，回放时间轴复用同一帧。
  // 输入类操作靠 syncFormValues 把 value property 写回克隆节点，值变了 HTML 就变了，
  // 因此不再需要 force 绕过去重（绕过去重正是重复帧和「点击无变化也存帧」的来源）。
  function captureSnapshot(kind, minText) {
    try {
      var root = document.documentElement
      if (!root) return
      // 主动补采的首屏帧要求正文已渲染：导航刚落地的空壳 <div id=app></div> 不含可见文字，
      // 采了只会占用 120 帧名额还把时间轴开头变成白屏。真人操作/变化帧不设此门槛。
      if (minText && !/\S/.test((document.body && document.body.innerText || '').trim())) return
      snapStats = { scripts: 0, unsupported: 0, images: 0, frames: 0, shadows: 0 }
      var clone = root.cloneNode(true)
      syncFormValues(root, clone)
      injectFrames(root, clone)
      injectShadows(root, clone)
      cleanNode(clone)
      var html = '<!DOCTYPE html>' + clone.outerHTML
      if (html === lastHtml) return
      lastHtml = html
      send('snapshot', { html: html, url: location.href, kind: kind || 'auto', stats: snapStats })
    } catch (e) {}
  }
  // 事件驱动即时采集，彻底去掉定时采样：
  //  - 定时防抖会让「操作后立刻停止录制」时定时器还没触发 → 该操作的后置帧丢失（需求3）；
  //  - 事件发生时 DOM 已完成同步更新（bubble 阶段），此时采集即准确又不会漏。
  ;['click', 'input', 'change', 'submit'].forEach(function (evt) {
    document.addEventListener(evt, function () { captureSnapshot(evt) }, false)
  })
  window.addEventListener('load', function () { captureSnapshot('load') })
  if (document.readyState === 'complete') captureSnapshot('init')
  // 暴露给录制端：停止前补采一帧，兜住「最后一个操作后立刻停止」漏帧。
  window.__ckRecorderSnap = captureSnapshot
  // 主动首屏补采：要求已有可见正文，避免导航落地的空壳帧占名额。
  window.__ckRecorderFirstFrame = function () { captureSnapshot('load', true) }
  // console 由 CDP 的 Runtime.consoleAPICalled / exceptionThrown / Log.entryAdded 统一捕获，
  // 不在注入脚本里重复包装，避免同一条日志出现两次。
  window.__ckRecorderReady = true
})()
`

/**
 * 创建并开始一次录制会话。
 * options: { url, executablePath, headless, maskSensitive, inlineMedia, snapshotFull,
 *            excludePatterns, maxBytes, viewport, debugPort, onEvent }
 * 返回 session 对象：{ id, status, stop(), snapshot() }。
 */
export async function startSession(options) {
  const opts = options || {}
  const startedAt = Date.now()
  const browser = await launchBrowser({
    executablePath: opts.executablePath,
    headless: opts.headless,
    // 持久化 user dir：传值时用它并结束不删除；空则临时隔离目录。
    userDataDir: opts.userDataDir || ''
  })
  const tracker = new NetworkTracker()
  // 边录边落盘：快照 HTML 与网络 body 在事件到达时就写进临时 journal，
  // 停止只做一次汇总，不再逐个向 CDP 回取响应体（旧实现长录制会卡几十秒）。
  const live = createLiveStore()
  const bodies = new Map()       // rec.requestId -> Network.getResponseBody 原始结果
  const bodyFailures = new Map() // rec.requestId -> 失败原因（显式标注未捕获）

  const state = {
    id: 'rec-' + startedAt.toString(36) + '-' + Math.random().toString(36).slice(2, 7),
    status: 'running', startedAt,
    actions: [], domChanges: [], snapshotCount: 0, console: [], requests: new Map(),
    screencastCount: 0,
    rawRequestIds: [], pageUrl: normalizeTargetUrl(opts.url), navigations: [],
    targets: new Map(), primaryTargetId: '',
    // 最近一个「可能触发页面导航」的 action：点击后等 loadEventFired 回填真实耗时。
    pendingNavAction: null,
    // 每个 target 最近一次 load 完成时刻（相对 recordStart），供 action 耗时兜底。
    lastLoadT: new Map()
  }
  let primaryClient = null
  let browserEvents = null
  let targetTimer = null
  // 事件时间基准：浏览器启动/附着完成前的冷启动耗时不计入录制时间轴。
  // 工作电脑上冷启动可达数十秒，若用 startedAt 会让所有 action 显示成 60s/70s/80s。
  // 在 discoverTargets 成功后设为 Date.now()，未设置前暂用 startedAt。
  let recordStart = startedAt
  const screencastLastT = new Map() // targetId -> 上一帧落盘时刻（ms，相对 recordStart）
  const tabUrl = (targetId) => {
    const t = state.targets.get(targetId)
    return t ? t.url : ''
  }
  function recordNavigation(targetId, url) {
    if (!url || url === 'about:blank') return
    // Target 事件与 Page.frameNavigated 可能报同一导航，短窗内去重。
    const now = Date.now() - recordStart
    if (state.navigations.some((n) => n.targetId === targetId && n.url === url && now - n.t < 1200)) return
    state.navigations.push({ url, targetId, tabUrl: url, t: now })
  }

  /**
   * 结算 pendingNavAction 的耗时：优先用「点击之后第一次 load 完成」的时刻，
   * 与 playwright 的 action 耗时（点击 → 页面加载完成）语义一致。
   * endT 不传时用最后 load 时刻兜底。无导航的点击 endT 来自下一个 action 时刻。
   */
  function settlePendingNav(endT) {
    const action = state.pendingNavAction
    if (!action || action.durationMs > 0) return
    const loadT = state.lastLoadT.get(action.targetId)
    const finishT = loadT != null && loadT > action.firstT ? loadT : endT
    if (finishT != null && finishT > action.firstT) {
      action.durationMs = Math.max(0, Math.round(finishT - action.firstT))
    }
    state.pendingNavAction = null
  }

  /**
   * 请求完成时立刻取 body 并落盘，不等停止。
   * CDP 只保留最近若干响应体，停止时再回取会大面积失败且串行很慢；
   * 这里对每个 finished 请求只取一次，结果进 journal，导出端直接复用。
   */
  async function prefetchBody(rec) {
    if (!rec || rec.bodyCaptureStarted) return
    rec.bodyCaptureStarted = true
    const key = rec.requestId
    try {
      const owner = rec.client || primaryClient
      const raw = await owner.send('Network.getResponseBody', { requestId: rec.rawRequestId || rec.requestId })
      bodies.set(key, raw)
      live.append('body', { key, raw })
    } catch (e) {
      const reason = String((e && e.message) || 'unknown')
      bodyFailures.set(key, reason)
      live.append('bodyError', { key, reason })
    }
  }

  /** 给每个页面 target 挂同一套事件，所有标签页合并进一条时间轴。 */
  function wirePageClient(client, targetId) {
    const meta = { client, targetId }
    // 官方 viewer 时间轴缩略图的数据源。CDP 每帧都要求 ACK，否则后续帧停止推送；
    // 节流只影响落盘，ACK 必须逐帧回复。总帧数设上限，防止长录制把单 HTML 撑爆。
    client.on('Page.screencastFrame', (p) => {
      if (!p) return
      if (p.sessionId != null) client.send('Page.screencastFrameAck', { sessionId: p.sessionId }).catch(() => {})
      const t = Date.now() - recordStart
      const lastT = screencastLastT.get(targetId)
      if (lastT != null && t - lastT < SCREENCAST_MIN_INTERVAL_MS) return
      if (state.screencastCount >= SCREENCAST_MAX_FRAMES || !p.data) return
      screencastLastT.set(targetId, t)
      state.screencastCount++
      const md = p.metadata || {}
      live.append('screencast', {
        t,
        targetId,
        data: p.data,
        width: Number(p.deviceWidth || md.deviceWidth) || 0,
        height: Number(p.deviceHeight || md.deviceHeight) || 0,
        wallTime: startedAt + t
      })
    })
    client.on('Runtime.bindingCalled', (p) => {
      if (p.name !== '__ckRecorderPush') return
      try {
        const msg = JSON.parse(p.payload)
        const item = Object.assign({
          t: Date.now() - recordStart, targetId, tabUrl: tabUrl(targetId)
        }, msg.data)
        item.targetId = targetId
        item.tabUrl = tabUrl(targetId)
        if (msg.type === 'action') {
          // t 是「时刻」（距录制开始），durationMs 才是「本次操作耗时」。
          // 与 playwright 对齐：点击类操作的耗时 = 从点击发起，到该次操作引发的页面加载完成（load）。
          // 先把点击挂到 pendingNavAction，load 到达时回填 durationMs；无导航的点击在下一个
          // action / stop 时用「最后 load 时刻」或下一个操作时刻兜底结算，绝不长期挂起。
          item.firstT = item.t
          item.durationMs = 0
          // 真人逐字符输入会触发多次 input（2 / 22 / 220 / 2206 / 22066）。
          // 连续同一 target + 同一 path 的 input 合并为一条，value 取最终值；
          // 相邻 1500ms 内才合并，避免把两次独立输入并到一起。
          const prev = state.actions[state.actions.length - 1]
          if (item.kind === 'input' && prev && prev.kind === 'input' &&
              prev.path === item.path && prev.targetId === item.targetId &&
              item.t - prev.t <= 1500) {
            prev.value = item.value
            prev.durationMs = Math.max(0, item.t - (prev.firstT != null ? prev.firstT : prev.t))
            prev.t = item.t          // 用最后一次输入时刻，贴合 DOM 快照
            prev.inputs = (prev.inputs || 1) + 1
          } else if (!(item.kind === 'change' && prev && prev.kind === 'input' &&
                       prev.path === item.path && prev.targetId === item.targetId &&
                       String(prev.value) === String(item.value) && item.t - prev.t <= 1500)) {
            // change 紧随 input 且同值：input 已代表最终值，不再重复记一条。
            state.actions.push(item)
            if (item.kind === 'click' || item.kind === 'submit' || item.kind === 'change') {
              // 新操作到来时先结算上一个仍未完成的导航点击，避免耗时串到别的操作上。
              settlePendingNav(item.t)
              state.pendingNavAction = item
            }
          } else {
            // 被合并掉的 change 仍应计入输入耗时，否则输入时长被少算。
            prev.durationMs = Math.max(prev.durationMs || 0, item.t - (prev.firstT != null ? prev.firstT : prev.t))
          }
        }
        else if (msg.type === 'dom') state.domChanges.push(item)
        else if (msg.type === 'console') state.console.push(item)
        else if (msg.type === 'snapshot') {
          // item.t 用到达时间覆盖，保证与操作/网络/console 同一时间轴
          item.t = Date.now() - recordStart
          // 完整 HTML 只写 journal，不在内存留第二份；快照上限仍用于状态栏提示。
          live.append('snapshot', item)
          state.snapshotCount++
          if (state.snapshotCount > MAX_SNAPSHOTS) state.snapshotCount = MAX_SNAPSHOTS
        }
        if (opts.onEvent) opts.onEvent(msg.type, item)
      } catch (e) { /* 坏 payload 忽略，不吞没有效事件 */ }
    })

    client.on('Network.requestWillBeSent', (p) => {
      tracker.onRequestWillBeSent(p, meta)
      state.rawRequestIds.push(requestKey(targetId, p && p.requestId))
    })
    client.on('Network.requestWillBeSentExtraInfo', (p) => tracker.onExtraInfo(p, meta))
    client.on('Network.responseReceivedExtraInfo', (p) => tracker.onExtraInfo(p, meta))
    client.on('Network.responseReceived', (p) => tracker.onResponseReceived(p, meta))
    client.on('Network.loadingFinished', (p) => {
      tracker.onLoadingFinished(p, meta)
      const rec = tracker.records.get(requestKey(targetId, p && p.requestId))
      if (rec) prefetchBody(rec).catch(() => {})
    })
    client.on('Network.loadingFailed', (p) => tracker.onLoadingFailed(p, meta))

    // console：Runtime 与 Log 双通道，避免漏网络错误 / 安全警告；按开关脱敏
    const logConsole = (level, text) => {
      state.console.push({
        t: Date.now() - recordStart, level,
        text: maskConsoleText(text, !!opts.maskSensitive), targetId, tabUrl: tabUrl(targetId)
      })
    }
    client.on('Runtime.consoleAPICalled', (p) => {
      if (!p) return
      const text = (p.args || []).map((a) => a.value !== undefined ? String(a.value) : (a.description || a.type)).join(' ')
      logConsole(p.type || 'log', text)
    })
    client.on('Runtime.exceptionThrown', (p) => {
      logConsole('error', (p && p.exceptionDetails && p.exceptionDetails.text) || 'exception')
    })
    client.on('Log.entryAdded', (p) => {
      const e = p && p.entry
      if (!e) return
      logConsole(e.level || 'log', e.text || '')
    })

    // 页面加载完成：记录时刻供 action 耗时回填（点击 → load 完成）。
    // 注入脚本的 load 快照走 binding 到达时间与这里一致，同一条时间轴。
    client.on('Page.loadEventFired', () => {
      const t = Date.now() - recordStart
      state.lastLoadT.set(targetId, t)
      // 导航完成即主动补采首屏：页面 load 监听器可能注册晚于本次事件，
      // 靠它自己会漏掉起始页这一帧（录制开头 15 秒空白）。去重交给 captureSnapshot。
      client.send('Runtime.evaluate', {
        expression: 'location.href !== "about:blank" && window.__ckRecorderFirstFrame && window.__ckRecorderFirstFrame()'
      }).catch(() => {})
      if (state.pendingNavAction && state.pendingNavAction.targetId === targetId) {
        state.pendingNavAction.durationMs = Math.max(0, Math.round(t - state.pendingNavAction.firstT))
        state.pendingNavAction = null
      }
    })

    client.on('Page.frameNavigated', (p) => {
      if (p && p.frame && p.frame.parentId) return // 只注主框架，子框架显式不承诺
      const url = (p && p.frame && p.frame.url) || ''
      if (url && url !== 'about:blank') {
        const rec = state.targets.get(targetId)
        if (rec) rec.url = url
        // 主标签地址作为导出 base；新标签页地址进 navigations / 每条事件的 tabUrl。
        if (targetId === state.primaryTargetId) state.pageUrl = url
        recordNavigation(targetId, url)
      }
      inject(client).catch(() => {})
    })
  }

  // 请求过滤：CDP 用 Network.setBlockedURLs（支持 * 通配），对每个页面 target 生效。
  // 规则在会话开始时解析一次；无规则时显式下发空数组，避免沿用上一次的拦截设置。
  const blockedUrls = toCdpBlockedUrls(parseBlockRules(opts.blockPatterns))

  async function enableDomains(client) {
    await client.send('Page.enable')
    await client.send('Runtime.enable')
    await client.send('Network.enable')
    if (blockedUrls.length) {
      try { await client.send('Network.setBlockedURLs', { urls: blockedUrls }) } catch (e) { /* 拦截失败不影响录制 */ }
    }
    await client.send('Log.enable')
    await client.send('Runtime.addBinding', { name: '__ckRecorderPush' })
    // 时间轴快照帧：只在内容变化时由 CDP 推送，默认关；这里显式开启并限尺寸。
    try {
      await client.send('Page.startScreencast', {
        format: 'jpeg', quality: SCREENCAST_QUALITY,
        maxWidth: SCREENCAST_MAX_WIDTH, maxHeight: SCREENCAST_MAX_HEIGHT,
        everyNthFrame: 2
      })
    } catch (e) { /* 某些 target 不支持截屏时不影响其余采集 */ }
  }

  async function inject(client) {
    await client.send('Page.addScriptToEvaluateOnNewDocument', { source: INJECT_SCRIPT })
    await client.send('Runtime.evaluate', { expression: INJECT_SCRIPT, includeCommandLineAPI: false })
    // 脚本可能晚于页面 load 才注入，此时 load 监听永远不会再触发、init 也早已错过。
    // 主动补采一帧起始画面，保证时间轴 0 秒起就有内容（captureSnapshot 内部按 HTML 去重）。
    try {
      await client.send('Runtime.evaluate', {
        expression: 'location.href !== "about:blank" && window.__ckRecorderFirstFrame && window.__ckRecorderFirstFrame()'
      })
    } catch (e) { /* 页面可能正在导航，忽略；loadEventFired 后会再补一次 */ }
  }

  function isRecordableTarget(target) {
    const url = String((target && target.url) || '')
    // 浏览器自身页面与扩展页不属于用户操作对象，不接入时间轴。
    return !/^(?:edge|chrome|devtools):/i.test(url) && !/^chrome-extension:/i.test(url)
  }

  async function attachTarget(target) {
    if (!target || !target.webSocketDebuggerUrl || state.targets.has(target.id)) return
    const client = new CdpClient(target.webSocketDebuggerUrl)
    state.targets.set(target.id, { client, url: target.url || '', primary: false })
    try {
      await client.connect()
      wirePageClient(client, target.id)
      await enableDomains(client)
      await inject(client)
      if (target.webSocketDebuggerUrl === browser.wsUrl) {
        primaryClient = client
        state.primaryTargetId = target.id
        state.targets.get(target.id).primary = true
        if (target.url && target.url !== 'about:blank') state.pageUrl = target.url
      } else if (target.url && target.url !== 'about:blank') {
        // 新标签页打开时即登记导航；后续该页内导航由 Page.frameNavigated 继续追加。
        recordNavigation(target.id, target.url)
      }
    } catch (e) {
      state.targets.delete(target.id)
      client.close()
      throw e
    }
  }

  /** 发现 target=_blank / window.open 打开的新标签页；定时轮询是浏览器事件之外的兜底。 */
  async function discoverTargets() {
    try {
      const res = await fetch('http://127.0.0.1:' + browser.port + '/json/list')
      if (!res.ok) return
      const list = await res.json()
      const pages = list.filter((t) => t.type === 'page' && t.webSocketDebuggerUrl && isRecordableTarget(t))
      const seen = new Set()
      for (const t of pages) {
        seen.add(t.id)
        const known = state.targets.get(t.id)
        if (!known) await attachTarget(t)
        else if (t.url && t.url !== known.url) {
          known.url = t.url
          recordNavigation(t.id, t.url)
        }
      }
      for (const [id, rec] of [...state.targets]) {
        if (id !== state.primaryTargetId && !seen.has(id)) {
          try { rec.client.close() } catch (e) {}
          state.targets.delete(id)
        }
      }
    } catch (e) { /* 发现失败不影响已附着标签页继续录制 */ }
  }

  async function watchTargets() {
    if (!browser.browserWsUrl) return
    browserEvents = new CdpClient(browser.browserWsUrl)
    await browserEvents.connect()
    await browserEvents.send('Target.setDiscoverTargets', { discover: true })
    browserEvents.on('Target.targetCreated', (p) => {
      if (p && p.targetInfo && p.targetInfo.type === 'page' && isRecordableTarget(p.targetInfo)) {
        discoverTargets().catch(() => {})
      }
    })
    browserEvents.on('Target.targetDestroyed', (p) => {
      const rec = p && state.targets.get(p.targetId)
      if (!rec || rec.primary) return
      try { rec.client.close() } catch (e) {}
      state.targets.delete(p.targetId)
    })
    browserEvents.on('Target.targetInfoChanged', (p) => {
      const info = p && p.targetInfo
      if (!info) return
      const rec = state.targets.get(info.targetId)
      if (rec && info.url) {
        rec.url = info.url
        recordNavigation(info.targetId, info.url)
      } else if (info.type === 'page' && isRecordableTarget(info)) {
        discoverTargets().catch(() => {})
      }
    })
  }

  function closeAll() {
    if (targetTimer) { clearInterval(targetTimer); targetTimer = null }
    for (const rec of state.targets.values()) {
      try { rec.client.close() } catch (e) {}
    }
    state.targets.clear()
    try { browserEvents && browserEvents.close() } catch (e) {}
    try { browser.close() } catch (e) {}
  }

  try {
    await watchTargets()
    await discoverTargets()
    if (!primaryClient) throw new Error('浏览器已启动但无法附着主标签页')
    // 浏览器已就绪、即将导航起始页：此刻才是真正的录制起点，排除前面的冷启动耗时。
    recordStart = Date.now()
    targetTimer = setInterval(() => { discoverTargets().catch(() => {}) }, 150)
    if (state.pageUrl !== 'about:blank') {
      await primaryClient.send('Page.navigate', { url: state.pageUrl })
    }
  } catch (e) {
    closeAll()
    throw e
  }

  /** 生成最终导出数据（含对账标注、内联资源映射 _resourcesContent）。 */
  async function buildExport() {
    const base = state.pageUrl && state.pageUrl !== 'about:blank' ? state.pageUrl : 'http://localhost/'
    const mask = !!opts.maskSensitive
    const inlineOn = opts.inlineMedia !== false
    // 视频/音频类媒体默认不内联：体积大，内联会显著撑大单文件；需显式开启。
    const inlineVideoOn = opts.inlineVideo === true
    // 完整快照默认开启：不按体积截断 DOM；关闭时保留旧的 3MB 保护。
    const snapshotFull = opts.snapshotFull !== false
    const snapshotMaxBytes = snapshotFull ? SNAPSHOT_MAX_BYTES : SNAPSHOT_FALLBACK_MAX_BYTES
    const maxBytes = Number(opts.maxBytes) > 0 ? Number(opts.maxBytes) : 2 * 1024 * 1024
    const records = tracker.snapshot()
    const journal = live.read()
    const snapEvents = journal.events.filter((e) => e.type === 'snapshot').map((e) => e.payload)
    // screencast 帧已在录制中逐帧写 journal：官方 Trace Viewer 的 filmstrip 直接读这些图片。
    const screencast = journal.events.filter((e) => e.type === 'screencast').map((e) => e.payload)
      .sort((a, b) => (Number(a.t) || 0) - (Number(b.t) || 0))
    const requests = []
    const resourceList = []
    // 每条请求只取一次 body：文本（JSON 展示）+ 原始 CDP 结果（base64 内联）共用。
    // 正常情况下 body 已在 loadingFinished 时落盘，这里只读 Map，不再串行回取。
    const rawByRequest = new Map()

    for (const rec of records) {
      let rawResult = bodies.get(rec.requestId)
      let failure = bodyFailures.get(rec.requestId)
      // 收尾窗口：刚完成但 prefetch 尚未回写的请求，兜底取一次；失败显式标注。
      if (!rawResult && !failure && rec.finished && !rec.failed) {
        try {
          const owner = rec.client || primaryClient
          rawResult = await owner.send('Network.getResponseBody', { requestId: rec.rawRequestId || rec.requestId })
          bodies.set(rec.requestId, rawResult)
          live.append('body', { key: rec.requestId, raw: rawResult })
        } catch (e) {
          failure = String((e && e.message) || 'unknown')
          bodyFailures.set(rec.requestId, failure)
          live.append('bodyError', { key: rec.requestId, reason: failure })
        }
      }
      let body = ''
      if (rawResult) {
        rawByRequest.set(rec.requestId, rawResult)
        body = decodeResponseBody(rawResult)
      }
      if (failure) {
        rec.unreachable = true
        rec.reason = 'body 获取失败：' + failure
      }
      const url = absolutizeUrl(rec.url, base)
      // 回放不执行脚本/不解码图片，超大文本与二进制响应体只留预览，避免单 HTML 膨胀；
      // 内联资源仍从 rawByRequest 取完整 base64，快照渲染保真不受影响。
      const slim = slimResponseBody(maskBody(body, mask), rec.mimeType)
      requests.push({
        requestId: rec.requestId,
        targetId: rec.targetId || 'main', tabUrl: tabUrl(rec.targetId) || rec.documentURL || '',
        t: rec.t ? rec.t - startedAt : 0,
        url, method: rec.method, status: rec.status,
        mimeType: rec.mimeType,
        requestHeaders: maskHeaders(Object.assign({}, rec.headers, rec.extra && rec.extra.headers), mask),
        responseHeaders: maskHeaders(rec.responseHeaders || {}, mask),
        requestBody: maskBody(rec.postData || '', mask),
        responseBody: slim.body,
        bodyTruncated: slim.bodyTruncated,
        bodyNote: slim.bodyNote || (body ? '' : '响应体为空或录制时未捕获'),
        redirects: rec.redirects || [],
        timing: rec.timing || null,
        encodedDataLength: rec.encodedDataLength || 0,
        initiator: rec.initiator || null,
        documentURL: rec.documentURL || '',
        fromCache: !!(rec.fromDiskCache || rec.fromPrefetchCache),
        unreachable: !!rec.unreachable,
        reason: rec.reason || ''
      })
      if (isInlineableResource(url, rec.mimeType) || /css|stylesheet/i.test(rec.mimeType || '') ||
          /\.(png|jpe?g|gif|webp|svg|woff2?|ttf|otf|css)(\?|$)/i.test(url)) {
        const rawSize = rawResult && rawResult.body ? String(rawResult.body).length : 0
        resourceList.push({ url, size: rawSize, mimeType: rec.mimeType || '', requestId: rec.requestId })
      }
    }

    const plan = planResources(resourceList, {
      inline: inlineOn, inlineVideo: inlineVideoOn, exclude: opts.excludePatterns || [], maxBytes
    })
    for (const skip of plan.skipped) {
      requests.push(unreachableRecord('res-' + skip.url, skip.url, skip.reason))
    }

    // 构建内联映射。CSS 始终内联（DOM 渲染保真需要），图片/字体/媒体按 plan.inline 决定。
    const inlineSet = new Set(plan.inline)
    const resourceMap = {} // url -> data URI（给 img src 替换）
    const cssMap = {}       // url -> CSS 占位标记（<link> 转 <style>；正文只留占位，CSS 存一份）
    const cssContent = {}   // 占位标记 -> CSS 文本（回放端渲染时还原）
    const excludedSet = new Set(plan.external)
    for (const r of resourceList) {
      const isCss = /css/i.test(r.mimeType) || /\.css(\?|$)/i.test(r.url)
      // CSS 不受 inline 开关影响；其它资源必须在内联名单里。
      if (!isCss && !inlineSet.has(r.url)) continue
      if (excludedSet.has(r.url) && !isCss) continue
      const rawResult = rawByRequest.get(r.requestId)
      if (!rawResult) continue
      if (isCss) {
        // 同一份 CSS 逐帧内联会让单文件膨胀（百度录制 1.4MB/帧 × 117 帧）。
        // 这里只写占位标记，真实 CSS 单独存一份，回放端渲染时还原。
        const key = '__CK_CSS_' + Object.keys(cssContent).length + '__'
        cssContent[key] = absolutizeCssUrls(decodeResponseBody(rawResult), r.url)
        cssMap[r.url] = key
      }
      else {
        const uri = toDataUri(rawResult, r.mimeType)
        if (uri) resourceMap[r.url] = uri
      }
    }

    // 快照后处理：绝对化 URL → 注入内联 CSS → 体积保护。
    // 图片/字体不再逐帧写 data URI：同一批资源在 100+ 帧里重复内联会把单文件撑到几百 MB。
    // 快照只保留绝对 URL，回放端用 _resources 按需还原（画面不变，体积降到一份资源）。
    // 正文来自边录边写的 journal，不在内存里保存第二份完整 HTML。
    const snapshots = snapEvents.slice(-MAX_SNAPSHOTS).map((s) => {
      let html = absolutizeHtmlUrls(s.html || '', s.url || base)
      html = inlineStylesheets(html, cssMap)
      const guarded = guardHtmlSize(html, snapshotMaxBytes)
      return {
        t: s.t, url: s.url || '', targetId: s.targetId || 'main', tabUrl: s.tabUrl || s.url || '',
        kind: s.kind || 'auto', html: guarded.html,
        truncated: guarded.truncated, stylesDropped: guarded.stylesDropped || 0,
        hiddenBlocksDropped: guarded.hiddenBlocksDropped || 0
      }
    })

    const reconciliation = reconcileEvents(state.rawRequestIds, requests)
    const data = {
      version: 1,
      meta: {
        id: state.id, url: state.pageUrl, startedAt,
        durationMs: Date.now() - recordStart,
        masked: mask, inlineMedia: inlineOn, inlineVideo: inlineVideoOn, snapshotFull,
        // journal 坏行不静默吞：显式带出，回放端会在诊断区显示。
        journalErrors: journal.errors,
        pages: [...new Set(state.navigations.map((n) => n.url).filter((u) => u && u !== 'about:blank'))]
      },
      actions: state.actions,
      domChanges: state.domChanges,
      snapshots,
      screencast,
      navigations: state.navigations,
      console: state.console,
      // CDP 的 wallTime 是 epoch 毫秒，必须换成相对录制开始的时刻，
      // 否则时间轴/「截至当前」过滤会把所有网络事件判到时间轴之外。
      // durationMs 取 requestWillBeSent → loadingFinished/Failed 的真实单次耗时，
      // 拿不到结束事件时才退回响应头区间（CDP timing 单位为秒）。
      network: requests.map((r) => {
        const rawT = Number(r.t) || 0
        const relT = rawT > 1e12 ? Math.max(0, Math.round(rawT - recordStart)) : Math.max(0, Math.round(rawT))
        const endAt = r.finishedAt != null ? r.finishedAt : (r.failedAt != null ? r.failedAt : null)
        const durationMs = endAt != null && rawT > 1e12
          ? Math.max(0, Math.round(endAt - rawT))
          : (r.timing && r.timing.sendEnd != null && r.timing.receiveHeadersEnd != null
            ? Math.max(0, Math.round((r.timing.receiveHeadersEnd - r.timing.sendEnd) * 1000)) : 0)
        return Object.assign({}, r, {
          t: relT, type: networkType(r), durationMs, size: r.encodedDataLength || 0
        })
      }),
      reconciliation,
      resources: { inline: plan.inline, external: plan.external, skipped: plan.skipped },
      _resourcesContent: resourceMap,
      _cssContent: cssContent
    }
    return data
  }

  return {
    id: state.id,
    get status() { return state.status },
    snapshot: () => ({
      id: state.id, status: state.status,
      actions: state.actions.length, console: state.console.length,
      snapshots: state.snapshotCount,
      requests: state.rawRequestIds.length, tabs: state.targets.size, browserPort: browser.port,
      persistent: browser.ownsUserDataDir === false,
      userDataDir: browser.ownsUserDataDir === false ? String(browser.userDataDir || '') : '',
      blockRules: blockedUrls.length
    }),
    buildExport,
    /**
     * 录制中导航到新网址（免网址启动后使用）。主框架外的子框架导航不处理。
     */
    async navigate(url) {
      if (state.status !== 'running') throw new Error('会话未在录制中')
      const target = normalizeTargetUrl(url)
      await primaryClient.send('Page.navigate', { url: target })
      // 导航记录统一由 Page.frameNavigated 事件写入，此处不重复 push。
      return { url: target, navigations: state.navigations.length }
    },
    async stop() {
      if (state.status !== 'running') return null
      state.status = 'stopping'
      // 收尾前结算仍未完成的导航点击，避免耗时挂起记成 0。
      settlePendingNav(Date.now() - recordStart)
      // 停录前主动补采一帧：兜住「最后一个操作后立刻停止」——事件采集虽即时，
      // 但用户操作与停止可能落在同一批事件里。补采与上一帧一致时 captureSnapshot 内部去重。
      for (const rec of state.targets.values()) {
        try {
          await rec.client.send('Runtime.evaluate', {
            expression: 'window.__ckRecorderSnap && window.__ckRecorderSnap("final")'
          })
        } catch (e) { /* 页面可能已关闭，忽略 */ }
      }
      // 等 binding 回传到达（通常几毫秒，留足窗口；不是定时采样，只是一次收尾等待）。
      await new Promise((r) => setTimeout(r, 120))
      let data
      try { data = await buildExport() }
      finally { live.dispose() }
      state.status = 'stopped'
      closeAll()
      return data
    },
    async abort() {
      state.status = 'aborted'
      live.dispose()
      closeAll()
    }
  }
}
