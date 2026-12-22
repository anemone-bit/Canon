/**
 * 文档页右栏「关联」的收起规则。
 *
 * 从前反链 27 条竖排，右栏自己长出一根滚动条；现在默认每栏 7 条，多出来的收在
 * 「查看全部 N 条」后面。
 */

export const RELATED_LIMIT = 7

export function clipList<T>(
  items: readonly T[],
  expanded: boolean,
  limit = RELATED_LIMIT,
): { shown: T[]; hidden: number } {
  if (expanded || items.length <= limit) return { shown: [...items], hidden: 0 }
  return { shown: items.slice(0, limit), hidden: items.length - limit }
}
