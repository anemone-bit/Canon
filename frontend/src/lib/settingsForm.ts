/**
 * 「系统设置」页的表单逻辑：纯函数，不碰 DOM、不发请求。
 *
 * 分组与字段的界面描述（GROUP_SPECS）只管「怎么画」，字段名与默认值以后端 core/appconfig.py 为准；
 * 密钥字段永远不回填：输入框初始是空串，后端只告诉我们「有没有」。
 */

import type { SettingsBody, SettingsGroup, SettingsGroupKey, SettingsValue } from '../types'

export interface FieldSpec {
  name: string
  label: string
  /** roles = 角色多选（勾选框列表）：值是 string[]，选项不在这里写，来自 GET /api/admin/settings 的 roles。 */
  kind: 'text' | 'select' | 'int' | 'bool' | 'secret' | 'roles'
  options?: { value: string; label: string }[]
  hint?: string
  /** 收在「高级」里。 */
  advanced?: boolean
}

export interface GroupSpec {
  key: SettingsGroupKey
  label: string
  fields: FieldSpec[]
  /** 去向字段：改了它，原来存的密钥就会被送到别处。 */
  destination: string[]
  /** 去向变了要重填的那个密钥字段。 */
  destinationSecret?: string
  /** 就地提示的文案。 */
  destinationHint?: string
  /** 没有 = 这一组没有测试按钮。 */
  testLabel?: string
}

/** 六组，顺序与后端 GET /api/admin/settings 的 groups 一致。 */
export const GROUP_SPECS: GroupSpec[] = [
  {
    key: 'llm',
    label: '问答模型',
    fields: [
      {
        name: 'provider',
        label: '接入方式',
        kind: 'select',
        options: [
          { value: 'openai', label: 'OpenAI 兼容' },
          { value: 'anthropic', label: 'Anthropic' },
        ],
      },
      { name: 'base_url', label: '地址', kind: 'text', hint: '留空 = 用官方默认地址' },
      { name: 'api_key', label: 'API key', kind: 'secret' },
      { name: 'model', label: '模型', kind: 'text' },
      { name: 'max_steps', label: '步数上限', kind: 'int', advanced: true },
      { name: 'context_tokens', label: '上下文窗口', kind: 'int', hint: '0 = 关', advanced: true },
      { name: 'keep_recent_tokens', label: '近期保留', kind: 'int', advanced: true },
    ],
    destination: ['provider', 'base_url'],
    destinationSecret: 'api_key',
    destinationHint: '改了接入方式或地址，要重新填写 API key',
    testLabel: '测试',
  },
  {
    key: 'bots',
    label: '机器人问答',
    fields: [
      { name: 'enabled', label: '开启机器人问答', kind: 'bool', hint: '打开后开始连接已启用的机器人，关闭即断开；还要有主密钥与问答模型才真正生效' },
      { name: 'stream', label: '流式卡片', kind: 'bool', hint: '回答逐字出来；关掉后所有机器人改为分段刷新' },
      { name: 'max_steps', label: '步数上限', kind: 'int', hint: '机器人一问最多查这么多步（默认 16）；一问最长 90 秒' },
    ],
    destination: [],
  },
  {
    key: 'lark_login',
    label: 'Lark 登录',
    fields: [
      { name: 'enabled', label: '开启 Lark 登录', kind: 'bool' },
      {
        name: 'platform',
        label: '平台',
        kind: 'select',
        options: [
          { value: 'lark', label: 'Lark（国际版）' },
          { value: 'feishu', label: '飞书' },
        ],
      },
      { name: 'app_id', label: 'App ID', kind: 'text' },
      { name: 'app_secret', label: 'App Secret', kind: 'secret' },
      { name: 'self_provision', label: '自助开通', kind: 'bool', hint: '没绑定过的人第一次用 Lark 登录就直接建号进站' },
      {
        name: 'provision_roles',
        label: '自助开通的角色',
        kind: 'roles',
        hint: '不能选 admin；开着自助开通时至少选一个',
      },
      { name: 'tenant_key', label: '限定企业（tenant_key）', kind: 'text', hint: '填了就只认这个企业的用户', advanced: true },
      {
        name: 'read_email',
        label: '读取 Lark 邮箱',
        kind: 'bool',
        advanced: true,
        hint: '用邮箱 @ 前面那段起用户名。应用要先开 contact:user.email:readonly 并发版，否则 Lark 授权会报错',
      },
    ],
    destination: ['platform', 'app_id'],
    destinationSecret: 'app_secret',
    destinationHint: '改了平台或 App ID，要重新填写 App Secret',
    testLabel: '检查应用',
  },
  {
    key: 'lark_group',
    label: '通知机器人',
    fields: [
      {
        name: 'webhook',
        label: 'Webhook 地址',
        kind: 'secret',
        hint: '知识库的群通知都发到这个群：新贡献 / 新提案待审、每日摘要、新技能待审、系统告警',
      },
      { name: 'webhook_secret', label: '签名密钥', kind: 'secret', hint: '机器人没开签名校验就不填' },
    ],
    destination: [],
    testLabel: '发测试消息',
  },
  {
    key: 'notify',
    label: '通知选项',
    fields: [
      { name: 'digest_at', label: '每日摘要时刻', kind: 'text', hint: '北京时间 HH:MM；留空 = 不发' },
    ],
    destination: [],
  },
  {
    key: 'misc',
    label: '其它',
    fields: [
      { name: 'triage_enabled', label: '贡献预处理', kind: 'bool', hint: '开着且配了模型才会跑' },
    ],
    destination: [],
  },
]

export interface FormState {
  /** 非密钥字段；int 字段存数字。 */
  values: Record<string, SettingsValue>
  /** 密钥输入框里的字，初始全是 ''。 */
  secrets: Record<string, string>
  /** 点了「清除」的密钥字段。 */
  cleared: Record<string, boolean>
}

const isSecret = (f: FieldSpec) => f.kind === 'secret'

function blankOf(kind: FieldSpec['kind']): SettingsValue {
  if (kind === 'int') return 0
  if (kind === 'bool') return false
  if (kind === 'roles') return []
  return ''
}

/** 角色多选的值：数组的拷贝，别的（缺了、不是数组）当没勾。 */
function rolesOf(value: SettingsValue | undefined): string[] {
  return Array.isArray(value) ? [...value] : []
}

/**
 * 拿一个字段的「可比较的值」：字符串去首尾空白，int 转数字（转不了就保留原串，交给后端判），
 * 角色多选给一份排好序的新数组（勾选的先后不算改动）。
 */
function normalize(value: SettingsValue | undefined, kind: FieldSpec['kind']): SettingsValue {
  if (value === undefined || value === null) return blankOf(kind)
  if (kind === 'roles') return rolesOf(value).sort()
  if (kind === 'int') {
    if (typeof value === 'number') return value
    const text = String(value).trim()
    const n = Number(text)
    return text !== '' && Number.isFinite(n) ? n : text
  }
  if (typeof value === 'string') return value.trim()
  return value
}

/** 从后端的视图起一份表单：密钥框一律空，从不回填。 */
export function initialForm(spec: GroupSpec, group: SettingsGroup): FormState {
  const values: Record<string, SettingsValue> = {}
  const secrets: Record<string, string> = {}
  for (const f of spec.fields) {
    if (isSecret(f)) secrets[f.name] = ''
    // 角色多选给表单一份拷贝：勾选框改的是表单里的数组，不能碰到后端那份视图
    else if (f.kind === 'roles') values[f.name] = rolesOf(group.values[f.name])
    else values[f.name] = group.values[f.name] ?? blankOf(f.kind)
  }
  return { values, secrets, cleared: {} }
}

/** 两个「可比较的值」是不是一样：数组按逐项相等（normalize 已经排过序）。 */
function same(a: SettingsValue, b: SettingsValue): boolean {
  if (Array.isArray(a) || Array.isArray(b)) {
    return Array.isArray(a) && Array.isArray(b) && a.length === b.length && a.every((x, i) => x === b[i])
  }
  return a === b
}

export function isDirty(spec: GroupSpec, group: SettingsGroup, form: FormState): boolean {
  for (const f of spec.fields) {
    if (isSecret(f)) {
      if ((form.secrets[f.name] ?? '') !== '' || form.cleared[f.name]) return true
    } else if (!same(normalize(form.values[f.name], f.kind), normalize(group.values[f.name], f.kind))) {
      return true
    }
  }
  return false
}

/** 去向字段的比较口径：去首尾空白，地址再去掉结尾的 /。 */
function destinationValue(name: string, value: SettingsValue | undefined): string {
  const text = String(value ?? '').trim()
  return name === 'base_url' ? text.replace(/\/+$/, '') : text
}

/**
 * 去向变了、对应的密钥框空着（又没点清除）、而库里 / 环境里原来有那把密钥 → 就地提示，保存不了。
 * 点了清除也算交代过了（与后端一致：只有「沿用」的密钥才会被拦）。
 */
export function destinationNotice(spec: GroupSpec, group: SettingsGroup, form: FormState): string | null {
  const secret = spec.destinationSecret
  if (!secret || !spec.destinationHint) return null
  if ((form.secrets[secret] ?? '') !== '' || form.cleared[secret]) return null
  if (!group.secrets[secret]) return null
  const changed = spec.destination.some(
    (name) => destinationValue(name, form.values[name]) !== destinationValue(name, group.values[name]),
  )
  return changed ? spec.destinationHint : null
}

/** 请求体：非密钥字段给全；密钥字段——有字 = 那串字、清除 = ''、其余不带这个键。 */
export function toBody(spec: GroupSpec, form: FormState): SettingsBody {
  const values: Record<string, SettingsValue> = {}
  const secrets: Record<string, string> = {}
  for (const f of spec.fields) {
    if (isSecret(f)) {
      const typed = form.secrets[f.name] ?? ''
      if (typed !== '') secrets[f.name] = typed
      else if (form.cleared[f.name]) secrets[f.name] = ''
    } else {
      values[f.name] = normalize(form.values[f.name], f.kind)
    }
  }
  return { values, secrets }
}

/** 时间直接从串里取数字（后端给的是北京时间 +08:00），不过浏览器时区。 */
function shortTime(iso: string | null): string {
  const m = /^\d{4}-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})/.exec(iso ?? '')
  return m ? `${m[1]}-${m[2]} ${m[3]}:${m[4]}` : ''
}

export function sourceBadge(group: SettingsGroup): { text: string; tone: 'info' | 'ok' | 'unknown' | 'bad' } {
  if (group.state === 'unreadable') return { text: '读不出来', tone: 'bad' }
  if (group.source === 'db') {
    const parts = ['后台设置', group.updated_by ?? '', shortTime(group.updated_at)].filter(Boolean)
    return { text: parts.join(' · '), tone: 'ok' }
  }
  if (group.source === 'env') return { text: '部署配置', tone: 'info' }
  // 没有密钥的三组（机器人问答、通知选项、其它）谈不上「没配」，没存过、环境变量也没改就是默认值
  const plain = group.key === 'bots' || group.key === 'notify' || group.key === 'misc'
  return { text: plain ? '默认值' : '未配置', tone: 'unknown' }
}

export function saveLabel(group: SettingsGroup): '保存' | '保存到后台' {
  return group.source === 'db' ? '保存' : '保存到后台'
}

/** 部署配置 / 没配的卡片没动也能点（等于「接管到后台」）；后台设置的要改过才能点；读不出来的随时能点（重新填）。 */
export function canSave(spec: GroupSpec, group: SettingsGroup, form: FormState, readOnly: boolean): boolean {
  if (readOnly) return false
  if (destinationNotice(spec, group, form) !== null) return false
  return group.source !== 'db' || group.state === 'unreadable' || isDirty(spec, group, form)
}

export function secretPlaceholder(group: SettingsGroup, form: FormState, field: string): string {
  if (form.cleared[field]) return '保存后清除'
  return group.secrets[field] ? '已设置，留空 = 不改' : '未设置'
}

const FAILURE_KIND: Record<string, string> = {
  auth: '鉴权失败',
  rejected: '请求被拒',
  unreachable: '连不上',
  timeout: '超时',
  other: '出错',
}

/**
 * 测试失败给人看的一句。传进来的是 ApiError.detail：502 是 { kind, status, reason }，
 * 409 / 422 / 404 只有 { reason }，别的（null、字符串……）一律「测试失败」。
 */
export function testFailureText(detail: unknown): string {
  if (detail && typeof detail === 'object') {
    const d = detail as Record<string, unknown>
    if (typeof d.reason === 'string' && d.reason !== '') {
      if (typeof d.kind === 'string') return `${FAILURE_KIND[d.kind] ?? FAILURE_KIND.other}：${d.reason}`
      return d.reason
    }
  }
  return '测试失败'
}

/** 地址是 http:// 的（明文）要提醒一句。 */
export function plainHttp(form: FormState): boolean {
  const url = form.values.base_url
  return typeof url === 'string' && /^http:\/\//i.test(url.trim())
}
