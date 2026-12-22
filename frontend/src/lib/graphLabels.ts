/**
 * 关系图上哪几个节点画标签、按什么先后摆。
 *
 * 800 个节点的标签全画，叠成一团谁也读不了。规则：
 * - 平时只标视野里度数最高的那一小撮（5%，至少 LABEL_MIN 个）——枢纽认出来，图就读懂了一半；
 * - 悬停一个节点：只标它和它的一跳邻居，别的都让开；
 * - 放大到 LABEL_ALL_ZOOM 倍以上：视野里的节点都有资格；
 * - 候选按先后摆矩形，和已经摆下的重叠就跳过——先摆的是更重要的那个。
 *
 * jsdom 里没有 canvas，所以「挑谁、摆哪」抽成纯函数单独测；量字宽、真正画字留在 ForceGraph。
 */

/** 平时标视野里多大比例的节点（「N ≈ 可视节点数的 5%」） */
export const LABEL_SHARE = 0.05
/** 小图也至少标这么多个，不然局部图只剩一两个名字 */
export const LABEL_MIN = 8
/** 放大到这个倍数（d3-zoom 的 k）以上，视野里的都有资格 */
export const LABEL_ALL_ZOOM = 1.2

export interface LabelNode {
  id: string
}

export interface LabelOptions {
  /** 悬停中的节点 id；没有悬停是 null */
  hovered: string | null
  /** 悬停节点的一跳邻居 */
  neighbours: ReadonlySet<string> | null
  /** 当前缩放倍数 */
  k: number
}

/**
 * 这一帧有资格画标签的节点，按摆放先后排好。
 * `ranked` 必须已经按「焦点在前、度数降序」排好；`inView` 判断节点在不在视野里。
 */
export function labelCandidates<T extends LabelNode>(
  ranked: readonly T[],
  inView: (n: T) => boolean,
  opts: LabelOptions,
): T[] {
  const visible = ranked.filter(inView)
  if (opts.hovered !== null) {
    const me = visible.find((n) => n.id === opts.hovered)
    const around = visible.filter((n) => n.id !== opts.hovered && (opts.neighbours?.has(n.id) ?? false))
    return me ? [me, ...around] : around
  }
  if (opts.k >= LABEL_ALL_ZOOM) return visible
  return visible.slice(0, Math.max(LABEL_MIN, Math.ceil(visible.length * LABEL_SHARE)))
}

export interface Box {
  x0: number
  y0: number
  x1: number
  y1: number
}

/** 按先后摆矩形，和已经摆下的任何一个重叠就跳过；返回摆下的那些的下标。边挨着边不算重叠。 */
export function placeBoxes(boxes: readonly Box[]): number[] {
  const kept: Box[] = []
  const out: number[] = []
  boxes.forEach((b, i) => {
    if (kept.some((k) => b.x0 < k.x1 && b.x1 > k.x0 && b.y0 < k.y1 && b.y1 > k.y0)) return
    kept.push(b)
    out.push(i)
  })
  return out
}
