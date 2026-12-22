import { flushPromises, mount, RouterLinkStub } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h, ref } from 'vue'

const createBot = vi.hoisted(() => vi.fn())
const updateBot = vi.hoisted(() => vi.fn())
const deleteBot = vi.hoisted(() => vi.fn())
const reconnectBot = vi.hoisted(() => vi.fn())
const botUsers = vi.hoisted(() => vi.fn())
const botChats = vi.hoisted(() => vi.fn())
const allowBotChat = vi.hoisted(() => vi.fn())
const removeBotChat = vi.hoisted(() => vi.fn())
const askDialog = vi.hoisted(() => vi.fn())

vi.mock('../../api', async () => {
  const actual = await vi.importActual<typeof import('../../api')>('../../api')
  return {
    ...actual,
    api: { ...actual.api, createBot, updateBot, deleteBot, reconnectBot, botUsers, botChats, allowBotChat, removeBotChat },
  }
})

import { ApiError } from '../../api'
import { DELETE_WARNING, GROUP_WARNING, NAME_MISSING_HINT, idleProblem, nameProblem, textProblem } from '../../lib/bots'
import { useToast } from '../../stores/toast'
import type { BotChat, BotItem, BotUser, BotsPayload, RoleGrant, RolesPayload } from '../../types'
import AdminBots from './AdminBots.vue'

const SECRET = 'APPSECRETSENTINEL0001'

// AskDialog 换成 stub：ask 返回 askDialog 的结果（true / null）
const AskStub = defineComponent({
  setup(_, { expose }) {
    expose({ ask: askDialog })
    return () => h('div', { class: 'askstub' })
  },
})

function grant(role: string, allow: string[], builtin = true): RoleGrant {
  return { role, label: '', builtin, allow, deny: [], doc_count: 10, unrestricted: allow.includes('*'), users: 0 }
}

function rolesPayload(): RolesPayload {
  return {
    roles: [grant('admin', ['*']), grant('support', ['cs']), grant('dev', ['llm']), grant('wide', ['*'], false)],
    protected: ['admin'],
    reserved: { all: '*', root: '.' },
  }
}

function bot(over: Partial<BotItem> = {}): BotItem {
  return {
    id: 1,
    name: '客服助手',
    platform: 'lark',
    app_id: 'cli_a1b2c3d4',
    has_secret: true,
    roles: ['support'],
    dead_roles: [],
    enabled: true,
    group_enabled: false,
    link_sources: true,
    keep_context: false,
    idle_minutes: 30,
    help_text: '',
    extra_prompt: '',
    status: { state: 'connected', reason: '', since: '2026-12-09T10:21:00+08:00' },
    visible_docs: 214,
    pending_chats: 0,
    ...over,
  }
}

function payload(): BotsPayload {
  return {
    state: { enabled: true, runnable: true, missing: [], secret_store: true, writeback: true },
    bots: [
      bot(),
      bot({
        id: 2,
        name: '研发助手',
        platform: 'feishu',
        app_id: 'cli_feishu02',
        roles: ['dev', 'gone'],
        dead_roles: ['gone'],
        group_enabled: true,
        pending_chats: 1,
        status: { state: 'connecting', reason: '', since: null },
        visible_docs: 75,
      }),
      bot({ id: 3, name: '测试机器人', roles: ['dev'], enabled: false, status: { state: 'disabled', reason: '', since: null } }),
      bot({
        id: 4,
        name: '运营助手',
        roles: ['gone'],
        dead_roles: ['gone'],
        status: { state: 'error', reason: 'App ID 或 Secret 不对', since: null },
        visible_docs: 0,
      }),
    ],
  }
}

function chat(over: Partial<BotChat> = {}): BotChat {
  return {
    chat_id: 'oc_p1',
    name: '运营日常群',
    status: 'pending',
    asked_by: '张三',
    first_at: '2026-12-08T09:00:00+08:00',
    last_at: '2026-12-08T18:30:00+08:00',
    ...over,
  }
}

function usersOf(): { days: number; users: BotUser[] } {
  return {
    days: 30,
    users: [
      { open_id: 'ou_abcdef3f9a', name: '', asks: 3, reports: 0, first_at: '2026-12-01T10:00:00+08:00', last_at: '2026-12-01T11:00:00+08:00' },
      { open_id: 'ou_zhang', name: '张三', asks: 42, reports: 1, first_at: '2026-11-20T10:00:00+08:00', last_at: '2026-12-09T09:00:00+08:00' },
      { open_id: 'ou_li', name: '李四', asks: 0, reports: 2, first_at: '2026-12-05T10:00:00+08:00', last_at: '2026-12-05T10:30:00+08:00' },
    ],
  }
}

let refresh: ReturnType<typeof vi.fn>
let wrapper: VueWrapper | null = null

beforeEach(() => {
  setActivePinia(createPinia())
  for (const fn of [createBot, updateBot, deleteBot, reconnectBot, botUsers, botChats, allowBotChat, removeBotChat, askDialog]) {
    fn.mockReset()
  }
  refresh = vi.fn().mockResolvedValue(undefined)
  botUsers.mockResolvedValue({ days: 30, users: [] })
  botChats.mockResolvedValue({ chats: [] })
  updateBot.mockImplementation(async (id: number) => bot({ id }))
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
})

/** 外面套一层替父页面拿着 v-model:selected，和 AdminUsersView 的用法一样。 */
function mountBots(initial: number | null = null, { data = payload(), roles = rolesPayload() } = {}) {
  const Host = defineComponent({
    setup() {
      const selected = ref<number | null>(initial)
      return () =>
        h(AdminBots, {
          data,
          roles,
          refresh,
          selected: selected.value,
          'onUpdate:selected': (next: number | null) => {
            selected.value = next
          },
        })
    },
  })
  wrapper = mount(Host, { attachTo: document.body, global: { stubs: { AskDialog: AskStub, RouterLink: RouterLinkStub } } })
  return wrapper
}

const rows = (w: VueWrapper) => w.findAll('.botrow')
const row = (w: VueWrapper, name: string) => rows(w).find((r) => r.get('.bname').text() === name)!
const detail = (w: VueWrapper) => w.get('.detail')
const detailButton = (w: VueWrapper, text: string) =>
  detail(w)
    .findAll('button')
    .find((b) => b.text() === text)
const switchOf = (w: VueWrapper, text: string) =>
  detail(w)
    .findAll('label')
    .find((l) => l.text().includes(text))!
    .get('input')
const toasts = () => useToast().items.map((t) => [t.text, t.tone])

describe('访问管理 · 机器人：主从两栏', () => {
  it('列出机器人，选中的那个在右栏；认不出的 selected 落到第一个并回写', async () => {
    const w = mountBots(2)
    await flushPromises()
    expect(rows(w).map((r) => r.get('.bname').text())).toEqual(['客服助手', '研发助手', '测试机器人', '运营助手'])
    expect(detail(w).get('h2').text()).toBe('研发助手')
    expect(row(w, '研发助手').attributes('aria-current')).toBe('true')
    expect(row(w, '客服助手').attributes('aria-current')).toBeUndefined()
    await row(w, '客服助手').trigger('click')
    expect(detail(w).get('h2').text()).toBe('客服助手')
    expect(w.findComponent(AdminBots).emitted('update:selected')).toContainEqual([1])
    wrapper?.unmount()

    const lost = mountBots(99)
    await flushPromises()
    expect(detail(lost).get('h2').text()).toBe('客服助手')
    expect(lost.findComponent(AdminBots).props('selected')).toBe(1)
  })

  it('左栏每行：状态点、名称、第二行；停用的标「已停用」，连接失败的标「连接失败」；活角色不剩时写「还没配置可见范围」', () => {
    const w = mountBots()
    expect(row(w, '客服助手').get('.bnote').text()).toBe('Lark · support')
    expect(row(w, '研发助手').get('.bnote').text()).toBe('飞书 · dev')
    expect(row(w, '客服助手').get('.dot').classes()).toContain('tone-ok')
    expect(row(w, '研发助手').get('.dot').classes()).toContain('tone-warn')
    expect(row(w, '测试机器人').get('.dot').classes()).toContain('tone-muted')
    expect(row(w, '测试机器人').text()).toContain('已停用')
    expect(row(w, '运营助手').get('.dot').classes()).toContain('tone-bad')
    expect(row(w, '运营助手').text()).toContain('连接失败')
    expect(row(w, '运营助手').get('.bnote').text()).toBe('还没配置可见范围')
    expect(row(w, '客服助手').text()).not.toContain('已停用')
    expect(row(w, '客服助手').text()).not.toContain('连接失败')
  })

  it('左栏每行的可读名里状态只说一遍：有「已停用」「连接失败」徽标的不再另给状态文字，其余的给', () => {
    const w = mountBots()
    const times = (r: string, text: string) => row(w, r).text().split(text).length - 1
    expect(times('测试机器人', '已停用')).toBe(1)
    expect(times('运营助手', '连接失败')).toBe(1)
    expect(times('客服助手', '已连接')).toBe(1)
    expect(times('研发助手', '连接中')).toBe(1)
    // 读屏文字的位置：名称之外，状态只在需要的那一处
    expect(row(w, '测试机器人').findAll('.sr-only')).toHaveLength(0)
    expect(row(w, '运营助手').findAll('.sr-only')).toHaveLength(0)
    expect(row(w, '客服助手').findAll('.sr-only')).toHaveLength(1)
  })

  it('右栏：状态一行、平台与 App ID 只读；「重连」只在已连接 / 连接中 / 连接失败时出', async () => {
    const w = mountBots(1)
    expect(detail(w).get('.statusline').text()).toContain('已连接 · 12-09 10:21 起')
    expect(detail(w).text()).toContain('Lark 国际版')
    expect(detail(w).text()).toContain('cli_a1b2c3d4')
    // 平台、App ID 没有输入框（唯一一个文本框是闲置时长）
    expect(detail(w).findAll('input[type="text"]:not([name="idle-minutes"])')).toHaveLength(0)
    expect(detailButton(w, '重连')).toBeDefined()
    await row(w, '研发助手').trigger('click')
    expect(detail(w).text()).toContain('飞书')
    expect(detailButton(w, '重连')).toBeDefined()
    await row(w, '运营助手').trigger('click')
    expect(detail(w).get('.statusline').text()).toContain('连接失败：App ID 或 Secret 不对')
    expect(detailButton(w, '重连')).toBeDefined()
    await row(w, '测试机器人').trigger('click')
    expect(detail(w).get('.statusline').text()).toContain('已停用')
    expect(detailButton(w, '重连')).toBeUndefined()
  })

  it('重连：调接口、提示、重拉', async () => {
    reconnectBot.mockResolvedValue(undefined)
    const w = mountBots(1)
    await detailButton(w, '重连')!.trigger('click')
    await flushPromises()
    expect(reconnectBot).toHaveBeenCalledWith(1)
    expect(refresh).toHaveBeenCalledTimes(1)
    expect(toasts()).toHaveLength(1)
  })

  it('重连被拒（运行时没起）：后端的原因进 bad 提示', async () => {
    const said = 'Lark 机器人没生效，没有连接可以重连'
    reconnectBot.mockRejectedValue(new ApiError(409, said, { reason: said }))
    const w = mountBots(1)
    await detailButton(w, '重连')!.trigger('click')
    await flushPromises()
    expect(toasts()).toEqual([[said, 'bad']])
  })

  it('停用 / 启用：只发 { enabled }，然后重拉', async () => {
    const w = mountBots(1)
    expect(detailButton(w, '启用')).toBeUndefined()
    await detailButton(w, '停用')!.trigger('click')
    await flushPromises()
    expect(updateBot).toHaveBeenLastCalledWith(1, { enabled: false })
    expect(refresh).toHaveBeenCalledTimes(1)
    await row(w, '测试机器人').trigger('click')
    expect(detailButton(w, '停用')).toBeUndefined()
    await detailButton(w, '启用')!.trigger('click')
    await flushPromises()
    expect(updateBot).toHaveBeenLastCalledWith(3, { enabled: true })
  })

  it('没有机器人：右栏一句话，添加入口和接入步骤都还在', () => {
    const data = payload()
    data.bots = []
    const w = mountBots(null, { data })
    expect(rows(w)).toHaveLength(0)
    expect(w.get('button.newbot').attributes('disabled')).toBeUndefined()
    expect(detail(w).text()).toContain('还没有机器人')
    expect(w.find('details.steps').exists()).toBe(true)
  })
})

describe('访问管理 · 机器人：顶上的提示与主密钥', () => {
  it('功能没生效时顶上有提示；secret_store 为假时添加与更换都禁用，旁边写缘由', () => {
    const data = payload()
    data.state = { enabled: false, runnable: false, missing: ['「机器人问答」开关（系统设置里打开）', '问答模型'], secret_store: false, writeback: true }
    const w = mountBots(1, { data })
    expect(w.get('.topnote').text()).toBe('机器人功能没生效：缺 「机器人问答」开关（系统设置里打开）、问答模型')
    expect(w.get('button.newbot').attributes('disabled')).toBeDefined()
    expect(detailButton(w, '更换')!.attributes('disabled')).toBeDefined()
    expect(w.text()).toContain('要先在部署里配 CANON_SECRET_KEY')
  })

  it('开关没开（switch_on 为假）：提示里带一个去系统设置的链接', () => {
    const data = payload()
    data.state = {
      enabled: false,
      runnable: false,
      switch_on: false,
      missing: ['「机器人问答」开关（系统设置里打开）'],
      secret_store: true,
      writeback: true,
    }
    const w = mountBots(1, { data })
    const note = w.get('.topnote')
    expect(note.text()).toContain('机器人功能没生效：缺 「机器人问答」开关（系统设置里打开）')
    const links = note.findAllComponents(RouterLinkStub)
    expect(links).toHaveLength(1)
    expect(links[0].props('to')).toBe('/admin/settings')
    expect(links[0].text()).toBe('去系统设置打开')
  })

  it('开关开着、只缺问答模型（switch_on 为真）：提示照旧，没有那个链接', () => {
    const data = payload()
    data.state = { enabled: false, runnable: true, switch_on: true, missing: ['问答模型'], secret_store: true, writeback: true }
    const w = mountBots(1, { data })
    expect(w.get('.topnote').text()).toBe('机器人功能没生效：缺 问答模型')
    expect(w.findAllComponents(RouterLinkStub)).toHaveLength(0)
  })

  it('功能生效、主密钥齐：没有提示，按钮可用', () => {
    const w = mountBots(1)
    expect(w.find('.topnote').exists()).toBe(false)
    expect(w.get('button.newbot').attributes('disabled')).toBeUndefined()
    expect(detailButton(w, '更换')!.attributes('disabled')).toBeUndefined()
    expect(w.text()).not.toContain('要先在部署里配 CANON_SECRET_KEY')
  })
})

describe('访问管理 · 机器人：添加', () => {
  async function openForm(w: VueWrapper) {
    await w.get('button.newbot').trigger('click')
    return w.get('.detail form.addform')
  }

  it('点「添加机器人」右栏换成表单：平台默认 Lark 国际版、出处链接默认开、群聊默认关；输入框都写了 type', async () => {
    const w = mountBots(1)
    const form = await openForm(w)
    expect(form.get('h2').text()).toBe('添加机器人')
    expect(w.get('button.newbot').classes()).toContain('on')
    expect(row(w, '客服助手').attributes('aria-current')).toBeUndefined()
    expect((form.get('input[type="radio"][value="lark"]').element as HTMLInputElement).checked).toBe(true)
    expect((form.get('input[type="radio"][value="feishu"]').element as HTMLInputElement).checked).toBe(false)
    expect(form.text()).toContain('Lark 国际版')
    expect(form.text()).toContain('飞书')
    expect((switchOf(w, '回答的出处带知识库链接').element as HTMLInputElement).checked).toBe(true)
    expect((switchOf(w, '允许在群里 @ 使用').element as HTMLInputElement).checked).toBe(false)
    expect(form.findAll('input:not([type])')).toHaveLength(0)
    // App Secret 是密码框、不让浏览器自动填
    const secret = form.get('input[name="app-secret"]')
    expect(secret.attributes('type')).toBe('password')
    expect(secret.attributes('autocomplete')).toBe('new-password')
    // 角色里没有 admin
    expect(form.findAll('label.rolepick').map((l) => l.text())).toEqual(['support', 'dev', 'wide'])
    expect(form.text()).not.toMatch(/\badmin\b/)
  })

  it('名称不合规当场提示且不发请求；提交成功后 refresh 并选中新机器人、表单收起', async () => {
    createBot.mockResolvedValue(bot({ id: 9, name: '新助手' }))
    const w = mountBots(1)
    const form = await openForm(w)
    await form.get('input[name="bot-name"]').setValue('a b')
    expect(form.text()).toContain(nameProblem('a b')!)
    await form.trigger('submit')
    await flushPromises()
    expect(createBot).not.toHaveBeenCalled()

    await form.get('input[name="bot-name"]').setValue('新助手')
    expect(form.text()).not.toContain(nameProblem('a b')!)
    await form.get('input[name="app-id"]').setValue('cli_new0001')
    await form.get('input[name="app-secret"]').setValue(SECRET)
    await form.findAll('label.rolepick').find((l) => l.text() === 'support')!.get('input').setValue(true)
    await form.trigger('submit')
    await flushPromises()
    expect(createBot).toHaveBeenCalledWith({
      name: '新助手',
      platform: 'lark',
      app_id: 'cli_new0001',
      app_secret: SECRET,
      roles: ['support'],
      group_enabled: false,
      link_sources: true,
      keep_context: false,
      idle_minutes: 30,
      help_text: '',
      extra_prompt: '',
    })
    expect(refresh).toHaveBeenCalledTimes(1)
    expect(w.findComponent(AdminBots).emitted('update:selected')).toContainEqual([9])
    expect(w.find('form.addform').exists()).toBe(false)
    expect(toasts().map(([text]) => text).join('')).not.toContain(SECRET)
  })

  it('选了飞书、开了群聊：照样发出去', async () => {
    createBot.mockResolvedValue(bot({ id: 9, name: '新助手' }))
    const w = mountBots(1)
    const form = await openForm(w)
    await form.get('input[name="bot-name"]').setValue('新助手')
    await form.get('input[type="radio"][value="feishu"]').setValue(true)
    await form.get('input[name="app-id"]').setValue('cli_new0001')
    await form.get('input[name="app-secret"]').setValue(SECRET)
    await form.findAll('label.rolepick').find((l) => l.text() === 'dev')!.get('input').setValue(true)
    await switchOf(w, '允许在群里 @ 使用').setValue(true)
    await switchOf(w, '回答的出处带知识库链接').setValue(false)
    await form.trigger('submit')
    await flushPromises()
    expect(createBot).toHaveBeenCalledWith({
      name: '新助手',
      platform: 'feishu',
      app_id: 'cli_new0001',
      app_secret: SECRET,
      roles: ['dev'],
      group_enabled: true,
      link_sources: false,
      keep_context: false,
      idle_minutes: 30,
      help_text: '',
      extra_prompt: '',
    })
  })

  it('添加机器人表单带上四项：默认不存库、30 分钟、两段文字空；改了照样发出去，字数有计数', async () => {
    createBot.mockResolvedValue(bot({ id: 9, name: '新助手' }))
    const w = mountBots(1, { data: { ...payload(), help_default: '默认帮助正文' } })
    const form = await openForm(w)
    expect(form.text()).toContain('上下文')
    expect((switchOf(w, '上下文存库').element as HTMLInputElement).checked).toBe(false)
    expect((form.get('input[name="idle-minutes"]').element as HTMLInputElement).value).toBe('30')
    expect(form.get('textarea[name="help-text"]').attributes('placeholder')).toBe('默认帮助正文')
    expect(form.findAll('.count').map((c) => c.text())).toEqual(['0/2000', '0/2000'])

    await form.get('input[name="bot-name"]').setValue('新助手')
    await form.get('input[name="app-id"]').setValue('cli_new0001')
    await form.get('input[name="app-secret"]').setValue(SECRET)
    await switchOf(w, '上下文存库').setValue(true)
    await form.get('input[name="idle-minutes"]').setValue('120')
    await form.get('textarea[name="help-text"]').setValue('先问一句试试')
    await form.get('textarea[name="extra-prompt"]').setValue('每个回答最后加一句「以上」')
    expect(form.findAll('.count').map((c) => c.text())).toEqual(['6/2000', '13/2000'])
    await form.trigger('submit')
    await flushPromises()
    expect(createBot).toHaveBeenCalledWith({
      name: '新助手',
      platform: 'lark',
      app_id: 'cli_new0001',
      app_secret: SECRET,
      roles: [],
      group_enabled: false,
      link_sources: true,
      keep_context: true,
      idle_minutes: 120,
      help_text: '先问一句试试',
      extra_prompt: '每个回答最后加一句「以上」',
    })
  })

  it('添加表单：闲置时长不合规当场提示且不发请求；取消后再开又是默认值', async () => {
    const w = mountBots(1)
    const form = await openForm(w)
    await form.get('input[name="bot-name"]').setValue('新助手')
    await form.get('input[name="app-id"]').setValue('cli_new0001')
    await form.get('input[name="app-secret"]').setValue(SECRET)
    await form.get('input[name="idle-minutes"]').setValue('3')
    expect(form.text()).toContain(idleProblem(3)!)
    await form.get('textarea[name="extra-prompt"]').setValue('a'.repeat(2001))
    expect(form.text()).toContain(textProblem('补充提示词', 'a'.repeat(2001))!)
    expect(form.get('button[type="submit"]').attributes('disabled')).toBeDefined()
    await form.trigger('submit')
    await flushPromises()
    expect(createBot).not.toHaveBeenCalled()

    // 离开表单：四项也丢掉
    await form.get('input[name="idle-minutes"]').setValue('60')
    await switchOf(w, '上下文存库').setValue(true)
    await form.get('textarea[name="help-text"]').setValue('半截')
    await form.get('button.ghost').trigger('click')
    const again = await openForm(w)
    expect((again.get('input[name="idle-minutes"]').element as HTMLInputElement).value).toBe('30')
    expect((switchOf(w, '上下文存库').element as HTMLInputElement).checked).toBe(false)
    expect((again.get('textarea[name="help-text"]').element as HTMLTextAreaElement).value).toBe('')
    expect((again.get('textarea[name="extra-prompt"]').element as HTMLTextAreaElement).value).toBe('')
  })

  it('添加被拒：后端的 reason 原样出现在表单里，表单不收起、不重拉', async () => {
    const said = 'Lark 不认这组凭据：app secret invalid'
    createBot.mockRejectedValue(new ApiError(422, said, { reason: said }))
    const w = mountBots(1)
    const form = await openForm(w)
    await form.get('input[name="bot-name"]').setValue('新助手')
    await form.get('input[name="app-id"]').setValue('cli_new0001')
    await form.get('input[name="app-secret"]').setValue(SECRET)
    await form.trigger('submit')
    await flushPromises()
    expect(form.get('[role="alert"]').text()).toBe(said)
    expect(w.find('form.addform').exists()).toBe(true)
    expect(refresh).not.toHaveBeenCalled()
    // 再提交一次：旧的错误先清掉
    createBot.mockResolvedValue(bot({ id: 9, name: '新助手' }))
    await form.trigger('submit')
    await flushPromises()
    expect(w.find('form.addform').exists()).toBe(false)
  })

  it('填了一半点左栏别的机器人离开：已填的名称、App ID、Secret 都丢掉，再点「添加机器人」是空表单', async () => {
    const w = mountBots(1)
    const form = await openForm(w)
    await form.get('input[name="bot-name"]').setValue('半截')
    await form.get('input[name="app-id"]').setValue('cli_half')
    await form.get('input[name="app-secret"]').setValue(SECRET)
    await form.findAll('label.rolepick').find((l) => l.text() === 'support')!.get('input').setValue(true)
    await row(w, '研发助手').trigger('click')
    expect(w.find('form.addform').exists()).toBe(false)
    const again = await openForm(w)
    expect((again.get('input[name="bot-name"]').element as HTMLInputElement).value).toBe('')
    expect((again.get('input[name="app-id"]').element as HTMLInputElement).value).toBe('')
    expect((again.get('input[name="app-secret"]').element as HTMLInputElement).value).toBe('')
    expect(again.findAll('label.rolepick input').every((i) => !(i.element as HTMLInputElement).checked)).toBe(true)
  })

  it('点「取消」回到原来选中的机器人', async () => {
    const w = mountBots(2)
    const form = await openForm(w)
    await form.get('input[name="bot-name"]').setValue('半截')
    await form.findAll('button').find((b) => b.text() === '取消')!.trigger('click')
    expect(w.find('form.addform').exists()).toBe(false)
    expect(detail(w).get('h2').text()).toBe('研发助手')
  })
})

describe('访问管理 · 机器人：App Secret、保存', () => {
  it('App Secret 的输入框默认不在页面上；点「更换」才出现且是空的；保存后 PUT 的 body 里才有 app_secret', async () => {
    const w = mountBots(1)
    expect(w.find('input[type="password"]').exists()).toBe(false)
    expect(detail(w).text()).toContain('已设置')
    await detailButton(w, '更换')!.trigger('click')
    const input = detail(w).get('input[type="password"]')
    expect(input.attributes('autocomplete')).toBe('new-password')
    expect((input.element as HTMLInputElement).value).toBe('')
    expect(detailButton(w, '保存')!.attributes('disabled')).toBeDefined()
    await input.setValue(SECRET)
    expect(updateBot).not.toHaveBeenCalled()
    await detailButton(w, '保存')!.trigger('click')
    await flushPromises()
    expect(updateBot).toHaveBeenCalledWith(1, { app_secret: SECRET })
    expect(refresh).toHaveBeenCalledTimes(1)
    // 存完输入框收起、里面的字没了
    expect(w.find('input[type="password"]').exists()).toBe(false)
    expect(detail(w).text()).toContain('已设置')
  })

  it('开了「更换」但什么都没填：改别的字段时不带 app_secret；「取消」收起输入框', async () => {
    const w = mountBots(1)
    await detailButton(w, '更换')!.trigger('click')
    await switchOf(w, '回答的出处带知识库链接').setValue(false)
    await detailButton(w, '保存')!.trigger('click')
    await flushPromises()
    expect(updateBot).toHaveBeenCalledWith(1, { link_sources: false })
    await detailButton(w, '更换')!.trigger('click')
    await detail(w).get('.secretrow').findAll('button').find((b) => b.text() === '取消')!.trigger('click')
    expect(w.find('input[type="password"]').exists()).toBe(false)
  })

  it('保存失败（Lark 不认新 Secret）：后端的原因原样留在表单上（role=alert，不只是提示），输入框还在、字还在（好改了重试）', async () => {
    const said = 'Lark 不认这组凭据：app secret invalid'
    updateBot.mockRejectedValue(new ApiError(422, said, { reason: said }))
    const w = mountBots(1)
    await detailButton(w, '更换')!.trigger('click')
    await detail(w).get('input[type="password"]').setValue(SECRET)
    await detailButton(w, '保存')!.trigger('click')
    await flushPromises()
    const alert = detail(w).get('.botedit [role="alert"]')
    expect(alert.text()).toBe(said)
    expect(alert.classes()).toContain('notice-bad')
    // 错误条在保存按钮上方
    const follows = alert.element.compareDocumentPosition(detailButton(w, '保存')!.element)
    expect(follows & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(toasts()).toEqual([])
    expect((detail(w).get('input[type="password"]').element as HTMLInputElement).value).toBe(SECRET)
    expect(refresh).not.toHaveBeenCalled()
  })

  it('保存失败的错误条：改了任何字段（Secret 输入、开关、角色）、换机器人、保存成功都会收起；连接不上 Lark（502）也原样显示', async () => {
    const said = '连不上 Lark，没法验证凭据：timeout'
    updateBot.mockRejectedValue(new ApiError(502, said, { reason: said }))
    const w = mountBots(1)
    const fail = async () => {
      await detailButton(w, '保存')!.trigger('click')
      await flushPromises()
      expect(detail(w).get('[role="alert"]').text()).toBe(said)
    }
    const gone = () => expect(detail(w).find('.botedit [role="alert"]').exists()).toBe(false)

    // 改 Secret 输入
    await detailButton(w, '更换')!.trigger('click')
    await detail(w).get('input[type="password"]').setValue(SECRET)
    await fail()
    await detail(w).get('input[type="password"]').setValue(SECRET + 'x')
    gone()
    // 改开关
    await fail()
    await switchOf(w, '回答的出处带知识库链接').setValue(false)
    gone()
    // 改角色
    await fail()
    await w.get('select.addrole').setValue('dev')
    gone()
    // 取消更换
    await fail()
    await detail(w).get('.secretrow').findAll('button').find((b) => b.text() === '取消')!.trigger('click')
    gone()
    // 换机器人：别的机器人页上看不到上一个的错误
    await fail()
    await row(w, '研发助手').trigger('click')
    gone()
    await row(w, '客服助手').trigger('click')
    gone()
    // 保存成功
    await detailButton(w, '更换')!.trigger('click')
    await detail(w).get('input[type="password"]').setValue(SECRET)
    await fail()
    updateBot.mockResolvedValue(bot())
    await detailButton(w, '保存')!.trigger('click')
    await flushPromises()
    gone()
  })

  it('保存在途时换了机器人：回来的错误不贴到别的机器人上', async () => {
    let fail: (e: unknown) => void = () => {}
    updateBot.mockImplementationOnce(() => new Promise((_, no) => (fail = no)))
    const w = mountBots(1)
    await switchOf(w, '回答的出处带知识库链接').setValue(false)
    await detailButton(w, '保存')!.trigger('click')
    await row(w, '研发助手').trigger('click')
    fail(new ApiError(422, '这是 1 号的错误', { reason: '这是 1 号的错误' }))
    await flushPromises()
    expect(detail(w).find('.botedit [role="alert"]').exists()).toBe(false)
  })

  it('换一个机器人：没存的 Secret 输入框收起，字不带到别的机器人上', async () => {
    const w = mountBots(1)
    await detailButton(w, '更换')!.trigger('click')
    await detail(w).get('input[type="password"]').setValue(SECRET)
    await row(w, '研发助手').trigger('click')
    await row(w, '客服助手').trigger('click')
    expect(w.find('input[type="password"]').exists()).toBe(false)
  })

  it('保存只发变了的字段；没变时保存按钮禁用；改回原样又禁用', async () => {
    const w = mountBots(1)
    expect(detailButton(w, '保存')!.attributes('disabled')).toBeDefined()
    await switchOf(w, '回答的出处带知识库链接').setValue(false)
    expect(detailButton(w, '保存')!.attributes('disabled')).toBeUndefined()
    await switchOf(w, '回答的出处带知识库链接').setValue(true)
    expect(detailButton(w, '保存')!.attributes('disabled')).toBeDefined()
    await switchOf(w, '允许在群里 @ 使用').setValue(true)
    await detailButton(w, '保存')!.trigger('click')
    await flushPromises()
    expect(updateBot).toHaveBeenCalledTimes(1)
    expect(updateBot).toHaveBeenCalledWith(1, { group_enabled: true })
    expect(refresh).toHaveBeenCalledTimes(1)
    expect(toasts()).toHaveLength(1)
  })

  it('只改了角色：只发 roles；摘掉一个角色也行', async () => {
    const w = mountBots(1)
    await w.get('select.addrole').setValue('dev')
    expect(detail(w).findAll('.rolechip').map((c) => c.get('.rname').text())).toEqual(['support', 'dev'])
    // 摘掉刚加的：回到原样，保存又是灰的
    await detail(w).get('button[aria-label="移除角色 dev"]').trigger('click')
    expect(detail(w).findAll('.rolechip')).toHaveLength(1)
    expect(detailButton(w, '保存')!.attributes('disabled')).toBeDefined()
    await w.get('select.addrole').setValue('dev')
    await detailButton(w, '保存')!.trigger('click')
    await flushPromises()
    expect(updateBot).toHaveBeenCalledTimes(1)
    expect(updateBot).toHaveBeenCalledWith(1, { roles: ['support', 'dev'] })
  })

  it('机器人有已删的角色：只拨开关时 PUT 的 body 里没有 roles（后端会拒绝含已删角色的列表）', async () => {
    const w = mountBots(2)
    await switchOf(w, '回答的出处带知识库链接').setValue(false)
    await detailButton(w, '保存')!.trigger('click')
    await flushPromises()
    expect(updateBot).toHaveBeenCalledTimes(1)
    const [id, body] = updateBot.mock.calls[0]
    expect(id).toBe(2)
    expect(body).toEqual({ link_sources: false })
    expect(body).not.toHaveProperty('roles')
  })

  it('机器人有已删的角色：加一个角色时发出去的列表不带已删的', async () => {
    const w = mountBots(2)
    await w.get('select.addrole').setValue('support')
    await detailButton(w, '保存')!.trigger('click')
    await flushPromises()
    expect(updateBot).toHaveBeenCalledWith(2, { roles: ['dev', 'support'] })
  })

  it('「可见 N 篇」：没动角色时是后端的数；动了角色就写「保存后更新」，不拿旧数糊弄', async () => {
    const w = mountBots(1)
    expect(detail(w).get('.visible').text()).toBe('可见 214 篇')
    await w.get('select.addrole').setValue('dev')
    expect(detail(w).get('.visible').text()).toBe('可见篇数保存后更新')
  })
})

describe('访问管理 · 机器人：上下文存库、闲置时长、帮助文案、补充提示词', () => {
  const idleBox = (w: VueWrapper) => detail(w).get('input[name="idle-minutes"]')
  const helpBox = (w: VueWrapper) => detail(w).get('textarea[name="help-text"]')
  const extraBox = (w: VueWrapper) => detail(w).get('textarea[name="extra-prompt"]')
  const saveButton = (w: VueWrapper) => detailButton(w, '保存')!
  const withDefault = (bots = payload().bots): BotsPayload => ({ ...payload(), bots, help_default: '默认帮助正文' })

  it('详情里有上下文、帮助文案、补充提示词三块，在「出处链接」之后；帮助文案的占位符是 help_default', () => {
    const w = mountBots(1, { data: withDefault() })
    const terms = detail(w)
      .findAll('dl dt')
      .map((dt) => dt.text())
    expect(terms.slice(-4)).toEqual(['出处链接', '上下文', '帮助文案', '补充提示词'])
    const text = detail(w).get('dl.opts').text()
    expect(text).toContain('上下文存库（加密保存，重启后接着聊）')
    expect(text).toContain('分钟算新会话（5 分钟～7 天）')
    expect(text).toContain('勾了之后，对话内容会加密存进知识库的数据库；取消勾选、停用或改角色都会立即删掉已存的。')
    expect(text).toContain('末尾会自动加一句「存不存、存多久」。')
    expect(text).toContain('接在固定规则后面，冲突时以固定规则为准；从下一问起生效。')
    // 保存键在这些之后
    const after = detail(w).get('dl.opts').element.compareDocumentPosition(saveButton(w).element)
    expect(after & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    // 现在的值
    expect((switchOf(w, '上下文存库').element as HTMLInputElement).checked).toBe(false)
    expect((idleBox(w).element as HTMLInputElement).value).toBe('30')
    expect(helpBox(w).attributes('placeholder')).toBe('默认帮助正文')
    expect((helpBox(w).element as HTMLTextAreaElement).value).toBe('')
    expect(extraBox(w).attributes('placeholder') ?? '').not.toBe('默认帮助正文')
    expect(detail(w).findAll('.count').map((c) => c.text())).toEqual(['0/2000', '0/2000'])
  })

  it('已有的值带进来：勾选、闲置时长、两段文字与字数；老后端没有 help_default 也能画', () => {
    const w = mountBots(1, {
      data: {
        ...payload(),
        bots: [bot({ keep_context: true, idle_minutes: 120, help_text: '先看这里\n再问', extra_prompt: '只答 dev 的事' })],
      },
    })
    expect((switchOf(w, '上下文存库').element as HTMLInputElement).checked).toBe(true)
    expect((idleBox(w).element as HTMLInputElement).value).toBe('120')
    expect((helpBox(w).element as HTMLTextAreaElement).value).toBe('先看这里\n再问')
    expect((extraBox(w).element as HTMLTextAreaElement).value).toBe('只答 dev 的事')
    expect(detail(w).findAll('.count').map((c) => c.text())).toEqual(['7/2000', '9/2000'])
    // 没有 help_default：没有占位符，不是字符串 undefined
    expect(helpBox(w).attributes('placeholder') ?? '').not.toContain('undefined')
  })

  it('改闲置时长与两段文字后保存，PUT 只带变了的字段', async () => {
    const w = mountBots(1, { data: withDefault() })
    expect(saveButton(w).attributes('disabled')).toBeDefined()
    await idleBox(w).setValue('60')
    await helpBox(w).setValue('这是新的帮助')
    await extraBox(w).setValue('每个回答最后加一句「以上」')
    expect(saveButton(w).attributes('disabled')).toBeUndefined()
    await saveButton(w).trigger('click')
    await flushPromises()
    expect(askDialog).not.toHaveBeenCalled()
    expect(updateBot).toHaveBeenCalledTimes(1)
    expect(updateBot).toHaveBeenCalledWith(1, {
      idle_minutes: 60,
      help_text: '这是新的帮助',
      extra_prompt: '每个回答最后加一句「以上」',
    })
    expect(refresh).toHaveBeenCalledTimes(1)
  })

  it('只改一项只发一项；勾上「上下文存库」不用确认；改回原样保存又是灰的', async () => {
    const w = mountBots(1, { data: withDefault() })
    await switchOf(w, '上下文存库').setValue(true)
    expect(saveButton(w).attributes('disabled')).toBeUndefined()
    await switchOf(w, '上下文存库').setValue(false)
    expect(saveButton(w).attributes('disabled')).toBeDefined()
    await switchOf(w, '上下文存库').setValue(true)
    await saveButton(w).trigger('click')
    await flushPromises()
    expect(askDialog).not.toHaveBeenCalled()
    expect(updateBot).toHaveBeenCalledWith(1, { keep_context: true })
  })

  it('取消勾选「上下文存库」保存时先确认，点取消不发请求、改动还在；确定才发', async () => {
    const data = withDefault([bot({ keep_context: true }), bot({ id: 2, name: '研发助手', roles: ['dev'] })])
    const w = mountBots(1, { data })
    await switchOf(w, '上下文存库').setValue(false)
    askDialog.mockResolvedValueOnce(null)
    await saveButton(w).trigger('click')
    await flushPromises()
    expect(askDialog).toHaveBeenCalledTimes(1)
    expect(askDialog).toHaveBeenCalledWith(expect.objectContaining({ message: '已存的上下文会立即删除，确定？', danger: true }))
    expect(updateBot).not.toHaveBeenCalled()
    expect(refresh).not.toHaveBeenCalled()
    // 草稿没丢：还是没勾、保存键还能点
    expect((switchOf(w, '上下文存库').element as HTMLInputElement).checked).toBe(false)
    expect(saveButton(w).attributes('disabled')).toBeUndefined()

    askDialog.mockResolvedValueOnce(true)
    await saveButton(w).trigger('click')
    await flushPromises()
    expect(askDialog).toHaveBeenCalledTimes(2)
    expect(updateBot).toHaveBeenCalledTimes(1)
    expect(updateBot).toHaveBeenCalledWith(1, { keep_context: false })
    expect(refresh).toHaveBeenCalledTimes(1)
  })

  it('取消勾选同时改了别的：确认后一起发；确认框关了没点确定就什么都不发', async () => {
    const w = mountBots(1, { data: withDefault([bot({ keep_context: true, idle_minutes: 120 })]) })
    await switchOf(w, '上下文存库').setValue(false)
    await idleBox(w).setValue('15')
    askDialog.mockResolvedValueOnce(undefined) // 关掉对话框（Esc）也是没点确定
    await saveButton(w).trigger('click')
    await flushPromises()
    expect(updateBot).not.toHaveBeenCalled()
    askDialog.mockResolvedValueOnce(true)
    await saveButton(w).trigger('click')
    await flushPromises()
    expect(updateBot).toHaveBeenCalledWith(1, { keep_context: false, idle_minutes: 15 })
  })

  it('闲置时长填 3：显示提示，保存按钮禁用；空、小数、带字母同理；改成 5 提示收起', async () => {
    const w = mountBots(1, { data: withDefault() })
    await idleBox(w).setValue('3')
    expect(detail(w).text()).toContain(idleProblem(3)!)
    expect(idleBox(w).attributes('aria-invalid')).toBe('true')
    expect(saveButton(w).attributes('disabled')).toBeDefined()
    await saveButton(w).trigger('click')
    await flushPromises()
    expect(updateBot).not.toHaveBeenCalled()

    for (const bad of ['', '2.5', '3x', '10081', '-30']) {
      await idleBox(w).setValue(bad)
      expect(detail(w).text(), bad).toContain('闲置时长要是 5 到 10080 之间的整数（分钟）')
      expect(saveButton(w).attributes('disabled'), bad).toBeDefined()
      // 输入框里留着打的字，不被重绘成 NaN
      expect((idleBox(w).element as HTMLInputElement).value).toBe(bad)
    }

    await idleBox(w).setValue('5')
    expect(detail(w).text()).not.toContain('闲置时长要是')
    expect(idleBox(w).attributes('aria-invalid')).toBeUndefined()
    expect(saveButton(w).attributes('disabled')).toBeUndefined()
    await saveButton(w).trigger('click')
    await flushPromises()
    expect(updateBot).toHaveBeenCalledWith(1, { idle_minutes: 5 })
  })

  it('两段文字：字数实时显示 n/2000；超了或含控制字符就提示、保存禁用', async () => {
    const w = mountBots(1, { data: withDefault() })
    await helpBox(w).setValue('你好\n世界')
    expect(detail(w).findAll('.count')[0].text()).toBe('5/2000')

    await helpBox(w).setValue('a'.repeat(2001))
    expect(detail(w).findAll('.count')[0].text()).toBe('2001/2000')
    expect(detail(w).text()).toContain('帮助文案最多 2000 个字')
    expect(helpBox(w).attributes('aria-invalid')).toBe('true')
    expect(saveButton(w).attributes('disabled')).toBeDefined()

    await helpBox(w).setValue('a'.repeat(2000))
    expect(detail(w).text()).not.toContain('帮助文案最多')
    expect(saveButton(w).attributes('disabled')).toBeUndefined()

    await extraBox(w).setValue('a\u0007b')
    expect(detail(w).text()).toContain('补充提示词不能含控制字符')
    expect(saveButton(w).attributes('disabled')).toBeDefined()
    await extraBox(w).setValue('a\tb\nc')
    expect(detail(w).text()).not.toContain('补充提示词不能含控制字符')
    expect(saveButton(w).attributes('disabled')).toBeUndefined()
  })

  it('按机器人记草稿：换机器人再换回来，没存的四项还在；存成功后草稿丢掉，显示后端回来的值', async () => {
    const w = mountBots(1, { data: withDefault() })
    await idleBox(w).setValue('abc')
    await extraBox(w).setValue('先写着')
    await row(w, '研发助手').trigger('click')
    expect((idleBox(w).element as HTMLInputElement).value).toBe('30')
    expect((extraBox(w).element as HTMLTextAreaElement).value).toBe('')
    await row(w, '客服助手').trigger('click')
    // 填的不是数的那半截原文数字草稿存不下：回来时框是空的，但「不合规」还在（提示在、保存灰着），不会被悄悄当成 30
    expect((idleBox(w).element as HTMLInputElement).value).toBe('')
    expect(detail(w).text()).toContain('闲置时长要是 5 到 10080 之间的整数（分钟）')
    expect(saveButton(w).attributes('disabled')).toBeDefined()
    expect((extraBox(w).element as HTMLTextAreaElement).value).toBe('先写着')

    await idleBox(w).setValue('45')
    await saveButton(w).trigger('click')
    await flushPromises()
    expect(updateBot).toHaveBeenCalledWith(1, { idle_minutes: 45, extra_prompt: '先写着' })
    // 草稿丢了：回到 props 里的值（这里 refresh 是桩、没换数据）
    expect((idleBox(w).element as HTMLInputElement).value).toBe('30')
    expect((extraBox(w).element as HTMLTextAreaElement).value).toBe('')
  })

  it('保存被拒（后端的校验话）：原样留在表单上', async () => {
    const said = '闲置时长要是 5 到 10080 之间的整数（分钟）'
    updateBot.mockRejectedValueOnce(new ApiError(422, said, { reason: said }))
    const w = mountBots(1, { data: withDefault() })
    await idleBox(w).setValue('60')
    await saveButton(w).trigger('click')
    await flushPromises()
    expect(detail(w).get('[role="alert"]').text()).toBe(said)
    expect((idleBox(w).element as HTMLInputElement).value).toBe('60')
  })
})

describe('访问管理 · 机器人：角色', () => {
  it('角色下拉里没有 admin（也没有已经选了的）；已删的角色画删除线并标「已删除」', () => {
    const w = mountBots(2)
    const options = w.findAll('select.addrole option').map((o) => (o.element as HTMLOptionElement).value)
    expect(options).not.toContain('admin')
    expect(options.filter(Boolean)).toEqual(['support', 'wide'])
    const dead = detail(w).get('.rolechip.dead')
    expect(dead.get('.rname').text()).toBe('gone')
    expect(dead.text()).toContain('已删除')
    expect(detail(w).findAll('.rolechip.dead')).toHaveLength(1)
    expect(detail(w).findAll('.rolechip')).toHaveLength(2)
  })

  it('含全库放行的角色有橙色提示，角色摘掉就收起', async () => {
    const w = mountBots(2)
    expect(detail(w).find('.wild').exists()).toBe(false)
    await w.get('select.addrole').setValue('wide')
    const note = detail(w).get('.wild')
    expect(note.classes()).toContain('notice-warn')
    expect(note.text()).toBe('wide 放行全库：这个机器人能答出库里的任何内容')
    await detail(w).get('button[aria-label="移除角色 wide"]').trigger('click')
    expect(detail(w).find('.wild').exists()).toBe(false)
  })

  it('「允许在群里 @ 使用」带着风险提醒', () => {
    const w = mountBots(1)
    expect(detail(w).text()).toContain(GROUP_WARNING)
    expect(detail(w).text()).toContain('回答的出处带知识库链接')
  })
})

describe('访问管理 · 机器人：删除', () => {
  it('删除要确认，确认框里有 DELETE_WARNING；确认后调 deleteBot 并重拉', async () => {
    askDialog.mockResolvedValue(true)
    deleteBot.mockResolvedValue(undefined)
    const w = mountBots(1)
    await detailButton(w, '删除')!.trigger('click')
    await flushPromises()
    expect(askDialog).toHaveBeenCalledWith(expect.objectContaining({ message: DELETE_WARNING, danger: true }))
    expect(deleteBot).toHaveBeenCalledWith(1)
    expect(refresh).toHaveBeenCalledTimes(1)
  })

  it('确认框点了取消：什么都不发', async () => {
    askDialog.mockResolvedValue(null)
    const w = mountBots(1)
    await detailButton(w, '删除')!.trigger('click')
    await flushPromises()
    expect(askDialog).toHaveBeenCalledTimes(1)
    expect(deleteBot).not.toHaveBeenCalled()
    expect(refresh).not.toHaveBeenCalled()
  })
})

describe('访问管理 · 机器人：群', () => {
  it('群那一块只在开了群聊时出现', () => {
    const w = mountBots(1)
    expect(w.find('.chats').exists()).toBe(false)
    expect(botChats).not.toHaveBeenCalled()
  })

  it('开了群聊：待开通的每行「开通」「忽略」，已开通的每行「取消」；各调对的接口后重拉', async () => {
    botChats.mockResolvedValue({
      chats: [chat(), chat({ chat_id: 'oc_a1', name: '客服一组', status: 'allowed' })],
    })
    allowBotChat.mockResolvedValue(chat({ status: 'allowed' }))
    removeBotChat.mockResolvedValue(undefined)
    const w = mountBots(2)
    await flushPromises()
    expect(botChats).toHaveBeenCalledWith(2)
    const chats = detail(w).findAll('.chatrow')
    expect(chats.map((c) => c.get('.clabel').text())).toEqual(['运营日常群 · 张三 12-08 @ 过', '客服一组'])
    expect(chats[0].findAll('button').map((b) => b.text())).toEqual(['开通', '忽略'])
    expect(chats[1].findAll('button').map((b) => b.text())).toEqual(['取消'])

    let loads = botChats.mock.calls.length
    await chats[0].findAll('button')[0].trigger('click')
    await flushPromises()
    expect(allowBotChat).toHaveBeenCalledWith(2, 'oc_p1')
    expect(botChats.mock.calls.length).toBeGreaterThan(loads)
    expect(refresh).toHaveBeenCalledTimes(1)

    loads = botChats.mock.calls.length
    await detail(w).findAll('.chatrow')[0].findAll('button')[1].trigger('click')
    await flushPromises()
    expect(removeBotChat).toHaveBeenLastCalledWith(2, 'oc_p1')
    expect(botChats.mock.calls.length).toBeGreaterThan(loads)

    loads = botChats.mock.calls.length
    await detail(w).findAll('.chatrow')[1].findAll('button')[0].trigger('click')
    await flushPromises()
    expect(removeBotChat).toHaveBeenLastCalledWith(2, 'oc_a1')
    expect(botChats.mock.calls.length).toBeGreaterThan(loads)
    expect(refresh).toHaveBeenCalledTimes(3)
  })

  it('群的按钮在请求在途时禁用：连点不会重复发请求', async () => {
    botChats.mockResolvedValue({ chats: [chat(), chat({ chat_id: 'oc_a1', name: '客服一组', status: 'allowed' })] })
    let done: (v: unknown) => void = () => {}
    allowBotChat.mockImplementationOnce(() => new Promise((ok) => (done = ok)))
    removeBotChat.mockResolvedValue(undefined)
    const w = mountBots(2)
    await flushPromises()
    const pending = () => detail(w).findAll('.chatrow')[0].findAll('button')
    await pending()[0].trigger('click')
    expect(pending().map((b) => b.attributes('disabled') !== undefined)).toEqual([true, true])
    // 另一个群的按钮不受影响
    expect(detail(w).findAll('.chatrow')[1].get('button').attributes('disabled')).toBeUndefined()
    await pending()[0].trigger('click')
    await pending()[1].trigger('click')
    expect(allowBotChat).toHaveBeenCalledTimes(1)
    expect(removeBotChat).not.toHaveBeenCalled()
    done(chat({ status: 'allowed' }))
    await flushPromises()
    expect(pending().map((b) => b.attributes('disabled') !== undefined)).toEqual([false, false])
  })

  it('没有群名的群：「群 …」加 chat_id 末 6 位；名单是空的就一句话', async () => {
    botChats.mockResolvedValue({ chats: [chat({ chat_id: 'oc_0123456789abcdef', name: '', status: 'allowed' })] })
    const w = mountBots(2)
    await flushPromises()
    expect(detail(w).get('.chatrow .clabel').text()).toBe('群 …abcdef')
    wrapper?.unmount()

    botChats.mockResolvedValue({ chats: [] })
    const empty = mountBots(2)
    await flushPromises()
    expect(empty.find('.chatrow').exists()).toBe(false)
    expect(empty.get('.chats').text()).toContain('还没有人在群里 @ 过')
  })
})

describe('访问管理 · 机器人：使用者', () => {
  it('使用者表：没名字的显示 open_id 尾巴；只报告过缺陷的人（提问 0）也在；换区间重拉', async () => {
    botUsers.mockResolvedValue(usersOf())
    const w = mountBots(1)
    await flushPromises()
    expect(botUsers).toHaveBeenCalledWith(1, 30)
    const heads = detail(w).findAll('.users thead th').map((th) => th.text())
    expect(heads).toEqual(['姓名', '提问', '报告', '首次', '最近'])
    const cells = detail(w)
      .findAll('.users tbody tr')
      .map((tr) => tr.findAll('td').map((td) => td.text()))
    expect(cells).toEqual([
      ['…3f9a 未取到姓名', '3', '0', '12-01', '12-01'],
      ['张三', '42', '1', '11-20', '12-09'],
      ['李四', '0', '2', '12-05', '12-05'],
    ])

    const range = detail(w).get('select.range')
    expect(range.findAll('option').map((o) => o.text())).toEqual(['近 7 天', '近 30 天', '近 90 天'])
    expect((range.element as HTMLSelectElement).value).toBe('30')
    await range.setValue('7')
    await flushPromises()
    expect(botUsers).toHaveBeenLastCalledWith(1, 7)
  })

  it('换机器人时按当前区间重拉；没人用过时一句话', async () => {
    const w = mountBots(1)
    await flushPromises()
    expect(detail(w).text()).toContain('这段时间还没有人用过')
    expect(detail(w).find('.users table').exists()).toBe(false)
    await detail(w).get('select.range').setValue('90')
    await row(w, '研发助手').trigger('click')
    await flushPromises()
    expect(botUsers).toHaveBeenLastCalledWith(2, 90)
  })

  it('使用者没有姓名时显示「未取到姓名」，title 是 NAME_MISSING_HINT；有姓名的没有', async () => {
    botUsers.mockResolvedValue(usersOf())
    const w = mountBots(1)
    await flushPromises()
    const trs = detail(w).findAll('.users tbody tr')
    const tag = trs[0].get('td .noname')
    expect(tag.text()).toBe('未取到姓名')
    expect(tag.attributes('title')).toBe(NAME_MISSING_HINT)
    // 名字格仍是「…末 4 位」
    expect(trs[0].get('td').text()).toContain('…3f9a')
    expect(trs[1].find('.noname').exists()).toBe(false)
    expect(trs[2].find('.noname').exists()).toBe(false)
    expect(detail(w).findAll('.noname')).toHaveLength(1)
  })

  it('使用者拉不到：显示原因，不留着上一个机器人的名单', async () => {
    botUsers.mockResolvedValueOnce(usersOf()).mockRejectedValueOnce(new ApiError(500, '使用者没拉到', null))
    const w = mountBots(1)
    await flushPromises()
    expect(detail(w).findAll('.users tbody tr')).toHaveLength(3)
    await row(w, '研发助手').trigger('click')
    await flushPromises()
    expect(detail(w).findAll('.users tbody tr')).toHaveLength(0)
    expect(detail(w).get('.users [role="alert"]').text()).toBe('使用者没拉到')
  })
})

describe('访问管理 · 机器人：页签藏着时不拉（active）', () => {
  it('active 为假：不拉使用者与群名单；切过来才拉', async () => {
    const active = ref(false)
    const Host = defineComponent({
      setup() {
        return () => h(AdminBots, { data: payload(), roles: rolesPayload(), refresh, selected: 2, active: active.value })
      },
    })
    wrapper = mount(Host, { attachTo: document.body, global: { stubs: { AskDialog: AskStub, RouterLink: RouterLinkStub } } })
    await flushPromises()
    expect(botUsers).not.toHaveBeenCalled()
    expect(botChats).not.toHaveBeenCalled()
    active.value = true
    await flushPromises()
    expect(botUsers).toHaveBeenCalledWith(2, 30)
    expect(botChats).toHaveBeenCalledWith(2)
  })
})

describe('访问管理 · 机器人：接入步骤', () => {
  it('<details>：SETUP_STEPS 的有序列表，默认折叠', () => {
    const w = mountBots(1)
    const steps = detail(w).get('details.steps')
    expect(steps.get('summary').text()).toBe('接入步骤')
    expect(steps.attributes('open')).toBeUndefined()
    const items = steps.findAll('ol > li')
    expect(items).toHaveLength(6)
    expect(items[3].text()).toContain('长连接')
    expect(items[3].text()).toContain('im.message.receive_v1')
  })

  it('添加表单打开时接入步骤也在（添加的第一步就是去 Lark 后台）', async () => {
    const w = mountBots(1)
    await w.get('button.newbot').trigger('click')
    expect(detail(w).find('details.steps').exists()).toBe(true)
  })
})

describe('访问管理 · 机器人：App Secret 不进页面', () => {
  it('页面上任何地方都没有出现过 app_secret 的值（输入时、保存后、保存失败后、添加表单提交后）', async () => {
    const anywhere = (w: VueWrapper) => w.html() + w.text() + document.body.innerHTML + toasts().flat().join('')
    const w = mountBots(1)

    // 更换：输入时
    await detailButton(w, '更换')!.trigger('click')
    await detail(w).get('input[type="password"]').setValue(SECRET)
    expect(anywhere(w)).not.toContain(SECRET)

    // 保存失败：原因里没有它，输入框里还是它自己的输入
    const said = 'Lark 不认这组凭据：app secret invalid'
    updateBot.mockRejectedValueOnce(new ApiError(422, said, { reason: said }))
    await detailButton(w, '保存')!.trigger('click')
    await flushPromises()
    expect(anywhere(w)).not.toContain(SECRET)

    // 保存成功：输入框收起
    await detailButton(w, '保存')!.trigger('click')
    await flushPromises()
    expect(updateBot).toHaveBeenLastCalledWith(1, { app_secret: SECRET })
    expect(anywhere(w)).not.toContain(SECRET)
    expect(w.find('input[type="password"]').exists()).toBe(false)

    // 添加表单：输入、被拒、成功
    await w.get('button.newbot').trigger('click')
    const form = w.get('form.addform')
    await form.get('input[name="bot-name"]').setValue('新助手')
    await form.get('input[name="app-id"]').setValue('cli_new0001')
    await form.get('input[name="app-secret"]').setValue(SECRET)
    expect(anywhere(w)).not.toContain(SECRET)
    createBot.mockRejectedValueOnce(new ApiError(422, said, { reason: said }))
    await form.trigger('submit')
    await flushPromises()
    expect(anywhere(w)).not.toContain(SECRET)
    createBot.mockResolvedValueOnce(bot({ id: 9, name: '新助手' }))
    await form.trigger('submit')
    await flushPromises()
    expect(w.find('form.addform').exists()).toBe(false)
    expect(anywhere(w)).not.toContain(SECRET)
  })
})
