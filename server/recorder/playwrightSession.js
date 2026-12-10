// server/recorder/playwrightSession.js — 边操作边生成 trace 的录制会话
//
// 直接在当前进程启动 Playwright browser + context：
//   - start() 时 openPage 之前就 context.tracing.start()，操作过程实时写盘；
//   - context._showRecorder() 若当前 Playwright 版本提供，则显示官方录制面板并产出脚本；
//     该 API 是 Playwright 私有接口，版本间可能缺失/改名，缺失时降级为纯 tracing 录制；
//   - stop() 只调用 tracing.stop({ path }) 封口，毫秒级完成，不再从头重放脚本。
// 这样停止等待与录制时长无关，也不用担心长脚本重放失败。
// 本模块只依赖 playwright（devDependency，本机方案随 Node 服务一起安装）。

import { chromium } from 'playwright'
import { spawn } from 'node:child_process'
import { createRequire } from 'node:module'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { cleanTraceVisibility } from './traceClean.js'
import { explainUserDataDirError } from './profileDir.js'
import { parseBlockRules, isBlockedUrl } from './requestFilter.js'

// 项目是 ESM（type:module），但 playwright/cli.js 是 CommonJS；用 createRequire 解析其路径。
const require = createRequire(import.meta.url)

/** 生成会话 ID，沿用旧格式便于前端复用。 */
function newId() {
  return 'rec-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 8)
}

/** 干净删除临时目录（仅本模块在 os.tmpdir 下自建的目录）。 */
function safeRm(dir) {
  try { if (dir && dir.startsWith(os.tmpdir())) fs.rmSync(dir, { recursive: true, force: true }) } catch (e) {}
}

/**
 * 录制会话：持有 browser/context，tracing 从 start 起持续写盘，stop 只封口。
 * 显式区分状态，任何关键步骤失败都抛错，不静默产出残缺 trace。
 */
export class PlaywrightSession {
  constructor(id, opts) {
    this.id = id
    this.opts = opts || {}
    this.tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'ck-pwtrace-'))
    this.traceDir = path.join(this.tmpDir, 'traces')
    this.scriptFile = path.join(this.tmpDir, 'recorded.js')
    this.traceFile = path.join(this.tmpDir, 'trace.zip')
    this.browser = null
    this.context = null
    this.state = 'starting'
    this.result = null
    this.startedAt = Date.now()
    this.initialNavError = ''
    this.actionProbe = false
  }

  async start() {
    fs.mkdirSync(this.traceDir, { recursive: true })
    // 反自动化检测（默认开启）：很多站点会拦截 navigator.webdriver=true 的浏览器。
    // 实测单靠去掉 --enable-automation 无效（CDP 连接本身就会设 webdriver），
    // 必须用 --disable-blink-features=AutomationControlled 关掉底层标志，
    // 再删掉 Navigator.prototype.webdriver，让 'webdriver' in navigator 也为 false。
    this.stealth = this.opts.stealth !== false
    // 超时（毫秒）：同时作用于 launch、context 默认动作与导航，UI 可调。
    // 解析成有限正整数，非法值回退 30s，避免 NaN/负数让 Playwright 抛怪错。
    const parsedTimeout = Number(this.opts.timeoutMs)
    this.timeoutMs = Number.isFinite(parsedTimeout) && parsedTimeout > 0
      ? Math.floor(parsedTimeout)
      : 30000
    // 录制窗口最大化：--start-maximized 让浏览器窗口铺满屏幕；
    // 必须配合 context 的 viewport:null，否则默认 1280×720 viewport 会让窗口显示成固定尺寸。
    this.maximized = this.opts.maximized !== false
    const launchOpts = {
      channel: this.opts.channel || undefined,
      headless: this.opts.headless === true,
      tracesDir: this.traceDir,
      timeout: this.timeoutMs,
      args: []
    }
    if (this.maximized) launchOpts.args.push('--start-maximized')
    if (this.stealth) {
      // 去掉窗口顶部「正受到自动测试软件控制」提示条；真正的隐藏靠下面的 blink 参数。
      launchOpts.ignoreDefaultArgs = ['--enable-automation']
      launchOpts.args.push('--disable-blink-features=AutomationControlled')
    }
    // 手动指定可执行路径时优先用它，且不传 channel（两者互斥）。
    if (this.opts.executablePath) {
      delete launchOpts.channel
      launchOpts.executablePath = this.opts.executablePath
    }

    // 持久化 user data dir：用 launchPersistentContext 复用用户自己的 profile（登录态 / Cookie）。
    // 关键差异：它【直接返回 context】，且该 context 关闭即关闭浏览器；不存在独立 browser 引用。
    // 绝不删除这个目录——它是用户数据，本程序只在临时 trace 目录上做清理。
    this.persistent = this.opts.useUserDataDir === true && !!this.opts.userDataDir
    const contextOpts = {}
    // 最大化窗口需要 viewport:null（跟随系统窗口尺寸），否则 Playwright 会强制固定视口。
    if (this.maximized) contextOpts.viewport = null

    if (this.persistent) {
      // 持久化模式的 context 选项需与 launch 选项一起传给 launchPersistentContext。
      const persistentOpts = Object.assign({}, launchOpts, contextOpts)
      try {
        this.context = await chromium.launchPersistentContext(this.opts.userDataDir, persistentOpts)
      } catch (e) {
        // 原始错误是一大段命令行 + pid 日志，用户看不出「目录被占用 / 通道不匹配」。
        // 换成可执行中文提示，并把原始错误保留在 cause 便于排查。
        const hint = explainUserDataDirError(e && e.message, this.opts.channel, this.opts.userDataDir)
        if (hint) {
          const err = new Error(hint)
          err.cause = e
          throw err
        }
        throw e
      }
    } else {
      this.browser = await chromium.launch(launchOpts)
      if (this.stealth && this.opts.headless === true) {
        // 无头 UA 含 HeadlessChrome，换成普通 Chrome（探测在 tracing.start 之前，不进 trace）。
        // 仅临时 context 模式探测：持久模式没有独立 browser.newContext()，跳过即可。
        try {
          const probe = await this.browser.newContext()
          try {
            const probePage = await probe.newPage()
            const ua = await probePage.evaluate(() => navigator.userAgent)
            if (/HeadlessChrome\//.test(ua)) contextOpts.userAgent = ua.replace('HeadlessChrome/', 'Chrome/')
          } finally { await probe.close() }
        } catch (e) { /* UA 探测失败不影响录制，保留原样即可 */ }
      }
      this.context = await this.browser.newContext(contextOpts)
    }
    // 页面操作与导航统一用 UI 设置的超时，避免慢站点 30s 默认超时误判失败。
    this.context.setDefaultTimeout(this.timeoutMs)
    this.context.setDefaultNavigationTimeout(this.timeoutMs)
    // 请求过滤：block 第三方统计 / 埋点等拖慢速度的请求。必须在 tracing.start 之前注册，
    // 让被拦截的请求也体现在 trace 网络面板里（abort 会记为失败，用户可核对）。
    this.blockRules = parseBlockRules(this.opts.blockPatterns)
    this.blockedCount = 0
    if (this.blockRules.length) {
      await this.context.route('**/*', (route) => {
        try {
          if (isBlockedUrl(route.request().url(), this.blockRules)) {
            this.blockedCount++
            return route.abort('blockedbyclient')
          }
          return route.continue()
        } catch (e) {
          return route.continue() // 过滤异常绝不阻断正常请求
        }
      })
    }
    if (this.stealth) {
      // 真人浏览器根本没有 navigator.webdriver 属性；delete 比 defineProperty 更彻底。
      await this.context.addInitScript(() => {
        try { delete Navigator.prototype.webdriver } catch (e) {}
      })
    }

    // 关键：先开 tracing，再显示 recorder 面板与初始页面，保证首个动作也进 trace。
    await this.context.tracing.start({
      screenshots: true,
      snapshots: true,
      screencast: true,
      sources: true,
      title: '页面录制'
    })
    // _showRecorder 是 Playwright 私有 API：部分版本没有该方法，或调用方式与版本不匹配。
    // 它只负责「录制面板 + 脚本文件」，真正的录制数据由 tracing 采集，缺它不影响回放。
    // 因此做特性检测：没有就降级为纯 trace 录制，绝不因为私有 API 让整个启动失败。
    this.recorderPanel = false
    this.recorderPanelError = ''
    if (typeof this.context._showRecorder === 'function') {
      try {
        await this.context._showRecorder({
          language: 'javascript',
          mode: 'recording',
          outputFile: this.scriptFile,
          handleSIGINT: false
        })
        this.recorderPanel = true
      } catch (e) {
        this.recorderPanelError = String(e && e.message || e)
      }
    }

    // 手动操作打点：官方 trace 的 action / DOM snapshot 只跟随 Playwright API 调用，
    // 而用户在录制窗口里用鼠标键盘操作不会被记录，回放就只剩 screencast 帧。
    // 注入监听把真实 DOM 操作转成 locator.count() 调用，让 tracing 记录带 selector 的
    // action 并采集前后 snapshot，viewer 左侧/中间才有内容。
    await this.installActionProbe()

    // 打开起始页：recorder 面板可能已占用 pages[0]，取最后一个空白页或新开一页。
    const pages = this.context.pages()
    const page = pages[pages.length - 1] || await this.context.newPage()
    // 起始网址是「尽力而为」：录制真源是 tracing，窗口已开、trace 已在录。
    // 导航失败（认证错误/超时/DNS/证书等）不该让整个启动失败——用户可在地址栏自行导航。
    this.initialNavError = ''
    if (this.opts.url && /^https?:\/\//i.test(this.opts.url)) {
      try {
        await page.goto(this.opts.url)
      } catch (e) {
        this.initialNavError = String(e && e.message || e).split('\n')[0]
      }
    }
    this.state = 'recording'
    return this.snapshot()
  }

  /**
   * 把用户在录制窗口里的真实操作打点进 trace。
   * tracing 的 action 与 DOM snapshot 由 Playwright API 调用驱动，手动点击/输入不会产生，
   * 回放时只剩 screencast 帧（顶部有快照、左侧 action 空、中间渲染空）。
   * 这里在页面注入监听，把 click/input/change/submit/Enter 回传，再调用 locator.click({trial:true})
   * 触发 tracing 记录语义清晰的 action（viewer 显示 "Click" + selector）与 before/action/after
   * 三段 frame-snapshot——中间渲染区因此有 DOM 快照。trial 只做可操作性校验、不真正点击，
   * 无副作用；timeout 设短，避免元素已消失时长时间挂起。
   * 不用 locator.count()：它记为 queryCount，viewer 里 action 全是 "Query count" 且缺少 action 段快照。
   * 打点失败绝不影响录制主流程。
   */
  async installActionProbe() {
    if (this.opts.actionProbe === false || !this.context) return false
    try {
      await this.context.exposeBinding('__ckActionProbe', async (source, info) => {
        try {
          const page = source && source.page
          if (!page) return
          const selector = info && info.selector
          // 绝不能带 force:true：实测 force 会让 trial click 真的派发点击事件，
          // 而打点监听在捕获阶段，于是「真人点一次 → binding 再点一次 → 又触发打点」
          // 形成无限循环，点 <a> 时表现为页面不断跳转。纯 trial 只做可操作性检查，
          // 不派发 click，且仍能在 trace 里产生语义 action + before/action/after 快照。
          if (selector) await page.locator(selector).first().click({ trial: true, timeout: 1500 })
          else await page.evaluate(() => 0)
        } catch (e) { /* 打点失败不影响录制 */ }
      })
      await this.context.addInitScript(() => {
        try {
          if (window.__ckActionProbeInstalled) return
          window.__ckActionProbeInstalled = true
          let last = 0
          const describe = (el) => {
            if (!el || el.nodeType !== 1 || typeof CSS === 'undefined') return ''
            try {
              const tag = el.tagName.toLowerCase()
              const id = el.id ? '#' + CSS.escape(el.id) : ''
              const cls = typeof el.className === 'string' && el.className.trim()
                ? '.' + el.className.trim().split(/\s+/).slice(0, 2).map(CSS.escape).join('.')
                : ''
              return tag + id + cls
            } catch (e) { return '' }
          }
          const send = (kind, el, throttleMs) => {
            const now = Date.now()
            if (throttleMs && now - last < throttleMs) return
            last = now
            try { window.__ckActionProbe({ kind, selector: describe(el) }) } catch (e) {}
          }
          document.addEventListener('click', (e) => send('click', e.target, 250), true)
          document.addEventListener('input', (e) => send('input', e.target, 500), true)
          document.addEventListener('change', (e) => send('change', e.target, 250), true)
          document.addEventListener('submit', (e) => send('submit', e.target, 250), true)
          document.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') send('keydown:Enter', e.target, 250)
          }, true)
        } catch (e) { /* 注入失败不影响被测页面 */ }
      })
      this.actionProbe = true
    } catch (e) {
      this.actionProbe = false
    }
    return this.actionProbe
  }

  snapshot() {
    return {
      id: this.id,
      state: this.state,
      url: this.opts.url || '',
      browser: this.opts.channel || (this.opts.executablePath ? 'custom' : 'chromium'),
      stealth: this.stealth === true,
      maximized: this.maximized === true,
      persistent: this.persistent === true,
      userDataDir: this.persistent ? String(this.opts.userDataDir || '') : '',
      timeoutMs: this.timeoutMs,
      recorderPanel: this.recorderPanel === true,
      actionProbe: this.actionProbe === true,
      blockRules: (this.blockRules || []).length,
      blockedCount: this.blockedCount || 0,
      initialNavError: this.initialNavError || '',
      startedAt: this.startedAt,
      scriptBytes: fs.existsSync(this.scriptFile) ? fs.statSync(this.scriptFile).size : 0,
      result: this.result
    }
  }

  /** 导航：有 context 后可直接导航到最后一页；无有效 URL 时显式报错。 */
  async navigate(url) {
    if (this.state !== 'recording' || !this.context) throw new Error('会话未在录制中')
    if (!/^https?:\/\//i.test(String(url || ''))) throw new Error('无效网址，需以 http:// 或 https:// 开头')
    const pages = this.context.pages()
    const page = pages[pages.length - 1] || await this.context.newPage()
    await page.goto(url)
    return { url, note: '已在录制窗口导航到该网址' }
  }

  /** 停止：只封口 trace 并关闭浏览器，不再重放脚本。 */
  async stop() {
    if (this.state !== 'recording') throw new Error('会话未在录制中')
    this.state = 'finalizing'
    const t0 = Date.now()
    try {
      await this.context.tracing.stop({ path: this.traceFile })
    } catch (e) {
      this.state = 'recording'
      throw new Error('trace 封口失败：' + (e && e.message || e))
    }
    try { await this.context.close() } catch (e) {}
    // 持久模式下 launchPersistentContext 直接返回 context、无独立 browser 引用；关闭 context 即关闭浏览器。
    if (this.browser) { try { await this.browser.close() } catch (e) {} }
    if (!fs.existsSync(this.traceFile)) throw new Error('封口完成但未生成 trace.zip')
    // 导航瞬间的快照可能带着页面尚未解除的 body visibility:hidden，
    // Trace Viewer 默认选中首个 action 就会整片空白。封口后原地清理，
    // 失败只告警，不影响录制结果。
    const visibilityClean = cleanTraceVisibility(this.traceFile)
    const bytes = fs.statSync(this.traceFile).size
    if (bytes < 500) throw new Error('trace.zip 异常过小（' + bytes + 'B），可能没有录到内容')
    const script = fs.existsSync(this.scriptFile) ? fs.readFileSync(this.scriptFile, 'utf8') : ''
    this.state = 'done'
    this.result = {
      traceBytes: bytes,
      visibilityClean,
      scriptBytes: Buffer.byteLength(script, 'utf8'),
      script: script,
      stopMs: Date.now() - t0,
      durationMs: Date.now() - this.startedAt
    }
    return this.snapshot()
  }

  tracePath() { return this.traceFile }

  async abort() {
    try { if (this.context) await this.context.close() } catch (e) {}
    try { if (this.browser) await this.browser.close() } catch (e) {}
    this.state = 'aborted'
    // 只删本程序的临时 trace 目录；持久 userDataDir 是用户数据，绝不触碰。
    safeRm(this.tmpDir)
  }

  dispose() {
    if (this.state !== 'done') safeRm(this.tmpDir)
  }
}

export function createSession(opts) {
  return new PlaywrightSession(newId(), opts)
}

/** 健康检查：确认 playwright 与浏览器通道可用，并回显版本/私有 API 能力便于诊断。 */
export function detectChannels() {
  const exe = {
    edge: 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe',
    chrome: 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe'
  }
  // 读取本机实际加载的 playwright 版本；诊断「是否装了 / 装的是哪个版本」。
  let playwrightVersion = 'unknown'
  try {
    playwrightVersion = require('playwright/package.json').version
  } catch (e) {}
  return {
    edge: fs.existsSync(exe.edge),
    chrome: fs.existsSync(exe.chrome),
    playwright: playwrightVersion !== 'unknown',
    playwrightVersion,
    // 显式标记：本机服务已含 _showRecorder 兼容修复（缺失时降级为纯 trace，不阻断启动）。
    showRecorderSafe: true
  }
}

/**
 * 启动官方 trace viewer（带 --port 会在浏览器打开），返回子进程便于前端跳转。
 * traceUrl 可以是本地路径，也支持 HTTP URL——传 HTTP URL 可绕开 `file?path=` 依赖
 * service worker 读本地文件触发的 Local Network Access 限制（见 api.js view 端点）。
 */
export function openTraceViewer(traceUrl, port) {
  const cli = path.join(path.dirname(require.resolve('playwright')), 'cli.js')
  // 必须显式绑 127.0.0.1：show-trace 默认 host=localhost，Windows 上解析成 IPv6 ::1，
  // 而前端返回的 URL 是 127.0.0.1（IPv4），两者不一致会让浏览器连不上 viewer。
  const child = spawn(process.execPath, [cli, 'show-trace', '--port=' + (port || 0), '--host=127.0.0.1', traceUrl], {
    cwd: process.cwd(),
    env: { ...process.env },
    stdio: 'ignore',
    detached: false
  })
  child.unref()
  return child
}
