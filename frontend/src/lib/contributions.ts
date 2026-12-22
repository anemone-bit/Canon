/**
 * 贡献、提案、修改历史的文案映射与按钮集合。
 *
 * 纯函数，审核台、我的贡献、修改历史、反馈对话框共用：状态、分诊、类型、事件、渠道各一张表，
 * 认不出的值原样显示——后端加了新状态，界面上至少看得到它叫什么。
 *
 * 按钮集合：后端在贡献详情里给 actions（调用者此刻能做的动作，名字就是 POST 端点的
 * 最后一段），这里跟状态机取交集、按固定顺序排，再补上纯界面的规则（没有草稿不能直接采纳、
 * 目标文档没了不能编辑）。界面不替后端判权限：只是不画后端说不能做的、和状态机里不该有的。
 */
import { statusLabel, statusTone } from './provenance'
import type {
  ContributionDetail,
  ContributionEvent,
  ContributionItem,
  ContributionStatus,
  ContributionType,
  ContributionVerb,
  GateFileReport,
  GateResult,
  HistoryChannel,
  HistoryCommit,
  Proposal,
  TriageBrief,
  TriageRoute,
} from '../types'

export type Tone = 'ok' | 'warn' | 'bad' | 'unknown' | 'info'

/** 一枚徽章：模板里写 `badge-${tone}`。 */
export interface BadgeSpec {
  label: string
  tone: Tone
}

// ── 类型 ──

export const TYPE_ORDER: readonly ContributionType[] = ['error', 'outdated', 'missing', 'other']

export const TYPE_LABEL: Record<ContributionType, string> = {
  error: '内容有误',
  outdated: '已过时',
  missing: '缺了什么',
  other: '其他',
}

/** 说明框的占位文案随类型变。 */
export const TYPE_PLACEHOLDER: Record<ContributionType, string> = {
  error: '哪里不对？比如：状态 3 其实是「已退款」，不是「已取消」',
  outdated: '哪部分过时了？现在是什么样？',
  missing: '缺了什么？比如：没写退款回调失败后重试几次',
  other: '说说你发现的问题',
}

export function typeLabel(type: string): string {
  return TYPE_LABEL[type as ContributionType] ?? type
}

// ── 状态与分诊 ──

const STATUS: Record<ContributionStatus, BadgeSpec> = {
  pending: { label: '待审核', tone: 'info' },
  todo: { label: '待修复', tone: 'warn' },
  landed: { label: '已落库', tone: 'ok' },
  fixed: { label: '已修复', tone: 'ok' },
  rejected: { label: '已驳回', tone: 'bad' },
  withdrawn: { label: '已撤回', tone: 'unknown' },
}

export function statusBadge(status: string): BadgeSpec {
  return STATUS[status as ContributionStatus] ?? { label: status, tone: 'unknown' }
}

const ROUTE: Record<TriageRoute, BadgeSpec> = {
  text: { label: '纯文字', tone: 'ok' },
  verify: { label: '需核实', tone: 'warn' },
  reject_suggested: { label: '建议驳回', tone: 'bad' },
  duplicate: { label: '重复', tone: 'unknown' },
}

/** 分诊徽章（纯文字 / 需核实 / 建议驳回 / 重复 / 预处理中 / 失败）。没跑过（none）不画。 */
export function triageBadge(t: Pick<TriageBrief, 'status' | 'route'> | null | undefined): BadgeSpec | null {
  if (!t) return null
  if (t.status === 'queued' || t.status === 'running') return { label: '预处理中', tone: 'info' }
  if (t.status === 'failed') return { label: '预处理失败', tone: 'bad' }
  if (t.status === 'skipped') return { label: '未预处理', tone: 'unknown' }
  if (t.status === 'done' && t.route) return ROUTE[t.route] ?? null
  return null
}

export const CONFIDENCE_LABEL: Record<string, string> = { low: '把握低', medium: '把握中等', high: '把握高' }

export function isOpenStatus(status: string): boolean {
  return status === 'pending' || status === 'todo'
}

// ── 时间线 ──

const EVENT: Record<string, string> = {
  submit: '提交',
  triage_done: '预处理完成',
  triage_failed: '预处理失败',
  triage_skipped: '没开预处理，跳过',
  retriage: '重新排队预处理',
  adopt: '采纳并落库',
  todo: '转入待修复',
  reject: '驳回',
  claim: '认领',
  release: '释放认领',
  expire: '认领到期，自动释放',
  fix: '修复落库',
  close: '判定无需修改',
  withdraw: '撤回',
  reopen: '重新打开',
}

export function eventLabel(action: string): string {
  return EVENT[action] ?? action
}

const BOT_PREFIX = /^bot:/i

/**
 * 经手人 / 作者的显示名：预处理与系统翻成中文；Lark 机器人代提的署名是 `bot:<名称>`（前缀不分大小写，
 * 后端禁了这个前缀的用户名，不会与真人撞），写成「机器人 · 名称」。别的原样。
 */
export function actorLabel(actor: string): string {
  if (actor === 'canon-triage') return '预处理'
  if (actor === 'system') return '系统'
  if (BOT_PREFIX.test(actor) && actor.length > 4) return `机器人 · ${actor.replace(BOT_PREFIX, '')}`
  return actor
}

/**
 * 机器人代提的贡献：作者那一行下面再写一句「报告人：张三（Lark）」。`bot_id` 为空就不是机器人提的，返回 null。
 * 没有姓名写 open_id 末 4 位（「…3f9a」），两样都没有写「未知」。只认这几个字段——机器人可能已经被删了，不去查它。
 */
export function reporterLine(c: {
  bot_id?: number | null
  reporter_id?: string | null
  reporter_name?: string | null
}): string | null {
  if (c.bot_id === null || c.bot_id === undefined) return null
  const name = c.reporter_name?.trim()
  const who = name || (c.reporter_id ? `…${c.reporter_id.slice(-4)}` : '未知')
  return `报告人：${who}（Lark）`
}

/** 事件上附的那句话（审核备注、驳回理由、重新打开的理由……）。 */
export function eventNote(e: Pick<ContributionEvent, 'detail'>): string | null {
  const note = e.detail?.note
  return typeof note === 'string' && note.trim() ? note.trim() : null
}

// ── 提案与修改历史 ──

const KIND: Record<string, BadgeSpec> = {
  delete: { label: '删除', tone: 'bad' },
  move: { label: '移动 / 改名', tone: 'warn' },
  edit: { label: '改内容', tone: 'unknown' },
  create: { label: '新建', tone: 'unknown' },
}

export function proposalKindBadge(kind: string): BadgeSpec {
  return KIND[kind] ?? { label: kind, tone: 'unknown' }
}

export function proposalStatusBadge(status: string): BadgeSpec {
  return { label: statusLabel(status), tone: statusTone(status) }
}

const CHANNEL: Record<HistoryChannel, BadgeSpec> = {
  direct: { label: '直改', tone: 'info' },
  contribution: { label: '贡献', tone: 'ok' },
  proposal: { label: '提案', tone: 'warn' },
  admin: { label: '管理员直改', tone: 'info' },
  maintenance: { label: '维护', tone: 'unknown' },
  external: { label: '外部提交', tone: 'unknown' },
  merge: { label: '同步合并', tone: 'unknown' },
}

export function channelBadge(channel: string): BadgeSpec {
  return CHANNEL[channel as HistoryChannel] ?? { label: channel, tone: 'unknown' }
}

/** 一次提交的经手人：提出 / 审核 / 修改；没有署名行的只有 git 作者。 */
export function peopleLine(
  c: Pick<HistoryCommit, 'channel' | 'author' | 'reported_by' | 'proposed_by' | 'reviewed_by' | 'edited_by'>,
): string {
  if (c.channel === 'external' || c.channel === 'merge') return `作者 ${c.author}`
  if (c.channel === 'maintenance') return `维护 ${c.edited_by ?? c.author}`
  const parts: string[] = []
  const from = c.reported_by ?? c.proposed_by
  // 机器人代提的贡献落库后，Reported-by 是 `bot:<名称>`：同样写成「机器人 · 名称」
  if (from) parts.push(`提出 ${actorLabel(from)}`)
  if (c.reviewed_by) parts.push(`审核 ${c.reviewed_by}`)
  parts.push(`修改 ${c.edited_by ?? c.author}`)
  return parts.join(' · ')
}

// ── 杂项 ──

/** 「目标」那一格：有目标文档写 basename，没有写它挂在哪个目录。 */
export function targetLabel(target: string | null, dir: string): string {
  return target || `挂在 ${!dir || dir === '.' ? '根目录' : dir}`
}

/** ISO 时间到分钟（与 token 页的写法一致）。 */
export function when(iso: string | null | undefined): string {
  return iso ? iso.replace('T', ' ').slice(0, 16) : ''
}

// ── 状态机允许的按钮 ──

export type ButtonAction = ContributionVerb | 'adopt_edit'

export interface ActionButton {
  action: ButtonAction
  label: string
  kind: 'primary' | 'plain' | 'danger'
  /** 必须写理由（驳回、判定无需修改、重新打开） */
  needsNote: boolean
}

/** 每个状态下状态机允许的动作。后端给得再多也只认这些。 */
export const STATE_ACTIONS: Record<ContributionStatus, readonly ContributionVerb[]> = {
  pending: ['adopt', 'todo', 'reject', 'retriage', 'withdraw'],
  todo: ['claim', 'release', 'fix', 'close'],
  landed: ['reopen'],
  fixed: ['reopen'],
  rejected: ['reopen'],
  withdrawn: [],
}

/** 显示顺序就是这张表的顺序。 */
const BUTTONS: readonly ActionButton[] = [
  { action: 'adopt', label: '采纳并落库', kind: 'primary', needsNote: false },
  { action: 'adopt_edit', label: '编辑后采纳', kind: 'plain', needsNote: false },
  { action: 'claim', label: '认领', kind: 'primary', needsNote: false },
  { action: 'fix', label: '我来改', kind: 'primary', needsNote: false },
  { action: 'todo', label: '转入待修复', kind: 'plain', needsNote: false },
  { action: 'retriage', label: '重新预处理', kind: 'plain', needsNote: false },
  { action: 'release', label: '释放认领', kind: 'plain', needsNote: false },
  { action: 'close', label: '判定无需修改', kind: 'danger', needsNote: true },
  { action: 'reject', label: '驳回', kind: 'danger', needsNote: true },
  { action: 'withdraw', label: '撤回', kind: 'danger', needsNote: false },
  { action: 'reopen', label: '重新打开', kind: 'plain', needsNote: true },
]

/** 提交人自己的两个动作：只在「我的贡献」里画；其余只在审核台画。 */
const MINE = new Set<ButtonAction>(['withdraw', 'reopen'])

export function buttonsFor(
  c: Pick<ContributionDetail, 'status' | 'actions' | 'draft_diff' | 'draft_stale' | 'target_exists' | 'target_basename'>,
  where: 'review' | 'mine',
): ActionButton[] {
  const state = STATE_ACTIONS[c.status] ?? []
  const allowed = new Set<ButtonAction>(c.actions.filter((a) => state.includes(a)))
  const editable = c.target_exists && !!c.target_basename
  if (allowed.has('adopt') && editable) allowed.add('adopt_edit')
  // 直接采纳要有一份没过期的草稿；没有草稿、草稿过期时只能编辑后采纳
  if (!c.draft_diff || c.draft_stale || !editable) allowed.delete('adopt')
  // 网页修复要有目标文档：「缺了什么」要新建的，只能用 MCP 的 write_kb
  if (!editable) allowed.delete('fix')
  return BUTTONS.filter((b) => allowed.has(b.action) && (where === 'mine') === MINE.has(b.action))
}

const DONE: Record<ContributionVerb, string> = {
  adopt: '已采纳并落库',
  todo: '已转入待修复',
  reject: '已驳回',
  retriage: '已重新排队预处理',
  claim: '已认领',
  release: '已释放认领',
  fix: '修复已落库',
  close: '已判定无需修改',
  withdraw: '已撤回',
  reopen: '已重新打开，会重新预处理',
}

export function doneText(verb: ContributionVerb): string {
  return DONE[verb]
}

// ── 落库结果与闸门报告 ──

/** 落库类接口回来的 commit：write_kb 形状叫 commit，详情形状叫 commit_sha；两种都认，取前 10 位。 */
export function commitOf(x: unknown): string | null {
  if (!x || typeof x !== 'object') return null
  const o = x as Record<string, unknown>
  const sha = typeof o.commit === 'string' ? o.commit : typeof o.commit_sha === 'string' ? o.commit_sha : null
  return sha ? sha.slice(0, 10) : null
}

function isFileReport(r: unknown): r is GateFileReport {
  return !!r && typeof r === 'object' && Array.isArray((r as GateFileReport).results)
}

function isGate(r: unknown): r is GateResult {
  return !!r && typeof r === 'object' && 'gate' in r
}

/**
 * 闸门报告：按文件分组的原样用；提案那种平铺的一串包成一组（path 为空串，GateReport 不画标题）。
 * 传 422 的 detail（{reason, gate_report}）或 gate_report 本身都行；认不出就是空的。
 */
export function gateReportOf(x: unknown): GateFileReport[] {
  const raw = Array.isArray(x) ? x : x && typeof x === 'object' ? (x as Record<string, unknown>).gate_report : null
  if (!Array.isArray(raw) || !raw.length) return []
  if (raw.every(isFileReport)) return raw
  if (raw.every(isGate)) return [{ path: '', results: raw }]
  return []
}

/**
 * 落库失败时的 `errors` / `conflicts` 逐条变成给人看的一行。`errors` 是后端统一的
 * `[{index, path, message}]`（`index` 从 1 起、0 = 整组，`path` 不知道时为 null）；`conflicts` 每条带 `message`。
 * 传 409 / 422 的 detail；字符串（提案端点）或认不出来就是空的。
 */
export function problemsOf(x: unknown): string[] {
  if (!x || typeof x !== 'object' || Array.isArray(x)) return []
  const o = x as Record<string, unknown>
  const lines: string[] = []
  for (const e of Array.isArray(o.errors) ? o.errors : []) {
    if (!e || typeof e !== 'object') continue
    const { index, path, message } = e as { index?: unknown; path?: unknown; message?: unknown }
    if (typeof message !== 'string' || !message) continue
    if (typeof path === 'string' && path) lines.push(`${path}：${message}`)
    else if (typeof index === 'number' && index > 0) lines.push(`第 ${index} 项：${message}`)
    else lines.push(message)
  }
  for (const c of Array.isArray(o.conflicts) ? o.conflicts : []) {
    if (!c || typeof c !== 'object') continue
    const { basename, path, message } = c as { basename?: unknown; path?: unknown; message?: unknown }
    if (typeof message !== 'string' || !message) continue
    const who = typeof basename === 'string' && basename ? basename : typeof path === 'string' ? path : ''
    lines.push(who ? `${who}：${message}` : message)
  }
  return lines
}

// ── 队列行 ──

export interface QueueRow {
  /** c<id> / p<id>：两种编号会重，列表的 key 与「当前选中」都认它 */
  key: string
  kind: 'contribution' | 'proposal'
  id: number
  title: string
  excerpt: string
  author: string
  created_at: string
  /** 贡献的类型 / 提案的动作 */
  chip: BadgeSpec
  status: BadgeSpec
  triage: BadgeSpec | null
  claimed_by: string | null
  unread: boolean
}

/** 审核台、我的贡献的左栏：贡献与提案合成一个列表，新的在前。 */
export function queueRows(items: readonly ContributionItem[], proposals: readonly Proposal[]): QueueRow[] {
  const rows: QueueRow[] = [
    // 后端若把提案也放进了贡献列表（MCP list_queue 是这样），按 kind 滤掉，免得同一份提案出现两次
    ...items
      .filter((i) => (i.kind ?? 'contribution') === 'contribution')
      .map((i) => ({
        key: `c${i.id}`,
        kind: 'contribution' as const,
        id: i.id,
        title: targetLabel(i.target, i.dir),
        excerpt: i.summary,
        author: i.author,
        created_at: i.created_at,
        chip: { label: typeLabel(i.type), tone: 'unknown' as const },
        status: statusBadge(i.status),
        triage: triageBadge(i.triage),
        claimed_by: i.claimed_by,
        unread: i.author_seen === false,
      })),
    ...proposals.map((p) => ({
      key: `p${p.id}`,
      kind: 'proposal' as const,
      id: p.id,
      title: p.target ?? p.target_path ?? '',
      excerpt: p.rationale,
      author: p.author,
      created_at: p.created_at,
      chip: proposalKindBadge(p.kind),
      status: proposalStatusBadge(p.status),
      triage: null,
      claimed_by: null,
      unread: false,
    })),
  ]
  return rows.sort((a, b) => b.created_at.localeCompare(a.created_at))
}
