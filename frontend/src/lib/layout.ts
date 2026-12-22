import { computed, shallowRef } from 'vue'

import type { LayoutPayload, LayoutSection } from '../types'

/**
 * 知识库的规范（canon.toml）里给界面用的那部分：库名、分区的显示名与类型。
 *
 * 由会话 store 在每次拿到会话时写进来，瓦片、配色、药丸、图例都从这里读。放成模块级的响应式状态
 * 而不是 pinia store：取颜色、取图标是满屏都在调的纯函数，不该每处都先拿一遍 store。
 */
const payload = shallowRef<LayoutPayload>({ name: '', sections: [] })

const byPath = computed(() => new Map(payload.value.sections.map((s) => [s.path, s])))

export function setLayout(layout: LayoutPayload | null | undefined): void {
  payload.value = layout ?? { name: '', sections: [] }
}

export function layoutSections(): readonly LayoutSection[] {
  return payload.value.sections
}

/** 库名；没起名就是空串。 */
export function layoutName(): string {
  return payload.value.name
}

/** 这个库写不写「依据」。都没写就别在每篇文档上挂一个「未写依据」。 */
export function evidenceInUse(): boolean {
  return payload.value.evidence !== false
}

export function sectionOf(path: string): LayoutSection | undefined {
  return byPath.value.get(path)
}

/** 分区的显示名：规范里起了名用它，没起就是目录本身；根级叫「根目录」。 */
export function zoneLabel(zone: string): string {
  if (zone === '.') return '根目录'
  return byPath.value.get(zone)?.label || zone
}

/** 一个目录怎么叫：起了显示名用它，没起就是自己这一段目录名。 */
export function dirLabel(path: string): string {
  return byPath.value.get(path)?.label || (path.split('/').pop() ?? path)
}

/** 分区 → 目录页的地址。分区就是目录；根级写成空路径（`.` 在 URL 里会被折叠掉）。 */
export function zoneLink(zone: string): string {
  return zone === '.' ? '/dir/' : `/dir/${zone}`
}
