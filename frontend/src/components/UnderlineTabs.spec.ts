import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import { tabId } from '../lib/tablist'
import UnderlineTabs from './UnderlineTabs.vue'

const OPTIONS = [
  { value: 'users', label: '账号', count: 2 },
  { value: 'roles', label: '角色与可见范围', count: 5 },
]

const mountTabs = (modelValue = 'users') =>
  mount(UnderlineTabs, { props: { options: OPTIONS, modelValue, label: '访问管理' } })

describe('UnderlineTabs（下划线页签）', () => {
  it('一组 tablist：选中项 aria-selected、只有它在 Tab 序列里；计数单独一枚 chip', () => {
    const w = mountTabs()
    expect(w.get('[role="tablist"]').attributes('aria-label')).toBe('访问管理')
    const tabs = w.findAll('[role="tab"]')
    expect(tabs.map((t) => t.attributes('aria-selected'))).toEqual(['true', 'false'])
    expect(tabs.map((t) => t.attributes('tabindex'))).toEqual(['0', '-1'])
    expect(tabs.map((t) => t.get('.n').text())).toEqual(['2', '5'])
  })

  it('点页签、左右方向键都往外发 update:modelValue；两头绕回', async () => {
    const w = mountTabs()
    await w.findAll('[role="tab"]')[1].trigger('click')
    await w.get('[role="tablist"]').trigger('keydown', { key: 'ArrowLeft' })
    expect(w.emitted('update:modelValue')).toEqual([['roles'], ['roles']])
  })

  it('别的键不拦：Tab 照常离开页签组', async () => {
    const w = mountTabs()
    await w.get('[role="tablist"]').trigger('keydown', { key: 'Tab' })
    expect(w.emitted('update:modelValue')).toBeUndefined()
  })

  it('传了 panel：每一页签带 id 与 aria-controls', () => {
    const w = mount(UnderlineTabs, {
      props: { options: OPTIONS, modelValue: 'roles', label: '访问管理', panel: 'admin-panel' },
    })
    const tabs = w.findAll('[role="tab"]')
    expect(tabs.map((t) => t.attributes('id'))).toEqual([tabId('admin-panel', 'users'), tabId('admin-panel', 'roles')])
    expect(tabs.every((t) => t.attributes('aria-controls') === 'admin-panel')).toBe(true)
  })
})
