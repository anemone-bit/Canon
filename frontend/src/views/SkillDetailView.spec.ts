import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'

const skill = vi.hoisted(() => vi.fn())
const skillInstallPrompt = vi.hoisted(() => vi.fn())
const skillFile = vi.hoisted(() => vi.fn())
const skillDiff = vi.hoisted(() => vi.fn())
const adminRoles = vi.hoisted(() => vi.fn())
const adminUsers = vi.hoisted(() => vi.fn())
const session = vi.hoisted(() => vi.fn())

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof import('../api')>('../api')
  return { ...actual, api: { ...actual.api, skill, skillInstallPrompt, skillFile, skillDiff, adminRoles, adminUsers, session } }
})

import { NotFound } from '../api'
import { detail, row } from '../components/skills/skillFixtures'
import { useSession } from '../stores/session'
import { useToast } from '../stores/toast'
import type { SkillDetail } from '../types'
import SkillDetailView from './SkillDetailView.vue'

const Stub = { template: '<div />' }
const writeText = vi.fn()

function signIn(is_admin: boolean) {
  useSession().session = {
    user_id: 'henry',
    roles: [],
    scopes: [],
    is_admin,
    index: { commit_sha: null, indexed_at: null, age_minutes: null, behind: false },
    stale_days: 90,
    llm_ready: false,
    skills: { enabled: true, updates: 0, pending_review: 0 },
  }
}

beforeEach(() => {
  setActivePinia(createPinia())
  for (const fn of [skill, skillInstallPrompt, skillFile, skillDiff, adminRoles, adminUsers, session, writeText]) fn.mockReset()
  writeText.mockResolvedValue(undefined)
  Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
  skillInstallPrompt.mockResolvedValue({ prompt: 'INSTALL-PROMPT', expires_at: '2026-12-10T10:00:00', items: [] })
  skillFile.mockResolvedValue({ path: 'SKILL.md', size: 1, sha256: 'a', text: '正文', binary: false, too_large: false })
  adminRoles.mockResolvedValue({ roles: [], protected: [], reserved: { all: '*', root: '' } })
  adminUsers.mockResolvedValue({ roles: [], suggested_password: '', token_max: 5, users: [] })
  session.mockResolvedValue(null)
  signIn(false)
})

async function mountView(d: SkillDetail, url = '/skills/my-kb') {
  skill.mockResolvedValue(d)
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/skills', name: 'skills', component: Stub },
      { path: '/skills/:name', name: 'skill', component: Stub },
      { path: '/skills/:name/upload', name: 'skill-new-version', component: Stub },
      { path: '/:rest(.*)*', component: Stub },
    ],
  })
  await router.push(url)
  await router.isReady()
  const w = mount(SkillDetailView, { global: { plugins: [router] } })
  await flushPromises()
  return { w, router }
}
const tabs = (w: ReturnType<typeof mount>) => w.findAll('[role="tab"]').map((t) => t.text())
const btn = (w: ReturnType<typeof mount>, text: string) => w.findAll('button').find((b) => b.text() === text)

describe('技能详情：页头', () => {
  it('名字、最新版本、负责人、「需要 canon」', async () => {
    const { w } = await mountView(detail())
    expect(skill).toHaveBeenCalledWith('my-kb')
    const head = w.get('.skillhead')
    expect(head.get('h1').text()).toBe('my-kb')
    expect(head.text()).toContain('最新 1.1.0')
    expect(head.text()).toContain('负责人 henry')
    expect(head.text()).toContain('需要 canon')
    expect(head.text()).toContain('知识库的读写规矩')
  })

  it('不需要 canon 的不显示那个标签', async () => {
    const { w } = await mountView(detail({ needs_canon: false }))
    expect(w.get('.skillhead').text()).not.toContain('需要 canon')
  })

  it('actionLabel：你装的 1.0.0 → 最新 1.1.0', async () => {
    const d = detail()
    d.install = { ...d.install, installed: '1.0.0', action: 'update', target: '1.1.0' }
    const { w } = await mountView(d)
    expect(w.get('.skillhead').text()).toContain('你装的 1.0.0 → 最新 1.1.0')
  })

  it('装的版本被撤回时，哪怕 action 是 update，也写撤回原因', async () => {
    const d = detail()
    d.install = { ...d.install, installed: '1.0.0', action: 'update', target: '1.1.0', withdrawn_note: '有安全问题' }
    const { w } = await mountView(d)
    expect(w.get('.skillhead [data-testid="withdrawn"]').text()).toContain('你装的 1.0.0 已撤回：有安全问题')
  })

  it('撤回原因是上传来的文字，按文本显示', async () => {
    const d = detail()
    d.install = { ...d.install, installed: '1.0.0', action: 'rollback', target: '0.9.0', withdrawn_note: '<img src=x>' }
    const { w } = await mountView(d)
    expect(w.find('.skillhead img').exists()).toBe(false)
    expect(w.get('[data-testid="withdrawn"]').text()).toContain('<img src=x>')
  })

  it('没有撤回原因就没有那一句', async () => {
    const { w } = await mountView(detail())
    expect(w.find('[data-testid="withdrawn"]').exists()).toBe(false)
  })

  it('不是 manager：没有「传新版本」，页签没有「设置」', async () => {
    const { w } = await mountView(detail({ can_manage: false }))
    expect(w.text()).not.toContain('传新版本')
    expect(tabs(w)).toEqual(['说明', '安装卡', '文件', '版本'])
  })

  it('负责人（非 admin）：有「传新版本」→ /skills/<name>/upload，但没有「设置」', async () => {
    const { w } = await mountView(detail({ can_manage: true }))
    expect(w.get('a[href="/skills/my-kb/upload"]').text()).toContain('传新版本')
    expect(tabs(w)).not.toContain('设置')
  })

  it('admin：有「传新版本」，也有「设置」页签', async () => {
    signIn(true)
    const { w } = await mountView(detail({ can_manage: true }))
    expect(w.find('a[href="/skills/my-kb/upload"]').exists()).toBe(true)
    expect(tabs(w)).toEqual(['说明', '安装卡', '文件', '版本', '设置'])
  })

  it('已下架的写一个标签', async () => {
    const { w } = await mountView(detail({ status: 'archived' }))
    expect(w.get('.skillhead').text()).toContain('已下架')
  })
})

describe('技能详情：复制安装提示词', () => {
  it('单个技能：skillInstallPrompt([{name}], false)，提示词进剪贴板、Toast', async () => {
    const { w } = await mountView(detail())
    await btn(w, '复制安装提示词')!.trigger('click')
    await flushPromises()
    expect(skillInstallPrompt).toHaveBeenCalledWith([{ name: 'my-kb' }], false)
    expect(writeText).toHaveBeenCalledWith('INSTALL-PROMPT')
    expect(useToast().items.at(-1)?.tone).toBe('ok')
  })

  it('暂无可装版本：按钮禁用', async () => {
    const { w } = await mountView(detail({ latest: null, shown_version: null, card: null, skill_md_html: '', files: [], versions: [] }))
    expect(btn(w, '复制安装提示词')!.attributes('disabled')).toBeDefined()
    await btn(w, '复制安装提示词')!.trigger('click')
    expect(skillInstallPrompt).not.toHaveBeenCalled()
  })

  it('签发失败：Toast 写后端的话，剪贴板没动', async () => {
    skillInstallPrompt.mockRejectedValue(new Error('技能区没开'))
    const { w } = await mountView(detail())
    await btn(w, '复制安装提示词')!.trigger('click')
    await flushPromises()
    expect(writeText).not.toHaveBeenCalled()
    const t = useToast().items.at(-1)!
    expect(t.tone).toBe('bad')
    expect(t.text).toContain('技能区没开')
  })
})

describe('技能详情：页签', () => {
  it('默认「说明」：skill_md_html 渲染进 .doc-body', async () => {
    const { w } = await mountView(detail())
    expect(w.get('.doc-body h2').text()).toBe('怎么用')
    expect(w.get('.doc-body').text()).toContain('先接入 canon。')
  })

  it('点页签：地址栏 ?tab= 跟着变（说明是默认，不写）', async () => {
    const { w, router } = await mountView(detail())
    await w.findAll('[role="tab"]')[1].trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.query.tab).toBe('card')
    expect(w.text()).toContain('python>=3.10')
    await w.findAll('[role="tab"]')[0].trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.query.tab).toBeUndefined()
  })

  it('?tab=files：文件查看器，版本取 shown_version', async () => {
    const { w } = await mountView(detail({ shown_version: '1.0.0' }), '/skills/my-kb?tab=files')
    await w.get('[data-path="SKILL.md"]').trigger('click')
    await flushPromises()
    expect(skillFile).toHaveBeenCalledWith('my-kb', '1.0.0', 'SKILL.md')
  })

  it('?tab=versions：版本列表', async () => {
    const { w } = await mountView(detail({ versions: [row({ changes: '独一无二的改动' })] }), '/skills/my-kb?tab=versions')
    expect(w.text()).toContain('独一无二的改动')
  })

  it('?tab=settings：admin 看得到设置，非 admin 手敲了也退回「说明」', async () => {
    signIn(true)
    const admin = await mountView(detail({ can_manage: true }), '/skills/my-kb?tab=settings')
    expect(admin.w.text()).toContain('可见角色')
    signIn(false)
    const other = await mountView(detail({ can_manage: false }), '/skills/my-kb?tab=settings')
    expect(other.w.text()).not.toContain('可见角色')
    expect(other.w.find('.doc-body').exists()).toBe(true)
  })

  it('没有可看的版本：说明、安装卡、文件页签各说一句，不报错', async () => {
    const d = detail({ latest: null, shown_version: null, card: null, skill_md_html: '', files: [], versions: [] })
    const { w } = await mountView(d)
    expect(w.text()).toContain('暂无可看的版本')
    await w.findAll('[role="tab"]')[1].trigger('click')
    await flushPromises()
    expect(w.text()).toContain('暂无可看的版本')
  })
})

describe('技能详情：不存在', () => {
  it('404 显示「不存在」那句，不提权限', async () => {
    skill.mockRejectedValue(new NotFound())
    const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/skills/:name', component: Stub }, { path: '/:rest(.*)*', component: Stub }] })
    await router.push('/skills/nope')
    await router.isReady()
    const w = mount(SkillDetailView, { global: { plugins: [router] } })
    await flushPromises()
    expect(w.text()).toContain('没有这个东西')
    expect(w.text()).not.toContain('权限')
  })
})
