// dist/server/bootstrap-admin.mjs — 已禁用：内置 admin 由 server 首次启动自动创建
//
// 历史用途：空库离线引导首个 L3 管理员。现已改为「系统自带 admin + 默认密码，
// 首次登录强制改密」，不再允许命令行创建/引导管理员账号。保留本文件只为旧文档/脚本
// 的兼容提示；任何调用都直接返回失败，并且不会写 users.json。
//
// 管理员登录入口：登录页「管理员登录」（仅 admin 仍为默认密码时出现）。
// 新增普通用户与授权：登录后在「用户权限管理」卡片操作。

import path from 'node:path'
import { fileURLToPath } from 'node:url'

export const FIRST_ADMIN_ROLE = 'L3'
export const FIRST_ADMIN_APPS = Object.freeze(['auto', 'perf', 'focus'])
export const BOOTSTRAP_DISABLED_REASON = '命令创建管理员已禁用：系统自带 admin 账号，请从登录页「管理员登录」进入后修改默认密码，再在用户权限管理中新增账号。'

/** 兼容旧调用方：恒返回失败，避免任何 CLI/脚本再建管理员。 */
export function validateBootstrap() {
  return { ok: false, code: 'bootstrap-disabled', reason: BOOTSTRAP_DISABLED_REASON }
}

const invoked = process.argv[1] ? path.resolve(process.argv[1]) === fileURLToPath(import.meta.url) : false
if (invoked) {
  console.error('失败：' + BOOTSTRAP_DISABLED_REASON)
  process.exitCode = 1
}
