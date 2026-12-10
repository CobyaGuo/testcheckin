// server/recorder/profileDir.js — 录制用「用户数据目录」解析（纯函数，便于单测）
//
// 两种模式：
//   临时隔离（默认）：每次启动新建临时目录、结束即删——干净、无登录态残留。
//   持久化 user dir（用户勾选）：用指定目录复用登录态 / Cookie，结束时【绝不删除】。
// 本模块只做路径解析与「是否由本程序创建」判定，不触碰文件系统，安全策略集中在调用方。

import os from 'node:os'
import path from 'node:path'

/** 按操作系统与浏览器通道给出「系统默认用户数据目录」候选路径（用于 UI 预填）。 */
export function defaultProfileDirs() {
  const home = os.homedir()
  if (process.platform === 'win32') {
    const local = process.env.LOCALAPPDATA || path.join(home, 'AppData', 'Local')
    return {
      msedge: path.join(local, 'Microsoft', 'Edge', 'User Data'),
      chrome: path.join(local, 'Google', 'Chrome', 'User Data')
    }
  }
  if (process.platform === 'darwin') {
    return {
      msedge: path.join(home, 'Library', 'Application Support', 'Microsoft Edge'),
      chrome: path.join(home, 'Library', 'Application Support', 'Google', 'Chrome')
    }
  }
  return {
    msedge: path.join(home, '.config', 'microsoft-edge'),
    chrome: path.join(home, '.config', 'google-chrome')
  }
}

/** 根据 channel 取系统默认 profile 路径；未知 channel 回退 msedge。 */
export function systemDefaultUserDataDir(channel) {
  const dirs = defaultProfileDirs()
  return dirs[channel] || dirs.msedge
}

/** 路径归一化：去首尾空白与引号、统一分隔符、去末尾斜杠、转小写（仅用于比较）。 */
function normDir(p) {
  return String(p || '').trim().replace(/^["']|["']$/g, '').replace(/[\\/]+$/, '')
    .replace(/\\/g, '/').toLowerCase()
}

/**
 * 用户填的是否是「系统默认 profile 目录」。
 * Chrome 136+ / 新版 Edge 禁止对默认数据目录做远程调试（会报
 * "DevTools remote debugging requires a non-default data directory"），
 * 因此识别出来后必须派生到兄弟目录再启动。
 */
export function isDefaultProfileDir(dir, channel) {
  const target = normDir(dir)
  if (!target) return false
  const defaults = defaultProfileDirs()
  return Object.values(defaults).some((d) => normDir(d) === target)
}

/**
 * 由系统默认 profile 派生一个「非默认」的专用录制目录：同父目录、名字加后缀。
 * Windows 示例：...\Google\Chrome\User Data → ...\Google\Chrome\User Data - checkin 录制
 * 这样既满足 Chrome 的非默认目录要求，又与浏览器默认 profile 同级、便于用户理解。
 */
export function deriveRecorderProfileDir(dir, channel) {
  const clean = String(dir || '').trim().replace(/^["']|["']$/g, '')
  const base = clean.replace(/[\\/]+$/, '')
  const name = path.basename(base)
  return path.join(path.dirname(base), name + ' - checkin 录制')
}

/**
 * 录制实际应使用的 user data dir：
 *   默认目录 → 专用派生目录（避免 Chrome 拒绝调试）；自定义目录 → 原样保留。
 * 返回 { dir, derived, source }，derived 表示是否被改写。
 */
export function effectiveUserDataDir(dir, channel) {
  const clean = String(dir || '').trim()
  if (isDefaultProfileDir(clean, channel)) {
    return { dir: deriveRecorderProfileDir(clean, channel), derived: true, source: clean }
  }
  return { dir: clean, derived: false, source: clean }
}

/**
 * 解析本次录制实际使用的 user data dir。
 * 返回 { persistent, dir, own }：
 *   persistent = 是否用户显式要求持久化（勾选 useUserDataDir）
 *   dir        = 目标目录；持久化时用传入 dir（空则由调用方回退到系统默认）
 *   own        = 目录是否由本程序创建——只有 own=true 才允许结束删除。
 * 铁律：persistent=true ⇒ own 恒为 false，任何情况下都不删除用户的目录。
 */
export function resolveUserDataDir(opts) {
  const o = opts || {}
  const persistent = o.useUserDataDir === true
  if (persistent) {
    return { persistent: true, dir: String(o.userDataDir || ''), own: false }
  }
  return { persistent: false, dir: '', own: true }
}

/**
 * 把浏览器启动的原始错误压缩成可执行的中文提示。
 * Playwright 失败时把整条命令行与逐行 pid 日志塞进 message，用户看不到真正原因；
 * 这里提取关键字，给出「目录被占用 / 通道不匹配 / 权限不足」等明确指引。
 * 返回空串表示不是已知模式，调用方应保留原始错误。
 */
export function explainUserDataDirError(message, channel, dir) {
  const s = String(message || '')
  const ch = String(channel || 'msedge')
  const name = ch === 'chrome' ? 'Chrome' : 'Edge'
  const where = String(dir || '该用户目录')
  if (/already in use|singleton|already running|lock file|another (?:instance|process)|profile.*in use/i.test(s)) {
    return '用户目录正被另一个浏览器实例占用：请先关闭所有 ' + name +
      ' 窗口（含后台进程）再录制，或换一个专用目录。目录：' + where
  }
  // 退出码 21 / 目标页立即关闭，常见于用 Chrome 打开 Edge 的 profile（或反之）、
  // 或该目录被另一个进程持有锁；两类都给出同一条可操作指引。
  if (/exitCode=21|Target page, context or browser has been closed/i.test(s)) {
    return '用户目录启动失败：该目录可能正被另一个浏览器占用，或与所选浏览器通道不匹配' +
      '（' + name + ' 用了别的浏览器的 profile）。请关闭对应浏览器、确认通道与目录一致，' +
      '或换一个专用目录。目录：' + where
  }
  // Chrome 136+ / 新版 Edge 明确禁止对「默认数据目录」做远程调试。此时浏览器进程
  // 已启动、只是拒绝调试端点，所以 CDP 侧表现为「已启动但拿不到页面端点」，
  // Playwright 侧表现为 launchPersistentContext 超时。给出针对性提示。
  if (/non-default data directory|requires a non-default|default data directory/i.test(s)) {
    return '浏览器禁止对「系统默认用户目录」做调试录制（新版 Chrome/Edge 的安全限制）。' +
      '请关闭「使用用户数据目录」开关改用临时目录，或换一个自定义目录（不要用浏览器默认 profile）。' +
      '当前目录：' + where
  }
  if (/ENOENT|no such file|找不到|does not exist/i.test(s)) {
    return '用户目录不存在：' + where + '（请先创建，或清空输入框使用系统默认目录）'
  }
  if (/EACCES|EPERM|permission denied|access is denied/i.test(s)) {
    return '没有用户目录的访问权限：' + where + '（请换一个当前用户可写的目录）'
  }
  return ''
}
