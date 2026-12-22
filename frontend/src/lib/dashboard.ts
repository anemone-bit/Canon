/**
 * 使用概况几张图的纯计算与分类色。放在这里而不是组件里，是为了能单独测。
 */

/** 一组值归一成百分数，供柱状图用高度。全零时给全零，不除零。 */
export function barHeights(values: number[], maxPct = 100): number[] {
  const max = Math.max(0, ...values)
  if (max === 0) return values.map(() => 0)
  return values.map((v) => (v / max) * maxPct)
}

/**
 * 八种分类色：说的是「不同的几类」，没有语义（分区色只认 zoneColor()）。相邻两色色相错开；
 * 每一色落在浅色与深色两种 --surface 上都 ≥ 3:1（WCAG 1.4.11 非文字对比度），dashboard.spec.ts 把关。
 */
export const TAG_PALETTE = ['#3585d6', '#d9743f', '#1f9a86', '#c55f92', '#7d79dc', '#5d983f', '#b5832a', '#c4585c']

/** 「其他」那一桶的灰：两种底上同样 ≥ 3:1。 */
export const TAG_OTHER = '#7f8d9a'

/** 横轴只标三个点：头、中、尾，写成 `MM-DD`。周数少于三时有几周标几周，不重复。 */
export function weekTicks(weeks: { week: string }[]): string[] {
  if (!weeks.length) return []
  const at = [0, Math.floor((weeks.length - 1) / 2), weeks.length - 1]
  return [...new Set(at)].map((i) => weeks[i].week.slice(5))
}
