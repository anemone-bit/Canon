import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it } from 'vitest'

import { THEME_KEY } from '../lib/theme'
import { useTheme } from '../stores/theme'
import ThemeSwitch from './ThemeSwitch.vue'

beforeEach(() => {
  setActivePinia(createPinia())
  localStorage.clear()
  delete document.documentElement.dataset.theme
})

describe('外观开关（ThemeSwitch）', () => {
  it('三颗单选：跟随系统 / 浅色 / 深色，默认选中跟随系统，只有它在 Tab 序列里', () => {
    const w = mount(ThemeSwitch)
    expect(w.get('[role="radiogroup"]').attributes('aria-label')).toBe('外观')
    const radios = w.findAll('[role="radio"]')
    expect(radios.map((r) => r.attributes('aria-label'))).toEqual(['跟随系统', '浅色', '深色'])
    expect(radios.map((r) => r.attributes('aria-checked'))).toEqual(['true', 'false', 'false'])
    expect(radios.map((r) => r.attributes('tabindex'))).toEqual(['0', '-1', '-1'])
  })

  it('点「深色」：页面立刻变深、选中项跟着换、记下来', async () => {
    const w = mount(ThemeSwitch)
    await w.findAll('[role="radio"]')[2].trigger('click')
    expect(document.documentElement.dataset.theme).toBe('dark')
    expect(localStorage.getItem(THEME_KEY)).toBe('dark')
    expect(w.findAll('[role="radio"]').map((r) => r.attributes('aria-checked'))).toEqual(['false', 'false', 'true'])
  })

  it('方向键换一档并把焦点带过去，两头绕回；上下键也行', async () => {
    const w = mount(ThemeSwitch, { attachTo: document.body })
    const group = w.get('[role="radiogroup"]')
    await group.trigger('keydown', { key: 'ArrowRight' })
    expect(useTheme().choice).toBe('light')
    expect(document.activeElement).toBe(w.findAll('[role="radio"]')[1].element)
    await group.trigger('keydown', { key: 'ArrowDown' })
    expect(useTheme().choice).toBe('dark')
    await group.trigger('keydown', { key: 'ArrowRight' })
    expect(useTheme().choice).toBe('system')
    await group.trigger('keydown', { key: 'ArrowUp' })
    expect(useTheme().choice).toBe('dark')
    await group.trigger('keydown', { key: 'Home' })
    expect(useTheme().choice).toBe('system')
    w.unmount()
  })
})
