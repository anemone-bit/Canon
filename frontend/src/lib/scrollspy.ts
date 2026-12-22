/**
 * 大纲的「当前节」（滚动联动，当前节变蓝）。
 *
 * 规则：顶部越过判定线（顶栏下方一点）的最后一个标题就是当前节；还没越过第一个
 * 标题时没有当前节。滚到页面底部时取最后一个——文档最后几节往往很短，永远顶不到
 * 判定线；不这样处理，点了大纲最后一项，高亮却停在倒数第二项上。
 */

export interface HeadingPos {
  anchor: string
  /** 相对视口顶部的位置；页面上找不到这个标题时给 Infinity */
  top: number
}

export function activeSection(heads: HeadingPos[], line: number, atBottom = false): string | null {
  const present = heads.filter((h) => Number.isFinite(h.top))
  if (!present.length) return null
  if (atBottom) return present[present.length - 1].anchor
  let current: string | null = null
  for (const h of present) {
    if (h.top <= line) current = h.anchor
  }
  return current
}

/**
 * 滚动盒子里让一个条目露出来该滚到哪儿（文档页右栏的大纲跟着正文滚，当前节却可能在
 * 右栏的可视范围外）。条目在上面看不见：滚到它顶上再露 margin；在下面看不见：滚到它底下再露 margin；
 * 已经看得见返回 null。只算右栏自己的 scrollTop，不碰页面——scrollIntoView 会连带把整页也滚走。
 */
export function scrollToShow(
  viewTop: number,
  viewHeight: number,
  itemTop: number,
  itemHeight: number,
  margin = 8,
): number | null {
  if (itemTop - margin < viewTop) return Math.max(0, itemTop - margin)
  if (itemTop + itemHeight + margin > viewTop + viewHeight) return itemTop + itemHeight + margin - viewHeight
  return null
}
