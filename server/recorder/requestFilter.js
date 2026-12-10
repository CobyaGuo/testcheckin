// server/recorder/requestFilter.js — 请求拦截规则（纯函数，供 Playwright / CDP 双引擎复用）
//
// 用途：录制时 block 第三方统计 / 埋点 / 广告等拖慢速度的请求。规则来自 UI 的多行文本，
// 每行一条，支持三种写法：
//   · 子串：google-analytics         —— URL 含该子串即拦截（大小写不敏感）
//   · 通配：*://*.doubleclick.net/*  —— * 匹配任意字符，? 匹配单个字符
//   · 注释：# 开头或空行忽略
// 同时内置一组常见统计域名快捷项，UI 可一键填入，但默认不启用、用户可完全自定义。

/** 常见第三方统计 / 埋点 / CDN 域名快捷规则（UI 一键填入用，不默认启用）。 */
export const COMMON_BLOCK_RULES = [
  'google-analytics.com',
  'googletagmanager.com',
  'googletagservices.com',
  'doubleclick.net',
  'analytics.google.com',
  'hm.baidu.com',
  'cnzz.com',
  'umeng.com',
  'sentry.io',
  'clarity.ms',
  'bat.bing.com',
  'connect.facebook.net'
]

/**
 * 解析多行规则文本为规则数组。忽略空行与 # 注释，去重，限制 200 条防止误配。
 * @param {string} text 多行文本
 * @returns {string[]}
 */
export function parseBlockRules(text) {
  const out = []
  const seen = new Set()
  for (const raw of String(text || '').split(/[\r\n,;]+/)) {
    const line = raw.trim()
    if (!line || line.startsWith('#')) continue
    const key = line.toLowerCase()
    if (seen.has(key)) continue
    seen.add(key)
    out.push(line)
    if (out.length >= 200) break
  }
  return out
}

/** 把 glob 规则转成正则；无通配符时按子串匹配。规则大小写不敏感。 */
function ruleToMatcher(rule) {
  const escaped = String(rule).replace(/[.+^${}()|[\]\\]/g, '\\$&')
    .replace(/\*/g, '.*')
    .replace(/\?/g, '.')
  const globLike = String(rule).includes('*') || String(rule).includes('?')
  return globLike ? new RegExp('^' + escaped + '$', 'i') : new RegExp(escaped, 'i')
}

/**
 * 判断 URL 是否命中任一规则。
 * @param {string} url
 * @param {string[]} rules parseBlockRules 的结果
 * @returns {boolean}
 */
export function isBlockedUrl(url, rules) {
  if (!Array.isArray(rules) || !rules.length) return false
  const u = String(url || '')
  if (!u) return false
  for (const rule of rules) {
    try { if (ruleToMatcher(rule).test(u)) return true } catch (e) { /* 坏规则跳过 */ }
  }
  return false
}

/**
 * 生成供 CDP Network.setBlockedURLs 使用的通配模式数组。
 * CDP 只支持 * 通配，不支持子串 —— 无通配符的规则补成 "*规则*"。
 */
export function toCdpBlockedUrls(rules) {
  const out = []
  for (const rule of (Array.isArray(rules) ? rules : [])) {
    const r = String(rule).trim()
    if (!r) continue
    out.push(/[*?]/.test(r) ? r : '*' + r + '*')
  }
  return out
}
