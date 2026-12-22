import type { BotChat, BotItem, BotStatus, BotUpdate, BotsPayload, RolesPayload } from '../types'

/**
 * 访问管理 · 机器人页签用到的纯函数与固定文案。
 * 组件里不写判断：状态怎么说、名字合不合规、改了哪些字段，都在这里。
 */

export const PLATFORM_LABEL: Record<'lark' | 'feishu', string> = { lark: 'Lark 国际版', feishu: '飞书' }

/** 左栏第二行里的平台，比详情里的短。 */
const PLATFORM_SHORT: Record<'lark' | 'feishu', string> = { lark: 'Lark', feishu: '飞书' }

const STATUS_LABEL: Record<BotStatus['state'], string> = {
  off: '未运行',
  disabled: '已停用',
  connecting: '连接中',
  connected: '已连接',
  error: '连接失败',
}

const STATUS_TONE: Record<BotStatus['state'], 'ok' | 'muted' | 'warn' | 'bad'> = {
  off: 'muted',
  disabled: 'muted',
  connecting: 'warn',
  connected: 'ok',
  error: 'bad',
}

export function statusLabel(s: BotStatus['state']): string {
  return STATUS_LABEL[s]
}

export function statusTone(s: BotStatus['state']): 'ok' | 'muted' | 'warn' | 'bad' {
  return STATUS_TONE[s]
}

/** ISO 串里的「MM-DD」。时间本来就是北京时间（后端 audit.now_iso），不过浏览器的时区，直接切字符串。 */
export function monthDay(iso: string): string {
  return /^\d{4}-(\d{2}-\d{2})/.exec(iso)?.[1] ?? ''
}

function stamp(iso: string | null): string {
  const m = iso ? /^\d{4}-(\d{2}-\d{2})[T ](\d{2}:\d{2})/.exec(iso) : null
  return m ? `${m[1]} ${m[2]}` : ''
}

/** 右栏状态那一行：已连接带起始时刻（连着却有话要说的，比如没取到机器人自己的 open_id，说明接在后面），连接失败带原因，其余就是状态名。 */
export function statusLine(s: BotStatus): string {
  if (s.state === 'connected') {
    const at = stamp(s.since)
    const line = at ? `已连接 · ${at} 起` : STATUS_LABEL.connected
    return s.reason ? `${line}；${s.reason}` : line
  }
  if (s.state === 'error') return s.reason ? `连接失败：${s.reason}` : STATUS_LABEL.error
  return STATUS_LABEL[s.state]
}

/** 「重连」只在连着、连接中、连接失败时有意义；没起 / 已停用时没有连接可以重连。 */
export function canReconnect(s: BotStatus['state']): boolean {
  return s === 'connected' || s === 'connecting' || s === 'error'
}

/** roles 去掉 dead_roles（role 表里已经没有的）。 */
export function liveRoles(b: BotItem): string[] {
  return b.roles.filter((r) => !b.dead_roles.includes(r))
}

/** 左栏第二行：「Lark · support、dev」；活角色一个不剩时说清楚它现在什么都答不出。 */
export function listNote(b: BotItem): string {
  const live = liveRoles(b)
  return live.length ? `${PLATFORM_SHORT[b.platform]} · ${live.join('、')}` : '还没配置可见范围'
}

/** 左栏条目上的徽标：停用标「已停用」，连接失败标「连接失败」，其余没有（状态点另有读屏文字）。停用压过连接失败。 */
export function rowBadge(b: BotItem): { text: string; tone: 'unknown' | 'bad' } | null {
  if (!b.enabled) return { text: STATUS_LABEL.disabled, tone: 'unknown' }
  if (b.status.state === 'error') return { text: STATUS_LABEL.error, tone: 'bad' }
  return null
}

/** 使用者：有名字用名字（取不到姓名的人留空），否则「…」加 open_id 末 4 位。 */
export function userLabel(u: { open_id: string; name: string }): string {
  return u.name.trim() || `…${u.open_id.slice(-4)}`
}

/**
 * 群：有群名用群名，否则「群 …」加 chat_id 末 6 位；待开通的后面接谁、哪天 @ 过。
 * asked_by 是姓名，没取到姓名时后端存的就是 open_id（ou_ 开头）：那种用 userLabel 的尾巴写法，不摆整串。
 */
export function chatLabel(c: BotChat): string {
  const base = c.name.trim() || `群 …${c.chat_id.slice(-6)}`
  if (c.status !== 'pending') return base
  const asker = c.asked_by.startsWith('ou_') ? userLabel({ open_id: c.asked_by, name: '' }) : c.asked_by
  const who = [asker, monthDay(c.last_at)].filter(Boolean).join(' ')
  return who ? `${base} · ${who} @ 过` : base
}

/** 与后端 store.NAME_RE 同一条（先去首尾空白）：1–30 个字，不含空白、冒号、逗号、斜杠、控制字符。合规 → null。 */
export function nameProblem(name: string): string | null {
  const text = name.trim()
  if (!text) return '名称不能为空'
  if ([...text].length > 30) return '名称最多 30 个字'
  if (/[\s:,/\u0000-\u001f\u007f]/u.test(text)) return '名称不能含空白、冒号、逗号、斜杠'
  return null
}

/** 功能没生效时页签顶上那句；生效了没有。 */
export function missingText(state: BotsPayload['state']): string | null {
  if (state.enabled) return null
  return state.missing.length ? `机器人功能没生效：缺 ${state.missing.join('、')}` : '机器人功能没生效'
}

/** 「机器人问答」开关关着：顶上那句后面接一个去系统设置的链接。老后端没有 switch_on 这个键 → 不接。 */
export function switchOff(state: BotsPayload['state']): boolean {
  return state.switch_on === false
}

/** names 里放行全库（allow 里有 `*`）的角色，按 names 的顺序。 */
export function wildcardRoles(names: string[], all: RolesPayload): string[] {
  const wide = new Set(all.roles.filter((r) => r.allow.includes('*')).map((r) => r.role))
  return names.filter((n) => wide.has(n))
}

/** 闲置时长（分钟）的下限、上限（7 天）、默认；帮助文案、补充提示词各最多这么多个字。与后端 larkbot/store.py 同一组数。 */
export const IDLE_MIN = 5
export const IDLE_MAX = 10080
export const IDLE_DEFAULT = 30
export const TEXT_MAX = 2000

/** 与后端 store._CONTROL_RE 同一条：只许 \n、\t 两种控制字符（\r 先被归成 \n）。 */
const CONTROL_RE = /[\u0000-\u0008\u000b-\u001f\u007f]/u

/** 闲置时长不合规 → 后端同一句话；合规 → null。填的不是数（NaN）、不是整数、越界都算不合规。 */
export function idleProblem(n: number): string | null {
  if (Number.isInteger(n) && n >= IDLE_MIN && n <= IDLE_MAX) return null
  return `闲置时长要是 ${IDLE_MIN} 到 ${IDLE_MAX} 之间的整数（分钟）`
}

/** 与后端 store._clean_text 同一套：换行归一（\r\n、\r → \n）、去首尾空白，之后按字符数。 */
function cleaned(text: string): string {
  return text.replace(/\r\n?/g, '\n').trim()
}

/** 帮助文案 / 补充提示词现在多少个字（后端算上限的那个数；一个 emoji 算一个）。界面上的 n/2000 就是它。 */
export function textLength(text: string): number {
  return [...cleaned(text)].length
}

/** 两段文字不合规 → 后端同一句话（label 是「帮助文案」或「补充提示词」）；合规 → null。先查长度、再查控制字符，与后端同序。 */
export function textProblem(label: '帮助文案' | '补充提示词', text: string): string | null {
  if (textLength(text) > TEXT_MAX) return `${label}最多 ${TEXT_MAX} 个字`
  if (CONTROL_RE.test(text.replace(/\r\n?/g, '\n'))) return `${label}不能含控制字符`
  return null
}

/** 四项里头一个不合规的那句话（闲置时长、帮助文案、补充提示词的顺序）；都合规 → null。保存 / 添加按钮禁不禁用看它。 */
export function optionsProblem(o: { idle_minutes: number; help_text: string; extra_prompt: string }): string | null {
  return idleProblem(o.idle_minutes) ?? textProblem('帮助文案', o.help_text) ?? textProblem('补充提示词', o.extra_prompt)
}

/** 使用者表里姓名为空的行，旁边小字「未取到姓名」的 title。 */
export const NAME_MISSING_HINT =
  '没取到姓名：应用可能没开 contact:contact.base:readonly 与 contact:user.base:readonly，或这个人不在通讯录权限范围里（开了并发版之后 1 小时内会补上）'

/** 取消勾选「上下文存库」保存前的确认。 */
export const DROP_CONTEXT_WARNING = '已存的上下文会立即删除，确定？'

/** 右栏的可改字段（App Secret 另管：不预填、保存时才带）。idle_minutes 填的不是数时是 NaN（界面上另有 idleProblem 拦着）。 */
export interface BotForm {
  roles: string[]
  group_enabled: boolean
  link_sources: boolean
  keep_context: boolean
  idle_minutes: number
  help_text: string
  extra_prompt: string
}

export function formOf(b: BotItem): BotForm {
  return {
    roles: [...b.roles],
    group_enabled: b.group_enabled,
    link_sources: b.link_sources,
    keep_context: b.keep_context,
    idle_minutes: b.idle_minutes,
    help_text: b.help_text,
    extra_prompt: b.extra_prompt,
  }
}

function sameSet(a: string[], b: string[]): boolean {
  const left = new Set(a)
  const right = new Set(b)
  return left.size === right.size && [...left].every((x) => right.has(x))
}

/**
 * 只带变了的字段，没变 → `{}`。**只拨开关时绝不带 roles**：机器人挂着已删的角色时，后端会拒绝一个
 * 还含着它的角色列表，不相干的改动不该被它拖住。角色真改了，发出去的列表里也不带已删的——
 * 带上它后端一定拒，而它早已不存在，丢掉什么都没丢。
 */
export function changed(bot: BotItem, form: BotForm): BotUpdate {
  const out: BotUpdate = {}
  if (!sameSet(form.roles, bot.roles)) out.roles = form.roles.filter((r) => !bot.dead_roles.includes(r))
  if (form.group_enabled !== bot.group_enabled) out.group_enabled = form.group_enabled
  if (form.link_sources !== bot.link_sources) out.link_sources = form.link_sources
  if (form.keep_context !== bot.keep_context) out.keep_context = form.keep_context
  if (form.idle_minutes !== bot.idle_minutes) out.idle_minutes = form.idle_minutes
  if (form.help_text !== bot.help_text) out.help_text = form.help_text
  if (form.extra_prompt !== bot.extra_prompt) out.extra_prompt = form.extra_prompt
  return out
}

/**
 * 接口失败时给人看的那句：后端的 `detail.reason` 原样，没有就用 ApiError 的 message，不是 ApiError（程序自己的
 * 异常、取消）就用 fallback——不把异常文本糊到界面上。404 也走这里：ApiError 对 404 一律写「不存在」，
 * 而后端给了更具体的（「没有这个机器人」「没有这个群」）。
 */
export function failText(err: unknown, fallback = '操作失败'): string {
  if (!(err instanceof Error) || typeof (err as { status?: unknown }).status !== 'number') return fallback
  const detail = (err as { detail?: unknown }).detail
  const reason = detail && typeof detail === 'object' ? (detail as Record<string, unknown>).reason : undefined
  return typeof reason === 'string' && reason ? reason : err.message || fallback
}

/** 每加一个机器人，Lark 后台要做的六件事（原文，去掉了 markdown 的粗体与反引号）。 */
export const SETUP_STEPS: readonly string[] = [
  '在开放平台（Lark 国际版是 open.larksuite.com，飞书是 open.feishu.cn）创建企业自建应用，添加「机器人」能力。',
  '开权限：im:message.p2p_msg:readonly（收私聊）、im:message:send_as_bot（发消息）；要在群里用再加 im:message.group_at_msg:readonly；想在记录里看到姓名加 contact:contact.base:readonly 与 contact:user.base:readonly 两项，并把「通讯录权限范围」设成和可用范围一致；想看到群名加 im:chat:readonly；想让回答逐字出来（流式卡片）加 cardkit:card:write——飞书新建的应用一般默认已开，没开也能用，只是改成分段刷新。',
  '回到知识库后台添加机器人，填 App ID、App Secret，等状态变成「已连接」。',
  '开放平台「事件与回调」：订阅方式选长连接；事件订阅 im.message.receive_v1、application.bot.menu_v6；回调订阅 card.action.trigger。',
  '（可选）机器人菜单：动作都选「推送事件」，事件 key 按功能填——新会话 new_session、报告缺陷 report、停止 stop、压缩 compact、帮助 help。',
  '设置应用的可用范围——它决定谁能私聊这个机器人。然后创建版本并发布。以后改了权限，也要重新创建版本并发布才生效。',
]

export const DELETE_WARNING = '使用者与用量记录会一起删除；只想暂停请用停用'
export const GROUP_WARNING = '开了之后回答对群里所有人可见，先确认这些角色的内容贴到群里没问题'
