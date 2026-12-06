// shared/backend/focusRows.js — Focus 行级同步的纯数据模型
// ----------------------------------------------------------------------------
// 旧口径：整份产品状态 JSON 写进 focus_state(k='app_state') 一行，任何一次编辑
// 都会让同步日志记下整份快照，7 天窗口内日志体积随状态大小 × 编辑次数膨胀。
// 新口径：任务 / 收件箱 / 文件 / 偏好各自成行，写穿只发变化的那一行，server
// 的 sync_changes 因此只保留增量。focus_state 仅作为旧库兼容入口保留。
//
// 本文件是浏览器与 Node server 共用的纯函数：零平台 API、零副作用。

export const FOCUS_ROW_TABLES = Object.freeze(['focus_task', 'focus_inbox', 'focus_file', 'focus_kv'])
export const FOCUS_TABLE_KEYS = Object.freeze({
  focus_task: 'id',
  focus_inbox: 'id',
  focus_file: 'id',
  focus_kv: 'k'
})

const PREF_KEYS = Object.freeze([
  'view', 'projectFilter', 'assigneeFilter', 'tagFilter', 'sort', 'inboxSort',
  'showCompleted', 'showArchived', 'focusMode'
])

function isRecord(v) {
  return !!v && typeof v === 'object' && !Array.isArray(v)
}

function parseJson(text) {
  if (typeof text !== 'string') return null
  try {
    const v = JSON.parse(text)
    return isRecord(v) ? v : null
  } catch (e) { return null }
}

/** 把 Focus 内存快照拆成四张表的行（值统一为 JSON 文本，便于逐行 diff）。 */
export function focusRowMap(state) {
  const out = {
    focus_task: Object.create(null),
    focus_inbox: Object.create(null),
    focus_file: Object.create(null),
    focus_kv: Object.create(null)
  }
  if (!isRecord(state)) return out
  for (const table of ['focus_task', 'focus_inbox', 'focus_file']) {
    const list = table === 'focus_task' ? state.tasks : table === 'focus_inbox' ? state.inbox : state.files
    if (!Array.isArray(list)) continue
    for (const item of list) {
      if (!isRecord(item)) continue
      const id = String(item.id || '')
      if (!id) continue
      out[table][id] = JSON.stringify(item)
    }
  }
  if (isRecord(state.settings)) out.focus_kv.settings = JSON.stringify(state.settings)
  const prefs = Object.create(null)
  for (const key of PREF_KEYS) if (state[key] !== undefined) prefs[key] = state[key]
  out.focus_kv.prefs = JSON.stringify(prefs)
  return out
}

/** 一行的完整 after-image；keys 与 syncPolicy.FOCUS 白名单逐字对应。 */
export function focusRowValues(table, key, v) {
  const col = FOCUS_TABLE_KEYS[table]
  if (!col) return null
  return col === 'k' ? { k: String(key), v: String(v) } : { id: String(key), v: String(v) }
}

/** 本地首次连 Node 时的引导 ops：四张表全量 upsert，无需 L3 backup 权限。 */
export function focusRowOpsFromState(state) {
  const rows = focusRowMap(state)
  const ops = []
  for (const table of FOCUS_ROW_TABLES) {
    for (const key of Object.keys(rows[table])) {
      const values = focusRowValues(table, key, rows[table][key])
      if (values) ops.push({ op: 'upsert', table, values })
    }
  }
  return ops
}

/** 从四张表重建 Focus 内存快照；空库返回 null，让业务层保持"无种子任务"。 */
export function focusStateFromRows(rows) {
  const source = rows || {}
  const tasks = Array.isArray(source.focus_task) ? source.focus_task : []
  const inbox = Array.isArray(source.focus_inbox) ? source.focus_inbox : []
  const files = Array.isArray(source.focus_file) ? source.focus_file : []
  const kv = Array.isArray(source.focus_kv) ? source.focus_kv : []
  if (!tasks.length && !inbox.length && !files.length && !kv.length) return null
  const read = (list) => list.map((r) => parseJson(r && r.v)).filter(isRecord)
  const kvMap = new Map()
  for (const row of kv) if (row && row.k) kvMap.set(String(row.k), row.v)
  const settings = parseJson(kvMap.get('settings'))
  const prefs = parseJson(kvMap.get('prefs')) || Object.create(null)
  const state = { v: 3, tasks: read(tasks), inbox: read(inbox), files: read(files), settings }
  for (const key of PREF_KEYS) if (prefs[key] !== undefined) state[key] = prefs[key]
  return state
}

/** 旧 focus_state(k='app_state') 的 v 字段解析；失败返回 null，绝不把坏 JSON 灌进新表。 */
export function parseLegacyFocusState(v) {
  return parseJson(v)
}
