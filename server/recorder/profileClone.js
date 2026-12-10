// server/recorder/profileClone.js — 把系统默认 profile 的登录态复制到派生的专用目录
//
// 背景：Chrome 136+ / 新版 Edge 禁止对「默认数据目录」做远程调试，必须换到非默认目录。
// 但用户勾选「使用用户数据目录」的目的就是复用登录态，所以启动前把默认 profile 的
// 关键登录态文件（Cookie / Local Storage / Login Data / Local State 等）复制到派生目录。
//
// 现实限制：Chrome 127+ 对 Cookie 引入了 App-Bound Encryption（密钥绑定原始 profile 路径），
// 复制到新目录后部分站点登录态可能失效；且浏览器运行时 Cookie 文件被占用无法复制。
// 因此这里【尽力而为】：逐个文件 try/catch，失败只记录、不阻断启动；并通过返回值告知调用方，
// 由 UI 提示用户「若未登录，请在录制窗口登录一次，之后会复用本目录」。
// 铁律：只写入派生目录，绝不修改 / 删除系统默认 profile。

import fs from 'node:fs'
import path from 'node:path'

// Default 目录里需要复制的登录态文件（单个文件，逐个容错）。
const DEFAULT_FILES = [
  'Preferences',
  'Secure Preferences',
  'Cookies',
  path.join('Network', 'Cookies'),
  'Login Data',
  'Login Data For Account',
  'Web Data',
  'Favicons'
]
// 根目录文件：Local State 含 os_crypt 加密密钥，Cookie 解密依赖它。
const ROOT_FILES = ['Local State']
// 需要递归复制的目录（Local/Session Storage 里的站点登录 token）。
const DEFAULT_DIRS = ['Local Storage', 'Session Storage']

const MAX_DIR_BYTES = 200 * 1024 * 1024 // 目录复制总量上限，避免把整个 profile 拖进来

function copyFileIfExists(src, dst, result) {
  try {
    if (!fs.existsSync(src) || !fs.statSync(src).isFile()) return
    fs.mkdirSync(path.dirname(dst), { recursive: true })
    fs.copyFileSync(src, dst)
    result.files++
  } catch (e) {
    result.skipped.push(path.basename(src) + '（' + String(e && e.code || e.message || e) + '）')
  }
}

function copyDirLimited(src, dst, result, budget) {
  try {
    if (!fs.existsSync(src) || !fs.statSync(src).isDirectory()) return
    const walk = (s, d) => {
      let entries
      try { entries = fs.readdirSync(s, { withFileTypes: true }) } catch (e) { return }
      for (const ent of entries) {
        if (budget.used >= MAX_DIR_BYTES) { result.truncated = true; return }
        const sp = path.join(s, ent.name)
        const dp = path.join(d, ent.name)
        try {
          if (ent.isDirectory()) {
            fs.mkdirSync(dp, { recursive: true })
            walk(sp, dp)
          } else if (ent.isFile()) {
            const st = fs.statSync(sp)
            if (budget.used + st.size > MAX_DIR_BYTES) { result.truncated = true; continue }
            fs.mkdirSync(path.dirname(dp), { recursive: true })
            fs.copyFileSync(sp, dp)
            budget.used += st.size
            result.files++
          }
        } catch (e) {
          result.skipped.push(ent.name + '（' + String(e && e.code || e.message || e) + '）')
        }
      }
    }
    fs.mkdirSync(dst, { recursive: true })
    walk(src, dst)
  } catch (e) {
    result.skipped.push(path.basename(src) + '（' + String(e && e.code || e.message || e) + '）')
  }
}

/**
 * 把源 profile 的登录态复制到目标目录。目标目录若已有 Preferences 视为已初始化，
 * 不重复覆盖（保留用户在专用目录里的后续登录）。
 * @returns {{created:boolean, files:number, skipped:string[], truncated:boolean, error?:string}}
 */
export function seedLoginState(srcProfileDir, dstProfileDir) {
  const result = { created: false, files: 0, skipped: [], truncated: false }
  try {
    const src = String(srcProfileDir || '').trim()
    const dst = String(dstProfileDir || '').trim()
    if (!src || !dst) { result.error = '源/目标目录为空'; return result }
    if (path.resolve(src) === path.resolve(dst)) { result.error = '源与目标相同，拒绝复制'; return result }
    if (!fs.existsSync(src)) { result.error = '系统默认 profile 不存在'; return result }
    const defaultDst = path.join(dst, 'Default')
    const defaultSrc = path.join(src, 'Default')
    // 已初始化：不覆盖，避免冲掉用户后来在专用目录里的登录态。
    if (fs.existsSync(path.join(defaultDst, 'Preferences'))) return result

    fs.mkdirSync(defaultDst, { recursive: true })
    result.created = true
    for (const name of ROOT_FILES) copyFileIfExists(path.join(src, name), path.join(dst, name), result)
    for (const name of DEFAULT_FILES) copyFileIfExists(path.join(defaultSrc, name), path.join(defaultDst, name), result)
    const budget = { used: 0 }
    for (const name of DEFAULT_DIRS) copyDirLimited(path.join(defaultSrc, name), path.join(defaultDst, name), result, budget)
    return result
  } catch (e) {
    result.error = String(e && e.message || e)
    return result
  }
}
