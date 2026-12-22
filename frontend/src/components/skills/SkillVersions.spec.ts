import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const yankSkill = vi.hoisted(() => vi.fn())
const session = vi.hoisted(() => vi.fn())

vi.mock('../../api', async () => {
  const actual = await vi.importActual<typeof import('../../api')>('../../api')
  return { ...actual, api: { ...actual.api, yankSkill, session } }
})

import { ApiError } from '../../api'
import { useSession } from '../../stores/session'
import { useToast } from '../../stores/toast'
import SkillVersions from './SkillVersions.vue'
import { detail, row } from './skillFixtures'

beforeEach(() => {
  HTMLDialogElement.prototype.showModal = function () {
    this.setAttribute('open', '')
  }
  HTMLDialogElement.prototype.close = function () {
    this.removeAttribute('open')
  }
  setActivePinia(createPinia())
  yankSkill.mockReset()
  yankSkill.mockResolvedValue({})
  session.mockReset()
  session.mockResolvedValue(null)
})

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

const rows = (w: ReturnType<typeof mount>) => w.findAll('[data-testid="version-row"]')
const btn = (w: ReturnType<typeof mount>, text: string) => w.findAll('button').find((b) => b.text() === text)

describe('SkillVersions：版本列表', () => {
  it('每行：版本号、状态、这一版改了什么、上架时间', () => {
    signIn(false)
    const w = mount(SkillVersions, { props: { detail: detail() } })
    expect(rows(w)).toHaveLength(2)
    const first = rows(w)[0]
    expect(first.text()).toContain('1.1.0')
    expect(first.text()).toContain('已上架')
    expect(first.text()).toContain('修了一个坑')
    expect(first.text()).toContain('2026-12-02 11:30')
    expect(rows(w)[1].text()).toContain('第一版')
  })

  it('没有上架时间的（待审等）退回上传时间；驳回与撤回的原因也写出来', () => {
    signIn(false)
    const d = detail({
      versions: [
        row({ id: 4, version: '2.0.0', status: 'pending', listed_at: null }),
        row({ id: 3, version: '1.2.0', status: 'rejected', listed_at: null, review_note: '密钥没清干净' }),
        row({ id: 2, version: '1.1.0', status: 'yanked', yank_note: '有安全问题' }),
      ],
    })
    const w = mount(SkillVersions, { props: { detail: d } })
    expect(rows(w)[0].text()).toContain('待审')
    expect(rows(w)[0].text()).toContain('2026-12-01 10:00')
    expect(rows(w)[1].text()).toContain('被驳回')
    expect(rows(w)[1].text()).toContain('密钥没清干净')
    expect(rows(w)[2].text()).toContain('已撤回')
    expect(rows(w)[2].text()).toContain('有安全问题')
  })

  it('安装人数只在后端给了的时候显示（can_manage）', () => {
    signIn(false)
    const withInstalls = detail({ can_manage: true, versions: [row({ installs: 7 })] })
    expect(mount(SkillVersions, { props: { detail: withInstalls } }).text()).toContain('7 人安装')
    expect(mount(SkillVersions, { props: { detail: detail() } }).text()).not.toContain('人安装')
  })

  it('changes 按文本显示，不变成元素', () => {
    signIn(false)
    const d = detail({ versions: [row({ changes: '<img src=x><b>粗</b>' })] })
    const w = mount(SkillVersions, { props: { detail: d } })
    expect(w.find('img').exists() || w.find('b').exists()).toBe(false)
    expect(w.text()).toContain('<b>粗</b>')
  })

  it('只有 admin 在已上架的行上有「撤回」', () => {
    signIn(false)
    expect(btn(mount(SkillVersions, { props: { detail: detail({ can_manage: true }) } }), '撤回')).toBeUndefined()
    signIn(true)
    const d = detail({
      can_manage: true,
      versions: [row({ id: 3, version: '1.2.0', status: 'pending', listed_at: null }), row({ id: 2, version: '1.1.0' })],
    })
    const w = mount(SkillVersions, { props: { detail: d } })
    expect(rows(w)[0].findAll('button')).toHaveLength(0)
    expect(rows(w)[1].findAll('button').map((b) => b.text())).toEqual(['撤回'])
  })
})

describe('SkillVersions：撤回', () => {
  async function open() {
    signIn(true)
    const w = mount(SkillVersions, { props: { detail: detail({ can_manage: true }) }, attachTo: document.body })
    await rows(w)[0].get('button').trigger('click')
    return w
  }

  it('弹框必须写原因：空的、只有空白的都不能提交', async () => {
    const w = await open()
    const dialog = w.get('dialog')
    expect(dialog.attributes('open')).toBeDefined()
    const submit = dialog.findAll('button').find((b) => b.text() === '确认撤回')!
    expect(submit.attributes('disabled')).toBeDefined()
    await dialog.get('textarea').setValue('   ')
    expect(submit.attributes('disabled')).toBeDefined()
    await submit.trigger('click')
    expect(yankSkill).not.toHaveBeenCalled()
    w.unmount()
  })

  it('写了原因：调 yankSkill(name, version, note)、Toast、刷新会话、通知父级重取', async () => {
    const w = await open()
    await w.get('dialog textarea').setValue('  装了会丢数据  ')
    await w.findAll('dialog button').find((b) => b.text() === '确认撤回')!.trigger('click')
    await flushPromises()
    expect(yankSkill).toHaveBeenCalledWith('my-kb', '1.1.0', '装了会丢数据')
    expect(session).toHaveBeenCalled()
    expect(w.emitted('changed')).toHaveLength(1)
    expect(useToast().items.at(-1)?.text).toContain('1.1.0')
    expect(w.get('dialog').attributes('open')).toBeUndefined()
    w.unmount()
  })

  it('后端不让撤回：原因留在弹框里，不关、不通知', async () => {
    yankSkill.mockRejectedValue(new ApiError(409, '这个版本不是已上架状态'))
    const w = await open()
    await w.get('dialog textarea').setValue('原因')
    await w.findAll('dialog button').find((b) => b.text() === '确认撤回')!.trigger('click')
    await flushPromises()
    expect(w.get('dialog [role="alert"]').text()).toContain('不是已上架状态')
    expect(w.get('dialog').attributes('open')).toBeDefined()
    expect(w.emitted('changed')).toBeUndefined()
    w.unmount()
  })

  it('每次重新打开都是空白：上一次的原因不带过来', async () => {
    const w = await open()
    await w.get('dialog textarea').setValue('旧原因')
    await w.findAll('dialog button').find((b) => b.text() === '取消')!.trigger('click')
    await rows(w)[0].get('button').trigger('click')
    expect((w.get('dialog textarea').element as HTMLTextAreaElement).value).toBe('')
    w.unmount()
  })
})
