import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h } from 'vue'

const saveSettings = vi.hoisted(() => vi.fn())
const resetSettings = vi.hoisted(() => vi.fn())
const testSettings = vi.hoisted(() => vi.fn())
const askDialog = vi.hoisted(() => vi.fn())
const copyText = vi.hoisted(() => vi.fn())

vi.mock('../../api', async () => {
  const actual = await vi.importActual<typeof import('../../api')>('../../api')
  return { ...actual, api: { ...actual.api, saveSettings, resetSettings, testSettings } }
})
vi.mock('../../lib/clipboard', () => ({ copyText }))

import { ApiError } from '../../api'
import { GROUP_SPECS, toBody, initialForm } from '../../lib/settingsForm'
import { useToast } from '../../stores/toast'
import type { SettingsGroup, SettingsGroupKey, SettingsPayload } from '../../types'
import SettingsCard from './SettingsCard.vue'

// AskDialog 换成 stub：ask 返回 askDialog 的结果（true / false）
const AskStub = defineComponent({
  setup(_, { expose }) {
    expose({ ask: askDialog })
    return () => h('div', { class: 'askstub' })
  },
})

const specOf = (key: SettingsGroupKey) => GROUP_SPECS.find((s) => s.key === key)!

function llm(over: Partial<SettingsGroup> = {}): SettingsGroup {
  return {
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
    ...over,
  }
}

function hook(over: Partial<SettingsGroup> = {}): SettingsGroup {
  return {
    key: 'lark_group',
    source: 'db',
    state: 'ok',
    updated_at: '2026-12-09T14:20:11+08:00',
    updated_by: 'henry',
    env_present: true,
    values: {},
    secrets: { webhook: true, webhook_secret: false },
    ...over,
  }
}

function bots(over: Partial<SettingsGroup> = {}): SettingsGroup {
  return {
    key: 'bots',
    source: 'none',
    state: 'ok',
    updated_at: null,
    updated_by: null,
    env_present: false,
    values: { enabled: false, stream: true, max_steps: 16 },
    secrets: {},
    ...over,
  }
}

function larkGroup(over: Partial<SettingsGroup> = {}): SettingsGroup {
  return {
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
      provision_roles: ['dev'],
      read_email: false,
    },
    secrets: { app_secret: true },
    ...over,
  }
}

type LarkInfo = NonNullable<SettingsPayload['lark_login']>
const CALLBACK = 'https://kb.example.com/api/auth/lark/callback'
function larkInfo(over: Partial<LarkInfo> = {}): LarkInfo {
  return { callback_url: CALLBACK, effective: true, missing: [], passwordless: 0, ...over }
}

let wrapper: VueWrapper | null = null

function mountCard(group: SettingsGroup, readOnly = false, extra: Record<string, unknown> = {}) {
  wrapper = mount(SettingsCard, {
    props: { group, spec: specOf(group.key), readOnly, ...extra },
    attachTo: document.body,
    global: { stubs: { AskDialog: AskStub } },
  })
  return wrapper
}

const btn = (w: VueWrapper, text: string) => w.findAll('button').find((b) => b.text() === text)
const pwd = (w: VueWrapper, i = 0) => w.findAll('input[type="password"]')[i]
const isDisabled = (el: { attributes: (k: string) => string | undefined } | undefined) =>
  el?.attributes('disabled') !== undefined

beforeEach(() => {
  setActivePinia(createPinia())
  for (const fn of [saveSettings, resetSettings, testSettings, askDialog, copyText]) fn.mockReset()
  askDialog.mockResolvedValue(true)
  copyText.mockResolvedValue(true)
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
})

describe('设置卡片：表单', () => {
  it('密钥框是 password、初始为空；已设置的密钥有「清除」', () => {
    const w = mountCard(llm())
    const key = pwd(w)
    expect(key.element.getAttribute('autocomplete')).toBe('new-password')
    expect((key.element as HTMLInputElement).value).toBe('')
    expect(key.attributes('placeholder')).toBe('已设置，留空 = 不改')
    expect(btn(w, '清除')).toBeTruthy()
    // 密钥原文不会出现在 DOM 里（除了输入框里敲的字）
    expect(w.html()).not.toContain('sk-')
  })

  it('没设置的密钥：占位是「未设置」、没有「清除」', () => {
    const w = mountCard(hook({ secrets: { webhook: true, webhook_secret: false } }))
    expect(pwd(w, 1).attributes('placeholder')).toBe('未设置')
    expect(w.findAll('button').filter((b) => b.text() === '清除')).toHaveLength(1)
  })

  it('点「清除」：变「撤销」、清空并禁用输入框、占位改成「保存后清除」；再点还原', async () => {
    const w = mountCard(llm({ source: 'db', updated_by: 'henry', updated_at: '2026-12-09T14:20:00+08:00' }))
    await pwd(w).setValue('typed-key-123')
    await btn(w, '清除')!.trigger('click')
    expect((pwd(w).element as HTMLInputElement).value).toBe('')
    expect(isDisabled(pwd(w))).toBe(true)
    expect(pwd(w).attributes('placeholder')).toBe('保存后清除')
    expect(btn(w, '撤销')).toBeTruthy()
    await btn(w, '撤销')!.trigger('click')
    expect(isDisabled(pwd(w))).toBe(false)
    expect(btn(w, '清除')).toBeTruthy()
  })

  it('通知机器人：两个密钥框、说明与签名提示都在、有「发测试消息」', () => {
    const w = mountCard(hook())
    expect(w.findAll('input[type="password"]')).toHaveLength(2)
    expect(w.findAll('select')).toHaveLength(0)
    const hints = w.findAll('.hint').map((h) => h.text())
    expect(hints).toEqual([
      '知识库的群通知都发到这个群：新贡献 / 新提案待审、每日摘要、新技能待审、系统告警',
      '机器人没开签名校验就不填',
    ])
    expect(btn(w, '发测试消息')).toBeTruthy()
  })

  it('高级收在 <details> 里，摘要写出当前值；上下文窗口 0 写「关」', async () => {
    const w = mountCard(llm())
    const details = w.get('details')
    expect(details.get('summary').text()).toBe('高级（步数上限 25 · 上下文窗口 关 · 近期保留 16000）')
    expect(details.findAll('input').length).toBe(3)
    await details.findAll('input')[1].setValue('8000')
    expect(details.get('summary').text()).toBe('高级（步数上限 25 · 上下文窗口 8000 · 近期保留 16000）')
  })

  it('布尔字段画成勾选框，其它组没有测试按钮', async () => {
    const group: SettingsGroup = {
      key: 'misc',
      source: 'none',
      state: 'ok',
      updated_at: null,
      updated_by: null,
      env_present: false,
      values: { triage_enabled: true },
      secrets: {},
    }
    const w = mountCard(group)
    expect((w.get('input[type="checkbox"]').element as HTMLInputElement).checked).toBe(true)
    expect(w.findAll('input').length).toBe(1)
    expect(w.text()).not.toContain('git 地址')
    expect(w.findAll('button').map((b) => b.text())).toEqual(['保存到后台'])
  })

  it('通知选项只有每日摘要时刻一个字段：没有勾选框，也没有测试按钮', async () => {
    const group: SettingsGroup = {
      key: 'notify',
      source: 'none',
      state: 'ok',
      updated_at: null,
      updated_by: null,
      env_present: false,
      values: { digest_at: '09:30' },
      secrets: {},
    }
    const w = mountCard(group)
    expect(w.findAll('input[type="checkbox"]').length).toBe(0)
    expect((w.get('input').element as HTMLInputElement).value).toBe('09:30')
    expect(w.text()).not.toContain('私信')
    expect(w.findAll('button').map((b) => b.text())).toEqual(['保存到后台'])
  })
})

describe('设置卡片：机器人问答', () => {
  it('两个勾选框、一个数字输入，三项的说明都在；没有密钥框、没有高级、没有测试按钮', () => {
    const w = mountCard(bots())
    const boxes = w.findAll('input[type="checkbox"]')
    expect(boxes).toHaveLength(2)
    expect(boxes.map((b) => (b.element as HTMLInputElement).checked)).toEqual([false, true])
    const steps = w.findAll('input[inputmode="numeric"]')
    expect(steps).toHaveLength(1)
    expect((steps[0].element as HTMLInputElement).value).toBe('16')
    expect(w.findAll('input')).toHaveLength(3)
    expect(w.findAll('input[type="password"]')).toHaveLength(0)
    expect(w.find('details').exists()).toBe(false)
    expect(w.findAll('.hint').map((h) => h.text())).toEqual([
      '打开后开始连接已启用的机器人，关闭即断开；还要有主密钥与问答模型才真正生效',
      '回答逐字出来；关掉后所有机器人改为分段刷新',
      '机器人一问最多查这么多步（默认 16）；一问最长 90 秒',
    ])
    expect(w.findAll('button').map((b) => b.text())).toEqual(['保存到后台'])
    expect(w.get('.cardhead .badge').text()).toBe('默认值')
  })

  it('来源是默认值：保存先问「保存到后台？」，确认后发三项；等回应的时候是「保存中…」、不重复发', async () => {
    let answer: (v: SettingsGroup) => void = () => {}
    saveSettings.mockReturnValue(new Promise<SettingsGroup>((r) => (answer = r)))
    const w = mountCard(bots())
    await w.findAll('input[type="checkbox"]')[0].setValue(true)
    await btn(w, '保存到后台')!.trigger('click')
    await flushPromises()
    expect(askDialog).toHaveBeenCalledWith({
      title: '保存到后台？',
      message: '保存后这一组由后台说了算，部署配置里的不再生效；可以随时恢复。',
    })
    expect(saveSettings).toHaveBeenCalledTimes(1)
    expect(saveSettings).toHaveBeenCalledWith('bots', { values: { enabled: true, stream: true, max_steps: 16 }, secrets: {} })
    // 关开关时后端要等连接收尾（最多约 5 秒）：这段时间按钮一直是「保存中…」且禁用
    const busy = btn(w, '保存中…')!
    expect(isDisabled(busy)).toBe(true)
    await busy.trigger('click')
    await flushPromises()
    expect(saveSettings).toHaveBeenCalledTimes(1)
    const saved = bots({
      source: 'db',
      updated_by: 'henry',
      updated_at: '2026-12-11T10:00:00+08:00',
      values: { enabled: true, stream: true, max_steps: 16 },
    })
    answer(saved)
    await flushPromises()
    expect(w.emitted('saved')).toEqual([[saved]])
    expect(w.get('.cardhead .badge').text()).toBe('后台设置 · henry · 12-11 10:00')
  })

  it('readOnly 为假（没配主密钥时页面对这一组也这么传——它没有密钥字段）：控件都能动、能点保存', () => {
    const w = mountCard(bots(), false)
    for (const el of w.findAll('input')) expect(isDisabled(el)).toBe(false)
    expect(isDisabled(btn(w, '保存到后台'))).toBe(false)
  })

  it('恢复为部署配置：没有密钥字段，确认框不提「密钥会删掉」', async () => {
    resetSettings.mockResolvedValue(bots())
    const w = mountCard(bots({ source: 'db', updated_by: 'henry', updated_at: '2026-12-11T10:00:00+08:00' }))
    await btn(w, '恢复为部署配置')!.trigger('click')
    await flushPromises()
    expect(askDialog).toHaveBeenCalledWith({
      title: '恢复为部署配置？',
      message: '这一组会回到环境变量里那份。',
      danger: true,
    })
    expect(resetSettings).toHaveBeenCalledWith('bots')
  })
})

describe('设置卡片：Lark 登录', () => {
  const ROLES = ['dev', 'product', 'qa']
  const mountLark = (over: Partial<SettingsGroup> = {}, info: Partial<LarkInfo> = {}, roles = ROLES) =>
    mountCard(larkGroup(over), false, { roles, larkLogin: larkInfo(info) })
  const roleChips = (w: VueWrapper) => w.findAll('.rolepick label.checkchip')

  it('角色多选：勾选框列表的选项就是传入的 roles（按给定顺序），已存的角色是勾着的', () => {
    const w = mountLark({}, {}, ['product', 'dev', 'qa'])
    expect(roleChips(w).map((c) => c.text())).toEqual(['product', 'dev', 'qa'])
    expect(roleChips(w).map((c) => (c.get('input').element as HTMLInputElement).checked)).toEqual([false, true, false])
    expect(roleChips(w).map((c) => c.classes().includes('on'))).toEqual([false, true, false])
    // 字段名与提示在
    expect(w.get('.rolepick').text()).not.toContain('admin')
    expect(w.text()).toContain('自助开通的角色')
    expect(w.text()).toContain('不能选 admin；开着自助开通时至少选一个')
  })

  it('角色多选：已存的角色不在选项里了（角色被删）→ 仍显示、勾着，可以取消勾选；取消后保存的请求体里没有它', async () => {
    saveSettings.mockResolvedValue(larkGroup())
    const w = mountLark({ values: { ...larkGroup().values, provision_roles: ['dev', 'ghost'] } }, {}, ['dev', 'product'])
    expect(roleChips(w).map((c) => c.text())).toEqual(['dev', 'product', 'ghost'])
    const ghost = roleChips(w)[2].get('input')
    expect((ghost.element as HTMLInputElement).checked).toBe(true)
    await ghost.setValue(false)
    // 取消之后还在列表里（想反悔能再勾回来）
    expect(roleChips(w).map((c) => c.text())).toEqual(['dev', 'product', 'ghost'])
    await btn(w, '保存')!.trigger('click')
    await flushPromises()
    expect(saveSettings).toHaveBeenCalledTimes(1)
    expect(saveSettings.mock.calls[0][1].values.provision_roles).toEqual(['dev'])
  })

  it('角色多选：勾上一项才点得了「保存」；请求体里是数组，其余字段照常给全', async () => {
    saveSettings.mockResolvedValue(larkGroup())
    const w = mountLark()
    expect(isDisabled(btn(w, '保存'))).toBe(true)
    await roleChips(w)[1].get('input').setValue(true)
    expect(roleChips(w)[1].classes()).toContain('on')
    expect(isDisabled(btn(w, '保存'))).toBe(false)
    await btn(w, '保存')!.trigger('click')
    await flushPromises()
    expect(saveSettings).toHaveBeenCalledWith('lark_login', {
      values: {
        enabled: true,
        platform: 'lark',
        app_id: 'cli_abc',
        tenant_key: '',
        self_provision: true,
        provision_roles: ['dev', 'product'],
        read_email: false,
      },
      secrets: {},
    })
  })

  it('角色多选：再勾回原样（顺序不同也算）就不算改动', async () => {
    const w = mountLark({ values: { ...larkGroup().values, provision_roles: ['dev', 'product'] } })
    await roleChips(w)[1].get('input').setValue(false)
    expect(isDisabled(btn(w, '保存'))).toBe(false)
    await roleChips(w)[1].get('input').setValue(true)
    expect(isDisabled(btn(w, '保存'))).toBe(true)
  })

  it('readOnly（没配主密钥）：勾选框也禁用', () => {
    const w = mountCard(larkGroup(), true, { roles: ROLES, larkLogin: larkInfo() })
    expect(roleChips(w)).toHaveLength(3)
    for (const c of roleChips(w)) expect(isDisabled(c.get('input'))).toBe(true)
  })

  it('回调地址与「复制」在，并写明登记到哪里；点复制调剪贴板，toast 报「已复制」', async () => {
    const w = mountLark()
    const info = w.get('.larkinfo')
    expect(info.get('code').text()).toBe(CALLBACK)
    expect(info.text()).toContain('登记到 Lark 应用的 开发配置 → 安全设置 → 重定向 URL')
    await btn(w, '复制')!.trigger('click')
    await flushPromises()
    expect(copyText).toHaveBeenCalledWith(CALLBACK)
    expect(useToast().items.map((t) => t.text)).toContain('已复制到剪贴板')
  })

  it('复制失败：toast 说浏览器不让复制', async () => {
    copyText.mockResolvedValue(false)
    const w = mountLark()
    await btn(w, '复制')!.trigger('click')
    await flushPromises()
    expect(useToast().items.map((t) => [t.text, t.tone])).toContainEqual(['浏览器不让复制，手动选中吧', 'warn'])
  })

  it('没配对外地址（callback_url 为空）：不画地址与「复制」，说先配 CANON_PUBLIC_URL', () => {
    const w = mountLark({}, { callback_url: null, effective: false, missing: ['对外地址（CANON_PUBLIC_URL）'] })
    const info = w.get('.larkinfo')
    expect(info.text()).toContain('先在部署里配 CANON_PUBLIC_URL')
    expect(info.find('code.callback-url').exists()).toBe(false)
    expect(btn(w, '复制')).toBeUndefined()
  })

  it('开着但没生效：逐条说缺什么（顿号连）；生效了、或没开，都没有这一句', () => {
    const w = mountLark({}, { effective: false, missing: ['App ID', 'App Secret'] })
    expect(w.get('.larkinfo').text()).toContain('还没有生效：缺 App ID、App Secret')
    wrapper?.unmount()
    expect(mountLark({}, { effective: true, missing: [] }).text()).not.toContain('还没有生效')
    wrapper?.unmount()
    // 开关关着：后端不给 missing（空），也不提
    expect(mountLark({}, { effective: false, missing: [] }).text()).not.toContain('还没有生效')
  })

  it('有账号只能用 Lark 登录（passwordless > 0）：写明人数与后果；为 0 不写', () => {
    const w = mountLark({}, { passwordless: 2 })
    expect(w.get('.larkinfo').text()).toContain(
      '有 2 个账号只能用 Lark 登录（没有密码）；关掉或换应用后，他们要找管理员重置密码才能登录',
    )
    wrapper?.unmount()
    expect(mountLark({}, { passwordless: 0 }).text()).not.toContain('只能用 Lark 登录')
  })

  it('常驻两句提醒；测试按钮旁注「重定向地址有没有登记，这里测不出来」', () => {
    const w = mountLark()
    const info = w.get('.larkinfo').text()
    expect(info).toContain('开了自助开通，能进站的人 = Lark 应用「可用范围」里的人')
    expect(info).toContain('换成另一个企业的应用后，大家的绑定都会失效，要重新绑定')
    expect(w.get('.formfoot').text()).toContain('重定向地址有没有登记，这里测不出来')
  })

  it('信息块在字段上方；别的卡片（问答模型）没有它，也没有那句旁注', () => {
    const w = mountLark()
    const names = Array.from((w.element as HTMLElement).children).map((el) => el.className)
    expect(names.findIndex((c) => c.includes('larkinfo'))).toBeLessThan(names.findIndex((c) => c.includes('formgrid')))
    wrapper?.unmount()
    const llmCard = mountCard(llm(), false, { roles: ROLES, larkLogin: larkInfo() })
    expect(llmCard.find('.larkinfo').exists()).toBe(false)
    expect(llmCard.text()).not.toContain('重定向地址有没有登记')
  })

  it('后端没给 lark_login：不画信息块，卡片其余照常', () => {
    const w = mountCard(larkGroup(), false, { roles: ROLES })
    expect(w.find('.larkinfo').exists()).toBe(false)
    expect(roleChips(w)).toHaveLength(3)
  })

  it('改了 App ID 而 Secret 没重填：就地显示「改了平台或 App ID，要重新填写 App Secret」，保存与检查都禁用', async () => {
    const w = mountLark()
    expect(w.find('.notice-warn.destnote').exists()).toBe(false)
    await w.get('input:not([type])').setValue('cli_other')
    expect(w.get('.destnote').text()).toBe('改了平台或 App ID，要重新填写 App Secret')
    expect(isDisabled(btn(w, '保存'))).toBe(true)
    expect(isDisabled(btn(w, '检查应用'))).toBe(true)
    await pwd(w).setValue('new-secret')
    expect(w.find('.destnote').exists()).toBe(false)
    expect(isDisabled(btn(w, '保存'))).toBe(false)
    expect(isDisabled(btn(w, '检查应用'))).toBe(false)
  })

  it('改了平台也一样要重填 Secret', async () => {
    const w = mountLark()
    await w.get('select').setValue('feishu')
    expect(w.get('.destnote').text()).toBe('改了平台或 App ID，要重新填写 App Secret')
  })

  it('有「检查应用」按钮；点了用表单里现在的值试，成功说「App ID 与 App Secret 对得上」（不是「已发出」）', async () => {
    testSettings.mockResolvedValue({ ok: true })
    const w = mountLark()
    expect(btn(w, '检查应用')).toBeTruthy()
    expect(btn(w, '测试')).toBeUndefined()
    await btn(w, '检查应用')!.trigger('click')
    await flushPromises()
    expect(testSettings).toHaveBeenCalledTimes(1)
    expect(testSettings.mock.calls[0][0]).toBe('lark_login')
    expect(testSettings.mock.calls[0][1].values.provision_roles).toEqual(['dev'])
    expect(w.get('.testresult').text()).toBe('App ID 与 App Secret 对得上')
  })

  it('检查失败：显示上游的原因', async () => {
    testSettings.mockRejectedValue(
      new ApiError(502, '被拒：app secret invalid', { kind: 'rejected', status: null, reason: 'app secret invalid' }),
    )
    const w = mountLark()
    await btn(w, '检查应用')!.trigger('click')
    await flushPromises()
    expect(w.get('.testresult').text()).toBe('请求被拒：app secret invalid')
  })

  it('高级收着「限定企业」与「读取 Lark 邮箱」；摘要里开关写「开 / 关」、没填的写「未填」', async () => {
    const w = mountLark()
    const details = w.get('details')
    expect(details.get('summary').text()).toBe('高级（限定企业（tenant_key） 未填 · 读取 Lark 邮箱 关）')
    expect(details.findAll('input')).toHaveLength(2)
    expect(details.text()).toContain('填了就只认这个企业的用户')
    expect(details.text()).toContain('contact:user.email:readonly')
    await details.get('input:not([type])').setValue('tk_1')
    await details.get('input[type="checkbox"]').setValue(true)
    expect(details.get('summary').text()).toBe('高级（限定企业（tenant_key） tk_1 · 读取 Lark 邮箱 开）')
  })

  it('没存过：「未配置」，保存先确认「保存到后台？」', async () => {
    askDialog.mockResolvedValue(false)
    const w = mountLark({ source: 'none', updated_at: null, updated_by: null, secrets: { app_secret: false } })
    expect(w.get('.cardhead .badge').text()).toBe('未配置')
    await btn(w, '保存到后台')!.trigger('click')
    await flushPromises()
    expect(askDialog).toHaveBeenCalledTimes(1)
    expect(saveSettings).not.toHaveBeenCalled()
  })
})

describe('设置卡片：来源标记', () => {
  const badge = (w: VueWrapper) => w.get('.cardhead .badge')

  it('部署配置', () => {
    const b = badge(mountCard(llm()))
    expect(b.text()).toBe('部署配置')
    expect(b.classes()).toContain('badge-info')
  })

  it('后台设置 · 谁 · 何时', () => {
    const b = badge(mountCard(hook()))
    expect(b.text()).toBe('后台设置 · henry · 12-09 14:20')
    expect(b.classes()).toContain('badge-ok')
  })

  it('未配置', () => {
    const b = badge(mountCard(hook({ source: 'none', updated_at: null, updated_by: null, env_present: false })))
    expect(b.text()).toBe('未配置')
    expect(b.classes()).toContain('badge-unknown')
  })

  it('读不出来（红）', () => {
    const b = badge(mountCard(hook({ state: 'unreadable' })))
    expect(b.text()).toBe('读不出来')
    expect(b.classes()).toContain('badge-bad')
  })
})

describe('设置卡片：保存', () => {
  it('部署配置的卡片点「保存到后台」先确认；取消就不发请求', async () => {
    askDialog.mockResolvedValue(false)
    const w = mountCard(llm())
    await btn(w, '保存到后台')!.trigger('click')
    await flushPromises()
    expect(askDialog).toHaveBeenCalledWith({
      title: '保存到后台？',
      message: '保存后这一组由后台说了算，部署配置里的不再生效；可以随时恢复。',
    })
    expect(saveSettings).not.toHaveBeenCalled()
  })

  it('确认后调 saveSettings(group, toBody)；成功 emit saved 带后端返回的组、toast、密钥框清空、按钮回到禁用', async () => {
    const saved = llm({ source: 'db', updated_by: 'henry', updated_at: '2026-12-09T15:00:00+08:00', env_present: true })
    saveSettings.mockResolvedValue(saved)
    const w = mountCard(llm())
    await pwd(w).setValue('sk-NEWKEY0001')
    const expected = toBody(specOf('llm'), {
      ...initialForm(specOf('llm'), llm()),
      secrets: { api_key: 'sk-NEWKEY0001' },
    })
    await btn(w, '保存到后台')!.trigger('click')
    await flushPromises()
    expect(saveSettings).toHaveBeenCalledTimes(1)
    expect(saveSettings).toHaveBeenCalledWith('llm', expected)
    expect(w.emitted('saved')).toEqual([[saved]])
    expect(useToast().items.map((t) => t.text)).toContain('已保存，立即生效')
    expect((pwd(w).element as HTMLInputElement).value).toBe('')
    // 卡片自己按返回的组更新：来源标记、按钮名都变了，表单没动 → 「保存」禁用
    expect(w.get('.cardhead .badge').text()).toContain('后台设置')
    expect(isDisabled(btn(w, '保存'))).toBe(true)
  })

  it('来源已经是后台设置：不再确认；表单动过才能点「保存」', async () => {
    saveSettings.mockResolvedValue(llm({ source: 'db' }))
    const w = mountCard(llm({ source: 'db', updated_by: 'henry', updated_at: '2026-12-09T14:20:00+08:00' }))
    expect(isDisabled(btn(w, '保存'))).toBe(true)
    await w.get('input:not([type])').setValue('https://api.example.com/v1')
    await pwd(w).setValue('sk-NEWKEY0002')
    expect(isDisabled(btn(w, '保存'))).toBe(false)
    await btn(w, '保存')!.trigger('click')
    await flushPromises()
    expect(askDialog).not.toHaveBeenCalled()
    expect(saveSettings).toHaveBeenCalledTimes(1)
  })

  it('保存失败：把后端的原因显示在卡片里，不 emit', async () => {
    saveSettings.mockRejectedValue(
      new ApiError(409, '改了接入方式或地址，要重新填写 API key', { reason: '改了接入方式或地址，要重新填写 API key' }),
    )
    const w = mountCard(llm())
    await btn(w, '保存到后台')!.trigger('click')
    await flushPromises()
    expect(w.get('.notice-bad').text()).toContain('改了接入方式或地址，要重新填写 API key')
    expect(w.emitted('saved')).toBeUndefined()
    // 失败后按钮可以再点
    expect(isDisabled(btn(w, '保存到后台'))).toBe(false)
  })

  it('改了地址而没填 key：出现就地提示，保存与测试都禁用', async () => {
    const w = mountCard(llm())
    await w.get('input:not([type])').setValue('https://evil.example.com/v1')
    expect(w.get('.notice-warn').text()).toBe('改了接入方式或地址，要重新填写 API key')
    expect(isDisabled(btn(w, '保存到后台'))).toBe(true)
    expect(isDisabled(btn(w, '测试'))).toBe(true)
    await pwd(w).setValue('sk-NEWKEY0003')
    expect(w.find('.notice-warn').exists()).toBe(false)
    expect(isDisabled(btn(w, '保存到后台'))).toBe(false)
    expect(isDisabled(btn(w, '测试'))).toBe(false)
  })

  it('http 的地址出现明文提示（只有问答模型）', async () => {
    const w = mountCard(llm())
    expect(w.text()).not.toContain('明文传输')
    await w.get('input:not([type])').setValue('http://10.0.0.5:8000/v1')
    await pwd(w).setValue('sk-NEWKEY0004')
    const warn = w.findAll('.notice-warn').map((n) => n.text())
    expect(warn).toContain('这个地址是明文传输（http），API key 会不加密地发出去。')
  })
})

describe('设置卡片：测试', () => {
  it('成功显示「连接正常 · m9 · 820 毫秒」；改表单后结果条消失', async () => {
    testSettings.mockResolvedValue({ ok: true, model: 'm9', ms: 820 })
    const w = mountCard(llm())
    await btn(w, '测试')!.trigger('click')
    await flushPromises()
    expect(testSettings).toHaveBeenCalledWith('llm', toBody(specOf('llm'), initialForm(specOf('llm'), llm())))
    expect(w.get('.testresult').text()).toBe('连接正常 · m9 · 820 毫秒')
    await w.findAll('input:not([type])')[1].setValue('another-model')
    await flushPromises()
    expect(w.find('.testresult').exists()).toBe(false)
  })

  it('Lark 的成功：「已发出，去 Lark 里看一眼」', async () => {
    testSettings.mockResolvedValue({ ok: true })
    const w = mountCard(hook())
    await btn(w, '发测试消息')!.trigger('click')
    await flushPromises()
    expect(w.get('.testresult').text()).toBe('已发出，去 Lark 里看一眼')
  })

  it('失败显示「鉴权失败：…」（502 的 detail）', async () => {
    testSettings.mockRejectedValue(
      new ApiError(502, '鉴权失败：上游不认这把 key', { kind: 'auth', status: 401, reason: '上游不认这把 key' }),
    )
    const w = mountCard(llm())
    await btn(w, '测试')!.trigger('click')
    await flushPromises()
    const result = w.get('.testresult')
    expect(result.text()).toBe('鉴权失败：上游不认这把 key')
    expect(result.classes()).toContain('notice-bad')
  })

  it('测试发出去之后表单又改了：回来的结果不算数，不显示', async () => {
    let finish: (v: unknown) => void = () => {}
    testSettings.mockReturnValue(new Promise((r) => (finish = r)))
    const w = mountCard(llm())
    await btn(w, '测试')!.trigger('click')
    await w.findAll('input:not([type])')[1].setValue('another-model')
    await flushPromises()
    finish({ ok: true, model: 'm9', ms: 5 })
    await flushPromises()
    expect(w.find('.testresult').exists()).toBe(false)
    expect(isDisabled(btn(w, '测试'))).toBe(false)
  })

  it('敲进去的密钥只在输入框里：不进 DOM 的别处（含保存失败的提示）', async () => {
    saveSettings.mockRejectedValue(new ApiError(422, '密钥格式不对', { reason: '密钥格式不对' }))
    const w = mountCard(llm())
    await pwd(w).setValue('sk-SENTINELSECRET0001')
    await btn(w, '保存到后台')!.trigger('click')
    await flushPromises()
    expect(w.html()).not.toContain('sk-SENTINELSECRET0001')
    expect(w.text()).not.toContain('sk-SENTINELSECRET0001')
  })

  it('测试按钮带说明：用表单里现在的值试一次，不保存', () => {
    const w = mountCard(llm())
    expect(btn(w, '测试')!.attributes('title')).toBe('用表单里现在的值试一次，不保存')
  })
})

describe('设置卡片：进行中不重复发请求', () => {
  it('测试进行中再点：只调一次，文字是「测试中…」且 disabled，保存也 disabled', async () => {
    testSettings.mockReturnValue(new Promise(() => {}))
    const w = mountCard(llm())
    const test = btn(w, '测试')!
    await test.trigger('click')
    await test.trigger('click')
    await flushPromises()
    expect(testSettings).toHaveBeenCalledTimes(1)
    const busy = btn(w, '测试中…')!
    expect(isDisabled(busy)).toBe(true)
    expect(isDisabled(btn(w, '保存到后台'))).toBe(true)
  })

  it('保存进行中再点：只调一次，文字是「保存中…」且 disabled，测试也 disabled', async () => {
    saveSettings.mockReturnValue(new Promise(() => {}))
    const w = mountCard(llm({ source: 'db', updated_by: 'henry', updated_at: '2026-12-09T14:20:00+08:00' }))
    await pwd(w).setValue('sk-NEWKEY0005')
    const save = btn(w, '保存')!
    await save.trigger('click')
    await save.trigger('click')
    await flushPromises()
    expect(saveSettings).toHaveBeenCalledTimes(1)
    expect(isDisabled(btn(w, '保存中…'))).toBe(true)
    expect(isDisabled(btn(w, '测试'))).toBe(true)
    expect(isDisabled(btn(w, '恢复为部署配置'))).toBe(true)
  })

  it('等确认的时候连点保存：只问一次、只发一次', async () => {
    let answer: (v: boolean) => void = () => {}
    askDialog.mockReturnValue(new Promise<boolean>((r) => (answer = r)))
    saveSettings.mockResolvedValue(llm({ source: 'db' }))
    const w = mountCard(llm())
    const save = btn(w, '保存到后台')!
    await save.trigger('click')
    await save.trigger('click')
    expect(askDialog).toHaveBeenCalledTimes(1)
    answer(true)
    await flushPromises()
    expect(saveSettings).toHaveBeenCalledTimes(1)
  })

  it('恢复进行中，保存与测试都禁用', async () => {
    resetSettings.mockReturnValue(new Promise(() => {}))
    const w = mountCard(llm({ source: 'db', updated_by: 'henry', updated_at: '2026-12-09T14:20:00+08:00' }))
    await btn(w, '恢复为部署配置')!.trigger('click')
    await flushPromises()
    expect(resetSettings).toHaveBeenCalledTimes(1)
    expect(isDisabled(btn(w, '保存'))).toBe(true)
    expect(isDisabled(btn(w, '测试'))).toBe(true)
  })
})

describe('设置卡片：只读 / 读不出来 / 恢复', () => {
  it('readOnly：控件都禁用、没有三个按钮、卡片里不重复主密钥的提示（页面顶上已经说了）', () => {
    const w = mountCard(llm(), true)
    expect(w.text()).not.toContain('要在后台保存密钥')
    for (const el of w.findAll('input, select')) expect(isDisabled(el)).toBe(true)
    expect(w.findAll('.formfoot button')).toHaveLength(0)
    expect(btn(w, '测试')).toBeUndefined()
    expect(btn(w, '保存到后台')).toBeUndefined()
    expect(btn(w, '恢复为部署配置')).toBeUndefined()
    expect(btn(w, '清除') === undefined || isDisabled(btn(w, '清除'))).toBe(true)
  })

  it('readOnly 且来源是后台设置、读不出来：只剩「恢复为部署配置」，确认后调 resetSettings；没有测试与保存', async () => {
    const restored = llm()
    resetSettings.mockResolvedValue(restored)
    const w = mountCard(
      llm({ source: 'db', state: 'unreadable', updated_by: 'henry', updated_at: '2026-12-09T14:20:00+08:00', secrets: { api_key: false } }),
      true,
    )
    expect(w.get('.notice-bad').text()).toContain('先在部署里配好 CANON_SECRET_KEY')
    expect(w.get('.notice-bad').text()).not.toContain('重新填写密钥后保存')
    expect(w.findAll('.formfoot button').map((b) => b.text())).toEqual(['恢复为部署配置'])
    expect(btn(w, '测试')).toBeUndefined()
    expect(btn(w, '保存')).toBeUndefined()
    expect(btn(w, '保存到后台')).toBeUndefined()
    for (const el of w.findAll('input, select')) expect(isDisabled(el)).toBe(true)
    await btn(w, '恢复为部署配置')!.trigger('click')
    await flushPromises()
    expect(askDialog).toHaveBeenCalledTimes(1)
    expect(resetSettings).toHaveBeenCalledWith('llm')
    expect(w.emitted('saved')).toEqual([[restored]])
    expect(useToast().items.map((t) => t.text)).toContain('已恢复为部署配置')
  })

  it('布尔字段的提示也显示（贡献预处理：开着且配了模型才会跑）；一行一个字段', () => {
    const group: SettingsGroup = {
      key: 'misc',
      source: 'none',
      state: 'ok',
      updated_at: null,
      updated_by: null,
      env_present: false,
      values: { triage_enabled: false },
      secrets: {},
    }
    const w = mountCard(group)
    expect(w.text()).toContain('开着且配了模型才会跑')
    expect(w.find('.formgrid.one').exists()).toBe(true)
    expect(w.find('.formgrid.cols-2').exists()).toBe(false)
  })

  it('读不出来：红色提示在；非密钥字段照常显示；可以保存（不禁用）、可以恢复', () => {
    const w = mountCard(
      llm({ source: 'db', state: 'unreadable', updated_by: 'henry', updated_at: '2026-12-09T14:20:00+08:00', secrets: { api_key: false } }),
    )
    expect(w.get('.notice-bad').text()).toBe(
      '后台存的密钥读不出来（主密钥变了或没配）。这一组现在按没配处理：重新填写密钥后保存，或恢复为部署配置。',
    )
    expect((w.get('input:not([type])').element as HTMLInputElement).value).toBe('https://api.deepseek.com/v1')
    expect(isDisabled(btn(w, '保存'))).toBe(false)
    expect(btn(w, '恢复为部署配置')).toBeTruthy()
  })

  it('后台设置且部署里也有一份：提示「部署配置里也有一份，当前未使用。」；没有就不提示', () => {
    expect(mountCard(hook()).text()).toContain('部署配置里也有一份，当前未使用。')
    wrapper?.unmount()
    expect(mountCard(hook({ env_present: false })).text()).not.toContain('部署配置里也有一份')
  })

  it('恢复：确认（danger）后调 resetSettings，emit saved，toast', async () => {
    const restored = llm()
    resetSettings.mockResolvedValue(restored)
    const w = mountCard(llm({ source: 'db', updated_by: 'henry', updated_at: '2026-12-09T14:20:00+08:00' }))
    await btn(w, '恢复为部署配置')!.trigger('click')
    await flushPromises()
    expect(askDialog).toHaveBeenCalledWith({
      title: '恢复为部署配置？',
      message: '这一组会回到环境变量里那份，后台存的密钥会删掉。',
      danger: true,
    })
    expect(resetSettings).toHaveBeenCalledWith('llm')
    expect(w.emitted('saved')).toEqual([[restored]])
    expect(useToast().items.map((t) => t.text)).toContain('已恢复为部署配置')
    expect(w.get('.cardhead .badge').text()).toBe('部署配置')
  })

  it('恢复取消：不发请求；恢复失败：原因就地显示', async () => {
    askDialog.mockResolvedValueOnce(false)
    const w = mountCard(llm({ source: 'db', updated_by: 'henry', updated_at: '2026-12-09T14:20:00+08:00' }))
    await btn(w, '恢复为部署配置')!.trigger('click')
    await flushPromises()
    expect(resetSettings).not.toHaveBeenCalled()
    resetSettings.mockRejectedValue(new ApiError(404, '没有这一组', { reason: '没有这一组' }))
    await btn(w, '恢复为部署配置')!.trigger('click')
    await flushPromises()
    expect(w.get('.notice-bad').text()).toContain('没有这一组')
    expect(w.emitted('saved')).toBeUndefined()
  })
})
