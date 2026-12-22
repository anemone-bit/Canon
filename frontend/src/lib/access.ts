import type { Session, SessionCounts } from '../types'

/**
 * 会话里与写回有关的几个判断：侧栏、路由守卫、文档页「⋯」、token 页、
 * 一键接入共用这一份，别在组件里各写一遍。
 *
 * 只管**画不画**：挡人的是后端（每个写入口自己判权限，写回关着时整组 404）。会话里没有这几个字段
 * （旧后端、测试替身）时一律当成「写回关着、没有写权限、计数 0」——宁可少画一个入口，不画出点了就
 * 404 的入口。
 */
export type SessionLike = Pick<Session, 'is_admin' | 'writeback' | 'can_write_any' | 'counts'> | null | undefined

/** 写回总开关开着没（贡献、直改、提案、审核台一起开关）。 */
export function writebackOn(s: SessionLike): boolean {
  return s?.writeback?.enabled === true
}

/** 开着但没就绪（不是 git 仓库、工作树脏、推不上去……）：返回原因；关着或就绪时是 null。 */
export function writebackBlocked(s: SessionLike): string | null {
  const wb = s?.writeback
  if (!wb?.enabled || wb.ready) return null
  return wb.reason || '写回未就绪'
}

/** 有没有任何写权限：admin 能写所有看得见的目录，其余看 can_write_any。 */
export function isWriter(s: SessionLike): boolean {
  return !!s && (s.is_admin || s.can_write_any === true)
}

/** 审核权 = 写权限，还得写回开着。 */
export function canReview(s: SessionLike): boolean {
  return writebackOn(s) && isWriter(s)
}

/** 侧栏与审核台页签上的计数；缺了就是 0。 */
export function countsOf(s: SessionLike): SessionCounts {
  return {
    review: s?.counts?.review ?? 0,
    todo: s?.counts?.todo ?? 0,
    mine_unseen: s?.counts?.mine_unseen ?? 0,
  }
}
