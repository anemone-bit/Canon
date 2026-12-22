import { computed } from 'vue'

import { layoutSections } from './layout'

/**
 * 分区的配色。关系图节点、图例与列表里的圆点**共用同一份**——颜色在这里是有语义的
 * （这份东西属于哪个区），不是装饰。
 *
 * 分区由每个知识库自己定，所以颜色按名字算：同一个名字总落在同一格，撞了就往后挪一格，
 * 十个以内的分区颜色两两不同；新加一个分区不会把别的颜色洗一遍。
 *
 * 取值都落在中等明度：亮色底和暗色底上都读得出来，不必给深色模式再来一套。
 */
export const ZONE_PALETTE = [
  '#4a9ae8', '#f0917a', '#2fae9b', '#9a8ee6', '#e3a83e', '#e583ab', '#6cb86a', '#3fb3d1', '#c98f6b', '#7d8fd6',
] as const

const ROOT_COLOR = '#7f8d9a'
const FALLBACK = '#94a3b8'

/** 服务节点不属于任何分区，给它一个自己的颜色。 */
export const SERVICE_COLOR = '#1d6fc4'

function slot(name: string): number {
  let h = 0
  for (const ch of name) h = (h * 31 + (ch.codePointAt(0) ?? 0)) >>> 0
  return h % ZONE_PALETTE.length
}

const assigned = computed(() => {
  const out = new Map<string, string>()
  const used = new Set<number>()
  for (const { path } of layoutSections()) {
    if (path === '.') continue
    let at = slot(path)
    while (used.has(at) && used.size < ZONE_PALETTE.length) at = (at + 1) % ZONE_PALETTE.length
    used.add(at)
    out.set(path, ZONE_PALETTE[at])
  }
  return out
})

export function zoneColor(zone: string | null | undefined): string {
  if (!zone) return FALLBACK
  if (zone === '.') return ROOT_COLOR
  return assigned.value.get(zone) ?? ZONE_PALETTE[slot(zone)]
}

export function nodeColor(kind: string, zone: string | null | undefined): string {
  return kind === 'service' ? SERVICE_COLOR : zoneColor(zone)
}
