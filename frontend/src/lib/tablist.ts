/**
 * 页签组的方向键（WAI-ARIA tabs 模式）：左右键在页签之间走一格、两头绕回，Home / End 到头尾。
 *
 * Segmented 早先自己写了一份左右键；后来的页签（访问管理的下划线页签、库健康的统计卡）
 * 共用这一份，别再各抄一遍。返回 null 表示这个键不归页签管，调用方不要 preventDefault。
 */
export function stepTab(count: number, at: number, key: string): number | null {
  if (count <= 0) return null
  switch (key) {
    case 'ArrowRight':
      return at < 0 ? 0 : (at + 1) % count
    case 'ArrowLeft':
      return at < 0 ? count - 1 : (at - 1 + count) % count
    case 'Home':
      return 0
    case 'End':
      return count - 1
    default:
      return null
  }
}

/**
 * 页签的 id：`<面板 id>-tab-<值>`。页签组给每一页签这个 id、`aria-controls` 指向面板；面板
 * （调用方画的 `role="tabpanel"`）拿**当前选中**那一页签的 id 做 `aria-labelledby`——读屏器进面板时才念得出
 * 「这是『反链』那一页」（WAI-ARIA tabs）。一个面板、内容随选中项换，不为每一页签各造一块。
 */
export function tabId(panel: string, value: string): string {
  return `${panel}-tab-${value}`
}

/**
 * 菜单的方向键（WAI-ARIA menu）：下键 / 上键走一格、两头绕回，Home / End 到头尾；焦点还不在菜单里
 * （`at < 0`）时下键给第一项、上键给最后一项。文档页顶栏的「⋯」菜单用。
 */
export function stepMenu(count: number, at: number, key: string): number | null {
  if (count <= 0) return null
  switch (key) {
    case 'ArrowDown':
      return at < 0 ? 0 : (at + 1) % count
    case 'ArrowUp':
      return at < 0 ? count - 1 : (at - 1 + count) % count
    case 'Home':
      return 0
    case 'End':
      return count - 1
    default:
      return null
  }
}
