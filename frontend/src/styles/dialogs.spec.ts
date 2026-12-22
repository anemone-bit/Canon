import { readFileSync } from 'node:fs'
import { join } from 'node:path'

import { describe, expect, it } from 'vitest'

/**
 * 原生 <dialog> 的统一浮层样式（登录页卡片设计 · 弹框去黑框）。
 *
 * 浏览器给 <dialog> 的默认样式是一圈粗黑框；改密码、登录方式、Lark 改绑等几个弹框从没写过自己的边框，
 * 就一直带着它。基础样式放在 base.css 的元素级，组件自己的类样式（AskDialog / ContributeDialog）特异性更高，照旧优先。
 */
const css = readFileSync(join(process.cwd(), 'src/styles/base.css'), 'utf8')

/** 用到 <dialog> 又没自己写浮层样式的五个组件，遮罩色统一交给基础样式。 */
const COMPONENTS = [
  'src/components/PasswordDialog.vue',
  'src/components/LoginMethodsDialog.vue',
  'src/components/LarkMoveDialog.vue',
  'src/components/LarkReturn.vue',
  'src/components/skills/SkillVersions.vue',
]

describe('原生 dialog 基础样式', () => {
  it('base.css 有元素级 dialog 基础样式', () => {
    const block = css.match(/(^|\n)dialog\s*\{[^}]*border:\s*0[^}]*\}/)
    expect(block, '缺少元素级 dialog 块（border: 0）').not.toBeNull()
    expect(block![0]).toContain('var(--r-lg)')
    expect(block![0]).toContain('var(--surface)')
    expect(block![0]).toContain('var(--shadow-lg)')

    const backdrop = css.match(/(^|\n)dialog::backdrop\s*\{[^}]*\}/)
    expect(backdrop, '缺少 dialog::backdrop 块').not.toBeNull()
    expect(backdrop![0]).toContain('rgb(20 38 56 / 0.32)')
    expect(backdrop![0]).toContain('blur(2px)')
  })

  it.each(COMPONENTS)('%s 不再自己写黑遮罩', (file) => {
    const text = readFileSync(join(process.cwd(), file), 'utf8')
    expect(text).not.toContain('rgb(0 0 0 / 0.4)')
  })

  // 遮罩整个交给基础样式：组件里再出现 ::backdrop，就是有人又给某个弹框单独写了一份。
  it.each(COMPONENTS)('%s 不再自己写 ::backdrop', (file) => {
    const text = readFileSync(join(process.cwd(), file), 'utf8')
    expect(text).not.toContain('::backdrop')
  })

  // 本来就有自己遮罩的弹框得保持原样：全局 dialog::backdrop 带模糊，ContributeDialog 的遮罩从来不模糊，
  // 它的 .cdlg::backdrop 只写了 background，不显式 none 掉就会悄悄跟着模糊。
  it('ContributeDialog 的遮罩显式不模糊', () => {
    const text = readFileSync(join(process.cwd(), 'src/components/contrib/ContributeDialog.vue'), 'utf8')
    const block = text.match(/\.cdlg::backdrop\s*\{[^}]*\}/)
    expect(block, '缺少 .cdlg::backdrop 块').not.toBeNull()
    expect(block![0]).toContain('backdrop-filter: none')
  })
})
