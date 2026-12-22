import { TAG_OTHER, TAG_PALETTE } from './dashboard'
import type { AuditRow, UsageDay, UsageTotals, UsageUser } from '../types'

/**
 * 「使用与审计」页的纯逻辑。
 *
 * 全是纯函数、不碰组件与网络：筛选 ↔ 地址栏 ↔ 请求参数的来回翻译、续页拼接、摘要、人员表排序、
 * 堆叠柱的几何，都能单独测。
 */

/** 审计流水的筛选。界面上动作只选一个（后端的 action 参数可重复，这里不用）。 */
export interface AuditFilters {
  actor: string
  group: string
  action: string
  since: string
  until: string
  q: string
}

const FILTER_KEYS = ['actor', 'group', 'action', 'since', 'until', 'q'] as const
const DATE_RE = /^\d{4}-\d{2}-\d{2}$/

/** 地址栏 → 筛选。认不出的值（数组、null、日期格式不对）一律落回空串——后端对坏日期会 422，不能把它递过去。 */
export function filtersFromQuery(query: Record<string, unknown>): AuditFilters {
  const f: AuditFilters = { actor: '', group: '', action: '', since: '', until: '', q: '' }
  for (const key of FILTER_KEYS) {
    const v = query[key]
    if (typeof v !== 'string') continue
    if ((key === 'since' || key === 'until') && !DATE_RE.test(v)) continue
    f[key] = v
  }
  return f
}

/** 筛选 → 地址栏。空值不写；页签（tab）由调用方加。 */
export function filtersToQuery(f: AuditFilters): Record<string, string> {
  const out: Record<string, string> = {}
  for (const key of FILTER_KEYS) if (f[key]) out[key] = f[key]
  return out
}

/** 发给 `GET /api/admin/audit` 的参数；`before` 是续页的游标（上一页的 next_before）。 */
export function auditParams(f: AuditFilters, before?: number): URLSearchParams {
  const p = new URLSearchParams()
  for (const key of FILTER_KEYS) if (f[key]) p.append(key, f[key])
  if (before !== undefined) p.append('before', String(before))
  return p
}

/** 续页拼接：新页接在后面，按 id 去重（先到的留着）。不改入参。 */
export function appendPage(rows: AuditRow[], page: AuditRow[]): AuditRow[] {
  const seen = new Set(rows.map((r) => r.id))
  const out = [...rows]
  for (const r of page) {
    if (seen.has(r.id)) continue
    seen.add(r.id)
    out.push(r)
  }
  return out
}

/** detail 里一个值的完整写法：字符串原样，数组用逗号连起来，其余走 JSON。 */
export function detailValue(value: unknown): string {
  if (value === undefined) return ''
  if (typeof value === 'string') return value
  if (Array.isArray(value)) return value.map(detailValue).join(',')
  if (typeof value === 'object' && value !== null) return JSON.stringify(value)
  return String(value)
}

const VALUE_MAX = 40

/** 表格里那一列摘要：前 `max` 个键值拼成一行，如 `user=zhangsan · roles=dev`；值超过 40 字截掉、补省略号。 */
export function detailSummary(detail: Record<string, unknown>, max = 3): string {
  return Object.entries(detail)
    .slice(0, max)
    .map(([k, v]) => {
      const chars = Array.from(detailValue(v))
      return `${k}=${chars.length > VALUE_MAX ? `${chars.slice(0, VALUE_MAX).join('')}…` : chars.join('')}`
    })
    .join(' · ')
}

/** 审计的 ts 是带 `+08:00` 的 ISO 串（北京时间）：给人看时去掉 T 与时区尾巴，只到秒。 */
export function fmtTs(ts: string): string {
  const m = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}:\d{2})/.exec(ts)
  return m ? `${m[1]} ${m[2]}` : ts
}

/**
 * 人员表的排序与过滤：最近活跃的在前，没用过的（last_active 为 null）排最后，同一天按用户名。
 * `onlyIdle`：只看没用过的。返回新数组。
 */
export function sortUsers(users: UsageUser[], onlyIdle: boolean): UsageUser[] {
  const list = onlyIdle ? users.filter((u) => u.last_active === null) : [...users]
  return list.sort((a, b) => {
    if (a.last_active !== b.last_active) {
      if (a.last_active === null) return 1
      if (b.last_active === null) return -1
      return a.last_active < b.last_active ? 1 : -1
    }
    return a.username < b.username ? -1 : a.username > b.username ? 1 : 0
  })
}

/** 被拒与出错占全部调用的比例，一位小数；一次调用都没有就写破折号，不除零。 */
export function failureRate(t: UsageTotals): string {
  if (!t.calls) return '—'
  return `${(((t.refused + t.failed) / t.calls) * 100).toFixed(1)}%`
}

/** 平均耗时：不到一秒写毫秒，一秒以上写秒；0 是后端「没有耗时数据」的写法。 */
export function fmtMs(ms: number): string {
  if (!ms) return '—'
  return ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`
}

export interface StackedDay {
  day: string
  total: number
  /** y 是段的顶边（SVG 坐标，0 在图顶），h 是高度；按渠道顺序从底往上叠 */
  segments: { channel: string; y: number; h: number; n: number }[]
}

/** 非 0 的段至少这么高：最高那天一千次、别的天一次时，那一次也看得见。 */
const MIN_SEGMENT = 2

/**
 * 每日趋势的堆叠柱几何：全图共用一个刻度（最高的那天顶到 `height`），渠道按 `channels` 的顺序从底往上叠。
 * 次数为 0 的渠道、不在 `channels` 里的渠道不出段，`total` 也只算画出来的那些，图与提示对得上。
 * 抬到最小高度后叠出来超过 `height` 的天，整根按比例压回去，不顶出图外。
 */
export function stackDaily(daily: UsageDay[], channels: string[], height: number): StackedDay[] {
  const totals = daily.map((d) => channels.reduce((sum, c) => sum + (d.by_channel[c] ?? 0), 0))
  const max = Math.max(0, ...totals)
  return daily.map((d, i) => {
    const present = channels.filter((c) => (d.by_channel[c] ?? 0) > 0)
    if (!max || !present.length) return { day: d.day, total: totals[i], segments: [] }
    let hs = present.map((c) => Math.max((d.by_channel[c] / max) * height, MIN_SEGMENT))
    const sum = hs.reduce((a, b) => a + b, 0)
    if (sum > height) hs = hs.map((h) => (h * height) / sum)
    let bottom = height
    const segments = present.map((channel, k) => {
      bottom -= hs[k]
      return { channel, y: bottom, h: hs[k], n: d.by_channel[channel] }
    })
    return { day: d.day, total: totals[i], segments }
  })
}

/**
 * 五个常见渠道固定一色（颜色跟着渠道走，不因这次区间里出现了哪几个而变）；对应 TAG_PALETTE 前五色。
 * 前四个的色位一直没动；Lark（机器人问答）接在 git 后面占第五色，已有渠道的颜色不会变。
 */
const CHANNEL_SLOT: Record<string, number> = { 网页: 0, mcp: 1, 问答: 2, git: 3, Lark: 4 }
const FIXED_COUNT = Object.keys(CHANNEL_SLOT).length

/**
 * 渠道的颜色。用标签分布那组分类色（lib/dashboard.ts 的 TAG_PALETTE：每一色落在浅深两种卡片上都 ≥ 3:1，
 * dashboard.spec 把关）。别的渠道按它在 `channels` 里出现的先后接着发后三色，发完落到「其他」灰。
 */
export function channelColor(channel: string, channels: string[]): string {
  const fixed = CHANNEL_SLOT[channel]
  if (fixed !== undefined) return TAG_PALETTE[fixed]
  const others = channels.filter((c) => CHANNEL_SLOT[c] === undefined)
  const k = others.indexOf(channel)
  return k >= 0 && FIXED_COUNT + k < TAG_PALETTE.length ? TAG_PALETTE[FIXED_COUNT + k] : TAG_OTHER
}
