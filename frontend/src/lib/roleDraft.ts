import type { RoleGrant, ScopeDir } from '../types'
import { isVisible, type Rule } from './scopes'

/**
 * 访问管理 · 角色页的草稿逻辑。
 *
 * 从原来的 AdminUsersView 里抽出来单独测：界面上把一个角色的规则当成一串 Rule[]，
 * 后端收发的是 allow / deny 两串；草稿与已保存的比对不看顺序；保存前先按草稿算一遍
 * 「最终看得到多少篇」，改错了当场看得出来；地址栏里的角色名认不出就落回第一个（A-7）。
 */

/** 后端给的 allow / deny 两串 → 界面上的一串规则。找不到这个角色（刚被删）就是空的。 */
export function savedRules(grant: RoleGrant | undefined): Rule[] {
  if (!grant) return []
  return [
    ...grant.allow.map((prefix) => ({ prefix, allow: true })),
    ...grant.deny.map((prefix) => ({ prefix, allow: false })),
  ]
}

function key(rules: readonly Rule[]): string {
  return rules
    .map((r) => `${r.allow ? '+' : '-'}${r.prefix}`)
    .sort()
    .join()
}

/** 两套规则是不是同一件事（顺序无关）。草稿改回了原样就不算「未保存」。 */
export function sameRules(a: readonly Rule[], b: readonly Rule[]): boolean {
  return key(a) === key(b)
}

/** 拆回后端 PUT /roles/{role}/scopes 要的两串。 */
export function splitRules(rules: readonly Rule[]): { allow: string[]; deny: string[] } {
  return {
    allow: rules.filter((r) => r.allow).map((r) => r.prefix),
    deny: rules.filter((r) => !r.allow).map((r) => r.prefix),
  }
}

/**
 * 这套规则下这个角色最终看得到多少篇。全库放行、草稿又和已保存的一样时，直接用后端的数——
 * 它把目录树里还没有的新目录也算进去了；一旦草稿和已保存的不同（`drafted` 传 dirty() 的结果，
 * 不是「草稿键在不在」：勾掉再勾回来，草稿键还在，却等于原样），就按目录树现算。
 */
export function previewCount(
  grant: RoleGrant | undefined,
  rules: readonly Rule[],
  dirs: readonly ScopeDir[],
  drafted: boolean,
): number {
  if (grant?.unrestricted && !drafted) return grant.doc_count
  return dirs.filter((d) => isVisible(d.dir, [...rules])).reduce((n, d) => n + d.docs, 0)
}

/** 地址栏 ?role= 指的角色还在就选它，否则落回第一个；一个角色都没有是 null。 */
export function pickRole(roles: readonly RoleGrant[], wanted: string | null | undefined): string | null {
  if (wanted && roles.some((r) => r.role === wanted)) return wanted
  return roles[0]?.role ?? null
}

// ── 可写范围 ──
/** 后端给的写规则；没有这个字段（旧后端，或这个角色从没设过）就是空的——非 admin 角色默认没有任何写权限。 */
export function savedWriteRules(grant: RoleGrant | undefined): Rule[] {
  return (grant?.write_rules ?? []).map((r) => ({ prefix: r.prefix, allow: r.allow }))
}

/** 写规则那棵树只列这个角色看得见的目录：从界面上就造不出「能写但看不见」的规则。 */
export function visibleDirs(dirs: readonly ScopeDir[], read: readonly Rule[]): ScopeDir[] {
  return dirs.filter((d) => isVisible(d.dir, [...read]))
}

/** 受保护目录连同它下面的子目录：谁都写不了。 */
export function isLocked(dir: string, locked: readonly string[]): boolean {
  return locked.some((b) => dir === b || dir.startsWith(`${b}/`))
}

/**
 * 可写 = 看得见 ∩ 写规则，再扣掉受保护目录（与后端的 write_dir_count 同一口径）：
 * 目录树里两套规则都放行、又没被拦着的目录数。
 */
export function writableCount(
  dirs: readonly ScopeDir[],
  read: readonly Rule[],
  write: readonly Rule[],
  locked: readonly string[] = [],
): number {
  return dirs.filter(
    (d) => !isLocked(d.dir, locked) && isVisible(d.dir, [...read]) && isVisible(d.dir, [...write]),
  ).length
}
