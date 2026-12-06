// shared/backend/businessSchema.js — 同步白名单业务表的「server 旧库补建」DDL
// ----------------------------------------------------------------------------
// 背景（2026-11-22 实测）：server 的业务表从来只靠客户端整库备份恢复带入；rev7.3
// 新增的 ke_doc/ke_vec/ke_cluster 三张表，在 rev7.3 之前恢复出来的旧 server 库里
// 不存在 → 客户端 ke op 写穿全部 400 'table-not-allowed'，被隔离成 failed 毒丸，
// 知识库永不跨端同步（A 本地可见、B 永远收不到，刷新/重登录无效）。
// 修复：server openDb → initSyncSchema 对白名单里缺失且这里有 DDL 的表幂等补建。
//
// 单一真源约束：本文件 DDL 必须与客户端建表 schema（src/utils/autoDb.js 的 SCHEMA）
// 逐字一致——autoDb.js 的 ke 三表段直接引用 AUTO_KE_TABLES_DDL，禁止两边各写一份。
// 将来新增同步白名单表时：在这里补一条 DDL（键 = 表名），旧 server 库即自动升级。

const KE_DOC_DDL = `CREATE TABLE IF NOT EXISTS ke_doc (
  hash TEXT PRIMARY KEY,
  stack TEXT DEFAULT '', exception TEXT DEFAULT '', first_frame TEXT DEFAULT '',
  message TEXT DEFAULT '', case_name TEXT DEFAULT '', suite TEXT DEFAULT '', platform TEXT DEFAULT 'auto',
  count INTEGER DEFAULT 0, confirmed INTEGER DEFAULT 0, rejected INTEGER DEFAULT 0,
  first_seen_at TEXT DEFAULT '', last_seen_at TEXT DEFAULT '',
  new_flag INTEGER DEFAULT 0, ref_round_id TEXT DEFAULT '', ref_case_key TEXT DEFAULT '',
  cluster_id TEXT DEFAULT '', emb_ver TEXT DEFAULT '', by_user TEXT DEFAULT '', at TEXT
)`

const KE_VEC_DDL = `CREATE TABLE IF NOT EXISTS ke_vec (
  hash TEXT PRIMARY KEY, vec TEXT DEFAULT '', emb_ver TEXT DEFAULT ''
)`

const KE_CLUSTER_DDL = `CREATE TABLE IF NOT EXISTS ke_cluster (
  id TEXT PRIMARY KEY, seed_hash TEXT NOT NULL, label TEXT DEFAULT '',
  created_at TEXT DEFAULT '', by_user TEXT DEFAULT ''
)`

/** 客户端（src/utils/autoDb.js SCHEMA）与 server 补建共用的 ke 三表 DDL。 */
export const AUTO_KE_TABLES_DDL = [KE_DOC_DDL, KE_VEC_DDL, KE_CLUSTER_DDL].join(';\n') + ';'

/** 测试用例档案（v9）：scope='__final__' 为最终用例，scope=轮次 id 为该轮用例。
 *  step / description / properties / attachments 全量落 TEXT(JSON)，列表只读索引列。
 *  同步键必须含 scope：两套记录的行可以同 case_key 共存。 */
export const AUTO_CASE_ARCHIVE_DDL = `CREATE TABLE IF NOT EXISTS auto_case_archive (
  scope TEXT NOT NULL, case_key TEXT NOT NULL,
  cls TEXT DEFAULT '', mod TEXT DEFAULT '', name TEXT DEFAULT '', case_name TEXT DEFAULT '',
  country TEXT DEFAULT '', env TEXT DEFAULT '', cats TEXT DEFAULT '', tc_ids TEXT DEFAULT '',
  status TEXT DEFAULT 'pass', raw_status TEXT DEFAULT '', duration REAL DEFAULT 0,
  stack TEXT DEFAULT '', message TEXT DEFAULT '', hostname TEXT DEFAULT '',
  suite TEXT DEFAULT '', suite_ts TEXT DEFAULT '',
  description TEXT DEFAULT '', steps TEXT DEFAULT '', attachments TEXT DEFAULT '', properties TEXT DEFAULT '',
  step_count INTEGER DEFAULT 0, source_round TEXT DEFAULT '', imported_at TEXT DEFAULT '', status_at TEXT DEFAULT '',
  conflict INTEGER DEFAULT 0, conflict_sources TEXT DEFAULT '', note TEXT DEFAULT '', edited INTEGER DEFAULT 0,
  PRIMARY KEY (scope, case_key)
) WITHOUT ROWID`

/** Focus 旧版整份状态快照表；仅用于兼容旧库与旧客户端，新代码不再写入。 */
export const FOCUS_STATE_DDL = `CREATE TABLE IF NOT EXISTS focus_state (k TEXT PRIMARY KEY, v TEXT NOT NULL)`
export const FOCUS_TASK_DDL = `CREATE TABLE IF NOT EXISTS focus_task (id TEXT PRIMARY KEY, v TEXT NOT NULL)`
export const FOCUS_INBOX_DDL = `CREATE TABLE IF NOT EXISTS focus_inbox (id TEXT PRIMARY KEY, v TEXT NOT NULL)`
export const FOCUS_FILE_DDL = `CREATE TABLE IF NOT EXISTS focus_file (id TEXT PRIMARY KEY, v TEXT NOT NULL)`
export const FOCUS_KV_DDL = `CREATE TABLE IF NOT EXISTS focus_kv (k TEXT PRIMARY KEY, v TEXT NOT NULL)`

/** 按 app 组织的补建 DDL；键 = 表名，仅列「旧 server 库可能缺失」的表。 */
export const ENSURE_TABLE_DDL = Object.freeze({
  auto: Object.freeze({
    ke_doc: KE_DOC_DDL,
    ke_vec: KE_VEC_DDL,
    ke_cluster: KE_CLUSTER_DDL,
    auto_case_archive: AUTO_CASE_ARCHIVE_DDL
  }),
  perf: Object.freeze({}),
  // focus.db 首次启动时没有任何业务表：这里建出同步白名单表，无需先做整库备份引导。
  focus: Object.freeze({
    focus_task: FOCUS_TASK_DDL,
    focus_inbox: FOCUS_INBOX_DDL,
    focus_file: FOCUS_FILE_DDL,
    focus_kv: FOCUS_KV_DDL,
    focus_state: FOCUS_STATE_DDL
  })
})

/**
 * 幂等补建：只建 sqlite_master 里不存在的表（已存在的旧表绝不动结构）。
 * 返回本次实际新建的表数（0 = 库已是最新结构）。
 */
export function ensureBusinessTables(db, app) {
  const ddl = ENSURE_TABLE_DDL[app]
  if (!ddl) return 0
  let created = 0
  for (const table of Object.keys(ddl)) {
    const row = db.prepare("SELECT name FROM sqlite_master WHERE type='table' AND name=?").get(table)
    if (row) continue
    db.exec(ddl[table])
    created += 1
  }
  return created
}

// ---------------------------------------------------------------------------
// 旧库补列：服务端库由客户端整库备份恢复带入，而 CREATE TABLE IF NOT EXISTS 对已存在
// 的旧表是空操作。客户端本地库启动时会跑 src/utils/autoMigrate.js / perfDb.js 的
// ALTER 迁移补列，但 server 的 initSyncSchema 过去只补「缺失的表」，不补「已有表的
// 缺失列」→ 客户端整行 after-image（如 auto_round.branch_build）写穿时 SQLite 报
// "table auto_round has no column named branch_build" → batch 500、浏览器 500/ABORTED。
// 这里把各 app 业务表的「后来追加的列」按真源声明，server 启动时幂等补列，与客户端
// 迁移口径逐字一致；只补已存在表的缺列，表缺失时由 ensureBusinessTables / 整库恢复负责。
// 新增同步字段时：客户端 autoMigrate.js / perfDb.js 与本表必须同步追加。
const COLUMN_ADDITIONS = Object.freeze({
  auto: Object.freeze({
    auto_round: Object.freeze({
      env: "TEXT DEFAULT ''", type: "TEXT DEFAULT ''", branch_build: "TEXT DEFAULT ''"
    }),
    auto_annotation: Object.freeze({
      reason: "TEXT NOT NULL DEFAULT ''", note: "TEXT NOT NULL DEFAULT ''",
      ticket: "TEXT NOT NULL DEFAULT ''", ke_link: "TEXT NOT NULL DEFAULT ''"
    }),
    auto_job_url: Object.freeze({
      duration_sec: 'REAL DEFAULT NULL', started_at: 'TEXT DEFAULT NULL'
    })
  }),
  perf: Object.freeze({
    perf_version: Object.freeze({
      report: "TEXT DEFAULT ''", branch_build: "TEXT DEFAULT ''"
    }),
    perf_record: Object.freeze({
      country_key: "TEXT DEFAULT ''", scenario_id: "TEXT DEFAULT ''", run_tag: "TEXT DEFAULT ''",
      start_ts: "TEXT DEFAULT ''", end_ts: "TEXT DEFAULT ''", totals: "TEXT DEFAULT ''"
    }),
    perf_case: Object.freeze({ ord: 'INTEGER DEFAULT 0' }),
    perf_country: Object.freeze({ ord: 'INTEGER DEFAULT 0' }),
    perf_scenario: Object.freeze({ ord: 'INTEGER DEFAULT 0' })
  })
})

/**
 * 幂等补列：对已存在的旧业务表按 COLUMN_ADDITIONS 追加缺失列（PRAGMA table_info 查列，
 * 存在即跳过）。表不存在时跳过（交给 ensureBusinessTables / 整库恢复）。
 * 返回本次实际补的列数（0 = 所有表结构都是最新）。
 */
export function ensureBusinessColumns(db, app) {
  const groups = COLUMN_ADDITIONS[app]
  if (!groups) return 0
  let added = 0
  for (const [table, cols] of Object.entries(groups)) {
    const exists = db.prepare("SELECT name FROM sqlite_master WHERE type='table' AND name=?").get(table)
    if (!exists) continue
    const have = new Set(db.prepare('PRAGMA table_info(' + table + ')').all().map(r => r.name))
    for (const [col, decl] of Object.entries(cols)) {
      if (have.has(col)) continue
      db.exec('ALTER TABLE ' + table + ' ADD COLUMN ' + col + ' ' + decl)
      added += 1
    }
  }
  return added
}
