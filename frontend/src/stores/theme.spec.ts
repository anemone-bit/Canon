import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { THEME_KEY } from '../lib/theme'
import { useTheme } from './theme'

type Listener = (event: { matches: boolean }) => void

/** 假的系统深浅色：可以在测试里「切系统」。 */
function fakeSystem(dark: boolean) {
  const listeners: Listener[] = []
  const query = {
    matches: dark,
    addEventListener: (_: string, fn: Listener) => listeners.push(fn),
  }
  window.matchMedia = vi.fn().mockReturnValue(query) as unknown as typeof window.matchMedia
  return {
    flip(next: boolean) {
      query.matches = next
      for (const fn of listeners) fn({ matches: next })
    },
  }
}

beforeEach(() => {
  setActivePinia(createPinia())
  localStorage.clear()
  delete document.documentElement.dataset.theme
})

afterEach(() => {
  delete (window as { matchMedia?: unknown }).matchMedia
})

describe('外观三档（stores/theme）', () => {
  it('没选过：跟随系统，系统深色就是深色', () => {
    fakeSystem(true)
    const theme = useTheme()
    expect(theme.choice).toBe('system')
    expect(theme.scheme).toBe('dark')
    expect(document.documentElement.dataset.theme).toBe('dark')
  })

  it('读回上次存下的选择', () => {
    fakeSystem(true)
    localStorage.setItem(THEME_KEY, 'light')
    const theme = useTheme()
    expect(theme.choice).toBe('light')
    expect(document.documentElement.dataset.theme).toBe('light')
  })

  it('选深色：页面立刻变深、记下来；选回跟随系统就把那一项删掉', () => {
    fakeSystem(false)
    const theme = useTheme()
    theme.set('dark')
    // 同步落地：不等下一轮，画布听属性变化时已经是新值
    expect(document.documentElement.dataset.theme).toBe('dark')
    expect(localStorage.getItem(THEME_KEY)).toBe('dark')

    theme.set('system')
    expect(document.documentElement.dataset.theme).toBe('light')
    expect(localStorage.getItem(THEME_KEY)).toBeNull()
  })

  it('跟随系统时系统一切就跟着切；选定了浅色就不理系统', () => {
    const system = fakeSystem(false)
    const theme = useTheme()
    system.flip(true)
    expect(document.documentElement.dataset.theme).toBe('dark')

    theme.set('light')
    system.flip(false)
    system.flip(true)
    expect(document.documentElement.dataset.theme).toBe('light')
  })

  it('别的标签页改了外观，这边跟着变', () => {
    fakeSystem(false)
    const theme = useTheme()
    window.dispatchEvent(new StorageEvent('storage', { key: THEME_KEY, newValue: 'dark' }))
    expect(theme.choice).toBe('dark')
    expect(document.documentElement.dataset.theme).toBe('dark')

    window.dispatchEvent(new StorageEvent('storage', { key: 'canon.sidebar', newValue: 'closed' }))
    expect(theme.choice).toBe('dark')
  })

  it('没有 matchMedia（jsdom）也能用，当系统是浅色', () => {
    const theme = useTheme()
    expect(theme.scheme).toBe('light')
  })
})
