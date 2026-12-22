import type { GraphEdge, GraphNode } from '../types'
import { zoneLabel } from './layout'
import { SERVICE_COLOR, zoneColor } from './zoneColor'

/**
 * 关系图的节点配色与图例（设计稿的 Graph 画板）。
 *
 * 一条链接都没有的文档画成浅灰：全局图里它们占一大半，
 * 一圈彩色小点会把有连线的那部分冲淡。zone 的颜色仍只认 zoneColor()；这个灰不是
 * 哪个 zone 的颜色，说的是「没有链接」这件事本身，所以放在这里而不是 zoneColor.ts。
 */
export const ORPHAN_COLOR = '#a9b6c2'

export function nodeFill(
  kind: string,
  zone: string | null | undefined,
  degree: number,
  focus: boolean,
): string {
  if (kind === 'service') return SERVICE_COLOR
  if (degree === 0 && !focus) return ORPHAN_COLOR
  return zoneColor(zone)
}

/** 每个节点连着几条边（两头各记一次）。 */
export function degrees(edges: readonly GraphEdge[]): Map<string, number> {
  const out = new Map<string, number>()
  for (const e of edges) {
    out.set(e.data.source, (out.get(e.data.source) ?? 0) + 1)
    out.set(e.data.target, (out.get(e.data.target) ?? 0) + 1)
  }
  return out
}

export interface LegendItem {
  label: string
  color: string
}

/** 图例只列这张图上真出现的颜色：服务在最前，有连线的 zone 按字母，没有链接的文档在最后。 */
export function graphLegend(nodes: readonly GraphNode[], edges: readonly GraphEdge[]): LegendItem[] {
  const deg = degrees(edges)
  const zones = new Set<string>()
  let service = false
  let orphan = false
  for (const n of nodes) {
    const { id, kind, zone, focus } = n.data
    if (kind === 'service') service = true
    else if (nodeFill(kind, zone, deg.get(id) ?? 0, Boolean(focus)) === ORPHAN_COLOR) orphan = true
    else if (zone) zones.add(zone)
  }
  const out: LegendItem[] = [...zones].sort().map((z) => ({ label: zoneLabel(z), color: zoneColor(z) }))
  if (service) out.unshift({ label: '服务', color: SERVICE_COLOR })
  if (orphan) out.push({ label: '没有链接的文档', color: ORPHAN_COLOR })
  return out
}
