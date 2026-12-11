// server/recorder/exportHtml.js — 生成自包含的单文件回放 HTML
//
// 回放器为纯静态：数据以 JSON 内联，DOM 快照用 iframe（srcdoc）渲染。
// sandbox 用 allow-same-origin allow-scripts（对齐 Playwright Trace Viewer）：录制端已剔除
// 站点 <script> 与 on* 事件属性，放行脚本只为让 autofocus 等页面行为正常呈现、避免浏览器
// 刷屏报 blocked script/autofocus；快照内资源已全部内联为 data URI，不会重发真实请求。
// 该组合会有一条 Chrome info 级告警（iframe can escape sandbox），官方 viewer 同样存在，
// 不影响只读展示，故与官方保持一致。
// UI 参考 Playwright Trace Viewer：时间轴 + 操作列表 + DOM 渲染 + DevTools 式底部面板。

import { createHash } from 'node:crypto'
import {
  decodeHtmlEntities, escapeHtmlAttribute, extractCommonStyles, filterNetworkRecords, formatDuration,
  hideUncapturedStyle, inlineResourceUrls, networkType, prepareSnapshotForReplay,
  stripNonRenderingBlocks,
  stripStylesForReplay, repairTruncatedSnapshot, slimResponseBody
} from './transform.js'

/** HTML 转义，防止录制数据里的脚本破坏单文件结构。 */
export function esc(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;')
}

/** JSON 安全内联：转义 </script 与 U+2028/2029。 */
export function inlineJson(data) {
  return JSON.stringify(data)
    .replace(/</g, '\\u003c').replace(/>/g, '\\u003e')
    .replace(/\u2028/g, '\\u2028').replace(/\u2029/g, '\\u2029')
}

/**
 * 把一条网络记录转成可直接粘贴的 curl 命令（JMeter/终端刚需）。
 * 用 shell 单引号包裹 token，内部的单引号按 '\\'' 转义，避免 header/body 里的引号破坏命令。
 * 纯函数、无外部依赖：既在单测里直接调用，也通过 helperSource 注入回放器内联脚本。
 */
export function buildCurlCommand(r) {
  var record = r || {}
  function q(v) { return "'" + String(v == null ? '' : v).replace(/'/g, "'\\''") + "'" }
  var lines = ['curl -X ' + (record.method || 'GET') + ' ' + q(record.url || '')]
  var headers = record.requestHeaders || {}
  Object.keys(headers).forEach(function (k) { lines.push('  -H ' + q(k + ': ' + headers[k])) })
  if (record.requestBody) lines.push('  --data-raw ' + q(record.requestBody))
  return lines.join(' \\\n')
}

/**
 * 由录制的 network + meta 组装 HAR 1.2，可被 Charles/Postman/JMeter 直接导入。
 * 时间轴以 meta.startedAt（epoch 毫秒）+ 每条 r.t（相对录制开始毫秒）还原 startedDateTime。
 * 请求被脱敏/瘦身后的结果即 HAR 内容——这是 trace 没有的差异化导出能力。
 */
export function buildHar(network, meta) {
  var list = Array.isArray(network) ? network : []
  var m = meta || {}
  var base = Number(m.startedAt) || Date.now()
  function iso(ms) { try { return new Date(ms).toISOString() } catch (e) { return new Date().toISOString() } }
  function toHeaders(obj) { return Object.keys(obj || {}).map(function (k) { return { name: k, value: String(obj[k]) } }) }
  function queryOf(url) {
    var out = [], s = String(url || ''), i = s.indexOf('?')
    if (i < 0) return out
    s = s.slice(i + 1).split('#')[0]
    s.split('&').forEach(function (p) {
      if (!p) return
      var j = p.indexOf('='), k = j < 0 ? p : p.slice(0, j), v = j < 0 ? '' : p.slice(j + 1)
      try { k = decodeURIComponent(k); v = decodeURIComponent(v) } catch (e) {}
      out.push({ name: k, value: v })
    })
    return out
  }
  var entries = list.map(function (r) {
    r = r || {}
    var t = r.timing || {}
    function ms(n) { return typeof n === 'number' && isFinite(n) ? Math.max(0, Math.round(n * 1000)) : -1 }
    var dns = ms(t.domainLookupEnd - t.domainLookupStart)
    var connect = ms(t.connectEnd - t.connectStart)
    var ssl = ms(t.sslEnd - t.sslStart)
    var send = ms(t.sendEnd - t.sendStart)
    var wait = ms(t.receiveHeadersEnd - t.sendEnd)
    var reqBody = r.requestBody == null ? '' : String(r.requestBody)
    var resBody = r.responseBody == null ? '' : String(r.responseBody)
    var size = Number(r.size || r.encodedDataLength) || 0
    var req = {
      method: r.method || 'GET', url: r.url || '', httpVersion: 'HTTP/1.1',
      headers: toHeaders(r.requestHeaders), queryString: queryOf(r.url), cookies: [],
      headersSize: -1, bodySize: reqBody ? reqBody.length : 0
    }
    if (reqBody) req.postData = { mimeType: (r.requestHeaders || {})['content-type'] || 'application/octet-stream', text: reqBody }
    return {
      pageref: 'page_1',
      startedDateTime: iso(base + (Number(r.t) || 0)),
      time: Math.max(0, Number(r.durationMs) || (wait > 0 ? wait : 0)),
      request: req,
      response: {
        status: Number(r.status) || 0, statusText: '', httpVersion: 'HTTP/1.1',
        headers: toHeaders(r.responseHeaders), cookies: [],
        content: { size: size, mimeType: r.mimeType || '', text: resBody },
        redirectURL: '', headersSize: -1, bodySize: size
      },
      cache: {},
      timings: { blocked: -1, dns: dns, connect: connect, ssl: ssl, send: send, wait: wait, receive: -1 },
      serverIPAddress: '', connection: ''
    }
  })
  return {
    log: {
      version: '1.2',
      creator: { name: 'checkin-web recorder', version: '1.0' },
      browser: { name: 'Chromium (CDP)', version: '' },
      pages: [{ startedDateTime: iso(base), id: 'page_1', title: m.url || '', pageTimings: {} }],
      entries: entries
    }
  }
}

/**
 * DOM 快照按内容去重：长录制中大量帧 HTML 完全相同（输入只改 property 不改 attribute），
 * 旧版每帧重复存一份，36MB 文件里九成是冗余。这里只保留一份正文，其余帧存短引用。
 */
export function dedupeSnapshots(snapshots) {
  const store = {}
  const list = (snapshots || []).map((s) => {
    const html = String((s && s.html) || '')
    if (!html) return s
    const key = createHash('sha1').update(html).digest('hex').slice(0, 20)
    // 所有帧（含首帧）都只存短引用，正文一律进 htmlStore；首帧若留完整 html 会与 store 重复一份。
    if (!store[key]) store[key] = html
    return Object.assign({}, s, { html: '', htmlRef: key })
  })
  return { snapshots: list, htmlStore: store }
}

/**
 * 骨架指纹：只取「标签序列 + 可见文本」，忽略属性、内联样式、script / style / textarea
 * 正文与 HTML 注释。动态页面每帧都带随机 token、时间戳、渲染成本、展开态 class，
 * 字节级几乎全不同（百度录制 101 帧无一相同），但用户看到的结构与文字高度重复。
 * 指纹相同即视为同一骨架，可共用一份正文；保留 url 维度避免跨页误并。
 */
export function skeletonFingerprint(html, url) {
  const stripped = String(html || '')
    .replace(/<(script|style|textarea)\b[^>]*>[\s\S]*?<\/\1\s*>/gi, '')
    .replace(/<!--[\s\S]*?-->/g, '')
  if (!stripped) return ''
  const core = stripped.replace(/<[^>]*>/g, (tag) => {
    const m = /^<\s*(\/?)\s*([a-zA-Z0-9]+)/.exec(tag)
    return m ? ' ' + (m[1] ? '/' : '') + m[2].toLowerCase() + ' ' : ' '
  }).replace(/&nbsp;/g, ' ').replace(/\s+/g, ' ').trim()
    .replace(/\bhead \/head\b/g, '')  // 只含被剥离样式/脚本的空 head 不算结构差异
    .replace(/\s+/g, ' ').trim()
  if (!core) return ''
  const norm = core.replace(/\b\d{4,}\b/g, '#N').replace(/\b[0-9a-f]{10,}\b/gi, '#H')
  return String(url || '') + '\u0000' + norm
}

/**
 * 骨架级近似帧折叠：同指纹（标签序列 + 可见文本一致）的帧共用一份完整正文。
 * 保留每帧自身的 t/url/kind 与统计，折叠帧正文指向基准帧的 htmlRef 并显式标注，
 * 不删事件、不伪造内容。
 * @param protect 索引集合（Set<number>）：这些帧保留独立正文，不折叠进别的帧。
 *   用于保住点击/输入操作的前后帧，回放的 Before/After 仍能对比出真实变化。
 * @returns {{ snapshots: Array, folded: number }}
 */
export function foldSimilarSnapshots(snapshots, protect) {
  const excluded = protect instanceof Set ? protect : null
  const byFingerprint = new Map()
  let folded = 0
  const list = (snapshots || []).map((s, i) => {
    const html = String((s && s.html) || '')
    if (!html || (excluded && excluded.has(i))) return s
    const page = String(s.url || '') + '|' + String(s.tabUrl || '')
    const key0 = skeletonFingerprint(html, page)
    if (!key0) return s
    const hit = byFingerprint.get(key0)
    if (hit) {
      folded++
      return Object.assign({}, s, { html: '', htmlRef: hit, foldedFrom: true })
    }
    const key = createHash('sha1').update(html).digest('hex').slice(0, 20)
    byFingerprint.set(key0, key)
    return s
  })
  return { snapshots: list, folded }
}

/** 把与 UI 共用的纯函数源码嵌入回放器，保证过滤逻辑与单测同源。 */
function helperSource() {
  return [networkType, filterNetworkRecords, stripStylesForReplay, formatDuration, hideUncapturedStyle,
    decodeHtmlEntities, escapeHtmlAttribute, inlineResourceUrls, buildCurlCommand, buildHar]
    .map((fn) => fn.toString()).join('\n')
}

/**
 * 生成回放 HTML 字符串。
 * data 为会话 buildExport() 的结果（已剔除 _resourcesContent）；
 * resourcesContent 为 url -> data URI 映射（供响应预览与资源面板使用）。
 */
export function buildReplayHtml(data, resourcesContent, cssContent) {
  const base = (data && data.meta && data.meta.url) || ''
  // 旧导出文件里已有完整响应体；重生成时同样瘦身，避免历史文件继续膨胀。
  const slimNetwork = (data && data.network || []).map((r) => {
    if (!r || !r.responseBody) return r
    const slim = slimResponseBody(r.responseBody, r.mimeType)
    return Object.assign({}, r, { responseBody: slim.body, bodyTruncated: slim.bodyTruncated, bodyNote: slim.bodyNote || r.bodyNote || '' })
  })
  const clean = Object.assign({}, data, {
    network: slimNetwork,
    snapshots: (data && data.snapshots || []).map((s) => {
      // 旧版按字节截断的快照可能停在未闭合 RAWTEXT 元素里；先补全再注入兜底样式，
      // 保住已录 DOM 与站点 CSS，默认按原样式渲染（纯文本仅作切换备用）。
      const fixed = repairTruncatedSnapshot(s.html)
      // 死重量剥离必须在 prepareSnapshotForReplay 之前：隐藏 textarea 与注释不会渲染，
      // 也不该进入 htmlStore / CSS 抽取；计数写回快照，回放端显式提示。
      const slim = stripNonRenderingBlocks(fixed.html)
      return Object.assign({}, s, {
        html: prepareSnapshotForReplay(slim.html, s.url || base),
        repairedTags: fixed.repairedTags || [],
        hiddenBlocksDropped: (Number(s.hiddenBlocksDropped) || 0) + slim.hiddenBlocksDropped,
        commentsDropped: slim.commentsDropped
      })
    })
  })
  // 跨帧相同的内联 <style> 只留一份（站点 CSS 通常在每帧重复几十万字符），再折叠/去重。
  const styles = extractCommonStyles(clean.snapshots)
  // 操作帧（及其相邻帧）保留独立正文：回放点某条 action 要看 Before/After 对比，
  // 若这两帧被折叠成同一骨架，输入前后的差异就看不见了。按 action 时刻就近取帧。
  const protect = new Set()
  const actions = (clean.actions || [])
  if (actions.length) {
    const times = clean.snapshots.map((s) => Number(s.t) || 0)
    actions.forEach((a) => {
      const at = Number(a && a.t)
      if (!isFinite(at)) return
      let best = -1, bestD = Infinity
      for (let i = 0; i < times.length; i++) {
        const d = Math.abs(times[i] - at)
        if (d < bestD) { bestD = d; best = i }
      }
      if (best < 0) return
      protect.add(best)
      if (best > 0) protect.add(best - 1)
      if (best < times.length - 1) protect.add(best + 1)
    })
  }
  const folded = foldSimilarSnapshots(styles.snapshots, protect)
  const deduped = dedupeSnapshots(folded.snapshots)
  const mergedCss = Object.assign({}, cssContent || {}, styles.cssStore)
  const payload = inlineJson(Object.assign({}, clean, {
    snapshots: deduped.snapshots,
    _html: deduped.htmlStore,
    _resources: resourcesContent || {},
    _css: mergedCss,
    meta: Object.assign({}, clean.meta, { foldedSnapshots: folded.folded })
  }))
  const helpers = helperSource()
  return `<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>录制回放 · ${esc(data.meta && data.meta.url)}</title>
<style>:root{--bg:#fff;--panel:#f3f3f3;--panel2:#e8e8e8;--fg:#333;--muted:#616161;--line:#e0e0e0;--line2:#cecece;--accent:#006ab1;--ok:#16825d;--warn:#bf8803;--err:#e51400;--link:#006ab1;--btn:#007acc;--btnHover:#0062a3;--sel:#e4e6f1;--selFg:#333;--input:#fff;--frameBg:#f3f3f3;--stageBg:#fff;--shadow:0 1px 4px rgba(0,0,0,.14);--filmBg:#fff;--cursor:#0060c0}
:root.dark-mode{--bg:#1e1e1e;--panel:#252526;--panel2:#2d2d2d;--fg:#ccc;--muted:#9d9d9d;--line:#3c3c3c;--line2:#454545;--accent:#3794ff;--ok:#73c991;--warn:#cca700;--err:#f14c4c;--link:#3794ff;--btn:#0e639c;--btnHover:#1177bb;--sel:#04395e;--selFg:#fff;--input:#3c3c3c;--frameBg:#2d2d2d;--stageBg:#1e1e1e;--shadow:0 1px 6px rgba(0,0,0,.5);--filmBg:#252526;--cursor:#4da3ff}
*{box-sizing:border-box}
html,body{height:100%}
body{margin:0;background:var(--bg);color:var(--fg);font:13px/1.4 system-ui,-apple-system,"Segoe UI","PingFang SC",sans-serif;-webkit-font-smoothing:antialiased;overflow:hidden}
button,input,select{font:inherit;color:inherit}
button{background:var(--panel);border:1px solid var(--line2);border-radius:2px;padding:3px 9px;cursor:pointer}
button:hover{background:var(--panel2)}
button:focus-visible,input:focus-visible,select:focus-visible{outline:1px solid var(--accent);outline-offset:1px}
button.on{background:var(--btn);border-color:var(--btn);color:#fff}
button.on:hover{background:var(--btnHover)}
input[type=search],select{background:var(--input);border:1px solid var(--line2);border-radius:2px;padding:3px 7px;min-height:24px}
input[type=search]{min-width:190px}
select{max-width:140px}
a{color:var(--link)}
.app{display:flex;flex-direction:column;height:100vh;min-width:900px}
.bar{display:flex;align-items:center;gap:6px;padding:5px 10px;background:var(--panel);border-bottom:1px solid var(--line);flex:none;min-height:34px}
.bar .logo{display:inline-flex;align-items:center;gap:5px;font-size:12px;font-weight:600;color:var(--fg);margin-right:4px;white-space:nowrap}
.bar .logo i{width:13px;height:13px;border-radius:3px;background:#4b8bbe;display:inline-block;position:relative}
.bar .logo i:after{content:"";position:absolute;left:4px;top:3px;border-left:5px solid #fff;border-top:3.5px solid transparent;border-bottom:3.5px solid transparent}
.bar .u{flex:1;color:var(--muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:12px}
.badge{font-size:11px;padding:1px 7px;border-radius:9px;background:var(--panel2);color:var(--muted);white-space:nowrap}
.bar button{padding:2px 8px;font-size:11px;min-height:23px}
.tl{padding:5px 10px 4px;background:var(--bg);border-bottom:1px solid var(--line);flex:none}
.tl-h{display:flex;align-items:center;gap:6px;margin-bottom:3px;font-size:11px;color:var(--muted)}
.tl-h b{color:var(--fg);font-weight:600}.tl-h button{padding:1px 7px;font-size:11px;min-height:20px}
.tl-h .tip{margin-left:auto;opacity:.8}
.filmstrip{display:flex;align-items:flex-end;gap:5px;height:52px;padding:3px 2px;overflow-x:auto;overflow-y:hidden;background:var(--panel);border:1px solid var(--line);border-radius:2px}
.film{position:relative;flex:none;width:80px;height:44px;background:#fff;border:1px solid var(--line2);border-radius:2px;overflow:hidden;cursor:pointer}
.film .film-ph{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;color:#94a3b8;font:10px/1.4 monospace;background:repeating-linear-gradient(45deg,#fafafa,#fafafa 8px,#f0f0f0 8px,#f0f0f0 16px)}
.film iframe{width:1024px;height:640px;border:0;transform:scale(.066);transform-origin:top left;display:block;pointer-events:none;position:relative}
.film time{position:absolute;left:0;right:0;bottom:0;padding:1px 0;background:rgba(51,51,51,.85);color:#fff;font:9px/1.3 monospace;text-align:center}
.film:hover{border-color:var(--accent)}.film.on{border-color:var(--accent);box-shadow:0 0 0 1px var(--accent)}
.snap-preview{position:fixed;z-index:45;display:none;width:264px;background:var(--panel);border:1px solid var(--accent);border-radius:3px;box-shadow:var(--shadow);pointer-events:none;overflow:hidden}
.snap-preview.show{display:block}
.snap-preview .h{padding:3px 7px;background:var(--panel2);color:var(--muted);font:11px/1.5 monospace;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.snap-preview .b{height:166px;background:#fff;overflow:hidden}
.snap-preview iframe{width:1024px;height:640px;border:0;transform:scale(.25);transform-origin:top left;display:block}
.readview{max-width:960px;margin:0 auto;padding:20px 24px;background:#fff;color:#111;font:15px/1.75 system-ui,"PingFang SC",sans-serif;white-space:pre-wrap;word-break:break-word}
.ticks{display:flex;justify-content:space-between;color:var(--muted);font-size:10px;font-family:monospace}
.lanes{position:relative;border:1px solid var(--line);border-radius:2px;background:var(--bg);overflow:hidden;cursor:crosshair;user-select:none}
.lane{position:relative;height:22px;border-bottom:1px solid var(--line)}
.lane:last-of-type{border-bottom:none}
.lane .lab{position:absolute;left:5px;top:4px;font-size:9px;color:var(--muted);opacity:.85;pointer-events:none;z-index:2}
.ev{position:absolute;top:3px;height:15px;line-height:14px;border-radius:2px;font-size:9px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;padding:0 5px;cursor:pointer;min-width:3px;z-index:1}
.ev:hover{filter:brightness(1.08)}
.ev-act{background:#cfe2f3;color:#0b4f8a;border:1px solid #9ec2e6}
.ev-snap{background:#d18616;color:#fff;min-width:4px;padding:0 3px}
.ev-den{top:auto;bottom:0;background:#1a85ff;border-radius:2px 2px 0 0;min-width:2px;padding:0;opacity:.75}
.ev-den.con{background:#b180d7}
.tl-cursor{position:absolute;top:0;bottom:0;width:2px;background:var(--cursor);box-shadow:none;pointer-events:none;z-index:4}
.tl-sel{position:absolute;top:0;bottom:0;border-left:1px solid rgba(0,96,192,.5);border-right:1px solid rgba(0,96,192,.5);background:rgba(0,96,192,.07);pointer-events:none;z-index:3}
.grid{flex:1;display:grid;grid-template-columns:256px minmax(0,1fr);grid-template-rows:minmax(160px,1fr) 6px var(--bottom-h,250px);min-height:0}
.grid.hide-acts{grid-template-columns:0 minmax(0,1fr)}
.grid.hide-bottom{grid-template-rows:minmax(160px,1fr) 0 0}
.grid.hide-acts .acts,.grid.hide-bottom .bottom,.grid.hide-bottom .splitter{display:none}
.acts{grid-column:1;grid-row:1/4;border-right:1px solid var(--line);display:flex;flex-direction:column;min-height:0;background:var(--bg)}
.splitter{grid-column:2;grid-row:2;background:var(--panel);cursor:row-resize;position:relative;border-top:1px solid var(--line);border-bottom:1px solid var(--line)}
.splitter:after{content:"";position:absolute;left:50%;top:2px;width:36px;height:2px;margin-left:-18px;background:var(--line2);border-radius:2px}
.splitter:hover:after{background:var(--accent)}
.acts-h{display:flex;align-items:center;gap:6px;padding:5px 8px;color:var(--muted);font-size:11px;border-bottom:1px solid var(--line);background:var(--panel)}
.acts-h .at{color:var(--fg);font-weight:600;border-bottom:2px solid var(--accent);padding-bottom:2px}
.acts-h .filter{margin-left:auto;width:100%;margin-top:4px}
.acts-list{overflow:auto;flex:1}
.act{padding:4px 8px;cursor:pointer;font-size:12px;border-bottom:1px solid var(--line);white-space:nowrap}
.act .a1{display:flex;align-items:center;gap:6px}
.act .a1 .k{color:var(--fg);font-weight:600;overflow:hidden;text-overflow:ellipsis}
.act .a1 time{margin-left:auto;color:var(--muted);font-family:monospace;font-size:11px;flex:none}
.act .a2{color:var(--muted);font-size:11px;overflow:hidden;text-overflow:ellipsis;padding-left:2px}
.act.on{background:var(--sel);color:var(--selFg)}
.act.on .a1 .k,.act.on .a2,.act.on .a1 time{color:var(--selFg)}
.stage{grid-column:2;grid-row:1;display:flex;flex-direction:column;min-width:0;min-height:0;background:var(--bg)}
/* 渲染区顶部对齐 Playwright Trace Viewer：靶心 Pick locator + Action/Before/After 三 tab */
.snap-tabs{display:flex;align-items:center;gap:2px;padding:0 8px;background:var(--panel);border-bottom:1px solid var(--line);min-height:32px;flex:none}
.snap-tabs .t{flex:1;color:var(--fg);font-size:12px;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;padding-left:6px}
.snap-tabs #frameKind{color:var(--muted);font-size:11px}
.pick-btn{border:1px solid var(--line2);background:var(--bg);border-radius:3px;width:24px;height:24px;padding:0;font-size:15px;line-height:1;display:inline-flex;align-items:center;justify-content:center;margin-right:6px}
.stab{border:none;border-bottom:2px solid transparent;background:none;color:var(--muted);padding:6px 12px;border-radius:0;font-size:12px;min-height:31px}
.stab:hover{background:var(--panel2)}
.stab.on{color:var(--fg);border-bottom-color:var(--accent);font-weight:600}
.locator-tip{position:fixed;right:16px;top:86px;z-index:46;display:none;max-width:360px;padding:6px 10px;background:var(--panel);border:1px solid var(--accent);border-radius:3px;box-shadow:var(--shadow);color:var(--fg);font:12px/1.5 monospace;word-break:break-all}
.locator-tip.show{display:block}
body.inspecting .viewport iframe{cursor:crosshair}
.stage-h{display:flex;align-items:center;gap:6px;padding:4px 8px;background:var(--panel);border-bottom:1px solid var(--line);font-size:11px;color:var(--muted);min-height:28px}
.stage-h .t{flex:1;color:var(--fg);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.stage-h button{padding:2px 8px;font-size:11px;min-height:21px}
.viewport{flex:1;min-height:0;overflow:auto;background:var(--bg);position:relative;padding:12px}
.snap-scale{transform-origin:top left}
/* 双缓冲：新帧在隐藏层先加载完，再淡入盖掉旧层，避免切帧时 iframe 重建的白屏闪烁（贴近官方 viewer 平滑过渡）。 */
.snap-stack{position:relative;min-height:940px}
.snap-stack>.snap-layer{position:absolute;top:0;left:0;opacity:1;transition:opacity .14s ease}
.snap-stack>.snap-layer.hidden{opacity:0}
.browser-frame{width:max-content;max-width:none;background:var(--frameBg);border:1px solid var(--line2);border-radius:6px;box-shadow:var(--shadow);overflow:hidden}
.browser-frame .bf-h{display:flex;align-items:center;gap:6px;height:30px;padding:0 9px;background:var(--frameBg);border-bottom:1px solid var(--line)}
.browser-frame .dots{display:flex;gap:5px;flex:none}
.browser-frame .dots i{width:9px;height:9px;border-radius:50%;display:block}
.browser-frame .dots i:nth-child(1){background:#ff5f57}.browser-frame .dots i:nth-child(2){background:#febc2e}.browser-frame .dots i:nth-child(3){background:#28c840}
.browser-frame .bf-url{flex:1;max-width:640px;margin:0 auto;background:var(--input);border:1px solid var(--line);border-radius:3px;color:var(--muted);font:11px/20px monospace;padding:0 8px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;text-align:center}
.browser-frame iframe{border:0;display:block;background:#fff}
.viewport iframe{border:0;display:block;background:#fff}
.htmlview,.resourceview{margin:0;padding:12px;background:var(--bg);color:var(--fg);font:12px/1.6 monospace;white-space:pre-wrap;word-break:break-all}
.resourceview{white-space:normal}
.res-row{padding:5px 8px;border-bottom:1px solid var(--line)}.res-row b{color:var(--accent)}
.no-snap{color:var(--muted);padding:24px;text-align:center;font-size:12px;background:var(--bg);height:100%}
.trunc-banner{background:#fff7ed;color:#9a3412;padding:7px 12px;border-bottom:1px solid #fed7aa;font-size:12px;line-height:1.5}
.bottom{grid-column:2;grid-row:3;display:flex;flex-direction:column;min-height:0;background:var(--bg);border-top:1px solid var(--line)}
.tabs{display:flex;align-items:center;gap:0;padding:0 8px;border-bottom:1px solid var(--line);min-height:30px;flex:none}
.tab{border:none;border-bottom:2px solid transparent;background:none;color:var(--muted);padding:6px 10px;border-radius:0}
.tab:hover{background:var(--panel)}
.tab.on{background:none;color:var(--fg);border-bottom-color:var(--accent)}
.tab b{font-weight:400;color:var(--muted);font-size:10px;margin-left:4px}
.filters{display:flex;align-items:center;gap:6px;padding:5px 8px;border-bottom:1px solid var(--line);flex-wrap:wrap;min-height:33px}
.filters label{color:var(--muted);font-size:11px}
.info{color:var(--muted);font-size:11px;margin-left:auto;font-family:monospace}
.panelbody{display:flex;flex:1;min-height:0}
.tablewrap{flex:1;min-width:0;overflow:auto;background:var(--bg)}
.vsplit{width:5px;flex:none;background:var(--panel);cursor:col-resize;position:relative;display:none;border-left:1px solid var(--line)}
.vsplit.show{display:block}
.vsplit:hover{background:var(--panel2)}
.vsplit:after{content:"";position:absolute;left:1px;top:50%;width:2px;height:36px;margin-top:-18px;background:var(--line2);border-radius:2px}
.detail{width:var(--detail-w,420px);flex:none;border-left:1px solid var(--line);background:var(--bg);display:none;flex-direction:column;min-height:0}
.detail.show{display:flex}
.detail-h{display:flex;align-items:center;gap:6px;padding:5px 8px;border-bottom:1px solid var(--line)}
.detail-h .u{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--muted);font-size:11px}
.detail-tabs{display:flex;gap:0;padding:0 8px;border-bottom:1px solid var(--line)}
.dtab{border:none;border-bottom:2px solid transparent;background:none;color:var(--muted);padding:4px 8px;font-size:11px;border-radius:0}.dtab.on{color:var(--fg);border-bottom-color:var(--accent)}
.detail-body{flex:1;overflow:auto;padding:8px;font:12px/1.7 monospace}
pre{margin:0;white-space:pre-wrap;word-break:break-all}
.hint{color:var(--muted);padding:6px 0;font-size:11px}
.row{display:grid;align-items:center;gap:8px;padding:4px 10px;border-bottom:1px solid var(--line);font-family:monospace;font-size:12px;min-height:27px;user-select:text}
.row:hover{background:var(--panel)}.row.sel{background:var(--accent);color:#fff}.row.click{cursor:pointer}
.row .cell{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.bad{color:var(--err)}.good{color:var(--ok)}.warn{color:var(--warn)}.dim{color:var(--muted)}
.netrow{grid-template-columns:minmax(360px,1.6fr) 68px 72px 100px 80px 76px;min-width:900px}
.conrow{grid-template-columns:66px minmax(0,1fr)}
.domrow{grid-template-columns:66px 90px minmax(0,1fr) 80px}
.auditrow{grid-template-columns:90px minmax(0,1fr) 80px}
.kv{display:grid;grid-template-columns:110px minmax(0,1fr);gap:5px;padding:2px 0;border-bottom:1px solid var(--line)}
.kv .k{color:var(--muted)}.kv .v{word-break:break-all}
table{border-collapse:collapse;width:100%}th,td{text-align:left;padding:3px 6px;border-bottom:1px solid var(--line);vertical-align:top}th{color:var(--muted);font-weight:400}
.thumb{max-width:100%;max-height:180px;border:1px solid var(--line);border-radius:2px;background:#fff}
.snap-modal{position:fixed;inset:18px;z-index:50;display:none;flex-direction:column;background:var(--bg);border:1px solid var(--line2);border-radius:4px;box-shadow:0 18px 60px rgba(0,0,0,.35);overflow:hidden}
.snap-modal.show{display:flex}
.snap-modal-h{display:flex;align-items:center;gap:8px;padding:6px 10px;background:var(--panel);border-bottom:1px solid var(--line)}
.snap-modal-h .t{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--muted);font-size:12px}
.snap-modal-b{flex:1;min-height:0;background:var(--bg);overflow:auto}
.snap-modal-b iframe{border:0;width:100%;height:100%;background:#fff;display:block}
.snap-modal-b pre{margin:0;padding:14px;background:var(--bg);color:var(--fg);white-space:pre-wrap;word-break:break-all}
/* 沉浸模式：只留渲染舞台 + 一个悬浮播放按钮，其余全部隐藏。 */
body.immersive .bar,body.immersive .tl,body.immersive .acts,body.immersive .bottom,
body.immersive .splitter,body.immersive .stage-h,body.immersive .snap-preview{display:none!important}
body.immersive .grid{display:block;height:100vh}
body.immersive .stage{height:100vh;border:0!important}
body.immersive .viewport{height:100vh}
.immersive-ctl{position:fixed;right:18px;bottom:18px;z-index:60;display:none;gap:6px;align-items:center;
padding:6px 8px;background:rgba(30,30,30,.82);border-radius:22px;box-shadow:0 2px 12px rgba(0,0,0,.3)}
body.immersive .immersive-ctl{display:flex}
.immersive-ctl button{min-width:38px;min-height:34px;border-radius:18px;font-size:15px;color:#fff;background:#0e639c;border:1px solid #1177bb}
.immersive-ctl button:hover{background:#1177bb}
.immersive-ctl #iPlay{min-width:96px}
.immersive-ctl #iExit{background:transparent;border-color:#888}
.immersive-hint{position:fixed;left:50%;bottom:22px;transform:translateX(-50%);z-index:59;display:none;
color:var(--muted);font-size:11px;background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:3px 12px}
body.immersive .immersive-hint{display:block}</style></head><body>
<div class="app">
<div class="bar"><span class="logo"><i></i>Trace Viewer</span><span class="u" id="url"></span><span class="badge" id="snapBadge"></span><span class="badge" id="maskBadge"></span><button id="toggleActs" title="显示/隐藏操作列表">☰</button><button id="toggleBottom" title="显示/隐藏底部面板">▤</button><button id="openBrowser" title="在新浏览器窗口打开当前帧快照（完整页面）">↗ 浏览器</button><button id="openSnap" title="放大查看当前快照">⤢ 放大</button><button id="prevFrame" title="上一帧">◀</button><button id="play" title="播放/暂停">▶</button><button id="nextFrame" title="下一帧">▶|</button><button id="playSpeed" title="播放倍速">1×</button><button id="themeToggle" title="切换浅色/深色主题">◐</button><button id="immersive" title="沉浸模式：最大化渲染区，只留播放按钮（Esc 退出）">⛶</button></div>
<div class="tl"><div class="tl-h"><b>时间轴</b><span id="tlRange"></span><button id="tlZoomOut" title="缩小时间轴">−</button><button id="tlZoomIn" title="放大时间轴">＋</button><button id="tlFit">全览</button><span class="tip">悬停时间轴看快照 · 滚轮缩放 · 拖动平移 · 点击空白定位 · 点击事件跳转</span></div><div class="filmstrip" id="filmstrip"></div><div class="ticks" id="ticksTop"></div><div class="lanes" id="lanes"></div><div class="ticks" id="ticksBottom"></div></div>
<div class="grid">
<aside class="acts"><div class="acts-h"><span class="at">Actions</span><span>Metadata</span><input id="actFilter" class="filter" type="search" placeholder="Filter actions"></div><div class="acts-list" id="acts"></div></aside>
<section class="stage"><div class="snap-tabs"><button id="pickLocator" class="pick-btn" title="Pick locator：点选元素查看其定位路径">◎</button><button class="stab" data-st="action" title="动作发生瞬间的快照">Action</button><button class="stab" data-st="before" title="动作发生前的快照">Before</button><button class="stab on" data-st="after" title="动作发生后的快照">After</button><span class="t" id="frameTitle"></span><span id="frameKind"></span></div><div class="stage-h"><button data-v="render" class="on">渲染</button><button data-v="text">可读视图</button><button data-v="html">HTML</button><button data-v="resources">资源</button><button id="plainToggle" title="切换：去站点样式只保留正文，用于样式撑破布局时">纯文本兜底</button><button id="hideUncaptured" title="隐藏未捕获内容：iframe / object / embed 占位及残留标签，再点恢复显示">隐藏未捕获</button><button id="copySnap">复制 HTML</button><button id="zoomOut">−</button><button id="zoomFit">适应</button><button id="zoomIn">＋</button></div><div class="viewport" id="viewport"></div></section>
<div class="splitter" id="splitter" title="拖拽调整面板高度"></div>
<section class="bottom"><div class="tabs"><button class="tab" data-p="console">Console <b id="consoleCount">0</b></button><button class="tab on" data-p="network">Network <b id="networkCount">0</b></button><button class="tab" data-p="dom">Call <b id="domCount">0</b></button><button class="tab" data-p="resources">Attachments <b id="resCount">0</b></button><button class="tab" data-p="audit">Errors <b id="auditCount">0</b></button></div>
<div class="filters"><input id="q" type="search" placeholder="搜索 URL / 状态 / 文本 / Header / Body"><select id="timeMode" title="时间过滤"><option value="window">当前 ±1s</option><option value="upto">截至当前</option><option value="all">全部</option></select><select id="methodFilter" class="net-only" title="Method"><option value="">全部 Method</option></select><select id="statusFilter" class="net-only" title="Status"><option value="">全部状态</option><option value="2xx">2xx</option><option value="3xx">3xx</option><option value="4xx">4xx</option><option value="5xx">5xx</option><option value="0">未捕获/0</option></select><select id="typeFilter" class="net-only" title="Type"><option value="">全部类型</option></select><label class="net-only"><input id="unreachableOnly" type="checkbox"> 仅未捕获</label><select id="levelFilter" class="con-only" title="Level"><option value="">全部级别</option><option value="error">error</option><option value="warn">warn</option><option value="log">log</option><option value="info">info</option></select><button id="copyRows" title="复制当前过滤结果为 TSV">复制列表</button><button id="exportHar" class="net-only" title="导出全部网络请求为 HAR 1.2（Charles / Postman / JMeter 可导入）">导出 HAR</button><span class="info" id="resultInfo"></span></div>
<div class="panelbody"><div class="tablewrap" id="tablewrap"></div><div class="vsplit" id="vsplit" title="拖拽调整详情面板宽度，双击复位"></div><div class="detail" id="detail"><div class="detail-h"><span class="u" id="detailUrl"></span><button id="copyCurl" title="复制为 curl 命令（可粘贴到终端 / JMeter）">复制 curl</button><button id="openNet">查看响应全文</button><button id="copyNet">复制响应</button><button id="closeDetail">关闭</button></div><div class="detail-tabs"><button class="dtab on" data-d="overview">概览</button><button class="dtab" data-d="headers">Headers</button><button class="dtab" data-d="payload">Payload</button><button class="dtab" data-d="response">Response</button><button class="dtab" data-d="timing">Timing</button></div><div class="detail-body" id="detailBody"></div></div></div>
</section>
</div>
<div class="immersive-ctl" id="iCtl"><button id="iPlay" title="播放/暂停">▶ 播放</button><button id="iExit" title="退出沉浸（Esc）">✕</button></div>
<div class="immersive-hint" id="iHint">空格 播放/暂停 · ← → 翻帧 · Esc 退出沉浸</div>
<div class="snap-modal" id="snapModal"><div class="snap-modal-h"><span class="t" id="modalTitle"></span><button id="modalCopy">复制内容</button><button id="modalClose">关闭</button></div><div class="snap-modal-b" id="modalBody"></div></div>
<div class="snap-preview" id="snapPreview"><div class="h" id="previewLabel"></div><div class="b" id="previewBody"></div></div>
<div class="locator-tip" id="locatorTip"></div>
</div>
<script id="trace" type="application/json">${payload}</script>
<script>
(function(){
var D=JSON.parse(document.getElementById('trace').textContent)
var $=function(id){return document.getElementById(id)}
var acts=D.actions||[],htmlStore=D._html||{}
// 导出端把重复帧抽成 htmlRef，回放时还原为完整 HTML；缺引用时显式留空，不静默造内容。
var snaps=(D.snapshots||[]).map(function(s){return Object.assign({},s,{html:s&&s.htmlRef?(htmlStore[s.htmlRef]||''):(s&&s.html||'')})})
var cons=D.console||[],net=D.network||[]
// 采集脚本上报的是 {t,changes:[{type,target,added,removed}]}；旧回放器按平铺行读，
// DOM 面板因此永远空白。兼容两种结构：有 changes 就展开，没有就原样保留。
var doms=(D.domChanges||[]).reduce(function(acc,ev){
if(!ev)return acc
var t=Number(ev.t)||0
if(ev.changes&&ev.changes.length){ev.changes.forEach(function(c){acc.push({t:t,type:c.type||'',target:c.target||'',added:c.added||0,removed:c.removed||0})})}
else acc.push(ev)
return acc
},[])
var res=D.resources||{}
var resMap=D._resources||{},cssMap=D._css||{},audit=D.reconciliation||{}
var meta=D.meta||{},maxT=Math.max(1,meta.durationMs||1)
var KIND={click:'点击',input:'输入',change:'选择',submit:'提交'}
// 对齐 Playwright Trace Viewer：渲染区 Action/Before/After 三 tab，同一时刻只渲染一帧。
// snapTab 记当前 tab；actionFrames 为选中 action 的三帧（真实采集帧，不伪造）。
var curFrame=-1,cursorT=0,selectedAction=-1,currentPane='network',viewMode='render'
var snapTab='after',actionFrames=null
var timeMode='all',q='',methodFilter='',statusFilter='',typeFilter='',levelFilter='',unreachableOnly=false
var selectedNet=null,detailTab='overview',zoom=1,playTimer=null,plainMode=false,hideUncaptured=false
var lastRenderedHtml='',lastRenderedFrame=-1,previewIdx=-1
${helpers}

$('url').textContent=(meta.url||'')+' · '+formatDuration(meta.durationMs||0)
$('maskBadge').textContent=meta.masked?'已脱敏':'原始'
$('snapBadge').textContent=snaps.length+' 帧快照'+(meta.foldedSnapshots?'（'+meta.foldedSnapshots+' 帧近似共用）':'')
$('consoleCount').textContent=cons.length
$('networkCount').textContent=net.length
$('domCount').textContent=doms.length
$('resCount').textContent=(res.inline||[]).length+(res.external||[]).length+(res.skipped||[]).length
$('auditCount').textContent=(audit.missing||[]).length+(res.skipped||[]).length+net.filter(function(r){return r.unreachable}).length+(meta.journalErrors||[]).length

// ── 时间轴：分层概览（网络/Console 密度、操作、快照），支持滚轮缩放与拖拽平移 ──
var lanes=$('lanes'),top=$('ticksTop'),bottom=$('ticksBottom'),cursor=null
var viewStart=0,viewEnd=maxT
function tspan(){return Math.max(1,viewEnd-viewStart)}
function clampView(){
var s=tspan()
if(viewStart<0){viewStart=0;viewEnd=Math.min(maxT,s)}
if(viewEnd>maxT){viewEnd=maxT;viewStart=Math.max(0,maxT-s)}
if(viewEnd<=viewStart)viewEnd=Math.min(maxT,viewStart+1)
}
function pct(t){return Math.max(-2,Math.min(102,((t||0)-viewStart)/tspan()*100))}
function fmtTick(t){return formatDuration(t)}
function renderTicks(){
top.innerHTML='';bottom.innerHTML=''
for(var i=0;i<=5;i++){var v=fmtTick(viewStart+tspan()*i/5);top.insertAdjacentHTML('beforeend','<span>'+v+'</span>');bottom.insertAdjacentHTML('beforeend','<span>'+v+'</span>')}
$('tlRange').textContent=formatDuration(viewStart)+'–'+formatDuration(viewEnd)+' / '+formatDuration(maxT)
}
function densityBars(list,cls){
var n=80,buckets=[];for(var i=0;i<n;i++)buckets.push(0)
;(list||[]).forEach(function(x){var t=Number(x&&x.t)||0;var k=Math.floor((t-viewStart)/tspan()*n);if(k>=0&&k<n)buckets[k]++})
var max=1;buckets.forEach(function(v){if(v>max)max=v})
var out=''
for(var j=0;j<n;j++){if(!buckets[j])continue;var h=Math.max(4,Math.round(buckets[j]/max*18));out+='<span class="ev ev-den '+cls+'" style="left:'+(j/n*100)+'%;width:'+(100/n)+'%;height:'+h+'px" title="'+cls+' '+buckets[j]+' 条 · '+fmtTick(viewStart+j/n*tspan())+'"></span>'}
return out
}
function renderLanes(){
lanes.innerHTML=''
var d=document.createElement('div');d.className='lane'
d.innerHTML='<span class="lab">网络 / Console</span>'+densityBars(net,'net')+densityBars(cons,'con');lanes.appendChild(d)
var a=document.createElement('div');a.className='lane'
var h='<span class="lab">操作</span>'
acts.forEach(function(x,i){var t=Number(x.t)||0;if(t<viewStart-tspan()*0.06||t>viewEnd+tspan()*0.06)return;var label=(KIND[x.kind]||x.kind||'操作')+' '+(shortPath(x.path)||'');h+='<span class="ev ev-act" data-a="'+i+'" style="left:'+pct(t)+'%" title="'+esc(fmtTick(t)+' '+label)+'">'+esc(label)+'</span>'})
a.innerHTML=h;lanes.appendChild(a)
var g=document.createElement('div');g.className='lane'
h='<span class="lab">快照</span>'
snaps.forEach(function(x,i){var t=Number(x.t)||0;if(t<viewStart-tspan()*0.06||t>viewEnd+tspan()*0.06)return;h+='<span class="ev ev-snap" data-s="'+i+'" style="left:'+pct(t)+'%" title="快照 '+(i+1)+' · '+fmtTick(t)+'">◆</span>'})
g.innerHTML=h;lanes.appendChild(g)
lanes.insertAdjacentHTML('beforeend','<span class="tl-sel"></span><span class="tl-cursor"></span>')
cursor=lanes.querySelector('.tl-cursor')
lanes.querySelectorAll('.ev[data-a]').forEach(function(el){el.onclick=function(e){e.stopPropagation();var x=$('acts').querySelector('.act[data-i="'+el.getAttribute('data-a')+'"]');if(x)x.click();else selectAction(Number(el.getAttribute('data-a')))}})
lanes.querySelectorAll('.ev[data-s]').forEach(function(el){el.onclick=function(e){e.stopPropagation();selectFrame(Number(el.getAttribute('data-s')),'upto')}})
renderTicks();updateTimelineCursor()
}
function updateTimelineCursor(){
if(cursor)cursor.style.left=pct(cursorT)+'%'
var sel=lanes.querySelector('.tl-sel')
if(sel){var lo=Math.max(0,pct(cursorT-1000)),hi=Math.min(100,pct(cursorT+1000));sel.style.left=lo+'%';sel.style.width=Math.max(0,hi-lo)+'%';sel.style.display=timeMode==='window'?'':'none'}
}
function zoomTimeline(f){var mid=(viewStart+viewEnd)/2;var s=Math.max(200,Math.min(maxT,tspan()*f));viewStart=mid-s/2;viewEnd=viewStart+s;clampView();renderLanes()}
$('tlZoomIn').onclick=function(){zoomTimeline(0.6)}
$('tlZoomOut').onclick=function(){zoomTimeline(1.6)}
$('tlFit').onclick=function(){viewStart=0;viewEnd=maxT;renderLanes()}
lanes.addEventListener('wheel',function(e){
e.preventDefault()
var r=lanes.getBoundingClientRect(),f=Math.max(0,Math.min(1,(e.clientX-r.left)/r.width)),at=viewStart+f*tspan()
var s=Math.max(200,Math.min(maxT,tspan()*(e.deltaY>0?1.25:0.8)))
viewStart=at-f*s;viewEnd=viewStart+s;clampView();renderLanes()
},{passive:false})
var panning=false,panX=0,panStart=0,panEnd=0,panMoved=false
lanes.onmousedown=function(e){
if(e.target.classList.contains('ev'))return
panning=true;panMoved=false;panX=e.clientX;panStart=viewStart;panEnd=viewEnd
}
document.addEventListener('mousemove',function(e){
if(!panning)return
var dx=e.clientX-panX;if(Math.abs(dx)>3)panMoved=true
var shift=-dx/Math.max(1,lanes.clientWidth)*(panEnd-panStart)
viewStart=panStart+shift;viewEnd=panEnd+shift;clampView();renderLanes()
})
document.addEventListener('mouseup',function(e){
if(!panning)return;panning=false
if(!panMoved){var r=lanes.getBoundingClientRect(),f=Math.max(0,Math.min(1,(e.clientX-r.left)/r.width));setCursor(viewStart+f*tspan());timeMode='upto';$('timeMode').value='upto';renderBottom();updateTimelineCursor()}
})
// 悬停时间轴显示该时刻最近的快照渲染，对齐 Trace Viewer 的 Filmstrip 体验。
function showSnapPreview(idx,e){
if(idx<0||!snaps[idx]||!snaps[idx].html)return
if(previewIdx!==idx){
previewIdx=idx
var s=snaps[idx]
$('previewLabel').textContent='快照 '+(idx+1)+' / '+snaps.length+' · '+Math.round(s.t||0)+'ms · '+(s.url||'')
$('previewBody').innerHTML='<iframe sandbox="allow-same-origin allow-scripts" srcdoc="'+esc(snapshotHtml(s))+'"></iframe>'
}
var p=$('snapPreview'),r=lanes.getBoundingClientRect()
var px=e.clientX+16
if(px+264>window.innerWidth-8)px=e.clientX-280
p.style.left=Math.max(8,px)+'px'
p.style.top=Math.max(8,r.top-184)+'px'
p.classList.add('show')
}
function hideSnapPreview(){$('snapPreview').classList.remove('show');previewIdx=-1}
lanes.addEventListener('mousemove',function(e){
if(panning)return
var r=lanes.getBoundingClientRect();if(!r.width)return
var t=viewStart+Math.max(0,Math.min(1,(e.clientX-r.left)/r.width))*tspan()
var idx=closestValidFrame(t)
if(idx>=0)showSnapPreview(idx,e);else hideSnapPreview()
})
lanes.addEventListener('mouseleave',hideSnapPreview)
lanes.addEventListener('mousedown',hideSnapPreview)

// ── 操作列表 ───────────────────────────────────────────
function shortPath(p){var parts=String(p||'').split(' > ');return parts.slice(-2).join(' > ')||'—'}
function shortTab(u){var s=String(u||'');if(!s)return '';try{var x=new URL(s);return x.hostname+(x.pathname&&x.pathname!=='/'?x.pathname:'')}catch(e){return s.split('/').pop()||s}}
function renderActions(){
var f=String(($('actFilter')&&$('actFilter').value)||'').trim().toLowerCase()
var shown=acts.map(function(a,i){return{a:a,i:i}}).filter(function(x){
if(!f)return true
var k=KIND[x.a.kind]||x.a.kind||'操作'
return (k+' '+(x.a.path||'')+' '+(x.a.value||'')).toLowerCase().indexOf(f)!==-1
})
$('acts').innerHTML=shown.map(function(x){
var a=x.a,k=KIND[a.kind]||a.kind||'操作'
var tab=shortTab(a.tabUrl||'')
var val=a.value==null?'':String(a.value)
// 动作名后直接跟操作值：输入 value1 / 选择 value1 / 点击 submit 等，
// 一眼看出做了什么；目标路径退到第二行，避免长 path 把值挤掉。
var label=k+(val?' '+val.slice(0,40):'')
// 时刻与耗时分开：t 是从录制开始的累计时刻，durationMs 才是本次操作自身耗时。
var when=formatDuration(a.t||0)
var dur=a.durationMs?formatDuration(a.durationMs):'瞬时'
var full=when+'  '+label+'  '+(a.path||'')+'\\n耗时 '+dur+(tab?'\\n标签页：'+(a.tabUrl||''):'')
var target=shortPath(a.path)+(tab?'  · '+tab:'')
return '<div class="act" data-i="'+x.i+'" title="'+esc(full)+'"><div class="a1"><span class="k">'+esc(label)+'</span><time>'+esc(dur)+'</time></div><div class="a2">'+esc(target)+'</div></div>'
}).join('')||'<div class="hint" style="padding:8px">没有匹配的操作</div>'
$('acts').querySelectorAll('.act').forEach(function(el){el.onclick=function(){selectAction(Number(el.getAttribute('data-i')))}})
highlightAction()
}
renderActions()
$('actFilter').addEventListener('input',renderActions)
function highlightAction(){document.querySelectorAll('.act').forEach(function(x){x.classList.toggle('on',Number(x.getAttribute('data-i'))===selectedAction)})}
// 播放取「截至 t 的最后一帧有效快照」：录制中会产生 about:blank / 只有骨架的
// 瞬时帧，旧实现会把它渲染成中间空白页。跳过无效帧后游标仍随时间单调前进。
function frameIndexAt(t){var idx=-1;for(var i=0;i<snaps.length;i++){var st=Number(snaps[i].t)||0;if(st>t)break;if(validSnap(snaps[i]))idx=i}return idx}
function closestFrameIndex(t){if(!snaps.length)return -1;var best=0,bestD=Math.abs((snaps[0].t||0)-t);for(var i=1;i<snaps.length;i++){var d=Math.abs((snaps[i].t||0)-t);if(d<bestD){bestD=d;best=i}}return best}
// 短页面（几十字节的完整 DOM）也是有效帧；旧阈值 >200 会把它们全判无效，
// 导致 actionBeforeAfter 找不到 before/after。只要含 body 且不是空白页即可。
function validSnap(s){return !!(s&&s.html&&s.html.length>40&&/<body\\b/i.test(s.html)&&!/^about:blank/i.test(s.url||''))}
// 可见正文检测：只判断 body 里是否有非标签文本，不猜图片/Canvas 内容。
// 空白回放时给出明确原因，而不是让用户对着白屏猜「是不是没录上」。
function visibleTextOf(s){
if(!s)return ''
if(s._visibleText!=null)return s._visibleText
var h=String(s.html||''),m=/<body\\b[^>]*>([\\s\\S]*?)<\\/body\\s*>/i.exec(h)
var body=m?m[1]:h
s._visibleText=body.replace(/<[^>]+>/g,' ').replace(/&nbsp;/g,' ').replace(/\\s+/g,' ').replace(/\[Shadow DOM\]/g,' ').replace(/\[未捕获\]/g,' ').replace(/\\s+/g,' ').trim()
return s._visibleText
}
// 空壳帧：body 里有标签但没有正文/媒体。SPA 首帧常是 <div id="app"></div>，
// 默认选中它就会白屏；有正文或媒体的帧才是用户想看的画面。
function hasVisibleContent(s){
if(!s||!s.html)return false
if(s._hasContent!=null)return s._hasContent
s._hasContent=!!(visibleTextOf(s)||/<(?:img|svg|video|canvas|iframe)\\b/i.test(s.html))
return s._hasContent
}
function closestValidFrame(t){
if(!snaps.length)return -1
var best=-1,bestD=Infinity
for(var i=0;i<snaps.length;i++){
if(!validSnap(snaps[i]))continue
var d=Math.abs((snaps[i].t||0)-t)
// 同时刻的空壳帧与有内容帧：优先有内容的。时间差超过 150ms 仍以时间为准。
if(hasVisibleContent(snaps[i]))d=Math.max(0,d-150)
if(d<bestD){bestD=d;best=i}
}
return best
}
function initialFrameIndex(){
// 首帧常是 about:blank 或 SPA 未渲染的空壳；默认跳到第一帧真正有内容的快照。
// 只按时间最近会选中 <div id="app"></div> 这类空帧，用户看到的就是白屏。
for(var i=0;i<snaps.length;i++){
if(validSnap(snaps[i])&&hasVisibleContent(snaps[i]))return i
}
var idx=closestValidFrame(0)
return idx>=0?idx:(snaps.length?snaps.length-1:-1)
}
function renderFilmstrip(){
var seen={},items=[]
snaps.forEach(function(s,i){
if(!validSnap(s))return
var k=s.htmlRef||s.html.slice(0,400)
if(seen[k])return
seen[k]=1;items.push({i:i,s:s})
})
if(items.length>24)items=items.slice(0,24)
// 胶片缩略图是 1~2MB 的 srcdoc iframe：一次性给十几帧全塞满会让回放器首屏卡死。
// 先放占位，滚动到视口内再按需渲染并缓存，减少同时存在的重量级 iframe。
$('filmstrip').innerHTML=items.map(function(x){
return '<div class="film" data-f="'+x.i+'" title="'+esc('快照 '+(x.i+1)+' · '+Math.round(x.s.t||0)+'ms · '+(x.s.url||''))+'"><span class="film-ph">◆ '+Math.round(x.s.t||0)+'ms</span><time>'+Math.round(x.s.t||0)+'ms</time></div>'
}).join('')||'<div class="hint" style="padding:8px">没有可预览的 DOM 快照；正文未捕获时需重新录制。</div>'
var films=$('filmstrip').querySelectorAll('.film')
films.forEach(function(el){el.onclick=function(){selectFrame(Number(el.getAttribute('data-f')),'upto')}})
// 胶片与悬停预览、主舞台统一用完整快照（保留站点 CSS），这样时间轴上方看到的就是
// 渲染后的样子而非裸文本。体积/解码开销由「按需渲染 + 最多 MAX_FILMS 张」控制。
// 缓存键带 plainMode：切换纯文本兜底时胶片跟随重绘，避免新旧样式混在一屏。
function thumbHtml(s){
var k=(plainMode?'plain':'rich')+(hideUncaptured?'|hide':'')+'|'+(s.htmlRef||'')
if(s._thumbKey===k)return s._thumb
s._thumbKey=k;s._thumb=snapshotHtml(s)
return s._thumb
}
var paintedCount=0,MAX_FILMS=6
function paintFilm(el){
if(el.getAttribute('data-painted'))return
if(paintedCount>=MAX_FILMS)return
el.setAttribute('data-painted','1');paintedCount++
var x=items.filter(function(it){return it.i===Number(el.getAttribute('data-f'))})[0]
if(!x)return
var fr=document.createElement('iframe')
fr.setAttribute('sandbox','allow-same-origin allow-scripts');fr.setAttribute('tabindex','-1')
fr.setAttribute('srcdoc',thumbHtml(x.s))
var ph=el.querySelector('.film-ph');if(ph)ph.remove()
el.insertBefore(fr,el.firstChild)
}
if(window.IntersectionObserver){
var filmObs=new IntersectionObserver(function(entries){
// 只渲染当前可见胶片中的前几张，且总数受控；未渲染的点击时补画。
entries.forEach(function(e){if(e.isIntersecting){paintFilm(e.target);filmObs.unobserve(e.target)}})
},{root:$('filmstrip'),rootMargin:'40px'})
films.forEach(function(el){filmObs.observe(el)})
}else{Array.prototype.forEach.call(films,function(el,idx){if(idx<MAX_FILMS)paintFilm(el)})}
// 点击未渲染的胶片：先把所有已画释放回预算，再即时补画当前帧。
$('filmstrip').addEventListener('click',function(e){
var el=e.target.closest?e.target.closest('.film'):null
if(el&&!el.getAttribute('data-painted')){
// 主动点击优先：释放最远的一张已画胶片，给当前帧腾出预算。
var painted=$('filmstrip').querySelectorAll('.film[data-painted] iframe')
if(painted.length>=MAX_FILMS)painted[0].remove()
paintedCount=Math.max(0,paintedCount-1)
paintFilm(el)
}
})
highlightFilm()
}
function highlightFilm(){
$('filmstrip').querySelectorAll('.film').forEach(function(el){el.classList.toggle('on',Number(el.getAttribute('data-f'))===curFrame)})
}
// 只读文本视图：不依赖页面 CSS，旧截断帧也能看清录到了哪些正文；缺什么就显式缺什么。
function readableText(s){
var doc
try{doc=new DOMParser().parseFromString((s&&s.html)||'','text/html')}catch(e){return String((s&&s.html)||'').replace(/<[^>]+>/g,' ').replace(/\\s+/g,' ').slice(0,120000)}
var out=[],skip={SCRIPT:1,STYLE:1,TEXTAREA:1,NOSCRIPT:1,SVG:1,IFRAME:1}
function walk(n,depth){
if(!n||depth>40||out.length>8000)return
if(n.nodeType===3){var v=String(n.nodeValue||'').replace(/\\s+/g,' ').trim();if(v)out.push(v);return}
if(n.nodeType!==1)return
var tag=String(n.tagName||'').toUpperCase()
if(skip[tag])return
var st=(n.getAttribute&&n.getAttribute('style'))||''
if(/display\\s*:\\s*none|visibility\\s*:\\s*hidden/i.test(st))return
var kids=n.childNodes||[]
for(var i=0;i<kids.length;i++)walk(kids[i],depth+1)
if(/^(?:P|DIV|LI|H[1-6]|BUTTON|A|SECTION|ARTICLE|TD|TH|LABEL|TR|BR)$/.test(tag))out.push('\\n')
}
walk(doc.body||doc.documentElement,0)
var body=out.join(' ').replace(/[ \\t]+/g,' ').replace(/\\n\\s*\\n+/g,'\\n').trim().slice(0,120000)
var title=String((doc&&doc.title)||'').trim()
if(!body&&title)return '页面标题：'+title+'\\n（该帧正文未捕获：只录到样式或隐藏 CSS 文本，请重新录制）'
return body
}
// 正文缺失时，MutationObserver 至少留下了节点路径；只作结构线索，不伪造文本或样式。
function domOutline(t){
var seen={},out=[]
doms.forEach(function(d){
if(Math.abs((d.t||0)-t)>800)return
var p=String(d.target||'').trim()
if(!p||seen[p])return
seen[p]=1;out.push(p)
})
return out.slice(0,40)
}
// 隐藏未捕获内容：只在外显 HTML 的 head 里追加高优先级样式，不改原始快照和缓存。
function withUncapturedHidden(html){
if(!hideUncaptured||!html)return html
var style=hideUncapturedStyle()
if(/<\\/head\\s*>/i.test(html))return html.replace(/<\\/head\\s*>/i,style+'</head>')
if(/<head\\b[^>]*>/i.test(html))return html.replace(/<head\\b[^>]*>/i,function(t){return t+style})
if(/<html\\b[^>]*>/i.test(html))return html.replace(/<html\\b[^>]*>/i,function(t){return t+'<head>'+style+'</head>'})
return style+html
}
function snapshotHtml(s){
if(!s)return ''
// 快照只存绝对 URL，data URI 统一放 _resources：渲染这一帧时才替换，
// 同一批资源在文件里只存一份（旧实现逐帧内联把单文件撑到几百 MB）。
var html=inlineResourceUrls(s.html||'',resMap)
// CSS 占位标记 → 真实样式（每份 CSS 只在文件里存一次）。
if(Object.keys(cssMap).length){for(var ck in cssMap)if(html.indexOf(ck)>=0)html=html.split(ck).join(cssMap[ck])}
if(plainMode&&s.truncated){
if(!s._plain){
var h=stripStylesForReplay(html)
var inject='<base href="'+esc(s.url||'')+'"><style data-ck-plain="1">html,body{height:auto!important;min-height:100%!important;overflow:visible!important;visibility:visible!important;opacity:1!important}body{background:#fff!important;color:#111!important;margin:12px!important}img,svg,video,canvas{max-width:100%!important;height:auto!important}[hidden]{display:block!important}textarea{display:none!important}</style>'
if(/<head\b/i.test(h))h=h.replace(/<head\b[^>]*>/i,function(t){return t+inject})
else if(/<html\b/i.test(h))h=h.replace(/<html\b[^>]*>/i,function(t){return t+'<head>'+inject+'</head>'})
else h=inject+h
s._plain=h
}
html=s._plain
}
return withUncapturedHidden(html)
}
function setCursor(t){cursorT=t;updateTimelineCursor()}
// skipBottom：播放/拖动时跳过底部表格重排（几百行 + 大 iframe 会逐帧卡住）；
// 停在某一帧后再补一次 renderBottom，兼顾流畅与时间过滤正确。
function selectFrame(idx,mode,skipBottom){
if(!snaps.length){renderStage();renderBottom();return}
idx=Math.max(0,Math.min(snaps.length-1,idx));curFrame=idx;selectedAction=-1;actionFrames=null
setCursor(snaps[idx].t||0)
if(mode){timeMode=mode;$('timeMode').value=mode}
renderStage();highlightAction();highlightFilm()
if(!skipBottom)renderBottom()
}
function selectAction(i){
var a=acts[i];if(!a)return
// 选中 action 就进入它的三帧快照；若停在文本/HTML/资源视图，先切回渲染视图。
if(viewMode!=='render'){viewMode='render';lastRenderedHtml=''}
selectedAction=i;setCursor(a.t||0)
actionFrames=actionBeforeAfter(i)
// 三 tab 只渲染当前选中的一帧；默认跟随 snapTab（Action 为动作时刻、Before/After 为前后帧）。
curFrame=frameOfTab(actionFrames,snapTab,a.t)
if(curFrame<0)curFrame=initialFrameIndex()
timeMode='upto';$('timeMode').value='upto'
renderStage();highlightAction();highlightFilm();highlightSnapTabs();renderBottom()
}
// 按 tab 取真实采集帧：动作时刻帧优先 kind 匹配的强制帧，Before/After 为动作前后最后/最先有效帧。
// 没有 action 上下文（播放/时间轴点击）时三 tab 退化为当前帧，绝不伪造快照。
function frameOfTab(frames,tab,at){
if(!frames)return closestValidFrame(at==null?cursorT:at)
if(tab==='before')return frames.before>=0?frames.before:frames.after
if(tab==='action')return frames.action>=0?frames.action:frames.after
return frames.after>=0?frames.after:frames.before
}
function highlightSnapTabs(){
document.querySelectorAll('.stab').forEach(function(b){b.classList.toggle('on',b.getAttribute('data-st')===snapTab)})
}
function showSnapTab(tab){
snapTab=tab
if(selectedAction>=0&&actionFrames){
curFrame=frameOfTab(actionFrames,tab,acts[selectedAction]&&acts[selectedAction].t)
if(curFrame>=0){setCursor(snaps[curFrame].t||0);renderStage();highlightFilm()}
}
highlightSnapTabs();renderBottom()
}
document.querySelectorAll('.stab').forEach(function(b){b.onclick=function(){showSnapTab(b.getAttribute('data-st'))}})

// ── 快照舞台 ───────────────────────────────────────────
// 与 Playwright Trace Viewer 一样：选中 action 后给出 Before / After 两帧，
// 而不是只显示「离动作时刻最近」的一帧。before 取动作前最后一个有效快照，
// after 取动作后第一个有效快照；没有后置帧时退化为同一帧。
function actionBeforeAfter(i){
var a=acts[i];if(!a)return null
var t=Number(a.t)||0,k,st,best=-1,bestD=Infinity
// Action 帧：优先 kind 匹配的强制帧（离动作时刻最近）；缺帧时退化为最近有效帧，不伪造快照。
for(k=0;k<snaps.length;k++){
if(!validSnap(snaps[k]))continue
st=Number(snaps[k].t)||0
var d=Math.abs(st-t)
if(snaps[k].kind===a.kind&&d<bestD){bestD=d;best=k}
}
var action=best
if(action<0){
for(k=0;k<snaps.length;k++){
if(!validSnap(snaps[k]))continue
st=Number(snaps[k].t)||0
d=Math.abs(st-t)
if(d<bestD){bestD=d;best=k}
}
action=best
}
if(action<0)action=initialFrameIndex()
var at=Number(snaps[action]&&snaps[action].t)||t
// Before/After 严格以 Action 帧时刻为界：动作强制帧不能同时算作 Before 或 After，
// 否则三 tab 会指向同一帧，看起来像「切换无效」。
var before=-1,after=-1
for(k=0;k<snaps.length;k++){
if(!validSnap(snaps[k]))continue
st=Number(snaps[k].t)||0
if(st<at&&(before<0||st>=Number(snaps[before].t)||0))before=k
if(st>at&&(after<0||st<=Number(snaps[after].t)||0))after=k
}
if(before<0)before=action
if(after<0)after=action
return {before:before,action:action,after:after}
}
function makeSnapLayer(s){
var layer=document.createElement('div');layer.className='snap-layer hidden'
var frame=document.createElement('iframe')
frame.setAttribute('sandbox','allow-same-origin allow-scripts');frame.setAttribute('srcdoc',snapshotHtml(s))
frame.style.width='1280px';frame.style.height='900px'
var browser=document.createElement('div');browser.className='browser-frame'
browser.innerHTML='<div class="bf-h"><span class="dots"><i></i><i></i><i></i></span><span class="bf-url">'+esc(s.tabUrl||s.url||'')+'</span></div>'
browser.appendChild(frame)
var scale=document.createElement('div');scale.className='snap-scale';scale.appendChild(browser)
layer.appendChild(scale)
return {layer:layer,frame:frame}
}
// 双缓冲：新层先 hidden 挂载，load 后淡入，旧层淡出移除；切帧期间旧帧始终可见。
function mountSnap(host,s){
var made=makeSnapLayer(s),layer=made.layer,frame=made.frame
host.appendChild(layer)
var finalize=function(){
if(!layer.parentNode)return
var olds=[].slice.call(host.querySelectorAll('.snap-layer:not(.hidden)'))
olds.forEach(function(o){if(o!==layer)o.classList.add('hidden')})
layer.classList.remove('hidden')
applyZoom()
if(inspectMode)bindInspect(frame)
setTimeout(function(){olds.forEach(function(o){if(o.parentNode)o.parentNode.removeChild(o)})},180)
}
frame.addEventListener('load',finalize)
setTimeout(function(){if(layer.parentNode&&layer.classList.contains('hidden'))finalize()},1200)
}
function snapHost(){
var host=document.createElement('div');host.className='snap-stack'
return host
}
function renderStage(){
var title=$('frameTitle'),kind=$('frameKind'),vp=$('viewport')
if(!snaps.length||curFrame<0){title.textContent='';kind.textContent='';vp.innerHTML='<div class="no-snap">没有 DOM 快照。可切换到 HTML / 资源查看已捕获内容。</div>';return}
var s=snaps[curFrame]
var hasBody=/<body\\b/i.test(s.html||'')
var hiddenCss=/<textarea\\b[^>]*display\\s*:\\s*none[^>]*>[\\s\\S]{20000,}/i.test(s.html||'')
var notes=[]
if(!hasBody||(hiddenCss&&s.truncated))notes.push('旧版体积保护截断：只存下样式与隐藏 CSS 文本，可见正文未录入')
if(hasBody&&!visibleTextOf(s)&&!/data-ck-(?:unsupported|shadow)=/.test(s.html||''))notes.push('该帧没有可见正文：内容可能由脚本动态生成、位于 Shadow DOM，或录制时页面尚未渲染；可切「可读视图 / HTML」核对，必要时重新录制')
else if(s.truncated)notes.push('样式或后半段 DOM 未捕获')
if(s.hiddenBlocksDropped)notes.push('隐藏 CSS 文本 '+s.hiddenBlocksDropped+' 段已省略')
if(s.commentsDropped)notes.push('HTML 注释 '+s.commentsDropped+' 段已省略（不参与渲染）')
if(s.stylesDropped)notes.push(s.stylesDropped+' 段样式已省略')
title.textContent=(selectedAction>=0&&actionFrames?('['+snapTab.toUpperCase()+'] '):'')+'快照 '+(curFrame+1)+' / '+snaps.length+' · '+formatDuration(s.t||0)+(shortTab(s.tabUrl||s.url||'')?' · '+shortTab(s.tabUrl||s.url||''):'')+(s.foldedFrom?' · 近似帧共用正文':(s.htmlRef?' · 重复帧共用正文':''))+(s.truncated?' · 已截断'+(plainMode&&s.truncated?' · 纯文本兜底':''):'')
kind.textContent=(s.kind||'auto')+(s.stats&&s.stats.unsupported?' · 未捕获 ' + s.stats.unsupported:'')
document.querySelectorAll('.stage-h [data-v]').forEach(function(b){b.classList.toggle('on',b.getAttribute('data-v')===viewMode)})
if(viewMode==='html'){
var raw=s.html||''
vp.innerHTML='<pre class="htmlview">'+esc(raw.length>250000?raw.slice(0,250000)+'\\n... 已省略 '+ (raw.length-250000) +' 字符':raw)+'</pre>'
return
}
if(viewMode==='resources'){renderResourceView();return}
var banner=notes.length?'<div class="trunc-banner">'+esc(notes.join('；'))+'；请重新录制以获得完整快照。可切到「可读视图」查看已录到的正文。</div>':''
if(viewMode==='text'){
var text=readableText(s)||'（该帧没有可提取的正文文本）'
var outline=domOutline(s.t||0)
if(outline.length)text+='\\n\\n── 录制时观察到的 DOM 路径（仅结构，无文本/样式）──\\n'+outline.map(function(p,i){return (i+1)+'. '+p}).join('\\n')
vp.innerHTML=banner+'<pre class="readview">'+esc(text)+'</pre>'
return
}
// 重复帧不反复重建大 iframe，避免左侧列表连续点击时卡住。
// Before / After 不并排显示：选中 action 只落在动作后的一帧，播放时按时间轴逐帧连续出现。
var key=viewMode+'|'+curFrame+'|'+plainMode+'|'+(hideUncaptured?'hide':'show')+'|'+(s.htmlRef||'')
if(key===lastRenderedHtml&&vp.querySelector('.snap-layer:not(.hidden) iframe')&&(hasBody||!banner)){applyZoom();return}
lastRenderedHtml=key
// banner 独立维护：切换帧不重建它，避免顶栏闪动。
var bannerEl=vp.querySelector('.snap-banner')
if(banner){if(!bannerEl){bannerEl=document.createElement('div');bannerEl.className='snap-banner';vp.insertBefore(bannerEl,vp.firstChild)}bannerEl.innerHTML=banner}
else if(bannerEl)bannerEl.remove()
var wrapOld=vp.querySelector('.snap-pair')
if(wrapOld)wrapOld.remove()
var stack=vp.querySelector(':scope > .snap-stack')
if(!stack){stack=snapHost();vp.appendChild(stack)}
mountSnap(stack,s)
applyZoom()
}
function applyZoom(){[].forEach.call($('viewport').querySelectorAll('.snap-scale'),function(s){s.style.transform='scale('+zoom+')'})}
function fitZoom(){var vp=$('viewport');zoom=Math.max(0.2,Math.min(1,(vp.clientWidth-24)/1280));applyZoom()}
function renderResourceView(){
var rows=[]
function add(title,list,cls){rows.push('<div class="res-row"><b>'+esc(title)+'</b></div>');(list||[]).forEach(function(x){var url=typeof x==='string'?x:(x&&x.url)||'';var reason=typeof x==='string'?'':(x&&x.reason)||'';rows.push('<div class="res-row '+cls+'"><a href="'+esc(resMap[url]||url)+'" target="_blank" rel="noreferrer">'+esc(url)+'</a>'+(reason?' · '+esc(reason):'')+'</div>')})}
add('已内联（可离线显示）',res.inline,'good');add('未内联（点击会访问网络）',res.external,'warn');add('已跳过 · 显式标注未捕获',res.skipped,'bad')
var failed=net.filter(function(r){return r.unreachable});add('网络未捕获',failed,'bad')
$('viewport').innerHTML='<div class="resourceview">'+(rows.join('')||'<div class="hint">没有资源记录</div>')+'</div>'
}
document.querySelectorAll('.stage-h [data-v]').forEach(function(b){b.onclick=function(){viewMode=b.getAttribute('data-v');lastRenderedHtml='';renderStage()}})
$('zoomOut').onclick=function(){zoom=Math.max(0.2,zoom-0.1);applyZoom()}
$('zoomIn').onclick=function(){zoom=Math.min(2,zoom+0.1);applyZoom()}
$('zoomFit').onclick=fitZoom
window.addEventListener('resize',function(){if(viewMode==='render')fitZoom()})
// file:// 下 window.open(blob:) 会变成不可用的 blob:null；改用页内浮层，零外部窗口。
var modalContent=''
function copyText(text){
text=String(text==null?'':text)
if(navigator.clipboard&&window.isSecureContext)return navigator.clipboard.writeText(text).catch(function(){return fallbackCopy(text)})
return fallbackCopy(text)
}
function fallbackCopy(text){
var ta=document.createElement('textarea');ta.value=text;ta.setAttribute('readonly','');ta.style.position='fixed';ta.style.left='-9999px'
document.body.appendChild(ta);ta.select();try{document.execCommand('copy')}catch(e){}document.body.removeChild(ta)
return Promise.resolve()
}
function flash(btn,text){var old=btn.textContent;btn.textContent=text;setTimeout(function(){btn.textContent=old},1200)}
// ── Pick locator（靶心）───────────────────────────────────
// 对齐 Trace Viewer：进入检视态后在 iframe 内移动高亮元素，点击复制定位路径。
// 只读 DOM 上挂监听，不改快照正文；切帧重绑、关闭清理。
var inspectMode=false,inspectFrame=null,inspectPrev=null
function inspectPath(el){
var parts=[]
while(el&&el.nodeType===1&&parts.length<6){
var s=String(el.tagName||'').toLowerCase()
if(el.id)s+='#'+el.id
var cls=typeof el.className==='string'?el.className.trim().split(/\\s+/).slice(0,2).join('.'):''
if(cls)s+='.'+cls
parts.unshift(s);el=el.parentElement
}
return parts.join(' > ')
}
function clearInspect(){
if(inspectPrev&&inspectPrev.el){try{inspectPrev.el.style.outline=inspectPrev.outline;inspectPrev.el.style.outlineOffset=inspectPrev.offset}catch(e){}}
inspectPrev=null;$('locatorTip').classList.remove('show')
}
function bindInspect(frame){
if(!inspectMode||!frame)return
var doc;try{doc=frame.contentDocument}catch(e){return}
if(!doc||!doc.body||doc.__ckInspectBound)return
doc.__ckInspectBound=true
doc.addEventListener('mousemove',function(e){
var el=e.target;if(!el||el.nodeType!==1)return
if(inspectPrev&&inspectPrev.el===el)return
clearInspect()
try{inspectPrev={el:el,outline:el.style.outline||'',offset:el.style.outlineOffset||''};el.style.outline='2px solid #0060c0';el.style.outlineOffset='-2px'}catch(err){}
var tip=$('locatorTip');tip.textContent=inspectPath(el);tip.classList.add('show')
},true)
doc.addEventListener('click',function(e){
var el=e.target;if(!el||el.nodeType!==1)return
e.preventDefault();e.stopPropagation()
var path=inspectPath(el)
copyText(path).then(function(){var tip=$('locatorTip');tip.textContent=path+'　已复制';tip.classList.add('show');flash($('pickLocator'),'已复制')})
},true)
doc.addEventListener('mouseleave',clearInspect,true)
}
$('pickLocator').onclick=function(){
inspectMode=!inspectMode
this.classList.toggle('on',inspectMode)
document.body.classList.toggle('inspecting',inspectMode)
if(!inspectMode){clearInspect();return}
var f=$('viewport').querySelector('.snap-layer:not(.hidden) iframe')
if(f)bindInspect(f)
}
function showModal(title,html,text){
modalContent=String(text==null?'':text)
$('modalTitle').textContent=title||''
$('modalBody').innerHTML=html
$('snapModal').classList.add('show')
}
$('modalClose').onclick=function(){$('snapModal').classList.remove('show')}
$('modalCopy').onclick=function(){copyText(modalContent).then(function(){flash($('modalCopy'),'已复制')})}
$('openSnap').onclick=function(){
if(!snaps.length||curFrame<0)return
var s=snaps[curFrame],html=snapshotHtml(s)
showModal('快照 '+(curFrame+1)+' / '+snaps.length+' · '+(s.url||''),'<iframe sandbox="allow-same-origin allow-scripts" srcdoc="'+esc(html)+'"></iframe>',html)
}
// 新窗口打开完整快照：file:// 下 blob:/data: 导航不可靠（blob:null），
// 用 window.open('') + document.write 同源写入，图片已内联为 data URI，离线可渲染。
$('openBrowser').onclick=function(){
if(!snaps.length||curFrame<0)return
var s=snaps[curFrame]
var w=window.open('','_blank')
if(!w){flash($('openBrowser'),'请允许弹窗');return}
try{
w.document.open()
w.document.write(snapshotHtml(s)||'<!DOCTYPE html><html><body>该帧没有可渲染的快照 HTML</body></html>')
w.document.close()
w.focus()
}catch(e){flash($('openBrowser'),'浏览器阻止了写入')}
}
// 侧栏折叠：仅切 CSS class，不销毁 iframe，避免重新渲染大页面。
$('toggleActs').onclick=function(){var g=document.querySelector('.grid');g.classList.toggle('hide-acts');this.classList.toggle('on',g.classList.contains('hide-acts'))}
$('toggleBottom').onclick=function(){var g=document.querySelector('.grid');g.classList.toggle('hide-bottom');this.classList.toggle('on',g.classList.contains('hide-bottom'))}
$('copySnap').onclick=function(){
if(!snaps.length||curFrame<0)return
copyText(snapshotHtml(snaps[curFrame])).then(function(){flash($('copySnap'),'已复制')})
}
$('plainToggle').onclick=function(){plainMode=!plainMode;lastRenderedHtml='';$('plainToggle').textContent=plainMode?'纯文本兜底':'原样式';$('plainToggle').classList.toggle('on',plainMode);renderStage()}
// 未捕获内容（iframe/object/embed 占位块）可按查看需要显隐；重绘胶片与舞台，避免新旧样式混显。
$('hideUncaptured').onclick=function(){
hideUncaptured=!hideUncaptured
this.classList.toggle('on',hideUncaptured)
lastRenderedHtml='';hideSnapPreview();renderFilmstrip();renderStage()
}
$('prevFrame').onclick=function(){selectFrame(curFrame-1,'upto')}
$('nextFrame').onclick=function(){selectFrame(curFrame+1,'upto')}
// 播放按时间轴推进：只在跨到下一帧时渲染舞台，绝不逐帧重排底部表格；
// 相同 htmlRef 的折叠帧复用 iframe，避免大 srcdoc 反复重建导致的「一帧一卡」。
var playing=false,playStart=0,playBase=0,playSpeed=1
function setPlayUI(on){$('play').textContent=on?'暂停':'播放';$('play').classList.toggle('on',on);$('iPlay').textContent=on?'⏸ 暂停':'▶ 播放';$('iPlay').classList.toggle('on',on)}
function stopPlay(){playing=false;clearInterval(playTimer);playTimer=null;setPlayUI(false);renderBottom()}
$('play').onclick=function(){
if(playing){stopPlay();return}
if(!snaps.length)return
playing=true;setPlayUI(true)
// 播放回到「单个时间帧」视图，不再停留在选中 action 的 Before/After 对比。
selectedAction=-1;actionFrames=null;highlightAction()
timeMode='upto';$('timeMode').value='upto'
// 播放游标必须单调：从当前位置起算，绝不能被帧时间戳拉回。
// 旧实现每次跨帧都调 selectFrame → 内部 setCursor(snaps[idx].t)，
// 而 closestValidFrame 用「绝对值最近帧」，大间隔时会选到时间上更早的帧，
// 于是游标从连续时间 t 突然跳回几秒 —— 表现为播放来回往返卡顿。
playBase=Math.max(0,cursorT);playStart=performance.now()
var lastIdx=-1
playTimer=setInterval(function(){
var t=playBase+(performance.now()-playStart)*playSpeed
if(t>=maxT){t=maxT}
// 单调推进游标：只向前，不回退。
if(t>cursorT)setCursor(t)
// 截至当前时间的最后一帧（frameIndexAt），保证 idx 随时间单调不回头。
var idx=frameIndexAt(t)
if(idx>=0&&idx!==lastIdx){lastIdx=idx;curFrame=idx;renderStage();highlightAction();highlightFilm()}
if(t>=maxT){stopPlayAfterFrame()}
},80)
function stopPlayAfterFrame(){clearInterval(playTimer);playTimer=null;playing=false;setPlayUI(false);setTimeout(renderBottom,0)}
}
// 播放倍速切换（1× / 2× / 4×），在工具栏按钮上循环。
$('playSpeed').onclick=function(){playSpeed=playSpeed===1?2:(playSpeed===2?4:1);this.textContent=playSpeed+'×'}
// 沉浸模式：最大化渲染区，只留悬浮播放/翻帧/退出控件。
function setImmersive(on){document.body.classList.toggle('immersive',on);if(on){fitZoom()}else{fitZoom()}}
$('immersive').onclick=function(){setImmersive(!document.body.classList.contains('immersive'))}
$('iExit').onclick=function(){setImmersive(false)}
$('iPlay').onclick=function(){$('play').click()}
document.addEventListener('keydown',function(e){
if(!document.body.classList.contains('immersive'))return
if(e.key==='Escape'){e.preventDefault();setImmersive(false)}
else if(e.code==='Space'){e.preventDefault();$('play').click()}
else if(e.key==='ArrowLeft'){e.preventDefault();$('prevFrame').click()}
else if(e.key==='ArrowRight'){e.preventDefault();$('nextFrame').click()}
})
// 主题跟随 Trace Viewer：默认浅色，可切深色并记忆本次回放内的选择。
$('themeToggle').onclick=function(){document.documentElement.classList.toggle('dark-mode')}

// ── 底部面板：真正按条件过滤行 ────────────────────────
function inTime(x){var t=Number(x&&x.t)||0;if(timeMode==='all')return true;if(timeMode==='upto')return t<=cursorT;return Math.abs(t-cursorT)<=1000}
function timeLabel(){return timeMode==='all'?'全部时间':(timeMode==='upto'?'截至 '+formatDuration(cursorT):'当前 ±1s（'+formatDuration(cursorT)+'）')}
function matchQ(v){return !q||String(v==null?'':v).toLowerCase().indexOf(q)!==-1}
function shortUrl(u){try{var x=new URL(u);var p=x.pathname||'/';var last=p.split('/').filter(Boolean).pop();return last||x.host}catch(e){return String(u||'')}}
function sizeText(n){n=Number(n)||0;return n<1024?n+'B':(n<1024*1024?(n/1024).toFixed(1)+'KB':(n/1024/1024).toFixed(1)+'MB')}
function readFilters(){q=String($('q').value||'').trim().toLowerCase();timeMode=$('timeMode').value;methodFilter=$('methodFilter').value;statusFilter=$('statusFilter').value;typeFilter=$('typeFilter').value;levelFilter=$('levelFilter').value;unreachableOnly=!!$('unreachableOnly').checked}
function initFilterOptions(){
var methods={};net.forEach(function(r){if(r.method)methods[r.method]=1})
Object.keys(methods).sort().forEach(function(m){$('methodFilter').insertAdjacentHTML('beforeend','<option value="'+esc(m)+'">'+esc(m)+'</option>')})
var types={};net.forEach(function(r){types[networkType(r)]=1})
Object.keys(types).sort().forEach(function(t){$('typeFilter').insertAdjacentHTML('beforeend','<option value="'+esc(t)+'">'+esc(t)+'</option>')})
}
function syncFilterVisibility(){
document.querySelectorAll('.net-only').forEach(function(x){x.style.display=currentPane==='network'?'':'none'})
document.querySelectorAll('.con-only').forEach(function(x){x.style.display=currentPane==='console'?'':'none'})
}
function filteredRows(){
if(currentPane==='network')return filterNetworkRecords(net,{cursorT:cursorT,timeMode:timeMode,query:q,method:methodFilter,status:statusFilter,type:typeFilter,unreachableOnly:unreachableOnly})
if(currentPane==='console')return cons.filter(function(c){return inTime(c)&&(!levelFilter||String(c.level)==levelFilter)&&(matchQ(c.text)||matchQ(c.level))})
if(currentPane==='dom')return doms.filter(function(d){return inTime(d)&&(matchQ(d.type)||matchQ(d.target))})
if(currentPane==='resources'){var all=(res.inline||[]).map(function(u){return{url:u,state:'inline'}}).concat((res.external||[]).map(function(u){return{url:u,state:'external'}})).concat((res.skipped||[]).map(function(x){return{url:x.url,state:'skipped',reason:x.reason}}));return all.filter(function(x){return matchQ(x.url)||matchQ(x.state)||matchQ(x.reason)})}
var list=(audit.missing||[]).map(function(x){return{kind:'请求未对账',target:x.requestId,reason:x.reason,t:0}}).concat((res.skipped||[]).map(function(x){return{kind:'资源跳过',target:x.url,reason:x.reason,t:0}})).concat(net.filter(function(r){return r.unreachable}).map(function(r){return{kind:'网络未捕获',target:r.url,reason:r.reason,t:r.t}}))
return list.filter(function(x){return matchQ(x.kind)||matchQ(x.target)||matchQ(x.reason)})
}
function renderBottom(){
syncFilterVisibility();var rows=filteredRows(),total=currentPane==='network'?net.length:(currentPane==='console'?cons.length:(currentPane==='dom'?doms.length:rows.length))
if(selectedNet&&!rows.some(function(r){return r.requestId===selectedNet.requestId})){selectedNet=null;$('detail').classList.remove('show');$('vsplit').classList.remove('show')}
$('resultInfo').textContent='匹配 '+rows.length+' / '+total+' · '+timeLabel()
var box=$('tablewrap')
if(currentPane==='network'){
box.innerHTML=rows.map(function(r){
var s=Number(r.status)||0
// 状态 5xx/4xx 或没有响应才是真失败；2xx 只是响应体没抓到，用 warn 避免整屏红。
var cls=s>=400?'bad':(s>=300||(r.unreachable&&s>=200)?'warn':(s===0?'bad':''))
var st=s?String(s):(r.unreachable?'未捕获':'—')
if(r.unreachable&&s>=200&&s<300)st=st+'*'
return '<div class="row netrow click '+cls+'" data-id="'+esc(r.requestId)+'" title="'+esc(r.url)+(r.reason?' · '+esc(r.reason):'')+'"><span class="cell">'+esc(shortUrl(r.url))+'</span><span>'+esc(st)+'</span><span>'+esc(r.method||'—')+'</span><span>'+esc(networkType(r))+'</span><span>'+esc(sizeText(r.size||r.encodedDataLength))+'</span><span>'+esc(formatDuration(r.durationMs||0))+'</span></div>'}).join('')||'<div class="hint">没有符合条件的请求；可切换时间过滤为“全部”。</div>'
box.querySelectorAll('.netrow').forEach(function(el){el.onclick=function(){showDetail(el.getAttribute('data-id'))}});return}
if(currentPane==='console'){
box.innerHTML=rows.map(function(c){var cls=c.level==='error'?'bad':(c.level==='warn'?'warn':'');return '<div class="row conrow '+cls+'"><span>'+esc(formatDuration(c.t||0))+' '+esc(c.level)+'</span><span class="cell">'+esc(c.text)+'</span></div>'}).join('')||'<div class="hint">没有符合条件的 Console 记录</div>';return}
if(currentPane==='dom'){
box.innerHTML=rows.map(function(d){return '<div class="row domrow"><span>'+esc(formatDuration(d.t||0))+'</span><span>'+esc(d.type)+'</span><span class="cell">'+esc(d.target)+'</span><span>+'+(d.added||0)+' -'+(d.removed||0)+'</span></div>'}).join('')||'<div class="hint">没有符合条件的 DOM 变化</div>';return}
if(currentPane==='resources'){
box.innerHTML=rows.map(function(x){var cls=x.state==='inline'?'good':(x.state==='skipped'?'bad':'warn');return '<div class="row auditrow '+cls+'"><span>'+esc(x.state)+'</span><span class="cell"><a href="'+esc(resMap[x.url]||x.url)+'" target="_blank" rel="noreferrer">'+esc(x.url)+'</a></span><span>'+esc(x.reason||'')+'</span></div>'}).join('')||'<div class="hint">没有资源记录</div>';return}
box.innerHTML=rows.map(function(x){return '<div class="row auditrow bad"><span>'+esc(x.kind)+'</span><span class="cell">'+esc(x.target)+'</span><span>'+esc(x.reason||'未捕获')+'</span></div>'}).join('')||'<div class="hint">请求对账无缺口；所有未捕获项均已显式标注。</div>'
}
function setPane(p){currentPane=p;document.querySelectorAll('.tab').forEach(function(t){t.classList.toggle('on',t.getAttribute('data-p')===p)});renderBottom()}
document.querySelectorAll('.tab').forEach(function(t){t.onclick=function(){setPane(t.getAttribute('data-p'))}})
;['q','timeMode','methodFilter','statusFilter','typeFilter','levelFilter','unreachableOnly'].forEach(function(id){var el=$(id);el.addEventListener(id==='q'?'input':'change',function(){readFilters();renderBottom()})})

// 拖拽分隔条调整 Network 面板高度；双击恢复默认。
$('splitter').onmousedown=function(e){
e.preventDefault()
var startY=e.clientY
var startH=parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--bottom-h'))||290
var pendingH=startH,vp=$('viewport')
vp.style.display='none'
// 大快照 iframe 在拖动中反复 relayout 会卡死；拖动时只记目标高度，松手后一次性应用。
function move(ev){pendingH=Math.max(120,Math.min(window.innerHeight-280,startH-(ev.clientY-startY)))}
function up(){document.documentElement.style.setProperty('--bottom-h',pendingH+'px');vp.style.display='';document.removeEventListener('mousemove',move);document.removeEventListener('mouseup',up)}
document.addEventListener('mousemove',move);document.addEventListener('mouseup',up)
}
$('splitter').ondblclick=function(){document.documentElement.style.setProperty('--bottom-h','290px')}
// 详情面板宽度拖拽；双击复位。拖动时只改 CSS 变量，避免大表格反复重排。
$('vsplit').onmousedown=function(e){
e.preventDefault()
var startX=e.clientX
var startW=parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--detail-w'))||420
var pendingW=startW
function move(ev){pendingW=Math.max(280,Math.min(window.innerWidth*0.65,startW-(ev.clientX-startX)))}
function up(){document.documentElement.style.setProperty('--detail-w',pendingW+'px');document.removeEventListener('mousemove',move);document.removeEventListener('mouseup',up)}
document.addEventListener('mousemove',move);document.addEventListener('mouseup',up)
}
$('vsplit').ondblclick=function(){document.documentElement.style.setProperty('--detail-w','420px')}
$('copyRows').onclick=function(){
var rows=filteredRows()
var head=currentPane==='network'?['time','status','method','type','size','url']:['time','level','text']
var body=rows.map(function(r){
if(currentPane==='network')return [Math.round(r.t||0),r.status||'',r.method||'',networkType(r),sizeText(r.size||r.encodedDataLength),r.url||''].join('\\t')
if(currentPane==='console')return [Math.round(r.t||0),r.level||'',r.text||''].join('\\t')
return [Math.round(r.t||0),r.type||'',r.target||''].join('\\t')
})
copyText([head.join('\\t')].concat(body).join('\\n')).then(function(){flash($('copyRows'),'已复制 '+rows.length+' 行')})
}

// ── DevTools 式 Network 详情（不再使用 alert） ──────────
function showDetail(id){
selectedNet=net.filter(function(r){return r.requestId===id})[0]||null
if(!selectedNet)return
$('detail').classList.add('show');$('vsplit').classList.add('show');$('detailUrl').textContent=(selectedNet.method||'')+' '+(selectedNet.url||'')
detailTab='overview';renderDetail()
}
function kv(k,v){return '<div class="kv"><span class="k">'+esc(k)+'</span><span class="v">'+esc(v==null||v===''?'—':v)+'</span></div>'}
function headersTable(obj){var entries=Object.entries(obj||{});return entries.length?'<table><tr><th>Name</th><th>Value</th></tr>'+entries.map(function(e){return '<tr><td>'+esc(e[0])+'</td><td>'+esc(e[1])+'</td></tr>'}).join('')+'</table>':'<div class="hint">无 Header 记录</div>'}
function pretty(s,limit){var v=String(s==null?'':s);if(!v)return '';try{var o=JSON.parse(v);v=JSON.stringify(o,null,2)}catch(e){}return v.length>(limit||120000)?v.slice(0,limit||120000)+'\\n... 已省略':v}
function ms(n){return typeof n==='number'&&isFinite(n)?formatDuration(n*1000):'—'}
function renderDetail(){
var r=selectedNet;if(!r)return
document.querySelectorAll('.dtab').forEach(function(b){b.classList.toggle('on',b.getAttribute('data-d')===detailTab)})
var h=''
if(detailTab==='overview'){
var timing=r.timing||{}
h=kv('URL',r.url)+kv('Status',(r.status||'—')+(r.unreachable?'（响应体未捕获）':''))+kv('Method',r.method)+kv('Type',networkType(r))+kv('MIME',r.mimeType)+kv('Size',sizeText(r.size||r.encodedDataLength))+kv('Start',formatDuration(r.t||0))+kv('Duration',r.durationMs?formatDuration(r.durationMs):ms(timing.receiveHeadersEnd&&timing.sendEnd?timing.receiveHeadersEnd-timing.sendEnd:null))+kv('From cache',r.fromCache?'是':'否')+kv('Initiator',r.initiator&&r.initiator.type||'—')+kv('Document',r.documentURL)
if(r.redirects&&r.redirects.length)h+='<div class="hint">重定向链</div>'+r.redirects.map(function(x){return kv(x.status+'',x.url)}).join('')
if(r.unreachable||r.reason)h+='<div class="hint '+(Number(r.status)>=400||!r.status?'bad':'warn')+'">'+(Number(r.status)>=200&&Number(r.status)<300?'响应体未捕获':'未捕获原因')+'：'+esc(r.reason||'未知')+'</div>'
}
if(detailTab==='headers')h='<div class="hint">Request Headers</div>'+headersTable(r.requestHeaders)+'<div class="hint">Response Headers</div>'+headersTable(r.responseHeaders)
if(detailTab==='payload'){var p=pretty(r.requestBody);h=p?'<pre>'+esc(p)+'</pre>':'<div class="hint">无请求体（或录制时未捕获）</div>'}
if(detailTab==='response'){
if(r.unreachable)h='<div class="hint bad">该请求未捕获，无响应体。原因：'+esc(r.reason||'未知')+'</div>'
else{var uri=resMap[r.url],b=pretty(r.responseBody);if(uri&&String(r.mimeType||'').indexOf('image/')===0)h='<img class="thumb" src="'+esc(uri)+'" alt="'+esc(r.url)+'"><div class="hint">来自内联 data URI，离线可显示。</div>'
else h=b?'<pre>'+esc(b)+'</pre>':'<div class="hint warn">'+esc(r.bodyNote||'响应体为空或录制时未捕获')+'</div>'}
}
if(detailTab==='timing'){var t=r.timing||{};h=kv('Request start',ms(t.requestStart))+kv('DNS',ms(t.domainLookupEnd-t.domainLookupStart))+kv('Connect',ms(t.connectEnd-t.connectStart))+kv('SSL',ms(t.sslEnd-t.sslStart))+kv('Send',ms(t.sendEnd-t.sendStart))+kv('Wait (TTFB)',ms(t.receiveHeadersEnd-t.sendEnd))+kv('Encoded size',sizeText(r.encodedDataLength))+kv('Finish',r.finishedAt?'已捕获':'未捕获')}
$('detailBody').innerHTML=h||'<div class="hint">无数据</div>'
}
document.querySelectorAll('.dtab').forEach(function(b){b.onclick=function(){detailTab=b.getAttribute('data-d');renderDetail()}})
$('closeDetail').onclick=function(){$('detail').classList.remove('show');$('vsplit').classList.remove('show');selectedNet=null}
$('openNet').onclick=function(){
if(!selectedNet)return
var r=selectedNet,text=pretty(r.responseBody||r.requestBody||'')||('[未捕获响应体]\\n'+(r.url||''))
var uri=resMap[r.url]
var inner=uri&&String(r.mimeType||'').indexOf('image/')===0?'<img class="thumb" src="'+esc(uri)+'">':'<pre>'+esc(text)+'</pre>'
showModal(r.method+' '+r.url,inner,text)
}
$('copyNet').onclick=function(){
if(!selectedNet)return
copyText(pretty(selectedNet.responseBody||selectedNet.requestBody||'')||selectedNet.url||'').then(function(){flash($('copyNet'),'已复制')})
}
$('copyCurl').onclick=function(){
if(!selectedNet)return
var cmd=buildCurlCommand(selectedNet)
copyText(cmd).then(function(){flash($('copyCurl'),'已复制 curl')})
}
// HAR 1.2 导出：全量 network + meta，脱敏后的请求体即导出内容，Charles/Postman/JMeter 可直接导入。
$('exportHar').onclick=function(){
var har=buildHar(net,meta)
var blob=new Blob([JSON.stringify(har,null,2)],{type:'application/json'})
var href=URL.createObjectURL(blob)
var a=document.createElement('a');a.href=href;a.download=(meta.id||'recording')+'.har';document.body.appendChild(a);a.click();a.remove()
setTimeout(function(){URL.revokeObjectURL(href)},2000)
flash($('exportHar'),'已导出 '+har.log.entries.length+' 条')
}

// ── 启动 ───────────────────────────────────────────────
initFilterOptions();readFilters();syncFilterVisibility()
$('plainToggle').classList.toggle('on',plainMode)
renderFilmstrip()
var first=initialFrameIndex()
// 旧截断帧按原样式渲染只会得到错位的图标，默认先给可读文本，用户可手动切回渲染。
if(first>=0&&(snaps[first].truncated||!/<body\\b/i.test(snaps[first].html||'')))viewMode='text'
renderLanes();selectFrame(first,'all');highlightSnapTabs()
})();
function esc(s){return String(s==null?'':s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;').replace(/'/g,'&#39;')}
</script></body></html>`
}
