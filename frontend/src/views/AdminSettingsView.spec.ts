import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const adminSettings = vi.hoisted(() => vi.fn())
const saveSettings = vi.hoisted(() => vi.fn())
const askDialog = vi.hoisted(() => vi.fn())
const sessionApi = vi.hoisted(() => vi.fn())

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof import('../api')>('../api')
  return { ...actual, api: { ...actual.api, adminSettings, saveSettings, session: sessionApi } }
})

import { defineComponent, h } from 'vue'

import { useSession } from '../stores/session'
import type { SettingsGroup, SettingsGroupKey, SettingsPayload } from '../types'
import AdminSettingsView from './AdminSettingsView.vue'

const AskStub = defineComponent({
  setup(_, { expose }) {
    expose({ ask: askDialog })
    return () => h('div')
  },
})

function group(key: SettingsGroupKey, over: Partial<SettingsGroup> = {}): SettingsGroup {
  const base: Record<SettingsGroupKey, Pick<SettingsGroup, 'values' | 'secrets'>> = {
    llm: {
      values: { provider: 'openai', base_url: '', model: 'm1', max_steps: 25, context_tokens: 0, keep_recent_tokens: 16000 },
      secrets: { api_key: true },
    },
    bots: { values: { enabled: false, stream: true, max_steps: 16 }, secrets: {} },
    lark_login: { values: {}, secrets: {} },
    lark_group: { values: {}, secrets: { webhook: false, webhook_secret: false } },
    notify: { values: { digest_at: '09:30' }, secrets: {} },
    misc: { values: { triage_enabled: false }, secrets: {} },
  }
  return { key, source: 'env', state: 'ok', updated_at: null, updated_by: null, env_present: true, ...base[key], ...over }
}

const CALLBACK = 'https://kb.example.com/api/auth/lark/callback'

function payload(secretStore = true): SettingsPayload {
  const keys: SettingsGroupKey[] = ['llm', 'bots', 'lark_login', 'lark_group', 'notify', 'misc']
  return {
    secret_store: secretStore,
    groups: keys.map((k) => group(k)),
    roles: ['dev', 'product', 'qa'],
    lark_login: { callback_url: CALLBACK, effective: false, missing: ['App ID'], passwordless: 1 },
  }
}

let wrapper: VueWrapper | null = null

async function mountView() {
  wrapper = mount(AdminSettingsView, { attachTo: document.body, global: { stubs: { AskDialog: AskStub } } })
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  setActivePinia(createPinia())
  for (const fn of [adminSettings, saveSettings, askDialog, sessionApi]) fn.mockReset()
  adminSettings.mockResolvedValue(payload())
  askDialog.mockResolvedValue(true)
  sessionApi.mockResolvedValue({ user_id: 'henry', is_admin: true, llm_ready: true })
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
})

describe('系统设置页', () => {
  it('拉一次数据，按顺序画六张卡片', async () => {
    const w = await mountView()
    expect(adminSettings).toHaveBeenCalledTimes(1)
    expect(w.get('h1').text()).toBe('系统设置')
    expect(w.findAll('.formcard h2').map((h) => h.text())).toEqual([
      '问答模型',
      '机器人问答',
      'Lark 登录',
      '通知机器人',
      '通知选项',
      '其它',
    ])
    expect(w.find('.masterkey').exists()).toBe(false)
  })

  it('Lark 登录那张卡片拿到 roles（勾选框的选项）与 lark_login（回调地址、没生效的原因、无密码账号数）', async () => {
    const w = await mountView()
    const card = w.get('.formcard[aria-label="Lark 登录"]')
    expect(card.findAll('.rolepick label.checkchip').map((c) => c.text())).toEqual(['dev', 'product', 'qa'])
    expect(card.get('.larkinfo code').text()).toBe(CALLBACK)
    expect(card.get('.larkinfo').text()).toContain('还没有生效：缺 App ID')
    expect(card.get('.larkinfo').text()).toContain('有 1 个账号只能用 Lark 登录')
    // 别的卡片没有这块
    expect(w.findAll('.larkinfo')).toHaveLength(1)
    expect(w.findAll('.rolepick')).toHaveLength(1)
  })

  it('后端没给 roles / lark_login（老后端）：Lark 登录卡片照画，勾选框列表是空的、没有信息块', async () => {
    const old = payload()
    delete old.roles
    delete old.lark_login
    adminSettings.mockResolvedValue(old)
    const w = await mountView()
    const card = w.get('.formcard[aria-label="Lark 登录"]')
    expect(card.findAll('.rolepick label.checkchip')).toHaveLength(0)
    expect(card.find('.larkinfo').exists()).toBe(false)
  })

  it('没配主密钥：顶上有提示；带密钥的三张（问答模型、Lark 登录、通知机器人）readOnly，另外三张不是', async () => {
    adminSettings.mockResolvedValue(payload(false))
    const w = await mountView()
    expect(w.get('.masterkey').text()).toContain('要在后台保存密钥，先在部署里配 CANON_SECRET_KEY')
    const cards = w.findAll('.formcard')
    const readOnly = cards.map((c) => c.find('.formfoot button').exists())
    // 只读的卡片没有按钮：问答模型、Lark 登录、通知机器人无按钮；机器人问答、通知选项、其它有
    expect(readOnly).toEqual([false, true, false, false, true, true])
  })

  it('没配主密钥：机器人问答没有密钥字段，不是只读——控件能动、能点「保存到后台」', async () => {
    adminSettings.mockResolvedValue(payload(false))
    const w = await mountView()
    const card = w.get('.formcard[aria-label="机器人问答"]')
    expect(card.findAll('input')).toHaveLength(3)
    for (const el of card.findAll('input')) expect(el.attributes('disabled')).toBeUndefined()
    const save = card.findAll('button').find((b) => b.text() === '保存到后台')
    expect(save).toBeTruthy()
    expect(save!.attributes('disabled')).toBeUndefined()
  })

  it('卡片保存后：那一组换成新的，并强制刷新会话', async () => {
    const saved = group('misc', { source: 'db', updated_by: 'henry', updated_at: '2026-12-09T15:00:00+08:00' })
    saveSettings.mockResolvedValue(saved)
    const w = await mountView()
    const session = useSession()
    const load = vi.spyOn(session, 'load')
    const card = w.findAll('.formcard')[5]
    await card.findAll('button').find((b) => b.text() === '保存到后台')!.trigger('click')
    await flushPromises()
    expect(saveSettings).toHaveBeenCalledWith('misc', expect.any(Object))
    expect(load).toHaveBeenCalledWith(true)
    expect(w.findAll('.formcard .badge')[5].text()).toBe('后台设置 · henry · 12-09 15:00')
    // 其它卡片不动
    expect(w.findAll('.formcard .badge')[0].text()).toBe('部署配置')
    // 没有再拉一遍整页数据
    expect(adminSettings).toHaveBeenCalledTimes(1)
  })

  it('Lark 登录存完：只重拉它的信息块（生效状态跟着变），各组与别的卡片上没保存的字不动', async () => {
    const saved = group('lark_login', { source: 'db', updated_by: 'henry', updated_at: '2026-12-11T10:00:00+08:00' })
    saveSettings.mockResolvedValue(saved)
    const w = await mountView()
    // 别的卡片上敲了一半的字
    const notify = w.get('.formcard[aria-label="通知选项"]')
    await notify.get('input').setValue('11:30')
    adminSettings.mockResolvedValue({
      ...payload(),
      // 重拉回来的 groups 是旧样子（比如另一位管理员刚改过）：不能拿它覆盖现在的
      groups: payload().groups.map((g) => ({ ...g, source: 'none' as const })),
      lark_login: { callback_url: CALLBACK, effective: true, missing: [], passwordless: 0 },
    })
    const card = w.get('.formcard[aria-label="Lark 登录"]')
    expect(card.text()).toContain('还没有生效：缺 App ID')
    await card.findAll('button').find((b) => b.text() === '保存到后台')!.trigger('click')
    await flushPromises()
    expect(saveSettings).toHaveBeenCalledWith('lark_login', expect.any(Object))
    expect(adminSettings).toHaveBeenCalledTimes(2)
    const after = w.get('.formcard[aria-label="Lark 登录"]')
    expect(after.text()).not.toContain('还没有生效')
    expect(after.text()).not.toContain('只能用 Lark 登录（没有密码）')
    expect(after.get('.badge').text()).toBe('后台设置 · henry · 12-11 10:00')
    expect((w.get('.formcard[aria-label="通知选项"] input').element as HTMLInputElement).value).toBe('11:30')
    expect(w.get('.formcard[aria-label="问答模型"] .badge').text()).toBe('部署配置')
  })

  it('Lark 登录存完时重拉失败：信息块留着旧的，不报错、设置照样存下了', async () => {
    saveSettings.mockResolvedValue(group('lark_login', { source: 'db', updated_by: 'henry', updated_at: '2026-12-11T10:00:00+08:00' }))
    const w = await mountView()
    adminSettings.mockRejectedValue(new Error('后端没回应'))
    const card = w.get('.formcard[aria-label="Lark 登录"]')
    await card.findAll('button').find((b) => b.text() === '保存到后台')!.trigger('click')
    await flushPromises()
    expect(w.get('.formcard[aria-label="Lark 登录"] .badge').text()).toContain('后台设置')
    expect(w.get('.formcard[aria-label="Lark 登录"]').text()).toContain('还没有生效：缺 App ID')
    expect(w.find('.notice-bad').exists()).toBe(false)
  })

  it('接口失败时显示错误，不白屏；点重试能再拉', async () => {
    adminSettings.mockRejectedValueOnce(new Error('后端没回应'))
    const w = await mountView()
    expect(w.get('.notice-bad').text()).toContain('后端没回应')
    expect(w.find('.formcard').exists()).toBe(false)
    await w.get('button').trigger('click')
    await flushPromises()
    expect(w.findAll('.formcard')).toHaveLength(6)
  })
})
