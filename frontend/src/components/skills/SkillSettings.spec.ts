import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const adminRoles = vi.hoisted(() => vi.fn())
const adminUsers = vi.hoisted(() => vi.fn())
const updateSkill = vi.hoisted(() => vi.fn())
const session = vi.hoisted(() => vi.fn())

vi.mock('../../api', async () => {
  const actual = await vi.importActual<typeof import('../../api')>('../../api')
  return { ...actual, api: { ...actual.api, adminRoles, adminUsers, updateSkill, session } }
})

import { ApiError } from '../../api'
import { useToast } from '../../stores/toast'
import type { AdminUser } from '../../types'
import SkillSettings from './SkillSettings.vue'
import { detail } from './skillFixtures'

function user(username: string, status = 'active'): AdminUser {
  return {
    username,
    display_name: username,
    status,
    roles: [],
    created_by: null,
    created_at: '2026-08-01',
    scopes: [],
    tokens: [],
    lark: { bound: false, name: null, bound_at: null, how: null },
    has_password: true,
  }
}

beforeEach(() => {
  setActivePinia(createPinia())
  for (const fn of [adminRoles, adminUsers, updateSkill, session]) fn.mockReset()
  adminRoles.mockResolvedValue({
    roles: ['admin', 'dev', 'qa'].map((role) => ({ role, label: role, builtin: false, allow: [], deny: [], doc_count: 0, unrestricted: false })),
    protected: ['admin'],
    reserved: { all: '*', root: '' },
  })
  adminUsers.mockResolvedValue({
    roles: [],
    suggested_password: '',
    token_max: 5,
    users: [user('henry'), user('lisi'), user('gone', 'disabled')],
  })
  updateSkill.mockResolvedValue({})
  session.mockResolvedValue(null)
})

async function mountSettings(over = {}) {
  const w = mount(SkillSettings, { props: { detail: detail({ roles: ['dev'], ...over }) } })
  await flushPromises()
  return w
}
const btn = (w: ReturnType<typeof mount>, text: string) => w.findAll('button').find((b) => b.text() === text)!

describe('SkillSettings：admin 的设置', () => {
  it('可见角色多选：来自 adminRoles，当前的勾上', async () => {
    const w = await mountSettings()
    const boxes = w.findAll('[data-testid="role-option"] input')
    expect(boxes).toHaveLength(3)
    expect(w.findAll('[data-testid="role-option"]').map((l) => l.text())).toEqual(['admin', 'dev', 'qa'])
    expect(boxes.map((b) => (b.element as HTMLInputElement).checked)).toEqual([false, true, false])
  })

  it('一个角色都不勾：写明「所有登录用户可见」', async () => {
    const w = await mountSettings({ roles: [] })
    expect(w.text()).toContain('所有登录用户')
  })

  it('负责人下拉：只列 active 的账号，当前负责人选中', async () => {
    const w = await mountSettings()
    const select = w.get('select')
    expect(select.findAll('option').map((o) => o.text())).toEqual(['henry', 'lisi'])
    expect((select.element as HTMLSelectElement).value).toBe('henry')
  })

  it('保存：updateSkill 带选中的角色；没动的负责人不发', async () => {
    const w = await mountSettings()
    expect(btn(w, '保存').attributes('disabled')).toBeDefined()
    await w.findAll('[data-testid="role-option"] input')[2].setValue(true)
    await btn(w, '保存').trigger('click')
    await flushPromises()
    expect(updateSkill).toHaveBeenCalledWith('my-kb', { roles: ['dev', 'qa'] })
    expect(w.emitted('changed')).toHaveLength(1)
    expect(useToast().items.at(-1)?.tone).toBe('ok')
  })

  it('改负责人：只发 owner', async () => {
    const w = await mountSettings()
    await w.get('select').setValue('lisi')
    await btn(w, '保存').trigger('click')
    await flushPromises()
    expect(updateSkill).toHaveBeenCalledWith('my-kb', { owner: 'lisi' })
  })

  it('取消全部角色：roles 发空数组（所有登录用户可见）', async () => {
    const w = await mountSettings()
    await w.findAll('[data-testid="role-option"] input')[1].setValue(false)
    await btn(w, '保存').trigger('click')
    await flushPromises()
    expect(updateSkill).toHaveBeenCalledWith('my-kb', { roles: [] })
  })

  it('下架：updateSkill(name, {status: "archived"})；已下架的显示「重新上架」', async () => {
    const w = await mountSettings()
    await btn(w, '下架').trigger('click')
    await flushPromises()
    expect(updateSkill).toHaveBeenCalledWith('my-kb', { status: 'archived' })
    expect(w.emitted('changed')).toHaveLength(1)

    updateSkill.mockClear()
    const off = await mountSettings({ status: 'archived' })
    expect(off.findAll('button').some((b) => b.text() === '下架')).toBe(false)
    await btn(off, '重新上架').trigger('click')
    await flushPromises()
    expect(updateSkill).toHaveBeenCalledWith('my-kb', { status: 'active' })
  })

  it('后端不让保存：原因写在页面上，不通知父级', async () => {
    updateSkill.mockRejectedValue(new ApiError(422, '没有这个角色'))
    const w = await mountSettings()
    await w.findAll('[data-testid="role-option"] input')[2].setValue(true)
    await btn(w, '保存').trigger('click')
    await flushPromises()
    expect(w.get('[role="alert"]').text()).toContain('没有这个角色')
    expect(w.emitted('changed')).toBeUndefined()
  })
})
