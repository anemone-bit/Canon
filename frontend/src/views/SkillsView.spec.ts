import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'

const skills = vi.hoisted(() => vi.fn())
const quickstartToken = vi.hoisted(() => vi.fn())
const skillInstallPrompt = vi.hoisted(() => vi.fn())
const discardSkillDraft = vi.hoisted(() => vi.fn())

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof import('../api')>('../api')
  return { ...actual, api: { ...actual.api, skills, quickstartToken, skillInstallPrompt, discardSkillDraft } }
})

import { ApiError } from '../api'
import { useSession } from '../stores/session'
import { useToast } from '../stores/toast'
import type { SkillSummary, SkillsPayload } from '../types'
import SkillsView from './SkillsView.vue'

const Stub = { template: '<div />' }

function summary(over: Partial<SkillSummary> = {}): SkillSummary {
  return {
    name: 'my-kb',
    description: '知识库的读写规矩',
    owner: 'henry',
    latest: '1.3.0',
    needs_canon: true,
    updated_at: '2026-12-01T10:20:30',
    installed: null,
    skipped: null,
    action: 'install',
    target: '1.3.0',
    withdrawn_note: null,
    changes_since: [],
    ...over,
  }
}

function payload(over: Partial<SkillsPayload> = {}): SkillsPayload {
  return {
    items: [
      summary(),
      summary({ name: 'tracker', description: '管 Tracker 工单', latest: '2.0.0', needs_canon: false, owner: 'lisi' }),
      summary({ name: 'draftonly', description: '还没有版本', latest: null, target: null, needs_canon: false }),
    ],
    mine: [],
    pending: [],
    connected_hint: false,
    counts: { enabled: true, updates: 0, pending_review: 0 },
    ...over,
  }
}

function signIn(is_admin = false) {
  setActivePinia(createPinia())
  useSession().session = {
    user_id: 'henry',
    roles: ['dev'],
    scopes: [],
    is_admin,
    index: { commit_sha: null, indexed_at: null, age_minutes: null, behind: false },
    stale_days: 90,
    llm_ready: false,
    skills: { enabled: true, updates: 0, pending_review: 0 },
  }
}

const writeText = vi.fn()

beforeEach(() => {
  for (const fn of [skills, quickstartToken, skillInstallPrompt, discardSkillDraft, writeText]) fn.mockReset()
  writeText.mockResolvedValue(undefined)
  Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
  quickstartToken.mockResolvedValue({ secret: 'canon_tok_123', tokens: [], max: 5, remaining: 4, rotated: true, name: '一键接入' })
  skillInstallPrompt.mockResolvedValue({
    prompt: 'INSTALL-PROMPT',
    expires_at: '2026-12-10T10:00:00',
    items: [{ name: 'my-kb', version: '1.3.0', sha256: 'a'.repeat(64) }],
  })
  signIn()
})

async function mountView(data: SkillsPayload, url = '/skills') {
  skills.mockResolvedValue(data)
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/skills', name: 'skills', component: Stub },
      { path: '/skills/upload', name: 'skill-upload', component: Stub },
      { path: '/skills/:name', name: 'skill', component: Stub },
      { path: '/skills/:name/review/:version', name: 'skill-review', component: Stub },
    ],
  })
  await router.push(url)
  await router.isReady()
  const w = mount(SkillsView, { global: { plugins: [router] } })
  await flushPromises()
  return { w, router }
}

const rows = (w: ReturnType<typeof mount>) => w.findAll('[data-testid="skill-row"]')
const buttonByText = (w: ReturnType<typeof mount>, text: string) => w.findAll('button').find((b) => b.text() === text)

describe('技能列表：全部', () => {
  it('渲染每个技能：名字（链到详情）、说明、最新版本、负责人、更新时间、「需要 canon」', async () => {
    const { w } = await mountView(payload())
    const list = rows(w)
    expect(list).toHaveLength(3)
    const first = list[0]
    const link = first.get('a[href="/skills/my-kb"]')
    expect(link.text()).toBe('my-kb')
    expect(first.text()).toContain('知识库的读写规矩')
    expect(first.text()).toContain('1.3.0')
    expect(first.text()).toContain('henry')
    expect(first.text()).toContain('2026-12-01 10:20')
    expect(first.text()).toContain('需要 canon')
    expect(list[1].text()).not.toContain('需要 canon')
  })

  it('已装的显示升级标签：你装的 1.0.0 → 最新 1.3.0', async () => {
    const { w } = await mountView(
      payload({ items: [summary({ installed: '1.0.0', action: 'update', target: '1.3.0' })] }),
    )
    expect(rows(w)[0].text()).toContain('你装的 1.0.0 → 最新 1.3.0')
  })

  it('latest 为空：勾选框禁用、写「暂无可装版本」', async () => {
    const { w } = await mountView(payload())
    const last = rows(w)[2]
    const box = last.get('input[type="checkbox"]')
    expect((box.element as HTMLInputElement).disabled).toBe(true)
    expect(last.text()).toContain('暂无可装版本')
    expect((rows(w)[0].get('input[type="checkbox"]').element as HTMLInputElement).disabled).toBe(false)
  })

  it('过滤框：按名字或说明过滤，大小写不敏感', async () => {
    const { w } = await mountView(payload())
    await w.get('input[aria-label="过滤技能"]').setValue('TRACKER')
    expect(rows(w).map((r) => r.get('a').text())).toEqual(['tracker'])
    await w.get('input[aria-label="过滤技能"]').setValue('不存在的')
    expect(rows(w)).toHaveLength(0)
    expect(w.text()).toContain('没有匹配的技能')
  })

  it('空列表：用空状态，不画列表；仍有「上传技能」', async () => {
    const { w } = await mountView(payload({ items: [] }))
    expect(rows(w)).toHaveLength(0)
    expect(w.find('.emptystate').exists()).toBe(true)
    expect(w.get('a[href="/skills/upload"]').text()).toContain('上传技能')
  })

  it('页签：全部 / 我上传的；普通人没有「待审」', async () => {
    const { w } = await mountView(payload())
    expect(w.findAll('[role="tab"]').map((t) => t.text())).toEqual(['全部', '我上传的'])
  })
})

describe('技能列表：勾选与复制安装提示词', () => {
  it('没勾选时没有操作栏；勾上后出现「已选 N 个」与「复制安装提示词」', async () => {
    const { w } = await mountView(payload())
    expect(w.find('.actionbar').exists()).toBe(false)
    await rows(w)[0].get('input[type="checkbox"]').setValue(true)
    await rows(w)[1].get('input[type="checkbox"]').setValue(true)
    const bar = w.get('.actionbar')
    expect(bar.text()).toContain('已选 2 个')
    expect(buttonByText(w, '复制安装提示词')).toBeTruthy()
    await rows(w)[0].get('input[type="checkbox"]').setValue(false)
    expect(w.get('.actionbar').text()).toContain('已选 1 个')
    await rows(w)[1].get('input[type="checkbox"]').setValue(false)
    expect(w.find('.actionbar').exists()).toBe(false)
  })

  it('connected_hint=false：「顺带接入 canon」默认勾上，并写清会重签 token；true：默认不勾', async () => {
    const off = await mountView(payload({ connected_hint: false }))
    await rows(off.w)[0].get('input[type="checkbox"]').setValue(true)
    const box = off.w.get('.actionbar .connectopt input')
    expect((box.element as HTMLInputElement).checked).toBe(true)
    expect(off.w.get('.actionbar').text()).toContain('会重签接入 token，之前复制出去的接入配置会失效')

    const on = await mountView(payload({ connected_hint: true }))
    await rows(on.w)[0].get('input[type="checkbox"]').setValue(true)
    expect((on.w.get('.actionbar .connectopt input').element as HTMLInputElement).checked).toBe(false)
  })

  it('选中要用 canon 的、又没勾顺带接入：提示一行；勾上或没有要用 canon 的就没有', async () => {
    const { w } = await mountView(payload({ connected_hint: true }))
    await rows(w)[1].get('input[type="checkbox"]').setValue(true) // tracker：不需要 canon
    expect(w.get('.actionbar').text()).not.toContain('选中的技能要用 canon')
    await rows(w)[0].get('input[type="checkbox"]').setValue(true) // my-kb：需要
    expect(w.get('.actionbar').text()).toContain('选中的技能要用 canon；没接过的话勾上『顺带接入』')
    await w.get('.actionbar .connectopt input').setValue(true)
    expect(w.get('.actionbar').text()).not.toContain('选中的技能要用 canon')
  })

  it('勾着「顺带接入」：先签接入 token、再要安装提示词；剪贴板里第一部分在第二部分前面', async () => {
    const order: string[] = []
    quickstartToken.mockImplementation(async () => {
      order.push('quickstart')
      return { secret: 'canon_tok_123', tokens: [], max: 5, remaining: 4, rotated: true, name: '一键接入' }
    })
    skillInstallPrompt.mockImplementation(async () => {
      order.push('prompt')
      return { prompt: 'INSTALL-PROMPT', expires_at: 'x', items: [] }
    })
    const { w } = await mountView(payload({ connected_hint: false }))
    await rows(w)[0].get('input[type="checkbox"]').setValue(true)
    await rows(w)[1].get('input[type="checkbox"]').setValue(true)
    await buttonByText(w, '复制安装提示词')!.trigger('click')
    await flushPromises()

    expect(order).toEqual(['quickstart', 'prompt'])
    expect(quickstartToken).toHaveBeenCalledWith(false)
    expect(skillInstallPrompt).toHaveBeenCalledWith([{ name: 'my-kb' }, { name: 'tracker' }], true)
    const text = writeText.mock.calls[0][0] as string
    expect(text.indexOf('第一部分')).toBeGreaterThanOrEqual(0)
    expect(text.indexOf('第一部分')).toBeLessThan(text.indexOf('第二部分'))
    expect(text).toContain('canon_tok_123')
    expect(text).toContain('/mcp/')
    expect(text.endsWith('INSTALL-PROMPT')).toBe(true)
    expect(useToast().items.map((t) => [t.text, t.tone])).toEqual([
      ['已复制。粘给你的 agent 执行；下载链接 24 小时内有效。', 'ok'],
    ])
  })

  it('顺带接入沿用接入球里的可写选择：有写权限且勾了「允许写入」才签可写 token，否则只读', async () => {
    const { useUi } = await import('../stores/ui')
    const run = async () => {
      quickstartToken.mockClear()
      const { w } = await mountView(payload({ connected_hint: false }))
      await rows(w)[0].get('input[type="checkbox"]').setValue(true)
      await buttonByText(w, '复制安装提示词')!.trigger('click')
      await flushPromises()
    }
    // 有写权限、接入球里勾了允许写入 → 可写
    signIn()
    useSession().session!.can_write_any = true
    useUi().connectAllowWrite = true
    await run()
    expect(quickstartToken).toHaveBeenCalledWith(true)
    // 有写权限但没勾 → 只读
    useUi().connectAllowWrite = false
    await run()
    expect(quickstartToken).toHaveBeenCalledWith(false)
    // 没写权限，哪怕那个开关是 true 也只读
    signIn()
    useUi().connectAllowWrite = true
    await run()
    expect(quickstartToken).toHaveBeenCalledWith(false)
  })

  it('不勾「顺带接入」：不碰 quickstartToken，剪贴板里就是安装提示词原样', async () => {
    const { w } = await mountView(payload({ connected_hint: true }))
    await rows(w)[0].get('input[type="checkbox"]').setValue(true)
    await buttonByText(w, '复制安装提示词')!.trigger('click')
    await flushPromises()
    expect(quickstartToken).not.toHaveBeenCalled()
    expect(skillInstallPrompt).toHaveBeenCalledWith([{ name: 'my-kb' }], false)
    expect(writeText).toHaveBeenCalledWith('INSTALL-PROMPT')
  })

  it('签发失败与剪贴板不让写是两种说法', async () => {
    skillInstallPrompt.mockRejectedValueOnce(new ApiError(404, '不存在'))
    const { w } = await mountView(payload({ connected_hint: true }))
    await rows(w)[0].get('input[type="checkbox"]').setValue(true)
    await buttonByText(w, '复制安装提示词')!.trigger('click')
    await flushPromises()
    expect(w.get('.actionbar [role="alert"]').text()).toBe('签发失败：不存在')
    expect(writeText).not.toHaveBeenCalled()

    // 页面没有剪贴板能力：navigator.clipboard 写失败，execCommand 兜底也失败
    writeText.mockRejectedValueOnce(new Error('denied'))
    document.execCommand = vi.fn().mockReturnValue(false)
    await buttonByText(w, '复制安装提示词')!.trigger('click')
    await flushPromises()
    expect(w.get('.actionbar [role="alert"]').text()).toContain('浏览器不让写剪贴板')
    expect(useToast().items).toEqual([])
  })

  it('顺带接入时复制不了：接入 token 已经重签、只此一份，整段摆出来让人手动复制', async () => {
    quickstartToken.mockResolvedValue({ secret: 'canon_tok_123', name: '一键接入', rotated: true })
    skillInstallPrompt.mockResolvedValue({ prompt: 'INSTALL-PROMPT', expires_at: 'x', items: [] })
    writeText.mockRejectedValueOnce(new Error('denied'))
    document.execCommand = vi.fn().mockReturnValue(false)
    const { w } = await mountView(payload({ connected_hint: false }))
    await rows(w)[0].get('input[type="checkbox"]').setValue(true)
    await buttonByText(w, '复制安装提示词')!.trigger('click')
    await flushPromises()
    const field = w.get('.actionbar textarea').element as HTMLTextAreaElement
    expect(field.readOnly).toBe(true)
    expect(field.value).toContain('canon_tok_123')
    expect(field.value).toContain('INSTALL-PROMPT')
  })
})

describe('技能列表：我上传的', () => {
  const mine = [
    { id: 11, skill: 'newone', version: null, status: 'draft', uploaded_at: '2026-12-02T09:00:00', expires_at: '2026-12-09T09:00:00', review_note: null, yank_note: null },
    { id: 12, skill: 'my-kb', version: '1.4.0', status: 'pending', uploaded_at: '2026-12-02T10:00:00', expires_at: null, review_note: null, yank_note: null },
    { id: 13, skill: 'my-kb', version: '1.2.0', status: 'rejected', uploaded_at: '2026-12-01T10:00:00', expires_at: null, review_note: '缺少说明', yank_note: null },
    { id: 14, skill: 'my-kb', version: '1.1.0', status: 'listed', uploaded_at: '2026-11-01T10:00:00', expires_at: null, review_note: null, yank_note: null },
    { id: 15, skill: 'my-kb', version: '1.0.0', status: 'yanked', uploaded_at: '2026-10-01T10:00:00', expires_at: null, review_note: null, yank_note: '有凭据' },
    { id: 16, skill: 'my-kb', version: '0.9.0', status: 'withdrawn', uploaded_at: '2026-09-01T10:00:00', expires_at: null, review_note: null, yank_note: null },
  ] as SkillsPayload['mine']

  it('?tab=mine：每个版本的技能名、版本（草稿显示「未填」）、中文状态、驳回备注', async () => {
    const { w } = await mountView(payload({ mine }), '/skills?tab=mine')
    const list = rows(w)
    expect(list).toHaveLength(6)
    expect(list[0].text()).toContain('newone')
    expect(list[0].text()).toContain('未填')
    expect(list[0].text()).toContain('草稿')
    expect(list[1].text()).toContain('1.4.0')
    expect(list[1].text()).toContain('待审')
    expect(list[2].text()).toContain('被驳回')
    expect(list[2].text()).toContain('缺少说明')
    expect(list[3].text()).toContain('已上架')
    expect(list[4].text()).toContain('已撤回')
    expect(list[4].text()).toContain('有凭据')
    expect(list[5].text()).toContain('已撤回待审')
    // 「全部」的列表不在这一页
    expect(w.find('input[aria-label="过滤技能"]').exists()).toBe(false)
  })

  it('草稿：「继续填」去上传页带 draft；「丢弃」调接口后重拉', async () => {
    discardSkillDraft.mockResolvedValue(undefined)
    const { w } = await mountView(payload({ mine }), '/skills?tab=mine')
    const draft = rows(w)[0]
    expect(draft.get('a[href="/skills/upload?draft=11"]').text()).toBe('继续填')
    skills.mockClear()
    await draft.findAll('button').find((b) => b.text() === '丢弃')!.trigger('click')
    await flushPromises()
    expect(discardSkillDraft).toHaveBeenCalledWith(11)
    expect(skills).toHaveBeenCalledTimes(1)
  })

  it('待审：「撤回」调丢弃接口；「装给自己试」按这一版签提示词（不顺带接入）并复制', async () => {
    discardSkillDraft.mockResolvedValue(undefined)
    const { w } = await mountView(payload({ mine }), '/skills?tab=mine')
    const pending = rows(w)[1]
    await pending.findAll('button').find((b) => b.text() === '装给自己试')!.trigger('click')
    await flushPromises()
    expect(skillInstallPrompt).toHaveBeenCalledWith([{ name: 'my-kb', version: '1.4.0' }], false)
    expect(quickstartToken).not.toHaveBeenCalled()
    expect(writeText).toHaveBeenCalledWith('INSTALL-PROMPT')
    expect(useToast().items[0].text).toBe('已复制。粘给你的 agent 执行；下载链接 24 小时内有效。')

    await pending.findAll('button').find((b) => b.text() === '撤回')!.trigger('click')
    await flushPromises()
    expect(discardSkillDraft).toHaveBeenCalledWith(12)
  })

  it('已上架、被驳回的行没有草稿 / 待审的按钮', async () => {
    const { w } = await mountView(payload({ mine }), '/skills?tab=mine')
    for (const i of [2, 3, 4, 5]) expect(rows(w)[i].findAll('button')).toHaveLength(0)
  })

  it('一个都没有：空状态', async () => {
    const { w } = await mountView(payload(), '/skills?tab=mine')
    expect(w.find('.emptystate').exists()).toBe(true)
  })

  it('点页签：地址栏换成 ?tab=mine；回到「全部」不带 tab', async () => {
    const { w, router } = await mountView(payload({ mine }))
    await w.findAll('[role="tab"]')[1].trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.query.tab).toBe('mine')
    await w.findAll('[role="tab"]')[0].trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.query.tab).toBeUndefined()
  })
})

describe('技能列表：待审（admin）', () => {
  const pending = [
    { id: 21, skill: 'my-kb', version: '1.4.0', uploaded_by: 'lisi', uploaded_at: '2026-12-02T10:00:00', findings: 2 },
    { id: 22, skill: 'tracker', version: '2.1.0', uploaded_by: 'wang', uploaded_at: '2026-12-02T11:30:00', findings: 0 },
  ]

  it('admin 多一个「待审 N」页签；每行技能名、版本、上传者、时间、命中数，链到审核页，命中 > 0 标红', async () => {
    signIn(true)
    const { w } = await mountView(payload({ pending }), '/skills?tab=pending')
    expect(w.findAll('[role="tab"]').map((t) => t.text())).toEqual(['全部', '我上传的', '待审2'])
    const list = rows(w)
    expect(list).toHaveLength(2)
    expect(list[0].text()).toContain('my-kb')
    expect(list[0].text()).toContain('1.4.0')
    expect(list[0].text()).toContain('lisi')
    expect(list[0].text()).toContain('2026-12-02 10:00')
    expect(list[0].find('a[href="/skills/my-kb/review/1.4.0"]').exists()).toBe(true)
    expect(list[0].get('.findings').classes()).toContain('bad')
    expect(list[0].get('.findings').text()).toContain('2')
    expect(list[1].get('.findings').classes()).not.toContain('bad')
  })

  it('没有待审：空状态', async () => {
    signIn(true)
    const { w } = await mountView(payload(), '/skills?tab=pending')
    expect(w.find('.emptystate').exists()).toBe(true)
  })

  it('非 admin 手敲 ?tab=pending：退回「全部」', async () => {
    const { w } = await mountView(payload({ pending }), '/skills?tab=pending')
    expect(w.find('input[aria-label="过滤技能"]').exists()).toBe(true)
  })
})
