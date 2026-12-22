import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  applyScheme,
  currentScheme,
  onSchemeChange,
  parseChoice,
  resolveScheme,
  systemPrefersDark,
} from './theme'

afterEach(() => {
  delete document.documentElement.dataset.theme
  document.head.querySelector('meta[name="color-scheme"]')?.remove()
  delete (window as { matchMedia?: unknown }).matchMedia
})

describe('深浅色（DOM 这一层）', () => {
  it('存下的值只认 light / dark，其余都当跟随系统', () => {
    expect(parseChoice('light')).toBe('light')
    expect(parseChoice('dark')).toBe('dark')
    expect(parseChoice('system')).toBe('system')
    expect(parseChoice(null)).toBe('system')
    expect(parseChoice('Dark')).toBe('system')
  })

  it('跟随系统时看系统，选了浅色 / 深色就不看系统', () => {
    expect(resolveScheme('system', true)).toBe('dark')
    expect(resolveScheme('system', false)).toBe('light')
    expect(resolveScheme('light', true)).toBe('light')
    expect(resolveScheme('dark', false)).toBe('dark')
  })

  it('没有 matchMedia 时当系统是浅色', () => {
    expect(systemPrefersDark()).toBe(false)
    window.matchMedia = vi.fn().mockReturnValue({ matches: true }) as unknown as typeof window.matchMedia
    expect(systemPrefersDark()).toBe(true)
    expect(window.matchMedia).toHaveBeenCalledWith('(prefers-color-scheme: dark)')
  })

  it('落到页面上：html 的 data-theme 与 color-scheme meta 一起改', () => {
    const meta = document.createElement('meta')
    meta.name = 'color-scheme'
    meta.content = 'light dark'
    document.head.append(meta)

    expect(currentScheme()).toBe('light')
    applyScheme('dark')
    expect(document.documentElement.dataset.theme).toBe('dark')
    expect(meta.content).toBe('dark')
    expect(currentScheme()).toBe('dark')
    applyScheme('light')
    expect(meta.content).toBe('light')
    expect(currentScheme()).toBe('light')
  })

  it('onSchemeChange：真变了才回调，摘掉之后不再回调', async () => {
    applyScheme('light')
    const seen: string[] = []
    const stop = onSchemeChange((s) => seen.push(s))

    applyScheme('dark')
    await Promise.resolve()
    applyScheme('dark')
    document.documentElement.setAttribute('lang', 'zh-CN')
    await Promise.resolve()
    expect(seen).toEqual(['dark'])

    stop()
    applyScheme('light')
    await Promise.resolve()
    expect(seen).toEqual(['dark'])
  })
})
