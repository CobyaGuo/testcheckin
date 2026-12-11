// server/recorder/transform.js — 录制结果纯函数处理层
//
// 只处理数据变换，不碰 IO / CDP：脱敏、URL 绝对化、body 编码、资源内联计划、
// 事件对账。纯函数便于单测，也是铁律「宁可显式标注未捕获，绝不静默吞没」的落点。

/** 需要掩码的 header 名（小写比较）。 */
const SENSITIVE_HEADERS = new Set([
  'authorization', 'cookie', 'set-cookie', 'x-auth-token', 'x-api-key',
  'proxy-authorization', 'x-csrf-token', 'x-xsrf-token'
])

/** JSON 中需要掩码的字段名（小写比较）。 */
const SENSITIVE_KEYS = new Set([
  'password', 'passwd', 'pwd', 'token', 'accesstoken', 'refreshtoken',
  'secret', 'clientsecret', 'authorization', 'apikey', 'privatekey',
  'idcard', 'idnumber', 'identity', 'ssn', 'creditcard', 'cardnumber'
])

const MASK = '***'

/**
 * 单帧 DOM 快照的默认体积上限：不截断。
 * 旧版 600KB / 3MB 都会把大段内联 CSS 后面的正文截掉，且无法事后恢复；
 * 新录制默认保留完整 HTML，重复帧由导出端按内容哈希去重，避免文件线性膨胀。
 * 仅在用户显式关闭「完整快照」时回退到 3MB 体积保护。
 */
export const SNAPSHOT_MAX_BYTES = Number.POSITIVE_INFINITY
export const SNAPSHOT_FALLBACK_MAX_BYTES = 3 * 1024 * 1024

/**
 * 用户输入的网址归一化：空值视为直接录制（about:blank）；
 * 未带协议时补 https://，避免 CDP Page.navigate 收到裸域名报不可达。
 */
export function normalizeTargetUrl(input) {
  const s = String(input == null ? '' : input).trim()
  if (!s || s === 'about:blank') return 'about:blank'
  if (/^[a-zA-Z][a-zA-Z0-9+.-]*:\/\//.test(s)) return s
  return 'https://' + s
}

/** 脱敏 header 对象；返回新对象，不改入参。 */
export function maskHeaders(headers, enabled) {
  if (!headers || !enabled) return headers || {}
  const out = {}
  for (const [k, v] of Object.entries(headers)) {
    out[k] = SENSITIVE_HEADERS.has(String(k).toLowerCase()) ? MASK : v
  }
  return out
}

/**
 * 递归脱敏 JSON 值：按字段名掩码，不依赖正则猜值（避免误伤 id 等非敏感字段）。
 * 非对象 / 数组 / 字符串原样返回；字符串 body 尝试 JSON.parse，失败则原样。
 */
export function maskBody(body, enabled) {
  if (!enabled || body === undefined || body === null || body === '') return body
  const walk = (v) => {
    if (Array.isArray(v)) return v.map(walk)
    if (v && typeof v === 'object') {
      const out = {}
      for (const [k, val] of Object.entries(v)) {
        out[k] = SENSITIVE_KEYS.has(String(k).toLowerCase()) ? MASK : walk(val)
      }
      return out
    }
    return v
  }
  if (typeof body !== 'string') return walk(body)
  try {
    const parsed = JSON.parse(body)
    return JSON.stringify(walk(parsed))
  } catch (e) {
    return body
  }
}

/**
 * console 文本脱敏：掩码 Bearer token、身份证号、18 位卡号等明确模式。
 * 只识别高置信度模式，避免误伤普通数字 / 变量。
 */
export function maskConsoleText(text, enabled) {
  if (!enabled || text == null) return text
  let s = String(text)
  s = s.replace(/(Bearer\s+)[A-Za-z0-9._~+/=-]{8,}/gi, '$1' + MASK)
  s = s.replace(/\b([1-9]\d{5})(19|20)\d{2}(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])\d{3}[\dXx]\b/g, MASK)
  return s
}

/** 相对 URL 转绝对；data:/blob:/javascript: 原样保留。base 非法时返回原串并标注失败由调用方处理。 */
export function absolutizeUrl(raw, base) {
  const s = String(raw == null ? '' : raw).trim()
  if (!s) return s
  if (/^(data|blob|javascript|about):/i.test(s)) return s
  try {
    return new URL(s, base).href
  } catch (e) {
    return s
  }
}

/** CDP getResponseBody 返回 {body, base64Encoded} → 文本；base64 解码用 Buffer。 */
export function decodeResponseBody(result) {
  if (!result) return ''
  const body = result.body || ''
  if (result.base64Encoded) {
    try { return Buffer.from(body, 'base64').toString('utf8') } catch (e) { return '' }
  }
  return body
}

/**
 * Network 响应体瘦身：单文件回放里 Network 面板只用于查看文本，不执行脚本。
 * 二进制（图片/字体/媒体）body 已在资源面板以 data URI 内联，再存一份 base64 文本纯属浪费；
 * 超大文本 body（JS/CSS）只留前 64KB 供查看，并显式标注截断，不静默吞没。
 * 返回 { body, bodyNote, bodyTruncated }。
 */
export const NETWORK_BODY_PREVIEW = 64 * 1024

export function slimResponseBody(body, mimeType) {
  const text = String(body == null ? '' : body)
  if (!text) return { body: '', bodyNote: '', bodyTruncated: false }
  const mt = String(mimeType || '').toLowerCase()
  const binary = /^(?:image|font|video|audio)\//.test(mt) || /octet-stream/.test(mt) || /^data:/i.test(text)
  if (binary) {
    return {
      body: '', bodyTruncated: true,
      bodyNote: '二进制响应体未在 Network 面板保留（内联版本见资源面板；未内联则显式标注未捕获）'
    }
  }
  if (text.length > NETWORK_BODY_PREVIEW) {
    return {
      body: text.slice(0, NETWORK_BODY_PREVIEW), bodyTruncated: true,
      bodyNote: '响应体 ' + text.length + ' 字符，仅保留前 ' + NETWORK_BODY_PREVIEW + ' 字符供查看；回放不执行脚本'
    }
  }
  return { body: text, bodyNote: '', bodyTruncated: false }
}

/**
 * 资源内联计划：只内联快照实际引用、且不在排除名单、且体积未超阈值的资源。
 * 返回 { inline: string[], external: string[], skipped: {url, reason}[] }。
 */
export function planResources(resources, options) {
  const opts = options || {}
  const inline = opts.inline !== false
  // 视频/音频默认内联以保持旧行为；上层录制会话默认传 false（选项默认关闭）。
  const inlineVideo = opts.inlineVideo !== false
  const maxBytes = Number(opts.maxBytes) > 0 ? Number(opts.maxBytes) : 2 * 1024 * 1024
  const exclude = (opts.exclude || []).map((p) => {
    try { return new RegExp(p, 'i') } catch (e) { return null }
  }).filter(Boolean)
  const out = { inline: [], external: [], skipped: [] }
  for (const r of resources || []) {
    const url = typeof r === 'string' ? r : r && r.url
    if (!url) continue
    const size = typeof r === 'object' ? Number(r.size) || 0 : 0
    const mime = typeof r === 'object' ? r.mimeType || '' : ''
    if (!inline) { out.external.push(url); continue }
    // 视频/音频单独开关：关闭时归入 external（正常跳过，不算未捕获问题），占用体积为零。
    if (!inlineVideo && isVideoMediaResource(url, mime)) {
      out.external.push(url)
      continue
    }
    if (exclude.some((re) => re.test(url))) { out.external.push(url); continue }
    if (size > maxBytes) { out.skipped.push({ url, reason: 'body 超过内联阈值，已标注未捕获' }); continue }
    out.inline.push(url)
  }
  return out
}

/**
 * 事件对账：把 CDP 原始请求事件数与导出记录比对，返回无法归因的差异。
 * 每个未展示事件必须能给出 reason，否则列为 discrepancy（铁律）。
 */
export function reconcileEvents(rawRequests, records) {
  const reasons = new Map((records || []).map((r) => [
    typeof r === 'string' ? r : (r && (r.requestId || r.id)), r && r.reason || ''
  ]))
  const missing = []
  for (const req of rawRequests || []) {
    // 入参可能是 requestId 字符串，也可能是带 requestId 的对象
    const id = typeof req === 'string' ? req : (req && (req.requestId || req.id))
    if (!id) { missing.push({ requestId: id, reason: '缺少 requestId，无法对账' }); continue }
    if (!reasons.has(id)) missing.push({ requestId: id, reason: '未生成展示记录（静默吞没）' })
  }
  return { total: (rawRequests || []).length, recorded: (records || []).length, missing }
}

/** 生成一个「显式标注未捕获」的记录，保证任何失败都可追溯。 */
export function unreachableRecord(requestId, url, reason) {
  return {
    requestId, url, method: '', status: 0,
    reason: reason || '未捕获', unreachable: true
  }
}

/** CDP getResponseBody 结果 → data URI（二进制保留 base64，文本按 utf8 再编码）。 */
export function toDataUri(result, mimeType) {
  if (!result || result.body == null) return ''
  const mime = mimeType || 'application/octet-stream'
  const b64 = result.base64Encoded
    ? String(result.body)
    : Buffer.from(String(result.body), 'utf8').toString('base64')
  return 'data:' + mime + ';base64,' + b64
}

const SKIP_URL_RE = /^(?:data|blob|javascript|about|mailto|tel):|^#/i

/** 解码快照属性里常见的 HTML 实体，避免 &amp; 造成内联 URL 匹配失败。 */
export function decodeHtmlEntities(s) {
  return String(s == null ? '' : s)
    .replace(/&#38;|&amp;/gi, '&')
    .replace(/&#34;|&quot;/gi, '"')
    .replace(/&#39;|&apos;/gi, "'")
    .replace(/&#60;|&lt;/gi, '<')
    .replace(/&#62;|&gt;/gi, '>')
}

/** 属性值转义；只处理会影响 HTML 结构的字符。 */
export function escapeHtmlAttribute(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/"/g, '&quot;')
    .replace(/</g, '&lt;').replace(/>/g, '&gt;')
}

/** 从快照 HTML 提取所有外部资源绝对 URL（img/link/video/source、srcset、CSS url()）。 */
export function extractResourceUrls(html, base) {
  const out = new Set()
  const s = String(html == null ? '' : html)
  const push = (raw) => {
    const u = absolutizeUrl(String(raw || '').trim(), base)
    if (u && !SKIP_URL_RE.test(u)) out.add(u)
  }
  const attrRe = /\b(?:src|href|poster|data-src|action)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))/gi
  let m
  while ((m = attrRe.exec(s))) push(decodeHtmlEntities(m[1] != null ? m[1] : (m[2] != null ? m[2] : m[3])))
  const srcsetRe = /\bsrcset\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))/gi
  while ((m = srcsetRe.exec(s))) {
    const val = decodeHtmlEntities(m[1] != null ? m[1] : (m[2] != null ? m[2] : m[3]))
    for (const part of val.split(',')) push(String(part || '').trim().split(/\s+/)[0])
  }
  const cssRe = /url\(\s*(?:"([^"]*)"|'([^']*)'|([^)]*))\s*\)/gi
  while ((m = cssRe.exec(s))) push(decodeHtmlEntities(m[1] != null ? m[1] : (m[2] != null ? m[2] : m[3])))
  return [...out]
}

const escapeRe = (u) => String(u).replace(/[.*+?^${}()|[\]\\]/g, '\\$&')

/**
 * 把快照 HTML 里引用到的资源 URL 替换为 data URI。
 * 只替换 map 中存在的 URL，其余保留原样（加载失败时回放器显示占位）。
 */
export function inlineResourceUrls(html, map) {
  let s = String(html == null ? '' : html)
  const entries = Object.entries(map || {}).filter(([u, v]) => u && v).sort((a, b) => b[0].length - a[0].length)
  if (!entries.length) return s
  const replaceValue = (value) => {
    let out = decodeHtmlEntities(value)
    for (const [url, dataUri] of entries) out = out.split(url).join(dataUri)
    return escapeHtmlAttribute(out)
  }
  //  quoted / unquoted 属性统一处理；srcset 中的多候选地址也一并替换。
  s = s.replace(/\b(src|srcset|data-srcset|href|poster|data-src|action)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))/gi,
    (all, attr, dq, sq, uq) => attr + '="' + replaceValue(dq != null ? dq : (sq != null ? sq : uq)) + '"')
  s = s.replace(/url\(\s*(?:"([^"]*)"|'([^']*)'|([^)]*))\s*\)/gi,
    (all, dq, sq, uq) => 'url(' + replaceValue(dq != null ? dq : (sq != null ? sq : uq)) + ')')
  return s
}

/**
 * 把快照 HTML 里属性与 CSS url() 的相对地址转成绝对，便于用绝对 URL 匹配内联资源映射。
 * data:/blob:/javascript:/about:/锚点 原样保留；inline CSS 的 url() 用页面 base。
 */
export function absolutizeHtmlUrls(html, base) {
  return String(html == null ? '' : html)
    .replace(/\b(src|srcset|data-srcset|href|poster|data-src|action)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))/gi,
      (all, attr, dq, sq, uq) => {
        const raw = decodeHtmlEntities(dq != null ? dq : (sq != null ? sq : uq))
        return attr + '="' + escapeHtmlAttribute(absolutizeUrl(raw, base)) + '"'
      })
    .replace(/url\(\s*(?:"([^"]*)"|'([^']*)'|([^)]*))\s*\)/gi,
      (all, dq, sq, uq) => 'url(' + absolutizeUrl(decodeHtmlEntities(dq != null ? dq : (sq != null ? sq : uq)), base) + ')')
}

/** CSS 里的相对 url() 基于 CSS 文件地址转绝对，便于后续统一内联。 */
export function absolutizeCssUrls(css, cssUrl) {
  return String(css == null ? '' : css).replace(/url\(\s*(["']?)([^"')]+)\1\s*\)/gi, (all, q, raw) => {
    const u = absolutizeUrl(raw, cssUrl)
    return 'url(' + q + u + q + ')'
  })
}

function escapeAttr(s) {
  return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;')
}

/**
 * 把快照里 <link rel="stylesheet" href="X"> 替换为内联 <style>，并用 CSS 文件 URL 作 base
 * 绝对化其中相对 url()。cssMap 为 url -> CSS 文本；没抓到内容的 link 原样保留（回放时加载失败可见）。
 */
export function inlineStylesheets(html, cssMap) {
  return String(html == null ? '' : html).replace(/<link\b([^>]*)>/gi, (tag, attrs) => {
    if (!/\brel\s*=\s*["']?[^"'>]*stylesheet/i.test(attrs)) return tag
    const hm = attrs.match(/\bhref\s*=\s*(["'])(.*?)\1/i)
    if (!hm) return tag
    const href = absolutizeUrl(decodeHtmlEntities(hm[2]), 'http://localhost/')
    const css = cssMap && cssMap[href]
    if (css == null) return tag
    return '<style data-href="' + escapeAttr(href) + '">' + absolutizeCssUrls(css, href) + '</style>'
  })
}

/**
 * 跨帧提取重复的内联 <style>，让同一份 CSS 在导出文件里只存一份。
 * 动态页面的每帧快照都会带上整站样式（百度录制 1.4MB/帧 × 117 帧），
 * 逐帧保存是单文件膨胀的主因之一。这里按 CSS 正文哈希去重，替换为占位标记，
 * 回放端渲染时由 _css 还原；带 data-ck-replay 的注入样式跳过（体积很小且各帧一致）。
 * @returns {{ snapshots: Array, cssStore: Object<string,string> }}
 */
export function extractCommonStyles(snapshots, minChars) {
  const threshold = Number(minChars) > 0 ? Number(minChars) : 1024
  const cssStore = {}
  const byHash = new Map()
  const out = (snapshots || []).map((s) => {
    const html = String((s && s.html) || '')
    if (!html) return s
    const replaced = html.replace(/<style\b([^>]*)>([\s\S]*?)<\/style\s*>/gi, (tag, attrs, css) => {
      if (/\bdata-ck-replay\b/i.test(attrs)) return tag
      if (!css || css.length < threshold) return tag
      // 已在导出端换成占位的（__CK_CSS_n__）不重复包裹。
      if (/__CK_CSS_\d+__/.test(css) && css.length < threshold * 2) return tag
      let key = byHash.get(css)
      if (!key) {
        key = '__CK_CSS_' + Object.keys(cssStore).length + '__'
        cssStore[key] = css
        byHash.set(css, key)
      }
      return tag.replace(/(<style\b[^>]*>)[\s\S]*?(<\/style\s*>)/i, (all, open, close) => open + key + close)
    })
    return replaced === html ? s : Object.assign({}, s, { html: replaced })
  })
  return { snapshots: out, cssStore }
}

/**
 * 快照体积保护：先丢弃体积最大的内联样式，再结构化截断正文。
 * 不能像以前那样按字节直切——会切断 <style>/<head>，导致 <body> 解析不出来，回放整页空白。
 * 所有省略都显式标注，遵守「宁可标注未捕获，绝不静默吞没」。
 */
export function guardHtmlSize(html, maxBytes) {
  const s = String(html == null ? '' : html)
  const lim = Number(maxBytes) > 0 ? Number(maxBytes) : SNAPSHOT_MAX_BYTES
  if (s.length <= lim) return { html: s, truncated: false, stylesDropped: 0, hiddenBlocksDropped: 0 }

  // 某些站点把整份 CSS 塞在 display:none 的 <textarea> 里（百度首页即是），
  // 它会把正文挤出预算。这类隐藏文本不是可见 DOM，优先显式省略以保住正文。
  const dropHiddenCss = (segment) => {
    let dropped = 0
    const out = String(segment || '').replace(/<textarea\b([^>]*)>([\s\S]*?)<\/textarea\s*>/gi, (tag, attrs, content) => {
      const hidden = /display\s*:\s*none|visibility\s*:\s*hidden|\bhidden\b/i.test(attrs)
      if (content.length > 8 * 1024 && (hidden || content.length > 50 * 1024)) {
        dropped++
        return '<!-- 隐藏 CSS 文本已省略：体积保护 -->'
      }
      return tag
    })
    return { html: out, dropped }
  }

  const bodyMatch = s.match(/<body\b[^>]*>([\s\S]*)<\/body>/i)
  const bodyStart = s.search(/<body\b/i)
  if (bodyMatch && bodyStart >= 0) {
    const bodyOpenEnd = s.indexOf('>', bodyStart) + 1
    const bodyOpen = s.slice(bodyStart, bodyOpenEnd)
    let head = s.slice(0, bodyStart)
    const cssInHead = dropHiddenCss(head)
    head = cssInHead.html
    const cleanedBody = dropHiddenCss(bodyMatch[1])
    let body = cleanedBody.html
    const hiddenDropped = cssInHead.dropped + cleanedBody.dropped
    const suffix = '\n<!-- 快照正文已截断：超过内联体积上限 -->\n</body></html>'
    let dropped = 0

    // 样式最占体积，优先丢最大的；保留 base / meta / 小样式，正文 DOM 优先保住。
    const styleRe = /<style\b[^>]*>[\s\S]*?<\/style>/gi
    const styles = [...head.matchAll(styleRe)].sort((a, b) => b[0].length - a[0].length)
    for (const item of styles) {
      if (head.length + bodyOpen.length + body.length + suffix.length <= lim) break
      head = head.replace(item[0], '<!-- 内联样式已省略：体积保护 -->')
      dropped++
    }

    let avail = lim - head.length - bodyOpen.length - suffix.length
    if (avail < 0) {
      // head 本身仍超限：保住 head 开头与闭合标签，正文只放标注。
      const keepHead = Math.max(0, lim - bodyOpen.length - suffix.length - 80)
      head = head.slice(0, keepHead) + '\n<!-- 头部已截断：体积保护 -->\n</head>'
      avail = Math.max(0, lim - head.length - bodyOpen.length - suffix.length)
    }
    const keptBody = body.length > avail ? body.slice(0, avail) : body
    return {
      html: head + bodyOpen + keptBody + suffix, truncated: true,
      stylesDropped: dropped, hiddenBlocksDropped: hiddenDropped
    }
  }

  // 没有完整 body（异常页）：仍补闭合标签，不让 iframe 解析成空白。
  const suffix = '\n<!-- 快照已截断：超过内联体积上限 -->\n</body></html>'
  const avail = Math.max(0, lim - suffix.length)
  return { html: s.slice(0, avail) + suffix, truncated: true, stylesDropped: 0, hiddenBlocksDropped: 0 }
}

/**
 * 修复旧版按字节截断的快照：尾部常停在未闭合的 <style> 里，
 * 浏览器会把后续 DOM 全当 CSS 吞掉，导致 srcdoc 整页空白。
 * 已完整闭合的样式块保留，未闭合的最后一段连同其后被吞内容显式移除并标注；
 * 再补齐 </body></html>，让 DOM 正常解析、站点样式正常渲染。
 */
export function repairTruncatedSnapshot(html) {
  let s = String(html == null ? '' : html)
  let droppedTail = 0
  const repairedTags = []
  // RAWTEXT 元素未闭合会吞掉后续所有 DOM；补全闭合标签比整段丢弃更能保住已录内容。
  for (const tag of ['style', 'textarea', 'title', 'xmp', 'iframe', 'noscript']) {
    const opens = [...s.matchAll(new RegExp('<' + tag + '\\b[^>]*>', 'gi'))]
    const closes = (s.match(new RegExp('</' + tag + '\\s*>', 'gi')) || []).length
    if (opens.length > closes) {
      s += '\n</' + tag + '>'
      repairedTags.push(tag)
    }
  }
  if (s.lastIndexOf('<!--') > s.lastIndexOf('-->')) {
    const cut = s.lastIndexOf('<!--')
    droppedTail += s.length - cut
    s = s.slice(0, cut)
  }
  if (/<body\b/i.test(s) && !/<\/body\s*>/i.test(s)) s += '\n</body>'
  if (/<html\b/i.test(s) && !/<\/html\s*>/i.test(s)) s += '\n</html>'
  return { html: s, droppedTail, repairedTags }
}

/** 按 mime / 扩展名判断是否图片媒体资源（用于内联）。 */
export function isInlineableResource(url, mimeType) {
  const m = String(mimeType || '').toLowerCase()
  if (/^(image|font|audio|video)\//.test(m)) return true
  return /\.(png|jpe?g|gif|webp|svg|ico|bmp|avif|woff2?|ttf|otf|eot)(\?|$)/i.test(String(url || ''))
}

/**
 * 是否为视频/音频类媒体资源（受独立开关 inlineVideo 控制，默认不内联）。
 * 这类资源体积大、内联会显著撑大单文件；图片/字体仍由 inlineMedia 控制。
 */
export function isVideoMediaResource(url, mimeType) {
  const m = String(mimeType || '').toLowerCase()
  if (/^(video|audio)\//.test(m)) return true
  return /\.(mp4|m4v|mov|webm|ogv|ogg|avi|mkv|flv|wmv|mp3|wav|m4a|aac|flac|opus)(\?|$)/i.test(String(url || ''))
}

/**
 * 剥离快照里不参与渲染的死重量：隐藏的大 <textarea> 文本（站点把 CSS/JSON 塞进去）
 * 与 HTML 注释。两者都不会显示在 iframe 里，却可能占到单帧体积的一半以上。
 * 只删「明确隐藏或超大」的 textarea，普通输入框内容一律保留；注释里若出现
 * data-ck 标记（回放占位依赖）则保留。返回计数，导出端显式标注，绝不静默吞没。
 */
export function stripNonRenderingBlocks(html) {
  let hiddenBlocksDropped = 0
  let commentsDropped = 0
  const out = String(html == null ? '' : html)
    .replace(/<textarea\b([^>]*)>([\s\S]*?)<\/textarea\s*>/gi, (tag, attrs, content) => {
      const hidden = /display\s*:\s*none|visibility\s*:\s*hidden|\bhidden\b/i.test(attrs)
      if (content.length > 8 * 1024 && (hidden || content.length > 50 * 1024)) {
        hiddenBlocksDropped++
        return '<textarea' + attrs + '><!-- 隐藏文本已省略：不参与渲染 --></textarea>'
      }
      return tag
    })
    .replace(/<!--[\s\S]*?-->/g, (comment) => {
      if (/data-ck-|已省略/i.test(comment)) return comment
      commentsDropped++
      return ''
    })
  return { html: out, hiddenBlocksDropped, commentsDropped }
}

/**
 * 回放前给快照补 base 与少量「可见性兜底」样式。
 * 站点脚本已被剔除，很多页面依赖 JS 才移除隐藏样式；回放器默认让内容可见，
 * 同时把 img/svg/video 限宽，避免横向撑满导致看起来像空白页。
 */
export function prepareSnapshotForReplay(html, baseUrl) {
  let s = String(html == null ? '' : html)
  const base = absolutizeUrl(baseUrl || '', 'http://localhost/') || 'http://localhost/'
  const inject = '<base href="' + escapeHtmlAttribute(base) + '">' +
    '<style data-ck-replay="1">' +
    'html,body{height:auto!important;min-height:100%!important;overflow:visible!important;visibility:visible!important;opacity:1!important}' +
    'img,svg,video,canvas{max-width:100%!important;height:auto!important}' +
    '[data-ck-unsupported]{display:block!important;margin:8px;padding:8px;border:1px dashed #f59e0b;background:#fffbeb;color:#92400e;font:12px/1.5 monospace}' +
    '</style>'
  if (/<head\b/i.test(s)) return s.replace(/<head\b[^>]*>/i, (tag) => tag + inject)
  if (/<html\b/i.test(s)) return s.replace(/<html\b[^>]*>/i, (tag) => tag + '<head>' + inject + '</head>')
  return inject + s
}

/**
 * 纯文本兜底：去掉站点内联/外链样式，只留 DOM 与内联 data URI。
 * 旧导出文件被截断在 <style> 中时，浏览器解析不到 body；去掉样式后正文至少可见。
 */
export function stripStylesForReplay(html) {
  return String(html == null ? '' : html)
    .replace(/<style\b[^>]*>[\s\S]*?<\/style>/gi, '')
    .replace(/<link\b[^>]*\brel\s*=\s*["']?stylesheet["']?[^>]*>/gi, '')
    .replace(/\sstyle\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)/gi, '')
}

/** 由 CDP type / MIME / 扩展名推导 Network 面板的资源类型。 */
export function networkType(record) {
  const r = record || {}
  const type = String(r.type || '').toLowerCase()
  if (type && type !== 'other') return type
  const mime = String(r.mimeType || '').toLowerCase()
  const url = String(r.url || '').split(/[?#]/)[0]
  if (/text\/html|application\/xhtml/.test(mime) || /\.html?$/.test(url)) return 'document'
  if (/text\/css/.test(mime) || /\.css$/.test(url)) return 'stylesheet'
  if (/^image\//.test(mime) || /\.(png|jpe?g|gif|webp|svg|ico|bmp|avif)$/i.test(url)) return 'image'
  if (/^font\/|application\/font/.test(mime) || /\.(woff2?|ttf|otf|eot)$/i.test(url)) return 'font'
  if (/^video\/|^audio\//.test(mime)) return 'media'
  if (/javascript|application\/json|text\/xml/.test(mime)) return 'script'
  if (/\.js$/.test(url)) return 'script'
  if (/xhr|fetch/i.test(String(r.initiator && r.initiator.type || ''))) return 'xhr'
  return 'other'
}

/**
 * Network 面板过滤：时间窗 + 文本 + method/status/type + 未捕获开关。
 * 返回过滤后的新数组，不修改源数据；UI 必须展示这个结果，而不是只显示条数。
 */
export function filterNetworkRecords(records, options) {
  const opts = options || {}
  const cursorT = Number(opts.cursorT) || 0
  const mode = opts.timeMode || 'upto'
  const windowMs = Number(opts.windowMs) > 0 ? Number(opts.windowMs) : 1000
  const q = String(opts.query || '').trim().toLowerCase()
  const method = String(opts.method || '').toUpperCase()
  const status = String(opts.status || '')
  const type = String(opts.type || '')
  const headers = (r) => {
    const all = Object.assign({}, r.requestHeaders || {}, r.responseHeaders || {})
    return Object.keys(all).map((k) => k + ':' + all[k]).join(' ')
  }
  return (records || []).filter((r) => {
    const t = Number(r && r.t) || 0
    if (mode === 'upto' && t > cursorT) return false
    if (mode === 'window' && Math.abs(t - cursorT) > windowMs) return false
    if (opts.unreachableOnly && !(r && r.unreachable)) return false
    if (method && String(r.method || '').toUpperCase() !== method) return false
    if (type && networkType(r) !== type) return false
    if (status) {
      const s = Number(r.status) || 0
      if (status === '0' && s !== 0) return false
      if (status === '2xx' && (s < 200 || s >= 300)) return false
      if (status === '3xx' && (s < 300 || s >= 400)) return false
      if (status === '4xx' && (s < 400 || s >= 500)) return false
      if (status === '5xx' && (s < 500 || s >= 600)) return false
    }
    if (q) {
      const hay = [
        r.url, r.method, r.status, r.mimeType, r.reason, r.requestBody, r.responseBody,
        networkType(r), r.requestId, headers(r)
      ].join(' ').toLowerCase()
      if (hay.indexOf(q) === -1) return false
    }
    return true
  })
}

/**
 * 回放时隐藏「未捕获内容」的样式：采集端把 iframe/object/embed 替换为
 * [data-ck-unsupported] 占位块，旧快照里也可能残留这些原始标签。
 * 重复属性选择器是为了提高优先级，盖过 prepareSnapshotForReplay 的显示兜底样式。
 */
export function hideUncapturedStyle() {
  // 同源 iframe 已序列化到 srcdoc 并带 data-ck-frame，属于已捕获内容，不能被隐藏。
  // 仅隐藏未捕获占位块、未带捕获标记的残留 iframe/object/embed/frame。
  return '<style data-ck-hide-uncaptured="1">' +
    '[data-ck-unsupported][data-ck-unsupported],iframe:not([data-ck-frame]),object,embed,frame{display:none!important}' +
    '</style>'
}

/**
 * 毫秒转人类可读时刻/时长：<1s 直接 ms，否则 mm:ss.mmm（超过一小时补 h:）。
 * 回放器与单测共用这一份实现，避免两处口径不一致。
 */
export function formatDuration(ms) {
  const n = Number(ms)
  if (!isFinite(n)) return '—'
  const v = Math.max(0, Math.round(n))
  if (v < 1000) return v + 'ms'
  const m = Math.floor(v / 60000)
  const s = Math.floor((v % 60000) / 1000)
  const r = v % 1000
  const tail = String(s).padStart(2, '0') + '.' + String(r).padStart(3, '0')
  if (m >= 60) return Math.floor(m / 60) + ':' + String(m % 60).padStart(2, '0') + ':' + tail
  return m + ':' + tail
}
