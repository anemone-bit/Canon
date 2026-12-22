import { describe, expect, it } from 'vitest'

import type { SettingsGroup } from '../types'
import {
  GROUP_SPECS,
  canSave,
  destinationNotice,
  initialForm,
  isDirty,
  plainHttp,
  saveLabel,
  secretPlaceholder,
  sourceBadge,
  testFailureText,
  toBody,
} from './settingsForm'

const LLM: SettingsGroup = {
  key: 'llm',
  source: 'env',
  state: 'ok',
  updated_at: null,
  updated_by: null,
  env_present: true,
  values: {
    provider: 'openai',
    base_url: 'https://api.deepseek.com/v1',
    model: 'deepseek-chat',
    max_steps: 25,
    context_tokens: 0,
    keep_recent_tokens: 16000,
  },
  secrets: { api_key: true },
}
const BOTS: SettingsGroup = {
  key: 'bots',
  source: 'none',
  state: 'ok',
  updated_at: null,
  updated_by: null,
  env_present: false,
  values: { enabled: false, stream: true, max_steps: 16 },
  secrets: {},
}
const LARK: SettingsGroup = {
  key: 'lark_login',
  source: 'db',
  state: 'ok',
  updated_at: '2026-12-11T10:00:00+08:00',
  updated_by: 'henry',
  env_present: false,
  values: {
    enabled: true,
    platform: 'lark',
    app_id: 'cli_abc',
    tenant_key: '',
    self_provision: true,
    provision_roles: ['dev', 'product'],
    read_email: false,
  },
  secrets: { app_secret: true },
}
const spec = (key: string) => GROUP_SPECS.find((s) => s.key === key)!

describe('settingsForm', () => {
  it('六组、顺序与后端一致，每组的字段名对得上那张表', () => {
    expect(GROUP_SPECS.map((s) => s.key)).toEqual(['llm', 'bots', 'lark_login', 'lark_group', 'notify', 'misc'])
    expect(GROUP_SPECS.map((s) => s.label)).toEqual([
      '问答模型',
      '机器人问答',
      'Lark 登录',
      '通知机器人',
      '通知选项',
      '其它',
    ])
    expect(spec('llm').fields.map((f) => f.name)).toEqual([
      'provider',
      'base_url',
      'api_key',
      'model',
      'max_steps',
      'context_tokens',
      'keep_recent_tokens',
    ])
    expect(spec('lark_group').fields.map((f) => [f.name, f.kind])).toEqual([
      ['webhook', 'secret'],
      ['webhook_secret', 'secret'],
    ])
    expect(GROUP_SPECS.filter((s) => s.testLabel).map((s) => s.key)).toEqual(['llm', 'lark_login', 'lark_group'])
  })

  it('Lark 登录：字段、文案、去向与测试按钮照设计', () => {
    const lark = spec('lark_login')
    expect(lark.label).toBe('Lark 登录')
    expect(lark.fields.map((f) => [f.name, f.kind, f.advanced ?? false])).toEqual([
      ['enabled', 'bool', false],
      ['platform', 'select', false],
      ['app_id', 'text', false],
      ['app_secret', 'secret', false],
      ['self_provision', 'bool', false],
      ['provision_roles', 'roles', false],
      ['tenant_key', 'text', true],
      ['read_email', 'bool', true],
    ])
    expect(lark.fields.map((f) => f.label)).toEqual([
      '开启 Lark 登录',
      '平台',
      'App ID',
      'App Secret',
      '自助开通',
      '自助开通的角色',
      '限定企业（tenant_key）',
      '读取 Lark 邮箱',
    ])
    expect(lark.fields.find((f) => f.name === 'platform')!.options).toEqual([
      { value: 'lark', label: 'Lark（国际版）' },
      { value: 'feishu', label: '飞书' },
    ])
    expect(lark.fields.filter((f) => f.hint).map((f) => [f.name, f.hint])).toEqual([
      ['self_provision', '没绑定过的人第一次用 Lark 登录就直接建号进站'],
      ['provision_roles', '不能选 admin；开着自助开通时至少选一个'],
      ['tenant_key', '填了就只认这个企业的用户'],
      [
        'read_email',
        '用邮箱 @ 前面那段起用户名。应用要先开 contact:user.email:readonly 并发版，否则 Lark 授权会报错',
      ],
    ])
    expect(lark.destination).toEqual(['platform', 'app_id'])
    expect(lark.destinationSecret).toBe('app_secret')
    expect(lark.destinationHint).toBe('改了平台或 App ID，要重新填写 App Secret')
    expect(lark.testLabel).toBe('检查应用')
  })

  it('Lark 登录：没存过 → 「未配置」（带密钥的组，不是「默认值」）', () => {
    expect(sourceBadge({ ...LARK, source: 'none' })).toEqual({ text: '未配置', tone: 'unknown' })
  })

  it('角色多选：起表单是数组（拷贝，不与后端对象共用）；缺了是空数组', () => {
    const form = initialForm(spec('lark_login'), LARK)
    expect(form.values.provision_roles).toEqual(['dev', 'product'])
    expect(form.values.provision_roles).not.toBe(LARK.values.provision_roles)
    expect(initialForm(spec('lark_login'), { ...LARK, values: {} }).values.provision_roles).toEqual([])
  })

  it('角色多选 isDirty：顺序不同不算改动，多一个 / 少一个算', () => {
    const form = initialForm(spec('lark_login'), LARK)
    expect(isDirty(spec('lark_login'), LARK, form)).toBe(false)
    form.values.provision_roles = ['product', 'dev']
    expect(isDirty(spec('lark_login'), LARK, form)).toBe(false)
    form.values.provision_roles = ['product', 'dev', 'qa']
    expect(isDirty(spec('lark_login'), LARK, form)).toBe(true)
    form.values.provision_roles = ['dev']
    expect(isDirty(spec('lark_login'), LARK, form)).toBe(true)
    form.values.provision_roles = []
    expect(isDirty(spec('lark_login'), LARK, form)).toBe(true)
    // 库里存的顺序是倒的，表单里按另一个顺序勾：同样不算改动
    const reversed = { ...LARK, values: { ...LARK.values, provision_roles: ['product', 'dev'] } }
    form.values.provision_roles = ['dev', 'product']
    expect(isDirty(spec('lark_login'), reversed, form)).toBe(false)
  })

  it('角色多选的请求体：是数组（排序后），其余字段与密钥照旧', () => {
    const form = initialForm(spec('lark_login'), LARK)
    form.values.provision_roles = ['qa', 'dev']
    form.secrets.app_secret = 'sec-new'
    const body = toBody(spec('lark_login'), form)
    expect(body.values!.provision_roles).toEqual(['dev', 'qa'])
    expect(Array.isArray(body.values!.provision_roles)).toBe(true)
    expect(body.values!.enabled).toBe(true)
    expect(body.secrets).toEqual({ app_secret: 'sec-new' })
    // 请求体里的数组是新的，改它不会动表单
    ;(body.values!.provision_roles as string[]).push('x')
    expect(form.values.provision_roles).toEqual(['qa', 'dev'])
  })

  it('Lark 登录的去向：改了 App ID 而没重填 Secret → 就地提示；填了就放行', () => {
    const form = initialForm(spec('lark_login'), LARK)
    expect(destinationNotice(spec('lark_login'), LARK, form)).toBeNull()
    form.values.app_id = 'cli_other'
    expect(destinationNotice(spec('lark_login'), LARK, form)).toBe('改了平台或 App ID，要重新填写 App Secret')
    form.secrets.app_secret = 'sec-new'
    expect(destinationNotice(spec('lark_login'), LARK, form)).toBeNull()
  })

  it('机器人问答：开关、流式卡片、步数上限三项，文案照设计；没有密钥、没有测试按钮、没有高级', () => {
    const bots = spec('bots')
    expect(bots.fields.map((f) => [f.name, f.kind])).toEqual([
      ['enabled', 'bool'],
      ['stream', 'bool'],
      ['max_steps', 'int'],
    ])
    expect(bots.fields.map((f) => f.label)).toEqual(['开启机器人问答', '流式卡片', '步数上限'])
    expect(bots.fields.map((f) => f.hint)).toEqual([
      '打开后开始连接已启用的机器人，关闭即断开；还要有主密钥与问答模型才真正生效',
      '回答逐字出来；关掉后所有机器人改为分段刷新',
      '机器人一问最多查这么多步（默认 16）；一问最长 90 秒',
    ])
    expect(bots.testLabel).toBeUndefined()
    expect(bots.destination).toEqual([])
    expect(bots.destinationSecret).toBeUndefined()
    expect(bots.fields.some((f) => f.advanced)).toBe(false)
  })

  it('机器人问答：没存过、环境变量也都是默认值 → 「默认值」；环境变量改过 → 「部署配置」', () => {
    expect(sourceBadge({ ...BOTS, source: 'none' })).toEqual({ text: '默认值', tone: 'unknown' })
    expect(sourceBadge({ ...BOTS, source: 'env', env_present: true })).toEqual({ text: '部署配置', tone: 'info' })
  })

  it('机器人问答的请求体：两个开关原样、步数转成数字，没有密钥', () => {
    const form = initialForm(spec('bots'), BOTS)
    expect(form.values).toEqual({ enabled: false, stream: true, max_steps: 16 })
    expect(form.secrets).toEqual({})
    form.values = { enabled: true, stream: false, max_steps: '20' }
    expect(toBody(spec('bots'), form)).toEqual({ values: { enabled: true, stream: false, max_steps: 20 }, secrets: {} })
  })

  it('通知机器人：说明挂在 Webhook 地址下面，签名密钥的提示还在', () => {
    const [webhook, sign] = spec('lark_group').fields
    expect(webhook.hint).toBe('知识库的群通知都发到这个群：新贡献 / 新提案待审、每日摘要、新技能待审、系统告警')
    expect(sign.hint).toBe('机器人没开签名校验就不填')
    expect(spec('lark_group').testLabel).toBe('发测试消息')
  })

  it('密钥框从不回填', () => {
    expect(initialForm(spec('llm'), LLM).secrets).toEqual({ api_key: '' })
  })

  it('请求体：非密钥给全；密钥没动就不带、清除是空串、填了就是填的', () => {
    const form = initialForm(spec('llm'), LLM)
    expect(toBody(spec('llm'), form)).toEqual({ values: LLM.values, secrets: {} })
    form.values.model = '  deepseek-reasoner '
    form.secrets.api_key = 'sk-new'
    expect(toBody(spec('llm'), form)).toEqual({
      values: { ...LLM.values, model: 'deepseek-reasoner' },
      secrets: { api_key: 'sk-new' },
    })
    form.secrets.api_key = ''
    form.cleared.api_key = true
    expect(toBody(spec('llm'), form).secrets).toEqual({ api_key: '' })
  })

  it('去向变了而密钥框空着：就地提示，保存不了；填了密钥就行；结尾多个斜杠不算变', () => {
    const form = initialForm(spec('llm'), LLM)
    form.values.base_url = 'https://api.deepseek.com/v1/'
    expect(destinationNotice(spec('llm'), LLM, form)).toBeNull()
    form.values.base_url = 'https://other.example/v1'
    expect(destinationNotice(spec('llm'), LLM, form)).toBe('改了接入方式或地址，要重新填写 API key')
    expect(canSave(spec('llm'), LLM, form, false)).toBe(false)
    form.secrets.api_key = 'sk-new'
    expect(destinationNotice(spec('llm'), LLM, form)).toBeNull()
    expect(canSave(spec('llm'), LLM, form, false)).toBe(true)
  })

  it('保存按钮：部署配置的卡片没动也能点、叫「保存到后台」；后台设置的没动不能点', () => {
    expect(saveLabel(LLM)).toBe('保存到后台')
    expect(canSave(spec('llm'), LLM, initialForm(spec('llm'), LLM), false)).toBe(true)
    const db = { ...LLM, source: 'db' as const, updated_at: '2026-12-09T14:20:00+08:00', updated_by: 'henry' }
    expect(saveLabel(db)).toBe('保存')
    expect(canSave(spec('llm'), db, initialForm(spec('llm'), db), false)).toBe(false)
    expect(canSave(spec('llm'), { ...db, state: 'unreadable' }, initialForm(spec('llm'), db), false)).toBe(true)
    expect(canSave(spec('llm'), LLM, initialForm(spec('llm'), LLM), true)).toBe(false)
  })

  it('来源标记四种，外加两组的「默认值」', () => {
    expect(sourceBadge(LLM)).toEqual({ text: '部署配置', tone: 'info' })
    expect(
      sourceBadge({ ...LLM, source: 'db', updated_at: '2026-12-09T14:20:00+08:00', updated_by: 'henry' }),
    ).toEqual({ text: '后台设置 · henry · 12-09 14:20', tone: 'ok' })
    expect(sourceBadge({ ...LLM, source: 'none' }).text).toBe('未配置')
    expect(sourceBadge({ ...LLM, key: 'notify', source: 'none' }).text).toBe('默认值')
    expect(sourceBadge({ ...LLM, source: 'db', state: 'unreadable' })).toEqual({ text: '读不出来', tone: 'bad' })
  })

  it('密钥框的占位文字', () => {
    const form = initialForm(spec('llm'), LLM)
    expect(secretPlaceholder(LLM, form, 'api_key')).toBe('已设置，留空 = 不改')
    expect(secretPlaceholder({ ...LLM, secrets: { api_key: false } }, form, 'api_key')).toBe('未设置')
    form.cleared.api_key = true
    expect(secretPlaceholder(LLM, form, 'api_key')).toBe('保存后清除')
  })

  it('测试失败的文案', () => {
    expect(
      testFailureText({ kind: 'auth', status: 401, reason: '模型请求失败：模型服务拒绝了密钥（HTTP 401）' }),
    ).toBe('鉴权失败：模型请求失败：模型服务拒绝了密钥（HTTP 401）')
    expect(testFailureText({ kind: 'timeout', status: null, reason: 'x' })).toBe('超时：x')
    expect(testFailureText({ reason: '这一组没有 Webhook 地址' })).toBe('这一组没有 Webhook 地址')
    expect(testFailureText(null)).toBe('测试失败')
  })

  it('http 的地址要提醒明文', () => {
    const form = initialForm(spec('llm'), LLM)
    expect(plainHttp(form)).toBe(false)
    form.values.base_url = 'http://gateway.intra/v1'
    expect(plainHttp(form)).toBe(true)
  })

  it('isDirty：非密钥字段变、密钥框有字、点了清除，任一都算改过', () => {
    const form = initialForm(spec('llm'), LLM)
    expect(isDirty(spec('llm'), LLM, form)).toBe(false)
    form.values.model = 'x'
    expect(isDirty(spec('llm'), LLM, form)).toBe(true)
    const f2 = initialForm(spec('llm'), LLM)
    f2.secrets.api_key = 'sk-new'
    expect(isDirty(spec('llm'), LLM, f2)).toBe(true)
    const f3 = initialForm(spec('llm'), LLM)
    f3.cleared.api_key = true
    expect(isDirty(spec('llm'), LLM, f3)).toBe(true)
  })

  it('没配过密钥时，去向变了也不拦（没有旧密钥可作废）', () => {
    const none = { ...LLM, secrets: { api_key: false } }
    const form = initialForm(spec('llm'), none)
    form.values.base_url = 'https://other.example/v1'
    expect(destinationNotice(spec('llm'), none, form)).toBeNull()
  })

  it('去向变了但点了清除：算交代过了（与后端一致，只有沿用的密钥才拦）', () => {
    const form = initialForm(spec('llm'), LLM)
    form.values.provider = 'anthropic'
    expect(destinationNotice(spec('llm'), LLM, form)).not.toBeNull()
    form.cleared.api_key = true
    expect(destinationNotice(spec('llm'), LLM, form)).toBeNull()
  })

  it('int 字段存数字；notify 的 digest_at 去空白，只有这一个字段', () => {
    const notify: SettingsGroup = {
      key: 'notify',
      source: 'none',
      state: 'ok',
      updated_at: null,
      updated_by: null,
      env_present: false,
      values: { digest_at: '09:30' },
      secrets: {},
    }
    const form = initialForm(spec('notify'), notify)
    form.values.digest_at = ' 10:00 '
    expect(toBody(spec('notify'), form)).toEqual({ values: { digest_at: '10:00' }, secrets: {} })
    expect(spec('llm').fields.find((f) => f.name === 'max_steps')!.kind).toBe('int')
  })
})
