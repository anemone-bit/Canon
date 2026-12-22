import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'

const skillVersion = vi.hoisted(() => vi.fn())
const skillFile = vi.hoisted(() => vi.fn())
const skillDiff = vi.hoisted(() => vi.fn())
const reviewSkill = vi.hoisted(() => vi.fn())
const session = vi.hoisted(() => vi.fn())

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof import('../api')>('../api')
  return { ...actual, api: { ...actual.api, skillVersion, skillFile, skillDiff, reviewSkill, session } }
})

import { ApiError, NotFound } from '../api'
import { card } from '../components/skills/skillFixtures'
import { useToast } from '../stores/toast'
import type { SkillVersionDetail } from '../types'
import SkillReviewView from './SkillReviewView.vue'

const Stub = { template: '<div />' }

function version(over: Partial<SkillVersionDetail> = {}): SkillVersionDetail {
  return {
    id: 5,
    skill: 'my-kb',
    version: '1.1.0',
    status: 'pending',
    uploaded_by: 'lisi',
    uploaded_at: '2026-12-03T09:15:00',
    card: card({ recommends: ['tracker'] }),
    skill_md_html: '<p>x</p>',
    files: [
      { path: 'SKILL.md', size: 10, sha256: 'a'.repeat(64) },
      { path: 'run.py', size: 10, sha256: 'b'.repeat(64) },
    ],
    stripped: [{ path: '.env', reason: '凭据文件' }],
    findings: [{ path: 'run.py', line: 3, rule: 'api-key', masked: 'sk-****9f' }],
    package_sha256: 'c'.repeat(64),
    package_size: 100,
    reviewed_by: null,
    review_note: null,
    yank_note: null,
    against: '1.0.0',
    changed: { added: ['run.py'], modified: ['SKILL.md'], removed: ['old.md'] },
    ...over,
  }
}

beforeEach(() => {
  setActivePinia(createPinia())
  for (const fn of [skillVersion, skillFile, skillDiff, reviewSkill, session]) fn.mockReset()
  skillDiff.mockResolvedValue({ against: '1.0.0', diff: '--- a/SKILL.md\n+++ b/SKILL.md\n@@ -1 +1 @@\n-旧\n+新\n' })
  reviewSkill.mockResolvedValue({})
  session.mockResolvedValue(null)
})

async function mountView(v: SkillVersionDetail = version()) {
  skillVersion.mockResolvedValue(v)
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/skills', name: 'skills', component: Stub },
      { path: '/skills/:name', name: 'skill', component: Stub },
      { path: '/skills/:name/review/:version', name: 'skill-review', component: SkillReviewView },
    ],
  })
  await router.push('/skills/my-kb/review/1.1.0')
  await router.isReady()
  const w = mount(SkillReviewView, { global: { plugins: [router] } })
  await flushPromises()
  return { w, router }
}
const btn = (w: ReturnType<typeof mount>, text: string) => w.findAll('button').find((b) => b.text() === text)!

describe('审核页：顶部', () => {
  it('上传者、时间、状态；按路由参数取版本', async () => {
    const { w } = await mountView()
    expect(skillVersion).toHaveBeenCalledWith('my-kb', '1.1.0')
    const head = w.get('.reviewhead')
    expect(head.get('h1').text()).toContain('my-kb')
    expect(head.text()).toContain('1.1.0')
    expect(head.text()).toContain('上传者 lisi')
    expect(head.text()).toContain('2026-12-03 09:15')
    expect(head.text()).toContain('待审')
  })

  it('安装卡与扫描命中：命中标红，剥离清单展开', async () => {
    const { w } = await mountView()
    expect(w.text()).toContain('python>=3.10')
    expect(w.text()).toContain('tracker')
    const hit = w.get('.finding')
    expect(hit.classes()).toContain('bad')
    expect(hit.text()).toContain('run.py:3')
    expect(hit.text()).toContain('sk-****9f')
    expect(w.get('details.stripped').attributes('open')).toBeDefined()
  })

  it('文件区：marks = changed，diffAgainst = against（树上有标记，请求 diff）', async () => {
    const { w } = await mountView()
    expect(skillDiff).toHaveBeenCalledWith('my-kb', '1.1.0', '1.0.0')
    expect(w.get('[data-path="run.py"]').text()).toContain('新增')
    expect(w.get('[data-path="SKILL.md"]').text()).toContain('改动')
    expect(w.get('[data-path="old.md"]').text()).toContain('删除')
  })

  it('不存在：写「没有这个东西」', async () => {
    skillVersion.mockRejectedValue(new NotFound())
    const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/skills/:name/review/:version', component: Stub }, { path: '/:rest(.*)*', component: Stub }] })
    await router.push('/skills/my-kb/review/9.9.9')
    await router.isReady()
    const w = mount(SkillReviewView, { global: { plugins: [router] } })
    await flushPromises()
    expect(w.text()).toContain('没有这个东西')
  })
})

describe('审核页：通过 / 驳回', () => {
  it('只在待审时有操作；已上架的没有', async () => {
    const { w } = await mountView(version({ status: 'listed', reviewed_by: 'henry' }))
    expect(w.findAll('button').some((b) => ['通过', '驳回'].includes(b.text()))).toBe(false)
    expect(w.text()).toContain('已上架')
  })

  it('驳回备注为空：按钮禁用并提示；写了才能点', async () => {
    const { w } = await mountView()
    const reject = btn(w, '驳回')
    expect(reject.attributes('disabled')).toBeDefined()
    expect(w.get('.reviewbar').text()).toContain('驳回必须写备注')
    await w.get('textarea').setValue('   ')
    expect(btn(w, '驳回').attributes('disabled')).toBeDefined()
    await reject.trigger('click')
    expect(reviewSkill).not.toHaveBeenCalled()
    await w.get('textarea').setValue('密钥没清干净')
    expect(btn(w, '驳回').attributes('disabled')).toBeUndefined()
    expect(w.get('.reviewbar').text()).not.toContain('驳回必须写备注')
  })

  it('驳回：reviewSkill(…, "reject", 备注)，Toast，回待审页签，刷新会话', async () => {
    const { w, router } = await mountView()
    await w.get('textarea').setValue('密钥没清干净')
    await btn(w, '驳回').trigger('click')
    await flushPromises()
    expect(reviewSkill).toHaveBeenCalledWith('my-kb', '1.1.0', 'reject', '密钥没清干净')
    expect(useToast().items.at(-1)?.text).toContain('驳回')
    expect(session).toHaveBeenCalled()
    expect(router.currentRoute.value.fullPath).toBe('/skills?tab=pending')
  })

  it('通过：备注可以空，reviewSkill(…, "approve", …) 后回待审页签', async () => {
    const { w, router } = await mountView()
    expect(btn(w, '通过').attributes('disabled')).toBeUndefined()
    await btn(w, '通过').trigger('click')
    await flushPromises()
    expect(reviewSkill).toHaveBeenCalledWith('my-kb', '1.1.0', 'approve', '')
    expect(useToast().items.at(-1)?.text).toContain('上架')
    expect(router.currentRoute.value.fullPath).toBe('/skills?tab=pending')
  })

  it('后端不让（比如已经有人审过）：原因写在页面上，不跳走', async () => {
    reviewSkill.mockRejectedValue(new ApiError(409, '这个版本不在待审状态'))
    const { w, router } = await mountView()
    await btn(w, '通过').trigger('click')
    await flushPromises()
    expect(w.get('.reviewbar [role="alert"]').text()).toContain('不在待审状态')
    expect(router.currentRoute.value.path).toBe('/skills/my-kb/review/1.1.0')
  })
})
