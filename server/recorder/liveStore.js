// server/recorder/liveStore.js — 录制期增量落盘（NDJSON journal）
//
// 旧实现把 DOM 快照与网络响应体都留在内存，停止时再逐个 CDP 回取/序列化，
// 长录制会出现「停止后卡很久」。这里在事件到达时立即追加到临时文件：
//  - 快照 HTML：变化采集到即写，进程崩溃/重启也还能读到已录内容；
//  - 网络 body：Network.loadingFinished 时即时抓取并写盘（CDP 的 body 会被后续请求淘汰）；
//  - 解析失败的行不静默丢弃，read() 返回 errors 由导出数据显式标注。
// 文件生命周期跟随会话：stop() 导出完成后 dispose，abort() 立即清理。

import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'

export function createLiveStore(prefix = 'ck-live-') {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), prefix))
  const file = path.join(dir, 'events.ndjson')
  const fd = fs.openSync(file, 'a')
  let closed = false

  return {
    dir,
    file,
    /** 同步追加一条事件；不缓冲，保证 stop/崩溃前的数据都在盘上。 */
    append(type, payload) {
      if (closed) return false
      try {
        fs.writeSync(fd, JSON.stringify({ type, payload }) + '\n', 'utf8')
        return true
      } catch (e) {
        return false
      }
    },
    /** 按写入顺序读回全部事件；坏行计入 errors，不静默吞掉。 */
    read() {
      const events = []
      const errors = []
      if (closed && !fs.existsSync(file)) return { events, errors }
      const lines = fs.readFileSync(file, 'utf8').split('\n')
      lines.forEach((line, i) => {
        if (!line.trim()) return
        try { events.push(JSON.parse(line)) }
        catch (e) { errors.push({ line: i + 1, reason: String((e && e.message) || 'JSON 解析失败') }) }
      })
      return { events, errors }
    },
    dispose() {
      if (closed) return
      closed = true
      try { fs.closeSync(fd) } catch (e) { /* 已关闭 */ }
      try { fs.rmSync(dir, { recursive: true, force: true }) } catch (e) { /* 临时目录清理失败不影响录制结果 */ }
    }
  }
}
