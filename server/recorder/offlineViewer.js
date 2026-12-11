// server/recorder/offlineViewer.js — 用官方 Playwright Trace Viewer 生成单文件离线回放 HTML
//
// 官方 viewer 是 PWA：要求 http(s)、Service Worker、fetch('/contexts')、Playwright zip trace，
// file:// 双击必然拒绝。这里不改它的混淆业务代码，只在打包/加载层做四处改造：
//   1. esbuild 把 ESM 入口与其 chunk 打成一个 classic script（file:// 下可执行）
//   2. patch 唯一一处 snapshotUrl 生成：iframe 靠 location.replace 加载快照，file:// 会 404，
//      改成内联 data URI（重建脚本 + 规范化 DOM 全在 HTML 里）
//   3. 注入 shim：stub ServiceWorker；覆盖 fetch 把 /contexts、/snapshotInfo/、/file/ 导向内存数据；
//      注入 ?trace= 参数让入口进入加载流程
//   4. CSS / 字体 / logo 从随包 viewer-assets/ 冻结副本读取并内联，无任何外部请求
// 数据由 traceConverter.js 把 CDP 录制结构转成官方 contextEntries + 快照映射。

import fs from 'node:fs'
import nodePath from 'node:path'
import { fileURLToPath } from 'node:url'
import { buildOfflineTrace } from './traceConverter.js'
import { traceZipToTrace } from './zipToTrace.js'

const __dirname = nodePath.dirname(fileURLToPath(import.meta.url))

// 官方 viewer 资源是仓库内的冻结副本（版本来源见 LICENSE.snapshot.md），
// 源码运行与打包运行都只读这份副本：不查本地依赖目录，不受本地 Playwright 升级影响。
const VIEWER_DIR = nodePath.join(__dirname, 'viewer-assets')

// HTML 内联脚本陷阱：内容里出现 </script 会被 HTML 解析器提前截断。
const escScript = (s) => String(s).replace(/<\/script/gi, '<\\/script')

let cachedAssets = null

function readAssets() {
  if (cachedAssets) return cachedAssets
  if (!fs.existsSync(VIEWER_DIR)) throw new Error('缺少随包冻结的官方 Trace Viewer 资源：' + VIEWER_DIR)
  // 官方每次 /snapshot/ 响应 = 固定重建脚本前缀 + 规范化 DOM。前缀由 SW 在运行时拼接，
  // 这里存的是从官方真实响应抓取并参数化后的模板（版本来源见同目录 LICENSE.snapshot）。
  const parameterized = fs.readFileSync(nodePath.join(__dirname, 'snapshot-prefix.txt'), 'utf8')
  if (!parameterized.includes('__CK_SNAP_ARGS__')) throw new Error('snapshot 脚本模板缺少参数锚点')

  const css = ['defaultSettingsView.C8BeHuxd.css', 'index.B_TqY17P.css']
    .map((f) => fs.readFileSync(nodePath.join(VIEWER_DIR, f), 'utf8')).join('\n')
    .replace(/url\(\.\/codicon\.DCmgc-ay\.ttf\)/g, 'url(data:font/ttf;base64,__CK_CODICON__)')

  const fontB64 = fs.readFileSync(nodePath.join(VIEWER_DIR, 'codicon.DCmgc-ay.ttf')).toString('base64')
  let logo = ''
  try {
    const svg = fs.readFileSync(nodePath.join(VIEWER_DIR, 'playwright-logo.svg'), 'utf8')
    logo = 'data:image/svg+xml;base64,' + Buffer.from(svg).toString('base64')
  } catch {}

  cachedAssets = { parameterized, css: css.replace(/__CK_CODICON__/g, fontB64), logo }
  return cachedAssets
}

function buildBundle() {
  // bundle 在构建期预生成并随包携带（见 viewer-bundle.js），运行时不依赖 esbuild：
  // 部署目录下的 server 进程没有可用的 esbuild service，运行时打包会报 "service is no longer running"。
  const bundlePath = nodePath.join(__dirname, 'viewer-bundle.js')
  if (!fs.existsSync(bundlePath)) throw new Error('缺少预生成的 viewer-bundle.js，请先运行 npm run build:recorder-viewer')
  const js = fs.readFileSync(bundlePath, 'utf8')
  // 校验 patch 仍在（防止误换成未处理的原始 bundle）
  if (!js.includes('window.__CK_SNAPSHOT_URL__(t2.action.callId')) {
    throw new Error('viewer-bundle.js 未打快照 URL patch')
  }
  return js
}

function buildShim(snapshotPrefix, logo) {
  return `
(function(){
  var D = window.__CK_TRACE__;
  var snapPrefix = ${JSON.stringify(snapshotPrefix)};
  var LOGO = ${JSON.stringify(logo)};
  window.__CK_LOGO_DATA_URI__ = LOGO;
  function json(x){ return new Response(JSON.stringify(x), {status:200, headers:{'Content-Type':'application/json'}}) }
  function html(x){ return new Response(x, {status:200, headers:{'Content-Type':'text/html; charset=utf-8'}}) }
  function b64(s){ return btoa(unescape(encodeURIComponent(s))) }
  function arg(p,k){ try{return new URL(p, location.href).searchParams.get(k)}catch(e){return null} }
  window.__CK_SNAPSHOT_URL__ = function(callId, phase, point){
    var key = callId + '|' + phase;
    var snap = D.snapshots[key] || D.snapshots[callId+'|after'] || D.snapshots[callId+'|before'];
    var dom = snap ? snap.html : '<HTML><BODY></BODY></HTML>';
    var vp = (snap && snap.info && snap.info.viewport) || {width:1280,height:720};
    var args = JSON.stringify(D.themeDataUri||'')+','+JSON.stringify(vp)+','+JSON.stringify(callId)+','+JSON.stringify('undefined');
    var prefix = snapPrefix.replace('__CK_SNAP_ARGS__', args);
    var q = [];
    if (point && point.x != null && point.y != null) { q.push('pointX='+encodeURIComponent(point.x), 'pointY='+encodeURIComponent(point.y)) }
    var hash = q.length ? '#' + q.join('&') : '';
    return 'data:text/html;charset=utf-8;base64,' + b64(prefix + dom) + hash;
  };
  function parseSnapPath(p){
    var m = p.match(/\\/(?:snapshot|snapshotInfo)\\/([^?#]+)/);
    var id = m ? decodeURIComponent(m[1]) : '';
    var phase = arg(p,'phase') || 'after';
    return { id:id, phase:phase };
  }
  var realFetch = window.fetch ? window.fetch.bind(window) : function(){ return Promise.resolve(new Response('',{status:404})) };
  window.fetch = function(input, init){
    var p = typeof input === 'string' ? input : (input && input.url) || '';
    if(p.indexOf('contexts') >= 0) return Promise.resolve(json(D.contextEntries));
    if(p.indexOf('snapshotInfo') >= 0){
      var s = parseSnapPath(p); var meta = D.snapshots[s.id+'|'+s.phase];
      return Promise.resolve(json(meta ? meta.info : {viewport:{width:1280,height:720},url:'',timestamp:0,wallTime:0}));
    }
    if(p.indexOf('/snapshot') >= 0 && p.indexOf('snapshotInfo') < 0){
      var s = parseSnapPath(p); var snap = D.snapshots[s.id+'|'+s.phase];
      var dom = snap ? snap.html : '<HTML><BODY></BODY></HTML>';
      var vp = (snap && snap.info && snap.info.viewport) || {width:1280,height:720};
      var args = JSON.stringify(D.themeDataUri||'')+','+JSON.stringify(vp)+','+JSON.stringify(s.id)+','+JSON.stringify('undefined');
      return Promise.resolve(html(snapPrefix.replace('__CK_SNAP_ARGS__', args) + dom));
    }
    if(p.indexOf('/file/') >= 0){
      var key = decodeURIComponent(p.split('/file/')[1].split('?')[0]);
      var f = D.files && D.files[key];
      if(f) return Promise.resolve(new Response(Uint8Array.from(atob(f.b64),function(c){return c.charCodeAt(0)}), {status:200, headers:{'Content-Type':f.type||'application/octet-stream'}}));
      return Promise.resolve(new Response('', {status:404}));
    }
    if(p.indexOf('ping') >= 0) return Promise.resolve(new Response(''));
    if(LOGO && p.indexOf('playwright-logo.svg') >= 0) return Promise.resolve(new Response(LOGO.slice(logo.indexOf(',')+1), {status:200, headers:{'Content-Type':'image/svg+xml'}}));
    return realFetch(input, init);
  };
  var swStub = { register:function(){return Promise.resolve({})}, addEventListener:function(){},
    removeEventListener:function(){}, controller:{}, oncontrollerchange:null };
  try { Object.defineProperty(navigator,'serviceWorker',{value:swStub, configurable:true}) } catch(e){}
  try {
    var u = new URL(location.href);
    if(!u.searchParams.get('trace')) { u.searchParams.set('trace','offline'); history.replaceState(null,'',u.toString()) }
  } catch(e){}
})();`
}

/**
 * 把已转换好的官方模型数据组装成单文件离线 HTML。
 * @param {object} trace 形如 {contextEntries, snapshots, files, themeDataUri}
 * @param {string} title 标题
 * @returns {string} 单 HTML 全文（同步资源已全部内联）
 */
export function assembleOfficialHtml(trace, title) {
  const assets = readAssets()
  const bundle = buildBundle()
  const shim = buildShim(assets.parameterized, assets.logo)
  // favicon 是浏览器直发请求，不经过 fetch shim：必须改成 data URI，否则 file:// 下必报 404。
  const favicon = assets.logo ? `<link rel="icon" href="${assets.logo}">` : ''
  return `<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
${favicon}
<title>${escScript(String(title).replace(/</g, '&lt;'))}</title>
<style>${assets.css}</style>
<script>window.__CK_TRACE__=${escScript(JSON.stringify(trace))};</script>
<script>${escScript(shim)}</script>
</head><body>
<div id="root"></div>
<script>${bundle}</script>
</body></html>`
}

/**
 * 把录制数据渲染成官方 Trace Viewer 风格的单文件离线 HTML（CDP 自建数据入口）。
 * @param {object} data 录制器导出数据
 * @returns {Promise<string>} 单 HTML 全文（同步资源已全部内联）
 */
export async function buildOfficialReplayHtml(data) {
  const trace = buildOfflineTrace(data)
  return assembleOfficialHtml(trace, 'Recorder Trace · ' + ((data && data.meta && data.meta.url) || 'recording'))
}

/**
 * 把 Playwright 原生 trace.zip 渲染成单文件离线 HTML（zip 入口）。
 * @param {Buffer|Uint8Array|ArrayBuffer} zipBytes trace.zip 字节
 * @param {string} label 标题后缀（通常是 zip 文件名）
 * @returns {string} 单 HTML 全文
 */
export function buildOfficialHtmlFromZip(zipBytes, label) {
  const trace = traceZipToTrace(zipBytes)
  return assembleOfficialHtml(trace, 'Trace · ' + String(label || 'trace.zip'))
}

